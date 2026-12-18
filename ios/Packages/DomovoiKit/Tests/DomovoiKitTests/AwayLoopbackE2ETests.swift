import CoreGraphics
import Foundation
import ImageIO
import UniformTypeIdentifiers
import XCTest
@testable import DomovoiKit

/// The phone's away chat against a REAL house on loopback: the dashboard's
/// API for the enrolment, and the real away listener wired to the real core
/// and chat code (`ios/scripts/away_loopback_house.py`, which says how to run
/// both halves). Skipped unless `AWAY_E2E_CONFIG` names the file that script
/// wrote. No Tor: the DEBUG-only direct transport reaches the listener.
final class AwayLoopbackE2ETests: XCTestCase {

    struct Config: Decodable {
        let web: String
        let listener_port: UInt16
        let token_header: String
        let token: String
        let device_id: String
        let device_key: String
    }

    private func config() throws -> (Config, URL) {
        guard let path = ProcessInfo.processInfo.environment["AWAY_E2E_CONFIG"] else {
            throw XCTSkip("AWAY_E2E_CONFIG is not set: no loopback house to talk to")
        }
        let url = URL(fileURLWithPath: path)
        return (try JSONDecoder().decode(Config.self, from: Data(contentsOf: url)), url)
    }

    /// The enrolment routes over plain URLSession, with the headers the app's
    /// client adds for `/api/away` (the household token and the device key).
    private func api(_ c: Config) async throws -> AwayEnrolApi {
        let identity = try await awayHouseIdentity(web: c.web)
        return AwayEnrolApi(deviceID: { c.device_id }, identity: { identity }) { method, path, body, headers throws(DomovoiError) in
            var request = URLRequest(url: URL(string: c.web + path)!)
            request.httpMethod = method
            request.httpBody = body
            request.setValue("DomovoiApp", forHTTPHeaderField: "X-Requested-With")
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
            request.setValue(c.token, forHTTPHeaderField: c.token_header)
            request.setValue(c.device_key, forHTTPHeaderField: deviceKeyHeader)
            for (k, v) in headers { request.setValue(v, forHTTPHeaderField: k) }
            let answer: (Data, URLResponse)
            do {
                answer = try await URLSession.shared.data(for: request)
            } catch {
                throw DomovoiError.unreachable("\(error)")
            }
            let status = (answer.1 as? HTTPURLResponse)?.statusCode ?? 0
            guard (200...299).contains(status) else {
                throw DomovoiError.refused(ApiFailure(status: status, message: "HTTP \(status)",
                                                      body: String(decoding: answer.0, as: UTF8.self)))
            }
            return answer.0
        }
    }

    /// Noise, so the shrunk JPEG still needs several 65,000-byte pieces.
    private func photo() throws -> Data {
        let (w, h) = (1600, 1200)
        var seed: UInt32 = 11
        var pixels = [UInt8](repeating: 255, count: w * h * 4)
        for i in 0..<(w * h) {
            seed = seed &* 1_103_515_245 &+ 12_345
            pixels[i * 4] = UInt8(truncatingIfNeeded: seed >> 8)
            pixels[i * 4 + 1] = UInt8(truncatingIfNeeded: seed >> 16)
            pixels[i * 4 + 2] = UInt8(truncatingIfNeeded: seed >> 24)
        }
        let ctx = try XCTUnwrap(CGContext(data: &pixels, width: w, height: h, bitsPerComponent: 8, bytesPerRow: w * 4,
                                          space: CGColorSpaceCreateDeviceRGB(),
                                          bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue))
        let out = NSMutableData()
        let dest = try XCTUnwrap(CGImageDestinationCreateWithData(out as CFMutableData, UTType.jpeg.identifier as CFString, 1, nil))
        CGImageDestinationAddImage(dest, try XCTUnwrap(ctx.makeImage()), nil)
        XCTAssertTrue(CGImageDestinationFinalize(dest))
        return out as Data
    }

    private func drain(_ events: AsyncThrowingStream<ServerEvent, Error>) async throws -> [ServerEvent] {
        var out: [ServerEvent] = []
        for try await e in events { out.append(e) }
        return out
    }

