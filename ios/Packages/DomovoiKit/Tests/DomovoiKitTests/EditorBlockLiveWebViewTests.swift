import CryptoKit
import Foundation
import Network
import WebKit
#if canImport(UIKit)
import UIKit
#else
import AppKit
#endif
import XCTest
@testable import DomovoiKit

/// R8M-PHONES-2: the block the editor's gate installs, **on a real
/// `WKWebView` with the page already loaded**, with the real rule list
/// (``EditorRequestRules/blockEverything``).
///
/// An in-process listener on 127.0.0.1 counts every connection. With the rule
/// installed the page's `fetch`, `XMLHttpRequest`, `WebSocket` and top-level
/// navigation (`location.href`) must not reach it at all; with the rule lifted
/// they must arrive, which is what shows the listener and the page work.
@MainActor
final class EditorBlockLiveWebViewTests: XCTestCase {

    /// What the listener saw.
    final class Listener: @unchecked Sendable {
        private let queue = DispatchQueue(label: "live-web-listener")
        private let lock = NSLock()
        private var connections = 0
        private var paths: [String] = []
        private var held: [NWConnection] = []
        private var listener: NWListener?

        var total: Int { lock.withLock { connections } }
        func arrived(_ kind: String) -> Int { lock.withLock { paths.filter { $0 == kind }.count } }
        var summary: String {
            lock.withLock {
                "connections=\(connections) fetch=\(paths.filter { $0 == "fetch" }.count) "
                    + "xhr=\(paths.filter { $0 == "xhr" }.count) ws=\(paths.filter { $0 == "ws" }.count) "
                    + "nav=\(paths.filter { $0 == "nav" }.count) other=\(paths.filter { !["fetch", "xhr", "ws", "nav"].contains($0) }.count)"
            }
        }

        /// Starts on 127.0.0.1 with a random port.
        func start() async throws -> UInt16 {
            let parameters = NWParameters.tcp
            parameters.requiredLocalEndpoint = .hostPort(host: .ipv4(.loopback), port: .any)
            let listener = try NWListener(using: parameters)
            self.listener = listener
            listener.newConnectionHandler = { [weak self] connection in self?.accept(connection) }
            return try await withCheckedThrowingContinuation { continuation in
                let once = Once()
                listener.stateUpdateHandler = { state in
                    switch state {
                    case .ready:
                        if let port = listener.port?.rawValue, once.take() { continuation.resume(returning: port) }
                    case .failed(let error):
                        if once.take() { continuation.resume(throwing: error) }
                    default: break
                    }
                }
                listener.start(queue: queue)
            }
        }

        func stop() {
            listener?.cancel()
            lock.withLock { held.forEach { $0.cancel() }; held.removeAll() }
        }

        final class Gate: @unchecked Sendable {
            private let lock = NSLock()
            private var done = false
            func take() -> Bool { lock.withLock { if done { return false }; done = true; return true } }
        }

        private final class Once: @unchecked Sendable {
            private let lock = NSLock()
            private var done = false
            func take() -> Bool { lock.withLock { if done { return false }; done = true; return true } }
        }

        private func accept(_ connection: NWConnection) {
            lock.withLock { connections += 1; held.append(connection) }
            connection.start(queue: queue)
            read(connection, buffer: Data())
        }

        private func read(_ connection: NWConnection, buffer: Data) {
            connection.receive(minimumIncompleteLength: 1, maximumLength: 65_536) { [weak self] data, _, _, error in
                guard let self else { return }
                var buffer = buffer
                if let data { buffer.append(data) }
                guard let text = String(data: buffer, encoding: .utf8), text.contains("\r\n\r\n") else {
                    if error == nil { self.read(connection, buffer: buffer) }
                    return
                }
                self.respond(connection, to: text)
            }
        }

