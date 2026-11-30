package com.domovoi.app.net

import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.io.File
import java.util.concurrent.TimeUnit

/**
 * A change of owner, however it arrives (Security's delta on the iPhone
 * branch, matched here): the full blocking refresh for a registration
 * answer, a shared-screen mark and "Start fresh"; the house's frame that
 * names the owner already held is no change; a frame heard during a claim
 * that is refused is asked about; a change made here settles the player
 * first; any owner change but a first claim ends the admin sign-in; and
 * "forget the token" lets go before it tells the house.
 */
class OwnerChangeTest {
    private val server = "http://192.168.1.20:6369"

    private fun key(
        person: Long? = 7L,
        name: String = "Sam",
        shared: Boolean = false,
        deviceId: String = "android-1a2b",
        s: String = server,
    ) = PersonScope.Key.of(s, deviceId, "household-token", false, "device-key", person, shared, false, personName = name)

    // ── 1. The same full refresh, however the change arrives ────────────

    @Test fun aSharedScreenMarkAndStartFreshRefreshLikeAPersonLeaving() {
        val sam = key()
        val nobody = key(person = null, name = "")
        assertTrue("not me / an admin's release seen at registration", PersonScope.refreshes(sam, nobody))
        assertTrue("moved to someone else", PersonScope.refreshes(sam, key(person = 8L, name = "Alex")))
        assertTrue("an admin marked a nobody's phone shared", PersonScope.refreshes(nobody, key(person = null, name = "", shared = true)))
        assertTrue("start fresh: a new device id", PersonScope.refreshes(nobody, key(person = null, name = "", deviceId = "android-0123456789ab")))
        assertFalse("a first claim", PersonScope.refreshes(nobody, sam))
        assertFalse("unmarked shared", PersonScope.refreshes(key(person = null, shared = true), nobody))
        assertFalse("a server switch", PersonScope.refreshes(sam, key(s = "http://192.168.1.30:6369", deviceId = "x")))
        // What Settings (and every screen) is rebuilt on.
        val scope = PersonScope(nobody)
        val start = scope.personObserved
        scope.update(key(person = null, name = "", shared = true))
        assertEquals(start + 1, scope.personObserved)
        scope.update(key(person = null, name = "", shared = true, deviceId = "android-0123456789ab"))
        assertEquals(start + 2, scope.personObserved)
    }

    @Test fun aRegistrationAnswerThatMarksSharedAndDropsThePersonKeepsTheScreenUpUntilBothAreDone() = runBlocking {
        val scope = PersonScope(key())
        val pending = mutableListOf<suspend () -> Unit>()
        val refresh = PersonRefresh(scope, launch = { pending += it }) {}
        scope.onChange { old, new -> refresh.onIdentityChange(old, new) }
        // rememberDeviceAnswer: the shared mark first, then the owner it drops.
        scope.update(key(shared = true))
        scope.update(key(person = null, name = "", shared = true))
        assertEquals("Clearing Sam's things from this phone…", refresh.line.value)
        assertEquals(2, pending.size)
        pending[0]()
        assertEquals("the first rebuild ending does not take it down", "Clearing Sam's things from this phone…", refresh.line.value)
        pending[1]()
        assertNull(refresh.line.value)
    }

    // ── 7. A change made here settles the player first ───────────────────

    @Test fun aChangeMadeHereSettlesBeforeItAndOneFromElsewhereDoesNot() = runBlocking {
        val scope = PersonScope(key())
        val seen = mutableListOf<String>()
        val pending = mutableListOf<suspend () -> Unit>()
        val refresh = PersonRefresh(scope, launch = { pending += it }, settle = { seen += "settle as ${scope.key.personId}" }) {
            seen += "rebuild"
        }
        scope.onChange { old, new -> refresh.onIdentityChange(old, new) }
        refresh.around("Sam") {
            seen += "claim"
            scope.update(key(person = null, name = ""))
        }
        assertEquals(listOf("settle as 7", "claim", "rebuild"), seen)
        assertTrue("no second refresh for a change made here", pending.isEmpty())
        seen.clear()
        // The house moved the phone: it already changed, nothing to settle.
        scope.update(key(person = 9L, name = "Kim"))
        scope.update(key(person = null, name = ""))
        pending.forEach { it() }
        assertEquals(listOf("rebuild"), seen)
    }

