import CryptoKit
import Foundation
import XCTest
@testable import DomovoiKit

/// Bytes one way, in memory.
actor AwayByteQueue {
    private var chunks: [Data] = []
    private var waiters: [CheckedContinuation<Data, Never>] = []
    private var closed = false

    func push(_ data: Data) {
        guard !closed else { return }
        if !waiters.isEmpty { waiters.removeFirst().resume(returning: data) } else { chunks.append(data) }
    }

    func pop() async -> Data {
        if !chunks.isEmpty { return chunks.removeFirst() }
        if closed { return Data() }
        return await withCheckedContinuation { waiters.append($0) }
    }

    func close() {
        closed = true
        for w in waiters { w.resume(returning: Data()) }
        waiters = []
    }
}

/// One end of an in-memory pipe.
final class AwayPipeEnd: AwayByteStream {
    let inbound: AwayByteQueue
    let outbound: AwayByteQueue
    let writeDelay: Double
    /// How long a write takes to return after its bytes have gone: the other
    /// end can read them, and answer, before the writer hears it went.
    let writeSettle: Double

    init(inbound: AwayByteQueue, outbound: AwayByteQueue, writeDelay: Double = 0, writeSettle: Double = 0) {
        self.inbound = inbound
        self.outbound = outbound
        self.writeDelay = writeDelay
        self.writeSettle = writeSettle
    }

    func read() async throws -> Data { await inbound.pop() }

    func write(_ data: Data) async throws {
        if writeDelay > 0 { try await Task.sleep(for: .milliseconds(Int(writeDelay * 1000))) }
        await outbound.push(data)
        if writeSettle > 0 { try? await Task.sleep(for: .milliseconds(Int(writeSettle * 1000))) }
    }

    func close() async {
        await inbound.close()
        await outbound.close()
    }

    /// Two ends: (phone, house).
    static func pair(phoneWriteDelay: Double = 0, phoneWriteSettle: Double = 0) -> (AwayPipeEnd, AwayPipeEnd) {
        let a = AwayByteQueue(), b = AwayByteQueue()
        return (AwayPipeEnd(inbound: a, outbound: b, writeDelay: phoneWriteDelay, writeSettle: phoneWriteSettle),
                AwayPipeEnd(inbound: b, outbound: a))
    }
}

/// A message the fake house read from the phone.
struct PhoneMessage: Equatable, Sendable {
    let kind: UInt8
    let req: UInt32
    let more: Bool
    let body: Data

    var json: [String: Any] { (try? JSONSerialization.jsonObject(with: body) as? [String: Any]) ?? [:] }
}

/// DAC2's tests need the ML-KEM library, which a Mac build of the package
/// doesn't link: they skip there, with this one message (grep for it).
func requireMlKem() throws {
    guard AwayPq.available else { throw XCTSkip("ML-KEM library not linked on this platform") }
}

/// Where the library is missing, the tests that predate DAC2 run their
/// sessions in DAC1, as before. Done once, by the first fake transport.
enum LegacyAwayPolicy {
    static let once: Void = {
        #if DEBUG
        if !AwayPq.available { AwayPrefaceTestPolicy.classicOnly = true }
        #endif
    }()
}

/// How a fake house answers `DAC2`.
enum FakeDac2 {
    /// Doesn't speak it: closes on the preface, as a 1.5.x house does.
    case off
    /// Answers properly (the real library's ML-KEM and combiner).
    case on
    /// Sends a frame that isn't a Noise message 2.
    case badMessage2
    /// A good Noise message 2 whose ciphertext isn't the one for this `ek`
    /// (the phone derives other keys).
    case wrongCiphertext
    /// A good Noise message 2 whose payload is one byte short.
    case shortPayload
}

