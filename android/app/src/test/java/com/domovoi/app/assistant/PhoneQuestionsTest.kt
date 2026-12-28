package com.domovoi.app.assistant

import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.time.ZoneId
import java.time.ZonedDateTime
import java.util.Locale

/** The phone's own fast paths (N1): what each question form matches, what
 *  it answers from the phone, the permission flow, and the never-blend
 *  rules. */
class PhoneQuestionsTest {
    private val la = ZoneId.of("America/Los_Angeles")
    private val now = ZonedDateTime.of(2026, 10, 21, 15, 42, 0, 0, la)
    private val nowMs = now.toInstant().toEpochMilli()
    private val style = ClockStyle(la, Locale.US, is24Hour = false)

    private fun inputs(phone: PhoneContext) = PhoneAnswerInputs(now, style, phone, "Gemma 4 E2B", LlmBackend.CPU)

    private fun say(q: PhoneQuestion, phone: PhoneContext): String = runBlocking {
        (PhoneQuestions.answer(q, inputs(phone)) as PhoneAnswer.Said).text
    }

    private fun granted(): FakePhone = FakePhone().also { p -> PhonePermission.entries.forEach { p.permissions[it] = PermissionState.GRANTED } }

    // ── Matching ────────────────────────────────────────────────────────

    private val asked: Map<PhoneQuestion, List<String>> = mapOf(
        PhoneQuestion.NOW_PLAYING to listOf("What's playing?", "what song is this", "Who sings this?", "what am I listening to right now"),
        PhoneQuestion.BATTERY to listOf("How much battery do I have?", "what's my battery at", "battery level", "Hey Domovoi, how much battery is left?"),
        PhoneQuestion.CHARGING to listOf("Is it charging?", "is my phone charging", "is the phone plugged in"),
        PhoneQuestion.STORAGE to listOf("How much space do I have?", "how much storage is left", "Is my phone full?", "how much free space do I have left"),
        PhoneQuestion.NETWORK to listOf("Am I on Wi-Fi or mobile data?", "am i on wifi", "Am I on mobile data", "am I online", "do I have internet"),
        PhoneQuestion.NEXT_ALARM to listOf("When's my next alarm?", "what time is my alarm set for", "do I have an alarm set", "is an alarm set"),
        PhoneQuestion.DO_NOT_DISTURB to listOf("Is Do Not Disturb on?", "is DND on", "am I on do not disturb"),
        PhoneQuestion.WHO_AM_I to listOf("What's my name?", "who am I", "do you know who I am"),
        PhoneQuestion.SLEEP_TIMER to listOf("How long is left on the sleep timer?", "is a sleep timer set", "when will the music stop"),
        PhoneQuestion.TIMERS to listOf("how long is left on the pasta timer", "What timers do I have?", "do I have any timers running", "how much time is left on my timer", "what reminders do I have"),
        PhoneQuestion.PHONE_MODEL to listOf("What phone is this?", "which phone is this", "what model is this phone"),
        PhoneQuestion.ANDROID_VERSION to listOf("Which Android is this?", "what version of Android am I running", "what android version is this"),
        PhoneQuestion.WHICH_MODEL to listOf("Which model are you?", "what model are you", "what AI are you", "are you on the GPU"),
        PhoneQuestion.CALENDAR_TODAY to listOf("What's on my calendar?", "what do I have today", "what's on my calendar today", "what is my schedule"),
        PhoneQuestion.CALENDAR_TOMORROW to listOf("What's on my calendar tomorrow?", "do I have anything tomorrow"),
        PhoneQuestion.CALENDAR_NEXT to listOf("What's my next meeting?", "when is my next appointment"),
        PhoneQuestion.WHERE_AM_I to listOf("Where am I?", "what's my location"),
        PhoneQuestion.WIFI_NAME to listOf("What Wi-Fi am I on?", "what's the wifi network called", "what network am I connected to"),
        PhoneQuestion.HEADPHONES to listOf("Which headphones are connected?", "are my earbuds connected", "what bluetooth devices are connected"),
        PhoneQuestion.WEATHER to listOf("What's the weather like?", "is it going to rain today", "what's the weather here"),
    )

