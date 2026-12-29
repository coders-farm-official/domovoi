import Foundation
import os

// ===========================================================================
// Away chat's five requests, typed for the chat screen (1.5.0, §4), over a
// session that keeps one connection open while it is wanted.
// ===========================================================================

/// What the chat screen needs from away chat: the five requests, in the
/// shapes the home chat already reads (``ChatThreadList``,
/// ``ChatMessageList``, ``ServerEvent``), so the same screens draw both.
public protocol ChatAwayLink: AnyObject, Sendable {
    /// Every thread this phone may see (`chat.list`, all pages).
    func threads(archived: Bool) async throws -> ChatThreadList
    /// The newest messages of one chat (`chat.history`).
    func messages(_ chatID: Int64) async throws -> ChatMessageList
    /// Send one message (`chat.send`): the stored user turn, then the reply's
    /// events, as the home stream names them.
    func send(chatID: Int64?, clientID: String, text: String, picture: AwayPicture?) async throws -> AwaySendStart
    /// ``send(chatID:clientID:text:picture:)``, telling `writing` right before
    /// the request goes out on a connection: from then on the house may have
    /// the message. (A phone that is killed from here on reads the message
    /// as "may have been sent"; one that never got a connection doesn't.)
    func send(chatID: Int64?, clientID: String, text: String, picture: AwayPicture?,
              writing: @escaping @Sendable () -> Void) async throws -> AwaySendStart
    /// Pick up a reply still being written in `chatID` (`chat.stream`): nil
    /// when none is running.
    func resume(_ chatID: Int64) async throws -> AsyncThrowingStream<ServerEvent, Error>?
    /// Stop this phone's running reply in `chatID` (`chat.cancel`).
    func cancel(_ chatID: Int64) async throws -> Bool
    /// Answer the web-lookup card on the assistant row `messageID`
    /// (`chat.lookup`, 1.6.0): `decision` is `once`, `chat` or `no`. The
    /// RESP names the card's row; the reply's events follow, as a send's.
    func lookup(chatID: Int64, messageID: Int64, decision: String) async throws -> AwaySendStart
    /// A message is waiting for a house that can't be reached (`true`), or
    /// nothing waits any more or a try got through (`false`). While it
    /// waits, the link says "the house is silent" once, not on every try.
    func retryStretch(_ on: Bool)
    /// "Try now" (1.6.2): the cheapest request that proves the house answers,
    /// one `chat.list` for the newest chat. Reads and sends nothing else.
    func probe() async throws
}

extension ChatAwayLink {
    public func retryStretch(_ on: Bool) {}
    public func probe() async throws { _ = try await threads(archived: false) }

    /// A link that can't tell when the request is written says so at the
    /// start of the try (the safe side: it may have been).
    public func send(chatID: Int64?, clientID: String, text: String, picture: AwayPicture?,
                     writing: @escaping @Sendable () -> Void) async throws -> AwaySendStart {
        writing()
        return try await send(chatID: chatID, clientID: clientID, text: text, picture: picture)
    }
}

/// A send the house has stored: its chat (new or not), the user turn's id,
/// and the reply's events.
public struct AwaySendStart: Sendable {
    public let chatID: Int64
    public let messageID: Int64
    public let events: AsyncThrowingStream<ServerEvent, Error>

    public init(chatID: Int64, messageID: Int64, events: AsyncThrowingStream<ServerEvent, Error>) {
        self.chatID = chatID
        self.messageID = messageID
        self.events = events
    }
}

/// The away keys couldn't be read right now (a locked phone or any other
/// Keychain error but "not found"). A connect that meets it dials nothing and
/// fails as "can't reach the house right now": never as an unpinned house, a
/// DAC1 fallback or a pin break.
public struct AwayKeysUnavailable: Error, Equatable, Sendable {
    public init() {}
}

