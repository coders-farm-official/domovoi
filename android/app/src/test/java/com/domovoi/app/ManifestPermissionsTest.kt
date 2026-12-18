package com.domovoi.app

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import org.w3c.dom.Document
import org.w3c.dom.Element
import java.io.File
import javax.xml.parsers.DocumentBuilderFactory

/**
 * Location is approximate only (owner, 2026-12-07): no build of the app
 * declares precise or background location. Checked on the MERGED manifest,
 * the app's own with every library's merged in, exactly as the APK carries
 * it, so a dependency that declares a location permission fails here (it
 * would need a `tools:node="remove"` in the app's manifest). The build hands
 * in the variant's merged manifest (app/build.gradle.kts,
 * `domovoi.merged_manifest`), so running this test builds it first.
 *
 * Only ACCESS_COARSE_LOCATION may name the device's location: a phone
 * chat's "where am I". The phone chat can't read the Wi-Fi network's name, which Android
 * shows only with precise location (PhoneQuestionsTest).
 */
class ManifestPermissionsTest {
    private val android = "http://schemas.android.com/apk/res/android"
    private val coarse = "android.permission.ACCESS_COARSE_LOCATION"

    private fun parse(f: File): Document =
        DocumentBuilderFactory.newInstance().apply { isNamespaceAware = true }.newDocumentBuilder().parse(f)

    private fun mergedManifest(): File {
        val path = System.getProperty("domovoi.merged_manifest")
            ?: error("domovoi.merged_manifest is not set: run this test through Gradle (testDebugUnitTest)")
        return File(path).also { assertTrue("no merged manifest at $path", it.isFile) }
    }

    private fun sourceManifest(): File =
        listOf(File("src/main/AndroidManifest.xml"), File("app/src/main/AndroidManifest.xml")).firstOrNull { it.isFile }
            ?: error("cannot find src/main/AndroidManifest.xml from ${File(".").absolutePath}")

    /** Every permission the manifest asks for, in any of its tags. */
    private fun permissions(doc: Document): List<String> =
        listOf("uses-permission", "uses-permission-sdk-23").flatMap { tag ->
            val nodes = doc.getElementsByTagName(tag)
            (0 until nodes.length).mapNotNull { (nodes.item(it) as Element).getAttributeNodeNS(android, "name")?.value }
        }

    private fun locationPermissions(doc: Document): Set<String> = permissions(doc).filter(::isDeviceLocation).toSet()

    /** A permission to the device's own location. Not ACCESS_MEDIA_LOCATION,
     *  which only lets the app read the places already written in photos. */
    private fun isDeviceLocation(name: String): Boolean =
        name.contains("LOCATION") && name != "android.permission.ACCESS_MEDIA_LOCATION"

    @Test fun theMergedManifestAsksForApproximateLocationOnly() {
        val doc = parse(mergedManifest())
        assertTrue("the merged manifest has no permissions at all?", permissions(doc).size > 10)
        assertEquals(setOf(coarse), locationPermissions(doc))
    }

    /** The app's own manifest declares coarse, and any other location
     *  permission it names is only there to be removed from a library's. */
    @Test fun theAppsOwnManifestAsksForApproximateLocationOnly() {
        val doc = parse(sourceManifest())
        val tools = "http://schemas.android.com/tools"
        val declared = listOf("uses-permission", "uses-permission-sdk-23").flatMap { tag ->
            val nodes = doc.getElementsByTagName(tag)
            (0 until nodes.length).map { nodes.item(it) as Element }
        }.filter { it.getAttributeNodeNS(tools, "node")?.value != "remove" }
            .mapNotNull { it.getAttributeNodeNS(android, "name")?.value }
        assertEquals(setOf(coarse), declared.filter(::isDeviceLocation).toSet())
    }
}
