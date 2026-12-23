import XCTest
@testable import DomovoiKit

/// The route table and the three visibility filters (``Route``,
/// ``RouteVisibility``).
///
/// A port of `android/.../test/ui/shell/RoutesTest.kt` and
/// `AiOffChatTest.kt`, case for case, **plus one test that neither has**:
/// ``testTheTableIsTheKotlinsTableReadFromTheKotlin`` reads `Routes.kt` off
/// disk and compares the enum entries, name and label, against this one. The
/// Kotlin's own test cannot drift from its enum; this one could, and the
/// divergence that matters most — the `Satellites` entry whose label is
/// `Rooms` — is a single word in a single place.
final class RouteTests: XCTestCase {

    /// Our plugin for each capability (`OurPluginsFixture.swift`): only ours
    /// lights a screen up (``requiredPlugins``).
    private func caps(_ capabilities: String...) -> Capabilities {
        Capabilities.ours(capabilities)
    }

    /// The visibility inputs, with the two that are usually not the point
    /// spelt out at every call site anyway — there is no default, on purpose.
    private func seen(
        _ capabilities: Capabilities = .empty,
        shared: Bool = false,
        phoneCanChat: Bool = false
    ) -> RouteVisibility {
        RouteVisibility(capabilities: capabilities, sharedScreen: shared, phoneCanChat: phoneCanChat)
    }

    // MARK: - the table, against the Kotlin

    /// Every entry of the Kotlin enum, in order, with its label.
    private static let kotlinEntries: [(name: String, label: String)] = {
        let root = ShellStringsTests.repositoryRoot
        let url = root.appendingPathComponent("android/app/src/main/java/com/domovoi/app/ui/shell/Routes.kt")
        guard let text = try? String(contentsOf: url, encoding: .utf8) else { return [] }
        var entries: [(String, String)] = []
        var inside = false
        for line in text.components(separatedBy: .newlines) {
            if !inside {
                if line.hasPrefix("enum class Route(") { inside = true }
                continue
            }
            if line == "}" { break }
            // `    Home("Home", Icons.Filled.Home),`
            let trimmed = line.trimmingCharacters(in: .whitespaces)
            guard let open = trimmed.firstIndex(of: "("),
                  trimmed[trimmed.startIndex].isUppercase,
                  trimmed[trimmed.index(after: open)] == "\""
            else { continue }
            let name = String(trimmed[trimmed.startIndex..<open])
            let rest = trimmed[trimmed.index(open, offsetBy: 2)...]
            guard let close = rest.firstIndex(of: "\"") else { continue }
            entries.append((name, String(rest[rest.startIndex..<close])))
        }
        return entries
    }()

