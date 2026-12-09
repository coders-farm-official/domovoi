import CryptoKit
import Foundation

// ===========================================================================
// Calls (1.6.0, C1): this phone's ring key, its registration, and the
// person's own ringing choices (`web/backend/api/calls.py`).
// ===========================================================================

/// One server's ring key on this phone, and what the house said when it was
/// registered.
public struct CallsRingKey: Equatable, Sendable {
    /// The Ed25519 private key's 32-byte seed (CryptoKit's raw form).
    public let seed: Data
    /// The device id the house answered the registration with: the subject
    /// the line's proof is signed over.
    public let deviceID: String?
    /// The pinned fingerprint the registration was checked against.
    public let fingerprint: String?

    public init(seed: Data, deviceID: String? = nil, fingerprint: String? = nil) {
        self.seed = seed
        self.deviceID = deviceID
        self.fingerprint = fingerprint
    }

    public var privateKey: Curve25519.Signing.PrivateKey? {
        try? Curve25519.Signing.PrivateKey(rawRepresentation: seed)
    }

    /// The public half as the house takes it: unpadded base64url, 43 characters.
    public var publicKey: String? {
        privateKey.map { AwayKeyCodec.base64url($0.publicKey.rawRepresentation) }
    }

    /// Registered at the house (it answered with this device's id).
    public var registered: Bool { deviceID != nil && fingerprint != nil }

    public static func make() -> CallsRingKey {
        CallsRingKey(seed: Curve25519.Signing.PrivateKey().rawRepresentation)
    }

    func encoded() -> Data? {
        var object: [String: String] = ["seed": AwayKeyCodec.base64url(seed)]
        if let deviceID { object["device_id"] = deviceID }
        if let fingerprint { object["fingerprint"] = fingerprint }
        return try? JSONSerialization.data(withJSONObject: object, options: [.sortedKeys])
    }

    static func decoded(_ data: Data) -> CallsRingKey? {
        guard let object = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
              let text = object["seed"] as? String,
              let seed = AwayKeyCodec.unbase64url(text, size: 32)
        else { return nil }
        return CallsRingKey(seed: seed, deviceID: object["device_id"] as? String,
                            fingerprint: object["fingerprint"] as? String)
    }
}

/// Where the ring keys rest: the Keychain, one item per server, under a
/// service of their own, this-device-only and never synchronised
/// (``SystemKeychain``), next to the device keys.
public struct CallsRingKeyVault: Sendable {
    public static let service = "org.codersfarm.domovoi.ring-key"

    private let items: any KeychainItems

    public init(items: any KeychainItems = SystemKeychain(service: CallsRingKeyVault.service)) {
        self.items = items
    }

    public func key(for server: String) -> CallsRingKey? {
        let account = ServerCredentials.normalize(server)
        guard !account.isEmpty, let data = try? items.get(account: account) else { return nil }
        return CallsRingKey.decoded(data)
    }

    @discardableResult
    public func set(_ key: CallsRingKey?, for server: String) -> Bool {
        let account = ServerCredentials.normalize(server)
        guard !account.isEmpty else { return false }
        guard let key, let data = key.encoded() else {
            return (try? items.remove(account: account)) != nil
        }
        return (try? items.set(data, account: account)) != nil
    }
}

/// The calls routes on the web backend.
public enum CallsApi {
    public static let ringKey = "/api/calls/ring-key"
    public static let me = "/api/calls/me"

    /// A calls refusal's `code`: top level (`_refused`), or inside `detail`.
    public static func code(_ error: DomovoiError) -> String? {
        guard let body = error.failure?.body, let data = body.data(using: .utf8),
              let object = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
        else { return nil }
        if let code = object["code"] as? String { return code }
        return (object["detail"] as? [String: Any])?["code"] as? String
    }

    /// A calls refusal's own sentence (`detail`), shown as written.
    public static func detail(_ error: DomovoiError) -> String? {
        houseDetail(in: error.failure?.body)
    }
}

