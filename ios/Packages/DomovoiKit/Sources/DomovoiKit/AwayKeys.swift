import CryptoKit
import Foundation
import Security

// ===========================================================================
// Away chat's keys and its enrolment at home (1.5.0, AWAY-CHAT-WIRE §1).
// ===========================================================================
//
// At home, over the dashboard's API, the phone makes two X25519 key pairs —
// Tor's client authorization, and its Noise static key — keeps both private
// halves in the Keychain and sends the public halves, bound to its device key
// (`POST /api/away/enroll`). The answer is the house's away onion, its port
// and the house's away Noise key, which are kept beside the private keys and
// nowhere else.
//
// The Keychain item is this phone's alone: `WhenUnlockedThisDeviceOnly`
// (never in a backup, never on another device, unreadable while the phone is
// locked — away chat only runs on an open screen anyway) and never
// synchronised. It is wiped when away chat is turned off, when the server is
// forgotten or its identity changes (``ShellStore/notifyServerForgotten(to:)``),
// when the active server switches to another one, when the phone starts over
// at the server under a new device id (the house revokes on a key change),
// and when the house says the phone isn't enrolled any more.

/// The two key encodings the enrolment uses.
public enum AwayKeyCodec {

    private static let alphabet = Array("ABCDEFGHIJKLMNOPQRSTUVWXYZ234567".utf8)

    /// RFC 4648 base32, upper case, no padding: Tor's client-auth key form
    /// (32 bytes -> 52 characters).
    public static func base32(_ data: Data) -> String {
        var out = [UInt8]()
        var buffer = 0
        var bits = 0
        for byte in data {
            buffer = (buffer << 8) | Int(byte)
            bits += 8
            while bits >= 5 {
                out.append(alphabet[(buffer >> (bits - 5)) & 31])
                bits -= 5
            }
        }
        if bits > 0 { out.append(alphabet[(buffer << (5 - bits)) & 31]) }
        return String(decoding: out, as: UTF8.self)
    }

    /// Unpadded base64url (32 bytes -> 43 characters): the Noise keys' form.
    public static func base64url(_ data: Data) -> String {
        data.base64EncodedString()
            .replacingOccurrences(of: "+", with: "-")
            .replacingOccurrences(of: "/", with: "_")
            .replacingOccurrences(of: "=", with: "")
    }

    /// `size` bytes from unpadded base64url, or nil for any other shape
    /// (`domovoi/away/keys.py` `unb64url`).
    public static func unbase64url(_ text: String, size: Int) -> Data? {
        guard text.count == (size * 4 + 2) / 3,
              text.allSatisfy({ $0.isASCII && ($0.isLetter || $0.isNumber || $0 == "-" || $0 == "_") }) else { return nil }
        var b64 = text.replacingOccurrences(of: "-", with: "+").replacingOccurrences(of: "_", with: "/")
        while b64.count % 4 != 0 { b64 += "=" }
        guard let data = Data(base64Encoded: b64), data.count == size, base64url(data) == text else { return nil }
        return data
    }
}

/// What the phone holds for away chat at one server: its two private keys
/// and the enrolment's answer. Never printed: its description says only
/// which server.
public struct AwayEnrolment: Equatable, Sendable, Codable, CustomStringConvertible {
    /// The normalised server address it was made at.
    public let server: String
    public let torAuthPrivate: Data
    public let noisePrivate: Data
    public let onion: String
    public let port: Int
    public let houseNoisePublic: Data
    public let proto: Int

    public init(server: String, torAuthPrivate: Data, noisePrivate: Data, onion: String, port: Int,
                houseNoisePublic: Data, proto: Int) {
        self.server = ServerCredentials.normalize(server)
        self.torAuthPrivate = torAuthPrivate
        self.noisePrivate = noisePrivate
        self.onion = onion
        self.port = port
        self.houseNoisePublic = houseNoisePublic
        self.proto = proto
    }

    public var endpoint: AwayEndpoint { AwayEndpoint(onion: onion, port: port) }
    public var clientAuth: AwayClientAuthKey { AwayClientAuthKey(privateKey: torAuthPrivate) }
    public func noiseKey() throws(NoiseError) -> NoiseKeyPair { try NoiseKeyPair(privateKey: noisePrivate) }

    public var description: String { "AwayEnrolment(\(server))" }
}

/// The real Keychain for the away keys: `WhenUnlockedThisDeviceOnly`, never
/// synchronised, in the data-protection keychain. ``SystemKeychain`` with a
/// stricter class than the household token's (that one must be readable by a
/// room in the background; this is read only on an open chat screen).
public struct AwayKeychain: KeychainItems {
    public static let service = "org.codersfarm.domovoi.away-keys"

    /// The Keychain service the items are filed under. The away keys' own by
    /// default; the away outbox's sealing key (``KeychainAwayKeptSealer``) is
    /// filed under its own service in this same class, so the two are never
    /// one item and never differ in protection.
    private let service: String

    public init(service: String = AwayKeychain.service) {
        self.service = service
    }

    private func query(account: String) -> [String: Any] {
        [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
            kSecUseDataProtectionKeychain as String: true,
        ]
    }

    /// What an item is added with. A function so a test can pin it.
    func addAttributes(account: String, secret: Data) -> [String: Any] {
        var attributes = query(account: account)
        attributes[kSecAttrAccessible as String] = kSecAttrAccessibleWhenUnlockedThisDeviceOnly
        attributes[kSecAttrSynchronizable as String] = false
        attributes[kSecValueData as String] = secret
        return attributes
    }

    public func set(_ secret: Data, account: String) throws {
        // Delete then add, so the item always carries this class (an update
        // keeps the class it was made with).
        try remove(account: account)
        let added = SecItemAdd(addAttributes(account: account, secret: secret) as CFDictionary, nil)
        guard added == errSecSuccess else { throw TokenVaultError.keychain(added) }
    }

    public func get(account: String) throws -> Data? {
        var attributes = query(account: account)
        attributes[kSecAttrSynchronizable as String] = kSecAttrSynchronizableAny
        attributes[kSecReturnData as String] = true
        attributes[kSecMatchLimit as String] = kSecMatchLimitOne
        var result: CFTypeRef?
        let status = SecItemCopyMatching(attributes as CFDictionary, &result)
        if status == errSecItemNotFound { return nil }
        guard status == errSecSuccess else { throw TokenVaultError.keychain(status) }
        return result as? Data
    }

