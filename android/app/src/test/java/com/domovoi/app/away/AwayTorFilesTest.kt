package com.domovoi.app.away

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File

/**
 * R7-TOR-3: Tor's client-auth key file (plain text) is cleared from outside
 * any away session, at start and when away keys go; Tor's state and cache
 * go once no enrolment is left.
 */
class AwayTorFilesTest {
    @get:Rule val tmp = TemporaryFolder()

    private val onion = "a".repeat(56)

    /** The folders as ArtiTransport leaves them after a process kill. */
    private fun leftBehind(files: File): Triple<File, File, File> {
        val root = File(files, "away-tor")
        val key = File(root, "auth/$onion.auth_private").apply { parentFile!!.mkdirs(); writeText("$onion:descriptor:x25519:SECRET") }
        val state = File(root, "state/state.json").apply { parentFile!!.mkdirs(); writeText("{}") }
        val cache = File(root, "cache/consensus").apply { parentFile!!.mkdirs(); writeText("c") }
        return Triple(key, state, cache)
    }

    @Test fun theKeyFolderGoesAndTorsOwnFoldersStay() {
        val files = tmp.newFolder("files")
        val (key, state, cache) = leftBehind(files)
        assertTrue(AwayTorFiles.clearAuth(files))
        assertFalse(key.exists())
        assertFalse(File(files, "away-tor/auth").exists())
        assertTrue("a warm start keeps Tor's state", state.exists())
        assertTrue(cache.exists())
    }

    @Test fun withNoEnrolmentLeftEverythingGoes() {
        val files = tmp.newFolder("files")
        val (key, state, cache) = leftBehind(files)
        val other = File(files, "listens-outbox.json").apply { writeText("[]") }
        assertTrue(AwayTorFiles.clearAll(files))
        assertFalse(key.exists())
        assertFalse(state.exists())
        assertFalse(cache.exists())
        assertFalse(File(files, "away-tor").exists())
        assertTrue("nothing else in the app's files", other.exists())
    }

    @Test fun forgettingOneHouseClearsOnlyItsKeyFile() {
        // R7F-ANDROID-ID-4: another house's running away chat keeps its own.
        val files = tmp.newFolder("files")
        val (mine, _, _) = leftBehind(files)
        val other = "b".repeat(56)
        val theirs = File(files, "away-tor/auth/$other.auth_private").apply { writeText("$other:descriptor:x25519:S") }
        assertTrue(AwayTorFiles.clearAuthFor(files, onion))
        assertFalse(mine.exists())
        assertTrue("the other house's key stays", theirs.exists())
        // The last one: the folder goes with it.
        assertTrue(AwayTorFiles.clearAuthFor(files, other.uppercase()))
        assertFalse(File(files, "away-tor/auth").exists())
        // A name that isn't an onion names no file: the whole folder, as before.
        leftBehind(files)
        assertTrue(AwayTorFiles.clearAuthFor(files, "../../etc"))
        assertFalse(File(files, "away-tor/auth").exists())
        val prefs = listOf("src/main/java", "app/src/main/java").map(::File).first { it.isDirectory }
            .resolve("com/domovoi/app/data/Prefs.kt").readText()
        assertTrue(prefs.contains("AwayTorFiles.clearAuthFor(files, gone?.onionHost)"))
    }

    @Test fun nothingThereIsFine() {
        val files = tmp.newFolder("files")
        assertTrue(AwayTorFiles.clearAuth(files))
        assertTrue(AwayTorFiles.clearAll(files))
    }
}