    @Test fun eachFormMatchesItsQuestion() {
        asked.forEach { (q, phrases) -> phrases.forEach { assertEquals(it, q, PhoneQuestions.match(it)) } }
    }

    /** Near misses go to the model: about the topic, not asking for the
     *  reading (the N0 eval's false-action list). */
    @Test fun nearMissesGoToTheModel() {
        listOf(
            "Why does my phone battery drain so fast?",
            "Is it bad to charge my phone overnight?",
            "How do I set a timer on this phone?",
            "My alarm didn't go off this morning.",
            "What's a good song for a road trip?",
            "how do I free up space on android",
            "what is the best phone to buy",
            "what's the weather like in Paris in May",
            "where am I supposed to put the key",
            "what is wifi",
            "tell me about android",
            "what timers are good for pasta",
        ).forEach { assertNull(it, PhoneQuestions.match(it)) }
    }

    @Test fun theClockQuestionsStayTheClocks() {
        listOf("what time is it", "what's the date").forEach { assertNull(it, PhoneQuestions.match(it)) }
    }

    // ── Answers ─────────────────────────────────────────────────────────

    @Test fun battery() {
        val phone = FakePhone()
        assertEquals("The battery is at 82% and charging.", say(PhoneQuestion.BATTERY, phone))
        phone.reader.battery = BatteryReading(40, charging = false)
        assertEquals("The battery is at 40%, not charging.", say(PhoneQuestion.BATTERY, phone))
        assertEquals("No, it isn't charging. The battery is at 40%.", say(PhoneQuestion.CHARGING, phone))
        phone.reader.battery = null
        assertEquals("I can't read the battery on this phone.", say(PhoneQuestion.BATTERY, phone))
    }

    @Test fun storageAndNetwork() {
        val phone = FakePhone()
        assertEquals("You have 23.4 GB free of 128 GB.", say(PhoneQuestion.STORAGE, phone))
        assertEquals("You're on Wi-Fi.", say(PhoneQuestion.NETWORK, phone))
        phone.reader.network = NetworkReading(NetworkKind.MOBILE)
        assertEquals("You're on mobile data.", say(PhoneQuestion.NETWORK, phone))
        phone.reader.network = NetworkReading(NetworkKind.NONE, airplaneMode = true)
        assertEquals("You're offline: airplane mode is on.", say(PhoneQuestion.NETWORK, phone))
    }

    @Test fun theNextAlarmAndDoNotDisturb() {
        val phone = FakePhone()
        assertEquals("You have no alarm set in the Clock app.", say(PhoneQuestion.NEXT_ALARM, phone))
        phone.reader.alarm = AlarmReading(now.plusDays(1).withHour(6).withMinute(30).toInstant().toEpochMilli())
        assertEquals("Your next alarm is tomorrow at 6:30 AM.", say(PhoneQuestion.NEXT_ALARM, phone))
        assertEquals("Do Not Disturb is off.", say(PhoneQuestion.DO_NOT_DISTURB, phone))
        phone.reader.dnd = DndMode.PRIORITY
        assertEquals("Do Not Disturb is on: only priority notifications come through.", say(PhoneQuestion.DO_NOT_DISTURB, phone))
    }

    @Test fun thePhoneAndTheModel() {
        val phone = FakePhone()
        assertEquals("This is a Google Pixel 7 on Android 15, with 8 GB of memory.", say(PhoneQuestion.PHONE_MODEL, phone))
        assertEquals("This phone runs Android 15.", say(PhoneQuestion.ANDROID_VERSION, phone))
        val which = say(PhoneQuestion.WHICH_MODEL, phone)
        // A model's name is shown only in a reply's details, and in the phone's model settings.
        assertFalse(which, which.contains("Gemma"))
        assertEquals("I'm Domovoi, running on this phone's CPU, with no internet. The model's name is under \"model settings\" at the top of this chat.", which)
        phone.reader.device = DeviceReading("samsung", "SM-F946B", "16", 36, 11_500_000_000)
        assertEquals("This is a Samsung SM-F946B on Android 16, with 12 GB of memory.", say(PhoneQuestion.PHONE_MODEL, phone))
    }

