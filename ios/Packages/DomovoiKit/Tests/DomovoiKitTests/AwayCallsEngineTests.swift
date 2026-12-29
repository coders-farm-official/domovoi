import Foundation
import XCTest
@testable import DomovoiKit

// ===========================================================================
// Calls from away, the engine and the audio (C2/C3), against fakes of the
// native library (``FakeDirectCallMedia``, ``FakeCallCodec``) and of the away
// link (``ScriptedCallSignalling``).
// ===========================================================================

// MARK: - fakes

/// A codec whose packets say what went in: `[0xA0, first byte]`; for an
/// all-zero frame a 1-byte DTX packet `[0xD7]`, as libopus makes; nil only
/// while `refuses` (an encoder error). Decode answers 640 bytes of the
/// packet's second byte (zeros for DTX), FEC 640 of 0xFE, concealment 640 of
/// 0xCC.
final class FakeCallCodec: DirectCallCodec, @unchecked Sendable {
    var encoded = 0, decoded = 0, fec = 0, concealed = 0
    var fecWorks = true
    var refuses = false

    func encode(_ pcm: Data) -> Data? {
        encoded += 1
        if refuses { return nil }
        guard let first = pcm.first(where: { $0 != 0 }) else { return Data([0xD7]) }
        return Data([0xA0, first])
    }

    func decode(_ packet: Data) -> Data? {
        decoded += 1
        if packet == Data([0xD7]) { return Data(count: AwayCallTiming.pcmBytes) }
        guard packet.count == 2, packet[packet.startIndex] == 0xA0 else { return nil }
        return Data(repeating: packet[packet.startIndex + 1], count: AwayCallTiming.pcmBytes)
    }

    func decodeFEC(_ next: Data) -> Data? {
        guard fecWorks else { return nil }
        fec += 1
        return Data(repeating: 0xFE, count: AwayCallTiming.pcmBytes)
    }

    func conceal() -> Data? {
        concealed += 1
        return Data(repeating: 0xCC, count: AwayCallTiming.pcmBytes)
    }
}

/// The direct link, in memory.
final class FakeDirectCallMedia: DirectCallMedia, @unchecked Sendable {
    private let lock = NSLock()
    var offer = DirectCallOffer(
        pub: Data(repeating: 1, count: 32), tokenHalf: Data(repeating: 2, count: 32),
        candidates: [
            AwayCallCandidate(family: 4, kind: "lan", address: "192.168.1.40", port: 40000),
            AwayCallCandidate(family: 4, kind: "stun", address: "8.8.8.8", port: 40001),
        ])
    /// What `open` does: connect at this step, or fail with this reason.
    var opens: Result<String, DirectCallLinkFailed> = .success("punch")
    /// Set, `prepare` fails with it (the socket or the network's STUN).
    var prepareFails: DirectCallLinkFailed?
    /// Whether the link mixed the psk in.
    var pq = true
    private(set) var knownStun: [String]?
    let codec = FakeCallCodec()
    private(set) var prepared = 0
    private(set) var params: DirectCallLinkParams?
    private var events: (@Sendable (DirectCallLinkEvent) -> Void)?
    private var _sent: [Data] = []
    private var _closed = 0

    var sent: [Data] { lock.withLock { _sent } }
    var sentPackets: [AwayCallPacket] { sent.compactMap(AwayCallPacket.parse) }
    var closed: Int { lock.withLock { _closed } }

    func prepare(knownStun: [String]) async throws -> DirectCallOffer {
        prepared += 1
        self.knownStun = knownStun
        if let prepareFails { throw prepareFails }
        return offer
    }

    func open(_ params: DirectCallLinkParams,
              events: @escaping @Sendable (DirectCallLinkEvent) -> Void) async throws -> DirectCallOpened {
        self.params = params
        switch opens {
        case .success(let step):
            lock.withLock { self.events = events }
            return DirectCallOpened(step: step, pq: pq)
        case .failure(let failed):
            throw failed
        }
    }

    func send(_ message: Data) { lock.withLock { _sent.append(message) } }
    func close() { lock.withLock { _closed += 1; events = nil } }
    func makeCodec() throws -> any DirectCallCodec { codec }

    /// The house sends `packet`.
    func deliver(_ packet: AwayCallPacket) {
        let sink = lock.withLock { events }
        sink?(.message(packet.encoded()!))
    }
}

/// The away link, scripted per op. `call.listen` and `call.media` stay open
/// for the test to send events on.
final class ScriptedCallSignalling: AwayCallSignalling, @unchecked Sendable {
    enum Reply {
        case resp([String: Any])
        case err(String, String)
        case open([String: Any])
        /// Open, with no answer yet (the house hasn't replied).
        case openSilent
        case errAfter(String, String, Int)
    }

    private let lock = NSLock()
    private var _requests: [AwayRequest] = []
    private var open: [String: AsyncThrowingStream<AwayAnswer, Error>.Continuation] = [:]
    var replies: [String: Reply] = [:]

    var requests: [AwayRequest] { lock.withLock { _requests } }
    func ops() -> [String] { requests.map(\.op) }

    func callRequest(_ request: AwayRequest) async throws -> AsyncThrowingStream<AwayAnswer, Error> {
        _ = try request.json()
        let reply = lock.withLock { () -> Reply in
            _requests.append(request)
            return replies[request.op] ?? .resp([:])
        }
        let (stream, continuation) = AsyncThrowingStream<AwayAnswer, Error>.makeStream()
        switch reply {
        case .resp(let body):
            continuation.yield(.resp(try JSONSerialization.data(withJSONObject: body)))
            continuation.finish()
        case .err(let code, let detail):
            continuation.finish(throwing: AwayErr(code: code, detail: detail))
        case .errAfter(let code, let detail, let after):
            continuation.finish(throwing: AwayErr(code: code, detail: detail, retryAfter: after))
        case .openSilent:
            lock.withLock { open[request.op] = continuation }
        case .open(let body):
            continuation.yield(.resp(try JSONSerialization.data(withJSONObject: body)))
            lock.withLock { open[request.op] = continuation }
        }
        return stream
    }

    /// The house's end of an open stream goes away (a dropped connection).
    func drop(_ op: String) {
        let c = lock.withLock { open[op] }
        lock.withLock { open[op] = nil }
        c?.finish(throwing: AwayClosed.lost)
    }

    func event(_ op: String, _ body: [String: Any]) {
        let c = lock.withLock { open[op] }
        c?.yield(.event(try! JSONSerialization.data(withJSONObject: body)))
        if body["type"] as? String == "ended" || body["type"] as? String == "listen_ended" { c?.finish() }
    }
}

/// The 20 ms clock, fired by hand.
final class ManualCallTicker: AwayCallTicker, @unchecked Sendable {
    private let lock = NSLock()
    private var body: (@Sendable () -> Void)?
    private(set) var stops = 0

    var running: Bool { lock.withLock { body != nil } }

    func start(everyMs: Int, _ body: @escaping @Sendable () -> Void) { lock.withLock { self.body = body } }
    func stop() { lock.withLock { body = nil; stops += 1 } }

    func fire(_ n: Int = 1) {
        for _ in 0..<n { lock.withLock { body }?() }
    }
}

@MainActor
final class RecordingAwayRinger: AwayCallsRinger {
    var rung: [CallsRing] = []
    var stopped: [CallsRingStop] = []
    var outgoing: [String] = []
    var connected = 0
    var ended = 0
    var missedCalls: [CallsRing] = []
    var takes = true

    func ring(_ ring: CallsRing, id: UUID) async -> Bool {
        rung.append(ring)
        return takes
    }
    func ringStopped(id: UUID, reason: CallsRingStop) { stopped.append(reason) }
    func outgoing(id: UUID, label: String) { outgoing.append(label) }
    func callConnected(id: UUID) { connected += 1 }
    func callEnded(id: UUID) { ended += 1 }
    func missed(_ ring: CallsRing) { missedCalls.append(ring) }
}

final class TestClock: @unchecked Sendable {
    private let lock = NSLock()
    private var t: Double = 1_000_000
    var ms: Double { lock.withLock { t } }
    func advance(_ d: Double) { lock.withLock { t += d } }
}

// MARK: - the audio session (call.js's rules)

final class AwayCallSessionTests: XCTestCase {

    private func frame(_ byte: UInt8) -> Data { Data(repeating: byte, count: AwayCallTiming.pcmBytes) }

    private func audio(_ seq: UInt32, frame: UInt32, _ byte: UInt8) -> Data {
        AwayCallPacket(kind: .audio, seq: seq, ts: frame * 320, body: Data([0xA0, byte])).encoded()!
    }

    private func make(_ clock: TestClock, codec: FakeCallCodec = FakeCallCodec(),
                      ended: @escaping @Sendable (String) -> Void = { _ in }) -> (AwayCallSession, FakeDirectCallMedia) {
        let link = FakeDirectCallMedia()
        let session = AwayCallSession(codec: codec, send: { link.send($0) }, now: { clock.ms }, onEnd: ended)
        return (session, link)
    }

    /// Each frame is one audio message with the next seq, DTX's 1-byte
    /// packets too (sent as they are, as call.js does); an encoder refusal
    /// sends nothing; the clock moves 320 samples a frame either way.
    func testFramesGoUpAsAudioPacketsAndTheClockMovesThroughARefusal() {
        let clock = TestClock()
        let codec = FakeCallCodec()
        let (session, link) = make(clock, codec: codec)
        XCTAssertTrue(session.pushPCM(frame(5)))
        XCTAssertTrue(session.pushPCM(frame(0)), "DTX's tiny packet goes")
        codec.refuses = true
        XCTAssertFalse(session.pushPCM(frame(6)), "an encoder refusal sends nothing")
        codec.refuses = false
        XCTAssertTrue(session.pushPCM(frame(7)))
        XCTAssertFalse(session.pushPCM(Data(count: 960)), "only 20 ms frames")
        let sent = link.sentPackets
        XCTAssertEqual(sent.map(\.kind), [.audio, .audio, .audio])
        XCTAssertEqual(sent.map(\.seq), [0, 1, 2])
        XCTAssertEqual(sent.map(\.ts), [0, 320, 960])
        XCTAssertEqual(sent.map(\.body), [Data([0xA0, 5]), Data([0xD7]), Data([0xA0, 7])])
    }

