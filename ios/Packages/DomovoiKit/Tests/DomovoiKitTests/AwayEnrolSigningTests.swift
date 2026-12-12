import CryptoKit
import XCTest
@testable import DomovoiKit

// Away chat's signed enrolment and status (R7-TOR-1, AWAY-ENROLL-SIGNING):
// the shared vector, the enrolment's checks, the status's impostor check and
// the wipe counter.

private let home = "http://192.168.1.20:6369"
private let me = "ios-1"

/// A scripted house: each call is answered by `respond`, which sees the
/// request (so a forged answer can echo or twist its challenge and keys).
private final class Scripted: @unchecked Sendable {
    typealias Respond = @Sendable (_ m: String, _ p: String, _ body: [String: Any]) throws(DomovoiError) -> Data
    private let lock = NSLock()
    private var _seen: [String] = []
    var respond: Respond

    init(_ respond: @escaping Respond) { self.respond = respond }

    var seen: [String] { lock.lock(); defer { lock.unlock() }; return _seen }

    func call(_ m: String, _ p: String, _ b: Data?) throws(DomovoiError) -> Data {
        lock.lock()
        _seen.append("\(m) \(AwaySigningHouse.query(p).path)")
        let respond = self.respond
        lock.unlock()
        let body = b.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] } ?? [:]
        return try respond(m, p, body)
    }

    func api(identity: Data? = AwayTestIdentity.publicKey) -> AwayEnrolApi {
        AwayEnrolApi(deviceID: { me }, identity: { identity }) { m, p, b, _ throws(DomovoiError) in
            try self.call(m, p, b)
        }
    }
}

private let onion = String(repeating: "b", count: 56) + ".onion"
private let houseKey = AwayKeyCodec.base64url(NoiseKeyPair.generate().publicKey)

/// An enrolment answer to `body`: the doc echoes what was sent, then
/// `doc` and `top` may twist it; signed by `key`.
private func answer(to body: [String: Any], device: String = me,
                    key: Data? = nil, envelopeKey: Data? = nil,
                    signed: Bool = true, issuedAt: Int = Int(Date().timeIntervalSince1970),
                    doc twistDoc: (inout [String: Any]) -> Void = { _ in },
                    top twistTop: (inout [String: Any]) -> Void = { _ in }) -> Data {
    var doc: [String: Any] = [
        "kind": "away_enroll", "device_id": device,
        "noise_pub": body["noise_pub"] as? String ?? "", "tor_auth_pub": body["tor_auth_pub"] as? String ?? "",
        "onion": onion, "port": 80, "house_noise_pub": houseKey, "proto": 1, "issued_at": issuedAt,
    ]
    if let c = body["challenge"] as? String { doc["challenge"] = c }
    twistDoc(&doc)
    var top: [String: Any] = ["onion": onion, "port": 80, "house_noise_pub": houseKey, "proto": 1,
                              "state": "ready", "seconds_left": NSNull()]
    twistTop(&top)
    if signed {
        let signer = key.map { try! Curve25519.Signing.PrivateKey(rawRepresentation: $0) } ?? AwayTestIdentity.key
        top["signed"] = AwayTestIdentity.envelope(context: AwaySigned.enrollContext, doc: doc, key: signer,
                                                  envelopeKey: envelopeKey)
    }
    return try! JSONSerialization.data(withJSONObject: top)
}

