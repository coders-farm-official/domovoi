package com.domovoi.app.assistant

import com.domovoi.app.assistant.docs.ChatDocStore
import com.domovoi.app.assistant.docs.DocLong
import com.domovoi.app.assistant.docs.DocPart
import com.domovoi.app.assistant.docs.DocSource
import com.domovoi.app.assistant.docs.PdfBlock
import com.domovoi.app.assistant.docs.PdfPageText
import com.domovoi.app.assistant.docs.PdfTextReader
import com.domovoi.app.assistant.docs.QaDoc
import com.domovoi.app.assistant.docs.SpeedRow
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.flow
import kotlinx.coroutines.runBlocking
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
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.CopyOnWriteArrayList

/**
 * A long document summarized on the phone (documents plan D2): read in
 * parts then combined, each part's notes saved as it finishes, paused when
 * Chat leaves and carried on when it's back (or after the app was killed),
 * stopped keeping what was read, carried on, estimated from measured speeds,
 * and handed to the home server and back.
 */
class PhoneDocJobTest {
    private companion object {
        /** A different first word on every page (a line repeated on every
         *  page is a running header, and is left out). */
        val WORDS = listOf("", "Alpha", "Bravo", "Charlie", "Delta", "Echo", "Foxtrot", "Golf", "Hotel", "India", "Juliet",
            "Kilo", "Lima")
    }

    private val root: File = Files.createTempDirectory("doc-job").toFile()
    private val store = ModelStore(File(root, "models"))
    private val conversations = ConversationStore(File(root, "assistant"))
    private val docs = ChatDocStore(File(root, "chat-docs/attachments"))
    private val settings = MemoryAssistantSettings()
    private val engine = JobEngine()
    @Volatile private var pageCount = 12
    private val scopes = CopyOnWriteArrayList<CoroutineScope>()

    private val llm = CatalogModel(
        "test-llm", "Test LLM", ModelKind.LLM,
        listOf(ModelFile("model.litertlm", "https://example.org/model.litertlm", 100, zerosSha256(100))),
        "Apache-2.0", "https://example.org/license",
    )

    /** 12 pages of about 1,900 characters: 3 parts on the phone's CPU
     *  (9,000 a part), 2 on its GPU (19,000). */
    private val pdf = PdfTextReader { _, _ ->
        (1..pageCount).map { n ->
            val text = WORDS[(n - 1) % (WORDS.size - 1) + 1] + " $n rules. " +
                (1..30).joinToString(" ") { k -> "Clause $n.$k: the tenant of flat $n reports fault $k within ${k + n} days." }
            PdfPageText(listOf(PdfBlock(text, 50f, 100f, 550f, 112f)), 612f, 0)
        }
    }

    @After fun tearDown() {
        engine.releaseAll()
        scopes.forEach { it.cancel() }
        root.deleteRecursively()
    }

    private fun controller(
        jobEngine: (() -> LlmEngine)? = null,
        dispatcher: CoroutineDispatcher = Dispatchers.Default,
    ): AssistantController {
        llm.files.forEach { f -> store.fileFor(llm, f).apply { parentFile!!.mkdirs(); writeBytes(ByteArray(f.size.toInt())) } }
        store.markInstalled(llm)
        val scope = CoroutineScope(SupervisorJob() + dispatcher).also { scopes += it }
        return AssistantController(
            memory = PhoneMemory((7.6 * (1L shl 30)).toLong(), lowRamDevice = false),
            store = store, conversations = conversations, jobs = FakeJobs(), settings = settings,
            newEngine = { engine }, scope = scope, models = listOf(llm), docs = docs, pdfText = { pdf },
            newJobEngine = jobEngine,
        )
    }

    private fun until(what: String, timeoutMs: Long = 10_000, ok: () -> Boolean) {
        val end = System.currentTimeMillis() + timeoutMs
        while (!ok()) {
            if (System.currentTimeMillis() > end) fail("timed out waiting for: $what")
            Thread.sleep(5)
        }
    }