        private func respond(_ connection: NWConnection, to request: String) {
            let first = request.split(separator: "\r\n").first.map(String.init) ?? ""
            let parts = first.split(separator: " ")
            let target = parts.count > 1 ? String(parts[1]) : "/"
            let kind = target.split(separator: "?").first.map { String($0.dropFirst()) } ?? ""
            lock.withLock { paths.append(kind) }
            let lines = request.components(separatedBy: "\r\n")
            if let key = lines.first(where: { $0.lowercased().hasPrefix("sec-websocket-key:") })?
                .split(separator: ":", maxSplits: 1).last?.trimmingCharacters(in: .whitespaces) {
                let accept = Data(Insecure.SHA1.hash(data: Data((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").utf8)))
                    .base64EncodedString()
                let head = "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: \(accept)\r\n\r\n"
                connection.send(content: Data(head.utf8), completion: .contentProcessed { _ in })
                return
            }
            let body = "<html><body>ok</body></html>"
            let head = "HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nAccess-Control-Allow-Origin: *\r\nContent-Length: \(body.utf8.count)\r\nConnection: close\r\n\r\n\(body)"
            connection.send(content: Data(head.utf8), completion: .contentProcessed { _ in connection.cancel() })
        }
    }

    private final class LoadWaiter: NSObject, WKNavigationDelegate {
        var finished: CheckedContinuation<Void, Never>?
        var failed = 0
        func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
            finished?.resume()
            finished = nil
        }
        func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: any Error) {
            failed += 1
        }
    }

    private func page(port: UInt16) -> String {
        """
        <html><body><script>
        window.results = {};
        function mark(k, v) { window.results[k] = v; }
        function probeFetch(tag) {
          fetch('/fetch?' + tag).then(function (r) { return r.text(); })
            .then(function () { mark('fetch', 'arrived'); }, function (e) { mark('fetch', 'failed'); });
          return 1;
        }
        function probeXhr(tag) {
          var x = new XMLHttpRequest();
          x.open('GET', '/xhr?' + tag);
          x.onload = function () { mark('xhr', 'arrived'); };
          x.onerror = function () { mark('xhr', 'failed'); };
          x.send();
          return 1;
        }
        function probeWs(tag) {
          try {
            var w = new WebSocket('ws://127.0.0.1:\(port)/ws?' + tag);
            w.onopen = function () { mark('ws', 'open'); };
            w.onerror = function () { mark('ws', 'failed'); };
            w.onclose = function (e) { mark('ws', 'closed:' + e.code); };
          } catch (e) { mark('ws', 'threw'); }
          return 1;
        }
        function go(tag) { location.href = '/nav?' + tag; return 1; }
        </script></body></html>
        """
    }

    private func waitUntil(_ seconds: Double, _ done: () -> Bool) async {
        let end = Date().addingTimeInterval(seconds)
        while Date() < end, !done() { try? await Task.sleep(for: .milliseconds(100)) }
    }

    /// `evaluateJavaScript` that gives up (nil) instead of hanging the run.
    private func eval(_ web: WKWebView, _ script: String, within seconds: Double = 10) async -> String? {
        await withCheckedContinuation { (continuation: CheckedContinuation<String?, Never>) in
            let once = Listener.Gate()
            web.evaluateJavaScript(script) { value, _ in
                if once.take() { continuation.resume(returning: value.map { "\($0)" } ?? "") }
            }
            DispatchQueue.main.asyncAfter(deadline: .now() + seconds) {
                if once.take() { continuation.resume(returning: nil) }
            }
        }
    }

    func testTheRealBlockStopsFetchXhrWebSocketAndNavigationOfAPageAlreadyLoaded() async throws {
        let server = Listener()
        let port = try await server.start()
        defer { server.stop() }

        let configuration = WKWebViewConfiguration()
        let web = WKWebView(frame: CGRect(x: 0, y: 0, width: 320, height: 480), configuration: configuration)
        // On screen, so the page is not throttled as a hidden one.
        #if canImport(UIKit)
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 320, height: 480))
        window.addSubview(web)
        window.makeKeyAndVisible()
        #else
        let window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 320, height: 480),
            styleMask: [.titled], backing: .buffered, defer: false
        )
        window.contentView?.addSubview(web)
        window.makeKeyAndOrderFront(nil)
        #endif
        withExtendedLifetime(window) {}
        let waiter = LoadWaiter()
        web.navigationDelegate = waiter
        await withCheckedContinuation { continuation in
            waiter.finished = continuation
            web.loadHTMLString(page(port: port), baseURL: URL(string: "http://127.0.0.1:\(port)")!)
        }
        XCTAssertEqual(0, server.total, "the page itself came from a string")

        // The app's own rule list, compiled and installed the way it is.
        let compiled: WKContentRuleList? = await withCheckedContinuation { continuation in
            WKContentRuleListStore.default().compileContentRuleList(
                forIdentifier: EditorRequestRules.identifier,
                encodedContentRuleList: EditorRequestRules.blockEverything
            ) { list, _ in continuation.resume(returning: list) }
        }
        let list = try XCTUnwrap(compiled, "the rule list compiles")
        configuration.userContentController.add(list)
        let barrier = await eval(web, "1")
        XCTAssertNotNil(barrier, "the page answers behind the install")

        // a. blocked, page already loaded. The socket goes ALONE and first, so
        // no HTTP request to the same host is in flight: whatever stops it is
        // the rule, not the in-flight-request failure the lifted half avoids.
        // (The positive control below shows a lone socket does connect.)
        var ran: [String: String?] = [:]
        ran["probeWs"] = await eval(web, "probeWs('blocked')", within: 8)
        try await Task.sleep(for: .seconds(2))
        for channel in ["probeFetch", "probeXhr"] {
            ran[channel] = await eval(web, "\(channel)('blocked')", within: 8)
        }
        print("LIVEWEB blocked probes returned: \(ran)")
        XCTAssertFalse(ran.values.contains { $0 == nil }, "every probe ran: \(ran)")
        try await Task.sleep(for: .seconds(5))
        let blockedPage = await eval(web, "JSON.stringify(window.results)") ?? "(no answer)"
        let blockedWs = await eval(web, "String(window.results.ws)") ?? "(no answer)"
        let blockedFetch = await eval(web, "String(window.results.fetch)") ?? "(no answer)"
        let blockedXhr = await eval(web, "String(window.results.xhr)") ?? "(no answer)"
        _ = await eval(web, "go('blocked')")
        try await Task.sleep(for: .seconds(4))
        print("LIVEWEB blocked: \(server.summary) page=\(blockedPage) navigationFailures=\(waiter.failed)")
        XCTAssertTrue(blockedWs.hasPrefix("failed") || blockedWs.hasPrefix("closed:"), "the blocked socket failed or closed, never opened: \(blockedPage)")
        XCTAssertEqual("failed", blockedFetch, "the blocked fetch failed, never arrived: \(blockedPage)")
        XCTAssertEqual("failed", blockedXhr, "the blocked XHR failed, never arrived: \(blockedPage)")
        XCTAssertEqual(0, server.arrived("fetch"), "fetch")
        XCTAssertEqual(0, server.arrived("xhr"), "XMLHttpRequest")
        XCTAssertEqual(0, server.arrived("ws"), "WebSocket")
        XCTAssertEqual(0, server.arrived("nav"), "navigation")
        XCTAssertEqual(0, server.total, "rule installed: nothing reached the listener (\(server.summary))")

        // b. lifted: they arrive.
        configuration.userContentController.remove(list)
        let after = await eval(web, "1")
        XCTAssertNotNil(after, "the page still answers after the rule is lifted")
        // Fetch and XHR first, and let their responses finish before the
        // socket opens. Observed on macOS 26 (PR #320): a WebSocket opened while
        // an HTTP request to the same host and port is still in flight fails at
        // once (readyState 3, close code 1006) without reaching the listener,
        // with no rule list at all, so it says nothing about the lift.
        for channel in ["probeFetch", "probeXhr"] { _ = await eval(web, "\(channel)('open')", within: 8) }
        await waitUntil(15) { server.arrived("fetch") >= 1 && server.arrived("xhr") >= 1 }
        for _ in 0..<150 {
            let done = await eval(web, "window.results.fetch === 'arrived' && window.results.xhr === 'arrived'", within: 2)
            if done == "1" || done == "true" { break }
            try await Task.sleep(for: .milliseconds(100))
        }
        _ = await eval(web, "probeWs('open')", within: 8)
        await waitUntil(15) {
            server.arrived("fetch") >= 1 && server.arrived("xhr") >= 1 && server.arrived("ws") >= 1
        }
        _ = await eval(web, "go('open')")
        await waitUntil(15) { server.arrived("nav") >= 1 }
        print("LIVEWEB lifted: \(server.summary)")
        XCTAssertGreaterThanOrEqual(server.arrived("fetch"), 1, "fetch arrives once lifted")
        XCTAssertGreaterThanOrEqual(server.arrived("xhr"), 1, "XMLHttpRequest arrives once lifted")
        XCTAssertGreaterThanOrEqual(server.arrived("ws"), 1, "WebSocket arrives once lifted")
        XCTAssertGreaterThanOrEqual(server.arrived("nav"), 1, "navigation arrives once lifted")
    }

    /// Positive control for the blocked half: with NO rule list, a lone
    /// WebSocket probed the same way reaches the listener, so the blocked
    /// half's 0 is the rule and not the socket failing on its own.
    func testALoneWebSocketReachesTheListenerWithNoRuleList() async throws {
        let server = Listener()
        let port = try await server.start()
        defer { server.stop() }
        let configuration = WKWebViewConfiguration()
        let web = WKWebView(frame: CGRect(x: 0, y: 0, width: 320, height: 480), configuration: configuration)
        #if canImport(UIKit)
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 320, height: 480))
        window.addSubview(web)
        window.makeKeyAndVisible()
        #else
        let window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 320, height: 480),
            styleMask: [.titled], backing: .buffered, defer: false
        )
        window.contentView?.addSubview(web)
        window.makeKeyAndOrderFront(nil)
        #endif
        withExtendedLifetime(window) {}
        let waiter = LoadWaiter()
        web.navigationDelegate = waiter
        await withCheckedContinuation { continuation in
            waiter.finished = continuation
            web.loadHTMLString(page(port: port), baseURL: URL(string: "http://127.0.0.1:\(port)")!)
        }
        _ = await eval(web, "probeWs('blocked')", within: 8)
        await waitUntil(15) { server.arrived("ws") >= 1 }
        print("LIVEWEB control: \(server.summary)")
        XCTAssertEqual(1, server.arrived("ws"), "a lone WebSocket reaches the listener with no rule list")
    }
}
