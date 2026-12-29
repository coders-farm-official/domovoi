package com.domovoi.app.ui.screens.chat

import com.domovoi.app.away.AwayChatCopy
import com.domovoi.app.away.AwayKeptStore
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.yield
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import java.time.Instant

/** What Chat shows offline from the saved copy, and where a message written there goes. */
class AwaySavedChatsTest {
    @get:Rule val tmp = TemporaryFolder()

    private val sealer = com.domovoi.app.away.SoftwareBoundSealer()
    private val house = "http://a:6369"
    private fun copy() = AwayChatCopy(File(tmp.root, "chats"), sealer, { "tag" }, background = { it() })
    private fun obj(s: String) = Json.parseToJsonElement(s) as JsonObject

    private fun savedCopy(): AwayChatCopy = copy().also {
        it.saveList(house, listOf(obj("""{"id":7,"title":"shopping","updated_at":"2026-12-27T10:00:00Z","message_count":2,"last_snippet":"oat milk","can_write":true}""")))
        it.saveHistory(
            house, 7,
            listOf(
                obj("""{"id":1,"role":"user","content":"buy oat milk","created_at":"2026-12-27T10:00:00Z"}"""),
                obj("""{"id":2,"role":"assistant","content":"added","created_at":"2026-12-27T10:00:01Z","stats":{"lookup_card":{"state":"asking"}}}"""),
            ),
        )
    }

    @Test fun offlineTheListShowsTheSavedChatsUnderOnePlainLine() {
        val list = awaySavedList(savedCopy().read(house))!!
        assertEquals(listOf("shopping"), list.threads.map { it.title })
        assertEquals("7", awayRow(list.threads.single()).id)
        val line = awaySavedLine(Instant.now().minusSeconds(2 * 3600).toEpochMilli())
        assertEquals("Saved copy from 2h ago. New messages will show when you're back online.", line)
        // No copy: nothing to show, so no line.
        assertNull(awaySavedList(copy().also { /* nothing saved */ }.read("http://other:6369")))
    }

    @Test fun aSavedChatOpensReadOnlyWithItsSavedMessages() {
        val (_, entries) = awaySavedEntries(savedCopy().read(house), 7, "dev-1")!!
        assertEquals(listOf("buy oat milk", "added"), entries.map { it.m.content })
        assertTrue(entries.all { it.saved && it.failed == null && !it.sending && it.clientId == null })
        // A web-lookup card can't be answered without the house.
        assertNull(entries[1].m.stats?.lookup_card)
        assertNull(awaySavedEntries(savedCopy().read(house), 99, "dev-1"))
    }

    @Test(timeout = 30_000) fun aMessageWrittenOfflineIntoASavedChatWaitsInTheOutboxWithThatThreadAndIsNotSent() = runBlocking {
        val kept = AwayKeptStore(File(tmp.root, "outbox"), sealer, { "pin" })
        val row = awaySavedList(savedCopy().read(house))!!.threads.single()
        val entry = AwayEntry(LiveMessage("user", "and eggs"), clientId = "id-1", text = "and eggs")
        entry.sending = true

        val message = awayKeptFor(house, entry, row.id, row.title, System.currentTimeMillis())
        assertEquals(7L, message.chatId)
        assertTrue(kept.keep(message))

        // The house can't be reached: every try is Unreachable, nothing is ever taken.
        val tries = mutableListOf<String>()
        val outbox = AwayOutbox<AwayEntry>(this, attempt = { tries += it.clientId!!; AwayAttempt.Unreachable }, gaveUp = { }, pause = { awaitCancellation() })
        outbox.enqueue(entry)
        repeat(5_000) { if (tries.isEmpty()) yield() }
        repeat(300) { yield() }
        assertEquals(listOf("id-1"), tries)
        assertEquals(1, outbox.waiting.value)
        outbox.close()

        // Sealed on the phone for that thread; shown again as unsent, with Send now, never queued.
        val again = mutableListOf<AwayEntry>()
        awayRestoreKept(again, 7L, awayReadKept(kept, house, 7L))
        assertEquals(listOf("id-1"), again.map { it.clientId })
        assertTrue(again.single().failed != null && again.single().retryable)
        assertTrue(kept.forChat(house, null).isEmpty())
    }

    /** Cut the pause short, once the outbox is waiting in it. */
    private suspend fun wake(outbox: AwayOutbox<AwayEntry>): Boolean {
        var tries = 0
        while (tries++ < 5_000) {
            if (outbox.retryNow()) return true
            yield()
        }
        return false
    }

