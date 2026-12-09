package com.domovoi.app.backup

import android.content.ContentResolver
import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.ColorSpace
import android.graphics.ImageDecoder
import android.net.Uri
import android.os.Build
import androidx.annotation.RequiresApi
import androidx.exifinterface.media.ExifInterface
import java.io.File
import java.io.FileOutputStream
import java.io.IOException

/*
 * The Android half of a JPEG copy (HeicCopy.kt has the rules): Android 9 or
 * newer with a HEIF decoder (ImageDecoder.isMimeTypeSupported("image/heif"),
 * not only the version: some phones lack it, HEIC plan A.1). ImageDecoder
 * reads straight from the content uri (never the whole file in the heap),
 * decodes to at most 4096 px, upright, in sRGB, into software memory; the
 * JPEG (quality 85) goes to a temporary file, and then the allowlisted EXIF
 * (dates, camera, GPS; orientation 1) is copied onto it with androidx
 * ExifInterface, which writes only to a file. Edits that aren't JPEGs are
 * made the same way. Android 8 makes no copies: the original only.
 */

/** Whether this phone decodes HEIF (Android 9+, and a decoder present). */
internal fun heifDecoderPresent(): Boolean =
    Build.VERSION.SDK_INT >= Build.VERSION_CODES.P && runCatching { ImageDecoder.isMimeTypeSupported("image/heif") }.getOrDefault(false)

internal class AndroidCopyMaker(
    private val resolver: ContentResolver,
    /** The uri to read [PhoneFile] through: the original (with its place) or not. */
    private val uriFor: (PhoneFile, Boolean) -> Uri,
) : CopyMaker {
    override val unavailable: String? = copyUnavailable(Build.VERSION.SDK_INT, heifDecoderPresent())

    override suspend fun make(file: PhoneFile, original: Boolean, out: File): CopyOutcome {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.P) return CopyOutcome.Failed(CopyState.NEEDS_ANDROID_9)
        val uri = uriFor(file, original)
        return try {
            val bmp = decode(uri) ?: return CopyOutcome.Failed("too_large")
            try {
                writeJpeg(bmp, out)
            } finally {
                bmp.recycle()
            }
            copyMetadata(uri, out)
            CopyOutcome.Made
        } catch (e: OutOfMemoryError) {
            out.delete()
            CopyOutcome.Failed("out_of_memory")
        } catch (e: ImageDecoder.DecodeException) {
            out.delete()
            CopyOutcome.Failed("damaged")
        } catch (e: IOException) {
            out.delete()
            CopyOutcome.Failed("unreadable")
        } catch (e: RuntimeException) {
            out.delete()
            CopyOutcome.Failed("damaged")
        }
    }

    @RequiresApi(Build.VERSION_CODES.P)
    private fun decode(uri: Uri): Bitmap? {
        var tooLarge = false
        val bmp = ImageDecoder.decodeBitmap(ImageDecoder.createSource(resolver, uri)) { decoder, info, _ ->
            val w = info.size.width
            val h = info.size.height
            if (w <= 0 || h <= 0 || w.toLong() * h > COPY_MAX_SOURCE_PIXELS) {
                tooLarge = true
                decoder.setTargetSize(1, 1)
            } else {
                // info.size is the upright size; ImageDecoder turns the photo upright.
                val size = copySize(w, h)
                decoder.setTargetSize(size.width, size.height)
            }
            decoder.allocator = ImageDecoder.ALLOCATOR_SOFTWARE
            decoder.setTargetColorSpace(ColorSpace.get(ColorSpace.Named.SRGB))
        }
        if (tooLarge) {
            bmp.recycle()
            return null
        }
        return bmp
    }

    /** The bitmap as a JPEG file: transparency onto white, a wide or deep
     *  bitmap drawn into plain 8-bit sRGB first (as chat photos do). */
    private fun writeJpeg(bmp: Bitmap, out: File) {
        val plain = bmp.config == Bitmap.Config.ARGB_8888 || bmp.config == Bitmap.Config.RGB_565
        val opaque = if (bmp.hasAlpha() || !plain) {
            Bitmap.createBitmap(bmp.width, bmp.height, Bitmap.Config.ARGB_8888).also {
                val canvas = Canvas(it)
                canvas.drawColor(Color.WHITE)
                canvas.drawBitmap(bmp, 0f, 0f, null)
            }
        } else {
            bmp
        }
        try {
            FileOutputStream(out).use { stream ->
                if (!opaque.compress(Bitmap.CompressFormat.JPEG, COPY_JPEG_QUALITY, stream)) {
                    throw IOException("the photo could not be saved as a JPEG")
                }
            }
        } finally {
            if (opaque !== bmp) opaque.recycle()
        }
    }

    /** The allowlisted tags from the original onto the JPEG at [out]. A
     *  photo whose tags can't be read still gets its copy, without them. */
    private fun copyMetadata(uri: Uri, out: File) {
        val tags = runCatching {
            resolver.openFileDescriptor(uri, "r")?.use { pfd ->
                val exif = ExifInterface(pfd.fileDescriptor)
                copyExif { exif.getAttribute(it) }
            }
        }.getOrNull() ?: mapOf(EXIF_ORIENTATION to "1")
        val target = ExifInterface(out.absolutePath)
        tags.forEach { (k, v) -> target.setAttribute(k, v) }
        target.saveAttributes()
    }
}
