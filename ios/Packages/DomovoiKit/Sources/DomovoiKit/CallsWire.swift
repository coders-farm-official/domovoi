import CryptoKit
import Foundation

// ===========================================================================
// Calls (1.6.0, phase C1: ringing at home): the proof and the frames, as pure
// values. The house's twins are `domovoi/calls.py` (`proof_message`,
// `prove`, `run_line`) and `docs/API_REFERENCE.md` §3.13d; where the two
// could disagree the file is what the house runs.
// ===========================================================================

/// What the phone signs on both call sockets, and how.
///
/// The house sends `{"type":"challenge","challenge":<43 chars>}` the moment
/// a socket is accepted; within ``windowSec`` the phone answers one text
/// frame `{"sig":<86 chars>}`: its ring key's Ed25519 signature over the
/// UTF-8 bytes of four lines joined by a single `\n`, no trailing newline —
/// the context, the subject (this device's id on the line, the call id on
/// the audio socket), the challenge **exactly as received** and the house
/// identity fingerprint **as this phone pinned it** (never one an answer
/// carries).
public enum CallsProof {

    /// `calls.LISTEN_CONTEXT`.
    public static let listenContext = "domovoi-calls-listen-v1"
    /// `calls.AUDIO_CONTEXT`.
    public static let audioContext = "domovoi-calls-audio-v1"
    /// `calls.PROOF_WINDOW_SEC`: the house stops waiting after this.
    public static let windowSec = 10

    /// `calls.proof_message`, byte for byte.
    public static func message(context: String, subject: String, challenge: String, fingerprint: String) -> Data {
        Data("\(context)\n\(subject)\n\(challenge)\n\(fingerprint)".utf8)
    }

    /// A challenge as the house makes one: 32 random bytes, unpadded
    /// base64url, 43 characters. Anything else is not signed: a signature
    /// over a string the house never sent proves nothing, and signing
    /// whatever arrives is how a key becomes an oracle.
    public static func isChallenge(_ text: String) -> Bool {
        AwayKeyCodec.unbase64url(text, size: 32) != nil
    }

    /// The `{"sig":…}` frame, or nil when there is nothing to sign: a
    /// malformed challenge, a subject or fingerprint with a line break in it
    /// (which would move the lines the house reads), or an empty one.
    public static func signatureFrame(
        key: Curve25519.Signing.PrivateKey,
        context: String,
        subject: String,
        challenge: String,
        fingerprint: String
    ) -> String? {
        guard isChallenge(challenge), !subject.isEmpty, !fingerprint.isEmpty,
              !subject.contains("\n"), !fingerprint.contains("\n"),
              let sig = try? key.signature(for: message(context: context, subject: subject,
                                                       challenge: challenge, fingerprint: fingerprint)),
              sig.count == 64
        else { return nil }
        return CallsFrames.object(["sig": AwayKeyCodec.base64url(sig)])
    }
}

/// A call id: 32 random bytes, unpadded base64url (43 characters).
/// `calls.valid_call_id`.
public func isCallID(_ text: String) -> Bool {
    AwayKeyCodec.unbase64url(text, size: 32) != nil
}

/// Who is calling, as the ring names it.
public struct CallsCaller: Equatable, Sendable {
    public let kind: String
    public let roomID: String?
    /// The room's name in Settings. Shown as it is, never parsed.
    public let label: String

    public init(kind: String = "room", roomID: String?, label: String) {
        self.kind = kind
        self.roomID = roomID
        self.label = label
    }
}

/// One incoming call.
public struct CallsRing: Equatable, Sendable, Identifiable {
    public let callID: String
    public let from: CallsCaller
    /// `ring_until`, ISO 8601 UTC, kept as text: the phone's own timer is
    /// what takes a ring down when the house goes quiet.
    public let ringUntil: String?

    public var id: String { callID }

    public init(callID: String, from: CallsCaller, ringUntil: String? = nil) {
        self.callID = callID
        self.from = from
        self.ringUntil = ringUntil
    }
}