    public func remove(account: String) throws {
        var attributes = query(account: account)
        attributes[kSecAttrSynchronizable as String] = kSecAttrSynchronizableAny
        let status = SecItemDelete(attributes as CFDictionary)
        guard status == errSecSuccess || status == errSecItemNotFound else { throw TokenVaultError.keychain(status) }
    }
}

/// Where the away enrolment rests: one Keychain item (one enrolment at a
/// time, for the server it was made at), and a flag beside it, outside the
/// Keychain, saying the house must be asked about it next time at home
/// (§8 item 8).
public final class AwayKeyStore: @unchecked Sendable {
    // @unchecked: every mutable thing is behind `lock`; `items` and `place`
    // are Sendable stores.

    static let account = "enrolment"
    /// What this phone pinned about the house's DAC2 (``AwayPqPin``): its own
    /// item, so a pin can't make an old enrolment unreadable, and every wipe
    /// and every new enrolment takes it away.
    static let pinAccount = "pq-pin"

    private let items: any KeychainItems
    private let flags: any SavedState
    private let lock = NSLock()
    private var cached: AwayEnrolment??
    private var wipes = 0
    private var lastActive: String?

    /// Wall-clock seconds since 1970, for when the house last said it was
    /// getting ready: that has to outlive the app, so the monotonic
    /// ``AwayClock`` can't carry it. Tests set it.
    public var wallClock: @Sendable () -> Double = { Date().timeIntervalSince1970 }

    /// Told after the enrolment comes or goes.
    public var changed: (@Sendable () -> Void)?

    public init(items: any KeychainItems = InMemoryKeychain(), flags: any SavedState = SavedStateBox()) {
        self.items = items
        self.flags = flags
    }

    /// The app's: the real Keychain, and `UserDefaults` for the flags. On the
    /// first launch of an install, keys left in the Keychain by an earlier
    /// install are wiped before anything reads them
    /// (``wipeIfFreshInstall(mark:)``).
    public static func forApp(
        installMark: any SavedState = UserDefaultsSavedState(key: AwayKeyStore.installMarkKey)
    ) -> AwayKeyStore {
        let store = AwayKeyStore(items: AwayKeychain(), flags: UserDefaultsSavedState(key: "domovoi.away.flags"))
        store.wipeIfFreshInstall(mark: installMark)
        return store
    }

    /// The `UserDefaults` key that says this install has launched before.
    public static let installMarkKey = "domovoi.away.installed"

    /// Deleting the app removes its `UserDefaults` but **not** its Keychain
    /// items, so a reinstall that added the same address again would find
    /// away chat's keys and come back enrolled. With no mark (a fresh
    /// install, or one whose data was cleared), the keys go and the mark is
    /// written. A Keychain that refused the removal (locked) leaves the mark
    /// unwritten, so the next launch tries again. Only away chat's keys: the
    /// device key, the claim keys and the household token are left as they
    /// are (the token vault keeps its token across a reinstall on purpose).
    public func wipeIfFreshInstall(mark: any SavedState) {
        guard mark.read() == nil else { return }
        lock.lock()
        let removed: Bool
        do {
            try items.remove(account: Self.account)
            _ = try? items.remove(account: Self.pinAccount)
            cached = .some(nil)
            removed = true
        } catch {
            cached = nil
            removed = false
        }
        lock.unlock()
        guard removed else { return }
        setFlags(Flags())
        mark.write(Data("1".utf8))
    }

    /// The enrolment, whichever server it is for.
    ///
    /// Only an answer is cached: the item, or "there is none". A Keychain
    /// that can't be read right now (a locked phone,
    /// `errSecInteractionNotAllowed`, core-0078 should-fix 2) is nil for
    /// this read and asked again on the next one, never kept as "not
    /// enrolled".
    public var enrolment: AwayEnrolment? {
        lock.lock()
        defer { lock.unlock() }
        if let cached { return cached }
        let data: Data?
        do {
            data = try items.get(account: Self.account)
        } catch {
            return nil
        }
        let read = data.flatMap { try? JSONDecoder().decode(AwayEnrolment.self, from: $0) }
        cached = .some(read)
        return read
    }

    /// The enrolment for `server`, or nil.
    public func enrolment(for server: String) -> AwayEnrolment? {
        guard let e = enrolment, e.server == ServerCredentials.normalize(server), !e.server.isEmpty else { return nil }
        return e
    }

    /// Keep it (replacing any other). False when the Keychain didn't take it.
    ///
    /// The keys are written FIRST, then the pin is swapped (R8F-IOS-KEEP-1):
    /// a write that fails leaves the old keys, their pin and their flags as
    /// they were, never a phone with keys and no pin.
    @discardableResult
    public func keep(_ enrolment: AwayEnrolment) -> Bool {
        guard let data = try? JSONEncoder().encode(enrolment) else { return false }
        lock.lock()
        do {
            try items.set(data, account: Self.account)
        } catch {
            // Unknown what the Keychain holds now: read it again next time.
            cached = nil
            lock.unlock()
            return false
        }
        cached = .some(enrolment)
        // Enrolling again at home starts over: no pin carries across. (A
        // pin is also bound to the enrolment it was seen for, so one that
        // outlives a failed remove is never read for the new keys.)
        _ = try? items.remove(account: Self.pinAccount)
        lock.unlock()
        setFlags(Flags())
        // New keys: what a copy was sealed for the old ones can't be read, and goes now.
        keysRemoved?()
        changed?()
        return true
    }

    /// Moves on every wipe, and on every signal that would have wiped keys
    /// had there been any (the server forgotten, a start-over under a new
    /// device id, another active server). An enrolment reads it before its
    /// request and keeps nothing if it moved meanwhile (R7-TOR-1 delta item
    /// 5): an answer that lands after the token went, or after the person
    /// started fresh, is not kept afterwards.
    public var wipeCount: Int {
        lock.lock()
        defer { lock.unlock() }
        return wipes
    }

    private func bumpWipes() {
        lock.lock()
        wipes &+= 1
        lock.unlock()
    }

    /// Told when a house is gone for away chat: its keys were wiped because
    /// the person turned chat from away off, forgot the server or its token,
    /// the token changed, the phone started over, or a re-check found no
    /// enrolment (the app wires it to the unsent-message store, which wipes
    /// that house's messages: ``AwayKeptStore/forget(_:)``). Not told when
    /// the keys go to be set up again or because another server became the
    /// active one: those are not the person turning chat off.
    public var houseGone: (@Sendable (String) -> Void)?

