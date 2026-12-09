import Foundation

// ===========================================================================
// Calls from away (1.6.0, C3): one call's audio on a connected direct link,
// the phone's twin of `domovoi/fh_direct/src/call.js` (`CallSession`,
// `JitterBuffer`, `SeqGuard`), rule for rule, so both ends judge the same
// packets the same way:
//
// * the microphone's 20 ms frames (640 bytes, 16 kHz mono PCM16) are encoded
//   as Opus and sent as one unordered message each, under the 10-byte call
//   header (``AwayCallPacket``), DTX's tiny packets too; the audio clock
//   moves with every frame, sent or not;
// * what comes back is checked: anything ``AwayCallPacket/parse(_:)`` refuses
//   counts as bad, and 50 bad end the call (`damaged`); a repeat or a seq 64
//   behind the newest is dropped; at most 120 messages a second are looked at;
// * audio goes into a jitter buffer by its place on the audio clock (40 to
//   200 ms deep, starting at 80, following the arrival jitter) and comes out
//   one frame per 20 ms tick, in order;
// * a lost frame is recovered from the next packet's in-band FEC when that
//   has come, else concealed by libopus, and silence only when it can do
//   neither;
// * a keepalive every second with nothing else sent, a report every 2 s, and
//   no message for 10 s ends the call (`link_lost`).
//
// Nothing here touches the network or the audio hardware: ``send`` is the
// link's, and the engine (``AwayCallsModel``) plays what ``tick()`` returns.
// ===========================================================================

/// `call.js`'s numbers.
public enum AwayCallTiming {
    public static let pcmBytes = AwayCallOpus.frameSamples * 2
    public static let frameMs = 20
    public static let seqWindow: Int64 = 64
    public static let badMax = 50
    public static let packetsPerSecMax = 120
    public static let keepaliveMs: Double = 1_000
    public static let housekeepingMs: Double = 500
    public static let reportMs: Double = 2_000
    public static let linkLostMs: Double = 10_000
    public static let jitterMinMs = 40
    public static let jitterMaxMs = 200
    public static let jitterStartMs = 80
    public static let jitterSlackMs = 60
    public static let resetFrames: Int64 = 500
}

/// The replay and duplicate guard: a seq newer than any seen, or one of the
/// last 64 not seen before.
struct AwayCallSeqGuard {
    private var newest: Int64 = -1
    private var seen = Set<Int64>()

    mutating func accept(_ seq: UInt32) -> Bool {
        let s = Int64(seq)
        if newest < 0 || s > newest {
            newest = s
            seen.insert(s)
            seen = seen.filter { $0 > s - AwayCallTiming.seqWindow }
            return true
        }
        if s <= newest - AwayCallTiming.seqWindow || seen.contains(s) { return false }
        seen.insert(s)
        return true
    }
}

/// `call.js`'s `JitterBuffer`: audio packets by their frame on the audio
/// clock (ts / 320), never by seq (which also counts keepalives and reports).
struct AwayCallJitterBuffer {
    struct Counts: Equatable { var received = 0, lost = 0, late = 0, dropped = 0 }

    /// One tick's answer.
    enum Pop: Equatable {
        /// Filling to its depth, or the far end is quiet: nothing to play.
        case waiting
        /// The due packet.
        case packet(Data)
        /// The due packet never came.
        case lost
    }

    private let now: () -> Double
    private var packets: [Int64: Data] = [:]
    private var next: Int64?
    private var newest: Int64?
    private(set) var targetMs = AwayCallTiming.jitterStartMs
    private(set) var jitterMs: Double = 0
    private var lastArrival: Double?
    private var lastTs: UInt32?
    private var started = false
    private(set) var counts = Counts()

    init(now: @escaping () -> Double) { self.now = now }

    var bufferedMs: Int {
        guard let next, let newest, !packets.isEmpty else { return 0 }
        return Int(newest - next + 1) * AwayCallTiming.frameMs
    }

    @discardableResult
    mutating func push(ts: UInt32, body: Data) -> Bool {
        let t = now()
        if let lastArrival, let lastTs {
            // RFC 3550's interarrival jitter, in ms.
            let gap = Double(Int32(bitPattern: ts &- lastTs)) / 16
            let d = abs((t - lastArrival) - gap)
            jitterMs += (d - jitterMs) / 16
            targetMs = max(AwayCallTiming.jitterMinMs,
                           min(AwayCallTiming.jitterMaxMs, Int((jitterMs * 3 + Double(AwayCallTiming.jitterMinMs)).rounded())))
        }
        lastArrival = t
        lastTs = ts
        let frame = Int64(ts) / Int64(AwayCallOpus.frameSamples)
        if let n = next, abs(frame - n) > AwayCallTiming.resetFrames {
            packets.removeAll()
            next = nil
            newest = nil
            started = false
        }
        if let n = next, frame < n {
            counts.late += 1
            return false
        }
        if packets[frame] != nil { return false }
        packets[frame] = body
        counts.received += 1
        if next == nil { next = frame }
        if newest == nil || frame > newest! { newest = frame }
        // Held well past the depth: the oldest go (a hole is just skipped).
        while packets.count > 1, bufferedMs > targetMs + AwayCallTiming.jitterSlackMs, let n = next {
            if packets.removeValue(forKey: n) != nil { counts.dropped += 1 }
            next = n + 1
        }
        return true
    }

