package com.domovoi.app.assistant

import android.content.Context
import java.io.File
import java.security.MessageDigest
import java.util.concurrent.ConcurrentHashMap

/**
 * Where downloaded models live: `filesDir/models/<id>/`, app-private, outside
 * every backup (the app's backup rules exclude all domains) and removed on
 * uninstall.
 *
 * A file reaches its final path only after its SHA-256 matched (the
 * downloader renames the `.part` file then). A model is installed when every
 * file is there at its catalog size and its marker names this catalog's exact
 * files and hashes, so a catalog change in a new app version reads as "not
 * installed" rather than as stale files.
 *
 * The size alone is not trusted for loading (R7, 2026-11-29): a same-length
 * file swapped in after the download would have skipped the catalog's SHA-256
 * pin. [verify] / [requireVerified] hash each file against the hash the marker
 * names before the first load in a process (the answer is cached per process,
 * keyed on the file's path, size and time, so a load doesn't re-hash), and a
 * mismatch deletes the model: it needs downloading again. Hashing a model
 * takes seconds, so those two are for IO threads only; [isInstalled] stays a
 * cheap look for the screens.
 */
class ModelStore(val root: File) {

    fun dir(model: CatalogModel): File = File(root, model.id)

    fun fileFor(model: CatalogModel, file: ModelFile): File = File(dir(model), file.path)

    /** The model's file at catalog [path]; for building engine configs. */
    fun path(model: CatalogModel, path: String): String = File(dir(model), path).absolutePath

    /** A file at its catalog size: cheap, for progress and the screens. */
    private fun hasSize(model: CatalogModel, file: ModelFile): Boolean =
        fileFor(model, file).let { it.isFile && it.length() == file.size }

    /** A file in place whose SHA-256 matches the catalog. Hashes it (once per
     *  process): IO threads only. */
    fun isComplete(model: CatalogModel, file: ModelFile): Boolean =
        hasSize(model, file) && hashMatches(fileFor(model, file), file.sha256)

    /** Every file at its size and the marker naming this catalog: how the
     *  screens tell "installed". Loading goes through [verify]. Cheap. */
    fun isInstalled(model: CatalogModel): Boolean =
        model.files.all { hasSize(model, it) } &&
            marker(model).let { it.isFile && it.readText() == fingerprint(model) }

    /**
     * Installed, and every file hashes to the SHA-256 its marker names (the
     * catalog's: [isInstalled] holds them equal). A mismatch deletes the
     * model, so it reads as not installed and is downloaded again. Hashes
     * (once per process per file): IO threads only.
     */
    fun verify(model: CatalogModel): Boolean = check(model) == null

    /** [verify], or why not in the app's words: before a model is loaded. */
    fun requireVerified(model: CatalogModel) {
        check(model)?.let { throw it }
    }

    /** Null when verified; else why not (a failed checksum has deleted it). */
    private fun check(model: CatalogModel): IllegalStateException? {
        if (!isInstalled(model)) return IllegalStateException(NOT_ON_PHONE)
        if (model.files.all { hashMatches(fileFor(model, it), it.sha256) }) return null
        delete(model)
        return FailedChecksum(model)
    }

    /** The downloader just hashed [file] into place: no need to again. */
    fun noteVerified(model: CatalogModel, file: ModelFile) {
        fileFor(model, file).takeIf { it.isFile }?.let { verified[key(it)] = file.sha256.lowercase() }
    }

    fun markInstalled(model: CatalogModel) {
        marker(model).writeText(fingerprint(model))
    }

    /** Bytes of [model] on disk, verified or partial. */
    fun bytesOnDisk(model: CatalogModel): Long =
        dir(model).walkTopDown().filter { it.isFile }.sumOf { it.length() }

    /** How much of [model] a download has: its verified files whole, plus
     *  what the `.part` files of the others hold. */
    fun bytesDone(model: CatalogModel): Long =
        model.files.sumOf { f ->
            if (hasSize(model, f)) f.size else File(fileFor(model, f).path + ".part").let { if (it.isFile) it.length() else 0L }
        }

    /** Frees everything [model] holds on the phone: verified files, `.part`
     *  files and the install marker. */
    fun delete(model: CatalogModel): Boolean = dir(model).let { !it.exists() || it.deleteRecursively() }

    /** Free space where the models go. */
    fun usableBytes(): Long = root.apply { mkdirs() }.usableSpace

    /** Removes the `.part` files a paused or cancelled download left. */
    fun deletePartials(model: CatalogModel) {
        model.files.forEach { File(fileFor(model, it).path + ".part").delete() }
    }

    private fun marker(model: CatalogModel) = File(dir(model), ".installed")

    private fun fingerprint(model: CatalogModel): String =
        model.files.joinToString("\n") { "${it.path} ${it.size} ${it.sha256}" }

    private fun hashMatches(f: File, sha256: String): Boolean {
        val want = sha256.lowercase()
        val k = key(f)
        if (verified[k] == want) return true
        val ok = runCatching { sha256Of(f) }.getOrNull() == want
        if (ok) verified[k] = want
        return ok
    }

    /** A model that failed its checksum on the phone and was removed. */
    class FailedChecksum(model: CatalogModel) :
        IllegalStateException("${model.name} failed its checksum and was removed. You can download it again.")

    companion object {
        const val NOT_ON_PHONE = "the model is not on the phone"

        /** Files hashed this process: "path size time" to the SHA-256 they matched. */
        private val verified = ConcurrentHashMap<String, String>()

        private fun key(f: File): String = "${f.absolutePath} ${f.length()} ${f.lastModified()}"

        internal fun sha256Of(f: File): String {
            val digest = MessageDigest.getInstance("SHA-256")
            f.inputStream().use { input ->
                val buffer = ByteArray(256 * 1024)
                while (true) {
                    val n = input.read(buffer)
                    if (n < 0) break
                    digest.update(buffer, 0, n)
                }
            }
            return digest.digest().joinToString("") { "%02x".format(it) }
        }

        /** The app's store: `filesDir/models`. */
        fun forApp(context: Context): ModelStore = ModelStore(File(context.filesDir, "models"))
    }
}
