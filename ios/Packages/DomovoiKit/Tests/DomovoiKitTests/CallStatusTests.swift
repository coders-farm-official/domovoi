import XCTest
@testable import DomovoiKit

/// A call from away's real states to the designed ones (`CallStatus.swift`):
/// Android's `CallStatusTest`, case for case, on the iPhone's own call type.
final class CallStatusTests: XCTestCase {

    private func call(_ phase: AwayCall.Phase, incoming: Bool = false, notice: CallNotice? = nil,
                      wasLive: Bool = false, futureProof: Bool = false, linkPQ: Bool = false) -> AwayCall {
        var c = AwayCall(id: UUID(), label: "Kitchen", roomID: "kitchen", incoming: incoming, callID: nil, phase: phase)
        c.endNotice = notice
        c.wasLive = wasLive
        c.futureProof = futureProof
        c.linkPQ = linkPQ
        return c
    }

    private func ended(_ notice: CallNotice, wasLive: Bool = false) -> StageView {
        CallStatusMap.status(call(.ended(notice.words), notice: notice, wasLive: wasLive), muted: false)!
    }

    func testSettingUp() {
        XCTAssertEqual(CallStatusMap.status(call(.starting), muted: false)?.stage, .callConnecting)
        XCTAssertEqual(CallStatusMap.status(call(.connecting), muted: false)?.stage, .callConnecting)
        XCTAssertEqual(CallStatusMap.status(call(.starting, incoming: true), muted: false)?.stage, .callConnecting)
        let asking = CallStatusMap.status(call(.roomRinging), muted: false)!
        XCTAssertEqual(asking.stage, .asking)
        XCTAssertEqual(asking.name, "Kitchen")
        XCTAssertEqual(asking.headline, "Ringing Kitchen")
        let ring = CallStatusMap.status(call(.ringing, incoming: true), muted: false)!
        XCTAssertEqual(ring.stage, .ringing)
        XCTAssertEqual(ring.headline, "Kitchen is calling")
    }

    func testInCall() {
        let plain = CallStatusMap.status(call(.live), muted: false)!
        XCTAssertEqual(plain.stage, .inCall)
        XCTAssertTrue(plain.nextLines.isEmpty)
        XCTAssertEqual(CallStatusMap.status(call(.live), muted: true)!.nextLines, [StageStrings.inCallMuted])
        XCTAssertEqual(CallStatusMap.status(call(.live, futureProof: true, linkPQ: true), muted: true)!.nextLines,
                       [StageStrings.inCallMuted, StageStrings.inCallFutureProof])
        // "Future-proof" only when the house said so and the link mixed it in.
        XCTAssertTrue(CallStatusMap.status(call(.live, futureProof: true, linkPQ: false), muted: false)!.nextLines.isEmpty)
    }

    @MainActor func testEveryWayACallCanEnd() {
        XCTAssertEqual(ended(CallNotices.forReason("no_direct_path", messagePath: true)).stage, .noPath)
        // The house's own refusal, in its words, is the same state.
        let refused = AwayCallsModel.notice(AwayErr(code: "no_direct_path", detail: ""))
        XCTAssertEqual(ended(refused).stage, .noPath)
        XCTAssertEqual(ended(CallNotices.forReason("udp_blocked", messagePath: true)).stage, .callBlocked)
        XCTAssertEqual(ended(CallNotices.forReason("timeout", messagePath: true)).stage, .callTimeout)
        XCTAssertEqual(ended(CallNotices.forReason("timeout", messagePath: false)).stage, .callTimeout)

        let hungUp = ended(CallNotices.forReason("ended", messagePath: true))
        XCTAssertEqual(hungUp.stage, .callEnded)
        XCTAssertNil(hungUp.text)
        let own = ended(CallNotice(words: CallsStrings.ended))
        XCTAssertEqual(own.stage, .callEnded)
        XCTAssertNil(own.text)

        // Every other sentence before the room answered: the call didn't go
        // through, in the house's own words.
        let others = ["link_lost", "failed", "damaged", "cancelled", "declined", "no_answer", "room_busy", "room_offline", "whatever"]
            .map { CallNotices.forReason($0, messagePath: true) }
            + [CallNotices.houseEndedBeforeLive(), CallNotice(words: "The kitchen's speaker is unplugged."),
               CallNotice(words: CallsStrings.micRefused)]
        for n in others {
            let v = ended(n)
            XCTAssertEqual(v.stage, .callFailed, n.words)
            XCTAssertEqual(v.text, n.words)
        }
        // After the call was up, the same sentence is how it ended.
        let lost = ended(CallNotices.forReason("link_lost", messagePath: true), wasLive: true)
        XCTAssertEqual(lost.stage, .callEnded)
        XCTAssertEqual(lost.text, CallNotices.linkLost)
    }

