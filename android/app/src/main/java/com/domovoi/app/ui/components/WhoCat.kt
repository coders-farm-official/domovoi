package com.domovoi.app.ui.components

import android.provider.Settings
import androidx.compose.foundation.Image
import androidx.compose.foundation.layout.size
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.runtime.withFrameMillis
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ColorFilter
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.graphics.vector.RenderVectorGroup
import androidx.compose.ui.graphics.vector.VectorConfig
import androidx.compose.ui.graphics.vector.VectorProperty
import androidx.compose.ui.graphics.vector.addPathNodes
import androidx.compose.ui.graphics.vector.rememberVectorPainter
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import com.domovoi.app.net.CatMotion
import com.domovoi.app.net.CatPose
import kotlinx.coroutines.delay

/**
 * The curious cat on "Who's using this phone?": web/static/img/who-cat.svg
 * (viewBox 0 0 64 48, line art in the text colour) drawn natively, with its
 * named parts kept as groups (`head` with `ear-left`, `ear-right` and
 * `eyes`; `tail`) so they move on their own: a head tilt, an ear twitch, a
 * blink, the tail's sway, once when it appears and now and then after
 * (net/ClaimApproval.kt [CatMotion]). Still while the system's animator
 * duration scale is 0 (remove animations). Decorative: no description.
 */
object WhoCat {
    /** The SVG's own paths, word for word; circles as two arcs. */
    private fun circle(cx: Float, cy: Float, r: Float) =
        "M${cx - r} $cy a$r $r 0 1 0 ${2 * r} 0 a$r $r 0 1 0 ${-2 * r} 0"

    val image: ImageVector by lazy {
        val ink = SolidColor(Color.Black)
        fun ImageVector.Builder.line(d: String) = addPath(
            pathData = addPathNodes(d), stroke = ink, strokeLineWidth = 1.6f,
            strokeLineCap = StrokeCap.Round, strokeLineJoin = StrokeJoin.Round,
        )
        fun ImageVector.Builder.dot(d: String) = addPath(pathData = addPathNodes(d), fill = ink)
        ImageVector.Builder("who-cat", 64.dp, 48.dp, 64f, 48f).apply {
            // <g transform="rotate(-12 32 39)">
            addGroup(name = "lean", rotate = -12f, pivotX = 32f, pivotY = 39f)
            // The pivots are the SVG's transform-origins on each part's box.
            addGroup(name = "head", pivotX = 32f, pivotY = 38f)
            line("M18.5 38 C18.5 27 24 22 32 22 C40 22 45.5 27 45.5 38")
            addGroup(name = "ear-left", pivotX = 25.5f, pivotY = 28.5f)
            line("M20.5 28.5 L19.5 16.5 L27 22.8 M21.4 20.6 L22.6 23.2")
            clearGroup()
            addGroup(name = "ear-right", pivotX = 38.5f, pivotY = 28.5f)
            line("M43.5 28.5 L44.5 16.5 L37 22.8 M42.6 20.6 L41.4 23.2")
            clearGroup()
            addGroup(name = "eyes", pivotX = 32f, pivotY = 30.5f)
            line(circle(26f, 30.5f, 2.8f))
            line(circle(38f, 30.5f, 2.8f))
            dot(circle(26.8f, 29.8f, 1.2f))
            dot(circle(38.8f, 29.8f, 1.2f))
            clearGroup()
            line("M31 34.8 L32 35.8 L33 34.8 M32 35.8 L32 36.8")
            line("M23 35.6 L16.5 34.6 M23 37 L17 37.6 M41 35.6 L47.5 34.6 M41 37 L47 37.6")
            clearGroup() // head
            clearGroup() // lean
            line("M4 40 L60 40")
            line("M19.5 40 C19.5 37.4 24.5 37.4 24.5 40 M21.2 38.6 L21.2 40 M22.8 38.6 L22.8 40")
            line("M39.5 40 C39.5 37.4 44.5 37.4 44.5 40 M41.2 38.6 L41.2 40 M42.8 38.6 L42.8 40")
            addGroup(name = "tail", pivotX = 51f, pivotY = 40f)
            line("M51 40 C55.5 38.5 57 33.5 54 30.5 C52.5 29 50.5 30 51.5 31.5")
            clearGroup()
        }.build()
    }

    /** The pose as per-group overrides for the vector painter. */
    fun configs(p: CatPose): Map<String, VectorConfig> = mapOf(
        "head" to rotation(p.head),
        "ear-left" to rotation(p.earLeft),
        "ear-right" to rotation(p.earRight),
        "tail" to rotation(p.tail),
        "eyes" to object : VectorConfig {
            @Suppress("UNCHECKED_CAST")
            override fun <T> getOrDefault(property: VectorProperty<T>, defaultValue: T): T =
                if (property == VectorProperty.ScaleY) p.eyes as T else defaultValue
        },
    )

    private fun rotation(deg: Float) = object : VectorConfig {
        @Suppress("UNCHECKED_CAST")
        override fun <T> getOrDefault(property: VectorProperty<T>, defaultValue: T): T =
            if (property == VectorProperty.Rotation) deg as T else defaultValue
    }

    /** The system's animator duration scale (0: remove animations). */
    fun animatorScale(context: android.content.Context): Float = runCatching {
        Settings.Global.getFloat(context.contentResolver, Settings.Global.ANIMATOR_DURATION_SCALE, 1f)
    }.getOrDefault(1f)
}

/** The cat, tinted [tint] (the theme's muted text colour), [size] wide. */
@Composable
fun WhoCatArt(tint: Color, modifier: Modifier = Modifier, width: Int = 72) {
    val context = LocalContext.current
    val moves = remember { CatMotion.animates(WhoCat.animatorScale(context)) }
    var pose by remember { mutableStateOf(CatPose.STILL) }
    if (moves) {
        LaunchedEffect(Unit) {
            val random = java.util.Random()
            delay(400)
            while (true) {
                // One bout, frame by frame, then a pause of its own length.
                val start = withFrameMillis { it }
                var t = 0L
                while (t < CatMotion.BOUT_MS) {
                    t = withFrameMillis { it } - start
                    pose = CatMotion.pose(t)
                }
                pose = CatPose.STILL
                delay(CatMotion.nextPauseMs(random))
            }
        }
    }
    val image = WhoCat.image
    val painter = rememberVectorPainter(
        defaultWidth = image.defaultWidth,
        defaultHeight = image.defaultHeight,
        viewportWidth = image.viewportWidth,
        viewportHeight = image.viewportHeight,
        name = image.name,
        tintColor = image.tintColor,
        tintBlendMode = image.tintBlendMode,
        autoMirror = false,
    ) { _, _ -> RenderVectorGroup(image.root, WhoCat.configs(pose)) }
    Image(
        painter = painter,
        contentDescription = null,
        colorFilter = ColorFilter.tint(tint),
        modifier = modifier.size(width.dp, (width * 48 / 64).dp),
    )
}
