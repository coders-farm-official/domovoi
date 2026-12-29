import Foundation

// ===========================================================================
// One away chat connection: preface, Noise IK, hellos, then requests over
// the encrypted channel (AWAY-CHAT-WIRE §2-§4, §8), over any
// ``AwayByteStream``.
// ===========================================================================

/// How a connection ended, or why a request on it couldn't finish.
public enum AwayClosed: Error, Equatable, Sendable {
    /// The house closed the stream before its hello (§2.3: a wrong key, a
    /// revoked phone, away chat off, a stranger's guess — the house never
    /// says which). The app shows "Can't reach your house." and re-checks
    /// `GET /api/away/status` the next time it is home (§8 item 8).
    case silent
    /// The house said goodbye (§3.1): `shutting_down`, `away_off`,
    /// `revoked`, `idle` or `replaced`.
    case bye(String)
    /// The stream broke or ended after the hellos, without a goodbye.
    case lost
    /// The house broke the protocol; the phone closed the connection.
    case protocolError(String)
    /// The house didn't answer the handshake in time.
    case timedOut
    /// The phone closed it.
    case closedHere
    /// This house is pinned as speaking DAC2 and did not answer DAC2 (the
    /// stream closed before message 2). The phone never says DAC1 to it, so
    /// this is the end of the attempt: the house may need updating.
    case dac2Unanswered
}

/// Which handshake a connection speaks (1.6.0).
public enum AwayPreface: Equatable, Sendable {
    /// `DAC1`: classical Noise IK.
    case classic
    /// `DAC2`: Noise IK plus ML-KEM-768, hybrid transport keys.
    case hybrid
}

/// The house's `ERR` for one request (§5).
public struct AwayErr: Error, Equatable, Sendable {
    public let code: String
    public let detail: String
    public let retryAfter: Int?

    public init(code: String, detail: String = "", retryAfter: Int? = nil) {
        self.code = code
        self.detail = detail
        // Whatever made this, the number is whole, 0...a day: nothing
        // downstream (Date math, Int64 * 1000) can overflow on it.
        self.retryAfter = retryAfter.map { min(max($0, 0), HouseSeconds.ceiling) }
    }

    /// A second `chat.send` while one is still running on this connection
    /// is refused here, as the house would (§4.6: one running reply).
    static let sendRunning = AwayErr(code: "busy", detail: "a reply is still being written")
}

/// One message of a request's answer.
public enum AwayAnswer: Equatable, Sendable {
    /// The `RESP` JSON, its pieces joined.
    case resp(Data)
    /// One stream `EVENT`'s JSON.
    case event(Data)
}

/// The timers a connection runs on, injectable for the tests.
public struct AwayClock: Sendable {
    public var now: @Sendable () -> Double
    public var sleep: @Sendable (Double) async throws -> Void

    public init(now: @Sendable @escaping () -> Double, sleep: @Sendable @escaping (Double) async throws -> Void) {
        self.now = now
        self.sleep = sleep
    }

    public static let system = AwayClock(
        // Monotonic, as the rest of the app keeps time (PrivacyInfo.xcprivacy).
        now: {
            var ts = timespec()
            clock_gettime(CLOCK_MONOTONIC, &ts)
            return Double(ts.tv_sec) + Double(ts.tv_nsec) / 1e9
        },
        sleep: { try await Task.sleep(for: .milliseconds(Int64(max(0, $0) * 1000))) }
    )
}

