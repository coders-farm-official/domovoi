import Foundation
import Observation
import Synchronization

/// Everything the shell's views read, and the only place the app's lifecycle
/// is acted on.
///
/// This is `android/.../ui/shell/AppShell.kt`'s **state**, without its
/// drawing: the `remember`s, the `LaunchedEffect`s and the
/// `repeatOnLifecycle` blocks of a 1,060-line composable, as one observable
/// object whose every decision is a function this package's tests can drive.
/// Android's live where they are drawn, which is why `AppShell.kt` has no
/// test of its own and the three `ShellMode` files have all of them.
///
/// It lives in `DomovoiKit` rather than beside the views for a reason that is
/// about this project rather than about architecture: `ios/scripts/pkgtest.sh`
/// compiles and tests **the packages**, and the app target has never been
/// through `xcodebuild` (`ios/README.md`). Logic in a view here is logic that
/// nothing compiles and nothing can test. So the rule for this batch is: if a
/// view contains an `if` worth getting right, that `if` is in the wrong file.
///
/// ### What is deliberately not here
///
/// - **Toasts.** Shell chrome (map §7.10, ``ShellStrings/toastMs``), but
///   nothing in this batch raises one: every toast in the map comes from an
///   action on the picker, the pairing screen or Settings, which are part 3's
///   and later. A queue with no producer would be a guess at the shape.
/// - **The live socket** (`app.bus.connected`). I1-D's. Until it exists
///   ``connected`` is false, which is also the state an unpaired phone is
///   permanently in on Android — its socket is refused — so the reachability
///   probe is the only evidence either phone has in that state.
/// - **The container guard's banner and the sidebar badge counts.** Later
///   batches; ``ShellChrome`` takes the container banner as a parameter so
///   the batch that has one has somewhere to put it.
///
/// ### What arrived in this batch
///
/// **The player** (``player``). It is here and not on ``AppContainer``
/// because ``PlayerModel`` is `@MainActor` and `AppContainer` is `Sendable`
/// and not main-actor isolated, so a player cannot be a stored property of
/// it. This object is already handed to every screen as `model:`, which is
/// the other half of what the owner has to be.
@MainActor
@Observable
public final class ShellModel {

    public let container: AppContainer

    /// Admin on this phone, observable (1.5.0): the top bar's badge, Settings
    /// → Household → Admin on this phone, and Settings → Rooms' "Asking to
    /// join" all read this one, over ``AppContainer/admin``.
    public let admin: AdminModel

    /// Away chat (1.5.0): whether it is set up here, the offer after pairing,
    /// and the controller that decides when the Tor engine runs.
    public let away: AwayModel

    /// Whether this phone can start a chat on itself. See
    /// ``RouteVisibility/phoneCanChat`` — false until the on-device assistant
    /// exists, and this is the one place it is decided.
    public let phoneCanChat: Bool

    /// What the container can answer about the shell's state, re-read by
    /// ``refresh()``.
    public private(set) var inputs: AppContainer.ShellInputs

    /// The reachability verdict, published by the loop.
    public private(set) var unreachable = false

    /// The server that has answered at least once since the app opened (the
    /// live socket, or any HTTP answer). Until the active server has, the
    /// workspace is not shown (``ShellScreen/connecting``, then the phone's
    /// own media with a "Looking for" line), as `AppShell.kt` does since
    /// 2026-11-19. Kept as the server rather than a flag, so a switch of
    /// server starts over without anything having to reset it.
    public private(set) var answeredServer: String?

    /// The server a stretch of asking has gone ``lookingAfterMs`` without an
    /// answer from; cleared by an answer, never by a trip to the background.
    public private(set) var lookingServer: String?

    /// The active server has answered since the app opened.
    public var answeredOnce: Bool { answeredServer == inputs.serverURL }

    /// The active server is being looked for.
    public var looking: Bool { lookingServer == inputs.serverURL }

    /// The **active** server's capability manifest. ``Capabilities/empty``
    /// until a fetch for that server lands, which hides both gated screens —
    /// the rule a failed fetch has to follow.
    ///
    /// **Keyed to the server it came from**, as ``sharedScreenAnswer`` is. It
    /// was one value under one name, written only when a fetch landed, so a
    /// server switch left the previous server's manifest in force until the
    /// new server's fetch answered — and for good if that fetch failed or the
    /// new server's socket never came up: its Stations or Images on a server
    /// without our plugins. Android found the same in its shell (1413f8c9).
    /// Now a manifest from any other server counts as ``Capabilities/empty``
    /// (fail closed) the moment ``refresh()`` takes the new address, while
    /// the same server keeps its last manifest through a failed re-fetch (a
    /// socket reconnect on a flaky network).
    public var capabilities: Capabilities {
        guard capabilitiesFor == inputs.serverURL else { return .empty }
        return loadedCapabilities
    }

    private var loadedCapabilities: Capabilities = .empty
    private var capabilitiesFor: String?

    /// The live socket, as ``AppContainer/socket`` last reported it.
    ///
    /// **Not whether the server is reachable.** An unpaired phone's upgrade
    /// is refused `403`, so this is permanently false beside a server that
    /// plainly answers ``DomovoiClient/answers()`` — map §1.6, and the
    /// asymmetry ``reachabilityAction(serverURL:connected:phase:)`` depends
    /// on. The two facts stay two.
    public private(set) var connected = false

    /// The scene phase, as last reported.
    public private(set) var phase: ShellPhase = .active

    /// Whether the app has actually left the screen since it last arrived on
    /// it — Android's `onStop` having run, not `.inactive` having been seen.
    ///
    /// This exists because ``phase`` cannot answer it. A real return is
    /// `.background` → `.inactive` → `.active`, and a launch is
    /// `.inactive` → `.active`; the phase *before* the arrival is `.inactive`
    /// in both, so only a flag set at the departure tells them apart.
    /// ``scenePhaseChanged(to:sendRegister:)`` says what went wrong while
    /// this was inferred instead of recorded.
    ///
    /// **False at launch**, which is the whole point: nothing has departed
    /// yet, and ``AppContainer/start()`` has already done the arrival's work.
    ///
    /// Readable by tests rather than private, because the consequence is not
    /// visible from outside in a unit rig:
    /// ``StateSocket/attemptCount`` counts a *parked* socket re-asking its
    /// rule as well as a dial, and `refresh()`'s `wake()` does that on any
    /// arrival at `.active` by design — `testComingBackReAsksTheSocketsRule`
    /// depends on exactly that. So the counter moves either way and cannot
    /// separate a launch from a return. The behaviour is proved against the
    /// stub house instead, where a dial is a `/ws/state` upgrade in the
    /// server's log; this flag is what that proof turns on.
    private(set) var departed = false

    /// Whether this install is a shared screen (the kitchen tablet). A paired
    /// install counts as shared until the server says otherwise
    /// (``DeviceRegistry/isSharedScreen(answer:paired:)``); the answer
    /// arrives with the device register, which this batch now sends.
    ///
    /// **Nil for any server but the one that answered.** Android keeps these
    /// per server (`prefs.sharedScreens`, read back with
    /// `ServerCredentials.sharedAnswerFor(sharedAnswers, shellServerUrl)` —
    /// `AppShell.kt:390`), and one value under one name would carry server
    /// A's answer onto server B until B's register landed. One direction of
    /// that is actively wrong: a `false` from A would un-mask a paired
    /// install on B, where the conservative default is `shared` until the
    /// server says otherwise. So the answer is kept with the address it is
    /// about. `testASharedScreenAnswerDoesNotFollowTheServerSwitch` is that.
    /// Moves whenever a device key comes or goes (1.5.0). Carries no key.
    public private(set) var deviceKeyTick = 0

    public var sharedScreenAnswer: Bool? {
        guard sharedAnswerFor == inputs.serverURL else { return nil }
        return sharedAnswer
    }

    private var sharedAnswer: Bool?
    private var sharedAnswerFor: String?

    /// Where the workspace is.
    public var navigation = NavigationState()

    /// Which sheet is up over the shell, or nil for none — **at most one, by
    /// construction** (``ShellSheet``).
    ///
    /// Both of them are owned **here, above both shells**, and that is not
    /// stylistic (map §10.4): picking a side, or the server dropping out of
    /// reach, swaps the shell underneath, and a dialog owned by a shell would
    /// vanish mid-use.
    ///
    /// Settable so one `.sheet(item:)` can bind to it; the setter is also
    /// what drops the trust-again payload when that sheet goes away, so the
    /// payload cannot outlive the sheet that is about it.
    public var sheet: ShellSheet? {
        get { sheetUp }
        set {
            sheetUp = newValue
            if newValue != .trustAgain { trustAgain = nil }
        }
    }

    private var sheetUp: ShellSheet?

    /// Whether the connection dialog is the sheet that is up. Kept as a
    /// question because three call sites ask it; it is no longer a second
    /// piece of state.
    public var showConnection: Bool { sheetUp == .connection }

    /// The "trust it again" confirmation's payload, when the person has asked
    /// for it. Only ever non-nil for a mismatch that proved a key, and only
    /// while ``sheet`` is ``ShellSheet/trustAgain``.
    public private(set) var trustAgain: ChangedIdentity?

    /// Which of the local shell's tabs is showing.
    public private(set) var localTab = 0

    /// Whether this phone holds a saved audiobook, which is what gives the
    /// local shell an Audiobooks tab. The book store is a later batch's; it
    /// is false until something answers.
    public private(set) var savedBooks = false

    /// Bumped on every network change this model has been told about. A view
    /// that reads anything whose answer depends on which network this is —
    /// ``NetworkWatch/onLan`` — reads this too, so it is re-drawn when the
    /// answer could have changed. See ``AppContainer/onNetworkChange(_:)``.
    ///
    /// **This is the redraw key and not a staleness guard.** The values
    /// themselves are live reads, so nothing here can be stale; what was
    /// missing was any reason for SwiftUI to ask again.
    /// ``AppContainer/networkChangeCount`` is the container's own tally and a
    /// different number — they shared this name until a review said so.
    public private(set) var networkGeneration = 0

    /// "not now" on the pairing screen, and the token it was tapped with.
    ///
    /// Android holds it in `remember(deviceToken)` (`AppShell.kt:283`), so it
    /// resets on **any** token change and is not saved across process death —
    /// which is to say the pairing screen comes back, deliberately. Both
    /// properties of that lifetime are kept: the comparison below is the
    /// token key, and a fresh model is a fresh "not dismissed".
    private var dismissedPairing = false
    private var dismissedWithToken: String?

    private let driver: ReachabilityDriver
    private let registering = RegisterCadence()
    private let clock: @Sendable () -> Int64
    private let tick: @Sendable (Int64) async throws -> Void

    /// The once-a-second re-read the token-trouble card's countdown needs.
    /// Nil whenever there is nothing to count — see ``isCountingDownAWait``.
    private var waitTick: Task<Void, Never>?
    private var waitTickGeneration = 0

    /// The toast's own dismissal, and which toast it is for.
    private var toastTask: Task<Void, Never>?
    private var toastGeneration = 0

    /// The container's network-change sink, so ``stop()`` can take it off
    /// again. Added and never removed until a review pointed out that a test
    /// building many models over one container leaks a closure per model.
    private var networkSink: Int?

    /// The container's token-health sink, for the same reason as
    /// ``networkSink``. See ``TokenHealth``'s `changed` note for what this
    /// being absent cost.
    private var tokenHealthSink: Int?

    private var selectionSink: Int?

