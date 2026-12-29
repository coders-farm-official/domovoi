import Foundation

/// The room itself: a phone speaking the satellite protocol on
/// `/v1/stream/{room}` the way a Pi does (satellite/client.py) —
/// `roommode/RoomEngine.kt`, split by concern:
///
/// - **The connection** (RoomEngineConnect.swift, one `Thread`): wait for
///   Wi-Fi; prove the core is the pinned one (``RoomIdentity``, before EVERY
///   connect); fetch the listening models; open the socket and send the hello
///   at once (the core closes a socket with no hello in 5 s); then either
///   `ready`, or a refusal the screen explains. Back off and try again. The
///   socket's frames — speech to the speaker, `end_capture`, volume, music,
///   drop-ins, wake-model pushes, the sound cache — are handled there too.
/// - **The listening thread** (RoomEngineListen.swift, one `Thread`, as
///   Android): reads 30 ms frames for good, runs the wake word on them,
///   acknowledges a wake (greeting or chime, dropping what the mic heard
///   under it), streams the capture with the core's pause hints
///   (``CaptureMachine``), waits for the reply and its follow-up, and relays
///   the mic during a drop-in.
/// - **Health** (RoomEngineHealth.swift): the minute's `health` frame and the
///   battery between minutes.
///
/// Not Android's `appOffer`: an iPhone's app comes from the App Store
/// (ROOMMODE-MAP D7).
public final class RoomEngine: RoomEngineControl, @unchecked Sendable {

    // MARK: - timings (RoomEngine.kt:1176-1188)

    public static let nudgeFloorMS: Int64 = 10_000
    /// `ready.features`: a wake while a call is opening is acted on (PC #268).
    public static let hangUpWhileOpening = "hang_up_while_opening"
    public static let replyTimeoutMS: Int64 = 60_000
    /// A socket the core accepted but never finished with `ready` is given
    /// up after this (the Pi satellite's `ready_deadline_sec`, PR #218).
    public static let readyDeadlineMS: Int64 = 120_000
    public static let healthIntervalMS: Int64 = 60_000
    /// 210 ms of mic dropped after the acknowledgement (the Pi's tail).
    public static let ackTailFrames = 7

    /// A drop-in is taken only on a phone with an echo canceller, and only
    /// when the core says the call is full duplex.
    public static func acceptsDropin(echoCanceller: Bool, fullDuplex: Bool) -> Bool {
        echoCanceller && fullDuplex
    }

    // MARK: - parts

    let parts: RoomEngineParts
    let models: RoomModels
    let sounds: RoomSounds
    var store: any RoomKeeping { parts.store }

    /// The session state the socket's thread writes and the listening and
    /// connect threads read (Android's `@Volatile` fields), behind one lock.
    struct Shared {
        var running = false
        var run = 0
        var micRelease: (@Sendable () -> Void)?

        // the connection
        var socket: (any RoomSocket)?
        var features: Set<String> = []
        var ready = false
        var roomVoice: String?
        var readyAt: Int64 = 0
        var downSince: Int64 = 0
        var reconnects = 0
        var sessionGen = 0
        var outcome: RoomOneShot<String>?
        var closed: RoomOneShot<Bool>?
        var checkNow = 0
        var wifiUp = false

        // the turn
        var phase = RoomPhase.listening
        var muted = false
        /// How many times Mute was tapped on: a turn that began before one is
        /// over, though the phone was unmuted again (``RoomEngine/muteHit(_:)``).
        var muteCount = 0
        /// A wake's turn is in hand (claim wait, greeting, capture, wait for
        /// the reply): late audio of a reply closed by its deadline does not
        /// reopen the speaker meanwhile.
        var inTurn = false
        var captureUtt: Int?
        var endCaptureFor: Int?
        /// One turn per wake word (``WakeClaim``): the room says `claim`
        /// (`ready.room`, the `room` frame), and the claim the capture in
        /// progress owns its turn by.
        var roomClaim = false
        var captureClaim: Int?
        var responseStarts = 0
        var captureMark = 0
        var acceptingAudio = false
        var responseEndSeen = false
        var expectFollowup = false
        var pendingMusic: String?
        /// The host this session dialed (the enrolled core's address,
        /// looked up): the core points music streams at it.
        var dialedHost: String?
        var inCall = false
        /// The speaker is on the call's 16 kHz track (not a reply's).
        var callTrack = false
        var callPeer: String?
        var wantModels: (gen: Int, files: RoomModelFiles)?
        /// The wake word whose model the listening thread has loaded, for the
        /// health frame's `wake_word` (nil until one loads, or after a load
        /// failed). `RoomEngine.kt` `loadedWake`.
        var loadedWake: String?
        /// Every word the loaded ears run, main word first (1.4.0); nil
        /// until one loads, or after a load failed.
        var loadedWakeWords: [String]?
        /// The `wantModels` generation the listening thread last took (loaded
        /// or failed); a newer one is waiting to load.
        var loadedGen = 0
        var modelsGen = 0
        var wakeWord = RoomWakeSettings.defaultWakeWord
        var wakeThreshold = RoomWakeSettings.defaultThreshold
        /// The room's other words, as pushed (at most the phone's limit
        /// less one).
        var wakeExtras: [RoomWakeWord] = []
        /// What this session's hello said the room listens for.
        var helloWords: [String]?
        /// The session is being closed to say a new hello (the words that
        /// loaded changed): the connect loop dials again at once.
        var rehello = false
        /// The last turn went wrong: the next wake waits out the cooldown.
        var quietNextWake = false

