package com.domovoi.app.calls.direct

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Test
import java.io.File
import java.lang.reflect.Modifier
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.security.MessageDigest

/**
 * Calls from away's native library (libdomovoi_calls.so, built from the
 * repository's native/domovoi-calls by its build-android.sh). Git holds only
 * android/native/domovoi-calls/SHA256SUMS and BUILD-INFO.txt; the Gradle task
 * domovoiCallsLibs fetches the published libraries (once published) or takes
 * a from-source build, and stops the build on any hash mismatch. Here:
 * SHA256SUMS records all four ABIs and no library is committed; and, when
 * domovoiCallsLibs packaged libraries in the same build, they are the
 * recorded ones, each for its ABI, exporting every JNI call [NativeCalls]
 * declares, loadable on 16 KB-page phones, with no build machine's path.
 */
class NativeCallsLibraryTest {
    private val dir: File = listOf(File("../native/domovoi-calls"), File("android/native/domovoi-calls"), File("native/domovoi-calls"))
        .firstOrNull { File(it, "SHA256SUMS").isFile } ?: error("android/native/domovoi-calls not found")

    private val sums = File(dir, "SHA256SUMS").readLines().filter { it.isNotBlank() }
        .associate { it.substringAfter("  ") to it.substringBefore("  ") }

    /** ABI -> (ELF class, e_machine) */
    private val abis = mapOf("arm64-v8a" to (2 to 183), "x86_64" to (2 to 62), "armeabi-v7a" to (1 to 40), "x86" to (1 to 3))

    private val verified: File? = System.getProperty("domovoi.calls.libs")?.let(::File)

    private fun sha256(bytes: ByteArray) = MessageDigest.getInstance("SHA-256").digest(bytes).joinToString("") { "%02x".format(it) }

    /** The `external fun`s the binding declares. */
    private val jni = NativeCalls::class.java.declaredMethods.filter { Modifier.isNative(it.modifiers) }.map { it.name }.toSet()

    @Test fun sha256SumsRecordsEveryAbiAndNoLibraryIsCommitted() {
        assertEquals(abis.keys.map { "jniLibs/$it/libdomovoi_calls.so" }.toSet(), sums.keys)
        sums.values.forEach { assertTrue(it, it.matches(Regex("[0-9a-f]{64}"))) }
        assertTrue(File(dir, "BUILD-INFO.txt").readText().contains("libudx: "))
        val committed = dir.walkTopDown().filter { it.isFile && it.name.endsWith(".so") }.toList()
        assertTrue("binaries belong to the domovoi-models release, not git: $committed", committed.isEmpty())
    }

    @Test fun theBindingDeclaresTheWholeJniSurface() {
        assertEquals(24, jni.size)
        assertTrue(jni.all { it.startsWith("native") })
    }

    private fun present(): Map<String, File> {
        val libs = abis.keys.associateWith { File(verified ?: File("/nonexistent"), "$it/libdomovoi_calls.so") }.filterValues { it.isFile }
        assumeTrue(
            "libdomovoi_calls.so isn't in this build (unpublished, and no -Pdomovoi.calls.fromSource)",
            libs.isNotEmpty(),
        )
        return libs
    }

    @Test fun theVerifiedLibrariesAreTheRecordedOnes() {
        present().forEach { (abi, f) ->
            val path = "jniLibs/$abi/libdomovoi_calls.so"
            assertEquals(path, sums[path], sha256(f.readBytes()))
        }
    }

    @Test fun eachIsForItsAbiWithEveryJniCallAndNoBuildPaths() {
        present().forEach { (abi, f) ->
            val want = abis.getValue(abi)
            val bytes = f.readBytes()
            val elf = ByteBuffer.wrap(bytes).order(ByteOrder.LITTLE_ENDIAN)
            assertEquals(0x464C457F, elf.getInt(0))
            assertEquals(abi, want.first, elf.get(4).toInt())
            assertEquals(abi, want.second, elf.getShort(0x12).toInt())
            if (want.first == 2) {
                val phoff = elf.getLong(0x20).toInt()
                val loads = (0 until elf.getShort(0x38).toInt()).map { phoff + it * elf.getShort(0x36).toInt() }.filter { elf.getInt(it) == 1 }
                loads.forEach { assertTrue("$abi: PT_LOAD align ${elf.getLong(it + 48)}", elf.getLong(it + 48) >= 16_384) }
            }
            val text = String(bytes, Charsets.ISO_8859_1)
            jni.forEach { assertTrue("$abi: $it", text.contains("Java_com_domovoi_app_calls_direct_NativeCalls_$it\u0000")) }
            assertTrue(abi, !text.contains("/Users/") && !text.contains("/home/") && !text.contains("/private/"))
        }
    }
}
