import Foundation
import Observation
import os
import Synchronization

/// The Chat screen: the household's threads, the archived view, the search, the
/// three writes a thread takes, and the conversation with its live reply.
///
/// `ChatHome.kt` plus `ConversationPane` (`ChatScreen.kt:422`), minus
/// everything about the phone as a place. It is a model here for the reason
/// every one of these has been: which of four emptinesses is on screen, whether
/// a search's archived hits survive the sort, whether a composer is offered,
/// what a failed retry leaves behind and whether a thread exists on the server
/// yet are all **decisions**, and a view cannot be asked whether it got them
/// right.
///
/// ### What this does not do, and why there is no control for it
///
/// **Pictures, voice, documents, drafts, letters, long-document jobs, lookups,
/// report-a-message and heads-up picks.** Each is a milestone away rather than
/// a decision to skip, and `ANDROID-CHAT-MAP.md` says which milestone. The
/// fields for them decode (``ChatMessage/hasDocuments``) and nothing draws
/// them: a control that cannot do what it says is not drawn, and the other half
/// of that rule is that the omission is written down where the code is.
///
/// ### The list is one read, not a pager
///
/// `GET /threads` answers with every matching thread in one body — no `limit`,
/// no `offset`, no cursor (`chat.py:219`) — so this is ``ApiRead`` and not
/// ``Pager``. That the route hands a whole house's threads over at once is a
/// real scaling gap; it is the server's, and inventing client paging for a
/// route that has none would only hide it.
@MainActor
@Observable
public final class ChatModel {

    /// `chat.changed`: a thread appeared, was renamed, archived or deleted —
    /// on this phone or on any other device in the house
    /// (`ServerChatPlace.kt:65`).
    public static let listEvents = ChatRules.listEvents

    private let container: AppContainer
    private let deviceID: String?
    private let book: ChatPinBook
    private let wait: @Sendable (Int64) async throws -> Void
    private let nowMs: @Sendable () -> Int64
    private let nowISO: @Sendable () -> String

    /// The not-archived threads, and the archived ones, as two reads — which is
    /// what the route gives: `?archived=` picks one view or the other, so there
    /// is no single answer holding both (`ServerChatPlace.kt:65-70`).
    public let threads: ApiRead<ChatThreadList>
    public let archivedThreads: ApiRead<ChatThreadList>

    /// What the house has installed. Read for ``visionRefusal``, and for
    /// whether the paperclip offers a video (``ChatVideoRules/offered(_:)``).
    public let models: ApiRead<ChatModelsInfo>

    /// Whether the house allows chat at all (`features.ai`).
    ///
    /// **Absent means on**, which is why the default is `true`: an older server
    /// has no switch, and a manifest that failed to load must not say Chat is
    /// turned off on a house that has its models (``Capabilities/aiEnabled``).
    public private(set) var aiEnabled = true

    /// The open thread's read said whether AI is off (`ai_off`,
    /// core-0103), and its sentence. Nil: it didn't say.
    private var threadAiOff: (off: Bool, notice: String?)?

    /// The house asked away chat to wait (`retry_after`): no send until it
    /// has run out.
    public private(set) var awayWaiting = false
    @ObservationIgnored private var awayHold: Task<Void, Never>?

    /// A message is waiting for a house that can't be reached yet (it just
    /// restarted, say): away chat keeps trying for ``AwayRetry/window``
    /// seconds. The chat says so (``awayReconnectingLine``), and the person
    /// can write more, which wait their turn behind it.
    public private(set) var awayReconnecting = false
    /// The message being tried again (its ordinal and what was sent).
    @ObservationIgnored private var awayHead: (ordinal: Int, draft: AwayUnsent)?
    /// Messages written while it waited, oldest first: none is sent before
    /// the one ahead of it.
    @ObservationIgnored private var awayQueue: [(ordinal: Int, draft: AwayUnsent)] = []
    /// The link has been told a stretch of waiting began (``AwayChatLink/retryStretch(_:)``).
    @ObservationIgnored private var awayStretchOn = false
    /// `client_id`s of messages a try has started to write, or may have: the
    /// house may have stored them. Set when a try starts; cleared again only
    /// by a try that failed before writing (it reached nothing) when no
    /// earlier try had marked it, by the house's word (a delivery or a
    /// refusal), or by a reset. It outlives "Tap to retry", which sends the
    /// same `client_id` again. Such a message is never shown as taken back
    /// or "Not sent" (``AwayStrings/mayHaveBeenSent``).
    @ObservationIgnored private var awayWritten: Set<String> = []
    /// Scales each wait before a new try (1 is none); the tests fix it.
    @ObservationIgnored var awayJitter: @Sendable () -> Double = { Double.random(in: 0.8...1.2) }

    /// The wait before the next try of the message at the head, while it runs.
    /// A trigger (the network came back, the app became active) cancels it, so
    /// the next try goes now; only that wait, never a try, never a new message.
    @ObservationIgnored private var awayWake: Task<Void, any Error>?
    /// When each waiting message was first tried (``nowMs``), by `client_id`:
    /// a message carried to a new session is only kept inside
    /// ``AwayRetry/window``.
    @ObservationIgnored private var awayStartedMs: [String: Int64] = [:]
    /// A reply was cut off while it was being written, and the rows have not
    /// been read since: a trigger asks the house for it (never sends again).
    @ObservationIgnored private var awayReplyDropped = false
    /// The house (``server``) the messages held in ``unsentAway`` and
    /// ``awayStartedMs`` were written for: a session of another house never
    /// shows or sends them.
    @ObservationIgnored private var awayOutboxServer: String?

    // MARK: the away outbox on the phone (``AwayKeptStore``)

    /// When a try first started writing each message (``nowMs``), by
    /// `client_id`: past 23 hours the line says it may already be in the chat.
    @ObservationIgnored private var awayWrittenAt: [String: Int64] = [:]
    /// Each new message's save, started at the tap, on the store's queue.
    /// The first try waits for it; nothing is sent from a screen that was wiped.
    @ObservationIgnored private var awayKeepJobs: [String: AwayJob<AwayKeepResult>] = [:]
    /// The `client_id`s on this conversation's screen, so a read of what the
    /// phone keeps shows each once.
    @ObservationIgnored private var awayShown: Set<String> = []
    /// Deleted on this screen: a read still on its way must not bring them back.
    @ObservationIgnored private var awayDeletedHere: Set<String> = []
    /// The `client_id` behind each message on screen, by ordinal.
    @ObservationIgnored private var awayOrdinalID: [Int: String] = [:]
    /// What was true when this conversation opened (read before anything is
    /// restored): a wipe or a changed pin since keeps nothing of this screen.
    @ObservationIgnored private var outboxSeen: (house: String, wipes: Int, pin: String?)?
    @ObservationIgnored private let wipeWatch = AwayWipeWatch()

    /// A line under a message about its saved copy (by `client_id`): the
    /// phone couldn't keep one, or kept the words without the picture.
    public private(set) var awayNotes: [String: String] = [:]

    /// The chats with messages that never reached the house, kept on the
    /// phone: the list's "not sent" lines (empty on a shared screen).
    public private(set) var unsentChats: [AwayUnsentChat] = []
    /// The decision whether a trigger may make a request (spacing).
    @ObservationIgnored private var awayRecheck = AwayRecheck()
    private static let awayLog = Logger(subsystem: "org.codersfarm.domovoi", category: "away")

    /// The plain line the chat shows while a message waits for the house.
    public var awayReconnectingLine: String? { awayReconnecting ? AwayStrings.reconnecting : nil }

    /// Away chat was refused with ERR `ai_off`: how away chat learns it
    /// from a house whose away list and history don't carry the switch
    /// (before core-0107; a newer one's `ai_off` is read as at home).
    var awayAiOff = false

    /// What is typed in the search field — which is also what makes the list a
    /// search, from the first keystroke rather than from the answer.
    ///
    /// Android's `query` is the field itself and its debounce is inside the
    /// effect (`ChatHome.kt:301`), so `searching` there is true while the wait
    /// is still running and the list draws nothing at all. This is the same
    /// field under the same rule; what it must **not** be is the answered
    /// search, which would leave the whole list on screen for a quarter of a
    /// second after the first keystroke and then swap it.
    public private(set) var filter = ""

    /// The hits, or nil while a search has not answered yet — which the list
    /// draws as nothing at all rather than as "no chats match".
    ///
    /// A **second** search keeps the first one's hits until its own land
    /// (`ChatHome.kt:304` clears them only for an empty field), so typing on
    /// does not blank a result that is still roughly right.
    public private(set) var hits: [ChatRow]?

    /// The search could not run: the list says so instead of saying nothing
    /// matched (`ChatPlace.kt:146`).
    public private(set) var searchFailed = false

    public private(set) var showArchived = false

    /// The thread open in the conversation, or nil for the list.
    public private(set) var openThread: Int64?

    /// A new chat is open and **has no thread on the server yet**. The thread
    /// is made by the first message that needs one, so a new chat left empty
    /// leaves nothing in the household's list.
    public private(set) var newChat = false

    /// The title the row was opened under, kept only as the third thing
    /// ``openTitle`` asks. Nil for a new chat.
    private var storedTitle: String?

    public private(set) var transcript = ChatTranscript()

    /// A reply is being written, or a send is on its way out.
    public private(set) var sending = false

    public private(set) var toast: String?

    /// The row a rename dialog or a delete confirmation is open for.
    public private(set) var renaming: ChatRow?
    public private(set) var deleting: ChatRow?

    /// A chat as text, waiting for the share sheet (title, text).
    public private(set) var sharing: ChatShare?

    private var debounce: Task<Void, Never>?
    private var stream: Task<Void, Never>?
    private var pinKeys: Set<String>

    // MARK: away chat (1.5.0, ``ChatAwayLink``)

    /// The away path, while the phone is away from home and away chat runs
    /// (``AwayChatController``): the list, the history, a send, a resume and a
    /// cancel go over it instead of the home server's routes. Nil: today's
    /// path. A box, so the reads built in `init` see the current one.
    private let awayBox = ChatAwayBox()

    /// The pictures this phone sent from away this session, by the id of the
    /// message that carried them: drawn in place of the placeholder a
    /// picture the phone doesn't hold gets (v1: pictures aren't downloadable
    /// away).
    public private(set) var awayPictures: [Int64: Data] = [:]

    /// Away sends that never reached the house, by their message's ordinal:
    /// what "Tap to retry" sends again, with the same `client_id` (§8 item 3),
    /// so a send the house did store isn't stored twice.
    private var unsentAway: [Int: AwayUnsent] = [:]

    /// Told after each away request, with its failure (nil: it worked), so
    /// the header can follow (``AwayChatController/linkAnswered()``).
    @ObservationIgnored public var awayAnswered: (@MainActor (Error?) -> Void)? {
        didSet { awayBox.answered = awayAnswered }
    }

    /// The open chat's away history said `lookup_cards: true` (1.6.0): the
    /// house answers a lookup card's buttons from away (`chat.lookup`).
    /// False from an older house, which keeps the "works when you're home"
    /// line under the card.
    public private(set) var awayLookupCards = false

    /// Lookup cards answered here from away, shown answered at once, by the
    /// card's message id.
    public private(set) var awayCardAnswers: [Int64: ChatMoreLookupCard] = [:]

    /// What the house said about an answer to a card (its id and the line):
    /// already answered, gone, busy or AI off.
    public private(set) var awayCardLine: (id: Int64, text: String)?

    // MARK: private chats (1.5.0, ``ChatPrivacyRules``)

    /// The open thread's access as the server last said it (its messages'
    /// `thread`, a create, a share); nil before it has said.
    private var storedAccess: ChatThread?

    /// A new chat's "Share with household", turned on before it exists.
    public private(set) var shareNew = false

    /// The unshare confirmation is open.
    public private(set) var unsharing = false

    /// An admin's "All chats in the house" (`scope=all`), while this phone
    /// holds an admin session (CH-08): signed out, it reads "My chats".
    public var allChats: Bool {
        _ = identityTick
        return ChatPrivacyRules.listAll(adminSignedIn: container.admin.signedIn, wantAll: wantAll)
    }
    /// What the filter was set to; ``allChats`` is what is asked for.
    private var wantAll = false
    private let scope = ChatScopeBox()

    /// Every home-server chat read and change: as an admin while this phone
    /// holds an admin session, else as the phone (``ChatCaller``, CH-08).
    private let caller: ChatCaller

    /// The phone's own chat exists in this build and here (the view says so:
    /// ``AssistantPlaceSwitch`` knows), so a private chat may say once that
    /// that one never leaves the phone.
    public var phoneChatHere = false

    /// The first-use note was put up on this visit (kept until closed).
    public private(set) var privateNoteUp = false

    private let sharedScreenNow: @MainActor () -> Bool
    private let onSharedScreen: @MainActor () -> Void
    private let reregister: @MainActor () -> Void
    private let noteBook: ChatPrivateNoteBook

    /// How many times this app has moved house since it launched.
    ///
    /// **The mechanism for [[read-after-await-wrong-key]], said once.** This
    /// track's top defect class is a value read after an `await` and written
    /// back under a key that has since changed. In this type the key that
    /// changes is the house: a thread id is the *house's* id, and two houses
    /// can both have a thread 7 — ``serverChanged()`` says exactly that in its
    /// own words — so `openThread == id` cannot tell house A's answer from
    /// house B's, and house A's conversation lands under house B's title.
    ///
    /// So **every `Task` this type starts takes this number before its first
    /// await and asks ``stillHome(_:)`` after it**: ``loadMessages(_:)``,
    /// ``share(_:)``, ``write(verb:method:path:body:said:)``,
    /// ``ensureThread(_:)`` and the stream consumer ``run(path:body:verb:on:)``.
    /// A task that no longer holds the house it was started for writes
    /// nothing, says nothing and refreshes nothing. One `guard` at each call
    /// site, and this is the only place the rule is written down.
    ///
    /// A counter rather than the address itself, because leaving a house and
    /// coming back to it is also a change: the first visit's in-flight read is
    /// as wrong on the second visit as it was on the first, and
    /// `normalize(serverURL)` cannot tell the two visits apart.
    ///
    /// A counter rather than a tracked handle per task, because cancelling is
    /// best effort and the guard is what makes this correct:
    /// ``ApiRead/run()`` cancels *and* guards for the reason its own comment
    /// gives — "a `fetch` that ignores cancellation can still return". Two
    /// half-mechanisms would be worse than one that holds everywhere, and the
    /// stream (the one task with a real handle) is cancelled as well.
    private var houseEpoch = 0 {
        didSet { awayBox.epoch = houseEpoch }
    }

    /// Whether a task that took ``houseEpoch`` before its await still owns
    /// what it is about to write.
    private func stillHome(_ epoch: Int) -> Bool { epoch == houseEpoch }

