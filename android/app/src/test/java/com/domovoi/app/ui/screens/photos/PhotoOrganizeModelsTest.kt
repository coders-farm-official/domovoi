package com.domovoi.app.ui.screens.photos

import com.domovoi.app.net.DomovoiJson
import com.domovoi.app.net.decode
import com.domovoi.app.net.toPage
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.time.YearMonth

/** Photos organizing (1.6.0): the routes, the server's flags and the words, as the phone has them. */
class PhotoOrganizeModelsTest {
    private fun json(s: String) = DomovoiJson.parseToJsonElement(s)

    @Test fun theTimelineIsTheOrganizeRouteAndTheSearchStaysOnMediaSearch() {
        // Photos only: the organize routes take no kind= (the server answers with photos only).
        assertEquals("/api/photos/timeline", timelinePath(null))
        assertEquals("/api/photos/timeline?month=2024-07", timelinePath(YearMonth.of(2024, 7)))
        assertEquals("/api/photos/timeline?month=0999-01", timelinePath(YearMonth.of(999, 1)))
        assertEquals("/api/photos/months", MONTHS_PATH)
        assertFalse(favoritesPath(null).contains("kind="))
        assertFalse(albumPath(4).contains("kind="))
        assertTrue(searchPath("dog").startsWith("/api/media/search?q=dog"))
        // The cursor is the server's, opaque: passed back as it came.
        val page = json("""{"items":[{"id":3,"library_id":"core:pictures","path":"a.jpg","kind":"image"}],
            "has_more":true,"next_cursor":"1720094400000000.3"}""").toPage<MediaHit>("items")
        assertEquals("1720094400000000.3", page.nextCursor)
        assertEquals(3L, page.items.single().toItem().id)
    }

    /** 1.6.0 (round 8, R8F-PHOTOS-3a): the line under an album shared with
     *  friend houses, word for word as the iPhone's sharedWithLine. */
    @Test fun anAlbumSharedWithFriendHousesSaysWhereTheirPhotosGo() {
        val doc = json("""{"albums":[
            {"id":3,"name":"Beach","count":4,"shared_with":["The Smiths","The Patels"],"shared_with_friends":[]},
            {"id":4,"name":"Ours","count":1}],"can_create":true}""").decode<PhotoAlbums>()
        assertEquals(listOf("The Smiths", "The Patels"), doc.albums[0].shared_with)
        assertTrue(doc.albums[1].shared_with.isEmpty())
        assertEquals(
            "This album is shared with The Smiths, The Patels. Photos you add go to their house. " +
                "Edits made after sharing go to friends only when you add them again.",
            sharedWithLine(doc.albums[0].shared_with),
        )
        assertEquals(
            "This album is shared with The Smiths. Photos you add go to their house. Edits made after sharing go to friends only when you add them again.",
            sharedWithLine(listOf("The Smiths")),
        )
    }

    /** 1.6.0: an album that follows a friend's says so ("From <friend>"
     *  on its line, the web's words on its page), and a received photo's
     *  mark comes with the albums it is in. */
    @Test fun receivedAlbumsAndPhotosSayWhoTheyCameFrom() {
        val doc = json("""{"albums":[
            {"id":1,"name":"From The Smiths: Beach","private":false,"count":12,"can_edit":true,"can_change_items":true,
             "mine":false,"cover":null,"follows":{"friend_name":"The Smiths","their_title":"Beach"},"shared_with":[],"shared_with_friends":[]},
            {"id":2,"name":"Ours","count":1,"follows":null}],"can_create":true}""").decode<PhotoAlbums>()
        val (theirs, ours) = doc.albums
        // The name says who it is from already: said once (Testing).
        assertEquals("12 photos", albumLine(theirs))
        assertEquals("12 photos · From The Smiths", albumLine(theirs.copy(name = "Beach")))
        assertEquals("1 photo", albumLine(ours))
        assertEquals("Follows The Smiths’s album. The Smiths calls it Beach. Photos come from them.", followsLine(theirs.follows!!))
        assertEquals("Follows The Smiths’s album. Photos come from them.", followsLine(AlbumFollows("The Smiths", null)))
        val item = json("""{"id":9,"albums":[],"favorite":false,"can_like":true,
            "received":{"friend_name":"The Smiths","can_copy":true}}""").decode<ItemAlbums>()
        assertEquals(ReceivedPhoto("The Smiths", can_copy = true), item.received)
        assertNull(json("""{"id":9,"albums":[],"received":null}""").decode<ItemAlbums>().received)
    }

    @Test fun theMonthJumpReadsTheMonthsNewestFirst() {
        val doc = json("""{"months":[{"year":2024,"month":7,"count":312},{"year":2023,"month":12,"count":1}]}""").decode<PhotoMonths>()
        assertEquals(YearMonth.of(2024, 7), doc.months.first().yearMonth)
        assertEquals("July 2024 (312)", monthChoice(doc.months.first()))
        assertEquals("2024-07", monthParam(YearMonth.of(2024, 7)))
        assertNull(PhotoMonth(2024, 13, 1).yearMonth)
    }

