package com.domovoi.app.assistant

import android.content.ComponentCallbacks2
import androidx.work.WorkInfo
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.flow
import kotlinx.coroutines.launch
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import java.io.File
import java.nio.file.Files
import java.time.ZoneId
import java.time.ZonedDateTime
import java.util.Locale
import java.util.concurrent.CopyOnWriteArrayList

/**
 * The assistant's controller with fakes for the download job and the
 * model: the Wi-Fi-only rule, pause and cancel, the download's progress and
 * end, the RAM floor, the engine's load / reuse / unload, and a text chat
 * saved on the phone.
 */
class AssistantControllerTest {
    private val root: File = Files.createTempDirectory("assistant-ctl").toFile()
    private val store = ModelStore(File(root, "models"))
    private val conversations = ConversationStore(File(root, "assistant"))
    private val settings = MemoryAssistantSettings()
    private val jobs = FakeJobs()
    private val engines = CopyOnWriteArrayList<ScriptedEngine>()
    @Volatile private var configure: (ScriptedEngine) -> Unit = {}
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    private val said = CopyOnWriteArrayList<String>()
    private var beforeLoads = 0

    private val llm = CatalogModel(
        "test-llm", "Test LLM", ModelKind.LLM,
        listOf(ModelFile("model.litertlm", "https://example.org/model.litertlm", 100, zerosSha256(100))),
        "Apache-2.0", "https://example.org/license",
    )

    @After fun tearDown() {
        scope.cancel()
        root.deleteRecursively()
    }

    /** The phone's clock, when a test sets it; the real one otherwise. */
    @Volatile private var nowMs: Long? = null
    @Volatile private var style = ClockStyle(LA, Locale.US, is24Hour = false)

    private fun controller(
        memoryGib: Double = 7.6,
        models: List<CatalogModel> = listOf(llm),
        unloadAfterMs: Long = 60_000,
        titleDelayMs: Long = 0,
        helpIndex: HelpIndex? = null,
        drafts: com.domovoi.app.assistant.drafts.PhoneDraftStore? = null,
        voiceKit: VoiceKit? = null,
    ): AssistantController = AssistantController(
        memory = PhoneMemory((memoryGib * (1L shl 30)).toLong(), lowRamDevice = false),
        store = store,
        conversations = conversations,
        jobs = jobs,
        settings = settings,
        newEngine = { ScriptedEngine().also { configure(it); engines += it } },
        scope = scope,
        beforeLoad = { beforeLoads++ },
        unloadAfterMs = unloadAfterMs,
        titleDelayMs = titleDelayMs,
        models = models,
        clock = { nowMs ?: System.currentTimeMillis() },
        clockStyle = { style },
        helpIndex = { helpIndex },
        drafts = drafts,
        voiceKit = voiceKit,
    ).also { c -> scope.launch(start = CoroutineStart.UNDISPATCHED) { c.messages.collect { said += it } } }

    private fun install(m: CatalogModel = llm) {
        m.files.forEach { f -> store.fileFor(m, f).apply { parentFile!!.mkdirs(); writeBytes(ByteArray(f.size.toInt())) } }
        store.markInstalled(m)
    }

    /** Polls [ok] (often a read of the saved file) every 25 ms: each read
     *  holds the file open, and on Windows a save can't replace it then
     *  (data/AtomicFiles.kt retries; a 5 ms poll kept it busy). A timeout
     *  says what the controller said, a failed save among it. 20 s, not 5:
     *  CI's shared runners are slow, and only a failing run waits it out. */
    private fun until(what: String, timeoutMs: Long = 20_000, ok: () -> Boolean) {
        val end = System.currentTimeMillis() + timeoutMs
        while (!ok()) {
            if (System.currentTimeMillis() > end) fail("timed out waiting for: $what; said: $said")
            Thread.sleep(25)
        }
    }

    private fun AssistantController.ui() = state.value

    private fun job(state: WorkInfo.State, progress: DownloadProgress? = null, error: String? = null, id: String = "job-1") =
        DownloadJob(id, state, 0, false, setOf(llm.id), error, progress)

    // ── The RAM floor ───────────────────────────────────────────────────

    @Test fun aPhoneUnderTheFloorNeverStartsADownload() {
        val c = controller(memoryGib = 5.6)
        until("the first read") { c.ui().setup !is ModelSetup.Checking }
        assertEquals(DeviceTier.Unsupported, c.ui().tier)
        c.download()
        c.prepare()
        assertEquals(emptyList<Any>(), jobs.starts)
        assertTrue(engines.isEmpty())
    }

    // ── The download ────────────────────────────────────────────────────

    @Test fun theDownloadWaitsForWifiUnlessMobileDataIsAllowed() {
        val c = controller()
        until("the first read") { c.ui().setup is ModelSetup.Missing }
        assertFalse(c.ui().allowMobileData)
        c.download()
        assertEquals(listOf(listOf("test-llm") to false), jobs.starts)
        assertTrue(c.ui().setup is ModelSetup.Downloading)
        until("the job is seen") { (c.ui().setup as? ModelSetup.Downloading)?.note == "waiting for Wi-Fi" }

        // Switching while the job waits restarts it under the new rule.
        c.setAllowMobileData(true)
        assertEquals(listOf("test-llm") to true, jobs.starts.last())
        assertTrue(settings.allowMobileData)
        until("the new job is seen") { (c.ui().setup as? ModelSetup.Downloading)?.note == "waiting for a network" }
        c.setAllowMobileData(false)
        assertEquals(listOf("test-llm") to false, jobs.starts.last())
        until("toasts") { said.contains("download started; it carries on if you leave the app") && said.contains("the download waits for Wi-Fi") }
    }

