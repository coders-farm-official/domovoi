import Foundation
import Synchronization

// ===========================================================================
// Private chats (1.5.0, design-notes PRIVATE-CHATS.md §2.5–§2.7;
// docs/SECURITY_PRIVACY.md "Private chats"). `ChatPrivacy.kt`, rule for rule.
// ===========================================================================
//
// A home-server chat is private to the phone or browser that started it
// unless it is shared with the household. The server decides who sees what,
// by this phone's device key (``DeviceKeyStore``), and says so in every
// thread's access fields; the app shows what those say and hides what they
// deny. The words are §2.5's, as written (the dashboard's `chat.jsx` uses the
// same ones).

public enum ChatPrivacyStrings {
    /// A new chat's chip and header.
    public static let privateLine = "Private · only this device and the house's admins can see it"
    /// The switch, and its helper line.
    public static let shareSwitch = "Share with household"
    public static let shareHelp = "Everyone's phones and browsers in the house can read and add to it."
    /// Turning sharing off asks first.
    public static let unshareAsk =
        "Stop sharing? Other phones and browsers won't see this chat any more, including anything they wrote in it."
    public static let unshareTitle = "stop sharing"
    public static let unshareConfirm = "stop sharing"
    /// A shared chat's chip.
    public static let sharedLine = "Shared with the household"
    /// On a shared screen: no switch, and this chip.
    public static let sharedScreenLine = "Shared · chats on this screen are shared with the household"
    /// The admin's list filter.
    public static let scopeMine = "My chats"
    public static let scopeAll = "All chats in the house"
    /// Where the filter is when this phone is not signed in as admin: say why
    /// it isn't there, and where to get it.
    public static let scopeSignedOutLine = "Signing in as admin shows all chats in the house."
    public static let scopeSignIn = "Sign in as admin"
    /// Phones only, once: the fully private place, where this build has one.
    public static let trulyPrivateNote = "Want it truly private? Chat with Domovoi on this phone: it never leaves the phone."
    /// Save to Documents from a private chat asks first.
    public static let savePrivateAsk = "Saves a copy to Documents, where the household can see it."
    public static let savePrivateTitle = "save to Documents"
    public static let savePrivateConfirm = "save"
    /// An open chat the server stopped showing this phone: said, and closed.
    public static let goneLine = "This chat isn't shared with this device any more."
    /// The switch's toasts (the dashboard's).
    public static let sharedToast = "shared with the household"
    public static let unsharedToast = "private to this device again"

    // Chats follow the person (V133, owner decision 2026-12-28). The dashboard's
    // words (`chat.jsx`), used only for a chat whose thread says `follows`.

    /// A followed chat's line for the person it follows.
    public static let followsLine = "Private · only you and the house's admins can see it"
    /// The same chat read by an admin who isn't its person.
    public static let followsAdminLine = "Private · only its owner and the house's admins can see it"
    /// Stopping the sharing of a followed chat.
    public static let unshareFollowsAsk =
        "Stop sharing? Other people's phones and browsers won't see this chat any more, including anything they wrote in it."
    /// The toast after it.
    public static let unsharedFollowsToast = "private again"

    /// Under the chat list, signed in and confirmed.
    public static func followOn(_ name: String) -> String {
        "New chats you type while signed in as \(name) also show on \(name)'s other confirmed phones "
            + "and browsers. Older chats, chats made by voice and chats made without signing in stay where "
            + "they are."
    }

    /// Under the chat list, signed in and not confirmed: the way back, with
    /// this app's own button names (``ListeningStrings``: "not me", "this is me").
    public static func followOff(_ name: String) -> String {
        let notMe = "\u{201C}\(ListeningStrings.notMe)\u{201D}"
        let thisIsMe = "\u{201C}\(ListeningStrings.thisIsMe)\u{201D}"
        var text = "This phone doesn't show \(name)'s chats from other devices. To change that, "
        text += "ask \(name)'s devices again. On \(name)'s page under People that is \(notMe) "
        text += "(press \(thisIsMe) first if it is the only button), then \(thisIsMe), "
        text += "and a yes from a phone or browser that shows these chats. "
        text += "If none does, an admin can set this phone to nobody, then to \(name), "
        text += "in Settings → Phones & browsers."
        return text
    }

    /// An admin reading another device's private chat.
    public static func adminBanner(_ deviceName: String?) -> String {
        let name = deviceName?.trimmingCharacters(in: .whitespacesAndNewlines)
        let who = (name?.isEmpty == false ? name : nil) ?? "another device"
        return "You're reading \(who)'s private chat as an admin. You can share it or delete it, not write in it."
    }

    /// Delete: a private chat says only that it can't be undone; a shared one
    /// (and an older server's, which is the household's) says it goes for
    /// everyone; another device's shared chat has no delete at all.
    public static func deleteText(_ title: String, shared: Bool?) -> String {
        shared == false
            ? "Delete \"\(title)\"? This can't be undone."
            : ChatStrings.deleteText(title)
    }
}

