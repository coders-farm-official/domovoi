import XCTest
@testable import DomovoiKit

/// The designed words, state by state: Android's `StageWordsTest` table, which
/// the two apps must agree with (`connection_status.xml`).
final class StageWordsTests: XCTestCase {

    private func row(_ s: Stage) -> [String] {
        [s.wire, s.badgeWord, s.headlineTemplate, s.next, s.slow, String(s.slowAfterMs / 1000)]
    }

    func testTheChatStates() {
        let want: [[String]] = [
            ["connecting", "Connecting", "Connecting to your house", "You can start typing. Your message goes as soon as we're through.", "Still trying. Some networks take longer.", "20"],
            ["getting_ready", "Setting up", "Your house is getting ready", "It's opening its private door. Usually a minute or two.", "This one is taking a while. It can be several minutes the first time. Keep this screen open.", "120"],
            ["not_ready", "Not ready", "Your house wasn't ready yet", "It was still starting when we last tried. Tap Try now.", "", "0"],
            ["ready", "Connected", "Connected to your house", "Replies may take a little longer than on your Wi-Fi.", "", "0"],
            ["waiting", "Waiting", "Waiting for your house", "Your message is on this phone. We keep trying for 5 minutes.", "Still waiting. If your house just restarted, this can take a few minutes.", "90"],
            ["restarting", "Restarting", "Your house is restarting or shutting down", "If it's restarting, it's usually back in a few minutes.", "Not back yet. If someone switched it off, it stays off until they turn it on.", "240"],
            ["cant_reach", "Can't reach", "Can't reach your house", "It may be off, or this phone's connection may be weak. We check again when your network changes.", "", "0"],
            ["not_answering", "Can't reach", "Your house isn't answering", "Chat from away may be off. Check at home.", "", "0"],
            ["off", "Off", "Chat from away is turned off", "Turn it on at home, on your house's dashboard.", "", "0"],
            ["internet_off", "Off", "Your house isn't allowing this", "Its internet setting doesn't allow chat from away.", "", "0"],
            ["setup_again", "Needs home", "Set this up again at home", "This phone isn't set up for chat from away any more.", "", "0"],
        ]
        XCTAssertEqual(Stage.allCases.filter { !$0.isCall }.map(row), want)
    }

    func testTheCallStates() {
        let want: [[String]] = [
            ["ringing", "Ringing", "%1$s is calling", "Answer to talk.", "", "0"],
            ["asking", "Ringing", "Ringing %1$s", "Waiting for someone there, up to about half a minute.", "No answer yet.", "20"],
            ["call_connecting", "Connecting", "Connecting your call", "Finding a direct line home. Up to half a minute.", "Still looking. Some networks don't allow calls.", "10"],
            ["in_call", "Connected", "In a call with %1$s", "", "", "0"],
            ["no_path", "No call", "Couldn't call home from this network", "Try again, or switch between Wi-Fi and mobile data.", "", "0"],
            ["call_blocked", "No call", "This network blocks calls", "Messages still work.", "", "0"],
            ["call_timeout", "No call", "The call took too long to connect", "Try again in a moment.", "", "0"],
            ["cant_call", "Not yet", "Can't call yet", "", "", "0"],
            ["call_ended", "Ended", "Call ended", "", "", "0"],
            ["call_failed", "No call", "The call didn't go through", "", "", "0"],
        ]
        XCTAssertEqual(Stage.allCases.filter { $0.isCall }.map(row), want)
    }

    func testTheSheetsAndTheHeader() {
        XCTAssertEqual(StageStrings.whySlowBody, "Your phone reaches your house over a private, encrypted route through the internet. That route can take a while to open, especially just after your house restarts.")
        XCTAssertEqual(StageStrings.whatCanIDoBody, "Check this phone has internet. Try Wi-Fi or mobile data. If you can ask someone at home, check the house computer is on.")
        XCTAssertEqual(StageStrings.reachHome, "Home reachable")
        XCTAssertEqual(StageStrings.reachCant, "Can't reach")
        XCTAssertEqual(StageStrings.reachChecking, "Checking")
        XCTAssertEqual(StageStrings.reachNotHeard, "Not heard lately")
        XCTAssertEqual(StageStrings.trying, "Trying…")
        XCTAssertEqual(StageStrings.tryFailed, "We tried again just now and still couldn't get through.")
        XCTAssertEqual(StageStrings.noPathNextNoRetry, "Switch between Wi-Fi and mobile data, or send a message.")
        XCTAssertEqual(StageStrings.callTimeoutNextNoRetry, "You can send a message instead.")
        XCTAssertEqual(StageStrings.inCallMuted, "You're muted.")
        XCTAssertEqual(StageStrings.inCallFutureProof, "Future-proof")
        XCTAssertEqual(StageStrings.setupMaybeNext, AwayStrings.mayNotBeSetUp, "the soft note keeps its own sentence")
    }

    func testTheButtonsPerState() {
        let want: [Stage: [StageAction]] = [
            .connecting: [.whySlow], .gettingReady: [.whySlow], .notReady: [.tryNow, .whySlow], .ready: [],
            .waiting: [.dontSend, .whySlow], .restarting: [.dontSend], .cantReach: [.tryNow, .whatCanIDo],
            .notAnswering: [.tryNow], .off: [.ok], .internetOff: [.ok], .setupAgain: [.ok],
            .ringing: [.decline, .answer], .asking: [.mute, .speaker, .hangUp], .callConnecting: [.mute, .speaker, .hangUp],
            .inCall: [.mute, .speaker, .hangUp], .noPath: [.tryAgain, .sendMessage, .close],
            .callBlocked: [.sendMessage, .close], .callTimeout: [.tryAgain, .sendMessage, .close],
            .cantCall: [.close], .callEnded: [.close], .callFailed: [.close],
        ]
        for s in Stage.allCases { XCTAssertEqual(s.actions, want[s], s.wire) }
    }

    func testTheBadgesAreShapesAndTonesNeverColourAlone() {
        for s in Stage.allCases {
            XCTAssertFalse(s.badgeWord.isEmpty, "every state has its badge word: \(s.wire)")
        }
        XCTAssertEqual(Stage.ready.tone, .ok)
        XCTAssertEqual(Set(Stage.allCases.filter { $0.tone == .ok }), [.ready, .inCall], "green only for a real connection")
    }
}