    @Test fun progressThenAVerifiedInstall() {
        val c = controller()
        until("the first read") { c.ui().setup is ModelSetup.Missing }
        c.download()
        jobs.flow.value = job(WorkInfo.State.RUNNING, DownloadProgress("test-llm", 40, 100, 40, 100))
        until("progress") { (c.ui().setup as? ModelSetup.Downloading)?.bytesDone == 40L }
        install()
        jobs.flow.value = job(WorkInfo.State.SUCCEEDED)
        until("installed") { c.ui().installed }
        until("the toast") { "the model is downloaded and checked" in said }
        assertNotNull(c.ui().lastDownloadMs)
        assertNotNull(settings.lastDownloadMs)
        assertNull(settings.downloadStartedAt)
    }

    @Test fun aFailedDownloadSaysWhyAndOffersItAgain() {
        val c = controller()
        until("the first read") { c.ui().setup is ModelSetup.Missing }
        c.download()
        jobs.flow.value = job(WorkInfo.State.RUNNING, DownloadProgress("test-llm", 10, 100, 10, 100))
        until("running") { (c.ui().setup as? ModelSetup.Downloading)?.bytesDone == 10L }
        jobs.flow.value = job(WorkInfo.State.FAILED, error = "Test LLM: model.litertlm failed its checksum")
        until("failed") { (c.ui().setup as? ModelSetup.Missing)?.lastError?.contains("checksum") == true }
        until("the toast") { said.any { it.startsWith("download failed:") } }
        c.download()
        assertEquals(2, jobs.starts.size)
    }

    @Test fun notEnoughRoomMeansNoDownload() {
        val huge = llm.copy(files = listOf(llm.files[0].copy(size = Long.MAX_VALUE / 4)))
        val c = controller(models = listOf(huge))
        until("the free space") { c.ui().freeBytes != null }
        assertTrue(c.ui().notEnoughSpace)
        c.download()
        assertEquals(emptyList<Any>(), jobs.starts)
        until("the toast") { said.any { it.startsWith("not enough free space") } }
    }

    @Test fun pauseKeepsThePartialFileAndCancelDeletesIt() {
        val part = File(store.dir(llm), "model.litertlm.part").apply { parentFile!!.mkdirs(); writeBytes(ByteArray(30)) }
        val c = controller()
        until("the partial is seen") { (c.ui().setup as? ModelSetup.Missing)?.bytesDone == 30L }
        c.download()
        until("running") { c.ui().setup is ModelSetup.Downloading }
        c.pauseDownload()
        assertEquals(1, jobs.stops)
        until("paused") { (c.ui().setup as? ModelSetup.Missing)?.bytesDone == 30L }
        assertTrue(part.isFile)

        // A running download, cancelled: stopped, and its partial file goes.
        c.download()
        until("running again") { (c.ui().setup as? ModelSetup.Downloading)?.note == "waiting for Wi-Fi" }
        c.cancelDownload()
        until("cancelled") { (c.ui().setup as? ModelSetup.Missing)?.bytesDone == 0L }
        assertFalse(part.exists())
        assertEquals(2, jobs.stops)
        until("the toast") { "download cancelled" in said }

        // A paused one's partial file, thrown away.
        part.writeBytes(ByteArray(10))
        c.refresh()
        until("the new partial") { (c.ui().setup as? ModelSetup.Missing)?.bytesDone == 10L }
        c.cancelDownload()
        until("deleted") { (c.ui().setup as? ModelSetup.Missing)?.bytesDone == 0L }
        until("the toast") { "partial download deleted" in said }
    }

    @Test fun deletingTheModelFreesItsSpaceAndUnloadsIt() {
        install()
        val c = controller()
        until("installed") { c.ui().installed }
        c.screenShown()
        until("loaded") { c.ui().engine is EngineState.Ready }
        c.deleteModel()
        until("deleted") { (c.ui().setup as? ModelSetup.Missing)?.bytesDone == 0L }
        assertFalse(store.dir(llm).exists())
        assertEquals(1, engines.single().closes)
        assertEquals(EngineState.Unloaded, c.ui().engine)
        until("the toast") { said.any { it.startsWith("model deleted;") && it.endsWith("freed") } }
    }

    @Test fun filesDeletedElsewhereTakeTheModelOutOfMemory() {
        install()
        val c = controller()
        until("installed") { c.ui().installed }
        c.screenShown()
        until("loaded") { c.ui().engine is EngineState.Ready }
        store.delete(llm)   // the benchmark card's delete
        c.refresh()
        until("unloaded") { c.ui().engine == EngineState.Unloaded && c.ui().setup is ModelSetup.Missing }
        assertEquals(1, engines.single().closes)
    }

    // ── The engine ──────────────────────────────────────────────────────