    @Test fun favoritesAreMineAndLikedByEveryoneElse() {
        val doc = json("""{"people":[{"id":3,"name":"Sam","count":4},{"id":5,"name":"Alex","count":2}],"me":3}""")
            .decode<FavoritePeople>()
        assertEquals(listOf(3L to "Mine", 5L to "Liked by Alex"), favoriteChoices(doc))
        assertEquals(3L, favoritesWho(null, doc))
        assertEquals(5L, favoritesWho(5, doc))
        // A phone that is nobody's: no "Mine", and nobody picked until someone is.
        val nobodys = doc.copy(me = null)
        assertEquals(listOf(3L to "Liked by Sam", 5L to "Liked by Alex"), favoriteChoices(nobodys))
        assertNull(favoritesWho(null, nobodys))
        assertEquals("/api/photos/favorites?person_id=5", favoritesPath(5))
        assertEquals("/api/photos/favorites", favoritesPath(null))
        assertEquals("nothing liked by Alex yet", favoritesTheirsEmpty("Alex"))
    }

    @Test fun albumsCarryTheServersFlagsAndAddOffersOnlyTheOnesItMay() {
        val doc = json("""{"albums":[
            {"id":1,"name":"Beach","private":false,"count":12,"can_edit":false,"can_change_items":true,"mine":false,
             "cover":{"id":9,"library_id":"core:pictures","path":"b.jpg","kind":"image"}},
            {"id":2,"name":"Mine only","private":true,"count":1,"can_edit":true,"can_change_items":true,"mine":true,"cover":null},
            {"id":3,"name":"Someone's","private":false,"count":0,"can_edit":false,"can_change_items":false,"mine":false,"cover":null}
          ],"can_create":true,"can_make_private":true}""").decode<PhotoAlbums>()
        assertTrue(doc.can_create)
        assertTrue(doc.can_make_private)
        assertEquals(listOf(1L, 2L), albumsToAddTo(doc).map { it.id })
        assertEquals("12 photos", albumLine(doc.albums[0]))
        assertEquals("1 photo · only me", albumLine(doc.albums[1]))
        assertEquals("everyone at home", albumWho(doc.albums[0]))
        assertTrue(albumWho(doc.albums[1]).startsWith("only you see this album"))
        assertEquals("b.jpg", doc.albums[0].cover!!.toItem().path)
        // A shared screen or a phone that is nobody's: every flag false, nothing to change.
        val looking = json("""{"albums":[{"id":1,"name":"Beach","count":3}],"can_create":false,"can_make_private":false}""")
            .decode<PhotoAlbums>()
        assertFalse(looking.can_create)
        assertFalse(looking.albums.single().can_edit)
        assertFalse(looking.albums.single().can_change_items)
        assertEquals(emptyList<PhotoAlbum>(), albumsToAddTo(looking))
        assertEquals(emptyList<PhotoAlbum>(), albumsToAddTo(null))
    }

    @Test fun thePrivateChoiceHasTheOwnersExactWords() {
        assertEquals("Only me (the photos stay in Pictures for everyone)", PRIVATE_ALBUM_LABEL)
        assertEquals("Delete the album “Beach”?", deleteAlbumTitle("Beach"))
        assertEquals("Only the album goes. The photos stay in Pictures and in their other albums.", DELETE_ALBUM_BODY)
        assertEquals("Add this photo to an album", addTitle(1))
        assertEquals("Add 3 photos to an album", addTitle(3))
        assertEquals("added to Beach", addedLine("Beach"))
        assertEquals("2 taken out of Beach", removedLine(2, "Beach"))
    }

    @Test fun albumRoutes() {
        assertEquals("/api/photos/albums/4", albumPath(4))
        assertEquals("/api/photos/albums/4/items", albumItemsPath(4))
        assertEquals("/api/photos/items/7/favorite", favoritePath(7))
        assertEquals("/api/photos/items/7/albums", itemAlbumsPath(7))
    }

    @Test fun placesAreATownAtHomeOrNoTown() {
        val doc = json("""{"places":[{"name":"Lisbon","count":40,"cover":{"id":1,"library_id":"l","path":"p.jpg","kind":"image"}}],
            "at_home":{"count":9},"no_town":2}""").decode<PhotoPlaces>()
        assertEquals("Lisbon", doc.places.single().name)
        assertEquals(9, doc.at_home!!.count)
        assertEquals(2, doc.no_town)
        assertNull(json("""{"places":[],"at_home":null,"no_town":0}""").decode<PhotoPlaces>().at_home)
        assertEquals("/api/photos/places/items?name=S%C3%A3o%20Paulo", placeItemsPath(PlaceKey.Town("São Paulo")))
        assertEquals("/api/photos/places/items?at_home=true", placeItemsPath(PlaceKey.AtHome))
        assertEquals("/api/photos/places/items?no_town=true", placeItemsPath(PlaceKey.NoTown))
        listOf(PlaceKey.Town("Lisbon"), PlaceKey.AtHome, PlaceKey.NoTown, PlaceKey.Town("home"))
            .forEach { assertEquals(it, PlaceKey.of(it.saved())) }
        assertNull(PlaceKey.of(null))
        assertEquals("At home", placeTitle(PlaceKey.AtHome))
        assertEquals("No town found", placeTitle(PlaceKey.NoTown))
    }

