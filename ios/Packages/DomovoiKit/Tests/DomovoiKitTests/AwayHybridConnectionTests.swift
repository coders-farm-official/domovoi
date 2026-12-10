import CryptoKit
import Foundation
import XCTest
@testable import DomovoiKit

/// DAC2 on the phone: the connection, the session's preface choice, the
/// rekey, the pin, and the v2 signed documents. The fake house answers DAC2
/// with the real ML-KEM library (`AwayTestSupport.swift`, `FakeDac2`).
final class AwayHybridConnectionTests: XCTestCase {

    private func connection(_ house: FakeAwayHouse, preface: AwayPreface = .hybrid, pingEvery: Double = 45,
                            clock: AwayClock = .system) async throws -> AwayConnection {
        let (phone, houseEnd) = AwayPipeEnd.pair()
        await house.serve(houseEnd)
        let c = AwayConnection(stream: phone, phoneKey: .generate(), housePublicKey: house.key.publicKey,
                               version: "1.6.0", clock: clock, pingEvery: pingEvery, preface: preface)
        _ = try await c.open(timeout: 5)
        return c
    }

    /// A house that answers every request with an empty RESP.
    private func answering() -> FakeAwayHouse {
        FakeAwayHouse { m in m.kind == AwayKind.req.rawValue ? [(.resp, m.req, #"{"threads":[]}"#, false)] : [] }
    }

    private func drain(_ s: AsyncThrowingStream<AwayAnswer, Error>) async throws {
        for try await _ in s {}
    }

    // MARK: the handshake

    func testDAC2SendsItsHelloWithTheKeyAndReadsTheHouses() async throws {
        try requireMlKem()
        let house = answering()
        let c = try await connection(house)
        let hello = await c.hello
        XCTAssertEqual(hello, AwayHouseHello(proto: 2, maxPicture: 1_048_576))
        let hybrid = await c.isHybrid
        XCTAssertTrue(hybrid)
        let prefaces = await house.prefaces
        XCTAssertEqual(prefaces, [Data("DAC2".utf8)])
        let sent = await house.hello
        XCTAssertEqual(sent, try AwayWire.phoneHello(version: "1.6.0", proto: 2))
        let ek = await house.handshakeEk
        XCTAssertEqual(ek?.count, 1184)
        // Both ends hold the same hybrid hash.
        let seenByHouse = await house.hybridHash
        XCTAssertNotNil(seenByHouse)
        // Real traffic over the hybrid keys.
        let stream = try await c.request(.list(archived: false, limit: 10, cursor: nil))
        try await drain(stream)
    }

    func testAClassicConnectionStaysClassic() async throws {
        let house = FakeAwayHouse()
        let c = try await connection(house, preface: .classic)
        let hybrid = await c.isHybrid
        XCTAssertFalse(hybrid)
        let hello = await c.hello
        XCTAssertEqual(hello?.proto, 1)
    }

    func testAStreamThatClosesBeforeMessage2IsSilenceAndNothingElseIs() async throws {
        try requireMlKem()
        let off = FakeAwayHouse()
        await off.setDac2(.off)
        await assertOpen(off, fails: .silent)

        let silent = FakeAwayHouse()
        await silent.setSilent(true)
        await assertOpen(silent, fails: .silent)

        // A message 2 that arrived and is bad is not silence.
        let bad = FakeAwayHouse()
        await bad.setDac2(.badMessage2)
        await assertOpen(bad, fails: .protocolError("message 2 refused"))

        let short = FakeAwayHouse()
        await short.setDac2(.shortPayload)
        await assertOpen(short, fails: .protocolError("message 2 has the wrong size"))
    }

    private func assertOpen(_ house: FakeAwayHouse, fails expected: AwayClosed,
                            file: StaticString = #filePath, line: UInt = #line) async {
        do {
            _ = try await connection(house)
            XCTFail("connected", file: file, line: line)
        } catch let closed as AwayClosed {
            XCTAssertEqual(closed, expected, file: file, line: line)
        } catch {
            XCTFail("\(error)", file: file, line: line)
        }
    }

    /// Every caller waiting on one failed connect gets the failure (none is
    /// left waiting), and the next call tries again. With the library
    /// (DAC2 first) and without it (DAC1 only, or a refused hybrid) alike.
    func testEveryCallerOnAFailedConnectGetsTheFailureAndTheNextOneTriesAgain() async throws {
        let transport = SingleStreamTransport(BrokenWriteStream())
        let enrolment = await fakeEnrolment(house: FakeAwayHouse())
        let s = AwaySession(enrolment: enrolment, transport: transport, version: "1.6.0", handshakeTimeout: 2)
        let callers = (0..<3).map { _ in Task { try await s.connection() } }
        for caller in callers {
            do {
                _ = try await caller.value
                XCTFail("connected")
            } catch {
                XCTAssertTrue(error is AwayClosed, "\(error)")
            }
        }
        do {
            _ = try await s.connection()
            XCTFail("connected")
        } catch {
            XCTAssertTrue(error is AwayClosed, "\(error)")
        }
        XCTAssertGreaterThanOrEqual(transport.opens, 2, "the failed connect was forgotten")
    }

    func testAHouseThatNeverAnswersDAC2TimesOutAndIsNotSilence() async throws {
        try requireMlKem()
        let (phone, _) = AwayPipeEnd.pair()
        let c = AwayConnection(stream: phone, phoneKey: .generate(), housePublicKey: NoiseKeyPair.generate().publicKey,
                               version: "1.6.0", preface: .hybrid)
        do {
            _ = try await c.open(timeout: 0.1)
            XCTFail("connected")
        } catch let closed as AwayClosed {
            XCTAssertEqual(closed, .timedOut)
        }
    }

    func testAFirstMessageThatCouldNotBeWrittenIsNotSilence() async throws {
        try requireMlKem()
        let c = AwayConnection(stream: BrokenWriteStream(), phoneKey: .generate(),
                               housePublicKey: NoiseKeyPair.generate().publicKey, version: "1.6.0", preface: .hybrid)
        do {
            _ = try await c.open(timeout: 1)
            XCTFail("connected")
        } catch let closed as AwayClosed {
            XCTAssertEqual(closed, .lost)
        }
    }

    func testAWrongCiphertextOpensButNothingMoreWorks() async throws {
        try requireMlKem()
        // FIPS 203 gives a secret for any ciphertext: the keys differ, the
        // first message the house can't read ends the connection. Nothing
        // here ever reaches DAC1.
        let house = answering()
        await house.setDac2(.wrongCiphertext)
        let c = try await connection(house)
        do {
            let s = try await c.request(.list(archived: false, limit: 10, cursor: nil))
            try await drain(s)
            XCTFail("answered")
        } catch {
            XCTAssertTrue(error is AwayClosed, "\(error)")
        }
        let prefaces = await house.prefaces
        XCTAssertEqual(prefaces, [Data("DAC2".utf8)])
    }

    // MARK: rekey, both ways

    /// A clock a test moves.
    private final class Dial: @unchecked Sendable {
        private let lock = NSLock()
        private var t: Double = 1000
        var now: Double { lock.lock(); defer { lock.unlock() }; return t }
        func advance(_ s: Double) { lock.lock(); t += s; lock.unlock() }
        var clock: AwayClock {
            AwayClock(now: { [self] in now }, sleep: { _ in try await Task.sleep(for: .seconds(3600)) })
        }
    }

    func testThePhoneSendsRekeyAsTheLastFrameUnderTheOldKeyAfterTenMinutes() async throws {
        try requireMlKem()
        let house = answering()
        let dial = Dial()
        let c = try await connection(house, clock: dial.clock)
        try await drain(try await c.request(.list(archived: false, limit: 10, cursor: nil)))
        var rekeys = await house.rekeysReceived
        XCTAssertEqual(rekeys, 0)
        dial.advance(AwayWire.rekeySeconds + 1)
        // This request goes out after a REKEY; the house reads both (it
        // can read the request only if it switched keys right after REKEY).
        try await drain(try await c.request(.list(archived: false, limit: 10, cursor: nil)))
        rekeys = await house.rekeysReceived
        XCTAssertEqual(rekeys, 1)
        // And it carries on, with the clock restarted.
        try await drain(try await c.request(.list(archived: false, limit: 10, cursor: nil)))
        rekeys = await house.rekeysReceived
        XCTAssertEqual(rekeys, 1, "not again until another ten minutes")
        let seen = await house.received.count
        XCTAssertEqual(seen, 3)
    }

    func testThePhoneRekeysAfterTheFrameCountToo() async throws {
        try requireMlKem()
        let house = answering()
        let c = try await connection(house)
        await c.setRekeyFrames(3)
        for _ in 0..<8 { try await drain(try await c.request(.list(archived: false, limit: 10, cursor: nil))) }
        let rekeys = await house.rekeysReceived
        XCTAssertGreaterThanOrEqual(rekeys, 2)
        let received = await house.received.count
        XCTAssertEqual(received, 8, "every request read under the right key")
    }

    func testAHouseRekeyIsAcceptedAndTrafficContinues() async throws {
        try requireMlKem()
        let house = answering()
        let c = try await connection(house)
        try await drain(try await c.request(.list(archived: false, limit: 10, cursor: nil)))
        await house.sendHouseRekey()
        // The answer to the next request is under the house's NEW key.
        try await drain(try await c.request(.list(archived: false, limit: 10, cursor: nil)))
        await house.sendHouseRekey()
        try await drain(try await c.request(.list(archived: false, limit: 10, cursor: nil)))
        let open = await c.isOpen
        XCTAssertTrue(open)
        let read = await c.rekeysReceived
        XCTAssertEqual(read, 2)
    }

    func testAHouseRekeyOnClassicDAC1IsAProtocolError() async throws {
        let house = FakeAwayHouse()
        let c = try await connection(house, preface: .classic)
        await house.sendRaw(try AwayWire.message(.houseRekey, req: 0))
        for _ in 0..<50 {
            if await c.closed != nil { break }
            try await Task.sleep(for: .milliseconds(20))
        }
        let closed = await c.closed
        XCTAssertEqual(closed, .protocolError("unknown message kind"))
    }

    func testMalformedHouseRekeysAreRefused() throws {
        XCTAssertThrowsError(try AwayWire.houseMessage(try AwayWire.message(.houseRekey, req: 1), hybrid: true))
        XCTAssertThrowsError(try AwayWire.houseMessage(try AwayWire.message(.houseRekey, req: 0, body: Data([1])), hybrid: true))
        XCTAssertThrowsError(try AwayWire.houseMessage(try AwayWire.message(.houseRekey, req: 0, more: true), hybrid: true))
        XCTAssertEqual(try AwayWire.houseMessage(try AwayWire.message(.houseRekey, req: 0), hybrid: true).kind, .houseRekey)
    }

    // MARK: the preface choice (the session)

    private func session(_ house: FakeAwayHouse, pinned: Bool, handshakes: Counter = Counter(),
                         timeout: Double = 5) async -> (AwaySession, FakeAwayTransport) {
        let transport = FakeAwayTransport(house: house)
        let enrolment = await fakeEnrolment(house: house)
        let s = AwaySession(enrolment: enrolment, transport: transport, version: "1.6.0", handshakeTimeout: timeout,
                            pin: { pinned ? AwayPqPin(speaks: true) : nil },
                            hybridCompleted: { handshakes.bump() })
        return (s, transport)
    }

    final class Counter: @unchecked Sendable {
        private let lock = NSLock()
        private var n = 0
        func bump() { lock.lock(); n += 1; lock.unlock() }
        var count: Int { lock.lock(); defer { lock.unlock() }; return n }
    }

    func testNotPinnedTriesDAC2FirstAndKeepsIt() async throws {
        try requireMlKem()
        let house = FakeAwayHouse()
        let done = Counter()
        let (s, transport) = await session(house, pinned: false, handshakes: done)
        let c = try await s.connection()
        let hybrid = await c.isHybrid
        XCTAssertTrue(hybrid)
        XCTAssertEqual(transport.opens, 1)
        XCTAssertEqual(done.count, 1, "the completed DAC2 handshake is reported, for the pin")
    }

    func testNotPinnedFallsBackToDAC1OnlyWhenTheStreamClosedBeforeMessage2() async throws {
        try requireMlKem()
        let house = FakeAwayHouse()
        await house.setDac2(.off)
        let done = Counter()
        let (s, transport) = await session(house, pinned: false, handshakes: done)
        let c = try await s.connection()
        let hybrid = await c.isHybrid
        XCTAssertFalse(hybrid)
        XCTAssertEqual(transport.opens, 2)
        let prefaces = await house.prefaces
        XCTAssertEqual(prefaces, [Data("DAC2".utf8), Data("DAC1".utf8)])
        XCTAssertEqual(done.count, 0)
    }

    func testABadMessage2IsAFailureNotAFallback() async throws {
        try requireMlKem()
        let house = FakeAwayHouse()
        await house.setDac2(.badMessage2)
        let (s, transport) = await session(house, pinned: false)
        do {
            _ = try await s.connection()
            XCTFail("connected")
        } catch let closed as AwayClosed {
            XCTAssertEqual(closed, .protocolError("message 2 refused"))
        }
        XCTAssertEqual(transport.opens, 1)
        let prefaces = await house.prefaces
        XCTAssertEqual(prefaces, [Data("DAC2".utf8)], "no DAC1 was ever said")
    }

    func testATimeoutIsAFailureNotAFallback() async throws {
        try requireMlKem()
        // A house that reads and never answers.
        let (phone, _) = AwayPipeEnd.pair()
        let transport = SingleStreamTransport(phone)
        let enrolment = await fakeEnrolment(house: FakeAwayHouse())
        let s = AwaySession(enrolment: enrolment, transport: transport, version: "1.6.0", handshakeTimeout: 0.1)
        do {
            _ = try await s.connection()
            XCTFail("connected")
        } catch let closed as AwayClosed {
            XCTAssertEqual(closed, .timedOut)
        }
        XCTAssertEqual(transport.opens, 1)
    }

    func testPinnedSaysDAC2OnlyAndNeverDAC1() async throws {
        try requireMlKem()
        // Even a house that closes on DAC2 (an old one, or someone cutting
        // the stream) is never answered with DAC1.
        let house = FakeAwayHouse()
        await house.setDac2(.off)
        let (s, transport) = await session(house, pinned: true)
        do {
            _ = try await s.connection()
            XCTFail("connected")
        } catch let closed as AwayClosed {
            XCTAssertEqual(closed, .dac2Unanswered)
        }
        XCTAssertEqual(transport.opens, 1)
        let prefaces = await house.prefaces
        XCTAssertEqual(prefaces, [Data("DAC2".utf8)])
        XCTAssertEqual(AwayStrings.line(for: .dac2Unanswered), AwayStrings.houseNeedsUpdate)
    }

    func testPinnedConnectsWithDAC2WhenTheHouseSpeaksIt() async throws {
        try requireMlKem()
        let house = FakeAwayHouse()
        let (s, _) = await session(house, pinned: true)
        let c = try await s.connection()
        let hybrid = await c.isHybrid
        XCTAssertTrue(hybrid)
    }

    func testTheOpenedCallbackSaysWhichKind() async throws {
        try requireMlKem()
        let house = FakeAwayHouse()
        let said = Said()
        let transport = FakeAwayTransport(house: house)
        let s = AwaySession(enrolment: await fakeEnrolment(house: house), transport: transport, version: "1.6.0",
                            opened: { said.add($0) })
        _ = try await s.connection()
        XCTAssertEqual(said.values, [true])
    }

    final class Said: @unchecked Sendable {
        private let lock = NSLock()
        private var v: [Bool] = []
        func add(_ b: Bool) { lock.lock(); v.append(b); lock.unlock() }
        var values: [Bool] { lock.lock(); defer { lock.unlock() }; return v }
    }

    // MARK: the pin in the key store

    private func enrolment(server: String = "http://192.168.1.20:6369") -> AwayEnrolment {
        AwayEnrolment(server: server, torAuthPrivate: NoiseKeyPair.generate().privateKey,
                      noisePrivate: NoiseKeyPair.generate().privateKey,
                      onion: String(repeating: "a", count: 56) + ".onion", port: 80,
                      houseNoisePublic: NoiseKeyPair.generate().publicKey, proto: 1)
    }

    private let commitment = Data(SHA256.hash(data: Data("a".utf8))).base64EncodedString()
    private let otherCommitment = Data(SHA256.hash(data: Data("b".utf8))).base64EncodedString()

    func testThePinIsStickyAndResetsOnlyWhenEnrollingAgain() {
        let store = AwayKeyStore()
        let e = enrolment()
        XCTAssertNil(store.pqPin(for: e.server))
        XCTAssertNil(store.pinSeen(commitment: commitment, server: e.server), "nothing to pin to yet")
        XCTAssertNil(store.pqPin(for: e.server))
        XCTAssertTrue(store.keep(e))
        XCTAssertNil(store.pinSeen(commitment: commitment, server: e.server))
        XCTAssertEqual(store.pqPin(for: e.server), AwayPqPin(speaks: true, commitment: commitment))
        // Same again: fine. Another commitment: refused, the first stays.
        XCTAssertNil(store.pinSeen(commitment: commitment, server: e.server))
        XCTAssertEqual(store.pinSeen(commitment: otherCommitment, server: e.server), .commitmentChanged)
        XCTAssertEqual(store.pqPin(for: e.server)?.commitment, commitment)
        // Not for another server.
        XCTAssertNil(store.pqPin(for: "http://192.168.1.99:6369"))
        // Enrolling again at home starts over.
        XCTAssertTrue(store.keep(enrolment()))
        XCTAssertNil(store.pqPin(for: e.server))
        XCTAssertNil(store.pinSeen(commitment: otherCommitment, server: e.server))
        XCTAssertEqual(store.pqPin(for: e.server)?.commitment, otherCommitment)
        // A wipe takes it.
        store.wipe()
        XCTAssertNil(store.pqPin(for: e.server))
    }

    func testAPinTheKeychainWouldNotDeleteDoesNotSurviveANewEnrolment() {
        final class KeepsPins: KeychainItems, @unchecked Sendable {
            let inner = InMemoryKeychain()
            func set(_ secret: Data, account: String) throws { try inner.set(secret, account: account) }
            func get(account: String) throws -> Data? { try inner.get(account: account) }
            func remove(account: String) throws {
                if account == AwayKeyStore.pinAccount { throw TokenVaultError.keychain(errSecInteractionNotAllowed) }
                try inner.remove(account: account)
            }
        }
        let store = AwayKeyStore(items: KeepsPins())
        let old = enrolment()
        store.keep(old)
        store.pinSeen(commitment: commitment, server: old.server)
        XCTAssertNotNil(store.pqPin(for: old.server))
        store.keep(enrolment())
        XCTAssertNil(store.pqPin(for: old.server), "a stale pin is not read for the new keys")
        XCTAssertNil(store.pinSeen(commitment: otherCommitment, server: old.server), "first sight again")
        XCTAssertEqual(store.pqPin(for: old.server)?.commitment, otherCommitment)
    }

    func testACompletedHandshakePinsWithoutACommitmentAndTheDocumentAddsIt() {
        let store = AwayKeyStore()
        let e = enrolment()
        store.keep(e)
        store.pinHandshake(server: e.server)
        XCTAssertEqual(store.pqPin(for: e.server), AwayPqPin(speaks: true, commitment: nil))
        XCTAssertNil(store.pinSeen(commitment: commitment, server: e.server))
        XCTAssertEqual(store.pqPin(for: e.server), AwayPqPin(speaks: true, commitment: commitment))
        store.pinHandshake(server: e.server)
        XCTAssertEqual(store.pqPin(for: e.server)?.commitment, commitment, "a handshake never changes it")
    }

    func testAnOldEnrolmentWithoutAPinStillReads() throws {
        // The pin lives in its own item, so the enrolment's own encoding is unchanged.
        let store = AwayKeyStore()
        let e = enrolment()
        store.keep(e)
        XCTAssertEqual(store.enrolment(for: e.server), e)
    }

    // MARK: signed documents v2

    private let me = "ios-test"
    private let onion = "c6vzbdqxcihykkhnkk4j4b4dvdi6er3btvzs67gmazudt2qffoqe2pyd.onion"

    private func doc(kind: String = "away_status", pq: Bool = true, commitment: String? = nil) -> [String: Any] {
        var d: [String: Any] = [
            "kind": kind, "device_id": me,
            "noise_pub": "Xkd9vEZp826JObbGQ0pnOlktvQmleNpOI-GLTowSOAE",
            "tor_auth_pub": "2JUFSN2KIRKR47T63WC3KWCFEFOVC3WIYBP3LFQ4RNXOYDP4CF5A",
            "onion": onion, "port": 80, "house_noise_pub": "V7ZAMRhIupZf55DWZryuzRUue1CKNbV-e6zK7nWOufA",
            "proto": pq ? 2 : 1, "issued_at": 1_764_470_400, "challenge": "c1",
        ]
        if pq {
            d["pq"] = 1
            d["pq_id_commitment"] = commitment ?? self.commitment
        }
        return d
    }

    private func verify(_ envelope: [String: Any], kind: String = "away_status", pin: AwayPqPin? = nil) throws -> AwaySigned.Doc {
        let context = kind == "away_status" ? AwaySigned.statusContext : AwaySigned.enrollContext
        return try AwaySigned.verify(envelope, context: context, kind: kind,
                                     pinned: AwayTestIdentity.publicKey, challenge: "c1", pin: pin)
    }

    private func signed(_ doc: [String: Any], context: String) -> [String: Any] {
        AwayTestIdentity.envelope(context: context, doc: doc)
    }

    func testAV2DocumentVerifiesUnderTheV2ContextForBothRoutes() throws {
        let status = try verify(signed(doc(), context: "domovoi-away-status-v2"))
        XCTAssertEqual(status.pqCommitment, commitment)
        let enrol = try verify(signed(doc(kind: "away_enroll"), context: "domovoi-away-enroll-v2"), kind: "away_enroll")
        XCTAssertEqual(enrol.pqCommitment, commitment)
        // A v1 document still verifies, with no commitment.
        let v1 = try verify(signed(doc(pq: false), context: AwaySigned.statusContext))
        XCTAssertNil(v1.pqCommitment)
    }

    func testTheHousesOwnPythonV2DocumentVerifies() throws {
        // Written by domovoi/server_identity.py's away_doc and away_message
        // with the shared TEST seed (same bytes the house signs).
        let doc: [String: Any] = [
            "kind": "away_status", "device_id": "ios-test",
            "noise_pub": "Xkd9vEZp826JObbGQ0pnOlktvQmleNpOI-GLTowSOAE",
            "tor_auth_pub": "2JUFSN2KIRKR47T63WC3KWCFEFOVC3WIYBP3LFQ4RNXOYDP4CF5A",
            "onion": onion, "port": 80,
            "house_noise_pub": "V7ZAMRhIupZf55DWZryuzRUue1CKNbV-e6zK7nWOufA", "proto": 2,
            "issued_at": 1_764_470_400, "challenge": "test-challenge", "pq": 1,
            "pq_id_commitment": "zUiVgrWRmnv2NbdqBpbiFcpb6Df0yL5ihYJPDXD4NAY=",
        ]
        let envelope: [String: Any] = [
            "algorithm": "ed25519", "public_key": AwayTestIdentity.publicKey.base64EncodedString(), "doc": doc,
            "signature": "ptNUwE+4Z64KZx+uOqM4HJFxZvZHw9EV3SyJ01lIhiouGaz3XC6SgpHKFXvFuzwCkrDNRykvHBZwsi/+17TfAw==",
        ]
        let checked = try AwaySigned.verify(envelope, context: AwaySigned.statusContext, kind: AwaySigned.statusKind,
                                            pinned: AwayTestIdentity.publicKey, challenge: "test-challenge")
        XCTAssertEqual(checked.pqCommitment, "zUiVgrWRmnv2NbdqBpbiFcpb6Df0yL5ihYJPDXD4NAY=")
    }

    func testAV2DocumentWithAFieldStrippedIsRefused() {
        for strip in [["pq"], ["pq_id_commitment"], ["pq", "pq_id_commitment"]] {
            var d = doc()
            for k in strip { d.removeValue(forKey: k) }
            // The signature was made over the whole v2 document: whichever
            // context the stripped one is read under, it doesn't hold.
            for context in ["domovoi-away-status-v2", AwaySigned.statusContext] {
                let envelope = AwayTestIdentity.envelope(context: context, doc: doc())
                var stripped = envelope
                stripped["doc"] = d
                XCTAssertThrowsError(try verify(stripped), "\(strip) under \(context)") { error in
                    XCTAssertEqual(error as? AwaySigned.Failure, .signature)
                }
            }
        }
    }

    func testADocumentSignedUnderTheWrongContextIsRefused() {
        // v2 fields signed under v1.
        XCTAssertThrowsError(try verify(signed(doc(), context: AwaySigned.statusContext))) {
            XCTAssertEqual($0 as? AwaySigned.Failure, .signature)
        }
        // A v1 document signed under v2.
        XCTAssertThrowsError(try verify(signed(doc(pq: false), context: "domovoi-away-status-v2"))) {
            XCTAssertEqual($0 as? AwaySigned.Failure, .signature)
        }
        // A status document under the enrolment's v2 context, and the reverse.
        XCTAssertThrowsError(try verify(signed(doc(), context: "domovoi-away-enroll-v2"))) {
            XCTAssertEqual($0 as? AwaySigned.Failure, .signature)
        }
        XCTAssertThrowsError(try verify(signed(doc(kind: "away_enroll"), context: "domovoi-away-status-v2"), kind: "away_enroll")) {
            XCTAssertEqual($0 as? AwaySigned.Failure, .signature)
        }
    }

    func testAV2DocumentMustSayProto2AndAV1DocumentProto1() throws {
        var d = doc()
        d["proto"] = 1
        XCTAssertThrowsError(try verify(signed(d, context: "domovoi-away-status-v2"))) {
            XCTAssertEqual($0 as? AwaySigned.Failure, .badValue)
        }
        XCTAssertEqual(try verify(signed(doc(), context: "domovoi-away-status-v2")).proto, 2)
        XCTAssertEqual(try verify(signed(doc(pq: false), context: AwaySigned.statusContext)).proto, 1)
    }

    func testAHybridConnectionOlderThanADayIsClosedAndDialledAgain() async throws {
        try requireMlKem()
        let house = answering()
        let dial = Dial()
        let transport = FakeAwayTransport(house: house)
        let s = AwaySession(enrolment: await fakeEnrolment(house: house), transport: transport, version: "1.6.0",
                            clock: dial.clock)
        let first = try await s.connection()
        let same = try await s.connection()
        XCTAssertTrue(first === same)
        dial.advance(AwayWire.hybridMaxAgeSeconds + 1)
        let second = try await s.connection()
        XCTAssertFalse(first === second)
        let closed = await first.closed
        XCTAssertEqual(closed, .closedHere)
        XCTAssertEqual(transport.opens, 2)
        let hybrid = await second.isHybrid
        XCTAssertTrue(hybrid)
    }

    func testMessage2HasOneExactSize() {
        XCTAssertEqual(AwayWire.hybridMessage2Size, 1142)
    }

    func testABadlyShapedV2DocumentIsRefused() {
        var d = doc()
        d["pq"] = 2
        XCTAssertThrowsError(try verify(signed(d, context: "domovoi-away-status-v2"))) {
            XCTAssertEqual($0 as? AwaySigned.Failure, .pqShape)
        }
        d = doc(commitment: "not base64!")
        XCTAssertThrowsError(try verify(signed(d, context: "domovoi-away-status-v2"))) {
            XCTAssertEqual($0 as? AwaySigned.Failure, .pqShape)
        }
        d = doc(commitment: Data(count: 31).base64EncodedString())
        XCTAssertThrowsError(try verify(signed(d, context: "domovoi-away-status-v2"))) {
            XCTAssertEqual($0 as? AwaySigned.Failure, .pqShape)
        }
        // A boolean isn't a number: the canonical JSON refuses it outright.
        d = doc()
        d["pq"] = true
        let envelope: [String: Any] = ["algorithm": "ed25519", "doc": d, "signature": Data(count: 64).base64EncodedString()]
        XCTAssertThrowsError(try verify(envelope)) {
            XCTAssertEqual($0 as? AwaySigned.Failure, .shape)
        }
    }

    func testAPinnedHouseNeverAcceptsAV1DocumentAgainOrAnotherCommitment() throws {
        let pin = AwayPqPin(speaks: true, commitment: commitment)
        XCTAssertThrowsError(try verify(signed(doc(pq: false), context: AwaySigned.statusContext), pin: pin)) {
            XCTAssertEqual($0 as? AwaySigned.Failure, .downgrade)
        }
        XCTAssertThrowsError(try verify(signed(doc(commitment: otherCommitment), context: "domovoi-away-status-v2"),
                                        pin: pin)) {
            XCTAssertEqual($0 as? AwaySigned.Failure, .commitmentChanged)
        }
        XCTAssertNoThrow(try verify(signed(doc(), context: "domovoi-away-status-v2"), pin: pin))
        // A pin from a completed handshake alone holds no commitment: any is the first sight.
        XCTAssertNoThrow(try verify(signed(doc(commitment: otherCommitment), context: "domovoi-away-status-v2"),
                                    pin: AwayPqPin(speaks: true, commitment: nil)))
        // Not pinned: v1 is fine.
        XCTAssertNoThrow(try verify(signed(doc(pq: false), context: AwaySigned.statusContext), pin: AwayPqPin()))
    }

    func testTheEnrolApiReportsTheStatusRefusalAndTheCommitment() async throws {
        let pin = AwayPqPin(speaks: true, commitment: commitment)
        let body: (Bool) -> Data = { v1 in
            let signedDoc = self.doc(pq: !v1)
            let envelope = AwayTestIdentity.envelope(
                context: v1 ? AwaySigned.statusContext : "domovoi-away-status-v2", doc: signedDoc)
            return try! JSONSerialization.data(withJSONObject: [
                "house": "on", "enrolled": true, "state": "ready", "signed": envelope,
            ])
        }
        let mine = AwayEnrolment(server: "http://192.168.1.20:6369", torAuthPrivate: Data(repeating: 7, count: 32),
                                 noisePrivate: Data(repeating: 9, count: 32), onion: onion, port: 80,
                                 houseNoisePublic: Data(repeating: 1, count: 32), proto: 1)
        let echo = StatusEcho()
        let api = AwayEnrolApi(deviceID: { "ios-test" }, identity: { AwayTestIdentity.publicKey },
                               challenge: { "c1" }, call: { _, _, _, _ throws(DomovoiError) in echo.body })
        echo.body = body(false)
        let good = try await api.status(mine: mine, pin: pin)
        XCTAssertEqual(good.pqCommitment, commitment)
        XCTAssertNil(good.pqRefusal)
        echo.body = body(true)
        let old = try await api.status(mine: mine, pin: pin)
        XCTAssertEqual(old.pqRefusal, .downgrade)
        XCTAssertNil(old.pqCommitment)
        XCTAssertEqual(old.keys, .notChecked("pq_downgrade"), "never a pass")
        let unpinned = try await api.status(mine: mine, pin: nil)
        XCTAssertNil(unpinned.pqRefusal)
    }

    func testEnrollingWithAV2AnswerReturnsTheCommitmentAndAV2AnswerSignedAsV1IsRefused() async throws {
        let house = AwayKeyCodec.base64url(NoiseKeyPair.generate().publicKey)
        let base = try JSONSerialization.data(withJSONObject: doc(kind: "away_enroll"))
        let onion = self.onion
        func api(context: String) -> AwayEnrolApi {
            AwayEnrolApi(deviceID: { "ios-test" }, identity: { AwayTestIdentity.publicKey }) { _, _, body, _ throws(DomovoiError) in
                let asked = (body.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] }) ?? [:]
                var d = try! JSONSerialization.jsonObject(with: base) as! [String: Any]
                d["noise_pub"] = asked["noise_pub"]
                d["tor_auth_pub"] = asked["tor_auth_pub"]
                d["challenge"] = asked["challenge"]
                d["house_noise_pub"] = house
                let top: [String: Any] = ["onion": onion, "port": 80, "house_noise_pub": house, "proto": 2,
                                          "state": "ready", "signed": AwayTestIdentity.envelope(context: context, doc: d)]
                return try! JSONSerialization.data(withJSONObject: top)
            }
        }
        let ok = try await api(context: "domovoi-away-enroll-v2").enrollment(server: "http://192.168.1.20:6369")
        XCTAssertEqual(ok.pqCommitment, commitment)
        do {
            _ = try await api(context: AwaySigned.enrollContext).enrollment(server: "http://192.168.1.20:6369")
            XCTFail("kept")
        } catch {
            XCTAssertEqual(error, .unsafe("signature"))
        }
    }

    final class StatusEcho: @unchecked Sendable {
        var body = Data()
    }

    // MARK: the words

    func testThePlaceholderWordingIsMarkedAndTheLabelIsNeverNegative() {
        for line in [AwayStrings.houseNeedsUpdate, AwayStrings.houseKeyChanged, AwayStrings.quantumSafe,
                     AwayStrings.quantumSafeLabel] {
            XCTAssertTrue(line.hasPrefix("[placeholder]"), line)
        }
    }
}

/// A stream whose writes fail (the first message never went).
final class BrokenWriteStream: AwayByteStream {
    func read() async throws -> Data { try await Task.sleep(for: .seconds(60)); return Data() }
    func write(_ data: Data) async throws { throw AwayTransportError.unreachable("broken") }
    func close() async {}
}

/// A transport that hands out one given stream.
final class SingleStreamTransport: AwayTransport, @unchecked Sendable {
    private let stream: any AwayByteStream
    private let lock = NSLock()
    private var _opens = 0
    init(_ stream: any AwayByteStream) { self.stream = stream }
    var available: Bool { true }
    private func count() { lock.lock(); _opens += 1; lock.unlock() }
    var opens: Int { lock.lock(); defer { lock.unlock() }; return _opens }
    func open(_ endpoint: AwayEndpoint, clientAuth: AwayClientAuthKey) async throws -> any AwayByteStream {
        count()
        return stream
    }
    func stop() async {}
}