    @Test fun aSettleThatFailsNeverHoldsUpTheChange() = runBlocking {
        val scope = PersonScope(key())
        var rebuilt = false
        val refresh = PersonRefresh(scope, launch = {}, settle = { throw java.io.IOException("offline") }) { rebuilt = true }
        refresh.around("Sam") { scope.update(key(person = null, name = "")) }
        assertTrue(rebuilt)
        assertNull(refresh.line.value)
    }

    @Test fun theAppWiresTheSettleTheAdminEndAndStartFresh() {
        val app = repoFile("android/app/src/main/java/com/domovoi/app/AppContainer.kt").readText()
        assertTrue(app.contains("settle = { player.settleForPersonChange() }"))
        val hook = app.substringAfter("prefs.personScope.onChange { old, new ->").substringBefore("clearPersonCaches(appContext)")
        assertTrue("an owner change does not end the admin sign-in",
            hook.contains("PersonScope.personLeft(old, new)") && hook.contains("AdminSessions.ownerChanged()"))
        val notice = repoFile("android/app/src/main/java/com/domovoi/app/ui/screens/settings/ReconnectNotice.kt").readText()
        assertTrue("Start fresh skips the blocking refresh", notice.contains("app.refreshForPerson(name) { startFreshOnThisPhone(app) }"))
        val player = repoFile("android/app/src/main/java/com/domovoi/app/player/PlayerController.kt").readText()
        val settle = player.substringAfter("suspend fun settleForPersonChange(").substringBefore("\n    }\n")
        for (part in listOf("listens?.closeOpen()", "exoPlayer.pause()", "books.record(", "books.push(", "listens?.keepAndSend(row)")) {
            assertTrue("the settle leaves out $part", settle.contains(part))
        }
    }

    // ── 8. Any owner change but a first claim ends the admin sign-in ────

    @Test fun whichChangesEndTheAdminSignIn() {
        val sam = key()
        assertTrue("not me", PersonScope.personLeft(sam, key(person = null)))
        assertTrue("claiming someone else", PersonScope.personLeft(sam, key(person = 8L)))
        assertTrue("the house releasing it, or marking it shared", PersonScope.personLeft(sam, key(person = null, shared = true)))
        assertFalse("a first claim on a nobody's phone", PersonScope.personLeft(key(person = null), sam))
        assertFalse("the same person again", PersonScope.personLeft(sam, key()))
    }

    // ── 2. The house's frame ─────────────────────────────────────────────

    @Test fun aFrameNamingTheOwnerAlreadyHeldIsNoChange() {
        fun frame(owner: Any?) = buildJsonObject {
            put("device_id", "android-1a2b")
            when (owner) {
                null -> put("owner_person_id", JsonNull)
                is Long -> put("owner_person_id", owner)
                is String -> put("owner_person_id", owner)
            }
        }
        assertTrue(ownerFrameNamesHeldOwner(frame(7L), 7L))
        assertTrue("released, and the phone holds nobody", ownerFrameNamesHeldOwner(frame(null), null))
        assertFalse("moved", ownerFrameNamesHeldOwner(frame(8L), 7L))
        assertFalse("released", ownerFrameNamesHeldOwner(frame(null), 7L))
        assertFalse("claimed", ownerFrameNamesHeldOwner(frame(7L), null))
        assertFalse("a string is not known to be the same", ownerFrameNamesHeldOwner(frame("7"), 7L))
        assertFalse("no field: not known to be the same, asked about",
            ownerFrameNamesHeldOwner(buildJsonObject { put("device_id", "android-1a2b") }, 7L))
        assertFalse(ownerFrameNamesHeldOwner(null, null))
        assertFalse(ownerFrameNamesHeldOwner(JsonPrimitive(3), null))
        // The frame goes to every socket: another device's is still not ours.
        assertFalse(ownerChangedForThisDevice(DEVICE_OWNER_CHANGED_EVENT, buildJsonObject {
            put("device_id", "browser-ffff"); put("owner_person_id", 3)
        }, server, server, "android-1a2b"))
    }