    /// This phone's heads-up answer, sent with every home-server message
    /// (`headsUpBody`, `ChatDocsApi.kt:105`); Settings → Chat writes it.
    private let headsUp: ChatMoreHeadsUpStore

    public init(
        in container: AppContainer,
        deviceID: String?,
        pins: ChatPinBook = ChatPinBook(),
        wait: @Sendable @escaping (Int64) async throws -> Void = {
            try await Task.sleep(for: .milliseconds($0))
        },
        nowMs: @Sendable @escaping () -> Int64 = { Int64(Date().timeIntervalSince1970 * 1000) },
        nowISO: @Sendable @escaping () -> String = { ISO8601DateFormatter().string(from: Date()) },
        sharedScreen: @MainActor @escaping () -> Bool = { false },
        onSharedScreen: @MainActor @escaping () -> Void = {},
        reregister: @MainActor @escaping () -> Void = {},
        privateNote: ChatPrivateNoteBook = ChatPrivateNoteBook(),
        headsUp: ChatMoreHeadsUpStore = ChatMoreHeadsUpStore()
    ) {
        self.headsUp = headsUp
        self.sharedScreenNow = sharedScreen
        self.onSharedScreen = onSharedScreen
        self.reregister = reregister
        self.noteBook = privateNote
        self.container = container
        self.deviceID = deviceID
        self.book = pins
        self.wait = wait
        self.nowMs = nowMs
        self.nowISO = nowISO
        self.pinKeys = pins.all

        let client = container.client
        let caller = ChatCaller(client: client, admin: container.admin)
        self.caller = caller
        let scope = self.scope
        let away = self.awayBox
        let copy = container.awayCopy
        let houseNow: @Sendable () -> String = { [store = container.store] in ServerCredentials.normalize(store.serverURL) }
        // Keyed by who asks, person included: a private chat belongs to the
        // device AND its person (core-0133: no owner sees shared chats only,
        // and a re-claim brings them back), so any identity change empties
        // the lists at once (``PersonScope``).
        self.threads = ApiRead(in: container, identity: .person, eventTypes: Self.listEvents) {
            // The epoch first, then the link: ``useAway`` bumps the epoch
            // before it swaps the link, so an old link never pairs with a new
            // epoch (the other way round only stays quiet).
            let epoch = away.epoch
            if let link = away.link {
                let seen = copy.wipes
                let list = try await link.threads(archived: false)
                Self.saveList(copy, away, epoch, houseNow(), archived: false, list, seen)
                return try await Self.answered(away, epoch, list)
            }
            // The admin's filter goes only with the admin's Bearer
            // (``ChatCaller``): signed out on the way, the phone's own list.
            let wantAll = scope.showingAll
            return try await caller.get(as: ChatThreadList.self) { asAdmin in
                ChatPrivacyRules.threadsPath(
                    archived: false, all: ChatPrivacyRules.listAll(adminSignedIn: asAdmin, wantAll: wantAll)
                )
            }
        }
        self.archivedThreads = ApiRead(in: container, identity: .person, eventTypes: Self.listEvents) {
            // The epoch first, then the link: ``useAway`` bumps the epoch
            // before it swaps the link, so an old link never pairs with a new
            // epoch (the other way round only stays quiet).
            let epoch = away.epoch
            if let link = away.link {
                let seen = copy.wipes
                let list = try await link.threads(archived: true)
                Self.saveList(copy, away, epoch, houseNow(), archived: true, list, seen)
                return try await Self.answered(away, epoch, list)
            }
            // The admin's filter goes only with the admin's Bearer
            // (``ChatCaller``): signed out on the way, the phone's own list.
            let wantAll = scope.showingAll
            return try await caller.get(as: ChatThreadList.self) { asAdmin in
                ChatPrivacyRules.threadsPath(
                    archived: true, all: ChatPrivacyRules.listAll(adminSignedIn: asAdmin, wantAll: wantAll)
                )
            }
        }
        // No `eventTypes`: what Ollama has installed does not change because a
        // chat did, and `chat.changed` arrives on every message.
        self.models = ApiRead(in: container) {
            // Not on the away path: the five requests don't include it.
            if away.link != nil { throw AwayClosed.closedHere }
            return try await client.get(ChatPath.models, as: ChatModelsInfo.self)
        }
        // A list that landed after a spoken turn carries the chat's own word
        // again (``spokenTurnDone()``).
        threads.onValue = { [weak self] in self?.listLanded(\.threads) }
        archivedThreads.onValue = { [weak self] in self?.listLanded(\.archivedThreads) }
        // Last, because it captures `self`: who asks moved, and nothing read
        // as the last asker may be drawn again.
        container.personScope.observe(self, on: .person) { chat in chat.identityChanged() }
        // A screen turning shared (or not) moves the list's "not sent" lines
        // (a title is a person's words): looked at again at once.
        container.personScope.observe(self, on: .reader) { chat in chat.refreshUnsentChats() }
        wipeWatch.start(
            container.awayKept,
            wiped: { [weak self] in Task { @MainActor in self?.outboxWiped() } },
            changed: { [weak self] in Task { @MainActor in self?.refreshUnsentChats() } }
        )
    }

    // MARK: - the house, and this phone's own address for it

    /// The normalised spelling of the server, which is half of a pin's key
    /// (`ChatScreen.kt:151`).
    public var server: String { ServerCredentials.normalize(container.store.serverURL) }

    /// The server said whether its AI features are on.
    public func capabilitiesChanged(_ capabilities: Capabilities) {
        aiEnabled = capabilities.aiEnabled
    }

    // MARK: - the list

    /// The main list: pinned first, then newest first, archived left out.
    public var rows: [ChatRow] {
        ChatRules.orderChats(withPins(ChatRules.rows(of: threads.data ?? savedList(archived: false) ?? ChatThreadList())))
    }

    /// The archived view, newest first.
    public var archivedRows: [ChatRow] {
        ChatRules.archivedChats(withPins(ChatRules.rows(of: archivedThreads.data ?? savedList(archived: true) ?? ChatThreadList())))
    }

    /// How many archived chats there are, for the row at the end of the list.
    public var archivedCount: Int { archivedRows.count }

    private func withPins(_ rows: [ChatRow]) -> [ChatRow] {
        ChatRules.withPins(rows, pins: pinKeys, server: server)
    }

    /// How old a row is, in words (`ChatHome.kt:613`'s `relTime`).
    ///
    /// Here rather than in the row's view, for ``HomeAttentionView``'s reason:
    /// **a view that reads the wall clock itself cannot be driven to a
    /// boundary by a test**, and the row times would drift from the rest of
    /// the screen's. ``ChatRules/row(_:)`` deliberately does not take a clock
    /// — the row keeps `updatedMs` and the *wording* of an age is
    /// ``relTimeMs(_:nowMs:)``'s — and this is the one place that passes it
    /// one, which is the clock `init` already takes.
    ///
    /// It is also the reader that clock did not have. It was stored by part 1
    /// and read by nothing, which on this project is a bug rather than a seam
    /// ([[reasoning-that-hides-a-bug]]: grep the call site before saying a
    /// value is used).
    ///
    /// No ``houseEpoch`` here, and none needed: there is no `await` in it.
    public func timeText(_ row: ChatRow) -> String {
        relTimeMs(row.updatedMs == 0 ? nil : row.updatedMs, nowMs: nowMs())
    }

    /// Whether a search is what is on screen (`ChatHome.kt:355`).
    public var searching: Bool { !filter.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }

    /// **What the list draws**, as one decision rather than three `if`s in a
    /// view (`ChatHome.kt:421`).
    public var content: ChatListContent {
        if searching && hits == nil { return .waiting }
        let shown = searching ? (hits ?? []) : (showArchived ? archivedRows : rows)
        guard shown.isEmpty else { return .rows(shown) }
        if searching { return .empty(searchFailed ? ChatStrings.searchFailed : ChatStrings.noChatsMatch, hint: nil) }
        if showArchived { return .empty(ChatStrings.noArchivedChats, hint: nil) }
        return .empty(ChatStrings.noChatsYet, hint: ChatStrings.emptyHint)
    }

    /// The title shown over the conversation, which is **the list's title
    /// first** (`ChatScreen.kt:941`'s `titleOf`, built at
    /// `ServerChatPlace.kt:149`).
    ///
    /// Android's chain of four, link for link, and the first link is the one
    /// that matters: the Kotlin writes down both of its reasons — *"the model's
    /// title arrives after the first reply; a rename on another device shows
    /// too"*. A stored value cannot do either. A new chat's header said "new
    /// chat" for ever after the server's title job had named the thread, and a
    /// rename made on the dashboard never showed while the chat was open here.
    ///
    /// It also means a **refused** rename cannot leave the rejected name in the
    /// header: nothing writes this, so the header follows the list back.
    public var openTitle: String {
        if let openThread, let named = listTitle(of: openThread) { return named }
        // Not ``ChatStrings/newChat``: that is ``ChatRules/row(_:)``'s
        // substitution for a thread the server has **not** named, so a row
        // handing it over is the list saying it has no name and the chain has
        // to go on. Android's second link is the `ThreadRow`'s own nullable
        // title, which is null in exactly that case.
        if let storedTitle, storedTitle != ChatStrings.newChat { return storedTitle }
        if let asked = transcript.messages.first(where: { $0.role == "user" })?.content,
           let words = ChatTitles.firstWords(asked) { return words }
        return ChatStrings.newChat
    }

    /// The title either list has for `id` right now, or nil — including for a
    /// thread the server has not named yet, because Android's `titleOf` reads
    /// `ThreadRow.title`, which is nullable, and falls through on a null.
    /// ``ChatRules/row(_:)``'s "new chat" substitution is the *list's* wording
    /// and must not short-circuit the chain's third link.
    private func listTitle(of id: Int64) -> String? {
        let known = allKnownThreads
        return known.first { $0.id == id }?.title
    }

    public func showArchived(_ show: Bool) {
        showArchived = show
        if show { archivedThreads.refresh() }
    }

    // MARK: - searching

    /// A keystroke in the search field. The search itself runs after
    /// ``ChatRules/searchDebounceMs``.
    public func typed(_ text: String) {
        filter = text
        debounce?.cancel()
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty {
            hits = nil
            searchFailed = false
            return
        }
        debounce = Task { @MainActor [weak self] in
            guard let self else { return }
            try? await self.wait(ChatRules.searchDebounceMs)
            guard !Task.isCancelled else { return }
            await self.search(trimmed)
        }
    }

    private func search(_ trimmed: String) async {
        // Away there is no search (v1): the screen offers none.
        guard awayBox.link == nil else { return }
        let caller = caller
        // The search follows the admin's filter (`scope=all`), as the
        // dashboard's does (CH-08), and only with the admin's Bearer
        // (``ChatCaller``).
        let wantAll = self.wantAll
        // Another house or asking device by the time it answers: the hits
        // are the old one's (``identityChanged()``), whatever the cancel did.
        let epoch = houseEpoch
        let asked = container.store.serverURL
        do {
            let found = try await caller.get(as: ChatThreadList.self) { asAdmin in
                ChatRules.threadSearchPath(
                    query: trimmed, all: ChatPrivacyRules.listAll(adminSignedIn: asAdmin, wantAll: wantAll)
                )
            }
            // **The hits are sorted by date and nothing else.** `?q=` with no
            // `archived` searches the archived threads as well
            // (`chat.py:235`), so running them through `orderChats` would
            // silently drop every archived match. `ChatHome.kt:320` does the
            // same, deliberately.
            guard !Task.isCancelled, stillHome(epoch) else { return }
            hits = ChatRules.searchHits(withPins(ChatRules.rows(of: found)))
            hitsBase = asked
            searchFailed = false
        } catch {
            guard !Task.isCancelled, stillHome(epoch) else { return }
            hits = []
            searchFailed = true
        }
    }

    // MARK: - pins, which are this phone's

    public func isPinned(_ row: ChatRow) -> Bool {
        pinKeys.contains(ChatRules.pinKey(row, server: server))
    }

    public func setPinned(_ row: ChatRow, _ pinned: Bool) {
        pinKeys = book.set(ChatRules.pinKey(row, server: server), pinned: pinned)
        // The hits were built with the old set: a pin is a tap, and a list that
        // did not move under it would look broken.
        if let current = hits { hits = ChatRules.searchHits(withPins(current)) }
    }

    /// What a row's menu offers, with the pin state this phone has.
    public func actions(for row: ChatRow) -> [String] {
        let all = ChatRules.rowActions(row.pinned(isPinned(row)))
        // Away, only what the five requests and this phone can do: a pin is
        // this phone's, and sharing reads the chat through `chat.history`.
        guard onAway else { return all }
        return all.filter { [ChatStrings.actionPin, ChatStrings.actionUnpin, ChatStrings.actionShare].contains($0) }
    }

    // MARK: - the three writes

    public func renameRequested(_ row: ChatRow) { renaming = row }
    public func cancelRename() { renaming = nil }

    /// `PATCH /threads/{id}` with a title. A blank name is not sent: the server
    /// refuses it with a 400 (`chat.py:324`) and Android does not ask
    /// (`ServerChatPlace.kt:114`).
    public func rename(_ row: ChatRow, to title: String) {
        renaming = nil
        let name = String(title.trimmingCharacters(in: .whitespacesAndNewlines)
            .prefix(ChatStrings.renameMaxChars))
        guard !name.isEmpty, let id = row.threadID else { return }
        // **The header is not set here.** ``openTitle`` reads the list, so the
        // new name appears when the `PATCH` has landed and the list has been
        // read again — and a *refused* rename leaves the old name where it was
        // instead of the rejected one in the header for as long as the chat is
        // open. Android gets the same for free from `titleOf`.
        write(verb: ChatStrings.verbRename, method: "PATCH", path: ChatPath.thread(id),
              body: ChatPath.patchBody(title: name), onlyTo: rowServer)
    }

    /// `PATCH /threads/{id}` with `archived`. The server's, so it shows on
    /// every paired device.
    public func setArchived(_ row: ChatRow, _ archived: Bool) {
        guard row.canWrite, let id = row.threadID else { return }
        // The saved away copy moves the row between its lists (its messages
        // stay), but only once the house has taken the change.
        let house = server
        let copy = container.awayCopy
        let seen = copy.wipes
        write(
            verb: archived ? ChatStrings.verbArchive : ChatStrings.verbMoveBack,
            method: "PATCH",
            path: ChatPath.thread(id),
            body: ChatPath.patchBody(archived: archived),
            said: archived ? ChatStrings.archivedToast : ChatStrings.movedBackToast,
            onlyTo: rowServer,
            onSuccess: { copy.submit { $0.moveThread(house, id: id, archived: archived, wipesSeen: seen) } }
        )
    }

    public func deleteRequested(_ row: ChatRow) { deleting = row }
    public func cancelDelete() { deleting = nil }

