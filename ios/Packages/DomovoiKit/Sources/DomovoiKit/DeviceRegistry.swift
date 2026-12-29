import Foundation
import Synchronization

/// This install's identity on the server — the iOS half of the web's
/// `DeviceIdentity` (web/static/data.js) and of
/// `android/.../net/DeviceRegistry.kt`.
///
/// `POST /api/devices/register` is an upsert and is safe on every launch: the
/// server seeds `name` only when the row is NEW, so sending a platform
/// default can never stomp a name someone chose (docs/API_REFERENCE.md says
/// so about the route, and that is why the app may keep sending one).
///
/// The reply carries `shared_screen`, which is how this install learns an
/// admin marked it a shared screen — the kitchen tablet. This batch returns
/// it and acts on nothing; the masking is the shell's (I1-C and Home).
public enum DeviceRegistry {

    /// The device's own row, as the route answers it.
    public struct DeviceRow: Equatable, Sendable, Decodable {
        public let deviceID: String
        public let name: String
        public let platform: String?
        public let lastSeenAt: String?

        /// Whether an admin marked this device a shared screen (V014). Absent
        /// from a server older than shared screens — see
        /// ``sharedScreenAnswer(_:)``, which reads absent as "no".
        public let sharedScreen: Bool?

        /// Whose phone this is, as THE SERVER says (V035; "this is me",
        /// 2026-11-12): the person's id on that server, their name, and when
        /// this phone itself last said "this is me" (nil after an admin set
        /// it). For display only: what the app stores is worked out from the
        /// raw answer by ``ownerAnswer(_:before:heldKey:)``, because there an
        /// absent field and a null one mean different things.
        public let ownerPersonID: Int?
        public let ownerPersonName: String?
        public let ownerClaimedAt: String?

        /// This sign-in is confirmed, so the person's chats follow onto this
        /// phone (V133). Nil from a house that doesn't say.
        public let chatsFollow: Bool?

        /// A device key that needs a yes (`device_key_pending`, claim
        /// approval 1.5.0): why, whose, and how to ask. Nil otherwise.
        public let keyPending: DeviceKeyPending?

        /// `"refresh": "full"`: this answer took the phone AWAY from a person,
        /// so what it shows of them goes (one full refresh, never two).
        public let refreshFull: Bool

        /// `"admin_ended": true`: this change ended the admin sign-in here.
        public let adminEnded: Bool

        public init(
            deviceID: String = "",
            name: String = "",
            platform: String? = nil,
            lastSeenAt: String? = nil,
            sharedScreen: Bool? = nil,
            ownerPersonID: Int? = nil,
            ownerPersonName: String? = nil,
            ownerClaimedAt: String? = nil,
            keyPending: DeviceKeyPending? = nil,
            refreshFull: Bool = false,
            adminEnded: Bool = false,
            chatsFollow: Bool? = nil
        ) {
            self.chatsFollow = chatsFollow
            self.deviceID = deviceID
            self.name = name
            self.platform = platform
            self.lastSeenAt = lastSeenAt
            self.sharedScreen = sharedScreen
            self.ownerPersonID = ownerPersonID
            self.ownerPersonName = ownerPersonName
            self.ownerClaimedAt = ownerClaimedAt
            self.keyPending = keyPending
            self.refreshFull = refreshFull
            self.adminEnded = adminEnded
        }

        // **No `claim_key` here, on purpose.** The one-time key goes from the
        // raw answer straight into the ``ClaimBook`` (the Keychain), so no
        // value that is passed around, compared or printed ever holds it.
        enum CodingKeys: String, CodingKey {
            case deviceID = "device_id"
            case name
            case platform
            case lastSeenAt = "last_seen_at"
            case sharedScreen = "shared_screen"
            case ownerPersonID = "owner_person_id"
            case ownerPersonName = "owner_person_name"
            case ownerClaimedAt = "owner_claimed_at"
            case chatsFollow = "chats_follow"
            case keyPending = "device_key_pending"
            case refresh
            case adminEnded = "admin_ended"
        }

        public init(from decoder: any Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            deviceID = try c.decodeIfPresent(String.self, forKey: .deviceID) ?? ""
            name = try c.decodeIfPresent(String.self, forKey: .name) ?? ""
            platform = try c.decodeIfPresent(String.self, forKey: .platform)
            lastSeenAt = try c.decodeIfPresent(String.self, forKey: .lastSeenAt)
            sharedScreen = try c.decodeIfPresent(Bool.self, forKey: .sharedScreen)
            ownerPersonID = (try? c.decodeIfPresent(Int.self, forKey: .ownerPersonID)) ?? nil
            ownerPersonName = (try? c.decodeIfPresent(String.self, forKey: .ownerPersonName)) ?? nil
            ownerClaimedAt = (try? c.decodeIfPresent(String.self, forKey: .ownerClaimedAt)) ?? nil
            chatsFollow = (try? c.decodeIfPresent(Bool.self, forKey: .chatsFollow)) ?? nil
            keyPending = (try? c.decodeIfPresent(DeviceKeyPending.self, forKey: .keyPending)) ?? nil
            refreshFull = ((try? c.decodeIfPresent(String.self, forKey: .refresh)) ?? nil) == "full"
            adminEnded = ((try? c.decodeIfPresent(Bool.self, forKey: .adminEnded)) ?? nil) == true
        }
    }

    /// What this app calls itself to the server.
    ///
    /// Sent honestly even though the server does not treat it neutrally
    /// today: `web/backend/api/printers.py` labels a print job's source "app"
    /// only for `platform == "android"` (or a UA that looks like
    /// okhttp/domovoi-android), and `web/static/manual.jsx` decides whether
    /// the house has a phone app with `devices.some(d => d.platform ===
    /// 'android')`. So an iPhone is mislabelled in both places until the
    /// server learns about this app. Claiming to be Android to work around
    /// that would put a lie in the device roster an admin reads, which is
    /// worse than a wrong label on a print job. Both server sites are in the
    /// batch report; `web/` is out of bounds here.
    public static let platform = "ios"

    /// The register body, as bytes.
    ///
    /// **No `owner_person_id`** (2026-11-12, `DeviceRegistry.kt`
    /// `registerPayload`). Left out, the server keeps the person the phone
    /// already has. Sending it — as this app did until now, `null` for a
    /// phone nobody had picked — would undo, on every app start, a claim made
    /// on the People page, in the dashboard or by an admin. Whose the phone
    /// is comes back in the ANSWER instead (``rememberDeviceAnswer(_:server:data:)``).
    ///
    /// Returning `Data` rather than a dictionary is what lets the test assert
    /// the bytes that go on the wire, including that the owner is *absent*.
    ///
    /// **`want_device_key: true` on every registration** (1.5.0, core-0063):
    /// this app keeps the key (``DeviceKeyBook``), so the server may mint one
    /// for a row that has none. A 1.4.x app never asked, so its row stayed
    /// keyless and this app's first start gets the key without pairing again.
    public static func registerPayload(deviceID: String, name: String, userAgent: String) throws -> Data {
        try JSONEncoder().encode(Registration(deviceID: deviceID, name: name, userAgent: userAgent))
    }