/// The 409s a create (or an unshare) answers with a `code`.
public enum ChatRefusal: Equatable, Sendable {
    case sharedScreen
    case keyMissing

    public static func of(_ error: DomovoiError) -> ChatRefusal? {
        guard let failure = error.failure, failure.status == 409 else { return nil }
        switch ChatPrivacyRules.code(of: failure.body) {
        case "shared_screen": return .sharedScreen
        case "device_key_missing": return .keyMissing
        default: return nil
        }
    }
}

public enum ChatPrivacyRules {

    /// The switch shows only to the owner or an admin, never on a shared screen.
    public static func showsShareSwitch(_ thread: ChatThread, sharedScreen: Bool) -> Bool {
        !sharedScreen && thread.canShare == true
    }

    /// The chip for an open chat whose server sent the access fields.
    /// `follows`: the chat is listed wherever its person is signed in
    /// (``ChatThread/follows``, only where ``follows(_:houseHas:)`` said so);
    /// `mine` then tells its person from an admin reading it.
    public static func line(shared: Bool, sharedScreen: Bool, follows: Bool = false, mine: Bool = false) -> String {
        if sharedScreen { return ChatPrivacyStrings.sharedScreenLine }
        if shared { return ChatPrivacyStrings.sharedLine }
        guard follows else { return ChatPrivacyStrings.privateLine }
        return mine ? ChatPrivacyStrings.followsLine : ChatPrivacyStrings.followsAdminLine
    }

    /// Whether the new "follows" wording applies to `thread`: the server's
    /// own field says it follows. That field is the authority, so the house
    /// flag plays no part here (it gates only the list note,
    /// ``followNote(houseHas:owner:sharedScreen:keyPending:hasDeviceKey:setupComplete:)``).
    public static func follows(_ thread: ChatThread?) -> Bool {
        thread?.follows == true
    }

    /// The note under the chat list: whether the signed-in person's chats
    /// follow them here. Nil when there is nothing to say, or nothing the
    /// phone could do about it: the house doesn't do this, nobody is signed
    /// in, this is a shared screen, the house isn't set up yet
    /// (`setup_complete == false`, as the dashboard hides it), this phone holds
    /// no device key (it can't be confirmed without one), or the key is still
    /// waiting for a yes (that has its own card).
    public static func followNote(
        houseHas: Bool?, owner: DeviceOwner?, sharedScreen: Bool, keyPending: Bool,
        hasDeviceKey: Bool = true, setupComplete: Bool? = nil
    ) -> String? {
        guard hasDeviceKey, setupComplete != false else { return nil }
        guard let owner, !sharedScreen, !owner.name.isEmpty else { return nil }
        guard let confirmed = owner.chatsFollow, houseHas != false else { return nil }
        if confirmed { return ChatPrivacyStrings.followOn(owner.name) }
        return keyPending ? nil : ChatPrivacyStrings.followOff(owner.name)
    }

    /// The stop-sharing question and its toast, for a followed chat or not.
    public static func unshareAsk(follows: Bool) -> String {
        follows ? ChatPrivacyStrings.unshareFollowsAsk : ChatPrivacyStrings.unshareAsk
    }

    public static func unsharedToast(follows: Bool) -> String {
        follows ? ChatPrivacyStrings.unsharedFollowsToast : ChatPrivacyStrings.unsharedToast
    }

    /// A new chat's chip before it exists on the server: private by default
    /// when this phone holds a key (`shareNew` when the switch was turned on
    /// first), always shared on a shared screen, and "Shared with the
    /// household" without a key: the house makes a keyless phone's chat the
    /// household's (deliberately), and the line says so every time, not
    /// only until the place chip has been seen once.
    public static func newChatLine(hasKey: Bool, sharedScreen: Bool, shareNew: Bool) -> String? {
        if sharedScreen { return ChatPrivacyStrings.sharedScreenLine }
        guard hasKey else { return ChatPrivacyStrings.sharedLine }
        return shareNew ? ChatPrivacyStrings.sharedLine : ChatPrivacyStrings.privateLine
    }