    private fun AssistantController.ui() = state.value

    private fun AssistantController.ready() = until("installed") { ui().installed }

    private fun AssistantController.summarize() {
        attach("lease.pdf", { "%PDF-1.4\n".byteInputStream() }, question = "Summarize this")
    }

    private fun AssistantController.replies() = ui().conversation.messages.filter { !it.fromUser }

    @Test fun aLongSummaryIsReadInPartsThenCombined() {
        val c = controller()
        c.ready()
        c.screenShown()
        c.summarize()
        until("the summary") { c.replies().isNotEmpty() && !c.ui().replying }
        assertEquals(listOf("map", "map", "map", "reduce"), engine.kinds())
        // Each part saw only its own pages, as data in the marked block.
        val first = engine.users[0]
        assertTrue(first.contains("<<<PASSAGES") && first.contains("[p. 1]") && first.contains("[p. 4]") && !first.contains("[p. 5]"))
        assertTrue(engine.systems[0].endsWith(DocLong.MAP_RULES))
        // The reduce read the checked notes: the made-up page is gone.
        assertFalse(engine.users[3].contains("p. 99"))
        val reply = c.replies().last()
        assertEquals("summary", reply.docMode)
        assertFalse(reply.text.contains("p. 99"))
        // Only lines citing a page some part's notes cited: no greeting, no
        // unlabeled claim, no page no part cited (p. 6), no made-up one.
        assertEquals("- Faults are reported quickly [p. 1]\n- Flats keep their items [p. 5]", reply.text)
        assertFalse(engine.users[3].contains("Hello"))
        assertEquals(listOf("p. 1", "p. 5"), reply.sources.map { it.label })
        assertTrue(reply.sources.all { it.cited } && reply.sources[1].page == 5)
        assertTrue(reply.notes.contains(DocLong.partsNote(3)))
        assertNull(c.ui().conversation.job)
        assertNull(c.ui().docJob)
        // The engine's figures are kept for the next estimate.
        assertNotNull(PhoneDocJobs.speed(settings.speedRows, LlmBackend.CPU))
    }

    @Test fun progressShowsThePartAndEachPartIsSavedAsItFinishes() {
        engine.holdFrom(1)
        val c = controller()
        c.ready()
        c.screenShown()
        c.summarize()
        until("part 2 held") { engine.calls() >= 2 }
        until("progress on part 2") { c.ui().docJob?.part == 2 }
        val v = c.ui().docJob!!
        assertEquals("reading", v.state)
        assertEquals(3, v.parts)
        assertTrue(v.line, v.line.startsWith("reading part 2 of 3"))
        // Part 1's notes are on disk already.
        val onDisk = conversations.load(c.ui().conversation.id)!!.job!!
        assertTrue(onDisk.notes[0]!!.contains("[p. 1]"))
        assertNull(onDisk.notes[1])
        engine.releaseAll()
        until("done") { c.replies().isNotEmpty() && !c.ui().replying }
    }

    @Test fun leavingChatPausesAtTheEndOfThePartAndComingBackCarriesOn() {
        engine.holdFrom(1)
        val c = controller()
        c.ready()
        c.screenShown()
        c.summarize()
        until("part 2 held") { engine.calls() >= 2 }
        c.screenHidden()
        engine.releaseAll()
        until("paused") { c.ui().conversation.job?.state == PhoneDocJob.STATE_PAUSED && !c.ui().replying }
        // Part 2 finished before the pause; part 3 wasn't started.
        assertEquals(2, engine.calls())
        val paused = conversations.load(c.ui().conversation.id)!!.job!!
        assertEquals(listOf(true, true, false), paused.notes.map { it != null })
        assertTrue(c.ui().docJob!!.line.startsWith("paused at part 3 of 3"))
        c.screenShown()
        until("the summary") { c.replies().isNotEmpty() && !c.ui().replying }
        assertEquals(listOf("map", "map", "map", "reduce"), engine.kinds())
    }

