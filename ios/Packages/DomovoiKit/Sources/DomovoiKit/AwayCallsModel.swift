import Foundation
import Observation
import Synchronization

// ===========================================================================
// Calls from away (1.6.0, C2/C3): the engine. A phone away from home calls a
// room from the open app (`call.start`), or answers a room's ring while the
// app runs (`call.listen`: the iPhone has no ring-only link, C2b is
// Android's; its opt-in "Ring this phone when I'm away" switch is here as
// ``AwayCallsModel/ringWhenAway``, OFF by default: off, nothing HOLDS the
// Tor link up for ringing); either way `call.media` sets up the direct link
// (``DirectCallMedia``), `call.result` says how it went, and the audio runs
// on ``AwayCallSession`` until a hang-up or the house's `ended`.
//
// The contract is `docs/API_REFERENCE.md` §3.13d "Calls from away",
// `domovoi/calls_away.py` and `domovoi/calls_away_media.py`.
//
// Rules this file keeps, each with a test (`AwayCallsModelTests`):
// * **Shown only through the gate** (``AwayCallGate``): `call.listen`'s
//   `"audio": true`, the signed status's `"calls": 1`, and this build
//   carrying the audio. Nothing listens or calls otherwise.
// * **Never answers by itself**: `call.answer` goes only from ``answer()``.
// * **Every `ERR`'s `detail` is shown as written** (``AwayCallStrings/line(_:)``).
// * **"Future-proof" only when the house said so** (`connected`'s
//   `future_proof`); no label otherwise.
// * **Nothing goes up before the link is open**, and the microphone is the
//   call's only while it runs.
// ===========================================================================

/// The away link's call requests: ``AwayChatClient`` in the app, a script in
/// the tests.
public protocol AwayCallSignalling: AnyObject, Sendable {
    /// Send `request` and read its answer: the `RESP`, then the `EVENT`s that
    /// follow it (`call.listen`, `call.media`). Throws the house's
    /// ``AwayErr`` for an `ERR`, or ``AwayClosed`` when the link ends.
    func callRequest(_ request: AwayRequest) async throws -> AsyncThrowingStream<AwayAnswer, Error>
}

extension AwayChatClient: AwayCallSignalling {}

/// A 20 ms clock for the call's audio, off the main actor.
public protocol AwayCallTicker: AnyObject, Sendable {
    func start(everyMs: Int, _ body: @escaping @Sendable () -> Void)
    func stop()
}

/// The real one: a `DispatchSourceTimer` on a queue of its own.
public final class DispatchAwayCallTicker: AwayCallTicker, @unchecked Sendable {
    private let lock = NSLock()
    private var timer: DispatchSourceTimer?
    private let queue = DispatchQueue(label: "domovoi.awaycall.tick", qos: .userInteractive)

    public init() {}

    public func start(everyMs: Int, _ body: @escaping @Sendable () -> Void) {
        let made = DispatchSource.makeTimerSource(flags: .strict, queue: queue)
        made.schedule(deadline: .now() + .milliseconds(everyMs), repeating: .milliseconds(everyMs),
                      leeway: .milliseconds(2))
        made.setEventHandler(handler: body)
        let old = lock.withLock { () -> DispatchSourceTimer? in
            let was = timer
            timer = made
            return was
        }
        old?.cancel()
        made.resume()
    }

    public func stop() {
        lock.withLock { () -> DispatchSourceTimer? in
            let was = timer
            timer = nil
            return was
        }?.cancel()
    }
}

/// What shows the call outside the app: the system's call screen (CallKit,
/// shared with C1's ``CallsRinger``) in the app, a recording in the tests.
@MainActor
public protocol AwayCallsRinger: AnyObject {
    /// Show an incoming ring. False when the system wouldn't, and the app's
    /// own screen rings instead.
    func ring(_ ring: CallsRing, id: UUID) async -> Bool
    /// The ring is over without being answered here.
    func ringStopped(id: UUID, reason: CallsRingStop)
    /// A call this phone is placing (to `label`).
    func outgoing(id: UUID, label: String)
    /// The call is live (the room is in it).
    func callConnected(id: UUID)
    /// The call is over.
    func callEnded(id: UUID)
    func missed(_ ring: CallsRing)
}

/// A room this phone can call from away: remembered from the last time the
/// house was in reach (`GET /api/rooms`), since nothing lists rooms over the
/// away link.
public struct AwayCallRoom: Equatable, Sendable, Codable, Identifiable {
    public let roomID: String
    public let label: String
    public var id: String { roomID }

    public init(roomID: String, label: String) {
        self.roomID = roomID
        self.label = label
    }
}

/// What away calling remembers per server: the rooms, and the signed
/// status's `"calls"` (read at home; the house can't be asked from away).
public protocol AwayCallMemory: AnyObject, Sendable {
    func rooms(for server: String) -> [AwayCallRoom]
    func setRooms(_ rooms: [AwayCallRoom], for server: String)
    func calls(for server: String) -> Int
    func setCalls(_ calls: Int, for server: String)
    /// The STUN list (`host:port`) the house last let this phone use: from
    /// `call.listen`'s answer when it carries one, else from the last
    /// `call.media` answer that said `"outside_lookups": true`; empty after
    /// either said false (``AwayCallStun``).
    func stun(for server: String) -> [String]
    func setStun(_ stun: [String], for server: String)
    /// "Ring this phone when I'm away" (the owner's opt-in, per server, off
    /// until turned on).
    func ringWhenAway(for server: String) -> Bool
    func setRingWhenAway(_ on: Bool, for server: String)
    func forget(server: String)
    /// Whether the rooms were ever read for `server` (an empty list the house
    /// sent is "learned": no room can take a call).
    func roomsLearned(for server: String) -> Bool
}

extension AwayCallMemory {
    public func roomsLearned(for server: String) -> Bool { !rooms(for: server).isEmpty }
}

/// `UserDefaults`, under keys naming the normalised server. Room names and a
/// flag, nothing secret.
public final class DefaultsAwayCallMemory: AwayCallMemory, @unchecked Sendable {
    private let defaults: UserDefaults

    public init(defaults: UserDefaults = .standard) { self.defaults = defaults }

    private func key(_ what: String, _ server: String) -> String {
        "awaycalls.\(what).\(ServerCredentials.normalize(server))"
    }

    public func rooms(for server: String) -> [AwayCallRoom] {
        guard let data = defaults.data(forKey: key("rooms", server)) else { return [] }
        return (try? JSONDecoder().decode([AwayCallRoom].self, from: data)) ?? []
    }

