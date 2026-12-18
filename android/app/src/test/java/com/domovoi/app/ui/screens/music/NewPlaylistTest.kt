package com.domovoi.app.ui.screens.music

import com.domovoi.app.net.ApiException
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.IOException

/** The Playlists tab's "new playlist" (the web's PlaylistsTab form, F-021). */
class NewPlaylistTest {

    @Test fun theFormPostsWhatTheWebPosts() {
        // The web's playlistFields: a trimmed name, the optional fields trimmed or null.
        assertEquals(
            JsonObject(
                mapOf(
                    "name" to JsonPrimitive("Road trip"),
                    "description" to JsonPrimitive("for the car"),
                    "cover_emoji" to JsonPrimitive("🚗"),
                ),
            ),
            newPlaylistBody("  Road trip ", " for the car ", " 🚗 "),
        )
        assertEquals(
            JsonObject(mapOf("name" to JsonPrimitive("Quiet"), "description" to JsonNull, "cover_emoji" to JsonNull)),
            newPlaylistBody("Quiet", "  ", ""),
        )
        // No name, nothing sent.
        assertNull(newPlaylistBody("   ", "x", "y"))
        // The server's limits.
        val long = newPlaylistBody("n".repeat(200), "d".repeat(600), "abcdef")!!
        assertEquals(PLAYLIST_NAME_MAX, (long["name"] as JsonPrimitive).content.length)
        assertEquals(PLAYLIST_DESCRIPTION_MAX, (long["description"] as JsonPrimitive).content.length)
        assertEquals(PLAYLIST_EMOJI_MAX, (long["cover_emoji"] as JsonPrimitive).content.length)
    }

    @Test fun aTakenNameAndOfflineAreSaidPlainly() {
        val taken = ApiException(409, "409 Conflict", body = """{"detail":"playlist named 'Road trip' already exists (id=4)"}""")
        assertEquals("There’s already a playlist called “Road trip”. Pick another name.", createPlaylistErrorText(taken, " Road trip "))
        // Offline: never silent, and never blamed on the server.
        assertEquals("Creating the playlist failed (offline?)", createPlaylistErrorText(IOException("timeout"), "x"))
        // Any other refusal: the server's own sentence.
        val refused = ApiException(400, "400 Bad Request", body = """{"detail":"cover_color must be a color value (hex, rgb(), oklch())"}""")
        assertEquals("cover_color must be a color value (hex, rgb(), oklch())", createPlaylistErrorText(refused, "x"))
    }

    @Test fun theToolbarAndTheEmptyHint() {
        assertEquals("0 playlists", playlistsCount(0))
        assertEquals("1 playlist", playlistsCount(1))
        assertEquals("3 playlists", playlistsCount(3))
        // The button leads; the old ways to start one are still named.
        assertTrue(PLAYLISTS_EMPTY_HINT.startsWith("create one above"))
        assertTrue(PLAYLISTS_EMPTY_HINT.contains("+ on a library row"))
        assertTrue(PLAYLISTS_EMPTY_HINT.contains("make a new playlist called X"))
    }
}
