package com.domovoi.app.voice

import android.content.Context
import android.util.Log
import androidx.work.WorkInfo
import com.domovoi.app.assistant.AudioTrackSink
import com.domovoi.app.assistant.CatalogModel
import com.domovoi.app.assistant.ClipPlayer
import com.domovoi.app.assistant.ExoClipPlayer
import com.domovoi.app.assistant.DownloadProgress
import com.domovoi.app.assistant.ModelCatalog
import com.domovoi.app.assistant.ModelDownloads
import com.domovoi.app.assistant.ModelStore
import com.domovoi.app.assistant.PhoneSpeech
import com.domovoi.app.assistant.PiperConfig
import com.domovoi.app.assistant.PiperSpeechOut
import com.domovoi.app.assistant.PiperVoice
import com.domovoi.app.assistant.SampleSource
import com.domovoi.app.assistant.VoiceClips
import com.domovoi.app.assistant.VoiceSamples
import com.domovoi.app.assistant.VoiceSource
import com.domovoi.app.assistant.describeDownload
import com.domovoi.app.data.Prefs
import com.domovoi.app.net.ApiClient
import com.domovoi.app.net.DomovoiJson
import com.domovoi.app.phonemizer.OrtG2pModel
import com.domovoi.app.phonemizer.Phonemizer
import com.domovoi.app.phonemizer.PhonemizerData
import com.domovoi.app.phonemizer.PhonemizerFiles
import com.domovoi.app.phonemizer.PronunciationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonElement

// ---------------------------------------------------------------------------
// GET /api/voice (web backend, device tier): the server's voice and its
// "say it like" list, cached per server for when the phone is offline.
// ---------------------------------------------------------------------------

@Serializable
data class ServerVoice(
    val id: String = "",
    val name: String? = null,
    val sex: String? = null,
    val sample_rate: Int? = null,
    val size_bytes: Long? = null,
    val sha256: String? = null,
)

@Serializable
data class SayItLike(val word: String = "", val say_like: String = "")

@Serializable
data class VoiceInfo(
    val voices: List<ServerVoice> = emptyList(),
    val server_voice: String? = null,
    val pronunciations: List<SayItLike> = emptyList(),
    val updated_at: String? = null,
) {
    /** The list as (word, say it like) pairs, blank entries dropped. */
    fun pairs(): List<Pair<String, String>> =
        pronunciations.filter { it.word.isNotBlank() && it.say_like.isNotBlank() }.map { it.word to it.say_like }

    companion object {
        fun decode(json: JsonElement): VoiceInfo = DomovoiJson.decodeFromJsonElement(serializer(), json)

        fun decode(text: String): VoiceInfo? = runCatching { DomovoiJson.decodeFromString(serializer(), text) }.getOrNull()

        fun encode(info: VoiceInfo): String = DomovoiJson.encodeToString(serializer(), info)
    }
}

/** Where the server answers: `GET /api/voice` on the web backend, device tier. */
const val VOICE_PATH = "/api/voice"

/** The server's voice and list; throws when it does not answer (offline, or
 *  an older server without the endpoint). */
suspend fun fetchVoiceInfo(api: ApiClient): VoiceInfo = VoiceInfo.decode(api.get(VOICE_PATH))

/** Which "say it like" list is in force. */
data class PronunciationState(
    /** "server" or "default". */
    val source: String,
    val count: Int,
    /** Why the server's list was not taken. */
    val error: String?,
)

/**
 * Puts the server's list in force when there is one and every entry is
 * usable; otherwise the shipped default (a list with a bad entry is not
 * taken at all, as on the server). An empty list from the server means no
 * entries at all, as the owner left it.
 */
fun applyPronunciations(p: Phonemizer, info: VoiceInfo?): PronunciationState {
    if (info != null) {
        try {
            p.setPronunciations(info.pairs())
            return PronunciationState("server", p.pronunciations().size, null)
        } catch (e: PronunciationException) {
            p.setPronunciations(p.defaultPronunciations)
            return PronunciationState("default", p.pronunciations().size, e.message)
        }
    }
    p.setPronunciations(p.defaultPronunciations)
    return PronunciationState("default", p.pronunciations().size, null)
}

