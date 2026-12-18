package com.domovoi.app.widget

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import org.w3c.dom.Document
import org.w3c.dom.Element
import java.io.File
import javax.xml.parsers.DocumentBuilderFactory

/**
 * The Now Playing widget as declared, read straight from the module's
 * sources: its receiver is not exported (no other app can press its
 * buttons), it has no periodic update (it follows the media session), it is
 * resizable, and every button id the code sets is in the layout it sets it
 * on (a missing id makes the launcher drop the whole update).
 */
class NowPlayingWidgetManifestTest {
    private val android = "http://schemas.android.com/apk/res/android"

    private fun moduleFile(rel: String): File =
        listOf(File(rel), File("app/$rel")).firstOrNull { it.isFile }
            ?: error("cannot find $rel from ${File(".").absolutePath}")

    private fun xml(rel: String): Document =
        DocumentBuilderFactory.newInstance().apply { isNamespaceAware = true }
            .newDocumentBuilder().parse(moduleFile(rel))

    private fun Document.elements(tag: String): List<Element> {
        val nodes = getElementsByTagName(tag)
        return (0 until nodes.length).map { nodes.item(it) as Element }
    }

    private fun Element.attr(name: String): String? = getAttributeNodeNS(android, name)?.value

    @Test fun theReceiverIsNotExportedAndNamesItsProviderInfo() {
        val r = xml("src/main/AndroidManifest.xml").elements("receiver").single { it.attr("name") == ".widget.NowPlayingWidget" }
        assertEquals("false", r.attr("exported"))
        assertEquals("@string/now_playing_widget_label", r.attr("label"))
        val meta = (0 until r.childNodes.length).map { r.childNodes.item(it) }.filterIsInstance<Element>()
            .single { it.tagName == "meta-data" }
        assertEquals("android.appwidget.provider", meta.attr("name"))
        assertEquals("@xml/now_playing_widget_info", meta.attr("resource"))
    }

    @Test fun itHasNoPeriodicUpdateAndIsResizable() {
        val info = xml("src/main/res/xml/now_playing_widget_info.xml").documentElement
        assertEquals("0", info.attr("updatePeriodMillis"))
        assertEquals("horizontal|vertical", info.attr("resizeMode"))
        assertEquals("@layout/now_playing_widget_wide", info.attr("initialLayout"))
        assertEquals("@layout/now_playing_widget_preview", info.attr("previewLayout"))
        assertEquals("@string/now_playing_widget_description", info.attr("description"))
    }

    private fun ids(layout: String): Set<String> =
        xml("src/main/res/layout/$layout.xml").let { doc ->
            val all = doc.getElementsByTagName("*")
            (0 until all.length).mapNotNull { (all.item(it) as Element).attr("id") }.toSet()
        }

    @Test fun everyIdTheCodeSetsIsInItsLayout() {
        val both = setOf("@android:id/background", "@+id/now_playing_art", "@+id/now_playing_title", "@+id/now_playing_main")
        val wideOnly = setOf(
            "@+id/now_playing_subtitle", "@+id/now_playing_progress",
            "@+id/now_playing_left", "@+id/now_playing_left_icon", "@+id/now_playing_left_label",
            "@+id/now_playing_right", "@+id/now_playing_right_icon", "@+id/now_playing_right_label",
        )
        val small = ids("now_playing_widget_small")
        val wide = ids("now_playing_widget_wide")
        assertTrue("small: ${both - small}", small.containsAll(both))
        assertTrue("wide: ${both + wideOnly - wide}", wide.containsAll(both + wideOnly))
        // The small layout's code path sets only these; nothing of the wide one.
        assertTrue("small has wide-only ids: ${small intersect wideOnly}", (small intersect wideOnly).isEmpty())
    }
}
