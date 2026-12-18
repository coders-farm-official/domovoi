package com.domovoi.app.ui.screens.home

import com.domovoi.app.net.CAP_STATIONS
import com.domovoi.app.net.Capabilities
import com.domovoi.app.testing.ourCaps
import com.domovoi.app.ui.components.Tone
import com.domovoi.app.ui.shell.DefaultNav
import com.domovoi.app.ui.shell.Route
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import kotlinx.serialization.json.putJsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.time.Instant
import java.time.ZoneId

/**
 * Home's rules held to web/static/home.jsx: the problem rows and who sees
 * them, the shared-screen masking, the countdown maths, the "done" memory,
 * the rooms' order and the two-tap stop.
 */
class HomeModelsTest {

    private val zone: ZoneId = ZoneId.of("America/Chicago")

    /** Epoch ms of an ISO instant. */
    private fun ms(iso: String): Long = Instant.parse(iso).toEpochMilli()

    private fun room(
        id: String,
        status: String = "online",
        state: String? = null,
        title: String? = "Song",
        label: String? = null,
    ) = HomeRoom(
        room_id = id,
        status = status,
        now_playing = state?.let { HomeNowPlaying(state = it, song = HomeSong(title = title, duration_sec = 200.0), elapsed_sec = 10.0) },
        room_label = label,
    )

    private val ok = HomeHealth(status = "ok", db_reachable = true, domovoi_reachable = true, stt = "ok")

    // ─── needs attention: the rules ──────────────────────────────────────

    @Test fun healthyHouseHasNothingToSay() {
        assertEquals(emptyList<AttentionRow>(), attentionRows(ok, listOf(room("kitchen")), HomePlugins(), HomeAcquisitions()))
        // Nothing read yet is not a problem either.
        assertEquals(emptyList<AttentionRow>(), attentionRows(null, null, null, null))
    }

    @Test fun databaseOrCoreDownIsTheOnlyStory() {
        val rows = attentionRows(
            HomeHealth(db_reachable = false, domovoi_reachable = false, stt = "unavailable"),
            listOf(room("kitchen", status = "offline")),
            HomePlugins(listOf(HomePlugin(slug = "radio", status = "load_error"))),
            null,
        )
        assertEquals(listOf("db", "core"), rows.map { it.key })
        assertTrue(rows.all { it.tone == Tone.Err })
        assertEquals(HEALTH_TARGET, rows[0].target)
        assertEquals(HEALTH_TARGET, rows[1].target)
        assertEquals("the Domovoi server isn't answering · rooms show the last known state", rows[1].text)
    }

    @Test fun speechRecognitionOffIsAnErrorAndItsFallbackAWarning() {
        val off = attentionRows(ok.copy(stt = "unavailable"), emptyList(), null, null).single()
        assertEquals(Tone.Err, off.tone)
        assertEquals("speech recognition is off · the rooms can't understand anyone", off.text)
        val fb = attentionRows(ok.copy(stt = "fallback"), emptyList(), null, null).single()
        assertEquals(Tone.Warn, fb.tone)
        // "stub", "not_loaded" and an older server's null say nothing.
        listOf("stub", "not_loaded", null).forEach {
            assertTrue(attentionRows(ok.copy(stt = it), emptyList(), null, null).isEmpty())
        }
    }

    @Test fun offlineRoomsCollapseByKind() {
        val one = attentionRows(
            ok, listOf(room("kitchen"), HomeRoom("garage", status = "offline", last_connected_at = "2026-09-28T10:00:00Z")),
            null, null,
        ).single()
        assertEquals("garage is offline · it can't hear anyone right now", one.text)
        assertEquals("2026-09-28T10:00:00Z", one.at)
        val many = attentionRows(ok, listOf(room("a", "offline"), room("b", "offline"), room("c", "offline")), null, null).single()
        assertEquals("3 rooms offline", many.text)
        assertNull(many.at)
        val waiting = attentionRows(ok, listOf(room("den", "waiting"), room("attic", "waiting")), null, null).single()
        assertEquals("2 rooms were set up but haven't connected yet", waiting.text)
    }

    @Test fun deadKioskIsNamedOnlyForAnOnlineVideoSatellite() {
        val dead = HomeRoom("hall", status = "online", sat_type = "video", display = HomeDisplay(kiosk_alive = false))
        assertEquals(
            "the hall screen stopped showing anything",
            attentionRows(ok, listOf(dead), null, null).single().text,
        )
        val voice = dead.copy(sat_type = "voice")
        val unknown = dead.copy(display = HomeDisplay(kiosk_alive = null))
        assertTrue(attentionRows(ok, listOf(voice, unknown), null, null).isEmpty())
    }