    struct Registration: Encodable {
        let deviceID: String
        let name: String
        let userAgent: String

        enum CodingKeys: String, CodingKey {
            case deviceID = "device_id"
            case name
            case platform
            case userAgent = "user_agent"
            case wantDeviceKey = "want_device_key"
        }

        func encode(to encoder: any Encoder) throws {
            var c = encoder.container(keyedBy: CodingKeys.self)
            try c.encode(deviceID, forKey: .deviceID)
            try c.encode(name, forKey: .name)
            try c.encode(DeviceRegistry.platform, forKey: .platform)
            try c.encode(userAgent, forKey: .userAgent)
            try c.encode(true, forKey: .wantDeviceKey)
        }
    }

    /// The rename body for `PATCH /api/devices/{id}`.
    public static func renamePayload(name: String) throws -> Data {
        try JSONEncoder().encode(["name": name])
    }

    /// Upsert this device's row and refresh `last_seen_at` **at `server`**,
    /// and store what the answer says about whose the phone is there.
    ///
    /// `registerWith` (`DeviceRegistry.kt`): the call goes only while
    /// `server` is still the active one (`onlyTo`), and the answer is filed
    /// under `server` — the address the caller read BEFORE the await, never
    /// the active one afterwards (read-after-await). With no `book` the
    /// answer is only returned.
    ///
    /// Returns nil on any failure, as Android's `registerDevice` does — the
    /// app works unnamed, its queue entries just carry no tag — so no caller
    /// has to decide what to do about a registration that did not happen.
    /// Whether it should be called at all is ``shouldRegister(now:lastAskedAt:reason:connected:paired:)``.
    ///
    /// **The device key** (1.5.0, ``DeviceKeyBook``, given with `keys` and
    /// `server`): the client adds the key held for `server` to the request;
    /// a `device_key` in the answer (just minted, answered once) is kept
    /// before anything else can register; `device_key_ok: false` (the row has
    /// a key this phone didn't present: a reinstall, a Keychain that lost it,
    /// or a claimed row waiting for its claim key) **keeps the id and the
    /// key** and marks the phone as needing an admin to reconnect it
    /// (``DeviceKeyBook/setKeyLost(_:at:)``, core-0131) — starting over
    /// under a new id would put its private chats out of reach for good, so
    /// only the person's own "Start fresh on this phone" does that;
    /// `device_key_ok: true` changes nothing; an answer with neither (an
    /// older server) leaves the phone keyless. The book's line keeps two
    /// registrations from racing a first mint.
    ///
    /// **The claim key** held for `server` goes with every registration
    /// (`X-Domovoi-Claim-Key`): the house mints a claimed row's first device
    /// key only for the phone that proves the claim, and answers
    /// `device_key_ok: false` otherwise (devices.py `_device_key`).
    public static func register(
        with client: DomovoiClient,
        book: (any ClaimBook)? = nil,
        keys: (any DeviceKeyBook)? = nil,
        server: String? = nil,
        deviceID: String,
        name: String,
        userAgent: String,
        timeout: TimeInterval = DeviceRegistry.registerTimeoutSec
    ) async -> DeviceRow? {
        guard (try? registerPayload(deviceID: deviceID, name: name, userAgent: userAgent)) != nil else {
            return nil
        }
        // In the book's line (``ClaimLine``): a registration answer must not
        // land after a claim that was sent after it, or "nobody" from the
        // registration would wipe the key the claim minted.
        //
        // Held to ``registerTimeoutSec`` in all (integration fix B2): one
        // line for every server, so an old house that no longer answers must
        // not keep a claim on the active one waiting for the client's 60 s.
        // An answer that comes after the deadline is not stored — the line
        // has moved on, and a claim after it may have stored a newer key.
        let send: @Sendable () async -> Data? = {
            await withClaimDeadline(timeout) { stillInTime in
                // Read before the await: a forget while the call is out
                // makes its answer stale (integration fix B1).
                let forgets = server.map { book?.forgetCount(for: $0) ?? 0 }
                // The claim key, read in the line with the count: the client
                // sends it only to the active server once it has proved
                // itself (``DomovoiClient``, L56).
                let claimKey = server.flatMap { book?.claimKey(for: $0) }
                var headers: [String: String] = [:]
                if let key = headerSafeClaimKey(claimKey) { headers[claimKeyHeader] = key }
                guard let body = try? registerPayload(
                    deviceID: server.flatMap { keys?.startedOverID(for: $0) } ?? deviceID,
                    name: name, userAgent: userAgent
                ) else { return nil }
                // Whether the Keychain could say what key goes with this
                // registration: one that couldn't be read sends none, and the
                // house's "that isn't this row's key" is then about the read,
                // not about the key.
                let unreadable: Bool = {
                    guard let keys, let server, case .failed = keys.keyHolding(at: server) else { return false }
                    return true
                }()
                guard let data = try? await client.raw(
                    method: "POST", path: "/api/devices/register", body: body,
                    timeout: timeout, headers: headers, onlyTo: server
                ) else { return nil }
                if let keys, let server {
                    switch DeviceKeyAnswer.of(data) {
                    case .lost:
                        // Not starting over (core-0131): the id and the key
                        // stay, and the phone says it needs an admin. Not
                        // when the Keychain couldn't be read (before or now):
                        // nothing was presented, and the key may well be
                        // there; the next registration asks again.
                        if unreadable { break }
                        if case .failed = keys.keyHolding(at: server) { break }
                        keys.setKeyLost(true, at: server)
                    case .ok, .minted:
                        keys.setKeyLost(false, at: server)
                    case .none:
                        break
                    }
                }
                // A minted key is kept even past the deadline: it is answered
                // once, and dropping it would cost this phone its chats at the
                // next start. Not for a server forgotten while it was out, and
                // never in place of a key the phone already holds there
                // (``DeviceKeyBook/rememberMintedKey(_:for:)``).
                if let keys, let server, case .minted(let key) = DeviceKeyAnswer.of(data),
                   (book?.forgetCount(for: server) ?? 0) == (forgets ?? 0) {
                    keys.rememberMintedKey(key, for: server)
                }
                guard stillInTime() else { return nil }
                if let book, let server, (try? DomovoiClient.decode(data, as: DeviceRow.self)) != nil {
                    rememberDeviceAnswer(book, server: server, data: data, forgetCount: forgets)
                }
                return data
            }
        }
        let data: Data?
        if let book { data = await book.line.run(send) } else { data = await send() }
        guard let data else { return nil }
        return try? DomovoiClient.decode(data, as: DeviceRow.self)
    }