    @Test fun theModelLoadsOnTheCpuWhenTheScreenShowsAndIsReused() {
        install()
        val c = controller()
        until("installed") { c.ui().installed }
        assertEquals(LlmBackend.CPU, c.ui().backend)   // owner decision: CPU by default
        c.screenShown()
        until("loaded") { c.ui().engine is EngineState.Ready }
        assertEquals(listOf(LlmBackend.CPU), engines.single().loads)
        assertEquals(1, beforeLoads)   // the benchmark's copy is freed first

        c.send("Why is the sky blue?")
        until("replied") { !c.ui().replying && c.ui().conversation.messages.size == 2 }
        c.send("And at sunset?")
        until("replied again") { !c.ui().replying && c.ui().conversation.messages.size == 4 }
        assertEquals(1, engines.size)
        assertEquals(
            listOf(ChatTurn(true, "Why is the sky blue?"), ChatTurn(false, "Hello there."), ChatTurn(true, "And at sunset?")),
            engines.single().replies.last(),
        )
        assertEquals(Persona.SYSTEM_PROMPT, engines.single().systems.last())
    }

    /** Review round 1: only a message that clearly means the draft revises
     *  it; "shorter" alone only right after the draft's reply; the card's
     *  Revise box revises whatever it says. */
    @Test fun onlyAMessageThatMeansTheDraftRevisesIt() {
        install()
        val drafts = com.domovoi.app.assistant.drafts.PhoneDraftStore(File(root, "drafts"))
        val c = controller(drafts = drafts)
        until("installed") { c.ui().installed }
        c.screenShown()
        until("loaded") { c.ui().engine is EngineState.Ready }
        fun turn(n: Int, script: String, send: () -> Unit) {
            engines.single().script = listOf(script)
            send()
            until("reply $n") { !c.ui().replying && c.ui().conversation.messages.size == n }
        }
        val letter = "Dear Ms. Lee,\n\nI am applying for the warehouse job.\n\nSam Lee"
        turn(2, letter) { c.send("write a cover letter for Acme") }
        val id = c.ui().conversation.messages.last().draft!!.id
        val conv = c.ui().conversation.id
        turn(4, "Sure.") { c.send("turn on the kitchen lights") }
        assertNull(c.ui().conversation.messages.last().draft)
        turn(6, "Fine.") { c.send("more formal") }   // not right after the draft's reply
        assertNull(c.ui().conversation.messages.last().draft)
        assertEquals(1, drafts.load(conv, id)!!.latest)
        turn(8, letter.replace("I am", "I would like to be considered as")) { c.reviseDraft(id, "less stiff in the middle") }
        assertEquals("revise", c.ui().conversation.messages.last().draft!!.action)
        turn(10, "Dear Ms. Lee,\n\nI am applying.\n\nSam Lee") { c.send("shorter") }   // right after it
        assertEquals(3, drafts.load(conv, id)!!.latest)
        assertEquals(listOf(null, "less stiff in the middle", "shorter"), drafts.load(conv, id)!!.versions.map { it.instruction })
    }

    /** Review round 2 (revise-leak.txt): Revise-box words the clock would
     *  answer are still a revision, and nothing is left pending for the
     *  next ordinary message. */
    @Test fun aReviseBoxTurnIsARevisionAndLeavesNothingPending() {
        install()
        val drafts = com.domovoi.app.assistant.drafts.PhoneDraftStore(File(root, "drafts"))
        val c = controller(drafts = drafts)
        until("installed") { c.ui().installed }
        c.screenShown()
        until("loaded") { c.ui().engine is EngineState.Ready }
        fun turn(n: Int, script: String, send: () -> Unit) {
            engines.single().script = listOf(script)
            send()
            until("reply $n") { !c.ui().replying && c.ui().conversation.messages.size == n }
        }
        val letter = "Dear Ms. Lee,\n\nI am applying for the warehouse job.\n\nSam Lee"
        turn(2, letter) { c.send("write a cover letter for Acme") }
        val id = c.ui().conversation.messages.last().draft!!.id
        val conv = c.ui().conversation.id
        turn(4, "Dear Ms. Lee,\n\nToday I am applying.\n\nSam Lee") { c.reviseDraft(id, "what's the date today") }
        val revised = c.ui().conversation.messages.last()
        assertEquals("revise", revised.draft?.action)
        assertFalse(revised.fromClock)
        turn(6, "Why did the chicken cross the road?") { c.send("tell me a joke") }
        assertNull(c.ui().conversation.messages.last().draft)
        assertEquals(2, drafts.load(conv, id)!!.latest)
        // Refused while a reply is written: false, so the box keeps its words.
        val gate = CompletableDeferred<Unit>()
        engines.single().gate = gate
        engines.single().script = listOf("Once", " upon a time.")
        c.send("tell me a story")
        until("replying") { c.ui().replying && c.ui().conversation.messages.lastOrNull()?.text == "Once" }
        assertFalse(c.reviseDraft(id, "shorter"))
        gate.complete(Unit)
        until("story told") { !c.ui().replying && c.ui().conversation.messages.size == 8 }
        assertNull(c.ui().conversation.messages.last().draft)
        assertEquals(2, drafts.load(conv, id)!!.latest)
    }

    @Test fun theGpuIsOptInAndAFailedLoadSaysSo() {
        install()
        val c = controller()
        until("installed") { c.ui().installed }
        c.setBackend(LlmBackend.GPU)
        assertEquals(LlmBackend.GPU, settings.backend)
        configure = { it.failLoad = IllegalStateException("no OpenCL") }
        c.screenShown()
        until("failed") { c.ui().engine is EngineState.Failed }
        assertEquals(EngineState.Failed(LlmBackend.GPU, "no OpenCL"), c.ui().engine)

        c.send("hello?")
        until("answered with the reason") { !c.ui().replying && c.ui().conversation.messages.size == 2 }
        val reply = c.ui().conversation.messages.last()
        assertEquals("The model could not start: no OpenCL", reply.error)

        configure = {}
        c.setBackend(LlmBackend.CPU)
        until("loaded on the cpu") { (c.ui().engine as? EngineState.Ready)?.backend == LlmBackend.CPU }
        assertEquals(listOf(LlmBackend.GPU), engines.first().loads)
        assertEquals(listOf(LlmBackend.CPU), engines.last().loads)
    }

