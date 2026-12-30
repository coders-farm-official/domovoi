import CryptoKit
import Foundation

/// The answers and inputs of one install run.
public struct InstallOptions {
    public var layout: Layout
    public var ports: Ports
    public var ollama: OllamaChoice
    public var internet: String
    public var tier: Tier
    public var size: VMSize
    public var mediaRoot: String
    public var mediaNames: [String]
    public var timezone: String?
    /// The `mac/` folder: vm/domovoi.yaml, launchd/*.plist, installer/pins.conf.
    public var share: URL
    public var provision: ProvisionSource?
    /// Folders holding already-verified downloads (user mode).
    public var seedCache: [URL] = []
    /// An Ollama models folder to copy (clone) into Domovoi's, when that is
    /// empty, instead of pulling several GB (user mode).
    public var seedModels: URL?
    public var launchdDomain: String
    /// The commit the Mac side was built from, for side.json.
    public var commit: String?
    /// The Mac side's version, for side.json: the package's (share/build.json)
    /// in the system install, so an update's repair reports the new one.
    public var macVersion: String = Names.macSideVersion
    /// Stop after this step (tests; `--stop-after`).
    public var stopAfter: String?
    /// The account that runs the jobs and owns the VM: the role account in
    /// the system install, nil (the signed-in user) in the user mode.
    public var role: String? = nil
    /// The account that ran Setup (the system install): it owns the media
    /// folders Setup makes, so the household can put files in them.
    public var mediaOwner: String? = nil
    /// Domovoi's own Ollama's OLLAMA_NUM_PARALLEL (``OllamaParallel``), from
    /// this Mac's memory; read again on every run, so a repair or an update
    /// writes it into a job installed before it existed.
    public var ollamaParallel: Int = OllamaParallel.forMac(memoryBytes: Machine.memoryBytes())
    /// "Keep this Mac awake" (system install): nil leaves the power settings alone.
    public var keepAwake: Bool? = nil
    /// "Start after a power failure" (system install, desktop Macs): nil leaves it alone.
    /// Turned on only while FeatureGates.startAfterPowerFailure is on.
    public var startAfterPowerFailure: Bool? = nil
    /// A house identity backup to restore (S3-4; IdentityBackup): its
    /// bytes, read once by the helper. Not part of the answers (never in
    /// the install record).
    public var restoreIdentity: Data? = nil
    /// How the helper was asked about an offline kit (--kit DIR, --no-kit,
    /// or neither: it looks in /Volumes). The system install resolves it
    /// into `kit` before the run (KitSetup.resolve).
    public var kitRequest: KitSetup.Request = .off
    /// The offline kit this run installs from (OfflineKit.swift), checked:
    /// the Mac's pinned files and the AI models come from it, Lima shares it
    /// into the VM read-only, provision.sh runs --offline-kit, and nothing
    /// reaches the internet. Nil: an install with internet.
    public var kit: KitSource? = nil
    /// `install --repair`: the saved answers (the words of a kit refusal).
    public var isRepair = false
    /// A repair keeps Domovoi's own Ollama as it is when it answers at or
    /// above the minimum (the AI engine is updated by its own button, never
    /// by a Domovoi update; docs/LINUX_HOST.md, "The AI engine on a Mac
    /// host"). On for `--repair` unless `--ai-engine pin` was given; a fresh
    /// install always installs the pin.
    public var keepOllama = false
    /// An update's repair (`--repair` with no --for-uid): a media folder
    /// MediaGuard refuses doesn't stop it (R7F-HOSTS-4, owner decision
    /// 2026-11-30). The media step's changes and the VM settings' rewrite
    /// are skipped (the VM keeps the folders it shares now), the rest runs,
    /// and the refusal is kept in the record for the installed page and the
    /// menu. A first install and a Setup-page Repair still refuse.
    public var mediaRefusalWarns = false

    public init(layout: Layout, ports: Ports, ollama: OllamaChoice, internet: String, tier: Tier, size: VMSize,
                mediaRoot: String, mediaNames: [String], timezone: String?, share: URL, provision: ProvisionSource?,
                launchdDomain: String) {
        self.layout = layout
        self.ports = ports
        self.ollama = ollama
        self.internet = internet
        self.tier = tier
        self.size = size
        self.mediaRoot = mediaRoot
        self.mediaNames = mediaNames
        self.timezone = timezone
        self.share = share
        self.provision = provision
        self.launchdDomain = launchdDomain
    }

    public var media: [MediaMount] {
        mediaNames.map { MediaMount(name: $0, hostPath: (mediaRoot as NSString).appendingPathComponent($0)) }
    }

    public var answers: InstallRecord.Answers {
        InstallRecord.Answers(internet: internet, tier: tier, ollama: ollama.label, mediaRoot: mediaRoot, media: media,
                              ports: ports, size: size, timezone: timezone, keepAwake: keepAwake,
                              startAfterPowerFailure: startAfterPowerFailure)
    }

    public func check() throws {
        guard ["always", "sometimes", "never"].contains(internet) else { throw HelperError("--internet is always, sometimes or never") }
        try ports.check(for: layout.mode, ownOllama: ollama == .own)
        if case .existing(let p) = ollama, p == ports.web || p == ports.core { throw HelperError("the Ollama port can't be the web or core port") }
        if kit != nil, case .existing = ollama {
            throw HelperError("An install from an offline kit runs Domovoi's own Ollama, with the AI models from the stick: quit the Ollama on this Mac, then run Setup again")
        }
        if case .own = ollama, layout.mode == .user, Ports.reserved.contains(ports.ollama) {
            throw HelperError("the user mode can't run its Ollama on \(ports.ollama)")
        }
        guard mediaRoot.hasPrefix("/") else { throw HelperError("the media folder must be an absolute path") }
        if layout.mode == .system {
            guard role != nil else { throw HelperError("the system install needs its role account") }
            // By its path (R7-SUPPLY2-1); what is on disk is checked when
            // the media step opens it (MediaGuard.open).
            if let why = MediaGuard.pathProblem(mediaRoot, layout: layout) { throw HelperError(why) }
        }
        if layout.mode == .user {
            let root = layout.root.path
            guard mediaRoot == root || mediaRoot.hasPrefix(root + "/") else {
                throw HelperError("in the user mode the media folder must be inside the prefix (\(root))")
            }
        }
        _ = try LimaTemplate.render(template: "{{MOUNTS}}\n{{CPUS}}{{MEMORY}}{{DISK}}{{IMAGE_LOCATION}}{{IMAGE_DIGEST}}{{WEB_PORT}}{{CORE_PORT}}",
                                    size: size, imagePath: "/x", imageSHA256: "0", mounts: media, ports: ports)
        try Lima.checkSocketRoom(limaHome: layout.limaHome.path, instance: Names.instance)
    }
}

/// What the helper reports as it goes: one JSON line per event on stdout
/// (for the setup pages later), the same in words on stderr.
public protocol ProgressSink: AnyObject {
    func event(step: String, state: String, message: String)
    func log(_ text: String)
}

public final class StdProgress: ProgressSink {
    public static let prefix = "@@DOMOVOI-MAC "
    let logFile: () -> URL?
    public init(logFile: @escaping () -> URL? = { nil }) { self.logFile = logFile }

    public func event(step: String, state: String, message raw: String) {
        // Nothing shaped like a setup code ever goes out (provision.sh's rule).
        let message = SetupCode.scrub(raw)
        let obj: [String: Any] = ["v": 1, "step": step, "state": state, "message": message]
        if let d = try? JSONSerialization.data(withJSONObject: obj, options: [.sortedKeys]) {
            print(Self.prefix + String(decoding: d, as: UTF8.self))
            fflush(stdout)
        }
        log("\(step): \(state)\(message.isEmpty ? "" : " - " + message)")
    }

    public func log(_ text: String) {
        let line = "[\(HostFiles.iso(Date()))] \(SetupCode.scrub(text))\n"
        FileHandle.standardError.write(Data(line.utf8))
        if let u = logFile(), let h = FileHandle(forWritingAtPath: u.path) {
            h.seekToEndOfFile()
            h.write(Data(line.utf8))
            try? h.close()
        }
    }
}

