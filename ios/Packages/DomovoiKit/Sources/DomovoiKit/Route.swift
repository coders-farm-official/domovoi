import Foundation

/// The route table: every destination the app has, what it is called, and
/// which of them a launcher offers.
///
/// A port of `android/.../ui/shell/Routes.kt` (map §1.2-§1.6), read on
/// 2026-10-29. The table is compiled in on both platforms; only *visibility*
/// is data-driven, from the server's capability manifest (design §8).
///
/// **The case order is the Kotlin's declaration order**, because
/// ``Route/allCases`` stands in for Kotlin's `Route.entries` in the
/// invariants ported from `RoutesTest`, and two of them compare whole lists.
///
/// The raw value is the Kotlin **enum name** — `"Home"`, `"Satellites"` —
/// which is what a saved phone bar stores and what a link names. It is not
/// what is drawn: see ``label``, which diverges for one route.
public enum Route: String, CaseIterable, Sendable {
    case home = "Home"
    case chat = "Chat"
    case music = "Music"
    case podcasts = "Podcasts"
    case audiobooks = "Audiobooks"
    case videos = "Videos"
    /// The household's photos (1.6.0, the web's `#photos`, Android 1ff2f0d7
    /// `Route.Photos`): photos only (videos are on ``videos``), the timeline,
    /// albums, the folders in Pictures and, while faces are on and not on a
    /// shared screen, the People tab, the Faces page of old
    /// (`Domovoi/Photos/`). There is no Faces route: a saved bar naming one
    /// drops it (``PhoneBar/decode(_:)``). Core, so ungated.
    case photos = "Photos"
    case images = "Images"
    case news = "News"
    /// Not on the sidebar or Home's grid since the nav regroup: navigating
    /// here opens Settings → Household → People (``settingsTabFor(_:)``), as
    /// the web's old `#people` does. Still a bar choice
    /// (``PhoneBar/choices``), so a bar saved with it keeps its tab
    /// (`Routes.kt:56-60`).
    case people = "People"
    /// Not a screen of its own since 2026-10-11: navigating here opens
    /// Settings on its Rooms section (``settingsTabFor(_:)``). The route
    /// survives as the name a link uses.
    case satellites = "Satellites"
    case calendar = "Calendar"
    /// The household's lists — To-do, Shopping and any it names — the web's
    /// `#lists` (`Routes.kt:69-72`, Android 3a3b6422). Household data like
    /// Calendar's, so a workspace screen only: never a local tab
    /// (``localTabs(phoneCanChat:sharedScreen:savedBooks:)``).
    case lists = "Lists"
    /// Friend Houses, "Message and share lists with friends’
    /// houses, house to house": the house inbox, the friends and the shared lists
    /// (`Routes.kt` `FriendHouses`, Android 394473e2). Household data like
    /// Lists, so a workspace screen only. Off by default on the server: on no
    /// launcher, and not rendered, unless `GET /api/friend-houses` says it
    /// is on there (``Capabilities/friendHouses``, ``FriendHousesGate``).
    case friendHouses = "FriendHouses"
    /// Routines (1.6.0, the web's `#routines`): the list, Run now and each
    /// one's log; making and changing them stays on the dashboard. Tools,
    /// beside Lists. Core, so ungated.
    case routines = "Routines"
    /// Recipes (1.6.0, the web's `#recipes`): the dashboard's page for now,
    /// which this screen opens. Tools.
    case recipes = "Recipes"
    case stations = "Stations"
    case files = "Files"
    case settings = "Settings"
    case manual = "Manual"
    /// The container guard's details, part of Settings → Health since
    /// 2026-10-21. On no launcher.
    case containers = "Containers"

    /// The Kotlin enum name: what a saved bar stores and a link names.
    public var name: String { rawValue }