    /// What the delete confirmation says (`ServerChatPlace.kt:102`). The thread
    /// is the household's, and this is the one place that fact is said.
    public func deleteText(_ row: ChatRow) -> String { ChatPrivacyStrings.deleteText(row.title, shared: row.shared) }

    /// `DELETE /threads/{id}` — **for the whole house**.
    ///
    /// The pin goes with it (`ChatHome.kt:477`): a key for a thread that no
    /// longer exists would sit in this phone's saved set for ever, and if the
    /// house ever reused the id it would pin a stranger's chat.
    public func delete(_ row: ChatRow) {
        deleting = nil
        guard row.canDelete, let id = row.threadID else { return }
        setPinned(row, false)
        if openThread == id { closeChat() }
        write(verb: ChatStrings.verbDelete, method: "DELETE", path: ChatPath.thread(id), body: nil,
              onlyTo: rowServer)
    }

    /// One write, its refusal worded, and both lists read again afterwards.
    ///
    /// Both: an archive moves a thread from one view to the other, so reading
    /// only the one the row came from leaves the other stale (Android's
    /// `refresh()` does the same, `ServerChatPlace.kt:95`).
    /// The server the rows on screen were read from (the lists', or the
    /// search's): a write a row drives goes only there (R7-APP2-1). With
    /// nothing read, the active server: a list read from another one is
    /// dropped the moment the address changes (``ApiRead/refresh()``), so no
    /// row of it can be on screen to drive a write.
    private var rowServer: String {
        threads.dataBase ?? archivedThreads.dataBase ?? hitsBase ?? container.store.serverURL
    }

    /// Where ``hits`` were read from.
    private var hitsBase: String?

    private func write(
        verb: String,
        method: String,
        path: String,
        body: Data?,
        said: String? = nil,
        onlyTo: String,
        onSuccess: (@MainActor () -> Void)? = nil
    ) {
        // Away, the house takes no writes but a send (§6).
        guard awayBox.link == nil else { return }
        let caller = caller
        let epoch = houseEpoch
        Task { @MainActor [weak self] in
            var said: String? = said
            do {
                // As an admin while signed in, and still only to `onlyTo`
                // (``ChatCaller``).
                try await caller.send(method: method, path: path, body: body, onlyTo: onlyTo)
                onSuccess?()
            } catch let trouble as DomovoiError {
                said = isAiOffRefusal(trouble) ? aiChatOffText : failureText(verb, trouble)
            } catch {
                said = failureText(verb, .unreachable("\(error)"))
            }
            // ``houseEpoch``: an "archived" toast for a thread in a house the
            // person has left names a chat that is no longer on screen, and
            // the new house's lists are its own start()'s business.
            guard let self, self.stillHome(epoch) else { return }
            self.toast = said
            self.refreshLists()
        }
    }

    /// A list read over the link that worked is the house answering: the
    /// header's old "turned off" or "not answering" line goes. `epoch` is
    /// ``houseEpoch`` as the read **started** (``ChatAwayBox/epoch``): an
    /// answer from a house the phone has since left is told to no one, or it
    /// would mark the new house ready.
    nonisolated static func answered<T: Sendable>(_ box: ChatAwayBox, _ epoch: Int, _ value: T) async -> T {
        await MainActor.run {
            if box.epoch == epoch { box.answered?(nil) }
        }
        return value
    }

    /// A chat opened with the mic stops following its person at its first
    /// spoken turn (V133), so the lists, which listed it as following, are
    /// read again, and so is the open chat's access (its line).
    /// A list read landed. If it holds the chat a spoken turn marked stale, its
    /// row is the house's word after the turn, so the mark goes.
    func listLanded(_ list: KeyPath<ChatModel, ApiRead<ChatThreadList>>) {
        guard let stale = followStale, stale == openThread else { return }
        // Only a read that started after the spoken turn (``spokenTurnDone()``
        // marks the numbers): one that began before it holds the chat as it
        // was, and says nothing about the turn.
        let after = list == \.threads ? followMark.threads : followMark.archived
        guard self[keyPath: list].landedFetch >= after else { return }
        let rows = self[keyPath: list].data?.threads ?? []
        if rows.contains(where: { $0.id == stale && $0.knowsSharing }) { followStale = nil }
    }

    public func spokenTurnDone() {
        storedAccess = nil
        followStale = openThread
        refreshLists()
        followMark = (threads.fetches, archivedThreads.fetches)
    }

    /// The request numbers (``ApiRead/fetches``) of the lists' reads started by
    /// the spoken turn: a landing older than these cannot clear ``followStale``.
    private var followMark: (threads: Int, archived: Int) = (0, 0)

    /// A list the house answered over the away link is kept as the saved copy
    /// (``AwayChatCopy``), while it is still the current link and house. Off
    /// the main thread, on the copy's queue; only the away path ever calls it.
    nonisolated static func saveList(_ copy: AwayChatCopy, _ box: ChatAwayBox, _ epoch: Int, _ house: String,
                                     archived: Bool, _ list: ChatThreadList, _ seen: Int) {
        guard box.epoch == epoch, box.link != nil else { return }
        copy.submit { $0.saveList(house, archived: archived, list, wipesSeen: seen) }
    }

    // MARK: - the saved copy (``AwayChatCopy``)

    /// What the phone saved of the away list and of the chats opened, read
    /// when the away link starts. Only ever shown on the away path, and
    /// never on a shared screen (the copy holds this device's private chats).
    public private(set) var savedCopy: AwayCopySnapshot?
    /// The open chat's messages are the saved ones (the house hasn't answered yet).
    public private(set) var savedChatShown = false

    private func savedList(archived: Bool) -> ChatThreadList? {
        guard awayBox.link != nil, !sharedScreenNow(), let saved = archived ? savedCopy?.archived : savedCopy?.open,
              !saved.threads.isEmpty else { return nil }
        return saved.list
    }

    private var allKnownThreads: [ChatThread] {
        var known: [ChatThread] = []
        if let open = threads.data ?? savedList(archived: false) { known.append(contentsOf: open.threads) }
        if let archived = archivedThreads.data ?? savedList(archived: true) { known.append(contentsOf: archived.threads) }
        return known
    }

    /// When the list now on screen was saved, if it is the saved copy and not the house's answer.
    public var savedCopyAt: Int64? {
        guard threads.data == nil, savedList(archived: false) != nil, let at = savedCopy?.open?.savedAt else { return nil }
        return min(at, nowMs())
    }

    /// The one plain line over the list while it is the saved copy and the
    /// house is not answering: the away link isn't up (`linkUp` false) or the
    /// live read failed. Not while the first online read is still loading.
    public func savedCopyLine(linkUp: Bool) -> String? {
        guard let at = savedCopyAt, !linkUp || threads.error != nil else { return nil }
        return AwayStrings.savedCopy(ago: relTimeMs(at, nowMs: nowMs()))
    }

    /// The line over a conversation that shows saved messages.
    public var savedChatLine: String? {
        guard savedChatShown, let id = openThread, let at = savedCopy?.chat(id)?.savedAt else { return nil }
        return AwayStrings.savedCopy(ago: relTimeMs(min(at, nowMs()), nowMs: nowMs()))
    }

    @ObservationIgnored private var watchingWipes = false

    /// A wipe while the saved copy is what is on screen: the saved rows and
    /// the line go, and a conversation showing only saved messages goes back
    /// to the list. A chat whose live history already loaded stays.
    private func watchTheCopyBeingWiped() {
        guard !watchingWipes else { return }
        watchingWipes = true
        container.awayCopy.onWipe(owner: self) { [weak self] in
            Task { @MainActor [weak self] in self?.savedCopyWiped() }
        }
    }

    private func savedCopyWiped() {
        guard savedCopy != nil || savedChatShown else { return }
        let showingSaved = savedChatShown
        savedCopy = nil
        if showingSaved { closeChat() }
    }

    /// Read the copy (on its queue) when the away link starts.
    private func loadSavedCopy() {
        let house = server
        let copy = container.awayCopy
        let epoch = houseEpoch
        guard !house.isEmpty else { savedCopy = nil; return }
        let seen = copy.wipes
        let job = copy.submit { $0.load(house) }
        Task { @MainActor [weak self] in
            let snap = await job.value
            // A wipe since the read began: what was read is not shown.
            guard let self, self.stillHome(epoch), self.awayBox.link != nil, copy.wipes == seen else { return }
            self.savedCopy = snap
            // A chat opened before the copy was read shows what was saved of it.
            if let id = self.openThread { self.showSavedMessages(id) }
        }
    }

    /// Draw what was saved of chat `id`, if nothing else is drawn yet.
    fileprivate func showSavedMessages(_ id: Int64) {
        guard awayBox.link != nil, !sharedScreenNow(), transcript.messages.isEmpty,
              let saved = savedCopy?.chat(id), !saved.messages.isEmpty else { return }
        let list = saved.list
        if let thread = list.thread, thread.id == id { storedAccess = thread }
        if let off = list.aiOff { threadAiOff = (off, list.aiOffNotice) }
        transcript.load(list.messages, thisDeviceID: deviceID)
        savedChatShown = true
    }

    /// The house answered for chat `id`: keep it as the saved copy.
    fileprivate func saveChat(_ id: Int64, _ list: ChatMessageList, seen: Int) {
        savedChatShown = false
        let house = server
        container.awayCopy.submit { $0.saveChat(house, id: id, list, wipesSeen: seen) }
    }

    private func refreshLists() {
        threads.refresh()
        archivedThreads.refresh()
        refreshUnsentChats()
    }

    // MARK: - sharing a chat

    /// Read the thread and hand its text to the share sheet
    /// (`ServerChatPlace.kt:136`). A thread that cannot be read shares nothing
    /// rather than an empty sheet, exactly as Android's `getOrNull()` does.
    public func share(_ row: ChatRow) {
        guard let id = row.threadID else { return }
        let caller = caller
        let title = row.title
        let epoch = houseEpoch
        let away = awayBox.link
        Task { @MainActor [weak self] in
            let read: ChatMessageList?
            if let away {
                read = try? await away.messages(id)
            } else {
                read = try? await caller.get(ChatPath.messages(id), as: ChatMessageList.self)
            }
            guard let list = read else { return }
            // ``houseEpoch``: this one hands a whole conversation to the share
            // sheet, so a read from the house the person has left would put
            // the *other house's* words into whatever they share next.
            // ``serverChanged()`` nils `sharing`; without this guard this task
            // set it back.
            guard let self, self.stillHome(epoch) else { return }
            self.sharing = ChatShare(
                title: title,
                text: ChatRules.shareText(title: title, messages: list.messages)
            )
        }
    }

    public func shared() { sharing = nil }

    // MARK: - the conversation

    /// Open `row`'s thread and read its messages.
    public func open(_ row: ChatRow) {
        guard let id = row.threadID else { return }
        open(thread: id, title: row.title)
    }

    /// Open a thread by id — what a help notification's tap asks for
    /// (``PendingChatThread``).
    public func open(thread id: Int64, title: String) {
        cancelStream()
        openThread = id
        newChat = false
        storedTitle = title
        storedAccess = nil
        followStale = nil
        threadAiOff = nil
        unsharing = false
        resetAwayCards()
        transcript.clear()
        savedChatShown = false
        beginOutboxConversation()
        // Away, a reply still being written for this phone is picked up once
        // the rows are in (`chat.stream`).
        loadMessages(id, resume: awayBox.link != nil)
    }

    /// A new chat. **Nothing is made on the server** until the first message
    /// needs a thread (`ChatScreen.kt:415`), so a new chat opened and left
    /// leaves no empty thread in the household's list.
    public func startNewChat() {
        cancelStream()
        openThread = nil
        newChat = true
        storedTitle = nil
        storedAccess = nil
        followStale = nil
        threadAiOff = nil
        shareNew = false
        unsharing = false
        resetAwayCards()
        transcript.clear()
        beginOutboxConversation()
    }

    public func closeChat() {
        cancelStream()
        openThread = nil
        newChat = false
        storedAccess = nil
        followStale = nil
        unsharing = false
        privateNoteUp = false
        resetAwayCards()
        transcript.clear()
        savedChatShown = false
        endOutboxConversation()
        refreshLists()
    }

    /// Whether the conversation is on screen at all.
    public var conversationOpen: Bool { openThread != nil || newChat }

    /// Whether the composer is offered.
    ///
    /// **Also while the house's AI is off** (1.5.0, core-0100): typed chat
    /// still runs house commands, so the box stays and the screen says AI is
    /// off at the top (``aiOffNotice``); only the model-only controls go
    /// (``modelControlsOffered``). A turn that needs the model is refused by
    /// the house with its own sentence, shown as the reply.
    ///
    /// A reply being written does **not** take the composer away — the box
    /// stays live so the next message can be typed while the last one
    /// finishes. That is ``canSend``'s question, not this one.
    public var composerOffered: Bool { conversationOpen && openWritable }

    /// Whether a send would be taken **now**.
    ///
    /// The one gate ``send(_:)`` and both composers ask. Nothing is queued: a
    /// send refused because a reply is being written is simply refused.
    ///
    /// **The house chat's composer draws its send in that state anyway, and
    /// disables it** — the owner's answer 70 (2026-11-04), which is Android's own
    /// shape (`ChatScreen.kt:1166-1171`, `enabled = canSend`). Inside a drawn
    /// composer this expression is exactly `!sending`, because
    /// ``composerOffered`` is that composer's precondition, so
    /// `.disabled(!canSend)` there says *a reply is being written* and nothing
    /// else. The views carry the rest of the reasoning.
    public var canSend: Bool { composerOffered && (!sending || awayReconnecting) && !awayWaiting }

    /// Show one page more of the open thread (``ChatTranscriptWindow``, D64).
    ///
    /// On the model and not on the view's own copy of the transcript, because
    /// ``transcript`` is `private(set)`: the window is the model's state, and
    /// it has to survive a redraw.
    public func showEarlier() {
        transcript.showEarlier()
    }

    /// Whether the house's AI is off, by the newest word on it: the open
    /// thread's read, the list's, the capabilities' `features.ai`, and away,
    /// an ERR `ai_off` (core-0103).
    public var aiOff: Bool {
        if let threadAiOff { return threadAiOff.off }
        if let listed = threads.data?.aiOff { return listed }
        if onAway { return awayAiOff }
        return !aiEnabled
    }

    /// The line at the top of every chat while the house's AI is off: the
    /// house's own `ai_off_notice`, else the shared sentence. Nil while AI
    /// is on. A new chat's first reply already starts with it
    /// (`stats.ai_off_notice`) and is shown as it is.
    public var aiOffNotice: String? {
        guard aiOff else { return nil }
        return threadAiOff?.notice ?? threads.data?.aiOffNotice ?? ChatStrings.aiOffNotice
    }

    /// Whether the controls that only the model can answer are drawn: a
    /// picture, a video, the per-chat internet switch. Not while AI is off.
    public var modelControlsOffered: Bool { !aiOff }