    /// - Parameters:
    ///   - probe: one question to the server, for the reachability loop.
    ///     Android's `api.answers()`.
    ///   - clock: a monotonic millisecond clock, as
    ///     ``ReachabilityDriver/init(graceMs:probe:clock:wait:publish:)``
    ///     describes.
    ///   - wait: how the loop sleeps between probes. A test replaces it.
    ///   - tick: how the token-trouble card's countdown sleeps between
    ///     re-reads. Separate from `wait` because the two are driven by
    ///     different things and a test of one must not park the other.
    ///   - deviceSelf: what this install calls itself, for the device
    ///     register. Nil means nothing can send one, and
    ///     ``registerSender`` is then nil — see its note.
    ///   - listeners: this phone's "listening as" record. A test hands one
    ///     over a ``SavedStateBox``.
    ///   - player: how a player is built, for a test and for a platform with
    ///     no audio engine. Left out, it is ``systemPlayer(_:_:)`` — the real
    ///     AVFoundation one on iOS and nil everywhere else, and "everywhere
    ///     else" includes the macOS this package's tests build for.
    ///   - upNextAutoplay: this phone's Autoplay preference. Given (the app
    ///     hands ``UpNextAutoplayStore/shared``), the player gets the phone's
    ///     own Up next (``PhoneUpNext``); left out (a test's shell), it has
    ///     none and plays exactly as before.
    ///   - lookingWait: the ``lookingAfterMs`` timer of each stretch of
    ///     asking (``ReachabilityDriver``). A test replaces it.
    ///   - serverAnsweredAtStart: start as if the saved server had already
    ///     answered (``answeredServer``), so the workspace is drawn at once
    ///     rather than the Connecting screen. For a test's or a preview's
    ///     shell; the app leaves it false.
    public init(
        container: AppContainer,
        phoneCanChat: Bool = false,
        deviceSelf: (@Sendable () -> DeviceSelf)? = nil,
        listeners: PlayerListenerStore? = nil,
        owners: DeviceOwnerBook? = nil,
        listenOutbox: ListenOutbox? = nil,
        upNextAutoplay: UpNextAutoplayStore? = nil,
        player: ShellPlayerBuilder? = nil,
        probe: (@Sendable () async -> Bool)? = nil,
        clock: @Sendable @escaping () -> Int64 = TokenHealth.monotonicMs,
        wait: @Sendable @escaping (Int64) async throws -> Void = { try await Task.sleep(for: .milliseconds($0)) },
        tick: @Sendable @escaping (Int64) async throws -> Void = { try await Task.sleep(for: .milliseconds($0)) },
        lookingWait: @Sendable @escaping (Int64) async throws -> Void = { try await Task.sleep(for: .milliseconds($0)) },
        serverAnsweredAtStart: Bool = false
    ) {
        self.container = container
        self.admin = AdminModel(session: container.admin)
        self.away = ShellModel.awayModel(container: container, deviceSelf: deviceSelf)
        self.phoneCanChat = phoneCanChat
        // The id this phone uses at the ACTIVE server: the install's own,
        // unless the person started fresh there under a new one (1.5.0,
        // ``DeviceKeyStore``). Read at every call, like the server.
        let deviceSelf: (@Sendable () -> DeviceSelf)? = deviceSelf.map { base in
            let keys = container.deviceKeys
            let store = container.store
            return {
                let who = base()
                guard let id = keys.startedOverID(for: store.serverURL) else { return who }
                return DeviceSelf(deviceID: id, name: who.name, userAgent: who.userAgent)
            }
        }
        self.deviceSelf = deviceSelf
        let listenerStore = listeners ?? PlayerListenerStore()
        self.listeners = listenerStore
        // "This is me" and listening history (the CLAIM unit, 2026-11-14):
        // whose the phone is per server, and the outbox. Given by the app;
        // a shell built without them (a test's) keeps the owners in memory
        // and logs nothing.
        let owners = owners ?? DeviceOwnerBook(
            place: SavedStateBox(), vault: ClaimKeyVault(items: InMemoryKeychain())
        )
        self.owners = owners
        let store = container.store
        listenerStore.attach(book: owners, server: { store.serverURL })
        // The saved away-chat copy belongs to the person signed in on this phone.
        container.attachAwayCopyPerson { server in owners.deviceOwner(for: server).map { String($0.id) } }
        // The signed-in person changed (another is picked, they sign out, the phone
        // changes hands): the saved away copy goes at once, not only at its next use.
        let copyWatch = AwayCopyPersonWatch()
        let personScope = container.personScope
        personScope.observe(container.awayCopy, on: .person) { copy in
            if copyWatch.moved(to: personScope.current) { copy.forget() }
        }
        self.listens = Self.listenLog(
            container: container, outbox: listenOutbox, listeners: listenerStore, owners: owners,
            deviceSelf: deviceSelf
        )
        self.buildPlayer = player ?? ShellModel.systemPlayer
        self.upNextAutoplay = upNextAutoplay
        let startInputs = container.shellInputs()
        self.inputs = startInputs
        if serverAnsweredAtStart, !ServerCredentials.isBlank(startInputs.serverURL) {
            self.answeredServer = startInputs.serverURL
        }
        self.clock = clock
        self.tick = tick
        let client = container.client
        let relay = VerdictRelay()
        self.verdicts = relay
        let eventRelay = ReachEventRelay()
        self.reachEvents = eventRelay
        self.driver = ReachabilityDriver(
            probe: probe ?? { await client.answers() },
            clock: clock,
            wait: wait,
            lookingWait: lookingWait,
            events: { event in eventRelay.send(event) },
            publish: { verdict in relay.send(verdict) }
        )
        // Unclaimed server (UnclaimedServer.swift): each status read is sent
        // to the address it was asked of, and its answer is checked against
        // the store's current address when it lands.
        self.unclaimed = UnclaimedServerModel(
            server: container.store.serverURL,
            read: { asked in await UnclaimedServerModel.read(using: client, server: asked) },
            activeServer: { [container] in container.store.serverURL }
        )
        // Friend Houses: the gate, inert until the app starts it.
        self.friendHouses = FriendHousesGate(container: container)
        // Every stored property is set, so `self` may be captured from here
        // on. Both sinks are connected after the fact rather than passed into
        // the initialisers above, because both have to reach back into this
        // object — the same forward reference ``DeferredSink`` exists for, and
        // resolved the same way.
        relay.connect { [weak self] verdict in
            Task { @MainActor in self?.verdictArrived(verdict) }
        }
        eventRelay.connect { [weak self] event in
            Task { @MainActor in self?.reachEventArrived(event) }
        }
        self.networkSink = container.onNetworkChange { [weak self] in
            Task { @MainActor in self?.networkChanged() }
        }
        // A refused token or a new wait changes which screen this is, and a
        // `429` on an ordinary read is not one of ``refresh()``'s triggers —
        // so without this the `.waiting` card had nothing to raise it.
        self.tokenHealthSink = container.onTokenHealthChange { [weak self] in
            Task { @MainActor in self?.refresh() }
        }
        // And the one the connection dialog needs: its picker writes the
        // store directly, through ``ServerTrustGate``, so without this a
        // person who picked their house watched nothing happen —
        // `ShellModelTest.testPickingAServerMovesTheAppWithNobodyCallingRefresh`.
        self.selectionSink = container.onServerSelectionChange { [weak self] in
            Task { @MainActor in self?.refresh() }
        }
        // Unclaimed server: "still not set up" is a toast like any other.
        unclaimed.say = { [weak self] text in self?.showToast(text) }
        // Friend Houses: a verdict that changed re-checks the open route and
        // takes a notification tap that was waiting for it.
        friendHouses.onChange = { [weak self] in self?.friendHousesChanged() }
        // The house names another person's chats than this phone thinks it
        // is (the saved copy is wiped first): ask whose phone this is again,
        // as Android's `askWhoseAgain` does.
        container.awayCopy.setPersonMismatch { [weak self] _ in
            Task { @MainActor [weak self] in await self?.register() }
        }
        owners.changed = { [weak self] in
            Task { @MainActor in self?.ownersChanged() }
        }
        // The device key came or went (1.5.0): Chat reads its lists again.
        container.deviceKeys.changed = { [weak self] in
            Task { @MainActor in
                // The private chats are the keyed device's: a key that came or
                // went is another identity (``PersonScope``), cleared first.
                self?.personIdentityMayHaveMoved()
                self?.deviceKeyTick += 1
            }
        }
        // An admin grant starting or ending changes what a chat list may
        // hold (an admin may list every chat).
        admin.stateChanged = { [weak self] in
            self?.personIdentityMayHaveMoved()
            self?.adminStateMoved()
        }
        // An admin phone stops being one when it signs out (1.5.1; not when
        // the hour lapses by itself).
        container.admin.onSignOut { [weak self] server in
            Task { @MainActor in self?.claimWaitingBook.setAdminPhone(false, server: server) }
        }
        // A server forgotten, or a different machine at its address (a
        // replaced pin): whose phone this was there, its claim key, the
        // "listening as" pick and the songs waiting for it all go, at the
        // store's one forget signal — every forget path goes through it
        // (`Prefs.forgetServer`; security review of the claim unit).
        container.store.notifyServerForgotten { [weak self] url in
            let normalized = ServerCredentials.normalize(url)
            // A `let` copy of the weak capture: Swift 6.2 (the CI runner's)
            // calls handing the `weak var` itself to `assumeIsolated` / a
            // `Task` "sending 'self'"; a constant of this @MainActor (so
            // Sendable) class is fine on 6.2 and 6.3 alike.
            let shell = self
            // The song open for that server goes first, and in the same turn
            // when the forget came from the main actor (every forget the app
            // makes does): the forget-active path refreshes the shell right
            // after, and a song closed then must not add a row for the
            // server just forgotten (integration fix B1).
            if Thread.isMainThread {
                MainActor.assumeIsolated { shell?.listens?.forget(server: normalized) }
            } else {
                Task { @MainActor in shell?.listens?.forget(server: normalized) }
            }
            owners.forget(server: url)
            // The device key goes too (1.5.0): it belongs to the identity the
            // phone paired with, and must not go to whatever answers there now.
            container.deviceKeys.forget(server: url)
            // Away chat's keys too (1.5.0): the parting call already turned it
            // off at the house where it could.
            container.awayKeys.wipe(server: url)
            listenerStore.forgetPick(for: url)
            listenOutbox?.forget(server: normalized)
            // Whose phone it was, its claim key and its device key are gone:
            // the per-person caches go in this same turn when it can be
            // (``PersonScope``), and again below in any case.
            if Thread.isMainThread {
                MainActor.assumeIsolated { shell?.personIdentityMayHaveMoved() }
            }
            Task { @MainActor in
                // What claim approval kept of it (1.5.1): times and a flag.
                shell?.claimWaitingBook.forget(server: url)
                shell?.ownersChanged()
                // Whatever else the app keeps per server (calendar sharing's
                // entry and its key, 1.3.0) goes at the same signal.
                shell?.onServerForgotten?(normalized)
            }
        }
        // A launch straight onto a waiting card has to count down too, and
        // the first `.active` is not a return, so `scenePhaseChanged` will
        // not refresh.
        updateWaitTick()
        // The away home check reads the house's version from the manifest.
        away.serverVersion = { [weak self] in self?.capabilities.serverVersion }
        // A Yes to the away-chat offer says what came of it where it was
        // tapped, and waits for the connection and the token (owner's
        // finding 4, 2026-12-28).
        away.say = { [weak self] text in self?.showToast(text) }
        away.connectionReady = { [weak self] in self?.connectionStatus == .connected }
        // Who the requests are made as at launch: the key every per-person
        // cache is held under from here on.
        personIdentityMayHaveMoved()
    }

    /// The away chat model over this container: the enrolment routes through
    /// the app's client (held to the server they were asked of), the app's
    /// Tor engine and its folders.
    static func awayModel(container: AppContainer, deviceSelf: (@Sendable () -> DeviceSelf)?) -> AwayModel {
        let client = container.client
        let store = container.store
        let keys = container.deviceKeys
        let api = AwayEnrolApi(deviceID: {
            let base = deviceSelf?().deviceID ?? ""
            return keys.startedOverID(for: store.serverURL) ?? base
        }, identity: {
            // The identity pinned for the server the call goes to (it is held
            // to `store.serverURL`): the only key the house's signed
            // enrolment and status are checked with (R7-TOR-1).
            AwayEnrolApi.identityKey(store.pin(forServer: store.serverURL))
        }, call: AwayEnrolApi.over(client, server: { store.serverURL }), scoped: { method, path, headers, server, timeout throws(DomovoiError) in
            // The parting DELETE: to the server captured when it was asked.
            try await client.raw(method: method, path: path, trackPairing: false, timeout: timeout,
                                 headers: headers, onlyTo: server)
        })
        let version = (Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String) ?? ""
        let model = AwayModel(keys: container.awayKeys, api: api, transport: container.awayTransport,
                              version: version, server: { store.serverURL }, directories: container.awayDirectories)
        container.awayKeys.changed = { [weak model] in
            Task { @MainActor in model?.keysChanged() }
        }
        return model
    }

    /// The reachability loop's verdict, on its way to the main actor.
    ///
    /// The loop runs wherever its `Task` runs and publishes from there; this
    /// object is observed on the main actor. So the hop is explicit, and the
    /// closure is connected after `init` has finished with its properties.
    /// A verdict that arrives before the connection is **counted, not
    /// dropped**: it cannot happen (the driver is not started until
    /// ``ShellModel/refresh()`` or a phase change, both of which are after
    /// `init`), and ``missed`` is the number to look at rather than this
    /// sentence.
    final class VerdictRelay: Sendable {
        private struct State {
            var sink: (@Sendable (Bool) -> Void)?
            var missed = 0
        }

        private let state = Mutex(State())

        var missed: Int { state.withLock { $0.missed } }

        func connect(_ sink: @Sendable @escaping (Bool) -> Void) {
            state.withLock { $0.sink = sink }
        }

        func send(_ verdict: Bool) {
            let sink = state.withLock { current -> (@Sendable (Bool) -> Void)? in
                if current.sink == nil { current.missed += 1 }
                return current.sink
            }
            sink?(verdict)
        }
    }

    let verdicts: VerdictRelay

    /// The driver's answers and "looking" marks, relayed the same way as
    /// ``VerdictRelay`` and for the same reason (the driver is built before
    /// `self` may be captured).
    final class ReachEventRelay: Sendable {
        private let sink = Mutex<(@Sendable (ReachEvent) -> Void)?>(nil)

        func connect(_ sink: @Sendable @escaping (ReachEvent) -> Void) {
            self.sink.withLock { $0 = sink }
        }

        func send(_ event: ReachEvent) {
            let sink = self.sink.withLock { $0 }
            sink?(event)
        }
    }

    let reachEvents: ReachEventRelay

    /// Whether the active server has been claimed (`UnclaimedServer.swift`,
    /// Android's `AppShell.kt:165-197`). Asked when a server is picked
    /// (``refresh()``), when the socket comes or goes
    /// (``socketChanged(connected:sendRegister:)``), when the server comes
    /// back into reach, on every real return to the screen
    /// (``scenePhaseChanged(to:sendRegister:)``) and on `Check again`; the
    /// blocker is drawn by `AppShellView` from
    /// ``unclaimedReplaces(_:blocks:)``. Its own file carries the rules and
    /// the per-server keying; each hook here (`init`, ``refresh()``, the
    /// socket, the verdict, the scene phase) is a line or two marked
    /// "Unclaimed server", so the shell's own code is unchanged around them.
    public let unclaimed: UnclaimedServerModel

    /// Friend Houses' availability gate and unread badge
    /// (``FriendHousesGate``, Android 394473e2). Inert until
    /// ``startFriendHouses(notifications:)``, which the app calls; a shell a
    /// test builds never reads it. Every trigger below is one line marked
    /// "Friend Houses".
    public let friendHouses: FriendHousesGate

    // MARK: - what is drawn

    /// The visibility inputs, as the one value every route rule takes.
    public var visibility: RouteVisibility {
        RouteVisibility(
            // Friend Houses rides on the manifest: shown only while
            // `GET /api/friend-houses` says it is on, on THIS server
            // (``FhGateState/shownFor(_:)``), as Android's shell sets
            // `caps.copy(friendHouses = …)`.
            capabilities: capabilities.withFriendHouses(friendHouses.shownFor(inputs.serverURL) != nil),
            sharedScreen: DeviceRegistry.isSharedScreen(answer: sharedScreenAnswer, paired: isPaired),
            phoneCanChat: phoneCanChat
        )
    }

    /// Whether this phone holds a token for the saved server. Android's
    /// `paired = !activeToken.isNullOrBlank()`.
    public var isPaired: Bool {
        !ServerCredentials.isBlank(container.store.token(for: inputs.serverURL) ?? "")
    }

    /// The person tapped "not now", and the token has not changed since.
    public var pairingDismissed: Bool {
        dismissedPairing && dismissedWithToken == container.store.token(for: inputs.serverURL)
    }

    // MARK: - asking for the token on its own, and saying what is happening

    /// The server that answered, proved itself, and holds no token for this
    /// phone: the one that has to be asked for it.
    ///
    /// **Why this exists.** The pairing screen used to come only from a
    /// tracked read's `401`, and a fresh install beside its house raised
    /// none: the socket stays parked without a token (it sends nothing), and
    /// the reads that did run could be cleared by an open route's `200`. The
    /// phone sat on a Home that said "not connected" and left finding the
    /// "pair" link to the person (owner's finding 1, 2026-12-28).
    ///
    /// It is set from the identity gate's cache — which the reachability
    /// probe warms — so nothing is sent, and **no token is involved**: a
    /// server that has not proved itself (``IdentityGate/admitsPairingPrompt(_:)``)
    /// never invites a paste. Kept as the server, like ``answeredServer``, so
    /// the cache's ten-minute expiry cannot take the screen away and a switch
    /// starts over; it stops counting the moment a token is held.
    public private(set) var tokenNeededServer: String?

    /// The active server needs a token this phone does not have, **and still
    /// qualifies to be asked now**.
    ///
    /// The flag outlives the identity cache's expiry (so ten idle minutes do
    /// not take the pairing screen away), but it is only honoured while the
    /// house is not out of reach and the gate has not since said no: a phone
    /// that joined another network, where something else answers at the same
    /// address, must fall back to local media, not keep a paste box up
    /// (`pairingRequired` outranks `unreachable` in ``shellMode``).
    public var tokenNeeded: Bool {
        tokenNeededServer == inputs.serverURL && !isPaired && !unreachable
            && container.client.automaticPairingPrompt() != .no
    }

    /// Notice that the active server answered, offered an identity, and wants
    /// a token; and withdraw the flag when the gate says no. Called wherever
    /// one of those can have just changed.
    func noticeTokenNeeded() {
        let url = inputs.serverURL
        if tokenNeededServer == url, container.client.automaticPairingPrompt() == .no {
            tokenNeededServer = nil
        }
        guard !ServerCredentials.isBlank(url), tokenNeededServer != url, answeredOnce,
              !isPaired, !inputs.preferLocal, !container.lock.roomModeActive,
              container.client.automaticPairingPrompt() == .yes
        else { return }
        tokenNeededServer = url
    }

    /// How many token checks are in flight (the pairing screen's, Settings'
    /// and the trouble card's fields), so the status can say "pairing…".
    public private(set) var pairingChecks = 0

    /// A token field started or finished checking a pasted token. Pass this
    /// to ``PairingFieldModel``'s `onChecking`.
    public func pairingCheckChanged(_ running: Bool) {
        pairingChecks = max(0, pairingChecks + (running ? 1 : -1))
    }

    /// What the phone is doing about its connection to the house: Settings →
    /// Server and the Home header's pill both read this
    /// (``connectionStatus(serverURL:socketUp:pairingCheckRunning:paired:tokenNeeded:unreachable:held:)``).
    public var connectionStatus: ConnectionStatus {
        DomovoiKit.connectionStatus(
            serverURL: inputs.serverURL,
            socketUp: connected,
            pairingCheckRunning: pairingChecks > 0,
            paired: isPaired,
            tokenNeeded: tokenNeeded || inputs.pairingRequired,
            unreachable: unreachable,
            held: inputs.identityChanged || inputs.notOurs || inputs.trouble != nil
        )
    }

