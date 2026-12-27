import Foundation
import Observation

/// What plays the room's live stream on this phone. ``AVListenAlongAudio``
/// on iOS (`AVPlayer`, a short forward buffer); a recording fake in the
/// package tests.
@MainActor
public protocol ListenAlongAudio: AnyObject {
    /// Play this live stream from now, replacing whatever was playing. Never
    /// seeks: a live stream is the same moment for every listener.
    func start(_ url: URL)
    /// Stop and let go of the stream.
    func stop()
    /// The stream stopped by itself: failed, ran out, or stalled for good.
    var onDropped: (@MainActor () -> Void)? { get set }
    /// Sound is coming out (after a start or a reconnect).
    var onPlaying: (@MainActor () -> Void)? { get set }
    /// How much of the stream the phone has received and not yet played, in
    /// milliseconds; nil when the player can't tell. The lyrics are timed to
    /// what is heard, which is the room's clock less this
    /// (``ListenHeardRules``).
    var aheadMs: Int64? { get }
}

extension ListenAlongAudio {
    /// A player that can't tell how far behind it is: the room's own clock.
    public var aheadMs: Int64? { nil }
}

/// How the shell builds listening along (``ShellModel/listenAlong``).
public typealias ShellListenAlongBuilder = @MainActor (AppContainer, @escaping @MainActor () -> String) -> ListenAlongModel?

/// A stand-in that records what it was told, for the package tests and for a
/// platform with no audio.
@MainActor
public final class RecordingListenAlongAudio: ListenAlongAudio {
    public private(set) var started: [URL] = []
    public private(set) var stops = 0
    public var onDropped: (@MainActor () -> Void)?
    public var onPlaying: (@MainActor () -> Void)?
    /// The test's buffer: what is received and not yet played.
    public var ahead: Int64?
    public var aheadMs: Int64? { ahead }
    public var playing: URL? { stoppedAfterLastStart ? nil : started.last }
    private var stoppedAfterLastStart = true

    public init() {}

    public func start(_ url: URL) {
        started.append(url)
        stoppedAfterLastStart = false
    }

    public func stop() {
        stops += 1
        stoppedAfterLastStart = true
    }

    /// The test's hands: the stream dropped / came back.
    public func drop() { onDropped?() }
    public func nowPlaying() { onPlaying?() }
}

/// Listening along: this phone plays the music of a room, as a listener of
/// its queue (LISTEN-ALONG.md; core-0082/0083/0084/0095/0096).
///
/// ### The rule with the phone's own player (casting included)
///
/// The phone can't listen along and play or cast its own queue at once (the
/// same rule as Android's):
///
/// * **Joining hands the phone's own player over** (``pauseLocal``,
///   ``PlayerModel/handOverForListening()``): it pauses, its queue kept, and
///   a cast is let go of — the room plays on and is sent nothing (it may be
///   the very room being joined).
/// * **Starting the phone's own playback, or a cast, leaves**
///   (``localPlaybackStarted()``, hooked from ``PlayerModel/willStart``).
///
/// ### What the controls do
///
/// Pause, resume, skip and previous act on the **whole shared queue**, for
/// every room, through the room routes on `host_room` (owner's choice,
/// §4). There is no stop: Leave is the phone's stop, and the rooms play on.
/// The phone's own volume is its own. The lock screen carries the same.
///
/// ### Keeping in step
///
/// * The heartbeat every `heartbeat_sec` (15 s), in the background too: the
///   `audio` background mode keeps the app running while the stream plays.
/// * `listening: true` with another `stream_url`: the music moved to another
///   room (a hand-off); the phone switches to it.
/// * `listening: false`: the phone stops and says the house's message. After
///   `not_listening` (the house forgot the phone: no heartbeat for 60 s, a
///   restart) it re-joins **once**, silently, if the room still plays.
/// * The stream dropped while listening: reconnect, 1, 2, 4, 8 s apart.
/// * Never a seek: `elapsed_sec` is for the progress bar only.
@MainActor
@Observable
public final class ListenAlongModel {

    public enum Phase: Equatable, Sendable {
        case idle
        case joining
        case listening
    }

