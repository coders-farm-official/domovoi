package com.domovoi.app.away

import com.domovoi.app.data.AtomicFiles
import com.domovoi.app.data.ServerCredentials
import com.domovoi.app.data.TokenVault
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import java.io.File
import java.io.FileOutputStream
import java.security.MessageDigest
import java.util.concurrent.ConcurrentHashMap
import javax.crypto.AEADBadTagException

/*
 * The saved copy of the away chat list (1.6.0): what the phone last read of
 * the house's chats over the away link, kept so that with no connection the
 * list still shows them, and a message can be written into one (it goes to
 * the unsent outbox, AwayKeptStore).
 *
 *  - Kept only while chat from away is set up for the house, and only from a
 *    successful away read. Each list read replaces the list (never merged: a
 *    chat no longer listed goes with its messages); a chat still listed
 *    keeps the messages saved for it until that chat is read again. A chat's
 *    messages are the newest [MAX_MESSAGES_PER_CHAT] of each chat opened, at
 *    most [MAX_CHATS_WITH_MESSAGES] chats, each message clipped to
 *    [MAX_MESSAGE_CHARS], all of it within [MAX_TOTAL_CHARS]. The home chat's
 *    reads never fill it: the home list is the household token's or an
 *    admin's wider view, not always this device's own set.
 *  - Sealed (AES-GCM) with the same Keystore key as the unsent outbox
 *    (AwayKeptStore.KEY_ALIAS) under its own associated data, in the app's
 *    private files (filesDir/away-chats), which every backup and device
 *    transfer leaves out. One file per house, named by a hash.
 *  - Bound to its house, the enrolment it was read under and the signed-in
 *    person: a tag of those (see [enrolmentTag]) is part of the cipher's
 *    associated data, so a copy of another enrolment or person fails at the
 *    cipher, before any of it is parsed, and is deleted. A change of person on
 *    the same house also wipes it at once ([followPerson]).
 *  - Wiped with the outbox's triggers and when the enrolment ends or the
 *    house turns chat off. A wipe never waits: it counts at once and the
 *    delete runs in the background, and every read or save applies a wipe
 *    still waiting first. Expires after [KEEP_DAYS] like the outbox; a time
 *    in the future never counts as fresh.
 *  - Deleted only when the copy can be known to be useless (it fails the
 *    cipher or the tag, is cut off, or is expired). A Keystore that
 *    doesn't answer just now keeps the file and shows nothing this time.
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
    private val sealer: TokenVault.BoundSealer,
    /** A tag of the enrolment and person held for a server address now (null: none). */
    private val enrolment: (String) -> String?,
    private val clock: () -> Long = System::currentTimeMillis,
    private val log: (String) -> Unit = {},
    /** Runs a wipe's file work off the caller's thread (the app: IO). */
    private val background: ((() -> Unit) -> Unit) = { work -> ioScope.launch { work() } },
    private val deleter: (File) -> Boolean = File::delete,
    /** The signed-in person bound to the copy of a server address now (null: nobody). */
    private val person: (String) -> Long? = { null },
    /** The house names another person than the phone thinks it is: ask whose phone this
     *  is again (once for each such pair, so a persistent disagreement can't loop). */
    private val onPersonMismatch: (String) -> Unit = {},
) {
    private val json = Json { ignoreUnknownKeys = true }
    private val wiped = ConcurrentHashMap<String, Int>()

    private val _wipeTicks = MutableStateFlow(0)

    /** Bumped by every [forget], at once: what is on screen from the copy looks again. */
    val wipeTicks: StateFlow<Int> get() = _wipeTicks

    /** The last (said, bound) pair asked about, for each house. */
    private val askedFor = ConcurrentHashMap<String, Pair<Long?, Long?>>()

    /** Houses with a wipe asked for and not applied yet. */
    private val pendingWipe = ConcurrentHashMap.newKeySet<String>()

    /** Houses whose file could not be deleted: not read until it is gone. */
    private val stuck = ConcurrentHashMap.newKeySet<String>()

    /** How often [house] was wiped in this process: a read in flight across
     *  a wipe passes this to [saveList] / [saveHistory] and is refused. */
    fun wipes(house: String): Int = wiped[ServerCredentials.normalize(house)] ?: 0

    private sealed interface Got {
        data object None : Got
        /** There, but not readable just now (the Keystore didn't answer): left alone. */
        data object Later : Got
        class Doc(val doc: CopyDoc) : Got
    }

    /** The list read from [house] over the away link. False when nothing was
     *  kept (not set up, a wipe since [wipesSeen], the copy can't be read now,
     *  the write failed). */
    @Synchronized
    fun saveList(house: String, threads: List<JsonObject>, wipesSeen: Int? = null): Boolean {
        val clean = ServerCredentials.normalize(house)
        if (clean.isBlank()) return false
        val tag = enrolment(clean) ?: return false
        if (wipesSeen != null && wipes(clean) != wipesSeen) return false
        val now = clock()
        val kept = threads.take(MAX_THREADS).toMutableList()
        while (kept.size > 1 && sizeOf(kept, emptyList()) > MAX_TOTAL_CHARS) kept.removeAt(kept.size - 1)
        val ids = kept.mapNotNull { idOf(it) }.toSet()
        val old = when (val got = load(clean, tag, now)) {
            is Got.Doc -> got.doc.chats.filter { it.id in ids && fresh(it.savedAt, now) }
            Got.None -> emptyList()
            Got.Later -> return false
        }
        // A wipe that landed while the copy was being opened: nothing is written after it.
        if (wipesSeen != null && wipes(clean) != wipesSeen) return false
        return write(clean, tag, CopyDoc(clean, tag, now, kept, fit(kept, old)), wipesSeen)
    }

    /**
     * A complete list read, with whose chats the house says they are. When it
     * names a person (or nobody) other than the one the copy is bound to, or
     * its pages disagree, the copy is wiped first and nothing of this read is
     * kept: nothing of the old copy may show after this answer. A house that
     * doesn't say ([AwayListPerson.Absent]) changes nothing: this is [saveList].
     */
    fun saveListRead(house: String, list: AwayChatList, wipesSeen: Int? = null): Boolean =
        personAllows(ServerCredentials.normalize(house), list.person) && saveList(house, list.threads, wipesSeen)

    /**
     * Whether a read that says it is [said]'s may be kept: the one check the
     * list and a chat's history share. A different person (or nobody while one
     * is bound, or the reverse) or pages that disagree wipe the copy at once
     * and answer false; a house that doesn't say ([AwayListPerson.Absent])
     * changes nothing.
     */
    private fun personAllows(clean: String, said: AwayListPerson): Boolean {
        val id = when (said) {
            AwayListPerson.Absent -> return true
            AwayListPerson.Nobody -> null
            is AwayListPerson.Person -> said.id
            AwayListPerson.Mixed -> {
                forget(clean)
                return false
            }
        }
        val bound = person(clean)
        if (id != bound) {
            forget(clean)
            if (askedFor[clean] != id to bound) {
                askedFor[clean] = id to bound
                runCatching { onPersonMismatch(clean) }
            }
            return false
        }
        askedFor.remove(clean)
        return true
    }

    /** A page of a chat's history that is not saved (an older page): only the
     *  person check, so the copy is wiped when the house names another one. */
    fun checkHistoryPerson(house: String, person: AwayListPerson): Boolean =
        personAllows(ServerCredentials.normalize(house), person)

    /** [saveHistory] for a `chat.history` read, with whose chat the house says it
     *  is: the same check as [saveListRead], wipe and keep nothing on a change. */
    fun saveHistoryRead(house: String, chatId: Long, messages: List<JsonObject>, person: AwayListPerson, wipesSeen: Int? = null): Boolean =
        personAllows(ServerCredentials.normalize(house), person) && saveHistory(house, chatId, messages, wipesSeen)

    /** The newest messages of [chatId], read over the away link: replace that
     *  chat's saved ones. Only for a chat in the saved list. */
    @Synchronized
    fun saveHistory(house: String, chatId: Long, messages: List<JsonObject>, wipesSeen: Int? = null): Boolean {
        val clean = ServerCredentials.normalize(house)
        if (clean.isBlank()) return false
        val tag = enrolment(clean) ?: return false
        if (wipesSeen != null && wipes(clean) != wipesSeen) return false
        val now = clock()
        val doc = (load(clean, tag, now) as? Got.Doc)?.doc ?: return false
        if (doc.threads.none { idOf(it) == chatId }) return false
        val mine = SavedChat(chatId, now, messages.takeLast(MAX_MESSAGES_PER_CHAT).map(::clip))
        val chats = doc.chats.filter { it.id != chatId && fresh(it.savedAt, now) } + mine
        if (wipesSeen != null && wipes(clean) != wipesSeen) return false
        return write(clean, tag, CopyDoc(clean, tag, doc.savedAt, doc.threads, fit(doc.threads, chats)), wipesSeen)
    }

    /** The copy for [house], or null: none, expired, another enrolment's or
     *  person's (deleted), or it can't be opened just now. */
    @Synchronized
    fun read(house: String): AwayChatSnapshot? {
        val clean = ServerCredentials.normalize(house)
        if (clean.isBlank()) return null
        val now = clock()
        val doc = (load(clean, enrolment(clean), now) as? Got.Doc)?.doc ?: return null
        return AwayChatSnapshot(doc.savedAt.coerceAtMost(now), doc.threads, doc.chats.filter { fresh(it.savedAt, now) })
    }

    /** Everything kept for [house] goes. It counts at once (no lock, no file
     *  work beyond one file delete): the rest follows in the background, and any read or save
     *  that comes first applies it before it looks. */
    fun forget(house: String) {
        val clean = ServerCredentials.normalize(house)
        wiped.merge(clean, 1, Int::plus)
        _wipeTicks.value += 1
        pendingWipe.add(clean)
        // At once, too, and without the lock (a plain file delete, no Keystore): a kill before
        // the queued pass must not leave a copy that the same enrolment and person could open.
        runCatching { fileOf(clean).let { f -> if (f.exists() && !deleter(f) && f.exists()) stuck.add(clean) } }
        background { synchronized(this) { applyPending(clean) } }
    }

    /** At app start: drops copies past their age, and, for the [houses] it
     *  can name, those that lost their enrolment or person. */
    @Synchronized
    fun purge(houses: Collection<String> = emptyList()) {
        val now = clock()
        for (f in dir.listFiles().orEmpty()) {
            if (f.name.endsWith(".tmp") || (f.name.startsWith(PREFIX) && !fresh(f.lastModified(), now))) deleter(f)
        }
        for (h in houses.map(ServerCredentials::normalize).filter { it.isNotBlank() }.toSet()) {
            load(h, enrolment(h), now)
        }
    }

    private fun applyPending(house: String) {
        if (pendingWipe.remove(house)) delete(house)
    }

    /** Not from the future (beyond a little clock skew) and not past its age. */
    private fun fresh(savedAt: Long, now: Long) = savedAt <= now + SKEW_MS && now - savedAt < KEEP_MS

    private fun idOf(o: JsonObject): Long? = (o["id"] as? JsonPrimitive)?.content?.toLongOrNull()

    private fun sizeOf(threads: List<JsonObject>, chats: List<SavedChat>): Long =
        threads.sumOf { it.toString().length.toLong() } + chats.sumOf { c -> c.messages.sumOf { it.toString().length.toLong() } }

    /** A message's words are clipped (the iPhone's clip), so one can't be huge. */
    private fun clip(o: JsonObject): JsonObject {
        val c = (o["content"] as? JsonPrimitive)?.takeIf { it.isString }?.content ?: return o
        return if (c.length <= MAX_MESSAGE_CHARS) o else JsonObject(o + ("content" to JsonPrimitive(c.take(MAX_MESSAGE_CHARS - 1) + "…")))
    }

    /** [chats] within the bounds with [threads]: the chats read longest ago go
     *  first; of the last one left, its oldest messages. */
    private fun fit(threads: List<JsonObject>, chats: List<SavedChat>): List<SavedChat> {
        var out = chats.sortedBy { it.savedAt }
        while (out.size > MAX_CHATS_WITH_MESSAGES) out = out.drop(1)
        while (out.isNotEmpty() && sizeOf(threads, out) > MAX_TOTAL_CHARS) {
            val first = out.first()
            out = if (out.size > 1) out.drop(1)
            else if (first.messages.size > 1) listOf(SavedChat(first.id, first.savedAt, first.messages.drop(1)))
            else emptyList()
        }
        return out
    }

    private fun bind(house: String, tag: String) = "$house|$tag".toByteArray(Charsets.UTF_8)

    /** The doc for [house] if it is this house's, this [tag]'s and fresh. */
    private fun load(house: String, tag: String?, now: Long): Got {
        applyPending(house)
        if (house in stuck) {
            delete(house)
            if (house in stuck) return Got.None
        }
        val f = fileOf(house)
        if (!f.exists()) return Got.None
        if (tag == null) {
            // No enrolment (or no person's tag) now: nothing could open this copy again, so it goes.
            delete(house)
            return Got.None
        }
        val doc = try {
            json.decodeFromString(
                CopyDoc.serializer(),
                String(sealer.open(f.readBytes(), bind(house, tag)), Charsets.UTF_8),
            )
        } catch (e: AEADBadTagException) {
            // Another enrolment's or person's, or not ours: no use to anyone.
            delete(house)
            return Got.None
        } catch (e: IllegalArgumentException) {
            // A cut-off blob or a record that isn't ours (SerializationException is one).
            delete(house)
            return Got.None
        } catch (e: Exception) {
            log("away chat copy: could not open it just now (${e.javaClass.simpleName})")
            return Got.Later
        }
        if (doc.house != house || doc.enrolment != tag || !fresh(doc.savedAt, now)) {
            delete(house)
            return Got.None
        }
        return Got.Doc(doc)
    }

    /** Writes [doc]. With [wipesSeen], a wipe that landed during the write (a window the checks
     *  before it can't close) deletes what was just written, and the save is refused. */
    private fun write(house: String, tag: String, doc: CopyDoc, wipesSeen: Int? = null): Boolean {
        if (!writeFile(house, tag, doc)) return false
        if (wipesSeen != null && wipes(house) != wipesSeen) {
            delete(house)
            return false
        }
        return true
    }

    private fun writeFile(house: String, tag: String, doc: CopyDoc): Boolean = try {
        dir.mkdirs()
        val target = fileOf(house)
        val tmp = File(dir, target.name + ".tmp")
        FileOutputStream(tmp).use {
            it.write(sealer.seal(json.encodeToString(CopyDoc.serializer(), doc).toByteArray(Charsets.UTF_8), bind(house, tag)))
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
        val tmp = File(dir, f.name + ".tmp")
        val gone = (!f.exists() || deleter(f) || !f.exists()) && (!tmp.exists() || deleter(tmp) || !tmp.exists())
        if (gone) stuck.remove(house) else {
            stuck.add(house)
            log("away chat copy: a wipe could not delete the file")
        }
    }

    private fun fileOf(house: String) = File(dir, PREFIX + MessageDigest.getInstance("SHA-256")
        .digest(house.toByteArray(Charsets.UTF_8)).joinToString("") { "%02x".format(it) })

    companion object {
        private val ioScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

        /** As long as the unsent outbox keeps a message. */
        const val KEEP_DAYS = AwayKeptStore.KEEP_DAYS
        const val KEEP_MS = AwayKeptStore.KEEP_MS

        /** How far ahead of the clock a time may be (a clock that stepped back a little). */
        const val SKEW_MS = 5L * 60 * 1000

        /** The newest messages of a chat that are kept. */
        const val MAX_MESSAGES_PER_CHAT = 30

        /** Chats whose messages are kept (the ones read last). */
        const val MAX_CHATS_WITH_MESSAGES = 20

        /** The listed chats kept (the house's list is newest first). */
        const val MAX_THREADS = 200

        /** One message's words: longer is clipped, ending in "…". */
        const val MAX_MESSAGE_CHARS = 8_000

        /** The list rows and all saved messages together, as JSON characters. */
        const val MAX_TOTAL_CHARS = 600_000L

        const val DIR = "away-chats"
        val AAD: ByteArray = "domovoi-away-chats-v1".toByteArray(Charsets.UTF_8)
        private const val PREFIX = "chats-"

        /** What the copy is bound to: the enrolment's keys, the house's key
         *  and the signed-in person, hashed. A new enrolment (any wipe of the
         *  old one) or another person is another tag. */
        fun enrolmentTag(e: AwayEnrolment, personId: Long?): String = MessageDigest.getInstance("SHA-256")
            .digest("domovoi-away-chats-tag|${e.noisePrivate}|${e.torPrivate}|${e.houseNoisePub}|${e.onion}|${personId ?: "-"}".toByteArray(Charsets.UTF_8))
            .joinToString("") { "%02x".format(it) }
    }
}

/** Wipes [this] whenever the signed-in person on the phone changes on the same
 *  house: another person picked, signed out ("not me"), claimed for the first
 *  time, or the house moving or releasing the phone (net/PersonScope.kt:
 *  [PersonScope.Key.personId]). A switch to another house is not that: the
 *  binding tag already keeps one house's copy from another's. */
fun AwayChatCopy.followPerson(scope: com.domovoi.app.net.PersonScope) {
    scope.onChange { old, new ->
        if (old.personId != new.personId && ServerCredentials.normalize(old.server) == ServerCredentials.normalize(new.server)) {
            forget(new.server)
        }
    }
}
