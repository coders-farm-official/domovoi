import Foundation

// ===========================================================================
// Calls from away (1.6.0, C3): what the phone needs from native code, as a
// protocol, so the engine (``AwayCallsModel``) and the audio
// (``AwayCallSession``) are built and tested without it.
//
// The native library (`native/domovoi-calls`: UDX + secret-stream + libopus
// 1.5.2 with in-band FEC and DTX, an xcframework with a module map) is the
// ONE thing that implements this: `DirectCallNative.swift`, over the
// library's C API (`DomovoiCallsFFI`), when the build links it
// (`ios/Vendor/domovoi-calls`). Without it ``DirectCallNative/make()``
// answers nil and ``AwayCallGate/phoneCarriesAudio`` is false, so the app
// never offers away calling.
// ===========================================================================

/// What this phone offers for one call's direct link: made fresh for the
/// call by ``DirectCallMedia/prepare()``.
public struct DirectCallOffer: Equatable, Sendable {
    /// The link's static Noise key (secret-stream), 32 bytes.
    public let pub: Data
    /// TRANSPORT.md's token half, 32 bytes.
    public let tokenHalf: Data
    /// The bound socket's addresses (LAN, IPv6, STUN-mapped, …), unfiltered:
    /// the engine filters them as the house does before they leave.
    public let candidates: [AwayCallCandidate]

    public init(pub: Data, tokenHalf: Data, candidates: [AwayCallCandidate]) {
        self.pub = pub
        self.tokenHalf = tokenHalf
        self.candidates = candidates
    }
}

/// Everything the direct link needs to open: the house's half of
/// `call.media`'s answer, the attempt id and the psk.
public struct DirectCallLinkParams: Equatable, Sendable {
    /// The call id's first 16 bytes (``AwayCallKeys/attemptID(callID:)``).
    public let attemptID: Data
    /// ``AwayCallKeys/psk(callID:phonePQHalf:housePQHalf:)``, mixed into the
    /// link's keys.
    public let psk: Data
    public let housePub: Data
    public let houseTokenHalf: Data
    /// Filtered by ``AwayCallCandidates/usable(_:)`` already.
    public let houseCandidates: [AwayCallCandidate]
    /// `host:port`, the house's STUN list.
    public let stun: [String]
    /// The house's "Don't ask outside servers" switch: false keeps the link
    /// from asking any STUN server itself.
    public let outsideLookups: Bool
    /// `dial` or `punch`, run after ``goDelayMs``.
    public let step: String
    public let goDelayMs: Int

    public init(attemptID: Data, psk: Data, housePub: Data, houseTokenHalf: Data,
                houseCandidates: [AwayCallCandidate], stun: [String], outsideLookups: Bool,
                step: String, goDelayMs: Int) {
        self.attemptID = attemptID
        self.psk = psk
        self.housePub = housePub
        self.houseTokenHalf = houseTokenHalf
        self.houseCandidates = houseCandidates
        self.stun = stun
        self.outsideLookups = outsideLookups
        self.step = step
        self.goDelayMs = goDelayMs
    }
}

/// The link is up.
public struct DirectCallOpened: Equatable, Sendable {
    /// Which step connected: `dial`, `ipv6` or `punch`
    /// (``AwayCallResult/steps``), as `call.result` says it.
    public let step: String
    /// The psk was mixed into the link's keys. "Future-proof" needs this AND
    /// the house's `connected` saying so.
    public let pq: Bool

    public init(step: String, pq: Bool) {
        self.step = step
        self.pq = pq
    }
}

/// The link didn't open; `reason` is one of ``AwayCallResult/reasons``, as
/// `call.result` says it.
public struct DirectCallLinkFailed: Error, Equatable, Sendable {
    public let reason: String

    public init(reason: String) {
        self.reason = AwayCallResult.reasons.contains(reason) ? reason : "failed"
    }
}

/// What an open link reports, from whatever thread the library runs on.
public enum DirectCallLinkEvent: Equatable, Sendable {
    /// One of secret-stream's unordered messages, decrypted: a call packet
    /// (``AwayCallPacket``), checked by ``AwayCallSession`` and nothing else.
    case message(Data)
    /// The link went (the far end, the network). ``AwayCallSession``'s own
    /// ten-second silence rule ends the call too, so this is a hint.
    case closed
}

/// One call's direct link (UDX + secret-stream, the phone the initiator).
/// One instance per call; never reused.
public protocol DirectCallMedia: AnyObject, Sendable {

    /// Bind the call's UDP socket and make this attempt's key pair and token
    /// half; gather the socket's candidates. `knownStun` (`host:port`) is the
    /// STUN list the house let this phone use (``AwayCallStun``): from
    /// `call.listen`'s answer, or else an earlier `call.media` answer that
    /// said `"outside_lookups": true`; empty otherwise, and with none the
    /// link asks no STUN server. The lookups run here, from the call's own
    /// socket, because a server-reflexive address is that socket's mapping
    /// and no other's. Throws when the socket can't be bound at all (the
    /// engine ends the call with `failed`).
    func prepare(knownStun: [String]) async throws -> DirectCallOffer

    /// Run `params.step` as the initiator after `params.goDelayMs`, with the
    /// psk mixed into the handshake. Returns once the stream is open (the
    /// house's key checked), or throws ``DirectCallLinkFailed``. `events`
    /// starts receiving once it has returned.
    func open(_ params: DirectCallLinkParams,
              events: @escaping @Sendable (DirectCallLinkEvent) -> Void) async throws -> DirectCallOpened

    /// Send one message, unordered and unretransmitted (`stream.send`).
    /// Never blocks; a message that can't go is dropped.
    func send(_ message: Data)

    /// Close the link and the socket. Idempotent; no event follows.
    func close()

    /// A fresh Opus codec for the call (``AwayCallOpus``'s settings:
    /// 16 kHz mono VOIP, 20 ms, 24 kbit/s, in-band FEC on, DTX on).
    func makeCodec() throws -> any DirectCallCodec
}

/// libopus, as `fh_direct/src/opus.js` drives it. Every PCM frame is
/// ``AwayCallOpus/frameSamples`` samples of 16-bit little-endian mono
/// (640 bytes). Called from one thread at a time (the session's lock).
public protocol DirectCallCodec: AnyObject {

    /// One 640-byte frame into one Opus packet (1…400 bytes; DTX makes 1- or
    /// 2-byte packets for silence, which are sent as they are, as call.js
    /// does), or nil when the encoder refused it: then nothing goes, and the
    /// audio clock moves on all the same.
    func encode(_ pcm: Data) -> Data?

    /// One packet into 640 bytes, or nil when it can't be decoded.
    func decode(_ packet: Data) -> Data?

    /// The frame before `next`, recovered from `next`'s in-band FEC
    /// (`opus_decode` with `decode_fec = 1`), or nil when it carries none.
    func decodeFEC(_ next: Data) -> Data?

    /// A lost frame concealed by libopus's PLC (`opus_decode` with no data),
    /// or nil.
    func conceal() -> Data?
}
