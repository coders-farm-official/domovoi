# Domovoi for iPhone and iPad

The native Swift and SwiftUI app, next to `android/` and under the same
rules: permissive licences only (`licences/README.md`, read it before adding a
package). It has its own version (`MARKETING_VERSION` in `project.yml`,
`1.0.0` for its first App Store release) and ships on the App Store, not with
the server's GitHub releases. CI runs on every push (`.github/workflows/ci.yml`'s
`ios` job builds the app and runs the package tests).

**The Android app is the specification.** Where the two could disagree (the
cleartext rule, the token's scope, Ed25519, the satellite protocol) the Swift
test mirrors the Kotlin test case for case, and both read the same shared
fixtures: `docs/uml/satellite-fixtures.json`,
`docs/uml/spare-device-enrol-fixture.json`, `domovoi/phonemizer/golden.json`
and the core-signed identity answers.

## Install it on your own iPhone

The app isn't on the App Store yet, but you can build it from this
repository and put it on your own iPhone today. The app talks to a Domovoi
server on your home network, so set that up first (the main
[README](../README.md)).

### What you need

- **A Mac with Xcode**: a current Xcode from the Mac App Store (the project
  needs Swift 6 and the iOS 18 SDK), opened once so it finishes installing.
  Also [Homebrew](https://brew.sh) and XcodeGen: `brew install xcodegen`.
- **An iPhone on iOS 18 or later** (iPhone XS / XR and newer). An iPad works
  too, though its layouts have only been tried in the Simulator.
- **A USB cable**, or the phone already paired with the Mac over Wi-Fi.
- **An Apple ID.** A free one works, but the app stops opening after
  **7 days**, and you run the script again to renew it. A free Apple ID can
  also have only 3 such apps on a phone at a time. A paid Apple Developer
  account ($99 a year) makes a build that lasts a year.

### Once, on the Mac: your team ID

1. Open Xcode > Settings > Accounts, press **+** and add your Apple ID.
2. Select it, choose **Manage Certificates…**, press **+** and pick
   **Apple Development**. This makes the certificate that signs your builds.
3. Find your **team ID**, ten letters and digits:
   - With a paid account, it's at developer.apple.com > Account > Membership.
   - With a free Apple ID, open the **Keychain Access** app, go to My
     Certificates, double-click **Apple Development: *your name***, and
     read **Organizational Unit**. If there is more than one, use the newest.

### Once, on the iPhone: Developer Mode

Plug the phone into the Mac, unlock it and tap **Trust** when it asks about
this computer. Then, on the phone, open Settings > Privacy & Security >
**Developer Mode**, turn it on and let the phone restart. If Developer Mode
isn't listed, it appears after Xcode has seen the phone once: leave it
plugged in with Xcode open for a minute, or run the script below once.

### Build and install

```bash
git clone https://github.com/coders-farm-official/domovoi.git
cd domovoi
DOMOVOI_TEAM_ID=ABCDE12345 DOMOVOI_BUNDLE_ID=com.yourname.domovoi ios/scripts/install-on-phone.sh
```

Put your own team ID in place of `ABCDE12345`, and your own name in the
bundle ID. **Each bundle ID belongs to the first team that registers it**,
so it has to be one nobody else has used. Keep it the same every time: a
different one installs as a second, separate app. The script refuses
`com.domovoi.app`, which belongs to the App Store build.

The script pulls the latest code on the branch you have checked out
(`--no-pull` builds what you have; `--branch` picks another), builds the
app, and installs it on the phone. `ios/scripts/install-on-phone.sh --help`
lists the options. The first build takes several minutes.

### The first time it opens

iOS won't open an app from a new developer until you trust it. On the phone,
open Settings > General > **VPN & Device Management**, tap your Apple ID
under Developer App, and tap **Trust**. Then open Domovoi on your home
Wi-Fi and allow it to find devices on your local network when iOS asks: that
is how it finds the server (you can also type the server's address, such as
`http://192.168.1.20:6369`). To pair the phone, it asks for the household
token, which an admin copies from the dashboard under Settings → Phones &
browsers → Household token.

To update the app, or to renew a free Apple ID's 7 days, run the same
command again. Your pairing and settings are kept, as long as the bundle ID
stays the same.

### What works, and what isn't finished

The iPhone app follows the Android app, screen for screen. On your home
network it has the house's Home screen, music and the other players, chat
with the house, files, lists, calendars, rooms, and room mode (the phone as
a room with its own wake word, with the screen kept on). What isn't there
yet:

- **No App Store or TestFlight build.** Building it yourself is the only
  way, and with a free Apple ID that means renewing it every 7 days.
- **Away from home, only Chat.** Chat from away (1.5.0) reaches the house
  over its away onion once it is set up at home (Settings → Chat & AI →
  Chat); everything else works on your home network only.
- **No chat on the phone itself.** Chat is always answered by your server.
- **Notifications only while the app is open.** There is no push and no
  background check. Calls ring the iPhone only while the app is open or was
  just used (see "Calls" below).
- **Room mode needs the app on screen**, because iOS doesn't let an app
  keep the microphone in the background.
- **iPad layouts** have been tried in the Simulator only, and the app has
  been tested on few real iPhones so far. Please report what you find in
  the repository's issues.

## What is here

| | |
|---|---|
| `project.yml` | The whole Xcode project as YAML, for XcodeGen: targets, capabilities, Info.plist keys, the permission wording. |
| `Domovoi/` | The app: one folder per area (Home, Music, Videos, Chat, Files, Documents, Lists, Calendar, Rooms, Room mode, Settings and the rest), its icon and its privacy manifest. |
| `Domovoi/PrivacyInfo.xcprivacy` | No tracking, no collected data, and the required-reason APIs the code calls. `domovoi/tests/test_ios_store.py` checks it against the code. |
| `DomovoiTests/`, `DomovoiUITests/` | The app's own tests: the Info.plist keys pairing depends on, a launch with Apple's accessibility audit, and the Simulator UI tests that run against a throwaway "stub" server. |
| `Packages/DomovoiKit/` | The logic the screens sit on (client, pairing, identity, protocol, models, room mode), tested with `swift test`. |
| `Packages/DomovoiPhonemizer/` | Empty on purpose: the Swift port of the phonemizer has not started (its README says what it will be). |
| `scripts/` | `pkgtest.sh`, `remote.sh`, `build-sim.sh`, `test.sh`, `install-on-phone.sh`, and the owner's `release.sh` (below). |
| `store/` | The App Store listing text, review notes and questionnaire answers. |
| `licences/` | The licence rule and the per-package table. |

## Decisions the app is built on

- **iOS 18 and up**: iPhone XS / XR and later, and iPad. iPad layouts are
  tested in the Simulator only. Features that need iOS 26 hide themselves
  below it.
- **`com.domovoi.app`**, the same as Android, but only in the Release
  configuration. Debug builds carry `org.codersfarm.domovoi.dev`, or the
  `DOMOVOI_BUNDLE_ID` you give `install-on-phone.sh`, so a personal-team
  build can never register the real ID.
- **Version: three integers**, because Apple takes nothing else; TestFlight
  builds are the release candidates. Build numbers are the **YYMMDDNN**
  sequence shared with Android, and only ever go up.
- **Plain HTTP to the home network only.** ATS is asked for
  `NSAllowsLocalNetworking` plus exceptions for `.home.arpa`, `.lan`,
  `.internal` and `.home`, and the app enforces its own `CleartextPolicy` on
  top, because `NSAllowsLocalNetworking` admits public IP addresses too.
- **Chat is answered by the home server only** (and away chat). The phone
  is never a place to chat in 1.0, on any iPhone, Apple Intelligence phones
  included: one gate, `AssistantSupport.phoneChatOffered = false` (owner
  decision 2026-11-30), which every phone-place check reads, a debug build's
  fake engine included. Apple's model is not used either (owner answer Q11,
  2026-11-14: `AppleAssistantEngine` is compiled but unreachable;
  `AssistantEngineHost`).
- **No speech-recognition permission.** Apple's speech recognition is not
  used, so that prompt never appears (`DomovoiAppTests` checks the key is
  absent).
- **ONNX Runtime** (Microsoft's Swift package, pinned exactly) is the one
  external dependency, for room mode's wake word.
- **Background audio only.** Room mode is a screen-on kiosk: iOS cannot
  restart a microphone from the background.
- **No increased-memory-limit entitlement**, and no entitlements file at all.

## Friend houses

"Message and share lists with friends’ houses, house to house, with no company server in between", as Android
has it (`android/README.md`, "Friend houses"): the house inbox, a
conversation and its composer, the friends and the shared lists, in Tools
beside Lists with the inbox's unread count as its badge
(`Domovoi/FriendHouses/`, `FriendHouses*.swift` in DomovoiKit).

- **Shown only when the server says it is on:** `GET /api/friend-houses`
  answers 2xx with `status` on, starting, stopped or error. Off,
  unavailable, a garbled answer, 401, 403, 404 and 501 hide it on every
  launcher; no answer, a 429 or a 5xx keep the last verdict; this read never
  raises the pairing screen. Read at start, on a server or token change, on
  reconnect, on coming back to the app and every minute while it is open
  (`FriendHousesGate`).
- **Admin-only things are words, never controls.** A 403 from any call says
  "Only an admin can do that, on the dashboard."; a 400 or 404 shows the
  server's `detail` as written.
- **Notifications** follow each friend's alert level (`inbox`: the badge
  only; `sender`: "A message from <name>"; `read`: the name and the text,
  cut to about 200 characters, control characters out). **Only while the app
  is open:** the iPhone app has no background check (its background modes
  are `audio` and phone backup's `processing`, and there is no push and
  nothing hosted), so the check runs at
  each of the gate's reads, and the Friends tab says so. The first look at a
  server is a baseline, not a notification.
- **Photos and files from friends (1.6.0):** a Shares tab, only on a
  server whose status carries `shares_unread`: offers with Accept, Decline
  and Later (and the admin's "allow this sender" tick where the server asks
  for it), everything in and out with its sentence, progress, Cancel where
  `can_cancel`, and the data-cap line; opening the tab marks new arrivals
  seen. Shares notify by the same polling, with the event's `text` and
  nothing else (`FriendHouseShares.swift`). Received photos say "From
  <friend>" and offer a deliberate "Make my own copy", never "Send to a
  friend"; received files carry a "From <friend>" badge and the same copy
  in the row's menu. "Send to a friend" is on a photo's details, only where
  `/shares/available` says this phone may share; files are view-and-accept
  only. The status's notice (a friend house that removed this one, a friend
  file closed) shows above the tabs until someone dismisses it.
