package com.domovoi.app.ui.screens.routines

import com.domovoi.app.net.ApiClient
import com.domovoi.app.net.ApiException
import com.domovoi.app.net.decode
import com.domovoi.app.ui.components.Tone
import com.domovoi.app.ui.components.parseInstant
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.buildJsonObject
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.util.Locale

/*
 * Routines (1.6.0, web/static/routines.jsx; docs/API_REFERENCE.md §3.8b):
 * several things at once, from one phrase, a button or a schedule. The
 * app lists them, runs one now and shows its log; making, changing and
 * deleting stay on the dashboard, where the admin signs in. Reading is the
 * device tier (a paired phone), Run now a household action.
 */

/** A routine's `definition`: only its steps are counted here. */
@Serializable
internal data class RoutineDefinition(val actions: List<JsonElement> = emptyList())

/** One of GET /api/routines `routines` (only what the app shows). */
@Serializable
internal data class Routine(
    val id: Long = 0,
    val name: String = "",
    val enabled: Boolean = true,
    val definition: RoutineDefinition = RoutineDefinition(),
    val next_run_at: String? = null,
    val last_run_at: String? = null,
    // ok | partial | failed | skipped | missed
    val last_result: String? = null,
    val last_detail: String? = null,
    val schedule_text: List<String> = emptyList(),
    val condition_text: List<String> = emptyList(),
    /** The words that start it ("Goodnight", its phrases, "run Goodnight"). */
    val say: List<String> = emptyList(),
    /** Set when the bare name is already a command (it still works after "run"). */
    val name_note: String? = null,
)

@Serializable
internal data class RoutinesDoc(val routines: List<Routine> = emptyList())

/** A step of a run as the log keeps it. */
@Serializable
internal data class RoutineRunStep(
    val n: Int = 0,
    val label: String? = null,
    // ok | failed | skipped | not_run
    val status: String? = null,
    val detail: String? = null,
)

/** One run in GET /api/routines/{id} `runs` (the newest 20, newest first). */
@Serializable
internal data class RoutineRun(
    val id: Long = 0,
    // voice | typed | button | schedule
    val trigger: String? = null,
    val room_id: String? = null,
    val started_at: String? = null,
    val result: String? = null,
    val detail: String? = null,
    val steps: List<RoutineRunStep> = emptyList(),
)

@Serializable
internal data class RoutineDetail(val runs: List<RoutineRun> = emptyList())

/** POST /api/routines/{id}/run's answer. */
@Serializable
internal data class RoutineRunResult(
    val result: String? = null,
    val detail: String? = null,
    /** Words it had for no room. */
    val said: String? = null,
)

/** A result's tone and words (web ROUTINES_RESULT); one this app doesn't
 *  know reads as skipped, as on the web. */
internal fun routineResult(result: String?): Pair<Tone, String> = when (result) {
    "ok" -> Tone.Ok to "worked"
    "partial" -> Tone.Warn to "partly worked"
    "failed" -> Tone.Err to "didn't work"
    "missed" -> Tone.Idle to "missed"
    else -> Tone.Idle to "skipped"
}

/** How a run started (web ROUTINES_TRIGGER). */
internal fun routineTrigger(trigger: String?): String = when (trigger) {
    "voice" -> "by voice"
    "typed" -> "from chat"
    "button" -> "with Run now"
    "schedule" -> "on schedule"
    else -> trigger.orEmpty()
}

/** "Mon, Dec 7, 9:30 PM": a run's or the next run's time, the phone's way. */
internal fun routineWhen(iso: String?, zone: ZoneId = ZoneId.systemDefault(), locale: Locale = Locale.getDefault()): String {
    val at = parseInstant(iso) ?: return iso.orEmpty()
    return DateTimeFormatter.ofPattern("EEE, MMM d, h:mm a", locale).format(at.atZone(zone))
}

/** "say “Goodnight”, “bedtime”". */
internal fun routineSayLine(r: Routine): String? =
    r.say.filter { it.isNotBlank() }.takeIf { it.isNotEmpty() }?.joinToString(", ", prefix = "say ") { "“$it”" }

/** Its schedules and, while on, the next time. */
internal fun routineScheduleLine(r: Routine, whenOf: (String?) -> String = { routineWhen(it) }): String {
    val base = if (r.schedule_text.isNotEmpty()) r.schedule_text.joinToString(" · ") else "No schedule: it runs when someone starts it."
    return if (r.enabled && r.next_run_at != null) "$base Next: ${whenOf(r.next_run_at)}." else base
}

/** "Only if after 8 PM and music is playing in the kitchen."; null with none. */
internal fun routineConditionLine(r: Routine): String? =
    r.condition_text.takeIf { it.isNotEmpty() }?.joinToString(" and ", prefix = "Only if ", postfix = ".")

/** "3 steps." */
internal fun routineStepsLine(r: Routine): String {
    val n = r.definition.actions.size
    return "$n step${if (n == 1) "" else "s"}."
}

/** What a Run now toasts (the web's words): "Goodnight: worked — detail
 *  (it said: “Sleep well.”)". */
internal fun routineRunToast(name: String, out: RoutineRunResult): String {
    val (_, label) = routineResult(out.result)
    return "$name: $label" +
        (out.detail?.takeIf { it.isNotBlank() }?.let { " — $it" } ?: "") +
        (out.said?.takeIf { it.isNotBlank() }?.let { " (it said: “$it”)" } ?: "")
}

/** A run's steps that didn't work, as the log says them: "Step 2 (Stop the
 *  music): the kitchen is offline". */
internal fun routineStepLines(run: RoutineRun): List<String> =
    run.steps.filter { it.status != "ok" }.map { s -> "Step ${s.n} (${s.label.orEmpty()}): ${s.detail.orEmpty()}" }

/** A read refused because this phone isn't the household's (401/403). */
internal fun routinesRefused(e: Throwable?): Boolean = e is ApiException && (e.status == 401 || e.status == 403)

/** The words when there are none (the web's empty page). */
internal const val ROUTINES_EMPTY_TITLE = "no routines yet"
internal const val ROUTINES_EMPTY_SUB =
    "A routine does several things at once. For example, “Goodnight” could stop the music everywhere, " +
        "stop phones listening along and say “Sleep well.” in the room you’re in. You start one by saying its " +
        "name to any room, with its Run now button here, or at times you pick."

/** Where making and changing them is. */
internal const val ROUTINES_EDIT_ON_DASHBOARD = "Routines are made and changed on the dashboard, by an admin."

/** The dashboard's routines page. */
internal const val ROUTINES_DASHBOARD_HASH = "#routines"

internal object RoutinesApi {
    suspend fun list(api: ApiClient): RoutinesDoc = api.get("/api/routines").decode()

    suspend fun detail(api: ApiClient, id: Long): RoutineDetail = api.get("/api/routines/$id").decode()

    suspend fun run(api: ApiClient, id: Long): RoutineRunResult =
        api.post("/api/routines/$id/run", buildJsonObject { }).decode()
}
