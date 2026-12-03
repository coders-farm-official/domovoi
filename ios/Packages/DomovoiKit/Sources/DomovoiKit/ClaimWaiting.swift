import Foundation

// ===========================================================================
// Claim approval, 1.5.1 (wf/claim-notify; owner decisions 2026-12-02): the
// phone's half of what the web added after the owner's "Someone new" test
// went unseen (his admin sign-in had lapsed).
//
//  - "Someone is waiting for an admin to say yes." when no admin is signed
//    in here (`GET /api/claim-requests/waiting`: a count and a time, never
//    who), with "sign in"; dismissed until `latest_at` changes.
//  - An admin phone's notification, ONCE per `latest_at`, kept across
//    launches per server, withdrawn when nobody waits. The iPhone has no
//    background check (ios/README.md), so it is read while the app runs:
//    at start, on the socket's `claim_request`, and once a minute while
//    someone waits.
//  - The asker's poll slows down (a "Someone new" ask waits days).
//  - Whose phone this is, under Settings' title (the web's SidebarFooter).
//
// Every rule is a pure function here, tested in the package; ``ClaimModel``
// wires them.
// ===========================================================================

/// What `GET /api/claim-requests/waiting` said, for the house it was read
/// from.
public struct ClaimWaiting: Equatable, Sendable {
    /// How many waiting asks only an admin can say yes to (this phone's own
    /// never count).
    public let count: Int
    /// When the newest was made, as the house wrote it (nil with none).
    public let latestAt: String?
    /// The house (normalized).
    public let server: String

    public init(count: Int, latestAt: String?, server: String) {
        self.count = count
        self.latestAt = latestAt
        self.server = server
    }

    /// The answer's body; nil when it isn't one.
    public static func decode(_ data: Data, server: String) -> ClaimWaiting? {
        guard let object = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
              let count = ClaimEvents.int(object["admin_waiting"]) else { return nil }
        return ClaimWaiting(count: max(0, count), latestAt: object["latest_at"] as? String,
                            server: ServerCredentials.normalize(server))
    }
}

/// The rules, as decisions.
public enum ClaimWaitingRules {

    /// How often a waiting count is read again while it is above 0: an ask
    /// can run out with no frame on the socket.
    public static let reread: Duration = .seconds(60)

    /// The asker's poll: every 3 s for the first 2 minutes, every 30 s until
    /// 30 minutes, then every 60 s (the web's `claimPollDelay`). The first
    /// step is `first` (a test shortens it).
    public static func pollDelay(
        waited: TimeInterval, first: Duration = .seconds(3), slow: Duration = .seconds(30),
        slowest: Duration = .seconds(60)
    ) -> Duration {
        if waited < 2 * 60 { return first }
        if waited < 30 * 60 { return slow }
        return slowest
    }

    /// Whether this phone is an admin phone for `server`: never a shared
    /// screen or a room; otherwise one that is signed in as admin there now,
    /// keeps today's grant for it (behind Face ID), or signed in there and
    /// has not signed out since (``ClaimWaitingBook/isAdminPhone(server:)``:
    /// the hour's session lapses by itself, which is not a sign-out).
    public static func isAdminPhone(
        state: AdminSession.State, server: String, signedInHereBefore: Bool, sharedScreen: Bool, roomMode: Bool
    ) -> Bool {
        if sharedScreen || roomMode { return false }
        let here = ServerCredentials.normalize(server)
        switch state {
        case .signedIn(let at, _, _), .kept(let at, _):
            if ServerCredentials.normalize(at) == here { return true }
        case .signedOut:
            break
        }
        return signedInHereBefore
    }

    /// Whether to notify: an admin phone, someone waits, and the newest ask
    /// is later than the one last notified. Never twice for one `latest_at`,
    /// and never for an older one (a newer ask cancelled brings an older
    /// `latest_at` back).
    public static func shouldNotify(count: Int, latestAt: String?, lastNotified: String?, adminPhone: Bool) -> Bool {
        guard adminPhone, count > 0, let latestAt, !latestAt.isEmpty else { return false }
        guard let lastNotified else { return true }
        if latestAt == lastNotified { return false }
        if let now = instant(latestAt), let then = instant(lastNotified) { return now > then }
        return true
    }

