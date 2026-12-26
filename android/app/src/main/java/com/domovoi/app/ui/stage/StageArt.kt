package com.domovoi.app.ui.stage

import android.provider.Settings
import androidx.compose.foundation.Canvas
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.PathEffect
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.drawscope.scale
import androidx.compose.ui.graphics.drawscope.translate
import androidx.compose.ui.graphics.drawscope.withTransform
import androidx.compose.ui.graphics.vector.PathParser
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import kotlinx.coroutines.delay

/** The canvas of every scene, in its own units. */
const val SCENE_WIDTH = 240f
const val SCENE_HEIGHT = 126f

/** True while the system's "remove animations" setting is on; read again on
 *  each return to the screen. */
@Composable
internal fun rememberStillness(): Boolean {
    val context = LocalContext.current
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    fun read() = runCatching {
        Settings.Global.getFloat(context.contentResolver, Settings.Global.ANIMATOR_DURATION_SCALE, 1f) <= 0f
    }.getOrDefault(false)
    var still by remember { mutableStateOf(read()) }
    DisposableEffect(lifecycle) {
        val obs = LifecycleEventObserver { _, e -> if (e == Lifecycle.Event.ON_RESUME) still = read() }
        lifecycle.addObserver(obs)
        onDispose { lifecycle.removeObserver(obs) }
    }
    return still
}

/**
 * One scene. Decorative: nothing for a screen reader. It moves only while
 * the app is on screen and [animate], at most 30 frames a second, and rests
 * on its still frame after [StageMotion.REST_AFTER_MS], so a state that
 * lasts for minutes costs nothing. [paper] is the colour behind it.
 */
@Composable
internal fun StageArt(scene: StageScene, ink: Color, paper: Color, accent: Color, animate: Boolean, modifier: Modifier = Modifier) {
    val still = rememberStillness()
    val moves = animate && !still && StageMotion.periodMs(scene) > 0
    var pose by remember(scene) { mutableStateOf(StageMotion.still(scene)) }
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    LaunchedEffect(scene, moves, lifecycle) {
        if (!moves) {
            pose = StageMotion.still(scene)
            return@LaunchedEffect
        }
        lifecycle.repeatOnLifecycle(Lifecycle.State.STARTED) {
            val start = System.nanoTime()
            val end = if (StageMotion.once(scene)) StageMotion.periodMs(scene) else StageMotion.REST_AFTER_MS
            var t = 0L
            while (t < end) {
                // An unchanged pose (a loop's rest) redraws nothing.
                pose = StageMotion.pose(scene, t)
                delay(StageMotion.FRAME_MS)
                t = (System.nanoTime() - start) / 1_000_000
            }
            pose = StageMotion.still(scene)
        }
    }
    val paths = remember { ScenePaths() }
    Canvas(modifier.clearAndSetSemantics {}) {
        val k = minOf(size.width / SCENE_WIDTH, size.height / SCENE_HEIGHT)
        translate((size.width - SCENE_WIDTH * k) / 2, (size.height - SCENE_HEIGHT * k) / 2) {
            scale(k, k, Offset.Zero) {
                SceneDraw(this, paths, ink, paper, accent).draw(scene, pose)
            }
        }
    }
}

/** Parsed path data, once per scene on screen. */
private class ScenePaths {
    private val parsed = HashMap<String, Path>()
    fun of(d: String): Path = parsed.getOrPut(d) { PathParser().parsePathString(d).toPath() }
}