/// Whether this session's own side ended things (``AwaySession/stop()``).
/// Set before anything is stopped, so a close that follows is never taken for
/// the house hanging up. A flag, not error text.
final class AwayOwnClose: @unchecked Sendable {
    // @unchecked: `flag` is behind `lock`.
    private let lock = NSLock()
    private var flag = false
    var isSet: Bool { lock.lock(); defer { lock.unlock() }; return flag }
    func set() { lock.lock(); flag = true; lock.unlock() }
}

/// Lets the first silent close of a waiting stretch through and holds back
/// the rest (away chat retries a message for minutes; the house being silent
/// is one fact, not one per try). A close that isn't silence always goes
/// through, and so does everything outside a stretch.
final class AwayStretchGate: @unchecked Sendable {
    private let lock = NSLock()
    private var active = false
    private var fired = false

    func begin() { lock.lock(); active = true; fired = false; lock.unlock() }
    func end() { lock.lock(); active = false; fired = false; lock.unlock() }

    /// True when `why` is a repeat of silence already reported in this stretch.
    func swallows(_ why: AwayClosed) -> Bool {
        lock.lock(); defer { lock.unlock() }
        guard active else { return false }
        switch why {
        case .silent, .dac2Unanswered, .timedOut:
            if fired { return true }
            fired = true
            return false
        default:
            return false
        }
    }
}

