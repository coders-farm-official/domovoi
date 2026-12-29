import CryptoKit
import Foundation
import Observation
import Synchronization

// ===========================================================================
// Calls (1.6.0, phase C1): this iPhone rung at home.
//
// The ringing line (`WS /v1/calls/listen` on the core), the incoming call
// and its answer, and the answering phone's audio socket
// (`WS /v1/calls/{call_id}/audio`, then the `/v1/dropin` PCM wire through the
// drop-in audio layer). The contract is `docs/API_REFERENCE.md` §3.13d and
// `domovoi/calls.py`.
//
// What this iPhone does NOT do, by the owner's decisions (core-0229/0230):
// no push server, ever, so it rings only while the app is open or was used a
// few minutes ago (the app's background time), plus the system's call screen
// (CallKit) while it runs; and no ringing while away (C2b is Android's).
//
// Rules this file keeps, each with a test (`CallsModelTests`):
// * **Never answers by itself.** `answer` goes only from ``answer()``, which
//   only a person's tap (the app's sheet or the system call screen) calls.
// * **The identity gate before any token.** The line is opened only after
//   the house proved the identity this phone pinned (no token goes with that
//   probe), with an upgrade the client minted (token and device key, or no
//   socket at all).
// * **A "no" ends the ring at once**, here as well as at the house.
// * **The pinned fingerprint is what is signed**, never one an answer says.
// * **A failed proof is never retried blindly**: five in ten minutes lock
//   the phone out (`4401 too_many_tries`), which is said plainly.
// ===========================================================================

/// What shows the incoming call: the system's call screen (CallKit) in the
/// app, a recording in the tests.
@MainActor
public protocol CallsRinger: AnyObject {
    /// Show `ring`. False when the system wouldn't, and the app's own screen
    /// shows it instead.
    func ring(_ ring: CallsRing, id: UUID) async -> Bool
    /// The ring is over without being answered here.
    func ringStopped(id: UUID, reason: CallsRingStop)
    /// The answered call is live.
    func callConnected(id: UUID)
    /// The answered call is over.
    func callEnded(id: UUID)
    /// A call nobody answered: a notification.
    func missed(_ ring: CallsRing)
}

public enum CallsRingStop: Equatable, Sendable {
    case answeredElsewhere
    case callerEnded
    case unanswered
    case declinedHere
    case failed
}

/// The ringing line's state, for Settings.
public enum CallsLineState: Equatable, Sendable {
    /// "Ring this phone at home" is off on this phone (no registered ring key).
    case off
    /// Down for now; it comes back by itself when what the sentence names
    /// changes.
    case notNow(String)
    case connecting
    case listening
    /// Refused; not tried again until something changes (a new ring key, a
    /// new server, the app coming back), or until a lockout's ten minutes.
    case stopped(String)

    public var sentence: String? {
        switch self {
        case .off: return nil
        case .notNow(let s), .stopped(let s): return s
        case .connecting: return CallsStrings.connecting
        case .listening: return CallsStrings.listening
        }
    }
}

/// One call on this phone.
public struct CallsCall: Equatable, Sendable {
    public enum Phase: Equatable, Sendable {
        case ringing
        /// A person pressed Answer: the microphone is being asked for and
        /// `answer` sent.
        case answering
        /// The house said this phone won; the audio socket is opening.
        case connecting
        case live
        case ended(String)
    }

    public let ring: CallsRing
    public let id: UUID
    public internal(set) var phase: Phase
    /// The system call screen didn't take it: the app's own sheet rings.
    public internal(set) var ringsInApp = false

    public var isOver: Bool { if case .ended = phase { return true } else { return false } }
}

/// Where the ring key, the identity and the sockets come from: the app's
/// container and hardware, or a test's fakes.
public struct CallsDeps {
    public var client: DomovoiClient
    public var vault: CallsRingKeyVault
    /// The fingerprint this phone pinned for the server, once the server
    /// proved it (the identity gate's verdict), else nil.
    public var pinnedFingerprint: @Sendable (ServerURL) async -> String?
    public var roomMode: @Sendable () -> Bool
    public var transport: any DropInSocketTransport
    public var audio: any DropInAudio
    public var session: PlayerAudioSessionControl
    public var permission: any DropInMicPermission
    public var arbiter: PlayerMicOwnership
    /// A call on the phone network (or another app's) is under way.
    public var busyElsewhere: @MainActor () -> Bool
    public var sleep: @Sendable (Int64) async throws -> Void