    public func setRooms(_ rooms: [AwayCallRoom], for server: String) {
        defaults.set(try? JSONEncoder().encode(rooms), forKey: key("rooms", server))
    }

    public func roomsLearned(for server: String) -> Bool { defaults.data(forKey: key("rooms", server)) != nil }

    public func calls(for server: String) -> Int { defaults.integer(forKey: key("calls", server)) }

    public func setCalls(_ calls: Int, for server: String) {
        defaults.set(calls == 1 ? 1 : 0, forKey: key("calls", server))
    }

    public func stun(for server: String) -> [String] { defaults.stringArray(forKey: key("stun", server)) ?? [] }

    public func setStun(_ stun: [String], for server: String) { defaults.set(stun, forKey: key("stun", server)) }

    public func ringWhenAway(for server: String) -> Bool { defaults.bool(forKey: key("ringaway", server)) }

    public func setRingWhenAway(_ on: Bool, for server: String) { defaults.set(on, forKey: key("ringaway", server)) }

    public func forget(server: String) {
        defaults.removeObject(forKey: key("ringaway", server))
        defaults.removeObject(forKey: key("rooms", server))
        defaults.removeObject(forKey: key("calls", server))
        defaults.removeObject(forKey: key("stun", server))
    }
}

/// In memory (the tests).
public final class InMemoryAwayCallMemory: AwayCallMemory, @unchecked Sendable {
    private let lock = NSLock()
    private var rooms: [String: [AwayCallRoom]] = [:]
    private var calls: [String: Int] = [:]
    private var stuns: [String: [String]] = [:]
    private var ringAway: [String: Bool] = [:]

    public init() {}

    public func ringWhenAway(for server: String) -> Bool { lock.withLock { ringAway[server] ?? false } }
    public func setRingWhenAway(_ on: Bool, for server: String) { lock.withLock { ringAway[server] = on } }

    public func stun(for server: String) -> [String] { lock.withLock { stuns[server] ?? [] } }
    public func setStun(_ list: [String], for server: String) { lock.withLock { stuns[server] = list } }

    public func rooms(for server: String) -> [AwayCallRoom] { lock.withLock { rooms[server] ?? [] } }
    public func setRooms(_ list: [AwayCallRoom], for server: String) { lock.withLock { rooms[server] = list } }
    public func roomsLearned(for server: String) -> Bool { lock.withLock { rooms[server] != nil } }
    public func calls(for server: String) -> Int { lock.withLock { calls[server] ?? 0 } }
    public func setCalls(_ n: Int, for server: String) { lock.withLock { calls[server] = n } }
    public func forget(server: String) {
        lock.withLock {
            rooms[server] = nil
            calls[server] = nil
            stuns[server] = nil
            ringAway[server] = nil
        }
    }
}

/// Where away calling's pieces come from: the app's, or a test's fakes.
public struct AwayCallsDeps {
    /// Whether this build carries a call's audio (``AwayCallGate``).
    public var carriesAudio: Bool
    /// A fresh direct link for one call (``DirectCallNative/make()``).
    public var makeMedia: @Sendable () -> (any DirectCallMedia)?
    public var makeTicker: @Sendable () -> any AwayCallTicker
    public var memory: any AwayCallMemory
    public var server: @MainActor () -> String
    public var roomMode: @Sendable () -> Bool
    public var audio: any DropInAudio
    public var session: PlayerAudioSessionControl
    public var permission: any DropInMicPermission
    public var arbiter: PlayerMicOwnership
    /// Speaker (true) or earpiece.
    public var speaker: @MainActor (Bool) -> Void
    /// A call on the phone network (or another app's) is under way.
    public var busyElsewhere: @MainActor () -> Bool
    public var sleep: @Sendable (Int64) async throws -> Void
    /// Milliseconds, for the audio's clocks.
    public var nowMs: @Sendable () -> Double
    public var random: @Sendable (Int) -> Data
    public var clientID: @Sendable () -> String

    public init(
        carriesAudio: Bool = AwayCallGate.phoneCarriesAudio,
        makeMedia: @Sendable @escaping () -> (any DirectCallMedia)? = { DirectCallNative.make() },
        makeTicker: @Sendable @escaping () -> any AwayCallTicker = { DispatchAwayCallTicker() },
        memory: any AwayCallMemory,
        server: @MainActor @escaping () -> String,
        roomMode: @Sendable @escaping () -> Bool = { HouseholdLock.shared.roomModeActive },
        audio: any DropInAudio,
        session: PlayerAudioSessionControl,
        permission: any DropInMicPermission,
        arbiter: PlayerMicOwnership = PlayerMicArbiter.shared,
        speaker: @MainActor @escaping (Bool) -> Void = { _ in },
        busyElsewhere: @MainActor @escaping () -> Bool = { false },
        sleep: @Sendable @escaping (Int64) async throws -> Void = { try await Task.sleep(for: .milliseconds($0)) },
        nowMs: @Sendable @escaping () -> Double = { Date().timeIntervalSince1970 * 1000 },
        random: @Sendable @escaping (Int) -> Data = { n in
            var bytes = [UInt8](repeating: 0, count: n)
            for i in bytes.indices { bytes[i] = UInt8.random(in: 0...255) }
            return Data(bytes)
        },
        clientID: @Sendable @escaping () -> String = { AwayRequest.newClientID() }
    ) {
        self.carriesAudio = carriesAudio
        self.makeMedia = makeMedia
        self.makeTicker = makeTicker
        self.memory = memory
        self.server = server
        self.roomMode = roomMode
        self.audio = audio
        self.session = session
        self.permission = permission
        self.arbiter = arbiter
        self.speaker = speaker
        self.busyElsewhere = busyElsewhere
        self.sleep = sleep
        self.nowMs = nowMs
        self.random = random
        self.clientID = clientID
    }
}

/// One call from away on this phone.
public struct AwayCall: Equatable, Sendable {
    public enum Phase: Equatable, Sendable {
        /// A room's ring, not answered yet.
        case ringing
        /// `call.start` or `call.answer` on its way.
        case starting
        /// `call.media` and the direct link.
        case connecting
        /// An ask-first room is being asked.
        case roomRinging
        /// The room is in the call.
        case live
        case ended(String)
    }