    @Test fun pluginProblemsFromTheServersView() {
        fun rows(vararg p: HomePlugin) = attentionRows(ok, emptyList(), HomePlugins(p.toList()), null)
        val failed = rows(HomePlugin("radio", "Radio", status = "load_error")).single()
        assertEquals("the Radio plugin failed to load", failed.text)
        assertEquals(Tone.Err, failed.tone)
        // The plugin list lives on the dashboard, not in the app.
        assertEquals(HEALTH_TARGET, failed.target)
        assertEquals(
            "the sleep plugin is degraded",
            rows(HomePlugin("sleep", status = "degraded")).single().text,
        )
        // A page-route error or a web load error breaks an ENABLED plugin only.
        val pageErr = HomePlugin("x", status = "active", page_errors = JsonArray(listOf(JsonPrimitive("route clash"))))
        assertEquals(Tone.Err, rows(pageErr).single().tone)
        assertTrue(rows(pageErr.copy(enabled = false)).isEmpty())
        assertTrue(rows(HomePlugin("y", status = "active", page_errors = JsonArray(emptyList()))).isEmpty())
        assertEquals(1, rows(HomePlugin("z", status = "active", web_load_error = JsonPrimitive("boom"))).size)
        assertTrue(rows(HomePlugin("z", status = "active", web_load_error = JsonPrimitive(""))).isEmpty())
        // Uninstalled rows are history, not problems.
        assertTrue(rows(HomePlugin("gone", status = "uninstalled")).isEmpty())
        val two = rows(HomePlugin("a", status = "degraded"), HomePlugin("b", status = "load_error")).single()
        assertEquals("2 plugins have problems", two.text)
        assertEquals(Tone.Err, two.tone)
        assertEquals(Tone.Warn, rows(HomePlugin("a", status = "degraded"), HomePlugin("b", status = "degraded")).single().tone)
    }

    @Test fun stuckMediaRequestsCountOnlyWhenNoProviderCanFillThem() {
        val acq = HomeAcquisitions(
            acquisitions = listOf(
                HomeAcquisition(1, kind = "query", status = "pending"),
                HomeAcquisition(2, kind = "url", status = "pending"),
                HomeAcquisition(3, kind = "query", status = "failed"),
            ),
            can_fulfill_query = false, can_fulfill_url = true, core_reachable = true,
        )
        val row = attentionRows(ok, emptyList(), null, acq).single()
        assertEquals("a media request is waiting · no provider plugin can fill it", row.text)
        assertEquals(HEALTH_TARGET, row.target)
        assertEquals(
            "2 media requests are waiting · no provider plugin can fill them",
            attentionRows(ok, emptyList(), null, acq.copy(can_fulfill_url = false)).single().text,
        )
        // An unreachable core can't say who fills what: no row.
        assertTrue(attentionRows(ok, emptyList(), null, acq.copy(core_reachable = false)).isEmpty())
    }

    @Test fun errorsRankAboveWarningsKeepingFoundOrder() {
        val rows = attentionRows(
            ok.copy(stt = "fallback"),
            listOf(room("garage", "offline")),
            HomePlugins(listOf(HomePlugin("radio", status = "load_error"))),
            null,
        )
        assertEquals(listOf("plugins", "stt", "offline"), rows.map { it.key })
    }

    // ─── needs attention: who sees them ──────────────────────────────────

    private val twoRows = attentionRows(ok, listOf(room("a", "offline")), HomePlugins(listOf(HomePlugin("r", status = "load_error"))), null)

    @Test fun visibilityModesForAHouseholdMember() {
        assertEquals(AttentionView.Rows(twoRows), attentionView(twoRows, "everyone", shared = false, settingKnown = true))
        // A server older than the setting behaves as "everyone".
        assertEquals(AttentionView.Rows(twoRows), attentionView(twoRows, null, shared = false, settingKnown = true))
        assertEquals(AttentionView.Summary(2), attentionView(twoRows, "summary", shared = false, settingKnown = true))
        assertEquals(AttentionView.None, attentionView(twoRows, "admins", shared = false, settingKnown = true))
        // Nothing to say: a summary house shows no line at all.
        assertEquals(AttentionView.None, attentionView(emptyList(), "summary", shared = false, settingKnown = true))
    }

    @Test fun nothingShowsUntilTheSettingHasAnswered() {
        // An "admins only" house must never flash its rows while /api/config loads.
        assertEquals(AttentionView.None, attentionView(twoRows, null, shared = false, settingKnown = false))
    }

    @Test fun aSharedScreenShowsTheNeutralLineAtMost() {
        assertEquals(AttentionView.Summary(2), attentionView(twoRows, "everyone", shared = true, settingKnown = true))
        assertEquals(AttentionView.Summary(2), attentionView(twoRows, "summary", shared = true, settingKnown = true))
        assertEquals(AttentionView.None, attentionView(twoRows, "admins", shared = true, settingKnown = true))
        assertEquals(AttentionView.None, attentionView(emptyList(), "everyone", shared = true, settingKnown = true))
    }

    // ─── Friend Houses' unread row ────────────────────────────────────────

    @Test fun theFriendHousesRowIsACountThatOpensTheMessages() {
        val one = fhUnreadRow(1)!!
        assertEquals("1 unread Friend Houses message", one.text)
        assertEquals("3 unread Friend Houses messages", fhUnreadRow(3)!!.text)
        assertEquals(HomeTarget.Screen(Route.FriendHouses), one.target)
        assertEquals(Tone.Brand, one.tone)
        assertEquals("fh-unread", one.key)
        assertNull(one.at)
        // None at 0, and none when unknown (not read, an older server
        // without the count, or Friend Houses hidden here).
        assertNull(fhUnreadRow(0))
        assertNull(fhUnreadRow(-2))
        assertNull(fhUnreadRow(null))
    }

