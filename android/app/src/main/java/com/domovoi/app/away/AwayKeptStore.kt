package com.domovoi.app.away

import com.domovoi.app.data.AtomicFiles
import com.domovoi.app.data.ServerCredentials
import com.domovoi.app.data.TokenVault
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Deferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.async
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.serialization.Serializable
import kotlinx.serialization.builtins.ListSerializer
import kotlinx.serialization.json.Json
import java.io.File
import java.io.FileOutputStream
import java.nio.ByteBuffer
import java.security.MessageDigest
import java.security.SecureRandom
import java.util.concurrent.ConcurrentHashMap
import javax.crypto.AEADBadTagException
import javax.crypto.Cipher
import javax.crypto.spec.GCMParameterSpec
import javax.crypto.spec.SecretKeySpec

/*
 * Away chat messages that haven't reached the house, kept on the phone so
 * that an app the system kills does not lose them (the owner's quick notes).
 *
 *  - Sealed (AES-GCM) under a Keystore key of their own, in the app's private
 *    files (filesDir/away-outbox), which every backup and device transfer
 *    leaves out (res/xml/data_extraction_rules.xml, allowBackup=false): the
 *    same protection as the away keys.
 *  - Keyed by house (the server's address) and chat (null: a chat not made
 *    yet). Another house's chat never sees them.
 *  - NOTHING HERE SENDS. A kept message is only shown; the person taps "Send
 *    now", and it goes with the client id it was first given, so the house
 *    still stores it once (its memory of client ids lasts 24 hours).
 *  - Each message names the house's pinned identity it was written for, and
 *    is shown or sent only while the pin for that address is still it.
 *  - Keystore and disk work is slow on some phones: the app does it on one
 *    ordered background dispatcher ([submit]), never the main thread.
 *  - The words of a new message are first written ahead ([writeAhead]), on
 *    the caller's thread, so a kill before the queued save keeps them: one
 *    small file, sealed with a data key that lives in memory and was wrapped
 *    by the Keystore beforehand on the queue (no Keystore call on the tap).
 *  - Wiped when the house is gone for away chat (AwayLinks.houseGone: forgot
 *    the server, forgot the token, turned away chat off, revoked) and when
 *    the phone stops being the person's ("not me").
 *  - Bounded and expiring (the constants below). Never logged.
 */

/** One message waiting on the phone. [toString] never says what it says. */
@Serializable
data class KeptMessage(
    val house: String,
    val clientId: String,
    val text: String,
    val queuedAt: Long,
    /** The house's thread; null for a chat not made yet. */
    val chatId: Long? = null,
    /** The chat's name, for the list's "not sent" line. */
    val chatTitle: String? = null,
    /** A picture is kept beside the index. */
    val picture: Boolean = false,
    /** It had a picture that didn't fit: only the words are kept. */
    val pictureDropped: Boolean = false,
    /** When a try first started writing it to the house (it may be there). */
    val writtenAt: Long? = null,
    /** False once the house said it can never take it as it is. */
    val retryable: Boolean = true,
    /** The fingerprint of the house's pinned identity when it was kept. */
    val pin: String? = null,
) {
    override fun toString(): String = "KeptMessage(…)"
}

