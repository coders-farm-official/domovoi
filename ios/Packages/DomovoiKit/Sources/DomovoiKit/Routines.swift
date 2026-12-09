import Foundation
import Observation

// ---------------------------------------------------------------------------
// Routines (1.6.0, API_REFERENCE §3.8b, `web/static/routines.jsx`): several
// things at once, from one phrase, a button or a schedule. The phone lists
// them, runs one now (Device tier, like saying its name in a room) and shows
// each one's log. Making, changing and deleting stay on the dashboard (they
// are an admin's, and the editor is the dashboard's), so this screen links
// there and offers no edit control.
//
// Recipes (1.6.0, §3.8c) are the dashboard's page for now: the Tools entry
// opens it.
// ---------------------------------------------------------------------------

public enum RoutinesStrings {
    public static let title = "Routines"
    /// The page's line, the dashboard's.
    public static let sub = "several things at once, from one phrase, a button or a schedule"
    public static let runNow = "run now"
    public static let running = "running…"
    public static let showLog = "show the log"
    public static let hideLog = "hide the log"
    public static let loading = "loading routines…"
    public static let logLoading = "loading…"
    public static let neverRanYet = "It hasn’t run yet."
    public static let off = "off"
    public static let noSchedule = "No schedule: it runs when someone starts it."
    public static let neverRun = "Never run."
    public static let empty = "no routines yet"
    public static let emptySub = "A routine does several things at once. For example, “Goodnight” could stop the music everywhere, "
        + "stop phones listening along and say “Sleep well.” in the room you’re in. You start one by saying its "
        + "name to any room, with its Run now button here, or at times you pick."
    /// Where they are made: this phone offers no editor (Android's words).
    public static let editOnDashboard = "Routines are made and changed on the dashboard, by an admin."
    public static let openOnDashboard = "open on the dashboard"
    /// An unpaired phone (Android's empty state).
    public static let pairedOnly = "paired devices only"
    public static let pairedOnlySub = "pair this phone to see the household's routines"
    public static let couldNotLoad = "Couldn’t load the routines."
    public static let couldNotLoadLog = "couldn't read the log"

    /// `say “Goodnight”, “bedtime”`.
    public static func say(_ phrases: [String]) -> String {
        "say " + phrases.map { "\u{201C}\($0)\u{201D}" }.joined(separator: ", ")
    }

    /// `3 steps.`
    public static func steps(_ n: Int) -> String { "\(n) step\(n == 1 ? "" : "s")." }

    /// `Only if it's between 20:00 and 02:00 and music is playing.`
    public static func onlyIf(_ conditions: [String]) -> String { "Only if \(conditions.joined(separator: " and "))." }

    /// `Step 2 (Stop the music): no room was playing`.
    public static func step(_ n: Int, label: String, detail: String) -> String { "Step \(n) (\(label)): \(detail)" }

    /// An ISO time as the dashboard shows it ("Mon, Dec 7, 10:30 PM"), in
    /// the phone's own way; the text as it came when it isn't a time.
    public static func when(_ iso: String?, locale: Locale = .current, timeZone: TimeZone = .current) -> String {
        guard let iso, !iso.isEmpty else { return "" }
        let parse = ISO8601DateFormatter()
        parse.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        var date = parse.date(from: iso)
        if date == nil {
            parse.formatOptions = [.withInternetDateTime]
            date = parse.date(from: iso)
        }
        guard let date else { return iso }
        let show = DateFormatter()
        show.locale = locale
        show.timeZone = timeZone
        show.setLocalizedDateFormatFromTemplate("EEEMMMdjmm")
        return show.string(from: date)
    }

    /// The schedule line: its times, and when it runs next.
    public static func scheduleLine(_ r: Routine, locale: Locale = .current, timeZone: TimeZone = .current) -> String {
        var out = r.scheduleText.isEmpty ? noSchedule : r.scheduleText.joined(separator: " · ")
        if r.enabled, let next = r.nextRunAt {
            out += " Next: \(when(next, locale: locale, timeZone: timeZone))."
        }
        return out
    }

    /// `Last run Mon, Dec 7, 10:30 PM:`
    public static func lastRun(_ when: String) -> String { "Last run \(when):" }

