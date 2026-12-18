package com.domovoi.app.dropin

import android.annotation.SuppressLint
import android.content.Context
import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioRecord
import android.media.AudioTrack
import android.media.MediaRecorder
import android.media.audiofx.AcousticEchoCanceler
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlin.concurrent.thread

/**
 * The phone's half of a call's audio, the drop-in wire (domovoi/phone_dropin.py):
 * 16 kHz mono PCM16 both ways, 30 ms frames up from the voice-communication
 * source (the hardware echo canceller, which is what lets the phone be
 * full-duplex), the room's relayed audio and chimes straight into an
 * AudioTrack on the speaker. Shared by a drop-in ([DropinCallClient]) and a
 * kids' room listen-in ([KidsListenClient]).
 *
 * The caller holds the microphone lease (audio/MicArbiter.kt) and the
 * socket; this only plays and records. [stop] is idempotent.
 */
internal class CallAudio(private val context: Context) {
    private var record: AudioRecord? = null
    private var track: AudioTrack? = null
    private var aec: AcousticEchoCanceler? = null
    @Volatile private var running = false
    private var prevAudioMode = AudioManager.MODE_NORMAL
    private var modeSet = false

    private val _muted = MutableStateFlow(false)
    /** While true, nothing read from the microphone is sent. */
    val muted: StateFlow<Boolean> = _muted

    fun setMuted(v: Boolean) {
        _muted.value = v
    }

    /** Speakerphone on, in-call mode, and the track that plays what the room sends. */
    fun startPlayback() {
        val audioManager = context.getSystemService(Context.AUDIO_SERVICE) as AudioManager
        prevAudioMode = audioManager.mode
        audioManager.mode = AudioManager.MODE_IN_COMMUNICATION
        @Suppress("DEPRECATION")
        audioManager.isSpeakerphoneOn = true
        modeSet = true

        val minOut = AudioTrack.getMinBufferSize(SAMPLE_RATE, AudioFormat.CHANNEL_OUT_MONO, AudioFormat.ENCODING_PCM_16BIT)
        track = AudioTrack.Builder()
            .setAudioAttributes(
                AudioAttributes.Builder()
                    .setUsage(AudioAttributes.USAGE_VOICE_COMMUNICATION)
                    .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                    .build()
            )
            .setAudioFormat(
                AudioFormat.Builder()
                    .setSampleRate(SAMPLE_RATE)
                    .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                    .setChannelMask(AudioFormat.CHANNEL_OUT_MONO)
                    .build()
            )
            .setBufferSizeInBytes(maxOf(minOut * 2, FRAME_BYTES * 8))
            .setTransferMode(AudioTrack.MODE_STREAM)
            .build()
            .also { it.play() }
    }

    /** One binary frame from the room. */
    fun play(bytes: ByteArray) {
        val t = track ?: return
        runCatching { t.write(bytes, 0, bytes.size) }
    }

    /** Opens the microphone and hands each frame read to [send] (never
     *  while [muted]). The caller gates on RECORD_AUDIO. */
    @SuppressLint("MissingPermission")
    fun startMic(threadName: String, send: (ByteArray, Int) -> Unit) {
        val minIn = AudioRecord.getMinBufferSize(SAMPLE_RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)
        val rec = AudioRecord(
            MediaRecorder.AudioSource.VOICE_COMMUNICATION,
            SAMPLE_RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT,
            maxOf(minIn * 2, FRAME_BYTES * 8),
        )
        if (AcousticEchoCanceler.isAvailable()) {
            aec = AcousticEchoCanceler.create(rec.audioSessionId)?.also { it.enabled = true }
        }
        rec.startRecording()
        record = rec
        running = true
        thread(name = threadName) {
            val buf = ByteArray(FRAME_BYTES)
            while (running) {
                val n = rec.read(buf, 0, buf.size)
                if (n <= 0) continue
                if (_muted.value) continue
                // Exactly what was read: the bridge relays it verbatim.
                send(buf, n)
            }
        }
    }

    fun stop() {
        running = false
        runCatching { record?.stop() }
        runCatching { record?.release() }
        record = null
        runCatching { aec?.release() }
        aec = null
        runCatching { track?.stop() }
        runCatching { track?.release() }
        track = null
        if (modeSet) {
            modeSet = false
            val audioManager = context.getSystemService(Context.AUDIO_SERVICE) as AudioManager
            @Suppress("DEPRECATION")
            audioManager.isSpeakerphoneOn = false
            audioManager.mode = prevAudioMode
        }
    }

    companion object {
        const val SAMPLE_RATE = 16_000
        /** 30 ms of 16 kHz mono PCM16, matching the Pi. */
        const val FRAME_BYTES = 960
    }
}