    public init(
        client: DomovoiClient,
        vault: CallsRingKeyVault,
        pinnedFingerprint: @Sendable @escaping (ServerURL) async -> String?,
        roomMode: @Sendable @escaping () -> Bool = { HouseholdLock.shared.roomModeActive },
        transport: any DropInSocketTransport,
        audio: any DropInAudio,
        session: PlayerAudioSessionControl,
        permission: any DropInMicPermission,
        arbiter: PlayerMicOwnership = PlayerMicArbiter.shared,
        busyElsewhere: @MainActor @escaping () -> Bool = { false },
        sleep: @Sendable @escaping (Int64) async throws -> Void = { try await Task.sleep(for: .milliseconds($0)) }
    ) {
        self.client = client
        self.vault = vault
        self.pinnedFingerprint = pinnedFingerprint
        self.roomMode = roomMode
        self.transport = transport
        self.audio = audio
        self.session = session
        self.permission = permission
        self.arbiter = arbiter
        self.busyElsewhere = busyElsewhere
        self.sleep = sleep
    }

    /// The identity gate's verdict, and the pin it was checked against: the
    /// fingerprint only when the server proved the key this phone pinned.
    public static func pinnedFingerprint(gate: IdentityGate, pins: any IdentityGate.PinStore)
        -> @Sendable (ServerURL) async -> String? {
        { base in
            guard let verdict = try? await gate.verdict(for: base),
                  case .verified(let proved, _) = verdict,
                  let pin = pins.pinFor(IdentityGate.pinKey(base)),
                  pin.fingerprint == proved
            else { return nil }
            return pin.fingerprint
        }
    }
}

/// The room id the core's address is read under. `phone-info` is static
/// config (the room id is only echoed back), so any well-formed id serves.
let callsInfoRoom = "calls"

/// `ws(s)://<core host>:<core port><path>`, as the drop-in's address is
/// built (``dropInSocketURL(house:info:room:phoneID:)``).
public func callsSocketURL(house: String, info: DropInPhoneInfo, path: String) -> String? {
    guard let base = ServerURL.parse(house) else { return nil }
    let scheme = base.isHttps ? "wss" : "ws"
    let host = info.domovoiHost?.trimmingCharacters(in: .whitespacesAndNewlines)
    let target = (host?.isEmpty == false ? host! : base.host)
    let authority = target.contains(":") ? "[\(target)]" : target
    return "\(scheme)://\(authority):\(info.domovoiPort ?? 6370)\(path)"
}

@MainActor
@Observable
public final class CallsModel {

    public private(set) var line: CallsLineState = .off
    public private(set) var call: CallsCall?
    public private(set) var muted = false
    public private(set) var elapsedSec = 0
    /// What the room said of its own Mute during a live call (`peer_mic`),
    /// or nil. The call stays up; the screen shows this line under its title.
    public private(set) var peerMicNote: String?
    /// Turning ringing on or off is under way.
    public private(set) var settingUp = false
    /// The last setup refusal, as a sentence.
    public private(set) var setupLine: String?
    /// The person's own choices (`GET /api/calls/me`), and its refusal.
    public private(set) var mine: CallsMine?
    public private(set) var mineLine: String?

    /// Whether "Ring this phone at home" is on for the active server.
    public var ringsHere: Bool { deps.vault.key(for: deps.client.baseURL)?.registered == true }

    private let deps: CallsDeps
    @ObservationIgnored private weak var ringer: (any CallsRinger)?

    // The line.
    private let lineOut = DropInOutbound()
    @ObservationIgnored private var lineAttempt = 0
    @ObservationIgnored private var lineProof: LineProof?
    @ObservationIgnored private var lineRefused = false
    @ObservationIgnored private var retryTask: Task<Void, Never>?
    @ObservationIgnored private var pingTask: Task<Void, Never>?
    @ObservationIgnored private var retryStep = 0
    @ObservationIgnored private var ringTimeoutSec = 30
    @ObservationIgnored private var coreInfo: (server: String, info: DropInPhoneInfo)?
    /// When the last automatic re-registration ran (``CallsDeps/sleep``'s
    /// clock isn't a clock, so a count per line is the limit instead).
    @ObservationIgnored private var reRegistered = false

