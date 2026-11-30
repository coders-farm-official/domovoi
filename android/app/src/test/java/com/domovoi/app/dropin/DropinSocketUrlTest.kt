package com.domovoi.app.dropin

import com.domovoi.app.net.DomovoiJson
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** The drop-in socket goes to the saved server's host only (R7-APP3-5),
 *  whatever host the answer names (core-0191). */
class DropinSocketUrlTest {
    private fun info(json: String) = DomovoiJson.parseToJsonElement(json).jsonObject

    @Test fun theCoresPortOnTheSavedHost() {
        assertEquals(
            "ws://192.168.1.20:6370/v1/dropin/kitchen?phone_id=android-0123456789ab",
            dropinSocketUrl("http://192.168.1.20:6369", info("""{"domovoi_host":"192.168.1.20","domovoi_port":6370}"""), "kitchen", "android-0123456789ab"),
        )
        assertEquals(
            "no host named: the saved one",
            "wss://domovoi.example:7000/v1/dropin/living%20room?phone_id=p",
            dropinSocketUrl("https://domovoi.example:6369", info("""{"domovoi_port":7000}"""), "living room", "p"),
        )
        assertEquals(
            "case does not matter",
            "ws://domovoi.example:6370/v1/dropin/k?phone_id=p",
            dropinSocketUrl("http://domovoi.example:6369", info("""{"domovoi_host":"DOMOVOI.example"}"""), "k", "p"),
        )
    }

    @Test fun anotherHostNamedIsNeverFollowedNorRefused() {
        // core-0191 Low: a house whose DOMOVOI_URL names its LAN address while
        // the phone saved a host name still works, and the answer never
        // points the call anywhere but the saved host (R7-APP3-5).
        assertEquals(
            "ws://domovoi.example:6370/v1/dropin/k?phone_id=p",
            dropinSocketUrl("http://domovoi.example:6369", info("""{"domovoi_host":"192.168.1.20","domovoi_port":6370}"""), "k", "p"),
        )
        for (host in listOf("192.168.1.99", "evil.example", "192.168.1.20.evil.example")) {
            assertEquals(
                host,
                "ws://192.168.1.20:6370/v1/dropin/k?phone_id=p",
                dropinSocketUrl("http://192.168.1.20:6369", info("""{"domovoi_host":"$host","domovoi_port":6370}"""), "k", "p"),
            )
        }
        assertNull("no saved server", dropinSocketUrl("", info("""{"domovoi_host":"192.168.1.20"}"""), "k", "p"))
        // Main (Medium): the phone-info read is pinned to the server read
        // just before it, and the stale "another address" words are gone.
        val src = (java.io.File("src/main/java/com/domovoi/app/dropin/DropinCallClient.kt").takeIf { it.exists() }
            ?: java.io.File("app/src/main/java/com/domovoi/app/dropin/DropinCallClient.kt")).readText()
        val resolve = src.substringAfter("private suspend fun resolveWsUrl(").substringBefore("\n    }\n")
        assertTrue(resolve.contains("/dropin/phone-info\", onlyTo = server)"))
        assertTrue(resolve.contains("dropinSocketUrl(server, info,"))
        assertTrue(!src.contains("named another address"))
        assertNull("no port of the house's", dropinSocketUrl("http://192.168.1.20:6369", info("""{"domovoi_port":70000}"""), "k", "p"))
    }
}
