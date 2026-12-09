package com.domovoi.app.backup

import com.domovoi.app.net.ApiClient
import com.domovoi.app.net.UploadResult
import com.domovoi.app.net.savedNames
import com.domovoi.app.ui.screens.local.UploadDest
import com.domovoi.app.ui.screens.local.uploadDoneText
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.buildJsonArray
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.add
import kotlinx.serialization.json.put
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

/**
 * Files' upload of a HEIC into Pictures (HEIC plan Q1, owner: yes): the
 * original as it is, then a JPEG copy beside it by backup's naming rule
 * (IMG_1.jpg, else IMG_1.HEIC.jpg), made by backup's converter. Only into
 * Pictures, only for bytes that sniff as HEIC/HEIF, and a copy that fails
 * never undoes the original.
 */
class UploadCopyTest {
    @get:Rule val tmp = TemporaryFolder()
    private lateinit var server: MockWebServer
    private lateinit var api: ApiClient

    @Before fun up() {
        server = MockWebServer().also { it.start() }
        api = ApiClient(baseUrlProvider = { server.url("/").toString().trimEnd('/') })
    }

    @After fun down() = server.shutdown()

    // ── which uploads get a copy ────────────────────────────────────────

    @Test fun onlyAHeicIntoPicturesGetsACopy() {
        assertTrue(wantsUploadCopy("core:pictures", heic("x")))
        assertTrue("HEIF too", wantsUploadCopy("core:pictures", byteArrayOf(0, 0, 0, 0x18) + "ftypmif1".toByteArray() + ByteArray(8)))
        assertFalse("any other library gets the file as it is", wantsUploadCopy("core:documents", heic("x")))
        assertFalse(wantsUploadCopy("core:videos", heic("x")))
        assertFalse("a JPEG named .HEIC: no copy (bytes, not names)", wantsUploadCopy("core:pictures", jpeg("x")))
        assertFalse("AVIF: the house reads it itself (160-0025)", wantsUploadCopy("core:pictures", avif()))
        assertFalse("unreadable", wantsUploadCopy("core:pictures", null))
    }

    @Test fun theCopyIsNamedByBackupsRule() {
        assertEquals("IMG_1.jpg", uploadCopyName("IMG_1.HEIC", listOf("IMG_1.HEIC")))
        assertEquals("IMG_1.jpg", uploadCopyName("IMG_1.HEIC", emptyList()))
        assertEquals("a real JPEG there (any case): the fallback", "IMG_1.HEIC.jpg", uploadCopyName("IMG_1.HEIC", listOf("IMG_1.HEIC", "IMG_1.JPG")))
        assertEquals("deduped by the house: the copy follows its name", "IMG_1 (1).jpg", uploadCopyName("IMG_1 (1).HEIC", listOf("IMG_1.HEIC", "IMG_1.jpg")))
        assertEquals("a .heif", "beach.jpg", uploadCopyName("beach.heif", emptyList()))
        assertNull("both names taken: no copy, never a cut or (1) name", uploadCopyName("IMG_1.HEIC", listOf("img_1.jpg", "IMG_1.heic.JPG")))
        assertNull("too long for a name", uploadCopyName("a".repeat(252) + ".HEIC", listOf("a".repeat(252) + ".jpg")))
    }

    @Test fun theHousesSavedNamesAreReadInOrder() {
        val reply = buildJsonObject {
            put("saved", buildJsonArray { add("IMG_1 (1).HEIC") })
            put("skipped", buildJsonArray { })
        }
        assertEquals(listOf("IMG_1 (1).HEIC"), savedNames(reply))
        assertEquals("the music door counts", emptyList<String>(), savedNames(buildJsonObject { put("saved", 1) }))
        assertEquals(emptyList<String>(), savedNames(JsonNull))
    }

    // ── what the toast says ─────────────────────────────────────────────

    @Test fun theToastSaysWhetherThereIsACopy() {
        val dest = UploadDest.Library("core:pictures", "Pictures", "2024")
        val ok = UploadResult(saved = 1, skipped = 0, reindexTriggered = false)
        assertEquals("uploaded \"IMG_1.HEIC\" to Pictures / 2024", uploadDoneText("IMG_1.HEIC", dest, ok))
        assertEquals(
            "uploaded \"IMG_1.HEIC\" to Pictures / 2024 with a JPEG copy, IMG_1.jpg",
            uploadDoneText("IMG_1.HEIC", dest, ok, UploadCopy.Sent("IMG_1.jpg")),
        )
        assertEquals(
            "uploaded \"IMG_1.HEIC\" to Pictures / 2024 as HEIC only (a JPEG copy needs Android 9 or newer)",
            uploadDoneText("IMG_1.HEIC", dest, ok, UploadCopy.Missing(CopyState.NEEDS_ANDROID_9)),
        )
        assertEquals(
            "with a JPEG copy, never a word about it otherwise",
            null, uploadCopyText(UploadCopy.NotNeeded),
        )
        assertEquals("without a JPEG copy (this phone couldn't convert it)", uploadCopyText(UploadCopy.Missing("damaged")))
        assertEquals("as HEIC only (this phone can't convert HEIC photos)", uploadCopyText(UploadCopy.Missing(CopyState.NO_DECODER)))
        assertTrue(uploadCopyText(UploadCopy.Missing("not_sent", "upload failed: disk full"))!!.contains("disk full"))
    }