    /// Told whenever the keys themselves are removed, for any reason (the
    /// saved chat copy goes with them).
    public var keysRemoved: (@Sendable () -> Void)?

    /// Told when the house says away chat is turned off there (its goodbye
    /// `away_off`, or a status read that says so), with the keys staying. The
    /// app wires it to the saved chat copy, which goes: with chat off at the
    /// house, what was kept on the phone is not for anyone to read.
    public var houseAwayOff: (@Sendable (String) -> Void)?

    /// Wipe the keys, whatever server they are for.
    /// False when the Keychain kept them (R7F-IOS-ID-5): the app reads none
    /// either way, and a person's own wipe says so.
    @discardableResult
    public func wipe() -> Bool {
        let house = enrolment?.server
        let removed = wipeKeys()
        // What the house said about chat being off goes with its keys.
        if let house { setNote(nil, server: house) }
        if let house { houseGone?(house) }
        return removed
    }

    @discardableResult
    private func wipeKeys() -> Bool {
        lock.lock()
        wipes &+= 1
        let removed = (try? items.remove(account: Self.account)) != nil
        _ = try? items.remove(account: Self.pinAccount)
        cached = .some(nil)
        lock.unlock()
        keysRemoved?()
        changed?()
        return removed
    }

    /// Wipe them if they are `server`'s. The wipe signal counts either way
    /// (``wipeCount``): an enrolment at `server` still on its way has no keys
    /// here yet, and must not keep them once it lands. `keepMessages`: the
    /// keys go to be made again (the at-home check found keys that weren't
    /// this phone's); the unsent messages stay.
    @discardableResult
    public func wipe(server: String, keepMessages: Bool = false) -> Bool {
        // The house is gone for away chat even when no keys were left here
        // (a message may outlive them).
        setNote(nil, server: server)
        if !keepMessages { houseGone?(ServerCredentials.normalize(server)) }
        guard enrolment(for: server) != nil else {
            bumpWipes()
            return true
        }
        return wipeKeys()
    }

    /// The active server is now `server`: keys made at any other go, and a
    /// move to another server counts as a wipe (``wipeCount``), so an
    /// enrolment begun before a switch away and back is not kept.
    public func activeServerIs(_ server: String) {
        let now = ServerCredentials.normalize(server)
        lock.lock()
        let moved = lastActive != nil && lastActive != now
        lastActive = now
        lock.unlock()
        if let e = enrolment, e.server != now {
            // Another house became the active one: its keys go (one
            // enrolment at a time), but the person did not turn chat off.
            wipeKeys()
        } else if moved {
            bumpWipes()
        }
    }

    // MARK: the DAC2 pin

    /// A pin is kept for ONE enrolment: `owner` names it (a hash of the
    /// phone's Noise private key, never the key). A pin left behind by an
    /// enrolment that was replaced or wiped, because the Keychain wouldn't
    /// delete it, is not read: it can't carry a commitment across a new
    /// enrolment.
    private struct PinRecord: Codable {
        var server: String
        var owner: String
        var pin: AwayPqPin
        /// Whether the last connection that completed used DAC2 (true) or
        /// DAC1 (false); nil: none yet. Cleared with the pin.
        var last: Bool?
        /// The pin is broken (a pinned house closed DAC2 unanswered, or
        /// the home check saw a v1 document or another commitment).
        var broken: Bool?
        /// The home check saw a signed v1 document from a house that is
        /// 1.6.0 or later: its own DAC2 self-check failed. Set with or
        /// without ``broken`` (an unpinned house has nothing to break);
        /// cleared with it, by a v2 document at home or a DAC2 connection.
        var houseCheckFailed: Bool?
    }

    private static func owner(of enrolment: AwayEnrolment) -> String {
        Data(SHA256.hash(data: Data("domovoi-away-pin".utf8) + enrolment.noisePrivate)).prefix(16)
            .map { String(format: "%02x", $0) }.joined()
    }

    /// What the Keychain says about the pin record, three ways. A read that
    /// ERRORS (a locked phone, `errSecInteractionNotAllowed`, anything but
    /// `errSecItemNotFound`) is ``failed``, never ``notFound``: nothing may
    /// treat the house as unpinned, say DAC1 to it, accept a v1 document from
    /// it or write a record built from it on that.
    private enum RecordRead {
        case found(PinRecord)
        /// No item (or one that isn't for this enrolment, or unreadable as
        /// a record): truly nothing pinned.
        case notFound
        case failed
    }

    /// The pin as the connect and the home check must read it.
    public enum PinRead: Equatable, Sendable {
        case unpinned
        case pinned(AwayPqPin)
        /// The Keychain could not be read right now: unknown, never "none".
        case unavailable
    }

    /// What is pinned for `server`'s house, three ways (see ``PinRead``).
    public func pinRead(for server: String) -> PinRead {
        guard let e = enrolment(for: server) else { return .unpinned }
        lock.lock()
        defer { lock.unlock() }
        switch readRecord(e) {
        case .found(let r): return .pinned(r.pin)
        case .notFound: return .unpinned
        case .failed: return .unavailable
        }
    }

    /// What is pinned for `server`'s house, or nil. For display and tests
    /// only: nil is also what an unreadable Keychain gives, so no decision
    /// about DAC1, a v1 document or a write may rest on it (use
    /// ``pinRead(for:)``).
    public func pqPin(for server: String) -> AwayPqPin? {
        if case .pinned(let pin) = pinRead(for: server) { return pin }
        return nil
    }

    private func readRecord(_ e: AwayEnrolment) -> RecordRead {
        let data: Data?
        do {
            data = try items.get(account: Self.pinAccount)
        } catch {
            AwayLog.pinUnreadable()
            return .failed
        }
        guard let data,
              let record = try? JSONDecoder().decode(PinRecord.self, from: data),
              record.server == e.server, record.owner == Self.owner(of: e) else { return .notFound }
        return .found(record)
    }