/// A house on the other end of a byte stream: the Noise responder, the
/// hellos, then every phone message handed to `answer`, which says what to
/// send back (a list of `(kind, req, json body, more)`).
actor FakeAwayHouse {
    typealias Reply = (kind: AwayKind, req: UInt32, body: String, more: Bool)

    let key = NoiseKeyPair.generate()
    private(set) var received: [PhoneMessage] = []
    private(set) var hello: Data?
    private(set) var phoneStatic: Data?
    private var transport: NoiseTransport?
    private var stream: (any AwayByteStream)?
    private var answer: @Sendable (PhoneMessage) -> [Reply]
    /// Close without a word after the first message (a refused phone).
    var silent = false
    var dac2: FakeDac2 = .on
    func setDac2(_ mode: FakeDac2) { dac2 = mode }
    /// Every preface a stream began with, in order.
    private(set) var prefaces: [Data] = []
    /// Phone REKEYs read (each switched the receiving key).
    private(set) var rekeysReceived = 0
    /// The transport's hybrid handshake hash, once a DAC2 handshake completed.
    private(set) var hybridHash: Data?
    private(set) var handshakeEk: Data?
    /// HOUSE_HELLO's max_picture.
    var maxPicture: UInt32 = 1_048_576
    func setMaxPicture(_ m: UInt32) { maxPicture = m }
    private var waiters: [(Int, CheckedContinuation<Void, Never>)] = []

    init(answer: @Sendable @escaping (PhoneMessage) -> [Reply] = { _ in [] }) {
        _ = LegacyAwayPolicy.once  // a house in any test, so the DAC1 policy never depends on test order
        self.answer = answer
    }

    func setAnswer(_ a: @Sendable @escaping (PhoneMessage) -> [Reply]) { answer = a }
    func setSilent(_ s: Bool) { silent = s }

    func serve(_ stream: any AwayByteStream) {
        self.stream = stream
        Task { await self.run() }
    }

    /// Wait until `count` messages have arrived.
    func waitFor(_ count: Int) async {
        if received.count >= count { return }
        await withCheckedContinuation { waiters.append((count, $0)) }
    }

    private var reader = AwayFrameReader()

    private func frame() async -> Data? {
        guard let stream else { return nil }
        while true {
            if let f = try? reader.next() { return f }
            let chunk = (try? await stream.read()) ?? Data()
            if chunk.isEmpty { return nil }
            reader.feed(chunk)
        }
    }

    private func run() async {
        guard let stream else { return }
        reader = AwayFrameReader()
        var buffer = Data()
        // The preface.
        while buffer.count < 4 {
            let chunk = (try? await stream.read()) ?? Data()
            if chunk.isEmpty { return }
            buffer.append(chunk)
        }
        let preface = Data(buffer.prefix(4))
        prefaces.append(preface)
        if preface == AwayWire.prefaceHybrid {
            reader.feed(Data([UInt8](buffer)[4...]))
            await runHybrid(stream)
            return
        }
        guard preface == AwayWire.preface else { await stream.close(); return }
        reader.feed(Data([UInt8](buffer)[4...]))
        guard let first = await frame() else { return }
        if silent { await stream.close(); return }
        var hs = try! NoiseIK(initiator: false, prologue: AwayWire.prologue, staticKey: key)
        guard let payload = try? hs.readMessage(first) else { await stream.close(); return }
        hello = payload
        phoneStatic = hs.remoteStatic
        let m = maxPicture
        let second = try! hs.writeMessage(Data([0, 1, UInt8(m >> 24), UInt8((m >> 16) & 0xFF), UInt8((m >> 8) & 0xFF), UInt8(m & 0xFF)]))
        try? await stream.write(try! AwayWire.frame(second))
        transport = try! hs.transport()
        while let f = await frame() {
            guard let plain = try? transport!.decrypt(f) else { await stream.close(); return }
            let b = [UInt8](plain)
            let m = PhoneMessage(kind: b[0], req: UInt32(b[1]) << 24 | UInt32(b[2]) << 16 | UInt32(b[3]) << 8 | UInt32(b[4]),
                                 more: b[5] & 1 != 0, body: Data(b[6...]))
            received.append(m)
            let ready = waiters.filter { $0.0 <= received.count }
            waiters.removeAll { $0.0 <= received.count }
            for w in ready { w.1.resume() }
            if m.kind == AwayKind.bye.rawValue { await stream.close(); return }
            for r in answer(m) { await send(r.kind, r.req, r.body, more: r.more) }
        }
    }

    private func runHybrid(_ stream: any AwayByteStream) async {
        guard dac2 != .off else { await stream.close(); return }
        guard let first = await frame() else { return }
        if silent { await stream.close(); return }
        var hs = try! NoiseIK(initiator: false, prologue: AwayWire.prologueHybrid, staticKey: key, hybrid: true)
        guard let payload = try? hs.readMessage(first),
              payload.count > AwayPq.ekLength + 1 else { await stream.close(); return }
        let ek = Data([UInt8](payload).suffix(AwayPq.ekLength))
        hello = Data([UInt8](payload).dropLast(AwayPq.ekLength + 1))
        phoneStatic = hs.remoteStatic
        handshakeEk = ek
        guard let (ct, secret) = try? AwayPq.encapsulate(ek: ek) else { await stream.close(); return }
        let m = maxPicture
        var body = Data([0, 2, UInt8(m >> 24), UInt8((m >> 16) & 0xFF), UInt8((m >> 8) & 0xFF), UInt8(m & 0xFF)])
        var sent = ct
        if dac2 == .wrongCiphertext { var b = [UInt8](ct); b[0] ^= 1; sent = Data(b) }
        body += sent
        if dac2 == .shortPayload { body.removeLast() }
        let second = try! hs.writeMessage(body)
        if dac2 == .badMessage2 {
            try? await stream.write(try! AwayWire.frame(Data(repeating: 0x5A, count: second.count)))
        } else {
            try? await stream.write(try! AwayWire.frame(second))
        }
        guard let t = try? hs.hybridTransport(secret: secret, ek: ek, ct: ct) else { await stream.close(); return }
        secret.wipe()
        transport = t
        hybridHash = t.handshakeHash
        while let f = await frame() {
            guard var t = transport, let plain = try? t.decrypt(f) else { await stream.close(); return }
            let b = [UInt8](plain)
            if b[0] == AwayKind.rekey.rawValue {
                try! t.rekeyReceive()
                transport = t
                rekeysReceived += 1
                continue
            }
            transport = t
            let m = PhoneMessage(kind: b[0], req: UInt32(b[1]) << 24 | UInt32(b[2]) << 16 | UInt32(b[3]) << 8 | UInt32(b[4]),
                                 more: b[5] & 1 != 0, body: Data(b[6...]))
            received.append(m)
            let ready = waiters.filter { $0.0 <= received.count }
            waiters.removeAll { $0.0 <= received.count }
            for w in ready { w.1.resume() }
            if m.kind == AwayKind.bye.rawValue { await stream.close(); return }
            for r in answer(m) { await send(r.kind, r.req, r.body, more: r.more) }
        }
    }

    /// HOUSE_REKEY: the last message under the house's old sending key, then
    /// its sending key changes.
    func sendHouseRekey() async {
        guard var t = transport, let stream else { return }
        let c = try! t.encrypt(try! AwayWire.message(.houseRekey, req: 0))
        try! t.rekeySend()
        transport = t
        try? await stream.write(try! AwayWire.frame(c))
    }

    /// Send one message to the phone.
    func send(_ kind: AwayKind, _ req: UInt32, _ body: String = "", more: Bool = false) async {
        guard var t = transport, let stream else { return }
        let plain = try! AwayWire.message(kind, req: req, body: Data(body.utf8), more: more)
        let c = try! t.encrypt(plain)
        transport = t
        try? await stream.write(try! AwayWire.frame(c))
    }

    /// Send raw plaintext (a broken message).
    func sendRaw(_ plain: Data) async {
        guard var t = transport, let stream else { return }
        let c = try! t.encrypt(plain)
        transport = t
        try? await stream.write(try! AwayWire.frame(c))
    }

    func hangUp() async { await stream?.close() }
}

