package com.domovoi.app.net

import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import kotlin.concurrent.thread

/**
 * Security's delta on the identity branch (items 4, 6, 8, 9, 12-18): the
 * identity read inside the lock, a re-read without a change, counters that
 * start from a per-process number, and the wiring the rest needs.
 */
class IdentityDeltaTest {
    private val server = "http://192.168.1.20:6369"

    private fun key(person: Long?) =
        PersonScope.Key.of(server, "android-1a2b", "household-token", false, "device-key", person, false, false)

    // ── 8. The identity is read inside the lock that compares it ────────

    @Test fun aReadThatLosesTheRaceNeverLandsLast() {
        // Writer A reads the OLD state, then is held up; writer B writes the
        // new state and updates. With the read inside the lock, A's read
        // happens either wholly before B's (and B lands last) or after it
        // (and A reads the new state): the scope ends on the newest state.
        val scope = PersonScope(key(7L))
        val state = java.util.concurrent.atomic.AtomicReference(key(7L))
        val aInside = CountDownLatch(1)
        val bTried = CountDownLatch(1)
        val a = thread {
            scope.update {
                aInside.countDown()
                // B tries to update while A holds the lock with its read.
                bTried.await(2, TimeUnit.SECONDS)
                state.get()
            }
        }
        aInside.await(2, TimeUnit.SECONDS)
        val b = thread {
            state.set(key(null))
            bTried.countDown()
            scope.update { state.get() }
        }
        a.join(5_000)
        b.join(5_000)
        assertEquals("the newest state is the one kept", null, scope.key.personId)
    }

    @Test fun manyWritersEndOnTheLastState() {
        val scope = PersonScope(key(0L))
        var latest = 0L
        val lock = Any()
        val threads = (1..8).map { t ->
            thread {
                repeat(200) { i ->
                    synchronized(lock) { latest = (t * 1000 + i).toLong() }
                    scope.update { key(synchronized(lock) { latest }) }
                }
            }
        }
        threads.forEach { it.join(10_000) }
        scope.update { key(synchronized(lock) { latest }) }
        assertEquals(latest, scope.key.personId)
    }

    // ── 9. A re-read without a change ───────────────────────────────────

    @Test fun invalidateMovesTheGenerationAndRunsTheClearsWithTheKeyUnchanged() {
        val scope = PersonScope(key(7L))
        val seen = mutableListOf<Pair<Long?, Long?>>()
        val pending = mutableListOf<suspend () -> Unit>()
        val refresh = PersonRefresh(scope, launch = { pending += it }) {}
        scope.onChange { old, new -> seen += old.personId to new.personId; refresh.onIdentityChange(old, new) }
        val ticket = scope.ticket()
        val observed = scope.observed
        val person = scope.personObserved
        scope.invalidate()
        assertFalse("a read on its way is dropped", scope.isCurrent(ticket))
        assertEquals(observed + 1, scope.observed)
        assertEquals("Settings is not rebuilt", person, scope.personObserved)
        assertEquals(listOf<Pair<Long?, Long?>>(7L to 7L), seen)
        assertEquals("no blocking screen", null, refresh.line.value)
        assertTrue(pending.isEmpty())
        assertEquals(7L, scope.key.personId)
    }

    @Test fun theRegistrationIsRetriedAFewTimes() = runBlocking {
        var tries = 0
        assertTrue(withRetries(listOf(1L, 1L, 1L)) { ++tries == 3 })
        assertEquals(3, tries)
        tries = 0
        assertFalse(withRetries(listOf(1L, 1L)) { tries++; error("offline") })
        assertEquals(3, tries)
        assertEquals(3, OWNER_ASK_RETRY_MS.size)
    }

    // ── 13. Counters from a per-process number ──────────────────────────

    @Test fun bothCountersStartFromThisProcesssNumber() {
        val a = PersonScope(key(7L))
        val b = PersonScope(key(8L))
        assertNotEquals(0L, a.generation.value)
        assertEquals(PersonScope.PROCESS_START, a.generation.value)
        assertEquals(PersonScope.PROCESS_START, a.personObserved)
        assertEquals(PersonScope.PROCESS_START, a.observed)
        assertEquals(a.generation.value, b.generation.value)
        assertTrue("room to count up", PersonScope.PROCESS_START in 1 until Long.MAX_VALUE / 2)
    }

    // ── 14. The words for a read dropped by a change ────────────────────

    @Test fun aDroppedReadSaysTheSignInChanged() {
        assertEquals("This phone's sign-in changed. Reading again.", failureText("load", IdentityChangedException()))
        assertEquals("load failed (offline?)", failureText("load", java.io.IOException("x")))
    }

    // ── Wiring (Prefs and the screens need Android) ─────────────────────

    private fun repoFile(rel: String): File =
        listOf("../../$rel", "../$rel").map(::File).first { it.isFile }

    private fun src(rel: String) = repoFile("android/app/src/main/java/com/domovoi/app/$rel").readText()