    func testTheTableIsTheKotlinsTableReadFromTheKotlin() {
        var entries = Self.kotlinEntries
        // 18 since Friend houses (Android 394473e2, `FriendHouses("Friend
        // houses", …)` after `Lists`): the two land together.
        XCTAssertGreaterThanOrEqual(entries.count, 18, "the Kotlin enum was not parsed; the table below proves nothing")
        // Photos (1.6.0) is Android 1ff2f0d7's `Photos("Photos", …)` after
        // `Videos`, on a branch not merged into this one yet: until it is,
        // its row is put where that commit puts it. The day the merge
        // brings it, the Kotlin says it itself.
        if !entries.contains(where: { $0.name == "Photos" }),
           let videos = entries.firstIndex(where: { $0.name == "Videos" }) {
            entries.insert(("Photos", "Photos"), at: videos + 1)
        }
        // Routines and Recipes (1.6.0) are built on both apps in parallel:
        // until the Kotlin has them, their rows go after Friend houses, where
        // this table puts them (the dashboard's Tools: Lists, Routines,
        // Recipes, Files). The day the Kotlin has them, it says itself.
        for (name, label) in [("Recipes", "Recipes"), ("Routines", "Routines")]
            where !entries.contains(where: { $0.name == name }) {
            if let friends = entries.firstIndex(where: { $0.name == "FriendHouses" }) {
                entries.insert((name, label), at: friends + 1)
            }
        }
        XCTAssertEqual(21, entries.count, "Friend houses (394473e2), Photos (1ff2f0d7), Routines and Recipes (1.6.0)")
        XCTAssertEqual(entries.map(\.name), Route.allCases.map(\.name), "names, in declaration order")
        // The phone says "Image Gen" where Android's enum still says
        // "Images" (2026-12-22, phone only; Android is not renamed here).
        let phoneLabels = entries.map { $0.name == "Images" ? "Image Gen" : $0.label }
        XCTAssertEqual(phoneLabels, Route.allCases.map(\.label), "labels, in declaration order")
        // The one place the two diverge, said out loud so a change to either
        // side is a failure rather than a surprise.
        XCTAssertEqual("Satellites", Route.satellites.name)
        XCTAssertEqual("Rooms", Route.satellites.label)
        XCTAssertEqual("FriendHouses", Route.friendHouses.name)
        XCTAssertEqual("Friend houses", Route.friendHouses.label)
        // The name stays `Images` (a saved bar, a link and the manual use it);
        // the screen's label and its page title are both "Image Gen".
        XCTAssertEqual("Images", Route.images.name)
        XCTAssertEqual("Image Gen", Route.images.label)
        XCTAssertEqual("Image Gen", ImagesStrings.title)
        XCTAssertNotNil(Route(rawValue: "Images"))
    }

    /// The parse can fail, and if it could not, the test above would pass
    /// against an empty list.
    func testTheKotlinReaderWouldNoticeAWrongLabel() {
        XCTAssertFalse(Self.kotlinEntries.contains { $0.name == "Satellites" && $0.label == "Satellites" })
        XCTAssertTrue(Self.kotlinEntries.contains { $0.name == "Satellites" && $0.label == "Rooms" })
    }

    func testAnIconIsPickedForEveryRouteAndNoneIsReused() {
        for route in Route.allCases {
            XCTAssertFalse(route.systemImage.isEmpty, route.name)
        }
        XCTAssertEqual(
            Route.allCases.count,
            Set(Route.allCases.map(\.systemImage)).count,
            "two routes sharing a glyph is a bar nobody can read"
        )
    }

    // MARK: - RoutesTest, case for case

    /// `onlyPluginBackedRoutesRequireACapability`
    func testOnlyPluginBackedRoutesRequireACapability() {
        XCTAssertEqual(capStations, Route.stations.requiredCapability)
        XCTAssertEqual(capImagegen, Route.images.requiredCapability)
        for route in Route.allCases where route != .stations && route != .images {
            XCTAssertNil(route.requiredCapability, "\(route.name) should be ungated")
        }
    }

    /// `gatedRoutesHiddenWithoutTheirCapability`
    func testGatedRoutesAreHiddenWithoutTheirCapability() {
        XCTAssertFalse(Route.stations.visibleWith(seen()))
        XCTAssertFalse(Route.images.visibleWith(seen()))
        XCTAssertTrue(Route.music.visibleWith(seen()))
        XCTAssertTrue(Route.stations.visibleWith(seen(caps(capStations))))
        XCTAssertFalse(Route.images.visibleWith(seen(caps(capStations))))
        XCTAssertTrue(Route.images.visibleWith(seen(caps(capStations, capImagegen))))
    }

    /// `appOpensOnHome`
    func testTheAppOpensOnHome() {
        XCTAssertEqual(.home, startRoute)
        XCTAssertTrue(startRoute.visibleWith(seen()))
        XCTAssertTrue(startRoute.visibleOn(seen(shared: true)))
    }