    /// A log row's line: `Mon, Dec 7, 10:30 PM · by voice`.
    public static func runLine(_ when: String, trigger: String) -> String {
        [when, trigger].filter { !$0.isEmpty }.joined(separator: " · ")
    }

    /// Run now's accessible name.
    public static func runLabel(_ name: String) -> String { "run \(name) now" }

    /// A run the house refused, with its sentence when it gave one.
    public static func couldNotRun(_ name: String, detail: String?) -> String {
        "\(name): " + (detail ?? "couldn’t run it.")
    }

    /// A run's toast, the dashboard's: `Goodnight: worked — detail (it said: “…”)`.
    public static func ran(_ name: String, result: String?, detail: String?, said: String?) -> String {
        var out = "\(name): \(RoutineResult.label(result))"
        if let detail, !detail.isEmpty { out += " — \(detail)" }
        if let said, !said.isEmpty { out += " (it said: \u{201C}\(said)\u{201D})" }
        return out
    }
}

/// A run's result, its words and tone (`ROUTINES_RESULT`); anything else
/// reads as skipped, as the dashboard does.
public enum RoutineResult {
    public static func label(_ result: String?) -> String {
        switch result {
        case "ok": return "worked"
        case "partial": return "partly worked"
        case "failed": return "didn't work"
        case "missed": return "missed"
        default: return "skipped"
        }
    }

    public static func tone(_ result: String?) -> HealthTone {
        switch result {
        case "ok": return .ok
        case "partial": return .warn
        case "failed": return .err
        default: return .idle
        }
    }

    /// How a run started (`ROUTINES_TRIGGER`); an unknown one as it came.
    public static func trigger(_ trigger: String?) -> String {
        switch trigger {
        case "voice": return "by voice"
        case "typed": return "from chat"
        case "button": return "with Run now"
        case "schedule": return "on schedule"
        default: return trigger ?? ""
        }
    }
}

/// One routine, as the list shows it (`Routine`, the parts read here).
public struct Routine: Equatable, Sendable, Decodable, Identifiable {
    public let id: Int64
    public let name: String
    public let enabled: Bool
    public let stepCount: Int
    public let nextRunAt: String?
    public let lastRunAt: String?
    public let lastResult: String?
    public let lastDetail: String?
    public let scheduleText: [String]
    public let conditionText: [String]
    public let say: [String]
    public let nameNote: String?

    public init(id: Int64, name: String, enabled: Bool = true, stepCount: Int = 0, nextRunAt: String? = nil,
                lastRunAt: String? = nil, lastResult: String? = nil, lastDetail: String? = nil,
                scheduleText: [String] = [], conditionText: [String] = [], say: [String] = [], nameNote: String? = nil) {
        self.id = id
        self.name = name
        self.enabled = enabled
        self.stepCount = stepCount
        self.nextRunAt = nextRunAt
        self.lastRunAt = lastRunAt
        self.lastResult = lastResult
        self.lastDetail = lastDetail
        self.scheduleText = scheduleText
        self.conditionText = conditionText
        self.say = say
        self.nameNote = nameNote
    }

    private struct Definition: Decodable {
        let actions: [Action?]?
        struct Action: Decodable {}
    }

    enum CodingKeys: String, CodingKey {
        case id, name, enabled, definition, say
        case nextRunAt = "next_run_at"
        case lastRunAt = "last_run_at"
        case lastResult = "last_result"
        case lastDetail = "last_detail"
        case scheduleText = "schedule_text"
        case conditionText = "condition_text"
        case nameNote = "name_note"
    }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(Int64.self, forKey: .id)
        name = try c.decode(String.self, forKey: .name)
        enabled = ((try? c.decodeIfPresent(Bool.self, forKey: .enabled)) ?? nil) ?? true
        stepCount = (((try? c.decodeIfPresent(Definition.self, forKey: .definition)) ?? nil)?.actions ?? []).count
        func string(_ key: CodingKeys) -> String? {
            let s = (try? c.decodeIfPresent(String.self, forKey: key)) ?? nil
            return (s?.isEmpty ?? true) ? nil : s
        }
        func strings(_ key: CodingKeys) -> [String] {
            (((try? c.decodeIfPresent([String?].self, forKey: key)) ?? nil) ?? []).compactMap { $0 }
        }
        nextRunAt = string(.nextRunAt)
        lastRunAt = string(.lastRunAt)
        lastResult = string(.lastResult)
        lastDetail = string(.lastDetail)
        scheduleText = strings(.scheduleText)
        conditionText = strings(.conditionText)
        say = strings(.say)
        nameNote = string(.nameNote)
    }
}