/// One text frame from the house, on the line or the audio socket.
public enum CallsFrame: Equatable, Sendable {
    case challenge(String)
    case listening(ringTimeoutSec: Int?)
    case ring(CallsRing)
    case ringCancel(callID: String, reason: String)
    case answered(callID: String, audioPath: String, openWithinSec: Int?)
    /// `detail`: the house's own sentence, when it sent a string; whether it
    /// is shown is ``DropInStrings/houseRefusalSentence(_:)``'s call.
    case error(code: String, callID: String?, detail: String? = nil)
    case pong
    /// `{"type":"peer_mic","muted":bool,"detail":"..."}` (domovoi/mic_state.py
    /// `_tell_phone`): during a call a person answered, the room's Mute. The
    /// call stays up. `detail`: the house's sentence, empty on an unmute.
    case peerMic(muted: Bool, detail: String?)
    /// A frame this build doesn't know: ignored, never a failure.
    case other(String)
}

/// The house's frames read, and the phone's built, in one place.
public enum CallsFrames {

    /// `calls.LINE_FRAME_MAX`: the house ignores longer text frames, and so
    /// does this phone.
    public static let maxFrame = 1024

    /// Nil when the text is too long, not JSON, not an object, has no `type`,
    /// or carries a call id that isn't one.
    public static func parse(_ text: String) -> CallsFrame? {
        guard text.utf8.count <= maxFrame,
              let data = text.data(using: .utf8),
              let object = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
              let type = object["type"] as? String
        else { return nil }
        let callID = object["call_id"] as? String
        switch type {
        case "challenge":
            guard let challenge = object["challenge"] as? String else { return nil }
            return .challenge(challenge)
        case "listening":
            return .listening(ringTimeoutSec: (object["ring_timeout_sec"] as? NSNumber)?.intValue)
        case "ring":
            guard let callID, isCallID(callID),
                  let from = object["from"] as? [String: Any]
            else { return nil }
            let roomID = from["room_id"] as? String
            let label = (from["label"] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? roomID ?? ""
            return .ring(CallsRing(
                callID: callID,
                from: CallsCaller(kind: from["kind"] as? String ?? "room", roomID: roomID, label: label),
                ringUntil: object["ring_until"] as? String
            ))
        case "ring_cancel":
            guard let callID, isCallID(callID) else { return nil }
            return .ringCancel(callID: callID, reason: object["reason"] as? String ?? "caller_ended")
        case "answered":
            guard let callID, isCallID(callID), let path = object["audio_path"] as? String else { return nil }
            return .answered(callID: callID, audioPath: path,
                             openWithinSec: (object["open_within_sec"] as? NSNumber)?.intValue)
        case "error":
            let id = callID.flatMap { isCallID($0) ? $0 : nil }
            return .error(code: object["code"] as? String ?? "unavailable", callID: id, detail: object["detail"] as? String)
        case "pong":
            return .pong
        case "peer_mic":
            // A JSON `true`/`false` only: a 1, a string or a missing key says nothing.
            guard let raw = object["muted"] as? NSNumber, CFGetTypeID(raw) == CFBooleanGetTypeID() else { return nil }
            return .peerMic(muted: raw.boolValue, detail: object["detail"] as? String)
        default:
            return .other(type)
        }
    }

    /// `{"type":"answer","call_id":…}`: only ever built from a person's tap.
    public static func answer(_ callID: String) -> String {
        object(["type": "answer", "call_id": callID])
    }

    /// `{"type":"decline","call_id":…,"reason":"declined"|"busy"}`.
    public static func decline(_ callID: String, busy: Bool = false) -> String {
        object(["type": "decline", "call_id": callID, "reason": busy ? "busy" : "declined"])
    }

    public static let ping = #"{"type":"ping"}"#

    /// The audio socket's path for `callID`, built here: the `audio_path` an
    /// `answered` frame carries is compared with it and never used, so a frame
    /// can't decide where this phone's microphone connects.
    public static func audioPath(_ callID: String) -> String {
        "/v1/calls/\(callID)/audio"
    }

    public static let listenPath = "/v1/calls/listen"

    static func object(_ fields: [String: String]) -> String {
        let data = (try? JSONSerialization.data(withJSONObject: fields, options: [.sortedKeys])) ?? Data("{}".utf8)
        return String(decoding: data, as: UTF8.self)
    }
}

/// How the house closes a call socket after a failed proof.
public enum CallsClose {
    /// `calls.CLOSE_PROOF`.
    public static let proof = 4401
    /// A signature that was wrong, late, malformed or missing.
    public static let proofReason = "ring_key_proof"
    /// Five bad signatures in ten minutes: refused for ten minutes.
    public static let lockedReason = "too_many_tries"
    /// `calls.PROOF_LOCKOUT_SEC`.
    public static let lockoutSec = 600
}