/// One connection to the house's away listener.
///
/// **Writes keep the Noise counter's order.** Each message is encrypted in
/// the actor, synchronously, and its write is chained after the previous
/// one, so the order on the wire is the order of the nonces whatever the
/// actor's re-entrancy does.
public actor AwayConnection {

    public static let handshakeTimeoutSec: Double = 30

    private let stream: any AwayByteStream
    private let phoneKey: NoiseKeyPair
    private let housePublicKey: Data
    private let version: String
    private let clock: AwayClock
    private let pingEvery: Double
    private let preface: AwayPreface

    private var transport: NoiseTransport?
    private var frames = AwayFrameReader()
    private var writeChain: Task<Void, Error>?
    private var lastSent: Double = 0
    /// When the sending key last changed (the clock's time).
    private var lastRekey: Double = 0
    /// Messages after which the sending key changes: the house's number.
    /// A test makes it small to see rekeys without 65,536 messages.
    private var rekeyFrames = AwayWire.rekeyFrames
    /// When the handshake completed (the clock's time).
    public private(set) var openedAt: Double = 0
    /// How long this connection has been open.
    public var age: Double { clock.now() - openedAt }
    func setRekeyFrames(_ n: Int) { rekeyFrames = n }
    /// How many REKEYs this phone sent and HOUSE_REKEYs it read (the tests).
    private(set) var rekeysSent = 0
    private(set) var rekeysReceived = 0
    private var reader: Task<Void, Never>?
    private var pinger: Task<Void, Never>?
    private var nextReq: UInt32 = 0
    private var pending: [UInt32: Pending] = [:]
    private var slotWaiters: [CheckedContinuation<Void, Error>] = []
    private(set) public var closed: AwayClosed?
    public private(set) var hello: AwayHouseHello?
    private var onClose: (@Sendable (AwayClosed) -> Void)?
    /// Told of the handshake and of each frame read from the house, a PONG
    /// included: proof it was there just now. Changes nothing here.
    private var onHeard: (@Sendable () -> Void)?

    private final class Pending {
        let request: AwayRequest
        let continuation: AsyncThrowingStream<AwayAnswer, Error>.Continuation
        var respParts = Data()
        var answered = false
        var refused = false

        init(_ request: AwayRequest, _ continuation: AsyncThrowingStream<AwayAnswer, Error>.Continuation) {
            self.request = request
            self.continuation = continuation
        }
    }

    public init(
        stream: any AwayByteStream,
        phoneKey: NoiseKeyPair,
        housePublicKey: Data,
        version: String,
        clock: AwayClock = .system,
        pingEvery: Double = AwayWire.pingEverySec,
        preface: AwayPreface = .classic
    ) {
        self.preface = preface
        self.stream = stream
        self.phoneKey = phoneKey
        self.housePublicKey = housePublicKey
        self.version = AwayWire.safeVersion(version)
        self.clock = clock
        self.pingEvery = pingEvery
    }

    /// Told once, when the connection ends for any reason.
    public func onClose(_ sink: @Sendable @escaping (AwayClosed) -> Void) {
        if let closed { sink(closed) } else { onClose = sink }
    }

    /// See ``onHeard``.
    public func setOnHeard(_ sink: @Sendable @escaping () -> Void) { onHeard = sink }

    public var isOpen: Bool { transport != nil && closed == nil }

    /// This connection speaks DAC2 and its hello completed: the transport is
    /// keyed by ML-KEM as well as X25519.
    public var isHybrid: Bool { transport?.isHybrid == true }

    // MARK: - the handshake

    /// Preface, Noise IK message 1 (PHONE_HELLO), message 2 (HOUSE_HELLO).
    /// A house that closes first is ``AwayClosed/silent``.
    public func open(timeout: Double = AwayConnection.handshakeTimeoutSec) async throws -> AwayHouseHello {
        if preface == .hybrid { return try await openHybrid(timeout: timeout) }
        var hs = try NoiseIK(initiator: true, prologue: AwayWire.prologue, staticKey: phoneKey,
                             remoteStatic: housePublicKey)
        let first = try hs.writeMessage(try AwayWire.phoneHello(version: version))
        do {
            try await stream.write(AwayWire.preface + AwayWire.frame(first))
        } catch {
            try await fail(.silent)
        }
        lastSent = clock.now()
        let deadline = Task { [clock, weak self] in
            try? await clock.sleep(timeout)
            guard !Task.isCancelled else { return }
            await self?.handshakeTimedOut()
        }
        defer { deadline.cancel() }
        let second: Data
        do {
            second = try await nextFrame()
        } catch let c as AwayClosed {
            try await fail(c == .lost ? .silent : c)
        } catch {
            try await fail(.silent)
        }
        let payload: Data
        do {
            payload = try hs.readMessage(second)
        } catch {
            try await fail(.silent)
        }
        let houseHello: AwayHouseHello
        do {
            houseHello = try AwayWire.houseHello(payload)
        } catch {
            try await fail(.protocolError(error.reason))
        }
        if let closed { throw closed }
        transport = try hs.transport()
        hello = houseHello
        lastRekey = clock.now()
        openedAt = lastRekey
        onHeard?()
        reader = Task { [weak self] in await self?.readLoop() }
        pinger = Task { [weak self] in await self?.pingLoop() }
        return houseHello
    }

    /// DAC2: `DAC2`, Noise IK message 1 (PHONE_HELLO proto 2, the ML-KEM
    /// version byte, `ek`), message 2 (HOUSE_HELLO proto 2, `ct`), then the
    /// transport keys from the combiner.
    ///
    /// What the caller may rely on: ``AwayClosed/silent`` means exactly that
    /// the stream ended (or errored) before a complete message 2 arrived, and
    /// nothing else. A message 2 that arrived and is bad (it doesn't decrypt,
    /// its hello is wrong, its ciphertext is the wrong size), a first message
    /// that couldn't be written, a timeout and a missing library are each a
    /// different failure and never ``AwayClosed/silent``: they are not
    /// reasons to say DAC1. The ML-KEM handle is freed on every path.
    private func openHybrid(timeout: Double) async throws -> AwayHouseHello {
        guard AwayPq.available else { try await fail(.protocolError("this build can't make hybrid connections")) }
        let kem: AwayPq.KeyPair
        do {
            kem = try AwayPq.KeyPair()
        } catch {
            try await fail(.protocolError("ML-KEM key generation failed"))
        }
        defer { kem.discard() }
        var hs = try NoiseIK(initiator: true, prologue: AwayWire.prologueHybrid, staticKey: phoneKey,
                             remoteStatic: housePublicKey, ephemeral: nil, hybrid: true)
        let first = try hs.writeMessage(try AwayWire.phoneHelloHybrid(version: version, ek: kem.ek))
        do {
            try await stream.write(AwayWire.prefaceHybrid + AwayWire.frame(first))
        } catch {
            // The first message never went: not "the house closed on it".
            try await fail(.lost)
        }
        lastSent = clock.now()
        let deadline = Task { [clock, weak self] in
            try? await clock.sleep(timeout)
            guard !Task.isCancelled else { return }
            await self?.handshakeTimedOut()
        }
        defer { deadline.cancel() }
        let second: Data
        do {
            second = try await nextFrame()
        } catch let c as AwayClosed {
            // Closed (or broken) before a whole message 2: the only silence.
            try await fail(c == .lost ? .silent : c)
        } catch let e as AwayWireError {
            try await fail(.protocolError(e.reason))
        } catch {
            try await fail(.silent)
        }
        guard second.count == AwayWire.hybridMessage2Size else {
            try await fail(.protocolError("message 2 has the wrong size"))
        }
        var payload: Data
        do {
            payload = try hs.readMessage(second)
        } catch {
            try await fail(.protocolError("message 2 refused"))
        }
        let parsed: (hello: AwayHouseHello, ct: Data)
        do {
            parsed = try AwayWire.houseHelloHybrid(payload)
        } catch {
            try await fail(.protocolError(error.reason))
        }
        payload = Data()
        let secret: SecretBytes
        do {
            secret = try kem.decapsulate(parsed.ct)
        } catch {
            try await fail(.protocolError("message 2 refused"))
        }
        defer { secret.wipe() }
        if let closed { throw closed }
        do {
            transport = try hs.hybridTransport(secret: secret, ek: kem.ek, ct: parsed.ct)
        } catch {
            try await fail(.protocolError("message 2 refused"))
        }
        hello = parsed.hello
        lastRekey = clock.now()
        openedAt = lastRekey
        onHeard?()
        reader = Task { [weak self] in await self?.readLoop() }
        pinger = Task { [weak self] in await self?.pingLoop() }
        return parsed.hello
    }

    private func handshakeTimedOut() async {
        guard transport == nil, closed == nil else { return }
        await finish(.timedOut)
    }

    private func fail(_ why: AwayClosed) async throws -> Never {
        await finish(why)
        throw closed ?? why
    }

    /// The next whole frame, reading as much as it takes.
    private func nextFrame() async throws -> Data {
        while true {
            if let closed { throw closed }
            if let frame = try frames.next() { return frame }
            let chunk: Data
            do {
                chunk = try await stream.read()
            } catch {
                throw closed ?? AwayClosed.lost
            }
            if chunk.isEmpty { throw closed ?? AwayClosed.lost }
            frames.feed(chunk)
        }
    }

    // MARK: - writing

    private func write(_ plain: Data) async throws {
        guard closed == nil, transport != nil else { throw closed ?? AwayClosed.lost }
        var wire = Data()
        do {
            guard plain.count + NoiseSizes.tag <= NoiseSizes.maxMessage else { throw NoiseError("message too large") }
            if transport!.isHybrid, rekeyDue() {
                // The last message under the old key, then the switch
                // (PQ-HYBRID 2.3): the house rekeys its receiving end when
                // it has read this one.
                wire += try AwayWire.frame(try transport!.encrypt(try AwayWire.message(.rekey, req: 0)))
                try transport!.rekeySend()
                rekeysSent += 1
                lastRekey = clock.now()
            }
            wire += try AwayWire.frame(try transport!.encrypt(plain))
        } catch {
            // A half-done rekey would leave the two ends on different keys.
            await finish(.protocolError("couldn't encrypt"))
            throw closed ?? AwayClosed.lost
        }
        lastSent = clock.now()
        let previous = writeChain
        let stream = self.stream
        let data = wire
        let next = Task {
            _ = await previous?.result
            try await stream.write(data)
        }
        writeChain = next
        do {
            try await next.value
        } catch {
            await finish(closed ?? .lost)
            throw closed ?? AwayClosed.lost
        }
    }

    /// Whether the sending key is due to change (the house's thresholds).
    private func rekeyDue() -> Bool {
        guard let t = transport else { return false }
        return t.sentSinceRekey >= rekeyFrames || clock.now() - lastRekey >= AwayWire.rekeySeconds
    }

    private func pingLoop() async {
        while closed == nil {
            let due = lastSent + pingEvery - clock.now()
            if due > 0 {
                do { try await clock.sleep(due) } catch { return }
                continue
            }
            do { try await write(try AwayWire.message(.ping, req: 0)) } catch { return }
        }
    }

    // MARK: - reading

    private func readLoop() async {
        while closed == nil {
            let frame: Data
            do {
                frame = try await nextFrame()
            } catch let c as AwayClosed {
                await finish(c)
                return
            } catch let e as AwayWireError {
                await finish(.protocolError(e.reason))
                return
            } catch {
                await finish(.lost)
                return
            }
            do {
                guard var t = transport else { return }
                let plain = try t.decrypt(frame)
                transport = t
                // A frame that was decrypted as the connection closed proves
                // nothing about the house now.
                if closed == nil { onHeard?() }
                try await handle(try AwayWire.houseMessage(plain, hybrid: t.isHybrid))
            } catch let e as AwayWireError {
                await finish(.protocolError(e.reason))
                return
            } catch {
                await finish(.protocolError("\(error)"))
                return
            }
        }
    }

    private func handle(_ m: AwayMessage) async throws {
        switch m.kind {
        case .pong:
            return
        case .houseRekey:
            // The house's last message under its old key: its sending key
            // changes now, before the next frame is read.
            guard var t = transport else { return }
            try t.rekeyReceive()
            transport = t
            rekeysReceived += 1
            return
        case .houseBye:
            let code = (try? AwayWire.houseObject(m.body))?["code"] as? String ?? ""
            await finish(.bye(code))
            return
        default:
            break
        }
        // A message for a request this phone no longer holds (one it gave up
        // on locally) is read and dropped.
        guard let p = pending[m.req] else { return }
        switch m.kind {
        case .resp:
            p.respParts.append(m.body)
            guard p.respParts.count <= AwayWire.maxResponse else { throw AwayWireError("a RESP over 1 MiB") }
            if m.more { return }
            let body = p.respParts
            p.respParts = Data()
            let object = try AwayWire.houseObject(body)
            p.answered = true
            p.continuation.yield(.resp(body))
            if !Self.eventsFollow(p.request, object) { end(m.req, nil) }
        case .event:
            let object = try AwayWire.houseObject(m.body)
            p.continuation.yield(.event(m.body))
            let type = object["type"] as? String
            if type == "done" || type == "error" || Self.lastEvent(p.request, type) { end(m.req, nil) }
        case .err:
            let object = (try? AwayWire.houseObject(m.body)) ?? [:]
            let retry = HouseSeconds.whole(object["retry_after"])
            p.refused = true
            end(m.req, AwayErr(code: object["code"] as? String ?? "internal",
                               detail: object["detail"] as? String ?? "", retryAfter: retry))
        default:
            throw AwayWireError("a phone kind from the house")
        }
    }

    /// Whether `EVENT`s follow this `RESP` (loopback.py's `_streams`): every
    /// `chat.send` (§8 item 3: a repeated `client_id` too), every
    /// `chat.lookup` (1.6.0), and a `chat.stream` that found a reply running.
    static func eventsFollow(_ request: AwayRequest, _ resp: [String: Any]) -> Bool {
        switch request {
        case .send, .lookup: return true
        // Calls from away: `call.listen` and `call.media` stay open.
        case .callListen, .callMedia: return true
        case .stream: return resp["streaming"] as? Bool == true
        default: return false
        }
    }

    /// The `EVENT` that ends a call request's stream: `listen_ended` on a
    /// `call.listen`, `ended` on a `call.media`.
    static func lastEvent(_ request: AwayRequest, _ type: String?) -> Bool {
        switch request {
        case .callListen: return type == "listen_ended"
        case .callMedia: return type == "ended"
        default: return false
        }
    }

    /// Nobody reads `req`'s answer any more.
    private func abandon(_ req: UInt32) {
        guard pending.removeValue(forKey: req) != nil else { return }
        if !slotWaiters.isEmpty { slotWaiters.removeFirst().resume() }
    }

    /// How many requests hold a slot (for the tests: nothing may stay held
    /// once its flow has ended).
    public var openRequests: Int { pending.count }
    public var sendRunning: Bool { pending.values.contains { $0.request.runsReply } }

    private func end(_ req: UInt32, _ error: (any Error)?) {
        guard let p = pending.removeValue(forKey: req) else { return }
        if let error { p.continuation.finish(throwing: error) } else { p.continuation.finish() }
        if !slotWaiters.isEmpty { slotWaiters.removeFirst().resume() }
    }

    // MARK: - requests

    /// Send one request (and its picture), and read its answer: the `RESP`,
    /// then the `EVENT`s that follow it. The stream throws the house's
    /// ``AwayErr`` for an `ERR`, or ``AwayClosed`` when the connection ends
    /// first.
    ///
    /// At most four requests are open on a connection (§4.6); a fifth waits
    /// here for one to end. A second `chat.send` while one is running is
    /// refused here with `busy`, as the house would.
    public func request(_ request: AwayRequest, picture: Data? = nil) async throws -> AsyncThrowingStream<AwayAnswer, Error> {
        if let closed { throw closed }
        guard transport != nil else { throw AwayClosed.lost }
        let json = try request.json()
        if case .send(_, _, _, let declared, _) = request {
            guard (declared == nil) == (picture == nil), declared?.size ?? 0 == picture?.count ?? 0 else {
                throw AwayWireError("the picture and its declaration disagree")
            }
        } else if picture != nil {
            throw AwayWireError("only chat.send carries a picture")
        }
        // One reply at a time per device: a send, or a lookup card's answer.
        if request.runsReply, pending.values.contains(where: { $0.request.runsReply }) { throw AwayErr.sendRunning }
        while pending.count >= AwayWire.maxOpenRequests {
            try await withCheckedThrowingContinuation { slotWaiters.append($0) }
            if let closed { throw closed }
        }
        let req = takeReq()
        let (answers, continuation) = AsyncThrowingStream<AwayAnswer, Error>.makeStream()
        let p = Pending(request, continuation)
        pending[req] = p
        // A reader that walks away (a cancelled task, a screen that moved on)
        // gives its slot back at once (core-0094): neither the four open
        // requests nor the one running send stay held by an answer nobody
        // reads. What the house still sends for it is read and dropped.
        continuation.onTermination = { [weak self] why in
            guard case .cancelled = why else { return }
            Task { await self?.abandon(req) }
        }
        for message in try AwayWire.requestMessages(req: req, json: json) {
            try await write(message)
        }
        if let picture {
            // §8 item 7: once the house refused the request, its pieces stop.
            for piece in try AwayWire.blobMessages(req: req, picture: picture) {
                if p.refused || closed != nil { break }
                try await write(piece)
            }
        }
        return answers
    }

    private func takeReq() -> UInt32 {
        repeat {
            nextReq = nextReq == UInt32.max ? 1 : nextReq + 1
        } while pending[nextReq] != nil
        return nextReq
    }

    // MARK: - closing

    /// How long a goodbye may wait on the wire before the connection closes
    /// without it (R7-TOR-5).
    static let byeWaitSec: Double = 2

    /// Say goodbye and close the stream. Never waits on the wire for long
    /// (R7-TOR-5): the BYE queues behind any write still going out (a slow
    /// onion, a picture), so one that hasn't gone within ``byeWaitSec`` is
    /// cut short, and closing the stream ends the write that held it.
    public func close() async {
        guard closed == nil else { return }
        // Before the first suspension: while the BYE is on the wire the
        // read loop can see the house hang up (or the write fail) and would
        // call it lost. A close asked for here is always `closedHere`.
        closingHere = true
        if transport != nil {
            let deadline = Task { [clock, weak self] in
                try? await clock.sleep(Self.byeWaitSec)
                guard !Task.isCancelled else { return }
                await self?.finish(.closedHere)
            }
            try? await write(try AwayWire.message(.bye, req: 0))
            deadline.cancel()
        }
        await finish(.closedHere)
    }

    /// ``close()`` has begun: whatever ends the connection now, it ended here.
    private var closingHere = false

    private func finish(_ reason: AwayClosed) async {
        guard closed == nil else { return }
        let why = closingHere ? AwayClosed.closedHere : reason
        closed = why
        pinger?.cancel()
        for (req, _) in pending { end(req, why) }
        for waiter in slotWaiters { waiter.resume(throwing: why) }
        slotWaiters = []
        let sink = onClose
        onClose = nil
        sink?(why)
        await stream.close()
    }
}