    @Test fun aKilledAppCarriesOnFromItsNextPart() {
        engine.holdFrom(1)
        val a = controller()
        a.ready()
        a.screenShown()
        a.summarize()
        until("part 2 held") { engine.calls() >= 2 }
        val id = a.ui().conversation.id
        // The process dies mid part 2: only part 1 is on disk. Joined, so
        // nothing of the first controller is still writing that file.
        runBlocking { scopes.first().coroutineContext[Job]!!.cancelAndJoin() }
        engine.releaseAll()
        engine.calls.clear()
        val b = controller()
        until("restored") { b.ui().conversation.id == id }
        b.ready()
        b.screenShown()
        until("the summary") { b.replies().isNotEmpty() && !b.ui().replying }
        assertEquals(listOf("map", "map", "reduce"), engine.kinds())
        assertTrue(engine.users.last().contains("[p. 1]"))
    }

    /** The screen showing and the start-up read can both carry a job on, on
     *  two threads. Here the second arrives between the first's check and its
     *  claim; the controller's one thread is held, so what was launched is
     *  counted before any of it runs. */
    @Test fun twoCarryOnsAtOnceRunTheJobOnce() {
        val one = Dispatchers.Default.limitedParallelism(1)
        engine.holdFrom(1)
        val c = controller(dispatcher = one)
        c.ready()
        runBlocking(one) { c.screenShown() }
        c.summarize()
        until("part 2 held") { engine.calls() >= 2 }
        runBlocking(one) { c.screenHidden() }
        engine.releaseAll()
        until("paused") { c.ui().conversation.job?.state == PhoneDocJob.STATE_PAUSED && !c.ui().replying }
        engine.calls.clear()
        var second = true
        c.beforeJobClaim = {
            if (second) {
                second = false
                c.carryOnJob()
            }
        }
        val job = scopes.first().coroutineContext[Job]!!
        val started = runBlocking(one) {
            val before = job.children.count()
            c.carryOnJob()
            job.children.count() - before
        }
        assertEquals("one run of the job", 1, started)
        until("the summary") { c.replies().isNotEmpty() && !c.ui().replying }
        assertEquals(listOf("map", "reduce"), engine.kinds())
    }

    @Test fun showingChatOverARunningJobDoesNotSayPaused() {
        val one = Dispatchers.Default.limitedParallelism(1)
        engine.holdFrom(1)
        val c = controller(dispatcher = one)
        c.ready()
        runBlocking(one) { c.screenShown() }
        c.summarize()
        until("progress on part 2") { engine.calls() >= 2 && c.ui().docJob?.part == 2 }
        val job = scopes.first().coroutineContext[Job]!!
        val launched = runBlocking(one) {
            val before = job.children.toSet()
            c.screenShown()
            job.children.toSet() - before
        }
        runBlocking { launched.forEach { it.join() } }
        assertEquals("reading", c.ui().docJob!!.state)
        engine.releaseAll()
        until("done") { c.replies().isNotEmpty() && !c.ui().replying }
    }

    @Test fun stopKeepsWhatWasReadAndCarryOnReadsOnlyTheRest() {
        engine.holdFrom(1)
        val c = controller()
        c.ready()
        c.screenShown()
        c.summarize()
        until("part 2 held") { engine.calls() >= 2 }
        c.stop()
        until("stopped") { c.replies().isNotEmpty() && !c.ui().replying }
        val stopped = c.replies().last()
        assertTrue(stopped.text, stopped.text.startsWith("**Summary of pages 1-4 (stopped)**"))
        assertTrue(stopped.text.contains("[p. 1]") && !stopped.text.contains("p. 99"))
        assertTrue(stopped.notes.any { it.code == "stopped" && it.text.contains("part 1 of 3") })
        val job = c.ui().conversation.job!!
        assertEquals(PhoneDocJob.STATE_STOPPED, job.state)
        assertEquals(job.id, stopped.jobId)
        assertEquals(1, job.read)
        engine.releaseAll()
        engine.calls.clear()
        c.carryOnJob()
        until("the whole summary") { c.replies().size == 2 && !c.ui().replying }
        assertEquals(listOf("map", "map", "reduce"), engine.kinds())
        assertNull(c.ui().conversation.job)
        assertFalse(c.replies().last().text.contains("stopped"))
    }

