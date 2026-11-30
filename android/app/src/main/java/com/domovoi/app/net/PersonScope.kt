package com.domovoi.app.net

import androidx.compose.runtime.mutableLongStateOf
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import java.security.MessageDigest
import java.util.concurrent.CopyOnWriteArrayList

/**
 * Who this phone's requests are made AS, and the one place that says it
 * changed (privacy fix, 2026-11-29).
 *
 * The bug it ends: after "this is not me" in Settings → People, Chat still
 * showed the person's private chats for a few seconds, because what the app
 * had read for them was still in memory. The rule now: data read under one
 * identity is never shown under another, not even for a frame.
 *
 * The identity ([Key]) is everything the server tells people apart by on
 * the ACTIVE server: its address, this phone's device id there, the
 * household token (and whether the server refused it), the device key,
 * whose phone the server says this is (`owner_person_id`), whether it
 * called this phone a shared screen, and room mode (no household token at
 * all). Prefs computes it after every change to any of those and calls
 * [update]; when it differs:
 *
 *  1. [generation] goes up, at once, on the calling thread;
 *  2. every clear registered with [onChange] runs, synchronously, before
 *     [update] returns (away chat's state, the state socket, help
 *     notifications, image and file caches: AppContainer wires them);
 *  3. the screens see it in the same frame ([observed] is Compose state):
 *     `rememberApi` drops what it holds and reads again, and the workspace's
 *     screens are rebuilt from nothing (`ForgetOnIdentityChange`), so open
 *     chats, their history, drafts and search results go with them;
 *  4. a read that was on its way under the old identity cannot land: its
 *     caller took a [ticket] and checks [isCurrent] when the answer comes
 *     ([ApiClient] throws [IdentityChangedException] for a GET that
 *     straddled the change; `rememberApi` drops a stale answer).
 *
 * Pure Kotlin (plus one Compose state cell) so the rules are unit-tested.
 */
class PersonScope(initial: Key = Key.NONE, private val log: (String) -> Unit = {}) {

    /**
     * One identity. Secrets (the token, the device key) are kept only as a
     * short SHA-256 digest: enough to tell two apart, nothing to leak if
     * the key is ever logged.
     */
    data class Key(
        val server: String,
        val deviceId: String,
        val tokenDigest: String,
        val tokenRefused: Boolean,
        val deviceKeyDigest: String,
        val personId: Long?,
        val sharedScreen: Boolean,
        val roomMode: Boolean,
    ) {
        /** The person's name as the server last gave it, for the words of
         *  the refresh ("Clearing <name>'s things from this phone…"). Not
         *  part of the identity: a rename is not a change of person. */
        var personName: String = ""
            private set

        companion object {
            val NONE = Key("", "", "", false, "", null, false, false)

            fun of(
                server: String,
                deviceId: String,
                token: String?,
                tokenRefused: Boolean,
                deviceKey: String?,
                personId: Long?,
                sharedScreen: Boolean,
                roomMode: Boolean,
                personName: String = "",
            ): Key = Key(
                server = server,
                deviceId = deviceId,
                tokenDigest = digest(token),
                tokenRefused = tokenRefused,
                deviceKeyDigest = digest(deviceKey),
                personId = personId,
                sharedScreen = sharedScreen,
                roomMode = roomMode,
            ).also { it.personName = personName }

            internal fun digest(secret: String?): String {
                val s = secret?.trim().orEmpty()
                if (s.isEmpty()) return ""
                val bytes = MessageDigest.getInstance("SHA-256").digest(s.toByteArray(Charsets.UTF_8))
                return bytes.take(8).joinToString("") { "%02x".format(it) }
            }
        }
    }

    @Volatile
    var key: Key = initial
        private set

    /** Both counters start from a number drawn once per process, never 0:
     *  state saved by one process (a screen's saved instance, say) can't
     *  be restored into another identity that happens to be at the same
     *  generation. */
    private val _generation = MutableStateFlow(PROCESS_START)

    /** Bumped on every identity change; the latest value, from any thread. */
    val generation: StateFlow<Long> = _generation

    private val observedCell = mutableLongStateOf(PROCESS_START)

    /** [generation] as Compose state: a composable that reads it is
     *  recomposed in the frame after a change. */
    val observed: Long get() = observedCell.longValue

    private val personCell = mutableLongStateOf(PROCESS_START)