    /// What is drawn. **The name and the label diverge for `satellites`**,
    /// which a person sees as `Rooms` (`Routes.kt:55`), and for
    /// `friendHouses`, which is `Friend houses` (sentence case, as the
    /// Kotlin's label).
    public var label: String {
        switch self {
        case .satellites: return "Rooms"
        case .friendHouses: return "Friend houses"
        // The image generation plugin's screen is "Image Gen" on the
        // phone (2026-12-22). The raw value stays `Images`: that is the
        // name a saved bar, a link and the manual store.
        case .images: return "Image Gen"
        default: return rawValue
        }
    }

    /// The SF Symbol drawn for this route.
    ///
    /// **This is a choice, not a transcription.** Android's `icon` is a
    /// Material icon (`Routes.kt:41-68`) and there is no mapping from those
    /// names to SF Symbols, so each one here is the nearest symbol Apple
    /// ships, picked against the Material glyph: `CellTower` →
    /// `dot.radiowaves.left.and.right`, `Radio` →
    /// `antenna.radiowaves.left.and.right`, `Image` (the generation screen) →
    /// `wand.and.stars`, `HelpOutline` → `questionmark.circle`.
    ///
    /// A name that does not exist draws **nothing at all** rather than
    /// failing, and nothing in this package can see that. The report lists it
    /// as a Simulator check.
    public var systemImage: String {
        switch self {
        case .home: return "house.fill"
        case .chat: return "bubble.left.fill"
        case .music: return "music.note"
        case .podcasts: return "mic.fill"
        case .audiobooks: return "book.fill"
        case .videos: return "film.fill"
        // Android's `PhotoLibrary`.
        case .photos: return "photo.on.rectangle"
        case .images: return "wand.and.stars"
        case .news: return "newspaper.fill"
        case .people: return "person.2.fill"
        case .satellites: return "dot.radiowaves.left.and.right"
        case .calendar: return "calendar"
        case .lists: return "checklist"
        // Android's `HolidayVillage` (two houses); the nearest Apple ships.
        case .friendHouses: return "house.and.flag.fill"
        // The dashboard's `workflow` and `chef-hat`; the nearest Apple ships.
        case .routines: return "point.3.filled.connected.trianglepath.dotted"
        case .recipes: return "fork.knife"
        case .stations: return "antenna.radiowaves.left.and.right"
        case .files: return "folder.fill"
        case .settings: return "gearshape.fill"
        case .manual: return "questionmark.circle"
        case .containers: return "shield.fill"
        }
    }

    /// The capability this route needs before it renders; nil = always.
    /// Only the two plugin-backed screens are gated (`Routes.kt:74-80`), and
    /// only **our** plugin's declaration counts (``Capabilities/has(_:)``,
    /// ``requiredPlugins``) — a third-party plugin declaring `stations` does
    /// not light up Stations.
    public var requiredCapability: String? {
        switch self {
        case .stations: return capStations
        case .images: return capImagegen
        default: return nil
        }
    }
}

/// Where the app opens, and where it lands when a route stops existing.
public let startRoute: Route = .home

/// Routes no launcher offers — not the phone bar, not the sidebar, not
/// Home's grid (`Routes.kt:126`).
public let launcherlessRoutes: Set<Route> = [.containers, .satellites]

/// Pages a shared screen (the kitchen tablet) leaves off every launcher
/// (`Routes.kt:115`), the web's `SHARED_SCREEN_HIDDEN`.
///
/// **Presentational only**, on both platforms: the screens still render if
/// something navigates to them, and the device still holds the household
/// token. ``ShellStrings/sharedScreenNote`` is what a person is told.
public let sharedScreenHidden: Set<Route> = [.people, .chat, .files, .news]