    /// Rename this device. Throws, so the Settings panel can report the
    /// failure — this one is a person pressing a button, not a background
    /// upsert.
    public static func rename(
        with client: DomovoiClient,
        deviceID: String,
        name: String
    ) async throws(DomovoiError) -> DeviceRow {
        guard let body = try? renamePayload(name: name) else {
            throw DomovoiError.notPermitted("that name cannot be sent")
        }
        return try await client.patch("/api/devices/\(pathEscaped(deviceID))", body: body, as: DeviceRow.self)
    }

    /// A device id in a path, escaped as Android's `Uri.encode` escapes it:
    /// everything but the unreserved set and `!.~'()*`. A well-formed id has
    /// nothing in it that needs escaping except `:`, but an id is
    /// self-asserted and this is a path segment, so it is escaped anyway.
    ///
    /// The safe set is written out rather than taken from
    /// `CharacterSet.alphanumerics`, which is Unicode-wide: it contains "é",
    /// "д" and "٣", where Android's `Uri.encode` safe set is ASCII letters and
    /// digits plus `_-!.~'()*` and nothing else.
    ///
    /// **This is for the reader, not a fix.** The two spellings produce the
    /// same bytes today, because `addingPercentEncoding` encodes every scalar
    /// outside ASCII however generous the set is — measured, in
    /// `PlatformFactsTests` fact 5 — and the two sets' ASCII halves are
    /// identical. What the explicit set buys is that the Kotlin's safe set and
    /// this one can be compared by reading them, and that the day Foundation
    /// stops encoding non-ASCII for a set that admits it, this app does not
    /// start spelling device ids differently from the Android app.
    static let pathSafeCharacters = CharacterSet(
        charactersIn: "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-!.~'()*"
    )

    static func pathEscaped(_ text: String) -> String {
        text.addingPercentEncoding(withAllowedCharacters: pathSafeCharacters) ?? text
    }

    // ---- the name and the user agent ---------------------------------------

    /// "iPhone" rather than a model identifier — a SEED only; the real answer
    /// is whatever the person types in Settings.
    ///
    /// Android can be specific here, because `Build.MODEL` is "Pixel 8" and
    /// it may read it. iOS cannot be as specific honestly. `UIDevice.name`
    /// is the obvious source, and Apple's documentation for it says an app
    /// linked on or after iOS 16 gets the device's *model* name there unless
    /// it holds the user-assigned device name entitlement, which this app has
    /// no grounds to ask for. `sysctlbyname("hw.machine")` gives
    /// "iPhone15,2", which no person would recognise in a queue — the exact
    /// thing Android's comment says not to do ("Pixel 8" rather than
    /// "google/shiba"). So the seed is the plain model word, and the Settings
    /// field is the answer.
    ///
    /// Pure, and takes the model, so it is testable on a Mac with no UIKit.
    /// The app passes `UIDevice.current.model`.
    public static func suggestedDeviceName(model: String) -> String {
        let trimmed = model.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? "iPhone" : trimmed
    }

    /// Android sends `"Android 15; Pixel 8"`; this sends `"iOS 18.3; iPhone"`
    /// — same shape, so a roster row reads the same way whichever phone wrote
    /// it. The app passes `UIDevice.current.systemVersion` and
    /// `UIDevice.current.model`.
    public static func userAgent(systemVersion: String, model: String) -> String {
        "iOS \(systemVersion); \(suggestedDeviceName(model: model))"
    }

    // ---- when to ask -------------------------------------------------------

    /// Whether the shell may send this install's registration now: when the
    /// live connection is up (the server evidently lets this install in), or
    /// when it is paired.
    ///
    /// The second half matters because a paired install counts as shared
    /// until it has an answer (``isSharedScreen(answer:paired:)``), so it
    /// must be able to get one over plain HTTP while the socket is down — a
    /// proxy that doesn't pass WebSocket upgrades, say. Gated on the socket
    /// alone, such a phone would lose Chat and see "busy" for good. An
    /// unpaired install with no socket is not asked for: its registration
    /// would only be refused.
    public static func canRegister(connected: Bool, paired: Bool) -> Bool {
        connected || paired
    }

    /// Android re-asks every couple of minutes while the app is on screen.
    public static let reaskEveryMs: Int64 = 2 * 60 * 1000

    /// …and never twice inside this gap, however many things changed at once.
    public static let reaskGapMs: Int64 = 15 * 1000

    /// The most a registration may take, in all, inside the ``ClaimLine``
    /// (integration fix B2). The request's own idle timeout is set to it as
    /// well, so a server that never answers is let go of at the same time.
    public static let registerTimeoutSec: TimeInterval = 15

    /// The cadence rule, without the timer.
    ///
    /// Android hangs this on Compose: a `LaunchedEffect` keyed on the
    /// connection, the server and the token fires one register
    /// when any of them changes, and a second effect wakes every
    /// ``reaskEveryMs`` while the lifecycle is `STARTED` and registers if
    /// ``reaskGapMs`` has passed since the last ask. Nothing pushes an
    /// admin's shared-screen change, and a wall tablet never leaves Home, so
    /// the poll is how it is ever learnt.
    ///
    /// This batch has no UI to hang a timer on, so what is ported is the
    /// decision: given when it last asked and what has changed, should it ask
    /// now? I1-C drives it from the scene phase (iOS's counterpart of
    /// `repeatOnLifecycle(STARTED)`, and the reason the poll stops when the
    /// app leaves the screen on both phones).
    ///
    /// `reason` being `.changed` is Android's first effect — a new
    /// connection, server or token — and it still respects the gap, as
    /// Android's second effect does, because the two can fire together.
    public static func shouldRegister(
        now: Int64,
        lastAskedAt: Int64?,
        reason: ReaskReason,
        connected: Bool,
        paired: Bool
    ) -> Bool {
        guard canRegister(connected: connected, paired: paired) else { return false }
        guard let lastAskedAt else { return true }
        let since = now - lastAskedAt
        switch reason {
        case .changed: return since >= reaskGapMs
        case .onScreenTick: return since >= reaskEveryMs
        }
    }

    public enum ReaskReason: Equatable, Sendable {
        /// The connection came up, the server changed, or a token arrived.
        /// (Not whose the phone is: since 2026-11-12 that is the answer's,
        /// never the body's — ``registerPayload(deviceID:name:userAgent:)``.)
        case changed
        /// The on-screen poll woke up.
        case onScreenTick
    }