    /// Pin "this house speaks DAC2" and `commitment`, from a document the
    /// house signed and this phone verified. Sticky: the commitment of first
    /// sight stays, another one is refused (``AwaySigned/Failure/commitmentChanged``).
    /// Only for the server this phone holds keys for. Returns the refusal, or
    /// nil when it is pinned. A pin the Keychain wouldn't take is logged and
    /// asked again by the next document.
    @discardableResult
    public func pinSeen(commitment: String, server: String) -> AwaySigned.Failure? {
        guard let e = enrolment(for: server) else { return nil }
        lock.lock()
        defer { lock.unlock() }
        let record: PinRecord?
        switch readRecord(e) {
        case .failed: return nil   // nothing is written from a failed read
        case .found(let r): record = r
        case .notFound: record = nil
        }
        let held = record?.pin ?? AwayPqPin()
        let next: AwayPqPin
        do {
            next = try held.seeing(commitment: commitment)
        } catch {
            return error
        }
        var updated = record ?? PinRecord(server: e.server, owner: Self.owner(of: e), pin: next)
        updated.pin = next
        writeRecord(updated)
        return nil
    }

    /// A DAC2 handshake with `server`'s house completed: it speaks DAC2, so
    /// this phone never says DAC1 to it again. True when that is stored (or
    /// already was); false when the Keychain wouldn't be read or written
    /// (R8M-PHONES-6): the caller must not use that session.
    @discardableResult
    public func pinHandshake(server: String) -> Bool {
        guard let e = enrolment(for: server) else { return true }
        lock.lock()
        defer { lock.unlock() }
        let record: PinRecord?
        switch readRecord(e) {
        case .failed: return false
        case .found(let r): record = r
        case .notFound: record = nil
        }
        let held = record?.pin ?? AwayPqPin()
        guard !held.speaks else { return true }
        var updated = record ?? PinRecord(server: e.server, owner: Self.owner(of: e), pin: held)
        updated.pin = held.afterHandshake()
        return writeRecord(updated)
    }

    @discardableResult
    private func writeRecord(_ record: PinRecord) -> Bool {
        guard let data = try? JSONEncoder().encode(record),
              (try? items.set(data, account: Self.pinAccount)) != nil else {
            AwayLog.pinNotKept()
            return false
        }
        return true
    }

    // MARK: what the last away connection used (the settings card's line)

    /// What the card needs for `server`: whether the last completed
    /// connection used DAC2 (nil: none yet) and whether the pin is broken.
    /// Per enrolment: it goes with the pin on forget, turn off and a fresh
    /// enrolment.
    public func pqLink(for server: String) -> (lastDAC2: Bool?, broken: Bool, houseCheckFailed: Bool) {
        guard let e = enrolment(for: server) else { return (nil, false, false) }
        lock.lock()
        defer { lock.unlock() }
        // Display only: an unreadable record shows nothing.
        guard case .found(let r) = readRecord(e) else { return (nil, false, false) }
        return (r.last, r.broken == true, r.houseCheckFailed == true)
    }

    /// A connection really completed with DAC2 (true) or DAC1 (false). A
    /// DAC2 one also clears a broken pin.
    public func recordConnection(server: String, dac2: Bool) {
        update(server) { r in
            r.last = dac2
            if dac2 { r.broken = nil; r.houseCheckFailed = nil }
        }
    }

    /// What broke a pin.
    public enum PinBreak: Equatable, Sendable {
        /// A close seen only away (closed before message 2).
        case awayClose
        /// The home check's signed v1 document. `houseCheckFailed`: the house
        /// is 1.6.0 or later, so its own start-up DAC2 check failed.
        case homeV1Document(houseCheckFailed: Bool)
        /// The home check saw another commitment.
        case homeCommitmentChanged
    }

    /// A pinned house no longer speaks DAC2 (closed before message 2, a
    /// signed v1 document, or another commitment at the home check). The
    /// cause is kept with it: it decides the card's wording. A later away-only
    /// close doesn't take a known home-check cause away.
    public func markPinBroken(server: String, cause: PinBreak = .awayClose) {
        update(server) { r in
            r.broken = true
            switch cause {
            case .awayClose: break
            case .homeV1Document(let failed): r.houseCheckFailed = failed ? true : nil
            case .homeCommitmentChanged: r.houseCheckFailed = nil
            }
        }
    }

    /// An UNPINNED house is 1.6.0 or later and signed a v1 document at the
    /// home check: its own DAC2 self-check failed.
    public func markHouseCheckFailed(server: String) {
        update(server) { $0.houseCheckFailed = true }
    }

    /// A passing home check verified a v2 document on a house whose pin was
    /// broken (or whose own check had failed): back to nothing known, until
    /// the next real DAC2 connection.
    public func clearPinBroken(server: String) {
        update(server) { r in
            guard r.broken == true || r.houseCheckFailed == true else { return }
            if r.broken == true { r.last = nil }
            r.broken = nil
            r.houseCheckFailed = nil
        }
    }

    private func update(_ server: String, _ change: (inout PinRecord) -> Void) {
        guard let e = enrolment(for: server) else { return }
        lock.lock()
        defer { lock.unlock() }
        var record: PinRecord
        switch readRecord(e) {
        case .found(let r): record = r
        case .notFound: record = PinRecord(server: e.server, owner: Self.owner(of: e), pin: AwayPqPin())
        case .failed: return   // never start from an empty record on a failed read
        }
        let before = record
        change(&record)
        if record.last != before.last || record.broken != before.broken
            || record.houseCheckFailed != before.houseCheckFailed { writeRecord(record) }
    }

    // MARK: flags (not secret)

    struct Flags: Codable, Equatable {
        /// A connect met silence: ask `GET /api/away/status` next time home.
        var recheck: String?
        /// The house said this phone isn't enrolled any more (the keys are
        /// gone): the chat says so away, and Settings offers to set it up.
        var lapsed: String?
        /// The house's last word on its onion for this phone wasn't `ready`
        /// (B1): the chat says it is getting ready and keeps connecting.
        var gettingReady: String?
        /// When the house said so (wall clock). Nil on a flag kept by an
        /// older build: that counts as expired.
        var gettingReadyAt: Double?
        /// An unsigned status said `enrolled: false` while this phone holds
        /// keys there (R7F-IOS-ID-1): the keys are KEPT (an unsigned answer
        /// never destroys them) and Settings says it may not be set up any
        /// more. Only the person's "Set up again" or "Turn off" wipes them.
        var maybeLapsed: String?
        /// The house's last word that chat is off here (its goodbye, or its
        /// status read at home), kept across launches so a conversation
        /// opened with nothing running still says why (1.6.2; Android's
        /// `prefs.awayNotes`). `noteServer` is the house it was said by.
        var note: String?
        var noteServer: String?
    }