    /** Bumped only when the phone stops being a person's on the same
     *  server ([personLeft]: "not me", or someone else's now), as Compose
     *  state: what even Settings is rebuilt on (behind the blocking
     *  refresh), where every other change leaves it as it is. */
    val personObserved: Long get() = personCell.longValue

    private val clears = CopyOnWriteArrayList<(Key, Key) -> Unit>()

    /** Run [clear] (old key, new key) on every identity change, on the
     *  thread that made it, before [update] returns. Keep it quick and
     *  thread-safe; slow work (disk) goes to a background thread. */
    fun onChange(clear: (old: Key, new: Key) -> Unit) {
        clears += clear
    }

    /**
     * The identity is [next] now. Returns true when it changed (and
     * everything above happened), false when it is the same one.
     */
    fun update(next: Key): Boolean = update { next }

    /**
     * [update] with the identity read by [read] INSIDE the lock that compares
     * and swaps it: two writers on two threads can't each read, then land
     * the older identity last. [read] must take no lock of its own that a
     * writer may hold while it calls this. The clears run outside the lock.
     */
    fun update(read: () -> Key): Boolean {
        val old: Key
        val next: Key
        synchronized(this) {
            next = read()
            if (next == key) return false
            old = key
            key = next
            _generation.value = _generation.value + 1
        }
        log("identity changed (${describe(old, next)}); per-person data cleared")
        for (clear in clears) {
            try {
                clear(old, next)
            } catch (e: Exception) {
                log("a clear failed: ${e.javaClass.simpleName}")
            }
        }
        if (refreshes(old, next)) personCell.longValue = personCell.longValue + 1
        observedCell.longValue = _generation.value
        return true
    }

    /**
     * The identity is the same, but what was read for it may not be (the
     * house said whose this phone is changed, and asking it again takes a
     * moment): [generation] moves and every clear runs with the key as it
     * is, so the screens read again. No blocking refresh (old == new).
     */
    fun invalidate() {
        val now: Key
        synchronized(this) {
            now = key
            _generation.value = _generation.value + 1
        }
        log("identity unchanged; per-person data read again")
        for (clear in clears) {
            try {
                clear(now, now)
            } catch (e: Exception) {
                log("a clear failed: ${e.javaClass.simpleName}")
            }
        }
        observedCell.longValue = _generation.value
    }

    companion object {
        /** Where this process's counters start ([generation]). */
        internal val PROCESS_START: Long = (java.security.SecureRandom().nextLong() ushr 2) + 1

        /** The phone stopped being a person's on the server it stays on:
         *  "not me", or claimed as (or set by an admin to) someone else, or
         *  released by the house. A first claim on a phone that was nobody's
         *  is not one (nothing personal is there to clear). What ends the
         *  admin sign-in (owner decision), and the heart of [refreshes]. */
        fun personLeft(old: Key, new: Key): Boolean =
            old.server.isNotBlank() && old.server == new.server && old.personId != null && old.personId != new.personId

        /**
         * What the FULL blocking refresh is for ([PersonRefresh]: screens,
         * Settings included, rebuilt; the player's server media and session
         * dropped), on the server the phone stays on, however the change
         * arrived (a claim here, a registration answer, the house's event):
         * a person left ([personLeft]); an admin marked the phone a shared
         * screen; or the phone started fresh there under a new device id.
         */
        fun refreshes(old: Key, new: Key): Boolean {
            if (old.server.isBlank() || old.server != new.server) return false
            return personLeft(old, new) ||
                (!old.sharedScreen && new.sharedScreen) ||
                (old.deviceId.isNotBlank() && old.deviceId != new.deviceId)
        }
    }

    /** What a request started now carries, to check when its answer lands. */
    fun ticket(): Long = _generation.value

    /** Whether an answer for [ticket] may still be shown. */
    fun isCurrent(ticket: Long): Boolean = _generation.value == ticket

    private fun describe(old: Key, new: Key): String = buildList {
        if (old.server != new.server) add("server")
        if (old.deviceId != new.deviceId) add("device id")
        if (old.tokenDigest != new.tokenDigest || old.tokenRefused != new.tokenRefused) add("household token")
        if (old.deviceKeyDigest != new.deviceKeyDigest) add("device key")
        if (old.personId != new.personId) add("person")
        if (old.sharedScreen != new.sharedScreen) add("shared screen")
        if (old.roomMode != new.roomMode) add("room mode")
    }.joinToString(", ")
}

