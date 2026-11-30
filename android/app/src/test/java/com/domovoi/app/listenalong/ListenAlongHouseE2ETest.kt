package com.domovoi.app.listenalong

import com.domovoi.app.net.ApiClient
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import okhttp3.OkHttpClient
import okhttp3.Request
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Before
import org.junit.Test
import java.util.concurrent.CopyOnWriteArrayList

/**
 * Listen along end to end, against a real house: the app's own ListenAlong
 * and HttpListenAlongApi over its ApiClient, to the web app and core from
 * main (their listen routes, proxy and music_listeners). Skipped unless a
 * house is named:
 *
 *   LISTEN_E2E_URL      the web app, e.g. http://127.0.0.1:6399
 *   LISTEN_E2E_TOKEN    its household token
 *   LISTEN_E2E_CONTROL  the harness's control port (play/pause/stop a room,
 *                       forget the listeners as a core restart would)
 *
 * The rooms' players there are the core's stub client; the stream is the
 * harness's. Only the phone's audio is not exercised here (no ExoPlayer on
 * the JVM): the engine records what it was told to play.
 */
class ListenAlongHouseE2ETest {
    private val url = System.getenv("LISTEN_E2E_URL").orEmpty()
    private val token = System.getenv("LISTEN_E2E_TOKEN").orEmpty()
    private val controlUrl = System.getenv("LISTEN_E2E_CONTROL").orEmpty()

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    private val played = CopyOnWriteArrayList<String>()
    private val notices = CopyOnWriteArrayList<String>()
    private lateinit var listen: ListenAlong
    private val http = OkHttpClient()

    @Before fun setUp() {
        assumeTrue("no house named (LISTEN_E2E_URL)", url.isNotBlank() && token.isNotBlank() && controlUrl.isNotBlank())
        val api = ApiClient({ url }, { token })
        listen = ListenAlong(
            api = HttpListenAlongApi(api),
            deviceId = { "android-e2e-phone" },
            scope = scope,
            engine = object : ListenEngine {
                override var events: ListenEngine.Events? = null
                override fun play(url: String) { played += url }
                override fun stop() { played += "stop" }
            },
            host = object : ListenAlong.Host { override fun handOver() {} },
            // The house asks for 15 s; 1 s here keeps the run short.
            heartbeatMs = { 1_000L },
            nowPlayingMs = 500L,
            log = { println("[listen] $it") },
        ).also { l -> scope.launch { l.notices.collect { notices += it } } }
    }

    @After fun tearDown() {
        if (::listen.isInitialized) listen.leave()
        Thread.sleep(300)
        scope.cancel()
    }

    private fun control(path: String): String =
        http.newCall(Request.Builder().url("$controlUrl/$path").build()).execute().use { it.body!!.string() }

    private fun until(what: String, timeoutMs: Long = 10_000, ok: () -> Boolean) {
        val end = System.currentTimeMillis() + timeoutMs
        while (!ok()) {
            check(System.currentTimeMillis() < end) { "timed out waiting for: $what (state ${listen.state.value}, notices $notices)" }
            Thread.sleep(50)
        }
    }

    private fun on() = listen.state.value as? ListenState.On

    @Test fun joinHeartbeatControlsNotListeningStoppedAndLeave() = runBlocking {
        control("play/kitchen")
        control("stop/den")

        // A room with nothing playing: the house's code, its sentence.
        assertEquals("Nothing is playing in Den.", listen.join("den"))
        assertEquals(ListenState.Off, listen.state.value)

        // join → the stream on the address the phone dialed.
        assertNull(listen.join("kitchen"))
        val first = on()!!
        println("[e2e] joined: host=${first.hostRoom} stream=${first.streamUrl} state=${first.state}")
        assertEquals("kitchen", first.hostRoom)
        assertTrue(first.streamUrl, first.streamUrl.endsWith(":8051"))
        assertEquals(listOf(first.streamUrl), played.toList())
        assertTrue(control("state"), "android-e2e-phone" in control("state"))

        // heartbeats keep it; the bar reads the song.
        until("the bar has the song") { on()?.title != null }
        println("[e2e] bar: ${on()?.title} · ${on()?.artist}")

        // Pause and resume act on the host room.
        assertNull(listen.control("pause"))
        assertTrue(control("state"), "\"kitchen\": \"pause\"" in control("state"))
        assertNull(listen.control("resume"))
        assertTrue(control("state"), "\"kitchen\": \"play\"" in control("state"))

        // not_listening (as after a core restart): re-joined silently, once.
        control("forget")
        until("re-joined") { "android-e2e-phone" in control("state") }
        assertTrue(listen.state.value is ListenState.On)
        assertTrue("nothing said on a silent re-join: $notices", notices.isEmpty())
        println("[e2e] re-joined silently after not_listening")

        // The second not_listening in one session: stops and says so.
        control("forget")
        until("off after the second") { listen.state.value == ListenState.Off }
        until("said") { notices.isNotEmpty() }
        println("[e2e] second not_listening said: ${notices.last()}")
        assertEquals("stop", played.last())

        // A person stops the music: stopped, with the house's sentence.
        notices.clear()
        assertNull(listen.join("kitchen"))
        control("stop/kitchen")
        until("off after the stop") { listen.state.value == ListenState.Off }
        until("said") { notices.isNotEmpty() }
        println("[e2e] stopped said: ${notices.single()}")
        assertEquals("The music in Kitchen stopped.", notices.single())

        // Leave: the house forgets this phone; the room plays on.
        control("play/kitchen")
        assertNull(listen.join("kitchen"))
        listen.leave()
        until("left at the house") { "android-e2e-phone" !in control("state") }
        assertTrue(control("state"), "\"kitchen\": \"play\"" in control("state"))
        println("[e2e] left; kitchen plays on: ${control("state")}")
    }
}
