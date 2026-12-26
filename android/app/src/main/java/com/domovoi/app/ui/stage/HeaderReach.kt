package com.domovoi.app.ui.stage

import androidx.annotation.StringRes
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import com.domovoi.app.R
import com.domovoi.app.away.AwayLink
import com.domovoi.app.away.AwayText
import com.domovoi.app.away.AwayWire
import com.domovoi.app.calls.AwayReach
import kotlinx.coroutines.delay

/*
 * What the header may claim about the house. "Home reachable" needs proof: a
 * frame received from the house (the handshake, a reply, or the PONG to the
 * ping an idle link sends) no longer ago than [HOUSE_PROOF_MS]. The link has
 * no read deadline, so an open connection alone proves nothing.
 */

/** Two ping intervals and 15 s of grace: one lost PONG over Tor doesn't take
 *  the tick away, and a very late one doesn't flicker it neutral. A house or
 *  network that has gone loses it within 105 s (the iPhone's number too). */
const val HOUSE_PROOF_MS = 2 * AwayWire.PING_EVERY_MS + 15_000

fun proofFresh(heardAt: Long?, now: Long): Boolean = heardAt != null && now - heardAt in 0 until HOUSE_PROOF_MS

enum class HeaderReach(val badge: StageBadge, val tone: StageTone, @StringRes val words: Int) {
    Reachable(StageBadge.Check, StageTone.Ok, R.string.stage_reach_home),
    NotHeard(StageBadge.Info, StageTone.Neutral, R.string.stage_reach_not_heard),
    Unreachable(StageBadge.Warn, StageTone.Bad, R.string.stage_reach_cant),
    Checking(StageBadge.Spin, StageTone.Wait, R.string.stage_reach_checking),
}

/** [reach]: the calls listen's word; [link]: away chat's. A failure drops the
 *  proof (AwaySession), so a fresh one is newer than any failure. Null:
 *  nothing is being looked for, so nothing is claimed. */
fun headerReach(reach: AwayReach, link: AwayLink, fresh: Boolean): HeaderReach? {
    val line = (link as? AwayLink.Failed)?.line
    return when {
        fresh -> HeaderReach.Reachable
        line == AwayText.UNREACHABLE || line == AwayText.NOT_ANSWERING -> HeaderReach.Unreachable
        reach == AwayReach.Unreachable -> HeaderReach.Unreachable
        reach == AwayReach.Checking -> HeaderReach.Checking
        reach == AwayReach.Reachable -> HeaderReach.NotHeard
        else -> null
    }
}

/** [proofFresh] on screen: looked at again while resumed, so it ages out
 *  with nothing else happening. */
@Composable
internal fun rememberProofFresh(heardAt: Long?): Boolean {
    var tick by remember { mutableIntStateOf(0) }
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    LaunchedEffect(heardAt, lifecycle) {
        lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            do {
                tick++
                delay(5_000)
            } while (proofFresh(heardAt, System.currentTimeMillis()))
            tick++
        }
    }
    // Read, so that a tick draws this again.
    return tick >= 0 && proofFresh(heardAt, System.currentTimeMillis())
}
