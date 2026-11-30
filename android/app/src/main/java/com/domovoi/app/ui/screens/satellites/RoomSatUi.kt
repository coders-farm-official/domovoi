package com.domovoi.app.ui.screens.satellites

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.sizeIn
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Cancel
import androidx.compose.material.icons.outlined.CheckCircle
import androidx.compose.material.icons.outlined.GraphicEq
import androidx.compose.material.icons.outlined.Smartphone
import androidx.compose.material.icons.outlined.TabletAndroid
import androidx.compose.material.icons.outlined.Warning
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.PlainTooltip
import androidx.compose.material3.Text
import androidx.compose.material3.TooltipBox
import androidx.compose.material3.TooltipDefaults
import androidx.compose.material3.rememberTooltipState
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawWithContent
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import com.domovoi.app.ui.components.Tone
import com.domovoi.app.ui.components.toneColor
import com.domovoi.app.ui.theme.Domovoi

/*
 * The room cards' satellite icons and health (web components.jsx
 * SatelliteHealthIcons and styles.css .sat-hicon / .sat-hmark /
 * .room-health-label). Colours are the app's ok / warn / err / idle tokens;
 * every colour has its shape (dot, triangle, square, ring) and its words.
 */

fun satKindVector(icon: SatKindIcon): ImageVector = when (icon) {
    SatKindIcon.AudioLines -> Icons.Outlined.GraphicEq
    SatKindIcon.Smartphone -> Icons.Outlined.Smartphone
    SatKindIcon.Tablet -> Icons.Outlined.TabletAndroid
}

private fun roomShapeVector(shape: RoomHealthShape): ImageVector = when (shape) {
    RoomHealthShape.CircleCheck -> Icons.Outlined.CheckCircle
    RoomHealthShape.TriangleAlert -> Icons.Outlined.Warning
    RoomHealthShape.CircleX -> Icons.Outlined.Cancel
}

/** An icon's ink: green, yellow, red; muted for off and unknown. */
@Composable
fun satInk(state: String?): Color = when (state) {
    "ok", "warn", "down" -> toneColor(satTone(state))
    else -> Domovoi.colors.fgMuted
}

/** The shape cue: a filled dot, a triangle, a square, a hollow ring (and
 *  a plain grey mark for a state this app doesn't know). */
@Composable
fun SatMarkView(mark: SatMark, tone: Tone, modifier: Modifier = Modifier, size: Dp = 7.dp) {
    val color = toneColor(tone)
    val ring = toneColor(Tone.Idle)
    val card = Domovoi.colors.card
    Canvas(modifier.size(size)) {
        val w = this.size.width
        val h = this.size.height
        when (mark) {
            SatMark.Dot -> drawCircle(color, radius = w / 2)
            SatMark.Triangle -> drawPath(
                Path().apply { moveTo(w / 2, 0f); lineTo(w, h); lineTo(0f, h); close() },
                color,
            )
            SatMark.Square -> drawRoundRect(color, cornerRadius = CornerRadius(w * 0.14f))
            SatMark.Ring -> {
                drawCircle(card, radius = w / 2)
                drawCircle(ring, radius = w / 2 - w * 0.11f, style = Stroke(width = w * 0.22f))
            }
            SatMark.Plain -> drawRoundRect(ring, cornerRadius = CornerRadius(w * 0.14f))
        }
    }
}

/** A satellite's kind icon with its shape mark in the corner. */
@Composable
fun SatKindGlyph(sat: RoomSat, iconSize: Dp = 18.dp) {
    val icon = satKindIcon(sat.kind) ?: return
    val state = satState(sat)
    Box(Modifier.size(iconSize + 6.dp)) {
        Icon(
            satKindVector(icon), contentDescription = null, tint = satInk(state),
            modifier = Modifier.size(iconSize).align(Alignment.Center),
        )
        SatMarkView(
            satMark(state), satTone(state),
            modifier = Modifier.align(Alignment.BottomEnd),
            size = if (iconSize >= 18.dp) 8.dp else 7.dp,
        )
    }
}