    /// Whether Yes / No buttons go under `message` (core-0104): a reply that
    /// asks a yes/no question (`stats.yes_no`), while it is the newest
    /// message and nothing is being sent. They send "yes" / "no".
    public func offersYesNo(_ message: ChatLiveMessage) -> Bool {
        message.role == "assistant" && message.stats?.yesNo == true && !message.pending
            && transcript.messages.last?.ordinal == message.ordinal && canSend
    }

    /// A Yes / No button: its word, as the reply.
    @discardableResult
    public func answerYesNo(_ yes: Bool) -> Bool {
        send(yes ? ChatStrings.yesReply : ChatStrings.noReply)
    }

    /// Why a picture cannot be read here, when that is certain
    /// (``visionMissing(_:)``). Nil otherwise.
    ///
    /// There is no paperclip in this app, so nothing offers to send one. This
    /// is here for the reply that **arrives** refused — a picture sent from the
    /// dashboard or from Android — so the sentence under it is the server's
    /// reason rather than a code.
    public var visionRefusal: String? {
        guard visionMissing(models.data) else { return nil }
        return ChatErrors.visionMissingText(model: models.data?.visionModel, admin: adminLive)
    }

    /// An admin is signed in on this phone now: the one reader a model's name
    /// is told to, outside a reply's details.
    ///
    /// ``AdminSession`` is not observable, so this reads ``adminRevision``,
    /// which ``adminMoved()`` bumps when the admin state changes: a view that
    /// reads this redraws when the phone signs in or out.
    public var adminLive: Bool {
        _ = adminRevision
        return container.admin.signedIn
    }

    /// Moves each time admin on this phone started, ended or changed
    /// (``adminMoved()``).
    public private(set) var adminRevision = 0

    /// Admin on this phone changed: what ``adminLive`` says is read again.
    public func adminMoved() { adminRevision += 1 }

    private func loadMessages(_ id: Int64, resume: Bool = false) {
        let caller = caller
        let who = deviceID
        let epoch = houseEpoch
        if let away = awayBox.link {
            loadAway(id, link: away, who: who, epoch: epoch, resume: resume)
            return
        }
        Task { @MainActor [weak self] in
            do {
                // As an admin when signed in (``ChatCaller``): another
                // device's private chat opened from "All chats in the house".
                let list = try await caller.get(ChatPath.messages(id), as: ChatMessageList.self)
                // **The thread that is open now, in the house that is open
                // now.** The id alone is not the key: a thread id belongs to a
                // house, two houses can both have a thread 7, and house A's
                // slow read then passed `openThread == 7` and drew house A's
                // conversation under house B's title. ``houseEpoch`` is the
                // other half, and it is also what drops a read from a house the
                // person has left when nothing at all is open.
                guard let self, self.stillHome(epoch), self.openThread == id else { return }
                if let thread = list.thread, thread.id == id {
                    self.storedAccess = thread
                    self.followStale = nil
                }
                if let off = list.aiOff { self.threadAiOff = (off, list.aiOffNotice) }
                self.transcript.load(list.messages, thisDeviceID: who)
            } catch let trouble as DomovoiError {
                guard let self, self.stillHome(epoch), self.openThread == id else { return }
                // Unshared (or deleted) while it was open: said, and closed.
                if ChatPrivacyRules.isGone(trouble) {
                    self.gone()
                    return
                }
                // ``ChatStrings/verbOpenChat``, not `verbSend`: **nothing was
                // sent**. This is the read that draws a conversation, and a
                // toast reading "send failed (offline?)" for a chat that would
                // not open names something the person did not do.
                self.toast = isAiOffRefusal(trouble)
                    ? aiChatOffText
                    : failureText(ChatStrings.verbOpenChat, trouble)
            } catch {
                return
            }
        }
    }

    // MARK: - sending

    /// Send `text`. Makes the thread first when this is a new chat.
    ///
    /// Returns whether anything went out, as Android's `send` does
    /// (`ChatScreen.kt:734`): a blank message, a second send while one is
    /// running, and a house whose AI is off all send nothing.
    ///
    /// - Parameter videoToken: a video staged by ``ChatVideoModel`` (1.4.0),
    ///   sent as `videos: [{token}]`. With one, a **blank** message goes: the
    ///   clip is the message, and the server's reply ("I'm watching
    ///   party.mp4 (2:31) now. …") comes back at once with no model asked.
    @discardableResult
    public func send(_ text: String, videoToken: String? = nil, picture: AwayPicture? = nil) -> Bool {
        let content = text.trimmingCharacters(in: .whitespacesAndNewlines)
        let video = videoToken.flatMap { $0.isEmpty ? nil : $0 }
        if let away = awayBox.link {
            // Away (1.5.0): words and a picture; no video.
            guard video == nil, !content.isEmpty || picture != nil, canSend, conversationOpen else { return false }
            if content.unicodeScalars.count > AwayWire.maxText {
                // Kept in the box, and said: the house would refuse it.
                toast = AwayStrings.tooLong
                return false
            }
            // Wiped (or the house's identity replaced) since this opened: it
            // can't be saved, so it isn't sent, and that is said.
            guard !outboxStale() else {
                toast = AwayStrings.notSavedNotSent
                closeChat()
                return false
            }
            let draft = AwayUnsent(clientID: AwayRequest.newClientID(), content: content, picture: picture,
                                   chatID: openThread, forNewChat: false, chatTitle: openThread == nil ? nil : storedTitle)
            // Saved on the phone before the first try, so a killed app keeps it.
            // Never sent from there without a tap.
            keepAtTap(draft, isNew: true)
            if awayReconnecting { enqueueAway(draft) } else { sendAway(draft, link: away) }
            return true
        }
        guard picture == nil else { return false }
        guard !content.isEmpty || video != nil, canSend, conversationOpen else { return false }
        sending = true
        transcript.beginSend(content: content, atISO: nowISO())
        let who = deviceID
        let epoch = houseEpoch
        stream = Task { @MainActor [weak self] in
            guard let self else { return }
            // `throws(DomovoiError)` on the `do` itself, which is what lets
            // the one `catch` below be the only one: a bare `do` is typed
            // `any Error` even when everything in it throws the same thing,
            // and the second `catch` that used to sit under this one could
            // not be reached.
            do throws(DomovoiError) {
                // Nil when the chat that asked moved on while the thread was
                // being made — ``ensureThread(_:)`` says what that means.
                // Nothing to say and nothing to settle: every caller that can
                // overtake a send goes through `cancelStream()`, which has
                // already put `sending` back.
                let made = self.openThread == nil
                guard let id = try await self.ensureThread(epoch) else { return }
                await self.run(
                    path: ChatPath.messages(id),
                    body: ChatPath.sendBody(content: content, deviceID: who, videoToken: video,
                                            headsUp: self.headsUp.prefs),
                    verb: ChatStrings.verbSend,
                    on: epoch,
                    madeThread: made ? id : nil
                )
                // **A video's chip hangs off the person's own row**, by its
                // id (`message_id`), and the server never sends that row back
                // on the stream — the optimistic one has no id. So the thread
                // is read again once the reply has landed, as `chat.jsx` does
                // after a video send, and the chip finds its row.
                if video != nil, !Task.isCancelled, self.stillHome(epoch), self.openThread == id {
                    self.loadMessages(id)
                }
            } catch {
                // The thread could not even be made: the refusal goes where the
                // reply would have been, as Android's `onFailure` puts it
                // (`ChatScreen.kt:773`). A private chat the server can't keep
                // private (1.5.0) says why in this app's words, and the chip
                // follows: a shared screen now, or a key to register again.
                switch ChatRefusal.of(error) {
                case .sharedScreen:
                    self.onSharedScreen()
                    self.transcript.failLive(ChatPrivacyStrings.sharedScreenLine)
                case .keyMissing:
                    self.reregister()
                    self.transcript.failLive(claimDetail(error) ?? sendFailureLine(error, verb: ChatStrings.verbNewChat))
                case nil:
                    self.transcript.failLive(sendFailureLine(error, verb: ChatStrings.verbNewChat))
                }
                self.endStream()
            }
        }
        return true
    }

    /// "Try again": a new reply to the last question, in place of the one it
    /// got (`POST /threads/{id}/retry`).
    ///
    /// Gated on ``ChatTranscript/canRetry``, which is
    /// ``ChatRules/canRetry(_:)``. A failed retry writes nothing on the server,
    /// and the transcript puts the old reply back.
    @discardableResult
    public func retry() -> Bool {
        // Away there is no retry: the five requests don't include it.
        guard awayBox.link == nil, let id = openThread, canSend, transcript.beginRetry() else { return false }
        sending = true
        let epoch = houseEpoch
        stream = Task { @MainActor [weak self] in
            await self?.run(
                path: ChatPath.retry(id),
                // No body. The route takes none (`chat.py:1069`), and Android
                // sends `{}` only because its builder always sends one.
                body: nil,
                verb: ChatStrings.verbTryAgain,
                on: epoch
            )
        }
        return true
    }

    /// One streamed round trip: open it, apply every event, then settle.
    ///
    /// - Parameter madeThread: the thread this send made for itself, if it
    ///   made one. An AI-off refusal deletes that thread at the house
    ///   (core-0103), so the chat goes back to being a new one here rather
    ///   than leaving a ghost.
    private func run(path: String, body: Data?, verb: String, on epoch: Int, madeThread: Int64? = nil) async {
        let client = container.client
        do {
            let events = try await client.events(method: "POST", path: path, body: body)
            for try await event in events {
                // ``houseEpoch`` beside the cancellation check: a stream opened
                // against the old house must not write its words into the
                // transcript of the new one.
                guard !Task.isCancelled, stillHome(epoch) else { break }
                react(to: transcript.apply(event))
            }
        } catch let trouble as DomovoiError where isAiOffRefusal(trouble) && !transcript.retrying {
            // AI off (core-0103): the house's sentence is the reply, nothing
            // was stored, and a chat made for this message is gone.
            guard stillHome(epoch) else { return }
            transcript.refusedReply(trouble.failure.flatMap { serverDetail(in: $0.body) } ?? ChatStrings.aiOffNotice)
            threadAiOff = (true, threadAiOff?.notice)
            if let madeThread, openThread == madeThread {
                openThread = nil
                newChat = true
                storedAccess = nil
            }
        } catch let trouble as DomovoiError {
            guard stillHome(epoch) else { return }
            transcript.failLive(sendFailureLine(trouble, verb: verb))
            if ChatPrivacyRules.isGone(trouble) {
                endStream()
                gone()
                return
            }
        } catch {
            guard stillHome(epoch) else { return }
            transcript.failLive(failureText(verb, .unreachable("\(error)")))
        }
        guard stillHome(epoch) else { return }
        endStream()
    }

    private func react(to step: ChatStreamStep) {
        // Refused for want of the vision model: read what is installed again,
        // so the refusal's own sentence is right next time
        // (`ChatScreen.kt:776`).
        if case .failed(_, let code, _) = step, code == ChatErrors.visionModelMissing {
            models.refresh()
        }
    }

    private func endStream() {
        switch transcript.finishStream(atISO: nowISO()) {
        case .keptOldReply(let why):
            // A retry that failed. The old reply is back — the thread on the
            // server never changed — and the failure is said once, as a toast,
            // rather than left attached to a reply that is not the one that
            // failed.
            //
            // **Nothing at all when the stream gave no reason**, as Android
            // does (`ChatScreen.kt:879` is `live.error?.let { toast(...) }`).
            // The fallback this used to have was `ChatStrings.searchFailed`,
            // which is "couldn't search": a retry whose stream opened, said
            // something and closed without an `error` or a `done` — a generator
            // ending early, a worker restart, a proxy closing after the headers
            // — told the person **the search** could not run. The old reply is
            // back on screen, which is the truth and is itself the answer.
            if let why { toast = ChatStrings.couldNotTryAgain(why) }
        // `.unfinished` had a `verb == verbTryAgain` branch, which could not be
        // reached: during a retry `stashed` stays non-nil until a `done`
        // settles it, so `finishStream` takes `.keptOldReply` every time and a
        // retry that got its `done` leaves nothing running at all.
        case .unfinished, .finished, .nothingRunning:
            break
        }
        sending = false
        // The list's own row for this thread is now stale: its snippet, its
        // count and its `updated_at` all moved.
        //
        // **Not for a stream that was cancelled.** `stop()` → `cancelStream()`
        // → `threads.stop()`, and then the cancelled task's continuation got
        // here and re-issued the two reads `stop()` had just stopped
        // (``ApiRead/refresh()`` re-joins the server-change registry), so a
        // screen going away asked the house for both lists on its way out.
        guard !Task.isCancelled else { return }
        refreshLists()
    }

    /// - Parameter keepOutbox: a new session of the same house is taking over
    ///   (``useAway(_:)``): the message waiting at the head stays waiting, to
    ///   be sent again by the new link under the same `client_id`.
    private func cancelStream(keepOutbox: Bool = false) {
        stream?.cancel()
        stream = nil
        sending = false
        awayWake = nil
        if keepOutbox {
            endAwayStretch()
        } else {
            dropAwayOutbox()
        }
    }

    /// The thread to write to: the one open, or the one this message makes
    /// (`ensureThread`, `ChatScreen.kt:438`).
    /// Nil when the chat that asked for the thread is no longer the one open:
    /// the thread was made on the server, and **this is not the send that may
    /// claim it**.
    ///
    /// Writing `openThread` here regardless was the same defect class as B1 in
    /// its worst form. Send from a new chat; while `POST /threads` is in
    /// flight, tap a row. `open(_:)` sets `openThread = 2` and reads thread
    /// 2's messages; the POST's continuation then clobbered `openThread` to
    /// the brand-new thread 77, so thread 2's own read failed *its* guard and
    /// was discarded, the header showed thread 2's title over an empty
    /// transcript, and the next message went into thread 77. Narrow —
    /// `session.data(for:delegate:)` is cancellation-aware, so the cancelled
    /// POST normally throws — but the guard is one line and
    /// ``ApiRead/run()``'s comment is this project's rule: *"a `fetch` that
    /// ignores cancellation can still return."*
    ///
    /// The thread it made is left behind on the house's list, as Android's is
    /// (`ChatScreen.kt:438` has no guard either). An empty thread in the list
    /// is a smaller wrong thing than a composer pointed at a chat that is not
    /// on screen.
    private func ensureThread(_ epoch: Int) async throws(DomovoiError) -> Int64? {
        if let openThread { return openThread }
        let body = ChatPrivacyRules.createBody(hasKey: hasDeviceKey, sharedScreen: isSharedScreen, shareNew: shareNew)
        let made = try await container.client.post(ChatPath.newThread, body: body, as: ChatThread.self)
        guard stillHome(epoch), newChat, openThread == nil, !Task.isCancelled else { return nil }
        openThread = made.id
        newChat = false
        if made.knowsSharing { storedAccess = made }
        return made.id
    }

