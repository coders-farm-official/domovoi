package com.domovoi.app.away

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File

/**
 * The saved copy of the away chat list: kept from a successful away read
 * only, sealed (no chat text in the files), bound to its house and
 * enrolment, bounded, expiring, and wiped with every trigger the unsent
 * outbox has (and when the enrolment ends).
 */
class AwayChatCopyTest {
    @get:Rule val tmp = TemporaryFolder()

    private val house = "http://a:6369"
    private var clock = 1_000_000_000_000L
    private val logs = mutableListOf<String>()
    private val tags = mutableMapOf("http://a:6369" to "enrol-1")
    private val dir: File by lazy { File(tmp.root, "away-chats") }
    private val sealer = SoftwareBoundSealer()
    private fun copy() = AwayChatCopy(dir, sealer, { tags[it] }, { clock }, { logs += it }, background = { it() })

    private fun thread(id: Long, title: String = "shopping", snippet: String = "buy oat milk") = Json.parseToJsonElement(
        """{"id":$id,"title":"$title","updated_at":"2026-12-27T10:00:00Z","message_count":2,"last_snippet":"$snippet"}""",
    ) as JsonObject

    private fun message(id: Long, text: String) = Json.parseToJsonElement(
        """{"id":$id,"role":"user","content":"$text","created_at":"2026-12-27T10:00:00Z"}""",
    ) as JsonObject

    private fun everyByte() = dir.listFiles().orEmpty().joinToString("") { String(it.readBytes(), Charsets.ISO_8859_1) }

    @Test fun aSuccessfulListReadSavesACopyThatSurvivesARestart() {
        assertTrue(copy().saveList(house, listOf(thread(7), thread(8, "chores"))))
        val again = copy().read("http://a:6369/")!!
        assertEquals(listOf(7L, 8L), again.threads.map { (it["id"] as kotlinx.serialization.json.JsonPrimitive).content.toLong() })
        assertEquals(clock, again.savedAt)
    }

    @Test fun nothingIsKeptWhileChatFromAwayIsNotSetUp() {
        tags.clear()
        assertFalse(copy().saveList(house, listOf(thread(7))))
        assertFalse(dir.exists() && dir.listFiles().orEmpty().isNotEmpty())
        assertNull(copy().read(house))
    }

    @Test fun anOpenedChatKeepsItsNewestThirtyMessagesOnly() {
        val c = copy()
        c.saveList(house, listOf(thread(7)))
        assertTrue(c.saveHistory(house, 7, (1L..45L).map { message(it, "m$it") }))
        val saved = c.read(house)!!.messagesOf(7)!!.second
        assertEquals(AwayChatCopy.MAX_MESSAGES_PER_CHAT, saved.size)
        assertEquals("m16", (saved.first()["content"] as kotlinx.serialization.json.JsonPrimitive).content)
        assertEquals("m45", (saved.last()["content"] as kotlinx.serialization.json.JsonPrimitive).content)
    }

    @Test fun onlyTheMostRecentlyReadChatsKeepMessages() {
        val c = copy()
        c.saveList(house, (1L..30L).map { thread(it) })
        for (id in 1L..30L) {
            clock += 1000
            c.saveHistory(house, id, listOf(message(id, "hi")))
        }
        val snap = c.read(house)!!
        assertEquals(AwayChatCopy.MAX_CHATS_WITH_MESSAGES, snap.chatsWithMessages)
        assertNull(snap.messagesOf(1))
        assertNotNull(snap.messagesOf(30))
    }

    @Test fun messagesOfAChatNotInTheListAreNotKept() {
        val c = copy()
        c.saveList(house, listOf(thread(7)))
        assertFalse(c.saveHistory(house, 99, listOf(message(1, "x"))))
    }

    @Test fun theNextListReadReplacesTheCopy() {
        val c = copy()
        c.saveList(house, listOf(thread(7), thread(8)))
        c.saveHistory(house, 7, listOf(message(1, "old")))
        c.saveHistory(house, 8, listOf(message(2, "gone with the chat")))
        clock += 60_000
        c.saveList(house, listOf(thread(7, "renamed"), thread(9)))
        val snap = c.read(house)!!
        assertEquals(listOf("renamed", "shopping"), snap.threads.map { (it["title"] as kotlinx.serialization.json.JsonPrimitive).content })
        assertEquals(clock, snap.savedAt)
        // A chat still listed keeps its messages; one no longer listed is gone with them.
        assertEquals(1, snap.messagesOf(7)!!.second.size)
        assertNull(snap.messagesOf(8))
    }