/** A long-press tooltip with [text] (the accessibility name says it too). */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun Tip(text: String, content: @Composable () -> Unit) {
    TooltipBox(
        positionProvider = TooltipDefaults.rememberPlainTooltipPositionProvider(),
        tooltip = { PlainTooltip { Text(text) } },
        state = rememberTooltipState(),
    ) { content() }
}

/** One satellite's icon on a room card: a 48 dp target, its name and
 *  health as accessibility name and tooltip ("Kitchen Pi, online, needs
 *  upgrade"). */
@Composable
fun SatHealthIcon(sat: RoomSat, roomName: String, onClick: () -> Unit) {
    val name = satHealthName(sat, roomName)
    Tip(name) {
        Box(
            Modifier
                .size(48.dp)
                .clip(RoundedCornerShape(8.dp))
                .clickable(onClick = onClick)
                .semantics(mergeDescendants = true) {
                    contentDescription = name
                    role = Role.Button
                },
            contentAlignment = Alignment.Center,
        ) { SatKindGlyph(sat) }
    }
}

/** The room's roll-up in words with its shape (nothing for empty). */
@Composable
fun RoomHealthLabel(room: RoomInfo, modifier: Modifier = Modifier) {
    val h = room.health
    if (!roomHealthShown(h)) return
    val color = when (h!!.state) {
        "ok", "warn", "deaf" -> toneColor(roomTone(h.state))
        else -> Domovoi.colors.fgMuted
    }
    Tip(roomHealthName(room)) {
        Row(
            modifier.semantics(mergeDescendants = true) { contentDescription = roomHealthName(room) },
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            roomHealthShape(h.state)?.let {
                Icon(roomShapeVector(it), contentDescription = null, tint = color, modifier = Modifier.size(14.dp))
            }
            Text(
                h.label.orEmpty(), style = MaterialTheme.typography.labelMedium, color = color,
                maxLines = 1, overflow = TextOverflow.Ellipsis,
            )
        }
    }
}

/**
 * A room card's bottom row: the room's health label on the left, one icon
 * per satellite on the right, up to four, then "+N". Draws nothing when
 * the room has neither (an empty room, an older server).
 */
@Composable
fun SatelliteHealthIcons(
    room: RoomInfo,
    onSatellite: (String) -> Unit,
    onMore: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val row = satIconRow(room)
    if (row.empty && !roomHealthShown(room.health)) return
    Row(modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        Box(Modifier.weight(1f)) { RoomHealthLabel(room) }
        row.visible.forEach { s -> SatHealthIcon(s, room.title) { onSatellite(s.satellite_id) } }
        if (row.more > 0) {
            val name = satMoreName(row.more, room.title)
            Box(
                Modifier
                    .sizeIn(minWidth = 48.dp, minHeight = 48.dp)
                    .clip(RoundedCornerShape(8.dp))
                    .clickable(onClick = onMore)
                    .semantics(mergeDescendants = true) {
                        contentDescription = name
                        role = Role.Button
                    }
                    .padding(horizontal = 6.dp),
                contentAlignment = Alignment.Center,
            ) {
                Text(
                    satMoreLabel(row.more), style = MaterialTheme.typography.labelMedium,
                    fontFamily = FontFamily.Monospace, color = Domovoi.colors.fgMuted,
                )
            }
        }
    }
}

/** The card's thin edge in the room's colour (ok, warn, deaf only): a 3 dp
 *  bar on the left, drawn over the card (styles.css .sat-card-wrap::before). */
@Composable
fun Modifier.roomAccentEdge(state: String?): Modifier {
    val tone = roomAccent(state) ?: return this
    val color = toneColor(tone)
    return this.drawWithContent {
        drawContent()
        val w = 3.dp.toPx()
        val inset = minOf(12.dp.toPx(), size.height / 4)
        drawRoundRect(
            color, topLeft = Offset(0f, inset), size = Size(w, size.height - 2 * inset),
            cornerRadius = CornerRadius(w / 2),
        )
    }
}