    private fun bodyOf(text: String, signature: String): String {
        val start = text.indexOf(signature)
        assertTrue("$signature not found", start >= 0)
        return text.substring(start).substringBefore("\n    }\n")
    }

    @Test fun startFreshLeavesTheOldDevicesAwayKeysOwnerAndClaimKeyBehind() {
        val start = bodyOf(src("data/Prefs.kt"), "override fun startOverAt(")
        val away = start.indexOf("forgetAway(clean)")
        val owner = start.indexOf("rememberDeviceOwner(clean, null, null)")
        val id = start.indexOf("newDeviceId()")
        assertTrue("item 4", away in 0 until id && owner in 0 until id)
        // Once only (the away and app-lows stacks each added one; Main's
        // merge note): the one before the new id.
        assertEquals(away, start.lastIndexOf("forgetAway(clean)"))
    }

    @Test fun anEnrolmentWithoutATokenIsRefusedAndTheWipesRemoveTheRecordFirst() {
        val prefs = src("data/Prefs.kt")
        val remember = bodyOf(prefs, "override fun rememberAwayEnrolment(")
        assertTrue("item 6", remember.contains("if (e != null && ServerCredentials.tokenFor(deviceTokens, clean) == null) return false"))
        // Item 18: the record goes before the link stops.
        assertTrue(remember.indexOf("awayRecords = next") < remember.indexOf("AwayLinks.stopAll()"))
        val forget = bodyOf(prefs, "fun forgetAway(")
        assertTrue(forget.indexOf("awayRecords = awayRecords - clean") < forget.indexOf("AwayLinks.stopAll()"))
        // Item 8: both callers read inside the lock.
        assertFalse(prefs.contains("personScope.update(identityNow())"))
        assertEquals(2, Regex("""personScope\.update \{ identityNow\(\) \}""").findAll(prefs).count())
    }

    @Test fun personFilesGoAtStartAndADownloadAfterAChangeIsDropped() {
        val app = src("AppContainer.kt")
        val init = app.substringAfter("    init {").substringBefore("player.bookPositions = bookPositions")
        assertTrue("item 12", init.contains("PersonFiles.clear(appContext.cacheDir)"))
        assertTrue("item 17", app.contains("withTimeoutOrNull(DISK_CLEAR_WAIT_MS) { diskClear?.join() }"))
        val docs = src("ui/screens/chat/ChatDocsApi.kt").substringAfter("internal suspend fun serverDocumentFile(")
            .substringBefore("\n}\n")
        assertTrue(docs.contains("val ticket = app.prefs.personScope.ticket()"))
        assertTrue(docs.contains("if (!app.prefs.personScope.isCurrent(ticket)) {\n                tmp.delete()"))
        assertTrue(docs.contains("out.delete()"))
        val drafts = bodyOf(src("ui/screens/chat/ServerDrafts.kt"), "override suspend fun file(")
        assertTrue(drafts.contains("if (!app.prefs.personScope.isCurrent(ticket)) throw com.domovoi.app.net.IdentityChangedException()"))
    }

    @Test fun thePersonDetailIsReadAgainAsAnotherIdentity() {
        val detail = src("ui/screens/people/PeopleModels.kt").substringAfter("internal fun rememberPersonDetail(")
            .substringBefore("    return PersonDetailData(")
        assertTrue("item 14", detail.contains("val who = app.prefs.personScope.observed"))
        assertTrue(detail.contains("LaunchedEffect(personId, tick, who)"))
        assertFalse(detail.contains("remember(personId) {"))
    }

    @Test fun theStateSocketIgnoresEveryCallbackButTheLatestSockets() {
        val bus = src("net/StateBus.kt")
        val connect = bodyOf(bus, "private fun connect(")
        assertTrue("item 15: the old socket is cancelled first", connect.indexOf("ws?.cancel()") in 0 until connect.indexOf("ws = api.http.newWebSocket("))
        assertEquals("every callback checks it is the latest socket", 4, Regex("""if \(gen != socketGen\) return""").findAll(connect).count())
    }

    @Test fun writesGoOnlyToTheServerTheyWereMeantFor() {
        val reg = src("net/DeviceRegistry.kt")
        assertTrue("item 16: the claim waits for a registration", reg.contains("): DeviceOwner? = registering.withLock {"))
        assertTrue(reg.substringAfter("suspend fun renameDevice(").substringBefore("\n}\n").contains("onlyTo = server"))
        val place = src("ui/screens/chat/ServerChatPlace.kt")
        // As an admin while signed in (CH-08, ChatAsAdmin.kt), still only to that server.
        assertTrue(place.contains("chatCall(app, \"DELETE\", \"/api/chat/threads/\${row.id}\", onlyTo = server)"))
        assertEquals(2, Regex("""\}, onlyTo = server\)""").findAll(place).count())
        val panel = src("ui/screens/settings/ConnectionPanel.kt")
        assertTrue("the parting DELETE goes to the server it was pressed for",
            panel.contains("forgetTokenHere(context.applicationContext, app, pairedWith)"))
    }
}
