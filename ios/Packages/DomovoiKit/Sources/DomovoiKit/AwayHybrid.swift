import Foundation
#if canImport(DomovoiTorFFI)
import DomovoiTorFFI
#endif

// ===========================================================================
// Away chat's hybrid handshake (DAC2, 1.6.0): ML-KEM-768 and the combiner,
// as the Rust library (native/domovoi-tor, `domovoi_tor_pq.h`) does them.
// ===========================================================================
//
// Everything in this file is `internal`, on purpose: there is no key, secret
// or handle in DomovoiKit's public API. The ML-KEM private key never leaves
// Rust (the app holds an opaque handle, ``AwayPq/KeyPair``); the KEM secret
// and the transport keys live in ``SecretBytes``, which wipes itself.
//
// What the phone does (docs/FRIEND_HOUSES_WIRE.md "Away chat: DAC2"):
//   1. ``AwayPq/KeyPair/init()``: a fresh key pair; `ek` goes into Noise
//      message 1's payload;
//   2. Noise IK runs as usual (prologue `domovoi-away-v2-pq`), message 2's
//      payload ends in the ciphertext `ct`;
//   3. ``AwayPq/KeyPair/decapsulate(_:)``: the KEM secret (the handle is used
//      up whatever happens), then ``AwayPq/combine``: the two transport keys
//      replace Noise's Split().

/// A small block of secret bytes: zeroed when made, wiped (`memset_s`, which
/// the compiler may not drop) on ``wipe()`` and when it goes away.
final class SecretBytes {
    let count: Int
    private let pointer: UnsafeMutableRawPointer
    private var wiped = false

    init(count: Int) {
        self.count = count
        pointer = UnsafeMutableRawPointer.allocate(byteCount: max(count, 1), alignment: 1)
        memset_s(pointer, max(count, 1), 0, max(count, 1))
    }

    deinit {
        wipe()
        pointer.deallocate()
    }

    func withUnsafeMutableBytes<R>(_ body: (UnsafeMutablePointer<UInt8>) -> R) -> R {
        body(pointer.assumingMemoryBound(to: UInt8.self))
    }

    func withUnsafeBytes<R>(_ body: (UnsafePointer<UInt8>) -> R) -> R {
        body(UnsafePointer(pointer.assumingMemoryBound(to: UInt8.self)))
    }

    /// A copy, for the cipher state that keeps the key. (Its own copy is
    /// not wiped: ``NoiseCipherState`` holds keys as `Data`.)
    var data: Data { Data(bytes: pointer, count: count) }

    func wipe() {
        guard !wiped else { return }
        memset_s(pointer, max(count, 1), 0, max(count, 1))
        wiped = true
    }

    var isWiped: Bool { wiped }

    /// Whether every byte is zero (for the tests).
    var isZero: Bool { data.allSatisfy { $0 == 0 } }
}

/// Zero a byte array's contents, then empty it.
func wipeBytes(_ bytes: inout [UInt8]) {
    bytes.withUnsafeMutableBytes { raw in
        if let base = raw.baseAddress, raw.count > 0 { memset_s(base, raw.count, 0, raw.count) }
    }
    bytes.removeAll(keepingCapacity: false)
}

enum AwayPq {

    static let ekLength = 1184
    static let ctLength = 1088
    static let ssLength = 32
    static let keyLength = 32
    /// The ML-KEM version byte after PHONE_HELLO (1 = ML-KEM-768).
    static let version: UInt8 = 1
    /// The combiner's link label for away chat.
    static let label = "away"

    /// The two transport keys and the hybrid handshake hash.
    struct Keys {
        /// Caller (phone) to answerer (house).
        let callerToAnswerer: SecretBytes
        let answererToCaller: SecretBytes
        /// Replaces Noise's `h` for anything that reads this handshake's hash.
        let hPq: Data
    }

