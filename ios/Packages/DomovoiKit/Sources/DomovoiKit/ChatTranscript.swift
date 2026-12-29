import Foundation

/// One message of the conversation, including the reply being written right
/// now — `LiveMessage` (`ChatScreen.kt:234`).
///
/// A value rather than Android's observable class: there is one writer (the
/// stream) and one reader (the view), and a `struct` makes
/// ``ChatTranscript/apply(_:)`` a pure function of (transcript, event) that a
/// test can exercise without a socket. Android's version is a class because
/// Compose needs per-field `mutableStateOf` to avoid redrawing the whole list
/// on every token; SwiftUI's diffing over an `Equatable` array does that job.
/// Deliberately **not** `Identifiable`: the list's identity is ``ordinal`` and
/// not ``id``, and a synthesised `Identifiable` on an optional `id` is exactly
/// the trap that comment is about.
public struct ChatLiveMessage: Equatable, Sendable {

    /// `"user"` or `"assistant"`.
    public let role: String

    public var content: String

    /// The server's row id, once there is one. Nil while a reply is being
    /// written, and for a person's turn, **which the server never sends a row
    /// back for** (`ChatScreen.kt:747`).
    public var id: Int64?

    /// ISO 8601: the server's spelling where there is a row, and this phone's
    /// clock where there is not one yet.
    public var createdAt: String?

    public var model: String?
    public var error: String?
    /// The server's code for ``error`` (`stats.error_code`, or the live
    /// stream's `error` event); nil for an error this phone made.
    public var errorCode: String?

    /// Still being written.
    public var pending: Bool

    public var stats: ChatStats?

    /// Which install sent it: ``ChatStrings/thisPhone`` for this one, the
    /// device's own name for another, its id when the house has no name for it
    /// (`ChatScreen.kt:523`).
    public var device: String?

    /// `"voice"` for a turn said into the chat mic. Carried, undrawn — the
    /// microphone is its own batch with its own permission.
    public var source: String?

    /// Who voice identification heard. Carried; it reaches a person only in
    /// the share text (``ChatRules/shareText(title:messages:)``).
    public var speakerName: String?

    /// Whether "try again" may replace this reply.
    public var retryable: Bool

    /// This row carries a picture, a document, a doc reply or a draft — all
    /// four **deliberately undrawn**; see ``ChatMessage/hasDocuments``. Kept so
    /// the batch that draws them has the fact, and so a reader of this file can
    /// see that the omission was a decision rather than an oversight.
    public var hasAttachments: Bool

    /// A letter photo that gave no words (``ChatMessage/docReadNothing``).
    public var docReadNothing: Bool = false

    /// How many pictures the row carries (`images`). Away chat (1.5.0) draws
    /// a placeholder for each one this phone doesn't hold itself.
    public var pictures: Int

    /// This phone's own message that never reached the house (away chat,
    /// core-0098): why, said directly under it, with "Not sent. Tap to
    /// retry". Nil for every message the house has.
    public var notSent: String?
    /// Whether sending it again could work (a dropped connection, busy,
    /// rate, unavailable): "Not sent. Tap to retry" is offered only then.
    public var notSentRetryable: Bool = false
    /// This phone's own message the house can't be reached for yet: away
    /// chat keeps trying for a while, and it reads "Sending…" meanwhile.
    public var waiting: Bool = false
    /// A try for this message was in flight when it stopped: the house may
    /// already have it. Drawn as "May have been sent. Tap to retry".
    public var mayHaveBeenSent: Bool = false

    /// The list's identity, assigned once when the message joins the
    /// transcript and never reused.
    ///
    /// A reply being written has no server id, so `id` cannot be the identity:
    /// a list keyed on it would re-create (and re-animate) the pending row on
    /// every token, and two pending rows would collide on `nil`.
    public internal(set) var ordinal: Int

    public init(
        role: String,
        content: String = "",
        id: Int64? = nil,
        createdAt: String? = nil,
        model: String? = nil,
        error: String? = nil,
        errorCode: String? = nil,
        pending: Bool = false,
        stats: ChatStats? = nil,
        device: String? = nil,
        source: String? = nil,
        speakerName: String? = nil,
        retryable: Bool = false,
        hasAttachments: Bool = false,
        pictures: Int = 0,
        notSent: String? = nil,
        ordinal: Int = 0
    ) {
        self.role = role
        self.content = content
        self.id = id
        self.createdAt = createdAt
        self.model = model
        self.error = error
        self.errorCode = errorCode
        self.pending = pending
        self.stats = stats
        self.device = device
        self.source = source
        self.speakerName = speakerName
        self.retryable = retryable
        self.hasAttachments = hasAttachments
        self.pictures = pictures
        self.notSent = notSent
        self.ordinal = ordinal
    }

