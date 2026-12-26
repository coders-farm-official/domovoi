package com.domovoi.app.ui.stage

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.ime
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.MutableState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.PathEffect
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.drawscope.scale
import androidx.compose.ui.graphics.vector.PathParser
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextDecoration
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.domovoi.app.R
import com.domovoi.app.calls.CallSheet
import com.domovoi.app.ui.theme.Domovoi
import kotlinx.coroutines.delay

/** Full: an empty conversation or chat list, and the call screen. Strip:
 *  when messages, chats or the keyboard are on screen. */
enum class StageSize { Full, Strip }

/** Said once per state across the screens that show it. */
private val announcements = AnnounceMemory()

/** The status colours, darker (light) or lighter (dark) than the theme's
 *  dots so that the words keep their contrast. */
@Composable
internal fun stageToneColor(tone: StageTone): Color {
    val dark = Domovoi.colors.isDark
    return when (tone) {
        StageTone.Ok -> if (dark) Color(0xFF6FD47C) else Color(0xFF1D7A32)
        StageTone.Wait -> if (dark) Color(0xFFFFB15C) else Color(0xFF8A5200)
        StageTone.Bad -> if (dark) Color(0xFFFF8A85) else Color(0xFFB3261E)
        StageTone.Neutral -> Domovoi.colors.fgMuted
    }
}

/**
 * The house stage: the picture, the badge, the headline, one "what's next"
 * line and the state's buttons. "Why is this slow?" and "What can I do?"
 * open their own short sheets; every other button goes to [onAction].
 * [actions] is what to offer (a button that can't change anything is left out
 * by the caller).
 */
@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun HouseStage(
    view: StageView,
    size: StageSize,
    modifier: Modifier = Modifier,
    actions: List<StageAction> = view.actions,
    enabled: (StageAction) -> Boolean = { true },
    muted: Boolean = false,
    speaker: Boolean = false,
    /** "Try now" is running: the button says so. */
    trying: Boolean = false,
    paper: Color = Domovoi.colors.canvas,
    /** The open sheet: held by a caller that draws the stage in more than one
     *  place, so the keyboard closing doesn't close it. */
    openSheet: MutableState<StageAction?> = remember { mutableStateOf(null) },
    onAction: (StageAction) -> Unit = {},
) {
    var sheet by openSheet
    val fontScale = LocalDensity.current.fontScale
    val keyboardUp = WindowInsets.ime.getBottom(LocalDensity.current) > 0
    val screenHeight = LocalConfiguration.current.screenHeightDp
    val headline = stringResource(view.stage.headline, view.name)
    val lines = view.text?.let { listOf(it) } ?: view.nextIds.map { stringResource(it) }
    val badge = stringResource(view.stage.badgeWord)
    val spokenNow = stageSpoken(badge, headline, stageSpoken("", "", lines.joinToString(" ")))

    fun act(a: StageAction) {
        if (a == StageAction.WhySlow || a == StageAction.WhatCanIDo) sheet = a else onAction(a)
    }

    val buttons: @Composable () -> Unit = {
        if (actions.isNotEmpty()) {
            FlowRow(
                Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(
                    8.dp, if (size == StageSize.Strip) Alignment.Start else Alignment.CenterHorizontally,
                ),
                verticalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                actions.forEach { a ->
                    StageButton(a, view.stage, muted, speaker, trying, enabled(a)) { act(a) }
                }
            }
        }
    }

    if (size == StageSize.Strip) {
        Row(
            modifier.fillMaxWidth()
                .heightIn(min = 56.dp, max = if (keyboardUp) 96.dp else maxOf(56, screenHeight * 3 / 10).dp)
                .verticalScroll(rememberScrollState())
                .padding(vertical = 4.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            if (fontScale <= 1.3f) {
                StageArt(
                    view.stage.scene, Domovoi.colors.fgMuted, paper, Domovoi.colors.brand,
                    animate = !keyboardUp, modifier = Modifier.size(84.dp, 44.dp),
                )
            }
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                // With the keyboard up there is room for the badge and headline
                // only; a screen reader still hears the rest.
                StageWords(view, badge, headline, if (keyboardUp) emptyList() else lines, spokenNow, centred = false)
                if (!keyboardUp) buttons()
            }
        }
    } else {
        val artHeight = when {
            fontScale > 1.7f -> 0.dp
            fontScale > 1.3f || screenHeight < 480 -> 80.dp
            else -> 168.dp
        }
        Column(
            modifier.fillMaxWidth().padding(horizontal = 8.dp, vertical = 8.dp),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            if (artHeight > 0.dp) {
                StageArt(
                    view.stage.scene, Domovoi.colors.fgMuted, paper, Domovoi.colors.brand,
                    animate = true, modifier = Modifier.widthIn(max = 320.dp).fillMaxWidth().height(artHeight),
                )
            }
            StageWords(view, badge, headline, lines, spokenNow, centred = true)
            buttons()
        }
    }

    sheet?.let { which ->
        val why = which == StageAction.WhySlow
        StageSheet(
            title = stringResource(if (why) R.string.stage_why_slow else R.string.stage_what_can_i_do),
            body = stringResource(if (why) R.string.stage_why_slow_body else R.string.stage_what_can_i_do_body),
            onClose = { sheet = null },
        )
    }
}