/// Keeps one connection to the house open while it is wanted, opening a
/// fresh one when the last one ended (an idle close, a replaced one, a
/// dropped stream). The controller decides when it may run at all.
public actor AwaySession {

    private let enrolment: AwayEnrolment
    private let transport: any AwayTransport
    private let version: String
    private let clock: AwayClock
    private let handshakeTimeout: Double
    private let closedSink: @Sendable (AwayClosed) -> Void
    let stretch = AwayStretchGate()
    /// What this phone has pinned about the house's DAC2, read at each connect.
    private let pin: @Sendable () throws -> AwayPqPin?
    private let ownClose = AwayOwnClose()
    /// The house sent `revoked` on one of this session's connections: it has
    /// removed this phone (an `away.leave`, or it was revoked), so nothing is
    /// dialled again from this session. A later request, or a connect that
    /// was queued behind the leave, would only open Tor to be refused.
    /// New keys mean a new session, which starts clean.
    private let revoked = AwayOwnClose()
    /// A DAC2 handshake completed (the caller pins the house). False: the
    /// pin couldn't be stored, so the session is closed and not used.
    private let hybridCompleted: @Sendable () -> Bool
    /// A connection is open; `true` when it is a DAC2 one.
    private let opened: @Sendable (Bool) -> Void
    /// A frame came from the house on one of this session's connections.
    private let heard: @Sendable () -> Void
    /// The previous session's stop (B3): nothing opens before it finished,
    /// so the old session's stop can't reach the engine after this one's
    /// start and kill the new Tor.
    private let after: Task<Void, Never>?
    private var current: AwayConnection?
    private var opening: Task<AwayConnection, Error>?
    private var stopped = false
    /// The house asked for a pause (`retry_after`, §5): nothing is sent to it
    /// before this (the clock's time).
    private var notBefore: Double = 0

    public init(
        enrolment: AwayEnrolment,
        transport: any AwayTransport,
        version: String,
        clock: AwayClock = .system,
        handshakeTimeout: Double = AwayConnection.handshakeTimeoutSec,
        after: Task<Void, Never>? = nil,
        closed: @Sendable @escaping (AwayClosed) -> Void = { _ in },
        pin: @Sendable @escaping () throws -> AwayPqPin? = { nil },
        hybridCompleted: @Sendable @escaping () -> Bool = { true },
        opened: @Sendable @escaping (Bool) -> Void = { _ in },
        heard: @Sendable @escaping () -> Void = {}
    ) {
        self.heard = heard
        self.pin = pin
        self.hybridCompleted = hybridCompleted
        self.opened = opened
        self.after = after
        self.enrolment = enrolment
        self.transport = transport
        self.version = version
        self.clock = clock
        self.handshakeTimeout = handshakeTimeout
        let gate = stretch
        let revoked = revoked
        self.closedSink = { why in
            if why == .bye("revoked") { revoked.set() }
            if gate.swallows(why) { return }
            closed(why)
        }
    }

    /// A message began (or stopped) waiting for the house: see ``AwayStretchGate``.
    public nonisolated func retryStretch(_ on: Bool) {
        if on { stretch.begin() } else { stretch.end() }
    }

    /// The open connection, or a new one.
    public func connection() async throws -> AwayConnection {
        if stopped { throw AwayClosed.closedHere }
        if revoked.isSet { throw AwayClosed.bye("revoked") }
        if let current {
            var open = await current.isOpen
            // A hybrid connection older than 24 h is closed so this request
            // redials (pq.MAX_CONNECTION_SECONDS).
            if open, await current.isHybrid, await current.age >= AwayWire.hybridMaxAgeSeconds {
                await current.close()
                open = false
            }
            // A stop that came while this asked the connection never sees a
            // connect started now: nothing starts (Tor nobody would stop).
            if stopped { throw AwayClosed.closedHere }
            if open { return current }
        }
        if let opening {
            let connection = try await opening.value
            // Stopped while that connect ran: its first caller closes it.
            if stopped { throw AwayClosed.closedHere }
            return connection
        }
        let task = Task { [enrolment, transport, version, clock, handshakeTimeout, closedSink, after, pin, hybridCompleted, opened, ownClose, heard] () throws -> AwayConnection in
            await after?.value
            try Task.checkCancellation()
            // The pin is read BEFORE anything is dialled, and a read that
            // fails (a locked phone) ends the connect here: not as an
            // unpinned house (which may be sent DAC1), and nothing is dialled.
            let held = try pin()
            // The preface choice (1.6.0). Pinned: DAC2 only, never DAC1.
            // Not pinned: DAC2 first, and DAC1 ONLY when the stream closed
            // before message 2 (``AwayClosed/silent``, which the connection
            // reports for nothing else). A bad message 2, a timeout or a
            // failed first message is a failure here, never a fallback.
            #if DEBUG
            // Tests on a platform without the ML-KEM library (a Mac build of
            // the package) run the legacy DAC1 tests this way. Compiled out of
            // Release: no shipping build can choose it.
            if AwayPrefaceTestPolicy.classicOnly {
                let connection = try await Self.attempt(.classic, enrolment: enrolment, transport: transport,
                                                        version: version, clock: clock, timeout: handshakeTimeout,
                                                        closedSink: closedSink, silentIs: nil, ownClose: ownClose, heard: heard)
                opened(false)
                return connection
            }
            #endif
            let pinned = held?.speaks == true
            do {
                let connection = try await Self.attempt(.hybrid, enrolment: enrolment, transport: transport, version: version,
                                                        clock: clock, timeout: handshakeTimeout,
                                                        closedSink: closedSink, silentIs: pinned ? .dac2Unanswered : nil,
                                                        ownClose: ownClose, heard: heard)
                // R8M-PHONES-6: a new DAC2 session whose pin isn't stored is
                // not used: it is closed and the connect fails as "can't
                // reach the house" (the next try handshakes and pins again).
                guard hybridCompleted() else {
                    await connection.close()
                    throw AwayKeysUnavailable()
                }
                opened(true)
                return connection
            } catch AwayClosed.silent {
                // Only an unpinned house gets here (a pinned one's silence
                // came back as dac2Unanswered).
                AwayLog.fellBackToClassic()
            } catch AwayClosed.dac2Unanswered {
                AwayLog.pinnedHouseSilent()
                throw AwayClosed.dac2Unanswered
            }
            try Task.checkCancellation()
            let connection = try await Self.attempt(.classic, enrolment: enrolment, transport: transport, version: version,
                                                    clock: clock, timeout: handshakeTimeout,
                                                    closedSink: closedSink, silentIs: nil, ownClose: ownClose, heard: heard)
            opened(false)
            return connection
        }
        opening = task
        defer { opening = nil }
        let connection = try await task.value
        if stopped {
            // Stopped while this connect ran: ``stop()`` waits for this
            // connect and stops the transport after it (R7-TOR-4).
            await connection.close()
            throw AwayClosed.closedHere
        }
        current = connection
        return connection
    }

    /// One handshake attempt on a fresh stream. `silentIs`: for the DAC2
    /// attempt the session may follow with DAC1 (nil), a closure before
    /// message 2 isn't reported to the sink (the session decides what it
    /// was); for a pinned house it is reported as that.
    private static func attempt(
        _ preface: AwayPreface, enrolment: AwayEnrolment, transport: any AwayTransport, version: String,
        clock: AwayClock, timeout: Double, closedSink: @Sendable @escaping (AwayClosed) -> Void,
        silentIs: AwayClosed?, ownClose: AwayOwnClose, heard: @Sendable @escaping () -> Void
    ) async throws -> AwayConnection {
        let stream = try await transport.open(enrolment.endpoint, clientAuth: enrolment.clientAuth)
        let connection = AwayConnection(stream: stream, phoneKey: try enrolment.noiseKey(),
                                        housePublicKey: enrolment.houseNoisePublic, version: version, clock: clock,
                                        preface: preface)
        let mayFallBack = preface == .hybrid && silentIs == nil
        await connection.setOnHeard(heard)
        await connection.onClose { why in
            // Our own stop or a cancelled dial is never the house hanging
            // up: not silence, not an unanswered DAC2.
            if ownClose.isSet || Task.isCancelled {
                if why == .silent || why == .dac2Unanswered { return }
            }
            if why == .silent, preface == .hybrid {
                if mayFallBack { return }
                if let silentIs { closedSink(silentIs); return }
            }
            closedSink(why)
        }
        do {
            _ = try await connection.open(timeout: timeout)
        } catch AwayClosed.silent where preface == .hybrid {
            // Ended by us (a stop, a cancelled or overtaken dial): the house
            // didn't close on DAC2, so no DAC1 and no unanswered-DAC2.
            if ownClose.isSet || Task.isCancelled { throw AwayClosed.closedHere }
            if let silentIs { throw silentIs }
            throw AwayClosed.silent
        }
        return connection
    }

    /// The house said `retry_after` seconds (core-0078 follow-up): honour it.
    public func holdOff(_ seconds: Int) {
        let seconds = min(seconds, HouseSeconds.ceiling)
        guard seconds > 0 else { return }
        notBefore = max(notBefore, clock.now() + Double(seconds))
    }

    /// Refused here, as the house would, while its `retry_after` runs.
    public func checkHoldOff() throws {
        let left = notBefore - clock.now()
        if left > 0 {
            throw AwayErr(code: "rate", detail: "",
                          retryAfter: Int(min(left.rounded(.up), Double(HouseSeconds.ceiling))))
        }
    }

    /// Close the connection and stop the engine. The session opens nothing
    /// after this.
    ///
    /// A connect already under way may still land after the transport's
    /// stop (R7-TOR-4): this waits for it and, when it opened something,
    /// closes that and stops the transport again, all before this stop
    /// counts as done. The next session waits for this stop before it opens
    /// anything (`after`), so that late stop can never reach a newer
    /// session's Tor. The wait is short: the connect was cancelled, the
    /// transport's stop ends its open and the streams it had.
    ///
    /// The transport stops before the BYE (R7-TOR-5): Tor going takes the
    /// stream with it, so the BYE never waits behind a write stuck on a slow
    /// onion, and neither does Tor or the next session's connect.
    /// ``AwayConnection/close()`` doesn't wait long for one either.
    public func stop() async {
        stopped = true
        ownClose.set()
        let pending = opening
        pending?.cancel()
        let open = current
        current = nil
        await transport.stop()
        if let open { await open.close() }
        if let pending, let late = try? await pending.value {
            await transport.stop()
            await late.close()
        }
    }
}