    /// The packet due right after the one just popped, if it has come (for
    /// in-band FEC of a lost frame). Never removes it.
    func peek() -> Data? {
        guard let next else { return nil }
        return packets[next]
    }

    mutating func pop() -> Pop {
        if !started {
            guard next != nil, bufferedMs >= targetMs else { return .waiting }
            started = true
        }
        guard let n = next else { return .waiting }
        if packets.isEmpty {
            // Nothing held: the far end is quiet (DTX) or gone. Wait for it.
            started = false
            return .waiting
        }
        let body = packets.removeValue(forKey: n)
        next = n + 1
        guard let body else {
            counts.lost += 1
            return .lost
        }
        return .packet(body)
    }
}

/// Cut a stream of PCM into whole frames of `frameBytes` (the microphone
/// hands 30 ms frames; Opus takes 20 ms ones).
public struct AwayCallFrameCutter: Sendable {
    public let frameBytes: Int
    private var held = Data()

    public init(frameBytes: Int = AwayCallTiming.pcmBytes) { self.frameBytes = frameBytes }

    public mutating func take(_ chunk: Data) -> [Data] {
        held.append(chunk)
        var out: [Data] = []
        while held.count >= frameBytes {
            out.append(Data(held.prefix(frameBytes)))
            held = Data(held.dropFirst(frameBytes))
        }
        return out
    }

    public mutating func reset() { held = Data() }
    public var pending: Int { held.count }
}

/// One live call on a connected link (`call.js` `CallSession`). Thread-safe:
/// the microphone's thread pushes, the link's thread receives, the engine's
/// timer ticks; one lock over all of it. ``onEnd`` is called once, outside
/// the lock.
public final class AwayCallSession: @unchecked Sendable {

    public struct Counts: Equatable, Sendable {
        public var bad = 0, decodeErrors = 0, overRate = 0, sent = 0, received = 0
        public var fec = 0, concealed = 0, silent = 0
    }

    /// What this end measured, as a report says it.
    public struct Stats: Equatable, Sendable {
        public let loss: Double
        public let late: Double
        public let jitterMs: Double
        public let bufferMs: Int
    }

    private let lock = NSLock()
    private let codec: any DirectCallCodec
    private let sendMessage: @Sendable (Data) -> Void
    private let now: @Sendable () -> Double
    private let onEnd: @Sendable (String) -> Void
    private let onReport: @Sendable (AwayCallPacket.Report) -> Void

    private var seq: UInt32 = 0
    private var ts: UInt32 = 0
    private var guardSeq = AwayCallSeqGuard()
    private var jitter: AwayCallJitterBuffer
    private var counts = Counts()
    private var lastHeard: Double
    private var lastSent: Double = 0
    private var windowStart: Double
    private var windowCount = 0
    private var endedReason: String?

    /// `now` is in milliseconds.
    public init(codec: any DirectCallCodec,
                send: @escaping @Sendable (Data) -> Void,
                now: @escaping @Sendable () -> Double,
                onEnd: @escaping @Sendable (String) -> Void,
                onReport: @escaping @Sendable (AwayCallPacket.Report) -> Void = { _ in }) {
        self.codec = codec
        self.sendMessage = send
        self.now = now
        self.onEnd = onEnd
        self.onReport = onReport
        self.jitter = AwayCallJitterBuffer(now: now)
        let t = now()
        lastHeard = t
        windowStart = t
    }

    public var ended: String? { lock.withLock { endedReason } }
    public var counters: Counts { lock.withLock { counts } }
    var jitterCounts: AwayCallJitterBuffer.Counts { lock.withLock { jitter.counts } }
    var jitterTargetMs: Int { lock.withLock { jitter.targetMs } }

    /// Under the lock.
    private func sendLocked(_ kind: AwayCallPacket.Kind, ts: UInt32 = 0, body: Data = Data()) {
        guard endedReason == nil,
              let bytes = AwayCallPacket(kind: kind, seq: seq, ts: ts, body: body).encoded() else { return }
        sendMessage(bytes)
        seq = seq &+ 1
        lastSent = now()
        counts.sent += 1
    }