    @Test fun theFilesHoldNoChatText() {
        val c = copy()
        c.saveList(house, listOf(thread(7, "secret title", "secret snippet")))
        c.saveHistory(house, 7, listOf(message(1, "secret message words")))
        val bytes = everyByte()
        assertTrue(dir.listFiles().orEmpty().isNotEmpty())
        for (s in listOf("secret", "oat milk", "message words", "content", "http://a")) assertFalse("$s is in the clear", bytes.contains(s))
        assertTrue("no text in the log", logs.none { it.contains("secret") })
        assertEquals("AwayChatSnapshot(…)", c.read(house).toString())
    }

    @Test fun aCopyOfAnotherHouseOrEnrolmentIsNeverShown() {
        copy().saveList(house, listOf(thread(7)))
        // Another enrolment (chat from away set up again): not shown, and deleted.
        tags[house] = "enrol-2"
        assertNull(copy().read(house))
        assertTrue(dir.listFiles().orEmpty().isEmpty())
        // Another house's has none.
        tags["http://b:6369"] = "enrol-b"
        assertNull(copy().read("http://b:6369"))
    }

    @Test fun theEnrolmentTagChangesWithTheKeysAndTheHouse() {
        val e = AwayEnrolment("tor", "noise", "abc.onion", 80, "pub", 1)
        assertEquals(AwayChatCopy.enrolmentTag(e, 1), AwayChatCopy.enrolmentTag(e.copy(state = "ready"), 1))
        assertTrue(AwayChatCopy.enrolmentTag(e, 1) != AwayChatCopy.enrolmentTag(e.copy(noisePrivate = "other"), 1))
        assertTrue(AwayChatCopy.enrolmentTag(e, 1) != AwayChatCopy.enrolmentTag(e.copy(houseNoisePub = "other"), 1))
        assertTrue(AwayChatCopy.enrolmentTag(e, 1) != AwayChatCopy.enrolmentTag(e, 2))
        assertTrue(AwayChatCopy.enrolmentTag(e, 1) != AwayChatCopy.enrolmentTag(e, null))
    }

    @Test fun forgettingTheHouseEmptiesIt() {
        val c = copy()
        c.saveList(house, listOf(thread(7)))
        c.saveHistory(house, 7, listOf(message(1, "x")))
        c.forget("http://a:6369/")
        assertNull(c.read(house))
        assertTrue(dir.listFiles().orEmpty().isEmpty())
    }

    @Test fun everyTriggerThatWipesTheOutboxWipesTheCopy() {
        val c = copy()
        val listener: (String) -> Unit = c::forget
        AwayLinks.onHouseGone(listener)
        AwayLinks.onEnrolmentEnded(listener)
        try {
            for (trigger in listOf<(String) -> Unit>(AwayLinks::houseGone, AwayLinks::enrolmentEnded)) {
                c.saveList(house, listOf(thread(7)))
                assertNotNull(c.read(house))
                trigger(house)
                assertNull(c.read(house))
                assertTrue(dir.listFiles().orEmpty().isEmpty())
            }
        } finally {
            AwayLinks.offHouseGone(listener)
            AwayLinks.offEnrolmentEnded(listener)
        }
    }

    @Test fun aReadThatWasInFlightAcrossAWipeIsNotSavedAfterIt() {
        val c = copy()
        val seen = c.wipes(house)
        c.forget(house)
        assertFalse(c.saveList(house, listOf(thread(7)), seen))
        assertNull(c.read(house))
        c.saveList(house, listOf(thread(7)))
        val seenHistory = c.wipes(house)
        c.forget(house)
        c.saveList(house, listOf(thread(7)))
        assertFalse(c.saveHistory(house, 7, listOf(message(1, "x")), seenHistory))
    }

    @Test fun theCopyExpiresWithTheOutbox() {
        val c = copy()
        c.saveList(house, listOf(thread(7)))
        clock += AwayChatCopy.KEEP_MS - 1
        assertNotNull(c.read(house))
        clock += 1
        assertNull(c.read(house))
        assertTrue(dir.listFiles().orEmpty().isEmpty())
    }