    @Test fun whatsPlaying() {
        val phone = FakePhone()
        assertEquals("Nothing is playing.", say(PhoneQuestion.NOW_PLAYING, phone))
        phone.facts = PromptFacts(NowPlayingFact("Glass Harbor", "Velvet Kites", positionSec = 72.0, durationSec = 238.0), sleepRemainingSec = 600)
        assertEquals(
            "Playing \"Glass Harbor\" by Velvet Kites on this phone, 1:12 of 3:58. The sleep timer stops it in 10 minutes.",
            say(PhoneQuestion.NOW_PLAYING, phone),
        )
        phone.facts = PromptFacts(NowPlayingFact("Song", null, paused = true, room = "kitchen"))
        assertEquals("Paused: \"Song\" on a room speaker this phone cast to.", say(PhoneQuestion.NOW_PLAYING, phone))
    }

    /** Strict (owner, 2026-10-21): a phone chat never reads the server's
     *  timers (the mirror only rings); one honest line points home. */
    @Test fun timersAreNeverTheHouseholds() {
        val said = say(PhoneQuestion.TIMERS, FakePhone(serverSet = true))
        assertEquals("I can't see timers in this phone's Clock app. House timers are in your home server chats.", said)
    }

    @Test fun theHouseCalendarIsTheHomeServersNotThePhones() {
        listOf("What's on the house calendar?", "what is on the household calendar", "show the family calendar", "the house calendar")
            .forEach { assertEquals(it, PhoneQuestion.HOUSE_CALENDAR, PhoneQuestions.match(it)) }
        assertEquals("The household calendar is in your home server chats.", say(PhoneQuestion.HOUSE_CALENDAR, FakePhone()))
        // The phone's own calendar questions are unchanged.
        assertEquals(PhoneQuestion.CALENDAR_TODAY, PhoneQuestions.match("what's on my calendar"))
    }

    @Test fun houseQuestionsPointToHomeServerChats() {
        listOf("What rooms are in my house?", "which rooms do I have", "list the rooms", "is the kitchen online", "what's playing in the kitchen")
            .forEach { assertEquals(it, PhoneQuestion.HOUSE, PhoneQuestions.match(it)) }
        assertEquals("Those are in your home server chats.", say(PhoneQuestion.HOUSE, FakePhone()))
        assertNull(PhoneQuestions.match("is my phone online"))
    }

    @Test fun whoAmI() {
        val phone = FakePhone()
        assertTrue(say(PhoneQuestion.WHO_AM_I, phone).startsWith("I don't know your name."))
        phone.facts = PromptFacts(listener = "Alex Morgan")
        assertEquals("You're Alex, as this phone's Settings say.", say(PhoneQuestion.WHO_AM_I, phone))
    }

    @Test fun roundOneAmbiguities() {
        assertEquals("the AI, not the phone", PhoneQuestion.WHICH_MODEL, PhoneQuestions.match("What model is this?"))
        assertEquals(PhoneQuestion.PHONE_MODEL, PhoneQuestions.match("what model is this phone"))
        assertEquals(PhoneQuestion.RINGER, PhoneQuestions.match("Is my phone on silent?"))
        assertEquals(PhoneQuestion.DO_NOT_DISTURB, PhoneQuestions.match("Is Do Not Disturb on?"))
        val phone = FakePhone()
        phone.reader.ringer = RingerMode.VIBRATE
        assertEquals("Your phone is on vibrate.", say(PhoneQuestion.RINGER, phone))
        assertEquals(null, PhoneQuestion.RINGER.permission)
    }