    /** A state-socket message exactly as the house sends it
     *  (web/backend/realtime.py: `{"type": ..., **payload}`), parsed the way
     *  StateBus parses it. */
    private fun wire(text: String): WsEvent {
        val obj = DomovoiJson.parseToJsonElement(text) as kotlinx.serialization.json.JsonObject
        return WsEvent((obj["type"] as JsonPrimitive).content, eventPayload(obj), server, obj)
    }

    @Test fun theRealDeviceOwnerChangedFrameIsReadAtTheTopLevel() {
        // core-0191 #1, with the REAL frame: fields at the top level, no `data`.
        val moved = wire("""{"type": "device_owner_changed", "device_id": "android-1a2b", "owner_person_id": 8}""")
        assertTrue("the top-level fields are the payload when there is no data", moved.payload is kotlinx.serialization.json.JsonObject)
        assertTrue(ownerChangedForThisDevice(moved.type, moved.payload, moved.server, server, "android-1a2b"))
        assertTrue("held 7, now 8: act", ownerFrameNeedsAsk(moved.type, moved.payload, moved.server, server, "android-1a2b", 7L))
        assertTrue("held nobody, now 8: act", ownerFrameNeedsAsk(moved.type, moved.payload, moved.server, server, "android-1a2b", null))
        // The phone's own claim echoed back: the owner it already holds. Nothing.
        assertFalse(ownerFrameNeedsAsk(moved.type, moved.payload, moved.server, server, "android-1a2b", 8L))
        // Released (a person deleted, an admin's change): act unless nobody was held.
        val released = wire("""{"type":"device_owner_changed","device_id":"android-1a2b","owner_person_id":null}""")
        assertTrue(ownerFrameNeedsAsk(released.type, released.payload, released.server, server, "android-1a2b", 7L))
        assertFalse(ownerFrameNeedsAsk(released.type, released.payload, released.server, server, "android-1a2b", null))
        // Every socket hears every device's change: another device's is never ours.
        val other = wire("""{"type":"device_owner_changed","device_id":"browser-ffff","owner_person_id":3}""")
        assertFalse(ownerFrameNeedsAsk(other.type, other.payload, other.server, server, "android-1a2b", 7L))
        assertFalse(ownerFrameNeedsAsk(other.type, other.payload, other.server, server, "android-1a2b", null))
        // No payload at all, or no device id: never this phone's.
        assertFalse(ownerChangedForThisDevice(DEVICE_OWNER_CHANGED_EVENT, null, server, server, "android-1a2b"))
        assertFalse(ownerFrameNeedsAsk(DEVICE_OWNER_CHANGED_EVENT, null, server, server, "android-1a2b", 7L))
        val noId = wire("""{"type":"device_owner_changed","owner_person_id":3}""")
        assertFalse(ownerFrameNeedsAsk(noId.type, noId.payload, noId.server, server, "android-1a2b", 7L))
        // A phone with no id yet matches nothing (not even an empty id).
        val blank = wire("""{"type":"device_owner_changed","device_id":"","owner_person_id":3}""")
        assertFalse(ownerFrameNeedsAsk(blank.type, blank.payload, blank.server, server, "", 7L))
        // Another server's socket: not the active server's phone.
        assertFalse(ownerFrameNeedsAsk(moved.type, moved.payload, "http://192.168.1.30:6369", server, "android-1a2b", 7L))
        // A channel event keeps its `data` as the payload.
        val channel = wire("""{"type":"library.cover.changed","data":{"track_ids":[1]}}""")
        assertEquals(DomovoiJson.parseToJsonElement("""{"track_ids":[1]}"""), channel.payload)
    }

