import Foundation
import Observation

// ===========================================================================
// Away chat on this phone (1.5.0): whether it is set up, the offer, and when
// the Tor engine may run.
// ===========================================================================

/// Whether the phone is at home, by the app's own reckoning: the shell's
/// screen. Away is the one leaf that means the saved house is out of reach
/// (``LocalReason/outOfReach``, which the reachability probe decides);
/// every other screen is either at home (the workspace, pairing, the token
/// card, the first Connecting moment) or has no house to chat with.
public func awayIsAway(_ screen: ShellScreen) -> Bool {
    screen == .localMedia(.outOfReach)
}

/// The newest proof the house was there: the handshake or any frame read
/// from it, on any of a session's connections (the clock's seconds). Recorded
/// only; nothing is sent for it. Dropped by a failed try, a closed connection
/// or a stop (1.6.2, the header's "Home reachable").
public final class AwayHeard: @unchecked Sendable {
    private let lock = NSLock()
    private var at: Double?
    private var sealed = false
    private let clock: AwayClock

    public init(clock: AwayClock) { self.clock = clock }

    func record() { let now = clock.now(); lock.withLock { if !sealed { at = now } } }
    func clear() { lock.withLock { at = nil } }
    /// The session is over: nothing it still has in flight proves anything.
    func seal() { lock.withLock { sealed = true; at = nil } }
    /// The clock's seconds, or nil.
    public var heardAt: Double? { lock.withLock { at } }
}

/// When the Tor engine runs, and the chat screen's away link while it does.
///
/// **The rule (core-0070):** the engine runs only while the chat screen is
/// open **and** the phone is off the home network, and never in the
/// background. It stops ``stopDelaySec`` after the chat closes (a quick look
/// at another tab does not pay for a new Tor start), at once when the phone
/// gets home (chat goes back to today's path) and at once when the app leaves
/// the screen.
@MainActor
@Observable
public final class AwayChatController {

    /// What the chat's header says about the connection.
    public enum Phase: Equatable, Sendable {
        /// Not running.
        case off
        case connecting
        /// The house's onion isn't ready for this phone yet (B1): said, and
        /// the controller keeps connecting.
        case gettingReady
        case ready
        case failed(String)
    }

    public static let stopDelaySec: Double = 15
    /// How long the controller waits between connects while the house is
    /// getting ready.
    public static let readyRetrySec: Double = 15
    /// How long a connect that can't find the onion is still called "getting
    /// ready", counted from when the house last said it wasn't ready (stored
    /// with the flag, wall clock, so it outlives the session): the time a
    /// house that has just started or restarted needs to publish it (the
    /// house's own countdown is a minute or two), with room to spare. After
    /// it the chat says ``AwayStrings/houseNotAnswering``.
    public static let readyWindowSec: Double = 600

    public private(set) var phase: Phase = .off
    /// The away link for ``ChatModel``, while a session exists.
    public private(set) var link: (any ChatAwayLink)? {
        didSet { linkEpoch += 1 }
    }
    /// Moves whenever ``link`` does, for a view to watch.
    public private(set) var linkEpoch = 0

    /// The open connection is a DAC2 one (hybrid keys).
    public private(set) var hybridLink = false
    /// Moves when what the last connection used (or a broken pin) is
    /// recorded, so the settings card re-reads ``AwayModel/futureProofLine``.
    public private(set) var pqTick = 0

    public private(set) var chatOpen = false
    /// The chat on screen is the one for messages written away and still
    /// unsent, opened while the phone is at home (the home chat list shows
    /// them). The engine runs for it over Tor as it does away, so a "Send
    /// now" goes with the message's own client id to the same house (the
    /// house's 24-hour memory of ids applies); nothing is sent by opening it.
    public private(set) var unsentAtHome = false
    /// The house the at-home screen was opened for (normalised): the engine
    /// runs for it only while that is still the saved house, so a switch to
    /// another house never starts Tor for it on the old screen's account.
    private var unsentHouse: String?
    /// Moves on every ``keysChanged()`` (keys turned off, wiped, replaced or
    /// set up again, even at the same house), for a screen to watch.
    public private(set) var keysEpoch = 0
    public private(set) var atHome = true
    public private(set) var active = true
    /// An `away.leave` is on its way: the engine runs for it.
    public private(set) var leaving = false
    /// When the house expects its onion to be out, on ``AwayClock``'s clock:
    /// the last home-network answer's `seconds_left` (core-0107) from when
    /// it came. Nil: it didn't say (ready, or an older house). In memory
    /// only; the "getting ready" lines count down to it.
    public private(set) var readyBy: Double?
    /// The house said `shutting_down` and nothing has connected since: a
    /// waiting message is "restarting", not just "waiting" (1.6.2).
    public private(set) var goodbye = false
    /// What the house last said that keeps chat from working (turned off, or
    /// this phone not set up there any more), kept after the link ends so the
    /// conversation still says it. Cleared by a connection that worked.
    public var houseNote: String? { keys.note(server()) }
    /// The chat stage's clock and "Try now" state, shared by the list and the
    /// conversation (1.6.2).
    public let stageState = ChatStageState()
    /// The current session's proof the house was there (``AwayHeard``).
    public private(set) var heard: AwayHeard?

    private let keys: AwayKeyStore
    private let transport: any AwayTransport
    private let version: String
    private let server: @MainActor () -> String
    private let clock: AwayClock
    private let stopDelay: Double
    private let directories: AwayTorDirectories?
    private let readyRetry: Double
    private let readyWindow: Double
    private var session: AwaySession?
    private var client: AwayChatClient?
    private var sessionToken = 0
    private var stopping: Task<Void, Never>?
    /// The last session's stop, still running or done (B3): the next session
    /// opens nothing until it has finished.
    private var lastStop: Task<Void, Never>?