    // MARK: - private chats (1.5.0)

    /// This phone holds a device key for the server: a new chat is private
    /// unless the switch says otherwise.
    public var hasDeviceKey: Bool { container.deviceKeys.holdsDeviceKey(for: container.store.serverURL) }

    /// The server marked this install a shared screen.
    public var isSharedScreen: Bool { sharedScreenNow() }

    /// The open thread with its access fields: what its messages, a create or
    /// a share last said, else the list's row. Nil for a new chat, or before
    /// a server from before 1.5.0 has said anything about sharing.
    public var openAccess: ChatThread? {
        guard let openThread else { return nil }
        if let storedAccess, storedAccess.id == openThread { return storedAccess }
        let known = allKnownThreads
        return known.first { $0.id == openThread && $0.knowsSharing }
    }

    /// Whether the server lets this phone write in the open chat. A new chat
    /// is this phone's; an older server denies nothing.
    public var openWritable: Bool { openAccess?.writable ?? true }

    /// The chip under the conversation's title, or nil when nothing is said
    /// (an older server's open chat). A keyless phone's new chat says
    /// "Shared with the household".
    public var privacyLine: String? {
        if let access = openAccess {
            return ChatPrivacyRules.line(
                shared: access.shared == true, sharedScreen: isSharedScreen,
                follows: openFollows, mine: access.mine == true
            )
        }
        guard newChat else { return nil }
        return ChatPrivacyRules.newChatLine(hasKey: hasDeviceKey, sharedScreen: isSharedScreen, shareNew: shareNew)
    }

    /// The open chat is listed wherever its person is signed in (V133), on a
    /// house that says so. False keeps today's words.
    public var openFollows: Bool {
        // Not between a spoken turn and the read that says whether the chat
        // still follows: the old row's word is stale then.
        if let followStale, followStale == openThread { return false }
        return ChatPrivacyRules.follows(openAccess)
    }

    /// The thread a spoken turn just landed in, until its access is read
    /// again (``spokenTurnDone()``): it may have stopped following.
    private var followStale: Int64?

    /// The stop-sharing question for the open chat.
    public var unshareAsk: String { ChatPrivacyRules.unshareAsk(follows: openFollows) }

    /// The note under the chat list (``ChatPrivacyRules/followNote(houseHas:owner:sharedScreen:keyPending:hasDeviceKey:setupComplete:)``):
    /// `owner` is who this phone is at the house now, `keyPending` whether its
    /// key still waits for a yes, `setupComplete` the house's first-run state
    /// when the phone knows it. Nil when nothing is said, and always for a
    /// phone with no device key.
    public func followNote(owner: DeviceOwner?, keyPending: Bool, setupComplete: Bool? = nil) -> String? {
        ChatPrivacyRules.followNote(
            houseHas: container.houseFeatures.has(HouseFeatures.chatsFollowPerson),
            owner: owner, sharedScreen: isSharedScreen, keyPending: keyPending,
            hasDeviceKey: hasDeviceKey, setupComplete: setupComplete
        )
    }

    /// Whether the chip's lock or people icon is the shared one.
    public var privacyShared: Bool {
        if isSharedScreen { return true }
        if let access = openAccess { return access.shared == true }
        return shareNew || !hasDeviceKey
    }

    /// The "Share with household" switch is drawn: for the owner or an admin
    /// of an open chat, or for a new chat on a phone with a key; never on a
    /// shared screen.
    public var showsShareSwitch: Bool {
        if onAway { return false }
        if let access = openAccess { return ChatPrivacyRules.showsShareSwitch(access, sharedScreen: isSharedScreen) }
        return newChat && hasDeviceKey && !isSharedScreen
    }

    /// The admin's banner over another device's private chat.
    public var adminBanner: String? {
        guard let access = openAccess, access.adminView else { return nil }
        return ChatPrivacyStrings.adminBanner(access.ownerName)
    }

    /// The first-use note, while it is up.
    public var privateNote: String? { privateNoteUp ? ChatPrivacyStrings.trulyPrivateNote : nil }

    public func closePrivateNote() { privateNoteUp = false }

    /// Put the note up once on this phone, in a home-server chat on a phone
    /// with a key, where the phone's own chat exists. The conversation's view
    /// asks when it appears (it knows whether the phone's chat is here).
    public func showPrivateNoteIfDue() {
        guard conversationOpen, !privateNoteUp else { return }
        guard phoneChatHere, hasDeviceKey, !isSharedScreen, !noteBook.seen else { return }
        noteBook.markSeen()
        privateNoteUp = true
    }

    /// The switch was flipped. Off asks first (``unsharing``).
    public func shareSwitched(_ on: Bool) {
        if newChat && openThread == nil {
            shareNew = on
            return
        }
        if on { setShared(true) } else { unsharing = true }
    }

    public func cancelUnshare() { unsharing = false }

    public func confirmUnshare() {
        unsharing = false
        setShared(false)
    }

    /// `PATCH /threads/{id}` with `shared` (the owning phone, or an admin).
    private func setShared(_ want: Bool) {
        guard awayBox.link == nil, let id = openThread else { return }
        let caller = caller
        let epoch = houseEpoch
        Task { @MainActor [weak self] in
            do throws(DomovoiError) {
                let answer = try await caller.patch(ChatPath.thread(id), body: ChatPrivacyRules.shareBody(want), as: ChatThread.self)
                guard let self, self.stillHome(epoch), self.openThread == id else { return }
                if answer.knowsSharing { self.storedAccess = answer }
                let follows = ChatPrivacyRules.follows(answer)
                self.toast = want ? ChatPrivacyStrings.sharedToast : ChatPrivacyRules.unsharedToast(follows: follows)
                self.refreshLists()
            } catch {
                guard let self, self.stillHome(epoch), self.openThread == id else { return }
                if ChatPrivacyRules.isGone(error) {
                    self.gone()
                } else if ChatRefusal.of(error) == .sharedScreen {
                    self.onSharedScreen()
                    self.toast = ChatPrivacyStrings.sharedScreenLine
                } else {
                    self.toast = failureText(ChatPrivacyStrings.shareSwitch, error)
                }
            }
        }
    }

    /// This chat isn't this phone's to see any more: said, and closed.
    private func gone() {
        toast = ChatPrivacyStrings.goneLine
        closeChat()
    }

    /// The admin's filter is offered: while this phone holds an admin
    /// session (``ChatPrivacyRules/offersScope(adminSignedIn:)``, CH-08).
    /// Signing in or out is an identity change (``identityChanged()``), which
    /// bumps ``identityTick``, so a view drawing this draws again.
    public var offersScope: Bool {
        _ = identityTick
        return !onAway && ChatPrivacyRules.offersScope(adminSignedIn: container.admin.signedIn)
    }

    /// The line in the filter's place while this phone is not signed in as an
    /// admin: "Signing in as admin shows all chats in the house", with a way
    /// to sign in. The session lives in memory only, by design
    /// (``AdminSession``), so every restart lands here until the person signs
    /// in again.
    public var offersScopeSignIn: Bool {
        _ = identityTick
        return ChatPrivacyRules.offersScopeSignIn(adminSignedIn: container.admin.signedIn, onAway: onAway)
    }

    public func showAllChats(_ all: Bool) {
        guard all != wantAll else { return }
        wantAll = all
        scope.showingAll = all
        refreshLists()
        // The search follows the filter.
        let trimmed = filter.trimmingCharacters(in: .whitespacesAndNewlines)
        if !trimmed.isEmpty { typed(filter) }
    }

    /// The device key came or went: the lists were read with the old one.
    public func deviceKeyChanged() {
        refreshLists()
    }

    // MARK: - coming and going

    public func setToast(_ said: String?) { toast = said }

    /// Read the open thread again, in place — what a video job that has just
    /// finished asks for, because the core has written its summary (and the
    /// answer to the clip's question) into the thread as new rows.
    ///
    /// Not ``open(thread:title:)``, which clears the transcript first and
    /// would blank the conversation for a round trip. Nothing while a reply
    /// is being written: ``ChatTranscript/load(_:thisDeviceID:)`` refuses it
    /// then anyway, and the stream's own end reads the lists again.
    public func reloadOpenThread() {
        guard let openThread, !transcript.streaming else { return }
        loadMessages(openThread)
    }

    /// A push arrived.
    public func received(_ event: StateEvent) {
        threads.received(event)
        archivedThreads.received(event)
        // A message in the thread on screen, from another device or from this
        // one: read it back — but **not** while a reply is being written here,
        // which `ChatTranscript.load` refuses anyway.
        if let openThread, Self.listEvents.contains(event.type), !transcript.streaming {
            loadMessages(openThread)
        }
    }

    public func start() {
        threads.refresh()
        models.refresh()
        // **Both lists, always**, as Android does: `ServerChatPlace.chats` is
        // `threads + archivedThreads` and both are read on mount
        // (`ServerChatPlace.kt:65-70`, `:87`).
        //
        // Reading the archived list only `if showArchived` was a closed loop.
        // The only control that calls ``showArchived(_:)`` is the row the list
        // draws **when the archived count is non-zero** (`ChatHome.kt:443`'s
        // `archived.isNotEmpty()`), the count comes from this read, and the
        // read was waiting to be asked for — so the archived chats were simply
        // missing when Chat was opened, and turned up later, after the first
        // push or the first write, for no reason the person could see.
        archivedThreads.refresh()
        // What the phone kept from being away, for the list's "Not sent" lines
        // (at home too: they open over the away link, ``AwayChatView``).
        refreshUnsentChats()
    }

    /// The app moved house. Everything here is the old house's — the thread
    /// ids, which two houses can both have, most of all.
    public func serverChanged() {
        forgetConversations()
        threads.serverChanged()
        archivedThreads.serverChanged()
        models.serverChanged()
        refreshUnsentChats()
    }

    /// Who asks changed (``PersonScope``, ``PersonScope/Part/person``): "this
    /// is me" or "not me" from any screen, the house saying the phone changed
    /// hands, another server, a forget, the token or the device key coming or
    /// going, a shared-screen answer, an admin grant. A private chat belongs
    /// to the device and its person (core-0133). Run synchronously in the
    /// same turn as the change, so the chats, open conversation, search,
    /// share text, pictures and unsent away messages read as the old asker
    /// are gone before SwiftUI draws again; the two lists empty themselves on
    /// the same signal and read again if Chat is in use. Every task in flight
    /// is dropped (``houseEpoch``).
    public func identityChanged() {
        forgetConversations()
        identityTick += 1
    }

    /// Bumped by ``identityChanged()``: what a view watches to drop what it
    /// holds itself for the conversation (the away composer's words and the
    /// picture held for the next send).
    public private(set) var identityTick = 0

    /// Everything this model holds about conversations, dropped, and every
    /// task in flight for them made stale.
    private func forgetConversations() {
        // **First**, so that every task already in flight for the old house
        // fails ``stillHome(_:)`` from here on, whatever order its continuation
        // runs in.
        houseEpoch += 1
        debounce?.cancel()
        cancelStream()
        openThread = nil
        newChat = false
        storedTitle = nil
        transcript.clear()
        endOutboxConversation()
        filter = ""
        hits = nil
        hitsBase = nil
        searchFailed = false
        showArchived = false
        renaming = nil
        deleting = nil
        sharing = nil
        storedAccess = nil
        followStale = nil
        shareNew = false
        unsharing = false
        wantAll = false
        scope.showingAll = false
        // A picture is keyed by the message id, which is the other house's
        // (core-0078: the wrong-key class).
        awayPictures = [:]
        unsentAway = [:]
        awayWritten = []
        awayStartedMs = [:]
        awayOutboxServer = nil
        // The other house's "not sent" lines (a title is a person's words).
        unsentChats = []
        awayReplyDropped = false
        awayRecheck = AwayRecheck()
        threadAiOff = nil
        awayAiOff = false
        awayHold?.cancel()
        awayWaiting = false
        savedCopy = nil
        savedChatShown = false
        // The pins are **not** cleared: they are keyed by address, so the
        // other house's are simply not matched, and coming home finds them
        // where they were.
        pinKeys = book.all
    }

    public func stop() {
        debounce?.cancel()
        cancelStream()
        threads.stop()
        archivedThreads.stop()
        models.stop()
    }
}

/// What the history list draws (`ChatHome.kt:421`), as one value.
public enum ChatListContent: Equatable, Sendable {
    /// Rows.
    case rows([ChatRow])
    /// Nothing, with a line saying which nothing it is, and the hint that goes
    /// with it where there is one.
    case empty(String, hint: String?)
    /// A search has been asked and has not answered. **Nothing is drawn** —
    /// not "no chats match", which would be a different and wrong answer for
    /// the few hundred milliseconds before the real one.
    case waiting
}

/// A chat as text, on its way to the share sheet.
public struct ChatShare: Equatable, Sendable {
    public let title: String
    public let text: String

    public init(title: String, text: String) {
        self.title = title
        self.text = text
    }
}

// MARK: - away chat (1.5.0)

/// An away send, kept as it went: what "Tap to retry" sends again.
struct AwayUnsent: Sendable {
    let clientID: String
    let content: String
    let picture: AwayPicture?
    var chatID: Int64?
    /// Written for "a new chat" and restored from the phone: it moves into a
    /// chat only when the person sends it, never because another message
    /// made that chat.
    var forNewChat = false
    /// The chat's name when it was written (for the list's "not sent" line).
    var chatTitle: String?
    /// When a try first started writing it to the house, if one did.
    var writtenAt: Int64?
}

/// Tells the chat when the outbox on the phone is wiped or changes; stops
/// when the chat is gone.
final class AwayWipeWatch: @unchecked Sendable {
    private var store: AwayKeptStore?
    private var ids: [UUID] = []
    private var changeID: UUID?

    func start(_ store: AwayKeptStore, wiped: @escaping @Sendable () -> Void, changed: @escaping @Sendable () -> Void) {
        self.store = store
        ids = [store.observeWipes(wiped)]
        changeID = store.observeChanges(changed)
    }

    deinit {
        for id in ids { store?.stopObservingWipes(id) }
        if let changeID { store?.stopObservingChanges(changeID) }
    }
}

/// The away link, readable from the reads `init` builds (any thread).
final class ChatAwayBox: Sendable {
    private let box = Mutex<(any ChatAwayLink)?>(nil)
    private let told = Mutex<(@MainActor (Error?) -> Void)?>(nil)
    private let house = Mutex<Int>(0)
    /// ``ChatModel``'s house epoch, readable from the reads `init` builds: the
    /// read takes it when it starts and tells the header only while it holds.
    var epoch: Int {
        get { house.withLock { $0 } }
        set { house.withLock { $0 = newValue } }
    }
    /// ``ChatModel/awayAnswered``, readable from the reads `init` builds.
    var answered: (@MainActor (Error?) -> Void)? {
        get { told.withLock { $0 } }
        set { told.withLock { $0 = newValue } }
    }
    var link: (any ChatAwayLink)? {
        get { box.withLock { $0 } }
        set { box.withLock { $0 = newValue } }
    }
}

