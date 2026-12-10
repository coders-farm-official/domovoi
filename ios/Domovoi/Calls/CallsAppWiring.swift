import AVFoundation
import CallKit
import DomovoiKit
import UIKit
import UserNotifications

/// Calls (1.6.0, C1) in the app: the model, the system call screen, and the
/// app's life.
///
/// **When this iPhone rings.** While the app is open, and for the short
/// background time iOS gives an app after it leaves the screen
/// (`beginBackgroundTask`, about half a minute): "open or recently used", the
/// owner's choice (core-0229/0230). There is no push server, ever, so a
/// closed or suspended app holds no line and the house says the phone isn't
/// connected. A call that was answered keeps going in the background on the
/// `audio` background mode the app already has.
///
/// **No `voip` background mode.** Without PushKit it buys nothing on current
/// iOS (the keep-alive handler it once allowed is gone since iOS 10), and App
/// Review asks why an app declares it. CallKit needs no entitlement or
/// Info.plist key to report an incoming call while the app runs.
///
/// **Local Push Connectivity** (an `NEAppPushProvider` extension that keeps
/// a line on the home Wi-Fi while the app is closed) needs Apple's
/// entitlement and a new app extension target; neither is added
/// (`ios/README.md`, "Calls").
@MainActor
final class CallsAppWiring {

    let model: CallsModel
    /// Calls from away (C2/C3): calling a room, and a room's ring while the
    /// app runs away from home. Shares the system call screen with C1.
    let away: AwayCallsModel
    private let ringer: CallKitRinger
    private var background: UIBackgroundTaskIdentifier = .invalid
    private var sinks: [Int] = []
    private let container: AppContainer

    init(container: AppContainer) {
        self.container = container
        let ringer = CallKitRinger()
        let observer = CXCallObserver()
        self.ringer = ringer
        let model = CallsModel(
            deps: CallsDeps(
                client: container.client,
                vault: CallsRingKeyVault(),
                pinnedFingerprint: CallsDeps.pinnedFingerprint(gate: container.identity, pins: container.store),
                transport: URLSessionDropInTransport(),
                audio: DropInAudioEngine(),
                session: AVAudioSessionControl(),
                permission: AVAudioMicPermission(),
                // A call on the phone network (or in another app) that isn't
                // one of Domovoi's: the house is told "busy".
                busyElsewhere: { [weak ringer] in
                    observer.calls.contains { !$0.hasEnded && !(ringer?.owns($0.uuid) ?? false) }
                }
            ),
            ringer: ringer
        )
        self.model = model
        ringer.model = model
        let away = AwayCallsModel(
            deps: AwayCallsDeps(
                memory: DefaultsAwayCallMemory(),
                server: { container.client.baseURL },
                audio: DropInAudioEngine(),
                session: AVAudioSessionControl(),
                permission: AVAudioMicPermission(),
                speaker: { on in AwayCallSpeaker.route(speaker: on) },
                busyElsewhere: { [weak ringer] in
                    observer.calls.contains { !$0.hasEnded && !(ringer?.owns($0.uuid) ?? false) }
                }
            ),
            ringer: ringer
        )
        self.away = away
        ringer.away = away
        sinks.append(container.onServerChange { Task { @MainActor in model.serverChanged(); away.serverChanged() } })
        sinks.append(container.onNetworkChange { Task { @MainActor in model.networkChanged() } })
    }

    func forget(server: String) {
        model.forget(server: server)
        away.forget(server: server)
    }

    func roomMode(active: Bool) {
        model.roomModeChanged(active: active)
        away.roomModeChanged()
    }

    /// The scene's phase. Background: the line stays for as long as iOS lets
    /// the app run, then closes.
    func scene(active: Bool, background isBackground: Bool) {
        if active {
            endBackgroundTime()
            model.appBecameActive()
        } else if isBackground, background == .invalid {
            background = UIApplication.shared.beginBackgroundTask(withName: "Domovoi calls") { [weak self] in
                MainActor.assumeIsolated {
                    self?.model.appStoppedRunning()
                    self?.endBackgroundTime()
                }
            }
        }
    }