    // MARK: - what is drawn

    public private(set) var phase: Phase = .idle

    /// The room the person joined from: the bar names it ("Listening along
    /// with kitchen").
    public private(set) var room: String?

    /// The room whose player the phone hears: the room itself, or its
    /// shared queue's host. Every control goes here.
    public private(set) var hostRoom: String?

    /// What the phone plays now.
    public private(set) var streamURL: String?

    /// The host's player: `play` or `pause` (paused is shown from this, not
    /// from the audio: a paused room's stream stays open and goes quiet).
    public private(set) var state: String?

    /// What the host plays, from now-playing, for the bar and the lock screen.
    public private(set) var song: NowPlayingSong?
    public private(set) var trackID: Int64?
    public private(set) var elapsedSec: Double?

    /// Where the host's song is as this phone hears it, for the lyrics
    /// (1.6.2): the room's clock less what the phone has buffered and not
    /// yet played. Nil until the first reading of a session, and again after
    /// a hand-off to another room's player (its song isn't known yet).
    public private(set) var heard: HeardReading?

    /// How many now-playing reads have landed this session: what the bar
    /// asks again on (a failed lyrics read is retried on the next one).
    public private(set) var reads = 0

    /// The phones listening along to the host now.
    public private(set) var listeners: [ListenAlongListener] = []

    /// The stream dropped and is being opened again (the bar says
    /// "Reconnecting…" until sound comes back).
    public private(set) var reconnecting = false

    /// A sentence for the person: why listening ended, a refused join, a
    /// control that failed. Taken by the screen (``takeToast()``).
    public private(set) var toast: String?

    public var isActive: Bool { phase != .idle }
    public var isPaused: Bool { state == "pause" }

    /// The anchor the lyrics of `trackID` run from while listening along; nil
    /// when the phone isn't hearing that song (``ListenHeardRules/anchor(_:trackID:roomPlaying:reconnecting:)``).
    public func lyricsAnchor(for trackID: Int64) -> MusicLyricsAnchor? {
        guard phase == .listening else { return nil }
        return ListenHeardRules.anchor(heard, trackID: trackID, roomPlaying: state == "play", reconnecting: reconnecting)
    }

    /// The stored timing nudge the listening lyrics use; nil when not listening.
    public var lyricsNudgeKey: String? {
        guard phase == .listening, let host = hostRoom else { return nil }
        return ListenHeardRules.nudgeKey(room: host, measured: heard?.measured == true)
    }

    /// The room the bar names.
    public var shownRoom: String? { room ?? hostRoom }

    // MARK: - built from

    private let client: DomovoiClient
    /// This phone's device id **at the house it is at now**: the id is per
    /// server (a fresh start at a house gets its own), so it is read for every
    /// new join and never held for the life of the app.
    private let deviceID: @MainActor () -> String
    /// The id the session now running joined with. Its heartbeat and its
    /// leave carry this one, whatever ``deviceID`` says by then, the way
    /// ``joinedServer`` is kept: a leave still reaches the row it joined as.
    private var sessionDeviceID: String?
    /// The audio, the audio session and the lock screen are taken. Torn down by
    /// this, not by ``phase``: a join that begins while listening sets `.joining`
    /// and, if it then fails, must still stop what is really playing.
    private var engaged = false
    private let audio: any ListenAlongAudio
    private let session: any PlayerAudioSessionControl
    private let lockScreen: (any PlayerNowPlayingPublisher)?
    private let events: AppContainer?
    private let wait: @Sendable (Double) async throws -> Void
    /// The now-playing poll's own wait, apart from ``wait`` (which a test
    /// lets return at once for the reconnect's short delays).
    private let pollWait: @Sendable (Double) async throws -> Void
    private var pollTask: Task<Void, Never>?
    /// Which loop ``pollTask`` holds, so an old loop that ends late can't
    /// clear a newer one's reference.
    private var pollEpoch = 0
    private let clock: @Sendable () -> Int64
    private var lag = HeardLag()

    /// Pause the phone's own player (joining pauses it).
    public var pauseLocal: (@MainActor () -> Void)?