    func readFlags() -> Flags {
        flags.read().flatMap { try? JSONDecoder().decode(Flags.self, from: $0) } ?? Flags()
    }

    func setFlags(_ f: Flags) {
        if let data = try? JSONEncoder().encode(f) { flags.write(data) }
    }

    /// The saved note for `server`, if any (``setNote(_:server:)``).
    public func note(_ server: String) -> String? {
        let f = readFlags()
        return f.noteServer == ServerCredentials.normalize(server) ? f.note : nil
    }

    /// Keep what the house last said about chat being off, or forget it (nil).
    /// Cleared by a connection that worked, and when the keys come or go.
    public func setNote(_ note: String?, server: String) {
        var f = readFlags()
        let want = ServerCredentials.normalize(server)
        if let note {
            guard f.note != note || f.noteServer != want else { return }
            f.note = note
            f.noteServer = want
        } else {
            // Only this house's note is this house's to clear.
            guard f.note != nil, f.noteServer == want || ServerCredentials.isBlank(server) else { return }
            f.note = nil
            f.noteServer = nil
        }
        setFlags(f)
    }

    /// A connect to `server` met silence then a close.
    public func markRecheck(_ server: String) {
        var f = readFlags()
        f.recheck = ServerCredentials.normalize(server)
        setFlags(f)
    }

    public func needsRecheck(_ server: String) -> Bool { readFlags().recheck == ServerCredentials.normalize(server) }

    public func clearRecheck() {
        var f = readFlags()
        f.recheck = nil
        setFlags(f)
    }

    /// The house no longer has this phone enrolled at `server`.
    public func markLapsed(_ server: String) {
        var f = readFlags()
        f.lapsed = ServerCredentials.normalize(server)
        f.recheck = nil
        setFlags(f)
        wipe()
    }

    public func lapsed(_ server: String) -> Bool { readFlags().lapsed == ServerCredentials.normalize(server) }

    /// An unsigned `enrolled: false` for `server`: noted, the keys kept.
    public func markMaybeLapsed(_ server: String) {
        var f = readFlags()
        f.maybeLapsed = ServerCredentials.normalize(server)
        f.recheck = nil
        setFlags(f)
    }

    public func maybeLapsed(_ server: String) -> Bool { readFlags().maybeLapsed == ServerCredentials.normalize(server) }

    /// The house says it has this phone enrolled again.
    public func clearMaybeLapsed() {
        var f = readFlags()
        guard f.maybeLapsed != nil else { return }
        f.maybeLapsed = nil
        setFlags(f)
    }

    /// The house said its onion isn't ready for this phone yet (`state` not
    /// `ready`), or that it is (`ready`, or a connection that worked). A nil
    /// state says nothing and changes nothing.
    public func noteState(_ state: String?, server: String) {
        guard let state else { return }
        var f = readFlags()
        let want = AwayStatus.gettingReady(state) ? ServerCredentials.normalize(server) : nil
        // Every "not ready" word from the house is fresh: the window runs
        // from it. A flag that is already right changes only for that.
        let at: Double? = want == nil ? nil : wallClock()
        guard f.gettingReady != want || want != nil else { return }
        f.gettingReady = want
        f.gettingReadyAt = at
        setFlags(f)
    }

    /// When the house last said it was getting ready, never later than now (a
    /// time in the future, or a clock that jumped back, is stored as now); nil
    /// for no flag, or a flag with no time (kept by an older build).
    func gettingReadySince(_ server: String) -> Double? {
        let f = readFlags()
        guard f.gettingReady == ServerCredentials.normalize(server), let at = f.gettingReadyAt, at.isFinite else { return nil }
        let now = wallClock()
        guard at > now else { return at }
        // Future-dated: kept as now, so the window runs from here and ends
        // (rather than sliding on with the clock).
        var fixed = f
        fixed.gettingReadyAt = now
        setFlags(fixed)
        return now
    }

    /// The house said away chat is off (or the internet is): it isn't
    /// publishing anything, so no "getting ready" is kept.
    public func clearGettingReady(server: String) {
        var f = readFlags()
        guard f.gettingReady != nil else { return }
        f.gettingReady = nil
        f.gettingReadyAt = nil
        setFlags(f)
    }

    /// A connection to `server`'s onion worked: it is ready.
    public func connected(_ server: String) { noteState("ready", server: server) }

    public func gettingReady(_ server: String) -> Bool {
        readFlags().gettingReady == ServerCredentials.normalize(server)
    }
}

// MARK: - the three routes

/// What the house says about away chat (`GET /api/away/status`).
public struct AwayStatus: Equatable, Sendable {
    /// `on`, `away_off` or `internet_off`.
    public let house: String
    public let enrolled: Bool
    /// `ready`, `publishing`, `starting` (or a later one), or nil: no answer.
    public let state: String?
    /// Whole seconds until the onion should be out, while `publishing`
    /// (core-0107): nil otherwise, and from a house before that.
    public let secondsLeft: Int?

    /// What the house's signed status said about this phone's keys
    /// (R7-TOR-1 §4).
    public let keys: AwayKeysCheck

    /// The SIGNED status's `"calls"` (1.6.0): 1 while the house carries calls
    /// from away. Read only from a document this phone verified as its own
    /// (``keys`` is ``AwayKeysCheck/ours``); 0 otherwise. Away calling shows
    /// only with this AND `call.listen`'s `"audio": true` (``AwayCallGate``).
    public let calls: Int

    /// The verified status document's `pq_id_commitment` (v2): the house
    /// speaks DAC2. Nil for a v1 document, an unsigned one or one that
    /// didn't verify.
    public let pqCommitment: String?

    /// Why a v2-pinned house's status was refused (``AwaySigned/Failure/downgrade``
    /// or ``AwaySigned/Failure/commitmentChanged``), when that was why. Settings
    /// says the house needs updating for the first.
    public let pqRefusal: AwaySigned.Failure?

    /// The status document verified, was this phone's own (its device id) and
    /// is v1 (no `pq_id_commitment`). From a house that is 1.6.0 or later,
    /// that means its start-up DAC2 self-check failed.
    public let signedV1: Bool

