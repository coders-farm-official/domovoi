package com.domovoi.app.net

import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.put
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.util.concurrent.TimeUnit

/**
 * Claim approval on the phone (1.5.0; the server's claim_requests.py and
 * test_claim_approval.py are the shapes): the asker's states, the
 * approver's answer, the device key that needs a yes, the who's-using
 * card's rules, the top-level event frames, and the still cat.
 */
class ClaimApprovalTest {
    private val server = "http://192.168.1.20:6369"
    private val rid = "cr_" + "3f9a".repeat(6)

    private fun req(status: String, kind: String = "claim", extra: JsonObject.() -> JsonObject = { this }) = buildJsonObject {
        put("id", rid); put("kind", kind); put("person_id", 7); put("status", status)
        put("collected", status == "collected"); put("match_code", "4821")
        put("expires_at", "2026-11-30T03:15:00Z")
    }.extra()

    private fun JsonObject.with(vararg kv: Pair<String, kotlinx.serialization.json.JsonElement>) = JsonObject(this + kv)

    private fun refusal(status: Int, body: String) = ApiException(status, "refused", body = body)

    /** The house, scripted: [asks] and [reads] answer in turn. */
    private class FakeApi : ClaimAskApi {
        val asks = ArrayDeque<() -> JsonObject>()
        val reads = ArrayDeque<() -> JsonObject>()
        val askBodies = mutableListOf<JsonObject>()
        val presented = mutableListOf<String?>()
        var cancelled = 0
        override suspend fun ask(server: String, body: JsonObject, pendingKey: String?): JsonObject {
            askBodies += body; presented += pendingKey
            return asks.removeFirst()()
        }
        override suspend fun read(server: String, requestId: String, pendingKey: String?): JsonObject {
            presented += pendingKey
            return reads.removeFirst()()
        }
        override suspend fun cancel(server: String, requestId: String, pendingKey: String?) {
            presented += pendingKey; cancelled++
        }
    }

    private class FakeHooks : ClaimAskHooks {
        val collected = mutableListOf<JsonObject>()
        var pending: Pair<String, String>? = null
        var active: String? = null
        var dropped = 0
        override suspend fun collected(state: AskState, answer: JsonObject) { collected += answer }
        override suspend fun holdPendingKey(server: String, key: String, requestId: String): Boolean {
            pending = key to requestId; return true
        }
        override fun pendingKey(server: String) = pending
        override suspend fun promotePendingKey(server: String) { active = pending?.first; pending = null }
        override fun dropPendingKey(server: String) { pending = null; dropped++ }
    }

    // ── 1. The asker ─────────────────────────────────────────────────────

    @Test fun pendingThenApprovedCollectsTheKeyOnce() = runBlocking {
        val api = FakeApi(); val hooks = FakeHooks()
        val asker = ClaimAsker(api, hooks)
        api.asks += { req("pending") }
        val out = asker.askClaim(server, 7, "Sam") as AskOutcome.Started
        assertEquals(buildJsonObject { put("person_id", 7) }, api.askBodies.single())
        assertEquals(AskStatus.Pending, out.state.status)
        assertEquals("Waiting for one of Sam’s devices to say yes…", askLine(out.state))
        assertEquals("code 4821", askCodeLine(out.state))
        api.reads += { req("pending") }
        assertEquals(AskStatus.Pending, asker.poll()!!.status)
        // The first read after the yes carries the key and the row, once.
        api.reads += {
            req("approved").with("collected" to JsonPrimitive(true), "claim_key" to JsonPrimitive("ck-ONCE"),
                "device" to buildJsonObject { put("owner_person_id", 7); put("claim_key", "ck-ONCE") })
        }
        val done = asker.poll()!!
        assertEquals(AskStatus.Approved, done.status)
        assertEquals("This phone is Sam’s now.", askLine(done))
        assertEquals(1, hooks.collected.size)
        assertNull("no code once it is over", askCodeLine(done))
        // Nothing more is read, and nothing is collected twice.
        assertEquals(done, asker.poll())
        assertEquals(1, hooks.collected.size)
    }

    @Test fun deniedExpiredAndCancelled() = runBlocking {
        val api = FakeApi(); val hooks = FakeHooks()
        val asker = ClaimAsker(api, hooks)
        api.asks += { req("pending") }
        asker.askClaim(server, 7, "Sam")
        api.reads += { req("denied") }
        val denied = asker.poll()!!
        assertEquals(AskStatus.Denied, denied.status)
        assertEquals("Sam’s device said no.", askLine(denied))
        asker.clear()
        assertNull(asker.state.value)

        api.asks += { req("pending") }
        asker.askClaim(server, 7, "Sam")
        api.reads += { req("expired") }
        assertEquals("No answer. Try again, or ask an admin.", askLine(asker.poll()!!))

        // A read the house no longer answers (404): it ran out.
        api.asks += { req("pending") }
        asker.askClaim(server, 7, "Sam")
        api.reads += { throw refusal(404, """{"detail":"claim request not found"}""") }
        assertEquals(AskStatus.Expired, asker.poll()!!.status)

        // Offline for a moment: still waiting.
        api.asks += { req("pending") }
        asker.askClaim(server, 7, "Sam")
        api.reads += { throw java.io.IOException("offline") }
        assertEquals(AskStatus.Pending, asker.poll()!!.status)

        asker.cancel()
        assertEquals(1, api.cancelled)
        assertNull("the line goes at once", asker.state.value)
        assertTrue(hooks.collected.isEmpty())
    }