    public let id: UUID
    public let label: String
    public let roomID: String?
    public let incoming: Bool
    public internal(set) var callID: String?
    public internal(set) var phase: Phase
    /// The house said the key mixing covered this call (`connected`).
    public internal(set) var futureProof = false
    /// The link says the psk was mixed into its keys.
    public internal(set) var linkPQ = false
    /// The system call screen didn't take the ring: the app's own rings.
    public internal(set) var ringsInApp = false
    /// The room was in the call at some point (``AwayCall/Phase/live``), so an
    /// end is "Call ended", not "didn't go through".
    public internal(set) var wasLive = false
    /// Once the call is over: what happened, what to try, and the action
    /// offered (``CallNotices``). Nil while it runs.
    public internal(set) var endNotice: CallNotice?

    public var isOver: Bool { if case .ended = phase { return true } else { return false } }

    /// "Future-proof", or nil: never a negative label.
    public var futureProofLabel: String? {
        futureProof && linkPQ && !isOver ? AwayCallStrings.futureProof : nil
    }
}

/// The audio clock's tick count, from the ticker's queue.
final class AwayCallTickCount: @unchecked Sendable {
    private let lock = NSLock()
    private var n = 0
    func next() -> Int { lock.withLock { n += 1; return n } }
}

/// The microphone's 30 ms frames cut into Opus's 20 ms ones, from the
/// capture thread.
final class AwayCallMicPipe: Sendable {
    private let state = Mutex<(cutter: AwayCallFrameCutter, session: AwayCallSession?)>((AwayCallFrameCutter(), nil))

    func attach(_ session: AwayCallSession?) {
        state.withLock {
            $0.cutter.reset()
            $0.session = session
        }
    }

    func take(_ chunk: Data) {
        let (frames, session) = state.withLock { s -> ([Data], AwayCallSession?) in
            guard s.session != nil else { return ([], nil) }
            return (s.cutter.take(chunk), s.session)
        }
        for frame in frames { session?.pushPCM(frame) }
    }

    func receive(_ message: Data) {
        state.withLock { $0.session }?.receive(message)
    }
}

@MainActor
@Observable
public final class AwayCallsModel {

    /// `call.listen`'s `"audio"`: nil before an answer (or with no listen).
    public private(set) var listenAudio: Bool?
    public private(set) var call: AwayCall?
    public private(set) var muted = false
    public private(set) var speakerOn = true
    public private(set) var elapsedSec = 0
    /// The rooms this phone can call (remembered from home).
    public private(set) var rooms: [AwayCallRoom] = []
    /// "Ring this phone when I'm away" for the active server: OFF until the
    /// person turns it on (Android's C2b switch, the same words). Off, this
    /// phone never HOLDS the Tor away link up to wait for a ring: it listens
    /// only on a link something else is already holding (the away chat on
    /// screen, a call under way). On, the link is held while the app is on
    /// screen away from home (iOS lets nothing run once it is in the
    /// background but a call).
    public private(set) var ringWhenAway = false
    /// A person chose "Send a message" on a call that failed: the shell opens
    /// away chat and calls ``messageOpened()``.
    public private(set) var messageRequested = false

    private let deps: AwayCallsDeps
    @ObservationIgnored private weak var ringer: (any AwayCallsRinger)?

    // What the app said.
    @ObservationIgnored private var away = false
    @ObservationIgnored private var active = true
    @ObservationIgnored private var link: (any AwayCallSignalling)?

    // The listen.
    @ObservationIgnored private var listenTask: Task<Void, Never>?
    /// The wait before listening again: a task of its own, so a stop or a
    /// newer listen cancels it, and it holds the model only weakly.
    @ObservationIgnored private var relistenTask: Task<Void, Never>?
    @ObservationIgnored private var listenToken = 0
    @ObservationIgnored private var listenReplaced = false
    @ObservationIgnored var ringTimeoutSec = AwayCallsModel.defaultRingTimeoutSec
    static let defaultRingTimeoutSec = 30

    // A call.
    @ObservationIgnored private var callToken = 0
    @ObservationIgnored private var media: (any DirectCallMedia)?
    @ObservationIgnored private var mediaTask: Task<Void, Never>?
    @ObservationIgnored private var linkTask: Task<Void, Never>?
    @ObservationIgnored private var session: AwayCallSession?
    @ObservationIgnored private var ticker: (any AwayCallTicker)?
    @ObservationIgnored private let pipe = AwayCallMicPipe()
    @ObservationIgnored private var lease: PlayerMicLease?
    @ObservationIgnored private var audioRunning = false
    @ObservationIgnored private var deadline: Task<Void, Never>?
    @ObservationIgnored private var clock: Task<Void, Never>?

    /// How long a call may take to go live before this phone gives up: the
    /// house's 45 s for the media, and a little.
    public static let connectWithinMs: Int64 = 60_000
    /// How long after a failed `call.result` this phone waits for the
    /// house's `ended` before ending the call itself.
    public static let resultGraceMs: Int64 = 5_000
    /// A listen that dropped is opened again after this.
    public static let relistenMs: Int64 = 5_000
    /// A refusal that rests on the house's state is looked at again after
    /// this (Android's `SLOW_RETRY_MS`).
    public static let slowRelistenMs: Int64 = 600_000
    /// How long after the house says a newer listen of this phone took over
    /// (`listen_ended`) before this one looks again (Android's 300 s).
    public static let replacedRelistenMs: Int64 = 300_000

    public init(deps: AwayCallsDeps, ringer: (any AwayCallsRinger)? = nil) {
        self.deps = deps
        self.ringer = ringer
        rooms = deps.memory.rooms(for: deps.server())
        ringWhenAway = deps.memory.ringWhenAway(for: deps.server())
    }

    public func attach(ringer: any AwayCallsRinger) { self.ringer = ringer }

    // MARK: - the gate

    /// The signed status's `"calls"` for the active server, as remembered.
    public var statusCalls: Int { deps.memory.calls(for: deps.server()) }

    /// Whether the house's away link should run for calls: this build
    /// carries the audio, the phone is away and on screen, and the house's
    /// signed status said it carries calls. The app passes this to
    /// ``AwayChatController/callsWanted``.
    public var wantsLink: Bool { listens && ringWhenAway }

    /// Whether the phone listens (`call.listen`) on an away link that exists:
    /// the same gate as ``wantsLink`` without the switch, so the Call buttons
    /// and a ring work on the chat's link while that is open.
    var listens: Bool {
        deps.carriesAudio && away && active && statusCalls == 1 && !deps.roomMode()
    }

