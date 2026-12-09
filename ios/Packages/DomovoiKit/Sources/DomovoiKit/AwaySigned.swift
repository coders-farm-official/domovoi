import Foundation

// ===========================================================================
// Away chat's signed enrolment and status (R7-TOR-1, AWAY-ENROLL-SIGNING).
// ===========================================================================
//
// `POST /api/away/enroll` and `GET /api/away/status` answer over plain LAN
// HTTP, so the house signs what it holds for this phone with its server
// identity key (the Ed25519 key this phone pinned at pairing and checks on
// `/api/health?challenge`): its two public keys as stored, the onion, port,
// the house's away Noise key, the protocol, the issue time and this phone's
// fresh challenge. The signed bytes are
//
//     <context> "\n" canonical_json(doc)
//
// with `domovoi-away-enroll-v1` or `domovoi-away-status-v1` as the context
// (`domovoi/server_identity.py` `away_message`). The envelope's own
// `public_key` is informational: the signature is checked against the PINNED
// key only, never against the key the answer carries.

/// The house's signed away document, checked.
public enum AwaySigned {

    public static let algorithm = "ed25519"
    public static let enrollContext = "domovoi-away-enroll-v1"
    public static let statusContext = "domovoi-away-status-v1"
    public static let enrollKind = "away_enroll"
    public static let statusKind = "away_status"
    /// `issued_at` further than this from the phone's clock is a warning in
    /// the log, never a refusal: phones' clocks drift.
    public static let clockSkewSec: Double = 600

    /// Why a signed answer didn't hold up. The raw values are what the log
    /// says (no key, onion or id ever goes there).
    public enum Failure: String, Error, Equatable, Sendable {
        /// No `signed` block at all.
        case unsigned
        /// Not `ed25519`, or the envelope isn't an object.
        case algorithm
        /// This phone has no pinned identity for the house to check against.
        case noPin = "no_pin"
        /// `doc` isn't a flat object of strings and integers, a field is
        /// missing or of the wrong type, or the signature isn't 64 bytes of
        /// base64.
        case shape
        /// The signature doesn't verify with the pinned key.
        case signature
        /// `doc.kind` isn't the one this route signs.
        case kind
        /// `doc.challenge` is missing, or isn't the one this phone sent.
        case challenge
        /// `doc.device_id` isn't this phone's.
        case deviceID = "device_id"
        /// The house holds keys that aren't the ones this phone made.
        case keysNotOurs = "keys_not_ours"
        /// The answer's top-level onion, port, house key or protocol isn't
        /// the signed one.
        case topLevel = "top_level_mismatch"
        /// The signed onion, port or house key has the wrong shape, or the
        /// protocol isn't this build's.
        case badValue = "bad_value"
    }

    /// A verified document's fields.
    public struct Doc: Equatable, Sendable {
        public let kind: String
        public let deviceID: String
        public let noisePub: String
        public let torAuthPub: String
        public let onion: String
        public let port: Int
        public let houseNoisePub: String
        public let proto: Int
        public let issuedAt: Int
        public let challenge: String
        /// `"calls": 1` while the house carries calls from away (1.6.0, the
        /// status document only; 0 when absent, as on an older house).
        public var calls: Int = 0
    }

    // MARK: canonical JSON

    /// `json.dumps(doc, sort_keys=True, separators=(",", ":"),
    /// ensure_ascii=False).encode("utf-8")` for a flat object of strings and
    /// integers, which is all an away document holds. Nil for anything else
    /// (a nested value, null, a boolean, a fraction): such a document is
    /// refused rather than guessed at.
    ///
    /// Written by hand rather than through `JSONSerialization`, whose
    /// escaping (`/`, and what it does with non-ASCII) is its own business.
    public static func canonicalJSON(_ doc: [String: Any]) -> Data? {
        // Python sorts keys by code point.
        let keys = doc.keys.sorted { $0.unicodeScalars.lexicographicallyPrecedes($1.unicodeScalars) }
        var out = "{"
        for (i, key) in keys.enumerated() {
            if i > 0 { out += "," }
            out += quoted(key) + ":"
            switch doc[key] {
            case let s as String:
                out += quoted(s)
            case let n as NSNumber:
                guard CFGetTypeID(n) != CFBooleanGetTypeID(), !CFNumberIsFloatType(n) else { return nil }
                out += String(n.int64Value)
            default:
                return nil
            }
        }
        out += "}"
        return Data(out.utf8)
    }