    // Whether the app wants a line now.
    @ObservationIgnored private var appRunning = true

    // A call's audio.
    private let audioOut = CallsAudioOutbound()
    @ObservationIgnored private var audioAttempt = 0
    @ObservationIgnored private var lease: PlayerMicLease?
    @ObservationIgnored private var clock: Task<Void, Never>?
    @ObservationIgnored private var deadline: Task<Void, Never>?

    private struct LineProof {
        let server: String
        let deviceID: String
        let fingerprint: String
        let key: Curve25519.Signing.PrivateKey
        var proved = false
    }

    public init(deps: CallsDeps, ringer: (any CallsRinger)?) {
        self.deps = deps
        self.ringer = ringer
        line = ringsHere ? .notNow(CallsStrings.connecting) : .off
    }

    public func attach(ringer: any CallsRinger) { self.ringer = ringer }

    // MARK: - the app's life

    /// The app is open (or came back): open the line if it may.
    public func appBecameActive() {
        appRunning = true
        if case .stopped(let s) = line, s == CallsStrings.lockedOut { return }
        retryStep = 0
        Task { await connect() }
    }

    /// The app's background time ran out: the line goes (a live call keeps
    /// its audio, which the `audio` background mode carries).
    public func appStoppedRunning() {
        appRunning = false
        // A ring this line carried can't be answered once it is gone.
        if let c = call, c.phase == .ringing || c.phase == .answering {
            endCall(c, CallsStrings.connectionLost, stop: .failed)
        }
        closeLine(.notNow(CallsStrings.appClosed))
    }

    public func roomModeChanged(active: Bool) {
        if active {
            if call != nil, !(call?.isOver ?? true) { hangUp() }
            closeLine(.notNow(CallsStrings.roomMode))
        } else {
            Task { await connect() }
        }
    }

    /// Another server, a forgotten one, a new token: start the line over.
    public func serverChanged() {
        closeLine(ringsHere ? .notNow(CallsStrings.connecting) : .off)
        coreInfo = nil
        mine = nil
        mineLine = nil
        reRegistered = false
        Task { await connect() }
    }

    public func networkChanged() {
        switch line {
        case .listening, .connecting, .off: return
        case .stopped(let s) where s != CallsStrings.homeOnly: return
        default:
            retryStep = 0
            Task { await connect() }
        }
    }

    /// The server is forgotten: its ring key goes with it.
    public func forget(server: String) {
        deps.vault.set(nil, for: server)
        if ServerCredentials.normalize(server) == ServerCredentials.normalize(deps.client.baseURL) {
            closeLine(.off)
        }
    }

    // MARK: - turning it on and off

    /// "Ring this phone at home" on: a fresh Ed25519 key, registered with the
    /// house only after it proved the identity this phone pinned, and the
    /// answer's fingerprint checked against that pin.
    public func turnOn() async {
        guard !settingUp else { return }
        settingUp = true
        setupLine = nil
        defer { settingUp = false }
        let server = deps.client.baseURL
        guard let base = ServerURL.parse(server) else { return }
        guard !deps.roomMode() else { setupLine = CallsStrings.roomMode; return }
        guard let pinned = await deps.pinnedFingerprint(base) else {
            setupLine = CallsStrings.notProven
            return
        }
        guard deps.client.baseURL == server else { return }
        let fresh = CallsRingKey.make()
        guard let pub = fresh.publicKey,
              let body = try? JSONSerialization.data(withJSONObject: ["pub": pub])
        else { return }
        let answer: CallsRingKeyAnswer
        do {
            answer = try await deps.client.post(CallsApi.ringKey, body: body, as: CallsRingKeyAnswer.self)
        } catch {
            guard deps.client.baseURL == server else { return }
            setupLine = CallsModel.setupRefusal(error)
            return
        }
        guard deps.client.baseURL == server else { return }
        guard let deviceID = answer.deviceID, !deviceID.isEmpty, answer.fingerprint == pinned else {
            setupLine = CallsStrings.fingerprintDiffers
            _ = try? await deps.client.delete(CallsApi.ringKey, as: IgnoredBody.self)
            return
        }
        guard deps.vault.set(CallsRingKey(seed: fresh.seed, deviceID: deviceID, fingerprint: pinned), for: server) else {
            setupLine = CallsStrings.keychainFailed
            return
        }
        closeLine(.connecting)
        retryStep = 0
        await connect()
    }