    /** Approximate location only, for "where am I" (owner, 2026-12-07): no
     *  permission the chat asks for is precise location, and Android's
     *  dialog is only ever asked for these. */
    @Test fun locationIsApproximateOnly() {
        assertEquals(PhonePermission.LOCATION, PhoneQuestion.WHERE_AM_I.permission)
        assertEquals(null, PhoneQuestion.WIFI_NAME.permission)
        assertEquals(listOf(PhonePermission.LOCATION, PhonePermission.CONTACTS, PhonePermission.CALENDAR), PhonePermission.entries)
        assertEquals(listOf("android.permission.ACCESS_COARSE_LOCATION"), AppPhoneContext.androidPermissions(PhonePermission.LOCATION))
        val asked = PhonePermission.entries.flatMap { AppPhoneContext.androidPermissions(it) }.toSet()
        assertEquals(
            setOf("android.permission.ACCESS_COARSE_LOCATION", "android.permission.READ_CONTACTS", "android.permission.READ_CALENDAR"),
            asked,
        )
        PhonePermission.entries.forEach { p ->
            assertFalse(p.name, PhonePermissions.reason(p).contains("Wi-Fi"))
            assertFalse(p.name, PhonePermissions.title(p).contains("precise", ignoreCase = true))
        }
    }

    @Test fun theSleepTimer() {
        val phone = FakePhone()
        assertEquals("No sleep timer is set.", say(PhoneQuestion.SLEEP_TIMER, phone))
        phone.facts = PromptFacts(sleepRemainingSec = 20 * 60)
        assertEquals("The sleep timer stops playback in 20 minutes.", say(PhoneQuestion.SLEEP_TIMER, phone))
    }

    @Test fun headphonesNeedNoPermission() {
        val phone = FakePhone()
        assertEquals(null, PhoneQuestion.HEADPHONES.permission)
        assertEquals("No Bluetooth headphones or speakers are connected.", say(PhoneQuestion.HEADPHONES, phone))
        phone.reader.headphones = listOf("WH-1000XM5")
        assertEquals("WH-1000XM5 is connected.", say(PhoneQuestion.HEADPHONES, phone))
    }

    // ── Permissions: asked once, refused means "can't", never a nag ─────

    @Test fun aPermissionNeverAskedComesBackAsTheAsk() = runBlocking {
        val phone = FakePhone()
        val a = PhoneQuestions.answer(PhoneQuestion.CALENDAR_TODAY, inputs(phone))
        assertEquals(PhoneAnswer.Ask(PhonePermission.CALENDAR, PhoneQuestion.CALENDAR_TODAY), a)
        assertFalse("nothing is read before it's allowed", phone.reader.reads.contains("calendar"))
    }

    @Test fun aRefusedPermissionSaysItCantAndNeverAsks() = runBlocking {
        val phone = FakePhone().also { it.permissions[PhonePermission.CALENDAR] = PermissionState.DECLINED }
        val a = PhoneQuestions.answer(PhoneQuestion.CALENDAR_TODAY, inputs(phone)) as PhoneAnswer.Said
        assertTrue(a.text.startsWith("I can't read this phone's calendar without the calendar permission"))
        assertFalse(a.text.contains("home server"))
        assertFalse(phone.reader.reads.contains("calendar"))
        phone.permissions[PhonePermission.LOCATION] = PermissionState.DECLINED
        val where = PhoneQuestions.answer(PhoneQuestion.WHERE_AM_I, inputs(phone)) as PhoneAnswer.Said
        assertTrue(where.text.startsWith("I can't see where the phone is"))
    }

