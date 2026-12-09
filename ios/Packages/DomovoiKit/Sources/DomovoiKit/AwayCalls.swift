import CryptoKit
import Foundation

// ===========================================================================
// Calls from away (1.6.0, C2 signalling and C3 audio), the phone's half of
// the contract as pure values: `docs/API_REFERENCE.md` §3.13d "Calls from
// away", `domovoi/away/wire.py` (the request shapes), `domovoi/calls_away.py`
// (the answers, the candidate filter, the error sentences) and
// `domovoi/fh_direct/src/call.js` (the audio packets).
//
// ## What this build does NOT do, and why away calling stays hidden
//
// The audio of a call from away goes on a DIRECT link, never over Tor: the
// house's fast-transfer helper speaks UDX (`udx-native`) with
// `@hyperswarm/secret-stream` (Noise with a mixed-in psk) on top, and the
// audio is libopus 1.5.2 with in-band FEC and DTX. This iPhone build has
// neither a UDX/secret-stream implementation nor an Opus codec that can be
// told to use FEC and DTX: Apple's AudioToolbox encodes and decodes Opus
// (`kAudioFormatOpus`) but exposes only the bit rate (no FEC, no DTX, no
// packet-loss hint, and no "decode the next packet's FEC" for a lost one).
// Both would be new native code (libopus, libudx and libsodium, or ports of
// them), which is the owner's call, so it isn't added here.
//
// So ``AwayCallGate/phoneCarriesAudio`` is false, and ``AwayCallGate/shown``
// is false with it: the app never offers away calling and never opens a
// `call.listen` it could not answer. Everything that doesn't need the link
// is here and tested, ready for it: the seven requests, their answers and
// events, the gate, the candidate filter, the psk, the packet format and the
// sentences; the engine (`AwayCallsModel.swift`) and the audio
// (`AwayCallSession.swift`) on top of them; and the protocol the native
// library implements (`DirectCallMedia.swift`, whose header names the single
// plug-in point).
// ===========================================================================

/// Whether to show calling from away.
public enum AwayCallGate {

    /// Whether this build can carry a call's audio (the direct link and the
    /// Opus codec). False: see the file's header. Becomes
    /// ``DirectCallNative/available`` when the native library is wired in.
    public static let phoneCarriesAudio = false

    /// Shown only when the house's `call.listen` answered `"audio": true`,
    /// its SIGNED away status says `"calls": 1`, and this phone can carry the
    /// audio. An older house (`ERR bad_request` to `call.listen`) or one
    /// whose helper is down shows nothing.
    public static func shown(listenAudio: Bool?, statusCalls: Int, phoneCarriesAudio: Bool = phoneCarriesAudio) -> Bool {
        listenAudio == true && statusCalls == 1 && phoneCarriesAudio
    }
}

/// One address the phone offers in `call.media`.
public struct AwayCallCandidate: Equatable, Hashable, Sendable {
    public static let kinds: Set<String> = ["lan", "ipv6", "upnp", "forward", "stun", "guess", "cached"]

    public let family: Int
    public let kind: String
    public let address: String
    public let port: Int

    public init(family: Int, kind: String, address: String, port: Int) {
        self.family = family
        self.kind = kind
        self.address = address
        self.port = port
    }

    var json: [String: Any] { ["family": family, "kind": kind, "address": address, "port": port] }
}

/// The phone's addresses filtered as the house filters them
/// (`calls_away.usable_phone_candidates`, Security's C3), so nothing the
/// house would drop is ever sent: never loopback, multicast, unspecified,
/// link-local, reserved, broadcast or IPv4-mapped; a globally routable
/// address only (no 10/8, 172.16/12, 192.168/16, 100.64/10, fc00::/7, and no
/// Teredo, 6to4 or NAT64, which can carry a private IPv4 address); the family
/// matching the address; each once; at most 16.
///
/// A little stricter than the house where Python's table moves between
/// versions (192.0.0.0/24 and 192.88.99.0/24 whole; IPv6 only from the global
/// unicast 2000::/3, less 2001::/23, 2001:db8::/32, 2002::/16 and 3fff::/20):
/// ranges no phone's network hands out.
public enum AwayCallCandidates {

    public static let max = 16

