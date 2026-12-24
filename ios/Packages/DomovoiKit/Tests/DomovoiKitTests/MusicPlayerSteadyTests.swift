import XCTest
@testable import DomovoiKit

/// The full player's panel, its queue and its cover while songs change under
/// it (Android's #244): nothing the person did not touch moves.
@MainActor
final class MusicPlayerSteadyTests: XCTestCase {

    // MARK: - the tab

    /// One song's facts as the view reads them.
    private struct Song {
        let lyricsTab: Bool
        let found: Bool
        let loading: Bool
        static let withWords = Song(lyricsTab: true, found: true, loading: false)
        static let loadingWords = Song(lyricsTab: true, found: false, loading: true)
        static let noWords = Song(lyricsTab: true, found: false, loading: false)
        static let podcast = Song(lyricsTab: false, found: false, loading: false)
    }

    /// What the view does on each draw: choose, then settle on what it drew.
    private func draw(_ state: inout MusicPlayerPanelState, _ song: Song, picked: MusicPlayerPanelTab? = nil) -> MusicPlayerPanelTab {
        let tab = state.tab(
            picked: picked, lyricsTab: song.lyricsTab, lyricsFound: song.found, lyricsLoading: song.loading
        )
        state.settle(on: tab, lyricsLoading: song.loading)
        return tab
    }

    func testSkippingNeverMovesTheTabTheViewOpenedOn() {
        var state = MusicPlayerPanelState()
        var seen = [draw(&state, .loadingWords)]  // opens on Lyrics: they may load
        seen.append(draw(&state, .withWords))
        // Next: the new song's words are still being looked for, then none.
        seen.append(draw(&state, .loadingWords))
        seen.append(draw(&state, .noWords))
        seen.append(draw(&state, .withWords))
        XCTAssertEqual(seen, Array(repeating: .lyrics, count: 5), "Lyrics stays on a song with none, and says so")
    }

    func testAQueueOpenedOnStaysTheQueueThroughSongsWithWords() {
        var state = MusicPlayerPanelState()
        var seen = [draw(&state, .noWords)]
        seen.append(draw(&state, .loadingWords))
        seen.append(draw(&state, .withWords))
        XCTAssertEqual(seen, [.queue, .queue, .queue], "Queue flipped to Lyrics and back on Next")
    }

    func testATapIsTheOnlyThingThatMovesIt() {
        var state = MusicPlayerPanelState()
        _ = draw(&state, .withWords)
        state.pick(.hide)
        XCTAssertEqual(draw(&state, .noWords), .hide)
        XCTAssertEqual(draw(&state, .withWords), .hide)
        state.pick(.queue)
        XCTAssertEqual(draw(&state, .withWords), .queue)
    }

    func testAGuessWhileTheFirstWordsLoadIsNotHeld() {
        var state = MusicPlayerPanelState()
        XCTAssertEqual(draw(&state, .loadingWords), .lyrics)
        XCTAssertNil(state.shown)
        // The answer: none. The default now is the Queue, and it settles.
        XCTAssertEqual(draw(&state, .noWords), .queue)
        XCTAssertEqual(state.shown, .queue)
    }

    func testAPodcastShowsTheQueueAndTheNextSongBringsLyricsBack() {
        var state = MusicPlayerPanelState()
        _ = draw(&state, .withWords)
        XCTAssertEqual(draw(&state, .podcast), .queue, "no Lyrics tab to be on")
        XCTAssertEqual(draw(&state, .withWords), .lyrics, "what was open is open again")
    }

    func testTheSessionsPickStillSetsWhereANewPlayerOpens() {
        var state = MusicPlayerPanelState()
        XCTAssertEqual(draw(&state, .withWords, picked: .queue), .queue)
        XCTAssertEqual(draw(&state, .withWords, picked: .queue), .queue)
    }

    // MARK: - the queue follows the playing row

    private let t0 = Date(timeIntervalSince1970: 1_000)

    func testTheQueueMovesToAPlayingRowOutOfView() {
        let follow = MusicQueueFollow()
        XCTAssertTrue(follow.follows(inView: false, at: t0))
        XCTAssertFalse(follow.follows(inView: true, at: t0), "a row already in view moves nothing")
    }

    func testAScrollByHandStopsTheFollowing() {
        var follow = MusicQueueFollow()
        follow.userScrolled(at: t0)
        XCTAssertFalse(follow.follows(inView: false, at: t0.addingTimeInterval(5)))
    }