    /** A voice whose warm-up lasts until [warm] opens: it keeps the load job
     *  alive after the model's load has ended. */
    private fun slowVoice(warm: CompletableDeferred<Unit>) = object : VoiceKit {
        override val mic = MicCapture(source = { FakeAudioSource(emptyList()) })
        override suspend fun detector(): SpeechDetector = error("no voice turn here")
        override suspend fun recognizer(): SpeechToText = error("no voice turn here")
        override suspend fun speech(): SpeechOut = error("no voice turn here")
        override val voiceName: String? = null
        override suspend fun warmUp() = warm.await()
        override fun close() {}
    }

    /** The screen up and the first load on the CPU held at [load]. Waits for
     *  the controller's start to be over first, so only the screen's own
     *  call starts a load. */
    private fun loadHeld(load: CompletableDeferred<Unit>, warm: CompletableDeferred<Unit>, fails: Boolean): AssistantController {
        install()
        configure = {
            it.loadGate = load
            if (fails) it.failLoad = IllegalStateException("no OpenCL")
        }
        val c = controller(voiceKit = slowVoice(warm))
        until("started") { jobs.flow.subscriptionCount.value > 0 }
        c.screenShown()
        until("loading") { engines.singleOrNull()?.loads?.isNotEmpty() == true }
        configure = {}
        return c
    }

    private fun switchWhileLoading(fails: Boolean) {
        val load = CompletableDeferred<Unit>()
        val warm = CompletableDeferred<Unit>()
        val c = loadHeld(load, warm, fails)
        c.setBackend(LlmBackend.GPU)
        load.complete(Unit)
        // The warm-up is still held: the new load must not wait for it, nor
        // be skipped because of it.
        until("loaded on the gpu") { (c.ui().engine as? EngineState.Ready)?.backend == LlmBackend.GPU }
        assertEquals(listOf(LlmBackend.CPU), engines.first().loads)
        assertEquals(listOf(LlmBackend.GPU), engines.last().loads)
        warm.complete(Unit)
    }

    @Test fun switchingTheBackendDuringALoadThatFailsStillLoadsTheNewOne() = switchWhileLoading(fails = true)

    @Test fun switchingTheBackendDuringALoadThatWorksReloadsOnTheNewOne() {
        switchWhileLoading(fails = false)
        assertEquals(1, engines.first().closes)
    }

    @Test fun switchingTheBackendTwiceDuringALoadEndsOnTheLastChoice() {
        val load = CompletableDeferred<Unit>()
        val warm = CompletableDeferred<Unit>()
        val c = loadHeld(load, warm, fails = false)
        c.setBackend(LlmBackend.GPU)
        c.setBackend(LlmBackend.CPU)
        c.setBackend(LlmBackend.GPU)
        load.complete(Unit)
        until("loaded on the gpu") { (c.ui().engine as? EngineState.Ready)?.backend == LlmBackend.GPU }
        Thread.sleep(200)
        assertEquals(LlmBackend.GPU, (c.ui().engine as? EngineState.Ready)?.backend)
        warm.complete(Unit)
    }

    @Test fun retryWorksWhileTheVoiceIsStillWarmingUp() {
        val load = CompletableDeferred<Unit>()
        val warm = CompletableDeferred<Unit>()
        val c = loadHeld(load, warm, fails = true)
        load.complete(Unit)
        until("failed") { c.ui().engine is EngineState.Failed }
        c.retryLoad()
        until("loaded") { c.ui().engine is EngineState.Ready }
        warm.complete(Unit)
    }

    @Test fun theModelLeavesMemoryAfterTheScreenDoesAndReturnsWithIt() {
        install()
        val c = controller(unloadAfterMs = 100)
        until("installed") { c.ui().installed }
        c.screenShown()
        until("loaded") { c.ui().engine is EngineState.Ready }
        c.screenHidden()
        until("unloaded") { c.ui().engine == EngineState.Unloaded }
        assertEquals(1, engines.single().closes)

        c.screenShown()
        until("loaded again") { c.ui().engine is EngineState.Ready && engines.size == 2 }
        // Back before the timer ran out: it stays.
        c.screenHidden()
        c.screenShown()
        Thread.sleep(300)
        assertTrue(c.ui().engine is EngineState.Ready)
        assertEquals(0, engines.last().closes)
    }

    @Test fun androidAskingForMemoryFreesTheModel() {
        install()
        val c = controller()
        until("installed") { c.ui().installed }
        c.screenShown()
        until("loaded") { c.ui().engine is EngineState.Ready }
        c.onTrimMemory(ComponentCallbacks2.TRIM_MEMORY_UI_HIDDEN)
        Thread.sleep(100)
        assertTrue("hiding the UI alone keeps it", c.ui().engine is EngineState.Ready)
        c.onTrimMemory(ComponentCallbacks2.TRIM_MEMORY_BACKGROUND)
        until("unloaded") { c.ui().engine == EngineState.Unloaded }
        assertEquals(1, engines.single().closes)
    }

    // ── The conversation ────────────────────────────────────────────────