    /// Hand the lock screen back to the phone's own player after leaving
    /// (``PlayerModel/reclaimNowPlaying()``).
    public var reclaimLockScreen: (@MainActor () -> Void)?

    /// The server the app talks to now; a join remembers it, and a change of
    /// house ends listening along (``serverChanged(to:)``).
    public var currentServer: (@MainActor () -> String)?
    private var joinedServer: String?

    // MARK: - running state

    /// Bumped by every join and every stop: a task from an older listening
    /// session finds it changed and does nothing.
    private var generation = 0
    private var heartbeatTask: Task<Void, Never>?
    private var reconnectTask: Task<Void, Never>?
    private var reconnectAttempt = 0
    private var rejoinedOnce = false
    private var heartbeatSec: Double = 15
    private var eventSink: Int?

    public init(
        client: DomovoiClient,
        deviceID: @escaping @MainActor () -> String,
        audio: any ListenAlongAudio,
        session: any PlayerAudioSessionControl,
        lockScreen: (any PlayerNowPlayingPublisher)?,
        events: AppContainer? = nil,
        wait: @Sendable @escaping (Double) async throws -> Void = { try await Task.sleep(for: .seconds($0)) },
        clock: @Sendable @escaping () -> Int64 = TokenHealth.monotonicMs,
        pollWait: @Sendable @escaping (Double) async throws -> Void = { try await Task.sleep(for: .seconds($0)) }
    ) {
        self.client = client
        self.deviceID = deviceID
        self.audio = audio
        self.session = session
        self.lockScreen = lockScreen
        self.events = events
        self.wait = wait
        self.clock = clock
        self.pollWait = pollWait
        audio.onDropped = { [weak self] in self?.streamDropped() }
        audio.onPlaying = { [weak self] in
            self?.reconnectAttempt = 0
            self?.reconnecting = false
        }
    }

    /// A fixed id (tests, and anything that has one for good).
    public convenience init(
        client: DomovoiClient,
        deviceID: String,
        audio: any ListenAlongAudio,
        session: any PlayerAudioSessionControl,
        lockScreen: (any PlayerNowPlayingPublisher)?,
        events: AppContainer? = nil,
        wait: @Sendable @escaping (Double) async throws -> Void = { try await Task.sleep(for: .seconds($0)) },
        clock: @Sendable @escaping () -> Int64 = TokenHealth.monotonicMs,
        pollWait: @Sendable @escaping (Double) async throws -> Void = { try await Task.sleep(for: .seconds($0)) }
    ) {
        self.init(client: client, deviceID: { deviceID }, audio: audio, session: session, lockScreen: lockScreen,
                  events: events, wait: wait, clock: clock, pollWait: pollWait)
    }

    public func takeToast() -> String? {
        defer { toast = nil }
        return toast
    }

    /// Whether this phone listens along to `roomID`'s music now (or is
    /// joining it): the room it joined from, or the host it hears. That card
    /// offers Leave instead of Join.
    public func listeningTo(_ roomID: String) -> Bool {
        switch phase {
        case .idle: return false
        case .joining: return room == roomID
        case .listening: return room == roomID || hostRoom == roomID
        }
    }

    /// Whether Join is drawn for `room` (``ListenAlongRules``), with this
    /// phone's own state filled in. Hidden for the room already joined.
    public func mayJoin(_ room: NowPlayingRoom, paired: Bool, away: Bool = false) -> Bool {
        if listeningTo(room.roomID) { return false }
        return ListenAlongRules.mayJoin(room, paired: paired, away: away, canPlay: true)
    }

    // MARK: - join and leave

    /// Listen along to the music in `room`. Joining somewhere else moves the
    /// phone (the house keeps one room per phone).
    public func join(_ room: String) {
        generation += 1
        let mine = generation
        rejoinedOnce = false
        phase = .joining
        self.room = room
        Task { @MainActor [weak self] in
            await self?.sendJoin(room, generation: mine, silently: false)
        }
    }

    /// Await-able join, for the tests and the end-to-end check.
    @discardableResult
    public func joinNow(_ room: String) async -> Bool {
        generation += 1
        let mine = generation
        rejoinedOnce = false
        phase = .joining
        self.room = room
        return await sendJoin(room, generation: mine, silently: false)
    }

