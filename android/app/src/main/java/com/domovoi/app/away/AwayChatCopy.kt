package com.domovoi.app.away

import com.domovoi.app.data.AtomicFiles
import com.domovoi.app.data.ServerCredentials
import com.domovoi.app.data.TokenVault
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import java.io.File
import java.io.FileOutputStream
import java.security.MessageDigest
import java.util.concurrent.ConcurrentHashMap
import javax.crypto.AEADBadTagException

/*
 * The saved copy of the away chat list (1.6.0): what the phone last read of
 * the house's chats over the away link, kept so that with no connection the
 * list still shows them, and a message can be written into one (it goes to
 * the unsent outbox, AwayKeptStore, which never sends by itself).
 *
 *  - Kept only while chat from away is set up for the house, and only from a
 *    successful away read. Each list read replaces the list (never merged;
 *    a chat no longer listed goes with its messages); a chat's
 *    messages (the newest [MAX_MESSAGES_PER_CHAT] of each chat opened, at most
 *    [MAX_CHATS_WITH_MESSAGES] chats) are replaced whenever that chat is read.
 *    The home chat's reads never fill it: the home list is the household
 *    token's or an admin's wider view, not always this device's own set.
 *  - Sealed (AES-GCM) with the same Keystore key as the unsent outbox
 *    (AwayKeptStore.KEY_ALIAS) under its own associated data, in the app's
 *    private files (filesDir/away-chats), which every backup and device
 *    transfer leaves out. One file per house, named by a hash.
 *  - Bound to its house, to the enrolment it was read under and to the
 *    signed-in person on this phone (a hash of the enrolment's keys, the
 *    house's key and the person's id, inside the sealed blob): after another
 *    enrolment or another person it is not shown, and is deleted. A change of
 *    person also wipes it at once ([followPerson]).
 *  - Wiped with the outbox's triggers (AwayLinks.onHouseGone, Prefs.onOwnerLeft)
 *    and also when the enrolment ends or the house turns chat off
 *    (AwayLinks.onEnrolmentEnded). Expires after [KEEP_DAYS] like the outbox.
 *  - The words are never logged: a log line names an exception class at most.
 */

/** What [AwayChatCopy.read] returns. [toString] never says what is in it. */
class AwayChatSnapshot(
    val savedAt: Long,
    /** The list's rows as the house sent them (`chat.list` threads). */
    val threads: List<JsonObject>,
    private val chats: List<SavedChat>,
) {
    /** The saved messages of [chatId] (oldest first) and when they were read. */
    fun messagesOf(chatId: Long): Pair<Long, List<JsonObject>>? =
        chats.firstOrNull { it.id == chatId }?.let { it.savedAt to it.messages }

    /** How many chats have messages saved. */
    val chatsWithMessages: Int get() = chats.size

    override fun toString(): String = "AwayChatSnapshot(…)"
}

@Serializable
class SavedChat(val id: Long, val savedAt: Long, val messages: List<JsonObject>)

@Serializable
private class CopyDoc(
    val house: String,
    val enrolment: String,
    val savedAt: Long,
    val threads: List<JsonObject>,
    val chats: List<SavedChat> = emptyList(),
)