/// A transport whose streams go to a fake house.
final class FakeAwayTransport: AwayTransport, @unchecked Sendable {
    let house: FakeAwayHouse
    var available: Bool
    private let lock = NSLock()
    private var _opens = 0
    private var _stops = 0
    var phoneWriteDelay: Double = 0
    /// How many opens fail (the onion not found yet) before one works.
    private var _failOpens = 0
    var failOpens: Int {
        get { lock.lock(); defer { lock.unlock() }; return _failOpens }
        set { lock.lock(); _failOpens = newValue; lock.unlock() }
    }
    /// Called at the start of every open, before it succeeds or fails: a test
    /// samples what the header says at that moment.
    var onOpen: (@Sendable () async -> Void)?
    private func takeFailure() -> Bool {
        lock.lock(); defer { lock.unlock() }
        guard _failOpens > 0 else { return false }
        _failOpens -= 1
        return true
    }

    init(house: FakeAwayHouse, available: Bool = true) {
        _ = LegacyAwayPolicy.once
        self.house = house
        self.available = available
    }

    var opens: Int { lock.lock(); defer { lock.unlock() }; return _opens }
    var stops: Int { lock.lock(); defer { lock.unlock() }; return _stops }
    private func count(open: Bool) { lock.lock(); if open { _opens += 1 } else { _stops += 1 }; lock.unlock() }

