package com.domovoi.app.net

import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/**
 * Claim approval, 1.5.1 (the server's `GET /api/claim-requests/waiting` and
 * `GET /api/devices/{id}/claim-requests`; the dashboard's claim_approval.jsx
 * and SidebarFooter): the asker's slower poll, the admin phone's one
 * notification per `latest_at`, the hint and its "dismiss", whose phone
 * this is, and taking a days-old ask up again after a start.
 */
class ClaimWaitingTest {
    private val server = "http://192.168.1.20:6369"
    private val rid = "cr_" + "3f9a".repeat(6)

    // ── The asker's poll ─────────────────────────────────────────────────

    @Test fun thePollSlowsDownAfterTwoMinutesAndAgainAfterThirty() {
        assertEquals(3_000L, askPollDelayMs(0))
        assertEquals(3_000L, askPollDelayMs(2 * 60_000L - 1))
        assertEquals(30_000L, askPollDelayMs(2 * 60_000L))
        assertEquals(30_000L, askPollDelayMs(30 * 60_000L - 1))
        assertEquals(60_000L, askPollDelayMs(30 * 60_000L))
        assertEquals("days later, still once a minute", 60_000L, askPollDelayMs(5L * 24 * 3600 * 1000))
    }

    /** The house, scripted ([reads] answer in turn; [own] is the list). */
    private class FakeApi : ClaimAskApi {
        val asks = ArrayDeque<() -> JsonObject>()
        val reads = ArrayDeque<() -> JsonObject>()
        var own: () -> List<JsonObject> = { emptyList() }
        var listed = 0
        val readIds = mutableListOf<String>()
        override suspend fun ask(server: String, body: JsonObject, pendingKey: String?) = asks.removeFirst()()
        override suspend fun read(server: String, requestId: String, pendingKey: String?): JsonObject {
            readIds += requestId
            return reads.removeFirst()()
        }
        override suspend fun cancel(server: String, requestId: String, pendingKey: String?) {}
        override suspend fun listOwn(server: String): List<JsonObject> { listed++; return own() }
    }

    private class FakeHooks : ClaimAskHooks {
        val collected = mutableListOf<JsonObject>()
        override suspend fun collected(state: AskState, answer: JsonObject) { collected += answer }
        override suspend fun holdPendingKey(server: String, key: String, requestId: String) = true
        override fun pendingKey(server: String): Pair<String, String>? = null
        override suspend fun promotePendingKey(server: String) {}
        override fun dropPendingKey(server: String) {}
    }

    private fun newPerson(status: String, created: String = "2026-12-01T10:00:00Z", id: String = rid) = buildJsonObject {
        put("id", id); put("kind", "new_person"); put("status", status); put("collected", false)
        put("proposed_name", "Robin"); put("match_code", "4821"); put("created_at", created)
        put("expires_at", "2026-12-08T10:00:00Z")
    }

    @Test fun theLoopWaitsByTheAsksAgeAndReadsOnlyOnScreen() = runBlocking {
        val t0 = java.time.Instant.parse("2026-12-01T10:00:00Z").toEpochMilli()
        var clock = t0
        var onScreen = true
        val waits = mutableListOf<Long>()
        var loop: (suspend () -> Unit)? = null
        val api = FakeApi()
        val asker = ClaimAsker(
            api, FakeHooks(), launch = { loop = it },
            wait = { ms -> waits += ms; clock += ms; if (waits.size >= 4) asker0!!.clear() },
            now = { clock }, onScreen = { onScreen },
        )
        asker0 = asker
        api.asks += { newPerson("pending") }
        val s = (asker.askNewPerson(server, "Robin") as AskOutcome.Started).state
        assertEquals(t0, s.startedAtMs)
        assertEquals("Welcome, Robin! Waiting for an admin to say yes.", askLine(s))
        // Off screen: the loop wakes but reads nothing (the tick reads).
        onScreen = false
        loop!!.invoke()
        assertEquals(listOf(3_000L, 3_000L, 3_000L, 3_000L), waits)
        assertTrue(api.readIds.isEmpty())
        // An ask made 40 minutes ago is read once a minute.
        clock = t0 + 40 * 60_000L
        assertEquals(60_000L, asker.nextPollMs(t0))
        clock = t0 + 10 * 60_000L
        assertEquals(30_000L, asker.nextPollMs(t0))
        // pollIfWaiting reads only a waiting ask.
        assertNull(asker.pollIfWaiting())
        assertTrue(api.readIds.isEmpty())
    }