    @Test fun refusalsOfTheAskSayTheHousesWords() = runBlocking {
        val api = FakeApi(); val hooks = FakeHooks()
        val asker = ClaimAsker(api, hooks)
        val many = """{"detail":"too many asks from this phone or browser: wait 10 minutes and try again, or ask an admin","code":"too_many_requests"}"""
        api.asks += { throw refusal(429, many) }
        val r = asker.askClaim(server, 7, "Sam") as AskOutcome.Refused
        assertEquals(429, r.status)
        assertEquals(ClaimCodes.TOO_MANY, r.code)
        assertTrue(r.detail.startsWith("too many asks"))
        assertNull("no waiting line", asker.state.value)
        api.asks += { throw refusal(403, """{"detail":"Sam's device said no, so this phone or browser can't ask again for an hour. An admin can add it on the dashboard under People, or clear the wait there.","code":"claim_blocked"}""") }
        assertEquals(ClaimCodes.BLOCKED, (asker.askClaim(server, 7, "Sam") as AskOutcome.Refused).code)
        api.asks += { throw refusal(409, """{"detail":"another ask to confirm this phone or browser is already waiting. Try again in 5 minutes, or ask an admin.","code":"claim_request_pending"}""") }
        assertEquals(ClaimCodes.PENDING, (asker.askDeviceKey(server, "") as AskOutcome.Refused).code)
    }

    @Test fun claimedElsewhereByCodeAndByTheOldWords() {
        val body = """{"detail":"Sam is already claimed by another phone or browser. To add this one too, an admin can do it on the dashboard under People, or sign in as admin on this phone.","code":"claimed_elsewhere","approval":{"available":true}}"""
        val offer = claimedElsewhere(403, body, 7, "Sam")!!
        assertTrue(offer.available)
        assertEquals("the house's sentence, as it is", refusalDetail(body), offerText(offer))
        assertEquals("Ask Sam’s devices", askDevicesLabel("Sam"))
        assertFalse(claimedElsewhere(403, body.replace("true", "false"), 7, "Sam")!!.available)
        // An older server: no code, the words alone; nobody to ask.
        val old = """{"detail":"Sam is already claimed by another phone or browser. An admin can add this one too."}"""
        assertFalse(claimedElsewhere(403, old, 7, "Sam")!!.available)
        assertNotNull(claimedElsewhere(403, "Sam is already claimed by another phone or browser.", 7, "Sam"))
        assertNull(claimedElsewhere(403, """{"detail":"only that phone or browser itself"}""", 7, "Sam"))
        assertNull(claimedElsewhere(409, body, 7, "Sam"))
        // The claim route's refusal kinds go by code first.
        assertEquals(ClaimRefusal.TakenByAnother, claimRefusal(403, "x", "claimed_elsewhere"))
        assertEquals(ClaimRefusal.TakenByAnother, claimRefusal(403, "Sam is already claimed by another phone or browser."))
        assertEquals(ClaimRefusal.NeedsApproval, claimRefusal(403,
            "this phone or browser said it was Sam's before claims had keys, and it can't prove it is that device yet.", "claim_needs_approval"))
        // core-0191: by code, not every 409 as a shared screen.
        assertEquals(ClaimRefusal.SharedScreen, claimRefusal(409, "x", "shared_screen"))
        assertEquals(ClaimRefusal.SharedScreen, claimRefusal(409, "an older server, no code"))
        assertEquals(ClaimRefusal.Other, claimRefusal(409, "already waiting", "claim_request_pending"))
        assertEquals(ClaimRefusal.Other, claimRefusal(409, "nothing to do", "claim_not_needed"))
        assertEquals(ClaimRefusal.Other, claimRefusal(403, "blocked for an hour", "claim_blocked"))
        assertEquals(ClaimRefusal.Other, claimRefusal(429, "slow down", "too_many_requests"))
        assertEquals(ClaimRefusal.NeedsAdmin, claimRefusal(403, "only an admin", "claim_needs_admin"))
        assertEquals(ClaimRefusal.CantProve, claimRefusal(403, "no key", "claim_key_required"))
    }

    @Test fun someoneNewWaitsForAnAdminOrIsAddedAtOnce() = runBlocking {
        val api = FakeApi(); val hooks = FakeHooks()
        val asker = ClaimAsker(api, hooks)
        api.asks += { req("pending", "new_person").with("person_id" to kotlinx.serialization.json.JsonNull, "proposed_name" to JsonPrimitive("Robin")) }
        val s = (asker.askNewPerson(server, " Robin ") as AskOutcome.Started).state
        assertEquals(buildJsonObject { put("kind", "new_person"); put("name", "Robin") }, api.askBodies.last())
        assertEquals("Welcome, Robin! Waiting for an admin to say yes.", askLine(s))
        api.reads += { req("denied", "new_person") }
        assertEquals("An admin said no.", askLine(asker.poll()!!))
        asker.clear()
        // Self-add on: the house answers collected at once, with the key.
        api.asks += {
            req("collected", "new_person").with("proposed_name" to JsonPrimitive("Robin"), "claim_key" to JsonPrimitive("ck"),
                "device" to buildJsonObject { put("owner_person_id", 9) })
        }
        val now = (asker.askNewPerson(server, "Robin") as AskOutcome.Started).state
        assertEquals(AskStatus.Approved, now.status)
        assertEquals("This phone is Robin’s now.", askLine(now))
        assertEquals(1, hooks.collected.size)
        // A name the house has: pick that person instead.
        api.asks += { throw refusal(409, """{"detail":"There's already a Sam. Is that you?","code":"person_exists","people":[{"id":7,"name":"Sam"}]}""") }
        val dup = asker.askNewPerson(server, "sam") as AskOutcome.PersonExists
        assertEquals("There's already a Sam. Is that you?", dup.detail)
        assertEquals(listOf(7L to "Sam"), dup.people)
    }

    // ── 2. The device key that needs a yes ───────────────────────────────

