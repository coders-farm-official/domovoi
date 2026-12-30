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

    public init(http: HTTPClient, port: Int) {
        self.http = http
        base = "http://127.0.0.1:\(port)/v1/mac/ai-engine"
    }

    public func state() -> AIEngineState? {
        guard let r = http.get(base, timeout: 5), r.status == 200 else { return nil }
        return AIEngineState.decode(r.body)
    }

    /// The token, or nil: someone else took it, it is gone, or nothing answered.
    public func claim(_ id: String) -> String? {
        guard let body = try? JSONSerialization.data(withJSONObject: ["request_id": id]),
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
        guard let body = try? JSONSerialization.data(withJSONObject: obj) else { return false }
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
    /// The back-off already said in the log (once each, not every 30 s).
    var loggedBackoff: Date?
    public var takeLock: (URL) throws -> BusyLock = { try BusyLock($0, what: "AI engine update") }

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
        let record = layout.installRecord
        loadRecord = { try? RecordStore.load(record) }
    }

    /// Whether a failed swap's back-off is still running. The service still
    /// asks the core during one (an at-pin request is answered at once);
    /// only a claim that would swap is skipped.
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

    /// One look at the core: with a waiting request, and Domovoi not busy,
    /// claim it and do it. nil when there was nothing to do (or the claim
    /// was lost: nothing runs).
    ///
    /// Anything on loopback can answer as the core while the VM is down. It
    /// can't choose what is installed, but it must not make the helper
    /// download, restart and roll back for ever, so before claiming: a
    /// request id is handled once; the installed Ollama at or above the pin
    /// is nothing to do; a failed swap backs off (15 min, doubling, 6 h at
    /// most, reset by a new pin); and at most 6 swaps a day.
    @discardableResult
    public func pollOnce() -> AIEngineOutcome? {
        guard let state = core.state(), let request = state.request, !state.busy else { return nil }
        var g = guardStore.load()
        let now = sleeper.now()
        if g.handled.contains(request.id) {
            log("ai engine: request \(request.id) was handled before; not again")
            return nil
        }
        if let pins = try? loadPins() {
            if g.pin != pins.ollamaVersion {
                g.pin = pins.ollamaVersion
                g.failures = 0
                g.backoffUntil = nil
                g.badSHA = nil
            }
            if let have = loadRecord()?.ollamaVersion.flatMap(OllamaVersion.init), let want = OllamaVersion(pins.ollamaVersion), have >= want {
                // Nothing to do, so it costs nothing: claimed and said at once, even
                // during a back-off, and counted toward neither it nor the daily cap.
                guard let token = core.claim(request.id) else {
                    log("ai engine: request \(request.id) was taken or is gone")
                    return nil
                }
                log("ai engine: already \(have), the package's is \(want); told the core it is done")
                g.handled = Array((g.handled + [request.id]).suffix(20))
                guardStore.save(g)
                for attempt in 0..<5 {
                    if core.report(request.id, token, outcome: "ok") { break }
                    if attempt < 4 { sleeper.sleep(5) }
                }
                return .ok
            }
        }
        if let until = g.backoffUntil, now < until {
            if loggedBackoff != until {
                loggedBackoff = until
                log("ai engine: backing off after a failed update until \(HostFiles.iso(until))")
            }
            return nil
        }
        g.swaps = g.swaps.filter { now.timeIntervalSince($0) < 86400 }
        if g.swaps.count >= Self.swapsPerDay {
            log("ai engine: \(Self.swapsPerDay) updates were tried in the last day; not another")
            return nil
        }
        guard let token = core.claim(request.id) else {
            log("ai engine: request \(request.id) was taken or is gone")
            return nil
        }
        log("ai engine: claimed request \(request.id)")
        g.handled = Array((g.handled + [request.id]).suffix(20))
        g.swaps.append(now)
        guardStore.save(g)
        let outcome = perform(request.id, claim: token)
        var after = guardStore.load()
        switch outcome {
        case .ok:
            log("ai engine: updated")
            after.failures = 0
            after.backoffUntil = nil
            after.badSHA = nil
        case .failed(let why):
            log("ai engine: not updated: \(why)")
            after.failures += 1
            let wait = min(Self.backoffFirst * pow(2, Double(after.failures - 1)), Self.backoffMax)
            after.backoffUntil = sleeper.now().addingTimeInterval(wait)
        }
        guardStore.save(after)
        return outcome
    }

    public static let swapsPerDay = 6
    public static let backoffFirst: Double = 15 * 60
    public static let backoffMax: Double = 6 * 3600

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
        for attempt in 0..<5 {
            let sent: Bool
            switch outcome {
            case .ok: sent = core.report(id, claim, outcome: "ok")
            case .failed(let why): sent = core.report(id, claim, outcome: "failed", reason: why)
            }
            if sent { break }
            if attempt < 4 { sleeper.sleep(5) }
        }
        return outcome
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

        // 1. Outside the lock: the download, its SHA-256 checked before it is
        // unpacked (it writes only the cache, never the install record).
        beat.set(AIEnginePhase.downloading)
        let tgz: URL
        let cacheEntry: URL
        let g0 = guardStore.load()
        if g0.badSHA == pins.ollama.sha256, let until = g0.backoffUntil, sleeper.now() < until {
            throw AIEngineRefusal("That download already failed its checksum a short while ago, so it won't be fetched again yet.")
        }
        do {
            let dl = Downloader(runner: runner, cache: layout.cache, log: log)
            cacheEntry = dl.path(for: pins.ollama)
            tgz = try dl.ensure(pins.ollama).url
        } catch {
            let text = "\(error)"
            if text.contains("SHA-256 mismatch") {
                var g = guardStore.load()
                g.badSHA = pins.ollama.sha256
                guardStore.save(g)
                throw AIEngineRefusal("The download didn't match the checksum this Domovoi expects, so it wasn't used.")
            }
            throw AIEngineRefusal(Self.plain("The AI engine couldn't be downloaded: \(text)"))
        }

        // 2. Outside the lock: quiet. No Domovoi update or restart, no reply
        // or model download. A Domovoi update started now is not refused for us.
        try waitForQuiet(beat, port: port)

        // 3. The lock (the one update, repair and uninstall use), only for
        // what changes the install: waited for, bounded.
        let lock = try lockWhenFree(beat)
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
            throw AIEngineRefusal(Self.plain("The AI engine couldn't be unpacked: \(error)"))
        }

        // 4. The switch: the job again, for the new program; the old plist kept for the way back.
        beat.set(AIEnginePhase.switching)
        let plistURL = layout.plist(Labels.ollama)
        let oldPlist = (try? String(contentsOf: plistURL, encoding: .utf8)).flatMap { try? LaunchdPlist(text: $0) }
        let probe = OllamaProbe(http: http, runner: runner)
        func answers(_ version: String) -> Bool {
            let start = sleeper.now()
            while sleeper.now().timeIntervalSince(start) < answerWait {
                if probe.look(port: port).versionText == version { return true }
                sleeper.sleep(1)
            }
            return probe.look(port: port).versionText == version
        }
        var why: String?
        do {
            let plist = try OllamaJob.plist(share: layout.share, bin: newDir.appendingPathComponent("ollama"), port: port, layout: layout,
                                            parallel: parallel, role: role)
            try jobs.install(plist, at: plistURL)
            if !answers(pins.ollamaVersion) {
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
                try? store.update {
                    $0.ollamaVersion = rec.ollamaVersion
                    $0.ollamaFolder = rec.ollamaFolder
                }
            }
        }
        if let why {
            log("ai engine: \(why); putting the old one back")
            var back = false
            if let old = oldPlist, old.userName == role, old.dictionary["GroupName"] as? String == role {
                do {
                    try jobs.install(old, at: plistURL)
                    back = rec.ollamaVersion.map(answers) ?? (probe.look(port: port).versionText != nil)
                } catch { log("ai engine: the old job didn't start again: \(error)") }
            }
            if !back {
                // Nothing may be left crash-looping.
                try? jobs.bootout(Labels.ollama)
            }
            discardNew()
            throw AIEngineRefusal(back ? "\(why), so Domovoi went back to the one it had."
                                       : "\(why), and the old one didn't come back: restart Domovoi from its menu.")
        }

        // Done: the old folder goes.
        if let old = oldDir, old.standardizedFileURL != newDir.standardizedFileURL {
            let std = old.standardizedFileURL
            if std.deletingLastPathComponent().path == layout.ollamaRoot.standardizedFileURL.path,
               (try? FileManager.default.destinationOfSymbolicLink(atPath: std.path)) == nil {
                try? FileManager.default.removeItem(at: std)
                try? store.update { $0.created.removeAll { $0.kind == .tree && $0.path == old.path } }
            }
        }
        writeSide(rec, pins: pins)
    }

    /// The busy lock, waited for (bounded): "waiting-update" while it is
    /// held, and while the core says Domovoi is updating or restarting (the
    /// lock is let go of for that wait, so nothing is held for long).
    func lockWhenFree(_ beat: Heartbeat) throws -> BusyLock {
        let start = sleeper.now()
        while true {
            var lock: BusyLock?
            do { lock = try takeLock(layout.busyLock) } catch { lock = nil }
            if let l = lock {
                if core.state()?.busy == false { return l }
                lock = nil
            }
            beat.set(AIEnginePhase.waitingUpdate)
            if sleeper.now().timeIntervalSince(start) >= updateWait {
                throw AIEngineRefusal("Domovoi was busy with an update or repair for too long, so the AI engine wasn't updated. Try again later.")
            }
            sleeper.sleep(5)
        }
    }

    /// Waits while Domovoi itself updates or restarts (the core's `busy`),
    /// then while a reply or a model download runs; the second wait is
    /// bounded and goes ahead after `quietWait`, as the Linux script does.
    func waitForQuiet(_ beat: Heartbeat, port: Int) throws {
        let start = sleeper.now()
        while true {
            let elapsed = sleeper.now().timeIntervalSince(start)
            // A core that doesn't answer is not a quiet one.
            if core.state()?.busy != false {
                if elapsed >= updateWait {
                    throw AIEngineRefusal("Domovoi kept updating or restarting (or didn't answer), so the AI engine wasn't switched. Try again later.")
                }
                beat.set(AIEnginePhase.waitingUpdate)
                sleeper.sleep(5)
                continue
            }
            if ollamaBusy(port: port) {
                if elapsed >= quietWait {
                    log("ai engine: Ollama is still busy after \(Int(quietWait)) s; switching anyway")
                    return
                }
                beat.set(AIEnginePhase.waiting)
                sleeper.sleep(5)
                continue
            }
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
    public var pin: String?
    public var swaps: [Date] = []
    public var badSHA: String?
    public init() {}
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
        guard let d = try? Data(contentsOf: url), d.count < 64 * 1024, let s = try? dec.decode(AIEngineGuardState.self, from: d) else {
            return AIEngineGuardState()
        }
        return s
    }

    func save(_ s: AIEngineGuardState) {
        let enc = JSONEncoder()
        enc.dateEncodingStrategy = .iso8601
        enc.outputFormatting = [.sortedKeys]
        guard FileManager.default.fileExists(atPath: url.deletingLastPathComponent().path), let d = try? enc.encode(s) else { return }
        try? fileOps.writeAtomically(d, to: url, mode: 0o600)
    }
}