/** What can be said about the list before the converter has loaded: whose it
 *  is. A bad entry shows once it loads ([applyPronunciations]). */
fun unloadedPronunciations(info: VoiceInfo?): PronunciationState =
    if (info != null) PronunciationState("server", info.pairs().size, null)
    else PronunciationState("default", 0, null)

/**
 * [PhoneVoice.prepare]'s order. The converter and the voice run native code
 * (ONNX Runtime), so nothing is loaded for a voice that isn't downloaded:
 * opening Settings must not run it.
 */
internal suspend fun warmVoice(
    installed: suspend () -> Boolean,
    converter: suspend () -> Unit,
    model: suspend () -> Unit,
) {
    if (!installed()) return
    converter()
    model()
}

/** The phone's own choice ("Settings → Voices"). */
object PhoneVoiceChoice {
    /** Speak with whatever voice the server speaks with (the default). */
    const val SAME_AS_SERVER = "server"

    /** The voice the phone speaks with: the server's voice for
     *  [SAME_AS_SERVER] when it is one the app knows, else the chosen one;
     *  Kristin, the default, when neither is known (offline before any
     *  server answered). */
    fun effective(choice: String?, serverVoice: String?): CatalogModel {
        val wanted = if (choice == null || choice == SAME_AS_SERVER) serverVoice else choice
        return ModelCatalog.voice(wanted) ?: ModelCatalog.defaultVoice
    }

    /** A server voice the app does not know (so it speaks the default,
     *  Kristin, instead). */
    fun unknownServerVoice(serverVoice: String?): String? =
        serverVoice?.takeIf { it.isNotBlank() && ModelCatalog.voice(it) == null }

    /**
     * How the chat mic's reply is heard (owner, 2026-10-12): spoken ON the
     * phone, from the reply text, in the phone's own pick when it has one
     * and that voice is downloaded — the returned voice; else null, and the
     * audio the server sends plays ("same as the server" is that voice
     * anyway; a pick not downloaded yet has nothing to speak with).
     */
    fun replyVoiceOnPhone(choice: String?, installed: (CatalogModel) -> Boolean): CatalogModel? {
        if (choice == null || choice == SAME_AS_SERVER) return null
        val voice = ModelCatalog.voice(choice) ?: return null
        return voice.takeIf(installed)
    }
}

/** What Settings → Voices shows. */
data class PhoneVoiceUi(
    val choice: String = PhoneVoiceChoice.SAME_AS_SERVER,
    /** The server's voice (from it, or cached from it); null when unknown. */
    val serverVoice: String? = null,
    val serverInfoCached: Boolean = false,
    val effective: String = ModelCatalog.defaultVoice.id,
    val installed: Set<String> = emptySet(),
    /** The voice download is queued or running. */
    val downloading: Boolean = false,
    val downloadingId: String? = null,
    val downloadDone: Long = 0,
    val downloadNote: String? = null,
    val allowMobileData: Boolean = false,
    /** "server" (the server's list), or "default" (the shipped list). */
    val pronunciationSource: String = "default",
    val pronunciationCount: Int = 0,
    /** Why the server's list was not taken, when it was not. */
    val pronunciationError: String? = null,
    /** A sample is playing. */
    val sampling: Boolean = false,
    /** The voices with a built-in sample clip in the app (VoiceClips). */
    val clips: Set<String> = emptySet(),
) {
    val effectiveInstalled: Boolean get() = effective in installed

    /** What "play a sample" plays for the voice in use; null: no button. */
    val effectiveSample: SampleSource? get() = SampleSource.of(effectiveInstalled, effective in clips)
}

/**
 * The phone's own voice: Domovoi's Piper voice through the Kotlin port of
 * the server's converter, once the chosen voice is downloaded (Settings →
 * Voice); until then the phone's own TextToSpeech speaks. Only the voice in
 * use downloads (a WorkManager job, as the assistant's models). The
 * converter loads once from the app's assets and keeps the "say it like"
 * list the server serves on `/api/voice`, cached per server for offline.
 *
 * It is the [VoiceSource] the benchmark speaks with.
 */