    @Test fun theEstimateComesFromTheBenchThenFromThisPhonesOwnSpeeds() {
        // Nothing measured on this phone yet: the Fold's bench (CPU) gives
        // the first estimate, honest and long.
        val c = controller()
        c.ready()
        c.screenShown()
        engine.holdFrom(0)
        c.summarize()
        until("part 1 held") { engine.calls() >= 1 && c.ui().docJob != null }
        val first = c.ui().conversation.job!!
        val bench = DocLong.estimateSeconds(first.chunks.map { it.chars }, DocLong.benchSpeed(gpu = false))!!
        assertEquals((bench * 1000).toLong(), first.estimateMs)
        assertTrue(c.ui().docJob!!.line, c.ui().docJob!!.line.contains("left"))
        engine.releaseAll()
        until("done") { c.replies().isNotEmpty() && !c.ui().replying }
        // Measured now (the engine says 250 tok/s reading, 20 writing): the
        // next job's estimate is this phone's own.
        engine.calls.clear()
        engine.holdFrom(0)
        c.newConversation()
        until("new") { c.ui().conversation.messages.isEmpty() }
        c.summarize()
        until("part 1 held again") { engine.calls() >= 1 && c.ui().docJob != null }
        val second = c.ui().conversation.job!!
        val own = DocLong.estimateSeconds(second.chunks.map { it.chars }, PhoneDocJobs.speed(settings.speedRows, LlmBackend.CPU))!!
        assertEquals((own * 1000).toLong(), second.estimateMs)
        assertTrue(own < bench)
        engine.releaseAll()
    }

    @Test fun aJobRunsOnTheGpuWhenItLoadsInBiggerPartsAndReleasesIt() {
        val gpu = JobEngine()
        val c = controller { gpu }
        c.ready()
        c.screenShown()
        c.summarize()
        until("the summary") { c.replies().isNotEmpty() && !c.ui().replying }
        assertEquals(listOf(LlmBackend.GPU), gpu.loads)
        // Two parts in the 8K window (19,000 characters each), not three.
        assertEquals(listOf("map", "map", "reduce"), gpu.kinds())
        assertTrue(engine.kinds().isEmpty())
        // Released as the job ends (its 2 GB go back).
        until("released") { gpu.closes >= 1 && !gpu.isLoaded }
        assertNotNull(PhoneDocJobs.speed(settings.speedRows, LlmBackend.GPU))
        assertEquals("summary", c.replies().last().docMode)
    }

    @Test fun aGpuThatWontLoadLeavesTheJobOnTheCpu() {
        val gpu = JobEngine().also { it.failOn = LlmBackend.GPU }
        val c = controller { gpu }
        c.ready()
        c.screenShown()
        c.summarize()
        until("the summary") { c.replies().isNotEmpty() && !c.ui().replying }
        assertEquals(listOf("map", "map", "map", "reduce"), engine.kinds())
        assertTrue(gpu.kinds().isEmpty())
    }