    private fun waitingEntry(id: String) = AwayEntry(LiveMessage("user", "and eggs"), clientId = id, text = "and eggs").also { it.sending = true }

    /** The documented behaviour: a message written offline keeps being tried for 5 minutes (and
     *  again when the connection returns), so it goes with no tap if the house is back in time. */
    @Test(timeout = 30_000) fun aMessageWrittenOfflineGoesByItselfIfTheHouseIsBackWithinTheWindow() = runBlocking {
        var clock = 0L
        val tries = mutableListOf<String>()
        var houseUp = false
        val outbox = AwayOutbox<AwayEntry>(
            this,
            attempt = { tries += it.clientId!!; if (houseUp) AwayAttempt.Reached else AwayAttempt.Unreachable },
            gaveUp = { error("gave up inside the window") },
            now = { clock }, pause = { awaitCancellation() },
        )
        outbox.enqueue(waitingEntry("id-1"))
        repeat(5_000) { if (tries.isEmpty()) yield() }
        assertEquals(listOf("id-1"), tries)
        // The connection returns 2 minutes later: the re-check cuts the pause short, no tap.
        clock += 120_000
        houseUp = true
        assertTrue(wake(outbox))
        repeat(5_000) { if (tries.size < 2) yield() }
        assertEquals(listOf("id-1", "id-1"), tries)
        outbox.close()
    }

    /** After the window the message waits as "Not sent": a reconnect no longer sends it; only Send now does. */
    @Test(timeout = 30_000) fun afterTheWindowAReconnectDoesNotSendItOnlyATapDoes() = runBlocking {
        var clock = 0L
        val tries = mutableListOf<String>()
        val gaveUp = mutableListOf<String>()
        val outbox = AwayOutbox<AwayEntry>(
            this,
            attempt = { tries += it.clientId!!; AwayAttempt.Unreachable },
            gaveUp = { gaveUp += it.clientId!! },
            now = { clock }, pause = { awaitCancellation() },
        )
        outbox.enqueue(waitingEntry("id-1"))
        repeat(5_000) { if (tries.isEmpty()) yield() }
        clock += AWAY_RETRY_WINDOW_SECONDS * 1000 + 1
        assertTrue(wake(outbox))
        repeat(5_000) { if (gaveUp.isEmpty()) yield() }
        assertEquals(listOf("id-1"), gaveUp)
        assertEquals(1, tries.size)
        // Later reconnects start nothing.
        assertFalse(outbox.retryNow())
        repeat(300) { yield() }
        assertEquals(1, tries.size)
        outbox.close()
    }

    @Test fun aWipeTakesTheSavedCopyOffTheScreenUnlessTheLiveAnswerIsThere() {
        // Showing the copy, a later wipe drops it.
        assertTrue(awayDropSavedOnWipe(savedShown = true, liveLoaded = false, baseline = 0, now = 1))
        // No wipe since: it stays.
        assertFalse(awayDropSavedOnWipe(true, false, 1, 1))
        // The house's live answer is already on screen: a wipe leaves it.
        assertFalse(awayDropSavedOnWipe(true, true, 0, 1))
        // The copy isn't what shows.
        assertFalse(awayDropSavedOnWipe(false, false, 0, 1))
    }

    @Test fun theListResetsOnATickWhileTheCopyShows() {
        val c = savedCopy()
        val shownAt = c.wipes(house)
        var threads = awaySavedList(c.read(house))!!.threads
        var savedAt: Long? = 1L
        var ticks = c.wipeTicks.value
        // away_off: the enrolment record stays, nothing reruns, but the wipe ticks.
        c.forget(house)
        assertTrue(c.wipeTicks.value != ticks)
        if (awayDropSavedOnWipe(savedAt != null, false, shownAt, c.wipes(house))) {
            threads = emptyList()
            savedAt = null
        }
        assertTrue(threads.isEmpty() && savedAt == null)
        assertNull(awaySavedList(c.read(house)))
    }