    /// Whether this build can make hybrid connections: it links the library
    /// (iOS does; a Mac build of the package has no xcframework and says so
    /// rather than pretending). Nothing falls back to DAC1 when this is
    /// false: a connection that needs DAC2 fails.
    static var available: Bool {
        #if DEBUG
        // Debug builds only, and only under XCTest (the tests): setting
        // `DOMOVOI_TEST_NO_PQ=1` makes the library look absent, so the Mac
        // build's behaviour can be run on the Simulator. A Release build
        // compiles this out; a Debug app launched with the variable set
        // ignores it, because no test bundle is loaded.
        if testNoPqHookActive(environment: ProcessInfo.processInfo.environment,
                              underXCTest: NSClassFromString("XCTestCase") != nil) { return false }
        #endif
        return linked
    }

    #if DEBUG
    /// The test hook's gate, factored so a test can drive it: the variable
    /// takes effect only when it is exactly "1" AND a test bundle is loaded.
    static func testNoPqHookActive(environment: [String: String], underXCTest: Bool) -> Bool {
        underXCTest && environment["DOMOVOI_TEST_NO_PQ"] == "1"
    }
    #endif

    /// The library is part of this build.
    static var linked: Bool {
        #if canImport(DomovoiTorFFI)
        return true
        #else
        return false
        #endif
    }

    #if canImport(DomovoiTorFFI)

    /// One connection's ML-KEM key pair. The private key stays in Rust; this
    /// holds `ek` and an opaque handle that is freed on every path:
    /// ``decapsulate(_:)`` uses it up, ``discard()`` frees it, and a pair that
    /// goes away without either frees it in `deinit`. Used by one task at a
    /// time (it never leaves the handshake that made it).
    final class KeyPair {
        let ek: Data
        /// 0: used up or freed.
        private var handle: UInt64

        init() throws(NoiseError) {
            guard AwayPq.available else { throw NoiseError("this build has no hybrid library") }
            var ek = [UInt8](repeating: 0, count: AwayPq.ekLength)
            var handle: UInt64 = 0
            let status = ek.withUnsafeMutableBufferPointer { buffer in
                dtor_pq_keygen(buffer.baseAddress, buffer.count, &handle)
            }
            guard status == 0, handle != 0 else {
                if handle != 0 { dtor_pq_free(handle) }
                throw NoiseError("ML-KEM key generation failed")
            }
            self.ek = Data(ek)
            self.handle = handle
        }

        /// The KEM secret in `ct`. The handle is used up whatever the result
        /// (the library's rule). A ciphertext that isn't the one made for
        /// this key still gives a secret (FIPS 203 implicit rejection): the
        /// first transport message then fails, which is a failure, never a
        /// fallback.
        func decapsulate(_ ct: Data) throws(NoiseError) -> SecretBytes {
            guard handle != 0 else { throw NoiseError("the ML-KEM key was already used") }
            let used = handle
            handle = 0
            let secret = SecretBytes(count: AwayPq.ssLength)
            let bytes = [UInt8](ct)
            let status = bytes.withUnsafeBufferPointer { c in
                secret.withUnsafeMutableBytes { out in
                    dtor_pq_decapsulate(used, c.baseAddress, c.count, out, AwayPq.ssLength)
                }
            }
            guard status == 0, ct.count == AwayPq.ctLength else {
                secret.wipe()
                throw NoiseError("ML-KEM decapsulation failed")
            }
            return secret
        }

        /// Free the handle if it is still held. Harmless to repeat.
        func discard() {
            guard handle != 0 else { return }
            let held = handle
            handle = 0
            dtor_pq_free(held)
        }

        /// Whether a handle is still held (for the tests: none may leak).
        var holdsHandle: Bool { handle != 0 }

        deinit { discard() }
    }

