import Foundation
import Synchronization
import XCTest
@testable import DomovoiKit

/// R7-APP3-3: the token-less probes (``Discovery``'s sweep, the identity
/// proof) read at most ``UnauthenticatedProbe/bodyLimit`` of an answer. A
/// host that answers 200 and keeps sending is cut off there rather than read
/// until the app runs out of memory.
final class UnauthenticatedProbeLimitTests: XCTestCase {

    /// A host whose answer is `chunks` × 8 KiB, sent piece by piece from a
    /// queue of its own until the client stops listening, with an optional
    /// `Content-Length`.
    final class Streaming: URLProtocol {

        struct Plan: Sendable {
            var chunks = 0
            var contentLength: Int?
        }

        static let plan = Mutex(Plan())
        static let sent = Atomic<Int>(0)
        private let stopped = Atomic<Bool>(false)

        override class func canInit(with request: URLRequest) -> Bool { true }
        override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

        override func startLoading() {
            let plan = Self.plan.withLock { $0 }
            var headers = ["Content-Type": "application/json"]
            if let length = plan.contentLength { headers["Content-Length"] = String(length) }
            guard let url = request.url,
                  let response = HTTPURLResponse(url: url, statusCode: 200, httpVersion: "HTTP/1.1", headerFields: headers)
            else { return }
            client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
            let chunk = Data(repeating: 0x20, count: 8 * 1024)
            // The loading system calls `stopLoading` from its own thread; the
            // flag is atomic, and the protocol's client is documented as
            // callable from any thread.
            nonisolated(unsafe) let me = self
            DispatchQueue.global().async {
                for _ in 0..<plan.chunks {
                    if me.stopped.load(ordering: .sequentiallyConsistent) { return }
                    me.client?.urlProtocol(me, didLoad: chunk)
                    Streaming.sent.add(1, ordering: .sequentiallyConsistent)
                    // A trickle, so "stopped early" is a fact about the
                    // client cancelling and not about how fast a loop runs.
                    usleep(200)
                }
                guard !me.stopped.load(ordering: .sequentiallyConsistent) else { return }
                me.client?.urlProtocolDidFinishLoading(me)
            }
        }

        override func stopLoading() {
            stopped.store(true, ordering: .sequentiallyConsistent)
        }
    }

    private let url = URL(string: "http://10.0.0.9:6369/api/health")!

    private func probe(chunks: Int, contentLength: Int? = nil) -> UnauthenticatedProbe {
        Streaming.plan.withLock { $0 = Streaming.Plan(chunks: chunks, contentLength: contentLength) }
        Streaming.sent.store(0, ordering: .sequentiallyConsistent)
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [Streaming.self]
        configuration.timeoutIntervalForRequest = 5
        let client = DomovoiClient(
            book: .fixed(server: "http://10.0.0.9:6369", token: "household-saved"),
            gate: AdmitsAnyServer(),
            lock: HouseholdLock(),
            configuration: configuration
        )
        return client.unauthenticatedProbe
    }

    private func assertTooLarge(_ probe: UnauthenticatedProbe, file: StaticString = #filePath, line: UInt = #line) async {
        do {
            let answer = try await probe.get(url, timeout: 5)
            XCTFail("read \(answer.body.utf8.count) bytes of an answer over the limit", file: file, line: line)
        } catch let error as DomovoiError {
            XCTAssertEqual(.notDomovoi(DomovoiClient.tooLargeMessage), error, file: file, line: line)
        } catch {
            XCTFail("\(error)", file: file, line: line)
        }
    }

    /// 64 KiB, no `Content-Length`, and a host that would send 32 MiB: the
    /// read stops at the limit and the probe says it is not Domovoi.
    func testAnAnswerThatKeepsComingIsCutOffAtTheLimit() async {
        await assertTooLarge(probe(chunks: 4096))
        XCTAssertLessThan(
            Streaming.sent.load(ordering: .sequentiallyConsistent), 4096,
            "the host was left sending to the end"
        )
    }

    /// A `Content-Length` over the limit is refused before the body is read.
    func testAContentLengthOverTheLimitIsRefusedAtOnce() async {
        await assertTooLarge(probe(chunks: 16, contentLength: UnauthenticatedProbe.bodyLimit + 1))
    }

    /// An answer of exactly the limit is read to its end (8 × 8 KiB =
    /// 64 KiB) rather than refused. (The text handed back is the client's
    /// usual first 4096 characters, ``DomovoiClient/text(_:)``.)
    func testAnAnswerWithinTheLimitIsRead() async throws {
        let answer = try await probe(chunks: 8).get(url, timeout: 5)
        XCTAssertEqual(200, answer.status)
        XCTAssertEqual(8, Streaming.sent.load(ordering: .sequentiallyConsistent))
        XCTAssertEqual(4096, answer.body.utf8.count)
    }
}
