import Foundation

// The listening thread — `RoomEngine.kt:693-1058`. One `Thread`, as Android:
// it owns the microphone (through ``RoomMic``, so Mute is honoured within a
// frame in every state), the ears, the wake gate and the capture machine.

/// What only the listening thread touches.
final class RoomListening {
    let run: Int
    let mic: RoomMic
    var frame = [Int16](repeating: 0, count: RoomAudioFrame.samples)
    var ears: (any RoomEars)?
    var earsGen = 0
    /// The words the ears run, main word first (1.4.0), one per score.
    var words: [String] = []
    /// One wake gate per word (rebuilt when a threshold changes).
    var gates: WakeGateSet?
    /// The peak score of the wake that opened the next turn.
    var wakePeak: Float?
    /// The word that opened the next turn (its `utterance_start.wake_word`).
    var wakeFired: String?
    var uttSeq = 0
    /// ``RoomEngine/Shared/muteCount`` when the turn in hand began: a Mute
    /// since then ends it, though the phone was unmuted again.
    var mutes = 0
    /// The drop-in relay's Mute count was taken for the call in hand.
    var inCallSeen = false
    /// The levels (dBFS) of the last frames heard while listening, newest
    /// last: what a wake claim's floor is made of (``WakeClaim/floorDbfs(_:)``).
    var preWake: [Double] = []

    init(run: Int, mic: RoomMic) {
        self.run = run
        self.mic = mic
    }

    /// The first `n` samples of the frame.
    func slice(_ n: Int) -> [Int16] {
        n >= frame.count ? frame : Array(frame[0..<max(0, n)])
    }
}

enum RoomCaptureOutcome: Equatable { case sent, abandoned, dropped, cancelled }

extension RoomEngine {

    func listenLoop(run: Int) {
        let make = parts.pcm
        let mic = RoomMic(
            source: { [weak self] in
                let s = make()
                self?.track(s)
                return s
            },
            muted: { [weak self] in self?.muted ?? true },
            onOpenChanged: { [weak self] open in self?.update { $0.micOpen = open } },
            mutes: { [weak self] in self?.shared.withLock { $0.muteCount } ?? 0 }
        )
        let l = RoomListening(run: run, mic: mic)
        defer {
            mic.close()
            l.ears = nil
        }
        while isRunning(run) {
            // A reply the house never finished is closed here (every frame,
            // and while a turn waits): ``closeStaleReply()``.
            closeStaleReply()
            loadEarsIfWanted(l)
            // The words that loaded changed: a new hello says so (between
            // turns only).
            maybeRehello()
            // The "call is still connecting" line goes with the opening.
            if status.callStillConnecting && !callOpening { update { $0.callStillConnecting = false } }
            if muted {
                if mic.openAs != nil { mic.close() }
                update {
                    $0.micLive = false
                    $0.micBlocked = false
                }
                sleep(100, run: run)
                continue
            }
            // A call waiting past its cap opens here, a frame later at most,
            // even if no wake reads it first (``DropinAfterReply/waiting``).
            _ = dropin.waiting
            let wantCall = inCall
            if mic.openAs != wantCall {
                do {
                    try mic.open(call: wantCall)
                    if mic.isOpen { update { $0.stoppedByIOS = nil } }
                } catch {
                    let stop = (error as? RoomMicFailure)?.stop
                    update {
                        if let stop {
                            $0.stoppedByIOS = stop
                            $0.micBlocked = false
                        } else {
                            $0.micBlocked = true
                        }
                    }
                    sleep(2_000, run: run)
                    continue
                }
            }
            let n = mic.read(&l.frame)
            if n == RoomMic.mutedRead { continue }
            if n <= 0 {
                // iOS took the microphone (an interruption: try again every
                // 2 s), or the source ended.
                let stop = mic.lastStop
                mic.close()
                if let stop { update { $0.stoppedByIOS = stop } }
                sleep(stop != nil ? 2_000 : 500, run: run)
                continue
            }
            noteFrame()
            let blocked = mic.blocked
            if status.micBlocked != blocked { update { $0.micBlocked = blocked } }
            do {
                if inCall {
                    // A call began: a Mute since is a mute for its relay.
                    if !l.inCallSeen {
                        l.inCallSeen = true
                        l.mutes = shared.withLock { $0.muteCount }
                    }
                    if let heard = try callFrame(l, n), let ears = l.ears {
                        try callCommand(l, ears, wakeScore: heard.score, wakeWord: heard.word)
                    }
                } else if let ears = l.ears {
                    l.inCallSeen = false
                    if try listenFrame(l, n, ears) { try turn(l, ears, firstTrigger: "wake_word") }
                } else {
                    idleFrame()
                }
            } catch {
                // A failed step (a model that throws) must not take the room
                // down: back to listening for the wake word.
                shared.withLock { $0.captureUtt = nil }
                setPhase(.listening)
                update { $0.micLive = false }
                l.ears?.resetWake()
                sleep(200, run: run)
            }
        }
    }