    /// Packets 20 ms apart, a tick after each, then the buffer drained: the
    /// bytes played.
    private func run(_ session: AwayCallSession, _ clock: TestClock, frames: [UInt32], byte: (UInt32) -> UInt8) -> [UInt8] {
        var out: [UInt8] = []
        for (seq, f) in frames.enumerated() {
            session.receive(audio(UInt32(seq), frame: f, byte(f)))
            clock.advance(20)
            if let pcm = session.tick() { out.append(pcm.first!) }
        }
        for _ in 0..<12 { if let pcm = session.tick() { out.append(pcm.first!) } }
        return out
    }

    /// The buffer fills before it plays (nothing on the first tick), then
    /// one frame a tick, in order, whatever order they came in; then it
    /// waits (DTX), never playing silence.
    func testTheJitterBufferFillsThenPlaysInOrder() {
        let clock = TestClock()
        let (session, _) = make(clock)
        session.receive(audio(0, frame: 0, 10))
        XCTAssertNil(session.tick(), "still filling")
        let (other, _) = make(clock)
        XCTAssertEqual(run(other, clock, frames: [0, 2, 1, 3, 4, 5], byte: { UInt8(10 + $0) }), [10, 11, 12, 13, 14, 15])
        XCTAssertEqual(other.jitterCounts.late, 0)
        XCTAssertNil(other.tick())
        XCTAssertEqual(other.counters.silent, 0)
    }

    /// A lost frame comes from the next packet's FEC when it has come, else
    /// from libopus's concealment; never silence while either works.
    func testALostFrameIsRecoveredByFECOrConcealed() {
        let clock = TestClock()
        let codec = FakeCallCodec()
        let (session, _) = make(clock, codec: codec)
        XCTAssertEqual(run(session, clock, frames: [0, 1, 3, 4, 5, 6], byte: { UInt8(20 + $0) }),
                       [20, 21, 0xFE, 23, 24, 25, 26])
        XCTAssertEqual(session.counters.fec, 1)

        let quiet = FakeCallCodec()
        quiet.fecWorks = false
        let (other, _) = make(clock, codec: quiet)
        XCTAssertEqual(run(other, clock, frames: [0, 1, 2, 5], byte: { _ in 1 }), [1, 1, 1, 0xCC, 0xCC, 1])
        XCTAssertEqual(other.counters.concealed, 2)
        XCTAssertEqual(other.counters.silent, 0)
    }

    /// A packet held far past the depth is dropped rather than letting the
    /// delay grow (call.js's slack rule).
    func testABurstPastTheDepthDropsTheOldest() {
        let clock = TestClock()
        let (session, _) = make(clock)
        for f in UInt32(0)..<10 { session.receive(audio(f, frame: f, 1)) }
        XCTAssertGreaterThan(session.jitterCounts.dropped, 0)
    }

    /// A repeat, and a seq 64 behind the newest, are dropped.
    func testRepeatsAndOldSeqsAreDropped() {
        let clock = TestClock()
        let (session, _) = make(clock)
        session.receive(audio(100, frame: 0, 1))
        session.receive(audio(100, frame: 1, 1))
        session.receive(audio(30, frame: 2, 1))
        XCTAssertEqual(session.counters.received, 1)
    }

    /// 50 bad messages end the call as `damaged`, with a bye; the far end's
    /// bye ends it as `ended` with none back.
    func testBadMessagesEndTheCallAndAByeEndsIt() {
        let clock = TestClock()
        let reasons = Reasons()
        let (session, link) = make(clock, ended: { reasons.add($0) })
        for _ in 0..<49 { session.receive(Data([9, 9, 9])) }
        XCTAssertNil(session.ended)
        session.receive(Data([1, 99, 0, 0, 0, 0, 0, 0, 0, 0]))
        XCTAssertEqual(session.ended, "damaged")
        XCTAssertEqual(link.sentPackets.last?.kind, .bye)
        XCTAssertEqual(reasons.all, ["damaged"])

        let (other, otherLink) = make(clock, ended: { reasons.add($0) })
        other.receive(AwayCallPacket(kind: .bye, seq: 0).encoded()!)
        XCTAssertEqual(other.ended, "ended")
        XCTAssertTrue(otherLink.sent.isEmpty, "no bye back to a bye")
        XCTAssertEqual(reasons.all, ["damaged", "ended"])
    }

    /// A keepalive after a second with nothing sent; ten seconds without a
    /// message is `link_lost`.
    func testKeepalivesAndTheTenSecondSilence() {
        let clock = TestClock()
        let reasons = Reasons()
        let (session, link) = make(clock, ended: { reasons.add($0) })
        clock.advance(1_000)
        session.housekeeping()
        XCTAssertEqual(link.sentPackets.map(\.kind), [.keepalive])
        clock.advance(500)
        session.housekeeping()
        XCTAssertEqual(link.sentPackets.count, 1, "not again within the second")
        clock.advance(8_500)
        session.housekeeping()
        XCTAssertEqual(session.ended, "link_lost")
        XCTAssertEqual(reasons.all, ["link_lost"])
    }

    /// A report says loss, late, jitter and buffer in call.js's six bytes.
    func testAReportCarriesTheStats() {
        let clock = TestClock()
        let (session, link) = make(clock)
        session.receive(audio(0, frame: 0, 1))
        session.receive(audio(1, frame: 2, 1))
        session.sendReport()
        let report = try? XCTUnwrap(link.sentPackets.last?.report)
        XCTAssertEqual(link.sentPackets.last?.kind, .report)
        XCTAssertEqual(report?.bufferMs, 60)
    }

    /// At most 120 messages a second are looked at.
    func testTheRateLimit() {
        let clock = TestClock()
        let (session, _) = make(clock)
        for i in 0..<130 { session.receive(AwayCallPacket(kind: .keepalive, seq: UInt32(i)).encoded()!) }
        XCTAssertEqual(session.counters.received, 120)
        XCTAssertEqual(session.counters.overRate, 10)
        clock.advance(1_000)
        session.receive(AwayCallPacket(kind: .keepalive, seq: 500).encoded()!)
        XCTAssertEqual(session.counters.received, 121)
    }

    /// Two sessions back to back: what one end's microphone says, the other
    /// plays.
    func testTwoEndsTalk() {
        let clock = TestClock()
        let box = SessionBox()
        let phone = AwayCallSession(codec: FakeCallCodec(), send: { box.house?.receive($0) }, now: { clock.ms }, onEnd: { _ in })
        let house = AwayCallSession(codec: FakeCallCodec(), send: { _ in }, now: { clock.ms }, onEnd: { _ in })
        box.house = house
        var heard: [UInt8] = []
        for b in UInt8(1)...UInt8(6) {
            phone.pushPCM(frame(b))
            clock.advance(20)
            if let pcm = house.tick() { heard.append(pcm.first!) }
        }
        for _ in 0..<10 { if let pcm = house.tick() { heard.append(pcm.first!) } }
        XCTAssertEqual(heard, [1, 2, 3, 4, 5, 6])
    }

    func testTheFrameCutterMakesTwentyMillisecondFrames() {
        var cutter = AwayCallFrameCutter()
        XCTAssertEqual(cutter.take(Data(count: 960)).count, 1)
        XCTAssertEqual(cutter.pending, 320)
        XCTAssertEqual(cutter.take(Data(count: 960)).count, 2)
        XCTAssertEqual(cutter.pending, 0)
    }
}

final class Reasons: @unchecked Sendable {
    private let lock = NSLock()
    private var list: [String] = []
    func add(_ r: String) { lock.withLock { list.append(r) } }
    var all: [String] { lock.withLock { list } }
}

final class SessionBox: @unchecked Sendable {
    var house: AwayCallSession?
}

// MARK: - the engine

/// A switch a Sendable closure can read.
final class RoomModeFlag: @unchecked Sendable {
    private let lock = NSLock()
    private var value = false
    var on: Bool { get { lock.withLock { value } } set { lock.withLock { value = newValue } } }
}

@MainActor
final class AwayCallsModelTests: XCTestCase {

    private let callID = CallsProofTests.callID
    private let server = "http://192.168.1.20:6369"
    private var memory = InMemoryAwayCallMemory()
    private var link = ScriptedCallSignalling()
    private var media = FakeDirectCallMedia()
    private var ticker = ManualCallTicker()
    private var audio = RecordingDropInAudio()
    private var session = RecordingPlayerAudioSession()
    private var ringer = RecordingAwayRinger()
    private var speaker: [Bool] = []
    private var elsewhere = false
    private var serverNow = "http://192.168.1.20:6369"
    /// Every model a test made, stopped at the end so no wait is left sleeping.
    private var made: [AwayCallsModel] = []
    private let roomModeFlag = RoomModeFlag()
    private var roomModeOn: Bool { get { roomModeFlag.on } set { roomModeFlag.on = newValue } }
    private let housePQ = Data(repeating: 4, count: 32)
    private let phonePQ = Data(repeating: 9, count: 32)
    private var mediaAnswer: [String: Any] {
        [
            "pub": AwayKeyCodec.base64url(Data(repeating: 3, count: 32)),
            "token_half": AwayKeyCodec.base64url(Data(repeating: 5, count: 32)),
            "pq_half": AwayKeyCodec.base64url(housePQ),
            "candidates": [["family": 4, "kind": "stun", "address": "8.8.4.4", "port": 5000],
                           ["family": 4, "kind": "lan", "address": "10.0.0.2", "port": 5000]],
            "stun": [["host": "stun.example.org", "port": 3478]],
            "outside_lookups": true, "go_delay_ms": 250, "step": "punch",
        ]
    }

    override func tearDown() async throws {
        for m in made { m.linkChanged(nil) }   // stops its listen and any wait
        made = []
    }

    override func setUp() async throws {
        memory = InMemoryAwayCallMemory()
        link = ScriptedCallSignalling()
        media = FakeDirectCallMedia()
        ticker = ManualCallTicker()
        audio = RecordingDropInAudio()
        session = RecordingPlayerAudioSession()
        ringer = RecordingAwayRinger()
        speaker = []
        elsewhere = false
        roomModeOn = false
        serverNow = server
        memory.setCalls(1, for: server)
        link.replies = [
            "call.listen": .open(["calls": 1, "audio": true, "ring_timeout_sec": 30]),
            "call.start": .resp(["call_id": callID, "state": "connecting"]),
            "call.media": .open(mediaAnswer),
        ]
    }