        /// The last quiet stream's claim and when it began (the engine's
        /// clock), for a mute after it (``WakeClaim/muteQuietFrame(claim:sinceMS:)``).
        var lastQuiet: (claim: Int, at: Int64, house: String)?
        /// A mute the house may not have heard (offline, or a dead socket).
        var lateMute = WakeClaim.LateMute()
        /// The house this run dials, as ``RoomEngine/houseKey(_:)`` names it.
        var house: String?

        // health
        var lastFrameAt: Int64 = 0
        var framesThisMinute = 0
        var healthSeq = 0
        var lastFacts: RoomHealthSample.Facts?
        var batteryRetry = false
        var lastCPU: Double = 0
        var lastCPUAt: Int64 = 0
    }

    let shared = RoomLock(Shared())

    /// The wake claims of this session (``WakeClaim``): the listening thread
    /// opens and awaits them, the socket's thread answers them.
    let claims = WakeClaimBook()
    /// Closes a reply the house never finishes (``ReplyWatch``).
    let replyWatch: ReplyWatch
    /// Held across "check Mute, then send an audio frame" and across "set
    /// Mute, then send its cancel", so no audio frame follows the cancel.
    /// Taken before ``shared``, never inside it.
    let sendLock = NSLock()
    /// Package-test seams: run on the listening thread at one point of a
    /// turn, so a test can land a mute or a call at exactly that point. Both
    /// nil in production.
    struct Seams {
        /// Just before the turn goes on to its greeting (after the claim).
        var afterWake: (@Sendable () -> Void)?
        /// After the greeting's mute check, before the capture loop.
        var afterGreeting: (@Sendable () -> Void)?
        /// After the turn's Mute count was taken and just before the
        /// `wake_claim` goes out: a test lands a Mute in that window.
        var beforeClaim: (@Sendable () -> Void)?
        /// Just before the trigger `utterance_start` goes out.
        var beforeUtteranceStart: (@Sendable () -> Void)?
    }
    let seams = RoomLock(Seams())

    /// Sleeps that `stop()`, Wi-Fi and "check now" wake.
    let waiter = NSCondition()

    let worker = DispatchQueue(label: "room-worker", qos: .utility)
    /// The drop-in's wait for its announcement runs here, never behind the
    /// worker's downloads (``DropinAfterReply``'s 8 s cap must be the cap).
    let dropinQueue = DispatchQueue(label: "room-dropin-wait", qos: .userInitiated)
    let clipQueue = DispatchQueue(label: "room-clips", qos: .userInitiated)
    let healthQueue = DispatchQueue(label: "room-health", qos: .utility)

    private struct Watchers {
        var conts: [Int: AsyncStream<RoomStatus>.Continuation] = [:]
        var next = 0
        var status: RoomStatus
    }

    private let watchers: RoomLock<Watchers>

    private struct Threads {
        var listenDone: DispatchSemaphore?
        var connectDone: DispatchSemaphore?
        var healthTimer: DispatchSourceTimer?
        var battery: Task<Void, Never>?
        var source: (any RoomPCMSource)?
    }

    private let threads = RoomLock(Threads())

    /// A `dropin_start` marked `await_ready` waits here for the reply that
    /// announced it; its lock guards the call state. Set once, in `init`.
    private(set) var dropin: DropinAfterReply!

    let batteryReporter = RoomBatteryReporter()

    /// The room display's feed (RoomEngineDisplay.swift).
    let displayChannel = RoomDisplayChannel()
    /// Artwork fetches, off the socket's and the worker's threads.
    let artQueue = DispatchQueue(label: "room-art", qos: .utility)

    // MARK: - making one