    @discardableResult
    private func sendJoin(_ room: String, generation mine: Int, silently: Bool) async -> Bool {
        // This join's id, read now: the id is per house, and a person may have
        // started fresh at this one since the last join. A phone with none
        // does not join (an id of nobody would be a row of nobody's).
        guard generation == mine else { return false }
        let id = deviceID()
        guard !ServerCredentials.isBlank(id) else {
            finish(saying: silently ? ListenAlongStrings.notListening : ListenAlongStrings.noDeviceID(room))
            return false
        }
        // A silent rejoin inside a session posts through the client, which
        // follows the live server: if the app has moved house since the
        // session joined, it must not post this phone to the new one.
        if silently, serverMoved {
            finish(saying: nil)
            return false
        }
        sessionDeviceID = id
        do throws(DomovoiError) {
            let answer = try await client.post(
                ListenAlongPath.join,
                body: ListenAlongBodies.join(room: room, deviceID: id),
                as: ListenAlongAnswer.self
            )
            guard generation == mine else { return false }
            // No stream, or not one of the house's (R7-APP-2): a failed join.
            guard let url = houseStream(answer.streamURL) else {
                finish(saying: ListenAlongStrings.couldNotJoin(room))
                return false
            }
            begin(answer, url: url, joinedFrom: room)
            return true
        } catch let trouble {
            guard generation == mine else { return false }
            finish(saying: silently
                ? (trouble.houseSentence ?? ListenAlongStrings.notListening)
                : (trouble.houseSentence ?? (trouble.failure != nil
                    ? ListenAlongStrings.couldNotJoin(room)
                    : failureText(ListenAlongStrings.join, trouble))))
            return false
        }
    }

    /// The app talks to another house than the session joined. Heartbeat,
    /// leave and control go through the client, which follows the live server,
    /// so until ``serverChanged(to:)`` runs (from the shell's refresh) they
    /// must not be sent: the old house drops the phone after 60 s on its own.
    private var serverMoved: Bool {
        guard let joinedServer, let now = currentServer?() else { return false }
        return now != joinedServer
    }

    /// Leave: the phone stops, the rooms play on. The house's 404
    /// `not_listening` is the same outcome (it had forgotten the phone).
    public func leave() {
        guard isActive else { return }
        let client = self.client
        let body = ListenAlongBodies.device(sessionDeviceID ?? deviceID())
        let moved = serverMoved
        finish(saying: nil)
        guard !moved else { return }
        Task {
            do throws(DomovoiError) {
                try await client.send(method: "POST", path: ListenAlongPath.leave, body: body)
            } catch {
                // Nothing to undo: the phone has stopped either way, and a
                // house that missed the leave drops the phone after 60 s
                // without a heartbeat.
            }
        }
    }

    /// Await-able leave, for the tests and the end-to-end check: what the
    /// house answered, or the failure.
    @discardableResult
    public func leaveNow() async -> DomovoiError? {
        let body = ListenAlongBodies.device(sessionDeviceID ?? deviceID())
        let moved = serverMoved
        finish(saying: nil)
        if moved { return nil }
        do throws(DomovoiError) {
            try await client.send(method: "POST", path: ListenAlongPath.leave, body: body)
            return nil
        } catch let trouble {
            return trouble
        }
    }

    /// The app moved to another house: listening along to the old one ends
    /// here, without a word to the new one (the old house drops the phone
    /// after 60 s without a heartbeat).
    public func serverChanged(to url: String) {
        guard isActive, let joinedServer, joinedServer != url else { return }
        finish(saying: nil)
    }

    /// The phone's own player started playing, or started a cast: listening
    /// along ends (the rule in the type's comment).
    public func localPlaybackStarted() {
        guard isActive else { return }
        leave()
    }

    // MARK: - the controls (the whole shared queue)

