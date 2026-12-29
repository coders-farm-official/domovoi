import XCTest
@testable import DomovoiKit

// Away chat, batch 2 (core-0078 B1-B3 and should-fix, core-0086/0092/0094/
// 0098-0104): each item's tests, in the brief's order.

private let home = "http://192.168.1.20:6369"

final class AwayCalls: @unchecked Sendable {
    let lock = NSLock()
    var seen: [String] = []
    var answers: [String: Result<Data, DomovoiError>] = [:]
    /// Signs the answers as the house does (R7-TOR-1); `house.signs = false`
    /// for an unsigned one.
    let house = AwaySigningHouse()

    /// Seen and answered by route (the status's `?challenge=` aside).
    func call(_ m: String, _ p: String, _ b: Data? = nil, _ h: [String: String] = [:]) throws(DomovoiError) -> Data {
        let route = AwaySigningHouse.query(p).path
        lock.lock()
        seen.append("\(m) \(route)")
        let answer = answers["\(m) \(route)"] ?? .success(Data("{}".utf8))
        lock.unlock()
        return house.process(m, p, b, h, answer: try answer.get())
    }

    func answer(_ key: String, _ json: String) {
        lock.lock(); answers[key] = .success(Data(json.utf8)); lock.unlock()
    }
}

@MainActor
func awayModel(_ house: FakeAwayHouse, keys: AwayKeyStore = AwayKeyStore(), calls: AwayCalls = AwayCalls(),
               stopDelay: Double = 0.05, readyRetry: Double = 0.02,
               directories: AwayTorDirectories? = nil, clock: AwayClock = .system,
               readyWindow: Double = AwayChatController.readyWindowSec,
               hold: (@Sendable (String, String) async -> Void)? = nil) -> (AwayModel, FakeAwayTransport) {
    let transport = FakeAwayTransport(house: house)
    let api = AwayEnrolApi(deviceID: { "ios-1" }, identity: { AwayTestIdentity.publicKey }) { m, p, b, h throws(DomovoiError) in
        await hold?(m, p)
        // A real URLSession call fails in a cancelled task; so does this one.
        if m == "DELETE", Task.isCancelled { throw DomovoiError.noServer }
        return try calls.call(m, p, b, h)
    }
    let m = AwayModel(keys: keys, api: api, transport: transport, version: "1.5.0", server: { home },
                      clock: clock, stopDelay: stopDelay, directories: directories, readyRetry: readyRetry,
                      readyWindow: readyWindow)
    return (m, transport)
}

func enrolAnswer(_ house: FakeAwayHouse, state: String?) -> String {
    let s = state.map { "\"\($0)\"" } ?? "null"
    return """
    {"onion":"\(String(repeating: "e", count: 56)).onion","port":80,"house_noise_pub":"\(AwayKeyCodec.base64url(house.key.publicKey))","proto":1,"state":\(s)}
    """
}

// MARK: - B1: any state but "ready" is getting ready

@MainActor
final class AwayReadyStateTests: XCTestCase {

    func testAnythingButReadyIsGettingReadyAndNilIsNoAnswer() {
        XCTAssertTrue(AwayStatus(house: "on", enrolled: true, state: "starting").gettingReady)
        XCTAssertTrue(AwayStatus(house: "on", enrolled: true, state: "publishing").gettingReady)
        XCTAssertTrue(AwayStatus(house: "on", enrolled: true, state: "warming_up").gettingReady, "unknown is starting")
        XCTAssertFalse(AwayStatus(house: "on", enrolled: true, state: "ready").gettingReady)
        XCTAssertFalse(AwayStatus(house: "on", enrolled: true, state: nil).gettingReady)
        XCTAssertEqual(AwayStrings.gettingReady, "Your house is getting ready. This can take a minute or two.")
    }

    func testTurningOnKeepsTheEnrolAnswersState() async {
        let house = FakeAwayHouse()
        let calls = AwayCalls()
        calls.answer("POST /api/away/enroll", enrolAnswer(house, state: "publishing"))
        let keys = AwayKeyStore()
        let (m, _) = awayModel(house, keys: keys, calls: calls)
        await m.turnOn()
        XCTAssertTrue(m.enrolled)
        XCTAssertEqual(m.status?.state, "publishing", "the enrol answer's state is kept")
        XCTAssertEqual(m.line, AwayStrings.gettingReady)
        XCTAssertTrue(keys.gettingReady(home))
    }

    func testReadyAtEnrolSaysNothing() async {
        let house = FakeAwayHouse()
        let calls = AwayCalls()
        calls.answer("POST /api/away/enroll", enrolAnswer(house, state: "ready"))
        let keys = AwayKeyStore()
        let (m, _) = awayModel(house, keys: keys, calls: calls)
        await m.turnOn()
        XCTAssertNil(m.line)
        XCTAssertFalse(keys.gettingReady(home))
    }