    /// Part 1's seven-leaf decision, for the state as it is now.
    public var screen: ShellScreen {
        shellScreen(
            serverURL: inputs.serverURL,
            unreachable: unreachable,
            pairingRequired: inputs.pairingRequired || tokenNeeded,
            preferLocal: inputs.preferLocal,
            identityChanged: inputs.identityChanged,
            trouble: inputs.trouble,
            pairingDismissed: pairingDismissed,
            answeredOnce: answeredOnce,
            looking: looking
        )
    }

    /// Whether the workspace is covered by the "Looking for <name>…" card
    /// (``coversWorkspace(mode:answeredOnce:looking:unreachable:)``).
    public var coversWorkspace: Bool {
        switch screen {
        case .workspace, .pairing, .tokenTroubleCard:
            return DomovoiKit.coversWorkspace(
                mode: .workspace, answeredOnce: answeredOnce, looking: looking, unreachable: unreachable
            )
        case .connecting, .localMedia:
            return false
        }
    }

    /// The name in the pill. The friendly name a person gave a server lives
    /// in `knownServers`, which arrives with the picker (part 3); until then
    /// this is the address, which is also what Android shows for a server
    /// with no saved name (`AppShell.kt:1013`).
    public var serverLabel: String {
        #if DEBUG
        // Store screenshots only (ios/scripts/store-screenshots.sh): a friendly
        // name for the stub house, in place of its 127.0.0.1 address. Compiled
        // out of Release; the argument is read from the launched process.
        let arguments = ProcessInfo.processInfo.arguments
        if let at = arguments.firstIndex(of: "-domovoi-server-label"),
           arguments.index(after: at) < arguments.endIndex,
           !ServerCredentials.isBlank(inputs.serverURL) {
            return arguments[arguments.index(after: at)]
        }
        #endif
        return ServerCredentials.isBlank(inputs.serverURL) ? "" : ServerCredentials.address(inputs.serverURL)
    }

    /// The connection dialog's server side.
    public var serverChoice: ServerChoice {
        container.serverChoice(inputs, label: serverLabel, unreachable: unreachable, looking: looking, tokenNeeded: tokenNeeded)
    }

    /// Whether a yes could be offered for this identity — a mismatch that
    /// proved a key.
    public var changedIdentityHere: ChangedIdentity? {
        changedIdentity(activeVerdict)
    }

    /// The verdict for **this** server, or nil. Another server's verdict is
    /// not read (`AppShell.kt:172`).
    private var activeVerdict: IdentityVerdict? {
        guard let status = container.identity.status,
              let key = IdentityGate.pinKey(inputs.serverURL),
              status.base == key
        else { return nil }
        return status.verdict
    }

    /// Whether the pairing screen may offer the token field at all
    /// (``pairingOffersTheField(verdict:)``, finding A6-03).
    public var pairingOffersTheTokenField: Bool {
        pairingOffersTheField(verdict: activeVerdict)
    }

    /// What the pairing screen says instead, when it may not — the true
    /// sentence for **this** verdict (``pairingWithheldText(address:verdict:canTrustAgain:)``).
    public var pairingWithheld: String? {
        guard !pairingOffersTheTokenField else { return nil }
        return pairingWithheldText(
            address: ServerCredentials.address(inputs.serverURL),
            verdict: activeVerdict,
            canTrustAgain: changedIdentityHere != nil
        )
    }

    /// What the forget confirmation shows about the active server, when it is
    /// raised from Settings or from the picker.
    public func forgetActiveAsk() -> ForgetActiveServerAsk? {
        let url = inputs.serverURL
        guard !ServerCredentials.isBlank(url) else { return nil }
        return ForgetActiveServerAsk(
            url: url,
            pinned: container.store.pin(forServer: url)?.fingerprint,
            proven: provenFingerprint(status: container.identity.status, serverURL: url)
        )
    }

    /// The identity display for the active server (``IdentityDisplay``).
    public var identityDisplay: IdentityDisplay {
        IdentityDisplay.of(pin: container.store.pin(forServer: inputs.serverURL), verdict: activeVerdict)
    }

    /// `pin this identity`: the one way a pin is written without a trust
    /// decision, and never silently — the button is drawn only for
    /// ``IdentityDisplay/offered(_:)``, which is the state where the person
    /// has the fingerprint in front of them.
    @discardableResult
    public func pinTheOfferedIdentity() -> Bool {
        guard case .offered(let offered) = identityDisplay,
              let key = IdentityGate.pinKey(inputs.serverURL)
        else { return false }
        container.store.pin(key, offered)
        container.identity.pinChanged()
        showToast(ShellStrings.pinned(fingerprint: offered.fingerprint))
        refresh()
        return true
    }

    /// Trusted, with nothing pinned: an `IdentityVerdict.legacy` for this
    /// server, which the workspace says beside the name
    /// (``ShellStrings/unverified``, `AppShell.kt:1018`).
    public var isUnverified: Bool {
        if case .legacy = activeVerdict { return true }
        return false
    }

    /// §2.11: what this state looks like.
    public var chrome: ShellChrome {
        shellChrome(
            screen: screen,
            choice: serverChoice,
            connected: connected,
            unverified: isUnverified,
            canTrustAgain: changedIdentityHere != nil,
            containerBanner: nil
        )
    }

    /// This phone's bar, filtered for this server and this install — every
    /// time it is drawn, never at save time (map §1.7).
    ///
    /// **It reads ``phoneBarRevision`` first**, and that read is the whole
    /// redraw. The saved list lives in a store Observation cannot see, so
    /// before this a write in Settings → App layout changed the data and
    /// invalidated nothing: `PhoneBarView` kept its old tabs until the shell
    /// was next drawn (the second "Needs a shared change" in
    /// `design-notes/ios/overnight/systemsettings/DECISIONS.md`, measured on
    /// trains S002/S005/S008 and again on I015, where a People tab saved by
    /// `testNav_ASavedPeopleTabOpensSettingsPeople` never reached the bar).
    /// Android's bar follows its `Prefs.phoneBar` StateFlow the moment it is
    /// written; this is the same, through a tracked property.
    public var phoneBar: [Route] {
        _ = phoneBarRevision
        return PhoneBar.routes(saved: PhoneBar.decode(container.store.phoneBar), visibility: visibility)
    }

    /// Bumped by ``phoneBarSaved()``: the tracked stand-in for the store's
    /// untracked `phoneBar`, so every view that read ``phoneBar`` (the bottom
    /// bar, Home's grid) is invalidated by a save.
    private var phoneBarRevision = 0

    /// The saved bar was just written (Settings → App layout): redraw
    /// everything drawn from it.
    public func phoneBarSaved() {
        phoneBarRevision &+= 1
    }

    /// Home's "everything" grid: what is not on the bar.
    public var everything: [Route] {
        everythingTiles(visibility, bar: phoneBar)
    }

    /// The local shell's tabs.
    public var localShellTabs: [Route] {
        localTabs(
            phoneCanChat: phoneCanChat,
            sharedScreen: visibility.sharedScreen,
            savedBooks: savedBooks
        )
    }

    /// The local shell's open tab, which is never out of range: a tab list
    /// that shrank (a book deleted, the device marked as a shared screen)
    /// falls back to the first, as Android's
    /// `LaunchedEffect(tabs) { if (tab >= tabs.size) tab = 0 }` does.
    public var localRoute: Route {
        let tabs = localShellTabs
        guard localTab < tabs.count else { return tabs.first ?? .music }
        return tabs[localTab]
    }

    public func selectLocalTab(_ index: Int) {
        guard index >= 0, index < localShellTabs.count else { return }
        localTab = index
    }

    /// The local shell's open tab as a route, settable, so a `TabView` can
    /// bind to it. **By route and not by index**: a tab list that shrank
    /// would leave an index selecting nothing, and Android's own
    /// `LaunchedEffect(tabs)` exists because that happened.
    public var localSelection: Route {
        get { localRoute }
        set { if let at = localShellTabs.firstIndex(of: newValue) { localTab = at } }
    }

    /// Whether this tab of the bar is the lit one
    /// (``PhoneBar/selects(tab:route:bar:)``).
    public func barSelects(_ tab: Route) -> Bool {
        PhoneBar.selects(tab: tab, route: navigation.route, bar: phoneBar)
    }

    // MARK: - moving about

    /// `NavigationStack`'s path, as a settable property so a view can bind to
    /// it. The setter is how the back **gesture** gets in: SwiftUI pops the
    /// path itself, and nothing here is asked.
    public var path: [Route] {
        get { navigation.path }
        set { navigation.setPath(newValue) }
    }

    public func navigate(_ route: Route) {
        // **A fresh visit to Settings starts at its index**, which is
        // Android's (`SettingsScreen.kt:233-236`) and used to be free:
        // ``settingsPlace`` lived as a `@State` on the view, so a new push
        // built a new view with a new `.index`. Holding it here to survive a
        // scene-phase bounce (see that property) means the reset has to be
        // said out loud, and this is where a fresh visit happens.
        //
        // Not in `openSettingsTab(_:)`, which is the other way in: that one
        // asks for a section by name, and `SettingsPlaceholder` sets the
        // place from the request it takes.
        if route == .settings { settingsPlace = .index }
        navigation.navigate(route)
    }

    /// Go back. False when there was nowhere to go — see
    /// ``NavigationState/back()`` and the note on back behaviour in the
    /// report.
    @discardableResult
    public func back() -> Bool {
        navigation.back()
    }

    public func openSettingsTab(_ tab: String) {
        navigation.openSettingsTab(tab)
    }

    /// A room the Rooms screen is to open once it can (1.5.0: Home's
    /// satellite icons): that room on its Satellites tab, with a satellite
    /// open when one is named. The Rooms screen takes it, resolves it by
    /// contract §7's rule and clears it.
    public var roomsLink: RoomsLinkRequest?

    /// Open Settings → Rooms on a room (and a satellite in it).
    public func openRoom(_ roomID: String?, satellite: String?, satellitesTab: Bool = false) {
        roomsLinkSerial += 1
        roomsLink = RoomsLinkRequest(
            roomID: roomID, satelliteID: satellite, satellitesTab: satellitesTab, serial: roomsLinkSerial
        )
        navigate(.satellites)
    }

    /// The Rooms screen took the link.
    public func takeRoomsLink() -> RoomsLinkRequest? {
        defer { roomsLink = nil }
        return roomsLink
    }

    private var roomsLinkSerial = 0

    /// Settings takes the section a link asked for, which clears it.
    public func takeSettingsTab() -> String? {
        navigation.takeSettingsTab()
    }

    /// **Which panel Settings has open** — its index, a group, or a section
    /// inside one.
    ///
    /// Held here, beside ``takeSettingsTab()``, and not as a `@State` on
    /// `SettingsPlaceholder`, because a `@State` there did not survive a
    /// scene-phase bounce. The house's own alert banner takes the scene
    /// `.active` → `.inactive` → `.active`, ``scenePhaseChanged(to:
    /// sendRegister:)`` runs ``refresh()`` on the way back in, the
    /// destination is rebuilt and every `@State` under it goes — so somebody
    /// reading Settings ▸ Rooms & devices ▸ Phones & browsers was thrown back
    /// to the Settings index **with no action of their own**.
    ///
    /// Train I003 measured it in `testPlayer_TheListeningAsCardAudits`: the
    /// card was reached at t=7.3s, the banner ran t=8.39s to t=15.19s, and
    /// the tree and screenshot at t=15.2s are the index. The navigation
    /// `path` is untouched throughout — it is only the section selection that
    /// is lost, which is why the path was not where the fix went.
    ///
    /// The one thing the `@State` gave for free was Android's "a later visit
    /// starts at the index" (`SettingsScreen.kt:233-236`): a new push built a
    /// new view. That is said out loud now, in ``navigate(_:)``.
    public var settingsPlace: SettingsPlace = .index

    /// The person tapped "not now" on the pairing screen. The one way out of
    /// it other than pasting a token, on both platforms.
    public func dismissPairing() {
        dismissedPairing = true
        dismissedWithToken = container.store.token(for: inputs.serverURL)
    }

    /// A token was accepted: the pairing screen's own `onDone`. The dismissal
    /// is dropped, because the state it was about is over.
    public func pairingDone() {
        dismissedPairing = false
        dismissedWithToken = nil
        refresh()
        // A token was just accepted (maybe a replacement for one that was
        // held): names read under the old one are read again.
        if claimsBuilt { claims.houseInputsMayHaveChanged(force: true) }
        // The away chat offer, right after pairing (1.5.0, core-0092).
        let away = self.away
        Task { await away.offer(after: .paired) }
    }

    /// `use this phone's media`, on the token-trouble card
    /// (`TokenTroubleScreen.kt:155`): the person's own choice, which is
    /// sticky across restarts and beats everything else in
    /// ``shellMode(serverURL:unreachable:pairingRequired:preferLocal:identityChanged:tokenTrouble:)``
    /// except having no server at all.
    public func chooseThisPhone() {
        container.store.setPreferLocal(true)
        refresh()
    }

    /// Back to the server. There is no timeout and no nudge: this is the only
    /// way out of ``LocalReason/choseThisPhone``.
    public func chooseServer() {
        container.store.setPreferLocal(false)
        refresh()
    }

    /// `try the old token again` (`TokenTroubleScreen.kt:151`): drop the
    /// rejection so the held token is sent once more.
    ///
    /// Offered **only where it can do what it says** —
    /// ``tokenTroubleOffersOldTokenRetry(_:)``.
    public func tryTheOldTokenAgain() {
        container.store.clear(inputs.serverURL)
        refresh()
    }

    /// Ask for the trust-again confirmation. **It cannot be raised when there
    /// is nothing to trust**: an `Unproven` verdict reads as `notOurs` too but
    /// proved no key, so there is no key to pin and no yes to offer.
    public func askTrustAgain() {
        guard let changed = changedIdentityHere else { return }
        trustAgain = changed
        sheetUp = .trustAgain
    }

    public func dismissTrustAgain() {
        trustAgain = nil
        if sheetUp == .trustAgain { sheetUp = nil }
    }

    /// `yes, it's mine` (`IdentityChanged.kt:72`): pin the key the server
    /// proved, in place of the one this phone trusted, and pair again from
    /// scratch.
    ///
    /// Three things, in Android's order, and the order is finding S-T1:
    ///
    /// 1. ``TrustBook/replacePin(url:pin:)``, which **drops the household
    ///    token before it writes the new key**, so the old token can never go
    ///    to whatever holds the new one — not even on a request already in
    ///    flight;
    /// 2. ``IdentityGate/pinChanged()``, which bumps the epoch so every
    ///    cached verdict about this server is stale;
    /// 3. the toast, and the sheet goes away.
    ///
    /// False when there was nothing pending — a second tap, or a sheet
    /// dismissed under the person's finger.
    @discardableResult
    public func confirmTrustAgain() -> Bool {
        guard let changed = trustAgain else { return false }
        let url = inputs.serverURL
        guard !ServerCredentials.isBlank(url) else { return false }
        container.store.replacePin(url: url, pin: changed.seenPin)
        container.identity.pinChanged()
        showToast(trustingAgainToast(address: ServerCredentials.address(url)))
        dismissTrustAgain()
        refresh()
        return true
    }

    /// The forget confirmation's `forget`, from the picker or from
    /// Settings → Phones & browsers.
    ///
    /// `forgetActiveServer(app, toast)` (`ForgetServer.kt:70`) in its four
    /// steps. The third is the one worth naming: **`pendingRoute = "picker"`
    /// is how a forget from inside Settings reopens the connection dialog**.
    /// Forgetting leaves the app with no server, so the workspace drops to
    /// the local shell the same instant — and a dialog opened by the screen
    /// that caused that would vanish with it. The request is read by
    /// ``takePendingRoute()``, which is above both shells.
    ///
    /// The address forgotten, or nil when there was no active server.
    /// Told of every server this phone forgets, by normalised address, on
    /// the main actor, after the forget. The app's per-server state that
    /// lives outside this model (calendar sharing) drops its entry here.
    @ObservationIgnored public var onServerForgotten: ((String) -> Void)?