    func testTheTimedOutAndBlockedSentencesAreTheAndroidOnes() {
        XCTAssertEqual(CallNotices.noWayThrough, "Couldn't reach home from this network.")
        XCTAssertEqual(CallNotices.timedOut, "The call couldn't connect in time.")
        XCTAssertEqual(CallNotices.blockedNetwork, "This network blocks the call's direct connection.")
        // And the house's `ended` words for them are not "Call ended.".
        for r in ["timeout", "udp_blocked", "no_direct_path"] {
            XCTAssertNotEqual(AwayCallStrings.ended(r), CallNotices.hungUp, r)
        }
    }

    func testAHouseEndWithNoReasonBeforeTheRoomWasInIsNotACallEnded() {
        let n = CallNotices.houseEndedBeforeLive()
        XCTAssertEqual(ended(n).stage, .callFailed)
        XCTAssertEqual(ended(n).text, CallNotices.couldntConnect)
    }

    func testCantCall() {
        let v = CallStatusMap.cantCall(CallWhy.noAudio)
        XCTAssertEqual(v.stage, .cantCall)
        XCTAssertEqual(v.text, CallWhy.noAudio)
        XCTAssertEqual(v.nextLines, [CallWhy.noAudio])
    }

    // MARK: CallWhy

    func testCallWhyWordsAreAndroids() {
        XCTAssertEqual(CallWhy.phoneCant, "This phone can't make calls from away.")
        XCTAssertEqual(CallWhy.setUpAtHome, "Open Domovoi at home once, with chat from away turned on, so this phone can call.")
        XCTAssertEqual(CallWhy.checking, "Still reaching your house. Try again in a moment.")
        XCTAssertEqual(CallWhy.unreachable, "Can't reach your house right now.")
        XCTAssertEqual(CallWhy.noAudio, "Your house can't carry calls right now. Check that fast transfer is turned on at home.")
        XCTAssertEqual(CallWhy.learnRooms, "Open Domovoi at home once so it can learn your rooms.")
        XCTAssertEqual(CallWhy.noRooms, "No room at your house can take a call. A room needs a microphone that cancels echo.")
        XCTAssertEqual(CallWhy.busy, "This phone is already in a call.")
        XCTAssertEqual(CallWhy.offAtHome, "Calls were off at your house when this phone was last home.")
    }

    func testTheCallButtonSaysWhyInAndroidsOrder() {
        func why(_ u: AwayCallUnavailable?, _ r: AwayReach = .reachable, busy: Bool = false, rooms: Int? = 2) -> String? {
            callBlocker(unavailable: u, reach: r, busy: busy, rooms: rooms)
        }
        XCTAssertEqual(why(.notInThisBuild), CallWhy.phoneCant)
        XCTAssertEqual(why(.roomMode), CallWhy.roomMode)
        XCTAssertEqual(why(.notSetUp), CallWhy.setUpAtHome)
        XCTAssertEqual(why(.houseDoesntTakeCalls), CallWhy.offAtHome)
        XCTAssertEqual(why(.linkOff), CallWhy.linkOff)
        XCTAssertEqual(why(.connecting, .checking), CallWhy.checking)
        XCTAssertEqual(why(.connecting, .unreachable), CallWhy.unreachable)
        XCTAssertEqual(why(.connecting, .reachable), CallWhy.checking, "reachable but the listen isn't answered")
        XCTAssertEqual(why(.houseCantCarry), CallWhy.noAudio)
        XCTAssertEqual(why(nil, busy: true), CallWhy.busy)
        XCTAssertEqual(why(nil, .unreachable), CallWhy.unreachable)
        // "Still reaching" whenever reach isn't reachable, never skipped.
        for r in [AwayReach.unknown, .checking] { XCTAssertEqual(why(nil, r), CallWhy.checking) }
        XCTAssertEqual(why(.houseCantCarry, .checking), CallWhy.checking, "reach before audio, as Android")
        XCTAssertEqual(why(nil, rooms: nil), CallWhy.learnRooms)
        XCTAssertEqual(why(nil, rooms: 0), CallWhy.noRooms, "an empty list the house sent")
        XCTAssertNil(why(nil))
        // The house's own sentence for refusing the listen: reachable, so it
        // is said before any reach term (as Android's house.refused).
        XCTAssertEqual(callBlocker(unavailable: .houseCantCarry, reach: .checking, busy: false,
                                   refused: "Your house is busy. Try again shortly.", rooms: 2),
                       "Your house is busy. Try again shortly.")
        // Busy beats the house's own words, as Android's does.
        XCTAssertEqual(why(.houseDoesntTakeCalls, busy: true), CallWhy.busy)
        // This phone can't, or isn't set up, beats busy.
        XCTAssertEqual(why(.notSetUp, busy: true), CallWhy.setUpAtHome)
    }
}