    /// The server's kept row for a reply that streamed into this one
    /// (`finishWith`, `ChatScreen.kt:221`).
    ///
    /// **The kept text replaces what streamed**, which is the point of the
    /// `done` event rather than a nicety: the row carries the real id, the
    /// model and `retryable`, and for a reply the server checked before keeping
    /// it (citations of passages it never gave are taken out) the row and not
    /// the stream is what the reply says. A live reply left as the stream's
    /// guess would also have no id, so nothing could be retried or shared.
    ///
    /// `content` is **not** replaced when the row carries an error: a reply
    /// that failed half-written has words on screen and an empty `content` in
    /// its row, and taking the words away would leave an error with nothing
    /// above it.
    public mutating func finish(with row: ChatMessage) {
        id = row.id > 0 ? row.id : nil
        createdAt = row.createdAt
        model = row.model ?? model
        stats = row.stats
        if let rowError = row.error { error = rowError }
        if let code = row.stats?.errorCode { errorCode = code }
        retryable = row.retryable
        hasAttachments = row.hasAttachments
        docReadNothing = row.docReadNothing
        pictures = row.images.count
        if row.error == nil { content = row.content }
    }

    /// The row as the share text reads it (`LiveMessage.asRow`,
    /// `ChatScreen.kt:1298`).
    public var asRow: ChatMessage {
        ChatMessage(role: role, content: content, error: error, speakerName: speakerName)
    }
}

extension ChatMessage {

    /// Whether this row has any of the four undrawn attachments.
    var hasAttachments: Bool {
        !images.isEmpty || hasDocuments || hasDocReply || hasDraft
    }

    /// The row as a transcript entry (`loadMessages`, `ChatScreen.kt:508`).
    ///
    /// - Parameter thisDeviceID: this install's device id. A message sent from
    ///   **here** is attributed to ``ChatStrings/thisPhone`` rather than to
    ///   whatever the house named this phone, so a person reading one thread on
    ///   two devices can tell which words were theirs.
    func live(ordinal: Int, thisDeviceID: String?) -> ChatLiveMessage {
        let device: String?
        if let deviceID, let thisDeviceID, !thisDeviceID.isEmpty, deviceID == thisDeviceID {
            device = ChatStrings.thisPhone
        } else {
            device = deviceName ?? deviceID
        }
        var message = ChatLiveMessage(
            role: role,
            content: content,
            id: id > 0 ? id : nil,
            createdAt: createdAt,
            model: model,
            error: error,
            errorCode: stats?.errorCode,
            pending: false,
            stats: stats,
            device: device,
            source: source,
            speakerName: speakerName,
            retryable: retryable,
            hasAttachments: hasAttachments,
            pictures: images.count,
            ordinal: ordinal
        )
        message.docReadNothing = docReadNothing
        return message
    }
}

/// What one event of the stream did, so a caller can react without reading the
/// transcript back and guessing.
///
/// The names the stream can carry are `delta`, `replace`, `error`, `done`,
/// `job`, `progress`, `status` and `lookup_permission`. **The last two are not
/// in the map** and are in the server (`chat.py:1431` and `:1862`). An event
/// this app does not read must not end a reply, so each is ignored **by name**,
/// with the feature it belongs to named beside it.
public enum ChatStreamStep: Equatable, Sendable {
    /// More words arrived.
    case delta(String)
    /// The reply is this text from now on (`event: replace`, 1.4.1), and
    /// later deltas append to it. Empty: start over, a web answer follows.
    case replaced(String)
    /// The server said why the reply stopped.
    case failed(detail: String, code: String?, model: String?)
    /// The persisted row arrived. `kept` is a retry that failed and left the
    /// old reply in place; `replaces` is the id a successful retry removed.
    case finished(kept: Bool, replaces: Int64?)
    /// A named event this app does not read, ignored deliberately.
    case ignored(String)
    /// An event this app **does** read and could not decode. The stream carries
    /// on: half a reply beats none, and a `done` that will not parse is a
    /// server this build does not understand rather than a reason to throw the
    /// words already on screen away.
    case unreadable(String)
}