    /// New models (first load, a pushed wake word): swapped here, the only
    /// thread that uses them.
    func loadEarsIfWanted(_ l: RoomListening) {
        guard let want = shared.withLock({ $0.wantModels }), want.gen != l.earsGen else { return }
        l.earsGen = want.gen
        l.ears = nil
        l.gates = nil
        l.words = []
        do {
            let ears = try parts.ears.load(want.files)
            // One front end, a classifier per word: what loaded, main first
            // (ears that do not say ran the files they were given).
            let words = ears.wakeWords.isEmpty ? want.files.wakeKeys : ears.wakeWords
            l.ears = ears
            l.words = words
            shared.withLock { s in
                s.loadedWake = want.files.wakeKey
                s.loadedWakeWords = words
                s.loadedGen = want.gen
            }
            update { $0.wakeReady = true }
        } catch {
            shared.withLock { s in
                s.loadedWake = nil
                s.loadedWakeWords = nil
                s.loadedGen = want.gen
            }
            let why = (error as? OnnxModel.Failure)?.note ?? RoomIdentity.describe(error)
            update {
                $0.wakeReady = false
                $0.wakeProblem = "The wake word could not be loaded: \(why)."
            }
        }
    }

    func noteFrame() {
        let t = parts.clock()
        shared.withLock { s in
            s.lastFrameAt = t
            s.framesThisMinute += 1
        }
    }

    /// A frame with no wake word to run (models not there yet).
    func idleFrame() {
        let p: RoomPhase = parts.speaker.active ? .speaking : .listening
        if phase != p { setPhase(p) }
        maybeStartMusic()
    }

    /// One gate per loaded word, each at its own threshold
    /// (``RoomWakeWords/thresholds(for:room:extras:)``); rebuilt when
    /// a threshold changes.
    func wakeGates(_ l: RoomListening) -> WakeGateSet {
        let words = l.words
        let thresholds = shared.withLock { s in
            RoomWakeWords.thresholds(for: words, room: s.wakeThreshold, extras: s.wakeExtras)
        }
        if let g = l.gates, g.words == words, g.thresholds == thresholds { return g }
        let g = WakeGateSet(words: words, thresholds: thresholds)
        l.gates = g
        return g
    }

    /// One frame while listening for the wake word: true on a wake.
    func listenFrame(_ l: RoomListening, _ n: Int, _ ears: any RoomEars) throws -> Bool {
        if phase != .listening && phase != .speaking { setPhase(.listening) }
        // Our own voice (a reply, an announcement) does not wake us.
        if parts.speaker.active {
            if phase != .speaking { setPhase(.speaking) }
            l.preWake.removeAll(keepingCapacity: true)
            return false
        }
        l.preWake.append(OnnxRoomEars.dbfs(l.frame, count: n))
        if l.preWake.count > WakeClaim.preWakeFrames { l.preWake.removeFirst(l.preWake.count - WakeClaim.preWakeFrames) }
        let g = wakeGates(l)
        if phase == .speaking {
            setPhase(.listening)
            ears.resetWake()
            g.reset()
        }
        // Back to listening after a turn that went wrong: no wake for the
        // cooldown, counted from here (the reply, if any, is over).
        let quiet: Bool = shared.withLock { s in
            let q = s.quietNextWake
            s.quietNextWake = false
            return q
        }
        if quiet { g.quietFor(now: parts.clock()) }
        maybeStartMusic()
        guard let scores = try ears.wakeScores(l.slice(n)) else { return false }
        if let fired = g.feed(scores, now: parts.clock()) {
            l.wakePeak = g.lastPeak(fired)
            l.wakeFired = fired < g.words.count ? g.words[fired] : nil
            return true
        }
        return false
    }

