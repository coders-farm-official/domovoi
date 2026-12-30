import Foundation

public struct HTTPResponse: Equatable {
    public var status: Int
    public var body: Data
    public init(status: Int, body: Data = Data()) {
        self.status = status
        self.body = body
    }
    public var text: String { String(decoding: body, as: UTF8.self) }
}

/// Health checks and Ollama's version (GET); the media watcher's notices
/// to the core (POST, JSON).
public protocol HTTPClient: AnyObject {
    /// nil when nothing answered (refused, timed out).
    func get(_ url: String, timeout: TimeInterval) -> HTTPResponse?
    func post(_ url: String, json: Data, headers: [String: String], timeout: TimeInterval) -> HTTPResponse?
}

extension HTTPClient {
    /// A client that only reads (the tests' fakes) answers nothing.
    public func post(_ url: String, json: Data, headers: [String: String], timeout: TimeInterval) -> HTTPResponse? { nil }
}

public final class URLSessionHTTP: HTTPClient {
    let session: URLSession
    let capture: BodyCapture

    /// `maxBytes`: the most of an answer's body that is read (the root
    /// helper reads answers from loopback addresses anything could serve);
    /// a longer one is cancelled and counts as no answer. Every caller here
    /// reads small JSON. `protocolClasses`: the tests' own server.
    public init(maxBytes: Int = 1 << 20, protocolClasses: [AnyClass]? = nil) {
        let c = URLSessionConfiguration.ephemeral
        c.connectionProxyDictionary = [:]       // loopback only: never a proxy
        c.requestCachePolicy = .reloadIgnoringLocalCacheData
        if let protocolClasses { c.protocolClasses = protocolClasses }
        capture = BodyCapture(maxBytes: maxBytes)
        session = URLSession(configuration: c, delegate: capture, delegateQueue: nil)
    }

    public func get(_ url: String, timeout: TimeInterval) -> HTTPResponse? {
        guard let u = URL(string: url) else { return nil }
        var req = URLRequest(url: u)
        req.timeoutInterval = timeout
        return send(req, timeout: timeout)
    }

    public func post(_ url: String, json: Data, headers: [String: String], timeout: TimeInterval) -> HTTPResponse? {
        guard let u = URL(string: url) else { return nil }
        var req = URLRequest(url: u)
        req.httpMethod = "POST"
        req.httpBody = json
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        for (k, v) in headers { req.setValue(v, forHTTPHeaderField: k) }
        req.timeoutInterval = timeout
        return send(req, timeout: timeout)
    }

    func send(_ req: URLRequest, timeout: TimeInterval) -> HTTPResponse? {
        let task = session.dataTask(with: req)
        let box = capture.register(task)
        task.resume()
        if box.done.wait(timeout: .now() + timeout + 2) == .timedOut {
            // No half an answer: what has come in so far is not the answer.
            capture.timedOut(task)
            task.cancel()
        }
        return capture.finish(task)
    }
}

/// Collects each task's answer, up to a limit.
final class BodyCapture: NSObject, URLSessionDataDelegate {
    final class Box {
        let done = DispatchSemaphore(value: 0)
        var status: Int?
        var body = Data()
        var over = false
        var timedOut = false
    }
    let maxBytes: Int
    let lock = NSLock()
    var boxes: [Int: Box] = [:]

    init(maxBytes: Int) { self.maxBytes = maxBytes }

    func register(_ t: URLSessionTask) -> Box {
        let b = Box()
        lock.lock(); boxes[t.taskIdentifier] = b; lock.unlock()
        return b
    }

    func timedOut(_ t: URLSessionTask) { lock.lock(); boxes[t.taskIdentifier]?.timedOut = true; lock.unlock() }

    /// An answer is the one asked for: a redirect is never followed (the
    /// 3xx itself is what the caller gets, and none of these callers expects
    /// one).
    func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
        box(task)?.status = response.statusCode
        completionHandler(nil)
    }

    func box(_ t: URLSessionTask) -> Box? { lock.lock(); defer { lock.unlock() }; return boxes[t.taskIdentifier] }

    func finish(_ t: URLSessionTask) -> HTTPResponse? {
        lock.lock()
        let b = boxes.removeValue(forKey: t.taskIdentifier)
        lock.unlock()
        guard let b, !b.over, !b.timedOut, let s = b.status else { return nil }
        return HTTPResponse(status: s, body: b.body)
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive response: URLResponse,
                    completionHandler: @escaping (URLSession.ResponseDisposition) -> Void) {
        guard let b = box(dataTask) else { completionHandler(.cancel); return }
        if let h = response as? HTTPURLResponse { b.status = h.statusCode }
        if response.expectedContentLength > Int64(maxBytes) {
            b.over = true
            completionHandler(.cancel)
            b.done.signal()
        } else {
            completionHandler(.allow)
        }
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive data: Data) {
        guard let b = box(dataTask), !b.over else { return }
        b.body.append(data)
        if b.body.count > maxBytes {
            b.over = true
            b.body = Data()
            dataTask.cancel()
            b.done.signal()
        }
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        box(task)?.done.signal()
    }
}