- **Hostile text:** every name, body, title and `last_error` comes from
  another house and is drawn with `Text(verbatim:)` only (no Markdown, no
  links, no previews, line breaks kept), never logged, and never in a URL: a
  path carries only the checked 64-hex house key and numbers.
  `domovoi/tests/test_ios_source_rules.py` holds the folder to it.

## Kids' room listen-in

A parent's or an admin's phone hears a kids' room and can talk back, 30
minutes at a time (1.6.0; docs/API_REFERENCE.md §3.13c; `KidsListen*.swift`
in DomovoiKit, `Domovoi/KidsListen/`).

- **Rooms → Listen in** lists the rooms `GET /api/kids-rooms/mine` gives this
  phone. A room only the admin signed in here may listen to is read with the
  admin's Bearer and is the only one whose socket carries it.
- **Face ID or the passcode before every start** (`DeviceOwnerCheck`, a fresh
  `LAContext` each time); a phone with no passcode can't listen. Nothing opens
  before it says yes. Never automatic: no auto-start, no reconnect, and
  **Renew** is a tap (`listen_renew` is never sent on a timer).
- The socket is `WS /v1/kids-listen/{room}` on the core's port, with the
  household token and this phone's device key: the one place the device key
  goes to another port, only on an upgrade the app built, to the active
  server's own host (`DeviceKeyRoutes.kidsListenSocket`). Talk-back starts
  muted.