    @Test fun theRowJoinsWhateverTheProblemsShow() {
        val row = fhUnreadRow(2)!!
        assertEquals(AttentionView.Rows(twoRows + row), withRow(AttentionView.Rows(twoRows), row))
        assertEquals(AttentionView.Summary(2, extra = listOf(row)), withRow(AttentionView.Summary(2), row))
        // On its own where no problem shows, an "admins only" house and a
        // setting not read yet included: it is the household's own inbox.
        assertEquals(AttentionView.Rows(listOf(row)), withRow(AttentionView.None, row))
        assertEquals(
            AttentionView.Rows(listOf(row)),
            withRow(attentionView(twoRows, "admins", shared = false, settingKnown = true), row),
        )
        assertEquals(AttentionView.Rows(listOf(row)), withRow(attentionView(twoRows, null, shared = false, settingKnown = false), row))
        // No row: nothing changes.
        assertEquals(AttentionView.Summary(2), withRow(AttentionView.Summary(2), null))
        assertEquals(AttentionView.None, withRow(AttentionView.None, fhUnreadRow(0)))
        assertTrue(attentionShown(withRow(AttentionView.None, row)))
    }

    // ─── shared-screen masking ───────────────────────────────────────────

    @Test fun reminderWordsBecomeTheRoomOnASharedScreen() {
        val r = HomeTimer(1, "2026-09-28T12:10:00Z", "2026-09-28T12:00:00Z", label = "call mom", message = "call mom", room_id = "office", is_reminder = true)
        assertEquals("call mom", timerTitle(r, shared = false))
        assertEquals("reminder · office", timerTitle(r, shared = true))
        assertEquals("reminder · no room", timerTitle(r.copy(room_id = null), shared = true))
        // A roomless reminder read without the household token has no words at all.
        assertEquals("reminder", timerTitle(r.copy(message = null, label = null), shared = false))
        assertEquals("reminder", timerNoun(r, shared = false))
        // A timer's own label is low-risk and always shows.
        val pasta = HomeTimer(2, "2026-09-28T12:10:00Z", "2026-09-28T12:00:00Z", label = "pasta", room_id = "kitchen")
        assertEquals("pasta", timerTitle(pasta, shared = true))
        assertEquals("pasta timer", timerNoun(pasta, shared = true))
    }

    @Test fun unlabelledTimersAreNamedByTheirLength() {
        fun t(created: String, expires: String) = HomeTimer(3, expires, created)
        assertEquals("45s timer", timerTitle(t("2026-09-28T12:00:00Z", "2026-09-28T12:00:45Z"), false))
        assertEquals("10 min timer", timerTitle(t("2026-09-28T12:00:00Z", "2026-09-28T12:10:00Z"), false))
        assertEquals("timer", timerTitle(t("2026-09-28T12:00:00Z", "2026-09-28T12:00:00Z"), false))
        assertEquals("timer", timerTitle(HomeTimer(4), false))
        assertEquals("10 min timer", timerNoun(t("2026-09-28T12:00:00Z", "2026-09-28T12:10:00Z"), false))
    }

    @Test fun calendarShowsBusyAndNoPlaceOnASharedScreen() {
        val now = ms("2026-09-28T14:00:00Z")          // 9:00am in Chicago
        val events = listOf(
            HomeEvent(1, "Dentist", "2026-09-28T15:00:00Z", "2026-09-28T16:00:00Z", location = "Main St"),
        )
        val own = todayDays(events, now, zone, shared = false).single().rows.single()
        assertEquals("Dentist", own.title)
        assertEquals("Main St", own.location)
        val masked = todayDays(events, now, zone, shared = true).single().rows.single()
        assertEquals("busy", masked.title)
        assertNull(masked.location)
    }

    // ─── today ───────────────────────────────────────────────────────────

    @Test fun todayTomorrowAndTheRestOfTheWeekFromLocalMidnight() {
        val now = ms("2026-09-28T19:00:00Z")          // 2:00pm Monday in Chicago
        val events = listOf(
            HomeEvent(1, "Standup", "2026-09-28T14:00:00Z", "2026-09-28T14:15:00Z"),   // over already
            HomeEvent(2, "Workshop", "2026-09-28T18:00:00Z", "2026-09-28T20:00:00Z"),  // running
            HomeEvent(3, "Dinner", "2026-09-29T00:00:00Z"),                            // 7pm today, no end
            HomeEvent(4, "Gym", "2026-09-29T12:00:00Z", "2026-09-29T13:00:00Z"),       // tomorrow
            HomeEvent(5, "Trip", "2026-10-01T12:00:00Z"),                               // later this week
            HomeEvent(6, "Far", "2026-10-09T12:00:00Z"),                                // past the week
        )
        val days = todayDays(events, now, zone, shared = false)
        assertEquals(listOf("today", "tomorrow", "thu 1 oct"), days.map { it.label })
        assertEquals(listOf(2L, 3L), days[0].rows.map { it.event.id })
        assertTrue(days[0].rows[0].running)
        assertFalse(days[0].rows[1].running)
        assertNull(days[0].rows[1].endMs)
        assertEquals(listOf(4L), days[1].rows.map { it.event.id })
        assertEquals(listOf(5L), days[2].rows.map { it.event.id })
    }