/**
 * The badge, headline and "what's next" as one thing to a screen reader,
 * said politely when the state changes: not for a state shorter than a
 * second, not for one said within the last 30 seconds, never for the picture.
 */
@Composable
private fun StageWords(
    view: StageView,
    badge: String,
    headline: String,
    lines: List<String>,
    spokenNow: String,
    centred: Boolean,
) {
    var spoken by remember { mutableStateOf("") }
    var live by remember { mutableStateOf(false) }
    LaunchedEffect(spokenNow, view.retried) {
        live = false
        delay(1_000)
        val fresh = announcements.shouldAnnounce("${view.stage.wire}|${view.slow}|$headline", System.currentTimeMillis())
        // The 30 s quiet is for chat's connecting and waiting; a call the
        // person placed again says how it went again.
        live = fresh || view.stage.call || view.retried > 0
        spoken = spokenNow + "\u200B".repeat(view.retried % 2)
    }
    Column(
        Modifier.fillMaxWidth().clearAndSetSemantics {
            // A first appearance reads its badge, then the whole line arrives
            // as a change, which is what gets it spoken.
            contentDescription = spoken.ifEmpty { badge }
            heading()
            if (live) liveRegion = LiveRegionMode.Polite
        },
        horizontalAlignment = if (centred) Alignment.CenterHorizontally else Alignment.Start,
        verticalArrangement = Arrangement.spacedBy(if (centred) 8.dp else 2.dp),
    ) {
        val align = if (centred) TextAlign.Center else TextAlign.Start
        StatusChip(view.stage.badge, view.stage.tone, badge)
        Text(
            headline,
            style = if (centred) {
                MaterialTheme.typography.headlineLarge.copy(fontSize = 22.sp, lineHeight = 27.sp)
            } else {
                MaterialTheme.typography.titleSmall.copy(fontWeight = FontWeight.SemiBold)
            },
            color = Domovoi.colors.fg,
            textAlign = align,
        )
        if (lines.isNotEmpty()) {
            Text(
                lines.joinToString("\n"),
                style = if (centred) MaterialTheme.typography.bodyLarge else MaterialTheme.typography.bodySmall,
                color = Domovoi.colors.fgMuted,
                textAlign = align,
                modifier = if (centred) Modifier.widthIn(max = 320.dp) else Modifier,
            )
        }
    }
}