    @Test fun purgeDropsWhatLostItsEnrolment() {
        copy().saveList(house, listOf(thread(7)))
        tags.clear()
        copy().purge(listOf(house))
        assertTrue(dir.listFiles().orEmpty().isEmpty())
    }

    @Test fun aBlobThatCannotBeOpenedStartsEmptyAndIsDeleted() {
        copy().saveList(house, listOf(thread(7)))
        dir.listFiles()!!.single().writeBytes(ByteArray(64) { 1 })
        assertNull(copy().read(house))
        assertTrue(dir.listFiles().orEmpty().isEmpty())
    }

    // ---- the person binding, through the real tag and followPerson ----

    private val enrol = AwayEnrolment("tor", "noise", "abc.onion", 80, "pub", 1)
    private fun key(person: Long?, server: String = house) =
        com.domovoi.app.net.PersonScope.Key.of(server, "dev", "tok", false, "k", person, false, false)

    /** A copy whose tag is the app's: the enrolment and the scope's current person. */
    private fun realCopy(scope: com.domovoi.app.net.PersonScope, deleter: (File) -> Boolean = File::delete) =
        AwayChatCopy(
            dir, sealer, { AwayChatCopy.enrolmentTag(enrol, scope.key.personId) }, { clock }, { logs += it },
            background = { it() }, deleter = deleter,
        ).also { it.followPerson(scope) }

    @Test fun anotherPersonSigningInOrOutWipesTheCopy() {
        val scope = com.domovoi.app.net.PersonScope(key(1))
        val c = realCopy(scope)
        for (next in listOf<Long?>(2L, null, 3L)) {
            c.saveList(house, listOf(thread(7)))
            assertNotNull(c.read(house))
            assertTrue(scope.update(key(next)))
            assertNull("copy survived a change to $next", c.read(house))
            assertTrue(dir.listFiles().orEmpty().isEmpty())
        }
        c.saveList(house, listOf(thread(7)))
        assertFalse(scope.update(key(3)))
        assertNotNull(c.read(house))
    }

    @Test fun aSwitchToAnotherHouseDoesNotWipeTheCopyOfThisOne() {
        val scope = com.domovoi.app.net.PersonScope(key(1))
        val c = realCopy(scope)
        c.saveList(house, listOf(thread(7)))
        val before = c.wipes(house)
        assertTrue(scope.update(key(2, server = "http://b:6369")))
        assertEquals(before, c.wipes(house))
        assertEquals(0, c.wipes("http://b:6369"))
    }

    @Test fun personAThenBThenAAgainNeverBringsTheFirstCopyBack() {
        val scope = com.domovoi.app.net.PersonScope(key(1))
        val c = realCopy(scope)
        c.saveList(house, listOf(thread(7, "A's chat")))
        scope.update(key(2))
        scope.update(key(1))
        assertNull(c.read(house))
        assertTrue(dir.listFiles().orEmpty().isEmpty())
    }

    @Test fun personAThenBThenAAgainWithAFileThatWontDeleteStillShowsNothingUntilItIsGone() {
        val scope = com.domovoi.app.net.PersonScope(key(1))
        var canDelete = false
        val c = realCopy(scope, deleter = { f -> canDelete && f.delete() })
        c.saveList(house, listOf(thread(7, "A's chat")))
        scope.update(key(2))     // the wipe can't delete the file: it is stuck
        scope.update(key(1))     // back to A: the old file would open again
        assertNull("a stuck copy was shown", c.read(house))
        assertFalse(dir.listFiles().orEmpty().isEmpty())
        canDelete = true
        assertNull(c.read(house))
        assertTrue(dir.listFiles().orEmpty().isEmpty())
        assertTrue(c.saveList(house, listOf(thread(8))))
        assertNotNull(c.read(house))
    }

    @Test fun aReadForOnePersonIsNotOpenedForAnother() {
        var person: Long? = 1L
        val c = AwayChatCopy(dir, sealer, { AwayChatCopy.enrolmentTag(enrol, person) }, { clock }, { logs += it }, background = { it() })
        c.saveList(house, listOf(thread(7)))
        person = 2L
        assertNull(c.read(house))
        assertTrue(dir.listFiles().orEmpty().isEmpty())
    }

    // ---- the binding is in the cipher ----