    @Test fun aDeviceKeyAskHoldsTheKeyInactiveUntilTheYes() = runBlocking {
        val api = FakeApi(); val hooks = FakeHooks()
        val asker = ClaimAsker(api, hooks)
        api.asks += { req("pending", "device_key").with("device_key" to JsonPrimitive("dk-NEW-key-handed-once-AAAAAAAAAAAAAAAAAAAA")) }
        val s = (asker.askDeviceKey(server, "Sam") as AskOutcome.Started).state
        assertEquals(buildJsonObject { put("kind", "device_key") }, api.askBodies.single())
        assertEquals("held, not the device key", "dk-NEW-key-handed-once-AAAAAAAAAAAAAAAAAAAA" to rid, hooks.pending)
        assertNull(hooks.active)
        assertEquals("Waiting for one of Sam’s devices or an admin to say yes…", askLine(s))
        // Its own reads present it.
        api.reads += { req("pending", "device_key") }
        asker.poll()
        assertEquals("dk-NEW-key-handed-once-AAAAAAAAAAAAAAAAAAAA", api.presented.last())
        assertNull(hooks.active)
        // The yes: it becomes the device key.
        api.reads += { req("collected", "device_key") }
        val done = asker.poll()!!
        assertEquals(AskStatus.Approved, done.status)
        assertEquals("Confirmed: this phone’s private chats are back.", askLine(done))
        assertEquals("dk-NEW-key-handed-once-AAAAAAAAAAAAAAAAAAAA", hooks.active)
        assertNull(hooks.pending)
        assertTrue("a device key never collects a claim", hooks.collected.isEmpty())
    }

    @Test fun aReplacementClosedAfterFiveWrongCodesSaysSo() = runBlocking {
        // core-0192: status "closed" + closed_reason "too_many_wrong_codes".
        val api = FakeApi(); val hooks = FakeHooks()
        val asker = ClaimAsker(api, hooks)
        api.asks += { req("pending", "device_key").with("device_key" to JsonPrimitive("dk-replace")) }
        asker.askDeviceKey(server, "Sam")
        api.reads += { req("closed", "device_key").with("closed_reason" to JsonPrimitive("too_many_wrong_codes")) }
        val closed = asker.poll()!!
        assertEquals(AskStatus.Closed, closed.status)
        assertEquals("Closed: the code was typed wrong five times. Ask again, or ask an admin.", askLine(closed))
        assertNull("the held key goes with it", hooks.pending)
        assertNull(askCodeLine(closed))
        // Closed for a reason this app doesn't know: the plain no-answer line.
        assertEquals(ASK_EXPIRED, askClosedText("something_new"))
        assertEquals(ASK_EXPIRED, askClosedText(null))
    }

    @Test fun aWrongCodeShowsTheHousesDetailAsSent() {
        val sent = "type the 4-digit code the asking phone or browser shows to say yes (3 tries left)"
        assertEquals(
            AnswerOutcome.WrongCode(sent),
            answerOutcome(refusal(403, """{"detail":"$sent","code":"claim_code_mismatch"}""")),
        )
    }

    @Test fun startFreshOnlyWhenTheHouseOffersANewId() {
        fun pending(vararg via: String) = KeyPending("lost", 7, "Sam", true, via.toList(), true)
        val offered = { lost: Boolean, p: KeyPending? -> com.domovoi.app.ui.screens.settings.startFreshOffered(lost, p) }
        assertTrue(offered(true, pending("approval", "admin", "new_id")))
        assertFalse("a lost key the house doesn't offer a new id for", offered(true, pending("approval", "admin")))
        assertTrue("a pending key the house says may start over", offered(false, pending("new_id")))
        assertFalse(offered(false, pending("admin")))
        // A house older than claim approval: a lost key, as before.
        assertTrue(offered(true, null))
        assertFalse(offered(false, null))
    }

    @Test fun aDeviceKeyAskThatEndsWithoutAYesDropsTheKey() = runBlocking {
        val api = FakeApi(); val hooks = FakeHooks()
        val asker = ClaimAsker(api, hooks)
        api.asks += { req("pending", "device_key").with("person_id" to kotlinx.serialization.json.JsonNull, "device_key" to JsonPrimitive("dk-x")) }
        val s = (asker.askDeviceKey(server, "") as AskOutcome.Started).state
        assertEquals("Waiting for an admin to say yes…", askLine(s))
        api.reads += { req("denied", "device_key").with("person_id" to kotlinx.serialization.json.JsonNull) }
        assertEquals("An admin said no.", askLine(asker.poll()!!))
        assertNull(hooks.pending)
        assertNull(hooks.active)
        // Asking again while one waits presents the held key (the same ask comes back).
        hooks.pending = "dk-held" to rid
        api.asks += { req("pending", "device_key") }
        asker.askDeviceKey(server, "")
        assertEquals("dk-held", api.presented.last())
    }