    /// A model whose result grace (the wait for the house's own `ended` after
    /// a failed link) is over at once, and whose deadlines never fire.
    private func modelWithoutGrace() -> AwayCallsModel {
        model(sleep: { ms in
            if ms == 5_000 { return }  // AwayCallsModel.resultGraceMs
            try await Task.sleep(for: .seconds(3600))
        })
    }

    private func model(carriesAudio: Bool = true, permission: Bool = true,
                       using other: (any AwayCallMemory)? = nil,
                       track: Bool = true,
                       sleep: @escaping @Sendable (Int64) async throws -> Void = { _ in try await Task.sleep(for: .seconds(3600)) }) -> AwayCallsModel {
        let media = self.media, ticker = self.ticker
        let m = AwayCallsModel(deps: AwayCallsDeps(
            carriesAudio: carriesAudio,
            makeMedia: { media },
            makeTicker: { ticker },
            memory: other ?? memory,
            server: { [weak self] in self?.serverNow ?? "" },
            roomMode: { [roomModeFlag] in roomModeFlag.on },
            audio: audio,
            session: session,
            permission: FixedMicPermission(permission),
            arbiter: PlayerMicOwnership(),
            speaker: { [weak self] in self?.speaker.append($0) },
            busyElsewhere: { [weak self] in self?.elsewhere ?? false },
            sleep: sleep,
            nowMs: { 0 },
            random: { [phonePQ] n in phonePQ.prefix(n) },
            clientID: { "00000000-0000-4000-8000-000000000000" }
        ), ringer: ringer)
        if track { made.append(m) }
        return m
    }

    private func waitFor(_ what: String = "", _ cond: () -> Bool) async {
        for _ in 0..<500 {
            if cond() { return }
            await Task.yield()
            try? await Task.sleep(for: .milliseconds(2))
        }
        XCTFail("never happened: \(what)")
    }

    /// Away, on screen, with the house's signed "calls": 1: the listen opens.
    private func listening(_ m: AwayCallsModel) async {
        m.update(away: true, active: true)
        m.linkChanged(link)
        await waitFor("listen answered") { m.listenAudio != nil }
    }

    private func live(_ m: AwayCallsModel, futureProof: Bool = true) async {
        await listening(m)
        await m.dial(AwayCallRoom(roomID: "kitchen", label: "Kitchen"))
        await waitFor("link open") { self.audio.open }
        await waitFor("result sent") { self.link.ops().contains("call.result") }
        link.event("call.media", ["type": "connected", "future_proof": futureProof])
        link.event("call.media", ["type": "open", "label": "Kitchen"])
        await waitFor("live") { m.call?.phase == .live }
    }

    // MARK: the gate

    /// Without the native library nothing listens and nothing is offered,
    /// whatever the house says.
    func testWithoutTheAudioNothingListensOrShows() async {
        let m = model(carriesAudio: false)
        m.update(away: true, active: true)
        m.linkChanged(link)
        for _ in 0..<20 { await Task.yield() }
        XCTAssertFalse(m.wantsLink)
        XCTAssertFalse(m.canCall)
        XCTAssertTrue(link.requests.isEmpty)
        XCTAssertEqual(AwayCallGate.phoneCarriesAudio, DirectCallNative.available,
                       "the gate is whether this build links the native library")
        XCTAssertEqual(DirectCallNative.make() != nil, DirectCallNative.available)
    }

    /// Shown only with "audio": true AND the signed "calls": 1, away and on
    /// screen.
    func testTheCallButtonShowsOnlyThroughTheGate() async {
        let m = model()
        XCTAssertFalse(m.wantsLink, "at home")
        await listening(m)
        XCTAssertEqual(link.ops(), ["call.listen"])
        XCTAssertTrue(m.canCall)
        m.update(away: true, active: false)
        XCTAssertFalse(m.canCall, "not in the background")

        link.replies["call.listen"] = .open(["calls": 1, "audio": false])
        let other = model()
        await listening(other)
        XCTAssertFalse(other.canCall, "the house's helper is down")

        memory.setCalls(0, for: server)
        let third = model()
        third.update(away: true, active: true)
        XCTAssertFalse(third.wantsLink, "the signed status didn't say calls")
    }

    // MARK: "Ring this phone when I'm away" (R8-IOS-CALLS-3)

    /// OFF by default: nothing holds the away link up to wait for a ring.
    /// On a link something else holds (the away chat), the phone still
    /// listens, so the Call buttons and a ring work there.
    func testRingWhenAwayIsOffByDefaultAndHoldsNoLink() async {
        let m = model()
        XCTAssertFalse(m.ringWhenAway)
        XCTAssertTrue(m.offersRingWhenAway)
        m.update(away: true, active: true)
        XCTAssertFalse(m.wantsLink, "off: the Tor link is not held up for ringing")
        await listening(m)
        XCTAssertEqual(link.ops(), ["call.listen"], "a link the chat holds is still listened on")
        XCTAssertTrue(m.canCall)
    }

    /// A phone updated from a build with no switch has no stored answer: the
    /// real (UserDefaults) memory reads that as OFF, and the link is not held.
    func testAnUpdateFromABuildWithNoSwitchIsOffOnTheRealMemory() async {
        let suite = "ringaway-\(UUID().uuidString)"
        let defaults = UserDefaults(suiteName: suite)!
        defer { defaults.removePersistentDomain(forName: suite) }
        // What an older build left: the status, the rooms, no "ringaway".
        let old = DefaultsAwayCallMemory(defaults: defaults)
        old.setCalls(1, for: server)
        XCTAssertNil(defaults.object(forKey: "awaycalls.ringaway.\(ServerCredentials.normalize(server))"))
        XCTAssertFalse(old.ringWhenAway(for: server))
        let fresh = DefaultsAwayCallMemory(defaults: UserDefaults(suiteName: suite)!)
        XCTAssertFalse(fresh.ringWhenAway(for: server))
        let m = model(using: old)
        m.update(away: true, active: true)
        XCTAssertFalse(m.ringWhenAway)
        XCTAssertFalse(m.wantsLink, "off after an update: nothing holds the away link for ringing")
    }

    func testTurningRingWhenAwayOnHoldsTheLinkAndOffLetsGo() async {
        let m = model()
        m.update(away: true, active: true)
        XCTAssertTrue(m.setRingWhenAway(true))
        XCTAssertTrue(m.ringWhenAway)
        XCTAssertTrue(m.wantsLink, "on: today's behaviour, the link is held")
        XCTAssertTrue(memory.ringWhenAway(for: server), "remembered per server")
        XCTAssertTrue(model().ringWhenAway, "and read back by the next launch")
        XCTAssertTrue(m.setRingWhenAway(false))
        XCTAssertFalse(m.wantsLink)
        XCTAssertFalse(memory.ringWhenAway(for: server))
    }

    /// Where away calling can't work (the signed status didn't say calls, or
    /// this build has no audio) the switch is neither offered nor turned on.
    func testRingWhenAwayIsRefusedWhereCallingCannotWork() {
        let noAudio = model(carriesAudio: false)
        XCTAssertFalse(noAudio.offersRingWhenAway)
        XCTAssertFalse(noAudio.setRingWhenAway(true))
        XCTAssertFalse(noAudio.ringWhenAway)
        memory.setCalls(0, for: server)
        let noCalls = model()
        XCTAssertFalse(noCalls.offersRingWhenAway)
        XCTAssertFalse(noCalls.setRingWhenAway(true))
        XCTAssertFalse(memory.ringWhenAway(for: server))
    }

    /// The signed status is remembered only from a document this phone
    /// verified as its own.
    func testOnlyAVerifiedStatusIsRemembered() {
        let m = model()
        memory.setCalls(0, for: server)
        m.noteStatus(AwayStatus(house: "on", enrolled: true, state: "ready", keys: .notChecked("sig"), calls: 1))
        XCTAssertEqual(memory.calls(for: server), 0)
        m.noteStatus(AwayStatus(house: "on", enrolled: true, state: "ready", keys: .ours, calls: 1))
        XCTAssertEqual(memory.calls(for: server), 1)
    }

    /// Rooms read at home are what the away screen offers to call.
    func testRoomsAreRememberedFromHome() {
        let m = model()
        m.noteRooms(HouseRoomsDoc(rooms: [HouseRoom(roomID: "kitchen", name: "Kitchen"),
                                          HouseRoom(roomID: "Bad Id", name: "x")]))
        XCTAssertEqual(m.rooms, [AwayCallRoom(roomID: "kitchen", label: "Kitchen")])
        XCTAssertEqual(model().rooms, m.rooms)
    }

    // MARK: calling a room

    /// The whole call: start, media (filtered candidates, the pq half), the
    /// link with the psk and attempt id, call.result, audio both ways, and
    /// a hang-up that tells the house and the link.
    func testCallingARoomFromAway() async throws {
        let m = model()
        await live(m)
        XCTAssertEqual(ringer.outgoing, ["Kitchen"])
        XCTAssertEqual(link.ops(), ["call.listen", "call.start", "call.media", "call.result"])
        guard case .callMedia(let offer) = link.requests[2] else { return XCTFail() }
        XCTAssertEqual(offer.callID, callID)
        XCTAssertEqual(offer.candidates.map(\.address), ["8.8.8.8"], "the LAN address never leaves")
        XCTAssertEqual(offer.pqHalf, AwayKeyCodec.base64url(phonePQ))
        XCTAssertEqual(offer.pub, AwayKeyCodec.base64url(Data(repeating: 1, count: 32)))

        let raw = try XCTUnwrap(AwayKeyCodec.unbase64url(callID, size: 32))
        let params = try XCTUnwrap(media.params)
        XCTAssertEqual(params.psk, AwayCallKeys.psk(callID: raw, phonePQHalf: phonePQ, housePQHalf: housePQ))
        XCTAssertEqual(params.attemptID, raw.prefix(16))
        XCTAssertEqual(params.housePub, Data(repeating: 3, count: 32))
        XCTAssertEqual(params.houseCandidates.map(\.address), ["8.8.4.4"])
        XCTAssertEqual(params.stun, ["stun.example.org:3478"])
        XCTAssertEqual(params.step, "punch")
        XCTAssertEqual(link.requests[3], .callResult(callID: callID, result: .connected(step: "punch")))

        XCTAssertEqual(m.call?.futureProofLabel, "Future-proof")
        XCTAssertEqual(ringer.connected, 1)
        XCTAssertEqual(session.active, .recording)

        // Up: the microphone's 30 ms frames go as 20 ms Opus packets.
        audio.feed(Data(repeating: 7, count: 960))
        audio.feed(Data(repeating: 7, count: 960))
        XCTAssertEqual(media.sentPackets.filter { $0.kind == .audio }.count, 3)
        // Down: the house's packets play, a frame a tick.
        for f in UInt32(0)..<5 {
            media.deliver(AwayCallPacket(kind: .audio, seq: f, ts: f * 320, body: Data([0xA0, 0x33])))
        }
        ticker.fire(5)
        XCTAssertFalse(audio.played.isEmpty)
        XCTAssertEqual(audio.played.first?.first, 0x33)

        m.hangUp()
        XCTAssertEqual(m.call?.phase, .ended(CallsStrings.ended))
        XCTAssertEqual(media.sentPackets.last?.kind, .bye)
        XCTAssertGreaterThan(media.closed, 0)
        XCTAssertFalse(audio.open)
        XCTAssertFalse(ticker.running)
        await waitFor("hang-up sent") { self.link.ops().contains("call.hangup") }
        XCTAssertEqual(ringer.ended, 1)
    }

