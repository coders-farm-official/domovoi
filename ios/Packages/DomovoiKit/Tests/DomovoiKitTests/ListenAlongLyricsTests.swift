import Foundation
import XCTest
@testable import DomovoiKit

/// The lyrics of listening along (1.6.2): the session's reading of where the
/// room's song is as the phone hears it, and the lyrics model that follows it.
/// Android's `ListenAlongTest` (the reading and the hand-off) and
/// `LyricsPanelTest` (the follow, the nudge, the standing still).
///
/// **No real waits and no real clock.** The listening model and the lyrics
/// model both read an injected clock, and the lyrics model's own tick is
/// driven by hand (``MusicRoomLyricsModel/syncListening()``,
/// ``MusicRoomLyricsModel/republish()``), so nothing here depends on how
/// loaded the runner is.
@MainActor
final class ListenAlongLyricsTests: XCTestCase {

    private let server = "http://10.0.0.42:6369"
    private let stream = "http://10.0.0.42:8051"
    private let streamDen = "http://10.0.0.42:8052"

    override func setUp() {
        super.setUp()
        StubURLProtocol.reset()
    }

    override func tearDown() {
        StubURLProtocol.reset()
        super.tearDown()
    }

    // MARK: - the rig

    /// The now-playing poll's wait, released by hand: one `tick()` is one
    /// interval passing. No real time anywhere.
    /// The poll's wait, driven by the test: `tick()` lets one wait return. An
    /// `AsyncStream` underneath, so a cancelled wait just ends (no stored
    /// continuations to resume).
    final class PollGate: @unchecked Sendable {
        private let lock = NSLock()
        private var iterating = 0
        private var asked_ = 0
        private let feed: AsyncStream<Void>.Continuation
        /// One iterator for the gate's whole life: dropping it between waits
        /// could end the stream. Only the poll loop waits, one at a time.
        private let iterator: IteratorBox

        final class IteratorBox: @unchecked Sendable {
            var it: AsyncStream<Void>.Iterator
            init(_ it: AsyncStream<Void>.Iterator) { self.it = it }
        }

        init() {
            let (ticks, feed) = AsyncStream<Void>.makeStream(bufferingPolicy: .unbounded)
            self.feed = feed
            iterator = IteratorBox(ticks.makeAsyncIterator())
        }

        /// How many waits have been asked for.
        var asked: Int { lock.lock(); defer { lock.unlock() }; return asked_ }
        /// How many waits are suspended now.
        var waiters: Int { lock.lock(); defer { lock.unlock() }; return iterating }

        func wait() async throws {
            bump(1, asked: 1)
            defer { bump(-1, asked: 0) }
            guard await iterator.it.next() != nil, !Task.isCancelled else { throw CancellationError() }
        }

        private func bump(_ waiting: Int, asked: Int) {
            lock.lock(); defer { lock.unlock() }
            iterating += waiting; asked_ += asked
        }

        func tick() { feed.yield() }
    }

    private struct Rig {
        let gate: PollGate
        let model: ListenAlongModel
        let audio: RecordingListenAlongAudio
        let clock: Shared<Int64>
        let container: AppContainer
    }