    @Test fun theRegistrationsPendingNeverStartsOver() = runBlocking {
        val web = MockWebServer().also { it.start() }
        try {
            val base = web.url("/").toString().trimEnd('/')
            val book = Book()
            web.enqueue(MockResponse().setBody(
                """{"device_id":"android-1a2b","name":"Pixel","owner_person_id":7,"owner_person_name":"Sam",
                   "device_key":null,"device_key_ok":false,
                   "device_key_pending":{"reason":"lost","person_id":7,"person_name":"Sam","has_chats":true,
                     "via":["approval","admin"],"approval":{"available":true},"request":null}}""",
            ))
            val api = ApiClient({ base })
            registerWith(api, book, book, base, "Pixel", "ua")
            val p = book.pending[base]!!
            assertEquals("lost", p.reason)
            assertTrue(p.byApproval)
            assertEquals("This phone lost its key, so its private chats are hidden here.", keyPendingTitle(p))
            assertEquals("Ask Sam’s devices or an admin to confirm this phone.", keyPendingDetail(p))
            assertEquals("Ask Sam’s devices", keyPendingAskLabel(p))
            assertEquals("never starts over by itself", 0, book.startedOver)
            // A first key for a row with a person, and nobody else can say yes.
            web.enqueue(MockResponse().setBody(
                """{"device_id":"android-1a2b","name":"Pixel","device_key":null,"device_key_ok":null,
                   "device_key_pending":{"reason":"person","person_id":7,"person_name":"Sam","has_chats":false,
                     "via":["admin"],"approval":{"available":false},"request":null}}""",
            ))
            registerWith(api, book, book, base, "Pixel", "ua")
            val q = book.pending[base]!!
            assertFalse(q.byApproval)
            assertEquals("This phone needs a yes before its private chats show here.", keyPendingTitle(q))
            assertEquals("Ask an admin to confirm this phone.", keyPendingDetail(q))
            assertEquals("Ask an admin", keyPendingAskLabel(q))
            // Lost with no approver: the admin's words, as before.
            assertEquals(RECONNECT_NEEDED, keyPendingDetail(q.copy(reason = "lost")))
            // Key OK at last: the note goes, and an inactive key with it.
            book.held = "dk-x" to rid
            web.enqueue(MockResponse().setBody("""{"device_id":"android-1a2b","name":"Pixel","device_key_ok":true}"""))
            registerWith(api, book, book, base, "Pixel", "ua")
            assertNull(book.pending[base])
            assertNull(book.held)
            assertEquals(0, book.startedOver)
            // R7F-ANDROID-ID-1: while the vault can't be read, no note and no ask.
            book.unreadable = true
            web.enqueue(MockResponse().setBody(
                """{"device_id":"android-1a2b","name":"Pixel","device_key":null,"device_key_ok":false,
                   "device_key_pending":{"reason":"lost","person_id":7,"person_name":"Sam","has_chats":true,
                     "via":["approval","admin","new_id"],"approval":{"available":true},"request":null}}""",
            ))
            registerWith(api, book, book, base, "Pixel", "ua")
            assertNull("an unreadable vault is not a lost key", book.pending[base])
        } finally {
            web.shutdown()
        }
    }

    @Test fun theInactiveKeyGoesOnItsOwnRequestsCallsAlone() = runBlocking {
        val web = MockWebServer().also { it.start() }
        try {
            val base = web.url("/").toString().trimEnd('/')
            val active = "dk-active-FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF"
            val api = ApiClient({ base }, { "household-abc" }, deviceKeyForServer = { if (it == base) active else null })
            val own = "/api/devices/android-1a2b/claim-requests/$rid"
            repeat(4) { web.enqueue(MockResponse().setBody("{}")) }
            withContext(PendingDeviceKey(base, "dk-pending-AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA")) {
                api.get(own)
                api.post("/api/devices/android-1a2b/claim-requests", buildJsonObject { put("kind", "device_key") })
                // Any other key route keeps the held key, even in its context.
                api.get("/api/chat/threads")
            }
            api.get(own)
            fun next() = web.takeRequest(5, TimeUnit.SECONDS)!!.getHeader(DEVICE_KEY_HEADER)
            assertEquals("dk-pending-AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA", next())
            assertEquals("dk-pending-AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA", next())
            assertEquals(active, next())
            assertEquals("outside its context, the held key", active, next())
            // Another server's pending key never goes.
            web.enqueue(MockResponse().setBody("{}"))
            withContext(PendingDeviceKey("http://192.168.1.30:6369", "dk-other")) { api.get(own) }
            assertEquals(active, next())
            assertEquals("PendingDeviceKey(…)", PendingDeviceKey(base, "secret").toString())
        } finally {
            web.shutdown()
        }
        assertTrue(PendingKeyRoutes.carries("/api/devices/android-1a2b/claim-requests"))
        assertTrue(PendingKeyRoutes.carries("/api/devices/android-1a2b/claim-requests/$rid"))
        assertFalse(PendingKeyRoutes.carries("/api/devices/android-1a2b/person"))
        assertFalse(PendingKeyRoutes.carries("/api/claim-requests/$rid/answer"))
        // The approver's routes carry the device key.
        assertTrue(DeviceKeyRoutes.carries("/api/people/7/claim-requests"))
        assertTrue(DeviceKeyRoutes.carries("/api/people/7/devices"))
        assertTrue(DeviceKeyRoutes.carries("/api/claim-requests/$rid/answer"))
        assertFalse(DeviceKeyRoutes.carries("/api/people/self-add"))
    }

    private class Book : ClaimBook, DeviceKeyBook {
        var unreadable = false
        override fun deviceKeysUnreadable() = unreadable
        val pending = HashMap<String, KeyPending>()
        var held: Pair<String, String>? = null
        var startedOver = 0
        var key: String? = null
        override fun deviceOwnerFor(server: String): DeviceOwner? = null
        override fun claimKeyFor(server: String): String? = null
        override fun rememberDeviceOwner(server: String, owner: DeviceOwner?, claimKey: String?) {}
        override fun setSharedScreen(url: String, shared: Boolean) {}
        override fun deviceKeyFor(server: String) = key
        override fun rememberDeviceKey(server: String, key: String?): Boolean { this.key = key; return true }
        override fun deviceIdFor(server: String) = "android-1a2b"
        override fun startOverAt(server: String): String { startedOver++; return "android-new" }
        override fun reconnectNeededAt(server: String) = false
        override fun setReconnectNeeded(server: String, needed: Boolean) {}
        override fun setKeyPending(server: String, pending: KeyPending?) {
            if (pending == null) this.pending.remove(server) else this.pending[server] = pending
        }
        override fun pendingDeviceKeyFor(server: String) = held
        override fun rememberPendingDeviceKey(server: String, key: String?, requestId: String?): Boolean {
            held = if (key != null && requestId != null) key to requestId else null
            return true
        }
    }

