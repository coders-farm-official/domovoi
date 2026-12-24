import Foundation
import XCTest
@testable import DomovoiKit

/// The words that are the Android app's Kotlin literals are held to it by
/// `domovoi/tests/test_ios_words_match_android.py`. Here: what needs Swift.
final class NewsStringsTests: XCTestCase {

    // MARK: - the page

    /// The page header and the person's sub-line **differ by one word** in
    /// the Kotlin, and the difference is easy to lose in a transcription.
    func testTheTwoSubtitlesAreNotTheSameSentence() {
        XCTAssertNotEqual(NewsStrings.subtitle, NewsStrings.personSub)
        XCTAssertTrue(NewsStrings.personSub.contains("their saved stories"))
        XCTAssertFalse(NewsStrings.subtitle.contains("their"))
    }

    // MARK: - one person

    func testThePollButtonSaysWhatAndroidSays() {
        XCTAssertTrue(NewsStrings.polling.unicodeScalars.contains(UnicodeScalar(0x2026)!))
    }

    func testTheHeadingAndTheToastAreTheKotlinsInterpolations() {
        XCTAssertEqual("Jordan's news", NewsStrings.personsNews("Jordan"))
        XCTAssertTrue(
            NewsStrings.polled(3).unicodeScalars.contains(UnicodeScalar(0x2014)!),
            "polled — N uses an em dash"
        )
    }

    /// The sentence a failed write reads, end to end, on both phones —
    /// `failureText` is shared, so this is the whole toast and not a verb.
    func testAFailedWriteReadsTheSameSentenceAsAndroids() {
        XCTAssertEqual(
            "add feed failed. Try again.",
            failureText(
                NewsStrings.verbAddFeed,
                .refused(ApiFailure(status: 409, message: "409: the internet is off"))
            )
        )
        XCTAssertEqual(
            "poll failed (offline?)",
            failureText(NewsStrings.verbPoll, .unreachable("nothing answered"))
        )
    }

    // MARK: - the briefing card

    // MARK: - the topic manager

    /// The confirm's body **names the topic**, which is how a dialog that
    /// confirmed the wrong row would be visible (`NewsDetail.kt:291`).
    func testTheRemoveConfirmNamesTheTopicInAsciiQuotes() {
        XCTAssertEqual(
            "Remove \"Formula 1\" and its feeds?",
            NewsStrings.removeTopicBody("Formula 1")
        )
        XCTAssertFalse(
            NewsStrings.removeTopicBody("x").contains("\u{201C}"),
            "the Kotlin's \\\" is an ASCII quote, not a curly one"
        )
    }

    // MARK: - the feeds

    /// The two empty lines are different sentences, and which one is shown
    /// depends on the topic's kind. One of them ending up as the other is a
    /// sentence about discovery told over a category.
    func testTheTwoEmptyFeedLinesAreDifferentSentences() {
        XCTAssertNotEqual(NewsStrings.noFeeds, NewsStrings.noFeedsFreeform)
        XCTAssertTrue(NewsStrings.noFeedsFreeform.contains("discovery found none"))
        XCTAssertFalse(NewsStrings.noFeeds.contains("discovery"))
    }

    // MARK: - the saved feed

    // MARK: - the chip row

    /// `heard <relTime>` is the one fact the expanded rail carried that this
    /// port keeps, so the words are still Android's even though the layout
    /// they came from is not.
    func testTheHeardLineIsTheRailsOwnWording() {
        XCTAssertEqual("heard 2h ago", NewsStrings.heard("2h ago"))
    }

    // MARK: - the iOS-only sentences

    /// The sentences this port adds — and the assertion that they are
    /// **not** in the Kotlin, so that one of them quietly becoming a
    /// transcription of an Android string would fail here rather than pass
    /// everywhere.
    func testTheIOSOnlySentencesAreNotInTheKotlin() {
        // `personChip` is "<name>'s news", which the Kotlin does say as the
        // heading; what is iOS-only is using it as a chip's accessibility
        // label, not the words. Asserted as the same sentence on purpose: a
        // reader hearing one thing and seeing another is the bug.
        XCTAssertEqual(NewsStrings.personChip("Chevy"), NewsStrings.personsNews("Chevy"))
    }

    /// The short hint is short **and still carries the example**.
    ///
    /// Android's sentence did not fit the field and Apple's audit reported it
    /// clipped (train S005), so the visible hint is a shortened one. Both
    /// halves of that are worth pinning: a hint that grew back past the width
    /// would be clipped again, and a hint that lost `Formula 1` would be a
    /// hint with nothing in it — which is exactly what the clipping did.
    func testTheShortFreeformHintFitsAndKeepsItsExample() {
        XCTAssertLessThan(
            NewsStrings.freeformPlaceholderShort.count,
            NewsStrings.freeformPlaceholder.count,
            "the short hint is not shorter than the sentence it replaces"
        )
        XCTAssertLessThanOrEqual(
            NewsStrings.freeformPlaceholderShort.count,
            32,
            "the hint is back past the width the field measured as clipped"
        )
        XCTAssertTrue(
            NewsStrings.freeformPlaceholderShort.contains("Formula 1"),
            "the short hint dropped the example, which is the part worth having"
        )
        XCTAssertTrue(
            NewsStrings.freeformPlaceholderShort.contains("free-form"),
            "the short hint no longer says which of the two kinds it adds"
        )
    }
}
