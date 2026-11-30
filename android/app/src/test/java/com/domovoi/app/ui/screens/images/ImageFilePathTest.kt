package com.domovoi.app.ui.screens.images

import okhttp3.HttpUrl.Companion.toHttpUrl
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** R7-APP3-1: a picture's name comes from the house's history; it names one
 *  path segment of the request and can never change the route. */
class ImageFilePathTest {
    private val base = "http://192.168.1.10:6369"
    private val prefix = "/api/plugins/imagegen/file/"

    private fun requestPath(name: String): List<String> =
        (base + imageFilePath(name)!!).toHttpUrl().pathSegments

    @Test fun aPlainNameIsUsedAsItWas() {
        assertEquals(prefix + "dog_00012_.png", imageFilePath("dog_00012_.png"))
        assertEquals(prefix + "a%20cat.png", imageFilePath("a cat.png"))
    }

    @Test fun aNameNeverChangesTheRequestPath() {
        for (n in listOf("../../../api/admin", "a/b.png", "/etc/x", "..%2F..%2Fx", "%2e%2e", "a?b=1#c", "..\\x", "sub/../x")) {
            val segs = requestPath(n)
            assertEquals("\"$n\"", listOf("api", "plugins", "imagegen", "file", n), segs)
        }
    }

    @Test fun aDotSegmentIsNoName() {
        assertNull(imageFilePath(".."))
        assertNull(imageFilePath("."))
        assertNull(imageFilePath(""))
        assertNull(imageFilePath("  "))
    }
}