    /// Turn "Ring this phone when I'm away" on or off for the active server.
    /// On is refused (false) where away calling can't show at all.
    @discardableResult
    public func setRingWhenAway(_ on: Bool) -> Bool {
        if on && !(deps.carriesAudio && statusCalls == 1) { return false }
        deps.memory.setRingWhenAway(on, for: deps.server())
        ringWhenAway = on
        update(away: away, active: active)
        return true
    }

    /// Whether the switch is worth showing: this build carries the audio and
    /// the house's signed status said it carries calls.
    public var offersRingWhenAway: Bool { deps.carriesAudio && statusCalls == 1 }

    /// A call is under way past its ring: the away link must stay up, in the
    /// background too (``AwayChatController/callInProgress``).
    public var holdsLink: Bool {
        guard let c = call, !c.isOver else { return false }
        return c.phase != .ringing
    }

    /// Whether to offer calling (the Call buttons): ``AwayCallGate``.
    public var canCall: Bool {
        listens && AwayCallGate.shown(listenAudio: listenAudio, statusCalls: statusCalls,
                                        phoneCarriesAudio: deps.carriesAudio)
    }

    /// Why calling isn't on offer right now, or nil when it is
    /// (``AwayCallUnavailable``). The Call buttons show this beside them,
    /// disabled, instead of vanishing.
    public var unavailable: AwayCallUnavailable? {
        AwayCallUnavailable.evaluate(
            carriesAudio: deps.carriesAudio, roomMode: deps.roomMode(), away: away, active: active,
            statusCalls: statusCalls, ringWhenAway: ringWhenAway, hasLink: link != nil, listenAudio: listenAudio)
    }

    /// What this phone knows about reaching the house, said by the app from
    /// away chat's link (``AwayReach/init(_:listenAnswered:)``).
    public private(set) var reach: AwayReach = .unknown

    /// How many times the noted reach was thrown away (a house switch, a new
    /// link). Away chat watches it and says its live phase again: whichever of
    /// the two came first, the phase is always re-applied after a reset.
    public private(set) var reachResets = 0

    private func resetReach() {
        reach = .unknown
        reachResets += 1
    }

    public func noteReach(_ reach: AwayReach) {
        if self.reach != reach { self.reach = reach }
    }

    /// What the Call button goes by, the same on every screen: only away
    /// chat's link (which this model can't see) can say "can't reach", and it
    /// does that through ``noteReach(_:)`` while its screen is up. Everything
    /// else the model knows itself: the house answered the calls listen on a
    /// link that is up, so it is reachable whatever screen is showing.
    var effectiveReach: AwayReach {
        // A listen that dropped (Android's `StreamEnd.Dropped`) or away chat
        // saying so: can't reach, said before any dial.
        if reach == .unreachable || listenDropped { return .unreachable }
        // Away chat is connecting right now (only while its screen is up).
        if reach == .checking { return .checking }
        if link != nil, listenAudio != nil { return .reachable }
        return reach
    }

    /// The listen's connection ended or failed and no answer has come since
    /// (it is tried again): the house can't be reached until one does.
    private var listenDropped = false
    /// The house's own sentence for refusing the listen, shown as the Call
    /// button's reason until a listen answers.
    private var listenRefusal: String?

    /// Whether this phone has a working internet connection to place a call
    /// over (the OS network path is satisfied). True until the app says
    /// otherwise. Without it the Call buttons are hidden and the card says so
    /// (``AwayCallStrings/needsInternet``); nothing about the HOUSE hides
    /// them, a tap says that (``whyNotCall``).
    public private(set) var internetUp = true

    /// The app's word on the phone's own internet (``PhoneInternetWatch``).
    public func noteInternet(_ up: Bool) {
        if internetUp != up { internetUp = up }
    }

    /// Whether to show the Call button: calls are on at the house, as this
    /// phone last heard (the signed status's `"calls"`), in a build that
    /// carries them, and this phone has internet. (`.satisfied` on iPhone is not
    /// Android's VALIDATED check: Wi-Fi with no WAN, or a captive portal, still
    /// shows Call. Kept on purpose.) Then a tap says why it
    /// can't call, if the house can't take it.
    public var showsCallButton: Bool { deps.carriesAudio && statusCalls == 1 && internetUp }

    /// The "Call a room" card has nothing to offer because this phone has no
    /// internet: it shows one muted line instead of rooms and buttons. Only
    /// where Call buttons would otherwise have shown (calls on at the house,
    /// a build with audio, rooms to call), as Android does; anything else
    /// keeps the card and its own explanation.
    public var callsNeedInternet: Bool { !internetUp && showsCallButtonIgnoringInternet && !rooms.isEmpty }

    private var showsCallButtonIgnoringInternet: Bool { deps.carriesAudio && statusCalls == 1 }

    /// This phone is in a call, or something else on it is (``dial``'s own
    /// guards).
    public var busyNow: Bool { (call.map { !$0.isOver } ?? false) || deps.busyElsewhere() }

    /// Whether the rooms a phone away can call were ever read from the house
    /// (an empty list the house sent counts).
    public var roomsLearned: Bool { deps.memory.roomsLearned(for: deps.server()) }

    /// Why the Call button can't call right now, or nil when a tap on a room
    /// WILL dial: every guard of ``dial(_:)`` (``canCall``, a call already
    /// on, a call elsewhere on the phone) is covered, so a tap either dials
    /// or says why (``callBlocker(unavailable:reach:busy:rooms:)``).
    public var whyNotCall: String? {
        callBlocker(unavailable: unavailable, reach: effectiveReach, busy: busyNow, refused: listenRefusal,
                    rooms: roomsLearned ? rooms.count : nil)
    }

    /// What this phone knows about reaching the house from the chat link's
    /// phase: whether the calls listen answered, and whether one is expected.
    public func awayReach(_ phase: AwayChatController.Phase) -> AwayReach {
        AwayReach(phase, listenAnswered: listenAudio != nil, expectsListen: deps.carriesAudio && statusCalls == 1)
    }

    /// "Send a message" on a failed call: the call screen goes and the shell
    /// is asked to open away chat.
    public func requestMessage() {
        guard let c = call, c.isOver else { return }
        call = nil
        messageRequested = true
    }

    /// The shell has opened away chat for ``messageRequested``.
    public func messageOpened() { messageRequested = false }

    // MARK: - the app's word