    // ── 3. The approver ──────────────────────────────────────────────────

    private fun approvals(vararg extra: JsonObject) = approvalRequests(JsonArray(extra.toList()))

    private fun card(id: String = rid, asker: String = "android-ffff", kind: String = "claim", expires: String = "2099-01-01T00:00:00Z",
                     replaces: Boolean = false, adminOnly: Boolean = false) = buildJsonObject {
        put("id", id); put("kind", kind); put("person_id", 7); put("asker_device_id", asker)
        put("asker_name", "Pixel 8"); put("asker_kind", "Android phone"); put("expires_at", expires)
        if (!replaces) put("match_code", "4821")
        put("replaces_key", replaces); put("admin_only", adminOnly)
    }

    @Test fun theApprovalCardNamesTheAskingDeviceAndItsCode() {
        val q = approvals(card()).single()
        assertEquals("A phone wants to be Sam’s too: Pixel 8 (Android phone). Is it yours?", approvalCardText(q, "Sam"))
        assertEquals("It should show the code 4821.", approvalDetail(q))
        val browser = approvals(card().let { JsonObject(it + ("asker_kind" to JsonPrimitive("browser"))) }).single()
        assertTrue(approvalCardText(browser, "Sam").startsWith("A browser wants to be Sam’s too"))
        // A key replacement: the code is typed, never shown; an admin's alone while that key is alive.
        val swap = approvals(card(kind = "device_key", replaces = true)).single()
        assertTrue(approvalCardText(swap, "Sam").contains("Yes signs out the device called Pixel 8"))
        assertEquals("To say yes, type the 4-digit code the asking device shows.", approvalDetail(swap, liveAdmin = true))
        val alive = approvals(card(kind = "device_key", replaces = true, adminOnly = true)).single()
        assertTrue(approvalDetail(alive)!!.contains("only an admin"))
        assertEquals("Yes signs out the device called Pixel 8 that uses this key now.",
            approvalCardText(swap, "Sam").substringAfter("as Sam’s. "))
        assertNull("the code is never on the card", swap.matchCode)
        // admin_only: "No" alone, unless this phone holds a live admin Bearer.
        assertFalse(approvalYesShown(alive, liveAdmin = false))
        assertTrue(approvalYesShown(alive, liveAdmin = true))
        // core-0196 (owner): replacing a lost key is an admin's alone too.
        assertFalse(approvalYesShown(swap, liveAdmin = false))
        assertTrue(approvalYesShown(swap, liveAdmin = true))
        assertTrue(answerNeedsAdmin(swap) && answerNeedsAdmin(alive))
        assertTrue(approvalDetail(swap)!!.startsWith("Only an admin (signed in on this phone) can say yes"))
        // A first key (device_key, not a replacement): its yes types the code
        // too (owner decision), with no admin needed; a claim's doesn't.
        val first = approvals(card(kind = "device_key")).single()
        assertTrue(answerNeedsTypedCode(first))
        assertFalse(answerNeedsAdmin(first))
        assertTrue(approvalYesShown(first, liveAdmin = false))
        assertEquals("To say yes, type the 4-digit code the asking device shows.", approvalDetail(first))
        assertTrue(answerNeedsTypedCode(swap))
        assertFalse(answerNeedsTypedCode(q))
        val ui = repoFile("android/app/src/main/java/com/domovoi/app/ui/screens/people/ClaimApprovalUi.kt").readText()
        assertTrue(ui.contains("if (com.domovoi.app.net.answerNeedsTypedCode(q)) typing = q else answer(q, true)"))
        assertTrue(ui.contains("if (yes && com.domovoi.app.net.answerNeedsAdmin(q)) {"))
        assertTrue(ui.contains("detail = approvalDetail("))
        assertTrue(ui.contains("q, liveAdmin,"))
        assertTrue(ui.contains("showsChats = "))
        assertTrue(ui.contains("adminChats = "))
        // The holder's "No, keep mine" is a plain no, sent with its own key.
        assertTrue(DeviceKeyRoutes.carries("/api/claim-requests/$rid/answer"))
        assertEquals("Someone asked to replace this phone’s key.", KEY_REPLACE_TITLE)
        assertEquals(buildJsonObject { put("answer", "yes"); put("code", "4821") }, answerBody(true, " 4821 "))
        assertEquals(buildJsonObject { put("answer", "no") }, answerBody(false, "4821"))
        // Not this phone's own, not one answered here, not one run out; junk ids dropped.
        val all = approvals(card(), card(id = "cr_" + "a".repeat(24), asker = "android-1a2b"),
            card(id = "cr_" + "b".repeat(24), expires = "2001-01-01T00:00:00Z"), card(id = "nope"))
        assertEquals(3, all.size)
        assertEquals(listOf(rid), visibleApprovals(all, "android-1a2b", emptySet(), System.currentTimeMillis()).map { it.id })
        assertTrue(visibleApprovals(all, "android-1a2b", setOf(rid), System.currentTimeMillis()).isEmpty())
    }

    @Test fun anAnswerAfterAnotherIsSaidPlainly() {
        assertEquals(AnswerOutcome.Closed("This request was already answered, cancelled, or ran out of time."), answerOutcome(refusal(409,
            """{"detail":"this request was already answered, cancelled, or ran out of time","code":"claim_request_closed"}""")))
        // The asking row is no longer the person's (or its key changed): said plainly too.
        assertEquals(AnswerOutcome.Closed("This phone or browser's key or person changed since it asked: ask again."), answerOutcome(refusal(409,
            """{"detail":"this phone or browser's key or person changed since it asked: ask again","code":"claim_request_closed"}""")))
        assertEquals(AnswerOutcome.Closed(ANSWER_CLOSED), answerOutcome(refusal(409, "")))
        assertTrue(answerOutcome(refusal(403, """{"detail":"type the 4-digit code","code":"claim_code_mismatch"}""")) is AnswerOutcome.WrongCode)
        assertTrue(answerOutcome(refusal(403, """{"detail":"only one of Sam's own phones","code":"claim_not_approver"}""")) is AnswerOutcome.Refused)
    }