/** A read that was on its way when the phone's identity changed (a claim,
 *  "not me", a switch, an unpair): its answer belongs to the old identity
 *  and is dropped ([PersonScope]). An IOException, so every caller's
 *  failure path applies; screens built for the new identity never see it. */
class IdentityChangedException : java.io.IOException("who this phone is changed while this was loading; dropped")

/**
 * The files the app keeps in its cache folder that came from (or go to) a
 * person's own chats and files on the server: the documents a chat opened
 * (`chat-docs/`, uploads on their way included), drafts and documents
 * exported to share (`drafts-share/`, `docs-share/`) and server files
 * opened in another app ([ServerFileTransfer.OPEN_DIR]). Deleted when who
 * the phone is changes ([PersonScope]); the phone's own chats, books and
 * downloads are the phone's, and stay.
 */
object PersonFiles {
    val FOLDERS: List<String> = listOf("chat-docs", "drafts-share", "docs-share", ServerFileTransfer.OPEN_DIR)

    /** Delete [FOLDERS] under [cacheDir]. Blocking: call off the main thread. */
    fun clear(cacheDir: java.io.File) {
        for (name in FOLDERS) runCatching { java.io.File(cacheDir, name).deleteRecursively() }
    }
}

/**
 * The blocking refresh (owner decision core-0133): when the phone stops
 * being a person's ([PersonScope.personLeft]), a screen that takes every
 * touch ([line], drawn by the shell) stays up until every screen and cache
 * is rebuilt for the new state ([rebuild]). A claim made on this phone puts
 * it up BEFORE the change ([around]); a change that comes from elsewhere
 * (an admin, the house's `device_owner_changed`) puts it up in the same
 * call that made the change ([onIdentityChange]).
 */
class PersonRefresh(
    private val person: PersonScope,
    private val launch: (suspend () -> Unit) -> Unit,
    /** Before a change made here (after the person confirmed), once the
     *  screen is up: the player stops and what it played goes up as the
     *  person's it was (their book's place, their last song), while the
     *  phone is still theirs. */
    private val settle: suspend () -> Unit = {},
    private val rebuild: suspend () -> Unit,
) {
    private val _line = MutableStateFlow<String?>(null)

    /** The words while it runs ("Clearing Sam's things from this phone…"),
     *  null otherwise. */
    val line: StateFlow<String?> = _line

    /** Claims made here, in flight ([around]). */
    private val explicit = java.util.concurrent.atomic.AtomicInteger(0)

    /** Refreshes running, of either kind: the screen comes down when the
     *  last one ends (two changes in a row, a shared-screen mark and the
     *  person it drops, never take it down under the other). */
    private val running = java.util.concurrent.atomic.AtomicInteger(0)

    private fun begin(name: String) {
        running.incrementAndGet()
        _line.value = clearingText(name)
    }

    private fun end() {
        if (running.decrementAndGet() == 0) _line.value = null
    }

    /** [settle], whose failure never holds up the change. */
    private suspend fun settleQuietly() {
        try {
            settle()
        } catch (e: kotlinx.coroutines.CancellationException) {
            throw e
        } catch (_: Exception) {
        }
    }

    /** The identity hook's part: a change that needs the refresh
     *  ([PersonScope.refreshes]) without a claim made here. */
    fun onIdentityChange(old: PersonScope.Key, new: PersonScope.Key) {
        if (!PersonScope.refreshes(old, new) || explicit.get() > 0) return
        begin(old.personName)
        // No settle: the change already happened elsewhere, so whatever is
        // sent now would be the new owner's (the player's server media goes
        // in the rebuild).
        launch {
            try {
                rebuild()
            } finally {
                end()
            }
        }
    }

    /**
     * A change made here that may end the phone being [name]'s (a claim,
     * "Start fresh"): the screen goes up first, the player [settle]s, [change]
     * runs, and when it changed who the phone is, [rebuild] runs before the
     * screen comes down. Run it in a scope that outlives the screens (they
     * are rebuilt behind it).
     */
    suspend fun <T> around(name: String, change: suspend () -> T): T {
        explicit.incrementAndGet()
        begin(name)
        try {
            settleQuietly()
            val before = person.generation.value
            val result = change()
            if (person.generation.value != before) rebuild()
            return result
        } finally {
            explicit.decrementAndGet()
            end()
        }
    }

    companion object {
        /** The words (the iPhone says the same). */
        fun clearingText(name: String): String =
            if (name.isBlank()) "Clearing their things from this phone…" else "Clearing $name's things from this phone…"
    }
}