/// `GET /api/routines`, the list only (the editor's catalogue is the
/// dashboard's).
public struct RoutinesList: Equatable, Sendable, Decodable {
    public let routines: [Routine]

    public init(routines: [Routine] = []) { self.routines = routines }

    enum CodingKeys: String, CodingKey { case routines }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        // One routine this app can't read leaves the rest.
        let rows = ((try? c.decodeIfPresent([Lenient<Routine>].self, forKey: .routines)) ?? nil) ?? []
        routines = rows.compactMap(\.value)
    }
}

/// One run in a routine's log (`runs`, newest first).
public struct RoutineRun: Equatable, Sendable, Decodable, Identifiable {
    public let id: Int64
    public let trigger: String?
    public let startedAt: String?
    public let result: String?
    public let detail: String?
    /// The steps that didn't work, as "Step n (label): detail".
    public let problems: [String]

    public init(id: Int64, trigger: String? = nil, startedAt: String? = nil, result: String? = nil,
                detail: String? = nil, problems: [String] = []) {
        self.id = id
        self.trigger = trigger
        self.startedAt = startedAt
        self.result = result
        self.detail = detail
        self.problems = problems
    }

    private struct Step: Decodable {
        let n: Int?
        let label: String?
        let status: String?
        let detail: String?
    }

    enum CodingKeys: String, CodingKey {
        case id, trigger, result, detail, steps
        case startedAt = "started_at"
    }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(Int64.self, forKey: .id)
        trigger = (try? c.decodeIfPresent(String.self, forKey: .trigger)) ?? nil
        startedAt = (try? c.decodeIfPresent(String.self, forKey: .startedAt)) ?? nil
        result = (try? c.decodeIfPresent(String.self, forKey: .result)) ?? nil
        let d = (try? c.decodeIfPresent(String.self, forKey: .detail)) ?? nil
        detail = (d?.isEmpty ?? true) ? nil : d
        let steps = ((try? c.decodeIfPresent([Step?].self, forKey: .steps)) ?? nil) ?? []
        problems = steps.compactMap { $0 }.filter { $0.status != "ok" }.map {
            RoutinesStrings.step($0.n ?? 0, label: $0.label ?? "", detail: $0.detail ?? "")
        }
    }
}

/// `GET /api/routines/{id}`: the runs.
public struct RoutineDetail: Equatable, Sendable, Decodable {
    public let runs: [RoutineRun]

    enum CodingKeys: String, CodingKey { case runs }

    public init(runs: [RoutineRun] = []) { self.runs = runs }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let rows = ((try? c.decodeIfPresent([Lenient<RoutineRun>].self, forKey: .runs)) ?? nil) ?? []
        runs = rows.compactMap(\.value)
    }
}

/// `POST /api/routines/{id}/run`'s answer.
public struct RoutineRunAnswer: Equatable, Sendable, Decodable {
    public let result: String?
    public let detail: String?
    public let said: String?
}

public enum RoutinesPath {
    public static let list = "/api/routines"
    public static func one(_ id: Int64) -> String { "/api/routines/\(id)" }
    public static func run(_ id: Int64) -> String { "/api/routines/\(id)/run" }
}

/// A page of the dashboard by its route (`#routines`, `#recipes`), on the
/// server this phone talks to; nil with no server.
public enum DashboardPage {
    public static func url(serverURL: String?, page: String) -> String? {
        let trimmed = serverURL?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        var base = Substring(trimmed)
        while base.hasSuffix("/") { base = base.dropLast() }
        if base.isEmpty || page.isEmpty { return nil }
        return "\(base)/#\(page)"
    }
}