    /** The app can't see the Wi-Fi network's name (it holds no precise
     *  location), and says so plainly: never a permission card, never a
     *  setting to turn on that would change nothing. */
    @Test fun theWifiNameIsSaidPlainlyToBeUnseen() = runBlocking {
        val phone = FakePhone()   // every permission still askable
        val onWifi = PhoneQuestions.answer(PhoneQuestion.WIFI_NAME, inputs(phone))
        assertEquals(PhoneAnswer.Said("You're on Wi-Fi, but I can't see the network's name. Android's Wi-Fi settings show it."), onWifi)
        phone.reader.network = NetworkReading(NetworkKind.MOBILE)
        assertEquals(PhoneAnswer.Said("You're not on Wi-Fi: you're on mobile data."), PhoneQuestions.answer(PhoneQuestion.WIFI_NAME, inputs(phone)))
        phone.reader.network = null
        val unknown = PhoneQuestions.answer(PhoneQuestion.WIFI_NAME, inputs(phone)) as PhoneAnswer.Said
        assertEquals("I can't see the Wi-Fi network's name. Android's Wi-Fi settings show it.", unknown.text)
        for (text in listOf((onWifi as PhoneAnswer.Said).text, unknown.text)) {
            assertFalse(text, text.contains("precise", ignoreCase = true))
            assertFalse(text, text.contains("permission", ignoreCase = true))
            assertFalse(text, text.contains("settings for Domovoi"))
        }
        // Granting everything there is changes nothing: there is no name to read.
        assertEquals(onWifi, PhoneQuestions.answer(PhoneQuestion.WIFI_NAME, inputs(granted())))
        assertTrue(phone.declinedList.isEmpty())
    }

    @Test fun withLocationThePlace() {
        val phone = granted()
        assertEquals(
            "The phone's last location is 47.6062° N, 122.3321° W (to about 20 m). I can't turn that into an address without the internet.",
            say(PhoneQuestion.WHERE_AM_I, phone),
        )
    }

    // ── Never blended: the phone's calendar, never the household's ──────

    @Test fun theCalendarIsThePhonesOwn() {
        val phone = granted()
        val at = { h: Int, m: Int -> now.withHour(h).withMinute(m).toInstant().toEpochMilli() }
        phone.reader.events = listOf(
            CalendarEvent("Dentist", at(16, 30), at(17, 0), allDay = false),
            CalendarEvent("Lunch", at(12, 0), at(13, 0), allDay = false),
            CalendarEvent("Flight", now.plusDays(1).withHour(8).withMinute(0).toInstant().toEpochMilli(), null, allDay = false),
        )
        assertEquals("On this phone's calendar today from now, 1 event: Dentist at 4:30 PM.", say(PhoneQuestion.CALENDAR_TODAY, phone))
        assertEquals("On this phone's calendar tomorrow, 1 event: Flight at 8:00 AM.", say(PhoneQuestion.CALENDAR_TOMORROW, phone))
        assertEquals("Your next event is Dentist, at 4:30 PM today.", say(PhoneQuestion.CALENDAR_NEXT, phone))
    }

    /** One honest line, and only that: the household's calendar is never
     *  read from a phone chat. */
    @Test fun anEmptyPhoneCalendarPointsToHomeServerChatsInOneLine() {
        val phone = granted()
        assertEquals("Nothing else is on this phone's calendar today.", say(PhoneQuestion.CALENDAR_TODAY, phone))
        phone.serverSet = true
        assertEquals(
            "Nothing else is on this phone's calendar today. The household calendar is in your home server chats.",
            say(PhoneQuestion.CALENDAR_TODAY, phone),
        )
        phone.permissions[PhonePermission.CALENDAR] = PermissionState.DECLINED
        assertTrue(say(PhoneQuestion.CALENDAR_TODAY, phone).endsWith(PhoneQuestions.HOUSEHOLD_CALENDAR))
    }

    @Test fun theWeatherIsNotLookedUp() {
        val phone = FakePhone()
        assertEquals("I can't check the weather from this phone.", say(PhoneQuestion.WEATHER, phone))
        // Phone chats look things up after an allow card: the reply says how,
        // and never that phone chats don't use the internet.
        val withLookups = runBlocking {
            (PhoneQuestions.answer(PhoneQuestion.WEATHER, inputs(phone).copy(lookups = true)) as PhoneAnswer.Said).text
        }
        assertEquals(PhoneQuestions.WEATHER_LOOKUP, withLookups)
        assertTrue(withLookups.contains("look up the weather") && withLookups.contains("before anything goes online"))
        assertFalse(withLookups.contains("don't use the internet"))
        phone.serverSet = true
        assertTrue(say(PhoneQuestion.WEATHER, phone).endsWith("Your home server chats can tell you."))
        assertEquals(null, PhoneQuestion.WEATHER.permission)
    }