    func testTheIPhoneChatsWithARealHouseOverLoopback() async throws {
        let (c, configURL) = try config()
        var said: [String] = []
        let api = try await api(c)

        // 1. Enrolment at home, over HTTP. The house's onion is "publishing"
        // until its first request (B1: anything but ready is getting ready).
        let enrolled = try await api.enrollment(server: c.web)
        let enrolment = enrolled.enrolment
        XCTAssertTrue(enrolment.onion.hasSuffix(".onion"))
        XCTAssertEqual(enrolment.port, 80)
        XCTAssertEqual(enrolled.state, "publishing", "the enrol answer's own state")
        let status = try await api.status()
        XCTAssertEqual(status.house, "on")
        XCTAssertTrue(status.enrolled)
        XCTAssertTrue(status.gettingReady, "publishing is getting ready")
        said.append("enrolled (onion \(enrolment.onion.prefix(8))…, state \(enrolled.state ?? "nil"): getting ready)")
        // The house rewrites the listener's phone list every 0.2 s.
        try await Task.sleep(for: .milliseconds(600))

        // 2. Away: the real listener, the real chat code.
        let transport = DirectAwayTransport(host: "127.0.0.1", port: c.listener_port)
        let session = AwaySession(enrolment: enrolment, transport: transport, version: "1.5.0", handshakeTimeout: 10)
        let client = AwayChatClient(session: session)
        // Words no house command claims, so the house's echoing model answers.
        let start = try await client.send(chatID: nil, clientID: AwayRequest.newClientID(),
                                          text: "Write me a short poem about the sea.", picture: nil)
        let events = try await drain(start.events)
        XCTAssertEqual(events.last?.name, "done")
        let done: ChatMessage? = events.last?.payload()
        XCTAssertEqual(done?.content, "you said: Write me a short poem about the sea.")
        let deltas = events.filter { $0.name == "delta" }.count
        said.append("chat.send: new chat \(start.chatID), \(deltas) deltas, done")
        let readyNow = try await api.status()
        XCTAssertEqual(readyNow.state, "ready")
        XCTAssertFalse(readyNow.gettingReady)
        said.append("publishing -> ready once a request arrived")

        let list = try await client.threads(archived: false)
        XCTAssertEqual(list.threads.map(\.id), [start.chatID], "private to this phone, and only its own")
        let history = try await client.messages(start.chatID)
        XCTAssertEqual(history.messages.map(\.role), ["user", "assistant"])
        XCTAssertEqual(history.thread?.id, start.chatID)
        let running = try await client.resume(start.chatID)
        XCTAssertNil(running)
        let cancelled = try await client.cancel(start.chatID)
        XCTAssertFalse(cancelled)
        said.append("chat.list, chat.history, chat.stream (none running), chat.cancel (nothing to stop)")

        // The same id again: the first answer, nothing posted twice (§8 item 3).
        let again = AwayRequest.newClientID()
        let first = try await client.send(chatID: start.chatID, clientID: again, text: "once", picture: nil)
        _ = try await drain(first.events)
        let repeated = try await client.send(chatID: start.chatID, clientID: again, text: "once", picture: nil)
        let repeatedEvents = try await drain(repeated.events)
        XCTAssertEqual(repeated.messageID, first.messageID)
        XCTAssertTrue(["done", "error"].contains(repeatedEvents.last?.name ?? ""))
        let afterRepeat = try await client.messages(start.chatID)
        XCTAssertEqual(afterRepeat.messages.filter { $0.content == "once" }.count, 1)
        said.append("a repeated client_id answered once")

        // 3. A picture: shrunk and stripped here, checked and re-encoded there.
        let picture = try XCTUnwrap(AwayPicture.prepare(try photo()))
        XCTAssertGreaterThan(picture.jpeg.count, 65_000, "more than one piece")
        let withPicture = try await client.send(chatID: start.chatID, clientID: AwayRequest.newClientID(),
                                                text: "What's in this?", picture: picture)
        let pictureEvents = try await drain(withPicture.events)
        let ending = pictureEvents.last
        XCTAssertTrue(["done", "error"].contains(ending?.name ?? ""))
        let rows = try await client.messages(start.chatID)
        let sentRow = rows.messages.first { $0.id == withPicture.messageID }
        XCTAssertEqual(sentRow?.images.count, 1, "the house kept the picture: a placeholder entry away")
        said.append("a \(picture.jpeg.count)-byte picture went in \((picture.jpeg.count + 64_999) / 65_000) pieces; the reply ended with \(ending?.name ?? "?")")

        // 4. The chat screen's own model on the away path.
        let model = await MainActor.run { () -> ChatModel in
            let store = InMemoryShellStore(serverURL: c.web, token: c.token)
            let container = AppContainer(store: store, vault: TokenVault(items: InMemoryKeychain()), lock: HouseholdLock())
            return ChatModel(in: container, deviceID: c.device_id, pins: ChatPinBook(place: SavedStateBox()))
        }
        await MainActor.run {
            model.useAway(client)
            model.startNewChat()
            XCTAssertTrue(model.send("And the timers?"))
        }
        let landed = await awayEventually(10) { !model.sending && model.openThread != nil }
        XCTAssertTrue(landed)
        let reread = await awayEventually(5) { model.transcript.messages.last?.content == "you said: And the timers?" }
        XCTAssertTrue(reread, "the reply, then the stored rows")
        said.append("ChatModel sent a new chat from away and drew the reply")

        // 5. The second batch.
        try await dropThenResend(c, enrolment, chat: start.chatID, said: &said)
        try await busyIsTheHouses(c, configURL, enrolment, chat: start.chatID, client: client, said: &said)
        try await yesNo(c, configURL, client: client, chat: start.chatID, said: &said)
        try await aiOff(c, configURL, client: client, said: &said)

        // 6. Turned off at home: the open connection is cut, the next is silence.
        let connection = try await session.connection()
        let closed = ClosedBox()
        await connection.onClose { closed.set($0) }
        try await api.unenroll()
        let cut = await awayEventually(10) { closed.value != nil }
        XCTAssertTrue(cut)
        XCTAssertEqual(closed.value, .bye("revoked"))
        await session.stop()
        let later = AwaySession(enrolment: enrolment, transport: transport, version: "1.5.0", handshakeTimeout: 10)
        do {
            _ = try await later.connection()
            XCTFail("a revoked phone got in")
        } catch let why as AwayClosed {
            XCTAssertEqual(why, .silent)
        }
        let after = try await api.status()
        XCTAssertFalse(after.enrolled)
        said.append("DELETE cut the open connection (BYE revoked); the next connect was silence; status enrolled:false")

        // 7. Off from away: away.leave over the Noise channel (§4.7).
        try await leaveFromAway(c, said: &said)
        // 8. Rate, last: the house limits this device for a minute after it.
        try await rate(c, chat: start.chatID, said: &said)

        try (said.joined(separator: "; ") + "\n").write(to: URL(fileURLWithPath: configURL.path + ".done"),
                                                      atomically: true, encoding: .utf8)
        print("away e2e: " + said.joined(separator: "\n  "))
    }