    // ---- the shared-screen answer ------------------------------------------

    /// The answer a device row gives.
    ///
    /// A row with no `shared_screen` at all comes from a web backend older
    /// than shared screens (V014), which cannot mark a device — so it is
    /// "no", never "unknown". (The web leaves such a row unanswered, which on
    /// a paired browser means "shared" forever; for a phone that would hide
    /// Chat for good the moment it met an older server.)
    public static func sharedScreenAnswer(_ row: DeviceRow) -> Bool {
        row.sharedScreen ?? false
    }

    /// What the launchers and Home treat this install as. `answer` is the
    /// server's last word (nil while it has never answered): a paired install
    /// with no answer yet may well be the kitchen tablet, so it counts as
    /// shared until the server says otherwise — the web's rule. An unpaired
    /// install can't learn (its registration would be refused), so it is
    /// never masked.
    public static func isSharedScreen(answer: Bool?, paired: Bool) -> Bool {
        answer ?? paired
    }
}

/// What this install tells the server about itself, as one value.
///
/// The three arguments of ``DeviceRegistry/register(with:book:server:deviceID:name:userAgent:)``
/// that are this install's, collected so that ``ShellModel``'s sender takes
/// one closure rather than three and so that the **two that cannot be read in
/// `DomovoiKit` at all**
/// have an obvious home. `name` and `userAgent` come from `UIDevice`
/// (``DeviceRegistry/suggestedDeviceName(model:)``,
/// ``DeviceRegistry/userAgent(systemVersion:model:)``), and this package does
/// not import UIKit — so the app reads them on the main actor and hands them
/// over, which is also what keeps the UIKit read out of a `Sendable` closure
/// that runs anywhere.
///
/// It carried a fourth, `ownerPersonID`, until 2026-11-12: whose phone this
/// is no longer rides on the registration (an app start must not undo a claim
/// made elsewhere), so it is not this install's to say. It is the server's
/// answer, kept per server by ``DeviceOwnerBook``.
public struct DeviceSelf: Equatable, Sendable {

    public let deviceID: String
    public let name: String
    public let userAgent: String

    public init(deviceID: String, name: String, userAgent: String) {
        self.deviceID = deviceID
        self.name = name
        self.userAgent = userAgent
    }
}

/// This install's device id: stable for the install, and **ours**.
///
/// Not `identifierForVendor`. Three reasons, in order of weight:
///
///  1. It is not ours to give the server. The same value identifies this
///     phone to every app Coders Farm ever ships, so handing it to the house
///     server makes the server's device roster a cross-app identifier; a
///     random id we mint ourselves tells the server only "this install".
///  2. Apple documents that it changes: the value is the same for every app
///     from one vendor on one device, and when the *last* of that vendor's
///     apps is deleted and one is installed again, the value is new. A
///     reinstall would therefore silently become a second device row, with
///     its own name and its own admin block — and an admin block that a
///     reinstall sheds is no block at all (API_REFERENCE: a block matches id
///     OR name for exactly this reason).
///  3. Android's id is its own too (`Prefs.deviceId`), and the id has to mean
///     the same kind of thing on both phones: one install, one row, renaming
///     it relabels its room-queue entries and an admin block on it covers
///     every feature.
///
/// Android mints `android-` plus **four** hex characters — 16 bits, so two
/// phones in one house collide with probability about 1 in 65,536 per pair,
/// and a collision means two phones sharing one row, one name and one block.
/// The server accepts `^[A-Za-z0-9][A-Za-z0-9._:-]{2,63}$`
/// (web/backend/api/devices.py), so there is room: this mints `ios-` plus
/// **sixteen** hex characters, 64 bits, 20 characters in all.
public enum DeviceIdentity {

    /// Where the id is kept. The app's is `UserDefaults`; a test's is a box.
    /// It is deliberately NOT the Keychain: the id is not a secret, and a
    /// Keychain item that outlives the app's own storage would resurrect an
    /// id whose server row the person had deliberately forgotten.
    public protocol Store: Sendable {
        func read() -> String?
        func write(_ deviceID: String)
    }

    /// The saved id, or a new one saved now. The only way the app gets one.
    public static func stable(in store: some Store) -> String {
        if let saved = store.read(), isWellFormed(saved) { return saved }
        let minted = mint()
        store.write(minted)
        return minted
    }

    /// `ios-` plus 64 bits of hex from the system's CSPRNG.
    public static func mint() -> String {
        var bytes = [UInt8](repeating: 0, count: 8)
        for index in bytes.indices { bytes[index] = UInt8.random(in: 0...255) }
        return "ios-" + bytes.map { String(format: "%02x", $0) }.joined()
    }

    /// `UserDefaults`, which is the app's store.
    ///
    /// In this module rather than in the app target so it is compiled and
    /// testable by `ios/scripts/pkgtest.sh` — `UserDefaults` is Foundation,
    /// and a store written beside `DomovoiApp` would be one more thing
    /// nothing checks.
    /// `@unchecked Sendable` with the reason, as the house rule asks:
    /// `UserDefaults` is not `Sendable` to the compiler, but Apple documents
    /// it as thread-safe ("the `UserDefaults` class is thread-safe"), the one
    /// stored property is a `let`, and the two methods below are the only
    /// things that touch it.
    public struct UserDefaultsStore: Store, @unchecked Sendable {

        /// The key. Android's is `Prefs.deviceId`; this one names the app so
        /// a shared suite could never collide.
        public static let key = "domovoi.deviceID"

        private let defaults: UserDefaults

        public init(defaults: UserDefaults = .standard) {
            self.defaults = defaults
        }

        public func read() -> String? { defaults.string(forKey: Self.key) }
        public func write(_ deviceID: String) { defaults.set(deviceID, forKey: Self.key) }
    }

    /// The server's own rule, so a malformed id is caught here rather than as
    /// a `400` the person cannot act on: a leading letter or digit, then 2 to
    /// 63 more of letters, digits, `.`, `_`, `:` or `-`.
    ///
    /// Written out over `utf8` rather than as a regular expression, like the
    /// rest of this module's parsing: `NSRegularExpression` is ICU, and its
    /// character classes take more than ASCII.
    public static func isWellFormed(_ deviceID: String) -> Bool {
        let bytes = Array(deviceID.utf8)
        guard (3...64).contains(bytes.count) else { return false }
        func isAlphanumeric(_ b: UInt8) -> Bool {
            (b >= 0x61 && b <= 0x7a) || (b >= 0x41 && b <= 0x5a) || (b >= 0x30 && b <= 0x39)
        }
        guard isAlphanumeric(bytes[0]) else { return false }
        for b in bytes.dropFirst() {
            let ok = isAlphanumeric(b) || b == 0x2e || b == 0x5f || b == 0x3a || b == 0x2d
            if !ok { return false }
        }
        return true
    }
}

