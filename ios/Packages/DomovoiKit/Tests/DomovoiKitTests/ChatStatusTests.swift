import XCTest
@testable import DomovoiKit

/// Away chat's real states to the designed ones (`ChatStatus.swift`): a port,
/// case for case, of Android's `ChatStatusTest` so the two apps agree, with
/// vectors for the two iPhone defects the design note named.
final class ChatStatusTests: XCTestCase {

    private func stage(
        _ link: StageLink = .idle, note: String? = nil, waiting: Int = 0, goodbye: Bool = false,
        answered: Bool = false, line: String? = nil, failedUnderMessage: Bool = false
    ) -> ChatStatus {
        ChatStatusMap.status(ChatStatusInput(link: link, note: note, waiting: waiting, goodbye: goodbye,
                                             answered: answered, line: line, failedUnderMessage: failedUnderMessage))
    }

    private func failed(_ l: String) -> StageLink { .failed(l) }

    func testEveryLinkAndNoteHasItsState() {
        let table: [(ChatStatus, Stage?)] = [
            (stage(), nil),
            (stage(.connecting(starting: false)), .connecting),
            (stage(.connecting(starting: true)), .gettingReady),
            (stage(.connected), nil),
            (stage(failed(AwayStrings.unreachable)), .cantReach),
            (stage(failed(AwayStrings.houseNotAnswering)), .notAnswering),
            (stage(failed(AwayStrings.gettingReady)), .notReady),
            (stage(failed(AwayStrings.awayOff)), .off),
            (stage(failed(AwayStrings.internetOff)), .internetOff),
            (stage(failed(AwayStrings.notSetUpAnyMore)), .setupAgain),
            (stage(note: AwayStrings.awayOff), .off),
            (stage(note: AwayStrings.internetOff), .internetOff),
            (stage(note: AwayStrings.notSetUpAnyMore), .setupAgain),
            (stage(note: AwayStrings.setUpAgainAtHome), .setupAgain),
            (stage(note: AwayStrings.mayNotBeSetUp), .setupAgain),
            (stage(note: AwayStrings.unreachable), .cantReach),
            (stage(note: AwayStrings.houseNotAnswering), .notAnswering),
            (stage(note: AwayStrings.gettingReady), .notReady),
            (stage(waiting: 1), .waiting),
            (stage(waiting: 2, goodbye: true), .restarting),
            (stage(failed(AwayStrings.unreachable), waiting: 1), .waiting),
            (stage(.connecting(starting: false), waiting: 1), .waiting),
            (stage(line: AwayStrings.unreachable), .cantReach),
        ]
        for (i, row) in table.enumerated() { XCTAssertEqual(row.0.view?.stage, row.1, "row \(i)") }
    }

    func testATurnedOffNoteBeatsWaitingAndTheLink() {
        XCTAssertEqual(stage(.connecting(starting: false), note: AwayStrings.awayOff, waiting: 1).view?.stage, .off)
        XCTAssertEqual(stage(failed(AwayStrings.unreachable), note: AwayStrings.awayOff).view?.stage, .off)
        // A session reset with the screen off keeps only the saved note.
        XCTAssertEqual(stage(.idle, note: AwayStrings.awayOff, failedUnderMessage: true).view?.stage, .off)
    }

    func testAReplyStreamingAfterARetryIsNotWaiting() {
        let s = stage(.connected, waiting: 2)
        XCTAssertNil(s.view)
        XCTAssertTrue(s.connected)
    }

    func testAFailedTryLooksStillAndAsksNobodyToWait() {
        let view = stage(failed(AwayStrings.gettingReady)).view!
        XCTAssertEqual(view.stage.badge, .pause)
        XCTAssertEqual(StageMotion.periodMs(view.stage.scene), 0)
        XCTAssertEqual(view.stage.slow, "")
        XCTAssertEqual(view.actions, [.tryNow, .whySlow])
        XCTAssertEqual(stage(.connecting(starting: true)).view?.stage, .gettingReady)
        // With the house's countdown in the line it is the same state.
        XCTAssertEqual(stage(failed(AwayStrings.gettingReady(secondsLeft: 12))).view?.stage, .notReady)
        XCTAssertEqual(stage(failed(AwayStrings.gettingReadyAlmost)).view?.stage, .notReady)
    }

    func testAMessageIsOnThisPhoneOnlyUntilTheHouseStoresIt() {
        XCTAssertEqual(ChatStatusMap.waitingCount(1, unstored: true), 1)
        XCTAssertEqual(ChatStatusMap.waitingCount(1, unstored: false), 0)
    }

    func testTheSoftNoteKeepsItsOwnSentence() {
        let view = stage(note: AwayStrings.mayNotBeSetUp).view!
        XCTAssertEqual(view.nextLines, [StageStrings.setupMaybeNext])
    }

    func testConnectingIsNotSaidOverAReplyOnScreen() {
        XCTAssertNil(stage(.connecting(starting: false), answered: true).view)
        XCTAssertNil(stage(.connecting(starting: true), answered: true).view)
        XCTAssertEqual(stage(failed(AwayStrings.unreachable), answered: true).view?.stage, .cantReach, "a failure is still said")
    }