    @Test fun theDetailsSayWhatThisPhoneMayDo() {
        val d = json("""{"id":7,"kind":"image","understanding":{"on":true},"favorite":true,"can_like":true,
            "can_organize":true,"liked_by":[{"id":3,"name":"Sam"},{"id":5,"name":"Alex"}],
            "albums":[{"id":1,"name":"Beach","private":false}],"similar":true}""").decode<MediaDetails>()
        assertTrue(d.favorite && d.can_like && d.can_organize)
        assertEquals("Liked by Sam, Alex", likedByLine(d.liked_by))
        assertEquals("Beach", d.albums.single().name)
        assertTrue(offersSimilar(d))
        // Understanding off, a video, or the server saying no: no More like this.
        assertFalse(offersSimilar(d.copy(understanding = DetailsUnderstanding(on = false))))
        assertFalse(offersSimilar(d.copy(kind = "video")))
        assertFalse(offersSimilar(d.copy(similar = false)))
        // A shared screen: liked_by left out, every flag false.
        val shared = json("""{"id":7,"kind":"image","favorite":false,"can_like":false,"can_organize":false,"albums":[],"similar":false}""")
            .decode<MediaDetails>()
        assertFalse(shared.can_like || shared.can_organize || offersSimilar(shared))
        assertNull(likedByLine(shared.liked_by))
        assertNull(likedByLine(emptyList()))
        // A video's details (a person's page): no heart, no Add to album.
        val video = json("""{"id":8,"kind":"video","can_like":false,"can_organize":false,"similar":false}""").decode<MediaDetails>()
        assertFalse(video.can_like || video.can_organize || offersSimilar(video))
        // If the server refuses one anyway, its own words are shown.
        val refused = com.domovoi.app.net.ApiException(422, "422 Unprocessable Entity", body = "{\"detail\":\"Only photos can be hearted\"}")
        assertEquals("Only photos can be hearted", com.domovoi.app.net.failureText("Liking it", refused))
        val notInAlbums = com.domovoi.app.net.ApiException(422, "422 Unprocessable Entity", body = "{\"detail\":\"Only photos go in albums\"}")
        assertEquals("Only photos go in albums", com.domovoi.app.net.failureText("Adding to the album", notInAlbums))
        // An older server's details: none of it, so nothing is offered.
        val old = json("""{"id":7,"kind":"image"}""").decode<MediaDetails>()
        assertFalse(old.can_like || old.can_organize || old.similar)
        assertEquals("liked", heartLabel(true))
        assertEquals("like", heartLabel(false))
    }

    @Test fun moreLikeThisIsThirtyAtATimeAndSaysWhenItStopsAtThreeHundred() {
        assertEquals(30, SIMILAR_PAGE)
        assertEquals("/api/photos/items/7/similar", similarPath(7))
        val page = json("""{"id":7,"items":[{"id":8,"library_id":"l","path":"x.jpg","kind":"image","score":900}],
            "has_more":false,"next_cursor":null,"capped":true}""").toPage<MediaHit>("items")
        assertFalse(page.hasMore)
        assertTrue(similarCapped(page.extra))
        assertFalse(similarCapped(json("""{"capped":false}""") as kotlinx.serialization.json.JsonObject))
        assertFalse(similarCapped(null))
        assertEquals("That’s the 300 closest.", SIMILAR_CAPPED)
    }

    @Test fun onThisDayAndItsHomeCard() {
        val doc = json("""{"date":"2026-12-04","groups":[{"year":2023,"years_ago":3,"count":20,"title":"3 years ago · Lisbon",
            "items":[{"id":1,"library_id":"l","path":"a.jpg","kind":"image"}]}]}""").decode<PhotoMemories>()
        val g = doc.groups.single()
        assertEquals("3 years ago · Lisbon", g.title)
        assertTrue(memoryHasMore(g, g.items.size))
        assertFalse(memoryHasMore(g.copy(count = 1), 1))
        assertEquals("/api/photos/memories", memoriesPath(null))
        assertEquals("/api/photos/memories?year=2023", memoriesPath(2023))
        val on = PhotosSettings(memories_on_home = true)
        assertTrue(memoriesOnHome(on, paired = true, shared = false))
        // Never for a guest (an unpaired phone), never on a shared screen, never with the switch off.
        assertFalse(memoriesOnHome(on, paired = false, shared = false))
        assertFalse(memoriesOnHome(on, paired = true, shared = true))
        assertFalse(memoriesOnHome(PhotosSettings(), paired = true, shared = false))
        assertFalse(memoriesOnHome(null, paired = true, shared = false))
    }
}