    /// ``forgetTheActiveServer()``, after `parting` has had its turn to reach
    /// the server **while this phone's token still works** — calendar
    /// sharing's DELETE, so a forgotten house does not keep this phone's
    /// calendars (review correction 2, 2026-11-14). `parting` bounds its own
    /// wait. When the saved server changed meanwhile, nothing is forgotten:
    /// the person moved on, and the forget they asked for was of the other
    /// house.
    /// What has to reach a server before this phone forgets it (the app
    /// sets calendar sharing's parting delete). Nil: nothing does.
    @ObservationIgnored public var beforeForgetting: ((String) async -> Void)?

    /// Settings → Phones & browsers → "forget the token": **only the token**
    /// for the active server (not the trust, the pin or the server). That
    /// server's away keys go first, at once (``AwayModel/forgetKeysThenPart(_:timeout:)``);
    /// then away chat is turned off at the house with a short wait, while the
    /// token still works, and only at the server captured here; the phone's
    /// shared calendars are withdrawn there the same way (``beforeForgetting``,
    /// as Android's "forget the token" does); then the
    /// token goes (which wipes the away keys again whatever the house said,
    /// ``ShellStore/notifyTokenDropped(to:)``, R7-TOR-2). The button is busy
    /// meanwhile (``forgettingToken``). The device key and device id stay:
    /// the private chats are the device's.
    public func forgetTheTokenAfterParting() async {
        let url = container.store.serverURL
        guard !ServerCredentials.isBlank(url), !forgettingToken else { return }
        forgettingToken = true
        defer { forgettingToken = false }
        await away.forgetKeysThenPart(url)
        // The house's copy of this phone's calendars goes too, while the
        // token still works and only at that server, as on Android
        // (calendar sharing's parting delete, ``beforeForgetting``).
        await beforeForgetting?(url)
        container.store.setToken(nil, for: url)
        showToast(ShellStrings.noLongerPaired)
        refresh()
    }

    /// "Forget the token" is under way: its button is busy and does nothing.
    public private(set) var forgettingToken = false

    // MARK: - whose phone this is changes: warn, then a blocking refresh (core-0133)

    /// The warning to confirm before asking for `personID` ("not me": nil),
    /// or nil when nothing of anyone's would be hidden: the phone is nobody's
    /// at the active server, or already `personID`'s.
    public func ownerChangeWarning(to personID: Int?) -> String? {
        guard let owner = owners.deviceOwner(for: container.store.serverURL), owner.id != personID else { return nil }
        return ShellStrings.ownerChangeWarning(owner.name)
    }

    /// The phone's own chats (the on-device assistant's conversations,
    /// ``AssistantConversationStore``): the phone's, never deleted unasked.
    /// Nil in a test that does not look.
    @ObservationIgnored public var phoneChats: AssistantConversationStore?

    /// Whether the phone holds any chats of its own.
    public var holdsPhoneChats: Bool { !(phoneChats?.list().isEmpty ?? true) }

    /// Whether a person changing whose the phone is to `personID` is asked,
    /// after the warning, to keep or delete the phone's own chats
    /// (``ShellStrings/phoneChatsQuestion``): only on a warned change (the
    /// phone is someone else's now) and only when there are any. Never for
    /// a change nobody at the phone made (the house's word, a registration).
    public func asksAboutPhoneChats(to personID: Int?) -> Bool {
        ownerChangeWarning(to: personID) != nil && holdsPhoneChats
    }

    /// The person answered "Delete": every on-phone chat goes, for good.
    func deletePhoneChats() {
        // "Delete" promised them gone for good: a file that stayed is said
        // (R7F-IOS-ID-5).
        if phoneChats?.clearAll() == false { showToast(ShellStrings.someChatsNotDeleted) }
    }

    /// Whose things are being cleared while whose the phone is changes.
    public struct OwnerClearing: Equatable, Sendable {
        /// The owner the phone had (nil: not known).
        public let name: String?
    }

    /// While whose the phone is changes, the blocking screen's subject; nil
    /// otherwise. While it is set the app draws nothing else and takes no
    /// input.
    public private(set) var clearing: OwnerClearing?

    /// The blocking screen's words ("Clearing <Name>'s things from this
    /// phone…", ``ShellStrings/clearingThings(_:)``), or nil when it is down.
    public var clearingText: String? { clearing.map { ShellStrings.clearingThings($0.name) } }

    /// Bumped by each full refresh: the app keys its whole workspace with it,
    /// so every screen and the model it holds is built again for the new
    /// owner rather than kept.
    public private(set) var rebuildEpoch = 0

    /// What the app clears beside the package on a full refresh: the
    /// delivered notifications, widgets. Nil in a test.
    @ObservationIgnored public var onOwnerRefresh: (@MainActor () async -> Void)?

    /// Where ``SharedTempFiles`` lives: the app's temp folder; a test's own.
    @ObservationIgnored public var sharedTempRoot = FileManager.default.temporaryDirectory

    /// The blocking screen goes up for the owner the phone has now, when a
    /// change of owner could hide anything of theirs. Called by
    /// ``claimHere(_:personID:)`` before its PUT. Answers whether it went up.
    ///
    /// The phone's own player stops here, while it still plays for the old
    /// owner (after the confirm, before the PUT): the paused book's place is
    /// saved and the song in progress is filed as theirs, and the
    /// listening-history outbox is sent now, so none of it is credited to
    /// whoever the phone belongs to next. A room being cast to is not told
    /// anything (``finishOwnerChange(changed:)`` clears the phone's side).
    func beginOwnerChange(to personID: Int?) -> Bool {
        guard clearing == nil,
              let owner = owners.deviceOwner(for: container.store.serverURL), owner.id != personID
        else { return false }
        clearing = OwnerClearing(name: owner.name)
        clearingHadOwner = true
        ownerMovedWhileClaiming = false
        // Nothing may be used meanwhile, a sheet included.
        sheet = nil
        if let player = heldPlayer, !player.target.isCasting, player.isPlaying { player.pause() }
        listens?.flushNow()
        return true
    }

    /// Whether the owner change behind the blocking screen began from an
    /// owner (not a nobody's phone being claimed for the first time), which
    /// is what ends the admin sign-in.
    @ObservationIgnored private var clearingHadOwner = false

    /// A claim's PUT on its way (``claimHere(_:personID:phoneChats:admin:)``):
    /// the server it went to and the person it names. The house's echo of it
    /// (`device_owner_changed` naming that person) can land before the PUT's
    /// answer; it is the claim's own news, not a change by the house, so it
    /// runs no refresh of its own (the claim's answer does what is needed).
    struct ClaimInFlight: Equatable {
        let server: String
        let personID: Int?
        let token: Int
    }
    @ObservationIgnored private(set) var claimInFlight: ClaimInFlight?
    @ObservationIgnored private var claimTokens = 0

    /// A claim's PUT is about to go: answers the token ``claimLanded(_:)`` takes.
    func claimStarted(server: String, personID: Int?) -> Int {
        claimTokens += 1
        claimInFlight = ClaimInFlight(server: ServerCredentials.normalize(server), personID: personID, token: claimTokens)
        return claimTokens
    }

    /// The claim's PUT answered (or failed); a later claim's mark is kept.
    func claimLanded(_ token: Int) {
        if claimInFlight?.token == token { claimInFlight = nil }
    }

    /// The house said this phone's owner moved while a claim of ours was on
    /// its way (``ownerChangedByTheHouse(registerAgain:)`` waits behind it):
    /// if that claim is then refused, the phone still changed hands, and
    /// the refresh runs as for a change.
    @ObservationIgnored private var ownerMovedWhileClaiming = false

    /// The full refresh behind the blocking screen, then the screen comes
    /// down. Whose phone it is has already moved (every person-scoped cache
    /// went in that same turn, ``PersonScope``); here the rest goes: the
    /// previous owner's leftovers at this server (``PersonLeftovers``), every
    /// screen is closed and rebuilt (``rebuildEpoch``), a sheet is closed, a
    /// chat a notification asked to open is forgotten, the phone's player is
    /// cleared (its Now Playing included, without a word to any room), the
    /// admin sign-in ends (the hour's session and the day's grant; owner
    /// decision, not for a first claim of a nobody's phone), the app clears
    /// what it holds (``onOwnerRefresh``), and a registration re-reads whose
    /// the phone is and its key (`registerAgain`). The device id and the
    /// device key are never touched.
    ///
    /// `changed: false` (a refused claim) still refreshes when the house
    /// said meanwhile that the owner moved (``ownerMovedWhileClaiming``).
    func finishOwnerChange(changed: Bool, registerAgain: Bool = true) async {
        defer { clearing = nil }
        let moved = changed || ownerMovedWhileClaiming
        ownerMovedWhileClaiming = false
        guard moved else { return }
        forgetTheOwnersLeftovers()
        navigation.setPath([])
        sheet = nil
        _ = container.takePendingChatThread()
        heldPlayer?.clear()
        if clearingHadOwner {
            await container.admin.ownerChanged()
            personIdentityMayHaveMoved()
        }
        rebuildEpoch += 1
        // The files a share or a save left in tmp were the previous owner's.
        SharedTempFiles.clear(in: sharedTempRoot)
        await onOwnerRefresh?()
        if registerAgain { await register() }
    }

    /// What the app keeps of the previous owner by server rather than by
    /// person (``PersonLeftovers``). Nil in a test that does not look.
    @ObservationIgnored public var leftovers: PersonLeftovers?

    /// The previous owner's choices and places at the active server go:
    /// their "listening as" pick there (the listener follows the new owner,
    /// not a pick they made), their chat pins and the phone's audiobook
    /// places (``PersonLeftovers``). Other servers' are untouched.
    private func forgetTheOwnersLeftovers() {
        // The phone changed hands ("not me", a claim, the house's word): the
        // previous person's unsent away messages go, for every saved house.
        container.awayKept.forgetAll()
        container.awayCopy.forgetAll()
        let server = container.store.serverURL
        guard !ServerCredentials.isBlank(server) else { return }
        listeners.forgetPick(for: server)
        heldPlayer?.listenerPersonID = listeners.personID
        let pin = IdentityGate.pinKey(server).flatMap { container.store.pinFor($0) }
        leftovers?.forget(server: server, books: BookServerKey.of(serverURL: server, pin: pin))
        // "Who's using this phone?" asks the next person: their "Not now"
        // goes with them (the web's `claimClearPersonLocal`).
        claims.reopen(server: server)
    }

    // MARK: - claim approval (1.5.0)

    /// Where "Who's using this phone?"'s "Not now" is kept. The app sets
    /// `UserDefaults` before anything reads ``claims``; a test keeps a box.
    @ObservationIgnored public var whoSnoozePlace: any SavedState = SavedStateBox()

    /// Claim approval's state for this phone (``ClaimModel``): its ask, the
    /// approval cards, the device-key notice, the "Who's using" card.
    @ObservationIgnored public private(set) lazy var claims: ClaimModel = {
        self.claimsBuilt = true
        return ClaimModel(shell: self, snoozes: WhoSnoozeBook(place: self.whoSnoozePlace))
    }()

    /// Whether ``claims`` was built: a hook that runs early (admin's state)
    /// must not build it before the app has set its places.
    @ObservationIgnored private var claimsBuilt = false

    /// Where claim approval keeps, per server, the `latest_at` last notified
    /// and dismissed and whether this phone signed in as admin there and
    /// hasn't signed out (``ClaimWaitingBook``). The app's is `UserDefaults`;
    /// read at each use.
    @ObservationIgnored public var claimWaitingPlace: any SavedState = SavedStateBox()

    /// The notification centre the admin phone's "Someone is waiting for an
    /// admin to say yes." goes through. The app's system centre; nil in a
    /// test that doesn't look (no notification at all).
    @ObservationIgnored public var claimNotifications: (any AlertsNotificationCentre)?

    var claimWaitingBook: ClaimWaitingBook { ClaimWaitingBook(place: claimWaitingPlace) }

    /// Admin on this phone started, ended or moved (1.5.1): a sign-in here
    /// marks this phone an admin phone for that house until it signs out,
    /// and the approval cards and the waiting count are read again.
    private func adminStateMoved() {
        switch admin.state {
        case .signedIn(let server, _, _), .kept(let server, _):
            if !visibility.sharedScreen, !container.lock.roomModeActive {
                claimWaitingBook.setAdminPhone(true, server: server)
            }
        case .signedOut:
            break
        }
        guard claimsBuilt else { return }
        let claims = claims
        Task { await claims.adminChanged() }
    }

    /// The person and admin state Settings shows under its title (1.5.1,
    /// the web's SidebarFooter): whose this phone is, and admin.
    public var whoseDevice: WhoseDeviceLines {
        _ = ownerRevision
        let server = container.store.serverURL
        let shared = visibility.sharedScreen
        return WhoseDeviceLines.of(
            ownerName: shared ? nil : owners.deviceOwner(for: server)?.name,
            sharedScreen: shared,
            state: admin.state,
            roomMode: container.lock.roomModeActive,
            canAsk: isPaired && deviceID != nil
        )
    }

    /// "who’s using this?": Home's "Who's using this phone?" card again (its
    /// "Not now" cleared), and Home.
    public func whoIsUsingThis() {
        claims.reopen()
        navigate(.home)
    }

    /// The house said this phone changed hands (`device_owner_changed`), or
    /// a registration answered with another owner, or the person started
    /// fresh: the same blocking refresh, for the owner the phone had
    /// (`previous`, read before the change). `registerAgain: false` when a
    /// registration's answer is what moved it.
    ///
    /// While another change is already behind the blocking screen (a claim
    /// of ours on its way), it is not run twice: the change in progress
    /// refreshes, and if that claim is refused it refreshes anyway
    /// (``ownerMovedWhileClaiming``).
    ///
    /// `deletingPhoneChats`: the person at the phone said Delete ("Start
    /// fresh"): the phone's own chats go behind the blocking screen. The
    /// house's word and a registration never pass it.
    func ownerChangedByTheHouse(
        previous: DeviceOwner?? = nil, registerAgain: Bool = true, deletingPhoneChats: Bool = false
    ) async {
        let had = previous ?? owners.deviceOwner(for: container.store.serverURL)
        guard clearing == nil else {
            ownerMovedWhileClaiming = true
            return
        }
        clearing = OwnerClearing(name: had?.name)
        clearingHadOwner = had != nil
        if deletingPhoneChats { deletePhoneChats() }
        await finishOwnerChange(changed: true, registerAgain: registerAgain)
    }

    /// The house's last registration said this phone's device key at the
    /// active server isn't its row's (`device_key_ok: false`). The id and key
    /// are kept (core-0131): the phone needs an admin to reconnect it to its
    /// chats (``ShellStrings/needsAdminToReconnect``). Reads ``deviceKeyTick``
    /// so a view drawing it follows.
    public var needsAdminToReconnect: Bool {
        _ = deviceKeyTick
        let server = container.store.serverURL
        return !ServerCredentials.isBlank(server) && container.deviceKeys.keyLost(at: server)
    }

    /// Whether "Start fresh on this phone" is offered: only when the house
    /// says nothing hangs on this id (`device_key_pending.via` holds
    /// `"new_id"`: no person, no chats). Otherwise the way back is a yes
    /// under the same id (``ClaimModel/keyRequestOffered``), never a new id.
    public var startFreshOffered: Bool {
        _ = deviceKeyTick
        let server = container.store.serverURL
        guard !ServerCredentials.isBlank(server) else { return false }
        return container.deviceKeys.keyPending(at: server)?.via.contains("new_id") == true
    }