    /// The room with everything injectable: a package test's (fake transport,
    /// HTTP, clock, speaker), and what ``live(store:ears:pcm:device:directory:acquireMic:micRefusal:)``
    /// fills with the real parts.
    public init(parts: RoomEngineParts) {
        self.parts = parts
        replyWatch = ReplyWatch(now: parts.clock)
        models = RoomModels(directory: parts.directory.appendingPathComponent("models"), book: parts.store)
        sounds = RoomSounds(directory: parts.directory.appendingPathComponent("sounds"), store: parts.store)
        let muted = parts.store.muted
        watchers = RoomLock(Watchers(status: RoomStatus(link: .connecting, muted: muted)))
        shared.withLock {
            $0.muted = muted
            $0.wakeWord = parts.store.wakeWord
            $0.wakeThreshold = parts.store.wakeThreshold
            $0.wakeExtras = Self.capped(parts.store.wakeExtras, max: parts.wakeWordsMax)
        }
        parts.speaker.bind(onIdle: { [weak self] in self?.onSpeakerIdle() })
        parts.music.bind(
            onReady: { [weak self] in _ = self?.send(RoomProtocol.musicReady) },
            onFailed: { [weak self] url, reason, attempts in
                guard let self else { return }
                if self.features.contains("music_failed") {
                    self.send(RoomProtocol.musicFailed(streamURL: url, reason: reason, attempts: attempts))
                }
                self.update { $0.musicPlaying = false }
            }
        )
        let music = parts.music
        parts.gain.follow { music.setGain($0) }
        let dropinQueue = self.dropinQueue
        dropin = DropinAfterReply(
            // A reply arriving or playing; a call's own track is not one.
            stillPlaying: { [weak self] in self?.replyPlaying() ?? false },
            sendReady: { [weak self] in _ = self?.send(RoomProtocol.dropinReady) },
            now: parts.clock,
            launch: { work in dropinQueue.async { work() } },
            pause: { ms in Thread.sleep(forTimeInterval: Double(ms) / 1000) }
        )
    }

    /// The real room: the household-token-free client, the room socket, the
    /// model and sound sync under `directory` (Application Support/room,
    /// excluded from backups), the speaker and the given microphone.
    ///
    /// `acquireMic` takes the phone's one microphone for room mode and
    /// returns its release, or nil with `micRefusal` saying why — R3 wires
    /// them to `PlayerMicArbiter` (`.roomMode`). Closures, not the arbiter by
    /// name, because this folder stays iOS-15-clean and the arbiter uses
    /// `Mutex` (ROOMMODE-MAP §6.0).
    public static func live(
        store: any RoomKeeping,
        ears: any RoomEarsLoading = OnnxRoomEarsLoader(),
        pcm: @escaping RoomPCMSourceMaking,
        device: any RoomDeviceFacts,
        directory: URL,
        acquireMic: @escaping @Sendable () -> (@Sendable () -> Void)?,
        micRefusal: @escaping @Sendable () -> String?,
        formFactor: RoomFormFactor = .phone
    ) -> RoomEngine {
        let network = RoomNetwork()
        let gain = RoomGain()
        #if os(iOS)
        let graph = RoomAudioGraph.shared
        gain.follow { graph.setGain($0) }
        let speaker = RoomSpeaker(output: RoomGraphSpeakerOutput(graph: graph))
        let clips: any RoomClipPlaying = RoomGraphClips(graph: graph)
        let session: any RoomAudioSessionHooks = RoomGraphSession(graph: graph)
        // An iPhone's voice processing is always there.
        let echoCanceller = true
        #else
        let speaker = RoomSpeaker(output: RoomSilentSpeakerOutput())
        let clips: any RoomClipPlaying = RoomSilentClips()
        let session: any RoomAudioSessionHooks = RoomNoAudioSession()
        let echoCanceller = false
        #endif
        return RoomEngine(parts: RoomEngineParts(
            store: store, ears: ears, pcm: pcm, device: device, directory: directory,
            acquireMic: acquireMic, micRefusal: micRefusal,
            http: network, transport: network, wifi: RoomWifiWatch(),
            speaker: speaker, clips: clips, music: RoomMusic(), gain: gain, audio: session,
            echoCanceller: echoCanceller, formFactor: formFactor
        ))
    }

    // MARK: - the status

    public var status: RoomStatus { watchers.withLock { $0.status } }

    public func statusUpdates() -> AsyncStream<RoomStatus> {
        AsyncStream { continuation in
            let id: Int = watchers.withLock { w in
                w.next += 1
                w.conts[w.next] = continuation
                continuation.yield(w.status)
                return w.next
            }
            continuation.onTermination = { [weak self] _ in
                _ = self?.watchers.withLock { $0.conts.removeValue(forKey: id) }
            }
        }
    }

