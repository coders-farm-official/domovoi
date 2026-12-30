import XCTest
@testable import DomovoiMacKit

/// A client for the core's AI engine routes, in front of InstallerTests'
/// own answers (Ollama's version, health): thread-safe, because the
/// heartbeat reports from its own queue.
final class CoreFake: HTTPClient {
    let inner: FakeHTTP
    let lock = NSLock()
    var stateBody: String?
    var claimStatus = 200
    var posts: [(path: String, body: [String: Any])] = []
    var stateCalls = 0
    /// A core answer for the Nth state call (0-based), else `stateBody`.
    var stateFor: ((Int) -> String?)?

    init(inner: FakeHTTP) { self.inner = inner }

    func get(_ url: String, timeout: TimeInterval) -> HTTPResponse? {
        if url.hasSuffix("/v1/mac/ai-engine") {
            lock.lock(); defer { lock.unlock() }
            let n = stateCalls
            stateCalls += 1
            guard let b = stateFor?(n) ?? stateBody else { return nil }
            return HTTPResponse(status: 200, body: Data(b.utf8))
        }
        return inner.get(url, timeout: timeout)
    }

    func post(_ url: String, json: Data, headers: [String: String], timeout: TimeInterval) -> HTTPResponse? {
        lock.lock(); defer { lock.unlock() }
        let path = url.components(separatedBy: "/v1/mac/ai-engine").last ?? url
        let body = (try? JSONSerialization.jsonObject(with: json)) as? [String: Any] ?? [:]
        posts.append((path, body))
        if path == "/claim" {
            return claimStatus == 200 ? HTTPResponse(status: 200, body: Data(#"{"ok":true,"claim":"tok-1"}"#.utf8)) : HTTPResponse(status: claimStatus)
        }
        return HTTPResponse(status: 200)
    }

    var reports: [[String: Any]] { lock.lock(); defer { lock.unlock() }; return posts.filter { $0.path == "/report" }.map(\.body) }
    var phases: [String] { reports.compactMap { $0["phase"] as? String } }
    var result: [String: Any]? { reports.last { $0["outcome"] != nil } }
}

/// Whether the new Ollama answers (a test turns it off).
nonisolated(unsafe) var aiNewServes = true
/// Whether the old Ollama answers (a test turns it off).
nonisolated(unsafe) var aiOldServes = true
/// The uids lsof shows listening on the core's port (nil: lsof fails).
nonisolated(unsafe) var aiListenerUIDs: [Int]? = [4242]
/// More listeners (uid, address) lsof shows, beyond the 127.0.0.1 ones.
nonisolated(unsafe) var aiListenerExtra: [(Int, String)] = []

/// The AI engine's update (AIEngine.swift) and the repair rule that goes
/// with it, through InstallerTests' fakes (a system install into a
/// temporary root).
extension InstallerTests {
    static let requestID = "0123456789abcdef"
    static let waiting = #"{"schema":1,"request":{"id":"0123456789abcdef","at":"2026-12-30T10:00:00Z"},"busy":false}"#

    /// A system install at 0.34.4, then a package that pins `newVersion`.
    /// Ollama's answer follows the job file: the version in the folder it runs.
    func aiEngineHouse(internet: String = "always", newVersion: String? = "0.35.0") throws -> (AIEngineUpdater, CoreFake) {
        _ = try systemRoot()
        aiNewServes = true
        aiOldServes = true
        aiListenerUIDs = [4242]
        aiListenerExtra = []
        AIEngineUpdater.lookupUID = { _ in 4242 }
        runner.on { c in
            guard c.executable == "/usr/sbin/lsof", c.arguments.contains("-iTCP:\(Ports.real.core)") else { return nil }
            guard let uids = aiListenerUIDs else { return CommandResult(status: 1, stderr: "lsof: WARNING") }
            let all = uids.map { ($0, "127.0.0.1") } + aiListenerExtra
            if all.isEmpty { return CommandResult(status: 1) }
            return CommandResult(status: 0, stdout: all.enumerated().map { "p\(100 + $0.offset)\nu\($0.element.0)\nn\($0.element.1):\(Ports.real.core)\n" }.joined())
        }
        // The package's own files (share/), which the installed helper reads, are the test's share.
        for d in ["installer", "launchd"] {
            try FileManager.default.createSymbolicLink(at: layout.share.appendingPathComponent(d), withDestinationURL: share.appendingPathComponent(d))
        }
        var o = try options()
        o.internet = internet
        try installer(o).run()
        if let v = newVersion { try rewritePins(ollama: v) }
        return (try updater(), try coreFake())
    }

    var ollamaPort: Int { system ? Ports.real.ollama : 11500 }

    func coreFake() throws -> CoreFake {
        let core = CoreFake(inner: http)
        let was = http.handler
        http.handler = { [unowned self] url in
            if url.hasSuffix(":\(self.ollamaPort)/api/version") {
                guard self.launchd.loaded[Labels.ollama]?.running == true else { return nil }
                let new = self.jobRunsNew()
                if new && !aiNewServes { return nil }
                if !new && !aiOldServes { return nil }
                return HTTPResponse(status: 200, body: Data(#"{"version":"\#(new ? "0.35.0" : "0.34.4")"}"#.utf8))
            }
            return was?(url)
        }
        return core
    }

    /// Whether the installed job file runs the 0.35.0 folder.
    func jobRunsNew() -> Bool {
        ((try? String(contentsOf: layout.plist(Labels.ollama), encoding: .utf8)) ?? "").contains("/0.35.0/ollama")
    }

    func updater(heartbeat: Double = 3600) throws -> AIEngineUpdater {
        let u = AIEngineUpdater(layout: layout, runner: runner, fileOps: fileOps, http: http, sleeper: sleeper, corePort: Ports.real.core,
                                log: { [unowned self] in self.progress.log($0) })
        u.trust = { _ in true }
        u.heartbeatEvery = heartbeat
        return u
    }

    /// An updater whose core is `core` (tests set it on the instance).
    func run(_ u: AIEngineUpdater, _ core: CoreFake) -> AIEngineOutcome? {
        let real = AIEngineUpdater(layout: layout, runner: runner, fileOps: fileOps, http: core, sleeper: sleeper, corePort: Ports.real.core,
                                   log: { [unowned self] in self.progress.log($0) })
        real.trust = u.trust
        real.heartbeatEvery = u.heartbeatEvery
        real.takeLock = u.takeLock
        real.updateWait = u.updateWait
        real.quietWait = u.quietWait
        real.freeBytes = u.freeBytes
        return real.pollOnce()
    }

    func record() throws -> InstallRecord { try XCTUnwrap(RecordStore.load(layout.installRecord)) }
    var oldDir: URL { layout.ollamaDir(version: "0.34.4") }
    var newDir: URL { layout.ollamaDir(version: "0.35.0") }
    func curlCount() -> Int { runner.ran("curl").count }

    // ─── the update ────────────────────────────────────────────────────

    func testPollClaimEachPhaseThenOk() throws {
        let (u, core) = try aiEngineHouse()
        try #"{"schema":1,"version":"1.2.0","commit":"\#(String(repeating: "b", count: 40))","repo_url":"https://example.org/d.git","tag":"v1.2.0"}"#
            .write(to: layout.share.appendingPathComponent("build.json"), atomically: true, encoding: .utf8)
        core.stateBody = Self.waiting
        XCTAssertEqual(run(u, core), .ok)
        XCTAssertEqual(core.posts.first?.path, "/claim")
        XCTAssertEqual(core.posts.first?.body["request_id"] as? String, Self.requestID)
        XCTAssertEqual(core.phases, ["downloading", "unpacking", "switching"])
        for r in core.reports { XCTAssertEqual(r["claim"] as? String, "tok-1"); XCTAssertEqual(r["request_id"] as? String, Self.requestID) }
        XCTAssertEqual(core.result?["outcome"] as? String, "ok")
        // What runs, and what the record says.
        XCTAssertTrue(jobRunsNew())
        let rec = try record()
        XCTAssertEqual(rec.ollamaVersion, "0.35.0")
        XCTAssertEqual(rec.ollamaFolder, newDir.path)
        XCTAssertTrue(FileManager.default.isExecutableFile(atPath: newDir.appendingPathComponent("ollama").path))
        XCTAssertFalse(FileManager.default.fileExists(atPath: oldDir.path), "the old folder is removed")
        XCTAssertFalse(rec.has(.tree, path: oldDir.path))
        XCTAssertTrue(rec.has(.tree, path: newDir.path))
        // side.json again, still saying the pin.
        let side = try XCTUnwrap(JSONSerialization.jsonObject(with: XCTUnwrap(guestFiles[HostFiles.sideFile])) as? [String: Any])
        XCTAssertEqual((side["ai_engine"] as? [String: Any])?["version"] as? String, "0.35.0")
        XCTAssertEqual(side["version"] as? String, "1.2.0")
    }

    func testAClaimThatIsRefusedRunsNothing() throws {
        let (u, core) = try aiEngineHouse()
        core.stateBody = Self.waiting
        core.claimStatus = 409
        func others() -> Int { runner.calls.filter { !($0.executable + $0.arguments.joined()).contains("limactl") && $0.executable != "/usr/sbin/lsof" }.count }
        let before = others()
        XCTAssertNil(run(u, core))
        XCTAssertEqual(core.posts.map(\.path), ["/claim"], "no report: it isn't ours")
        XCTAssertEqual(others(), before, "nothing ran (but the look at whether the VM runs)")
        XCTAssertFalse(FileManager.default.fileExists(atPath: newDir.path))
    }

    func testNoRequestAndABusyCoreMeanNothingIsClaimed() throws {
        let (u, core) = try aiEngineHouse()
        core.stateBody = #"{"schema":1,"request":null,"busy":false}"#
        XCTAssertNil(run(u, core))
        core.stateBody = #"{"schema":1,"request":{"id":"0123456789abcdef","at":null},"busy":true}"#
        XCTAssertNil(run(u, core))
        core.stateBody = nil
        XCTAssertNil(run(u, core), "the core not answering")
        XCTAssertTrue(core.posts.isEmpty)
    }

    func testAChecksumMismatchSwapsNothing() throws {
        let (u, core) = try aiEngineHouse()
        // The pin names a file the download isn't.
        let pins = layout.share.appendingPathComponent("installer/pins.conf")
        let text = try String(contentsOf: pins, encoding: .utf8)
            .replacingOccurrences(of: "OLLAMA_SHA256=\(sha(blobs["ollama"]!))", with: "OLLAMA_SHA256=\(sha(Data("another".utf8)))")
        try text.write(to: pins, atomically: true, encoding: .utf8)
        core.stateBody = Self.waiting
        runner.calls = []
        guard case .failed(let why)? = run(u, core) else { return XCTFail("should fail") }
        XCTAssertTrue(why.contains("checksum"), why)
        XCTAssertEqual(core.result?["outcome"] as? String, "failed")
        XCTAssertEqual(core.result?["reason"] as? String, why)
        XCTAssertTrue(runner.ran("tar").isEmpty, "nothing unpacked")
        XCTAssertFalse(FileManager.default.fileExists(atPath: newDir.path))
        XCTAssertFalse(jobRunsNew())
        XCTAssertEqual(try record().ollamaVersion, "0.34.4")
        XCTAssertTrue(FileManager.default.fileExists(atPath: oldDir.path))
        XCTAssertFalse(core.phases.contains("switching"))
    }

    func testANewOllamaThatDoesNotAnswerPutsTheOldOneBack() throws {
        let (u, core) = try aiEngineHouse()
        aiNewServes = false
        core.stateBody = Self.waiting
        guard case .failed(let why)? = run(u, core) else { return XCTFail("should fail") }
        XCTAssertTrue(why.contains("went back to the one it had"), why)
        XCTAssertEqual(core.result?["outcome"] as? String, "failed")
        XCTAssertFalse(jobRunsNew(), "the old job file is back")
        XCTAssertEqual(launchd.loaded[Labels.ollama]?.running, true, "the old Ollama runs again")
        XCTAssertFalse(FileManager.default.fileExists(atPath: newDir.path), "the new folder is out of use and removed")
        XCTAssertTrue(FileManager.default.fileExists(atPath: oldDir.path))
        let rec = try record()
        XCTAssertEqual(rec.ollamaVersion, "0.34.4")
        XCTAssertFalse(rec.has(.tree, path: newDir.path))
        XCTAssertTrue(core.phases.contains("switching"))
    }

    func testAHeldBusyLockSaysWaitingUpdateThenGoesAhead() throws {
        let (u, core) = try aiEngineHouse()
        core.stateBody = Self.waiting
        var tries = 0
        u.takeLock = { url in
            tries += 1
            if tries < 3 { throw HelperError("another Domovoi install, repair or uninstall is running") }
            return try BusyLock(url, what: "test")
        }
        XCTAssertEqual(run(u, core), .ok)
        XCTAssertEqual(tries, 3)
        XCTAssertEqual(core.phases, ["downloading", "waiting-update", "unpacking", "switching"])
    }

    func testARealHeldLockIsWaitedForOnlyAWhile() throws {
        let (u, core) = try aiEngineHouse()
        core.stateBody = Self.waiting
        let held = try BusyLock(layout.busyLock, what: "update")
        defer { _ = held }
        u.updateWait = 20
        runner.calls = []
        guard case .failed(let why)? = run(u, core) else { return XCTFail("should fail") }
        XCTAssertTrue(why.contains("busy"), why)
        XCTAssertEqual(core.phases, ["downloading", "waiting-update"])
        XCTAssertTrue(runner.ran("tar").isEmpty)
        XCTAssertGreaterThanOrEqual(sleeper.slept, 20)
    }

    func testItWaitsForADomovoiUpdateAndForAReplyThenSwitches() throws {
        let (u, core) = try aiEngineHouse()
        // The core says busy for two looks (the first is the poll itself, which must not be busy).
        core.stateFor = { n in
            n == 0 ? Self.waiting : (n < 3 ? #"{"schema":1,"request":null,"busy":true}"# : #"{"schema":1,"request":null,"busy":false}"#)
        }
        // A reply going out: the connection's sent bytes grow, twice.
        var samples = 0
        runner.on { c in
            guard c.executable == "/usr/sbin/netstat" else { return nil }
            samples += 1
            let sent = samples <= 4 ? samples * 1000 : 4000
            return CommandResult(status: 0, stdout: "Proto Recv-Q Send-Q Local Address Foreign Address (state) rxbytes txbytes\n"
                                 + "tcp4 0 0 127.0.0.1.\(self.ollamaPort) 127.0.0.1.50000 ESTABLISHED 10 \(sent)\n")
        }
        XCTAssertEqual(run(u, core), .ok)
        let p = core.phases
        XCTAssertEqual(p.first, "downloading")
        XCTAssertEqual(Array(p.suffix(1)), ["switching"])
        XCTAssertTrue(p.contains("waiting-update"), "\(p)")
        XCTAssertTrue(p.contains("waiting"), "\(p)")
        XCTAssertTrue(jobRunsNew())
        // The old Ollama answered through all of it: the job was rewritten once, after the waits.
        XCTAssertEqual(launchd.bootstrapped.filter { $0 == Labels.ollama }.count, 2)
    }

    func testADownloadInProgressIsWaitedForAndNeverSwitchedOver() throws {
        let (u, core) = try aiEngineHouse()
        core.stateBody = Self.waiting
        let blobs = layout.ollamaModels.appendingPathComponent("blobs")
        try FileManager.default.createDirectory(at: blobs, withIntermediateDirectories: true)
        let partial = blobs.appendingPathComponent("sha256-abc-partial")
        FileManager.default.createFile(atPath: partial.path, contents: Data("x".utf8))
        let real = AIEngineUpdater(layout: layout, runner: runner, fileOps: fileOps, http: core, sleeper: sleeper, corePort: Ports.real.core, log: { _ in })
        real.trust = { _ in true }
        real.quietWait = 30
        // A pull that keeps writing for longer than the bound: the update stops, it doesn't switch.
        real.partialFresh = 1_000_000
        guard case .failed(let why)? = real.pollOnce() else { return XCTFail("should fail") }
        XCTAssertTrue(core.phases.contains("waiting"))
        XCTAssertTrue(why.contains("never switches in the middle"), why)
        XCTAssertFalse(jobRunsNew())
        XCTAssertFalse(FileManager.default.fileExists(atPath: newDir.path))
        XCTAssertEqual(core.result?["outcome"] as? String, "failed")
    }

    func testADomovoiUpdateWaitAndAReplyWaitHaveTheirOwnClocks() throws {
        let (u, core) = try aiEngineHouse()
        // Domovoi is busy for 40 minutes (the limit is 45), then quiet; a reply then runs 9 minutes (limit 10).
        let start = sleeper.now()
        core.stateFor = { n in
            if n == 0 { return Self.waiting }
            let spent = self.sleeper.now().timeIntervalSince(start)
            return spent < 40 * 60 ? #"{"schema":1,"request":{"id":"0123456789abcdef","at":"x"},"busy":true}"# : Self.waiting
        }
        var replyUntil: Date?
        var samples = 0
        runner.on { [unowned self] c in
            guard c.executable == "/usr/sbin/netstat" else { return nil }
            if replyUntil == nil, self.sleeper.now().timeIntervalSince(start) >= 40 * 60 { replyUntil = self.sleeper.now().addingTimeInterval(9 * 60) }
            samples += 1
            let busy = replyUntil.map { self.sleeper.now() < $0 } ?? false
            let sent = busy ? samples * 1000 : 1
            return CommandResult(status: 0, stdout: "Proto Recv-Q Send-Q Local Address Foreign Address (state) rxbytes txbytes\n"
                                 + "tcp4 0 0 127.0.0.1.\(self.ollamaPort) 127.0.0.1.50000 ESTABLISHED 10 \(sent)\n")
        }
        core.stateBody = Self.waiting
        let real = AIEngineUpdater(layout: layout, runner: runner, fileOps: fileOps, http: core, sleeper: sleeper, corePort: Ports.real.core, log: { _ in })
        real.trust = { _ in true }
        // 40 + 9 minutes in all is past either bound alone, but each wait is within its own.
        XCTAssertEqual(real.pollOnce(), .ok)
        XCTAssertTrue(jobRunsNew())
        _ = u
    }

    func testAnInstallAnsweredNeverStillUpdatesWhenTheCoreAsks() throws {
        // The core's live setting decides the button; the install's old answer doesn't.
        let (u, core) = try aiEngineHouse(internet: "never")
        core.stateBody = Self.waiting
        XCTAssertEqual(run(u, core), .ok)
        XCTAssertTrue(jobRunsNew())
    }

    func testAnExistingOllamaAndTheUserModeAreRefused() throws {
        let (u, core) = try aiEngineHouse()
        core.stateBody = Self.waiting
        let store = RecordStore(url: layout.installRecord, record: try record(), fileOps: fileOps)
        try store.update { $0.answers.ollama = "existing:11434" }
        runner.calls = []
        guard case .failed(let why)? = run(u, core) else { return XCTFail("should fail") }
        XCTAssertTrue(why.contains("already had"), why)
        XCTAssertTrue(runner.ran("tar").isEmpty)
        let userLayout = Layout.user(prefix: NSTemporaryDirectory() + "dmk-user-" + UUID().uuidString.prefix(6))
        try FileManager.default.createDirectory(at: userLayout.aiEngineState.deletingLastPathComponent(), withIntermediateDirectories: true)
        let user = AIEngineUpdater(layout: userLayout, runner: runner, fileOps: fileOps, http: core, sleeper: sleeper, corePort: 6370, log: { _ in })
        core.posts = []
        core.stateBody = Self.waitingBody("4444444444444444")
        guard case .failed(let why2)? = user.pollOnce() else { return XCTFail("should fail") }
        XCTAssertTrue(why2.contains("installed on this Mac"), why2)
    }

    // ─── never as root ─────────────────────────────────────────────────

    func testNoRecordedRoleAccountMeansNoSwapAndNoRootOllama() throws {
        let (u, core) = try aiEngineHouse()
        core.stateBody = Self.waiting
        let store = RecordStore(url: layout.installRecord, record: try record(), fileOps: fileOps)
        try store.update { $0.roleAccount = nil }
        runner.calls = []
        XCTAssertNil(run(u, core), "without the role account's uid the core can't be told from anyone: not acting")
        XCTAssertTrue(core.posts.isEmpty)
        // And the update itself, were it reached, refuses too.
        let direct = AIEngineUpdater(layout: layout, runner: runner, fileOps: fileOps, http: core, sleeper: sleeper, corePort: Ports.real.core, log: { _ in })
        direct.trust = { _ in true }
        guard case .failed(let why) = direct.perform(Self.requestID, claim: "tok-1") else { return XCTFail("should fail") }
        XCTAssertTrue(why.contains("as root"), why)
        XCTAssertTrue(runner.ran("tar").isEmpty)
        XCTAssertFalse(jobRunsNew())
        // And the job file itself is never rendered for root in the system install.
        XCTAssertThrowsError(try OllamaJob.plist(share: share, bin: URL(fileURLWithPath: "/x/ollama"), port: 11434, layout: layout, parallel: 1, role: nil))
        XCTAssertThrowsError(try OllamaJob.plist(share: share, bin: URL(fileURLWithPath: "/x/ollama"), port: 11434, layout: layout, parallel: 1, role: ""))
        let ok = try OllamaJob.plist(share: share, bin: URL(fileURLWithPath: "/x/ollama"), port: 11434, layout: layout, parallel: 1, role: "_domovoi")
        XCTAssertEqual(ok.userName, "_domovoi")
        XCTAssertEqual(ok.dictionary["GroupName"] as? String, "_domovoi")
    }

    // ─── no swap loop ──────────────────────────────────────────────────

    static func waitingBody(_ id: String) -> String { #"{"schema":1,"request":{"id":"\#(id)","at":null},"busy":false}"# }
    func badChecksum() throws {
        let pins = layout.share.appendingPathComponent("installer/pins.conf")
        try String(contentsOf: pins, encoding: .utf8)
            .replacingOccurrences(of: "OLLAMA_SHA256=\(sha(blobs["ollama"]!))", with: "OLLAMA_SHA256=\(sha(Data("another".utf8)))")
            .write(to: pins, atomically: true, encoding: .utf8)
    }
    var guardStore: AIEngineGuard { AIEngineGuard(url: layout.aiEngineState, fileOps: fileOps) }

    func testARequestIdIsHandledOnlyOnce() throws {
        let (u, core) = try aiEngineHouse()
        try badChecksum()
        core.stateBody = Self.waiting
        guard case .failed? = run(u, core) else { return XCTFail("should fail") }
        sleeper.sleep(7 * 3600)    // well past any back-off
        core.posts = []
        XCTAssertNil(run(u, core), "the same id again")
        XCTAssertTrue(core.posts.isEmpty)
        XCTAssertTrue(guardStore.load().handled.contains(Self.requestID))
    }

    func testAFailedSwapBacksOffAndDoublesUpToACap() throws {
        let (u, core) = try aiEngineHouse()
        try badChecksum()
        core.stateBody = Self.waitingBody("1111111111111111")
        guard case .failed? = run(u, core) else { return XCTFail("should fail") }
        var g = guardStore.load()
        XCTAssertEqual(g.failures, 1)
        let first = try XCTUnwrap(g.backoffUntil).timeIntervalSince(sleeper.now())
        XCTAssertEqual(first, 15 * 60, accuracy: 60)
        _ = g
        // Another request now: answered at once, failed, with the reason; nothing fetched or run.
        core.stateBody = Self.waitingBody("2222222222222222")
        core.posts = []
        runner.calls = []
        guard case .failed(let wait)? = run(u, core) else { return XCTFail("should be answered") }
        XCTAssertTrue(wait.contains("You can try again in about 1"), wait)
        XCTAssertTrue(wait.contains("checksum"), "the last failure is said: \(wait)")
        XCTAssertEqual(core.posts.map(\.path), ["/claim", "/report"])
        XCTAssertEqual(core.result?["outcome"] as? String, "failed")
        XCTAssertEqual(core.result?["reason"] as? String, wait)
        XCTAssertTrue(runner.ran("curl").isEmpty && runner.ran("tar").isEmpty)
        XCTAssertEqual(guardStore.load().failures, 1, "not counted toward the back-off")
        XCTAssertEqual(guardStore.load().swaps.count, 1, "nor the daily cap")
        // After the back-off a new request is tried; failing again doubles it.
        sleeper.sleep(15 * 60 + 1)
        core.stateBody = Self.waitingBody("4444444444444444")
        guard case .failed? = run(u, core) else { return XCTFail("should fail") }
        g = guardStore.load()
        XCTAssertEqual(g.failures, 2)
        XCTAssertEqual(try XCTUnwrap(g.backoffUntil).timeIntervalSince(sleeper.now()), 30 * 60, accuracy: 60)
        // Many failures: never more than 6 hours.
        g.failures = 12
        g.backoffUntil = nil
        g.swaps = []
        guardStore.save(g)
        core.stateBody = Self.waitingBody("3333333333333333")
        guard case .failed? = run(u, core) else { return XCTFail("should fail") }
        XCTAssertEqual(try XCTUnwrap(guardStore.load().backoffUntil).timeIntervalSince(sleeper.now()), 6 * 3600, accuracy: 60)
        // The service doesn't even ask while it backs off.
        XCTAssertTrue(try updater().inBackoff)
    }

    func testTheLockIsReleasedWhenTheHolderSaysSoAndOnlyOnce() throws {
        _ = try systemRoot()
        let url = layout.busyLock
        let a = try BusyLock(url, what: "ai")
        XCTAssertThrowsError(try BusyLock(url, what: "other"))
        a.release()
        a.release()   // harmless
        let b = try BusyLock(url, what: "other")
        b.release()
        XCTAssertNoThrow(try BusyLock(url, what: "again"))
    }

    func testABackoffIsLoggedOncePerBackoffNotEveryPoll() throws {
        let (_, core) = try aiEngineHouse()
        try badChecksum()
        let one = AIEngineUpdater(layout: layout, runner: runner, fileOps: fileOps, http: core, sleeper: sleeper, corePort: Ports.real.core,
                                  log: { [unowned self] in self.progress.log($0) })
        one.trust = { _ in true }
        core.stateBody = Self.waitingBody("1111111111111111")
        guard case .failed? = one.pollOnce() else { return XCTFail("should fail") }
        for id in ["2222222222222222", "3333333333333333", "4444444444444444"] {
            core.stateBody = Self.waitingBody(id)
            guard case .failed? = one.pollOnce() else { return XCTFail("answered at once") }
            sleeper.sleep(30)
        }
        XCTAssertEqual(progress.lines.filter { $0.contains("backing off") }.count, 1)
    }

    func testTheInstallersOwnOllamaUnpackLosesSetuidToo() throws {
        _ = try systemRoot()
        runner.on { [unowned self] c in
            guard c.executable == "/usr/bin/tar", c.arguments.contains(where: { $0.hasSuffix("ollama-darwin.tgz") }), let i = c.arguments.firstIndex(of: "-C") else { return nil }
            let r = self.answer(c)
            let dir = URL(fileURLWithPath: c.arguments[i + 1])
            chmod(dir.appendingPathComponent("ollama").path, 0o4777)
            chmod(dir.appendingPathComponent("lib").path, 0o2777)
            return r
        }
        try installer(options()).run()
        var st = stat()
        lstat(oldDir.appendingPathComponent("ollama").path, &st)
        XCTAssertEqual(st.st_mode & 0o7777, 0o755)
        lstat(oldDir.appendingPathComponent("lib").path, &st)
        XCTAssertEqual(st.st_mode & 0o7777, 0o755)
    }

    func testANewPinResetsTheBackoff() throws {
        let (u, core) = try aiEngineHouse()
        try badChecksum()
        core.stateBody = Self.waitingBody("1111111111111111")
        guard case .failed? = run(u, core) else { return XCTFail("should fail") }
        core.stateBody = Self.waitingBody("2222222222222222")
        core.posts = []
        guard case .failed? = run(u, core) else { return XCTFail("answered at once") }
        core.stateBody = Self.waitingBody("3333333333333333")
        // A new package pins another version.
        try rewritePins(ollama: "0.35.1")
        _ = run(u, core)
        XCTAssertTrue(core.posts.contains { $0.path == "/claim" }, "claimed again at once")
        XCTAssertEqual(guardStore.load().pin, "0.35.1")
    }

    func testAtMostSixSwapsADay() throws {
        let (u, core) = try aiEngineHouse()
        core.stateBody = Self.waiting
        var g = AIEngineGuardState()
        g.swaps = (1...6).map { sleeper.now().addingTimeInterval(-Double($0) * 3600) }
        guardStore.save(g)
        runner.calls = []
        guard case .failed(let limit)? = run(u, core) else { return XCTFail("answered at once") }
        XCTAssertTrue(limit.contains("6 updates were tried in the last day") && limit.contains("you can try again in about 1"), limit)
        XCTAssertEqual(core.posts.map(\.path), ["/claim", "/report"])
        XCTAssertTrue(runner.ran("curl").isEmpty)
        XCTAssertEqual(guardStore.load().swaps.count, 6, "not counted")
        // One older than a day no longer counts.
        g.swaps[0] = sleeper.now().addingTimeInterval(-90_000)
        guardStore.save(g)
        core.stateBody = Self.waitingBody("5555555555555555")
        XCTAssertEqual(run(u, core), .ok)
    }

    func testADownloadThatFailedItsChecksumIsNotFetchedAgainWithinTheBackoff() throws {
        let (u, core) = try aiEngineHouse()
        core.stateBody = Self.waiting
        // The pin names a file the download isn't.
        let pinsFile = layout.share.appendingPathComponent("installer/pins.conf")
        try String(contentsOf: pinsFile, encoding: .utf8)
            .replacingOccurrences(of: "OLLAMA_SHA256=\(sha(blobs["ollama"]!))", with: "OLLAMA_SHA256=\(sha(Data("another".utf8)))")
            .write(to: pinsFile, atomically: true, encoding: .utf8)
        guard case .failed(let why)? = run(u, core) else { return XCTFail("should fail") }
        XCTAssertTrue(why.contains("checksum"), why)
        XCTAssertTrue(inBackoffNow())
        // A second request, during the back-off: answered at once, nothing fetched.
        runner.calls = []
        core.stateBody = Self.waiting.replacingOccurrences(of: Self.requestID, with: "fedcba9876543210")
        guard case .failed(let again)? = run(u, core) else { return XCTFail("should be answered") }
        XCTAssertTrue(again.contains("try again in about"), again)
        XCTAssertEqual(curlCount(), 0, "not fetched again")
    }

    func inBackoffNow() -> Bool { guardStore.load().backoffUntil.map { $0 > sleeper.now() } ?? false }

    // ─── what goes wrong at the end ────────────────────────────────────

    func testAFinalRecordWriteThatFailsRollsBack() throws {
        let (_, core) = try aiEngineHouse()
        core.stateBody = Self.waiting
        let failing = RecordFailingOps(real: fileOps)
        let real = AIEngineUpdater(layout: layout, runner: runner, fileOps: failing, http: core, sleeper: sleeper, corePort: Ports.real.core, log: { _ in })
        real.trust = { _ in true }
        failing.failWhenSaying = "\"ollamaVersion\" : \"0.35.0\""
        guard case .failed(let why)? = real.pollOnce() else { return XCTFail("should fail") }
        XCTAssertTrue(why.contains("write that down") && why.contains("went back"), why)
        XCTAssertGreaterThanOrEqual(failing.failures, 3, "tried again first")
        XCTAssertFalse(jobRunsNew())
        XCTAssertEqual(launchd.loaded[Labels.ollama]?.running, true)
        XCTAssertEqual(try record().ollamaVersion, "0.34.4")
        XCTAssertFalse(FileManager.default.fileExists(atPath: newDir.path))
    }

    func testAnOldJobFileThatIsUnusableIsRenderedAgainForTheOldFolder() throws {
        let (u, core) = try aiEngineHouse()
        core.stateBody = Self.waiting
        // The old job file doesn't name the role account: it isn't put back as it was,
        // it is rendered again for the old folder (which is still there).
        let plist = layout.plist(Labels.ollama)
        try String(contentsOf: plist, encoding: .utf8).replacingOccurrences(of: "UserName", with: "UserNameX").write(to: plist, atomically: true, encoding: .utf8)
        aiNewServes = false
        guard case .failed(let why)? = run(u, core) else { return XCTFail("should fail") }
        XCTAssertTrue(why.contains("went back to the one it had"), why)
        XCTAssertEqual(launchd.loaded[Labels.ollama]?.running, true)
        XCTAssertFalse(jobRunsNew())
        let text = try String(contentsOf: plist, encoding: .utf8)
        XCTAssertTrue(text.contains("/0.34.4/ollama"), "points at the old folder, which exists")
        XCTAssertFalse(FileManager.default.fileExists(atPath: newDir.path))
        XCTAssertEqual(try record().ollamaVersion, "0.34.4")
    }

    func testWithNoOldOllamaToGoBackToTheNewOneIsKeptNotDeleted() throws {
        let (u, core) = try aiEngineHouse()
        core.stateBody = Self.waiting
        // The old program is gone (and its job file is not usable).
        let plist = layout.plist(Labels.ollama)
        try String(contentsOf: plist, encoding: .utf8).replacingOccurrences(of: "UserName", with: "UserNameX").write(to: plist, atomically: true, encoding: .utf8)
        try FileManager.default.removeItem(at: oldDir.appendingPathComponent("ollama"))
        aiNewServes = false
        guard case .failed(let why)? = run(u, core) else { return XCTFail("should fail") }
        XCTAssertTrue(why.contains("left in place") && why.contains("Repair"), why)
        XCTAssertTrue(FileManager.default.isExecutableFile(atPath: newDir.appendingPathComponent("ollama").path), "the only Ollama there is stays")
        XCTAssertTrue(jobRunsNew())
        XCTAssertEqual(try record().ollamaFolder, newDir.path)
        XCTAssertEqual(try record().ollamaVersion, "0.35.0")
    }

    func testAFailedRollbackBootsTheJobOutAndSaysSo() throws {
        let (u, core) = try aiEngineHouse()
        core.stateBody = Self.waiting
        // Neither Ollama answers.
        aiNewServes = false
        aiOldServes = false
        guard case .failed(let why)? = run(u, core) else { return XCTFail("should fail") }
        XCTAssertTrue(why.contains("didn't come back") && why.contains("Repair"), why)
        XCTAssertNil(launchd.loaded[Labels.ollama], "nothing left crash-looping")
        XCTAssertTrue(FileManager.default.fileExists(atPath: newDir.path), "nothing deleted when nothing runs")
        XCTAssertTrue(FileManager.default.fileExists(atPath: oldDir.path))
    }

    func testACoreThatDoesNotAnswerIsNotAQuietOne() throws {
        let (u, core) = try aiEngineHouse()
        core.stateFor = { n in n == 0 ? Self.waiting : nil }
        u.updateWait = 20
        runner.calls = []
        guard case .failed(let why)? = run(u, core) else { return XCTFail("should fail") }
        XCTAssertTrue(why.contains("didn't answer"), why)
        XCTAssertTrue(runner.ran("tar").isEmpty)
        XCTAssertTrue(core.phases.contains("waiting-update"))
        XCTAssertFalse(jobRunsNew())
    }

    func testUnpackedFilesLoseSetuidAndGroupOtherWrite() throws {
        let (u, core) = try aiEngineHouse()
        core.stateBody = Self.waiting
        runner.on { [unowned self] c in
            guard c.executable == "/usr/bin/tar", let i = c.arguments.firstIndex(of: "-C") else { return nil }
            let r = self.answer(c)
            let dir = URL(fileURLWithPath: c.arguments[i + 1])
            chmod(dir.appendingPathComponent("ollama").path, 0o4777)
            chmod(dir.appendingPathComponent("lib").path, 0o2777)
            chmod(dir.appendingPathComponent("lib/ollama/libggml.so").path, 0o666)
            return r
        }
        XCTAssertEqual(run(u, core), .ok)
        func mode(_ rel: String) -> mode_t {
            var st = stat()
            lstat(newDir.appendingPathComponent(rel).path, &st)
            return st.st_mode & 0o7777
        }
        XCTAssertEqual(mode("ollama"), 0o755)
        XCTAssertEqual(mode("lib"), 0o755)
        XCTAssertEqual(mode("lib/ollama/libggml.so"), 0o644)
        XCTAssertTrue(FileManager.default.isExecutableFile(atPath: newDir.appendingPathComponent("ollama").path))
    }

    func testTheLockIsHeldOnlyAroundUnpackAndSwitch() throws {
        let (u, core) = try aiEngineHouse()
        core.stateBody = Self.waiting
        var seenAtLock: (tars: Int, phases: [String])?
        runner.calls = []
        u.takeLock = { [unowned self] url in
            seenAtLock = (self.runner.ran("tar").count, core.phases)
            return try BusyLock(url, what: "test")
        }
        XCTAssertEqual(run(u, core), .ok)
        XCTAssertEqual(seenAtLock?.tars, 0, "nothing unpacked before the lock")
        XCTAssertEqual(seenAtLock?.phases, ["downloading"], "the download came first, outside it")
        // And it is let go of: another holder can take it now.
        XCTAssertNoThrow(try BusyLock(layout.busyLock, what: "update"))
    }

    func testAnUpdateOrRepairThatHoldsTheLockDuringTheDownloadIsWaitedFor() throws {
        let (u, core) = try aiEngineHouse()
        core.stateBody = Self.waiting
        var other: BusyLock?
        var took = false
        var attempts = 0
        runner.on { [unowned self] c in
            // The first sample of the quiet wait: a Domovoi update takes the lock.
            if c.executable == "/usr/sbin/netstat", !took { took = true; other = try? BusyLock(self.layout.busyLock, what: "update") }
            return nil
        }
        u.takeLock = { url in
            attempts += 1
            // 1: the cache file's entry (the lock is free), 2: the swap (the update holds it), 3: the update is done.
            if attempts == 3 { other?.release(); other = nil }
            return try BusyLock(url, what: "ai")
        }
        XCTAssertEqual(run(u, core), .ok)
        XCTAssertEqual(attempts, 3)
        XCTAssertEqual(core.phases, ["downloading", "waiting-update", "unpacking", "switching"])
        XCTAssertTrue(jobRunsNew())
    }

    func testARecordThatChangedMeanwhileSwitchesNothing() throws {
        let (u, core) = try aiEngineHouse()
        core.stateBody = Self.waiting
        var changed = false
        runner.on { [unowned self] c in
            // During the quiet wait a repair swaps in another version.
            if c.executable == "/usr/sbin/netstat", !changed {
                changed = true
                let store = RecordStore(url: self.layout.installRecord, record: (try? self.record())!, fileOps: self.fileOps)
                try? store.update { $0.ollamaVersion = "0.34.9" }
            }
            return nil
        }
        runner.calls = []
        guard case .failed(let why)? = run(u, core) else { return XCTFail("should fail") }
        XCTAssertTrue(why.contains("changed while"), why)
        XCTAssertTrue(runner.ran("tar").isEmpty)
        XCTAssertFalse(FileManager.default.fileExists(atPath: newDir.path))
        XCTAssertFalse(jobRunsNew())
        XCTAssertFalse(core.phases.contains("switching"))
    }

    func testNothingInTheRequestChangesWhatIsInstalled() throws {
        let (u, core) = try aiEngineHouse()
        core.stateBody = #"{"schema":1,"request":{"id":"0123456789abcdef","at":"x","version":"9.9.9","url":"https://evil.example/o.tgz","sha256":"00","path":"/tmp/x"},"busy":false,"version":"9.9.9","url":"https://evil.example/o.tgz"}"#
        XCTAssertEqual(run(u, core), .ok)
        XCTAssertEqual(try record().ollamaVersion, "0.35.0", "the package's pin, not the request's")
        XCTAssertFalse(FileManager.default.fileExists(atPath: layout.ollamaDir(version: "9.9.9").path))
        XCTAssertFalse(runner.calls.contains { $0.arguments.contains { $0.contains("evil") } })
        XCTAssertFalse(core.posts.contains { "\($0.body)".contains("evil") })
    }

    func testAPackageThatIsNotRootsIsNotRead() throws {
        let (u, core) = try aiEngineHouse()
        core.stateBody = Self.waiting
        u.trust = { _ in false }
        guard case .failed(let why)? = run(u, core) else { return XCTFail("should fail") }
        XCTAssertTrue(why.contains("root"), why)
        XCTAssertFalse(FileManager.default.fileExists(atPath: newDir.path))
    }

    func testARequestWhenAlreadyAtThePinIsClaimedAndReportedOkAtOnce() throws {
        let (u, core) = try aiEngineHouse(newVersion: nil)
        core.stateBody = Self.waiting
        runner.calls = []
        XCTAssertEqual(run(u, core), .ok)
        XCTAssertEqual(core.posts.map(\.path), ["/claim", "/report"])
        XCTAssertEqual(core.result?["outcome"] as? String, "ok")
        XCTAssertEqual(core.phases, [])
        XCTAssertTrue(runner.ran("tar").isEmpty)
        XCTAssertEqual(curlCount(), 0)
        // Once per request id.
        core.posts = []
        XCTAssertNil(run(u, core))
        XCTAssertTrue(core.posts.isEmpty)
    }

    func testAnAtPinRequestIsAnsweredDuringABackoffAndCountsForNothing() throws {
        let (u, core) = try aiEngineHouse(newVersion: nil)
        var g = AIEngineGuardState()
        g.failures = 3
        g.backoffUntil = sleeper.now().addingTimeInterval(3600)
        g.pin = "0.34.4"
        g.swaps = (1...6).map { sleeper.now().addingTimeInterval(-Double($0) * 60) }
        guardStore.save(g)
        core.stateBody = Self.waiting
        XCTAssertEqual(run(u, core), .ok)
        XCTAssertEqual(core.result?["outcome"] as? String, "ok")
        let after = guardStore.load()
        XCTAssertEqual(after.swaps, g.swaps, "not counted toward the daily cap")
        XCTAssertEqual(after.failures, 3)
        XCTAssertEqual(after.backoffUntil, g.backoffUntil, "the back-off is as it was")
        XCTAssertTrue(after.handled.contains(Self.requestID))
    }

    func testAStepThatTakesLongStillReports() throws {
        let (u, core) = try aiEngineHouse()
        core.stateBody = Self.waiting
        runner.on { c in
            if c.executable == "/usr/bin/tar" { Thread.sleep(forTimeInterval: 0.5) }
            return nil
        }
        u.heartbeatEvery = 0.1
        XCTAssertEqual(run(u, core), .ok)
        XCTAssertGreaterThanOrEqual(core.phases.filter { $0 == "unpacking" }.count, 2, "\(core.phases)")
    }

    // ─── side.json ─────────────────────────────────────────────────────

    func testSideJSONWithAndWithoutTheAIEngine() throws {
        let at = Date(timeIntervalSince1970: 1_800_000_000)
        let without = try XCTUnwrap(JSONSerialization.jsonObject(with: HostFiles.sideJSON(version: "1.0.0", commit: nil, at: at, updates: true)) as? [String: Any])
        XCTAssertNil(without["ai_engine"])
        let with = try XCTUnwrap(JSONSerialization.jsonObject(with: HostFiles.sideJSON(version: "1.0.0", commit: nil, at: at, updates: true, aiEngine: "0.40.26")) as? [String: Any])
        let e = try XCTUnwrap(with["ai_engine"] as? [String: Any])
        XCTAssertEqual(e["updates"] as? Int, 1)
        XCTAssertEqual(e["version"] as? String, "0.40.26")
        let pins = try Pins.load(share.appendingPathComponent("installer/pins.conf"))
        XCTAssertEqual(HostFiles.aiEngineVersion(mode: .system, ollama: .own, internet: "sometimes", pins: pins), "0.34.4")
        XCTAssertEqual(HostFiles.aiEngineVersion(mode: .system, ollama: .own, internet: "never", pins: pins), "0.34.4", "the core's live setting decides, not the install's answer")
        XCTAssertNil(HostFiles.aiEngineVersion(mode: .system, ollama: .existing(port: 11434), internet: "always", pins: pins))
        XCTAssertNil(HostFiles.aiEngineVersion(mode: .user, ollama: .own, internet: "always", pins: pins))
    }

    func testTheInstallWritesTheAIEngineOnlyWhenItCanUpdateIt() throws {
        _ = try systemRoot()
        var o = try options()
        o.internet = "sometimes"
        try installer(o).run()
        func side() throws -> [String: Any] { try XCTUnwrap(JSONSerialization.jsonObject(with: XCTUnwrap(guestFiles[HostFiles.sideFile])) as? [String: Any]) }
        XCTAssertEqual((try side()["ai_engine"] as? [String: Any])?["version"] as? String, "0.34.4")
        // The install's internet answer doesn't matter: the core's live setting decides the button.
        o.internet = "never"
        try installer(o).run()
        XCTAssertEqual((try side()["ai_engine"] as? [String: Any])?["version"] as? String, "0.34.4")
        // An Ollama the Mac already had: no object.
        XCTAssertNil(HostFiles.aiEngineVersion(mode: .system, ollama: .existing(port: 11434), internet: "always", pins: try Pins.load(share.appendingPathComponent("installer/pins.conf"))))
    }

    // ─── the repair rule ───────────────────────────────────────────────

    func repairOptions(keep: Bool) throws -> InstallOptions {
        var o = try options()
        o.isRepair = true
        o.keepOllama = keep
        return o
    }

    func testAPlainRepairKeepsAWorkingOllamaAndRendersItsJob() throws {
        _ = try aiEngineHouse()    // installed 0.34.4; the package now pins 0.35.0
        runner.calls = []
        try installer(repairOptions(keep: true)).run()
        XCTAssertTrue(runner.ran("tar").isEmpty, "no new Ollama unpacked")
        XCTAssertFalse(FileManager.default.fileExists(atPath: newDir.path))
        XCTAssertTrue(FileManager.default.fileExists(atPath: oldDir.path))
        XCTAssertFalse(jobRunsNew())
        let text = try String(contentsOf: layout.plist(Labels.ollama), encoding: .utf8)
        XCTAssertTrue(text.contains(oldDir.appendingPathComponent("ollama").path), "the job is rendered for the version installed")
        XCTAssertEqual(try record().ollamaVersion, "0.34.4")
        XCTAssertEqual(try record().ollamaFolder, oldDir.path)
        XCTAssertTrue(progress.events.contains { $0.0 == "ollama" && $0.1 == "done" && $0.2.hasPrefix("kept Ollama 0.34.4") })
    }

    func testRepairWithAIEnginePinInstallsThePin() throws {
        _ = try aiEngineHouse()
        try installer(repairOptions(keep: false)).run()
        XCTAssertTrue(jobRunsNew())
        XCTAssertEqual(try record().ollamaVersion, "0.35.0")
        XCTAssertEqual(try record().ollamaFolder, newDir.path)
        XCTAssertFalse(FileManager.default.fileExists(atPath: oldDir.path), "the replaced version's folder goes")
        XCTAssertFalse(try record().has(.tree, path: oldDir.path))
    }

    func testABrokenOrTooOldKeptOllamaGetsThePin() throws {
        // Missing: its program is gone.
        _ = try aiEngineHouse()
        try FileManager.default.removeItem(at: oldDir.appendingPathComponent("ollama"))
        try installer(repairOptions(keep: true)).run()
        XCTAssertEqual(try record().ollamaVersion, "0.35.0")
        XCTAssertTrue(jobRunsNew())
    }

    func testATooOldKeptOllamaGetsThePin() throws {
        _ = try aiEngineHouse()
        let store = RecordStore(url: layout.installRecord, record: try record(), fileOps: fileOps)
        try store.update { $0.ollamaVersion = "0.10.0" }
        try installer(repairOptions(keep: true)).run()
        XCTAssertEqual(try record().ollamaVersion, "0.35.0")
    }

    func testAKeptOllamaThatWillNotStartGetsThePin() throws {
        _ = try aiEngineHouse()
        // The job runs, but what answers isn't the version the record says.
        let store = RecordStore(url: layout.installRecord, record: try record(), fileOps: fileOps)
        try store.update { $0.ollamaVersion = "0.30.0"; $0.ollamaFolder = oldDir.path }
        try installer(repairOptions(keep: true)).run()
        XCTAssertEqual(try record().ollamaVersion, "0.35.0")
    }

    func testAnOldRecordWithoutTheNewFieldsKeepsToo() throws {
        _ = try aiEngineHouse()
        // An install record from before ollamaFolder: strip the key from the file itself.
        var json = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: layout.installRecord)) as? [String: Any])
        XCTAssertNotNil(json["ollamaFolder"])
        json["ollamaFolder"] = nil
        try JSONSerialization.data(withJSONObject: json).write(to: layout.installRecord)
        XCTAssertNil(try record().ollamaFolder)
        XCTAssertEqual(try record().installedOllamaFolder(layout), oldDir, "the folder named for the version it was installed with")
        runner.calls = []
        try installer(repairOptions(keep: true)).run()
        XCTAssertTrue(runner.ran("tar").isEmpty)
        XCTAssertEqual(try record().ollamaVersion, "0.34.4")
        XCTAssertEqual(try record().ollamaFolder, oldDir.path, "now recorded")
    }

    func testAFreshInstallInstallsThePin() throws {
        _ = try systemRoot()
        var o = try options()
        o.keepOllama = true   // only a repair keeps
        try installer(o).run()
        XCTAssertEqual(try record().ollamaVersion, "0.34.4")
        XCTAssertTrue(FileManager.default.isExecutableFile(atPath: oldDir.appendingPathComponent("ollama").path))
    }
}

extension SetupCommandsTests {
    func testTheOldHelpersPlainRepairKeepsAndAIEnginePinInstallsThePin() throws {
        let ans = InstallRecord.Answers(internet: "always", tier: .floor, ollama: "own", mediaRoot: "/Users/Shared/Domovoi", media: [],
                                        ports: Ports.real, size: VMSize(cpus: 4, memoryGiB: 6, diskGiB: 40), timezone: nil)
        try FileManager.default.createDirectory(at: layout.state, withIntermediateDirectories: true)
        try RecordStore(url: layout.installRecord, record: InstallRecord(mode: .system, root: "/", answers: ans, launchdDomain: "system"),
                        fileOps: LocalFileOps()).save()
        // HelperUpdate's exact arguments.
        let plain = try parseInstall(["install", "--system", "--repair", "--no-kit"])
        XCTAssertTrue(plain.isRepair)
        XCTAssertTrue(plain.keepOllama)
        XCTAssertFalse(try parseInstall(["install", "--system", "--repair", "--no-kit", "--ai-engine", "pin"]).keepOllama)
        // The Setup app's Repair passes it; its first install has no repair to speak of.
        let appRepair = SetupCommands.install(forUID: getuid(), codeTo: "/c", answersFile: nil, pinAIEngine: true)
        XCTAssertEqual(Array(appRepair.suffix(3)), ["--ai-engine", "pin", "--no-kit"])
        XCTAssertFalse(try parseInstall(appRepair).keepOllama)
        XCTAssertFalse(SetupCommands.install(forUID: getuid(), codeTo: "/c", answersFile: nil).contains("--ai-engine"))
        XCTAssertThrowsError(try parseInstall(["install", "--system", "--repair", "--no-kit", "--ai-engine", "latest"]))
    }
}


/// Record writes that fail once the record says what a test names.
final class RecordFailingOps: FileOps {
    let real: FileOps
    var failWhenSaying: String?
    /// Every write to a file of this name fails (a full disk).
    var failFile: String?
    var failures = 0
    init(real: FileOps) { self.real = real }
    func writeAtomically(_ data: Data, to url: URL, mode: Int) throws {
        if let f = failFile, url.lastPathComponent == f { failures += 1; throw HelperError("disk full") }
        if let f = failWhenSaying, url.lastPathComponent == "install.json", String(decoding: data, as: UTF8.self).contains(f) {
            failures += 1
            throw HelperError("disk full")
        }
        try real.writeAtomically(data, to: url, mode: mode)
    }
    func makeLogFile(_ url: URL, owner: String?) throws { try real.makeLogFile(url, owner: owner) }
    func chown(_ url: URL, owner: String) throws { try real.chown(url, owner: owner) }
}

/// The helper's reading of what loopback says: bodies are capped.
final class BodyLimitTests: XCTestCase {
    final class Stub: URLProtocol {
        nonisolated(unsafe) static var size = 0
        nonisolated(unsafe) static var declare = false
        nonisolated(unsafe) static var hang = false
        nonisolated(unsafe) static var redirect = false
        nonisolated(unsafe) static var hits = 0
        override class func canInit(with request: URLRequest) -> Bool { true }
        override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
        override func startLoading() {
            Self.hits += 1
            if Self.redirect {
                let resp = HTTPURLResponse(url: request.url!, statusCode: 302, httpVersion: "HTTP/1.1", headerFields: ["Location": "http://127.0.0.1:1/elsewhere"])!
                client?.urlProtocol(self, wasRedirectedTo: URLRequest(url: URL(string: "http://127.0.0.1:1/elsewhere")!), redirectResponse: resp)
                return
            }
            let headers = Self.declare ? ["Content-Length": String(Self.size)] : [:]
            client?.urlProtocol(self, didReceive: HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: "HTTP/1.1", headerFields: headers)!,
                                cacheStoragePolicy: .notAllowed)
            if Self.hang {
                // Part of the body, then nothing more.
                client?.urlProtocol(self, didLoad: Data(repeating: 0x78, count: 10))
                return
            }
            var left = Self.size
            while left > 0 {
                let n = min(left, 16 * 1024)
                client?.urlProtocol(self, didLoad: Data(repeating: 0x78, count: n))
                left -= n
            }
            client?.urlProtocolDidFinishLoading(self)
        }
        override func stopLoading() {}
    }

    func testAnAnswerPastTheLimitIsNoAnswer() {
        let http = URLSessionHTTP(maxBytes: 64 * 1024, protocolClasses: [Stub.self])
        Stub.size = 1000
        Stub.declare = false
        XCTAssertEqual(http.get("http://127.0.0.1:6370/x", timeout: 5)?.body.count, 1000)
        XCTAssertEqual(http.post("http://127.0.0.1:6370/x", json: Data("{}".utf8), headers: [:], timeout: 5)?.status, 200)
        Stub.size = 200 * 1024
        XCTAssertNil(http.get("http://127.0.0.1:6370/x", timeout: 5), "streamed past the limit")
        XCTAssertNil(http.post("http://127.0.0.1:6370/x", json: Data("{}".utf8), headers: [:], timeout: 5))
        Stub.declare = true
        XCTAssertNil(http.get("http://127.0.0.1:6370/x", timeout: 5), "declared past the limit")
        Stub.size = 64 * 1024
        XCTAssertEqual(http.get("http://127.0.0.1:6370/x", timeout: 5)?.body.count, 64 * 1024, "exactly the limit is fine")
    }

    func testAnAnswerThatNeverFinishesIsNoAnswerNotAHalfOne() {
        let http = URLSessionHTTP(maxBytes: 64 * 1024, protocolClasses: [Stub.self])
        Stub.hang = true
        defer { Stub.hang = false }
        XCTAssertNil(http.get("http://127.0.0.1:6370/x", timeout: 0.2), "the 200 and ten bytes that came in are not the answer")
    }

    func testARedirectIsNotFollowed() {
        let http = URLSessionHTTP(protocolClasses: [Stub.self])
        Stub.redirect = true
        Stub.hits = 0
        defer { Stub.redirect = false }
        let r = http.get("http://127.0.0.1:6370/x", timeout: 5)
        XCTAssertEqual(r?.status, 302, "the redirect itself is the answer")
        XCTAssertEqual(Stub.hits, 1, "the other address was never asked")
    }
}


/// The review's second round: what a restart cuts off, answering a request
/// that can't be run, and the smaller things (AIEngine.swift).
extension InstallerTests {
    static let idle = #"{"schema":1,"request":null,"busy":false}"#

    /// A swap that finished its first steps and was cut off: the record, the
    /// folders and the journal as a restart would find them. `ran` is the
    /// swap done through (the new job in place); then the record and the old
    /// folder are put back as they were before the end of it.
    func cutOff(step: String, newAnswers: Bool) throws -> (AIEngineUpdater, CoreFake, oldPlist: String) {
        let (u, core) = try aiEngineHouse()
        let oldPlist = try String(contentsOf: layout.plist(Labels.ollama), encoding: .utf8)
        core.stateBody = Self.waiting
        XCTAssertEqual(run(u, core), .ok)
        // Back to the middle of it.
        let store = RecordStore(url: layout.installRecord, record: try record(), fileOps: fileOps)
        try store.update { $0.ollamaVersion = "0.34.4"; $0.ollamaFolder = self.oldDir.path }
        try FileManager.default.copyItem(at: newDir, to: oldDir)
        var g = AIEngineGuardState()
        g.swap = AIEngineSwap(id: Self.requestID, claim: "tok-1", oldVersion: "0.34.4", oldFolder: oldDir.path, oldPlist: oldPlist,
                              newVersion: "0.35.0", newFolder: newDir.path, step: step)
        XCTAssertTrue(guardStore.save(g))
        aiNewServes = newAnswers
        core.posts = []
        core.stateBody = Self.idle
        return (u, core, oldPlist)
    }

    func settled(_ core: CoreFake) -> AIEngineUpdater {
        AIEngineUpdater(layout: layout, runner: runner, fileOps: fileOps, http: core, sleeper: sleeper, corePort: Ports.real.core,
                        log: { [unowned self] in self.progress.log($0) })
    }

    func testACutOffSwapThatHadWorkedIsFinished() throws {
        let (_, core, _) = try cutOff(step: AIEngineSwap.switching, newAnswers: true)
        let h = settled(core)
        h.trust = { _ in true }
        XCTAssertNil(h.pollOnce())
        XCTAssertEqual(try record().ollamaVersion, "0.35.0")
        XCTAssertEqual(try record().ollamaFolder, newDir.path)
        XCTAssertFalse(FileManager.default.fileExists(atPath: oldDir.path), "the old folder goes")
        XCTAssertTrue(jobRunsNew())
        XCTAssertNil(guardStore.load().swap)
        XCTAssertEqual(core.result?["outcome"] as? String, "ok", "the core hears it, with the claim it had")
        XCTAssertEqual(core.result?["claim"] as? String, "tok-1")
    }

    func testACutOffSwapWhoseNewOllamaDoesNotAnswerIsUndone() throws {
        let (_, core, oldPlist) = try cutOff(step: AIEngineSwap.switching, newAnswers: false)
        let h = settled(core)
        h.trust = { _ in true }
        XCTAssertNil(h.pollOnce())
        XCTAssertFalse(jobRunsNew())
        XCTAssertEqual(try String(contentsOf: layout.plist(Labels.ollama), encoding: .utf8), oldPlist)
        XCTAssertEqual(try record().ollamaVersion, "0.34.4")
        XCTAssertTrue(FileManager.default.fileExists(atPath: oldDir.path))
        XCTAssertFalse(FileManager.default.fileExists(atPath: newDir.path), "the new folder goes")
        XCTAssertNil(guardStore.load().swap)
        XCTAssertEqual(core.result?["outcome"] as? String, "failed")
        let why = try XCTUnwrap(core.result?["reason"] as? String)
        XCTAssertTrue(why.contains("cut off") && why.contains("went back"), why)
        // A later swap starts from a record that agrees with what runs.
        XCTAssertEqual(run(try updater(), core), nil)
        aiNewServes = true
        core.stateBody = Self.waitingBody("aaaaaaaaaaaaaaaa")
        XCTAssertEqual(run(try updater(), core), .ok)
    }

    func testACutOffSwapBeforeItSwitchedOnlyLosesItsLeftovers() throws {
        let (_, core, oldPlist) = try cutOff(step: AIEngineSwap.unpacking, newAnswers: true)
        // The old job was never replaced: put it (and the old folder's answer) back as it was.
        try oldPlist.write(to: layout.plist(Labels.ollama), atomically: true, encoding: .utf8)
        try FileManager.default.createDirectory(at: layout.ollamaRoot.appendingPathComponent(".unpack"), withIntermediateDirectories: true)
        let bootstraps = launchd.bootstrapped.count
        let h = settled(core)
        h.trust = { _ in true }
        XCTAssertNil(h.pollOnce())
        XCTAssertFalse(FileManager.default.fileExists(atPath: newDir.path))
        XCTAssertFalse(FileManager.default.fileExists(atPath: layout.ollamaRoot.appendingPathComponent(".unpack").path))
        XCTAssertEqual(try record().ollamaVersion, "0.34.4")
        XCTAssertEqual(launchd.bootstrapped.count, bootstraps, "the running job isn't touched")
        XCTAssertEqual(core.result?["outcome"] as? String, "failed")
        XCTAssertNil(guardStore.load().swap)
    }

    func testACutOffSwapIsSettledOnlyUnderTheBusyLock() throws {
        let (_, core, _) = try cutOff(step: AIEngineSwap.switching, newAnswers: true)
        let other = try BusyLock(layout.busyLock, what: "update")
        core.stateBody = Self.waiting
        let h = settled(core)
        h.trust = { _ in true }
        XCTAssertNil(h.pollOnce(), "nothing is claimed while the cut-off swap is unsettled")
        XCTAssertTrue(core.posts.isEmpty)
        XCTAssertNotNil(guardStore.load().swap)
        other.release()
        XCTAssertEqual(h.pollOnce(), .ok, "settled first; then the request is answered (the installed Ollama is the pin)")
        XCTAssertNil(guardStore.load().swap)
    }

    func testLeftoversOfACutOffUnpackAndDownloadAreCleanedOnStart() throws {
        let (_, core) = try aiEngineHouse()
        try FileManager.default.createDirectory(at: layout.ollamaRoot.appendingPathComponent(".unpack/x"), withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: layout.cache, withIntermediateDirectories: true)
        let part = layout.cache.appendingPathComponent("ollama-darwin.tgz.part-1a2b3c4d")
        FileManager.default.createFile(atPath: part.path, contents: Data("x".utf8))
        core.stateBody = Self.idle
        let h = settled(core)
        XCTAssertNil(h.pollOnce())
        XCTAssertFalse(FileManager.default.fileExists(atPath: layout.ollamaRoot.appendingPathComponent(".unpack").path))
        XCTAssertFalse(FileManager.default.fileExists(atPath: part.path))
    }

    func testAnUninstallRemovesTheLeftoversToo() throws {
        _ = try aiEngineHouse()
        try FileManager.default.createDirectory(at: layout.ollamaRoot.appendingPathComponent(".unpack"), withIntermediateDirectories: true)
        FileManager.default.createFile(atPath: layout.cache.appendingPathComponent("ollama-darwin.tgz.part-1a2b3c4d").path, contents: Data("x".utf8))
        FileManager.default.createFile(atPath: layout.aiEngineState.path, contents: Data("{}".utf8))
        _ = try uninstall(everything: true)
        XCTAssertFalse(FileManager.default.fileExists(atPath: layout.ollamaRoot.appendingPathComponent(".unpack").path))
        XCTAssertFalse(FileManager.default.fileExists(atPath: layout.cache.path), "\(contents(layout.cache))")
        XCTAssertFalse(FileManager.default.fileExists(atPath: layout.aiEngineState.path))
    }

    // ─── a request that isn't run ──────────────────────────────────────

    func testNotEnoughFreeSpaceFailsBeforeAnythingIsFetched() throws {
        let (u, core) = try aiEngineHouse()
        core.stateBody = Self.waiting
        u.freeBytes = { 500_000_000 }
        runner.calls = []
        guard case .failed(let why)? = run(u, core) else { return XCTFail("should fail") }
        XCTAssertTrue(why.contains("free space"), why)
        XCTAssertTrue(runner.ran("curl").isEmpty)
        XCTAssertEqual(core.result?["outcome"] as? String, "failed")
    }

    func testIfItsNotesCantBeWrittenNothingIsSwapped() throws {
        let (_, core) = try aiEngineHouse()
        core.stateBody = Self.waiting
        let failing = RecordFailingOps(real: fileOps)
        failing.failFile = "ai-engine.json"
        let real = AIEngineUpdater(layout: layout, runner: runner, fileOps: failing, http: core, sleeper: sleeper, corePort: Ports.real.core, log: { _ in })
        real.trust = { _ in true }
        runner.calls = []
        guard case .failed(let why)? = real.pollOnce() else { return XCTFail("should fail") }
        XCTAssertTrue(why.contains("couldn't write its own notes"), why)
        XCTAssertTrue(runner.ran("curl").isEmpty && runner.ran("tar").isEmpty)
        XCTAssertFalse(jobRunsNew())
        XCTAssertEqual(core.result?["outcome"] as? String, "failed")
    }

    func testARequestWhileTheVMIsDownIsNotActedOn() throws {
        // Anything on loopback can answer as the core then, and install-time "never" is no answer.
        let (u, core) = try aiEngineHouse(internet: "never")
        core.stateBody = Self.waiting
        // The VM is down: Lima's host agent (the role account's) listens for nothing.
        aiListenerUIDs = []
        runner.calls = []
        XCTAssertNil(run(u, core))
        XCTAssertTrue(core.posts.isEmpty, "not even claimed")
        XCTAssertTrue(runner.ran("curl").isEmpty)
        aiListenerUIDs = [4242]
        XCTAssertEqual(run(u, core), .ok)
    }

    func testTwoDownloadsOfTheSameFileDontShareATemporaryName() throws {
        _ = try systemRoot()
        try FileManager.default.createDirectory(at: layout.cache, withIntermediateDirectories: true)
        let pin = try Pins.load(share.appendingPathComponent("installer/pins.conf")).ollama
        var parts: [String] = []
        runner.on { c in
            guard c.executable == "/usr/bin/curl", let i = c.arguments.firstIndex(of: "-o") else { return nil }
            parts.append(c.arguments[i + 1])
            return nil
        }
        let dl = Downloader(runner: runner, cache: layout.cache)
        try? FileManager.default.removeItem(at: dl.path(for: pin))
        _ = try dl.ensure(pin)
        try FileManager.default.removeItem(at: dl.path(for: pin))
        _ = try dl.ensure(pin)
        XCTAssertEqual(parts.count, 2)
        XCTAssertNotEqual(parts[0], parts[1])
        XCTAssertTrue(parts[0].contains(".part-"))
    }

    func testAnUpdateWaitsForASwapsLockAndNeverFailsOnIt() throws {
        _ = try aiEngineHouse()
        let swap = try BusyLock(layout.busyLock, what: BusyLock.aiEngineWhat)
        var slept = 0.0
        final class Clock: Sleeper {
            var t = Date(timeIntervalSince1970: 1_000_000)
            var onSleep: (() -> Void)?
            func sleep(_ seconds: Double) { t = t.addingTimeInterval(seconds); onSleep?() }
            func now() -> Date { t }
        }
        let clock = Clock()
        clock.onSleep = { slept += 5; if slept >= 60 { swap.release() } }
        let got = try BusyLock.waiting(layout.busyLock, what: "update", sleeper: clock)
        XCTAssertGreaterThanOrEqual(slept, 60)
        got.release()
        // Another kind of holder is not waited for; and a swap that never ends is waited for only so long.
        let install = try BusyLock(layout.busyLock, what: "repair")
        XCTAssertThrowsError(try BusyLock.waiting(layout.busyLock, what: "update", sleeper: clock))
        install.release()
        let stuck = try BusyLock(layout.busyLock, what: BusyLock.aiEngineWhat)
        clock.onSleep = nil
        XCTAssertThrowsError(try BusyLock.waiting(layout.busyLock, what: "update", upTo: 60, sleeper: clock))
        stuck.release()
    }

    func testARepairAskedForThePinKeepsAnOllamaThatWorksWhenTheDownloadFails() throws {
        _ = try aiEngineHouse()    // 0.34.4 installed; the package pins 0.35.0
        // Offline: the download fails.
        runner.on { c in
            c.executable == "/usr/bin/curl" && c.arguments.last!.contains("ollama") ? CommandResult(status: 6, stderr: "curl: (6) Could not resolve host") : nil
        }
        let pin = try Pins.load(layout.share.appendingPathComponent("installer/pins.conf")).ollama
        try? FileManager.default.removeItem(at: layout.cache.appendingPathComponent(pin.fileName))
        try installer(repairOptions(keep: false)).run()
        XCTAssertEqual(try record().ollamaVersion, "0.34.4", "what works is kept")
        XCTAssertTrue(progress.events.contains { $0.0 == "ollama" && $0.1 == "done" && $0.2.contains("The AI engine stays at version 0.34.4") },
                      "\(progress.events)")
        XCTAssertFalse(jobRunsNew())
        XCTAssertEqual(launchd.loaded[Labels.ollama]?.running, true)
    }

    // ─── the third round ───────────────────────────────────────────────

    func testNothingIsReadOrClaimedUnlessTheRoleAccountOwnsTheCoresListener() throws {
        let (u, core) = try aiEngineHouse()
        core.stateBody = Self.waiting
        for uids in [[501], [4242, 501], [], nil] as [[Int]?] {
            aiListenerUIDs = uids
            core.posts = []
            let before = core.stateCalls
            XCTAssertNil(run(u, core), "\(String(describing: uids))")
            XCTAssertEqual(core.stateCalls, before, "not even read: \(String(describing: uids))")
            XCTAssertTrue(core.posts.isEmpty)
        }
        aiListenerUIDs = [4242]
        XCTAssertEqual(run(u, core), .ok)
    }

    func testTheListenerIsLookedAtAgainRightBeforeTheClaim() throws {
        let (u, core) = try aiEngineHouse()
        core.stateBody = Self.waiting
        // Right when the state is read, someone else takes the port.
        core.stateFor = { _ in aiListenerUIDs = [501]; return Self.waiting }
        XCTAssertNil(run(u, core))
        XCTAssertEqual(core.stateCalls, 1)
        XCTAssertTrue(core.posts.isEmpty, "no claim")
    }

    func testAJournalNamingAFolderOutsideOllamasFolderTouchesNothing() throws {
        let (_, core, _) = try cutOff(step: AIEngineSwap.switching, newAnswers: false)
        let victim = URL(fileURLWithPath: NSTemporaryDirectory()).appendingPathComponent("dmk-victim-" + UUID().uuidString.prefix(6))
        try FileManager.default.createDirectory(at: victim, withIntermediateDirectories: true)
        FileManager.default.createFile(atPath: victim.appendingPathComponent("keep").path, contents: Data("x".utf8))
        var g = guardStore.load()
        g.swap?.newFolder = victim.path
        guardStore.save(g)
        let h = settled(core)
        h.trust = { _ in true }
        XCTAssertNil(h.pollOnce())
        XCTAssertTrue(FileManager.default.fileExists(atPath: victim.appendingPathComponent("keep").path))
        XCTAssertNil(guardStore.load().swap)
        XCTAssertEqual(core.result?["outcome"] as? String, "failed")
        try? FileManager.default.removeItem(at: victim)
    }

    func testAJournalsOldFolderOutsideOllamasFolderIsNeverAJobsProgram() throws {
        let (_, core2, oldPlist) = try cutOff(step: AIEngineSwap.switching, newAnswers: false)
        let victim = URL(fileURLWithPath: NSTemporaryDirectory()).appendingPathComponent("dmk-victim-" + UUID().uuidString.prefix(6))
        try FileManager.default.createDirectory(at: victim, withIntermediateDirectories: true)
        FileManager.default.createFile(atPath: victim.appendingPathComponent("keep").path, contents: Data("x".utf8))
        var g2 = guardStore.load()
        g2.swap?.oldFolder = victim.path
        g2.swap?.oldPlist = oldPlist.replacingOccurrences(of: oldDir.appendingPathComponent("ollama").path, with: victim.appendingPathComponent("keep").path)
        guardStore.save(g2)
        let h2 = settled(core2)
        h2.trust = { _ in true }
        _ = h2.pollOnce()
        XCTAssertFalse(((try? String(contentsOf: layout.plist(Labels.ollama), encoding: .utf8)) ?? "").contains(victim.path))
        XCTAssertTrue(FileManager.default.fileExists(atPath: victim.appendingPathComponent("keep").path))
        try? FileManager.default.removeItem(at: victim)
    }

    func testOnlyOurOwnPartFilesAreLeftoversNotOtherNamesContainingPart() throws {
        let (_, core) = try aiEngineHouse()
        try FileManager.default.createDirectory(at: layout.cache, withIntermediateDirectories: true)
        let keep = ["notes.partial", "a.part2.tgz", "x.part-zzzzzzzz", "x.part-1a2b3c4d5"]
        let go = ["ollama-darwin.tgz.part-1a2b3c4d", "old.tgz.part"]
        for n in keep + go { FileManager.default.createFile(atPath: layout.cache.appendingPathComponent(n).path, contents: Data("x".utf8)) }
        core.stateBody = Self.idle
        XCTAssertNil(settled(core).pollOnce())
        for n in keep { XCTAssertTrue(FileManager.default.fileExists(atPath: layout.cache.appendingPathComponent(n).path), n) }
        for n in go { XCTAssertFalse(FileManager.default.fileExists(atPath: layout.cache.appendingPathComponent(n).path), n) }
    }

    func testNothingIsPostedToAListenerThatIsNotTheVMs() throws {
        let (_, core) = try aiEngineHouse()
        let u = settled(core)
        u.trust = { _ in true }
        aiListenerUIDs = [501]
        XCTAssertNil(u.core.claim(Self.requestID))
        XCTAssertFalse(u.core.report(Self.requestID, "tok-1", phase: "downloading"))
        u.sendOutcome(Self.requestID, "tok-1", .failed("x"))
        let beat = Heartbeat(core: u.core, id: Self.requestID, claim: "tok-1", every: 3600)
        beat.set(AIEnginePhase.switching)
        XCTAssertTrue(core.posts.isEmpty, "\(core.posts)")
        core.stateBody = #"{"schema":1,"request":null,"busy":false}"#
        let asked = core.stateCalls
        XCTAssertNil(u.core.state(), "an unverified listener's state counts as no answer")
        XCTAssertEqual(core.stateCalls, asked, "nothing is asked of an unverified listener")
        aiListenerUIDs = [4242]
        XCTAssertNotNil(u.core.state())
        XCTAssertEqual(u.core.claim(Self.requestID), "tok-1")
        XCTAssertTrue(u.core.report(Self.requestID, "tok-1", phase: "downloading"))
        u.sendOutcome(Self.requestID, "tok-1", .ok)
        XCTAssertEqual(core.result?["outcome"] as? String, "ok")
    }

    // ─── the fourth round ──────────────────────────────────────────────

    func testOnlyListenersTheHelpersConnectionCouldReachAreJudged() throws {
        let (u, core) = try aiEngineHouse()
        core.stateBody = Self.waiting
        // Someone else's listener on [::1] or a LAN address can't take our connection.
        aiListenerExtra = [(501, "[::1]"), (501, "192.168.1.20")]
        XCTAssertEqual(run(u, core), .ok)
        for bad in ["*", "[::]", "127.0.0.1"] {
            let (u2, core2) = (try updater(), try coreFake())
            core2.stateBody = Self.waitingBody("bbbbbbbbbbbbbbbb")
            aiListenerExtra = [(501, bad)]
            XCTAssertNil(run(u2, core2), bad)
            XCTAssertEqual(core2.stateCalls, 0, bad)
        }
        // Nothing that matters listens (only a [::1] one): not the core.
        aiListenerUIDs = []
        aiListenerExtra = [(4242, "[::1]")]
        let core3 = try coreFake()
        core3.stateBody = Self.waiting
        XCTAssertNil(run(try updater(), core3))
        XCTAssertEqual(core3.stateCalls, 0)
        // And no limactl call is made to find out.
        XCTAssertTrue(runner.calls.suffix(5).allSatisfy { !($0.executable + $0.arguments.joined()).contains("limactl") })
    }

    func testAnOutcomeIsKeptUntilTheListenerIsTheVMsThenSaid() throws {
        // A swap that had worked, found after a reboot while the VM is still booting.
        let (_, core, _) = try cutOff(step: AIEngineSwap.switching, newAnswers: true)
        aiListenerUIDs = []
        let h = settled(core)
        h.trust = { _ in true }
        XCTAssertNil(h.pollOnce())
        XCTAssertNil(guardStore.load().swap, "settled")
        XCTAssertEqual(try record().ollamaVersion, "0.35.0")
        XCTAssertNotNil(guardStore.load().pending, "kept")
        XCTAssertTrue(core.posts.isEmpty)
        aiListenerUIDs = [4242]
        XCTAssertNil(h.pollOnce())
        XCTAssertEqual(core.result?["outcome"] as? String, "ok")
        XCTAssertEqual(core.result?["claim"] as? String, "tok-1")
        XCTAssertNil(guardStore.load().pending)
    }

    func testAnOutcomeTooOldToMatterIsDropped() throws {
        let (_, core) = try aiEngineHouse()
        var g = AIEngineGuardState()
        g.pending = AIEnginePending(id: Self.requestID, claim: "tok-1", ok: true, reason: nil, at: sleeper.now().addingTimeInterval(-41 * 60))
        XCTAssertTrue(guardStore.save(g))
        core.stateBody = Self.idle
        XCTAssertNil(settled(core).pollOnce())
        XCTAssertNil(guardStore.load().pending)
        XCTAssertTrue(core.posts.isEmpty)
    }

    func testAHelperKilledDuringTheDownloadTellsTheCoreItWasCutOff() throws {
        let (_, core) = try aiEngineHouse()
        var g = AIEngineGuardState()
        g.active = AIEngineClaim(id: Self.requestID, claim: "tok-9", at: sleeper.now())
        XCTAssertTrue(guardStore.save(g))
        core.stateBody = Self.idle
        let before = jobRunsNew()
        XCTAssertNil(settled(core).pollOnce())
        XCTAssertEqual(core.result?["outcome"] as? String, "failed")
        XCTAssertEqual(core.result?["claim"] as? String, "tok-9")
        XCTAssertTrue((core.result?["reason"] as? String ?? "").contains("cut off"))
        XCTAssertNil(guardStore.load().active)
        XCTAssertEqual(jobRunsNew(), before)
    }

    func testTheClaimIsWrittenDownRightAfterItIsMade() throws {
        let (u, core) = try aiEngineHouse()
        core.stateBody = Self.waiting
        var seen: AIEngineClaim?
        // At the first sample of the quiet wait, mid-update, the claim is on disk.
        runner.on { [unowned self] c in
            if c.executable == "/usr/sbin/netstat", seen == nil { seen = self.guardStore.load().active }
            return nil
        }
        XCTAssertEqual(run(u, core), .ok)
        XCTAssertEqual(seen?.id, Self.requestID)
        XCTAssertEqual(seen?.claim, "tok-1")
        XCTAssertNil(guardStore.load().active, "and gone when it is done")
    }

    func testACutOffBeforeTheSwitchNeverTouchesTheJobEvenIfTheOldOneDoesntAnswerYet() throws {
        let (_, core, oldPlist) = try cutOff(step: AIEngineSwap.unpacking, newAnswers: true)
        try oldPlist.write(to: layout.plist(Labels.ollama), atomically: true, encoding: .utf8)
        aiOldServes = false      // still booting
        let boots = launchd.bootstrapped.count
        let h = settled(core)
        h.trust = { _ in true }
        _ = h.pollOnce()
        XCTAssertEqual(launchd.bootstrapped.count, boots)
        XCTAssertNotNil(launchd.loaded[Labels.ollama], "not booted out")
        XCTAssertFalse(FileManager.default.fileExists(atPath: newDir.path))
        XCTAssertEqual(try record().ollamaVersion, "0.34.4")
    }

    func testAJobThatRunsAnotherOllamaNowIsLeftAlone() throws {
        let (_, core, _) = try cutOff(step: AIEngineSwap.switching, newAnswers: true)
        // A repair has since put 0.36.0 in.
        let third = layout.ollamaDir(version: "0.36.0")
        try FileManager.default.copyItem(at: oldDir, to: third)
        let plist = layout.plist(Labels.ollama)
        try String(contentsOf: plist, encoding: .utf8)
            .replacingOccurrences(of: newDir.path, with: third.path).replacingOccurrences(of: oldDir.path, with: third.path)
            .write(to: plist, atomically: true, encoding: .utf8)
        let boots = launchd.bootstrapped.count
        let h = settled(core)
        h.trust = { _ in true }
        _ = h.pollOnce()
        XCTAssertEqual(launchd.bootstrapped.count, boots, "the job isn't touched")
        XCTAssertNotNil(launchd.loaded[Labels.ollama])
        XCTAssertTrue(FileManager.default.fileExists(atPath: third.path))
        XCTAssertFalse(FileManager.default.fileExists(atPath: newDir.path), "the new folder nobody runs goes")
        XCTAssertNil(guardStore.load().swap)
        XCTAssertTrue((core.result?["reason"] as? String ?? "").contains("repair"))
    }

    func testARepairClearsTheJournalAndLeavesTheOutcomeForTheHelper() throws {
        _ = try cutOff(step: AIEngineSwap.switching, newAnswers: true)
        try installer(repairOptions(keep: true)).run()
        let g = guardStore.load()
        XCTAssertNil(g.swap)
        XCTAssertEqual(g.pending?.id, Self.requestID)
        XCTAssertTrue((g.pending?.reason ?? "").contains("a repair"), g.pending?.reason ?? "")
    }

    func testFreeSpaceTreatsZeroAsUnknownAndFallsBack() {
        XCTAssertEqual(AIEngineUpdater.pick(important: 0, plain: 5_000_000_000, statfs: 7), 5_000_000_000)
        XCTAssertEqual(AIEngineUpdater.pick(important: nil, plain: 0, statfs: 7_000_000_000), 7_000_000_000)
        XCTAssertEqual(AIEngineUpdater.pick(important: 9, plain: 5, statfs: 7), 9)
        XCTAssertNil(AIEngineUpdater.pick(important: 0, plain: nil, statfs: 0))
        XCTAssertNotNil(AIEngineUpdater.freeSpace(at: URL(fileURLWithPath: NSTemporaryDirectory())), "the real lookup answers")
    }

    func testARepairWaitingOnASwapSaysSoOnce() throws {
        _ = try aiEngineHouse()
        let swap = try BusyLock(layout.busyLock, what: BusyLock.aiEngineWhat)
        final class Clock: Sleeper {
            var t = Date(timeIntervalSince1970: 1_000_000)
            var onSleep: (() -> Void)?
            func sleep(_ seconds: Double) { t = t.addingTimeInterval(seconds); onSleep?() }
            func now() -> Date { t }
        }
        let clock = Clock()
        var n = 0
        clock.onSleep = { n += 1; if n >= 4 { swap.release() } }
        var said: [String] = []
        let got = try BusyLock.waiting(layout.busyLock, what: "repair", sleeper: clock, say: { said.append($0) })
        got.release()
        XCTAssertEqual(said, ["Waiting for the AI engine update to finish..."])
    }

    func testTheListenerCheckFailsClosed() throws {
        let (u, core) = try aiEngineHouse()
        core.stateBody = Self.waiting
        // Foreign: an IPv4-mapped loopback, another IPv6 address, a name, something unparsed.
        for bad in ["[::ffff:127.0.0.1]", "[fe80::1]", "localhost", "garbage"] {
            let (u2, core2) = (try updater(), try coreFake())
            core2.stateBody = Self.waitingBody("cccccccccccccccc")
            aiListenerExtra = [(501, bad)]
            XCTAssertNil(run(u2, core2), bad)
            XCTAssertEqual(core2.stateCalls, 0, bad)
        }
        // Still ignored: [::1], a LAN IPv4 address.
        aiListenerExtra = [(501, "[::1]"), (501, "192.168.1.20")]
        XCTAssertEqual(run(u, core), .ok)
    }

    func testARepairsSupersedeBetweenTheHelpersLoadAndSaveIsNotLost() throws {
        let (_, core) = try aiEngineHouse()
        let h = settled(core)
        // The helper has a claim and loaded the state.
        var g = AIEngineGuardState()
        g.active = AIEngineClaim(id: Self.requestID, claim: "tok-1", at: sleeper.now())
        XCTAssertTrue(guardStore.save(g))
        var stale = h.guardStore.load()
        // A repair supersedes it meanwhile.
        guardStore.supersede(by: "a repair", now: sleeper.now())
        XCTAssertNotNil(guardStore.load().pending)
        XCTAssertNil(guardStore.load().active)
        // The helper then writes what it owns from its older copy.
        stale.handled = ["dddddddddddddddd"]
        XCTAssertTrue(h.commit(stale))
        let now = guardStore.load()
        XCTAssertEqual(now.pending?.id, Self.requestID, "the note survives")
        XCTAssertNil(now.active, "and the claim stays superseded")
        XCTAssertEqual(now.handled, ["dddddddddddddddd"])
        // The lock file is root's own 0600.
        var st = stat()
        XCTAssertEqual(stat(layout.aiEngineLock.path, &st), 0)
        XCTAssertEqual(st.st_mode & 0o777, 0o600)
    }

    func testAHelperKilledJustAfterTheSwitchStillReportsWhatHappened() throws {
        let (u, core) = try aiEngineHouse()
        try #"{"schema":1,"version":"1.2.0","commit":"\#(String(repeating: "b", count: 40))","repo_url":"https://example.org/d.git","tag":"v1.2.0"}"#
            .write(to: layout.share.appendingPathComponent("build.json"), atomically: true, encoding: .utf8)
        core.stateBody = Self.waiting
        // When side.json is written (the last step), the state file already says how it ended.
        var atSide: AIEngineGuardState?
        runner.on { [unowned self] c in
            if (c.executable + c.arguments.joined(separator: " ")).contains("limactl"), c.arguments.contains("shell"), c.stdin != nil, atSide == nil {
                atSide = self.guardStore.load()
            }
            return nil
        }
        XCTAssertEqual(run(u, core), .ok)
        let snap = try XCTUnwrap(atSide)
        XCTAssertNil(snap.swap, "the journal is cleared")
        XCTAssertEqual(snap.pending?.ok, true, "in the same step the outcome is written")
        // The helper was killed right there: the state is that snapshot, the core heard nothing.
        XCTAssertTrue(guardStore.save(snap))
        let core2 = try coreFake()
        core2.stateBody = Self.idle
        let h = settled(core2)
        h.trust = { _ in true }
        XCTAssertNil(h.pollOnce())
        XCTAssertEqual(core2.result?["outcome"] as? String, "ok", "the real outcome, not \"nothing changed\"")
    }

    func testNothingListeningIsSaidAsThatAndRejectedOutcomesAreLoggedOnce() throws {
        let (u, core) = try aiEngineHouse()
        core.stateBody = Self.waiting
        aiListenerUIDs = []
        XCTAssertNil(run(u, core))
        XCTAssertTrue(progress.lines.contains { $0.contains("nothing listens on the core's port") }, progress.lines.joined(separator: "\n"))
        XCTAssertFalse(progress.lines.contains { $0.contains("couldn't see who listens") })
        aiListenerUIDs = nil
        XCTAssertNil(run(try updater(), core))
        XCTAssertTrue(progress.lines.contains { $0.contains("couldn't see who listens") })
        // An outcome the core won't take: said once across polls.
        aiListenerUIDs = [4242]
        var g = AIEngineGuardState()
        g.pending = AIEnginePending(id: Self.requestID, claim: "tok-1", ok: true, reason: nil, at: sleeper.now())
        XCTAssertTrue(guardStore.save(g))
        let rejecting = AIEngineUpdater(layout: layout, runner: runner, fileOps: fileOps, http: RejectingHTTP(inner: core), sleeper: sleeper, corePort: Ports.real.core,
                                        log: { [unowned self] in self.progress.log($0) })
        rejecting.trust = { _ in true }
        for _ in 0..<3 { _ = rejecting.pollOnce() }
        XCTAssertEqual(progress.lines.filter { $0.contains("hasn't taken the outcome") }.count, 1)
        XCTAssertNotNil(guardStore.load().pending, "kept for the next poll")
    }
}

/// A core that answers state but refuses every report.
final class RejectingHTTP: HTTPClient {
    let inner: CoreFake
    init(inner: CoreFake) { self.inner = inner }
    func get(_ url: String, timeout: TimeInterval) -> HTTPResponse? { inner.get(url, timeout: timeout) }
    func post(_ url: String, json: Data, headers: [String: String], timeout: TimeInterval) -> HTTPResponse? {
        HTTPResponse(status: 409)
    }
}
