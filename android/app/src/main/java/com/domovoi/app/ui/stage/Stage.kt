package com.domovoi.app.ui.stage

import androidx.annotation.StringRes
import com.domovoi.app.R

/*
 * The "house stage": what away chat and calls say about the connection, as
 * one picture, a badge (shape and word), a headline, one "what's next" line
 * and at most a few buttons. Pure (the words are string resource ids), so the
 * mapping from the app's real states is unit-tested (the unit tests beside it in ui/stage).
 *
 * Rules the mapping keeps: nothing says "connected" unless the house answered;
 * no bar, percentage or countdown; "restarting" only after the house said
 * goodbye; a button only where pressing it can change something.
 */

/** The badge's shape: state is never told by colour alone. */
enum class StageBadge { Spin, Check, Pause, Warn, No, Bell, Info, Stop }

enum class StageTone { Wait, Ok, Bad, Neutral }

/** Which picture (StageScenes.kt). */
enum class StageScene {
    Connecting, GettingReady, Ready, Waiting, Restarting, CantReach, Off,
    Ringing, Asking, CallConnecting, InCall, NoPath, CantCall, Ended,
}

enum class StageAction {
    WhySlow, WhatCanIDo, TryNow, DontSend, Ok, Decline, Answer, Mute, Speaker, HangUp, TryAgain, SendMessage, Close,
}

private const val SECOND = 1_000L

/** Every designed state. [wire] is the id both phone apps use. */
enum class Stage(
    val wire: String,
    val scene: StageScene,
    val badge: StageBadge,
    val tone: StageTone,
    @StringRes val badgeWord: Int,
    @StringRes val headline: Int,
    /** 0: no line of its own (the view may carry one). */
    @StringRes val next: Int,
    val actions: List<StageAction> = emptyList(),
    /** The line that replaces [next] once [slowAfterMs] has passed. */
    @StringRes val slow: Int = 0,
    val slowAfterMs: Long = 0,
    val call: Boolean = false,
) {
    Connecting(
        "connecting", StageScene.Connecting, StageBadge.Spin, StageTone.Wait, R.string.stage_badge_connecting,
        R.string.stage_connecting_head, R.string.stage_connecting_next, listOf(StageAction.WhySlow),
        R.string.stage_connecting_slow, 20 * SECOND,
    ),
    GettingReady(
        "getting_ready", StageScene.GettingReady, StageBadge.Spin, StageTone.Wait, R.string.stage_badge_setting_up,
        R.string.stage_getting_ready_head, R.string.stage_getting_ready_next, listOf(StageAction.WhySlow),
        R.string.stage_getting_ready_slow, 120 * SECOND,
    ),
    /** The house said it was starting and that try has ended: nothing retries
     *  by itself, so nothing moves and nothing asks anyone to wait. */
    NotReady(
        "not_ready", StageScene.Ended, StageBadge.Pause, StageTone.Wait, R.string.stage_badge_not_ready,
        R.string.stage_not_ready_head, R.string.stage_not_ready_next, listOf(StageAction.TryNow, StageAction.WhySlow),
    ),
    Ready(
        "ready", StageScene.Ready, StageBadge.Check, StageTone.Ok, R.string.stage_badge_connected,
        R.string.stage_ready_head, R.string.stage_ready_next,
    ),
    Waiting(
        "waiting", StageScene.Waiting, StageBadge.Pause, StageTone.Wait, R.string.stage_badge_waiting,
        R.string.stage_waiting_head, R.string.stage_waiting_next, listOf(StageAction.DontSend, StageAction.WhySlow),
        R.string.stage_waiting_slow, 90 * SECOND,
    ),
    Restarting(
        "restarting", StageScene.Restarting, StageBadge.Pause, StageTone.Wait, R.string.stage_badge_restarting,
        R.string.stage_restarting_head, R.string.stage_restarting_next, listOf(StageAction.DontSend),
        R.string.stage_restarting_slow, 240 * SECOND,
    ),
    CantReach(
        "cant_reach", StageScene.CantReach, StageBadge.Warn, StageTone.Bad, R.string.stage_badge_cant_reach,
        R.string.stage_cant_reach_head, R.string.stage_cant_reach_next, listOf(StageAction.TryNow, StageAction.WhatCanIDo),
    ),
    NotAnswering(
        "not_answering", StageScene.CantReach, StageBadge.Warn, StageTone.Bad, R.string.stage_badge_cant_reach,
        R.string.stage_not_answering_head, R.string.stage_not_answering_next, listOf(StageAction.TryNow),
    ),
    Off(
        "off", StageScene.Off, StageBadge.No, StageTone.Neutral, R.string.stage_badge_off,
        R.string.stage_off_head, R.string.stage_off_next, listOf(StageAction.Ok),
    ),
    InternetOff(
        "internet_off", StageScene.Off, StageBadge.No, StageTone.Neutral, R.string.stage_badge_off,
        R.string.stage_internet_off_head, R.string.stage_internet_off_next, listOf(StageAction.Ok),
    ),
    SetupAgain(
        "setup_again", StageScene.Off, StageBadge.No, StageTone.Neutral, R.string.stage_badge_needs_home,
        R.string.stage_setup_again_head, R.string.stage_setup_again_next, listOf(StageAction.Ok),
    ),
    Ringing(
        "ringing", StageScene.Ringing, StageBadge.Bell, StageTone.Wait, R.string.stage_badge_ringing,
        R.string.stage_ringing_head, R.string.stage_ringing_next, listOf(StageAction.Decline, StageAction.Answer),
        call = true,
    ),
    Asking(
        "asking", StageScene.Asking, StageBadge.Bell, StageTone.Wait, R.string.stage_badge_ringing,
        R.string.stage_asking_head, R.string.stage_asking_next, listOf(StageAction.Mute, StageAction.Speaker, StageAction.HangUp),
        R.string.stage_asking_slow, 20 * SECOND, call = true,
    ),
    CallConnecting(
        "call_connecting", StageScene.CallConnecting, StageBadge.Spin, StageTone.Wait, R.string.stage_badge_connecting,
        R.string.stage_call_connecting_head, R.string.stage_call_connecting_next,
        listOf(StageAction.Mute, StageAction.Speaker, StageAction.HangUp),
        R.string.stage_call_connecting_slow, 10 * SECOND, call = true,
    ),
    InCall(
        "in_call", StageScene.InCall, StageBadge.Check, StageTone.Ok, R.string.stage_badge_connected,
        R.string.stage_in_call_head, 0, listOf(StageAction.Mute, StageAction.Speaker, StageAction.HangUp), call = true,
    ),
    NoPath(
        "no_path", StageScene.NoPath, StageBadge.Warn, StageTone.Bad, R.string.stage_badge_no_call,
        R.string.stage_no_path_head, R.string.stage_no_path_next,
        listOf(StageAction.TryAgain, StageAction.SendMessage, StageAction.Close), call = true,
    ),
    CallBlocked(
        "call_blocked", StageScene.NoPath, StageBadge.Warn, StageTone.Bad, R.string.stage_badge_no_call,
        R.string.stage_call_blocked_head, R.string.stage_call_blocked_next,
        listOf(StageAction.SendMessage, StageAction.Close), call = true,
    ),
    CallTimeout(
        "call_timeout", StageScene.NoPath, StageBadge.Warn, StageTone.Bad, R.string.stage_badge_no_call,
        R.string.stage_call_timeout_head, R.string.stage_call_timeout_next,
        listOf(StageAction.TryAgain, StageAction.SendMessage, StageAction.Close), call = true,
    ),
    CantCall(
        "cant_call", StageScene.CantCall, StageBadge.Info, StageTone.Neutral, R.string.stage_badge_not_yet,
        R.string.stage_cant_call_head, 0, listOf(StageAction.Close), call = true,
    ),
    CallEnded(
        "call_ended", StageScene.Ended, StageBadge.Stop, StageTone.Neutral, R.string.stage_badge_ended,
        R.string.stage_call_ended_head, 0, listOf(StageAction.Close), call = true,
    ),

    /** Any other refusal or failure: the house's own words under one headline. */
    CallFailed(
        "call_failed", StageScene.CantCall, StageBadge.Warn, StageTone.Bad, R.string.stage_badge_no_call,
        R.string.stage_call_failed_head, 0, listOf(StageAction.Close), call = true,
    ),
}

