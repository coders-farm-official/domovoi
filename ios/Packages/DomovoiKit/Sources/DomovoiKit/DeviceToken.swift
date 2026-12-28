import Foundation

/// The household device token on the wire.
///
/// A port of `android/.../net/DeviceAuth.kt`. Domovoi asks a household device
/// to prove it belongs before it may change anything (`X-Device-Token`, see
/// docs/SECURITY_PRIVACY.md), and on Android one phone-wide OkHttp
/// interceptor is what makes that true of EVERY request the app makes to its
/// server rather than of the handful of call sites somebody remembered.
///
/// ``DomovoiClient`` is the iOS half of that, and this file is the vocabulary
/// it decides with: the header's name, what a storable token may contain, and
/// how to tell the server asking to be *paired* from the server asking for an
/// admin password.
public let deviceTokenHeader = "X-Device-Token"

/// Smallest household token the server will store — the pairing screen
/// refuses anything shorter so a typo never becomes a saved credential.
/// Mirrors `DEVICE_TOKEN_MIN_LEN` in domovoi/admin_auth.py.
public let deviceTokenMinLength = 12

/// Largest, likewise (`DEVICE_TOKEN_MAX_LEN`).
public let deviceTokenMaxLength = 128

/// True when `token` is a value this phone may put in a header at all:
/// printable ASCII, 0x20 through 0x7E, 12 to 128 of them.
///
/// On Android the reason is sharp: OkHttp's `Headers` does not degrade
/// gracefully, it throws `IllegalArgumentException` with the offending value
/// in the message. Foundation is the other extreme —
/// `URLRequest.setValue(_:forHTTPHeaderField:)` is documented to accept a
/// `String` and says nothing about what happens to one a header cannot
/// carry — so the iOS reason to check is not "it throws" but "we do not know
/// what it does, and the pairing screen is a paste target". The range is the
/// server's own, so this is the right check on both platforms for the same
/// reason the server has it.
///
/// Tab is legal to OkHttp and still refused here, as on Android: the server
/// trims it away at the edges and refuses it anywhere else.
public func isStorableDeviceToken(_ token: String) -> Bool {
    // Over `utf8` rather than `Character`: Kotlin counts UTF-16 code units
    // and tests `Char.code`, Swift's `count` counts grapheme clusters, and
    // the two disagree for anything outside ASCII — a cat emoji is one
    // Character, two Kotlin chars and four bytes. It cannot change a verdict,
    // because every byte of a non-ASCII scalar is ≥ 0x80 and so fails the
    // alphabet test anyway, but counting bytes keeps the two sides' *reason*
    // for refusing the same as well as their answer.
    let bytes = Array(token.utf8)
    guard (deviceTokenMinLength...deviceTokenMaxLength).contains(bytes.count) else { return false }
    return bytes.allSatisfy { $0 >= 0x20 && $0 <= 0x7E }
}

/// The token as it may appear in a header, or nil: blank is "not paired", and
/// a value a header could not carry is dropped rather than raised.
///
/// Dropping is the Android behaviour and the point of it survives the port:
/// a throw here would escape through every call in the app AND carry the
/// token in its message. A dropped token means the request goes out bare, the
/// server answers 401, and the phone is sent to the pairing screen — which is
/// the truth about a token it cannot send.
///
/// One difference from the Kotlin, in the safe direction. Kotlin's `trim()`
/// uses `Char.isWhitespace`, which covers U+001C…U+001F (the file, group,
/// record and unit separators); Swift's `.whitespacesAndNewlines` does not.
/// So `"abcdefghijkl\u{001F}"` is trimmed to a sendable token by Kotlin and
/// dropped by Swift, because the separator stays attached and fails the
/// 0x20…0x7E test. Swift sends nothing where Android sends something; it
/// cannot send something where Android sends nothing. Same reasoning as the
/// trim note in ``CleartextPolicy``.
func headerSafeToken(_ token: String?) -> String? {
    guard let token else { return nil }
    let trimmed = token.trimmingCharacters(in: .whitespacesAndNewlines)
    guard !trimmed.isEmpty else { return nil }
    guard trimmed.utf8.allSatisfy({ $0 >= 0x20 && $0 <= 0x7E }) else { return nil }
    return trimmed
}