// ===========================================================================
// "This is me" — whose phone this is, per server (2026-11-12)
// ===========================================================================
//
// `DeviceRegistry.kt` (Android a1e611b6) and MOBILE-HANDOFF-2026-11-12 §1.
// The server decides (web/backend/api/devices.py `claim_decision`), and every
// device answer — the registration's and the claim's — says who the phone
// belongs to: `owner_person_id` / `owner_person_name` / `owner_claimed_at`.
// That ANSWER is what the app stores and shows, per server, never what it
// asked for, so a refused claim is never shown as the owner. Only
// ``claimThisPhone(client:book:server:deviceID:personID:)`` ("this is me" /
// "not me", and Settings' "This phone belongs to") changes it.

/// The person a server says this phone is: `id` on THAT server, the name it
/// had in the answer, and when this phone itself last said "this is me" (nil
/// after an admin set it, or a claim from before keys). `DeviceOwner`.
public struct DeviceOwner: Equatable, Sendable, Codable {
    public let id: Int
    public let name: String
    public let claimedAt: String?
    /// This sign-in is confirmed, so the person's chats follow onto this
    /// phone (`chats_follow`, V133). Nil: the house doesn't say, or an answer
    /// stored before it did.
    public let chatsFollow: Bool?

    public init(id: Int, name: String = "", claimedAt: String? = nil, chatsFollow: Bool? = nil) {
        self.id = id
        self.name = name
        self.claimedAt = claimedAt
        self.chatsFollow = chatsFollow
    }
}

/// Where whose-phone-this-is and the claim key are kept, per server
/// (normalised address). ``DeviceOwnerBook`` in the app; the tests use the
/// same type over a ``SavedStateBox`` and an ``InMemoryKeychain``.
/// `ClaimBook` (`DeviceRegistry.kt`).
public protocol ClaimBook: AnyObject, Sendable {
    func deviceOwner(for server: String) -> DeviceOwner?
    func claimKey(for server: String) -> String?
    /// Read the owner and the key at `server` and write what `change` says,
    /// as ONE step: nothing else can write in between. `change` answers nil
    /// to leave both as they are.
    func update(for server: String, _ change: (DeviceOwner?, String?) -> (owner: DeviceOwner?, key: String?)?)
    func setSharedScreen(_ shared: Bool, for server: String)
    /// What `server` last said about this phone being a shared screen; nil
    /// before it has answered.
    func sharedScreen(for server: String) -> Bool?
    /// Registrations and claims go through this one at a time, so a stale
    /// answer can never land after a newer one (``ClaimLine``).
    var line: ClaimLine { get }
    /// How many times `server` has been forgotten. A call reads it before it
    /// goes out, and stores its answer only if it is unchanged
    /// (``update(for:ifForgetCountIs:_:)``): a forget runs outside the line,
    /// so without this a key minted in flight would be saved again after the
    /// forget took it (integration fix B1).
    func forgetCount(for server: String) -> Int
    /// ``update(for:_:)``, but only while `server` has not been forgotten
    /// since `count` was read — checked in the same step as the write.
    func update(
        for server: String,
        ifForgetCountIs count: Int,
        _ change: (DeviceOwner?, String?) -> (owner: DeviceOwner?, key: String?)?
    )
    /// ``setSharedScreen(_:for:)`` under the same rule.
    func setSharedScreen(_ shared: Bool, for server: String, ifForgetCountIs count: Int)
}

public extension ClaimBook {
    /// A book that is never forgotten (a test's wrapper) counts none.
    func forgetCount(for server: String) -> Int { 0 }

    func update(
        for server: String,
        ifForgetCountIs count: Int,
        _ change: (DeviceOwner?, String?) -> (owner: DeviceOwner?, key: String?)?
    ) {
        guard forgetCount(for: server) == count else { return }
        update(for: server, change)
    }

    func setSharedScreen(_ shared: Bool, for server: String, ifForgetCountIs count: Int) {
        guard forgetCount(for: server) == count else { return }
        setSharedScreen(shared, for: server)
    }

    /// Store `owner` (nil: nobody) as the phone's owner at `server`, and
    /// `claimKey` as the key it holds there (nil: none).
    func rememberDeviceOwner(_ owner: DeviceOwner?, claimKey: String?, for server: String) {
        update(for: server) { _, _ in (owner, claimKey) }
    }

    /// Drop the key at `server` **only if it is still the one that was
    /// sent** (compare-and-clear): a refusal of key K1 must not wipe a K2
    /// minted while the refused call was on its way.
    func dropClaimKey(ifStill sent: String?, for server: String) {
        update(for: server) { owner, held in held != nil && held == sent ? (owner, nil) : nil }
    }
}

/// One registration or claim at a time (security review of ba70c348,
/// finding 2).
///
/// Each call reads the key it sends, sends, and stores the answer; without a
/// line, a registration answer computed before a claim could land after the
/// claim that minted a new key and wipe it (the answer says nobody, and
/// nobody holds no key), and two overlapping claims would send the old key
/// twice. In line, every call starts from what the one before it stored.
/// One line for all servers: stricter than per server, and these calls are
/// rare.
public final class ClaimLine: Sendable {
    private let tail = Mutex<Task<Void, Never>?>(nil)

    public init() {}

    /// Set for the body of a ``run(_:)`` (and what it awaits).
    @TaskLocal static var inside = false

    /// Whether the caller is inside a line's body now.
    public static var isInside: Bool { inside }

    /// Run `body` after every call queued before it has finished.
    ///
    /// **Never from inside a body** (integration fix B3): the new call would
    /// queue behind the body that is waiting for it, and both would wait
    /// forever. That is a programming error, so it stops the app with a
    /// sentence that says so rather than hanging the claim buttons.
    public func run<T: Sendable>(_ body: @Sendable @escaping () async -> T) async -> T {
        precondition(
            !Self.inside,
            "ClaimLine.run was called from inside the line; it would wait for itself forever"
        )
        let mine: Task<T, Never> = tail.withLock { last in
            let previous = last
            let task = Task<T, Never> {
                await previous?.value
                return await Self.$inside.withValue(true) { await body() }
            }
            last = Task { _ = await task.value }
            return task
        }
        return await mine.value
    }
}