    /// A whole turn from the wake: acknowledge, capture, reply, follow-ups.
    func turn(_ l: RoomListening, _ ears: any RoomEars, firstTrigger: String) throws {
        let wokeAt = parts.clock()
        l.mutes = shared.withLock { s in
            s.inTurn = true
            return s.muteCount
        }
        // Taken once: a wake's score and word are about the capture right
        // after it.
        let wakeScore = l.wakePeak
        let wakeWord = l.wakeFired
        l.wakePeak = nil
        l.wakeFired = nil
        // Whatever run the gates were in is over with the turn.
        defer {
            l.gates?.reset()
            l.preWake.removeAll(keepingCapacity: true)
            shared.withLock { $0.inTurn = false }
        }
        // A call is opening or open (its `dropin_start` came first): this
        // wake is no ordinary turn. No claim, no greeting, no chime, no
        // ordinary capture. While the call is only OPENING (its announcement
        // still playing, before `dropin_ready`) the house hears a wake but
        // acts only on "hang up", so the in-call wake path runs: a command
        // framed as the call's own (``callCommand``). Muted: nothing at all.
        // A house that does not list `hang_up_while_opening` does not act on
        // it: the wake is ignored, nothing is sent, until the call is entered
        // or ends.
        if callOpening {
            if !inCall && !muted && hangsUpWhileOpening {
                try callCommand(l, ears, wakeScore: wakeScore ?? 0, wakeWord: wakeWord)
            } else if !inCall && !muted {
                noteCallStillConnecting()
            }
            ears.resetWake()
            ears.resetVoice()
            return
        }
        // A room with several satellites: claim the wake and wait for the
        // answer (at most 150 ms), holding the chime and the music stop.
        // Only the owner goes on. Otherwise it goes as it always did, with
        // no added delay.
        var claim: Int?
        if claimsActive() {
            let (n, decision, mutedFirst) = claimWake(l, word: wakeWord ?? l.words.first ?? shared.withLock { $0.wakeWord }, score: wakeScore)
            if mutedFirst {
                // Muted before the claim could go: none went, so the turn
                // is cancelled below with no claim to speak of.
                try turnAfterWake(l, ears, firstTrigger: firstTrigger, wokeAt: wokeAt, wakeScore: wakeScore, wakeWord: wakeWord, claim: nil)
                return
            }
            if decision.role != .owner {
                try quietListen(l, ears, claim: n, decision: decision)
                ears.resetWake()
                ears.resetVoice()
                // Back to listening after a second.
                l.gates?.quietFor(now: parts.clock(), ms: WakeClaim.cooldownMS)
                setPhase(.listening)
                return
            }
            claim = n
        }
        let seam = seams.withLock { $0.afterWake }
        seam?()
        try turnAfterWake(l, ears, firstTrigger: firstTrigger, wokeAt: wokeAt, wakeScore: wakeScore, wakeWord: wakeWord, claim: claim)
    }

    /// This wake is claimed: the core lists `wake_claim` and the room says
    /// `claim`. Never from a call (that path does not come here).
    func claimsActive() -> Bool {
        shared.withLock { $0.ready && $0.roomClaim && $0.features.contains(WakeClaim.ability) && !$0.inCall }
    }

    /// Sends `wake_claim` and waits for its grant; no answer is owning the
    /// turn. The microphone keeps buffering meanwhile (``RoomAudioSource``'s
    /// two-second ring), so what is said during the wait is not lost.
    /// A Mute since the turn began (or now) sends no claim: the house takes
    /// a claim as proof of an open microphone. The last answer says so.
    func claimWake(_ l: RoomListening, word: String, score: Float?) -> (Int, WakeClaim.Decision, Bool) {
        let claim = claims.open()
        let floor = WakeClaim.floorDbfs(l.preWake)
        seams.withLock { $0.beforeClaim }?()
        let result = sendUnlessMuted(RoomProtocol.wakeClaim(claim: claim, word: word, score: score, floorDbfs: floor), mutes: l.mutes)
        let grant = claims.await(claim, timeoutMS: result == .sent ? parts.claimWaitMS : 0)
        return (claim, WakeClaim.decide(grant), result == .muted)
    }