    @Test fun aReplyStreamsAndIsKeptOnThePhone() {
        install()
        val c = controller()
        until("installed") { c.ui().installed }
        c.send("  Why is the sky blue?  ")
        until("replied") { !c.ui().replying && c.ui().conversation.messages.size == 2 }
        val (q, a) = c.ui().conversation.messages
        assertEquals(Speaker.USER, q.from)
        assertEquals("Why is the sky blue?", q.text)
        assertEquals("Hello there.", a.text)
        assertEquals(Speaker.DOMOVOI, a.from)
        assertNotNull(a.firstTextMs)
        assertEquals(25.0, a.tokensPerS!!, 0.0)
        assertEquals("cpu", a.backend)
        assertNull(a.error)

        val id = c.ui().conversation.id
        assertEquals(settings.currentConversation, id)
        until("saved") { conversations.load(id) == c.ui().conversation }
        until("listed") { c.ui().history.map { it.id } == listOf(id) }
        assertEquals("Why is the sky blue?", c.ui().history.single().title)

        // Blank, or while a reply is written: nothing is sent.
        c.send("   ")
        assertEquals(2, c.ui().conversation.messages.size)
    }

    // ── The phone's clock ───────────────────────────────────────────────

    @Test fun aTimeQuestionIsAnsweredFromThePhoneClockWithoutTheModel() {
        nowMs = OCT_15_1542
        install()
        val c = controller()
        until("installed") { c.ui().installed }
        c.send("What time is it?")
        until("answered") { !c.ui().replying && c.ui().conversation.messages.size == 2 }
        val a = c.ui().conversation.messages.last()
        assertEquals(Speaker.DOMOVOI, a.from)
        assertEquals("It's 3:42 PM.", a.text)
        assertNull(a.error)
        assertNotNull(a.firstTextMs)
        assertTrue(a.fromClock)
        assertNull(a.backend)
        assertNull(a.tokensPerS)
        assertEquals("the phone's clock", c.draftReport(c.ui().conversation, 1)!!.modelLine())
        assertTrue("no model was loaded for it", engines.isEmpty())
        assertEquals(EngineState.Unloaded, c.ui().engine)
        until("saved") { conversations.load(c.ui().conversation.id)?.messages?.lastOrNull()?.text == "It's 3:42 PM." }

        // The 24-hour setting and the date, read at the time of asking.
        style = style.copy(is24Hour = true)
        nowMs = OCT_15_1542 + 60 * 60_000L
        c.send("whats todays date")
        until("answered again") { !c.ui().replying && c.ui().conversation.messages.size == 4 }
        assertEquals("Today is Thursday, October 15, 2026.", c.ui().conversation.messages.last().text)
        c.send("what time is it now")
        until("and again") { !c.ui().replying && c.ui().conversation.messages.size == 6 }
        assertEquals("It's 16:42.", c.ui().conversation.messages.last().text)
        assertTrue(engines.isEmpty())
    }

    // ── Help from the manual on the phone (LocalHelp) ───────────────────

    @Test fun aHelpQuestionTheManualAnswersGivesTheModelPassagesAndNamesTheSources() {
        install()
        val index = LocalHelpTest.reposManual()
        val c = controller(helpIndex = index)
        until("installed") { c.ui().installed }
        c.send("How do I add a room?")
        until("replied") { !c.ui().replying && c.ui().conversation.messages.size == 2 }
        val engine = engines.single()
        val asked = engine.replies.last().last()
        assertTrue(asked.fromUser)
        assertTrue(asked.text, asked.text.startsWith("[From the Domovoi manual. Answer only from these; if they don't answer it, say exactly: The manual doesn't cover that.]"))
        assertTrue(asked.text, asked.text.endsWith("Question: How do I add a room?"))
        assertEquals(Persona.SYSTEM_PROMPT, engine.systems.last())
        val reply = c.ui().conversation.messages.last().text
        assertTrue(reply, reply.startsWith("Hello there.\n\nFrom: "))
        assertTrue(reply, reply.contains("Rooms and devices → "))
        // What is kept is the question as asked, not the manual's block.
        assertEquals("How do I add a room?", c.ui().conversation.messages.first().text)
    }

    @Test fun aHelpQuestionTheManualDoesntCoverIsSaidSoWithoutTheModel() {
        install()
        val c = controller(helpIndex = LocalHelpTest.reposManual())
        until("installed") { c.ui().installed }
        c.send("How do I paint the dashboard purple?")
        until("answered") { !c.ui().replying && c.ui().conversation.messages.size == 2 }
        assertEquals(LocalHelp.NOT_COVERED, c.ui().conversation.messages.last().text)
        assertTrue("no model was loaded for it", engines.isEmpty())

        // About the screen: the note that this phone can't read screenshots.
        c.send("Why is there a purple giraffe on my screen?")
        until("answered again") { !c.ui().replying && c.ui().conversation.messages.size == 4 }
        assertEquals("${LocalHelp.NOT_COVERED}\n\n${LocalHelp.SCREENSHOT_NOTE}", c.ui().conversation.messages.last().text)
        assertTrue(engines.isEmpty())

        // Not about Domovoi: the model, as ever, with nothing added.
        c.send("How do I bake bread?")
        until("the model answered") { !c.ui().replying && c.ui().conversation.messages.size == 6 }
        assertEquals("Hello there.", c.ui().conversation.messages.last().text)
        assertEquals("How do I bake bread?", engines.single().replies.last().last().text)
    }