    /// Changes the status and tells every watcher (only when it changed).
    func update(_ change: (inout RoomStatus) -> Void) {
        watchers.withLock { w in
            var s = w.status
            change(&s)
            guard s != w.status else { return }
            w.status = s
            for c in w.conts.values { c.yield(s) }
        }
    }

    // MARK: - control

    var running: Bool { shared.withLock { $0.running } }
    var features: Set<String> { shared.withLock { $0.features } }
    var ready: Bool { shared.withLock { $0.ready } }
    var inCall: Bool { shared.withLock { $0.inCall } }
    /// A call is open, or its `dropin_start` has been taken and the call is
    /// waiting for its announcement to play out (`await_ready`, at most
    /// ``DropinAfterReply/capMS``). Lock-free of the drop-in's own lock (which
    /// is held across a socket send): ``DropinAfterReply/waiting`` is read
    /// FIRST and clears only after ``enterCall(peer:sampleRate:)`` has set
    /// `inCall`, so a call that opens at this moment is never missed. An
    /// ordinary wake starts no capture from here on; only the in-call wake
    /// (``callCommand(_:_:wakeScore:wakeWord:)``) does.
    var callOpening: Bool { dropin.waiting || inCall }
    var muted: Bool { shared.withLock { $0.muted } }
    var phase: RoomPhase { shared.withLock { $0.phase } }
    var now: Int64 { parts.clock() }

    @discardableResult
    public func start() -> Bool {
        if running { return true }
        guard let enrol = store.enrolment, store.pairingToken() != nil else {
            update { $0.link = .offline(reason: "this phone is not set up as a room") }
            return false
        }
        guard let release = parts.acquireMic() else {
            let why = parts.micRefusal() ?? "the microphone is in use"
            update { $0.link = .offline(reason: why) }
            return false
        }
        let run: Int = shared.withLock { s in
            s.running = true
            s.run += 1
            s.micRelease = release
            s.downSince = parts.clock()
            s.muted = store.muted
            if s.house != Self.houseKey(enrol) {
                s.lastQuiet = nil
                s.lateMute = WakeClaim.LateMute()
            }
            s.house = Self.houseKey(enrol)
            s.wakeWord = store.wakeWord
            s.wakeThreshold = store.wakeThreshold
            s.wakeExtras = Self.capped(store.wakeExtras, max: parts.wakeWordsMax)
            s.lastCPUAt = parts.clock() - parts.device.processUptimeSeconds() * 1000
            s.lastCPU = 0
            return s.run
        }
        let muted = store.muted
        update {
            $0.link = .connecting
            $0.muted = muted
            $0.stoppedByIOS = nil
        }
        _ = parts.audio.activate()
        parts.wifi.start { [weak self] up in
            guard let self else { return }
            self.shared.withLock { $0.wifiUp = up }
            self.poke()
        }
        let connectDone = DispatchSemaphore(value: 0)
        let listenDone = DispatchSemaphore(value: 0)
        threads.withLock {
            $0.connectDone = connectDone
            $0.listenDone = listenDone
        }
        let connect = Thread { [self] in
            // What is already here listens at once, before the server answers
            // (re-hashed off the main thread).
            let words = configuredWakeWords()
            if let files = models.local(words) {
                shared.withLock { s in
                    if s.wantModels == nil {
                        s.modelsGen += 1
                        s.wantModels = (s.modelsGen, files)
                    }
                }
            }
            connectLoop(enrol, run: run)
            connectDone.signal()
        }
        connect.name = "room-connect"
        connect.qualityOfService = .utility
        connect.start()

        let listen = Thread { [self] in
            listenLoop(run: run)
            listenDone.signal()
        }
        listen.name = "room-listen"
        listen.qualityOfService = .userInitiated
        listen.start()

        startHealth(run: run)
        return true
    }

