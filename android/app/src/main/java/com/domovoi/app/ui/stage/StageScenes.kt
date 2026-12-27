package com.domovoi.app.ui.stage

/*
 * Where each part of a scene is, [sceneMs] into its loop. Pure, so the motion
 * is tested without a screen. A scene canvas is 240 x 126 units (ground line,
 * a small house on the right, the cat); StageArt.kt draws it.
 */

data class StagePose(
    /** The walking cat's way along the path, in canvas units. */
    val walk: Float = 0f,
    val walkAlpha: Float = 1f,
    /** The legs' swing in degrees (the two pairs swing opposite ways). */
    val legs: Float = 0f,
    val head: Float = 0f,
    val earLeft: Float = 0f,
    val earRight: Float = 0f,
    /** 1: open eyes. */
    val eyes: Float = 1f,
    val tail: Float = 0f,
    val lantern: Float = 1f,
    /** Alpha of the window's glow (never stays lit while getting ready). */
    val glow: Float = 0f,
    /** Alpha of the light on the path from the open door. */
    val light: Float = 0f,
    /** 1: shut. */
    val door: Float = 1f,
    /** Each "z" from 0 (at the chimney) to 1 (gone); below 0: not there. */
    val zOne: Float = -1f,
    val zTwo: Float = -1f,
    val puff: Float = -1f,
    val breathe: Float = 1f,
    val bell: Float = 0f,
    val arcs: Float = 0f,
    /** The dot's way along the string, 0 to 1. */
    val dot: Float = 0.5f,
    /** The string's ripple, in canvas units. */
    val ripple: Float = 0f,
)

object StageMotion {
    /** Frames are drawn at most this often (30 a second). */
    const val FRAME_MS = 33L

    /** A loop rests on its still frame after this long in the same state. */
    const val REST_AFTER_MS = 60_000L

    /** The one-off "ready" scene's length. */
    const val READY_MS = 1_400L

    /** The loop's length, or 0 for a scene that doesn't move. */
    fun periodMs(scene: StageScene): Long = when (scene) {
        StageScene.Connecting -> 6_000
        StageScene.GettingReady -> 3_000
        StageScene.Ready -> READY_MS
        StageScene.Waiting -> 4_000
        StageScene.Restarting -> 4_000
        StageScene.CantReach -> 10_000
        StageScene.Ringing -> 2_000
        StageScene.Asking -> 1_500
        StageScene.CallConnecting -> 1_800
        StageScene.InCall -> 4_000
        StageScene.NoPath, StageScene.CantCall -> 4_000
        StageScene.Off, StageScene.Ended -> 0
    }

    /** Played once, then held. */
    fun once(scene: StageScene): Boolean =
        scene == StageScene.Ready || scene == StageScene.NoPath || scene == StageScene.CantCall

    /** The frame for reduced motion, a paused or a resting scene. */
    fun still(scene: StageScene): StagePose = when (scene) {
        StageScene.Connecting -> StagePose(walk = 34f)
        StageScene.GettingReady -> StagePose(glow = 0.35f)
        StageScene.Ready -> StagePose(walk = 52f, door = 0.18f, light = 0.55f)
        StageScene.Restarting -> StagePose(zOne = 0.4f)
        StageScene.Ringing -> StagePose(bell = 16f, arcs = 1f)
        StageScene.Asking -> StagePose(arcs = 1f)
        StageScene.InCall -> StagePose(eyes = 0.5f)
        else -> StagePose()
    }