    public init(
        keys: AwayKeyStore,
        transport: any AwayTransport,
        version: String,
        server: @MainActor @escaping () -> String,
        clock: AwayClock = .system,
        stopDelay: Double = AwayChatController.stopDelaySec,
        directories: AwayTorDirectories? = nil,
        readyRetry: Double = AwayChatController.readyRetrySec,
        readyWindow: Double = AwayChatController.readyWindowSec
    ) {
        self.readyRetry = readyRetry
        self.readyWindow = readyWindow
        self.keys = keys
        self.transport = transport
        self.version = version
        self.server = server
        self.clock = clock
        self.stopDelay = stopDelay
        self.directories = directories
    }

    /// The enrolment for the active server, if any.
    public var enrolment: AwayEnrolment? { keys.enrolment(for: server()) }

    /// The house was heard from lately enough for the header's "Home
    /// reachable" (``houseProofMs``). Time-based: a view asks again as it
    /// watches the clock (every 5 s while on screen).
    public var proofFresh: Bool {
        guard let at = heard?.heardAt else { return false }
        return DomovoiKit.proofFresh(heardAt: Int64(at * 1000), now: Int64(clock.now() * 1000))
    }

    /// The chat on screen goes the away path: the phone is away and has the
    /// keys for this house. At home, chat is today's path, whatever is kept.
    public var awayPath: Bool { !atHome && enrolment != nil }

    /// Calls from away want the link while the app is on screen (a
    /// `call.listen` for rooms' rings, and the Call buttons): set by the app
    /// from ``AwayCallsModel/wantsLink``.
    public var callsWanted = false {
        didSet { if callsWanted != oldValue { reconcile() } }
    }

    /// A call from away is under way: its `call.media` lives on this link,
    /// so the engine stays up in the background too (the `audio` background
    /// mode carries the app). Set by the app from ``AwayCallsModel/holdsLink``.
    public var callInProgress = false {
        didSet { if callInProgress != oldValue { reconcile() } }
    }

    /// The away link's call requests, while a session exists.
    public var callLink: (any AwayCallSignalling)? { client }

    /// The engine may run now. Away: for the chat, a leave, calls. At home:
    /// only for the unsent chat (``chatOpenedForUnsentAtHome()``), and only
    /// while there are keys.
    public var wanted: Bool {
        let away = (((chatOpen || leaving || callsWanted) && active) || callInProgress) && awayPath
        let unsentHome = chatOpen && unsentAtHome && active && atHome && enrolment != nil
            && unsentHouse == ServerCredentials.normalize(server())
        return away || unsentHome
    }

    /// Whether the engine is running (a session exists).
    public var running: Bool { session != nil }

    /// The house is out of reach, away chat isn't set up for it now, and the
    /// house is why (§8 item 8): the chat says so rather than offering a
    /// composer that can't send.
    public var lapsed: Bool { !atHome && enrolment == nil && keys.lapsed(server()) }

    /// A status or enrolment answer's `seconds_left` (nil: none, which
    /// clears the countdown).
    public func noteSecondsLeft(_ secondsLeft: Int?) {
        readyBy = secondsLeft.map { clock.now() + Double(max(0, $0)) }
    }

    /// Seconds left of the house's countdown now (never below 0), or nil.
    public var secondsLeft: Int? { AwayStrings.secondsLeft(until: readyBy, now: clock.now()) }

    /// The header's "getting ready" line, with the countdown when there is one.
    public var gettingReadyLine: String { AwayStrings.gettingReady(secondsLeft: secondsLeft) }

    // MARK: inputs

    public func chatOpened() {
        // A missed close of the at-home screen can't leave the engine up at home.
        unsentAtHome = false
        unsentHouse = nil
        chatOpen = true
        reconcile()
    }

    /// The unsent chat is open at home: the engine runs for it (see
    /// ``unsentAtHome``). A phone with no keys for this house has no engine.
    public func chatOpenedForUnsentAtHome() {
        unsentAtHome = true
        unsentHouse = ServerCredentials.normalize(server())
        chatOpen = true
        reconcile()
    }

    public func chatClosed() {
        chatOpen = false
        unsentAtHome = false
        unsentHouse = nil
        reconcile()
    }

    /// The saved house changed: an at-home screen for the old one is over.
    public func serverMovedAtHome() {
        guard unsentAtHome else { return }
        chatClosed()
    }

    public func homeChanged(atHome: Bool) {
        guard atHome != self.atHome else { return }
        self.atHome = atHome
        reconcile()
    }

    public func activeChanged(_ active: Bool) {
        guard active != self.active else { return }
        self.active = active
        reconcile()
    }

    /// The keys came or went (turned off, wiped, set up again).
    public func keysChanged() {
        pqTick += 1
        keysEpoch += 1
        setNote(nil)
        goodbye = false
        // Keys turned off, wiped or set up again: the at-home screen is over.
        if unsentAtHome { chatOpen = false; unsentAtHome = false; unsentHouse = nil }
        if session != nil {
            stopNow()
        } else if keys.enrolment == nil {
            // Nothing running, and the last keys gone: Tor's state and cache
            // go too, once any stop still under way has finished (TOR-3).
            cleanUpAfterStops()
        }
        reconcile()
    }

    /// After every stop so far: the key files go, and with no enrolment
    /// left at all, Tor's own state and cache too (TOR-3). Not while a new
    /// session runs (its key is the file).
    private func cleanUpAfterStops() {
        let directories = directories
        let keys = keys
        let previous = lastStop
        lastStop = Task { @MainActor [weak self] in
            await previous?.value
            guard self?.session == nil else { return }
            directories?.removeAuth()
            if keys.enrolment == nil { directories?.removeTorData() }
        }
    }

    // MARK: the rule