    public func control(_ action: MusicTransportAction) {
        guard phase == .listening, let host = hostRoom, action != .stop else { return }
        if serverMoved { finish(saying: nil); return }
        // Shown at once; the heartbeat and the push say what really happened.
        if action == .pause { state = "pause" }
        if action == .resume { state = "play" }
        publishLockScreen()
        let client = self.client
        Task { @MainActor [weak self] in
            do throws(DomovoiError) {
                try await client.send(method: "POST", path: MusicQueuePath.transport(action, room: host))
                await self?.readNowPlaying()
            } catch let trouble {
                guard let self else { return }
                self.toast = houseFailure(trouble) { MusicStrings.actionFailed(action.label, $0) }
                await self.readNowPlaying()
            }
        }
    }

    public func togglePause() {
        control(isPaused ? .resume : .pause)
    }

    // MARK: - the heartbeat

    /// One heartbeat, now. The loop calls it every `heartbeat_sec`; the tests
    /// and the end-to-end check call it directly.
    public func beat() async {
        guard phase == .listening else { return }
        if serverMoved { finish(saying: nil); return }
        let mine = generation
        let answer: ListenAlongAnswer
        let id = sessionDeviceID ?? deviceID()
        do throws(DomovoiError) {
            answer = try await client.post(
                ListenAlongPath.heartbeat, body: ListenAlongBodies.device(id), as: ListenAlongAnswer.self
            )
        } catch let trouble {
            guard generation == mine else { return }
            // A rotated household token: this phone may not listen any more.
            if case .refused = trouble {
                finish(saying: trouble.houseSentence ?? ListenAlongStrings.notListening)
            }
            // Anything else (a Wi-Fi blip, a restart) is tried again at the
            // next beat: the house keeps the phone for 60 s.
            return
        }
        guard generation == mine else { return }
        if answer.isListening {
            // Another stream that isn't the house's (R7-APP-2): taken as a
            // heartbeat with no answer, so the music here plays on as it was
            // and nothing of this answer is kept.
            if let raw = answer.streamURL, !raw.isEmpty, raw != streamURL, houseStream(raw) == nil { return }
            apply(answer)
            await readNowPlaying()
            return
        }
        // Not listening any more.
        if answer.reason == ListenAlongCode.reasonNotListening, !rejoinedOnce, let room {
            rejoinedOnce = true
            // Re-join once, silently: a refusal (the room stopped meanwhile)
            // ends it with the house's own sentence.
            await sendJoin(room, generation: mine, silently: true)
            return
        }
        let room = shownRoom ?? ""
        finish(saying: answer.message.flatMap { $0.isEmpty ? nil : $0 }
            ?? (answer.reason == ListenAlongCode.reasonNotListening
                ? ListenAlongStrings.notListening : ListenAlongStrings.stopped(room)))
    }

    private func startHeartbeat() {
        heartbeatTask?.cancel()
        let mine = generation
        let wait = self.wait
        heartbeatTask = Task { @MainActor [weak self] in
            while !Task.isCancelled {
                guard let period = self?.heartbeatSec else { return }
                do { try await wait(period) } catch { return }
                guard let self, self.generation == mine, self.phase == .listening else { return }
                await self.beat()
            }
        }
    }

    /// Read now-playing every ``ListenAlongRules/nowPlayingSec`` while
    /// listening (Android's poll): the first read lands before the stream has
    /// buffered, so the phone's delay is only measured by a later one. One
    /// loop per session: started by ``begin``, stopped only by
    /// ``finish(saying:)``. A hand-off doesn't touch it; each tick reads the
    /// current host and stream, and ``readNowPlaying`` drops an answer about
    /// one left.
    private func startNowPlayingPoll() {
        guard pollTask == nil else { return }
        let pollWait = self.pollWait
        pollEpoch &+= 1
        let epoch = pollEpoch
        pollTask = Task { @MainActor [weak self] in
            // Ends only when cancelled (``finish(saying:)``) or the model is
            // gone. A tick while the phone is moving to another room
            // (`.joining`) reads nothing and the loop goes on.
            // If the loop ever ends, free the slot so `begin` can start one,
            // but only if it is still this loop's: after `finish` and a new
            // `begin`, the slot belongs to the new loop.
            defer { if self?.pollEpoch == epoch { self?.pollTask = nil } }
            while !Task.isCancelled {
                do { try await pollWait(ListenAlongRules.nowPlayingSec) } catch { return }
                guard let self else { return }
                if self.phase != .listening { continue }
                await self.readNowPlaying()
            }
        }
    }