    @Test fun everyModelTurnIsToldThePhoneClockAsItIsThen() {
        nowMs = OCT_15_1542
        install()
        val c = controller()
        until("installed") { c.ui().installed }
        // Not a clock question: the model answers it, told the clock.
        c.send("What time is it in Tokyo?")
        until("replied") { !c.ui().replying && c.ui().conversation.messages.size == 2 }
        val engine = engines.single()
        assertFalse("a model's reply", c.ui().conversation.messages.last().fromClock)
        assertEquals(Persona.SYSTEM_PROMPT, engine.systems.last())
        assertEquals(
            "The phone's clock says it is Thursday, October 15, 2026, 3:42 PM, Pacific Daylight Time " +
                "(America/Los_Angeles, UTC-07:00).",
            engine.nows.last(),
        )

        // Minutes later, the next turn is told the new time; the system
        // prompt stays the same, so the kept conversation can continue.
        nowMs = OCT_15_1542 + 25 * 60_000L
        c.send("How long until Friday?")
        until("replied again") { !c.ui().replying && c.ui().conversation.messages.size == 4 }
        assertEquals(listOf(Persona.SYSTEM_PROMPT, Persona.SYSTEM_PROMPT), engine.systems.toList())
        assertTrue(engine.nows.last(), engine.nows.last().contains(", 4:07 PM, "))

        // A clock answer in between is part of what the model sees next.
        c.send("what day is it")
        until("the clock answered") { !c.ui().replying && c.ui().conversation.messages.size == 6 }
        assertEquals("It's Thursday.", c.ui().conversation.messages.last().text)
        assertEquals(2, engine.replies.size)
        c.send("And tomorrow?")
        until("replied a third time") { !c.ui().replying && c.ui().conversation.messages.size == 8 }
        assertEquals(
            listOf(ChatTurn(true, "what day is it"), ChatTurn(false, "It's Thursday."), ChatTurn(true, "And tomorrow?")),
            engine.replies.last().takeLast(3),
        )
    }

    @Test fun stopKeepsWhatWasWritten() {
        install()
        val gate = CompletableDeferred<Unit>()
        configure = { it.gate = gate }
        val c = controller()
        until("installed") { c.ui().installed }
        c.send("Tell me a long story.")
        until("the first words") { c.ui().conversation.messages.lastOrNull()?.text == "Hello" }
        assertFalse(c.ui().thinking)
        assertTrue(c.ui().replying)
        c.send("ignored while replying")
        c.stop()
        until("stopped") { !c.ui().replying }
        val last = c.ui().conversation.messages.last()
        assertEquals("Hello", last.text)
        assertTrue(last.stopped)
        assertTrue(engines.single().cancels >= 1)
        assertEquals(2, c.ui().conversation.messages.size)
        until("saved") { conversations.load(c.ui().conversation.id)?.messages?.lastOrNull()?.stopped == true }
    }

    @Test fun aNewConversationOpeningAnOldOneDeletingAndClearingAll() {
        install()
        val c = controller()
        until("installed") { c.ui().installed }
        c.send("first")
        until("replied") { !c.ui().replying && c.ui().conversation.messages.size == 2 }
        val first = c.ui().conversation.id
        c.newConversation()
        until("a fresh one") { c.ui().conversation.messages.isEmpty() && c.ui().conversation.id != first }
        assertNull(settings.currentConversation)
        c.send("second")
        until("replied") { !c.ui().replying && c.ui().conversation.messages.size == 2 }
        val second = c.ui().conversation.id
        until("both listed") { c.ui().history.map { it.id }.toSet() == setOf(first, second) }

        c.open(first)
        until("opened") { c.ui().conversation.id == first }
        assertEquals(first, settings.currentConversation)

        c.delete(first)
        until("deleted") { c.ui().history.map { it.id } == listOf(second) && c.ui().conversation.id != first }
        assertNull(conversations.load(first))

        c.clearAll()
        until("cleared") { c.ui().history.isEmpty() }
        assertEquals(emptyList<ConversationSummary>(), conversations.list())
        assertTrue(c.ui().conversation.messages.isEmpty())
        assertNull(settings.currentConversation)
        until("the toast") { "conversations cleared" in said }
    }

    // ── History and titles (assistant plan part 7) ──────────────────────

    @Test fun theModelTitlesAChatOnceAfterItsFirstReply() {
        install()
        configure = { it.title = "\"Sky Colour Question.\"" }
        val c = controller()
        until("installed") { c.ui().installed }
        c.send("Why is the sky blue at noon?")
        until("replied") { !c.ui().replying && c.ui().conversation.messages.size == 2 }
        val id = c.ui().conversation.id
        // Right away, the first five words; then the model's title, cleaned.
        until("the model's title") { c.ui().history.singleOrNull()?.title == "Sky Colour Question" }
        val engine = engines.single()
        assertEquals(listOf(ChatTitles.SYSTEM to ChatTitles.prompt("Why is the sky blue at noon?", "Hello there.")), engine.titleCalls.toList())
        until("saved") { conversations.load(id)?.titled == true }
        assertEquals("Sky Colour Question", c.ui().conversation.title)
        // Once: the next reply doesn't ask again, and the kept conversation
        // was never what the title went through.
        c.send("And at sunset?")
        until("replied again") { !c.ui().replying && c.ui().conversation.messages.size == 4 }
        Thread.sleep(200)
        assertEquals(1, engine.titleCalls.size)
        assertEquals(2, engine.replies.size)
    }

