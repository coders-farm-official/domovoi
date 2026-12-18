package com.domovoi.app.ui.screens.photos

import com.domovoi.app.net.DomovoiJson
import com.domovoi.app.net.toPage
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.time.YearMonth
import java.time.ZoneOffset

/** Photos (1.6.0): the dashboard's words, routes and rules, as the phone has them. */
class PhotosModelsTest {
    private val utc = ZoneOffset.UTC

    @Test fun aSearchPageIsReadAsTheDashboardReadsIt() {
        val page = DomovoiJson.parseToJsonElement(
            """{"query":{"words":[]},"items":[
                {"id":7,"library_id":"core:pictures","path":"2024/beach.jpg","name":"beach.jpg","kind":"image",
                 "analysed":true,"taken_at":"2024-07-04T12:00:00+00:00","date_from":"photo","might_show":"a dog on a beach",
                 "tags":["dog","beach"],"text":null,"score":1.0},
                {"id":8,"library_id":"core:videos","path":"party.mp4","kind":"video","analysed":false,"state":"running",
                 "at_s":42.5}
               ],"more":true,"has_more":true,"next_cursor":"40"}""",
        ).toPage<MediaHit>("items")
        assertTrue(page.hasMore)
        assertEquals("40", page.nextCursor)
        val (photo, video) = page.items.map { it.toItem() }
        assertEquals("i7", photo.key)
        assertFalse(photo.video)
        // The caption is kept for the details sheet; a tile never shows it.
        assertEquals("a dog on a beach", photo.mightShow)
        assertTrue(video.video)
        assertEquals("party.mp4", video.name)
        assertEquals(42.5, video.atS!!, 0.0)
    }

    @Test fun photosListsPhotosOnly() {
        val hits = listOf(
            MediaHit(id = 1, path = "a.jpg", kind = "image"),
            MediaHit(id = 2, path = "clip.mp4", kind = "video"),
            MediaHit(id = 3, path = "b.jpg"),
        )
        // A video the server sends anyway is left off; it is on the Videos screen.
        assertEquals(listOf(1L, 3L), hits.photosOnly().map { it.id })
    }

    @Test fun stateWordsAreTheDashboards() {
        assertEquals("waiting to be looked at", stateWords("pending"))
        assertEquals("looked at", stateWords("done"))
        assertEquals("Might show: a cat", mightShow("a cat"))
    }

    /** A code is never shown as it came (Testing: "couldn’t be read ·
     *  media-failed" on a received photo). */
    @Test fun theStateLineSaysWhyInWordsNeverACode() {
        assertEquals("couldn’t be read", stateLine("failed", null, "media-failed"))
        assertEquals("couldn’t be read · it’s too large", stateLine("failed", null, "photo-too-large"))
        assertEquals("skipped · AI is off", stateLine("skipped", null, "ai-off"))
        assertEquals("being looked at now (frames)", stateLine("running", "frames", null))
        assertEquals("looked at", stateLine("done", "frames", null))
        assertEquals("couldn’t be read", stateLine("failed", null, "some-new-code"))
        assertNull(errorWords(null))
        assertEquals("the picture model isn’t installed", errorWords("vision-model-missing"))
    }

    @Test fun theTimelineIsCutWhereTheMonthChanges() {
        fun at(day: String, n: Int) = PhotoItem("k$n", n.toLong(), "l", "p$n", "p$n", false, takenAt = day)
        val items = listOf(
            at("2024-07-30T10:00:00Z", 1), at("2024-07-02T10:00:00Z", 2),
            at("2024-06-15T10:00:00Z", 3), PhotoItem("k4", 4, "l", "p4", "p4", false),
        )
        val runs = monthRuns(items, byMonth = true, zone = utc)
        assertEquals(listOf(YearMonth.of(2024, 7), YearMonth.of(2024, 6), null), runs.map { it.month })
        assertEquals(listOf(2, 1, 1), runs.map { it.items.size })
        assertEquals("July 2024", monthLabel(runs[0].month))
        assertEquals("no date", monthLabel(null))
        // A search lists by how well it matched: one run, no headings.
        assertEquals(1, monthRuns(items, byMonth = false).size)
        assertEquals(emptyList<MonthRun>(), monthRuns(emptyList(), byMonth = true))
    }