/// The install, as named steps, each safe to run again (a repair is the same
/// run). The user mode runs every step as the signed-in user into a prefix;
/// the system mode's root-only steps (role account, ownership, pf, power)
/// are Phase 3's and are refused here.
public final class Installer {
    public let options: InstallOptions
    public let store: RecordStore
    let runner: CommandRunner
    let fileOps: FileOps
    let http: HTTPClient
    let sleeper: Sleeper
    let progress: ProgressSink
    public let launchd: JobManager
    public var lanAddress: () -> LanAddress? = { LanAddress.current() }
    /// The Mac's `en*` interfaces, for the pf redirect and the forwarding
    /// fence (tests answer).
    public var readInterfaces: () -> [LanInterface] = { LanInterfaces.current(all: true) }
    /// /etc/pf.conf (tests give their own).
    public var pfConf = URL(fileURLWithPath: "/etc/pf.conf")
    /// How long to wait for the VM, and for health.
    public var vmWait: Double = 300
    public var healthWait: Double = 300
    /// FeatureGates.startAfterPowerFailure (tests turn it on to drive the step).
    public var startAfterPowerFailureGate = FeatureGates.startAfterPowerFailure
    /// The system install changes /: root only (tests say yes).
    public var isRoot: () -> Bool = { geteuid() == 0 }
    /// This run put a new limactl in place (a newer Lima pin): the VM's job
    /// is restarted so it runs it (stepVMStart).
    var limaReplaced = false
    /// This run's media step was skipped (mediaRefusalWarns): the VM's
    /// settings are left as they are.
    var mediaSkipped = false

    public static let steps = ["account", "folders", "media", "lima", "ollama", "stt", "vm-config", "vm-create", "vm-start", "provision", "host-files",
                               "lan", "menu-bar", "power", "health"]

    public init(options: InstallOptions, runner: CommandRunner, fileOps: FileOps, http: HTTPClient, sleeper: Sleeper, progress: ProgressSink) throws {
        self.options = options
        self.runner = runner
        self.fileOps = fileOps
        self.http = http
        self.sleeper = sleeper
        self.progress = progress
        let layout = options.layout
        var record = InstallRecord(mode: layout.mode, root: layout.root.path, answers: options.answers, launchdDomain: options.launchdDomain)
        if let old = try RecordStore.load(layout.installRecord) {
            guard old.root == layout.root.path, old.mode == layout.mode else {
                throw HelperError("the install record at \(layout.installRecord.path) is for another install (\(old.mode.rawValue) at \(old.root))")
            }
            record = old
            record.answers = options.answers
            record.launchdDomain = options.launchdDomain
            record.uninstalledAt = nil
        }
        store = RecordStore(url: layout.installRecord, record: record, fileOps: fileOps)
        launchd = jobManager(domain: options.launchdDomain, layout: layout, runner: runner, sleeper: sleeper, fileOps: fileOps)
    }

    var layout: Layout { options.layout }

    public var lima: Lima {
        Lima(limactl: layout.limactl.path, limaHome: layout.limaHome.path, home: layout.jobHome.path, runner: runner, runAs: options.role)
    }

    public func pins() throws -> Pins { try Pins.load(options.share.appendingPathComponent("installer/pins.conf")) }

    func template(_ rel: String) throws -> String {
        let u = options.share.appendingPathComponent(rel)
        guard let t = try? String(contentsOf: u, encoding: .utf8) else { throw HelperError("can't read \(u.path)") }
        return t
    }

    /// Runs every step in order (up to `stopAfter`).
    public func run() throws {
        if layout.mode == .system && !isRoot() {
            throw HelperError("the system install changes this Mac: run it as an administrator (sudo), or through Domovoi's setup pages")
        }
        try options.check()
        for step in Self.steps {
            progress.event(step: step, state: "start", message: "")
            do {
                let note = try runStep(step)
                try store.update { $0.done[step] = HostFiles.iso(Date()) }
                progress.event(step: step, state: "done", message: note)
            } catch {
                try? store.save()
                progress.event(step: step, state: "fail", message: "\(error)")
                throw error
            }
            if step == options.stopAfter { progress.log("stopping after \(step), as asked"); return }
        }
    }

    func runStep(_ step: String) throws -> String {
        switch step {
        case "account": return try stepAccount()
        case "folders": return try stepFolders()
        case "media": return try stepMedia()
        case "lima": return try stepLima()
        case "ollama": return try stepOllama()
        case "stt": return try stepStt()
        case "vm-config": return try stepVMConfig()
        case "vm-create": return try stepVMCreate()
        case "vm-start": return try stepVMStart()
        case "provision": return try stepProvision()
        case "host-files": return try stepHostFiles()
        case "lan": return try stepLan()
        case "menu-bar": return try stepMenuBar()
        case "power": return try stepPower()
        case "health": return try stepHealth()
        default: throw HelperError("no step \(step)")
        }
    }

    // ─── recording helpers ─────────────────────────────────────────────

    /// Makes `dir` and any missing parents below the root, recording each
    /// one it made.
    func makeDir(_ dir: URL, keep: InstallRecord.Keep, step: String, mode: Int = 0o755, kind: InstallRecord.Kind = .dir) throws {
        let fm = FileManager.default
        let root = layout.root.path
        var chain: [URL] = []
        var d = dir.standardizedFileURL
        while d.path != root && d.path != "/" && !fm.fileExists(atPath: d.path) {
            chain.insert(d, at: 0)
            d = d.deletingLastPathComponent()
        }
        for c in chain {
            let last = c == dir.standardizedFileURL
            try store.update { $0.add(.init(kind: last ? kind : .dir, path: c.path, keep: last ? keep : .program, step: step)) }
            do {
                try fm.createDirectory(at: c, withIntermediateDirectories: false, attributes: [.posixPermissions: mode])
            } catch {
                throw HelperError("can't make \(c.path): \(error.localizedDescription)")
            }
        }
    }

    func record(_ item: InstallRecord.Item) throws { try store.update { $0.add(item) } }

    /// Gives `url` to the role account, with `mode` on `url` itself. Nothing
    /// in the user mode. `url` is a folder in Domovoi's own root-owned
    /// folder, so only root can replace it.
    ///
    /// A tree (the role account's folders) is walked only when its
    /// ownership needs repairing (R7-SUPPLY2-2): root made it just now, or
    /// it belongs to another UID (a reinstall onto kept data under a new
    /// UID). Otherwise what is in it is the role account's business, and
    /// root never walks it (root writes nothing in it: the speech model and
    /// the kit's models are copied in by the role account). The walk itself
    /// (RoleTree) never follows a link and never hands over a hard-linked
    /// file.
    func giveToRole(_ url: URL, mode: Int, tree: Bool = false) throws {
        guard let role = options.role else { return }
        if tree {
            var st = stat()
            let owned = lstat(url.path, &st) == 0 && store.record.roleUID.map { st.st_uid == uid_t($0) } == true
            if !owned {
                let r = try fileOps.giveTree(url, owner: role, mode: mode)
                if !r.hardLinked.isEmpty {
                    progress.log("note: \(r.hardLinked.count) hard-linked file(s) in \(url.path) were not given to \(role) (a file with more than one link may be another's): \(r.hardLinked.prefix(5).joined(separator: ", "))")
                }
                return
            }
        }
        try fileOps.chown(url, owner: role)
        try FileManager.default.setAttributes([.posixPermissions: mode], ofItemAtPath: url.path)
    }

    /// A command run as the role account (sudo -n: never a prompt; root
    /// needs none), from "/", the way Lima.command runs limactl.
    func asRole(_ role: String, _ program: String, _ args: [String], timeout: TimeInterval = 600) -> Command {
        Command(Lima.sudo, ["-n", "-u", role, "/usr/bin/env", "PATH=\(Lima.jobPath)", program] + args, timeout: timeout, currentDirectory: "/")
    }