    private var asker0: ClaimAsker? = null

    @Test fun noDeadlineAndNoFiveMinuteTimerForSomeoneNew() {
        val main = repoFile("android/app/src/main/java/com/domovoi/app")
        val who = File(main, "ui/screens/home/WhoIsUsingCard.kt").readText()
        val ui = File(main, "ui/screens/people/ClaimApprovalUi.kt").readText()
        for (src in listOf(who, ui)) {
            assertFalse(src.contains("expires_at"))
            assertFalse(src.contains("5 minutes"))
            assertFalse(src.contains("fmtRemaining"))
        }
        val s = AskState(server, AskKind.NewPerson, rid, null, "", name = "Robin")
        assertEquals("Welcome, Robin! Waiting for an admin to say yes.", askLine(s))
    }

    // ── Taking a days-old ask up again ───────────────────────────────────

    @Test fun afterAStartADaysOldAskIsTakenUpAndAYesMeanwhileCollected() = runBlocking {
        val api = FakeApi(); val hooks = FakeHooks()
        var started = 0
        val asker = ClaimAsker(api, hooks, launch = { started++ })
        // Approved while the phone was off: the read by id collects it.
        api.own = { listOf(newPerson("approved", created = "2026-11-28T09:00:00Z")) }
        api.reads += {
            JsonObject(newPerson("approved") + mapOf("collected" to JsonPrimitive(true), "claim_key" to JsonPrimitive("ck-once"),
                "device" to buildJsonObject { put("owner_person_id", 9) }))
        }
        val done = asker.resumeOwn(server)!!
        assertEquals(listOf(rid), api.readIds)
        assertEquals(AskStatus.Approved, done.status)
        assertEquals("This phone is Robin’s now.", askLine(done))
        assertEquals(1, hooks.collected.size)
        assertEquals(0, started)
        // Something here already: the list isn't asked.
        val listed = api.listed
        asker.resumeOwn(server)
        assertEquals(listed, api.listed)
        asker.clear()

        // Still waiting: taken up, its line back, the loop started.
        api.own = { listOf(newPerson("pending")) }
        api.reads += { newPerson("pending") }
        val waiting = asker.resumeOwn(server)!!
        assertEquals(AskStatus.Pending, waiting.status)
        assertEquals("Robin", waiting.name)
        assertEquals(1, started)
        assertEquals(java.time.Instant.parse("2026-12-01T10:00:00Z").toEpochMilli(), waiting.startedAtMs)
        asker.clear()

        // Nothing open, an unknown kind or a junk id, or no answer: nothing.
        api.own = { emptyList() }
        assertNull(asker.resumeOwn(server))
        api.own = { listOf(JsonObject(newPerson("pending") + ("kind" to JsonPrimitive("device_key"))), newPerson("pending", id = "nope")) }
        assertNull(asker.resumeOwn(server))
        api.own = { throw java.io.IOException("offline") }
        assertNull(asker.resumeOwn(server))
        assertNull(asker.state.value)
        // The newest first: the first claim or new_person row.
        val older = "cr_" + "a".repeat(24)
        api.own = {
            listOf(
                buildJsonObject { put("id", rid); put("kind", "claim"); put("person_id", 7); put("status", "pending"); put("match_code", "1234") },
                newPerson("pending", id = older),
            )
        }
        api.reads += { buildJsonObject { put("id", rid); put("kind", "claim"); put("status", "pending") } }
        val claim = asker.resumeOwn(server)!!
        assertEquals(AskKind.Claim, claim.kind)
        assertEquals(7L, claim.personId)
    }