    @Test fun theRoutesAreTheDashboards() {
        // Photos only: the search always asks for kind=image.
        assertEquals("/api/media/search?q=dog%20at%20the%20beach&kind=image", searchPath(" dog at the beach "))
        assertEquals("/api/media/search?q=&kind=image", searchPath(""))
        assertEquals(300, searchPath("x".repeat(400)).substringAfter("q=").substringBefore("&").length)
        assertEquals(
            "/api/images/thumb?library_id=core%3Apictures&path=2024%2Fa%20b.jpg&size=m",
            thumbPath("core:pictures", "2024/a b.jpg", video = false),
        )
        assertEquals("/api/videos/poster?library_id=core%3Avideos&path=x.mp4", thumbPath("core:videos", "x.mp4", video = true))
        val byId = PhotoItem("k", 9, "core:pictures", "a.jpg", "a.jpg", false)
        assertEquals("/api/media/items/9/details", detailsPath(byId))
        assertEquals(
            "/api/media/items/details?library_id=core%3Apictures&path=a.jpg",
            detailsPath(byId.copy(id = null)),
        )
        assertEquals("/api/media/items/9/details?frames_from=100", morePath("/api/media/items/9/details", true, 100))
        assertEquals("/api/media/items/details?library_id=l&path=p&segments_from=200",
            morePath("/api/media/items/details?library_id=l&path=p", false, 200))
        assertTrue(folderPath("Trips/2024", "dev-1").startsWith("/api/files/browse?library_id=core%3Apictures&path=Trips%2F2024"))
        assertTrue(folderPath("", "dev-1").endsWith("&sort=newest"))
    }

    @Test fun aThumbnailWaitsForTheWorkersPush() {
        val payload = DomovoiJson.parseToJsonElement(
            """{"items":[{"kind":"thumb","library_id":"core:pictures","path":"a.jpg","size":"m"},
                         {"kind":"poster","library_id":"core:videos","path":"b.mp4"},
                         {"kind":"cover","library_id":"x","path":"y"}]}""",
        )
        assertEquals(
            listOf(thumbIdent("core:pictures", "a.jpg", video = false), thumbIdent("core:videos", "b.mp4", video = true)),
            readyIdents(payload),
        )
        assertFalse(thumbIdent("l", "a.jpg", false, "m") == thumbIdent("l", "a.jpg", false, "xl"))
        assertEquals(emptyList<String>(), readyIdents(null))
    }

    @Test fun progressAndEmptyWordsFollowTheDashboard() {
        val off = MediaUnderstanding(settings = MuSettings(enabled = false))
        assertTrue(progressLine(off, admin = false)!!.endsWith("An admin turns it on in Settings."))
        assertTrue(progressLine(off, admin = true)!!.contains("Turn it on in"))
        val going = MediaUnderstanding(
            settings = MuSettings(enabled = true),
            progress = MuProgress(photos = MuKind(total = 1000, done = 200, left = 800), videos = MuKind(total = 10, done = 10)),
        )
        // Photos only: the videos' progress is the Videos screen's, not counted here.
        assertEquals(MuKind(total = 1000, done = 200, left = 800), totals(going))
        assertTrue(progressLine(going, admin = false)!!.startsWith("200 of 1,000 looked at so far."))
        val onlyVideos = MediaUnderstanding(progress = MuProgress(videos = MuKind(total = 10, done = 10)))
        assertEquals(0, totals(onlyVideos).total)
        val done = going.copy(progress = MuProgress(photos = MuKind(total = 5, done = 5)))
        assertNull(progressLine(done, admin = false))
        // Off, the photos are still listed by date (the basic pass): only the search by content waits.
        // The web's words: photos, and where the videos are.
        assertEquals("no photos found yet", notReady(off, admin = false).first)
        assertTrue(notReady(off, admin = false).second.contains("Videos are on the Videos page."))
        assertTrue(notReady(off, admin = false).second.contains("an admin turns it on in Settings"))
        assertTrue(notReady(off, admin = true).second.contains("turn it on in Settings"))
        val on = MediaUnderstanding(settings = MuSettings(enabled = true))
        assertEquals("no photos found yet", notReady(on, admin = false).first)
        assertTrue(notReady(on, admin = false).second.contains("Videos are on the Videos page"))
        assertEquals("nothing found", emptyGrid(searched = true).first)
        assertEquals("no photos yet" to "Put them in the Pictures library. Videos are on the Videos page.", emptyGrid(searched = false))
        listOf(notReady(off, true), notReady(on, true), emptyGrid(false), emptyGrid(true)).forEach { (t, l) ->
            assertFalse(t, t.contains("photos and videos") || t.contains("photos or videos"))
            assertFalse(l, l.contains("photos or videos"))
        }
    }

    @Test fun aFaceIsCutFromItsPhotoWithAMargin() {
        val whole = faceCrop(emptyList())
        assertEquals(1.0, whole.scaleX, 1e-9)
        assertEquals(0.0, whole.offsetX, 1e-9)
        // A face in the middle, a tenth of the picture: 0.17 of it with the margin.
        val c = faceCrop(listOf(0.45, 0.45, 0.1, 0.1))
        assertEquals(1 / 0.17, c.scaleX, 1e-6)
        assertEquals(0.415 / 0.17, c.offsetX, 1e-6)
        // At the edge, the crop stays inside the picture.
        val edge = faceCrop(listOf(0.0, 0.0, 0.1, 0.1))
        assertEquals(0.0, edge.offsetX, 1e-9)
    }