    func open(_ endpoint: AwayEndpoint, clientAuth: AwayClientAuthKey) async throws -> any AwayByteStream {
        guard available else { throw AwayTransportError.notAvailable }
        count(open: true)
        await onOpen?()
        if takeFailure() { throw AwayTransportError.unreachable("the house's onion wasn't found") }
        let (phone, houseEnd) = AwayPipeEnd.pair(phoneWriteDelay: phoneWriteDelay)
        await house.serve(houseEnd)
        return phone
    }

    func stop() async { count(open: false) }
}

/// An enrolment for a fake house.
func fakeEnrolment(house: FakeAwayHouse, server: String = "http://192.168.1.20:6369") async -> AwayEnrolment {
    AwayEnrolment(server: server, torAuthPrivate: NoiseKeyPair.generate().privateKey,
                  noisePrivate: NoiseKeyPair.generate().privateKey,
                  onion: String(repeating: "a", count: 56) + ".onion", port: 80,
                  houseNoisePublic: house.key.publicKey, proto: 1)
}

/// Poll until `condition` holds or `timeout` seconds pass.
///
/// The default is the suite's 30 s ceiling for a positive wait (as
/// ``awayExpect`` and f291a71a1 have it), not 3 s: the poll returns the
/// moment the condition holds, so a passing run costs nothing, and the
/// ceiling only measures how starved a runner is (a case took 11 s here
/// against a 3.2 s norm and failed its 3 s wait). **A wait for something
/// that must NOT happen must pass its own short `timeout`**, since a
/// condition that never holds now costs the whole ceiling.
@MainActor
func awayEventually(_ timeout: Double = 30, _ condition: @MainActor () -> Bool) async -> Bool {
    let end = Date().addingTimeInterval(timeout)
    while Date() < end {
        if condition() { return true }
        try? await Task.sleep(for: .milliseconds(10))
    }
    return condition()
}

/// A wait that must come true: asserted, with a ceiling a slow runner won't hit.
@MainActor
func awayExpect(_ what: String, _ timeout: Double = 30, file: StaticString = #filePath, line: UInt = #line,
                _ condition: @MainActor () -> Bool) async {
    let ok = await awayEventually(timeout, condition)
    if !ok { XCTFail("never happened: \(what)", file: file, line: line) }
}

// MARK: - the house's signed answers (R7-TOR-1)

/// The house's server identity in the fake routes: the shared test vector's
/// TEST seed (`Fixtures/away_enroll_vector.json`), never any house's.
enum AwayTestIdentity {
    static let seedHex = "3c0a21af0f600eed7b0752325092282a28139550c8084e1107ca5a450264970f"
    static var key: Curve25519.Signing.PrivateKey {
        try! Curve25519.Signing.PrivateKey(rawRepresentation: AwayHex.data(seedHex))
    }
    static var publicKey: Data { key.publicKey.rawRepresentation }
    static var pin: ServerIdentity.Pin {
        ServerIdentity.Pin(publicKey: publicKey.base64EncodedString(), fingerprint: ServerIdentity.fingerprintOf(publicKey))
    }

    /// A `signed` envelope over `doc` by `key` (this identity by default),
    /// carrying `envelopeKey` as its informational `public_key`.
    static func envelope(context: String, doc: [String: Any],
                         key: Curve25519.Signing.PrivateKey = AwayTestIdentity.key,
                         envelopeKey: Data? = nil) -> [String: Any] {
        let message = AwaySigned.message(context: context, doc: doc)!
        return [
            "algorithm": "ed25519",
            "public_key": (envelopeKey ?? key.publicKey.rawRepresentation).base64EncodedString(),
            "doc": doc,
            "signature": try! key.signature(for: message).base64EncodedString(),
        ]
    }
}

/// What the fake house signs: every enrolment answer that doesn't carry a
/// `signed` block of its own gets one over the keys the request sent, its
/// challenge and its device id; every status that says `enrolled: true`
/// gets one over the keys the house holds (the last enrolment, or
/// ``holds(_:deviceID:)``), unless ``signs`` is off.
final class AwaySigningHouse: @unchecked Sendable {
    private let lock = NSLock()
    private var _signs = true
    private var held: (device: String, noise: String, tor: String)?
    private var place: (onion: String, port: Int, house: String, proto: Int)?

    var signs: Bool {
        get { lock.lock(); defer { lock.unlock() }; return _signs }
        set { lock.lock(); _signs = newValue; lock.unlock() }
    }

