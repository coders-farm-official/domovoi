import XCTest
@testable import DomovoiKit

/// What the phone's player says while it moves to the next song.
///
/// The owner's recording (2026-12-24, Android; fixed there in #244): Next
/// flickered the button to Play at 0:00 while the next song loaded, and once
/// showed the last song's time under the new title. The same rule holds
/// here: skipping a song moves nothing the person did not touch.
@MainActor
final class PlayerSkipSteadyTests: XCTestCase {

    override func setUp() {
        super.setUp()
        StubURLProtocol.reset()
        PlayerMicArbiter.shared.reset()
        PlayerHouse().install()
    }

    override func tearDown() {
        StubURLProtocol.reset()
        PlayerMicArbiter.shared.reset()
        super.tearDown()
    }

    private let songs = [PlayerSeed.transmission, PlayerSeed.atmosphere, PlayerSeed.decades]

    /// Two episodes with no chapters, so Next moves to the next episode.
    private let episodeA = PlayerItem.fromEpisode(id: 21, title: "Tides", show: "Nightwaves", durationSec: 1800)
    private let episodeB = PlayerItem.fromEpisode(id: 22, title: "Salt", show: "Nightwaves", durationSec: 2400)

    /// A harness playing song one for a while, whose next song takes time to load.
    private func playingHarness(_ items: [PlayerItem]? = nil) -> PlayerHarness {
        let h = PlayerHarness()
        h.model.play(items ?? songs)
        h.engine.currentTimeSec = 14
        h.engine.durationSec = 210
        h.model.tickForTests()
        h.engine.slowLoads = true
        h.engine.realisticSources = true
        return h
    }

    // MARK: - the button

    func testTheButtonStaysPauseWhileTheNextSongLoads() {
        let h = playingHarness()
        XCTAssertTrue(h.model.showsPause)
        h.model.next()
        h.model.tickForTests()
        XCTAssertFalse(h.model.isPlaying, "no sound yet, and isPlaying stays what it says")
        XCTAssertTrue(h.model.showsPause, "the button flashed Play between two songs")
        h.engine.finishLoading()
        h.model.tickForTests()
        XCTAssertTrue(h.model.isPlaying)
        XCTAssertTrue(h.model.showsPause)
    }

    func testThePauseStaysThroughSeveralNextsInARow() {
        let h = playingHarness()
        h.model.next()
        h.model.tickForTests()
        h.model.previous()
        h.model.tickForTests()
        h.model.next()
        h.model.tickForTests()
        XCTAssertTrue(h.model.showsPause)
        let last = h.engine.calls.lastIndex { if case .setItems = $0 { return true } else { return false } }
        XCTAssertNotNil(last)
        XCTAssertTrue(
            h.engine.calls[(last ?? 0)...].contains(.play),
            "the load after a skip in a skip is still asked to play"
        )
        XCTAssertTrue(h.engine.wantsToPlay)
    }

    func testAPausedPlayerStaysPausedThroughNext() {
        let h = playingHarness()
        h.model.pause()
        h.model.next()
        h.model.tickForTests()
        XCTAssertFalse(h.model.showsPause, "Next must not start what the person paused")
        XCTAssertFalse(h.model.isPlaying)
    }

    func testTappingPauseWhileTheSongLoadsPauses() {
        let h = playingHarness()
        h.model.next()
        h.model.tickForTests()
        let pauses = h.engine.pauseCount
        h.model.toggle()
        XCTAssertEqual(h.engine.pauseCount, pauses + 1, "the button said Pause, so the tap pauses")
        h.model.tickForTests()
        XCTAssertFalse(h.model.showsPause)
        h.model.toggle()
        XCTAssertTrue(h.model.showsPause, "and the next tap plays again")
    }

    func testAFailedLoadShowsPlay() {
        let h = playingHarness()
        h.model.next()
        h.engine.status = .failed("no such file")
        h.engine.wantsToPlay = false
        h.model.tickForTests()
        XCTAssertFalse(h.model.showsPause)
    }

    func testTheMusicTabsEngineReadsTheSameThing() {
        let h = playingHarness()
        let engine = PlayerModelMusicEngine(h.model)
        h.model.next()
        h.model.tickForTests()
        XCTAssertFalse(engine.isPlaying)
        XCTAssertTrue(engine.showsPause, "the player tab and the mini player draw this one")
    }

    // MARK: - the time

    func testTheNewTitleNeverCarriesTheOldTime() {
        let h = playingHarness()
        XCTAssertEqual(h.model.positionSec, 14)
        XCTAssertEqual(h.model.durationSec, 210)
        h.model.next()
        // No tick has run: what is read right after the move is what a
        // screen draws before the next one.
        XCTAssertEqual(h.model.current?.title, "Atmosphere")
        XCTAssertEqual(h.model.positionSec, 0)
        XCTAssertEqual(h.model.durationSec, 390, "the new song's own length, not 210")
    }