    func testItResumesWhenTheQueueIsShownAgain() {
        var follow = MusicQueueFollow()
        follow.userScrolled(at: t0)
        follow.shownAgain()
        XCTAssertTrue(follow.follows(inView: false, at: t0.addingTimeInterval(1)))
    }

    func testItResumesAfterAPauseAndNotBefore() {
        var follow = MusicQueueFollow()
        follow.userScrolled(at: t0)
        let pause = MusicQueueFollow.pauseSec
        XCTAssertFalse(follow.follows(inView: false, at: t0.addingTimeInterval(pause - 1)))
        XCTAssertTrue(follow.follows(inView: false, at: t0.addingTimeInterval(pause)))
    }

    func testEachTouchRestartsThePause() {
        var follow = MusicQueueFollow()
        follow.userScrolled(at: t0)
        follow.userScrolled(at: t0.addingTimeInterval(15))
        XCTAssertFalse(follow.follows(inView: false, at: t0.addingTimeInterval(30)))
    }

    func testASearchBoxInFocusOrADragHoldsTheListStillEvenAfterThePause() {
        var follow = MusicQueueFollow()
        XCTAssertFalse(follow.follows(inView: false, blocked: true, at: t0))
        follow.userScrolled(at: t0)
        let later = t0.addingTimeInterval(MusicQueueFollow.pauseSec + 60)
        XCTAssertFalse(follow.follows(inView: false, blocked: true, at: later))
        XCTAssertTrue(follow.follows(inView: false, blocked: false, at: later), "and it follows once released")
    }

    func testTheResumeIsEligibilityNotATimer() {
        // Nothing in the type acts by itself: it answers when asked, and the
        // view asks only at a song change.
        var follow = MusicQueueFollow()
        follow.userScrolled(at: t0)
        let pause = MusicQueueFollow.pauseSec
        XCTAssertFalse(follow.follows(inView: false, at: t0.addingTimeInterval(pause - 0.1)))
        XCTAssertTrue(follow.follows(inView: false, at: t0.addingTimeInterval(pause + 0.1)))
    }

    func testTheScrollTargetKeepsOneRowAboveAndTheTopNearTheTop() {
        XCTAssertEqual(MusicQueueFollow.scrollRow(playingRow: 0), 0)
        XCTAssertEqual(MusicQueueFollow.scrollRow(playingRow: 2), 0)
        XCTAssertEqual(MusicQueueFollow.scrollRow(playingRow: 3), 2)
        XCTAssertEqual(MusicQueueFollow.scrollRow(playingRow: 40), 39)
    }

    func testThePlayingRowIsFoundAmongTheRowsDrawn() {
        // An Up next pick (3) is not among the rows above its section.
        XCTAssertEqual(MusicQueueFollow.playingRow(rows: [0, 1, 2, 4], index: 4), 3)
        XCTAssertNil(MusicQueueFollow.playingRow(rows: [0, 1, 2, 4], index: 3))
    }

    // MARK: - the cover

    private let artA = MusicCover.image(Data([1]))
    private let artB = MusicCover.image(Data([2]))

    func testTheLastCoverStaysWhileTheNextOneLoads() {
        XCTAssertEqual(MusicCoverHold.shown(now: .loading, held: artA), artA)
        XCTAssertEqual(MusicCoverHold.shown(now: nil, held: artA), artA)
        XCTAssertEqual(MusicCoverHold.shown(now: .failed, held: artA), artA)
    }

    func testTheNextCoverReplacesItOnceThere() {
        XCTAssertEqual(MusicCoverHold.shown(now: artB, held: artA), artB)
    }

    func testASongWithNoCoverShowsThePlaceholderNotTheLastPicture() {
        XCTAssertEqual(MusicCoverHold.shown(now: .absent, held: artA), .absent)
        XCTAssertNil(MusicCoverHold.held(after: .absent, was: artA), "and a later load does not bring it back")
    }

    func testWithNothingHeldItIsWhatTheStoreSays() {
        XCTAssertEqual(MusicCoverHold.shown(now: .loading, held: nil), .loading)
        XCTAssertNil(MusicCoverHold.shown(now: nil, held: nil))
    }

    func testWhatIsHeldIsTheLastPictureDrawn() {
        XCTAssertEqual(MusicCoverHold.held(after: artB, was: artA), artB)
        XCTAssertEqual(MusicCoverHold.held(after: .loading, was: artA), artA)
        XCTAssertEqual(MusicCoverHold.held(after: nil, was: artA), artA)
    }
}