    // MARK: - the second batch (core-0078 to core-0104)

    /// Write one of the house's levers (`away_loopback_house.py` reads them
    /// every 0.2 s) and give it time to act.
    private func lever(_ configURL: URL, _ name: String, _ text: String = "") async throws {
        try text.write(to: URL(fileURLWithPath: configURL.path + "." + name), atomically: true, encoding: .utf8)
        try await Task.sleep(for: .milliseconds(700))
    }

    private func unlever(_ configURL: URL, _ name: String) async throws {
        try? FileManager.default.removeItem(at: URL(fileURLWithPath: configURL.path + "." + name))
        try await Task.sleep(for: .milliseconds(700))
    }

    @MainActor
    private static func chatModel(_ c: Config, _ link: any ChatAwayLink) -> ChatModel {
        let store = InMemoryShellStore(serverURL: c.web, token: c.token)
        let container = AppContainer(store: store, vault: TokenVault(items: InMemoryKeychain()), lock: HouseholdLock())
        let model = ChatModel(in: container, deviceID: c.device_id, pins: ChatPinBook(place: SavedStateBox()))
        model.useAway(link)
        return model
    }

    /// The connection drops right after a send went out, before its answer:
    /// the message is marked not sent, and "Tap to retry" sends it again with
    /// the same client_id, so the house keeps it once.
    private func dropThenResend(_ c: Config, _ enrolment: AwayEnrolment, chat: Int64, said: inout [String]) async throws {
        let transport = DropFirstSendTransport(inner: DirectAwayTransport(host: "127.0.0.1", port: c.listener_port))
        let session = AwaySession(enrolment: enrolment, transport: transport, version: "1.5.0", handshakeTimeout: 10)
        let link = RecordingLink(AwayChatClient(session: session))
        let model = await Self.chatModel(c, link)
        await MainActor.run { model.open(thread: chat, title: "e2e") }
        _ = await awayEventually(10) { !model.transcript.messages.isEmpty }
        // Long, so its request is the one big write; no trailing space (the
        // app trims what it sends).
        let words = "Tell me a story about this one, which went out just before the line dropped."
            + String(repeating: " It is a long message so its request is easy to spot.", count: 6)
        let sent = await MainActor.run { model.send(words) }
        XCTAssertTrue(sent)
        let marked = await awayEventually(15) { model.transcript.messages.contains { $0.notSent != nil } && !model.sending }
        XCTAssertTrue(marked, "marked not sent under the message")
        let failed = await MainActor.run { model.transcript.messages.first { $0.notSent != nil } }
        XCTAssertEqual(failed?.notSent, AwayStrings.unreachable)
        XCTAssertTrue(transport.dropped)
        let retried = await MainActor.run { failed.map { model.retryUnsent($0) } ?? false }
        XCTAssertTrue(retried)
        let landed = await awayEventually(15) { !model.sending && !model.transcript.messages.contains { $0.notSent != nil } }
        XCTAssertTrue(landed)
        let rows = try await link.messages(chat)
        XCTAssertEqual(rows.messages.filter { $0.content == words }.count, 1, "kept once")
        XCTAssertEqual(link.sendIDs.count, 2)
        XCTAssertEqual(Set(link.sendIDs).count, 1, "the resend reused the client_id")
        said.append("a send cut off before its answer was marked not sent; Tap to retry reused its client_id and the house kept it once")
        await session.stop()
    }

