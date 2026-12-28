package com.domovoi.app.ui.stage

import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.MutableState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import kotlinx.coroutines.delay

/** True once [stage] has been on screen long enough for its slow line. */
@Composable
internal fun rememberSlow(stage: Stage?, readyAt: Long? = null): Boolean {
    val enteredAt = remember(stage) { System.currentTimeMillis() }
    var slow by remember(stage) { mutableStateOf(false) }
    LaunchedEffect(stage, readyAt) {
        val at = stage?.let { stageSlowAt(it, enteredAt, readyAt) } ?: return@LaunchedEffect
        delay((at - System.currentTimeMillis()).coerceAtLeast(0))
        slow = true
    }
    return slow
}

/**
 * Away chat's stage as it shows now, from the app's one [state]. [house]:
 * see [ChatStageState.update]. [active] false (the list while a conversation
 * is open): nothing, and the clock is left alone. Null: nothing to show.
 */
@Composable
internal fun rememberChatStageView(
    state: ChatStageState,
    status: ChatStatus,
    house: String,
    readyAt: Long?,
    active: Boolean = true,
): StageView? {
    var tick by remember { mutableIntStateOf(0) }
    if (!active) return null
    // Read, so that a tick draws this again.
    val now = if (tick >= 0) System.currentTimeMillis() else 0L
    state.update(status, house, now)
    val next = state.nextChange(status, readyAt, now)
    LaunchedEffect(next) {
        if (next != null) {
            delay((next - System.currentTimeMillis()).coerceAtLeast(0))
            tick++
        }
    }
    return state.view(status, readyAt, now)
}

/** The open sheet of a stage drawn by this caller: closed once the state on
 *  screen no longer offers it, so it can't come back on a later one. */
@Composable
internal fun rememberStageSheet(view: StageView?): MutableState<StageAction?> {
    val open = remember { mutableStateOf<StageAction?>(null) }
    val stale = open.value != null && (view == null || open.value !in view.actions)
    LaunchedEffect(stale) { if (stale) open.value = null }
    return open
}