    /// Off: the line closes, the house drops the key (best effort: away, the
    /// house can't be told, and its copy of a public key rings nothing once
    /// the private half is gone), and the key goes from the Keychain.
    public func turnOff() async {
        guard !settingUp else { return }
        settingUp = true
        defer { settingUp = false }
        let server = deps.client.baseURL
        closeLine(.off)
        _ = try? await deps.client.delete(CallsApi.ringKey, as: IgnoredBody.self)
        deps.vault.set(nil, for: server)
        setupLine = nil
        line = .off
    }

    static func setupRefusal(_ error: DomovoiError) -> String {
        if CallsApi.code(error) == "lan_only" { return CallsStrings.setUpAtHome }
        let code = CallsApi.code(error)
        if code == "bad_key" { return CallsStrings.badKey }
        if let detail = CallsApi.detail(error) { return detail }
        // A refusal with a code and no sentence of its own: say so, not the code.
        if code != nil { return CallsStrings.ringKeyRefused }
        return failureText("Turning calls on", error)
    }

    // MARK: - the person's own choices

    public func refreshMine() async {
        let server = deps.client.baseURL
        do {
            let read = try await deps.client.get(CallsApi.me, as: CallsMine.self)
            guard deps.client.baseURL == server else { return }
            mine = read
            mineLine = nil
        } catch {
            guard deps.client.baseURL == server else { return }
            mine = nil
            mineLine = CallsApi.detail(error) ?? loadErrorText(error)
        }
    }

    public func change(_ change: CallsMineChange) async {
        let server = deps.client.baseURL
        do {
            let saved = try await deps.client.put(CallsApi.me, body: change.body, as: CallsMine.self)
            guard deps.client.baseURL == server else { return }
            mine = saved
            mineLine = nil
        } catch {
            guard deps.client.baseURL == server else { return }
            mineLine = CallsApi.detail(error) ?? failureText("Changing calls", error)
        }
    }

    // MARK: - the ringing line

    private var wantsLine: Bool { appRunning && !deps.roomMode() && ringsHere }

    /// Open the line if it may be open and isn't.
    func connect() async {
        guard lineProof == nil, wantsLine else {
            if !ringsHere { line = .off }
            else if deps.roomMode() { line = .notNow(CallsStrings.roomMode) }
            return
        }
        let server = deps.client.baseURL
        guard let base = ServerURL.parse(server),
              let key = deps.vault.key(for: server), key.registered,
              let deviceID = key.deviceID, let signer = key.privateKey
        else { line = .off; return }
        retryTask?.cancel()
        lineAttempt += 1
        let mine = lineAttempt
        line = .connecting

        // 1. The identity gate: the house proves the key this phone pinned,
        //    with no token on that probe. Nothing else goes before it.
        guard let pinned = await deps.pinnedFingerprint(base) else {
            guard mine == lineAttempt else { return }
            line = .notNow(CallsStrings.notProven)
            scheduleRetry()
            return
        }
        guard mine == lineAttempt, deps.client.baseURL == server, wantsLine else { return }
        guard pinned == key.fingerprint else {
            line = .stopped(CallsStrings.houseChanged)
            return
        }
        // 2. Where the core listens (static config on the web backend).
        guard let info = await coreAddress(server) else {
            guard mine == lineAttempt else { return }
            line = .notNow(CallsStrings.cantConnect)
            scheduleRetry()
            return
        }
        guard mine == lineAttempt, deps.client.baseURL == server, wantsLine else { return }
        // 3. The upgrade, minted now: it carries the token and the device key,
        //    or this phone doesn't connect (held, waiting, room mode).
        guard let request = Self.mintedRequest(deps.client, house: server, info: info, path: CallsFrames.listenPath)
        else {
            line = .notNow(CallsStrings.notProven)
            scheduleRetry()
            return
        }
        lineProof = LineProof(server: server, deviceID: deviceID, fingerprint: pinned, key: signer)
        lineRefused = false
        lineOut.hold(deps.transport.open(request, reporting: lineEvents(mine)))
    }

