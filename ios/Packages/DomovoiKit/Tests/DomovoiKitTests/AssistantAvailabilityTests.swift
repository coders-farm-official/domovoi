import Foundation
import XCTest
@testable import DomovoiKit

/// The one gate: whether this phone is offered as a place at all.
///
/// Short, because the type is — and it is the most consequential file of the
/// milestone, since a wrong answer here is either a chip on a phone that
/// cannot answer (the rule broken) or no chip on a phone that can (the
/// milestone invisible).
final class AssistantAvailabilityTests: XCTestCase {

    /// Owner decision 2026-11-30: the on-phone chat is off on every iPhone
    /// for 1.0, Apple Intelligence phones included: even an available model
    /// is not a place to chat.
    func testThePhoneIsNeverAPlaceToChatIn1_0() {
        XCTAssertFalse(AssistantSupport.phoneChatOffered, "the owner switched the on-phone chat off for 1.0")
        XCTAssertFalse(AssistantSupport.phoneCanChat(.available))
        XCTAssertFalse(AssistantSupport.phoneEngine(.available))
        XCTAssertFalse(AssistantSupport.phoneCapable(.available))
        XCTAssertEqual(AssistantSupport.phoneReady(.available), false)
        XCTAssertEqual(
            assistantListedPlaces(AssistantPlaceFacts(availability: .available, away: false, serverChatOn: true)),
            [.server], "the phone listed as a place"
        )
    }

    func testOnlyAnAvailableModelCanChat() {
        XCTAssertFalse(AssistantSupport.phoneCanChat(.checking))
        for reason in AssistantUnavailableReason.allCases {
            XCTAssertFalse(
                AssistantSupport.phoneCanChat(.unavailable(reason)),
                "\(reason) still means no reply will be written here"
            )
        }
    }

    /// Checking answers **false**, not true: a chip that appears a moment
    /// after Chat opens is better than one that appears and is taken away.
    func testCheckingIsNotAPlaceButIsNotAnAnswerEither() {
        XCTAssertFalse(AssistantSupport.phoneEngine(.checking))
        // Off for 1.0: never "not known yet" either, so nothing waits on it.
        XCTAssertEqual(AssistantSupport.phoneReady(.checking), false)
        XCTAssertEqual(AssistantSupport.phoneReady(.unavailable(.notEnabled)), false)
    }

    /// Both of `PlaceFacts`' phone inputs come from the one answer until M4,
    /// and this is the case that would fail the day one of them stops
    /// agreeing — which is what M4 means to do deliberately.
    func testBothPlaceFactsComeFromTheOneAnswer() {
        let on = AssistantPlaceFacts(availability: .available, away: false, serverChatOn: true)
        XCTAssertEqual(on.phoneEngine, on.phoneCapable)
        XCTAssertEqual(on.phoneEngine, AssistantSupport.phoneChatOffered)

        let off = AssistantPlaceFacts(availability: .unavailable(.deviceNotEligible), away: false, serverChatOn: true)
        XCTAssertFalse(off.phoneEngine)
        XCTAssertFalse(off.phoneCapable)
        XCTAssertEqual(assistantListedPlaces(off), [.server], "nothing changes anywhere on such a phone")
    }

    /// Every reason has a sentence, and they are four different sentences:
    /// "turn it on in Settings" and "this iPhone cannot" are not the same
    /// advice.
    func testEveryUnavailableReasonHasItsOwnSentence() {
        let said = AssistantUnavailableReason.allCases.map { AssistantStrings.unavailableReason($0) }
        XCTAssertEqual(Set(said).count, AssistantUnavailableReason.allCases.count)
        for sentence in said {
            XCTAssertFalse(sentence.isEmpty)
            XCTAssertFalse(
                sentence.hasSuffix("."),
                "it is a clause inside ``modelCouldNotStart(_:)``, not a sentence of its own"
            )
        }
        XCTAssertTrue(
            AssistantStrings.unavailableReason(.modelNotReady).contains("try again"),
            "the one reason that mends itself says so"
        )
    }
}
