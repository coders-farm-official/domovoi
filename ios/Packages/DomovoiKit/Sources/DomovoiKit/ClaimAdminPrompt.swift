import Foundation

// ---------------------------------------------------------------------------
// An admin prompt in place of a dead end (1.5.1, core-0204 / core-0205).
//
// The owner pressed "this is me" on a phone that wasn't yet his and got the
// house's 403, "only that phone or browser itself, or an admin, can change
// whose it is", in red, with nothing to do about it. Phones have admin
// sign-in since 1.5.0 (today's grant behind Face ID), so a refusal that an
// admin could get past offers "Sign in as admin" in place and does the thing
// again once signed in, as the dashboard's prompt does. A phone that can't
// sign in as admin here (a shared screen, a room) shows the refusal only.
//
// That 403 is what a KEYED device gets when it names itself without the
// device key its row holds. Since server commit 83ec2ddf2 it comes as
// `{"detail", "code": "device_key_missing", "update_app"}` (``ClaimCodes``),
// `update_app` true for a phone row; before that, with no code. This app
// always sends the key it holds on `/api/devices/…` (``DeviceKeyRoutes``),
// so for it the refusal means one of: the Keychain didn't answer (no key
// went), the key is one the house doesn't know (the last registration said
// `device_key_ok: false`), or this is an app too old to send it. What the
// app knows about its own key is said first, in its own words; otherwise
// the house's `update_app` says "Update the Domovoi app to do this."
// ---------------------------------------------------------------------------

/// What a refused claim offers in place of the house's bare sentence.
public enum ClaimRefusalHelp: Equatable, Sendable {
    /// An admin can do it: the sentence, and "Sign in as admin" (then the
    /// claim again, as the admin).
    case signInAsAdmin
    /// The Keychain wouldn't give this phone's key just now, so none was
    /// sent: say so, and "Try again".
    case keyUnreadable
    /// This phone's key is gone (the house doesn't know the one it holds,
    /// or it holds none the house expects): say so, and the lost-key route,
    /// "Ask an admin" (a device-key ask), or the admin sign-in.
    case keyLost
    /// The house says this app is too old to prove it is this phone:
    /// "Update the Domovoi app to do this." (no link: this app has no store
    /// page), and the admin sign-in where this phone has it.
    case updateApp
}

/// Codes for a client too old to prove it holds its key, said as "Update
/// the Domovoi app". Not sent by the house today (it sends
/// `device_key_missing` with `update_app` instead); kept so either works.
public let claimAppUpdateCodes: Set<String> = ["app_update_required", "client_update_required"]

/// What a refused claim offers (``ClaimRefusalHelp``), or nil for a refusal
/// with its own handling (another device's person, a key that needs a yes,
/// a shared screen, someone gone) or none: the house's sentence as is.
///
/// - Parameters:
///   - updateApp: `device_key_missing`'s `update_app` (a phone row).
///   - keyHolding: what the Keychain answers for this phone's key at the
///     house, read now.
///   - keyLost: the last registration said the house doesn't know this
///     phone's key (`device_key_ok: false`, ``DeviceKeyStore/keyLost(at:)``).
///   - adminOffered: this phone can sign in as admin
///     (``ClaimModel/offersAdminSignIn``).
public func claimRefusalHelp(
    refusal: ClaimRefusal?,
    code: String?,
    updateApp: Bool = false,
    keyHolding: DeviceKeyVault.Read,
    keyLost: Bool,
    adminOffered: Bool
) -> ClaimRefusalHelp? {
    if let code, claimAppUpdateCodes.contains(code) { return .updateApp }
    switch refusal {
    case .keyMissing?, .notThisDevice?:
        // No key went because the Keychain didn't answer: said so, never
        // "lost" (the key may well be there) and never "update" (this app
        // is the one that sends it).
        if case .failed = keyHolding { return .keyUnreadable }
        // The house already said it doesn't know this phone's key, or this
        // phone holds none for the house (the Keychain answered, empty: a
        // wiped key on a current app, not an old app), as Android's
        // `!keyHeld` (`DeviceRegistry.kt` `claimKeyCause`).
        if keyLost || keyHolding == .none { return .keyLost }
        // Otherwise the house's reading: an app too old to send its key.
        if refusal == .keyMissing && updateApp { return .updateApp }
        return adminOffered ? .signInAsAdmin : nil
    case .needsAdmin?, .cantProve?, .takenByAnother?, .needsApproval?:
        // An admin may set any device's person (`devices.py`
        // `claim_decision`), so each of these is one an admin gets past, as
        // Android's `claimAdminFixes`. Another device's person and a key
        // that needs a yes keep their own ask beside it.
        return adminOffered ? .signInAsAdmin : nil
    default:
        return nil
    }
}

/// The words of ``ClaimRefusalHelp``.
public enum ClaimHelpStrings {
    public static let keyUnreadable =
        "This phone couldn't read its key just now, so the house couldn't tell it was this phone. Try again."
    public static let tryAgain = "Try again"
    public static let keyLost =
        "This phone has lost its key for this house, so it can't prove it is this phone. An admin can confirm it."
    public static let askAnAdmin = "Ask an admin"
    public static let updateApp = "Update the Domovoi app to do this."
    /// "Sign in as admin" when admin is already signed in here: the action
    /// goes at once.
    public static let clearAsAdmin = "Clear as admin"
    /// The admin sign-in (Face ID) didn't open, and the action wasn't done.
    public static let adminNotSignedIn = "Not signed in as admin, so nothing changed."
}

/// An action refused for want of an admin, waiting for this phone to sign
/// in as admin at the house it was refused at. Runs once, and only within
/// ``ttlMs`` of being asked: a sign-in much later is not an answer to it.
struct AdminRetry {
    static let ttlMs: Int64 = 10 * 60_000
    let server: String
    let askedAtMs: Int64
    let run: @MainActor () async -> Void

    func due(server now: String, nowMs: Int64) -> Bool {
        now == server && nowMs - askedAtMs <= Self.ttlMs
    }
}