    @Test fun aBlobOfAnotherTagFailsAtTheCipherBeforeAnyParsing() {
        val c = copy()
        c.saveList(house, listOf(thread(7)))
        val blob = dir.listFiles()!!.single().readBytes()
        assertTrue(sealer.open(blob, "$house|enrol-1".toByteArray()).isNotEmpty())
        var failed = false
        try { sealer.open(blob, "$house|enrol-2".toByteArray()) } catch (e: javax.crypto.AEADBadTagException) { failed = true }
        assertTrue(failed)
    }

    // ---- future times, transient failures, caps, wipes in flight ----

    @Test fun aTimeInTheFutureNeverCountsAsFresh() {
        val c = copy()
        c.saveList(house, listOf(thread(7)))
        c.saveHistory(house, 7, listOf(message(1, "x")))
        // The clock was wrong when it was saved: it now reads earlier than that.
        clock -= 3 * 24 * 60 * 60 * 1000L
        assertNull(c.read(house))
        assertTrue(dir.listFiles().orEmpty().isEmpty())
    }

    @Test fun aChatReadInTheFutureIsLeftOutOfTheSnapshot() {
        val c = copy()
        c.saveList(house, listOf(thread(7)))
        clock += 60 * 60 * 1000L
        c.saveHistory(house, 7, listOf(message(1, "x")))   // saved at +1h
        clock -= 60 * 60 * 1000L
        val snap = c.read(house)!!
        assertNull(snap.messagesOf(7))
    }

    @Test fun aKeystoreThatDoesNotAnswerKeepsTheFileAndShowsNothingThisTime() {
        val c = copy()
        c.saveList(house, listOf(thread(7)))
        sealer.broken = true
        assertNull(c.read(house))
        assertFalse(c.saveList(house, listOf(thread(9))))
        dir.listFiles()!!.forEach { it.setLastModified(clock) }   // the test clock is not the file system's
        c.purge(listOf(house))
        assertEquals(1, dir.listFiles().orEmpty().size)
        assertTrue("no words in the log", logs.none { it.contains("oat") })
        sealer.broken = false
        assertEquals(7L, (c.read(house)!!.threads.single()["id"] as kotlinx.serialization.json.JsonPrimitive).content.toLong())
    }

    @Test fun aLongMessageIsClippedToEightThousandCharactersEndingInAnEllipsis() {
        val c = copy()
        c.saveList(house, listOf(thread(7)))
        c.saveHistory(house, 7, listOf(message(1, "a".repeat(20_000))))
        val text = (c.read(house)!!.messagesOf(7)!!.second.single()["content"] as kotlinx.serialization.json.JsonPrimitive).content
        assertEquals(AwayChatCopy.MAX_MESSAGE_CHARS, text.length)
        assertTrue(text.endsWith("…"))
    }

    @Test fun oneChatAloneStaysWithinTheTotalCapByDroppingItsOldestMessages() {
        val c = copy()
        c.saveList(house, listOf(thread(7)))
        // 30 messages of 8,000 characters would be 240k: add many chats' worth to the one.
        val big = (1L..30L).map { message(it, "m$it" + "b".repeat(7_990)) }
        assertTrue(c.saveHistory(house, 7, big))
        val kept = c.read(house)!!.messagesOf(7)!!.second
        assertEquals(30, kept.size)   // 240k is under the 600k cap
        // Rows count too: a list whose rows are huge leaves room for fewer messages.
        val fat = (1L..200L).map { thread(it, "t$it", "s".repeat(2_500)) }
        c.saveList(house, fat)
        assertTrue(c.saveHistory(house, 1, big))
        val total = c.read(house)!!.let { snap ->
            snap.threads.sumOf { it.toString().length } + snap.messagesOf(1)!!.second.sumOf { it.toString().length }
        }
        assertTrue("total $total over the cap", total <= AwayChatCopy.MAX_TOTAL_CHARS)
        assertTrue(c.read(house)!!.messagesOf(1)!!.second.size in 1..29)
        assertEquals("m30", (c.read(house)!!.messagesOf(1)!!.second.last()["content"] as kotlinx.serialization.json.JsonPrimitive).content.take(3))
    }

