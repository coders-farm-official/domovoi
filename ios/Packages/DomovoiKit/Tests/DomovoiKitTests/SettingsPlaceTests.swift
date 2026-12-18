import XCTest
@testable import DomovoiKit

/// Settings' own three levels (``SettingsPlace``, ``settingsPlace(of:)``).
///
/// A port of `placeOf`, `up()` and `key` in
/// `android/.../ui/screens/settings/SettingsScreen.kt:190-224`. Part 1 ported
/// the fourteen sections as data; this is the walk between them, which is
/// navigation.
final class SettingsPlaceTests: XCTestCase {

    func testAPlaceIsOneSaveableString() {
        XCTAssertEqual("", SettingsPlace.index.key)
        XCTAssertEqual("group:voice", SettingsPlace.group(.voice).key)
        XCTAssertEqual("group:household", SettingsPlace.group(.household).key)
        let rooms = SettingsSection.named("rooms")!
        XCTAssertEqual("rooms", SettingsPlace.section(rooms).key)
        // And back again, for every one of them.
        for group in SettingsGroup.allCases {
            XCTAssertEqual(.group(group), settingsPlace(of: SettingsPlace.group(group).key))
        }
        for section in SettingsSection.all {
            XCTAssertEqual(.section(section), settingsPlace(of: SettingsPlace.section(section).key))
        }
    }

    /// The prefix is what tells a group from a section, and it has to be:
    /// `"voice"` is the Voice **group**'s key and also an alias of the Voices
    /// **section**. Unprefixed, it is the section — as the Kotlin's own
    /// comment says it should be.
    func testAGroupKeyThatIsAlsoASectionsOldNameResolvesToTheSection() {
        XCTAssertEqual("voice", SettingsGroup.voice.key)
        XCTAssertEqual(.group(.voice), settingsPlace(of: "group:voice"))
        XCTAssertEqual(.section(SettingsSection.named("voices")!), settingsPlace(of: "voice"))
    }

    /// Map §1.8: the alias table is how a pre-regroup link still lands, and
    /// the iPhone will receive `"connection"` and `"satellites"` links from
    /// the manual and from older notifications.
    func testAnOldLinkStillLands() {
        XCTAssertEqual("phones-and-browsers", SettingsSection.named("connection")?.key)
        XCTAssertEqual("rooms", SettingsSection.named("satellites")?.key)
        XCTAssertEqual("app-layout", SettingsSection.named("phonebar")?.key)
        XCTAssertEqual("voices", SettingsSection.named("voice")?.key)
        XCTAssertEqual("advanced", SettingsSection.named("server")?.key)
        XCTAssertEqual("advanced", SettingsSection.named("configuration")?.key)
        for alias in ["connection", "satellites", "phonebar", "voice", "server", "configuration"] {
            if case .section = settingsPlace(of: alias) { continue }
            XCTFail("\(alias) did not land on a section")
        }
    }

    /// Anything unrecognised is the index, never nothing: a link naming a
    /// section this build does not have lands somewhere a person can use.
    func testAnUnknownKeyLandsOnTheIndex() {
        XCTAssertEqual(.index, settingsPlace(of: nil))
        XCTAssertEqual(.index, settingsPlace(of: ""))
        XCTAssertEqual(.index, settingsPlace(of: "hologram"))
        XCTAssertEqual(.index, settingsPlace(of: "group:hologram"))
        XCTAssertEqual(.index, settingsPlace(of: "group:"))
    }

    /// One level out, which is what back does inside Settings.
    func testBackStepsOutOneLevel() {
        let rooms = SettingsSection.named("rooms")!
        XCTAssertEqual(.group(.household), SettingsPlace.section(rooms).up)
        XCTAssertEqual(.index, SettingsPlace.group(.household).up)
        XCTAssertNil(SettingsPlace.index.up, "the index is where Settings stops handling back")
        // Two steps from any section reaches the index.
        for section in SettingsSection.all {
            XCTAssertEqual(.index, SettingsPlace.section(section).up?.up)
        }
    }