    @Test fun aFrameDuringAClaimIsAskedAboutOnlyWhenTheClaimIsRefused() {
        val frames = OwnerFrames()
        assertTrue("no claim: ask now", frames.frame())
        frames.claimStarted()
        assertFalse("waits for the claim", frames.frame())
        assertFalse("the claim was taken: its answer is the truth", frames.claimEnded(refused = false))
        frames.claimStarted()
        assertFalse(frames.frame())
        assertTrue("refused: someone else changed it", frames.claimEnded(refused = true))
        frames.claimStarted()
        assertFalse("refused, nothing heard", frames.claimEnded(refused = true))
        assertTrue(frames.frame())
    }

    @Test fun claimsAreWrappedInTheFrameWatch() {
        val claim = repoFile("android/app/src/main/java/com/domovoi/app/ui/screens/people/ThisPhone.kt").readText()
        val body = claim.substringAfter("internal suspend fun claimHere(").substringBefore("\n}\n")
        assertTrue(body.contains("app.ownerFrames.claimStarted()"))
        assertTrue(body.contains("app.claimEnded(refused = out?.ok != true)"))
        val app = repoFile("android/app/src/main/java/com/domovoi/app/AppContainer.kt").readText()
        val frames = app.substringAfter("if (ev.type != com.domovoi.app.net.DEVICE_OWNER_CHANGED_EVENT) return@collect")
            .substringBefore("\n        }\n")
        // core-0191 #1: the held owner named again (the phone's own claim
        // echo) is ignored BEFORE anything is read again; anything else for
        // this phone re-reads and asks again, retried.
        val gate = frames.indexOf("if (!com.domovoi.app.net.ownerFrameNeedsAsk(ev.type, ev.payload, ev.server, active, prefs.deviceId, held)) return@collect")
        val wait = frames.indexOf("if (!ownerFrames.frame()) return@collect")
        val invalidate = frames.indexOf("prefs.personScope.invalidate()")
        val ask = frames.indexOf("askWhoseAgain()")
        assertTrue(gate in 0 until wait)
        assertTrue(wait in 0 until invalidate)
        assertTrue(invalidate in 0 until ask)
        assertTrue(app.substringAfter("private fun askWhoseAgain()").contains("withRetries(com.domovoi.app.net.OWNER_ASK_RETRY_MS)"))
    }

    // ── 4. "Forget the token" lets go first ─────────────────────────────

    private lateinit var web: MockWebServer
    private lateinit var base: String

    @Before fun up() {
        web = MockWebServer().also { it.start() }
        base = web.url("/").toString().trimEnd('/')
    }

    @After fun down() = web.shutdown()

    @Test fun theTokenJustDroppedGoesOnlyOnItsGoodbyeCallsToItsServer() = runBlocking {
        var held: String? = null
        val api = ApiClient(baseUrlProvider = { base }, tokenForServer = { held })
        repeat(4) { web.enqueue(MockResponse().setBody("""{"ok":true}""")) }
        withContext(PartingToken(base, "household-abc")) { api.delete("/api/away/enroll", onlyTo = base) }
        assertEquals("household-abc", web.takeRequest(5, TimeUnit.SECONDS)!!.getHeader(DEVICE_TOKEN_HEADER))
        // Without it, or for another server: nothing.
        api.delete("/api/away/enroll", onlyTo = base)
        assertNull(web.takeRequest(5, TimeUnit.SECONDS)!!.getHeader(DEVICE_TOKEN_HEADER))
        withContext(PartingToken("http://192.168.1.99:6369", "household-abc")) { api.delete("/api/away/enroll") }
        assertNull(web.takeRequest(5, TimeUnit.SECONDS)!!.getHeader(DEVICE_TOKEN_HEADER))
        // A token held again wins over it.
        held = "household-new"
        withContext(PartingToken(base, "household-abc")) { api.delete("/api/away/enroll") }
        assertEquals("household-new", web.takeRequest(5, TimeUnit.SECONDS)!!.getHeader(DEVICE_TOKEN_HEADER))
    }