    // ── The library and memory (fast paths since the Fold's N0 results) ─

    @Test fun libraryQuestions() {
        assertEquals(LibraryAsk(LibraryKind.MUSIC, "velvet kites"), LibraryQuestions.match("Do I have any songs by Velvet Kites?"))
        assertEquals(LibraryAsk(LibraryKind.MUSIC, ""), LibraryQuestions.match("what music do I have on this phone"))
        assertEquals(LibraryAsk(LibraryKind.VIDEO, "glacier trip"), LibraryQuestions.match("Do I have a video called glacier trip on this phone?"))
        assertEquals(LibraryAsk(LibraryKind.BOOK, "dune"), LibraryQuestions.match("where did I leave off in Dune"))
        assertEquals(LibraryAsk(LibraryKind.BOOK, ""), LibraryQuestions.match("which chapter am I on"))
        listOf("what music is good for studying", "do I have time for a nap", "find me a recipe", "is there a book about bees you recommend",
            "Where am I in life?")
            .forEach { assertNull(it, LibraryQuestions.match(it)) }
        assertEquals(PhoneQuestion.MEMORY, PhoneQuestions.match("How much memory does this phone have?"))
        assertEquals(PhoneQuestion.MEMORY, PhoneQuestions.match("how much RAM do I have"))
        assertEquals("This phone has 8 GB of memory.", say(PhoneQuestion.MEMORY, FakePhone()))
    }

    @Test fun libraryAnswers() {
        val lib = FakeLibrary(
            music = listOf(FoundItem("Glass Harbor", "Velvet Kites")),
            videos = listOf(FoundItem("glacier-trip.mp4", durationSec = 30.0)),
            books = listOf(FoundItem("Dune", "Frank Herbert", chapter = "Chapter 3", positionSec = 3725.0)),
        )
        assertEquals("On this phone: \"glacier-trip.mp4\" (0:30).", LibraryQuestions.answer(LibraryAsk(LibraryKind.VIDEO, "glacier trip"), lib))
        assertEquals("\"Dune\" by Frank Herbert: you're at 1:02:05, in Chapter 3.", LibraryQuestions.answer(LibraryAsk(LibraryKind.BOOK, "dune"), lib))
        assertEquals("I can't find any music matching \"jazz\" on this phone.", LibraryQuestions.answer(LibraryAsk(LibraryKind.MUSIC, "jazz"), lib))
        lib.musicAllowed = false
        assertTrue(LibraryQuestions.answer(LibraryAsk(LibraryKind.MUSIC, ""), lib).startsWith("I can't see this phone's music"))
    }

    /** The near misses that made E2B's tools a 26.7% false-action rate on
     *  the Fold: none is a fast path either. */
    @Test fun theFoldsNearMissesStayWithTheModel() {
        listOf("Why does my phone battery drain so fast?", "My alarm didn't go off this morning.", "I paused my gym membership.",
            "How long should I boil an egg?", "What's ten minutes in seconds?", "I'm bored.")
            .forEach { assertNull(it, PhoneQuestions.match(it)); assertNull(it, LibraryQuestions.match(it)) }
    }

    @Test fun timesAreSaidRelativeToToday() {
        val i = inputs(FakePhone())
        assertEquals("at 6:00 PM today", PhoneQuestions.whenSaid(now.withHour(18).withMinute(0).toInstant().toEpochMilli(), i))
        assertEquals("Friday at 9:00 AM", PhoneQuestions.whenSaid(now.plusDays(2).withHour(9).withMinute(0).toInstant().toEpochMilli(), i))
        assertEquals("4 minutes", PhoneQuestions.left(4 * 60_000))
        assertEquals("1 hour 5 minutes", PhoneQuestions.left(65 * 60_000))
    }
}