/// The five requests over an ``AwaySession``.
public final class AwayChatClient: ChatAwayLink {

    /// How many `chat.list` pages are read for one list (50 each).
    static let maxListPages = 10
    /// How many `chat.history` pages are read for one chat.
    static let maxHistoryPages = 4

    private let session: AwaySession

    public init(session: AwaySession) { self.session = session }

    public func retryStretch(_ on: Bool) { session.retryStretch(on) }

    // MARK: answers

    private func answers(_ request: AwayRequest, picture: AwayPicture? = nil,
                         writing: (@Sendable () -> Void)? = nil) async throws -> AsyncThrowingStream<AwayAnswer, Error> {
        try await session.checkHoldOff()
        let connection = try await session.connection()
        if let picture, let max = await connection.hello?.maxPicture, picture.jpeg.count > Int(max) {
            // HOUSE_HELLO's max_picture: a picture the house would refuse
            // isn't sent at all.
            throw AwayErr(code: "too_large", detail: "")
        }
        writing?()
        return try await connection.request(request, picture: picture?.jpeg)
    }

    /// Note what the house refused (its code, logged; never the text), and
    /// its `retry_after`.
    private func noting<T>(_ work: () async throws -> T) async throws -> T {
        do {
            return try await work()
        } catch let err as AwayErr {
            AwayLog.refused(err.code)
            if let wait = err.retryAfter { await session.holdOff(wait) }
            throw err
        }
    }

