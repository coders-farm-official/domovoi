import Foundation

// One turn per wake word, the phone's side (rooms, 1.5.0): the Pi's
// `satellite/wake_claim.py` and Android's `roommode/WakeClaim.kt`, ported as
// they are. The wire contract is docs/uml/satellite-protocol.md, "One turn
// per wake word".
//
// While the core's `ready` lists `wake_claim` and the room says
// `claim: true`, the phone sends `wake_claim` the moment a wake word fires,
// holding its chime and its music stop until `wake_grant`: **owner** (chime
// and capture as ever), or **quiet** (no chime, stream up to `stream_ms` of
// the command, then `quiet_end`; `stream_ms: 0` stands down). No grant in
// ``WakeClaim/failOpenMS``: the phone owns the turn.
//
// Pure: no audio, no I/O.

/// A `wake_grant` (the answer to a `wake_claim`).
public struct RoomWakeGrant: Equatable, Sendable {
    /// The claim it answers; nil when the frame carried none.
    public var claim: Int?
    /// `role: "quiet"`. Any other role, a role this phone does not know
    /// included, is an owner's.
    public var quiet: Bool
    public var streamMS: Int

    public init(claim: Int?, quiet: Bool, streamMS: Int = 0) {
        self.claim = claim
        self.quiet = quiet
        self.streamMS = streamMS
    }
}

public enum WakeClaim {
    public static let ability = "wake_claim"
    /// The core takes `capture_cancel` (listed in `ready.features`).
    public static let cancelAbility = "capture_cancel"
    /// No `wake_grant` within this: the phone owns the turn (fail open).
    public static let failOpenMS: Int64 = 150
    /// After a quiet stream or a stand-down, no wake word for this long.
    public static let cooldownMS: Int64 = 1_000
    /// A quiet stream never runs longer than this before `capture_keep`,
    /// whatever a grant says (the protocol's `stream_ms` is 2000).
    public static let maxStreamMS = 5_000

    /// `capture_cancel` reasons.
    public static let muted = "muted"
    public static let call = "call"

    /// What to tell the core when a capture stops, or never starts, with no
    /// `utterance_end` (docs/uml/satellite-protocol.md, "Cancelled
    /// captures"). `utt`: the capture `utterance_start` went out for, else
    /// nil. `revoked`: `claim` was answered `quiet` late. Nil: nothing to say.
    public static func stoppedFrame(claim: Int?, revoked: Bool, utt: Int?, reason: String) -> RoomProtocol.Frame? {
        if utt != nil { return RoomProtocol.captureCancel(claim: claim, utt: utt, reason: reason) }
        // A wake given up before its capture, nothing claimed: only the
        // reason, so the core brings back what the wake paused (the Pi's
        // `_cancel_capture`, Android's `stoppedFrame`).
        guard let claim else { return RoomProtocol.captureCancel(claim: nil, utt: nil, reason: reason) }
        // A claim answered `quiet` late is no capture: its quiet stream
        // is closed as it always was.
        if revoked { return RoomProtocol.quietEnd(claim: claim, frames: 0, reason: stopped) }
        return RoomProtocol.captureCancel(claim: claim, utt: nil, reason: reason)
    }

    /// `quiet_end` reasons (the other two are ``CaptureExitReason``'s).
    public static let limit = "limit"
    public static let stopped = "stopped"

    /// A mute this soon after a quiet stream began still reaches the turn
    /// that stream belongs to (the longest a turn can go on capturing).
    public static let quietClaimMutableMS: Int64 = 60_000

    /// What a mute tells the core about a quiet stream already over, so the
    /// turn still running uses none of it: `capture_cancel {claim, muted}`
    /// when the stream began at most ``quietClaimMutableMS`` ago, else nil.
    public static func muteQuietFrame(claim: Int?, sinceMS: Int64) -> RoomProtocol.Frame? {
        guard let claim, sinceMS <= quietClaimMutableMS else { return nil }
        return RoomProtocol.captureCancel(claim: claim, utt: nil, reason: muted)
    }

    /// A mute not yet known to have reached the house: sent when the mute
    /// happens, and once more right after the next `ready`, if that is still
    /// within ``quietClaimMutableMS`` of the mute and the same house. The
    /// house matches it by device and claim, and ignores a repeat. Times are
    /// the engine's clock.
    public struct LateMute: Equatable, Sendable {
        private var pending: (claim: Int, at: Int64, house: String)?

        public init() {}