    public init(house: String, enrolled: Bool, state: String?, secondsLeft: Int? = nil,
                keys: AwayKeysCheck = .none, calls: Int = 0, pqCommitment: String? = nil,
                pqRefusal: AwaySigned.Failure? = nil, signedV1: Bool = false) {
        self.signedV1 = signedV1
        self.pqCommitment = pqCommitment
        self.pqRefusal = pqRefusal
        self.house = house
        self.enrolled = enrolled
        self.state = state
        self.secondsLeft = secondsLeft
        self.keys = keys
        self.calls = calls
    }

    /// An answer's `seconds_left`: a whole number, never below 0; nil when it
    /// is null or missing.
    static func secondsLeft(in object: [String: Any]) -> Int? {
        HouseSeconds.whole(object["seconds_left"])
    }

    /// The house's onion isn't ready for this phone yet (B1, core-0078): any
    /// state but `ready` — `starting`, `publishing` and any state this build
    /// doesn't know — means "getting ready"; nil means the house didn't say.
    public var gettingReady: Bool { AwayStatus.gettingReady(state) }

    public static func gettingReady(_ state: String?) -> Bool {
        guard let state else { return false }
        return state != "ready"
    }
}

/// What a status answer proved about the keys the house holds for this phone
/// (R7-TOR-1 §4, and the binding change 3).
public enum AwayKeysCheck: Equatable, Sendable {
    /// Nothing to check: not enrolled, or this phone holds no keys there.
    case none
    /// Signed by the pinned identity, over this phone's challenge: the house
    /// holds exactly the keys this phone made.
    case ours
    /// Signed by the pinned identity, over this phone's challenge: the house
    /// holds keys this phone did NOT make for it (an impostor's, enrolled
    /// during an attack). The app drops them and enrols again.
    case notOurs
    /// Enrolled, but the answer wasn't signed or didn't verify: NOT a pass.
    /// Asked again later; never a reason to enrol again on its own.
    case notChecked(String)
}

/// An enrolment's answer: what to keep, and the onion's state for this phone
/// (`ready`, `publishing`, `starting`, or nil when the house didn't say).
public struct AwayEnrolled: Equatable, Sendable {
    public let enrolment: AwayEnrolment
    public let state: String?
    /// The answer's `seconds_left` (core-0107), as ``AwayStatus/secondsLeft``.
    public let secondsLeft: Int?
    /// The signed document's `pq_id_commitment`: the house speaks DAC2 (nil:
    /// a v1 document). The caller pins it once the enrolment is kept.
    public let pqCommitment: String?

    public init(enrolment: AwayEnrolment, state: String?, secondsLeft: Int? = nil, pqCommitment: String? = nil) {
        self.pqCommitment = pqCommitment
        self.enrolment = enrolment
        self.state = state
        self.secondsLeft = secondsLeft
    }
}

/// Why setting away chat up (or asking about it) didn't work: each of the
/// enrolment's answers (§1, §8 item 6), in the app's words.
public enum AwayEnrolRefusal: Error, Equatable, Sendable {
    /// 403 `lan_only`: not on the home network.
    case lanOnly
    /// 409 `away_off`.
    case awayOff
    /// 409 `internet_off`.
    case internetOff
    /// 409 `guest`: a guest phone or a shared screen.
    case guest
    /// 401 `device_key_required` (or the device tier's own 401/403): the
    /// phone can't prove which device it is.
    case deviceKey
    /// 501: the house isn't set up yet (no admin).
    case notSetUp
    /// 400 `bad_key`: the keys were refused (made again on the next try).
    case badKey
    /// 400 `bad_challenge` or 503 `identity_unavailable`: the house can't sign
    /// an answer right now, and nothing was set up.
    case houseBusy
    /// 503 `starting`: the house is still starting (its start-up checks
    /// haven't finished) and stored nothing. Not an error: asked again in a
    /// minute.
    case starting
    /// The answer didn't hold up (R7-TOR-1): unsigned, not signed by the
    /// pinned identity, not over this phone's challenge, or not matching
    /// itself. Nothing was kept. `code` is ``AwaySigned/Failure``'s.
    case unsafe(String)
    /// The house signed keys that aren't the ones this phone made: an
    /// impostor's. Nothing was kept, the house was asked to drop them
    /// (`DELETE /api/away/enroll`), and Settings offers to try again.
    case notOurKeys(String)
    /// Not reached, or an answer that made no sense.
    case trouble(String)

    /// The line the app shows.
    public var line: String {
        switch self {
        case .lanOnly: return AwayStrings.homeNetworkOnly
        case .awayOff: return AwayStrings.awayOff
        case .internetOff: return AwayStrings.internetOff
        case .guest: return AwayStrings.guestPhone
        case .deviceKey: return AwayStrings.deviceKeyNeeded
        case .notSetUp: return AwayStrings.houseNotSetUp
        case .houseBusy: return AwayStrings.houseBusy
        case .starting: return AwayStrings.houseStarting
        case .unsafe, .notOurKeys: return AwayStrings.setUpUnsafe
        case .badKey, .trouble: return AwayStrings.somethingWrong
        }
    }

    /// From a refused HTTP answer.
    public static func of(_ error: DomovoiError) -> AwayEnrolRefusal {
        guard let f = error.failure else { return .trouble(error.message) }
        let code = (try? JSONSerialization.jsonObject(with: Data(f.body.utf8)) as? [String: Any])?["code"] as? String
        switch (f.status, code) {
        case (403, "lan_only"): return .lanOnly
        case (409, "away_off"): return .awayOff
        case (409, "internet_off"): return .internetOff
        case (409, "guest"): return .guest
        case (400, "bad_key"): return .badKey
        case (400, "bad_challenge"), (503, "identity_unavailable"): return .houseBusy
        case (503, "starting"): return .starting
        case (401, _), (403, _): return .deviceKey
        case (501, _): return .notSetUp
        default: return .trouble("HTTP \(f.status)")
        }
    }
}

/// `POST|DELETE /api/away/enroll` and `GET /api/away/status`, over a call the
/// app wires to its client (``DomovoiClient/raw(method:path:body:contentType:trackPairing:timeout:headers:onlyTo:sendIf:)``,
/// which adds the household token and, for `/api/away`, the device key —
/// ``DeviceKeyRoutes``).
///
/// Both answers are checked against the house's signature (R7-TOR-1,
/// ``AwaySigned``): every call sends a fresh challenge, and only a document
/// signed by the identity this phone PINNED for the house, over that
/// challenge, is believed.
public struct AwayEnrolApi: Sendable {

    public typealias Call = @Sendable (_ method: String, _ path: String, _ body: Data?, _ headers: [String: String]) async throws(DomovoiError) -> Data