/// How a stream ended, which is not the same question as what its last event
/// was.
public enum ChatStreamEnd: Equatable, Sendable {
    /// A `done` row landed and the reply is the server's.
    case finished
    /// A retry failed: the reply that was there is back, and this is the
    /// failure's own words for the caller to say.
    case keptOldReply(String?)
    /// The stream stopped without a `done`. The words it managed are kept,
    /// with its error if it gave one.
    case unfinished(String?)
    /// There was no reply being written.
    case nothingRunning
}

/// The conversation: the messages, the reply being written, and the reply a
/// retry may have to put back.
///
/// **Every decision about the stream is in here**, which is the point: part 2
/// draws this and has no `if` of its own to get wrong. Three are not obvious,
/// and each has a test:
///
///  1. **The live reply is replaced by the `done` row**, never left as the
///     stream's guess (``ChatLiveMessage/finish(with:)``).
///  2. **A retry that fails puts the old reply back.** Android gets there by
///     re-reading the whole thread afterwards (`ChatScreen.kt:880`); this keeps
///     the row it took out and restores it, which is the same end state without
///     the extra read — and without the moment in between where the screen
///     shows a reply the server does not have.
///  3. **A retry can end with no `done` at all.** The `already_retried` branch
///     (`chat.py:1656`) sends `error` and closes. The old reply is still the
///     thread's, so ``finishStream(atISO:)`` restores it; without that the
///     transcript would keep a pending reply that is never coming.
public struct ChatTranscript: Equatable, Sendable {

    public private(set) var messages: [ChatLiveMessage] = []

    /// How much of ``messages`` is drawn (``ChatTranscriptWindow``, D64).
    ///
    /// The transcript keeps all of the thread — share, "try again" and the
    /// window divider are all computed over the whole of it — and this is
    /// only how much of it the view builds.
    public private(set) var window = ChatTranscriptWindow()

    /// Where the reply being written is, if there is one.
    public private(set) var liveIndex: Int?

    /// The reply a retry took out, kept until the retry settles.
    private var stashed: ChatLiveMessage?

    /// Whether a `done` row replaced the live reply during this stream.
    private var replaced = false

    private var nextOrdinal = 0

    public init() {}

    public var isEmpty: Bool { messages.isEmpty }

    /// The reply being written, if there is one.
    public var live: ChatLiveMessage? {
        guard let liveIndex, messages.indices.contains(liveIndex) else { return nil }
        return messages[liveIndex]
    }

    /// What the chat scrolls to the foot on: moves on every new row (the
    /// newest row's ordinal, so two equal messages still count), on a growing
    /// reply and when it stops pending. Not the last row's words alone: a
    /// thread opened, or a message sent, whose words match the last one's
    /// moved nothing and left the list at its old place.
    public var followKey: String {
        let last = messages.last
        return "\(messages.count):\(last?.ordinal ?? -1):\(last?.content.count ?? 0):\(last?.pending ?? false)"
    }

    /// Whether a stream is running.
    public var streaming: Bool { liveIndex != nil }

    /// Whether a retry is the stream that is running.
    public var retrying: Bool { stashed != nil }

    /// Where the window divider goes, if anywhere
    /// (``ChatRules/windowDividerIndex(ids:fromId:)``).
    public var windowDividerIndex: Int? {
        ChatRules.windowDividerIndex(
            ids: messages.map(\.id),
            fromId: ChatRules.windowFromId(messages)
        )
    }

    /// Whether "try again" is offered now (``ChatRules/canRetry(_:)``).
    public var canRetry: Bool { liveIndex == nil && ChatRules.canRetry(messages) }

    // MARK: - how much of it is drawn (D64)

    /// How many messages are hidden above the window, zero for a conversation
    /// that is drawn whole. The "show earlier" control's own gate.
    public var earlierCount: Int { window.earlierCount(of: messages.count) }

    /// The messages the view builds: the window's, newest last.
    ///
    /// `drawn` and not a narrower `messages`: every other reader of this type
    /// wants the whole thread — the share text, "try again" and the window
    /// divider all compute over all of it — and a property that quietly
    /// returned a slice would make the cap their problem too.
    public var drawn: ArraySlice<ChatLiveMessage> {
        messages.dropFirst(window.firstDrawn(of: messages.count))
    }

