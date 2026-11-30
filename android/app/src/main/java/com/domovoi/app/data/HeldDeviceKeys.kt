package com.domovoi.app.data

/**
 * The device keys held in memory over their vault ([vault]), which may not
 * open at first (a Keystore that fails at boot often answers later).
 *
 * While it can't be read ([unread]), what is in memory is a few keys, not
 * all of them: a write then would replace every other server's key on disk
 * with those few (core-0191 Low). So nothing is written until a read works;
 * the keys stay in memory meanwhile, and that read merges them with what is
 * on disk (a slot forgotten meanwhile stays forgotten) and writes the lot.
 * Not thread-safe on its own: Prefs calls it under its lock.
 */
class HeldDeviceKeys(private val vault: TokenVault) {
    /** What is held now, by slot (a server, or one of its pending slots). */
    @Volatile
    var keys: Map<String, String> = emptyMap()
        private set

    private var unread = false

    /** Slots forgotten while the vault was unread. */
    private var forgotten: Set<String> = emptySet()

    /** What is held is not all on disk: a change made while the vault
     *  couldn't be read (or a write that failed). The phone says so and
     *  offers a retry (Settings, DeviceKeyUnsavedNotice). */
    @Volatile
    var unsaved: Boolean = false
        private set

    /** The first read (Prefs' init). */
    fun load() {
        val read = vault.readOrNull()
        keys = read ?: emptyMap()
        unread = read == null
        forgotten = emptySet()
        unsaved = false
    }

    /** Holds [next] in memory (not written: [write]). */
    fun set(next: Map<String, String>) {
        if (unread) forgotten = forgotten + (keys.keys - next.keys) - next.keys
        if (next != keys) unsaved = true
        keys = next
    }

    /**
     * Tries the read again when it failed so far. True only while the vault
     * still can't be read. On the read that works, a key held in memory
     * meanwhile stays (and is written with the rest), and one forgotten
     * meanwhile is not brought back.
     */
    fun unreadable(): Boolean {
        if (!unread) return false
        val again = vault.readOrNull() ?: return true
        unread = false
        val merged = (again - forgotten) + keys
        forgotten = emptySet()
        keys = merged
        unsaved = merged != again && !vault.write(merged)
        return false
    }

    /** True once [keys] are ON DISK; never writes while the vault is unread. */
    fun write(): Boolean {
        if (unreadable()) return false
        val ok = vault.write(keys)
        unsaved = !ok
        return ok
    }
}