    /// An upgrade for a call socket, only when it carries BOTH the household
    /// token and the device key: the core refuses one without either, and a
    /// bare one would mean the gate held it.
    static func mintedRequest(_ client: DomovoiClient, house: String, info: DropInPhoneInfo, path: String) -> URLRequest? {
        guard let url = callsSocketURL(house: house, info: info, path: path),
              let upgrade = client.webSocketUpgrade(url),
              let request = upgrade.mint(),
              request.value(forHTTPHeaderField: deviceTokenHeader) != nil,
              request.value(forHTTPHeaderField: deviceKeyHeader) != nil
        else { return nil }
        return request
    }

    private func coreAddress(_ server: String) async -> DropInPhoneInfo? {
        if let known = coreInfo, known.server == server { return known.info }
        guard let info = try? await deps.client.get(RoomsApi.dropInPhoneInfo(callsInfoRoom), as: DropInPhoneInfo.self)
        else { return nil }
        coreInfo = (server, info)
        return info
    }

    private func lineEvents(_ mine: Int) -> DropInSocketEvents {
        DropInSocketEvents(
            opened: {},
            binary: { _ in },
            text: { [weak self] text in Task { @MainActor in self?.lineSaid(text, mine) } },
            failed: { [weak self] status in Task { @MainActor in self?.lineLost(status: status, code: nil, reason: nil, mine) } },
            closed: {},
            closedWith: { [weak self] code, reason in
                Task { @MainActor in self?.lineLost(status: nil, code: code, reason: reason, mine) }
            }
        )
    }

    func lineSaid(_ text: String, _ mine: Int) {
        guard mine == lineAttempt, var proof = lineProof, let frame = CallsFrames.parse(text) else { return }
        switch frame {
        case .challenge(let challenge):
            // One proof per line: a second challenge is nothing to sign.
            guard !proof.proved else { return }
            guard let sig = CallsProof.signatureFrame(
                key: proof.key, context: CallsProof.listenContext, subject: proof.deviceID,
                challenge: challenge, fingerprint: proof.fingerprint
            ) else {
                closeLine(.stopped(CallsStrings.cantConnect))
                return
            }
            proof.proved = true
            lineProof = proof
            lineOut.sendText(sig)
        case .listening(let timeout):
            line = .listening
            retryStep = 0
            if let timeout, (5...120).contains(timeout) { ringTimeoutSec = timeout }
            startPinging(mine)
        case .ring(let ring):
            incoming(ring)
        case .ringCancel(let callID, let reason):
            ringCancelled(callID, reason: reason)
        case .answered(let callID, let path, _):
            answered(callID, path: path)
        case .error(let code, let callID, _):
            if let callID { callError(code, callID) } else { lineRefusal(code) }
        case .pong, .other, .peerMic:
            break
        }
    }

    /// A refusal before the challenge (`{"type":"error","code"}` then 1008).
    private func lineRefusal(_ code: String) {
        lineRefused = true
        let sentence = CallsStrings.refusal(code)
        switch code {
        case "too_many_tries":
            closeLine(.stopped(sentence))
            scheduleRetry(afterMs: Int64(CallsClose.lockoutSec) * 1000)
        case "not_home_network":
            closeLine(.notNow(sentence))
        case "identity_unavailable", "unavailable":
            closeLine(.notNow(sentence))
            scheduleRetry()
        case "no_ring_key":
            // A device key reset or a token change dropped it: register again,
            // once per line, and only after the gate (``turnOn()``).
            closeLine(.stopped(sentence))
            reRegisterOnce()
        default:
            closeLine(.stopped(sentence))
        }
    }

    private func lineLost(status: Int?, code: Int?, reason: String?, _ mine: Int) {
        guard mine == lineAttempt, lineProof != nil else { return }
        if let status { deps.client.notePossiblePairingRefusal(status: status, body: nil) }
        // A line that drops while it rings counts as not answering.
        if let c = call, c.phase == .ringing || c.phase == .answering {
            endCall(c, CallsStrings.connectionLost, stop: .failed)
        }
        if lineRefused { return }
        if code == CallsClose.proof {
            if reason == CallsClose.lockedReason {
                closeLine(.stopped(CallsStrings.lockedOut))
                scheduleRetry(afterMs: Int64(CallsClose.lockoutSec) * 1000)
            } else {
                // `ring_key_proof`: never retried with the same key (each bad
                // one counts toward the lockout). A fresh key, once.
                closeLine(.stopped(CallsStrings.keyRefused))
                reRegisterOnce()
            }
            return
        }
        if code == 1000, reason == "replaced" {
            // A newer line of this phone holds the house's ear; this one
            // doesn't fight it.
            closeLine(.notNow(CallsStrings.connecting))
            return
        }
        closeLine(.notNow(CallsStrings.connecting))
        scheduleRetry()
    }

