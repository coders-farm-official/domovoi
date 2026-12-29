import Foundation

/// A ringer that serves both kinds of call: calls at home (``CallsRinger``)
/// and calls from away (``AwayCallsRinger``), on one system call screen.
/// The app's is CallKit's; a test's is a recording. The stack hands it the
/// two models once they exist, so its answer and decline reach them.
@MainActor
public protocol CallsStackRinger: CallsRinger, AwayCallsRinger {
    var model: CallsModel? { get set }
    var away: AwayCallsModel? { get set }
}

/// Calls (1.6.0) as the app builds them at launch: ``CallsModel`` (at home)
/// and ``AwayCallsModel`` (from away), their one shared ringer, and the two
/// sinks that tell them the server or the network changed.
///
/// This is the app's `CallsAppWiring` minus the platform pieces (CallKit,
/// AVAudioSession, the microphone prompt, `UIApplication`), which come in as
/// parameters. It lives here so a test can build the stack the way launch
/// does, with fakes, and a crash in the wiring is caught on the Mac.
@MainActor
public final class CallsStack {

    public let model: CallsModel
    public let away: AwayCallsModel
    private let container: AppContainer
    private var sinks: [Int] = []
    #if canImport(Network)
    /// Tells ``AwayCallsModel`` whether the phone has internet, for the Call buttons.
    private let internetWatch = PhoneInternetWatch()
    #endif

    /// - Parameters:
    ///   - audio, session, permission: called once for each model, in the
    ///     order the models are built (home, then away).
    ///   - busyElsewhere: a call on the phone network, or in another app,
    ///     that isn't one of Domovoi's. Both models are given it.
    public init(
        container: AppContainer,
        ringer: any CallsStackRinger,
        vault: CallsRingKeyVault,
        transport: any DropInSocketTransport,
        memory: any AwayCallMemory,
        audio: () -> any DropInAudio,
        session: () -> PlayerAudioSessionControl,
        permission: () -> any DropInMicPermission,
        speaker: @MainActor @escaping (Bool) -> Void,
        busyElsewhere: @MainActor @escaping () -> Bool
    ) {
        self.container = container
        let model = CallsModel(
            deps: CallsDeps(
                client: container.client,
                vault: vault,
                pinnedFingerprint: CallsDeps.pinnedFingerprint(gate: container.identity, pins: container.store),
                transport: transport,
                audio: audio(),
                session: session(),
                permission: permission(),
                busyElsewhere: busyElsewhere
            ),
            ringer: ringer
        )
        self.model = model
        ringer.model = model
        let away = AwayCallsModel(
            deps: AwayCallsDeps(
                memory: memory,
                server: { container.client.baseURL },
                audio: audio(),
                session: session(),
                permission: permission(),
                speaker: speaker,
                busyElsewhere: busyElsewhere
            ),
            ringer: ringer
        )
        self.away = away
        ringer.away = away
        #if canImport(Network)
        internetWatch.start { [weak away] up in away?.noteInternet(up) }
        #endif
        sinks.append(container.onServerChange { Task { @MainActor in model.serverChanged(); away.serverChanged() } })
        sinks.append(container.onNetworkChange { Task { @MainActor in model.networkChanged() } })
    }

    /// Stop listening to the container. The app never calls this (the stack
    /// lives as long as the app); a test does, so the models can be freed.
    func stop() {
        #if canImport(Network)
        internetWatch.stop()
        #endif
        guard let first = sinks.first, let second = sinks.last, sinks.count == 2 else { return }
        container.removeServerChangeSink(first)
        container.removeNetworkChangeSink(second)
        sinks = []
    }
}
