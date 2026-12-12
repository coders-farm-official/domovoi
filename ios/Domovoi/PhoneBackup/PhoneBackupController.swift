@preconcurrency import Photos
import BackgroundTasks
import DomovoiKit
import Foundation
import Observation
import UIKit

/// Phone backup on this phone: what the person chose, what the house says,
/// and the one run at a time (``PhoneBackupEngine``).
///
/// Runs when the person asks, when the app comes to the front (at most every
/// 15 minutes), and in an opportunistic background task
/// (``PhoneBackupBackground``): "Backed up when the phone lets the app run."
/// Home network only: the house refuses the away path (`away`), and a house
/// that doesn't answer is "paused until home" too.
@MainActor
@Observable
final class PhoneBackupController {

    enum Phase: Equatable {
        case idle
        case checking
        case reading
        case running
        case waiting(seconds: Int64)
        case finished
        case paused(String)
        /// `limit_reached`, `house_full`, `no_pictures_folder`: the house's
        /// `detail`, exactly.
        case stopped(String)
        case notAllowed(String)
        case failed(String)
    }

    private(set) var phase: Phase = .idle
    private(set) var status: PhoneBackupStatus?
    /// Why the status read was refused (the house's words), if it was.
    private(set) var statusRefusal: String?
    private(set) var done = 0
    private(set) var total = 0
    private(set) var current: String?
    private(set) var converting = false
    private(set) var voicePaused = false
    private(set) var lastSummary: PhoneBackupSummary?
    private(set) var choice = PhoneBackupSettings.Choice()
    /// What the summary shows before the first backup.
    private(set) var plan: Plan?
    private(set) var phoneFreeBytes: Int64?

    struct Plan: Equatable {
        var photos = 0
        var videos = 0
        var folderFiles = 0
        var folderBytes: Int64 = 0
    }

    var running: Bool { task != nil }

    let model: ShellModel
    private let place = UserDefaultsSavedState(key: PhoneBackupSettings.key)
    private var settings: PhoneBackupSettings
    private var task: Task<Void, Never>?
    private var lastAutoRun: Date?
    private var systemTime: UIBackgroundTaskIdentifier = .invalid
    @ObservationIgnored private var observers: [any NSObjectProtocol] = []

    init(model: ShellModel) {
        self.model = model
        settings = PhoneBackupSettings.read(place)
        reloadChoice()
        watchTheApp()
        // The household side can be built after the app first became active
        // (it is built when first shown): look once, a moment after start.
        Task { @MainActor [weak self] in
            try? await Task.sleep(for: .seconds(5))
            self?.cameToTheFront()
        }
    }

    private var server: String { model.container.store.serverURL }

    // MARK: - who may back up

    /// Why this phone can't back up, said before asking the house: a room,
    /// an unpaired phone, a shared screen, or a phone that is nobody's. Nil:
    /// it may (the house still has the last word).
    var localGate: String? {
        if HouseholdLock.shared.roomModeActive { return PhoneBackupStrings.roomMode }
        if !model.isPaired { return PhoneBackupStrings.gate("not_paired") }
        if model.visibility.sharedScreen { return PhoneBackupStrings.gate("shared_screen") }
        _ = model.ownerRevision
        if model.owners.deviceOwner(for: server) == nil { return PhoneBackupStrings.gate("no_owner") }
        return nil
    }

    /// Home's card shows only where backup can work.
    var cardShown: Bool { localGate == nil }

    var photosAccess: PHAuthorizationStatus { PHPhotoLibrary.authorizationStatus(for: .readWrite) }

    // MARK: - choices

    func reloadChoice() {
        choice = settings.choice(for: server)
    }

    private func saveChoice(_ change: (inout PhoneBackupSettings.Choice) -> Void) {
        var c = settings.choice(for: server)
        change(&c)
        settings.set(c, for: server)
        settings.write(place)
        choice = c
    }

    func setPhotos(_ on: Bool) { saveChoice { $0.photos = on } }

