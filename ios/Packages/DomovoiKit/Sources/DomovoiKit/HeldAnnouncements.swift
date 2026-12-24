import Foundation
import Observation

/// What became of an announcement that waited for a room's call.
///
/// The announce answer's `held` maps each room whose speaker was on a call to a
/// `ref`. The house says the line when the call ends, within 30 minutes, or
/// drops it; this watches each ref at `GET /api/satellites/announcements/held`
/// and shows the sentence the **server** wrote when a line was never said.
/// The same behaviour as the dashboard's `watchHeldAnnouncements`
/// (`web/static/components.jsx`, `HeldAnnouncementNotices`).
///
/// The rules, each pinned in `HeldAnnouncementsTests`:
/// - A ref is polled only while it is `waiting`; any other state drops it.
/// - `not_said` raises a notice with the server's `notice` text **verbatim**.
///   The app never writes that sentence. A notice stays until dismissed.
/// - Polling is bounded: every ``pollMs`` (backing off on errors), and a ref
///   is given up on ``giveUpMs`` after it was kept (the hold is 30 minutes).
/// - Backgrounding pauses the polling and keeps the refs; coming back asks at
///   once. A change of house, person or sign-in drops every ref and notice
///   (``PersonScope``), because the answer is about somebody else's send.
/// - Each ref is kept with the person who sent it. A launch asks nothing until
///   it knows who the phone is, then drops every ref kept for someone else (or
///   for no one), so a shared phone never shows another person's notice.
/// - Refs are kept on the phone for a day (``keepMs``), as the dashboard keeps
///   them in the browser, so a notice still shows after the app was quit.
///   What is written is `{ref, room, server, keptAt}` per ref and never the
///   words of an announcement: a ref is opaque. It lives in `UserDefaults`
///   under ``key``, the app's established place for small non-secret state
///   (``SavedState``, as ``WhoSnoozeBook`` does). A ref is dropped from disk
///   once its state is final, so a notice dismissed does not come back, and
///   every house, person or sign-in change wipes the disk copy as well.
@MainActor
@Observable
public final class HeldAnnouncements {

    /// A line the house did not say, with its words as the server wrote them.
    public struct Notice: Identifiable, Equatable, Sendable {
        public let id: String
        public let room: String?
        public let text: String
    }

    /// Between reads while any ref waits. The dashboard's is 15 s.
    nonisolated public static let pollMs: Int64 = 20_000
    /// The longest wait after repeated errors.
    nonisolated public static let backoffMaxMs: Int64 = 120_000
    /// A ref is given up on this long after it was kept: the hold lasts 30
    /// minutes, and one last read after that finds the outcome.
    nonisolated public static let giveUpMs: Int64 = 35 * 60 * 1000
    /// A kept ref is dropped, unread, once it is this old: the server answers
    /// `unknown` after a day anyway.
    nonisolated public static let keepMs: Int64 = 24 * 60 * 60 * 1000
    /// Where the refs are kept (``SavedState``), in `UserDefaults`.
    nonisolated public static let key = "domovoi.held-announcements"
    /// The server reads at most this many refs in one request.
    nonisolated public static let maxRefsPerRequest = 50

    public private(set) var notices: [Notice] = []

    struct Entry: Equatable, Codable {
        let ref: String
        let room: String
        /// ``ServerCredentials/normalize(_:)``d.
        let server: String
        let keptAt: Int64
        /// Whose send it was (``PersonIdentity/personID``). nil: nobody was
        /// signed in as a person, and such a ref is dropped when a launch
        /// learns who the phone is.
        let person: Int?
    }

    /// The refs still being watched.
    @ObservationIgnored private(set) var entries: [Entry] = []
    /// Reads that have finished, for a test.
    @ObservationIgnored public private(set) var reads = 0
    @ObservationIgnored private(set) var failures = 0
    @ObservationIgnored private(set) var paused = false
    @ObservationIgnored private var loop: Task<Void, Never>?
    @ObservationIgnored private var generation = 0
    @ObservationIgnored private var joinedScope = false
    @ObservationIgnored private var lastIdentity: PersonIdentity = .nobody
    /// Refs were read back from disk before the phone knew who it is: nothing
    /// is asked until ``keepOnly(person:)`` has dropped the other people's.
    @ObservationIgnored private var awaitingIdentity = false

    private let fetch: @Sendable ([String]) async throws -> HeldAnnouncementsAnswer
    private let server: @Sendable () -> String
    private let now: @Sendable () -> Int64
    private let sleep: @Sendable (Int64) async throws -> Void
    private let scope: PersonScope
    @ObservationIgnored private var place: (any SavedState)?