/// The web sidebar's "workspace" section, in its default order: Chat, then
/// Media's members (the radio plugin's Stations and the image plugin's Images
/// after the core five), then Tools' (`Routes.kt:160`, the nav regroup). This
/// order is each route's sort position in ``navTree(_:override:defaults:pluginGroups:)``.
/// Home, Settings and the manual are deliberately out of it, and so is People:
/// it is a Settings section.
public let workspaceRoutes: [Route] = [
    .chat,
    .music, .podcasts, .audiobooks, .videos, .photos, .stations, .images,
    .news, .calendar, .lists, .friendHouses, .routines, .recipes, .files,
]

/// The phone bar's default, left to right: home · music · videos · chat
/// (`Routes.kt:150`, and the owner's decision of 2026-10 that the bar is these
/// four and is customisable).
public let defaultPhoneBar: [Route] = [.home, .music, .videos, .chat]

/// Every destination Home's "everything" grid may hold — the compact
/// width's "more" — in the sidebar's grouped order, then Settings and the
/// manual, which are never on the bar (`Routes.kt:369`). People is not here:
/// it is a Settings section.
public let everythingRoutes: [Route] = workspaceRoutes + [.settings, .manual]

/// Routes that are really a Settings section, by that section's key
/// (`Routes.kt:142-151`).
///
/// `navigate(.satellites)` therefore opens **Settings**, on its Rooms
/// section — it does not push a Rooms screen. This is the
/// "Satellites moved into Settings" change of 2026-10-11, and on iOS it
/// means Rooms is a row inside Settings and never a tab. People joined it in
/// the nav regroup: a People tab saved on the bar, or a link naming People,
/// opens Settings → Household → People.
public func settingsTabFor(_ route: Route) -> String? {
    switch route {
    case .satellites: return "rooms"
    case .containers: return "health"
    case .people: return "people"
    default: return nil
    }
}

// MARK: - visibility (map §1.6)

/// Everything the three visibility filters need, in one value.
///
/// Android reads the third from a **mutable global** that its tests
/// overwrite (`internal var onDeviceAssistant`, `Routes.kt:86`). That is not
/// portable: a `var` at file scope is not `Sendable` under strict
/// concurrency, and a global a test mutates is a global production code can
/// mutate. It is a parameter here, with **no default**, so a caller cannot
/// forget which answer it is asking about — the same reasoning as part 2's
/// non-optional ``DomovoiClient/gate``.
public struct RouteVisibility: Equatable, Sendable {
    /// What the connected server says it can do; ``Capabilities/empty`` when
    /// there is no manifest, which hides both gated screens.
    public let capabilities: Capabilities

    /// Whether this install is a shared screen (the device-registration
    /// reply; ``DeviceRegistry/isSharedScreen(answer:paired:)``). **Until the
    /// server answers, a paired install is treated as shared.**
    public let sharedScreen: Bool

    /// Whether this phone can start a chat on itself: Android's
    /// `AssistantSupport.phoneCanChat`.
    ///
    /// **There is no on-device engine on iOS yet** (the assistant is a later
    /// milestone), so the app passes `false` today and Chat follows the
    /// server's AI switch alone. When the engine lands, this is the one input
    /// that changes.
    public let phoneCanChat: Bool

    public init(capabilities: Capabilities, sharedScreen: Bool, phoneCanChat: Bool) {
        self.capabilities = capabilities
        self.sharedScreen = sharedScreen
        self.phoneCanChat = phoneCanChat
    }
}

/// Whether Chat is offered at all: at least one place can start a chat
/// (`Routes.kt:95`).
///
/// **The house always can (1.5.0, core-0100/0103):** with its AI turned
/// off, typed chat still runs house commands (timers, music,
/// announcements), says that AI is off at the top of every chat, and
/// refuses only what needs the model, with a sentence of its own. So Chat
/// stays on every launcher whatever the switch says; the switch decides
/// what the chat screen offers (``ChatModel/aiOffNotice``), not whether
/// there is one. The arguments stay for the phone's own place.
public func chatAvailable(_ capabilities: Capabilities, phoneCanChat: Bool) -> Bool {
    true
}

public extension Route {

