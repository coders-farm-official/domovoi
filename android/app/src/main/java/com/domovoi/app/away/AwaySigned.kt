package com.domovoi.app.away

import com.domovoi.app.net.Ed25519
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import java.util.Base64

/*
 * The house's signed away-chat answers (security review round 7, R7-TOR-1).
 *
 * POST /api/away/enroll and GET /api/away/status travel over plain LAN
 * HTTP. From 1.5.0 the house signs what it holds for this phone with its
 * server identity key (the Ed25519 key the phone pinned at pairing and
 * checks on /api/health?challenge, net/ServerIdentity.kt):
 *
 *     "signed": {"algorithm": "ed25519", "public_key": …, "doc": {…}, "signature": …}
 *
 * over `<context> "\n" canonical_json(doc)`. The phone verifies with the
 * key it PINNED, never with `public_key` (informational only: an attacker
 * would simply put its own key there), and the doc must echo the fresh
 * challenge this phone sent, so an old signed answer can't be replayed.
 */
object AwaySigned {
    const val ENROLL_CONTEXT = "domovoi-away-enroll-v1"
    const val STATUS_CONTEXT = "domovoi-away-status-v1"

    /** 1.6.0: while the house speaks DAC2 its documents carry `"pq": 1` and
     *  `pq_id_commitment` and are signed under these (docs/FRIEND_HOUSES_WIRE.md). */
    const val ENROLL_CONTEXT_V2 = "domovoi-away-enroll-v2"
    const val STATUS_CONTEXT_V2 = "domovoi-away-status-v2"
    const val ENROLL_KIND = "away_enroll"
    const val STATUS_KIND = "away_status"

    /** How far `issued_at` may be from the phone's clock before it is
     *  logged (a warning only: phones' clocks drift). */
    const val CLOCK_SKEW_S = 600L

    /** What a signed document says, once it verified. */
    data class Doc(
        val deviceId: String,
        val noisePub: String,
        val torAuthPub: String,
        val onion: String,
        val port: Int,
        val houseNoisePub: String,
        val proto: Int,
        val issuedAt: Long,
        /** Calls from away (1.6.0): 1 while the house can carry them (the
         *  status document only; the enrolment document never says it). */
        val calls: Int = 0,
        /** 1.6.0: a verified v2 document: the house speaks DAC2. */
        val pq: Boolean = false,
        /** The v2 document's `pq_id_commitment` (base64 of 32 bytes), as signed. */
        val pqIdCommitment: String? = null,
    ) {
        /** Never the keys or the onion (logs). */
        override fun toString(): String = "AwaySigned.Doc(port $port, proto $proto)"
    }

    /** How a `signed` block held up. */
    sealed interface Verdict {
        data class Valid(val doc: Doc) : Verdict

        /** [code]: why, for the log (never a key or the onion). */
        data class Invalid(val code: String) : Verdict
    }

    /**
     * The house's canonical JSON for [e], byte for byte: keys sorted (by
     * code point), separators `,` and `:` with no spaces, strings escaped as
     * Python's json.dumps(ensure_ascii=False) does, integers as written,
     * UTF-8. Null for anything the house would never sign (a float).
     */
    fun canonicalJson(e: JsonElement): ByteArray? = runCatching {
        StringBuilder().also { write(e, it) }.toString().toByteArray(Charsets.UTF_8)
    }.getOrNull()

    /** The bytes the house signs: [context], a newline, the canonical doc. */
    fun message(context: String, doc: JsonObject): ByteArray? =
        canonicalJson(doc)?.let { (context + "\n").toByteArray(Charsets.UTF_8) + it }

    /**
     * Judge [signed] (an answer's `signed` field) against the identity this
     * phone [pinnedKey] (standard base64; null when none is pinned: then
     * nothing can be verified), the doc [kind] and its [context], and the
     * [challenge] this phone sent. Never throws.
     */
    fun verify(signed: JsonElement?, kind: String, pinnedKey: String?, challenge: String): Verdict {
        val (v2, v1) = if (kind == ENROLL_KIND) ENROLL_CONTEXT_V2 to ENROLL_CONTEXT else STATUS_CONTEXT_V2 to STATUS_CONTEXT
        // The context says which version it is, and the fields must agree
        // with it. A v2 document with a field stripped no longer verifies
        // under -v2, nor under -v1 (the signed bytes differ).
        val asV2 = verify(signed, v2, kind, pinnedKey, challenge)
        if (asV2 is Verdict.Valid || (asV2 as Verdict.Invalid).code != "signature") return asV2
        return verify(signed, v1, kind, pinnedKey, challenge)
    }