    @Test fun aJobHandedToTheHomeServerComesBackAsItsSummary() {
        engine.holdFrom(1)
        val c = controller()
        c.ready()
        c.screenShown()
        c.summarize()
        until("part 2 held") { engine.calls() >= 2 }
        assertNotNull(c.handOverBytes())
        val h = runBlocking { c.handOverToServer() }!!
        assertEquals("lease.pdf", h.name)
        assertEquals("Summarize this", h.question)
        assertTrue(h.file.isFile)
        until("handed over") { c.ui().conversation.job?.state == PhoneDocJob.STATE_SERVER && !c.ui().replying }
        assertEquals("server", c.ui().docJob!!.state)
        assertNull(c.serverJobOf(h.conversation))
        c.serverJobStarted(h.conversation, "a".repeat(32))
        until("server id kept") { c.ui().conversation.job?.serverJob == "a".repeat(32) }
        // Read when needed (a stream that failed deletes this id), never a
        // copy captured before the server named it (review round 2).
        assertEquals("a".repeat(32), c.serverJobOf(h.conversation))
        c.serverProgress(h.conversation, "reading part 2 of 3 · about 10 s left", 1, 3, 10.0)
        assertEquals("reading part 2 of 3 · about 10 s left", c.ui().docJob!!.line)
        c.serverFinished(h.conversation, "- Rent [p. 1]", listOf(DocSource(label = "p. 1", text = "Clause 1", cited = true, page = 1)),
            emptyList(), stopped = false)
        until("the server's summary") { c.replies().isNotEmpty() }
        val reply = c.replies().last()
        assertEquals("- Rent [p. 1]", reply.text)
        assertTrue(reply.notes.contains(PhoneDocJobs.SERVER_NOTE))
        assertNull(c.ui().conversation.job)
        assertNull(c.serverJobOf(h.conversation))
        assertNull(c.ui().docJob)
    }

    @Test fun aHomeServerThatFailsHandsTheJobBackToThePhone() {
        engine.holdFrom(1)
        val c = controller()
        c.ready()
        c.screenShown()
        c.summarize()
        until("part 2 held") { engine.calls() >= 2 }
        val h = runBlocking { c.handOverToServer() }!!
        until("handed over") { c.ui().conversation.job?.state == PhoneDocJob.STATE_SERVER && !c.ui().replying }
        engine.releaseAll()
        engine.calls.clear()
        c.serverFailed(h.conversation, "the home server isn't in reach")
        // Held for the person, said, nothing filed (review round 1).
        until("held") { c.ui().conversation.job?.state == PhoneDocJob.STATE_HELD && c.ui().docJob?.state == "held" }
        assertEquals("the home server isn't in reach", c.ui().docProblem)
        assertEquals(PhoneDocJobs.HELD_LINE, c.ui().docJob!!.line)
        assertTrue(c.replies().isEmpty())
        Thread.sleep(100)
        assertTrue(engine.kinds().isEmpty())
        // Coming back doesn't start it either: it waits to be asked.
        c.screenHidden()
        c.screenShown()
        Thread.sleep(100)
        assertTrue(engine.kinds().isEmpty())
        c.carryOnJob()
        until("read on the phone") { c.replies().isNotEmpty() && !c.ui().replying }
        // Part 1 was kept; parts 2 and 3 were read here.
        assertEquals(listOf("map", "map", "reduce"), engine.kinds())
    }

    @Test fun anEightyPageCombineOnTheCpuFitsItsWindow() {
        pageCount = 80
        engine.longNotes = true
        val c = controller()
        c.ready()
        c.screenShown()
        c.summarize()
        until("the summary", timeoutMs = 30_000) { c.replies().isNotEmpty() && !c.ui().replying }
        val kinds = engine.kinds()
        assertTrue(kinds.count { it == "reduce" } >= 2)          // grouped first
        engine.users.zip(kinds).forEach { (user, kind) ->
            val limit = if (kind == "reduce") DocLong.PHONE_REDUCE_CHARS_CPU else DocLong.PHONE_MAP_CHUNK_TOKENS * 4
            // The notes or the part, plus the markers and the request.
            assertTrue("$kind prompt of ${user.length}", user.length <= limit + 700)
        }
        // A 4,096-token window holds it, at the bench's worst 2.7 characters
        // a token for the part and 4 for notes, with the persona and rules.
        engine.users.zip(kinds).filter { it.second == "reduce" }.forEach { (user, _) ->
            assertTrue(user.length / 4.0 + 400 + DocLong.REDUCE_NUM_PREDICT <= 4096)
        }
        assertEquals("summary", c.replies().last().docMode)
    }