    /// Show one page more of the earlier messages.
    public mutating func showEarlier() {
        window.showEarlier(of: messages.count)
    }

    // MARK: - loading a thread

    /// Replace everything with the thread the server has (`loadMessages`,
    /// `ChatScreen.kt:508`).
    ///
    /// **Refused while a reply is being written**: a load mid-stream would take
    /// the reply away mid-sentence. Android's only mid-stream loader is its
    /// retry, which this type handles itself. Returns whether it loaded.
    @discardableResult
    public mutating func load(_ rows: [ChatMessage], thisDeviceID: String?) -> Bool {
        guard liveIndex == nil else { return false }
        stashed = nil
        replaced = false
        // A different thread starts at its newest page: the window is a
        // reading position in the thread that was open, and carrying it into
        // the next one would open a short chat scrolled to nowhere.
        window.reset()
        // A message that never reached the house isn't in its rows: it stays,
        // at the end, until it is sent again (core-0098).
        let unsent = messages.filter { $0.notSent != nil || $0.waiting }
        messages = rows.map { row in
            let message = row.live(ordinal: nextOrdinal, thisDeviceID: thisDeviceID)
            nextOrdinal += 1
            return message
        } + unsent
        return true
    }

    /// Forget everything — a different thread, or a different house.
    public mutating func clear() {
        messages = []
        liveIndex = nil
        stashed = nil
        replaced = false
        window.reset()
    }

    // MARK: - sending

    /// The person's turn, then the pending reply under it (`send`,
    /// `ChatScreen.kt:749`).
    ///
    /// The user row is stamped **here** and not by the server: the server sends
    /// no row back for it, and the two clocks agree to the second on a LAN
    /// (`ChatScreen.kt:747`).
    @discardableResult
    public mutating func beginSend(content: String, atISO: String, pictures: Int = 0) -> Int {
        let ordinal = nextOrdinal
        append(ChatLiveMessage(
            role: "user",
            content: content,
            createdAt: atISO,
            device: ChatStrings.thisPhone,
            hasAttachments: pictures > 0,
            pictures: pictures
        ))
        appendPendingReply()
        return ordinal
    }

    /// The house can't be reached yet (away chat): the pending reply goes
    /// and the person's message stays, marked waiting, until it is sent, or
    /// fails (``failWaiting(_:_:retryable:)``), or is dropped
    /// (``removeWaiting(_:)``). Returns the message's ordinal.
    @discardableResult
    public mutating func suspendSend() -> Int? {
        guard let index = liveIndex, messages.indices.contains(index) else { return nil }
        messages.remove(at: index)
        liveIndex = nil
        stashed = nil
        replaced = false
        let mine = index - 1
        guard messages.indices.contains(mine), messages[mine].role == "user" else { return nil }
        messages[mine].waiting = true
        return messages[mine].ordinal
    }

    /// A message queued behind a waiting one: on screen at once, marked
    /// waiting, no reply under it yet. Returns its ordinal.
    @discardableResult
    public mutating func appendWaiting(content: String, atISO: String, pictures: Int = 0) -> Int {
        let ordinal = nextOrdinal
        append(ChatLiveMessage(role: "user", content: content, createdAt: atISO, device: ChatStrings.thisPhone,
                               hasAttachments: pictures > 0, pictures: pictures))
        if let i = messages.lastIndex(where: { $0.ordinal == ordinal }) { messages[i].waiting = true }
        return ordinal
    }

    /// A waiting message is being sent now: no longer waiting, with the
    /// pending reply right under it. False when it isn't there or a reply
    /// is live.
    @discardableResult
    public mutating func beginReply(after ordinal: Int) -> Bool {
        guard liveIndex == nil, let i = messages.firstIndex(where: { $0.ordinal == ordinal }) else { return false }
        messages[i].waiting = false
        var reply = ChatLiveMessage(role: "assistant", pending: true)
        reply.ordinal = nextOrdinal
        nextOrdinal += 1
        messages.insert(reply, at: i + 1)
        liveIndex = i + 1
        return true
    }

