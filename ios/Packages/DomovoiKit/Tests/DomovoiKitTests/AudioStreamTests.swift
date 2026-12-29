import XCTest
@testable import DomovoiKit

/// The three audio routes the server's `outside_signin` gate covers carry
/// `?device_token=` (``AudioStream``), under the same rule the request path
/// and ``VideoStream`` use, and nothing else does.
@MainActor
final class AudioStreamTests: XCTestCase {

    private let houseA = "http://10.0.0.42:6369"
    private let houseB = "http://10.0.0.43:6369"
    private let tokenA = "household-aaa"
    private let tokenB = "household-bbb"

    override func setUp() {
        super.setUp()
        StubURLProtocol.reset()
    }

    override func tearDown() {
        StubURLProtocol.reset()
        super.tearDown()
    }

    private func store(token: String?) -> InMemoryShellStore {
        let store = InMemoryShellStore(serverURL: houseA, token: token)
        store.trustServer(houseA, identity: TestIdentity.real.pin)
        return store
    }

    private func container(_ store: InMemoryShellStore) -> AppContainer {
        AppContainer(
            store: store,
            vault: TokenVault(items: InMemoryKeychain()),
            lock: HouseholdLock(),
            clock: { 0 },
            configuration: StubURLProtocol.session(timeout: 1)
        )
    }

    private func answerHealth() {
        StubURLProtocol.dispatch { request in
            guard let url = request.url,
                  let parts = URLComponents(url: url, resolvingAgainstBaseURL: false),
                  parts.path == "/api/health"
            else { return .json("{}", status: 404) }
            let challenge = parts.queryItems?.first { $0.name == "challenge" }?.value
            return .json((try? TestIdentity.real.healthBody(challenge: challenge)) ?? "{}")
        }
    }

    // MARK: - which paths

    func testOnlyTheThreeAudioRoutesAreGated() {
        for path in [
            "/api/music/library/12/audio",
            "/api/podcasts/episodes/9/audio",
            "/api/podcasts/episodes/9/audio?download=1",
            "/api/audiobooks/3/audio",
            "/api/audiobooks/3/audio?file=a%20b.mp3",
        ] {
            XCTAssertTrue(AudioStream.isGated(path), path)
        }
        for path in [
            "/api/music/library/12/cover",
            "/api/music/library/12/lyrics",
            "/api/audiobooks/3/download",
            "/api/audiobooks/3/position?device_id=x",
            "/api/videos/stream?library_id=a",
            "/api/music/library/audio",
            "/api/music/library/x/audio",
            "/api/music/library/12/audio/more",
            "/api/music/library/../12/audio",
            "/api/podcasts/12/audio",
            "https://example.org/api/music/library/12/audio",
            "file:///var/mobile/song.m4a",
            "",
        ] {
            XCTAssertFalse(AudioStream.isGated(path), path)
        }
    }

    // MARK: - the URL

    func testEachGatedRouteCarriesTheTokenInItsQuery() async {
        answerHealth()
        let client = container(store(token: tokenA)).client
        _ = await client.renewIdentity(forAddress: houseA)

        let plain = AudioStream.url(for: "/api/music/library/12/audio", client: client)
        let episode = AudioStream.url(for: "/api/podcasts/episodes/9/audio?download=1", client: client)
        let book = AudioStream.url(for: "/api/audiobooks/3/audio?file=a%20b.mp3", client: client)

        XCTAssertEqual("\(houseA)/api/music/library/12/audio?device_token=\(tokenA)", plain?.absoluteString)
        XCTAssertEqual(
            "\(houseA)/api/podcasts/episodes/9/audio?download=1&device_token=\(tokenA)",
            episode?.absoluteString
        )
        XCTAssertEqual(
            "\(houseA)/api/audiobooks/3/audio?file=a%20b.mp3&device_token=\(tokenA)",
            book?.absoluteString
        )
    }

