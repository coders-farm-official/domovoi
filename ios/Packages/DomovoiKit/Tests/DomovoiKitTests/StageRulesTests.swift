import XCTest
@testable import DomovoiKit

/// The slow line, the announcements, the buttons, the header and the motion:
/// Android's `StageRulesTest`, plus the iPhone's path reader.
final class StageRulesTests: XCTestCase {

    func testTheSlowLineComesInTimeOrWhenTheCountdownRunsOut() {
        XCTAssertNil(stageSlowAt(.cantReach, enteredAt: 1_000, readyAt: nil))
        XCTAssertEqual(stageSlowAt(.connecting, enteredAt: 1_000, readyAt: nil), 21_000)
        XCTAssertEqual(stageSlowAt(.gettingReady, enteredAt: 1_000, readyAt: nil), 121_000)
        XCTAssertEqual(stageSlowAt(.gettingReady, enteredAt: 1_000, readyAt: 61_000), 61_000)
        XCTAssertEqual(stageSlowAt(.gettingReady, enteredAt: 1_000, readyAt: 10), 1_000, "a countdown already over")
        XCTAssertEqual(stageSlowAt(.connecting, enteredAt: 1_000, readyAt: 5_000), 21_000, "only getting ready has a countdown")
    }

    func testASlowChatStateOffersWhy() {
        XCTAssertEqual(StageView(.restarting).actions, [.dontSend])
        XCTAssertEqual(StageView(.restarting, slow: true).actions, [.dontSend, .whySlow])
        XCTAssertEqual(StageView(.connecting, slow: true).actions, [.whySlow])
        // The microphone may be live before the room answers: Mute stays.
        XCTAssertEqual(StageView(.asking, slow: true).actions, [.mute, .speaker, .hangUp])
    }

    func testARepeatFailureIsShownAndNoButtonMeansNoOffer() {
        XCTAssertEqual(StageView(.cantReach, retried: 1).nextLines, [StageStrings.cantReachNext, StageStrings.tryFailed])
        XCTAssertEqual(StageView(.noPath, noRetry: true).nextLines, [StageStrings.noPathNextNoRetry])
        XCTAssertEqual(StageView(.callTimeout, noRetry: true).nextLines, [StageStrings.callTimeoutNextNoRetry])
        XCTAssertEqual(StageView(.noPath).nextLines, [StageStrings.noPathNext])
        XCTAssertEqual(StageView(.connecting, slow: true).nextLines, [StageStrings.connectingSlow])
    }

    func testTheSameStateWithinHalfAMinuteIsSilent() {
        var m = StageAnnounceMemory()
        XCTAssertTrue(m.shouldAnnounce("connecting", now: 0))
        XCTAssertTrue(m.shouldAnnounce("waiting", now: 1_000))
        XCTAssertFalse(m.shouldAnnounce("connecting", now: 5_000))
        XCTAssertFalse(m.shouldAnnounce("connecting", now: 34_000), "counted from the last time")
        XCTAssertTrue(m.shouldAnnounce("connecting", now: 64_000))
    }

    func testTheSpokenLine() {
        XCTAssertEqual(stageSpoken(badge: "Can't reach", headline: "Can't reach your house", next: "It may be off."),
                       "Can't reach. Can't reach your house. It may be off.")
        XCTAssertEqual(stageSpoken(badge: "Connected", headline: "In a call with Kitchen", next: ""),
                       "Connected. In a call with Kitchen.")
        XCTAssertEqual(StageView(.callBlocked).spoken, "No call. This network blocks calls. Messages still work.")
        XCTAssertEqual(StageView(.inCall, name: "Kitchen", lines: ["You're muted."]).spoken,
                       "Connected. In a call with Kitchen. You're muted.")
    }

    func testProofAgesOutAndAFreshOneRestoresTheTick() {
        func shown(_ heardAt: Int64?, _ now: Int64) -> HeaderReach? {
            HeaderReach.of(reach: .reachable, link: .connected, fresh: proofFresh(heardAt: heardAt, now: now))
        }
        XCTAssertEqual(shown(1_000, 1_000), .reachable)
        XCTAssertEqual(shown(1_000, 1_000 + houseProofMs - 1), .reachable)
        XCTAssertEqual(shown(1_000, 1_000 + houseProofMs), .notHeard)
        XCTAssertEqual(shown(1_000, 500), .notHeard, "a clock moved back proves nothing")
        XCTAssertEqual(shown(500_000, 500_001), .reachable)
        XCTAssertEqual(houseProofMs, 105_000)
        XCTAssertEqual(Double(houseProofMs) / 1000, 2 * AwayWire.pingEverySec + 15)
    }

    func testAFailureShowsAtOnceAndNothingIsGreenWithoutProof() {
        let failed = StageLink.failed(AwayStrings.unreachable)
        XCTAssertEqual(HeaderReach.of(reach: .reachable, link: failed, fresh: false), .unreachable)
        XCTAssertEqual(HeaderReach.of(reach: .unreachable, link: .idle, fresh: false), .unreachable)
        XCTAssertEqual(HeaderReach.of(reach: .checking, link: .idle, fresh: false), .checking)
        for r in [AwayReach.unknown, .checking, .reachable, .unreachable] {
            XCTAssertNotEqual(HeaderReach.of(reach: r, link: .connected, fresh: false)?.tone, .ok)
        }
        XCTAssertNil(HeaderReach.of(reach: .unknown, link: .idle, fresh: false), "nothing being looked for")
    }

