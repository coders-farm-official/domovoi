package com.domovoi.app.away

import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put
import org.bouncycastle.crypto.params.Ed25519PrivateKeyParameters
import org.bouncycastle.crypto.signers.Ed25519Signer
import java.security.SecureRandom
import java.util.Base64

/**
 * A house that signs its away answers as the real one does (R7-TOR-1):
 * an Ed25519 key (Bouncy Castle signs; the app's own verifier checks), the
 * doc over what it "holds" for the phone, and the envelope around it.
 */
class SignedHouse(seed: ByteArray = ByteArray(32).also { SecureRandom().nextBytes(it) }) {
    private val key = Ed25519PrivateKeyParameters(seed, 0)
    val publicKey: String = Base64.getEncoder().encodeToString(key.generatePublicKey().encoded)

    var onion = "c6vzbdqxcihykkhnkk4j4b4dvdi6er3btvzs67gmazudt2qffoqe2pyd.onion"
    var port = 80
    var houseNoisePub: String = AwayKeys.b64url(Curve25519.publicOf(Curve25519.newPrivate()))
    var proto = 1

    fun sign(message: ByteArray): String {
        val s = Ed25519Signer()
        s.init(true, key)
        s.update(message, 0, message.size)
        return Base64.getEncoder().encodeToString(s.generateSignature())
    }

    fun doc(
        kind: String,
        deviceId: String,
        noisePub: String,
        torAuthPub: String,
        challenge: String?,
        issuedAt: Long = System.currentTimeMillis() / 1000,
    ): JsonObject = buildJsonObject {
        put("kind", kind)
        put("device_id", deviceId)
        put("noise_pub", noisePub)
        put("tor_auth_pub", torAuthPub)
        put("onion", onion)
        put("port", port)
        put("house_noise_pub", houseNoisePub)
        put("proto", proto)
        put("issued_at", issuedAt)
        if (challenge != null) put("challenge", challenge)
    }

    /** The `signed` envelope over [doc]; [envelopeKey] is what it CLAIMS. */
    fun signed(context: String, doc: JsonObject, envelopeKey: String = publicKey): JsonObject = buildJsonObject {
        put("algorithm", "ed25519")
        put("public_key", envelopeKey)
        put("doc", doc)
        put("signature", sign(AwaySigned.message(context, doc)!!))
    }

    /** The enroll answer for a request [body] from [deviceId]: the
     *  top-level fields and, unless [signedBlock] says otherwise, a signed
     *  doc echoing the request's keys and challenge. */
    fun enrollAnswer(
        body: JsonObject,
        deviceId: String,
        state: String = "starting",
        extra: Map<String, JsonElement> = emptyMap(),
        /** The `signed` field for the doc (null: none at all). */
        signedBlock: (JsonObject) -> JsonElement? = { signed(AwaySigned.ENROLL_CONTEXT, it) },
    ): String {
        val doc = doc(
            AwaySigned.ENROLL_KIND, deviceId,
            body["noise_pub"]!!.jsonPrimitive.content, body["tor_auth_pub"]!!.jsonPrimitive.content,
            (body["challenge"] as? JsonPrimitive)?.content,
        )
        val signedJson = signedBlock(doc)
        return JsonObject(
            mapOf(
                "onion" to JsonPrimitive(onion), "port" to JsonPrimitive(port),
                "house_noise_pub" to JsonPrimitive(houseNoisePub), "proto" to JsonPrimitive(proto),
                "state" to JsonPrimitive(state),
            ) + extra + (signedJson?.let { mapOf("signed" to it) } ?: emptyMap()),
        ).toString()
    }

    /** A status answer: enrolled, with the house holding [noisePub] and
     *  [torAuthPub] for [deviceId], signed over [challenge] unless [unsigned]. */
    fun statusAnswer(
        deviceId: String, noisePub: String, torAuthPub: String, challenge: String?, unsigned: Boolean = false,
        by: SignedHouse = this, calls: Int? = null,
    ): String {
        val plain = doc(AwaySigned.STATUS_KIND, deviceId, noisePub, torAuthPub, challenge)
        val doc = if (calls == null) plain else JsonObject(plain + ("calls" to JsonPrimitive(calls)))
        val base = mapOf<String, JsonElement>(
            "house" to JsonPrimitive("on"), "enrolled" to JsonPrimitive(true), "state" to JsonPrimitive("ready"),
            "seconds_left" to kotlinx.serialization.json.JsonNull,
        )
        return JsonObject(if (unsigned) base else base + ("signed" to by.signed(AwaySigned.STATUS_CONTEXT, doc, envelopeKey = publicKey))).toString()
    }

    companion object {
        const val DEVICE = "android-1a2b3c"
    }
}