    /// A request that ends with its `RESP`.
    private func resp(_ request: AwayRequest) async throws -> [String: Any] {
        try await noting {
            for try await answer in try await answers(request) {
                if case .resp(let body) = answer { return try AwayWire.houseObject(body) }
            }
            throw AwayClosed.lost
        }
    }

    private static func data(_ object: Any) throws -> Data {
        try JSONSerialization.data(withJSONObject: object)
    }

    // MARK: ChatAwayLink

    /// One `chat.list` page of one chat. If the connection is closed or
    /// failed this redials, as any request does: the same single connect the
    /// controller makes (a connect already running is joined, never doubled),
    /// and a hold-off the house asked for is respected.
    public func probe() async throws {
        _ = try await resp(.list(archived: false, limit: 1, cursor: nil))
    }

    public func threads(archived: Bool) async throws -> ChatThreadList {
        var all: [Any] = []
        var cursor: String?
        var seen: Set<String> = []
        var body: [String: Any] = [:]
        var people = PagePeople()
        for _ in 0..<Self.maxListPages {
            let page = try await resp(.list(archived: archived, limit: AwayWire.maxLimit, cursor: cursor))
            all += page["threads"] as? [Any] ?? []
            Self.keepAiOff(of: page, in: &body)
            people.note(page)
            guard let next = page["next"] as? String, !next.isEmpty else { break }
            // A cursor that doesn't move (the one just sent, or one already
            // seen) would be asked for again and again: stop (R8F-IOS-FIXES-4).
            guard next != cursor, seen.insert(next).inserted else { break }
            cursor = next
        }
        body["threads"] = all
        people.put(in: &body)
        return try DomovoiClient.decode(try Self.data(body), as: ChatThreadList.self)
    }

    /// The `person_id` of every page of one read. All pages must say the same
    /// (null included); pages that differ, or only some that say, are `mixed`
    /// and the copy treats the read as a change of person.
    struct PagePeople {
        private var first: String?
        private var value: Any = NSNull()
        private(set) var mixed = false
        mutating func note(_ page: [String: Any]) {
            let token = page.keys.contains("person_id") ? "\(page["person_id"] ?? NSNull())" : "absent"
            guard let first else {
                self.first = token
                value = page["person_id"] ?? NSNull()
                return
            }
            if token != first { mixed = true }
        }
        func put(in body: inout [String: Any]) {
            if mixed { body["person_mixed"] = true } else if let first, first != "absent" { body["person_id"] = value }
        }
    }