    @Test fun aBatchCountsItsCopies() {
        assertNull(uploadCopiesText(emptyList()))
        assertEquals("1 JPEG copy", uploadCopiesText(listOf(UploadCopy.Sent("a.jpg"))))
        assertEquals("2 JPEG copies", uploadCopiesText(listOf(UploadCopy.Sent("a.jpg"), UploadCopy.Sent("b.jpg"))))
        assertEquals(
            "1 JPEG copy · 1 HEIC uploaded without a JPEG copy (this phone couldn't convert it)",
            uploadCopiesText(listOf(UploadCopy.Sent("a.jpg"), UploadCopy.Missing("damaged"))),
        )
    }

    // ── against a mock house ────────────────────────────────────────────

    private val original = PhoneFile("IMG_1.HEIC", -1, null, "content://media/1", media = true)

    private fun browse(vararg names: String) = MockResponse().setBody(
        buildJsonObject {
            put("library_id", "core:pictures")
            put("entries", buildJsonArray { names.forEach { n -> add(buildJsonObject { put("name", n); put("rel", "2024/$n") }) } })
        }.toString(),
    )

    @Test fun theCopyGoesBesideTheOriginalAsAJpeg() = runBlocking {
        server.enqueue(browse("IMG_1.HEIC"))
        server.enqueue(MockResponse().setBody("""{"saved":["IMG_1.jpg"],"skipped":[],"reindex_triggered":false}"""))
        val temps = CopyTemps(tmp.newFolder())
        val copies = FakeCopies()
        val r = sendCopyBeside(api, "phone-123", temps, copies, "core:pictures", "2024", original)
        assertEquals(UploadCopy.Sent("IMG_1.jpg"), r)
        assertEquals(1, copies.made)
        val look = server.takeRequest()
        assertTrue(look.path!!, look.path!!.startsWith("/api/files/browse?") && look.path!!.contains("&limit=200"))
        val up = server.takeRequest()
        assertEquals("/api/files/upload", up.path)
        val text = up.body.readUtf8()
        assertTrue(text.contains("filename=\"IMG_1.jpg\""))
        assertTrue(text.contains("Content-Type: image/jpeg"))
        listOf("library_id" to "core:pictures", "path" to "2024", "device_id" to "phone-123").forEach { (k, v) ->
            assertTrue("$k=$v", text.contains("name=\"$k\"\r\nContent-Length: ${v.length}\r\n\r\n$v\r\n") || text.contains("name=\"$k\"\r\n\r\n$v\r\n"))
        }
        assertEquals("the temporary JPEG is gone", 0, temps.count())
    }

    @Test fun aRealJpegOfThatNameMeansTheFallback() = runBlocking {
        server.enqueue(browse("IMG_1.HEIC", "IMG_1.JPG"))
        server.enqueue(MockResponse().setBody("""{"saved":["IMG_1.HEIC.jpg"],"skipped":[]}"""))
        val r = sendCopyBeside(api, "phone-123", CopyTemps(tmp.newFolder()), FakeCopies(), "core:pictures", "", original)
        assertEquals(UploadCopy.Sent("IMG_1.HEIC.jpg"), r)
        server.takeRequest()
        assertTrue(server.takeRequest().body.readUtf8().contains("filename=\"IMG_1.HEIC.jpg\""))
    }

    @Test fun aFolderThatCantBeReadStillGetsTheCopy() = runBlocking {
        server.enqueue(MockResponse().setResponseCode(500))
        server.enqueue(MockResponse().setBody("""{"saved":["IMG_1.jpg"],"skipped":[]}"""))
        val r = sendCopyBeside(api, "phone-123", CopyTemps(tmp.newFolder()), FakeCopies(), "core:pictures", "", original)
        assertEquals(UploadCopy.Sent("IMG_1.jpg"), r)
    }

    @Test fun android8SendsNothingMoreAndSaysSo() = runBlocking {
        val r = sendCopyBeside(api, "phone-123", CopyTemps(tmp.newFolder()), FakeCopies(CopyState.NEEDS_ANDROID_9), "core:pictures", "", original)
        assertEquals(UploadCopy.Missing(CopyState.NEEDS_ANDROID_9), r)
        assertEquals("no request at all", 0, server.requestCount)
    }

    @Test fun aPhotoThatWontConvertSendsNoCopy() = runBlocking {
        server.enqueue(browse("IMG_1.HEIC"))
        val copies = FakeCopies().apply { failWith = "damaged" }
        val temps = CopyTemps(tmp.newFolder())
        val r = sendCopyBeside(api, "phone-123", temps, copies, "core:pictures", "", original)
        assertEquals(UploadCopy.Missing("damaged"), r)
        assertEquals("only the folder was read", 1, server.requestCount)
        assertEquals(0, temps.count())
    }

    @Test fun aCopyTheHouseRefusesIsSaidNotThrown() = runBlocking {
        server.enqueue(browse("IMG_1.HEIC"))
        server.enqueue(MockResponse().setResponseCode(400).setBody("""{"detail":"no files saved"}"""))
        val temps = CopyTemps(tmp.newFolder())
        val r = sendCopyBeside(api, "phone-123", temps, FakeCopies(), "core:pictures", "", original)
        assertTrue(r.toString(), r is UploadCopy.Missing && r.reason == "not_sent" && r.detail!!.contains("no files saved"))
        assertEquals(0, temps.count())
    }

    private fun avif(): ByteArray = byteArrayOf(0, 0, 0, 0x18) + "ftypavif".toByteArray() + ByteArray(8)
}