    /// ERR busy is the house's (a reply still running), said as such; it is
    /// never a timeout or a lock held on the phone.
    private func busyIsTheHouses(_ c: Config, _ configURL: URL, _ enrolment: AwayEnrolment, chat: Int64,
                                 client: AwayChatClient, said: inout [String]) async throws {
        try await lever(configURL, "slow")
        let running = try await client.send(chatID: chat, clientID: AwayRequest.newClientID(), text: "a slow one", picture: nil)
        let other = AwaySession(enrolment: enrolment, transport: DirectAwayTransport(host: "127.0.0.1", port: c.listener_port),
                                version: "1.5.0", handshakeTimeout: 10)
        do {
            _ = try await AwayChatClient(session: other).send(chatID: chat, clientID: AwayRequest.newClientID(),
                                                              text: "meanwhile", picture: nil)
            XCTFail("a second send while a reply runs")
        } catch let err as AwayErr {
            XCTAssertEqual(err.code, "busy")
            XCTAssertEqual(awayFailureLine(err), "Your house is still answering your last message.")
        }
        try await lever(configURL, "go")
        do { _ = try await drain(running.events) } catch {}
        await other.stop()
        said.append("a send while a reply ran: ERR busy, \"Your house is still answering your last message.\"")
    }

    /// A reply that asks a yes/no question carries stats.yes_no over the away
    /// wire; the Yes button sends "yes".
    private func yesNo(_ c: Config, _ configURL: URL, client: AwayChatClient, chat: Int64, said: inout [String]) async throws {
        try await lever(configURL, "ask", "\(chat)")
        let model = await Self.chatModel(c, client)
        await MainActor.run { model.open(thread: chat, title: "e2e") }
        let asked = await awayEventually(10) { model.transcript.messages.last?.stats?.yesNo == true }
        XCTAssertTrue(asked, "stats.yes_no came over chat.history")
        let offered = await MainActor.run { model.transcript.messages.last.map { model.offersYesNo($0) } ?? false }
        XCTAssertTrue(offered)
        let answered = await MainActor.run { model.answerYesNo(true) }
        XCTAssertTrue(answered)
        _ = await awayEventually(10) { !model.sending }
        let rows = try await client.messages(chat)
        let question = rows.messages.lastIndex { $0.stats?.yesNo == true }
        XCTAssertNotNil(question)
        if let question {
            XCTAssertEqual(rows.messages.dropFirst(question + 1).first?.content, "yes")
        }
        said.append("a yes/no reply came with stats.yes_no; Yes sent \"yes\"")
    }