    func setFolder(_ path: String, on: Bool) {
        saveChoice { c in
            c.folders.removeAll { $0 == path }
            if on { c.folders.append(path) }
        }
    }

    func askForPhotos() async {
        _ = await PHPhotoLibrary.requestAuthorization(for: .readWrite)
        await load()
    }

    /// The folders Files knows about (picked there or here).
    func pickedFolders() -> PhoneFolderBookmarks { PhoneFolderBookmarks() }

    // MARK: - reading what the summary shows

    /// The house's status, this phone's free space, and what there is to
    /// back up. Asked when the screen opens.
    func load() async {
        reloadChoice()
        phoneFreeBytes = Self.phoneFree()
        guard localGate == nil else { return }
        let house = PhoneBackupClientHouse(client: model.container.client, server: server, identity: model.container.identity)
        if let why = await house.unprovedLine() {
            statusRefusal = why
            plan = await makePlan()
            return
        }
        do {
            status = try await house.status()
            statusRefusal = nil
        } catch let r as PhoneBackupRefusal {
            switch PhoneBackupRules.action(for: r) {
            case .pausedUntilHome: statusRefusal = PhoneBackupStrings.pausedUntilHomeLine
            case .notAllowed(_, let detail), .stop(_, let detail): statusRefusal = detail
            default: statusRefusal = r.detail ?? PhoneBackupStrings.failedFallback
            }
        } catch {
            statusRefusal = PhoneBackupStrings.failedFallback
        }
        plan = await makePlan()
    }

    /// What is new since the last backup: the Photos library's count less
    /// what the ledger has sent, and the picked folders' files and bytes
    /// less what it has.
    private func makePlan() async -> Plan {
        var plan = Plan()
        let ledger: PhoneBackupLedger = status.map {
            PhoneBackupLedger.decoded(PhoneBackupFileLedger.forApp(server: server, personID: $0.person.id).load())
        } ?? PhoneBackupLedger()
        if choice.photos, photosAccess == .authorized || photosAccess == .limited {
            let sent = (ledger.folders[PhoneBackupRules.photosKey] ?? [:]).values.filter(\.sent)
            let sentVideos = sent.filter { PhoneBackupRules.isVideo(path: $0.path) }.count
            let images = PHAsset.fetchAssets(with: .image, options: nil).count
            let videos = PHAsset.fetchAssets(with: .video, options: nil).count
            plan.photos = max(0, images - (sent.count - sentVideos))
            plan.videos = max(0, videos - sentVideos)
        }
        for source in folderSources() {
            guard let scan = try? await source.scan(assigned: [:], taken: [], changeToken: nil) else { continue }
            let known = ledger.folders[source.key] ?? [:]
            for item in scan.items {
                if let e = known[item.id], e.sent, e.size == item.size, e.mtimeMs == item.mtimeMs { continue }
                plan.folderFiles += 1
                plan.folderBytes += item.size ?? 0
            }
        }
        return plan
    }

    private func folderSources() -> [PhoneBackupFolderSource] {
        let picked = pickedFolders().folders
        return choice.folders.compactMap { path in
            picked.first { $0.path == path }.map { PhoneBackupFolderSource(folder: $0) }
        }
    }

    private func sources() -> [any PhoneBackupSource] {
        var out: [any PhoneBackupSource] = []
        if choice.photos, photosAccess == .authorized || photosAccess == .limited {
            out.append(PhoneBackupPhotosSource())
        }
        out.append(contentsOf: folderSources())
        return out
    }

    static func phoneFree() -> Int64? {
        let home = URL(fileURLWithPath: NSHomeDirectory())
        let values = try? home.resourceValues(forKeys: [.volumeAvailableCapacityForImportantUsageKey])
        return values?.volumeAvailableCapacityForImportantUsage
    }

    // MARK: - running

    /// "Start backup" on the summary: backup is on from now.
    func startFirst() {
        saveChoice { $0.enabled = true; $0.confirmed = true }
        PhoneBackupBackground.schedule()
        backUpNow()
    }

    func turnOff() {
        stop()
        saveChoice { $0.enabled = false }
        PhoneBackupBackground.cancel()
    }