    private func reconcile() {
        if wanted {
            stopping?.cancel()
            stopping = nil
            if session == nil { start() }
            return
        }
        guard session != nil else { return }
        if chatOpen == false && !leaving && active && !atHome && enrolment != nil {
            // Closed, still away and on screen: a short grace first.
            guard stopping == nil else { return }
            let delay = stopDelay
            let clock = clock
            stopping = Task { @MainActor [weak self] in
                try? await clock.sleep(delay)
                guard !Task.isCancelled, let self, !self.wanted else { return }
                self.stopNow()
            }
        } else {
            // Home, in the background, or no keys: at once.
            stopNow()
        }
    }

    private func start() {
        guard let enrolment else { return }
        sessionToken += 1
        let token = sessionToken
        let server = enrolment.server
        let keys = keys
        let heard = AwayHeard(clock: clock)
        self.heard = heard
        let session = AwaySession(
            enrolment: enrolment, transport: transport, version: version, clock: clock, after: lastStop,
            closed: { [weak self] why in
                Task { @MainActor in self?.connectionClosed(why, server: server, token: token, keys: keys) }
            },
            pin: {
                switch keys.pinRead(for: server) {
                case .unpinned: return nil
                case .pinned(let pin): return pin
                case .unavailable: throw AwayKeysUnavailable()
                }
            },
            hybridCompleted: { keys.pinHandshake(server: server) },
            opened: { [weak self] hybrid in
                // A connection that really completed: DAC2 or DAC1.
                keys.recordConnection(server: server, dac2: hybrid)
                Task { @MainActor in
                    self?.pqTick += 1
                    guard let self, self.sessionToken == token else { return }
                    self.hybridLink = hybrid
                }
            },
            heard: { heard.record() }
        )
        self.session = session
        let client = AwayChatClient(session: session)
        self.client = client
        link = client
        guard transport.available else {
            phase = .failed(AwayStrings.unreachable)
            return
        }
        // Tor reads the house's client-authorization key from its auth
        // folder: written before it starts, deleted when it stops.
        if let directories {
            do {
                try directories.writeAuth(onion: enrolment.onion, key: enrolment.clientAuth)
            } catch {
                phase = .failed(AwayStrings.unreachable)
                return
            }
        }
        connect(session, token: token, server: server)
    }

    /// Open the session's first connection. While the house is getting ready
    /// (B1) a connect that fails is tried again every ``readyRetrySec``, as
    /// long as this session is the one that is wanted.
    ///
    /// - Parameter quiet: this is one of those retries. The header already
    ///   says what the last try found ("getting ready", or the house isn't
    ///   answering) and a retry never replaces it with "Connecting…"; only
    ///   the try's own result (ready, or a failure) changes it.
    private func connect(_ session: AwaySession, token: Int, server: String, quiet: Bool = false) {
        let keys = keys
        if !quiet { phase = keys.gettingReady(server) && inReadyWindow(server) ? .gettingReady : .connecting }
        Task { @MainActor [weak self] in
            do {
                _ = try await session.connection()
                guard let self, self.sessionToken == token else { return }
                keys.connected(server)
                self.readyBy = nil
                self.cameUp()
                self.phase = .ready
            } catch {
                if self?.sessionToken == token { self?.heard?.clear() }
                guard let self, self.sessionToken == token else { return }
                // Stopped as asked (DTOR_ERR_STOPPED, or our own stop): quiet.
                if error as? AwayTransportError == .stopped || error as? AwayClosed == .closedHere {
                    if self.phase != .ready { self.phase = self.wanted ? .connecting : .off }
                    return
                }
                if keys.gettingReady(server), self.retryable(error) {
                    // "Getting ready" only while a house just started or
                    // restarted may still be publishing; after the window the
                    // onion missing means the house isn't answering.
                    let clock = self.clock
                    self.phase = self.inReadyWindow(server) ? .gettingReady : .failed(AwayStrings.houseNotAnswering)
                    let wait = self.readyRetry
                    try? await clock.sleep(wait)
                    guard self.sessionToken == token, self.wanted, self.session === session else { return }
                    self.connect(session, token: token, server: server, quiet: true)
                    return
                }
                if error as? AwayClosed == .silent || error as? AwayClosed == .dac2Unanswered { keys.markRecheck(server) }
                self.phase = .failed(awayFailureLine(error))
            }
        }
    }

    /// A connection worked: no goodbye or note from before is true any more.
    private func cameUp() {
        goodbye = false
        setNote(nil)
    }

    /// Keep (or forget) the house's word that chat is off, on disk (1.6.2).
    func setNote(_ note: String?) { keys.setNote(note, server: server()) }

    /// The house said "not ready" within ``readyWindow`` seconds of now
    /// (stored with the flag, so reopening the chat doesn't restart it), or
    /// its countdown says it is still on its way. No stored time: expired.
    private func inReadyWindow(_ server: String) -> Bool {
        guard let since = keys.gettingReadySince(server) else { return false }
        let now = keys.wallClock()
        return now < since + readyWindow || (secondsLeft ?? 0) > 0
    }

    /// A connect that may work once the house's onion is published: not
    /// found, timed out, silent. A goodbye with a reason is the house's word.
    private func retryable(_ error: any Error) -> Bool {
        switch error {
        case let closed as AwayClosed:
            if case .bye = closed { return false }
            return closed != .closedHere && closed != .silent && closed != .dac2Unanswered
        case let t as AwayTransportError: return t != .notAvailable && t != .stopped
        default: return false
        }
    }