    /// "Start fresh on this phone", after its confirm
    /// (``ShellStrings/startFreshConfirm``): the ONLY way, besides forgetting
    /// the server, that this phone starts over at a server under a new
    /// device id with no key (``DeviceKeyBook/startOver(at:)``). The old id's
    /// private chats stay on the house, out of this phone's reach; a kept
    /// admin grant and away chat's keys for that server go with the old id.
    /// Then it registers again, for a new key.
    ///
    /// When the phone was someone's, the confirm also carries the owner
    /// change's warning, and `phoneChats` is the answer to the on-phone
    /// chats question (``asksAboutPhoneChats(to:)`` with nil).
    public func startFreshOnThisPhone(phoneChats: PhoneChatsChoice = .keep) {
        let server = container.store.serverURL
        guard !ServerCredentials.isBlank(server) else { return }
        let had = owners.deviceOwner(for: server)
        _ = container.deviceKeys.startOver(at: server)
        // The id moved with no change of server: ``watchedDeviceID`` follows.
        ownersChanged()
        // A new device id is a new asker at the house: the full refresh, as
        // for a change of owner, and its registration fetches the new key.
        Task { @MainActor [weak self] in
            await self?.ownerChangedByTheHouse(previous: .some(had), deletingPhoneChats: phoneChats == .delete)
        }
    }

    /// The forget the screens call: ``forgetTheActiveServer(parting:)`` with
    /// ``beforeForgetting``.
    @discardableResult
    public func forgetTheActiveServerAfterParting() async -> String? {
        let calendars = beforeForgetting
        let away = self.away
        // Away chat's DELETE (1.5.0) goes too, while the token still works.
        return await forgetTheActiveServer(parting: { url in
            await away.parting(url)
            await calendars?(url)
        })
    }

    @discardableResult
    public func forgetTheActiveServer(parting: (String) async -> Void) async -> String? {
        let url = container.store.serverURL
        guard !ServerCredentials.isBlank(url) else { return forgetTheActiveServer() }
        await parting(url)
        guard ServerCredentials.normalize(container.store.serverURL) == ServerCredentials.normalize(url) else {
            return nil
        }
        return forgetTheActiveServer()
    }

    @discardableResult
    public func forgetTheActiveServer() -> String? {
        guard let url = container.store.forgetActiveServer() else { return nil }
        container.client.clearPairingRequired()
        container.requestPicker()
        showToast(ShellStrings.forgotActive(address: ServerCredentials.address(url)))
        refresh()
        return url
    }

    // MARK: - toasts (map §7.10)

    /// The toast on screen, or nil.
    ///
    /// Part 2 left the queue out on the grounds that "a queue with no
    /// producer would be a guess at the shape". **This batch is the
    /// producer**: every toast in map §7.10 comes from the picker, the
    /// pairing screen or Settings, and all three are drawn here. It is one
    /// toast and not a queue because that is what the map describes — "one at
    /// a time off the head of a list" — and because a second toast arriving
    /// while one is up replaces it, which is what a person watching a single
    /// pill sees either way.
    public private(set) var toast: ShellToast?

    /// Raise a toast. It goes away by itself after ``ShellStrings/toastMs``,
    /// on the same injected `tick` the countdown uses, so a test does not
    /// wait on real time.
    ///
    /// - Parameter notice: the server's own notice. It has no timer: it
    ///   stays until it is tapped (``dismissToast()``) or another toast
    ///   replaces it, as the dashboard's does. Every other toast is as before.
    public func showToast(_ text: String, notice: Bool = false) {
        toastGeneration += 1
        let generation = toastGeneration
        toast = ShellToast(id: generation, text: text, isNotice: notice)
        toastTask?.cancel()
        toastTask = nil
        if notice { return }
        toastTask = Task { @MainActor [weak self] in
            guard let self else { return }
            do { try await self.tick(ShellStrings.toastMs) } catch { return }
            // Only the toast this task raised: a later one owns the slot now.
            if self.toastGeneration == generation { self.toast = nil }
        }
    }

    /// Dismiss it early — a tap on the pill.
    public func dismissToast() {
        toastTask?.cancel()
        toastTask = nil
        toast = nil
    }

    /// Open the connection dialog, from the pill or from a `"picker"` request.
    public func openConnection() {
        sheet = .connection
    }

    /// Close whichever sheet is up.
    public func dismissSheet() {
        sheet = nil
    }

    // MARK: - the lifecycle (map §9.2, and the hazard part 1 left)

    /// The scene phase changed.
    ///
    /// Three things, in Android's order:
    ///
    /// 1. **The identity epoch.** `MainActivity.onStart`/`onStop` →
    ///    ``AppContainer/appForegrounded()``/``AppContainer/appBackgrounded()``.
    ///    The gate bumps the epoch only if a backgrounding happened first, so
    ///    the first `.active` is not a return, and the addresses are re-read
    ///    because the phone may have moved to a network no monitor saw change.
    /// 2. **The reachability loop**, started and — the whole point —
    ///    **cancelled**, which is what Android's `repeatOnLifecycle(STARTED)`
    ///    does for it. See ``ReachabilityDriver``.
    /// 3. **The device register**, re-asked on coming back, no more often
    ///    than ``DeviceRegistry/reaskGapMs``.
    ///
    /// `.inactive` is treated as off screen; the reasoning is on
    /// ``reachabilityAction(serverURL:connected:phase:)``.
    ///
    /// - Parameter sendRegister: what actually sends the registration, when
    ///   there is something that does. **The cadence slot is only consumed
    ///   when this is given**, and that is the whole point: without it this
    ///   used to call ``registerIfDue(reason:)`` and throw the answer away on
    ///   every `.active`, so I1-D — the batch that writes the sender — would
    ///   have been told `false` for the next 15 s and concluded the register
    ///   was broken. The decision and the send are one call now, so they
    ///   cannot drift apart.
    public func scenePhaseChanged(
        to phase: ShellPhase,
        sendRegister: (@MainActor () -> Void)? = nil
    ) {
        let was = self.phase
        self.phase = phase
        switch phase {
        case .active:
            // **A return is an arrival that a departure came before**, which
            // is `departed` and not the previous phase. This was
            // `was != .active`, which counted `.inactive` too — Control
            // Centre, the app switcher, a system alert, and the launch
            // itself.
            //
            // `was == .background` is the wrong fix and the obvious one: iOS
            // delivers `.background` → `.inactive` → `.active` on a real
            // return, so `was` is `.inactive` for that too, and
            // `testOnlyARealDepartureBumpsTheIdentityEpoch` drives exactly
            // that sequence. A flag is needed because the phase before the
            // arrival does not carry the answer.
            //
            // The launch is the one that bit. `AppShellView` observes with
            // `.onChange(of: scenePhase, initial: true)`, iOS delivers
            // `.inactive` before `.active` during launch, and `phase` starts
            // at `.active` precisely so that a launch does not read as a
            // return — which the `.inactive` in between defeated. So every
            // launch ran this branch: `AppContainer.start()` had already
            // opened the socket, and `sceneReturned()` immediately re-dialled
            // it. The stub house measured it on 2026-10-29 — **two
            // `/ws/state` upgrades on every one of five launches**, 30 to
            // 580 ms apart, both alive until the app quit, so every push was
            // handled twice (`design-notes/ios/STUB-HOUSE-FINDINGS-01.md`).
            //
            // The rule was already written down, for the other direction, a
            // dozen lines below: "`.inactive` is a step on the way out and
            // also a transient state on the way in; the epoch is Android's
            // `onStop`, which is the real departure." The outbound branch
            // honoured it and this one did not.
            //
            // Why `.inactive` needs none of this: it does not suspend the
            // app, so no callback is missed and `connected` *is* believable.
            // The re-mint earns its cost only against a frozen app.
            let returning = departed
            container.heldAnnouncements.resume()
            if departed {
                departed = false
                // Before `refresh()`, because `connected` is **not to be
                // believed** across a return: a cached, frozen app misses
                // every callback, so the flag it comes back holding is
                // whatever was true before it was suspended (map §1.6's
                // mirror image). This drops the link and re-mints rather than
                // waking a socket that reports itself up. `refresh()`'s
                // `wake()` afterwards is then a no-op, because the socket is
                // connecting rather than parked.
                container.appForegrounded()
                container.socket.sceneReturned()
            }
            // `refresh()` stays on **any** arrival at `.active`, including
            // from `.inactive`, because it is also what picks up a pending
            // route (`takePendingRoute()`): a notification tapped while the
            // app sat inactive would otherwise be dropped. It is cheap by
            // construction — `serverChanged()` is a no-op at an unchanged
            // address and `wake()` is a no-op on a socket that is not parked.
            if was != .active {
                refresh()
            }
            // Unclaimed server: a real return (Android's `onStart`), after
            // `refresh()` so the read is of the server the app came back to.
            // The owner may have just claimed it in a browser.
            if returning {
                unclaimed.ask(.foreground, unreachable: unreachable)
                // Up next's picks still waiting, read again: the server may
                // have taken some back while the app was away
                // (``PhoneUpNext/reread()``, `MainActivity.onResume`).
                heldPlayer?.upNext?.reread()
                // Covers drawn from now on are asked about again with their
                // ETag, and a remembered "no cover" is forgotten — a cover
                // can change inside its file (V058; `MainActivity.onStart`,
                // `CoverArt.appForegrounded`).
                MusicCoverRenewal.shared.appReturned()
                PlayerArtwork.forgetMisses()
                // Friend Houses: coming back to the app re-reads the status
                // (`MainActivity.onResume` → `friendHouses.onAppResumed()`).
                friendHouses.refresh()
                // How many wait for an admin (1.5.1): the iPhone has no
                // background check, so coming back is when it catches up.
                if claimsBuilt {
                    let claims = claims
                    Task { await claims.refreshWaiting() }
                }
            }
        case .inactive, .background:
            // `.inactive` is a step on the way out and also a transient state
            // on the way in; the epoch is Android's `onStop`, which is the
            // real departure.
            if phase == .background, was != .background {
                departed = true
                container.heldAnnouncements.pause()
                container.appBackgrounded()
                // Listening history waiting in the outbox goes when the app
                // leaves the screen (`MainActivity.onStop`).
                listens?.flushNow()
            }
        }
        updateReachability()
        // Friend Houses: the badge is read every minute while the app is on
        // screen, and not at all while it is not.
        friendHouses.setForeground(phase == .active)
        // The countdown is cancelled with the scene phase, like the
        // reachability loop and for the same reason: a `Task` nobody cancels
        // keeps a timer alive across a suspension, and a card that is not on
        // screen has nothing to count down for anybody.
        updateWaitTick()
        if phase == .active, let sendRegister, registerIfDue(reason: .changed) {
            sendRegister()
        }
    }

    /// Whether the device register should go out now, recording the ask.
    /// The caller that actually sends it is a later batch's; this is the
    /// cadence, which is the shell's half (``RegisterCadence``).
    @discardableResult
    public func registerIfDue(reason: DeviceRegistry.ReaskReason) -> Bool {
        guard !ServerCredentials.isBlank(inputs.serverURL) else { return false }
        return registering.askNow(
            now: clock(),
            reason: reason,
            connected: connected,
            paired: isPaired
        )
    }

    /// Re-read everything the container can answer, and act on anything
    /// waiting out of band.
    ///
    /// It is also where the socket is told the world may have moved. A nil
    /// ``SocketUpgrade/mint()`` parks the socket on a question — a wait, a
    /// held identity, a token it has not got — whose answer cannot change by
    /// itself, so **nothing but a state change may un-park it**
    /// (``StateSocket/wake()``, map §8.3). This method is where every one of
    /// those changes is already noticed: a server switch, a token arriving, a
    /// verdict changing, a wait running out (the token-trouble countdown
    /// calls this once a second), and the foreground return, which calls it
    /// too.
    ///
    /// ``StateSocket/serverChanged()`` first, because a switch has to
    /// reconnect to the new address rather than wake on the old one; it is a
    /// no-op when the address has not changed, and then ``wake()`` is a no-op
    /// unless the socket is parked.
    public func refresh() {
        inputs = container.shellInputs()
        // A new address reads ``capabilities`` as empty until its own manifest
        // lands, so a screen that was open under the last server's manifest
        // goes home now rather than when (or if) the new fetch answers. A
        // no-op when the address did not change.
        _ = navigation.capabilitiesChanged(visibility)
        takePendingRoute()
        // Before the reads below: this is where an address change arrives, and
        // a player still stamped with the last house would save the next ten
        // seconds of a book to a server that has never heard of it
        // ([[read-after-await-wrong-key]] in its simplest form).
        playerServerChanged()
        ownersChanged()
        updateReachability()
        updateWaitTick()
        noticeTokenNeeded()
        container.socket.serverChanged()
        container.socket.wake()
        // Names read before the token existed are read again now.
        if claimsBuilt { claims.houseInputsMayHaveChanged() }
        // And every read keyed to the address, for the same reason and in the
        // same place: `AppContainer.onServerChange`'s own note says why this
        // is a registry rather than a line in Home.
        container.serverAddressChanged()
        // Unclaimed server: a newly picked address starts from "not known"
        // and is asked. An unchanged address is not — this runs once a
        // second under the token-trouble countdown.
        if unclaimed.serverIs(inputs.serverURL) {
            unclaimed.ask(.serverPicked, unreachable: unreachable)
        }
        // Friend Houses: a server or token change reads the status again (a
        // no-op when neither changed — this runs once a second under the
        // token-trouble countdown).
        friendHouses.inputsMayHaveChanged()
    }

    /// Whether the token-trouble card's countdown is actually being written.
    ///
    /// The card says *"this phone tries again by itself when the wait is
    /// over"* and renders *"trying again in 4:05"*. Both of those are
    /// promises, and this is the property that says whether anything keeps
    /// them. It was false in every state when part 2 shipped the card.
    public var isCountingDownAWait: Bool { waitTick != nil }

    /// The live socket came up or went down. I1-D's input; here so the loop's
    /// one other condition has a way in.
    ///
    /// `sendRegister` is as on
    /// ``scenePhaseChanged(to:sendRegister:)``: no sender, no ask, and so no
    /// cadence slot burnt for nothing.
    public func socketChanged(connected: Bool, sendRegister: (@MainActor () -> Void)? = nil) {
        self.connected = connected
        if connected, !ServerCredentials.isBlank(inputs.serverURL) {
            answeredServer = inputs.serverURL
            lookingServer = nil
        }
        updateReachability()
        // Unclaimed server: the socket coming or going is one of Android's
        // keys, and this is also the launch read — `watchSocket()` reports
        // the socket's current value once at startup.
        unclaimed.ask(.socket, unreachable: unreachable)
        if connected, let sendRegister, registerIfDue(reason: .changed) {
            sendRegister()
        }
    }

    // MARK: - the socket, and what a connect sets off (map §1.7, §7.3)

    /// Start listening to ``AppContainer/socket``.
    ///
    /// Called by ``AppShellView`` once, and by nothing else: the socket is the
    /// container's and lives for the process, so a model does not own it — it
    /// subscribes, and ``stop()`` unsubscribes.
    ///
    /// Every frame is handed to ``AppContainer/stateEventArrived(_:)``, which
    /// fans it out to whoever joined ``AppContainer/onStateEvent(_:)`` —
    /// Home's reads through ``HomeModel``, and on Android five further
    /// consumers besides (map §1.7). The relay holds one sink and this method
    /// claims it; the fan-out is where frames actually end.
    ///
    /// - Parameter event: an **extra** sink for a caller that wants frames
    ///   without joining the registry, called after the fan-out. The app
    ///   passes none. It is kept because ``AppShellView`` is where a future
    ///   shell-level consumer would go and removing a parameter is a change
    ///   to the app target, which `swift test` cannot see.
    public func watchSocket(event: (@MainActor (StateEvent) -> Void)? = nil) {
        container.socketRelay.connect(
            connection: { [weak self] up in
                Task { @MainActor in self?.socketConnectionChanged(up) }
            },
            event: { [weak self] frame in
                Task { @MainActor in
                    guard let self else { return }
                    // First: a frame saying this phone changed hands clears
                    // the last owner's caches before anything else reacts.
                    self.deviceOwnerEventArrived(frame)
                    // Claim approval's frames (ids only): the asker's
                    // answer, the approver's cards.
                    self.claims.eventArrived(frame)
                    self.container.stateEventArrived(frame)
                    self.coverEventArrived(frame)
                    event?(frame)
                }
            }
        )
        // The socket may already be up — `AppContainer.start()` opens it, and
        // whether that happened before this call is the app's build order,
        // not a fact this method can assume. So the current value is taken
        // rather than waited for, which makes the build order something that
        // cannot be got wrong silently rather than something a counter
        // reports after the fact.
        socketConnectionChanged(container.socket.connected)
    }