    @Test fun aPhonesThreeRowsNeverLeaveABareDayLabel() {
        val now = ms("2026-09-28T19:00:00Z")          // 2:00pm Monday in Chicago
        val events = listOf(
            HomeEvent(1, "A", "2026-09-28T20:00:00Z"),
            HomeEvent(2, "B", "2026-09-28T21:00:00Z"),
            HomeEvent(3, "C", "2026-09-28T22:00:00Z"),
            HomeEvent(4, "Gym", "2026-09-29T15:00:00Z"),  // tomorrow: the fourth row
        )
        // Cut to a phone's three, "tomorrow" has nothing left to head.
        val phone = todayDays(events, now, zone, shared = false, limit = HOME_PHONE_ROWS)
        assertEquals(listOf("today"), phone.map { it.label })
        assertEquals(listOf(1L, 2L, 3L), phone.single().rows.map { it.event.id })
        // A wider screen keeps both days.
        assertEquals(listOf("today", "tomorrow"), todayDays(events, now, zone, shared = false).map { it.label })
    }

    @Test fun atMostFiveOnAWideScreen() {
        val now = ms("2026-09-28T19:00:00Z")
        val events = listOf(
            "2026-09-28T20:00:00Z", "2026-09-28T21:00:00Z", "2026-09-28T22:00:00Z", "2026-09-28T23:00:00Z",
            "2026-09-29T12:00:00Z", "2026-09-29T13:00:00Z", "2026-09-29T14:00:00Z", "2026-09-29T15:00:00Z",
        ).mapIndexed { i, at -> HomeEvent(i + 1L, "E$i", at) }
        assertEquals(HOME_NEXT_ROWS, todayDays(events, now, zone, shared = false).sumOf { it.rows.size })
    }

    @Test fun anEmptyWeekIsSaidPlainly() {
        val now = ms("2026-09-28T19:00:00Z")
        val done = HomeEvent(1, "Standup", "2026-09-28T14:00:00Z", "2026-09-28T14:15:00Z")
        val far = HomeEvent(2, "Far", "2026-10-09T12:00:00Z")
        assertTrue(todayDays(listOf(done, far), now, zone, false).isEmpty())
        assertEquals("nothing on the calendar this week", HOME_CAL_EMPTY)
    }

    @Test fun importedEventsCarryTheirCalendarsDotAndHouseholdOnesNone() {
        val now = ms("2026-09-28T14:00:00Z")
        val events = listOf(
            HomeEvent(1, "Dentist", "2026-09-28T15:00:00Z", calendar_name = "Work", calendar_color = "#33b679", calendar_kind = "phone"),
            HomeEvent(2, "Dinner", "2026-09-28T23:00:00Z"),
        )
        val rows = todayDays(events, now, zone, shared = true).single().rows
        assertEquals(0xFF33B679L, rows[0].dot)
        assertNull(rows[1].dot)
        // A shared screen still says "busy" for every calendar, and names none.
        assertEquals(listOf("busy", "busy"), rows.map { it.title })
        assertEquals(listOf<String?>(null, null), rows.map { it.calendar })
        // Elsewhere the source is said in words, not by the dot's colour alone.
        val own = todayDays(events, now, zone, shared = false).single().rows
        assertEquals(listOf("Work", null), own.map { it.calendar })
    }

    /** The server's real shape: midnight in the household's offset. */
    @Test fun anAllDayEventInTheHouseholdsOffsetSitsOnItsWrittenDate() {
        val now = ms("2026-09-28T00:00:00Z")           // 7pm Sunday in Chicago
        val e = HomeEvent(1, "Holiday", "2026-09-28T00:00:00-04:00", "2026-09-29T00:00:00-04:00", all_day = true)
        val row = todayDays(listOf(e), now, zone, shared = false).single().rows.single()
        assertEquals(ms("2026-09-28T05:00:00Z"), row.startMs)  // Monday's local midnight in Chicago
    }

    @Test fun anAllDayEventSitsOnItsWrittenDateInAnyZone() {
        // 7pm Sunday in Chicago, which is already Monday in UTC.
        val now = ms("2026-09-28T00:00:00Z")
        val e = HomeEvent(1, "Holiday", "2026-09-28T00:00:00Z", "2026-09-29T00:00:00Z", all_day = true)
        val days = todayDays(listOf(e), now, zone, shared = false)
        assertEquals(listOf("tomorrow"), days.map { it.label })
        val row = days.single().rows.single()
        assertTrue(row.allDay)
        assertFalse(row.running)
        assertEquals(ms("2026-09-28T05:00:00Z"), row.startMs)  // Monday's local midnight
    }

    @Test fun calendarReadStartsAtLocalMidnightForAWeek() {
        val day = dayStartMs(ms("2026-09-28T19:00:00Z"), zone)
        assertEquals(ms("2026-09-28T05:00:00Z"), day)
        assertEquals(
            "/api/calendar/events?start=2026-09-28T05%3A00%3A00Z&end=2026-10-05T05%3A00%3A00Z&limit=50",
            calendarPath(day, zone),
        )
    }

    @Test fun headerDateAndClock() {
        assertEquals("mon 28 sep", homeDate(ms("2026-09-28T19:00:00Z"), zone))
        assertEquals("2:05pm", homeClock(ms("2026-09-28T19:05:00Z"), zone))
    }

    // ─── countdown maths ─────────────────────────────────────────────────

    @Test fun secondsLeftRoundsAndNeverGoesNegative() {
        val t = HomeTimer(1, expires_at = "2026-09-28T12:10:00Z", created_at = "2026-09-28T12:00:00Z")
        assertEquals(600, secondsLeft(t, ms("2026-09-28T12:00:00Z")))
        assertEquals(1, secondsLeft(t, ms("2026-09-28T12:09:59Z") + 400))   // 0.6 s rounds up
        assertEquals(0, secondsLeft(t, ms("2026-09-28T12:09:59Z") + 600))   // 0.4 s rounds down
        assertEquals(0, secondsLeft(t, ms("2026-09-28T12:11:00Z")))
        assertEquals(0, secondsLeft(HomeTimer(2), 0))
    }