/// Something the active server has to prove before the token goes to it
/// (security round 3, A6-03: its identity, after every network change).
///
/// ``requireAdmitted(_:)`` returns normally when a token-bearing request to
/// `base` may go out now and throws otherwise — the request never leaves. It
/// is consulted only when there is a token to protect.
///
/// ``prepare(_:)`` is asked more often than that, and deliberately: also for
/// a request to the active server from a phone that has **no** token yet or
/// whose token was refused, because ``admitsPairingPrompt(_:)`` can only read
/// what `prepare` left and a device-tier `401` from that server is how
/// pairing starts. See ``DomovoiClient/prepareIdentity(for:wsUpgrade:)``.
///
/// ``IdentityGate`` is the implementation, and ``DomovoiClient/gate`` is
/// **not optional and has no default argument**: every client says which gate
/// it has. It used to be `(any TokenGate)? = nil`, and then an absent gate
/// was an absent *check* rather than a refusal — a client written without a
/// `gate:` argument put the household token on the active server with no
/// identity proof taken, which is finding A6-03 reachable by omission (I1-C
/// part 1 measured it; part 2 closed it). A call site that wants no identity
/// rules now writes ``AdmitsNoServer`` or, in the test target,
/// `AdmitsAnyServer`, and the reader can see which was meant.
///
/// ### Why there are two methods and not one
///
/// ``requireAdmitted(_:)`` is synchronous, like the Kotlin's `fun interface`,
/// because the redirect delegate that must ask it cannot `await` (see
/// ``HouseholdLock``). The Kotlin gate takes a fresh network proof on the
/// spot when it has none — its OkHttp interceptor is allowed to block — and
/// inside a synchronous `URLSession` callback iOS cannot.
///
/// So the proof is taken in ``prepare(_:)``, which ``DomovoiClient`` calls
/// from its `async` entry point **before the task starts** and only when the
/// decision has reached the point of needing the gate; the synchronous call
/// each hop makes then reads the verdict that is already there.
/// ``IdentityGate`` documents at length what happens when a hop asks and
/// there is no usable verdict (it holds the token) and why that is the only
/// answer.
public protocol TokenGate: Sendable {
    /// Take or refresh whatever ``requireAdmitted(_:)`` will read. Called
    /// once per request, before it is sent. Never throws: a server that
    /// cannot be reached is not a verdict about who it is, and the request
    /// that follows fails on its own.
    func prepare(_ base: ServerURL) async

    /// Ask the server for a **new** proof now, even when the cached one still
    /// stands, and say whether the token may go afterwards. For a holder of
    /// a token-bearing address (the video feed, the document editor's page)
    /// that must not outlive the proof it was made under: it renews before
    /// the old proof lapses (R8M-PHONES-1/2).
    func renew(_ base: ServerURL) async -> Bool

    /// Throws when a token-bearing request to `base` must not go out now.
    /// Reads only what ``prepare(_:)`` left; it cannot ask the network.
    func requireAdmitted(_ base: ServerURL) throws

    /// Whether a refusal from `base` may raise the pairing screen: a server
    /// that has not proved itself must not invite a paste of the token.
    func admitsPairingPrompt(_ base: ServerURL?) -> Bool

    /// See the extension's default.
    func cachedVerdictForPrompt(_ base: ServerURL) -> IdentityVerdict?
}

public extension TokenGate {
    /// Kotlin's default body, verbatim: `base != null`.
    func admitsPairingPrompt(_ base: ServerURL?) -> Bool { base != nil }

    /// The cached verdict for `base`, for the shell's automatic token prompt.
    /// Nil: none cached (or a gate with no cache).
    func cachedVerdictForPrompt(_ base: ServerURL) -> IdentityVerdict? { nil }

    /// A gate with nothing to take: the shape the tests' stubs want, and the
    /// reason adding ``prepare(_:)`` did not break them.
    func prepare(_ base: ServerURL) async {}

    /// The shape the tests' stubs want: whatever they would admit now.
    func renew(_ base: ServerURL) async -> Bool {
        await prepare(base)
        return (try? requireAdmitted(base)) != nil
    }
}

/// A gate that admits no server: every token-bearing request is held, and no
/// refusal may invite a paste.
///
/// This is what ``DomovoiClient/graph(book:health:lock:configuration:gate:)``
/// hands its probe client — the client the identity gate itself probes
/// through, which must have no identity rules applied to it because it is how
/// the rules are decided in the first place.
///
/// **It is never consulted, because `TokenMode.none` never asks.** The probe
/// reaches the network only through ``DomovoiClient/unauthenticatedProbe``,
/// and `perform` in that mode reaches neither `prepareIdentity` nor
/// `tokenOutcome` and gives every redirect hop a decider that answers
/// `.bare`. So this gate exists to refuse, not to be asked: it is here so
/// that **nothing escapes if that ever changes** — the day a probe needs a
/// POST, or a `.scoped` request, or anything else that does reach the token
/// decision, the probe client holds the token rather than sending it
/// unproven. `ClientGraphTests`'
/// `testNoClientPutsTheTokenOnTheActiveServerWithoutAGateAdmittingIt` is the
/// measurement, and it drives the probe client through exactly that path.
///
/// Not "the permissive gate under another name": a permissive gate on the
/// probe client would be the old fail-open with a type annotation. A test
/// that genuinely wants no identity rules wants the test target's
/// `AdmitsAnyServer` instead, and has to say so.
public struct AdmitsNoServer: TokenGate {
    public init() {}

