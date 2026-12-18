package com.domovoi.app.calls

import android.annotation.SuppressLint
import android.content.Context
import android.media.AudioAttributes
import android.media.AudioDeviceInfo
import android.media.AudioFocusRequest
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioRecord
import android.media.AudioTrack
import android.media.MediaRecorder
import android.media.audiofx.AcousticEchoCanceler
import android.os.Build
import com.domovoi.app.audio.MicArbiter
import com.domovoi.app.audio.MicOwnership
import kotlin.concurrent.thread

/** The phone's microphone and speaker for a call from away. A fake in the tests. */
interface CallAudioIo {
    /**
     * Take the audio focus and the call's audio mode, then start the
     * microphone: [onFrame] gets each 20 ms frame (320 samples of 16 kHz
     * mono PCM16) on a thread of its own. Null when started, else the line
     * to show (the microphone is in use, say).
     */
    fun start(onFrame: (ShortArray) -> Unit): String?

    /** Play one 20 ms frame. */
    fun play(pcm: ShortArray)

    /** The loudspeaker (true) or the earpiece. */
    fun setSpeaker(on: Boolean)

    /** Stop and give everything back (idempotent). */
    fun stop()
}

/**
 * [CallAudioIo] on Android: `VOICE_COMMUNICATION` capture (the hardware's
 * echo canceller, as a drop-in call), a voice-call `AudioTrack`, transient
 * audio focus and `MODE_IN_COMMUNICATION` for the call, the earpiece unless
 * the person picks the speaker. One microphone owner at a time
 * ([MicArbiter]).
 */
class AndroidCallAudio(private val context: Context) : CallAudioIo {
    private val am get() = context.getSystemService(Context.AUDIO_SERVICE) as AudioManager

    @Volatile private var record: AudioRecord? = null
    @Volatile private var track: AudioTrack? = null
    private var aec: AcousticEchoCanceler? = null
    @Volatile private var lease: MicOwnership.Lease? = null
    @Volatile private var running = false
    private var focus: AudioFocusRequest? = null
    private var prevMode = AudioManager.MODE_NORMAL

    @SuppressLint("MissingPermission") // the screen asks for RECORD_AUDIO before a call
    @Synchronized
    override fun start(onFrame: (ShortArray) -> Unit): String? {
        if (running) return null
        val l = MicArbiter.tryAcquire(MicOwnership.Owner.DROP_IN)
            ?: return MicArbiter.refusal(MicOwnership.Owner.DROP_IN) ?: "The microphone is in use."
        lease = l
        try {
            val attrs = AudioAttributes.Builder()
                .setUsage(AudioAttributes.USAGE_VOICE_COMMUNICATION)
                .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                .build()
            focus = AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN_TRANSIENT)
                .setAudioAttributes(attrs)
                .setOnAudioFocusChangeListener { }
                .build()
                .also { am.requestAudioFocus(it) }
            prevMode = am.mode
            am.mode = AudioManager.MODE_IN_COMMUNICATION

            val minOut = AudioTrack.getMinBufferSize(RATE, AudioFormat.CHANNEL_OUT_MONO, AudioFormat.ENCODING_PCM_16BIT)
            track = AudioTrack.Builder()
                .setAudioAttributes(attrs)
                .setAudioFormat(
                    AudioFormat.Builder().setSampleRate(RATE).setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                        .setChannelMask(AudioFormat.CHANNEL_OUT_MONO).build(),
                )
                .setBufferSizeInBytes(maxOf(minOut * 2, CallPacket.PCM_BYTES * 8))
                .setTransferMode(AudioTrack.MODE_STREAM)
                .build()
                .also { it.play() }

            val minIn = AudioRecord.getMinBufferSize(RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)
            val rec = AudioRecord(
                MediaRecorder.AudioSource.VOICE_COMMUNICATION, RATE, AudioFormat.CHANNEL_IN_MONO,
                AudioFormat.ENCODING_PCM_16BIT, maxOf(minIn * 2, CallPacket.PCM_BYTES * 8),
            )
            if (rec.state != AudioRecord.STATE_INITIALIZED) {
                rec.release()
                stop()
                return "The microphone couldn't open."
            }
            if (AcousticEchoCanceler.isAvailable()) {
                aec = runCatching { AcousticEchoCanceler.create(rec.audioSessionId)?.also { it.enabled = true } }.getOrNull()
            }
            rec.startRecording()
            record = rec
            running = true
            thread(name = "away-call-mic", priority = Thread.MAX_PRIORITY) {
                while (running) {
                    val frame = ShortArray(CallPacket.SAMPLES)
                    var got = 0
                    while (running && got < frame.size) {
                        val n = rec.read(frame, got, frame.size - got)
                        if (n <= 0) break
                        got += n
                    }
                    if (!running) break
                    if (got == frame.size) runCatching { onFrame(frame) }
                }
            }
            return null
        } catch (e: Exception) {
            stop()
            return "The microphone couldn't open."
        }
    }

    override fun play(pcm: ShortArray) {
        val t = track ?: return
        runCatching { t.write(pcm, 0, pcm.size) }
    }

    override fun setSpeaker(on: Boolean) {
        runCatching {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                if (on) {
                    am.availableCommunicationDevices.firstOrNull { it.type == AudioDeviceInfo.TYPE_BUILTIN_SPEAKER }
                        ?.let { am.setCommunicationDevice(it) }
                } else {
                    am.clearCommunicationDevice()
                }
            } else {
                @Suppress("DEPRECATION")
                am.isSpeakerphoneOn = on
            }
        }
    }

    @Synchronized
    override fun stop() {
        val wasRunning = running || lease != null
        running = false
        runCatching { record?.stop() }
        runCatching { record?.release() }
        record = null
        runCatching { aec?.release() }
        aec = null
        runCatching { track?.stop() }
        runCatching { track?.release() }
        track = null
        lease?.close()
        lease = null
        if (wasRunning) {
            setSpeaker(false)
            runCatching { am.mode = prevMode }
            focus?.let { f -> runCatching { am.abandonAudioFocusRequest(f) } }
            focus = null
        }
    }

    private companion object {
        const val RATE = CallPacket.SAMPLE_RATE
    }
}