    /// Away or home, on screen or not.
    public func update(away: Bool, active: Bool) {
        let wasListening = listens
        self.away = away
        self.active = active
        // Coming back to listening (away again, or the app in front again)
        // is a fresh start: an earlier "replaced" was about then.
        if !wasListening && listens { listenReplaced = false }
        if !listens {
            stopListening()
            if let c = call, c.phase == .ringing { endCall(c, CallsStrings.connectionLost, stop: .failed) }
        }
        relisten()
    }

    /// The away link came or went (``AwayChatController/link``).
    public func linkChanged(_ link: (any AwayCallSignalling)?) {
        guard self.link !== link else { return }
        self.link = link
        // A new link is a new connection: the old phase's verdict is stale.
        resetReach()
        stopListening()
        listenReplaced = false
        relisten()
    }

    /// The house's signed status at home (``AwayStatus/calls``, only from one
    /// this phone verified), remembered for when it is away.
    public func noteStatus(_ status: AwayStatus?) {
        guard let status, status.keys == .ours else { return }
        deps.memory.setCalls(status.calls, for: deps.server())
    }

    /// The house's rooms, read at home, remembered for away.
    public func noteRooms(_ doc: HouseRoomsDoc?) {
        guard let doc else { return }
        let list = doc.rooms.compactMap { r -> AwayCallRoom? in
            let id = r.roomID.trimmingCharacters(in: .whitespacesAndNewlines)
            guard AwayRequest.isRoomID(id) else { return nil }
            let name = r.name.trimmingCharacters(in: .whitespacesAndNewlines)
            return AwayCallRoom(roomID: id, label: name.isEmpty ? id : name)
        }
        deps.memory.setRooms(list, for: deps.server())
        rooms = list
    }

    public func serverChanged() {
        if let c = call, !c.isOver { hangUp() }
        // What away chat said about the OLD house (can't reach, still
        // reaching) isn't true of this one; it says again when its phase moves.
        resetReach()
        listenAudio = nil
        listenReplaced = false
        ringTimeoutSec = Self.defaultRingTimeoutSec
        rooms = deps.memory.rooms(for: deps.server())
        ringWhenAway = deps.memory.ringWhenAway(for: deps.server())
        stopListening()
        relisten()
    }

    public func forget(server: String) {
        deps.memory.forget(server: server)
        if ServerCredentials.normalize(server) == ServerCredentials.normalize(deps.server()) { rooms = [] }
    }

    /// Room mode started: a call ends, and nothing listens.
    public func roomModeChanged() {
        if deps.roomMode(), let c = call, !c.isOver { hangUp() }
        update(away: away, active: active)
    }

    // MARK: - the listen

    private func relisten() {
        guard listens, listenTask == nil, !listenReplaced, let link else { return }
        listenToken += 1
        relistenTask?.cancel()
        relistenTask = nil
        let mine = listenToken
        listenTask = Task { @MainActor [weak self] in
            // The stream ended or failed in transit with NO answer from the
            // house (Android's `StreamEnd.Dropped`). An ERR is the house
            // answering, never this.
            var dropped = false
            var replaced = false
            var wait = Self.relistenMs
            do {
                let answers = try await link.callRequest(.callListen)
                for try await answer in answers {
                    guard let self, mine == self.listenToken else { return }
                    switch answer {
                    case .resp(let body):
                        let parsed = AwayCallListenAnswer.parse(body)
                        self.listenAudio = parsed?.audio ?? false
                        self.listenDropped = false
                        self.listenRefusal = nil
                        if let t = parsed?.ringTimeoutSec, (5...120).contains(t) { self.ringTimeoutSec = t }
                        // The house's STUN list, before any call: the next
                        // call's candidates carry the phone's own internet
                        // address without waiting for call.media's list.
                        if let parsed, let stun = AwayCallStun.afterListen(parsed) {
                            self.deps.memory.setStun(stun, for: self.deps.server())
                        }
                    case .event(let body):
                        guard let event = AwayCallListenEvent.parse(body) else { continue }
                        if case .listenEnded(let reason) = event {
                            // Not a fight: look again later. Android waits 300 s
                            // for "replaced" and backs off normally otherwise.
                            replaced = true
                            if reason == "replaced" { wait = Self.replacedRelistenMs }
                            self.listenReplaced = true
                            // The house answered; an earlier drop isn't true now.
                            self.listenDropped = false
                        }
                        self.listenSaid(event)
                    }
                }
                dropped = true
            } catch let err as AwayErr {
                // An older house (`bad_request`), or calls switched off: no
                // away calling until something changes.
                guard let self, mine == self.listenToken else { return }
                self.listenAudio = false
                // The house answered with a refusal: reachable, and its own
                // sentence (its `detail`, else the wire table's words) is the
                // reason. `bad_request` is an older house: the no-audio words.
                self.listenRefusal = err.code == "bad_request" ? nil : AwayCallStrings.line(err)
                // Nothing the house says latches calling off for good: every
                // ERR is looked at again (Android's slow retry for the rest).
                wait = Self.relistenWait(for: err)
            } catch {
                guard self != nil else { return }
                dropped = true
            }
            guard let self, mine == self.listenToken else { return }
            self.listenTask = nil
            // The stream ended or failed with no answer from the house about
            // calls and not because a newer listen replaced it: it dropped.
            // What it said before is no longer true.
            if dropped && !replaced {
                self.listenDropped = true
                self.listenAudio = nil
                // A refusal from before is replaced by "can't reach".
                self.listenRefusal = nil
            }
            if let c = self.call, c.phase == .ringing { self.endCall(c, CallsStrings.connectionLost, stop: .failed) }
            // Wait in a task of its own that holds the model weakly: this
            // one ends now (a stop can cancel the wait, and a discarded model
            // isn't kept alive by it).
            let sleep = self.deps.sleep
            self.relistenTask = Task { @MainActor [weak self] in
                do { try await sleep(wait) } catch { return }
                guard let self, mine == self.listenToken else { return }
                self.relistenTask = nil
                // The wait is the house's say-so that the ear may be tried
                // again; a newer listen that still holds it replaces this one
                // once more, and the wait starts over.
                self.listenReplaced = false
                self.relisten()
            }
        }
    }

    private func stopListening() {
        listenToken += 1
        listenTask?.cancel()
        listenTask = nil
        relistenTask?.cancel()
        relistenTask = nil
        listenAudio = nil
        listenDropped = false
        listenRefusal = nil
    }