    @Test fun theNextQuestionStopsTheTitleAndItIsWrittenAfterThatReply() {
        install()
        val gate = CompletableDeferred<Unit>()
        configure = { it.title = "Dinner Plans"; it.titleGate = gate }
        val c = controller()
        until("installed") { c.ui().installed }
        c.send("plan a dinner for six")
        until("the title asked") { engines.singleOrNull()?.titleCalls?.size == 1 }
        val engine = engines.single()
        c.send("and a dessert")
        until("replied again") { !c.ui().replying && c.ui().conversation.messages.size == 4 }
        assertEquals("the title stopped before the reply", 1, engine.titleCancels)
        assertEquals("the first words meanwhile", "plan a dinner for six", c.ui().history.single().title)
        // After that reply it runs again; this time it is let through.
        until("asked again") { engine.titleCalls.size == 2 }
        gate.complete(Unit)
        until("titled") { c.ui().history.single().title == "Dinner Plans" }
    }

    @Test fun aNameThePersonGaveIsNeverWrittenOver() {
        install()
        val gate = CompletableDeferred<Unit>()
        configure = { it.title = "Model Title"; it.titleGate = gate }
        val c = controller()
        until("installed") { c.ui().installed }
        c.send("plan a dinner")
        until("the title asked") { engines.singleOrNull()?.titleCalls?.size == 1 }
        val id = c.ui().conversation.id
        c.rename(id, "  Our dinner  ")
        until("renamed") { c.ui().history.single().title == "Our dinner" }
        gate.complete(Unit)
        Thread.sleep(200)
        assertEquals("Our dinner", c.ui().history.single().title)
        assertTrue(c.ui().history.single().titleByUser)
        c.send("more")
        until("replied") { !c.ui().replying && c.ui().conversation.messages.size == 4 }
        Thread.sleep(200)
        assertEquals("Our dinner", conversations.load(id)!!.title)
        assertEquals(1, engines.single().titleCalls.size)
        // A blank name changes nothing.
        c.rename(id, "   ")
        Thread.sleep(100)
        assertEquals("Our dinner", c.ui().history.single().title)
    }

    @Test fun anEngineWithNoTitlesKeepsTheFirstWords() {
        install()
        val c = controller()
        until("installed") { c.ui().installed }
        c.send("one two three four five six seven")
        until("replied") { !c.ui().replying && c.ui().conversation.messages.size == 2 }
        Thread.sleep(200)
        assertEquals("one two three four five…", c.ui().history.single().title)
    }

    @Test fun archiveSearchAndTryAgain() {
        install()
        val c = controller()
        until("installed") { c.ui().installed }
        c.send("lentil soup ideas")
        until("replied") { !c.ui().replying && c.ui().conversation.messages.size == 2 }
        val id = c.ui().conversation.id
        c.setArchived(id, true)
        until("archived") { c.ui().history.single().archived }
        until("the toast") { "archived" in said }
        assertTrue(conversations.load(id)!!.archived)
        assertEquals(listOf(id), kotlinx.coroutines.runBlocking { c.search("LENTIL") }.map { it.summary.id })
        c.setArchived(id, false)
        until("back") { !c.ui().history.single().archived }

        // Try again: the last reply goes, the question is answered again.
        assertTrue(c.canRetry())
        configure = {}
        engines.single().script = listOf("A better", " answer.")
        c.retry()
        until("answered again") { !c.ui().replying && c.ui().conversation.messages.lastOrNull()?.text == "A better answer." }
        assertEquals(listOf("lentil soup ideas", "A better answer."), c.ui().conversation.messages.map { it.text })
        assertEquals(listOf(ChatTurn(true, "lentil soup ideas")), engines.single().replies.last())
        until("saved") { conversations.load(id)?.messages?.size == 2 }
        assertTrue(kotlinx.coroutines.runBlocking { c.transcript(id) }!!.contains("Domovoi: A better answer."))
    }

    @Test fun aRetryThatFailsOrIsStoppedKeepsTheGoodAnswer() {
        install()
        val c = controller()
        until("installed") { c.ui().installed }
        c.send("tell me a joke")
        until("replied") { !c.ui().replying && c.ui().conversation.messages.size == 2 }
        val id = c.ui().conversation.id
        val good = c.ui().conversation.messages.last()

        // The model fails: the good answer comes back, on screen and on disk.
        engines.single().failNext = RuntimeException("out of memory")
        c.retry()
        until("restored") { !c.ui().replying && c.ui().conversation.messages.lastOrNull() == good }
        until("said why") { said.any { it.startsWith("couldn't try again: The model stopped") } }
        until("on disk") { conversations.load(id)?.messages == listOf(c.ui().conversation.messages[0], good) }

        // Stopped part-way: the earlier answer is kept as well.
        val gate = CompletableDeferred<Unit>()
        engines.single().gate = gate
        c.retry()
        until("the retry's first words") { c.ui().conversation.messages.lastOrNull()?.text == "Hello" && c.ui().replying }
        // While it runs, the disk still has the good answer.
        assertEquals(good, conversations.load(id)!!.messages.last())
        c.stop()
        until("stopped") { !c.ui().replying }
        assertEquals(good, c.ui().conversation.messages.last())
        until("on disk again") { conversations.load(id)?.messages?.last() == good }
    }