    /// A waiting message ran out of time: marked not sent, as any send that
    /// never reached the house.
    public mutating func failWaiting(_ ordinal: Int, _ line: String, retryable: Bool = true, mayHaveBeenSent: Bool = false) {
        guard let i = messages.firstIndex(where: { $0.ordinal == ordinal && $0.waiting }) else { return }
        messages[i].waiting = false
        messages[i].mayHaveBeenSent = mayHaveBeenSent
        messages[i].notSent = line
        messages[i].notSentRetryable = retryable
    }

    /// The person took a waiting message back: it goes. False when it isn't
    /// waiting.
    @discardableResult
    public mutating func removeWaiting(_ ordinal: Int) -> Bool {
        guard let i = messages.firstIndex(where: { $0.ordinal == ordinal && $0.waiting }) else { return false }
        messages.remove(at: i)
        return true
    }

    /// Pick up a reply the house is still writing (away chat's `chat.stream`,
    /// 1.5.0): a pending reply after the rows already loaded, which the
    /// stream's first `delta` (everything so far) fills. False while a reply
    /// is already live here.
    @discardableResult
    public mutating func beginResume() -> Bool {
        guard liveIndex == nil else { return false }
        appendPendingReply()
        return true
    }

    /// Take the last reply out and put a pending one in its place (`retry`,
    /// `ChatScreen.kt:847`). False when ``canRetry`` says no, or a stream is
    /// already running.
    @discardableResult
    public mutating func beginRetry() -> Bool {
        guard canRetry else { return false }
        stashed = messages.removeLast()
        replaced = false
        appendPendingReply()
        return true
    }

    private mutating func appendPendingReply() {
        append(ChatLiveMessage(role: "assistant", pending: true))
        liveIndex = messages.count - 1
    }

    /// A message kept on the phone that never reached the house (the away
    /// outbox, ``AwayKeptStore``): drawn as the person's own, "Not sent", at
    /// the end, or above the message `before`. Returns its ordinal. Nothing
    /// here sends it: only the person's tap does.
    @discardableResult
    public mutating func appendUnsent(
        content: String, atISO: String, pictures: Int, line: String, retryable: Bool,
        mayHaveBeenSent: Bool, before: Int? = nil
    ) -> Int {
        var message = ChatLiveMessage(role: "user", content: content, createdAt: atISO, device: ChatStrings.thisPhone,
                                      hasAttachments: pictures > 0, pictures: pictures)
        message.ordinal = nextOrdinal
        nextOrdinal += 1
        message.notSent = line
        message.notSentRetryable = retryable
        message.mayHaveBeenSent = mayHaveBeenSent
        if let before, let i = messages.firstIndex(where: { $0.ordinal == before }) {
            messages.insert(message, at: i)
        } else {
            messages.append(message)
        }
        return message.ordinal
    }

    /// The send just begun is dropped whole (the person's message and the
    /// pending reply under it): it was refused before it left the phone.
    /// Returns the ordinal of the message dropped.
    @discardableResult
    public mutating func abandonSend() -> Int? {
        guard let index = liveIndex, messages.indices.contains(index) else { return nil }
        messages.remove(at: index)
        liveIndex = nil
        stashed = nil
        replaced = false
        let mine = index - 1
        guard messages.indices.contains(mine), messages[mine].role == "user" else { return nil }
        return messages.remove(at: mine).ordinal
    }

    /// A message that wasn't sent, taken out (the person deleted it, or it
    /// moved to a new chat). False when it isn't there as one.
    @discardableResult
    public mutating func removeUnsent(_ ordinal: Int) -> Bool {
        guard let i = messages.firstIndex(where: { $0.ordinal == ordinal && $0.notSent != nil }) else { return false }
        if let live = liveIndex, live > i { liveIndex = live - 1 }
        messages.remove(at: i)
        return true
    }

    private mutating func append(_ message: ChatLiveMessage) {
        var copy = message
        copy.ordinal = nextOrdinal
        nextOrdinal += 1
        messages.append(copy)
    }

    // MARK: - the stream

