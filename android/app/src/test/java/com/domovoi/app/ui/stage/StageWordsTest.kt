package com.domovoi.app.ui.stage

import com.domovoi.app.R
import org.junit.Assert.assertEquals
import org.junit.Test
import java.io.File
import javax.xml.parsers.DocumentBuilderFactory

/** The designed words, state by state, as res/values/connection_status.xml has
 *  them: the iPhone app says the same ones. */
class StageWordsTest {
    private val byName: Map<String, String> by lazy {
        val file = listOf("src/main/res/values/connection_status.xml", "app/src/main/res/values/connection_status.xml")
            .map(::File).first { it.isFile }
        val nodes = DocumentBuilderFactory.newInstance().newDocumentBuilder().parse(file).getElementsByTagName("string")
        (0 until nodes.length).associate { i ->
            val n = nodes.item(i)
            n.attributes.getNamedItem("name").nodeValue to n.textContent.replace("\\'", "'")
        }
    }

    private val names: Map<Int, String> by lazy {
        R.string::class.java.fields.associate { it.getInt(null) to it.name }
    }

    private fun words(id: Int): String = if (id == 0) "" else byName.getValue(names.getValue(id))

    private fun row(s: Stage) = listOf(s.wire, words(s.badgeWord), words(s.headline), words(s.next), words(s.slow), s.slowAfterMs / 1000)

    @Test fun theChatStates() {
        assertEquals(
            listOf(
                listOf("connecting", "Connecting", "Connecting to your house", "You can start typing. Your message goes as soon as we're through.", "Still trying. Some networks take longer.", 20L),
                listOf("getting_ready", "Setting up", "Your house is getting ready", "It's opening its private door. Usually a minute or two.", "This one is taking a while. It can be several minutes the first time. Keep this screen open.", 120L),
                listOf("not_ready", "Not ready", "Your house wasn't ready yet", "It was still starting when we last tried. Tap Try now.", "", 0L),
                listOf("ready", "Connected", "Connected to your house", "Replies may take a little longer than on your Wi-Fi.", "", 0L),
                listOf("waiting", "Waiting", "Waiting for your house", "Your message is on this phone. We keep trying for 5 minutes.", "Still waiting. If your house just restarted, this can take a few minutes.", 90L),
                listOf("restarting", "Restarting", "Your house is restarting or shutting down", "If it's restarting, it's usually back in a few minutes.", "Not back yet. If someone switched it off, it stays off until they turn it on.", 240L),
                listOf("cant_reach", "Can't reach", "Can't reach your house", "It may be off, or this phone's connection may be weak. We check again when your network changes.", "", 0L),
                listOf("not_answering", "Can't reach", "Your house isn't answering", "Chat from away may be off. Check at home.", "", 0L),
                listOf("off", "Off", "Chat from away is turned off", "Turn it on at home, on your house's dashboard.", "", 0L),
                listOf("internet_off", "Off", "Your house isn't allowing this", "Its internet setting doesn't allow chat from away.", "", 0L),
                listOf("setup_again", "Needs home", "Set this up again at home", "This phone isn't set up for chat from away any more.", "", 0L),
            ),
            Stage.entries.filter { !it.call }.map(::row),
        )
    }

    @Test fun theCallStates() {
        assertEquals(
            listOf(
                listOf("ringing", "Ringing", "%1\$s is calling", "Answer to talk.", "", 0L),
                listOf("asking", "Ringing", "Ringing %1\$s", "Waiting for someone there, up to about half a minute.", "No answer yet.", 20L),
                listOf("call_connecting", "Connecting", "Connecting your call", "Finding a direct line home. Up to half a minute.", "Still looking. Some networks don't allow calls.", 10L),
                listOf("in_call", "Connected", "In a call with %1\$s", "", "", 0L),
                listOf("no_path", "No call", "Couldn't call home from this network", "Try again, or switch between Wi-Fi and mobile data.", "", 0L),
                listOf("call_blocked", "No call", "This network blocks calls", "Messages still work.", "", 0L),
                listOf("call_timeout", "No call", "The call took too long to connect", "Try again in a moment.", "", 0L),
                listOf("cant_call", "Not yet", "Can't call yet", "", "", 0L),
                listOf("call_ended", "Ended", "Call ended", "", "", 0L),
                listOf("call_failed", "No call", "The call didn't go through", "", "", 0L),
            ),
            Stage.entries.filter { it.call }.map(::row),
        )
    }

    @Test fun theSheetsAndTheHeader() {
        assertEquals(
            "Your phone reaches your house over a private, encrypted route through the internet. That route can take a while to open, especially just after your house restarts.",
            words(R.string.stage_why_slow_body),
        )
        assertEquals(
            "Check this phone has internet. Try Wi-Fi or mobile data. If you can ask someone at home, check the house computer is on.",
            words(R.string.stage_what_can_i_do_body),
        )
        assertEquals("Home reachable", words(R.string.stage_reach_home))
        assertEquals("Can't reach", words(R.string.stage_reach_cant))
        assertEquals("Checking", words(R.string.stage_reach_checking))
        assertEquals("Not heard lately", words(R.string.stage_reach_not_heard))
        assertEquals("Trying…", words(R.string.stage_trying))
        assertEquals("We tried again just now and still couldn't get through.", words(R.string.stage_try_failed))
        assertEquals("Switch between Wi-Fi and mobile data, or send a message.", words(R.string.stage_no_path_next_no_retry))
        assertEquals("You can send a message instead.", words(R.string.stage_call_timeout_next_no_retry))
        assertEquals("You're muted.", words(R.string.stage_in_call_muted))
        assertEquals("Future-proof", words(R.string.stage_in_call_future_proof))
    }
}