    @Test fun remainingTimeFormats() {
        assertEquals("0s", fmtLeft(0))
        assertEquals("45s", fmtLeft(45))
        assertEquals("1m 05s", fmtLeft(65))
        assertEquals("12m 04s", fmtLeft(724))
        assertEquals("1h 0m", fmtLeft(3600))
        assertEquals("23h 59m", fmtLeft(86_399))
        assertEquals("1d 0h", fmtLeft(86_400))
        assertEquals("2d 3h", fmtLeft(2 * 86_400 + 3 * 3600 + 59))
        assertEquals("0s", fmtLeft(-5))
    }

    @Test fun elapsedBarClampsToTheTimersSpan() {
        val t = HomeTimer(1, expires_at = "2026-09-28T12:10:00Z", created_at = "2026-09-28T12:00:00Z")
        assertEquals(0f, elapsedFraction(t, ms("2026-09-28T11:59:00Z")), 0f)
        assertEquals(0.5f, elapsedFraction(t, ms("2026-09-28T12:05:00Z")), 0.0001f)
        assertEquals(1f, elapsedFraction(t, ms("2026-09-28T12:20:00Z")), 0f)
        assertEquals(0f, elapsedFraction(t.copy(created_at = null), ms("2026-09-28T12:05:00Z")), 0f)
    }

    @Test fun countdownFollowsTheServersClock() {
        // The phone's clock is 90 s fast: the offset corrects it.
        val received = ms("2026-09-28T12:01:30Z")
        val offset = serverOffsetMs("2026-09-28T12:00:00+00:00", received)
        assertEquals(-90_000L, offset)
        val t = HomeTimer(1, expires_at = "2026-09-28T12:10:00Z", created_at = "2026-09-28T12:00:00Z")
        assertEquals(600, secondsLeft(t, received + offset))
        assertEquals(0L, serverOffsetMs(null, received))
    }

    @Test fun eachRoomChipsItsSoonestTimer() {
        val now = ms("2026-09-28T12:00:00Z")
        val left = timerLeftByRoom(
            listOf(
                HomeTimer(1, "2026-09-28T12:01:00Z", room_id = "kitchen"),
                HomeTimer(2, "2026-09-28T12:05:00Z", room_id = "kitchen"),
                HomeTimer(3, "2026-09-28T12:02:00Z", room_id = null),
            ),
            now,
        )
        assertEquals(mapOf("kitchen" to 60L), left)
    }

    // ─── done · kitchen ──────────────────────────────────────────────────

    @Test fun aTimerThatVanishesAtItsTimeFiredAndLingersAMinute() {
        val book = TimerBook()
        val t0 = ms("2026-09-28T12:00:00Z")
        val pasta = HomeTimer(1, "2026-09-28T12:00:10Z", "2026-09-28T11:50:00Z", label = "pasta", room_id = "kitchen")
        val eggs = HomeTimer(2, "2026-09-28T12:30:00Z", "2026-09-28T11:50:00Z", label = "eggs", room_id = "kitchen")
        book.observe(listOf(pasta, eggs), t0)
        assertEquals(listOf(pasta, eggs), book.view(listOf(pasta, eggs), t0).active)

        // The server deleted pasta when it fired; eggs is still running.
        val fired = t0 + 10_500
        book.observe(listOf(eggs), fired)
        val v = book.view(listOf(eggs), fired)
        assertEquals(listOf(eggs), v.active)
        assertEquals(listOf(1L), v.done.map { it.timer.id })
        assertEquals(ms("2026-09-28T12:00:10Z"), v.done.single().doneAtMs)

        // Still there 59 s later, gone at 60 s.
        assertEquals(1, book.view(listOf(eggs), ms("2026-09-28T12:01:09Z")).done.size)
        assertTrue(book.view(listOf(eggs), ms("2026-09-28T12:01:10Z")).done.isEmpty())
    }

    @Test fun aTimerThatVanishesEarlyWasCancelledNotFired() {
        val book = TimerBook()
        val t0 = ms("2026-09-28T12:00:00Z")
        val later = HomeTimer(1, "2026-09-28T12:10:00Z", "2026-09-28T11:50:00Z")
        book.observe(listOf(later), t0)
        book.observe(emptyList(), t0 + 1000)
        assertTrue(book.view(emptyList(), t0 + 1000).done.isEmpty())
    }

    @Test fun oneThisPhoneCancelledNeverReadsDone() {
        val book = TimerBook()
        val t0 = ms("2026-09-28T12:00:00Z")
        val due = HomeTimer(1, "2026-09-28T12:00:01Z", "2026-09-28T11:50:00Z")
        book.observe(listOf(due), t0)
        book.cancelled += 1L
        // Past its time but still in the read (cancel in flight): not done.
        assertTrue(book.view(listOf(due), t0 + 5000).done.isEmpty())
        book.observe(emptyList(), t0 + 5000)
        assertTrue(book.view(emptyList(), t0 + 5000).done.isEmpty())
    }