    public static let enrollPath = "/api/away/enroll"
    public static let statusPath = "/api/away/status"
    /// The header the wire note names beside the device key. The house
    /// identifies the phone by its key alone; this says which id it means.
    public static let deviceIDHeader = "X-Domovoi-Device-Id"

    /// How long the app waits for the enrolment itself. A phone's first
    /// enrolment can wait up to 45 s while the house finishes its PQ check, so
    /// this is past that: a shorter wait would time out and be asked again.
    /// Nothing retries it on a timeout.
    public static let enrollTimeout: TimeInterval = 60
    /// Every other call here (the status, a DELETE through the plain call).
    public static let callTimeout: TimeInterval = 20

    /// The app's call: through its client, held to the active server, with the
    /// enrolment's own ``enrollTimeout`` (this request only).
    public static func over(_ client: DomovoiClient, server: @escaping @Sendable () -> String) -> Call {
        { method, path, body, headers throws(DomovoiError) in
            let enrolling = method == "POST" && path == enrollPath
            return try await client.raw(method: method, path: path, body: body, trackPairing: false,
                                        timeout: enrolling ? enrollTimeout : callTimeout,
                                        headers: headers, onlyTo: server())
        }
    }

    /// A call held to one server, with its own timeout: the app's client
    /// with `onlyTo` (nothing is sent once the active server is another) —
    /// what a parting DELETE uses, so it goes to the house it was meant for
    /// and gives up quickly.
    public typealias ScopedCall = @Sendable (_ method: String, _ path: String, _ headers: [String: String], _ onlyTo: String, _ timeout: Double) async throws(DomovoiError) -> Data

    private let call: Call
    private let scoped: ScopedCall?
    private let deviceID: @Sendable () -> String
    private let identity: @Sendable () -> Data?
    private let challenge: @Sendable () -> String
    private let now: @Sendable () -> Date

    /// - Parameters:
    ///   - deviceID: the id this phone goes by at the house.
    ///   - identity: the raw 32-byte Ed25519 server identity key this phone
    ///     pinned for the house it is asking (nil: none pinned, and then no
    ///     answer can be believed).
    ///   - challenge: a fresh nonce per call (``ServerIdentity/newChallenge()``).
    ///   - now: the phone's clock, for the `issued_at` warning.
    ///   - scoped: the parting DELETE's call, held to one server with its own
    ///     timeout (nil: the plain call).
    public init(deviceID: @Sendable @escaping () -> String,
                identity: @Sendable @escaping () -> Data?,
                challenge: @Sendable @escaping () -> String = { ServerIdentity.newChallenge() },
                now: @Sendable @escaping () -> Date = { Date() },
                call: @escaping Call,
                scoped: ScopedCall? = nil) {
        self.call = call
        self.scoped = scoped
        self.deviceID = deviceID
        self.identity = identity
        self.challenge = challenge
        self.now = now
    }

    /// A pin's key as the raw bytes ``AwaySigned`` checks with (the pin keeps
    /// the server's standard base64 spelling).
    public static func identityKey(_ pin: ServerIdentity.Pin?) -> Data? {
        guard let pin, let key = Data(base64Encoded: pin.publicKey), key.count == Ed25519Verify.keySize else { return nil }
        return key
    }

    private func headers(_ id: String) -> [String: String] {
        id.isEmpty ? [:] : [Self.deviceIDHeader: id]
    }

    /// Make the two key pairs, enrol their public halves, and return what to
    /// keep (nothing is kept here: the caller keeps it once it has it).
    public func enroll(server: String) async throws(AwayEnrolRefusal) -> AwayEnrolment {
        try await enrollment(server: server).enrolment
    }

    /// ``enroll(server:)`` with the answer's `state`, which the app keeps
    /// showing ("getting ready") until the house says `ready`.
    ///
    /// Nothing comes back unless the house's signed document checks out
    /// (AWAY-ENROLL-SIGNING §3 and its binding changes): signed by the pinned
    /// identity over this call's challenge, echoing exactly the two keys made
    /// here and this phone's device id, and agreeing with the answer's own
    /// onion, port, house key and protocol, whose SIGNED values are the ones
    /// returned. When the house signed keys that aren't these, it is asked
    /// to drop them before ``AwayEnrolRefusal/notOurKeys(_:)`` is thrown.
    public func enrollment(server: String) async throws(AwayEnrolRefusal) -> AwayEnrolled {
        let tor = NoiseKeyPair.generate()
        var noise = NoiseKeyPair.generate()
        while noise.publicKey == tor.publicKey { noise = NoiseKeyPair.generate() }
        let torPub = AwayKeyCodec.base32(tor.publicKey)
        let noisePub = AwayKeyCodec.base64url(noise.publicKey)
        let nonce = challenge()
        let id = deviceID()
        let body: Data
        do {
            body = try AwayWire.json(["tor_auth_pub": torPub, "noise_pub": noisePub, "challenge": nonce])
        } catch {
            throw .trouble("couldn't write the keys")
        }
        let answer: Data
        do {
            answer = try await call("POST", Self.enrollPath, body, headers(id))
        } catch {
            throw AwayEnrolRefusal.of(error)
        }
        guard let object = try? JSONSerialization.jsonObject(with: answer) as? [String: Any] else {
            throw .trouble("the house's answer made no sense")
        }
        let doc: AwaySigned.Doc
        do {
            doc = try AwaySigned.verify(object["signed"], context: AwaySigned.enrollContext, kind: AwaySigned.enrollKind,
                                        pinned: identity(), challenge: nonce)
        } catch {
            AwayLog.setUpRefused(error.rawValue)
            throw .unsafe(error.rawValue)
        }
        // The house signed what it holds for this phone: anything but the two
        // keys made here, for this device, is an impostor's enrolment, which
        // must not outlive this answer.
        guard !id.isEmpty, doc.deviceID == id, doc.noisePub == noisePub, doc.torAuthPub == torPub else {
            let code = AwaySigned.Failure.keysNotOurs.rawValue
            AwayLog.setUpRefused(code)
            _ = try? await call("DELETE", Self.enrollPath, nil, headers(id))
            throw .notOurKeys(code)
        }
        guard object["onion"] as? String == doc.onion,
              AwaySigned.integer(object["port"]) == doc.port,
              object["house_noise_pub"] as? String == doc.houseNoisePub,
              AwaySigned.integer(object["proto"]) == doc.proto else {
            AwayLog.setUpRefused(AwaySigned.Failure.topLevel.rawValue)
            throw .unsafe(AwaySigned.Failure.topLevel.rawValue)
        }
        guard Self.isOnion(doc.onion), (1...65_535).contains(doc.port),
              let houseKey = AwayKeyCodec.unbase64url(doc.houseNoisePub, size: 32) else {
            AwayLog.setUpRefused(AwaySigned.Failure.badValue.rawValue)
            throw .unsafe(AwaySigned.Failure.badValue.rawValue)
        }
        // v1 documents say proto 1, v2 ones (pq) say 2.
        let expectedProto = doc.pqCommitment == nil ? Int(AwayWire.proto) : Int(AwayWire.protoHybrid)
        guard doc.proto == expectedProto else { throw .trouble("the house speaks a newer away chat") }
        if AwaySigned.clockFarOff(issuedAt: doc.issuedAt, now: now()) { AwayLog.clockFarOff() }
        let enrolment = AwayEnrolment(server: server, torAuthPrivate: tor.privateKey, noisePrivate: noise.privateKey,
                                      onion: doc.onion, port: doc.port, houseNoisePublic: houseKey, proto: doc.proto)
        return AwayEnrolled(enrolment: enrolment, state: object["state"] as? String,
                            secondsLeft: AwayStatus.secondsLeft(in: object), pqCommitment: doc.pqCommitment)
    }