    public static func usable(_ offered: [AwayCallCandidate]) -> [AwayCallCandidate] {
        var kept: [AwayCallCandidate] = []
        var seen = Set<String>()
        for c in offered {
            guard AwayCallCandidate.kinds.contains(c.kind), (1...0xFFFF).contains(c.port),
                  let (family, normal) = globalAddress(c.address), family == c.family
            else { continue }
            let key = "\(family)|\(normal)|\(c.port)"
            guard seen.insert(key).inserted else { continue }
            kept.append(AwayCallCandidate(family: family, kind: c.kind, address: normal, port: c.port))
            if kept.count == max { break }
        }
        return kept
    }

    /// The address's family and its normal spelling (Python's `str(ip)`),
    /// when it is one the house may probe; nil otherwise.
    public static func globalAddress(_ text: String) -> (Int, String)? {
        if let v4 = ipv4(text) {
            return globalV4(v4) ? (4, v4.map(String.init).joined(separator: ".")) : nil
        }
        var raw = in6_addr()
        guard text.contains(":"), !text.contains("%"), inet_pton(AF_INET6, text, &raw) == 1 else { return nil }
        let bytes = withUnsafeBytes(of: raw) { Array($0) }
        guard globalV6(bytes) else { return nil }
        var out = [CChar](repeating: 0, count: Int(INET6_ADDRSTRLEN))
        guard inet_ntop(AF_INET6, &raw, &out, socklen_t(out.count)) != nil else { return nil }
        let text = out.prefix { $0 != 0 }.map { UInt8(bitPattern: $0) }
        return (6, String(decoding: text, as: UTF8.self).lowercased())
    }

    /// Four decimal octets, no leading zeros (Python refuses them).
    static func ipv4(_ text: String) -> [Int]? {
        let parts = text.split(separator: ".", omittingEmptySubsequences: false)
        guard parts.count == 4 else { return nil }
        var out: [Int] = []
        for p in parts {
            guard (1...3).contains(p.count), p.allSatisfy({ $0.isASCII && $0.isNumber }),
                  p.count == 1 || p.first != "0", let n = Int(p), n <= 255 else { return nil }
            out.append(n)
        }
        return out
    }

    /// Not-global IPv4 ranges: (first octets, prefix length).
    private static let notGlobalV4: [([Int], Int)] = [
        ([0, 0, 0, 0], 8), ([10, 0, 0, 0], 8), ([100, 64, 0, 0], 10), ([127, 0, 0, 0], 8),
        ([169, 254, 0, 0], 16), ([172, 16, 0, 0], 12), ([192, 0, 0, 0], 24), ([192, 0, 2, 0], 24),
        ([192, 88, 99, 0], 24), ([192, 168, 0, 0], 16), ([198, 18, 0, 0], 15), ([198, 51, 100, 0], 24),
        ([203, 0, 113, 0], 24), ([224, 0, 0, 0], 4), ([240, 0, 0, 0], 4),
    ]

    static func globalV4(_ o: [Int]) -> Bool {
        let value = UInt32(o[0]) << 24 | UInt32(o[1]) << 16 | UInt32(o[2]) << 8 | UInt32(o[3])
        return !notGlobalV4.contains { net, bits in
            let base = UInt32(net[0]) << 24 | UInt32(net[1]) << 16 | UInt32(net[2]) << 8 | UInt32(net[3])
            let mask: UInt32 = bits == 0 ? 0 : ~UInt32(0) << (32 - bits)
            return value & mask == base & mask
        }
    }

    /// Not-global ranges inside 2000::/3: (prefix bytes, prefix length).
    private static let notGlobalV6: [([UInt8], Int)] = [
        ([0x20, 0x01, 0x00, 0x00], 23),   // IETF protocol assignments, Teredo (2001::/32) in it
        ([0x20, 0x01, 0x0d, 0xb8], 32),   // documentation
        ([0x20, 0x02], 16),               // 6to4
        ([0x3f, 0xff], 20),               // documentation (RFC 9637)
    ]

    static func globalV6(_ b: [UInt8]) -> Bool {
        guard b.count == 16, b[0] & 0xE0 == 0x20 else { return false }   // 2000::/3 only
        return !notGlobalV6.contains { prefix, bits in
            var left = bits
            for (i, byte) in prefix.enumerated() where left > 0 {
                let take = min(8, left)
                let mask: UInt8 = take == 8 ? 0xFF : ~UInt8(0) << (8 - take)
                if b[i] & mask != byte & mask { return false }
                left -= take
            }
            return true
        }
    }
}