    /// Apply one event to the reply being written, and say what it did.
    ///
    /// Does nothing when there is no live reply: an event that arrives after a
    /// stream was given up on is not a reason to write into whichever message
    /// happens to be last.
    @discardableResult
    public mutating func apply(_ event: ServerEvent) -> ChatStreamStep {
        guard let index = liveIndex, messages.indices.contains(index) else {
            return .ignored(event.name)
        }
        switch event.name {
        case "delta":
            guard let payload: ChatDelta = event.payload() else { return .unreadable(event.name) }
            messages[index].content += payload.text
            return .delta(payload.text)

        case "replace":
            // **The reply becomes exactly `text`**, and later deltas append to
            // it (1.4.1, `ChatScreen.kt`'s `ChatStreamEvent.Replace`). An empty
            // `text` starts over: the house threw its first answer away and a
            // web answer follows as new deltas. A non-empty one is the
            // corrected reply. Ignoring it, as this used to, drew the old
            // words joined to the new answer until the `done` row fixed it.
            //
            // `content` is the reply's only running total on this phone —
            // there is no chunk list, count or first-word clock beside it —
            // so setting it is the whole reset. A body with no string `text`
            // is unreadable and changes nothing: wiping the words on a body
            // this build cannot read would be worse than leaving them.
            guard let payload: ChatReplace = event.payload() else { return .unreadable(event.name) }
            messages[index].content = payload.text
            return .replaced(payload.text)

        case "error":
            guard let payload: ChatStreamError = event.payload(),
                  let detail = payload.detail else { return .unreadable(event.name) }
            if payload.code == "ai_off" {
                // AI off (core-0103): the house's sentence is the reply, in
                // words rather than as an error.
                messages[index].content = detail
                return .failed(detail: detail, code: payload.code, model: payload.model)
            }
            messages[index].error = detail
            messages[index].errorCode = payload.code
            // Only when the server named one: a refusal that names no model
            // must not blank a model a `done` row already gave.
            if let model = payload.model { messages[index].model = model }
            return .failed(detail: detail, code: payload.code, model: payload.model)

        case "done":
            guard let row: ChatMessage = event.payload() else { return .unreadable(event.name) }
            if row.kept, stashed != nil {
                // A retry that failed: the server kept the reply that was
                // already there, and this row IS that reply. Put it back rather
                // than dressing the live one up as it — restoring the stash
                // keeps the row's own ordinal, so the list does not animate one
                // row out and an identical one in.
                restoreStash(replacement: row)
                // The stream is settled: a `done` landed, even though what it
                // carried was the reply that was already there.
                replaced = true
                return .finished(kept: true, replaces: nil)
            }
            // `kept: true` with **nothing stashed** falls through to here, and
            // the row is treated as the reply. There is no earlier reply to put
            // back, so the alternative was what this used to do: `restoreStash`
            // bailed on its own `guard`, `replaced` was set anyway and
            // `liveIndex` was left standing, so the reply stayed pending until
            // `finishStream` cleared it and **the server's own row was thrown
            // away**. This server does not send it (`kept` comes only from
            // `_finish_retry`, which always has a stash), so the shape is a
            // guard against a server this build does not know rather than a
            // sequence anybody has seen.
            messages[index].finish(with: row)
            messages[index].pending = false
            liveIndex = nil
            stashed = nil
            replaced = true
            return .finished(kept: row.kept, replaces: row.replaces)

        // Ignored by name, each with the feature it belongs to:
        //  `job`,
        //  `progress`  — a long document read in parts (documents plan D2).
        //  `status`    — "drafting" / "checking" (`chat.py:1431`), the drafts
        //                and lookups work. **Not in the map.**
        //  `lookup_permission`
        //              — the card that asks to go online (`chat.py:1862`), the
        //                lookups work. **Not in the map.**
        case "job", "progress", "status", "lookup_permission":
            return .ignored(event.name)

        default:
            // `message` among them, which is what an event with no name is
            // called: the server names all of its, so an unnamed one is a
            // server this app does not understand rather than something to
            // guess at (``ServerEventReader/unnamed``).
            return .ignored(event.name)
        }
    }

    /// The stream ended.
    ///
    /// A reply the stream never finished stops pending and keeps whatever words
    /// it has — Android does the same (`ChatScreen.kt:779`), and a spinner that
    /// never stops is the one outcome a person cannot act on.
    ///
    /// A **retry** that ended without its `done` row gets the old reply back:
    /// the thread on the server is unchanged (`chat.py:1621`, "a retry that
    /// fails writes nothing"), so the screen must say what the server would.
    @discardableResult
    public mutating func finishStream(atISO: String) -> ChatStreamEnd {
        guard let index = liveIndex, messages.indices.contains(index) else {
            stashed = nil
            return replaced ? .finished : .nothingRunning
        }
        if stashed != nil && !replaced {
            let failure = messages[index].error
            restoreStash(replacement: nil)
            return .keptOldReply(failure)
        }
        if messages[index].createdAt == nil { messages[index].createdAt = atISO }
        messages[index].pending = false
        let failure = messages[index].error
        liveIndex = nil
        stashed = nil
        return .unfinished(failure)
    }