    /// `POST /api/chat/threads`'s body. With a key, `shared` says what the
    /// chip says, so a private chat the server can't keep private fails
    /// loudly (409) instead of being made shared by surprise; on a shared
    /// screen it is shared; without a key the server's default stands.
    public static func createBody(hasKey: Bool, sharedScreen: Bool, shareNew: Bool) -> Data {
        if sharedScreen { return Data(#"{"shared":true}"#.utf8) }
        if hasKey { return Data((shareNew ? #"{"shared":true}"# : #"{"shared":false}"#).utf8) }
        return Data("{}".utf8)
    }

    /// `{"shared": …}` for `PATCH /threads/{id}`.
    public static func shareBody(_ shared: Bool) -> Data {
        Data((shared ? #"{"shared":true}"# : #"{"shared":false}"#).utf8)
    }

    /// The thread is not there for this phone: a 404 whose body is the
    /// server's "thread not found" (byte-identical for a missing chat and
    /// one this phone can't see). A child route's own 404 is not this.
    public static func isGone(status: Int, body: String?) -> Bool {
        status == 404 && jsonDetail(of: body) == "thread not found"
    }

    public static func isGone(_ error: DomovoiError) -> Bool {
        guard let failure = error.failure else { return false }
        return isGone(status: failure.status, body: failure.body)
    }

    static func code(of body: String?) -> String? {
        guard let body, let data = body.data(using: .utf8),
              let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
        else { return nil }
        return object["code"] as? String
    }

    /// The thread list's path: the chats or the archived ones, and an admin's
    /// "All chats in the house" (`scope=all`).
    public static func threadsPath(archived: Bool, all: Bool) -> String {
        var query: [String] = []
        if archived { query.append("archived=true") }
        if all { query.append("scope=all") }
        return "\(ChatPath.base)/threads" + (query.isEmpty ? "" : "?" + query.joined(separator: "&"))
    }

    /// Whether to offer the admin's "My chats" / "All chats in the house":
    /// while this phone is signed in as an admin, as the dashboard shows it
    /// to a signed-in admin (chat.jsx `admin &&`). CH-08 (1.6.0): the old
    /// guess from the server's answers was never true, because the phone
    /// never sent its admin session and the server sends `owner_name` to
    /// admins only (``ChatCaller``).
    public static func offersScope(adminSignedIn: Bool) -> Bool { adminSignedIn }

    /// The room (points of height the conversation is given, measured from
    /// the layout, so the keyboard and the safe areas are already out of it)
    /// below which the privacy band steps aside, and the room it needs to
    /// come back. The gap is the hysteresis: a keyboard opening and closing
    /// on a small phone (a 13 mini sits near the line) must not flip the band
    /// back and forth.
    public static let bandHideBelow: Double = 360
    public static let bandShowFrom: Double = 420

    /// Whether the privacy band is drawn, given the conversation's measured
    /// room and whether it was drawn a moment ago. 0 is "not measured yet":
    /// drawn.
    public static func showsBand(room: Double, wasShown: Bool) -> Bool {
        if room <= 0 { return true }
        return wasShown ? room >= bandHideBelow : room >= bandShowFrom
    }

    /// Below this much room the pinned header goes into the scroll instead,
    /// so the composer always stays on screen (a short phone in landscape,
    /// keyboard up). It is pinned again only from ``headerPinsFrom``, so a
    /// rotation or a keyboard animation near the line doesn't flip it.
    public static let headerScrollsBelow: Double = 300
    public static let headerPinsFrom: Double = 340

    public static func headerScrolls(room: Double, wasScrolling: Bool = false) -> Bool {
        if room <= 0 { return false }
        return wasScrolling ? room < headerPinsFrom : room < headerScrollsBelow
    }

    /// Whether the list says that signing in as admin shows every chat in
    /// the house, in the place the filter is: at home, with no admin session.
    /// (Android draws nothing there; the iPhone said nothing too, and the
    /// switch simply vanished after a restart: 2026-12-28, finding 8.)
    public static func offersScopeSignIn(adminSignedIn: Bool, onAway: Bool) -> Bool {
        !adminSignedIn && !onAway
    }

    /// Whether the list asks for every chat in the house: only an admin may
    /// (the server answers 403 `admin_required` otherwise), so a filter left
    /// on "All chats" after signing out reads "My chats".
    public static func listAll(adminSignedIn: Bool, wantAll: Bool) -> Bool { adminSignedIn && wantAll }
}

/// Whether the first-use note ("Want it truly private?…") was shown on this
/// phone. Once, ever. `UserDefaults` in the app; a box in a test.
public final class ChatPrivateNoteBook: Sendable {
    public static let key = "domovoi.chat.privateNoteSeen"

    private let place: any SavedState
    private let seenNow: Mutex<Bool>

    public init(place: any SavedState = SavedStateBox()) {
        self.place = place
        self.seenNow = Mutex(place.read() != nil)
    }

    public static func forApp() -> ChatPrivateNoteBook {
        ChatPrivateNoteBook(place: UserDefaultsSavedState(key: key))
    }

    public var seen: Bool { seenNow.withLock { $0 } }

    public func markSeen() {
        let first = seenNow.withLock { s -> Bool in
            defer { s = true }
            return !s
        }
        if first { place.write(Data("1".utf8)) }
    }
}

/// A thread list's scope, readable from the `@Sendable` fetch closures.
final class ChatScopeBox: Sendable {
    private let all = Mutex(false)
    var showingAll: Bool {
        get { all.withLock { $0 } }
        set { all.withLock { $0 = newValue } }
    }
}