    /// AI off: ERR ai_off's sentence is the reply, nothing stored, no ghost
    /// chat, the notice is up and the box stays.
    private func aiOff(_ c: Config, _ configURL: URL, client: AwayChatClient, said: inout [String]) async throws {
        try await lever(configURL, "aioff")
        let before = try await client.threads(archived: false).threads.count
        let model = await Self.chatModel(c, client)
        await MainActor.run { model.startNewChat() }
        let sent = await MainActor.run { model.send("What's the capital of Peru?") }
        XCTAssertTrue(sent)
        _ = await awayEventually(10) { !model.sending }
        let reply = await MainActor.run { model.transcript.messages.last }
        XCTAssertTrue(reply?.content.hasPrefix("AI is off on this house") == true, reply?.content ?? "")
        XCTAssertNil(reply?.error)
        let state = await MainActor.run { (model.newChat, model.openThread, model.aiOffNotice, model.canSend, model.modelControlsOffered) }
        XCTAssertTrue(state.0)
        XCTAssertNil(state.1, "no ghost chat")
        XCTAssertNotNil(state.2, "the notice is up")
        XCTAssertTrue(state.3, "the box stays usable")
        XCTAssertFalse(state.4, "no picture button")
        let after = try await client.threads(archived: false).threads.count
        XCTAssertEqual(after, before, "the chat made for it is gone at the house")
        try await unlever(configURL, "aioff")
        said.append("AI off: ERR ai_off's sentence was the reply, no chat left behind, the notice up, the box kept")
    }

    /// Off from away (§4.7) through the app's own model: away.leave, RESP {},
    /// the keys wiped, and the house says not enrolled.
    private func leaveFromAway(_ c: Config, said: inout [String]) async throws {
        let api = try await api(c)
        let keys = AwayKeyStore()
        let model = await MainActor.run {
            AwayModel(keys: keys, api: api, transport: DirectAwayTransport(host: "127.0.0.1", port: c.listener_port),
                      version: "1.5.0", server: { c.web })
        }
        await model.turnOn()
        let on = await MainActor.run { model.enrolled }
        XCTAssertTrue(on)
        try await Task.sleep(for: .milliseconds(600))
        await MainActor.run { model.controller.homeChanged(atHome: false) }
        await model.turnOff()
        let line = await MainActor.run { model.line }
        XCTAssertNil(line, line ?? "")
        XCTAssertNil(keys.enrolment, "the keys and the onion are gone")
        let status = try await api.status()
        XCTAssertFalse(status.enrolled)
        said.append("off from away: away.leave answered {}, the keys went, status enrolled:false")
    }