/// `call.media`'s offer: this phone's key, token half, pq half (32 bytes each,
/// unpadded base64url) and its usable candidates.
public struct AwayCallMedia: Equatable, Sendable {
    public let callID: String
    public let pub: String
    public let tokenHalf: String
    public let pqHalf: String
    public let candidates: [AwayCallCandidate]

    /// The candidates are filtered here (``AwayCallCandidates/usable(_:)``):
    /// an offer can't carry one the house would drop.
    public init(callID: String, pub: String, tokenHalf: String, pqHalf: String, candidates: [AwayCallCandidate]) {
        self.callID = callID
        self.pub = pub
        self.tokenHalf = tokenHalf
        self.pqHalf = pqHalf
        self.candidates = AwayCallCandidates.usable(candidates)
    }
}

/// `call.result`: how the direct link went.
public enum AwayCallResult: Equatable, Sendable {
    public static let steps: Set<String> = ["dial", "ipv6", "punch"]
    public static let reasons: Set<String> = ["no_direct_path", "link_lost", "timeout", "udp_blocked", "cancelled", "failed"]

    case connected(step: String)
    case failed(reason: String)
}

/// `call.listen`'s RESP.
public struct AwayCallListenAnswer: Equatable, Sendable {
    public let calls: Int
    public let audio: Bool
    public let ringTimeoutSec: Int

    public static func parse(_ json: Data) -> AwayCallListenAnswer? {
        guard let o = (try? JSONSerialization.jsonObject(with: json)) as? [String: Any] else { return nil }
        return AwayCallListenAnswer(
            calls: AwaySigned.integer(o["calls"]) ?? 0,
            // A JSON `true`, not a 1.
            audio: (o["audio"] as? NSNumber).map { CFGetTypeID($0) == CFBooleanGetTypeID() && $0.boolValue } ?? false,
            ringTimeoutSec: AwaySigned.integer(o["ring_timeout_sec"]) ?? 30
        )
    }
}

/// One `EVENT` on an open `call.listen`: the home line's ring frames, and
/// the last one when a newer listen of this phone replaced it.
public enum AwayCallListenEvent: Equatable, Sendable {
    case ring(CallsRing)
    case ringCancel(callID: String, reason: String)
    case listenEnded(reason: String)

    public static func parse(_ json: Data) -> AwayCallListenEvent? {
        let text = String(decoding: json, as: UTF8.self)
        switch CallsFrames.parse(text) {
        case .ring(let ring): return .ring(ring)
        case .ringCancel(let id, let reason): return .ringCancel(callID: id, reason: reason)
        case .other("listen_ended"):
            let o = (try? JSONSerialization.jsonObject(with: json)) as? [String: Any]
            return .listenEnded(reason: o?["reason"] as? String ?? "replaced")
        default: return nil
        }
    }
}

/// `call.media`'s RESP: the house's half of the link.
public struct AwayCallMediaAnswer: Equatable, Sendable {
    public let pub: String
    public let tokenHalf: String
    public let pqHalf: String
    public let candidates: [AwayCallCandidate]
    public let stun: [String]
    public let outsideLookups: Bool
    public let goDelayMs: Int
    public let step: String

    public static func parse(_ json: Data) -> AwayCallMediaAnswer? {
        guard let o = (try? JSONSerialization.jsonObject(with: json)) as? [String: Any],
              let pub = o["pub"] as? String, AwayKeyCodec.unbase64url(pub, size: 32) != nil,
              let token = o["token_half"] as? String, AwayKeyCodec.unbase64url(token, size: 32) != nil,
              let pq = o["pq_half"] as? String, AwayKeyCodec.unbase64url(pq, size: 32) != nil,
              let step = o["step"] as? String, step == "punch" || step == "dial"
        else { return nil }
        let raw = o["candidates"] as? [[String: Any]] ?? []
        let offered = raw.compactMap { c -> AwayCallCandidate? in
            guard let f = AwaySigned.integer(c["family"]), let k = c["kind"] as? String,
                  let a = c["address"] as? String, let p = AwaySigned.integer(c["port"]) else { return nil }
            return AwayCallCandidate(family: f, kind: k, address: a, port: p)
        }
        let stun = (o["stun"] as? [[String: Any]] ?? []).compactMap { s -> String? in
            guard let host = s["host"] as? String, let port = AwaySigned.integer(s["port"]) else { return nil }
            return "\(host):\(port)"
        }
        return AwayCallMediaAnswer(
            pub: pub, tokenHalf: token, pqHalf: pq,
            // The house's addresses go through the same rule: a house can't
            // send this phone's probes at a private address either.
            candidates: AwayCallCandidates.usable(offered),
            stun: stun,
            outsideLookups: o["outside_lookups"] as? Bool ?? false,
            goDelayMs: min(max(AwaySigned.integer(o["go_delay_ms"]) ?? 250, 0), 5_000),
            step: step
        )
    }
}