    /// How long to wait before listening again after the house refused the
    /// listen (Android's `AwayCalls.after`): `unavailable` and `rate` after
    /// its `retry_after`, 5 s to 1 h, or 30 s with none (its backoff's third
    /// step) rather than every 5 s; any other refusal (an older house, a
    /// state that rests on the house) after 10 minutes, as Android does.
    static func relistenWait(for err: AwayErr) -> Int64 {
        guard err.code == "unavailable" || err.code == "rate" else { return slowRelistenMs }
        guard let after = err.retryAfter else { return 30_000 }
        return min(max(Int64(after) * 1000, 5_000), 3_600_000)
    }

    private func listenSaid(_ event: AwayCallListenEvent) {
        switch event {
        case .ring(let ring):
            incoming(ring)
        case .ringCancel(let callID, let reason):
            guard let c = call, c.callID == callID, c.incoming, c.phase == .ringing || c.phase == .starting else { return }
            switch reason {
            case "answered_elsewhere":
                endCall(c, CallsStrings.answeredElsewhere, stop: .answeredElsewhere)
            case "timeout":
                endCall(c, CallsStrings.stoppedRinging, stop: .unanswered)
                ringer?.missed(CallsRing(callID: callID, from: CallsCaller(kind: "room", roomID: c.roomID, label: c.label)))
            default:
                endCall(c, CallsStrings.callEnded, stop: .callerEnded)
                ringer?.missed(CallsRing(callID: callID, from: CallsCaller(kind: "room", roomID: c.roomID, label: c.label)))
            }
        case .listenEnded:
            // A newer listen of this phone (home or away) holds the house's
            // ear; this one doesn't fight it. What the house last answered
            // stays as it was (Android leaves its header alone here too).
            break
        }
    }

    // MARK: - a room's ring

    private func incoming(_ ring: CallsRing) {
        let link = self.link
        func declineBusy() {
            Task { _ = try? await Self.resp(link, .callDecline(callID: ring.callID, busy: true)) }
        }
        if let c = call, !c.isOver {
            if c.callID != ring.callID { declineBusy() }
            return
        }
        guard canCall, !deps.busyElsewhere() else { return declineBusy() }
        let id = UUID()
        callToken += 1
        call = AwayCall(id: id, label: ring.from.label, roomID: ring.from.roomID, incoming: true,
                        callID: ring.callID, phase: .ringing)
        let ms = Int64(ringTimeoutSec + 5) * 1000
        armDeadline(ms, id: id) { model, c in
            guard c.phase == .ringing else { return }
            model.endCall(c, CallsStrings.stoppedRinging, stop: .unanswered)
            model.ringer?.missed(ring)
        }
        Task { @MainActor [weak self] in
            guard let self, let ringer = self.ringer else {
                self?.showInApp(id)
                return
            }
            if !(await ringer.ring(ring, id: id)) { self.showInApp(id) }
        }
    }

    private func showInApp(_ id: UUID) {
        guard var c = call, c.id == id else { return }
        c.ringsInApp = true
        call = c
    }

    /// A person pressed Answer. The ONLY way `call.answer` is ever sent.
    public func answer() async {
        guard var c = call, c.incoming, c.phase == .ringing, let callID = c.callID else { return }
        c.phase = .starting
        call = c
        let token = callToken
        guard await deps.permission.request() else {
            guard let now = current(token) else { return }
            let link = self.link
            Task { _ = try? await Self.resp(link, .callDecline(callID: callID, busy: false)) }
            return endCall(now, CallsStrings.micRefused, stop: .declinedHere)
        }
        guard current(token) != nil else { return }
        do {
            _ = try await Self.resp(link, .callAnswer(callID: callID))
        } catch {
            guard let now = current(token) else { return }
            let code = (error as? AwayErr)?.code
            return endCall(now, notice: Self.notice(error), stop: code == "already_answered" ? .answeredElsewhere : .failed)
        }
        guard current(token) != nil else { return }
        armDeadline(Self.connectWithinMs, id: c.id) { model, c in
            guard c.phase != .live else { return }
            model.giveUp(c)
        }
        await connectMedia(callID: callID, token: token)
    }

    /// A person pressed Decline: the house is told, and the ring ends here at
    /// once.
    public func decline() {
        guard let c = call, c.incoming, c.phase == .ringing || c.phase == .starting else { return }
        if let id = c.callID {
            let link = self.link
            Task { _ = try? await Self.resp(link, .callDecline(callID: id, busy: false)) }
        }
        endCall(c, CallsStrings.ended, stop: .declinedHere)
    }

    // MARK: - calling a room

    /// Call `room` from the open app. Only while ``canCall``.
    public func dial(_ room: AwayCallRoom) async {
        guard canCall, call == nil || call!.isOver, !deps.busyElsewhere() else { return }
        let id = UUID()
        callToken += 1
        let token = callToken
        call = AwayCall(id: id, label: room.label, roomID: room.roomID, incoming: false, callID: nil, phase: .starting)
        ringer?.outgoing(id: id, label: room.label)
        guard await deps.permission.request() else {
            guard let now = current(token) else { return }
            return endCall(now, CallsStrings.micRefused, stop: .declinedHere)
        }
        guard current(token) != nil else { return }
        armDeadline(Self.connectWithinMs, id: id) { model, c in
            guard c.phase != .live else { return }
            model.giveUp(c)
        }
        let callID: String
        do {
            let resp = try await Self.resp(link, .callStart(roomID: room.roomID, clientID: deps.clientID()))
            guard let said = resp["call_id"] as? String, AwayKeyCodec.unbase64url(said, size: 32) != nil else {
                throw AwayWireError("a start's answer without its call id")
            }
            callID = said
        } catch {
            guard let now = current(token) else { return }
            return endCall(now, notice: Self.notice(error), stop: .failed)
        }
        guard var now = current(token) else {
            // Hung up while it started: the house forgets it.
            let link = self.link
            Task { _ = try? await Self.resp(link, .callHangup(callID: callID)) }
            return
        }
        now.callID = callID
        call = now
        await connectMedia(callID: callID, token: token)
    }

    // MARK: - the media

