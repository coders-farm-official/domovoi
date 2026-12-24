import Foundation
import XCTest
@testable import DomovoiKit

/// The words that are the Android app's Kotlin literals are held to it by
/// `domovoi/tests/test_ios_words_match_android.py`. Here: what needs Swift.
final class HealthPanelStringsTests: XCTestCase {

    /// Escapes the characters this file is about, so a failure message says
    /// which one is wrong instead of showing two strings that look alike.
    private func debugged(_ string: String) -> String {
        let shown = string.unicodeScalars.map { scalar -> String in
            switch scalar {
            case "\u{00B7}": return "<U+00B7·>"
            case "\u{2022}": return "<U+2022 BULLET>"
            case "\u{2192}": return "<U+2192→>"
            case "\u{2014}": return "<U+2014—>"
            case "\u{2026}": return "<U+2026…>"
            case "\u{2019}": return "<U+2019 CURLY'>"
            default: return String(scalar)
            }
        }.joined()
        return "\"\(shown)\""
    }

    // MARK: - the panel's own words

    /// 1.5.0: the admin half's words are the Kotlin's, but for Face ID
    /// where Android says fingerprint or face.
    func testTheAdminHalfSaysWhatAndroidSays() {
        typealias W = HealthIncidentAdminWords
        XCTAssertEqual("show details with Face ID", W.unlock)
        XCTAssertTrue(W.dashboardOrPhone.hasSuffix(", or sign in as admin on this phone"))
    }

    // MARK: - the incident row's words

    /// The open tier's sentence is `ContainerIncidents.kt:43`'s
    /// `ADMIN_ATTENTION_TEXT`, and it is **reused** from `ShellStrings`
    /// rather than copied here — this asserts the thing it is reused for.
    func testTheAdminSentenceComesFromTheShellAndIsTheKotlins() {
        XCTAssertEqual("Something needs an admin's attention.", ShellStrings.adminAttention)
        XCTAssertNotEqual(
            HealthStrings.adminAttention, ShellStrings.adminAttention,
            "the check's lowercase `an admin's` and the banner's capitalised one are two strings"
        )
    }

    /// Every one of these is a middle dot, not a bullet, and an ASCII
    /// apostrophe, not a curly one — stated once over the whole set, because
    /// the Kotlin reader proves it string by string and this proves nothing
    /// was typed with the wrong family of punctuation anywhere.
    func testNoCurlyApostropheOrBulletAnywhereInThePanelsWords() {
        let every = [
            HealthPanelStrings.allFine, HealthPanelStrings.oneThing, HealthPanelStrings.thingsSuffix,
            HealthPanelStrings.oneThingAdmin, HealthPanelStrings.thingsAdminSuffix,
            HealthPanelStrings.nothingNeedsAttention, HealthPanelStrings.adminSeesTheHouse,
            HealthPanelStrings.sharedScreenNote, HealthPanelStrings.adminSeesDetails,
            HealthPanelStrings.pairToSee, HealthPanelStrings.needAttentionTitle,
            HealthPanelStrings.openSuffix, HealthPanelStrings.pausedTitle,
            HealthPanelStrings.pausedSub, HealthPanelStrings.resolvedLabel,
            HealthPanelStrings.adminClearsThese, HealthPanelStrings.pausesRiskyChanges,
            HealthPanelStrings.dashboardFoot, HealthPanelStrings.openTheDashboard,
            HealthPanelStrings.noBrowser, HealthPanelStrings.atSeparator,
            HealthPanelStrings.metaSeparator, HealthPanelStrings.bannerOneContainer,
            HealthPanelStrings.bannerManySuffix, HealthPanelStrings.bannerTamperTail,
        ] + HealthFreezeList.lines
        for string in every {
            XCTAssertFalse(string.contains("\u{2019}"), "curly apostrophe in \(debugged(string))")
            XCTAssertFalse(string.contains("\u{2022}"), "bullet in \(debugged(string))")
            XCTAssertFalse(string.contains("\u{2026}"), "ellipsis in \(debugged(string))")
            XCTAssertFalse(string.contains("\u{2014}"), "em dash in \(debugged(string))")
        }
    }
}