    public func requireAdmitted(_ base: ServerURL) throws {
        throw DomovoiError.identityHeld("this client admits no server")
    }

    /// No. A client that admits no server has no business telling the person
    /// to paste the household token into it (A6-03).
    public func admitsPairingPrompt(_ base: ServerURL?) -> Bool { false }
}

/// True when a refusal is the server asking to be **paired** rather than
/// asking for the admin password.
///
/// The device tier answers `401` (nothing, or a stale token) and `403` (a
/// credential that does not authorize this tier), and names the header in the
/// detail. An admin-tier `401 admin session required` is a different
/// conversation and must not send the phone to the pairing screen.
public func isDeviceTokenRefusal(status: Int, body: String?) -> Bool {
    guard status == 401 || status == 403 else { return false }
    let text = body ?? ""
    return text.range(of: "device token", options: .caseInsensitive) != nil
        || text.range(of: deviceTokenHeader, options: .caseInsensitive) != nil
}

/// The core's and the web's own device-tier refusals, word for word
/// (domovoi/admin_auth.py `require_device` / `require_device_read`, the
/// guest-queue gate): the only bodies that mean "this household token is not
/// accepted".
///
/// The second one carries an em dash, not a hyphen. It is copied from the
/// Kotlin, which is copied from the Python, and a hyphen here would quietly
/// stop a real refusal from ever being recognised.
let serverDeviceRefusals: Set<String> = [
    "\(deviceTokenHeader) or admin session required",
    "\(deviceTokenHeader) required — the dashboard cookie does not authorize device-tier actions",
]

/// Whether this refusal is the SERVER's own verdict on the household token.
///
/// ``isDeviceTokenRefusal(status:body:)`` matches any body naming the header,
/// which is right for raising the pairing screen. This is the stricter
/// question ``TokenHealth`` asks before it stops sending a token for good: a
/// plugin's own 401 that happens to mention the header must not make the
/// phone drop its token (Android review N-T2, 2026-10-17).
public func isServerDeviceRefusal(status: Int, body: String?) -> Bool {
    guard status == 401 || status == 403 else { return false }
    guard let detail = jsonDetail(of: body) else { return false }
    return serverDeviceRefusals.contains(detail)
}

/// What the phone says when the server refuses an action because only an
/// admin may take it. A phone has no admin session, so the raw
/// `401: {"detail":"admin session required"}` is never shown (the phone
/// admin audit, 22 Nov 2026). Android's `ADMIN_ONLY`, word for word, and the
/// same sentence as Friend Houses' ``fhAdminOnly``.
public let adminOnly = "Only an admin can do that, on the dashboard."

/// Whether a refusal is the admin tier's own: `admin_auth.py`'s
/// `require_admin_*` and `auth.py`'s `require_admin` (plugins). Matched
/// whole, never as a substring: the device tier's
/// "X-Device-Token or admin session required" ends with the same words and
/// means "pair this phone". Android's `isAdminRefusal`, branch for branch.
public func isAdminRefusal(status: Int, body: String?) -> Bool {
    guard status == 401 || status == 403 else { return false }
    guard let detail = jsonDetail(of: body)?.trimmingCharacters(in: .whitespacesAndNewlines) else { return false }
    return detail == "admin session required"
        || detail.hasPrefix("mutations require Authorization: Bearer")
}

/// The `detail` string of a JSON error body, or nil when the body is not a
/// JSON object, has no `detail`, or has one that is not a string.
///
/// Kotlin reads this with `DomovoiJson`, which is lenient; `JSONSerialization`
/// is not, so a body that is *nearly* JSON reads as no detail here and as a
/// detail there. Both then fail closed — no detail means "not the server's
/// own refusal", which means the token is NOT dropped — so the strictness
/// costs a phone one more refused request before it learns, and never drops a
/// token it should have kept.
func jsonDetail(of body: String?) -> String? {
    guard let body, let data = body.data(using: .utf8) else { return nil }
    guard let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return nil }
    return object["detail"] as? String
}