    @Test fun aHistoryReadInFlightAcrossAWipeIsNotSaved() {
        val c = copy()
        c.saveList(house, listOf(thread(7)))
        val seen = c.wipes(house)
        c.forget(house)
        c.saveList(house, listOf(thread(7)))
        assertFalse(c.saveHistory(house, 7, listOf(message(1, "late")), seen))
        assertNull(c.read(house)!!.messagesOf(7))
        // A save that began after the wipe is kept.
        assertTrue(c.saveHistory(house, 7, listOf(message(1, "fresh")), c.wipes(house)))
    }

    @Test(timeout = 20_000) fun aWipeDoesNotWaitForAReadHoldingTheLock() {
        val lockHeld = java.util.concurrent.CountDownLatch(1)
        val release = java.util.concurrent.CountDownLatch(1)
        val ran = java.util.concurrent.CountDownLatch(1)
        val c = AwayChatCopy(dir, sealer, { tags[it] }, { clock }, { logs += it }, background = { w -> Thread { w(); ran.countDown() }.start() })
        c.saveList(house, listOf(thread(7)))
        Thread { synchronized(c) { lockHeld.countDown(); release.await() } }.start()
        lockHeld.await()
        c.forget(house)                       // returns at once, though the lock is taken
        assertEquals(1, c.wipes(house))
        release.countDown()
        ran.await()
        assertNull(c.read(house))
        assertTrue(dir.listFiles().orEmpty().isEmpty())
    }

    @Test fun aSaveRightAfterAWipeIsNotDeletedByTheWipesLateDelete() {
        val queued = mutableListOf<() -> Unit>()
        val c = AwayChatCopy(dir, sealer, { tags[it] }, { clock }, { logs += it }, background = { queued += it })
        c.saveList(house, listOf(thread(7)))
        c.forget(house)
        assertTrue(c.saveList(house, listOf(thread(8)), c.wipes(house)))
        queued.forEach { it() }
        assertEquals(8L, (c.read(house)!!.threads.single()["id"] as kotlinx.serialization.json.JsonPrimitive).content.toLong())
    }

    @Test fun aWipeWhoseBackgroundPassIsLostStillLeavesNothingToOpen() {
        val dropped = AwayChatCopy(dir, sealer, { tags[it] }, { clock }, { logs += it }, background = { /* the app was killed */ })
        dropped.saveList(house, listOf(thread(7)))
        dropped.forget(house)
        // A new process: the same enrolment and person.
        assertNull(copy().read(house))
        assertTrue(dir.listFiles().orEmpty().isEmpty())
    }

    @Test fun aWipeLandingWhileTheCopyIsBeingOpenedStopsTheSave() {
        val c = copy()
        c.saveList(house, listOf(thread(7)))
        c.saveHistory(house, 7, listOf(message(1, "x")))
        val seen = c.wipes(house)
        sealer.onOpen = { c.forget(house); sealer.onOpen = null }
        assertFalse(c.saveHistory(house, 7, listOf(message(2, "late")), seen))
        assertNull(c.read(house))
        c.saveList(house, listOf(thread(7)))
        val seenList = c.wipes(house)
        sealer.onOpen = { c.forget(house); sealer.onOpen = null }
        assertFalse(c.saveList(house, listOf(thread(8)), seenList))
        assertNull(c.read(house))
    }

    @Test fun aLittleClockSkewIsToleratedButAWildlyFutureTimeIsNot() {
        val c = copy()
        c.saveList(house, listOf(thread(7)))
        clock -= 4 * 60 * 1000L
        assertNotNull(c.read(house))
        clock -= 2 * 60 * 1000L          // 6 minutes back: past the skew
        assertNull(c.read(house))
    }

    @Test fun purgeTreatsAFutureFileTimeAsStale() {
        copy().saveList(house, listOf(thread(7)))
        dir.listFiles()!!.single().setLastModified(clock + 3 * 24 * 60 * 60 * 1000L)
        copy().purge()
        assertTrue(dir.listFiles().orEmpty().isEmpty())
    }