    @Test fun peopleAndFacesInTheDashboardsWords() {
        assertEquals("12 faces · 3 to check", personLine(FacePerson(1, "Sam", faces = 12, confirmed = 9)))
        assertEquals("4 faces", personLine(FacePerson(1, "Sam", faces = 4, confirmed = 4)))
        assertEquals("1 face", personLine(FacePerson(1, "Sam", faces = 1, confirmed = 1)))
        assertEquals("1,200 faces", faces(1200))
        assertEquals("Sam (suggested)", detailsFaceLabel(DetailsFace(person_id = 1, name = "Sam")))
        assertEquals("Sam", detailsFaceLabel(DetailsFace(person_id = 1, name = "Sam", confirmed = true)))
        assertEquals("someone not named yet", detailsFaceLabel(DetailsFace(group_id = 4)))
        assertEquals("a hidden group", detailsFaceLabel(DetailsFace(group_id = 4, hidden = true)))
        assertEquals("party.mp4 · 1:05–1:20",
            faceLabel(FaceRow(face_id = 1, rel_path = "2024/party.mp4", kind = "video", at_s = 65.0, end_s = 80.0)))
        assertEquals("a.jpg", faceLabel(FaceRow(face_id = 1, rel_path = "a.jpg")))
    }

    @Test fun namingPicksSomeoneTheHouseKnowsElseANewName() {
        val people = listOf(HouseholdPerson(3, "Sam"), HouseholdPerson(4, "Alex"))
        assertEquals(JsonObject(mapOf("person_id" to JsonPrimitive(3L))), nameBody("  sam ", people))
        assertEquals(JsonObject(mapOf("name" to JsonPrimitive("Robin"))), nameBody("Robin", people))
        assertNull(nameBody("  ", people))
    }

    @Test fun forgetIsAnAdminsOrThePersonsOwnPhones() {
        assertTrue(offersForget(admin = true, ownerPersonId = null, personId = 3, shared = false))
        assertTrue(offersForget(admin = false, ownerPersonId = 3, personId = 3, shared = false))
        assertFalse(offersForget(admin = false, ownerPersonId = 4, personId = 3, shared = false))
        assertFalse(offersForget(admin = true, ownerPersonId = 3, personId = 3, shared = true))
        assertEquals("Forget my face?", forgetTitle(mine = true, name = "Sam"))
        assertEquals("Forget Sam’s face?", forgetTitle(mine = false, name = "Sam"))
        assertTrue(forgetBody("Sam").endsWith("This can’t be undone."))
    }

    @Test fun theTabsAreInTheOwnersOrderAndHideWhatAScreenMayNotShow() {
        val all = PhotosTab.entries.map { it.label }
        assertEquals(listOf("timeline", "favorites", "albums", "folders", "people", "places"), all)
        assertEquals(all, photosTabs(facesOn = true, shared = false, placesOn = true).map { it.label })
        assertEquals(listOf("timeline", "favorites", "albums", "folders"),
            photosTabs(facesOn = false, shared = false, placesOn = false).map { it.label })
        // A shared screen: no favorites, people or places, whatever is on.
        assertEquals(listOf("timeline", "albums", "folders"),
            photosTabs(facesOn = true, shared = true, placesOn = true).map { it.label })
        // People: only while the server says faces are on (a refusal or no
        // answer is null: hidden), and never on a shared screen.
        assertTrue(facesShown(facesEnabled = true, shared = false))
        assertFalse(facesShown(facesEnabled = false, shared = false))
        assertFalse(facesShown(facesEnabled = null, shared = false))
        assertFalse(facesShown(facesEnabled = true, shared = true))
    }

    @Test fun aFolderIsAFolderInPictures() {
        assertEquals("Pictures", folderTitle(""))
        assertEquals("2024", folderTitle("Trips/2024"))
        assertNull(folderUp(""))
        assertEquals("", folderUp("Trips"))
        assertEquals("Trips", folderUp("Trips/2024"))
        assertTrue(FolderEntry(name = "x", is_dir = true).inFolder())
        assertTrue(FolderEntry(name = "x.jpg", kind = "image").inFolder())
        // Photos only: a clip in Pictures is on the Videos screen.
        assertFalse(FolderEntry(name = "x.mp4", kind = "video").inFolder())
        assertFalse(FolderEntry(name = "x.pdf", kind = "pdf").inFolder())
        val item = FolderEntry(name = "a.jpg", rel = "Trips/a.jpg", kind = "image").toItem(PICTURES_LIBRARY)
        assertNull(item.id)
        assertEquals("/api/media/items/details?library_id=core%3Apictures&path=Trips%2Fa.jpg", detailsPath(item))
    }

    @Test fun aPersonsItemOpensAtTheirFirstAppearance() {
        val it = PersonItem(item_id = 5, library_id = "core:videos", rel_path = "x/party.mp4", kind = "video", moments = listOf(12.0, 30.0))
            .toItem()
        assertEquals("party.mp4", it.name)
        assertEquals(12.0, it.atS!!, 0.0)
        assertEquals(5L, it.id)
    }
}
