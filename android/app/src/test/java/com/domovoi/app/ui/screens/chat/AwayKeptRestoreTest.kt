package com.domovoi.app.ui.screens.chat

import com.domovoi.app.away.AwayKeptStore
import com.domovoi.app.away.AwayText
import com.domovoi.app.away.KeptMessage
import com.domovoi.app.data.TokenVault
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.yield
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.w3c.dom.Element
import java.io.File
import javax.xml.parsers.DocumentBuilderFactory

/**
 * After a restart the kept messages are shown "Not sent" and nothing sends
 * them but a tap, once, with the client id they were first given; and what
 * wipes and what protects them is wired in.
 */
class AwayKeptRestoreTest {
    @get:Rule val tmp = TemporaryFolder()

    /** Not a cipher: the store's own tests cover sealing. */
    private object Plain : TokenVault.Sealer {
        override fun seal(plain: ByteArray) = plain
        override fun open(sealed: ByteArray) = sealed
    }

    private var clock = System.currentTimeMillis()
    private fun store() = AwayKeptStore(File(tmp.root, "o"), Plain, { "id-$it" }, { clock })

    private fun message(id: String, text: String = "note $id", written: Long? = null) =
        KeptMessage("http://a", id, text, clock, chatId = 7L, writtenAt = written)

    private suspend fun settle(done: () -> Boolean) {
        repeat(5_000) { if (done()) return; yield() }
        error("did not settle")
    }

    @Test(timeout = 30_000) fun restoredAfterARestartNothingIsSentUntilATapAndThenOnceWithTheSameId() = runBlocking {
        store().keep(message("id-1"))
        store().keep(message("id-2", written = clock))
        // A new process: empty shelf, the files only.
        val entries = mutableListOf<AwayEntry>()
        awayRestore(AwayUnsentShelf(), "http://a", 7L, entries, store())
        assertEquals(listOf("id-1", "id-2"), entries.map { it.clientId })
        assertTrue(entries.none { it.sending })
        assertEquals(AwayText.NOT_SENT, awayNotSentHeadline(entries[0], clock))
        assertEquals(AwayText.MAY_HAVE_BEEN_SENT, awayNotSentHeadline(entries[1], clock))
        assertEquals(entries, awaySendable(entries))

        val requests = mutableListOf<String>()
        val outbox = AwayOutbox<AwayEntry>(
            this,
            attempt = { e -> requests.add(e.clientId!!); AwayAttempt.Reached },
            gaveUp = { },
            pause = { awaitCancellation() },
        )
        assertFalse(outbox.retryNow())
        repeat(300) { yield() }
        assertTrue("nothing sends by itself: $requests", requests.isEmpty())

        entries[0].sending = true
        entries[0].failed = null
        outbox.enqueue(entries[0])
        settle { requests.size == 1 }
        repeat(300) { yield() }
        assertEquals(listOf("id-1"), requests)
        outbox.close()
    }

    @Test fun anotherHouseOrChatGetsNothingAndWhatIsShelvedIsNotShownTwice() {
        store().keep(message("id-1"))
        val other = mutableListOf<AwayEntry>()
        awayRestore(AwayUnsentShelf(), "http://b", 7L, other, store())
        awayRestore(AwayUnsentShelf(), "http://a", 8L, other, store())
        assertTrue(other.isEmpty())

        val shelf = AwayUnsentShelf<AwayEntry>()
        val shelved = AwayEntry(LiveMessage("user", "note"), clientId = "id-1", text = "note").also {
            it.failed = ""
            it.identity = "id-http://a"
        }
        shelf.park("http://a", 7L, listOf(shelved))
        val entries = mutableListOf<AwayEntry>()
        awayRestore(shelf, "http://a", 7L, entries, store())
        assertEquals(listOf(shelved), entries)
    }

    @Test fun aMessageThatMayBeThereBeyondTheHousesMemorySaysSo() {
        val e = awayKeptEntry(message("id-1", written = clock), null)
        assertEquals(AwayText.MAY_HAVE_BEEN_SENT, awayNotSentHeadline(e, clock + AwayKeptStore.DEDUP_SAFE_MS))
        assertEquals(AWAY_MAY_BE_THERE, awayNotSentHeadline(e, clock + AwayKeptStore.DEDUP_SAFE_MS + 1))
    }

