package com.domovoi.app.roommode

/** What became of a microphone frame offered to [MicSendGate.send]. */
enum class MicSend { SENT, FAILED, MUTED }

/**
 * Room mode's Mute, and the one way a microphone frame leaves the phone.
 *
 * A read of the microphone blocks, so "not muted" before it says nothing
 * about after it, and Mute arrives on the screen's thread. So the check and
 * the hand-off to the socket are one step under [lock], and muting (with
 * whatever it tells the core) is the other: a frame is queued wholly before
 * the Mute, or not at all. OkHttp's `send` only queues, in order, and never
 * blocks, so the lock is held for microseconds.
 */
class MicSendGate(muted: Boolean) {
    private val lock = Any()

    @Volatile var muted: Boolean = muted
        private set

    /** Counts Mutes, so one already undone is still seen. */
    @Volatile var mutes: Int = 0
        private set

    /** Mute or unmute. On a Mute, [tell] runs after the gate has closed. */
    fun set(on: Boolean, tell: () -> Unit = {}): Unit = synchronized(lock) {
        muted = on
        if (on) {
            mutes += 1
            tell()
        }
    }

    /** Tells [tell] the Mute as it stands, with no change possible meanwhile:
     *  whatever is queued here last is the truth. */
    fun report(tell: (muted: Boolean) -> Unit): Unit = synchronized(lock) { tell(muted) }

    /** Runs [frame] unless muted now, or muted at any time since [mutes]
     *  read [since]. [frame] answers whether the socket took it. */
    fun send(since: Int, frame: () -> Boolean): MicSend = synchronized(lock) {
        when {
            muted || mutes != since -> MicSend.MUTED
            frame() -> MicSend.SENT
            else -> MicSend.FAILED
        }
    }
}
