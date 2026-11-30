package com.domovoi.app.assistant

import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.nio.file.Files

/** Where the models live: filesDir/models/<id>/, installed only when every
 *  file is whole and the marker names this catalog's files. */
class ModelStoreTest {
    private val root: File = Files.createTempDirectory("models").toFile()
    private val store = ModelStore(root)

    private val model = CatalogModel(
        "test-llm", "Test", ModelKind.LLM,
        listOf(ModelFile("a.bin", "https://example.org/a.bin", 100, "0".repeat(64)),
            ModelFile("sub/b.txt", "https://example.org/b.txt", 50, "1".repeat(64))),
        "MIT", "https://example.org/license",
    )

    @After fun tearDown() {
        root.deleteRecursively()
    }

    private fun put(path: String, bytes: Int) = File(store.dir(model), path).apply { parentFile!!.mkdirs(); writeBytes(ByteArray(bytes)) }

    @Test fun installedOnlyWithEveryFileWholeAndTheMarker() {
        assertFalse(store.isInstalled(model))
        put("a.bin", 100)
        put("sub/b.txt", 50)
        assertFalse("no marker yet", store.isInstalled(model))
        store.markInstalled(model)
        assertTrue(store.isInstalled(model))
        put("sub/b.txt", 49)
        assertFalse("a file of the wrong size", store.isInstalled(model))
    }

    @Test fun bytesDoneCountsWholeFilesAndPartials() {
        assertEquals(0, store.bytesDone(model))
        put("a.bin", 100)
        put("sub/b.txt.part", 20)
        assertEquals(120, store.bytesDone(model))
        assertEquals(120, ModelDownloader(okhttp3.OkHttpClient()).bytesDone(model, store))
    }

    @Test fun deletingFreesEverythingTheModelHeld() {
        put("a.bin", 100)
        put("sub/b.txt", 50)
        store.markInstalled(model)
        put("a.bin.part", 30)
        assertTrue(store.bytesOnDisk(model) >= 180)
        assertTrue(store.delete(model))
        assertFalse(store.dir(model).exists())
        assertEquals(0, store.bytesOnDisk(model))
        assertFalse(store.isInstalled(model))
        assertTrue(store.delete(model))   // nothing there: fine
    }

    @Test fun deletePartialsKeepsVerifiedFiles() {
        put("a.bin", 100)
        put("sub/b.txt.part", 20)
        store.deletePartials(model)
        assertTrue(File(store.dir(model), "a.bin").isFile)
        assertFalse(File(store.dir(model), "sub/b.txt.part").exists())
    }

    // ── The SHA-256 pin, not the size alone (R7, 2026-11-29) ─────────────

    private val good = ByteArray(100) { it.toByte() }
    private val pinnedFile = ModelFile("m.bin", "https://example.org/m.bin", 100, ModelStore.sha256Of(
        Files.createTempFile("pin", ".bin").toFile().apply { writeBytes(good); deleteOnExit() }))
    private val pinned = CatalogModel("pinned", "Pinned", ModelKind.LLM, listOf(pinnedFile), "MIT", "https://example.org/license")

    private fun putPinned(bytes: ByteArray) =
        store.fileFor(pinned, pinnedFile).apply { parentFile!!.mkdirs(); writeBytes(bytes) }

    @Test fun aSameSizeFileWithAnotherHashIsNotComplete() {
        putPinned(ByteArray(100) { 7 })
        store.markInstalled(pinned)
        assertTrue("the screens' cheap look still sees it", store.isInstalled(pinned))
        assertFalse(store.isComplete(pinned, pinnedFile))
        assertFalse(store.verify(pinned))
        assertFalse("deleted: it needs downloading again", store.dir(pinned).exists())
        assertFalse(store.isInstalled(pinned))
    }

    @Test fun theRightFileIsComplete() {
        putPinned(good)
        assertTrue(store.isComplete(pinned, pinnedFile))
        store.markInstalled(pinned)
        assertTrue(store.verify(pinned))
        store.requireVerified(pinned)
        assertTrue(File(store.dir(pinned), "m.bin").isFile)
    }

    @Test fun beforeALoadItSaysWhyNot() {
        val missing = assertThrows(IllegalStateException::class.java) { store.requireVerified(pinned) }
        assertEquals(ModelStore.NOT_ON_PHONE, missing.message)
        putPinned(ByteArray(100) { 7 })
        store.markInstalled(pinned)
        val swapped = assertThrows(ModelStore.FailedChecksum::class.java) { store.requireVerified(pinned) }
        assertTrue(swapped.message!!, swapped.message!!.contains("download it again"))
    }

    @Test fun aFileChangedAfterItWasVerifiedIsHashedAgain() {
        val f = putPinned(good)
        store.markInstalled(pinned)
        assertTrue(store.verify(pinned))
        val at = f.lastModified()
        f.writeBytes(ByteArray(100) { 7 })
        f.setLastModified(at + 5_000)
        assertFalse(store.verify(pinned))
    }

    @Test fun freeSpaceIsReadWhereTheModelsGo() {
        File(root, "gone").let { sub ->
            val s = ModelStore(sub)
            assertTrue(s.usableBytes() > 0)
            assertTrue("the directory is made to measure it", sub.isDirectory)
        }
    }
}