    private func endBackgroundTime() {
        guard background != .invalid else { return }
        UIApplication.shared.endBackgroundTask(background)
        background = .invalid
    }
}

/// The system's incoming-call screen (CallKit), while the app runs.
///
/// Answer and Decline on it are a person's taps, and they are the only way
/// they reach ``CallsModel/answer()`` and ``CallsModel/decline()``. When the
/// system won't show a call (CallKit refused it), the app's own card rings,
/// and a notification says who is calling when the app isn't on screen.
@MainActor
final class CallKitRinger: NSObject, CallsRinger, AwayCallsRinger, CXProviderDelegate {

    weak var model: CallsModel?
    /// Calls from away share this provider: one call at a time, either kind.
    weak var away: AwayCallsModel?
    private let provider: CXProvider
    private let controller = CXCallController()
    /// Calls this phone placed (calls from away), until they connect.
    private var placing: Set<UUID> = []
    /// The calls this provider reported, and those a CallKit action already
    /// ended (so they aren't reported ended twice).
    private var reported: Set<UUID> = []
    private var endedHere: Set<UUID> = []
    /// The "is calling" notifications posted where the system wouldn't ring.
    private var notified: [UUID: String] = [:]

    override init() {
        let configuration = CXProviderConfiguration()
        configuration.supportsVideo = false
        configuration.maximumCallGroups = 1
        configuration.maximumCallsPerCallGroup = 1
        configuration.supportedHandleTypes = [.generic]
        // The house keeps the call log; the phone's Recents doesn't.
        configuration.includesCallsInRecents = false
        provider = CXProvider(configuration: configuration)
        super.init()
        provider.setDelegate(self, queue: nil)
    }

    nonisolated func owns(_ id: UUID) -> Bool {
        MainActor.assumeIsolated { reported.contains(id) }
    }

    func ring(_ ring: CallsRing, id: UUID) async -> Bool {
        let update = CXCallUpdate()
        update.remoteHandle = CXHandle(type: .generic, value: ring.from.label)
        update.localizedCallerName = ring.from.label
        update.hasVideo = false
        update.supportsHolding = false
        update.supportsGrouping = false
        update.supportsUngrouping = false
        update.supportsDTMF = false
        do {
            try await provider.reportNewIncomingCall(with: id, update: update)
            reported.insert(id)
            return true
        } catch {
            if UIApplication.shared.applicationState != .active {
                notified[id] = "call-\(ring.callID)"
                await notify(id: "call-\(ring.callID)", title: CallsStrings.incoming(ring.from.label), timeSensitive: true)
            }
            return false
        }
    }

    func ringStopped(id: UUID, reason: CallsRingStop) {
        if let posted = notified.removeValue(forKey: id) {
            UNUserNotificationCenter.current().removeDeliveredNotifications(withIdentifiers: [posted])
        }
        guard reported.contains(id), !endedHere.contains(id) else { return }
        let why: CXCallEndedReason
        switch reason {
        case .answeredElsewhere: why = .answeredElsewhere
        case .callerEnded: why = .remoteEnded
        case .unanswered: why = .unanswered
        case .declinedHere: why = .declinedElsewhere
        case .failed: why = .failed
        }
        provider.reportCall(with: id, endedAt: nil, reason: why)
        reported.remove(id)
    }

    func callConnected(id: UUID) {
        // A call this phone placed: the system's screen moves to connected.
        if placing.remove(id) != nil { provider.reportOutgoingCall(with: id, connectedAt: nil) }
    }