    @Test fun anEmptyBindIsTheOldFormatAndABindIsPartOfTheCipher() {
        val aad = "domovoi-away-chats-v1".toByteArray()
        val s = SoftwareBoundSealer(aad)
        // The format the sealer had before binds: the constant AAD alone.
        val old = javax.crypto.Cipher.getInstance("AES/GCM/NoPadding").run {
            init(javax.crypto.Cipher.ENCRYPT_MODE, s.key)
            updateAAD(aad)
            iv + doFinal("plain".toByteArray())
        }
        assertEquals("plain", String(s.open(old, ByteArray(0))))
        assertEquals("plain", String(s.open(old)))
        var failed = false
        try { s.open(old, "bind".toByteArray()) } catch (e: javax.crypto.AEADBadTagException) { failed = true }
        assertTrue(failed)
        val bound = s.seal("plain".toByteArray(), "bind".toByteArray())
        failed = false
        try { s.open(bound, ByteArray(0)) } catch (e: javax.crypto.AEADBadTagException) { failed = true }
        assertTrue(failed)
    }

    @Test fun aWipeLandingWhileTheCopyIsBeingWrittenLeavesNothingBehind() {
        val c = copy()
        c.saveList(house, listOf(thread(7)))
        var seen = c.wipes(house)
        // The wipe lands after the last check, before the new file is renamed into place.
        sealer.onSeal = { c.forget(house); sealer.onSeal = null }
        assertFalse(c.saveHistory(house, 7, listOf(message(1, "late")), seen))
        assertNull(c.read(house))
        assertTrue(dir.listFiles().orEmpty().isEmpty())
        seen = c.wipes(house)
        sealer.onSeal = { c.forget(house); sealer.onSeal = null }
        assertFalse(c.saveList(house, listOf(thread(8)), seen))
        assertNull(c.read(house))
        assertTrue(dir.listFiles().orEmpty().isEmpty())
    }

    @Test fun aSavedTimeAheadOfTheClockReadsAsNowNotAsInTheFuture() {
        val c = copy()
        c.saveList(house, listOf(thread(7)))
        val saved = clock
        clock -= 4 * 60 * 1000L     // within the skew
        assertEquals(clock, c.read(house)!!.savedAt)
        assertTrue(c.read(house)!!.savedAt < saved)
    }

    // ---- whose chats the list says they are (person_id) ----

    private fun page(person: String?, vararg ids: Long, next: String? = null) = Json.parseToJsonElement(
        """{"threads":[${ids.joinToString(",") { thread(it).toString() }}],"next":${if (next == null) "null" else "\"$next\""}""" +
            (if (person == null) "" else ""","person_id":$person""") + "}",
    ) as JsonObject

    private fun fetched(person: AwayListPerson, vararg ids: Long) = AwayChatList(ids.map { thread(it) }, person)

    private fun personCopy(bound: Long?) =
        AwayChatCopy(dir, sealer, { tags[it] }, { clock }, { logs += it }, background = { it() }, person = { bound })

    @Test fun aListForTheSamePersonIsKeptAndReplacesTheOldOne() {
        val c = personCopy(5)
        assertTrue(c.saveListRead(house, fetched(AwayListPerson.Person(5), 7, 8)))
        assertTrue(c.saveListRead(house, fetched(AwayListPerson.Person(5), 9)))
        assertEquals(1, c.read(house)!!.threads.size)   // replaced, not merged
    }

    @Test fun aListForAnotherPersonWipesTheCopyBeforeSavingAnything() {
        val c = personCopy(5)
        c.saveList(house, listOf(thread(7)))
        c.saveHistory(house, 7, listOf(message(1, "mine")))
        assertFalse(c.saveListRead(house, fetched(AwayListPerson.Person(6), 9)))
        assertNull(c.read(house))
        assertTrue(dir.listFiles().orEmpty().isEmpty())
    }

    @Test fun aNullPersonWhileOneIsBoundIsAChange() {
        val c = personCopy(5)
        c.saveList(house, listOf(thread(7)))
        assertFalse(c.saveListRead(house, fetched(AwayListPerson.Nobody, 7)))
        assertNull(c.read(house))
    }

    @Test fun aPersonWhileNobodyIsBoundIsAChangeToo() {
        val c = personCopy(null)
        c.saveList(house, listOf(thread(7)))
        assertFalse(c.saveListRead(house, fetched(AwayListPerson.Person(5), 7)))
        assertNull(c.read(house))
        // Nobody and nobody agree.
        assertTrue(c.saveListRead(house, fetched(AwayListPerson.Nobody, 7)))
        assertNotNull(c.read(house))
    }

    @Test fun anOlderHouseThatSaysNothingChangesNothing() {
        val c = personCopy(5)
        c.saveList(house, listOf(thread(7)))
        assertTrue(c.saveListRead(house, fetched(AwayListPerson.Absent, 7, 8)))
        assertEquals(2, c.read(house)!!.threads.size)
    }