    /// Stop everything this model runs without telling the house: the tests'
    /// teardown, so no task outlives its test and no request is sent.
    func abandon() { finish(saying: nil) }

    // MARK: - the stream

    private func streamDropped() {
        guard phase == .listening, let raw = streamURL, let url = URL(string: raw) else { return }
        reconnectAttempt += 1
        reconnecting = true
        let delay = ListenAlongRules.reconnectDelaySec(attempt: reconnectAttempt)
        let mine = generation
        let wait = self.wait
        reconnectTask?.cancel()
        reconnectTask = Task { @MainActor [weak self] in
            do { try await wait(delay) } catch { return }
            guard let self, self.generation == mine, self.phase == .listening else { return }
            // The stream the house says now, which a hand-off may have moved.
            self.audio.start(URL(string: self.streamURL ?? "") ?? url)
        }
    }

    // MARK: - state changes

    private func begin(_ answer: ListenAlongAnswer, url: URL, joinedFrom room: String) {
        let wasListening = phase == .listening
        phase = .listening
        self.room = answer.roomID ?? room
        apply(answer, url: url, force: !wasListening)
        if !wasListening {
            engaged = true
            joinedServer = currentServer?()
            // The rule: joining pauses the phone's own playback.
            pauseLocal?()
            session.activate(.music)
            lockScreen?.handler = { [weak self] command, _ in self?.lockScreenCommand(command) }
            lockScreen?.setEnabled([.play, .pause, .togglePlayPause, .nextTrack, .previousTrack])
            if let events, eventSink == nil {
                eventSink = events.onStateEvent { [weak self] event in
                    guard event.type == "music.now_playing.changed" else { return }
                    Task { @MainActor in await self?.readNowPlaying() }
                }
            }
        }
        startHeartbeat()
        startNowPlayingPoll()
        publishLockScreen()
        Task { @MainActor [weak self] in await self?.readNowPlaying() }
    }

    /// The join's (or a heartbeat's) fields: the host, the state, the
    /// listeners, and a new stream when the music moved.
    private func apply(_ answer: ListenAlongAnswer, url given: URL? = nil, force: Bool = false) {
        let before = hostRoom
        if let host = answer.hostRoom, !host.isEmpty { hostRoom = host }
        if let state = answer.state { self.state = state }
        // Another room's player now: its song isn't known yet, and what was
        // heard of the last one is no help.
        if hostRoom != before && before != nil { forgetHeard() }
        listeners = answer.listeners
        heartbeatSec = ListenAlongRules.heartbeatSec(answer.heartbeatSec)
        let next = given ?? houseStream(answer.streamURL)
        if let next, force || next.absoluteString != streamURL {
            // A stream that replaces another is a hand-off (the very first one
            // of a session has no reading to forget).
            if streamURL != nil { forgetHeard() }
            streamURL = next.absoluteString
            reconnectAttempt = 0
            reconnecting = false
            audio.start(next)
        }
        // A read in flight is about the room (or stream) left: it is dropped
        // when it lands (``readNowPlaying``), and the poll's next tick reads
        // the new host.
        publishLockScreen()
    }

    /// `raw` as a stream this phone may play, or nil: the one check
    /// (``ListenAlongRules/houseStream(_:house:)``) against the house the
    /// listening began on, or, for a first join, the one the app talks to
    /// now. Every URL the audio is given passed it (a reconnect replays
    /// ``streamURL``, which did).
    private func houseStream(_ raw: String?) -> URL? {
        ListenAlongRules.houseStream(raw, house: joinedServer ?? currentServer?() ?? client.baseURL)
    }

