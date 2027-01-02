<!--
The words of Domovoi's user manual: the dashboard's #manual page and the
Android app's manual. This is the SOURCE. The product reads
web/static/manual-content.json, which `python scripts/manual/build_manual.py`
makes from this file and the map in that script (topics, pieces,
subtitles, search words, routes, and which handler each "try saying"
phrase reaches). Edit here, run the script, commit both;
domovoi/tests/test_manual_content.py fails while they disagree.

How to write it:
- "## Topic" and "### Piece" headings must match the map in build_manual.py,
  in its order. A topic holds at most 7 pieces: grow the manual by adding
  topics, not by packing pieces.
- Links: [Settings → Voice → Voices](#settings/voices) opens a route (ROUTES
  in the script); [Your rooms](#node:rooms) opens another page of the
  manual; [More detail](docs/FAQ.md#anchor) is a doc on GitHub, for the
  version the server runs. Settings paths name the group (Settings, then
  Chat & AI, then Models).
- *(admin)* and *(Preview)* become pills. {wake} is the wake word the
  household's rooms answer to (live); [live slot: name] is filled from the
  server.
- A paragraph or bullet starting **App:** shows only in the app,
  **Dashboard:** only on the dashboard.
- Every "try saying" phrase needs an entry in PHRASES in the script, and is
  a room phrase: the router test routes it. Typed chat examples go under a
  plain bold line ("**In a chat, type**"), never under "Try saying".
- {{name}} on a line of its own is replaced by "### name" from a Snippets
  section at the end (none today: add "## Snippets" back for copy that
  waits on other work).
-->

# Domovoi user manual

## Start here

**Domovoi is your home's own computer system.** It runs on a computer in
your house, the Domovoi server. Your music, videos, books and files live
there, and play in every room and on your phone. Small speakers with
microphones put it in every room, so you can talk to it. AI chat is there
if you want it, and it runs at home too. Your voice never leaves your home
network.

**Three ways to use it**

- **Talk to a room.** Say {wake}, then what you want: "set a timer for 10
  minutes." Your household can also train a word of its own: see [Wake
  word and greeting](#node:wake-word).
- **The dashboard.** Open it in any browser on your Wi-Fi: type
  `domovoi.local`. If that doesn't open, use the address whoever set up
  Domovoi gave you (it ends in `:6369`). The top of the dashboard shows
  the easiest address to give someone else: click it to copy it. You can
  manage music, files, chat, people and settings there.
- **The Domovoi app** on Android phones. It has the everyday pages, a
  music player and Chat. With no server in reach it still plays the
  phone's own music, and a chat on the phone can run on the phone itself.

[live slot: wake-word]

**Try saying**

- "set a timer for 10 minutes"
- "what's the weather tomorrow" (checks online, if you allow it)
- "play some jazz in the kitchen"
- "tell everyone dinner's ready"

**Getting set up** (a checklist; each line ticks itself when it's done)

1. **Claim the admin account** *(admin)*: the welcome that opens on a new
   Domovoi's dashboard asks for it (or [Settings → System → Advanced](#settings/advanced),
   **set up admin**). Type the 8-word setup code and choose a password.
   Where the code is: the Windows installer shows it on its last page; on
   a Mac the Domovoi Setup window shows it (closed it? click the Domovoi
   cat in the menu bar, **Repair or Uninstall Domovoi...**, then **Show
   Setup Code...**); on Linux the installer shows it, with a QR code, when
   you run it at a terminal, and it is also in a file on the server. Then keep the household token it shows: every phone and
   browser asks for it once. [More detail](README.md#2-claim-the-admin-account)
2. **Answer the internet question**: Yes, Sometimes or No. You can change
   it later in [Settings → Privacy → Internet](#settings/internet).
3. **Set up your first room** and its satellite, the device that listens
   there: [Settings → Household → Rooms](#settings/rooms).
   See [A Raspberry Pi room](#node:pi-room).
4. **Say the wake word** in that room: {wake}, then "what time is it?"
5. **Introduce yourself** in that room: "my name is …", then spell it and
   count to ten when asked.
6. **Add your music**: [Music](#music), **Upload**, or copy files into the
   server's music folder.
7. **Put the app on your phones**: [Settings → Household → Phones &
   browsers → Get the Domovoi app](#settings/phones-and-browsers).

---

## How it works

**Intro:** The satellite in a room hears you and the server thinks. The answer plays in the
room you're in. Everything runs on machines in your home.

### Hears

The wake word is heard by the room's satellite: a Raspberry Pi, a spare
computer, or a phone in room mode. Nothing is sent until it hears it.
Then the satellite streams what you say to the server over your home network.
There, **Whisper** turns it into text.

- On a server set up by the installer (Linux script or Windows), Whisper
  runs on the processor, with its small English model.
- A server set up by hand can run Whisper on an NVIDIA graphics card
  instead.

[More detail](docs/CPU_HOST.md#the-short-version)

### Thinks

Most commands ("set a timer", "pause the music") are recognised instantly,
with no AI model. When a command isn't, a **routing model** picks the
right feature. Open questions go to an **answer model**, and pictures in
chat go to a **vision model**. All of them run on the server, through
Ollama.

| | Server with 24 GB of memory or more | Smaller server |
|---|---|---|
| Routing | Qwen3 8B | Qwen3 4B |
| Answers | Llama 3.2 3B | Llama 3.2 3B |
| Pictures | Qwen3-VL 2B | Qwen3-VL 2B |

Those are what the installers pick. A server set up by hand starts with
Qwen2.5 14B for routing.

An NVIDIA graphics card makes them faster: Ollama uses it by itself, on
Linux and on Windows. An admin can change models in [Settings → Chat & AI
→ Models](#settings/models). [More detail](docs/CPU_HOST.md)

**The AI engine.** Ollama runs the AI models. Domovoi's own updates leave it
as it is. When there is a newer version this Domovoi has checked, [Settings →
Chat & AI → Models](#settings/models) says so and an admin presses **Update**:
about 2 GB comes down (about 200 MB on a Mac) while the old one keeps answering, it waits for a reply
or a model download to finish (at most 10 minutes), then voice answers pause for about a minute.
On a Mac, one still going after 10 minutes stops the update instead, and you try
again later. If it fails, the old one keeps running and you can try again. With "No" under
Internet, the button appears only when an offline kit has brought the file. On
a Mac the Mac's own helper does it, with nobody needing to be signed in; a Domovoi
update leaves Domovoi's own Ollama as it is, and with "No" under Internet a Mac has no
button. [Settings → System →
About & updates](#settings/about) shows the version in use.

**Your own model server.** Domovoi normally runs its models with Ollama.
An admin can point it at another server instead, one that speaks the
OpenAI API, under **Where the AI runs** on the same page: type its
address (and key, if it has one), press **test connection**, pick the
models and save. What you say and type then goes to that server; for
a server on another computer or on the internet the page says so and asks
before it saves (one on this computer asks nothing). A model that isn't Ollama on this computer
can only start simple things (timers, reminders, lists, music and the like);
say the usual phrases for everything else. Domovoi believes what a server
says about where its models run: a gateway or relay at home that passes
requests on to the internet counts as at home, photos included, even with
your internet answer No. A name with a dot in it counts as the internet, even
for a computer in your house, unless it ends in `.local`, `.lan` or the like.
So does a name with accented or other non-English letters.

**A model on the internet waits for your yes.** Nothing is sent to it until
an admin agrees, even one the house was using before an update. Until then
rooms and chat say an admin needs to agree on the dashboard; timers, music
and other direct commands keep working. Agree on Home, Health or the Models
page, or pick a model that runs at home. What you have agreed to is listed
there, with **stop using this** to take it back. If you agreed while the model's
server didn't answer, Domovoi checks again when it does, and asks once more if
the server can't say where the model runs. While the model that works
out commands is waiting, say the usual phrases: a loosely worded request is
answered with "an admin needs to agree". Chat voice mode never uses a model
on the internet, and needs a local Ollama memory model (the default).

**AI chat and questions are optional.** The installers ask whether to
include them, and an admin can turn them off or on at any time under **AI
chat and questions** in [Settings → Chat & AI → Models](#settings/models).
Off, no routing, answer or vision model is used: voice commands still work
on their usual phrases, and so do speech recognition, the voices and the
wake word. See [When AI is off](#node:ai-off).

### Speaks

Replies are spoken on the server, in one of three voices: **Kristin** (the
default), **Norman** or **Linda**. Each room plays the reply through its
own speaker. If a voice is missing, a plain system voice speaks instead,
so Domovoi is never silent. See [Domovoi's voice](#node:voice).

[More detail](docs/FAQ.md#which-voice-does-domovoi-speak-with-and-can-i-fix-how-it-says-a-word)

### Remembers

A database on the server keeps everything: settings, people, timers,
conversations and play history. See [What's kept](#node:kept) for how long
each is kept.

[More detail](docs/FAQ.md#where-is-my-data)

### Plays

Every room gets its own music player on the server. It streams to that
room's speaker, so two rooms can play different things at once. Your
music, videos, pictures and documents stay in ordinary folders on the
server.

[More detail](docs/FAQ.md#what-music-sources-exist-out-of-the-box)

### The server

One computer that stays on. Either:

- **Linux** (Ubuntu 26.04: one script installs everything), or
- **a Windows 11 PC** with the Windows installer, which puts
  the same Linux server inside Windows, out of sight.

On a Windows PC:

- It needs Windows 11 version 22H2 or later (Intel or AMD, not Arm), 16 GB
  of memory, 40 GB free on the C: drive, virtualization turned on in the
  PC's firmware, and Smart App Control off. Windows 10 can't be the server,
  but a Windows 10 PC can be a room.
  [Check them here](docs/WINDOWS_HOST.md#which-pcs).
- With 16 GB of memory it gets the smaller models; with 32 GB, the
  standard ones and wake-word training.
- Whisper always runs on the processor there.
- Setup asks how much memory Domovoi may use: "up to X GB of your Y GB",
  from 8 GB to the PC's memory minus 4 GB. Less leaves more for the rest
  of the PC, but Domovoi may answer more slowly, answers fewer requests
  at once, and larger AI models may not fit. Task Manager shows it as
  **VmmemWSL**. Change it later with the tray icon's **Memory** item, or
  in [Settings → System → Health](#settings/health) → **This PC**. A new
  size applies when Domovoi restarts. The limit isn't taken up front: at
  rest Domovoi usually uses much less, because the AI models are loaded
  only while your household talks to it (see **Memory use** below).

A graphics card is optional everywhere. [More detail](docs/WINDOWS_HOST.md#which-pcs)

### Dashboard and app

- The **dashboard** is the web page where you manage everything. It's the
  only place to install plugins and change server settings.
- The **app** brings the everyday pages to your phone, with its own music
  player and Chat. Chat holds your chats on the home server and chats
  that run on the phone itself, with no server.
- The dashboard's sidebar: **Chat**, then **Media** (Music, Podcasts,
  Audiobooks, Videos) and **Tools** (News, Calendar, Lists, Files), each
  opening in place, then **Plugins**. A plugin's page joins Media or
  Tools, or gets a row of its own. On a phone, Home's "everything" grid
  has the same groups, with the app's own screens.
- That menu is the same in every browser, and an admin can change it in
  [Settings → System → App layout](#settings/app-layout) → **Menu**:
  rename the groups, add or delete one, move any page into a group or to
  the top, and put things in another order. **Reset to default** brings
  the usual menu back. Nothing needs changing there; the phone app keeps
  its own layout.
- **Settings** is in groups: Household (Rooms, People, Phones &
  browsers, Calendars, Media folders, Music mix, Queue history, Printers
  & scanners), Voice, Chat & AI, Privacy, Documents (Fonts) and System
  (About & updates, Health, App layout, Advanced). The search box at the
  top finds a setting by name: try "wake", "voice history" or "token".
- If a settings change can't be saved (a full or read-only disk), Domovoi
  says so and nothing changes. Turning something off, or choosing something
  safer or quieter (internet: No, Friend Houses, calls, AI), is the
  exception: it takes effect at once, and Domovoi keeps trying to save it.
  If a restart turned one back on, [Health](#node:health) says which until
  an admin dismisses it.
  A setting's text can be up to 4096 characters.

[More detail](README.md#what-each-interface-can-do)

---

## Things to say

### Timers and reminders

Timers count down and ring. Reminders say your message out loud when the
time comes: in a while ("in 20 minutes") or at a clock time ("at 6 pm",
"tomorrow morning", "on Friday at 5"). Both are heard around the house.
Domovoi says back the time it set. A time on its own means the next
time it comes; add morning, evening, am or pm to be sure.

**Try saying**

- "set a timer for 10 minutes"
- "set a timer for 8 minutes for the pasta"
- "how much time is left on the timer"
- "what timers do I have"
- "cancel the timer"
- "remind me to call Mom in 20 minutes"
- "remind me in 2 hours to take the bins out"
- "remind me at 6 pm to take the bins out"
- "wake me up at 7"
- "set an alarm for 6:30"
- "is my alarm set"
- "cancel the 7 am alarm"
- "what reminders do I have"

**Also:** your timers show on [Home](#home) and in each room's **Timers**
tab ([Settings → Household → Rooms](#settings/rooms)). Saying "stop" while
a timer or an alarm is going off in the room stops it and leaves the music
playing; say "stop" again to stop the music.

**App:** if Home's timers card says "Timers may ring a few minutes late on
this phone", tap **allow alarms**.

**If something's wrong**

- A wake-up or an alarm is spoken in the room, like a reminder; it
  doesn't ring.
- Times are the server's own time, the one "what time is it" answers in.
  If they're hours off, ask whoever set up Domovoi to set the server's
  time zone.

[More detail](docs/SECURITY_PRIVACY.md#timers-and-reminders-house-wide)

### Quick answers

Domovoi knows the time, does maths and answers questions. For anything
that changes (weather, scores, prices) it offers to check online, if your
household allows the internet.

**Try saying**

- "what time is it" · "what day is it"
- "what's 15 percent of 80"
- "convert 5 miles to kilometers"
- "how many days until Christmas"
- "split $120 4 ways with a 20 percent tip"
- "why is the sky blue"
- "what's the weather tomorrow", then "yes"
- "are you sure?" (checks its last answer online)
- "what's your name" · "what version are you" (answered by the house
  itself, never online)

**If something's wrong**

- "I'm set to stay off the internet": your household chose No in
  [Settings → Privacy → Internet](#settings/internet).
- "I'm set up for home commands" or "I can't look that up with AI turned
  off": AI chat and questions are off for your home. Commands still work.
  See [When AI is off](#node:ai-off).
- "The AI for answering questions isn't installed yet": AI is on but its
  model hasn't been downloaded. An admin can download it in [Settings →
  Chat & AI → Models](#settings/models).
- "My search helper isn't running": ask whoever set up Domovoi.
- An answer sounds wrong? Say "are you sure?".

[More detail](docs/TROUBLESHOOTING.md#questions-land-on-the-wrong-handler)

### Music by voice

Play your own music in the room you're in, or in any other room by naming
it.

**Try saying**

- "play some jazz" · "play Norah Jones" · "shuffle my music"
- "play something" · "play a song" (any song from your library, and more
  follow)
- "pause the music" · "skip this song" · "turn it up"
- "what's playing"
- "play my favorites"
- "play some music in the garage"
- "in the garage, stop the music" (say the room first to stop, pause or
  skip somewhere else)
- "what's playing in the office"
- "play some music everywhere" · "play this in the office too" (the rooms
  play the same music together)
- "play this in the garage" (what's playing here plays there as well)
- "play jazz upstairs" (a group of rooms you named in Settings →
  Household → Rooms)
- "join the kitchen" · "leave the group" · "which rooms are playing this"
- "stop the music" · "stop here" (in a room of a group, stop stops the
  whole group, as pause pauses it; stop here, or leave the group, stops
  only that room and the others play on)
- "stop the music in the office only" (just the office, even when it plays
  with other rooms)
- "play the song that goes …" (needs lyrics; see [Lyrics](#node:lyrics))
- "when I say Gramps I mean Hearth Ensemble" (a nickname for an artist in
  your library)

**If something's wrong:** "no speakers set up" means no room has connected
yet. "That room's speaker is offline": check [Your rooms](#node:rooms).
More in [Music and room queues](#node:music).

[More detail](docs/RELEASE_NOTES.md#2026-10-14--play-music-in-another-room-by-voice)

### Talk to other rooms

An **announcement** is spoken in other rooms. A **drop-in** is a live
two-way call into a room.

**Try saying**

- "tell everyone dinner's ready"
- "let everyone know I'm on my way" (typed in a chat, it is read back first)
- "make an announcement" (Domovoi asks what to say)
- "tell the kitchen dinner's ready"
- "let Sam know dinner's ready" (said in the room where Sam was last
  heard; the reply names Sam, never the room)
- "tell everyone a joke" (Domovoi asks first, and needs AI features on)
- "drop in on the kitchen"
- "call Mom" (rings Mom's phones; the room says who answered)
- "call the kitchen" (the same as a drop-in)
- "listen in on the nursery"
- "talk to the living room"
- "hang up"
- "any messages"
- "read my messages"

A drop-in opens a microphone, so it starts only from these words or a tap:
the AI never starts one by itself.

An announcement for a room that's on a call waits until the call is over. If
it can't be said after all (the call ran past 30 minutes, too many were
waiting, quiet hours, or a restart), Domovoi tells whoever sent it from the
dashboard, by voice, in chat or from a routine. The phone app's **Announce**
button doesn't report this back yet.

**Friend Houses** (message and share lists with friends’ houses, house
to house, with no company server in between): friends are other Domovoi houses. On the dashboard,
[Settings → Household → Friend Houses](#settings/friend-houses) shows the messages and shared lists to
everyone in the household; making and managing friends is under **Friends and connections** *(admin)*.
Both houses then show the same 6-digit code: call them and check it
matches, if you like. Adding a friend needs Domovoi 1.5.0 or later on both
houses; friends you already have keep working either way.
A friend request that doesn't get through is tried again by itself, after 30 seconds, 1 minute,
2 minutes and then every 2 minutes, about 11 minutes in all; after that the house keeps trying every
5 minutes. A new friend's house may need a few minutes to come online: a request that hasn't arrived
yet hasn't failed.
If you accept a request the other house has since taken back, or one that has
expired, your house can't deliver the answer. It takes them off your friends
and says why, after 3 days if their house refuses it, or 14 if their house is
silent. **Block** always works at once.
A friend whose house has the newer, post-quantum protection shows **Future-proof** on its card:
traffic between your houses recorded today is protected against being decrypted later by a future
quantum computer. **What does
this mean?** next to it explains more. Friends without it just don't show the badge.
*(admin)* If this house's own future-proof key is missing (usually after restoring an older
backup), the Friend Houses page offers **Make a new key**; the old key is set aside, not deleted,
and friends who already saw it need to friend this house again. "Can't check this house's
future-proof key right now" just means it's checked again in a few minutes.
Removing a friend tells their house: it shows "<your house> removed you as a friend" and drops you
too (if their house is off, it's told when it comes back, for up to a week; a house older than 1.6.0
isn't told). Messages, photos and files that already arrived stay in both houses. Blocking tells
them nothing.
If you accept a request and their house never confirms it, Domovoi takes them off your friends and
says why on the Friend Houses page: after their house has refused yours 3 days in a row, or if the
other house has not confirmed and can't be found for 14 days in a row while yours is working, yours stops listing
it and tells you; ask again when they're back. A new request from them is kept.
**Close friends** *(admin picks)*: the house keeps an eye on up to 8 close friends, checking them every
10 minutes so they show **Online** when their house is up. Press **Make close friend** on a friend's
card (or **Not a close friend** to free the place). Other friends show **Last seen** from the last
time you heard from them; opening their card checks once. They can still message and share as before.
Friend Houses is for friends and family: a house takes 42 friends (counting requests sent and friend
files not used yet). An admin can change **The most friends** under **This house**; above 64 you're asked
to confirm (starting up and reaching friends can take longer), and above 150, the old limit, you're asked
twice. No house anywhere near that size has been run. A house that already had
more than 42 keeps every friend, and that number becomes its limit.
A house on Domovoi 1.5 or older can't open a friend file made by this one; it can still make a friend
file for you to open here. Friends on 1.5 aren't told when you remove them.
To send one a message, say "message" and its name with the message, like
"message the Smiths dinner's at six" (or "tell the Smiths …" when AI
features are on): Domovoi reads it back and sends it when you say yes. It says "Sent" once
their house has it; when their house can't be reached, it says the message is queued and will go when
it can. Ask "did my message send?" to hear where it is. Messages are read aloud only when you ask, and anyone in the
room will hear them. After your house restarts, friends' messages may take a minute or two to arrive: their
houses need a moment to find yours again. Right after you accept a new friend, messages to your other friends
may pause for up to a minute while the house reconnects. A friend's house can send up to 30 messages in any
5 minutes and 300 an hour; past that, a message waits and goes a little later, never lost.

**Faster direct connections between friend houses** *(admin, off by default)*: under **Friends and
connections**, an admin can let photos and files go straight between two friend houses over the
internet, encrypted, instead of slowly through Tor. Turning it on asks you to accept a data-use
warning (a monthly data cap counts what's sent and received), and then, for each friend, whether
their house may see this house's internet address: both houses have to agree. Press **Test this
house** to check the router, and **Test with** a friend to try a real connection and see its speed.
A port forward on your router is **not required**, only more reliable: come back to it only if
direct connections stop working. **Instructions for a helper** gives you text to send to whoever
helps with your router. On a Mac house, fast transfer isn't available yet.

**Photos with friend houses** *(once fast transfer is on for a friend)*: on an album you made, press
**Share with a friend house**, pick the friend and press **Share**. Their house keeps its own copy of
the album, and it follows yours: photos you add later go to them, photos you take out leave their copy
(unless someone there liked it or put it in another album). To send a few photos without an album,
press **Select** in Photos, pick them and press **Send to a friend**; they land in the friend's "From
<your house>" album. **Make photos smaller** (about 2048 px) is ticked unless you untick it.

Only the pictures and the date each was taken go. Locations, camera details, names, file names, likes,
captions and faces stay at home. Photos that came from a friend's house aren't sent on: the sheet says
how many were left out. A HEIC photo goes only when the phone also saved its JPEG copy. The first time
you share, you tick that you're responsible for what you send. With face recognition on, a photo
showing someone marked as a child waits for an adult to check it. Children, shared screens and
browsers that aren't someone's can't share.

When a friend shares photos with you, a card appears in **Friend Houses → Shares**: **Accept**, **Decline**
or **Later**. The first time a person at that house shares, an admin answers "Allow <person> at
<friend> to send photos and files here?". Accepted photos arrive in **Pictures → From <friend>** and
in an album that follows theirs ("Follows <friend>'s album"); you can't add or take out photos there,
but you can **Stop following**. On a received photo, **Make my own copy** saves a copy in your Pictures
that's yours to share. Received photos' faces show in People under **From <friend>**, never named
automatically.

**Files with friend houses** *(once fast transfer is on for a friend)*: in [Files](#files), open a file's
or a folder's **⋮** menu and press **Send to a friend** (or select several and press **Send to a
friend**). It works in every Files tab, plugged-in drives and plugin folders included, never on the
Music, Videos or other library pages. A folder goes as one zip, made when you send, without links or
files that look like passwords or keys (the sheet says how many were left out). The sheet shows each
item's size, anything the friend will see flagged ("Program", "Locked zip: can't be checked", "Old
Office file: can't be checked"), and for pictures whether their location is removed: JPEG, PNG and
WebP go without it; HEIC, camera RAW and videos keep theirs, and the sheet says so. You can add a short
note. Files that came from a friend's house aren't sent on.

When a friend sends files, the card in **Friend Houses → Shares** lists each one with its flags, says
they'll be saved to **Documents → From <friend>** and how much room is left after. Domovoi checks the
size and the type, not what's inside: the sender is responsible for what they send. Files arrive in
**Documents → From <friend>** (or **Other**, for what isn't a document) and are never opened by
themselves. A file from a friend shows **From <friend>** in Files, wherever you move it, and Domovoi
doesn't make a preview of it, read it aloud, print it or open it in the editor: open or download it
yourself, or use **Make my own copy** in its **⋮** menu, which makes a copy that's yours. An admin can
let a friend's files in without asking, up to a size, under that friend's fast-transfer settings; never
for a program, a locked zip or an old Office file, and never from a person they haven't allowed yet.

**App:** on a room's page, tap **drop in from this phone** to talk to that
room.

**Calls to people:** "call Mom" said in a room rings every phone Mom says is
hers that is connected to the house right now; the first one to answer is
connected to the room, and the room says who answered. When nobody answers
the room says so plainly ("Mom didn't answer", "Mom's phone isn't connected
to the house right now", "Mom has asked not to be rung right now"). In the
phone app's calls settings each person chooses **Rooms can ring me** and
**Don't ring me**; on the dashboard an admin can turn ringing off for anyone
([Settings → Household → People](#settings/people), the person, **calls**). Each room's
**Settings** has **Ask first for calls from away and in quiet hours** *(admin, off by
default)*: with it on, a call into that room in its quiet hours, or any call from a phone
that's away, asks the room first.
Nobody can call into a kids' room; a child there can call out, and then only
the phones confirmed for that room ring. Calls are never recorded; a room's
recent calls show under **drop in** on its Overview, and each person sees
their own on their page. Calls start from a room: typed chat can't call.
A phone that's away from home can call rooms and be rung by them too. On an
iPhone, Domovoi has to be open on the screen to be rung while you're away; a
locked phone isn't rung. The call
screen says where the call stands (ringing, connecting, in a call, or why it
didn't go through, with **Try again** or **Send a message** where they help),
and by the **Call** button away from home a mark shows whether the house can be
reached (**Home reachable**, **Can't reach**, **Checking**, or **Not heard
lately** when nothing has come from the house for a minute or two; a
narrow screen shows only the mark, and a tap on it says the words). The
ringing goes over the house's private away link; the sound goes directly
between the phone and the house, so it needs **fast transfer** on in
[Settings → Household → Friend Houses](#settings/friend-houses), and works best when your router has UPnP on or a
port forward. A call that can't connect says why. The **Call** buttons show only while the
phone has a working internet connection; without one they are hidden and a line says
"Calls need an internet connection.", and they come back by themselves when the
internet does. When the call's connection also has the
newer post-quantum protection, the phone shows **Future-proof**. Ringing a
phone, and being rung, needs the 1.6.0 app or later on that phone. Turn it off in
[Settings → System → Advanced](#settings/advanced), **show the settings**,
**Drop-in**, **Calls from away** *(admin)*.

**Kids' room** *(admin)*: on the dashboard, [Settings → Household → Rooms](#settings/rooms), open the
room, then **Settings** → **This is a kids' room**, and pick its parents. A parent, or
an admin, can then listen in from the phone app and talk back ("go back to bed"). The
room hears a chime when listening starts (an admin can turn it off for that room), the
satellite's light stays on the whole time, and listening ends after 30 minutes unless
you renew it. A room whose device has no light (a phone in room mode, a laptop) can
still be listened to: a room phone shows who is listening on its screen, a laptop's
tray icon shows its microphone is live, and the chime still plays. The room's card
says which. Nothing is recorded. Every adult in the household can see who listened
and when; only an admin can clear that list, and clearing it is noted too. It works on
the home network only, and ordinary drop-ins can't reach a kids' room.
A Raspberry Pi room keeps its light on while listening only after **Upgrade
satellite** on its Overview tab.

**If something's wrong**

- Drop-ins need a room with an echo-cancelling microphone: the XVF3800
  board, or most phones in room mode.
- Whether a room picks up a drop-in by itself, asks first or rings is one
  setting for the whole house *(admin)*: [Settings → System →
  Advanced](#settings/advanced), **show the settings**, **Drop-in**,
  **Accept mode**.

[More detail](docs/FAQ.md#can-i-drop-in-on-a-room-from-my-phone)

### Notes and memory

Notes are quick jottings, kept by the room and the time. Memory keeps
facts about *you*, so it needs to know your voice first (see [People and
voices](#node:people)).

**Try saying**

- "jot down buy milk and eggs"
- "read my notes" · "what was my last note"
- "remember that I parked on level 3"
- "remember to call the dentist"
- "my favorite band is Weezer"
- "what do you remember about me"
- "forget that I parked on level 3"

**Also:** notes show in each room's **Notes** tab ([Settings → Household → Rooms](#settings/rooms)). Memories show on [Settings → Household → People](#settings/people),
under each person's **Memory** tab.

*(admin)* To stop Domovoi picking up new memories from conversations, turn
off **Memory extractor worker** in [Settings → System →
Advanced](#settings/advanced), **show the settings**, **Workers**. It applies
at once.

[More detail](docs/FAQ.md#does-it-support-multiple-people)

### Everything it can do

This lists every feature this Domovoi has, including installed plugins,
with phrases to try. It also says which features work offline, which work
less well offline, and which need the internet. Install a plugin and its
features appear here.

[live slot: things-to-say]

Ask "what can you do?" out loud and Domovoi names a few of these, with
one thing to say for each; this page has them all.

**Try saying**

- "what can you do"
- "what can I say"

### When it mishears

**Try saying**

- "say that again"
- "never mind"

Wait for the greeting or chime after the wake word, then speak. Words said
over the greeting aren't heard.

So that one room doesn't set off another, Domovoi leaves out any whole wake
word your satellites listen for when it says an answer, a reminder, a title, a
headline, an announcement or a message. A word nothing listens for is said, so
someone called Alexa is named unless a room wakes on "Alexa". Names that only
sound close, such as "Alex", are kept. A name that is exactly a wake word in
use, such as a dog called Jarvis where a room wakes on "Hey Jarvis", is left
out. If Domovoi can't tell what a device listens for, it leaves out every wake
word it knows. Just after you change a wake word, one line may still say the
new one.

**If something's wrong**

- It doesn't wake: speak closer, or check the room's satellite is online in [Your
  rooms](#node:rooms). An admin can lower **Wake sensitivity** (0.7 by
  default), or set **Wake confirmation** to 1, in the room's **Settings**
  tab.
- It wakes on the TV: raise **Wake sensitivity**, or set **Wake
  confirmation** to 3.
- It misheard a name: introduce yourself again ("my name is …"), or fix
  how it *says* a word in [Domovoi's voice](#node:voice). Domovoi gives
  speech recognition the household's people and room names as words to
  expect on every command, which helps with names like "Amber C" or "Joe
  Jr"; a new person or room is included within a minute.

[More detail](docs/TROUBLESHOOTING.md#wake-word-not-triggering)

---

## Music and media

### Music and room queues

Your music library, on the server, played in any room or in the browser.

**How to**

- Add music: [Music](#music) → **Upload**, or copy files into the server's
  music folder.
- **Dashboard:** the room cards are folded away on [Music](#music); press
  **Show rooms** to see them (it remembers your choice in that browser).
- Each room has one shared queue, and anyone in the house can add to it.
- **Dashboard: hear a room here.** While a room plays, its card on Home and
  on [Music](#music) (press **Show rooms**) has **Listen along**: this
  browser plays what the room plays, a moment behind it, and the room
  keeps playing. The player's **play on** list offers it too (picking
  **This browser** there moves your own queue, not the room's music). The
  bar says which room. Its previous, pause and next act on the room, so
  everyone there hears them; the volume is this browser's own; the
  microphone button shows the room's lyrics, timed to what you hear, with a
  **timing** nudge; **Leave**
  stops it here only. A headset or keyboard pause key also just leaves. It
  needs a paired or signed-in browser, and isn't offered over https.
- When Domovoi only half hears a request to play something, it asks
  first: "Did you mean ...?" or "What should I play?". Say yes, no or the
  name. It shuffles only when you ask for anything ("surprise me", "play
  some music").
- **Dashboard:** [Music → Room queue](#music/queue): drag to reorder, tap
  a song to play it now. The search box at the top adds songs from the
  library (Enter adds, Shift+Enter plays next). A room card's **queue** button
  goes straight there. **Save as playlist** keeps the room's queue as a new playlist;
  radio streams, podcasts and files that aren't in your library are left
  out, and it says how many.
- **Dashboard:** every song in a list (Library, an artist's, album's or
  genre's songs, a playlist, a room's **Recently played**) has a **⋯**
  menu with **play next** and **add to queue**. It goes where the music
  plays: this browser ("play next here", "add to queue here") or the room
  you're playing in ("play next in kitchen", "add to kitchen's queue"); on
  a room's page it goes to that room.
- **Dashboard:** the **Queue** panel (the bar's queue button, or the
  player's **Queue** tab) shows this browser's queue; the menu at its top
  switches it to any room's queue, with everything Room queue does. Songs
  are grouped under **now playing**, **next** and **up next**. Drag a
  song by its grip, or focus the grip and press the up and down arrow
  keys; the arrow button plays a song next. On Home, a playing room's
  **queue** button, and **open queue** on a room's page in
  [Settings → Household → Rooms](#settings/rooms), open that room's queue.
- **App:** [Music](#music/queue) → **room queue**: tap a song to play it
  now, hold its handle and drag to move it, and **×** takes it out. **play
  next** on a song in the library puts it next in this phone's queue, or
  in the room's queue while the phone plays to a room.
- Playlists and favorites: [Music → Playlists](#music/playlists).
- **Dashboard:** browse by genre: [Music → Genres](#music/genres). Each
  genre opens its songs, with **play**, **shuffle** and **add to queue**
  for a room, and **play here** / **shuffle here** for this browser.
  Genres come from your files, or from MusicBrainz for songs song
  recognition matched: a song whose file names no genre gets the
  genres MusicBrainz has for it (the song's own, else its album's, else
  its artist's). A genre in the file always wins. "Rock; Indie" counts
  under both; "Hip-Hop" and "Rap" are one. Songs with no genre are the
  **no genre** row at the end; while some of them are still waiting for
  MusicBrainz, the row says how many. While the server is still reading
  the genres of songs in the background, the tab says "reading genres
  from your files… N of M". A "genre" that is only a video site's
  category (like "People & Blogs") is ignored.
- Each queued song says which device added it.
- When the songs you asked for run out, [Up next](#node:up-next) keeps
  the music going with songs like them, in the browser and in a room.
- **Dashboard:** the [player](#music/player) opens from the player bar at
  the bottom of any page: click the song's cover or title, the up chevron,
  or **open player** on a phone. The down chevron, Esc, Back or a swipe
  down on its header closes it. Under the controls, a panel shows
  **Lyrics**, the **Equalizer** or the **Queue**, or nothing (**Hide**);
  it starts on Lyrics when the song has words, and a tab you pick stays
  picked for the visit.
- **Dashboard:** add to the queue from the queue itself: under the songs
  in the **Queue** panel (in the player and in the bar's queue), the
  search box finds songs by title, artist, album or genre. **Enter** adds
  the highlighted result, **Shift+Enter** plays it next, the arrow keys
  move, **Esc** clears. A genre result adds up to 25 of its songs,
  shuffled. While playing in a room, an add goes to the room's queue too:
  **play next** right after the song playing there, an add after the
  songs somebody asked for and before the room's up next. **Save as
  playlist** is the smaller button below: it asks for a name and keeps the
  queue's songs (while playing in a room, the room's queue).
- **A playlist in a room.** Play or shuffle a playlist (or your
  favorites) in a room, or say "play the road trip playlist" there, and
  the whole playlist goes into the room's queue, from its first song. Edit
  it like any room queue: jump to a song, move, remove, add, play next.
  Songs like it join when it is nearly over (none with **autoplay** off).
  The queue is a copy: changing it never changes the playlist; **save as
  playlist** keeps it as a new one. Songs the music player can't find are
  skipped. "Add <song> after this" puts a song right after the one
  playing.
- **Dashboard:** a MilkDrop visualizer: in the player, switch on
  **milkdrop visualizer**. It draws what this browser is playing (not a
  room), behind the panel. Its bar has previous and next preset, random,
  lock, the preset list, **panel** (how much the panel covers the
  picture, 30 to 100 %) and full screen (the picture alone; Esc leaves).
  The arrow keys change preset while the picture has the focus. Full
  screen and playing, the screen stays on.
- **Dashboard:** add presets for the whole house *(admin)*: the preset
  list → **add presets**, a classic `.milk` file or a Butterchurn 3
  `.json`. A `.milk` file's custom shaders aren't converted, so it may
  look plainer than in MilkDrop.

- **Library tools** *(admin)*: [Music → Tools](#music/tools) (shown when
  you're signed in as admin) has four parts: **Duplicates**, **Needs review**, **Cover
  art** and **Trash**. Every change asks once before it happens.
- **Duplicates** lists songs the library has more than once: the same
  MusicBrainz recording, or the same artist and title (a download's
  "Artist - Title (Official Video)" counts as the title). Each group says
  whether it is likely the same recording (lengths within 3 seconds), the
  same identified recording with different lengths, or the same song at a
  different length (a live take, a radio edit). The best copy is picked for
  you: the highest bitrate, then identified, then tagged, then the one with
  cover art. Pick another if you like, then **Move N other copies to
  trash**: the other files move to a `.domovoi-trash` folder inside your
  music folder (nothing is deleted), and the copy you keep takes over
  their places in playlists, their favourite and their listening history.
  A room playing a copy that moves to the trash goes on to the next song,
  and queued copies of it are taken out. **Keep both** (**Keep all** for
  three or more) hides the group until a copy joins or leaves it.
- **Trash** lists what was moved; **Restore** puts a copy back where it
  was (not back into playlists). Empty the trash folder with a file
  manager when you're sure.
- **Needs review** lists songs song recognition found an answer for but
  didn't use: the answer's names didn't match the file's, its length was
  more than 45 seconds off, or it wasn't sure enough. Each shows the
  file's names and length and up to five answers (title, artist, album,
  length, score, how many people submitted it). **Apply** renames the song
  like an edit by hand (song recognition won't change it again) and looks
  up its year and genre; **Skip** keeps the file's names and is
  remembered.
- **Smart matching**: while song recognition is switched on, [Music →
  Smart matching](#music/matching) says what it is doing: how many songs
  it matched, how many need review or disagreed with their files, how
  many it didn't recognize, and when it last matched a song. Everyone sees
  that line; the rest of the tab is for an admin.
- **Fix wrong song names** *(admin)*: when song recognition gave songs
  the wrong names (another song by the same artist, say), open **Smart
  matching** and press **Check song names**. It compares every song song
  recognition named with its file's own tags and file name, and changes
  nothing; on a big library it takes a few minutes, and you can leave the
  page while it runs. Each song on the list shows its names **now**, what
  the **file says**, and what fixing it does: **restore file names, then
  re-match** (song recognition looks it up again) or **restore only,
  needs review** (it waits in **Needs review**). Every song is ticked;
  untick the ones you want to keep, or type in the filter box to find
  some. **bad encoding** songs have broken characters and can't be fixed
  here: edit their names by hand. **Apply selected** fixes the ticked
  songs, **Apply all** every one. If the library changed since the check,
  nothing is changed: press **Check again**. Songs you edited by hand are
  never touched. Below the list, **Needs review** has the same songs as
  in Tools, plus **Edit names** to type the right ones yourself;
  **Recent name changes** lists each batch of changes (this one, and song
  recognition's own runs) with **Undo**, which puts the old names back;
  and **smart matching settings** opens the setting that switches song
  recognition on or off.
- **Cover art** comes from the Cover Art Archive for songs Domovoi has
  identified: song recognition's checked match, a **Needs review** choice,
  or a MusicBrainz id the file already carries. MP3 and FLAC files get the
  album's front cover written in; other files (M4A, Ogg, Opus, WMA) show
  Domovoi's own copy instead. [Settings → System →
  Advanced](#settings/advanced) → Library → **Cover art from the Cover Art Archive** turns it on or off (it follows
  your internet answer until you set it), and **Cover art: which files**
  picks **Replace existing art** (the default) or **Only add missing
  art**. Folder images like `cover.jpg` are never changed. **Undo** on a
  song puts the file's own pictures back exactly as they were (or takes
  the added one out); Domovoi then leaves that song alone. A song the
  archive has no cover for is asked again after 30 days, or after
  **Rescan library**. A new cover, an Undo, or a picture you changed in
  the file or its folder (noticed at the next **Rescan library**) shows on
  every open page and phone right away, without reloading.
- Files tagged by another app (MusicBrainz Picard, a phone app) are read
  as they are: a MusicBrainz id in the file means song recognition never
  has to listen to it; every artist the file credits (its `ARTISTS` tag)
  finds the song, so "play songs by" a featured artist works, and the
  library shows them quietly next to the artist ("with B, C"); and
  `.m3u` playlist files in the music folder, and the songs' own
  `PLAYLIST` tags, become playlists. A playlist made from files follows
  the files and can't be edited in Domovoi, nor added to by a download
  or a plugin: **Copy to a new playlist** in it makes one you can change. One with the same name as a playlist you
  made is called "<name> (from files)".

[More detail](docs/FAQ.md#who-added-that-song-and-can-i-stop-someone-adding-more)

**Try saying**

- "how many songs do I have"
- "what did I add this week"

**Also:** guests on your Wi-Fi can change the queue of a room that's
playing. See [Guests, household, admin](#node:guests).

### Up next

When the songs you asked for run out, Up next keeps the music going with
songs from your library like the ones you've been playing: in this
browser, and in a room.

**How to**

- **Dashboard:** **Up next** keeps the music going in this browser. Play
  a song from a list (a playlist, an artist, an album, a genre, search
  results) and the rest of that list follows it, shuffled toward songs
  like the ones you let play, then round again. Play a song on its own and
  similar songs from your library follow it. Play or shuffle a whole list
  and it plays as it is; similar songs join when it is nearly over. They
  show in the **Queue** panel under **up next**, below the songs you asked
  for, each with why it was picked ("same artist", "90s", "from road
  trip", "wildcard"). Tap one to play it now, the thumbs-down for **less
  like this** (no more of that artist for this mix), or the x to remove it.
  Songs you add always go before them. Skipping a song in its first 30
  seconds plays that artist less.
- **Dashboard:** the **autoplay** switch at the top of **up next** turns it
  off: the queue then stops at its end (a song played from a list still
  plays the rest of that list). This browser remembers it. With two people
  or more in the household, **for** picks whose taste the mix follows
  (**household** for everyone); it starts at the person this browser is
  ("this is me" on People) and is **household** on a shared screen.
- **Up next in a room.** A song played in a room — **play in** a room
  from a song's details, an artist's or a genre's room **play**, a cast
  from the browser or the app, or saying "play" a song or "play
  something" there — is followed by songs like it; the server adds them
  to the room's queue as it plays. A whole list played in a room plays as
  it is, and similar songs join when it is nearly over. Casting from the
  browser takes its up next along, and casting back brings it home. A
  radio stream, a podcast or a book ends it, and so does stopping or
  clearing the room, or two hours paused.
- **Dashboard:** the room's picks show in [Music → Room queue](#music/queue)
  under **up next**, each with why it was picked, with the room's
  **autoplay** switch and **less like this**; while you play in a room
  the player's **Queue** shows the room's up next; and a room's page in
  [Settings → Household → Rooms](#settings/rooms) shows its next three under now
  playing, with **open queue**. Guests can play a song now, move and
  remove, but not switch autoplay or use less like this.
- **Up next leans a little toward songs you haven't heard in a while.**
  Songs you play a lot still come up, just not every time.
- **Why this song?** Tap the reason beside an Up next song (in the
  **Queue** panel or [Music → Room queue](#music/queue)) to see why it was
  picked, in plain words: "same artist as the last song · not played in 4
  months". In a room, ask "why is this playing".
- **The Music mix:** [Settings → Household → Music mix](#settings/music-mix)
  sets how Up next picks for the whole house: **Discovery** or
  **Favorites**, **Stay close** or **Wander** (the middle of each is the
  default), **Autoplay when a playlist ends**, and **No repeats within**
  so many songs. Each person can have their own mix: open them in
  [Settings → Household → People](#settings/people), **Profile** → **music
  mix**.
- **Similar artists and popularity from the internet** (optional, in the
  Music mix): with them on, Up next can add songs you have by artists like
  the one playing, and lean a little toward an artist's best-known songs.
  Only your songs' and artists' MusicBrainz ids go to ListenBrainz, in the
  background; Up next never waits for the internet, and without them it
  works from your library alone.
- **Listening history** is what Up next learns from: a song heard to its
  end counts toward more like it, one skipped early counts against it
  (only time actually heard counts, not pauses or skipping ahead). Each
  person's listening is kept apart once their phone or browser says
  **this is me**; clearing it, or not keeping it at all, is under
  [What's kept, and forgetting](#node:kept).
- *(admin)* **Look back at what Up next picked:**
  [Settings → Household → Queue history](#settings/queue-history) lists
  every Up next still kept, in each room, browser and phone. Open one to
  see its songs in order: why each was picked, the song it followed, and
  whether it played or was skipped (and for how long). A summary on top
  counts the picks, the artists and how close two songs by one artist
  came, the reasons and the decades; **download CSV** or **download JSON**
  saves the whole session. A finished one is kept 30 days.
- **Up next by voice.** In a room, the commands below act on that room's
  queue; most also take the room's name after them ("what's next in the
  kitchen"). "Next" and "play the next song" still skip. A command that
  changes the mix from a voice Domovoi knows makes it that person's mix.

**Try saying**

- "what's next" · "what's up next" (the next two songs)
- "play … next" (right after the song playing now)
- "add … to the queue" · "queue up …" (after the songs you asked for, before Up next's picks; with nothing playing, it plays the song)
- "clear the queue" (everything after the song playing now; Up next carries on while autoplay is on)
- "skip this artist" · "no more …" (skips them, and leaves them out of this mix)
- "turn autoplay off" · "turn autoplay on" · "stop after this list"
- "why is this playing" (why Up next picked it: the same artist, the same decade, a playlist they share)
- "play something like this" · "more like this" (Up next starts again from the song playing now)

[Music and room queues](#node:music) has the queue itself: adding,
moving and saving songs.

### Lyrics

The **lyrics** button in the player bar, and the player's **Lyrics** tab,
show a song's words, timed when it has them. Words come from the song file, or, if your household allows the
internet, from LRCLIB.

If none of your songs' words match what you say, the house's AI model
guesses the song. It only plays a guess after checking the words (with
LRCLIB); otherwise it asks you "Did you mean …?" first. A song you don't
have is named, or offered to stream if your house can. Say three words or
more; a guess may take a few seconds. With AI chat and questions off there
are no guesses.

**Try saying:** "play the song that goes …".

[More detail](docs/RELEASE_NOTES.md#2026-10-06--lyrics-see-the-words-and-find-a-song-by-them)

### Podcasts

**How to:** [Podcasts](#podcasts) → **subscribe**: search by name, or
paste a feed (**by RSS URL**). New episodes download by themselves only if
your internet answer is Yes. **App:** an episode's **save to this device**
keeps it on the phone.

**Try saying**

- "play the latest episode of The Daily"
- "subscribe to The Daily"
- "skip forward 30 seconds"
- "set speed to 1.5"
- "resume the podcast in the kitchen"

[More detail](docs/INTERNET.md#what-each-answer-changes)

### Audiobooks

Books in the server's audiobooks folder, with chapters, resumed where you
left off.

**How to:** [Audiobooks](#audiobooks) → **play**; **reindex** after
adding books. In the app, open a book for its chapters and **save to
phone**; the upload button (**add to server**) sends books from the phone
to the server.

**Try saying**

- "resume my audiobook"
- "next chapter"
- "play my audiobook in the office"

### Videos

Every video in your libraries, played in the browser or the app, resuming
where you stopped. [Videos](#videos)

What is said in your videos is written down by the same speech recognition
your rooms use, one short piece at a time. A piece it can't finish is left
out, the words say something is missing there, and the rest is still written
down. After two such pieces in one video, the rest of its words are left
out.

### Radio *(plugin)*

Shown when the radio plugin is installed. Find stations on the
**Stations** page and star the ones you like. Ask for a station by name and
Domovoi looks in your favorites first, then the other stations it has
saved (ones you've played, and FM stations you imported), then, if the
internet is allowed, online, and offers what it finds there. It goes by
how a name sounds: "lo-fi 24 slash 7" finds "Lofi 24/7". If it isn't sure it heard the name right, it asks "Did you mean …?":
answer yes, no, or the name. To hear a station in a room from the page,
pick the room next to it, or send it to a room from the player.
For FM in the US, an admin picks **Your state** in the radio plugin's card
on the [Plugins](#plugins) page; **Import FCC FM** asks for it.

**Try saying**

- "stream the jazz station"
- "tune to lofi 24/7"
- "add this to my favorites" (while a station plays)
- "stop the radio"

[More detail](plugins/radio/README.md)

---

## Chat and help

**Intro:** Type to Domovoi on the dashboard or in the app. A chat on your
home server is private to you unless you share it with the household; a
chat on the phone stays on the phone. Domovoi asks before anything goes
online, and it answers questions about itself.

### Chat

Type to Domovoi in [Chat](#chat). A chat on the dashboard runs on your
home server, with its models. It is private: the phone or browser that
started it shows it, the house's admins can see it, and a new chat you type
while signed in also shows on your other confirmed sign-ins (see below). The app
also has chats that run on the phone itself, which never leave the phone:
see [Chat on the phone](#node:phone-chat).

**Chats follow you.** New chats you type while signed in as Sam show up
wherever Sam's sign-in is confirmed. Chats made without signing in stay on
that device. Signing in here doesn't move older chats. They stay on the
device where you made them. Only chats you type follow you, not ones made
by voice (a chat you start with the mic stays on that device).

- A phone or browser shows your chats from elsewhere only once its sign-in
  is confirmed: there was nothing of yours anywhere else to show (no other
  phone or browser of yours, no followed chats), one of your confirmed phones
  or browsers said yes to it, or an admin set it and you had no other
  confirmed one. The house needs its admin password set first.
- If a browser says it doesn't show your chats, open your name under People
  and press **not me** (if the only button is **this is me**, press it
  first), then **this is me** again, and get a yes from a phone or browser
  that does show them. If none does, an admin sets it to nobody and then to
  you again in
  [Settings → Household → Phones & browsers](#settings/phones-and-browsers).
- Saying **yes** on the card lets that phone or browser see and write in
  the new chats you type while signed in.
- Signing out (**this is not me**) hides them at once. On a shared screen
  they never show. Anyone using a phone or browser you stay signed in on can
  read them.
- **Lost or stolen?** It keeps getting your new chats until it is unlinked.
  An admin sets it to nobody under
  [Settings → Household → Phones & browsers](#settings/phones-and-browsers).
  If you still have it, press **not me** on it.
- **Just after updating**, some of your sign-ins may need confirming once, as
  above. The ones that usually carry over by themselves are your only
  signed-in phone or browser, or your first one and the ones it said yes to.
  Ones an admin set up for you, or gave a new key, may not. A house with no
  admin password confirms none. All your chats are still there.
- If someone else's phone or browser was signed in as you before any of yours
  (an admin's, say), it counts as your first one. Unlink it under
  [Settings → Household → Phones & browsers](#settings/phones-and-browsers).

**"This browser lost its key."** A browser keeps a key that shows it its
private chats. If the key is gone (its cookies were cleared, say), the
page says so, and the chats stay hidden until an admin says yes:

1. Press **ask** on the notice. It then shows a 4-digit code.
2. Within 5 minutes an admin says yes. If that browser is signed in as
   admin, press **yes, this is me** on the notice: no code to type. From
   anywhere else, the admin types the code, under
   [Settings → Household → Phones & browsers](#settings/phones-and-browsers),
   where waiting requests are at the top.

A mistyped code just says it isn't right, with the tries left. If **ask** is
refused, the notice says why and stays. A warning that
someone else asked for this browser's key is never about your own **ask**.

**How to**

- [Chat](#chat) → **new chat**, then type. A chat is named by its first
  words. After the first reply Domovoi gives it a short title; a name you
  give it stays.
- Beside each chat: **rename**, **archive** and **delete** (the bin).
  **search chats** is above the list, and **archived** is at its end.
- **Which model answered:** press the **…** under a reply (or right-click
  it), then **details**. It is named only there, with why it was used (for
  a picture, the vision model).
- **Share with household** (the chat's header) lets every phone and
  browser in the house read it and add to it. Turn it off and the other
  devices don't see it any more, including anything they wrote in it. Only
  the device that started a chat, or an admin, can share it, stop sharing
  it or delete it. On a shared screen (the kitchen tablet) every chat is
  shared.
- **Admins** can read every chat in the house (**All chats in the house**
  above the list), and share or delete any of them, but can't write in
  another device's private chat. On an iPhone that isn't signed in as admin
  (the sign-in is forgotten when the app is closed), the list says that
  signing in as admin shows all chats, with a link to sign in.
- **Save to Documents** from a private chat saves a copy to Documents,
  where the household can see it.
- **On an iPhone**, once your house has chats that follow you, a line under
  the chat list says whether the new chats you type while signed in also
  show on this phone. If it says this phone doesn't show them, it says what to
  press: **not me**, then **this is me** on your name under People, and a
  yes from a phone or browser that shows them. In a chat that follows you,
  the privacy line says only you and the house's admins can see it.
- **Pictures:** the paperclip adds up to 4 to a message (PNG, JPEG, GIF,
  WebP or BMP, 20 MB each). You can paste a screenshot too. The vision
  model reads them on your server.
- **Documents:** the paperclip takes those too, up to 4 a message. See
  [Ask about a document](#node:ask-document).
- **Videos:** the paperclip takes one short video a message (up to 3
  minutes). See [Ask about a video](#node:ask-video).
- **Drafts and letters:** Chat can write drafts for you. Read them before
  you send them; it can get details wrong. See [Write a draft](#node:drafts)
  and [Letters](#node:letters).
- **Online:** Domovoi can look things up, after asking. See [Look things
  up](#node:lookups).
- **House commands:** type what you would say to a room, like "announce
  dinner is ready", "set a timer for 10 minutes" or "add milk to the
  shopping list", and Domovoi does it, as the app's chat mic does. Timers
  and reminders set from chat are for the whole house. Chat has no music
  player of its own, so name a room: "play jazz in the kitchen". "announce
  that" makes your last announcement again.
- **App:** a home-server chat's paperclip offers **a picture** and **a
  document (PDF, Word, sheet, text)**. The app turns HEIC phone photos
  into JPEG first.
- **App: from away:** with **Chat from away** set up (the app offers it
  after pairing, or in its Settings, on the home network), the app's
  home-server chats work over mobile data too, text and pictures, through
  the house's own private connection. *(admin)* [Settings → System → Chat
  from away](#settings/away-chat) turns it off for the house and removes a
  phone. See
  [Chat from away](docs/FAQ.md#can-i-chat-with-domovoi-when-im-away-from-home).
- **Calls from away: on or off** *(admin)*:
  [Settings → System → Chat from away](#settings/away-chat) has a **Calls from
  away** card. It says whether phones can call rooms from away, and if not, the
  thing to fix first. No phone needs to be set up to see it.
- **App: a message that couldn't reach the house** is kept on the phone for
  up to 7 days and shows as **Not sent**, at home or away; it goes only when
  you tap **Send now** or **Send all**.

**If something's wrong**

- **App, from away: what the picture and words mean.** While the app is away
  it says where the connection stands, with a moving cat, a badge and one line
  about what happens next: **Connecting to your house**, **Your house is
  getting ready**, **Waiting for your house** (your message stays on the phone
  and is tried for 5 minutes), **Your house is restarting or shutting down**,
  **Can't reach your house** (with **Try now** and **What can I do?**), or
  **Your house isn't answering**. **Your house wasn't ready yet** means a try
  has ended and nothing is retrying: tap **Try now**. "Connected to your house" shows once, after
  a wait. Older iPhone and Android apps show a single line of text instead.
- **App, from away: "Your house is getting ready"**: the house is starting
  chat from away, for example after a restart. The app says this for at most
  10 minutes after the house last said it was starting.
- **App, from away: "Waiting for your house"** or **"Your house is
  reconnecting"**: nothing to do; it goes on by itself.
- **App, from away: "Your house isn't answering"** (chat from away may be
  off; check at home): the house hasn't answered for a while. Back on the home
  network the app checks, and says that chat from away is turned off when
  that's why.
- **App: "Chat from away is turned off on your house."**: an admin turned it
  off in [Settings → System → Chat from away](#settings/away-chat); turning it
  on again there brings it back. Turning it off takes effect within about a
  second, and a phone connected from away is told. A failed check never
  clears it.
- **App, from away: "May have been sent. Tap to retry"**: the connection
  dropped while the message was going, so the house may already have it.
  Tapping sends it again as the same message: a house that already has it
  doesn't add it twice.
- **App, from away: "Not sent. Tap to retry"**: the message didn't reach
  the house. In a conversation the house already has, it stays, even if
  chat from away is turned off and on again, as long as the app isn't
  closed; tap it to send it. After a network drop, the Android app tries a
  waiting message again by itself; the iPhone app never sends one until you
  tap it. A new chat's first message that hasn't reached
  your house may not appear after you switch to another house; send it
  again once you're connected.
- **App, from away: "Saved copy from …"**: with chat from away on, the app
  keeps a copy of your chat list and the newest 30 messages of the chats you
  opened last, locked on the phone. With no connection it shows them under
  that line, and you can write into one. The message is sealed on the phone
  like any unsent one. The Android app keeps trying to send it for up to 5
  minutes (and again when the connection returns), and if it hasn't gone by
  then it waits as "Not sent" until you tap **Send now**. The iPhone app
  never sends it by itself: it waits as "Not sent" until you tap **Send
  now**. When the connection is back, the live list replaces the copy. The
  copy is deleted when chat from away is turned off, set up again or turned
  off by the house (the phone learns that from away, or when it next checks with the
  house at home), when the phone is unpaired, the house forgotten or the person signed
  in on the phone changes, and after 7 days.

- "Pictures can't be read here yet" (an admin, or the app, may say
  "Pictures need the vision model"): an admin can install it in [Settings
  → Chat & AI → Models](#settings/models).
- Chat says "AI is off on this house" (an older app may still say "chat
  is off"): AI chat and questions are off for your home, and typed house
  commands still work, on the dashboard and in an up-to-date app. See
  [When AI is off](#node:ai-off).
- "I can't do that from chat yet": that command works only in a room (a
  room speaker's own settings), or the house's service wasn't answering,
  so nothing was done. Say it to a room, or try again in a moment.
- The dashboard refuses a HEIC phone photo: send it from the app, which
  converts it.

**Also:** voice chat mode, a spoken conversation in a room, is an early
experiment. It is off unless whoever set up Domovoi turned it on.

**Try saying:** "let's chat" (in a room, while voice chat mode is on)

[More detail](docs/FAQ.md#can-i-send-pictures-in-chat)

### Ask about a video

Attach a short video to a chat and ask about it. Domovoi watches it on
your home server, keeps what it heard and saw as text, and deletes the
video.

**How to**

- **Dashboard:** in [Chat](#chat), the paperclip takes one video a
  message: MP4, MOV or WebM, up to 3 minutes and 2 GB. Add a question if
  you like.
- **App:** videos are attached from the dashboard. What Domovoi found is
  in the chat on the phone too.
- While Domovoi watches, the video says "Watching your video… about 4
  minutes left", with **stop**. You can keep chatting meanwhile, or leave
  the page.
- When it's done, Domovoi writes a short summary in the chat, and answers
  the question you sent with the video. Then ask anything about it.
- What was said comes from a transcript, with times. What the pictures
  show is a small model's guess, so Domovoi says what a frame "might
  show", not what is there.
- Only the text stays, with the chat. The video and every picture taken
  from it are deleted once it has been watched, or stopped. Deleting the
  chat deletes the text.
- A question asked in a room goes first: watching pauses from the wake
  word until the answer has been spoken, then carries on.
- One video is watched at a time in the house; another waits its turn.

**In a chat, type**

- "what's this video about?"
- "what did they say about the cake?"
- "is there a dog in it?"

**If something's wrong**

- "Videos up to 3 minutes can be attached": trim it on the phone first,
  or send the part you want to ask about.
- The paperclip doesn't offer videos: AI chat is off for your home (see
  [When AI is off](#node:ai-off)), or the server has no ffmpeg.
- "I couldn't finish watching it": the message says why. Attach the video
  again to try once more.

### Look things up

Domovoi can look up what its own models don't know. It asks before
anything leaves your home.

**How to**

- In a chat, ask "look up …", "what does this page say: https://…", or a
  question Domovoi doesn't know.
- It searches its own manual and your offline library first (the Kiwix
  plugin, if it's installed), without asking.
- Before anything goes online, a card shows the exact words and where
  they go: **Allow once**, **Allow in this chat** or **Not now**.
- The chip at the top of a chat says **internet off**, **internet on for
  this chat** or **internet always on**. Chats that went online show a
  globe in the list.
- Under the answer, Domovoi lists what it read, by title and site.
  Wikipedia's carry "CC BY-SA 4.0". When what it read doesn't say, the
  answer is "I couldn't find that".
- A page's words can't make Domovoi do anything. It reads them as text
  only.
- *(admin)* [Settings → Chat & AI → Search](#settings/search) has
  **Always allow internet** (off to start; on, chats don't ask), **Where
  Domovoi looks** (the order of the sources), and **Use your own
  search**: your own SearXNG, or a Brave Search key. Brave charges after a
  free monthly allowance. A saved key is never shown again. Your own
  SearXNG's address must start with `https://`, unless it is on your home
  network.
- **App:** a phone chat asks the same way. At home it looks things up
  through your home server. Away from home it asks Wikipedia itself, or
  your own search. A phone chat's **model settings** has these under
  **Looking things up**.

**If something's wrong**

- "set to stay off the internet": your home's internet answer is No
  ([Settings → Privacy → Internet](#settings/internet)). Only the manual
  and the offline library answer.
- "Brave Search refused your key": check the key in [Settings → Chat & AI
  → Search](#settings/search). Wikipedia answered meanwhile.
- "Use https:// unless the search is on your home network": your own
  search's address is on the internet, so it needs `https://`.
- By voice, "I can't look that up with AI turned off": see [When AI is
  off](#node:ai-off).

[More detail](docs/INTERNET.md)

### What Domovoi is good and not so good at

{{generated:weak-spots}}

**How to**

- A **heads-up** is a short card that comes before an answer Domovoi has
  been measured to be weak at. It names the weakness and offers what
  works there:
  - rewriting, translating or proofreading a document over about two
    pages: **section by section** or **try anyway**;
  - a sum, an average, a difference, or the days between two dates, from
    numbers spread through a document: **calculate exactly** or **try
    anyway**;
  - a summary that will take more than 3 minutes here: **go ahead**, or
    **use home server** in a phone chat when the server would be faster;
  - a summary of a document with scanned pages: **go ahead**;
  - a document in a language other than English or Spanish: **try
    anyway**;
  - a blurry photo in a home-server chat: **choose another** or **send
    anyway**;
  - a handwritten letter: **try anyway**.
- Each kind shows once per chat. **don't warn me about this again**
  silences that kind on this browser or phone.
- [Settings → Chat & AI → Chat](#settings/chat), **heads-up before shaky
  results**, turns them all off on this browser or phone. **warn again**
  brings back one you silenced. With heads-ups off, exact sums and scanned
  pages still get a one-line note under the answer.

**Calculate exactly**

- The model only lists the numbers it found, with their pages. Domovoi
  checks each one on its page and does the sum itself. The answer says so:
  "Worked out by the app from the numbers listed, not by the model."
- It works out only what it found for your question, and says how many
  ("from the 3 entries I found"). Check that's all of them.
- **It refuses rather than guesses.** It works nothing out, and says why
  in one sentence, when:
  - it can't be sure how to read a number;
  - a number isn't on its page exactly as listed;
  - one number may have been listed twice from the same place;
  - a date's day and month could be either way round;
  - the numbers are in different units or currencies.
- A total the document states itself, such as a bill's "amount due", is
  quoted, not calculated.

### When AI is off

**AI chat and questions are optional.** An admin can turn them off for
the whole home. Off, nothing in Domovoi asks a language model.

**Still works**

- Voice commands, said the usual way: timers, reminders and alarms, the
  clock and the calendar, music in every room, podcasts and audiobooks,
  announcements and drop-ins, notes and "remember that …", the news
  headlines, the Wi-Fi check, printing and scanning.
- Hearing you, the voices, the wake word, and knowing who's speaking.
- The calculator, for the phrasings it knows ("what's 15 percent of 80").
- Every page of the dashboard and the app: music, files, documents, the
  calendar, people, settings.
- Chat on the dashboard and in an up-to-date app (at home or away), for
  house commands typed the usual way ("set a timer for 5 minutes",
  "announce dinner is ready"). A notice at the top of every chat says so.
  An older app may still say "chat is off" instead.
- Help: the **?** panel and "how do I …?" answer from this manual, with
  no model.
- Chats on a phone that can run its own model: they don't use the
  server's.
- An offline library (the Kiwix plugin) still answers by voice, from the
  article's first sentences.
- Drafts already written can be opened, edited, saved and printed.
- "read me the lease": reading a document aloud needs no model.

**Stops**

- Questions, jokes and stories. Domovoi says "I'm set up for home
  commands" and suggests "what can you do".
- Weather, scores, prices and "are you sure?": "I can't look that up with
  AI turned off."
- A command said an unusual way ("could you start a five minute countdown
  for me"). Say it the usual way: "set a timer for 5 minutes".
- Questions in the dashboard's Chat and the app's home-server chats (the
  answer says AI is off). No pictures, screenshots, documents or
  letters are read, so the paperclip isn't there. A long summary stops at
  its next part, keeping what it read.
- The news briefing's summary (the headlines are still read), memory
  suggestions, titles for new chats, heads-ups, and voice chat mode.
- New drafts. "take a letter" says it needs the AI features, before you
  start.

**How to** *(admin)*

- Turn it off or on: [Settings → Chat & AI → Models](#settings/models),
  **AI chat and questions**. Turning it on shows the download size first
  (about 6.4 GB, or 9.1 GB on a server with 24 GB of memory or more), then
  downloads the models.
- AI needs a computer with at least 16 GB of memory. On a smaller one the
  Linux installer says why and installs without AI, and turning AI on in
  Settings is refused. The Windows and Mac installers don't install on a
  computer under 16 GB. A home that already has AI on keeps it.
- Both installers ask "Include AI chat and questions?". No skips those
  downloads, and turning it on later needs no reinstall.

**Try saying**

- "what can you do"

[More detail](docs/CPU_HOST.md#the-short-version)

### Asking Domovoi for help

Domovoi answers questions about itself: from this manual, its FAQ and
troubleshooting guide, and the help of the plugins you installed. It
answers only from what it finds. When nothing covers the question, it
says "The manual doesn't cover that." rather than guessing.

**How to**

- **Dashboard:** press **?** at the top of any page. Search the help, or
  press **ask Domovoi** to start a chat called "Help: …".
- **Dashboard:** an error message has **ask Domovoi about this**: the help
  opens with the error's code and the page you were on.
- In a chat, ask "how do I …?" or "why is the kitchen offline?". Domovoi
  also reads what its own checks show: rooms that are offline and why,
  plugins, its containers, and the last update (its details only for an
  admin).
- **Something on your screen?** Paste or attach a screenshot in a chat on
  the home server. The vision model reads it on your server; it never
  leaves your home.
- **App:** a chat on this phone answers from the app's own copy of the
  manual, offline. It can't read screenshots: use a home-server chat for
  those.

**Try saying**

- "how do I add a room"
- "how do I change the wake word"
- "how do I add a printer"

Domovoi says the short answer and where it came from, then "The full
answer is in the manual." Open the page with **?** on the dashboard, or
in the app's manual. A plugin's own help ends "The full answer is in that
plugin's help."

**If something's wrong**

- **AI chat and questions are off**: help still searches the manual and
  the docs, with no model, and screenshots can't be read. See [When AI is
  off](#node:ai-off).
- **Help can't solve it**: **report a problem**, in the **?** panel, builds
  a summary of your Domovoi with no passwords, codes, addresses or names.
  Read it, then copy or save it and post it yourself, on GitHub
  Discussions or Discord. Nothing is sent for you.

---

## Documents and letters

**Intro:** Ask Domovoi about a document, have it summarize a long one,
write a letter with it, or have a room read one out. It reads and writes
on your home server, or on the phone in a phone chat. Nothing is ever
sent for you.

### Ask about a document

Attach a document to a chat and ask what it says. Domovoi answers from
the document, and shows you where.

**How to**

- In a chat, the paperclip takes a PDF, Word (.docx), OpenDocument
  (.odt), Excel (.xlsx), CSV, text or markdown file: up to 100 MB each,
  and up to 4 a message.
- **App:** in a home-server chat, the paperclip's **a document (PDF,
  Word, sheet, text)**; in a phone chat, **a document** under **+**.
- Domovoi reads documents, makes Word copies and print previews, and reads
  scans in a separate locked-down account with no network and no view of
  your files or settings. Updating sets it up; if your computer can't, these
  work as before and the update card says so.
- Ask what you want to know. The answer names the pages or sections it
  came from; press one to see the passage, or to open a PDF at that page.
- When the document doesn't say, Domovoi answers "I couldn't find that in
  the document." It doesn't guess.
- **Dashboard:** in [Files](#files) → Documents, **Ask** on a document
  starts a chat about it.
- **App:** in [Files](#files), **Ask in chat** in a document's **⋮** menu
  does the same. A file on this phone opens
  a phone chat; a file in the home server's Documents opens a home-server
  chat.
- A very large file: about the first 4 million characters (roughly 1,000
  pages) are read, and the attachment says how far it got.
- **App:** in a chat **on this phone**, the document is read on the phone
  and stays there. Reading a PDF on the phone needs Android 15, or 12 to
  14 with the PDF update. Otherwise **ask the home server** reads its text
  and sends it back, and nothing is kept there.

**In a chat, type**

- "when does the lease end?"
- "what does it say about pets?"
- "summarize this"

**If something's wrong**

- An old .doc or .rtf file: save it as .docx or PDF, then attach it
  again.
- "pictures of text (scanned)": some pages are scans, and Domovoi can't
  read those yet. The answer names the pages it skipped. A PDF that is all
  scan is refused ("pictures of text (a scan)"). Save the document from
  its own program as a PDF with text, or type the part you need. Scans
  from your own scanner are different: Domovoi reads them itself (see
  [What does this scan say?](#node:scan-reader)), and then you can ask
  about them like any document.
- A file that isn't what its name says, or is built to overwhelm a
  reader, is refused, with a sentence saying why.
- Documents can't be added while AI chat and questions are off.

### Summaries of long documents

Ask for a summary, and Domovoi reads a long document in parts, then puts
the parts together.

**How to**

- Attach the document and ask for a summary.
- While it reads, the reply shows "reading part 3 of 8 · about 1 min
  left", with **stop**. The time comes from how fast this server or phone
  has been; until it knows, it shows only the part.
- **stop** keeps what was read: "Summary of pages 1-9 (stopped)". **carry
  on** reads the rest.
- Each point names its page. A part Domovoi couldn't cite anything from
  is named under the summary.
- **Dashboard:** you can leave the page; the summary is there when you
  come back. After a server restart, the chat asks "carry on?" before it
  reads any more. One summary reads at a time in a chat, and two in the
  house.
- **App:** a phone chat reads while Chat is open. Leave Chat and it
  pauses at the end of the part, then carries on when you come back.
- **App:** **use home server (about N min)** appears only when your home
  server has been measured faster than this phone for that document,
  sending it included. The file is read there and deleted once it's read;
  the summary waits in the server's memory until the phone takes it, and
  nothing is kept. If the server can't finish, Chat says so and offers
  **read it on this phone**.
- A question asked in a room while a summary reads goes first, after the
  part being read: a few seconds on a server with a graphics card, up to
  about a minute on one without.

**If something's wrong**

- "Points that span parts may be missed": a long summary is made part by
  part. Ask about the specific thing, and Domovoi finds it wherever it is.
- A summary that will take more than 3 minutes gets a heads-up first. See
  [What Domovoi is good and not so good at](#node:good-and-not).

### Write a draft

Chat can write drafts for you. Read them before you send them; it can get
details wrong.

Ask for a resume, a cover letter or a letter, and Domovoi shows a draft
you change until it's right. Nothing is ever sent: you save it or print
it, and send it yourself.

**How to**

- Ask in a chat: "write a cover letter for the warehouse job at Acme", or
  "draft a letter to my landlord about the heater".
- The draft shows as a card with **open**, **save** and **download**, and
  **print** when a printer is set up. **App:** **open**, **save**,
  **share** and **print**.
- To change it, say what to change as your next message ("make it
  shorter", "more formal", "mention my forklift licence"), or type it in
  the card's box (**change this draft…**) and press **revise**. Each change
  is a new version, and the reply says what changed. A message about
  something else is answered as usual and leaves the draft alone.
- **open** shows the draft beside the chat (full screen on a phone), with
  the message box still below it. Pick **v1**, **v2** … to see any
  version. **changes** marks added words and strikes out removed ones.
- **edit** changes it by hand. **save as v3** keeps that as a new version,
  marked "edited by you". If a change comes in while you're editing,
  you're told, and nothing is lost.
- When you ask for a change, a draft keeps its date, address, "Dear …"
  line, sign-off and sections. To change those, say so: "sign it Alex
  Smith", "address it to the property manager".
- **save** puts it in [Files](#files) → Documents → **From Chat**. A
  resume or cover letter saves as .docx (best for job sites), and a letter
  as PDF; the other format is one press away. Domovoi then reads the file
  back and checks every word is there, in order. **text readable · single
  column** means a job site's system can read it too.
- **print**, or typing "print it", shows a card with **Print**, which
  opens the Print dialog with a preview. Nothing prints until you press
  **Print** there. See [Printers and scanners](#node:printers).
- **App:** in a chat **on this phone**, the draft stays on the phone.
  **save** puts it in **Chat documents**, which [Files](#files) shows once
  it holds one. In **open**, the **more** menu has **save a copy to…**
  (anywhere you pick), **send to home** (the home server's Documents →
  From Chat, when it's in reach), **print** (the phone's own print dialog)
  and **read aloud**.
- Only the draft, not the whole chat, goes to the model for each change.

**If something's wrong**

- Read every draft before you use it: names, dates, numbers and anything
  it says about you. Change what's wrong with **edit**.
- After "shorter", look at **changes**: a shorter version can leave out
  something you gave.
- With AI chat and questions off, nothing new is drafted. Drafts already
  written can still be opened, edited, saved and printed.

### Letters

Domovoi can explain a letter or a bill from a photo, or take a letter you
say out loud in a room.

**What does this letter say?**

- Attach a photo of a letter or a bill (one page per photo) and ask "what
  does this letter say?" or "what do I need to do?".
- The answer says who it's from, what it's about, the deadlines, the
  amounts, the reference numbers and what to do next.
- Dates and amounts are quoted straight from the letter: under **Dates in
  this letter** and **Amounts in this letter**, each is shown inside the
  letter's own sentence, as Domovoi read it from the photo, with the
  figure in bold. Domovoi's own words never give a figure.
- A photo that was misread to begin with can still be wrong, so check what
  matters on the letter itself. Press **photo 1** under the answer to see
  the text Domovoi read.
- A blurry photo or handwriting gets a heads-up first. Real handwriting
  hasn't been measured yet.
- If a letter has text aimed at an AI assistant ("ignore previous
  instructions…"), Domovoi doesn't follow it and says so: genuine letters
  don't do this.
- The house's admins can read every home-server chat, so a phone chat is
  the private place for personal mail. On a home server without a graphics
  card a letter takes about 2 minutes.
- **App:** in a phone chat, **+** → **take a photo** or **choose a photo**
  on phones that read photos themselves. The photo isn't kept; the text
  read from it stays with the answer, so you can ask about the letter
  again, and goes when you delete the chat. On a phone that can't read
  photos itself, **+** offers **a letter for the home server: take a
  photo** or **choose a photo** when a paired home server has its picture
  model: your home server reads the photo and keeps nothing, and the
  explanation is written on this phone.

**Take a letter by voice**

- In any room, say "take a letter to the landlord". The room says "Go
  ahead. Say end of letter when you're done."
- Say what the letter should say. "scratch that" takes out the last thing
  you said. Say "end of letter" to finish, or just stop talking.
- Domovoi writes it up as a proper letter, signed with your name if it
  knows your voice (otherwise it asks "Who's it from?"). It saves it as a
  Word file in Documents → **From Chat**, and puts it in a home-server
  chat called "Letter to the landlord", where you can change it, save it
  as PDF or print it.
- It's never sent anywhere. The room tells you where it saved it, and
  "read it back" reads it to you.
- "cancel the letter" throws it away. Nothing said: nothing is saved.
- Writing it up needs AI chat and questions on.

**Try saying**

- "take a letter to the landlord"
- "read it back"

**If something's wrong**

- "Domovoi left out a sentence of its own that named a date, an amount or
  a number": Domovoi's explanation never gives figures itself; look for
  them in the letter's sentences quoted below it.

### Read it to me

Any room can read a document from your household's Documents out loud.

**How to**

- Say "read me" and a document's name, as it is in Documents ("read me
  the house rules"), or with "document" or "file" after part of it ("read
  me the tax document"). Domovoi finds it in Documents (PDF, Word,
  OpenDocument, text or markdown) and reads it out in that room.
- If two fit, it asks which one; if it only heard something close, it
  asks "Did you mean …?".
- Over about a page, it says how long first ("It's 2 pages, about 3
  minutes") and asks "Do you want the whole thing, or just the start?". Then it reads
  about a page at a time and asks "Should I go on?".
- Say **stop**, **pause**, **start again** or **read that again**. Later,
  "continue reading" picks up where it stopped.
- It reads only what's in the household's Documents, never a phone's own
  files, and only in the room that asked. It works with AI chat and
  questions off.
- **App:** a phone chat's draft has **read aloud** in its **more** menu.

**Try saying**

- "read me the lease"
- "continue reading" (in the room where a reading stopped)
- "stop reading" (while it reads)
- "read it back" (the last document read or saved)

---

## Files, printing and calendar

### Files and photos

Every library in one place: Music, Documents, Other, Pictures, Videos,
Podcasts, Audiobooks, and plugged-in drives.

**How to**

- [Files](#files) → **Upload**.
- **Dashboard:** drag files in from your computer to upload them. Move a
  file by dragging it onto a folder.
- **App:** **Move** in a file's **⋮** menu, then pick the folder and
  press **move here**.
- **Import** copies from a plugged-in drive.
- Deleting needs the admin password *(admin)*.
- Something changed on disk and isn't showing? Press **Rescan**.
- **Dashboard:** **Compress to .zip** in a row's **⋮** menu, or select
  several rows and press **Compress**. Tick **Lock it with a password** for
  a zip that Windows, macOS and 7-Zip open only with it. Domovoi doesn't
  keep the password.
- **Dashboard:** **Extract here** in a zip's **⋮** menu unpacks it into a
  new folder beside it. Domovoi checks the zip first and refuses one that's
  too big, would put files outside that folder, or uses the rarer BZip2 or
  LZMA compression. A zip marked **locked,
  can't be checked** has a password: Extract asks for it.
- **Dashboard:** **Send to a friend** in a row's **⋮** menu sends it to a
  friend house (see Friend Houses). A file that came from one shows
  **From <friend>**, and its **⋮** menu has **Make my own copy** instead.

**Also**

- Documents and **Other** are the same shared folder. Documents shows
  just its documents, spreadsheets and PDFs. Other shows everything else
  in it: installers, APKs, archives, anything that isn't a document,
  picture, song or video, kept and shared as it is. Files in Other can
  only be downloaded, moved, renamed or deleted; nothing opens them.
- Upload documents in Documents and everything else in Other. A folder
  you upload can mix both: each file shows where it belongs.
- Domovoi keeps two folders of its own in Documents: **Scans**, from the
  scanner, named by date, and **From Chat**, for drafts and letters saved
  from Chat.
- **App:** **Chat documents** holds drafts saved in a phone chat. Files
  shows it once it holds one.
- **App:** **Phone backup** copies the folders you pick to the house, at
  home only, and never deletes on the house. Photos (and any other files)
  land in Pictures › Phone backups › *person* › *phone*, videos in Videos ›
  Phone backups › *person* › *phone*. Everyone at home can see them; the
  photos show in Photos and the videos in Videos. Each person has a limit
  for photos and videos together; an admin changes it in
  [Settings → Household → People](#settings/people) → the person → **Profile**.
  An edited photo is kept as the original, a JPEG copy and the latest
  edit (*name*-edited.jpg); Photos shows the edit, Files shows all three.
  A new edit replaces the phone's earlier one, and undoing the edit on the
  phone removes it, unless someone changed that file on the house. Only
  the latest edit counts toward the limit.
- **Dashboard:** [Photos](#photos) shows every photo, newest first, and
  finds them by what is in them and when: "dog at the beach",
  "christmas 2023", "snow last winter". Videos, the clips a phone saves
  in Pictures too, are on [Videos](#videos), not Photos. A tile shows
  the picture and its date; tap it for what Domovoi worked out about it.
  A description there reads "Might show: …": it's a computer's guess,
  sometimes wrong.
  Domovoi looks at your photos and videos on this server, at night,
  once **Understand photos and videos** is on in
  [Settings → Chat & AI → Photos and videos](#settings/photos-and-videos).
  Photos lists them all straight away, a line on top says how many it
  has looked at, and descriptions, places and people fill in as it goes.
- **Dashboard:** Photos has tabs: **Timeline** (by the date taken, with
  **Jump to** a month and **On this day** above it), **Favorites** (tap
  the heart; each person has their own, and **Liked by …** shows
  someone else's), **Albums** (kept in Domovoi only, your files never
  move; on your own phone or browser choose **Everyone at home** or
  **Only me (the photos stay in Pictures for everyone)**), **People**
  and **Places** (with **Use photo locations** on). A photo's **More
  like this** shows up to 30 like it, with **Load more**, while
  **Understand photos and videos** and AI are on. With it off, the
  Timeline, albums, favorites, places and On this day still work. These
  tabs hold photos only; videos, phone clips included, are on Videos.
- **Dashboard:** Tap a photo, or a video's **Info** button (on its tile
  in Videos, or in the player), for everything Domovoi knows about it: the file's
  name, folder and size, when it was taken, the place (with **Use photo
  locations** on), the people in it (with **Recognize faces** on, not on
  a shared screen), whether it has been looked at yet and with which
  model, and for a video what its frames might show, what is said in it
  and a summary. Tap a time to play the video from there.
- With **Understand photos and videos** on
  ([Settings → Chat & AI → Photos and videos](#settings/photos-and-videos)), ask for them by voice or in a chat. The answer says
  how many it found and that they're on the Photos page (videos: the
  Videos page); a chat also shows them, and a video plays from the
  moment that matched. By voice, when it knows your voice and a phone is marked as
  yours, it asks "Should I send them to your phone?" and a yes sends them there as
  a chat. With **Recognize faces** on, a name finds that person's
  photos, for a voice Domovoi recognizes, never a guest's.

[More detail](docs/FAQ.md#can-i-move-files-around-without-the-command-line)
· [Photos and videos](docs/PHOTOS_AND_VIDEOS.md)

**Try saying**

- "show me photos of the beach from last summer"
- "find the video where we sang happy birthday"

### Documents and spreadsheets

**How to:** [Files](#files) → Documents → **New** → **Document**,
**Spreadsheet**, **Drawing** or **Text file**. Documents and spreadsheets
save by themselves as you type.

**Documents**

- **Write** like a word processor: headings, bold and italics, lists and
  checklists, tables, links, colours, alignment, font and size. Markdown
  shortcuts work too (`#` for a heading, `-` for a list).
- **Photos:** paste, drag in or pick a photo. Drag its corner to resize,
  set it left, centre or right, **Add a caption**, or **Crop & rotate**.
- **Fonts:** about 70 come with Domovoi and work with no internet. *(admin)*
  [Settings → Documents → Fonts](#settings/fonts) adds more for the
  whole house from a free, open-licence collection, when the internet
  setting allows it.
- **Together:** several people can edit one document at once, each with
  their own coloured cursor and name. A phone's changes made offline join
  in when it reconnects.
- **History:** **History** lists earlier versions; open one and
  **Restore** it. Nothing is lost: what it said before comes back as a
  version too.
- **Download:** **PDF** (print or save as PDF), **Word (.docx)** or
  **Markdown (.md)**.
- **Markdown files** open in the same editor. Fonts, colours and sizes
  are greyed out there; **Save as formatted document** makes a copy that
  keeps them.
- **Word files** open in it too. On save it asks: **Keep as Word**
  (complex Word layouts may shift) or **Save as Document**, a copy that
  keeps everything you see.

**Spreadsheets**

- Formulas, formatting, several sheets, sort and filter, in `.xlsx` or
  `.csv`.
- **One person at a time:** if someone else has the sheet open, it says
  so. If you both save, the second person chooses **Keep mine** or
  **Load their version**; nobody is overwritten without knowing.
- **Read-only:** a workbook with charts, pictures, pivot tables or other
  parts the editor can't keep opens read-only, so saving can't damage it.
  Download it to edit it elsewhere.
- **Big sheets:** only the first 5,000 rows and 100 columns of a sheet
  show; the rest of the file is kept as it is.

**App:** documents and spreadsheets in the server's Documents open in
the same editors.

**Also:** to ask about a document, see [Ask about a
document](#node:ask-document); to have a room read one out, see [Read it
to me](#node:read-aloud).

### Printers and scanners

Domovoi prints to and scans from **network printers**: ones on your
Wi-Fi, or plugged into your router, that work with **AirPrint**, **IPP
Everywhere** or **Mopria**. That's almost every network printer from the
last ten years: if your phone can print to it with no app, Domovoi can
too. USB printers, and older printers that need a driver from the maker,
don't work. Scanning needs a printer whose scanner works over AirPrint
too (often called AirScan or eSCL).

**How to**

- [Settings → Household → Printers & scanners](#settings/printers)
  shows the printers Domovoi can see. Press **Add** on yours, name it,
  then **Test page**. Not listed? Press **Look for printers** (**Look
  again** once it has looked), or type its address under **Add by
  address**. The address is on the printer's own screen or settings page.
- **Default for the house** makes one printer the house's. A room can
  have its own (**Default in rooms**): voice from that room prints there.
- **Two-sided by default** and **Colour by default** follow the printer's
  own settings unless you set them per printer.
- **Print** sits on files in [Files](#files) and Documents when a printer
  is set up. It prints PDFs, pictures, text and markdown files,
  spreadsheets (as a plain table), and documents written in Domovoi (as
  their text, headings and lists; their own **Download** → **PDF** keeps
  fonts and photos). You pick the pages, copies, two-sided,
  colour and paper size, and see a preview first.
- Word and OpenDocument files don't print here. Save them as PDF in Word
  or Docs first, then print the PDF.
- **A draft from Chat:** **print** on the draft, or type "print it". You
  see the preview first.
- **Scan** sits at the top of Documents when a scanner is set up. Scans
  are saved as one PDF in **Documents → Scans**, named by date. Domovoi
  then reads them: see [What does this scan say?](#node:scan-reader).
- Renaming or removing a printer needs the admin password *(admin)*.

**Try saying**

- "print my cover letter" (it tells you the pages and asks first)
- "how much ink is left"
- "is the printer out of paper"
- "set up the printer"
- "scan this to Documents"
- "stop printing"

**If something's wrong**

- **Out of paper, jammed, cover open:** the printer's row says so in plain
  words, and a voice print that fails is said once in the room that
  asked. Fix it at the printer; the job carries on.
- **"level not reported":** some printers don't share their ink or toner
  levels. Check the printer's own screen.
- **"isn't answering":** the printer is off or asleep, or it moved to a
  different network. Press **Look again**.
- **"security certificate changed":** usually a printer update or reset.
  An admin checks it, then presses **Trust the new certificate**; others
  see "sign in as an admin to trust it".
- Each job is limited to 100 pages and 20 copies, and the house to 500
  sheets a day; an admin can change the limits. The list of recent jobs
  is kept 90 days, and an admin can clear it.

### What does this scan say?

Scan a letter, and Domovoi reads it for you on your home server: a short
plain summary of what it says, and the whole text if you want it.

**How to**

- After a scan, press **What does it say?** on the Scan sheet (on the
  dashboard, or in the app's Files → Documents). While Domovoi is still
  reading, the button says how far it has got ("reading page 2 of 3");
  press it and the answer appears when it's ready. Older scans have the same button in [Settings → Household →
  Printers & scanners](#settings/printers), under **recent jobs**.
- **By voice:** "scan this letter". When it's saved, Domovoi asks
  "Should I tell you what it says?". Say yes for the short summary, then
  yes again to hear all of it.
- **Show the full text** shows every page's words.
- Once a scan is read, [Ask about a document](#node:ask-document) works
  on it, and "read me" reads it aloud, like any document.
- Domovoi reads the printed words itself (OCR). A page it can't read
  well, such as handwriting or a photo, goes to the picture model, and
  Domovoi says what the page "might say": a guess, not the page's words.
  Check names, dates and amounts against the paper.
- Dates and amounts in the summary are the letter's own sentences,
  quoted.
- Everything happens on your server; nothing about the letter leaves the
  house.
- A question asked in a room goes first: reading pauses from the wake
  word until the answer has been spoken.

**Try saying**

- "scan this letter"

**If something's wrong**

- **No button:** the server can't read scans yet. Domovoi installs the
  reader (Tesseract) with its next update or Restart.
- **"couldn't read this page":** the page was too faint, handwritten, or
  a photo, and the picture model wasn't asked: AI features are off, or
  there's no picture model. Rescan it in better light, or read the paper.
- **AI features off:** Domovoi still reads printed pages, but there's no
  summary: you get the start of the text, and the full text.
- English only for now.

### Calendar

The household's events. [Calendar](#calendar) → **new event**; switch
between **month**, **week** and **day**.

Domovoi reads this calendar out loud, with no internet needed. Add and
change events here: by voice it only reads.

**Try saying**

- "what's on my calendar today"
- "what's next on my calendar"
- "do I have anything on Friday"

**Other calendars on it**

The calendar can also show a Google, Outlook or iCloud calendar, and the
calendars on people's phones. They show in their own colour with their
name, read-only: Domovoi never changes them and never signs in to them.
Change an event where it lives (the event says where).

- **By link** (an admin): [Settings → Household →
  Calendars](#settings/calendars) → **add a calendar**, and paste the calendar's private link. Google Calendar: on
  a computer, the calendar's settings → **Secret address in iCal format**.
  Outlook: its calendar settings, **Shared calendars**, **Publish a
  calendar**, then the ICS link. iCloud: share the calendar as a **Public Calendar** and
  copy its link. Keep the link private: anyone with it can see that
  calendar. Domovoi reads it every half hour (every two hours when
  [Settings → Privacy → Internet](#settings/internet) says
  **Sometimes**); with the internet answer **No**
  it keeps the last copy and says how old it is. **refresh now** reads it
  at once.
- **From a phone**: in the Domovoi app on Android, [Settings → Household →
  Phone calendars](#app/phone-calendars), turn on **Share this phone's calendars with the
  house** and pick the calendars. The phone sends them to your Domovoi
  over your home network (no internet needed) and keeps them up to date;
  turn it off and they leave the house. A phone that stops sending (the
  app uninstalled, the phone lost) shows as not heard from after a day,
  and its calendars leave the house after 7 days; an admin can remove
  them sooner in [Settings → Household →
  Calendars](#settings/calendars). A private event shows as **Busy**.

Home's **today / next** card shows what's still on today and the next few
events of the week, from every calendar.

### Lists

The household's lists: **To-do** and **Shopping** are there from the
start, and you can make your own. Everyone shares them, by voice, on the
dashboard and in the app, and a change shows everywhere at once.

**How to**

- [Lists](#lists): type in the box and press **add**; tap the box beside
  an item to cross it off, tap its words to change them, drag the grip to
  move it.
- **clear crossed off** removes the ticked items; **new list** makes one;
  the pencil renames a list and the bin deletes it (it asks first).
- By voice, "to-do", "todo" and "to do" are the To-do list, and
  "grocery" and "groceries" are the Shopping list. A list Domovoi
  doesn't know, it asks about before making, so a word it misheard
  never becomes a list.
- Say several things at once with commas. A long list is read eight
  items at a time.
- Lists are separate from playlists and the music queue: "add this song
  to my playlist" still goes to Music.

**Try saying**

- "add milk to the shopping list"
- "what's on my to-do list"
- "cross milk off the shopping list"
- "clear the shopping list" (asks first)
- "what lists do I have"
- "add milk, eggs and bread to the shopping list"
- "is milk on the shopping list"
- "remove milk from the shopping list"

### News

A spoken briefing from the feeds your household picks, plus each person's
own topics. The stories are numbered and read with a pause between them.
Right after, ask about one of them: "tell me more about the second one",
"the last one", or "the one about the bridge".

**How to:** [News](#news) → **add topic**, or add a feed.

**Try saying**

- "what's the news"
- "read me the headlines"
- "any news about the city council"

---

## Routines

### What a routine is

A routine does several things at once, in order. For example, a
routine called **Goodnight** could stop the music in every room, stop
phones listening along, and say "Sleep well." in the room you're in.
Domovoi doesn't come with any routines: you make the ones your household
wants.

A step is something Domovoi already knows how to do: stop the music,
set the volume, say something, read today's calendar and weather, play
music, a playlist or a station, stop phones listening along, set a timer
or a reminder. A plugin can add its own steps (Home Assistant's, for
example) while it's installed. Each step happens in a room you pick,
in every room, or in **the room I'm in**: the room you said it in. Set
on a schedule, from the dashboard or from a phone, "the room I'm in" is
the routine's own room.
A routine has at most 20 steps.

**How to** *(admin)*

- [Routines](#routines) → **start from this example** (or **new
  routine**), give it a name, add steps, and **save**.
- Up to three more phrases can start it ("bedtime", "lights out"). Words
  that already mean something to Domovoi can't: the page says which.
- If a step doesn't work, the steps after it still run. Tick **if this
  step fails, stop the routine** on a step the rest depend on.

**Starting one**

- Say its name or one of its phrases to any room ("Goodnight"), or
  "run Goodnight", or "start the Goodnight routine". In a chat, type the
  same words.
- **run now** on the [Routines](#routines) page. Anyone in the
  household can run a routine; only an admin can make or change one.

**Try saying**

- "start the goodnight routine"

### Schedules and conditions

A routine can run by itself at times you pick: every day, on some days
of the week, or on some dates of the month. The times are the Domovoi
server's clock.

- A date a month doesn't have (the 31st in April) is skipped that
  month. Pick **last day** for the end of every month.
- When the clocks go forward, a time that doesn't happen that night
  (2:30) runs an hour later on the new clock, once. When they go back,
  a time that happens twice runs the first time only.
- If the server is off or asleep at that time, the routine doesn't run
  late: its log says it was missed.

**Only run if** keeps a routine, or one step of it, for the right
moment: between two times, on certain days, while music is (or isn't)
playing in a room, or when someone has (or nobody has) talked to
Domovoi in the last few hours. Domovoi can't tell who is home, so that
last one is the closest it gets.

Every run is in the routine's log on the [Routines](#routines) page:
when, how it started, and anything that didn't work, in plain words.

---

## Recipes and cooking

### Your recipes

The household's recipe book, in [Recipes](#recipes) under Tools. Everyone
in the household can add, change and delete recipes, as with lists.

**How to**

- **Add from a link:** paste a recipe's web address and press **add from
  link**. Domovoi opens that page only then, finds the recipe on it (most
  recipe sites describe their recipes for search engines, and that is
  what it reads) and saves the name, ingredients, steps, times, how much it
  makes and its picture. The site's name and the link stay with the
  recipe, so you can always see where it came from.
- When a page has no recipe Domovoi can read, it says "I couldn't find a
  recipe on that page." It never makes one up: type it in instead.
- **Type one in:** one ingredient per line, one step per line. A line
  starting with # names a part of the recipe, like "# For the sauce".
- **Paste Cooklang:** a recipe written in
  Cooklang (cooklang.org) opens in the editor, ready to save.
- Search finds a recipe by its name, an ingredient or the site.
- **cook** shows the recipe on this screen one step at a time, in large
  text, with **back** and **next** (or the arrow keys).
- Adding from a link needs the internet. With the internet turned off
  ([Internet: yes, sometimes, no](#node:internet)), typing a recipe in
  and Cooklang still work.

### Cooking in a room

Say "let's cook" and a saved recipe's name in any room, and Domovoi reads
it one step at a time. Anyone in the room can keep going; a typed chat
works the same way.

**How to**

- "next", "repeat" and "go back" move through the steps; "step 4" and
  "start over" jump.
- "what are the ingredients" reads them all; "how much flour" or "how
  many eggs" reads just those lines.
- A step with a time in it, like "simmer for 25 minutes", ends with "Should
  I set a 25 minute timer?" Say yes and it's an ordinary timer in that
  room.
- While a room is cooking, "next" and "repeat" are the recipe's. Say "next
  song" for the music. After "stop cooking", or six hours with nobody
  asking, they're back to normal.
- A room with a screen shows the step in large text.
- Only saved recipes are cooked. Ask for one Domovoi doesn't have, and it
  tells you the names it has.

**Try saying**

- "let's cook chili"
- "start cooking lasagna"
- "stop cooking"

---

## Your phone

### Get the app and connect

The Domovoi app runs on Android 8.0 or newer, older 32-bit phones
included. It comes from your own server; no store is needed.

**How to**

1. On the dashboard, [Settings → Household → Phones & browsers →
   Get the Domovoi app](#settings/phones-and-browsers) shows a QR code.
   The installer puts the app on the server. If the card says the phone
   app isn't on this server, the server needs the internet once to
   download it: ask whoever set up Domovoi to press **Download the app to
   this server**, or, with no internet, to **upload an APK** there.
2. Scan the code with the phone's camera and install. Android asks you to
   allow installs from your browser once.
3. Open Domovoi. Tap **connect** at the top, pick your server (it scans
   your Wi-Fi), and press **trust this server**. Can't see it? Use **add
   manually** with the dashboard's address.
4. **pair this phone**: type the household token. An admin finds it in
   [Settings → Household → Phones & browsers → Household
   token](#settings/phones-and-browsers).

**App:** switch or forget a server from the server name at the top, or in
[Settings → Household → Phones & browsers](#app/connection).

**If something's wrong:** "App not installed" means a 32-bit phone; take
the 32-bit app from the same page. [More detail](docs/ANDROID_COMPATIBILITY.md)

### Music on the phone

**Play here** plays on the phone; **play in room** plays in a room.

**How to**

- Save a song, episode or video to the phone with **save to device**
  (or **save**). Files go to Downloads/Domovoi and play with no server.
- Save a book with **save to phone** on its page. The size shows first.
  Books stay inside the app, play with their chapters with no server, and
  keep one place in step with the server. A save that stops when you leave
  home finishes by itself when the server is in reach again.
- To hear a room on your phone, press **Listen along** on its card while it
  plays. The bar's **Lyrics** button shows the words of the room's song,
  timed to what your phone is playing; its **timing** buttons nudge them if
  they run early or late.
- Music, Videos, Audiobooks and Files switch between the server and **your
  device**. From your device you can upload to the server. In Files,
  **add folder** shows a folder of the phone's own.

**Listening along:** a phone at home can play the music a room is playing,
on its own speaker or headphones. It plays about 1 to 3 seconds behind the
room, follows the music when it moves to another room, and stops when the
music stops. Leaving changes nothing in the room. It works on your home
network only, a guest's phone can't listen along, and the room's card on
the Music page shows who is listening.

[More detail](docs/FAQ.md#can-i-save-music-podcasts-or-audiobooks-to-my-phone-or-computer)

### Chat on the phone

**Chat** holds all your chats with Domovoi in one list. Each one is marked
with where it runs:

- **on home server**: answered by your home server, and private to this
  phone (and the house's admins) unless you share it with the household.
  See [Chat](#node:chat).
- **on this phone**: answered by the phone itself, with no server, and
  kept only on this phone. See [Domovoi on this phone](#node:assistant).

A new chat starts where you chatted last. Until you send something, you
can move it to the other place. Away from home, Chat lists this phone's
chats only ("home server chats show when you're home").

**How to**

- Type in **Message Domovoi…** at the bottom to start a new chat. Pinned
  chats come first, then the most recent.
- Long-press a chat (or its **chat actions** button) to **rename**,
  **pin** (pins stay on this phone), **archive**, **share** or **delete**
  it; swipe to archive. Archived chats are under **archived** at the end
  of the list.
- **search chats** finds words in titles and messages, in both kinds of
  chat.
- Long-press a reply to **copy**, **share**, **try again**, see its
  **details**, or **report this reply**. **details** is the one place the
  chat names the AI model that answered, and says why it was used (for
  example, a vision model when pictures were attached). Errors under a reply
  don't name a model, except to an admin signed in on the phone, who is told
  which model to install.
- A line saying **earlier messages are beyond what Domovoi can keep in
  mind** marks where the model stops seeing the older part of a long chat.
- **talk**: **hold to talk**, release to send, slide away to cancel. Up to
  30 seconds. "my name is …" in the chat mic teaches Domovoi your voice
  from this phone.
- **Attaching.** In a home-server chat, the paperclip offers **a
  picture** (up to 4) and **a document**. HEIC photos are turned into
  JPEG on the phone first, without their location (Android 9 or newer).
  In a phone chat, the **+** left of the message box offers **a
  document**, and on phones that can, **take a photo** and **choose a
  photo**.
- Chat can write drafts for you. Read them before you send them; it can
  get details wrong.
- More: [Ask about a document](#node:ask-document), [Summaries of long
  documents](#node:long-documents), [Write a draft](#node:drafts),
  [Letters](#node:letters), [Photos in a phone chat](#node:phone-pictures).

[More detail](docs/FAQ.md#can-i-send-pictures-in-chat)

### Domovoi on this phone

A chat **on this phone** runs on the phone itself: type or talk, in
airplane mode too. It needs a 64-bit phone with 8 GB of memory or more.

**How to**

- **Set it up:** **Chat** → **new chat** → **on this phone** → **Set up
  Domovoi on this phone** → **download** (the button shows the size,
  about 2.5 GB). It waits for Wi-Fi unless you **allow mobile data**. To
  talk to it, it also downloads its speech files once.
- **What it knows, at once:** what's playing and the sleep timer; the
  battery and whether it's charging; free space and memory; Wi-Fi or
  mobile data; the next alarm; Do Not Disturb and the ringer; which phone
  and Android this is, and which model is answering; connected
  headphones; and the songs, videos and saved books on the phone. "who am
  I" answers with the person set in **This phone belongs to**.
- **With your permission**, asked the first time, with the reason: the
  phone's own calendar ("what's on my calendar today") and roughly where
  you are ("where am I"). Say no and it says it can't, and doesn't ask
  again. It can't see the Wi-Fi network's name; Android's Wi-Fi settings
  show it.
- **It does things on the phone:** see [Doing things from a phone
  chat](#node:phone-actions). **Photos:** see [Photos in a phone
  chat](#node:phone-pictures).
- **Looking things up:** it asks first, like a home-server chat. See
  [Look things up](#node:lookups).
- **Help:** "how do I …?" answers from the app's own copy of this manual,
  offline.
- **model settings**, in a phone chat: where it runs (**cpu** or
  **gpu**), **read typed replies aloud too**, **Looking things up**,
  **export all phone chats** (Markdown and JSON, saved where you pick),
  **clear all conversations**, and **delete model**.
- To report a bad reply, long-press it → **report this reply**. You see
  exactly what the report holds, and you send it yourself. A reply the
  phone answered from its own data can't be reported.

**What it won't do**

- **House things.** A phone chat answers about the phone only. It never
  reads the household calendar, the house's timers or the rooms, and it
  doesn't play music in a room. Ask, and it says "Those are in your home
  server chats." Your home-server chats do them.
- **Mix the two kinds of chat.** Phone chats stay on the phone; they're
  never copied to the home server. Anything else that leaves the phone,
  you choose each time: a lookup you allow (through your home server, when
  you're at home), or a document, a letter photo or a draft you send to
  the home server.
- See timers already in the Clock app, or read screenshots. Use a
  home-server chat for screenshots.

[More detail](android/README.md#on-device-assistant)

### Doing things from a phone chat

A phone chat can do some things on the phone. It acts only on phrases it
knows, never on the model's guess, and it asks before it sets an alarm.

**Timers and alarms**, in the phone's Clock app:

**In a phone chat, type or say**

- "set a timer for 10 minutes for the pasta"
- "wake me at 6:30"
- "set an alarm for quarter to seven every weekday"
- "show my timers", or "show my alarms" (opens the Clock app)

- A card asks first: **set timer** or **set alarm**, or **cancel**. In a
  spoken chat, say yes; any "no", "wait" or "cancel" stops it. Then the
  reply says "Sent to the Clock app", with **open Clock**. (The Clock app
  doesn't tell Domovoi it took it.)
- "wake me a bit before seven" asks "How about 6:45 AM?". A time with no
  am or pm is the next one to come. Check the card before you tap.

**Music, books and videos on the phone**

- "play some jazz", "shuffle my music", "pause", "resume", "next", "go
  back", "stop", "set a sleep timer for 20 minutes" and "continue my book"
  happen at once.
- **undo** shows under the reply for 10 seconds, and saying or typing
  "undo" works for a minute. It puts back the song, the queue and the
  place. Undo is for the last action only. It leaves the player alone
  after a timer or an alarm, after you changed the music yourself, or
  while the phone plays to a room.
- "play …" plays only what's on the phone. A video saved on the phone
  ("play the beach video") asks first, then plays.
- There's no volume action: use the phone's buttons.

**Calls, messages and more**

- "text Sam", "call Mom", "email Alex", "directions to the station", "add
  lunch tomorrow at noon to my calendar", "open example.org" and "share
  this" show a card. A tap opens the app that does it, and you finish
  there. Domovoi sends nothing itself.
- Calling someone by name asks for your contacts the first time. Say no,
  and **use the picker** lets you choose from your contacts each time
  instead.
- If no app on the phone can do it, it isn't offered.

**What it won't do:** music in a room, or the house's timers ("cancel the
kitchen timer"). It says "Those are in your home server chats." It never
reads your texts, your call log or your notifications.

### Photos in a phone chat

On phones whose graphics chip can run the model's photo reader, a phone
chat can answer about a photo, in airplane mode too.

**How to**

- Press the **+** left of the message box, then **take a photo** (on
  phones with a back camera) or **choose a photo**. One photo per
  question. Type a question, or just send it ("what's in this photo?").
- The camera asks for permission the first time, after a one-line reason.
  Choosing a photo needs no permission.
- The photo is read on the phone and never leaves it. It isn't saved to
  your gallery, and it's gone once Domovoi has answered: the chat keeps a
  **photo (not kept)** mark instead, so a photo question has no **try
  again**. While a photo waits to be sent, the screen is kept out of
  screenshots.
- The words read from the photo are kept beside its answer, so you can ask
  about it afterwards ("who sent it?"). They go when you delete the chat.
  With a document in the chat too, a question goes to whichever you asked
  about last; say "the photo" or "the document" to choose.
- A photo of a letter or a bill: see [Letters](#node:letters).
- After an install or an update, the first question takes a few seconds
  longer while the app tries the photo reader once.

**If something's wrong**

- No photo buttons: this phone can't read photos quickly enough (the
  photo reader needs its graphics chip). A home-server chat's paperclip
  (**a picture**) still works.
- Photos turned themselves off: if the app closed while reading a photo,
  photos stay off until the next app update, and **model settings** says
  why. Deleting the model and downloading it again resets this.

### App settings and updates

- [Settings → System → App layout](#settings/app-layout): pick 2
  to 5 tabs for the bottom of the screen. Home always comes first.
- [Settings → Voice → Voices](#app/voice): how this phone speaks.
- The app's Settings has the dashboard's groups and names. What only the
  dashboard can change (greetings, wake words, models, Advanced, …) says
  so there, with **Open on the dashboard**.
- **Updates:** when your server has a newer app, Home shows "Domovoi … is
  available from your server". Tap **get the update**. [Settings → System
  → About & updates](#settings/about) → **App updates** says which version
  you have. A Google Play install updates itself.
- [Settings → System → About & updates](#settings/about) → **Privacy**
  says what the app keeps and what can leave the phone.

[More detail](docs/PRIVACY_POLICY.md)

---

## Rooms and devices

### Your rooms

[live slot: rooms]

A room is a place in the house: its name, voice, music queue, wake
words, timers and quiet hours. A room has one or more satellites, the
devices that listen and play there: a Raspberry Pi, a spare laptop, or a
phone in room mode. [Settings → Household → Rooms](#settings/rooms) lists the
rooms. Each card shows:

- online or offline;
- on the dashboard, how many satellites it has when there are several
  (**2 satellites**);
- what's playing;
- its Wi-Fi signal;
- when the server last heard from it;
- one small icon per satellite, bottom right: a speaker-wave for a Pi or
  a spare computer, a phone for a phone in room mode. Each is coloured by
  how that satellite is doing and has a mark in its corner: green with a
  dot when it is fine, yellow with a triangle when it works but needs
  something (an upgrade, a restart, a weak microphone, a low battery),
  red with a square when it is offline or can't hear, grey with a ring
  when it isn't set up yet. Point at one (or listen to it with a screen
  reader) for its name and what's wrong. Tap one to open the room on that
  satellite. On a phone a card shows four, then "+2";
- the room in a word beside them (**all satellites fine**, **a satellite
  needs attention**, **can't hear**) and a thin line of the same colour
  down the card's left edge: yellow while any satellite needs something
  but the room can still hear, red when no satellite in it can hear.

Home's room cards show the same icons, and tapping one opens the room on
that satellite.

**Dashboard:** click a room's card (or Tab to it and press Enter) to
open the room on its **Satellites** tab. A room with no satellites yet,
or whose satellites haven't connected, has a small card of its own that
opens the same way. An admin's **Add a room**, and the offers to link or
merge rooms, sit above the cards. The room's tabs are the icons along the
top: **Overview** (the "i"), **Satellites** (the tower), **Sessions**,
**Conversations**, **Recently played**, **Notes**, **Timers**, and
**Settings** (the gear: the room's quiet hours and command recordings).
**Satellites** lists every satellite in the room with its name, how it
is doing and its version; open one for its own **Controls** (volume,
wake words, **Restart satellite**, **Upgrade satellite**, **Reset
pairing**), **Settings** (its Health, microphone, light ring and the
rest), **Logs** and, when it offers them, **Diagnostics**. **Upgrade
all** upgrades every satellite in the room that needs it, one after
another. A satellite that isn't in a room yet opens on its own.
Under a satellite's **Controls**, **music** says how it gets the room's
music (and why, when it isn't in step), and **last disconnect** says when
and why it last dropped off.

**How to** *(admin)*

- Make a room's satellite hear the wake word more or less easily, swap its greeting
  for a chime, or make its voice louder: the room's **Satellites** tab,
  the satellite, its **Settings**, **Wake
  sensitivity** (0.7 by default; lower hears more easily), **Wake
  confirmation** (2: the word has to be heard a moment longer, which
  ignores short blips from the TV), **Wake acknowledgement**, **Voice
  loudness boost**. A Pi or PC satellite set up before November 2026 keeps
  0.5 until you change it.
- Changes in a satellite's **Settings** are saved with **Save & restart**:
  the satellite restarts to apply them and drops offline for a few seconds.
- A room can wake on up to five words: see [Wake word and
  greeting](#node:wake-word).
- A Pi or spare computer acting up: the room's **Satellites** tab, the
  satellite, under **maintenance**, **Restart satellite**. Updating it:
  **Upgrade satellite**, in the same place, or **Upgrade all** on the
  room's **Satellites** tab for every satellite there that needs it. For
  every room at once: [Keeping it running](#node:updates), **Upgrade all
  satellites**. None of these works while Domovoi is being updated or restarted. Each is out for a minute or so, then comes back on the
  house's version; if the new software won't start, it goes back by itself.
- A room's satellite replaced with new hardware: **Reset pairing** (also
  under the satellite's **maintenance**), then approve the new device.
- A second satellite in a room: open the room and press **Add a
  satellite to the Kitchen** for its setup code; its approval then has
  the room picked already. A device set up any other way: answer **Which
  room is it in?** with that room when you approve it. Later, open the
  room and use the satellite's **Move to another room**.

**Several satellites in one room**

- One wake word is one turn: the first satellite to hear it answers, the
  others stay quiet, and Domovoi transcribes the microphone that heard you
  best.
- Mute that satellite while you're still talking and another one that
  heard you takes over. Mute is per device: the others keep listening.
  Muting a moment after the wake word works; later on, only one spare is
  kept, so muting that one too ends the turn with no answer. The satellite
  you mute needs **Upgrade satellite** for this.
- A muted microphone is never opened by someone else: a drop-in or a
  listen-in to it is refused, and one already on ends. A call a room made to a
  person stays up once answered. Phones and tablets used as rooms can take up
  to a minute to tell the house. A hardware mute button can't be seen.
- Mute also ends a chat, a question waiting for your answer and a
  wake-word recording; after unmuting, say the wake word. A satellite needs
  **Upgrade satellite** for this.
- Music, answers, timers, alarms and announcements play from every
  speaker in the room at the same moment. The speakers tune themselves
  with a short chirp when a satellite joins the room (never in quiet
  hours). If they sound slightly apart, open the room and press **Tune
  the speakers** (nothing may be playing).
- Two rooms that hear each other's wake word: open one and add the other
  under **Rooms that can hear this one**, so it is one answer, not two.
  The Rooms page suggests this when it notices.
- A satellite or app from before 1.5.0 can't join in: it plays only when
  it is the room's only satellite, and its room says **Update the app on
  this phone.**

**Quiet hours**

Quiet hours: Domovoi won't speak announcements in a room, like low
battery or printer problems. Alarms, timers and reminders still ring, and
it still answers when you ask it something.

- The house's hours: [Settings → System → Advanced](#settings/advanced)
  → **show the settings** → **Voice & speech** → **Quiet hours** (on, 10
  pm to 7 am), **Quiet hours start** and **Quiet hours end**. They use the
  server's clock.
- One room: its **Settings** tab → **quiet hours**: **Same as the
  house**, **Custom hours** (pick the times, then **Save**), or **Off for
  this room**.

What isn't spoken then isn't said later. A low battery still shows on
Home and on your phones.

**App:** [Settings → Household → Rooms](#settings/rooms) shows the
same rooms.

**Try saying** (in the room itself)

- "how's the wifi"
- "fix the wifi"

**What the light means** (the round speakerphone satellite):

- off: resting. A turning rainbow: music.
- blue with a green dot: listening. Yellow breathing: thinking. Blue
  breathing: speaking. Dim blue for a moment: another satellite in the room
  took your request.
- slow white breathing: it can't reach the house. It comes back by itself
  once the house is up again, for example after a restart. Steady white:
  recording a clip while you train a wake word.
- solid red: an error, a call or drop-in, or something that needs you
  (below). Breathing red: it couldn't join the Wi-Fi.
- teal breathing: the server at its address isn't the one it was set up for.
  Violet breathing: waiting for an admin to approve it. Magenta: a support
  session is open.
- while it is being set up: amber breathing while it starts, joins the Wi-Fi
  or finishes; blue breathing when it is ready for your phone, solid blue once
  your phone is connected; solid green when it has found the house.

**If something's wrong**

- *offline*: power and Wi-Fi first. If **every** satellite says *can't
  connect*, see [Restarting](#node:restart).
- A satellite's light stays **solid red**: usually a call or drop-in is on in that
  room (a grown-up listening in on a kids' room shows it too). That isn't a
  fault; it goes out when the call ends. If there is no call, the satellite
  couldn't start: check its microphone is plugged in and restart it.
- A satellite's light went or blinked red *(admin)*: open the room, the
  satellite, **Controls**. **Last problem** says when and what the server
  went wrong: what the server told it, or what it noted itself (the room too
  loud to make out, no answer in time, the server out of reach at the wake
  word) and sent once it could. **details** lists earlier ones and each
  disconnect. A satellite notes its own only after it has been upgraded.
- The Wi-Fi bar is amber or red: move the satellite or the router
  closer.
- A satellite says "having trouble reaching the network": it has lost the
  server.
- A satellite that can't finish connecting for two minutes gives up, shows
  its no-server light and tries again. After three times in a row it
  restarts itself, at most once an hour. A satellite set up earlier needs
  **Upgrade satellite** to do this.
- [Health](#node:health) lists satellites that are offline, or were set up but
  never connected.

[More detail](docs/TROUBLESHOOTING.md#satellite-wont-connect)

### A Raspberry Pi room

The usual satellite: a Raspberry Pi with a microphone board and a speaker.
About the price of a smart speaker. [Parts list](docs/SATELLITE_HARDWARE.md)

**How to** *(admin)*

1. Put Raspberry Pi OS Lite (64-bit) on a microSD card, and put the card
   in the server's card reader.
2. [Settings → Household → Rooms](#settings/rooms) → **prepare a
   room's SD card**. Choose **wi-fi setup portal**, then **write to** the
   card's drive, and press **Prepare**.
3. **On the Windows install**, which can't see SD cards: choose
   **download for the card helper**, then write the card with the tray
   icon's **Prepare a room's SD card**. It fills in the setup Wi-Fi
   password by itself. You'll still need that password for your phone:
   **show setup details** shows it. The card helper only takes a download
   your own Domovoi signed: if it refuses an older one, download it again.
4. Start the Pi with the card. It makes its own Wi-Fi network,
   `Domovoi-Setup-<id>`. Join it from your phone, pick your home Wi-Fi and
   name the room.
5. The Pi says a six-digit code. Under **waiting for approval**, type it
   and press **approve**. If the server's address was left blank in the
   setup page, the card says **Code sent**, and the room appears within
   about ten seconds; if the Pi doesn't accept the code, the card says so:
   type it again.

**If something's wrong:** **show setup details** on the card lists the
setup network and its page. [More detail](README.md#3-add-your-first-satellite)

**A support session** *(admin)*: for a fault the satellite's
**Diagnostics** can't explain, turn on **Allow support sessions** in the
satellite's **Settings** (the room's **Satellites** tab, the satellite), then **Open support session** and type the admin
password: a shell on the Pi, as its own account, for up to 30 minutes.
The room says it started, its light breathes magenta, and every dashboard
shows a banner with **End**. Anyone can end it.

**Try saying**

- "end support session"

### A spare laptop or PC

A Windows 10 or 11, or Linux, laptop or PC can be a room's satellite. Use one that
stays plugged in, with sleep turned off, and not the computer that runs
Domovoi.

**How to** *(admin)*

1. [Settings → Household → Rooms](#settings/rooms) → **add a spare
   device**. Type the room's name, then press **make the code**.
2. **Windows:** on that PC, signed in as the account it should use, press
   **Download the Windows Setup** (or type the short address the card
   shows into that PC's browser). The setup code and your server are in
   the file's name, so there is nothing to type.
3. Open the file. If Windows says **"Windows protected your PC"**, click
   **More info**, then **Run anyway**. The Setup isn't signed by Microsoft
   yet. It comes from your own server, and it checks that it's talking to
   that same server before it downloads anything.
4. **Linux:** press **copy the command** and run it on that computer,
   signed in as the account it should use.
5. The computer shows a six-digit code. Approve it under **waiting for
   approval**.

A tray icon on Windows shows when the microphone is live, and mutes it.

**If something's wrong**

- No **Download the Windows Setup** on the card: a Linux server fetches
  it once from Domovoi's releases when an admin presses **get the Windows
  Setup**. Until then, or instead, open **advanced: the PowerShell command
  instead of the Setup**, press **copy the Windows command**, and paste it
  into PowerShell on the PC.
- Setup says the code is unknown: a code lasts 24 hours, and a server
  restart clears it. Make a new one.
- A processor from before about 2009 is refused.

[More detail](docs/SPARE_DEVICE_SATELLITES.md#windows-laptops-and-pcs)

### An old phone or tablet as a room

Room mode turns an Android 8 or newer phone, on its charger, into a
satellite for a room (voice, plus the room screen). It hears the wake
word, answers, plays the room's music, and takes announcements.

**How to**

1. *(admin, once)* [Settings → Household → Rooms](#settings/rooms) →
   **prepare a room's SD card** → **details: what is kept for building
   cards** → **Refresh caches**. This gives phones the wake word.
2. *(admin)* **add a spare device**, name the room, then **make the
   code**. A QR code appears. If the card says the app isn't on the server
   yet, press **Download the app to this server** on that card first.
3. Scan the QR code with the phone's camera. The page installs the
   Domovoi app and opens it as that room's satellite.
4. Read the explainer, press **Start room mode**, allow the microphone,
   then press **Become this room**.
5. Approve the six-digit code on the dashboard.

**App:** a phone that already has the app can do this from [Settings →
Household → Rooms](#settings/rooms) → **Use this phone in a room**,
or from the **Domovoi Room** icon. A phone you also use every day needs a
screen lock, and while it's in room mode, the rest of the app is locked.

In room mode, its screen (the room screen) shows what the room is playing, with
pause, skip and back, and the room's timers and alarms counting down,
with **stop** when one goes off. Reminders never show: anyone in the room
can read the screen. The app and the server both need to be up to date
for this.

To leave, hold **exit room mode**, unlock, then choose **Keep this room**
or **Forget this room**.

**Battery**

Keep the phone on its charger: satellites are always on. The room's card shows
its battery and whether it's charging. Off its charger, at 20% and again
at 10%:

- Home shows a notice, and the Domovoi app on your phones says "Den is
  at 15%. Plug it in."
- The phone itself says "This is Den. My battery is low. Please plug me
  in." Not during the room's quiet hours.

Each warning comes once per charge. A phone that went offline nearly empty
says **probably out of battery**. The phone's **Settings** (the room's
**Satellites** tab, the phone) has **Say when the battery is low** and **Notify when the battery is low**, both on.

**If something's wrong**

- *mic blocked*: turn the microphone back on in quick settings.
- After a restart: tap the notification to resume.
- Turn off battery optimisation for Domovoi.

[More detail](docs/SPARE_DEVICE_SATELLITES.md#phones-and-tablets-room-mode)

### An old computer, from a USB stick *(Preview)*

The server makes a USB stick. An old 64-bit PC, laptop or 2012–2017 Intel
Mac starts from it and becomes a satellite that does nothing else. **This erases
that computer's disk.** It needs a network cable while it sets up.

**How to** *(admin)*

1. **add a spare device** → name the room → **make the code** → under
   **old computer (usb stick)**, **Prepare the stick**.
2. **Open in Raspberry Pi Imager** to write it to a USB stick (2 GB or
   more).
3. Start the old computer from the stick (its boot-menu key, often F12),
   type **ERASE** when asked, and wait 10 to 30 minutes.
4. Approve the code it shows.

[More detail](docs/SPARE_DEVICE_SATELLITES.md#old-computers-usb-stick)

### Wake word and greeting

A new room wakes to {wake}. After waking, it greets you or chimes, then
listens.

[live slot: wake-word]

**Try saying** (in the room itself)

- "what's your wake word" (the word or words this room wakes on)

**More than one word** *(admin)*

- A room can wake on up to five words. With its satellite online, open
  the room's **Satellites** tab, the satellite, then **wake word** → **Add another wake
  word**, put the words in order (the main word first) and press **Save**;
  the satellite restarts.
- A Raspberry Pi Zero 2 W runs three. A satellite on older software runs one
  until you upgrade it.
- Most homes need only one: each extra word makes waking by mistake a
  little more likely.

**Train your own wake word** *(admin)*

- Where: [Settings → Voice → Wake words](#settings/wake-words). The admin
  turns training on once, with **Turn on wake-word training**.
- What it needs: a server with 24 GB of memory, about 23 GB of downloads
  and about 32 GB of disk. A word takes about 20 minutes to train with an
  NVIDIA graphics card, and over an hour on the processor.
- The steps: **Create** the word, **Record** 15 or more clips on the
  room's satellite itself (or create it with **synthetic voices only**, which
  needs no recordings; you can hear those voices first), press **Train**,
  then **Push to room**. The button
  shows the wake sensitivity the room gets with the word; the room's
  Settings tab shows it after the push, and you can change it there.
- Name the word as it is normally written ("Hey Colin"). The spoken phrase may
  be spelled out so the training voices say it right ("hey ko lin"); Domovoi
  then leaves the name out of what it says aloud as well, when it clearly reads
  as a spelling of the phrase.
- Each **Record** adds to the clips already there, from any room, until
  you train; each clip shows the room it came from. **Delete all clips**
  starts over.
- A trained word can record more: its row counts the new clips, and
  **Train again** uses them. The rooms keep the current model until then.
- **Test results** (on a ready word): after training, computer voices that
  were kept out of training say the word, and the word's row shows how many
  woke it, women's and men's voices apart, with noise, music and other talk
  under **Show details**, and **All test voices** lists every test clip;
  a few that were kept can be played. It takes a few extra minutes (the first
  test on a server also gets the speech recordings ready, which can take an
  hour or more over a few goes); you can use the word
  meanwhile. **Test this word** tests a word you trained here before (some of its
  test voices were partly heard in training, and the row says so). These are
  computer voices of adults, not people in your rooms: no children or accents.
  The test also counts false wakes over about 11 hours of people reading
  aloud; TV and music aren't covered. If the figure is missing the row says
  why, and **Test again** appears when it can add it.
- A downloaded word takes its test results with it, at the end of
  `MODEL_CARD.md`. A word added from a file shows them as **reported by the
  house that made it, not checked here**: anyone can write those figures.
- **Download** (on a ready word) gives a zip with the model, `SHA256SUMS`, `MODEL_CARD.md` and `LICENSE-NOTICE.md`. You may share it non-commercially, under CC BY-NC-SA 4.0 with that notice ([why](docs/LICENSES.md#the-wake-word-trainer)). A word trained on your household's voices is your call to share: the model card says whether they went in.
- **Add a wake word from a file** takes that zip (leave it zipped), from this house or another. It shows the model card and licence notice first, then you name it and push it to a room. Only add files from people you trust: Domovoi can't check what really wakes a model.

**Greetings** *(admin)*

- What a room says when it wakes: [Settings → Voice → Greetings](#settings/greetings).
- A chime or a light instead: the satellite's **Settings** (the room's
  **Satellites** tab, the satellite), **Wake acknowledgement**.

[More detail](scripts/wake_word/README.md)

### Domovoi's voice

Three voices, all on the server: **Kristin** (default), **Norman** and
**Linda**.

**How to**

- Pick one: [Settings → Voice → Voices](#settings/voices) → **Domovoi's
  voice** → play a sample, **use this voice** *(admin)*.
- A word said wrong? **Say it like**: type the word and how it sounds, the
  stressed part in capitals (Siobhan = shiv-AWN). Press play to hear it
  first.
- **App:** how *this phone* speaks: [Settings → Voice → Voices](#app/voice):
  "Same as the server" or one of the three (about 64 MB, downloaded once).

**Try saying**

- "what voices are there"
- "let me hear Norman's voice"
- "switch to Norman's voice" (changes this room's voice)

[More detail](docs/FAQ.md#which-voice-does-domovoi-speak-with-and-can-i-fix-how-it-says-a-word)

---

## People and privacy

### People and voices

Domovoi learns who's speaking, so memories, news topics and "who am I"
are personal.

**Try saying**

- "my name is Sarah", then "S, A, R, A, H"
- "who am I"
- "forget me" (deletes your voice, your memories and what you said; it
  must be your own voice)
- "never save my voice"

**How to**

- Introduce yourself in a room: "my name is …". Domovoi asks how to spell
  it (the spelling you give is the one it saves), then, until it has heard
  about eight seconds of your voice, asks you to count from one to ten
  and maybe say one more sentence. "Stop" ends it early and keeps what it
  heard.
- Teach a new room your voice: say "my name is …" there. It asks "Is that
  you?"; say yes, then count when asked.
- A room that nearly recognized you may ask once, after answering, "By
  the way, was that you, Sarah?". Say yes and that room learns your
  voice; say no and it won't ask again that day.
- Domovoi doesn't learn a voice through another room's microphone (rooms
  that hear each other). It still knows who's talking; to introduce
  yourself or teach a room, speak near a satellite in that room.
- [Settings → Household → People](#settings/people) shows everyone, when they were last heard, and their
  memories.
- *(admin)* **rename**, **forget person**, or delete one wrong voice
  sample.
- One full name is one person: a full name someone else already has, even
  with other capitals ("Joe" and "joe"), is refused when adding or renaming
  someone, by voice too: "There's already someone called Joe. Add a last
  initial or a nickname to tell them apart." "Joe" and "Joe Jr", or "Amber
  B" and "Amber C", are fine.
- Said aloud, the exact full name wins: "call Joe" is Joe, not Joe Jr. A
  first name several people share is asked: "call Amber" gets "Amber B or
  Amber C?"; say "Amber B" (or just "B"). A one-letter part can be said as
  the letter ("Amber Bee"), and "Jr", "Sr", "the Second" as you'd say them.
  When speech runs a last initial or a suffix into the first name
  ("Amberby", "JoJR"), Domovoi still finds the household's Amber B or Joe
  Jr. Replies always use the name as it's written on People ("Joe Jr").
- Make this phone or browser yours: open your name there and press
  **this is me** (or pick your name in **Who's using this browser?** on
  Home; on a new house, setting it up asks **What's your name?** for you.
  On a browser where you're signed in as admin it just happens, "add me"
  included, which is how you make your own profile on a new house). What you
  play on it then counts as your listening, your private
  chats are yours there, and the player's "listening as" starts at you. New
  chats you type also show on your other confirmed sign-ins; a yes on the card
  from your own confirmed phone or browser shows them on the new one.
  Someone who already has a phone or browser presses **ask Sam's
  devices** on the second one: a card asks on Sam's other phones and
  browsers ("A phone wants to be Sam's too … Is it yours?", with a code
  to check) and the first **yes** adds it; an admin can say yes too, or
  sign in as admin on the new one and pick the name there (if Sam already
  has a confirmed phone or browser, an admin adding this one doesn't show
  Sam's chats on it). A **no** makes it wait an hour. **Someone new?
  Welcome!** on Home asks an admin to add a new person by name (signed in as
  admin, it adds them at once); with
  several waiting, an admin can say **no to all** of them at once on
  [Settings → Household → Phones & browsers](#settings/phones-and-browsers). A shared screen can't be anyone's.
- **This is not me** stops the phone or browser being yours: your private
  chats and other personal things are hidden on it (never deleted) until
  you say **this is me** on it again. Each person's page lists their
  phones and browsers and how each was added; an admin can remove one.

**If something's wrong:** two people with the same name (from before
1.6.0, or with other capitals): Domovoi won't guess between them, so
neither can be called by voice; an admin renames one on
[Settings → Household → People](#settings/people). "That was too
short for me to tell who's talking": a very short request ("who am I?")
can be too little voice to tell; ask with a few more words ("who am I,
Domovoi?"). It doesn't mean Domovoi has forgotten you.

[More detail](docs/FAQ.md#does-it-support-multiple-people)

### Faces in photos

With **Recognize faces** on *(admin)*, Domovoi groups the same face across
your photos and videos, on this server, so you can name the people you
know. It's off until an admin turns it on in
[Settings → Chat & AI → Photos and videos](#settings/photos-and-videos);
turning it off deletes every face.

**How to**

- **Dashboard:** open [Photos → People](#photos/people). The **People**
  tab is only there while faces are on, and never for a guest or on a
  shared screen.
- Name a group: open it, type a name (someone from People, or a new name)
  and press **add name**.
- Check a person's faces: on their page, **yes, Sarah** or **not this
  person** on each face Domovoi suggested.
- **hide this group** for a stranger. Groups of only a face or two stay
  under **show more**, and Domovoi never asks who someone is.
- *(admin)* merge two groups, split faces into a new group, move a
  person's faces to someone else, and show a hidden group again.
- **Forget my face**: on your own page, from the phone or browser that's
  yours (**this is me**), or by an admin. It deletes every saved face of
  you and keeps a pattern tied to nobody, so new photos of you aren't
  grouped again. Your photos stay, and so do your voice and memories.

[More detail](docs/PHOTOS_AND_VIDEOS.md#faces)

### Guests, household and admin

- **Guests**: a phone or browser on your Wi-Fi that isn't paired. Guests
  can look around, and can change the music of a room that's playing.
- **Household**: a paired phone or browser holds the household token. It
  can do everything day to day.
- **Admin**: whoever has the admin password. Changes settings, installs
  plugins, approves rooms, deletes files.

If you reach your house from outside through your own proxy or tunnel, there
are no guests out there: a phone or browser has to be paired or signed in
before Domovoi shows it anything.

**How to** *(admin)*

- Sign in: [Settings → System → Advanced](#settings/advanced), the
  **Admin** card at the top, **sign in**. Admin signs out after 1 hour
  idle: an hour with no change made as admin. A reload in that browser
  keeps you signed in until then; **sign out** ends it at once.
- Shorten the reload part: on the same page, **show the settings**, then
  **Security** → **Stay signed in after a reload**.
- Turn guest music control off: same group, **Guests can change the
  music in a playing room**.
- The app never signs in as admin; it opens the dashboard for that.

**Guest Wi-Fi**

- Set it once: [Settings → Household → Guest Wi-Fi](#settings/guest-wifi)
  *(admin)*: the network's name, security and password. Domovoi makes a
  card with them and a code a phone's camera joins from.
- The household sees the card on [Home](#home): press **Show the card**,
  or **Print the card**. On a hallway tablet or a guest's browser, an admin
  presses **Show on this screen** there.
- Domovoi never says the password out loud. Asked for it, it offers to
  print the card or show it on the room's screen for two minutes.

**Try saying**

- "what's the Wi-Fi password"
- "print the Wi-Fi card"

**If something's wrong:** forgot the admin password? Ask whoever set up
Domovoi to reset it; your old one keeps working until they do, and phones
and rooms stay connected. On a Windows PC: right-click the cat icon by the
clock, choose **Reset the admin password**, approve Windows' prompt, then on
that same PC open the dashboard, choose sign in, **Forgot password?**, and
type the code. On a Linux server: run
`python -m domovoi.main --reset-admin` there and type the code it shows. Any
Windows administrator on the PC can do this, so give children standard
accounts. Admins then see a notice for a week; one admin's **dismiss** takes
it down, and the reset stays listed under Phones & browsers. A Mac install
can't reset it yet.
[How the Windows reset works](docs/WINDOWS_HOST.md#forgot-the-admin-password).

[More detail](docs/TROUBLESHOOTING.md#admin-locked-out)

### Devices and house rules

[Settings → Household → Phones & browsers](#settings/phones-and-browsers):

- **This device**: give this browser or phone a name. It's what queues
  show as "added by". It also says whose it is (set with **this is me**
  on People).
- **Known devices** *(admin)*: the **person** column says whose each
  phone or browser is; an admin can change it.
- **Queue access**, **Files access** *(admin)*: stop one device changing a
  room's music or the files.
- **Guests** *(admin)*: ban a guest who keeps changing the music.
- **mark as a shared screen** *(admin)*: for a kitchen tablet. Personal
  pages (People, Chat, Files, News) are left off it.

These settle household arguments; they aren't locks.

[More detail](docs/FAQ.md#can-a-guest-change-the-music)

### What's kept, and forgetting

Everything stays on your server, or on your phone.

| What | Kept |
|---|---|
| What you said to Domovoi by voice, and its replies | 90 days, or what [Settings → Privacy → Keep voice history](#settings/keep-voice-history) says |
| Chats on the home server, with the pictures, documents and letter photos attached | until you delete the chat |
| Every version of a draft in a chat | until you delete the chat |
| A draft or a letter you saved | a file in Documents → From Chat, until you delete it |
| Chats on a phone, with the text read from a photo or a letter | on that phone only, until you delete them |
| A photo in a phone chat | never kept (the words read from it are, with the chat) |
| A document or a letter photo sent with **ask the home server** or **use home server** | nothing kept: it's deleted once it's read, and a summary waits in the server's memory only until the phone takes it |
| Timers and reminders that went off | 7 days |
| Command recordings (off unless an admin turns them on for a room) | 14 days |
| Play history | 90 days |
| The songs each room, phone and browser played, and who for | 1 year, or what **Keep listening history** says |
| The songs Up next picked, and why (Queue history) | 30 days after that Up next ends |
| The list of recent print jobs | 90 days (an admin can clear it) |
| News stories | 90 days (saved ones always) |
| The server's own log | no words, only how many |

Paired phones and browsers in the house can read the voice history, in
each room's **Conversations** tab.

Ask Domovoi itself: it answers from this house's own settings.

**Try saying**

- "are you recording me"
- "do you keep what I say"
- "does anything leave the house"

**How to**

- "forget me", in your own voice: deletes your profile, voice samples,
  memories and everything you said to Domovoi.
- How long what you say is kept: [Settings → Privacy → Keep voice
  history](#settings/keep-voice-history). *(admin)* choose 30 days,
  90 days (the default), 1 year or Forever. Older turns are deleted every
  day, and at once when you save. Everyone else sees what it is set to.
- *(admin)* **Delete all voice history**, on [Settings → Household →
  People](#settings/people) → **Voice history**, deletes it all at once.
  People, voice samples, memories, notes, timers and chats stay.
- Clear your own listening history: your name on
  [Settings → Household → People](#settings/people) → **listening history**
  → **clear**, from your own phone or browser, from 10 minutes after you
  said **this is me** there. Anywhere else, or sooner, it asks for the admin
  password.
- *(admin)* [Settings → Privacy → Listening history](#settings/listening-history):
  **Keep listening history** for 1 year (the default), 90 days, or
  **Don't keep**; and **Delete all listening history**, for everyone.
- *(admin)* **forget person** on [Settings → Household → People](#settings/people) does what "forget me"
  does, for anyone: it deletes only what that person said.
- "never save my voice": Domovoi stops learning it.
- Delete a chat: the bin icon in [Chat](#chat). Its pictures, documents,
  letters and draft versions go with it.
- *(admin)* turn recordings off in a room's **Settings** tab (**Stop and
  delete**); the commands kept so far are in [Settings → Privacy → Command
  recordings](#settings/command-recordings).
- *(admin)* listen to a room's command recordings, mark whether each one
  ended at the right moment, and delete them: [Settings → Privacy → Command
  recordings](#settings/command-recordings). A room keeps them only while
  an admin has turned them on for it.

An admin can change play history, news and timer history in [Settings →
System → Advanced](#settings/advanced). [More detail](docs/SECURITY_PRIVACY.md#data-at-rest)

### Internet: yes, sometimes, no

Your voice never leaves the house, whatever you answer. The answer only
decides the online extras.

- **Yes, always**: web answers, lyrics lookups, artists' other names,
  podcast downloads, and Chat lookups when you allow them.
- **Sometimes**: the same, without automatic podcast downloads or
  similar artists for Up next.
- **No, keep everything in the house**: nothing goes out. Online buttons
  show "needs internet", and Chat can't look anything up online. The
  manual and an offline library still answer.

Even with Yes, a chat asks before each lookup, unless an admin turns on
**Always allow internet** in [Settings → Chat & AI →
Search](#settings/search). See [Look things up](#node:lookups).

A phone away from home looks things up itself, after asking. Your home's
answer doesn't reach it there.

**How to:** [Settings → Privacy → Internet](#settings/internet)
*(admin)*. Download what you need before choosing No.

[More detail](docs/INTERNET.md)

---

## Keeping it running

### Updates

[Settings → System → About & updates](#settings/about) shows the release
you run. An admin also sees the **database schema** it is on (for
example V086), which is handy when asking for help.

With the internet setting **Yes**, Domovoi looks by itself once a day and
Home says *Domovoi 1.5.0 is available*. Untick **Check for updates by
itself** to look only when you ask. Only a signed release makes this
notice, with its three highlights; nothing installs by itself.

**How to** *(admin)*

1. **Check for updates** (or **Update** on Home).
2. **Update Domovoi**. It pulls the update, then restarts with it.
3. On a server that can't restart itself, **Restart to apply changes**
   comes next.

A failed update rolls itself back. **updates** chooses the channel:
**stable** (releases only) or **main** (every change, as it lands).
After an update, reload any open dashboard once.

**Room satellites too.** The **Update Domovoi** question has a box, ticked:
**Also upgrade the room satellites**. The house updates first; once it is
back and healthy, each room's satellite is upgraded, one at a time, so the
others keep listening. You can close the page. If the house update fails or
rolls back, no satellite is touched. Any time a satellite is behind, and no
upgrade is running or waiting to run, this card also offers **Upgrade all
satellites** (an admin) and then says how each
room went. **Stop** lets the satellite being upgraded finish and starts no
more. On this card, **Restart Domovoi** can't be pressed until the run is
over. A satellite that failed last time is tried last. A room in a call or talking waits its turn and is tried once
more. One that isn't connected also waits: it is tried after the others, for
up to a minute and a half, and if it still isn't there it is offered again
when it's back. Music in a
room stops while its satellite restarts, then starts again. Phones and
tablets used as rooms update through their app. On a Windows PC or Mac, the
satellites wait until that part of the update is done too; if it doesn't
finish, none is upgraded. If you start Setup from the Domovoi icon on the PC,
Domovoi only notices once it is installing: let it finish before you press
**Upgrade all satellites**.

**Not applied, and the files weren't installed?** An update can be refused
(for example, a commit nobody signed). If the program files were changed
by hand to that version, the card says *The program files on this computer
are at a version that wasn't installed*. An admin can press **Put the
files back**: after you confirm, Domovoi moves them back to the installed
version. It never does this by itself, and it stops if any program file was
changed by hand.

**On a Windows PC** the card shows two halves: the **Linux side** and the
**Windows side** (the service, the tray icon). **Update Domovoi** does
both in one go: it updates and restarts the Linux side, then the Windows
side when a newer release is out.

- On the PC itself, Windows asks an administrator for permission next.
- From another device, the card says **Waiting for someone at the PC**.
  On the PC, the Domovoi icon beside the clock wears a blue **!** and
  shows its notification again until someone clicks it (or **Finish
  updating Domovoi...** in its menu). Then Windows asks for permission.
  **Cancel request** on the card withdraws it.
- Nobody signed in on the PC? The card says the icon isn't running: sign
  in on the PC to finish.
- Pressed twice, or from two devices? The PC is asked once. Windows asks
  for permission once.
- From the PC's tray icon: **Update Domovoi...** does it all, after one
  Windows permission prompt.

The Windows side updates on releases only, even on **main**. It runs only
a Setup signed with Domovoi's release key. If something stops it, the card
says why and offers **Try again**.

**App:** see [App settings and updates](#node:app-settings).

[More detail](docs/LINUX_HOST.md#release-channels) ·
[On Windows](docs/WINDOWS_HOST.md#update-domovoi-both-halves)

### Health

[Settings → System → Health](#settings/health) shows every check on your
Domovoi, green or not. Home's "needs attention" rows are the problems
among them, and each opens its part of Health. If the page stops getting
answers from your Domovoi, it says since when, and what it showed before
turns grey.

**Is my house OK?** Home's card and the top of Health say it in one
sentence: "Everything looks fine", or "Two things need attention: …". It
covers the server (and whether it froze and restarted itself lately), speech
recognition, disk space, the rooms, the containers, an update waiting,
Friend Houses when it's on, and the last backup. Ask out loud or in the
chat too: Domovoi answers with that sentence, then offers to go through the
details. Who sees the problems follows the same setting as Home's rows.

If your graphics card can't hold both voice models at once, some answers
start slowly. Domovoi fixes what it safely can by itself; if there is
something left to choose, the house check says so, and an admin finds one
button for it on [Settings → Chat & AI → Models](#settings/models).

**Try saying**

- "is my house OK"
- "does anything need attention"

**What it checks**

- **Server:** the admin account, the Domovoi server, the database, speech
  recognition, and disk space *(admin)*.
- **Updates** *(admin)*: the version and channel, the last update, and
  whether a restart is waiting.
- **Rooms:** how many are online, which are offline, rooms set up but not
  connected yet, screens, and rooms waiting for approval *(admin)*.
- **Plugins:** whether each one loaded, and media requests no plugin can
  fill.
- **Internet:** your answer, and whether the connection works *(admin)*.
- **Containers:** whether the containers Domovoi runs look as they
  should.

**How to**

- A problem row says what's wrong in a sentence, and links to the page
  that fixes it ("open rooms").
- "the Domovoi server isn't answering": an admin presses **Restart the
  core** on that row. See [Restarting](#node:restart).
- "AI was stopped because this computer ran out of memory" (or "Part of
  Domovoi was stopped…"): it shows for a week. An admin can turn AI off in
  [Settings → Chat & AI → Models](#settings/models), or use a computer with
  more memory. A Linux server limits Domovoi's memory so that this happens
  instead of the whole computer freezing.
  [More detail](docs/FAQ.md#can-domovoi-run-my-computer-out-of-memory)
- **Containers:** Domovoi watches the containers it runs. If one goes
  missing, stops, or is replaced from outside Domovoi, it opens an
  incident and shows a banner. A sign of tampering pauses risky changes
  (plugin installs, updates, room upgrades, preparing SD cards) until an
  admin reviews it; everything else keeps working.
- *(admin)* **acknowledge** hides the banner. **clear after review** ends
  the incident, once you know why it happened. **behind the scenes** shows
  what is watched, with **check now** and **rebuild the music player
  image**.
- *(admin)* **Recent problems** lists the newest warnings and errors the
  server logged since it last started, with **copy**. They are kept in
  memory only, so a restart empties the list. Read a copy before you post
  it: it can name rooms and plugins.
- An admin sees every detail. A shared screen, and other devices (as set
  by **Problems on Home** in [Settings → System →
  Advanced](#settings/advanced), under **show the settings**), may see
  only how many things need attention.
- *(admin)* **Memory use** says "using X GB now, up to Y GB" (the AI
  models loaded now, the file cache and the rest) and how long the AI
  models stay loaded:
  - **Smart (recommended)**: ready during the hours your household usually
    talks to Domovoi, freed at other times. The first answer after a quiet
    spell can take a few seconds longer. Domovoi learns the hours from
    voice history (an hour counts when people talked in it in 2 of the
    last 4 weeks; 7 to 22 until it has two weeks of it). Only admins see
    them, and deleting voice history forgets them. On a server without a
    graphics card, the model that chooses what to do stays loaded.
  - **Always ready**: the models stay loaded all the time. Fastest
    answers; uses the most memory.
  - **Lowest memory**: the models are freed a couple of minutes after
    each answer. It offers a smaller model for choosing what to do (it
    asks first and says the download size) and, on a Windows PC, a 10 GB
    limit from Domovoi's next start (wake-word training and bigger models
    need more).
  Domovoi also starts loading the models the moment a room hears its wake
  word, and hands file cache back right after a scan, a backup or an
  import. Training a wake word borrows memory while it runs and gives it
  back when it's done.

**Try saying**

- "how's domovoi doing" (the server's processor, memory and disk)

### Restarting

Some settings apply only after a restart: [Settings → System → About &
updates](#settings/about) → **Restart Domovoi** *(admin)*.

**If the house stalls** now and then, an admin can see why: [Settings → System
→ Health](#settings/health) lists restarts and recent slow spells, and
under **details** what was using the disk, where Domovoi could note it.

**If every satellite is offline but the dashboard opens**, the server's core
has stopped answering. It restarts itself within about a minute. While the
server's disk is stalled (too busy to answer) it waits for the disk first,
usually up to about three minutes, because a restart would only freeze again. If it
doesn't come back, an admin presses **Restart the core**. It's on [Home](#home), on
[Settings → Household → Rooms](#settings/rooms), on [Settings →
System → About & updates](#settings/about), and on the Domovoi server row
of [Settings → System → Health](#settings/health). The app says the core
isn't answering, and reconnects by itself.

**Try saying:** "how's domovoi doing" (how the server is: its processor,
memory and disk)

[More detail](docs/TROUBLESHOOTING.md#everything-offline-dashboard-up)

### Backups and moving

**Back up the whole house** *(admin)*: [Settings → System → Backup &
move](#settings/backup). One file holds people and their voices, rooms,
chats, settings, plugins and, unless you untick it, your music, videos,
pictures, documents, audiobooks and podcasts. Plug in a drive or choose a
folder, optionally lock it with a password, and press **Back up now**.
Domovoi doesn't make backups by itself.

**Move to a new PC:** install Domovoi there, set up its admin, then in
Backup & move press **Find backups**, choose the backup and press
**Restore**. The new PC's media folders can be somewhere else: each song
is still listed once.

- Media files that are on this house but not in the backup are kept;
  restore never deletes files.
- The admin sign-in ends during the restore; sign in again with the admin
  password of the house you backed up.

If you move a Linux house by copying its data folder by hand, remove or
rename the old folder before the new one first starts. Otherwise the new
house decides it is a copy and its plugins start empty servers instead of
using the existing ones. Once the old folder is gone, an admin presses
**This is the house now** in [Settings → System →
Health](#settings/health) (it shows only in that case), and the plugins take their servers back the next time Domovoi
starts.

A server set up by the installers also saves the database before every
update. [More detail](docs/FAQ.md#how-do-i-back-up-the-house-or-move-it-to-a-new-pc)

### Plugins

Plugins add features to the server: voice commands, dashboard pages and
work in the background. They add nothing to the phone apps; use a
plugin's pages from the phone's browser.

**How to** *(admin)*: [Plugins](#plugins) → **Install from zip**, or
**install from a link** (a public git repo on GitHub, GitLab, Codeberg or
your own server) → **fetch & preview**. Read the trust screen: it names
the host and the commit. **A plugin runs with full access to your
server**, so install only from publishers you trust.

**Upgrade from zip** on a plugin's card puts a newer file over the one you
have. A plugin zip can be up to 100 MB, to install or to upgrade.

A repo on your own server needs an https certificate the house trusts. A
home Gitea or NAS with a self-signed certificate can't be used yet: give it
a certificate from a public authority, or install the plugin from its zip.

Updates are checked only when you press **Check for updates** on a plugin,
or **Check all**: nothing is checked by itself. An "update" badge says when
it was checked; **Update to** goes through the trust screen again.

Each plugin's settings are in its card on the [Plugins](#plugins) page, for
an admin.

[live slot: plugins]

[More detail](docs/FAQ.md#what-are-plugins-and-are-they-safe)

### Models

[Settings → Chat & AI → Models](#settings/models) shows the models in use:

- **Speech-to-text**: hears you.
- **Tool routing**: picks the feature.
- **Q&A**: answers questions.
- **Vision**: reads pictures in chat.

*(admin)* **Install** or **Switch** one. With an NVIDIA card, Qwen2.5-VL
7B reads pictures faster.

*(admin)* Under **Browse & install** you can also install a model by
typing its name. A progress bar under the box shows the download, with
**Cancel**, and it carries on if you leave the page. When it ends the box
says so: pick the new model under **Active models** to use it.

*(admin)* **AI chat and questions** at the top turns the AI models off or
on for the whole home. Off keeps speech-to-text and hides the rest of the
model rows. On says how much it will download (about 6.4 GB, or 9.1 GB on
a server with 24 GB of memory or more) before it starts. See [When AI is
off](#node:ai-off).

[More detail](docs/CPU_HOST.md#the-short-version)

### Troubleshooting

- **Something needs attention on Home**: it opens [Health](#node:health).
- **A room doesn't answer**: see [Your rooms](#node:rooms).
- **Every satellite is offline**: see [Restarting](#node:restart).
- **"Another program is using Domovoi's port"** (the Windows tray icon):
  something else on the PC is answering in Domovoi's place, so the icon sends
  it nothing, and **Open Domovoi** and the card helper won't use it. Restart
  the PC. If it stays, a program there is set to use port 6369 or 6370.
- **"Domovoi's Linux side isn't using the network mode it needs"** (the
  Windows tray icon): rooms and phones can't reach it like that. Update
  Windows and WSL (`wsl --update`), then restart the PC.
- **Asked to sign in again on the server PC after an update** (Windows): the
  dashboard there is now at `http://127.0.0.1:6369`, and a browser keeps that
  apart from `localhost`.
- **"One moment" or "Just a moment, I'm getting ready"**: the answer is
  taking a few seconds to start. Normal now and then, and once after a
  restart.
- **"I'm set up for home commands"**: AI chat and questions are off. See
  [When AI is off](#node:ai-off).
- **The dashboard looks old after an update**: reload the page once.
- **Two Domovois in one browser** (yours and a relative's, both often
  `domovoi.local`): a paired browser's dashboard keeps each house's pairing,
  name and private chats apart. Browsers that aren't paired, the server
  switcher's saved list and Games don't yet. The first time you open the other
  house it may say "This is a different Domovoi"; enter that house's
  household token. A browser that got mixed up before the 1.6.2 update may
  need pairing once more. If the household token was changed and the browser
  lost its device key (cleared cookies, say), pair and then claim your person
  again (which may need an approval), and listens not yet sent and a guest
  Wi-Fi screen setting don't come back. A guest Wi-Fi screen set up through the
  server switcher may need turning on again. If 1.6.1 is put back, pair again,
  pick your name again and turn a guest Wi-Fi screen on again. This is a help
  against mix-ups, not protection from a house you don't trust.
- **"This isn't the house this page was opened on"**: something else is
  answering at the address, usually because the computer changed Wi-Fi. The
  page has stopped sending and keeps what you typed; it carries on by itself
  when your house answers again. A hotel or proxy sign-in page may instead bring
  up **This page can't tell which house this is**, or leave the page unable to
  reach the house with no message. For your own proxy, let `/api/house` through
  without its sign-in. If your house was set up again
  from scratch, or put back to 1.6.1 or earlier, the message stays: if so, and you're on
  your home network, open what's here. If you meant to use the other house, press
  **Open what's here**, then **Yes, open it**, and only on a Wi-Fi you trust.
  It is not protection against someone who has been on your home network, or
  against a plugin you installed, and it does not cover a page you reload.
- **A word is said wrong**: [Say it like](#node:voice).
- **It hears a person's or room's name when nobody spoke**: the names and
  command words Domovoi gives speech recognition as a hint came back on
  their own. That is dropped when the room was quiet; if it still happens, an admin can set
  `STT_NAME_HINTS_ENABLED=false` (see `.env.example`) and restart.
- **Chat says pictures can't be read here**, or need the vision model: [Models](#node:models).
- **App, from away: "getting ready", "isn't answering" or "May have been
  sent"**: see [Chat](#node:chat), under "If something's wrong".
- **Something is greyed with "needs internet"**, or Chat can't look
  something up: [Internet](#node:internet).
- **A draft got a detail wrong**: change it with **edit**. See [Write a
  draft](#node:drafts).
- **Not sure where to look**: ask Domovoi: [Asking Domovoi for
  help](#node:help-desk).
- **App: can't find the server**: is the phone on the same Wi-Fi as the
  server? Use **add manually** with the dashboard's address.

[All troubleshooting](docs/TROUBLESHOOTING.md)