    @Test fun pagesThatDoNotAgreeCountAsAChangeAndKeepNothing() {
        // The field on one page only, or two different people: the read can't be trusted to be one person's.
        val onePageOnly = AwayListPerson.merge(AwayListPerson.of(page("5", 1, next = "c")), AwayListPerson.of(page(null, 2)))
        val twoPeople = AwayListPerson.merge(AwayListPerson.of(page("5", 1, next = "c")), AwayListPerson.of(page("6", 2)))
        assertEquals(AwayListPerson.Mixed, onePageOnly)
        assertEquals(AwayListPerson.Mixed, twoPeople)
        val c = personCopy(5)
        c.saveList(house, listOf(thread(7)))
        assertFalse(c.saveListRead(house, fetched(onePageOnly, 7)))
        assertNull(c.read(house))
    }

    @Test fun thePersonIsReadFromThePage() {
        assertEquals(AwayListPerson.Absent, AwayListPerson.of(page(null, 1)))
        assertEquals(AwayListPerson.Nobody, AwayListPerson.of(page("null", 1)))
        assertEquals(AwayListPerson.Person(12), AwayListPerson.of(page("12", 1)))
        assertEquals(AwayListPerson.Mixed, AwayListPerson.of(page("\"x\"", 1)))
        assertEquals(AwayListPerson.Person(5), AwayListPerson.merge(AwayListPerson.Person(5), AwayListPerson.Person(5)))
        assertEquals(AwayListPerson.Absent, AwayListPerson.merge(AwayListPerson.Absent, AwayListPerson.Absent))
    }

    @Test fun everyWipeBumpsTheTick() {
        val c = copy()
        assertEquals(0, c.wipeTicks.value)
        c.forget(house)
        assertEquals(1, c.wipeTicks.value)
        val listener: (String) -> Unit = c::forget
        AwayLinks.onEnrolmentEnded(listener)
        try {
            AwayLinks.enrolmentEnded(house)
            assertTrue(c.wipeTicks.value >= 2)
        } finally {
            AwayLinks.offEnrolmentEnded(listener)
        }
    }

    @Test fun aPersonMismatchAsksWhoseThePhoneIsOncePerDisagreement() {
        val asked = mutableListOf<String>()
        var bound: Long? = 5L
        val c = AwayChatCopy(dir, sealer, { tags[it] }, { clock }, { logs += it }, background = { it() },
            person = { bound }, onPersonMismatch = { asked += it })
        c.saveList(house, listOf(thread(7)))
        assertFalse(c.saveListRead(house, fetched(AwayListPerson.Person(6), 7)))
        assertFalse(c.saveListRead(house, fetched(AwayListPerson.Person(6), 7)))   // still disagreeing: not asked again
        assertEquals(1, asked.size)
        // Corrected: matches, saves, and a later disagreement asks again.
        bound = 6L
        assertTrue(c.saveListRead(house, fetched(AwayListPerson.Person(6), 7)))
        bound = 5L
        assertFalse(c.saveListRead(house, fetched(AwayListPerson.Person(6), 7)))
        assertEquals(2, asked.size)
        // Pages that disagree, an older house and a match never ask.
        assertFalse(c.saveListRead(house, fetched(AwayListPerson.Mixed, 7)))
        assertEquals(2, asked.size)
    }

    @Test fun thePagesOfOneReadAreJoinedWithTheirPerson() {
        val one = AwayListPages().apply { add(page("5", 1, 2, next = "c")); add(page("5", 3)) }.result()
        assertEquals(3, one.threads.size)
        assertEquals(AwayListPerson.Person(5), one.person)
        val partial = AwayListPages().apply { add(page("5", 1, next = "c")); add(page(null, 2)) }.result()
        assertEquals(AwayListPerson.Mixed, partial.person)
        assertEquals(AwayListPerson.Absent, AwayListPages().apply { add(page(null, 1)) }.result().person)
        assertEquals(AwayListPerson.Nobody, AwayListPages().apply { add(page("null", 1, next = "c")); add(page("null", 2)) }.result().person)
    }