    /// A connection ended. Silence, `revoked` and `away_off` all mean the
    /// next connect will fail silently: the house is asked why next time the
    /// phone is home (§5, §8 item 8). Idle and replaced connections are
    /// opened again by the next request.
    private func connectionClosed(_ why: AwayClosed, server: String, token: Int, keys: AwayKeyStore) {
        switch why {
        case .silent, .dac2Unanswered, .bye("revoked"), .bye("away_off"):
            keys.markRecheck(server)
        default:
            break
        }
        // The house said this phone was revoked: what waits unsent for it
        // goes (only when the phone hears it; `away_off` is not this).
        if why == .bye("revoked") { keys.houseGone?(ServerCredentials.normalize(server)) }
        // The house turned chat from away off: the saved copy goes (heard
        // here whether or not this is still the live session).
        if why == .bye("away_off") { keys.houseAwayOff?(ServerCredentials.normalize(server)) }
        // Only the live session's far-side close breaks the pin: one from a
        // session since stopped or overtaken by a newer dial never does.
        guard sessionToken == token, session != nil else { return }
        hybridLink = false
        heard?.clear()
        switch why {
        case .bye("shutting_down"): goodbye = true
        case .bye("away_off"): setNote(AwayStrings.awayOff)
        case .bye("revoked"): setNote(AwayStrings.notSetUpAnyMore)
        default: break
        }
        switch why {
        case .bye("revoked"), .bye("away_off"), .bye("shutting_down"), .silent, .dac2Unanswered:
            phase = .failed(AwayStrings.line(for: why))
        default:
            break
        }
    }

    /// What an `away.leave` came to.
    public enum LeaveOutcome: Equatable, Sendable {
        /// The house removed this phone: wipe the keys.
        case left
        /// The house refused (`unavailable`, `rate`) or wasn't reached:
        /// nothing happened, the keys stay; this is what to say.
        case kept(String)
    }

    /// Turn away chat off for this phone from away (§4.7, core-0086): the
    /// engine runs for it (the chat needn't be open), `away.leave` goes over
    /// the Noise channel, and the engine stops again as usual afterwards.
    public func leave() async -> LeaveOutcome {
        guard !atHome, enrolment != nil else { return .kept(AwayStrings.homeNetworkOnly) }
        leaving = true
        reconcile()
        defer {
            leaving = false
            reconcile()
        }
        guard transport.available, let client else { return .kept(AwayStrings.unreachable) }
        do {
            try await client.leave()
            return .left
        } catch let err as AwayErr {
            return .kept(AwayStrings.line(for: err))
        } catch {
            return .kept(awayFailureLine(error))
        }
    }

    /// A request on the link worked or failed: the header follows the last
    /// word (a reconnect that worked clears an old failure).
    public func linkAnswered() {
        if session != nil, transport.available {
            keys.connected(server())
            readyBy = nil
            cameUp()
            phase = .ready
        }
    }

    private func stopNow() {
        stopping?.cancel()
        stopping = nil
        sessionToken += 1
        let s = session
        session = nil
        client = nil
        link = nil
        hybridLink = false
        // A frame still in flight from this session must not prove anything
        // after the stop.
        heard?.seal()
        heard = nil
        phase = .off
        let directories = directories
        let keys = keys
        guard let s else {
            cleanUpAfterStops()
            return
        }
        let previous = lastStop
        lastStop = Task { @MainActor [weak self] in
            // One stop after another, in order, and Tor stopped off the main
            // thread (the engine's stop runs on a queue of its own).
            await previous?.value
            await s.stop()
            // Not when a new session started meanwhile: its key is the file.
            // With no enrolment left, Tor's state and cache go too (TOR-3).
            if self?.session == nil {
                directories?.removeAuth()
                if keys.enrolment == nil { directories?.removeTorData() }
            }
        }
    }
}

/// Away chat in Settings and at pairing, and the controller.
@MainActor
@Observable
public final class AwayModel {

    public let controller: AwayChatController
    private let keys: AwayKeyStore
    private let api: AwayEnrolApi
    private let server: @MainActor () -> String
    private let clock: AwayClock

    /// A turn on or off is on its way.
    public private(set) var busy = false
    /// An enrolment request is in flight: ``shownLine`` says so, not a bare spinner.
    public private(set) var enrolling = false
    /// The last thing Settings has to say (a refusal, "starting", the house's
    /// reason it can't work). Nil: nothing.
    public private(set) var line: String?

    /// ``line`` as Settings shows it now: "getting ready" with the house's
    /// countdown (core-0107), when it gave one.
    public var shownLine: String? {
        if enrolling { return AwayStrings.settingUpLink }
        return AwayStrings.withCountdown(line, secondsLeft: controller.secondsLeft)
    }
    /// The settings card's DAC2 line (``AwayStrings/futureProofLine``), or
    /// nil: nothing known yet. Only for a phone that has this house's keys.
    public var futureProofLine: String? {
        let at = server()
        _ = controller.pqTick; _ = pqTick; _ = keysTick
        guard keys.enrolment(for: at) != nil else { return nil }
        // A home check is waiting on the house's version: which line is true
        // isn't decided, so say nothing that could be wrong (IOS-FIXES-8).
        // A link already marked broken is stored fact, though: broken wins
        // (``AwayStrings/futureProofLine``), so the neutral line is only for
        // a link that isn't broken.
        let link = keys.pqLink(for: at)
        if awaitingVersion && !link.broken { return AwayStrings.checkingHouse }
        let read = keys.pinRead(for: at)
        if read == .unavailable { return nil }
        let pinned: Bool
        if case .pinned(let pin) = read { pinned = pin.speaks } else { pinned = false }
        return AwayStrings.futureProofLine(pinned: pinned, lastConnectionDAC2: link.lastDAC2, broken: link.broken,
                                           houseCheckFailed: link.houseCheckFailed)
    }
    /// Moves when the home check changes the pin's state.
    private var pqTick = 0
    /// The house's version (Capabilities `serverVersion`), asked at the home
    /// check. Nil: unknown. Set by the app once it has its shell.
    public var serverVersion: @MainActor () -> String? = { nil }
    /// A home check met a signed v1 document (or a downgrade) before the
    /// house's version was known: not decided, asked again once it arrives
    /// (``serverVersionArrived()``). An unknown version never picks the
    /// "used to have" path nor the "fine, no recheck" one.
    private var awaitingVersion = false
    /// The offer right after pairing is up.
    public private(set) var offerUp = false
    /// The house's last answer to `GET /api/away/status`.
    public private(set) var status: AwayStatus?
    /// Bumped when the keys come or go, so a view re-reads ``enrolled``.
    public private(set) var keysTick = 0
    /// The house enrolled keys that weren't this phone's (and was asked to
    /// drop them): Settings' button says "Try again".
    public private(set) var retryOffered = false
    /// The server whose signed status (or enrolment) proved, in this run of
    /// the app, that the house holds this phone's own keys. Until then each
    /// visit home asks again (R7-TOR-1 §4): an answer that couldn't be
    /// checked is never a pass.
    private var keysChecked: String?

