package com.domovoi.app.backup

import com.domovoi.app.net.ApiClient
import com.domovoi.app.net.DeviceKeyRoutes
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.long
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Before
import org.junit.Test

/**
 * The phone's calls as the house (web/backend/api/phone_backup.py) takes
 * them: the paths, the JSON, a chunk as raw bytes at `?offset=`, the
 * refusals read from `{detail, code}` with Retry-After, and the device key
 * going on these routes.
 */
class ApiBackupHouseTest {
    private lateinit var server: MockWebServer
    private lateinit var house: ApiBackupHouse

    @Before fun up() {
        server = MockWebServer().also { it.start() }
        val base = server.url("/").toString().trimEnd('/')
        house = ApiBackupHouse(ApiClient(baseUrlProvider = { base }), base)
    }

    @After fun down() = server.shutdown()

    @Test fun phoneBackupCarriesTheDeviceKey() {
        assertTrue(DeviceKeyRoutes.carries("/api/phone-backup/status"))
        assertTrue(DeviceKeyRoutes.carries("/api/phone-backup/uploads/abc"))
        assertFalse(DeviceKeyRoutes.carries("/api/phone-backups"))
    }

    @Test fun statusReadsBothDestinationsAndTheRules() = runBlocking {
        server.enqueue(MockResponse().setBody("""{"allowed":true,"person":{"id":3,"name":"Sam"},
            "house_path":"Pictures › Phone backups › Sam › Pixel 8","videos_house_path":null,
            "limit_bytes":100,"used_bytes":10,"left_bytes":90,"limit_reached":false,
            "house_disk":{"total_bytes":5,"free_bytes":4,"reserve_bytes":1,"available_bytes":3},
            "videos_disk":null,"folders":[{"id":7,"key":"android-camera","label":"Camera","files":2,"bytes":9}],
            "rules":{"chunk_max_bytes":16777216,"max_check_files":500,"max_open_uploads":4},"new_field":1}"""))
        val s = house.status()
        assertEquals("/api/phone-backup/status", server.takeRequest().path)
        assertEquals("Sam", s.person?.name)
        assertNull(s.videos_house_path)
        assertEquals(3L, s.house_disk?.available_bytes)
        assertEquals(500, s.rules.max_check_files)
        assertEquals(7L, s.folders.single().id)
    }

    @Test fun checkAndUploadSendTheFilesAndReplaces() = runBlocking {
        server.enqueue(MockResponse().setBody("""{"files":[{"path":"a-edited.jpg","status":"upload","replaces":true}]}"""))
        val reply = house.check(7, listOf(CheckFile("a-edited.jpg", 3, 1000, "f".repeat(64), "e".repeat(64))))
        assertTrue(reply.files.single().replaces)
        val req = server.takeRequest()
        assertEquals("/api/phone-backup/check", req.path)
        assertEquals("DomovoiApp", req.getHeader("X-Requested-With"))
        val body = Json.parseToJsonElement(req.body.readUtf8()).jsonObject
        assertEquals(7, body["folder_id"]!!.jsonPrimitive.long)
        val file = (body["files"] as kotlinx.serialization.json.JsonArray)[0] as JsonObject
        assertEquals("e".repeat(64), file["replaces_sha256"]!!.jsonPrimitive.content)
        assertEquals(1000, file["mtime_ms"]!!.jsonPrimitive.long)

        server.enqueue(MockResponse().setBody("""{"upload_id":"u1","received":0,"size":3,"chunk_max_bytes":16777216,"resumed":false}"""))
        house.begin(7, CheckFile("b.jpg", 3, null, "f".repeat(64)))
        val begin = Json.parseToJsonElement(server.takeRequest().body.readUtf8()).jsonObject
        assertEquals(7, begin["folder_id"]!!.jsonPrimitive.long)
        assertFalse("no replaces when there is none", "replaces_sha256" in begin)
        assertFalse("no mtime when unknown", "mtime_ms" in begin)
    }