    /// A claim answered `quiet`: no chime, no greeting, no music stop. The
    /// command is streamed as heard, at most `stream_ms` of it, or on to this
    /// phone's own end of speech once the core keeps it (`capture_keep`);
    /// `end_capture {claim}` stops it. Then `quiet_end`. Stand down: nothing
    /// sent. Mute stops it within a frame (``RoomMic/mutedRead``), and the
    /// mic chip is on while it streams.
    func quietListen(_ l: RoomListening, _ ears: any RoomEars, claim: Int, decision: WakeClaim.Decision) throws {
        // A stand-down streams nothing; the book's quiet stream (opened by the
        // grant) is closed, so a later `capture_keep` or `end_capture` for
        // the claim is a stale one and ignored.
        guard decision.role == .quiet else {
            claims.endQuiet()
            return
        }
        let rules = CaptureRules()
        var stream = QuietStream(limit: decision.streamFrames, maxFrames: rules.maxFrames, silenceLimit: rules.silenceLimit)
        var reason = WakeClaim.stopped
        // A mute soon after this stream is over still reaches its turn
        // (``setMuted(_:)``).
        let began = parts.clock()
        shared.withLock { $0.lastQuiet = (claim, began, $0.house ?? "") }
        // Said as `muted` or `call` only to a house that takes
        // `capture_cancel`; an older one is told `stopped`, as ever.
        let canCancel = features.contains(WakeClaim.cancelAbility)
        ears.resetVoice()
        update { $0.micLive = true }
        while isRunning(l.run) && !callOpening && !claims.stopped {
            if let over = stream.due(kept: claims.kept) {
                reason = over
                break
            }
            let n = l.mic.read(&l.frame)
            if n <= 0 {  // muted (RoomMic.mutedRead), or the mic failed
                if canCancel && (n == RoomMic.mutedRead || muteHit(l)) { reason = WakeClaim.muted }
                break
            }
            noteFrame()
            // Muted since the read (or since this turn began, though unmuted
            // again): no audio frame follows the mute. The check and the send
            // are one step under ``RoomEngine/sendLock``, and so are
            // ``RoomEngine/setMuted(_:)``'s set and its cancel, so none
            // follows the cancel. The stream says why it stopped, as for a
            // mute at the read.
            let sent = sendAudio(l.frame, n, mutes: l.mutes)
            if sent == .muted {
                if canCancel { reason = WakeClaim.muted }
                break
            }
            if sent == .failed { break }
            let speech = (try? ears.isSpeech(l.slice(n))) ?? false
            if let ended = stream.sent(isSpeech: speech, kept: claims.kept) {
                reason = ended
                break
            }
        }
        claims.endQuiet()
        update { $0.micLive = false }
        // A call that opened under the stream: none of it is to be used.
        if canCancel && callOpening { reason = WakeClaim.call }
        sendThenMicState(RoomProtocol.quietEnd(claim: claim, frames: stream.frames, reason: reason))
    }

