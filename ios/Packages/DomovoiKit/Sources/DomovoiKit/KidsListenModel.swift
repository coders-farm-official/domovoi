import Foundation
import Observation

/// Kids' room listen-in from this phone (1.6.0, docs/API_REFERENCE.md §3.13c):
/// the list of rooms this phone may listen to, one listen-in at a time, and
/// the listen log.
///
/// It rides the drop-in's audio layer (``DropInAudio``, ``DropInSocket``, the
/// microphone arbiter) on its own socket, `WS /v1/kids-listen/{room_id}` on
/// the core's port, with its own rules:
///
/// * **The phone's own lock before EVERY start** (``KidsListenOwnerCheck``):
///   the device key proves the phone, not the hand holding it. Nothing opens
///   (no microphone, no read, no socket) until it says yes, and a renew is
///   not a start (it is checked by the house like one).
/// * **Never automatic.** Nothing here starts or renews by itself: a start is
///   a tap, then the check; a renew is a tap (`listen_renew` is never sent on a
///   timer). No reconnect either: a lost socket is the end.
/// * **Who is asking** is the household token and this phone's device key
///   (``DomovoiClient/webSocketUpgrade(_:)``, which carries the key on this one
///   socket on the core's port, ``DeviceKeyRoutes``). An admin's Bearer goes
///   only for a room the phone may not listen to as itself
///   (``KidsRoom/asAdmin``), only to the house's own host.
/// * **Talk-back starts muted**: the room hears this phone only after a tap
///   on "Talk back".
/// * **The time left** is counted on this phone from `limit_sec` and
///   `seconds_left`, not from the house's clock, so a phone whose clock is off
///   still shows 30 minutes.
@MainActor
@Observable
public final class KidsListenModel {

    public enum State: Equatable, Sendable {
        case idle
        /// Waiting for Face ID or the passcode.
        case confirming
        case connecting
        case live
        case ended(note: String)
        case failed(note: String)

        /// A listen-in is under way, or about to be: the banner shows.
        public var isBusy: Bool {
            switch self {
            case .confirming, .connecting, .live: return true
            case .idle, .ended, .failed: return false
            }
        }

        public var isLive: Bool { self == .live }
    }

    // MARK: - what the screens read

    public private(set) var state: State = .idle {
        didSet {
            if state == .live, oldValue != .live { rereadLog() }
            if oldValue.isBusy, !state.isBusy { rereadLog(); rereadLog(after: Self.logSettle) }
        }
    }
    /// The room being listened to (or last listened to).
    public private(set) var room: KidsRoom?
    public private(set) var talkBackMuted = true
    /// When the house will end it, on this phone's clock.
    public private(set) var deadline: Date?
    /// One minute left (`listen_expiring`), until a renew lands.
    public private(set) var expiring = false
    public private(set) var renewing = false
    public private(set) var renewNote: String?
    /// The room heard a chime (`listen_start`'s `chime`).
    public private(set) var chime: Bool?

    /// The rooms this phone may listen to, and ones it would once an admin
    /// allows it.
    public private(set) var rooms: [KidsRoom] = []
    public private(set) var listReason: String?
    public private(set) var listNote: String?

    public private(set) var log: [KidsListenLogEntry] = []
    /// The log said 403: not for this phone, so not shown at all.
    public private(set) var logHidden = false
    public private(set) var logNote: String?
    public private(set) var logLoaded = false

    /// Whether the listening screen is up. The screens set it; the model
    /// only reads it to know nothing about it.
    public var presented = false

    /// Seconds left now, or nil before the house said.
    public func secondsLeft(at now: Date) -> Int? {
        guard let deadline else { return nil }
        let left = deadline.timeIntervalSince(now).rounded(.up)
        guard left.isFinite else { return nil }
        return Int(min(max(left, 0), Double(HouseSeconds.ceiling)))
    }

    // MARK: - parts

    private let client: DomovoiClient
    private let admin: AdminSession?
    private let transport: any DropInSocketTransport
    private let audio: any DropInAudio
    private let session: PlayerAudioSessionControl
    private let permission: any DropInMicPermission
    private let ownerCheck: any KidsListenOwnerCheck
    private let phoneID: @MainActor () -> String?
    private let arbiter: PlayerMicOwnership
    private let now: @Sendable () -> Date

    private let outbound = DropInOutbound()
    private var lease: PlayerMicLease?
    /// The listen-in this model's callbacks belong to (the drop-in's
    /// read-after-await rule): taken before every await, checked after it.
    private var attempt = 0
    /// `listen_time_up` came: the end that follows is the 30 minutes.
    private var timeIsUp = false