    nonisolated public init(
        client: DomovoiClient,
        server: @escaping @Sendable () -> String,
        scope: PersonScope,
        now: @escaping @Sendable () -> Int64 = { Int64(Date().timeIntervalSince1970 * 1000) },
        sleep: @escaping @Sendable (Int64) async throws -> Void = { try await Task.sleep(for: .milliseconds($0)) }
    ) {
        self.fetch = { refs in
            try await client.get(HeldAnnouncementsApi.path(refs), as: HeldAnnouncementsAnswer.self)
        }
        self.server = server
        self.scope = scope
        self.now = now
        self.sleep = sleep
    }

    /// For a test: a read that is a closure.
    nonisolated public init(
        fetch: @escaping @Sendable ([String]) async throws -> HeldAnnouncementsAnswer,
        server: @escaping @Sendable () -> String,
        scope: PersonScope,
        now: @escaping @Sendable () -> Int64,
        sleep: @escaping @Sendable (Int64) async throws -> Void
    ) {
        self.fetch = fetch
        self.server = server
        self.scope = scope
        self.now = now
        self.sleep = sleep
    }

    // MARK: - keeping refs

    /// Keep the refs an announce answer gave in `held` (room → ref). Nothing
    /// to keep (`held` absent or empty) changes nothing.
    public func track(_ held: [String: String]) {
        guard held.values.contains(where: { !$0.isEmpty }) else { return }
        joinScope()
        let house = ServerCredentials.normalize(server())
        let at = now()
        for (room, ref) in held.sorted(by: { $0.value < $1.value }) where !ref.isEmpty
            && !entries.contains(where: { $0.ref == ref }) {
            entries.append(Entry(ref: ref, room: room, server: house, keptAt: at,
                                 person: scope.current.personID))
        }
        if entries.count > Self.maxRefsPerRequest {
            entries.removeFirst(entries.count - Self.maxRefsPerRequest)
        }
        save()
        startLoop(immediately: false)
    }

    /// Keep refs in `place` from now on, and read back what an earlier launch
    /// kept. Anything a day old, or kept under another house, is dropped
    /// without a read; what is left is asked about at once, so a notice that
    /// came due while the app was quit still shows (the last read happens even
    /// past ``giveUpMs``).
    public func keep(in place: any SavedState) {
        self.place = place
        joinScope()
        let house = ServerCredentials.normalize(server())
        let t = now()
        let kept = place.read().flatMap { try? JSONDecoder().decode([Entry].self, from: $0) } ?? []
        let fresh = kept.filter { $0.server == house && t - $0.keptAt < Self.keepMs }
        for entry in fresh where !entries.contains(where: { $0.ref == entry.ref }) { entries.append(entry) }
        if entries.count > Self.maxRefsPerRequest {
            entries.removeFirst(entries.count - Self.maxRefsPerRequest)
        }
        if fresh.count != kept.count || !entries.isEmpty { save() }
        if scope.current == .nobody {
            // Who this phone is is not known yet: ask nothing until it is, so
            // a person switched while the app was quit never has their
            // predecessor's refs read, let alone shown.
            awaitingIdentity = true
        } else {
            keepOnly(person: scope.current.personID)
        }
    }

    /// The phone has learned who it is: refs kept for anyone else, or for no
    /// one, go (memory and disk), and what is left is asked about at once.
    private func keepOnly(person: Int?) {
        awaitingIdentity = false
        let before = entries.count
        entries.removeAll { $0.person == nil || $0.person != person }
        if entries.count != before { save() }
        startLoop(immediately: true)
    }

    private func joinScope() {
        guard !joinedScope else { return }
        joinedScope = true
        lastIdentity = scope.current
        scope.observe(self, on: .person) { held in
            // The first identity a launch learns (from "nobody") is the phone
            // finding out who it already was, not a change: the refs it kept
            // survive that, and only a real move wipes them.
            let before = held.lastIdentity
            held.lastIdentity = held.scope.current
            if before == .nobody {
                held.keepOnly(person: held.scope.current.personID)
                return
            }
            held.dropEverything()
        }
    }

    private func save() {
        guard let place else { return }
        place.write((try? JSONEncoder().encode(entries)) ?? Data("[]".utf8))
    }

    public func dismiss(_ id: String) {
        notices.removeAll { $0.id == id }
    }

    // MARK: - the app's own state

    /// The app left the screen: stop asking, keep the refs.
    public func pause() {
        paused = true
        stopLoop()
    }

    /// The app is back: ask at once if anything still waits.
    public func resume() {
        guard paused else { return }
        paused = false
        startLoop(immediately: true)
    }

    /// A different house, person or sign-in: nothing kept is about this one.
    public func dropEverything() {
        stopLoop()
        entries = []
        notices = []
        failures = 0
        save()
    }