    /// The house's AI switch on a `chat.list` / `chat.history` page
    /// (core-0107: `ai_off`, `ai_off_notice`), passed on as the home chat
    /// reads it; the first page that says it counts (the newest answer). A
    /// house from before says nothing, and nothing is passed.
    static func keepAiOff(of page: [String: Any], in body: inout [String: Any]) {
        guard body["ai_off"] == nil, let off = page["ai_off"], !(off is NSNull) else { return }
        body["ai_off"] = off
        if let notice = page["ai_off_notice"] { body["ai_off_notice"] = notice }
    }

    public func messages(_ chatID: Int64) async throws -> ChatMessageList {
        var pages: [[Any]] = []
        var body: [String: Any] = [:]
        var thread: Any?
        var before: Int64?
        var people = PagePeople()
        for _ in 0..<Self.maxHistoryPages {
            let page = try await resp(.history(chatID: chatID, beforeID: before, limit: AwayWire.maxLimit))
            thread = thread ?? page["thread"]
            Self.keepAiOff(of: page, in: &body)
            people.note(page)
            // 1.6.0: the house answers a lookup card's buttons from away.
            if body["lookup_cards"] == nil, page["lookup_cards"] as? Bool == true { body["lookup_cards"] = true }
            let messages = page["messages"] as? [Any] ?? []
            // A page that is not older than the one asked for (the offset
            // didn't advance) is the same page again: not added, not asked
            // for again (R8F-IOS-FIXES-4).
            if let before, let oldest = (messages.first as? [String: Any])?["id"] as? NSNumber,
               oldest.int64Value >= before { break }
            pages.insert(messages, at: 0)
            guard page["more"] as? Bool == true,
                  let oldest = (messages.first as? [String: Any])?["id"] as? NSNumber else { break }
            before = oldest.int64Value
        }
        body["messages"] = pages.flatMap { $0 }
        people.put(in: &body)
        if let thread, !(thread is NSNull) { body["thread"] = thread }
        return try DomovoiClient.decode(try Self.data(body), as: ChatMessageList.self)
    }

    public func send(chatID: Int64?, clientID: String, text: String, picture: AwayPicture?) async throws -> AwaySendStart {
        try await send(chatID: chatID, clientID: clientID, text: text, picture: picture, writing: {})
    }

    public func send(chatID: Int64?, clientID: String, text: String, picture: AwayPicture?,
                     writing: @escaping @Sendable () -> Void) async throws -> AwaySendStart {
        let declared = picture.map { AwayPictureDeclaration(type: "jpeg", size: $0.jpeg.count, sha256: $0.sha256) }
        let (body, events) = try await noting {
            try await Self.split(try await answers(
                .send(chatID: chatID, clientID: clientID, text: text, picture: declared, adminGrant: nil),
                picture: picture, writing: writing))
        }
        let resp = try AwayWire.houseObject(body)
        guard let chat = (resp["chat_id"] as? NSNumber)?.int64Value,
              let message = (resp["message_id"] as? NSNumber)?.int64Value else {
            throw AwayWireError("a send's answer without its ids")
        }
        return AwaySendStart(chatID: chat, messageID: message, events: events)
    }

    public func resume(_ chatID: Int64) async throws -> AsyncThrowingStream<ServerEvent, Error>? {
        let (body, events) = try await noting { try await Self.split(try await answers(.stream(chatID: chatID))) }
        guard try AwayWire.houseObject(body)["streaming"] as? Bool == true else { return nil }
        return events
    }