    public init(
        client: DomovoiClient,
        admin: AdminSession?,
        transport: any DropInSocketTransport,
        audio: any DropInAudio,
        session: PlayerAudioSessionControl,
        permission: any DropInMicPermission,
        ownerCheck: any KidsListenOwnerCheck,
        phoneID: @MainActor @escaping () -> String?,
        arbiter: PlayerMicOwnership = PlayerMicArbiter.shared,
        now: @Sendable @escaping () -> Date = { Date() }
    ) {
        self.client = client
        self.admin = admin
        self.transport = transport
        self.audio = audio
        self.session = session
        self.permission = permission
        self.ownerCheck = ownerCheck
        self.phoneID = phoneID
        self.arbiter = arbiter
        self.now = now
    }

    // MARK: - the list

    /// `GET /api/kids-rooms/mine`, as the phone, and (while an admin is
    /// signed in here) as the admin too, for the rooms only the admin may
    /// listen to. An answer for a house the phone has left is dropped.
    public func refresh() async {
        let house = client.baseURL
        let phone: KidsRoomsMine
        do {
            let data = try await client.raw(method: "GET", path: KidsListenApi.mine, trackPairing: false)
            guard let parsed = KidsRoomsMine.parse(data) else {
                guard client.baseURL == house else { return }
                listNote = KidsListenStrings.listFailed
                return
            }
            phone = parsed
        } catch {
            guard client.baseURL == house else { return }
            listNote = KidsListenStrings.listFailed
            return
        }
        let asAdmin: KidsRoomsMine? = await adminRead(house: house).flatMap { KidsRoomsMine.parse($0, asAdmin: true) }
        guard client.baseURL == house else { return }
        let merged = KidsRoomsMine.merge(phone: phone, admin: asAdmin)
        rooms = merged.rooms
        listReason = merged.reason
        listNote = nil
    }

    /// `GET /api/kids-rooms/log`. A 403 hides it (this phone's person is a
    /// child, or the phone is nobody's or a shared screen).
    public func loadLog() async {
        let house = client.baseURL
        let path = KidsListenApi.log()
        var data = await adminRead(house: house, path: path)
        if data == nil {
            do {
                data = try await client.raw(method: "GET", path: path, trackPairing: false)
            } catch {
                guard client.baseURL == house else { return }
                if error.failure?.status == 403 {
                    logHidden = true
                    log = []
                    logNote = nil
                } else {
                    logNote = KidsListenStrings.logFailed
                }
                logLoaded = true
                return
            }
        }
        guard client.baseURL == house else { return }
        logLoaded = true
        guard let data, let parsed = KidsListenLog.parse(data) else {
            logNote = KidsListenStrings.logFailed
            return
        }
        logHidden = false
        logNote = nil
        log = parsed.entries
    }

    /// How long after an end the log is read a second time: the house may
    /// write the end just after the phone hears it (Android's `SETTLE_MS`).
    static let logSettle: Duration = .seconds(2)

    /// The listen log is read again when a listen-in goes live (its
    /// "listening now" line), when it ends, and once more a moment later
    /// (Testing 160, K-2). Not once the model was put down (``abandon()``
    /// leaves it `.idle`): that house is no longer this one's.
    private func rereadLog(after delay: Duration? = nil) {
        let epoch = logEpoch
        Task { @MainActor [weak self] in
            if let delay { try? await Task.sleep(for: delay) }
            guard let self, self.logEpoch == epoch else { return }
            await self.loadLog()
        }
    }

    /// Moved on by ``abandon()``: a log read asked for before it is dropped.
    @ObservationIgnored private var logEpoch = 0

    /// One read as the admin signed in here, or nil (no session, another
    /// server, or the read failed).
    private func adminRead(house: String, path: String = KidsListenApi.mine) async -> Data? {
        guard let admin, admin.signedIn else { return nil }
        let client = client
        do {
            return try await admin.call { headers, server in
                guard ServerCredentials.normalize(server) == ServerCredentials.normalize(house) else {
                    throw DomovoiError.unreachable(DomovoiClient.serverChanged)
                }
                return try await client.raw(
                    method: "GET", path: path, trackPairing: false, headers: headers, onlyTo: server,
                    sendIf: { !Task.isCancelled && admin.holds(headers) }
                )
            }
        } catch {
            return nil
        }
    }

    // MARK: - starting

