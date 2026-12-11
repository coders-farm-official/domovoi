package com.domovoi.app.away

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/**
 * Security's rule for DAC2 test hooks: anything that changes away chat's
 * handshake (forcing DAC1/classic, swapping the ML-KEM backend for a test
 * one, faking "no library", lowering the rekey thresholds) exists only in
 * test code, never in the app. The app has no such switch today: it always
 * uses the JNI [HybridKem] and the real rekey thresholds. This scans the
 * main source set so it stays that way:
 *
 *  - no test backend or test policy is named in main;
 *  - [HybridKem.backend] changes only through useBackendForTests, whose
 *    first statement refuses unless BuildConfig.DEBUG and the test classes
 *    (TestKem) are present: so never in a release build (R8 folds DEBUG to
 *    false and drops the swap), and only under a test run;
 *  - only [AwayDial] and [AwayConnection] take or pass the test-only
 *    parameters (kem, rekey thresholds, hello builders, ephemeral);
 *  - nothing in the away package reads a system property, an environment
 *    variable, an intent extra or a preference to choose a handshake, and
 *    any BuildConfig read there sits under a BuildConfig.DEBUG guard;
 *  - no debug or release source set carries away code.
 */
class AwayTestHooksScanTest {
    private val appDir: File = listOf(File("."), File("app")).first { File(it, "src/main/java").isDirectory }
    private val main = File(appDir, "src/main/java")
    private val away = File(main, "com/domovoi/app/away")

    private fun kt(root: File): List<File> = root.walkTopDown().filter { it.isFile && it.extension == "kt" }.toList()

    /** Code lines only: comments and blank lines dropped, numbered. */
    private fun code(f: File): List<Pair<Int, String>> {
        var inBlock = false
        val out = mutableListOf<Pair<Int, String>>()
        f.readLines().forEachIndexed { i, raw ->
            var line = raw
            if (inBlock) {
                val end = line.indexOf("*/")
                if (end < 0) return@forEachIndexed
                inBlock = false
                line = line.substring(end + 2)
            }
            while (true) {
                val start = line.indexOf("/*")
                if (start < 0) break
                val end = line.indexOf("*/", start + 2)
                if (end < 0) { line = line.substring(0, start); inBlock = true; break }
                line = line.substring(0, start) + line.substring(end + 2)
            }
            line = line.substringBefore("//")
            if (line.isNotBlank()) out += (i + 1) to line
        }
        return out
    }

    private fun offenders(files: List<File>, bad: Regex): List<String> =
        files.flatMap { f -> code(f).filter { bad.containsMatchIn(it.second) }.map { "${f.name}:${it.first}: ${it.second.trim()}" } }

    @Test fun mainNamesNoTestBackendOrPolicy() {
        val bad = Regex("""\b(TestKem|FakeKem|FixedKem|NoKem|NoLibraryKem|ForceDac1|forceDac1|forceClassic|ForTest|forTest|TestPolicy|TestRekey)\b""")
        val hits = offenders(kt(main), bad)
            // The call engine's own step hooks are not away chat's handshake.
            .filterNot { it.startsWith("AwayCallEngine.kt") }
            // The one allowed spot: the debug-only swap's check that test classes exist.
            .filterNot { it.startsWith("HybridKem.kt") && it.contains("Class.forName(\"com.domovoi.app.away.TestKem\")") }
        assertEquals("test backend or policy named in main:\n" + hits.joinToString("\n"), emptyList<String>(), hits)
    }

    @Test fun theKemBackendSwapIsDebugAndTestClassesOnly() {
        val all = kt(main)
        // The whole away package: the LLM's unrelated `backend` setting lives elsewhere.
        val hits = offenders(kt(away).filterNot { it.name == "HybridKem.kt" },
            Regex("""\bHybridKem\.backend\s*=[^=]|\bvar\s+backend\b|\btestBackend\s*="""))
        assertTrue("the KEM backend is assigned outside HybridKem.kt:\n" + hits.joinToString("\n"), hits.isEmpty())
        // The only way in is useBackendForTests, named nowhere else in main.
        val users = offenders(all, Regex("""\buseBackendForTests\b""")).filterNot { it.startsWith("HybridKem.kt") }
        assertTrue("useBackendForTests used by app code:\n" + users.joinToString("\n"), users.isEmpty())
        val kem = code(File(away, "HybridKem.kt")).map { it.second.trim() }
        // Its first statement is the guard; the assignment follows it.
        val at = kem.indexOfFirst { it.startsWith("internal fun useBackendForTests") }
        assertTrue("useBackendForTests is gone or moved", at >= 0)
        assertEquals("check(BuildConfig.DEBUG && testClassesPresent()) { \"a test ML-KEM backend is for debuggable test runs only\" }", kem[at + 1])
        assertEquals("testBackend = b", kem[at + 2])
        assertTrue("the backend getter is the native one unless a guarded swap set one",
            kem.contains("internal val backend: KemBackend get() = testBackend ?: Native"))
        assertTrue("the test-class check names the test backend's own class",
            kem.any { it.contains("Class.forName(\"com.domovoi.app.away.TestKem\")") })
    }