    private func nowPlaying(
        _ room: String = "kitchen", track: Int64? = 7, state: String = "play", elapsed: Double = 12
    ) -> String {
        let id = track.map { #""track_id":\#($0),"# } ?? ""
        return #"{"room_id":"\#(room)","state":"\#(state)","elapsed_sec":\#(elapsed),\#(id)"song":{"title":"Roses","artist":"Outkast","duration_sec":200}}"#
    }

    private func rig(_ house: ListenAlongTests.House, ahead: Int64? = 2_000, timeout: Double = 1) -> Rig {
        house.install()
        let store = InMemoryShellStore(serverURL: server, token: "household-abc")
        store.trustServer(server, identity: TestIdentity.real.pin)
        let container = AppContainer(
            store: store,
            vault: TokenVault(items: InMemoryKeychain()),
            lock: HouseholdLock(),
            clock: { 0 },
            configuration: StubURLProtocol.session(timeout: timeout)
        )
        let audio = RecordingListenAlongAudio()
        audio.ahead = ahead
        let clock = Shared<Int64>(1_000)
        let gate = PollGate()
        let model = ListenAlongModel(
            client: container.client,
            deviceID: "ios-0011223344556677",
            audio: audio,
            session: RecordingPlayerAudioSession(),
            lockScreen: RecordingNowPlayingPublisher(),
            // The heartbeat loop and any long wait never return; a reconnect's
            // short one does.
            wait: { sec in if sec >= 5 { try await Task.sleep(for: .seconds(3600)) } },
            clock: { clock.current },
            pollWait: { _ in try await gate.wait() }
        )
        addTeardownBlock { @MainActor in model.abandon() }
        return Rig(gate: gate, model: model, audio: audio, clock: clock, container: container)
    }

    private func joined(host: String = "kitchen", url: String? = nil) -> StubURLProtocol.Answer {
        .json("""
        {"room_id":"kitchen","host_room":"\(host)","stream_url":"\(url ?? stream)","state":"play",
         "listeners":[],"heartbeat_sec":15}
        """)
    }

    private func settleUntil(_ done: @MainActor () -> Bool, _ what: String, file: StaticString = #filePath, line: UInt = #line) async {
        await settleOnWall(done, what, file: file, line: line)
    }

    /// A joined session whose first reading is in.
    private func listening(
        track: Int64? = 7, state: String = "play", elapsed: Double = 12, ahead: Int64? = 2_000
    ) async -> Rig {
        let house = ListenAlongTests.House()
        house.on("/api/music/listen/join", joined())
        house.on("/api/music/now-playing", .json("[\(nowPlaying(track: track, state: state, elapsed: elapsed))]"))
        let r = rig(house, ahead: ahead)
        let ok = await r.model.joinNow("kitchen")
        XCTAssertTrue(ok)
        await settleUntil({ r.model.heard != nil }, "a reading")
        return r
    }

    // MARK: - the reading (ListenAlongTest)

    func testTheLyricsReadingIsTheRoomsClockLessWhatThePhoneHasNotPlayed() async {
        let r = await listening(elapsed: 12, ahead: 2_000)
        XCTAssertEqual(7, r.model.heard?.trackID)
        XCTAssertEqual(10.0, r.model.heard?.positionSec ?? -1, accuracy: 0.001)
        XCTAssertEqual(1_000, r.model.heard?.readAtMs, "stamped with the injected clock")
        XCTAssertEqual(true, r.model.heard?.measured)
    }

    func testAPlayerThatCannotTellIsTheRoomsOwnClockAndNotMeasured() async {
        let r = await listening(elapsed: 12, ahead: nil)
        XCTAssertEqual(12.0, r.model.heard?.positionSec ?? -1, accuracy: 0.001)
        XCTAssertEqual(false, r.model.heard?.measured)
    }

    func testAHandOffForgetsTheOtherRoomsReading() async {
        let house = ListenAlongTests.House()
        house.on("/api/music/listen/join", joined())
        house.on("/api/music/listen/heartbeat", .json("""
        {"listening":true,"room_id":"kitchen","host_room":"den","stream_url":"\(streamDen)","state":"play",
         "listeners":[],"heartbeat_sec":15}
        """))
        // The stand-in house has no row for the den, so nothing replaces it.
        house.on("/api/music/now-playing", .json("[\(nowPlaying())]"))
        let r = rig(house)
        _ = await r.model.joinNow("kitchen")
        await settleUntil({ r.model.heard != nil }, "a reading")

        await r.model.beat()

        XCTAssertEqual("den", r.model.hostRoom)
        XCTAssertNil(r.model.heard, "another room's player: its song isn't known yet")
        XCTAssertNil(r.model.lyricsAnchor(for: 7))
    }

    func testTheRoomJoinedFromIsNotTheHostsSongAndIsNeverRead() async {
        // Joined from the kitchen, which is in the den's shared queue: only
        // the den's own row is the music the phone hears.
        let house = ListenAlongTests.House()
        house.on("/api/music/listen/join", joined(host: "den", url: streamDen))
        house.on("/api/music/now-playing", .json("[\(nowPlaying("kitchen", track: 7))]"))
        let r = rig(house)
        _ = await r.model.joinNow("kitchen")
        await r.model.readNowPlaying()
        XCTAssertNil(r.model.heard)
    }

    func testTheDelayIsTheMiddleOfTheLastFiveReadings() async {
        // The join's own read is the first sample (2 s).
        let r = await listening(elapsed: 12, ahead: 2_000)
        for ms in [1_000, 1_000, 1_000] as [Int64] {
            r.audio.ahead = ms
            await r.model.readNowPlaying()
        }
        XCTAssertEqual(11.0, r.model.heard?.positionSec ?? -1, accuracy: 0.001, "2,1,1,1: the middle is 1 s")
        // One odd reading doesn't hop the lines.
        r.audio.ahead = 9_000
        await r.model.readNowPlaying()
        XCTAssertEqual(11.0, r.model.heard?.positionSec ?? -1, accuracy: 0.001, "2,1,1,1,9: still 1 s")
    }

    func testLeavingForgetsTheReading() async {
        let r = await listening()
        r.model.leave()
        XCTAssertNil(r.model.heard)
        XCTAssertNil(r.model.lyricsNudgeKey)
    }

    // MARK: - the lyrics follow what the phone hears (LyricsPanelTest)

    private func doc(_ track: Int64 = 12) -> String {
        """
        {"track_id":\(track),"status":"synced","checking":false,"source":"sidecar","source_label":"Sidecar",
         "lines":[{"t":0,"text":"one"},{"t":15000,"text":"two"},{"t":30000,"text":"three"}],"text":"one\\ntwo\\nthree"}
        """
    }

    private struct Lyr {
        let rig: Rig
        let model: MusicRoomLyricsModel
        let nudges: MusicLyricsNudgeStore
    }

    /// A listening session whose room plays `track` at `elapsed`, and a
    /// lyrics model over it that holds a doc for it.
    private func lyrics(
        track: Int64 = 12, state: String = "play", elapsed: Double = 15, ahead: Int64? = 2_000
    ) async -> Lyr {
        StubURLProtocol.reset()
        let house = ListenAlongTests.House()
        house.on("/api/music/listen/join", joined())
        house.on("/api/music/now-playing", .json("[\(nowPlaying(track: track, state: state, elapsed: elapsed))]"))
        house.on("/api/music/library/\(track)/lyrics", .json(doc(track)))
        let r = rig(house, ahead: ahead)
        _ = await r.model.joinNow("kitchen")
        await settleUntil({ r.model.heard != nil }, "a reading")
        let nudges = MusicLyricsNudgeStore(place: SavedStateBox())
        let model = MusicRoomLyricsModel(
            listeningTo: r.model,
            store: MusicLyricsStore(container: r.container, clock: { 0 }),
            nudges: nudges,
            clock: { r.clock.current },
            wait: { _ in try await Task.sleep(for: .seconds(3600)) }
        )
        model.start()
        await settleUntil({ model.doc != nil }, "the track's own words")
        model.syncListening()
        return Lyr(rig: r, model: model, nudges: nudges)
    }

    func testTheLyricsFollowWhatThePhoneHears() async {
        // The room is 15.0 s in, the phone 2 s behind: 13.0 s heard, line one.
        let l = await lyrics(elapsed: 15, ahead: 2_000)
        defer { l.model.stop() }
        XCTAssertEqual(12, l.model.trackID)
        XCTAssertEqual(0, l.model.activeIndex)
        XCTAssertEqual(13_000, l.model.positionMs)

        // Four seconds on, by the clock, with no new reading: 17 s, line two.
        l.rig.clock.advance(4_000)
        l.model.republish()
        XCTAssertEqual(17_000, l.model.positionMs)
        XCTAssertEqual(1, l.model.activeIndex)
    }

    func testTheWordsAreTheTracksOwnNotTheRoomsRead() async {
        let l = await lyrics()
        defer { l.model.stop() }
        let asked = StubURLProtocol.recorded.compactMap { $0.url?.path }
        XCTAssertTrue(asked.contains("/api/music/library/12/lyrics"))
        XCTAssertFalse(asked.contains { $0.hasSuffix("/lyrics") && $0.contains("now-playing") },
                       "the room's own read would hand over the song the room is on now")
    }

    func testTheNudgeIsListeningAlongsOwnNotTheRoomsCastNudge() async {
        let l = await lyrics(elapsed: 15, ahead: 2_000)   // 13.0 s heard, line one
        defer { l.model.stop() }
        l.rig.clock.advance(4_000)                         // 17.0 s: line two
        l.model.republish()
        XCTAssertEqual(1, l.model.activeIndex)

        // The room's own cast nudge: listening along ignores it.
        l.nudges.set("kitchen", ms: 1_000)
        l.model.republish()
        XCTAssertEqual(1, l.model.activeIndex)
        XCTAssertEqual("listening:kitchen", l.rig.model.lyricsNudgeKey)

        // Its own: a second of "later" puts the lines a second behind.
        l.nudges.set("listening:kitchen", ms: 3_000)
        l.model.republish()
        XCTAssertEqual(14_000, l.model.positionMs)
        XCTAssertEqual(0, l.model.activeIndex)
        XCTAssertEqual("timing +3 s", l.model.nudgeLabel)
        XCTAssertTrue(l.model.maySetTiming)
    }

    func testTheTimingChipsMoveListeningAlongsOwnNudge() async {
        let l = await lyrics()
        defer { l.model.stop() }
        l.model.nudgeLater()
        XCTAssertEqual(250, l.nudges.offset("listening:kitchen"))
        XCTAssertEqual(0, l.nudges.offset("kitchen"))
        l.model.resetNudge()
        XCTAssertEqual(0, l.nudges.offset("listening:kitchen"))
    }

    func testAPlayerThatCannotTellKeepsTheRoomsKeyUntilItCan() async {
        let l = await lyrics(ahead: nil)
        defer { l.model.stop() }
        XCTAssertEqual("kitchen", l.rig.model.lyricsNudgeKey)
        l.rig.audio.ahead = 1_500
        await l.rig.model.readNowPlaying()
        XCTAssertEqual("listening:kitchen", l.rig.model.lyricsNudgeKey)
    }

    func testTheLinesStandStillWhileTheStreamIsBeingOpenedAgain() async {
        let l = await lyrics(elapsed: 15, ahead: 2_000)
        defer { l.model.stop() }
        l.rig.clock.advance(4_000)
        l.model.republish()
        XCTAssertEqual(17_000, l.model.positionMs)

        // The stream drops: reconnecting. Nothing is coming, so the lines
        // stand where they are however long it takes.
        l.rig.audio.drop()
        XCTAssertTrue(l.rig.model.reconnecting)
        l.model.syncListening()
        l.rig.clock.advance(20_000)
        l.model.republish()
        XCTAssertEqual(17_000, l.model.positionMs, "not rewound to the reading, not run on")

        // Sound comes back: they run on from the reading by the clock.
        l.rig.audio.nowPlaying()
        l.model.syncListening()
        XCTAssertEqual(37_000, l.model.positionMs)
    }

    func testTheLinesStandStillWhileTheRoomIsPaused() async {
        let l = await lyrics(state: "pause", elapsed: 15, ahead: 2_000)
        defer { l.model.stop() }
        // Nothing is on the way when paused, so nothing is taken off.
        XCTAssertEqual(15_000, l.model.positionMs)
        l.rig.clock.advance(30_000)
        l.model.republish()
        XCTAssertEqual(15_000, l.model.positionMs)
    }

    func testTheSongFollowsTheRoomButKeepsTheOldOneWhileItsEndIsStillHeard() async {
        let house = ListenAlongTests.House()
        house.on("/api/music/listen/join", joined())
        // The room is 198 s into song 12; then 1 s into song 13 while the
        // phone, 2 s behind, still hears the end of 12; then 4 s in.
        house.on("/api/music/now-playing",
                 .json("[\(nowPlaying(track: 12, elapsed: 198))]"),
                 .json("[\(nowPlaying(track: 13, elapsed: 1))]"),
                 .json("[\(nowPlaying(track: 13, elapsed: 4))]"))
        let r = rig(house, ahead: 2_000)
        _ = await r.model.joinNow("kitchen")
        await settleUntil({ r.model.heard != nil }, "a reading")
        // (The join's own read has taken the first answer; the stub holds the
        // last one after, so step it by hand.)
        XCTAssertEqual(12, r.model.heard?.trackID)
        await r.model.readNowPlaying()
        XCTAssertEqual(12, r.model.heard?.trackID, "the end of the last song is still being heard")
        await r.model.readNowPlaying()
        XCTAssertEqual(13, r.model.heard?.trackID)
        XCTAssertEqual(2.0, r.model.heard?.positionSec ?? -1, accuracy: 0.001)
    }

    func testAnotherSongStartsItsWordsAtTheTopAndAStreamHasNone() async {
        let l = await lyrics(elapsed: 15)
        defer { l.model.stop() }
        XCTAssertNotNil(l.model.doc)
        // A stream or a file outside the library: no track, nothing drawn.
        let house = ListenAlongTests.House()
        house.on("/api/music/listen/join", joined())
        house.on("/api/music/now-playing", .json("[\(nowPlaying(track: nil))]"))
        StubURLProtocol.reset()
        let r = rig(house)
        _ = await r.model.joinNow("kitchen")
        await settleUntil({ r.model.heard != nil }, "a reading")
        XCTAssertNil(r.model.heard?.trackID)
        let model = MusicRoomLyricsModel(
            listeningTo: r.model,
            store: MusicLyricsStore(container: r.container, clock: { 0 }),
            nudges: MusicLyricsNudgeStore(place: SavedStateBox()),
            clock: { r.clock.current },
            wait: { _ in try await Task.sleep(for: .seconds(3600)) }
        )
        model.start()
        defer { model.stop() }
        XCTAssertTrue(model.isHidden)
        // Whatever the offer says, no track means no button.
        let offer = ListenLyricsOffer()
        await offer.refresh(trackID: r.model.heard?.trackID, store: MusicLyricsStore(container: r.container, clock: { 0 }))
        XCTAssertFalse(offer.shows(trackID: r.model.heard?.trackID))
    }

    func testAHouseThatGivesNoLyricsHidesThePanelAndTheButton() async {
        StubURLProtocol.reset()
        let house = ListenAlongTests.House()
        house.on("/api/music/listen/join", joined())
        house.on("/api/music/now-playing", .json("[\(nowPlaying(track: 12))]"))
        house.on("/api/music/library/12/lyrics", .json(#"{"detail":"household device token required"}"#, status: 401))
        let r = rig(house)
        _ = await r.model.joinNow("kitchen")
        await settleUntil({ r.model.heard != nil }, "a reading")
        let store = MusicLyricsStore(container: r.container, clock: { 0 })
        let result = await store.forTrack(12)
        XCTAssertEqual(.hidden, result)
        XCTAssertFalse(ListenLyricsRules.offered(was: true, result: result))
    }

    /// The first read fails (a 503 that is not "not set up"), the next now-playing
    /// read asks again and succeeds: the button appears, not stuck till the next song.
    func testAFailedFirstLyricsReadIsRetriedOnTheNextNowPlayingRead() async {
        StubURLProtocol.reset()
        let house = ListenAlongTests.House()
        house.on("/api/music/listen/join", joined())
        house.on("/api/music/now-playing", .json("[\(nowPlaying(track: 12))]"))
        house.on("/api/music/library/12/lyrics",
                 .json(#"{"detail":"upstream trouble"}"#, status: 500), .json(doc(12)))
        let r = rig(house)
        _ = await r.model.joinNow("kitchen")
        await settleUntil({ r.model.heard != nil }, "a reading")
        let store = MusicLyricsStore(container: r.container, clock: { 0 })
        let offer = ListenLyricsOffer()

        await offer.refresh(trackID: r.model.heard?.trackID, store: store)
        XCTAssertFalse(offer.shows(trackID: 12), "a failed read hides nothing it showed, and shows nothing")

        let reads = r.model.reads
        await r.model.readNowPlaying()
        XCTAssertGreaterThan(r.model.reads, reads, "the bar asks again on each read")
        await offer.refresh(trackID: r.model.heard?.trackID, store: store)
        XCTAssertTrue(offer.shows(trackID: 12), "the second read answered")

        // A definite answer is not asked again.
        let asked = StubURLProtocol.recorded.filter { $0.url?.path == "/api/music/library/12/lyrics" }.count
        await offer.refresh(trackID: 12, store: store)
        XCTAssertEqual(asked, StubURLProtocol.recorded.filter { $0.url?.path == "/api/music/library/12/lyrics" }.count)
    }

    func testARefusalIsDefiniteAndNotRetried() async {
        StubURLProtocol.reset()
        let house = ListenAlongTests.House()
        house.on("/api/music/listen/join", joined())
        house.on("/api/music/now-playing", .json("[\(nowPlaying(track: 12))]"))
        house.on("/api/music/library/12/lyrics", .json(#"{"detail":"household device token required"}"#, status: 401))
        let r = rig(house)
        _ = await r.model.joinNow("kitchen")
        let store = MusicLyricsStore(container: r.container, clock: { 0 })
        let offer = ListenLyricsOffer()
        await offer.refresh(trackID: 12, store: store)
        await offer.refresh(trackID: 12, store: store)
        XCTAssertFalse(offer.shows(trackID: 12))
        XCTAssertEqual(1, StubURLProtocol.recorded.filter { $0.url?.path == "/api/music/library/12/lyrics" }.count)
        // A stream or a file outside the library: nothing to ask.
        await offer.refresh(trackID: nil, store: store)
        XCTAssertFalse(offer.shows(trackID: nil))
    }

    func testASongWithNoLyricsStillOffersTheButtonAndSaysSo() async {
        StubURLProtocol.reset()
        let house = ListenAlongTests.House()
        house.on("/api/music/listen/join", joined())
        house.on("/api/music/now-playing", .json("[\(nowPlaying(track: 24))]"))
        house.on("/api/music/library/24/lyrics", .json(#"{"track_id":24,"status":"none","checking":false}"#))
        let r = rig(house)
        _ = await r.model.joinNow("kitchen")
        await settleUntil({ r.model.heard != nil }, "a reading")
        let store = MusicLyricsStore(container: r.container, clock: { 0 })
        let result = await store.forTrack(24)
        XCTAssertTrue(ListenLyricsRules.offered(was: false, result: result))
        guard case .loaded(let doc) = result else { return XCTFail("a doc") }
        XCTAssertEqual(.noLyrics, doc.state(), "the view says \"no lyrics for this song\"")
        XCTAssertEqual("no lyrics for this song", MusicMoreStrings.noLyricsForThisSong)
    }

    // MARK: - the poll (1.6.2 review)

    /// Spin the main actor until `done`, by yielding (no timer).
    private func pump(_ what: String, file: StaticString = #filePath, line: UInt = #line, _ done: @MainActor () -> Bool) async {
        await settleUntil(done, what, file: file, line: line)
    }

    func testTheFirstReadIsUnmeasuredAndThePollMeasuresItWithinOneInterval() async {
        // The join's read lands before the stream has buffered: no delay known.
        let r = await listening(elapsed: 12, ahead: nil)
        XCTAssertEqual(false, r.model.heard?.measured)
        XCTAssertEqual(12.0, r.model.heard?.positionSec ?? -1, accuracy: 0.001, "the room's raw clock")
        await pump("the poll waits") { r.gate.waiters == 1 }
        let reads = r.model.reads

        // The stream fills; one interval passes.
        r.audio.ahead = 2_000
        r.gate.tick()
        await pump("the poll read") { r.model.reads > reads }

        XCTAssertEqual(true, r.model.heard?.measured)
        XCTAssertEqual(10.0, r.model.heard?.positionSec ?? -1, accuracy: 0.001)
        XCTAssertEqual("listening:kitchen", r.model.lyricsNudgeKey)
        XCTAssertEqual(3, ListenAlongRules.nowPlayingSec, "Android's NOW_PLAYING_MS")
    }

    func testThePollStopsWhenListeningEnds() async {
        let r = await listening()
        await pump("the poll waits") { r.gate.waiters == 1 }
        r.model.leave()
        await pump("the poll is cancelled") { r.gate.waiters == 0 }
        let reads = r.model.reads
        r.gate.tick()
        for _ in 0..<50 { await Task.yield() }
        XCTAssertEqual(reads, r.model.reads, "no read after leaving")
    }

    func testAfterAHandOffTheNextPollReadsTheNewHostAndTheLoopIsTheSameOne() async {
        let house = ListenAlongTests.House()
        house.on("/api/music/listen/join", joined())
        house.on("/api/music/listen/heartbeat", .json("""
        {"listening":true,"room_id":"kitchen","host_room":"den","stream_url":"\(streamDen)","state":"play",
         "listeners":[],"heartbeat_sec":15}
        """))
        house.on("/api/music/now-playing", .json("[\(nowPlaying()),\(nowPlaying("den", track: 9))]"))
        let r = rig(house)
        _ = await r.model.joinNow("kitchen")
        await pump("a reading") { r.model.heard != nil }
        await pump("the poll waits") { r.gate.waiters == 1 }
        await r.model.beat()
        XCTAssertEqual(1, r.gate.waiters, "the same loop is still waiting")
        let asked = r.gate.asked
        r.gate.tick()
        await pump("the next poll read the new host") { r.model.heard?.trackID == 9 }
        XCTAssertEqual("den", r.model.hostRoom)
        await pump("the same loop waits again") { r.gate.asked == asked + 1 && r.gate.waiters == 1 }
    }

    func testSwitchingRoomsWhileListeningKeepsThePollGoing() async {
        let house = ListenAlongTests.House()
        house.on("/api/music/listen/join", joined())
        house.on("/api/music/now-playing", .json("[\(nowPlaying()),\(nowPlaying("den", track: 9))]"))
        let r = rig(house)
        _ = await r.model.joinNow("kitchen")
        await pump("a reading") { r.model.heard?.trackID == 7 }
        await pump("the poll waits") { r.gate.waiters == 1 }

        // A tick while the phone is moving to another room reads nothing and
        // does not end the loop.
        house.answers.withLock { $0["/api/music/listen/join"] = [.json("""
        {"room_id":"den","host_room":"den","stream_url":"\(stream)","state":"play","listeners":[],"heartbeat_sec":15}
        """)] }
        house.hook = { path in
            if path == "/api/music/listen/join" { Thread.sleep(forTimeInterval: 0.2) }
        }
        let moving = Task { @MainActor in await r.model.joinNow("den") }
        await pump("joining") { r.model.phase == .joining }
        let asked = r.gate.asked
        r.gate.tick()
        await pump("the loop waits again") { r.gate.asked == asked + 1 && r.gate.waiters == 1 }
        _ = await moving.value

        // Listening to the new room: the next tick reads its now-playing.
        await pump("listening again") { r.model.phase == .listening }
        let reads = r.model.reads
        r.gate.tick()
        await pump("the poll read the new room") { r.model.reads > reads }
        XCTAssertEqual("den", r.model.hostRoom)
        await pump("still the one loop, waiting") { r.gate.waiters == 1 }
    }

    func testTwoTicksAreTwoReadsOnTheSameLoop() async {
        let r = await listening()
        await pump("the poll waits") { r.gate.waiters == 1 }
        for n in 1...2 {
            let reads = r.model.reads
            let asked = r.gate.asked
            r.gate.tick()
            await pump("read \(n)") { r.model.reads > reads }
            await pump("waits again \(n)") { r.gate.asked == asked + 1 && r.gate.waiters == 1 }
        }
    }

    /// A read that began before the stream was replaced, on the same host, is
    /// dropped: it is about the stream left.
    func testAReadStartedBeforeASameHostStreamReplacementIsDropped() async {
        let house = ListenAlongTests.House()
        house.on("/api/music/listen/join", joined())
        house.on("/api/music/listen/heartbeat", .json("""
        {"listening":true,"room_id":"kitchen","host_room":"kitchen","stream_url":"\(streamDen)","state":"play",
         "listeners":[],"heartbeat_sec":15}
        """))
        house.on("/api/music/now-playing",
                 .json("[\(nowPlaying(track: 7, elapsed: 12))]"),    // the join's read
                 .json("[\(nowPlaying(track: 7, elapsed: 100))]"),   // held in flight, stale
                 .json("[\(nowPlaying(track: 9, elapsed: 3))]"))     // after the replacement
        let r = rig(house, timeout: 30)
        _ = await r.model.joinNow("kitchen")
        await pump("a reading") { r.model.heard != nil }

        // The stub answers one request at a time unless told otherwise, and
        // this test holds one open while another is made.
        StubURLProtocol.answerConcurrently()
        let started = Shared<Bool>(false)
        let ranOut = Shared<Bool>(false)
        let release = DispatchSemaphore(value: 0)
        house.hook = { path in
            guard path == "/api/music/now-playing", !started.current else { return }
            started.set(true)
            if release.wait(timeout: .now() + 10) == .timedOut { ranOut.set(true) }
        }
        let held = Task { @MainActor in await r.model.readNowPlaying() }
        await pump("the read is held in flight") { started.current }

        await r.model.beat()   // the same room's stream is replaced; its own read lands
        XCTAssertEqual(9, r.model.heard?.trackID)
        release.signal()
        await held.value

        XCTAssertEqual(9, r.model.heard?.trackID, "the stale read, begun before the replacement, is not kept")
        XCTAssertFalse(ranOut.current, "the held read was released, not timed out")
    }

    // MARK: - the offer follows the song, and the retry as the view drives it

    func testTheOfferNeverShowsOnThePreviousSongsAnswer() async {
        StubURLProtocol.reset()
        let house = ListenAlongTests.House()
        house.on("/api/music/listen/join", joined())
        house.on("/api/music/now-playing", .json("[\(nowPlaying(track: 12))]"))
        house.on("/api/music/library/12/lyrics", .json(doc(12)))
        let r = rig(house)
        _ = await r.model.joinNow("kitchen")
        let store = MusicLyricsStore(container: r.container, clock: { 0 })
        let offer = ListenLyricsOffer()
        await offer.refresh(trackID: 12, store: store)
        XCTAssertTrue(offer.shows(trackID: 12))
        XCTAssertFalse(offer.shows(trackID: 13), "song 13 has no answer yet")
        XCTAssertFalse(offer.shows(trackID: nil))
    }

    /// The view's own loop: ask again whenever `reads` has moved. The first
    /// lyrics read fails; the poll's next read lets the second succeed.
    func testARetryDrivenByTheModelsReadsShowsTheButton() async {
        StubURLProtocol.reset()
        let house = ListenAlongTests.House()
        house.on("/api/music/listen/join", joined())
        house.on("/api/music/now-playing", .json("[\(nowPlaying(track: 12))]"))
        house.on("/api/music/library/12/lyrics",
                 .json(#"{"detail":"upstream trouble"}"#, status: 500), .json(doc(12)))
        let r = rig(house)
        _ = await r.model.joinNow("kitchen")
        await pump("a reading") { r.model.heard != nil }
        let store = MusicLyricsStore(container: r.container, clock: { 0 })
        let offer = ListenLyricsOffer()

        var lastReads = -1
        func drive() async {
            guard r.model.reads != lastReads else { return }
            lastReads = r.model.reads
            await offer.refresh(trackID: r.model.heard?.trackID, store: store)
        }
        await drive()
        XCTAssertFalse(offer.shows(trackID: 12), "the first read failed")

        await pump("the poll waits") { r.gate.waiters == 1 }
        let reads = r.model.reads
        r.gate.tick()
        await pump("the poll read") { r.model.reads > reads }
        await drive()
        XCTAssertTrue(offer.shows(trackID: 12), "retried on the next read, and it answered")
    }

    /// A lyrics endpoint that keeps failing is asked for at the back-off
    /// times (at once, then 6, 12, 30 s), not on every 3 s now-playing read.
    func testAFailingLyricsEndpointIsAskedAtTheBackOffTimesNotOnEveryRead() async {
        StubURLProtocol.reset()
        let house = ListenAlongTests.House()
        house.on("/api/music/listen/join", joined())
        house.on("/api/music/now-playing", .json("[\(nowPlaying(track: 12))]"))
        house.on("/api/music/library/12/lyrics", .json(#"{"detail":"upstream trouble"}"#, status: 500))
        house.on("/api/music/library/13/lyrics", .json(doc(13)))
        let r = rig(house)
        _ = await r.model.joinNow("kitchen")
        let store = MusicLyricsStore(container: r.container, clock: { 0 })
        let now = Shared<Int64>(0)
        let offer = ListenLyricsOffer(clock: { now.current })
        func asked(_ track: Int64) -> Int {
            StubURLProtocol.recorded.filter { $0.url?.path == "/api/music/library/\(track)/lyrics" }.count
        }
        XCTAssertEqual(0, ListenLyricsRules.retryDelayMs(failures: 1), "the first retry stays quick")

        // A read every 3 s for a minute.
        var times: [Int64] = []
        for step in 0...20 {
            now.set(Int64(step) * 3_000)
            let before = asked(12)
            await offer.refresh(trackID: 12, store: store)
            if asked(12) > before { times.append(now.current / 1_000) }
        }
        XCTAssertEqual([0, 3, 9, 21, 51], times, "at once, then 6, 12, 30 s after each failure")
        XCTAssertFalse(offer.shows(trackID: 12))

        // Another song starts again at once, and a success ends the asking.
        await offer.refresh(trackID: 13, store: store)
        XCTAssertEqual(1, asked(13))
        XCTAssertTrue(offer.shows(trackID: 13))
        now.set(500_000)
        await offer.refresh(trackID: 13, store: store)
        XCTAssertEqual(1, asked(13), "a definite answer is not asked again")
    }
}
