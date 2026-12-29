import XCTest
@testable import DomovoiKit

/// What a call that did not work says, and what to try (``CallNotices``), and
/// why a Call button that can't work says so (``AwayCallUnavailable``).
final class CallNoticesTests: XCTestCase {

    private struct Row {
        let reason: String
        let words: String
        let tryLine: String?
        let action: CallNoticeAction?
    }

    /// Every reason, with its words, what to try and its action.
    func testEachFailureMapsToItsWordsAndAction() {
        let rows: [Row] = [
            Row(reason: "udp_blocked", words: "This network blocks the call's direct connection.",
                tryLine: "Try Wi-Fi or another network.", action: .sendMessage),
            Row(reason: "no_direct_path", words: "Couldn't reach home from this network.",
                tryLine: "Try again, or try Wi-Fi.", action: .sendMessage),
            Row(reason: "timeout", words: "The call couldn't connect in time.",
                tryLine: "Try again, or try from another network.", action: .sendMessage),
            Row(reason: "failed", words: "The call couldn't connect.",
                tryLine: "This network may block direct calls. Try Wi-Fi or another network.", action: .sendMessage),
            Row(reason: "link_lost", words: "The connection to your house was lost.",
                tryLine: "Try again.", action: .sendMessage),
            Row(reason: "damaged", words: "The call's connection was damaged, so it ended.",
                tryLine: "Try again.", action: .sendMessage),
            Row(reason: "declined", words: "The room said no.", tryLine: nil, action: .sendMessage),
            Row(reason: "no_answer", words: "Nobody answered.", tryLine: nil, action: .sendMessage),
            Row(reason: "room_offline", words: "That room isn't connected right now.", tryLine: nil, action: .sendMessage),
            Row(reason: "target_busy", words: "That room is already in a call.",
                tryLine: "Try again in a minute.", action: .sendMessage),
            Row(reason: "cancelled", words: "The call was ended before it connected.", tryLine: nil, action: nil),
            Row(reason: "ended", words: "Call ended.", tryLine: nil, action: nil),
            Row(reason: "something_new", words: "The call stopped unexpectedly.",
                tryLine: "Try again.", action: .sendMessage),
        ]
        for row in rows {
            let notice = CallNotices.forReason(row.reason, messagePath: true)
            XCTAssertEqual(notice.words, row.words, row.reason)
            XCTAssertEqual(notice.tryLine, row.tryLine, row.reason)
            XCTAssertEqual(notice.action, row.action, row.reason)
        }
    }

    /// No message path, no message action; the words stay.
    func testWithoutAMessagePathNoActionIsOffered() {
        for reason in ["udp_blocked", "no_direct_path", "timeout", "failed", "link_lost", "declined", "no_answer"] {
            let notice = CallNotices.forReason(reason, messagePath: false)
            XCTAssertNil(notice.action, reason)
            XCTAssertEqual(notice.words, CallNotices.forReason(reason, messagePath: true).words, reason)
        }
    }

    /// "Call ended." is for a real hang-up and nothing else.
    func testCallEndedIsOnlyForARealHangUp() {
        let reasons = ["udp_blocked", "no_direct_path", "timeout", "failed", "link_lost", "damaged", "declined",
                       "no_answer", "room_offline", "target_busy", "cancelled", "calls_off", "internet_off",
                       "helper_down", "something_new", ""]
        for reason in reasons {
            XCTAssertNotEqual(CallNotices.forReason(reason, messagePath: true).words, "Call ended.", reason)
        }
        XCTAssertEqual(CallNotices.forReason("ended", messagePath: true).words, "Call ended.")
        XCTAssertEqual(AwayCallStrings.ended("ended"), "Call ended.")
        XCTAssertNotEqual(AwayCallStrings.ended("timeout"), "Call ended.")
    }

    /// "No address" is only the house's own refusal, shown as it wrote it.
    func testNoAddressIsOnlyTheHousesOwnRefusal() {
        for reason in ["udp_blocked", "no_direct_path", "timeout", "failed", "link_lost", "damaged", "declined",
                       "no_answer", "cancelled", "something_new"] {
            let notice = CallNotices.forReason(reason, messagePath: true)
            XCTAssertFalse(notice.spoken.lowercased().contains("address"), reason)
        }
        let house = "This network doesn't give the phone an address the house can reach."
        XCTAssertEqual(AwayCallStrings.line(AwayErr(code: "no_direct_path", detail: house)), house)
        XCTAssertEqual(AwayCallStrings.line(AwayErr(code: "no_direct_path", detail: "")), house)
    }

