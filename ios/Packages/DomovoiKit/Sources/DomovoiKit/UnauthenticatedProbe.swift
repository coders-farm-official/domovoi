import Foundation

/// A GET that **cannot** carry the household token, whatever the caller does.
///
/// The one way ``Discovery`` and ``IdentityGate`` reach the network. Both ask
/// hosts that are not (yet) the active server — a sweep touches 254
/// addresses, and the identity probe asks a server to prove itself *before*
/// it is trusted with anything — so neither may ever send a token. Until
/// 2026-10-08 Android's sweep sent the active server's household token to all
/// 254 (finding A6-02), and the brief for this batch asks for that to be
/// **structurally impossible rather than remembered**.
///
/// How that is made structural, and the limits of the claim:
///
///  - The initializer is internal, so outside `DomovoiKit` the only way to
///    obtain one of these is ``DomovoiClient/unauthenticatedProbe``, which
///    hard-codes `TokenMode.none`.
///  - `TokenMode.none` carries nothing on the first hop **and on every
///    redirect hop** (I1-A's review finding 1: the hop is where this would
///    otherwise come back).
///  - Inside the module the type could be constructed with any closure. The
///    test target does exactly that, because a stubbed probe is how the
///    verdicts and the sweep are tested at all. So the claim is about
///    production call sites, of which there is one — and two tests drive
///    that one through the stubbed transport and read the headers off the
///    requests, rather than asking you to trust this paragraph:
///    `DiscoveryTests.testAProbeCarriesNoTokenEvenToTheActiveServer` for a
///    single probe of the active server, and that file's
///    `testAScanOfAPhoneThatIsOnALanProbesTwoHundredAndFiftyFourAddressesWithNoToken`
///    for all 254 of a sweep, arranged so that the one address which answers
///    is the active server's — the address a token would have gone to. The
///    second skips, announcing it, on a machine with no site-local IPv4.
public struct UnauthenticatedProbe: Sendable {

    public struct Answer: Equatable, Sendable {
        public let status: Int
        public let body: String

        public var isSuccessful: Bool { (200...299).contains(status) }

        public init(status: Int, body: String) {
            self.status = status
            self.body = body
        }
    }

    /// The most of an answer a probe reads: 64 KiB (R7-APP3-3). A health
    /// answer is a few hundred bytes; a host a sweep or the identity proof
    /// asks is anything on the network, and one that answers 200 and never
    /// stops would otherwise be read until the app ran out of memory.
    public static let bodyLimit = 64 * 1024

    /// Throws when nothing answered (a ``DomovoiError`` from the client);
    /// otherwise the status and the body, whatever the status.
    let fetch: @Sendable (URL, TimeInterval) async throws -> Answer

    init(fetch: @Sendable @escaping (URL, TimeInterval) async throws -> Answer) {
        self.fetch = fetch
    }

    public func get(_ url: URL, timeout: TimeInterval) async throws -> Answer {
        try await fetch(url, timeout)
    }

    /// The body of a 2xx, or nil for any other status — the shape
    /// `IdentityGate.httpProbe` has in the Kotlin ("the body on a 2xx, null
    /// otherwise; throws when nothing answers").
    public func successBody(_ url: URL, timeout: TimeInterval) async throws -> String? {
        let answer = try await fetch(url, timeout)
        return answer.isSuccessful ? answer.body : nil
    }
}

public extension DomovoiClient {

    /// The app's own client with the token taken off it: the counterpart of
    /// Android's `Discovery.client(http, timeoutMs)`, which rebuilds the
    /// `OkHttpClient` without `DeviceAuthInterceptor` and keeps everything
    /// else — the cleartext policy above all, which still refuses a public
    /// address in the clear before any connection is made.
    ///
    /// No `X-Requested-With` header, deliberately: Android's two probes
    /// (`Discovery.probe`, `IdentityGate.httpProbe`) build a bare
    /// `Request.Builder`, and both routes are open reads with no side effect
    /// for that header to protect.
    var unauthenticatedProbe: UnauthenticatedProbe {
        UnauthenticatedProbe { [self] url, timeout in
            var request = URLRequest(url: url)
            request.timeoutInterval = timeout
            let (data, response, sentToken) = try await performBounded(
                request, mode: .none, limit: UnauthenticatedProbe.bodyLimit
            )
            // Belt and braces on the claim above: `perform` reports what the
            // first hop carried, and for `.none` that is always nil. If this
            // ever fires, the sweep has started carrying the token again and
            // the probe refuses to be the thing that did it.
            precondition(sentToken == nil, "an unauthenticated probe carried a token")
            return UnauthenticatedProbe.Answer(status: response.statusCode, body: Self.text(data))
        }
    }
}

extension DomovoiClient {

    /// ``perform(_:mode:wsUpgrade:sendIf:)`` with the body counted as it arrives
    /// and the read cancelled the moment it passes `limit` bytes, or before
    /// a byte is read when the `Content-Length` already says it will, so an
    /// answer that never stops costs `limit` bytes of memory and not
    /// everything it sends (R7-APP3-3, ``RoomNetwork``'s `get(_:limit:)` rule
    /// for the probes). Too large is ``DomovoiError/notDomovoi(_:)``: no
    /// Domovoi answer to a probe is that big.
    func performBounded(
        _ request: URLRequest,
        mode: TokenMode,
        limit: Int
    ) async throws(DomovoiError) -> (body: Data, response: HTTPURLResponse, sentToken: String?) {
        let ready = try await prepare(request, mode: mode, wsUpgrade: false)
        let bytes: URLSession.AsyncBytes
        let response: URLResponse
        do {
            (bytes, response) = try await session.bytes(for: ready.outgoing, delegate: ready.hops)
        } catch {
            if let refusal = ready.hops.refusal { throw refusal }
            throw Self.transportError(error)
        }
        if let refusal = ready.hops.refusal { throw refusal }
        guard let http = response as? HTTPURLResponse else {
            bytes.task.cancel()
            throw DomovoiError.notDomovoi("the answer was not an HTTP response")
        }
        if http.expectedContentLength > Int64(limit) {
            bytes.task.cancel()
            throw DomovoiError.notDomovoi(Self.tooLargeMessage)
        }
        var data = Data()
        do {
            for try await byte in bytes {
                guard data.count < limit else {
                    bytes.task.cancel()
                    throw DomovoiError.notDomovoi(Self.tooLargeMessage)
                }
                data.append(byte)
            }
        } catch let error as DomovoiError {
            throw error
        } catch {
            if let refusal = ready.hops.refusal { throw refusal }
            throw Self.transportError(error)
        }
        noteTokenHealth(ready, http: http, body: Self.text(data))
        return (data, http, ready.sentToken)
    }

    static let tooLargeMessage = "the answer was too large"
}