    func testTheReachFromTheChatLink() {
        XCTAssertEqual(AwayReach(.connecting, listenAnswered: false), .checking)
        XCTAssertEqual(AwayReach(.ready, listenAnswered: false), .checking)
        XCTAssertEqual(AwayReach(.ready, listenAnswered: true), .reachable)
        XCTAssertEqual(AwayReach(.failed(AwayStrings.unreachable), listenAnswered: true), .unreachable)
        XCTAssertEqual(AwayReach(.off, listenAnswered: false), .unknown)
    }

    func testAReadyLinkWithCallsOffAtTheHouseIsNotCheckingForever() {
        // No listen is coming: nothing is being waited for.
        XCTAssertEqual(AwayReach(.ready, listenAnswered: false, expectsListen: false), .unknown)
        XCTAssertEqual(AwayReach(.ready, listenAnswered: false, expectsListen: true), .checking)
        // The header says it neutrally when the proof is old, green when fresh.
        XCTAssertEqual(HeaderReach.of(reach: .unknown, link: .connected, fresh: false), .notHeard)
        XCTAssertEqual(HeaderReach.of(reach: .unknown, link: .connected, fresh: true), .reachable)
        XCTAssertNil(HeaderReach.of(reach: .unknown, link: .idle, fresh: false))
    }

    // MARK: the motion

    func testTheWalkingCatNeverReachesTheDoor() {
        for t in stride(from: Int64(0), through: 12_000, by: 33) {
            let p = StageMotion.pose(.connecting, t)
            // The cat's head is 48 units right of the walk; the door starts at 178.
            XCTAssertLessThanOrEqual(p.walk, 62, "at \(t)")
            XCTAssertEqual(p.door, 1)
        }
    }

    func testGettingReadyNeverLeavesTheWindowLit() {
        for t in stride(from: Int64(0), through: 6_000, by: 33) {
            XCTAssertLessThanOrEqual(StageMotion.pose(.gettingReady, t).glow, 0.5)
        }
        XCTAssertEqual(StageMotion.pose(.gettingReady, 2_900).glow, 0, accuracy: 0.0001)
    }

    func testOnlyTheHouseAnsweringOpensTheDoor() {
        for scene in StageScene.allCases where scene != .ready {
            for t in stride(from: Int64(0), through: 12_000, by: 100) {
                XCTAssertEqual(StageMotion.pose(scene, t).door, 1, "\(scene)")
            }
        }
        XCTAssertEqual(StageMotion.pose(.ready, 2_000).door, 0.18)
    }

    func testASceneThatPlaysOnceHoldsItsStill() {
        for scene in StageScene.allCases where StageMotion.once(scene) {
            XCTAssertEqual(StageMotion.still(scene), StageMotion.pose(scene, StageMotion.periodMs(scene) + 1))
        }
        for scene in [StageScene.off, .ended] { XCTAssertEqual(StageMotion.periodMs(scene), 0) }
    }

    func testALoopRestsAfterAMinuteAndAnAnimatedSceneHasFrames() {
        XCTAssertEqual(StageMotion.drawMs(.connecting), 60_000)
        XCTAssertEqual(StageMotion.drawMs(.ready), 1_400)
        XCTAssertEqual(StageMotion.drawMs(.off), 0)
        XCTAssertEqual(StageMotion.frameMs, 33)
        for scene in StageScene.allCases where StageMotion.periodMs(scene) > 0 {
            let frames = stride(from: Int64(0), to: StageMotion.periodMs(scene), by: 50).map { StageMotion.pose(scene, $0) }
            XCTAssertTrue(frames.contains { $0 != frames[0] }, "\(scene) moves")
        }
    }

    func testEveryPhaseOfTheStageRingsAndWalksAsAndroidDoes() {
        XCTAssertEqual(StageMotion.pose(.ringing, 160).bell, 18, accuracy: 0.001)
        XCTAssertEqual(StageMotion.pose(.ringing, 1_500).arcs, 0)
        XCTAssertEqual(StageMotion.pose(.callConnecting, 900).dot, 0.5, accuracy: 0.001)
        XCTAssertEqual(StageMotion.pose(.inCall, 3_400).ripple, -2, accuracy: 0.001)
        XCTAssertEqual(StageMotion.pose(.restarting, 1_000).puff, 0.625, accuracy: 0.001)
    }

    // MARK: the path reader

    func testThePathReaderHandlesTheScenesWords() {
        XCTAssertEqual(StagePathData.parse("M65 90 h10 v12 h-10z"), [
            .move(65, 90), .line(75, 90), .line(75, 102), .line(65, 102), .close,
        ])
        XCTAssertEqual(StagePathData.parse("M75 96 Q140 102 208 86"), [.move(75, 96), .quad(cx: 140, cy: 102, x: 208, y: 86)])
        XCTAssertEqual(StagePathData.parse("M10 108 C24 112 28 100 22 93"), [
            .move(10, 108), .cubic(c1x: 24, c1y: 112, c2x: 28, c2y: 100, x: 22, y: 93),
        ])
        XCTAssertEqual(StagePathData.parse("M-9 90 L-16 98"), [.move(-9, 90), .line(-16, 98)])
        XCTAssertEqual(StagePathData.parse("M116 108 l-4 5 M118 110 l4 4"), [
            .move(116, 108), .line(112, 113), .move(118, 110), .line(122, 114),
        ])
        XCTAssertEqual(StagePathData.parse("M31 34.8 L32 35.8 L33 34.8 M32 35.8 L32 36.8").count, 5)
        XCTAssertEqual(StagePathData.parse("M4 11 V7 h2"), [.move(4, 11), .line(4, 7), .line(6, 7)])
    }
}
