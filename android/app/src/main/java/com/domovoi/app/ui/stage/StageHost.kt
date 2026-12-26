package com.domovoi.app.ui.stage

import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.MutableState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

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
 * Away chat's stage as it shows now: [status]'s state (a plain "connecting"
 * only after a second), its slow line in time, and "Connected to your house"
 * once after a real wait. Null: nothing to show.
 */
@Composable
internal fun rememberChatStageView(status: ChatStatus, readyAt: Long?): StageView? {
    val view = status.view
    val stage = view?.stage
    val tracker = remember { ReadyTracker() }
    var ready by remember(status.connected) { mutableStateOf(false) }
    LaunchedEffect(stage, status.connected) {
        if (tracker.update(status, System.currentTimeMillis())) {
            ready = true
            delay(ReadyTracker.SHOW_MS)
            ready = false
        }
    }
    val connecting = stage == Stage.Connecting
    var appeared by remember(connecting) { mutableStateOf(false) }
    LaunchedEffect(connecting) {
        if (connecting) {
            delay(ReadyTracker.APPEAR_MS)
            appeared = true
        }
    }
    val slow = rememberSlow(stage, readyAt)
    return when {
        view != null -> if (connecting && !appeared) null else view.copy(slow = slow)
        ready && status.connected -> StageView(Stage.Ready)
        else -> null
    }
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

/** "Try now" on one state: [trying] while it runs, [failed] how often it has
 *  just failed here, so that a repeat failure is seen and said. */
internal class TryNow {
    var trying by mutableStateOf(false)
        private set
    var failed by mutableIntStateOf(0)
        private set

    fun run(scope: CoroutineScope, check: suspend () -> Boolean, onOk: () -> Unit) {
        if (trying) return
        trying = true
        scope.launch {
            try {
                if (check()) onOk() else failed++
            } finally {
                trying = false
            }
        }
    }

    /** [view] as it shows now: no "still couldn't" while a try is running. */
    fun on(view: StageView): StageView = view.copy(retried = if (trying) 0 else failed)
}

@Composable
internal fun rememberTryNow(stage: Stage?): TryNow = remember(stage) { TryNow() }