class PhoneVoice(
    context: Context,
    private val api: ApiClient,
    private val prefs: Prefs,
) : VoiceSource {
    private val app = context.applicationContext
    /** Plays the built-in sample clips (Media3, built on first use). */
    private val clipPlayer: ClipPlayer by lazy { ExoClipPlayer(app) }
    /** Built off the main thread on first use (filesDir reads the disk). */
    private val store by lazy { ModelStore.forApp(app) }
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)

    private val _state = MutableStateFlow(PhoneVoiceUi())
    val state: StateFlow<PhoneVoiceUi> = _state

    private val _messages = MutableSharedFlow<String>(extraBufferCapacity = 8)
    val messages: SharedFlow<String> = _messages

    private val loadLock = Mutex()
    @Volatile private var phonemizer: Phonemizer? = null
    private var loaded: Pair<String, PiperVoice>? = null
    private var sample: PhoneSpeech? = null
    private var sampleJob: Job? = null
    @Volatile private var fetchedAtMs = 0L
    private var watchedWork: java.util.UUID? = null

    init {
        scope.launch { ModelDownloads.watchVoice(app).collect { onWork(it) } }
        scope.launch { prefs.voiceChoice.collect { refresh() } }
        scope.launch { prefs.serverUrl.collect { refresh() } }
    }

    // ── State ────────────────────────────────────────────────────────────

    /** The server's answer for the active server, from the cache. */
    private fun cachedInfo(): VoiceInfo? = prefs.voiceInfoFor(prefs.serverUrl.value)?.let(VoiceInfo::decode)

    /** Re-reads the choice, the cache and what is on disk. */
    fun refresh() {
        scope.launch(Dispatchers.IO) {
            val info = cachedInfo()
            val choice = prefs.voiceChoice.value
            val installed = ModelCatalog.voices.filter { store.isInstalled(it) }.map { it.id }.toSet()
            val clips = VoiceClips.voicesIn(runCatching { app.assets.list(VoiceClips.DIR) }.getOrNull())
            _state.update {
                it.copy(
                    choice = choice,
                    serverVoice = info?.server_voice,
                    serverInfoCached = info != null,
                    effective = PhoneVoiceChoice.effective(choice, info?.server_voice).id,
                    installed = installed,
                    clips = clips,
                )
            }
            val converter = phonemizer
            if (converter != null) {
                usePronunciations(converter, info)
            } else {
                val note = unloadedPronunciations(info)
                _state.update {
                    if (phonemizer != null) it
                    else it.copy(pronunciationSource = note.source, pronunciationCount = note.count, pronunciationError = note.error)
                }
            }
        }
    }

    /**
     * Asks the connected server for its voice and "say it like" list and
     * caches the answer for this server. Quiet on failure (no server, an
     * older server without the endpoint, offline): the cache stays.
     */
    suspend fun fetchFromServer(): Boolean {
        val url = prefs.serverUrl.value
        if (url.isBlank()) return false
        val info = runCatching { withContext(Dispatchers.IO) { fetchVoiceInfo(api) } }
            .onFailure { Log.i(TAG, "GET $VOICE_PATH: ${it.message}") }
            .getOrNull() ?: return false
        if (prefs.serverUrl.value != url) return false
        prefs.setVoiceInfo(url, VoiceInfo.encode(info))
        fetchedAtMs = System.currentTimeMillis()
        refresh()
        return true
    }

    fun setChoice(choice: String) {
        prefs.setVoiceChoice(choice)
    }

    // ── The converter ────────────────────────────────────────────────────

    /** The converter, loaded on first use from the app's assets (about half
     *  a second), with the list in force for the active server. */
    suspend fun phonemizer(): Phonemizer = phonemizer ?: loadLock.withLock {
        phonemizer ?: withContext(Dispatchers.IO) {
            val t0 = System.nanoTime()
            val files = PhonemizerFiles { path -> app.assets.open("phonemizer/$path") }
            val data = PhonemizerData.load(files)
            Phonemizer(data, OrtG2pModel.load(files)).also {
                // Stored before its note is written, so [refresh] can't
                // put the unloaded one over it.
                phonemizer = it
                usePronunciations(it, cachedInfo())
                Log.i(TAG, "converter loaded in ${(System.nanoTime() - t0) / 1_000_000} ms (${data.lex.size} words)")
            }
        }
    }

    private fun usePronunciations(p: Phonemizer, info: VoiceInfo?) {
        val applied = applyPronunciations(p, info)
        _state.update {
            it.copy(pronunciationSource = applied.source, pronunciationCount = applied.count, pronunciationError = applied.error)
        }
    }

    // ── Speaking (VoiceSource) ───────────────────────────────────────────

    override fun wantedKey(): String {
        val s = _state.value
        val voice = PhoneVoiceChoice.effective(prefs.voiceChoice.value, cachedInfo()?.server_voice)
        return if (store.isInstalled(voice) || voice.id in s.installed) voice.id else VoiceSource.ANDROID
    }

    /** The phone's own pick when the chat mic's replies are spoken on the
     *  phone with it ([PhoneVoiceChoice.replyVoiceOnPhone]); null: play the
     *  server's audio. Reads the disk. */
    suspend fun replyVoiceOnPhone(): CatalogModel? = withContext(Dispatchers.IO) {
        PhoneVoiceChoice.replyVoiceOnPhone(prefs.voiceChoice.value) { store.isInstalled(it) }
    }

    /** The Domovoi voice ready to speak, or null when the voice in use is
     *  not downloaded (the caller falls back to Android's TextToSpeech). */
    override suspend fun open(): PhoneSpeech? {
        if (System.currentTimeMillis() - fetchedAtMs > REFETCH_MS) withTimeoutOrNull(FETCH_TIMEOUT_MS) { fetchFromServer() }
        return openOnPhone()
    }

    /** [open] without asking the server for its voice and list first: the
     *  on-device assistant, which never talks to a server, speaks with what
     *  the phone already has (the pick, the cached server voice and list). */
    suspend fun openOnPhone(): PhoneSpeech? {
        val voice = PhoneVoiceChoice.effective(prefs.voiceChoice.value, cachedInfo()?.server_voice)
        // Hashed against its pin before the first load (ModelStore.verify).
        if (!withContext(Dispatchers.IO) { store.verify(voice) }) return null
        val p = phonemizer()
        val model = voiceModel(voice)
        // A voice on a phoneme set the converter doesn't write can't speak
        // through it: the caller's fallback speaks instead.
        val dialect = model.config.dialect ?: return null
        return PiperSpeechOut(p, model, voice.id, AudioTrackSink(model.sampleRate), model.config.idMap,
            PiperVoice.defaultThreads(), dialect = dialect)
    }

    /** When the voice in use is downloaded, loads it and the converter in
     *  the background, so the first sentence does not wait for them. */
    fun prepare() {
        scope.launch {
            runCatching {
                val voice = PhoneVoiceChoice.effective(prefs.voiceChoice.value, cachedInfo()?.server_voice)
                warmVoice(
                    installed = { withContext(Dispatchers.IO) { store.verify(voice) } },
                    converter = { phonemizer() },
                    model = { voiceModel(voice) },
                )
            }.onFailure { Log.w(TAG, "prepare: ${it.message}") }
        }
    }

    /** The voice's model, loaded once (one at a time: a new voice replaces the old). */
    private suspend fun voiceModel(voice: CatalogModel): PiperVoice =
        loadLock.withLock {
            withContext(Dispatchers.IO) {
                loaded?.takeIf { it.first == voice.id }?.second ?: run {
                    loaded?.second?.close()
                    loaded = null
                    val config = PiperConfig.parse(store.fileFor(voice, voice.files.first { it.path.endsWith(".onnx.json") }).readText())
                    val onnx = store.fileFor(voice, voice.files.first { it.path.endsWith(".onnx") })
                    val t0 = System.nanoTime()
                    PiperVoice(onnx, config, PiperVoice.defaultThreads()).also {
                        loaded = voice.id to it
                        Log.i(TAG, "${voice.id} loaded in ${(System.nanoTime() - t0) / 1_000_000} ms, " +
                            "${PiperVoice.defaultThreads()} threads")
                    }
                }
            }
        }

    /** Plays a sample of the voice in use: the sample line in it once it
     *  is downloaded, its built-in clip until then, never another voice
     *  (Android's own voice once answered here, so all three sounded the
     *  same). No sample to play: nothing happens (the card shows no button
     *  then). Again: stops it. */
    fun playSample() {
        if (_state.value.sampling) {
            stopSample()
            return
        }
        val ui = _state.value
        val source = ui.effectiveSample ?: return
        _state.update { it.copy(sampling = true) }
        sampleJob = scope.launch {
            try {
                val out = if (source == SampleSource.VOICE) open() else null
                if (out != null) {
                    sample = out
                    out.speak(SAMPLE_LINE)
                } else if (ui.effective in ui.clips) {
                    clipPlayer.play(VoiceClips.assetPath(ui.effective))
                } else {
                    _messages.tryEmit("the voice can't play a sample right now")
                }
            } catch (e: kotlinx.coroutines.CancellationException) {
                throw e
            } catch (e: Throwable) {
                _messages.tryEmit("the sample could not play: ${e.message ?: e.javaClass.simpleName}")
            } finally {
                sample?.close()
                sample = null
                _state.update { it.copy(sampling = false) }
            }
        }
    }

    fun stopSample() {
        sample?.stop()
        sampleJob?.cancel()
    }

    // ── Download ─────────────────────────────────────────────────────────

    /** Downloads the voice in use (only that one). */
    fun download() {
        val voice = ModelCatalog.voice(_state.value.effective) ?: return
        ModelDownloads.startVoice(app, voice, _state.value.allowMobileData)
        _state.update { it.copy(downloading = true, downloadingId = voice.id, downloadNote = "starting") }
        _messages.tryEmit("downloading ${voice.name}; it carries on if you leave the app")
    }

    fun setAllowMobileData(allow: Boolean) {
        _state.update { it.copy(allowMobileData = allow) }
        if (_state.value.downloading) download()
    }

    /** Stops the download; what it fetched stays, and the next one resumes. */
    fun pauseDownload() {
        ModelDownloads.pauseVoice(app)
    }

    fun delete(voice: CatalogModel) {
        scope.launch(Dispatchers.IO) {
            loadLock.withLock {
                if (loaded?.first == voice.id) {
                    loaded?.second?.close()
                    loaded = null
                }
            }
            val ok = store.delete(voice)
            _messages.tryEmit(if (ok) "${voice.name} deleted" else "could not delete ${voice.name}")
            refresh()
        }
    }

    private fun onWork(info: WorkInfo?) {
        val status = describeDownload(
            state = info?.state,
            attempts = info?.runAttemptCount ?: 0,
            mobileData = info?.tags?.contains(ModelDownloads.TAG_MOBILE_DATA) == true,
            error = info?.let(ModelDownloads::errorOf),
        )
        val progress = info?.takeIf { it.state == WorkInfo.State.RUNNING }?.progress?.let(DownloadProgress::from)
        _state.update {
            it.copy(
                downloading = status.active,
                downloadNote = status.note,
                downloadingId = progress?.modelId ?: it.downloadingId.takeIf { _ -> status.active },
                downloadDone = progress?.modelDone ?: it.downloadDone,
            )
        }
        if (info == null) return
        if (!info.state.isFinished) {
            watchedWork = info.id
            return
        }
        refresh()
        if (info.id == watchedWork) {
            watchedWork = null
            when (info.state) {
                WorkInfo.State.SUCCEEDED -> _messages.tryEmit("voice downloaded and verified")
                WorkInfo.State.FAILED -> _messages.tryEmit("voice download failed: ${status.note}")
                else -> {}
            }
        }
    }

    companion object {
        private const val TAG = "PhoneVoice"
        private const val REFETCH_MS = 10 * 60_000L
        private const val FETCH_TIMEOUT_MS = 2_500L

        /** What "play a sample" says. */
        val SAMPLE_LINE = VoiceSamples.LINES[4]
    }
}