    @Test fun theListIsAskedAfterEachRegistrationWithTheDeviceKey() {
        val main = repoFile("android/app/src/main/java/com/domovoi/app")
        val reg = File(main, "net/DeviceRegistry.kt").readText()
        assertTrue(reg.contains("app.resumeOwnAsk(app.prefs.serverUrl.value)"))
        val container = File(main, "AppContainer.kt").readText()
        assertTrue(container.contains("if (server.isBlank() || !prefs.holdsDeviceKey(server) || claimAsk.state.value != null) return"))
        assertTrue(DeviceKeyRoutes.carries("/api/devices/android-1a2b/claim-requests"))
    }

    // ── How many wait for an admin ───────────────────────────────────────

    @Test fun theCountIsReadAsSentAndSaysNoName() {
        assertEquals(AdminWaiting(2, "2026-12-02T21:42:00Z"),
            adminWaiting(DomovoiJson.parseToJsonElement("""{"admin_waiting":2,"latest_at":"2026-12-02T21:42:00Z"}""")))
        assertEquals(AdminWaiting(0, null), adminWaiting(DomovoiJson.parseToJsonElement("""{"admin_waiting":0,"latest_at":null}""")))
        assertNull(adminWaiting(DomovoiJson.parseToJsonElement("""{"latest_at":null}""")))
        assertNull(adminWaiting(DomovoiJson.parseToJsonElement("[]")))
        assertEquals("Someone is waiting for an admin to say yes.", adminWaitingText(1))
        assertEquals("3 asks are waiting for an admin to say yes.", adminWaitingText(3))
        assertEquals("Sign in as admin to see who.", ADMIN_WAITING_DETAIL)
        assertEquals("Someone is waiting for an admin to say yes.", ADMIN_WAITING_NOTICE)
    }

    @Test fun theHintShowsUntilDismissedForThatLatestAt() {
        val w = AdminWaiting(1, "2026-12-02T21:42:00Z")
        assertTrue(adminWaitingHintShown(w, liveAdmin = false, shared = false, dismissedAt = null))
        assertFalse("a live admin sees the cards instead", adminWaitingHintShown(w, liveAdmin = true, shared = false, dismissedAt = null))
        assertFalse("a shared screen never holds admin", adminWaitingHintShown(w, liveAdmin = false, shared = true, dismissedAt = null))
        assertFalse(adminWaitingHintShown(AdminWaiting(0, null), false, false, null))
        assertFalse(adminWaitingHintShown(null, false, false, null))
        assertFalse(adminWaitingHintShown(w, false, false, dismissedAt = "2026-12-02T21:42:00Z"))
        assertTrue("a new ask shows it again", adminWaitingHintShown(AdminWaiting(2, "2026-12-02T22:00:00Z"), false, false, "2026-12-02T21:42:00Z"))
    }

    @Test fun anAdminPhoneSignedInHereOrHoldsTheGrantAndIsNoSharedScreen() {
        assertTrue(isAdminPhone(signedInHere = true, grantHeld = false, shared = false, roomMode = false))
        assertTrue(isAdminPhone(signedInHere = false, grantHeld = true, shared = false, roomMode = false))
        assertFalse(isAdminPhone(signedInHere = false, grantHeld = false, shared = false, roomMode = false))
        assertFalse(isAdminPhone(signedInHere = true, grantHeld = true, shared = true, roomMode = false))
        assertFalse(isAdminPhone(signedInHere = true, grantHeld = true, shared = false, roomMode = true))
    }

    private class MemBook : ClaimWaitingBook {
        val notified = mutableMapOf<String, String>()
        val dismissed = mutableMapOf<String, String>()
        override fun claimNotifiedAt(server: String) = notified[server]
        override fun setClaimNotifiedAt(server: String, latestAt: String?) { if (latestAt == null) notified -= server else notified[server] = latestAt }
        override fun claimHintDismissedAt(server: String) = dismissed[server]
        override fun setClaimHintDismissedAt(server: String, latestAt: String?) { if (latestAt == null) dismissed -= server else dismissed[server] = latestAt }
    }

    private class Shade : ClaimNoticeSink {
        var on = true
        val posts = mutableListOf<String>()
        var withdrawn = 0
        override fun canPost() = on
        override fun post(server: String) { posts += server }
        override fun withdraw(server: String) { withdrawn++ }
    }

