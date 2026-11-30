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

    @Test fun nothingThereIsFine() {
        val files = tmp.newFolder("files")
        assertTrue(AwayTorFiles.clearAuth(files))
        assertTrue(AwayTorFiles.clearAll(files))
    }
}