        public static func == (a: LateMute, b: LateMute) -> Bool {
            a.pending?.claim == b.pending?.claim && a.pending?.at == b.pending?.at && a.pending?.house == b.pending?.house
        }

        /// A mute `sinceMS` after the quiet stream of `claim` began, to
        /// `house`: the frame to send now, or nil (no stream, or too old; an
        /// earlier mute still pending is left as it is).
        public mutating func mute(claim: Int?, sinceMS: Int64, now: Int64, house: String) -> RoomProtocol.Frame? {
            guard let frame = WakeClaim.muteQuietFrame(claim: claim, sinceMS: sinceMS), let claim else { return nil }
            pending = (claim, now, house)
            return frame
        }

        /// Right after `ready` from `house`: the mute to say once more, or nil.
        public mutating func onReady(now: Int64, house: String) -> RoomProtocol.Frame? {
            guard let p = pending else { return nil }
            pending = nil
            guard p.house == house, now - p.at <= WakeClaim.quietClaimMutableMS else { return nil }
            return RoomProtocol.captureCancel(claim: p.claim, utt: nil, reason: WakeClaim.muted)
        }

        /// A pending mute exists (for tests).
        public var isPending: Bool { pending != nil }
    }

    // satellite/adaptive_gate.py `GateSettings`, the floor's part.
    static let floorWindowFrames = 2_000 / RoomAudioFrame.milliseconds
    static let wakeSkipFrames = 900 / RoomAudioFrame.milliseconds
    static let minFloorFrames = 20

    /// How many frame levels the listening loop keeps for a claim's floor:
    /// the floor window and the wake phrase itself.
    public static let preWakeFrames = floorWindowFrames + wakeSkipFrames

    /// Under one 16-bit step RMS (20·log10(1/32768)): digital silence,
    /// which the floor leaves out (the Pi's -inf).
    static let silenceDBFS = -90.3

    public enum Role: Equatable, Sendable { case owner, quiet, standDown }

    public struct Decision: Equatable, Sendable {
        public var role: Role
        public var streamFrames: Int
        public var failedOpen: Bool

        public init(_ role: Role, streamFrames: Int = 0, failedOpen: Bool = false) {
            self.role = role
            self.streamFrames = streamFrames
            self.failedOpen = failedOpen
        }
    }

    /// The answer to a claim, or nil (no answer in time: fail open).
    public static func decide(_ grant: RoomWakeGrant?) -> Decision {
        guard let grant else { return Decision(.owner, failedOpen: true) }
        // "owner", or a role this phone doesn't know: owning is the safe
        // side (the core drops a duplicate; a missed command is worse).
        if !grant.quiet { return Decision(.owner) }
        let frames = min(maxStreamMS, max(0, grant.streamMS)) / RoomAudioFrame.milliseconds
        return frames > 0 ? Decision(.quiet, streamFrames: frames) : Decision(.standDown)
    }

    /// The room's level just before the wake phrase, or nil when there is
    /// too little of it: the median of the ~2 s of `levels` (one per 30 ms
    /// frame, newest last) before the last ~0.9 s, which holds the phrase.
    public static func floorDbfs(_ levels: [Double]) -> Double? {
        let end = levels.count - wakeSkipFrames
        if end <= 0 { return nil }
        let window = levels[max(0, end - floorWindowFrames)..<end]
            .filter { $0.isFinite && $0 > silenceDBFS }
            .sorted()
        if window.count < minFloorFrames { return nil }
        // Python's round (half to even), as the Pi's percentile rounds.
        let i = (Double(window.count - 1) * 0.5).rounded(.toNearestOrEven)
        return window[Int(i)]
    }
}

/// The claims of one phone, shared by the listening thread and the socket's
/// thread (the Pi's `WakeClaimBook`). The listening thread ``open()``s a claim,
/// sends it and ``await(_:timeoutMS:)``s its grant; as a quiet stream it
/// reads ``kept`` / ``stopped`` before each frame and calls ``endQuiet()``.
/// The socket's thread calls ``onGrant(_:)``, ``onKeep(_:)`` and
/// ``onEndCapture(_:)``.
public final class WakeClaimBook: @unchecked Sendable {
    private let cond = NSCondition()
    private var seq = 0
    private var pending: Int?
    private var grant: RoomWakeGrant?
    private var owned: Int?
    private var revokedClaim: Int?
    private var quiet: Int?
    private var keep = false
    private var stop = false

    public init() {}

    /// A new claim number (increasing; never reused by this phone).
    public func open() -> Int {
        cond.lock()
        defer { cond.unlock() }
        seq += 1
        pending = seq
        grant = nil
        revokedClaim = nil
        return seq
    }

