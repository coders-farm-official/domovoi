import Foundation
#if canImport(DomovoiCallsFFI)
import DomovoiCallsFFI
#endif

/// The native call library (`native/domovoi-calls`, `DomovoiCallsFFI`):
/// ``DirectCallMedia`` and ``DirectCallCodec`` over its `dc_link_*` and
/// `dc_opus_*` (see `DirectCallMedia.swift`'s header and the library's
/// README, "Using it from the apps").
///
/// Linked through `ios/Vendor/domovoi-calls` on iOS: the published release,
/// or a local build `DOMOVOI_CALLS_XCFRAMEWORK` names (`ios/Vendor/README.md`).
/// Where the module is missing (not iOS, or a new version not published yet,
/// when that package is an empty stand-in) `canImport(DomovoiCallsFFI)` is
/// false, ``available`` is false and away calling stays hidden.
public enum DirectCallNative {

    #if canImport(DomovoiCallsFFI)
    /// Whether this build links the native call library (and it is the API
    /// this file was written against).
    public static let available = dc_api_version() == 1
    #else
    public static let available = false
    #endif

    /// A fresh direct link for one call, or nil when this build has none.
    public static func make() -> (any DirectCallMedia)? {
        #if canImport(DomovoiCallsFFI)
        return available ? NativeDirectCallMedia() : nil
        #else
        return nil
        #endif
    }
}

#if canImport(DomovoiCallsFFI)

/// A `dc_link *`, passed to the link's threads.
private struct DCLinkHandle: @unchecked Sendable {
    let pointer: OpaquePointer
}

/// Blocking C work off the cooperative pool.
private func blocking<T: Sendable>(_ work: @escaping @Sendable () throws -> T) async throws -> T {
    try await withCheckedThrowingContinuation { continuation in
        DispatchQueue.global(qos: .userInitiated).async {
            continuation.resume(with: Result { try work() })
        }
    }
}

/// One call's `dc_link`. The handle is freed once: after `close()` and when
/// no thread is inside a call on it (the reader, a wait, a STUN lookup).
final class NativeDirectCallMedia: DirectCallMedia, @unchecked Sendable {

    private static let keyBytes = 32
    private static let secretBytes = 64
    /// The phone tries one known STUN server, briefly: a punch works without.
    private static let stunTimeoutMs: Int32 = 1_500
    /// At most this many servers asked, so a call waits at most 3 s on them.
    private static let stunServersTried = 2
    /// The step's window (10 s), the handshake's (10 s), and some.
    private static let openTimeoutMs = 30_000

    private let lock = NSLock()
    private var link: OpaquePointer?
    private var users = 0
    private var closed = false
    private var pub = [UInt8](repeating: 0, count: keyBytes)
    private var secret = [UInt8](repeating: 0, count: secretBytes)
    private var token = [UInt8](repeating: 0, count: keyBytes)
    /// What `dc_link_connect` was handed, kept until the link is freed.
    private var heldStrings: [UnsafeMutablePointer<CChar>] = []
    private var heldCandidates: UnsafeMutablePointer<dc_candidate>?
    private var heldPSK: UnsafeMutablePointer<UInt8>?

    init() {}

    deinit {
        close()
    }

    // MARK: the handle's life

    /// The link for a call into the library, or nil once closed.
    private func acquire() -> DCLinkHandle? {
        lock.withLock {
            guard !closed, let link else { return nil }
            users += 1
            return DCLinkHandle(pointer: link)
        }
    }

    private func release() {
        let free = lock.withLock { () -> OpaquePointer? in
            users -= 1
            return takeForFreeLocked()
        }
        if let free { freeNow(free) }
    }

    /// Under the lock: the handle, when it is closed and nobody is in it.
    private func takeForFreeLocked() -> OpaquePointer? {
        guard closed, users == 0, let l = link else { return nil }
        link = nil
        return l
    }

    private func freeNow(_ l: OpaquePointer) {
        dc_link_free(l)
        lock.withLock {
            for s in heldStrings { free(s) }
            heldStrings = []
            heldCandidates?.deallocate()
            heldCandidates = nil
            if let psk = heldPSK {
                psk.update(repeating: 0, count: Self.keyBytes)
                psk.deallocate()
            }
            heldPSK = nil
        }
    }

    func close() {
        let (toClose, toFree) = lock.withLock { () -> (OpaquePointer?, OpaquePointer?) in
            guard !closed else { return (nil, nil) }
            closed = true
            for i in secret.indices { secret[i] = 0 }
            return (link, takeForFreeLocked())
        }
        if let toClose { dc_link_close(toClose) }
        if let toFree { freeNow(toFree) }
    }

    // MARK: prepare

    func prepare(knownStun: [String]) async throws -> DirectCallOffer {
        try await blocking { [self] in try prepareNow(knownStun) }
    }