    // MARK: - the loop

    private func stopLoop() {
        generation += 1
        loop?.cancel()
        loop = nil
    }

    private func startLoop(immediately: Bool) {
        guard loop == nil, !paused, !awaitingIdentity, !entries.isEmpty else { return }
        let mine = generation
        loop = Task { @MainActor [weak self] in
            var first = immediately
            while let self, !Task.isCancelled, self.generation == mine, !self.entries.isEmpty {
                if !first {
                    let wait = self.nextWaitMs()
                    do { try await self.sleep(wait) } catch { return }
                }
                first = false
                guard !Task.isCancelled, self.generation == mine else { return }
                await self.readOnce(mine)
            }
            guard let self, self.generation == mine else { return }
            self.loop = nil
        }
    }

    /// The wait before the next read: ``pollMs``, doubled for each failure in a
    /// row up to ``backoffMaxMs``.
    func nextWaitMs() -> Int64 {
        guard failures > 0 else { return Self.pollMs }
        let shifted = Self.pollMs << Int64(min(failures, 10))
        return min(shifted, Self.backoffMaxMs)
    }

    /// One read of every kept ref. Public for a test that drives it by hand.
    func readOnce(_ mine: Int) async {
        let house = server()
        // Refs kept under another house are not this house's to ask about.
        let before = entries.count
        entries.removeAll { $0.server != ServerCredentials.normalize(house) }
        if entries.count != before { save() }
        let asked = entries
        guard !asked.isEmpty else { return }
        let refs = asked.map(\.ref)
        var ended: [HeldAnnouncementItem] = []
        do {
            for start in stride(from: 0, to: refs.count, by: Self.maxRefsPerRequest) {
                let chunk = Array(refs[start..<min(start + Self.maxRefsPerRequest, refs.count)])
                ended += try await fetch(chunk).announcements
            }
        } catch {
            // Unreachable or signed out: asked again, later.
            guard generation == mine else { return }
            failures += 1
            dropExpired()
            return
        }
        // The house, person or app state moved during the await: the answer
        // is not this loop's any more.
        guard generation == mine else { return }
        failures = 0
        reads += 1
        for item in ended where item.state != "waiting" {
            entries.removeAll { $0.ref == item.ref }
            if item.state == "not_said", let text = item.notice, !text.isEmpty,
               !notices.contains(where: { $0.id == item.ref }) {
                notices.append(Notice(id: item.ref, room: item.roomID, text: text))
            }
        }
        dropExpired()
        save()
    }

    private func dropExpired() {
        let t = now()
        let before = entries.count
        entries.removeAll { $0.keptAt + Self.giveUpMs <= t }
        if entries.count != before { save() }
    }
}

/// The words on the held-announcement notice that are the app's own (the
/// notice text itself is the server's, shown as it came).
public enum HeldAnnouncementStrings {
    /// The notice's visible button: `HELD_NOTICE_DISMISS = "dismiss"`
    /// (`android/app/src/main/java/com/domovoi/app/ui/shell/HeldAnnouncementNotice.kt:19`,
    /// on `wf/batch-162-android`).
    public static let dismiss = "dismiss"
}

/// `GET /api/satellites/announcements/held?ref=…` (the dashboard route for core's
/// `GET /v1/admin/announce/held`), `ref` repeated, at most 50.
public enum HeldAnnouncementsApi {
    public static func path(_ refs: [String]) -> String {
        let unreserved = CharacterSet(
            charactersIn: "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~"
        )
        let query = refs.map {
            "ref=" + ($0.addingPercentEncoding(withAllowedCharacters: unreserved) ?? $0)
        }.joined(separator: "&")
        return "/api/satellites/announcements/held?" + query
    }
}

public struct HeldAnnouncementsAnswer: Equatable, Sendable, Decodable {
    public let announcements: [HeldAnnouncementItem]

    public init(announcements: [HeldAnnouncementItem] = []) { self.announcements = announcements }

    enum CodingKeys: String, CodingKey { case announcements }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        announcements = try c.decodeIfPresent([HeldAnnouncementItem].self, forKey: .announcements) ?? []
    }
}

/// One `{ref, room_id, state, notice}`. `state` is `waiting`, `said`,
/// `not_said` or `unknown`; `notice` is set only for `not_said`.
public struct HeldAnnouncementItem: Equatable, Sendable, Decodable {
    public let ref: String
    public let roomID: String?
    public let state: String
    public let notice: String?

    public init(ref: String, roomID: String? = nil, state: String, notice: String? = nil) {
        self.ref = ref
        self.roomID = roomID
        self.state = state
        self.notice = notice
    }

    enum CodingKeys: String, CodingKey {
        case ref, state, notice
        case roomID = "room_id"
    }
}