private class SceneDraw(
    private val s: DrawScope,
    private val paths: ScenePaths,
    private val ink: Color,
    private val paper: Color,
    private val accent: Color,
) {
    private val pen = Stroke(1.6f, cap = StrokeCap.Round, join = StrokeJoin.Round)

    private fun line(d: String, color: Color = ink, alpha: Float = 1f) = s.drawPath(paths.of(d), color, alpha, pen)

    /** Filled with the background, then outlined: hides what is behind. */
    private fun solid(d: String, alpha: Float = 1f) {
        s.drawPath(paths.of(d), paper, alpha)
        line(d, alpha = alpha)
    }

    private fun rotated(deg: Float, px: Float, py: Float, block: () -> Unit) =
        s.withTransform({ rotate(deg, Offset(px, py)) }) { block() }

    private fun moved(x: Float, y: Float, block: () -> Unit) = s.translate(x, y) { block() }

    private fun head(x: Float, y: Float, p: StagePose, a: Float = 1f) = moved(x - 32f, y - 30f) {
        rotated(p.head, 32f, 38f) {
            solid("M18.5 38 C18.5 27 24 22 32 22 C40 22 45.5 27 45.5 38 C40 43 24 43 18.5 38Z", a)
            rotated(p.earLeft, 25.5f, 28.5f) { line("M20.5 28.5 L19.5 16.5 L27 22.8 M21.4 20.6 L22.6 23.2", alpha = a) }
            rotated(p.earRight, 38.5f, 28.5f) { line("M43.5 28.5 L44.5 16.5 L37 22.8 M42.6 20.6 L41.4 23.2", alpha = a) }
            s.withTransform({ scale(1f, p.eyes, Offset(32f, 30.5f)) }) {
                for (cx in listOf(26f, 38f)) {
                    s.drawCircle(ink, 2.8f, Offset(cx, 30.5f), a, pen)
                    s.drawCircle(ink, 1.2f, Offset(cx + 0.8f, 29.8f), a)
                }
            }
            line("M31 34.8 L32 35.8 L33 34.8 M32 35.8 L32 36.8", alpha = a)
            line("M23 35.6 L16.5 34.6 M23 37 L17 37.6 M41 35.6 L47.5 34.6 M41 37 L47 37.6", alpha = a)
        }
    }

    private fun sit(x: Float, p: StagePose) = moved(x, 0f) {
        rotated(p.tail, 10f, 108f) { line("M10 108 C24 112 28 100 22 93 C19 90 15 93 18 96") }
        solid("M-9 90 C-16 98 -16 110 -11 112 L11 112 C16 110 16 98 9 90Z")
        line("M-4 112 L-4 102 M4 112 L4 102")
        head(0f, 80f, p)
    }

    private fun walker(x: Float, p: StagePose, a: Float) = moved(x + p.walk, 0f) {
        rotated(p.tail, -22f, 98f) { line("M-22 98 C-32 92 -32 80 -26 76", alpha = a) }
        rotated(p.legs, -16f, 102f) { line("M-16 102 L-16 112", alpha = a) }
        rotated(-p.legs, -9f, 103f) { line("M-9 103 L-9 112", alpha = a) }
        rotated(p.legs, 5f, 103f) { line("M5 103 L5 112", alpha = a) }
        rotated(-p.legs, 12f, 102f) { line("M12 102 L12 112", alpha = a) }
        solid("M-22 99 C-22 90 14 88 17 97 C16 107 -20 108 -22 99Z", a)
        head(14f, 85f, p, a)
    }

    private fun window(alpha: Float) {
        if (alpha > 0f) s.drawRect(accent, Offset(208f, 78f), Size(13f, 13f), alpha)
    }

    private fun house(p: StagePose, lit: Boolean = false, open: Boolean = false) {
        solid("M168 112 L168 68 L228 68 L228 112")
        line("M160 72 L198 40 L236 72")
        line("M216 55 L216 44 L225 44 L225 62")
        window(if (lit) 1f else p.glow)
        line("M208 78 h13 v13 h-13z M214.5 78 v13")
        if (open) {
            s.drawPath(paths.of("M178 112 V84 H196 V112 L190 122 H156Z"), accent, p.light)
            s.withTransform({ scale(p.door, 1f, Offset(178f, 84f)) }) {
                s.drawRect(paper, Offset(178f, 84f), Size(18f, 28f))
                s.drawRect(ink, Offset(178f, 84f), Size(18f, 28f), style = pen)
            }
        } else {
            s.drawRect(ink, Offset(178f, 84f), Size(18f, 28f), style = pen)
            s.drawCircle(ink, 1.5f, Offset(192f, 99f))
        }
    }

    private fun ground() = line("M4 112 L236 112")

    private fun path() = s.drawLine(
        ink, Offset(20f, 120f), Offset(180f, 118f), 3f, StrokeCap.Round,
        PathEffect.dashPathEffect(floatArrayOf(1f, 8f)),
    )

    private fun phoneString(d: String) {
        solid("M65 90 h10 v12 h-10z")
        line("M65 94 h10 M65 98 h10")
        line(d)
    }

    fun draw(scene: StageScene, p: StagePose) {
        when (scene) {
            StageScene.Connecting -> {
                ground(); path(); house(p); walker(34f, p, p.walkAlpha)
            }
            StageScene.GettingReady -> {
                ground(); house(p)
                line("M160 112 V90")
                s.drawRect(accent, Offset(156f, 82f), Size(8f, 9f), p.lantern)
                line("M155 82 h10 l-5 -5z M156 91 h8")
                sit(108f, p)
            }
            StageScene.Ready -> {
                ground(); path(); house(p, lit = p.light > 0f, open = true)
                walker(122f, p, 1f)
            }
            StageScene.Waiting -> {
                ground(); path(); house(p); sit(84f, p)
                solid("M106 98 h24 v14 h-24z")
                line("M106 98 l12 8 l12 -8")
            }
            StageScene.Restarting -> {
                ground(); house(p)
                z(p.zOne, "M222 38 h7 l-7 7 h7")
                z(p.zTwo, "M234 30 h5 l-5 5 h5")
                if (p.puff >= 0f) {
                    s.drawCircle(ink, 3f + p.puff * 3f, Offset(220.5f, 40f - p.puff * 22f), 1f - p.puff, pen)
                }
                s.withTransform({ scale(1f, p.breathe, Offset(130f, 112f)) }) {
                    solid("M108 112 C104 90 150 88 152 112Z")
                    line("M112 112 C128 104 144 104 156 110")
                }
                head(122f, 100f, p)
            }
            StageScene.CantReach -> {
                line("M4 112 H112 L116 120 M148 122 L152 112 H236")
                s.withTransform({
                    translate(70f, 39f)
                    scale(0.65f, 0.65f, Offset.Zero)
                }) { house(p) }
                sit(72f, p)
            }
            StageScene.Off -> {
                ground(); house(p)
                line("M187 84 L182 92 M187 84 L192 92")
                s.drawCircle(paper, 8f, Offset(187f, 99f))
                s.drawCircle(ink, 8f, Offset(187f, 99f), style = pen)
                line("M182 99 H192")
                sit(130f, p)
            }
            StageScene.Ringing -> {
                ground(); house(p, lit = true)
                rotated(p.bell, 198f, 12f) {
                    solid("M188 26 C188 8 208 8 208 26 L212 30 H184Z")
                    s.drawCircle(accent, 3f, Offset(198f, 33f))
                }
                line("M178 12 C173 18 173 26 178 32 M218 12 C223 18 223 26 218 32", alpha = p.arcs)
                sit(90f, p)
            }
            StageScene.Asking -> {
                ground(); house(p, lit = true); phoneString("M75 96 Q140 102 208 86")
                line("M226 74 C232 80 232 90 226 96 M234 70 C242 80 242 92 234 100", alpha = p.arcs)
                sit(42f, p)
            }
            StageScene.CallConnecting -> {
                ground(); house(p); phoneString("M75 96 Q132 128 208 86")
                val t = p.dot
                val x = 82f + 104f * t
                val y = if (t < 0.5f) 100f + 20f * t else 110f - 32f * (t - 0.5f)
                s.drawCircle(accent, 4f, Offset(x, y))
                sit(42f, p)
            }
            StageScene.InCall -> {
                ground(); house(p, lit = true)
                moved(0f, p.ripple) { phoneString("M75 96 L208 86") }
                sit(42f, p)
            }
            StageScene.NoPath -> {
                ground(); house(p)
                phoneString("M75 96 C100 104 112 100 118 110 M116 108 l-4 5 M118 110 l4 4")
                sit(42f, p)
            }
            StageScene.CantCall, StageScene.Ended -> {
                ground(); house(p); sit(128f, p)
            }
        }
    }

    private fun z(at: Float, d: String) {
        if (at < 0f) return
        val alpha = if (at < 0.3f) at / 0.3f else (1f - at) / 0.7f
        moved(10f * at, 6f - 22f * at) { line(d, alpha = alpha.coerceIn(0f, 1f)) }
    }
}
