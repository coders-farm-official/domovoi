package com.domovoi.app.alerts

import android.content.Context
import com.domovoi.app.net.ApiClient
import com.domovoi.app.net.DomovoiJson
import com.domovoi.app.player.ServerScope
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.serialization.Serializable
import kotlinx.serialization.builtins.ListSerializer
import java.net.URLEncoder

/*
 * Announcements held for a room's call (the announce answer's `held`): each
 * ref is kept until the server says how it ended. One it says was not said
 * stays on screen, in the server's own words, until dismissed. Kept on the
 * phone, so closing a screen or the app does not lose it (for a day, as the
 * dashboard keeps them). Asked only while the app is on screen
 * (ui/shell/HeldAnnouncementNotice.kt).
 */

/** One held line: the server's [ref], the server it came from, when it was
 *  sent, and, once it was not said, the server's [notice]. */
@Serializable
data class HeldLine(
    val ref: String,
    val address: String? = null,
    val fingerprint: String? = null,
    val sentAt: Long,
    val notice: String? = null,
    /** Whose phone this was when it was sent: only they are told. */
    val owner: Long? = null,
    /** Saved before lines had an owner: shown to whoever has the phone. */
    val unowned: Boolean = false,
) {
    fun isFrom(server: ServerScope): Boolean = ServerScope(address, fingerprint).isSameServer(server)
}

@Serializable
internal data class HeldAnswer(val ref: String = "", val state: String = "", val notice: String? = null)

@Serializable
internal data class HeldAnswers(val announcements: List<HeldAnswer> = emptyList())

class HeldAnnouncements(
    private val load: () -> String?,
    private val save: (String) -> Unit,
    private val now: () -> Long = System::currentTimeMillis,
    /** True once, on the first start of an app that keeps owners: what is
     *  saved was written by one that didn't. */
    fromBeforeOwners: Boolean = false,
) {
    private val list = ListSerializer(HeldLine.serializer())
    private val _lines = MutableStateFlow(
        load()?.let { runCatching { DomovoiJson.decodeFromString(list, it) }.getOrNull() }.orEmpty(),
    )
    val lines: StateFlow<List<HeldLine>> = _lines

    @Synchronized
    private fun set(next: List<HeldLine>) {
        if (next == _lines.value) return
        _lines.value = next
        save(DomovoiJson.encodeToString(list, next))
    }

    init {
        if (fromBeforeOwners) set(_lines.value.map { if (it.owner == null) it.copy(unowned = true) else it })
    }

    /** The refs an announce to [server] answered with (none from an older
     *  server). */
    @Synchronized
    fun add(server: ServerScope, refs: Collection<String>, owner: Long? = null) {
        val at = now()
        val fresh = refs.filter { it.isNotBlank() && it.length <= MAX_REF_LENGTH }
            .distinct()
            .map { HeldLine(it, server.address, server.fingerprint, at, owner = owner) }
        if (fresh.isEmpty()) return
        set((_lines.value.filterNot { old -> fresh.any { it.ref == old.ref } } + fresh).takeLast(MAX_LINES))
    }

    /** [server]'s refs still to be asked about; ones a day old are dropped. */
    @Synchronized
    fun waiting(server: ServerScope): List<String> {
        set(_lines.value.filterNot { it.notice == null && now() - it.sentAt > KEEP_MS })
        return _lines.value.filter { it.notice == null && it.isFrom(server) }.map { it.ref }
    }

    /** Some line of [server]'s can still be waiting on its call: the server
     *  holds one 30 minutes, so past that (and a margin) there is no reason
     *  to keep asking; an older ref is asked once when the app comes back. */
    fun keepAsking(server: ServerScope): Boolean =
        _lines.value.any { it.notice == null && it.isFrom(server) && now() - it.sentAt < ASK_FOR_MS }

    /** The oldest of [server]'s notices for [owner] not yet dismissed. */
    fun notice(lines: List<HeldLine>, server: ServerScope, owner: Long? = null): HeldLine? =
        lines.firstOrNull { it.notice != null && (it.owner == owner || it.unowned) && it.isFrom(server) }

    fun dismiss(ref: String) = synchronized(this) { set(_lines.value.filterNot { it.ref == ref }) }

    /** Any state but `waiting` ends a ref; `not_said` leaves its notice. */
    @Synchronized
    internal fun apply(answers: List<HeldAnswer>) {
        val by = answers.associateBy { it.ref }
        set(
            _lines.value.mapNotNull { line ->
                val a = by[line.ref]
                when {
                    a == null || line.notice != null || a.state == "waiting" -> line
                    a.state == "not_said" && !a.notice.isNullOrBlank() -> line.copy(notice = a.notice)
                    else -> null
                }
            },
        )
    }

    /** One ask of [server] at [url]; a failure keeps every ref for the next. */
    suspend fun poll(api: ApiClient, url: String, server: ServerScope) {
        val refs = waiting(server)
        if (refs.isEmpty()) return
        val query = refs.joinToString("&") { "ref=" + URLEncoder.encode(it, "UTF-8") }
        try {
            val got = api.getUntracked("/api/satellites/announcements/held?$query", onlyTo = url)
            apply(DomovoiJson.decodeFromJsonElement(HeldAnswers.serializer(), got).announcements)
        } catch (e: CancellationException) {
            throw e
        } catch (_: Exception) {
            // Unreachable, signed out, or the app moved to another server.
        }
    }

    companion object {
        const val POLL_MS = 15_000L
        /** The server's 30-minute hold, plus a margin. */
        const val ASK_FOR_MS = 35 * 60_000L
        const val KEEP_MS = 24 * 60 * 60_000L
        /** As many as the dashboard keeps (one ask takes up to 50). */
        const val MAX_LINES = 20
        private const val MAX_REF_LENGTH = 128

        fun forApp(context: Context): HeldAnnouncements {
            val prefs = context.applicationContext.getSharedPreferences("held_announcements", Context.MODE_PRIVATE)
            val held = HeldAnnouncements(
                load = { prefs.getString("lines", null) },
                save = { prefs.edit().putString("lines", it).apply() },
                fromBeforeOwners = !prefs.getBoolean("owners_kept", false),
            )
            prefs.edit().putBoolean("owners_kept", true).apply()
            return held
        }
    }
}