    /// A token may hold `+`, `/`, `=`, `&`, `#` and a space; every one is
    /// escaped, read back on the wire spelling (`URL.path` would hide it).
    func testTheTokenIsEscapedForAQuery() async {
        answerHealth()
        let odd = "a+b/c=d&e#f g-12"
        let client = container(store(token: odd)).client
        _ = await client.renewIdentity(forAddress: houseA)

        let url = AudioStream.url(for: "/api/music/library/12/audio", client: client)

        XCTAssertEqual(
            "\(houseA)/api/music/library/12/audio?device_token=a%2Bb%2Fc%3Dd%26e%23f%20g-12",
            url?.absoluteString
        )
        let back = URLComponents(url: url!, resolvingAgainstBaseURL: false)?
            .queryItems?.first { $0.name == "device_token" }?.value
        XCTAssertEqual(odd, back)
    }

    func testAPhoneWithNoTokenGetsTheBareAddress() async {
        answerHealth()
        let client = container(store(token: nil)).client
        _ = await client.renewIdentity(forAddress: houseA)

        let url = AudioStream.url(for: "/api/music/library/12/audio", client: client)

        XCTAssertEqual("\(houseA)/api/music/library/12/audio", url?.absoluteString)
    }

    /// A server that has not proved itself gets no token, the rule the
    /// request path and the video stream both keep.
    func testAServerThatHasNotProvedItselfGetsNoToken() async {
        StubURLProtocol.dispatch { _ in .json(#"{"ok":true}"#) }
        let client = container(store(token: tokenA)).client
        _ = await client.renewIdentity(forAddress: houseA)

        let url = AudioStream.url(for: "/api/music/library/12/audio", client: client)

        XCTAssertEqual("\(houseA)/api/music/library/12/audio", url?.absoluteString)
    }

    func testNothingElseGetsAToken() async {
        answerHealth()
        let client = container(store(token: tokenA)).client
        _ = await client.renewIdentity(forAddress: houseA)

        XCTAssertEqual(
            "\(houseA)/api/music/library/12/cover",
            AudioStream.url(for: "/api/music/library/12/cover", client: client)?.absoluteString
        )
        XCTAssertEqual(
            "file:///var/mobile/Media/song.m4a",
            AudioStream.url(for: "file:///var/mobile/Media/song.m4a", client: client)?.absoluteString
        )
        XCTAssertEqual(
            "https://radio.example.org/live",
            AudioStream.url(for: "https://radio.example.org/live", client: client)?.absoluteString
        )
    }

    /// After a house switch the address is built on the **new** house with the
    /// **new** house's token, and a house this phone has no token for gets
    /// none: the old house's token is never carried across.
    func testAHouseSwitchUsesTheNewHousesTokenAndNeverTheOldOne() async {
        answerHealth()
        let store = store(token: tokenA)
        store.trustServer(houseB, identity: TestIdentity.real.pin)
        let client = container(store).client
        _ = await client.renewIdentity(forAddress: houseA)
        XCTAssertEqual(
            "\(houseA)/api/music/library/12/audio?device_token=\(tokenA)",
            AudioStream.url(for: "/api/music/library/12/audio", client: client)?.absoluteString
        )

        // House B: paired with its own token.
        store.setToken(tokenB, for: houseB)
        XCTAssertTrue(store.setServerURL(houseB))
        _ = await client.renewIdentity(forAddress: houseB)
        let b = AudioStream.url(for: "/api/music/library/12/audio", client: client)?.absoluteString
        XCTAssertEqual("\(houseB)/api/music/library/12/audio?device_token=\(tokenB)", b)
        XCTAssertFalse(b?.contains(tokenA) ?? true)

        // Then a house this phone has no token for at all.
        let houseC = "http://10.0.0.44:6369"
        store.trustServer(houseC, identity: TestIdentity.real.pin)
        XCTAssertTrue(store.setServerURL(houseC))
        _ = await client.renewIdentity(forAddress: houseC)
        let c = AudioStream.url(for: "/api/music/library/12/audio", client: client)?.absoluteString
        XCTAssertEqual("\(houseC)/api/music/library/12/audio", c)
    }

    // MARK: - the player

    private func player(token: String?) async -> (PlayerModel, FakePlayerEngine) {
        answerHealth()
        let client = container(store(token: token)).client
        _ = await client.renewIdentity(forAddress: houseA)
        let engine = FakePlayerEngine()
        let model = PlayerModel(
            client: client,
            deviceID: "phone-1",
            engine: engine,
            session: RecordingPlayerAudioSession(),
            nowPlaying: RecordingNowPlayingPublisher(),
            clock: PlayerTestClock(nowMs: 10_000)
        )
        return (model, engine)
    }

    func testThePlayerHandsTheEngineTheTokenedAddressForEachKind() async {
        let (model, engine) = await player(token: tokenA)

        model.play([PlayerSeed.transmission, PlayerSeed.episode], startAt: 0)

        let held = engine.lastSetItems
        XCTAssertEqual(2, held.count)
        for url in held {
            XCTAssertTrue(url.hasSuffix("device_token=\(tokenA)"), url)
        }
    }

    func testAnUnpairedPlayerHandsTheEngineBareAddresses() async {
        let (model, engine) = await player(token: nil)

        model.play([PlayerSeed.transmission, PlayerSeed.episode], startAt: 0)

        for url in engine.lastSetItems { XCTAssertFalse(url.contains("device_token"), url) }
    }

    // MARK: - out of logs

    func testRedactBlanksTheTokenWhereverItSits() {
        let url = URL(string: "\(houseA)/api/audiobooks/3/audio?file=a&device_token=\(tokenA)&x=1")!
        XCTAssertEqual(
            "\(houseA)/api/audiobooks/3/audio?file=a&device_token=REDACTED&x=1",
            AudioStream.redacted(url)
        )
        XCTAssertEqual(
            "The operation couldn't be completed (\(houseA)/api/music/library/12/audio?device_token=REDACTED)",
            AudioStream.redact(
                "The operation couldn't be completed (\(houseA)/api/music/library/12/audio?device_token=\(tokenA))"
            )
        )
        XCTAssertEqual("no token here", AudioStream.redact("no token here"))
        XCTAssertFalse(AudioStream.redact("DEVICE_TOKEN=\(tokenA)").contains(tokenA))
    }

    /// The URL a player holds is never described by this app: the only text
    /// an engine failure produces goes through ``AudioStream/redact(_:)``.
    func testARedactedUrlNeverHoldsTheTokenWhatEverTheRoute() async {
        answerHealth()
        let client = container(store(token: tokenA)).client
        _ = await client.renewIdentity(forAddress: houseA)
        for path in [
            "/api/music/library/12/audio",
            "/api/podcasts/episodes/9/audio?download=1",
            "/api/audiobooks/3/audio?file=a%20b.mp3",
        ] {
            let url = AudioStream.url(for: path, client: client)!
            XCTAssertTrue(url.absoluteString.contains(tokenA))
            XCTAssertFalse(AudioStream.redacted(url).contains(tokenA), path)
            XCTAssertFalse(AudioStream.redact("failed: \(url)").contains(tokenA), path)
        }
    }

    // MARK: - an unpaired phone outside the home

    nonisolated private static let outsideHome = """
    {"code":"outside_home","detail":"You're connecting from outside your home network. \
    Sign in or pair this browser to continue."}
    """
    nonisolated private static let sentence = "You're connecting from outside your home network. Sign in or pair this browser to continue."

    /// A load that goes through the client (a cover, a download) reads the
    /// server's own sentence out of the 401, not "couldn't load".
    func testOutsideHomeGivesTheServersSentence() async {
        StubURLProtocol.dispatch { request in
            if request.url?.path == "/api/health" {
                let challenge = URLComponents(url: request.url!, resolvingAgainstBaseURL: false)?
                    .queryItems?.first { $0.name == "challenge" }?.value
                return .json((try? TestIdentity.real.healthBody(challenge: challenge)) ?? "{}")
            }
            return .json(Self.outsideHome, status: 401)
        }
        let client = container(store(token: nil)).client

        var outcome: DomovoiError?
        do { _ = try await client.get("/api/music/library/12/cover", as: [String: String].self) }
        catch let error as DomovoiError { outcome = error }
        catch {}

        let trouble = try? XCTUnwrap(outcome)
        XCTAssertEqual(Self.sentence, trouble?.houseSentence)
        XCTAssertEqual(Self.sentence, trouble.map(loadErrorText))
        XCTAssertEqual(Self.sentence, trouble.map { failureText("Saving the song", $0) })
        XCTAssertEqual(false, trouble?.failure?.deviceTokenRequired, "it is not a lost pairing")
    }

    // MARK: - edges

    func testTheTokenGoesBeforeAFragmentNeverInIt() async {
        answerHealth()
        let client = container(store(token: tokenA)).client
        _ = await client.renewIdentity(forAddress: houseA)

        let withQuery = AudioStream.url(for: "/api/audiobooks/3/audio?file=a#t=5", client: client)
        let bareRoute = AudioStream.url(for: "/api/music/library/12/audio#t=5", client: client)

        XCTAssertEqual("\(houseA)/api/audiobooks/3/audio?file=a&device_token=\(tokenA)#t=5", withQuery?.absoluteString)
        XCTAssertEqual("\(houseA)/api/music/library/12/audio?device_token=\(tokenA)#t=5", bareRoute?.absoluteString)
    }

    /// A `//host` path, an `@` in the path or userinfo, a full URL on another
    /// host: none gets a token, and none is a gated route.
    func testNoOtherHostIsEverGivenTheToken() async {
        answerHealth()
        let client = container(store(token: tokenA)).client
        _ = await client.renewIdentity(forAddress: houseA)

        for path in [
            "//evil.example/api/music/library/12/audio",
            "//evil.example@10.0.0.42:6369/api/music/library/12/audio",
            "/@evil.example/api/music/library/12/audio",
            "/api/music/library/12@evil.example/audio",
            "/api/music/library/12/audio@evil.example",
            "http://evil.example/api/music/library/12/audio",
            "http://10.0.0.42:6369@evil.example/api/music/library/12/audio",
            "@evil.example/api/music/library/12/audio",
        ] {
            let url = AudioStream.url(for: path, client: client)
            XCTAssertFalse(url?.absoluteString.contains("device_token") ?? false, path)
            XCTAssertFalse(url?.absoluteString.contains(tokenA) ?? false, path)
        }
    }

    // MARK: - the player: a house switch, and a cold gate

    private let one = PlayerServerScope(address: "http://10.0.0.42:6369", fingerprint: "AA")
    private let other = PlayerServerScope(address: "http://10.0.0.99:6369", fingerprint: "BB")

    /// A phone song playing with the old house's items queued behind it: the
    /// switch leaves the engine holding the phone song and nothing of the old
    /// house, whose addresses carry its token.
    func testAHouseSwitchLeavesNothingOfTheOldHouseInTheEngine() async {
        let (model, engine) = await player(token: tokenA)
        model.serverChanged(to: one)
        model.play([PlayerSeed.phoneSong, PlayerSeed.transmission, PlayerSeed.episode], startAt: 0)
        XCTAssertEqual(3, engine.lastSetItems.count)
        XCTAssertTrue(engine.lastSetItems[1].contains("device_token=\(tokenA)"))

        model.serverChanged(to: other)

        XCTAssertEqual(["file:///var/music/pocketful.m4a"], engine.lastSetItems)
        XCTAssertEqual([PlayerSeed.phoneSong.uid], model.queue.map(\.uid))
        XCTAssertFalse(engine.lastSetItems.contains { $0.contains("device_token") })
    }

    /// The same house at a new address changes nothing in the engine.
    func testTheSameHouseAtANewAddressLeavesTheEngineAlone() async {
        let (model, engine) = await player(token: tokenA)
        model.serverChanged(to: one)
        model.play([PlayerSeed.transmission, PlayerSeed.episode], startAt: 0)
        let before = engine.lastSetItems

        model.serverChanged(to: PlayerServerScope(address: "http://192.168.1.9:6369", fingerprint: "AA"))

        XCTAssertEqual(before, engine.lastSetItems)
        XCTAssertEqual(2, model.queue.count)
    }

    // MARK: - a cold gate

    /// A client whose gate has proved nothing, over a house whose
    /// `/api/health` answer the case holds until it says (bounded, so a case
    /// that forgets to release fails on an assertion rather than hanging).
    private struct ColdHouse {
        let model: PlayerModel
        let engine: FakePlayerEngine
        let health: HealthGate
    }

    private final class HealthGate: @unchecked Sendable {
        private let gate = DispatchSemaphore(value: 0)
        private let seen = Shared<Int>(0)
        var arrivals: Int { seen.current }
        func release() { gate.signal() }
        func hold(_ request: URLRequest) {
            seen.mutate { $0 += 1 }
            _ = gate.wait(timeout: .now() + 10)
        }
    }

    private func coldHouse() -> ColdHouse {
        StubURLProtocol.answerConcurrently()
        let health = HealthGate()
        StubURLProtocol.dispatch { request in
            guard let url = request.url,
                  let parts = URLComponents(url: url, resolvingAgainstBaseURL: false),
                  parts.path == "/api/health"
            else { return .json("{}", status: 404) }
            health.hold(request)
            let challenge = parts.queryItems?.first { $0.name == "challenge" }?.value
            return .json((try? TestIdentity.real.healthBody(challenge: challenge)) ?? "{}")
        }
        let client = container(store(token: tokenA)).client   // no proof taken yet
        let engine = FakePlayerEngine()
        let model = PlayerModel(
            client: client, deviceID: "phone-1", engine: engine,
            session: RecordingPlayerAudioSession(), nowPlaying: RecordingNowPlayingPublisher(),
            clock: PlayerTestClock(nowMs: 10_000)
        )
        return ColdHouse(model: model, engine: engine, health: health)
    }

    private var setItemCalls: (FakePlayerEngine) -> Int {
        { e in e.calls.filter { if case .setItems = $0 { return true } else { return false } }.count }
    }

    /// A play on a cold gate whose first item has not loaded starts with bare
    /// addresses, takes the proof, and hands the engine the same place again
    /// with the token in.
    func testAColdGateTakesTheProofAndRebuildsWithTheToken() async {
        let h = coldHouse()
        h.engine.slowLoads = true     // the bare item has not loaded

        h.model.play([PlayerSeed.transmission], startAt: 0)
        XCTAssertFalse(h.engine.lastSetItems[0].contains("device_token"), "nothing proved yet")
        await settleOnWall({ h.health.arrivals > 0 }, "the proof being asked for", limit: 120)
        h.health.release()

        await settleOnWall(
            { h.engine.lastSetItems.first?.contains("device_token=\(self.tokenA)") == true },
            "the rebuilt address", limit: 120
        )
    }

    /// The rebuild is at the place the caller meant: a resumed podcast whose
    /// bare item has not loaded reports 0, and must not start over.
    func testTheRebuildKeepsTheResumeOffsetNotTheEnginesClock() async {
        let h = coldHouse()
        h.engine.slowLoads = true

        h.model.play([PlayerSeed.episode], startAt: 0, resumeSec: 1_234)
        h.engine.currentTimeSec = 0   // a source that failed or has not loaded
        await settleOnWall({ h.health.arrivals > 0 }, "the proof being asked for", limit: 120)
        h.health.release()
        await h.model.settleProofForTests()

        XCTAssertTrue(h.engine.lastSetItems[0].contains("device_token=\(tokenA)"))
        XCTAssertEqual(1_234, h.engine.lastOffset)
        XCTAssertEqual(2, setItemCalls(h.engine))
    }

    /// A house that is not behind a proxy plays the bare address: once the
    /// item is playing, taking the proof changes nothing and nothing is
    /// re-buffered.
    func testAnItemAlreadyPlayingIsLeftAlone() async {
        let h = coldHouse()                       // the fake plays at once

        h.model.play([PlayerSeed.transmission], startAt: 0)
        XCTAssertEqual(.playing, h.engine.status)
        await settleOnWall({ h.health.arrivals > 0 }, "the proof being asked for", limit: 120)
        h.health.release()
        await h.model.settleProofForTests()

        XCTAssertEqual(1, setItemCalls(h.engine), "no rebuild for an item that is playing")
        XCTAssertFalse(h.engine.lastSetItems[0].contains("device_token"))
    }

    /// A pause while the proof is being taken stays a pause: the rebuild
    /// hands the engine the sources and does not play.
    func testAPauseDuringTheProofIsNotResumed() async {
        let h = coldHouse()
        h.engine.slowLoads = true

        h.model.play([PlayerSeed.transmission], startAt: 0)
        await settleOnWall({ h.health.arrivals > 0 }, "the proof being asked for", limit: 120)
        h.model.pause()
        h.engine.status = .idle       // paused before it ever loaded
        let plays = h.engine.playCount
        h.health.release()
        await h.model.settleProofForTests()

        XCTAssertTrue(h.engine.lastSetItems[0].contains("device_token=\(tokenA)"), "still rebuilt with the token")
        XCTAssertEqual(plays, h.engine.playCount, "nobody asked it to play again")
        XCTAssertFalse(h.model.isPlaying)
    }

    /// A skip takes the proof the same way a play does: from a phone song
    /// (nothing gated, so nothing was asked) to a library song on a cold gate.
    func testASkipOnAColdGateTakesTheProofToo() async {
        let h = coldHouse()
        h.engine.slowLoads = true
        h.model.play([PlayerSeed.phoneSong, PlayerSeed.transmission], startAt: 0)
        XCTAssertEqual(0, h.health.arrivals, "a phone song needs no proof")

        h.model.next()
        await settleOnWall({ h.health.arrivals > 0 }, "the proof being asked for", limit: 120)
        h.health.release()
        await h.model.settleProofForTests()

        XCTAssertTrue(h.engine.lastSetItems[0].contains("device_token=\(tokenA)"))
    }

    /// What the engine was told after the last time it was handed sources.
    private func callsAfterLastSetItems(_ engine: FakePlayerEngine) -> [FakePlayerEngine.Call] {
        guard let last = engine.calls.lastIndex(where: { if case .setItems = $0 { return true } else { return false } })
        else { return [] }
        return Array(engine.calls[(last + 1)...])
    }

    /// `resume()` on an item that failed on a proxied house: it rebuilds
    /// without playing and plays afterwards. The proof's rebuild must go on
    /// playing, or the play button says playing over silence.
    func testAResumeOnAColdGateStillPlaysAfterTheProofsRebuild() async {
        let h = coldHouse()
        h.engine.slowLoads = true
        h.model.play([PlayerSeed.transmission], startAt: 0)
        await settleOnWall({ h.health.arrivals > 0 }, "the first proof", limit: 120)
        h.model.pause()
        h.engine.status = .failed("401")
        h.model.resume()
        XCTAssertTrue(h.model.isPlaying)
        for _ in 0..<3 { h.health.release() }
        await h.model.settleProofForTests()

        XCTAssertTrue(h.engine.lastSetItems[0].contains("device_token=\(tokenA)"))
        XCTAssertTrue(callsAfterLastSetItems(h.engine).contains(.play), "the rebuilt sources are played")
    }

    /// The same, with a pause while the proof is being taken: still a pause.
    func testAPauseDuringAResumesProofIsStillAPause() async {
        let h = coldHouse()
        h.engine.slowLoads = true
        h.model.play([PlayerSeed.transmission], startAt: 0)
        await settleOnWall({ h.health.arrivals > 0 }, "the first proof", limit: 120)
        h.model.pause()
        h.engine.status = .failed("401")
        h.model.resume()
        h.model.pause()
        h.engine.status = .idle
        for _ in 0..<3 { h.health.release() }
        await h.model.settleProofForTests()

        XCTAssertTrue(h.engine.lastSetItems[0].contains("device_token=\(tokenA)"))
        XCTAssertFalse(callsAfterLastSetItems(h.engine).contains(.play), "nobody asked it to play")
        XCTAssertFalse(h.model.isPlaying)
    }

    /// A restore the person left paused: the engine's own `wantsToPlay` can
    /// read true (a real queue player keeps its rate after `removeAllItems`),
    /// and the proof's rebuild must still not play.
    func testAPausedRestoreOnAColdGateIsNotPlayedByTheRebuild() async {
        let h = coldHouse()
        h.engine.slowLoads = true
        h.model.play([PlayerSeed.transmission], startAt: 0)
        await settleOnWall({ h.health.arrivals > 0 }, "the proof being asked for", limit: 120)
        h.model.pause()
        h.engine.status = .idle
        h.engine.wantsToPlay = true   // what a real engine can say here
        h.health.release()
        await h.model.settleProofForTests()

        XCTAssertTrue(h.engine.lastSetItems[0].contains("device_token=\(tokenA)"))
        XCTAssertFalse(callsAfterLastSetItems(h.engine).contains(.play), "the model was paused")
        XCTAssertFalse(h.model.isPlaying)
    }
}