    /// A server timestamp as seconds since 1970, its fraction included
    /// (``claimDate(_:)`` drops it, and two asks may share a second).
    public static func instant(_ iso: String) -> Double? {
        guard let whole = claimDate(iso) else { return nil }
        var fraction = 0.0
        if let range = iso.range(of: #"\.\d+"#, options: .regularExpression) {
            fraction = Double("0" + iso[range]) ?? 0
        }
        return whole.timeIntervalSince1970 + fraction
    }

    /// Whether the in-app line shows: someone waits, nobody is signed in as
    /// admin here now, the phone can sign in (not a shared screen, not a
    /// room), and "Dismiss" was not said to this `latest_at`.
    public static func hintShows(
        count: Int, latestAt: String?, dismissed: String?, adminLive: Bool, sharedScreen: Bool, roomMode: Bool
    ) -> Bool {
        guard count > 0, !adminLive, !sharedScreen, !roomMode else { return false }
        return dismissed == nil || dismissed != (latestAt ?? "")
    }
}

/// Kept on this phone per server: the `latest_at` last notified, the one
/// "Dismiss" was said to, and whether it signed in as admin there and has
/// not signed out. Times and a flag only. The app keeps it in
/// `UserDefaults`; a test in a box.
public final class ClaimWaitingBook: Sendable {
    public static let key = "domovoi.claims.waiting"

    struct Entry: Codable, Equatable {
        var notified: String?
        var dismissed: String?
        var admin: Bool?
    }

    private let place: any SavedState

    public init(place: any SavedState = SavedStateBox()) {
        self.place = place
    }

    private func all() -> [String: Entry] {
        place.read().flatMap { try? JSONDecoder().decode([String: Entry].self, from: $0) } ?? [:]
    }

    private func change(_ server: String, _ body: (inout Entry) -> Void) {
        var value = all()
        let key = ServerCredentials.normalize(server)
        var entry = value[key] ?? Entry()
        body(&entry)
        value[key] = entry == Entry() ? nil : entry
        if let blob = try? JSONEncoder().encode(value) { place.write(blob) }
    }

    private func entry(_ server: String) -> Entry? { all()[ServerCredentials.normalize(server)] }

    public func lastNotified(server: String) -> String? { entry(server)?.notified }
    public func setNotified(_ latestAt: String, server: String) { change(server) { $0.notified = latestAt } }

    public func dismissed(server: String) -> String? { entry(server)?.dismissed }
    public func dismiss(_ latestAt: String, server: String) { change(server) { $0.dismissed = latestAt } }

    public func isAdminPhone(server: String) -> Bool { entry(server)?.admin ?? false }
    public func setAdminPhone(_ on: Bool, server: String) {
        guard isAdminPhone(server: server) != on else { return }
        change(server) { $0.admin = on ? true : nil }
    }

    /// The server was forgotten: nothing of it stays.
    public func forget(server: String) {
        var value = all()
        guard value.removeValue(forKey: ServerCredentials.normalize(server)) != nil else { return }
        if let blob = try? JSONEncoder().encode(value) { place.write(blob) }
    }
}

/// The admin phone's notification, as data: one per server (re-adding
/// replaces it), the words only, nothing of who asks, and a tap that opens
/// the admin sign-in and then the approvals.
public enum ClaimWaitingNotice {
    public static let thread = "claim_waiting"
    /// The tap's route (``AppContainer/routesFromOutside``).
    public static let route = "claim-approvals"

    public static func identifier(serverKey: String) -> String { "claim_waiting:\(serverKey)" }

    public static func request(serverKey: String) -> AlertsRequest {
        AlertsRequest(
            identifier: identifier(serverKey: serverKey),
            title: ClaimStrings.someoneWaiting,
            threadIdentifier: thread,
            userInfo: [AlertsPayloadKey.route: route, AlertsPayloadKey.serverKey: serverKey]
        )
    }
}

// MARK: - whose phone this is (the web's SidebarFooter)