@Composable
private fun StageButton(
    action: StageAction,
    stage: Stage,
    muted: Boolean,
    speaker: Boolean,
    trying: Boolean,
    enabled: Boolean,
    onClick: () -> Unit,
) {
    val label = stringResource(
        when (action) {
            StageAction.WhySlow -> R.string.stage_why_slow
            StageAction.WhatCanIDo -> R.string.stage_what_can_i_do
            StageAction.TryNow -> if (trying) R.string.stage_trying else R.string.stage_try_now
            StageAction.DontSend -> R.string.stage_dont_send
            StageAction.Ok -> R.string.stage_ok
            StageAction.Decline -> R.string.stage_decline
            StageAction.Answer -> R.string.stage_answer
            StageAction.Mute -> if (muted) R.string.stage_unmute else R.string.stage_mute
            StageAction.Speaker -> if (speaker) R.string.stage_speaker_off else R.string.stage_speaker
            StageAction.HangUp -> R.string.stage_hang_up
            StageAction.TryAgain -> R.string.stage_try_again
            StageAction.SendMessage -> R.string.stage_send_message
            StageAction.Close -> R.string.stage_close
        },
    )
    val height = Modifier.heightIn(min = 48.dp)
    val primary = action == StageAction.TryNow || action == StageAction.TryAgain || action == StageAction.Answer ||
        (action == StageAction.SendMessage && stage == Stage.CallBlocked)
    val quiet = action == StageAction.WhySlow || action == StageAction.WhatCanIDo ||
        (action == StageAction.Close && stage.actions.size > 1)
    when {
        primary -> Button(
            onClick = onClick, enabled = enabled, modifier = height,
            colors = ButtonDefaults.buttonColors(containerColor = Domovoi.colors.brand, contentColor = Domovoi.colors.brandFg),
        ) { Text(label) }
        action == StageAction.Decline || action == StageAction.HangUp -> OutlinedButton(
            onClick = onClick, enabled = enabled, modifier = height,
            colors = ButtonDefaults.outlinedButtonColors(contentColor = stageToneColor(StageTone.Bad)),
        ) { Text(label, fontWeight = FontWeight.SemiBold) }
        quiet -> TextButton(onClick = onClick, enabled = enabled, modifier = height) {
            Text(label, color = Domovoi.colors.fgMuted, textDecoration = TextDecoration.Underline)
        }
        else -> OutlinedButton(onClick = onClick, enabled = enabled, modifier = height) {
            Text(label, color = Domovoi.colors.fg)
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun StageSheet(title: String, body: String, onClose: () -> Unit) {
    CallSheet(onDismissRequest = onClose, containerColor = Domovoi.colors.card) {
        Column(
            Modifier.fillMaxWidth().verticalScroll(rememberScrollState()).padding(horizontal = 20.dp).padding(bottom = 20.dp)
                .navigationBarsPadding(),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Text(title, style = MaterialTheme.typography.titleLarge, color = Domovoi.colors.fg, modifier = Modifier.semantics { heading() })
            Text(body, style = MaterialTheme.typography.bodyLarge, color = Domovoi.colors.fgMuted)
            TextButton(onClick = onClose, modifier = Modifier.heightIn(min = 48.dp)) {
                Text(stringResource(R.string.stage_close))
            }
        }
    }
}

/** A badge: its own shape and, when [word] is given, a word, in the tone's colour. */
@Composable
internal fun StatusChip(badge: StageBadge, tone: StageTone, word: String?, modifier: Modifier = Modifier) {
    val color = stageToneColor(tone)
    Row(
        modifier.border(1.5.dp, color, RoundedCornerShape(999.dp)).padding(horizontal = 10.dp, vertical = 3.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        BadgeShape(badge, color)
        if (word != null) {
            Text(word, style = MaterialTheme.typography.labelMedium, color = color, fontWeight = FontWeight.SemiBold)
        }
    }
}

/** Drawn on a 16 x 16 grid, as the mockup's icons. */
@Composable
private fun BadgeShape(badge: StageBadge, color: Color) {
    val path = remember(badge) {
        val d = when (badge) {
            StageBadge.Check -> "M4.5 8.2 L7 10.7 L11.5 5.8"
            StageBadge.Pause -> "M5.5 3 V13 M10.5 3 V13"
            StageBadge.Warn -> "M8 2 L15 14 H1Z M8 6.5 V9.5 M8 11.8 v.2"
            StageBadge.No -> "M3.5 3.5 L12.5 12.5"
            StageBadge.Bell -> "M4 11 V7 a4 4 0 0 1 8 0 v4 l1.5 1.5 h-11z M7 14.5 h2"
            StageBadge.Info -> "M8 7.5 V11.5 M8 4.8 v.2"
            StageBadge.Spin, StageBadge.Stop -> "M0 0"
        }
        PathParser().parsePathString(d).toPath()
    }
    Canvas(Modifier.size(14.dp).clearAndSetSemantics {}) {
        scale(size.width / 16f, size.height / 16f, Offset.Zero) {
            val pen = Stroke(1.7f, cap = StrokeCap.Round, join = StrokeJoin.Round)
            badgeRing(badge, color, pen)
            if (badge == StageBadge.Stop) drawRect(color, Offset(4f, 4f), Size(8f, 8f))
            drawPath(path, color, style = pen)
        }
    }
}

private fun DrawScope.badgeRing(badge: StageBadge, color: Color, pen: Stroke) {
    val centre = Offset(8f, 8f)
    when (badge) {
        StageBadge.Spin -> drawCircle(
            color, 6f, centre,
            style = Stroke(1.7f, cap = StrokeCap.Round, pathEffect = PathEffect.dashPathEffect(floatArrayOf(4f, 3.4f))),
        )
        StageBadge.Check -> drawCircle(color, 7f, centre, style = pen)
        StageBadge.No, StageBadge.Info -> drawCircle(color, 6.5f, centre, style = pen)
        else -> Unit
    }
}
