package com.domovoi.app.ui.stage

import com.domovoi.app.R
import com.domovoi.app.calls.AwayCallState
import com.domovoi.app.calls.AwayCallText
import com.domovoi.app.calls.CallWhy

/*
 * A call from away's real states (AwayCallEngine) to the designed ones.
 */

/** The state on screen. [connected]: an ended call had been up with the room
 *  (AwayCallEngine.endedInCall). Null: no call. */
fun callStatus(state: AwayCallState, muted: Boolean, connected: Boolean): StageView? = when (state) {
    AwayCallState.Idle -> null
    is AwayCallState.Connecting ->
        if (askingRoom(state.line, state.room)) {
            StageView(Stage.Asking, name = state.room)
        } else {
            StageView(Stage.CallConnecting, name = state.room)
        }
    is AwayCallState.Live ->
        if (state.line != null) {
            StageView(Stage.Asking, name = state.room)
        } else {
            val lines = listOfNotNull(
                R.string.stage_in_call_muted.takeIf { muted },
                R.string.stage_in_call_future_proof.takeIf { state.futureProof },
            )
            StageView(Stage.InCall, name = state.room, lines = lines)
        }
    is AwayCallState.Ended -> endedView(state.line, connected)
}

private fun askingRoom(line: String, room: String) =
    line == AwayCallText.asking(room) || line == AwayCallText.waitingFor(room)

private val NO_PATH = setOf(AwayCallText.NO_WAY_THROUGH, AwayCallText.REASONS.getValue("no_direct_path"))
private val TIMED_OUT = setOf(AwayCallText.linkFailed("timeout"), AwayCallText.REASONS.getValue("timeout"))
private val BLOCKED = AwayCallText.linkFailed("udp_blocked")

private fun endedView(line: String, connected: Boolean): StageView {
    // A call that was up simply ended; what the house said goes underneath.
    if (connected || line == AwayCallText.CALL_ENDED) {
        return StageView(Stage.CallEnded, text = line.takeUnless { it == AwayCallText.CALL_ENDED })
    }
    return when (line) {
        in NO_PATH -> StageView(Stage.NoPath)
        BLOCKED -> StageView(Stage.CallBlocked)
        in TIMED_OUT -> StageView(Stage.CallTimeout)
        else -> StageView(Stage.CallFailed, text = line)
    }
}

/** The header's Call button can't call: the one reason. */
fun cantCallView(why: String): StageView = StageView(Stage.CantCall, text = why)

/** Reasons that looking again can change. */
fun cantCallCanRetry(why: String): Boolean = why == CallWhy.UNREACHABLE || why == CallWhy.CHECKING