    /// No "Future-proof" unless the house said so: no label at all.
    func testNoFutureProofLabelUnlessTheHouseSaysSo() async {
        let m = model()
        await live(m, futureProof: false)
        XCTAssertNil(m.call?.futureProofLabel)
    }

    /// ...nor unless the link itself mixed the psk in.
    func testNoFutureProofLabelUnlessTheLinkMixedThePSK() async {
        media.pq = false
        let m = model()
        await live(m, futureProof: true)
        XCTAssertTrue(m.call?.futureProof == true)
        XCTAssertNil(m.call?.futureProofLabel)
    }

    /// STUN only from an earlier answer of the same house that allowed
    /// outside lookups; none the first time, none after one that didn't.
    func testStunComesOnlyFromAnEarlierAnswerThatAllowedIt() async {
        let m = model()
        await live(m)
        XCTAssertEqual(media.knownStun, [], "nothing known the first time")
        XCTAssertEqual(memory.stun(for: server), ["stun.example.org:3478"])
        m.hangUp()
        m.dismiss()
        media = FakeDirectCallMedia()
        let second = model()
        await live(second)
        XCTAssertEqual(media.knownStun, ["stun.example.org:3478"])

        second.hangUp()
        var answer = mediaAnswer
        answer["outside_lookups"] = false
        link.replies["call.media"] = .open(answer)
        media = FakeDirectCallMedia()
        let third = model()
        await live(third)
        XCTAssertEqual(memory.stun(for: server), [], "a house that says no to outside lookups")
    }

    /// call.listen's answer carries the STUN list (1.6.0): the very first
    /// call's candidates ask it, before any call.media answer came.
    func testTheListensStunListIsUsedForTheFirstCall() async {
        link.replies["call.listen"] = .open(["calls": 1, "audio": true, "ring_timeout_sec": 30,
                                             "stun": [["host": "stun.listen.example.org", "port": 3478],
                                                      ["host": "stun2.listen.example.org", "port": 19302]],
                                             "outside_lookups": true])
        var answer = mediaAnswer
        answer["stun"] = [] as [Any]
        link.replies["call.media"] = .open(answer)
        let m = model()
        await listening(m)
        XCTAssertEqual(memory.stun(for: server), ["stun.listen.example.org:3478", "stun2.listen.example.org:19302"])
        await m.dial(AwayCallRoom(roomID: "kitchen", label: "Kitchen"))
        await waitFor("media sent") { self.link.ops().contains("call.media") }
        XCTAssertEqual(media.knownStun, ["stun.listen.example.org:3478", "stun2.listen.example.org:19302"],
                       "known before the call, not from call.media")
        guard case .callMedia(let offer) = link.requests[2] else { return XCTFail() }
        XCTAssertEqual(offer.candidates.filter { $0.kind == "stun" }.map(\.address), ["8.8.8.8"],
                       "the server-reflexive candidate goes with the call's own")
        m.hangUp()
    }

    /// The admin chose "Don't ask outside servers": the listen says so, and a
    /// list an earlier call.media answer left is not asked.
    func testAListenThatSaysNoForgetsAnEarlierList() async {
        memory.setStun(["stun.example.org:3478"], for: server)
        link.replies["call.listen"] = .open(["calls": 1, "audio": true, "ring_timeout_sec": 30,
                                             "stun": [] as [Any], "outside_lookups": false])
        var answer = mediaAnswer
        answer["outside_lookups"] = false
        answer["stun"] = [] as [Any]
        link.replies["call.media"] = .open(answer)
        let m = model()
        await listening(m)
        XCTAssertEqual(memory.stun(for: server), [])
        await m.dial(AwayCallRoom(roomID: "kitchen", label: "Kitchen"))
        await waitFor("media sent") { self.link.ops().contains("call.media") }
        XCTAssertEqual(media.knownStun, [])
        m.hangUp()
    }

    /// A house whose listen carries no list (from before 1.6.0's change),
    /// or an empty one: call.media's own list from an earlier call is still
    /// the one asked.
    func testCallMediasListIsTheFallback() async {
        for listen: [String: Any] in [
            ["calls": 1, "audio": true, "ring_timeout_sec": 30],
            ["calls": 1, "audio": true, "ring_timeout_sec": 30, "stun": [] as [Any], "outside_lookups": true],
        ] {
            memory.setStun(["stun.example.org:3478"], for: server)
            link = ScriptedCallSignalling()
            link.replies = [
                "call.listen": .open(listen),
                "call.start": .resp(["call_id": callID, "state": "connecting"]),
                "call.media": .open(mediaAnswer),
            ]
            media = FakeDirectCallMedia()
            let m = model()
            await listening(m)
            XCTAssertEqual(memory.stun(for: server), ["stun.example.org:3478"])
            await m.dial(AwayCallRoom(roomID: "kitchen", label: "Kitchen"))
            await waitFor("media sent") { self.link.ops().contains("call.media") }
            XCTAssertEqual(media.knownStun, ["stun.example.org:3478"])
            m.hangUp()
            m.dismiss()
        }
    }

    /// An ask-first room being asked, then the house's `ended` in words.
    func testAnAskFirstRoomAndTheHousesEnd() async {
        let m = model()
        await listening(m)
        await m.dial(AwayCallRoom(roomID: "kitchen", label: "Kitchen"))
        await waitFor { self.audio.open }
        link.event("call.media", ["type": "room_ringing", "label": "Kitchen"])
        await waitFor { m.call?.phase == .roomRinging }
        XCTAssertEqual(AwayCallStrings.phaseLine(m.call!), "Asking Kitchen…")
        link.event("call.media", ["type": "ended", "reason": "declined"])
        await waitFor { m.call?.isOver == true }
        XCTAssertEqual(m.call?.phase, .ended("The room said no."))
        XCTAssertFalse(audio.open)
    }

    /// Every ERR's detail is shown exactly as the house wrote it.
    func testAnErrorsDetailIsShownAsWritten() async {
        link.replies["call.start"] = .err("room_busy", "Kitchen is already on a call with Dad.")
        let m = model()
        await listening(m)
        await m.dial(AwayCallRoom(roomID: "kitchen", label: "Kitchen"))
        XCTAssertEqual(m.call?.phase, .ended("Kitchen is already on a call with Dad."))
        XCTAssertFalse(link.ops().contains("call.media"))

        link.replies["call.start"] = .resp(["call_id": callID, "state": "connecting"])
        link.replies["call.media"] = .err("no_direct_path", "This network doesn't give the phone an address the house can reach.")
        m.dismiss()
        await m.dial(AwayCallRoom(roomID: "kitchen", label: "Kitchen"))
        await waitFor { m.call?.isOver == true }
        XCTAssertEqual(m.call?.phase, .ended("This network doesn't give the phone an address the house can reach."))
    }

    /// `call.start` refused for a muted room (`target_muted`): the house's
    /// words as written, else "That room's microphone is muted.".
    func testAMutedRoomRefusalShowsItsDetailElseTheFallback() async {
        link.replies["call.start"] = .err("target_muted", "The microphones in that room are muted.")
        let m = model()
        await listening(m)
        await m.dial(AwayCallRoom(roomID: "kitchen", label: "Kitchen"))
        XCTAssertEqual(m.call?.phase, .ended("The microphones in that room are muted."))
        XCTAssertFalse(link.ops().contains("call.media"))

        link.replies["call.start"] = .err("target_muted", "")
        m.dismiss()
        await m.dial(AwayCallRoom(roomID: "kitchen", label: "Kitchen"))
        XCTAssertEqual(m.call?.phase, .ended("That room's microphone is muted."))
    }

    /// A mute that ends a call from away.
    func testAMuteEndingACallFromAwaySaysSo() async {
        let m = model()
        await listening(m)
        await m.dial(AwayCallRoom(roomID: "kitchen", label: "Kitchen"))
        await waitFor { link.ops().contains("call.media") }
        link.event("call.media", ["type": "ended", "reason": "target_muted"])
        await waitFor { m.call?.isOver == true }
        XCTAssertEqual(m.call?.phase, .ended("That room's microphone was muted, so the call ended."))
    }

    /// The link not opening is told to the house as `call.result`, and the
    /// house's `ended` says why.
    func testAFailedLinkIsReported() async {
        media.opens = .failure(DirectCallLinkFailed(reason: "udp_blocked"))
        let m = model()
        await listening(m)
        await m.dial(AwayCallRoom(roomID: "kitchen", label: "Kitchen"))
        await waitFor("result sent") { self.link.ops().contains("call.result") }
        XCTAssertEqual(link.requests.last, .callResult(callID: callID, result: .failed(reason: "udp_blocked")))
        XCTAssertFalse(audio.open, "nothing goes up without a link")
        link.event("call.media", ["type": "ended", "reason": "no_direct_path"])
        await waitFor { m.call?.isOver == true }
        XCTAssertEqual(m.call?.phase, .ended("Couldn't reach home from this network."))
    }