    /// One 640-byte frame of the microphone. False when nothing went (an
    /// encoder refusal, the wrong size, the call over).
    @discardableResult
    public func pushPCM(_ frame: Data) -> Bool {
        lock.withLock {
            guard endedReason == nil, frame.count == AwayCallTiming.pcmBytes else { return false }
            // The audio clock moves with every frame of time, sent or not (an
            // encoder refusal). DTX's 1- or 2-byte packets go as they are.
            let at = ts
            ts = ts &+ UInt32(AwayCallOpus.frameSamples)
            guard let packet = codec.encode(frame), !packet.isEmpty, packet.count <= AwayCallPacket.audioMax
            else { return false }
            sendLocked(.audio, ts: at, body: packet)
            return true
        }
    }

    /// One message off the link.
    public func receive(_ raw: Data) {
        var report: AwayCallPacket.Report?
        var ending: String?
        lock.withLock {
            guard endedReason == nil else { return }
            let t = now()
            if t - windowStart >= 1_000 {
                windowStart = t
                windowCount = 0
            }
            windowCount += 1
            if windowCount > AwayCallTiming.packetsPerSecMax {
                counts.overRate += 1
                return
            }
            guard let msg = AwayCallPacket.parse(raw) else {
                counts.bad += 1
                if counts.bad >= AwayCallTiming.badMax { ending = endLocked("damaged", tellFar: true) }
                return
            }
            guard guardSeq.accept(msg.seq) else { return }
            lastHeard = t
            counts.received += 1
            switch msg.kind {
            case .audio: jitter.push(ts: msg.ts, body: msg.body)
            case .report: report = msg.report
            case .bye: ending = endLocked("ended", tellFar: false)
            case .keepalive: break
            }
        }
        if let report { onReport(report) }
        if let ending { onEnd(ending) }
    }

    /// One 20 ms play-out tick: the frame to play, or nil while the buffer
    /// fills or the far end is quiet.
    public func tick() -> Data? {
        lock.withLock {
            guard endedReason == nil else { return nil }
            switch jitter.pop() {
            case .waiting:
                return nil
            case .packet(let body):
                if let pcm = checked(codec.decode(body)) { return pcm }
                counts.silent += 1
                return Data(count: AwayCallTiming.pcmBytes)
            case .lost:
                if let next = jitter.peek(), let pcm = checked(codec.decodeFEC(next)) {
                    counts.fec += 1
                    return pcm
                }
                if let pcm = checked(codec.conceal()) {
                    counts.concealed += 1
                    return pcm
                }
                counts.silent += 1
                return Data(count: AwayCallTiming.pcmBytes)
            }
        }
    }

    private func checked(_ pcm: Data?) -> Data? {
        guard let pcm, pcm.count == AwayCallTiming.pcmBytes else {
            counts.decodeErrors += 1
            return nil
        }
        return pcm
    }

    /// Every half second: the silence rule and the keepalive.
    public func housekeeping() {
        var ending: String?
        lock.withLock {
            guard endedReason == nil else { return }
            let t = now()
            if t - lastHeard >= AwayCallTiming.linkLostMs {
                ending = endLocked("link_lost", tellFar: false)
                return
            }
            if t - lastSent >= AwayCallTiming.keepaliveMs { sendLocked(.keepalive) }
        }
        if let ending { onEnd(ending) }
    }

    public var stats: Stats { lock.withLock { statsLocked() } }

    private func statsLocked() -> Stats {
        let c = jitter.counts
        let due = c.received + c.lost
        return Stats(loss: due > 0 ? 100 * Double(c.lost) / Double(due) : 0,
                     late: c.received > 0 ? 100 * Double(c.late) / Double(c.received) : 0,
                     jitterMs: jitter.jitterMs, bufferMs: jitter.bufferedMs)
    }

    /// Every 2 s.
    public func sendReport() {
        lock.withLock {
            guard endedReason == nil else { return }
            let s = statsLocked()
            let r = AwayCallPacket.Report(lossPercent: Int(s.loss.rounded()), latePercent: Int(s.late.rounded()),
                                          jitterMs: Int(s.jitterMs.rounded()), bufferMs: s.bufferMs)
            guard let packet = AwayCallPacket.report(r, seq: seq).encoded() else { return }
            sendMessage(packet)
            seq = seq &+ 1
            lastSent = now()
            counts.sent += 1
        }
    }

    /// End the call: a `bye` to the far end unless it was the far end's.
    /// ``onEnd`` is called only for an end this session decided itself
    /// (`damaged`, `link_lost`, the far end's `bye`), never for this call.
    public func end(_ reason: String = "ended", tellFar: Bool = true) {
        lock.withLock { _ = endLocked(reason, tellFar: tellFar) }
    }

    /// Under the lock; returns the reason for the caller to report.
    private func endLocked(_ reason: String, tellFar: Bool) -> String? {
        guard endedReason == nil else { return nil }
        if tellFar { sendLocked(.bye) }
        endedReason = reason
        return reason
    }
}
