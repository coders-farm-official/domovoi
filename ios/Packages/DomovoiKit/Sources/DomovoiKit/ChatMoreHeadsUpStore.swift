import Foundation
import Synchronization

/// This phone's heads-up switch and the kinds it has silenced.
///
/// `HeadsUpPrefs` (`assistant/docs/HeadsUpStore.kt`), as a send and a pick
/// carry it (`headsUpBody`, `ChatDocsApi.kt:105`).
public struct ChatMoreHeadsUpPrefs: Equatable, Sendable, Codable {
    /// Heads-ups off altogether.
    public var off: Bool
    /// The kinds silenced on this phone (`rewrite`, `scanned`, …).
    public var skip: Set<String>

    public init(off: Bool = false, skip: Set<String> = []) {
        self.off = off
        self.skip = skip
    }

    enum CodingKeys: String, CodingKey { case off, skip }

    public init(from decoder: any Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        off = try values.decodeIfPresent(Bool.self, forKey: .off) ?? false
        skip = try values.decodeIfPresent(Set<String>.self, forKey: .skip) ?? []
    }
}

/// Where that switch rests between launches.
///
/// **There is one answer on this phone, and Settings owns it.** Settings →
/// Chat's switch and "warn again" list write ``AiSettingsHeadsUpBook``; this
/// store is the chat's window onto that same book, so a switch flipped in
/// Settings is what the next message and the next pick carry. (Until
/// 2026-12-28 this kept its own copy under its own key, so the switch changed
/// nothing the chat sent: the owner's phone test.) Android has the same one
/// `HeadsUpStore` for both (`AppContainer.kt:912`).
///
/// **There is no route that stores it.** `HeadsUpBody`
/// (`chat_documents.py:567`) rides on a send or a pick and the server keeps
/// nothing, so this is the device's own preference.
///
/// Nothing is cached here: every read goes to the book, so Settings and any
/// number of chat models always agree.
public final class ChatMoreHeadsUpStore: Sendable {

    private let book: AiSettingsHeadsUpBook

    /// The phone's one book by default; tests hand their own.
    ///
    /// `legacy` is where this store used to keep its own copy
    /// (``UserDefaultsSavedState/chatHeadsUpKey``). The kinds silenced there
    /// are merged into the book once, and the old key is deleted, so a kind a
    /// person silenced on a card before this change stays silenced.
    public init(
        book: AiSettingsHeadsUpBook = .shared,
        legacy: (any SavedState)? = UserDefaultsSavedState(key: UserDefaultsSavedState.chatHeadsUpKey)
    ) {
        self.book = book
        if let legacy { Self.migrate(from: legacy, into: book) }
    }

    /// Only kinds the book knows are kept (``AiSettingsHeadsUpKinds/kinds``,
    /// the same eight Android keeps: `HeadsUpStore.kt:29`; a newer server's
    /// kind outside them is dropped on both phones, on purpose). The old
    /// `off` was never drawn anywhere, so it is not carried over. The
    /// `legacy` state must really delete on ``SavedState/remove()`` (the
    /// protocol's default does nothing): otherwise the merge would run again
    /// on every launch and undo a "warn again" made in Settings.
    private static func migrate(from legacy: any SavedState, into book: AiSettingsHeadsUpBook) {
        guard let blob = legacy.read() else { return }
        if let old = try? JSONDecoder().decode(ChatMoreHeadsUpPrefs.self, from: blob) {
            for kind in old.skip where AiSettingsHeadsUpKinds.kinds.contains(kind) {
                book.neverWarn(kind)
            }
        }
        legacy.remove()
    }

    /// A book of its own over `place`: for tests, which must not share the
    /// process's one.
    public convenience init(place: any SavedState) {
        self.init(book: AiSettingsHeadsUpBook(place: place), legacy: nil)
    }

    public var prefs: ChatMoreHeadsUpPrefs {
        let now = book.prefs
        return ChatMoreHeadsUpPrefs(off: now.off, skip: now.skip)
    }

    /// Whether this phone has silenced `kind` — which is what the card draws
    /// in place of its "never again" button (`ChatDocsUi.kt:414`).
    public func silenced(_ kind: String) -> Bool {
        let now = book.prefs
        return now.off || now.skip.contains(kind)
    }

    /// "don't warn me about this again": the kind goes into `skip`, and the
    /// **next** send or pick carries it (`ChatDocsApi.kt:105`).
    @discardableResult
    public func silence(_ kind: String) -> ChatMoreHeadsUpPrefs {
        guard !kind.isEmpty else { return prefs }
        let next = book.neverWarn(kind)
        return ChatMoreHeadsUpPrefs(off: next.off, skip: next.skip)
    }

    /// Heads-ups off, or back on, altogether (Settings → Chat).
    @discardableResult
    public func setOff(_ off: Bool) -> ChatMoreHeadsUpPrefs {
        let next = book.setOff(off)
        return ChatMoreHeadsUpPrefs(off: next.off, skip: next.skip)
    }
}

/// The version of each draft this phone has already looked at, which is what
/// decides whether the canvas opens with its changes on (`DraftSeen`,
/// `DraftUi.kt:168`).
///
/// Keyed as Android keys it — `server:<address>#<id>` (`ServerDrafts.kt:47`) —
/// so two houses with a draft 7 apiece never share a mark.
public final class ChatMoreDraftSeenStore: @unchecked Sendable {

    private struct Saved: Codable, Sendable {
        var seen: [String: Int] = [:]

        enum CodingKeys: String, CodingKey { case seen }

        init(seen: [String: Int] = [:]) { self.seen = seen }

        init(from decoder: any Decoder) throws {
            let values = try decoder.container(keyedBy: CodingKeys.self)
            seen = try values.decodeIfPresent([String: Int].self, forKey: .seen) ?? [:]
        }
    }

    private let state: Mutex<[String: Int]>
    private let place: any SavedState

    public init(place: any SavedState = UserDefaultsSavedState(key: UserDefaultsSavedState.chatDraftSeenKey)) {
        self.place = place
        var loaded: [String: Int] = [:]
        if let blob = place.read(), let saved = try? JSONDecoder().decode(Saved.self, from: blob) {
            loaded = saved.seen
        }
        state = Mutex(loaded)
    }

    /// The draft's key, as Android spells it (`ServerDrafts.kt:47`).
    public static func key(server: String, draft: Int64) -> String {
        "server:\(server)#\(draft)"
    }

    public func seen(_ key: String) -> Int { state.withLock { $0[key] ?? 0 } }

    /// Mark a version looked at. Never goes backwards, as `DraftSeen.mark`
    /// does not (`DraftUi.kt:171`).
    public func mark(_ key: String, _ version: Int) {
        let next = state.withLock { seen -> [String: Int]? in
            guard version > (seen[key] ?? 0) else { return nil }
            seen[key] = version
            return seen
        }
        guard let next, let blob = try? JSONEncoder().encode(Saved(seen: next)) else { return }
        place.write(blob)
    }
}

extension UserDefaultsSavedState {

    /// This phone's heads-up switch (``ChatMoreHeadsUpStore``).
    ///
    /// A key of its own under the same prefix, for the reason
    /// ``UserDefaultsSavedState/chatPinsKey`` gives: silencing a heads-up kind
    /// has nothing to do with the server, the trust or the pins, and one write
    /// that carried all four is how a half-applied write comes to trust a
    /// server there is no row for.
    public static let chatHeadsUpKey = "domovoi.chat.headsup"

    /// Which draft version this phone has seen (``ChatMoreDraftSeenStore``).
    public static let chatDraftSeenKey = "domovoi.chat.draftseen"
}