    /// ERR rate with retry_after: its own text, and nothing more goes to the
    /// house until it has run out.
    private func rate(_ c: Config, chat: Int64, said: inout [String]) async throws {
        let api = try await api(c)
        let enrolment = try await api.enroll(server: c.web)
        try await Task.sleep(for: .milliseconds(600))
        let session = AwaySession(enrolment: enrolment, transport: DirectAwayTransport(host: "127.0.0.1", port: c.listener_port),
                                  version: "1.5.0", handshakeTimeout: 10)
        let client = AwayChatClient(session: session)
        var refused: AwayErr?
        var asked = 0
        for _ in 0..<90 {
            asked += 1
            do { _ = try await client.cancel(chat) } catch let err as AwayErr { refused = err; break }
        }
        XCTAssertEqual(refused?.code, "rate")
        XCTAssertGreaterThan(refused?.retryAfter ?? 0, 0)
        if let refused { XCTAssertEqual(awayFailureLine(refused), "You're sending messages too fast. Wait a moment.") }
        do {
            try await session.checkHoldOff()
            XCTFail("not held off")
        } catch let err as AwayErr {
            XCTAssertEqual(err.code, "rate")
        }
        XCTAssertNotEqual(AwayStrings.busy, AwayStrings.rate)
        said.append("after \(asked) requests: ERR rate retry_after \(refused?.retryAfter ?? 0), \"You're sending messages too fast. Wait a moment.\", held off here")
        await session.stop()
    }
}

/// The first connection's stream is cut right after the first large write (a
/// chat.send's request); later connections are left alone. Each send's
/// client_id is noted from the request as the phone built it.
final class DropFirstSendTransport: AwayTransport, @unchecked Sendable {
    let inner: any AwayTransport
    private let lock = NSLock()
    private var _dropped = false
    private var opened = 0

    init(inner: any AwayTransport) { self.inner = inner }

    var available: Bool { true }
    var dropped: Bool { lock.lock(); defer { lock.unlock() }; return _dropped }

    func markDropped() { lock.lock(); _dropped = true; lock.unlock() }
    private func countOpen() -> Bool { lock.lock(); defer { lock.unlock() }; opened += 1; return opened == 1 }

    func open(_ endpoint: AwayEndpoint, clientAuth: AwayClientAuthKey) async throws -> any AwayByteStream {
        let stream = try await inner.open(endpoint, clientAuth: clientAuth)
        let first = countOpen()
        return first ? CutAfterBigWrite(stream, owner: self) : stream
    }

    func stop() async { await inner.stop() }
}

/// The away link, noting each send's client_id as the app built it.
final class RecordingLink: ChatAwayLink, @unchecked Sendable {
    let inner: AwayChatClient
    private let lock = NSLock()
    private var ids: [String] = []

    init(_ inner: AwayChatClient) { self.inner = inner }

    var sendIDs: [String] { lock.lock(); defer { lock.unlock() }; return ids }
    private func note(_ id: String) { lock.lock(); ids.append(id); lock.unlock() }

    func threads(archived: Bool) async throws -> ChatThreadList { try await inner.threads(archived: archived) }
    func messages(_ chatID: Int64) async throws -> ChatMessageList { try await inner.messages(chatID) }
    func send(chatID: Int64?, clientID: String, text: String, picture: AwayPicture?) async throws -> AwaySendStart {
        note(clientID)
        return try await inner.send(chatID: chatID, clientID: clientID, text: text, picture: picture)
    }
    func resume(_ chatID: Int64) async throws -> AsyncThrowingStream<ServerEvent, Error>? { try await inner.resume(chatID) }
    func cancel(_ chatID: Int64) async throws -> Bool { try await inner.cancel(chatID) }
    func lookup(chatID: Int64, messageID: Int64, decision: String) async throws -> AwaySendStart {
        try await inner.lookup(chatID: chatID, messageID: messageID, decision: decision)
    }
}

final class CutAfterBigWrite: AwayByteStream, @unchecked Sendable {
    let inner: any AwayByteStream
    weak var owner: DropFirstSendTransport?
    private let lock = NSLock()
    private var cut = false

    init(_ inner: any AwayByteStream, owner: DropFirstSendTransport) {
        self.inner = inner
        self.owner = owner
    }

    func read() async throws -> Data { try await inner.read() }

    func write(_ data: Data) async throws {
        try await inner.write(data)
        if cutNow(data.count) {
            owner?.markDropped()
            await inner.close()
        }
    }

    func close() async { await inner.close() }

    private func cutNow(_ size: Int) -> Bool {
        lock.lock(); defer { lock.unlock() }
        if cut || size < 300 { return false }
        cut = true
        return true
    }
}