    func turnAfterWake(
        _ l: RoomListening, _ ears: any RoomEars, firstTrigger: String, wokeAt: Int64, wakeScore: Float?, wakeWord: String? = nil,
        claim: Int? = nil
    ) throws {
        // A call opened while the claim waited: the claim, if one went out,
        // is cancelled (`capture_cancel`, when the core lists it); the music
        // is not stopped and nothing is played. A claim on a house with no
        // `capture_cancel` has no other way to close than the capture's own
        // `utterance_end`: that case goes straight to ``capture(...)``, which
        // ends at once on the call with no audio (`shutdown`). No greeting,
        // no chime, no music stop, no acknowledgement phase.
        if callOpening {
            if claim == nil && !inCall && !muted {
                // A call began opening between the wake and here (nothing
                // was claimed): the same in-call wake path as in ``turn``,
                // for a house that lists `hang_up_while_opening`; any other
                // ignores the wake and nothing is sent.
                if hangsUpWhileOpening {
                    try callCommand(l, ears, wakeScore: wakeScore ?? 0, wakeWord: wakeWord)
                } else {
                    noteCallStillConnecting()
                }
            } else if claim == nil || features.contains(WakeClaim.cancelAbility) {
                tellStopped(claim: claim, utt: nil, reason: muted ? WakeClaim.muted : WakeClaim.call)
            } else {
                _ = try capture(l, ears, trigger: firstTrigger, ack: [:], wakeMS: Int(parts.clock() - wokeAt),
                                preSpeech: nil, wakeScore: wakeScore, wakeWord: wakeWord, claim: claim)
                setPhase(inCall ? .call : .listening)
            }
            ears.resetWake()
            ears.resetVoice()
            return
        }
        // Muted since this turn began (the Mute tapped after the wake, even
        // if unmuted again): no music stop, no greeting, no chime. A claim
        // that went out is cancelled; none went if the Mute came first.
        if muteHit(l) {
            tellStopped(claim: claim, utt: nil, reason: WakeClaim.muted)
            ears.resetWake()
            setPhase(.listening)
            return
        }
        shared.withLock { $0.pendingMusic = nil }
        let musicWas = parts.music.playing
        parts.music.stop()
        update { $0.musicPlaying = false }
        let sounds = self.sounds
        let clips = parts.clips
        if !ready {
            // No server: say so instead of streaming into the void.
            setPhase(.ack)
            playAndDrop(l) {
                if let clip = sounds.clip("network_issues.mp3") {
                    _ = clips.play(clip, capMS: 6_000)
                } else {
                    clips.chime()
                }
            }
            // No server: a turn that went wrong.
            shared.withLock { $0.quietNextWake = true }
            ears.resetWake()
            setPhase(.listening)
            return
        }
        setPhase(.ack)
        let greeting = RoomLock<URL?>(nil)
        playAndDrop(l) {
            let pick = musicWas ? nil : sounds.pickGreeting()
            let played = pick.map { clips.play($0, capMS: 4_000) } ?? false
            if played {
                greeting.withLock { $0 = pick }
            } else {
                clips.chime()
            }
        }
        if muteHit(l) {
            // Muted during the acknowledgement (even if unmuted again since:
            // the Mute ended this turn, as on Android): no capture. The core is told
            // at once: a revoked claim still has its quiet stream open
            // (`quiet_end`), an owned one its turn (`capture_cancel`).
            tellStopped(claim: claim, utt: nil, reason: WakeClaim.muted)
            ears.resetWake()
            setPhase(.listening)
            return
        }
        let seam = seams.withLock { $0.afterGreeting }
        seam?()
        let ack = CaptureMachine.ackFields(greetingClip: greeting.withLock { $0 }?.lastPathComponent, ackBeforeCapture: true)
        var trigger = firstTrigger
        var preSpeech: Int?
        var wakeMS: Int? = Int(parts.clock() - wokeAt)
        var first = true
        while isRunning(l.run) && !muteHit(l) {
            // The wake's word and score go with the first capture only: a
            // follow-up was not woken by a word.
            let outcome = try capture(l, ears, trigger: trigger, ack: first ? ack : [:], wakeMS: wakeMS,
                                      preSpeech: preSpeech, wakeScore: first ? wakeScore : nil,
                                      wakeWord: first ? wakeWord : nil, claim: first ? claim : nil)
            first = false
            wakeMS = nil
            if outcome != .sent { break }
            if !awaitReply(l) { break }
            let followup: Bool = shared.withLock { s in
                let f = s.expectFollowup
                s.expectFollowup = false
                return f
            }
            if !followup { break }
            trigger = "followup"
            preSpeech = CaptureRules().followupPreSpeech
        }
        // Muted before the loop began, with nothing sent for the wake: no
        // capture closed it, so the house is told here (a wake given up
        // before its capture; ``WakeClaim/stoppedFrame(claim:revoked:utt:reason:)``).
        if first && muteHit(l) { tellStopped(claim: claim, utt: nil, reason: WakeClaim.muted) }
        ears.resetWake()
        ears.resetVoice()
        setPhase(.listening)
    }