    // MARK: honest failures (a failed link says what happened)

    /// Dials a kitchen call whose link fails with `reason`, with no word from
    /// the house, and waits for the call to end.
    private func failedLink(_ reason: String) async -> AwayCallsModel {
        media.opens = .failure(DirectCallLinkFailed(reason: reason))
        let m = modelWithoutGrace()
        await listening(m)
        await m.dial(AwayCallRoom(roomID: "kitchen", label: "Kitchen"))
        await waitFor("the call ended after \(reason)") { m.call?.isOver == true }
        return m
    }

    func testALinkThatTimedOutSaysItTimedOut() async {
        let m = await failedLink("timeout")
        XCTAssertEqual(m.call?.phase, .ended("The call couldn't connect in time."))
    }

    func testABlockedNetworkSaysSo() async {
        let m = await failedLink("udp_blocked")
        XCTAssertEqual(m.call?.phase, .ended("This network blocks the call's direct connection."))
    }

    /// The phone's own link finding no way through is not "no address": the
    /// address was offered. Only the house's own refusal says that.
    func testALinkWithNoWayThroughNeverBlamesTheAddress() async {
        let m = await failedLink("no_direct_path")
        XCTAssertEqual(m.call?.phase, .ended("Couldn't reach home from this network."))
        if case .ended(let words)? = m.call?.phase { XCTAssertFalse(words.contains("address"), words) }
    }

    func testALinkThatFailedForNoNamedReasonSaysItCouldntConnect() async {
        let m = await failedLink("failed")
        XCTAssertEqual(m.call?.phase, .ended("The call couldn't connect."))
    }

    /// No socket, or no STUN answer, before anything is offered.
    func testANetworkThatCannotOpenALinkSaysItCouldntConnect() async {
        media.prepareFails = DirectCallLinkFailed(reason: "udp_blocked")
        let m = model()
        await listening(m)
        await m.dial(AwayCallRoom(roomID: "kitchen", label: "Kitchen"))
        await waitFor { m.call?.isOver == true }
        XCTAssertEqual(m.call?.phase, .ended("This network blocks the call's direct connection."))
        XCTAssertFalse(link.ops().contains("call.media"), "nothing is offered without a link")
    }

    /// The house's own `ended`: a timeout is a timeout, and "Call ended."
    /// stays for the far end hanging up.
    func testTheHousesEndedSaysTimedOutOrEndedHonestly() async {
        let m = model()
        await listening(m)
        await m.dial(AwayCallRoom(roomID: "kitchen", label: "Kitchen"))
        await waitFor { self.audio.open }
        link.event("call.media", ["type": "ended", "reason": "timeout"])
        await waitFor { m.call?.isOver == true }
        XCTAssertEqual(m.call?.phase, .ended("The call couldn't connect in time."))

        m.dismiss()
        await m.dial(AwayCallRoom(roomID: "kitchen", label: "Kitchen"))
        await waitFor { self.audio.open }
        // Ended with no reason before the room was in the call: it never
        // connected (1.6.2, Android #334).
        link.event("call.media", ["type": "ended", "reason": "ended"])
        await waitFor { m.call?.isOver == true }
        XCTAssertEqual(m.call?.phase, .ended(CallNotices.houseEndedBeforeLive().words))

        m.dismiss()
        await m.dial(AwayCallRoom(roomID: "kitchen", label: "Kitchen"))
        await waitFor { self.audio.open }
        link.event("call.media", ["type": "open", "label": "Kitchen"])
        await waitFor { if case .live = m.call?.phase { return true } else { return false } }
        link.event("call.media", ["type": "ended", "reason": "ended"])
        await waitFor { m.call?.isOver == true }
        XCTAssertEqual(m.call?.phase, .ended("Call ended."))
    }

    /// A ring that ran out unanswered is a missed call, not a hang-up.
    func testARingThatRanOutIsNotACallEnded() async {
        let m = model()
        await listening(m)
        link.event("call.listen", ["type": "ring", "call_id": callID,
                                   "from": ["kind": "room", "room_id": "kitchen", "label": "Kitchen"]])
        await waitFor { m.call?.phase == .ringing }
        link.event("call.listen", ["type": "ring_cancel", "call_id": callID, "reason": "timeout"])
        await waitFor { m.call?.isOver == true }
        XCTAssertEqual(m.call?.phase, .ended("It stopped ringing before it was answered."))
    }

    /// PINNED, not endorsed: standing down while a room is ringing (the app
    /// goes home, or off the screen) ends the ring as `failed`, which the
    /// system's call screen shows as a failed call, and says nothing missed:
    /// no notification. Whether a ring the phone stood down on should be
    /// "missed" is a product question (asked of Core); this test is the
    /// current answer, so a change to it is a decision rather than a drift.
    private func ringingRoom(_ m: AwayCallsModel) async {
        await listening(m)
        link.event("call.listen", ["type": "ring", "call_id": callID,
                                   "from": ["kind": "room", "room_id": "kitchen", "label": "Kitchen"]])
        await waitFor("it rang") { m.call?.phase == .ringing && self.ringer.rung.count == 1 }
    }

    private func standDown(away: Bool, active: Bool) async {
        let m = model()
        await ringingRoom(m)
        m.update(away: away, active: active)
        XCTAssertEqual(m.call?.phase, .ended(CallsStrings.connectionLost))
        XCTAssertEqual(ringer.stopped, [.failed])
        XCTAssertTrue(ringer.missedCalls.isEmpty, "stood down: not a missed call")
    }

    func testGoingHomeWhileRingingEndsTheRingWithoutAMissedCall() async {
        await standDown(away: false, active: true)
    }

    func testLeavingTheScreenWhileRingingEndsTheRingWithoutAMissedCall() async {
        await standDown(away: true, active: false)
    }

    func testGoingHomeAndOffScreenWhileRingingEndsTheRingWithoutAMissedCall() async {
        await standDown(away: false, active: false)
    }

    /// And the house's later word on that ring, a timeout, changes nothing:
    /// the call is already over, so no "missed" comes afterwards either.
    func testATimeoutAfterStandingDownSaysNothing() async {
        let m = model()
        await ringingRoom(m)
        m.update(away: false, active: true)
        XCTAssertEqual(ringer.stopped, [.failed])
        let phase = m.call?.phase
        // The ring_cancel as the house would send it, on a link that is
        // still open (the stand-down stops the listen, so nothing reads it;
        // if that ever changes, the call's state guard must still hold).
        link.event("call.listen", ["type": "ring_cancel", "call_id": callID, "reason": "timeout"])
        // Listening again would read it; the guard is what must hold then.
        m.update(away: true, active: true)
        XCTAssertEqual(m.call?.phase, phase)
        XCTAssertEqual(ringer.stopped, [.failed], "no second stop")
        XCTAssertTrue(ringer.missedCalls.isEmpty)
    }

    /// Each failure carries the action it offers: a message, where the room
    /// couldn't be reached. A real hang-up offers none.
    func testAFailedCallOffersAMessageAndAHangUpOffersNothing() async {
        let m = await failedLink("timeout")
        XCTAssertEqual(m.call?.endNotice?.action, .sendMessage)
        XCTAssertEqual(m.call?.endNotice?.tryLine, "Try again, or try from another network.")
        m.requestMessage()
        XCTAssertNil(m.call)
        XCTAssertTrue(m.messageRequested)
        m.messageOpened()
        XCTAssertFalse(m.messageRequested)
    }

    func testAHangUpOffersNoAction() async {
        let m = model()
        await live(m)
        m.hangUp()
        XCTAssertEqual(m.call?.phase, .ended("Call ended."))
        XCTAssertNil(m.call?.endNotice?.action)
        XCTAssertNil(m.call?.endNotice?.tryLine)
    }

    // MARK: no hidden Call button

    func testEveryStateThatHidesTheCallButtonSaysWhy() async {
        // Away, on screen, the house takes calls, the link up and listening: on offer.
        let m = model()
        XCTAssertEqual(m.unavailable, .notSetUp, "before the app says it is away")
        m.update(away: true, active: true)
        XCTAssertEqual(m.unavailable, .linkOff, "no link, and nothing holds one up")
        m.linkChanged(link)
        await waitFor("listen answered") { m.listenAudio != nil }
        XCTAssertNil(m.unavailable)
        XCTAssertTrue(m.canCall)

        let silent = model(carriesAudio: false)
        silent.update(away: true, active: true)
        XCTAssertEqual(silent.unavailable, .notInThisBuild)

        let unknown = InMemoryAwayCallMemory()
        let none = model(using: unknown)
        none.update(away: true, active: true)
        XCTAssertEqual(none.unavailable, .houseDoesntTakeCalls)

        link.replies["call.listen"] = .err("bad_request", "")
        let old = model()
        old.update(away: true, active: true)
        old.linkChanged(link)
        await waitFor("an older house refused the listen") { old.listenAudio == false }
        XCTAssertEqual(old.unavailable, .houseCantCarry)
    }

    /// The microphone refused: nothing is started at the house.
    func testAMicrophoneRefusalStartsNothing() async {
        let m = model(permission: false)
        await listening(m)
        await m.dial(AwayCallRoom(roomID: "kitchen", label: "Kitchen"))
        XCTAssertEqual(m.call?.phase, .ended(CallsStrings.micRefused))
        XCTAssertEqual(link.ops(), ["call.listen"])
    }

    /// The link going silent ends the call (`link_lost`) and tells the house.
    func testTheLinkGoingSilentEndsTheCall() async {
        let m = model()
        await live(m)
        // The session's own end, as its housekeeping would decide it.
        media.deliver(AwayCallPacket(kind: .bye, seq: 99))
        await waitFor { m.call?.isOver == true }
        XCTAssertEqual(m.call?.phase, .ended(CallsStrings.ended))
        await waitFor { self.link.ops().contains("call.hangup") }
    }

    /// Mute and speaker reach the audio while the call runs.
    func testMuteAndSpeaker() async {
        let m = model()
        await live(m)
        m.setMuted(true)
        XCTAssertEqual(audio.muteCalls.last, true)
        m.setSpeaker(false)
        XCTAssertEqual(speaker.last, false)
        XCTAssertFalse(m.speakerOn)
        m.hangUp()
        XCTAssertFalse(m.muted)
        XCTAssertTrue(m.speakerOn)
    }