    @Test fun theTokenJustDroppedNeverGoesToAnotherHost() {
        val req = okhttp3.Request.Builder().url("http://192.168.1.99:6369/api/away/enroll").delete()
            .tag(PartingToken::class.java, PartingToken(base, "household-abc")).build()
        assertNull(partingToken(req, base, TokenScope.baseOf(base)))
        val ok = okhttp3.Request.Builder().url("$base/api/away/enroll").delete()
            .tag(PartingToken::class.java, PartingToken("$base/", "household-abc")).build()
        assertEquals("household-abc", partingToken(ok, base, TokenScope.baseOf(base)))
        assertNull("not the active server any more", partingToken(ok, "http://192.168.1.30:6369", TokenScope.baseOf("http://192.168.1.30:6369")))
        assertEquals("PartingToken(…)", PartingToken(base, "household-abc").toString())
    }

    @Test fun theTokenJustDroppedGoesOnlyOnTheTwoGoodbyeDeletes() {
        fun req(method: String, path: String) = okhttp3.Request.Builder().url("$base$path")
            .method(method, if (method == "GET") null else ByteArray(0).toRequestBody())
            .tag(PartingToken::class.java, PartingToken(base, "household-abc")).build()
        val b = TokenScope.baseOf(base)
        assertEquals("household-abc", partingToken(req("DELETE", "/api/away/enroll"), base, b))
        assertEquals("household-abc", partingToken(req("DELETE", "/api/calendar/phones/android-1a2b?generation=3"), base, b))
        // Any other method on those paths, or any other path: never.
        assertNull(partingToken(req("GET", "/api/away/enroll"), base, b))
        assertNull(partingToken(req("POST", "/api/away/enroll"), base, b))
        assertNull(partingToken(req("PUT", "/api/calendar/phones/android-1a2b"), base, b))
        assertNull(partingToken(req("DELETE", "/api/devices/android-1a2b"), base, b))
        assertNull(partingToken(req("DELETE", "/api/calendar/phones/android-1a2b/extra"), base, b))
        assertNull(partingToken(req("DELETE", "/api/away/enroll/x"), base, b))
        assertTrue(PartingRoutes.carries("DELETE", "/domovoi/api/away/enroll", TokenScope.baseOf("http://192.168.1.20:6369/domovoi")))
        assertFalse(PartingRoutes.carries("DELETE", "/elsewhere/api/away/enroll", TokenScope.baseOf("http://192.168.1.20:6369/domovoi")))
    }

    @Test fun forgetTheTokenLetsGoBeforeItTellsTheHouse() {
        val panel = repoFile("android/app/src/main/java/com/domovoi/app/ui/screens/settings/ConnectionPanel.kt").readText()
        val body = panel.substringAfter("internal suspend fun forgetTokenHere(").substringBefore("\n}\n")
        val away = body.indexOf("app.prefs.forgetAway(server)")
        val token = body.indexOf("app.prefs.setDeviceTokenFor(server, null)")
        val delete = body.indexOf(".delete(com.domovoi.app.away.AwayEnroll.ENROLL)")
        val calendars = body.indexOf("CalendarShare.withdraw(context, app)")
        assertTrue(away in 0 until token)
        assertTrue("the house is told only after the phone let go", token in 0 until delete && token < calendars)
        assertTrue("to the captured server only", body.contains("ApiAwayHttp(app.api, server, deviceId)"))
        assertTrue("briefly", body.contains("withTimeoutOrNull(AWAY_GOODBYE_TIMEOUT_MS)"))
        assertTrue(body.contains("PartingToken(server, token)"))
        assertTrue("busy while it tells the house", panel.contains("if (forgetting) {"))
    }

    private fun repoFile(rel: String): File =
        listOf("../../$rel", "../$rel").map(::File).first { it.isFile }
}