    /// Plays `sound` off this thread while this thread reads and DROPS the
    /// mic, then 210 ms more: nothing said over the acknowledgement is sent.
    func playAndDrop(_ l: RoomListening, _ sound: @escaping @Sendable () -> Void) {
        let done = RoomOneShot<Bool>()
        clipQueue.async {
            sound()
            done.complete(true)
        }
        let deadline = parts.clock() + 8_000
        while !done.isCompleted && parts.clock() < deadline && isRunning(l.run) {
            if l.mic.read(&l.frame) <= 0 { Thread.sleep(forTimeInterval: 0.03) }
        }
        for _ in 0..<Self.ackTailFrames { _ = l.mic.read(&l.frame) }
    }

    func capture(
        _ l: RoomListening,
        _ ears: any RoomEars,
        trigger: String,
        ack: [String: RoomJSON],
        wakeMS: Int?,
        preSpeech: Int?,
        wakeScore: Float? = nil,
        wakeWord: String? = nil,
        claim: Int? = nil,
        inCallCommand: Bool = false
    ) throws -> RoomCaptureOutcome {
        l.uttSeq += 1
        let utt = l.uttSeq
        let hints = features.contains("speech_pause")
        let m = CaptureMachine(utt: utt, rules: CaptureRules(), hints: hints, preSpeechLimit: preSpeech)
        let started = parts.clock()
        let clockNow = parts.clock
        func clock() -> [String: Int] { ["sat_ms": Int(clockNow() - started), "backlog_ms": 0] }
        // A reply closed by its deadline does not come back over this capture,
        // and one that late audio reopened (no new `response_start`) is let go.
        replyWatch.supersede()
        // The clear and the stop are one step with the watch's decision, so
        // a `response_start` landing now is not cut.
        _ = replyWatch.abandonReopened {
            shared.withLock { $0.acceptingAudio = false }
            parts.speaker.stop()
        }
        shared.withLock { s in
            s.captureMark = s.responseStarts
            s.captureUtt = utt
            s.captureClaim = claim
            s.endCaptureFor = nil
            s.responseEndSeen = false
            s.expectFollowup = false
        }
        // Failed open, then the answer came after all, and it is quiet:
        // another device owns the turn, so nothing is captured. The core
        // holds a quiet stream for this phone, which is closed here. Asked
        // only now: a grant from this line on sees the capture above (and
        // ends it as a server end).
        if let claim, claims.revoked(claim) {
            shared.withLock { $0.captureUtt = nil }
            tellStopped(claim: claim, utt: nil, reason: WakeClaim.muted)
            return .cancelled
        }
        ears.resetVoice()
        // The core takes `capture_cancel`: only then is a call, opening
        // MID-capture, a reason to cancel (below). An older house goes on as
        // it always did there: the loop ends the capture at once on a call,
        // with the normal `utterance_end` that closes the utterance.
        let canCancel = features.contains(WakeClaim.cancelAbility)
        // Muted, or a call is open or opening, before `utterance_start`: no
        // capture and no `utterance_end`, on any house. What is told is
        // `capture_cancel` only if a claim went out and the core lists it
        // (nothing goes to an older house). The one exception: a claim
        // already sent to a house with no `capture_cancel` is closed only by
        // an `utterance_start` and its `utterance_end`, so that capture
        // starts and ends at once, with no audio (``shutdown``).
        if muteHit(l) || (callOpening && !inCallCommand && (canCancel || claim == nil)) {
            shared.withLock { $0.captureUtt = nil }
            tellStopped(claim: claim, utt: nil, reason: muteHit(l) ? WakeClaim.muted : WakeClaim.call)
            return .cancelled
        }
        // Mute means mute: whatever else ends the capture, a muted phone
        // never sends `utterance_end` (the core would answer the audio so
        // far). The core is told at once (`capture_cancel`).
        func cancelledByMute() -> RoomCaptureOutcome {
            shared.withLock { $0.captureUtt = nil }
            tellStopped(claim: claim, utt: utt, reason: WakeClaim.muted)
            return .cancelled
        }
        seams.withLock { $0.beforeUtteranceStart }?()
        switch sendUnlessMuted(RoomProtocol.utteranceStart(trigger: trigger, utt: utt, backlogMS: 0, wakeMS: wakeMS,
                                                          wakeScore: wakeScore, wakeWord: wakeWord, claim: claim), mutes: l.mutes) {
        case .sent: break
        case .failed:
            shared.withLock { $0.captureUtt = nil }
            return .dropped
        case .muted:
            // Muted in the last moment: no start went, so only the claim
            // (if one went) is cancelled.
            shared.withLock { $0.captureUtt = nil }
            tellStopped(claim: claim, utt: nil, reason: WakeClaim.muted)
            return .cancelled
        }
        setPhase(.capturing)
        update { $0.micLive = true }
        defer { update { $0.micLive = false } }
        while isRunning(l.run) {
            // Mute is asked first: it wins over an end that lands with it.
            closeStaleReply()
            if muteHit(l) { return cancelledByMute() }
            if shared.withLock({ $0.endCaptureFor }) == utt {
                m.endNow(.server)
                break
            }
            let n = l.mic.read(&l.frame)
            // Muted mid-command: the turn is CANCELLED, never sent for
            // transcription (no utterance_end).
            if n == RoomMic.mutedRead || muteHit(l) { return cancelledByMute() }
            // An end (or a revoke) that landed while the frame was read: the
            // frame is not sent.
            if shared.withLock({ $0.endCaptureFor }) == utt {
                m.endNow(.server)
                break
            }
            if callOpening && !inCallCommand {
                // A call opened (or is opening, `await_ready`) mid-command: the audio from here is the
                // call's, never a turn's, and none of it is sent.
                if canCancel {
                    // No `utterance_end`: nothing is answered.
                    shared.withLock { $0.captureUtt = nil }
                    tellStopped(claim: claim, utt: utt, reason: WakeClaim.call)
                    return .cancelled
                }
                // An older house has no `capture_cancel`: the normal
                // `utterance_end` closes the utterance there. What went
                // before the call is the user's own command.
                m.endNow(.shutdown)
                break
            }
            if n <= 0 {
                // iOS took the microphone mid-command: a turn that went wrong.
                shared.withLock { $0.quietNextWake = true }
                m.endNow(.shutdown)
                break
            }
            noteFrame()
            let speech = try ears.isSpeech(l.slice(n))
            let step = m.onFrame(isSpeech: speech)
            if step.resumeBefore { send(m.resumePayload(frame: step.resumeFrame, clock: clock())) }
            // Muted since the read: this frame is not sent (a cancel is).
            // (Under ``RoomEngine/sendLock``: a Mute that lands now is a
            // cancel with no frame after it. The cancel is this thread's.)
            if step.sendAudio {
                switch sendAudio(l.frame, n, mutes: l.mutes) {
                case .sent: break
                case .muted: return cancelledByMute()
                case .failed:
                    shared.withLock { $0.captureUtt = nil }
                    return .dropped
                }
            }
            if step.pauseAfter { send(m.pausePayload(ack: ack, clock: clock())) }
            if step.abandoned {
                shared.withLock { $0.captureUtt = nil }
                return .abandoned
            }
            if step.end != nil { break }
        }
        // Speech that never paused (media, most likely): the next wake waits
        // out the cooldown.
        if m.ended == .maxLength { shared.withLock { $0.quietNextWake = true } }
        // Muted with the end (the endpointer's last frame, a server end): no
        // `utterance_end`.
        if muteHit(l) { return cancelledByMute() }
        let afterEnd = (m.ended == .server && m.speaking) ? try listenAfterEnd(l, ears, m) : [:]
        // Muted while listening on after the end: still no `utterance_end`.
        if muteHit(l) { return cancelledByMute() }
        shared.withLock { $0.captureUtt = nil }
        setPhase(.thinking)
        return send(m.endPayload(ack: ack, clock: clock(), afterEnd: afterEnd)) ? .sent : .dropped
    }