    /// `dtor_pq_combine` (PQ-HYBRID 2.2): the transport keys from the KEM
    /// secret, Noise's final chaining key `ck` and handshake hash `h`, the
    /// label, `ek` and `ct`.
    static func combine(secret: SecretBytes, ck: Data, h: Data, ek: Data, ct: Data,
                       label: String = AwayPq.label) throws(NoiseError) -> Keys {
        guard available else { throw NoiseError("this build has no hybrid library") }
        guard secret.count == ssLength, ck.count == 32, h.count == 32,
              ek.count == ekLength, ct.count == ctLength else {
            throw NoiseError("the hybrid inputs have the wrong sizes")
        }
        let first = SecretBytes(count: keyLength)
        let second = SecretBytes(count: keyLength)
        var hPq = [UInt8](repeating: 0, count: 32)
        let ckBytes = [UInt8](ck), hBytes = [UInt8](h), ekBytes = [UInt8](ek), ctBytes = [UInt8](ct)
        let status: Int32 = secret.withUnsafeBytes { ss in
            ckBytes.withUnsafeBufferPointer { ckp in
                hBytes.withUnsafeBufferPointer { hp in
                    ekBytes.withUnsafeBufferPointer { ekp in
                        ctBytes.withUnsafeBufferPointer { ctp in
                            first.withUnsafeMutableBytes { k1 in
                                second.withUnsafeMutableBytes { k2 in
                                    hPq.withUnsafeMutableBufferPointer { hq in
                                        label.withCString { name in
                                            dtor_pq_combine(ss, ckp.baseAddress, hp.baseAddress, name,
                                                            ekp.baseAddress, ekp.count, ctp.baseAddress, ctp.count,
                                                            k1, k2, hq.baseAddress)
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
        guard status == 0 else {
            first.wipe()
            second.wipe()
            throw NoiseError("the hybrid combiner refused its inputs")
        }
        return Keys(callerToAnswerer: first, answererToCaller: second, hPq: Data(hPq))
    }

    // MARK: the answerer's side: tests and the loopback house only

    /// `dtor_pq_encapsulate`: checks `ek` (FIPS 203), then encapsulates. A
    /// phone never answers; this is for the tests' fake houses and the
    /// vectors. `randomness` is 32 bytes, or nil for fresh randomness.
    static func encapsulate(ek: Data, randomness: Data? = nil) throws(NoiseError) -> (ct: Data, secret: SecretBytes) {
        guard available else { throw NoiseError("this build has no hybrid library") }
        if let randomness, randomness.count != 32 { throw NoiseError("encapsulation randomness is 32 bytes") }
        var ct = [UInt8](repeating: 0, count: ctLength)
        let secret = SecretBytes(count: ssLength)
        let ekBytes = [UInt8](ek)
        let m = randomness.map { [UInt8]($0) }
        let status: Int32 = ekBytes.withUnsafeBufferPointer { ekp in
            ct.withUnsafeMutableBufferPointer { ctp in
                secret.withUnsafeMutableBytes { ssp in
                    if let m {
                        return m.withUnsafeBufferPointer { mp in
                            dtor_pq_encapsulate(ekp.baseAddress, ekp.count, mp.baseAddress, ctp.baseAddress, ctp.count, ssp, ssLength)
                        }
                    }
                    return dtor_pq_encapsulate(ekp.baseAddress, ekp.count, nil, ctp.baseAddress, ctp.count, ssp, ssLength)
                }
            }
        }
        guard status == 0 else {
            secret.wipe()
            throw NoiseError("bad encapsulation key")
        }
        return (Data(ct), secret)
    }

    /// `dtor_pq_validate_ek`.
    static func validate(ek: Data) -> Bool {
        guard available else { return false }
        let bytes = [UInt8](ek)
        return bytes.withUnsafeBufferPointer { dtor_pq_validate_ek($0.baseAddress, $0.count) } == 0
    }

    #else

    // No library in this build (a Mac build of the package): hybrid
    // handshakes can't be made. Nothing here pretends otherwise, and
    // ``available`` is false, so the connection refuses rather than
    // falling back.

    final class KeyPair {
        let ek = Data()
        init() throws(NoiseError) { throw NoiseError("this build has no hybrid library") }
        func decapsulate(_ ct: Data) throws(NoiseError) -> SecretBytes { throw NoiseError("this build has no hybrid library") }
        func discard() {}
        var holdsHandle: Bool { false }
    }

    static func combine(secret: SecretBytes, ck: Data, h: Data, ek: Data, ct: Data,
                        label: String = AwayPq.label) throws(NoiseError) -> Keys {
        throw NoiseError("this build has no hybrid library")
    }

    static func encapsulate(ek: Data, randomness: Data? = nil) throws(NoiseError) -> (ct: Data, secret: SecretBytes) {
        throw NoiseError("this build has no hybrid library")
    }

    static func validate(ek: Data) -> Bool { false }

    #endif
}