    /// Listen in to `room`: the phone's own check, then the microphone, the
    /// core's address and the socket. Never called by anything but a tap.
    public func start(_ room: KidsRoom) async {
        guard !state.isBusy else { return }
        self.room = room
        resetSession()
        attempt += 1
        let mine = attempt
        guard room.allowed else {
            state = .failed(note: KidsListenStrings.refusal(room.code ?? "not_allowed"))
            return
        }
        state = .confirming

        // The phone's own lock, before anything else, every time.
        let answer = await ownerCheck.confirm(reason: KidsListenStrings.confirmReason(room.name))
        guard mine == attempt else { return }
        switch answer {
        case .confirmed: break
        case .notConfirmed:
            state = .failed(note: KidsListenStrings.notConfirmed)
            return
        case .noPasscode:
            state = .failed(note: KidsListenStrings.noPasscode)
            return
        }
        state = .connecting

        guard await permission.request() else {
            guard mine == attempt else { return }
            state = .failed(note: DropInStrings.micRefused)
            return
        }
        guard mine == attempt else { return }
        do {
            lease = try arbiter.acquireOrThrow(.dropIn)
        } catch let refused as PlayerMicRefused {
            state = .failed(note: refused.note)
            return
        } catch {
            state = .failed(note: arbiter.refusal(.dropIn) ?? DropInStrings.micInUse)
            return
        }

        let house = client.baseURL
        let info: DropInPhoneInfo
        do {
            info = try await client.get(RoomsApi.dropInPhoneInfo(room.roomID), as: DropInPhoneInfo.self)
        } catch {
            guard mine == attempt else { return }
            fail(DropInStrings.cannotReachTheServer)
            return
        }
        guard mine == attempt else { return freeTheMic() }
        guard client.baseURL == house else {
            freeTheMic()
            state = .idle
            return
        }
        guard let address = kidsListenSocketURL(house: house, info: info, roomID: room.roomID, phoneID: phoneID()),
              let upgrade = client.webSocketUpgrade(address)
        else {
            fail(DropInStrings.cannotReachTheServer)
            return
        }

        // An admin's Bearer, only for a room this phone may not listen to as
        // itself, and only for the house it was issued by.
        var bearer: [String: String] = [:]
        if room.asAdmin {
            guard let admin else {
                fail(KidsListenStrings.refusal("admin_signed_out"))
                return
            }
            do {
                bearer = try await admin.call { headers, server in
                    guard ServerCredentials.normalize(server) == ServerCredentials.normalize(house) else {
                        throw AdminSession.NotSignedIn()
                    }
                    return headers
                }
            } catch {
                guard mine == attempt else { return freeTheMic() }
                fail(KidsListenStrings.refusal("admin_signed_out"))
                return
            }
            guard mine == attempt else { return freeTheMic() }
            guard client.baseURL == house else {
                freeTheMic()
                state = .idle
                return
            }
        }

        // Minted immediately before the task (``DomovoiClient/webSocketUpgrade(_:)``).
        guard var request = upgrade.mint() else {
            fail(DropInStrings.cannotReachTheServer)
            return
        }
        // No device key, no listen-in: the house would refuse it anyway, and
        // this says why without opening the room's microphone at all.
        guard request.value(forHTTPHeaderField: deviceKeyHeader) != nil else {
            fail(KidsListenStrings.refusal("device_key_missing"))
            return
        }
        for (name, value) in bearer { request.setValue(value, forHTTPHeaderField: name) }

        guard session.activate(.recording) else {
            fail(DropInStrings.micInUse)
            return
        }
        do {
            try audio.start { [outbound] frame in outbound.sendBinary(frame) }
        } catch let failed as DropInAudioFailed {
            session.setCategory(.music)
            fail(failed.note)
            return
        } catch {
            session.setCategory(.music)
            fail(DropInStrings.micInUse)
            return
        }
        // Talk-back starts muted.
        talkBackMuted = true
        audio.setMuted(true)
        outbound.hold(transport.open(request, reporting: events(for: mine)))
    }

    private func events(for mine: Int) -> DropInSocketEvents {
        DropInSocketEvents(
            opened: {},
            binary: { [audio] data in audio.play(data) },
            text: { [weak self] text in
                Task { @MainActor in self?.said(text, mine) }
            },
            failed: { [weak self] status in
                Task { @MainActor in self?.lost(status, mine) }
            },
            closed: { [weak self] in
                Task { @MainActor in self?.closed(mine) }
            }
        )
    }