    /// After the core ended the capture: listen on, sending nothing, for as
    /// long as this phone would have, to report speech that came after.
    func listenAfterEnd(_ l: RoomListening, _ ears: any RoomEars, _ m: CaptureMachine) throws -> [String: Int] {
        let budget = m.listenAfterEndBudget()
        var listened = 0
        while listened < budget && isRunning(l.run) {
            let (starts, mark) = shared.withLock { ($0.responseStarts, $0.captureMark) }
            if starts != mark && parts.speaker.active { break }
            if l.mic.read(&l.frame) <= 0 { break }
            listened += 1
            if try ears.isSpeech(l.frame) {
                let ms = listened * RoomAudioFrame.milliseconds
                return ["voiced_after_end_ms": ms, "listened_after_end_ms": ms]
            }
        }
        return ["voiced_after_end_ms": 0, "listened_after_end_ms": listened * RoomAudioFrame.milliseconds]
    }

    /// Waits for the reply (reading and dropping the mic meanwhile): true
    /// when it ended normally.
    func awaitReply(_ l: RoomListening) -> Bool {
        let deadline = parts.clock() + Self.replyTimeoutMS
        while isRunning(l.run) && parts.clock() < deadline {
            // The reply's own deadline (``ReplyWatch``) ends this wait too:
            // the end is seen and the speaker let go, with no cooldown.
            closeStaleReply()
            let (endSeen, isReady, call) = shared.withLock { ($0.responseEndSeen, $0.ready, $0.inCall) }
            let speaking = parts.speaker.active
            if endSeen && (!speaking || call) { return true }
            if !isReady { return false }
            if speaking && phase != .speaking { setPhase(.speaking) }
            if l.mic.read(&l.frame) <= 0 { Thread.sleep(forTimeInterval: 0.03) }
        }
        // No reply: the next wake waits out the cooldown.
        if isRunning(l.run) { shared.withLock { $0.quietNextWake = true } }
        return false
    }

