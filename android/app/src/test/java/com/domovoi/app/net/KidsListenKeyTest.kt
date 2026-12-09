package com.domovoi.app.net

import kotlinx.coroutines.runBlocking
import okhttp3.WebSocketListener
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Before
import org.junit.Test
import java.io.IOException
import java.util.concurrent.TimeUnit

/**
 * Kids' room listen-in (1.6.0): the routes and the one core socket that
 * carry this phone's device key, and nothing else that does. The house
 * decides who may listen from the key alone (domovoi/kids_room.py).
 */
class KidsListenKeyTest {
    private lateinit var web: MockWebServer
    private lateinit var base: String
    private val key = "dk-active-FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF"

    @Before fun up() {
        web = MockWebServer().also { it.start() }
        base = web.url("/").toString().trimEnd('/')
    }

    @After fun down() = web.shutdown()

    private fun api() = ApiClient({ base }, { "household-abc" }, deviceKeyForServer = { if (it == base) key else "dk-elsewhere" })

    private fun MockWebServer.next(): RecordedRequest = takeRequest(5, TimeUnit.SECONDS) ?: error("no request reached the server")

    @Test fun theKidsRoomRoutesCarryTheKey() = runBlocking {
        val api = api()
        val keyed = listOf("/api/kids-rooms/mine", "/api/kids-rooms/log?limit=20", "/api/kids-rooms/log?limit=20&before_id=4")
        val plain = listOf("/api/kids-roomsx", "/api/rooms")
        (keyed + plain).forEach { web.enqueue(MockResponse().setBody("{}")); api.get(it) }
        keyed.forEach { assertEquals(it, key, web.next().getHeader(DEVICE_KEY_HEADER)) }
        plain.forEach { assertNull(it, web.next().getHeader(DEVICE_KEY_HEADER)) }
    }

    @Test fun theListenSocketOnTheCoresPortCarriesItAndTheDropInSocketNever() {
        val api = api()
        val core = MockWebServer().also { it.start() }
        try {
            core.enqueue(MockResponse().withWebSocketUpgrade(object : WebSocketListener() {}))
            val listen = api.http.newWebSocket(
                api.wsRequest("ws://${web.hostName}:${core.port}/v1/kids-listen/nursery?phone_id=android-1"),
                object : WebSocketListener() {},
            )
            val got = core.next()
            assertEquals(key, got.getHeader(DEVICE_KEY_HEADER))
            assertEquals("household-abc", got.getHeader(DEVICE_TOKEN_HEADER))
            listen.cancel()

            core.enqueue(MockResponse().withWebSocketUpgrade(object : WebSocketListener() {}))
            val dropin = api.http.newWebSocket(
                api.wsRequest("ws://${web.hostName}:${core.port}/v1/dropin/nursery?phone_id=android-1"),
                object : WebSocketListener() {},
            )
            assertNull("the drop-in socket never carries the key", core.next().getHeader(DEVICE_KEY_HEADER))
            dropin.cancel()
        } finally {
            core.shutdown()
        }
    }

    @Test fun onlyAnUpgradeTheAppBuiltAndOnlyOnTheServersHost() {
        assertTrue(DeviceKeyRoutes.carriesOnCore("/v1/kids-listen/nursery"))
        assertTrue(DeviceKeyRoutes.carriesOnCore("/v1/kids-listen/nursery?phone_id=x"))
        assertFalse(DeviceKeyRoutes.carriesOnCore("/v1/kids-listen/nursery/extra"))
        assertFalse("only a room id", DeviceKeyRoutes.carriesOnCore("/v1/kids-listen/Kids%20Room"))
        assertFalse(DeviceKeyRoutes.carriesOnCore("/v1/kids-listen/..%2F"))
        assertFalse(DeviceKeyRoutes.carriesOnCore("/v1/dropin/nursery"))
        assertFalse(DeviceKeyRoutes.carries("/v1/kids-listen/nursery"))
        val api = api()
        val core = MockWebServer().also { it.start() }
        try {
            // A plain call (not the app's own upgrade) to that path on the core's port: no key.
            core.enqueue(MockResponse().setBody("{}"))
            api.http.newCall(okhttp3.Request.Builder().url("http://${web.hostName}:${core.port}/v1/kids-listen/nursery").build()).execute().close()
            assertNull(core.next().getHeader(DEVICE_KEY_HEADER))
            // Another host name for the core: no key.
            core.enqueue(MockResponse().withWebSocketUpgrade(object : WebSocketListener() {}))
            val other = if (web.hostName == "127.0.0.1") "localhost" else "127.0.0.1"
            val ws = api.http.newWebSocket(api.wsRequest("ws://$other:${core.port}/v1/kids-listen/nursery"), object : WebSocketListener() {})
            assertNull(core.next().getHeader(DEVICE_KEY_HEADER))
            ws.cancel()
        } finally {
            core.shutdown()
        }
    }

    @Test fun anAdminsBearerGoesOnlyToTheServersOwnHost() {
        val api = api()
        val bearer = mapOf("Authorization" to "Bearer admin-xyz")
        val ok = api.wsRequest("ws://${web.hostName}:6370/v1/kids-listen/nursery?phone_id=android-1", bearer)
        assertEquals("Bearer admin-xyz", ok.header("Authorization"))
        assertNull("no session, no header", api.wsRequest("ws://${web.hostName}:6370/v1/kids-listen/nursery", emptyMap()).header("Authorization"))
        try {
            api.wsRequest("ws://elsewhere.example:6370/v1/kids-listen/nursery", bearer)
            fail("a Bearer to another host must not be built")
        } catch (e: IOException) {
            assertTrue(e.message!!.contains("own host"))
        }
    }
}