    /// The house holds `enrolment`'s keys for `deviceID`.
    func holds(_ enrolment: AwayEnrolment, deviceID: String) {
        let noise = AwayKeyCodec.base64url(try! enrolment.noiseKey().publicKey)
        let tor = AwayKeyCodec.base32(try! NoiseKeyPair(privateKey: enrolment.torAuthPrivate).publicKey)
        lock.lock()
        held = (deviceID, noise, tor)
        place = (enrolment.onion, enrolment.port, AwayKeyCodec.base64url(enrolment.houseNoisePublic), enrolment.proto)
        lock.unlock()
    }

    /// The house holds keys this phone never made (an impostor's).
    func holdsImpostor(deviceID: String) {
        lock.lock()
        held = (deviceID, AwayKeyCodec.base64url(NoiseKeyPair.generate().publicKey),
                AwayKeyCodec.base32(NoiseKeyPair.generate().publicKey))
        lock.unlock()
    }

    static func query(_ path: String) -> (path: String, challenge: String?) {
        guard let q = path.firstIndex(of: "?") else { return (path, nil) }
        let query = path[path.index(after: q)...]
        let challenge = query.split(separator: "&").first { $0.hasPrefix("challenge=") }.map { String($0.dropFirst(10)) }
        return (String(path[..<q]), challenge)
    }

    func process(_ method: String, _ path: String, _ body: Data?, _ headers: [String: String], answer: Data) -> Data {
        let (route, queryChallenge) = Self.query(path)
        let device = headers[AwayEnrolApi.deviceIDHeader] ?? ""
        guard var object = (try? JSONSerialization.jsonObject(with: answer)) as? [String: Any] else { return answer }
        lock.lock()
        defer { lock.unlock() }
        if method == "DELETE" && route == AwayEnrolApi.enrollPath {
            held = nil
            return answer
        }
        if method == "POST" && route == AwayEnrolApi.enrollPath,
           let sent = body.flatMap({ try? JSONSerialization.jsonObject(with: $0) as? [String: Any] }),
           let noise = sent["noise_pub"] as? String, let tor = sent["tor_auth_pub"] as? String,
           let onion = object["onion"] as? String, let port = object["port"] as? Int,
           let house = object["house_noise_pub"] as? String, let proto = object["proto"] as? Int {
            held = (device, noise, tor)
            place = (onion, port, house, proto)
            guard _signs, object["signed"] == nil else { return answer }
            var doc: [String: Any] = ["kind": "away_enroll", "device_id": device, "noise_pub": noise, "tor_auth_pub": tor,
                                      "onion": onion, "port": port, "house_noise_pub": house, "proto": proto,
                                      "issued_at": Int(Date().timeIntervalSince1970)]
            if let c = sent["challenge"] as? String { doc["challenge"] = c }
            object["signed"] = AwayTestIdentity.envelope(context: "domovoi-away-enroll-v1", doc: doc)
            return try! JSONSerialization.data(withJSONObject: object)
        }
        if method == "GET" && route == AwayEnrolApi.statusPath, object["enrolled"] as? Bool == true,
           _signs, object["signed"] == nil, let held {
            let p = place ?? (String(repeating: "a", count: 56) + ".onion", 80,
                              AwayKeyCodec.base64url(NoiseKeyPair.generate().publicKey), 1)
            var doc: [String: Any] = ["kind": "away_status", "device_id": held.device, "noise_pub": held.noise,
                                      "tor_auth_pub": held.tor, "onion": p.onion, "port": p.port,
                                      "house_noise_pub": p.house, "proto": p.proto,
                                      "issued_at": Int(Date().timeIntervalSince1970)]
            if let c = queryChallenge { doc["challenge"] = c }
            object["signed"] = AwayTestIdentity.envelope(context: "domovoi-away-status-v1", doc: doc)
            return try! JSONSerialization.data(withJSONObject: object)
        }
        return answer
    }
}

/// A real house's server identity key, as pairing would pin it: proved over
/// a fresh challenge on `/api/health` (for the end-to-end tests, which talk
/// to a house of their own and so have no pin book).
func awayHouseIdentity(web: String) async throws -> Data {
    let challenge = ServerIdentity.newChallenge()
    var request = URLRequest(url: URL(string: web + "/api/health?challenge=" + challenge)!)
    request.timeoutInterval = 10
    let (data, _) = try await URLSession.shared.data(for: request)
    guard case let .verified(pin) = ServerIdentity.check(healthBody: String(decoding: data, as: UTF8.self),
                                                          challenge: challenge, pinned: nil),
          let key = AwayEnrolApi.identityKey(pin) else {
        throw XCTSkip("the house proved no server identity on /api/health")
    }
    return key
}