    /// No relay is ever suggested: there is none.
    func testNothingSuggestsARelay() {
        let reasons = ["udp_blocked", "no_direct_path", "timeout", "failed", "link_lost", "damaged", "declined",
                       "no_answer", "room_offline", "target_busy", "cancelled", "ended", "something_new"]
        for reason in reasons {
            let said = CallNotices.forReason(reason, messagePath: true).spoken.lowercased()
            XCTAssertFalse(said.contains("relay"), reason)
            XCTAssertFalse(said.contains("turn server"), reason)
        }
        for unavailable in [AwayCallUnavailable.notInThisBuild, .roomMode, .notSetUp, .houseDoesntTakeCalls,
                            .linkOff, .connecting, .houseCantCarry] {
            XCTAssertFalse(unavailable.words.lowercased().contains("relay"))
        }
    }

    /// A drop-in's `dropin_end` says what the room said; "call ended" is the
    /// hang-up.
    func testADropInEndsInTheRoomsWords() {
        XCTAssertEqual(CallNotices.dropInEnded("ended"), "call ended")
        XCTAssertEqual(CallNotices.dropInEnded("declined"), "declined")
        XCTAssertEqual(CallNotices.dropInEnded("no_answer"), "nobody answered")
        XCTAssertEqual(CallNotices.dropInEnded("caller_cancelled"), "the caller hung up before an answer")
        XCTAssertEqual(CallNotices.dropInEnded("calls_off"), "calls were switched off")
        XCTAssertEqual(CallNotices.dropInEnded("closed"), "connection lost")
        XCTAssertEqual(CallNotices.dropInEnded("target_muted"), "That room's microphone was muted, so the call ended.")
        XCTAssertEqual(CallNotices.forReason("target_muted", messagePath: true),
                       CallNotice(words: "That room's microphone was muted, so the call ended.", reason: "target_muted"))
        XCTAssertEqual(CallNotices.dropInEnded("silence"), "the call stopped unexpectedly")
    }

    // MARK: - Call buttons that can't work say why

    private func evaluate(
        carriesAudio: Bool = true, roomMode: Bool = false, away: Bool = true, active: Bool = true,
        statusCalls: Int = 1, ringWhenAway: Bool = false, hasLink: Bool = true, listenAudio: Bool? = true
    ) -> AwayCallUnavailable? {
        AwayCallUnavailable.evaluate(
            carriesAudio: carriesAudio, roomMode: roomMode, away: away, active: active, statusCalls: statusCalls,
            ringWhenAway: ringWhenAway, hasLink: hasLink, listenAudio: listenAudio)
    }

    func testEachHiddenConditionNowGivesAReason() {
        XCTAssertNil(evaluate())
        XCTAssertEqual(evaluate(carriesAudio: false), .notInThisBuild)
        XCTAssertEqual(evaluate(roomMode: true), .roomMode)
        XCTAssertEqual(evaluate(away: false), .notSetUp)
        XCTAssertEqual(evaluate(statusCalls: 0), .houseDoesntTakeCalls)
        XCTAssertEqual(evaluate(hasLink: false, listenAudio: nil), .linkOff)
        XCTAssertEqual(evaluate(ringWhenAway: true, hasLink: false, listenAudio: nil), .connecting)
        XCTAssertEqual(evaluate(listenAudio: nil), .connecting)
        XCTAssertEqual(evaluate(listenAudio: false), .houseCantCarry)
        XCTAssertEqual(evaluate(active: false), .connecting)
    }

    func testEveryReasonHasWordsAndNoneIsEmpty() {
        for reason in [AwayCallUnavailable.notInThisBuild, .roomMode, .notSetUp, .houseDoesntTakeCalls,
                       .linkOff, .connecting, .houseCantCarry] {
            XCTAssertFalse(reason.words.isEmpty)
        }
    }
}