    public func stop() {
        let release: (@Sendable () -> Void)? = shared.withLock { s in
            guard s.running else { return nil }
            s.running = false
            let r = s.micRelease
            s.micRelease = nil
            return r ?? {}
        }
        guard let release else { return }
        // A quiet stream or a mute of this run says nothing to a later one.
        shared.withLock { s in
            s.lastQuiet = nil
            s.lateMute = WakeClaim.LateMute()
        }
        // A call still waiting for its announcement never opens now.
        dropin.cancel()
        poke()
        stopHealth()
        let (socket, source, listenDone, connectDone) = (
            shared.withLock { s -> (any RoomSocket)? in
                let w = s.socket
                s.socket = nil
                return w
            },
            threads.withLock { $0.source },
            threads.withLock { $0.listenDone },
            threads.withLock { $0.connectDone }
        )
        socket?.close()
        // Wake a read blocked on the microphone; the thread closes it.
        source?.stop()
        _ = listenDone?.wait(timeout: .now() + 2)
        _ = connectDone?.wait(timeout: .now() + 2)
        threads.withLock {
            $0.listenDone = nil
            $0.connectDone = nil
            $0.source = nil
        }
        replyWatch.end()
        replyWatch.beats = false
        parts.speaker.stop()
        parts.music.stop()
        let wasInCall: Bool = dropin.exclusive {
            dropin.cancel()
            return shared.withLock { s -> Bool in
                let was = s.inCall
                s.inCall = false
                s.callTrack = false
                s.callPeer = nil
                return was
            }
        }
        _ = wasInCall
        claims.abort()
        shared.withLock { s in
            s.ready = false
            s.features = []
            s.roomClaim = false
            s.pendingMusic = nil
            s.acceptingAudio = false
            s.phase = .listening
        }
        parts.wifi.stop()
        parts.audio.deactivate()
        release()
        update {
            $0.phase = .listening
            $0.micLive = false
            $0.micOpen = false
            $0.musicPlaying = false
            $0.peerRoom = nil
            $0.listenIn = false
            $0.listener = nil
        }
        let conts = watchers.withLock { w -> [AsyncStream<RoomStatus>.Continuation] in
            let c = Array(w.conts.values)
            w.conts = [:]
            return c
        }
        for c in conts { c.finish() }
        displayChannel.finish()
    }

    /// The house an enrolment names: a mute is only ever said to the house it
    /// was made under.
    static func houseKey(_ e: RoomEnrolment) -> String {
        "\(e.coreURL)|\(e.roomID)|\(e.fingerprint)"
    }

    public func setMuted(_ on: Bool) {
        // Muted first: the listening thread asks before every audio frame
        // it sends (``RoomEngine/quietListen(_:_:claim:decision:)``,
        // ``RoomEngine/callFrame(_:_:)``, ``RoomEngine/capture(_:_:trigger:ack:wakeMS:preSpeech:wakeScore:wakeWord:claim:inCallCommand:)``),
        // so no audio frame follows the cancel that tells the house of it.
        sendLock.lock()
        // Saved first, inside the lock: two taps never leave the saved state
        // and the engine's disagreeing, and a `start()` in between reloads
        // the new value, never a stale one over `s.muted`. (Lock order:
        // sendLock, then shared; the store takes neither.)
        store.setMuted(on)
        shared.withLock { s in
            s.muted = on
            if on { s.muteCount += 1 }
        }
        if on { muteQuietStream() }
        // Still under the send lock: the frame says the Mute as it is now,
        // and a `ready` landing at the same time says it after this one.
        sendMicState()
        sendLock.unlock()
        update {
            $0.muted = on
            if on { $0.micLive = false }
        }
    }

    /// The Mute as it is now, to a house that said `mic_state` in its
    /// `ready.features` and only on a session it has accepted. Read at the
    /// moment of sending, never carried from an earlier one. The caller holds
    /// ``sendLock``, so two of these never cross.
    func sendMicState() {
        // The socket is read in the same block as `ready` and `features`, so
        // a reconnect between the reads can't send to a socket the house has
        // not accepted.
        let (muted, socket): (Bool, (any RoomSocket)?) = shared.withLock { s in
            (s.muted, s.ready && s.features.contains(RoomProtocol.micStateAbility) ? s.socket : nil)
        }
        guard let socket else { return }
        _ = socket.sendText(RoomProtocol.text(RoomProtocol.micState(muted: muted)))
    }

    enum GuardedSend { case sent, failed, muted }

    /// A frame that tells the house this phone's microphone is open (a
    /// `wake_claim`, a trigger `utterance_start`): sent under ``sendLock``
    /// only if the phone is not muted now and no Mute was tapped since
    /// `mutes` (the turn's count). Then the Mute is said again, so the
    /// house's last word is always the current one (it takes these frames as
    /// proof of an open microphone).
    func sendUnlessMuted(_ frame: RoomProtocol.Frame, mutes: Int) -> GuardedSend {
        sendLock.lock()
        defer { sendLock.unlock() }
        let muted = shared.withLock { $0.muted || $0.muteCount != mutes }
        if muted { return .muted }
        let ok = send(frame)
        if ok { sendMicState() }
        return ok ? .sent : .failed
    }