// ===========================================================================
// "This is me": the claim key (2026-11-12, MOBILE-HANDOFF-2026-11-12 §1)
// ===========================================================================

/// The header the claim key goes in (`devices.py` `CLAIM_KEY_HEADER`,
/// `DeviceRegistry.kt` `CLAIM_KEY_HEADER`).
public let claimKeyHeader = "X-Domovoi-Claim-Key"

/// The header this phone names itself by on the calls that act as its
/// person (the server's `files.caller_device_id`; `DeviceRegistry.kt`
/// `DEVICE_ID_HEADER`). Not a secret: the device id is in every queue row.
public let deviceIDHeader = "X-Device-Id"

/// A claim key as the server mints it (url-safe base64, 43 characters):
/// printable ASCII without a space, at most 200 bytes, or nothing.
/// `DeviceRegistry.kt` `headerSafeClaimKey`, byte for byte: 0x21…0x7E.
///
/// Over `utf8` for the reason ``isStorableDeviceToken(_:)`` gives.
public func headerSafeClaimKey(_ key: String?) -> String? {
    guard let trimmed = key?.trimmingCharacters(in: .whitespacesAndNewlines),
          !trimmed.isEmpty, trimmed.utf8.count <= 200,
          trimmed.utf8.allSatisfy({ $0 >= 0x21 && $0 <= 0x7E })
    else { return nil }
    return trimmed
}

/// The headers a call acting as this phone's person carries: its id, and
/// the claim key **only when one is held** for the server the call goes to
/// (`claimHeaders`, `DeviceRegistry.kt`). A nil or unsendable key adds no
/// header at all — never an empty one.
public func claimHeaders(deviceID: String, claimKey: String?) -> [String: String] {
    var out = [deviceIDHeader: deviceID]
    if let key = headerSafeClaimKey(claimKey) { out[claimKeyHeader] = key }
    return out
}

/// Where the claim keys rest: the Keychain, one generic password per server,
/// **beside** the household tokens and never in the same item.
///
/// Android seals them in their own Keystore-backed vault
/// (`domovoi-claim-keys`, `Prefs.kt`); the iOS counterpart of a vault of
/// their own is a Keychain **service** of their own, with the same two
/// attributes ``TokenVault`` documents: this-device-only (not in a backup,
/// not restorable onto another phone) and never synchronised. Never in
/// `UserDefaults`, never logged: no method here returns or throws a key in a
/// message.
public struct ClaimKeyVault: Sendable {

    /// The service the claim keys are filed under — not
    /// ``TokenVault/service``, so forgetting one can never take the other.
    public static let service = "org.codersfarm.domovoi.claim-key"

    private let items: any KeychainItems

    /// The real Keychain, under this service (pinned by ListenClaimTests).
    public static func systemItems() -> SystemKeychain { SystemKeychain(service: service) }

    public init(items: any KeychainItems = ClaimKeyVault.systemItems()) {
        self.items = items
    }

    /// The key held for `server`, or nil (nothing saved, unreadable, or a
    /// Keychain that would not answer — all of which mean "can't prove it").
    public func key(for server: String) -> String? {
        let account = ServerCredentials.normalize(server)
        guard !account.isEmpty,
              let data = try? items.get(account: account),
              let text = String(data: data, encoding: .utf8)
        else { return nil }
        return headerSafeClaimKey(text)
    }

    /// What a read found: a key, nothing (the Keychain said there is no such
    /// item), or a failure — a locked or unanswering Keychain, which is NOT
    /// "no key" and must not be remembered as one.
    public enum Read: Equatable, Sendable {
        case key(String)
        case none
        case failed
    }

    public func read(for server: String) -> Read {
        let account = ServerCredentials.normalize(server)
        guard !account.isEmpty else { return .none }
        let data: Data?
        do { data = try items.get(account: account) } catch { return .failed }
        guard let data else { return .none }
        guard let text = String(data: data, encoding: .utf8), let safe = headerSafeClaimKey(text) else {
            return .none
        }
        return .key(safe)
    }

    /// Hold `key` for `server`; nil (or an unsendable value) removes it.
    /// Never throws: a Keychain that refuses leaves the phone without a key,
    /// which the People page already says ("can't prove it yet").
    public func set(_ key: String?, for server: String) {
        let account = ServerCredentials.normalize(server)
        guard !account.isEmpty else { return }
        if let safe = headerSafeClaimKey(key), let data = safe.data(using: .utf8) {
            try? items.set(data, account: account)
        } else {
            try? items.remove(account: account)
        }
    }
}