    private func connectMedia(callID: String, token: Int) async {
        guard var c = current(token) else { return }
        c.phase = .connecting
        call = c
        guard let media = deps.makeMedia(), let raw = AwayKeyCodec.unbase64url(callID, size: 32) else {
            return failBeforeMedia(c, callID: callID)
        }
        self.media = media
        let offer: DirectCallOffer
        do {
            offer = try await media.prepare(knownStun: deps.memory.stun(for: deps.server()))
        } catch {
            guard let now = current(token) else { return }
            return failBeforeMedia(now, callID: callID, reason: (error as? DirectCallLinkFailed)?.reason ?? "failed")
        }
        guard current(token) != nil else { return }
        let pq = deps.random(32)
        let request = AwayCallMedia(callID: callID, pub: AwayKeyCodec.base64url(offer.pub),
                                    tokenHalf: AwayKeyCodec.base64url(offer.tokenHalf),
                                    pqHalf: AwayKeyCodec.base64url(pq), candidates: offer.candidates)
        let link = self.link
        mediaTask = Task { @MainActor [weak self] in
            do {
                guard let link else { throw AwayClosed.lost }
                let answers = try await link.callRequest(.callMedia(request))
                for try await answer in answers {
                    guard let self, self.current(token) != nil else { return }
                    switch answer {
                    case .resp(let body):
                        guard let house = AwayCallMediaAnswer.parse(body) else { throw AwayWireError("call.media's answer made no sense") }
                        self.openLink(house, callID: callID, raw: raw, pq: pq, token: token)
                    case .event(let body):
                        guard let event = AwayCallMediaEvent.parse(body) else { continue }
                        self.mediaSaid(event, token: token)
                    }
                }
                guard let self, let now = self.current(token) else { return }
                self.endCall(now, CallsStrings.connectionLost, stop: .failed)
            } catch {
                guard let self, let now = self.current(token) else { return }
                self.endCall(now, notice: Self.notice(error), stop: .failed)
            }
        }
    }

    /// The link couldn't even start: the house is told the call is off.
    private func failBeforeMedia(_ c: AwayCall, callID: String, reason: String = "failed") {
        let link = self.link
        Task { _ = try? await Self.resp(link, .callHangup(callID: callID)) }
        endCall(c, notice: CallNotices.forReason(reason, messagePath: true), stop: .failed)
    }

    private func openLink(_ house: AwayCallMediaAnswer, callID: String, raw: Data, pq: Data, token: Int) {
        guard let c = current(token) else { return }
        // Kept for the next call's candidates: only a list the house let the
        // phone use ("outside_lookups": true). The fallback for a house whose
        // listen carries no list.
        deps.memory.setStun(AwayCallStun.afterMedia(house), for: deps.server())
        guard let media,
              let psk = AwayCallKeys.psk(callID: raw, phonePQHalf: pq,
                                         housePQHalf: AwayKeyCodec.unbase64url(house.pqHalf, size: 32) ?? Data()),
              let attempt = AwayCallKeys.attemptID(callID: raw),
              let housePub = AwayKeyCodec.unbase64url(house.pub, size: 32),
              let houseToken = AwayKeyCodec.unbase64url(house.tokenHalf, size: 32)
        else { return hangUpWith(c, notice: CallNotices.forReason("failed", messagePath: true)) }
        let params = DirectCallLinkParams(attemptID: attempt, psk: psk, housePub: housePub, houseTokenHalf: houseToken,
                                          houseCandidates: house.candidates, stun: house.stun,
                                          outsideLookups: house.outsideLookups, step: house.step,
                                          goDelayMs: house.goDelayMs)
        let pipe = self.pipe
        let link = self.link
        linkTask = Task { @MainActor [weak self] in
            let result: AwayCallResult
            var pq = false
            do {
                let opened = try await media.open(params) { event in
                    if case .message(let data) = event { pipe.receive(data) }
                }
                pq = opened.pq
                result = .connected(step: AwayCallResult.steps.contains(opened.step) ? opened.step : house.step)
            } catch {
                result = .failed(reason: (error as? DirectCallLinkFailed)?.reason ?? "failed")
            }
            guard let self, self.current(token) != nil else {
                // The call ended while the link opened.
                media.close()
                return
            }
            Task { _ = try? await Self.resp(link, .callResult(callID: callID, result: result)) }
            switch result {
            case .connected:
                if var now = self.current(token) {
                    now.linkPQ = pq
                    self.call = now
                }
                self.startAudio(media, token: token)
            case .failed(let reason):
                // The house ends the call with its `ended`; if it says
                // nothing, this phone ends it.
                let sleep = self.deps.sleep
                do { try await sleep(Self.resultGraceMs) } catch { return }
                guard let now = self.current(token) else { return }
                self.endCall(now, notice: CallNotices.forReason(reason, messagePath: true), stop: .failed)
            }
        }
    }

    private func mediaSaid(_ event: AwayCallMediaEvent, token: Int) {
        guard var c = current(token) else { return }
        switch event {
        case .connected(let futureProof):
            c.futureProof = futureProof
            call = c
        case .roomRinging:
            guard c.phase != .live else { return }
            c.phase = .roomRinging
            call = c
        case .open:
            guard c.phase != .live else { return }
            c.phase = .live
            c.wasLive = true
            call = c
            deadline?.cancel()
            startClock()
            ringer?.callConnected(id: c.id)
        case .ended(let reason):
            // With no reason before the room was in the call it never
            // connected: "The call didn't go through" (#334).
            let notice = reason == "ended" && !c.wasLive
                ? CallNotices.houseEndedBeforeLive()
                : CallNotices.forReason(reason, messagePath: true)
            endCall(c, notice: notice, stop: .callerEnded)
        }
    }

    // MARK: - the audio

    private func startAudio(_ media: any DirectCallMedia, token: Int) {
        guard let c = current(token) else { return }
        do {
            lease = try deps.arbiter.acquireOrThrow(.dropIn)
        } catch {
            return hangUpWith(c, (error as? PlayerMicRefused)?.note ?? DropInStrings.micInUse)
        }
        let codec: any DirectCallCodec
        do {
            codec = try media.makeCodec()
        } catch {
            return hangUpWith(c, notice: CallNotices.forReason("failed", messagePath: true))
        }
        guard deps.session.activate(.recording) else { return hangUpWith(c, CallsStrings.couldntOpen) }
        let session = AwayCallSession(
            codec: codec,
            send: { [media] in media.send($0) },
            now: deps.nowMs,
            onEnd: { [weak self] reason in
                Task { @MainActor in self?.sessionEnded(reason, token: token) }
            })
        self.session = session
        pipe.attach(session)
        let pipe = self.pipe
        do {
            try deps.audio.start { frame in pipe.take(frame) }
        } catch {
            return hangUpWith(c, (error as? DropInAudioFailed)?.note ?? DropInStrings.micInUse)
        }
        audioRunning = true
        deps.audio.setMuted(muted)
        deps.speaker(speakerOn)
        let audio = deps.audio
        let ticker = deps.makeTicker()
        self.ticker = ticker
        let ticks = AwayCallTickCount()
        ticker.start(everyMs: AwayCallTiming.frameMs) {
            if let pcm = session.tick() { audio.play(pcm) }
            let n = ticks.next()
            if n % 25 == 0 { session.housekeeping() }
            if n % 100 == 0 { session.sendReport() }
        }
    }