    /// `frame`, then the Mute as it is now: for what says the microphone
    /// stopped (`capture_cancel`, `quiet_end`), which a late `muted` one
    /// would otherwise leave the house believing after an unmute.
    @discardableResult
    func sendThenMicState(_ frame: RoomProtocol.Frame) -> Bool {
        sendLock.lock()
        defer { sendLock.unlock() }
        let ok = send(frame)
        if ok { sendMicState() }
        return ok
    }

    /// A mute after a quiet stream already over, whose turn may still be
    /// running: the house is told to use none of it (`capture_cancel {claim,
    /// muted}`, within 60 s of the stream). Sent from here, and kept for one
    /// more send right after the next `ready` (offline, or a dead socket).
    func muteQuietStream() {
        let now = parts.clock()
        let frame: RoomProtocol.Frame? = shared.withLock { s in
            let last = s.lastQuiet
            s.lastQuiet = nil
            // The house the stream was made under, not the one enrolled now.
            return s.lateMute.mute(claim: last?.claim, sinceMS: now - (last?.at ?? now), now: now, house: last?.house ?? "")
        }
        if let frame { send(frame) }
    }

    /// "Check now" while waiting for approval: one retry, at most every 10 s.
    public func retryNow() {
        shared.withLock { $0.checkNow += 1 }
        poke()
    }

    /// The words the room is set to run, main word first, at most this
    /// phone's limit (what a model sync fetches and the ears load).
    func configuredWakeWords() -> [String] {
        let max = parts.wakeWordsMax
        return shared.withLock { s in
            RoomWakeWords.configured(main: s.wakeWord, extras: s.wakeExtras, max: max)
        }
    }

    /// What the hello says the room listens for
    /// (``RoomWakeWords/reported(main:pending:loaded:)``). Under the lock.
    static func reportedWords(_ s: Shared) -> [String] {
        let pending = s.wantModels.flatMap { $0.gen != s.loadedGen ? $0.files.wakeKeys : nil }
        return RoomWakeWords.reported(main: s.wakeWord, pending: pending, loaded: s.loadedWakeWords)
    }

    /// `extras` as this phone keeps them: at most its limit less one.
    static func capped(_ extras: [RoomWakeWord], max: Int) -> [RoomWakeWord] {
        Array(extras.prefix(Swift.max(0, Swift.min(max, RoomWakeWords.maxPerRoom) - 1)))
    }

    /// Hands the listening thread these models, as a verified sync would
    /// (the package tests' seam: their fake ears have no pinned files).
    func useModels(_ files: RoomModelFiles) {
        shared.withLock { s in
            s.modelsGen += 1
            s.wantModels = (s.modelsGen, files)
        }
    }

    // MARK: - helpers the other files share

    /// Wakes every interruptible sleep.
    func poke() {
        waiter.lock()
        waiter.broadcast()
        waiter.unlock()
    }

    /// Sleeps `ms`, or until `stop()` (or `until` turns true). False when
    /// the room stopped.
    @discardableResult
    func sleep(_ ms: Int64, run: Int, until: (() -> Bool)? = nil) -> Bool {
        let deadline = Date().addingTimeInterval(Double(max(0, ms)) / 1000)
        waiter.lock()
        defer { waiter.unlock() }
        while isRunning(run) {
            if let until, until() { return true }
            if !waiter.wait(until: deadline) { return isRunning(run) }
        }
        return false
    }

    func isRunning(_ run: Int) -> Bool {
        shared.withLock { $0.running && $0.run == run }
    }

    /// The mic source the listening thread has open, so `stop()` can end a
    /// blocked read.
    func track(_ source: any RoomPCMSource) {
        threads.withLock { $0.source = source }
    }

    func setPhase(_ p: RoomPhase) {
        shared.withLock { $0.phase = p }
        update { if $0.phase != p { $0.phase = p } }
    }

    /// Sends `frame` if a session is up and the core understands it.
    @discardableResult
    func send(_ frame: RoomProtocol.Frame) -> Bool {
        let (socket, features) = shared.withLock { ($0.socket, $0.features) }
        guard let socket else { return false }
        guard RoomProtocol.maySend(frame, features: features) else { return false }
        return socket.sendText(RoomProtocol.text(frame))
    }