    /// A call from away this phone places: the system's call screen and the
    /// green pill carry it, as a call the phone made.
    func outgoing(id: UUID, label: String) {
        let action = CXStartCallAction(call: id, handle: CXHandle(type: .generic, value: label))
        action.contactIdentifier = label
        controller.request(CXTransaction(action: action)) { [weak self] error in
            guard error == nil else { return }
            Task { @MainActor in
                guard let self else { return }
                self.reported.insert(id)
                self.placing.insert(id)
                let update = CXCallUpdate()
                update.remoteHandle = CXHandle(type: .generic, value: label)
                update.localizedCallerName = label
                update.hasVideo = false
                update.supportsHolding = false
                update.supportsGrouping = false
                update.supportsUngrouping = false
                update.supportsDTMF = false
                self.provider.reportCall(with: id, updated: update)
                self.provider.reportOutgoingCall(with: id, startedConnectingAt: nil)
            }
        }
    }

    func callEnded(id: UUID) {
        placing.remove(id)
        if let posted = notified.removeValue(forKey: id) {
            UNUserNotificationCenter.current().removeDeliveredNotifications(withIdentifiers: [posted])
        }
        guard reported.contains(id), !endedHere.contains(id) else { return }
        provider.reportCall(with: id, endedAt: nil, reason: .remoteEnded)
        reported.remove(id)
    }

    func missed(_ ring: CallsRing) {
        Task { await notify(id: "missed-\(ring.callID)", title: CallsStrings.missed(ring.from.label), timeSensitive: false) }
    }

    private func notify(id: String, title: String, timeSensitive: Bool) async {
        let content = UNMutableNotificationContent()
        content.title = title
        content.sound = .default
        content.interruptionLevel = timeSensitive ? .timeSensitive : .active
        try? await UNUserNotificationCenter.current().add(UNNotificationRequest(identifier: id, content: content, trigger: nil))
    }

    // MARK: - CXProviderDelegate (main queue: `setDelegate(_:queue: nil)`)

    nonisolated func providerDidReset(_ provider: CXProvider) {
        MainActor.assumeIsolated {
            reported.removeAll()
            placing.removeAll()
            model?.hangUp()
            away?.hangUp()
        }
    }

    nonisolated func provider(_ provider: CXProvider, perform action: CXAnswerCallAction) {
        let id = action.callUUID
        let taken = MainActor.assumeIsolated { () -> Bool in
            // A person's tap on the system's Answer.
            if let away, away.call?.id == id {
                Task { await away.answer() }
                return true
            }
            guard let model, model.call?.id == id else { return false }
            Task { await model.answer() }
            return true
        }
        if taken { action.fulfill() } else { action.fail() }
    }

    nonisolated func provider(_ provider: CXProvider, perform action: CXEndCallAction) {
        let id = action.callUUID
        MainActor.assumeIsolated {
            endedHere.insert(id)
            reported.remove(id)
            // Decline while it rings, hang up once answered.
            if model?.call?.id == id { model?.hangUp() }
            if away?.call?.id == id { away?.hangUp() }
        }
        action.fulfill()
    }

    nonisolated func provider(_ provider: CXProvider, perform action: CXSetMutedCallAction) {
        let muted = action.isMuted
        let id = action.callUUID
        MainActor.assumeIsolated {
            if away?.call?.id == id { away?.setMuted(muted) } else { model?.setMuted(muted) }
        }
        action.fulfill()
    }

    /// The system's own Start for a call from away this app asked for.
    nonisolated func provider(_ provider: CXProvider, perform action: CXStartCallAction) {
        action.fulfill()
    }
}

/// Speaker or earpiece for a call from away. The call's session is
/// ``PlayerAudioCategory/recording`` (`.playAndRecord` with
/// `.defaultToSpeaker`), so the earpiece needs the option off.
enum AwayCallSpeaker {
    @MainActor static func route(speaker on: Bool) {
        let session = AVAudioSession.sharedInstance()
        if on {
            try? session.setCategory(.playAndRecord, mode: .spokenAudio, options: [.defaultToSpeaker])
            try? session.overrideOutputAudioPort(.speaker)
        } else {
            try? session.setCategory(.playAndRecord, mode: .spokenAudio, options: [])
            try? session.overrideOutputAudioPort(.none)
        }
    }
}