    @Test fun onlyTheDialAndTheConnectionTouchTheHandshakeKnobs() {
        val knob = Regex("""\b(rekeyFrames|rekeyMs|helloFor|splitHello2|msg2Size|REKEY_FRAMES|REKEY_MS)\b|\bkem\s*=|\bephemeral\s*=""")
        // AwayNoise.kt declares NoiseIK's own test-only `ephemeral`; the call sites are checked below.
        val others = kt(main).filterNot { it.name in setOf("AwayDial.kt", "AwayConnection.kt", "AwayNoise.kt") }
        val hits = offenders(others, knob)
        assertEquals("a handshake knob outside AwayDial/AwayConnection:\n" + hits.joinToString("\n"), emptyList<String>(), hits)
        // The app's handshake call fixes no ephemeral key and no hello builder.
        val calls = code(File(away, "AwayConnection.kt")).filter { it.second.contains("hybridHandshake(") && !it.second.contains("fun ") }
        assertEquals(listOf("val (transport, maxPicture) = hybridHandshake(stream, staticPrivate, housePublic, version, kem, timedOut)"), calls.map { it.second.trim() })
        assertTrue(code(File(away, "AwayConnection.kt")).any { it.second.trim() == "val hs = NoiseIK(true, AwayWire.PROLOGUE_PQ, staticPrivate, housePublic, ephemeral)" })
        // The thresholds are constants, not read from anywhere.
        val consts = code(File(away, "AwayConnection.kt")).map { it.second.trim() }
        assertTrue(consts.any { it == "const val REKEY_FRAMES = 65_536" })
        assertTrue(consts.any { it == "const val REKEY_MS = 600_000L" })
        // The app's one dial uses every default.
        assertTrue(code(File(away, "AwaySession.kt")).any { it.second.contains("AwayDial.dial(open, e, version, isPinned, mayRetry)") })
    }

    @Test fun noRuntimeSwitchChoosesTheHandshake() {
        val switch = Regex("""System\.getProperty|System\.getenv|\bgetenv\b|getStringExtra|getBooleanExtra|getIntExtra|\.getExtra|SharedPreferences|getSharedPreferences|BuildConfig\.|Instrumentation|org\.junit|org\.robolectric|isRunningTest""")
        val unguarded = mutableListOf<String>()
        for (f in kt(away)) {
            val lines = code(f)
            lines.forEachIndexed { i, (n, text) ->
                if (!switch.containsMatchIn(text)) return@forEachIndexed
                val guarded = text.contains("BuildConfig.DEBUG") && !Regex("""BuildConfig\.(?!DEBUG\b)""").containsMatchIn(text) ||
                    lines.subList(maxOf(0, i - 3), i).any { it.second.contains("BuildConfig.DEBUG") } && !text.contains("getProperty")
                if (!guarded) unguarded += "${f.name}:$n: ${text.trim()}"
            }
        }
        assertEquals("a switch read in the away package outside a BuildConfig.DEBUG guard:\n" + unguarded.joinToString("\n"), emptyList<String>(), unguarded)
    }

    @Test fun noDebugOrReleaseSourceSetCarriesAwayCode() {
        for (set in listOf("debug", "release")) {
            val dir = File(appDir, "src/$set")
            val hits = if (dir.isDirectory) dir.walkTopDown().filter { it.isFile && it.extension in setOf("kt", "java") && ("away" in it.path || it.readText().let { s -> "HybridKem" in s || "KemBackend" in s }) }.map { it.path }.toList() else emptyList()
            assertEquals("away code in the $set source set: $hits", emptyList<String>(), hits)
        }
    }
}