    /// `library.cover.changed` (V059): the covers whose version moved are
    /// remembered app-wide (``MusicCoverVersions``), which every cover on
    /// screen redraws from, and the lock screen's artwork is attached again
    /// when the playing song's moved. Keyed by the server the app talks to
    /// now.
    func coverEventArrived(_ frame: StateEvent) {
        guard frame.type == MusicCoverVersions.event else { return }
        let active = container.store.serverURL
        // A frame from a socket opened to a server the app has since left
        // says nothing about this one's tracks (Android keys `WsEvent` by
        // server the same way).
        if !frame.server.isEmpty,
           ServerCredentials.normalize(frame.server) != ServerCredentials.normalize(active) { return }
        let moved = MusicCoverVersions.shared.received(frame, server: active)
        guard !moved.isEmpty else { return }
        heldPlayer?.coverVersionsMoved(moved)
    }

    /// The socket's own report, and the three things that follow a connect.
    ///
    /// Android does these in three separate `LaunchedEffect`s keyed on
    /// `connected` (`AppShell.kt:341`, `:356`, and the reachability loop at
    /// `:130`); they are one call here so they cannot drift apart or fire in
    /// an order nobody chose:
    ///
    ///  1. ``socketChanged(connected:sendRegister:)`` — the flag, the
    ///     reachability loop's short-circuit, and the device register.
    ///  2. ``refreshCapabilities()`` **on every connect, including every
    ///     reconnect, and never on a disconnect** —
    ///     `LaunchedEffect(connected) { if (connected) capsState.refresh() }`
    ///     (`AppShell.kt:341`). A manifest fetch that lived inside the
    ///     capability fetcher instead of here would lose that trigger (map
    ///     §12.2).
    public func socketConnectionChanged(_ up: Bool) {
        let wasUp = connected
        socketChanged(connected: up, sendRegister: registerSender)
        guard up else { return }
        // Friend Houses: the live connection came back.
        if !wasUp {
            friendHouses.refresh()
            if claimsBuilt { claims.socketCameUp() }
        }
        Task { @MainActor [weak self] in
            await self?.refreshCapabilities()
        }
    }

    /// What this install tells the server about itself, or nil when nothing
    /// can say — which is the state an app built without one is in.
    private let deviceSelf: (@Sendable () -> DeviceSelf)?

    /// What this install calls itself on the wire, or nil when nothing can
    /// say.
    ///
    /// Read by the room queue, whose every request carries `device_id`: the
    /// server decides from it whether this phone may edit the queue, and a
    /// request without one would be refused the household's view of who
    /// queued what. One id per install, so it comes from the one place that
    /// already holds it rather than being minted a second time beside the
    /// screen that needs it.
    public var deviceID: String? { deviceSelf?().deviceID }

    /// ``deviceID``, for a view to watch. The id is per house and a fresh start
    /// changes it with no change of server, and the key store behind it is not
    /// observable, so this reads ``ownerRevision``, which moves with it
    /// (``ownersChanged()``). A screen that built a model with the id drops it
    /// and builds another when this changes.
    public var watchedDeviceID: String? {
        _ = ownerRevision
        return deviceID
    }

    /// The device register's sender, or nil when there is nothing to send.
    ///
    /// **This is the thing I1-C part 2's F9 left a hole for.** It wrote the
    /// cadence and then made both callers take the sender as a parameter, so
    /// that "no sender, no ask, and so no cadence slot burnt for nothing"
    /// (`I1C2-REPORT.md` F9). Passing this is what fills it; the decision is
    /// still ``registerIfDue(reason:)``'s and there is not a second one.
    ///
    /// Nil when no ``DeviceSelf`` was given, and that stays meaningful rather
    /// than becoming vestigial: a model built in a test has no device to
    /// introduce, and `testNoSenderMeansNoAskAndSoNoCadenceSlotBurnt` is
    /// still about a real state.
    public var registerSender: (@MainActor () -> Void)? {
        guard deviceSelf != nil else { return nil }
        return { [weak self] in self?.sendRegister() }
    }

    /// Introduce this install to the server, and take the shared-screen
    /// answer that comes back.
    ///
    /// `registerDevice(app)` (`net/DeviceRegistry.kt:56`). Two details of the
    /// Kotlin are load-bearing and copied:
    ///
    ///  - **A failure records nothing.** The `.also { setSharedScreen(…) }` is
    ///    *inside* the `runCatching`, so a register that did not land leaves
    ///    the last answer standing. Writing a nil here instead would un-mask
    ///    a shared screen every time the network hiccupped.
    ///  - **The answer is read with ``DeviceRegistry/sharedScreenAnswer(_:)``,
    ///    which reads an absent `shared_screen` as "no"**, not as unknown: a
    ///    server older than V014 cannot mark a device, and "unknown" on a
    ///    paired install means shared for ever.
    public func sendRegister() {
        Task { @MainActor [weak self] in
            await self?.register()
        }
    }

    /// The body of ``sendRegister()``, awaitable.
    ///
    /// Split out so a test can wait for the register to have **landed** rather
    /// than for a few `Task.yield()`s. That is not a convenience: the first
    /// version of `testAFailedRegisterLeavesTheLastAnswerStanding` asserted
    /// after three yields, which is not long enough for a round trip through
    /// `StubURLProtocol`, so the deliberate break it was written for — writing
    /// a nil on failure — did not fail it. A test that cannot fail is worse
    /// than no test.
    func register() async {
        guard let deviceSelf else { return }
        let who = deviceSelf()
        // **Captured before the await, not read after it.** The address is
        // read off the store rather than off `inputs`, because `inputs` is
        // itself a snapshot taken at the last `refresh()` and can lag the
        // store by one switch — and the client reads the store, so the store
        // is what the request was actually aimed at.
        let asked = container.store.serverURL
        // Whose the phone is there before the answer, to see whether it moved.
        let before = effectiveOwner(at: asked)
        // `book` + `server`: whose the phone is comes back in the answer and
        // is filed under `asked` (``rememberDeviceAnswer(_:server:data:)``).
        let row = await DeviceRegistry.register(
            with: container.client,
            book: owners,
            keys: container.deviceKeys,
            server: asked,
            deviceID: who.deviceID,
            name: who.name,
            userAgent: who.userAgent
        )
        guard let row else { return }
        // A device key that needs a yes (`device_key_pending`): kept for the
        // notice that asks for it. Never a start-over.
        container.deviceKeys.setKeyPending(row.keyPending, at: asked)
        sharedScreenAnswered(DeviceRegistry.sharedScreenAnswer(row), for: asked, refreshes: false)
        ownersChanged()
        // The answer moved whose the phone is away from someone (given to
        // another person or released at the house, or marked a shared
        // screen): the same full refresh as the house's own word, without a
        // second registration. A phone that was nobody's has nothing of
        // anyone's to hide; the person-scoped caches went above either way.
        let after = effectiveOwner(at: asked)
        if let before, before.id != after?.id,
           ServerCredentials.normalize(asked) == ServerCredentials.normalize(container.store.serverURL) {
            if clearing == nil {
                await ownerChangedByTheHouse(previous: .some(before), registerAgain: false)
            } else {
                // A claim of ours is behind the blocking screen: if it is
                // refused, the house's move still gets its full refresh
                // (R7F-IOS-ID-4).
                ownerMovedWhileClaiming = true
            }
        }
        // The server answered: a good moment to send the songs waiting in
        // the listening-history outbox (`registerDevice`, `DeviceRegistry.kt`).
        listens?.flushSoon()
        // Claim approval (1.5.1): this phone's own ask from before is taken
        // up again (a "Someone new" waits days; a yes that came while the
        // app was closed is collected), and how many wait for an admin is
        // read.
        // In a task of its own: the registration's answer is applied, and
        // its callers go on, without waiting for these reads.
        guard ServerCredentials.normalize(asked) == ServerCredentials.normalize(container.store.serverURL) else {
            return
        }
        let claims = claims
        Task {
            await claims.resumeOwnAsk()
            await claims.refreshWaiting()
        }
    }

    /// Whose the phone is at `server` as far as anything personal goes: the
    /// owner, or nobody on a shared screen.
    private func effectiveOwner(at server: String) -> DeviceOwner? {
        owners.sharedScreen(for: server) == true ? nil : owners.deviceOwner(for: server)
    }

    /// Fetch the capability manifest. Android fetches it at connect and again
    /// on every socket reconnect, and treats a failure as
    /// ``Capabilities/empty``; so does this.
    ///
    /// After it lands, the open route is re-checked: a route that just lost
    /// its capability sends the shell home rather than rendering a stub
    /// (`AppShell.kt:395`).
    /// **Keyed the same way ``register()`` is**, and for the same reason.
    /// This had no key at all: server A's manifest was applied to whatever
    /// server was active when it landed, so a switch mid-fetch could show B's
    /// shell with A's gated screens — plugins B does not have, or missing
    /// ones it does. Pre-existing, but this batch newly fires it on **every**
    /// socket connect, so the exposure is new.
    ///
    /// A manifest from a server the phone has left is **dropped**, not
    /// applied: the connect to the new server fetches its own, and
    /// ``Capabilities/empty`` — gated screens hidden, neutral tones — is the
    /// right thing to show in between.
    ///
    /// **A failed fetch** keeps the same server's last manifest (Android's
    /// shell does too) and leaves a new server at ``Capabilities/empty``,
    /// which is what ``capabilities`` already reads for it.
    public func refreshCapabilities() async {
        let asked = container.store.serverURL
        let loaded = await Capabilities.load(using: container.client)
        guard asked == container.store.serverURL else { return }
        if let loaded {
            loadedCapabilities = loaded
            capabilitiesFor = asked
            container.houseFeatures.set(loaded.apiFeatures, for: asked)
            // A home check that ran before the version was known is decided now.
            if loaded.serverVersion != nil { Task { await away.serverVersionArrived() } }
        }
        _ = navigation.capabilitiesChanged(visibility)
        // A station queued on the phone needs our radio plugin; a manifest
        // that **loaded for this server** without it takes the station out
        // of the player (mini player, Now Playing, the lock screen). Never a
        // failed fetch, and never the switch's reset: a network blip must not
        // stop the radio, and the same house at a new address keeps its queue.
        if let loaded { heldPlayer?.capabilitiesChanged(loaded) }
    }

    /// The server's answer about whether this install is a shared screen,
    /// recorded against the server that gave it.
    ///
    /// - Parameter server: the address the request was **sent to**, captured
    ///   before the await. Omitted, it falls back to the active server, which
    ///   is right only for a caller that is not coming back from an await —
    ///   and getting that wrong is what the review's M1 was.
    public func sharedScreenAnswered(_ answer: Bool?, for server: String? = nil, refreshes: Bool = true) {
        let at = server ?? container.store.serverURL
        let wasShared = visibility.sharedScreen
        let before = owners.deviceOwner(for: at)
        sharedAnswer = answer
        sharedAnswerFor = at
        _ = navigation.capabilitiesChanged(visibility)
        // A shared screen sees only shared chats: what was read as a
        // personal phone goes now.
        personIdentityMayHaveMoved()
        // A phone that was someone's became a shared screen (a chat read
        // said so): a change of owner, so the full refresh runs, admin ends
        // (R7F-IOS-ID-4). A registration's answer runs its own instead.
        if refreshes, answer == true, !wasShared, let before, clearing == nil,
           ServerCredentials.normalize(at) == ServerCredentials.normalize(container.store.serverURL) {
            Task { @MainActor [weak self] in await self?.ownerChangedByTheHouse(previous: .some(before)) }
        }
    }

    // MARK: - the phone's own player (D49 / D2)

    /// The one ``PlayerModel`` in the app, or nil on a build that has no
    /// audio engine.
    ///
    /// The owner, 2026-11-03 (answer 2 / 49): one shared player, "as the next
    /// batch". Android holds it on its own container — `app.player`,
    /// `AppContainer.kt:95`, reached by `BookPlay.kt:19`, `StationPlay.kt:71`,
    /// `PlayerTab.kt` and the phone-media screens alike — so that Podcasts,
    /// Audiobooks, Stations, Music and PhoneMedia **share one player rather
    /// than one each**. Two players would be two things heard at once, which
    /// is the bug ``PlayerModel/play(_:startAt:resumeSec:speed:)``'s own
    /// `leaveRoom` exists for.
    ///
    /// ### Why here and not on ``AppContainer``
    ///
    /// ``PlayerModel`` is `@MainActor`; ``AppContainer`` is `Sendable` and not
    /// main-actor isolated, so a `@MainActor` player cannot be one of its
    /// stored properties. This object is `@MainActor`, lives for the shell and
    /// is already handed to every screen as `model:` — which is the whole of
    /// what an owner has to be.
    ///
    /// ### Built on first use, never at launch
    ///
    /// ``PlayerAudioSessionControl`` says it in as many words: an app that
    /// activates a `.playback` session at launch **stops whatever the person
    /// was already listening to** (`PlayerAudioSession.swift:11-18`). So
    /// nothing is built until something asks — the first `play`, or a screen
    /// asking whether it may draw a play control. `AVAudioSession` is touched
    /// only by ``PlayerModel/play(_:startAt:resumeSec:speed:)`` itself, so
    /// merely building one is silent; building it at launch anyway would put
    /// four `NotificationCenter` observers and the mic arbiter's hook in place
    /// for a player nobody asked for. (**Not** an `MPRemoteCommandCenter`
    /// handler, which an earlier draft of this sentence claimed:
    /// ``MPNowPlayingPublisher/wireIfNeeded()`` runs from `publish` and
    /// `setEnabled` only — `PlayerNowPlaying.swift:55`, `:77` — so the lock
    /// screen is wired by the first *play*, not by the build.)
    ///
    /// "First use" is as wide as a screen **asking** whether it may draw a
    /// play control: `RouteScreen.swift`'s `stations` slot reads this on a
    /// visit to Stations, before anything is tapped. That is the intent — the
    /// question "may I draw play?" cannot be answered without the answer — and
    /// it is still not launch.
    ///
    /// ### Why the storage is `@ObservationIgnored`
    ///
    /// A view body reads this. A tracked write inside a body evaluation is
    /// SwiftUI's "Modifying state during view update", so the two fields the
    /// lazy build touches are outside observation. Nothing needs to observe
    /// *the player slot*; everything observes the player's own `@Observable`
    /// state, which is what changes when it plays.
    public var player: PlayerModel? {
        if let heldPlayer { return heldPlayer }
        guard let deviceID, !ServerCredentials.isBlank(deviceID) else {
            // No device id, no player: a player built with an empty id writes
            // every listener's place into one row belonging to nobody, in a
            // slot the server keys by device (`audiobooks.py:599-604`).
            //
            // **Unreachable in the shipping app, and review 2 of the
            // 2026-11-03 batch is what measured it.** The id does NOT come
            // from joining a house: `DeviceIdentity.stable(in:)` returns the
            // saved one or mints `"ios-"` plus eight random bytes and writes
            // it back (`DeviceRegistry.swift:391-403`), on first launch, with
            // no server in it — and `DomovoiApp.swift:142` is the only
            // `ShellModel(` in the app and always passes it. So this arm is
            // reached by a `ShellModel` built with no `deviceSelf` at all,
            // which is a test's, and by nothing a person can do. Anything
            // written on the premise that an unpaired phone has no player was
            // wrong; the sentences hung on it are deleted rather than
            // reworded (`StationsStrings`, `PhoneMediaStrings`).
            return nil
        }
        guard let made = buildPlayer(container, { [weak self] in self?.deviceID ?? "" }) else { return nil }
        playerBuilds += 1
        heldPlayer = made
        // Told on the next turn, never here: this getter runs inside view
        // bodies, and a tracked write during one is SwiftUI's "Modifying
        // state during view update" (``playerReady``).
        Task { @MainActor [weak self] in self?.playerReady = true }
        // The scope is settled **before** anything can be queued, so the
        // first item is stamped with the house it came from.
        made.serverChanged(to: playerScope)
        made.listenerPersonID = listeners.personID
        made.listens = listens
        // Where the player's own late sentences go. The two that come back
        // with nobody holding the question — a room's answer to the pause a
        // play here sent it, and a fire-and-forget room control that failed —
        // reach the person through the shell's toast, which is the one surface
        // that outlives the screen the tap was on. ``PlayerModel/say`` says
        // which two and why it is not every refusal.
        made.say = { [weak self] note in self?.showToast(note) }
        // Playing on the phone, or casting, ends listening along.
        made.willStart = { [weak self] in self?.heldListenAlong?.localPlaybackStarted() }
        // Up next on the phone itself (P9): the server the app talks to keeps
        // a session for this phone's queue. Only while paired, never in room
        // mode, and only for a shell given the preference (the app's).
        if let autoplay = upNextAutoplay {
            made.upNext = makeUpNext(for: made, autoplay: autoplay)
        }
        return made
    }