extension ChatModel {

    /// The chat on screen is going the away path.
    public var onAway: Bool { awayBox.link != nil }

    /// Go the away path (`link`), or back to today's (nil): what
    /// ``AwayChatController`` hands over as the phone leaves home, the engine
    /// starts or stops, or the phone gets home. Everything in flight on the
    /// old path is dropped (``houseEpoch``'s rule), the lists are read again,
    /// and an open chat is read again on the new path.
    public func useAway(_ link: (any ChatAwayLink)?) {
        let was = awayBox.link
        guard (was as AnyObject?) !== (link as AnyObject?) else { return }
        // A new session of the same house (the app came back from the
        // background, the engine started again) keeps a message still inside
        // its retry window: it goes again over the new link with the same
        // `client_id`. A message the person took back is not at the head any
        // more, and one past its window is already "Not sent".
        let carried = link == nil ? nil : carriableHead()
        houseEpoch += 1
        debounce?.cancel()
        cancelStream(keepOutbox: carried != nil)
        awayBox.link = link
        filter = ""
        hits = nil
        searchFailed = false
        wantAll = false
        scope.showingAll = false
        unsharing = false
        threadAiOff = nil
        awayReplyDropped = false
        // A new session of the same house keeps what stayed unsent (its
        // window ended while the app was away): still on screen, still marked
        // "Not sent" or "May have been sent", still sent only by the person's
        // tap, under its own `client_id`. Another house's session keeps none.
        let keepLocal = carried != nil || (link != nil && awayOutboxServer == server
            && transcript.messages.contains { $0.notSent != nil || $0.waiting })
        if !keepLocal {
            unsentAway = [:]
            awayWritten = []
            awayStartedMs = [:]
            awayOutboxServer = nil
            awayShown = []
            awayOrdinalID = [:]
        }
        resetAwayCards()
        savedChatShown = false
        if link == nil { savedCopy = nil } else { watchTheCopyBeingWiped(); loadSavedCopy() }
        refreshLists()
        if let openThread {
            if !keepLocal { transcript.clear() }
            loadMessages(openThread, resume: link != nil)
        }
        if let carried, let link {
            awayHead = nil
            awayReconnecting = false
            let waited = Double(max(nowMs() - carried.started, 0)) / 1000
            Self.awayLog.notice("away retry: pending send (new session)")
            sendAway(carried.head.draft, link: link, existing: carried.head.ordinal, waited: waited)
        }
        // What the phone kept for the open chat is shown again (only shown).
        if link != nil { restoreKept() }
    }

    /// The message waiting at the head, when it is still inside its window.
    private func carriableHead() -> (head: (ordinal: Int, draft: AwayUnsent), started: Int64)? {
        // The house the message was written for must be the house this new
        // link is for: the link doesn't carry its address, so it is the saved
        // server, read in the same main-actor step as the swap. Another
        // house's session never sends it.
        guard let head = awayHead, awayOutboxServer == server,
              let started = awayStartedMs[head.draft.clientID],
              Double(nowMs() - started) < AwayRetry.window * 1000 else { return nil }
        return (head, started)
    }

    // MARK: - looking again by itself (R8M follow-up)

    /// The network came back, the app became active, or the screen appeared:
    /// see whether anything is stale and, at most once per
    /// ``AwayRecheck/spacing``, ask. `headerFailed` is whether the header
    /// shows any failure line. Nothing is sent that was not already being sent
    /// (the same message, the same `client_id`); a lost reply is asked for, not
    /// sent again; otherwise it is one thread-list read, over the link in use,
    /// which clears the header only if the house answers.
    ///
    /// Log lines (subsystem `org.codersfarm.domovoi`, category `away`), never
    /// with a message or an address: `away recheck: <trigger>`, `away recheck:
    /// skipped (spacing)`, `away retry: pending send`, `away resume: asking
    /// for reply`.
    public func awayTrigger(_ trigger: AwayRecheck.Trigger, headerFailed: Bool) {
        guard awayBox.link != nil else { return }
        let waking = awayHead != nil && awayOutboxServer == server && (awayWake.map { !$0.isCancelled } ?? false)
        let need = AwayRecheck.Need(
            pendingSend: waking,
            replyDropped: awayReplyDropped && !sending && openThread != nil,
            headerFailed: headerFailed)
        switch awayRecheck.decide(need, now: Double(nowMs()) / 1000) {
        case .healthy:
            return
        case .spacing:
            Self.awayLog.notice("away recheck: skipped (spacing)")
        case .run(.retryPending):
            Self.awayLog.notice("away retry: pending send")
            awayWake?.cancel()
        case .run(.askForReply):
            Self.awayLog.notice("away resume: asking for reply")
            if let openThread { loadMessages(openThread, resume: true) }
        case .run(.readList):
            Self.awayLog.notice("away recheck: \(trigger.rawValue, privacy: .public)")
            threads.refresh()
        }
    }

    /// Whether "Try now" has a link to try (away chat is up as far as this
    /// model knows). Without one nothing is offered: there is nothing to try.
    public var canTryNow: Bool { awayBox.link != nil }

    /// The stage's "Try now" (1.6.2): ONE request over the away link, a
    /// `chat.list` for the newest chat (``ChatAwayLink/probe()``). It reads
    /// nothing else and never sends or retries a message, and it asks for no
    /// stream. If the connection is closed or failed it redials, as any
    /// request does (one connect, shared with the controller's own); a
    /// hold-off the house asked for is respected. When the house answered the
    /// header follows it (``awayAnswered``); the list and any cut-off reply are
    /// picked up by the usual triggers (``awayTrigger(_:headerFailed:)``).
    public func awayTryNow() async -> AwayTryResult {
        guard let link = awayBox.link else { return .notTried }
        do {
            try await link.probe()
        } catch {
            awayAnswered?(error)
            return .notReached
        }
        awayAnswered?(nil)
        return .reached
    }

    /// Stop this phone's reply in the open chat (`chat.cancel`). The stream
    /// ends with the house's `cancelled` error and the partial reply is kept,
    /// as at home.
    public func cancelAwayReply() {
        guard let link = awayBox.link, let id = openThread, sending else { return }
        Task { _ = try? await link.cancel(id) }
    }

    /// Whether the open chat's reply can be stopped from here.
    public var canCancelAwayReply: Bool { onAway && sending && !awayReconnecting && openThread != nil }

    fileprivate func loadAway(_ id: Int64, link: any ChatAwayLink, who: String?, epoch: Int, resume: Bool) {
        // What was saved of this chat is drawn at once; the house's answer replaces it.
        showSavedMessages(id)
        let seen = container.awayCopy.wipes
        Task { @MainActor [weak self] in
            do {
                let list = try await link.messages(id)
                guard let self, self.stillHome(epoch), self.openThread == id else { return }
                self.saveChat(id, list, seen: seen)
                if let thread = list.thread, thread.id == id {
                    self.storedAccess = thread
                    self.followStale = nil
                }
                if let off = list.aiOff { self.threadAiOff = (off, list.aiOffNotice) }
                self.awayLookupCards = list.lookupCards
                self.transcript.load(list.messages, thisDeviceID: who)
                // The rows are the house's word now: a card answered here
                // reads back answered (or not, when the answer never landed).
                self.awayCardAnswers = [:]
                self.awayReplyDropped = false
                self.awayAnswered?(nil)
                if resume { self.resumeAway(id, link: link, epoch: epoch) }
            } catch {
                guard let self, self.stillHome(epoch), self.openThread == id else { return }
                self.awayAnswered?(error)
                if (error as? AwayErr)?.code == "not_found" {
                    self.gone()
                    return
                }
                self.toast = awayFailureLine(error)
            }
        }
    }

    /// `chat.stream`: a reply the house is still writing for this phone in
    /// `id`, after a dropped connection or a reopened app.
    private func resumeAway(_ id: Int64, link: any ChatAwayLink, epoch: Int) {
        guard !sending else { return }
        stream = Task { @MainActor [weak self] in
            let found: AsyncThrowingStream<ServerEvent, Error>?
            do { found = try await link.resume(id) } catch {
                // A refusal (busy, rate) keeps the stored rows and says why;
                // the reply may have finished meanwhile, so read them again.
                guard let self, self.stillHome(epoch), self.openThread == id, !Task.isCancelled else { return }
                if error is AwayErr {
                    self.toast = awayFailureLine(error)
                    self.rereadIfReplyMissing(id)
                }
                return
            }
            guard let events = found else {
                // "Not running": the reply may have finished between the
                // history read and this answer, so read the history again.
                guard let self, self.stillHome(epoch), self.openThread == id, !Task.isCancelled else { return }
                self.rereadIfReplyMissing(id)
                return
            }
            guard let self, self.stillHome(epoch), self.openThread == id, !Task.isCancelled,
                  self.transcript.beginResume() else { return }
            self.sending = true
            await self.consumeAway(events, epoch: epoch, hadPicture: false)
            guard self.stillHome(epoch) else { return }
            self.endStream()
            if !Task.isCancelled, self.openThread == id { self.loadMessages(id) }
        }
    }

    /// The rows end on the person's own turn, so a reply may have been stored
    /// since they were read: read them again (without resuming).
    private func rereadIfReplyMissing(_ id: Int64) {
        guard !sending, !transcript.streaming, transcript.messages.last?.role == "user" else { return }
        loadMessages(id)
    }

    /// A send's stream ended without its `done` (the connection dropped once
    /// the house had stored the message, or the stream closed empty): ask the
    /// house for the reply again. Returns whether the stored rows should be
    /// read now: false only when the house could not be reached.
    private func recoverAway(_ id: Int64, link: any ChatAwayLink, epoch: Int, hadPicture: Bool) async -> Bool {
        do {
            if let events = try await link.resume(id) {
                guard stillHome(epoch), !Task.isCancelled, openThread == id else { return false }
                transcript.restartLive()
                return await consumeAway(events, epoch: epoch, hadPicture: hadPicture)
            }
            return true
        } catch {
            guard stillHome(epoch) else { return false }
            if error is AwayErr {
                toast = awayFailureLine(error)
                return true
            }
            return false
        }
    }

