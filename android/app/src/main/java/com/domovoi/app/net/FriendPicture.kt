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

    enum class Verdict { Fetch, TooBig }

    /** Over the ceiling is too big; a size the listing didn't give is fetched, under the streaming ceiling. */
    fun verdict(size: Long?): Verdict = if (size != null && size > MAX_BYTES) Verdict.TooBig else Verdict.Fetch

    /** Whether the app's own viewer may show this file. Never one from a friend, whatever its extension says. */
    fun viewsInApp(received: Boolean, kind: String): Boolean = !received && kind == "image"

    /** What the Photos details may do with a picture's raw file. */
    enum class Plan { Plain, Capped, SaveOnly }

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