    private func reRegisterOnce() {
        guard !reRegistered else { return }
        reRegistered = true
        Task { await turnOn() }
    }

    private func closeLine(_ next: CallsLineState) {
        lineAttempt += 1
        lineProof = nil
        pingTask?.cancel(); pingTask = nil
        retryTask?.cancel(); retryTask = nil
        lineOut.closeAndDrop()
        line = next
    }

    private static let retryLadderMs: [Int64] = [2_000, 5_000, 15_000, 30_000, 60_000]

    private func scheduleRetry(afterMs: Int64? = nil) {
        let wait = afterMs ?? Self.retryLadderMs[min(retryStep, Self.retryLadderMs.count - 1)]
        retryStep += 1
        retryTask?.cancel()
        let sleep = deps.sleep
        retryTask = Task { @MainActor [weak self] in
            do { try await sleep(wait) } catch { return }
            guard let self, !Task.isCancelled else { return }
            self.lineProof = nil
            await self.connect()
        }
    }

    private func startPinging(_ mine: Int) {
        pingTask?.cancel()
        let sleep = deps.sleep
        pingTask = Task { @MainActor [weak self] in
            while !Task.isCancelled {
                do { try await sleep(30_000) } catch { return }
                guard let self, mine == self.lineAttempt else { return }
                self.lineOut.sendText(CallsFrames.ping)
            }
        }
    }

    // MARK: - ringing