    /// One run, now, unless one is going.
    func backUpNow() {
        guard task == nil else { return }
        task = Task { [weak self] in
            guard let self else { return }
            _ = await self.run()
            self.task = nil
        }
    }

    func stop() {
        task?.cancel()
    }

    /// A background task's run (``PhoneBackupBackground``). True when it
    /// finished (or there was nothing to do).
    func runInBackground() async -> Bool {
        reloadChoice()
        guard choice.enabled, choice.confirmed, localGate == nil else { return true }
        if let task {
            await task.value
            return true
        }
        let outcome = await run()
        if case .finished = outcome { return true }
        return false
    }

    @discardableResult
    private func run() async -> PhoneBackupOutcome? {
        reloadChoice()
        if let gate = localGate {
            phase = .notAllowed(gate)
            return nil
        }
        let sources = sources()
        let server = self.server
        let house = PhoneBackupClientHouse(client: model.container.client, server: server, identity: model.container.identity)
        let lock = HouseholdLock.shared
        let engine = PhoneBackupEngine(
            house: house,
            ledgerFor: { PhoneBackupFileLedger.forApp(server: server, personID: $0.person.id) },
            hooks: PhoneBackupEngine.Hooks(
                voiceTurn: { PhoneBackupVoiceTurn.active },
                roomMode: { lock.roomModeActive },
                report: { [weak self] event in Task { @MainActor in self?.apply(event) } }
            )
        )
        phase = .checking
        done = 0
        total = 0
        current = nil
        holdSystemTime()
        let outcome = await engine.run(sources: sources)
        releaseSystemTime()
        current = nil
        converting = false
        voicePaused = false
        lastSummary = outcome.summary ?? lastSummary
        switch outcome {
        case .finished(let s):
            phase = .finished
            saveChoice { c in
                c.lastFinishedMs = Int64(Date().timeIntervalSince1970 * 1000)
                c.lastSkipped = s.skipped
                c.lastCopyFailures = s.copyFailures
            }
        case .stopped(_, let detail, let s):
            phase = .stopped(detail)
            saveChoice { $0.lastSkipped = s.skipped; $0.lastCopyFailures = s.copyFailures }
        case .notAllowed(_, let detail):
            phase = .notAllowed(detail)
        case .pausedUntilHome(let detail, _):
            phase = .paused(detail ?? PhoneBackupStrings.pausedUntilHomeLine)
        case .roomMode:
            phase = .notAllowed(PhoneBackupStrings.roomMode)
        case .cancelled:
            phase = .idle
        case .failed(let detail, _):
            phase = .failed(detail)
        }
        if let s = outcome.summary, let used = s.usedBytes, let st = status {
            status = PhoneBackupStatus(
                person: st.person, deviceName: st.deviceName, housePath: st.housePath,
                videosHousePath: st.videosHousePath, limitBytes: s.limitBytes ?? st.limitBytes, usedBytes: used,
                houseDisk: st.houseDisk, videosDisk: st.videosDisk, lastBackupAt: st.lastBackupAt,
                folders: st.folders, rules: st.rules
            )
        }
        return outcome
    }

    private func apply(_ event: PhoneBackupEvent) {
        switch event {
        case .checking: phase = .checking
        case .reading: phase = .reading
        case .status(let s): status = s
        case .progress(let d, let t):
            done = d
            total = t
            if case .waiting = phase { phase = .running }
            if phase == .reading || phase == .checking { phase = .running }
            voicePaused = false
        case .working(let name, let isConverting):
            current = name
            converting = isConverting
            voicePaused = false
            if case .waiting = phase { phase = .running }
        case .waiting(let ms):
            phase = .waiting(seconds: (ms + 999) / 1000)
        case .voicePause:
            voicePaused = true
        case .used(let used, let limit):
            if let st = status {
                status = PhoneBackupStatus(
                    person: st.person, deviceName: st.deviceName, housePath: st.housePath,
                    videosHousePath: st.videosHousePath, limitBytes: limit ?? st.limitBytes, usedBytes: used,
                    houseDisk: st.houseDisk, videosDisk: st.videosDisk, lastBackupAt: st.lastBackupAt,
                    folders: st.folders, rules: st.rules
                )
            }
        }
    }

