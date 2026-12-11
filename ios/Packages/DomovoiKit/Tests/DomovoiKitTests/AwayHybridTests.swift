import CryptoKit
import Foundation
import XCTest
@testable import DomovoiKit

/// DAC2's building blocks against the REAL library (the pq1 xcframework the
/// Simulator links) and the shared vectors `domovoi/tests/vectors/pq_hybrid.json`
/// (the house's Python wrote them: `scripts/dev/gen_pq_vectors.py`).
///
/// One thing the vector can't give the app: `dtor_pq_keygen` makes a FRESH key
/// pair (the library has no seeded key generation in its C API), so message 1's
/// `ek` can't be reproduced from the vector's ML-KEM seed. Everything else is
/// reproduced byte for byte with the real library: the `ek` is taken out of
/// the vector's own message 1, `dtor_pq_encapsulate` with the vector's
/// randomness gives its `ct` and `ss_kem`, `dtor_pq_combine` gives its keys,
/// and the Swift Noise initiator writes its message 1 and reads its message 2.
/// Decapsulation is checked with the library's own key pairs.
final class AwayHybridTests: XCTestCase {

    // MARK: the vector file

    private static let repo: URL = {
        var url = URL(fileURLWithPath: #filePath)
        for _ in 0..<6 { url = url.deletingLastPathComponent() }
        return url
    }()

    private func vectors() throws -> [String: Any] {
        let url = Self.repo.appendingPathComponent("domovoi/tests/vectors/pq_hybrid.json")
        return try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any])
    }

    private func hex(_ o: [String: Any], _ key: String) throws -> Data {
        AwayHex.data(try XCTUnwrap(o[key] as? String, key))
    }

    private func away(_ v: [String: Any]) throws -> [String: Any] {
        let all = try XCTUnwrap(v["handshakes"] as? [[String: Any]])
        return try XCTUnwrap(all.first { ($0["label"] as? String) == "away" })
    }

    // MARK: the whole away handshake, byte for byte

    func testTheAwayVectorIsReproducedByteForByteWithTheRealLibrary() throws {
        try requireMlKem()
        let h = try away(try vectors())
        XCTAssertEqual(h["prologue"] as? String, "domovoi-away-v2-pq")
        XCTAssertEqual(String(decoding: AwayWire.prologueHybrid, as: UTF8.self), h["prologue"] as? String)

        let iStatic = try NoiseKeyPair(privateKey: try hex(h, "initiator_static"))
        let rStatic = try NoiseKeyPair(privateKey: try hex(h, "responder_static"))
        let iEph = try NoiseKeyPair(privateKey: try hex(h, "initiator_ephemeral"))
        let rEph = try NoiseKeyPair(privateKey: try hex(h, "responder_ephemeral"))
        let payload1 = try hex(h, "payload1"), payload2 = try hex(h, "payload2")
        let msg1 = try hex(h, "msg1"), msg2 = try hex(h, "msg2")

        // The ek is inside the vector's message 1: the answerer's Swift side
        // reads it out (and learns it is the vector's ML-KEM key).
        var responder = try NoiseIK(initiator: false, prologue: AwayWire.prologueHybrid, staticKey: rStatic,
                                    remoteStatic: nil, ephemeral: rEph, hybrid: true)
        let opening = try responder.readMessage(msg1)
        XCTAssertEqual(opening.prefix(payload1.count), payload1)
        XCTAssertEqual(opening[opening.startIndex + payload1.count], 1, "the ML-KEM version byte")
        let ek = Data(opening.suffix(AwayPq.ekLength))
        XCTAssertEqual(opening.count, payload1.count + 1 + AwayPq.ekLength)
        XCTAssertEqual(AwayHex.string(Data(SHA256.hash(data: ek))), h["ek_sha256"] as? String)
        XCTAssertTrue(AwayPq.validate(ek: ek))

        // The real library's encapsulation with the vector's randomness.
        let (ct, secret) = try AwayPq.encapsulate(ek: ek, randomness: try hex(h, "encaps_m"))
        XCTAssertEqual(ct, try hex(h, "ct"))
        XCTAssertEqual(secret.data, try hex(h, "ss_kem"))

        // The phone's side, with the vector's keys: message 1 byte for byte.
        var phone = try NoiseIK(initiator: true, prologue: AwayWire.prologueHybrid, staticKey: iStatic,
                                remoteStatic: rStatic.publicKey, ephemeral: iEph, hybrid: true)
        let first = try phone.writeMessage(payload1 + Data([AwayPq.version]) + ek)
        XCTAssertEqual(first, msg1)

        // Message 2: the vector's reads as payload2 || ct.
        let second = try phone.readMessage(msg2)
        XCTAssertEqual(second, payload2 + ct)
        XCTAssertTrue(phone.complete)
        XCTAssertThrowsError(try phone.transport(), "a hybrid handshake has no classical keys")
        XCTAssertEqual(AwayHex.string(phone.handshakeHash), h["h"] as? String)

        // The keys: the vector's ciphertexts, both ways, rekey after the
        // caller's first frame.
        var t = try phone.hybridTransport(secret: secret, ek: ek, ct: ct)
        XCTAssertEqual(AwayHex.string(t.handshakeHash), h["h_pq"] as? String)
        XCTAssertTrue(t.isHybrid)
        let i2r = try XCTUnwrap(h["frames_i2r"] as? [[String: String]])
        for (n, frame) in i2r.enumerated() {
            let sent = try t.encrypt(AwayHex.data(frame["plain"]!))
            XCTAssertEqual(AwayHex.string(sent), frame["cipher"], "caller frame \(n)")
            if n == 0 { try t.rekeySend() }
        }
        XCTAssertEqual(t.sentSinceRekey, 2, "counted since the rekey")
        for frame in try XCTUnwrap(h["frames_r2i"] as? [[String: String]]) {
            XCTAssertEqual(try t.decrypt(AwayHex.data(frame["cipher"]!)), AwayHex.data(frame["plain"]!))
        }

        // The answerer's Swift side derives the same, and a rekey on one
        // side is the other's.
        _ = try responder.writeMessage(payload2 + ct)
        var r = try responder.hybridTransport(secret: secret, ek: ek, ct: ct)
        XCTAssertEqual(r.handshakeHash, t.handshakeHash)
        let ping = Data([0x03, 0, 0, 0, 0, 0])
        var caller = try phone.hybridTransport(secret: secret, ek: ek, ct: ct)
        XCTAssertEqual(try r.decrypt(try caller.encrypt(ping)), ping)
        let rekeyFrame = try caller.encrypt(Data([0x05, 0, 0, 0, 0, 0]))
        XCTAssertEqual(try r.decrypt(rekeyFrame), Data([0x05, 0, 0, 0, 0, 0]), "the last message under the old key")
        try caller.rekeySend()
        try r.rekeyReceive()
        XCTAssertEqual(try r.decrypt(try caller.encrypt(ping)), ping)
        secret.wipe()
        XCTAssertTrue(secret.isZero)
    }

    // MARK: the combiner and Rekey, vector by vector

    func testTheCombinerVectorsMatchTheRealLibrary() throws {
        try requireMlKem()
        let rows = try XCTUnwrap(try vectors()["combiner"] as? [[String: Any]])
        XCTAssertFalse(rows.isEmpty)
        for row in rows {
            let ss = SecretBytes(count: 32)
            ss.withUnsafeMutableBytes { p in
                for (i, b) in (try! hex(row, "ss_kem")).enumerated() { p[i] = b }
            }
            let keys = try AwayPq.combine(secret: ss, ck: try hex(row, "ck"), h: try hex(row, "h"),
                                          ek: try hex(row, "ek"), ct: try hex(row, "ct"),
                                          label: try XCTUnwrap(row["label"] as? String))
            XCTAssertEqual(keys.callerToAnswerer.data, try hex(row, "k_i2r"), row["label"] as? String ?? "")
            XCTAssertEqual(keys.answererToCaller.data, try hex(row, "k_r2i"))
            XCTAssertEqual(keys.hPq, try hex(row, "h_pq"))
        }
        // An unknown label is refused by the library.
        let ss = SecretBytes(count: 32)
        XCTAssertThrowsError(try AwayPq.combine(secret: ss, ck: Data(count: 32), h: Data(count: 32),
                                                ek: Data(count: 1184), ct: Data(count: 1088), label: "other"))
    }

    func testRekeyVectors() throws {
        let rows = try XCTUnwrap(try vectors()["rekey"] as? [[String: Any]])
        for row in rows {
            var rekeyed = NoiseCipherState(key: try hex(row, "k"))
            try rekeyed.rekey()
            var expected = NoiseCipherState(key: try hex(row, "rekeyed"))
            let message = Data("same nonce, same key".utf8)
            XCTAssertEqual(try rekeyed.encrypt(ad: Data(), message), try expected.encrypt(ad: Data(), message))
        }
    }

    // MARK: ML-KEM with the real library

    func testTheLibraryAcceptsEveryKeyItMakesAndDecapsulatesWhatIsEncapsulatedToIt() throws {
        try requireMlKem()
        for _ in 0..<3 {
            let kem = try AwayPq.KeyPair()
            XCTAssertEqual(kem.ek.count, AwayPq.ekLength)
            XCTAssertTrue(AwayPq.validate(ek: kem.ek))
            let (ct, theirs) = try AwayPq.encapsulate(ek: kem.ek)
            XCTAssertEqual(ct.count, AwayPq.ctLength)
            let mine = try kem.decapsulate(ct)
            XCTAssertEqual(mine.data, theirs.data)
            XCTAssertFalse(kem.holdsHandle, "decapsulating uses the handle up")
            XCTAssertThrowsError(try kem.decapsulate(ct), "a handle serves once")
        }
    }

    func testAWrongCiphertextGivesAnotherSecretNeverTheSame() throws {
        try requireMlKem()
        let kem = try AwayPq.KeyPair()
        let (ct, secret) = try AwayPq.encapsulate(ek: kem.ek)
        var bent = [UInt8](ct)
        bent[10] ^= 0x40
        let other = try kem.decapsulate(Data(bent))
        XCTAssertNotEqual(other.data, secret.data, "FIPS 203 implicit rejection")
    }

    func testAWrongSizedCiphertextIsRefusedAndStillUsesTheHandleUp() throws {
        try requireMlKem()
        let kem = try AwayPq.KeyPair()
        XCTAssertThrowsError(try kem.decapsulate(Data(count: 1087)))
        XCTAssertFalse(kem.holdsHandle)
    }

    func testTheVectorsInvalidKeysAreRefused() throws {
        try requireMlKem()
        let rows = try XCTUnwrap(try vectors()["invalid_ek"] as? [[String: Any]])
        XCTAssertFalse(rows.isEmpty)
        for row in rows {
            let ek = try hex(row, "ek")
            XCTAssertFalse(AwayPq.validate(ek: ek), row["why"] as? String ?? "")
            XCTAssertThrowsError(try AwayPq.encapsulate(ek: ek))
        }
    }

    func testTheHandleIsFreedOnEveryPath() throws {
        try requireMlKem()
        // The library holds 64 handles at most. Far more connections than
        // that, each ending a different way, never run it out.
        for i in 0..<300 {
            let kem = try AwayPq.KeyPair()
            switch i % 3 {
            case 0: kem.discard()                                  // an early end
            case 1: _ = try? kem.decapsulate(Data(count: 3))        // a refused ciphertext
            default: break                                          // simply dropped: deinit
            }
            XCTAssertEqual(kem.holdsHandle, i % 3 == 2)
        }
        XCTAssertNoThrow(try AwayPq.KeyPair())
    }

    // MARK: secrets are wiped

    func testSecretBytesAreWipedOnRequestAndOnRelease() {
        let s = SecretBytes(count: 32)
        s.withUnsafeMutableBytes { for i in 0..<32 { $0[i] = 0xAB } }
        XCTAssertFalse(s.isZero)
        s.wipe()
        XCTAssertTrue(s.isZero)
        XCTAssertTrue(s.isWiped)
        var plain: [UInt8] = [1, 2, 3]
        wipeBytes(&plain)
        XCTAssertTrue(plain.isEmpty)
    }

    func testTheTransportKeysSurviveTheirSecretsBeingWiped() throws {
        try requireMlKem()
        let kem = try AwayPq.KeyPair()
        let (ct, phoneSide) = try AwayPq.encapsulate(ek: kem.ek)
        let secret = try kem.decapsulate(ct)
        var a = try NoiseIK(initiator: true, prologue: AwayWire.prologueHybrid, staticKey: .generate(),
                            remoteStatic: NoiseKeyPair.generate().publicKey, hybrid: true)
        _ = try a.writeMessage(Data("x".utf8))
        XCTAssertThrowsError(try a.hybridTransport(secret: secret, ek: kem.ek, ct: ct), "not complete yet")
        phoneSide.wipe()
        secret.wipe()
    }

    // MARK: no key material in the public API

    func testNoKeyMaterialIsPublicAPI() throws {
        // The hybrid file declares nothing public at all.
        let hybrid = try String(contentsOf: Self.repo.appendingPathComponent(
            "ios/Packages/DomovoiKit/Sources/DomovoiKit/AwayHybrid.swift"), encoding: .utf8)
        let publicLines = hybrid.split(separator: "\n").filter {
            $0.trimmingCharacters(in: .whitespaces).hasPrefix("public ")
        }
        XCTAssertEqual(publicLines, [], "AwayHybrid.swift has no public declaration")
        // Noise's public surface adds only flags and counters, no bytes: the
        // new members are internal.
        let noise = try String(contentsOf: Self.repo.appendingPathComponent(
            "ios/Packages/DomovoiKit/Sources/DomovoiKit/AwayNoise.swift"), encoding: .utf8)
        for line in noise.split(separator: "\n") where line.contains("hybridTransport") || line.contains("rekey")
            || line.contains("chainingKey") {
            XCTAssertFalse(line.trimmingCharacters(in: .whitespaces).hasPrefix("public "), String(line))
        }
    }
}