- **The indicator**: there is no Live Activity, so a red banner sits above
  every screen while it runs ("Listening to Nursery · 28:40 left", with
  End); in the background iOS shows its own microphone indicator. Ending
  while the screen is hidden says why in a toast. A change of server or
  owner, or leaving the home workspace, ends it.
- `listen_stopped` shows the house's `detail` as written; every refusal code
  has words (`KidsListenStrings.refusal`). A drop-in refused with
  `kids_room` says "<Room> is a kids' room. Only its parents or an admin can
  listen in, from the Listen in screen."
- The **listen log** is under the card for adults; a 403 hides it.
- **A room-mode iPhone** (the kids' room) shows a red "Sam is listening"
  ("Someone is listening") over everything from `dropin_start` with
  `listen_in: true` until `dropin_end` or the socket closes, with nothing to
  dismiss it; the status line reads "Listening in: Sam", and the idle dim
  waits. It never declared `listen_light`.

## Phone backup

Copies this phone's photos and videos, and folders the person picks, to the
house, one way only (1.6.0; API_REFERENCE §3.13b, `PhoneBackup*.swift` in
DomovoiKit, `Domovoi/PhoneBackup/`). Photos land in Pictures and videos in
Videos, under `Phone backups/<person>/<phone>/`.

- **Where:** "Back up this phone" in Files, and a card on Home. Only a paired
  phone that is a person's own backs up; a shared screen, a phone that is
  nobody's and a room are told why (`shared_screen`, `no_owner`).
- **Before the first backup** the screen shows the house's space and the
  phone's, what there is to back up, the limit used and left, both
  destinations, and that the household can see what is backed up.
- **What goes:** the Photos library (folder key `ios-photos`), each asset's
  original **picked by type** (`.photo` / `.video`, never the first resource),
  at `<year>/<file name>`; and picked folders as they are. Every file is
  hashed; `/check` goes in batches of at most 500, at most 4 uploads are open,
  an upload resumes from `received`, and `finish` puts it in place.
  `limit_reached` and `house_full` stop the backup with the house's words;
  `slow_down` and `too_many_uploads` wait for `Retry-After`; `bad_name`,
  `too_big` and `no_videos_folder` skip the file and list it.
- **HEIC, HEIF and ProRAW** get a JPEG copy beside the original
  (`IMG_1.HEIC` + `IMG_1.jpg`; the house pairs them by name): ImageIO, at most
  4096 px, upright, sRGB, quality 0.85, dates and place kept, nothing else.
  ProRAW falls back to `CIRAWFilter` if ImageIO can't render it (neither tried
  on a real ProRAW file yet). One at a time, never during a room's voice turn,
  never made twice (the phone's ledger). AVIF goes as it is.
- **Edits:** the latest edit of a photo goes as `<stem>-edited.jpg`, replacing
  the previous one on the house (`replaces_sha256`); a Revert removes it. An
  edit is told apart from a favourite by the hash of its edit recipe. A
  removal the house answers `no_file` or `no_folder` (nothing of this phone's
  is there) just clears the phone's record.
- **Files uploads into Pictures** (Files › "Your device", into Pictures or a
  folder in it) send the same JPEG copy beside a HEIC, HEIF or ProRAW, and a
  library photo's latest edit as `<stem>-edited.jpg`, with backup's names
  and fallback (`PhoneUploadCompanions`), built on the name the photo got
  on the house. It is a one-off copy: nothing is replaced later. Other
  libraries get the file as it is.
- **When:** at home only (away it says "paused until home"), when the person
  asks, when the app comes to the front, and in an opportunistic background
  task (`processing`, `com.domovoi.app.phone-backup`): "Backed up when the
  phone lets the app run." Copies are made reliably only while the app is
  open. Deleting on the phone never deletes on the house.

## Away chat

Chat with your house when the phone is away from home (1.5.0), over Tor to
the house's own away onion, with the same chats and answers as at home
(`Away*.swift` in DomovoiKit, `Domovoi/Chat/AwayChatView.swift`). The wire is
Main's AWAY-CHAT-WIRE v1; the house's side is `domovoi/away/`.

- **Set up at home only**: when someone claims their profile on the phone
  ("this is me", "this phone belongs to") and right after pairing, the app
  offers it ("Chat with your house when you're away? You can turn this off
  any time.", Yes / Not now), but only at home and only when
  `GET /api/away/status` says the house has it on; Settings → Chat & AI →
  Chat has it for everyone else. Turning it off away from home (this phone's
  own settings) sends `away.leave` over the Noise channel and wipes the keys
  once the house has removed the phone. Two X25519
  keys (Tor client authorization, Noise static) are made on the phone; the
  private halves stay in the Keychain, `WhenUnlockedThisDeviceOnly`, never
  synchronised, and are wiped when it is turned off, the server is forgotten
  or switched, the household token for that server is forgotten or replaced
  ("forget the token" turns it off at the house first), the person chooses
  "Start fresh on this phone", or the house says it isn't enrolled any more.
- **A private chat belongs to the device AND the person it was made under.**
  "This is me", "not me" and a re-claim never touch the device id, the
  device key or the away keys. A registration the house answers with
  `device_key_ok: false` keeps the id and the key and says "This phone needs
  an admin to reconnect it to its chats."; only "Start fresh on this phone"
  (behind a confirm) or forgetting the server starts over under a new id.
  Registration sends the claim key this phone holds, which the house needs
  before it mints a claimed row's first device key. When the answer carries
  `device_key_pending`, the phone says why and offers to ask the person's
  devices (or an admin) to confirm it (`kind: "device_key"`); the key that
  ask is handed is kept apart, inactive, in its own Keychain service, and
  becomes the phone's device key only after the yes.
- **Claim approval** (1.5.0, `ClaimModel`). "This is me" for a person
  another device holds offers "Ask <Name>'s devices" (and "Sign in as
  admin"): the ask is read every 3 s and on `claim_request_answered`, and a
  yes is collected once, stored as after "This is me". A phone that is a
  person's, holding its device key, shows "A phone wants to be <Name>'s
  too: … Is it yours?" from `claim_request`. Home shows "Who's using this
  phone?" on a paired phone that is nobody's; its "Not now" hides it for 7
  days on this phone, and goes when the phone stops being someone's. The
  cat on it moves now and then, never in a loop, and is still under Reduce
  Motion.
- **Someone waiting for an admin** (1.5.1, `ClaimWaiting.swift`). A
  "Someone new" ask waits days (up to 7), and the asker's line has no
  deadline; it is read every 3 s for 2 minutes, then every 30 s, then every
  60 s after 30 minutes, and at once on `claim_request_answered`. After every
  registration the phone reads its own open ask back (`GET
  /api/devices/{id}/claim-requests`, with its device key) and reads it at
  once, which collects a yes that came while the app was closed. `GET
  /api/claim-requests/waiting` (a count and a time, never who) is read after
  registering, on every `claim_request`, on coming back to the app and once
  a minute while someone waits. With no admin signed in here, the notices
  above every screen say "Someone is waiting for an admin to say yes. Sign
  in as admin to see who." with "sign in" (Face ID for today's grant, else
  Settings for the password) and "Dismiss" (hidden until a newer ask). An
  **admin phone** (signed in as admin, today's grant kept, or signed in at
  that house since without signing out: the mark outlives the hour, and goes
  with a sign-out, a change of owner, room mode, a new pin or forgetting the
  server; never a shared screen or a room) gets
  one notification per newest ask, "Someone is waiting for an admin to say
  yes.", remembered per server across launches and taken back when nobody
  waits (with notifications off nothing is recorded, so it posts once they
  are on); its tap opens the admin sign-in, then the approvals: an admin
  signed in here sees every waiting ask (`GET /api/admin/claim-requests`)
  and answers it as the admin. Only while the app runs, as every
  notification here: there is no background check. Settings says under its
  title whose phone this is, as the dashboard's sidebar does: the person's
  name over "admin", "admin (view only)" (kept today, not open) or "not
  signed in as admin · sign in"; "Shared screen";
  or, for a phone that is nobody's, "Not signed in" / "Admin" and "who’s
  using this?" (Home's card again, its "Not now" cleared).
- **An admin prompt in place of a dead end** (1.5.1, `ClaimAdminPrompt.swift`).
  A claim the house refuses for want of an admin ("only that phone or
  browser itself, or an admin, can change whose it is", `claim_needs_admin`)
  offers "Sign in as admin" in place: Face ID for today's grant, else
  Settings → Admin on this phone, and the claim goes again, as the admin,
  once that sign-in lands at the same house (within ten minutes). So does
  clearing someone's listening history, then its usual confirm; an
  `admin_only` approval card offers the sign-in beside No, and the profile's
  "or sign in as admin on this phone" line carries the button. A shared
  screen or a room shows the refusal only. The keyed-device refusal
  (`device_key_missing`) names its cause where the phone knows it: a
  Keychain that didn't answer ("Try again"), or a key the house said it
  doesn't know ("Ask an admin"). Otherwise, with the house's `update_app`
  (or `app_update_required`), it says "Update the Domovoi app to do this.",
  with no link (this app has no store page yet), and offers the admin
  sign-in.
- **Caches keyed by who asks are cleared at once** (``PersonScope``): the
  chat lists, the open conversation and away chat's state when the asking
  device moves (server, pinned key, household token, device id or key,
  shared screen, admin grant), and person-scoped answers when whose phone it
  is moves (a claim from any screen, or the house's `device_owner_changed`).
  A request started under the old identity is dropped when it lands.
- **A change of owner leaves nothing of the previous owner on the phone**
  (``PersonLeftovers``). Behind the blocking screen, at that server: the
  "listening as" pick they made goes (the listener follows the new owner),
  so do the chats they pinned and the phone's audiobook places (one place
  per book, not per listener, so it would show their listening and be sent
  into the next listener's row; their places on the house stay there).
  The admin sign-in ends too, the hour's session and the day's grant (owner
  decision), unless the phone was nobody's. The same blocking refresh runs
  however the owner moves: a claim or "not me", the house's
  `device_owner_changed` naming another owner, a registration answering
  another owner or a shared screen, or "Start fresh on this phone".
  Every path a person takes to move the owner away from someone ("not me",
  claiming the phone for someone else from People, the clear dialog or
  Settings' "This phone belongs to", "Start fresh") is warned first; a first
  claim of a nobody's phone is not. Kept: the listening-history outbox (each
  row names its listener and is only sent, never shown). The warning's
  "Keep" / "Delete" / "Cancel" question about chats kept only on the phone
  (`ShellModel.asksAboutPhoneChats`) is asked only when there are any, so it
  never shows in 1.0, where the phone is never a place to chat; it is kept
  for when it is. A change nobody at the phone made never deletes them.
- **A reinstall starts away chat over.** Deleting the app leaves its
  Keychain items, so the first launch of an install (no mark in
  `UserDefaults`) wipes away chat's keys before anything reads them. The
  device key, the claim keys and the household token are left as they are.
- **The house signs what it enrolled** (R7-TOR-1, ``AwaySigned``): the
  enrolment and the status answer over plain LAN HTTP, so each call sends a
  fresh challenge and the app believes only a document signed by the server
  identity it pinned at pairing (never the key the answer carries), over that
  challenge, echoing the two keys this phone made and its device id. The
  signed onion, port and house key are the ones kept. Anything else keeps
  nothing ("Away chat couldn't be set up safely. Try again at home."); when
  the house signed keys that aren't this phone's it is also asked to drop
  them, and Settings offers "Try again". At home the signed status is asked
  once per run: keys that aren't this phone's are dropped and away chat is
  set up again ("Away chat was set up again for this phone."); an unsigned or
  unverifiable status is "not checked", asked again next time, never a reason
  to set up again. An enrolment that lands after the keys were wiped (the
  server forgotten, a start-over) is not kept.
- **Tor runs only while the chat screen is open and the phone is away** (the
  shell's out-of-reach screen), never in the background, and stops shortly
  after the chat closes (``AwayChatController``). At home chat is today's
  path. Start, open and stop of the engine are serialised, and a new session
  opens nothing until the previous one's stop has finished. Any onion state
  but `ready` ("starting", "publishing", or one this build doesn't know) is
  "Your house is getting ready. This can take a minute or two.", and the
  chat keeps connecting. Tor's folders are never in a backup (the cache is
  under Caches) and the client-authorization file never outlives a launch.
- **What the chat says**: one sentence per refusal code, shared with
  Android (busy, rate, unavailable, internal, ai_off); a send the house never
  answered is marked "Not sent. Tap to retry" under the message, and the
  retry reuses its `client_id`. `retry_after` and HOUSE_HELLO's
  `max_picture` are honoured. With the house's AI off, chat keeps its box
  and says so at the top; Yes / No buttons go under a reply that asks
  (`stats.yes_no`). A "May I look this up online?" card gets its Allow
  once / Allow in this chat / Not now from away on a house whose history
  says `lookup_cards` (1.6.0, `chat.lookup`, its reply streamed like a
  send's); on an older house it says that looking things up works at home.
- **The engine** is Arti 2.9.0, from the shared Rust crate
  `native/domovoi-tor` (Android's too), linked in as
  `DomovoiTor.xcframework` (its `build-ios.sh` builds it, reproducibly;
  about 4.8 MB of the arm64 binary). Not in git: the local package
  `Vendor/domovoi-tor` downloads it from the domovoi-models release and
  checks its SHA-256 (`Vendor/README.md`; `DOMOVOI_TOR_XCFRAMEWORK` builds
  against a local build instead, for Debug only: SwiftPM checks no checksum
  for a local path, so the app's "Check the Tor library" build phase,
  `scripts/check-tor-binary.sh`, fails a Release build when the variable is
  set, and fails it unless the `libdomovoi_tor.a` it linked hashes to its
  line in `Vendor/domovoi-tor/SHA256SUMS`; a Debug build gets a warning.
  `release.sh` refuses the variable before it archives). ``DomovoiTorEngine`` is its
  three C calls and ``EngineAwayTransport`` runs it; that is what
  ``AwayTransports/forApp()`` returns. A DEBUG build launched with
  `-domovoi-away-direct 127.0.0.1:PORT` talks plain TCP to a loopback house
  instead.
- **Noise** is `Noise_IK_25519_ChaChaPoly_SHA256` on CryptoKit, checked
  against cacophony's vector and bytes the house's own `noise.py` wrote
  (`scripts/make-away-noise-fixture.py`).
- **End to end against a real house**: `scripts/away_loopback_house.py` serves
  the dashboard API and the real away listener on loopback (it says how), and
  `AwayLoopbackE2ETests` enrols ("publishing", then ready), chats, sends a
  picture, resends a send cut off before its answer, meets ERR busy, ERR
  rate and AI off, answers a yes/no question, is cut off by a turn-off and
  leaves from away, over the direct transport. `AwayTorE2ETests` does it over real
  Tor on a Simulator (`xcodebuild test` with
  `TEST_RUNNER_AWAY_TOR_E2E_HOUSE`), against a maintainer's house behind a C
  tor onion with client authorization; it says what it needs.

## Calls

"Domovoi, call Mom" rings Mom's phones (1.6.0, phase C1; the contract is
`docs/API_REFERENCE.md` §3.13d). `Calls*.swift` in DomovoiKit,
`Domovoi/Calls/` in the app.

- **Turned on per phone**: Settings → Household → Phones & browsers → Calls,
  "Ring this phone at home". It makes an Ed25519 ring key (CryptoKit
  `Curve25519.Signing`), keeps the private half in the Keychain next to the
  device key (this-device-only, never synchronised), and registers the
  public half with `POST /api/calls/ring-key`, at home and only after the
  house proved the identity this phone pinned. The answer's fingerprint must
  be that pin, and the pin is what is signed, never an answer's.
- **The ringing line** (`WS /v1/calls/listen` on the core's port) opens only
  after the same proof, with an upgrade that carries both the household
  token and the device key (``CallsModel/mintedRequest``). The phone signs
  the house's challenge within 10 seconds. A failed proof is never retried
  with the same key: `4401 ring_key_proof` registers a fresh key once,
  `4401 too_many_tries` (five bad signatures in ten minutes) says so and
  waits the ten minutes. A phone in room mode closes its line.
- **When it rings**: while the app is open, and for the short time iOS lets
  it run after it leaves the screen (about half a minute,
  `beginBackgroundTask`). Never when it is closed: there is no push server,
  ever (owner decision). The system's call screen (CallKit) shows the call
  while the app runs; where CallKit won't, the app's own card rings, and a
  notification says who is calling. A missed call is a notification. The
  app never answers by itself: Answer goes only from a person's tap.
- **An answered call** opens `WS /v1/calls/{call_id}/audio` (its own proof,
  over the call id) and then speaks the drop-in's PCM wire through the
  drop-in audio layer; nothing goes up before the house says the call
  started.
- **No ringing while away.** Android's "Ring this phone when I'm away" (C2b)
  keeps the away link open in a foreground service; iOS has no such thing.
- **Calls from away (C2/C3).** The signalling (`AwayCalls.swift`: the
  seven `call.*` requests on the away link, their answers and events, the
  house's candidate filter, the direct link's psk, the packet format), the
  engine (`AwayCallsModel.swift`: calling a room from the open app with
  `call.start`, answering a room's ring while the app runs with
  `call.listen`, `call.media`, `call.result`, hang-up, every error's
  `detail` shown as written, "Future-proof" only when the house says so
  and the link mixed the psk in, CallKit shared with C1), the audio
  (`AwayCallSession.swift`: `call.js`'s rules, 20 ms Opus frames up, a
  jitter buffer with FEC and concealment down) and the screens (a Call
  button per room on the away screen, remembered from home; the in-call
  screen with mute, speaker and hang up). The direct link and the codec are
  `native/domovoi-calls` (`ios/Vendor/domovoi-calls`, module
  `DomovoiCallsFFI`) behind `DirectCallMedia`, bound in
  `DirectCallNative.swift`. **Shown only in a build that links it:**
  `AwayCallGate.phoneCarriesAudio` is `DirectCallNative.available`. A normal
  build links it: SwiftPM fetches the published `domovoi-calls-1.0.2`
  release and checks its checksum. A local build instead (Debug only):
  `export DOMOVOI_CALLS_XCFRAMEWORK=../../../native/domovoi-calls/target/ios/DomovoiCalls.xcframework.zip`
  after `native/domovoi-calls/build-ios.sh` (`ios/Vendor/README.md`). With
  it, the Tor engine also runs while the app is on screen away from home and
  the house's signed status says `"calls": 1` (for `call.listen`), not only
  while chat is open, and stays up in the background during a call. STUN is
  asked only of a server the same house listed in an answer that allowed
  outside lookups: `call.listen`'s, so even the first call carries the
  phone's internet address, or else an earlier `call.media`'s. The lookups
  run from the call's own socket as the call starts, since that socket's
  mapping is the address the house needs.
- **No `voip` background mode.** Without PushKit it buys nothing on current
  iOS, and App Review asks why an app declares it. The one background mode
  stays `audio`, which carries an answered call off the screen.

### What ringing with the app closed would take

Apple's **Local Push Connectivity** (`NEAppPushProvider`) is the one way an
iPhone app may hold a line on a named Wi-Fi network while it is closed, and
ring through CallKit from it, with no push server. It isn't built, because it
needs:

1. Apple's `com.apple.developer.networking.networkextension` entitlement with
   the `app-push-provider` value, requested from Apple by the team that owns
   `com.domovoi.app` (the Coders Farm team, which doesn't exist yet) and
   granted case by case; a personal team can't have it.
2. A new app extension target (an `NEAppPushProvider` subclass) and an app
   group the two share, for the ring key and the device key.
3. An `NEAppPushManager` the app configures with the home Wi-Fi's name
   (`matchSSIDs`), which needs the location permission to read the SSID.
4. The extension holds the line and signs the proof itself; a ring is
   handed to the app with `reportIncomingCall(userInfo:)`, which wakes it
   for CallKit.

## Building and testing

The maintainers' Mac only builds and tests; the code is written and committed
elsewhere, as for the rest of the repo.

- **CI** (the `ios` job in `.github/workflows/ci.yml`, on every push that
  touches `ios/`): runs DomovoiKit's package tests on macOS, builds
  DomovoiPhonemizer, and compiles the app and its UI-test target for the
  Simulator, unsigned. Nothing there signs anything or holds a secret.
- **`scripts/pkgtest.sh`** runs the same package tests on the Mac in about a
  minute, with no Simulator. It pushes your current commit to a bare
  repository on the Mac over SSH (never through GitHub) and tests HEAD, so
  commit first. It reads the Mac's address from `DOMOVOI_MAC_HOST`, the same
  variables `remote.sh` uses, and the git remote `mac` by default.

  ```
  ios/scripts/pkgtest.sh                 # every package
  ios/scripts/pkgtest.sh DomovoiKit      # one package
  ios/scripts/pkgtest.sh --lines 400     # more of the run's output
  ```

- **`scripts/test.sh`** (through `scripts/remote.sh`, as the Mac's build
  user) also builds the app and runs the unit and UI tests on a Simulator with
  `CODE_SIGNING_ALLOWED=NO`; `--packages-only` runs only `swift test`. Every
  screen gets Apple's accessibility audit (`performAccessibilityAudit`), the
  twin of Android's TalkBack scan. The stub server the UI tests use is part of
  the maintainers' test tooling, which lives outside this repository.
- A Simulator test that needs a throwaway server reaches it through
  `remote.sh --forward PORT`, which allows ports 6600–6699 only and refuses
  6369, 6370, 6432 and 11434 outright, so a live Domovoi is never reachable
  from the build user.
- Builds and `swift test` work over SSH with nobody logged in, but the
  **Simulator and UI tests need the build user logged in at the Mac's
  screen** (fast user switching keeps it so). Everything runs under
  `caffeinate`, `nice` and `taskpolicy -b`, and the Simulator is shut down at
  the end, so the Mac's other users aren't slowed down.

## Who does what on the Mac

| | Build user, over SSH | The owner, in his own Mac account |
|---|---|---|
| `swift test` for the packages | yes | — |
| Simulator builds and tests, screenshots | yes | — |
| Apple ID, certificates, provisioning profiles | **never** | yes |
| A build on a real iPhone | **never** | `scripts/install-on-phone.sh` |
| Archives, App Store Connect, TestFlight, releases | **never** | yes |

Signing, and every decision that reaches Apple, is the owner's. No agent holds
a certificate, a profile, an Apple ID or an App Store Connect key, and nothing
here signs over SSH (it fails on a locked keychain anyway,
`errSecInternalComponent`). The build user is a Standard (non-admin) macOS
account with **no Apple ID**, reachable only by key, with "allow full disk
access for remote users" off.

## Releasing

Releases are the owner's, on the Mac, in his own account, with his own
keychain. No agent runs `release.sh`.

```
cd ~/domovoi && ios/scripts/release.sh            # archive, export an .ipa
cd ~/domovoi && ios/scripts/release.sh --upload   # archive, send to App Store Connect
```

- **The team** comes from `DOMOVOI_TEAM_ID`, or from a line
  `DOMOVOI_TEAM_ID=...` in `ios/release.local`, which is in `.gitignore`.
- **It refuses** a dirty tree, a `MARKETING_VERSION` that is not three
  integers, and a build number that is not a YYMMDDNN above every one used so
  far (`android/release.json`, `android/app/build.gradle.kts`,
  `ios/project.yml` and the Mac's own last release). Without `--build` it
  takes today and the next counter.
- **The version is the iPhone's own**; it does not follow Android's
  versionName or the server's version.
- It runs `xcodegen generate`, archives Release (`com.domovoi.app`), checks the
  archive's version, build, bundle id and privacy manifest, and exports with
  `scripts/ExportOptions.plist` (App Store Connect). Then it writes the build
  number into `project.yml` and prints the steps left by hand: upload, commit
  the build number, TestFlight, and the store page.
- **The store page** is `store/`: `details.txt` says which file goes in which
  App Store Connect field; `REVIEW-NOTES.txt` is for App Review;
  `APP-PRIVACY-ANSWERS.md` holds the App Privacy, export-compliance and
  age-rating answers. `domovoi/tests/test_ios_store.py` keeps every text
  inside its limit.
- **The icon** is `Domovoi/Assets.xcassets/AppIcon.appiconset`, made by
  `scripts/make_app_icon.py` from `docs/assets/domovoi-icon.png`
  (`--check` says whether the PNGs have drifted).