    @Test fun oneHousesAskDoesNotSilenceAnothers() {
        val asked = mutableListOf<String>()
        val other = "http://b:6369"
        tags[other] = "enrol-b"
        val c = AwayChatCopy(dir, sealer, { tags[it] }, { clock }, { logs += it }, background = { it() },
            person = { 5L }, onPersonMismatch = { asked += it })
        c.saveListRead(house, fetched(AwayListPerson.Person(6), 7))
        c.saveListRead(other, fetched(AwayListPerson.Person(6), 7))   // the same pair, another house
        c.saveListRead(house, fetched(AwayListPerson.Person(6), 7))   // not again
        assertEquals(listOf(house, other), asked)
    }

    // ---- whose chat the history says it is (person_id) ----

    private fun historyPage(person: String?, id: Long, more: Boolean = false) = Json.parseToJsonElement(
        """{"thread":{"id":7},"messages":[${message(id, "m$id")}],"more":$more""" +
            (if (person == null) "" else ""","person_id":$person""") + "}",
    ) as JsonObject

    @Test fun theHistoryPersonIsReadFromThePageAndMergedAcrossPages() {
        assertEquals(AwayListPerson.Absent, AwayListPerson.of(historyPage(null, 1)))
        assertEquals(AwayListPerson.Nobody, AwayListPerson.of(historyPage("null", 1)))
        assertEquals(AwayListPerson.Person(9), AwayListPerson.of(historyPage("9", 1)))
        fun joined(vararg p: String?) = AwayHistoryPages().apply { p.forEachIndexed { i, x -> add(historyPage(x, 10L - i, more = i < p.size - 1)) } }
        assertEquals(AwayListPerson.Person(5), joined("5", "5").person())
        assertEquals(listOf(9L, 10L), joined("5", "5").messages().map { (it["id"] as kotlinx.serialization.json.JsonPrimitive).content.toLong() })
        assertEquals(AwayListPerson.Mixed, joined("5", null).person())
        assertEquals(AwayListPerson.Mixed, joined(null, "5").person())
        assertEquals(AwayListPerson.Mixed, joined("5", "6").person())
        assertEquals(AwayListPerson.Mixed, joined("null", "5").person())
        assertEquals(AwayListPerson.Nobody, joined("null", "null").person())
        assertEquals(AwayListPerson.Absent, joined(null, null).person())
    }

    @Test fun aHistoryForAnotherPersonWipesAndSavesNothing() {
        val c = personCopy(5)
        c.saveList(house, listOf(thread(7)))
        assertTrue(c.saveHistoryRead(house, 7, listOf(message(1, "mine")), AwayListPerson.Person(5)))
        assertFalse(c.saveHistoryRead(house, 7, listOf(message(2, "theirs")), AwayListPerson.Person(6)))
        assertNull(c.read(house))
        assertTrue(dir.listFiles().orEmpty().isEmpty())
        assertEquals(1, c.wipeTicks.value)
    }

    @Test fun aNullHistoryPersonWhileOneIsBoundWipes() {
        val c = personCopy(5)
        c.saveList(house, listOf(thread(7)))
        assertFalse(c.saveHistoryRead(house, 7, listOf(message(1, "x")), AwayListPerson.Nobody))
        assertNull(c.read(house))
    }

    @Test fun pagesOfAHistoryThatDisagreeWipeAndSaveNothing() {
        val c = personCopy(5)
        c.saveList(house, listOf(thread(7)))
        assertFalse(c.saveHistoryRead(house, 7, listOf(message(1, "x")), AwayListPerson.Mixed))
        assertNull(c.read(house))
    }

    @Test fun anOlderHousesHistoryChangesNothing() {
        val c = personCopy(5)
        c.saveList(house, listOf(thread(7)))
        assertTrue(c.saveHistoryRead(house, 7, listOf(message(1, "kept")), AwayListPerson.Absent))
        assertEquals(1, c.read(house)!!.messagesOf(7)!!.second.size)
        assertEquals(0, c.wipeTicks.value)
        assertTrue(c.checkHistoryPerson(house, AwayListPerson.Absent))
    }

    @Test fun anOlderPageNamingAnotherPersonWipesTheCopy() {
        val c = personCopy(5)
        c.saveList(house, listOf(thread(7)))
        assertFalse(c.checkHistoryPerson(house, AwayListPerson.Person(6)))
        assertNull(c.read(house))
        assertEquals(1, c.wipeTicks.value)
    }
}