    /** [verify] under exactly [context]: a `-v2` one needs `"pq": 1` and a
     *  32-byte `pq_id_commitment` in the doc, any other (v1) one refuses a
     *  doc that carries either. */
    fun verify(signed: JsonElement?, context: String, kind: String, pinnedKey: String?, challenge: String): Verdict {
        val v2 = context.endsWith("-v2")
        val s = signed as? JsonObject ?: return Verdict.Invalid("unsigned")
        val pinned = pinnedKey?.let(::unb64)?.takeIf { it.size == Ed25519.KEY_SIZE }
            ?: return Verdict.Invalid("no_pinned_identity")
        if (str(s, "algorithm") != "ed25519") return Verdict.Invalid("algorithm")
        val doc = s["doc"] as? JsonObject ?: return Verdict.Invalid("no_doc")
        val signature = str(s, "signature")?.let(::unb64)?.takeIf { it.size == Ed25519.SIGNATURE_SIZE }
            ?: return Verdict.Invalid("malformed_signature")
        val bytes = message(context, doc) ?: return Verdict.Invalid("not_canonical")
        // The pinned key only. signed.public_key is never read here.
        if (!Ed25519.verify(pinned, bytes, signature)) return Verdict.Invalid("signature")
        if (str(doc, "kind") != kind) return Verdict.Invalid("kind")
        if (str(doc, "challenge") != challenge) return Verdict.Invalid("challenge")
        val carries = "pq" in doc || "pq_id_commitment" in doc
        var commitment: String? = null
        if (v2) {
            if (int(doc, "pq") != 1L) return Verdict.Invalid("pq_fields")
            commitment = str(doc, "pq_id_commitment")?.takeIf(::validCommitment) ?: return Verdict.Invalid("pq_fields")
        } else if (carries) {
            return Verdict.Invalid("pq_fields")
        }
        val parsed = Doc(
            deviceId = str(doc, "device_id") ?: return Verdict.Invalid("doc_fields"),
            noisePub = str(doc, "noise_pub") ?: return Verdict.Invalid("doc_fields"),
            torAuthPub = str(doc, "tor_auth_pub") ?: return Verdict.Invalid("doc_fields"),
            onion = str(doc, "onion") ?: return Verdict.Invalid("doc_fields"),
            port = int(doc, "port")?.takeIf { it in 0..65535 }?.toInt() ?: return Verdict.Invalid("doc_fields"),
            houseNoisePub = str(doc, "house_noise_pub") ?: return Verdict.Invalid("doc_fields"),
            proto = int(doc, "proto")?.takeIf { it in 0..Int.MAX_VALUE }?.toInt() ?: return Verdict.Invalid("doc_fields"),
            issuedAt = int(doc, "issued_at") ?: return Verdict.Invalid("doc_fields"),
            calls = int(doc, "calls")?.takeIf { it in 0..1 }?.toInt() ?: 0,
            pq = v2,
            pqIdCommitment = commitment,
        )
        return Verdict.Valid(parsed)
    }

    /** Whether [issuedAt] (seconds) is within [CLOCK_SKEW_S] of [nowS]. */
    fun freshEnough(issuedAt: Long, nowS: Long): Boolean = kotlin.math.abs(nowS - issuedAt) <= CLOCK_SKEW_S

    private fun str(o: JsonObject, k: String): String? = (o[k] as? JsonPrimitive)?.takeIf { it.isString }?.content

    private fun int(o: JsonObject, k: String): Long? =
        (o[k] as? JsonPrimitive)?.takeIf { !it.isString && INTEGER.matches(it.content) }?.content?.toLongOrNull()

    /** Standard base64 of exactly 32 bytes, canonically written. */
    private fun validCommitment(value: String): Boolean {
        val raw = unb64(value) ?: return false
        return raw.size == 32 && Base64.getEncoder().encodeToString(raw) == value
    }

    private fun unb64(value: String): ByteArray? =
        if (value.length > 256) null else runCatching { Base64.getDecoder().decode(value) }.getOrNull()

    /** A JSON integer as Python prints one (no `-0`, no leading zeros). */
    private val INTEGER = Regex("^(0|-?[1-9][0-9]*)$")

    private val BY_CODE_POINT = Comparator<String> { a, b ->
        var i = 0
        var j = 0
        while (i < a.length && j < b.length) {
            val ca = a.codePointAt(i)
            val cb = b.codePointAt(j)
            if (ca != cb) return@Comparator ca.compareTo(cb)
            i += Character.charCount(ca)
            j += Character.charCount(cb)
        }
        (a.length - i).compareTo(b.length - j)
    }

    private fun write(e: JsonElement, out: StringBuilder) {
        when (e) {
            is JsonNull -> out.append("null")
            is JsonObject -> {
                out.append('{')
                e.keys.sortedWith(BY_CODE_POINT).forEachIndexed { n, k ->
                    if (n > 0) out.append(',')
                    quote(k, out)
                    out.append(':')
                    write(e.getValue(k), out)
                }
                out.append('}')
            }
            is JsonArray -> {
                out.append('[')
                e.forEachIndexed { n, v ->
                    if (n > 0) out.append(',')
                    write(v, out)
                }
                out.append(']')
            }
            is JsonPrimitive -> when {
                e.isString -> quote(e.content, out)
                e.content == "true" || e.content == "false" -> out.append(e.content)
                INTEGER.matches(e.content) -> out.append(e.content)
                else -> throw IllegalArgumentException("not a value the house signs")
            }
        }
    }

    /** Python's json string encoding with ensure_ascii=False. */
    private fun quote(s: String, out: StringBuilder) {
        out.append('"')
        for (c in s) {
            when (c) {
                '"' -> out.append("\\\"")
                '\\' -> out.append("\\\\")
                '\n' -> out.append("\\n")
                '\r' -> out.append("\\r")
                '\t' -> out.append("\\t")
                '\b' -> out.append("\\b")
                '\u000C' -> out.append("\\f")
                else -> if (c < ' ') out.append("\\u%04x".format(c.code)) else out.append(c)
            }
        }
        out.append('"')
    }
}