    private func prepareNow(_ knownStun: [String]) throws -> DirectCallOffer {
        var pub = [UInt8](repeating: 0, count: Self.keyBytes)
        var secret = [UInt8](repeating: 0, count: Self.secretBytes)
        var token = [UInt8](repeating: 0, count: Self.keyBytes)
        let tokenSize = token.count
        guard dc_keypair(&pub, &secret) == 0, dc_random(&token, tokenSize) == 0 else {
            throw DirectCallLinkFailed(reason: "failed")
        }
        var config = dc_link_config(port: 0, ipv6: 1, allow_loopback: 0)
        var error: Int32 = 0
        guard let made = dc_link_new(&config, &error) else { throw DirectCallLinkFailed(reason: "udp_blocked") }
        let kept = lock.withLock { () -> Bool in
            guard !closed, link == nil else { return false }
            link = made
            self.pub = pub
            self.secret = secret
            self.token = token
            return true
        }
        for i in secret.indices { secret[i] = 0 }
        guard kept else {
            dc_link_free(made)
            throw DirectCallLinkFailed(reason: "cancelled")
        }
        guard let handle = acquire() else { throw DirectCallLinkFailed(reason: "cancelled") }
        defer { release() }

        var candidates: [AwayCallCandidate] = []
        let room: Int32 = 32
        var addresses = [dc_address](repeating: dc_address(), count: Int(room))
        let count = Int(dc_link_local_addresses(handle.pointer, &addresses, room))
        for a in addresses.prefix(max(0, count)) {
            let family = Int(a.family)
            candidates.append(AwayCallCandidate(family: family, kind: family == 6 ? "ipv6" : "lan",
                                                address: Self.text(a), port: Int(a.port)))
        }
        // One "stun" candidate, from the servers this house let the phone
        // use, in its order: the next is asked only when one doesn't answer,
        // and no more than ``stunServersTried`` of them.
        for server in knownStun.prefix(Self.stunServersTried) {
            guard let (host, port) = Self.hostPort(server) else { continue }
            var mapped = dc_address()
            if dc_link_stun(handle.pointer, host, port, Self.stunTimeoutMs, &mapped) == 0 {
                candidates.append(AwayCallCandidate(family: Int(mapped.family), kind: "stun",
                                                    address: Self.text(mapped), port: Int(mapped.port)))
                break
            }
        }
        return DirectCallOffer(pub: Data(pub), tokenHalf: Data(token), candidates: candidates)
    }

    static func text(_ a: dc_address) -> String {
        var raw = a.address
        return withUnsafeBytes(of: &raw) { bytes in
            String(decoding: bytes.prefix { $0 != 0 }, as: UTF8.self)
        }
    }

    /// `host:port`, split at the last colon.
    static func hostPort(_ text: String) -> (String, UInt16)? {
        guard let colon = text.lastIndex(of: ":"), let port = UInt16(text[text.index(after: colon)...]), port > 0
        else { return nil }
        let host = String(text[..<colon])
        return host.isEmpty ? nil : (host, port)
    }

    private static func kindCode(_ kind: String) -> Int32 {
        switch kind {
        case "lan": return 0
        case "ipv6": return 1
        case "upnp": return 2
        case "forward": return 3
        case "stun": return 4
        case "cached": return 5
        default: return 6   // guess
        }
    }

    // MARK: open

    func open(_ params: DirectCallLinkParams,
              events: @escaping @Sendable (DirectCallLinkEvent) -> Void) async throws -> DirectCallOpened {
        let opened = try await blocking { [self] in try openNow(params) }
        startReader(events)
        return opened
    }