    public init(keys: AwayKeyStore, api: AwayEnrolApi, transport: any AwayTransport, version: String,
                server: @MainActor @escaping () -> String, clock: AwayClock = .system,
                stopDelay: Double = AwayChatController.stopDelaySec, directories: AwayTorDirectories? = nil,
                readyRetry: Double = AwayChatController.readyRetrySec,
                readyWindow: Double = AwayChatController.readyWindowSec) {
        self.keys = keys
        self.api = api
        self.server = server
        self.clock = clock
        self.controller = AwayChatController(keys: keys, transport: transport, version: version, server: server,
                                             clock: clock, stopDelay: stopDelay, directories: directories,
                                             readyRetry: readyRetry, readyWindow: readyWindow)
        self.engineAvailable = transport.available
    }

    /// This build has a Tor engine.
    public let engineAvailable: Bool

    /// Set up for the active server.
    public var enrolled: Bool {
        _ = keysTick
        return keys.enrolment(for: server()) != nil
    }

    /// An unsigned status said this phone isn't enrolled there any more; the
    /// keys are kept (R7F-IOS-ID-1). Settings offers "Set up again".
    public var maybeLapsed: Bool {
        _ = keysTick
        return enrolled && keys.maybeLapsed(server())
    }

    /// The house said this phone isn't enrolled any more.
    public var lapsed: Bool {
        _ = keysTick
        return keys.lapsed(server())
    }

    private var atHome: Bool { controller.atHome }

    /// What a status read at home teaches the saved note (1.6.2, kept on
    /// disk: Android's `prefs.awayNotes`): off or not allowed is remembered; a
    /// house that says it is on forgets an off note, never the "not set up any
    /// more" one.
    private func rememberHouse(_ s: AwayStatus, at: String) {
        switch s.house {
        case "away_off":
            keys.setNote(AwayStrings.awayOff, server: at)
            // Every way the phone learns it (the link, a recheck at home, any
            // status read) ends here: the saved copy goes with the house's word.
            keys.houseAwayOff?(ServerCredentials.normalize(at))
        case "internet_off": keys.setNote(AwayStrings.internetOff, server: at)
        default:
            if let n = keys.note(at), n == AwayStrings.awayOff || n == AwayStrings.internetOff { keys.setNote(nil, server: at) }
        }
    }

    /// The saved note the chat says while the link is down (1.6.2): the
    /// house's last word that chat is turned off or doesn't allow this (read
    /// at home, or heard as its goodbye), or that this phone isn't set up
    /// there any more. Without it a conversation opened with nothing running
    /// said nothing about why. A connection that worked clears the goodbye's;
    /// the house's word from home isn't used while the link is up.
    public var savedNote: String? {
        _ = keysTick
        // The note is on disk, so it survives a relaunch; a connection that
        // worked has cleared it.
        if controller.phase != .ready, let note = controller.houseNote { return note }
        if lapsed { return AwayStrings.notSetUpAnyMore }
        if maybeLapsed { return AwayStrings.mayNotBeSetUp }
        return nil
    }

    private func keysMoved() {
        keysTick += 1
        controller.keysChanged()
    }

    /// The keys came or went from somewhere else (a server switch or forget,
    /// a device-key start-over).
    public func keysChanged() { keysMoved() }

    // MARK: the offer

    /// Why the offer is being made (core-0092).
    public enum OfferMoment: Sendable {
        /// A token was just accepted at home.
        case paired
        /// Someone claimed or confirmed their profile on this phone ("this is
        /// me", "this phone belongs to").
        case profileClaimed
    }

    /// Offer away chat, once for this moment: only while it isn't set up,
    /// at home, and only when the house says it is available
    /// (`GET /api/away/status` answers `house: on`; not `away_off` or
    /// `internet_off`), and only when this phone isn't enrolled there, by
    /// its own keys or the house's word (`enrolled`). "Not now" leaves the
    /// Settings switch as the way in; the next claim offers it again.
    public func offer(after moment: OfferMoment) async {
        let at = server()
        guard !enrolled, atHome, !offerUp, !ServerCredentials.isBlank(at) else { return }
        let s: AwayStatus
        do {
            s = try await api.status()
        } catch {
            // Not on the home network (`lan_only`), a guest phone, a house
            // from before away chat: no offer.
            return
        }
        guard ServerCredentials.normalize(server()) == ServerCredentials.normalize(at), atHome, !enrolled else { return }
        status = s
        rememberHouse(s, at: at)
        // Offered only to a phone the house doesn't already have enrolled:
        // a claim (or a second pairing) at a house where away chat is set
        // up never asks again.
        guard s.house == "on", !s.enrolled else { return }
        offerUp = true
    }

    /// A token was just accepted at home (``offer(after:)``).
    public func paired() async { await offer(after: .paired) }

    /// The person answered the offer. A Yes is **carried out and said**, never
    /// dropped: see ``carryOutOffer()``.
    public func offerAnswered(_ yes: Bool) {
        offerUp = false
        guard yes else { return }
        offerTask?.cancel()
        offerTask = Task { @MainActor [weak self] in await self?.carryOutOffer() }
    }