    /// This phone's Autoplay choice; nil for a shell with no Up next.
    public let upNextAutoplay: UpNextAutoplayStore?

    /// The household's Music mix Autoplay default, by server (1.3.0): what
    /// Up next's switch shows until the person flips it on this phone.
    public let mixDefaults = MixDefaults()

    /// The servers whose Radio play-in-room route answered missing, so
    /// Stations hides "play in a room" there until the app restarts
    /// (``StationsRoomPlayBackstop``). Here, because the screen's own model
    /// is rebuilt on every visit.
    public let stationsRoomPlayBackstop = StationsRoomPlayBackstop()

    /// The phone's Up next over `player`, keyed by the server the app talks
    /// to (`AppContainer.kt`, 4fb53334).
    private func makeUpNext(for player: PlayerModel, autoplay: UpNextAutoplayStore) -> PhoneUpNext {
        // Read live: the id is per house (see ``deviceID``), and a switch changes it.
        let deviceID: @MainActor () -> String = { [weak self] in self?.deviceID ?? "" }
        let store = container.store
        let lock = container.lock
        let client = container.client
        let listeners = self.listeners
        let owners = self.owners
        let defaults = self.mixDefaults
        let env = PhoneUpNextEnv(
            server: { ServerCredentials.normalize(store.serverURL) },
            paired: { [weak self] in (self?.isPaired ?? false) && !lock.roomModeActive },
            deviceID: deviceID,
            autoplayChoice: { autoplay.choice },
            autoplayDefault: { server in defaults.autoplayDefault(for: server) },
            readAutoplayDefault: { server in
                // Kept under the server it was asked of; an older server (no
                // Music mix) or one not reachable teaches nothing.
                do throws(DomovoiError) {
                    let mix = try await readHouseholdMix(client: client, server: server)
                    defaults.heard(server, mix)
                } catch {}
            },
            saveAutoplay: { autoplay.set($0) },
            listenerPick: { listeners.pick(for: $0) },
            shared: { owners.sharedScreen(for: $0) == true },
            setListener: { [weak self] id in self?.listenerChanged(to: id) },
            people: { server in
                do {
                    let rows = try await client.raw(method: "GET", path: PeoplePath.roster, onlyTo: server)
                    return UpNextPeople.read(rows)
                } catch {
                    return []
                }
            }
        )
        return PhoneUpNext(api: HttpUpNextApi(client: client, deviceID: deviceID), host: player, env: env)
    }

    /// Whether a player exists **without building one**.
    ///
    /// For a test, and for anything that wants to say "nothing is playing"
    /// without the asking being what starts a player. Reading ``player``
    /// builds one; reading this never does.
    public var playerIsBuilt: Bool { heldPlayer != nil }

    /// ``playerIsBuilt``, **tracked**: what the docked mini player watches
    /// (2026-11-20), so the bar appears once something has built the player
    /// and the bar itself never is what builds it — a player built at launch
    /// activates a `.playback` session and stops whatever the person was
    /// already listening to. Set a turn after the build, for the reason at
    /// the write.
    public private(set) var playerReady = false

    /// How many players this shell has built. One, for the life of a shell —
    /// `PlayerOwnerTests` is the thing that says so.
    ///
    /// Outside observation with the other two: a route slot reads ``player``
    /// from a `body` to decide whether it may draw a play control
    /// (`RouteScreen.swift`'s `stations` slot), and a **tracked** counter
    /// moving there is SwiftUI's "Modifying state during view update".
    @ObservationIgnored public private(set) var playerBuilds = 0

    @ObservationIgnored private var heldPlayer: PlayerModel?

    private let buildPlayer: ShellPlayerBuilder

    /// Which house the app talks to now, as the player's own scope type.
    ///
    /// Read off the **store** and not off ``inputs``: `inputs` is a snapshot
    /// taken at the last ``refresh()`` and can lag the store by one switch,
    /// and the client reads the store — so the store is what a request was
    /// actually aimed at. The same reason ``register()`` reads it there.
    private var playerScope: PlayerServerScope {
        let url = container.store.serverURL
        let pin = IdentityGate.pinKey(url).flatMap { container.store.pinFor($0) }
        return PlayerServerScope.of(serverURL: url, pin: pin)
    }

    /// Tell the player the house moved, if there is one.
    ///
    /// **Told, not torn down**, which is the whole reason
    /// ``PlayerModel/serverChanged(to:)`` exists: it drops whatever came from
    /// the old server out of the queue, ends a cast to one of its rooms
    /// *without a word to the new server*, and **leaves the phone's own songs
    /// playing**. Tearing the player down here would stop a song that lives on
    /// the handset because the phone changed house, which is nothing to do
    /// with it. What *is* torn down is everything of the old house: that is
    /// `dropServerMedia()`, inside the player.
    ///
    /// Called from ``refresh()``, which is where every address change already
    /// arrives, and a no-op when the house has not moved.
    /// **The shell keeps no copy of the scope.** It held one until this
    /// review: a field that merged the old spelling with the new
    /// (``PlayerServerScope/merge(_:)``), was stored, and was then read by
    /// nothing — the *unmerged* scope went to the player, which merges against
    /// its own held one anyway (`PlayerModel.serverChanged`). Dead state that
    /// reads as if the shell were tracking something is worse than no state:
    /// the next reader believes it.
    private func playerServerChanged() {
        heldPlayer?.serverChanged(to: playerScope)
        heldListenAlong?.serverChanged(to: container.store.serverURL)
    }

    // MARK: - listening along (1.5.0)

    /// Listening along to a room (``ListenAlongModel``): built on first
    /// read, nil on a platform with no audio (the package's macOS tests) and
    /// without a device id. One per app, because the phone listens to one
    /// room at a time and the lock screen is one slot.
    public var listenAlong: ListenAlongModel? {
        if let heldListenAlong { return heldListenAlong }
        guard let deviceID, !ServerCredentials.isBlank(deviceID),
              let made = buildListenAlong(container, { [weak self] in self?.deviceID ?? "" }) else { return nil }
        heldListenAlong = made
        // The rule with the phone's own player (``ListenAlongModel``):
        // joining pauses it, and it hands the lock screen back on leave.
        made.pauseLocal = { [weak self] in self?.heldPlayer?.handOverForListening() }
        made.reclaimLockScreen = { [weak self] in self?.heldPlayer?.reclaimNowPlaying() }
        made.currentServer = { [weak self] in self?.container.store.serverURL ?? "" }
        return made
    }

    @ObservationIgnored private var heldListenAlong: ListenAlongModel?

    /// The phone's one lyrics reader and one set of timing nudges, shared by
    /// Music and the listening-along bar (1.6.2): two nudge stores would each
    /// write their own copy of the map over the other's.
    @ObservationIgnored public private(set) lazy var lyricsStore = MusicLyricsStore(container: container)
    @ObservationIgnored public private(set) lazy var lyricsNudges = MusicLyricsNudgeStore()

    /// How listening along is built; a test passes its own.
    @ObservationIgnored public var buildListenAlong: ShellListenAlongBuilder = ShellModel.systemListenAlong

    /// The real one: `AVPlayer` with a short buffer, the `.playback` session
    /// and the app's one lock-screen publisher. Nil on any platform but iOS.
    public static func systemListenAlong(_ container: AppContainer, _ deviceID: @escaping @MainActor () -> String) -> ListenAlongModel? {
        #if os(iOS)
        return ListenAlongModel(
            client: container.client,
            deviceID: deviceID,
            audio: AVListenAlongAudio(),
            session: AVAudioSessionControl(),
            lockScreen: MPNowPlayingPublisher.sharedFetching(through: container.client),
            events: container
        )
        #else
        return nil
        #endif
    }

    /// Who the house's resume positions are saved under, on this phone.
    ///
    /// The owner, 2026-11-03 (answer 11): "yes, match Android: build the
    /// 'listening as' picker". ``PlayerListenerStore`` is this phone's own
    /// record of it, exactly as `prefs.listenerPersonId` is on Android
    /// (`Prefs.kt:115`) — **one value for the install**, not one per house,
    /// which is Android's shape.
    public let listeners: PlayerListenerStore

    /// The listener changed in Settings: the player saves under the new
    /// person from here on.
    ///
    /// Only ever **forward**: a place already written under the old person
    /// stays theirs. That is the server's own model — the row is keyed by
    /// (device, person), `spoken_audio.py:145-147` — and moving rows between
    /// people is not something a picker may do behind somebody's back.
    public func listenerChanged(to personID: String?) {
        listeners.set(personID)
        heldPlayer?.listenerPersonID = personID
    }

    // MARK: - "this is me" and listening history (the CLAIM unit, 2026-11-14)

    /// Whose the phone is per server, and the claim keys
    /// (``DeviceOwnerBook``). Every claim and every registration answer is
    /// written here, keyed by the server it was for.
    public let owners: DeviceOwnerBook

    /// Listening history from the phone's own player, or nil for a shell
    /// built without an outbox (a test's). Handed to the player as its
    /// ``PlayerModel/listens`` hook.
    public let listens: ListenLog?

    /// Bumped whenever whose the phone is, its key or the shared-screen
    /// answer may have moved. Carries nothing: a view that draws the owner
    /// reads it so that it follows (``DeviceOwnerBook`` is not observable).
    public private(set) var ownerRevision = 0

    /// Whose the phone is may have changed (a claim, a registration, a
    /// server switch): the listener follows it (``PlayerListenerStore``),
    /// the player is told, and views re-read. A shared screen loses its
    /// "listening as" pick (the web's `SpokenAudio.forgetPick`).
    public func ownersChanged() {
        let server = container.store.serverURL
        if owners.sharedScreen(for: server) == true { listeners.forgetPick(for: server) }
        heldPlayer?.listenerPersonID = listeners.personID
        // Bumped only when something a view draws moved: ``refresh()`` runs
        // this, and runs once a second under the token-trouble countdown.
        let seen = OwnerSeen(
            server: ServerCredentials.normalize(server),
            owner: owners.deviceOwner(for: server),
            shared: owners.sharedScreen(for: server),
            keyHeld: owners.holdsClaimKey(for: server),
            listener: listeners.personID,
            deviceID: deviceID
        )
        if seen != ownerSeen {
            ownerSeen = seen
            ownerRevision += 1
        }
        personIdentityMayHaveMoved()
    }

    /// Who this phone's requests are made as, read now off the same stores
    /// the client reads (``PersonIdentity``).
    public var personIdentity: PersonIdentity {
        let store = container.store
        let server = store.serverURL
        let pin = IdentityGate.pinKey(server).flatMap { store.pinFor($0) }
        return PersonIdentity(
            server: server,
            pin: pin?.fingerprint,
            token: ServerCredentials.isBlank(server) ? nil : store.token(for: server),
            deviceID: deviceID,
            deviceKeyHeld: container.deviceKeys.holdsDeviceKey(for: server),
            personID: owners.deviceOwner(for: server)?.id,
            sharedScreen: visibility.sharedScreen,
            admin: container.admin.signedIn,
            ownerAnnouncements: ownerAnnouncements
        )
    }

    /// `device_owner_changed` frames for this phone, counted
    /// (``deviceOwnerEventArrived(_:)``).
    @ObservationIgnored private var ownerAnnouncements = 0

    /// The house's realtime word that a device's owner moved (an admin gave
    /// this phone to someone else, or released it, from the dashboard). For
    /// THIS phone at THIS server it is a person change
    /// (``PersonScope/Part/person``): person-scoped caches go now, then the
    /// blocking full refresh (``ownerChangedByTheHouse()``, core-0133), whose
    /// registration re-reads whose the phone is. The device id and keys are
    /// untouched.
    /// Any other device, another server, a frame without an id or any other
    /// type: nothing.
    ///
    /// The frame is `{type, device_id, owner_person_id}`, ids at the TOP
    /// level (claim approval's final shapes, 1.5.0): nothing is read from
    /// under `data` / `payload` / `body`.
    func deviceOwnerEventArrived(_ frame: StateEvent) {
        guard frame.type == Self.deviceOwnerChangedEvent else { return }
        let active = container.store.serverURL
        if !frame.server.isEmpty,
           ServerCredentials.normalize(frame.server) != ServerCredentials.normalize(active) { return }
        guard let mine = deviceID, !mine.isEmpty,
              let named = Self.deviceIDNamed(in: frame.frame), named == mine
        else { return }
        ownerAnnouncements += 1
        personIdentityMayHaveMoved()
        // The house sends this to every socket with the owner it has now
        // (null when released). The owner this phone already holds (our own
        // claim's echo, or a repeat) moves the key above and nothing else.
        let says = Self.ownerNamed(in: frame.frame)
        // A frame without `owner_person_id` says nothing here (`says` is nil):
        // the wipe then falls to the re-read's own person change.
        // Another owner than the one this phone holds (an explicit null counts):
        // the saved away copy is the old person's, and goes now, not after the
        // re-read, which may fail. The same id again (a repeat, our own
        // claim's echo) moves nothing.
        if case .some(let named) = says, named != owners.deviceOwner(for: active)?.id {
            container.awayCopy.forget()
        }
        if case .some(let owner) = says, owner == owners.deviceOwner(for: active)?.id {
            return
        }
        // Our own claim's echo, ahead of the PUT's answer: the answer stores
        // the owner and runs whatever refresh the change needs.
        if case .some(let owner) = says, let claim = claimInFlight,
           claim.server == ServerCredentials.normalize(active), claim.personID == owner {
            return
        }
        // This phone's own ask being collected (claim approval): read the
        // ask now; its answer stores the owner and runs the claim's refresh.
        if claims.expects(owner: says) {
            let before = owners.deviceOwner(for: active)
            Task { @MainActor [weak self] in
                guard let self else { return }
                await self.claims.poll()
                // The read didn't store the owner the house named (the ask is
                // still waiting, or was answered otherwise): the owner moved
                // some other way, an admin's say, and gets the full refresh.
                guard case .some(.some(let named)) = says,
                      ServerCredentials.normalize(self.container.store.serverURL) == ServerCredentials.normalize(active),
                      self.owners.deviceOwner(for: active)?.id != named
                else { return }
                await self.ownerChangedByTheHouse(previous: .some(before))
            }
            return
        }
        Task { @MainActor [weak self] in await self?.ownerChangedByTheHouse() }
    }