    @Test fun aChunkIsRawBytesAtItsOffset() = runBlocking {
        server.enqueue(MockResponse().setBody("""{"received":7,"size":10}"""))
        val stream = "0123456789".byteInputStream().also { it.skip(4) }
        assertEquals(7, house.put("u/1", 4, 3, stream))
        val req = server.takeRequest()
        assertEquals("PUT", req.method)
        assertEquals("/api/phone-backup/uploads/u%2F1?offset=4", req.path)
        assertEquals("application/octet-stream", req.getHeader("Content-Type"))
        assertArrayEquals("456".toByteArray(), req.body.readByteArray())
        assertEquals("the rest stays for the next chunk", '7'.code, stream.read())
    }

    @Test fun refusalsKeepTheHousesWordsCodeAndRetryAfter() = runBlocking {
        server.enqueue(MockResponse().setResponseCode(429).setHeader("Retry-After", "12")
            .setBody("""{"detail":"Too many requests from this phone. It tries again shortly.","code":"slow_down","retry_after":12}"""))
        try {
            house.status()
            fail()
        } catch (e: BackupRefused) {
            assertEquals("slow_down", e.code)
            assertEquals(12L, e.retryAfterSec)
            assertEquals(RefusalKind.WAIT, e.kind)
        }
        server.enqueue(MockResponse().setResponseCode(429)
            .setBody("""{"detail":"This phone already has 4 files on their way. Finish or cancel one first.","code":"too_many_uploads","retry_after":5}"""))
        try {
            house.begin(1, CheckFile("a", 1, null, "a".repeat(64)))
            fail()
        } catch (e: BackupRefused) {
            assertEquals("body's retry_after when there's no header", 5L, e.retryAfterSec)
        }
        server.enqueue(MockResponse().setResponseCode(403)
            .setBody("""{"detail":"You've reached your 50 GB phone backup limit. An admin can change it in Settings → Household → People.","code":"limit_reached","limit_bytes":1}"""))
        try {
            house.begin(1, CheckFile("a", 1, null, "a".repeat(64)))
            fail()
        } catch (e: BackupRefused) {
            assertEquals(RefusalKind.STOP, e.kind)
            assertEquals("You've reached your 50 GB phone backup limit. An admin can change it in Settings → Household → People.", e.detail)
        }
        server.enqueue(MockResponse().setResponseCode(409)
            .setBody("""{"detail":"The house has a different amount of this file.","code":"wrong_offset","received":4096}"""))
        try {
            house.put("u1", 0, 1, "x".byteInputStream())
            fail()
        } catch (e: BackupRefused) {
            assertEquals(4096L, e.received)
        }
    }

    @Test fun removeAsksForThePhonesOwnEdit() = runBlocking {
        server.enqueue(MockResponse().setBody("""{"status":"removed","used_bytes":1,"limit_bytes":2}"""))
        assertEquals("removed", house.remove(7, "IMG_1-edited.jpg", "a".repeat(64)).status)
        val req = server.takeRequest()
        assertEquals("/api/phone-backup/remove", req.path)
        val body = Json.parseToJsonElement(req.body.readUtf8()).jsonObject
        assertEquals("IMG_1-edited.jpg", body["path"]!!.jsonPrimitive.content)
    }

    /** Both 404s of `/remove` come back with their own code, so the engine
     *  can settle the revert quietly on either (BackupEngine.REVERT_SETTLED). */
    @Test fun removesTwo404sKeepTheirCodes() = runBlocking {
        for (code in listOf("no_file", "no_folder")) {
            server.enqueue(MockResponse().setResponseCode(404).setBody("""{"detail":"Nothing to remove.","code":"$code"}"""))
            try {
                house.remove(7, "IMG_1-edited.jpg", "a".repeat(64))
                fail()
            } catch (e: BackupRefused) {
                assertEquals(404, e.status)
                assertEquals(code, e.code)
                assertTrue(code in BackupEngine.REVERT_SETTLED)
            }
        }
    }
}
