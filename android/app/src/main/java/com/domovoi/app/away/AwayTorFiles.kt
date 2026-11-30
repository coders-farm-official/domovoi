package com.domovoi.app.away

import java.io.File

/**
 * Away chat's Tor folders in the app's files (filesDir/away-tor, laid out
 * by ArtiTransport): `auth` holds the client-auth private key in plain text
 * while Tor runs, `state` and `cache` are Tor's own.
 *
 * ArtiTransport deletes the key file when Tor stops, but a process killed
 * while Tor ran leaves it behind, and forgetting a server reaches only an
 * away session that already exists (AppContainer.away is built on first
 * use). So the app also clears it from outside any session (R7-TOR-3):
 * at start, before a session can exist, and whenever away chat's keys for a
 * server go (data/Prefs.kt forgetAway). When the last enrolment goes,
 * Tor's state and cache go too: nothing on the phone uses them any more.
 */
object AwayTorFiles {
    const val ROOT = "away-tor"

    private fun root(filesDir: File) = File(filesDir, ROOT)

    /** Delete the client-auth key folder. True when nothing is left of it. */
    fun clearAuth(filesDir: File): Boolean {
        val auth = File(root(filesDir), "auth")
        if (auth.exists()) auth.deleteRecursively()
        return !auth.exists()
    }

    /** A v3 onion's name as `.auth_private` files are named: 56 base32. */
    private val ONION_HOST = Regex("^[a-z2-7]{56}$")

    /**
     * Delete ONE enrolment's client-auth key file ([onionHost]), and the
     * folder only when no key file is left in it (R7F-ANDROID-ID-4: another
     * house's running away chat keeps its own). A name that isn't an onion
     * names no file: the whole folder goes instead, as before. True when
     * that key file is gone.
     */
    fun clearAuthFor(filesDir: File, onionHost: String?): Boolean {
        val host = onionHost?.lowercase()?.takeIf { ONION_HOST.matches(it) } ?: return clearAuth(filesDir)
        val auth = File(root(filesDir), "auth")
        val key = File(auth, "$host.auth_private")
        if (key.exists()) key.delete()
        if (auth.isDirectory && auth.listFiles().isNullOrEmpty()) auth.delete()
        return !key.exists()
    }

    /** Delete everything Tor kept: the key folder, its state and its cache.
     *  For when no enrolment is left on the phone. */
    fun clearAll(filesDir: File): Boolean {
        val root = root(filesDir)
        clearAuth(filesDir)
        if (root.exists()) root.deleteRecursively()
        return !root.exists()
    }
}
