package com.domovoi.app.calls

import com.domovoi.app.net.Ed25519
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.put
import java.security.SecureRandom
import java.util.Base64

/**
 * The ring-key proof (1.6.0 calls, docs/API_REFERENCE.md §3.13d "The
 * proof"; the house's side is domovoi/calls.py `proof_message` / `prove`).
 *
 * Right after a calls socket is accepted the house sends
 * `{"type":"challenge","challenge":"<43 chars>"}`; the phone answers within
 * 10 seconds with `{"sig":"<86 chars>"}`, its ring key's Ed25519 signature
 * over the UTF-8 bytes of four lines joined by a single `\n`, no trailing
 * newline: the context, the subject (the device id on the ringing line, the
 * call id on the audio socket), the challenge exactly as received, and the
 * house identity fingerprint AS THIS PHONE PINNED IT (never one an answer
 * names). Pure, so the bytes are unit-tested against the house's.
 */
object CallProof {
    const val LISTEN_CONTEXT = "domovoi-calls-listen-v1"
    const val AUDIO_CONTEXT = "domovoi-calls-audio-v1"

    /** The house closes a failed proof with this code, reason [PROOF_REASON]. */
    const val CLOSE_PROOF = 4401
    const val PROOF_REASON = "ring_key_proof"

    /** A challenge and a call id: 32 random bytes, unpadded base64url. */
    private val ID_43 = Regex("^[A-Za-z0-9_-]{43}$")

    /** The bytes the phone signs. */
    fun message(context: String, subject: String, challenge: String, fingerprint: String): ByteArray =
        "$context\n$subject\n$challenge\n$fingerprint".toByteArray(Charsets.UTF_8)

    /** `{"sig": …}` for [challenge] with the ring key [seed]. */
    fun answer(seed: ByteArray, context: String, subject: String, challenge: String, fingerprint: String): String =
        buildJsonObject { put("sig", b64url(Ed25519.sign(seed, message(context, subject, challenge, fingerprint)))) }.toString()

    /** The challenge in a `challenge` frame, or null when [frame] isn't one
     *  (or its challenge isn't 32 bytes of unpadded base64url). */
    fun challengeOf(frame: JsonObject): String? {
        if ((frame["type"] as? JsonPrimitive)?.contentOrNull != "challenge") return null
        val c = (frame["challenge"] as? JsonPrimitive)?.takeIf { it.isString }?.content ?: return null
        return c.takeIf { ID_43.matches(it) }
    }

    /** A call id as the house makes them (43 characters of base64url). */
    fun validCallId(id: String?): Boolean = id != null && ID_43.matches(id)

    /** A fresh ring key: 32 random bytes (the Ed25519 seed). */
    fun newSeed(random: SecureRandom = SecureRandom()): ByteArray = ByteArray(32).also(random::nextBytes)

    /** The public half of [seed], unpadded base64url (43 characters), as
     *  `POST /api/calls/ring-key` takes it. */
    fun publicKey(seed: ByteArray): String = b64url(Ed25519.publicKey(seed))

    fun b64url(raw: ByteArray): String = Base64.getUrlEncoder().withoutPadding().encodeToString(raw)

    /** Bytes from unpadded base64url of exactly [size] bytes, or null. */
    fun unb64url(value: String?, size: Int): ByteArray? {
        if (value == null || value.contains('=')) return null
        val raw = runCatching { Base64.getUrlDecoder().decode(value) }.getOrNull() ?: return null
        return raw.takeIf { it.size == size }
    }
}