    /// One frame of a drop-in: relayed as it is. A wake word's score and
    /// slug when one was heard ("hey jarvis, hang up"), else nil: EVERY
    /// loaded word listens (1.4.0), each over its own threshold. One chunk
    /// over the threshold is enough here, as on a Pi: the wake gate's
    /// patience and cooldown are the main wake loop's only.
    func callFrame(_ l: RoomListening, _ n: Int) throws -> (score: Float, word: String?)? {
        // No call audio, and no call wake, before the core's `ready`.
        guard ready else { return nil }
        if phase != .call { setPhase(.call) }
        update { if !$0.micLive { $0.micLive = true } }
        // Muted since the read, or Mute was tapped since the call began (or
        // since the last frame: the phone is unmuted again and relays on):
        // this frame is not relayed, none follows a mute.
        if muteHit(l) {
            l.mutes = shared.withLock { $0.muteCount }
            return nil
        }
        if sendAudio(l.frame, n, mutes: l.mutes) == .muted {
            l.mutes = shared.withLock { $0.muteCount }
            return nil
        }
        guard let ears = l.ears, let scores = try ears.wakeScores(l.slice(n)) else { return nil }
        let g = wakeGates(l)
        guard let i = g.heard(scores) else { return nil }
        return (scores[i], i < g.words.count ? g.words[i] : nil)
    }

    /// A command in the middle of a call: framed as a turn, so the core
    /// transcribes it instead of relaying it; the call goes on after.
    func callCommand(_ l: RoomListening, _ ears: any RoomEars, wakeScore: Float, wakeWord: String? = nil) throws {
        l.mutes = shared.withLock { $0.muteCount }
        let outcome = try capture(l, ears, trigger: "wake_word", ack: CaptureMachine.ackFields(greetingClip: nil, ackBeforeCapture: false),
                                  wakeMS: 0, preSpeech: nil, wakeScore: wakeScore, wakeWord: wakeWord,
                                  inCallCommand: true)
        if outcome == .sent { _ = awaitReply(l) }
        ears.resetWake()
        setPhase(inCall ? .call : .listening)
    }

    /// Muted now, or Mute was tapped since this turn began (even if the phone
    /// was unmuted again): the turn is over and unmuting does not resume it.
    func muteHit(_ l: RoomListening) -> Bool {
        shared.withLock { $0.muted || $0.muteCount != l.mutes }
    }

    /// A wake the room ignored while a call opens (no `hang_up_while_opening`
    /// on this house): the screen says so, in words only. It clears when the
    /// call opens (``enterCall(peer:sampleRate:)``) or ends.
    func noteCallStillConnecting() {
        update { $0.callStillConnecting = true }
    }

    /// The house acts on a wake heard while a call opens (it answers "hang
    /// up"): it lists `hang_up_while_opening`. Others ignore that wake.
    var hangsUpWhileOpening: Bool { features.contains(Self.hangUpWhileOpening) }
}