    @Test fun oneNotificationPerLatestAtEvenAcrossRestarts() = runBlocking {
        val book = MemBook(); val shade = Shade()
        var answer: AdminWaiting? = AdminWaiting(1, "2026-12-02T21:42:00Z")
        var admin = true
        fun engine() = ClaimWaitingEngine({ answer }, book, shade, { admin }, { server })
        val e = engine()
        assertTrue(e.refresh())
        assertEquals(1, shade.posts.size)
        assertEquals("2026-12-02T21:42:00Z", book.notified["192.168.1.20:6369"] ?: book.notified.values.single())
        // The same latest_at again (a frame, the minute's read, the tick): no second post.
        e.refresh(); e.refresh()
        assertEquals(1, shade.posts.size)
        // The app restarts: the book remembers, so nothing posts.
        engine().refresh()
        assertEquals(1, shade.posts.size)
        // A newer ask: one more.
        answer = AdminWaiting(2, "2026-12-02T22:05:00Z")
        e.refresh()
        assertEquals(2, shade.posts.size)
        // The newest was answered: an older latest_at never posts again.
        answer = AdminWaiting(1, "2026-12-02T21:42:00Z")
        e.refresh()
        assertEquals(2, shade.posts.size)
        // Nothing waits: taken back.
        val before = shade.withdrawn
        answer = AdminWaiting(0, null)
        e.refresh()
        assertEquals(before + 1, shade.withdrawn)
        assertFalse(e.someWait())
        // Notifications off: nothing posts and nothing is remembered...
        answer = AdminWaiting(1, "2026-12-03T08:00:00Z")
        shade.on = false
        e.refresh()
        assertEquals(2, shade.posts.size)
        // ...so it posts when they're back on.
        shade.on = true
        e.refresh()
        assertEquals(3, shade.posts.size)
        // Not an admin phone (signed out, a shared screen): never posts, takes back.
        answer = AdminWaiting(1, "2026-12-03T09:00:00Z")
        admin = false
        val w = shade.withdrawn
        e.refresh()
        assertEquals(3, shade.posts.size)
        assertEquals(w + 1, shade.withdrawn)
        // A read that failed changes nothing.
        answer = null
        assertFalse(e.refresh())
        assertEquals(AdminWaiting(1, "2026-12-03T09:00:00Z"), e.state.value?.waiting)
        val days = engine()
        assertEquals(null, days.state.value)
    }

    @Test fun aPhoneThatComesOnlineDaysLaterNotifiesOnceForAnOldAsk() = runBlocking {
        val book = MemBook(); val shade = Shade()
        val e = ClaimWaitingEngine({ AdminWaiting(1, "2026-11-25T10:00:00Z") }, book, shade, { true }, { server })
        repeat(5) { e.refresh() }
        assertEquals(1, shade.posts.size)
    }

    @Test fun dismissingTheHintRemembersItsLatestAt() = runBlocking {
        val book = MemBook(); val shade = Shade()
        val e = ClaimWaitingEngine({ AdminWaiting(1, "2026-12-02T21:42:00Z") }, book, shade, { false }, { server })
        e.refresh()
        val here = e.state.value!!.server
        assertNull(book.dismissed[here])
        e.dismissHint()
        assertEquals("2026-12-02T21:42:00Z", book.dismissed[here])
        assertFalse(adminWaitingHintShown(e.state.value!!.waiting, false, false, book.claimHintDismissedAt(here)))
        assertTrue("not an admin phone: nothing posted", shade.posts.isEmpty())
    }

    @Test fun aServerSwitchDropsTheOldCount() = runBlocking {
        var url = server
        val e = ClaimWaitingEngine({ AdminWaiting(1, "2026-12-02T21:42:00Z") }, MemBook(), Shade(), { false }, { url })
        e.refresh()
        assertTrue(e.someWait())
        url = "http://192.168.1.30:6369"
        e.serverChanged()
        assertNull(e.state.value)
        url = ""
        assertFalse(e.refresh())
    }

    // ── The admin's cards ────────────────────────────────────────────────

