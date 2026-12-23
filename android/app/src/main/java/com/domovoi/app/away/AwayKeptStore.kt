package com.domovoi.app.away

import com.domovoi.app.data.AtomicFiles
import com.domovoi.app.data.ServerCredentials
import com.domovoi.app.data.TokenVault
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.serialization.Serializable
import kotlinx.serialization.builtins.ListSerializer
import kotlinx.serialization.json.Json
import java.io.File
import java.io.FileOutputStream
import javax.crypto.AEADBadTagException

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
) {
    override fun toString(): String = "KeptMessage(…)"
}

class AwayKeptStore(
    private val dir: File,
    private val sealer: TokenVault.Sealer,
    private val clock: () -> Long = System::currentTimeMillis,
    private val log: (String) -> Unit = {},
) {
    private val index = File(dir, INDEX)
    private val json = Json { ignoreUnknownKeys = true }
    private val list = ListSerializer(KeptMessage.serializer())
    private var cache: List<KeptMessage>? = null
    private val wiped = HashMap<String, Int>()
    private val _changes = MutableStateFlow(0)

    /** Bumped by every change; carries nothing. */
    val changes: StateFlow<Int> get() = _changes

    /**
     * Keep [m] (or update the one with its client id, keeping when it was
     * first queued and written). False when it isn't kept: too long, the
     * phone is already holding [MAX_MESSAGES], or the write failed. A picture
     * that doesn't fit is left out and the words are kept.
     */
    @Synchronized
    fun keep(m: KeptMessage, jpeg: ByteArray? = null): Boolean {
        if (!ID.matches(m.clientId) || m.text.length > MAX_TEXT_UNITS) return false
        val house = ServerCredentials.normalize(m.house)
        if (house.isBlank()) return false
        val now = read() ?: return false
        val old = now.firstOrNull { it.clientId == m.clientId }
        val others = now.filter { it.clientId != m.clientId }
        if (old == null && others.size >= MAX_MESSAGES) return false
        if (others.sumOf { it.text.length.toLong() } + m.text.length > MAX_TOTAL_TEXT_UNITS) return false
        var hasPicture = old?.picture == true
        var dropped = old?.pictureDropped == true
        if (jpeg != null && !hasPicture) {
            hasPicture = jpeg.size <= AwayWire.MAX_PICTURE && others.count { it.picture } < MAX_PICTURES &&
                writeSealed(pictureFile(m.clientId), jpeg)
            dropped = !hasPicture
        }
        val next = m.copy(
            house = house,
            chatTitle = m.chatTitle?.take(MAX_TITLE),
            queuedAt = old?.queuedAt ?: m.queuedAt,
            writtenAt = old?.writtenAt ?: m.writtenAt,
            picture = hasPicture,
            pictureDropped = dropped,
        )
        return save(if (old == null) others + next else now.map { if (it.clientId == m.clientId) next else it })
    }

    /** A try is about to write [clientId] to the house: it may have it. */
    @Synchronized
    fun markWritten(clientId: String) = change(clientId) { if (it.writtenAt == null) it.copy(writtenAt = clock()) else it }

    @Synchronized
    fun setRetryable(clientId: String, on: Boolean) = change(clientId) { it.copy(retryable = on) }

    /** These messages now belong to [chatId] (a new chat was made, or their
     *  chat is gone: null). */
    @Synchronized
    fun move(clientIds: Collection<String>, chatId: Long?) {
        val now = read() ?: return
        val next = now.map { if (it.clientId in clientIds) it.copy(chatId = chatId) else it }
        if (next != now) save(next)
    }

    /** The house has it, or the person deleted it. */
    @Synchronized
    fun remove(clientId: String) {
        val now = read() ?: return
        if (now.none { it.clientId == clientId }) return
        save(now.filter { it.clientId != clientId })
        pictureFile(clientId).delete()
    }

    /** Everything kept for [house] goes. If that can't be written (or what is
     *  there can't be read), the whole store goes: a wipe never fails quiet. */
    @Synchronized
    fun forget(house: String) {
        val clean = ServerCredentials.normalize(house)
        wiped[clean] = (wiped[clean] ?: 0) + 1
        val now = read()
        if (now == null) {
            wipeAll()
            return
        }
        val gone = now.filter { it.house == clean }
        if (gone.isEmpty()) return
        gone.forEach { pictureFile(it.clientId).delete() }
        if (!save(now.filter { it.house != clean })) wipeAll()
    }

    /** How often [house] was wiped in this process: a conversation that was
     *  open across a wipe keeps nothing of what it shows. */
    @Synchronized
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

    private fun change(clientId: String, f: (KeptMessage) -> KeptMessage) {
        val now = read() ?: return
        val next = now.map { if (it.clientId == clientId) f(it) else it }
        if (next != now) save(next)
    }

    /** What is kept, expired messages dropped; null when it is there and can't
     *  be read just now (the Keystore didn't answer): nothing is written over
     *  it then. A blob this key did not seal is gone for good: starts empty. */
    private fun read(): List<KeptMessage>? {
        val held = cache ?: load() ?: return null
        val now = clock()
        // A clock set back must not keep a message for ever.
        val dated = held.map { if (it.queuedAt > now + CLOCK_SLACK_MS) it.copy(queuedAt = now) else it }
        val live = dated.filter { now - it.queuedAt < KEEP_MS }
        cache = live
        if (live != held) {
            held.filter { old -> live.none { it.clientId == old.clientId } }.forEach { pictureFile(it.clientId).delete() }
            save(live)
        }
        return live
    }

    private fun load(): List<KeptMessage>? {
        if (!index.exists()) return emptyList<KeptMessage>().also { cache = it; sweepPictures(it) }
        return try {
            val plain = sealer.open(index.readBytes())
            json.decodeFromString(list, String(plain, Charsets.UTF_8)).also { cache = it; sweepPictures(it) }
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

    private fun unreadableForGood(): List<KeptMessage> {
        log("away outbox: what was kept can't be opened any more; starting empty")
        wipeAll()
        return emptyList<KeptMessage>().also { cache = it }
    }

    /** Pictures (and half-written files) no kept message names. */
    private fun sweepPictures(kept: List<KeptMessage>) {
        val wanted = kept.filter { it.picture }.map { pictureFile(it.clientId).name }.toSet() + INDEX
        dir.listFiles()?.filter { it.name !in wanted }?.forEach { it.delete() }
    }

    private fun save(next: List<KeptMessage>): Boolean {
        cache = next
        val ok = if (next.isEmpty()) {
            !index.exists() || index.delete()
        } else {
            writeSealed(index, json.encodeToString(list, next).toByteArray(Charsets.UTF_8))
        }
        _changes.value += 1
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
        dir.listFiles()?.forEach { it.delete() }
        cache = null
        _changes.value += 1
    }

    private fun pictureFile(clientId: String) = File(dir, "pic-$clientId")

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
        private val ID = Regex("^[A-Za-z0-9-]{1,64}$")

        const val DIR = "away-outbox"
        const val KEY_ALIAS = "domovoi-away-outbox"
        val KEY_AAD: ByteArray = "domovoi-away-outbox-v1".toByteArray(Charsets.UTF_8)
    }
}