/// One `EVENT` on an open `call.media`.
public enum AwayCallMediaEvent: Equatable, Sendable {
    case connected(futureProof: Bool)
    case roomRinging(label: String)
    case open(label: String)
    case ended(reason: String)

    public static func parse(_ json: Data) -> AwayCallMediaEvent? {
        guard let o = (try? JSONSerialization.jsonObject(with: json)) as? [String: Any],
              let type = o["type"] as? String else { return nil }
        switch type {
        case "connected": return .connected(futureProof: o["future_proof"] as? Bool == true)
        case "room_ringing": return .roomRinging(label: o["label"] as? String ?? "")
        case "open": return .open(label: o["label"] as? String ?? "")
        case "ended": return .ended(reason: o["reason"] as? String ?? "ended")
        default: return nil
        }
    }

    /// The "Future-proof" label: only when the house said the key mixing
    /// covered this call; no label otherwise (never "not future-proof").
    public var futureProofLabel: String? {
        if case .connected(true) = self { return AwayCallStrings.futureProof }
        return nil
    }
}

/// The direct link's keys (CALLS.md 4.2).
public enum AwayCallKeys {
    public static let pskInfo = Data("domovoi-call-direct-pq-v1".utf8)

    /// `calls_away_media.call_psk`: HKDF-SHA256 with the call id's 32 bytes
    /// as the salt, the phone's pq half then the house's as the input, 32
    /// bytes out.
    public static func psk(callID: Data, phonePQHalf: Data, housePQHalf: Data) -> Data? {
        guard callID.count == 32, phonePQHalf.count == 32, housePQHalf.count == 32 else { return nil }
        let key = HKDF<SHA256>.deriveKey(
            inputKeyMaterial: SymmetricKey(data: phonePQHalf + housePQHalf),
            salt: callID, info: pskInfo, outputByteCount: 32)
        return key.withUnsafeBytes { Data($0) }
    }

    /// The direct attempt's id: the call id's first 16 bytes.
    public static func attemptID(callID: Data) -> Data? {
        callID.count == 32 ? callID.prefix(16) : nil
    }
}

/// The codec the house runs (libopus 1.5.2, `fh_direct/src/opus.js`).
public enum AwayCallOpus {
    public static let sampleRate = 16_000
    public static let channels = 1
    public static let frameMs = 20
    public static let frameSamples = 320
    public static let bitRate = 24_000
    public static let inbandFEC = true
    public static let dtx = true
}

/// One message inside the direct link (`call.js`): a 10-byte header and a
/// body.
public struct AwayCallPacket: Equatable, Sendable {
    public enum Kind: UInt8, Sendable { case audio = 1, keepalive = 2, report = 3, bye = 4 }

    public struct Report: Equatable, Sendable {
        public let lossPercent: UInt8
        public let latePercent: UInt8
        public let jitterMs: UInt16
        public let bufferMs: UInt16

        public init(lossPercent: Int, latePercent: Int, jitterMs: Int, bufferMs: Int) {
            self.lossPercent = UInt8(clamping: min(100, max(0, lossPercent)))
            self.latePercent = UInt8(clamping: min(100, max(0, latePercent)))
            self.jitterMs = UInt16(clamping: max(0, jitterMs))
            self.bufferMs = UInt16(clamping: max(0, bufferMs))
        }
    }

    public static let version: UInt8 = 1
    public static let headerSize = 10
    public static let audioMax = 400
    public static let reportSize = 6

    public let kind: Kind
    public let seq: UInt32
    public let ts: UInt32
    public let body: Data

    public init(kind: Kind, seq: UInt32, ts: UInt32 = 0, body: Data = Data()) {
        self.kind = kind
        self.seq = seq
        self.ts = ts
        self.body = body
    }