/** A state as shown: [name] fills the headline (a room's name), [text] is a
 *  sentence from the house or the app shown as the "what's next" line, and
 *  [lines] further fixed lines (in a call: muted, future-proof). [retried]:
 *  how many "Try now" taps have just failed here. [noRetry]: a failed call
 *  with no "Try again" button, so the words don't offer one. */
data class StageView(
    val stage: Stage,
    val name: String = "",
    val text: String? = null,
    val lines: List<Int> = emptyList(),
    val slow: Boolean = false,
    val retried: Int = 0,
    val noRetry: Boolean = false,
) {
    /** The "what's next" string ids: the slow one in place of the first once it is time. */
    val nextIds: List<Int>
        get() {
            val first = when {
                text != null -> emptyList()
                lines.isNotEmpty() -> lines
                noRetry && stage == Stage.NoPath -> listOf(R.string.stage_no_path_next_no_retry)
                noRetry && stage == Stage.CallTimeout -> listOf(R.string.stage_call_timeout_next_no_retry)
                slow && stage.slow != 0 -> listOf(stage.slow)
                stage.next != 0 -> listOf(stage.next)
                else -> emptyList()
            }
            return if (retried > 0) first + R.string.stage_try_failed else first
        }

    /** The buttons: a chat state that has turned slow also offers "Why is this slow?". */
    val actions: List<StageAction>
        get() = if (slow && !stage.call && stage.slow != 0 && StageAction.WhySlow !in stage.actions) {
            stage.actions + StageAction.WhySlow
        } else {
            stage.actions
        }
}

/** "{badge}. {headline}. {next}", for a screen reader. */
fun stageSpoken(badge: String, headline: String, next: String): String =
    listOf(badge, headline, next).filter { it.isNotBlank() }
        .joinToString(" ") { if (it.last() in ".!?…") it else "$it." }

/** When the slow line takes over: [slowAfterMs] after the state began, or
 *  sooner when the house's own countdown ([readyAt], getting ready only) has
 *  run out. Null: this state has no slow line. */
fun stageSlowAt(stage: Stage, enteredAt: Long, readyAt: Long?): Long? {
    if (stage.slow == 0) return null
    val at = enteredAt + stage.slowAfterMs
    return if (stage == Stage.GettingReady && readyAt != null) minOf(at, maxOf(readyAt, enteredAt)) else at
}

/** A change back to the same state within [quietMs] is not announced again. */
class AnnounceMemory(private val quietMs: Long = 30_000) {
    private val said = HashMap<String, Long>()

    @Synchronized
    fun shouldAnnounce(key: String, now: Long): Boolean {
        val last = said[key]
        said[key] = now
        return last == null || now - last >= quietMs || now < last
    }
}