    @Test fun theListIsEmptiedAndNotLoadedAfterAWipeSoItIsNotTakenForNoChats() {
        val shown = AwayListShown(awaySavedList(savedCopy().read(house))!!.threads, 1L, loaded = true)
        val after = awayListOnWipe(shown, liveLoaded = false, baseline = 0, now = 1)
        assertTrue(after.threads.isEmpty())
        assertNull(after.savedAt)
        assertFalse(after.loaded)
        // The live list there, or no wipe: unchanged.
        assertEquals(shown, awayListOnWipe(shown, liveLoaded = true, baseline = 0, now = 1))
        assertEquals(shown, awayListOnWipe(shown, liveLoaded = false, baseline = 1, now = 1))
    }

    @Test fun aSavedChatIsNotSeededAfterAWipeSinceItOpened() {
        assertTrue(awayMaySeedSaved(liveHistory = false, stale = false, holdsAway = true, baseline = 2, now = 2))
        assertFalse(awayMaySeedSaved(false, false, true, baseline = 2, now = 3))
        assertFalse(awayMaySeedSaved(true, false, true, 2, 2))
        assertFalse(awayMaySeedSaved(false, true, true, 2, 2))
        assertFalse(awayMaySeedSaved(false, false, false, 2, 2))
        // A shared screen never shows a saved chat (the iPhone's sharedScreenNow() rule).
        assertFalse(awayMaySeedSaved(false, false, true, 2, 2, shared = true))
        assertTrue(awayMaySeedSaved(false, false, true, 2, 2, shared = false))
    }

    @Test fun aChatOpenedFromTheCopyGoesBackOnAWipeEvenWithNoSavedLinesShowing() {
        // The screen's call: savedShown = savedAt != null || openedFromCopy.
        assertTrue(awayDropSavedOnWipe(savedShown = false || true, liveLoaded = false, baseline = 0, now = 1))
        assertFalse(awayDropSavedOnWipe(savedShown = true, liveLoaded = true, baseline = 0, now = 1))
    }

    @Test fun theSavedListIsNeverShownOnASharedScreen() {
        assertTrue(awayMayShowSavedList(shared = false, live = false, holdsAway = true, baseline = 1, now = 1))
        assertFalse(awayMayShowSavedList(shared = true, live = false, holdsAway = true, baseline = 1, now = 1))
        assertFalse(awayMayShowSavedList(false, live = true, holdsAway = true, baseline = 1, now = 1))
        assertFalse(awayMayShowSavedList(false, false, holdsAway = false, baseline = 1, now = 1))
        assertFalse(awayMayShowSavedList(false, false, true, baseline = 1, now = 2))
    }

    /** Both ways in are closed on a shared screen: the Chat tab's away place needs !shared (AppShell),
     *  and the place list has no server place for a shared screen away. */
    @Test fun noRouteToAwayChatOnASharedScreen() {
        val f = com.domovoi.app.ui.screens.chat.PlaceFacts(
            away = true, serverChatOn = true, phoneEngine = true, phoneCapable = true, shared = true, awayChat = true,
        )
        assertFalse(ChatPlaceKind.Server in listedPlaces(f))
        assertFalse(ChatPlaceKind.Server in startablePlaces(f))
        // The shell's away Chat tab (AppShell: awayChat = offHome && !shared) is the other way in; a shared
        // screen has no Chat tab for it unless the phone engine alone makes one, with no server place.
        assertFalse(com.domovoi.app.ui.shell.Route.Chat in com.domovoi.app.ui.shell.localTabs(assistant = false, shared = true, awayChat = false))
    }

    @Test fun aListTurnedSharedDropsTheCopysRowsButNotALiveList() {
        val row = ThreadRow(id = 1, title = "t")
        val saved = AwayListShown(listOf(row), savedAt = 5L, loaded = true)
        assertEquals(AwayListShown(emptyList(), null, false), awayListWhenCopyNotAllowed(saved, liveLoaded = false))
        assertEquals(saved, awayListWhenCopyNotAllowed(saved, liveLoaded = true))
        val live = AwayListShown(listOf(row), savedAt = null, loaded = true)
        assertEquals(live, awayListWhenCopyNotAllowed(live, liveLoaded = false))
    }

    @Test fun anOpenChatTurnedSharedDropsOnlyTheCopysLines() {
        assertTrue(awayDropSavedChatOnShared(savedShown = true, shared = true, liveHistory = false))
        assertFalse(awayDropSavedChatOnShared(true, shared = false, liveHistory = false))
        assertFalse(awayDropSavedChatOnShared(true, shared = true, liveHistory = true))
        assertFalse(awayDropSavedChatOnShared(false, shared = true, liveHistory = false))
    }
}