    private func openNow(_ p: DirectCallLinkParams) throws -> DirectCallOpened {
        guard p.attemptID.count == 16, p.psk.count == Self.keyBytes, p.housePub.count == Self.keyBytes,
              p.houseTokenHalf.count == Self.keyBytes
        else { throw DirectCallLinkFailed(reason: "failed") }
        guard let handle = acquire() else { throw DirectCallLinkFailed(reason: "cancelled") }
        defer { release() }

        var params = dc_link_params()
        let (pub, secret, token) = lock.withLock { (self.pub, self.secret, self.token) }
        withUnsafeMutableBytes(of: &params.attempt_id) { $0.copyBytes(from: p.attemptID) }
        withUnsafeMutableBytes(of: &params.public_key) { $0.copyBytes(from: pub) }
        withUnsafeMutableBytes(of: &params.secret_key) { $0.copyBytes(from: secret) }
        withUnsafeMutableBytes(of: &params.local_token) { $0.copyBytes(from: token) }
        withUnsafeMutableBytes(of: &params.remote_token) { $0.copyBytes(from: p.houseTokenHalf) }
        withUnsafeMutableBytes(of: &params.remote_key) { $0.copyBytes(from: p.housePub) }

        let psk = UnsafeMutablePointer<UInt8>.allocate(capacity: Self.keyBytes)
        p.psk.copyBytes(to: psk, count: Self.keyBytes)
        let houses = Array(p.houseCandidates.prefix(16))
        let strings = houses.map { strdup($0.address)! }
        let list = UnsafeMutablePointer<dc_candidate>.allocate(capacity: max(1, houses.count))
        for (i, c) in houses.enumerated() {
            (list + i).initialize(to: dc_candidate(family: Int32(c.family), kind: Self.kindCode(c.kind),
                                                   address: UnsafePointer(strings[i]), port: UInt16(c.port)))
        }
        lock.withLock {
            heldStrings += strings
            heldCandidates = list
            heldPSK = psk
        }
        params.psk = UnsafePointer(psk)
        params.candidates = UnsafePointer(list)
        params.candidate_count = houses.count
        params.step = p.step == "dial" ? 1 : 2
        params.go_delay_ms = Int32(p.goDelayMs)
        let rc = dc_link_connect(handle.pointer, &params)
        withUnsafeMutableBytes(of: &params.secret_key) { $0.copyBytes(from: [UInt8](repeating: 0, count: Self.secretBytes)) }
        lock.withLock { for i in self.secret.indices { self.secret[i] = 0 } }
        guard rc == 0 else { throw DirectCallLinkFailed(reason: "failed") }

        // Until the state leaves idle (the go delay), probing and the handshake.
        let deadline = Date().addingTimeInterval(Double(Self.openTimeoutMs) / 1000)
        var info = dc_link_info()
        var state = dc_link_info_get(handle.pointer, &info)
        while state == 0 || state == 1 || state == 2, Date() < deadline {
            state = dc_link_wait(handle.pointer, state, 1_000)
        }
        state = dc_link_info_get(handle.pointer, &info)
        guard state == 3, let step = dc_link_result_step(handle.pointer) else {
            let reason = info.reason == 0 ? "timeout" : String(cString: dc_reason_text(info.reason))
            throw DirectCallLinkFailed(reason: reason)
        }
        return DirectCallOpened(step: String(cString: step), pq: info.pq == 1)
    }

    /// The reader: each message for the session, then `.closed`.
    private func startReader(_ events: @escaping @Sendable (DirectCallLinkEvent) -> Void) {
        guard let handle = acquire() else {
            events(.closed)
            return
        }
        let thread = Thread { [self] in
            let cap = 1024
            var buffer = [UInt8](repeating: 0, count: cap)
            while true {
                let n = dc_link_recv(handle.pointer, &buffer, cap, -1)
                if n > 0 {
                    events(.message(Data(buffer[0..<Int(n)])))
                } else if n == -5 {   // DC_ERR_TIMEOUT
                    continue
                } else {
                    break             // DC_ERR_CLOSED
                }
            }
            events(.closed)
            release()
        }
        thread.name = "domovoi.awaycall.reader"
        thread.qualityOfService = .userInteractive
        thread.start()
    }

    // MARK: send, codec

    func send(_ message: Data) {
        guard let handle = acquire() else { return }
        defer { release() }
        message.withUnsafeBytes { raw in
            guard let base = raw.bindMemory(to: UInt8.self).baseAddress else { return }
            _ = dc_link_send(handle.pointer, base, raw.count)
        }
    }

    func makeCodec() throws -> any DirectCallCodec { try NativeCallCodec() }
}

/// `dc_opus_*`: the house's settings, one per call.
final class NativeCallCodec: DirectCallCodec {
    private static let samples = 320
    private let handle: OpaquePointer

    init() throws {
        var error: Int32 = 0
        guard let made = dc_opus_new(&error) else { throw DirectCallLinkFailed(reason: "failed") }
        handle = made
    }

    deinit { dc_opus_free(handle) }

    func encode(_ pcm: Data) -> Data? {
        guard pcm.count == Self.samples * 2 else { return nil }
        let cap = 400
        var packet = [UInt8](repeating: 0, count: cap)
        let n = pcm.withUnsafeBytes { raw in
            dc_opus_encode(handle, raw.bindMemory(to: Int16.self).baseAddress, &packet, cap)
        }
        return n > 0 ? Data(packet[0..<Int(n)]) : nil
    }

    func decode(_ packet: Data) -> Data? {
        frame { pcm in
            packet.withUnsafeBytes { raw in
                dc_opus_decode(handle, raw.bindMemory(to: UInt8.self).baseAddress, raw.count, pcm)
            }
        }
    }

    func decodeFEC(_ next: Data) -> Data? {
        frame { pcm in
            next.withUnsafeBytes { raw in
                dc_opus_decode_fec(handle, raw.bindMemory(to: UInt8.self).baseAddress, raw.count, pcm)
            }
        }
    }

    func conceal() -> Data? {
        frame { pcm in dc_opus_conceal(handle, pcm) }
    }

    /// 320 samples from `fill`, as 640 little-endian bytes, or nil.
    private func frame(_ fill: (UnsafeMutablePointer<Int16>) -> Int32) -> Data? {
        var pcm = [Int16](repeating: 0, count: Self.samples)
        let rc = pcm.withUnsafeMutableBufferPointer { fill($0.baseAddress!) }
        guard rc == 0 else { return nil }
        return pcm.withUnsafeBytes { Data($0) }
    }
}
#endif