    @Test fun onlyTheKeyedPersonsPhoneApproves() {
        val sam = DeviceOwner(7, "Sam")
        assertEquals(sam, approverPerson(sam, holdsDeviceKey = true, shared = false))
        assertNull("no key: it can't prove itself", approverPerson(sam, holdsDeviceKey = false, shared = false))
        assertNull("a shared screen never approves", approverPerson(sam, holdsDeviceKey = true, shared = true))
        assertNull(approverPerson(null, holdsDeviceKey = true, shared = false))
    }

    // ── 4. Events: ids only, top level ───────────────────────────────────

    private fun frame(text: String) = DomovoiJson.parseToJsonElement(text).jsonObject

    @Test fun theFramesAreReadAtTheTopLevel() {
        assertEquals(ClaimEvent.RequestChanged(7, rid), claimEvent(CLAIM_REQUEST_EVENT, frame("""{"type":"claim_request","person_id":7,"request_id":"$rid"}""")))
        assertEquals(ClaimEvent.Answered(rid, "android-1a2b"),
            claimEvent(CLAIM_REQUEST_ANSWERED_EVENT, frame("""{"type":"claim_request_answered","request_id":"$rid","device_id":"android-1a2b"}""")))
        assertEquals(ClaimEvent.KeyReplaceRequested("android-1a2b", rid),
            claimEvent(KEY_REPLACE_REQUESTED_EVENT, frame("""{"type":"device_key_replace_requested","device_id":"android-1a2b","request_id":"$rid"}""")))
        assertNull("nested under data: not the final shape", claimEvent(CLAIM_REQUEST_EVENT, frame("""{"type":"claim_request","data":{"person_id":7,"request_id":"$rid"}}""")))
        assertNull(claimEvent(CLAIM_REQUEST_EVENT, frame("""{"type":"claim_request","person_id":7,"request_id":"cr_x"}""")))
        // Another person's request, or another server's socket: ignored.
        val ev = ClaimEvent.RequestChanged(7, rid)
        assertTrue(concernsApprover(ev, 7, server, "$server/"))
        assertFalse(concernsApprover(ev, 8, server, server))
        assertFalse(concernsApprover(ev, 7, "http://192.168.1.30:6369", server))
        assertFalse(concernsApprover(ev, null, server, server))

        val mine = frame("""{"type":"device_owner_changed","device_id":"android-1a2b","owner_person_id":7}""")
        assertTrue(ownerChangedForThisDevice(DEVICE_OWNER_CHANGED_EVENT, mine, server, server, "android-1a2b"))
        assertTrue(ownerFrameNamesHeldOwner(mine, 7L))
        assertFalse(ownerFrameNamesHeldOwner(mine, 8L))
        assertTrue("released, nobody held", ownerFrameNamesHeldOwner(frame("""{"type":"device_owner_changed","device_id":"android-1a2b","owner_person_id":null}"""), null))
        assertFalse("the provisional envelope is gone",
            ownerChangedForThisDevice(DEVICE_OWNER_CHANGED_EVENT, frame("""{"type":"device_owner_changed","data":{"device_id":"android-1a2b"}}"""), server, server, "android-1a2b"))
        assertFalse(ownerChangedForThisDevice(DEVICE_OWNER_CHANGED_EVENT, null, server, server, "android-1a2b"))
        // The socket keeps the whole message for these.
        assertEquals(mine, WsEvent("device_owner_changed", null, server, mine).frame)
    }

    @Test fun theRowsFlagsNeverStartASecondRefresh() {
        val row = frame("""{"device_id":"android-1a2b","owner_person_id":8,"refresh":"full","admin_ended":true}""")
        assertEquals(OwnerChangeFlags(fullRefresh = true, adminEnded = true), ownerChangeFlags(row))
        assertEquals(OwnerChangeFlags(fullRefresh = false, adminEnded = false), ownerChangeFlags(frame("""{"device_id":"x"}""")))
        // The refresh is the identity change's alone: nothing in the app reads
        // `refresh` to start one.
        val sources = listOf("AppContainer.kt", "net/DeviceRegistry.kt", "net/ClaimApproval.kt", "ui/screens/people/ThisPhone.kt",
            "ui/screens/people/ClaimApprovalUi.kt").joinToString("\n") {
            repoFile("android/app/src/main/java/com/domovoi/app/$it").readText()
        }
        assertFalse(sources.contains("fullRefresh) "))
        assertFalse(sources.contains(".fullRefresh &&"))
    }

    // ── 5. "Who's using this phone?" ─────────────────────────────────────

