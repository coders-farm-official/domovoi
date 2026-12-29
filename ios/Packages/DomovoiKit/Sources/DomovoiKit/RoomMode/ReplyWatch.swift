import Foundation

// The open reply's deadline — `roommode/ReplyWatch.kt` (PC #296, the Pi's
// `_close_stale_reply`).
//
// A `response_start` with no `response_end` would leave the speaker active
// for good, and a room does not listen for its wake word while it speaks.
// So a reply that has had nothing from the house for this long is closed
// here, measured from the last thing received of it (audio, `reply_beat`),
// never from its start, so a long reply is not cut. A house that says
// `reply_beat_sec` in `ready` beats every 8 s while a reply is open:
// ``staleMS`` is three missed beats. An older one sends none and may be
// silent for a whole cold model load after "Just a moment.":
// ``staleNoBeatMS``. Only the PRESENCE of `reply_beat_sec` counts (as on
// Android), never its value.
//
// The frames come on the socket's thread and the check on the listening
// thread, so each step that touches the speaker runs under this object's lock.

final class ReplyWatch: @unchecked Sendable {

    static let staleMS: Int64 = 25_000
    static let staleNoBeatMS: Int64 = 120_000
    /// Beats but no audio: past the house's own give-up (about ten minutes).
    static let noAudioMaxMS: Int64 = 900_000

    private struct State {
        var beats = false
        var open = false
        var givenUp = false
        /// Open again only because audio came after the deadline (no new
        /// `response_start`).
        var reopened = false
        var rate = 0
        var lastAt: Int64 = 0
        var audioAt: Int64 = 0
    }

    private let now: @Sendable () -> Int64
    private let state = RoomLock(State())

    init(now: @escaping @Sendable () -> Int64) {
        self.now = now
    }

    /// This session's house beats (`ready.reply_beat_sec`).
    var beats: Bool {
        get { state.withLock { $0.beats } }
        set { state.withLock { $0.beats = newValue } }
    }

    /// `response_start`: `start` opens the speaker at `sampleRate`.
    func begin(sampleRate: Int, start: () -> Void) {
        state.withLock { s in
            s.open = true
            s.givenUp = false
            s.reopened = false
            s.rate = sampleRate
            s.lastAt = now()
            s.audioAt = s.lastAt
            start()
        }
    }

    /// Audio of the open reply.
    func audio() {
        state.withLock { s in
            guard s.open else { return }
            s.lastAt = now()
            s.audioAt = s.lastAt
        }
    }

    /// `reply_beat`.
    func beat() {
        state.withLock { s in
            if s.open { s.lastAt = now() }
        }
    }

    /// A new capture: a reply closed here does not come back over it. One
    /// still open stays watched, for its speaker is still on and may be all
    /// that holds the wake word back after the capture.
    func supersede() {
        state.withLock { $0.givenUp = false }
    }

    /// A `dropin_start` came (taken or refused): a reply closed here, or
    /// reopened by late audio, is not coming back. A stray relay frame after
    /// the call, or after a refused drop-in, would otherwise reopen the
    /// speaker at the old reply's rate and hold the wake word off for 25 or
    /// 120 s. A reply still open is left to play out.
    func callStarting() {
        state.withLock { s in
            s.givenUp = false
            s.reopened = false
        }
    }

    /// The reply is over: its end, an error or the session's.
    func end() {
        state.withLock { s in
            s.open = false
            s.givenUp = false
            s.reopened = false
        }
    }

    /// A capture is starting: a reply that is open again only because late
    /// audio came after its deadline (no new `response_start`) is let go
    /// (true), so it does not play over the capture. A reply the house
    /// opened with a `response_start` is not touched.
    ///
    /// `release` (stopping the speaker, refusing audio) runs inside this
    /// object's lock, as ``begin(sampleRate:start:)``'s `start` does: a
    /// `response_start` that lands now waits for the release to finish, so
    /// it is never cut by it.
    func abandonReopened(release: () -> Void = {}) -> Bool {
        state.withLock { s in
            guard s.open, s.reopened else { return false }
            s.open = false
            s.reopened = false
            release()
            return true
        }
    }

    /// Closes the reply (running `close`) when nothing of it has come for
    /// too long. `backlog`: audio is still waiting for the speaker, so the
    /// time starts when it has played. True when it closed one.
    @discardableResult
    func expire(backlog: Bool, close: () -> Void) -> Bool {
        state.withLock { s in
            guard s.open else { return false }
            let t = now()
            if backlog {
                s.lastAt = t
                s.audioAt = t
                return false
            }
            let limit = s.beats ? Self.staleMS : Self.staleNoBeatMS
            if t - s.lastAt < limit && t - s.audioAt < Self.noAudioMaxMS { return false }
            s.open = false
            s.givenUp = true
            s.reopened = false
            close()
            return true
        }
    }

    /// Audio that came after all for a reply closed here: it is a reply
    /// again, and `start` reopens the speaker at its rate.
    func reopen(start: (Int) -> Void) {
        state.withLock { s in
            guard s.givenUp else { return }
            s.open = true
            s.givenUp = false
            s.reopened = true
            s.lastAt = now()
            s.audioAt = s.lastAt
            start(s.rate)
        }
    }
}