    /// A v3 onion address: 56 base32 characters and `.onion`.
    static func isOnion(_ s: String) -> Bool {
        guard s.hasSuffix(".onion") else { return false }
        let name = s.dropLast(6)
        return name.count == 56 && name.allSatisfy { ("a"..."z").contains($0) || ("2"..."7").contains($0) }
    }

    /// Turn it off for this phone at `server` only, giving up after
    /// `timeout` seconds: the parting DELETE (forgetting the server or the
    /// token). Over the scoped call when the app gave one, else the plain
    /// one.
    public func unenroll(onlyTo server: String, timeout: Double) async throws(AwayEnrolRefusal) {
        guard let scoped else { return try await unenroll() }
        do {
            _ = try await scoped("DELETE", Self.enrollPath, headers(deviceID()), server, timeout)
        } catch {
            throw AwayEnrolRefusal.of(error)
        }
    }

    /// Turn it off for this phone. Always `{"ok": true}` at the house.
    public func unenroll() async throws(AwayEnrolRefusal) {
        do {
            _ = try await call("DELETE", Self.enrollPath, nil, headers(deviceID()))
        } catch {
            throw AwayEnrolRefusal.of(error)
        }
    }

    /// The house's word on away chat for this phone. With `mine` (the keys
    /// this phone holds for the house), the signed status is checked
    /// (§4): ``AwayStatus/keys`` says whether the house holds exactly those.
    ///
    /// `pin` is what this phone pinned about the house's DAC2 (nil: nothing):
    /// a v1 document from a house pinned as speaking DAC2 is not a pass.
    public func status(mine: AwayEnrolment? = nil, pin: AwayPqPin? = nil) async throws(AwayEnrolRefusal) -> AwayStatus {
        let nonce = challenge()
        let id = deviceID()
        let answer: Data
        do {
            answer = try await call("GET", Self.statusPath + "?challenge=" + nonce, nil, headers(id))
        } catch {
            throw AwayEnrolRefusal.of(error)
        }
        guard let object = try? JSONSerialization.jsonObject(with: answer) as? [String: Any],
              let house = object["house"] as? String, let enrolled = object["enrolled"] as? Bool else {
            throw .trouble("the house's answer made no sense")
        }
        let checked = enrolled ? check(object["signed"], mine: mine, id: id, challenge: nonce, pin: pin)
            : StatusCheck(keys: .none, calls: 0, pqCommitment: nil, pqRefusal: nil)
        return AwayStatus(house: house, enrolled: enrolled, state: object["state"] as? String,
                          secondsLeft: AwayStatus.secondsLeft(in: object), keys: checked.keys, calls: checked.calls,
                          pqCommitment: checked.pqCommitment, pqRefusal: checked.pqRefusal,
                          signedV1: checked.signedV1)
    }

    private struct StatusCheck {
        let keys: AwayKeysCheck
        let calls: Int
        let pqCommitment: String?
        let pqRefusal: AwaySigned.Failure?
        var signedV1 = false
    }

    /// What a status's `signed` block proves about `mine`.
    private func check(_ signed: Any?, mine: AwayEnrolment?, id: String, challenge: String, pin: AwayPqPin?) -> StatusCheck {
        guard let mine,
              let noise = try? NoiseKeyPair(privateKey: mine.noisePrivate),
              let tor = try? NoiseKeyPair(privateKey: mine.torAuthPrivate) else { return StatusCheck(keys: .none, calls: 0, pqCommitment: nil, pqRefusal: nil) }
        let doc: AwaySigned.Doc
        do {
            doc = try AwaySigned.verify(signed, context: AwaySigned.statusContext, kind: AwaySigned.statusKind,
                                        pinned: identity(), challenge: challenge, pin: pin)
        } catch {
            AwayLog.statusNotChecked(error.rawValue)
            let refusal = (error == .downgrade || error == .commitmentChanged) ? error : nil
            return StatusCheck(keys: .notChecked(error.rawValue), calls: 0, pqCommitment: nil, pqRefusal: refusal)
        }
        // A document about another device proves nothing about this one.
        guard !id.isEmpty, doc.deviceID == id else {
            AwayLog.statusNotChecked(AwaySigned.Failure.deviceID.rawValue)
            return StatusCheck(keys: .notChecked(AwaySigned.Failure.deviceID.rawValue), calls: 0, pqCommitment: nil,
                               pqRefusal: nil)
        }
        if AwaySigned.clockFarOff(issuedAt: doc.issuedAt, now: now()) { AwayLog.clockFarOff() }
        let ours = doc.noisePub == AwayKeyCodec.base64url(noise.publicKey)
            && doc.torAuthPub == AwayKeyCodec.base32(tor.publicKey)
        return StatusCheck(keys: ours ? .ours : .notOurs, calls: ours && doc.calls == 1 ? 1 : 0,
                           pqCommitment: doc.pqCommitment, pqRefusal: nil, signedV1: doc.pqCommitment == nil)
    }
}
