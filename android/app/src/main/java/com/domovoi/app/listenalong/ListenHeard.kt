package com.domovoi.app.listenalong

/*
 * Where the room's song is AS THIS PHONE HEARS IT, for the lyrics of
 * listening along (1.6.2; the dashboard's rule, web/static/player.jsx
 * `readRoom`). The stream runs a second or three behind the rooms, so the
 * room's `elapsed_sec` less what the phone has received but not yet played
 * ([ListenEngine.aheadMs]) is where the music in the person's ear is.
 */

/**
 * One reading: at [readAtMs] ([android.os.SystemClock.elapsedRealtime]) the
 * phone was hearing [positionSec] of [trackId] (null: not a library song, so
 * no lyrics), running on if [playing]. [measured]: some reading of this
 * session knew how far behind the phone is; the lyrics' timing nudge is kept
 * apart from the room's own then, because the delay is already taken off.
 */
data class HeardReading(
    val trackId: Long?,
    val positionSec: Double,
    val readAtMs: Long,
    val playing: Boolean,
    val durationSec: Double?,
    val measured: Boolean,
)

/**
 * How far behind the stream the phone is, steadied: the player's buffer
 * swings between one and two seconds, so the middle of the last few samples
 * is used and a line doesn't hop back and forth.
 */
internal class HeardLag {
    private val samples = ArrayDeque<Long>()

    /** Forget them: another stream. */
    fun reset() = samples.clear()

    /** Adds [aheadMs] (ignored when unknown or not believable) and gives the
     *  middle one in seconds; null when nothing was ever known. */
    fun add(aheadMs: Long?): Double? {
        if (aheadMs != null && aheadMs >= 0 && aheadMs < MAX_AHEAD_MS) {
            samples.addLast(aheadMs)
            while (samples.size > KEEP) samples.removeFirst()
        }
        if (samples.isEmpty()) return null
        return samples.sorted()[samples.size / 2] / 1000.0
    }

    private companion object {
        const val KEEP = 5
        const val MAX_AHEAD_MS = 30_000L
    }
}

/**
 * The reading after [before], from the room's [trackId] at [elapsedSec],
 * with the phone [behindSec] behind (null: unknown, taken as none). A paused
 * room has nothing left on the way, so nothing is taken off. When the room
 * has just gone to another song and the phone is still hearing the end of
 * the last one, the last one is kept.
 */
internal fun nextHeard(
    before: HeardReading?,
    trackId: Long?,
    state: String,
    elapsedSec: Double?,
    durationSec: Double?,
    behindSec: Double?,
    nowMs: Long,
): HeardReading {
    val playing = state == "play"
    val at = (elapsedSec ?: 0.0) - (if (playing) behindSec ?: 0.0 else 0.0)
    if (before != null && playing && before.playing && before.trackId != trackId && at < 0) return before
    val position = at.coerceAtLeast(0.0)
    // Still paused at the same place: the same reading, so nothing that
    // watches the listening state is woken for it.
    if (before != null && !playing && !before.playing && before.trackId == trackId &&
        before.positionSec == position && before.durationSec == durationSec
    ) {
        return before
    }
    return HeardReading(
        trackId = trackId,
        positionSec = position,
        readAtMs = nowMs,
        playing = playing,
        durationSec = durationSec,
        measured = before?.measured == true || behindSec != null,
    )
}