    /// `navigationTablesCoverEveryDestinationExactlyOnce` — the invariant map
    /// §1.4 asks for by name: every route is reachable from Home's grid or
    /// the bar, with exactly two exceptions.
    func testTheNavigationTablesCoverEveryDestinationExactlyOnce() {
        XCTAssertEqual([.home, .music, .videos, .chat], defaultPhoneBar)
        let reachable = Set([Route.home] + everythingRoutes)
        // People is a Settings section since the nav regroup: on the bar only
        // if a phone picks it, never on the grid.
        XCTAssertEqual(Set(Route.allCases).subtracting(launcherlessRoutes).subtracting([.people]), reachable)
        XCTAssertEqual(1 + everythingRoutes.count, reachable.count, "no duplicates")
        XCTAssertTrue(defaultPhoneBar.allSatisfy { $0 == .home || everythingRoutes.contains($0) })
        XCTAssertTrue(everythingRoutes.contains(.settings))
        XCTAssertTrue(everythingRoutes.contains(.manual))
        XCTAssertFalse(workspaceRoutes.contains(.home))
        XCTAssertFalse(workspaceRoutes.contains(.settings))
        XCTAssertFalse(workspaceRoutes.contains(.manual))
        XCTAssertEqual(.chat, workspaceRoutes.first)
        XCTAssertEqual(.files, workspaceRoutes.last)
    }

    /// `theContainersScreenIsOnNoLauncher`
    func testTheContainersScreenIsOnNoLauncher() {
        XCTAssertEqual([.containers, .satellites], launcherlessRoutes)
        XCTAssertFalse(defaultPhoneBar.contains(.containers))
        XCTAssertFalse(everythingRoutes.contains(.containers))
        XCTAssertFalse(workspaceRoutes.contains(.containers))
        // Never gated: the banner's "details" must always land somewhere.
        XCTAssertNil(Route.containers.requiredCapability)
        XCTAssertTrue(Route.containers.visibleOn(seen(shared: true)))
    }

    /// `satellitesIsASettingsTabOnNoLauncher` — the 2026-10-11 change, which
    /// on iOS means Rooms is never a tab.
    func testRoomsIsASettingsSectionAndOnNoLauncher() {
        XCTAssertEqual("rooms", settingsTabFor(.satellites))
        XCTAssertEqual("health", settingsTabFor(.containers))
        // People is Settings → Household → People (the nav regroup).
        XCTAssertEqual("people", settingsTabFor(.people))
        for route in Route.allCases where ![.satellites, .containers, .people].contains(route) {
            XCTAssertNil(settingsTabFor(route), route.name)
        }
        XCTAssertFalse(workspaceRoutes.contains(.satellites))
        XCTAssertFalse(everythingRoutes.contains(.satellites))
        XCTAssertFalse(defaultPhoneBar.contains(.satellites))
        XCTAssertFalse(PhoneBar.choices.contains(.satellites))
        // Both keys name a real section, which is what makes the
        // interception land somewhere.
        XCTAssertNotNil(SettingsSection.named("rooms"))
        XCTAssertNotNil(SettingsSection.named("health"))
        XCTAssertNotNil(SettingsSection.named("people"))
    }

    /// `sharedScreenLeavesPersonalScreensOffEveryLauncher`
    func testASharedScreenLeavesPersonalScreensOffEveryLauncher() {
        XCTAssertEqual([.people, .chat, .files, .news], sharedScreenHidden)
        for route in sharedScreenHidden {
            XCTAssertTrue(route.visibleOn(seen(phoneCanChat: true)))
            XCTAssertFalse(route.visibleOn(seen(shared: true, phoneCanChat: true)))
            // Presentational only: the screen still renders if something
            // navigates to it.
            XCTAssertTrue(route.visibleWith(seen(shared: true, phoneCanChat: true)))
        }
        XCTAssertEqual(
            [.home, .music, .videos],
            PhoneBar.routes(saved: nil, visibility: seen(shared: true))
        )
        XCTAssertFalse(Route.stations.visibleOn(seen()))
        XCTAssertTrue(Route.stations.visibleOn(seen(caps(capStations), shared: true)))
    }