public enum RecipesStrings {
    public static let title = "Recipes"
    /// The dashboard page's own line.
    public static let sub = "your household's recipes, read aloud step by step"
    /// Android's words.
    public static let onDashboard = "Recipes are added, searched and changed on the dashboard. "
        + "Say “let's cook …” in a room to cook one step by step."
    public static let open = "Open on the dashboard"
    public static let noServer = "No server connected — add one under Phones & browsers first."
}

/// A list read: the routines, or that this phone may not read them.
public struct RoutinesRead: Equatable, Sendable {
    public let list: RoutinesList?
    /// `401` or `403`: an unpaired phone.
    public let refused: Bool
}

/// The Routines screen: the list, Run now and each routine's log.
@MainActor
@Observable
public final class RoutinesModel {

    public let list: ApiRead<RoutinesRead>
    private let container: AppContainer

    /// The routine a run is on its way for.
    public private(set) var running: Int64?
    /// The last run's words, or a refusal.
    public private(set) var toast: String?
    /// The logs open, by routine.
    public private(set) var openLogs: Set<Int64> = []
    public private(set) var logs: [Int64: RoutineDetail] = [:]
    public private(set) var logFailed: Set<Int64> = []

    public init(container: AppContainer, clock: @Sendable @escaping () -> Int64 = TokenHealth.monotonicMs) {
        self.container = container
        let client = container.client
        list = ApiRead(in: container, clock: clock) {
            let data: Data
            do throws(DomovoiError) {
                data = try await client.raw(method: "GET", path: RoutinesPath.list)
            } catch {
                if let status = error.failure?.status, status == 401 || status == 403 {
                    return RoutinesRead(list: nil, refused: true)
                }
                throw error
            }
            return RoutinesRead(list: try DomovoiClient.decode(data, as: RoutinesList.self), refused: false)
        }
    }

    public func start() { list.refresh() }
    public func stop() { list.stop() }

    /// The routines, once read.
    public var routines: [Routine]? { list.data?.list?.routines }

    /// The read was refused: an unpaired phone.
    public var refused: Bool { list.data?.refused == true }

    /// The toast, once: the shell draws it.
    public func takeToast() -> String? {
        defer { toast = nil }
        return toast
    }

    /// Show or hide a routine's log; showing reads it again.
    public func toggleLog(_ id: Int64) {
        if openLogs.contains(id) {
            openLogs.remove(id)
            return
        }
        openLogs.insert(id)
        readLog(id)
    }

    private func readLog(_ id: Int64) {
        let client = container.client
        let server = container.store.serverURL
        logFailed.remove(id)
        Task { @MainActor [weak self] in
            do {
                let detail = try await client.get(RoutinesPath.one(id), as: RoutineDetail.self)
                guard let self, self.container.store.serverURL == server else { return }
                self.logs[id] = detail
            } catch {
                guard let self, self.container.store.serverURL == server else { return }
                self.logFailed.insert(id)
            }
        }
    }

    /// Run it now (its conditions still apply), then say how it went and
    /// read the list (and an open log) again.
    @discardableResult
    public func run(_ routine: Routine) -> Bool {
        guard running == nil else { return false }
        running = routine.id
        let client = container.client
        let server = container.store.serverURL
        Task { @MainActor [weak self] in
            defer { if self?.running == routine.id { self?.running = nil } }
            do {
                let data = try await client.raw(method: "POST", path: RoutinesPath.run(routine.id),
                                                body: Data("{}".utf8), contentType: "application/json")
                guard let self, self.container.store.serverURL == server else { return }
                let answer = try? JSONDecoder().decode(RoutineRunAnswer.self, from: data)
                self.toast = RoutinesStrings.ran(routine.name, result: answer?.result, detail: answer?.detail,
                                                 said: answer?.said)
                self.list.refresh()
                if self.openLogs.contains(routine.id) { self.readLog(routine.id) }
            } catch {
                guard let self, self.container.store.serverURL == server else { return }
                self.toast = RoutinesStrings.couldNotRun(routine.name, detail: houseDetail(in: (error as? DomovoiError)?.failure?.body))
            }
        }
        return true
    }
}