    /// Says something where the Yes was tapped (the shell raises a toast). The
    /// default says nothing, which only a model with no screen has.
    public var say: @MainActor (String) -> Void = { _ in }

    /// Whether the phone has what the enrolment needs: the connection up and
    /// the token held (the shell's ``ShellModel/connectionStatus`` is
    /// connected). Default true: a model with no shell has nothing to wait for.
    public var connectionReady: @MainActor () -> Bool = { true }

    /// How long a Yes waits between tries, and how many tries it makes
    /// (about three minutes at the defaults: a house that is still starting
    /// says `starting` for up to a minute or two).
    public var offerRetryEvery: Double = 5
    public var offerTries = 36

    private var offerTask: Task<Void, Never>?

    /// What a Yes does: wait for the connection and the token, set the house
    /// up, **try again by itself** when the house says `starting` (or is busy,
    /// or the device key is not registered yet) and say the result.
    ///
    /// This used to call ``turnOn()`` once and drop the answer into Settings'
    /// ``line``: a Yes tapped right after pairing, before the connection or
    /// the device key was ready (or while the house was starting), failed with
    /// nothing said anywhere the person was looking (owner's finding 4,
    /// 2026-12-28). Android toasts the result of a Yes and offers "Try again"
    /// for a house that is still starting; this retries by itself, which is
    /// what the owner asked for.
    ///
    /// Said, in order: "waiting" once if the connection is not ready; "getting
    /// ready, trying again" once if the house is starting; then exactly one
    /// result, "chat from away is on" or the reason. A refusal that waiting
    /// cannot change (not on the home network, away chat off, a guest phone)
    /// is said at once and not retried.
    public func carryOutOffer() async {
        let at = server()
        guard !ServerCredentials.isBlank(at) else { return }
        var toldWaiting = false
        var toldStarting = false
        var last: String?
        for _ in 0..<max(1, offerTries) {
            if Task.isCancelled { return }
            // Another house, or a house forgotten, meanwhile: not this Yes.
            guard ServerCredentials.normalize(server()) == ServerCredentials.normalize(at) else { return }
            if enrolled { say(AwayStrings.offerOn); return }
            if !connectionReady() {
                if !toldWaiting { toldWaiting = true; say(AwayStrings.offerWaitingForConnection) }
            } else if !busy {
                busy = true
                line = nil
                let ordersBefore = offOrders
                let done = await enrol(at: at)
                busy = false
                // Off was asked while this call was on its way: off wins. The
                // enrolment it just made is taken down, and nothing is said on.
                if offOrders != ordersBefore {
                    // In a task of its own: this one was cancelled by the off,
                    // and a cancelled task would cut the unenroll or the leave
                    // short, leaving the house holding the enrolment.
                    if enrolled { await Task { @MainActor [self] in await performTurnOff() }.value }
                    return
                }
                if done { say(AwayStrings.offerOn); return }
                last = line
                if let why = lastRefusal {
                    switch why {
                    case .starting:
                        if !toldStarting { toldStarting = true; say(AwayStrings.offerHouseStarting) }
                    case .houseBusy, .deviceKey, .trouble:
                        break
                    default:
                        // Waiting does not change this one: said now.
                        say(why.line)
                        return
                    }
                } else {
                    // Nothing was refused and nothing was kept (the keys were
                    // wiped mid-flight, or could not be stored): never silent.
                    // A server switch meanwhile stays quiet: not this Yes.
                    if ServerCredentials.normalize(server()) == ServerCredentials.normalize(at) {
                        say(line ?? AwayStrings.somethingWrong)
                    }
                    return
                }
            }
            do { try await clock.sleep(offerRetryEvery) } catch { return }
        }
        say(AwayStrings.offerGaveUp(last ?? AwayStrings.somethingWrong))
    }

    /// The last enrolment's refusal, for ``carryOutOffer()``.
    private var lastRefusal: AwayEnrolRefusal?

    // MARK: on and off

    /// Make the keys, enrol them, keep them. Home network only (the house
    /// answers `lan_only` otherwise, and that is said).
    public func turnOn() async {
        guard !busy else { return }
        let at = server()
        guard !ServerCredentials.isBlank(at) else { return }
        busy = true
        line = nil
        defer { busy = false }
        _ = await enrol(at: at)
    }

    /// "Set up again", after an unsigned "not enrolled" (R7F-IOS-ID-1): the
    /// person's choice, and new keys are enrolled.
    ///
    /// **The kept keys are replaced only by an enrolment that was answered**
    /// (``AwayKeyStore/keep(_:)`` replaces them and starts the pin over). They
    /// used to be wiped first: a house just started answers the status
    /// unsigned with `enrolled: true` (it signs nothing yet, and it is not
    /// "not enrolled") and the enrolment 503 `starting`, and the wipe then
    /// threw away keys and a pin the house still held
    /// (R8-DAC2-1). Refused or not reached, nothing is lost and Set up again
    /// is still there.
    public func setUpAgainHere() async {
        guard !busy else { return }
        let at = server()
        guard !ServerCredentials.isBlank(at), atHome else { return }
        busy = true
        line = nil
        defer { busy = false }
        _ = await enrol(at: at)
    }