/// `work`, but given up after `seconds`: nil then, and whatever `work`
/// finishes with afterwards is thrown away (integration fix B2).
///
/// `work` is handed `stillInTime`, which it calls just before it **stores**
/// anything: true means it has the result slot and the deadline can no
/// longer pass it; false means the deadline already answered and nothing
/// may be written. So the line moves on at the deadline, and a late answer
/// can never be stored after a call queued behind it.
func withClaimDeadline<T: Sendable>(
    _ seconds: TimeInterval,
    _ work: @Sendable @escaping (_ stillInTime: @Sendable @escaping () -> Bool) async -> T?
) async -> T? {
    let slot = ClaimDeadlineSlot<T>()
    return await withCheckedContinuation { (waiter: CheckedContinuation<T?, Never>) in
        slot.state.withLock { $0.waiter = waiter }
        let job = Task {
            let out = await work { slot.take() }
            // Taken by `stillInTime`, or not yet by anyone: answer it.
            _ = slot.take()
            slot.answer(out)
        }
        Task {
            try? await Task.sleep(for: .seconds(seconds))
            if slot.take() {
                job.cancel()
                slot.answer(nil)
            }
        }
    }
}

/// The one result of a ``withClaimDeadline(_:_:)``: whichever side takes it
/// first answers the waiter; the other's answer goes nowhere.
private final class ClaimDeadlineSlot<T: Sendable>: Sendable {
    let state = Mutex<(taken: Bool, waiter: CheckedContinuation<T?, Never>?)>((false, nil))

    /// Take the slot; false when the other side already has.
    func take() -> Bool {
        state.withLock { s in
            if s.taken { return false }
            s.taken = true
            return true
        }
    }

    /// Hand `value` to the waiter, once.
    func answer(_ value: T?) {
        let waiter = state.withLock { s -> CheckedContinuation<T?, Never>? in
            let w = s.waiter
            s.waiter = nil
            return w
        }
        waiter?.resume(returning: value)
    }
}

/// The app's ``ClaimBook``: owners in `UserDefaults` (they are not secret —
/// the dashboard shows them to the household), claim keys in the Keychain
/// (``ClaimKeyVault``), shared-screen answers in memory (the shell re-asks
/// within seconds of every launch).
///
/// `@unchecked Sendable` with the reason the house rule asks for: every
/// mutable thing is behind the one `Mutex` — the Keychain and `UserDefaults`
/// writes included, so the cache and the stores cannot disagree — the
/// ``SavedState`` and the vault are `Sendable`, and ``changed`` is set once by
/// the shell before any call.
public final class DeviceOwnerBook: ClaimBook, @unchecked Sendable {

    /// Its own `UserDefaults` key, under the app's prefix, for the reason
    /// ``PlayerListenerStore/key`` gives about the shell's blob.
    public static let key = "domovoi.device.owners"

    private struct State {
        var owners: [String: DeviceOwner]
        /// Keys read from the Keychain so far; `.some(nil)` is "read, none".
        /// A read the Keychain FAILED is not cached, so it is asked again.
        var keys: [String: String?] = [:]
        var shared: [String: Bool] = [:]
        /// How many times each server was forgotten (``forgetCount(for:)``).
        var forgets: [String: Int] = [:]
    }

    private let place: any SavedState
    private let vault: ClaimKeyVault
    private let state: Mutex<State>
    /// Held only around ``place``'s write, never together with ``state``.
    private let saveLock = Mutex<Void>(())

    public let line = ClaimLine()

    /// Told after every change of owner, key or shared answer, off no
    /// particular thread. Carries nothing: a listener reads what it needs.
    public var changed: (@Sendable () -> Void)?

    public init(place: (any SavedState)? = nil, vault: ClaimKeyVault = ClaimKeyVault()) {
        let place = place ?? UserDefaultsSavedState(key: DeviceOwnerBook.key)
        self.place = place
        self.vault = vault
        let owners = place.read().flatMap { try? JSONDecoder().decode([String: DeviceOwner].self, from: $0) } ?? [:]
        self.state = Mutex(State(owners: owners))
    }

    private static func k(_ server: String) -> String { ServerCredentials.normalize(server) }

    public func deviceOwner(for server: String) -> DeviceOwner? {
        state.withLock { $0.owners[Self.k(server)] }
    }

    private func keyLocked(_ s: inout State, _ key: String) -> String? {
        keyReadLocked(&s, key).key
    }

    /// The key, and whether the Keychain FAILED to answer (as opposed to
    /// answering "none"). A failed read is not cached, so it is asked again.
    private func keyReadLocked(_ s: inout State, _ key: String) -> (key: String?, failed: Bool) {
        if let cached = s.keys[key] { return (cached, false) }
        switch vault.read(for: key) {
        case .key(let found):
            s.keys[key] = .some(found)
            return (found, false)
        case .none:
            s.keys[key] = .some(nil)
            return (nil, false)
        case .failed:
            return (nil, true)
        }
    }

    public func claimKey(for server: String) -> String? {
        let key = Self.k(server)
        guard !key.isEmpty else { return nil }
        return state.withLock { keyLocked(&$0, key) }
    }

    /// Whether a key is held for `server`, without handing the key out.
    public func holdsClaimKey(for server: String) -> Bool { claimKey(for: server) != nil }

    public func update(for server: String, _ change: (DeviceOwner?, String?) -> (owner: DeviceOwner?, key: String?)?) {
        write(for: server, ifForgetCountIs: nil, change)
    }

    public func forgetCount(for server: String) -> Int {
        state.withLock { $0.forgets[Self.k(server)] ?? 0 }
    }

    public func update(
        for server: String,
        ifForgetCountIs count: Int,
        _ change: (DeviceOwner?, String?) -> (owner: DeviceOwner?, key: String?)?
    ) {
        write(for: server, ifForgetCountIs: count, change)
    }

    private func write(
        for server: String,
        ifForgetCountIs count: Int?,
        _ change: (DeviceOwner?, String?) -> (owner: DeviceOwner?, key: String?)?
    ) {
        let key = Self.k(server)
        guard !key.isEmpty else { return }
        var ownerSaveNeeded = false
        let moved: Bool = state.withLock { s in
            // Forgotten since the caller read the count: its answer is stale
            // (integration fix B1). Checked in the same step as the write.
            if let count, (s.forgets[key] ?? 0) != count { return false }
            let ownerBefore = s.owners[key]
            let (keyBefore, readFailed) = keyReadLocked(&s, key)
            guard let next = change(ownerBefore, keyBefore) else { return false }
            let safe = headerSafeClaimKey(next.key)
            var moved = false
            if next.owner != ownerBefore {
                s.owners[key] = next.owner
                // The save is NOT made here. `UserDefaults.set` posts a
                // notification at once, on this thread, and SwiftUI's
                // observer of it waits for the update lock the main thread
                // holds while it renders: and the render reads
                // ``deviceOwner(for:)``, which waits for this lock. Found as a
                // frozen iPad (a house answering a registration with an owner
                // while Home was drawing the "who's using this phone" card).
                ownerSaveNeeded = true
                moved = true
            }
            // A read that FAILED is not "no key": the Keychain may still hold
            // one. When the answer is "no key", it is deleted anyway, or a key
            // the server no longer honours would come back on the next read
            // (integration fix B4).
            if safe != keyBefore || (safe == nil && readFailed) {
                vault.set(safe, for: key)
                s.keys[key] = .some(safe)
                moved = true
            }
            return moved
        }
        // Outside the state lock, for the reason above. One writer at a time,
        // each writing what the book holds NOW, so racing saves end on the
        // newest owners and never on a stale copy.
        if ownerSaveNeeded {
            saveLock.withLock { _ in
                if let blob = state.withLock({ try? JSONEncoder().encode($0.owners) }) { place.write(blob) }
            }
        }
        if moved { changed?() }
    }