class AwayKeptStore(
    private val dir: File,
    private val sealer: TokenVault.Sealer,
    /** The fingerprint of the identity pinned for a server address now. */
    private val identity: (String) -> String?,
    private val clock: () -> Long = System::currentTimeMillis,
    private val log: (String) -> Unit = {},
    /** A wipe's disk work runs on [submit]'s queue instead of the caller's
     *  thread (the app; a marker file holds it across a kill). */
    private val background: Boolean = false,
) {
    private val index = File(dir, INDEX)
    private val json = Json { ignoreUnknownKeys = true }
    private val list = ListSerializer(KeptMessage.serializer())
    private var cache: List<KeptMessage>? = null
    private val wiped = ConcurrentHashMap<String, Int>()
    private val _changes = MutableStateFlow(0)
    private val _wipeTicks = MutableStateFlow(0)

    /** The last write of the index failed: the next read tries again. */
    private var dirty = false

    /** Deletes asked for while the store couldn't be read. */
    private val removed = HashSet<String>()

    /** Wipe markers already applied to [cache]: they go with the next good write. */
    private val applied = HashSet<String>()

    /** Markers of wipes not yet applied: nothing else deletes them. */
    private val pending = ConcurrentHashMap.newKeySet<String>()

    /** Held to make or delete a wipe marker, so that a marker just made is
     *  never deleted by a check made before it was. Only file calls under it. */
    private val markerLock = Any()

    /** One thread's worth of work at a time, in the order it was asked for. */
    @OptIn(ExperimentalCoroutinesApi::class)
    private val queue = CoroutineScope(SupervisorJob() + Dispatchers.IO.limitedParallelism(1))

    /** The write-ahead data key and its Keystore-wrapped copy. Memory only;
     *  each written-ahead file carries the wrapped copy. */
    private class DataKey(val key: ByteArray, val wrapped: ByteArray)

    @Volatile private var dataKey: DataKey? = null

    /** Make the data key [writeAhead] uses (a Keystore call: on [submit]). */
    @Synchronized
    fun prepareWriteAhead() {
        if (dataKey != null) return
        dataKey = try {
            val key = ByteArray(32).also { SecureRandom().nextBytes(it) }
            DataKey(key, sealer.seal(key))
        } catch (e: Exception) {
            log("away outbox: no write-ahead key (${e.javaClass.simpleName})")
            null
        }
    }

    /**
     * Put a NEW message's words on disk now, on the caller's thread, before
     * [keep] is queued: no lock the queue holds during Keystore work, no
     * Keystore call. [keep] drops the file once the message is in the index;
     * if the app is killed first, the next read takes it from here. A picture
     * is not written ahead. False when nothing was written (no data key yet,
     * a wipe, too long): the queued [keep] is then the only save.
     */
    fun writeAhead(m: KeptMessage, hadPicture: Boolean, wipesSeen: Int): Boolean {
        val data = dataKey ?: return false
        if (!ID.matches(m.clientId) || m.text.isBlank() || m.text.length > MAX_TEXT_UNITS) return false
        val house = ServerCredentials.normalize(m.house)
        if (house.isBlank()) return false
        val pin = identity(house) ?: return false
        val record = m.copy(
            house = house, pin = pin, chatTitle = m.chatTitle?.take(MAX_TITLE),
            picture = false, pictureDropped = hadPicture,
        )
        synchronized(markerLock) {
            if (wipes(house) != wipesSeen) return false
            val target = aheadFile(house, m.clientId)
            return try {
                dir.mkdirs()
                // Says no try has written it to the house ([load]).
                if (m.writtenAt == null) freshFile(m.clientId).createNewFile()
                val iv = ByteArray(IV_BYTES).also { SecureRandom().nextBytes(it) }
                val sealed = aheadCipher(Cipher.ENCRYPT_MODE, data.key, iv, target.name)
                    .doFinal(json.encodeToString(KeptMessage.serializer(), record).toByteArray(Charsets.UTF_8))
                val bytes = ByteBuffer.allocate(4 + data.wrapped.size + iv.size + sealed.size)
                    .putInt(data.wrapped.size).put(data.wrapped).put(iv).put(sealed).array()
                // No sync: this is for a killed app, and the file system keeps
                // what a dead process wrote. [keep] syncs the index.
                val tmp = File(dir, target.name + ".tmp")
                tmp.writeBytes(bytes)
                AtomicFiles.replace(tmp, target)
                true
            } catch (e: Exception) {
                log("away outbox: could not write ahead (${e.javaClass.simpleName})")
                false
            }
        }
    }

    private fun aheadCipher(mode: Int, key: ByteArray, iv: ByteArray, name: String): Cipher =
        Cipher.getInstance("AES/GCM/NoPadding").apply {
            init(mode, SecretKeySpec(key, "AES"), GCMParameterSpec(128, iv))
            updateAAD(KEY_AAD + name.toByteArray(Charsets.UTF_8))
        }

    /** What was written ahead and never reached the index. A file that can't
     *  be opened just now stays for a later read; one that never can, goes. */
    private fun readAhead(have: List<KeptMessage>, markers: Set<String>): List<KeptMessage> {
        var out = have
        val keys = HashMap<String, ByteArray>()
        for (file in dir.listFiles().orEmpty().filter { it.name.startsWith(AHEAD) }) {
            if (file.name.endsWith(".tmp")) continue
            try {
                val buf = ByteBuffer.wrap(file.readBytes())
                val size = buf.int
                require(size in 1..buf.remaining())
                val wrapped = ByteArray(size).also { buf.get(it) }
                val key = keys.getOrPut(String(wrapped, Charsets.ISO_8859_1)) { sealer.open(wrapped) }
                val iv = ByteArray(IV_BYTES).also { buf.get(it) }
                val sealed = ByteArray(buf.remaining()).also { buf.get(it) }
                val plain = aheadCipher(Cipher.DECRYPT_MODE, key, iv, file.name).doFinal(sealed)
                val m = json.decodeFromString(KeptMessage.serializer(), String(plain, Charsets.UTF_8))
                val wanted = ID.matches(m.clientId) && file.name == aheadFile(m.house, m.clientId).name &&
                    markerFile(m.house).name !in markers && !goneFile(m.clientId).exists() &&
                    out.none { it.clientId == m.clientId } && out.size < MAX_MESSAGES &&
                    m.text.length <= MAX_TEXT_UNITS &&
                    out.sumOf { it.text.length.toLong() } + m.text.length <= MAX_TOTAL_TEXT_UNITS
                if (wanted) out = out + m else file.delete()
            } catch (e: AEADBadTagException) {
                file.delete()
            } catch (e: IllegalArgumentException) {
                file.delete()
            } catch (e: java.nio.BufferUnderflowException) {
                file.delete()
            } catch (e: Exception) {
                log("away outbox: could not read one written ahead (${e.javaClass.simpleName})")
            }
        }
        return out
    }

    /** The written-ahead files that now are in [kept]'s index, or are done with. */
    private fun dropAhead(clientId: String) {
        dir.listFiles()?.filter { it.name.startsWith(AHEAD) && it.name.endsWith("-$clientId") }?.forEach { it.delete() }
    }

    /** Run [block] on the store's queue. It runs even if nobody waits for it. */
    fun <T> submit(block: AwayKeptStore.() -> T): Deferred<T> = queue.async { block() }

    /** Bumped by every change; carries nothing. */
    val changes: StateFlow<Int> get() = _changes

    /** Bumped by every wipe, at once (an open conversation looks again). */
    val wipeTicks: StateFlow<Int> get() = _wipeTicks

    /** The pinned identity of [house] as it is now. */
    fun identityOf(house: String): String? = identity(ServerCredentials.normalize(house))

    /**
     * Keep [m] (or update the one with its client id, keeping when it was
     * first queued and written). False when it isn't kept: too long, the
     * phone is already holding [MAX_MESSAGES], or the write failed. A picture
     * that doesn't fit is left out and the words are kept. After a failure to
     * read or write, a copy [writeAhead] made stays: it is the only one on disk.
     */
    @Synchronized
    fun keep(m: KeptMessage, jpeg: ByteArray? = null, wipesSeen: Int? = null): Boolean {
        if (!ID.matches(m.clientId) || m.text.length > MAX_TEXT_UNITS) return false
        val house = ServerCredentials.normalize(m.house)
        if (house.isBlank()) return false
        // Checked inside the lock: never a copy put back after a wipe.
        if (wipesSeen != null && wipes(house) != wipesSeen) return false
        val pin = identity(house) ?: return false
        val now = read() ?: return false
        val old = now.firstOrNull { it.clientId == m.clientId }
        val others = now.filter { it.clientId != m.clientId }
        if (old == null && others.size >= MAX_MESSAGES ||
            others.sumOf { it.text.length.toLong() } + m.text.length > MAX_TOTAL_TEXT_UNITS
        ) {
            // Said as not kept, so not brought back later either.
            dropAhead(m.clientId)
            return false
        }
        var hasPicture = old?.picture == true
        var dropped = old?.pictureDropped == true
        if (jpeg != null && !hasPicture) {
            hasPicture = jpeg.size <= AwayWire.MAX_PICTURE && others.count { it.picture } < MAX_PICTURES &&
                writeSealed(pictureFile(m.clientId), jpeg)
            dropped = !hasPicture
        }
        // No try has written it yet: the marker says so, and is deleted (which
        // works even on a full disk) before the first one does.
        if (old == null && m.writtenAt == null) runCatching { dir.mkdirs(); freshFile(m.clientId).createNewFile() }
        removed.remove(m.clientId)
        val next = m.copy(
            house = house,
            pin = pin,
            chatTitle = m.chatTitle?.take(MAX_TITLE),
            queuedAt = old?.queuedAt ?: m.queuedAt,
            writtenAt = old?.writtenAt ?: m.writtenAt,
            picture = hasPicture,
            pictureDropped = dropped,
        )
        val saved = save(if (old == null) others + next else now.map { if (it.clientId == m.clientId) next else it })
        if (saved) dropAhead(m.clientId)
        return saved
    }

    /** A try is about to write [clientId] to the house. Cheap (one file
     *  delete, no lock, no Keystore), so it is done before the request goes
     *  even when [markWritten]'s write fails or is still queued: a kept
     *  message without its marker reads "may have been sent". */
    fun noteWriting(clientId: String) {
        if (ID.matches(clientId)) freshFile(clientId).delete()
    }

    /** A try is about to write [clientId] to the house: it may have it. */
    fun markWritten(clientId: String) {
        noteWriting(clientId)
        change(clientId) { if (it.writtenAt == null) it.copy(writtenAt = clock()) else it }
    }

    fun setRetryable(clientId: String, on: Boolean) = change(clientId) { it.copy(retryable = on) }

    /** These messages now belong to [chatId] (a new chat was made, or their
     *  chat is gone: null). */
    @Synchronized
    fun move(clientIds: Collection<String>, chatId: Long?) {
        val now = read() ?: return
        val next = now.map { if (it.clientId in clientIds) it.copy(chatId = chatId) else it }
        if (next != now) save(next)
    }

    /** The person deleted [clientId]; [remove] follows on the queue. An empty
     *  file, made at once on the caller's thread (no lock, no Keystore), so a
     *  kill in between doesn't bring the message back. */
    fun markDeleted(clientId: String) {
        if (!ID.matches(clientId)) return
        runCatching { dir.mkdirs(); goneFile(clientId).createNewFile() }
    }

    /** The house has it, or the person deleted it. False when that couldn't
     *  be written: it is gone for this run and written again on the next
     *  read, but if the app closes first it can come back. */
    @Synchronized
    fun remove(clientId: String): Boolean {
        val now = read()
        if (now == null) {
            removed.add(clientId)
            dropAhead(clientId)
            return false
        }
        dropAhead(clientId)
        if (now.none { it.clientId == clientId }) {
            if (!dirty) goneFile(clientId).delete()
            return !dirty
        }
        val ok = save(now.filter { it.clientId != clientId })
        deleteFiles(clientId)
        // Kept while the index still lists it.
        if (ok) goneFile(clientId).delete()
        return ok
    }

    /** Everything kept for [house] goes. If that can't be written (or what is
     *  there can't be read), the whole store goes: a wipe never fails quiet.
     *  The wipe counts at once; the disk work may follow on the queue, with a
     *  marker file so that a kill in between doesn't bring anything back. */
    fun forget(house: String) {
        val clean = ServerCredentials.normalize(house)
        wiped.merge(clean, 1, Int::plus)
        _wipeTicks.value += 1
        val marked = synchronized(markerLock) {
            dir.listFiles()?.filter { it.name.startsWith(aheadPrefix(clean)) }?.forEach { it.delete() }
            pending.add(markerFile(clean).name)
            runCatching {
                dir.mkdirs()
                markerFile(clean).let { it.createNewFile() || it.exists() }
            }.getOrDefault(false)
        }
        if (background && marked) submit { applyWipe(clean) } else applyWipe(clean)
    }

    @Synchronized
    private fun applyWipe(clean: String) {
        val marker = markerFile(clean)
        pending.remove(marker.name)
        val now = read()
        if (now == null) {
            wipeAll()
            return
        }
        applied.add(marker.name)
        val gone = now.filter { it.house == clean }
        if (gone.isEmpty()) {
            if (!dirty) {
                synchronized(markerLock) { if (marker.name !in pending) marker.delete() }
                // Done with: a later write must not delete a newer wipe's.
                applied.remove(marker.name)
            }
            return
        }
        gone.forEach { deleteFiles(it.clientId) }
        if (!save(now.filter { it.house != clean })) wipeAll()
    }

    /** How often [house] was wiped in this process: a conversation that was
     *  open across a wipe keeps nothing of what it shows. Never blocks. */
    fun wipes(house: String): Int = wiped[ServerCredentials.normalize(house)] ?: 0

    /** Drop what has expired (at app start, so it goes even if Chat is never
     *  opened again). */
    @Synchronized
    fun purge() {
        read()
    }

    /** Whether [clientId]'s picture didn't fit and only its words are kept. */
    @Synchronized
    fun pictureDropped(clientId: String): Boolean = read().orEmpty().any { it.clientId == clientId && it.pictureDropped }

    @Synchronized
    fun forHouse(house: String): List<KeptMessage> {
        val clean = ServerCredentials.normalize(house)
        return read().orEmpty().filter { it.house == clean }
    }

    fun forChat(house: String, chatId: Long?): List<KeptMessage> = forHouse(house).filter { it.chatId == chatId }

    /** The kept picture of [clientId], if any (and readable). */
    @Synchronized
    fun picture(clientId: String): ByteArray? {
        if (!ID.matches(clientId)) return null
        return runCatching { sealer.open(pictureFile(clientId).readBytes()) }.getOrNull()
    }

    @Synchronized
    private fun change(clientId: String, f: (KeptMessage) -> KeptMessage) {
        val now = read() ?: return
        val next = now.map { if (it.clientId == clientId) f(it) else it }
        if (next != now) save(next)
    }

    /** What is kept, expired messages (and those of another identity than
     *  the one pinned now) dropped; null when it is there and can't be read
     *  just now (the Keystore didn't answer): nothing is written over it
     *  then. A blob this key did not seal is gone for good: starts empty. */
    private fun read(): List<KeptMessage>? {
        val held = cache ?: load() ?: return null
        val now = clock()
        // A clock set back must not keep a message for ever.
        val dated = held.map { if (it.queuedAt > now + CLOCK_SLACK_MS) it.copy(queuedAt = now) else it }
        val live = dated.filter {
            now - it.queuedAt < KEEP_MS && it.clientId !in removed && it.pin != null && it.pin == identity(it.house)
        }
        cache = live
        if (live != held) {
            held.filter { old -> live.none { it.clientId == old.clientId } }.forEach { deleteFiles(it.clientId) }
            save(live)
        } else if (dirty) {
            // An earlier write failed: again, without announcing a change.
            write(live)
        }
        return live
    }

    private fun load(): List<KeptMessage>? {
        if (!index.exists()) {
            // Nothing is kept, so there is nothing left for a marker to drop.
            synchronized(markerLock) {
                dir.listFiles()?.filter { it.name.startsWith(WIPE) && it.name !in pending }?.forEach { it.delete() }
            }
            val ahead = readAhead(emptyList(), emptySet()).map(::unmarkedIsWritten)
            cache = ahead
            sweep(ahead)
            if (ahead.isNotEmpty() && write(ahead)) ahead.forEach { dropAhead(it.clientId) }
            return ahead
        }
        return try {
            val plain = sealer.open(index.readBytes())
            val stored = json.decodeFromString(list, String(plain, Charsets.UTF_8))
            // A wipe the last process didn't finish writing.
            val markers = dir.list().orEmpty().filter { it.startsWith(WIPE) }.toSet()
            // Nor a delete it didn't finish writing.
            val (deleted, kept) = stored.filter { markerFile(it.house).name !in markers }
                .partition { goneFile(it.clientId).exists() }
            applied.addAll(markers)
            val read = readAhead(kept, markers).map(::unmarkedIsWritten)
            cache = read
            sweep(read)
            if (read != stored || markers.isNotEmpty()) save(read)
            if (!dirty) read.forEach { dropAhead(it.clientId) }
            if (!dirty) deleted.forEach { goneFile(it.clientId).delete() }
            read
        } catch (e: AEADBadTagException) {
            unreadableForGood()
        } catch (e: IllegalArgumentException) {
            // A cut-off blob or a record that isn't ours.
            unreadableForGood()
        } catch (e: Exception) {
            log("away outbox: could not read the kept messages (${e.javaClass.simpleName})")
            null
        }
    }

    /** No marker: a try may have written it, whatever the record says. */
    private fun unmarkedIsWritten(m: KeptMessage) =
        if (m.writtenAt == null && !freshFile(m.clientId).exists()) m.copy(writtenAt = m.queuedAt) else m

    private fun unreadableForGood(): List<KeptMessage> {
        log("away outbox: what was kept can't be opened any more; starting empty")
        wipeAll()
        return emptyList<KeptMessage>().also { cache = it }
    }

    /** Pictures, markers and half-written files no kept message names. */
    private fun sweep(kept: List<KeptMessage>) = synchronized(markerLock) {
        val wanted = kept.filter { it.picture }.map { pictureFile(it.clientId).name }.toSet() +
            kept.map { freshFile(it.clientId).name } + INDEX +
            // One written ahead and not read yet keeps its marker.
            dir.list().orEmpty().filter { it.startsWith(AHEAD) && !it.endsWith(".tmp") }
                .map { freshFile(it.substring(AHEAD.length + HASH_CHARS + 1)).name }
        dir.listFiles()?.filter {
            // A delete's marker may be for a save still queued: it goes with
            // [remove], or with age if the app was killed before either.
            val old = it.lastModified() < clock() - KEEP_MS
            it.name !in wanted && !it.name.startsWith(WIPE) && (!it.name.startsWith(GONE) || old) &&
                (!it.name.startsWith(AHEAD) || old)
        }?.forEach { it.delete() }
    }

    private fun save(next: List<KeptMessage>): Boolean {
        cache = next
        val ok = write(next)
        _changes.value += 1
        return ok
    }

    private fun write(next: List<KeptMessage>): Boolean {
        val ok = if (next.isEmpty()) {
            !index.exists() || index.delete()
        } else {
            writeSealed(index, json.encodeToString(list, next).toByteArray(Charsets.UTF_8))
        }
        dirty = !ok
        if (ok) {
            synchronized(markerLock) { applied.filter { it !in pending }.forEach { File(dir, it).delete() } }
            applied.clear()
        }
        return ok
    }

    private fun writeSealed(target: File, plain: ByteArray): Boolean = try {
        dir.mkdirs()
        val tmp = File(dir, target.name + ".tmp")
        FileOutputStream(tmp).use {
            it.write(sealer.seal(plain))
            it.fd.sync()
        }
        AtomicFiles.replace(tmp, target)
        true
    } catch (e: Exception) {
        log("away outbox: could not write (${e.javaClass.simpleName})")
        false
    }

    private fun wipeAll() {
        val (markers, rest) = dir.listFiles().orEmpty().partition { it.name.startsWith(WIPE) }
        // The markers stay while anything else does: the next read wipes again.
        val gone = rest.map { it.delete() || !it.exists() }.all { it }
        if (gone) {
            markers.forEach { it.delete() }
            applied.clear()
            dirty = false
        } else {
            log("away outbox: a wipe could not delete every file")
        }
        cache = null
        _changes.value += 1
    }

    private fun deleteFiles(clientId: String) {
        pictureFile(clientId).delete()
        freshFile(clientId).delete()
    }

    private fun pictureFile(clientId: String) = File(dir, "pic-$clientId")

    private fun freshFile(clientId: String) = File(dir, "fresh-$clientId")

    private fun goneFile(clientId: String) = File(dir, GONE + clientId)

    /** Named by a hash: a file name says no address. */
    private fun markerFile(house: String) = File(dir, WIPE + hashOf(house))

    private fun aheadPrefix(house: String) = AHEAD + hashOf(house) + "-"

    private fun aheadFile(house: String, clientId: String) = File(dir, aheadPrefix(house) + clientId)

    private fun hashOf(house: String) = MessageDigest.getInstance("SHA-256")
        .digest(house.toByteArray(Charsets.UTF_8)).joinToString("") { "%02x".format(it) }

    companion object {
        /** A week: covers a trip or a house that is down for days, without
         *  leaving what someone said on a phone for good. */
        const val KEEP_DAYS = 7L
        const val KEEP_MS = KEEP_DAYS * 24 * 60 * 60 * 1000

        /** The house remembers a client id this long (store.py SEND_KEEP_HOURS,
         *  24), less an hour's margin: after it, a resend of a message that may
         *  have arrived could show twice, and the phone says so. */
        const val DEDUP_SAFE_MS = 23L * 60 * 60 * 1000

        /** All houses together. A week of quick notes is far below this. */
        const val MAX_MESSAGES = 50

        /** One message: the wire's limit (32,000 characters) in UTF-16 units. */
        const val MAX_TEXT_UNITS = 2 * AwayWire.MAX_TEXT

        /** All the words kept, so the index stays quick to rewrite. */
        const val MAX_TOTAL_TEXT_UNITS = 256_000

        /** The chat's name is the house's: only a list line's worth is kept. */
        const val MAX_TITLE = 120

        /** Pictures are 1 MB at most each (AwayPicture). */
        const val MAX_PICTURES = 5

        private const val CLOCK_SLACK_MS = 60L * 60 * 1000
        private const val INDEX = "index"
        private const val WIPE = "wipe-"
        private const val GONE = "gone-"
        private const val AHEAD = "ahead-"
        private const val IV_BYTES = 12
        private const val HASH_CHARS = 64
        private val ID = Regex("^[A-Za-z0-9-]{1,64}$")

        const val DIR = "away-outbox"
        const val KEY_ALIAS = "domovoi-away-outbox"
        val KEY_AAD: ByteArray = "domovoi-away-outbox-v1".toByteArray(Charsets.UTF_8)
    }
}