    public func cancel(_ chatID: Int64) async throws -> Bool {
        try await resp(.cancel(chatID: chatID))["cancelled"] as? Bool ?? false
    }

    /// One of the calls' requests (``AwayCallSignalling``): its `RESP` and
    /// the `EVENT`s after it, as they come.
    public func callRequest(_ request: AwayRequest) async throws -> AsyncThrowingStream<AwayAnswer, Error> {
        try await noting { try await answers(request) }
    }

    public func lookup(chatID: Int64, messageID: Int64, decision: String) async throws -> AwaySendStart {
        let (body, events) = try await noting {
            try await Self.split(try await answers(.lookup(chatID: chatID, messageID: messageID, decision: decision)))
        }
        let resp = try AwayWire.houseObject(body)
        let chat = (resp["chat_id"] as? NSNumber)?.int64Value ?? chatID
        let message = (resp["message_id"] as? NSNumber)?.int64Value ?? messageID
        return AwaySendStart(chatID: chat, messageID: message, events: events)
    }

    /// Turn away chat off for this phone, from away (`away.leave`, §4.7):
    /// returns once the house has removed it (RESP `{}`, or its BYE
    /// `revoked` if that came first). Throws the house's ``AwayErr``
    /// (`unavailable`, `rate`: nothing happened) or why it wasn't reached.
    public func leave() async throws {
        do {
            _ = try await resp(.leave)
        } catch let closed as AwayClosed where closed == .bye("revoked") {
            return
        }
    }

    // MARK: events

    /// A request's `RESP`, and the `EVENT`s after it as the home stream's
    /// events, one for one: `delta` and `error` as they are, `done` carrying
    /// its stored message (the home stream's `done` is the row itself).
    static func split(_ answers: AsyncThrowingStream<AwayAnswer, Error>) async throws -> (Data, AsyncThrowingStream<ServerEvent, Error>) {
        let (events, continuation) = AsyncThrowingStream<ServerEvent, Error>.makeStream()
        let first: Data = try await withCheckedThrowingContinuation { (resp: CheckedContinuation<Data, Error>) in
            let task = Task {
                var answered = false
                do {
                    for try await answer in answers {
                        switch answer {
                        case .resp(let body):
                            if !answered {
                                answered = true
                                resp.resume(returning: body)
                            }
                        case .event(let body):
                            if let event = serverEvent(body) { continuation.yield(event) }
                        }
                    }
                    if !answered { resp.resume(throwing: AwayClosed.lost) }
                    continuation.finish()
                } catch {
                    if !answered { resp.resume(throwing: error) }
                    continuation.finish(throwing: error)
                }
            }
            continuation.onTermination = { _ in task.cancel() }
        }
        return (first, events)
    }

    static func serverEvent(_ body: Data) -> ServerEvent? {
        guard let object = try? AwayWire.houseObject(body), let type = object["type"] as? String else { return nil }
        switch type {
        case "done":
            let message = object["message"] as? [String: Any] ?? [:]
            guard let data = try? data(message) else { return nil }
            return ServerEvent(name: "done", data: String(decoding: data, as: UTF8.self))
        case "error":
            var out = object
            out.removeValue(forKey: "message")
            if (out["detail"] as? String ?? "").isEmpty {
                // §8 item 4: a too-large error comes without its words.
                out["detail"] = AwayStrings.somethingWrong
            }
            guard let data = try? data(out) else { return nil }
            return ServerEvent(name: "error", data: String(decoding: data, as: UTF8.self))
        default:
            return ServerEvent(name: type, data: String(decoding: body, as: UTF8.self))
        }
    }
}

/// What away chat logs: the house's refusal codes and nothing else (never a
/// message's text, a name or the onion).
enum AwayLog {
    private static let logger = Logger(subsystem: "org.codersfarm.domovoi", category: "away")
    private static let known: Set<String> = [
        "busy", "rate", "unavailable", "internal", "ai_off", "not_found", "forbidden", "bad_request",
        "too_large", "unsupported_picture", "already_answered",
    ]