    /// Back to idle, saying `message` when there is one.
    private func finish(saying message: String?) {
        let was = phase
        generation += 1
        heartbeatTask?.cancel(); heartbeatTask = nil
        pollTask?.cancel(); pollTask = nil
        reconnectTask?.cancel(); reconnectTask = nil
        if let eventSink, let events {
            events.removeStateEventSink(eventSink)
            self.eventSink = nil
        }
        if was == .listening || engaged {
            audio.stop()
            lockScreen?.publish(nil)
            lockScreen?.setEnabled([])
            lockScreen?.handler = nil
            session.deactivate()
            reclaimLockScreen?()
        }
        engaged = false
        phase = .idle
        room = nil
        hostRoom = nil
        streamURL = nil
        state = nil
        song = nil
        trackID = nil
        elapsedSec = nil
        forgetHeard()
        listeners = []
        reconnecting = false
        joinedServer = nil
        sessionDeviceID = nil
        if let message { toast = message }
    }

    // MARK: - now playing and the lock screen

    /// What the host plays, from `GET /api/music/now-playing`.
    public func readNowPlaying() async {
        guard phase == .listening, let host = hostRoom else { return }
        let mine = generation
        let stream = streamURL
        guard let rooms = try? await client.get("/api/music/now-playing", as: [NowPlayingRoom].self),
              generation == mine else { return }
        // A hand-off while this was being read (another room's player, or the
        // same room's stream replaced): it is about what was left, and none
        // of it is kept.
        guard hostRoom == host, streamURL == stream else { return }
        record(rooms, host: host)
        let hostCard = rooms.first { $0.roomID == host } ?? rooms.first { $0.roomID == room }
        guard let card = hostCard else { return }
        song = card.song
        trackID = card.trackID
        elapsedSec = card.elapsedSec
        if let state = card.state, state == "play" || state == "pause" { self.state = state }
        // The state is the house's (set above), for the reading's own.
        recordHeard(rooms, host: host)
        publishLockScreen()
    }

    /// Count one landed now-playing read. Its own synchronous method, so no
    /// in-place change of model state is made inside the `async` read after an
    /// `await` (see ``recordHeard(_:host:)``).
    private func record(_ rooms: [NowPlayingRoom], host: String) {
        reads &+= 1
    }

    /// Take the lyrics' reading of the host's own row (the room joined from
    /// may be on another song than the player the phone hears), sampling how
    /// far behind the phone is as the answer comes. Synchronous, like
    /// ``record(_:host:)``.
    private func recordHeard(_ rooms: [NowPlayingRoom], host: String) {
        guard let own = rooms.first(where: { $0.roomID == host }) else { return }
        let behind = lag.add(audio.aheadMs)
        heard = ListenHeardRules.next(
            before: heard, trackID: own.trackID, state: own.state ?? state ?? "pause",
            elapsedSec: own.elapsedSec, durationSec: own.song?.durationSec, behindSec: behind, nowMs: clock()
        )
    }

    private func forgetHeard() {
        heard = nil
        lag.reset()
    }

    private func publishLockScreen() {
        guard phase == .listening, let lockScreen else { return }
        let roomName = shownRoom ?? ""
        let title = song?.title.flatMap { $0.isEmpty ? nil : $0 } ?? ListenAlongStrings.listeningWith(roomName)
        lockScreen.publish(PlayerNowPlayingInfo(
            title: title,
            artist: ListenAlongStrings.lockScreenSubtitle(artist: song?.artist, room: roomName),
            album: nil,
            elapsedSec: max(elapsedSec ?? 0, 0),
            durationSec: song?.durationSec,
            rate: isPaused ? 0 : 1,
            artworkPath: trackID.map { PlayerArtwork.libraryPath(trackID: $0) },
            scrubbable: false
        ))
        let client = self.client
        lockScreen.attachArtwork(
            path: trackID.map { PlayerArtwork.libraryPath(trackID: $0) },
            absolute: { client.absolute($0) }
        )
    }

    private func lockScreenCommand(_ command: PlayerRemoteCommand) {
        switch command {
        case .play: control(.resume)
        case .pause: control(.pause)
        case .togglePlayPause: togglePause()
        case .nextTrack: control(.skip)
        case .previousTrack: control(.previous)
        case .changePlaybackPosition, .skipForward, .skipBackward, .changePlaybackRate:
            // Disabled: a room has no seek and no rate.
            break
        }
    }
}