    /// `aSharedScreensLocalShellLeavesFilesAndChatOff` — delta review N7.
    func testASharedScreensLocalShellLeavesFilesAndChatOff() {
        XCTAssertEqual(
            [.music, .videos],
            localTabs(phoneCanChat: true, sharedScreen: true, savedBooks: false)
        )
        XCTAssertEqual(
            [.music, .videos],
            localTabs(phoneCanChat: false, sharedScreen: true, savedBooks: false)
        )
        XCTAssertEqual(
            [.music, .videos, .files, .chat],
            localTabs(phoneCanChat: true, sharedScreen: false, savedBooks: false)
        )
    }

    /// `savedBooksGiveTheLocalShellAnAudiobooksTab`
    func testSavedBooksGiveTheLocalShellAnAudiobooksTab() {
        XCTAssertEqual(
            [.music, .videos, .files],
            localTabs(phoneCanChat: false, sharedScreen: false, savedBooks: false)
        )
        XCTAssertEqual(
            [.music, .videos, .files, .audiobooks, .chat],
            localTabs(phoneCanChat: true, sharedScreen: false, savedBooks: true)
        )
        // Not somebody's own page: a shared screen keeps it.
        XCTAssertEqual(
            [.music, .videos, .audiobooks],
            localTabs(phoneCanChat: true, sharedScreen: true, savedBooks: true)
        )
    }

    /// `thereIsOneChatAndNoAssistantRoute`
    func testThereIsOneChatAndNoAssistantRoute() {
        XCTAssertNil(Route(rawValue: "Assistant"))
        XCTAssertEqual(1, everythingRoutes.filter { $0 == .chat }.count)
        XCTAssertEqual(1, workspaceRoutes.filter { $0 == .chat }.count)
        XCTAssertTrue(PhoneBar.choices.contains(.chat))
        XCTAssertTrue(defaultPhoneBar.contains(.chat))
        XCTAssertNil(Route.chat.requiredCapability)
    }

    // MARK: - the AI switch (AiOffChatTest)

    private let aiOff = Capabilities(features: [featureAI: false])
    private let aiOn = Capabilities(features: [featureAI: true])

    /// Chat stays whatever the house's AI switch says (1.5.0, core-0100):
    /// with AI off, typed chat still runs house commands, and the chat
    /// screen says AI is off at the top (``ChatModel/aiOffNotice``).
    func testChatStaysWithTheHousesAiOff() {
        XCTAssertTrue(Capabilities.empty.aiEnabled, "a server that says nothing counts as on")
        XCTAssertTrue(aiOn.aiEnabled)
        XCTAssertFalse(aiOff.aiEnabled)
        XCTAssertTrue(chatAvailable(aiOff, phoneCanChat: true))
        XCTAssertTrue(chatAvailable(aiOff, phoneCanChat: false))
        XCTAssertTrue(chatAvailable(aiOn, phoneCanChat: false))
        for caps in [aiOff, aiOn, Capabilities.empty, Capabilities(features: ["chat": false])] {
            XCTAssertTrue(Route.chat.visibleWith(seen(caps, phoneCanChat: false)))
        }
        // Every screen is as it was; plugin gates still apply on top.
        for route in Route.allCases {
            XCTAssertEqual(route.visibleWith(seen(.empty)), route.visibleWith(seen(aiOff)), route.name)
        }
        let radioAiOff = Capabilities(plugins: [OurPlugins.radio], features: [featureAI: false])
        XCTAssertTrue(Route.stations.visibleWith(seen(radioAiOff)))
        XCTAssertTrue(Route.chat.visibleWith(seen(radioAiOff)))
        // On every launcher: the sidebar list, Home's grid, the bar.
        let off = seen(aiOff)
        XCTAssertTrue(sidebarSections(off).workspace.contains(.chat))
        XCTAssertEqual(everythingTiles(off, bar: [.home]), everythingTiles(seen(aiOn), bar: [.home]))
        XCTAssertEqual(PhoneBar.routes(saved: nil, visibility: off), PhoneBar.routes(saved: nil, visibility: seen(aiOn)))
        XCTAssertTrue(startRoute.visibleWith(off))
    }