    /// Leaves Time Machine out of a big folder that a backup can't use (the
    /// VM disk, the models; PLAN 4.1). A sticky exclusion, an attribute on
    /// the folder: it goes with the folder. Best effort.
    func excludeFromBackup(_ url: URL) {
        guard layout.mode == .system else { return }
        let r = try? runner.run(Command("/usr/bin/tmutil", ["addexclusion", url.path], timeout: 30))
        if r?.ok != true { progress.log("note: Time Machine exclusion for \(url.path) not set: \(r?.tail ?? "tmutil didn't run")") }
    }

    // ─── steps ─────────────────────────────────────────────────────────

    /// The role account (system install only). A reinstall onto kept data
    /// asks for the UID the record kept.
    func stepAccount() throws -> String {
        guard let role = options.role else { return "skipped (the user mode runs as the signed-in user)" }
        let acct = RoleAccount(name: role, runner: runner)
        try record(.init(kind: .account, label: role, keep: .program, step: "account"))
        let r = try acct.ensure(home: layout.jobHome.path, realName: "Domovoi", preferredID: store.record.roleUID)
        if let kept = store.record.roleUID, kept != r.uid {
            progress.log("note: \(role) is UID \(r.uid), not the kept \(kept): the kept files are given to the new UID")
        }
        try store.update {
            $0.roleAccount = role
            $0.roleUID = r.uid
        }
        return "\(role) (UID \(r.uid)\(r.made ? ", made now" : ", already there"))"
    }

    func stepFolders() throws -> String {
        let keeps: [URL: InstallRecord.Keep] = [layout.appSupport: .data, layout.bin: .program, layout.state: .data,
                                                layout.cache: .data, layout.jobHome: .data, layout.logs: .logs,
                                                layout.launchDaemons: .program]
        // The jobs' HOME holds only what Ollama and Lima put there: a tree.
        for f in layout.folders { try makeDir(f, keep: keeps[f] ?? .program, step: "folders", kind: f == layout.jobHome ? .tree : .dir) }
        // The jobs' HOME is the role account's own (Ollama's key, Lima's
        // settings), and nobody else's business.
        if FileManager.default.fileExists(atPath: layout.jobHome.path) { try giveToRole(layout.jobHome, mode: 0o700, tree: true) }
        let helperLog = layout.logs.appendingPathComponent("helper.log")
        if !FileManager.default.fileExists(atPath: helperLog.path) {
            try record(.init(kind: .file, path: helperLog.path, keep: .logs, step: "folders"))
            try fileOps.makeLogFile(helperLog, owner: nil)
        }
        try store.save()
        return layout.appSupport.path
    }

    /// The account that ran Setup, as a UID (MediaGuard's owner rules). A
    /// first install: this run's --for-uid (else the one a kept record
    /// holds). A repair: the one the record kept, whoever clicks Repair: a
    /// second account's repair never makes that account the media folders'
    /// trusted owner (else every later repair or update, which run without
    /// --for-uid, would refuse the first account's folders). Its own
    /// --for-uid only when the record has none.
    var setupUID: uid_t? {
        let clicked = options.mediaOwner.flatMap { getpwnam($0)?.pointee.pw_uid }
        let kept = store.record.mediaOwnerUID.map { uid_t($0) }
        return options.isRepair ? kept ?? clicked : clicked ?? kept
    }

    /// The record says an earlier Setup made the media root.
    var mediaRootIsOurs: Bool {
        let root = URL(fileURLWithPath: options.mediaRoot).standardized.path
        return store.record.created.contains { $0.kind == .dir && $0.path == root && $0.step == "media" }
    }

    /// The media root and its kind folders, opened with no link on the way
    /// and checked (MediaGuard, R7-SUPPLY2-1); `make`: made when missing. A
    /// root an earlier Setup made is closed to other accounts first.
    ///
    /// A repair with no Setup account at all (an update's, on a record from
    /// before mediaOwnerUID) trusts the root's own owner only for a root
    /// Setup made (R7F-HOSTS-2): another account's folder would otherwise
    /// vouch for itself.
    func openMedia(make: ((String, Bool) throws -> Void)?) throws -> MediaGuard.Opened {
        let ours = mediaRootIsOurs
        let uid = setupUID
        if layout.mode == .system, options.isRepair, uid == nil, !ours,
           FileManager.default.fileExists(atPath: options.mediaRoot) {
            throw HelperError("Domovoi doesn't know which account the media folder \(options.mediaRoot) belongs to (it was installed before it kept that, and Setup didn't make the folder): open Domovoi from Applications and choose Repair, so it is checked against your account.")
        }
        return try MediaGuard.open(root: options.mediaRoot, kinds: options.media, layout: layout, setupUID: uid,
                                   roleUID: store.record.roleUID.map { uid_t($0) }, closeRoot: ours, log: progress.log, make: make)
    }

    func stepMedia() throws -> String {
        let owner = setupUID
        let ours = mediaRootIsOurs
        let media: MediaGuard.Opened
        do {
            media = try openMedia { path, isMedia in
                try self.record(.init(kind: .dir, path: path, keep: isMedia ? .data : .program, step: "media"))
            }
        } catch {
            // An update's repair finishes (R7F-HOSTS-4): nothing here is
            // changed, vm-config leaves the VM's settings alone, and the
            // refusal waits on the installed page and in the menu.
            guard layout.mode == .system, options.mediaRefusalWarns else { throw error }
            let problem = "\(error)"
            mediaSkipped = true
            try store.update { $0.mediaProblem = problem }
            progress.log("warning: the media folder was refused, so this update leaves it and the folders the VM shares as they were: \(problem)")
            return "skipped (the media folder was refused; the VM keeps the folders it shares now): \(problem)"
        }
        // Recorded once the folders passed, for the repairs, which run
        // without --for-uid (a repair keeps the one recorded: setupUID).
        // With no Setup account, a root Setup made (earlier or now) gives
        // its owner (R7F-HOSTS-2), so later updates have one.
        var keep = owner
        if keep == nil, layout.mode == .system, ours || media.root.made {
            var st = stat()
            if fstat(media.root.fd, &st) == 0 { keep = st.st_uid }
        }
        if layout.mode == .system, let uid = keep, store.record.mediaOwnerUID != Int(uid) {
            try store.update { $0.mediaOwnerUID = Int(uid) }
        }
        if store.record.mediaProblem != nil { try store.update { $0.mediaProblem = nil } }
        if layout.mode == .system {
            // A folder Setup made belongs to whoever ran Setup (on a repair,
            // the account recorded then). The kind folders are writable by
            // the Mac's other accounts (group staff), so the household can
            // put files in them; the root is not, so no other account can
            // rename a kind folder away and put something else in its
            // place. A folder that was there is left as it was.
            if let uid = owner, let pw = getpwuid(uid) {
                let name = String(cString: pw.pointee.pw_name)
                for f in media.all where f.made {
                    try fileOps.chown(fd: f.fd, path: f.path, owner: name, group: "staff")
                    guard fchmod(f.fd, f.mount == nil ? 0o755 : 0o775) == 0 else { throw HelperError("can't set the mode of \(f.path)") }
                }
            }
        }
        // The VM reads and writes the media as the role account: an
        // inherited access entry gives it every file put in later. Set on
        // the open folders, never through a path.
        if let role = options.role {
            for f in media.all {
                try record(.init(kind: .acl, path: f.path, label: role, keep: .program, step: "media"))
                try fileOps.setMediaACL(fd: f.fd, path: f.path, account: role)
            }
        }
        return media.mounts.map(\.name).joined(separator: ", ")
    }

    func stepLima() throws -> String {
        let pins = try pins()
        if FileManager.default.isExecutableFile(atPath: layout.limactl.path),
           let r = try? runner.run(lima.command(["--version"], timeout: 30)), r.ok, r.stdout.contains(pins.limaVersion) {
            return "limactl \(pins.limaVersion) already in place"
        }
        let dl = downloader(layout.cache)
        let tgz = try cacheFile(pins.lima, dl)
        // Only limactl and the arm64 guest agent are needed (Phase 0 S0).
        let tmp = layout.bin.appendingPathComponent(".lima-unpack")
        try? FileManager.default.removeItem(at: tmp)
        try FileManager.default.createDirectory(at: tmp, withIntermediateDirectories: false)
        defer { try? FileManager.default.removeItem(at: tmp) }
        // --no-same-owner: as root, tar would give the files the archive's
        // own owner (some UID on the build machine), who could then change
        // what the VM's account runs.
        try runner.check(Command("/usr/bin/tar", ["--no-same-owner", "-xzf", tgz.path, "-C", tmp.path, "bin/limactl", "share/lima/lima-guestagent.Linux-aarch64.gz"], timeout: 300), "unpacking Lima")
        try record(.init(kind: .tree, path: layout.limaDir.path, keep: .program, step: "lima"))
        try? FileManager.default.removeItem(at: layout.limaDir)
        try FileManager.default.moveItem(at: tmp, to: layout.limaDir)
        limaReplaced = true
        let v = try runner.check(lima.command(["--version"], timeout: 30), "limactl --version")
        guard v.stdout.contains(pins.limaVersion) else { throw HelperError("limactl says \(v.stdout.trimmingCharacters(in: .whitespacesAndNewlines)), not \(pins.limaVersion)") }
        return "limactl \(pins.limaVersion)"
    }

    /// Pinned files into `cache`: from the package's seed folder, else the
    /// offline kit (kit mode: never the internet), else downloaded.
    func downloader(_ cache: URL) -> Downloader {
        Downloader(runner: runner, cache: cache, seeds: options.seedCache, kit: options.kit, log: progress.log)
    }

    func cacheFile(_ pin: Pin, _ dl: Downloader) throws -> URL {
        let dest = dl.path(for: pin)
        if !store.record.has(.file, path: dest.path) && !FileManager.default.fileExists(atPath: dest.path) {
            try record(.init(kind: .file, path: dest.path, keep: .data, step: "download"))
        }
        return try dl.ensure(pin).url
    }

    func stepOllama() throws -> String {
        let pins = try pins()
        switch options.ollama {
        case .existing(let port):
            let found = OllamaProbe(http: http, runner: runner).look(port: port)
            let warnings = try OllamaProbe.checkExisting(found, port: port, minimum: pins.ollamaMinimum)
            warnings.forEach { progress.log("note: \($0)") }
            try store.update {
                $0.ollamaURL = "http://host.lima.internal:\(port)"
                $0.ollamaVersion = found.versionText
            }
            return "using the Ollama already on this Mac (\(found.versionText ?? "?"), port \(port))"
        case .own:
            let port = options.ports.ollama
            // Nothing else may hold the port: a household Ollama there would
            // answer for ours.
            let before = OllamaProbe(http: http, runner: runner).look(port: port)
            let jobLoaded = try launchd.state(Labels.ollama) != nil
            if before.answered && !jobLoaded {
                throw HelperError("something already answers on 127.0.0.1:\(port) (\(before.program ?? "unknown program")): close it, or choose --ollama existing:\(port)")
            }
            // An AI engine update the helper didn't finish is over: this step is
            // about to settle the Ollama, under the install's own lock. The
            // helper tells the core, later, that a repair cut it off.
            AIEngineGuard(url: layout.aiEngineState, fileOps: fileOps).supersede(by: "a repair", now: sleeper.now())
            try prepareOllamaModels()
            // A repair keeps the Ollama it finds working (its own button
            // updates it); anything wrong with it, and the pin goes in.
            if let kept = keptOllama(pins: pins, answering: before) {
                do {
                    let note = try startOllama(version: kept.version, dir: kept.dir, port: port)
                    return "kept " + note
                } catch {
                    progress.log("note: Domovoi's Ollama \(kept.version) didn't start again (\(error)); installing \(pins.ollamaVersion)")
                }
            }
            let dir = layout.ollamaDir(version: pins.ollamaVersion)
            let bin = dir.appendingPathComponent("ollama")
            if !FileManager.default.isExecutableFile(atPath: bin.path) {
                let dl = downloader(layout.cache)
                let tgz: URL
                do { tgz = try cacheFile(pins.ollama, dl) } catch {
                    // A repair that was asked for the pin, offline: the Ollama
                    // that works is kept, and the person is told (not a failed repair).
                    if options.isRepair, let kept = keptOllama(pins: pins, answering: before, ignoreKeepOption: true) {
                        let note = try startOllama(version: kept.version, dir: kept.dir, port: port)
                        let why = "\(error)".contains("SHA-256 mismatch") ? "its download didn't match the checksum this Domovoi expects" : "it couldn't be downloaded just now"
                        let said = "The AI engine stays at version \(kept.version): the newer one (\(pins.ollamaVersion)) wasn't used (\(why)), and the one Domovoi has works"
                        progress.log("note: \(said) (\(error))")
                        return "\(said). Kept " + note
                    }
                    throw error
                }
                try makeDir(layout.ollamaRoot, keep: .program, step: "ollama")
                try record(.init(kind: .tree, path: dir.path, keep: .program, step: "ollama"))
                let tmp = layout.ollamaRoot.appendingPathComponent(".unpack")
                try? FileManager.default.removeItem(at: tmp)
                try FileManager.default.createDirectory(at: tmp, withIntermediateDirectories: false)
                try runner.check(Command("/usr/bin/tar", ["--no-same-owner", "-xzf", tgz.path, "-C", tmp.path], timeout: 600), "unpacking Ollama")
                try? FileManager.default.removeItem(at: dir)
                AIEngineUpdater.dropPrivileges(in: tmp)
                try FileManager.default.moveItem(at: tmp, to: dir)
                guard FileManager.default.isExecutableFile(atPath: bin.path) else { throw HelperError("no ollama at the top of the Ollama tarball") }
            }
            let previous = store.record.installedOllamaFolder(layout)
            let note = try startOllama(version: pins.ollamaVersion, dir: dir, port: port)
            // The pin replaced an Ollama of another version: its folder goes.
            if let old = previous, old.standardizedFileURL != dir.standardizedFileURL { removeOllamaFolder(old) }
            return note
        }
    }

    /// The models folder, the role account's before anything goes in (it
    /// copies the kit's models in itself, review delta item 2).
    func prepareOllamaModels() throws {
        if !FileManager.default.fileExists(atPath: layout.ollamaModels.path) {
            try record(.init(kind: .tree, path: layout.ollamaModels.path, keep: .models, step: "ollama"))
            try FileManager.default.createDirectory(at: layout.ollamaModels, withIntermediateDirectories: false)
        }
        try giveToRole(layout.ollamaModels, mode: 0o755, tree: true)
        if let kit = options.kit {
            try copyKitModels(kit)
        } else {
            try seedModelsIfEmpty()
        }
        excludeFromBackup(layout.ollamaModels)
    }

    /// Domovoi's own Ollama as this install has it (the record: the version
    /// it answered with and its folder; an older record has no folder, and
    /// the folder for the pin it was installed with is named for that
    /// version), when a repair should leave it be: the install record says
    /// it's there, its program is, it is at or above the minimum, and what
    /// answers on the port (if anything) is that very version. Else nil: the
    /// pin goes in.
    func keptOllama(pins: Pins, answering: OllamaFound, ignoreKeepOption: Bool = false) -> (version: String, dir: URL)? {
        guard options.keepOllama || ignoreKeepOption, options.isRepair, store.record.answers.ollama == "own",
              let version = store.record.ollamaVersion, let v = OllamaVersion(version), v >= pins.ollamaMinimum else { return nil }
        let dir = store.record.installedOllamaFolder(layout) ?? layout.ollamaDir(version: version)
        guard FileManager.default.isExecutableFile(atPath: dir.appendingPathComponent("ollama").path) else { return nil }
        if answering.answered {
            guard let text = answering.versionText, text == version else { return nil }
        }
        return (version, dir)
    }

    /// Renders the job for the Ollama in `dir` (the version actually
    /// installed, not the pin), installs it and waits for exactly `version`
    /// to answer. Records the version and folder.
    func startOllama(version: String, dir: URL, port: Int) throws -> String {
        let logFile = layout.logs.appendingPathComponent("ollama.log")
        if !store.record.has(.file, path: logFile.path) && !FileManager.default.fileExists(atPath: logFile.path) {
            try record(.init(kind: .file, path: logFile.path, keep: .logs, step: "ollama"))
        }
        let plist = try OllamaJob.plist(share: options.share, bin: dir.appendingPathComponent("ollama"), port: port, layout: layout,
                                        parallel: options.ollamaParallel, role: options.role)
        try record(.init(kind: .launchdJob, path: layout.plist(Labels.ollama).path, label: Labels.ollama, domain: launchd.domain, keep: .program, step: "ollama"))
        let st = try launchd.install(plist, at: layout.plist(Labels.ollama))
        // Ours answers, and is the version just installed.
        let start = sleeper.now()
        var found = OllamaFound.nothing
        while sleeper.now().timeIntervalSince(start) < 60 {
            found = OllamaProbe(http: http, runner: runner).look(port: port)
            if found.versionText != nil { break }
            sleeper.sleep(1)
        }
        guard found.versionText == version else {
            throw HelperError("Domovoi's Ollama on 127.0.0.1:\(port) answers \(found.versionText ?? "nothing"), not \(version); see \(logFile.path)")
        }
        try store.update {
            $0.ollamaURL = "http://host.lima.internal:\(port)"
            $0.ollamaVersion = found.versionText
            $0.ollamaFolder = dir.path
        }
        return "Ollama \(version) on 127.0.0.1:\(port) (pid \(st.pid.map(String.init) ?? "?"))"
    }

    /// An Ollama folder of an earlier version, and its record entry. Only a
    /// folder directly inside Domovoi's own `ollama` folder, never a link.
    func removeOllamaFolder(_ dir: URL) {
        let std = dir.standardizedFileURL
        guard std.deletingLastPathComponent().path == layout.ollamaRoot.standardizedFileURL.path,
              (try? FileManager.default.destinationOfSymbolicLink(atPath: std.path)) == nil else { return }
        try? FileManager.default.removeItem(at: std)
        try? store.update { $0.created.removeAll { $0.kind == .tree && $0.path == dir.path } }
    }

    /// How long the speech service may take to answer /health after its
    /// job starts: the model load and Metal's first pipeline build.
    public var sttWait: Double = 120

    /// The speech service on the Mac's graphics chip (PHASE8A-STT.md):
    /// whisper.cpp's server, which the package carries, as a LaunchDaemon of
    /// the role account on the Mac's loopback, with its model downloaded
    /// here. Off (nothing installed, speech on the VM's processor, the
    /// record's sttURL cleared) when this package has no STT pins or no
    /// whisper-server, and in the user mode unless given --stt-port. A
    /// service that doesn't answer in time doesn't stop the install: the
    /// core hears every turn itself until it does, and says so on Health.
    func stepStt() throws -> String {
        let pins = try pins()
        let port = options.ports.stt ?? (layout.mode == .system ? Ports.sttDefault : nil)
        let why: String?
        if pins.stt == nil { why = "this package has no speech-service pins" }
        else if port == nil { why = "the user mode needs --stt-port" }
        else if !FileManager.default.isExecutableFile(atPath: layout.sttProgram.path) { why = "this package has no whisper-server" }
        else { why = nil }
        if let why {
            if try launchd.state(Labels.stt) != nil {
                // A repair from a package without the service: stop the old one.
                try launchd.bootout(Labels.stt, wait: 60)
                try? FileManager.default.removeItem(at: layout.plist(Labels.stt))
            }
            try store.update { $0.sttURL = nil; $0.sttModel = nil }
            return "skipped (\(why)): speech is recognised on the virtual machine's processor"
        }
        let sp = pins.stt!, p = port!
        let jobLoaded = try launchd.state(Labels.stt) != nil
        if !jobLoaded, http.get("http://127.0.0.1:\(p)/health", timeout: 3) != nil {
            throw HelperError("something already answers on 127.0.0.1:\(p), the port of Domovoi's speech service: close it and try again")
        }
        if !FileManager.default.fileExists(atPath: layout.sttModels.path) {
            try record(.init(kind: .tree, path: layout.sttModels.path, keep: .models, step: "stt"))
            try FileManager.default.createDirectory(at: layout.sttModels, withIntermediateDirectories: false)
        }
        // The folder first, so what follows lands in the role account's own.
        try giveToRole(layout.sttModels, mode: 0o755, tree: true)
        let model = try placeSttModel(sp.model)
        excludeFromBackup(layout.sttModels)
        let logFile = layout.logs.appendingPathComponent("stt.log")
        if !store.record.has(.file, path: logFile.path) && !FileManager.default.fileExists(atPath: logFile.path) {
            try record(.init(kind: .file, path: logFile.path, keep: .logs, step: "stt"))
        }
        let plist = try LaunchdPlist.render(template: template("launchd/\(Labels.stt).plist"), values: [
            "LABEL": Labels.stt, "STT_BIN": layout.sttProgram.path, "STT_MODEL": model.path, "STT_PORT": String(p),
            "JOB_HOME": layout.jobHome.path, "LOG_FILE": logFile.path,
        ], role: options.role)
        try record(.init(kind: .launchdJob, path: layout.plist(Labels.stt).path, label: Labels.stt, domain: launchd.domain, keep: .program, step: "stt"))
        let st = try launchd.install(plist, at: layout.plist(Labels.stt))
        try store.update {
            $0.sttURL = "http://host.lima.internal:\(p)"
            $0.sttModel = sp.modelName
        }
        let start = sleeper.now()
        while sleeper.now().timeIntervalSince(start) < sttWait {
            if http.get("http://127.0.0.1:\(p)/health", timeout: 3)?.status == 200 {
                return "speech service (whisper.cpp \(sp.whisperCppVersion), \(sp.modelName)) on 127.0.0.1:\(p) (pid \(st.pid.map(String.init) ?? "?"))"
            }
            sleeper.sleep(2)
        }
        progress.log("note: the speech service on 127.0.0.1:\(p) didn't answer in \(Int(sttWait)) s; see \(logFile.path)")
        return "the speech service isn't answering yet (see \(logFile.path)): the virtual machine recognises speech itself until it does"
    }

    /// The speech model into the speech service's folder, which the role
    /// account owns (R7-SUPPLY2-2): root never writes there. It is fetched
    /// (or taken from the seed or the kit) into the root-owned cache and
    /// checked against its pin, as every other pinned file is; then the role
    /// account copies it in (sudo -u, as Lima's commands run) and root
    /// checks the copy, opened without following a link. The cache copy
    /// then goes: the model is only needed once on disk. In the user mode
    /// the signed-in user copies it.
    func placeSttModel(_ pin: Pin) throws -> URL {
        let fm = FileManager.default
        let dest = layout.sttModels.appendingPathComponent(pin.fileName)
        if Digest.sha256(regularFileAt: dest.path) != pin.sha256 {
            let cached = try cacheFile(pin, downloader(layout.cache))
            // Read by the role account's cp.
            try fm.setAttributes([.posixPermissions: 0o644], ofItemAtPath: cached.path)
            let part = dest.path + ".part"
            if let role = options.role {
                try runner.check(asRole(role, "/bin/cp", ["-f", "--", cached.path, part], timeout: 1800), "copying the speech model as \(role)")
                try runner.check(asRole(role, "/bin/mv", ["-f", "--", part, dest.path], timeout: 60), "moving the speech model into place as \(role)")
            } else {
                try? fm.removeItem(atPath: part)
                try fm.copyItem(atPath: cached.path, toPath: part)
                guard rename(part, dest.path) == 0 else { throw HelperError("can't move the speech model into place: \(String(cString: strerror(errno)))") }
            }
            guard Digest.sha256(regularFileAt: dest.path) == pin.sha256 else { throw HelperError("the speech model in \(layout.sttModels.path) is not the pinned file after the copy") }
            try? fm.removeItem(at: cached)
        }
        // Older model files (a pin bump) go once the new one is in place:
        // removed by the folder's owner, files only (never a folder, never
        // root walking the role account's tree).
        let old = ((try? fm.contentsOfDirectory(atPath: layout.sttModels.path)) ?? [])
            .filter { $0 != pin.fileName && $0.hasPrefix("ggml-") }
            .map { layout.sttModels.appendingPathComponent($0).path }
        if !old.isEmpty {
            if let role = options.role {
                _ = try? runner.run(asRole(role, "/bin/rm", ["-f", "--"] + old, timeout: 60))
            } else {
                for p in old { try? fm.removeItem(atPath: p) }
            }
        }
        return dest
    }

    /// The offline kit's AI models (the tier's, as provision-manifest.conf
    /// pins them) into Domovoi's own Ollama folder on the Mac, each checked
    /// (KitModels). provision.sh then finds them in this Ollama at their
    /// pinned digests and pulls nothing.
    func copyKitModels(_ kit: KitSource) throws {
        guard !kit.models.isEmpty else {
            progress.log("the offline kit has no AI models: none copied")
            return
        }
        progress.event(step: "ollama", state: "progress", message: "Copying the AI models from the offline kit")
        guard let role = options.role else {
            // The user mode: the signed-in user's own folder.
            let done = try KitModels.install(kit.models, from: kit, into: layout.ollamaModels, log: progress.log)
            for m in kit.models {
                let rel = m.manifestRelative.replacingOccurrences(of: "manifests/registry.ollama.ai/", with: "manifests-v2/ollama.com/")
                try? FileManager.default.removeItem(at: layout.ollamaModels.appendingPathComponent(rel))
            }
            progress.log("AI models from the offline kit: \(done.joined(separator: ", "))")
            return
        }
        // Root never writes in the role account's folder (R7-HOSTKIT-5):
        // the models are copied off the stick and checked into a staging
        // folder in the root-owned cache (0755, so the role account can read
        // it), then the role account copies them in (an APFS clone: cp -c,
        // same volume), blobs before manifests, and the staging goes.
        let staging = layout.cache.appendingPathComponent("kit-models", isDirectory: true)
        try SafeRemove.remove(staging.path)
        guard mkdir(staging.path, 0o755) == 0, chmod(staging.path, 0o755) == 0 else {
            throw HelperError("can't make \(staging.path): \(String(cString: strerror(errno)))")
        }
        defer { try? SafeRemove.remove(staging.path) }
        let done = try KitModels.install(kit.models, from: kit, into: staging, existing: layout.ollamaModels, log: progress.log)
        for sub in ["blobs", "manifests"] where FileManager.default.fileExists(atPath: staging.appendingPathComponent(sub).path) {
            try runner.check(asRole(role, "/bin/cp", ["-c", "-R", "--", staging.appendingPathComponent(sub).path + "/",
                                                      layout.ollamaModels.appendingPathComponent(sub).path], timeout: 3600),
                             "copying the AI models' \(sub) in as \(role)")
        }
        // An Ollama that pulled a tag itself keeps its own record under
        // manifests-v2/ollama.com, which it reads before the one just copied.
        for m in kit.models {
            let rel = m.manifestRelative.replacingOccurrences(of: "manifests/registry.ollama.ai/", with: "manifests-v2/ollama.com/")
            try runner.check(asRole(role, "/bin/rm", ["-f", "--", layout.ollamaModels.appendingPathComponent(rel).path]),
                             "replacing Ollama's own record of an AI model as \(role)")
        }
        progress.log("AI models from the offline kit: \(done.joined(separator: ", "))")
    }

    /// The seed folder's models (--seed-models) into an empty models
    /// folder. The system install's folder is the role account's (R7-HOSTKIT-5):
    /// the role account copies them in (cp -c, an APFS clone), so what lands
    /// there is its own and Ollama can pull over or delete it; root never
    /// writes there.
    func seedModelsIfEmpty() throws {
        guard let seed = options.seedModels else { return }
        let fm = FileManager.default
        guard (try? fm.contentsOfDirectory(atPath: layout.ollamaModels.path).isEmpty) == true else { return }
        for name in ["blobs", "manifests"] where fm.fileExists(atPath: seed.appendingPathComponent(name).path) {
            let to = layout.ollamaModels.appendingPathComponent(name)
            if let role = options.role {
                try runner.check(asRole(role, "/bin/cp", ["-c", "-R", "--", seed.appendingPathComponent(name).path + "/", to.path], timeout: 3600),
                                 "copying the seed models' \(name) in as \(role)")
            } else {
                try fm.copyItem(at: seed.appendingPathComponent(name), to: to)
            }
        }
        progress.log("copied the models in \(seed.path) (an APFS clone)")
    }

    /// The offline kit's path must still be the folder that was checked
    /// before the VM is pointed at it (review delta item 3): a stick swapped
    /// since (another volume mounted at the same path) is never shared in.
    func checkKitStillThere() throws {
        guard let k = options.kit, !k.folder.stillThere() else { return }
        throw HelperError("The offline kit at \(k.root.path) is not the one Setup checked (the stick was taken out or swapped). Plug the same stick in and run Setup again.")
    }

    func stepVMConfig() throws -> String {
        try checkKitStillThere()
        let pins = try pins()
        let dl = downloader(layout.cache)
        let image = try cacheFile(pins.ubuntuImage, dl)
        // limactl reads it as the VM's account.
        try FileManager.default.setAttributes([.posixPermissions: 0o644], ofItemAtPath: image.path)
        if mediaSkipped {
            // The media step was skipped (an update's repair, R7F-HOSTS-4):
            // the settings are not rendered again. An existing VM keeps the
            // folders it shares; without one there is nothing to keep, and
            // no VM is made with folders that weren't checked.
            guard try lima.status(Names.instance) != nil else {
                throw HelperError(store.record.mediaProblem ?? "the media folder was refused")
            }
            progress.log("the VM's settings are left as they are: the media folder was refused this time")
        } else {
            // The mounts only from media folders that pass MediaGuard now (no
            // link anywhere on the way, the owner rules): checked again here,
            // not taken from the answers as written (R7-SUPPLY2-1).
            let mounts = try openMedia(make: nil).mounts
            let yaml = try LimaTemplate.render(template: template("vm/domovoi.yaml"), size: options.size, imagePath: image.path,
                                               imageSHA256: pins.ubuntuImage.sha256, mounts: mounts, ports: options.ports,
                                               kitMount: options.kit?.root.path)
            if !store.record.has(.file, path: layout.renderedVMConfig.path) {
                try record(.init(kind: .file, path: layout.renderedVMConfig.path, keep: .data, step: "vm-config"))
            }
            try fileOps.writeAtomically(Data(yaml.utf8), to: layout.renderedVMConfig, mode: 0o644)
        }
        if !FileManager.default.fileExists(atPath: layout.limaHome.path) {
            try record(.init(kind: .tree, path: layout.limaHome.path, keep: .data, step: "vm-config"))
            try FileManager.default.createDirectory(at: layout.limaHome, withIntermediateDirectories: false, attributes: [.posixPermissions: 0o700])
        }
        // LIMA_HOME is the VM account's alone (PLAN 3.2: 0700).
        try giveToRole(layout.limaHome, mode: 0o700, tree: true)
        excludeFromBackup(layout.limaHome)
        if mediaSkipped { return "left as they are (the media folder was refused)" }
        try lima.validate(layout.renderedVMConfig)
        return layout.renderedVMConfig.path
    }

    func stepVMCreate() throws -> String {
        try checkKitStillThere()
        if let s = try lima.status(Names.instance) { return "instance \(Names.instance) exists (\(s))" }
        try record(.init(kind: .limaInstance, label: Names.instance, keep: .data, step: "vm-create"))
        // Before the create: if it stops half-way, the next run still
        // knows the settings may share the kit in.
        try store.update { $0.kitMount = options.kit?.root.path }
        try lima.create(Names.instance, from: layout.renderedVMConfig)
        return "instance \(Names.instance) created\(options.kit != nil ? ", sharing the offline kit in read-only at \(KitNames.guestMount)" : "")"
    }

    /// The VM's job file (its host agent, as the role account).
    func vmPlist() throws -> LaunchdPlist {
        try LaunchdPlist.render(template: template("launchd/\(Labels.vm).plist"), values: [
            "LABEL": Labels.vm, "LIMACTL": layout.limactl.path, "INSTANCE": Names.instance,
            "LIMA_HOME": layout.limaHome.path, "JOB_HOME": layout.jobHome.path, "LOG_FILE": layout.logs.appendingPathComponent("vm.log").path,
        ], role: options.role)
    }

    /// Makes the VM's settings share `want` in as the offline kit (nil: no
    /// kit). Only when they differ from what the record says they share:
    /// then the VM is stopped (its job booted out first, or launchd would
    /// start it again) and `limactl edit` changes the mount, which takes
    /// effect at the next start. Returns whether it changed anything.
    @discardableResult
    func syncKitMount(_ want: String?) throws -> Bool {
        guard store.record.kitMount != want, try lima.status(Names.instance) != nil else { return false }
        progress.log(want.map { "sharing the offline kit at \($0) into the VM (read-only, at \(KitNames.guestMount)): the VM stops for it" }
                     ?? "taking the offline kit out of the VM's settings: the VM stops for it")
        if try launchd.state(Labels.vm) != nil { try launchd.bootout(Labels.vm, wait: 120) }
        if try lima.status(Names.instance) == "Running" { try lima.stop(Names.instance) }
        try lima.setKitMount(Names.instance, location: want)
        try store.update { $0.kitMount = want }
        return true
    }

    /// After provisioning from a kit (done or not): the kit comes out of the
    /// VM's settings and the VM starts again without it, so it starts at the
    /// next boot with the stick gone. The one extra restart of a kit install.
    func releaseKit() throws {
        guard store.record.kitMount != nil else { return }
        try syncKitMount(nil)
        try launchd.install(try vmPlist(), at: layout.plist(Labels.vm))
        progress.log("the offline kit is out of the VM: \(try waitVM())")
    }

    func stepVMStart() throws -> String {
        let logFile = layout.logs.appendingPathComponent("vm.log")
        if !store.record.has(.file, path: logFile.path) && !FileManager.default.fileExists(atPath: logFile.path) {
            try record(.init(kind: .file, path: logFile.path, keep: .logs, step: "vm-start"))
        }
        // An existing VM (a repair) gets the kit's mount now; one an earlier
        // run left with a kit's mount loses it.
        try checkKitStillThere()
        try syncKitMount(options.kit?.root.path)
        let plist = try vmPlist()
        try record(.init(kind: .launchdJob, path: layout.plist(Labels.vm).path, label: Labels.vm, domain: launchd.domain, keep: .program, step: "vm-start"))
        let jobRunning = try launchd.state(Labels.vm)?.running == true
        let vmRunning = try lima.status(Names.instance) == "Running"
        // An update's repair: a new limactl (the Lima pin moved) or a changed
        // job file only takes effect once the job starts again. The bootout
        // stops the old host agent, which shuts the VM down first.
        let plistPath = layout.plist(Labels.vm)
        let jobChanged = (try? String(contentsOf: plistPath, encoding: .utf8)) != plist.text
        if jobRunning && (limaReplaced || jobChanged) {
            progress.log("restarting the VM's job: \(limaReplaced ? "Lima was updated" : "its job file changed")")
            try launchd.install(plist, at: plistPath)
        } else if !(jobRunning && vmRunning) {
            // A VM started by hand (not by our job) is stopped first, so the
            // job owns it.
            if try lima.status(Names.instance) == "Running" { try lima.stop(Names.instance) }
            try launchd.install(plist, at: layout.plist(Labels.vm))
        }
        return try waitVM()
    }

    /// Lima's host agent reports `"running":true` once the guest's boot
    /// requirements are met: what a blocking `limactl start` waits for. A
    /// `Running` status and one working `limactl shell` come earlier, while
    /// the first boot still restarts things, and a session opened then is cut
    /// (exit 255; 2026-10-30, provision.sh lost mid-preflight).
    func hostAgentReady() -> Bool {
        let files = [layout.limaHome.appendingPathComponent("\(Names.instance)/ha.stdout.log"),
                     layout.logs.appendingPathComponent("vm.log")]
        for f in files {
            // The role account's files: read without following a link or
            // blocking, the last 256 KB at most (review delta item 8).
            guard let text = Self.tail(f.path, max: 256 << 10) else { continue }
            // The last status event decides (a restart writes new ones).
            if let last = text.split(separator: "\n").last(where: { $0.contains("\"status\":{") }) {
                if last.contains("\"running\":true") && !last.contains("\"exiting\":true") { return true }
            }
        }
        return false
    }

    /// The end of the plain file at `path` (at most `max` bytes), opened
    /// O_NOFOLLOW|O_NONBLOCK, as text; nil when it isn't a plain file.
    static func tail(_ path: String, max: Int) -> String? {
        let fd = open(path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC)
        guard fd >= 0 else { return nil }
        defer { close(fd) }
        var st = stat()
        guard fstat(fd, &st) == 0, st.st_mode & S_IFMT == S_IFREG else { return nil }
        if Int(st.st_size) > max { lseek(fd, off_t(Int(st.st_size) - max), SEEK_SET) }
        var out = Data()
        var buf = [UInt8](repeating: 0, count: 64 << 10)
        while out.count < max {
            let n = read(fd, &buf, min(buf.count, max - out.count))
            if n <= 0 { break }
            out.append(contentsOf: buf[0..<n])
        }
        return String(decoding: out, as: UTF8.self)
    }

    public func waitVM() throws -> String {
        let start = sleeper.now()
        var last = "unknown"
        var ready = false
        while sleeper.now().timeIntervalSince(start) < vmWait {
            last = try lima.status(Names.instance) ?? "missing"
            if last == "Running", hostAgentReady() { ready = true; break }
            sleeper.sleep(2)
        }
        guard ready else {
            throw HelperError("the VM is \(last), not ready, after \(Int(vmWait)) s; see \(layout.logs.appendingPathComponent("vm.log").path)")
        }
        // Then the guest's own first boot (cloud-init), over a session that
        // may still be cut once: retried.
        var r = CommandResult(status: -1)
        for _ in 0..<5 {
            r = try lima.shell(Names.instance, ["sudo", "cloud-init", "status", "--wait"], timeout: 900)
            // 0 done, 2 done with recoverable errors; 255 is the ssh session.
            if r.status == 0 || r.status == 2 { break }
            sleeper.sleep(5)
        }
        guard r.status == 0 || r.status == 2 else { throw HelperError("the VM's first boot didn't finish (cloud-init: exit \(r.status)): \(r.tail)") }
        return "VM ready (\(Int(sleeper.now().timeIntervalSince(start))) s)"
    }

    /// Puts a Mac file at `guestPath` in the VM, root's, 0644. Streamed
    /// through `limactl shell` on stdin: `limactl copy` picks rsync when the
    /// Mac has it, and that failed against the stock guest ("rsync: unexpected
    /// end of file", 2026-10-30), so nothing beyond the guest's shell is needed.
    func guestInstall(_ local: URL, _ guestPath: String) throws {
        let data: Data
        do { data = try Data(contentsOf: local) } catch { throw HelperError("can't read \(local.path): \(error.localizedDescription)") }
        try guestInstall(data: data, name: local.lastPathComponent, guestPath)
    }

    /// `mode` 0600 for a secret (the identity backup): the temporary copy
    /// is made under umask 077, so it is never readable by others either.
    func guestInstall(data: Data, name: String, _ guestPath: String, mode: String = "0644") throws {
        let script = "set -e; umask 077; t=$(mktemp); trap 'rm -f \"$t\"' EXIT; cat > \"$t\"; install -o root -g root -m \(mode) \"$t\" '\(guestPath)'"
        let r = try lima.shell(Names.instance, ["sudo", "sh", "-c", script], stdin: data, timeout: 900)
        guard r.ok else { throw HelperError("can't put \(name) at \(guestPath) in the VM: \(r.tail)") }
        let check = try lima.shell(Names.instance, ["sudo", "sha256sum", guestPath])
        let want = Data(SHA256Hex.of(data).utf8)
        guard check.ok, check.stdout.hasPrefix(String(decoding: want, as: UTF8.self)) else {
            throw HelperError("\(guestPath) in the VM is not the Mac's \(name): \(check.tail)")
        }
    }

    public var egressWait: Double = 300

    // What reaches the internet from a Mac install, and what kit mode does
    // about each (a real offline install makes no request):
    //   - Downloader (Lima, Ollama, the Ubuntu image, the speech model):
    //     the package's seed folder, then the kit's mac/ folder; never curl.
    //   - waitEgress (the VM's curl to the image's host): skipped.
    //   - provision.sh: --offline-kit, whose own guard refuses any URL but
    //     this machine's and the Mac's Ollama.
    //   - The setup pages' "Internet now" check (Preflight): replaced by the
    //     kit's check when a kit is plugged in.
    //   - The models: copied from the kit into the Mac's Ollama, so
    //     provision.sh pulls nothing.
    // Everything else the install asks is on this Mac (Ollama's and the
    // speech service's loopback ports, the VM over limactl shell).

    /// provision.sh downloads from the start (apt first). Right after its
    /// first boot the guest's vzNAT route already answers DNS (Lima's own
    /// resolver) but TCP out of it timed out for a few minutes: apt failed
    /// "Unable to connect" in two runs, and the same request worked over the
    /// same interface minutes later (2026-10-30; not IPv6: no v6 default
    /// route, `curl -6` fails at once; not MTU: 1472-byte DF pings pass). So
    /// wait until an HTTPS request over the default route gets through, to
    /// the host the pinned Ubuntu image comes from.
    func waitEgress() throws {
        guard let host = (try? pins())?.ubuntuImage.url.split(separator: "/").dropFirst(1).first.map(String.init) else { return }
        let url = "https://\(host)/"
        let start = sleeper.now()
        var tries = 0
        var last = CommandResult(status: -1)
        while sleeper.now().timeIntervalSince(start) < egressWait {
            tries += 1
            last = try lima.shell(Names.instance, ["curl", "-4", "-sS", "-m", "8", "-o", "/dev/null", "-w", "%{http_code}", url], timeout: 30)
            if last.ok { break }
            sleeper.sleep(5)
        }
        guard last.ok else {
            throw HelperError("the VM can't reach \(url) after \(Int(egressWait)) s (\(tries) tries): \(last.tail)")
        }
        progress.log("the VM reaches \(host) (after \(tries) tr\(tries == 1 ? "y" : "ies"), \(Int(sleeper.now().timeIntervalSince(start))) s)")
    }

    func stepProvision() throws -> String {
        guard let src = options.provision else {
            progress.log("no provision.sh given: the VM is left as Lima made it")
            return "skipped (no --provision-script)"
        }
        guard let ollamaURL = store.record.ollamaURL else { throw HelperError("the Ollama step didn't run") }
        do {
            let note = try provision(src, ollamaURL: ollamaURL)
            try releaseKit()
            return note
        } catch {
            // The VM must start without the stick, whatever happened.
            if store.record.kitMount != nil {
                do { try releaseKit() } catch let e { progress.log("note: taking the offline kit out of the VM failed (\(e)): the next run takes it out") }
            }
            throw error
        }
    }

    func provision(_ src: ProvisionSource, ollamaURL: String) throws -> String {
        // 0755: provision.sh clones the bundle as its service user, which
        // must be able to reach it (nothing here is secret: the script, the
        // repository, the public allowed_signers). 0700 made git say the
        // bundle "does not exist" (2026-10-30).
        let mk = try lima.shell(Names.instance, ["sudo", "install", "-d", "-o", "root", "-g", "root", "-m", "0755", ProvisionSource.guestDir])
        guard mk.ok else { throw HelperError("can't make \(ProvisionSource.guestDir) in the VM: \(mk.tail)") }
        if let kit = options.kit {
            progress.log("offline kit: no internet check in the VM (nothing is downloaded); provision.sh reads the kit at \(KitNames.guestMount)")
            // The mount is there and is this kit (a stick swapped or taken
            // out since the check would be read here).
            let r = try lima.shell(Names.instance, ["sudo", "test", "-f", KitNames.guestMount + "/" + KitNames.kitJSON])
            guard r.ok else {
                throw HelperError("The VM can't see the offline kit at \(KitNames.guestMount) (is the stick on \(kit.report.place) still plugged in?). Plug it in and run Setup again.")
            }
        } else {
            try waitEgress()
        }
        try guestInstall(src.script, ProvisionSource.guestScript)
        if let b = src.repoBundle { try guestInstall(b, ProvisionSource.guestBundle) }
        if let s = src.allowedSigners { try guestInstall(s, ProvisionSource.guestSigners) }
        // The identity backup: root's only, for this one run, then gone
        // (provision.sh reads it as root and hands it to the core's python,
        // which refuses to replace a different identity already there).
        var restore: String?
        if let id = options.restoreIdentity {
            try guestInstall(data: id, name: "the house identity backup", IdentityBackup.guestFile, mode: "0600")
            restore = IdentityBackup.guestFile
        }
        defer {
            if restore != nil { _ = try? lima.shell(Names.instance, ["sudo", "rm", "-f", IdentityBackup.guestFile]) }
        }
        let args = ProvisionArgs.build(source: src, answers: options.answers, ollamaURL: ollamaURL,
                                       sttURL: store.record.sttURL, sttModel: store.record.sttModel, restoreIdentity: restore,
                                       offlineKit: options.kit == nil ? nil : KitNames.guestMount, noAIModels: options.kit?.ai == false)
        let logFile = layout.logs.appendingPathComponent("provision.log")
        if !store.record.has(.file, path: logFile.path) {
            try record(.init(kind: .file, path: logFile.path, keep: .logs, step: "provision"))
        }
        // Appended to: a repair run keeps the first install's log above it.
        if !FileManager.default.fileExists(atPath: logFile.path) {
            FileManager.default.createFile(atPath: logFile.path, contents: nil)
        }
        let log = FileHandle(forWritingAtPath: logFile.path)
        defer { try? log?.close() }
        log?.seekToEndOfFile()
        log?.write(Data("==== provision.sh run, \(HostFiles.iso(Date())) ====\n".utf8))
        progress.log("provision.sh \(args.joined(separator: " "))")
        var final: ProvisionProgress?
        var lastPercent = -1
        let r = try lima.shell(Names.instance, ["sudo", "bash", ProvisionSource.guestScript] + args, timeout: 3 * 3600) { line in
            log?.write(Data((line + "\n").utf8))
            guard let p = ProvisionProgress.parse(line) else { return }
            if p.final { final = p }
            if p.state == "start" || p.state == "fail" || (p.percent ?? 0) >= lastPercent + 10 {
                lastPercent = p.percent ?? lastPercent
                self.progress.event(step: "provision", state: "progress", message: p.plainLine)
            }
        }
        if !r.stderr.isEmpty { log?.write(Data(r.stderr.utf8)) }
        guard let f = final else { throw HelperError("provision.sh ended without its final line (exit \(r.status)); see \(logFile.path)") }
        guard f.result == "ok", r.ok else {
            throw HelperError("provision.sh: \(f.result ?? "?") at \(f.failedStep ?? "?"): \(f.message ?? ""); see \(logFile.path)")
        }
        if let k = options.kit {
            try store.update { $0.installedFromKit = "\(k.report.version ?? "?") \(k.report.tag ?? "?") \(k.report.commit ?? "?")" }
        }
        // Never fatal (provision.sh's phone-app step): the install goes on,
        // and Setup's last page says so (SetupModel.handle).
        if f.phoneApp == false {
            progress.event(step: "phone-app", state: "missing", message: ProvisionProgress.phoneAppMissing)
            return "provision.sh ok; the phone app couldn't be downloaded"
        }
        return "provision.sh ok"
    }

    func stepHostFiles() throws -> String {
        guard let lan = lanAddress() else { throw HelperError("this Mac has no LAN IPv4 address to hand satellites") }
        let now = sleeper.now()
        let engine = HostFiles.aiEngineVersion(mode: layout.mode, ollama: options.ollama, internet: options.internet, pins: try? pins())
        for (path, data) in [(HostFiles.lanFile, try HostFiles.lanJSON(lan, at: now)),
                             (HostFiles.sideFile, try HostFiles.sideJSON(version: options.macVersion, commit: options.commit, at: now,
                                                                         updates: layout.mode == .system, cardHelper: layout.mode == .system,
                                                                         aiEngine: engine))] {
            let r = try lima.shell(Names.instance, ["sudo", "sh", "-c", HostFiles.guestWriteScript(path: path)], stdin: data)
            guard r.ok else { throw HelperError("can't write \(path) in the VM: \(r.tail)") }
        }
        // Read back by the core's own reader, as the service user: the file
        // counts only if lan_address believes it.
        if options.provision != nil {
            let py = "from domovoi import lan_address; print(lan_address.host_lan_ipv4())"
            let r = try lima.shell(Names.instance, ["sudo", "-u", "domovoi", "sh", "-c", "cd /opt/domovoi && .venv/bin/python -c '\(py)'"])
            let seen = r.stdout.split(separator: "\n").last.map(String.init)?.trimmingCharacters(in: .whitespaces)
            guard r.ok, seen == lan.ipv4 else {
                throw HelperError("the core doesn't take lan.json's address (it read \(seen ?? "nothing")): \(r.tail)")
            }
            return "lan.json \(lan.ipv4) (\(lan.interface ?? "?")), read back by the core; side.json \(options.macVersion)"
        }
        return "lan.json \(lan.ipv4) (\(lan.interface ?? "?")); side.json \(options.macVersion)"
    }

    /// The household's way in (Phase 4; PLAN 4.2a, 4.8): one network sync
    /// now (the pf redirect from the Mac's LAN address to the VM, lan.json),
    /// then the root helper's LaunchDaemon, which keeps both up as the
    /// network changes, publishes domovoi.local and watches the media
    /// folders. System install only: the user mode changes nothing of the
    /// Mac's own. A Mac with no home network now, or a pf.conf someone
    /// rewrote, doesn't stop the install: Domovoi works on this Mac, and the
    /// step says why the household can't reach it yet.
    func stepLan() throws -> String {
        guard layout.mode == .system else { return "skipped (the user mode doesn't change this Mac's network)" }
        try record(.init(kind: .hostNetwork, label: PfRules.anchor, keep: .program, step: "lan"))
        for f in NetworkSync.files(layout) where !store.record.has(.file, path: f.path) {
            try record(.init(kind: .file, path: f.path, keep: .program, step: "lan"))
        }
        let sync = NetworkSync(layout: layout, lima: lima, runner: runner, fileOps: fileOps, log: progress.log)
        sync.readInterfaces = readInterfaces
        sync.fallbackAddress = lanAddress
        sync.pf.pfConf = pfConf
        let status = try sync.sync(refreshVM: true)

        let logFile = layout.logs.appendingPathComponent("service.log")
        if !store.record.has(.file, path: logFile.path) && !FileManager.default.fileExists(atPath: logFile.path) {
            try record(.init(kind: .file, path: logFile.path, keep: .logs, step: "lan"))
        }
        let text = try Template.render(template("launchd/\(Labels.helper).plist"), values: [
            "LABEL": Labels.helper, "HELPER": Template.xmlEscape(layout.helperProgram.path), "LOG_FILE": Template.xmlEscape(logFile.path),
        ])
        let plist = try LaunchdPlist(text: text)
        try record(.init(kind: .launchdJob, path: layout.plist(Labels.helper).path, label: Labels.helper, domain: launchd.domain, keep: .program, step: "lan"))
        // Restarted on every run, so a repair or an upgrade runs the new helper.
        try launchd.install(plist, at: layout.plist(Labels.helper))

        let ifaces = status.interfaces.map { "\($0.name) \($0.ipv4)\($0.wifi == true ? " (Wi-Fi)" : "")" }.joined(separator: ", ")
        if let p = status.problem {
            progress.log("note: other devices can't reach Domovoi yet: \(p)")
            return "the helper is running; other devices can't reach Domovoi yet: \(p)"
        }
        return "phones and room speakers reach Domovoi at \(status.lanAddress ?? "?") (\(ifaces)) -> VM \(status.vm?.ipv4 ?? "?")"
    }

    /// The 8-word setup code the Linux side wrote for the first admin
    /// (provision.sh: the service user's ~/.domovoi/setup-code.txt), or nil
    /// when there is none (already claimed). Never logged.
    public func readSetupCode() throws -> String? {
        let r = try lima.shell(Names.instance, ["sudo", "-u", "domovoi", "cat", "/home/domovoi/.domovoi/setup-code.txt"], timeout: 60)
        guard r.ok else { return nil }
        let code = r.stdout.trimmingCharacters(in: .whitespacesAndNewlines)
        return SetupCode.isWellFormed(code) ? code : nil
    }

    public func health() -> (web: Bool, core: Bool) {
        let w = http.get("http://127.0.0.1:\(options.ports.web)/api/health", timeout: 5)?.status == 200
        let c = http.get("http://127.0.0.1:\(options.ports.core)/v1/health", timeout: 5)?.status == 200
        return (w, c)
    }

    func stepHealth() throws -> String {
        guard options.provision != nil else { return "skipped (nothing provisioned)" }
        let start = sleeper.now()
        var h = (web: false, core: false)
        while sleeper.now().timeIntervalSince(start) < healthWait {
            h = health()
            if h.web && h.core { return "web 127.0.0.1:\(options.ports.web) and core 127.0.0.1:\(options.ports.core) healthy" }
            sleeper.sleep(3)
        }
        throw HelperError("not healthy after \(Int(healthWait)) s: web \(h.web ? "ok" : "down"), core \(h.core ? "ok" : "down")")
    }
}
