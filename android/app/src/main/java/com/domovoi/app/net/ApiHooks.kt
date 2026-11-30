package com.domovoi.app.net

import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import com.domovoi.app.AppContainer
import com.domovoi.app.LocalApp
import kotlinx.coroutines.CancellationException

/**
 * Compose analogs of the web hooks in web/static/data.js.
 *
 * `rememberApi` == useApiObject / useApiList: fetch once per key, refetch when
 * any of the named WS event types arrive, expose { data, loading, error,
 * refresh }. `OnStateEvents` == useStateEvents (react without refetching).
 */
class ApiState<T>(
    val data: T?,
    val loading: Boolean,
    /** What went wrong, in words for the screen: the house's own sentence
     *  for a refused call (core-0090, [houseErrorText]), never its status or
     *  body. */
    val error: String?,
    val refresh: () -> Unit,
    /** The HTTP status of the failed read, for code that decides by it. */
    val status: Int? = null,
)

@Composable
fun <T> rememberApi(
    vararg keys: Any?,
    eventTypes: Set<String> = emptySet(),
    fetch: suspend (AppContainer) -> T,
): ApiState<T> {
    val app = LocalApp.current
    val state = rememberScopedApi(app.prefs.personScope, app.prefs.serverUrl.value, keys) { fetch(app) }

    if (eventTypes.isNotEmpty()) {
        LaunchedEffect(eventTypes) {
            app.bus.events.collect { ev ->
                if (ev.type in eventTypes) state.refresh()
            }
        }
    }

    return state
}

/**
 * [rememberApi] without the app around it (the tests compose it with a
 * [PersonScope] of their own). What it holds belongs to the identity it
 * was read under (net/PersonScope.kt): when who the phone is changes, the
 * answer is gone in the very next composition — `data` and `error` null,
 * `loading` true — and it reads again; an answer still on its way for the
 * old identity is dropped when it lands, never shown.
 */
@Composable
internal fun <T> rememberScopedApi(
    person: PersonScope,
    server: String,
    keys: Array<out Any?>,
    fetch: suspend () -> T,
): ApiState<T> {
    // Compose state: a change recomposes this in the next frame.
    val identity = person.observed
    var data by remember { mutableStateOf<T?>(null) }
    var dataIdentity by remember { mutableLongStateOf(identity) }
    var loading by remember { mutableStateOf(true) }
    var error by remember { mutableStateOf<String?>(null) }
    var status by remember { mutableStateOf<Int?>(null) }
    var tick by remember { mutableIntStateOf(0) }
    // What the answer held was asked for (the server and the keys, not the
    // refresh tick): another ask's answer is never shown for this one.
    val asked = listOf(server, *keys)
    var dataAsked by remember { mutableStateOf(asked) }

    LaunchedEffect(server, identity, tick, *keys) {
        val ticket = person.ticket()
        if (dataIdentity != ticket || dataAsked != asked) {
            // Another identity's answer, or another ask's (R7-APP-1):
            // forgotten before anything is asked. A refresh keeps it.
            data = null
            error = null
            status = null
            dataIdentity = ticket
            dataAsked = asked
        }
        loading = data == null
        try {
            val answer = fetch()
            if (!person.isCurrent(ticket)) return@LaunchedEffect
            data = answer
            error = null
            status = null
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            if (!person.isCurrent(ticket)) return@LaunchedEffect
            // Not allowed (any more), or not there: what was shown goes. A
            // failure that says nothing about access (offline, a 500) keeps
            // the last answer, with the error beside it.
            if (dropsAnswer(e)) data = null
            error = loadErrorText(e)
            status = (e as? ApiException)?.status
        }
        loading = false
    }

    // Shown only while it is the current identity's, whatever the effect
    // above has got to yet.
    val mine = dataIdentity == identity && person.isCurrent(dataIdentity) && dataAsked == asked
    return ApiState(
        data = if (mine) data else null,
        loading = if (mine) loading else true,
        error = if (mine) error else null,
        refresh = { tick++ },
        status = if (mine) status else null,
    )
}

/** A failure that means the answer held must not be shown any more: the
 *  server said this phone may not see it (401, 403) or it is gone (404). */
internal fun dropsAnswer(e: Throwable): Boolean = e is ApiException && e.status in setOf(401, 403, 404)

/**
 * The workspace's screens, rebuilt from nothing when who the phone is
 * changes (net/PersonScope.kt): everything they `remember` — an open chat
 * and its history, a draft, search results, a list read by hand — belongs
 * to the identity it was made under and goes in the same frame.
 */
@Composable
fun ForgetOnIdentityChange(personOnly: Boolean = false, content: @Composable () -> Unit) {
    val scope = LocalApp.current.prefs.personScope
    // [personOnly]: rebuilt only when the phone stops being a person's
    // (Settings, behind the blocking refresh), not on every change.
    key(if (personOnly) scope.personObserved else scope.observed) { content() }
}

/** Subscribe to WS events without refetching — the useStateEvents analog. */
@Composable
fun OnStateEvents(eventTypes: Set<String>, onEvent: (WsEvent) -> Unit) {
    val app = LocalApp.current
    LaunchedEffect(eventTypes) {
        app.bus.events.collect { ev ->
            if (ev.type in eventTypes) onEvent(ev)
        }
    }
}

/** A failed read in words: the house's sentence for a refusal, else a plain
 *  line; a transport failure keeps its own message. */
internal fun loadErrorText(e: Throwable): String =
    if (e is ApiException) houseErrorText(e, "Couldn't load this. Try again.") else e.message ?: "request failed"