    /// The session ended the call itself (`link_lost`, `damaged`, the far
    /// end's `bye`).
    private func sessionEnded(_ reason: String, token: Int) {
        guard let c = current(token) else { return }
        if let id = c.callID {
            let link = self.link
            Task { _ = try? await Self.resp(link, .callHangup(callID: id)) }
        }
        endCall(c, notice: CallNotices.forReason(reason, messagePath: true), stop: .failed)
    }

    // MARK: - in the call

    public func setMuted(_ on: Bool) {
        muted = on
        if audioRunning { deps.audio.setMuted(on) }
    }

    public func setSpeaker(_ on: Bool) {
        speakerOn = on
        if audioRunning { deps.speaker(on) }
    }

    /// Hang up (or decline a ring).
    public func hangUp() {
        guard let c = call, !c.isOver else { return }
        if c.incoming, c.phase == .ringing { return decline() }
        hangUpWith(c, CallsStrings.ended)
    }

    private func hangUpWith(_ c: AwayCall, _ sentence: String) {
        hangUpWith(c, notice: CallNotice(words: sentence))
    }

    private func hangUpWith(_ c: AwayCall, notice: CallNotice) {
        session?.end("ended", tellFar: true)
        if let id = c.callID {
            let link = self.link
            Task { _ = try? await Self.resp(link, .callHangup(callID: id)) }
        }
        endCall(c, notice: notice, stop: .declinedHere)
    }

    /// Not live in time.
    private func giveUp(_ c: AwayCall) {
        hangUpWith(c, notice: CallNotices.forReason("timeout", messagePath: true))
    }

    /// Leave the ended call's sentence behind.
    public func dismiss() {
        guard let c = call, c.isOver else { return }
        call = nil
    }

    // MARK: - helpers

    /// The call, if `token` is still the call's and it isn't over.
    private func current(_ token: Int) -> AwayCall? {
        guard token == callToken, let c = call, !c.isOver else { return nil }
        return c
    }

    private func armDeadline(_ ms: Int64, id: UUID, _ body: @escaping @MainActor (AwayCallsModel, AwayCall) -> Void) {
        deadline?.cancel()
        let sleep = deps.sleep
        deadline = Task { @MainActor [weak self] in
            do { try await sleep(ms) } catch { return }
            guard let self, !Task.isCancelled, let c = self.call, c.id == id, !c.isOver else { return }
            body(self, c)
        }
    }

    private func startClock() {
        clock?.cancel()
        elapsedSec = 0
        let sleep = deps.sleep
        clock = Task { @MainActor [weak self] in
            while !Task.isCancelled {
                do { try await sleep(1000) } catch { return }
                guard let self, self.call?.phase == .live else { return }
                self.elapsedSec += 1
            }
        }
    }

    /// A request answered by one `RESP`: its body.
    static func resp(_ link: (any AwayCallSignalling)?, _ request: AwayRequest) async throws -> [String: Any] {
        guard let link else { throw AwayClosed.lost }
        for try await answer in try await link.callRequest(request) {
            if case .resp(let body) = answer { return (try? AwayWire.houseObject(body)) ?? [:] }
        }
        throw AwayClosed.lost
    }

    /// What a failed request says, with what to try: an `ERR`'s `detail` as
    /// written (no try line, the house said it), the link closing, or a
    /// request that failed some other way.
    static func notice(_ error: any Error) -> CallNotice {
        switch error {
        case let err as AwayErr:
            let words = AwayCallStrings.line(err)
            switch err.code {
            case "room_offline": return CallNotice(words: words, action: .sendMessage)
            // The house's own refusal, in its words: still "no way home".
            case "no_direct_path": return CallNotice(words: words, reason: "no_direct_path")
            default: return CallNotice(words: words)
            }
        case is AwayClosed: return CallNotices.linkClosed(messagePath: true)
        default: return CallNotices.forReason("failed", messagePath: true)
        }
    }

    private func endCall(_ c: AwayCall, _ sentence: String, stop: CallsRingStop) {
        endCall(c, notice: CallNotice(words: sentence), stop: stop)
    }

    /// Everything a call held goes, and the ringer is told once.
    private func endCall(_ c: AwayCall, notice: CallNotice, stop: CallsRingStop) {
        callToken += 1
        deadline?.cancel(); deadline = nil
        clock?.cancel(); clock = nil
        mediaTask?.cancel(); mediaTask = nil
        linkTask?.cancel(); linkTask = nil
        ticker?.stop(); ticker = nil
        session?.end("ended", tellFar: true)
        session = nil
        pipe.attach(nil)
        media?.close()
        media = nil
        if audioRunning {
            audioRunning = false
            deps.audio.stop()
            deps.session.setCategory(.music)
        }
        lease?.release()
        lease = nil
        muted = false
        speakerOn = true
        var ended = c
        ended.phase = .ended(notice.words)
        ended.endNotice = notice
        call = ended
        let wasRinging = c.incoming && (c.phase == .ringing || c.phase == .starting)
        if wasRinging { ringer?.ringStopped(id: c.id, reason: stop) } else { ringer?.callEnded(id: c.id) }
    }
}

/// What the in-call screen says.
public extension AwayCallStrings {
    static let call = "Call"
    static let callARoom = "Call a room"
    static let needsInternet = "Calls need an internet connection."
    static let speaker = "Speaker"
    static let noRoomsYet = "Open the app at home once, and your rooms show here to call."
    static func calling(_ room: String) -> String { "Calling \(room)…" }
    static func asking(_ room: String) -> String { "Asking \(room)…" }
    static func callRoom(_ room: String) -> String { "Call \(room)" }

    /// The in-call screen's line for `call`.
    static func phaseLine(_ call: AwayCall) -> String {
        switch call.phase {
        case .ringing: return CallsStrings.incoming(call.label)
        case .starting, .connecting: return call.incoming ? CallsStrings.connectingCall : calling(call.label)
        case .roomRinging: return asking(call.label)
        case .live: return CallsStrings.live(call.label)
        case .ended(let sentence): return sentence
        }
    }
}