    /// A call runs on even when the app leaves the screen, and holds the link.
    func testALiveCallKeepsTheLinkInTheBackground() async {
        let m = model()
        await live(m)
        XCTAssertTrue(m.holdsLink)
        m.update(away: true, active: false)
        XCTAssertEqual(m.call?.phase, .live)
    }

    // MARK: a room's ring

    /// A ring shows; nothing answers it but a person; Answer sends
    /// call.answer and the media follows.
    func testARoomsRingIsAnsweredOnlyByAPerson() async {
        let m = model()
        await listening(m)
        link.event("call.listen", ["type": "ring", "call_id": callID,
                                   "from": ["kind": "room", "room_id": "kitchen", "label": "Kitchen"]])
        await waitFor { self.ringer.rung.count == 1 }
        XCTAssertEqual(m.call?.phase, .ringing)
        for _ in 0..<20 { await Task.yield() }
        XCTAssertFalse(link.ops().contains("call.answer"), "never answers by itself")
        await m.answer()
        await waitFor { self.audio.open }
        XCTAssertEqual(Array(link.ops().prefix(3)), ["call.listen", "call.answer", "call.media"])
        link.event("call.media", ["type": "connected", "future_proof": false])
        link.event("call.media", ["type": "open", "label": "Kitchen"])
        await waitFor { m.call?.phase == .live }
    }

    func testDeclineTellsTheHouse() async {
        let m = model()
        await listening(m)
        link.event("call.listen", ["type": "ring", "call_id": callID,
                                   "from": ["kind": "room", "room_id": "kitchen", "label": "Kitchen"]])
        await waitFor { m.call?.phase == .ringing }
        m.decline()
        XCTAssertEqual(ringer.stopped, [.declinedHere])
        await waitFor { self.link.ops().contains("call.decline") }
        XCTAssertEqual(link.requests.last, .callDecline(callID: callID, busy: false))
    }

    /// Answered on another phone: the ring ends here.
    func testRingCancelledElsewhere() async {
        let m = model()
        await listening(m)
        link.event("call.listen", ["type": "ring", "call_id": callID,
                                   "from": ["kind": "room", "room_id": "kitchen", "label": "Kitchen"]])
        await waitFor { m.call?.phase == .ringing }
        link.event("call.listen", ["type": "ring_cancel", "call_id": callID, "reason": "answered_elsewhere"])
        await waitFor { m.call?.isOver == true }
        XCTAssertEqual(m.call?.phase, .ended(CallsStrings.answeredElsewhere))
        XCTAssertEqual(ringer.stopped, [.answeredElsewhere])
    }

    /// One call at a time: a second ring is declined busy.
    func testASecondRingIsDeclinedBusy() async {
        let m = model()
        await live(m)
        let other = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8"
        link.event("call.listen", ["type": "ring", "call_id": other,
                                   "from": ["kind": "room", "room_id": "den", "label": "Den"]])
        await waitFor { self.link.ops().contains("call.decline") }
        XCTAssertEqual(link.requests.last, .callDecline(callID: other, busy: true))
        XCTAssertEqual(m.call?.phase, .live)
    }

    // MARK: the Call button always dials or says why (1.6.2)

    private let kitchen = AwayCallRoom(roomID: "kitchen", label: "Kitchen")

    /// What the Call button says for one situation, and whether a tap on a
    /// room then really started a call.
    private func tap(carries: Bool = true, calls: Int = 1, rooms: [AwayCallRoom]? = nil,
                     reach: AwayReach = .reachable, active: Bool = true, away: Bool = true,
                     listen: Bool = true) async -> (why: String?, dialed: Bool) {
        memory.setCalls(calls, for: server)
        if let rooms { memory.setRooms(rooms, for: server) }
        let m = model(carriesAudio: carries)
        m.update(away: away, active: active)
        if listen {
            m.linkChanged(link)
            for _ in 0..<200 where m.listenAudio == nil {
                await Task.yield()
                try? await Task.sleep(for: .milliseconds(2))
            }
        }
        m.noteReach(reach)
        let why = m.whyNotCall
        await m.dial(kitchen)
        return (why, m.call != nil)
    }

    func testATapOnCallEitherDialsOrSaysWhyForEveryGuard() async {
        let ready = [kitchen]
        // Nothing in the way: no reason, and the tap dials.
        var r = await tap(rooms: ready)
        XCTAssertNil(r.why)
        XCTAssertTrue(r.dialed)

        // Each guard: a reason, and the tap dials nothing.
        let cases: [(String, String, () async -> (why: String?, dialed: Bool))] = [
            ("build without audio", CallWhy.phoneCant, { await self.tap(carries: false, rooms: ready) }),
            ("not away", CallWhy.setUpAtHome, { await self.tap(rooms: ready, away: false, listen: false) }),
            ("house takes no calls", CallWhy.offAtHome, { await self.tap(calls: 0, rooms: ready, listen: false) }),
            ("link off", CallWhy.linkOff, { await self.tap(rooms: ready, listen: false) }),
            ("unreachable", CallWhy.unreachable, { await self.tap(rooms: ready, reach: .unreachable) }),
            ("app not active", CallWhy.checking, { await self.tap(rooms: ready, active: false) }),
            ("rooms never learned", CallWhy.learnRooms, { await self.tap() }),
            ("no room can take a call", CallWhy.noRooms, { await self.tap(rooms: []) }),
        ]
        for (name, words, run) in cases {
            setUpFresh()
            r = await run()
            XCTAssertEqual(r.why, words, name)
            // What the model's own dial() refuses must not dial. Reach and the
            // room list are the Call button's gate (its tap says why instead
            // of calling dial), not dial's.
            let buttonOnly: Set<String> = ["unreachable", "rooms never learned", "no room can take a call"]
            if !buttonOnly.contains(name) { XCTAssertFalse(r.dialed, "\(name): the tap must not dial") }
        }
    }

    /// The room card on the shell screen never goes through away chat's
    /// screen, so reach was never noted for it: its tap must still dial.
    func testTheRoomCardDialsWithoutAnyScreenHavingNotedReach() async {
        memory.setRooms([kitchen], for: server)
        let m = model()
        await listening(m)           // the link is up, the listen answered
        XCTAssertEqual(m.reach, .unknown, "no view has said anything")
        XCTAssertNil(m.whyNotCall)
        // Away chat's screen came and went: reachable, then reset on leaving.
        m.noteReach(.reachable)
        m.noteReach(.unknown)
        XCTAssertNil(m.whyNotCall, "leaving the chat screen doesn't make a reachable house unreachable")
        await m.dial(kitchen)
        XCTAssertNotNil(m.call)
    }

    func testOnlyAwayChatCanSayTheHouseCantBeReached() async {
        memory.setRooms([kitchen], for: server)
        let m = model()
        await listening(m)
        m.noteReach(.unreachable)
        XCTAssertEqual(m.whyNotCall, CallWhy.unreachable)
        m.noteReach(.unknown)        // that screen went away
        XCTAssertNil(m.whyNotCall)
        // Nothing answered yet: still reaching, from the model's own facts.
        let waiting = model()
        waiting.update(away: true, active: true)
        XCTAssertEqual(waiting.whyNotCall, CallWhy.linkOff)
    }

    func testSwitchingHousesForgetsWhatAwayChatSaidAboutTheOldOne() async {
        for noted in [AwayReach.unreachable, .checking] {
            setUpFresh()
            memory.setRooms([kitchen], for: server)
            let m = model()
            await listening(m)
            m.noteReach(noted)
            XCTAssertNotNil(m.whyNotCall, "\(noted)")
            m.serverChanged()
            XCTAssertEqual(m.reach, .unknown)
            XCTAssertNotEqual(m.effectiveReach, .unreachable)
            XCTAssertNotEqual(m.whyNotCall, CallWhy.unreachable)
            // The new house's own listen is asked for; once it answers, the
            // old verdict leaves nothing behind.
            await waitFor("the new house's listen answered") { m.listenAudio != nil }
            XCTAssertNil(m.whyNotCall, "\(noted): the old verdict is gone")
        }
    }

    func testTheLivePhaseIsSaidAgainAfterAResetWhicheverCameFirst() async {
        memory.setRooms([kitchen], for: server)
        let m = model()
        await listening(m)
        let before = m.reachResets
        // The phase was noted, then the model's reset came.
        m.noteReach(.unreachable)
        m.serverChanged()
        XCTAssertEqual(m.reach, .unknown)
        XCTAssertEqual(m.reachResets, before + 1, "away chat watches this and says the phase again")
        m.noteReach(.unreachable)    // what away chat then does
        XCTAssertEqual(m.effectiveReach, .unreachable)
        XCTAssertEqual(m.whyNotCall, CallWhy.unreachable)
    }

    func testLinkChangedGuards() async {
        memory.setRooms([kitchen], for: server)
        let m = model()
        await listening(m)
        m.noteReach(.unreachable)
        m.linkChanged(link)      // the same link object: nothing changed
        XCTAssertEqual(m.reach, .unreachable)
        m.linkChanged(nil)
        XCTAssertEqual(m.reach, .unknown, "no link, no verdict")
    }

    func testASwitchToAnotherHouseShowsItsFactsAndNoneOfTheOldOnes() async {
        let houseB = "http://192.168.1.21:6369"
        memory.setRooms([kitchen], for: server)
        link.replies["call.listen"] = .open(["calls": 1, "audio": true, "ring_timeout_sec": 45])
        let m = model()
        await listening(m)
        XCTAssertEqual(m.ringTimeoutSec, 45)
        m.noteReach(.unreachable)
        XCTAssertEqual(m.rooms, [kitchen])
        // House B: its own rooms, ring flag and calls; house A's refusal and
        // listen answer must be gone, and nothing is asked until it answers.
        let attic = AwayCallRoom(roomID: "attic", label: "Attic")
        memory.setRooms([attic], for: houseB)
        memory.setCalls(1, for: houseB)
        memory.setRingWhenAway(true, for: houseB)
        link.replies["call.listen"] = .err("rate", "")
        serverNow = houseB
        m.serverChanged()
        XCTAssertEqual(m.rooms, [attic])
        XCTAssertTrue(m.ringWhenAway)
        XCTAssertEqual(m.statusCalls, 1)
        XCTAssertEqual(m.reach, .unknown)
        XCTAssertEqual(m.ringTimeoutSec, 30, "house A's ring time is gone")
        await waitFor("house B's own answer") { m.listenAudio == false }
        XCTAssertEqual(m.whyNotCall, "That's a lot of calls. Try again in a few minutes.", "B's word, not A's")
        XCTAssertNotEqual(m.whyNotCall, CallWhy.unreachable)
    }