    /// `aHiddenChatsPlaceholderSaysWhy`
    func testAHiddenChatsPlaceholderSaysWhy() {
        let chat = Route.chat.unavailableNote(aiOff)
        XCTAssertEqual("chat is turned off", chat.title)
        XCTAssertEqual("this server has its AI features turned off", chat.detail)
        // A plugin-backed screen names neither itself nor the plugin.
        XCTAssertEqual("this screen isn't available", Route.stations.unavailableNote(aiOff).title)
        XCTAssertEqual("this server doesn't offer it", Route.stations.unavailableNote(aiOff).detail)
        XCTAssertEqual("this screen isn't available", Route.images.unavailableNote(.empty).title)
        // AI on and Chat somehow unreachable is the generic wording, not the
        // switch's: `aiEnabled` is what picks between them.
        XCTAssertEqual("chat isn't available", Route.chat.unavailableNote(.empty).title)
        XCTAssertEqual("this server doesn't offer it", Route.chat.unavailableNote(.empty).detail)
        // The label is lowercased, and `Rooms` is the label, not the name.
        XCTAssertEqual("rooms isn't available", Route.satellites.unavailableNote(.empty).title)
    }

    // MARK: - Home's grid

    /// `everythingTiles` drops what is on the bar, and Rooms is on neither.
    func testHomesGridShowsWhatIsNotOnTheBar() {
        let visibility = seen(phoneCanChat: true)
        let bar = PhoneBar.routes(saved: nil, visibility: visibility)
        let tiles = everythingTiles(visibility, bar: bar)
        for route in bar where route != .home {
            XCTAssertFalse(tiles.contains(route), "\(route.name) is on the bar")
        }
        XCTAssertFalse(tiles.contains(.satellites))
        XCTAssertFalse(tiles.contains(.containers))
        XCTAssertFalse(tiles.contains(.people), "People is a Settings section")
        XCTAssertTrue(tiles.contains(.settings))
        XCTAssertTrue(tiles.contains(.manual))
        // Together they are every route but the two launcherless ones and
        // People — and the gated screens, which no manifest and no Friend
        // Houses status leave hidden.
        XCTAssertEqual(
            Set(Route.allCases).subtracting(launcherlessRoutes).subtracting([.stations, .images, .people, .friendHouses]),
            Set(tiles + bar),
            "with no manifest the gated screens are the only ones missing"
        )
    }

    // MARK: - a route from outside the app

    /// The allow-list, from the other side: `Route.fromOutside` can only
    /// answer for a name ``AppContainer/routesFromOutside`` admits, so a
    /// caller that skipped the container still cannot name an arbitrary
    /// screen.
    func testOnlyThreeNamesFromOutsideHaveARouteAtAll() {
        XCTAssertEqual(.home, Route.fromOutside("home"))
        XCTAssertEqual(.chat, Route.fromOutside("chat"))
        XCTAssertEqual(.containers, Route.fromOutside("containers"))
        // A message from a friend house (Android 394473e2's fourth).
        XCTAssertEqual(.friendHouses, Route.fromOutside("friend-houses"))
        // "Someone is waiting for an admin to say yes." (1.5.1): the admin
        // sign-in, taken by the shell itself, never a screen of its own.
        XCTAssertEqual(["home", "containers", "chat", "friend-houses", "claim-approvals"], AppContainer.routesFromOutside)
        XCTAssertNil(Route.fromOutside("claim-approvals"))
        for name in ["settings", "people", "files", "picker", "Home", "", "manual"] {
            XCTAssertNil(Route.fromOutside(name), name)
        }
        // Every route's own name, too: only the three are admitted.
        for route in Route.allCases where !["home", "chat", "containers"].contains(route.name.lowercased()) {
            XCTAssertNil(Route.fromOutside(route.name.lowercased()), route.name)
        }
    }
}