    static func refused(_ code: String) {
        let said = known.contains(code) ? code : "other"
        logger.notice("away chat: the house answered ERR \(said, privacy: .public)")
    }

    /// The house's signed checks (R7-TOR-1): ``AwaySigned/Failure``'s codes
    /// only, never a key, an onion or an id.
    private static func failure(_ code: String) -> String {
        AwaySigned.Failure(rawValue: code)?.rawValue ?? "other"
    }

    /// An enrolment's answer didn't hold up and nothing was kept.
    static func setUpRefused(_ code: String) {
        let said = failure(code)
        logger.error("away chat: the enrolment answer was refused (\(said, privacy: .public)); nothing kept")
    }

    /// The pin record couldn't be read (a locked phone, any Keychain error but
    /// "not found"): the house is neither pinned nor unpinned for now.
    static func pinUnreadable() {
        logger.error("away chat: the DAC2 pin couldn't be read (Keychain); nothing is dialled, accepted or written on it")
    }

    /// The pin couldn't be written (the Keychain refused): the next signed
    /// document pins again; until then DAC1 isn't ruled out here.
    static func pinNotKept() {
        logger.error("away chat: the DAC2 pin couldn't be kept; the next signed document pins again")
    }

    /// A DAC2 attempt closed before message 2 on a house that isn't pinned:
    /// the one case that may say DAC1.
    static func fellBackToClassic() {
        logger.notice("away chat: the house closed on DAC2 before its answer; trying DAC1 (house not pinned)")
    }

    /// A pinned house didn't answer DAC2: no DAC1 is ever tried.
    static func pinnedHouseSilent() {
        logger.error("away chat: a house pinned to DAC2 didn't answer it; DAC1 is never tried")
    }

    /// A status couldn't be checked: not a pass, asked again later.
    static func statusNotChecked(_ code: String) {
        let said = failure(code)
        logger.notice("away chat: the house's status wasn't checked (\(said, privacy: .public)); asked again later")
    }

    /// The house's signed status holds keys this phone didn't make.
    static func statusNotOurs() {
        logger.error("away chat: the house held keys that aren't this phone's; dropped and set up again")
    }

    /// An enrolment landed after a wipe signal, and wasn't kept.
    static func setUpOvertaken() {
        logger.notice("away chat: an enrolment landed after the keys were wiped; nothing kept")
    }

    /// The signed `issued_at` is far from this phone's clock: a warning only.
    static func clockFarOff() {
        logger.notice("away chat: the house's signed time is more than 10 minutes from this phone's clock")
    }
}

/// The line the chat shows for anything away chat threw.
public func awayFailureLine(_ error: any Error, hadPicture: Bool = false) -> String {
    switch error {
    case let err as AwayErr: return AwayStrings.line(for: err, hadPicture: hadPicture)
    case let closed as AwayClosed: return AwayStrings.line(for: closed)
    case let wire as AwayWireError:
        if wire.reason == AwayRequest.tooLongReason { return AwayStrings.tooLong }
        return hadPicture ? AwayStrings.pictureFailed : AwayStrings.somethingWrong
    case is DecodingError, is DomovoiError: return AwayStrings.somethingWrong
    default: return AwayStrings.unreachable
    }
}

#if DEBUG
/// A test-only switch (Debug builds only): say DAC1 and nothing else, so the
/// tests written before DAC2 still run where the ML-KEM library isn't linked.
/// Nothing in the app sets it; ``AwaySession`` reads it, and only a Debug
/// build can.
enum AwayPrefaceTestPolicy {
    private static let lock = NSLock()
    nonisolated(unsafe) private static var _classicOnly = false

    static var classicOnly: Bool {
        get { lock.lock(); defer { lock.unlock() }; return _classicOnly }
        set { lock.lock(); _classicOnly = newValue; lock.unlock() }
    }
}
#endif