    public static func report(_ r: Report, seq: UInt32) -> AwayCallPacket {
        var b = Data([r.lossPercent, r.latePercent])
        b.append(contentsOf: [UInt8(r.jitterMs >> 8), UInt8(r.jitterMs & 0xFF), UInt8(r.bufferMs >> 8), UInt8(r.bufferMs & 0xFF)])
        return AwayCallPacket(kind: .report, seq: seq, body: b)
    }

    public var report: Report? {
        guard kind == .report, body.count == Self.reportSize else { return nil }
        let b = [UInt8](body)
        return Report(lossPercent: Int(b[0]), latePercent: Int(b[1]),
                      jitterMs: Int(b[2]) << 8 | Int(b[3]), bufferMs: Int(b[4]) << 8 | Int(b[5]))
    }

    /// The bytes, or nil for a packet the house would refuse.
    public func encoded() -> Data? {
        guard Self.bodyFits(kind, body.count) else { return nil }
        var out = Data([Self.version, kind.rawValue])
        for shift in stride(from: 24, through: 0, by: -8) { out.append(UInt8(truncatingIfNeeded: seq >> UInt32(shift))) }
        for shift in stride(from: 24, through: 0, by: -8) { out.append(UInt8(truncatingIfNeeded: ts >> UInt32(shift))) }
        out.append(body)
        return out
    }

    /// `call.js` `parse`: nil for anything it throws `CallBad` on.
    public static func parse(_ data: Data) -> AwayCallPacket? {
        let b = [UInt8](data)
        guard b.count >= headerSize, b[0] == version, let kind = Kind(rawValue: b[1]) else { return nil }
        let seq = UInt32(b[2]) << 24 | UInt32(b[3]) << 16 | UInt32(b[4]) << 8 | UInt32(b[5])
        let ts = UInt32(b[6]) << 24 | UInt32(b[7]) << 16 | UInt32(b[8]) << 8 | UInt32(b[9])
        let body = Data(b[headerSize...])
        guard bodyFits(kind, body.count) else { return nil }
        return AwayCallPacket(kind: kind, seq: seq, ts: ts, body: body)
    }

    static func bodyFits(_ kind: Kind, _ count: Int) -> Bool {
        switch kind {
        case .audio: return (1...audioMax).contains(count)
        case .report: return count == reportSize
        case .keepalive, .bye: return count == 0
        }
    }
}

/// What away calling says.
public enum AwayCallStrings {
    public static let futureProof = "Future-proof"

    /// `calls_away.REASONS`, for an `ERR` that came without its `detail`
    /// (every one carries one) and for an `ended` event's reason.
    static let reasons: [String: String] = [
        "calls_off": "Calls are turned off in this house.",
        "calls_away_off": "Calls from away are turned off in this house.",
        "room_offline": "That room isn't connected right now.",
        "room_no_aec": "That room can't take calls. It needs a microphone that cancels echo.",
        "room_busy": "That room is already in a call.",
        "kids_room": "That's a kids' room. Only its parents or an admin can listen in, at home.",
        "not_allowed": "This connection can't do that.",
        "no_direct_path": "This network doesn't give the phone an address the house can reach.",
        "helper_down": "This house can't carry calls from away right now.",
        "internet_off": "This house's internet setting doesn't allow calls from away.",
        "already_answered": "Another phone answered.",
        "not_ringing": "That call isn't ringing any more.",
        "link_lost": "The connection to your house was lost.",
        "rate": "That's a lot of calls. Try again in a few minutes.",
        "busy": "A call from away is already going on.",
        "not_a_member": "Calls from away are for household members' own phones.",
        "unavailable": "Your house is busy. Try again shortly.",
        "cancelled": "The call was ended before it connected.",
    ]

    /// An `ERR`: its `detail`, exactly as the house wrote it.
    public static func line(_ err: AwayErr) -> String {
        let said = err.detail.trimmingCharacters(in: .whitespacesAndNewlines)
        if !said.isEmpty { return said }
        return reasons[err.code] ?? "The call couldn't go through."
    }

    /// An `ended` event's reason, in words (the event carries no `detail`).
    public static func ended(_ reason: String) -> String {
        switch reason {
        case "ended": return "Call ended."
        case "damaged": return "The call's connection was damaged."
        case "declined": return "The room said no."
        case "no_answer": return "Nobody answered."
        case "target_busy": return reasons["room_busy"]!
        case "failed": return "The call couldn't go through."
        default: return reasons[reason] ?? "Call ended."
        }
    }
}