    /// The error of a send that never reached the server at all
    /// (`ChatScreen.kt:773`): it goes where the reply would have been.
    public mutating func failLive(_ text: String) {
        guard let index = liveIndex, messages.indices.contains(index) else { return }
        messages[index].error = text
    }

    /// The live reply starts over, as a resumed stream's first `delta` carries
    /// everything written so far (away chat): its words and its error go, so
    /// the resumed words do not double what the dropped stream had given.
    public mutating func restartLive() {
        guard let index = liveIndex, messages.indices.contains(index) else { return }
        messages[index].content = ""
        messages[index].error = nil
        messages[index].errorCode = nil
        messages[index].pending = true
    }

    /// A send that never reached the house (away chat, core-0098): the
    /// pending reply goes, and the person's own message is marked not sent,
    /// with `line` directly under it. Returns that message's ordinal.
    @discardableResult
    public mutating func failSend(_ line: String, retryable: Bool = true, mayHaveBeenSent: Bool = false) -> Int? {
        guard let index = liveIndex, messages.indices.contains(index) else { return nil }
        messages.remove(at: index)
        liveIndex = nil
        stashed = nil
        replaced = false
        let mine = index - 1
        guard messages.indices.contains(mine), messages[mine].role == "user" else { return nil }
        messages[mine].notSent = line
        messages[mine].notSentRetryable = retryable
        messages[mine].mayHaveBeenSent = mayHaveBeenSent
        return messages[mine].ordinal
    }

    /// Take a not-sent message out, to send it again (it goes back at the
    /// end, with its reply under it). Nil while a reply is running.
    public mutating func takeUnsent(_ ordinal: Int) -> ChatLiveMessage? {
        guard liveIndex == nil,
              let i = messages.firstIndex(where: { $0.ordinal == ordinal && $0.notSent != nil && $0.notSentRetryable })
        else { return nil }
        return messages.remove(at: i)
    }

    /// The house refused to answer with a sentence of its own (AI off,
    /// core-0103): it is the reply, words rather than an error, and nothing
    /// was stored.
    public mutating func refusedReply(_ text: String) {
        guard let index = liveIndex, messages.indices.contains(index) else { return }
        messages[index].content = text
        messages[index].pending = false
        liveIndex = nil
        stashed = nil
        replaced = false
    }

    /// Put the stashed reply back where the live one is.
    ///
    /// `replacement` is the server's own row for it when the server sent one (a
    /// `kept: true` done), so the restored reply is the server's rather than a
    /// remembered copy — a retry that failed while another device edited the
    /// thread must not put a stale row back.
    private mutating func restoreStash(replacement: ChatMessage?) {
        guard let index = liveIndex, messages.indices.contains(index),
              var old = stashed else { return }
        if let replacement {
            old.finish(with: replacement)
            old.pending = false
        }
        messages[index] = old
        liveIndex = nil
        stashed = nil
        replaced = false
    }
}

/// `event: delta` — `{"text": "…"}`.
struct ChatDelta: Decodable {
    let text: String

    init(from decoder: any Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        text = try values.decodeIfPresent(String.self, forKey: .text) ?? ""
    }

    enum CodingKeys: String, CodingKey { case text }
}

/// `event: replace` — `{"text": "…"}`: the reply's text from now on.
///
/// Unlike ``ChatDelta``, `text` is **required**: a missing delta adds
/// nothing, but a missing replace read as "" would wipe the reply.
struct ChatReplace: Decodable {
    let text: String
}

/// `event: error` — `{"detail": …, "code": …, "model": …}` (`chat.py:1639`).
///
/// `detail` is optional on the way in so that an error event without one reads
/// as ``ChatStreamStep/unreadable(_:)`` rather than as a reply that says
/// nothing went wrong.
struct ChatStreamError: Decodable {
    let detail: String?
    let code: String?
    let model: String?

