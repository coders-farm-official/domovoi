package com.domovoi.app.ui.shell

import com.domovoi.app.net.CAP_STATIONS
import com.domovoi.app.net.Capabilities
import com.domovoi.app.net.FEATURE_AI
import com.domovoi.app.ui.screens.home.everythingTiles
import com.domovoi.app.testing.ourCaps
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The household's "AI features" switch (`features.ai`, AI optional). Off,
 * the home server's chat stays on every launcher: it still runs house
 * commands (timers, music, announcements) and says AI is off at the top
 * (core-0100 / core-0103). Absent (an older server, a manifest that failed
 * to load) and true keep Chat too.
 */
class AiOffChatTest {
    private val aiOff = Capabilities(features = mapOf(FEATURE_AI to false))
    private val aiOn = Capabilities(features = mapOf(FEATURE_AI to true))
    private val before = onDeviceAssistant

    @After fun restore() {
        onDeviceAssistant = before
    }

    @Test fun theServersChatStaysWithAiOff() {
        onDeviceAssistant = { false }
        assertTrue(Route.Chat.visibleWith(Capabilities.EMPTY))
        assertTrue(Route.Chat.visibleWith(aiOn))
        assertTrue(Route.Chat.visibleWith(aiOff))
        assertTrue(Route.Chat.visibleOn(aiOff, shared = false))
        // features.chat is the voice chat mode, not this switch.
        assertTrue(Route.Chat.visibleWith(Capabilities(features = mapOf("chat" to false))))
        // Every other screen is as it was; plugin gates still apply on top.
        Route.entries.filter { it != Route.Chat }.forEach {
            assertEquals(it.name, it.visibleWith(Capabilities.EMPTY), it.visibleWith(aiOff))
        }
        val radioAiOff = ourCaps(CAP_STATIONS, features = mapOf(FEATURE_AI to false))
        assertTrue(Route.Stations.visibleWith(radioAiOff))
        assertTrue(Route.Chat.visibleWith(radioAiOff))
        // On every launcher, as with AI on.
        assertTrue(Route.Chat in WorkspaceRoutes.filter { it.visibleOn(aiOff, shared = false) })
        assertTrue(Route.Chat in everythingTiles(aiOff, shared = false, bar = listOf(Route.Home, Route.Music)))
        assertEquals(PhoneBar.routes(null, aiOn, shared = false), PhoneBar.routes(null, aiOff, shared = false))
        assertTrue(StartRoute.visibleWith(aiOff))
    }

    @Test fun aHiddenChatsPlaceholderSaysWhy() {
        assertEquals(
            "chat is turned off" to "this server has its AI features turned off",
            Route.Chat.unavailableNote(aiOff),
        )
        // A screen that uses a plugin of ours names neither (PluginGateTest).
        assertEquals("this screen isn't available", Route.Stations.unavailableNote(aiOff).first)
        assertEquals("chat isn't available", Route.Chat.unavailableNote(Capabilities.EMPTY).first)
    }
}
