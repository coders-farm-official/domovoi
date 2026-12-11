package com.domovoi.app

import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/**
 * The offline-shell crash (1.5.0, a cold launch away from home with a saved
 * house that had been reached before): `ClassCastException: Saver cannot be
 * cast to Function0` in a `remember` slot of OfflineShell, as the shell
 * flipped from "Looking" to the offline screen. Testing showed the cause on
 * an emulator, debug and R8 alike: Kotlin 2.4's Compose compiler turns on
 * code generation (IntrinsicRemember, OptimizeNonSkippingGroups,
 * PausableComposition) written for Compose runtime 1.8+, and this app's BOM
 * pins runtime 1.7.6. With those three disabled it passes; with only the
 * key(mode) change it still crashed.
 *
 * So while the Compose BOM is older than the first one with runtime 1.8
 * (2025.04.00), the three must stay disabled in app/build.gradle.kts. A
 * Kotlin upgrade that drops or renames the flags fails this build loudly
 * rather than quietly turning the generation back on. The lasting fix is
 * the BOM upgrade; once that's in, this test lets the flags go.
 */
class ComposeCompilerFlagsTest {

    private fun file(vararg candidates: String): File =
        candidates.map { File(it) }.first { it.isFile }

    @Test fun runtimeSensitiveComposeGenerationStaysOffUntilTheBomCatchesUp() {
        val toml = file("gradle/libs.versions.toml", "../gradle/libs.versions.toml").readText()
        val bom = Regex("""(?m)^composeBom\s*=\s*"([0-9.]+)"""").find(toml)?.groupValues?.get(1)
            ?: error("composeBom not found in libs.versions.toml")
        val (year, month) = bom.split('.').let { it[0].toInt() to it[1].toInt() }
        val runtimeBelow18 = year < 2025 || (year == 2025 && month < 4)
        if (!runtimeBelow18) return

        val gradle = file("build.gradle.kts", "app/build.gradle.kts").readText()
        val block = gradle.substringAfter("composeCompiler {").substringBefore("\n}")
        for (flag in listOf("IntrinsicRemember", "OptimizeNonSkippingGroups", "PausableComposition")) {
            assertTrue(
                "Compose BOM $bom has runtime < 1.8, so ComposeFeatureFlag.$flag must stay disabled in composeCompiler (offline-shell crash)",
                block.contains("ComposeFeatureFlag.$flag.disabled()"),
            )
        }
        assertTrue("composeCompiler must apply the disabled flags", block.contains("featureFlags.set("))
    }
}