    public func setSharedScreen(_ shared: Bool, for server: String) {
        writeShared(shared, for: server, ifForgetCountIs: nil)
    }

    public func setSharedScreen(_ shared: Bool, for server: String, ifForgetCountIs count: Int) {
        writeShared(shared, for: server, ifForgetCountIs: count)
    }

    private func writeShared(_ shared: Bool, for server: String, ifForgetCountIs count: Int?) {
        let key = Self.k(server)
        guard !key.isEmpty else { return }
        let moved = state.withLock { s -> Bool in
            if let count, (s.forgets[key] ?? 0) != count { return false }
            guard s.shared[key] != shared else { return false }
            s.shared[key] = shared
            return true
        }
        if moved { changed?() }
    }

    public func sharedScreen(for server: String) -> Bool? {
        state.withLock { $0.shared[Self.k(server)] }
    }

    /// The phone forgot `server`, or the machine at its address changed: its
    /// owner, its key and its shared-screen answer go
    /// (`Prefs.forgetServer`, `rememberDeviceOwner(url, null, null)`).
    /// Called from the store's one "server forgotten" signal
    /// (``ShellStore/notifyServerForgotten(to:)``).
    public func forget(server: String) {
        let key = Self.k(server)
        guard !key.isEmpty else { return }
        // Counted FIRST: a call already out read the count before it went,
        // and stores nothing once it has moved — so a key minted in flight
        // is never saved again after this (integration fix B1).
        state.withLock { $0.forgets[key, default: 0] += 1 }
        update(for: server) { _, _ in (nil, nil) }
        state.withLock { _ = $0.shared.removeValue(forKey: key) }
    }
}

/// What a device answer means for the phone at its server, or nil when the
/// answer says nothing about whose it is (a server from before V035).
///
/// The web's `DeviceIdentity.rememberOwner` rule (`ownerAnswer`,
/// `DeviceRegistry.kt`): the key comes once, in the answer to the claim
/// that minted it; a phone that is nobody's now, or whose person changed
/// without a new key (an admin set it), holds none.
public struct OwnerAnswer: Equatable, Sendable {
    public let owner: DeviceOwner?
    public let claimKey: String?
}

public func ownerAnswer(_ answer: [String: Any], before: DeviceOwner?, heldKey: String?) -> OwnerAnswer? {
    guard answer.keys.contains("owner_person_id") else { return nil }
    let id: Int? = {
        guard let n = answer["owner_person_id"] as? NSNumber, CFGetTypeID(n) != CFBooleanGetTypeID() else {
            return nil
        }
        return n.intValue
    }()
    let next = id.map {
        DeviceOwner(
            id: $0,
            name: answer["owner_person_name"] as? String ?? "",
            claimedAt: answer["owner_claimed_at"] as? String,
            chatsFollow: answer["chats_follow"] as? Bool
        )
    }
    let minted = headerSafeClaimKey(answer["claim_key"] as? String)
    let key: String?
    if let minted {
        key = minted
    } else if next == nil {
        key = nil
    } else if let before, before.id != next?.id {
        key = nil
    } else {
        key = heldKey
    }
    return OwnerAnswer(owner: next, claimKey: key)
}

/// Store what `data` (a device answer) says about the phone at `server` —
/// the server the call was made TO, read before it, never the active one
/// afterwards. `rememberDeviceAnswer` (`DeviceRegistry.kt`). The owner and
/// key are read and written as one step (``ClaimBook/update(for:_:)``).
///
/// `forgetCount`: ``ClaimBook/forgetCount(for:)`` as read before the call
/// went out. When given, nothing is stored if `server` was forgotten since
/// (integration fix B1).
public func rememberDeviceAnswer(_ book: any ClaimBook, server: String, data: Data, forgetCount: Int? = nil) {
    guard let row = try? JSONDecoder().decode(DeviceRegistry.DeviceRow.self, from: data),
          let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
    else { return }
    let shared = DeviceRegistry.sharedScreenAnswer(row)
    let change: (DeviceOwner?, String?) -> (owner: DeviceOwner?, key: String?)? = { owner, held in
        ownerAnswer(object, before: owner, heldKey: held).map { ($0.owner, $0.claimKey) }
    }
    if let forgetCount {
        book.setSharedScreen(shared, for: server, ifForgetCountIs: forgetCount)
        book.update(for: server, ifForgetCountIs: forgetCount, change)
    } else {
        book.setSharedScreen(shared, for: server)
        book.update(for: server, change)
    }
}

/// The server's refusals of a claim (the hand-off's table), by what the app
/// does about each. `ClaimRefusal` (`DeviceRegistry.kt`).
public enum ClaimRefusal: Equatable, Sendable {
    /// Another phone or browser already has the person: ask their devices
    /// (claim approval) or an admin.
    case takenByAnother
    /// This phone said "this is me" before claims had keys and can't prove
    /// it yet (`claim_needs_approval`): its device key needs a yes first,
    /// asked of the person's devices. The claim key is kept.
    case needsApproval
    /// Only an admin can do this one (`claim_needs_admin`).
    case needsAdmin
    /// The id in the path isn't this phone: a bug.
    case notThisDevice
    /// This phone named itself without the device key its row holds
    /// (`device_key_missing`, 1.5.1): no key went (an app too old to send
    /// it, or a Keychain that didn't answer), or one the house doesn't know.
    case keyMissing
    /// No claim key, or the wrong one: drop it, offer "this is me".
    case cantProve
    /// An admin marked this phone a shared screen.
    case sharedScreen
    /// The person (or the device row) is gone: refresh People.
    case gone
    case other
}