/// `POST /api/calls/ring-key`'s answer.
public struct CallsRingKeyAnswer: Decodable, Equatable, Sendable {
    public let ok: Bool?
    public let deviceID: String?
    public let claimed: Bool?
    public let fingerprint: String?

    enum CodingKeys: String, CodingKey {
        case ok, claimed, fingerprint
        case deviceID = "device_id"
    }
}

/// One of the person's phones, in "Phones that ring for you".
public struct CallsPhone: Decodable, Equatable, Sendable, Identifiable {
    public let deviceID: String
    public let name: String?
    public let platform: String?
    public let canRing: Bool
    public let whyNot: String?

    public var id: String { deviceID }

    enum CodingKeys: String, CodingKey {
        case name, platform
        case deviceID = "device_id"
        case canRing = "can_ring"
        case whyNot = "why_not"
    }
}

/// `GET` / `PUT /api/calls/me`: this phone's person's own choices.
public struct CallsMine: Decodable, Equatable, Sendable {
    public let personID: Int?
    public let name: String?
    public let roomsCanRing: Bool
    public let doNotRing: Bool
    public let doNotRingUntil: String?
    public let doNotRingUntilTurnedOff: Bool
    public let ringingOffByAdmin: Bool
    public let canBeRung: Bool
    public let phones: [CallsPhone]
    public let thisDevice: String?

    enum CodingKeys: String, CodingKey {
        case name, phones
        case personID = "person_id"
        case roomsCanRing = "rooms_can_ring"
        case doNotRing = "do_not_ring"
        case doNotRingUntil = "do_not_ring_until"
        case doNotRingUntilTurnedOff = "do_not_ring_until_turned_off"
        case ringingOffByAdmin = "ringing_off_by_admin"
        case canBeRung = "can_be_rung"
        case thisDevice = "this_device"
    }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        personID = try c.decodeIfPresent(Int.self, forKey: .personID)
        name = try c.decodeIfPresent(String.self, forKey: .name)
        roomsCanRing = try c.decodeIfPresent(Bool.self, forKey: .roomsCanRing) ?? true
        doNotRing = try c.decodeIfPresent(Bool.self, forKey: .doNotRing) ?? false
        doNotRingUntil = try c.decodeIfPresent(String.self, forKey: .doNotRingUntil)
        doNotRingUntilTurnedOff = try c.decodeIfPresent(Bool.self, forKey: .doNotRingUntilTurnedOff) ?? false
        ringingOffByAdmin = try c.decodeIfPresent(Bool.self, forKey: .ringingOffByAdmin) ?? false
        canBeRung = try c.decodeIfPresent(Bool.self, forKey: .canBeRung) ?? false
        phones = try c.decodeIfPresent([CallsPhone].self, forKey: .phones) ?? []
        thisDevice = try c.decodeIfPresent(String.self, forKey: .thisDevice)
    }
}

/// "Don't ring me": the four choices `PUT /api/calls/me` takes.
public enum CallsDoNotRing: String, CaseIterable, Sendable {
    case off
    case hour
    case morning
    case untilOff = "until_off"

    /// The dashboard's words (`web/static/calls.jsx` `CALLS_DND_CHOICES`).
    public var label: String {
        switch self {
        case .off: return "Off"
        case .hour: return "For an hour"
        case .morning: return "Until morning"
        case .untilOff: return "Until I turn it back on"
        }
    }
}

public enum CallsMineChange: Sendable, Equatable {
    case roomsCanRing(Bool)
    case doNotRing(CallsDoNotRing)

    var body: Data {
        let object: [String: Any]
        switch self {
        case .roomsCanRing(let on): object = ["rooms_can_ring": on]
        case .doNotRing(let choice): object = ["do_not_ring": choice.rawValue]
        }
        return (try? JSONSerialization.data(withJSONObject: object, options: [.sortedKeys])) ?? Data()
    }
}