    /// One enrolment at `at`, kept only once the house's signed answer has
    /// checked out (``AwayEnrolApi/enrollment(server:)``) and nothing wiped
    /// the keys while it was on its way. True when it was kept.
    private func enrol(at: String) async -> Bool {
        retryOffered = false
        lastRefusal = nil
        enrolling = true
        defer { enrolling = false }
        // Read BEFORE the request (R7-TOR-1 delta item 5): the token going,
        // a start-over or a server switch while it is on its way moves this,
        // and then nothing is kept.
        let wipes = keys.wipeCount
        do {
            let answer = try await api.enrollment(server: at)
            let enrolment = answer.enrolment
            // The person moved to another house meanwhile: nothing is kept
            // (the house's copy is replaced by the next enrolment there).
            if enrolment.server != ServerCredentials.normalize(server()) { return false }
            if keys.wipeCount != wipes {
                AwayLog.setUpOvertaken()
                return false
            }
            if !keys.keep(enrolment) {
                line = AwayStrings.somethingWrong
                return false
            }
            // The house's v2 document pins "speaks DAC2" and its commitment
            // (the keys are new, so any earlier pin went with the old ones).
            if let commitment = answer.pqCommitment { keys.pinSeen(commitment: commitment, server: enrolment.server) }
            // Ours, signed just now.
            keysChecked = enrolment.server
            // The answer's own state (B1): the first "starting" or
            // "publishing" window is said, here and in the chat away.
            keys.noteState(answer.state, server: at)
            let s = AwayStatus(house: "on", enrolled: true, state: answer.state, secondsLeft: answer.secondsLeft,
                               keys: .ours)
            controller.noteSecondsLeft(s.gettingReady ? s.secondsLeft : nil)
            status = s
            keysMoved()
            line = statusLine(s)
            return true
        } catch {
            lastRefusal = error
            line = error.line
            if case .notOurKeys = error { retryOffered = true }
            // A house still starting stored nothing: said plainly, and "Try
            // again" is offered for when it has finished.
            if error == .starting { retryOffered = true }
            if error == .awayOff || error == .internetOff {
                let off = AwayStatus(house: error == .awayOff ? "away_off" : "internet_off", enrolled: false, state: nil)
                status = off
                rememberHouse(off, at: server())
            }
            return false
        }
    }

    /// Off for this phone. At home: the house's DELETE revokes the keys, and
    /// they are wiped here whatever the house answered (the private halves
    /// are what make them work; without them the house's copy opens
    /// nothing). Away: `away.leave` (``AwayChatController/leave()``).
    public func turnOff() async {
        // An explicit off ends a Yes still trying again (a Yes waits up to
        // about three minutes): it must never turn chat back on afterwards.
        // Before the busy check, so it holds even while a try is in flight.
        offerTask?.cancel()
        // Counted even when the model is busy: an enrolment already in flight
        // for a Yes sees it when its call returns and takes itself down
        // (``carryOutOffer()``), so the person's off is never dropped.
        offOrders += 1
        await performTurnOff()
    }

    /// How many times the person has turned chat off; a Yes compares it
    /// before and after its enrol call.
    private var offOrders = 0

    private func performTurnOff() async {
        guard !busy else { return }
        busy = true
        line = nil
        defer { busy = false }
        let at = server()
        if !atHome, keys.enrolment(for: at) != nil {
            // Away (§4.7): the house is asked over the Noise channel, and the
            // keys go only once it has removed this phone. Refused or not
            // reached, nothing happened: the keys stay, and that is said.
            switch await controller.leave() {
            case .left:
                if !keys.wipe(server: at) { line = AwayStrings.keysNotRemoved }
                keys.clearRecheck()
                keysMoved()
            case .kept:
                line = AwayStrings.leaveKept
            }
            return
        }
        do {
            try await api.unenroll()
        } catch {
            line = error == .lanOnly ? AwayStrings.homeNetworkOnly : nil
        }
        if !keys.wipe(server: at) { line = AwayStrings.keysNotRemoved }
        keysMoved()
    }

    /// The forget-this-server parting: off at the house while the token still
    /// works, then the keys go (the store's forget signal wipes them too).
    /// The DELETE goes only to `forgotten`, the server captured when the
    /// person asked, never to one switched to meanwhile.
    public func parting(_ forgotten: String) async {
        guard keys.enrolment(for: forgotten) != nil else { return }
        try? await api.unenroll(onlyTo: forgotten, timeout: Self.partingTimeout)
        keys.wipe(server: forgotten)
        keysMoved()
    }

    /// "Forget the token": the keys for `server` go **first**, at once, so
    /// nothing of away chat is left on the phone while the house is asked;
    /// then the house is told, briefly (`timeout`), and only `server`. The
    /// house answering late or not at all changes nothing here.
    public func forgetKeysThenPart(_ server: String, timeout: Double = AwayModel.quickPartingTimeout) async {
        let held = keys.enrolment(for: server) != nil
        if !keys.wipe(server: server) { line = AwayStrings.keysNotRemoved }
        keysMoved()
        guard held else { return }
        try? await api.unenroll(onlyTo: server, timeout: timeout)
    }

    /// How long the forget-the-server parting waits for the house.
    public static let partingTimeout: Double = 20
    /// How long "forget the token" waits for the house, the keys already gone.
    public static let quickPartingTimeout: Double = 5

    // MARK: the house's word