private func refusal(_ status: Int, _ code: String) -> DomovoiError {
    .refused(ApiFailure(status: status, message: "HTTP \(status)", body: #"{"detail":"x","code":"\#(code)"}"#))
}

// MARK: - the shared vector and canonical JSON

final class AwaySignedVectorTests: XCTestCase {

    private func vector() throws -> [String: Any] {
        let url = try XCTUnwrap(Bundle.module.url(forResource: "away_enroll_vector", withExtension: "json",
                                                  subdirectory: "Fixtures"))
        return try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any])
    }

    func testTheVectorsBytesAndSignatureMatch() throws {
        let v = try vector()
        let seed = AwayHex.data(try XCTUnwrap(v["seed_hex"] as? String))
        let pub = try XCTUnwrap(Data(base64Encoded: try XCTUnwrap(v["public_key"] as? String)))
        XCTAssertEqual(try Curve25519.Signing.PrivateKey(rawRepresentation: seed).publicKey.rawRepresentation, pub)
        XCTAssertEqual(pub, AwayTestIdentity.publicKey, "the fake house signs with the vector's test seed")

        // Enrolment: the exact bytes, and the signature over them.
        let doc = try XCTUnwrap(v["doc"] as? [String: Any])
        XCTAssertEqual(v["context"] as? String, AwaySigned.enrollContext)
        let bytes = try XCTUnwrap(AwaySigned.message(context: AwaySigned.enrollContext, doc: doc))
        XCTAssertEqual(AwayHex.string(bytes), v["signed_bytes_hex"] as? String)
        let sig = try XCTUnwrap(Data(base64Encoded: try XCTUnwrap(v["signature"] as? String)))
        XCTAssertTrue(Ed25519Verify.verify(publicKey: pub, message: bytes, signature: sig))

        // The enrolment vector carries no challenge, and a document without
        // the one this phone sent is refused (binding change 1).
        let envelope: [String: Any] = ["algorithm": "ed25519", "public_key": v["public_key"]!, "doc": doc,
                                       "signature": v["signature"]!]
        XCTAssertThrowsError(try AwaySigned.verify(envelope, context: AwaySigned.enrollContext,
                                                   kind: AwaySigned.enrollKind, pinned: pub, challenge: "abc")) {
            XCTAssertEqual($0 as? AwaySigned.Failure, .challenge)
        }

        // Status, with its challenge.
        let status = try XCTUnwrap(v["status"] as? [String: Any])
        let sdoc = try XCTUnwrap(status["doc"] as? [String: Any])
        XCTAssertEqual(status["context"] as? String, AwaySigned.statusContext)
        let sbytes = try XCTUnwrap(AwaySigned.message(context: AwaySigned.statusContext, doc: sdoc))
        XCTAssertEqual(AwayHex.string(sbytes), status["signed_bytes_hex"] as? String)
        let senvelope: [String: Any] = ["algorithm": "ed25519", "public_key": v["public_key"]!, "doc": sdoc,
                                        "signature": status["signature"]!]
        let checked = try AwaySigned.verify(senvelope, context: AwaySigned.statusContext, kind: AwaySigned.statusKind,
                                            pinned: pub, challenge: "0123456789abcdef0123456789abcdef")
        XCTAssertEqual(checked.deviceID, "android-1a2b3c")
        XCTAssertEqual(checked.port, 80)
        XCTAssertEqual(checked.issuedAt, 1_764_470_400)
        XCTAssertEqual(checked.torAuthPub, "2JUFSN2KIRKR47T63WC3KWCFEFOVC3WIYBP3LFQ4RNXOYDP4CF5A")
        // The status signature is not an enrolment one: the context differs.
        XCTAssertThrowsError(try AwaySigned.verify(senvelope, context: AwaySigned.enrollContext,
                                                   kind: AwaySigned.statusKind, pinned: pub,
                                                   challenge: "0123456789abcdef0123456789abcdef"))
    }

    func testCanonicalJSONIsPythonsSortedCompactUTF8() throws {
        let doc: [String: Any] = ["b": "é/\"\\\n\u{01}", "a": 80, "c": -1, "ä": "x"]
        let text = String(decoding: try XCTUnwrap(AwaySigned.canonicalJSON(doc)), as: UTF8.self)
        XCTAssertEqual(text, #"{"a":80,"b":"é/\"\\\n\u0001","c":-1,"ä":"x"}"#)
        XCTAssertNil(AwaySigned.canonicalJSON(["a": true]), "a boolean is refused, not written as 1")
        XCTAssertNil(AwaySigned.canonicalJSON(["a": 1.5]), "a fraction is refused")
        XCTAssertNil(AwaySigned.canonicalJSON(["a": NSNull()]))
        XCTAssertNil(AwaySigned.canonicalJSON(["a": ["b": 1]]), "the documents are flat")
        // What JSONSerialization hands over from the wire round-trips.
        let parsed = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(#"{"port":80,"s":"a/b"}"#.utf8)) as? [String: Any])
        XCTAssertEqual(AwaySigned.canonicalJSON(parsed).map { String(decoding: $0, as: UTF8.self) }, #"{"port":80,"s":"a/b"}"#)
    }
}

// MARK: - the enrolment's checks

final class AwayEnrolSigningTests: XCTestCase {

    private func enrol(_ house: Scripted, identity: Data? = AwayTestIdentity.publicKey) async -> Result<AwayEnrolled, AwayEnrolRefusal> {
        do {
            return .success(try await house.api(identity: identity).enrollment(server: home))
        } catch {
            return .failure(error)
        }
    }

    func testASignedAnswerOverOurKeysIsKeptWithTheSignedValues() async throws {
        let sentBody = LockedBox<[String: Any]>([:])
        let house = Scripted { _, _, body in
            sentBody.set(body)
            return answer(to: body)
        }
        let e = try await enrol(house).get().enrolment
        XCTAssertEqual(e.onion, onion)
        XCTAssertEqual(e.port, 80)
        XCTAssertEqual(AwayKeyCodec.base64url(e.houseNoisePublic), houseKey)
        let body = sentBody.get()
        let challenge = try XCTUnwrap(body["challenge"] as? String)
        XCTAssertTrue(ServerIdentityChallengeShape.ok(challenge), "the health challenge's alphabet")
        XCTAssertEqual(house.seen, ["POST /api/away/enroll"])
    }

    func testEveryEnrolmentSendsAFreshChallenge() async throws {
        let seen = LockedBox<[String]>([])
        let house = Scripted { _, _, body in
            seen.set(seen.get() + [body["challenge"] as? String ?? ""])
            return answer(to: body)
        }
        _ = try await enrol(house).get()
        _ = try await enrol(house).get()
        XCTAssertEqual(Set(seen.get()).count, 2)
    }

    func testAnotherKeysSignatureIsRefused() async {
        let otherKey = Curve25519.Signing.PrivateKey()
        let other = otherKey.rawRepresentation
        // Its envelope names the key that really signed it: still refused,
        // because only the PINNED key counts.
        let honestEnvelope = Scripted { _, _, body in answer(to: body, key: other) }
        let r1 = await enrol(honestEnvelope)
        XCTAssertEqual(r1.failure, .unsafe("signature"))
        // Its envelope lies and names the pinned key: refused the same.
        let lyingEnvelope = Scripted { _, _, body in answer(to: body, key: other, envelopeKey: AwayTestIdentity.publicKey) }
        let r2 = await enrol(lyingEnvelope)
        XCTAssertEqual(r2.failure, .unsafe("signature"))
        XCTAssertFalse(honestEnvelope.seen.contains("DELETE /api/away/enroll"), "no evidence of anything at the house")
    }

    func testTheEnvelopesOwnKeyIsNeverUsedToVerify() async throws {
        // A phone that pinned the attacker's key would accept; this one
        // pinned the house's, and the envelope carrying the attacker's key
        // (which its own signature matches) changes nothing.
        let attackerKey = Curve25519.Signing.PrivateKey()
        let attacker = attackerKey.rawRepresentation
        let house = Scripted { _, _, body in answer(to: body, key: attacker) }
        let r3 = await enrol(house)
        XCTAssertEqual(r3.failure, .unsafe("signature"))
        // The same answer verifies only with the key it was signed by, when
        // that one is pinned.
        _ = try await enrol(house, identity: attackerKey.publicKey.rawRepresentation).get()
    }

    func testNoPinNoEnrolment() async {
        let house = Scripted { _, _, body in answer(to: body) }
        let r4 = await enrol(house, identity: nil)
        XCTAssertEqual(r4.failure, .unsafe("no_pin"))
    }

    func testAMissingOrWrongChallengeIsRefused() async {
        let missing = Scripted { _, _, body in answer(to: body, doc: { $0["challenge"] = nil }) }
        let r5 = await enrol(missing)
        XCTAssertEqual(r5.failure, .unsafe("challenge"))
        let wrong = Scripted { _, _, body in answer(to: body, doc: { $0["challenge"] = "0123456789abcdef0123456789abcdef" }) }
        let r6 = await enrol(wrong)
        XCTAssertEqual(r6.failure, .unsafe("challenge"))
    }

    func testAnUnsignedAnswerIsRefused() async {
        let house = Scripted { _, _, body in answer(to: body, signed: false) }
        let r7 = await enrol(house)
        XCTAssertEqual(r7.failure, .unsafe("unsigned"))
        XCTAssertEqual(AwayEnrolRefusal.unsafe("unsigned").line, "Away chat couldn't be set up safely. Try again at home.")
    }

    func testTheWrongKindIsRefused() async {
        let house = Scripted { _, _, body in answer(to: body, doc: { $0["kind"] = "away_status" }) }
        let r8 = await enrol(house)
        XCTAssertEqual(r8.failure, .unsafe("kind"))
    }

    func testEchoedKeysThatArentOursAreRefusedAndDropped() async {
        let swapped = Scripted { m, _, body throws(DomovoiError) in
            if m == "DELETE" { return Data(#"{"ok":true}"#.utf8) }
            return answer(to: body, doc: { $0["noise_pub"] = AwayKeyCodec.base64url(NoiseKeyPair.generate().publicKey) })
        }
        let r9 = await enrol(swapped)
        XCTAssertEqual(r9.failure, .notOurKeys("keys_not_ours"))
        XCTAssertEqual(swapped.seen, ["POST /api/away/enroll", "DELETE /api/away/enroll"])

        let torSwapped = Scripted { m, _, body throws(DomovoiError) in
            if m == "DELETE" { return Data(#"{"ok":true}"#.utf8) }
            return answer(to: body, doc: { $0["tor_auth_pub"] = AwayKeyCodec.base32(NoiseKeyPair.generate().publicKey) })
        }
        let r10 = await enrol(torSwapped)
        XCTAssertEqual(r10.failure, .notOurKeys("keys_not_ours"))
        XCTAssertEqual(torSwapped.seen.last, "DELETE /api/away/enroll")

        let otherDevice = Scripted { m, _, body throws(DomovoiError) in
            if m == "DELETE" { return Data(#"{"ok":true}"#.utf8) }
            return answer(to: body, device: "ios-someone-else")
        }
        let r11 = await enrol(otherDevice)
        XCTAssertEqual(r11.failure, .notOurKeys("keys_not_ours"))
        XCTAssertEqual(otherDevice.seen.last, "DELETE /api/away/enroll")
    }

    func testATopLevelThatDisagreesWithTheSignedDocIsRefused() async {
        let twists: [@Sendable (inout [String: Any]) -> Void] = [
            { $0["onion"] = String(repeating: "c", count: 56) + ".onion" },
            { $0["port"] = 443 },
            { $0["house_noise_pub"] = AwayKeyCodec.base64url(NoiseKeyPair.generate().publicKey) },
            { $0["proto"] = 2 },
        ]
        for twist in twists {
            let house = Scripted { _, _, body in answer(to: body, top: twist) }
            let r12 = await enrol(house)
            XCTAssertEqual(r12.failure, .unsafe("top_level_mismatch"))
            XCTAssertEqual(house.seen, ["POST /api/away/enroll"], "no DELETE: the keys were ours")
        }
    }

    func testAClockFarOffIsOnlyAWarning() async throws {
        let house = Scripted { _, _, body in answer(to: body, issuedAt: 1_000_000_000) }
        _ = try await enrol(house).get()
    }

    func testABusyHouseIsSaidSo() async {
        for error in [refusal(503, "identity_unavailable"), refusal(400, "bad_challenge")] {
            let house = Scripted { _, _, _ throws(DomovoiError) in throw error }
            let r13 = await enrol(house)
            XCTAssertEqual(r13.failure, .houseBusy)
        }
        XCTAssertEqual(AwayEnrolRefusal.houseBusy.line, "Your house is busy. Try again shortly.")
        XCTAssertEqual(AwayEnrolRefusal.of(refusal(400, "bad_key")), .badKey, "bad_key stays its own")
    }
}

// MARK: - the model: nothing kept, the status's impostor check, the wipe counter

@MainActor
final class AwaySignedModelTests: XCTestCase {

    private func model(_ calls: AwayCalls, keys: AwayKeyStore = AwayKeyStore(),
                       house: FakeAwayHouse = FakeAwayHouse()) -> AwayModel {
        awayModel(house, keys: keys, calls: calls).0
    }

    private func enrolAnswer() -> String {
        #"{"onion":"\#(onion)","port":80,"house_noise_pub":"\#(houseKey)","proto":1,"state":"ready"}"#
    }

    func testAnUnsafeAnswerKeepsNothingAndSaysSo() async {
        let calls = AwayCalls()
        calls.house.signs = false
        calls.answer("POST /api/away/enroll", enrolAnswer())
        let keys = AwayKeyStore()
        let m = model(calls, keys: keys)
        await m.turnOn()
        XCTAssertNil(keys.enrolment)
        XCTAssertFalse(m.enrolled)
        XCTAssertEqual(m.line, AwayStrings.setUpUnsafe)
        XCTAssertFalse(m.retryOffered, "only the key echo offers Try again")
        XCTAssertEqual(calls.seen, ["POST /api/away/enroll"])
    }

    func testKeysNotOursAreDroppedAndTryAgainIsOffered() async {
        // The house signs keys that aren't the ones sent.
        let api = AwayEnrolApi(deviceID: { me }, identity: { AwayTestIdentity.publicKey }) { m, _, b, _ throws(DomovoiError) in
            if m == "DELETE" { return Data(#"{"ok":true}"#.utf8) }
            var body = b.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] } ?? [:]
            body["noise_pub"] = AwayKeyCodec.base64url(NoiseKeyPair.generate().publicKey)
            return answer(to: body)
        }
        let keys = AwayKeyStore()
        let m = AwayModel(keys: keys, api: api, transport: FakeAwayTransport(house: FakeAwayHouse()), version: "1.5.0",
                          server: { home })
        await m.turnOn()
        XCTAssertNil(keys.enrolment)
        XCTAssertEqual(m.line, AwayStrings.setUpUnsafe)
        XCTAssertTrue(m.retryOffered)
        XCTAssertEqual(AwayStrings.tryAgain, "Try again")
    }

    func testABusyHouseKeepsNothing() async {
        for code in ["identity_unavailable", "bad_challenge"] {
            let calls = AwayCalls()
            calls.answers["POST /api/away/enroll"] = .failure(refusal(code == "bad_challenge" ? 400 : 503, code))
            let keys = AwayKeyStore()
            let m = model(calls, keys: keys)
            await m.turnOn()
            XCTAssertNil(keys.enrolment)
            XCTAssertEqual(m.line, AwayStrings.houseBusy)
        }
    }

    /// Enrolled through the model, so the fake house holds this phone's keys.
    private func enrolled() async -> (AwayModel, AwayCalls, AwayKeyStore) {
        let calls = AwayCalls()
        calls.answer("POST /api/away/enroll", enrolAnswer())
        let keys = AwayKeyStore()
        let m = model(calls, keys: keys)
        await m.turnOn()
        XCTAssertNotNil(keys.enrolment(for: home))
        return (m, calls, keys)
    }

    func testAStatusSignedOverAnImpostorsKeysDropsThemAndSetsUpAgain() async throws {
        let (m, calls, keys) = await enrolled()
        let before = try XCTUnwrap(keys.enrolment)
        calls.answer("GET /api/away/status", #"{"house":"on","enrolled":true,"state":"ready","seconds_left":null}"#)
        calls.house.holdsImpostor(deviceID: me)
        await m.checkAtHome(force: true)
        XCTAssertEqual(Array(calls.seen.suffix(3)), ["GET /api/away/status", "DELETE /api/away/enroll", "POST /api/away/enroll"])
        let after = try XCTUnwrap(keys.enrolment(for: home), "set up again")
        XCTAssertNotEqual(after.noisePrivate, before.noisePrivate, "new keys")
        XCTAssertEqual(m.line, "Away chat was set up again for this phone.")
        XCTAssertTrue(m.enrolled)

        // The house now holds the new keys: the next status passes.
        await m.checkAtHome(force: true)
        XCTAssertEqual(m.status?.keys, .ours)
        XCTAssertEqual(calls.seen.last, "GET /api/away/status")
    }

    /// The impostor's keys are dropped like every other parting: over the
    /// scoped call, only to the house whose status said so, with the parting
    /// timeout (core-0190 #5).
    func testSettingUpAgainDropsTheImpostorOnlyAtThatHouse() async throws {
        let calls = AwayCalls()
        calls.answer("POST /api/away/enroll", enrolAnswer())
        final class Partings: @unchecked Sendable {
            let lock = NSLock()
            var seen: [(String, Double)] = []
        }
        let partings = Partings()
        let api = AwayEnrolApi(deviceID: { me }, identity: { AwayTestIdentity.publicKey }, call: { m, p, b, h throws(DomovoiError) in
            try calls.call(m, p, b, h)
        }, scoped: { m, p, h, server, timeout throws(DomovoiError) in
            partings.lock.withLock { partings.seen.append((server, timeout)) }
            return try calls.call(m, p, nil, h)
        })
        let keys = AwayKeyStore()
        let m = AwayModel(keys: keys, api: api, transport: FakeAwayTransport(house: FakeAwayHouse()), version: "1.5.0",
                          server: { home })
        await m.turnOn()
        XCTAssertNotNil(keys.enrolment(for: home))
        calls.answer("GET /api/away/status", #"{"house":"on","enrolled":true,"state":"ready","seconds_left":null}"#)
        calls.house.holdsImpostor(deviceID: me)
        await m.checkAtHome(force: true)
        XCTAssertEqual(Array(calls.seen.suffix(3)), ["GET /api/away/status", "DELETE /api/away/enroll", "POST /api/away/enroll"])
        XCTAssertEqual(partings.seen.map(\.0), [home])
        XCTAssertEqual(partings.seen.map(\.1), [AwayModel.partingTimeout])
        XCTAssertEqual(m.line, "Away chat was set up again for this phone.")
    }

    func testAnUnsignedStatusIsNotCheckedAndNeverSetsUpAgain() async throws {
        let (m, calls, keys) = await enrolled()
        let before = try XCTUnwrap(keys.enrolment)
        calls.answer("GET /api/away/status", #"{"house":"on","enrolled":true,"state":"ready","seconds_left":null}"#)
        calls.house.signs = false
        await m.checkAtHome(force: true)
        XCTAssertEqual(m.status?.keys, .notChecked("unsigned"))
        XCTAssertEqual(keys.enrolment, before, "kept, not set up again")
        XCTAssertFalse(calls.seen.contains("DELETE /api/away/enroll"))
        XCTAssertEqual(calls.seen.filter { $0 == "POST /api/away/enroll" }.count, 1)

        // Not a pass: the next visit home asks again, without being forced.
        let asked = calls.seen.count
        await m.checkAtHome()
        XCTAssertEqual(calls.seen.count, asked + 1)
        XCTAssertEqual(calls.seen.last, "GET /api/away/status")
    }

    func testAStatusSignedByAnotherKeyIsNotCheckedEither() async throws {
        let (m, calls, keys) = await enrolled()
        let before = try XCTUnwrap(keys.enrolment)
        let doc: [String: Any] = ["kind": "away_status", "device_id": me, "noise_pub": "x", "tor_auth_pub": "y",
                                  "onion": onion, "port": 80, "house_noise_pub": houseKey, "proto": 1, "issued_at": 1]
        let forged = AwayTestIdentity.envelope(context: AwaySigned.statusContext, doc: doc,
                                               key: Curve25519.Signing.PrivateKey())
        let body = try JSONSerialization.data(withJSONObject: ["house": "on", "enrolled": true, "state": "ready",
                                                               "signed": forged])
        calls.answer("GET /api/away/status", String(decoding: body, as: UTF8.self))
        await m.checkAtHome(force: true)
        XCTAssertEqual(m.status?.keys, .notChecked("signature"))
        XCTAssertEqual(keys.enrolment, before)
        XCTAssertFalse(calls.seen.contains("DELETE /api/away/enroll"))
    }

    func testAStatusOverOurKeysIsAPassForThisRun() async {
        let (m, calls, _) = await enrolled()
        calls.answer("GET /api/away/status", #"{"house":"on","enrolled":true,"state":"ready","seconds_left":null}"#)
        // Just enrolled with a signed answer: nothing more to ask unforced.
        let asked = calls.seen.count
        await m.checkAtHome()
        XCTAssertEqual(calls.seen.count, asked)
        await m.checkAtHome(force: true)
        XCTAssertEqual(m.status?.keys, .ours)
        XCTAssertTrue(calls.seen.last?.hasPrefix("GET /api/away/status") == true)
    }

    func testAStartAtHomeWithKeysAsksTheHouse() async throws {
        // Keys kept from an earlier run: the first visit home asks.
        let house = FakeAwayHouse()
        let keys = AwayKeyStore()
        let e = await fakeEnrolment(house: house, server: home)
        keys.keep(e)
        let calls = AwayCalls()
        calls.house.holds(e, deviceID: me)
        calls.answer("GET /api/away/status", #"{"house":"on","enrolled":true,"state":"ready","seconds_left":null}"#)
        let m = model(calls, keys: keys, house: house)
        // A known version: the signed v1 document is decided on the spot (an
        // unknown one is asked again once it arrives).
        m.serverVersion = { "1.6.0" }
        await m.checkAtHome()
        XCTAssertEqual(calls.seen, ["GET /api/away/status"])
        XCTAssertEqual(m.status?.keys, .ours)
        await m.checkAtHome()
        XCTAssertEqual(calls.seen.count, 1, "checked once this run")
    }

    // MARK: the wipe counter (delta item 5)

    func testEveryWipeSignalMovesTheCounter() {
        let keys = AwayKeyStore()
        let start = keys.wipeCount
        keys.wipe(server: home)
        XCTAssertEqual(keys.wipeCount, start + 1, "even with nothing to wipe: an enrolment may be on its way")
        keys.wipe()
        XCTAssertEqual(keys.wipeCount, start + 2)
        keys.activeServerIs(home)
        XCTAssertEqual(keys.wipeCount, start + 2, "the first word on the active server isn't a move")
        keys.activeServerIs(home)
        XCTAssertEqual(keys.wipeCount, start + 2)
        keys.activeServerIs("http://192.168.1.30:6369")
        XCTAssertEqual(keys.wipeCount, start + 3, "a move to another server")
        keys.markLapsed(home)
        XCTAssertEqual(keys.wipeCount, start + 4)
    }

    /// The token goes (the server is forgotten) or the phone starts over
    /// while the enrolment is on its way: its answer, however good, isn't kept.
    func testAnEnrolmentInFlightWhenTheKeysAreWipedKeepsNothing() async {
        let keys = AwayKeyStore()
        let signer = AwaySigningHouse()
        let api = AwayEnrolApi(deviceID: { me }, identity: { AwayTestIdentity.publicKey }) { m, p, b, h throws(DomovoiError) in
            // Mid-request: the wipe signal the forget and the start-over send.
            keys.wipe(server: home)
            let answer = #"{"onion":"\#(onion)","port":80,"house_noise_pub":"\#(houseKey)","proto":1,"state":"ready"}"#
            return signer.process(m, p, b, h, answer: Data(answer.utf8))
        }
        let m = AwayModel(keys: keys, api: api, transport: FakeAwayTransport(house: FakeAwayHouse()), version: "1.5.0",
                          server: { home })
        await m.turnOn()
        XCTAssertNil(keys.enrolment, "the answer landed after the wipe")
        XCTAssertFalse(m.enrolled)

        // The same answer, with no wipe on the way, is kept.
        let calm = AwayEnrolApi(deviceID: { me }, identity: { AwayTestIdentity.publicKey }) { m, p, b, h throws(DomovoiError) in
            let answer = #"{"onion":"\#(onion)","port":80,"house_noise_pub":"\#(houseKey)","proto":1,"state":"ready"}"#
            return signer.process(m, p, b, h, answer: Data(answer.utf8))
        }
        let m2 = AwayModel(keys: keys, api: calm, transport: FakeAwayTransport(house: FakeAwayHouse()), version: "1.5.0",
                           server: { home })
        await m2.turnOn()
        XCTAssertNotNil(keys.enrolment(for: home))
    }

    func testAnEnrolmentInFlightAcrossASwitchAwayAndBackKeepsNothing() async {
        let keys = AwayKeyStore()
        keys.activeServerIs(home)
        let signer = AwaySigningHouse()
        let api = AwayEnrolApi(deviceID: { me }, identity: { AwayTestIdentity.publicKey }) { m, p, b, h throws(DomovoiError) in
            keys.activeServerIs("http://192.168.1.30:6369")
            keys.activeServerIs(home)
            let answer = #"{"onion":"\#(onion)","port":80,"house_noise_pub":"\#(houseKey)","proto":1,"state":"ready"}"#
            return signer.process(m, p, b, h, answer: Data(answer.utf8))
        }
        let m = AwayModel(keys: keys, api: api, transport: FakeAwayTransport(house: FakeAwayHouse()), version: "1.5.0",
                          server: { home })
        await m.turnOn()
        XCTAssertNil(keys.enrolment)
    }
}

// MARK: - helpers

private final class LockedBox<T>: @unchecked Sendable {
    private let lock = NSLock()
    private var value: T
    init(_ value: T) { self.value = value }
    func get() -> T { lock.lock(); defer { lock.unlock() }; return value }
    func set(_ v: T) { lock.lock(); value = v; lock.unlock() }
}

/// The core's challenge rule (`server_identity._CHALLENGE_RE`).
private enum ServerIdentityChallengeShape {
    static func ok(_ s: String) -> Bool {
        !s.isEmpty && s.count <= 128
            && s.unicodeScalars.allSatisfy { $0.isASCII && (CharacterSet.alphanumerics.contains($0) || "._~-".unicodeScalars.contains($0)) }
    }
}

private extension Result {
    var failure: Failure? {
        if case let .failure(f) = self { return f }
        return nil
    }
}