    /// One frame of PCM16, little-endian, as the core reads it.
    /// `mutes`: the turn's (or call's) Mute count, when it has one: a Mute
    /// since then is a mute here too, though the phone is unmuted again.
    /// Muted, nothing is sent and the answer says so (``AudioSend/muted``):
    /// its caller treats it as it treats its own mute path, whose cancel is
    /// already on its way (the check is not a failure, so `capture()` does not
    /// drop the turn without a cancel).
    @discardableResult
    func sendAudio(_ frame: [Int16], _ n: Int, mutes: Int? = nil) -> AudioSend {
        sendLock.lock()
        defer { sendLock.unlock() }
        // Never before the core's `ready`: no audio goes to a socket the core
        // has not accepted, a call or a turn.
        let (socket, muted): ((any RoomSocket)?, Bool) = shared.withLock { s in
            (s.ready ? s.socket : nil, s.muted || (mutes.map { $0 != s.muteCount } ?? false))
        }
        if muted { return .muted }
        guard let socket else { return .failed }
        var bytes = [UInt8](repeating: 0, count: n * 2)
        for i in 0..<n {
            let v = UInt16(bitPattern: frame[i])
            bytes[2 * i] = UInt8(v & 0xFF)
            bytes[2 * i + 1] = UInt8(v >> 8)
        }
        return socket.sendBinary(Data(bytes)) ? .sent : .failed
    }

    enum AudioSend { case sent, failed, muted }

    /// A reply arriving or playing (a call's own track is not one).
    func replyPlaying() -> Bool {
        let (accepting, callTrack) = shared.withLock { ($0.acceptingAudio, $0.callTrack) }
        return accepting || (parts.speaker.active && !callTrack)
    }

    // MARK: - health thread plumbing (RoomEngineHealth.swift fills it)

    func setHealthTimer(_ timer: DispatchSourceTimer?, battery: Task<Void, Never>?) {
        threads.withLock {
            $0.healthTimer = timer
            $0.battery = battery
        }
    }

    func stopHealth() {
        let (timer, battery) = threads.withLock { t -> (DispatchSourceTimer?, Task<Void, Never>?) in
            let r = (t.healthTimer, t.battery)
            t.healthTimer = nil
            t.battery = nil
            return r
        }
        timer?.cancel()
        battery?.cancel()
    }
}

// MARK: - the parts

/// The audio session around the room (ROOMMODE-MAP §4: one owner, one
/// session).
public protocol RoomAudioSessionHooks: Sendable {
    /// The room's session, active. False when iOS refused (the microphone's
    /// retries then try again).
    func activate() -> Bool
    func deactivate()
}

/// No session at all: a Mac, and the package tests.
public struct RoomNoAudioSession: RoomAudioSessionHooks {
    public init() {}
    public func activate() -> Bool { true }
    public func deactivate() {}
}

#if os(iOS)
/// The graph's session.
public struct RoomGraphSession: RoomAudioSessionHooks {
    let graph: RoomAudioGraph
    public init(graph: RoomAudioGraph = .shared) { self.graph = graph }
    public func activate() -> Bool { graph.activate() }
    public func deactivate() { graph.deactivate() }
}
#endif

/// Everything a room is made of. ``RoomEngine/live(store:ears:pcm:device:directory:acquireMic:micRefusal:)``
/// fills it with the real parts; a package test with its own.
public struct RoomEngineParts: Sendable {
    public var store: any RoomKeeping
    public var ears: any RoomEarsLoading
    public var pcm: RoomPCMSourceMaking
    public var device: any RoomDeviceFacts
    public var directory: URL
    public var acquireMic: @Sendable () -> (@Sendable () -> Void)?
    public var micRefusal: @Sendable () -> String?
    public var http: any RoomHTTP
    public var transport: any RoomSocketTransport
    public var wifi: any RoomWifiWatching
    public var speaker: any RoomSpeaking
    public var clips: any RoomClipPlaying
    public var music: any RoomMusicPlaying
    public var gain: RoomGain
    public var audio: any RoomAudioSessionHooks
    /// The phone can cancel its own echo (an iPhone always can): it takes
    /// drop-ins, and says `full_duplex` and `dropin_ready`.
    public var echoCanceller: Bool
    /// How many wake words this phone runs at once (its hello's
    /// `wake_words_max`, 1.4.0): ``RoomWakeWords/deviceMax(physicalMemory:)``.
    public var wakeWordsMax: Int
    /// Phone or tablet: the hello's `form_factor` (1.5.0).
    public var formFactor: RoomFormFactor
    /// Monotonic milliseconds.
    public var clock: @Sendable () -> Int64
    /// Wall seconds (the health frame's `ts`).
    public var wall: @Sendable () -> Double
    public var healthIntervalMS: Int64
    /// A host name's addresses (``RoomResolver/system``): what a named
    /// plain-http server is dialled at (``RoomIdentity/dialBase(_:resolve:)``).
    public var resolve: @Sendable (String) -> [String]
    /// How long a wake claim waits for its `wake_grant` before the phone
    /// owns the turn (``WakeClaim/failOpenMS``, the contract's 150 ms). Only
    /// a test sets another.
    public var claimWaitMS: Int64
    /// How long a socket may stay open without the core's `ready` before the
    /// phone gives it up and dials again (the Pi satellite's
    /// `[health] ready_deadline_sec`, 120 s; 0 or less is off). Only a test
    /// sets another.
    public var readyDeadlineMS: Int64

