package com.domovoi.app.backup

import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import java.io.InputStream
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors

/** Security round 8 follow-ups: the upload offset loop (IOS-FIXES-4 on Android) and one migration at a time. */
class BackupRound8F2Test {
    @get:Rule val tmp = TemporaryFolder()

    private val camera = BackupFolder(FolderKind.CAMERA_KEY, "Camera", FolderKind.CAMERA)

    /** A house whose put answers from [answers] (then as the real fake does). */
    private class ScriptedHouse(val inner: FakeHouse, val answer: (call: Int, offset: Long, length: Long) -> Long?) : BackupHouse by inner {
        var calls = 0
        override suspend fun put(uploadId: String, offset: Long, length: Long, from: InputStream): Long {
            val n = calls++
            check(n < 50) { "the same chunk went out 50 times" }
            val a = answer(n, offset, length)
            if (a != null) { from.skip(0); return a }
            return inner.put(uploadId, offset, length, from)
        }
    }

    private fun run(house: BackupHouse, bytes: ByteArray): BackupReport = runBlocking {
        val source = FakeSource()
        source.put(camera.key, "IMG_1.jpg", bytes)
        val dir = tmp.newFolder()
        val copies = FakeCopies().also { it.tempsDir = dir }
        BackupEngine(house, source, BackupLedger(null), copies, CopyTemps(dir), sleep = { }).run(listOf(camera))
    }

    private fun skippedStalled(r: BackupReport) = r.skipped.any { it.code == "stalled" }

    @Test fun theSameOffsetAnsweredForeverStopsTheFile() {
        val inner = FakeHouse()
        val house = ScriptedHouse(inner) { _, offset, _ -> offset }   // never moves
        val r = run(house, jpeg("a".repeat(500)))
        assertTrue(skippedStalled(r))
        assertEquals("eight irregular answers, then stop", 8, house.calls)
        assertTrue(inner.files(camera.key).isEmpty())
    }

    @Test fun anOffsetBehindTheOneSentStopsTheFile() {
        val inner = FakeHouse()
        val house = ScriptedHouse(inner) { _, offset, _ -> (offset - 1).coerceAtLeast(0) }
        val r = run(house, jpeg("b".repeat(500)))
        assertTrue(skippedStalled(r))
        assertEquals(8, house.calls)
    }

    @Test fun aNormalUploadIsUntouched() {
        val inner = FakeHouse()
        val bytes = jpeg("c".repeat(3000))
        val r = run(ScriptedHouse(inner) { _, _, _ -> null }, bytes)
        assertEquals(Outcome.DONE, r.outcome)
        assertFalse(skippedStalled(r))
        assertArrayEquals(bytes, inner.files(camera.key)["IMG_1.jpg"])
    }

    @Test fun twoStallsThenHonestAnswersStillFinish() {
        val inner = FakeHouse()
        val bytes = jpeg("d".repeat(3000))
        // Calls 0 and 1 answer the offset sent (no progress, the real put is skipped); call 2 goes through.
        val house = ScriptedHouse(inner) { n, offset, _ -> if (n < 2) offset else null }
        val r = run(house, bytes)
        assertEquals(Outcome.DONE, r.outcome)
        assertFalse(skippedStalled(r))
        assertArrayEquals(bytes, inner.files(camera.key)["IMG_1.jpg"])
    }

    @Test fun aWrongOffsetAnswerThatNeverMovesAlsoStops() {
        val inner = FakeHouse()
        repeat(10) { inner.refuse("put", BackupRefused(409, "wrong_offset", "Go on from received.", received = 0)) }
        val r = run(inner, jpeg("e".repeat(500)))
        assertTrue(skippedStalled(r))
    }

    @Test fun theGuardCountsEveryIrregularAnswerAndNeverResets() {
        val g = OffsetGuard()
        repeat(3) { assertFalse(g.answered(0, 100, 0)) }        // stuck
        repeat(3) { assertFalse(g.answered(0, 100, 100)) }      // honest answers do not reset it
        assertFalse(g.answered(100, 100, 201))                  // one past what was sent
        assertFalse(g.resumed())                                // a resume is irregular too (5th)
        repeat(2) { assertFalse(g.answered(200, 100, 250)) }    // 6th, 7th
        assertTrue(g.answered(200, 100, 250))                   // 8th
    }

    @Test fun anAlternatingHouseIsStopped() {
        val inner = FakeHouse()
        // An earlier offset, then one byte past what was sent, again and again.
        val house = ScriptedHouse(inner) { n, offset, length -> if (n % 2 == 0) (offset - 1).coerceAtLeast(0) else offset + length + 1 }
        val r = run(house, jpeg("f".repeat(500)))
        assertTrue(skippedStalled(r))
        assertTrue(inner.files(camera.key).isEmpty())
    }

    @Test fun aHouseCreepingOneBytePerChunkIsStopped() {
        val inner = FakeHouse()
        val house = ScriptedHouse(inner) { _, offset, _ -> offset + 1 }
        val r = run(house, jpeg("g".repeat(500)))
        assertTrue(skippedStalled(r))
        assertEquals(8, house.calls)
    }

    @Test fun aFinishThatKeepsSendingThePhoneBackIsStopped() {
        val inner = FakeHouse()
        repeat(30) { inner.refuse("finish", BackupRefused(409, "not_complete", "Not all of it.", received = 10)) }
        val r = run(ScriptedHouse(inner) { _, _, _ -> null }, jpeg("h".repeat(500)))
        assertTrue(skippedStalled(r))
    }

    @Test fun anHonestUploadFinishes() {
        val inner = FakeHouse()
        val bytes = jpeg("i".repeat(2000))
        val r = run(ScriptedHouse(inner) { _, _, _ -> null }, bytes)
        assertEquals(Outcome.DONE, r.outcome)
        assertArrayEquals(bytes, inner.files(camera.key)["IMG_1.jpg"])
    }

    @Test fun oneRealResumeThenHonestAnswersFinishes() {
        val inner = FakeHouse()
        inner.refuse("put", BackupRefused(409, "wrong_offset", "Go on from received.", received = 0))
        val bytes = jpeg("j".repeat(2000))
        val r = run(ScriptedHouse(inner) { _, _, _ -> null }, bytes)
        assertEquals(Outcome.DONE, r.outcome)
        assertFalse(skippedStalled(r))
        assertArrayEquals(bytes, inner.files(camera.key)["IMG_1.jpg"])
    }

    // ── the migration under one lock ─────────────────────────────────────

    @Test fun twoCallersMigrateTheOldSettingsOnce() {
        val dir = tmp.newFolder("pbx")
        val server = "http://192.168.1.20:6369"
        // An old single-house settings file and the old ledger folder of that address.
        File(dir, "settings.json").writeText("""{"folders":[{"key":"camera","label":"Camera","kind":"camera"}],"auto":true,"started":true}""")
        val old = File(dir, BackupStore.addressKey(server)).also { it.mkdirs() }
        File(old, "ledger.json").writeText("{}")
        val store = BackupStore(dir)
        val pool = Executors.newFixedThreadPool(8)
        val go = CountDownLatch(1)
        val keys = (1..8).map { pool.submit<String?> { go.await(); store.houseFor(server, "SHA256:house-a") } }
        go.countDown()
        val got = keys.map { it.get() }.toSet()
        pool.shutdown()
        assertEquals(1, got.size)
        val key = got.single()!!
        assertEquals(1, store.data.value.houses.size)
        assertEquals(true, store.settings(key).auto)
        assertTrue(File(dir, "h-$key/ledger.json").exists())
        assertFalse(old.exists())
    }
}