/// `claimRefusal` (`DeviceRegistry.kt`), clause for clause. The refusal's
/// `code` (claim approval, 1.5.0) is read first: `claimed_elsewhere` is
/// another device's person; without a code (an older server) the sentence
/// "already claimed by another phone or browser" still says it.
///
/// Any other code (`claim_blocked`, `too_many_requests`, a 409's
/// `claim_not_needed` or `claim_request_pending`) is its own refusal, said
/// in the house's words: only a 409 WITHOUT a code (an older server) reads
/// as a shared screen (as Android, core-0191).
public func claimRefusal(status: Int, detail: String?, code: String? = nil) -> ClaimRefusal {
    let d = detail ?? ""
    switch code {
    case "claimed_elsewhere": return .takenByAnother
    case "claim_needs_approval": return .needsApproval
    case "shared_screen": return .sharedScreen
    case "claim_key_required": return .cantProve
    case "claim_needs_admin": return .needsAdmin
    case ClaimCodes.deviceKeyMissing: return .keyMissing
    case nil: break
    default: return status == 404 ? .gone : .other
    }
    if status == 409 { return .sharedScreen }
    if status == 404 { return .gone }
    guard status == 403 else { return .other }
    if d.contains("already claimed by another phone or browser") { return .takenByAnother }
    if d.contains("only that phone or browser itself") { return .notThisDevice }
    if d.contains("can't prove it is") || d.contains("say \"this is me\" again") { return .cantProve }
    return .other
}

/// The refusal codes the claim route sends that this app branches on.
public enum ClaimCodes {
    public static let claimedElsewhere = "claimed_elsewhere"
    public static let needsApproval = "claim_needs_approval"
    public static let needsAdmin = "claim_needs_admin"
    /// A keyed device naming itself without its device key (1.5.1, server
    /// `devices.py` `_own_key_missing`), with `update_app`: true for a
    /// phone row ("Update the Domovoi app"), false for a browser.
    public static let deviceKeyMissing = "device_key_missing"
}

/// `update_app` of a `device_key_missing` refusal, false when absent.
public func claimUpdateApp(_ error: DomovoiError) -> Bool {
    (claimBody(error)?["update_app"] as? Bool) ?? false
}

/// The `code` of a refusal (`{detail, code}`, claim approval 1.5.0), or nil.
public func claimCode(_ error: DomovoiError) -> String? {
    claimBody(error)?["code"] as? String
}

/// The refusal's whole JSON body, or nil.
func claimBody(_ error: DomovoiError) -> [String: Any]? {
    guard let body = error.failure?.body, let data = body.data(using: .utf8) else { return nil }
    return (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
}

/// The `detail` sentence of a refusal, or nil. `apiDetail` (`DeviceRegistry.kt`).
public func claimDetail(_ error: DomovoiError) -> String? {
    guard let detail = jsonDetail(of: error.failure?.body)?.trimmingCharacters(in: .whitespacesAndNewlines),
          !detail.isEmpty
    else { return nil }
    return detail
}

/// "This is me" (`personID`) or "not me" (nil) for THIS phone at `server`:
/// `PUT /api/devices/{id}/person` with `X-Device-Id` and, **only when one is
/// held for `server`**, the claim key. `claimThisPhone` (`DeviceRegistry.kt`).
///
/// - In ``ClaimBook/line``: the key sent is read after every registration
///   and claim before this one has stored its answer, so two presses, or a
///   press and a registration, never cross.
/// - The key is read for `server` and the call goes only while `server` is
///   the active one (`onlyTo`), so a key minted by one house can never be
///   sent to another — not by a switch mid-call, and not by a redirect
///   (``RedirectPolicy`` strips the header on every hop).
/// - The answer is stored for `server` and returned: whose the phone is NOW,
///   which is what the caller shows.
/// - Throws the server's refusal unchanged (the caller shows its sentence,
///   ``claimDetail(_:)``). A refusal that says the phone can't prove whose it
///   is drops the stored key — only if it is still the key that was sent.
public func claimThisPhone(
    client: DomovoiClient,
    book: any ClaimBook,
    server: String,
    deviceID: String,
    personID: Int?
) async throws(DomovoiError) -> DeviceOwner? {
    try await claimThisPhoneAnswer(
        client: client, book: book, server: server, deviceID: deviceID, personID: personID
    ).owner
}

/// What a claim came to: whose the phone is now, and what the answer's row
/// said beside it (`"refresh": "full"`, `"admin_ended": true`), so the
/// caller runs the one full refresh the house asked for and no second one.
public struct ClaimAnswer: Equatable, Sendable {
    public let owner: DeviceOwner?
    public let refreshFull: Bool
    public let adminEnded: Bool
}

/// ``claimThisPhone(client:book:server:deviceID:personID:)`` with the
/// answer's flags, and `admin`: an admin session's headers (its Bearer)
/// when the person said "Sign in as admin" for a person another device
/// holds: the house's admin bypass on the claim route.
public func claimThisPhoneAnswer(
    client: DomovoiClient,
    book: any ClaimBook,
    server: String,
    deviceID: String,
    personID: Int?,
    admin: [String: String] = [:]
) async throws(DomovoiError) -> ClaimAnswer {
    let path = "/api/devices/\(DeviceRegistry.pathEscaped(deviceID))/person"
    let body: Data
    if let personID {
        body = Data("{\"person_id\":\(personID)}".utf8)
    } else {
        body = Data("{\"person_id\":null}".utf8)
    }
    let result: Result<ClaimAnswer, DomovoiError> = await book.line.run {
        // Read before the await, with the key: a forget while the call is
        // out makes its answer stale (integration fix B1).
        let forgets = book.forgetCount(for: server)
        let sent = book.claimKey(for: server)
        let data: Data
        do throws(DomovoiError) {
            data = try await client.raw(
                method: "PUT", path: path, body: body,
                headers: claimHeaders(deviceID: deviceID, claimKey: sent).merging(admin) { mine, _ in mine },
                onlyTo: server
            )
        } catch {
            if let status = error.failure?.status,
               claimRefusal(status: status, detail: claimDetail(error), code: claimCode(error)) == .cantProve {
                book.dropClaimKey(ifStill: sent, for: server)
            }
            return .failure(error)
        }
        guard (try? JSONSerialization.jsonObject(with: data)) is [String: Any] else {
            return .failure(.notDomovoi("that isn't Domovoi: the answer is not what this app understands"))
        }
        rememberDeviceAnswer(book, server: server, data: data, forgetCount: forgets)
        let row = try? DomovoiClient.decode(data, as: DeviceRegistry.DeviceRow.self)
        return .success(ClaimAnswer(
            owner: book.deviceOwner(for: server),
            refreshFull: row?.refreshFull ?? false,
            adminEnded: row?.adminEnded ?? false
        ))
    }
    return try result.get()
}