    /// A JSON string as Python's encoder writes it with `ensure_ascii=False`:
    /// `"` and `\` escaped, the short escapes for five control characters,
    /// `\u00XX` for the other ones below 0x20, everything else as itself.
    static func quoted(_ s: String) -> String {
        var out = "\""
        for scalar in s.unicodeScalars {
            switch scalar {
            case "\"": out += "\\\""
            case "\\": out += "\\\\"
            case "\n": out += "\\n"
            case "\r": out += "\\r"
            case "\t": out += "\\t"
            case "\u{08}": out += "\\b"
            case "\u{0C}": out += "\\f"
            default:
                if scalar.value < 0x20 {
                    out += String(format: "\\u%04x", scalar.value)
                } else {
                    out.unicodeScalars.append(scalar)
                }
            }
        }
        return out + "\""
    }

    /// The bytes the house signs: the context, a newline, the canonical doc.
    public static func message(context: String, doc: [String: Any]) -> Data? {
        guard let body = canonicalJSON(doc) else { return nil }
        return Data((context + "\n").utf8) + body
    }

    // MARK: checking

    /// Check a `signed` envelope: an `ed25519` signature by `pinned` (the
    /// raw 32-byte identity key this phone pinned for the house) over
    /// `context` and the document, a document of `kind`, carrying exactly
    /// `challenge`. Returns the document's fields; throws the first thing
    /// that doesn't hold.
    public static func verify(_ signed: Any?, context: String, kind: String, pinned: Data?,
                              challenge: String) throws(Failure) -> Doc {
        guard let signed else { throw .unsigned }
        if signed is NSNull { throw .unsigned }
        guard let envelope = signed as? [String: Any],
              envelope["algorithm"] as? String == algorithm else { throw .algorithm }
        guard let pinned, pinned.count == Ed25519Verify.keySize else { throw .noPin }
        guard let doc = envelope["doc"] as? [String: Any],
              let signatureText = envelope["signature"] as? String,
              let signature = Data(base64Encoded: signatureText), signature.count == Ed25519Verify.signatureSize,
              let message = message(context: context, doc: doc) else { throw .shape }
        // The pinned key, never `envelope["public_key"]`.
        guard Ed25519Verify.verify(publicKey: pinned, message: message, signature: signature) else {
            throw .signature
        }
        guard doc["kind"] as? String == kind else { throw .kind }
        guard let echoed = doc["challenge"] as? String, echoed == challenge else { throw .challenge }
        guard let deviceID = doc["device_id"] as? String,
              let noisePub = doc["noise_pub"] as? String,
              let torAuthPub = doc["tor_auth_pub"] as? String,
              let onion = doc["onion"] as? String,
              let port = integer(doc["port"]),
              let houseNoisePub = doc["house_noise_pub"] as? String,
              let proto = integer(doc["proto"]),
              let issuedAt = integer(doc["issued_at"]) else { throw .shape }
        var verified = Doc(kind: kind, deviceID: deviceID, noisePub: noisePub, torAuthPub: torAuthPub, onion: onion,
                           port: port, houseNoisePub: houseNoisePub, proto: proto, issuedAt: issuedAt, challenge: echoed)
        verified.calls = integer(doc["calls"]) ?? 0
        return verified
    }

    /// A JSON integer (not a boolean, not a fraction).
    static func integer(_ value: Any?) -> Int? {
        guard let n = value as? NSNumber, CFGetTypeID(n) != CFBooleanGetTypeID(), !CFNumberIsFloatType(n) else {
            return nil
        }
        return n.intValue
    }

    /// Whether `issuedAt` is further from `now` than ``clockSkewSec``.
    public static func clockFarOff(issuedAt: Int, now: Date = Date()) -> Bool {
        abs(now.timeIntervalSince1970 - Double(issuedAt)) > clockSkewSec
    }
}