    init(from decoder: any Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        detail = try values.decodeIfPresent(String.self, forKey: .detail)
        code = try values.decodeIfPresent(String.self, forKey: .code)
        model = try values.decodeIfPresent(String.self, forKey: .model)
    }

    enum CodingKeys: String, CodingKey { case detail, code, model }
}

/// How much of a conversation is drawn: the newest page of messages, with
/// everything above them behind one "show earlier".
///
/// ### Why the DATA is windowed and not the container
///
/// Both chat transcripts build every bubble eagerly, and that is not an
/// oversight: `ChatConversationView.transcript` carries the measurement at
/// length, and the short of it is that a lazy container costs a recycled row
/// the height of the rows that are *left* — so over a transcript whose rows
/// differ by two orders of magnitude the content box lied by 611 points, the
/// follow-scroll put the foot 167 points below the fold, and the person's own
/// question was not in the hierarchy at all (train R002). The eager container
/// is what bought the truthful box, and it stays.
///
/// The cost of that container is the one entry 64 names: the server sends a
/// whole thread with no limit (`chat.py`'s messages route takes no `limit`),
/// so a thousand-message thread built a thousand bubbles the moment it opened
/// and nothing had ever timed it. **The owner's answer is to cap the transcript**
/// — "yes: cap the transcript (last N plus 'show earlier')" (answer 64) — so
/// the container stays eager and what shrinks is how many messages it is
/// handed.
///
/// ### The page is 50
///
/// Fifty is more than any thread this app has ever drawn — the stub house's
/// longest is eight, Android's own window note is about a *model* given fewer
/// than that — so no case and no conversation of an ordinary size is windowed
/// at all, and the control appears only where there is genuinely something
/// above it. One page is also what each "show earlier" adds, which is the
/// step a person reading backwards through a long chat takes.
///
/// ### Untouched it follows the end; grown it is an absolute pin
///
/// With ``pinned`` nil the window is the newest page, so the newest message
/// is always drawn — the one invariant a chat cannot break, because a reply
/// arriving where it cannot be seen is the whole screen failing.
///
/// "Show earlier" pins the oldest drawn message by its **index from the
/// start**, which is what makes this type need no hook in `append`, in
/// `beginSend` or in `beginRetry`: both transcripts only ever append (and a
/// retry replaces the last message), so an index from the start does not move
/// when the conversation grows underneath it. A count from the END would
/// have: every reply would shift the top of what is drawn down by one, and a
/// person reading back through a thread would watch the line they were on
/// walk off the top of it.
public struct ChatTranscriptWindow: Equatable, Sendable {

    /// How many messages the first draw shows, and how many each "show
    /// earlier" adds.
    public static let page = 50

    /// The index of the oldest drawn message, once somebody has grown the
    /// window by hand. Nil is the newest page, which follows the end.
    public private(set) var pinned: Int?

    public init() {}

    /// The index of the oldest message drawn, of a conversation `count` long —
    /// which is also **how many are hidden above the window**, because every
    /// message before it is one of them.
    ///
    /// Clamped at both ends: a pin past the end of a conversation that has
    /// since been reloaded shorter draws its last message rather than
    /// nothing, and a pin at or below zero is the whole conversation.
    public func firstDrawn(of count: Int) -> Int {
        guard count > 0 else { return 0 }
        guard let pinned else { return Swift.max(0, count - Self.page) }
        return Swift.min(Swift.max(0, pinned), count - 1)
    }

    /// How many messages are hidden above the window; zero when the whole
    /// conversation is drawn.
    public func earlierCount(of count: Int) -> Int { firstDrawn(of: count) }

    /// Whether anything is hidden above the window — whether "show earlier"
    /// is drawn at all.
    public func hasEarlier(of count: Int) -> Bool { firstDrawn(of: count) > 0 }

    /// Show one page more of a conversation `count` long.
    ///
    /// It takes the count because the first growth has to know where the
    /// newest page starts; after that the pin is absolute. Growing past the
    /// start is harmless and is what the last tap does — the pin clamps at
    /// zero, which is the whole conversation.
    public mutating func showEarlier(of count: Int) {
        pinned = Swift.max(0, firstDrawn(of: count) - Self.page)
    }

    /// Back to the newest page — a different thread, or a different house.
    public mutating func reset() { pinned = nil }
}