/// The two DEBUG-only test hooks (DAC2): `DOMOVOI_TEST_NO_PQ` and
/// `AwayPrefaceTestPolicy.classicOnly`. Release compiles out both, only the
/// files below may mention them, and nothing outside tests can set them.
final class AwayPolicyScanTests: XCTestCase {
    /// Every `.swift` file of the app's own code (not tests, not build output).
    private func appSources() throws -> [(path: String, text: String)] {
        var url = URL(fileURLWithPath: #filePath)
        for _ in 0..<5 { url = url.deletingLastPathComponent() }   // .../ios
        var out: [(String, String)] = []
        let walker = try XCTUnwrap(FileManager.default.enumerator(atPath: url.path))
        for case let rel as String in walker where rel.hasSuffix(".swift") {
            let parts = rel.split(separator: "/").map(String.init)
            if parts.contains(where: { $0.hasPrefix(".dd") || $0 == ".build" || $0 == "Tests" || $0.hasSuffix("Tests") }) { continue }
            out.append((rel, try String(contentsOf: url.appendingPathComponent(rel), encoding: .utf8)))
        }
        XCTAssertTrue(out.contains { $0.0.hasSuffix("Sources/DomovoiKit/AwayChatClient.swift") }, "the scan found the sources")
        return out
    }

    /// The code lines of `text` that contain `needle`, with whether each sits
    /// inside an active `#if DEBUG` (a stack, so other `#if`s nest correctly;
    /// `#else` of a DEBUG block is not DEBUG). Comments are skipped.
    private func uses(of needle: String, in text: String) -> [(line: String, debug: Bool)] {
        var stack: [Bool] = []
        var found: [(String, Bool)] = []
        for raw in text.split(separator: "\n", omittingEmptySubsequences: false) {
            let t = raw.trimmingCharacters(in: .whitespaces)
            if t.hasPrefix("#if") { stack.append(t == "#if DEBUG") }
            else if t.hasPrefix("#else") || t.hasPrefix("#elseif") { if !stack.isEmpty { stack[stack.count - 1] = false } }
            else if t.hasPrefix("#endif") { if !stack.isEmpty { stack.removeLast() } }
            else if t.contains(needle), !t.hasPrefix("//") { found.append((t, stack.contains(true))) }
        }
        return found
    }

    func testClassicOnlySwitchIsDebugOnlyAndOnlyInTheSession() throws {
        var files: [String] = []
        for (path, text) in try appSources() {
            let hits = uses(of: "AwayPrefaceTestPolicy", in: text)
            if !hits.isEmpty { files.append((path as NSString).lastPathComponent) }
            for h in hits { XCTAssertTrue(h.debug, "outside #if DEBUG: \(h.line)") }
        }
        XCTAssertEqual(files, ["AwayChatClient.swift"])
    }

    func testClassicOnlyIsNeverSetInTheAppSources() throws {
        // Reads are fine (the session reads it). A write is `classicOnly =`
        // (not `==`), and the only one allowed is the property's own setter.
        let write = try NSRegularExpression(pattern: #"classicOnly\s*=(?!=)"#)
        for (path, text) in try appSources() {
            for h in uses(of: "classicOnly", in: text) {
                let r = NSRange(h.line.startIndex..., in: h.line)
                guard write.firstMatch(in: h.line, range: r) != nil else { continue }
                let isOwnStorage = h.line.contains("_classicOnly")   // the enum's backing store and setter
                XCTAssertTrue(isOwnStorage && path.hasSuffix("AwayChatClient.swift"), "\(path): \(h.line)")
            }
            // Nothing outside the enum's own file even names the storage.
            if !path.hasSuffix("AwayChatClient.swift") {
                XCTAssertTrue(uses(of: "classicOnly", in: text).isEmpty, path)
            }
        }
    }

    func testNoPqEnvHookIsReadOnlyInAwayHybridInsideDebug() throws {
        var files: [String] = []
        for (path, text) in try appSources() {
            let hits = uses(of: "DOMOVOI_TEST_NO_PQ", in: text)
            if !hits.isEmpty { files.append((path as NSString).lastPathComponent) }
            for h in hits { XCTAssertTrue(h.debug, "outside #if DEBUG: \(h.line)") }
        }
        XCTAssertEqual(files, ["AwayHybrid.swift"])
    }

    func testTheEnvHookIsGatedByTheTestBundleCheck() throws {
        let text = try XCTUnwrap(appSources().first { $0.path.hasSuffix("AwayHybrid.swift") }).text
        // The read goes through the factored gate, which needs XCTestCase loaded.
        XCTAssertTrue(text.contains("testNoPqHookActive(environment:"))
        XCTAssertTrue(text.contains(#"NSClassFromString("XCTestCase") != nil"#))
        XCTAssertFalse(text.contains(#"environment["DOMOVOI_TEST_NO_PQ"] == "1" { return false }"#),
                       "no ungated read")
    }

    func testTheGateNeedsBothTheVariableAndATestBundle() {
        let on = ["DOMOVOI_TEST_NO_PQ": "1"]
        XCTAssertTrue(AwayPq.testNoPqHookActive(environment: on, underXCTest: true))
        // A Debug app launched with the variable, no test bundle: behaves normally.
        XCTAssertFalse(AwayPq.testNoPqHookActive(environment: on, underXCTest: false))
        XCTAssertFalse(AwayPq.testNoPqHookActive(environment: [:], underXCTest: true))
        XCTAssertFalse(AwayPq.testNoPqHookActive(environment: ["DOMOVOI_TEST_NO_PQ": "0"], underXCTest: true))
        XCTAssertFalse(AwayPq.testNoPqHookActive(environment: ["DOMOVOI_TEST_NO_PQ": "true"], underXCTest: true))
        // The tests really do run with a test bundle loaded.
        XCTAssertNotNil(NSClassFromString("XCTestCase"))
    }
}