    @Test fun theCardsVisibilityRules() {
        fun shown(paired: Boolean = true, owner: DeviceOwner? = null, shared: Boolean = false, room: Boolean = false,
                  snoozed: Boolean = false, ask: AskState? = null) = whoCardShown(paired, owner, shared, room, snoozed, ask)
        assertTrue(shown())
        assertFalse("unpaired", shown(paired = false))
        assertFalse("someone's", shown(owner = DeviceOwner(7, "Sam")))
        assertFalse("a shared screen", shown(shared = true))
        assertFalse("a room", shown(room = true))
        assertFalse("not now", shown(snoozed = true))
        val asking = AskState(server, AskKind.Claim, rid, 7, "Sam")
        assertTrue("its own ask stays to say how it went", shown(owner = DeviceOwner(7, "Sam"), ask = asking))
        assertFalse("a device-key ask is the note's", shown(owner = DeviceOwner(7, "Sam"), ask = asking.copy(kind = AskKind.DeviceKey)))
        // Dev-core run: an approved ask never holds the card up, nor stands in
        // for the names after a later "not me".
        val approved = asking.copy(status = AskStatus.Approved)
        assertFalse("This phone is Sam's now: the card goes", shown(owner = DeviceOwner(7, "Sam"), ask = approved))
        assertTrue("not me later: the card, with the names", shown(owner = null, ask = approved))
        assertNull(whoCardAsk(approved))
        assertEquals(asking, whoCardAsk(asking))
        assertEquals("a no stays to be read", asking.copy(status = AskStatus.Denied), whoCardAsk(asking.copy(status = AskStatus.Denied)))
        assertEquals("Who’s using this phone?", WHO_TITLE)
        assertEquals("Pick your name so your chats, music and reminders are yours.", WHO_SUB)
    }

    @Test fun aFinishedAsksLineGoesOnAnyOwnerChange() = runBlocking {
        val api = FakeApi(); val hooks = FakeHooks()
        val asker = ClaimAsker(api, hooks)
        api.asks += { req("pending") }
        asker.askClaim(server, 7, "Sam")
        asker.ownerChanged()
        assertEquals("one still waiting stays", AskStatus.Pending, asker.state.value?.status)
        api.reads += { req("approved").with("claim_key" to JsonPrimitive("ck"), "device" to buildJsonObject { put("owner_person_id", 7) }) }
        assertEquals(AskStatus.Approved, asker.poll()!!.status)
        // "This phone is Sam's now. ok", then "not me" (or any owner change).
        asker.ownerChanged()
        assertNull(asker.state.value)
        // The app wires it into every identity change.
        val app = repoFile("android/app/src/main/java/com/domovoi/app/AppContainer.kt").readText()
        val hook = app.substringAfter("prefs.personScope.onChange { old, new ->").substringBefore("personRefresh.onIdentityChange(old, new)")
        assertTrue(hook.contains("claimAsk.ownerChanged()"))
        val card = repoFile("android/app/src/main/java/com/domovoi/app/ui/screens/home/WhoIsUsingCard.kt").readText()
        assertTrue(card.contains("whoCardAsk(") && card.contains("ClaimAskLine(onlyUnfinishedYes = true)"))
    }

    @Test fun noKeepMineThatFailsKeepsTheCard() {
        // Main (Low), matching the iPhone: sent or already over (409), the
        // card goes; any other failure keeps it and says so.
        assertTrue(keepMineCardGoes(null))
        assertTrue(keepMineCardGoes(refusal(409, """{"detail":"already answered","code":"claim_request_closed"}""")))
        assertFalse(keepMineCardGoes(java.io.IOException("offline")))
        assertFalse(keepMineCardGoes(refusal(500, "boom")))
        assertFalse(keepMineCardGoes(refusal(403, """{"code":"claim_not_approver"}""")))
        assertEquals("Couldn't send your no. Try again.", KEEP_MINE_FAILED)
        val ui = repoFile("android/app/src/main/java/com/domovoi/app/ui/screens/people/ClaimApprovalUi.kt").readText()
        val keep = ui.substringAfter("replaceAsks.forEach { rid ->").substringBefore("Text(\"No, keep mine\")")
        assertTrue(keep.contains("if (com.domovoi.app.net.keepMineCardGoes(failure))") && keep.contains("toast(com.domovoi.app.net.KEEP_MINE_FAILED)"))
    }

    @Test fun aDeviceKeyYesReplacesAHeldKeyOnlyWhenTheHouseSaidItIsLost() {
        // R7F-ANDROID-ID-1.
        assertTrue("no key held: it may", pendingKeyMayReplace(holdsKey = false, reconnectNeeded = false, pendingReason = null))
        assertTrue(pendingKeyMayReplace(holdsKey = true, reconnectNeeded = true, pendingReason = null))
        assertTrue(pendingKeyMayReplace(holdsKey = true, reconnectNeeded = false, pendingReason = "lost"))
        assertFalse("a held key the house didn't call lost stays", pendingKeyMayReplace(true, false, "person"))
        assertFalse(pendingKeyMayReplace(true, false, null))
        assertNull(keyPendingUnlessUnreadable(KeyPending("lost", 7, "Sam", true, listOf("new_id"), true), unreadable = true))
        val prefs = repoFile("android/app/src/main/java/com/domovoi/app/data/Prefs.kt").readText()
        val promote = prefs.substringAfter("fun promotePendingDeviceKey(").substringBefore("\n    }\n")
        assertTrue(promote.contains("pendingKeyMayReplace(") && promote.indexOf("pendingKeyMayReplace(") < promote.indexOf("setDeviceKeys(next)"))
    }

    @Test fun adminActionsStayOnTheHouseTheyBeganAt() {
        // R7F-ANDROID-ID-3.
        requireSameServer("http://192.168.1.20:6369/", "http://192.168.1.20:6369")
        assertTrue(runCatching { requireSameServer("http://192.168.1.30:6369", "http://192.168.1.20:6369") }
            .exceptionOrNull() is ServerChangedException)
        val claim = repoFile("android/app/src/main/java/com/domovoi/app/ui/screens/people/ClaimApprovalUi.kt").readText()
        assertTrue(claim.substringAfter("internal suspend fun adminClaimHere(").contains("com.domovoi.app.net.requireSameServer(srv, server)"))
        val card = repoFile("android/app/src/main/java/com/domovoi/app/ui/screens/home/WhoIsUsingCard.kt").readText()
        assertTrue(card.contains("com.domovoi.app.net.requireSameServer(srv, here)"))
    }