    @Test fun archiveDuringAReplyIsKeptAndNotUndoneByTheTitle() {
        install()
        val gate = CompletableDeferred<Unit>()
        configure = { it.gate = gate; it.title = "Model Title" }
        val c = controller()
        until("installed") { c.ui().installed }
        c.send("plan a dinner")
        until("writing") { c.ui().conversation.messages.lastOrNull()?.text == "Hello" }
        val id = c.ui().conversation.id
        c.setArchived(id, true)
        until("archived on screen") { c.ui().conversation.archived }
        gate.complete(Unit)
        until("titled") { conversations.load(id)?.titled == true }
        val saved = conversations.load(id)!!
        assertTrue("the title job kept the archive", saved.archived)
        assertEquals("Model Title", saved.title)
        assertEquals(2, saved.messages.size)
    }

    @Test fun aLongChatSaysWhereTheModelsViewBegins() {
        install()
        val c = controller()
        until("installed") { c.ui().installed }
        // 2,500 characters a question: past the 9,000 high mark on the fourth.
        for (n in 1..4) {
            c.send("q$n " + "x".repeat(2_500))
            until("reply $n") { !c.ui().replying && c.ui().conversation.messages.size == n * 2 }
            if (n < 4) assertNull(c.ui().conversation.windowFrom)
        }
        val from = c.ui().conversation.windowFrom!!
        assertTrue("it begins at a question", c.ui().conversation.messages[from].fromUser)
        assertTrue(from > 0)
        assertEquals(engines.single().replies.last().first().text, c.ui().conversation.messages[from].text)
        until("saved") { conversations.load(c.ui().conversation.id)?.windowFrom == from }
    }

    @Test fun theConversationOnScreenComesBackAfterARestart() {
        install()
        val first = controller()
        until("installed") { first.ui().installed }
        first.send("remember me")
        until("replied") { !first.ui().replying && first.ui().conversation.messages.size == 2 }
        val id = first.ui().conversation.id
        until("saved") { conversations.load(id)?.messages?.size == 2 }

        val again = controller()
        until("restored") { again.ui().conversation.id == id }
        assertEquals(listOf("remember me", "Hello there."), again.ui().conversation.messages.map { it.text })
    }
}

private val LA: ZoneId = ZoneId.of("America/Los_Angeles")

/** 2026-10-15 15:42:00 in Los Angeles (PDT, UTC-07:00). */
private val OCT_15_1542: Long = ZonedDateTime.of(2026, 10, 15, 15, 42, 0, 0, LA).toInstant().toEpochMilli()

/** The download job, faked: [starts] records each start, and the job is
 *  whatever the test puts in [flow]. */
class FakeJobs : DownloadJobs {
    val flow = MutableStateFlow<DownloadJob?>(null)
    override val job: Flow<DownloadJob?> = flow
    val starts = CopyOnWriteArrayList<Pair<List<String>, Boolean>>()
    @Volatile var stops = 0

    override fun start(models: List<CatalogModel>, allowMobileData: Boolean) {
        starts += models.map { it.id } to allowMobileData
        flow.value = DownloadJob("job-${starts.size}", WorkInfo.State.ENQUEUED, 0, allowMobileData,
            models.map { it.id }.toSet(), null, null)
    }

    override fun stop() {
        stops++
        flow.value = flow.value?.let { if (it.finished) it else it.copy(state = WorkInfo.State.CANCELLED, progress = null) }
    }
}

/** A model that answers with [script]; with a [gate] it waits after the
 *  first delta until the gate opens (or the reply is cancelled). */
class ScriptedEngine : LlmEngine {
    val loads = CopyOnWriteArrayList<LlmBackend>()
    val replies = CopyOnWriteArrayList<List<ChatTurn>>()
    val systems = CopyOnWriteArrayList<String>()
    /** The clock line each reply was given ("" for none). */
    val nows = CopyOnWriteArrayList<String>()
    var failLoad: Throwable? = null
    /** A load waits here before it ends. */
    var loadGate: CompletableDeferred<Unit>? = null
    var script = listOf("Hello", " there.")
    var gate: CompletableDeferred<Unit>? = null
    /** The next reply throws this (then it is cleared). */
    @Volatile var failNext: Throwable? = null
    /** What [oneShot] answers (a title), and what it waits for first. */
    @Volatile var title: String? = null
    @Volatile var titleGate: CompletableDeferred<Unit>? = null
    val titleCalls = CopyOnWriteArrayList<Pair<String, String>>()
    @Volatile var titleCancels = 0
    @Volatile var closes = 0
    @Volatile var cancels = 0
    @Volatile override var isLoaded = false

    override suspend fun load(model: File, backend: LlmBackend) {
        loads += backend
        loadGate?.await()
        failLoad?.let { throw it }
        isLoaded = true
    }

    override fun reply(system: String, history: List<ChatTurn>, now: String?): Flow<String> = flow {
        systems += system
        replies += history
        nows += now.orEmpty()
        failNext?.let { failNext = null; throw it }
        script.forEachIndexed { i, d ->
            emit(d)
            if (i == 0) gate?.await()
        }
    }

    override fun cancel() {
        cancels++
    }

    override fun lastStats(): LlmStats = LlmStats(0.1, 20, 2, 200.0, 25.0)

    override suspend fun oneShot(system: String, prompt: String, maxTokens: Int): String? {
        val answer = title ?: return null
        titleCalls += system to prompt
        try {
            titleGate?.await()
        } catch (e: kotlinx.coroutines.CancellationException) {
            titleCancels++
            throw e
        }
        return answer
    }

    override fun close() {
        closes++
        isLoaded = false
    }
}