    /// The capability manifest allows this route, and Chat has somewhere to
    /// chat (`Routes.kt:100`).
    ///
    /// This is the filter the **open route** is checked against: a route that
    /// loses its capability while you are on it sends the shell home
    /// (``NavigationState/capabilitiesChanged(_:)``). The shared-screen
    /// filter is deliberately *not* part of it — that one is presentational,
    /// and a shared screen that is handed People by a link still draws it.
    func visibleWith(_ visibility: RouteVisibility) -> Bool {
        if let needed = requiredCapability, !visibility.capabilities.has(needed) { return false }
        if self == .chat, !chatAvailable(visibility.capabilities, phoneCanChat: visibility.phoneCanChat) {
            return false
        }
        // Friend houses needs the server to say it is on
        // (``Capabilities/friendHouses``). Not in ``sharedScreenHidden``:
        // one inbox for the whole house, not one person's.
        if self == .friendHouses, !visibility.capabilities.friendHouses { return false }
        return true
    }

    /// Whether a **launcher** should offer this route: the capability
    /// manifest allows it and, on a shared screen, it is not somebody's own
    /// page (`Routes.kt:119`).
    func visibleOn(_ visibility: RouteVisibility) -> Bool {
        visibleWith(visibility) && !(visibility.sharedScreen && sharedScreenHidden.contains(self))
    }

    /// Why a route a link reached is not shown, when it is not
    /// (``ShellStrings/unavailableNote(label:isChat:aiEnabled:needsCapability:)``).
    /// A plugin-backed screen's note names neither the screen nor the plugin.
    func unavailableNote(_ capabilities: Capabilities) -> (title: String, detail: String) {
        ShellStrings.unavailableNote(
            label: label,
            isChat: self == .chat,
            aiEnabled: capabilities.aiEnabled,
            needsCapability: requiredCapability != nil
        )
    }
}

/// Home's "everything" grid: every screen that is not on this phone's bar,
/// that this server allows, and — on a shared screen — that is not somebody's
/// own (`ui/screens/home/HomeModels.kt:703`).
///
/// Satellites, Containers and People are not here: they are Settings
/// sections. ``tileRuns(_:)`` puts the tiles under the sidebar's headings.
public func everythingTiles(_ visibility: RouteVisibility, bar: [Route]) -> [Route] {
    everythingRoutes.filter { !bar.contains($0) && $0.visibleOn(visibility) }
}

/// The local shell's tabs, left to right: the phone's own music, videos and
/// files, the saved audiobooks once there are any, and Chat where this
/// install has the engine (`Routes.kt:183`).
///
/// A shared screen leaves off what the workspace's launchers leave off
/// (delta review N7): its own files and the chats kept on it.
public func localTabs(
    phoneCanChat: Bool,
    sharedScreen: Bool,
    savedBooks: Bool
) -> [Route] {
    var tabs: [Route] = [.music, .videos, .files]
    if savedBooks { tabs.append(.audiobooks) }
    if phoneCanChat { tabs.append(.chat) }
    return tabs.filter { !(sharedScreen && sharedScreenHidden.contains($0)) }
}

// MARK: - a route asked for from outside the app (map §1.5)

public extension Route {

    /// The route a name from outside the UI stands for — a notification tap,
    /// a deep link — or nil.
    ///
    /// The names are Android's (`MainActivity.kt:151`, `"home"`,
    /// `CONTAINERS_ROUTE`, `CHAT_ROUTE`) and the allow-list is
    /// ``AppContainer/routesFromOutside``: **a name outside it has no route
    /// here at all**, so even a caller that bypasses the container cannot
    /// name an arbitrary screen.
    static func fromOutside(_ name: String) -> Route? {
        guard AppContainer.routesFromOutside.contains(name) else { return nil }
        switch name {
        case "home": return .home
        case "chat": return .chat
        case "containers": return .containers
        case FriendHousesGate.route: return .friendHouses
        default: return nil
        }
    }
}