    func testANaturalAdvanceNeverCarriesTheOldTime() {
        let h = playingHarness()
        h.engine.finishCurrentItem()
        XCTAssertEqual(h.model.current?.title, "Atmosphere")
        XCTAssertEqual(h.model.positionSec, 0)
        XCTAssertEqual(h.model.durationSec, 390)
    }

    func testATickBetweenTheEnginesAdvanceAndTheFinishNoticeKeepsTheSongsOwnTime() {
        let h = playingHarness()
        h.engine.slowLoads = false
        XCTAssertEqual(h.model.positionSec, 14)
        h.engine.advanceOnItsOwn()
        h.model.tickForTests()
        XCTAssertEqual(h.model.current?.title, "Transmission", "the model has not heard yet")
        XCTAssertEqual(h.model.positionSec, 14, "the next song's 0:00 under the old title")
        XCTAssertEqual(h.model.durationSec, 210)
        h.engine.notifyFinished()
        XCTAssertEqual(h.model.current?.title, "Atmosphere")
        XCTAssertEqual(h.model.positionSec, 0)
        XCTAssertEqual(h.model.durationSec, 390)
        h.model.tickForTests()
        XCTAssertEqual(h.model.durationSec, 390, "and ticks go on as before")
    }

    func testPreviousNeverCarriesTheOldTimeEither() {
        let h = playingHarness()
        h.model.next()
        h.engine.currentTimeSec = 1
        h.model.tickForTests()
        h.model.previous()
        XCTAssertEqual(h.model.current?.title, "Transmission")
        XCTAssertEqual(h.model.positionSec, 0)
        XCTAssertEqual(h.model.durationSec, 210)
    }

    // MARK: - the saved place

    /// Episodes' places go to this store, so what is saved is read without a
    /// network race (the model hands it over on the main actor, in order).
    private func savingHarness() -> (PlayerHarness, FakePlayerPositionStore) {
        let h = playingHarness([episodeA, episodeB])
        let store = FakePlayerPositionStore()
        store.owned = [.podcast, .audiobook]
        h.model.positions = store
        return (h, store)
    }

    func testSkippingToALoadingEpisodeNeverSavesItAtZero() async {
        let (h, store) = savingHarness()
        h.model.next()
        h.model.tickForTests()
        // Every way a place gets saved while the episode is still loading:
        h.model.pause()
        h.model.noteEnteredBackground()
        h.model.toggle()
        h.model.noteEnteredBackground()
        // Then it loads, plays a while, and a save that does belong lands,
        // which is also the marker that the earlier ones had their chance.
        h.engine.finishLoading()
        h.engine.currentTimeSec = 90
        h.model.tickForTests()
        h.model.pause()
        await h.settle(until: { !store.recorded.isEmpty }, "the save after it played")
        XCTAssertEqual(store.recorded.map(\.uid), ["pod-22"])
        XCTAssertEqual(store.recorded.map(\.positionSec), [90],
                       "episode B's saved place was overwritten with 0 while it loaded")
    }

    func testClosingWhileTheNextEpisodeLoadsSavesNothingForIt() async {
        let (h, store) = savingHarness()
        h.model.next()
        h.model.tickForTests()
        h.model.clear()
        // A marker from another harness would race; the same store gets one
        // more, deliberately after the clear: episode A playing, then paused.
        let again = playingHarness([episodeA])
        again.model.positions = store
        again.engine.currentTimeSec = 300
        again.model.tickForTests()
        again.model.pause()
        await h.settle(until: { !store.recorded.isEmpty }, "the marker save")
        XCTAssertEqual(store.recorded.map(\.uid), ["pod-21"])
    }

    func testAPausedEpisodeIsStillSavedWhereItWas() async {
        let (h, store) = savingHarness()
        h.model.next()
        h.engine.finishLoading()
        h.engine.currentTimeSec = 90
        h.model.tickForTests()
        h.model.pause()
        await h.settle(until: { !store.recorded.isEmpty }, "the pause save")
        XCTAssertEqual(store.recorded.last?.uid, "pod-22")
        XCTAssertEqual(store.recorded.last?.positionSec, 90)
    }

    func testAnEpisodeLeftAtItsStartByTheListenerIsStillSaved() async {
        // Played, then dragged back to the start by the person: that is a place.
        let (h, store) = savingHarness()
        h.model.next()
        h.engine.finishLoading()
        h.engine.currentTimeSec = 40
        h.model.tickForTests()
        h.model.seek(to: 0)
        h.model.pause()
        await h.settle(until: { !store.recorded.isEmpty }, "the pause save")
        XCTAssertEqual(store.recorded.last?.positionSec, 0)
    }
}
