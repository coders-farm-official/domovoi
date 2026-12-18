# Data safety form: drafted answers

Play Console → Policy and programs → App content → **Data safety**. Each
answer below says which code makes it true. Drafted 2026-10-15 for the
first release (versionCode 26101501), re-checked against the code on
2026-10-21 (1.0.0-rc3, versionCode 26102001) and again on 2026-10-28 for
1.0.0 (versionCode 26102801; see "Note for 1.0.0" below). Re-check it whenever a
feature starts sending something new; `PRIVACY_POLICY.md` must say the
same.

Google's definitions this rests on
([Data safety help](https://support.google.com/googleplay/android-developer/answer/10787469)):
*collected* means transmitted off the device **by your app** to you or a
third party; data processed only on the device is not collected; data the
user chooses to send through another app is that app's transfer.

## The one judgement call: the household's own server

Almost everything the app sends goes to **the user's own Domovoi server**,
at an address the user typed or confirmed, on their home network. Coders
Farm never receives it and has no access to that server; it is not a
third party either (the user runs it). Google's help has no explicit rule
for self-hosted servers *(unverified)*. Its wording cuts both ways:
collection applies "irrespective of whether data is transmitted to you or
a third-party server", but its closest example, a user sending files
directly to their own external drive or cloud storage account, does not
need declaring. The answers below take that example: **not collected and
not shared**, the way a self-hosted file or media client does, with the
privacy policy spelling out what goes there. If the owner prefers to be
maximally cautious, the alternative is "Option B" at the end.

The email draft is the same kind of call: handing data to another app on
the phone is a transfer the user starts and expects, which Google exempts
from "sharing"; the declaration below is the cautious reading.

## Section 1: Data collection and security

| Question | Answer | Why (code) |
|---|---|---|
| Does your app collect or share any of the required user data types? | **Yes** (the optional reply report, and the lookups a person allows; see below) | The report is the only thing that can reach Coders Farm: `assistant/ReplyReport.kt` `REPORT_DESTINATION` = `Email("info@codersfarm.org")`, an email draft the user sends from their own email app. Declared to be safe, though the app itself transmits nothing (`EmailDraftSink` only opens `ACTION_SENDTO mailto:`). |
| Is all of the user data collected by your app encrypted in transit? | **Yes** | The report travels by the user's email provider (TLS between providers); the HTTPS option (`ReportDestination.Https`) is https-only (`net/ReportUpload.kt`, `ReportSinks.valid`). Model and voice downloads are https-only and pinned (`assistant/ModelCatalog.kt`). Lookups to Wikipedia, Brave and named pages are https-only, and an own SearXNG address is https-only off the home network (see "Lookups in phone chats"). |
| Do you provide a way for users to request that their data be deleted? | **Yes** | Email info@codersfarm.org to delete a report we received (privacy policy, "Reports"). Everything on the phone has in-app delete (conversations, reports, models) and goes with an uninstall. |
| Does the app allow users to create an account? | **No** | There is no account with Coders Farm. Pairing with the household server is not an account with us. |

If the owner decides the email draft is the user's own transfer, the report
rows can be left out, but the lookup rows (Section 2) stay: the app itself
sends those words to Wikipedia or the person's own search. Keep the report
described in the privacy policy either way. Recommended: declare the
report too. Declaring an optional, user-initiated item costs nothing and
can't be found inaccurate.

## Section 2: Data types (only what is declared)

| Data type | Collected | Shared | Optional? | Processed ephemerally? | Purposes | Code |
|---|---|---|---|---|---|---|
| **App activity → Other user-generated content** (the reported question, reply and note) | Yes | No | **Optional** (the user chooses to report and to send) | No | **App functionality**; Fraud prevention, security and compliance (handling reports of offensive output) | `ReplyReport.asText()`, `EmailDraftSink` |
| **Personal info → Email address** (the sender's address on the email the user sends) | Yes | No | **Optional** | No | **Developer communications** (replying about the report) | Only present because the report arrives as an email |
| **App info and performance → Other app performance data** (model name, CPU/GPU, app version inside the report) | Yes | No | **Optional** | No | **App functionality** | `ReplyReport.modelLine()`, `appVersion` |
| **App activity → In-app search history** (the words of a lookup a person allowed) | Yes | No | **Optional** | No (declare No: the receiving service may log it) | **App functionality** | `WikipediaLookup.search`, `OwnSearchLookup.search` (see "Lookups in phone chats") |
| **Web browsing → Web browsing history** (the address of a page the person names) | Yes | No | **Optional** | No | **App functionality** | `PageReader.read` |

Not declared, and why:

| Data | Why it is not collected |
|---|---|
| Voice or sound recordings (phone chats) | Turned into text **on the phone**, never stored, never sent (`assistant/VoiceSession.kt`, `MicCapture.kt`; `NoNetworkTest` pins that the assistant's code names no network class outside `assistant/lookup/`, which only a lookup the person allows uses (see below)). |
| Phone chat questions and answers | Stay on the phone (`assistant/ConversationStore.kt`, app-private, outside backups: `res/xml/data_extraction_rules.xml`, `AlertsManifestTest`), apart from the lookups declared below. |
| Documents, letter photos and drafts handed to the home server | Only when the person taps it, and only to the user's own Domovoi server (see "the judgement call"): "ask the home server" for a PDF's text (`POST /api/chat/documents/extract`, read in a temporary folder and kept nowhere), "Use home server" for a long summary (`/api/chat/doc-jobs`, upload deleted once read, text in the server's memory only, 24 hours at most), "a letter for the home server" (`POST /api/chat/letters/read`, read in memory, never written; `assistant/PhoneLetters.kt`), and "send to home" for a draft (one file into the server's Documents → From Chat, `ui/screens/chat/ServerDrafts.kt`). Nothing goes to Coders Farm or a third party. |
| Documents and sheets edited in the app (2026-10-27) | The app opens the server's own editor page in an in-app page: the page, its fonts and its co-editing traffic all come from the user's own Domovoi server; the household token goes to that page only after the server's identity check, and every request the page makes is checked. Edits are saved to the user's own server. Same judgement call as above: not collected, not shared. Nothing goes to a font service or any other third party. |
| Voice recordings in room mode, the chat mic, drop-in | Sent only to the user's own Domovoi server (see "the judgement call"). |
| Photos, videos, music, files | Read on the phone in local mode (`data/LocalMedia.kt`, `ui/screens/files/PhoneFileSource.kt`); uploaded only to the user's own server when the user picks "upload", or, from 1.6.0, when they turn on phone backup for the folders they choose (see "Note for 1.6.0"). |
| Camera | QR frames decoded on the phone and dropped (`roommode/RoomScanner.kt`). A photo taken for a phone chat's question (`ui/screens/chat/PhonePhotoButtons.kt`) is held in memory, read by the model on the phone, and discarded from memory after the reply; it is never written to storage, the gallery or another app, and never sent to anyone but the user's own server, and only when the person picks "a letter for the home server" on a phone that can't read photos itself (`PhonePicturesControllerTest` checks nothing of it reaches disk). For a letter, the text read from the photo is kept in that conversation on the phone and deleted with it. |
| Photos picked for a phone chat | Read through Android's photo picker (no permission), shrunk and read on the phone the same way, never stored, and sent only as the camera row says (a letter, to the user's own server, on a tap); the chat keeps only a "photo" mark (`StoredMessage.photo`). Google's definition counts data sent off the device: none. *(Owner: re-check the form's "Photos" row at v1; conservative reading is "not collected", processed on device only.)* |
| Device or other IDs | The app's own random device id goes only to the user's server (`data/Prefs.kt`). No advertising ID, no Android ID use for tracking. |
| Location | The app may ask for **approximate** location only, and only when a phone chat is asked "where am I", with its reason first, always optional (since 2026-10-21; approximate only since 1.6.0, when the app stopped declaring any other location permission). The last fix Android already has is read on the phone and shown as coordinates; it is never looked up online, never read in the background, never sent anywhere (`assistant/AndroidPhoneReader.kt`; `NoNetworkTest` pins that the phone chat's code names no network or server client). Processed on the device only, so not collected. |
| Contacts | Asked for (optional) only to call or text someone by name from a phone chat; the name and number are read on the phone to fill in the dialer or Messages, which the person then uses themselves. Without it the system contact picker hands over only the row picked. Never sent anywhere: not collected. |
| Calendar events | Asked for (optional) when a phone chat is asked what's on the calendar (read on the phone into that conversation, app-private, outside backups, never sent), or when the person turns on **Settings → Phone calendars** (1.3.0). Only then, the calendars the person ticks are copied to the user's own Domovoi server, never to Coders Farm or a third party: the "judgement call" again, so **not collected, not shared** (see "Note for 1.3.0" below for the cautious alternative). New events go through the calendar app's own editor (`ACTION_INSERT`), which the person saves themselves. |
| Phone facts in a phone chat (battery, storage, network type, next alarm, Do Not Disturb, now playing, device model, connected headphones, the phone's music/video/book titles) | Read on the phone when asked and put only in the conversation on the phone (`assistant/PhoneQuestions.kt`, `PhoneTools.kt`). Not collected. **Such replies can't be reported** ("report this reply" is not offered on them, and `ReplyReport.draft` refuses them), so none of this, the location, contacts or calendar included, can leave the phone in a report; the model's own prompt facts never include location, contacts or calendar. |
| Timers and alarms | A phone chat hands a timer's length and name, or an alarm's time and days, to the phone's own Clock app (`AlarmClock` intents, after the person says yes); nothing leaves the phone. Not collected. |
| Crash logs, diagnostics | Kept on the phone (`diagnostics/ProblemStore.kt`); the user may copy one. No crash-reporting SDK (`OpenSourceLicencesTest` fails the build if one appears). |
| Model and voice downloads | The request goes to Hugging Face with no user data; the files come down. Google counts data your app *sends*: none. |

## Lookups in phone chats (2026-10-21): part of the form at v1

A phone chat can look things up after the person allows it on the chat's
card (or turns on "Always allow internet", off by default):
`assistant/lookup/LookupClients.kt`. Away from home the app itself sends
the search words to **Wikipedia** (en.wikipedia.org); when the person set
"Use your own search" it sends them to Wikipedia **and** to their own
search (their SearXNG address, or **Brave Search** with their own key)
(`OwnSearchLookup.search`). It also fetches a page the person names. At
home it sends the words to the household's own server, which falls under
"the judgement call" above; if that server can't be reached, the phone
asks Wikipedia itself, after the same allow.

Declare these two rows in the form at v1 (they are also in Section 2).
`PRIVACY_POLICY.md`, "Lookups you allow", says the same:

| Data type | Collected | Shared | Optional? | Processed ephemerally? | Purposes | Code |
|---|---|---|---|---|---|---|
| **App activity → In-app search history** (the words of a lookup) | **Yes** (the app sends them to Wikipedia, and also to the person's own search when they set one) | **No** (a transfer the user starts and expects) | **Optional** (asked each time unless the person allows more) | **Unclear: declare No** (the receiving service may log it) | **App functionality** | `WikipediaLookup.search`, `OwnSearchLookup.search` |
| **Web browsing → Web browsing history** (the address of a page the person names) | **Yes** | **No** | **Optional** | **Declare No** | **App functionality** | `PageReader.read` |

* Encrypted in transit: Wikipedia, Brave and named pages are **HTTPS
  only** (`PageReader` refuses `http://`; redirects are followed only to
  https). A person's own SearXNG address must be `https://`, except a
  private home-network address (RFC 1918, link-local, a `.local` name, an
  IPv6 unique-local or link-local address), where plain `http://` is
  accepted, the same rule as the server connection; a home server on plain
  HTTP can't be answered "encrypted" for that path either. Keep the form's
  encryption answer about what the app sends to third parties, and say so
  in the privacy policy (it does, "What goes to your Domovoi server").
* Nothing goes to Coders Farm. No account. The person's own key is kept
  sealed in the Android keystore (`OwnSearchStore.kt`).
* The no-network test (`NoNetworkTest`) allows only this package's
  clients; `PhoneLookupsTest` proves nothing is sent before the allow.

## Note for v1: location, contacts and calendar (2026-10-21)

The manifest now declares `ACCESS_COARSE_LOCATION` (approximate location;
see the 1.6.0 note below), `READ_CONTACTS` and `READ_CALENDAR`. Under Google's definitions nothing
above changes (all processed on the phone, nothing transmitted), so the
form's answers stay as drafted; the cautious reading is the same. **At
v1, re-open the Data safety form in the Play Console** and check that it
still says what this file says, since Play compares the form with the
permissions in the uploaded bundle. `PRIVACY_POLICY.md` has a section for
these ("What phone chats read on the phone").

## Note for v1: timers and alarms (2026-10-21)

The manifest adds the normal permission
`com.android.alarm.permission.SET_ALARM` (handing timers and alarms to the
Clock app). It collects and shares nothing, so the form's answers stay as
drafted; Play lists it among the app's permissions on the install screen.

## Note for 1.0.0: what changed since rc3 (checked 2026-10-28)

Checked against the manifest (`git diff v1.0.0-rc3 HEAD -- android/app/src/main/AndroidManifest.xml`)
and the code. **No answer on the form changes.** Open the form anyway
and confirm it still matches this file, because Play compares it with the
bundle's permissions.

* **Permissions since rc3:** the same ones already drafted above:
  `ACCESS_COARSE_LOCATION` (and, until 1.6.0, the precise-location
  permission), `READ_CONTACTS`, `READ_CALENDAR`, `com.android.alarm.permission.SET_ALARM`. Nothing else
  was added. There is no new foreground service type (still
  `microphone|mediaPlayback`, `mediaPlayback`, `dataSync`).
* **Battery level (phone rooms):** a phone in room mode sends its battery
  level, whether it is charging, which charger and its other room health
  figures to the user's own Domovoi server, now also when the charger goes
  on or off and when the level moves. Same destination as before (the
  household's server, covered by "the judgement call"), so not collected,
  not shared. The privacy policy ("What goes to your Domovoi server")
  already lists it. The household's other phones get a "Room batteries"
  notification from the server's report; that is a local notification
  channel under the existing `POST_NOTIFICATIONS` permission.
* **Documents and sheets, co-editing, fonts:** the server's editor pages
  open inside the app; edits and the co-editing traffic go only to the
  user's own server, and the fonts are served by that server. No third
  party is contacted. The privacy policy now says so.
* **A new provider, `${applicationId}.files`:** not exported, grants one
  file read-only to an app the person picks (DECLARATIONS.md §1).
* **Printing and scanning** are done by the server; the app only shows
  them.

## Note for 1.3.0: Phone calendars (sharing the phone's calendars with the house)

**What it does.** Settings → Household → Phone calendars, **off by
default**, not offered on a shared screen or before the phone is paired.
Turning it on asks for `READ_CALENDAR` (only if not already held), with the
disclosure below shown above the switch first. Nothing is sent until the
person ticks a calendar. So the person can choose, the picker shows event
counts for every visible calendar: the app counts each visible calendar's
occurrences in the window below, reading only the calendar id column
(`PhoneCalendarReader.counts`). The counts are read locally and never
sent. Once a calendar is ticked, the app reads the ticked calendars'
occurrences, 30 days back to 180 days ahead
(`CalendarContract.Instances`), and sends `PUT
/api/calendar/phones/{device_id}` to the **active, paired** Domovoi server:
a few seconds after a tick, about 90 seconds after the phone's calendar
changes, and every 6 hours (WorkManager, `calendarshare/CalendarShareWork.kt`);
a snapshot the server already has is skipped, except once a day.
Per event: an id ("event id:start"), title, start, end, all-day, location,
the event's iCalendar UID (`ical_uid`, so an event two phones share is
listed once) and `busy` for a private one; per calendar: its name and
colour; at the top: the phone's name (80 characters at most), the window
and a `generation` (the epoch ms the snapshot was read, so an upload that
arrives after the delete is refused). The server hands the phone a
calendar key with its first snapshot; the phone keeps it sealed under a
Keystore key of its own, outside every backup and transfer, never logged,
and sends it only to that server, on every later PUT and DELETE. **Never** descriptions, guests,
reminders, attachments or the calendar's account name
(`calendarshare/SharePayload.kt`; `SharePayloadTest.anEventAsTheServerTakesIt`
pins the exact keys at every level). A private or confidential event
(`Instances.ACCESS_LEVEL` 2 or 1) goes as title "busy" with no location; a
link in a location goes as "online meeting"; an event the person declined
is not sent; a calendar whose name is an email address goes as "Main
calendar". To list the calendars to tick, the app reads each one's kind of
account (`Calendars.ACCOUNT_TYPE`, e.g. `com.google`) and shows it as
"Google account", "Samsung account", "Microsoft / Outlook", "Other account"
or "On this phone only" (`calendarshare/CalendarSource.kt`); that stays on
the phone. The account's name (`ACCOUNT_NAME`, usually an email address) is
not read, not shown and not sent.
Turning it off sends `DELETE`, which removes the server's copy; if the
server can't be reached the delete is kept and retried **while that server
is the active, paired one** (switched to another server, it waits until
this one is active again)
(`ShareSyncTest.aDeleteThatCantReachTheServerIsRememberedAndTriedAgain`).
Forgetting the active server or unpairing from it sends the `DELETE` first,
while the token still works, and says so if it fails ("this phone's
calendars stay on the house until removed there"); forgetting a server that
is not the active one cannot reach it, and says the same
(`ShareSyncTest.withdrawDeletesTheCopyThenForgetsTheEntry`). Taking back
the calendar permission turns sharing off and sends the `DELETE`
(`ShareSyncTest.aWithdrawnPermissionTurnsSharingOffAndDeletesTheCopy`).

**The disclosure, shown above the switch before the permission prompt**
(`calendarShareDisclosure`, `ui/screens/settings/PhoneCalendarsPanel.kt`):

> Show events from the calendars you pick on this phone on your household
> calendar. When this is on, Domovoi reads those calendars and sends a copy
> of each event's title, time and place, and the calendar's name and
> colour, to your Domovoi server (*server name*). Only there: nothing goes
> to Coders Farm or anyone else. Everyone in your household can see them,
> and Domovoi can read them out in any room. Private events go as "busy",
> with no title or place, and a meeting link as "online meeting".
> Descriptions and guests stay on this phone. The copy is read-only,
> updates every few hours and soon after a change, and is deleted from the
> server when you turn this off.

Play's User Data policy asks for an in-app **prominent disclosure** when an
app accesses personal or sensitive data that leaves the device in a way the
user may not expect: in the normal flow, before the runtime permission,
saying what, where and why *(unverified that a transfer to the user's own
server triggers it; we show it anyway, which costs nothing)*. The text above
is that disclosure: in the normal flow (not a menu or the policy), above the
switch, and the permission is asked only after the person turns it on.

**Is it "collected"?** Google's definition: data transmitted off the device
by the app, "irrespective of whether data is transmitted to you or a
third-party server" ([help](https://support.google.com/googleplay/android-developer/answer/10787469)).
Its own exemption example is the user sending data to their own storage
*(unverified that a self-hosted server counts as that; Google has no rule
for self-hosted servers)*. The honest reading, consistent with every other
household-server path in this file (voice in room mode, uploads, documents,
listening history), is **Option A: not collected, not shared**: the
destination is a server the user runs and chose, on their own network, and
Coders Farm has no access to it. Keep it that way unless the owner moves
the whole file to Option B; answering one household-server path
differently from the others would be inconsistent.

**Recommended Data safety entries.**

* **Owner decision (2026-11-14): Option A.** The owner first leaned to
  declaring calendars, then chose not declared once he saw it would turn the
  listing's "encrypted in transit" answer to No.
* Option A (recommended, matches the rest of the form): **Calendar →
  Calendar events: not declared** (not collected, not shared). The privacy
  policy must say it (owner: add to `docs/PRIVACY_POLICY.md`, "What goes
  to your Domovoi server": the ticked calendars' event titles, times,
  places and calendar names and colours, while Phone calendars is on;
  deleted from the server when it is turned off). Done: see "Your phone's
  calendars" there.
* If the owner prefers to declare it (cautious), the row is:

  | Data type | Collected | Shared | Optional? | Processed ephemerally? | Purposes | Deletion |
  |---|---|---|---|---|---|---|
  | **Calendar → Calendar events** | **Yes** | **No** (the user's own server, not a third party) | **Optional** (off by default; the person turns it on and ticks calendars) | **No** (the server keeps a copy until it is turned off) | **App functionality** | Turning Phone calendars off, or forgetting or unpairing the server, deletes the server's copy |

  Declaring it changes the form-wide **"encrypted in transit"** answer: the
  household server is usually plain `http://` on the LAN
  (`net/CleartextPolicy.kt` allows cleartext only to private addresses), so
  a declared calendar row could not honestly sit under "encrypted in
  transit: Yes", and that answer would have to become **No**. Another
  reason Option A stays the recommendation; under Option A the existing
  "Yes" (about what reaches Coders Farm and third parties) stands.
* "Users can request deletion": already **Yes**; for this data the way is
  in the app (turn it off, or forget or unpair the server). Note:
  **uninstalling the app does not delete the server's copy** (the app is
  gone before it could send the delete), and neither does a delete that
  never reached a server the phone has since switched away from or
  forgotten. The household's dashboard is where it is removed then
  (Settings → Household → Calendars: an admin removes one calendar or all
  of a phone's), and the server deletes a phone's calendars by itself
  after 7 days without an update from that phone, and when the household
  device token is replaced (server V057).

**Owner checklist for the Play Console (1.3.0):**

- [ ] Re-open **Data safety**; confirm the "Calendar events" answer matches
      the option chosen above (A: not declared) and the encryption answer
      is unchanged.
- [ ] Add the Phone calendars paragraph to `docs/PRIVACY_POLICY.md` before
      the release goes live (the in-app privacy card already says it:
      `PRIVACY_CALENDAR_POINT`).
- [ ] Check **App content → Sensitive app permissions** still lists no form
      for `READ_CALENDAR` *(unverified that none exists)*.
- [ ] On a real phone, record the flow once (Settings → Phone calendars →
      disclosure → switch → permission prompt) in case a reviewer asks for
      the prominent disclosure.

## Note for 1.6.0: Phone backup

**What it does.** Files (and a card on Home), **off until set up**, only on
a paired phone that belongs to a person, never on a shared screen. The
person picks folders (Camera and Screenshots through MediaStore, others
through the system folder picker); the app then copies those files to the
**household's own Domovoi server**, one way, on Wi-Fi at home only
(`/api/phone-backup`, API_REFERENCE §3.13b; `backup/`). HEIC photos also
get a JPEG copy made on the phone (with the photo's date, camera details
and place), and a photo edited in place goes as an `-edited` copy. Before
the first backup the screen says where the files go and that **everyone in
the household can see them**. Nothing goes to Coders Farm or a third party.

**Photo locations.** New permission `ACCESS_MEDIA_LOCATION` (Android 10+).
Without it Android removes the place from the photo bytes an app reads, so
backed-up photos would lose it. It is asked once, when backup starts, after
the app's own explanation ("Keep where your photos were taken? ... It goes
only to your home server, and Domovoi never uses it to find where you
are."), with "Back up without places" as the other answer. It reads only
the place already written in a photo, never the phone's own location. The
same rule applies to Files' "upload" of a photo to the house.

**Files uploads into Pictures.** A HEIC/HEIF photo the person uploads into
the house's Pictures library (Files, "Your device", or Files' own upload)
also gets a JPEG copy made on the phone and sent beside it, to the same
server, with the same allowlisted metadata as backup's copies. Nothing new
to declare under either option.

**Partial photo access (Android 14+).** `READ_MEDIA_VISUAL_USER_SELECTED`
is declared, so a person can allow only the photos and videos they select;
backup then backs up only those and the backup screen says so. This
narrows what the app reads; nothing new to declare.

**Recommended entries.** Option A, as for every household-server path
above: **Photos and videos: not declared** (sent only to the user's own
server, which they run), and **Location: not declared** (a photo's place
goes inside the photo to the same server; the app never reads the phone's
location for this). Under Option B, Photos and videos and Approximate/
Precise location would be declared "collected, not shared, optional, app
functionality", with the same encryption caveat as calendars.

**Owner checklist (1.6.0):**

- [x] Add phone backup to `docs/PRIVACY_POLICY.md`, "What goes to your
      Domovoi server": the chosen folders' files, JPEG copies and edits,
      with the place in photos when allowed (done; also "Uploading a photo
      into Pictures", and the backup record under "What stays on the
      phone").
      The in-app privacy card says it too (`PRIVACY_BACKUP_POINT`).
- [ ] Give the policy a new "Effective" date when the release goes live.
- [ ] Check **Sensitive app permissions** lists nothing for
      `ACCESS_MEDIA_LOCATION` *(unverified)*.
- [ ] The dataSync declaration (DECLARATIONS.md §3) now also covers backup.

## Note for 1.6.0: approximate location only (2026-12-07)

Owner decision: no 1.6.0 build declares precise or background location.
The manifest keeps `ACCESS_COARSE_LOCATION` alone, for a phone chat's
"where am I"; `ManifestPermissionsTest` checks the merged manifest (the
app's and every library's) on every unit-test run. A phone chat asked the
Wi-Fi network's name now says plainly that it can't see it (Android shows
the name only with precise location) and asks for nothing.

- [ ] Re-open **Data safety**: the "Location" answer stays "not collected"
      (approximate, read on the phone, never sent). Confirm the form no
      longer mentions the Wi-Fi network's name.
- [ ] **App content → Sensitive app permissions:** no location declaration
      is filed, and none should be asked for.

## Security practices (shown on the listing)

- Data is encrypted in transit: **Yes** (as above).
- You can request that data be deleted: **Yes**.
- Committed to Play Families Policy: **No** (not a children's app; target
  audience 18+, see CONTENT_RATING.md).
- Independent security review: **No** (leave unchecked).

## When the report destination changes

`REPORT_DESTINATION` is one line. If it becomes `ReportDestination.Https(url)`:
the app itself then transmits the report, so it is definitely
**collected**: keep "Other user-generated content" and "Other app
performance data" (optional, app functionality), **drop "Email address"**
(the JSON carries none: `ReplyReportTest.theJsonHoldsExactlyTheReport`),
and update the privacy policy's "Reports" section. If it becomes `None`,
the report rows can be dropped; the lookup rows stay while phone chats can
look things up.

## Option B (maximally cautious, not recommended)

Treat the household server as the developer's: then Audio (voice or sound
recordings), Messages (chat), Photos and videos (uploads), Files and docs,
App activity (app interactions: what is played), Device or other IDs would
each be "collected, optional, app functionality". The listing would then
read as if Coders Farm receives those, which is false and would mislead
users; that is why Option A is the recommendation.
