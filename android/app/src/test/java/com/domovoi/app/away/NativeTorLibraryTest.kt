package com.domovoi.app.away

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Test
import java.io.File
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.security.MessageDigest

/**
 * Away chat's Tor library (libdomovoi_tor.so, built from the repository's
 * native/domovoi-tor crate by its build-android.sh). Git holds only
 * android/native/domovoi-tor/SHA256SUMS and BUILD-INFO.txt: the Gradle task
 * domovoiTorLibs fetches the published libraries (or takes a from-source
 * build) and stops the build on any hash mismatch. Here: SHA256SUMS records
 * all four ABIs and no library is committed; and, when domovoiTorLibs ran in
 * the same build, the libraries it verified are the recorded ones, each for
 * its ABI with the four JNI calls ArtiTor makes, the 64-bit ones load on
 * 16 KB-page phones, and no build machine's path is in them.
 */
class NativeTorLibraryTest {
    private val dir: File = listOf(File("../native/domovoi-tor"), File("android/native/domovoi-tor"), File("native/domovoi-tor"))
        .firstOrNull { File(it, "SHA256SUMS").isFile } ?: error("android/native/domovoi-tor not found")

    private val sums = File(dir, "SHA256SUMS").readLines().filter { it.isNotBlank() }
        .associate { it.substringAfter("  ") to it.substringBefore("  ") }

    private val abis = mapOf("arm64-v8a" to (2 to 183), "x86_64" to (2 to 62), "armeabi-v7a" to (1 to 40), "x86" to (1 to 3))

    /** What domovoiTorLibs wrote in this build (build/domovoi-tor/jniLibs). */
    private val verified: File? = System.getProperty("domovoi.tor.libs")?.let(::File)

    private fun sha256(bytes: ByteArray) = MessageDigest.getInstance("SHA-256").digest(bytes).joinToString("") { "%02x".format(it) }

    @Test fun sha256SumsRecordsEveryAbiAndNoLibraryIsCommitted() {
        assertEquals(abis.keys.map { "jniLibs/$it/libdomovoi_tor.so" }.toSet(), sums.keys)
        sums.values.forEach { assertTrue(it, it.matches(Regex("[0-9a-f]{64}"))) }
        assertTrue(File(dir, "BUILD-INFO.txt").readText().contains("arti-client: "))
        val committed = dir.walkTopDown().filter { it.isFile && it.name.endsWith(".so") }.toList()
        assertTrue("binaries belong to the domovoi-models release, not git: $committed", committed.isEmpty())
    }

    private fun present(): Map<String, File> {
        val libs = abis.keys.associateWith { File(verified ?: File("/nonexistent"), "$it/libdomovoi_tor.so") }.filterValues { it.isFile }
        assumeTrue(
            "libdomovoi_tor.so wasn't fetched in this build (the domovoiTorLibs task didn't run): " +
                "./gradlew testDebugUnitTest assembleDebug fetches and checks it",
            libs.isNotEmpty(),
        )
        return libs
    }

    @Test fun theVerifiedLibrariesAreTheRecordedOnes() {
        present().forEach { (abi, f) ->
            val path = "jniLibs/$abi/libdomovoi_tor.so"
            assertEquals(path, sums[path], sha256(f.readBytes()))
        }
    }

    @Test fun eachIsForItsAbiWithTheJniCallsAndNoBuildPaths() {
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
            listOf("nativeStart", "nativeOpen", "nativeStop", "nativeLastError").forEach {
                assertTrue("$abi: $it", text.contains("Java_com_domovoi_app_away_ArtiTor_$it"))
            }
            // DAC2's ML-KEM calls (HybridKem.kt): the three the app makes, and the rest the library carries.
            listOf("nativeKeygen", "nativeDecapsulate", "nativeFree", "nativeValidateEk", "nativeEncapsulate", "nativeCombine").forEach {
                assertTrue("$abi: $it", text.contains("Java_com_domovoi_app_away_HybridKem_$it"))
            }
            assertTrue(abi, !text.contains("/Users/") && !text.contains("/home/runner") && !text.contains(".cargo/registry"))
        }
    }
}
