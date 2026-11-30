package com.domovoi.app.net

import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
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
    var data by remember { mutableStateOf<T?>(null) }
    var loading by remember { mutableStateOf(true) }
    var error by remember { mutableStateOf<String?>(null) }
    var status by remember { mutableStateOf<Int?>(null) }
    var tick by remember { mutableIntStateOf(0) }

    LaunchedEffect(app.prefs.serverUrl.value, tick, *keys) {
        loading = data == null
        try {
            data = fetch(app)
            error = null
            status = null
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            error = loadErrorText(e)
            status = (e as? ApiException)?.status
        }
        loading = false
    }

    if (eventTypes.isNotEmpty()) {
        LaunchedEffect(eventTypes) {
            app.bus.events.collect { ev ->
                if (ev.type in eventTypes) tick++
            }
        }
    }

    return ApiState(data, loading, error, { tick++ }, status)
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