    /// The phone is home: when a connect met silence since, Settings is
    /// open, or the house's signed status hasn't yet shown, in this run of
    /// the app, that it holds this phone's own keys, ask the house (§8 item 8,
    /// R7-TOR-1 §4). Not enrolled any more: the keys go, and Settings says so
    /// and offers it again. Enrolled with keys that aren't this phone's,
    /// signed by the house: they are dropped at the house and away chat is
    /// set up again. Enrolled but not signed, or not checking out: not
    /// checked, asked again next time, and never set up again on that alone.
    public func checkAtHome(force: Bool = false) async {
        let at = server()
        guard atHome, !ServerCredentials.isBlank(at) else { return }
        let mine = keys.enrolment(for: at)
        let unchecked = mine != nil && keysChecked != ServerCredentials.normalize(at)
        guard force || keys.needsRecheck(at) || unchecked else { return }
        do {
            // A pin that can't be read is unknown, never "none": no status
            // check runs on it (a v1 document would pass an unpinned house).
            // Asked again next time.
            let held: AwayPqPin?
            switch keys.pinRead(for: at) {
            case .unpinned: held = nil
            case .pinned(let pin): held = pin
            case .unavailable: return
            }
            let s = try await api.status(mine: mine, pin: held)
            guard ServerCredentials.normalize(server()) == ServerCredentials.normalize(at) else { return }
            status = s
            rememberHouse(s, at: at)
            if let commitment = s.pqCommitment, let refused = keys.pinSeen(commitment: commitment, server: at) {
                AwayLog.statusNotChecked(refused.rawValue)
            }
            // A pinned house that now answers v1 or with another commitment
            // is broken; a verified v2 document on a broken one clears it.
            // From a house that is 1.6.0 or later, a signed v1 document means
            // its own start-up DAC2 check failed (it signs v2 only once that
            // passes): the card says so. Below 1.6.0 or with no known version
            // the older wording stays.
            let version = serverVersion()
            let versionKnown = !(version ?? "").trimmingCharacters(in: .whitespaces).isEmpty
            let selfCheckFailed = AwayHouseVersion.atLeast160(version)
            // Which wording a v1 document or a downgrade gets depends on the
            // house's version. Unknown (the capabilities haven't loaded yet):
            // not decided, nothing marked, asked again when it arrives.
            let undecided = !versionKnown && (s.signedV1 || s.pqRefusal == .downgrade)
            awaitingVersion = undecided
            if let refusal = s.pqRefusal, !(undecided && refusal == .downgrade) {
                keys.markPinBroken(server: at, cause: refusal == .downgrade
                                   ? .homeV1Document(houseCheckFailed: selfCheckFailed) : .homeCommitmentChanged)
            } else if s.pqCommitment != nil {
                keys.clearPinBroken(server: at)
            } else if s.signedV1, selfCheckFailed {
                keys.markHouseCheckFailed(server: at)
            }
            pqTick += 1
            if undecided { keys.markRecheck(at) } else { keys.clearRecheck() }
            if s.enrolled {
                keys.noteState(s.state, server: at)
                keys.clearMaybeLapsed()
            }
            controller.noteSecondsLeft(s.enrolled && s.gettingReady ? s.secondsLeft : nil)
            // The house said away chat is off: any "getting ready" kept from
            // before is stale (nothing is publishing), so the chat away
            // doesn't claim it again.
            if s.house != "on" { keys.clearGettingReady(server: at) }
            if !s.enrolled && keys.enrolment(for: at) != nil {
                // Unsigned: the house signs nothing for an unenrolled phone,
                // so this answer can't be believed enough to destroy the
                // keys (R7F-IOS-ID-1). Noted and said; the person's "Set up
                // again" or "Turn off" decides.
                keys.markMaybeLapsed(at)
                keysMoved()
            }
            line = statusLine(s)
            switch s.keys {
            case .ours:
                keysChecked = ServerCredentials.normalize(at)
            case .notOurs:
                guard mine != nil, keys.enrolment(for: at) == mine else { return }
                await setUpAgain(at: at)
            case .notChecked:
                // Never a pass, whatever an earlier answer proved: asked
                // again at the next visit home.
                keysChecked = nil
            case .none:
                break
            }
        } catch {
            // Not answered: asked again next time.
        }
    }

    /// The house's version has loaded: a home check that couldn't choose a
    /// line without it is run again now.
    public func serverVersionArrived() async {
        guard awaitingVersion, atHome else { return }
        await checkAtHome(force: true)
    }

    /// The house's signed status holds keys this phone didn't make (an
    /// impostor's, R7-TOR-1 §4): drop them at the house, wipe this phone's
    /// (the house no longer holds them), and enrol again.
    private func setUpAgain(at: String) async {
        guard !busy else { return }
        busy = true
        defer { busy = false }
        AwayLog.statusNotOurs()
        keysChecked = nil
        do {
            // Only to `at`, the house whose status said so, like every other
            // parting: never to a server switched to meanwhile.
            try await api.unenroll(onlyTo: at, timeout: Self.partingTimeout)
        } catch {
            // Asked again at the next visit home: the keys stay until the
            // house has dropped the impostor's.
            return
        }
        // The keys are made again at once: what waits unsent stays.
        keys.wipe(server: at, keepMessages: true)
        keysMoved()
        guard ServerCredentials.normalize(server()) == ServerCredentials.normalize(at), atHome else { return }
        if await enrol(at: at) { line = AwayStrings.setUpAgainForPhone }
    }

    /// What Settings runs while it is on screen: the house's word now, and
    /// again every `every` seconds while the onion is getting ready, so the
    /// line follows it to ready (as Android's card).
    public func followStatus(every: Double = 10) async {
        await checkAtHome(force: true)
        while !Task.isCancelled, atHome, status?.gettingReady == true {
            do { try await clock.sleep(every) } catch { return }
            guard !Task.isCancelled else { return }
            await checkAtHome(force: true)
        }
    }

    private func statusLine(_ s: AwayStatus) -> String? {
        switch s.house {
        case "away_off": return AwayStrings.awayOff
        case "internet_off": return AwayStrings.internetOff
        default:
            // A pinned house that now answers like an old one, or with
            // another commitment, is said by ``futureProofLine`` (no way
            // around it), not here.
            if !s.enrolled {
                if maybeLapsed { return AwayStrings.mayNotBeSetUp }
                return lapsed ? AwayStrings.notSetUpAnyMore : nil
            }
            // Anything but `ready` is "getting ready" (B1): `starting`,
            // `publishing` and any state a later house adds.
            return s.gettingReady ? AwayStrings.gettingReady : (engineAvailable ? nil : AwayStrings.engineMissing)
        }
    }

    /// The active server changed or was forgotten.
    public func serverChanged() {
        offerTask?.cancel()
        line = nil
        status = nil
        offerUp = false
        retryOffered = false
        keysChecked = nil
        awaitingVersion = false
        keysMoved()
    }
}
