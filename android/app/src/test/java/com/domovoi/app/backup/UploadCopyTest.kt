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
        assertNull("not a HEIC into Pictures: nothing said about copies", uploadCopyText(UploadCopy.NotNeeded))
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

    private fun checked(vararg existing: String) = MockResponse().setBody(
        buildJsonObject {
            put("existing", buildJsonArray { existing.forEach { add(it) } })
            put("refused", buildJsonObject { })
        }.toString(),
    )

    private fun browse(vararg names: String) = MockResponse().setBody(
        buildJsonObject {
            put("library_id", "core:pictures")
            put("entries", buildJsonArray { names.forEach { n -> add(buildJsonObject { put("name", n); put("rel", "2024/$n") }) } })
        }.toString(),
    )

    @Test fun theCopyGoesBesideTheOriginalAsAJpeg() = runBlocking {
        server.enqueue(browse("IMG_1.HEIC"))
        server.enqueue(checked())
        server.enqueue(MockResponse().setBody("""{"saved":["IMG_1.jpg"],"skipped":[],"reindex_triggered":false}"""))
        val temps = CopyTemps(tmp.newFolder())
        val copies = FakeCopies()
        val r = sendCopyBeside(api, "phone-123", temps, copies, "core:pictures", "2024", original)
        assertEquals(UploadCopy.Sent("IMG_1.jpg"), r)
        assertEquals(1, copies.made)
        val look = server.takeRequest()
        assertTrue(look.path!!, look.path!!.startsWith("/api/files/browse?") && look.path!!.contains("&limit=200"))
        val check = server.takeRequest()
        assertEquals("/api/files/upload-check", check.path)
        val asked = check.body.readUtf8()
        listOf("IMG_1.jpg", "IMG_1.JPG", "img_1.jpg", "IMG_1.HEIC.jpg", "img_1.heic.JPG").forEach { assertTrue(it, "\"$it\"" in asked) }
        assertTrue(asked, "\"library_id\":\"core:pictures\"" in asked && "\"path\":\"2024\"" in asked)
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
        server.enqueue(checked("IMG_1.JPG"))
        server.enqueue(MockResponse().setBody("""{"saved":["IMG_1.HEIC.jpg"],"skipped":[]}"""))
        val r = sendCopyBeside(api, "phone-123", CopyTemps(tmp.newFolder()), FakeCopies(), "core:pictures", "", original)
        assertEquals(UploadCopy.Sent("IMG_1.HEIC.jpg"), r)
        server.takeRequest()
        server.takeRequest()
        assertTrue(server.takeRequest().body.readUtf8().contains("filename=\"IMG_1.HEIC.jpg\""))
    }

    @Test fun aFolderThatCantBeReadStillGetsTheCopy() = runBlocking {
        server.enqueue(MockResponse().setResponseCode(500))
        server.enqueue(MockResponse().setResponseCode(404))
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
        server.enqueue(checked())
        val copies = FakeCopies().apply { failWith = "damaged" }
        val temps = CopyTemps(tmp.newFolder())
        val r = sendCopyBeside(api, "phone-123", temps, copies, "core:pictures", "", original)
        assertEquals(UploadCopy.Missing("damaged"), r)
        assertEquals("only the folder was read and the names checked", 2, server.requestCount)
        assertEquals(0, temps.count())
    }

    @Test fun aCopyTheHouseRefusesIsSaidNotThrown() = runBlocking {
        server.enqueue(browse("IMG_1.HEIC"))
        server.enqueue(checked())
        server.enqueue(MockResponse().setResponseCode(400).setBody("""{"detail":"no files saved"}"""))
        val temps = CopyTemps(tmp.newFolder())
        val r = sendCopyBeside(api, "phone-123", temps, FakeCopies(), "core:pictures", "", original)
        assertTrue(r.toString(), r is UploadCopy.Missing && r.reason == "not_sent" && r.detail!!.contains("no files saved"))
        assertEquals(0, temps.count())
    }

    /** The browse's one page can miss a name; the house's own upload-check
     *  of every casing catches it (its folders are case-sensitive, its
     *  pairing isn't). */
    @Test fun aNameOnlyTheUploadCheckSeesStillMeansTheFallback() = runBlocking {
        server.enqueue(browse())
        server.enqueue(checked("img_1.JPG"))
        server.enqueue(MockResponse().setBody("""{"saved":["IMG_1.HEIC.jpg"],"skipped":[]}"""))
        val r = sendCopyBeside(api, "phone-123", CopyTemps(tmp.newFolder()), FakeCopies(), "core:pictures", "", original)
        assertEquals(UploadCopy.Sent("IMG_1.HEIC.jpg"), r)
    }

    /** The photo renamed by the house ("IMG_1 (1).HEIC") names its copy. */
    @Test fun theCopyIsNamedFromTheNameTheHouseGaveThePhoto() = runBlocking {
        server.enqueue(browse("IMG_1.HEIC", "IMG_1.jpg", "IMG_1 (1).HEIC"))
        server.enqueue(checked())
        server.enqueue(MockResponse().setBody("""{"saved":["IMG_1 (1).jpg"],"skipped":[]}"""))
        val renamed = original.copy(path = "IMG_1 (1).HEIC")
        val r = sendCopyBeside(api, "phone-123", CopyTemps(tmp.newFolder()), FakeCopies(), "core:pictures", "", renamed)
        assertEquals(UploadCopy.Sent("IMG_1 (1).jpg"), r)
        server.takeRequest()
        val asked = server.takeRequest().body.readUtf8()
        assertTrue(asked, "\"IMG_1 (1).jpg\"" in asked && "\"IMG_1 (1).HEIC.jpg\"" in asked)
        assertTrue(server.takeRequest().body.readUtf8().contains("filename=\"IMG_1 (1).jpg\""))
    }

    @Test fun everyCasingOfThePlannedNamesIsAsked() {
        assertEquals(listOf("IMG_1.jpg", "IMG_1.HEIC.jpg"), uploadCopyCandidates("IMG_1.HEIC"))
        val c = casingsOf(listOf("IMG_1.jpg"))
        assertEquals("3 stems × 8 extension casings, less the repeats", setOf("IMG_1", "img_1"), c.map { it.substringBeforeLast('.') }.toSet())
        assertEquals(16, c.size)
        listOf("IMG_1.jpg", "IMG_1.JPG", "IMG_1.Jpg", "IMG_1.jpG", "img_1.jpg", "img_1.JPG").forEach { assertTrue(it, it in c) }
        assertEquals(c.size, c.distinct().size)
        assertTrue("well under upload-check's 5000", casingsOf(uploadCopyCandidates("a-long-photo-name.HEIC")).size <= 48)
    }

    /** `/api/files/upload-stream` answers `saved` as ONE path string (the
     *  iPhone read it as nothing): the parsers take that shape too. */
    @Test fun aSavedPathStringReadsAsOneSavedFile() {
        val stream = buildJsonObject { put("saved", "2024/IMG_1 (1).HEIC"); put("replaced", false); put("bytes", 12) }
        assertEquals(UploadResult(saved = 1, skipped = 0, reindexTriggered = false), com.domovoi.app.net.parseUploadReply(stream))
        assertEquals(listOf("IMG_1 (1).HEIC"), savedNames(stream))
        val skipped = buildJsonObject { put("saved", ""); put("skipped", "already there") }
        assertEquals(UploadResult(saved = 0, skipped = 1, reindexTriggered = false), com.domovoi.app.net.parseUploadReply(skipped))
        assertEquals(emptyList<String>(), savedNames(skipped))
        // The two shapes this app's doors answer today.
        assertEquals(1, com.domovoi.app.net.parseUploadReply(buildJsonObject { put("saved", buildJsonArray { add("IMG_1 (1).HEIC") }) }).saved)
        assertEquals(3, com.domovoi.app.net.parseUploadReply(buildJsonObject { put("saved", 3) }).saved)
    }

    private fun avif(): ByteArray = byteArrayOf(0, 0, 0, 0x18) + "ftypavif".toByteArray() + ByteArray(8)
}