    // MARK: - the app's comings and goings

    /// A run that is going when the app leaves gets the short time iOS
    /// gives to finish up; when that ends, it stops cleanly (the ledger is
    /// saved and the next run resumes the open uploads from `received`).
    private func holdSystemTime() {
        guard systemTime == .invalid else { return }
        systemTime = UIApplication.shared.beginBackgroundTask(withName: "Phone backup") { [weak self] in
            MainActor.assumeIsolated {
                self?.task?.cancel()
                self?.releaseSystemTime()
            }
        }
    }

    private func releaseSystemTime() {
        guard systemTime != .invalid else { return }
        UIApplication.shared.endBackgroundTask(systemTime)
        systemTime = .invalid
    }

    private func watchTheApp() {
        let centre = NotificationCenter.default
        observers.append(centre.addObserver(
            forName: UIApplication.didBecomeActiveNotification, object: nil, queue: .main
        ) { [weak self] _ in
            MainActor.assumeIsolated { self?.cameToTheFront() }
        })
        observers.append(centre.addObserver(
            forName: UIApplication.didEnterBackgroundNotification, object: nil, queue: .main
        ) { [weak self] _ in
            MainActor.assumeIsolated {
                guard let self, self.choice.enabled else { return }
                PhoneBackupBackground.schedule()
            }
        })
    }

    /// Back up when the app comes to the front, at most every 15 minutes.
    func cameToTheFront() {
        reloadChoice()
        guard choice.enabled, choice.confirmed, task == nil, localGate == nil else { return }
        if let last = lastAutoRun, Date().timeIntervalSince(last) < 15 * 60 { return }
        lastAutoRun = Date()
        backUpNow()
    }
}

/// The opportunistic background run: a `BGProcessingTask` the system starts
/// when it likes (usually on the charger, overnight), with the network.
enum PhoneBackupBackground {

    /// Listed in Info.plist's `BGTaskSchedulerPermittedIdentifiers`.
    static let identifier = "com.domovoi.app.phone-backup"

    /// Before the app finishes launching (``DomovoiApp``'s `init`).
    static func register(scene: RoomModeScene) {
        // The handler runs on a background queue and hands over to the main
        // actor: only Sendable lets cross (a captured `weak var` is a
        // mutable capture, which Swift 6.2's region checker refuses to send).
        let sceneRef = WeakScene(scene: scene)
        BGTaskScheduler.shared.register(forTaskWithIdentifier: identifier, using: nil) { task in
            let box = TaskBox(task: task)
            Task { @MainActor in
                // A room never backs up, and no household is built for it.
                guard let scene = sceneRef.scene, !scene.roomActive else {
                    box.task.setTaskCompleted(success: true)
                    return
                }
                let backup = scene.householdRoot().backup
                schedule()
                let run = Task { await backup.runInBackground() }
                box.task.expirationHandler = { run.cancel() }
                let ok = await run.value
                box.task.setTaskCompleted(success: ok)
            }
        }
    }

    static func schedule() {
        let request = BGProcessingTaskRequest(identifier: identifier)
        request.requiresNetworkConnectivity = true
        request.requiresExternalPower = true
        request.earliestBeginDate = Date(timeIntervalSinceNow: 15 * 60)
        try? BGTaskScheduler.shared.submit(request)
    }

    static func cancel() {
        BGTaskScheduler.shared.cancel(taskRequestWithIdentifier: identifier)
    }

    final class TaskBox: @unchecked Sendable {
        let task: BGTask
        init(task: BGTask) { self.task = task }
    }

    /// The scene, held weakly, as a value that may cross to the main actor
    /// (RoomModeScene is main-actor isolated, so its reference is Sendable).
    struct WeakScene: Sendable {
        weak var scene: RoomModeScene?
    }
}
