import Foundation

// The AI engine's update on a Mac (docs/LINUX_HOST.md, "The AI engine on a
// Mac host"; the core's half is domovoi/ai_engine_host.py). Ollama runs on
// the Mac, outside the VM, and is updated on its own by an admin's Update
// button on the dashboard's Models page, never by a Domovoi update.
//
// The one who answers is the root helper (`DomovoiHelper serve`, a
// LaunchDaemon): no password prompt, and it works with nobody signed in.
// It asks the core, over the loopback forward, every 30 seconds:
//
//   GET  /v1/mac/ai-engine          {"schema":1,"request":{"id","at"}|null,"busy":bool}
//   POST /v1/mac/ai-engine/claim    {"request_id"} -> {"claim"}, or 409
//   POST /v1/mac/ai-engine/report   {"request_id","claim","phase"}   (every step, and at
//                                   least every 5 minutes) or {...,"outcome":"ok"|"failed","reason"}
//
// Nothing in the request reaches root: no version, no address, no checksum.
// What gets installed is the one thing the installed package says, its
// root-owned pins.conf (`Pins`), which has to pass the same "root's and
// nobody else's" check the update's pinned key does.

/// A waiting request: its id, and when the core made it.
public struct AIEngineRequest: Equatable {
    public var id: String
    public var at: String?
}

/// `GET /v1/mac/ai-engine`.
public struct AIEngineState: Equatable {
    public var request: AIEngineRequest?
    /// A Domovoi update or restart is under way (the core says so).
    public var busy: Bool

    public static func decode(_ data: Data) -> AIEngineState? {
        guard let o = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any], o["schema"] as? Int == 1 else { return nil }
        var s = AIEngineState(request: nil, busy: o["busy"] as? Bool ?? false)
        if let r = o["request"] as? [String: Any], let id = r["id"] as? String, Pattern.full(id, "[0-9a-f]{16}") {
            s.request = AIEngineRequest(id: id, at: r["at"] as? String)
        }
        return s
    }
}

/// The core's three routes.
public final class AIEngineCore {
    let http: HTTPClient
    let base: String
    let port: Int
    /// Asked before every POST (claim, report, heartbeat, outcome): nothing
    /// goes to a listener that isn't known to be the VM's core.
    var allowed: () -> Bool = { true }

    public init(http: HTTPClient, port: Int) {
        self.http = http
        self.port = port
        base = "http://127.0.0.1:\(port)/v1/mac/ai-engine"
    }

    /// Nil (which a swap counts as busy) when the listener isn't known to be
    /// the VM's core: a swap asks again mid-run, after the first check.
    public func state() -> AIEngineState? {
        guard allowed(), let r = http.get(base, timeout: 5), r.status == 200 else { return nil }
        return AIEngineState.decode(r.body)
    }

    /// The token, or nil: someone else took it, it is gone, or nothing answered.
    public func claim(_ id: String) -> String? {
        guard allowed(), let body = try? JSONSerialization.data(withJSONObject: ["request_id": id]),
              let r = http.post(base + "/claim", json: body, headers: [:], timeout: 10), r.status == 200,
              let o = (try? JSONSerialization.jsonObject(with: r.body)) as? [String: Any],
              let token = o["claim"] as? String, !token.isEmpty else { return nil }
        return token
    }

    @discardableResult
    public func report(_ id: String, _ claim: String, phase: String? = nil, outcome: String? = nil, reason: String? = nil) -> Bool {
        var obj: [String: String] = ["request_id": id, "claim": claim]
        if let phase { obj["phase"] = phase }
        if let outcome { obj["outcome"] = outcome }
        if let reason { obj["reason"] = reason }
        guard allowed(), let body = try? JSONSerialization.data(withJSONObject: obj) else { return false }
        return http.post(base + "/report", json: body, headers: [:], timeout: 10)?.status == 200
    }
}

/// What the update ended as: the core is told the same.
public enum AIEngineOutcome: Equatable {
    case ok
    case failed(String)
}

/// Why a swap stops: one plain sentence, which the dashboard shows.
struct AIEngineRefusal: Error {
    let reason: String
    init(_ reason: String) { self.reason = reason }
}

public enum AIEnginePhase {
    public static let downloading = "downloading"
    public static let unpacking = "unpacking"
    public static let waiting = "waiting"
    public static let waitingUpdate = "waiting-update"
    public static let switching = "switching"
}

public final class AIEngineUpdater {
    public let layout: Layout
    let runner: CommandRunner
    let fileOps: FileOps
    let sleeper: Sleeper
    public let core: AIEngineCore
    let http: HTTPClient
    let log: (String) -> Void

    /// Which files count as root's (tests: their own rule).
    public var trust: (URL) -> Bool = PinnedRelease.rootOnly
    /// The install record, read fresh each time (tests: their own).
    public var loadRecord: () -> InstallRecord? = { nil }
    /// How often the current phase is said again while one step runs long
    /// (the core calls a claim with no word for 30 minutes dead).
    public var heartbeatEvery: Double = 240
    /// How long to wait for a Domovoi update, repair or restart to finish.
    public var updateWait: Double = 45 * 60
    /// How long to wait for a reply or a model download to finish (then the
    /// switch goes ahead, as the Linux script's does).
    public var quietWait: Double = 600
    public var quietSample: Double = 5
    /// How long the new Ollama has to answer.
    public var answerWait: Double = 60
    public var parallel: Int = OllamaParallel.forMac(memoryBytes: Machine.memoryBytes())
    /// How long ago a partly downloaded model blob counts as a download going on.
    public var partialFresh: TimeInterval = 60
    /// Takes the busy lock the update, repair and uninstall use (tests: their own).
    let guardStore: AIEngineGuard
    /// The last line `logOnce` said.
    var lastNote: String?
    /// The outcome whose rejection is already in the log.
    var loggedRejected: String?
    let noteLock = NSLock()
    /// Whether a swap a restart cut off has been settled since this helper started.
    var reconciled = false
    /// Free bytes where the update goes (tests: their own).
    public var freeBytes: () -> Int64?
    public var takeLock: (URL) throws -> BusyLock = { try BusyLock($0, what: BusyLock.aiEngineWhat) }

    public init(layout: Layout, runner: CommandRunner, fileOps: FileOps, http: HTTPClient, sleeper: Sleeper, corePort: Int,
                log: @escaping (String) -> Void) {
        self.layout = layout
        self.runner = runner
        self.fileOps = fileOps
        self.http = http
        self.sleeper = sleeper
        self.log = log
        core = AIEngineCore(http: http, port: corePort)
        guardStore = AIEngineGuard(url: layout.aiEngineState, fileOps: fileOps)
        let support = layout.appSupport
        freeBytes = { Self.freeSpace(at: support) }
        let record = layout.installRecord
        loadRecord = { try? RecordStore.load(record) }
        core.allowed = { [unowned self] in self.coreIsTheVMs() }
    }