    /// One text frame (§3.13c, "Frames, server → phone").
    private func said(_ text: String, _ mine: Int) {
        guard mine == attempt, let frame = KidsListenFrame.parse(text) else { return }
        switch frame.type {
        case "dropin_start":
            state = .live
        case "listen_start":
            state = .live
            chime = frame.chime
            deadline = now().addingTimeInterval(TimeInterval(frame.limitSec ?? 1800))
            expiring = false
        case "listen_expiring":
            expiring = true
            if let left = frame.secondsLeft { deadline = now().addingTimeInterval(TimeInterval(max(0, left))) }
        case "listen_renewed":
            deadline = now().addingTimeInterval(TimeInterval(frame.limitSec ?? 1800))
            expiring = false
            renewing = false
            renewNote = nil
        case "listen_renew_refused":
            renewing = false
            renewNote = KidsListenStrings.renewRefused(frame.code ?? "unavailable")
        case "listen_time_up":
            timeIsUp = true
        case "listen_stopped":
            // The house found this phone may no longer listen here: its own
            // words, as written. The socket closes 1008 next.
            let code = frame.code ?? "not_allowed"
            let words = frame.detail.flatMap { KidsListenStrings.cleanName($0) == nil ? nil : $0 }
            tearDown()
            state = .ended(note: words ?? KidsListenStrings.refusal(code))
            if code == "not_kids_room" { hideRoom() }
        case "dropin_end":
            tearDown()
            state = .ended(note: endNote)
        case "error":
            let code = frame.code ?? "unavailable"
            tearDown()
            state = .failed(note: KidsListenStrings.refusal(code))
            if code == "not_kids_room" { hideRoom() }
        default:
            break
        }
    }

    private func lost(_ status: Int?, _ mine: Int) {
        guard mine == attempt else { return }
        if let status { client.notePossiblePairingRefusal(status: status, body: nil) }
        guard state.isBusy else { return }
        tearDown()
        state = .failed(note: KidsListenStrings.connectionLost)
    }

    private func closed(_ mine: Int) {
        guard mine == attempt, state.isBusy else { return }
        tearDown()
        state = .ended(note: endNote)
    }

    /// Why it ended, when the house just ended it: the 30 minutes, a renew
    /// the house refused (it ends the session next), or plainly ended.
    private var endNote: String {
        if timeIsUp { return KidsListenStrings.timeUp }
        return renewNote ?? KidsListenStrings.ended
    }

    /// `not_kids_room`: the room is hidden.
    private func hideRoom() {
        guard let id = room?.roomID else { return }
        rooms.removeAll { $0.roomID == id }
    }

    // MARK: - while it runs

    /// An explicit renew: one tap, one frame. Never on a timer.
    public func renew() {
        guard state.isLive, !renewing else { return }
        renewing = true
        renewNote = nil
        outbound.sendText(KidsListenFrame.renew)
    }

    public func setTalkBackMuted(_ muted: Bool) {
        talkBackMuted = muted
        audio.setMuted(muted)
    }

    /// Tell the house, then put everything down.
    public func end() {
        let wasBusy = state.isBusy
        outbound.sendText(KidsListenFrame.end)
        tearDown()
        if wasBusy { state = .ended(note: KidsListenStrings.youEnded) }
    }

    /// The screen closed on an ended listen-in: back to nothing.
    public func dismiss() {
        guard !state.isBusy else { return }
        state = .idle
        presented = false
    }

    /// The phone moved house, its owner changed, or the app left the
    /// workspace: end any listen-in (the house is told) and forget the lists.
    public func abandon() {
        end()
        state = .idle
        presented = false
        room = nil
        rooms = []
        listReason = nil
        listNote = nil
        log = []
        logHidden = false
        logNote = nil
        logLoaded = false
        // After `end()`, whose own end asked for log reads: those are dropped.
        logEpoch += 1
    }

    // MARK: - teardown

    private func resetSession() {
        talkBackMuted = true
        deadline = nil
        expiring = false
        renewing = false
        renewNote = nil
        chime = nil
        timeIsUp = false
    }

    private func fail(_ note: String) {
        freeTheMic()
        state = .failed(note: note)
    }

    /// The microphone, the engine, the socket and the audio session, then
    /// the lease, as the drop-in does.
    private func tearDown() {
        attempt += 1
        audio.stop()
        outbound.closeAndDrop()
        session.setCategory(.music)
        freeTheMic()
        deadline = nil
        expiring = false
        renewing = false
    }

    private func freeTheMic() {
        lease?.release()
        lease = nil
    }
}