    @Test fun theOwnerFrameHoldNeverOutlivesItsRead() {
        // R7F-ANDROID-ID-6.
        var t = 0L
        val frames = OwnerFrames { t }
        // A read that carried a key: its own watch ends, the collection's holds.
        frames.claimStarted()
        frames.holdCollection(rid)
        frames.claimEnded(refused = false)
        assertFalse("held for the collection", frames.frame())
        assertFalse(frames.collectionEnded(rid, refused = false))
        assertTrue("stored: frames go through", frames.frame())
        // Ending an id never held (the self-add 201) changes nothing.
        frames.claimStarted()
        assertFalse(frames.collectionEnded("cr_" + "c".repeat(24), refused = false))
        assertFalse("still the claim's hold", frames.frame())
        frames.claimEnded(refused = false)
        // A key never stored (a device_key read, a second copy): not forever.
        frames.holdCollection(rid)
        assertFalse(frames.frame())
        t += OwnerFrames.COLLECTION_HOLD_MS + 1
        assertTrue("the hold ran out", frames.frame())
        val app = repoFile("android/app/src/main/java/com/domovoi/app/AppContainer.kt").readText()
        val read = app.substringAfter("override suspend fun read(server: String, requestId: String").substringBefore("override suspend fun cancel(")
        assertTrue(read.contains("if (collected) ownerFrames.holdCollection(requestId)"))
        assertTrue(read.substringAfter("} finally {").contains("claimEnded(refused = !collected)"))
        assertTrue(app.substringAfter("override suspend fun collected(").contains("collectionEnded(state.requestId, refused = false)"))
    }

    @Test fun notNowHidesItForSevenDays() {
        val day = 24 * 3600 * 1000L
        val at = 1_000_000_000_000L
        assertFalse(whoSnoozed(null, at))
        assertTrue(whoSnoozed(at, at))
        assertTrue(whoSnoozed(at, at + 7 * day - 1))
        assertFalse(whoSnoozed(at, at + 7 * day))
        // The snooze goes when the phone stops being someone's ("not me").
        val app = repoFile("android/app/src/main/java/com/domovoi/app/AppContainer.kt").readText()
        val left = app.substringAfter("if (com.domovoi.app.net.PersonScope.personLeft(old, new)) {").substringBefore("}")
        assertTrue(left.contains("prefs.setWhoSnooze(old.server, null)"))
    }

    // ── 6. People → the person → devices ─────────────────────────────────

    @Test fun howEachDeviceWasLinked() {
        val rows = personDevices(DomovoiJson.parseToJsonElement("""[
            {"device_id":"android-1","name":"Pixel 8","platform":"android","kind":"Android phone","last_seen_at":"2026-11-30T10:00:00Z",
             "linked_at":"2026-11-30T09:00:00Z","linked_by":"approval","approved_by_name":"Sam's iPhone","approved_by_admin":false,
             "approved_at":"2026-11-30T09:00:00Z","has_device_key":true,"this_device":true},
            {"device_id":"browser-2","name":"Kitchen","kind":"browser","linked_by":"this_is_me","linked_at":"2026-11-01T09:00:00Z"},
            {"device_id":"ios-3","name":"iPad","kind":"iPhone","linked_by":"admin"},
            {"device_id":"ios-4","name":"Old","kind":"iPhone","linked_by":"approval","approved_by_admin":true,"approved_at":"2026-11-02T00:00:00Z"}
        ]"""))
        val date: (String?) -> String = { it?.take(10).orEmpty() }
        assertEquals("linked by approval from Sam's iPhone on 2026-11-30", howLinked(rows[0], date))
        assertTrue(rows[0].thisDevice)
        assertEquals("said “this is me” on 2026-11-01", howLinked(rows[1], date))
        assertEquals("linked by an admin", howLinked(rows[2], date))
        assertEquals("linked by approval from an admin on 2026-11-02", howLinked(rows[3], date))
    }

    // ── 7. The cat ───────────────────────────────────────────────────────

    @Test fun reduceMotionKeepsTheCatStill() {
        assertFalse("animator duration scale 0: still", CatMotion.animates(0f))
        assertTrue(CatMotion.animates(1f))
        assertTrue(CatMotion.animates(0.5f))
        // A bout moves each part, and rests outside it: never a loop of its own.
        assertEquals(CatPose.STILL, CatMotion.pose(0))
        assertEquals(CatPose.STILL, CatMotion.pose(CatMotion.BOUT_MS))
        assertEquals(CatPose.STILL, CatMotion.pose(CatMotion.BOUT_MS + 5_000))
        val samples = (0 until CatMotion.BOUT_MS.toInt() step 20).map { CatMotion.pose(it.toLong()) }
        assertTrue("tilt", samples.any { it.head < -5f })
        assertTrue("twitch", samples.any { it.earLeft < -5f } && samples.any { it.earRight < -5f })
        assertTrue("blink", samples.any { it.eyes < 0.5f })
        assertTrue("sway", samples.any { it.tail < -5f })
        val r = java.util.Random(4)
        repeat(200) { assertTrue(CatMotion.nextPauseMs(r) in 6_000L..15_000L) }
        // The composable asks before it moves, and draws no description.
        val ui = repoFile("android/app/src/main/java/com/domovoi/app/ui/components/WhoCat.kt").readText()
        assertTrue(ui.contains("val moves = remember { CatMotion.animates(WhoCat.animatorScale(context)) }"))
        assertTrue(ui.contains("if (moves) {"))
        assertTrue(ui.contains("contentDescription = null"))
        listOf("\"head\"", "\"ear-left\"", "\"ear-right\"", "\"eyes\"", "\"tail\"").forEach { assertTrue(it, ui.contains("name = $it")) }
    }

    private fun repoFile(rel: String): File =
        listOf("../../$rel", "../$rel").map(::File).first { it.isFile }
}