    public init(
        store: any RoomKeeping,
        ears: any RoomEarsLoading,
        pcm: @escaping RoomPCMSourceMaking,
        device: any RoomDeviceFacts,
        directory: URL,
        acquireMic: @escaping @Sendable () -> (@Sendable () -> Void)?,
        micRefusal: @escaping @Sendable () -> String?,
        http: any RoomHTTP,
        transport: any RoomSocketTransport,
        wifi: any RoomWifiWatching,
        speaker: any RoomSpeaking,
        clips: any RoomClipPlaying = RoomSilentClips(),
        music: any RoomMusicPlaying,
        gain: RoomGain = RoomGain(),
        audio: any RoomAudioSessionHooks = RoomNoAudioSession(),
        echoCanceller: Bool,
        wakeWordsMax: Int = RoomWakeWords.deviceMax(),
        formFactor: RoomFormFactor = .phone,
        clock: @escaping @Sendable () -> Int64 = RoomClock.monotonicMS,
        wall: @escaping @Sendable () -> Double = RoomClock.wallSeconds,
        healthIntervalMS: Int64 = RoomEngine.healthIntervalMS,
        resolve: @escaping @Sendable (String) -> [String] = RoomResolver.system,
        claimWaitMS: Int64 = WakeClaim.failOpenMS,
        readyDeadlineMS: Int64 = RoomEngine.readyDeadlineMS
    ) {
        self.store = store
        self.ears = ears
        self.pcm = pcm
        self.device = device
        self.directory = directory
        self.acquireMic = acquireMic
        self.micRefusal = micRefusal
        self.http = http
        self.transport = transport
        self.wifi = wifi
        self.speaker = speaker
        self.clips = clips
        self.music = music
        self.gain = gain
        self.audio = audio
        self.echoCanceller = echoCanceller
        self.wakeWordsMax = min(max(wakeWordsMax, 1), RoomWakeWords.maxPerRoom)
        self.formFactor = formFactor
        self.clock = clock
        self.wall = wall
        self.healthIntervalMS = healthIntervalMS
        self.resolve = resolve
        self.claimWaitMS = claimWaitMS
        self.readyDeadlineMS = readyDeadlineMS
    }
}

/// A host name's numeric addresses, from the system resolver.
public enum RoomResolver {
    public static let system: @Sendable (String) -> [String] = { host in
        var hints = addrinfo()
        hints.ai_family = AF_UNSPEC
        hints.ai_socktype = SOCK_STREAM
        var list: UnsafeMutablePointer<addrinfo>?
        guard getaddrinfo(host, nil, &hints, &list) == 0, let first = list else { return [] }
        defer { freeaddrinfo(first) }
        var out: [String] = []
        var node: UnsafeMutablePointer<addrinfo>? = first
        while let n = node {
            var name = [CChar](repeating: 0, count: Int(NI_MAXHOST))
            if let addr = n.pointee.ai_addr,
               getnameinfo(addr, n.pointee.ai_addrlen, &name, socklen_t(name.count), nil, 0, NI_NUMERICHOST) == 0 {
                let text = String(cString: name)
                if !out.contains(text) { out.append(text) }
            }
            node = n.pointee.ai_next
        }
        return out
    }
}

/// A value that arrives once, waited for on a thread (Kotlin's
/// `CompletableDeferred`).
final class RoomOneShot<T: Sendable>: @unchecked Sendable {
    private let cond = NSCondition()
    private var value: T?

    func complete(_ v: T) {
        cond.lock()
        if value == nil {
            value = v
            cond.broadcast()
        }
        cond.unlock()
    }

    var isCompleted: Bool {
        cond.lock()
        defer { cond.unlock() }
        return value != nil
    }

    /// The value, or nil once `keepWaiting` says to give up (checked every
    /// 100 ms).
    func wait(while keepWaiting: () -> Bool) -> T? {
        cond.lock()
        defer { cond.unlock() }
        while value == nil {
            if !keepWaiting() { return nil }
            _ = cond.wait(until: Date().addingTimeInterval(0.1))
        }
        return value
    }
}
