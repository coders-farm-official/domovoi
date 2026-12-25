package com.domovoi.app.ui.shell

import org.junit.Assert.assertEquals
import org.junit.Test

/** The image screen goes by its plugin's name. */
class ImageGenNameTest {
    @Test fun theImageScreenIsCalledImageGen() {
        assertEquals("Image Gen", Route.Images.label)
    }
}