    /// The `owner_person_id` a frame names: `.some(nil)` for an explicit
    /// null (released), `.some(id)` for a person, nil when the frame does
    /// not say (read as a change). Top level only.
    static func ownerNamed(in frame: String) -> Int?? {
        guard let object = (try? JSONSerialization.jsonObject(with: Data(frame.utf8))) as? [String: Any],
              let value = object["owner_person_id"]
        else { return nil }
        if value is NSNull { return .some(nil) }
        if let number = value as? NSNumber, CFGetTypeID(number) != CFBooleanGetTypeID() {
            return .some(number.intValue)
        }
        if let text = value as? String, let id = Int(text) { return .some(id) }
        return nil
    }

    /// The realtime type the house sends when a device's owner moves.
    public static let deviceOwnerChangedEvent = "device_owner_changed"

    /// The `device_id` a frame names, at its top level.
    static func deviceIDNamed(in frame: String) -> String? {
        guard let object = (try? JSONSerialization.jsonObject(with: Data(frame.utf8))) as? [String: Any] else {
            return nil
        }
        return object["device_id"] as? String
    }

    /// Tell ``AppContainer/personScope`` who the requests are made as now. A
    /// real change clears every cache keyed by the part that moved before
    /// this returns (``PersonScope/update(_:)``); the same identity again is
    /// a no-op. Nothing here touches a key or an id.
    ///
    /// Called from ``ownersChanged()`` — which a claim or "not me" from any
    /// screen (``claimHere(_:personID:)``), a registration answer, a forget
    /// and every ``refresh()`` (a server switch, a token arriving or going, a
    /// re-trusted key) already run — and from the shared-screen answer, the
    /// device key coming or going and an admin grant starting or ending.
    public func personIdentityMayHaveMoved() {
        container.personScope.update(personIdentity)
    }

    private struct OwnerSeen: Equatable {
        let server: String
        let owner: DeviceOwner?
        let shared: Bool?
        let keyHeld: Bool
        let listener: String?
        let deviceID: String?
    }

    @ObservationIgnored private var ownerSeen: OwnerSeen?

    private static func listenLog(
        container: AppContainer,
        outbox: ListenOutbox?,
        listeners: PlayerListenerStore,
        owners: DeviceOwnerBook,
        deviceSelf: (@Sendable () -> DeviceSelf)?
    ) -> ListenLog? {
        guard let outbox, let deviceSelf else { return nil }
        let store = container.store
        let lock = container.lock
        let client = container.client
        let active: @Sendable () -> String = { ServerCredentials.normalize(store.serverURL) }
        let off = RecordingOff()
        let sender = ListenSender(
            outbox: outbox,
            client: client,
            server: active,
            canSend: { server in !lock.roomModeActive && client.deviceToken != nil },
            onRecordingOff: { off.fire() }
        )
        let log = ListenLog(
            outbox: outbox,
            tracker: ListenTracker(monoMs: TokenHealth.monotonicMs),
            sender: sender,
            server: active,
            deviceID: { deviceSelf().deviceID },
            pickFor: { listeners.pick(for: $0) },
            sharedAt: { owners.sharedScreen(for: $0) == true },
            roomMode: { lock.roomModeActive }
        )
        off.log = log
        return log
    }

    /// The sender's "the household keeps none", on its way to the main
    /// actor. `@unchecked Sendable`: its one property is main-actor
    /// isolated and set once, before the sender can call ``fire()``.
    private final class RecordingOff: @unchecked Sendable {
        @MainActor weak var log: ListenLog?
        func fire() { Task { @MainActor [weak self] in self?.log?.recordingOff() } }
    }

    /// Tear the loop down: the shell is going away.
    public func stop() {
        // Unsubscribe, do NOT stop the socket: it is ``AppContainer``'s and
        // lives for the process, exactly as Android's `bus` does, whose only
        // `stop()` caller is room mode. What has to go is the pair of
        // closures reaching back into this object.
        container.socketRelay.disconnect()
        driver.stop()
        friendHouses.stop()
        waitTick?.cancel()
        waitTick = nil
        toastTask?.cancel()
        toastTask = nil
        if let networkSink {
            container.removeNetworkChangeSink(networkSink)
            self.networkSink = nil
        }
        if let tokenHealthSink {
            container.removeTokenHealthChangeSink(tokenHealthSink)
            self.tokenHealthSink = nil
        }
        if let selectionSink {
            container.removeServerSelectionSink(selectionSink)
            self.selectionSink = nil
        }
    }

    // MARK: - Friend Houses (Android 394473e2)

    /// Start Friend Houses' gate: read now, and on every trigger from here
    /// on. The app's one call, once the household side is built; `notifications`
    /// is the system centre, which a package test cannot build, so a shell
    /// without it runs the gate with no notifications.
    public func startFriendHouses(notifications: (any AlertsNotificationCentre)? = nil) {
        let lock = container.lock
        let roomMode: @Sendable () -> Bool = { lock.roomModeActive }
        let alerts = notifications.map { centre in
            FriendHouseAlerts(
                api: friendHouses.api,
                store: FhSeenBook(),
                sink: FhNotificationSink(centre: centre, roomMode: roomMode),
                roomMode: roomMode
            )
        }
        friendHouses.start(alerts: alerts)
        friendHouses.setForeground(phase == .active)
    }

    /// Room mode begins (1.5.1): a room is never an admin phone, so the
    /// mark goes (a sign-in after room mode sets it again), and "Someone is
    /// waiting…" is taken back.
    public func claimsQuietForRoomMode() {
        let server = container.store.serverURL
        guard !ServerCredentials.isBlank(server) else { return }
        claimWaitingBook.setAdminPhone(false, server: server)
        guard let centre = claimNotifications, let key = AppContainer.serverKey(server) else { return }
        let id = ClaimWaitingNotice.identifier(serverKey: key)
        Task {
            await centre.removeDelivered([id])
            await centre.removePending([id])
        }
    }

    /// Room mode begins: Friend Houses stops, hides, and takes back its
    /// notifications (``FriendHousesGate/pauseForRoomMode()``).
    public func pauseFriendHousesForRoomMode() {
        friendHouses.pauseForRoomMode()
    }

    /// Room mode ended: Friend Houses starts again.
    public func resumeFriendHousesAfterRoomMode() {
        friendHouses.resumeAfterRoomMode(foreground: phase == .active)
    }

    /// The gate's verdict changed: a route that lost it goes home, and a
    /// notification tap waiting for it is taken.
    func friendHousesChanged() {
        _ = navigation.capabilitiesChanged(visibility)
        takePendingRoute()
    }

    /// A launcher's count for `route`, or nil for none: Friend houses' unread
    /// messages while it is shown (Android's `SidebarCounts.friendHouses`).
    public func badge(for route: Route) -> Int? {
        guard route == .friendHouses else { return nil }
        return friendHouses.badge(inputs.serverURL)
    }

    // MARK: - the plumbing

    private func updateReachability() {
        driver.update(serverURL: inputs.serverURL, connected: connected, phase: phase)
    }

    /// Start or stop the countdown, from the one decision that says whether
    /// there is anything to count (``tokenTroubleTicks(_:)``).
    ///
    /// **This is the only place `waitTick` is assigned**, and it is the only
    /// arbiter: the loop itself never decides to stop, it calls
    /// ``refresh()``, which comes back here, which cancels it once the wait
    /// has run out. One owner, so a finished task cannot be left in the slot
    /// blocking the next one.
    private func updateWaitTick() {
        let wanted = phase == .active && tokenTroubleTicks(screen)
        guard wanted != (waitTick != nil) else { return }
        guard wanted else {
            waitTick?.cancel()
            waitTick = nil
            return
        }
        waitTickGeneration += 1
        let generation = waitTickGeneration
        waitTick = Task { @MainActor [weak self] in
            await self?.countDownTheWait(generation: generation)
        }
    }

    /// Re-read the wait once a second until there is nothing left to count.
    ///
    /// Android's `LaunchedEffect(waitUntil) { while (…) { delay(1000);
    /// clockNow = … } }` (`AppShell.kt:186-192`). The wait itself is not
    /// stored anywhere here: ``AppContainer/shellInputs()`` derives it from
    /// ``TokenHealth/waitMs(_:)`` against the container's clock, so one
    /// ``refresh()`` is the whole tick, and when the wait runs out `trouble`
    /// comes back nil (for a ``TokenTrouble/waiting(waitMs:)``) or with
    /// `waitMs: 0` (for a ``TokenTrouble/notRecognised(waitMs:)``, which then
    /// offers `try the old token again`).
    /// - Parameter generation: which start this task is, so that a task
    ///   finishing after it was superseded does not empty the slot its
    ///   successor is in.
    private func countDownTheWait(generation: Int) async {
        while !Task.isCancelled {
            do { try await tick(tokenTroubleTickMs) } catch { break }
            if Task.isCancelled { break }
            // Which calls `updateWaitTick()`, which cancels this task the
            // moment there is nothing left to count.
            refresh()
        }
        if waitTickGeneration == generation { waitTick = nil }
    }

    /// A reachability verdict landed.
    ///
    /// **The `wake()` is not about reachability, it is about the gate.** The
    /// probe is `DomovoiClient.answers()`, which goes through
    /// `perform(_:mode:.scoped)`, which `await`s `prepareIdentity(…)` — so by
    /// the time a verdict exists, the identity gate's cache is warm for this
    /// server. The socket cannot take that proof itself: its `mint()` goes
    /// through the **synchronous** `tokenOutcome(for:wsUpgrade:)`, which can
    /// only read the cache.
    ///
    /// Without this line, a cold process on a correctly paired phone parked
    /// `.notNow` on the empty cache and stayed parked for ever, with a
    /// permanently grey live dot whose own explanation claimed it was
    /// reconnecting. ``StateSocket/wake()`` would have fixed it in one call
    /// and nobody made the call.
    ///
    /// It cannot spin: a wake over a question whose answer has not changed
    /// asks `mint()` again, which reads two caches and sends nothing
    /// (`testAWaitingSocketSendsNothingHoweverOftenItIsWoken`: 300 wakes, 0
    /// requests). And a wake now also rescues an attempt that never came
    /// back, which a probe's cadence could thrash — so that rescue is bounded
    /// by ``stateSocketConnectBudgetMs`` and the bound is measured
    /// (`testWakingASocketThatIsStillConnectingDoesNotThrashIt`).
    /// Internal rather than private so `UnclaimedServerTests` can pin the
    /// back-in-reach guard below: the loop publishes a verdict on **every**
    /// probe while the socket is down (``askWhileOnScreen``), so without
    /// `was` an unpaired phone beside an answering server would send a
    /// status read every probe, for ever.
    /// An answer, or a stretch gone ``lookingAfterMs`` without one, for the
    /// server it was asked of. One for a server that is no longer the active
    /// one is dropped: it is no evidence about this one.
    func reachEventArrived(_ event: ReachEvent) {
        let wasScreen = screen
        switch event {
        case .answered(let server):
            guard server == inputs.serverURL else { return }
            answeredServer = server
            lookingServer = nil
            noticeTokenNeeded()
        case .looking(let server):
            guard server == inputs.serverURL else { return }
            lookingServer = server
        }
        // A request that waited on the Connecting screen (a notification
        // tapped at launch) is taken by whichever shell is up now.
        if screen != wasScreen { takePendingRoute() }
    }

    func verdictArrived(_ verdict: Bool) {
        let was = unreachable
        unreachable = verdict
        container.socket.wake()
        // Unclaimed server: back in reach is a new chance to ask (Android's
        // `unreachable` key); a house out of reach is never asked.
        if was, !verdict { unclaimed.ask(.reachable, unreachable: false) }
    }

    /// The network picture changed.
    ///
    /// A new network invalidates every cached identity verdict
    /// (`AppContainer`'s sink calls `gate.networkChanged()` first), so the
    /// socket's question has a new answer whichever way it goes.
    ///
    /// This path is **not** the one H1 was about, and the review was right to
    /// say so: a network drop reaches the socket as a transport `.lost` and
    /// retries on the ladder rather than parking. It is wired because the
    /// state it describes really did change, not because anything was
    /// observed to be stuck on it.
    private func networkChanged() {
        networkGeneration += 1
        container.socket.wake()
        // ...and the listening-history outbox goes (`AppContainer.kt`'s
        // network watch, `listens.flushSoon(3_000)`).
        listens?.flushSoon(delayMs: 3_000)
    }

    /// Act on a route asked for from outside the UI.
    ///
    /// **Which shell is up decides what happens to it**, exactly as on
    /// Android, where three different composables read the same flow:
    ///
    ///  - `"picker"` opens the connection dialog, from either shell
    ///    (`AppShell.kt:209`). It is the only one the app itself sets and it
    ///    is deliberately not in ``AppContainer/routesFromOutside``.
    ///  - in the **workspace**, a route in the allow-list is navigated to
    ///    (`AppShell.kt:322-334`). Containers is a Settings section, so a
    ///    container incident's tap opens Settings → Health.
    ///  - in the **local shell**, only `"chat"` is acted on, and only by
    ///    selecting the Chat tab if there is one (`AppShell.kt:596-603`).
    ///    Anything else is **left pending**, which is Android's behaviour and
    ///    worth keeping: a timer alert tapped while the server is out of
    ///    reach lands on Home when the workspace comes back, rather than
    ///    being thrown away.
    private func takePendingRoute() {
        guard let asked = container.pendingRoute else { return }
        if asked == AppContainer.pickerRoute {
            _ = container.takePendingRoute()
            openConnection()
            return
        }
        switch screen {
        case .workspace:
            // "Someone is waiting for an admin to say yes." tapped: the admin
            // sign-in (Face ID for today's grant, or Settings for the
            // password), then the approvals above every screen.
            if asked == ClaimWaitingNotice.route {
                _ = container.takePendingRoute()
                let claims = claims
                Task { await claims.signInAsAdmin() }
                return
            }
            // Friend Houses: a message's tap opens Friend houses only once
            // this server's verdict says it is on; a verdict that says hidden
            // drops the request, and none yet (a cold start from the
            // notification) leaves it waiting for the first read
            // (`AppShell.kt`'s `FRIEND_HOUSES_ROUTE` branch).
            if asked == FriendHousesGate.route {
                if friendHouses.shownFor(inputs.serverURL) != nil {
                    if navigation.takeRouteFromOutside(asked) { _ = container.takePendingRoute() }
                } else if friendHouses.state.answered(inputs.serverURL) {
                    _ = container.takePendingRoute()
                }
                return
            }
            if navigation.takeRouteFromOutside(asked) {
                _ = container.takePendingRoute()
            }
        case .localMedia:
            if asked == "chat" {
                if let at = localShellTabs.firstIndex(of: .chat) {
                    localTab = at
                } else {
                    // No Chat here: a help thread from the server has nowhere
                    // to open, and must not pop up on some later visit.
                    _ = container.takePendingChatThread()
                }
                _ = container.takePendingRoute()
                return
            }
            // A notification tapped while away asks for a screen of the
            // workspace (Home's timers, a container incident, Friend houses):
            // with no workspace here it is let go rather than kept, which
            // used to jump the app there whenever home came back, maybe hours
            // later (`AppShell.kt`, 2026-11-19). Not while the server is
            // still being looked for at launch: it may answer in a moment.
            if !looking { _ = container.takePendingRoute() }
        case .pairing, .tokenTroubleCard, .connecting:
            // None of these screens can navigate anywhere; the request waits
            // for a shell that can.
            return
        }
    }
}