    /** The pose [t] ms after the scene began. */
    fun pose(scene: StageScene, t: Long): StagePose {
        val period = periodMs(scene)
        if (period == 0L || t < 0) return still(scene)
        if (once(scene) && t >= period) return still(scene)
        val p = t % period
        return when (scene) {
            StageScene.Connecting -> connecting(p)
            StageScene.GettingReady -> StagePose(
                lantern = keyed(p, longs(0, 300, 420, 600, 2_550, 3_000), floats(0.2f, 1f, 0.5f, 1f, 1f, 0.2f)),
                glow = keyed(p, longs(900, 1_650, 2_700), floats(0f, 0.5f, 0f)),
                head = keyed(p, longs(1_800, 2_040, 2_400, 3_000), floats(0f, -7f, -7f, 0f)),
                tail = keyed(p, longs(0, 750, 1_500, 2_250, 3_000), floats(0f, -10f, 0f, 7f, 0f)),
            )
            StageScene.Ready -> StagePose(
                light = keyed(p, longs(300, 500), floats(0f, 0.55f)),
                door = keyed(p, longs(500, 800), floats(1f, 0.18f)),
                walk = keyed(p, longs(700, 1_400), floats(0f, 52f)),
                legs = if (p in 700..1_399) swing(p - 700) else 0f,
                tail = keyed(p, longs(0, 700, 1_050, 1_400), floats(0f, 0f, -10f, 0f)),
            )
            StageScene.Waiting -> StagePose(
                tail = keyed(p, longs(2_200, 2_600, 3_200, 4_000), floats(0f, -10f, 7f, 0f)),
                eyes = keyed(p, longs(1_000, 1_100, 1_200), floats(1f, 0.1f, 1f)),
            )
            StageScene.Restarting -> StagePose(
                zOne = p / 4_000f,
                zTwo = ((p + 2_400) % 4_000) / 4_000f,
                puff = if (p < 1_600) p / 1_600f else -1f,
                breathe = keyed(p, longs(0, 2_000, 4_000), floats(1f, 1.06f, 1f)),
            )
            StageScene.CantReach -> StagePose(
                head = keyed(p, longs(6_000, 6_600, 7_800, 8_400), floats(0f, -7f, -7f, 0f)),
                eyes = keyed(p, longs(8_600, 8_720, 8_840), floats(1f, 0.1f, 1f)),
            )
            StageScene.Ringing -> {
                val burst = p < 1_000
                val swing = keyed(p, longs(0, 160, 320, 480, 640, 800, 1_000), floats(0f, 18f, -18f, 18f, -18f, 8f, 0f))
                StagePose(
                    bell = swing,
                    arcs = if (burst) 1f else 0f,
                    earLeft = if (burst) -swing / 1.5f else 0f,
                    earRight = if (burst) swing / 1.5f else 0f,
                    tail = keyed(p, longs(0, 500, 1_000, 1_500, 2_000), floats(0f, -10f, 7f, -5f, 0f)),
                )
            }
            StageScene.Asking -> StagePose(arcs = keyed(p, longs(0, 150, 700, 900), floats(0f, 1f, 1f, 0f)))
            StageScene.CallConnecting -> StagePose(dot = p / 1_800f)
            StageScene.InCall -> StagePose(
                eyes = 0.5f,
                ripple = keyed(p, longs(3_200, 3_400, 3_600, 3_800, 4_000), floats(0f, -2f, 2f, -1f, 0f)),
            )
            StageScene.NoPath -> StagePose(head = keyed(p, longs(800, 1_100, 1_900, 2_300), floats(0f, -9f, -9f, 0f)))
            StageScene.CantCall -> StagePose(tail = keyed(p, longs(600, 1_100, 1_900, 2_600), floats(0f, -10f, 7f, 0f)))
            StageScene.Off, StageScene.Ended -> still(scene)
        }
    }

    /** Walks a third of the way, stops and looks, walks to the middle, sits.
     *  It never reaches the door. */
    private fun connecting(p: Long): StagePose {
        val walking = p < 2_400 || p in 3_200..4_999
        return StagePose(
            walk = keyed(p, longs(0, 2_400, 3_200, 5_000, 6_000), floats(0f, 32f, 32f, 62f, 62f)),
            walkAlpha = keyed(p, longs(0, 350, 5_700, 6_000), floats(0f, 1f, 1f, 0f)),
            legs = if (walking) swing(p) else 0f,
            earLeft = keyed(p, longs(2_500, 2_600, 2_700, 2_800), floats(0f, -12f, 7f, 0f)),
            earRight = keyed(p, longs(2_800, 2_900, 3_000, 3_100), floats(0f, -12f, 7f, 0f)),
            eyes = keyed(p, longs(5_350, 5_450, 5_550), floats(1f, 0.1f, 1f)),
        )
    }

    private fun swing(t: Long): Float = (kotlin.math.sin(t / 600.0 * 2 * Math.PI) * 22).toFloat()

    private fun longs(vararg v: Long) = v
    private fun floats(vararg v: Float) = v

    /** Linear between keyframes ([at] ms, [v] values), held at the ends. */
    private fun keyed(t: Long, at: LongArray, v: FloatArray): Float {
        if (t <= at.first()) return v.first()
        if (t >= at.last()) return v.last()
        val i = at.indexOfLast { it <= t }
        val f = (t - at[i]).toFloat() / (at[i + 1] - at[i])
        return v[i] + (v[i + 1] - v[i]) * f
    }
}