    @Test fun doneLinesAreNewestFirst() {
        val book = TimerBook()
        val t0 = ms("2026-09-28T12:00:00Z")
        val a = HomeTimer(1, "2026-09-28T12:00:01Z", room_id = "a")
        val b = HomeTimer(2, "2026-09-28T12:00:02Z", room_id = "b")
        book.observe(listOf(a, b), t0)
        book.observe(emptyList(), t0 + 3000)
        assertEquals(listOf(2L, 1L), book.view(emptyList(), t0 + 3000).done.map { it.timer.id })
    }

    // ─── rooms ───────────────────────────────────────────────────────────

    @Test fun roomsSortPlayingPausedQuietWaitingOffline() {
        val rooms = listOf(
            room("zeta", "offline"),
            room("den", "waiting"),
            room("office"),
            room("kitchen", state = "pause"),
            room("bedroom", state = "play"),
            room("attic", state = "play"),
            // A song on an OFFLINE room is last known, not playing.
            room("garage", "offline", state = "play"),
        )
        assertEquals(
            listOf("attic", "bedroom", "kitchen", "office", "den", "garage", "zeta"),
            sortRooms(rooms).map { it.room_id },
        )
    }

    @Test fun roomsGroupUnderTheirLabelsWithUngroupedLast() {
        val sorted = sortRooms(listOf(room("b", label = "Upstairs"), room("a"), room("c", label = "Downstairs")))
        val groups = groupRooms(sorted)
        assertEquals(listOf("Downstairs", "Upstairs", "ungrouped"), groups.map { it.label })
        assertEquals(listOf("a"), groups.last().rooms.map { it.room_id })
        // Nobody labelled anything: one headless group.
        assertEquals(listOf<String?>(null), groupRooms(sortRooms(listOf(room("a"), room("b")))).map { it.label })
    }

    @Test fun playingProgressAdvancesOnlyWhileLive() {
        val r = room("kitchen", state = "play")
        assertEquals(15.0, roomElapsedSec(r, stale = false, sinceReadSec = 5.0), 0.0)
        assertEquals(10.0, roomElapsedSec(r, stale = true, sinceReadSec = 5.0), 0.0)
        assertEquals(10.0, roomElapsedSec(room("kitchen", state = "pause"), false, 5.0), 0.0)
        assertEquals(0.0, roomElapsedSec(room("kitchen", "offline", state = "play"), false, 5.0), 0.0)
        assertEquals(0.075f, roomProgress(r, 15.0), 0.0001f)
        assertEquals(1f, roomProgress(r, 999.0), 0f)
    }

    @Test fun aStoppedRoomIsQuietNotPlayingItsLastSong() {
        // The live box, 2026-10-11: basement and garage stopped, each with
        // the last song still loaded and named by the read.
        val stopped = room("basement", state = "stop", title = "Stare At The Sun")
        assertNull(roomSong(stopped))
        assertEquals(0.0, roomElapsedSec(stopped, stale = false, sinceReadSec = 30.0), 0.0)
        assertEquals(2, roomRank(stopped))                       // with the quiet rooms
        assertEquals("Song", roomSong(room("kitchen", state = "play"))?.title)
        assertEquals("Song", roomSong(room("kitchen", state = "pause"))?.title)
        assertNull(roomSong(room("kitchen", "offline", state = "play")))
        // ...and the status line counts only the room that plays.
        val line = statusLine(listOf(room("kitchen", state = "play"), stopped, room("garage", state = "stop")), false, emptyList())
        assertTrue(line.contains("1 playing"))
    }

    @Test fun theCountStopsAtTheSongsEnd() {
        // 10s in at the read, 200s long: a read 400s old is still 200s.
        val r = room("kitchen", state = "play")
        assertEquals(200.0, roomElapsedSec(r, stale = false, sinceReadSec = 400.0), 0.0)
        // No length to stop at: the count runs on.
        val live = r.copy(now_playing = r.now_playing!!.copy(song = HomeSong(title = "Night FM")))
        assertEquals(410.0, roomElapsedSec(live, stale = false, sinceReadSec = 400.0), 0.0)
    }

    @Test fun aWifiPushUpdatesOnlyRxAndTx() {
        val rooms = listOf(room("kitchen").copy(wifi = HomeWifi(40.0, 20.0)), room("den"))
        val merged = mergeWifi(rooms, mapOf("kitchen" to HomeWifi(3.0, 1.0), "nowhere" to HomeWifi(1.0, 1.0)))
        assertEquals(HomeWifi(3.0, 1.0), merged[0].wifi)
        assertNull(merged[1].wifi)
        assertTrue(weakWifi(merged[0]))
        assertFalse(weakWifi(rooms[0]))
        assertEquals(rooms, mergeWifi(rooms, null))
    }

    @Test fun aRoomThatReportsASignalIsJudgedBySignalNotRate() {
        val idle = room("kitchen").copy(wifi = HomeWifi(rx_mbits = 1.0, tx_mbits = 72.0, signal_dbm = -52.0))
        assertFalse("an idle link reads the 1 Mbit/s beacon rate; the signal is good", weakWifi(idle))
        val far = room("den").copy(wifi = HomeWifi(rx_mbits = 65.0, tx_mbits = 72.0, signal_dbm = -78.0))
        assertTrue(weakWifi(far))
        val hotspot = room("attic").copy(wifi = HomeWifi(mode = "ap"))
        assertTrue(weakWifi(hotspot))
        val merged = mergeWifi(listOf(room("kitchen")), mapOf("kitchen" to HomeWifi(1.0, 72.0, -52.0, "managed")))
        assertEquals(HomeWifi(1.0, 72.0, -52.0, "managed"), merged[0].wifi)
    }