    func testEveryGroupHasSectionsAndEverySectionIsInExactlyOneGroup() {
        var counted = 0
        for group in SettingsGroup.allCases {
            let own = sections(of: group)
            XCTAssertFalse(own.isEmpty, group.key)
            XCTAssertTrue(own.allSatisfy { $0.group == group })
            counted += own.count
        }
        XCTAssertEqual(SettingsSection.all.count, counted)
        // The table's own order survives the filter.
        XCTAssertEqual(
            ["rooms", "people", "phones-and-browsers", "guest-wifi", "music-mix", "printers", "phone-calendars",
             "admin-on-phone"],
            sections(of: .household).map(\.key)
        )
    }

    /// `settingsHasTheDashboardsGroupsAndNames`, after the nav regroup:
    /// "Rooms & devices" is Household and holds People; App layout is in
    /// System.
    func testHouseholdHoldsPeopleAndAppLayoutIsInSystem() {
        XCTAssertEqual(
            ["Household", "Voice", "Chat & AI", "Privacy", "System"],
            SettingsGroup.allCases.map(\.label)
        )
        XCTAssertEqual(
            [
                ["Rooms", "People", "Phones & browsers", "Guest Wi-Fi", "Music mix", "Printers & scanners",
                 "Phone calendars", "Admin on this phone"],
                ["Wake words", "Voices", "Greetings"],
                ["Models", "Chat"],
                ["Internet", "Keep voice history", "Command recordings"],
                ["About & updates", "Health", "App layout", "Advanced"],
            ],
            SettingsGroup.allCases.map { sections(of: $0).map(\.label) }
        )
    }

    /// `aSharedScreenLeavesPeopleOutOfSettingsToo` — and Phone calendars
    /// (1.3.0, `SettingsScreen.kt:182`): a kitchen tablet shares no one's
    /// calendars.
    func testASharedScreenLeavesPeopleOutOfSettingsToo() {
        XCTAssertEqual(
            ["Rooms", "Phones & browsers", "Guest Wi-Fi", "Music mix", "Printers & scanners"],
            sections(of: .household, sharedScreen: true).map(\.label)
        )
        XCTAssertEqual(.group(.household), settingsPlace(of: "phone-calendars", sharedScreen: true))
        guard let people = SettingsSection.named("people") else { return XCTFail("no People section") }
        XCTAssertEqual(.section(people), settingsPlace(of: "people"))
        // A link to People on the kitchen tablet opens Household, without it.
        XCTAssertEqual(.group(.household), settingsPlace(of: "people", sharedScreen: true))
        // Every other group is shown on a shared screen as before.
        for group in SettingsGroup.allCases where group != .household {
            XCTAssertEqual(sections(of: group), sections(of: group, sharedScreen: true))
        }
        // And every other section still lands on itself there.
        for section in SettingsSection.all
        where !["people", "phone-calendars", "admin-on-phone"].contains(section.key) {
            XCTAssertEqual(.section(section), settingsPlace(of: section.key, sharedScreen: true))
        }
    }

    /// `theOldGroupKeyStillLands`
    func testTheOldGroupKeyStillLands() throws {
        XCTAssertEqual("household", SettingsGroup.household.key)
        XCTAssertEqual(.group(.household), settingsPlace(of: "group:rooms-and-devices"))
        XCTAssertEqual(.group(.household), settingsPlace(of: "group:household"))
        XCTAssertEqual(.group(.household), settingsPlace(of: "rooms-and-devices"))
        XCTAssertEqual(.group(.household), settingsPlace(of: "household"))
        XCTAssertEqual(.household, SettingsGroup.named("rooms-and-devices"))
        // A section's old key still wins over a group of the same name.
        XCTAssertEqual(.section(try XCTUnwrap(SettingsSection.named("voices"))), settingsPlace(of: "voice"))
        XCTAssertEqual("group:household", settingsPlace(of: "group:rooms-and-devices").key)
    }
}
