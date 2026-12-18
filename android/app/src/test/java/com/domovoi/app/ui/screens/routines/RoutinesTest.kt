package com.domovoi.app.ui.screens.routines

import com.domovoi.app.net.ApiException
import com.domovoi.app.net.DomovoiJson
import com.domovoi.app.ui.components.Tone
import com.domovoi.app.ui.screens.manual.TOPIC_ICONS
import com.domovoi.app.ui.shell.DefaultNav
import com.domovoi.app.ui.shell.NavKeys
import com.domovoi.app.ui.shell.PhoneBar
import com.domovoi.app.ui.shell.Route
import com.domovoi.app.ui.shell.SharedScreenHidden
import com.domovoi.app.ui.shell.WorkspaceRoutes
import com.domovoi.app.ui.shell.localTabs
import com.domovoi.app.ui.shell.routeForNavKey
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.time.ZoneId
import java.util.Locale

/**
 * Routines and Recipes in the app (1.6.0, web routines.jsx and recipes.jsx):
 * where they sit in the navigation, and the routines screen's words held to
 * the web's.
 */
class RoutinesTest {
    private val doc = DomovoiJson.decodeFromString(
        RoutinesDoc.serializer(),
        """{"routines":[{"id":4,"name":"Goodnight","enabled":true,
            "definition":{"phrases":["bedtime"],"room":null,"schedules":[{"time":"22:30","repeat":"daily"}],
              "conditions":[],"actions":[{"type":"stop_music","room":"all","args":{}},{"type":"announce","room":"here","args":{"text":"Sleep well."}}]},
            "next_run_at":"2026-12-07T22:30:00Z","last_run_at":"2026-12-06T22:30:00Z","last_result":"partial",
            "last_detail":"1 step didn't work.","created_at":"2026-12-01T10:00:00Z","updated_at":"2026-12-01T10:00:00Z",
            "schedule_text":["Every day at 10:30 PM"],"condition_text":["it's between 8 PM and 2 AM","music is playing in the kitchen"],
            "say":["Goodnight","bedtime","run Goodnight"],"name_note":null}],
          "actions":[],"conditions":[],"example":{},"timezone_note":""}""",
    )
    private val r = doc.routines.single()
    private val utc = ZoneId.of("UTC")

    @Test fun theNavigationHasRoutinesAndRecipesInTools() {
        assertEquals("routines", NavKeys[Route.Routines])
        assertEquals("recipes", NavKeys[Route.Recipes])
        assertEquals(Route.Routines, routeForNavKey("routines"))
        assertEquals(Route.Recipes, routeForNavKey("recipes"))
        assertEquals("tools", DefaultNav.groupOf[Route.Routines])
        assertEquals("tools", DefaultNav.groupOf[Route.Recipes])
        // The web's Tools order: … lists, routines, recipes, files.
        val tools = WorkspaceRoutes.filter { DefaultNav.groupOf[it] == "tools" }
        assertEquals(tools.indexOf(Route.Routines) + 1, tools.indexOf(Route.Recipes))
        assertEquals(tools.indexOf(Route.Recipes) + 1, tools.indexOf(Route.Files))
        assertTrue(Route.Routines in PhoneBar.Choices)
        // Household things: on a shared screen too, never in the local shell.
        assertFalse(Route.Routines in SharedScreenHidden)
        assertFalse(Route.Recipes in SharedScreenHidden)
        assertFalse(Route.Routines in localTabs(assistant = true, shared = false, savedBooks = true, awayChat = true))
        assertEquals("Routines", Route.Routines.label)
        assertEquals("Recipes", Route.Recipes.label)
    }

    @Test fun theManualHasIconsForRoutinesAndCooking() {
        assertTrue("routines" in TOPIC_ICONS)
        assertTrue("cooking" in TOPIC_ICONS)
    }

    @Test fun aRoutineSaysWhatStartsItAndWhen() {
        assertEquals("say “Goodnight”, “bedtime”, “run Goodnight”", routineSayLine(r))
        assertEquals("Every day at 10:30 PM Next: Mon, Dec 7, 10:30 PM.", routineScheduleLine(r) { routineWhen(it, utc, Locale.US) })
        assertEquals("No schedule: it runs when someone starts it.", routineScheduleLine(r.copy(schedule_text = emptyList(), next_run_at = null)))
        // Off: no next time.
        assertEquals("Every day at 10:30 PM", routineScheduleLine(r.copy(enabled = false)))
        assertEquals("Only if it's between 8 PM and 2 AM and music is playing in the kitchen.", routineConditionLine(r))
        assertNull(routineConditionLine(r.copy(condition_text = emptyList())))
        assertEquals("2 steps.", routineStepsLine(r))
        assertEquals("1 step.", routineStepsLine(r.copy(definition = RoutineDefinition(r.definition.actions.take(1)))))
        assertNull(routineSayLine(r.copy(say = emptyList())))
    }

    @Test fun resultsAndTriggersHaveTheWebsWords() {
        assertEquals(Tone.Ok to "worked", routineResult("ok"))
        assertEquals(Tone.Warn to "partly worked", routineResult("partial"))
        assertEquals(Tone.Err to "didn't work", routineResult("failed"))
        assertEquals(Tone.Idle to "skipped", routineResult("skipped"))
        assertEquals(Tone.Idle to "missed", routineResult("missed"))
        assertEquals(Tone.Idle to "skipped", routineResult("something_new"))
        assertEquals("by voice", routineTrigger("voice"))
        assertEquals("from chat", routineTrigger("typed"))
        assertEquals("with Run now", routineTrigger("button"))
        assertEquals("on schedule", routineTrigger("schedule"))
    }

    @Test fun runNowToastsWhatHappened() {
        assertEquals("Goodnight: worked", routineRunToast("Goodnight", RoutineRunResult("ok")))
        assertEquals(
            "Goodnight: partly worked — 1 step didn't work. (it said: “Sleep well.”)",
            routineRunToast("Goodnight", RoutineRunResult("partial", "1 step didn't work.", "Sleep well.")),
        )
        assertEquals("Goodnight: skipped — It's not between 8 PM and 2 AM.", routineRunToast("Goodnight", RoutineRunResult("skipped", "It's not between 8 PM and 2 AM.")))
    }

    @Test fun theLogListsTheStepsThatDidntWork() {
        val d = DomovoiJson.decodeFromString(
            RoutineDetail.serializer(),
            """{"id":4,"name":"Goodnight","runs":[{"id":9,"trigger":"schedule","room_id":null,"scheduled_for":"2026-12-06T22:30:00Z",
                "started_at":"2026-12-06T22:30:01Z","finished_at":"2026-12-06T22:30:03Z","result":"partial","detail":null,
                "steps":[{"n":1,"type":"stop_music","label":"Stop the music","room":"all","status":"ok","detail":""},
                         {"n":2,"type":"announce","label":"Say something","room":null,"status":"failed","detail":"there's no room to say it in"}]}]}""",
        )
        val run = d.runs.single()
        assertEquals(listOf("Step 2 (Say something): there's no room to say it in"), routineStepLines(run))
        assertEquals("Sun, Dec 6, 10:30 PM", routineWhen(run.started_at, utc, Locale.US))
    }

    @Test fun anUnpairedPhoneIsToldWhy() {
        assertTrue(routinesRefused(ApiException(401, "x")))
        assertTrue(routinesRefused(ApiException(403, "x")))
        assertFalse(routinesRefused(ApiException(500, "x")))
        assertFalse(routinesRefused(RuntimeException()))
    }
}