    func testOnlyAConnectedLinkWithNothingInTheWayIsConnected() {
        XCTAssertTrue(stage(.connected).connected)
        XCTAssertFalse(stage(.connected, note: AwayStrings.awayOff).connected)
        XCTAssertFalse(stage(.connected, line: "a history that couldn't be read").connected)
        XCTAssertFalse(stage().connected)
        XCTAssertFalse(stage(failed(AwayStrings.unreachable)).connected)
    }

    func testASentenceWithNoStateIsShownAsItIs() {
        XCTAssertEqual(stage(.connected, line: "a history that couldn't be read").line, "a history that couldn't be read")
        XCTAssertEqual(stage(line: AwayStrings.busy).line, AwayStrings.busy)
        XCTAssertNil(stage(line: AwayStrings.busy).view)
        // Connected since: an old "can't reach" of the history read is not a state.
        XCTAssertNil(stage(.connected, line: AwayStrings.unreachable).view)
        XCTAssertNil(stage(line: AwayStrings.unreachable, failedUnderMessage: true).view)
    }

    func testReadyPlaysOnceAndOnlyAfterARealWait() {
        let connecting = stage(.connecting(starting: false))
        let connected = stage(.connected)
        var t = ReadyTracker()
        XCTAssertFalse(t.update(connected, now: 0), "connected from the start")
        XCTAssertFalse(t.update(connecting, now: 1_000))
        XCTAssertFalse(t.update(connected, now: 3_999), "a quick one")
        XCTAssertFalse(t.update(connecting, now: 10_000))
        XCTAssertFalse(t.update(stage(failed(AwayStrings.unreachable)), now: 11_000))
        XCTAssertTrue(t.update(connected, now: 13_000), "three seconds from the first")
        XCTAssertFalse(t.update(connected, now: 20_000), "once")
        // Idle in between is not connected, and starts the count again.
        XCTAssertFalse(t.update(connecting, now: 30_000))
        XCTAssertFalse(t.update(stage(), now: 40_000))
        XCTAssertFalse(t.update(connected, now: 41_000))
    }

    // MARK: the link as the controller says it

    func testTheControllersPhasesMapToTheStageLink() {
        XCTAssertEqual(StageLink(.off), .idle)
        XCTAssertEqual(StageLink(.connecting), .connecting(starting: false))
        XCTAssertEqual(StageLink(.gettingReady), .connecting(starting: true))
        XCTAssertEqual(StageLink(.ready), .connected)
        XCTAssertEqual(StageLink(.failed("x")), .failed("x"))
    }

    // MARK: iPhone defect 1: "Connecting…" over a reply that has arrived

    /// Whatever the phase says, a connecting link with the newest reply on
    /// screen shows no stage; and `linkAnswered()` moves the header to ready,
    /// so the stage is gone either way.
    func testConnectingNeverStaysAboveAReplyThatHasArrived() {
        for starting in [false, true] {
            XCTAssertNil(stage(.connecting(starting: starting), answered: true).view)
        }
        // A waiting message still beats it: the house hasn't taken that one.
        XCTAssertEqual(stage(.connecting(starting: false), waiting: 1, answered: true).view?.stage, .waiting)
    }

    // MARK: the clock

    func testAPlainConnectingAppearsAfterASecondAndSlowsAfterTwenty() {
        var clock = ChatStageClock()
        let s = stage(.connecting(starting: false))
        clock.update(s, now: 0)
        XCTAssertNil(clock.view(s, now: 999))
        XCTAssertEqual(clock.view(s, now: 1_000)?.stage, .connecting)
        XCTAssertEqual(clock.view(s, now: 19_999)?.slow, false)
        XCTAssertEqual(clock.view(s, now: 20_000)?.slow, true)
        XCTAssertEqual(clock.deadlines(s, now: 0), [1_000, 20_000])
        // Another state starts its own count.
        let w = stage(waiting: 1)
        clock.update(w, now: 30_000)
        XCTAssertEqual(clock.view(w, now: 30_000)?.stage, .waiting)
        XCTAssertEqual(clock.view(w, now: 119_999)?.slow, false)
        XCTAssertEqual(clock.view(w, now: 120_000)?.slow, true)
    }

    func testTheHousesCountdownSpentBringsTheSlowLineSooner() {
        var clock = ChatStageClock()
        let s = stage(.connecting(starting: true))
        clock.update(s, now: 1_000)
        XCTAssertEqual(clock.view(s, readyAt: 31_000, now: 30_999)?.slow, false)
        XCTAssertEqual(clock.view(s, readyAt: 31_000, now: 31_000)?.slow, true)
    }

    func testConnectedShowsForTwoSecondsAfterARealWaitThenGoes() {
        var clock = ChatStageClock()
        let c = stage(.connecting(starting: false))
        let ok = stage(.connected)
        clock.update(c, now: 0)
        clock.update(ok, now: 5_000)
        XCTAssertEqual(clock.view(ok, now: 5_000)?.stage, .ready)
        XCTAssertEqual(clock.deadlines(ok, now: 5_000), [7_000])
        XCTAssertEqual(clock.view(ok, now: 6_999)?.stage, .ready)
        XCTAssertNil(clock.view(ok, now: 7_000))
        // A quick connect says nothing.
        var quick = ChatStageClock()
        quick.update(c, now: 0)
        quick.update(ok, now: 1_500)
        XCTAssertNil(quick.view(ok, now: 1_500))
    }
}
