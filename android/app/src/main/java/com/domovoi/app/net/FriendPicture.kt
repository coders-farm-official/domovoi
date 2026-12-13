package com.domovoi.app.net

import java.io.IOException
import java.io.InputStream
import java.io.OutputStream

/**
 * A picture another house sent (R8 security, friend pictures).
 *
 * A friend's file is another house's bytes. This app never decodes them in
 * its own process: no Coil request, no BitmapFactory, no ImageDecoder, no
 * in-app viewer, and no thumbnail cache is ever built from them. A person
 * who wants to look at one hands it to another app (the system viewer, over
 * the FileProvider), which decodes it outside this process. And:
 *
 *  * the size comes from the LISTING and is checked before any byte is
 *    fetched: over [MAX_BYTES], nothing is fetched for a preview and only
 *    Save is offered;
 *  * the same ceiling is enforced again while the bytes stream ([copyCapped]),
 *    because the listing may have lied or have no size at all;
 *  * the kind is the friend's chosen extension, so nothing may route a
 *    received file to the app's own viewer by kind ([viewsInApp]).
 *
 * The iPhone's `FriendPicturePreview` has the same ceiling.
 */
internal object FriendPicture {
    /** The most a friend's picture may weigh for a preview: 50 MB. */
    const val MAX_BYTES: Long = 50L * 1_048_576

    const val TOO_BIG =
        "This picture is too big to preview here. You can save it to look at in another app."

    const val SVG_SAVED_ONLY =
        "A friend's drawing (.svg) can hold scripts, so it is saved and never opened or previewed here."

    const val NOT_LOOKED_AT =
        "Domovoi hasn't looked at this picture yet, so it can't be opened here."

    enum class Verdict { Fetch, TooBig }

    /**
     * A file whose NAME says it is an SVG (.svg or .svgz, any case, trailing
     * blanks ignored). An SVG is a document that can carry script and links,
     * so a friend's is saved and never previewed or handed to a viewer. The
     * name is all a friend's file has: its kind and MIME are theirs to choose.
     */
    fun isSvg(name: String): Boolean {
        val n = name.trim().lowercase()
        return n.endsWith(".svg") || n.endsWith(".svgz")
    }

    /**
     * Strict: only a listed size from 0 to [MAX_BYTES] is fetched. Over the
     * ceiling, a negative size, or no size at all (missing, or not a number:
     * the JSON reader turns that into null) is [Verdict.TooBig]: nothing is
     * fetched for a preview or a share, and only Save is offered. (The
     * streaming ceiling still applies to Save-less fetches.)
     */
    fun verdict(size: Long?): Verdict = if (size != null && size in 0..MAX_BYTES) Verdict.Fetch else Verdict.TooBig

    /** Whether the app's own viewer may show this file. Never one from a friend, whatever its extension says. */
    fun viewsInApp(received: Boolean, kind: String): Boolean = !received && kind == "image"

    /** What the Photos details may do with a picture's raw file. */
    enum class Plan { Plain, Capped, SaveOnly }

    /**
     * [plan] with the file's name: a received (or not yet known) SVG is
     * [Plan.SaveOnly] whatever its size; the person's own are not held back.
     */
    fun plan(received: Boolean?, size: Long?, name: String): Plan =
        if (received != false && isSvg(name)) Plan.SaveOnly else plan(received, size)

    /**
     * [received]: from a friend house (true), not (false), or not known yet
     * or not readable (null). Unknown is treated as a friend's: the cap is
     * the safe side. [size] is the listing's.
     */
    fun plan(received: Boolean?, size: Long?): Plan = when {
        received == false -> Plan.Plain
        verdict(size) == Verdict.TooBig -> Plan.SaveOnly
        else -> Plan.Capped
    }

    /**
     * The one line that says why a picture is Save only, or null while that
     * isn't known yet. [notCatalogued]: the house has no record of it (so its
     * owner can't be told, and open and share stay out); [loaded]: its
     * details have arrived.
     */
    fun saveOnlyLine(name: String, notCatalogued: Boolean, loaded: Boolean): String? = when {
        isSvg(name) -> SVG_SAVED_ONLY
        notCatalogued -> NOT_LOOKED_AT
        loaded -> TOO_BIG
        else -> null
    }

    /** Thrown when the bytes pass [MAX_BYTES] while they stream. */
    class TooBigException : IOException(TOO_BIG)

    /** Copy [input] to [out], never past [maxBytes]; throws [TooBigException] on the first byte over. */
    fun copyCapped(input: InputStream, out: OutputStream, maxBytes: Long = MAX_BYTES): Long {
        val buf = ByteArray(16 * 1024)
        var total = 0L
        while (true) {
            val n = input.read(buf)
            if (n < 0) return total
            total += n
            if (total > maxBytes) throw TooBigException()
            out.write(buf, 0, n)
        }
    }
}

/**
 * A listed size that never fails the listing: a number is read as one, and
 * anything else (a string, an object, a float, null) is null, which
 * [FriendPicture.verdict] treats as "no size": Save only.
 */
internal object LenientSize : kotlinx.serialization.KSerializer<Long?> {
    override val descriptor: kotlinx.serialization.descriptors.SerialDescriptor =
        kotlinx.serialization.descriptors.buildClassSerialDescriptor("LenientSize")

    override fun deserialize(decoder: kotlinx.serialization.encoding.Decoder): Long? {
        val input = decoder as? kotlinx.serialization.json.JsonDecoder ?: return decoder.decodeLong()
        val el = input.decodeJsonElement()
        val prim = el as? kotlinx.serialization.json.JsonPrimitive ?: return null
        return if (prim.isString) null else prim.content.toLongOrNull()
    }

    override fun serialize(encoder: kotlinx.serialization.encoding.Encoder, value: Long?) {
        if (value == null) encoder.encodeNull() else encoder.encodeLong(value)
    }
}