    @Test fun anAdminSeesEveryWaitingAskAndAnswersAsAdmin() {
        val other = "cr_" + "b".repeat(24)
        val adminList = DomovoiJson.parseToJsonElement(
            """{"requests":[
                {"id":"$rid","kind":"claim","person_id":7,"person_name":"Sam","asker_device_id":"web-1","asker_name":"Laptop","asker_kind":"browser","expires_at":"2999-01-01T00:00:00Z","match_code":"1111"},
                {"id":"$other","kind":"new_person","person_id":null,"person_name":null,"proposed_name":"Robin","asker_device_id":"android-9","asker_name":"Pixel","asker_kind":"Android phone","expires_at":"2999-01-01T00:00:00Z","match_code":"4821"}
            ],"blocks":[]}""",
        )
        val admin = adminApprovalRequests(adminList)
        assertTrue(admin.all { it.viaAdmin })
        val robin = admin.single { it.id == other }
        assertEquals("A new phone says it belongs to someone new: Robin. Add them?", approvalCardText(robin, ""))
        val sam = admin.single { it.id == rid }
        assertEquals("A browser wants to be Sam’s too: Laptop (browser). Is it yours?", approvalCardText(sam, sam.personName))
        // This person's own card wins over the admin's copy of it.
        val mine = admin.filter { it.id == rid }.map { it.copy(viaAdmin = false) }
        val merged = mergeApprovals(mine, admin)
        assertEquals(listOf(rid, other), merged.map { it.id })
        assertFalse(merged.first().viaAdmin)
        assertTrue(merged.last().viaAdmin)
        val ui = repoFile("android/app/src/main/java/com/domovoi/app/ui/screens/people/ClaimApprovalUi.kt").readText()
        assertTrue(ui.contains("} else if (q.viaAdmin) {"))
        assertTrue(ui.contains("\"/api/admin/claim-requests\""))
    }

    // ── Whose phone this is ──────────────────────────────────────────────

    @Test fun theFooterSaysWhoseItIsWithTheAdminStateUnder() {
        assertEquals(WhoFooter("Sam", "admin", false, false), whoFooter("Sam", false, AdminHere.Admin, true))
        assertEquals(WhoFooter("Sam", "admin (view only)", false, false), whoFooter("Sam", false, AdminHere.Kept, true))
        assertEquals(WhoFooter("Sam", "not signed in as admin", offerSignIn = true, offerWhoIsUsing = false),
            whoFooter("Sam", false, AdminHere.SignedOut, true))
        // A shared screen: so said, and never "sign in" (it never holds admin).
        assertEquals(WhoFooter("Shared screen", "not signed in as admin", false, false), whoFooter(null, true, AdminHere.SignedOut, true))
        assertEquals(WhoFooter("Shared screen", "admin", false, false), whoFooter("Sam", true, AdminHere.Admin, true))
        // Nobody's: today's words, and "who's using this?" where Home's card can show.
        assertEquals(WhoFooter("Not signed in", null, false, true), whoFooter(null, false, AdminHere.SignedOut, true))
        assertEquals(WhoFooter("Admin", null, false, true), whoFooter("  ", false, AdminHere.Admin, true))
        assertEquals(WhoFooter("Admin (view only)", null, false, false), whoFooter(null, false, AdminHere.Kept, false))
        assertEquals("who’s using this?", WHO_FOOTER_ASK)
    }

    @Test fun theAdminStateIsTheActiveServers() {
        val s = "http://192.168.1.20:6369"
        assertEquals(AdminHere.Admin, adminHere(AdminSession.State.SignedIn(s, null), "$s/"))
        assertEquals(AdminHere.SignedOut, adminHere(AdminSession.State.SignedIn("http://192.168.1.30:6369", null), s))
        assertEquals(AdminHere.Kept, adminHere(AdminSession.State.Kept(s, 1L), s))
        assertEquals(AdminHere.SignedOut, adminHere(AdminSession.State.SignedOut, s))
    }

    private fun repoFile(rel: String): File {
        var dir: File? = File("").absoluteFile
        while (dir != null && !File(dir, "android/app").isDirectory) dir = dir.parentFile
        return File(dir ?: File(""), rel)
    }
}