/// The admin state under the name.
public enum WhoseAdmin: Equatable, Sendable {
    /// Signed in as admin here now.
    case admin
    /// The dashboard's cookie-only state; on a phone, admin kept today but
    /// not open (Face ID opens it when an admin job asks), as Android says it.
    case viewOnly
    /// No live admin session. `offersSignIn`: "· sign in" follows (not on a
    /// shared screen or a room, which never hold admin).
    case notSignedIn(offersSignIn: Bool)
}

/// The lines Settings draws under its title: whose this phone is, and the
/// admin state; for a phone that is nobody's, today's wording and "who’s
/// using this?".
public struct WhoseDeviceLines: Equatable, Sendable {
    /// Line 1: the person's name, "Shared screen", or (nobody's) "Admin" /
    /// "Not signed in".
    public let title: String
    /// Line 2, for a claimed phone or a shared screen.
    public let admin: WhoseAdmin?
    /// "who’s using this?" (nobody's, paired, not a room).
    public let offersWhoIsUsing: Bool

    public init(title: String, admin: WhoseAdmin?, offersWhoIsUsing: Bool) {
        self.title = title
        self.admin = admin
        self.offersWhoIsUsing = offersWhoIsUsing
    }

    /// - Parameters:
    ///   - ownerName: the register answer's `owner_person_name` (updated on
    ///     `device_owner_changed`), nil when the phone is nobody's.
    ///   - canAsk: the phone is paired with a device id and not a room (the
    ///     web's `canRegister`).
    public static func of(
        ownerName: String?, sharedScreen: Bool, state: AdminSession.State, roomMode: Bool, canAsk: Bool
    ) -> WhoseDeviceLines {
        let live: Bool
        let kept: Bool
        switch state {
        case .signedIn: live = true; kept = false
        case .kept: live = false; kept = true
        case .signedOut: live = false; kept = false
        }
        let admin: WhoseAdmin = live ? .admin
            : kept && !sharedScreen && !roomMode ? .viewOnly
            : .notSignedIn(offersSignIn: !sharedScreen && !roomMode)
        if sharedScreen {
            return WhoseDeviceLines(title: ClaimStrings.sharedScreenLabel, admin: admin, offersWhoIsUsing: false)
        }
        if let ownerName, !ownerName.isEmpty {
            return WhoseDeviceLines(title: ownerName, admin: admin, offersWhoIsUsing: false)
        }
        return WhoseDeviceLines(title: live ? ClaimStrings.adminTitle : ClaimStrings.notSignedInTitle,
                                admin: nil, offersWhoIsUsing: canAsk && !roomMode)
    }
}

// MARK: - the words (the web's, word for word)

public extension ClaimStrings {
    // The line for someone not signed in as admin, and the notification.
    static let someoneWaiting = "Someone is waiting for an admin to say yes."
    static func asksWaiting(_ n: Int) -> String { "\(n) asks are waiting for an admin to say yes." }
    /// The in-app line for `n` waiting (the web's ToastNotice text).
    static func waitingLine(_ n: Int) -> String { n == 1 ? someoneWaiting : asksWaiting(n) }
    static let signInToSeeWho = "Sign in as admin to see who."
    static let signInLower = "sign in"

    // Whose phone this is.
    static let sharedScreenLabel = "Shared screen"
    static let adminTitle = "Admin"
    static let notSignedInTitle = "Not signed in"
    static let adminLower = "admin"
    static let adminViewOnly = "admin (view only)"
    static let notSignedInAsAdmin = "not signed in as admin"
    static let dotSeparator = " · "
    static let whoIsUsingThis = "who\u{2019}s using this?"

    /// Line 2 as one string (VoiceOver, and the tests): "not signed in as
    /// admin · sign in" when it offers the sign-in.
    static func adminLine(_ admin: WhoseAdmin) -> String {
        switch admin {
        case .admin: return adminLower
        case .viewOnly: return adminViewOnly
        case .notSignedIn(let offers): return offers ? notSignedInAsAdmin + dotSeparator + signInLower : notSignedInAsAdmin
        }
    }
}