    func testANewLinkForgetsTheOldPhasesVerdict() async {
        memory.setRooms([kitchen], for: server)
        let m = model()
        await listening(m)
        m.noteReach(.unreachable)
        m.linkChanged(ScriptedCallSignalling())
        XCTAssertEqual(m.reach, .unknown)
        XCTAssertNotEqual(m.whyNotCall, CallWhy.unreachable)
    }

    func testADroppedListenSaysCantReachBeforeAnyDial() async {
        memory.setRooms([kitchen], for: server)
        let m = model()
        await listening(m)
        XCTAssertNil(m.whyNotCall)
        link.drop("call.listen")
        await waitFor("listen dropped") { m.listenAudio == nil }
        XCTAssertEqual(m.whyNotCall, CallWhy.unreachable)
        await m.dial(kitchen)
        XCTAssertNil(m.call, "the card doesn't dial into a dead link")
    }

    /// An ERR is the house ANSWERING (Android's StreamEnd.Refused): it is
    /// reachable, and the button says the house's own sentence.
    func testAnErrorAnswerToTheListenIsTheHousesOwnSentence() async {
        let cases: [(code: String, detail: String, words: String)] = [
            ("unavailable", "", "Your house is busy. Try again shortly."),
            ("rate", "", "That's a lot of calls. Try again in a few minutes."),
            ("rate", "Too many calls today.", "Too many calls today."),
            ("unavailable", "The call helper is restarting.", "The call helper is restarting."),
            ("bad_request", "", CallWhy.noAudio),
        ]
        for c in cases {
            setUpFresh()
            link.replies["call.listen"] = .err(c.code, c.detail)
            memory.setRooms([kitchen], for: server)
            let m = model()
            m.update(away: true, active: true)
            m.linkChanged(link)
            await waitFor("answered with \(c.code)") { m.listenAudio == false }
            XCTAssertEqual(m.whyNotCall, c.words, "\(c.code) \(c.detail)")
            XCTAssertNotEqual(m.whyNotCall, CallWhy.unreachable, c.code)
            await m.dial(kitchen)
            XCTAssertNil(m.call, "\(c.code): no dial")
        }
    }

    func testAListenRetryHonoursTheHousesRetryAfterWithinFiveSecondsAndAnHour() {
        func wait(_ code: String, _ after: Int?) -> Int64 {
            AwayCallsModel.relistenWait(for: AwayErr(code: code, detail: "", retryAfter: after))
        }
        XCTAssertEqual(wait("rate", 1), 5_000, "never faster than 5 s")
        XCTAssertEqual(wait("rate", 90), 90_000)
        XCTAssertEqual(wait("unavailable", 100_000), 3_600_000, "never longer than an hour")
        XCTAssertEqual(wait("rate", nil), 30_000, "no retry_after: not every 5 s")
        XCTAssertEqual(wait("unavailable", nil), 30_000)
        XCTAssertEqual(wait("not_allowed", nil), 600_000, "any other refusal: ten minutes, as Android")
    }

    /// What the injected sleep was asked for.
    private final class Slept: @unchecked Sendable {
        private let lock = NSLock()
        private var list: [Int64] = []
        private var gated = false
        private var wasCancelled = false
        var cancelled: Bool { get { lock.withLock { wasCancelled } } set { lock.withLock { wasCancelled = newValue } } }
        var asked: [Int64] { lock.withLock { list } }
        func note(_ ms: Int64) { lock.withLock { list.append(ms) } }
        var open: Bool { get { lock.withLock { gated } } set { lock.withLock { gated = newValue } } }
    }

    func testTheRunningListenSleepsForTheHousesRetryAfterOrTenMinutes() async {
        for (reply, expect) in [(ScriptedCallSignalling.Reply.errAfter("rate", "", 60), Int64(60_000)),
                                (.err("rate", ""), 30_000),
                                (.errAfter("unavailable", "", 1), 5_000),
                                (.err("not_allowed", "No."), 600_000),
                                (.err("bad_request", ""), 600_000)] {
            setUpFresh()
            link.replies["call.listen"] = reply
            let slept = Slept()
            let m = model(sleep: { ms in
                slept.note(ms)
                try await Task.sleep(for: .seconds(3600))
            })
            m.update(away: true, active: true)
            m.linkChanged(link)
            await waitFor("slept \(expect)") { slept.asked.contains(expect) }
            XCTAssertEqual(slept.asked.first, expect, "\(reply): never the flat 5 s")
        }
    }

    func testAStopDuringTheWaitCancelsItAndNoListenFollows() async {
        link.replies["call.listen"] = .err("rate", "")
        let slept = Slept()
        let m = model(sleep: { ms in
            slept.note(ms)
            do { try await Task.sleep(for: .seconds(3600)) } catch { slept.cancelled = true; throw error }
        })
        m.update(away: true, active: true)
        m.linkChanged(link)
        await waitFor("waiting to listen again") { slept.asked.contains(30_000) }
        XCTAssertFalse(slept.cancelled)
        m.linkChanged(nil)
        await waitFor("the wait was cancelled") { slept.cancelled }
        try? await Task.sleep(for: .milliseconds(50))
        XCTAssertEqual(link.ops().filter { $0 == "call.listen" }.count, 1, "no listen followed")
    }

    private func listens(_ n: Int) -> Bool { link.ops().filter { $0 == "call.listen" }.count == n }

    func testAReplacedListenListensAgainWhenThePhoneMovesHomeAndBackAway() async {
        let slept = Slept()
        let m = model(sleep: { ms in
            slept.note(ms)
            try await Task.sleep(for: .seconds(3600))
        })
        await listening(m)
        let whyBefore = m.whyNotCall
        link.event("call.listen", ["type": "listen_ended", "reason": "replaced"])
        await waitFor("replaced, waiting five minutes") { slept.asked.contains(AwayCallsModel.replacedRelistenMs) }
        XCTAssertNotNil(m.listenAudio, "what the house last said stays, as on Android")
        XCTAssertNotEqual(m.effectiveReach, .unreachable, "replaced is not a dropped link")
        XCTAssertEqual(m.whyNotCall, whyBefore, "no new words while replaced: the Call button stays as it was")
        // Nothing changed: no new listen (no fight with the home line).
        m.update(away: true, active: true)
        try? await Task.sleep(for: .milliseconds(50))
        XCTAssertTrue(listens(1), "still replaced and nothing changed: no new listen")
        // Home, then away again: a fresh start.
        m.update(away: false, active: true)
        m.update(away: true, active: true)
        await waitFor("a new listen") { self.listens(2) }
        await waitFor("answered") { m.listenAudio != nil }
    }

    func testAListenEndedForAnyOtherReasonBacksOffNormally() async {
        for reason in ["something_else", nil] as [String?] {
            setUpFresh()
            let slept = Slept()
            let m = model(sleep: { ms in
                slept.note(ms)
                try await Task.sleep(for: .seconds(3600))
            })
            await listening(m)
            link.event("call.listen", reason.map { ["type": "listen_ended", "reason": $0] } ?? ["type": "listen_ended"])
            await waitFor("waited") { !slept.asked.isEmpty }
            XCTAssertEqual(slept.asked.first, AwayCallsModel.relistenMs, "\(reason ?? "no reason"): the normal wait, not 300 s")
        }
    }

    func testAnEarlierDropIsntShownAsCantReachOnceTheHouseSaysReplaced() async {
        let gate = Slept()
        let m = model(sleep: { ms in
            gate.note(ms)
            while !gate.open { try await Task.sleep(for: .milliseconds(2)) }
        })
        link.replies["call.listen"] = .open(["calls": true, "audio": true])
        await listening(m)
        link.drop("call.listen")
        await waitFor("dropped") { m.effectiveReach == .unreachable }
        // The next listen is open but unanswered, then replaced.
        link.replies["call.listen"] = .openSilent
        gate.open = true
        await waitFor("listening again") { self.listens(2) }
        link.event("call.listen", ["type": "listen_ended", "reason": "replaced"])
        await waitFor("no longer can't-reach") { m.effectiveReach != .unreachable }
        XCTAssertNotEqual(m.whyNotCall, CallWhy.unreachable)
    }

    func testAReplacedListenListensAgainAfterTheSlowWait() async {
        let gate = Slept()
        let m = model(sleep: { ms in
            gate.note(ms)
            while !gate.open { try await Task.sleep(for: .milliseconds(2)) }
        })
        await listening(m)
        link.event("call.listen", ["type": "listen_ended", "reason": "replaced"])
        await waitFor("waiting") { gate.asked.contains(300_000) }
        XCTAssertTrue(listens(1))
        gate.open = true
        await waitFor("the slow retry listens") { self.listens(2) }
    }

    func testADiscardedModelIsFreedWhileItWaitsToListenAgain() async {
        link.replies["call.listen"] = .err("not_allowed", "No.")   // waits 10 minutes
        let slept = Slept()
        weak var weakModel: AwayCallsModel?
        do {
            let m = model(track: false, sleep: { ms in
                slept.note(ms)
                try await Task.sleep(for: .seconds(3600))
            })
            weakModel = m
            m.update(away: true, active: true)
            m.linkChanged(link)
            await waitFor("waiting ten minutes") { slept.asked.contains(600_000) }
        }
        for _ in 0..<200 where weakModel != nil {
            await Task.yield()
            try? await Task.sleep(for: .milliseconds(5))
        }
        XCTAssertNil(weakModel, "the wait doesn't keep the model alive")
    }

