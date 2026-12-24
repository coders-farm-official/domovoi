import XCTest
@testable import DomovoiKit

/// ``ShellBackButtonWord``'s rule. That the one body that draws its answer
/// still asks it (`ios/Domovoi/Shell/ShellChromeViews.swift`) is read off the
/// source by `domovoi/tests/test_ios_source_rules.py`; whether UIKit then draws
/// a chevron is `testShell_TheBackButtonDropsItsWordAtTheLargestTypeSize`'s.
final class ShellBackButtonWordTests: XCTestCase {

    /// The rule itself. Two values, both spelt out, because the whole of it is
    /// which way round the negation goes.
    func testTheWordIsDrawnEverywhereButTheAccessibilitySizes() {
        XCTAssertTrue(
            ShellBackButtonWord.isDrawn(isAccessibilitySize: false),
            "the back button's word is not drawn below the accessibility "
                + "sizes — that is every screen in the app at the size almost "
                + "everybody uses, and `back to home` is the control's name there"
        )
        XCTAssertFalse(
            ShellBackButtonWord.isDrawn(isAccessibilitySize: true),
            "the back button's word is drawn at the accessibility sizes. "
                + "`UINavigationBar` caps that label's font, so it is the one "
                + "piece of text on an AX5 screen still at about 17 points — "
                + "which is what Apple's audit reported as `Text clipped` on "
                + "every pushed screen in train I004"
        )
    }
}