    func testSettingsSaysGettingReadyForPublishingAndAnUnknownState() async {
        let house = FakeAwayHouse()
        let keys = AwayKeyStore()
        keys.keep(await fakeEnrolment(house: house, server: home))
        let calls = AwayCalls()
        let (m, _) = awayModel(house, keys: keys, calls: calls)
        for state in ["starting", "publishing", "something_new"] {
            calls.answer("GET /api/away/status", #"{"house":"on","enrolled":true,"state":"\#(state)"}"#)
            await m.checkAtHome(force: true)
            XCTAssertEqual(m.line, AwayStrings.gettingReady, state)
        }
        calls.answer("GET /api/away/status", #"{"house":"on","enrolled":true,"state":"ready"}"#)
        await m.checkAtHome(force: true)
        XCTAssertNil(m.line)
        XCTAssertFalse(keys.gettingReady(home))
    }

    func testAwayWhileGettingReadyItSaysSoAndKeepsConnecting() async {
        let house = FakeAwayHouse()
        let keys = AwayKeyStore()
        keys.keep(await fakeEnrolment(house: house, server: home))
        keys.noteState("publishing", server: home)
        let (m, transport) = awayModel(house, keys: keys)
        transport.failOpens = 3
        let c = m.controller
        c.homeChanged(atHome: false)
        c.chatOpened()
        XCTAssertEqual(c.phase, .gettingReady)
        let ready = await awayEventually(5) { c.phase == .ready }
        XCTAssertTrue(ready, "kept connecting until the onion answered; phase \(c.phase)")
        XCTAssertEqual(transport.opens, 4)
        XCTAssertFalse(keys.gettingReady(home), "a connection that worked means ready")
    }

    func testNotGettingReadyAFailedConnectIsSaidOnce() async {
        let house = FakeAwayHouse()
        let keys = AwayKeyStore()
        keys.keep(await fakeEnrolment(house: house, server: home))
        let (m, transport) = awayModel(house, keys: keys)
        transport.failOpens = 1
        m.controller.homeChanged(atHome: false)
        m.controller.chatOpened()
        let failed = await awayEventually { m.controller.phase == .failed(AwayStrings.unreachable) }
        XCTAssertTrue(failed)
        try? await Task.sleep(for: .milliseconds(100))
        XCTAssertEqual(transport.opens, 1, "no retry loop when the house is ready")
    }
}

// MARK: - B3: start, open and stop of the engine are serialised

/// An engine whose start blocks until the test lets it go, and which notes
/// every call in order.
final class SlowEngine: AwayTorEngine, @unchecked Sendable {
    private let lock = NSLock()
    private var _log: [String] = []
    let release = DispatchSemaphore(value: 0)
    let started = DispatchSemaphore(value: 0)
    var blockStart = true
    var startResult: Int32 = 0

    var log: [String] { lock.lock(); defer { lock.unlock() }; return _log }
    private func note(_ s: String) { lock.lock(); _log.append(s); lock.unlock() }

    func start(stateDir: String, cacheDir: String, authDir: String) -> Int32 {
        note("start")
        started.signal()
        if blockStart { release.wait() }
        note("started")
        return startResult
    }

    func open(onion: String, port: Int32) -> Int32 {
        note("open")
        var fds: [Int32] = [0, 0]
        guard socketpair(AF_UNIX, SOCK_STREAM, 0, &fds) == 0 else { return -1 }
        return fds[0]
    }

    func stop() { note("stop") }
}

final class AwayEngineOrderTests: XCTestCase {

    private func dirs() -> AwayTorDirectories {
        AwayTorDirectories(root: FileManager.default.temporaryDirectory
            .appendingPathComponent("away-tor-\(UUID().uuidString)", isDirectory: true))
    }

    private let endpoint = AwayEndpoint(onion: String(repeating: "c", count: 56) + ".onion", port: 80)
    private let key = AwayClientAuthKey(privateKey: Data(count: 32))

    func testAStopDuringTheBootstrapIsNotLost() async throws {
        let engine = SlowEngine()
        let d = dirs()
        defer { try? FileManager.default.removeItem(at: d.root) }
        let transport = EngineAwayTransport(engine: engine, directories: d)
        let endpoint = endpoint, key = key
        let opening = Task { try await transport.open(endpoint, clientAuth: key) }
        await withCheckedContinuation { c in DispatchQueue.global().async { engine.started.wait(); c.resume() } }
        await transport.stop()
        XCTAssertEqual(engine.log, ["start", "stop"], "stopped at once, not after the bootstrap")
        engine.release.signal()
        do {
            _ = try await opening.value
            XCTFail("a start that was stopped opened a stream")
        } catch {
            XCTAssertEqual(error as? AwayTransportError, .stopped, "stopped as asked, not a failure")
        }
        XCTAssertEqual(engine.log, ["start", "stop", "started", "stop"],
                       "what the bootstrap started is stopped once it returns")
        // The next open starts Tor again.
        engine.blockStart = false
        let stream = try await transport.open(endpoint, clientAuth: key)
        await stream.close()
        XCTAssertEqual(engine.log.suffix(3), ["start", "started", "open"])
        await transport.stop()
    }

    func testTwoOpensAtOnceStartTorOnce() async throws {
        let engine = SlowEngine()
        let d = dirs()
        defer { try? FileManager.default.removeItem(at: d.root) }
        let transport = EngineAwayTransport(engine: engine, directories: d)
        let endpoint = endpoint, key = key
        let a = Task { try await transport.open(endpoint, clientAuth: key) }
        let b = Task { try await transport.open(endpoint, clientAuth: key) }
        await withCheckedContinuation { c in DispatchQueue.global().async { engine.started.wait(); c.resume() } }
        try await Task.sleep(for: .milliseconds(50))
        engine.release.signal()
        let s1 = try await a.value
        let s2 = try await b.value
        XCTAssertEqual(engine.log, ["start", "started", "open", "open"])
        await s1.close()
        await s2.close()
        await transport.stop()
    }

    /// The crate's DTOR_ERR_STOPPED (-7) from start or open: stopped as
    /// asked, never "Can't reach your house.".
    func testErrStoppedIsAQuietStop() async {
        final class Stopping: AwayTorEngine, @unchecked Sendable {
            var startCode: Int32 = 0
            var openCode: Int32 = 0
            func start(stateDir: String, cacheDir: String, authDir: String) -> Int32 { startCode }
            func open(onion: String, port: Int32) -> Int32 { openCode }
            func stop() {}
        }
        XCTAssertEqual(EngineAwayTransport.stoppedCode, -7)
        for (start, open) in [(Int32(-7), Int32(0)), (0, -7)] {
            let engine = Stopping()
            engine.startCode = start
            engine.openCode = open
            let d = dirs()
            defer { try? FileManager.default.removeItem(at: d.root) }
            do {
                _ = try await EngineAwayTransport(engine: engine, directories: d).open(endpoint, clientAuth: key)
                XCTFail("opened")
            } catch {
                XCTAssertEqual(error as? AwayTransportError, .stopped)
            }
        }
    }

    func testAnyNonZeroStartIsAFailure() async {
        for code: Int32 in [1, -1, -6, 42] {
            let engine = SlowEngine()
            engine.blockStart = false
            engine.startResult = code
            let d = dirs()
            defer { try? FileManager.default.removeItem(at: d.root) }
            let transport = EngineAwayTransport(engine: engine, directories: d)
            do {
                _ = try await transport.open(endpoint, clientAuth: key)
                XCTFail("opened with start code \(code)")
            } catch {}
            XCTAssertFalse(engine.log.contains("open"), "\(code)")
            await transport.stop()
            XCTAssertFalse(engine.log.contains("stop"), "a failed start left nothing running")
        }
    }
}

/// A transport whose stop takes a while, noting the order of things.
final class OrderedTransport: AwayTransport, @unchecked Sendable {
    let house: FakeAwayHouse
    private let lock = NSLock()
    private var _log: [String] = []
    var log: [String] { lock.lock(); defer { lock.unlock() }; return _log }
    private func note(_ s: String) { lock.lock(); _log.append(s); lock.unlock() }

    init(house: FakeAwayHouse) { self.house = house }

    var available: Bool { true }

    func open(_ endpoint: AwayEndpoint, clientAuth: AwayClientAuthKey) async throws -> any AwayByteStream {
        note("open")
        let (phone, houseEnd) = AwayPipeEnd.pair()
        await house.serve(houseEnd)
        return phone
    }

    func stop() async {
        note("stop:begin")
        try? await Task.sleep(for: .milliseconds(150))
        note("stop:end")
    }
}

@MainActor
final class AwayControllerOrderTests: XCTestCase {

    func testAStopAsAskedIsQuiet() async {
        final class StoppedTransport: AwayTransport, @unchecked Sendable {
            var available: Bool { true }
            func open(_ endpoint: AwayEndpoint, clientAuth: AwayClientAuthKey) async throws -> any AwayByteStream {
                throw AwayTransportError.stopped
            }
            func stop() async {}
        }
        let house = FakeAwayHouse()
        let keys = AwayKeyStore()
        keys.keep(await fakeEnrolment(house: house, server: home))
        let c = AwayChatController(keys: keys, transport: StoppedTransport(), version: "1.5.0", server: { home })
        c.homeChanged(atHome: false)
        c.chatOpened()
        try? await Task.sleep(for: .milliseconds(150))
        XCTAssertNotEqual(c.phase, .failed(AwayStrings.unreachable), "no \"Can't reach your house.\" for our own stop")
        XCTAssertFalse(keys.needsRecheck(home))
        c.activeChanged(false)
    }

    func testBackgroundThenForegroundTheOldStopFinishesBeforeTheNewOpen() async {
        let house = FakeAwayHouse()
        let keys = AwayKeyStore()
        keys.keep(await fakeEnrolment(house: house, server: home))
        let transport = OrderedTransport(house: house)
        let c = AwayChatController(keys: keys, transport: transport, version: "1.5.0", server: { home },
                                   stopDelay: 0.05)
        c.homeChanged(atHome: false)
        c.chatOpened()
        let first = await awayEventually { c.phase == .ready }
        XCTAssertTrue(first)
        c.activeChanged(false)
        c.activeChanged(true)
        let second = await awayEventually { c.phase == .ready && transport.log.count >= 4 }
        XCTAssertTrue(second, "\(transport.log)")
        XCTAssertEqual(transport.log, ["open", "stop:begin", "stop:end", "open"],
                       "the old session's stop can't reach the engine after the new one's start")
        c.activeChanged(false)
    }
}

// MARK: - core-0078 should-fix (iOS)

/// A Keychain that is locked for its first `lockedReads` reads.
final class LockedKeychain: KeychainItems, @unchecked Sendable {
    let inner = InMemoryKeychain()
    private let lock = NSLock()
    private var locked: Int
    init(lockedReads: Int) { locked = lockedReads }
    func set(_ secret: Data, account: String) throws { try inner.set(secret, account: account) }
    func get(account: String) throws -> Data? {
        lock.lock()
        if locked > 0 {
            locked -= 1
            lock.unlock()
            throw TokenVaultError.keychain(errSecInteractionNotAllowed)
        }
        lock.unlock()
        return try inner.get(account: account)
    }
    func remove(account: String) throws { try inner.remove(account: account) }
}

final class AwayShouldFixTests: XCTestCase {

    private func tempRoot() -> URL {
        FileManager.default.temporaryDirectory.appendingPathComponent("away-tor-\(UUID().uuidString)", isDirectory: true)
    }

    func testTorsFoldersAreOutOfBackupsWithTheCacheApart() throws {
        let root = tempRoot(), cacheRoot = tempRoot()
        defer { try? FileManager.default.removeItem(at: root); try? FileManager.default.removeItem(at: cacheRoot) }
        // What the first builds left: a cache beside the state.
        try FileManager.default.createDirectory(at: root.appendingPathComponent("cache"), withIntermediateDirectories: true)
        let dirs = AwayTorDirectories(root: root, cache: cacheRoot)
        try dirs.make()
        for dir in [root, cacheRoot] {
            let values = try dir.resourceValues(forKeys: [.isExcludedFromBackupKey])
            XCTAssertEqual(values.isExcludedFromBackup, true, dir.lastPathComponent)
        }
        XCTAssertEqual(dirs.cache, cacheRoot)
        XCTAssertFalse(FileManager.default.fileExists(atPath: root.appendingPathComponent("cache").path),
                       "the old cache beside the state is gone")
        let app = try XCTUnwrap(AwayTorDirectories.forApp())
        XCTAssertTrue(app.cache.path.contains("/Caches/"), app.cache.path)
        XCTAssertFalse(app.root.path.contains("/Caches/"))
    }

    func testNoKeyFileOutlivesALaunch() throws {
        let dirs = AwayTorDirectories(root: tempRoot())
        defer { try? FileManager.default.removeItem(at: dirs.root) }
        try dirs.writeAuth(onion: String(repeating: "d", count: 56) + ".onion",
                           key: AwayClientAuthKey(privateKey: Data(count: 32)))
        XCTAssertEqual(try FileManager.default.contentsOfDirectory(atPath: dirs.auth.path).count, 1)
        let store = InMemoryShellStore(serverURL: home, token: "household-abc")
        _ = AppContainer(store: store, vault: TokenVault(items: InMemoryKeychain()), lock: HouseholdLock(),
                         awayDirectories: dirs)
        XCTAssertEqual(try FileManager.default.contentsOfDirectory(atPath: dirs.auth.path), [])
    }

    func testALockedKeychainIsNeverCachedAsNotEnrolled() throws {
        let items = LockedKeychain(lockedReads: 1)
        let e = AwayEnrolment(server: home, torAuthPrivate: Data(count: 32), noisePrivate: Data(count: 32),
                              onion: String(repeating: "f", count: 56) + ".onion", port: 80,
                              houseNoisePublic: Data(count: 32), proto: 1)
        try items.inner.set(try JSONEncoder().encode(e), account: "enrolment")
        let keys = AwayKeyStore(items: items)
        XCTAssertNil(keys.enrolment, "locked: no answer this time")
        XCTAssertEqual(keys.enrolment, e, "asked again, and there it is")
    }

    func testTheOnionIsNeverPrinted() {
        let endpoint = AwayEndpoint(onion: String(repeating: "g", count: 56) + ".onion", port: 80)
        XCTAssertFalse("\(endpoint)".contains("ggg"))
        XCTAssertFalse(String(describing: [endpoint]).contains("ggg"))
    }

    func testTextOverTheCapHasItsOwnLine() {
        XCTAssertEqual(AwayStrings.tooLong, "That message is too long to send.")
        let tooLong = String(repeating: "a", count: AwayWire.maxText + 1)
        do {
            _ = try AwayRequest.send(chatID: nil, clientID: AwayRequest.newClientID(), text: tooLong, picture: nil,
                                     adminGrant: nil).json()
            XCTFail("sent")
        } catch {
            XCTAssertEqual(awayFailureLine(error), AwayStrings.tooLong)
        }
    }

    func testRetryAfterIsHonouredWithoutAskingTheHouse() async throws {
        let house = FakeAwayHouse { m in [(.err, m.req, #"{"code":"rate","detail":"slow down","retry_after":30}"#, false)] }
        let session = AwaySession(enrolment: await fakeEnrolment(house: house), transport: FakeAwayTransport(house: house),
                                  version: "1.5.0")
        let c = AwayChatClient(session: session)
        do { _ = try await c.cancel(1); XCTFail("answered") } catch let e as AwayErr { XCTAssertEqual(e.code, "rate") }
        let asked = await house.received.count
        do {
            _ = try await c.cancel(1)
            XCTFail("answered")
        } catch let e as AwayErr {
            XCTAssertEqual(e.code, "rate")
            XCTAssertGreaterThan(e.retryAfter ?? 0, 25)
        }
        let after = await house.received.count
        XCTAssertEqual(after, asked, "the house wasn't asked again inside its retry_after")
        await session.stop()
    }

    func testAPictureOverTheHousesMaxIsNotSent() async throws {
        let house = FakeAwayHouse { m in [(.resp, m.req, #"{"chat_id":1,"message_id":2}"#, false)] }
        await house.setMaxPicture(1000)
        let session = AwaySession(enrolment: await fakeEnrolment(house: house), transport: FakeAwayTransport(house: house),
                                  version: "1.5.0")
        let c = AwayChatClient(session: session)
        let big = AwayPicture(jpeg: Data(repeating: 1, count: 2000), sha256: String(repeating: "a", count: 64),
                              width: 10, height: 10)
        do {
            _ = try await c.send(chatID: 1, clientID: AwayRequest.newClientID(), text: "", picture: big)
            XCTFail("sent")
        } catch let e as AwayErr {
            XCTAssertEqual(e.code, "too_large")
            XCTAssertEqual(awayFailureLine(e, hadPicture: true), AwayStrings.pictureFailed)
        }
        let received = await house.received
        XCTAssertTrue(received.isEmpty, "nothing reached the house")
        await session.stop()
    }
}

// MARK: - core-0094: one text per code, and no lock left held

final class AwaySlotTests: XCTestCase {

    private func connect(_ house: FakeAwayHouse) async throws -> AwayConnection {
        let transport = FakeAwayTransport(house: house)
        let stream = try await transport.open(AwayEndpoint(onion: "x", port: 1), clientAuth: AwayClientAuthKey(privateKey: Data(count: 32)))
        let c = AwayConnection(stream: stream, phoneKey: NoiseKeyPair.generate(), housePublicKey: house.key.publicKey,
                               version: "1.5.0")
        _ = try await c.open()
        return c
    }

    private func eventually(_ c: AwayConnection, _ check: @escaping @Sendable (Int, Bool) -> Bool) async -> Bool {
        for _ in 0..<300 {
            if check(await c.openRequests, await c.sendRunning) { return true }
            try? await Task.sleep(for: .milliseconds(10))
        }
        return false
    }

    func testEveryCodeHasItsOwnText() {
        XCTAssertEqual(AwayStrings.line(for: AwayErr(code: "busy")), "Your house is still answering your last message.")
        XCTAssertEqual(AwayStrings.line(for: AwayErr(code: "rate")), "You're sending messages too fast. Wait a moment.")
        XCTAssertEqual(AwayStrings.line(for: AwayErr(code: "unavailable")), "Your house couldn't answer right now. Try again shortly.")
        XCTAssertEqual(AwayStrings.line(for: AwayErr(code: "internal")), "Something went wrong.")
        XCTAssertEqual(Set([AwayStrings.busy, AwayStrings.rate, AwayStrings.unavailable, AwayStrings.somethingWrong]).count, 4)
        // A dropped connection or a timeout is never "busy".
        for closed in [AwayClosed.silent, .lost, .timedOut, .closedHere, .protocolError("x"), .bye("idle")] {
            XCTAssertEqual(awayFailureLine(closed), AwayStrings.unreachable, "\(closed)")
        }
        XCTAssertEqual(awayFailureLine(AwayTransportError.unreachable("the house's onion wasn't found")), AwayStrings.unreachable)
    }

    func testAReaderThatWalksAwayGivesItsSlotBack() async throws {
        let house = FakeAwayHouse { _ in [] }   // never answers
        let c = try await connect(house)
        var readers: [Task<Void, Error>] = []
        for i in 1...4 {
            let answers = try await c.request(.cancel(chatID: Int64(i)))
            readers.append(Task { for try await _ in answers {} })
        }
        let held = await c.openRequests
        XCTAssertEqual(held, 4)
        readers.forEach { $0.cancel() }
        // The streams themselves go: nobody holds them.
        let freed = await eventually(c) { open, _ in open == 0 }
        XCTAssertTrue(freed, "abandoned answers keep no slot")
        await c.close()
    }

    func testAnAbandonedSendLeavesNoLockAndAFinishedOneNeither() async throws {
        let house = FakeAwayHouse { m in
            guard m.kind == AwayKind.req.rawValue else { return [] }
            return [(.resp, m.req, #"{"chat_id":1,"message_id":2}"#, false)]   // the reply never ends
        }
        let c = try await connect(house)
        do {
            let answers = try await c.request(.send(chatID: 1, clientID: AwayRequest.newClientID(), text: "hi",
                                                    picture: nil, adminGrant: nil))
            var it = answers.makeAsyncIterator()
            _ = try await it.next()     // the RESP; then the reader goes
        }
        let freed = await eventually(c) { _, send in !send }
        XCTAssertTrue(freed, "the send lock went with its reader")
        // The next send reaches the house (its own busy is the house's word).
        _ = try await c.request(.send(chatID: 1, clientID: AwayRequest.newClientID(), text: "again",
                                      picture: nil, adminGrant: nil))
        await house.waitFor(2)
        let sends = await house.received.filter { $0.json["op"] as? String == "chat.send" }.count
        XCTAssertEqual(sends, 2)
        await c.close()
    }

    func testAConnectionThatDropsEndsEverythingItHeld() async throws {
        let house = FakeAwayHouse { _ in [] }
        let c = try await connect(house)
        let a = try await c.request(.send(chatID: 1, clientID: AwayRequest.newClientID(), text: "hi", picture: nil, adminGrant: nil))
        let b = try await c.request(.list(archived: false, limit: 50, cursor: nil))
        await house.hangUp()
        for s in [a, b] {
            do { for try await _ in s {}; XCTFail("ended quietly") } catch { XCTAssertEqual(error as? AwayClosed, .lost) }
        }
        let open = await c.openRequests
        let send = await c.sendRunning
        XCTAssertEqual(open, 0)
        XCTAssertFalse(send)
    }
}

/// ChatModel's one-send-at-a-time (`sending`) on every way a send can end.
@MainActor
final class AwaySendLockTests: XCTestCase {

    final class ScriptedLink: ChatAwayLink, @unchecked Sendable {
        let lock = NSLock()
        var script: [@Sendable () async throws -> AwaySendStart] = []
        var sent: [(String, String)] = []
        var history = #"{"messages":[]}"#
        func threads(archived: Bool) async throws -> ChatThreadList { ChatThreadList() }
        func messages(_ chatID: Int64) async throws -> ChatMessageList {
            try DomovoiClient.decode(Data(history.utf8), as: ChatMessageList.self)
        }
        func send(chatID: Int64?, clientID: String, text: String, picture: AwayPicture?) async throws -> AwaySendStart {
            let next = take(clientID, text)
            guard let next else { return Self.answered(chatID ?? 5) }
            return try await next()
        }
        func resume(_ chatID: Int64) async throws -> AsyncThrowingStream<ServerEvent, Error>? { nil }
        func cancel(_ chatID: Int64) async throws -> Bool { true }
        func lookup(chatID: Int64, messageID: Int64, decision: String) async throws -> AwaySendStart {
            throw AwayErr(code: "not_found")
        }

        private func take(_ clientID: String, _ text: String) -> (@Sendable () async throws -> AwaySendStart)? {
            lock.lock(); defer { lock.unlock() }
            sent.append((clientID, text))
            return script.isEmpty ? nil : script.removeFirst()
        }

        static func answered(_ chat: Int64) -> AwaySendStart {
            AwaySendStart(chatID: chat, messageID: 1, events: AsyncThrowingStream { c in
                c.yield(ServerEvent(name: "done", data: #"{"id":2,"role":"assistant","content":"ok"}"#))
                c.finish()
            })
        }
    }

    private func model(_ link: ScriptedLink) -> ChatModel {
        let store = InMemoryShellStore(serverURL: home, token: "household-abc")
        let container = AppContainer(store: store, vault: TokenVault(items: InMemoryKeychain()), lock: HouseholdLock(),
                                     clock: { 0 }, configuration: StubURLProtocol.session(timeout: 1))
        let m = ChatModel(in: container, deviceID: "ios-1", pins: ChatPinBook(place: SavedStateBox()))
        m.useAway(link)
        m.open(thread: 5, title: "t")
        return m
    }

    /// After each way a send can end, the model takes the next send.
    func testNoPathLeavesTheSendLockHeld() async {
        let endings: [(String, @Sendable () async throws -> AwaySendStart)] = [
            // (A connect that can't reach the house, or times out, is no
            // longer an ending: it is tried again, see AwayRetryTests.)
            ("a drop after the hellos", { throw AwayClosed.lost }),
            ("an exception", { throw URLError(.cannotParseResponse) }),
            ("the house's busy", { throw AwayErr(code: "busy") }),
            ("a stream that drops", {
                AwaySendStart(chatID: 5, messageID: 1, events: AsyncThrowingStream { c in
                    c.yield(ServerEvent(name: "delta", data: #"{"type":"delta","text":"half"}"#))
                    c.finish(throwing: AwayClosed.lost)
                })
            }),
            ("a stream that ends without done", {
                AwaySendStart(chatID: 5, messageID: 1, events: AsyncThrowingStream { c in c.finish() })
            }),
        ]
        for (name, ending) in endings {
            let link = ScriptedLink()
            link.script = [ending]
            let m = model(link)
            XCTAssertTrue(m.send("first"), name)
            let ended = await awayEventually { !m.sending }
            XCTAssertTrue(ended, "\(name): the lock went")
            XCTAssertTrue(m.send("second"), "\(name): the next send is taken")
            let second = await awayEventually { !m.sending && link.sent.count == 2 }
            XCTAssertTrue(second, name)
        }
    }

    func testMovingOnMidSendLeavesNothingHeld() async {
        let link = ScriptedLink()
        link.script = [{ try await Task.sleep(for: .seconds(30)); throw AwayClosed.timedOut }]
        let m = model(link)
        XCTAssertTrue(m.send("first"))
        XCTAssertTrue(m.sending)
        // Mid-send: the first message is saved on the phone and then tried,
        // so wait until the house has been asked before moving on.
        let asked = await awayEventually(30) { link.lock.withLock { link.sent.count == 1 } }
        XCTAssertTrue(asked)
        m.open(thread: 6, title: "another")     // cancellation: the person moved on
        XCTAssertFalse(m.sending)
        XCTAssertTrue(m.send("second"))
        // A positive wait gets the suite's 30 s ceiling (`awayExpect`'s), not
        // `awayEventually`'s 3 s default: CI's loaded runner took 5.5 s over
        // this case's 3 s budget.
        let done = await awayEventually(30) { !m.sending }
        XCTAssertTrue(done)
    }
}

/// The reasons a session's connections ended, as the session reported them.
final class ClosedWhys: @unchecked Sendable {
    private let lock = NSLock()
    private var whys: [AwayClosed] = []
    func add(_ why: AwayClosed) { lock.lock(); whys.append(why); lock.unlock() }
    var all: [AwayClosed] { lock.lock(); defer { lock.unlock() }; return whys }
}

// MARK: - core-0086: turning away chat off while away (away.leave, §4.7)

@MainActor
final class AwayLeaveTests: XCTestCase {

    func testTheRequestIsTheOpAlone() throws {
        let json = try JSONSerialization.jsonObject(with: try AwayRequest.leave.json()) as? [String: Any]
        XCTAssertEqual(json?.count, 1)
        XCTAssertEqual(json?["op"] as? String, "away.leave")
    }

    private func enrolledModel(_ house: FakeAwayHouse, calls: AwayCalls = AwayCalls()) async -> (AwayModel, AwayKeyStore, FakeAwayTransport) {
        let keys = AwayKeyStore()
        keys.keep(await fakeEnrolment(house: house, server: home))
        let (m, t) = awayModel(house, keys: keys, calls: calls)
        m.controller.homeChanged(atHome: false)
        return (m, keys, t)
    }

    func testAwayOffIsLeaveThenTheKeysGo() async {
        let house = FakeAwayHouse { m in
            m.json["op"] as? String == "away.leave" ? [(.resp, m.req, "{}", false), (.houseBye, 0, #"{"code":"revoked"}"#, false)] : []
        }
        let calls = AwayCalls()
        let (m, keys, transport) = await enrolledModel(house, calls: calls)
        XCTAssertFalse(m.controller.running, "the chat isn't open: no engine")
        await m.turnOff()
        XCTAssertNil(keys.enrolment, "removed by the house: the keys and the onion go")
        XCTAssertFalse(m.enrolled)
        XCTAssertNil(m.line)
        XCTAssertTrue(calls.seen.isEmpty, "no DELETE from away")
        let ops = await house.received.compactMap { $0.json["op"] as? String }
        XCTAssertEqual(ops, ["away.leave"])
        let stopped = await awayEventually { !m.controller.running }
        XCTAssertTrue(stopped, "and stops again")
        // Counted after the engine has stopped, so a connect still queued
        // behind the leave has had its chance to dial again, and mustn't.
        XCTAssertEqual(transport.opens, 1, "the engine ran for it, once")
    }

    /// The house says `revoked` after the leave's answer. Whatever asks the
    /// session for a connection afterwards (a connect that was queued behind
    /// the leave, or a later request) dials nothing: the house has removed
    /// this phone. Before the fix the closed connection was simply replaced
    /// by a second open (a second Tor circuit while leaving).
    func testNothingIsDialledAfterTheHouseSaysRevoked() async throws {
        let house = FakeAwayHouse { m in
            m.json["op"] as? String == "away.leave" ? [(.resp, m.req, "{}", false), (.houseBye, 0, #"{"code":"revoked"}"#, false)] : []
        }
        let transport = FakeAwayTransport(house: house)
        let heard = ClosedWhys()
        let session = AwaySession(enrolment: await fakeEnrolment(house: house), transport: transport, version: "1.6.0",
                                  handshakeTimeout: 5, closed: { heard.add($0) })
        try await AwayChatClient(session: session).leave()
        await awayExpect("the bye reached the session") { heard.all.contains(.bye("revoked")) }
        XCTAssertEqual(transport.opens, 1)
        do {
            _ = try await session.connection()
            XCTFail("a connection after the house revoked this phone")
        } catch {
            XCTAssertEqual(error as? AwayClosed, .bye("revoked"))
        }
        XCTAssertEqual(transport.opens, 1, "no second open after the bye")
        await session.stop()
        XCTAssertEqual(transport.opens, 1)
    }

    func testAByeRevokedBeforeTheAnswerIsLeftToo() async {
        let house = FakeAwayHouse { m in
            m.json["op"] as? String == "away.leave" ? [(.houseBye, 0, #"{"code":"revoked"}"#, false)] : []
        }
        let (m, keys, _) = await enrolledModel(house)
        await m.turnOff()
        XCTAssertNil(keys.enrolment)
    }

    func testUnavailableOrRateKeepsTheKeysAndSaysSo() async {
        XCTAssertEqual(AwayStrings.leaveKept,
                       "Your house couldn't turn chat from away off just now, so it's still on. Try again shortly.")
        for (code, line) in [("unavailable", AwayStrings.leaveKept), ("rate", AwayStrings.leaveKept)] {
            let house = FakeAwayHouse { m in [(.err, m.req, #"{"code":"\#(code)","detail":"x"}"#, false)] }
            let (m, keys, _) = await enrolledModel(house)
            await m.turnOff()
            XCTAssertNotNil(keys.enrolment, "\(code): nothing happened, the keys stay")
            XCTAssertTrue(m.enrolled)
            XCTAssertEqual(m.line, line)
        }
    }

    func testNotReachedKeepsTheKeys() async {
        let house = FakeAwayHouse()
        await house.setSilent(true)
        let (m, keys, _) = await enrolledModel(house)
        await m.turnOff()
        XCTAssertNotNil(keys.enrolment)
        XCTAssertEqual(m.line, AwayStrings.leaveKept)
    }

    func testSettingsFollowsTheHouseUntilItIsReady() async {
        let house = FakeAwayHouse()
        let calls = AwayCalls()
        calls.answer("GET /api/away/status", #"{"house":"on","enrolled":true,"state":"publishing"}"#)
        let keys = AwayKeyStore()
        keys.keep(await fakeEnrolment(house: house, server: home))
        let (m, _) = awayModel(house, keys: keys, calls: calls)
        let follow = Task { await m.followStatus(every: 0.05) }
        _ = await awayEventually { calls.seen.count >= 3 }
        XCTAssertEqual(m.line, AwayStrings.gettingReady)
        calls.answer("GET /api/away/status", #"{"house":"on","enrolled":true,"state":"ready"}"#)
        let ready = await awayEventually { m.status?.state == "ready" }
        XCTAssertTrue(ready)
        await follow.value
        XCTAssertNil(m.line)
        let asked = calls.seen.count
        try? await Task.sleep(for: .milliseconds(150))
        XCTAssertEqual(calls.seen.count, asked, "ready: no more asking")
    }

    func testAtHomeItIsStillTheDelete() async {
        let house = FakeAwayHouse()
        let calls = AwayCalls()
        let (m, keys, _) = await enrolledModel(house, calls: calls)
        m.controller.homeChanged(atHome: true)
        await m.turnOff()
        XCTAssertEqual(calls.seen, ["DELETE /api/away/enroll"])
        XCTAssertNil(keys.enrolment)
        let received = await house.received
        XCTAssertTrue(received.isEmpty)
    }
}

// MARK: - core-0092: the offer, on a profile claim and after pairing

@MainActor
final class AwayOfferTests: XCTestCase {

    private func offered(house state: String, atHome: Bool = true, enrolled: Bool = false,
                         moment: AwayModel.OfferMoment = .profileClaimed) async -> (Bool, AwayCalls) {
        let house = FakeAwayHouse()
        let calls = AwayCalls()
        calls.answer("GET /api/away/status", #"{"house":"\#(state)","enrolled":false,"state":null}"#)
        let keys = AwayKeyStore()
        if enrolled { keys.keep(await fakeEnrolment(house: house, server: home)) }
        let (m, _) = awayModel(house, keys: keys, calls: calls)
        m.controller.homeChanged(atHome: atHome)
        await m.offer(after: moment)
        return (m.offerUp, calls)
    }

    func testTheWordsAndButtons() {
        XCTAssertEqual(AwayStrings.offer, "Chat with your house when you're away? You can turn this off any time.")
        XCTAssertEqual(AwayStrings.offerYes, "Yes")
        XCTAssertEqual(AwayStrings.offerNo, "Not now")
    }

    func testOfferedOnAClaimAndAfterPairingWhenTheHouseHasItOn() async {
        let (claim, calls) = await offered(house: "on")
        XCTAssertTrue(claim)
        XCTAssertEqual(calls.seen, ["GET /api/away/status"], "the house is asked first")
        let (paired, _) = await offered(house: "on", moment: .paired)
        XCTAssertTrue(paired)
    }

    func testNotOfferedWhenTheHouseHasItOffOrNoInternet() async {
        let (off, _) = await offered(house: "away_off")
        XCTAssertFalse(off)
        let (internet, _) = await offered(house: "internet_off")
        XCTAssertFalse(internet)
    }

    func testNotOfferedAwayOrWhenSetUpOrWhenTheStatusIsRefused() async {
        let (away, awayCalls) = await offered(house: "on", atHome: false)
        XCTAssertFalse(away)
        XCTAssertTrue(awayCalls.seen.isEmpty, "not on the home network: nothing asked")
        let (setUp, setUpCalls) = await offered(house: "on", enrolled: true)
        XCTAssertFalse(setUp)
        XCTAssertTrue(setUpCalls.seen.isEmpty)
        let house = FakeAwayHouse()
        let calls = AwayCalls()
        calls.answers["GET /api/away/status"] = .failure(.refused(ApiFailure(status: 403, message: "",
                                                                           body: #"{"code":"lan_only"}"#)))
        let (m, _) = awayModel(house, calls: calls)
        await m.offer(after: .profileClaimed)
        XCTAssertFalse(m.offerUp)
    }

    /// A claim at a house where this phone is already enrolled never offers
    /// again: by its own keys, or by the house's word.
    func testNotOfferedAgainAfterAClaimWhenAlreadyEnrolledThere() async {
        let house = FakeAwayHouse()
        let calls = AwayCalls()
        calls.answer("GET /api/away/status", #"{"house":"on","enrolled":true,"state":"ready"}"#)
        let keys = AwayKeyStore()
        let (m, _) = awayModel(house, keys: keys, calls: calls)
        m.controller.homeChanged(atHome: true)
        await m.offer(after: .profileClaimed)
        XCTAssertFalse(m.offerUp, "the house says it is enrolled: no offer")
        keys.keep(await fakeEnrolment(house: house, server: home))
        for _ in 0..<3 {
            await m.offer(after: .profileClaimed)
            XCTAssertFalse(m.offerUp, "enrolled here: no offer after a claim")
        }
    }

    func testOncePerClaimAndNotNowLeavesSettingsAsTheWayIn() async {
        let house = FakeAwayHouse()
        let calls = AwayCalls()
        calls.answer("GET /api/away/status", #"{"house":"on","enrolled":false,"state":null}"#)
        let (m, _) = awayModel(house, calls: calls)
        await m.offer(after: .profileClaimed)
        await m.offer(after: .profileClaimed)
        XCTAssertTrue(m.offerUp)
        XCTAssertEqual(calls.seen.count, 1, "one offer up at a time")
        m.offerAnswered(false)
        XCTAssertFalse(m.offerUp)
        XCTAssertFalse(m.enrolled)
        XCTAssertFalse(calls.seen.contains("POST /api/away/enroll"))
        // The next claim is a new moment.
        await m.offer(after: .profileClaimed)
        XCTAssertTrue(m.offerUp)
    }

    func testYesEnrols() async {
        let house = FakeAwayHouse()
        let calls = AwayCalls()
        calls.answer("GET /api/away/status", #"{"house":"on","enrolled":false,"state":null}"#)
        calls.answer("POST /api/away/enroll", enrolAnswer(house, state: "starting"))
        let (m, _) = awayModel(house, calls: calls)
        await m.offer(after: .profileClaimed)
        m.offerAnswered(true)
        let on = await awayEventually { m.enrolled }
        XCTAssertTrue(on)
        XCTAssertEqual(m.line, AwayStrings.gettingReady)
    }
}

// MARK: - core-0098: a failed send is marked under itself; retry reuses client_id

@MainActor
final class AwayFailedSendTests: XCTestCase {

    private func model(_ link: AwaySendLockTests.ScriptedLink, newChat: Bool = false) -> ChatModel {
        let store = InMemoryShellStore(serverURL: home, token: "household-abc")
        let container = AppContainer(store: store, vault: TokenVault(items: InMemoryKeychain()), lock: HouseholdLock(),
                                     clock: { 0 }, configuration: StubURLProtocol.session(timeout: 1))
        let m = ChatModel(in: container, deviceID: "ios-1", pins: ChatPinBook(place: SavedStateBox()))
        m.useAway(link)
        if newChat { m.startNewChat() } else { m.open(thread: 5, title: "t") }
        return m
    }

    func testTheFailureGoesUnderTheMessageWithTapToRetry() async {
        XCTAssertEqual(AwayStrings.notSent, "Not sent. Tap to retry")
        let link = AwaySendLockTests.ScriptedLink()
        link.script = [{ throw AwayErr(code: "unavailable") }]
        let m = model(link)
        XCTAssertTrue(m.send("turn on the porch light"))
        let ended = await awayEventually { !m.sending }
        XCTAssertTrue(ended)
        XCTAssertEqual(m.transcript.messages.count, 1, "no reply bubble for a message the house never got")
        let mine = m.transcript.messages[0]
        XCTAssertEqual(mine.content, "turn on the porch light")
        XCTAssertEqual(mine.notSent, AwayStrings.unavailable, "why, directly under the message")
        XCTAssertNil(m.toast, "nothing at the top of the chat")
    }

    func testTapToRetrySendsItAgainWithTheSameClientID() async {
        let link = AwaySendLockTests.ScriptedLink()
        link.script = [{ throw AwayClosed.lost }]
        let m = model(link)
        XCTAssertTrue(m.send("dim the kitchen"))
        _ = await awayEventually { !m.sending }
        let failed = m.transcript.messages[0]
        XCTAssertNotNil(failed.notSent)
        XCTAssertTrue(m.retryUnsent(failed))
        let done = await awayEventually { !m.sending && link.sent.count == 2 }
        XCTAssertTrue(done)
        XCTAssertEqual(link.sent[0].0, link.sent[1].0, "the same client_id: the house answers it once")
        XCTAssertEqual(link.sent[1].1, "dim the kitchen")
        XCTAssertFalse(m.transcript.messages.contains { $0.notSent != nil }, "no marker left")
        XCTAssertFalse(m.retryUnsent(failed), "sent now: nothing to retry")
    }

    func testANewChatsRetryIsStillANewChat() async {
        let link = AwaySendLockTests.ScriptedLink()
        link.script = [{ throw AwayClosed.lost }]
        let m = model(link, newChat: true)
        XCTAssertTrue(m.send("hello"))
        _ = await awayEventually { !m.sending }
        XCTAssertTrue(m.newChat)
        XCTAssertTrue(m.retryUnsent(m.transcript.messages[0]))
        let done = await awayEventually { !m.sending && link.sent.count == 2 }
        XCTAssertTrue(done)
        XCTAssertEqual(m.openThread, 5, "the chat the house made")
    }

    func testTapToRetryOnlyWhereARetryCanWork() async {
        for (error, retryable) in [
            (AwayErr(code: "busy") as any Error, true), (AwayErr(code: "rate"), true),
            (AwayErr(code: "unavailable"), true), (AwayErr(code: "internal"), true),
            (AwayClosed.lost, true), (AwayClosed.timedOut, true), (AwayTransportError.unreachable("x"), true),
            (AwayErr(code: "too_large"), false), (AwayErr(code: "unsupported_picture"), false),
            (AwayErr(code: "forbidden"), false), (AwayErr(code: "too_long"), false),
            (AwayClosed.bye("revoked"), false),
        ] {
            XCTAssertEqual(AwayStrings.retryable(error), retryable, "\(error)")
        }
        let link = AwaySendLockTests.ScriptedLink()
        link.script = [{ throw AwayErr(code: "forbidden", detail: "This chat isn't yours to write in.") }]
        let m = model(link)
        XCTAssertTrue(m.send("hello"))
        _ = await awayEventually { !m.sending }
        let failed = m.transcript.messages[0]
        XCTAssertEqual(failed.notSent, "This chat isn't yours to write in.")
        XCTAssertFalse(failed.notSentRetryable)
        XCTAssertFalse(m.retryUnsent(failed), "no retry that can't work")
    }

    func testTheSendWaitsOutRetryAfter() async {
        let link = AwaySendLockTests.ScriptedLink()
        link.script = [{ throw AwayErr(code: "rate", detail: "", retryAfter: 1) }]
        let m = model(link)
        XCTAssertTrue(m.send("one"))
        _ = await awayEventually { !m.sending }
        XCTAssertTrue(m.awayWaiting)
        XCTAssertFalse(m.canSend, "the send button waits")
        XCTAssertFalse(m.send("two"))
        let free = await awayEventually(3) { !m.awayWaiting }
        XCTAssertTrue(free)
        XCTAssertTrue(m.canSend)
    }

    func testAnUnsentMessageOutlivesAReloadOfTheChat() {
        var t = ChatTranscript()
        t.beginSend(content: "hello", atISO: "2026-11-29T10:00:00Z")
        let ordinal = t.failSend("Can't reach your house.")
        XCTAssertNotNil(ordinal)
        t.load([ChatMessage(id: 1, role: "assistant", content: "earlier")], thisDeviceID: "ios-1")
        XCTAssertEqual(t.messages.map(\.content), ["earlier", "hello"])
        XCTAssertEqual(t.messages.last?.notSent, "Can't reach your house.")
    }
}

// MARK: - core-0099, core-0103, core-0104 on the away path

@MainActor
final class AwayChatExtrasTests: XCTestCase {

    func testALookupCardIsReadFromItsStats() throws {
        let row = try DomovoiClient.decode(Data(#"""
        {"id":3,"role":"assistant","content":"May I look this up online? I'd search Wikipedia for \"tides\".",
         "stats":{"model_role":"lookup","lookup_card":{"id":"x","kind":"search","query":"tides","destination":"Wikipedia","state":"pending"}}}
        """#.utf8), as: ChatMessage.self)
        XCTAssertEqual(row.stats?.hasLookupCard, true)
        let plain = try DomovoiClient.decode(Data(#"{"id":4,"role":"assistant","content":"hi","stats":{"lookup_card":null}}"#.utf8),
                                             as: ChatMessage.self)
        XCTAssertEqual(plain.stats?.hasLookupCard, false)
        XCTAssertEqual(AwayStrings.lookupAtHome, "Looking things up online works when you're home.")
    }

    func testTheAiOffSentenceIsRecognisedInTheBodyToo() {
        let sentence = "AI is off on this house, so I can only do house commands, like timers, music and announcements."
        XCTAssertTrue(isAiOffRefusal(status: 409, refusal: nil, body: #"{"detail":"\#(sentence)"}"#))
        XCTAssertTrue(isAiOffRefusal(status: 409, refusal: nil,
                                     body: #"{"detail":"The AI is turned off on this house, so I can only do house commands."}"#))
        XCTAssertFalse(isAiOffRefusal(status: 409, refusal: nil, body: #"{"detail":"still answering"}"#))
        XCTAssertEqual(ChatStrings.aiOffNotice, sentence)
    }

    func testAStreamedAiOffErrorIsTheReplyInWords() {
        var t = ChatTranscript()
        t.beginSend(content: "what's a tide?", atISO: "2026-11-29T10:00:00Z")
        t.apply(ServerEvent(name: "error", data: #"{"detail":"AI is off on this house.","code":"ai_off"}"#))
        t.finishStream(atISO: "2026-11-29T10:00:01Z")
        XCTAssertEqual(t.messages.last?.content, "AI is off on this house.")
        XCTAssertNil(t.messages.last?.error)
    }

    func testYesNoAwaySendsTheWord() async {
        let link = AwaySendLockTests.ScriptedLink()
        let store = InMemoryShellStore(serverURL: home, token: "household-abc")
        let container = AppContainer(store: store, vault: TokenVault(items: InMemoryKeychain()), lock: HouseholdLock(),
                                     clock: { 0 }, configuration: StubURLProtocol.session(timeout: 1))
        let m = ChatModel(in: container, deviceID: "ios-1", pins: ChatPinBook(place: SavedStateBox()))
        link.history = #"""
        {"messages":[{"id":1,"role":"user","content":"announce dinner"},
                     {"id":2,"role":"assistant","content":"Should I? Say yes or no.","stats":{"yes_no":true,"expect_followup":true}}]}
        """#
        m.useAway(link)
        m.open(thread: 5, title: "t")
        let asked = await awayEventually { m.transcript.messages.last?.stats?.yesNo == true }
        XCTAssertTrue(asked)
        guard asked, let question = m.transcript.messages.last else { return }
        XCTAssertTrue(m.offersYesNo(question))
        XCTAssertTrue(m.answerYesNo(false))
        _ = await awayEventually { !m.sending }
        XCTAssertEqual(link.sent.last?.1, "no")
    }
}

// MARK: - R7-TOR-4: a stop that found nothing running still wins

/// A gate a test opens once; every waiter, before or after, goes on.
private final class AwayTestGate: @unchecked Sendable {
    private let lock = NSLock()
    private var opened = false
    private var waiters: [CheckedContinuation<Void, Never>] = []

    func wait() async {
        await withCheckedContinuation { (c: CheckedContinuation<Void, Never>) in
            lock.lock()
            if opened {
                lock.unlock()
                c.resume()
            } else {
                waiters.append(c)
                lock.unlock()
            }
        }
    }

    func open() {
        lock.lock()
        opened = true
        let all = waiters
        waiters = []
        lock.unlock()
        all.forEach { $0.resume() }
    }
}

/// A transport that holds each open at a gate (the moment between a
/// session's cancellation check and the transport's own open), then hands it
/// to `inner`, or to a fake house when there is no inner one. Notes stops.
private final class GatedTransport: AwayTransport, @unchecked Sendable {
    let gate = AwayTestGate()
    let entered = AwayTestGate()
    private let inner: (any AwayTransport)?
    private let house: FakeAwayHouse?
    private let lock = NSLock()
    private var _stops = 0
    var stops: Int { lock.lock(); defer { lock.unlock() }; return _stops }

    init(inner: any AwayTransport) { self.inner = inner; house = nil }
    init(house: FakeAwayHouse) { inner = nil; self.house = house }

    var available: Bool { true }

    func open(_ endpoint: AwayEndpoint, clientAuth: AwayClientAuthKey) async throws -> any AwayByteStream {
        entered.open()
        await gate.wait()
        if let inner { return try await inner.open(endpoint, clientAuth: clientAuth) }
        let (phone, houseEnd) = AwayPipeEnd.pair()
        await house!.serve(houseEnd)
        return phone
    }

    private func countStop() { lock.lock(); _stops += 1; lock.unlock() }

    func stop() async {
        countStop()
        await inner?.stop()
    }
}

final class AwayStopRaceTests: XCTestCase {

    private func dirs() -> AwayTorDirectories {
        AwayTorDirectories(root: FileManager.default.temporaryDirectory
            .appendingPathComponent("away-tor-\(UUID().uuidString)", isDirectory: true))
    }

    private let endpoint = AwayEndpoint(onion: String(repeating: "c", count: 56) + ".onion", port: 80)
    private let key = AwayClientAuthKey(privateKey: Data(count: 32))

    /// An open still queued behind a bootstrap when the stop came: the stop
    /// found only the first start to stop, and the queued open must not
    /// bootstrap a second Tor afterwards.
    func testAnOpenQueuedBeforeAStopStartsNothingAfterIt() async throws {
        let engine = SlowEngine()
        let d = dirs()
        defer { try? FileManager.default.removeItem(at: d.root) }
        let transport = EngineAwayTransport(engine: engine, directories: d)
        let endpoint = endpoint, key = key
        let first = Task { try await transport.open(endpoint, clientAuth: key) }
        await withCheckedContinuation { c in DispatchQueue.global().async { engine.started.wait(); c.resume() } }
        let queued = Task { try await transport.open(endpoint, clientAuth: key) }
        try await Task.sleep(for: .milliseconds(50))
        await transport.stop()
        engine.release.signal()
        for task in [first, queued] {
            do {
                _ = try await task.value
                XCTFail("an open from before the stop opened a stream")
            } catch {
                XCTAssertEqual(error as? AwayTransportError, .stopped)
            }
        }
        XCTAssertEqual(engine.log, ["start", "stop", "started", "stop"],
                       "one Tor started and stopped; the queued open started none")
        // A later open starts Tor as usual.
        engine.blockStart = false
        let stream = try await transport.open(endpoint, clientAuth: key)
        await stream.close()
        XCTAssertEqual(engine.log.suffix(3), ["start", "started", "open"])
        await transport.stop()
    }

    /// The generation an open took before it queued moved on: the start
    /// does nothing and says stopped.
    func testAMovedGenerationMakesStartAndOpenStop() async throws {
        let engine = SlowEngine()
        engine.blockStart = false
        let d = dirs()
        defer { try? FileManager.default.removeItem(at: d.root) }
        let transport = EngineAwayTransport(engine: engine, directories: d)
        let asked = transport.currentGeneration()
        await transport.stop()
        XCTAssertEqual(transport.startAndOpen(engine: engine, dirs: d, endpoint: endpoint, asked: asked), .stopped)
        XCTAssertEqual(engine.log, [], "nothing started for an open from before the stop")
        // The generation as it is now: Tor starts and the stream opens.
        guard case .fd(let fd) = transport.startAndOpen(engine: engine, dirs: d, endpoint: endpoint,
                                                        asked: transport.currentGeneration()) else {
            return XCTFail("the current generation didn't open")
        }
        await FdAwayByteStream(fileDescriptor: fd).close()
        XCTAssertEqual(engine.log, ["start", "started", "open"])
        await transport.stop()
    }

    /// A caller already cancelled (its session stopped) opens nothing.
    func testACancelledOpenStartsNothing() async {
        let engine = SlowEngine()
        engine.blockStart = false
        let d = dirs()
        defer { try? FileManager.default.removeItem(at: d.root) }
        let transport = EngineAwayTransport(engine: engine, directories: d)
        let endpoint = endpoint, key = key
        let task = Task { () throws -> any AwayByteStream in
            try? await Task.sleep(for: .seconds(5))
            return try await transport.open(endpoint, clientAuth: key)
        }
        task.cancel()
        do {
            _ = try await task.value
            XCTFail("a cancelled open opened")
        } catch {
            XCTAssertEqual(error as? AwayTransportError, .stopped)
        }
        XCTAssertEqual(engine.log, [])
    }

    /// The reviewer's case: a session's connect waits for the previous
    /// session's stop; this session is stopped meanwhile, and its stop
    /// reaches the transport before the connect's open does, so it finds
    /// nothing running. The open that follows must leave Tor stopped.
    func testAStopDuringTheWaitForAnEarlierStopLeavesTheTransportStopped() async throws {
        let engine = SlowEngine()
        engine.blockStart = false
        let d = dirs()
        defer { try? FileManager.default.removeItem(at: d.root) }
        let gated = GatedTransport(inner: EngineAwayTransport(engine: engine, directories: d))
        let house = FakeAwayHouse()
        let earlierStop = AwayTestGate()
        let earlier = Task { await earlierStop.wait() }
        let session = AwaySession(enrolment: await fakeEnrolment(house: house), transport: gated,
                                  version: "1.5.0", handshakeTimeout: 1, after: earlier)
        let connecting = Task { try await session.connection() }
        // The earlier stop finishes; the connect is past its cancellation
        // check and on its way into the transport.
        earlierStop.open()
        await gated.entered.wait()
        // Now this session is stopped: the transport has nothing to stop.
        // (The session's stop then waits for the connect, so it runs on.)
        let stopping = Task { await session.stop() }
        let reached = await awayEventuallyOff { gated.stops == 1 }
        XCTAssertTrue(reached)
        XCTAssertEqual(engine.log, [], "the stop found nothing running")
        gated.gate.open()
        await stopping.value
        do {
            _ = try await connecting.value
            XCTFail("a stopped session connected")
        } catch {}
        XCTAssertFalse(engine.log.contains("start"), "Tor wasn't started after the stop: \(engine.log)")
    }

    /// A connect whose open finished after its session was stopped closes
    /// what it opened and stops the transport.
    func testAConnectThatLandsAfterTheStopStopsTheTransport() async throws {
        let house = FakeAwayHouse()
        let gated = GatedTransport(house: house)
        let session = AwaySession(enrolment: await fakeEnrolment(house: house), transport: gated, version: "1.5.0")
        let connecting = Task { try await session.connection() }
        await gated.entered.wait()
        let stopping = Task { await session.stop() }
        let reached = await awayEventuallyOff { gated.stops == 1 }
        XCTAssertTrue(reached)
        gated.gate.open()
        await stopping.value
        XCTAssertEqual(gated.stops, 2, "the session's stop waited for the late open and stopped the transport again")
        do {
            _ = try await connecting.value
            XCTFail("a stopped session handed back a connection")
        } catch {
            XCTAssertEqual(error as? AwayClosed, .closedHere)
        }
    }

    /// The old session's open lands late, after the next session was made:
    /// the late stop comes before the new session's open, so the new
    /// session's Tor keeps running (the coordinator's R7-TOR-4 follow-up).
    func testALateOpenOfTheOldSessionNeverStopsTheNewSessionsTor() async throws {
        let house = FakeAwayHouse()
        let transport = LateFirstOpenTransport(house: house)
        let enrolment = await fakeEnrolment(house: house)
        let old = AwaySession(enrolment: enrolment, transport: transport, version: "1.5.0")
        let oldConnect = Task { try await old.connection() }
        await transport.firstEntered.wait()
        // The controller's hard stop: the old session's stop, and a new
        // session that waits for it.
        let oldStop = Task { await old.stop() }
        let new = AwaySession(enrolment: enrolment, transport: transport, version: "1.5.0", after: oldStop)
        let newConnect = Task { try await new.connection() }
        let firstStop = await awayEventuallyOff { transport.log == ["open", "stop"] }
        XCTAssertTrue(firstStop, "\(transport.log)")
        // The old open lands now.
        transport.firstGate.open()
        let connection = try await newConnect.value
        let isOpen = await connection.isOpen
        XCTAssertTrue(isOpen, "the new session connected")
        XCTAssertEqual(transport.log, ["open", "stop", "stop", "open"],
                       "the old session's late stop came before the new session's open")
        XCTAssertTrue(transport.running, "the new session's Tor is still running")
        do {
            _ = try await oldConnect.value
            XCTFail("the old session connected")
        } catch {}
        await new.stop()
        XCTAssertFalse(transport.running)
    }
}

/// Polls off the main actor until `condition` holds or `timeout` passes: the
/// 30 s positive-wait ceiling of ``awayEventually(_:_:)``, for the same reason.
private func awayEventuallyOff(_ timeout: Double = 30, _ condition: () -> Bool) async -> Bool {
    let end = Date().addingTimeInterval(timeout)
    while Date() < end {
        if condition() { return true }
        try? await Task.sleep(for: .milliseconds(10))
    }
    return condition()
}

/// A stand-in Tor that is "running" from an open until a stop. Its first
/// open waits at a gate (an old session's open that lands late); later ones
/// go straight through. Every stream goes to a fake house.
private final class LateFirstOpenTransport: AwayTransport, @unchecked Sendable {
    let house: FakeAwayHouse
    let firstGate = AwayTestGate()
    let firstEntered = AwayTestGate()
    private let lock = NSLock()
    private var _log: [String] = []
    private var _running = false
    private var opens = 0

    init(house: FakeAwayHouse) { self.house = house }

    var log: [String] { lock.lock(); defer { lock.unlock() }; return _log }
    var running: Bool { lock.lock(); defer { lock.unlock() }; return _running }
    var available: Bool { true }

    private func begin() -> Bool {
        lock.lock(); defer { lock.unlock() }
        opens += 1
        _log.append("open")
        return opens == 1
    }

    private func set(running: Bool, note: String?) {
        lock.lock(); defer { lock.unlock() }
        _running = running
        if let note { _log.append(note) }
    }

    func open(_ endpoint: AwayEndpoint, clientAuth: AwayClientAuthKey) async throws -> any AwayByteStream {
        if begin() {
            firstEntered.open()
            await firstGate.wait()
        }
        set(running: true, note: nil)
        let (phone, houseEnd) = AwayPipeEnd.pair()
        await house.serve(houseEnd)
        return phone
    }

    func stop() async { set(running: false, note: "stop") }
}

/// The Android delta pass's question for the iPhone: a hard stop (a server
/// switch or forget, keysChanged) while a connect is on its way into the
/// transport. Here the enrolment belongs to the session (read once, when the
/// controller made it) and a hard stop drops the session and its link at
/// once, so nothing can reach the old house's connection afterwards; this
/// checks the old connect, landing late, is closed and Tor is stopped.
@MainActor
final class AwayHardStopTests: XCTestCase {

    private final class Box { var server = home }

    func testAServerSwitchDuringAConnectLeavesNothingOfTheOldHouse() async {
        let house = FakeAwayHouse()
        let keys = AwayKeyStore()
        keys.keep(await fakeEnrolment(house: house, server: home))
        let gated = GatedTransport(house: house)
        let box = Box()
        let c = AwayChatController(keys: keys, transport: gated, version: "1.5.0", server: { box.server })
        c.homeChanged(atHome: false)
        c.chatOpened()
        await gated.entered.wait()
        // The person switches to a house this phone has no away keys for.
        box.server = "http://192.168.1.30:6369"
        c.keysChanged()
        XCTAssertNil(c.link, "the old house's link is gone at once")
        XCTAssertFalse(c.running)
        let stopped = await awayEventually { gated.stops == 1 }
        XCTAssertTrue(stopped, "the old session's stop reached the transport")
        // Now the old connect's open lands.
        gated.gate.open()
        let late = await awayEventually { gated.stops == 2 }
        XCTAssertTrue(late, "what the late open started is stopped again: \(gated.stops)")
        XCTAssertNil(c.link)
        XCTAssertEqual(c.phase, .off, "the old connect never says ready for the new house")
    }
}

// MARK: - Security's R7 delta: a stop between a connection's checks, and a
// BYE stuck behind a write (R7-TOR-5)

final class AwayStopDeltaTests: XCTestCase {

    /// A stop while ``AwaySession/connection()`` asks the current
    /// connection whether it is open: the stop never sees a connect started
    /// after that, so none starts.
    func testAStopWhileAskingTheConnectionStartsNoConnect() async throws {
        let house = FakeAwayHouse()
        let transport = FakeAwayTransport(house: house)
        let held = AwayTestGate()
        let release = DispatchSemaphore(value: 0)
        // Whatever way this test ends, the sink's thread is let go: a sink
        // blocked for good ties up a thread of the cooperative pool, and a
        // few of those hang every test after (CI's small runners).
        defer { release.signal() }
        // The connection's close sink runs on its actor: holding it there
        // keeps the connection busy, so a caller asking `isOpen` waits.
        let session = AwaySession(enrolment: await fakeEnrolment(house: house), transport: transport,
                                  version: "1.5.0", handshakeTimeout: 1, closed: { _ in
                                      held.open()
                                      release.wait()
                                  })
        _ = try await session.connection()
        XCTAssertEqual(transport.opens, 1)
        await house.hangUp()
        await held.wait()
        let asking = Task { try await session.connection() }
        try? await Task.sleep(for: .milliseconds(150))
        let stopping = Task { await session.stop() }
        try? await Task.sleep(for: .milliseconds(150))
        release.signal()
        await stopping.value
        do {
            _ = try await asking.value
            XCTFail("a stopped session connected")
        } catch {
            XCTAssertEqual(error as? AwayClosed, .closedHere)
        }
        XCTAssertEqual(transport.opens, 1, "no connect started after the stop")
    }

    /// A second caller waiting on the same pending connect gets the stop
    /// too, never the connection.
    func testASecondCallerOnThePendingConnectGetsTheStop() async throws {
        let house = FakeAwayHouse()
        let gated = GatedTransport(house: house)
        let session = AwaySession(enrolment: await fakeEnrolment(house: house), transport: gated, version: "1.5.0")
        let first = Task { try await session.connection() }
        await gated.entered.wait()
        let second = Task { try await session.connection() }
        try? await Task.sleep(for: .milliseconds(150))
        let stopping = Task { await session.stop() }
        let reached = await awayEventuallyOff { gated.stops == 1 }
        XCTAssertTrue(reached)
        gated.gate.open()
        await stopping.value
        for caller in [first, second] {
            do {
                _ = try await caller.value
                XCTFail("a stopped session handed back a connection")
            } catch {
                XCTAssertEqual(error as? AwayClosed, .closedHere)
            }
        }
    }

    /// A write stuck on the wire (a slow onion): the stop stops the
    /// transport first, which ends the stream, so neither Tor's stop nor
    /// the stop itself waits behind the BYE.
    func testAStopWithAWriteStuckOnTheWireStopsTheTransportAtOnce() async throws {
        let house = FakeAwayHouse()
        let transport = StuckWireTransport(house: house)
        let session = AwaySession(enrolment: await fakeEnrolment(house: house), transport: transport, version: "1.5.0")
        let connection = try await session.connection()
        transport.stickWrites()
        let request = Task { try await connection.request(.cancel(chatID: 1)) }
        await transport.stuck.wait()
        let started = Date()
        let done = DoneFlag()
        let stopping = Task { await session.stop(); done.set() }
        let quick = await awayEventuallyOff(1.5) { done.value }
        XCTAssertTrue(quick, "the stop waited behind the stuck write")
        XCTAssertEqual(transport.stops, 1)
        await stopping.value
        XCTAssertLessThan(Date().timeIntervalSince(started), AwayConnection.byeWaitSec)
        let open = await connection.isOpen
        XCTAssertFalse(open)
        _ = try? await request.value
    }

    /// Without the transport's stop, a BYE stuck behind a write is cut
    /// short after ``AwayConnection/byeWaitSec``: the close never hangs.
    func testACloseWithAWriteStuckOnTheWireIsCutShort() async throws {
        let house = FakeAwayHouse()
        let transport = StuckWireTransport(house: house)
        let enrolment = await fakeEnrolment(house: house)
        let stream = try await transport.open(enrolment.endpoint, clientAuth: enrolment.clientAuth)
        let connection = AwayConnection(stream: stream, phoneKey: try enrolment.noiseKey(),
                                        housePublicKey: enrolment.houseNoisePublic, version: "1.5.0")
        _ = try await connection.open()
        transport.stickWrites()
        let request = Task { try await connection.request(.cancel(chatID: 1)) }
        await transport.stuck.wait()
        let started = Date()
        await connection.close()
        let took = Date().timeIntervalSince(started)
        XCTAssertGreaterThanOrEqual(took, AwayConnection.byeWaitSec - 0.2)
        XCTAssertLessThan(took, AwayConnection.byeWaitSec + 2)
        let open = await connection.isOpen
        XCTAssertFalse(open)
        XCTAssertEqual(transport.stops, 0)
        _ = try? await request.value
    }
}

private final class DoneFlag: @unchecked Sendable {
    private let lock = NSLock()
    private var done = false
    var value: Bool { lock.lock(); defer { lock.unlock() }; return done }
    func set() { lock.lock(); done = true; lock.unlock() }
}

/// A stand-in Tor whose streams go to a fake house and whose stop ends
/// every stream it opened, as Arti's does. Once ``stickWrites()`` is
/// called, every write hangs on the wire until its stream closes.
private final class StuckWireTransport: AwayTransport, @unchecked Sendable {
    let house: FakeAwayHouse
    let stuck = AwayTestGate()
    private let lock = NSLock()
    private var streams: [StuckStream] = []
    private var _stops = 0
    private var _sticking = false

    init(house: FakeAwayHouse) { self.house = house }

    var available: Bool { true }
    var stops: Int { lock.lock(); defer { lock.unlock() }; return _stops }
    var sticking: Bool { lock.lock(); defer { lock.unlock() }; return _sticking }
    func stickWrites() { lock.lock(); _sticking = true; lock.unlock() }

    private func keep(_ stream: StuckStream) { lock.lock(); streams.append(stream); lock.unlock() }

    private func takeAll() -> [StuckStream] {
        lock.lock(); defer { lock.unlock() }
        _stops += 1
        let all = streams
        streams = []
        return all
    }

    func open(_ endpoint: AwayEndpoint, clientAuth: AwayClientAuthKey) async throws -> any AwayByteStream {
        let (phone, houseEnd) = AwayPipeEnd.pair()
        await house.serve(houseEnd)
        let stream = StuckStream(inner: phone, owner: self)
        keep(stream)
        return stream
    }

    func stop() async {
        for stream in takeAll() { await stream.close() }
    }
}

private final class StuckStream: AwayByteStream, @unchecked Sendable {
    let inner: AwayPipeEnd
    weak var owner: StuckWireTransport?
    private let closedGate = AwayTestGate()

    init(inner: AwayPipeEnd, owner: StuckWireTransport) {
        self.inner = inner
        self.owner = owner
    }

    func read() async throws -> Data { try await inner.read() }

    func write(_ data: Data) async throws {
        if let owner, owner.sticking {
            owner.stuck.open()
            await closedGate.wait()
            throw AwayTransportError.unreachable("closed")
        }
        try await inner.write(data)
    }

    func close() async {
        closedGate.open()
        await inner.close()
    }
}