class AwayChatCopy(
    private val dir: File,
    private val sealer: TokenVault.Sealer,
    /** A tag of the enrolment held for a server address now (null: none). */
    private val enrolment: (String) -> String?,
    private val clock: () -> Long = System::currentTimeMillis,
    private val log: (String) -> Unit = {},
) {
    private val json = Json { ignoreUnknownKeys = true }
    private val wiped = ConcurrentHashMap<String, Int>()

    /** Houses whose file could not be deleted: not read until it is gone. */
    private val stuck = ConcurrentHashMap.newKeySet<String>()

    /** How often [house] was wiped in this process: a read in flight across
     *  a wipe passes this to [saveList] / [saveHistory] and is refused. */
    fun wipes(house: String): Int = wiped[ServerCredentials.normalize(house)] ?: 0

    /** The list read from [house] over the away link: replaces the copy.
     *  False when nothing was kept (not set up, a wipe since [wipesSeen],
     *  the write failed). */
    @Synchronized
    fun saveList(house: String, threads: List<JsonObject>, wipesSeen: Int? = null): Boolean {
        val clean = ServerCredentials.normalize(house)
        if (clean.isBlank()) return false
        val tag = enrolment(clean) ?: return false
        if (wipesSeen != null && wipes(clean) != wipesSeen) return false
        val now = clock()
        val kept = threads.take(MAX_THREADS)
        // The list is replaced, never merged: a chat missing from it goes with
        // its messages. A chat still listed keeps the messages saved for it
        // (replaced when it is read again), within the same bounds.
        val ids = kept.mapNotNull { idOf(it) }.toSet()
        val old = load(clean, tag)?.chats.orEmpty().filter { it.id in ids && now - it.savedAt < KEEP_MS }
        return write(clean, CopyDoc(clean, tag, now, kept, old))
    }

    /** The newest messages of [chatId], read over the away link: replace that
     *  chat's saved ones. Only for a chat in the saved list. */
    @Synchronized
    fun saveHistory(house: String, chatId: Long, messages: List<JsonObject>, wipesSeen: Int? = null): Boolean {
        val clean = ServerCredentials.normalize(house)
        if (clean.isBlank()) return false
        val tag = enrolment(clean) ?: return false
        if (wipesSeen != null && wipes(clean) != wipesSeen) return false
        val doc = load(clean, tag) ?: return false
        if (doc.threads.none { idOf(it) == chatId }) return false
        var chats = doc.chats.filter { it.id != chatId } +
            SavedChat(chatId, clock(), messages.takeLast(MAX_MESSAGES_PER_CHAT))
        // Oldest read first goes, by count and by size.
        chats = chats.sortedBy { it.savedAt }
        while (chats.size > MAX_CHATS_WITH_MESSAGES || (chats.size > 1 && size(chats) > MAX_TOTAL_CHARS)) {
            chats = chats.drop(1)
        }
        return write(clean, CopyDoc(clean, tag, doc.savedAt, doc.threads, chats))
    }

    /** The copy for [house], or null: none, expired, another enrolment's
     *  (deleted), or it can't be opened (deleted if it never can be). */
    @Synchronized
    fun read(house: String): AwayChatSnapshot? {
        val clean = ServerCredentials.normalize(house)
        if (clean.isBlank()) return null
        val tag = enrolment(clean)
        val doc = load(clean, tag) ?: return null
        val now = clock()
        return AwayChatSnapshot(
            doc.savedAt.coerceAtMost(now),
            doc.threads,
            doc.chats.filter { now - it.savedAt < KEEP_MS },
        )
    }

    /** Everything kept for [house] goes, at once, on the caller's thread (a
     *  file delete: no Keystore call). A file that can't be deleted is not
     *  read again, and the next wipe or [purge] tries again. */
    fun forget(house: String) {
        val clean = ServerCredentials.normalize(house)
        wiped.merge(clean, 1, Int::plus)
        synchronized(this) { delete(clean) }
    }

    /** At app start: drops copies that expired, or whose enrolment is gone. */
    @Synchronized
    fun purge() {
        for (f in dir.listFiles().orEmpty()) {
            if (f.name.endsWith(".tmp")) {
                f.delete()
                continue
            }
            if (!f.name.startsWith(PREFIX)) continue
            val doc = openFile(f)
            val tag = doc?.let { enrolment(it.house) }
            if (doc == null || tag == null || tag != doc.enrolment || clock() - doc.savedAt >= KEEP_MS) f.delete()
        }
    }

    private fun idOf(o: JsonObject): Long? = (o["id"] as? kotlinx.serialization.json.JsonPrimitive)?.content?.toLongOrNull()

    private fun size(chats: List<SavedChat>): Long = chats.sumOf { c -> c.messages.sumOf { it.toString().length.toLong() } }

    /** The doc for [house] if it is this house's, this enrolment's [tag] and fresh. */
    private fun load(house: String, tag: String?): CopyDoc? {
        if (house in stuck) {
            delete(house)
            if (house in stuck) return null
        }
        val f = fileOf(house)
        if (!f.exists()) return null
        val doc = openFile(f)
        val ok = doc != null && tag != null && doc.house == house && doc.enrolment == tag &&
            clock() - doc.savedAt < KEEP_MS
        if (!ok) f.delete()
        return doc.takeIf { ok }
    }

    private fun openFile(f: File): CopyDoc? = try {
        json.decodeFromString(CopyDoc.serializer(), String(sealer.open(f.readBytes()), Charsets.UTF_8))
    } catch (e: AEADBadTagException) {
        f.delete()
        null
    } catch (e: IllegalArgumentException) {
        // A cut-off blob or one that isn't ours (SerializationException is one).
        f.delete()
        null
    } catch (e: Exception) {
        log("away chat copy: could not open it (${e.javaClass.simpleName})")
        null
    }

    private fun write(house: String, doc: CopyDoc): Boolean = try {
        dir.mkdirs()
        val target = fileOf(house)
        val tmp = File(dir, target.name + ".tmp")
        FileOutputStream(tmp).use {
            it.write(sealer.seal(json.encodeToString(CopyDoc.serializer(), doc).toByteArray(Charsets.UTF_8)))
            it.fd.sync()
        }
        AtomicFiles.replace(tmp, target)
        true
    } catch (e: Exception) {
        log("away chat copy: could not write it (${e.javaClass.simpleName})")
        false
    }

    private fun delete(house: String) {
        val f = fileOf(house)
        val gone = (!f.exists() || f.delete() || !f.exists()) &&
            File(dir, f.name + ".tmp").let { !it.exists() || it.delete() }
        if (gone) stuck.remove(house) else {
            stuck.add(house)
            log("away chat copy: a wipe could not delete the file")
        }
    }

    private fun fileOf(house: String) = File(dir, PREFIX + MessageDigest.getInstance("SHA-256")
        .digest(house.toByteArray(Charsets.UTF_8)).joinToString("") { "%02x".format(it) })

    companion object {
        /** As long as the unsent outbox keeps a message. */
        const val KEEP_DAYS = AwayKeptStore.KEEP_DAYS
        const val KEEP_MS = AwayKeptStore.KEEP_MS

        /** The newest messages of a chat that are kept. */
        const val MAX_MESSAGES_PER_CHAT = 30

        /** Chats whose messages are kept (the ones read last). */
        const val MAX_CHATS_WITH_MESSAGES = 20

        /** The listed chats kept (the house's list is newest first). */
        const val MAX_THREADS = 200

        /** All saved messages together, as JSON characters. */
        const val MAX_TOTAL_CHARS = 600_000L

        const val DIR = "away-chats"
        val AAD: ByteArray = "domovoi-away-chats-v1".toByteArray(Charsets.UTF_8)
        private const val PREFIX = "chats-"

        /** What the copy is bound to: the enrolment's keys and the house's
         *  key and the signed-in person, hashed. A new enrolment (any wipe of the old one) is another tag. */
        fun enrolmentTag(e: AwayEnrolment, personId: Long?): String = MessageDigest.getInstance("SHA-256")
            .digest("domovoi-away-chats-tag|${e.noisePrivate}|${e.torPrivate}|${e.houseNoisePub}|${e.onion}|${personId ?: "-"}".toByteArray(Charsets.UTF_8))
            .joinToString("") { "%02x".format(it) }
    }
}

/** Wipes [this] whenever the signed-in person on the phone changes: another
 *  person picked, signed out ("not me"), claimed for the first time, or the
 *  house moving or releasing the phone (net/PersonScope.kt: [PersonScope.Key.personId]). */
fun AwayChatCopy.followPerson(scope: com.domovoi.app.net.PersonScope) {
    scope.onChange { old, new ->
        if (old.personId != new.personId) {
            forget(old.server)
            forget(new.server)
        }
    }
}