    @Test fun aStepThatWritesOnIsCutAtTheCap() {
        engine.runOn = true
        val c = controller()
        c.ready()
        c.screenShown()
        c.summarize()
        until("the summary") { c.replies().isNotEmpty() && !c.ui().replying }
        val reply = c.replies().last()
        assertTrue(reply.text.length <= DocLong.REDUCE_MAX_CHARS + 20)
    }

    @Test fun aServerViewIsAnErrorBeforeItIsASummary() {
        assertEquals("failed", PhoneDocJobs.serverOutcome(live = false, hasError = true, content = ""))
        assertEquals("failed", PhoneDocJobs.serverOutcome(live = false, hasError = true, content = "words"))
        assertEquals("failed", PhoneDocJobs.serverOutcome(live = false, hasError = false, content = "  "))
        assertEquals("failed", PhoneDocJobs.serverOutcome(live = false, hasError = false, content = null))
        assertEquals("progress", PhoneDocJobs.serverOutcome(live = true, hasError = false, content = null))
        assertEquals("done", PhoneDocJobs.serverOutcome(live = false, hasError = false, content = "- Rent [p. 1]"))
    }

    @Test fun theOfferAppearsOnlyWhenTheServerIsMeasuredFaster() {
        assertEquals(25.0 + 1.0, PhoneDocJobs.offer(130.0, 25.0, 1_500_000, serverAi = true)!!, 1e-9)
        assertNull(PhoneDocJobs.offer(30.0, 25.0, 15_000_000, serverAi = true))     // sending eats the gain
        assertNull(PhoneDocJobs.offer(130.0, 420.0, 1_000, serverAi = true))        // a slow CPU box
        assertNull(PhoneDocJobs.offer(130.0, 25.0, 1_000, serverAi = false))        // AI off at home
        assertNull(PhoneDocJobs.offer(null, 25.0, 1_000, serverAi = true))          // nothing measured here yet
        assertNull(PhoneDocJobs.offer(130.0, null, 1_000, serverAi = true))         // nothing measured there
        assertEquals("Sends lease.pdf to your home server to read. Nothing is kept there.", PhoneDocJobs.handOverText("lease.pdf"))
    }

    @Test fun speedRowsComeFromTheEngineAndOnlyTheNewestAreKept() {
        val row = PhoneDocJobs.row(LlmStats(1.0, 3000, 150, 300.0, 30.0), 12000)!!
        assertEquals(10_000.0, row.promptMs!!, 1e-6)
        assertEquals(5_000.0, row.generateMs!!, 1e-6)
        assertNull(PhoneDocJobs.row(LlmStats(0.0, 0, 0, 0.0, 0.0), 10))
        var text = ""
        repeat(25) { text = PhoneDocJobs.addRow(text, LlmBackend.GPU, row) }
        assertEquals(PhoneDocJobs.MAX_SPEED_ROWS, PhoneDocJobs.readRows(text)["GPU"]!!.size)
        assertNull(PhoneDocJobs.speed(text, LlmBackend.CPU))
        val s = PhoneDocJobs.speed(text, LlmBackend.GPU)!!
        assertEquals(300.0, s.prefillTps, 1e-6)
        assertEquals(30.0, s.decodeTps, 1e-6)
        assertEquals(4.0, s.charsPerToken, 1e-6)
        assertEquals(SpeedRow(2.0, 4.0, null, null, 1.0), PhoneDocJobs.plus(SpeedRow(1.0, 2.0, promptChars = 1.0), SpeedRow(1.0, 2.0)))
    }