    /// A send over the away path: the user turn goes on screen at once, the
    /// house stores it (making the chat when this is a new one), and the
    /// reply streams in. When it has landed the chat is read again, so the
    /// rows are the house's own (a reply too large for one event is only
    /// whole there, §8 item 4).
    ///
    /// A send that never got the house's answer (the connection failed
    /// first, or the house refused it) is marked "Not sent. Tap to retry"
    /// under the message itself, with why (core-0098); the box isn't filled
    /// again, the marked message is the way to send it again. An AI-off
    /// refusal is the house's sentence as the reply (core-0103), nothing
    /// stored.
    ///
    /// A send that can't reach the house at all (the connect or the intro
    /// points failed, the handshake timed out, or DAC2 went unanswered) is
    /// not given up on: it stays "Sending…" and is tried again, with the
    /// same `client_id`, for ``AwayRetry/window`` seconds (the house is
    /// probably restarting). Only then is it marked "Not sent". Anything the
    /// house said (a refusal) ends it at once.
    ///
    /// - Parameter existing: the ordinal of a message already on screen,
    ///   waiting its turn behind another.
    fileprivate func sendAway(_ draft: AwayUnsent, link: any ChatAwayLink, existing: Int? = nil, waited carriedWait: Double = 0) {
        let picture = draft.picture
        sending = true
        let ordinal: Int
        if let existing, transcript.beginReply(after: existing) {
            ordinal = existing
        } else {
            ordinal = transcript.beginSend(content: draft.content, atISO: nowISO(), pictures: picture == nil ? 0 : 1)
        }
        let epoch = houseEpoch
        let chatID = draft.chatID
        let wait = self.wait
        awayOrdinalID[ordinal] = draft.clientID
        awayShown.insert(draft.clientID)
        awayOutboxServer = server
        if awayStartedMs[draft.clientID] == nil {
            awayStartedMs[draft.clientID] = nowMs() - Int64(carriedWait * 1000)
        }
        stream = Task { @MainActor [weak self] in
            guard let self else { return }
            // The first try waits for the message's save on the phone (a
            // killed app keeps what was said), in the order of the taps.
            if let job = self.awayKeepJobs[draft.clientID] {
                let saved = await job.value
                self.awayKeepJobs[draft.clientID] = nil
                guard self.stillHome(epoch), !Task.isCancelled else { return }
                guard self.saveAllowsSend(saved, draft: draft, hadPicture: picture != nil) else { return }
            }
            let start: AwaySendStart
            var tries = 0
            var waited = carriedWait
            // Set once the message has gone "Sending…" (the pending reply is
            // taken out while it waits).
            var suspended = false
            while true {
                // This try may write the message: from here on it is not
                // taken back (until a try that wrote nothing says so).
                let writtenBefore = self.awayWritten.contains(draft.clientID)
                do {
                    self.awayWritten.insert(draft.clientID)
                    // The link says when the request is about to go out on a
                    // connection: the phone then notes that the house may have
                    // it (not before: a house that couldn't be reached has
                    // nothing). The marker goes first, then the index.
                    let id = draft.clientID
                    let kept = self.container.awayKept
                    start = try await link.send(chatID: chatID, clientID: draft.clientID, text: draft.content,
                                                picture: picture, writing: { [weak self] in
                        kept.noteWriting(id)
                        kept.submit { $0.markWritten(id) }
                        Task { @MainActor in self?.noteWrittenAt(id) }
                    })
                    if !Task.isCancelled { self.awayWritten.remove(draft.clientID) }
                    self.awayStartedMs[draft.clientID] = nil
                    // The house has it: the kept copy goes.
                    self.forgetKept(draft.clientID)
                    break
                } catch {
                    guard self.stillHome(epoch), !Task.isCancelled else { return }
                    // Failed before writing anything (can't reach the house),
                    // or the house refused it: this try left nothing behind.
                    if AwayRetry.unreachable(error) {
                        if !writtenBefore { self.awayWritten.remove(draft.clientID) }
                    } else if error is AwayErr, !writtenBefore {
                        // The house's refusal speaks for this try only: an
                        // earlier try may still have written it (the house
                        // sends some refusals before it looks up the id).
                        self.awayWritten.remove(draft.clientID)
                    }
                    // The session itself was stopped (the app went to the
                    // background): not the house's word. A message inside its
                    // window waits for the next session, which sends it again
                    // under the same `client_id` (``useAway(_:)``).
                    if Self.sessionStopped(error), let began = self.awayStartedMs[draft.clientID],
                       Double(self.nowMs() - began) < AwayRetry.window * 1000 {
                        if !suspended {
                            self.transcript.suspendSend()
                            self.awayHead = (ordinal, draft)
                            self.awayReconnecting = true
                        }
                        self.endAwayStretch()
                        return
                    }
                    // The house's silence is reported once per waiting
                    // stretch: by the first try, not by every one.
                    if !suspended { self.awayAnswered?(error) }
                    if AwayRetry.unreachable(error), waited < AwayRetry.window {
                        if !suspended {
                            self.beginAwayStretch(link)
                            suspended = true
                            self.transcript.suspendSend()
                            self.awayHead = (ordinal, draft)
                            self.awayReconnecting = true
                        }
                        let seconds = AwayRetry.delay(afterAttempt: tries, jitter: self.awayJitter(),
                                                      remaining: AwayRetry.window - waited)
                        tries += 1
                        waited += seconds
                        // A trigger may end this wait early (``awayTrigger``);
                        // anything else that ends it ends the send's tries.
                        let ms = Int64((seconds * 1000).rounded())
                        let sleeper = Task { try await wait(ms) }
                        self.awayWake = sleeper
                        do {
                            try await withTaskCancellationHandler { try await sleeper.value } onCancel: { sleeper.cancel() }
                        } catch {
                            if Task.isCancelled || !(error is CancellationError) { return }
                        }
                        self.awayWake = nil
                        guard self.stillHome(epoch), !Task.isCancelled else { return }
                        continue
                    }
                    if suspended {
                        // The stretch is over: said once more, with how it ended.
                        self.awayAnswered?(error)
                        self.endAwayStretch()
                    }
                    self.awayStartedMs[draft.clientID] = nil
                    let err = error as? AwayErr
                    if err?.code == "not_found" {
                        // Saved for a new chat instead of being lost with this one.
                        self.moveUnsentToNewChat(including: draft)
                        self.endStream()
                        self.gone()
                        self.toast = AwayStrings.chatMoved
                        return
                    }
                    if suspended {
                        self.awayReconnecting = false
                        self.awayHead = nil
                    }
                    if err?.code == "ai_off" {
                        // The house answered: nothing is waiting.
                        self.forgetKept(draft.clientID)
                        self.awayAiOff = true
                        // The newest word, over an earlier read's `ai_off: false`.
                        self.threadAiOff = (true, self.threadAiOff?.notice)
                        if suspended { self.transcript.beginReply(after: ordinal) }
                        self.transcript.refusedReply(AwayStrings.line(for: err!))
                        self.endStream()
                        self.pumpAway(link)
                        return
                    }
                    let retryable = AwayStrings.retryable(error)
                    // Stopped as asked (DTOR_ERR_STOPPED): no reason to give,
                    // only the way to send it again.
                    let why = error as? AwayTransportError == .stopped ? "" : awayFailureLine(error, hadPicture: picture != nil)
                    // An earlier try (before this send's) may have written it.
                    let maybe = writtenBefore && self.awayWritten.contains(draft.clientID)
                    // A refusal that can never succeed: Delete only, kept so too.
                    if error is AwayErr, !retryable, !maybe { self.setKeptRetryable(draft.clientID, false) }
                    if suspended {
                        self.failWaitingItem(ordinal, draft, why, retryable: retryable,
                                             markedLine: error is AwayErr ? why : "")
                    } else if let failed = self.transcript.failSend(maybe ? (error is AwayErr ? why : "") : why, retryable: retryable || maybe,
                                                                    mayHaveBeenSent: maybe), retryable || maybe {
                        self.unsentAway[failed] = draft
                    }
                    // The house's retry_after: the send button waits it out.
                    if let wait = err?.retryAfter, wait > 0 { self.holdAwaySends(seconds: wait) }
                    if suspended, AwayRetry.unreachable(error) {
                        // The window is over: what was written behind it
                        // can't have reached the house either.
                        self.failQueuedAway(why)
                    }
                    self.endStream()
                    self.pumpAway(link)
                    return
                }
            }
            if suspended {
                self.endAwayStretch()
                self.awayReconnecting = false
                self.awayHead = nil
                guard self.stillHome(epoch), !Task.isCancelled else { return }
                self.transcript.beginReply(after: ordinal)
            }
            guard self.stillHome(epoch), !Task.isCancelled else { return }
            if let picture { self.awayPictures[start.messageID] = picture.jpeg }
            if chatID == nil {
                // The chat this send made, unless the person moved on.
                guard self.newChat, self.openThread == nil else { return }
                self.openThread = start.chatID
                self.newChat = false
                self.chatCreated(start.chatID, by: draft.clientID)
            } else if self.openThread != chatID {
                return
            }
            var ok = await self.consumeAway(start.events, epoch: epoch, hadPicture: picture != nil)
            guard self.stillHome(epoch) else { return }
            if let live = self.transcript.live, !Task.isCancelled, self.openThread == start.chatID,
               !ok || live.error == nil {
                // No `done` came: the house has the reply (or finished it).
                ok = await self.recoverAway(start.chatID, link: link, epoch: epoch, hadPicture: picture != nil)
                guard self.stillHome(epoch) else { return }
                if let live = self.transcript.live, live.content.isEmpty, live.error == nil {
                    self.transcript.failLive(AwayStrings.somethingWrong)
                }
            }
            self.endStream()
            if ok, !Task.isCancelled, self.openThread == start.chatID { self.loadMessages(start.chatID) }
            if !Task.isCancelled { self.pumpAway(link) }
        }
    }

    /// A message written while another waits for the house: on screen at
    /// once as "Sending…", sent only after the one ahead of it.
    private func enqueueAway(_ draft: AwayUnsent) {
        let ordinal = transcript.appendWaiting(content: draft.content, atISO: nowISO(),
                                               pictures: draft.picture == nil ? 0 : 1)
        awayOrdinalID[ordinal] = draft.clientID
        awayShown.insert(draft.clientID)
        awayQueue.append((ordinal, draft))
    }

    /// Send the next message that waited its turn.
    private func pumpAway(_ link: any ChatAwayLink) {
        // Not while the house's `retry_after` runs: the hold's end pumps.
        guard !sending, !awayWaiting, awayBox.link === link else { return }
        while !awayQueue.isEmpty {
            let next = awayQueue.removeFirst()
            var draft = next.draft
            // A new chat's first message has made the chat by now.
            draft.chatID = openThread ?? draft.chatID
            guard transcript.messages.contains(where: { $0.ordinal == next.ordinal && $0.waiting }) else { continue }
            sendAway(draft, link: link, existing: next.ordinal)
            return
        }
    }

    /// The queued messages fail with the one ahead of them.
    private func failQueuedAway(_ why: String) {
        let queued = awayQueue
        awayQueue = []
        for item in queued { failWaitingItem(item.ordinal, item.draft, why, retryable: true) }
    }

    /// A waiting message that ran out of time or was cut off: "Not sent",
    /// unless a try may have written it, which is said as it is
    /// (``AwayStrings/mayHaveBeenSent``). Either way it can be sent again.
    private func failWaitingItem(_ ordinal: Int, _ draft: AwayUnsent, _ line: String, retryable: Bool,
                                 markedLine: String = "") {
        if awayWritten.contains(draft.clientID) {
            transcript.failWaiting(ordinal, markedLine, retryable: true, mayHaveBeenSent: true)
            unsentAway[ordinal] = draft
        } else {
            transcript.failWaiting(ordinal, line, retryable: retryable)
            if retryable { unsentAway[ordinal] = draft }
        }
    }

    /// Our own stop of the session (not a failure to reach the house).
    private static func sessionStopped(_ error: any Error) -> Bool {
        (error as? AwayTransportError) == .stopped || (error as? AwayClosed) == .closedHere
    }

    private func beginAwayStretch(_ link: any ChatAwayLink) {
        guard !awayStretchOn else { return }
        awayStretchOn = true
        link.retryStretch(true)
    }

    private func endAwayStretch() {
        guard awayStretchOn else { return }
        awayStretchOn = false
        awayBox.link?.retryStretch(false)
    }

    /// Nothing keeps trying: whatever still waits is marked "Not sent"
    /// (with its way to send it again), as the chat closes, away chat goes
    /// off, or the person moves to another chat.
    private func dropAwayOutbox() {
        let all = (awayHead.map { [$0] } ?? []) + awayQueue
        awayHead = nil
        awayQueue = []
        awayReconnecting = false
        endAwayStretch()
        for item in all { failWaitingItem(item.ordinal, item.draft, AwayStrings.unreachable, retryable: true) }
    }

    /// The person takes back a message that is still waiting for the house:
    /// it is never sent, and no further try is made for it. False when it
    /// isn't waiting.
    @discardableResult
    public func deleteWaiting(_ message: ChatLiveMessage) -> Bool {
        let ordinal = message.ordinal
        if let i = awayQueue.firstIndex(where: { $0.ordinal == ordinal }) {
            let item = awayQueue.remove(at: i)
            // A retried message an earlier try may have written stays.
            if awayWritten.contains(item.draft.clientID) {
                failWaitingItem(ordinal, item.draft, "", retryable: true)
                return true
            }
            deleteKept(item.draft.clientID)
            return transcript.removeWaiting(ordinal)
        }
        guard let head = awayHead, head.ordinal == ordinal, let link = awayBox.link else { return false }
        stream?.cancel()
        stream = nil
        sending = false
        awayHead = nil
        awayReconnecting = false
        if awayWritten.contains(head.draft.clientID) {
            // A try is out, or was: it may have written the message, and
            // the house may keep it. Never say it was taken back: it stays,
            // marked, with the way to send it again under the same `client_id`.
            failWaitingItem(ordinal, head.draft, "", retryable: true)
        } else {
            // Nothing was written: it is simply not sent, and not kept.
            deleteKept(head.draft.clientID)
            transcript.removeWaiting(ordinal)
        }
        // Whatever waits behind it carries on in the same stretch.
        if awayQueue.isEmpty { endAwayStretch() }
        pumpAway(link)
        return true
    }

    private func resetAwayCards() {
        awayLookupCards = false
        awayCardAnswers = [:]
        awayCardLine = nil
    }

    /// The lookup card on a row away: answered here, or as the house sent it.
    public func awayLookupCard(_ message: ChatLiveMessage) -> ChatMoreLookupCard? {
        guard let id = message.id else { return nil }
        return awayCardAnswers[id] ?? message.stats?.lookupCard
    }

    /// Whether a lookup card's buttons are offered away: the house takes
    /// `chat.lookup`, the card is still pending, and a send could go now.
    public func awayLookupAnswerable(_ message: ChatLiveMessage) -> Bool {
        guard onAway, awayLookupCards, message.role == "assistant",
              let card = awayLookupCard(message), card.isPending else { return false }
        return canSend
    }

    /// Why a pending card's buttons aren't offered away, as Android's
    /// `lookupUnanswerable`: an older house answers them at home only; a
    /// chat this phone reads and doesn't write can't answer them. Nil when
    /// they work (or the card is answered).
    public func awayLookupUnanswerable(_ message: ChatLiveMessage) -> String? {
        guard onAway, message.stats?.hasLookupCard == true else { return nil }
        guard awayLookupCards else { return AwayStrings.lookupAtHome }
        guard awayLookupCard(message)?.isPending == true, !openWritable else { return nil }
        return AwayStrings.lookupReadOnly
    }

    /// The house's line about an answer to this card, if there is one.
    public func awayCardLine(for message: ChatLiveMessage) -> String? {
        guard let id = message.id, let line = awayCardLine, line.id == id else { return nil }
        return line.text
    }

    /// Answer a lookup card from away (`chat.lookup`, 1.6.0): the card shows
    /// the answer at once, the reply streams in as a send's does, and the
    /// chat is read again when it has landed. A refusal puts the card back
    /// as it was (except `already_answered`, where the chat is read again so
    /// the card shows the answer it got) and says why under it.
    @discardableResult
    public func decideAwayLookup(_ message: ChatLiveMessage, decision: String) -> Bool {
        guard let link = awayBox.link, let chatID = openThread, let id = message.id,
              AwayRequest.lookupDecisions.contains(decision), awayLookupAnswerable(message),
              let card = awayLookupCard(message) else { return false }
        awayCardAnswers[id] = card.answered(decision)
        awayCardLine = nil
        sending = true
        let epoch = houseEpoch
        stream = Task { @MainActor [weak self] in
            guard let self else { return }
            let start: AwaySendStart
            do {
                start = try await link.lookup(chatID: chatID, messageID: id, decision: decision)
            } catch {
                guard self.stillHome(epoch), self.openThread == chatID else { return }
                self.awayAnswered?(error)
                self.sending = false
                self.awayCardAnswers[id] = nil
                let err = error as? AwayErr
                switch err?.code {
                case "already_answered":
                    self.awayCardLine = (id, AwayStrings.lookupAlreadyAnswered)
                    self.loadMessages(chatID)
                case "not_found":
                    self.awayCardLine = (id, AwayStrings.lookupNotFound)
                case "ai_off":
                    self.awayAiOff = true
                    self.threadAiOff = (true, self.threadAiOff?.notice)
                    self.awayCardLine = (id, AwayStrings.line(for: err!))
                default:
                    if let wait = err?.retryAfter, wait > 0 { self.holdAwaySends(seconds: wait) }
                    self.awayCardLine = (id, awayFailureLine(error))
                }
                return
            }
            guard self.stillHome(epoch), !Task.isCancelled, self.openThread == chatID,
                  self.transcript.beginResume() else {
                if self.stillHome(epoch) { self.sending = false }
                return
            }
            let ok = await self.consumeAway(start.events, epoch: epoch, hadPicture: false)
            guard self.stillHome(epoch) else { return }
            self.endStream()
            if ok, !Task.isCancelled, self.openThread == chatID { self.loadMessages(chatID) }
        }
        return true
    }

    /// Hold sends for `seconds` (the house's `retry_after`).
    private func holdAwaySends(seconds: Int) {
        // Clamped again here: the product below traps on a huge Int.
        let seconds = min(max(seconds, 0), HouseSeconds.ceiling)
        awayWaiting = true
        awayHold?.cancel()
        let wait = self.wait
        awayHold = Task { @MainActor [weak self] in
            try? await wait(Int64(seconds) * 1000)
            guard !Task.isCancelled else { return }
            guard let self else { return }
            self.awayWaiting = false
            // What was written behind a refused message goes now.
            if let link = self.awayBox.link { self.pumpAway(link) }
        }
    }