    @Test fun wifiPushDecodesPerRoomAndSkipsJunk() {
        val payload = buildJsonObject {
            putJsonObject("kitchen") { put("rx_mbits", 12.5); put("tx_mbits", 3.0); put("ssid", "ignored") }
            put("den", "not an object")
        }
        assertEquals(mapOf("kitchen" to HomeWifi(12.5, 3.0)), decodeWifiPush(payload))
        assertNull(decodeWifiPush(JsonPrimitive("nope")))
        assertNull(decodeWifiPush(null))
    }

    @Test fun songTitleFallsBackToTheFileName() {
        assertEquals("Creep", songTitle(HomeSong(title = "Creep", file = "a/b.mp3")))
        assertEquals("b.mp3", songTitle(HomeSong(file = "a/b.mp3")))
        assertEquals("unknown", songTitle(null))
    }

    // ─── status line ─────────────────────────────────────────────────────

    @Test fun statusLineCountsFromTheSections() {
        val rooms = listOf(room("a", state = "play"), room("b"), room("c", "offline"), room("d", "waiting"))
        val timers = listOf(HomeTimer(1), HomeTimer(2), HomeTimer(3, is_reminder = true))
        assertEquals(
            listOf("2 online", "1 offline", "1 waiting", "1 playing", "2 timers", "1 reminder"),
            statusLine(rooms, coreDown = false, active = timers),
        )
        // The core down: no online/offline counts (the server reads every
        // room as offline then) and nothing is "playing" (owner, 2026-12-02).
        assertEquals(listOf("last known", "4 rooms"), statusLine(rooms, true, emptyList()))
        assertEquals(listOf("no rooms yet", "1 timer"), statusLine(emptyList(), false, listOf(HomeTimer(1))))
        // Rooms not read yet: the timers still count on their own.
        assertEquals(listOf("1 reminder"), statusLine(null, false, listOf(HomeTimer(1, is_reminder = true))))
    }

    @Test fun aDownCoreSaysWhenTheRoomsWereLastHeardNotWhoIsOffline() {
        // Owner, 2026-12-02: "0 online · 4 offline" and "last seen 37d ago"
        // for rooms heard moments before the core stalled.
        val now = Instant.now()
        val twoMin = now.minusSeconds(120).toString()
        val rooms = listOf(
            HomeRoom("kitchen", status = "offline", last_connected_at = now.minusSeconds(37 * 86_400L).toString(),
                last_seen_at = twoMin),
            HomeRoom("den", status = "offline", last_connected_at = now.minusSeconds(37 * 86_400L).toString()),
        )
        assertEquals(listOf("last known", "2 rooms", "last seen 2m ago"), statusLine(rooms, true, emptyList()))
        // The newest of the three times wins: here, when this phone saw the den online.
        val seen = mapOf("den" to now.minusSeconds(60).toEpochMilli())
        assertEquals(
            listOf("last known", "2 rooms", "last seen 1m ago"),
            statusLine(rooms, true, emptyList(), lastSeen = { homeLastSeenIso(it, seen[it.room_id]) }),
        )
        // A kept read says when it was read, with no ages at all.
        assertEquals(
            listOf("last known as of 2:14pm", "2 rooms", "1 timer"),
            statusLine(rooms, false, listOf(HomeTimer(1)), heldAsOf = "2:14pm"),
        )
    }

    @Test fun lastSeenIsTheNewestOfTheServersTimesAndThisPhones() {
        val r = HomeRoom("kitchen", last_connected_at = "2026-10-26T10:00:00Z", last_seen_at = "2026-12-02T21:58:00+00:00")
        assertEquals("2026-12-02T21:58:00Z", homeLastSeenIso(r))
        // An older server sends no last_seen_at: the connect time is all there is.
        assertEquals("2026-10-26T10:00:00Z", homeLastSeenIso(r.copy(last_seen_at = null)))
        // This phone saw it online after the server's last sample.
        val later = Instant.parse("2026-12-02T22:01:00Z").toEpochMilli()
        assertEquals("2026-12-02T22:01:00Z", homeLastSeenIso(r, later))
        // An older sighting doesn't pull it back.
        assertEquals("2026-12-02T21:58:00Z", homeLastSeenIso(r, Instant.parse("2026-12-01T00:00:00Z").toEpochMilli()))
        assertNull(homeLastSeenIso(HomeRoom("new")))
    }

    @Test fun aRoomsQuietLineNeverClaimsOnlineWhileStale() {
        val now = Instant.now()
        val on = HomeRoom("kitchen", status = "online")
        assertEquals("quiet", roomQuietText(on, stale = false, lastSeen = null))
        // The core down: an "online" row is the last known word, not a fact.
        assertEquals("last seen 3m ago", roomQuietText(on, stale = true, lastSeen = now.minusSeconds(180).toString()))
        assertEquals("never connected", roomQuietText(HomeRoom("x", status = "offline"), true, null))
        assertEquals("set up, not connected yet", roomQuietText(HomeRoom("x", status = "waiting"), false, null))
        // A kept read: the time it was read, never an age.
        assertEquals("as of 2:14pm", roomQuietText(on, true, now.minusSeconds(86_400).toString(), heldAsOf = "2:14pm"))
    }