    /// Whether a failed swap's back-off is still running. The service still
    /// asks the core during one: a request is answered at once (done, or
    /// failed with the reason); only a swap is held back.
    public var inBackoff: Bool {
        guard let until = guardStore.load().backoffUntil else { return false }
        return sleeper.now() < until
    }

    /// The package's pins, read only if root's alone (the request has no say).
    func loadPins() throws -> Pins {
        let pinsFile = layout.share.appendingPathComponent("installer/pins.conf")
        guard trust(pinsFile) else {
            throw AIEngineRefusal("This Mac's Domovoi package isn't safe to read the update from: its files aren't only root's.")
        }
        do { return try Pins.load(pinsFile) } catch {
            throw AIEngineRefusal(Self.plain("This Mac's Domovoi package doesn't say which AI engine to install: \(error)"))
        }
    }

    /// Says a line unless it is the one said last: a poll every 30 seconds
    /// must not write the same sentence all day.
    func logOnce(_ line: String) {
        noteLock.lock()
        let same = lastNote == line
        lastNote = line
        noteLock.unlock()
        guard !same else { return }
        log(line)
    }

    /// One look at the core: with a waiting request, and Domovoi not busy,
    /// claim it and do it. nil when there was nothing to do (or the claim
    /// was lost: nothing runs).
    ///
    /// While the VM is down, or running with the core down, the core's
    /// loopback port is free for any local user to bind and answer on. So
    /// nothing is read from it, claimed or sent to it unless every listener
    /// the helper's connection could reach on the port belongs to the role
    /// account (`coreIsTheVMs`, which every request to the core asks). That doesn't prove the answer is the core's (a process of the
    /// role account could still speak there), but a local user can't. A
    /// request can't choose what is installed in any case, and must not make
    /// the helper download, restart and roll back for ever, so before
    /// claiming: a request id is handled once; the installed Ollama at or
    /// above the pin is nothing to do;
    /// a failed swap backs off (15 min, doubling, 6 h at most, reset by a new
    /// pin); and at most 6 swaps a day. A request that arrives during a
    /// back-off or after the cap is answered at once, `failed` with that
    /// reason (it would otherwise expire unanswered in 10 minutes), and
    /// counts toward neither.
    @discardableResult
    public func pollOnce() -> AIEngineOutcome? {
        // A swap a restart or a power cut left half done is settled first.
        if !reconciled {
            guard reconcile() else { return nil }
            reconciled = true
        }
        // Nothing is read from the core, let alone acted on, unless what
        // listens on its port is the role account's (Lima's host agent, which
        // forwards the port, runs as it). Then an outcome the core hasn't
        // heard yet is told, outside any lock.
        guard coreIsTheVMs() else { return nil }
        flushPending()
        guard let state = core.state(), let request = state.request, !state.busy else { return nil }
        var g = guardStore.load()
        let now = sleeper.now()
        if g.handled.contains(request.id) {
            logOnce("ai engine: request \(request.id) was handled before; not again")
            return nil
        }
        if let pins = try? loadPins() {
            if g.pin != pins.ollamaVersion {
                g.pin = pins.ollamaVersion
                g.failures = 0
                g.backoffUntil = nil
                g.lastFailure = nil
            }
            if let have = loadRecord()?.ollamaVersion.flatMap(OllamaVersion.init), let want = OllamaVersion(pins.ollamaVersion), have >= want {
                // Nothing to do, so it costs nothing: claimed and said at once, even
                // during a back-off, and counted toward neither it nor the daily cap.
                guard let token = claimed(request.id) else {
                    logOnce("ai engine: request \(request.id) was taken or is gone")
                    return nil
                }
                log("ai engine: already \(have), the package's is \(want); told the core it is done")
                g.handled = Array((g.handled + [request.id]).suffix(20))
                commit(g)
                deliver(request.id, token, .ok)
                return .ok
            }
        }
        if let until = g.backoffUntil, now < until {
            return refuse(request, g, note: "ai engine: backing off after a failed update until \(HostFiles.iso(until))",
                          "You can try again in about \(Self.inWords(until.timeIntervalSince(now))). The last try failed: \(g.lastFailure ?? "it didn't finish").")
        }
        g.swaps = g.swaps.filter { now.timeIntervalSince($0) < 86400 }
        if g.swaps.count >= Self.swapsPerDay, let first = g.swaps.min() {
            return refuse(request, g, note: "ai engine: \(Self.swapsPerDay) updates were tried in the last day; not another",
                          "\(Self.swapsPerDay) updates were tried in the last day, so Domovoi waits: you can try again in about \(Self.inWords(first.addingTimeInterval(86400).timeIntervalSince(now))).")
        }
        guard let token = claimed(request.id) else {
            logOnce("ai engine: request \(request.id) was taken or is gone")
            return nil
        }
        log("ai engine: claimed request \(request.id)")
        g.handled = Array((g.handled + [request.id]).suffix(20))
        g.swaps.append(now)
        let claim = AIEngineClaim(id: request.id, claim: token, at: now)
        // Fail closed: if what it is about to do can't be written down
        // (the disk is full), it isn't done.
        guard commit(g, active: claim) else {
            let why = Self.plain("Domovoi couldn't write its own notes on this Mac's disk (it may be full), so it didn't change the AI engine.")
            log("ai engine: not updated: \(why)")
            deliver(request.id, token, .failed(why))
            return .failed(why)
        }
        let outcome = perform(request.id, claim: token)
        let now2 = sleeper.now()
        _ = guardStore.modify { after in
        switch outcome {
        case .ok:
            log("ai engine: updated")
            after.failures = 0
            after.backoffUntil = nil
            after.lastFailure = nil
        case .failed(let why):
            log("ai engine: not updated: \(why)")
            after.failures += 1
            after.lastFailure = why
            let wait = min(Self.backoffFirst * pow(2, Double(after.failures - 1)), Self.backoffMax)
            after.backoffUntil = now2.addingTimeInterval(wait)
        }
        }
        return outcome
    }

    /// A request answered `failed` at once, not run: claimed (so only this
    /// helper says anything about it), remembered as handled, and counted
    /// toward neither the back-off nor the daily cap.
    func refuse(_ request: AIEngineRequest, _ g: AIEngineGuardState, note: String, _ why: String) -> AIEngineOutcome? {
        guard let token = claimed(request.id) else {
            logOnce("ai engine: request \(request.id) was taken or is gone")
            return nil
        }
        var g = g
        g.handled = Array((g.handled + [request.id]).suffix(20))
        commit(g)
        let text = Self.plain(why)
        logOnce(note)
        deliver(request.id, token, .failed(text))
        return .failed(text)
    }

    /// The claim, after looking once more at who listens on the core's port
    /// (it can change between the poll and now).
    func claimed(_ id: String) -> String? {
        core.claim(id)    // gated inside, by the same look at the listener
    }

    /// Looks up an account's uid (tests: their own).
    nonisolated(unsafe) public static var lookupUID: (String) -> uid_t? = { getpwnam($0)?.pointee.pw_uid }

    /// Whether what listens for the core on this Mac's loopback port is
    /// Domovoi's VM's. Lima's port forward is dynamic: while the core is down
    /// (a restart, an update, a crash, or the VM down) the port is free, and
    /// any local user could bind it and answer as the core. The forward is
    /// made by Lima's host agent, which runs as the role account (the VM
    /// job's UserName), so every listener that matters must be that
    /// account's, and there must be one (a role-owned listener also means the
    /// host agent, so the VM, runs: no separate `limactl` call). It fails
    /// closed: every listener is judged except two kinds that can't take the
    /// helper's connection to 127.0.0.1, `[::1]` and a dotted-quad IPv4
    /// address other than 127.0.0.1 (a LAN one). A wildcard, an IPv4-mapped
    /// or other IPv6 address, a name, or anything not understood is judged.
    /// lsof (root, fixed arguments) failing, no listener, or another uid
    /// among those judged: not the core, nothing is read, claimed or sent. (A
    /// process of the role account itself is trusted as Domovoi's own.)
    func coreIsTheVMs() -> Bool {
        guard layout.mode == .system else { return true }
        guard let role = loadRecord()?.roleAccount, !role.isEmpty, let want = Self.lookupUID(role) else {
            logOnce("ai engine: Domovoi's account for the VM isn't known; not acting")
            return false
        }
        let port = core.port
        let ran = try? runner.run(Command("/usr/sbin/lsof", ["-nP", "-iTCP:\(port)", "-sTCP:LISTEN", "-Fpun"], timeout: 20))
        // lsof exits 1 with nothing to say when nothing listens (the VM is off or the core is down).
        if let ran, ran.status == 1, !ran.timedOut, ran.stdout.isEmpty, ran.stderr.isEmpty {
            logOnce("ai engine: nothing listens on the core's port; not acting")
            return false
        }
        guard let r = ran, r.ok else {
            logOnce("ai engine: couldn't see who listens on the core's port; not acting")
            return false
        }
        var uid: String?
        var judged: [String] = []
        for line in r.stdout.split(separator: "\n") {
            guard let tag = line.first else { continue }
            let value = String(line.dropFirst())
            switch tag {
            case "p": uid = nil
            case "u": uid = value
            case "n":
                // "127.0.0.1:6370", "*:6370", "[::]:6370", "[::1]:6370", "192.168.1.20:6370"
                guard let colon = value.lastIndex(of: ":") else { judged.append(uid ?? "?"); continue }
                let address = String(value[value.startIndex..<colon])
                // Fail closed: everything but `[::1]` and a dotted-quad IPv4 address that
                // isn't 127.0.0.1 can take our connection (an IPv4-mapped one, a wildcard,
                // another IPv6 address, a name) or isn't understood: it is judged.
                let isDottedQuad = address.range(of: #"^[0-9]{1,3}(\.[0-9]{1,3}){3}$"#, options: .regularExpression) != nil
                let ignored = address == "[::1]" || address == "::1" || (isDottedQuad && address != "127.0.0.1")
                if !ignored { judged.append(uid ?? "?") }
            default: break
            }
        }
        guard !judged.isEmpty else {
            logOnce("ai engine: nothing listens for the core on this Mac's loopback; not acting")
            return false
        }
        guard judged.allSatisfy({ UInt32($0) == want }) else {
            logOnce("ai engine: what answers on the core's port isn't run by Domovoi's VM account; not acting")
            return false
        }
        return true
    }

    /// "5 minutes", "2 hours": for a person, rounded up.
    static func inWords(_ seconds: TimeInterval) -> String {
        let minutes = max(1, Int((seconds / 60).rounded(.up)))
        if minutes < 90 { return minutes == 1 ? "1 minute" : "\(minutes) minutes" }
        let hours = Int((Double(minutes) / 60).rounded(.up))
        return "\(hours) hours"
    }

    public static let swapsPerDay = 6
    public static let backoffFirst: Double = 15 * 60
    public static let backoffMax: Double = 6 * 3600
    /// Free space the update needs: the download (about 200 MB), its
    /// unpacked copy, and room to spare while both Ollamas are on disk.
    public static let spaceNeeded: Int64 = 2_000_000_000

    // ─── the update ────────────────────────────────────────────────────

    /// A claimed request. Never throws: the result is reported to the core
    /// (a few tries, in case it is restarting) and returned.
    func perform(_ id: String, claim: String) -> AIEngineOutcome {
        let beat = Heartbeat(core: core, id: id, claim: claim, every: heartbeatEvery)
        beat.start()
        let outcome: AIEngineOutcome
        do {
            try update(beat)
            outcome = .ok
        } catch let r as AIEngineRefusal {
            outcome = .failed(r.reason)
        } catch {
            outcome = .failed(Self.plain("The update didn't finish: \(error)"))
        }
        beat.stop()
        deliver(id, claim, outcome)
        return outcome
    }

    /// The result, written down first (so a restart before the core has
    /// heard it doesn't lose it), then said to the core (a few tries, in
    /// case it is restarting). If it isn't heard, `flushPending` says it
    /// from a later poll. Never called while holding the busy lock.
    func deliver(_ id: String, _ claim: String, _ outcome: AIEngineOutcome) {
        setPending(id, claim, outcome)
        if sendOutcome(id, claim, outcome) { clearPending(id) }
    }

    /// One send with a few tries; whether the core took it.
    @discardableResult
    func sendOutcome(_ id: String, _ claim: String, _ outcome: AIEngineOutcome) -> Bool {
        for attempt in 0..<5 {
            let sent: Bool
            switch outcome {
            case .ok: sent = core.report(id, claim, outcome: "ok")
            case .failed(let why): sent = core.report(id, claim, outcome: "failed", reason: why)
            }
            if sent { return true }
            if attempt < 4 { sleeper.sleep(5) }
        }
        return false
    }

    /// The core drops a claim it hears nothing from after 30 minutes, so an
    /// outcome older than this is no use to it.
    public static let pendingFor: Double = 40 * 60

    /// Writes what `pollOnce` owns of a state it loaded earlier (the request
    /// ids, back-off, pin, swaps of the day, the claim), under the state
    /// file's lock and onto the file as it is now: a `pending` note or a
    /// journal another writer (a repair's `supersede`) left meanwhile stays.
    @discardableResult
    func commit(_ g: AIEngineGuardState, active: AIEngineClaim? = nil) -> Bool {
        guardStore.modify { s in
            s.handled = g.handled
            s.failures = g.failures
            s.backoffUntil = g.backoffUntil
            s.lastFailure = g.lastFailure
            s.pin = g.pin
            s.swaps = g.swaps
            if let active { s.active = active }
        }
    }

    func setPending(_ id: String, _ claim: String, _ outcome: AIEngineOutcome) {
        var p = AIEnginePending(id: id, claim: claim, ok: true, reason: nil, at: sleeper.now())
        if case .failed(let why) = outcome { p.ok = false; p.reason = why }
        // One step: the outcome is written down as the journal is cleared, so a
        // kill between them can't turn what happened into "nothing changed".
        _ = guardStore.modify { $0.pending = p; $0.active = nil; $0.swap = nil }
    }

    func clearPending(_ id: String) {
        _ = guardStore.modify { if $0.pending?.id == id { $0.pending = nil } }
    }

    /// An outcome the core hasn't heard: one try per poll, until it takes it
    /// or it is too old to matter.
    func flushPending() {
        guard let p = guardStore.load().pending else { return }
        if sleeper.now().timeIntervalSince(p.at) > Self.pendingFor {
            log("ai engine: dropping an outcome the core never took (it is too old to matter)")
            clearPending(p.id)
            return
        }
        let sent: Bool
        switch p.outcome {
        case .ok: sent = core.report(p.id, p.claim, outcome: "ok")
        case .failed(let why): sent = core.report(p.id, p.claim, outcome: "failed", reason: why)
        }
        if sent { clearPending(p.id) } else if loggedRejected != p.id {
            loggedRejected = p.id
            log("ai engine: the core hasn't taken the outcome of request \(p.id); trying again at each poll for up to 40 minutes")
        }
    }

    /// One plain sentence, 200 characters at most (what the core keeps).
    static func plain(_ text: String) -> String {
        let one = text.split(whereSeparator: { $0.isNewline }).joined(separator: " ")
        let clean = SetupCode.scrub(one)
        return clean.count <= 200 ? clean : String(clean.prefix(197)) + "..."
    }

    func update(_ beat: Heartbeat) throws {
        // The refusals, before anything is touched. The internet answer is
        // the core's to judge, live (it shows no button under "never"): the
        // install's own answer would be stale.
        guard layout.mode == .system else { throw AIEngineRefusal("Only the Domovoi installed on this Mac can update its AI engine.") }
        guard let first = loadRecord(), first.uninstalledAt == nil else { throw AIEngineRefusal("Domovoi isn't installed on this Mac.") }
        guard first.answers.ollama == "own" else {
            throw AIEngineRefusal("Domovoi uses the Ollama this Mac already had, so it can't update it.")
        }
        // Never an Ollama run as root: the job always names the role account.
        guard let role = first.roleAccount, !role.isEmpty else {
            throw AIEngineRefusal("Domovoi's account for its AI engine isn't recorded, so it won't start one as root.")
        }
        // What to install: the package's own pins and nothing from the request.
        let pins = try loadPins()
        if let have = first.ollamaVersion.flatMap(OllamaVersion.init), let want = OllamaVersion(pins.ollamaVersion), have >= want {
            log("ai engine: already \(have), the package's is \(want); nothing to install")
            return
        }
        // What this swap starts from: if a repair or an update changes it
        // meanwhile, the swap stops.
        let startVersion = first.ollamaVersion
        let startFolder = first.installedOllamaFolder(layout)?.standardizedFileURL.path
        let port = first.answers.ports.ollama
        let newDir = layout.ollamaDir(version: pins.ollamaVersion)

        // 0. Room for it, before anything is fetched.
        if let free = freeBytes(), free < Self.spaceNeeded {
            throw AIEngineRefusal("There isn't enough free space on this Mac for the AI engine update: it needs about \(Self.spaceNeeded / 1_000_000_000) GB free.")
        }

        // 1. Outside the lock: the download, its SHA-256 checked before it is
        // unpacked (it writes only the cache, under a name of its own).
        beat.set(AIEnginePhase.downloading)
        let tgz: URL
        let cacheEntry: URL
        do {
            let dl = Downloader(runner: runner, cache: layout.cache, log: log)
            cacheEntry = dl.path(for: pins.ollama)
            tgz = try dl.ensure(pins.ollama).url
        } catch {
            let text = "\(error)"
            if text.contains("SHA-256 mismatch") {
                throw AIEngineRefusal("The download didn't match the checksum this Domovoi expects, so it wasn't used.")
            }
            throw AIEngineRefusal(Self.plain("The AI engine couldn't be downloaded: \(text)"))
        }
        recordCacheFile(cacheEntry)

        // 2. Outside the lock: quiet. No Domovoi update or restart, no reply
        // or model download. A Domovoi update started now is not refused for us.
        // 3. The lock (the one update, repair and uninstall use), only for
        // what changes the install: waited for, bounded.
        let lock = try quietLock(beat, port: port)
        defer { lock.release() }
        guard let rec = loadRecord(), rec.uninstalledAt == nil else { throw AIEngineRefusal("Domovoi isn't installed on this Mac.") }
        guard rec.answers.ollama == "own", rec.ollamaVersion == startVersion,
              rec.installedOllamaFolder(layout)?.standardizedFileURL.path == startFolder else {
            throw AIEngineRefusal("Domovoi's AI engine changed while this update waited (a repair or an update ran), so nothing was switched. Try again.")
        }
        let store = RecordStore(url: layout.installRecord, record: rec, fileOps: fileOps)
        let oldDir = rec.installedOllamaFolder(layout)
        guard oldDir?.standardizedFileURL != newDir.standardizedFileURL else {
            throw AIEngineRefusal("The AI engine's folder for \(pins.ollamaVersion) is already the one in use.")
        }
        let jobs = jobManager(domain: rec.launchdDomain, layout: layout, runner: runner, sleeper: sleeper, fileOps: fileOps)
        if !store.record.has(.file, path: cacheEntry.path) {
            try store.update { $0.add(.init(kind: .file, path: cacheEntry.path, keep: .data, step: "ai-engine")) }
        }

        // The journal: what is about to be done, written before each risky
        // step, so a restart or a power cut in the middle can be settled
        // (`reconcile`). If it can't be written, nothing is done.
        let plistURL = layout.plist(Labels.ollama)
        var swap = AIEngineSwap(id: beat.id, claim: beat.claim, oldVersion: rec.ollamaVersion, oldFolder: oldDir?.path,
                                oldPlist: try? String(contentsOf: plistURL, encoding: .utf8),
                                newVersion: pins.ollamaVersion, newFolder: newDir.path, step: AIEngineSwap.unpacking)
        guard saveSwap(swap) else { throw AIEngineRefusal(Self.notesFailed) }

        // 4. Unpacked into its own versioned folder; the old Ollama keeps answering.
        beat.set(AIEnginePhase.unpacking)
        func discardNew() {
            try? FileManager.default.removeItem(at: newDir)
            try? store.update { $0.created.removeAll { $0.kind == .tree && $0.path == newDir.path } }
        }
        do {
            // The file may have been replaced while the lock was free.
            guard try Digest.sha256(of: tgz) == pins.ollama.sha256 else { throw HelperError("the download changed after it was checked") }
            try FileManager.default.createDirectory(at: layout.ollamaRoot, withIntermediateDirectories: true)
            try store.update { $0.add(.init(kind: .tree, path: newDir.path, keep: .program, step: "ai-engine")) }
            let tmp = layout.ollamaRoot.appendingPathComponent(".unpack")
            try? FileManager.default.removeItem(at: tmp)
            try FileManager.default.createDirectory(at: tmp, withIntermediateDirectories: false)
            // bsdtar: no absolute names or `..`, and nothing through a link
            // that leaves the folder (its own rules, man bsdtar -P).
            try runner.check(Command("/usr/bin/tar", ["--no-same-owner", "-xzf", tgz.path, "-C", tmp.path], timeout: 600), "unpacking Ollama")
            Self.dropPrivileges(in: tmp)
            try? FileManager.default.removeItem(at: newDir)
            try FileManager.default.moveItem(at: tmp, to: newDir)
            guard FileManager.default.isExecutableFile(atPath: newDir.appendingPathComponent("ollama").path) else {
                throw HelperError("no ollama at the top of the Ollama tarball")
            }
        } catch {
            try? FileManager.default.removeItem(at: layout.ollamaRoot.appendingPathComponent(".unpack"))
            discardNew()
            let said = Self.plain("The AI engine couldn't be unpacked: \(error)")
            setPending(beat.id, beat.claim, .failed(said))
            throw AIEngineRefusal(said)
        }

        // 5. The switch: the job again, for the new program; the old plist kept for the way back.
        beat.set(AIEnginePhase.switching)
        swap.step = AIEngineSwap.switching
        guard saveSwap(swap) else {
            discardNew()
            setPending(beat.id, beat.claim, .failed(Self.notesFailed))
            throw AIEngineRefusal(Self.notesFailed)
        }
        var why: String?
        do {
            let plist = try OllamaJob.plist(share: layout.share, bin: newDir.appendingPathComponent("ollama"), port: port, layout: layout,
                                            parallel: parallel, role: role)
            try jobs.install(plist, at: plistURL)
            if !answers(pins.ollamaVersion, port: port) {
                why = "The new AI engine (\(pins.ollamaVersion)) didn't answer"
            }
        } catch {
            why = "The new AI engine (\(pins.ollamaVersion)) didn't start"
        }
        // It answers: the record says so (tried again, then as a failure).
        if why == nil {
            var recorded = false
            for _ in 0..<3 where !recorded {
                do {
                    try store.update {
                        $0.ollamaVersion = pins.ollamaVersion
                        $0.ollamaFolder = newDir.path
                    }
                    recorded = true
                } catch { log("ai engine: the install record wasn't written: \(error)") }
            }
            if !recorded {
                why = "The new AI engine (\(pins.ollamaVersion)) started, but Domovoi couldn't write that down"
            }
        }
        if let why {
            log("ai engine: \(why); putting the old one back")
            let result = putBack(swap, role: role, port: port, jobs: jobs, store: store)
            let said = Self.plain(result.sentence(why))
            setPending(beat.id, beat.claim, .failed(said))
            throw AIEngineRefusal(said)
        }

        // Done: the old folder goes.
        removeOldFolder(oldDir, keeping: newDir, store: store)
        // The outcome first (it clears the journal in the same step), then the
        // side file, which a kill can leave for the next repair.
        setPending(beat.id, beat.claim, .ok)
        writeSide(rec, pins: pins)
    }

    /// The cache file joins the install record when the download lands (so
    /// an uninstall after a failed swap removes it too): only if the busy
    /// lock is free this moment; the swap's own record write covers the rest.
    func recordCacheFile(_ file: URL) {
        guard let lock = try? takeLock(layout.busyLock) else { return }
        defer { lock.release() }
        guard let rec = loadRecord(), rec.uninstalledAt == nil, !rec.has(.file, path: file.path) else { return }
        let store = RecordStore(url: layout.installRecord, record: rec, fileOps: fileOps)
        try? store.update { $0.add(.init(kind: .file, path: file.path, keep: .data, step: "ai-engine")) }
    }

    static let notesFailed = "Domovoi couldn't write its own notes on this Mac's disk (it may be full), so it didn't change the AI engine."

    /// What a swap that didn't take came to.
    enum PutBack {
        /// The old Ollama runs again.
        case old
        /// The old one could not be started (its folder is gone): the new
        /// one stays in place, as the only one there is.
        case keptNew
        /// Neither answers: the job is off, the folders are left.
        case stopped

        func sentence(_ why: String) -> String {
            switch self {
            case .old: return "\(why), so Domovoi went back to the one it had."
            case .keptNew: return "\(why), and the old one isn't there to go back to, so the new one was left in place. If voice answers don't come back in a few minutes, choose Repair in the Domovoi app."
            case .stopped: return "\(why), and the old one didn't come back, so the AI engine is off. Choose Repair in the Domovoi app."
            }
        }
    }

    /// After a swap that didn't take (or was cut off): the old job again,
    /// from the plist saved before the switch, else rendered afresh for the
    /// old folder, each only if its program is still there. The record is
    /// made to say what runs. Nothing is deleted unless the old Ollama runs
    /// again: a job is never left pointing at a missing folder.
    func putBack(_ swap: AIEngineSwap, role: String, port: Int, jobs: JobManager, store: RecordStore) -> PutBack {
        let plistURL = layout.plist(Labels.ollama)
        let newDir = URL(fileURLWithPath: swap.newFolder)
        guard isOurs(newDir) else { return .stopped }
        func serves(_ version: String?) -> Bool {
            if let version { return answers(version, port: port) }
            return OllamaProbe(http: http, runner: runner).look(port: port).versionText != nil
        }
        var candidates: [LaunchdPlist] = []
        if let text = swap.oldPlist, let p = try? LaunchdPlist(text: text), p.userName == role, p.dictionary["GroupName"] as? String == role,
           let program = p.programArguments.first, FileManager.default.isExecutableFile(atPath: program),
           isOurs(URL(fileURLWithPath: program).deletingLastPathComponent()) {
            candidates.append(p)
        }
        if let folder = swap.oldFolder, isOurs(URL(fileURLWithPath: folder)), FileManager.default.isExecutableFile(atPath: folder + "/ollama"),
           let p = try? OllamaJob.plist(share: layout.share, bin: URL(fileURLWithPath: folder).appendingPathComponent("ollama"), port: port,
                                        layout: layout, parallel: parallel, role: role) {
            candidates.append(p)
        }
        for p in candidates {
            do {
                try jobs.install(p, at: plistURL)
                if serves(swap.oldVersion) {
                    try? store.update {
                        $0.ollamaVersion = swap.oldVersion
                        $0.ollamaFolder = swap.oldFolder
                    }
                    try? FileManager.default.removeItem(at: newDir)
                    try? store.update { $0.created.removeAll { $0.kind == .tree && $0.path == newDir.path } }
                    return .old
                }
            } catch { log("ai engine: the old job didn't start again: \(error)") }
        }
        // No old one to start. If the new program is there, leave it running.
        if candidates.isEmpty, FileManager.default.isExecutableFile(atPath: newDir.appendingPathComponent("ollama").path) {
            if let p = try? OllamaJob.plist(share: layout.share, bin: newDir.appendingPathComponent("ollama"), port: port, layout: layout,
                                            parallel: parallel, role: role), (try? jobs.install(p, at: plistURL)) != nil {
                try? store.update {
                    $0.ollamaVersion = swap.newVersion
                    $0.ollamaFolder = swap.newFolder
                }
                return .keptNew
            }
        }
        // Nothing may be left crash-looping.
        try? jobs.bootout(Labels.ollama)
        return .stopped
    }

    /// The old Ollama's folder, and its record entry: only a folder directly
    /// inside Domovoi's own `ollama` folder, never a link.
    func removeOldFolder(_ old: URL?, keeping newDir: URL, store: RecordStore) {
        guard let old, old.standardizedFileURL != newDir.standardizedFileURL else { return }
        let std = old.standardizedFileURL
        guard std.deletingLastPathComponent().path == layout.ollamaRoot.standardizedFileURL.path,
              (try? FileManager.default.destinationOfSymbolicLink(atPath: std.path)) == nil else { return }
        try? FileManager.default.removeItem(at: std)
        try? store.update { $0.created.removeAll { $0.kind == .tree && $0.path == old.path } }
    }

    /// A folder the journal names is only touched if it is a folder directly
    /// inside Domovoi's own `ollama` folder and not a link (the journal is
    /// root's, but nothing it says is trusted further than that).
    func isOurs(_ url: URL) -> Bool {
        let std = url.standardizedFileURL
        guard std.deletingLastPathComponent().path == layout.ollamaRoot.standardizedFileURL.path else { return false }
        return (try? FileManager.default.destinationOfSymbolicLink(atPath: std.path)) == nil
    }

    /// The first of the three answers that isn't 0 or missing: the "important
    /// usage" capacity answers 0 in a process with no GUI session (a root
    /// daemon), so the plain capacity, then statfs, stand behind it.
    static func pick(important: Int64?, plain: Int64?, statfs: Int64?) -> Int64? {
        [important, plain, statfs].compactMap { $0 }.first { $0 > 0 }
    }

    static func freeSpace(at url: URL) -> Int64? {
        let v = try? url.resourceValues(forKeys: [.volumeAvailableCapacityForImportantUsageKey, .volumeAvailableCapacityKey])
        var fs = statfs()
        let viaStatfs: Int64? = statfs(url.path, &fs) == 0 ? Int64(fs.f_bavail) * Int64(fs.f_bsize) : nil
        return pick(important: v?.volumeAvailableCapacityForImportantUsage, plain: v?.volumeAvailableCapacity.map(Int64.init), statfs: viaStatfs)
    }

    /// Whether `version` answers on the port within `answerWait`.
    func answers(_ version: String, port: Int) -> Bool {
        let probe = OllamaProbe(http: http, runner: runner)
        let start = sleeper.now()
        while sleeper.now().timeIntervalSince(start) < answerWait {
            if probe.look(port: port).versionText == version { return true }
            sleeper.sleep(1)
        }
        return probe.look(port: port).versionText == version
    }

    // ─── a swap a restart cut off ──────────────────────────────────────

    func saveSwap(_ swap: AIEngineSwap) -> Bool {
        guardStore.modify { $0.swap = swap }
    }

    /// At the helper's start: what a restart or a power cut left, settled
    /// under the busy lock. A claim with no swap step (the helper was killed
    /// during the download or a wait) only has to be told "cut off, nothing
    /// changed". A swap in the journal either finished (the job runs the new
    /// folder and it answers: the record and the old folder catch up), or
    /// never touched the job (only its new folder goes), or is undone (the old
    /// job and folder back, the new one removed); a job that runs neither
    /// folder was changed by someone else (a repair): nothing is touched. How
    /// it ended is only written down here (`pending`): it is told to the core
    /// by `flushPending`, once the listener check passes, outside the lock.
    /// Leftover `.unpack` and `.part-*` files go. false: the lock was busy,
    /// try again.
    func reconcile() -> Bool {
        var g = guardStore.load()
        if let a = g.active, g.swap == nil {
            setPending(a.id, a.claim, .failed("The update was cut off (the Mac or Domovoi restarted) before anything changed."))
            g = guardStore.load()
        }
        let fm = FileManager.default
        let unpack = layout.ollamaRoot.appendingPathComponent(".unpack")
        let cacheNames = (try? fm.contentsOfDirectory(atPath: layout.cache.path)) ?? []
        let leftovers = fm.fileExists(atPath: unpack.path) || cacheNames.contains(where: Downloader.isLeftover)
        guard g.swap != nil || leftovers else { return true }
        guard let lock = try? takeLock(layout.busyLock) else {
            logOnce("ai engine: waiting for Domovoi's other work to finish before tidying up a cut-off update")
            return false
        }
        defer { lock.release() }
        if let swap = g.swap { settle(swap) }
        try? fm.removeItem(at: unpack)
        Downloader.removeLeftovers(in: layout.cache)
        return true
    }

    func settle(_ swap: AIEngineSwap) {
        let said: AIEngineOutcome
        let newDir = URL(fileURLWithPath: swap.newFolder)
        guard isOurs(newDir) else {
            log("ai engine: the journal names a folder that isn't Domovoi's own AI engine folder; ignoring it")
            setPending(swap.id, swap.claim, .failed("The update was cut off, and what Domovoi had written down about it couldn't be trusted, so nothing was changed. Choose Repair in the Domovoi app."))
            return
        }
        let plist = (try? String(contentsOf: layout.plist(Labels.ollama), encoding: .utf8)).flatMap { try? LaunchdPlist(text: $0) }
        let program = plist?.programArguments.first.map { URL(fileURLWithPath: $0).deletingLastPathComponent().standardizedFileURL.path }
        let newPath = newDir.standardizedFileURL.path
        let oldPath = swap.oldFolder.map { URL(fileURLWithPath: $0).standardizedFileURL.path }
        let runsNew = program == newPath
        let runsOld = oldPath != nil && program == oldPath
        /// The new folder goes, unless the job runs it; the record forgets it.
        func dropNew(_ store: RecordStore?) {
            guard !runsNew else { return }
            try? FileManager.default.removeItem(at: newDir)
            try? store?.update { $0.created.removeAll { $0.kind == .tree && $0.path == newDir.path } }
        }
        if let rec = loadRecord(), rec.uninstalledAt == nil, layout.mode == .system, rec.answers.ollama == "own",
           let role = rec.roleAccount, !role.isEmpty {
            let port = rec.answers.ports.ollama
            let store = RecordStore(url: layout.installRecord, record: rec, fileOps: fileOps)
            let jobs = jobManager(domain: rec.launchdDomain, layout: layout, runner: runner, sleeper: sleeper, fileOps: fileOps)
            if program != nil, !runsNew, !runsOld {
                // A repair (or another update) put its own Ollama in since: it is not ours to touch.
                dropNew(store)
                log("ai engine: an update was cut off, and the job runs another Ollama now; nothing was changed")
                said = .failed("The update was cut off, and a repair has put its own AI engine in since, so nothing more was done.")
            } else if swap.step == AIEngineSwap.unpacking {
                // The job was never changed: only the new folder (and the unpack) is left.
                dropNew(store)
                try? FileManager.default.removeItem(at: layout.ollamaRoot.appendingPathComponent(".unpack"))
                log("ai engine: an update was cut off before it switched; nothing changed")
                said = .failed("The update was cut off (the Mac or Domovoi restarted) before it switched, so nothing changed.")
            } else if runsNew, answers(swap.newVersion, port: port) {
                // It had worked: the rest of it, then.
                try? store.update {
                    $0.ollamaVersion = swap.newVersion
                    $0.ollamaFolder = swap.newFolder
                }
                removeOldFolder(swap.oldFolder.map { URL(fileURLWithPath: $0) }, keeping: newDir, store: store)
                if let pins = try? loadPins() { writeSide(store.record, pins: pins) }
                log("ai engine: finished the update to \(swap.newVersion) that a restart cut off")
                said = .ok
            } else {
                let result = putBack(swap, role: role, port: port, jobs: jobs, store: store)
                log("ai engine: an update was cut off during the switch: \(result)")
                said = .failed(Self.plain(result.sentence("The update was cut off during the switch (the Mac or Domovoi restarted)")))
            }
        } else {
            dropNew(nil)
            said = .failed("The update was cut off, and Domovoi isn't set up here any more.")
        }
        // Told to the core later, outside the lock (`flushPending`).
        setPending(swap.id, swap.claim, said)
    }

    /// The busy lock, once Domovoi is not updating or restarting and no
    /// reply or model download is going on. Both waits are bounded, each on
    /// its own: a Domovoi update or restart for `updateWait`; a reply or a
    /// download for `quietWait`, after which the update stops (it never
    /// switches in the middle of one).
    func quietLock(_ beat: Heartbeat, port: Int) throws -> BusyLock {
        var clock = QuietClock()
        for _ in 0..<4 {
            try waitForQuiet(beat, port: port, clock: &clock)
            let lock = try lockWhenFree(beat)
            // The lock is the last word: nothing may have begun since.
            if !ollamaBusy(port: port) { return lock }
            lock.release()
            clock.replySince = clock.replySince ?? sleeper.now()
        }
        throw AIEngineRefusal("A reply or a model download kept starting, so the AI engine wasn't switched. Try again when it is quiet.")
    }

    struct QuietClock {
        var updateSince: Date?
        var replySince: Date?
    }

    /// The busy lock, waited for (bounded): "waiting-update" while it is
    /// held, and while the core says Domovoi is updating or restarting. The
    /// core is asked first, so the lock isn't taken every 5 seconds while
    /// Domovoi is busy.
    func lockWhenFree(_ beat: Heartbeat) throws -> BusyLock {
        let start = sleeper.now()
        while true {
            if core.state()?.busy == false, let lock = try? takeLock(layout.busyLock) {
                if core.state()?.busy == false { return lock }
                lock.release()
            }
            beat.set(AIEnginePhase.waitingUpdate)
            if sleeper.now().timeIntervalSince(start) >= updateWait {
                throw AIEngineRefusal("Domovoi was busy with an update or repair for too long, so the AI engine wasn't updated. Try again later.")
            }
            sleeper.sleep(5)
        }
    }

    /// Waits while Domovoi itself updates or restarts (the core's `busy`),
    /// then while a reply or a model download runs. The two waits have their
    /// own clocks; a reply still going after `quietWait` stops the update.
    func waitForQuiet(_ beat: Heartbeat, port: Int, clock: inout QuietClock) throws {
        while true {
            let now = sleeper.now()
            // A core that doesn't answer is not a quiet one.
            if core.state()?.busy != false {
                let since = clock.updateSince ?? now
                clock.updateSince = since
                if now.timeIntervalSince(since) >= updateWait {
                    throw AIEngineRefusal("Domovoi kept updating or restarting (or didn't answer), so the AI engine wasn't switched. Try again later.")
                }
                beat.set(AIEnginePhase.waitingUpdate)
                sleeper.sleep(5)
                continue
            }
            clock.updateSince = nil
            if ollamaBusy(port: port) {
                let since = clock.replySince ?? now
                clock.replySince = since
                if now.timeIntervalSince(since) >= quietWait {
                    throw AIEngineRefusal("A reply or a model download was still going after \(Self.inWords(quietWait)), so the AI engine wasn't switched (it never switches in the middle of one). Try again when it is quiet.")
                }
                beat.set(AIEnginePhase.waiting)
                sleeper.sleep(5)
                continue
            }
            clock.replySince = nil
            return
        }
    }

    /// A model being downloaded (a partly written blob touched lately), or a
    /// reply going out (a connection to Ollama that sent more in the
    /// sample), the Linux script's own two signs.
    func ollamaBusy(port: Int) -> Bool {
        let blobs = layout.ollamaModels.appendingPathComponent("blobs")
        let names = (try? FileManager.default.contentsOfDirectory(atPath: blobs.path)) ?? []
        for n in names where n.contains("-partial") {
            let m = (try? FileManager.default.attributesOfItem(atPath: blobs.appendingPathComponent(n).path))?[.modificationDate] as? Date
            if let m, Date().timeIntervalSince(m) < partialFresh { return true }
        }
        let a = traffic(port: port)
        sleeper.sleep(quietSample)
        let b = traffic(port: port)
        return b.contains { key, sent in (a[key]).map { sent > $0 } ?? false }
    }

    /// Bytes each established connection to Ollama's port has sent so far
    /// (`netstat -anb -p tcp`: local, foreign, state, then bytes in and out).
    func traffic(port: Int) -> [String: Int] {
        guard let r = try? runner.run(Command("/usr/sbin/netstat", ["-anb", "-p", "tcp"], timeout: 10)), r.ok else { return [:] }
        var out: [String: Int] = [:]
        for line in r.stdout.split(separator: "\n") {
            let f = line.split(separator: " ", omittingEmptySubsequences: true)
            guard f.count >= 8, f[0].hasPrefix("tcp"), f[3].hasSuffix(".\(port)"), f[5] == "ESTABLISHED",
                  let sent = Int(f[f.count - 1]) else { continue }
            out["\(f[3]) \(f[4])"] = sent
        }
        return out
    }

    /// side.json again, as the install writes it (best effort: the swap has
    /// worked either way).
    func writeSide(_ rec: InstallRecord, pins: Pins) {
        guard let build = PinnedRelease.build(share: layout.share, trust: trust) else { return }
        do {
            let engine = HostFiles.aiEngineVersion(mode: layout.mode, ollama: .own, internet: rec.answers.internet, pins: pins)
            let data = try HostFiles.sideJSON(version: build.version, commit: build.commit, at: sleeper.now(), updates: layout.mode == .system,
                                              cardHelper: layout.mode == .system, aiEngine: engine)
            let lima = Lima(limactl: layout.limactl.path, limaHome: layout.limaHome.path, home: layout.jobHome.path, runner: runner, runAs: rec.roleAccount)
            let r = try lima.shell(Names.instance, ["sudo", "sh", "-c", HostFiles.guestWriteScript(path: HostFiles.sideFile)], stdin: data)
            if !r.ok { log("ai engine: side.json not rewritten: \(r.tail)") }
        } catch {
            log("ai engine: side.json not rewritten: \(error)")
        }
    }
}

/// Says the current phase to the core when it changes and again every
/// `every` seconds (on its own queue, so a long download still reports).
final class Heartbeat {
    let core: AIEngineCore
    let id: String
    let claim: String
    let every: Double
    let lock = NSLock()
    var phase: String?
    var timer: DispatchSourceTimer?

    init(core: AIEngineCore, id: String, claim: String, every: Double) {
        self.core = core
        self.id = id
        self.claim = claim
        self.every = every
    }

    func start() {
        let t = DispatchSource.makeTimerSource(queue: DispatchQueue(label: "com.domovoi.mac.helper.ai-engine.beat"))
        t.schedule(deadline: .now() + every, repeating: every)
        t.setEventHandler { [weak self] in
            guard let self, let p = self.current() else { return }
            self.core.report(self.id, self.claim, phase: p)
        }
        t.resume()
        timer = t
    }

    func stop() {
        timer?.cancel()
        timer = nil
    }

    func current() -> String? { lock.lock(); defer { lock.unlock() }; return phase }

    /// A new step (or the same one again: a wait says it each time round).
    func set(_ p: String) {
        lock.lock()
        let changed = phase != p
        phase = p
        lock.unlock()
        if changed { core.report(id, claim, phase: p) }
    }
}


extension AIEngineUpdater {
    /// Nothing an archive unpacks may run with another's rights or be
    /// changed by another: setuid, setgid and group/other write bits go,
    /// links are left alone.
    static func dropPrivileges(in dir: URL) {
        var paths = [dir.path]
        if let e = FileManager.default.enumerator(atPath: dir.path) {
            while let r = e.nextObject() as? String { paths.append(dir.appendingPathComponent(r).path) }
        }
        for p in paths {
            var st = stat()
            guard lstat(p, &st) == 0, st.st_mode & S_IFMT != S_IFLNK else { continue }
            let mode = st.st_mode & 0o7777
            let safe = mode & ~mode_t(0o4000 | 0o2000 | 0o020 | 0o002)
            if safe != mode { chmod(p, safe) }
        }
    }
}

/// What the helper remembers between requests, in root's own state folder
/// (`state/ai-engine.json`): the last request ids handled, the back-off after
/// failures, the pin they were for, the swaps of the last day, and a pinned
/// download that failed its checksum.
public struct AIEngineGuardState: Codable, Equatable {
    public var handled: [String] = []
    public var failures = 0
    public var backoffUntil: Date?
    /// The last failed swap's reason (said when a request comes during the back-off).
    public var lastFailure: String?
    public var pin: String?
    public var swaps: [Date] = []
    /// The swap under way, written before each risky step (`reconcile`).
    public var swap: AIEngineSwap?
    /// The request this helper has claimed and not yet finished: written right
    /// after the claim, so a helper killed during the download or a wait
    /// (no swap step yet) still knows what to tell the core.
    public var active: AIEngineClaim?
    /// How a claimed request ended, kept until the core has been told
    /// (`flushPending`): the VM may still be booting when the helper starts.
    public var pending: AIEnginePending?
    public init() {}
}

public struct AIEngineClaim: Codable, Equatable {
    public var id: String
    public var claim: String
    public var at: Date
}

public struct AIEnginePending: Codable, Equatable {
    public var id: String
    public var claim: String
    public var ok: Bool
    public var reason: String?
    public var at: Date
    public var outcome: AIEngineOutcome { ok ? .ok : .failed(reason ?? "The update didn't finish.") }
}

/// A swap under way: enough to finish it or undo it after a restart.
public struct AIEngineSwap: Codable, Equatable {
    public static let unpacking = "unpacking"
    public static let switching = "switching"
    public var id: String
    public var claim: String
    public var oldVersion: String?
    public var oldFolder: String?
    /// The job file as it was, text, to put back.
    public var oldPlist: String?
    public var newVersion: String
    public var newFolder: String
    /// `unpacking`: nothing about the job changed yet. `switching`: it may have.
    public var step: String
}

final class AIEngineGuard {
    let url: URL
    let fileOps: FileOps
    init(url: URL, fileOps: FileOps) {
        self.url = url
        self.fileOps = fileOps
    }

    func load() -> AIEngineGuardState {
        let dec = JSONDecoder()
        dec.dateDecodingStrategy = .iso8601
        guard let d = try? Data(contentsOf: url), d.count < 256 * 1024, let s = try? dec.decode(AIEngineGuardState.self, from: d) else {
            return AIEngineGuardState()
        }
        return s
    }

    /// A repair or install is about to settle the Ollama: a swap or a claim
    /// the helper hadn't finished is over, and what the core is to be told
    /// is kept for the helper to say later.
    func supersede(by who: String, now: Date) {
        modify { g in
            let id = g.swap.map { ($0.id, $0.claim) } ?? g.active.map { ($0.id, $0.claim) }
            guard let (rid, claim) = id else { return }
            g.pending = AIEnginePending(id: rid, claim: claim, ok: false,
                                        reason: "The AI engine update was cut off by \(who), so nothing more was done.", at: now)
            g.swap = nil
            g.active = nil
        }
    }

    /// Load, change and save, as one step under an flock on the sibling
    /// `ai-engine.lock` (root's, 0600): the helper and a repair's
    /// `supersede` both write this file, and neither may overwrite the other
    /// with what it loaded earlier. false: the lock or the write failed.
    @discardableResult
    func modify(_ body: (inout AIEngineGuardState) -> Void) -> Bool {
        let lockURL = url.deletingPathExtension().appendingPathExtension("lock")
        let fd = open(lockURL.path, O_RDWR | O_CREAT | O_NOFOLLOW | O_CLOEXEC, 0o600)
        guard fd >= 0 else { return false }
        defer { close(fd) }
        guard flock(fd, LOCK_EX) == 0 else { return false }
        defer { flock(fd, LOCK_UN) }
        var g = load()
        body(&g)
        return save(g)
    }

    /// Whether it was written (a full disk says no).
    @discardableResult
    func save(_ s: AIEngineGuardState) -> Bool {
        let enc = JSONEncoder()
        enc.dateEncodingStrategy = .iso8601
        enc.outputFormatting = [.sortedKeys]
        guard FileManager.default.fileExists(atPath: url.deletingLastPathComponent().path), let d = try? enc.encode(s) else { return false }
        do { try fileOps.writeAtomically(d, to: url, mode: 0o600) } catch { return false }
        return true
    }
}