    @Test fun theViewWordsTheStates() {
        val d = listOf(QaDoc("x.pdf", (1..4).map { DocPart("p. $it", "Page $it. " + "word ".repeat(600), page = it) }))
        val chunks = DocLong.planChunks(d, 400)
        val job = PhoneDocJob(id = "j", chunks = chunks, notes = List(chunks.size) { null }, docIds = listOf("d"))
        val v = PhoneDocJobs.view("c", job, listOf("x.pdf"), "reading", 61.0)
        assertEquals("reading part 1 of ${chunks.size} · about 1 min left", v.line)
        assertTrue(v.single)
        val p = PhoneDocJobs.view("c", job.copy(notes = listOf("a") + List(chunks.size - 1) { null }), listOf("x.pdf"), "paused", null)
        assertEquals("paused at part 2 of ${chunks.size} · carries on when you come back", p.line)
        // The home server would read it all: the offer compares that.
        assertEquals(chunks.sumOf { it.chars }, v.totalChars)
        assertTrue(v.totalChars > v.remainingChars || job.read == 0)
    }
}

/** An engine that writes notes naming the first page it was given (and a
 *  made-up page the app must drop), and a summary citing pages 1 and 6.
 *  Calls from [holdFrom] on wait until released. */
class JobEngine : LlmEngine {
    val calls = CopyOnWriteArrayList<String>()
    val users = CopyOnWriteArrayList<String>()
    val systems = CopyOnWriteArrayList<String>()
    private val gates = ConcurrentHashMap<Int, CompletableDeferred<Unit>>()
    @Volatile private var holdFrom = Int.MAX_VALUE
    @Volatile override var isLoaded = false
    val loads = CopyOnWriteArrayList<LlmBackend>()
    @Volatile var failOn: LlmBackend? = null
    @Volatile var closes = 0
    /** Eight long bullets a part (an 80-page combine's worth of notes). */
    @Volatile var longNotes = false
    /** Writes on and on (the phone's own output cap must stop it). */
    @Volatile var runOn = false

    fun holdFrom(index: Int) {
        holdFrom = calls.size + index
    }

    fun releaseAll() {
        holdFrom = Int.MAX_VALUE
        gates.values.forEach { it.complete(Unit) }
        gates.clear()
    }

    fun calls(): Int = calls.size

    fun kinds(): List<String> = calls.toList()

    override suspend fun load(model: File, backend: LlmBackend) {
        if (backend == failOn) throw IllegalStateException("no OpenCL here")
        loads += backend
        isLoaded = true
    }

    override fun reply(system: String, history: List<ChatTurn>, now: String?): Flow<String> = flow {
        val user = history.last().text
        val kind = when {
            system.endsWith(DocLong.MAP_RULES) -> "map"
            system.endsWith(DocLong.REDUCE_RULES) -> "reduce"
            else -> "summary"
        }
        val index = calls.size
        calls += kind
        users += user
        systems += system
        if (index >= holdFrom) gates.getOrPut(index) { CompletableDeferred() }.await()
        val text = when (kind) {
            "map" -> {
                val label = Regex("""\[(p\. \d+)]""").find(user)?.groupValues?.get(1) ?: "p. 1"
                when {
                    runOn -> "- Endless [$label] ".repeat(2000)
                    longNotes -> (1..8).joinToString("\n") { k ->
                        "- Point $k of this part: the tenant's duties and the landlord's repairs, set out at length [$label]"
                    }
                    else -> "Hello. I am Domovoi.\n- The part from $label covers repairs [$label]\n- A pool on the roof [p. 99]"
                }
            }
            else -> if (runOn) "- Endless [p. 1] ".repeat(2000)
                else "Here is your summary.\n- Faults are reported quickly [p. 1]\n- Flats keep their items [p. 5]\n" +
                    "- The landlord pays for parking.\n- Free parking [p. 99]\n- A pool [p. 6]"
        }
        text.chunked(7).forEach { emit(it) }
    }

    override fun cancel() {}

    override fun lastStats(): LlmStats = LlmStats(0.5, 2500, 60, 250.0, 20.0)

    override fun close() {
        closes++
        isLoaded = false
    }
}