    @Test fun aKeptReadIsDatedByItsClockOrItsDay() {
        val read = Instant.parse("2026-12-02T20:14:00Z").toEpochMilli() // 2:14pm in Chicago
        assertEquals("2:14pm", heldAsOfText(read, read + 3_600_000L, zone))
        assertEquals("wed 2 dec, 2:14pm", heldAsOfText(read, read + 2 * 86_400_000L, zone))
    }

    // ─── stop all ────────────────────────────────────────────────────────

    @Test fun stopAllTakesASecondTapInsideFourSeconds() {
        val t0 = 1_000_000L
        val (armed, fired0) = StopAllArm().tap(t0)
        assertFalse(fired0)
        assertTrue(armed.isArmed(t0 + 3_999))
        val (after, fired1) = armed.tap(t0 + 3_000)
        assertTrue(fired1)
        assertFalse(after.isArmed(t0 + 3_000))
        // Left alone it disarms: a late second tap only arms again.
        assertFalse(armed.isArmed(t0 + 4_000))
        val (rearmed, fired2) = armed.tap(t0 + 4_000)
        assertFalse(fired2)
        assertTrue(rearmed.isArmed(t0 + 4_001))
    }

    // ─── first run, everything ───────────────────────────────────────────

    @Test fun firstRunHintIsStartHeresFirstPhrase() {
        // Start here's first phrase, else the fallback (which works on a fresh install).
        assertEquals("what time is it", hintPhrase("what time is it"))
        assertEquals(HOME_HINT_FALLBACK, hintPhrase(null))
        assertEquals(HOME_HINT_FALLBACK, hintPhrase(" "))
        assertEquals("set a timer for 10 minutes", HOME_HINT_FALLBACK)
    }

    @Test fun everythingGridHidesPersonalScreensOnASharedScreen() {
        // The default bar (home · music · videos · chat) is not on the grid;
        // Calendar, off the bar since 2026-10-11, is. No Satellites or
        // People: they are Settings sections.
        val all = everythingTiles(Capabilities.EMPTY, shared = false)
        assertEquals(
            listOf(Route.Podcasts, Route.Audiobooks, Route.Photos, Route.News, Route.Calendar, Route.Lists, Route.Routines,
                Route.Recipes, Route.Files, Route.Settings, Route.Manual),
            all,
        )
        assertEquals(
            // Photos stays on a shared screen (its people tab doesn't).
            listOf(Route.Podcasts, Route.Audiobooks, Route.Photos, Route.Calendar, Route.Lists, Route.Routines, Route.Recipes,
                Route.Settings, Route.Manual),
            everythingTiles(Capabilities.EMPTY, shared = true),
        )
        val radio = ourCaps(CAP_STATIONS)
        assertTrue(Route.Stations in everythingTiles(radio, shared = true))
    }

    @Test fun theGridIsGroupedAsTheDrawerIs() {
        // The default bar takes Music and Videos: Media keeps Podcasts,
        // Audiobooks and Photos under its heading, Tools keeps all three; Settings and
        // the manual close it, unheaded.
        val media = DefaultNav.groups.first { it.id == "media" }
        val tools = DefaultNav.groups.first { it.id == "tools" }
        assertEquals(
            listOf(
                TileRun(media, listOf(Route.Podcasts, Route.Audiobooks, Route.Photos)),
                TileRun(tools, listOf(Route.News, Route.Calendar, Route.Lists, Route.Routines, Route.Recipes, Route.Files)),
                TileRun(null, listOf(Route.Settings, Route.Manual)),
            ),
            tileRuns(everythingTiles(Capabilities.EMPTY, shared = false)),
        )
        // A lone tile left of a group joins the unheaded run beside it.
        assertEquals(
            listOf(
                TileRun(null, listOf(Route.Chat, Route.Music)),
                TileRun(tools, listOf(Route.News, Route.Files)),
                TileRun(null, listOf(Route.Settings)),
            ),
            tileRuns(listOf(Route.Chat, Route.Music, Route.News, Route.Files, Route.Settings)),
        )
    }

    @Test fun theGridHoldsWhatThisPhonesBarDoesNot() {
        val bar = listOf(Route.Home, Route.Calendar, Route.Files)
        val tiles = everythingTiles(Capabilities.EMPTY, shared = false, bar = bar)
        assertTrue(listOf(Route.Music, Route.Videos, Route.Chat).all { it in tiles })
        assertTrue(bar.none { it in tiles })
        assertFalse(Route.Satellites in tiles)
    }

    @Test fun dashboardLinksLandOnTheConnectedServer() {
        assertEquals("http://10.0.0.5:6369/#plugins", dashboardUrl("http://10.0.0.5:6369/", "#plugins"))
        assertNull(dashboardUrl("  ", "#plugins"))
    }

    /** Server V057: a private event shared as busy shows as "Busy", no place. */
    @Test fun aBusyEventShowsAsBusy() {
        val now = ms("2026-09-28T14:00:00Z")
        val e = HomeEvent(1, "secret", "2026-09-28T15:00:00Z", location = "somewhere", calendar_name = "Work",
            calendar_kind = "phone", busy = true)
        val row = todayDays(listOf(e), now, zone, shared = false).single().rows.single()
        assertEquals("Busy", row.title)
        assertNull(row.location)
        assertEquals("Work", row.calendar)
    }
}