    func testARefusalDoesntSurviveALaterDrop() async {
        memory.setRooms([kitchen], for: server)
        link.replies["call.listen"] = .err("unavailable", "")
        let slept = Slept()
        let m = model(sleep: { ms in
            slept.note(ms)
            if ms == 30_000 {   // the listen's retry waits for the test
                while !slept.open { try await Task.sleep(for: .milliseconds(2)) }
                return
            }
            try await Task.sleep(for: .seconds(3600))
        })
        m.update(away: true, active: true)
        m.linkChanged(link)
        await waitFor("refused") { m.whyNotCall == "Your house is busy. Try again shortly." }
        // The house comes back, then the connection drops with no answer.
        link.replies["call.listen"] = .open(["calls": 1, "audio": true, "ring_timeout_sec": 30])
        slept.open = true
        await waitFor("answered") { m.listenAudio == true }
        XCTAssertNil(m.whyNotCall)
        link.drop("call.listen")
        await waitFor("dropped") { m.listenAudio == nil }
        XCTAssertEqual(m.whyNotCall, CallWhy.unreachable, "not the old 'busy'")
    }

    func testAListenAnsweredAgainIsReachableAgain() async {
        memory.setRooms([kitchen], for: server)
        let m = modelWithoutGrace()   // the tried-again wait is over at once
        await listening(m)
        link.drop("call.listen")
        await waitFor("asked again") { self.link.ops().filter { $0 == "call.listen" }.count == 2 }
        await waitFor("answered again") { m.listenAudio == true }
        XCTAssertNil(m.whyNotCall)
        await m.dial(kitchen)
        XCTAssertNotNil(m.call)
    }

    func testAwayChatSayingItIsConnectingWinsWhileItsScreenIsUp() async {
        memory.setRooms([kitchen], for: server)
        let m = model()
        await listening(m)
        m.noteReach(.checking)
        XCTAssertEqual(m.whyNotCall, CallWhy.checking, "an old listen answer doesn't skip the wait")
        m.noteReach(.unknown)         // that screen went away
        XCTAssertNil(m.whyNotCall, "and the card still dials without it")
    }

    func testBusyAndRoomModeAreSaidAndNeverDial() async {
        // A call elsewhere on the phone.
        elsewhere = true
        var r = await tap(rooms: [kitchen])
        XCTAssertEqual(r.why, CallWhy.busy)
        XCTAssertFalse(r.dialed)

        // This phone is a room.
        setUpFresh()
        roomModeOn = true
        r = await tap(rooms: [kitchen], listen: false)
        XCTAssertEqual(r.why, CallWhy.roomMode)
        XCTAssertFalse(r.dialed)

        // A call of its own that is still on.
        setUpFresh()
        memory.setRooms([kitchen], for: server)
        let m = model()
        await live(m)
        m.noteReach(.reachable)
        XCTAssertEqual(m.whyNotCall, CallWhy.busy)
        let before = m.call?.id
        await m.dial(kitchen)
        XCTAssertEqual(m.call?.id, before, "no second call")
    }

    func testRoomsNeverLearnedAreNotRoomsTheHouseSentEmpty() {
        XCTAssertFalse(model().roomsLearned)
        memory.setRooms([], for: server)
        XCTAssertTrue(model().roomsLearned)
        let m = model()
        XCTAssertEqual(callBlocker(unavailable: nil, reach: .reachable, busy: false,
                                   rooms: m.roomsLearned ? m.rooms.count : nil), CallWhy.noRooms)
        let fresh = InMemoryAwayCallMemory()
        XCTAssertFalse(fresh.roomsLearned(for: server))
        fresh.setRooms([], for: server)
        XCTAssertTrue(fresh.roomsLearned(for: server), "an empty list the house sent is learned")
    }

    func testTheCallButtonShowsWhenCallsAreOnAtTheHouseInABuildWithAudio() {
        XCTAssertTrue(model().showsCallButton)
        XCTAssertFalse(model(carriesAudio: false).showsCallButton)
        memory.setCalls(0, for: server)
        XCTAssertFalse(model().showsCallButton)
    }

    func testTheCallButtonsNeedThePhonesOwnInternetAndNothingElse() {
        memory.setRooms([kitchen], for: server)
        let m = model()
        XCTAssertTrue(m.internetUp, "up until the app says otherwise")
        XCTAssertTrue(m.showsCallButton)
        XCTAssertFalse(m.callsNeedInternet)
        m.noteInternet(false)
        XCTAssertFalse(m.showsCallButton, "no internet: no Call button")
        XCTAssertTrue(m.callsNeedInternet, "the card says so in one line")
        XCTAssertEqual(AwayCallStrings.needsInternet, "Calls need an internet connection.")
        // The house's own state doesn't hide the button; only the phone's internet does.
        m.noteInternet(true)
        XCTAssertTrue(m.showsCallButton, "back: the button returns without reopening anything")
        XCTAssertFalse(m.callsNeedInternet)
        m.noteReach(.unreachable)
        XCTAssertTrue(m.showsCallButton, "an unreachable house is a tap's explanation, not a hidden button")
        XCTAssertNotNil(m.whyNotCall)
    }

    func testTheInternetLineShowsOnlyWhereCallButtonsWouldHave() {
        // Offline, calls on, rooms known: the line.
        memory.setRooms([kitchen], for: server)
        let m = model()
        m.noteInternet(false)
        XCTAssertTrue(m.callsNeedInternet)
        // Offline with no rooms: no line, the card's own words stay.
        setUpFresh()
        memory.setCalls(1, for: server)
        let empty = model()
        empty.noteInternet(false)
        XCTAssertFalse(empty.callsNeedInternet, "no rooms: no line")
        // Offline with calls off at the house: no line, the old explanation stays.
        setUpFresh()
        memory.setRooms([kitchen], for: server)
        memory.setCalls(0, for: server)
        let off = model()
        off.noteInternet(false)
        XCTAssertFalse(off.callsNeedInternet, "calls off: no line")
        XCTAssertNotNil(off.unavailable, "the card keeps its own explanation")
    }

    func testALateInternetUpdateAfterStopIsDropped() {
        var g = PhoneInternetGuard()
        let a = g.begin()
        XCTAssertTrue(g.accepts(a))
        g.end()
        XCTAssertFalse(g.accepts(a), "after stop")
        let b = g.begin()
        XCTAssertFalse(g.accepts(a), "after a restart, the old watch's update")
        XCTAssertTrue(g.accepts(b))
    }

    private func setUpFresh() {
        memory = InMemoryAwayCallMemory()
        link = ScriptedCallSignalling()
        media = FakeDirectCallMedia()
        ticker = ManualCallTicker()
        audio = RecordingDropInAudio()
        session = RecordingPlayerAudioSession()
        ringer = RecordingAwayRinger()
        elsewhere = false
        roomModeOn = false
        memory.setCalls(1, for: server)
        link.replies = [
            "call.listen": .open(["calls": 1, "audio": true, "ring_timeout_sec": 30]),
            "call.start": .resp(["call_id": callID, "state": "connecting"]),
            "call.media": .open(mediaAnswer),
        ]
    }
}

// MARK: - the native library itself (only where the build links it)

/// The real `dc_opus_*` and `dc_link_*` through ``DirectCallNative``: in a
/// normal build (the published release) or one with
/// `DOMOVOI_CALLS_XCFRAMEWORK`. In a build with the stand-in module (a new
/// version not published yet) each case says so and skips.
final class DirectCallNativeTests: XCTestCase {

    private func media() throws -> any DirectCallMedia {
        guard DirectCallNative.available, let media = DirectCallNative.make() else {
            throw XCTSkip("this build doesn't link the native call library")
        }
        return media
    }

    private func tone(_ phase: Int) -> Data {
        var samples = [Int16](repeating: 0, count: 320)
        for i in samples.indices {
            samples[i] = Int16(8000 * sin(Double(phase * 320 + i) * 2 * .pi * 440 / 16000))
        }
        return samples.withUnsafeBytes { Data($0) }
    }

    /// The house's codec: a tone encodes and decodes to 20 ms frames,
    /// silence makes DTX's tiny packets (never nothing), a lost frame comes
    /// back from the next packet's FEC or concealment.
    func testTheCodec() throws {
        let codec = try media().makeCodec()
        var packets: [Data] = []
        for i in 0..<10 {
            let packet = try XCTUnwrap(codec.encode(tone(i)))
            XCTAssertTrue((1...400).contains(packet.count))
            packets.append(packet)
        }
        for p in packets { XCTAssertEqual(codec.decode(p)?.count, 640) }
        XCTAssertEqual(codec.decodeFEC(packets[5])?.count, 640)
        XCTAssertEqual(codec.conceal()?.count, 640)
        var quiet: [Int] = []
        for _ in 0..<30 { quiet.append(try XCTUnwrap(codec.encode(Data(count: 640))).count) }
        XCTAssertTrue(quiet.suffix(10).allSatisfy { $0 <= 2 }, "DTX: tiny packets for silence, \(quiet)")
        XCTAssertNil(codec.encode(Data(count: 10)), "only 20 ms frames")
    }

    /// A call's link: its key and token half, a bound port on every
    /// candidate, and a close that is safe to repeat.
    func testPrepareAndClose() async throws {
        let media = try media()
        let offer = try await media.prepare(knownStun: [])
        XCTAssertEqual(offer.pub.count, 32)
        XCTAssertEqual(offer.tokenHalf.count, 32)
        XCTAssertNotEqual(offer.pub, offer.tokenHalf)
        for c in offer.candidates {
            XCTAssertTrue(["lan", "ipv6"].contains(c.kind), c.kind)
            XCTAssertTrue((1...65535).contains(c.port))
        }
        media.close()
        media.close()
        media.send(Data([1, 2, 3]))
    }

    /// A link that can reach nothing fails with call.result's words.
    func testALinkThatReachesNothingFails() async throws {
        let media = try media()
        _ = try await media.prepare(knownStun: [])
        let params = DirectCallLinkParams(
            attemptID: Data(repeating: 1, count: 16), psk: Data(repeating: 2, count: 32),
            housePub: Data(repeating: 3, count: 32), houseTokenHalf: Data(repeating: 4, count: 32),
            houseCandidates: [], stun: [], outsideLookups: false, step: "dial", goDelayMs: 0)
        do {
            _ = try await media.open(params) { _ in }
            XCTFail("connected to nothing")
        } catch let failed as DirectCallLinkFailed {
            XCTAssertTrue(AwayCallResult.reasons.contains(failed.reason), failed.reason)
        }
        media.close()
    }
}
