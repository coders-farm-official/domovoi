package com.domovoi.app.roommode

import com.domovoi.app.assistant.AudioSource
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.util.Collections
import java.util.concurrent.Semaphore
import java.util.concurrent.TimeUnit
import kotlin.concurrent.thread

/**
 * No audio frame leaves the phone after Mute: not the one the microphone
 * read was blocked on when Mute was tapped, and none behind the
 * `capture_cancel` the tap sends.
 */
class MicSendGateTest {

    private val wire: MutableList<String> = Collections.synchronizedList(mutableListOf<String>())
    private val gate = MicSendGate(muted = false)

    /** Every read waits to be let through, like a real recorder. */
    private class HeldSource : AudioSource {
        private val waiting = Semaphore(0)
        private val go = Semaphore(0)
        override fun start() = Unit
        override fun stop() = Unit
        override fun read(buffer: ShortArray): Int {
            waiting.release()
            if (!go.tryAcquire(5, TimeUnit.SECONDS)) return -1
            buffer.fill(1000)
            return buffer.size
        }

        fun awaitRead() = assertTrue("the reader is in a read", waiting.tryAcquire(5, TimeUnit.SECONDS))
        fun finishRead() = go.release()
    }

    private val source = HeldSource()
    private val frame = ShortArray(RoomProtocol.FRAME_SAMPLES)

    private fun openMic(): RoomMic {
        RoomTestHooks.feed = source
        return RoomMic(muted = { gate.muted }).also { it.open(call = false) }
    }

    @After
    fun tearDown() {
        RoomTestHooks.feed = null
    }

    private fun mute() = gate.set(true) { wire += "capture_cancel" }

    /** The engine's quiet stream, [frames] frames in, with the next read
     *  blocked while [whileBlocked] runs. Returns why it ended. */
    private fun quiet(frames: Int, whileBlocked: () -> Unit): String {
        val mic = openMic()
        val since = gate.mutes
        var reason = ""
        val reader = thread {
            reason = streamQuiet(
                QuietStream(limit = 50, maxFrames = 100, silenceLimit = 10), gate, since,
                goOn = { true },
                kept = { false },
                read = { mic.read(frame) },
                send = { wire.add("audio") },
                isSpeech = { false },
            )
        }
        repeat(frames) {
            source.awaitRead()
            source.finishRead()
        }
        source.awaitRead()
        whileBlocked()
        source.finishRead()
        reader.join(5_000)
        return reason
    }

    @Test
    fun muteWhileTheQuietStreamsReadIsBlockedSendsNothingMore() {
        val reason = quiet(frames = 3) { mute() }
        assertEquals(listOf("audio", "audio", "audio", "capture_cancel"), wire.toList())
        assertEquals(WakeClaim.MUTED, reason)
    }

    @Test
    fun muteAndUnmuteWithinOneReadStillSendsNothingMore() {
        val reason = quiet(frames = 2) {
            mute()
            gate.set(false)
        }
        assertEquals(listOf("audio", "audio", "capture_cancel"), wire.toList())
        assertEquals(WakeClaim.MUTED, reason)
    }

    @Test
    fun muteWhileADropInsReadIsBlockedRelaysNothingMore() {
        val mic = openMic()
        // The listening loop's order: count the mutes, read, offer the frame.
        val reader = thread {
            while (true) {
                val since = gate.mutes
                if (mic.read(frame) <= 0) break
                if (gate.send(since) { wire.add("audio") } == MicSend.MUTED) break
            }
        }
        repeat(3) {
            source.awaitRead()
            source.finishRead()
        }
        source.awaitRead()
        gate.set(true)
        source.finishRead()
        reader.join(5_000)
        assertEquals(listOf("audio", "audio", "audio"), wire.toList())
    }

    @Test
    fun aMuteDuringAHandOffWaitsSoItsCancelIsBehindThatFrame() {
        lateinit var tap: Thread
        val sent = gate.send(gate.mutes) {
            tap = thread { mute() }
            tap.join(200) // It cannot get in until this frame is queued.
            wire.add("audio")
        }
        tap.join(5_000)
        assertEquals(MicSend.SENT, sent)
        assertEquals(listOf("audio", "capture_cancel"), wire.toList())
        assertEquals(MicSend.MUTED, gate.send(gate.mutes) { wire.add("audio") })
        assertEquals(2, wire.size)
    }