    /// "Not sent. Tap to retry": the same message again, with the same
    /// `client_id` (§8 item 3), so a send the house stored before the
    /// connection dropped is answered once and not stored twice.
    @discardableResult
    public func retryUnsent(_ message: ChatLiveMessage) -> Bool {
        guard let link = awayBox.link, canSend, let draft = unsentAway[message.ordinal] else { return false }
        // Wiped, or the house's identity replaced, since this opened: nothing is sent.
        guard !outboxStale() else {
            toast = AwayStrings.notSavedNotSent
            closeChat()
            return false
        }
        guard transcript.takeUnsent(message.ordinal) != nil else { return false }
        unsentAway[message.ordinal] = nil
        awayOrdinalID[message.ordinal] = nil
        // The same message again, under its own client id (kept again, so a
        // copy that couldn't be saved before has another try).
        keepAtTap(draft, isNew: false)
        if awayReconnecting { enqueueAway(draft) } else { sendAway(draft, link: link) }
        return true
    }

    /// Apply a reply's events; false when the connection failed under it
    /// (said where the reply is).
    @discardableResult
    private func consumeAway(_ events: AsyncThrowingStream<ServerEvent, Error>, epoch: Int, hadPicture: Bool) async -> Bool {
        do {
            for try await event in events {
                guard !Task.isCancelled, stillHome(epoch) else { break }
                react(to: transcript.apply(event))
            }
            // A stream of a house the phone has left ends too: it says nothing.
            guard stillHome(epoch) else { return false }
            awayAnswered?(nil)
            return true
        } catch {
            guard stillHome(epoch) else { return false }
            awayAnswered?(error)
            awayReplyDropped = true
            transcript.failLive(awayFailureLine(error, hadPicture: hadPicture))
            return false
        }
    }
}

// MARK: - the away outbox on the phone

extension ChatModel {

    /// A conversation opened (a chat, or a new one): what was true of the
    /// house is read now, before anything is restored, and what the phone
    /// kept for this chat is shown.
    fileprivate func beginOutboxConversation() {
        awayShown = []
        awayDeletedHere = []
        awayOrdinalID = [:]
        awayNotes = [:]
        unsentAway = [:]
        let house = server
        let store = container.awayKept
        outboxSeen = house.isEmpty ? nil : (house, store.wipes(house), store.identityOf(house))
        // The key for the written-ahead copy is made on the queue, not on a tap.
        store.submit { $0.prepareWriteAhead() }
        if awayBox.link != nil { restoreKept() }
    }

    /// The conversation closed or the house changed: nothing of it is kept in
    /// memory (what the phone keeps is the store's).
    fileprivate func endOutboxConversation() {
        awayShown = []
        awayDeletedHere = []
        awayOrdinalID = [:]
        awayNotes = [:]
        awayKeepJobs = [:]
        unsentAway = [:]
        outboxSeen = nil
    }

    /// Wiped, or the house's pinned identity replaced, since this conversation
    /// opened. Never blocks.
    fileprivate func outboxStale() -> Bool {
        guard let seen = outboxSeen else { return false }
        let store = container.awayKept
        return store.wipes(seen.house) != seen.wipes || (seen.pin != nil && store.identityOf(seen.house) != seen.pin)
    }

    /// A wipe happened (any house): an open conversation that it touched goes
    /// back to the list, built anew, and keeps nothing.
    fileprivate func outboxWiped() {
        refreshUnsentChats()
        guard conversationOpen, outboxStale() else { return }
        closeChat()
    }

    /// Save a message the person just sent (or sends again) on the phone,
    /// on the store's queue: the words first on their own small queue (so a
    /// kill right after the tap keeps them), then the index. Never refused
    /// for a full phone by throwing old messages out.
    fileprivate func keepAtTap(_ draft: AwayUnsent, isNew: Bool) {
        let house = server
        let store = container.awayKept
        let wipesSeen = outboxSeen?.wipes ?? store.wipes(house)
        let record = KeptMessage(
            house: house, clientId: draft.clientID, text: draft.content, queuedAt: nowMs(),
            chatId: draft.chatID, chatTitle: draft.chatTitle, writtenAt: draft.writtenAt ?? awayWrittenAt[draft.clientID]
        )
        let jpeg = draft.picture?.jpeg
        let hadPicture = jpeg != nil
        if isNew {
            store.submitAhead { $0.writeAhead(record, hadPicture: hadPicture, wipesSeen: wipesSeen) }
        }
        awayKeepJobs[draft.clientID] = store.submit { $0.keep(record, jpeg: jpeg, wipesSeen: wipesSeen) }
    }

    /// What the save of a message came to, before its first try. False when
    /// it must not be sent (the house was wiped since this opened): the
    /// message is dropped from the screen and that is said.
    fileprivate func saveAllowsSend(_ saved: AwayKeepResult, draft: AwayUnsent, hadPicture: Bool) -> Bool {
        switch saved {
        case .wiped:
            if let gone = transcript.abandonSend() { awayOrdinalID[gone] = nil }
            awayShown.remove(draft.clientID)
            sending = false
            toast = AwayStrings.notSavedNotSent
            closeChat()
            return false
        case .failed, .full:
            awayNotes[draft.clientID] = AwayStrings.notKept
        case .kept(let pictureKept):
            awayNotes[draft.clientID] = hadPicture && !pictureKept ? AwayStrings.pictureNotSaved : nil
        }
        return true
    }

    /// A try wrote `id` to a connection: it may be there now (the headline
    /// past 23 hours reads this).
    fileprivate func noteWrittenAt(_ id: String) {
        if awayWrittenAt[id] == nil { awayWrittenAt[id] = nowMs() }
    }

    /// The house has it: the kept copy goes (written again on the next read
    /// if that can't be done now).
    fileprivate func forgetKept(_ id: String) {
        awayNotes[id] = nil
        awayWrittenAt[id] = nil
        awayKeepJobs[id] = nil
        // The house has it: the marker first (readable after first unlock),
        // so a delete that can't be written, then a kill, doesn't bring back
        // a message that was delivered ("may have been sent" -> sent twice).
        container.awayKept.submit {
            $0.markDeleted(id)
            $0.remove(clientId: id)
        }
    }

    /// The person deleted it: the empty marker is made at once (so a kill
    /// can't bring it back), the removal follows on the queue, and a delete
    /// that couldn't be saved is said.
    fileprivate func deleteKept(_ id: String) {
        awayDeletedHere.insert(id)
        awayNotes[id] = nil
        awayWrittenAt[id] = nil
        awayKeepJobs[id] = nil
        let store = container.awayKept
        store.submitAhead { $0.markDeleted(id) }
        let removing = store.submit { $0.remove(clientId: id) }
        Task { @MainActor [weak self] in
            if await !removing.value { self?.toast = AwayStrings.deleteNotSaved }
        }
    }

    fileprivate func setKeptRetryable(_ id: String, _ on: Bool) {
        container.awayKept.submit { $0.setRetryable(id, on) }
    }

    /// This chat is gone at the house: what waits for it (this message, what
    /// is on screen unsent, what is queued) waits for a new chat instead.
    fileprivate func moveUnsentToNewChat(including draft: AwayUnsent) {
        var ids = Set<String>([draft.clientID])
        ids.formUnion(unsentAway.values.map(\.clientID))
        ids.formUnion(awayQueue.map(\.draft.clientID))
        let moving = ids
        container.awayKept.submit { $0.move(moving, to: nil) }
    }

    /// A new chat got its id from `creator`: the other messages typed in this
    /// conversation are its now; what was restored "for a new chat" leaves the
    /// screen and waits under a new chat again.
    fileprivate func chatCreated(_ id: Int64, by creator: String) {
        let others = unsentAway.filter { $0.value.forNewChat && $0.value.clientID != creator }
        for (ordinal, draft) in others {
            transcript.removeUnsent(ordinal)
            unsentAway[ordinal] = nil
            awayOrdinalID[ordinal] = nil
            awayShown.remove(draft.clientID)
        }
        if !others.isEmpty { toast = AwayStrings.othersKeptForNew }
        var ids = Set(awayQueue.map(\.draft.clientID))
        ids.formUnion(unsentAway.values.filter { !$0.forNewChat }.map(\.clientID))
        ids.insert(creator)
        let moving = ids
        container.awayKept.submit { $0.move(moving, to: id) }
    }

    // MARK: restoring

    /// Show what the phone kept for the open chat, as "Not sent" (or "May have
    /// been sent"). ONLY shown: nothing goes to the outbox, nothing is sent
    /// until the person taps. Read on the store's queue; a read that lands
    /// after a wipe, a close or a delete shows nothing of it.
    fileprivate func restoreKept() {
        guard conversationOpen, awayBox.link != nil, !outboxStale() else { return }
        let house = server
        let chat = openThread
        let epoch = houseEpoch
        let job = container.awayKept.submit { $0.forChatWithPictures(house, chat) }
        Task { @MainActor [weak self] in
            let records = await job.value
            guard let self, self.stillHome(epoch), self.conversationOpen, self.openThread == chat,
                  self.awayBox.link != nil, !self.outboxStale() else { return }
            self.showKept(records, newChat: chat == nil)
        }
    }

    private func showKept(_ records: [(KeptMessage, Data?)], newChat: Bool) {
        for (m, jpeg) in records where !awayShown.contains(m.clientId) && !awayDeletedHere.contains(m.clientId) {
            let picture = jpeg.map { AwayPicture(jpeg: $0, sha256: AwayPicture.hex($0), width: 0, height: 0) }
            let lost = (m.picture || m.pictureDropped) && picture == nil
            let empty = Self.isBlankText(m.text) && picture == nil
            let line: String
            if empty { line = AwayStrings.pictureLost }
            else if !m.retryable { line = AwayStrings.cantSendAsIs }
            else if lost { line = AwayStrings.pictureNotKept }
            else { line = "" }
            let retryable = m.retryable && !empty
            let written = m.writtenAt != nil
            let ordinal = transcript.appendUnsent(
                content: m.text, atISO: Self.iso(m.queuedAt), pictures: picture == nil ? 0 : 1, line: line,
                retryable: retryable, mayHaveBeenSent: written
            )
            let draft = AwayUnsent(clientID: m.clientId, content: m.text, picture: picture, chatID: m.chatId,
                                   forNewChat: newChat, chatTitle: m.chatTitle, writtenAt: m.writtenAt)
            // Shown for a tap; a restored message that may have been written
            // keeps its mark, so it is never said to be taken back.
            unsentAway[ordinal] = draft
            awayOrdinalID[ordinal] = m.clientId
            awayShown.insert(m.clientId)
            if let at = m.writtenAt {
                awayWritten.insert(m.clientId)
                awayWrittenAt[m.clientId] = at
            }
        }
    }

    private static func isBlankText(_ s: String) -> Bool { s.allSatisfy(\.isWhitespace) }

    private static func iso(_ ms: Int64) -> String {
        ISO8601DateFormatter().string(from: Date(timeIntervalSince1970: Double(ms) / 1000))
    }

    // MARK: what the screens ask

    /// The headline under a message that didn't go: "Not sent", "May have
    /// been sent. Tap to retry", or, past the house's 24-hour memory of
    /// client ids, "May already be in the chat. Check before sending it again".
    public func unsentHeadline(_ message: ChatLiveMessage) -> String {
        let written = awayOrdinalID[message.ordinal].flatMap { awayWrittenAt[$0] }
        return AwayUnsentRules.headline(mayHaveBeenSent: message.mayHaveBeenSent, writtenAt: written, now: nowMs())
    }

    /// The line about the saved copy under this message, if there is one.
    public func awayNote(for message: ChatLiveMessage) -> String? {
        awayOrdinalID[message.ordinal].flatMap { awayNotes[$0] }
    }

    /// The not-sent messages a tap on "Send all" would send, oldest first:
    /// retryable, not "may already be in the chat", and, in a chat that
    /// exists, not what was written for a new one.
    private func sendableUnsent() -> [(ordinal: Int, draft: AwayUnsent)] {
        let now = nowMs()
        return transcript.messages.compactMap { m -> (Int, AwayUnsent)? in
            guard m.notSent != nil, m.notSentRetryable, let draft = unsentAway[m.ordinal] else { return nil }
            if openThread != nil, draft.forNewChat { return nil }
            let headline = AwayUnsentRules.headline(
                mayHaveBeenSent: m.mayHaveBeenSent, writtenAt: awayWrittenAt[draft.clientID], now: now)
            return headline == AwayStrings.mayBeThere ? nil : (m.ordinal, draft)
        }
    }

    /// How many messages "Send all" would send (it is offered from two).
    public var sendAllCount: Int { onAway ? sendableUnsent().count : 0 }

    /// "Send all (n)": every sendable message, oldest first, each with its
    /// own client id; one goes now and the rest wait their turn behind it.
    @discardableResult
    public func sendAll() -> Bool {
        guard let link = awayBox.link, canSend else { return false }
        guard !outboxStale() else {
            toast = AwayStrings.notSavedNotSent
            closeChat()
            return false
        }
        let all = sendableUnsent()
        guard !all.isEmpty else { return false }
        // All are taken off the screen first (a send's pending reply would
        // stop the next from being taken), then they go in order.
        var drafts: [AwayUnsent] = []
        for item in all where transcript.takeUnsent(item.ordinal) != nil {
            unsentAway[item.ordinal] = nil
            awayOrdinalID[item.ordinal] = nil
            keepAtTap(item.draft, isNew: false)
            drafts.append(item.draft)
        }
        for (i, draft) in drafts.enumerated() {
            if i == 0 && !awayReconnecting { sendAway(draft, link: link) } else { enqueueAway(draft) }
        }
        return true
    }

    /// Delete a message that was not sent (the screen has asked first). It is
    /// removed from the phone; if that can't be saved, that is said.
    @discardableResult
    public func deleteUnsent(_ message: ChatLiveMessage) -> Bool {
        guard let draft = unsentAway[message.ordinal], transcript.removeUnsent(message.ordinal) else { return false }
        unsentAway[message.ordinal] = nil
        awayOrdinalID[message.ordinal] = nil
        awayShown.remove(draft.clientID)
        deleteKept(draft.clientID)
        return true
    }

    /// Open one of the list's "not sent" lines: its chat, or a new chat.
    public func openUnsent(_ chat: AwayUnsentChat) {
        if let id = chat.chatID { open(thread: id, title: chat.title) } else { startNewChat() }
    }

    /// Read what the phone keeps for this house, for the list's lines.
    func refreshUnsentChats() {
        let house = server
        guard !house.isEmpty, !sharedScreenNow() else {
            if !unsentChats.isEmpty { unsentChats = [] }
            return
        }
        let epoch = houseEpoch
        let job = container.awayKept.submit { $0.forHouse(house) }
        Task { @MainActor [weak self] in
            let kept = await job.value
            guard let self, self.stillHome(epoch), self.server == house else { return }
            let next = AwayUnsentChat.chats(of: kept, newChatTitle: ChatStrings.newChat)
            if next != self.unsentChats { self.unsentChats = next }
        }
    }
}

/// How a press of "Try now" ended.
public enum AwayTryResult: Equatable, Sendable {
    /// The house answered.
    case reached
    /// A try was made and the house didn't answer.
    case notReached
    /// There was nothing to try (no link): no try happened, so nothing says one did.
    case notTried
}
