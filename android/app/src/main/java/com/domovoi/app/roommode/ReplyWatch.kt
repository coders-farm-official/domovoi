package com.domovoi.app.roommode

/**
 * The open reply's deadline: a `response_start` with no `response_end` would
 * leave the speaker active for good, and a room does not listen for its wake
 * word while it speaks. So a reply that has had nothing from the server for
 * this long is closed here (the Pi's `_close_stale_reply`), measured from the
 * last thing received of it (audio, `reply_beat`), never from its start, so
 * a long reply is not cut. A server that says `reply_beat_sec` in `ready`
 * beats every 8 s while a reply is open: [STALE_MS] is three missed beats.
 * An older one sends none and may be silent for a whole cold model load
 * after "Just a moment.": [STALE_NO_BEAT_MS].
 *
 * The frames come on the socket's thread and the check on another, so each
 * step that touches the speaker runs under this object's lock.
 */
class ReplyWatch(private val now: () -> Long) {
    /** This session's server beats (`ready.reply_beat_sec`). */
    @Volatile var beats = false

    private var open = false
    private var givenUp = false
    private var rate = 0
    private var lastAt = 0L
    private var audioAt = 0L

    /** `response_start`: [start] opens the speaker at [sampleRate]. */
    @Synchronized
    fun begin(sampleRate: Int, start: () -> Unit) {
        open = true
        givenUp = false
        rate = sampleRate
        lastAt = now()
        audioAt = lastAt
        start()
    }

    /** Audio of the open reply. */
    @Synchronized
    fun audio() {
        if (!open) return
        lastAt = now()
        audioAt = lastAt
    }

    /** `reply_beat`. */
    @Synchronized
    fun beat() {
        if (open) lastAt = now()
    }

    /** A new capture: a reply closed here does not come back over it. One
     *  still open stays watched, for its speaker is still on and may be all
     *  that holds the wake word back after the capture. */
    @Synchronized
    fun supersede() {
        givenUp = false
    }

    /** The reply is over: its end, an error or the session's. */
    @Synchronized
    fun end() {
        open = false
        givenUp = false
    }

    /**
     * Closes the reply (running [close]) when nothing of it has come for too
     * long. [backlog]: audio is still waiting for the speaker, so the time
     * starts when it has played. True when it closed one.
     */
    @Synchronized
    fun expire(backlog: Boolean, close: () -> Unit): Boolean {
        if (!open) return false
        val t = now()
        if (backlog) {
            lastAt = t
            audioAt = t
            return false
        }
        val limit = if (beats) STALE_MS else STALE_NO_BEAT_MS
        if (t - lastAt < limit && t - audioAt < NO_AUDIO_MAX_MS) return false
        open = false
        givenUp = true
        close()
        return true
    }

    /** Audio that came after all for a reply closed here: it is a reply
     *  again, and [start] reopens the speaker at its rate. */
    @Synchronized
    fun reopen(start: (Int) -> Unit) {
        if (!givenUp) return
        begin(rate) { start(rate) }
    }

    companion object {
        const val STALE_MS = 25_000L
        const val STALE_NO_BEAT_MS = 120_000L
        /** Beats but no audio: past the server's own give-up (about ten minutes). */
        const val NO_AUDIO_MAX_MS = 900_000L
        const val CHECK_EVERY_MS = 1_000L
    }
}