    @Test fun sendAllLeavesOutWhatMayAlreadyBeThere() {
        val fresh = awayKeptEntry(message("id-1"), null)
        val old = awayKeptEntry(message("id-2", written = clock), null)
        assertEquals(listOf(fresh, old), awaySendable(listOf(fresh, old), clock))
        assertEquals(listOf(fresh), awaySendable(listOf(fresh, old), clock + AwayKeptStore.DEDUP_SAFE_MS + 1))
    }

    @Test fun whatWaitsForANewChatIsMarkedSoItDoesNotFollowAnotherMessageIntoOne() {
        store().keep(message("id-1").copy(chatId = null))
        val entries = mutableListOf<AwayEntry>()
        awayRestore(AwayUnsentShelf(), "http://a", null, entries, store())
        assertTrue(entries.single().forNewChat)
    }

    @Test fun whatWasParkedForAnotherIdentityIsNotShown() {
        val shelf = AwayUnsentShelf<AwayEntry>()
        val old = AwayEntry(LiveMessage("user", "note"), clientId = "1", text = "note").also { it.identity = "the-old-one" }
        shelf.park("http://a", 7L, listOf(old))
        val entries = mutableListOf<AwayEntry>()
        awayRestore(shelf, "http://a", 7L, entries, store())
        assertTrue(entries.isEmpty())
    }

    @Test fun nothingIsParkedAfterAWipeSinceTheConversationOpened() {
        val shelf = AwayUnsentShelf<AwayEntry>()
        val seen = shelf.wipes("http://a")
        shelf.forget("http://a")
        shelf.park("http://a", 7L, listOf(AwayEntry(LiveMessage("user", "x"), clientId = "1", text = "x")), seen)
        assertTrue(shelf.take("http://a", 7L).isEmpty())
    }

    @Test fun olderNewChatMessagesLeaveWhenAnotherMessageMakesTheChat() {
        store().keep(message("old").copy(chatId = null))
        val entries = mutableListOf<AwayEntry>()
        awayRestore(AwayUnsentShelf(), "http://a", null, entries, store())
        val typed = AwayEntry(LiveMessage("user", "weather?"), clientId = "new", text = "weather?")
        entries.add(typed)
        assertTrue("never sent into an existing chat", awaySendable(entries, clock, inChat = true).isEmpty())
        assertEquals(1, awaySendable(entries, clock).size)

        val shelf = AwayUnsentShelf<AwayEntry>()
        assertTrue(awayParkForNewChat(shelf, "http://a", entries))
        assertEquals(listOf(typed), entries)
        assertEquals(listOf("old"), shelf.take("http://a", null).map { it.clientId })
        assertFalse(awayParkForNewChat(shelf, "http://a", entries))
    }

    @Test fun olderOnesGoAboveTheMessageAlreadySent() {
        store().keep(message("old").copy(chatId = null))
        val first = AwayEntry(LiveMessage("user", "now"), clientId = "new", text = "now")
        val entries = mutableListOf(first)
        awayRestoreKept(entries, null, awayReadKept(store(), "http://a", null), above = first)
        assertEquals(listOf("old", "new"), entries.map { it.clientId })
    }

    @Test fun aWipedConversationGoesBackToTheListAndSaysWhatItCouldNotSave() {
        val place = main("java/com/domovoi/app/ui/screens/chat/AwayChatPlace.kt").readText().replace("\r\n", "\n")
        // The counts are read before anything is restored.
        assertTrue(place.indexOf("val wipesAtOpen") in 0 until place.indexOf("awayRestoreShelved("))
        assertTrue(place.contains("LaunchedEffect(wipeTick, pinsNow) { if (stale()) frame.onBack() }"))
        assertTrue(place.contains("toast(AWAY_NOT_SAVED_NOT_SENT)"))
        assertTrue(place.contains("keep(message, jpeg, wipesAtOpen)"))
        assertTrue(place.contains("toast(AWAY_DELETE_NOT_SAVED)"))
        val app = main("java/com/domovoi/app/AppContainer.kt").readText()
        assertTrue(app.contains("identity = { prefs.pinForServer(it)?.fingerprint }"))
        assertTrue(app.contains("background = true"))
    }