    private func incoming(_ ring: CallsRing) {
        if let c = call, !c.isOver {
            // One call at a time: this phone is busy with Domovoi.
            if c.ring.callID != ring.callID { lineOut.sendText(CallsFrames.decline(ring.callID, busy: true)) }
            return
        }
        if deps.busyElsewhere() {
            lineOut.sendText(CallsFrames.decline(ring.callID, busy: true))
            return
        }
        let id = UUID()
        call = CallsCall(ring: ring, id: id, phase: .ringing)
        // The phone's own timer, in case the house goes quiet.
        let sleep = deps.sleep
        let ms = Int64(ringTimeoutSec + 5) * 1000
        deadline?.cancel()
        deadline = Task { @MainActor [weak self] in
            do { try await sleep(ms) } catch { return }
            guard let self, let c = self.call, c.id == id, c.phase == .ringing else { return }
            self.endCall(c, CallsStrings.stoppedRinging, stop: .unanswered)
            self.ringer?.missed(c.ring)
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

    /// A person pressed Answer. The ONLY way `answer` is ever sent.
    public func answer() async {
        guard var c = call, c.phase == .ringing else { return }
        c.phase = .answering
        call = c
        // The microphone first: a call that can't hear is a "no".
        guard await deps.permission.request() else {
            guard let now = call, now.id == c.id, now.phase == .answering else { return }
            lineOut.sendText(CallsFrames.decline(c.ring.callID))
            endCall(now, CallsStrings.micRefused, stop: .declinedHere)
            return
        }
        guard let now = call, now.id == c.id, now.phase == .answering else { return }
        lineOut.sendText(CallsFrames.answer(c.ring.callID))
        // The house answers within a moment; no answer at all is a failure.
        let id = c.id
        let sleep = deps.sleep
        deadline?.cancel()
        deadline = Task { @MainActor [weak self] in
            do { try await sleep(Int64(CallsProof.windowSec) * 1000) } catch { return }
            guard let self, let c = self.call, c.id == id, c.phase == .answering else { return }
            self.endCall(c, CallsStrings.couldntOpen, stop: .failed)
        }
    }

    /// A person pressed Decline: the house is told and the ring ends here at
    /// once, without waiting for it.
    public func decline() {
        guard let c = call, c.phase == .ringing || c.phase == .answering else { return }
        lineOut.sendText(CallsFrames.decline(c.ring.callID))
        endCall(c, CallsStrings.ended, stop: .declinedHere)
    }

    private func ringCancelled(_ callID: String, reason: String) {
        guard let c = call, c.ring.callID == callID, c.phase == .ringing || c.phase == .answering else { return }
        switch reason {
        case "answered_elsewhere":
            endCall(c, CallsStrings.answeredElsewhere, stop: .answeredElsewhere)
        case "timeout":
            endCall(c, CallsStrings.stoppedRinging, stop: .unanswered)
            ringer?.missed(c.ring)
        default:
            endCall(c, CallsStrings.callEnded, stop: .callerEnded)
            ringer?.missed(c.ring)
        }
    }

    private func callError(_ code: String, _ callID: String) {
        guard let c = call, c.ring.callID == callID, !c.isOver else { return }
        endCall(c, code == "already_answered" ? CallsStrings.answeredElsewhere : CallsStrings.callEnded,
                stop: code == "already_answered" ? .answeredElsewhere : .callerEnded)
    }

    /// Leave the ended call's sentence behind.
    public func dismiss() {
        guard let c = call, c.isOver else { return }
        call = nil
    }

    // MARK: - the answered call's audio

    private func answered(_ callID: String, path: String) {
        guard var c = call, c.ring.callID == callID, c.phase == .answering,
              let proof = lineProof, let info = coreInfo?.info
        else { return }
        // The path is built here and only compared with the frame's.
        guard path == CallsFrames.audioPath(callID) else {
            endCall(c, CallsStrings.couldntOpen, stop: .failed)
            return
        }
        c.phase = .connecting
        call = c
        do {
            lease = try deps.arbiter.acquireOrThrow(.dropIn)
        } catch {
            return endCall(c, (error as? PlayerMicRefused)?.note ?? DropInStrings.micInUse, stop: .failed)
        }
        guard let request = Self.mintedRequest(deps.client, house: proof.server, info: info, path: CallsFrames.audioPath(callID)),
              deps.session.activate(.recording)
        else { return endCall(c, CallsStrings.couldntOpen, stop: .failed) }
        do {
            // The microphone opens now (the first thing down is a chime), but
            // nothing goes up before the house said the call started: audio
            // before the proof is refused.
            try deps.audio.start { [audioOut] frame in audioOut.sendBinary(frame) }
        } catch {
            return endCall(c, (error as? DropInAudioFailed)?.note ?? DropInStrings.micInUse, stop: .failed)
        }
        audioAttempt += 1
        let mine = audioAttempt
        audioOut.hold(deps.transport.open(request, reporting: audioEvents(mine, callID: callID, proof: proof)))
        let id = c.id
        let sleep = deps.sleep
        deadline?.cancel()
        deadline = Task { @MainActor [weak self] in
            do { try await sleep(15_000) } catch { return }
            guard let self, let c = self.call, c.id == id, c.phase == .connecting else { return }
            self.endCall(c, CallsStrings.couldntOpen, stop: .failed)
        }
    }

    private func audioEvents(_ mine: Int, callID: String, proof: LineProof) -> DropInSocketEvents {
        let audio = deps.audio
        return DropInSocketEvents(
            opened: {},
            binary: { [audioOut] data in
                // The room's voice and the chimes, once the call started.
                if audioOut.isLive { audio.play(data) }
            },
            text: { [weak self] text in
                Task { @MainActor in self?.audioSaid(text, mine, callID: callID, proof: proof) }
            },
            failed: { [weak self] _ in
                Task { @MainActor in self?.audioLost(mine, sentence: CallsStrings.connectionLost) }
            },
            closed: { [weak self] in Task { @MainActor in self?.audioLost(mine, sentence: CallsStrings.connectionLost) } },
            closedWith: { [weak self] code, _ in
                guard code == CallsClose.proof else { return }
                Task { @MainActor in self?.audioLost(mine, sentence: CallsStrings.proofRefused) }
            }
        )
    }

    private func audioSaid(_ text: String, _ mine: Int, callID: String, proof: LineProof) {
        guard mine == audioAttempt, let c = call, !c.isOver else { return }
        if let frame = CallsFrames.parse(text), case .challenge(let challenge) = frame {
            guard !audioOut.proofSent,
                  let sig = CallsProof.signatureFrame(
                      key: proof.key, context: CallsProof.audioContext, subject: callID,
                      challenge: challenge, fingerprint: proof.fingerprint)
            else { return }
            audioOut.markProofSent()
            audioOut.sendText(sig)
            return
        }
        if let frame = CallsFrames.parse(text), case .peerMic(let muted, let detail) = frame {
            // The room's Mute during a call a person answered: the call
            // stays up, and this line says so. An unmute clears it.
            peerMicNote = muted ? (DropInStrings.houseRefusalSentence(detail) ?? DropInStrings.peerMuted) : nil
            return
        }
        if let frame = CallsFrames.parse(text), case .error(let code, _, let detail) = frame {
            // The house's own sentence when it sent a plain one (Android's
            // `houseRefusalSentence`, `DropinCallClient.kt:271`), else the
            // answer-lost words as before. A muted room has words of its own.
            endCall(c, DropInStrings.houseRefusalSentence(detail)
                ?? (code == DropInStrings.muted ? DropInStrings.mutedRoom
                    : code == "call_gone" ? CallsStrings.roomHungUp : CallsStrings.couldntOpen), stop: .failed)
            return
        }
        guard let frame = DropInFrame.parse(text) else { return }
        switch frame.type {
        case "dropin_start":
            guard audioOut.proofSent else { return }
            audioOut.goLive()
            var live = c
            live.phase = .live
            call = live
            deadline?.cancel()
            startClock()
            ringer?.callConnected(id: c.id)
        case "dropin_end":
            endCall(c, frame.reason == DropInStrings.muted ? DropInStrings.mutedEnded
                        : c.phase == .live ? CallsStrings.ended : CallsStrings.couldntOpen, stop: .callerEnded)
        default:
            break
        }
    }

    private func audioLost(_ mine: Int, sentence: String) {
        guard mine == audioAttempt, let c = call, !c.isOver,
              c.phase == .connecting || c.phase == .live
        else { return }
        endCall(c, sentence, stop: .failed)
    }

    public func setMuted(_ on: Bool) {
        muted = on
        deps.audio.setMuted(on)
    }

    /// Hang up an answered call (or decline one still ringing).
    public func hangUp() {
        guard let c = call, !c.isOver else { return }
        if c.phase == .ringing || c.phase == .answering { return decline() }
        audioOut.sendText(DropInFrame.endFrame)
        endCall(c, CallsStrings.ended, stop: .declinedHere)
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

    /// Everything a call held goes, and the ringer is told once.
    private func endCall(_ c: CallsCall, _ sentence: String, stop: CallsRingStop) {
        deadline?.cancel(); deadline = nil
        clock?.cancel(); clock = nil
        let hadAudio = c.phase == .connecting || c.phase == .live
        if hadAudio {
            audioAttempt += 1
            deps.audio.stop()
            audioOut.closeAndDrop()
            deps.session.setCategory(.music)
        }
        lease?.release()
        lease = nil
        peerMicNote = nil
        muted = false
        var ended = c
        ended.phase = .ended(sentence)
        call = ended
        if hadAudio { ringer?.callEnded(id: c.id) } else { ringer?.ringStopped(id: c.id, reason: stop) }
    }
}

/// `{}` or anything: an answer whose body this phone doesn't read.
struct IgnoredBody: Decodable {}

/// The audio socket, reachable from the microphone's thread, with the one
/// rule the call adds to ``DropInOutbound``: no audio goes up before the
/// house said the call started (after the proof).
final class CallsAudioOutbound: Sendable {
    private struct State {
        var socket: (any DropInSocket)?
        var proofSent = false
        var live = false
    }

    private let state = Mutex(State())

    var isLive: Bool { state.withLock { $0.live } }
    var proofSent: Bool { state.withLock { $0.proofSent } }

    func hold(_ socket: any DropInSocket) {
        let stale = state.withLock { s -> (any DropInSocket)? in
            let old = s.socket
            s = State(socket: socket)
            return old
        }
        stale?.close()
    }

    func markProofSent() { state.withLock { $0.proofSent = true } }
    func goLive() { state.withLock { $0.live = $0.proofSent } }

    func sendBinary(_ data: Data) {
        let socket = state.withLock { $0.live ? $0.socket : nil }
        socket?.sendBinary(data)
    }

    func sendText(_ text: String) { state.withLock { $0.socket }?.sendText(text) }

    func closeAndDrop() {
        let going = state.withLock { s -> (any DropInSocket)? in
            let old = s.socket
            s = State()
            return old
        }
        going?.close()
    }
}