    /// The grant for `claim`, or nil when none came in `timeoutMS` (or the
    /// session ended, ``abort()``). An owner (failing open too) owns it from
    /// here, under the same lock, so a late `quiet` is never lost.
    public func await(_ claim: Int, timeoutMS: Int64 = WakeClaim.failOpenMS) -> RoomWakeGrant? {
        cond.lock()
        defer { cond.unlock() }
        let deadline = Date().addingTimeInterval(Double(max(0, timeoutMS)) / 1_000)
        while pending == claim && grant == nil {
            if !cond.wait(until: deadline) { break }
        }
        let got = pending == claim ? grant : nil
        pending = nil
        grant = nil
        if got?.quiet != true { owned = claim }
        return got
    }

    /// A `quiet` grant came for `claim` after the phone failed open.
    public func revoked(_ claim: Int?) -> Bool {
        cond.lock()
        defer { cond.unlock() }
        guard let claim else { return false }
        return revokedClaim == claim
    }

    /// The quiet stream was picked (`capture_keep`).
    public var kept: Bool {
        cond.lock()
        defer { cond.unlock() }
        return keep
    }

    /// The quiet stream is to stop now (`end_capture`, or the session ended).
    public var stopped: Bool {
        cond.lock()
        defer { cond.unlock() }
        return stop
    }

    /// A quiet stream is on (granted, not yet ended).
    public var quietActive: Bool {
        cond.lock()
        defer { cond.unlock() }
        return quiet != nil
    }

    public func endQuiet() {
        cond.lock()
        defer { cond.unlock() }
        quiet = nil
        keep = false
        stop = false
    }

    /// A `wake_grant`. Returns the claim number when it REVOKES a turn the
    /// phone already acts as owner of (a `quiet` grant after failing open),
    /// else nil.
    public func onGrant(_ frame: RoomWakeGrant) -> Int? {
        cond.lock()
        defer { cond.unlock() }
        guard let claim = frame.claim else { return nil }
        if claim == pending {
            grant = frame
            // The quiet stream is on from this frame: a `capture_keep` or
            // `end_capture` right behind it is not lost.
            if frame.quiet {
                quiet = claim
                keep = false
                stop = false
            }
            cond.broadcast()
        } else if claim == owned && frame.quiet {
            revokedClaim = claim
            return claim
        }
        return nil
    }

    /// `capture_keep`: the quiet stream `claim` was picked.
    @discardableResult
    public func onKeep(_ claim: Int?) -> Bool {
        cond.lock()
        defer { cond.unlock() }
        guard let claim, claim == quiet else { return false }
        keep = true
        return true
    }

    /// `end_capture {claim}`: stop the quiet stream `claim`; false when it
    /// names none of this phone's (a stale one).
    @discardableResult
    public func onEndCapture(_ claim: Int?) -> Bool {
        cond.lock()
        defer { cond.unlock() }
        guard let claim, claim == quiet else { return false }
        stop = true
        return true
    }

    /// The session ended: a waiting claim fails open now, a quiet stream stops.
    public func abort() {
        cond.lock()
        defer { cond.unlock() }
        pending = nil
        grant = nil
        if quiet != nil { stop = true }
        cond.broadcast()
    }
}

/// A quiet stream's end rules, frame by frame: at most `limit` frames; once
/// kept, the phone's own end of speech or `maxFrames`.
public struct QuietStream: Equatable, Sendable {
    public let limit: Int
    public let maxFrames: Int
    public let silenceLimit: Int
    public private(set) var frames = 0
    private var speaking = false
    private var silent = 0

    public init(limit: Int, maxFrames: Int, silenceLimit: Int) {
        self.limit = limit
        self.maxFrames = maxFrames
        self.silenceLimit = silenceLimit
    }

    /// Before reading a frame: why the stream is over, or nil.
    public func due(kept: Bool) -> String? {
        if !kept && frames >= limit { return WakeClaim.limit }
        if kept && frames >= maxFrames { return CaptureExitReason.maxLength.rawValue }
        return nil
    }

    /// After a frame was sent: why the stream is over, or nil.
    public mutating func sent(isSpeech: Bool, kept: Bool) -> String? {
        frames += 1
        if isSpeech {
            speaking = true
            silent = 0
        } else if speaking {
            silent += 1
            if kept && silent >= silenceLimit { return CaptureExitReason.silence.rawValue }
        }
        return nil
    }
}
