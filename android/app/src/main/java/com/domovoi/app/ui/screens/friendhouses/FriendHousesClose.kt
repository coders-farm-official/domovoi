package com.domovoi.app.ui.screens.friendhouses

import com.domovoi.app.friendhouses.FhCheckResult
import com.domovoi.app.friendhouses.FhFriend
import com.domovoi.app.friendhouses.FhFriends
import com.domovoi.app.friendhouses.FriendHousesApi
import com.domovoi.app.friendhouses.fhProblem
import com.domovoi.app.net.AdminSession
import kotlinx.coroutines.CancellationException
import kotlinx.serialization.json.JsonPrimitive

// ---------------------------------------------------------------------------
// Close friends (the dashboard's FhFriendsCard, FhCloseNote, FhPresenceCheck),
// apart from Compose so the JVM tests pin the words and the rules.
//
// A house keeps an eye on up to `close_max` close friends (their presence is
// watched); any other friend is looked at only when asked. An older house
// sends no `close_max`: no toggle, no groups.
// ---------------------------------------------------------------------------

object FhCloseWords {
    const val FRIENDS = "Friends"
    const val MAKE_CLOSE = "Make close friend"
    const val NOT_CLOSE = "Not a close friend"
    const val GOT_IT = "Got it"
    const val NONE_YET = "none yet"
    const val CHECKING = "Checking…"
    const val CLOSE_DONE = "close friend"
    const val NOT_CLOSE_DONE = "not a close friend now"

    fun header(count: Int, max: Int) = "Close friends ($count of $max)"
    fun full(max: Int) = "Up to $max close friends"
    fun note(max: Int) =
        "Domovoi now keeps an eye on up to $max close friends: the ones you heard from most recently. You can change them."
    /** For a house that sends no sentence of its own (its limit is fixed, so
     *  no setting is promised). */
    const val FRIENDS_FULL = "This house has reached its limit of friends. Remove a friend to add another."

    /** The longest `friend_full_words` shown; a longer one is not ours. */
    const val FULL_WORDS_MAX = 300
}

/** The friends as the screen groups them. [enabled] is false for a house
 *  that sent no `close_max` (older) or 0: then there are no groups and no
 *  toggle, and [others] is every friend. Order within a group is the
 *  server's. */
data class FhFriendGroups(
    val enabled: Boolean,
    val max: Int,
    val close: List<FhFriend>,
    val others: List<FhFriend>,
) {
    /** The close group is at its limit: "Make close friend" is hidden. */
    val full: Boolean get() = enabled && close.size >= max

    /** Whether [f] may be offered the toggle (admin gating is separate). */
    fun canToggle(f: FhFriend): Boolean = enabled && (f.close || !full)

    val header: String? get() = if (enabled) FhCloseWords.header(close.size, max) else null
    val fullLine: String? get() = if (full) FhCloseWords.full(max) else null
}

fun fhFriendGroups(roster: FhFriends): FhFriendGroups {
    val max = roster.closeMax?.takeIf { it > 0 } ?: return FhFriendGroups(false, 0, emptyList(), roster.friends)
    return FhFriendGroups(true, max, roster.friends.filter { it.close }, roster.friends.filterNot { it.close })
}

/** The house is at its limit of friends: show [fhFriendsFullWords] instead of
 *  the add controls. */
fun fhFriendsFull(roster: FhFriends): Boolean {
    val max = roster.friendMax ?: return false
    val n = roster.friendCount ?: return false
    return max > 0 && n >= max
}

/** What a full house says: the server's `friend_full_words`, or
 *  [FhCloseWords.FRIENDS_FULL] when it sends none (an older house) or one
 *  that isn't a short line of text. */
fun fhFriendsFullWords(roster: FhFriends): String =
    (roster.friendFullWords as? JsonPrimitive)?.takeIf { it.isString }?.content?.trim()
        ?.takeIf { s -> s.isNotEmpty() && s.length <= FhCloseWords.FULL_WORDS_MAX && s.none { it.isISOControl() } }
        ?: FhCloseWords.FRIENDS_FULL

/** The one-time note shows only to an admin, only when the server says so
 *  and the house has close friends. */
fun fhShowCloseNote(roster: FhFriends, adminControls: Boolean): Boolean =
    adminControls && roster.closeNote && fhFriendGroups(roster).enabled

/** The admin-only Friend Houses controls (close toggles, the note): the
 *  Connections tab's own rule, in one place ([fhTabsFor]). */
fun fhAdminControls(admin: AdminSession.State, shared: Boolean): Boolean =
    admin !is AdminSession.State.SignedOut && !shared

/** One friend's on-demand check, as its presence line holds it. */
sealed interface FhCheck {
    data object Idle : FhCheck
    data object Checking : FhCheck
    data class Done(val result: FhCheckResult) : FhCheck
}

/** The presence line: "Checking…" while a check runs, else the words for
 *  what the check found (or for the list's own view before one). */
fun fhPresenceLine(f: FhFriend, check: FhCheck): String? = when (check) {
    FhCheck.Checking -> FhCloseWords.CHECKING
    is FhCheck.Done -> FhWords.presence(f.copy(online = check.result.online, lastSeenAt = check.result.lastSeenAt))
    FhCheck.Idle -> FhWords.presence(f)
}

/** Whether pressing the presence line asks for a check: a friend that is
 *  not close (a close one is already watched), on a house with close
 *  friends, not while one runs. */
fun fhCanCheck(f: FhFriend, groups: FhFriendGroups, check: FhCheck): Boolean =
    groups.enabled && !f.close && check != FhCheck.Checking

/** Run one check: [Done] with the result, or a sentence to show. A
 *  cancelled call (the screen went away) is rethrown, never shown. */
sealed interface FhCheckOutcome {
    data class Found(val result: FhCheckResult) : FhCheckOutcome
    data class Problem(val text: String) : FhCheckOutcome
}

suspend fun fhRunCheck(api: FriendHousesApi, friendId: String, onState: (FhCheck) -> Unit): FhCheckOutcome {
    onState(FhCheck.Checking)
    return try {
        val r = api.check(friendId)
        onState(FhCheck.Done(r))
        FhCheckOutcome.Found(r)
    } catch (e: CancellationException) {
        throw e
    } catch (e: Exception) {
        onState(FhCheck.Idle)
        FhCheckOutcome.Problem(fhProblem("check", e))
    }
}