    @Test
    fun aMuteUndoneBetweenTwoReadsOpensAFreshRecorder() {
        var starts = 0
        var stops = 0
        RoomTestHooks.feed = object : AudioSource {
            override fun start() { starts += 1 }
            override fun stop() { stops += 1 }
            override fun read(buffer: ShortArray) = buffer.size
        }
        val mic = RoomMic(muted = { gate.muted }, mutes = { gate.mutes })
        mic.open(call = true)
        assertEquals(frame.size, mic.read(frame))
        assertEquals(1 to 0, starts to stops)
        gate.set(true)
        gate.set(false)
        assertEquals(frame.size, mic.read(frame))
        assertEquals("what it buffered is gone", 2 to 1, starts to stops)
        assertEquals(true, mic.openAs)
        assertEquals(frame.size, mic.read(frame))
        assertEquals(2 to 1, starts to stops)
    }

    @Test
    fun aRecorderThatWontReopenAfterAMuteStillSaysMuted() {
        var starts = 0
        RoomTestHooks.feed = object : AudioSource {
            override fun start() {
                starts += 1
                if (starts > 1) throw java.io.IOException("busy")
            }
            override fun stop() = Unit
            override fun read(buffer: ShortArray) = buffer.size
        }
        val mic = RoomMic(muted = { gate.muted }, mutes = { gate.mutes })
        mic.open(call = false)
        gate.set(true)
        gate.set(false)
        assertEquals(RoomMic.MUTED, mic.read(frame))
    }

    @Test
    fun aSocketThatRefusesIsNotAMute() {
        assertEquals(MicSend.FAILED, gate.send(gate.mutes) { false })
    }

    @Test
    fun aReportSaysTheMuteAsItStands() {
        val said = mutableListOf<Boolean>()
        gate.report { said += it }
        gate.set(true)
        gate.report { said += it }
        // A phone restarted while muted says so from its first report.
        MicSendGate(true).report { said += it }
        gate.set(false)
        gate.report { said += it }
        assertEquals(listOf(false, true, true, false), said)
    }

    /** Mute goes to the house on every change and after every `ready`, and
     *  nothing that reads as "open" is queued behind a Mute. */
    @Test
    fun theEngineTellsTheHouseItsMute() {
        val repo = System.getProperty("domovoi.repo.dir")?.let(::File)
        val src = listOfNotNull(
            repo?.let { File(it, "android/app/src/main/java/com/domovoi/app/roommode/RoomEngine.kt") },
            File("src/main/java/com/domovoi/app/roommode/RoomEngine.kt"),
        ).first { it.isFile }.readText().replace("\r\n", "\n")
        val setMuted = src.substringAfter("fun setMuted(").substringBefore("\n    }\n")
        assertTrue("tellMicState()" in setMuted)
        val onReady = src.substringAfter("private fun onReady(").substringBefore("\n    }\n")
        assertTrue("tellMicState()" in onReady.substringBefore("lateMute.onReady("))
        assertTrue("ready = true" in onReady.substringBefore("tellMicState()"))
        assertTrue("gate.report { send(RoomProtocol.micState(it)) }" in src)
        // The gate's mute is the stored one from the engine's start.
        assertTrue("MicSendGate(store.muted)" in src)
        assertTrue("gate.send(gate.mutes) { send(RoomProtocol.wakeClaim(" in src)
        assertTrue("gate.send(mutes) {\n            send(RoomProtocol.utteranceStart(" in src)
        val battery = src.substringAfter("private fun sendBattery(").substringBefore("\n    }\n")
        assertTrue("micExpected = !muted" in battery)
    }

    /** The engine needs a phone, so only its wiring is read here: each use
     *  of `sendAudio` goes through the gate, and Mute closes it first. */
    @Test
    fun theEngineSendsAudioOnlyThroughTheGate() {
        val repo = System.getProperty("domovoi.repo.dir")?.let(::File)
        val src = listOfNotNull(
            repo?.let { File(it, "android/app/src/main/java/com/domovoi/app/roommode/RoomEngine.kt") },
            File("src/main/java/com/domovoi/app/roommode/RoomEngine.kt"),
        ).first { it.isFile }.readText().replace("\r\n", "\n")
        val uses = src.lines().filter { "sendAudio(" in it && "fun sendAudio(" !in it }
        assertEquals(uses.toString(), 3, uses.size)
        assertEquals(2, uses.count { "gate.send(mutes) { sendAudio(frame, n) }" in it })
        assertEquals(1, uses.count { "send = { sendAudio(frame, n) }" in it })
        assertTrue("mutes = { gate.mutes }" in src)
        val refused = src.substringAfter("when (gate.send(mutes) { sendAudio(frame, n) }) {").substringAfter("MicSend.MUTED -> {")
        assertTrue("tellStopped(claim, utt)" in refused.substringBefore("MicSend.FAILED"))
        val setMuted = src.substringAfter("fun setMuted(").substringBefore("\n    }\n")
        assertTrue("lateMute.mute(" in setMuted.substringAfter("gate.set(on) {"))
    }
}
