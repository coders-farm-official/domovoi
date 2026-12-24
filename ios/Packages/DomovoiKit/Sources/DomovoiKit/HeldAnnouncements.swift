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
/// - Refs are kept in memory only: a quit app does not ask again (the web keeps
///   them for a day in the browser).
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
    /// The server reads at most this many refs in one request.
    nonisolated public static let maxRefsPerRequest = 50

    public private(set) var notices: [Notice] = []

    struct Entry: Equatable {
        let ref: String
        let server: String
        let deadline: Int64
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

    private let fetch: @Sendable ([String]) async throws -> HeldAnnouncementsAnswer
    private let server: @Sendable () -> String
    private let now: @Sendable () -> Int64
    private let sleep: @Sendable (Int64) async throws -> Void
    private let scope: PersonScope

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
        let refs = Set(held.values.filter { !$0.isEmpty })
        guard !refs.isEmpty else { return }
        if !joinedScope {
            joinedScope = true
            scope.observe(self, on: .person) { $0.dropEverything() }
        }
        let house = server()
        let deadline = now() + Self.giveUpMs
        for ref in refs.sorted() where !entries.contains(where: { $0.ref == ref }) {
            entries.append(Entry(ref: ref, server: house, deadline: deadline))
        }
        if entries.count > Self.maxRefsPerRequest {
            entries.removeFirst(entries.count - Self.maxRefsPerRequest)
        }
        startLoop(immediately: false)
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
    }

    // MARK: - the loop

    private func stopLoop() {
        generation += 1
        loop?.cancel()
        loop = nil
    }

    private func startLoop(immediately: Bool) {
        guard loop == nil, !paused, !entries.isEmpty else { return }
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
        entries.removeAll { $0.server != house }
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
    }

    private func dropExpired() {
        let t = now()
        entries.removeAll { $0.deadline <= t }
    }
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