    @Test fun aLostPictureIsSaidAndAPictureAloneHasNothingToSend() {
        val words = awayKeptEntry(message("id-1").copy(pictureDropped = true), null)
        assertEquals(AWAY_PICTURE_NOT_KEPT, words.failed)
        assertTrue(words.retryable)
        val alone = awayKeptEntry(message("id-2", text = "").copy(pictureDropped = true), null)
        assertEquals(AWAY_PICTURE_LOST, alone.failed)
        assertFalse(alone.retryable)
        assertTrue(awaySendable(listOf(alone)).isEmpty())
    }

    @Test fun theListSaysWhatIsNotSentByChat() {
        val lines = unsentChats(
            listOf(
                KeptMessage("http://a", "2", "second", 20L, chatId = 7L, chatTitle = "shopping"),
                KeptMessage("http://a", "1", "first\nline", 10L),
                KeptMessage("http://a", "3", "third", 30L, chatId = 7L, chatTitle = "shopping"),
            ),
        )
        assertEquals(listOf(null, 7L), lines.map { it.chatId })
        assertEquals("first line", lines[0].preview)
        assertEquals("1 message not sent · new chat", unsentLine(lines[0]))
        assertEquals("2 messages not sent · shopping", unsentLine(lines[1]))
    }

    private fun main(path: String) =
        listOf(File("src/main/$path"), File("app/src/main/$path")).first { it.exists() }

    @Test fun everyBackupAndTransferLeavesThePrivateFilesOut() {
        fun excluded(file: String, section: String?): List<String> {
            val doc = DocumentBuilderFactory.newInstance().newDocumentBuilder().parse(main("res/xml/$file"))
            val root = if (section == null) doc.documentElement else doc.getElementsByTagName(section).item(0) as Element
            val nodes = root.getElementsByTagName("exclude")
            return (0 until nodes.length).map { (nodes.item(it) as Element).let { e -> e.getAttribute("domain") + ":" + e.getAttribute("path") } }
        }
        for (list in listOf(
            excluded("data_extraction_rules.xml", "cloud-backup"),
            excluded("data_extraction_rules.xml", "device-transfer"),
            excluded("backup_rules.xml", null),
        )) assertTrue(list.toString(), "file:." in list)
        assertTrue(main("AndroidManifest.xml").readText().contains("android:allowBackup=\"false\""))
    }

    @Test fun settingUpAgainAtHomeKeepsWhatWaitsAndOnlyARealWipeTellsTheStore() {
        val prefs = main("java/com/domovoi/app/data/Prefs.kt").readText()
        assertTrue(prefs.contains("writeAwayEnrolment(server, e, houseGone = e == null)"))
        assertTrue(prefs.contains("writeAwayEnrolment(server, null, houseGone = false)"))
        assertTrue(prefs.contains("if (houseGone) com.domovoi.app.away.AwayLinks.houseGone(clean)"))
    }

    @Test fun theStoreIsWiredToTheHouseGoingAndToNotMeAndOnlySealedUnderAKeystoreKey() {
        val app = main("java/com/domovoi/app/AppContainer.kt").readText()
        assertTrue(app.contains("AwayLinks.onHouseGone(awayKept::forget)"))
        assertTrue(app.contains("prefs.onOwnerLeft"))
        val prefs = main("java/com/domovoi/app/data/Prefs.kt").readText()
        assertTrue(prefs.contains("if (was != null && was.id != owner?.id) ownerLeft.forEach"))
        // No copy is kept after a wipe.
        val place = main("java/com/domovoi/app/ui/screens/chat/AwayChatPlace.kt").readText()
        assertTrue(place.contains("app.prefs.holdsAway(house) && app.awayKept.wipes(house) == wipesAtOpen"))
        assertTrue(app.contains("filesDir, com.domovoi.app.away.AwayKeptStore.DIR"))
        assertTrue(app.contains("KeystoreSealer(\n            com.domovoi.app.away.AwayKeptStore.KEY_ALIAS"))
        // The store never sends: it knows no client and no outbox.
        val store = main("java/com/domovoi/app/away/AwayKeptStore.kt").readText()
        assertFalse(store.contains("AwayClient") || store.contains("AwayOutbox") || store.contains("enqueue"))
    }
}
