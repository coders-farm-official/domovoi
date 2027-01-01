# Release notes

Newest first. Only things an operator has to KNOW go here — a change that
needs an action, changes an answer a client depends on, or is invisible in
a way that would otherwise get reported as a bug.

<!-- Under Unreleased, every bullet ends its first line with a manual marker:
docs/CONTRIBUTING.md, "Release notes and the manual". -->

## Unreleased

* **Setup says plainly what it needs on Windows 10.** <!-- manual: server -->
  It now says the server needs Windows 11 22H2 or later, and that a Windows 10
  PC can be a room.

* **A PC with a damaged Windows management database no longer gets Setup stuck.** <!-- manual: none (installer error handling; nothing to do) -->
  Setup carries on when it can't check Virtual Machine Platform. An uninstall's
  clean-up task that can't finish removes itself, and Setup then names the
  leftover profile to remove instead of asking for restart after restart.

* **Forgot the admin password? You can now reset it.** <!-- manual: guests -->
  On a Windows house, right-click the cat icon, choose Reset the admin
  password, approve Windows' prompt, and type the code into the dashboard on
  that PC. Any Windows administrator on the PC can do it, so give children
  standard accounts; a program already running as you with administrator
  rights is not stopped. Your old password works until the new one is set,
  phones and rooms stay connected, and admins see a notice for a week. Every
  reset stays listed for admins under Phones & browsers.
  A Mac install can't reset it yet.

* **On a Linux server, `--reset-admin` no longer opens the house up.** <!-- manual: guests -->
  It used to clear the password and let anyone at home change settings until
  someone set a new one, and then every phone had to be paired again. Now it
  shows a one-time code (run it in a terminal) for **Forgot password?** in the
  dashboard, from any browser on your home network.

* **Windows Setup no longer guesses wrong about virtualization on a PC with a damaged Windows management database.** <!-- manual: none (an installer check; nothing to do or see) -->
  It asks Windows a second way when the first gives no answer, so a PC with
  virtualization on isn't stopped for it. If Setup still can't tell, it says
  where to look in Task Manager.

* **The install steps say up front what a Windows PC needs.** <!-- manual: server -->
  README, the Windows guide and the manual list the Windows version, memory,
  disk space, virtualization and Smart App Control before the download, and
  say that Windows 10 can be a room but not the server. The README now says to
  run Setup again for an expired setup code, and no longer says the Windows
  installer can't keep your data through a reinstall.

* **Android: removing a song from the player's queue no longer closes the app.** <!-- manual: none (a crash fix; removing works as before) -->
  It happened with the full player open and the phone itself playing.

* **A mistyped admin password just says so.** <!-- manual: none (error wording; nothing new to do) -->
  Opening a support session or downloading the house identity backup with
  the wrong password no longer opens the admin sign-in window, and the
  password is not sent a second time, so one typo counts once toward the
  wait after wrong passwords.

* **A yes or no that didn't get through says so.** <!-- manual: none (error wording; nothing new to do) -->
  The pop-up asking about a phone or browser (a lost key too) stays on
  screen and says the house didn't answer or had a problem.

* **No "Upgrade all satellites" button during an upgrade.** <!-- manual: updates -->
  While one is running or about to start after an update, About no longer offers to
  upgrade them a second time, or shows the last run's results as this one's.

* **A mistyped approval code just says so.** <!-- manual: chat -->
  It no longer opens the admin password window, and the wrong code is not
  sent a second time.

* **Container logs no longer grow without limit.** <!-- manual: none (housekeeping; nothing to do or see) -->
  The containers Domovoi keeps running now keep at most three log files of
  10 MB each, and Docker on the house gives other containers, plugins'
  included, the same by default from its next restart, unless its settings
  already choose how to log (a plugin's existing
  container keeps its old log until it is made again). The first update with
  this makes the database, the search helper (if it is on) and a running,
  current chat helper again,
  and the rooms' music players once they are quiet; nothing you saved is lost.
  See docs/LINUX_HOST.md, "Container logs".
* **An admin can clear "lost its key" with one press.** <!-- manual: chat -->
  On the browser that asked, signed in as admin, **yes, this is me** says yes
  with no code to type. Anyone else, or an admin on another browser, still
  types the 4-digit code. A browser that has since lost the key it asked
  with says so, and to ask again in a few minutes.

* **"This browser lost its key" now says what to do.** <!-- manual: chat, health -->
  The notice says an admin has 5 minutes to say yes and type your 4-digit
  code, and shows the code and the time left, also after a reload. A refused **ask** says why
  instead of vanishing, and your own ask no longer warns you that someone
  asked to replace your key. Waiting requests are at the top of Settings →
  Phones & browsers, and a browser's key no longer runs out after 400 days of
  use. On the Health page, an answer that is old says since when.
* **The Health page now says what was using the disk when the house stalled.** <!-- manual: restart -->
  When Domovoi stops answering for a while, or the server's disk is very busy,
  it notes what had changed: how much each part of the house read and wrote (or
  re-read because memory was short), which programs were waiting on the disk,
  and what Domovoi was doing. Settings → System → Health → freezes and
  restarts, under **details** (admin only). On Linux only. So that each
  service's reads can be counted, the next update turns that counting on for
  Domovoi's services (which restarts the AI engine once). A slow spell that ended without a
  restart is listed there too. No file names or people are noted, and the last
  20 are kept. Where the system
  doesn't count reads for a part, the note says so.

* **A satellite that can't reach the house now breathes white, not orange.** <!-- manual: rooms -->
  The orange showed as red on the light ring, so a house that was only
  restarting looked like a row of errors. Rooms take the new colour with
  **Upgrade satellite** (or Upgrade all satellites); nothing needs setting up
  again. On the ReSpeaker 2-Mics HAT it is a steady white. A satellite you
  haven't upgraded yet still shows orange.
* **A slow disk stalls less of the house.** <!-- manual: none (the server's own workings; nothing to set or press) -->
  Log lines are now written off to the side, and the dashboard starts its helper
  programs that way too. In the first five minutes after it starts, the house gives a busy
  disk longer (90 seconds instead of 30) before it restarts itself again. The
  restart for stuck speech recognition no longer waits because voice
  identification is still working.

* **Starting a helper program no longer freezes the house.** <!-- manual: none (the server's own workings; nothing to set or press) -->
  Starting one (Docker for the music player or a plugin, reading the graphics
  card for a dashboard page) used to stop everything the server did until the
  disk answered. On a slow disk a house could stop answering long enough to
  restart itself, with every satellite showing its can't-reach-the-house light.
  Those programs now start off to the side. A disk that stalls still makes
  things slow, and other work can still be caught by it.
* **A video's transcript holds back voice requests less.** <!-- manual: videos -->
  What is said in your videos is written down one short piece at a time, on a
  lane of its own, so it can't fill up the lanes your rooms use. It is still the
  same speech recognition, so a room can wait a moment behind a piece. A piece
  not done after three minutes is left out and not tried again; the video's
  words are marked where it was (in a video attached to a chat, the answer says
  some of what was said is missing), and the rest is still written down. After
  two such pieces in one video, the rest of its words are left out. If
  speech recognition stays stuck
  on such a piece for 10 minutes and nothing else has been recognised for 5,
  Domovoi restarts itself (where it can restart itself, at most once an hour,
  and not while the disk is stalled).

* **Upgrade all satellites no longer leaves one out over a short drop.** <!-- manual: updates -->
  A satellite that wasn't connected at the moment its turn came was skipped at
  once, with "couldn't be reached" even while its room showed online. It is now
  tried again after the others, with up to a minute and a half to come back
  (also one that was already away when you pressed). If it still isn't there,
  the card says it wasn't connected when the house tried and offers it again.
* **The AI engine has its own update button now, on the Models page.** <!-- manual: models, updates -->
  A Domovoi update leaves Ollama, the program that runs the AI models, as it
  is. When this Domovoi has checked a newer one (0.40.26, which some newer
  models need), Settings → Chat & AI → Models says so and an admin can press
  **Update**: on Linux and Windows about 2 GB comes down (a Mac about 200 MB)
  while the old one keeps answering, it waits for a reply or a model download
  to finish (at most 10 minutes), then voice answers pause for about a minute.
  If it fails, the old one keeps running and you can try again. It needs about
  10 GB of free disk (a Mac about 2 GB). With "No" under Internet, an update of
  Domovoi from an offline kit can bring the file, and the button installs it.
  There is no button for a model server or an Ollama you installed yourself. On
  a Mac the Mac's own helper does it (about 200 MB), so nobody has to be signed in or give a password, and a
  Domovoi update leaves Domovoi's own Ollama as it is (only Repair in the
  Domovoi app installs the version this Domovoi pins). With "No" under Internet a Mac has no button. On a Mac, a reply or model
  download still going after 10 minutes stops the update (you can try again)
  instead of switching, as Linux does. If the Mac tried and failed lately, or
  hit its limit of 6 tries a day, pressing Update gets an answer at once, with
  when you can try again; nothing retries by itself. While Domovoi itself is
  updating or restarting the request simply waits, and can run out after 10
  minutes (the card then says the Mac's helper didn't answer and to restart the Mac or choose Repair in the Domovoi app there, then try again). A swap cut off by a restart is finished or undone when the Mac's helper
  starts, and Repair keeps a working AI engine if the new one can't be downloaded.
  About & updates shows the version in use.
* **Installing a model by name now shows how it's going.** <!-- manual: models -->
  Under the box you now see the download's progress, a Cancel button, and
  then whether it installed, until you dismiss it. Before, the only sign
  was a message that faded.
* **A model that needs a newer Ollama now says so in plain words.** <!-- manual: none (wording only, installing a model works as before) -->
  Install showed Ollama's own error, which told you to download Ollama by
  hand. It now says what applies to your house instead.
* **Health no longer sounds as if rooms are waiting when you're signed out.** <!-- manual: none (wording only, the manual already lists these checks) -->
  The line now says signing in as the admin also checks that. Each thing the
  page counts as needing attention has its own row, and rows a signed-out
  browser can't read say "sign in to check".
* **"Just a moment, I'm getting ready" before every answer.** <!-- manual: health -->
  Some houses with a mid-size graphics card (12 GB, say) heard it on nearly
  every question: the two voice models didn't both fit, so one was loaded
  again each time. Domovoi now notices, answers one request at a time where
  that makes them fit, and otherwise offers an admin the smaller routing
  model on the Models page. A room also says "getting ready" at most once in
  five minutes. A new install picks its starting settings from the card.

* **iPhone: a fresh install asks for the household token on its own, and says what it is doing** <!-- manual: connect -->
  (next iPhone app release). Once the house answers and proves itself, a phone
  with no token goes straight to the pairing screen; nobody has to find the
  "pair" link. Settings → Server and the Home live pill now say "connecting…"
  while a try is under way and "pairing…" while a pasted token is checked;
  "not connected" shows only when nothing is being tried and the last try
  failed. Saying Yes to "Chat with your house when you're away?" now waits for
  the connection, tries again by itself for about 3 minutes while the house
  is starting (Android shows a Try again dialog instead), and says the result
  where it was tapped. "Who's using this phone?" no longer stays
  empty after a read that failed before the token existed: it says "Couldn't
  load the names. Try again." and reads again when the token arrives.

* **iPhone: chats follow the person who is signed in** <!-- manual: chat -->
  (next iPhone app release, on a house that does this). A new chat typed while
  this phone is signed in as someone, and confirmed, shows on their other
  confirmed phones and browsers, and theirs show here. In such a chat the
  privacy line says only you and the house's admins can see it, and stopping
  sharing asks about "other people's" phones and browsers and says "private
  again". Under the chat list a line says whether this phone shows your chats
  from other devices; when it doesn't, it says to press **not me**, then
  **this is me**, and ask your other devices. On an approval card for
  someone else's phone, a yes from a confirmed phone of yours says it lets
  that phone see and write in the new chats you type while signed in. A chat you
  start with the mic stops following at its first spoken turn, so the list is
  read again after one. A reply's **details** now name both models for a
  letter photo (the one that read the picture and the one that explained it)
  and say why the model was used for a lookup, a draft, a video or documents.
  A house that doesn't do this keeps every word as before.

* **iPhone: chat fixes from the first phone test** <!-- manual: chat -->
  (next iPhone app release). The keyboard now closes when you send a message,
  and a tap or a swipe on the conversation closes it too; the bottom tab bar
  steps aside while you type. The privacy line and the "Share with household"
  card no longer cover the first message, and the line wraps instead of
  ending in "…". Chat screens no longer show an AI model's name, at home
  or away, on a reply, an error or a picture's answer (the report you can send
  about a reply still names it, and an admin signed in on the phone is told
  which model to install): press and hold a
  message and choose **details** to see it, with why it was used (chat model,
  vision model because pictures were attached, or chosen for this message),
  when it was sent and how long it is. A reply that failed because a model is
  missing or short of memory says it in plain words ("Pictures can't be read
  here yet. An admin can turn this on in Settings → Chat & AI → Models.");
  only an admin who is signed in on the phone is told which model to install. VoiceOver users get
  **details** and **copy** as actions on each message. Without an admin
  sign-in the chat list now says that signing in as admin shows all chats in
  the house, with a link to sign in, where the switch used to vanish.

* **iPhone: "Heads-up before shaky results" now works in chat** <!-- manual: chat -->
  (next iPhone app release). The switch in Settings → Chat & AI → Chat, and
  the kinds you silenced with "don't warn me about this again", now go to your
  house with every message you send from home, as on Android. Before, the
  phone only sent them with a pick on a card, and the Settings switch didn't
  change what chat sent. Chat from away is unchanged.

* **A phone with a lot of calendar events can share them again.** <!-- manual: none (a fix: sharing works as before) -->
  A shared calendar over about 1 MB was refused, and the phone said there
  were too many events to send; the server now takes the 8 MB the phones
  stay under.
* **Upgrading a plugin from a file works for big plugins.** <!-- manual: plugins -->
  A plugin zip over about 1 MB can now be upgraded from a file; the limit is
  the same 100 MB as installing (through the dashboard it was about 64 MB). A
  long document handed to the home server from a phone chat is no longer
  refused over 1 MB either.
* **A new wake word now comes with a test result.** <!-- manual: wake-word -->
  Where this server trains words: after training, Domovoi has computer voices it kept out of training say the
  word, and the word's row on Settings → Voice → Wake words shows how many woke
  it, women's and men's apart, in a quiet room and with noise or music, with a
  plain verdict. A word you trained here before gets **Test this word**. These are
  computer voices of adults, not real people: children and accents aren't
  tested. It also counts false wakes over about 11 hours of people reading aloud
  (TV and music aren't covered), after a one-time 0.68 GB download that comes
  with the next training or **Check the GPU and trainer again**. The test adds a few minutes and
  the word works while it runs. The first test on a server also gets the speech
  recordings ready, which can take an hour or more and need **Test again** more
  than once. The trainer needs rebuilding for this (updates
  do it where Domovoi manages the trainer and internet access is on), and the
  next training of each word speaks its practice clips again, so it takes as
  long as a first one. **All test voices** lists every test clip, and a
  new test keeps a few you can play. **Download** puts the test results in the
  model card, and a word added from a file shows them as reported by the house
  that made it, not checked here.
* **Your chats follow you.** <!-- manual: chat -->
  A new chat you type while signed in as yourself now shows on your other
  phones and browsers where your sign-in is confirmed. Older chats, chats made without
  signing in and ones made by voice stay where they are. Your first
  phone or browser, and the ones it said yes to, usually carry over; others
  you're signed in on may need confirming once. A house that has never had an
  admin password confirms no sign-ins, so nothing follows there.
* **A stalled disk is waited out instead of restarted into.** <!-- manual: restart -->
  When the server's disk is so busy that Domovoi stops answering, it now waits
  for the disk, usually up to about three minutes, before restarting itself (a
  restart then only froze it again). A house that is truly hung still restarts, and
  Health says how long it waited.
* **The dashboard's chat no longer shows model names around the chat.** <!-- manual: chat -->
  Nothing under a reply, at the top of the chat or beside a picture you
  attach. Which model answered, and why, is in the reply's **details**:
  press the **…** under it, or right-click it. When pictures or chat can't
  work, it says so in plain words; model names in those messages are for
  admins.
* **A slow disk is much less likely to freeze the house.** <!-- manual: none (internal reliability, nothing to do differently) -->
  While Domovoi checked your audiobooks and other files, or wrote down an
  error, a disk that paused could stop everything until it woke up. Much of
  that work now happens to the side, so the house can keep answering.

* **iPhone: your chats are still there when you're away and offline** <!-- manual: chat -->
  (next iPhone app release). With chat from away turned on, the phone now
  keeps a copy of your chat list, and of the last 30 messages of each chat you
  opened, from the last time it reached the house. With no connection the
  away Chat list shows them under "Saved copy from …", and you can open a
  chat, read it and write into it: the message waits on the phone as **Not
  sent**, and goes only when you tap **Send now**. The copy is sealed on the
  phone, is replaced each time the house answers, is dropped after 7 days, and
  is deleted when chat from away is turned off or set up again or the house
  turns it off (the phone learns that from away, or when it next checks with the house at home),
  or the house or the person signed in on the phone changes.

* **Android: your chats still show when the phone can't reach the house** <!-- manual: chat -->
  (next Android app release). With chat from away turned on, the app now keeps a
  saved copy of your chat list and the newest 30 messages of each chat you
  opened (the last 20 chats), sealed on the phone like unsent messages. With no
  connection, the list and those chats show under "Saved copy from …", and you
  can write into one. The message is sealed on the phone like any unsent one:
  the app keeps trying to send it for up to 5 minutes (and tries again when the
  connection returns), and if it hasn't gone by then it waits as **Not sent**
  until you tap **Send now**. Back online, the live list replaces the copy. The copy is
  deleted when chat from away is turned off or set up again, the house turns it
  off (the phone learns that from away, or when it next checks with the house at home), the phone
  is unpaired, the house is forgotten or the person signed in on the phone
  changes, and after 7 days.

* **iPhone: a muted room phone is never dropped in on or listened in to** <!-- manual: rooms, talk, phone-room -->
  (next iPhone app release). A phone set up as a room now tells the house
  whenever its Mute changes, including after the app restarts or reconnects
  while muted. A drop-in, a call or a listen-in to a muted room is refused with
  the house's words ("That room's microphone is muted."), and one already
  going ends when the room is muted ("That room's microphone was muted, so the
  call ended."). In a call someone answered, the call stays up and shows a line
  when the room mutes. A house that doesn't know about this yet is told nothing
  new.

* **iPhone: music, podcasts and audiobooks keep playing behind your own <!-- manual: phone-music -->
  proxy or tunnel** (next iPhone app release). A paired phone now sends your
  house's pairing key with the audio address for a song, an episode or a
  book, so a house that asks for sign-in from outside the home no longer
  stops playback. Nothing changes on a plain home network, and a phone that
  isn't paired sends nothing.

* **iPhone: away chat and calls now say clearly where the connection stands** <!-- manual: chat, talk -->
  (next iPhone app release). Instead of one small grey line there is a moving
  picture of the cat, a badge, a headline and what happens next: connecting,
  the house getting ready, waiting, restarting, can't reach (with **Try now**
  and **What can I do?**), turned off, and for calls: ringing, connecting, in a
  call, and why a call didn't go through (with **Try again** and **Send a
  message** where they help). The header's mark beside **Call** has its own
  shape and words, and shows **Home reachable** only while the house has been
  heard from in the last minute or two. **Call** shows when calls are on
  at your house and your phone has internet, and a tap says why it can't call.
  With no internet the Call buttons are hidden and the card says "Calls need an
  internet connection."; they come back when the internet does. The picture
  holds still when the phone is set to reduce motion.

* **iPhone: see the lyrics while listening along** (next iPhone app <!-- manual: phone-music -->
  release). The "Listening along with…" bar has a **Lyrics** button that shows
  the words of the room's song, moving line by line with what your phone is
  playing, and following it to the next song. It shows only for a song in the
  library, and only when the house gives your phone lyrics.

* **Android: new chats you type signed in follow you onto your other phones** <!-- manual: chat -->
  (next Android app release; needs the matching server update). A new chat you type
  while signed in shows on your other confirmed phones and browsers, and the
  chat's header says it is private to you and the house's admins. Stopping
  sharing asks about other people's phones and browsers, and says "private
  again" afterwards. Under Chat's list a note says whether this phone shows your
  chats from other devices, and if it doesn't, how to change that
  (**not me**, then **this is me**). A card asking to link another phone to you
  says that yes lets it see and write in the new chats you type while signed in.
  A chat you start with the mic stays on this phone, so Chat reads its list
  again after a spoken turn. The reply details now word their reasons as the
  dashboard does.
* **Android: a reply's model name is in its details, not under it** <!-- manual: chat -->
  (next Android app release). Under a Domovoi reply you now see only the time.
  Press and hold a message, then tap "details" to see which model wrote it,
  and why it was used. Chat's notes and errors about pictures no longer name
  a model either, and asking a phone chat "which model are you?" now says
  only that it runs on this phone. Chat's hints say "attach a document or a
  picture to ask about it" (without "or a picture" when pictures can't be read
  here). When pictures or a reply can't be done for want of a model, someone
  who isn't a signed-in admin reads plain words ("Pictures can't be read here
  yet. An admin can turn this on in Settings → Chat & AI → Models."), and only
  a signed-in admin is told which model to install.

* **Android: Call buttons need internet** <!-- manual: chat, talk -->
  (next Android app release). The Call buttons for calls from away show only
  while the phone has a working internet connection. Without one they are
  hidden and a line says "Calls need an internet connection."; they come back
  when the internet does.

* **A yes given while the model server didn't answer is checked again.** <!-- manual: thinks -->
  If you agreed to a model while Domovoi couldn't reach its server, nothing is
  sent on that yes until the server answers. If it then says the model runs on
  the internet, as the question said, your yes stands. If the model turns out to
  run at home, no yes is needed. If the server answers but can't say where the
  model runs, it asks you once more, and not again after that; so too if it
  otherwise works but fails every time it is asked (errors 500 or 502, for a
  minute or more). While it can't be reached, is busy or starting, or won't let
  Domovoi in, the AI waits. Until then the model can show in the list of what
  you have agreed to.
* **Android: a muted phone or tablet used as a room says so at once** (next <!-- manual: none (nothing new to do; Mute is used as before) -->
  Android app release). With the matching server update, the house hears of its
  Mute right away, instead of up to a minute later, so nobody can drop in on it
  in the meantime. The app also says why when a drop-in or call is refused or
  ended because a room's microphone is muted.
* **A broken or emptied settings file no longer switches these back on.** <!-- manual: none (a fix; Health says it) -->
  Drop-in, calls from away, USB room adoption, guests changing the music, who
  sees problems, the memory extractor and the update check keep what you chose
  (Domovoi remembers it), and Health says so. If Domovoi can't read one of
  these and remembers nothing for it, on a house that is already set up it is
  off (drop-ins also ring first, and only admins see problems on Home) until you
  set it again.
  Deleting a line from `.env` no longer turns one of these back on: set it in
  Settings, or write the line.
* **A settings file that can't be read no longer turns AI or internet access on.** <!-- manual: none (a fix; Health says it) -->
  Domovoi keeps the last answer it read or remembers for AI, internet access
  and "always allow" lookups, and Health says so. A change typed into the file by
  hand that turns one of these off is remembered as soon as Domovoi reads it;
  one that turns it back on, after a restart. A damaged file with blank (NUL) bytes in
  it, as a power cut can leave, counts as unreadable; an empty or missing one
  does too on a house that has had the file or is already set up, while a new
  house takes the usual defaults. Whatever Domovoi has not read and does not
  remember is off; to turn it on again, set it in Settings or write its line. Once
  Domovoi has read the line that turned one off, or you turned it off in
  Settings, deleting the line doesn't turn it back on. Some other things you
  turned off, such as lyrics search, can come back on: check Settings. Before
  Domovoi saves over a damaged file it keeps a copy, exactly as found, as
  `domovoi/.env.damaged-<date>` (it holds your passwords and keys: delete it
  once you have checked your settings). If it can't keep the copy, it changes
  nothing.
* **With AI off, Domovoi's server doesn't contact the AI server at all.** <!-- manual: none (nothing to do) -->
  Not even to list its models, so turning AI on again can't say in advance
  what is already downloaded. Add-ons' requests to it are refused too.
* **A room the house knows is muted can't be dropped in on or listened to.** <!-- manual: talk -->
  A drop-in, a call to that room or a listen-in is refused with "That room's
  microphone is muted." (in a room with several devices, one that isn't muted
  is used). Muting during a drop-in or a listen-in ends it; a call to a person
  that was answered stays up and they are told. A satellite you have upgraded
  tells the house at once. **A satellite not yet upgraded, and a phone or
  tablet used as a room whose app doesn't send its Mute at once, tell it up to
  a minute late.** In that minute a drop-in is still accepted: the muted device
  sends nothing, but the caller is heard in that room, and unmuting then opens
  its microphone into the call. After unmuting, it can likewise take up to a
  minute before a drop-in is accepted again. A hardware mute button can't be
  known at all. The phone apps don't all say why: a call ended by a mute may
  just say it ended. A call to a device that has just connected, and says its
  Mute at once, waits for that word, at most two seconds.
* **Buttons for the Domovoi PC now work only on that PC itself.** <!-- manual: none (a fix; the page says what to do) -->
  Opening a media folder, and the other "this PC" actions, need Domovoi
  opened at `http://localhost:6369` (or `127.0.0.1`) on that computer, not
  through a proxy, a tunnel or another address. The Domovoi icon and the Mac
  app already do that.
* **A device that hasn't paired can't put its own words into Recent problems.** <!-- manual: none (a fix; nothing to do) -->
  Warnings about a connection that was turned away no longer repeat what it
  sent (this doesn't cover a house that turned strict satellite pairing off).
* **The open health answer says nothing about when anyone spoke.** <!-- manual: none (a fix; nothing to do) -->
  Timed-out requests and their times are on Health only for a paired or
  signed-in device, and the answer no longer gives your assistant's name (it
  says "Domovoi").
* **A proxy on the Domovoi server that hides visitors is caught for browsers.** <!-- manual: none (only a household's own proxy) -->
  If your own proxy on that computer passes on no visitor address, a browser
  coming through it from a public address now has to sign in or pair, and
  can't use "this PC" actions. Home devices that reach Domovoi through such a
  proxy under a public name have to pair too. A browser on the Domovoi
  computer itself should open it as `localhost`, by address, or by a `.local`
  name. Programs that aren't browsers can't be told apart: have the proxy
  send `X-Forwarded-For`.
* **A room's music stream is no longer reachable over IPv6.** <!-- manual: none (a fix; nothing to do) -->
  Each room's player streamed on every address of the server with no sign-in;
  it now listens on IPv4 only. Nothing to do: the players are set up again by
  themselves. A room that is playing during the update keeps its old setting
  until its music next stops or has been paused for a minute; it is never cut
  off for this. Anyone on your home Wi-Fi can still hear a room's stream.
  Listening along needs the server's IPv4 address.
* **Visitors from outside your home network now have to sign in or pair.** <!-- manual: guests -->
  This matters if you put your own reverse proxy, tunnel or public address in
  front of Domovoi. If you didn't, and your home network uses ordinary private
  addresses (most do), nothing changes. A home network or VPN that uses
  public-range addresses (Hamachi, or some building and campus networks) now
  counts as outside: pair or sign in once on each device there, and pair a new
  room satellite over an ordinary private address. Before, such a
  visitor got everything a guest on your Wi-Fi gets. Now the dashboard (and
  the core, port 6370, if you publish that too) answers: "You're connecting from outside your home network. Sign in or pair
  this browser to continue." Phones and browsers that are already paired or
  signed in work as before. For anything else (a wall display behind your
  proxy, say), pair it once with the household token, or sign in as admin.
  Your proxy must pass on the visitor's address (`X-Forwarded-For`).
  First-run setup can't be done from outside. A satellite that connects from
  outside your home keeps working if it is already paired; a new one has to
  be paired at home. If your proxy takes IPv6, your
  home devices that use public IPv6 addresses are recognised only when the Domovoi server has an address on
  the same IPv6 network: a Mac install, or a house with several IPv6
  networks, asks those devices to pair too. Details:
  [Security and privacy](SECURITY_PRIVACY.md#reaching-your-house-from-outside).
* **What was said while the AI server couldn't be reached isn't skipped.** <!-- manual: none (a fix; nothing to do) -->
  Domovoi reads it for things worth remembering once the server can be reached again.
* **Mute now ends a chat or a question too.** Muting a satellite during <!-- manual: rooms -->
  "let's chat", or while it waits for your answer, ends that; after you
  unmute it waits for its wake word. It also stops a wake-word recording.
  Satellites get this with **Upgrade satellite**. The server now also ends it
  for a satellite not yet upgraded when that one was muted while listening,
  but it can't tell if it was muted while a reply was still playing.
* **A dashboard you leave open pauses if something else answers.** <!-- manual: troubleshooting -->
  It now says "This isn't the house this page was opened on", stops sending,
  and keeps what you typed. It carries on by itself when your house answers
  again, and then sends a sheet it could not save meanwhile (a document is
  saved with your next change). If your house was set up again from scratch,
  or put back to 1.6.1 or earlier, the message stays: if so, and you're on your home
  network, choose "Open what's here". If what answers can't be
  read at all (some hotel sign-in pages), it stops sending without that
  message (one that redirects shows "This page can't tell which house this is"
  instead). This mainly helps when a laptop or tablet moves to another network. It is not protection against
  someone who has been on your home network: they can listen in, pass your
  messages through, or copy what identifies your house. It does not protect a
  page you reload or open fresh, cannot stop your browser sending cookies and
  some picture or audio requests to whatever answers, can miss a change for a
  few seconds, and does not protect against a plugin you installed. If your own
  proxy asks for its own sign-in by redirecting, let `/api/house` through
  without it, or the dashboard stops on "This page can't tell which house this
  is". That lets anyone who can reach the proxy read your house's id, a random
  number that says only that it is the same house.
* **Two Domovois in one browser no longer mix each other up.** If you open <!-- manual: troubleshooting -->
  your own house and a relative's in the same browser (both often answer as
  `domovoi.local`), a paired browser's dashboard now keeps each house's
  pairing, name, private chats and listening apart. Browsers that aren't
  paired, the server switcher's saved list and Games don't yet. Updating
  normally needs nothing from you. But a browser that was already mixed up
  may need pairing once more, and if the household token was changed and the
  browser has lost its device key (cleared cookies, say), you pair and then
  claim your person again (which may need an approval), and listens not yet
  sent and a guest Wi-Fi screen setting don't come back. A guest Wi-Fi screen
  set up through the server switcher may need turning on again. If 1.6.1 is
  ever put back, a browser loses its pairing, who the person is on it, any
  listens not yet sent and its guest Wi-Fi screen setting: pair again, pick
  your name again and turn the screen on again.
  This is a help against mix-ups, not protection from a house or network you
  don't trust. After updating, reload any dashboard tab that was left open.
* **Muting one satellite no longer loses what you said.** If you mute the <!-- manual: rooms -->
  device that's taking your command while you're still talking, another one
  that heard the wake word takes over, and nothing from the muted one is
  used. For this, a second device in the room (or a linked room) may keep
  listening to the end of your command; its copy is dropped unless it's
  needed. A drop-in, call, chat or letter is never started for a command you muted
  out of.
  Needs **Upgrade satellite** (and the next Android app release for a phone in
  room mode); until then a muted device behaves as before.
* **Voice ID no longer learns from another room's microphone.** When the <!-- manual: people, rooms -->
  best microphone for a command is in a linked room, Domovoi still tells who
  is speaking, but saves nothing to anyone's voice.
* **A drop-in or chat mode now needs the words.** The AI can no longer start <!-- manual: talk -->
  anything that opens a room's microphone, even this computer's own. Say it
  directly: "drop in on the kitchen", "call the kitchen", "listen in on the
  nursery", "talk to the living room", "patch me through to the office";
  "let's chat" for chat mode. If you ask another way, the house tells you what
  to say. A few loose phrasings the AI used to understand no longer start a
  drop-in.
* **You can use your own AI server.** Besides Ollama, Domovoi can now use a <!-- manual: thinks -->
  server that speaks the OpenAI API (vLLM, llama.cpp, LM Studio, LocalAI or a
  hosted service): **Settings → Chat & AI → Models → Where the AI runs**.
  Type the address and key, press **test connection**, pick the models and
  save. What you say and type then goes to that server. Nothing changes unless
  you do this.
* **A model on the internet now waits for an admin's yes.** This includes one <!-- manual: thinks -->
  you were already using, such as an Ollama cloud model: after updating, the
  AI says an admin needs to agree (with your internet answer No, it says to
  pick a model at home). Agree on **Home**, **Health** or the Models page, or
  pick a model that runs at home. Until then nothing is sent
  to it, add-ons' requests to the house's model server included; timers, music
  and other direct commands keep working. A held chat reply has **try again**.
  Only an admin can agree. **stop using this** on the Models page takes it
  back.
* **What counts as "on the internet".** A cloud model, or a server whose <!-- manual: thinks -->
  address is out on the internet. A server counts as at home when its address
  does (a private IP address, a one-word name, or a name ending in `.local` or
  `.lan`, for example) and it doesn't say the model runs elsewhere. Any other name
  with a dot in it counts as the internet, even if it is a computer in your
  house (`box.home`, `gpu.fritz.box` or a Tailscale name, say), and so does a
  name with accented or other non-English letters (use a plain one, for the
  speech server too): after
  updating, the AI waits until an admin agrees. With your
  internet answer **No**, a model on the internet isn't used at all. Domovoi
  believes what the server says, so know the limit: a gateway or relay at home
  that passes requests on to the internet counts as at home, photos included,
  even under **No**. If you run one, don't point Domovoi at it unless you
  accept that.
* **When Domovoi can't tell, the AI waits and says so.** If the server isn't <!-- manual: thinks, troubleshooting -->
  answering, the dashboard shows a card with **try again**. When Domovoi can tell that
  it refuses the key, the card says to check the key. If it might be an Ollama
  but won't say where the model runs, an admin is asked to agree, as for a
  model on the internet.
* **A model that isn't Ollama on this computer can do less.** That means an <!-- manual: thinks, talk -->
  OpenAI-type server, Ollama on another computer, or a cloud model. It can
  start only simple things: setting and checking timers and reminders (not
  cancelling them), adding to and reading lists, the time, sums, the calendar,
  headlines, music in the room you're in, searching your library, repeating
  what it just said and taking "never mind". Add-ons'
  voice commands through the AI don't run (their usual phrases still work),
  and a weather add-on is passed over for Domovoi's own weather on loosely
  worded questions. Chat voice mode is limited the same way. Say the usual
  phrases for anything else. Domovoi never sends your library's photos and
  videos or your scans to a model on the internet on its own; what you attach
  or ask about in a chat does go to the model you agreed to. If you already use Ollama on a second computer, or a cloud model,
  this applies to you.
* **If your setup is unusual.** A model server's redirect is no longer <!-- manual: thinks, troubleshooting -->
  followed: enter its final address. A model server at home is reached
  directly, even if the computer has a proxy set. Chat voice mode never uses a
  model on the internet, and needs a local Ollama memory model (the default).
  If its server (Letta) is on another computer and reaches Ollama by
  `localhost` or the default address, chat voice mode is now off: set
  `LETTA_OLLAMA_BASE_URL` to an address Letta can reach Ollama at over your
  network, then remove the old chat agents in Letta (what chat mode remembered
  is lost). If Ollama asks for a name and password, typed chat works but voice
  can't sign in. An add-on that uses its own network code isn't covered by
  these checks.
* **Answers are checked so they don't say the wake word aloud.** A wake word <!-- manual: talk -->
  in something a model wrote is left out. This helps against slips; it is not
  a guarantee.
* **Only the wake words your rooms use are left out of what is said.** A name <!-- manual: talk -->
  like Alexa or Jarvis is said unless a satellite or phone in room mode wakes
  on that word, or Domovoi can't tell what a device listens for (then every
  wake word it knows is left out). Just after you change a wake word, one
  line may still say the new one. Announcements, song and book titles, headlines and lists are
  now checked too.
* **Domovoi no longer drops names that sound like a wake word.** Only a whole <!-- manual: talk -->
  wake word is left out of what it says aloud, friends' messages included, so
  "Alex" is no longer taken for "Alexa". The other side of this: a word that
  only sounds like a wake word is now said, and might wake a speaker. A name
  that is exactly a wake word one of your rooms uses, such as a dog called
  Jarvis where a room wakes on "Hey Jarvis", is still left out.
  A wake word you respelled for the training voices is also left out as its
  name, when the name is its usual spelling ("Hey Colin" for "hey ko lin"),
  words trained before this included. If a word's name isn't that, rename it
  under Settings → Voice → Wake words. A respelling that looks very unlike
  the name may still be said in its usual spelling.
* **Reminders and calendar titles don't say the wake word either.** A whole <!-- manual: talk, updates -->
  wake word is left out when Domovoi says a reminder, a calendar event, a
  saved note or an earlier answer; names that only sound close, such as
  "Alex", are kept. **Upgrade satellite** for one room is now refused while
  Domovoi is being updated or restarted, as **Upgrade all satellites** is, and
  says why.
* **Upgrading all satellites has a Stop button, and copes with trouble better.** <!-- manual: updates -->
  **Stop** lets the satellite being upgraded finish and starts no more. A
  satellite that failed last time is tried last, so it can't hold up the
  others. A run cut off by a power cut or restart is not carried on hours
  later. On a Windows or Mac computer, the satellites wait for that part of
  the update too, and a run waits while a channel switch or an offline kit is
  going on. One limit: a Setup started from the Domovoi icon on a Windows PC
  is only noticed once it is installing, so let it finish before you press
  **Upgrade all satellites**. While a satellite is being upgraded, **Restart
  Domovoi** and updating from the dashboard are refused and say so; try again
  in a few minutes.
* **Android: "allow access" no longer does nothing once Android stops asking** <!-- manual: none (the button now says where to allow it) -->
  (next Android app release). After permission to see photos, videos or music was
  refused for good, the app now offers to open its page in the phone's settings. The phone backup screen
  also no longer says only selected items are backed up when you have allowed
  all videos, or all photos.

* **Android: photos and videos no longer look empty after "allow all"** <!-- manual: none (nothing new to do; the question now appears where it should) -->
  (next Android app release). On Android 14, allowing all videos could leave
  your photos showing "empty folder", or the other way round, with no way to
  allow them. The app now asks for both together, and offers **allow access**
  when it isn't allowed to see what the screen would show.
* **Android: the "move to…" list in Files stays put, with "move here" always on <!-- manual: none (moving a file works as the manual already says) -->
  screen** (next Android app release). With the phone's animations turned off
  it could vanish when you opened a folder and leave the screen unresponsive.
  The video player also has no more light strips above and below, and opening
  Settings no longer loads the voice before you have downloaded one.

* **Android room mode: muting and unmuting during a reply no longer lets it <!-- manual: none (mute already means mute; nothing new to do) -->
  listen again without the wake word** (next Android app release).

* **Android: away chat and calls now say clearly where the connection stands** <!-- manual: chat, talk -->
  (next Android app release). Instead of one small grey line there is a moving
  picture of the cat, a badge, a headline and what happens next: connecting,
  the house getting ready, waiting, restarting, can't reach (with **Try now**
  and **What can I do?**), turned off, and for calls from away: ringing,
  connecting, in a call, and why a call didn't go through (with **Try again** and **Send a
  message** where they help). The header's green or red dot is now a mark with
  its own shape and words. The picture holds still when the phone is set to
  remove animations.

* **Android: a long document's summary no longer risks being read twice at <!-- manual: none (a timing fix; nothing to do or see) -->
  once when Chat opens** (next Android app release). Its progress card also
  no longer says "paused" while a part is being read.
* **Android room mode no longer says it was muted when it is only <!-- manual: none (nothing to do or see) -->
  stopping** (next Android app release). Leaving room mode just after the wake
  word could tell the house the phone had been muted, so another device in the
  room could be asked to take over the command.
* **Android: switching the phone's chat model between CPU and GPU while it <!-- manual: none (nothing new to do; the switch now works) -->
  is still loading now loads it on the new one** (next Android app release).
  It could stay unloaded until your next question, and "retry" after a failed
  load could do nothing for a few seconds.
* **Android room mode no longer drops its first answers to the house** <!-- manual: none (a timing fix; nothing to do or see) -->
  (next Android app release). Rarely, just after connecting, the phone could
  lose what it sends back, such as its volume or the first wake word's claim.

* **Android: see the lyrics while listening along** (next Android app <!-- manual: phone-music -->
  release). The "Listening along with…" bar has a **Lyrics** button that shows
  the words of the room's song and follows it to the next one; where the
  lyrics are timed, they move line by line with what your phone is playing.
* **Mute in Android room mode now stops the very last bit of sound** (next <!-- manual: none (a timing fix; Mute works as before) -->
  Android app release). Tapping Mute could still send about one thirtieth of
  a second more from the microphone. Now nothing more is picked up and sent
  once you have tapped.
* **A phone or tablet in room mode can't get stuck "speaking"** <!-- manual: none (nothing to do or see; a fault no longer happens) -->
  (next Android app release). If an answer or an announcement broke off
  part-way, the room could stay on speaking and ignore its wake word. It now
  goes back to listening when nothing more of the reply has come for 25
  seconds, or 2 minutes with an older server.
* **Casting from the Android app when the house changes address** (next app <!-- manual: phone-music -->
  release): the controls follow to the new address. If the phone isn't paired
  there, it now says "Reconnect to the house to control this room." instead
  of doing nothing.

* **A phone or tablet in room mode no longer waits for ever for the server** <!-- manual: rooms -->
  (next Android app release). If the server takes the connection but has not
  finished it after 120 s, the room screen says "The server didn't finish
  connecting; trying again" and the phone connects again.

* **The dashboard can listen along with a room.** When a room is playing, its <!-- manual: music -->
  card on Home and on Music has a **Listen along** button, the same as in the
  phone apps: this browser plays what the room plays, while the room keeps
  playing, with the room's lyrics timed to what you hear. **Leave** stops it here only. Previous, pause and next in the bar
  act on the room, as on the phones. It's for paired browsers, not guests,
  and isn't offered on a dashboard opened over https.
* **Listening along holds up better.** <!-- manual: none (fixes; nothing new to do) -->
  Another device can no longer put your browser on a room's listener list, or
  take it off, on a dashboard opened at the house's own address, once the
  house has given that browser its key (a phone app, and a browser on its
  very first visit, are still taken at their word, as before). Joining
  just as a room stops or hands its music on now says so, in place of silence.
  A dashboard tab in the background stays on, closing it leaves at once, and
  after the computer sleeps nothing sounds until the house says it is still
  playing. Choosing **Listen along** right after **This browser** no longer
  drops it, and adding a song to an empty queue no longer ends it.
* **A room can't get stuck "speaking" any more.** <!-- manual: none (nothing to do or see; a fault no longer happens) -->
  If an answer or an announcement broke off part-way, a satellite could stay
  on "speaking" and stop hearing its wake word until it reconnected. The
  server now always says when a reply is over, however it ended, and a
  satellite that hears nothing more of a reply for 25 seconds (2 minutes with
  an older server) goes back to listening by itself and notes it under the
  room's **Last problem**. A satellite gets this with **Upgrade satellite**.

* **A command you mute during a drop-in stays in your room.** If you said <!-- manual: none (nothing to do differently; mute already means mute) -->
  something to Domovoi during a call and muted or cancelled it, a split second
  of it could still play in the other room. The server now drops that last bit
  itself, without relying on the app or satellite to hold it back.
* **Upgrade every room satellite when you update the house.** <!-- manual: updates, rooms -->
  **Update Domovoi** on **Settings → About & updates** now has a ticked box,
  **Also upgrade the room satellites**. The house updates first, then each
  room, one at a time; if the house update fails, no satellite is touched. The
  same card offers **Upgrade all satellites** whenever one is behind, and says
  how each room went. You'll see the box from the update after this one; right
  after getting this release, use the button.

* **Setting up a new house now asks your name.** After the admin password, <!-- manual: people -->
  **What's your name?** makes you a profile and makes that browser yours
  (**Not now** skips it). An "add me" request approved earlier can no longer
  undo what a signed-in admin chose since, and a signed-in admin is no longer
  told to ask an admin.

* **Signed in as admin, "add me" now just works.** On Home's **Who's using <!-- manual: people -->
  this browser?**, a signed-in admin who typed their name could be told the
  browser "can't prove which it is" and to sign in as admin, which they had.
  Now "add me" creates the person and makes that browser theirs at once, and
  picking a name does the same. A house with nobody yet opens the name box
  straight away. Someone who isn't signed in gets a **sign in as admin**
  button beside the explanation.

* **The server tells the phone apps what it can do,** so an app can hide <!-- manual: none (nothing to see; used by the apps) -->
  what an older house can't answer instead of guessing from the version
  number. A signed-in app can also read which commit and update channel the
  house runs.
* **Windows: the dashboard on the server PC now opens at** <!-- manual: troubleshooting -->
  `http://127.0.0.1:6369`, not `localhost`. A browser there keeps the two
  apart, so sign in (or pair the browser) once more. The tray icon also says
  when WSL isn't in the network mode Domovoi needs, and a restart or an
  update on a normal install isn't reported as another program.
* **A satellite's red light can be looked up afterwards.** Open the room, the <!-- manual: rooms -->
  satellite, **Controls**: an admin sees **Last problem** (when, and in plain
  words what the server told it went wrong), with earlier problems and
  disconnects under **details**. The last 20 of each are kept for 30 days,
  over a restart. Codes and times only: nothing said, no recording. A satellite
  also notes its own (too loud to make out, no answer in time, server out of
  reach at the wake word, a failed start) once you **upgrade** it. A light
  that stays solid red is usually a call or drop-in, not a fault; if nobody
  is in a call, the satellite couldn't start (check its microphone and
  restart it). Needs the database update (V131), applied by the usual update.

* **"Play the song that goes …" can now find songs your library's lyrics <!-- manual: lyrics -->
  don't have.** When nothing matches, the house's own AI model guesses up to
  three songs, and with "Synced lyrics from LRCLIB" on (Settings, Library) a
  guess counts only if LRCLIB's words for that song really hold what you
  said. A song you have then plays; one you don't have is named, or, if the
  house can stream songs, offered. With LRCLIB off or the internet answer
  No, a guess that is in your library is only asked about ("Did you mean
  …?"). The words you said stay in the house: LRCLIB gets a guessed title and
  artist (a title can be a line of the song). With the AI switch off there
  are no guesses. It needs three words or more and may take a few seconds.
  (With a model server elsewhere, or a cloud model, there are no guesses.)

* **Off switches work when the settings file can't be written** (a full or <!-- manual: dashboard-and-app, health -->
  read-only disk). Turning something off, or choosing something safer or
  quieter (internet: No, Friend Houses, calls, AI), now takes effect at once;
  Settings says it isn't saved and Domovoi keeps trying. It stays off through
  a restart where Domovoi could note it down (it says when it couldn't), and
  Restart asks first. If a restart did put one back, Health says which until an
  admin dismisses it. Turning things on still needs the save.
* **The memory extractor switch** (Settings → Advanced → Workers) applies at <!-- manual: notes -->
  once; it used to need a restart.
* **A friend who never finished connecting is dropped after two weeks away.** <!-- manual: talk -->
  If their house hasn't confirmed the friendship and can't be found for more
  than 14 days in a row while yours is working, it comes off your friends with a note.
  You can simply ask them again when they're back, with a new friend file.

* **Friendships that were never completed are cleared up.** If you accept a <!-- manual: talk -->
  request the other house has since taken back, or that expired, your house
  notices (their house no longer lets yours in 3 days in a row, or there is
  no trace of it for 14 in a row, counting only days your house was on and its
  connection worked), takes them off your friends and says why. A new request from them is never removed by this,
  or by an old "removed you" message that arrives late. Declining a second request
  from a house you accepted but never heard from removes them too. **Block**
  always works at once, and a removal that fails leaves your shares with that
  house as they were. Two houses can still disagree if the other one runs an
  older Domovoi or can't be reached for a week after it is removed. A
  removal notice is now tried for that whole week (it used to be dropped after
  about 40 minutes).

* **The Android app's Photos caught up with the dashboard** (next app <!-- manual: faces -->
  release): "Newest first" or "Oldest first" on the Timeline; "same person?"
  cards with Undo (pairs nobody is named in; named ones stay on the
  dashboard); faces are the house's own small pictures, kept in memory only;
  "Preparing small pictures" with Pause and Resume for an admin; and the
  server's note after forgetting a face or a person. With a server still on
  1.6.1, faces are cut on the phone as before, and the order control and
  "same person?" don't show until the server is updated. "Forget person" there
  now says what happens to their faces, hearts and albums, as the dashboard
  does.
* **Casting from the Android app shows the cover** of the song the room is <!-- manual: phone-music -->
  playing, in the player, the notification and the widget (next app
  release). Buttons answer sooner there and on the dashboard: the room is
  read again as soon as it has done what you pressed.
* **Playing in a room, the player now shows the room's song.** On the <!-- manual: phone-music -->
  dashboard, after Next, Previous, a song ending, or a change made by voice
  or from another device, the title and cover could stay on the old song
  while the time moved with the new one. Title, cover, time and the
  highlighted queue row now move together. In the Android app the
  highlighted row in the Player tab follows too (next app release).
* **Skipping a song in the full player no longer jumps about** (Android app <!-- manual: phone-music -->
  and the dashboard's player). The screen keeps its size and the tab you
  were on, Play doesn't flash while the next song loads, and the new song
  never shows the last song's time. The queue now moves along to the song
  playing. It waits while you are dragging a song or typing in its search
  box, and for 20 seconds after you scroll it yourself. The Android change
  comes with the next app release.

* **Accepting a friend request from a house you were already half-friends <!-- manual: talk -->
  with now reaches the other house.** If they had removed you without your
  house hearing of it and then asked again, accepting showed them as a friend
  here while their house kept waiting. Removing a friend also no longer stops
  working after a few hundred houses have been removed.

* **A settings save that can't be written is no longer half-kept.** Domovoi <!-- manual: dashboard-and-app -->
  used to apply the new values at once and lose them at the next restart; now
  it says they weren't saved and changes nothing, apart from the off switches
  above. A setting's text is limited to 4096 characters.
* **Two satellites in one room:** one whose answer to the wake word arrived <!-- manual: rooms -->
  late no longer leaves the server waiting on it. Existing satellites need
  "Upgrade satellite".
* **Friend Houses is for friends and family: the default limit is now 42 <!-- manual: talk -->
  friends** (it was 150). An admin can change it in Settings → Household →
  Friend Houses, under This house. Above 64 you're asked to confirm (more than
  one hidden address, so starting up and reaching friends can take longer);
  above 150, the old limit, you're asked twice (no house anywhere near that
  size has been run). A house that
  already has more than 42 keeps every friend and gets its current number as
  its limit; nothing about its addresses changes.

* **Domovoi's memory use is now limited, so it is much less likely to freeze <!-- manual: health -->
  the computer** (Linux). The next update puts its services (the server, the
  dashboard, document jobs and the AI the installer set up) under one memory
  limit sized from the computer (it keeps back 2 to 4 GB, or a quarter on a
  computer with under 8 GB, for the system and the desktop); out of memory, the
  AI is stopped first and Home and Settings → System → Health say why. **Not
  under that limit:** an Ollama installed or run another way (a snap or distro
  package, another port); the containers, which each get a ceiling of their own
  instead (database, search, chat voice mode); and every service on a computer
  with less than about 3 GB, which gets no shared limit. A service that keeps
  failing waits longer between restarts. Ollama restarts once during that
  update. On Windows and Mac installs, whose virtual machine already has a
  fixed size, there is no shared limit, but the containers do get their new
  ceilings. A small computer with AI on (8 GB, say) that used to answer very
  slowly may now have the AI stopped instead.
  `DOMOVOI_MANAGE_MEMORY_LIMITS=0` in `/etc/default/domovoi-update` leaves the
  shared limit out; the containers' ceilings stay.
* **Printing a spreadsheet (.xlsx) works again.** It was refused with <!-- manual: printers -->
  "couldn't be drawn for printing".

* **"Which room heard me", with several devices in a room** (needs "Upgrade <!-- manual: rooms -->
  satellite", and the next app release for phones):
  * A turn is freed however its command ends, so another device can be woken
    again at once, and a device asked to listen quietly is told to stop.
  * Muting, or a call taking the microphone, gives the turn up at once; a
    command a call cuts into isn't answered into the call, whatever the device.
  * A room's audio is only ever kept under that room's own recording opt-in,
    never under the opt-in of a room linked to it.
  * **Mute on a spare computer now means mute:** muting in the middle of a
    command cancels it, unless the server had already taken the whole command.
    It used to be answered with what was said so far.
  * **Update the server for mute to cover every device in a room.** With an
    older server, muting a device that is only listening along (another one
    heard the wake word first) can still have its words used.
  * On Pi and spare-computer satellites, **"hang up" now works for the whole
    call**: after one command said during a call, it was no longer heard.
    Needs "Upgrade satellite".
  * While a call is still opening ("Dropping in on the kitchen."), only "hang
    up" is acted on. Anything else said then is ignored, with no reply.

* **Calls and drop-in in the Android app** (next app release): <!-- manual: talk -->
  * A drop-in or other live call keeps going when you leave the app, with a
    Hang up button; full-screen pages and sheets show Hang up too, and a file,
    photo or camera picker the app opened no longer ends the call.
  * Away from home the calls screen says so, and says why it can't call.
  * A refused drop-in or ring key is explained in words, and you can hang up
    while a person is still being rung.

* **Away notes in the Android app** (next app release): a new message is kept <!-- manual: phone-chat -->
  even if the phone closes the app before it was saved, and a deleted one
  stays deleted.

* **Friend requests in the Android app** (next app release): where your house <!-- manual: talk -->
  and a friend's disagree, the app says so ("Still trying to reach them",
  "cleanup is still running"), and notices can be dismissed. These appear once
  your house has the matching Friend Houses update, which comes later.

* **Documents are read in a locked-down account** (Linux, Windows and Mac <!-- manual: ask-document -->
  houses). Chat documents, Word copies, print previews and scans are now
  handled by a throwaway system user with no network and no view of your
  files or settings. The update sets it up itself. If it can't on your
  system, everything keeps working as before and the update card says so.
* **The Linux installer shows the setup code** at the end when you run it at <!-- manual: start -->
  a terminal: the address to open, the code and its QR, on the terminal only
  (never in the output, journal or logs). Unattended runs, and the Windows
  and Mac installers, are unchanged.
* **AI needs a computer with at least 16 GB of memory.** The Linux installer <!-- manual: ai-off -->
  still asks "Include AI chat and questions?" on a smaller one, says why, and
  installs without AI; `--ai-models` there stops the run. **Turn AI on** in
  Settings is refused with the same reason. A home that already has AI on
  keeps it. Models on another computer are not affected, and
  `--ai-any-memory` overrides. The Windows and Mac installers already refuse
  a computer under 16 GB.
* **Announcements that wait for a call now report back.** If one is never <!-- manual: talk -->
  said (the call ran past 30 minutes, too many were waiting, quiet hours, a
  restart), the sender is told when it was sent from the dashboard, by voice
  or intercom, in chat, or by a routine: the dashboard shows a notice, a room
  or phone that asked by voice or chat hears or reads "Your message for the
  kitchen wasn't said: …", and a routine's run log is updated. The Android app
  (next app release) reports back too: it says an announcement will be said
  when the call ends, and shows the sender a notice if it never was. The iPhone app does not report back yet: it says "announced"
  for a room that is on a call; that comes with a later release. Needs the
  V127 migration. The words of the announcement are not stored, so a restart
  drops it (you are told).
* **A reverse proxy under a public name** that rewrites the `Host` header <!-- manual: none (only for people who run their own reverse proxy) -->
  must now have that name in `TRUSTED_HOSTS`. Without it, requests from its
  pages that carry the household token are answered `401`.
* **A satellite can restart itself when the server never finishes its <!-- manual: rooms -->
  connection.** After `[health] ready_deadline_sec` (120 s) without `ready`
  it drops the connection and shows the no-server light; after three in a
  row it restarts, at most once an hour.
* **Two new rows for each satellite in a room's drawer:** how it gets the <!-- manual: rooms -->
  room's music (and why not in step), and when and why it last disconnected.
* **Existing satellites need "Upgrade satellite"** to get the new recovery. <!-- manual: rooms -->
* **Card zips built before this update must be built again.** The Windows <!-- manual: pi-room -->
  card helper now takes only zips the Domovoi on the PC signed.
* **The Windows tray checks who is answering before it sends anything.** <!-- manual: troubleshooting, pi-room -->
  It used to send the admin password and sign-in to whatever program held
  Domovoi's port on the PC. Now, if another Windows program has that port,
  the tray sends nothing, says "Another program is using Domovoi's port",
  and won't open the page. The card helper also checks a card zip's size
  and signature before reading the whole file, and has a Stop button.
* **Windows installs: a proxy or tunnel on the server PC** no longer gets a <!-- manual: none (only for people who run their own proxy or tunnel) -->
  caller's address believed. Everyone who comes through one shares one
  sign-in throttle. For calls and kids' room listen-in, one that labels its
  callers (`X-Forwarded-For`) can't make an outside caller look at home; one
  that adds no header behaves as before this update.
* **Plugin settings are in each plugin's card** on the Plugins page, for an <!-- manual: plugins, radio -->
  admin. Radio (1.5.5) picks your state from a list, and Import FCC FM asks
  for it.
* **Radio's SDR listener address** refuses every spelling of "all <!-- manual: none (the setting itself refuses the bad address) -->
  interfaces" (`0.0.0.0`, `::0`, ...).

## 2026-12-19 — 1.6.1

Version 1.6.1: the Android app 1.6.1, released with the server's version
moved to 1.6.1 (nothing else in the server, the Windows Setup or the Mac
installer changes). The app's two native libraries, `libdomovoi_tor.so`
and `libdomovoi_calls.so`, are now the canonical Linux builds
(`native/canonical/README.md`): built from source by two unlike builders
that must make the same bytes, published as the domovoi-models releases
`domovoi-tor-arti-0.49.0-pq1-linux1` and `domovoi-calls-1.0.2-linux1`,
and held by Gradle to `android/native/*/SHA256SUMS`. The plain-language
summary is `docs/release/v1.6.1.md`.

### Highlights

- The Android app's native code is now built so anyone can rebuild it
- The way is open for F-Droid to build the Android app itself
- Nothing changes in how the app or the house works

### In short

* **Rebuildable native libraries:** CI rebuilds both libraries whenever
  their sources, records or build gates change, weekly, and before a
  release is signed, on the bare Ubuntu runner and in a Debian container
  with the network off, and refuses any difference from the recorded
  hashes or between the two. CI also builds the APKs with the libraries
  from source and requires them to equal the normal build, whenever the
  libraries' sources, records or build gates change.
* **Recording hashes:** the per-library `build-android.sh --install` no
  longer records Android hashes; they come only from the two builders'
  agreement (`native/canonical/README.md`, "Recording new hashes").
* **The iPhone** keeps the Mac-built xcframeworks of the same sources.

## 2026-12-17 — 1.6.0

Version 1.6.0: the server, the Windows Setup (1.6.0, with the Windows
satellite Setup beside it), the Mac server's installer and, released with
it under its own version, the Android app 1.6.0 (docs/CONTRIBUTING.md,
"Releasing"): rooms ring phones at home and from away, friend houses send
each other photos and files over a fast direct link, connections add a
post-quantum key exchange, and the house gains Routines, Recipes, a
whole-house backup and phone backup. It follows 1.5.1 (2026-12-07) and
holds every change merged since, gathered here by area (the entries
written as "1.6.0 (unreleased)" and the fixes merged on main after 1.5.1).
Migrations V095 to V126 run by themselves during the update. The
plain-language summary is `docs/release/v1.6.0.md`. The iPhone app has
its own version and ships separately.

### Highlights

- Rooms can ring your phone, at home and from away, with no cloud
- Send photos and files to friend houses over a fast, direct link
- Routines, recipes and a whole-house backup you can move

### In short

* **Plugins from any git host, and update checks only when you ask:** a
  plugin installs from a link to a public git repo on GitHub, GitLab,
  Codeberg or your own server (`https://<host>/<owner>/<repo>[@tag]`),
  through the same staging checks and trust screen as before. The trust
  screen names the host ("From GitLab"; a warning for a host Domovoi
  doesn't know; its own wording for a repo on your home network) and the
  commit that was fetched. Plugin updates are now checked ONLY when an
  admin presses **Check for updates** on a plugin or **Check all**: the
  daily check of GitHub plugins is gone, so the house contacts nothing
  about plugins until someone asks, and an "update" badge says when it was
  checked ("checked today at 14:05"). For a git link the check reads the
  repo's tags (`git ls-remote`, no code downloaded), decides by commit, and
  says so plainly when a tag was moved after you installed. With the
  internet answered **No**, a repo on your home network still installs and
  is still checked. Private repos aren't supported yet: "This repo needs a
  login; Domovoi can install only from public repos for now."
* **One full name, one person:** adding or renaming someone (on People, by
  "my name is", from a phone or a face) refuses a full name someone already
  has, whatever its capitals: "There's already someone called Joe. Add a last
  initial or a nickname to tell them apart." "Joe" and "Joe Jr", "Amber B" and
  "Amber C" are fine. Before 1.6.0 a "no" to "Is that you?" added a second
  Joe; it no longer does, and pairs from before keep working with the People
  page's note. Said aloud, the exact full name wins ("call Joe" is Joe), a
  shared first name is asked ("Amber B or Amber C?"), and names are matched as
  speech writes them ("Amber Bee", "Joe Junior", and a last part run into
  the first name, "Amberby", "JoJR"); replies use the name as stored.
* **Calls at home:** "Domovoi, call Mom" rings every phone Mom said is hers
  that is connected to the house; the first to answer is connected to the room,
  and the room says who answered. "Call the kitchen" is a drop-in. Each person
  chooses "Rooms can ring me" and "Don't ring me"; an admin can turn ringing
  off for anyone; a room's "Ask first for calls from away and in quiet hours"
  (off by default) makes it ask in its quiet hours. Nobody can call into a
  kids' room; a call from one rings only phones confirmed there. Calls are
  never recorded; the call list (who, which room, when, how it ended) is
  under each room's drop-in and on each person's page. Phones need the
  1.6.0 apps to ring. Calls from away: ringing a phone that's away with
  the app open, or on Android's opt-in ring-only link, and a phone calling a
  room. The ringing goes over the away chat link; the sound goes on a
  direct, encrypted link through fast transfer (Friend Houses), shown as
  "Future-proof" on the phone when it is. Works best when the router has
  UPnP on or a port forward; a call that can't connect says why, and the
  room is never disturbed. Settings → Drop-in → "Calls from away" turns it
  off.
* **Moved a house by copying its folder? "This is the house now":** a
  house moved by copying its data folder, with the old folder left in
  place, looks like a copy: it takes its own Docker identity and its
  plugins (Jellyfin, Kiwix, RomM) start new, empty servers. Remove or
  rename the old folder before the new one first starts. If it already
  happened, once the old folder is gone an admin presses **This is the
  house now** (Settings → System → Health, shown only for a house marked as
  a copy); the plugins take their servers back the next time Domovoi
  starts. Domovoi refuses while the other house is still where it was.
* **Is my house OK?** One sentence on Home, in Settings → System → Health
  and by voice or typed chat ("is my house OK?"), from what the house
  already tracks: database, freezes, speech, disk, rooms online, container
  incidents, updates, Friend Houses and the last backup. Household members
  see what "Who sees problems" allows; admins see the details.
* **Future-proof Friend Houses and chat from away:** connections between
  updated houses and apps now add a post-quantum key exchange (ML-KEM-768)
  to the existing encryption, inside Tor, so traffic recorded today is
  protected against being decrypted later by a future quantum computer.
  Friends whose house has it show a small "Future-proof" badge. Always on;
  connections from before both sides updated stay as they were.
* **Photos organizing** (Media → Photos): a Timeline by the date each
  photo was taken with a month jump, Favorites (each person's own, with
  "Liked by"), Albums kept only in Domovoi (whole household, or "Only me"),
  Places by town and "at home" (with photo locations on), "On this day"
  (and, if an admin turns it on, on Home), and "More like this" (with AI
  on). With "Understand photos and videos" off, everything that needs no
  AI still works. Photos search no longer lists files that have
  disappeared but are still kept in case they come back.
* **Routines** (Tools → Routines): a name, phrases, schedules (time of day,
  days of the week, days of the month), simple if-conditions and up to 20
  steps the house already does. None ship by default. Admins edit; the
  household runs them by voice, typed chat or "Run now". Missed times are
  logged, never run late.
* **Recipes and cooking** (Tools → Recipes): add a recipe from a link (the
  house fetches the page only when asked) or Cooklang text; "let's cook …"
  reads one step at a time in a room, offers timers, and shows the step in
  large text on screens.
* **Guest Wi-Fi card:** an admin sets the guest network; the house shows or
  prints a card with a QR code. The password is stored encrypted and is
  never spoken.
* **Files: compress and extract**, with an optional AES password. Extracting
  goes through the safe-zip checks and new size and count limits; a locked
  zip is marked "can't be checked".
* **Whole-house backup and move** (Settings → System → Backup & move): one
  archive with the database, settings, voices, plugins and, by default,
  media; optional password; checked before any restore. No schedule.
  Restored on a new PC whose media folders are elsewhere, the library's
  stored file paths are pointed at the new folders, so the first scan
  lists every song once (it used to list each twice). Media files on the
  house but not in the backup are kept; restore never deletes files. The
  admin sign-in ends during a restore: sign in again with the backed-up
  house's admin password.
* **Phone backup (server side):** a paired phone at home copies chosen
  folders to the house (photos to Pictures › Phone backups, videos to
  Videos › Phone backups), visible to the household, never
  deleted by the phone, with a per-person limit an admin can change. The
  phone apps follow. Edits are backed up too: the house keeps the original,
  its JPEG copy and the latest edit (`<name>-edited.jpg`); a new edit
  replaces the phone's earlier one and Revert removes it, only while it is
  still exactly what that phone backed up (never an original, a copy or a
  file changed in Files). Only the latest edit counts toward the limit.
* **Android app: no precise location.** The app no longer asks for precise
  location; it was used only to read the Wi-Fi network's name, so a phone
  chat now says plainly that it can't see which Wi-Fi it's on.
* **Kids' room listen-in:** an admin marks a kids' room and picks its
  parents; they and admins can listen in from a phone at home, with talk
  back, a chime by default, the satellite light on, 30-minute sessions and a
  log every adult can read. Nothing is recorded. Satellites need "Upgrade
  satellite".
* **Faster direct connections between friend houses** (first part): the
  Friend Houses page turns it on, checks the router, explains what a helper
  may need to do, and has a Test button. Tor still carries every
  coordination message; bulk data never falls back to Tor. Photos and
  files go over it (below).
* **Removing a friend tells their house:** it shows "<house> removed you as
  a friend" and drops the friendship too (told when it comes back if it's
  off, for up to a week; houses before 1.6.0 aren't told). What already
  arrived stays in both houses. Blocking tells them nothing.
* **Close friends, and at most 150 friends:** a house keeps an eye on up to
  8 close friends: they're checked every 10 minutes and show "Online".
  Other friends aren't checked; they show "Last seen" from the last time
  you really heard from them, and opening one's card checks it then. Every
  friend can still message, share and send as before. An admin picks the
  close friends on the Friend Houses page ("Make close friend"); on
  upgrade a house with more than 8 friends keeps the 8 it heard from most
  recently, and says so once. A house can have at most 150 friends
  (counting requests and friend files not used yet): past that, adding one
  says "This house has reached 150 friends, the most Domovoi supports.
  Remove a friend to add another.", and a house asking to be friends is
  told the same. A house that already has more keeps them all. Why 150:
  see SECURITY_PRIVACY, Friend Houses. A house that updates with more
  than 64 friends on its first address moves the extra ones to other
  addresses a few at a time, each as an ordinary address change; a friend
  keeps working on the old address until it has used the new one, or for
  seven days after it was told. A friend that was never reached in seven days
  is put back on its old address and tried again later.
* **Friend Houses' Tor is two containers:** `domovoi-tor` now runs only
  this house's onions (no SOCKS port) and a new `domovoi-fh-torclient`
  dials friends (SOCKS and the friends' keys, never the listener's folder).
  An existing house's `domovoi-tor` is made again with the new mounts on
  its first start; `docker ps` shows both, and the container guard expects
  both. A friend leaving the last place on one of this house's addresses
  no longer restarts Tor.
* **Friends on Domovoi 1.5:** a 1.6.0 house's friend files use the new
  pairing, which a house on 1.5 refuses ("from a newer Domovoi"). The
  1.5 house makes the friend file instead; the page says so.
* **Friend requests retry sooner:** a request that didn't get through is
  tried again after 30 s, 1 min, 2 min and then every 2 min, about 11
  minutes in all, instead of waiting up to 5 minutes; after that the house
  keeps trying every 5 minutes.
* **Honest friending wording:** both houses say the friend's house may need
  a few minutes to come online.
* **Re-adding a friend now usually connects in seconds** instead of a few minutes.
* **Friend houses can chat faster:** a friend's house may now send up to 30
  messages in any 5 minutes and 300 an hour (it was 60 an hour); past that,
  a message still waits and goes a little later, never lost.
* **Plugins and friends who aren't close friends (SDK 1.28):** a plugin
  still sees every friend with its "Apps with this friend" on: a friend
  that isn't a close friend keeps `has_plugin` from the last time its house
  said which apps it has, however long ago, and each `friends()` entry has
  a new `recent` (that word is under 6 hours old). `refresh(house_id)` asks
  that friend's house again now (at most once every 10 minutes per friend).
  Mail to such a friend makes the house call it then and send once its
  house answers; close friends are refreshed on a timer as before.
* **Photos with friend houses:** share an album with a friend house and
  their copy follows yours (one way), or send a few selected photos. Each
  photo is rebuilt from its pixels with only the date taken: no location,
  camera details, file names, likes, captions or faces leave the house.
  The friend accepts on a card in Friend Houses → Shares (an admin allows
  a new sender the first time); photos arrive over fast transfer, resume
  where they stopped, respect the daily limits and land in Pictures →
  From <friend>. Photos from a friend aren't offered for sending on;
  "Make my own copy" makes one that is yours. Faces in received photos
  are grouped under "From <friend>" in People, never named automatically.
  Photos shows a HEIC photo, its JPEG copy and its edit as one picture
  (the edit when there is one), understood once.
* **Files with friend houses:** "Send to a friend" in any Files row's ⋮
  menu (every tab, plugged-in drives and plugin folders included) or on a
  selection; a folder goes as one zip, without links or files that look
  like passwords or keys. Pictures sent as files go without their
  location (JPEG, PNG, WebP), and the sheet says when a format keeps it.
  Programs, locked zips and old Office files are flagged on both sides.
  The friend accepts on a card that lists each file; files arrive in
  Documents → From <friend>, are never opened by themselves, and the
  house doesn't preview, read aloud, print or index a file from a friend
  until someone makes their own copy. An admin can let a friend's files
  in without asking, up to a size. Files' downloads now always carry the
  sandbox header for anything that isn't a picture, sound, video, PDF or
  plain text.
* **Turning away chat off tells the phones:** when an admin turns away
  chat off, a phone that is connected from away is told so before the
  house's away address goes, and says away chat is off instead of
  "Connecting to your house…". The step waits at most a few seconds and
  never keeps Tor from stopping or reloading.
* **Chat from away says when the house isn't answering:** both apps show
  "getting ready" for at most 10 minutes after the house last said it was
  starting. After that the phone says "Your house isn't answering. Away
  chat may be off — check at home." Back on the home network, the phone
  checks and, when it is, says "Chat from away is turned off on your
  house."
* **iPhone: "May have been sent. Tap to retry"** stays on a message whose
  try may have reached the house, through retries, refusals, the window
  ending and the chat closing; it is never shown as taken back or Not
  sent.
* **Away chat changes take effect within about a second:** turning chat
  from away off or removing a phone reaches the house's away gate within
  about a second, even while the house is busy with other work, and
  stopping chat from away is about 10 seconds faster. Turning chat from
  away back on now usually takes effect right away.
* **Chat from away after a network drop:** both phones try a waiting
  message again by themselves when the network or the app comes back, and
  the house never gets it twice.
* **A failed check never clears a warning:** on both phones, a "can't
  reach" or "turned off" line is not cleared or softened by a check that
  fails.
* **"Not sent. Tap to retry" stays:** on both phones, a message in an
  existing conversation that couldn't be sent keeps its tap to retry, even
  when chat from away is turned off and on again, as long as the app isn't
  closed.
* **Vague music requests just play:** "play a song", "play music" or
  "play song" plays from your library instead of asking about a song with
  a similar name; only a track titled exactly "Music" or "Song" is asked
  about. A "yes" that comes after that question has lapsed no longer
  shuffles: Domovoi says it lost track and asks again.
* **Ask a room about itself:** "what's your wake word", "what's your
  name" and "what version are you" are answered from the house, never a
  model or the internet.
* **Commands still work when a small word gets swallowed:** "pause
  music", "skip song", "turn it up", "timer for 5 minutes", "make
  announcement", "what's on calendar" and others reach the right command.
* **Voice and chat:** "remember to …" without a time offers a reminder;
  "let them know …" goes to the person just asked about; "what time is it
  in the kitchen" answers locally; away chat can answer the web-lookup
  card; "Mm-hmm?", "Whatcha need?", "Hiya!", "Need something?", "Need a
  hand?", "You rang?", "Tuned in." and "Yep?" are gone from every house's
  greetings.
* **Rooms:** a turn cut off before its answer leaves a history row.
* **Plugins:** static files ending .gz, .br or .unityweb are served with
  their Content-Encoding, so compressed Unity builds load without the
  decompression fallback.
* **Windows:** Setup shows how much memory Domovoi may use, with a slider;
  the tray shows "Memory: using A of B GB · change". The default is
  unchanged.
* **Releases** carry an iPhone parts list (SBOM) beside Android's.
* **Memory use: Smart** (Settings → System → Health, admins): the AI models
  stay loaded during the hours your household usually talks to Domovoi,
  learned from voice history (admins only see them; forgotten with it), and
  are freed after a quiet spell and overnight. On a server without a
  graphics card the model that chooses what to do stays loaded. The models
  start loading at the wake word; the file cache is handed back right after
  a scan, photo understanding, a backup, an import or wake-word training.
  **Always ready** keeps today's behaviour; **Lowest memory** frees them
  after each answer and offers a smaller model and, on Windows, a 10 GB
  limit, each only after you say yes. Health and Setup say "using X GB now,
  up to Y GB". Plugins follow the choice too.

### Operator notes

* Friend Houses images (Tor, the listener, the fast-transfer helper, the
  photo decoder; no migration): a restart never rebuilds one. A change to
  an image's inputs (its Dockerfile, code or the pinned helper modules)
  builds from Docker's cache, so a code change downloads nothing. The
  monthly refresh still runs `--pull --no-cache` so Debian's security
  updates land, but only when the internet setting allows; under "never",
  or when the download fails, the current image is kept and the log says
  so (before, a failed refresh left Friend Houses without Tor, the listener
  or the helper). The photo decoder gets the monthly refresh too (it had
  none). The refresh's date is the image's own `org.domovoi.refreshed-at`
  label, carried over by a cached build; a failed refresh waits 6 hours,
  remembered across restarts in `image-refresh.json` in the config folder.
* Plugins from a git link (no migration): `install_source` gains `git`, with
  `source_ref` = `<link>@<branch or tag>#<commit>`. The core runs the
  house's own `git` (2.37 or newer, found at a fixed system path:
  `/usr/bin/git` on the Linux install, which provision.sh already
  installs) for these links only; a house without it says "git isn't
  installed on this house." Its work folders live in the service user's
  own `~/.domovoi/plugins/.git-work/` (0700; refused if it is a link, someone
  else's or open to others), are removed after each run, and are swept at
  every core start. A github.com link in any spelling takes the GitHub path
  (repository pin, release checksums), and a GitHub-installed plugin can't
  be upgraded from another host without a reinstall. New admin routes `POST /v1/plugins/{slug}/check-source`
  and `POST /v1/plugins/sources/check-all` (web: `/api/plugins/...`). The
  plugin update worker (`plugin_update_check`) and its setting
  `PLUGIN_UPDATE_CHECK_TICK_SEC` are removed; the `/v1/plugins/updates`
  answer loses `interval_sec`.
* Calls from away (no migration): seven `call.*` requests on the away chat
  link, a new `BYE max_age` code for the ring-only link, settings
  `CALLS_AWAY_ENABLED` (on, now also a dashboard switch) and
  `CALLS_RING_LINK_MAX_AGE_H` (24). The listener's image changes (wire and
  listener sources). The fast-transfer helper gains a call mode and a new
  piece, libopus 1.5.2, built from xiph's release to WebAssembly during
  vendoring (no new npm package): its vendored files and pin change. A live call slows fast
  transfers to 4 Mbit/s while it lasts.
* Calls (V114): `devices.ring_key_pub` / `ring_key_at`, the `call_prefs`
  table, `rooms.calls_ask_first`, and the call log's columns on
  `dropin_calls` (`kind`, `caller_person_id`, `callee_person_id`,
  `caller_device_id`, `answered_device_id`, `via`, `future_proof`,
  `answered_at`, `end_reason`; new statuses `ringing`, `missed`,
  `refused`, `cancelled`). New core sockets `/v1/calls/listen` and
  `/v1/calls/{call_id}/audio` (home network only), new routes under
  `/api/calls`. The call log is now pruned with voice history. A new
  household token or a device key reset drops a phone's ring key: the app
  registers a new one by itself on the home network. uvicorn's lines for
  `/v1/calls/listen` are no longer logged, and call ids in paths are
  logged as `{call_id}`.
* Phone backup edits (V116): `phone_backup_uploads.replaces_sha256`,
  `media_faces.carried_from`, and a new route, `POST
  /api/phone-backup/remove`. Pairing applies to every Pictures library:
  `media_items.paired_jpeg_id` now also points a JPEG copy, or an original
  next to `<name>-edited.jpg` (Google Photos exports and Android editors
  make these), at the edit Photos shows. On the first walk after the
  update, only machine results of the members no longer shown (automatic
  dates, captions, tags, unconfirmed faces) are dropped and made again for
  the shown file. Nothing people did is lost: hearts, album memberships and
  album covers move to the shown photo (merged where it already had them),
  and confirmed, named or rejected faces go with it and land on the
  matching face once it is understood (one that matches nothing is kept on
  the file it came from). Revert moves it all back. Friend-share marks stay
  with the file whose bytes they describe: received marks on the received
  file, sent marks on the file sent (an album shared with a friend then
  sends the edit).
* After a refused update (unsigned commit, wrong origin or branch), when the
  program files are at a commit the update unit never installed (a `git
  pull` by hand), Settings → About & updates says so and an admin can
  **Put the files back** to the installed version (confirmed, never
  automatic, refused while files have local changes; `POST
  /api/config/version/put-back`). Health's last update row shows it too.
  Works the same on Windows and Mac installs. See LINUX_HOST.md, Signed
  updates.
* New containers/helpers: the fast-transfer helper (`fh-direct`) needs its
  pinned `node_modules` vendored by the release before it can run.
* The guest Wi-Fi password is sealed with `~/.domovoi/secret-box.key`; the
  whole-house backup includes it.
* A whole-house backup records the house's media folders and `~/.domovoi`
  (header `roots`). A restore rewrites the stored full paths under them
  (songs, the music trash, cover-art copies, audiobooks, podcast episodes,
  plugin folders) to this house's folders before the database is swapped
  in. A backup from an earlier 1.6.0 build has no `roots`: they are worked
  out from the media it carries, and without media the restore says the
  paths couldn't be matched (the next scan can then list a song twice).
  The restore result gains `paths_moved`, `paths_moved_by`,
  `paths_outside`, `paths_outside_count`, `paths_roots` and `paths_note`.
* Satellites need "Upgrade satellite" for the kids' room light.
* Memory use: a new root path unit, `domovoi-cache-trim-now.path`, and the
  service user's `/var/lib/domovoi-cache-trim/request/` folder (installed by
  the update). `ollama_keep_alive` is now the Always ready value and the
  most Smart ever asks for; a pinned `OLLAMA_KEEP_ALIVE` still caps it.

### Since 1.5.1: security fixes from its review, plugin checks, Windows Setup follow-ups

Hardening from the review of 1.5.1 (all rated Low, no known misuse):

- **A wrongly shaped request never comes back.** The dashboard's own
  "invalid input" (422) errors now drop the submitted value, as the core's
  already did (a too-short new password no longer comes back), and a few
  hand-written refusals (a document or podcast path, a satellite card's
  board or microphone) no longer echo a value or a server path.
- **The AI models pages are household reads.** Installed models, model
  downloads and the model catalog now need the household key or an admin.
- **"Someone new" asks are capped:** at most 20 can wait house-wide and 5
  an hour from one network address; the admin list shows the oldest 100
  and a total. New refusal codes: `too_many_waiting` (house-wide) and
  `too_many_from_here` (one address).
- **Subscribing to a podcast** checks the feed within its 6 seconds, at
  most 3 checks at a time (a fourth answers "busy, try again").
- **Card games:** Solitaire keeps only the last 50 moves in memory. Euchre's
  deal fingerprint is keyed, and every table's seed is now 128 bits
  (Games 0.1.15, Cards 0.3.1), so no player can work out the other hands.
  Two houses playing each other need the same Games version; an older one
  is told to update. A game by mail started before the update still
  checks out.
- **A shared list from a friend house** can no longer be named so that it
  ends in the wake word.
- **Plugin settings** refuse a number that isn't finite, and two first
  starts at once can't create two server identities.
- **An admin can say no to all waiting "Someone new" asks at once**
  (Settings → Phones & browsers), and the per-address limit is counted
  before anything is stored, so a burst can't slip past it.
- **Plugins are checked at every load.** An installed plugin's files are
  fingerprinted when it's installed and checked each time it loads (core
  and dashboard); a plugin whose files changed doesn't load and says why.
  A plugin can't ship a top-level Python file that shadows another module,
  every path its manifest names must stay inside it, and an install staged
  but never confirmed is removed after a day. A plugin installed before
  this records its files at its first load.
- **A plugin install that can't reach GitHub** says so (`github_unreachable`)
  instead of failing with a server error.
- **Downloading many Documents at once** builds the zip on disk, not in
  memory.
- **The dashboard loads React's production build** (the same version), so
  pages are lighter and faster.
- **The phone apps' Tor library** is rebuilt with serde_json 1.0.157,
  which fixes RUSTSEC-2026-0649, RUSTSEC-2026-0650 and RUSTSEC-2026-0659
  (1.0.154 had all three). The 1.6.0 apps carry it.

Windows Setup:

- An uninstall no longer leaves an empty `C:\Program Files\Domovoi` folder.
- Bringing kept data back removes the emptied kept folder.
- When brought-back data is waiting to load, Setup only offers to carry on
  with it (a silent Setup just carries on), and an identity backup given
  with `/identity=` is not applied over it.
- A house the 1.5.0 Setup brought back is carried on with too.
- A kept folder that may be a half-finished install says so and isn't
  preselected.
- Firewall rules an uninstall couldn't remove are removed at the next
  restart.
- The tray icon can't start again in the middle of an uninstall and leave
  its file behind.
- The kept folder offered first is the newest by its data, not by its
  name, and a small one shows its size in MB.

## 2026-12-07 — 1.5.1

Version 1.5.1: the server, the Windows Setup (1.5.1, with the Windows
satellite Setup beside it) and the Mac server's installer. It is a fix
release for the server and Windows (docs/CONTRIBUTING.md, "Releasing"):
**the Android app is unchanged and stays 1.5.0**. It isn't released
again, the v1.5.1 release carries no APKs, and `android/release.json`
still names v1.5.0, so servers keep handing phones the app from there.
The phone-app changes already on `main` (the "someone is waiting for an
admin" note and an admin phone's notice) come with a later app release.
It follows 1.5.0 (2026-11-30) and holds every change merged since,
gathered here by area; nothing else changed in the release commit
itself. The plain-language summary is `docs/release/v1.5.1.md`.

### Highlights

- Voice answers come sooner, with fewer waits for the AI to get ready
- Say the wake word and your command in one breath, with no greeting
- Someone new can wait days for an admin, and the dashboard says so

### In short

What a household notices:

* **Voice:** fewer "Just a moment, I'm getting ready." waits, since the
  AI models now fit in memory together; a command said straight after the
  wake word is heard without a greeting first; a false wake gives the
  music back after about 5 seconds instead of 30; a room no longer goes
  deaf while music plays; an answer that asks you something keeps the
  room listening for your reply.
* **Rooms:** a Pi's ring no longer stays on "thinking" after a dropped
  connection, the resting ring shows music that starts outside a turn,
  and Home says when a room was last heard even while the server is
  busy.
* **Someone new** waits until an admin answers (at most 7 days), and the
  dashboard tells anyone not signed in as admin that someone is waiting.
  The sidebar names the person a browser belongs to.
* **Photos** lists photos only, Faces is its **People** tab, a tile is
  the picture and its date, and you can find a photo by the words in it.
* **Friend Houses by voice** asks for the message when you don't say one,
  and understands a friend house's name heard slightly wrong.
* **Updates** can roll back again: a house database saved before
  an update restores (migration V094).
* **Security:** pictures, videos and downloads on the dashboard no longer
  carry the household key in their links; a read-only cookie, good only
  for those, takes its place.

**Migration V094**, run by the update: the library's search function
names its helper's schema, so a database dump of the house restores. The
stored search text doesn't change. Nothing to do.

By hand, after updating:

* **Upgrade each room** (Settings → Household → Rooms → the room's
  **Overview** tab → **Upgrade satellite**): the satellite code changed,
  for talking straight through the wake word, the shorter false wake, the
  ring fixes and the no-answer apology. A room on older software keeps
  working.
* **The phone apps** stay Android 1.5.0; nothing to update on a phone.
* **The AI context window** (`ollama_num_ctx`, `ollama_tool_num_ctx`) is
  now 8192 when it was never set. A value saved on the dashboard, 0
  included, is kept; 0 lets the AI server choose, which on large graphics
  cards can push the models out of memory.
* **Plugin authors:** the plugin SDK is now 1.26 (see "Plugins and the
  SDK" below). Update Domovoi before installing a plugin that asks for a
  newer SDK.

### Voice and rooms

- **Fewer "getting ready" waits.** With no context window sent, a newer
  AI server picked one from the total graphics memory (32768 on a 24 to
  48 GB house), so the router and the Q&A model couldn't stay loaded
  together and almost every voice turn waited for a cold load. Both
  windows (`ollama_num_ctx`, `ollama_tool_num_ctx`) now default to
  **8192**, the same value, so one model serving both roles never
  reloads. 0 still sends nothing. `provision.sh` and the core's model
  slots count 8192 too: a new 24 GB CPU-only server starts with
  `OLLAMA_NUM_PARALLEL` 1 at these defaults (2 with both windows at 4096);
  32 GB and larger servers are unchanged.
- **Talk straight through the wake word.** Someone still talking after
  the wake word gets no greeting or chime: the capture opens at once and
  keeps their words. A pause still gets the greeting. Nothing is recorded
  while a sound plays, and a short guard skips the wake word's own tail.
- **A false wake ends after 5 seconds of silence,** not 30, and the music
  comes back. The room's **Wake word wait** (`[listen]
  wake_pre_speech_timeout`) is 2 to 20 seconds on a slider, or 0 (off) in
  `config.toml`.
- **A room no longer goes deaf while music plays.** Every wake now ducks
  the room's music, and a turn with nothing heard brings it back; a
  claim that answered late no longer swallows the satellite's next turns.
  A capture that ended on speech but came back blank says "Sorry, I
  didn't catch that." instead of nothing.
- **Talking over a reply stops what it was about to do,** such as a Wi-Fi
  reconnect or music it was starting. Only a real barge-in undoes it, and
  only music the turn itself started.
- **A dead AI server fails fast,** with the outage line and no "One
  moment." first, also on a server running natively on Windows.
- **The satellite apologises** when the server drops the connection
  while it waits for a reply.
- **A Pi's ring leaves "thinking"** when its connection drops mid-turn
  (a 1.5.0 fault), and a room's resting ring follows the room's player,
  so music or a story started after the reply shows on the ring at once.
  A strip with no lights no longer stops the satellite.
- **Every room dropped at once** when the server's disk was saturated:
  the file work every satellite asks for on reconnect (the sound, code and
  wake-model lists, plugin payloads, signed envelopes) now runs off the
  server's main loop. Each satellite also logs every 10 minutes how its
  wake word scores against the room.
- **Answers that ask you something keep the room listening** for your
  reply: never after a filler closer, a long capture, a typed turn or an
  interrupted answer. The models are told not to end with filler
  questions.
- **A room's voice check:** a "yes" too short or noisy to score counts on
  the asking turn's score. A yes that scores as someone else, or a voice
  that opted out, is still refused (SECURITY_PRIVACY.md).
- **Commands:** "tune the radio to ninety point five" tunes 90.5;
  "shuffle … everywhere" and "shuffle … upstairs" play, and "yes" to "Did
  you mean …?" keeps the play's place; "play this in the kitchen" shares
  what plays here with that room (a song called "This" still plays as a
  song); "make a list" asks the list's name; "jot down" or "take a note"
  alone asks what to note; "what's playing" after a stop says nothing is.
- **A tool call the house can't do** goes to the Q&A model instead of a
  broken "I don't know how to …" line. Chat tools play in the room the
  call names, and ask which room when they can't tell.
- **Banners and toasts name the room,** not its id.

### Someone new and admin approvals

- **"Someone new" waits** until an admin answers or the asker cancels, at
  most 7 days, and its yes can be collected for 7 days, so a phone that
  was off at the time still becomes the new person's. Claiming a device
  and a device key's ask still last 5 minutes.
- **Anyone not signed in as admin** sees "Someone is waiting for an admin
  to say yes. Sign in as admin to see who." with a sign-in button. The
  asker's page checks less often as the wait grows and has no deadline.
- **The sidebar names the browser's person,** with the admin state under
  it; a shared screen says "Shared screen".
- **New reads:** `GET /api/claim-requests/waiting` (a count only, never a
  name, code, person or device) and `GET /api/devices/{id}/claim-requests`
  (a device's own open asks, proven by its device key). API_REFERENCE.md
  and SECURITY_PRIVACY.md say more.

### Photos and videos

#### Photos shows photos only; Faces is Photos ▸ People

* **Photos lists photos only.** Its grid, search, counts and progress line
  leave videos out (the page asks `GET /api/media/search` with
  `kind=image`). Every video is on the Videos page, which has always
  listed the clips in the Pictures folder too.
* **Faces is the People tab of Photos.** No Faces entry on any launcher;
  the tab shows under the same rule the page had ("Recognize faces" on,
  not a guest, not a shared screen, not when the server refuses).
  `#faces`, `#faces/person/<id>`, `#faces/group/<id>` and `#faces/hidden`
  open `#photos/people/…`. A saved menu layout or phone bar that names
  `faces` simply drops it.
* **The answer names the right page.** A chat or voice search that found
  only videos says "They're on the Videos page."; photos and videos, "the
  Photos and Videos pages". A video found by the search in Settings plays.

#### Also in Photos

* **A tile is the picture and its date.** The "Might show" guess moved to
  the photo's details.
* **Find a photo by the words in it:** "find the photo that says corner
  market", "show me photos with the word total", "any photos of a
  receipt". The asking words drop out of the search (quoted text is kept
  as an exact phrase), and these questions go to photo search instead of
  the Q&A model, typed or spoken.
* **Answers name the right page** from every item found, not only the
  cards shown: twelve photos and a video read "photos and videos".
* **The "Understand photos and videos" card** updates when the work is
  done, instead of showing items still waiting.

### Music, radio, podcasts and news

- **Radio:** a station's on/off switches apply at once, with no restart;
  song details that started on a 4096-byte edge are read; **Forget** asks
  first; a new stream address checks for song details again.
- **Podcasts:** subscribing to a page that isn't a podcast feed is refused
  with a plain reason (a feed that can't be reached right now still
  subscribes, so subscribing offline keeps working). Podcasts and News
  show the server's reason when an add is refused.
- **Music:** removing a track after a drag reorder leaves the playlist
  drawer; **Smart matching**'s off text says what turns it on, and its
  counts refresh after **Edit names**; Stats rounds minutes one way.

### Chat, calendar and Home

- **A renamed, archived or shared chat** refreshes every chat list at
  once, without jumping to the top.
- **Calendar:** an event that ends before it starts is refused in plain
  words, on create and on edit.
- **Announce:** Enter opens the read-back and never sends it by itself;
  the read-back closes when **Send** is pressed.
- **Home** says when a room was last heard, not when it last connected,
  and doesn't count rooms offline while the server is down.
- **The desktop page list scrolls** when it is taller than the window.
- **The documents editor** closes quietly, and a document path outside
  the Documents folder is refused without naming the server's folders.

### Friend Houses

- **"Send a message to …" by voice** asks "What should I tell …?" and
  listens for the message, then reads it back and sends it only on a yes.
  "Never mind" or a bare no sends nothing.
- **A friend house's name heard slightly wrong** still matches: a doubled
  letter, y and i, ph and f, ck and k, z and s, a trailing s, or one letter
  off when only one friend house is that close. A room or person the house
  knows always wins, and two friend houses that sound alike are never
  guessed. With Friend Houses on, an unknown name says "I don't know a
  room or friend house called …".
- **A shared list whose name is already taken here** (like "groceries")
  is accepted as "groceries (from …)".

### Updates and the database

- **A house database dump restores again** (migration V094). Since V058
  a dump stopped at the music library's table, so an update that had to
  roll back could not restore the database saved before it. A
  test now dumps and restores the fully migrated database the way the
  update does.
- **The server no longer hangs at start** on a sound encoder that never
  exits: the room sounds are made in the background and given up after
  10 minutes, and satellites keep the sounds they have.
- **Windows Setup keeps your house.** Running Setup again over an existing
  Domovoi (a repair or an upgrade by hand) that fails now keeps Domovoi
  and its data, and puts its service back the way it was: started again if
  it was running. It no longer offers to remove everything. After a failed
  first install, "keep what Setup did" is the default answer, and the
  uninstaller removes data silently only when Setup's own undo asks for
  it. **To repair Domovoi on Windows, use the latest Setup (1.5.1 or
  newer); older Setup files can offer to remove Domovoi's data if the
  repair fails.**
- **Windows Setup, more fixes:**
  - Removing what a failed first install changed now finishes, even when
    a firewall rule can't be removed (it says which rules are left).
  - A silent install (`/VERYSILENT /SUPPRESSMSGBOXES /internet=…`) now
    runs through, including after the restart it may need.
  - `/SUPPRESSMSGBOXES` really suppresses Setup's and the uninstaller's
    messages, taking the safe answer.
  - The last page no longer cuts off its text.
  - Setup always installs in Program Files: `/DIR=` is refused.
  - Data kept by an earlier uninstall and brought back by a new install is
    never deleted by a later uninstall, even if bringing it back didn't
    finish.
- **Install-time downloads, whatever the internet answer.** The installer
  now also fetches the Domovoi wake word and the base wake-word models
  (a phone in room mode needs them to wake). An install answered "No" to
  the internet question no longer stops at the speech-recognition step.
  If the wake words can't be downloaded, the install carries on with a
  note saying what to do.
- **The phone app stays current on "Sometimes" and unanswered houses
  too:** after an update names a newer Android app, the server fetches
  it (signature and checksum checked, as before). "No" still fetches
  nothing.
- **The Tor libraries for the phone apps** moved to Arti 0.49.0 for two
  security advisories; they ship with the next app release. The release
  workflow now attaches each release's build provenance, and a
  dependency (filelock 4.3.0) clears its advisories.

### Security

Hardening from the seventh security review and from testing, with no
known misuse:

- **Dashboard pictures, videos and downloads no longer carry the
  household key in their links** (R7F-WEB-1). A request that shows a valid
  key gets a read-only cookie instead: HttpOnly, SameSite=Strict, 24
  hours, renewed while the page is open (`GET /api/auth/media-cookie`). It
  holds a signature, never the key, and changing the key ends every older
  cookie at once. Protected media is now cached as private.
- **That cookie opens only what a page loads by address** (R7F-WEB-2):
  the 14 picture, video, document, download, chat-file and wake-clip
  routes, and, until a plugin marks which of its reads a page loads by
  address (1.6.0), plugins' household reads. Every other read and every
  write still needs the key itself. SECURITY_PRIVACY.md describes it.
- **The Play page** sends the household key in its connection handshake,
  not in the address.
- **A room's "let them in?" question now ends shortly after the call
  stops ringing:** a late yes no longer connects the two rooms, and says
  the call has ended. Before, a yes long after the ask opened both rooms'
  microphones.
- **A refused update says what is on disk** (R7F-UPDATE-1). When the
  update service refuses a commit (no valid signature, the wrong origin or
  branch, an unsigned release) but the files on disk were already moved to
  it, for example by a pull done by hand, the message now says the files
  are at a commit that wasn't installed, that the services would start
  from it at their next restart, and the exact command to move back to
  the commit last installed. It says "nothing was changed" only when that
  is true. LINUX_HOST.md's by-hand pulls now check signatures or point to
  **Update Domovoi**.
- **A 422 from the core never repeats the value that was sent** (the
  dashboard's own 422s still did in 1.5.1), and switching the AI model
  checks who is asking before anything else.

### Plugins and the SDK

- **SDK 1.26.** 1.23: `core_config.ollama_keep_alive` and
  `core_config.ollama_num_ctx`, so a plugin calling the Q&A model never
  reloads the model the voice turns use. 1.24: `FieldSpec` `min=` and
  `max=` for number settings, checked on every save. 1.25: `sdk.rooms`
  (`rooms()`, `resolve()`, `spoken()`), the core's own room-name rules.
  1.26: a plugin websocket accepts the household key as the
  `domovoi.device-token-b64.<base64url>` subprotocol, so it stays out of
  the address.
- **A select setting refuses a value outside its choices** on save,
  reported under the field's name with the allowed values.
- **Same-origin links on the dashboard no longer get `?device_token=`.**
  A plugin page that loads one of its own device-tier GETs by address on
  the dashboard's own server is opened by the read-only media cookie;
  a link to another Domovoi server still carries the key.
- **Workers follow their on/off switch live,** and an open Play page
  hears when a game plugin is switched off or on. **Cards** adds Euchre,
  Klondike and FreeCell.
- **A busy house retries a plugin install's safety scan** and says so,
  and a purge after a reinstall says the plugin was installed again.

### For developers

- A throwaway test database in memory (`scripts/dev/test-db.sh`), tests
  that empty only the tables they wrote, low priority for test runs, an
  optional one-run-at-a-time slot, `scripts/dev/affected_tests.py` and
  `scripts/dev/leftovers.py` (docs/CONTRIBUTING.md, "Keep your machine
  responsive").

## 2026-11-30 — 1.5.0

Version 1.5.0: the server, the Windows Setup (1.5.0, with the Windows
satellite Setup beside it), the Mac server's installer and, released with
it under its own version, the Android app 1.5.0 (docs/CONTRIBUTING.md,
"Releasing"): a phone chats with the house from away over the house's own
Tor connection, typed chat does house commands, and a room can have
several satellites. It follows 1.4.1 (2026-11-24) and holds every entry
between this heading and "1.4.1", gathered here under one heading by area
(each was written as "1.5.0 (unreleased)"). The plain-language summary is
`docs/release/v1.5.0.md`. The iPhone app has its own version and ships
separately.

### Highlights

- Chat with your house from your phone when you are away, with no cloud.
- Typed chat does real house commands, even with AI off.
- A room can have several satellites, and every speaker plays together.

### In short

What a household notices:

* **Chat from away:** a household member's phone chats with the house
  over mobile data or someone else's Wi-Fi, text and pictures, through a
  Tor connection of the house's own. A new chat is private to the phone or
  browser that started it.
* **Typed chat does house commands** (timers, music, announcements,
  "remember that …"), with AI off too, and a reply that claims a house
  action nobody did is replaced.
* **Voice:** questions sound like questions and take answers in your own
  words; announcements to a room, a person or everyone; a command in a
  loud room is said back; spoken turns go first at the AI models.
* **Music:** a phone at home listens along to a room; Music → **Smart
  matching** checks song names and can undo a batch; internet radio plays
  through the server.
* **Rooms:** several satellites to a room, every speaker playing
  together, satellites that name themselves, and per-satellite
  diagnostics and support sessions for an admin.
* **Photos and videos:** found by words, dates, places and people, on the
  server; faces and photo places are off until an admin turns them on.
* **Play:** games and cards for the household, built in.
* **No internet needed:** an online server makes an offline kit that
  installs Domovoi on Linux, Windows or a Mac, adds rooms, and updates a
  house that is never online.
* **Updates:** Home says when a new signed release is out; the stable
  channel installs signed releases only; a reinstall keeps its rooms.
* **Security:** the round 7 review's fixes, the code scan's fixes, and a
  6-digit friend code for Friend Houses.

**Migrations V073 to V093**, run by the update: rooms with several
satellites, phone admin grants, the 6-digit friend code, voice profiles,
support sessions, photos and videos, voice history, plugin repository
pins, plugin mail, private chats, chat from away, song name changes,
listeners, claim requests and the admin session. Nothing to do.

By hand, after updating:

* **Upgrade each room** (Settings → Household → Rooms → the room's
  **Overview** tab → **Upgrade satellite**): the satellite code changed,
  for several satellites per room, synced speakers, the music ring and
  support sessions. A room on older software keeps working.
* **Update the phone app** (Android 1.5.0) for chat from away, listening
  along, the AI-off notice and admin on the phone. Older apps keep working
  on shared chats.
* **Private chats can't be undone:** after 1.5.0's first start, going back
  to 1.4.x would show every chat to everyone again.
* **Plugins that ask for SDK 1.15 to 1.22** install only on this release:
  update Domovoi first.

### Chat

#### Chat from away

- **What changed.** A household member's phone can chat with the house
  from away (text and pictures), through a Tor onion of the house's own
  (`hs-away`) and the Friend Houses listener container, with no company
  server in between. Migration **V087** adds `away_phones` and
  `away_sends`; the setting is the household setting `away_chat`. New
  routes: `/api/away/*` (API_REFERENCE.md 3.18b) and the core's
  `/v1/away/reconcile`, `/v1/away/state`. The listener image now also
  carries `domovoi/away/` (it is rebuilt by itself).
- **What to know.** "Chat from away" is **on** by default, but nothing
  runs until a phone sets it up at home; when one does, the house runs
  Tor for it even with Friend Houses off. Turn it off in Settings →
  System → Chat from away. The internet answer "never" turns it off.
  SECURITY_PRIVACY.md, "Away chat".

#### Away chat's setup is signed, and every setup is shown to admins

- **What changed.** `POST /api/away/enroll` answers with `signed`: the
  server identity key's signature (context `domovoi-away-enroll-v1`) over
  the phone's two keys as the house stored them, its device id, the onion,
  port, house key, protocol and `issued_at`. `GET /api/away/status` adds
  the same envelope (`domovoi-away-status-v1`) while the phone is enrolled,
  over what the house holds for it now. Both take an optional `challenge`
  (a body field on enroll, `?challenge=` on status) that the signed
  document then carries. The apps refuse an unsigned or wrong answer, and
  a phone whose house holds other keys for it sets away chat up again.
  Every enrolment and key replacement adds a line on System → Chat from
  away ("Away chat was turned on for …", "…set up again"), and each phone
  shows its last setup time (`/api/away/phones`: `log`,
  `last_enrolled_at`). Security review round 7 (R7-TOR-1, R7-AWAY-1); the
  test vector is `domovoi/tests/data/away_enroll_vector.json`.
- **Also from that review.** The away listener counts a handshake only
  after the Noise check says which current phone it is (12 a minute per
  phone, 60 across the house, and a reserve of 16 for phones not seen in
  the last minute), so a lost or removed phone can't lock the others out
  (R7-AWAY-2). A core restart over a still-running Tor restarts it when
  what's on disk differs from what Tor was last given, instead of a
  `docker start` that applied nothing (R7-AWAY-3; the record is
  `~/.domovoi/friend-houses/tor/applied-config.sha256`). The last phone
  leaving rewrites the torrc before deleting its key (R7-AWAY-4). The
  core's `/v1/away/reconcile` and `/v1/away/state` answer 501 before an
  admin exists, and a reconcile that changed nothing no longer reloads Tor
  (R7-AWAY-5).
- **What to know.** A web process that can't read
  `~/.domovoi/server-identity.json` (the core makes it at its first start)
  answers enroll `503 identity_unavailable` and enrols nothing. The first
  core start after this update restarts a running Tor container once (no
  record of what it was given exists yet).

#### Typed chat does house commands, and catches a reply claiming one it didn't do

- **What changed.** With AI on too, a typed chat message on the
  dashboard, the phone or from away that is a house command ("set a timer
  for 5 minutes", "announce dinner is ready", the answer to a question
  the house just asked) goes to the house's router, as the chat mic's
  turn does without speech (`POST /v1/phone/text`), and the house does
  it; the chat model isn't asked. "Remember that …", "forget that" and "what
  do you remember about me?" are done by a memory step before the model,
  for the person the phone or browser belongs to. When the house service
  is down, not set up yet, busy or refuses, the reply is a fixed line
  ("I can't do that from chat yet. …"), never the model's. And when a
  message is left to the chat model and its reply says a house action was
  done or will be ("I've announced it to everyone", "I'll remind you at
  six") with none run, the reply is replaced by "I didn't do that. I can
  only do it if you ask me directly, like “announce dinner is ready” or
  “set a timer for 10 minutes”." Before, the model could say "I'll
  remember that" or "announced" with nothing done.
- **What to know.** A replaced reply streams a `replace` event with the
  new text, and the stored row keeps the model's words in
  `stats.claimed_text` with `stats.claim_replaced: true`. The house's
  reply row has `stats.model_role: "action"` and can't be retried. A
  device linked to nobody is told to say "this is me" before memory
  commands work for it. API_REFERENCE.md has the send route's steps.

#### Typed house commands with AI off

- **What changed.** With AI features off, a typed chat message (dashboard,
  phone, away chat) that is a house command ("announce dinner is ready",
  "set a timer for 5 minutes", the answer to the house's own question) is
  done, as it is by voice. "Remember that …", house facts and "print it"
  work too. Before, every typed message was refused.
- **What to know.** A message only the chat model could answer (a
  question, a joke, a lookup, help, a picture, a document) still answers
  `409` with `X-Domovoi-Refusal: ai-off` (away chat: `ai_off`), and nothing
  of it is kept. Its `detail` is now "AI is off on this house, so I can
  only do house commands, like timers, music and announcements." instead
  of "AI features are turned off for this home (…)". The dashboard's Chat
  stays on the menus with AI off and shows that sentence as a notice at
  the top of every chat, new or old, without the paperclip, a draft's
  Revise box or a lookup card's answers; a refused message gets the
  server's sentence as its reply. A new chat's first reply with AI off
  starts with the same sentence on its own line (stored in the reply, so
  phones and away chat show it too; once a chat). The thread list and a
  chat's messages say `ai_off` and `ai_off_notice` for the apps' notice,
  and so do away chat's `chat.list` and `chat.history`. Once updated to
  the next app version, the phone apps show the notice and keep the
  message box too; an older app may still say "chat is off".

#### Private chats on the home server

- **Your existing server chats are now private to the phone or browser
  that wrote the first message in them. Chats nobody can be matched to are
  visible to admins only. An admin can share any of them again.** Migration
  V086 does this on the first start of 1.5.0, and it can't be undone:
  going back to 1.4.x would show every chat to everyone again.
- **What changed.** A new home-server chat is private to the phone or
  browser that started it. **Share with household** (the chat's header)
  shares it with every phone and browser in the house and can be turned
  off again. Admins can read, share and delete every chat (**All chats in
  the house**), but not write in another device's private chat. On a
  shared screen every chat is shared. A letter taken by voice in a room
  makes a shared chat; photos sent to a phone make a chat private to that
  phone (the person's most recently used one), and only that phone is
  notified.
- **How a device is known.** The server gives each phone and browser a
  device key the first time it registers (a browser keeps it in a cookie
  no page script can read; the apps in their secure storage). Only its
  hash is stored. A browser whose site data was cleared starts again as a
  new device; its old private chats stay, for the admins. A phone that
  said "this is me" before 1.5.0 gets its first device key only by
  presenting the claim key it got then (`X-Domovoi-Claim-Key`), so knowing
  its id is not enough to take its chats or its claim.
- **Older apps (1.4.x)** send no key: they keep working on shared chats
  only, and the chats they start are shared. Their own chats from before
  the upgrade are private now and disappear from them until the app is
  updated; the updated app gets its device key on its next start, with no
  pairing, and has them back.
- **Phone admin grants** are bound to the phone's device key too.
- **"My" actions follow the key.** Whose mix a room follows and whose a
  listen is, clearing a person's listening history, their mix, forgetting
  their face and "this is me" find the phone or browser by its device key.
  The key proves a claim as the claim key does, and the claim key is still
  accepted, so an older app can still clear its person's history; but what
  an older app plays counts as the household's until it is updated.
  Typed-chat memory ("remember that …", "forget that", "what do you
  remember about me?") acts for a device's person only when the device
  proves itself the same way (its device key, or an older app's claim
  key); a device id alone gets the "isn't linked to a person" answer.
- **For API readers:** thread JSON gains `shared`, `mine`, `can_write`,
  `can_share`, `can_delete`, `admin_view` and `owner_name`;
  `GET /api/chat/threads?scope=mine|all`; `POST /api/chat/threads` and
  `PATCH` take `shared`; new refusals `403 not_yours`, `403
  admin_read_only`, `403 admin_required`, `409 device_key_missing`, `409
  shared_screen`; a chat the caller can't see is the same `404` as a
  missing one. `POST /api/devices/register` answers `device_key` (once)
  and `device_key_ok`; send it back as `X-Domovoi-Device-Key`. A message's
  device is the one its key names: a body `device_id` is ignored.
  docs/API_REFERENCE.md §3.18, docs/SECURITY_PRIVACY.md "Private chats".

#### Chat: the live events carry no chat content

- **What changed.** Two live events on `/ws/state` went to every paired
  phone and browser with chat content in them. `chat.changed` carried the
  house's thread count and when a chat was last written; it is now
  `{"changed": "<opaque digest>"}`, which only moves, and each client
  reads its own thread list again, as the dashboard and both apps already
  did. `help_deliveries.changed` carried each delivered chat's title
  ("Photos: …"); its `title` is now "Photos from Domovoi" for a photo
  search sent to a phone and empty otherwise, so a phone's notification
  reads "Help: Photos from Domovoi". The full title is in the chat, and in
  `GET /api/help/deliveries`.
- **For API readers:** don't read `threads` or `latest` from `chat.changed`
  (they are gone), or a title from a `help_deliveries.changed` row.
  `person_id` and `thread_id` stay in the push for the apps that post from
  it.

### Voice

#### Voice first at the AI models, and answers at once when there is room

- **What changed.** Every request to the house's Ollama now queues in
  the core: spoken turns first, then typed chat (dashboard, phone, away),
  then background work (stories, photo and video descriptions, scans,
  titles, long documents, the memory pass, plugins). The dashboard asks
  the core for its slot (`POST /v1/model-slots/hold`) and goes ahead
  without one when the core can't be asked. How many requests Ollama
  answers at once is now decided by the core while it runs (free memory,
  processor cores, the loaded models; checked every 5 minutes) and
  written into Ollama's unit by a new root helper,
  `domovoi-ollama-parallel.path` / `.service`, which restarts Ollama only
  when the number changes and only while nothing is asking it anything.
  Settings → Models → **Answers at once** shows the line and can fix it
  at 1, 2 or 3 (`OLLAMA_PARALLEL`, default `auto`).
- **What to know.** The next update installs the helper on a box whose
  Ollama is Domovoi's own unit (`DOMOVOI_MANAGE_OLLAMA_PARALLEL=0` in
  `/etc/default/domovoi-update` opts out). From the core's first change
  on, the installer and updates keep the unit's number. A house whose
  Ollama is elsewhere (`--ollama-url`, the Mac's) gets the queue only:
  nothing restarts its Ollama.

#### "One moment." only when an answer is really slow

- **What changed.** A spoken question no longer hears "Just a moment, I'm
  waking up my language model." The room now says a line only when about
  3 seconds have passed with no word of the answer yet, once per question:
  "Just a moment, I'm getting ready." when the model wasn't loaded
  (Ollama's `/api/ps`), "One moment." when it was, or when that couldn't
  be told. A model that wasn't listed but answers quickly hears nothing
  first. The setting keeps its name (`OLLAMA_COLD_START_NOTICE`, Settings →
  *Say "one moment" when an answer is slow*) and turns both lines off.
  The other spoken and chat lines say "the AI" instead of "my language
  model": "The AI isn't answering right now — timers, music and the clock
  still work.", "The AI for answering questions isn't installed yet …",
  and the chat's "Domovoi couldn't reach its AI.", "The AI took too long
  to answer." and "The AI couldn't answer this message.".
- **What to know.** Fast-path commands (timers, music, announcements) and
  typed or away chat never get the line. The `response_start` frame of
  the core's line carries `matched_handler: "interim"` (was
  `cold_start`). `sdk.speech.interim` follows the same rules (see the SDK
  1.20 entry below).

#### Questions you can hear are questions

- **What changed.** Every question the house waits on now ends on the
  question, in a clear question form, and by voice an answer cue follows:
  "I'll say a joke in every room. Should I go ahead? Say yes or no." (was
  "Tell everyone a joke? I'll say it in every room."). The speech voice
  has no rising inflection, so the old prompts sounded like statements.
  Typed chat (dashboard, phone, away) gets the same question without the
  cue, and a typed announcement is read back as "Here's the announcement:
  I'm on my way. Should I send it to every room?" (was "Announce “I'm on
  my way” to every room?"). The dashboard chat shows **Yes** and **No**
  buttons under a yes/no question from the house.
- **Answers in your own words.** "Yeah please", "go for it", "sounds
  good", "okay" are a yes; "nah", "no thanks", "never mind", "not now",
  "cancel" a no; "yeah, no" is a no. A yes or no that also asks for
  something does both ("no, what time is it"). Words the house can't read,
  said right after the question, get the question once more ("Sorry, I
  didn't catch that. Should I send it? Say yes or no."), then it's
  dropped. After a scanned page, "one more" or "there's another" scans the
  next and "no, we're done" or "that's the last one" saves the scan.
- **What to know.** "yes", "no", "the first one" still work. "Okay",
  "stop" and "cancel" answer a question only when said alone: "okay, set a
  timer" and "stop the music" are commands. A reply row's `stats` carries `yes_no: true` when the
  house asked a yes/no question. A script that matched the old wording
  ("Want me to …?", "Announce “…” to …?") needs the new one.

#### Every typed announcement is read back; "announce in the office" is the office

- **What changed.** A typed or away-chat announcement is now always read
  back first, "announce …" and "broadcast …" too: "can you announce that
  I'm on my way?" answers "Here's the announcement: I'm on my way. Should
  I send it to every room?", and only a yes announces it. Before, only
  "tell everyone …" and similar were read back; "announce …" went out at
  once. By voice, nothing changes: announced at once.
- **The room said is where it goes.** "announce in office its working",
  "broadcast to the kitchen dinner is ready", "can you announce in the
  office that it's working", "broadcast a message to the kitchen saying
  …" announce in that room only, and the room isn't part of what is said
  ("its working", never "in office its working"). Rooms match as the
  house names them: "office" is the room called "The Office". Typed, the
  read-back names the room ("… Should I send it to the office?"). A room
  the house doesn't have is said so ("I don't know a room called garage,
  so I didn't announce anything."), never every room instead.
  "announce to Sam that …" is "tell Sam that …".
- **"Nice!" before a command.** A word of approval with its own
  punctuation in front of a command ("Nice!", "Great,", "Perfect.",
  "Cool,", "Awesome!") is filler, as "please" and "hey" are: "Nice! can
  you broadcast in the office that its working" is the announcement, not
  a chat with the model.
- **The chat's backstop.** A chat-model reply that pretends a house action
  happened is replaced with "I didn't do that. …" when no house action ran
  that turn. It now also catches claims with no "I" ("Office informed: …",
  "Announcement sent.", "Timer set for 10 minutes", "Broadcasting to the
  house."), and any model reply to a message that asks for a house action
  (starts with announce, broadcast, tell everyone or a room, set a timer,
  remind me, add … to the list, play music, turn the lights on or off,
  send a message). A question about one ("can you announce things?",
  "how do timers work?") keeps the model's answer.
- **What to know.** The replaced reply's `stats` carry `claim_reason`:
  `"claim"` or `"action_request"`, beside `claim_replaced` and
  `claimed_text`. A script that typed "announce …" and expected
  "Broadcasting to the house." now gets the read-back first and needs a
  "yes".

#### "Announce something", a room named, no raw 500 in chat

- **What changed.**
  - "Can you announce something for me?", "I have an announcement",
    "can I announce something?" and "make an announcement for me" ask
    "What should I announce?", by voice, typed and from away, with a
    greeting in front ("Hey!", "Hi,", "Hey Domovoi,") taken as filler.
    "Can you announce things?" is still a question about the ability.
  - A room named in the sentence wins: "In the office, tell Alex dinner
    is ready" and "tell Alex in the office dinner is ready" announce
    "Alex, dinner is ready" in the office, wherever Alex was last heard;
    "in the kitchen, let everyone know …" is the kitchen alone. Typed chat
    reads it back first ("… Should I send it to the office?").
  - Many typed chat messages failed with a raw "500 Internal Server
    Error" on the dashboard: the web process refused an import the
    music groups' fast path makes while the message was planned. The
    import is allowed, a planning or hop failure is a plain "Something
    went wrong. Try again." (the message goes back in the box), and the
    dashboard never shows a raw HTTP error for a send.
  - Recent problems collapses a line said again into one line with a
    count ("×37, last just now"); Copy and the report include it. The
    API adds `count`, `first_at` and `last_at` to each line.
- **What to know.** Nothing to do; no migration.

#### "Tell everyone a joke" asks first

- **What changed.** "Tell everyone a joke", "tell the house a story about
  dragons" and "tell everyone a fun fact" are asked about first, the same
  by voice, typed and from away: "I'll say a joke in every room. Should I
  go ahead? Say yes or no." by voice, and the same without "Say yes or
  no." typed. On a yes the Q&A model makes one (as "tell me a joke" does),
  a story is cut at about 600 characters at a sentence, every wake phrase
  is taken out, and it is said in every room ("Broadcasting to the
  house."). A no, or a yes more than a minute after the question, gets
  "Okay." and nothing is announced. Before, the tool model handled it and could announce the
  words "a joke".
- **What to know.** It needs AI features on: with AI off the house gives
  its AI-off answer for a joke and announces nothing, and a model that
  gives nothing gets "I can't make one up right now.". "Tell everyone at
  home a joke" is a joke for every room, never the message "at home a
  joke".

#### "Let Sam know …" announces where Sam was last heard

- **What changed.** "Let Sam know dinner's ready" and "tell Sam that …"
  announce "Sam, dinner's ready" in the room where Sam last spoke in the
  last 15 minutes, when that room still has a speaker. The reply names
  Sam, never the room, to whoever asks, at home or from away: by voice
  "Announcing to Sam."; typed it is read back first ("Here's the
  announcement: … Should I send it to Sam?"), then "Announcing to Sam."
  on a yes. When that room's satellite is offline: "I can't reach Sam
  right now. Should I announce it to every room?". When Sam hasn't been
  heard lately: "I don't know which room Sam is in. Should I announce it
  to every room?", and a yes broadcasts it.
- **What to know.** A person's announcement isn't kept for "announce
  that" (repeating it would name the room). A phone is never counted
  as the room someone was heard in.

#### "Tell them to …" is said as given

- **What changed.** "Tell them to come down", "tell everyone to wash
  their hands", "tell the house to keep it down, please" announce the
  instruction in every room as it was said ("Come down.", "Keep it down,
  please."), with the speaker in front when the house knows who asked
  ("Alex says: come down."). By voice it is announced at once; typed in a
  chat or from away it is read back first ("Here's the announcement: Come
  down. Should I send it to every room?"). Before, the tool model wrote its own line and could name
  a room the house doesn't have.
- **What to know.** "Tell them a joke", "tell them about …", "tell them
  what …" and "let him / her know …" still go to the model.

#### Music questions stay with the music

- **What changed.** A reply to "Did you mean …?" that names no option is
  never handed to the language model: options are matched by how the
  reply sounds ("by Eminem", "the Sum 41 one", a misheard "biomina"), the
  question is asked once more briefly ("Which one, Sum 41 or Eminem?"), and a second
  miss says "Sorry, I didn't catch that." and brings the music back. That
  happens only on the open mic right after the question: a command with a
  fast path, a question, "shut up", a wake word (also one said over the
  question), the phone's mic and typed chat are turns of their own. A "play" said after other words ("Then wait. Play …", "Play, you
  should be here") is the music's title search. A title nothing plays is
  answered `I couldn't find "<words>" in the library.` (`… in the library
  or online.` when a streaming provider looked too); it used to be "I
  couldn't find anything called <words>."
- **What to know.** Satellites show the thinking ring, not the speaking
  pulse, while a reply has gone quiet mid-answer (a cold model load):
  Upgrade satellite to get it.

#### A command in a loud room is said back, and asked about first

- **What changed.** When a room is too loud for the capture to end (it
  runs to the 30 s cap), a 1.5.0 satellite says where your speech began
  and the server transcribes only the few seconds from there. A command
  at the start that only reads something is answered after "It's loud in
  here. I heard: ...". One that would change the house (music, lists,
  timers, messages, plugins) is asked about first: "It's loud in here.
  Should I ...?", and runs only on a yes within a minute.
- **What to know.** Before 1.5.0 such a command ran at once; it now
  waits for the yes. True background talk is still ignored. An older
  satellite is transcribed whole, as before. New `utterance_end` field
  `first_voiced_frame`; new `Handler.read_only` (plugins: set it on a
  handler whose fast paths only read, or the loud-room question is asked
  first). The XVF3800 DSP boot default (`MIC_DSP_DEFAULT_PRESET`) exists
  but is empty until the noisy-room test decides it; denoising is not on.
  [SATELLITE_HARDWARE.md](SATELLITE_HARDWARE.md#a-command-in-a-loud-room).

#### "Add milk, eggs and bread" asks which list; "tell me, how far …" is answered

- **What changed.** "Add milk, eggs and bread" with no list named asks
  which list and keeps the items: "You have to-do and shopping. Which one
  should I add milk, eggs, and bread to?", and "shopping" (or "the to-do
  list", or "never mind") answers it. "Add milk to my list" keeps the item
  the same way. An "add" that belongs to another feature (a song, the
  queue, a timer, a time, "add it") is left to that feature. Before, such
  a turn could reach the wrong feature and get a reply like "I don't know
  how to add the library."
- **What changed.** When the routing model picks an action a feature
  doesn't have, the turn is answered as a question instead of by that
  feature, so the house never says a broken "I don't know how to …"
  sentence.
- **What changed.** A question that opens with "tell me", "can you tell
  me", "do you know" or "I was wondering" ("Tell me, how far away is
  Saturn from Earth?") is answered like the bare question. Before, the
  answer model sometimes took the opening as a request to do something and
  said it couldn't.

#### Voice help no longer sends the steps to your phone

- **What changed.** Ask "how do I add a room?" out loud and Domovoi says
  the short answer and the page it came from, then "The full answer is in
  the manual." (for a plugin's page: "The full answer is in that plugin's
  help."). It no longer asks "Want me to send the steps to your phone?",
  never asks "Who should I send it to?", and makes no "Help: …" chat. It
  needed three things at once (Domovoi knowing your voice, a phone marked
  as yours, and the app reaching the server), and the manual is a tap
  away. The **?** panel, **ask Domovoi** and help in chat work as before.
- **What to know.** Nothing to do, no migration. "Help: …" chats sent
  before stay in Chat. Photos are unchanged: a voice photo search still
  asks "Do you want them on your phone?" and sends a "Photos: …" chat.
  `GET /api/help/deliveries` and the `help_deliveries` live channel stay,
  for the photos and for the apps that read them; they just get no new
  help rows.

#### Noise cleanup before speech to text, an experiment (off)

- **What changed.** New setting `stt_denoise` (`STT_DENOISE`; Settings →
  Configuration → Speech-to-text, advanced): `off` (the default) or
  `spectral` (a built-in filter). When on, a spoken command's audio is
  cleaned before Whisper hears it; the wake word, voice recognition and
  command recordings keep the raw audio, and any error falls back to it.
- **What to know.** Nothing changes unless you turn it on. On synthetic
  party noise `spectral` was neutral; RNNoise cut off command starts and
  is not offered (a saved `rnnoise` reads as off). The default waits for
  the XVF3800 room test.
  [SATELLITE_HARDWARE.md](SATELLITE_HARDWARE.md#a-command-in-a-loud-room).

### Music, radio and listening along

#### Listen along on a phone

- **What changed.** A paired phone at home can join the music playing in a
  room and play it itself, on its speaker or headphones, as a listener of
  that room's queue: it plays the room's live stream, about one to three
  seconds behind the room. It follows the music when a group's queue moves
  to another room, stops when someone stops the music or the queue runs
  out, and leaving changes nothing in any room. A listener is never one of
  a group's rooms. The dashboard's now-playing card says "Sam's phone is
  listening along". New household-tier routes (API_REFERENCE.md):
  `POST /api/music/listen/join`, `/leave` and `/heartbeat`, proxied to
  `/v1/admin/music/listen/…` on the core; refusals carry
  `detail: {code, message}`. `GET /api/music/now-playing` and the group
  list gain `listeners: [{device_id, name}]` (named only to the household,
  like `added_by`). Migration **V089** adds `music_listeners`.
- **What to know.** Home network only in 1.5.0 (not from away chat), and a
  guest phone can't listen along. The phone apps that offer it ship
  separately.

#### Listen along: the phone's own name and the house's own stream

- **What changed.** A phone listening along is named for its person when
  it is linked to one ("This is me"): "Sam's phone", or "Sam's browser"
  for a browser; else the device's own name, else "A phone". The
  listen-along `stream_url` is always on the address the phone dialed,
  whatever `MPD_HTTP_BASE` says: the apps now play only a stream on the
  host of the house they paired with and refuse any other. A failed add to
  a queue on the dashboard says the house's sentence alone, with no
  "Couldn't add X:" in front; a technical-looking one (an "error:", MPD,
  an exception name) reads "The house couldn't play it there. Try again.",
  as in both phone apps, and none at all "Couldn't add X. Try again.".
- **What to know.** `MPD_HTTP_BASE` (a host name too) still decides what a
  room's satellite is given; it no longer changes what a phone is given.

#### Music → Smart matching: check song names from the dashboard

- **What changed.** The Music page has a **Smart matching** tab while
  song recognition (`library_enricher_enabled`) is on, hidden while it is
  off. Everyone sees a status line: songs matched, needing review,
  disagreed and not recognized, and when it last matched a song. A
  signed-in admin on a set-up Domovoi also gets **Check song names**,
  which runs the re-match's dry run and lists every song whose names
  don't match its file (its names now, what the file says, what fixing it
  does; every row ticked except **bad encoding** ones, which can't be
  applied; a filter box for long lists). **Apply selected** sends the dry
  run's `batch_id` with the ticked `track_ids`, **Apply all** the
  `batch_id` alone. Below it: **Needs review** (the same list as Tools,
  plus **Edit names**), **Recent name changes** with **Undo** per batch,
  and a link to the setting. Before, the re-match was reachable only
  with curl.
- **What to know.** One new open read, `GET /api/music/library/matching`
  (counts and the switch only, no names, like `/library/stats`): nothing
  else told the dashboard whether song recognition is on or what it has
  done. The actions call the existing security-tier routes
  (`/api/music/library/enrich/rematch`, its `/status`,
  `/api/music/library/tag-changes` and its `/undo`) with the tab's admin
  sign-in and follow a `202` through the status route; a `409` "the
  library changed" is said as a sentence with **Check again**. **Edit
  names** saves like the track drawer's edit (`PATCH
  /api/music/library/{id}`), then marks the review decided (its skip
  route).

#### Song recognition checks the title; name changes can be undone

- **What changed.** A fingerprint answer was used whenever its artist
  agreed with the track's, whatever its title, so a sweep could rename a
  song to another one by the same artist ("Mo'murda" became "Ghetto
  Cowboy", a file 20 s longer in the same folder). Now, when a track has a
  real title (its tag title, or else its file name without the video id
  and upload words such as "(Official Video)", "(Lyrics)", "- Remastered
  2009" and an "Artist - " in front), the answer's title must be that
  title too, compared without case, Unicode hyphens and quotes, "feat."
  credits, "&"/"and" and version suffixes. Every recording the
  fingerprint names is tried, so the right one is used when it is listed;
  otherwise the track is marked `disagreed` and waits in "Needs review". A
  file with no artist tag is held to its file name ("Track 3"-style names
  still aren't). Migration **V088** adds `library_tag_changes`: every name
  a sweep, the repair or the re-match changes is kept with what it was,
  and a whole batch can be undone. Tag text that can't be decoded is no
  longer stored as it is: it is decoded properly where possible (UTF-8 or
  Windows-1252 bytes in a Latin-1 tag, a file name that isn't UTF-8),
  otherwise the character becomes U+FFFD. New routes, on the security
  tier (admin Bearer, nothing before setup):
  `/v1/admin/library/enrich/rematch` (and its `/status`),
  `/v1/admin/library/tag-changes/undo` and `/v1/admin/library/tag-changes`,
  with their `/api/music/library/...` proxies (API_REFERENCE.md, §2.8 and
  §3.5). **The repair is retired:** `POST /api/music/library/enrich/repair`
  without a body now answers `410` and points at the re-match, because
  under the stricter check it would rewrite that whole list at once,
  unasked. Its `requeue_disagreed` window still works.
- **What to do.** A library an earlier sweep renamed this way is fixed by
  the re-match, in two steps, with the admin Bearer. First the dry run,
  which changes nothing: `POST /api/music/library/enrich/rematch` with no
  body. It lists each wrong track, what it holds and what the file says,
  and the action it would take: "restore file names, then re-match", or
  "restore only, needs review"; tracks whose names hold undecodable text
  are listed as "bad encoding" and never changed. Then, to apply exactly
  that list: the same call with `{"apply": true, "batch_id": "<the dry
  run's batch_id>"}`, adding `"track_ids": [...]` to apply only the rows
  you agree with (`409` if the library changed since: run the dry run
  again). A dry run can take minutes: an answer of `202` means it is
  still running, and `GET /api/music/library/enrich/rematch/status` gives
  it once done. Sending the same apply twice changes nothing.
  `POST /api/music/library/tag-changes/undo` with the apply's `batch_id`
  puts the old names back; undoing a sweep's matches marks those tracks
  for "Needs review" rather than queueing them to be matched again.
  Tracks edited by hand are never touched.

#### Cover art no longer drops tag frames from MP3 files; a check for files it did

- **What was wrong (since 1.3.0).** Writing a Cover Art Archive cover into
  an MP3 rebuilt the file's ID3 tag from the frames the writer had read.
  Its read stopped without an error at the first frame id it didn't know
  (an old three-letter id padded with a NUL or a space inside a v2.3 tag,
  such as `TCP`, `TS2` or `COM `, which older iTunes versions and other
  taggers wrote, or a damaged frame), and on an ID3v2.4 tag it could read
  the frame sizes the wrong way and take one frame for several. Frames
  after that point (title, artist, album, lyrics, ReplayGain, chapters,
  anything) were gone from the file. The check after the write compared
  only the length, the audio and the new cover, and Undo put back only the
  pictures. Domovoi's library usually still shows the names it read before
  the write, but a rescan of a changed file can have replaced them with
  names from the file name; other players reading the file see what is
  left in it.
- **Which files could be affected.** MP3 files with an ID3v2.3 or v2.4
  tag that Domovoi wrote a cover into, with "Cover art from the Cover Art
  Archive" on (the default when the internet answer is Yes or Sometimes),
  on 1.3.0 up to this version. With "replace existing art", the default,
  every identified MP3 was written once. FLAC, M4A, Ogg and other files
  were not affected.
- **How to check.** Signed in as admin, Music → Tools → Cover art →
  **Check files** runs a read-only check on the server (one at a time,
  with progress) and lists the files Domovoi wrote into whose tag now
  lacks a title, artist or album the library still has, or a year or
  genre the library once read from that file's tag, with counts per
  folder and the names the library has. It changes nothing. On the
  server: `python -m domovoi.cover_art_check` (`--json` for everything).
  Lost lyrics, ReplayGain, chapters, comments or track numbers from a
  write before this version can't be detected: Domovoi never kept them,
  so only a backup shows whether a file had them. Domovoi's old snapshots
  hold only the pictures it replaced, so it can't put those frames back.
- **Lost, or never there.** The library keeps no record of where a title,
  artist or album came from (the tag, the file name or song recognition),
  so the list is split by what Domovoi can prove: **Lost from the tag**,
  **Never in the tag** (the file had no ID3v2 tag before Domovoi's write,
  or the kept original tag lacked the name) and **Can't tell** (among
  others: a name also in the file name or the file's ID3v1 tag, or one
  song recognition or MusicBrainz may have set), each with a count
  and grouped by folder (folders open on demand). One line says which
  snapshots exist instead of a line per file.
- **Put names back (a one-off repair).** Tick files in the list (**Select
  all**, a folder's box, or single rows) and press **Put names back**: one
  confirmation lists every name per file, with counts per folder, per
  group and in total, and says plainly when some names were never (or
  maybe never) in the file's tag. The run writes exactly what was
  confirmed: if the list changed in between, it asks you to review it
  again. It runs on the server as one paced job
  with progress, appending only the missing title, artist and album
  (nothing in a tag is replaced; a tag that doesn't read cleanly is
  skipped; every write is verified and rolled back on any difference).
  **Undo** per file and **Undo all from this run**. This is a repair from
  the check only; Domovoi still keeps names in its database and has no
  setting that writes tags. New routes: `POST
  /api/music/library-tools/cover-art/names/preview`, `POST` / `GET
  .../cover-art/names`, `POST .../cover-art/names/{track_id}/undo`, `POST
  .../cover-art/names/undo-run` (admin).
- **What is guaranteed now.** A file is written only when every byte of
  its tag reads one way only: four-character frame ids, every frame inside
  the tag, nothing but zero bytes after the last one, a tag size with no
  high bit, and for ID3v2.4 one reading of the frame sizes (syncsafe; or
  plain integers only when a size byte proves syncsafe wrong; a tag both
  readings walk differently is skipped). Anything else is skipped and the
  file left byte for byte as it was. A written tag holds every frame of
  the original but the replaced front covers, each with its id, flags and
  bytes unchanged and in order, and is read back that way before it
  replaces the file and again after (on a difference the original tag is
  put back). Domovoi lays out its own tag so that it, too, reads one way
  only. Each written file's whole original tag is kept beside its
  snapshot (`~/.domovoi/cover_art/originals/<snapshot>.tag`); Undo puts it
  back when nobody changed the tag since, and the check lists any frame of
  that kept tag the file no longer has.
- **Also changed.** A file that makes the write raise is recorded as not
  written and tried again after 7 days instead of holding up the queue
  and fetching its cover every 20 seconds. A fetched cover is decoded
  before it is embedded (a JPEG or PNG, 100 to 4000 pixels a side, at
  most 2 MiB, was 8 MiB); a larger 1200-pixel copy falls back to the
  500-pixel one. A copy left beside a music file by an interrupted write
  is removed by the next write in that folder after a day. The library's
  tag reader now steps over an old padded id (`TCP\0`, `COM `) instead of
  stopping there, so such files' names (and, in an ID3v2.4 tag, the
  frames a plain-size reading would have swallowed) are read in full on
  the next rescan. New routes: `POST` / `GET
  /api/music/library-tools/cover-art/check` (admin; start the check, see
  its progress and result).

#### Rooms play internet radio through the core

- **What changed.** A room's music player no longer fetches an internet
  radio station itself. The radio plugin (1.5.2) hands it a one-use URL on
  the core, and the core fetches the station, every redirect checked, and
  passes the audio on. Before, the player made its own request to the
  station and followed its own redirects, unchecked. FM is unchanged.
- **What to know.** The player reaches the core on port 6370 from its
  container: on Linux, in the Windows installer's WSL distro and in the
  Mac VM it dials its Docker network's gateway, so a host firewall must
  let the Docker bridge reach port 6370. A station a room was playing is
  not resumed after its player restarts (the relay URL is spent): play it
  again. The radio
  plugin now needs SDK 1.16 (new: `playback.player_route`).
  SECURITY_PRIVACY.md, "Radio streams".

### Photos and videos

#### Photos and videos

Domovoi now works out what is in the photos in Pictures and the videos in
Videos, on the server, so you can find them by words, times, places and
people. The user guide is [PHOTOS_AND_VIDEOS.md](PHOTOS_AND_VIDEOS.md).

- **The catalogue and the runner.** The core keeps a catalogue of the
  image and video files in the household's libraries (migration V078):
  photos and videos in Pictures, plugins' media folders and plugged-in
  removable drives, and the videos in Videos, Music, Audiobooks, Podcasts
  and Documents, walked by `stat()` once an hour, and one background runner for everything it works
  out about them, which also runs the videos attached in chat (first, as
  before; the `chat_video` worker is now `media_understanding`). The runner
  works at night (the household's quiet hours) and, by day, only on new
  files, after 10 quiet minutes; it gives way to every voice turn, waits
  for memory before using the vision model, reads at most 20 MB/s, and caps
  the time it spends on one video. Settings → Chat & AI → Photos and videos
  shows the progress, the switches, Pause, Run now, Rescan, the per-video
  frame cap (Automatic or manual) and excluded folders: any library or a
  folder in one, which deletes what was worked out there, faces and places
  included, after a confirm (`POST /api/media-understanding/excluded` needs
  `confirm_delete: true` then, else `409` with the file count). While a
  backlog is left, Home shows "Understanding your photos: N of M", linking
  to that card. A house that
  upgrades starts with "Understand photos and videos" **off** until an
  admin turns it on; a new install starts with it on. Faces and photo
  locations are off for everyone. Nothing is written into the media files.
- **Photos.** For each photo: the date it was taken (from its EXIF data,
  else the file's time), one sentence of what it might show and up to 12
  tags (one call to the household's existing vision model, `qwen3-vl:2b` on
  a CPU server or the larger one a GPU house picked in Settings → Models),
  and, only when that model says the photo has writing in it, the exact
  text, read by Tesseract (the package the scan reader already installed;
  nothing new to install). `GET /api/media/search` (paired devices) finds
  photos and videos by those words, their file and folder names, and a time
  said plainly ("dog at the beach last summer", "Christmas 2021", "2023").
  Descriptions come from a small model, are shown as "Might show: ...", and
  are sometimes wrong. With the household's AI features off there are no
  descriptions: Tesseract then reads every photo and keeps only a confident
  reading; turning AI on later, or changing the vision model, queues the
  descriptions again for the next nights.
- **Videos.** The runner finds the scene changes, transcribes what is said
  (the first two hours of a video), has the vision model describe keyframes
  picked at scene changes (how many depends on the server's measured speed,
  the video's length and its scenes: up to 120 on a CPU-only server), and
  writes a short summary and a suggested title. With a big backlog (25 or
  more videos waiting) each video first gets a quick pass with about a
  quarter of the frames, and a later pass adds the rest. A search can tell
  the moment in the video that matched. Transcripts run even with AI
  features off (captions and summaries don't). A video ffmpeg can't read is
  skipped and marked with a code (`video-unreadable`, `video-no-picture`,
  `video-too-big` past 8K). On a CPU-only server a long video's first look
  takes minutes and its full pass tens of minutes, all in the night window,
  pausing for every voice turn.
- **Faces and people.** With **Recognize faces** on (off by default, admin
  only), the server finds faces in photos and in video keyframes (one row
  per appearance: first to last sighting, `media_faces.end_s`, and
  `appearances` on a person's items), and groups the same person's faces as they arrive and
  again each night. Groups are named with the same people voice ID knows.
  New routes under `/api/faces` (API_REFERENCE §3.5c1c): the household
  views, names, confirms, says "not this person" and hides; merging or
  splitting a named person's faces is admin; guests and shared screens get
  nothing. "Forget my face" (admin, or the person's own claimed phone)
  deletes their faces and keeps them from being learned again. Turning
  faces off deletes every face, group and embedding, but keeps the forget
  list (owner decision, 2026-11-22), so forgetting stays permanent:
  deleting it too would let a forgotten person be learned again from the
  same photos once faces were turned back on. Both confirms say so.
  Turning faces on makes the server download two models once, about 39 MB,
  from GitHub (OpenCV Zoo's YuNet, MIT, and SFace, Apache-2.0; pinned by
  SHA-256; never under internet access "No"); then every photo and video
  already analysed is queued again for faces only, at night. SFace's model
  card doesn't name its training data (docs/LICENSES.md). There is no
  export of face data; database backups include it.
- **Photo locations.** With **Use photo locations** on (off by default,
  admin only), the server keeps each photo's EXIF GPS position and names
  the town it was taken in, on the server, from GeoNames' list of towns
  over 1,000 people. Search finds photos by the place ("photos from
  Portland") and "at home" finds the ones taken near the Home location
  (Settings → Household), meaning within 10 km, which is a town, not your
  address. Search answers carry `place` and `near_home`, never a
  coordinate; a shared screen gets neither. Turning it on downloads the
  town list once, about 11 MB, from the Internet Archive's copy of
  GeoNames' files (CC BY 4.0; pinned by SHA-256; never under internet
  access "No", where places stay unnamed), then reads again where the
  photos already looked at were taken (the first 256 KB of each, at night).
  No position is ever sent anywhere. Turning it off deletes every stored
  position and place name (it asks first). Videos keep no location.
- **The Photos and Faces pages.** The Media group has two new pages.
  **Photos** (`#photos`) shows every photo and video catalogued, newest
  first, loading as you scroll, with a search box; a photo opens its
  details (what it might show, its tags, the text found in it, its date),
  a video opens the player at the moment the search matched. **Faces**
  (`#faces`) lists the people named in the photos, unnamed groups to name
  (the small ones behind "show more"), and each person's photos and videos
  with **yes, <name>** / **not this person** on the faces Domovoi
  suggested, and **Forget my face**. Merge, split, moving a named person's
  faces and showing a hidden group again are for an admin only.
  `GET /api/media/search` and `GET /api/faces/people/{id}/items` also take
  `cursor` and answer `has_more` / `next_cursor` (API_REFERENCE). Faces is
  on the menu only while **Recognize faces** is on, and never for a guest
  or on a shared screen. With understanding off, or nothing looked at yet,
  Photos says so and links to Settings → Chat & AI → Photos and videos.
  `photos` and `faces` are now core routes: a plugin page on either route
  is refused at install, enable and boot, like the other core pages.
- **Asking by voice and in chat.** "Show me photos of the beach from last
  summer", "find the video where we sang happy birthday", "do we have any
  pictures from Christmas" work by voice (new core handler `media_search`,
  band 305, offline) and in a home-server chat. The answer says how many
  were found and that they're on the Photos page; by voice, to someone it
  recognizes with a phone marked as theirs, it then offers "Want them on
  your phone?" and a yes sends a "Photos: …" chat with the result cards to
  their phones through the help desk's send-to-your-phone path (same
  notification and limits; never for a guest). The search words never reach
  a log: the access log blanks `q` on `/api/media/search` at every level,
  DEBUG included. A chat reply also carries
  result cards (`stats.media` / the message's `media`: thumbnail, "might
  show", date, a video's moment). In a chat that mentions photos or videos,
  the model may ask for the search itself (`FIND_MEDIA: ...`); the app runs
  it. With understanding off the answer is "Photo understanding is off; an
  admin can turn it on in Settings.", and before anything has been looked
  at, "I haven't looked through your photos yet." A name finds that
  person's photos only with faces on, and only for a voice Domovoi
  recognizes, a phone's chat mic or a chat that isn't on a shared screen; a
  guest voice or a shared screen gets no person-based results. Captions,
  tags and text from pictures reach a later chat turn's model only inside a
  fenced block it is told never to obey, and such a turn is not offered
  lookups.
- **Results as cards, and on a room's screen.** The dashboard's chat draws
  a reply's results as cards: a thumbnail, "Might show: ...", the date and,
  on a video, a time badge for its best moment. A photo opens the picture;
  a video opens the player at that moment. Asked by voice in a room with a
  screen (a phone or tablet in room mode, or a video satellite's kiosk),
  the results show there for 90 seconds: the `room_display` frame has a new
  `media` part (null otherwise), with thumbnails on the new open route
  `GET /v1/room-media/{token}` (a random token, 10 minutes), and the kiosk
  reads `GET /api/satellites/{room}/media` on the `satellites.media` push.
  A room without a screen gets nothing new. A guest's voice never puts
  photos filtered by a person's face on a screen. The results go with the
  next frame sent for another reason (music, a timer), newer results, or
  after 90 seconds. Clients from before this ignore `media`; the Android and
  iPhone room modes and chats draw it in their own release. Captions are a
  picture model's words and every screen draws them as text.

#### Photos and videos on first use

- **What changed.** Media ▸ Photos lists every photo and video the house
  has found straight away, newest first, before any has been looked at;
  a tile not looked at yet says so, and a line on top says how many are
  done. Settings → Chat & AI → Photos and videos says how many are waiting
  and when they are done ("Up to date" only when nothing is left), says
  "Starting soon" after **Run now** until the work begins, and lists the
  folders it looks in. Media ▸ Videos has an **Info** button on each tile
  and in the player.
- **What to know.** Nothing to do; no migration. `/api/media/search`
  items carry `state`, and `GET /api/media/items/details?library_id=&path=`
  answers a file's details by its path.

#### Posters and thumbnails without a disk storm

- **What changed.** Opening Videos or Photos for the first time no longer
  hits the disk all at once (on a house whose media folders are a Windows
  drive reached from WSL, that froze the PC). Posters and thumbnails are
  made one at a time in the background, newest request first, with a rest
  and a read budget between files, and paused while a voice turn is
  answered. The page shows a plain placeholder and each tile fills in as
  its picture is saved. Video posters take one ffmpeg run instead of up to
  three. The Videos walk reads one library at a time, is kept on disk
  across restarts, and an open page checks its folders every 20 s instead
  of every 1.5 s.
- **What to know.** Posters that failed only because they timed out are
  tried again once after the upgrade (the old failure marks are cleared
  one time). `GET /api/videos/poster` and `GET /api/images/thumb` answer
  `204` with `Cache-Control: no-store` for a picture not made yet, and the
  state socket's `media_thumbs.ready` names it when it is; a client that
  doesn't listen gets it on a later view. A list row's new `v` field is the
  poster's cache key: put it in the poster URL (`&v=`) and the saved
  poster is cached for good (the key changes with the file).
  Posters and thumbnails are now saved under the file's canonical path,
  never the way a request spelled it. Where the disk ignores case (a
  Windows drive reached from WSL, a Mac volume, Windows itself) that path
  is lower-cased (and Unicode-normalised), so a picture whose path has
  capital letters is made once more, in the background like any other,
  and its old copy is left in the cache folder (`~/.domovoi/video_posters`,
  `~/.domovoi/image_thumbs`). Nothing to do; the old copies can be
  deleted by hand.

### Rooms and satellites

#### A room can have several satellites

- **What changed.** A room is a place; a satellite is a device in it, and
  a room can now hold several (a Pi on the counter, a phone on the shelf).
  Satellite ids and pairings are unchanged (migration V073: every existing
  satellite keeps its id, and its room is the one it was). In a room with
  several satellites, one wake word starts **one** turn: the first
  satellite to hear it chimes and records, the others stay quiet and send
  up to two seconds of the command, and the microphone that heard you best
  is transcribed once. Music, answers, timers, alarms, announcements and
  plugins' speech play from every speaker in the room in sync, and rooms
  that share a queue or a group play in sync with each other. The room's
  drawer (Settings → Rooms) lists its satellites, moves one to another
  room, approves a new one into a room, and has **Tune the speakers**.
- **What to know.** Nothing changes for a room with one satellite except
  that its music starts about half a second after it's asked for. A
  satellite or phone app from before 1.5.0 can't claim a wake word or
  play in sync: a duplicate recording from it is dropped, and it plays the
  room's sound only when it is the room's only satellite, and the drawer
  says **Update the app on this phone.** under it. Speaker tuning plays a
  short audible chirp; it runs on its own once when a satellite joins or
  moves into a room, only while the room is idle and never in quiet hours
  (it waits for them to end), and **Settings → Rooms → Tune speakers on
  their own** turns that off. The phone apps say "the Kitchen", never
  "satellite": the Android and iPhone apps' room mode is **Use this phone
  in a room**, its screen says **This phone is in the Kitchen**, a code from
  **Add a satellite to the Kitchen** says **This phone will join the
  Kitchen** (and asks for that room on the approval card), and a phone
  moved to another room on the dashboard follows it without reconnecting.
- **Also in rooms.** **Add a satellite to the Kitchen** in a room's drawer
  makes the setup code for one more satellite there ("Kitchen 2"), and
  its approval card has the Kitchen pre-selected, older phone apps
  included. **Rooms that can hear this one** links rooms whose satellites
  hear the same wake word into one turn; the Rooms page suggests a link
  after a few such wakes, and **Keep them separate** is remembered. Turns
  say which satellite heard best ("Answered in the Kitchen. Heard best by
  Kitchen phone.").
  Steps and troubleshooting:
  [SPARE_DEVICE_SATELLITES.md](SPARE_DEVICE_SATELLITES.md#rooms-and-their-satellites),
  [TROUBLESHOOTING.md](TROUBLESHOOTING.md#rooms-with-several-satellites),
  [ROOM_AUDIO_PROTOCOL.md](ROOM_AUDIO_PROTOCOL.md).

#### Several satellites in one room, managed from Settings → Rooms

- **What changed.** Settings → Rooms shows each room as one card (with
  "2 satellites" when it has several); clicking it opens the room's
  satellites. Open a room to rename a satellite, move it to another
  room or a new one, or rename, add or delete a room. Approving a new
  satellite asks "Which room is it in?" (the room it asked for is
  pre-selected). Rooms that share a name are offered for a merge.
- **What to know.** These controls are for a signed-in admin; everyone
  else sees the rooms. Nothing merges on its own: the merge happens only
  when an admin presses **Merge into one** and confirms. Moving a
  satellite keeps its history with the old room, forgets the voices it
  learned there (enrolled voices stay) and clears its speaker tuning. A
  room can be deleted only when it is empty. The phone apps have no
  admin screens and say "the Kitchen", never "satellite".
  [SPARE_DEVICE_SATELLITES.md](SPARE_DEVICE_SATELLITES.md#rooms-and-their-satellites).

#### Satellites live inside their room

- **What changed.** A room's satellites are its **Satellites** tab now:
  the room drawer (Settings → Household → Rooms, a room) lists each one
  with its icon, name, health and version, and opening one shows its own
  controls in the tab (Restart satellite, Upgrade satellite, Reset
  pairing, Retire, volume, wake words, its Health, microphone, light ring
  and other settings, logs, diagnostics). **Upgrade all** upgrades every
  satellite of the room that needs it, one at a time. The separate
  satellite drawer is gone; everything that opened it opens the room on
  that satellite. Room cards (Home and Settings → Rooms) show one small
  icon per satellite, coloured by its health with a shape mark and its
  health in words, and a thin accent for the room: yellow when a
  satellite needs something, red when nothing in the room can hear.
- **What to know.** `GET /api/rooms` adds `kind`, `version`,
  `last_seen_at` and `health` to each satellite and `health` to each room
  (docs/API_REFERENCE.md, "Room and satellite health"); nothing was
  removed. The buttons are named **Restart satellite**, **Upgrade
  satellite** and **Retire satellite** (they were "… room"). The room
  drawer's address is `#settings/rooms/room/<room>` (on a satellite:
  `…/sat/<satellite>`); the help desk's room problems link there.

#### Every speaker in a room plays together

- **What changed.** In a room with several satellites, music, radio,
  podcasts, answers, timers, alarms, announcements and plugins' speech
  play from every speaker at the same moment, and pause, skip, stop and
  volume land on all of them together. A satellite on 1.5.0 plays the
  room's music through the core's synced player (`/v1/room-audio`) even
  when it is the room's only device; answers in a one-satellite room
  still come straight down its own connection.
- **What to know.** Music starts about half a second after it is asked
  for (it used to buffer for a few seconds). The wake word during an
  answer stops it on every speaker; the music plays on. An older
  satellite or phone app that can't play in sync plays the room's sound
  only when it is the room's only device. Satellites still install
  `mpg123`: it plays the greetings and the offline clip, and music from a
  core older than 1.5.0. Rooms sharing a queue, or grouped, play in
  sync with each other too: the core decodes the host's music once and
  every following room plays the same sample at the same moment; a room
  joining mid-song comes in where the song is, and an answer or a wake
  word in one room ducks only that room. A grouped room whose devices
  can't play in sync keeps its own stream player, as before (not in step
  with the others).
  [SPARE_DEVICE_SATELLITES.md](SPARE_DEVICE_SATELLITES.md#a-room-with-several-speakers).

#### The satellite ring shows music after a reconnect; a playing group survives a restart

- **What changed.** A room that kept playing music while the core
  restarted, or while its satellite lost its connection, showed an idle
  ring (dark on an XVF3800) after it reconnected. Now the satellite puts
  the music ring back whenever the ring is handed back, matched to what
  its player is doing. A group (a shared queue) that had played for more
  than two hours was ended by a core restart while its rooms kept playing
  the host's stream, so the dashboard and the rooms' buttons took them
  for rooms playing alone; the core now marks a playing group alive every
  five minutes, so a restart keeps it.
- **What to know.** The ring fix is in the satellite code: press
  **Upgrade satellite** on each room. The group fix is the core's alone.

#### Rooms: satellites name themselves; press Upgrade satellite

- **What to do.** Press **Upgrade satellite** on every Raspberry Pi and
  spare-computer satellite (the room drawer's Overview tab) once the server
  runs 1.5.0. Until then a Pi or spare computer learns only when it
  connects whether its room takes one turn per wake word (a satellite
  added to its room later goes unnoticed until it reconnects), and moving
  it to another room closes its connection (it comes back in the new room
  a few seconds later) instead of carrying on.
- **What changed.** A satellite now names itself in its hello
  (`satellite_id`, the id in its address), as the phone apps do since
  1.5.0, so a move reaches it without a reconnect. The room it was asked
  to join (an enrolment's `in=`, `[satellite] requested_room`) is sent only
  until it is first accepted, then cleared from its `config.toml`. If the
  server ever reads another device's name in its hello, the satellite says
  so in plain words ("the Domovoi server did not recognise this device")
  and changes nothing.
- **"Add a satellite to the …" works for every room.** A room named by the
  Wi-Fi setup portal (`living-room`, `2nd-bedroom`) was refused by the
  dashboard's add-a-satellite code (422) and by a Pi or PC reading the code.
  One rule now checks a room id everywhere (`domovoi/room_ids.py`
  `is_room_id`).
- **For API readers:** `ready.room.name` (and the `room` frame's) is `null`
  when the server could not read the room's row; it used to be the room's
  id. Clients keep the name they last had for that room, or say "this
  room". docs/uml/satellite-protocol.md, "Rooms and satellites".

#### Diagnostics for a satellite, in its room drawer

- **What changed.** A room's drawer has a **Diagnostics** tab: **Run all**
  shows, from the device itself, its recent log lines, its network (Wi-Fi
  signal, address, gateway, DNS and latency to the server; the network's
  name only as a short hash), disk, memory, load, CPU temperature and
  uptime, its audio devices, its versions, its service restarts and last
  exit, and on an XVF3800 its active mic DSP preset with the five values
  the chip holds. Each result has a time, can be run again on its own, and
  **Copy** puts them all on the clipboard. New: `POST
  /v1/admin/satellite/{room}/diagnostics` and `.../diagnostics/{probe}`
  (admin), and their `/api/satellites/...` twins.
- **What to know.** Read-only, from a fixed list of named probes: no
  command can be typed or sent, and the device refuses a name it doesn't
  know. Tokens, keys and passwords are taken out on the device and again
  on the server. Admin only, and rate-limited per satellite. The tab shows
  only for a connected satellite on code that declares it (a new
  `diagnostics` hello key), so press **Upgrade satellite** on older ones;
  phones in room mode don't offer it. SECURITY_PRIVACY.md,
  "Satellite diagnostics".
- **Security review fixes (2026-11-23).** A satellite's answer can no
  longer stall the server: the cleaning rules are bounded, answers are cut
  to size before they run, and the cleaning runs off the event loop with a
  deadline. The Wi-Fi network's name is also taken out of the recent-logs
  probe and hashed with a key of the house's; multi-word secrets are
  blanked to the end of the line; and the satellite limits probe requests
  itself.

#### Rooms: diagnostics and support sessions per satellite

- **A room with several satellites is checked one device at a time.** The
  room drawer's Diagnostics tab shows a device picker when the room has
  more than one device; every check goes to the chosen satellite, and the
  Settings tab's support switch and support session follow the same
  choice. A single-device room, and a dashboard talking to an older
  server, show no picker and address the room's speaker as before.
- **For API readers:** the open snapshot's `satellite_diagnostics` now
  lists satellite ids (a device from before 1.5.0 has its room's id, so a
  single-device room reads as before) and adds `active_satellites`, every
  connected satellite by id. `GET /api/satellites` adds `devices`, the
  room's satellites with each one's own diagnostics and support-session
  facts; `diagnostics` is true when any of them offers checks. The core's
  diagnostics routes take a satellite id, or a room id for its speaker.

#### Support sessions: an admin's shell on one satellite

- **What changed.** For the rare fault the Diagnostics tab can't explain,
  an admin can open a shell on one satellite from its drawer's Settings tab
  (**Open support session**), as the satellite's own service account,
  not root. It is off for every satellite until an admin turns on
  **Allow support sessions** for that one. New: the `support_shell` hello
  key and the `support_*` frames (docs/uml/satellite-protocol.md), the
  routes under `/v1/admin/satellites/{id}/support/*` and
  `/v1/admin/support-sessions` with their `/api/...` twins, the state
  socket's `support_sessions` channel, and migration V077.
- **What to know.** Opening one needs a password sign-in in the last five
  minutes AND the password typed again; a phone's day grant never opens
  one. A session lasts at most 30 minutes, closes after 10 without typing,
  and ends with any disconnect or restart; the satellite then restarts its
  service. The room hears one line when it starts and ends, its light
  breathes magenta, and every dashboard shows a banner with **End** that
  anyone in the house can press; saying "end support session" in the room
  works too. Everything is recorded (Settings → System → Support
  sessions), with passwords typed at a hidden prompt and known secrets
  blanked where Domovoi can tell; transcripts are kept 30 days. Only a
  Raspberry Pi on a card prepared by Domovoi whose account can't use sudo
  offers it, so press **Upgrade satellite** first; spare computers and
  phones don't. The light's colour and pace still want a check on real
  hardware. SECURITY_PRIVACY.md, "Support sessions".
- **Security review fixes (2026-11-23).** Every frame that arms, opens or
  types into a shell is now signed by the server's identity key for that
  satellite and that connection, and the satellite refuses anything else
  (an unsigned, replayed, stale or other-satellite frame); the satellite
  keeps its own copy of the switch, set only by a signed frame; and while
  it offers sessions its light can't be turned off from the network. A
  device offers sessions only with the root-owned server pin and no known
  way from its account to root, so **cards prepared before 1.5.0 don't
  offer them** (their provisioning unit and their `xvf_host` sudoers line
  are such ways; the card-side fix isn't built yet). The transcript can't
  be stopped by a printed key marker or by turning echo off, and what it
  blanks still counts toward its 8 MB. The shell's user can no longer hold
  the end off: typed input can't freeze the satellite, a systemd watchdog
  restarts a frozen or stopped client with everything in its unit, and a
  failed restart exits so systemd clears it. Also: the terminal socket
  needs the opener's own sign-in as well as the ticket, a terminal's
  automatic answers don't count as activity, satellite output can't open
  links, the opening line is said before any input reaches the shell, no
  drop-in call starts during a session, and removing a satellite ends its
  session. `domovoi-satellite.service` gains `NotifyAccess=main`.
- **Signed both ways, and nothing left behind (2026-11-23).** What the
  satellite sends about a session (the output, the echo state, its own
  close, its answer to an open) is now signed by the satellite's own
  support key, in one rising sequence per connection, so a host in the
  middle of the LAN can't change the transcript or end a session with a
  forged close; the core refuses such frames, logs them without their
  content and ignores them. The key is made on the satellite and sent in
  its hello; the core **pins it when Allow support sessions is turned on**
  (migration V082, `satellites.support_key`), so the switch can only be
  turned on while the satellite is connected, and a satellite that later
  presents another key (a reflashed card) gets no session until the switch
  is turned off and on again. The shell now runs in a sandbox of its own
  (user, mount and PID namespaces): every folder is read-only to it, its
  home and temp folder are a private in-memory folder that disappears with
  the session however it ends, and it can't read the device's key. A
  satellite that can't build the sandbox doesn't offer sessions. The
  shell can read the satellite's settings but no longer change them; use
  the dashboard. Both the sandbox and the signing want a check on real
  hardware.
- **The support key is pinned when the pairing is approved (2026-11-23).**
  The satellite's support key now rides its pairing request: a device that
  proves its approval binds the key into that exchange (`/v1/health` now
  says `pairing_proof: 3`; a 1.5.0 core still approves devices running
  versions 1 and 2), and the core pins it when the admin approves, so a
  key swapped on the way fails the approval instead of being trusted. A
  request approved by its code pins the key its hello carried (migration
  V083). A re-pair pins the key again. A satellite that later presents
  another key gets no support session, the switch won't turn on for it,
  its voice use is unchanged, and its room drawer says "this satellite's
  support key changed; re-pair it to use support sessions". Turning the
  switch off no longer forgets the key. A satellite paired before this has
  no key pinned until it is re-paired; turning its switch on still trusts
  the key it presents at that moment, and the dashboard asks first and
  says so.

#### Rooms: mic presets per satellite, older rooms removable

- **Every XVF3800 in a shared room gets its own Microphone DSP block** in
  the room's Settings tab, not only the room's speaker. The open snapshot's
  `satellite_mic_dsp` now lists satellite ids (a device from before 1.5.0
  has its room's id, so a single-device room reads as before), and
  `GET /api/satellites` adds `mic_dsp_satellites`, the room's connected
  satellites that declared mic_dsp; `mic_dsp` is whether that list is
  non-empty.
- **A room with an id from before the one id rule can be deleted** from
  the Rooms drawer (`DELETE /v1/admin/rooms/{room_id}`), as 1.4.1 allowed
  for satellites. Such an id that names no room is still refused (422);
  every other rooms route keeps refusing it.

### People, privacy and the dashboard

#### "This is me" on a second device, asked of your own devices

- **What changed.**
  - A second phone or browser of someone who already has one no longer
    needs an admin: it presses **ask Sam's devices**, and Sam's other
    phones and browsers (and admins) get a card, "A phone wants to be
    Sam's too: Pixel 8 (Android phone). Is it yours?", with a code to
    compare. The first **yes** adds it; a **no** makes it wait an hour
    (an admin can clear that in Settings → Phones & browsers). Admins can
    still add it on People.
  - **Who's using this browser?** on Home, for a paired browser that is
    nobody's: pick your name, or **Someone new? Welcome!** (an admin says
    yes, or at once with People → "New people can add themselves" on),
    **this is a shared screen**, or **not now** (a week).
  - A private chat is now the phone's or browser's **and** the person's it
    was made under: **This is not me** hides that person's private chats
    and personal things on it (nothing is deleted) until they claim it
    again; the browser warns first and reloads.
  - A device id alone no longer gets a device key for a phone or browser
    that already has a person or chats (review round 7, R7-CHAT-1): it
    asks the person's devices or an admin to confirm it, and keeps working
    with shared chats meanwhile. Whoever says yes types the 4-digit code
    the asking device shows. A browser that lost its key asks under its
    own id, instead of starting over and leaving its chats behind; only an
    admin can say yes to replacing a key. Admins can move chats left under an old id to the device's new
    one (Settings → Phones & browsers → Earlier chats under an old id).
  - People → a person lists their phones and browsers and how each was
    added ("linked by approval from Pixel 7 on 30 Nov 2026").
- **What to know.** Migration **V090** (`claim_requests`, `claim_blocks`,
  `device_moves`, `chat_threads.owner_person_id`, filled from each chat's
  device's current person; `admin_sessions.device_id`;
  `devices.device_key_used_at`, set to the update's time for every existing
  key). Migration **V093** (`voice_profiles.self_claim_checked`: a voice
  sample claimed under a person's own name before this version stays a
  claim, not their own voice; nothing is deleted). **Every admin is
  signed out of the dashboard once after updating**: admin sign-ins are now
  bound to the browser or phone they were made on, and the ones from
  before don't know theirs. Sign in again; nothing else changes. A phone from before 1.5.0 that was given its
  person by an admin, or whose chats were migrated, shows its private
  chats again once one of that person's devices or an admin says yes on
  the dashboard. The claim route's 403 for a person another device has
  now carries `code: "claimed_elsewhere"` and `approval`; the
  registration answer can carry `device_key_pending`. API_REFERENCE.md
  lists every route.

#### Admin on a phone for the rest of the day (server side)

- **What changed.** After signing in as admin with the password, a phone
  may keep admin for the rest of the day behind its fingerprint or Face ID:
  it asks the server for a **phone grant** (`POST /api/auth/phone-grant`,
  only within 5 minutes of a password sign-in) and later swaps it for a
  fresh admin sign-in (`POST /api/auth/phone-grant/exchange`). A grant is
  bound to the phone's device id and ends 24 hours after it was issued,
  whatever happens. Migration V074 adds the `admin_phone_grants` table.
- **What to know.** Settings → Advanced lists the phones under "Admin on
  phones", each with a revoke. Changing the admin password, or
  `--reset-admin`, ends every grant. The phone apps use it from their next
  release; until then the list stays empty.

#### Settings → Privacy: Keep voice history, Command recordings

- **What changed.** "What's kept and for how long" is in one place,
  Settings → Privacy. **Keep voice history** (`voice_history_keep`: 30
  days, 90 days by default, 1 year or Forever) has its own section there,
  `#settings/keep-voice-history`; an admin changes it, through the same
  config edit as before (`PATCH /api/config/editable`). Settings →
  Household → People → Voice history (which keeps **Delete all voice
  history**) and Settings → System → Advanced → Privacy now show its value
  and link there instead of a second control.
- **Renamed.** The page that was called **Voice history** in Settings →
  Privacy holds the opt-in command recordings, so it is now **Command
  recordings**, at `#settings/command-recordings`. Its old addresses,
  `#settings/voice-history` and `#settings/recordings`, still open it. The
  room drawer's capture hint, the manual, the FAQ and SECURITY_PRIVACY.md
  use the new names.

#### Recent problems on Health

- **What changed.** Settings → System → Health has a **Recent problems**
  section for admins: the last warnings and errors the core and the
  dashboard logged since they started, newest first, with the time, which
  of the two logged it and the message, a **copy** button and a refresh.
  No more saving the logs from the tray and opening `core.log` to see what
  just went wrong. "Report a problem" gains *include recent problems* for
  a signed-in admin, which adds the newest 50 to the summary. New
  security-tier reads (API_REFERENCE.md; an admin Bearer, `501` before
  setup, `403` on the cookie alone): `GET /v1/admin/health/recent-problems`
  on the core and `GET /api/health/recent-problems` on the web, which
  merges both and says `core: "unreachable"` when the core doesn't answer.
  Before the admin password is set the section isn't shown.
- **What to know.** The lines live in memory only (200 per process, 500
  characters each): a restart empties them, and nothing new is written to
  disk. They are redacted the way the journal is (tokens, passwords and a
  Bearer blanked; what people said shown as a word count unless the server
  logs at DEBUG), but they still name rooms, plugins and what failed, so
  read a copy before you post it.

#### A QR code for the setup code

- **What changed.** Where the setup code is shown (the core's terminal
  banner and `--reset-admin` in a terminal, the Windows installer's last
  page under **Set up from a phone**, Mac Setup's last page and its
  **Show Setup Code...** (when the Mac has a home-network address), and the new
  `python -m domovoi.setup_qr` the Linux installer now names), a QR code
  is shown with it. A phone's camera opens the dashboard with the code
  already in the claim form. The code rides in the address's `#` part
  only (`http://<server>:6369/#setup-code=<code>`), which no request
  carries, and the page clears it from the address bar at once.
- **What to know.** No endpoint returns the code, and its 24-hour window
  and single use are unchanged; the claim still posts it to
  `POST /api/auth/setup` as typing does. A phone app that opens
  dashboard links itself needs to pass the `#setup-code=` fragment through
  unchanged (and never move it into a path or query) for the form to fill
  in.

#### Play: games and cards for the household, built in

- **What changed.** Domovoi now ships two Coders Farm plugins (MIT) the
  way it ships Radio: **Games** 0.1.12, the dashboard's **Play** page
  (device-only player profiles, a lobby, rooms with a join code), and
  **Cards** 0.2.3 (Countdown, Go Fish and Spades, played on that page).
  A new server registers both on first boot, switched on. Either can be
  disabled or uninstalled on the Plugins page; an uninstall is remembered
  across restarts and updates, and **reinstall** on its row brings the
  bundled copy back.
- **Installed from a zip before?** At the first boot of this version, a
  Games or Cards installed from its release zip (or from GitHub) switches
  to the bundled copy when the bundled version is the same or newer. Its
  tables, profiles, saved by-mail games and on/off state carry over; only
  migrations newer than the installed ones run. The Plugins page then
  shows the bundled version with the **bundled** badge, and the log says
  "plugin games: using the bundled 0.1.12 (was installed from a zip,
  0.1.5)". The old zip's files move to
  `~/.domovoi/plugins/.previous/<slug>-<version>` and can be deleted. A
  zip that is newer than the bundled copy stays as it is, and one you
  uninstalled stays uninstalled.
- **What to know.** Playing with a friend house (Play Online) stays off
  until an admin turns on "Apps with this friend" for that friend and
  allows Games for them, on the Friend Houses page. Bundled plugins
  update with Domovoi, so the Plugins page no longer offers a zip or
  GitHub upgrade for these two. Nothing to do; no core migration.

### Friend Houses

#### Friend Houses: the friend code is 6 digits

- **What changed.** When two houses become friends, both now show a
  **6-digit** code (it was 4), which makes a swapped friend file far
  harder to get past a comparison. This is a new version of the way
  friend requests are made (pairing version 2); friend files made from
  1.5.0 on carry it, under the house's signature.
- **What to know.** Both houses need 1.5.0 or later to **add** a friend:
  importing an older house's friend file says "Your friend's Domovoi
  needs updating to add friends.", and an older house importing a new
  file is told it "is from a newer Domovoi". A request imported before
  this house updated shows the same message and stops retrying; once
  the other house has updated, ask it for a new friend file. There is no
  fallback to 4 digits. Friends you already have are unaffected: they
  keep messaging, and keep the 4-digit code they were shown. Migration
  V075 lets the stored code be 4 or 6 digits. SECURITY_PRIVACY.md,
  "Pairing versions, and no way back to 4 digits".

#### Friend Houses: apps with friends

- **What changed.** Plugins with the `friend_houses` permission can now
  receive mail from the same plugin in a friend's house ("apps with
  friends"). An admin turns **"Apps with this friend"** on per friend and
  allows each such plugin for that friend; a plugin installed later starts
  allowed for nobody until an admin confirms it. Turning it on is
  announced like a new friend. Mail is stored before it is acknowledged,
  decoded only in that friend's own decode-only container, and handed to
  the plugin with every piece of text marked as a friend's. A friend whose
  mail keeps failing for one plugin is paused for that plugin only (an
  hour, doubling to a day) and the admin is told why, including when a
  mail made Domovoi restart; other friends carry on. Plugin mail also
  gets a per-friend budget of 16 MiB an hour. New admin routes:
  `GET`/`PUT /v1/admin/friend-houses/friends/{id}/apps`,
  `PUT …/apps/{slug}` and `POST …/apps/{slug}/resume` (security tier at
  both hops, and their `/api/friend-houses/...` mirrors on the dashboard).
- **What to know.** Migration V084 adds the tables. Turning apps off with
  a friend, revoking an app, disabling or uninstalling the plugin, or
  removing or blocking the friend deletes that app's waiting mail with the
  friend; going dark keeps it until it expires (3 days at most). Disabling
  a plugin now waits for an install or upgrade in progress. Sending and the
  dashboard's apps section are in the entry above. The listener's image is
  rebuilt once after the upgrade (its code changed).

#### Friend Houses: apps with friends, sending and the page

- **What changed.** Plugins can now send as well as receive: SDK 1.19's
  `friends()` lists the friends a plugin may mail (by the plugin's own id
  for each), `send_mail` queues mail for one, and the new `send_image`
  sends a picture, which the friend's house opens only in that friend's
  decode-only container and hands its plugin as a PNG Domovoi wrote itself
  (at most 768 pixels a side, no metadata). `on_friends_changed` handlers
  run when the list may have changed. The Friend Houses page has
  **Apps with this friend** in each friend's row and a notices card in
  "Friends and connections" (paused mail with **Resume now**, apps waiting
  to be allowed, Docker problems); an admin's Home lists the same notices.
  New route: `GET /v1/admin/friend-houses/apps/notices` and its dashboard
  mirror (security tier).
- **What to know.** Migration V085 adds the mail kind (data or image). A
  plugin holding the `friend_houses` permission has every reply of its
  voice handlers filtered before a room says it (wake phrases and the
  assistant's name removed, at most 400 characters), and the chat history
  and conversation log keep "[text from a friend house]" unless the plugin
  gives its own history line; its plain `sdk.speech` lines get the same
  cap. `friends()`, `send_mail` and `send_image` refuse a request that came
  in on a route anyone on the network can call (an `@open_endpoint`, or a
  GET that is neither `@device_endpoint` nor behind `admin_required`).
  `friends()` is empty while Friend Houses is off or dark. Plugin ids for
  friends are keyed by their own derived key now, so an id a 1.5.0
  development build handed out before this change is different; nothing
  stores them on the server.

#### Friend Houses: plugin mail on the wire

- **What changed.** Friend Houses learned the wire for plugin mail ("apps
  with friends"): a plugin mail envelope kind, a `CAPS` frame in which a
  house tells a friend its protocol number and which of its apps that
  friend may mail (sent only to friends an admin turned "Apps with this
  friend" on for; never plugin versions), and a `MESSAGE_NACK` frame that
  refuses one plugin mail with a reason and a wait. The listener sorts
  plugin mail from people's messages before spending any budget and gives
  it budgets of its own (2,400 an hour per friend and app, 3,600 per friend,
  7,200 and 64 MiB per house); people's 60 messages an hour per friend now
  count text and list changes only. The listener's friend list carries
  each friend's allowed apps (`"apps"` in `friends.json`).
- **What to know.** Plugin mail never reaches the house inbox; what is
  accepted is described under "apps with friends" above. Houses before 1.5.0 are
  unaffected: people's messages, lists and presence work as before in a
  mixed pair, an older house is never sent the new frames on a connection
  that carries people's messages, and one that closes on `CAPS` is
  recorded as older, not offline. The listener's image is rebuilt once
  after the upgrade (its code changed).

#### Friend Houses: pictures fit an image mail

- **What changed.** `send_image` now writes every picture as Domovoi's own
  compact PNG before it is queued (exact palette for 256 colours or fewer,
  PNG filtering, maximum compression): a plugin's own drawing and a
  friend's picture passed on to another friend alike. A picture that still
  doesn't fit the 16,384-byte image mail loses colours, then size (768,
  512, 384, 256, 192, 128 px on the long side); one that doesn't fit even
  at 128 px is refused with `TooLarge`. Pictures a plugin receives are
  written the same way, losslessly, at their own size. A typical drawing
  (a few colours on a plain background) goes at the full 768 px; a photo
  arrives smaller, around 256 px.
- **What to know.** Nothing changes on the receiving side or in the wire
  format: it is still a plain PNG, opened only in the friend's decode-only
  container. A plugin's own JPEG or WebP now leaves as a PNG, without its
  metadata.

### Plugins

#### Plugin SDK numbers after 1.4.1's

- **What changed.** Domovoi 1.4.1 shipped SDK 1.14.0 ("needs AI": the
  household's AI switch for plugins). The 1.5.0 additions move up one:
  home cards 1.15, `playback.player_route` 1.16, `playback.relay_url` 1.17,
  `core.voice_history_deleted` 1.18, `sdk.friend_houses` 1.19. The SDK is
  **1.19.0**. A plugin asking for one of these asks for its new number
  (the bundled radio plugin now declares `domovoi_api = ">=1.17,<2.0"`).
- **On a house where AI is off** a plugin's `needs_ai` handlers and `[ai]`
  routes stay off in 1.5.0, as in 1.4.1.
- **"Can you update yourself?"** on a house set up from an offline kit is
  answered by the house: it updates from a newer kit (Settings → System →
  About & updates → Update from an offline kit), by an admin.

#### Any plugin can play a remote URL through the core (SDK 1.17)

- **What changed.** The relay that plays internet radio in a room is now
  the core's, for any plugin: `sdk.playback.relay_url(room_id, url,
  kind="file"|"radio")` returns a URL on the core (`GET
  /v1/player-relay/<token>`) to hand a room's player instead of the
  remote URL. `kind="file"` serves byte ranges, so a player can seek in
  and resume a file; `kind="radio"` is the one-connection stream with ICY
  titles. The radio plugin (1.5.4, needs SDK 1.17) uses it and no longer
  has its own `/v1/plugins/radio/player-relay/<token>` route.
- **What to know.** A plugin from outside this repo that hands a room's
  player a remote URL should use it: feature-test
  `getattr(sdk.playback, "relay_url", None)` and fall back to the direct
  play on older cores (PLUGIN_DEVELOPMENT.md §4.5).

#### Plugins forget people too (SDK 1.18)

- **What changed.** When someone says "forget me", an admin deletes a
  person on People, or an admin deletes all voice history, plugins are
  now told: the core emits `core.voice_history_deleted` with
  `{person_id}` (`None` for all of it) once the deletion has committed.
  A delete made on the dashboard while the core is down is announced
  when the core is back. Plugins can also read "Keep voice history" as
  `sdk.core_config.voice_history_keep`. Security review M8: a plugin
  could keep a lookup history that "forget me" never reached.
- **What to know.** A plugin that stores anything tied to a person must
  delete it on this event and keep nothing longer than
  `voice_history_keep` (PLUGIN_DEVELOPMENT.md §4.21). The daily trim
  sends no event. Migration V079 adds the small `voice_history_forgets`
  table the core announces from.

#### Plugins: SDK 1.19 for apps with friends

- **What changed.** The plugin SDK is 1.18. A plugin with the
  `friend_houses` permission gets `sdk.friend_houses` (its friends, sending
  and receiving mail with the same plugin in friend houses), `FriendText`
  for words a friend supplied (never kept in the chat history; filtered of
  wake phrases before a room says them) and its own id for each friend.
  The install screen now says what a `friend_houses` plugin does with
  friend houses, and flags one that also has routes anyone on the network
  can call; the core logs a warning when it loads one.
- **What to know.** Receiving, sending and the Friend Houses page's "Apps
  with this friend" are in the entries above. A plugin that asks for
  `domovoi_api = ">=1.19"` won't load on an older core.

#### "Still looking…" during a slow search (SDK 1.20)

- **What changed.** Plugin SDK **1.20.0** adds `sdk.speech.interim(ctx,
  text)`: a plugin's handler can say one short line in the room ("Still
  looking…") while it keeps working, the way the core says "One moment."
  while a model is slow. Once per turn, voice turns only, and never in
  the turn's first 3 seconds (`sdk.speech.INTERIM_AFTER_SEC`): an earlier
  call returns `False`. "Play <song>" that the library doesn't have and a
  streaming provider is searching for says "Still looking…" when the
  search takes more than 3 seconds; the song still plays.
- **What to know.** Typed chat shows nothing for these lines. The
  `response_start` frame of such a line carries the handler that said it
  as `matched_handler` (the core's own line says `interim`).

#### A plugin's own audio stays out of the music library (SDK 1.21)

- **What changed.** Plugin SDK **1.21.0** adds
  `sdk.playback.relay_file(room_id, path)`: a room's music player plays a
  file from the plugin's own data folder, read from disk by the core
  through the same relay that plays remote files. A plugin that makes or
  keeps audio of its own, such as sleep sounds or a bedtime story, no
  longer has to put it in the music folder, where it showed up in the
  Music page and in searches.
- **What to know.** Only files inside the asking plugin's data folder can
  be played this way, only by the room that asked, and only audio types
  (ogg, opus, mp3, flac, wav, m4a, aac). Plugins update separately: the
  Sleep plugin moves its sounds out of the music folder in its own
  release.

#### Uninstalling a plugin can stop its server (SDK 1.22)

- **What changed.** Uninstalling a plugin that runs its own server in
  Docker (a media or game server, an offline library) used to leave that
  server running: Domovoi never asked the plugin to clean up, and the
  uninstall dialog didn't say so. Plugin SDK **1.22.0** adds an uninstall
  hook, `ctx.on_uninstall(cb)`, run with `"keep"` or `"purge"` before the
  plugin's files and (on purge) its database schema go, whether the plugin
  is enabled or disabled at the time. A plugin that uses it declares
  `[uninstall] hook = true` in its manifest and can add a `keep` and a
  `purge` line, which the Plugins page's uninstall dialog shows: what
  happens to its server and data for each choice.
- **What to know (admins).** If a plugin's cleanup fails or takes longer
  than its budget (180 seconds for a plugin that runs containers, 60 for
  any other), the plugin is still uninstalled, and the dialog says
  "<plugin>'s cleanup failed: <reason>; its server may still be running"
  (the uninstall answer adds `warning`). For a plugin that declares
  containers but has no hook, the dialog now says uninstalling leaves them
  running. For a disabled plugin the dialog says uninstalling runs its
  cleanup code, and offers **Remove without running its code** (an enabled
  one offers **Remove without running its cleanup**; the request's
  `cleanup: "skip"`). A disabled plugin whose code never ran on this
  server (installed or upgraded while disabled) gets no cleanup: Domovoi
  never runs a plugin's code for the first time at an uninstall. Migration
  **V091** adds `plugins.ran_version`, the version whose code last loaded,
  set for every plugin loaded at the time. A plugin whose code failed to load is not run again: the
  dialog says its cleanup was skipped. While an upgraded plugin waits for
  a restart, its uninstall is refused until Domovoi restarts. A plugin
  without the hook uninstalls exactly as before; the
  Jellyfin, RomM and Kiwix plugins stop their servers on uninstall once
  their own releases add the hook.
- **What to know (plugin authors).** The hook and `[uninstall] hook = true`
  go together: either one without the other fails the load. `keep` and
  `purge` lines without the hook are a manifest error, since nothing of the
  plugin runs on uninstall to make them true. Lines are plain text, one
  line, 240 characters at most. For a disabled plugin the core imports it
  and runs `register()` in cleanup-only mode (`ctx.cleanup_only` is True:
  nothing it registers is started, mounted or offered); see
  docs/PLUGIN_DEVELOPMENT.md, §4.23.

#### Plugins: decode-only containers

- **What changed.** A plugin can declare an `[isolated]` decoder: a
  function in its own `domovoi_isolated_<slug>` package that runs outside
  the core, in containers the core builds from the plugin's decoder files
  on its own pinned Debian base, one per friend (no network, read-only, no
  mounts, no capabilities, a fixed unprivileged user, memory, process, CPU
  and file caps), talking over stdin and stdout only. The core checks every
  answer (size, depth, value counts, string and key lengths, characters,
  numbers), re-serializes it and checks it against the schema the plugin
  registered. A plugin with the new `friend_houses` permission must declare
  one (its install is refused otherwise); the Friend Houses features for
  plugins come with SDK 1.19. Images never come out of a container as
  files: the container answers raw pixels (PNG, JPEG or WebP in, at most 4
  megapixels, first frame, at most 768 pixels a side), and the core writes
  the PNG itself.
- **What to know.** The containers are named `domovoi-plugin-dec-<slug>-<n>`
  (`n` 0 to 3); the container guard watches them, expects exactly the image
  the core built, and reports any other container under that prefix. A
  container starts for a friend's first item and stops after 2 minutes
  idle; at most 8 run at once (128 MB each). A friend whose items keep
  crashing a decoder is paused for that plugin for an hour, and the item
  is dropped after two crashes; other friends carry on. The image is built
  (with Docker, downloading Debian packages) the first time it is needed,
  and only when the internet answer isn't "never" and, for a
  `friend_houses` plugin, Friend Houses is on and a friend has "Apps with
  this friend" on; again after an upgrade or when 30 days old; it is
  removed with the plugin. The build is capped at 1 GB of memory and a low
  CPU weight, which needs Docker's classic builder (`DOCKER_BUILDKIT=0`,
  still in Docker 29; BuildKit ignores the caps): on a Docker without it
  the image isn't built and the plugin's decoder reports why. Without
  Docker nothing is decoded. Plugins without the table are unchanged.

#### Plugin update checks on the Plugins page

- **What changed.** A plugin installed from GitHub is checked once a day
  for a newer `vX.Y.Z` release on its repo; the Plugins page shows
  **update X.Y.Z** with the release notes (plain text) and an **Update to
  X.Y.Z** button, plus **check for updates** to ask now. A zip install
  whose manifest homepage is a GitHub repo gets **check GitHub for
  updates**. New: `GET /v1/plugins/updates`, `POST
  /v1/plugins/updates/check` (admin), and their `/api/plugins/updates`
  twins.
- **What to know.** Nothing updates by itself: the button runs the usual
  GitHub upgrade at that tag, trust screen and confirm included. It
  installs the release's `<slug>-X.Y.Z.zip` when its SHA-256 matches the
  release's `SHA256SUMS` (a mismatch stops it), else the tag's source, and
  says which. The
  check reaches only `api.github.com`, with no credentials, and never
  with the internet answered **No**. A private or unreachable repo reads
  "can't check for updates", not "up to date". `updates` is now a
  reserved plugin slug. INTERNET.md, and PLUGIN_DEVELOPMENT.md,
  "Publishing so updates are found".

### The server, updates and the offline kit

#### Update notices: Domovoi says when a new release is out

- **What changed.** Domovoi looks for a new **signed release** by itself,
  once a day and a couple of minutes after it starts, and Home says
  "Domovoi 1.5.0 is available" to every paired phone and browser and to
  the admin (an admin gets **Update**, which opens Settings → System →
  About & updates and runs that card's own update; everyone else reads
  "An admin can install it."). About & updates shows the release's three
  **Highlights**, has a **Check for updates by itself** box, and on a
  house following `main` says how many changes it is past the latest
  release instead of "main channel: not a signed release (expected)" and
  "latest release: X". Commits on `main` never make a notice. Nothing is
  ever installed by itself.
- **What to know.** The automatic check is **on by default, but only when
  the house's internet answer is Yes**: a house answered Yes starts
  looking at its first 1.5.0 start, then once a day against GitHub (a
  `git fetch`, and for a new release two small signed files from the
  GitHub release), with no admin action; Sometimes, No, not answered and
  the offline kit never look by themselves. An admin turns it off by
  unticking **Check for updates by itself** in Settings → System → About &
  updates (`update_auto_check` / `UPDATE_AUTO_CHECK`);
  that also drops a notice the automatic check found. **Check for
  updates** now also checks the release's signature and returns the new
  `updates` key, which `GET /v1/admin/version` and `GET /api/config/version`
  carry too; new route `GET /v1/updates/notice` and its dashboard mirror
  `GET /api/updates/notice` (device tier: paired phones and browsers and
  the admin, never an unpaired guest). No migration: the state is the
  `household_settings` row `update_check`. Release notes now carry three
  **Highlights** (`docs/release/v<version>.md` and the dated section here),
  which the release script checks from 1.5.0 on.

#### Stable installs signed releases only; main is the development channel

- **What changed.** On the `stable` channel, **Check for updates** and
  **Update Domovoi** take only a commit a signed Domovoi release names:
  the release's `DomovoiSetup.manifest.json`, signed with Domovoi's release
  key, must name the very commit `stable` points at. The core checks it
  before the pull moves anything, and root's update verifier checks it
  again before anything of the commit runs (security review round 7,
  R7-SUPPLY-3). Otherwise nothing changes and the card says "This update
  isn't signed, so Domovoi won't install it." A server on `stable` at code
  no signed release holds yet stays as it is and is offered "wait for the
  next signed release" or **Turn on development updates**; it is never
  moved back. The channel choice in Settings → Updates is now one switch,
  **Development channel (unsigned)**, off by default, with the warning
  "Development updates aren't signed. Use them only if you test Domovoi for
  Coders Farm." On, the server follows `main` and updates unsigned, as
  before. A release's highlights come from its signed commit; only on the
  development channel, when that file has none, from `main`, labelled as
  unsigned (R7-SUPPLY2-6).
- **What to know.** A house already following `main` keeps following it
  (the switch reads as on) and sees once: "Your house follows development
  updates, which aren't signed. You can switch to signed releases in
  Settings → Updates." Its updates don't change. The first update of a
  `stable` house to 1.5.0 is checked by the verifier it already has; every
  update after that by the new one. The check answers a new
  `signed_update` field (`{required, ok, message}`), the version read
  `signed_updates_required` and `dev_channel_notice`, and a refused pull
  `unsigned: true` (or `stays: true` for code off the release line). New:
  `POST /api/config/version/dev-notice/dismiss`. A release that moves
  `stable` must carry its signed manifest: `finish_release.py` stops one
  without it before anything is published. The rule fails closed: only a
  checkout that follows exactly `origin/main` updates unsigned (any other
  branch, or a channel that can't be told, takes signed releases only), on
  stable an update never moves back past the applied commit, turning
  development updates off while a pulled update waits for its restart says
  "restart first", and the update unit's verifier is replaced only after a
  healthy update, never by one that aborts or rolls back. `provision.sh`
  runs the same gate on every re-run of an installed house. The kit update leaves the kit's signed
  manifest for the verifier the same way. Root's git no longer runs in the
  service account's checkout at all (R7-OPS-1): `provision.sh` verifies
  HEAD only in root's mirror, and `install-update-unit.sh` runs its
  signature and branch checks in the verifier's mirror, isolated from any
  config, or as the service account when that mirror doesn't hold HEAD
  yet.
- **No fallback to main.** If the repository has no `stable` branch, an
  install that asks for `stable` (the default, and the Windows and Mac
  Setup's) now stops with a plain message, and nothing is installed from
  `main` instead. `install.sh --channel main` and `provision.sh --ref main`
  still install `main`, on purpose. A hand-made install (`git clone`, then
  `provision.sh`) checks no release signature; `install.sh` and the Setup
  do. A house on `main` is protected by TLS to GitHub only.
- **Smaller fixes.** `provision.sh` now installs `openssh-client`: root's
  check needs `ssh-keygen`, and without it a refused update now says
  "ssh-keygen is missing on this server" instead of calling the release
  unsigned. A pull or kit update that fails no longer replaces the signed
  release waiting for its restart (the manifest is handed to root only
  after the move worked). "Restart first" now compares with the commit the
  update service last applied, so a house that pulled `main` and then
  rebooted can't switch to `stable` into a state where every restart is
  refused.

#### Reinstall without losing your rooms

- **What changed.** Rooms trust one server by its identity, and a reinstall
  used to make a new one, so every room then refused the house. Now:
  - **Uninstalling keeps your data by default**, the identity included.
    Linux has an uninstaller, `sudo bash /opt/domovoi/scripts/linux/uninstall.sh`
    (keep data, or `--remove-everything`, which asks you to type it); the
    Windows uninstaller asks first, and keeping moves the data to an
    administrators-only `C:\ProgramData\Domovoi-kept-<time>` that the next
    Setup offers to use. Installing again brings everything back and the
    rooms reconnect by themselves.
  - **House identity backup**: Settings → System → About & updates →
    **Download house identity backup** (admins, with the password typed
    again). Give it to a new install, `install.sh --restore-identity FILE`,
    Windows Setup's **Restore the house identity from a backup file** or
    Mac Setup's **Restore from a Backup...**, and the rooms trust it. The
    file is checked before it is used. Mac Setup's **Remove everything**
    now warns that the rooms will need setting up again, and says where
    to download the backup first.
  - **A room whose server changed says so**: a teal light (not the
    "no server" orange) and "My Domovoi server has changed… please set me
    up again", once, then at most every 12 hours, and whenever you say the
    wake word. It still refuses the new server: set it up again, or restore
    the identity. New: `POST /v1/admin/server-identity/backup` and
    `/api/config/server-identity/backup`, the canned line
    `server_changed.mp3`, the satellite LED state `server_changed`.
- **What to know.** The backup file is the server's private key: anyone
  with it can pass for your house to your rooms, so keep it like a
  password. A restore never replaces a different identity already on the
  server. Rooms re-pinning over the network was rejected on purpose.
  LINUX_HOST.md and WINDOWS_HOST.md ("…without losing your rooms"),
  SECURITY_PRIVACY.md ("Keeping the house identity across a reinstall").

#### A server can make an offline kit

- **Plugins can add a card to Home (SDK 1.15).** A plugin declares
  `[[web.home_cards]]` in its manifest and registers the component from its
  panel bundle; Home shows it quietly (a card with nothing to show, or that
  fails, leaves no trace). Nothing changes for a house with no such plugin.
  See docs/PLUGIN_DEVELOPMENT.md.

- **What changed.** Settings → System → **Offline kit** (admins): the
  server writes a USB stick image with everything an install downloads
  (the installers, Domovoi's source, the Ubuntu and Docker packages, the
  Python packages, the database images, Ollama and the AI models, the
  speech models, the wake words, the phone app, WSL and Ubuntu for
  Windows, the Mac parts when ticked, what rooms need), for a house that
  is never online. The household writes it with Raspberry Pi Imager, like
  the room stick. Installing from the stick arrives with the installers'
  part of 1.5.0; docs/OFFLINE_KIT.md says what works so far.
- **What to know.** A kit is made only from a server on the stable
  channel, at a release; a server behind the latest release is warned and
  may go on. The server needs the `dosfstools` and `mtools` packages (the
  next dashboard update or Restart installs them on a server set up
  before 1.5.0, from Ubuntu's archive, and puts the core's account in the
  `ollama` group so it copies the models this server has instead of
  downloading them again; on a server you set up yourself,
  `sudo apt install dosfstools mtools`) and Docker's containerd image store (the default of the Docker that
  provision.sh installs). A kit is about 12 GB for a PC with AI, pictures
  and rooms (a 16 GB stick), about 3.3 GB without AI; the image is deleted
  by itself after 3 days. On a Windows or Mac server, Domovoi's disk grows
  by the image's size and doesn't shrink by itself: delete the kit once
  the stick is written. Some files on a kit (the Domovoi wake word) may
  only be shared for free: don't sell a stick.

#### Install Domovoi on Linux with no internet, from an offline kit

- **What changed.** A computer with Ubuntu 26.04 and no internet installs
  Domovoi from an offline kit, a USB stick an online Domovoi server makes:
  `sudo bash /media/alex/DOMOVOIKIT/linux/install.sh --kit`. Before it
  runs anything from the stick it checks the stick's checksums, the
  release signature on the kit's manifest (Domovoi's release key, as the
  online install), the source at the signed commit, and every file with
  the checker from that commit; the install then checks each file against
  the same pins as online, and nothing reaches the internet.
  `provision.sh --offline-kit DIR` is the step underneath.
- **What to know.** Ubuntu 26.04 only; other Linux systems still install
  with internet, and Windows and Mac follow. The internet question
  defaults to "No" from a kit. Not on the kit: the search helper and the
  wake-word trainer's GPU runtime (training uses the CPU until an update
  with internet). A kit that doesn't fit (a newer Domovoi's, a Mac-only
  one, one without AI models when AI is wanted, a damaged stick) is
  refused in plain words before anything changes. LINUX_HOST.md,
  "Installing without internet".
- **Also.** provision.sh now installs `dosfstools` and `mtools` (the
  server makes a kit's FAT32 image with them), and puts the service user
  in the `ollama` group with the `ollama` account's home open to that
  group (not to others), so the server can put the AI models it already
  has on a kit instead of downloading them again. A box set up before
  gets both when provision.sh runs again (Windows Setup's repair, or by
  hand); the dashboard's update doesn't add them yet.

#### Install Domovoi on Windows with no internet, from an offline kit

- **What changed.** `DomovoiSetup.exe` installs from an offline kit: run
  `release\DomovoiSetup.exe` on the stick and it says "Installing from the
  offline kit. No internet needed." Setup on a PC with no internet also
  offers **Use an offline kit...** to choose the stick's folder. Before it
  changes anything, Setup checks the stick's checksums, the release
  signature on the kit's manifest (the key Setup already pins for updates),
  that the kit is the same release as the Setup (tag and commit), that the
  parts are there, and the disk. It then takes WSL and Ubuntu's image from
  the stick, each checked against Setup's pins, and DomovoiHost opens the
  stick read-only inside Domovoi's Linux system for `provision.sh
  --offline-kit`, which checks everything else as on Linux.
- **What to know.** Use the Setup on the stick: another release's Setup
  refuses the kit. Keep the stick plugged in until Setup finishes (it is
  needed again after the restart for WSL too). The kit must be on the stick
  or a folder on this PC every account can read, not a network folder. The
  internet question starts at "No". Nothing on Windows reaches the internet
  in kit mode: a download would be a fault, and Setup stops on it.
  WINDOWS_HOST.md, "Installing without internet".
- **Needs from the kit builder.** The kit has to carry `linux/provision.sh`
  at the release commit (Setup checks it against its own pin); kits made
  before that are refused with "missing Domovoi's install script".

#### Install Domovoi on a Mac with no internet, from an offline kit

- **What changed.** `DomovoiSetup-mac.pkg` installs from an offline kit
  made with "A Mac with an Apple chip" ticked: open
  `release/DomovoiSetup-mac.pkg` on the stick, and the setup app's check
  page says "Installing from the offline kit on DOMOVOIKIT, Domovoi
  1.5.0: nothing is downloaded". It finds any `/Volumes/<name>/kit.json`
  (`DomovoiHelper install --kit DIR` for a kit elsewhere, `--no-kit` for
  none). Before it uses anything from the stick it checks the stick's
  checksums, that nothing on it is a link or missing from `kit.json`, the
  release signature on the kit's Mac manifest (the key the package already
  pins for updates), that the kit is the package's own release (never an
  older one), and the parts. Ubuntu's arm64 image, Ollama for macOS and the
  speech model come off the stick against `pins.conf`; the AI models go
  into the Mac's own Ollama folder, each manifest held to its pinned digest
  and each blob to its name, split files joined and checked. Lima shares
  the stick read-only with the virtual machine at `/mnt/domovoi-kit` for
  `provision.sh --offline-kit`, and takes it out again once provisioning
  ends (one extra restart of the virtual machine).
- **What to know.** Keep the stick plugged in until Setup finishes. An
  install from a kit runs Domovoi's own Ollama, not one already on the
  Mac. A kit made with AI chat unticked installs without the AI models
  (every kit carries Ollama for its computer either way). Nothing on the Mac reaches the
  internet in kit mode: no download, no internet check, no wait for the
  virtual machine's internet. **Repair** uses a plugged-in kit of the
  release the Mac runs, and goes on without one of another release, saying
  why. OFFLINE_KIT.md, "Installing on a Mac".
- **For packagers:** the package now carries
  `share/provision-manifest.conf` (the model pins); `provision.sh
  --offline-kit` accepts `--ollama-url` and `--vm-guard` (a Mac's virtual
  machine): it needs no Ollama for Linux on the kit then, and finds the
  models in the Mac's Ollama instead of copying them.

#### Add rooms with no internet, from an offline kit

- **What changed.** A kit made with **Rooms** ticked carries what a new
  room installs, under `rooms/`: the Windows room Setup
  (`DomovoiSatelliteSetup.exe`) with the Windows laptop's Python and
  packages, a Linux computer's own Python and its packages (one wheel per
  package for every `satellite/locks/pc-*.txt`), the Raspberry Pi card's
  packages and every pinned openWakeWord model, and Debian's installer for
  the room stick. Each is held to its pin in the release (`kit.json`
  names it); the Pi's packages have none and are marked "from the house
  that made this kit". The kit builder fetches what the server lacks
  first, as "get the Windows files" and preparing a Pi's card would.
  Installing from the kit puts them where the server serves them (in the
  phone-app step, each checked again against this release's pins), so
  Settings → Household → Rooms adds a Windows PC, a Linux computer and a
  Raspberry Pi with no internet, under internet access "No". New open
  routes `GET /v1/satellite-linux/wheels/{lock}/` (pip's `--find-links`
  page, offered only when every package of that lock is here) and
  `GET /v1/satellite-linux/wheels/{lock}/{name}`; `install-pc.sh` uses
  them when the server offers them, else PyPI, `--require-hashes` either
  way.
- **What to know.** The room stick for an old computer still needs
  internet in that room: Debian installs over the network. A Linux
  computer needs its own sound packages (PortAudio, mpg123, the ALSA
  utilities), which most desktops already have. A server installed from a
  kit made without Rooms says so where it used to say only "internet
  access is off" (the add-a-room cards, the room stick, the Pi card),
  with what brings them: a kit with Rooms ticked, or internet for a
  while. Rooms now also brings the Windows runtime (about 96 MB), the
  Linux Python (about 66 MB) and the Linux packages; the card's size is
  an estimate until the server has looked those packages up once.

#### Update a house with no internet from a newer offline kit

- **What changed.** Settings → System → About & updates → **Update from an
  offline kit** (admins): plug the newer kit's stick into any computer and
  choose its folder in the browser. The server first reads `kit.json` and
  refuses, in one sentence, a kit that is older than or the same as the
  release it runs, a kit for another machine, a server that doesn't follow
  stable or has no update service, and a disk without room for the
  update. It then asks only for what it lacks: the release's signed
  manifest, the source, the Python packages it doesn't have at the kit's
  versions, the container images Docker doesn't hold by their pinned
  digests, the music player image, Ubuntu's packages when one the update
  installs is missing, and the phone app when the kit's is newer. The
  upload goes in pieces and picks up where it stopped after a reload or a
  dropped connection (choose the folder again); each file is held to
  `kit.json`'s size and SHA-256, and the release signature is checked as
  soon as it arrives. **Update now** fetches the kit's release from its
  bundle (it must be the signed manifest's commit, built on what runs now,
  and signed by an allowed signer while signing is enforced), moves the
  checkout to it and starts the update unit, which installs the wheels,
  images and Ubuntu packages from the uploaded copy, each against the
  release's own pins, with no internet. After a good update the rooms'
  files of a kit made with Rooms ticked go in (`python -m domovoi.kit_rooms
  install`, held to the new release's pins; only those the server lacks
  are sent, and a kit without `rooms/` leaves them as they were), the phone
  app goes in through the same check as an admin's upload, and the
  uploaded copy is removed; **cancel** removes it at any time but during the update.
- **What to know.** It works with internet access set to No. A kit never
  downgrades. Models, voices and the other files an install copies are not
  part of an update (an online update doesn't download them either). The
  update keeps a copy of the venv while it changes the Python packages, so
  a rollback can put it back with no internet: the disk check counts it.
  `apply-update.sh` also takes `DOMOVOI_OFFLINE_SOURCE=<kit folder>` for an
  administrator's own run. OFFLINE_KIT.md, "Updating from a kit".

#### Offline kit: "AI chat" unticked still installs

- **What changed.** Every offline kit carries Domovoi's own Ollama (Ollama
  for Linux on a PC kit, `mac/ollama-darwin.tgz` on a Mac kit), whatever
  the **AI chat and questions** box says; the box now decides only whether
  the AI models go on. Before, a kit made with it unticked had no Ollama
  and every install from it was refused ("This kit is missing what every
  install needs: Ollama"). `provision.sh --offline-kit` (and `install.sh
  --kit`) installs from a kit without models with AI chat and questions
  off (`AI_FEATURES=false`), without asking, Ollama installed and running
  and nothing pulled; only an explicit `--ai-models` with such a kit is
  refused. The card refuses a Mac kit when the release pins no Ollama for
  macOS.
- **What to know.** A PC kit without AI is about 1.4 GB bigger than
  before (still an 8 GB stick). AI chat can be turned on later, with
  internet, in Settings → Models. OFFLINE_KIT.md, "Making a kit".

#### Offline kits: everything checked against the signed release

- **What changed.**
  - A server installed or updated from an offline kit places the Windows
    room Setup only when the release's signed manifest names it
    (`kit_files` in `DomovoiSetup.manifest.json` and the Mac's, checked
    with Domovoi's release key and required to name the release the server
    runs). The stick's own `SHA256SUMS` no longer vouches for it. A kit of
    a release whose manifest doesn't name it has its Setup refused, with
    why, in the log and where the dashboard would ask for internet.
  - An update from a kit loads only the image archives the compose file
    pins, each read first so it loads under its own name only, then held
    to its digest; the music player image only from its own archive and
    only under its own tag. Anything else under `images/` stays unloaded
    and is named in the update's log.
  - A Raspberry Pi card's wheels are pinned: online and from a kit, they
    are exactly the files `satellite/locks/pc-cp313-aarch64.txt` and the
    new `satellite/locks/pi-bootstrap.txt` (pip, setuptools, wheel) pin.
    The XVF3800 tool from a kit is held to its pin. Raspberry Pi OS's
    `.deb` packages and the mic-board overlays have no pin in a release,
    so kits no longer carry them and a server refuses them from an older
    kit: a card an offline server prepares installs them at its first
    start, from the internet.
  - Root checks the kit's signed release manifest itself, with the
    release key it carries, before it uses anything from a kit: the update
    unit (`apply-update.sh`, which no longer takes the core's upload and
    `request` file on the service account's word) and `provision.sh
    --offline-kit`, whoever started it. Both read every image archive
    before loading it, so it loads under its own name only (the music
    player's included, at install too).
  - The update's apt source for the kit's Ubuntu packages holds every
    suite and component folder name to the same rule as `install.sh` and
    `provision.sh`, and tells apt never to take an unsigned index.
  - Friend Houses' Tor and listener images run only when they are the
    image this house built and recorded for the container guard; one that
    arrived under the same tag another way is rebuilt, and the guard flags
    a container running anything but the recorded image (it no longer
    falls back to the tag name for these two).
  - Preparing a Raspberry Pi card holds the cache to its pins as it copies
    it onto the card: a wheel no lock allows, an XVF3800 tool or a
    wake-word model that isn't its pin is left off, and the build says so.
  - `install.sh --kit` checks the stick's release signature before it
    installs a missing tool (git, usually) from the stick's Ubuntu
    packages, when `ssh-keygen` is there to check with
    ([LINUX_HOST.md](LINUX_HOST.md#installing-without-internet) says the
    limit).
  - The four "Update from an offline kit" routes (upload, file, apply,
    cancel) are security tier at both hops, like **Update Domovoi**: `501`
    before setup or after `--reset-admin`.
- **What to know.** Release makers: `finish_release.py` writes
  `kit_files` into both signed manifests by itself (`KIT_FILES`); a kit
  made for 1.5.0 needs a 1.5.0 release that carries it.

#### One calm notice at the update for the music player image

- **What changed.** The first update into 1.5.0 rebuilds the music player
  image under the update verifier installed before it, which didn't yet
  copy `domovoi/Dockerfile.mpd`, so that one build reads the checkout. The
  container guard used to open an amber "image to check" failure for it
  on every house. Now, when the update unit's record names exactly that
  image for the code the core runs, it is one calm notice at the update:
  the Health line "Updated the music player for this version. Nothing to
  do unless you changed its files yourself", nothing to acknowledge.
- **What to know.** A rebuild from anywhere else (a rollback, the
  installer without a verified copy, an unreadable record) and any image
  no record names still get the amber incident or the tamper report, as
  before ([CONTAINER_GUARD.md](CONTAINER_GUARD.md)). Once a verified build
  has been recorded for the house, the calm line is closed for good: a
  later update build that didn't read the verified copy is amber again.
  A house that already has the amber incident from this update can
  acknowledge it.

#### The container guard reads more risky settings; new `allow` words

- **What changed.** The container guard's settings check (T3) also reads
  added capabilities outside Docker's default set, host devices,
  seccomp/AppArmor/system paths `unconfined`, the host's IPC, UTS and user
  namespaces, and bind mounts of `/etc`, `/proc`, `/sys`,
  `/var/lib/docker` and the folders that hold the Docker socket (security
  review round 7). In 1.5.0 these open an amber incident ("risky
  settings"), never a freeze; the five settings it read before still
  freeze. A music player image taken on from a record that doesn't say it
  was built from root's verified copy (an offline kit's, a rollback's, an
  older script's) opens an amber "image to check" until an admin
  acknowledges it. A plugin container whose resolver reports an image from
  another repository than its manifest declares is known but its image is
  no longer checked.
- **What to know — plugin authors.** A container that runs with one of
  these settings on purpose declares it in its `[[containers]]` entry:
  `allow = ["devices"]` (for example `/dev/dri` for hardware video
  decoding), `"added_capabilities"`, `"unconfined"`, `"host_ipc"`,
  `"host_uts"`, `"host_userns"`, `"system_mount"`, or `"docker_socket"`
  for a bind of `/run` or `/var/run`, with a `permissions.warnings` entry
  saying why (docs/PLUGIN_DEVELOPMENT.md). The amber incident names the
  word. A later release will treat an undeclared one as tampering.

#### Windows: Setup's folder changes go through one handle; the media folder can't be renamed by other accounts

- **What changed.** Domovoi Setup's elevated helper (install, repair,
  the Windows part of an update, and uninstall) no longer checks a folder
  for links and then opens it again by name to change its access rules:
  every folder it changes or makes is opened once, checked on that handle
  (a real folder at the path asked for, no link on the way) and changed
  through it, and folders are made relative to their parent's handle
  (security review round 7, R7-HOSTKIT-1: another signed-in account could
  swap `C:\Users\Public\Domovoi` for a junction mid-step and get the
  household's Modify rule written onto `C:\Program Files\Domovoi` or
  `C:\ProgramData\Domovoi`). Under ProgramData the check starts at
  ProgramData's own real location, so an administrator's junction there
  still works. A kept disk is taken back only from an administrators-only
  folder, and moved relative to the held folders. The log copy (**Save
  logs for support...**) makes only the last folder of its destination,
  relative to a checked parent, and never in ProgramData or a folder named
  like the kept data (R7-SUPPLY2-5). As an extra layer, a media folder
  Setup made now has its own rules: every account may still add, change
  and delete what is in it, but only administrators may rename or delete
  the folder itself. Another account can still swap an empty folder for a
  junction in place; the handle checks make Setup stop on it, not follow
  it.
- **What to know.** An installed PC gets this with the Windows part of
  the next update (**Update Domovoi**, which runs the new Setup as a
  silent repair) or by running the new `DomovoiSetup.exe`. That first
  repair's media step changes a media folder an older Setup made: it drops
  the rules the folder inherited from `C:\Users\Public` and gives it its
  own; what is inside works as before. Until then the installed helper is
  the old one. After an uninstall, a media folder that still has files in
  it keeps those rules (only an administrator can rename or delete the
  folder itself). Nothing else to do.

### Security

#### Security review round 7: the route tier

- **What changed.**
  - The core's `GET /v1/admin/snapshot` (port 6370) needs the household
    credential (a device read): it carries the Wi-Fi name, live calls,
    what plays where and open support sessions. The dashboard's poll
    loop already sends the household token; nothing else calls it.
  - A prepared satellite card's setup details (`GET
    /api/satellites/media/jobs/{id}/credentials`) and its zip (`…/download`)
    need the admin's sign-in in that tab (Bearer), never the dashboard
    cookie alone (`403`); the dashboard asks for the admin sign-in when
    a reloaded tab has none. The tray's and the Mac menu-bar card
    helpers are unchanged (their one-time pass and admin sign-in still work).
  - A person's news topics, a topic's feeds, a person's stories and
    briefing, and the audiobook "save to device" download are household
    reads (`401` without the household token, an admin or the cookie).
    The book's zip is streamed (nothing on disk) and leaves out a chapter
    that links out of the audiobooks folder. The voice opt-out list
    (`GET /api/denylist`) is a household read too, and a phone's opt-out
    note says "phone", never the phone's device id. The acquisitions
    (downloads) list is a household read at both hops (`GET
    /api/acquisitions`, the core's `GET /v1/acquisitions`); Home shows
    its queue to a paired browser or an admin only.
  - The open plugin lists show each plugin's source repo, its error text,
    what its workers say and its update answers (repo, release notes)
    to an admin only; anyone else sees "the plugin failed to load" and
    no notes. `purge-preview` is an admin read.
  - "Not this person" on a face confirmed for a named person takes an
    admin or that person's own long-claimed phone or browser.
  - A guest's add-by-URL needs the dashboard's header, never attaches to
    a playlist and logs a fixed line.
  - Settings refuse a value holding any line separator (U+2028, U+2029,
    U+0085 and the other C1 controls), and `.env` is read back on `\n` only.
  - `/v1/health` answers `db unreachable` without the driver's text; disk
    errors answer in words ("the disk is full"), never with a server path.
  - The failed-login ceiling no longer locks everyone out: a paired
    browser (the dashboard's sign-in now sends its household token, or a
    live admin cookie) counts against its own ceiling (30 a window), which
    other hosts' failures never fill, and networks (an IPv6 /64, an IPv4
    address) that never failed share a small reserve. Wrong admin passwords are logged (the address, never
    the password). `/v1/alive` no longer carries the core's pid.
- **What to know.** Nothing to do; no migration. A script that read the
  core's snapshot without a credential now gets `401`.

#### Security: pairing proof v2, chat reads, music-mix claim key

- **What changed.** Three items of the 2026-11-22 security review (L9,
  L39, L40). The approval exchange a room device runs with a server it
  found by itself also binds its pairing token (`/v1/health` now says
  `pairing_proof: 2`); a 1.5.0 core still approves 1.4.0 devices, and a
  1.5.0 device still runs the old exchange with a 1.4.0 core. Chat reads
  (`GET /api/chat/threads/{id}/messages`, `GET /api/chat/drafts/{id}`)
  no longer return the device id of each message or draft version: each
  row says `mine` instead, for the id in the caller's own `X-Device-Id`
  header. Changing a person's own music-mix sliders from their phone or
  browser now needs that device's claim key (`X-Domovoi-Claim-Key`), as
  clearing their listening history does.
- **What to know.** A phone app that does not yet send `X-Device-Id` on
  those chat reads shows no "this phone" / "edited by you" marks until it
  does. A phone app that does not yet send its claim key on the music-mix
  change is refused with `claim_key_required` (an admin can still make
  the change); the web dashboard sends it already. A browser or phone
  that said "this is me" before claims had keys says it again once.

#### Security: the player relay, plugin update sources, offline kit packages

- **What changed.** Items of the 2026-11-23 security review on 1.5.0
  code. The core's player relay asks a station for uncompressed audio and
  refuses any compressed answer, reading raw bytes in small chunks (H2);
  a station has 15 seconds to start answering, a stalled stream ends
  after 30 seconds, and a stop ends a stalled stream at once (M4). A
  relay link presented by any address but the room's player's, or with a
  forwarding header, is refused without ending the room's stream, and
  the access log no longer holds it, nor do the open now-playing and
  queue reads or the play history (L23, L24); a relay is made only for
  a room with a music player, after the outbound check (L25). No raw
  internet address stays in a room's music queue: anything that adds one
  is refused or goes through the relay, and each room's queue is checked
  at core start, at every start of its player and when a group hands its
  queue to another room, an internet entry being moved onto the relay or
  removed; a queued station renews its relay link when it plays again,
  so it resumes after a restart (L20). Plugins installed from GitHub are
  pinned to their repository when the install is confirmed, and an
  update from the same address is held to that pin whichever download it
  uses (M6). Plugin
  update checks pin each plugin's GitHub repository by its numeric ids:
  a repository that moved, changed owner or was re-registered under the
  same name reads "the repository moved or changed owner" and offers no
  update, and the update's download is refused (M6). The update trust
  screen lists a changed publisher and any new permission; a check
  answer is dropped when the plugin was reinstalled from another repo
  (L36), and one unreadable answer no longer stops the other plugins'
  checks (L37). Installing from an offline kit stops when a package
  folder on the stick is a link or has a name apt doesn't use, and apt
  runs with unsigned sources refused (M12); the kit checker names
  links and unlisted folders, and Windows Setup refuses such a stick
  before it uses anything on it, naming what it found (links and
  junctions, entries kit.json doesn't account for, an odd package
  folder name; only the system's own files, and its own folders at a
  drive's top, are let be); Whisper's files come off a stick only by
  name (L39). Windows Setup deletes its copy of the house identity
  backup once the restore is recorded (L42).
- **What to know.** The first update check after upgrading pins each
  plugin's repository as it is then, in the database (migration V081);
  pins a 1.5.0 test build kept in `~/.domovoi/plugin_repo_pins.json` are
  imported once and the file renamed `.imported`. A station queued before
  the upgrade is kept when the room's play history names it, else it is
  removed from the queue at the first start: play it again by name.
  A plugin whose repository really moved shows "the repository moved or
  changed owner": reinstall it from the new address to pin that one. A
  plugin card on Home runs as part of the dashboard, like plugin pages:
  "household-tier data only" is a rule for plugin authors, not a control
  (L38, now said in PLUGIN_DEVELOPMENT.md).

#### Security: photos, faces and room screens

- **What changed.** Findings of the 2026-11-23 security review on the photo
  and video work (H1, H4, M9, M10, M11 and the media lows).
- **Room screens.** The open status snapshot now says only which rooms
  show photo results (`{room: results id}`); what was said, captions,
  names, dates and paths come from the device-read
  `GET /v1/admin/room-media/{room_id}`. A room screen's thumbnail token
  works only while its results are on the screen, is answered `no-store`
  and is blanked in the log.
- **Nightly face re-group** runs in a short-lived child process at low
  priority whose maths library is held to one thread (set before numpy
  loads, so no helper package is needed), a blocked neighbour search, at
  most 20,000 faces a night, pausing for voice; the night is marked done
  before it starts.
- **Forget my face.** A phone's claim must be older than the person's
  oldest confirmed face (else admin); moving someone's face to another
  person, and naming, merging, splitting or confirming in a hidden group,
  are admin. Admins can list and undo forgotten faces
  (`GET` / `DELETE /api/faces/denylist`). Forgetting a face, and faces
  off, strip chat replies' person results; deleting a person un-names
  their faces.
- **Missing is not deleted.** A file the hourly look doesn't see is marked
  missing (V080) and deleted only after three complete looks and a day
  (two weeks for a mass loss). An empty mount point, an unreadable folder
  or the file cap never deletes analysis, face confirmations or names. A
  file only touched keeps its results; a move across libraries is matched.
- **Smaller.** The face stage skips photos over 80 MiB and HEIC/HEIF/TIFF;
  library reads run in a worker thread; only regular files are
  catalogued; library videos keep to a container and codec allow-list;
  a video's faces pass and transcript have their own time budget; a cloud
  or off-network vision model skips library work; "Rescan" is admin; an
  unrecognized voice gets the same refusal for any household name; an
  edge-of-calendar EXIF date or a non-UTF-8 file name no longer fails.
- SECURITY_PRIVACY.md ("Photos and videos", "Faces and people", "The room
  display"), API_REFERENCE.md, PHOTOS_AND_VIDEOS.md.

#### Fixes from the code scan

- **What changed.** GitHub's code scanning (CodeQL) flagged these; each
  is fixed with a test, and nothing a household does changes.
  - The text patterns that clean up speech and list names take time in
    proportion to the text, however it's written.
  - The download routes for room sounds, satellite code and wake-word
    models serve only files inside their own folders, checked before a
    file is opened.
  - The places and face-model statuses say why a download failed in
    fixed, plain words ("the size didn't match", "the checksum didn't
    match", "the server answered 503"); the full error goes to the log.
  - `GET /v1/admin/hardware` (the Models page's hardware and speech
    status) needs a household credential once the server is set up: the
    household token, an admin sign-in or the dashboard's cookie.
  - A failed save of the speech-recognition setting
    (`POST /v1/admin/stt-engine`) answers "Couldn't save the speech
    settings." and logs the error itself.
- **What to know.** Nothing to do; no migration. A script that reads
  `/v1/admin/hardware` without the household token gets `401` after
  setup. A script that matched the old status text ("HTTP 503",
  "checksum mismatch: …") in `fetch_error` needs the new wording.

#### OpenSSF Best Practices: the passing badge

- **What changed.** The project holds the OpenSSF Best Practices passing
  badge, and the README shows it next to the OpenSSF Scorecard badge.
- **What to know.** Nothing to do; nothing in Domovoi itself changed.

### Android and iPhone

#### Chat from away in the phone apps

- **What changed.** The Android and iPhone apps chat with the house from
  away, over the house's away onion ("Chat from away", above): offered at
  home right after pairing and when someone claims the phone, and in
  Settings → Chat & AI → Chat. Tor is Arti, built into each app from the
  repository's new `native/domovoi-tor` crate, and runs only while Chat is
  open away from home. Both apps' chat also gains a failed send marked
  under its message ("Not sent. Tap to retry"), the house's "AI is off"
  notice at the top of a chat, and Yes / No buttons under a reply that
  asks and waits (`stats.yes_no` and `stats.expect_followup` both true);
  away, a "May I look this up online?" card says lookups work at home
  instead of offering its buttons, and "getting ready" counts down the
  house's `seconds_left`. Phone-side only: nothing on the server changed.
- **What to know.** The app builds now download the Tor library: Gradle
  fetches `libdomovoi_tor.so` for each ABI and SwiftPM the
  `DomovoiTor.xcframework` zip from the domovoi-models release
  `domovoi-tor-arti-0.48.0`, and each stops on any SHA-256 other than the
  one the repository records (`android/native/domovoi-tor/SHA256SUMS`,
  `ios/Vendor/domovoi-tor/Package.swift`). An offline Android build takes a
  local build of the crate instead (`-Pdomovoi.tor.fromSource`, after
  `native/domovoi-tor/build-android.sh`), as F-Droid does. LICENSES.md
  lists Arti, the crates inside it and Bouncy Castle; INTERNET.md lists
  the phones' Tor connection. The apps ship separately.

#### Phones: room media and update notices

- **Room media on the phones.** A phone in room mode shows what the room
  is playing on its screen, the same as other room displays (Android and
  iPhone).
- **Update notices on the phones.** Home on the Android and iPhone apps
  says when a new signed Domovoi release is available, worded the same as
  the dashboard. For now every phone gets the household row ("An admin
  can install it."); the update itself is started from the dashboard.
- **Photos sent to a phone** arrive under the chat's own title, no
  longer prefixed with "Help: ".

## 2026-11-24 — 1.4.1

Version 1.4.1: the server, the Windows Setup (1.4.1, with the Windows
satellite Setup beside it), the Mac server's installer and, released with
it under its own version, the Android app 1.4.1 (docs/CONTRIBUTING.md,
"Releasing"): phones get Friend Houses' messages and shared lists,
printing a file attached in a chat, and the "internet: ask first" chip. It
follows 1.4.0 (2026-11-20) and holds every entry between this heading and
"1.4.0", gathered here under one heading by area (each was written as
"1.4.1 (unreleased)"). The plain-language summary is
`docs/release/v1.4.1.md`.

What a household notices:

* **Chat finds answers on the web** when the offline library has nothing
  relevant, and sources that don't fit the question are left out.
* **Weather answers are back,** for the new **Home location** in Settings
  → Household; holiday questions ("how many days until New Year's Day")
  are answered offline.
* **Voice:** a chime before announcements and broadcasts; yes/no
  questions that sound like questions; a spoken question no longer waits
  behind a bedtime story, a memory pass or a news briefing; "my name is …"
  again replaces a short room sample, and only that person can answer
  "Was that you?".
* **Music** no longer goes silent after a question, and Up next keeps the
  songs a jump passed.
* **Friend Houses** is open to the whole household (messages and shared
  lists; friends themselves stay with the admin), sends a message by
  voice ("send the Bassetts a message saying …"), and says messages held
  for quiet hours when they end.
* **"Print this"** prints a picture or file attached to a chat.
* **Rooms:** an XVF3800 satellite gets admin-only microphone presets; a
  room set up for another server is listed with what to do.
* **The dashboard:** a new plugin's page appears without a reload, every
  confirmation is a dialog inside the page, the Version card refreshes
  after a restart, and Settings search finds every setting.
* **Plugins:** a slow start no longer switches a plugin off, and a
  refused install names the clashing packages. SDK 1.12 and 1.13 (the
  Home location, raw streams).
* **The server:** a busy machine no longer restarts the core; bigger
  servers answer more than one AI request at once; updates remove
  packages Domovoi no longer uses.
* **Security:** tighter checks and limits across sign-in, rooms and
  satellites, Friend Houses, feeds, downloads, plugins and the
  dashboard's live connections.

**Migration V072**, run by the update: a partial index on the listens
from phones and browsers, so the new house-wide daily cap is counted
without reading the whole table. Nothing to do.

By hand, after updating:

* **Update the phone app** (Android 1.4.1) for Friend Houses on the phone,
  printing a file attached in a chat, the "internet: ask first" chip and
  the draft changes view's gap and screen-reader cues. Older apps keep
  working without them.
* **Upgrade each room** (Settings → Household → Rooms → the room's
  **Overview** tab → **Upgrade satellite**): the satellite code changed.
  It brings the server checks' deadlines and limits, music that won't
  play reported to the server (and counted as playing only once sound
  arrives), approvals and pushed wake-word names handled more strictly,
  and, on an XVF3800 satellite, the **Microphone DSP** block. A room on
  older software keeps working.
* **Home location:** if Settings → Household → **Home location** asks you
  to pick your town (an old Local news location that names more than
  one), pick it; with none set, set one for a local weather answer.
* **Plugins that ask for SDK 1.12 or 1.13** install only on this release:
  update Domovoi first. Plugin authors: compile a plugin's lock with
  `pip-compile -c requirements-linux-py314.lock`.

Once, by itself, during the update: the AI model service restarts (to
answer more than one request on a server with the memory), the bundled
search service restarts (for the new weather source), and on a server
with wake-word training turned on the trainer image is rebuilt (about
4 GB more to download).

Also in this release, without an entry of its own: music lists load
smaller copies of each cover picture (`?size=` on the cover address)
instead of the picture inside the file; in the Android app, controls
that only work on the dashboard say so plainly, an admin refusal is said
in plain words, and the AndroidX and kotlinx.serialization libraries are
newer.

### Highlights

- Friend Houses is open to everyone in the household, by voice too.
- Voice ID learns better from short samples.
- Music keeps playing after you ask a question.

### Chat, lookups, weather and the Home location

- Holiday questions work offline: "how many days until New Year's Day",
  "when is Thanksgiving", "what day is Easter next year" answer with the
  date and the day count. The built-in table covers the common public
  holidays and observances of the US, Canada, the UK, Ireland, Australia
  and New Zealand, plus Easter and the days counted from it, and uses the
  country of the Home location (the US when none is set). "This year" for
  a holiday that already passed says how many days ago it was.
- **News feed discovery** reads only the first 256 KB of a page, scans
  it in a worker thread and in time that grows only with its length.

#### Home location, in Settings → Household

- **What changed.** The household's town has its own place: Settings →
  Household → **Home location**, one field where you start typing and pick
  your town from a list ("Denver, Colorado, US"). Weather answers and local
  news use it. The list comes with Domovoi (GeoNames, CC BY 4.0), so what
  you type never leaves the house. It replaces **Local news location** in
  Settings → System → Advanced → News, which is gone.
- **Carried over once.** On the first start of 1.4.1, the text you had in
  Local news location becomes your Home location. When it clearly names one
  town, that town is picked for you. When it doesn't ("Springfield": there
  are several), the text is kept and the field asks you to pick your town
  from the list; until then weather and news use the text as before. With
  nothing there, Home location starts empty.
- **What to know.** Only an admin can change it; every household device can
  see it. Plugins: `core_config.news_location` still works and is now the
  Home location's name; the whole place, coordinates included, is
  `sdk.household.home_location()` (SDK 1.13,
  [PLUGIN_DEVELOPMENT.md](PLUGIN_DEVELOPMENT.md)).

#### Weather answers are back

- **What changed.** "What's the weather today?" now has your server's own
  search service look up your place with Open-Meteo (free for personal,
  non-commercial use; data CC BY 4.0), or wttr.in when Open-Meteo has no
  answer, and answers with the current temperature and conditions (in
  Fahrenheit for a US place). The place is the
  **Home location** in Settings → Household (above). With
  Settings > Privacy > Internet on "always", Domovoi no longer asks "want me
  to check?" first. With no place set it says where to set it. If the
  weather sources return nothing, it falls back to a general web search as
  before. It used to find encyclopedia pages and say it had no real-time
  information.
- **What to know.** Set your Home location to get a local answer. The bundled search service restarts once on update to pick
  up the new weather source. An installed weather plugin takes over
  weather questions and core steps aside.

#### Chat lookups reach the web

- **What changed.** A chat lookup with the internet allowed now reaches
  web search when the offline library has nothing relevant. Before, the
  library's first three results, related or not, filled every slot, so the
  web was never asked and the reply was "I couldn't find that in what I
  looked up."
- **What changed.** Every lookup source's results pass a relevance check
  before they are read or cited. A plugin source's 0–1 `score` decides it
  (under 0.3 is dropped; 0 means no score). Otherwise the title and snippet
  must share the question's key words. A reply that couldn't find the
  answer lists no sources.
- **What changed.** Questions about businesses, opening hours, "near me",
  news, weather and prices go to web sources first and skip the offline
  library. "Near me" and "local" are searched with the Home location.
  With the internet set to "never", such a question gets "I need the
  internet for that" instead of an unrelated library answer.
- **What changed.** When the first lookup doesn't answer the question and
  the chat allows the internet, the chat runs one more lookup with web
  sources only. A short follow-up such as "how about now?" after a lookup
  repeats that lookup.
- **What changed.** The dashboard chat's internet chip says "internet:
  ask first" when Domovoi asks before going online. "internet off" now
  means the household's internet answer is "never".
- **For plugin authors.** `LookupHit.score` is a 0–1 relevance for plugin
  sources; `POST /v1/phone/lookup` takes an optional `web_only`.

### Voice

- Spoken yes/no questions sound like questions: each one ends in its own
  sentence that starts with "Should I", "Want me to" or "Do you want"
  ("Should I delete your camping list?", "That's 2 pages to the office
  printer. Should I print it?"), so the speech voice no longer reads them
  flat as statements. Plugins should word theirs the same way
  (docs/PLUGIN_DEVELOPMENT.md, section 4.8).
- A spoken "Should I remember that?" offer no longer rides on the answer
  to a question. It comes after a remark or a chat, at most once a day per
  person, and never for something Domovoi already knows (your name, a
  fact it remembers). A one-word "yes" to it now saves the fact. A plain
  fact question from someone Domovoi recognizes gets the same prompt as
  anyone's; their remembered facts go in only when the question is about
  them.
- Spoken suggestions (meals, restaurants, gifts, music, things to do) for
  someone Domovoi recognizes use their remembered tastes and diet again;
  plain fact questions still don't. Remembered allergies and diets are
  never cut when a profile is long. After a food suggestion, when someone
  in the house has a remembered allergy or diet, Domovoi adds one line: to
  a voice it doesn't recognize, that nobody's allergies were taken into
  account (naming no one and no allergy); to someone it knows, what the
  others need ("Heads up: not all of these are peanut-free."), naming no
  one.
- **Voice goes first with the house's AI model**: a bedtime story being
  written, a memory pass or a news briefing stops when a room hears its
  wake word and carries on after the answer, and a typed chat reply or a
  chat title waits for a spoken answer in progress, so a question asked
  out loud no longer waits behind them.
- **The list of a person's voice samples now needs a household device**, like the
  rest of their People page.

#### A chime before announcements and broadcasts

A room now plays a short two-note chime before an announcement or a
broadcast speaks, so people catch the first words. That covers "tell the
kitchen dinner is ready", Broadcast, timers and reminders, and plugin
announcements; normal answers never get it. It plays on every kind of room
(Raspberry Pi, spare PC, phone in room mode) with no update on the room.
To turn it off, untick "Chime before announcements" in Settings, Voice &
speech (`announce_chime_enabled`).

#### "My name is …" again replaces a short room sample

Saying "my name is …" again in a room that doesn't recognize your voice,
and answering yes to "Is that you?", now replaces your old short sample for
that room instead of adding a second one beside it. It asks you to count to
ten first, and your old sample stays unless the new recording holds more of
your voice. Your samples from other rooms, and other people's, are never
touched. A room that already has a good (4 seconds or longer) sample of you
still adds, as before. The API docs also gave the wrong default for the
voice match threshold: it is 0.58, not 0.75.

A short room sample no longer stands in for your whole voice in that room.
Before, if a room had any sample of you, even a one-second clip, you were
judged against that room's samples alone. Now that only happens when one of
them holds at least 4 seconds of speech; otherwise all your samples count,
so a good sample from another room still helps you be recognized. A room
with only short samples of you also learns again: it may ask "By the way,
was that you?" when it nearly recognized you, and after three clear
recognitions in a row it replaces the short sample, but only with a
recording that holds more of your voice. A good sample is never changed.

"Was that you?" can now only be answered by that person. The voice that
says yes must sound at least about as much like them as the voice the
question was about, and not like anyone else in the house. Otherwise
nothing is saved and Domovoi says it will ask them itself next time. A bare
"yes" is often too short to tell whose voice it is, so say "yes, that was
me" instead.

### Friend Houses

- Friend Houses: the page is open to everyone in the household. Messages
  and Shared lists (taking, declining and stopping a shared list with an
  existing friend) need only the household's paired browser or phone;
  starting a share stays with the admin. Requests, friend files, this
  house, the friends list and blocking sit in a "Friends and connections"
  section at the bottom that asks for the admin sign-in when opened.
- Friend Houses by voice: "send the Bassetts a message saying …", "text
  the Bassetts …", "let the Bassetts know that …" and "ask the Bassetts …"
  now send a message (the last three only when the name is a friend house,
  so "ask Google" and "let me know" are untouched), and the read-back is
  "Your message to the Bassetts says: …. Should I send it?"
- Friend Houses: a friend set to "say who it's from" or "read aloud" now
  shows, during quiet hours, when new messages will be said (or that only
  some rooms are quiet), and a message that wasn't said because of quiet
  hours is marked "held for quiet hours" in Messages.
- Friend Houses: messages that came during quiet hours are said in each
  room when its own quiet hours end, if they are still unread (once per
  room); Home's "needs attention" counts unread Friend Houses messages and
  links to them; and the Friend Houses page now starts with Messages.
- Friend Houses: messages from a friend that arrive within a minute of
  the last one read aloud are no longer left to the inbox: they are said
  together when the minute is up ("Another message from …", or "3 more
  messages from …" with up to three read aloud), still unread only.
- Friend Houses: a friend's messages and names read aloud stay out of the
  chat model's history, and "double check that" declines such a reply.
- **"Say that again" after a friend house's message or a shared list's
  items** repeats them without adding them to the conversation the AI
  model reads or to what the memory pass looks at; "double check that"
  still declines them.
- Friend Houses: wake phrases are taken out of a friend's text more
  loosely, after the speech cleaner, and from the whole sentence read
  aloud (messages and shared lists).
- **Friend Houses read-outs** also leave out words that sound like a wake
  word when the house says them, not only ones spelled like it, and the
  stock wake words' names on their own.
- Friend Houses: a friend request broken off partway counts as a try on
  the friend file; the file closes after three, and the asking house stops
  retrying on its own after one (the request says to withdraw it and try
  again).
- Friend Houses: the check that pings friends has one deadline per ping,
  and each stage of the retry loop has a deadline, so one friend can't
  hold up the others.
- Friend Houses: a list offer from a house that was removed is dropped with
  it, and one from a removed or blocked house can't be accepted. A friend
  file's tries are counted before the nonce goes out, and its pairing
  budget is its own. Frames that ask nothing, pongs answered while waiting
  and closing a session are bounded, as is a send's own delivery try.
  Replies that name one of a friend's list items, or a friend house, are
  filtered as a whole sentence and kept as a stand-in in the chat history,
  and shared text is cut before it is filtered.

#### Friend Houses: tighter limits

- **Friend Houses waits for an admin after a reset.** If the admin
  password is reset (`--reset-admin`), phones and the dashboard can't read
  or send friend messages, see the friend list or use shared lists until
  someone signs in as admin again.
- Friend Houses writes Tor's config and key files through a fresh,
  exclusively created temp file, and a key file with an unexpected name
  is ignored instead of stopping the update.
- The Friend Houses listener closes the oldest connection that hasn't
  finished its handshake when its slots fill up, and closes a connection
  that sends far more pings than a house ever does.
- The Friend Houses firewall drops every IPv6 packet from its network
  (the network has no IPv6), and its state file says `ipv6=absent` where
  `ip6tables` isn't installed.
- With the internet answer "never", Friend Houses stops Tor before it
  reads the database, so a database outage can't keep it running.
- Shared lists: an offer withdrawn before it was accepted is forgotten,
  and old applied changes are pruned by count. When a friend's edit to an
  item wins, the item shows as from a friend house, not as the household
  member who first added it.
- **Removing or blocking a friend stops sharing lists with that house.**
  Each house keeps its own copy as an ordinary list, and messages or list
  changes still waiting to go to that house are dropped, so nothing goes
  out if you become friends again later.
- New-friend and shared-list announcements that no room heard (no room
  connected, or all quiet or busy) wait and are tried again.
- Docs: the friend list's 4-digit code is readable by household phones;
  only marking it verified needs an admin.

### Music, radio and podcasts

- **Up next keeps the songs a jump or a move passed**: on a long room queue
  only songs the room was heard playing are trimmed after a jump, and the
  200-song ceiling behind the current song no longer takes them.
- A guest's "play this one" on a room that stopped in the meantime is
  refused, so a guest never starts a stopped room.
- A room's queue looks up the songs it can't place by path in one query
  instead of one per entry, and a guest's queue and Up next reads leave out
  the "why this song?" text, which comes from a listener's history.
- The privacy page no longer says the room-queue blocks stop a device that
  calls the core directly: the dashboard checks them, the core doesn't.
- Listens posted by phones and browsers have a house-wide daily cap beside
  the per-device one.
- The podcast list shows a feed URL without its query or user info (where
  a private feed keeps its token) to a caller without the household token,
  and podcast log lines leave them out too.
- Radio 1.5.2: a failed station-directory search no longer logs what was
  searched, and the log scrub blanks those search words in the directory's
  URLs; a now-playing poll has a whole-poll deadline, so a station that
  sends a byte now and then can't stall polling for every station.
- Radio 1.5.3 (SDK 1.13.1): station streams, for the song sampler and the
  browser player alike, are asked for uncompressed and read exactly as
  sent; a station that answers compressed is refused. Model, voice,
  lyrics, font and plugin downloads read their bodies the same way. New
  for plugins: `net_safety.open_raw_stream` and `iter_raw`.

#### Music no longer goes silent after a question

- **What changed.** Music no longer goes silent after a question while it
  plays. A room could end a voice turn with the dashboard saying "playing"
  and nothing coming out of the speaker, and "play" didn't bring it back.
  Now every turn brings the music back, including one the satellite
  drops (nothing was said, it heard its own reply, it was too noisy). A
  room whose satellite can't play the stream says "paused" on the
  dashboard instead of "playing", and "play" there starts the satellite's
  player again. A satellite that loses its connection to the server during
  a question gets its music back once it reconnects.
- **Satellites.** Update the satellites as well: they now tell the server
  when music they were sent will not play, and count music as playing only
  once sound actually arrives from the stream (a stream that connects and
  sends nothing is given up on after 4 seconds instead of being counted as
  playing).

### Files, documents, printing, scans and video

- **Files → Download is the browser's own download.** The page asks the
  server for a one-use link that lasts a minute, then the browser saves
  the file with its usual progress, instead of the page holding the whole
  file in memory first. A folder's zip streams as it is built, and a
  paired phone or browser can download a whole folder without the admin
  password (up to 5000 files), the same as one file. A refused download
  says what to do (pair this browser) instead of showing "401".
- **"Download as Word" for Markdown and text files** is built in the same
  short-lived, time-limited process as the Word copy of a formatted
  document, and its line limit counts every kind of line break.
- **The sheet editor's grid read and the sheet export** run in the sheets
  worker, not on the dashboard's main loop, and a .csv's grid is read from
  its first 8 MB.
- The Documents editor runs on Tiptap 3 (3.33.1, was 2.27.3). Documents,
  saving and co-editing work as before; the accepted Tiptap advisory
  (GHSA-cp6q-959q-f8rh) is fixed in this version, so its exception is gone.
  A span nested in a coloured span now keeps both styles when pasted.
- The co-editing socket reads its credential again every 30 s, like the
  live-state socket: a rotated token or a sign-out ends it.
- A chat draft's changes view on the dashboard leaves a paragraph gap
  between a long removed passage and the added text after it, so the old
  last word no longer runs into the new first word.
- **Printer discovery on a Mac install** counts only the Mac's own home
  network as home, and never dials the Mac itself through the VM's
  networks.
- **Printer discovery reads network answers within limits**: a bounded
  amount of work per answer, at most 32 answers kept from any one
  address, and answers from outside the home network dropped.
- **Video poster frames**: every spelling of one file's path shares one
  cached poster, and the frame is made at low priority, at most two at a
  time, ended at its time limit.
- **Video in chat reads the helper programs' output within limits**: the
  upload check asks only for the fields it uses, the scene scan stops
  reading its log at a cap, and a job's frame grabs have an overall time
  budget.
- **Scan reading**: a page is saved only while the scan still has the
  bytes it was read from, the read, summary and text of a scan whose file
  changed since answer 404 as the by-path lookup already did, and asking
  for a read of a file over the 1 GB limit is refused before the file is
  hashed (an unchanged file is not hashed again).

#### "Print this" works on a picture or file in a chat

Attach a picture or a document to a chat and say "print this" (or "print
it", "can you print this please?"): Domovoi now opens the Print dialog on
that attachment instead of the chat model answering that it can't print.
With both a draft and an attachment in the chat, the one you attached with
that message is printed, otherwise the newer of the two. The chat model is
also told that printing is Domovoi's job. The phone apps show this card
once they update.

### Rooms and satellites

- A room device set up for a different Domovoi server (another house, or
  this one before it was reinstalled) used to only blink "no server". Its
  address is now listed under Settings → Rooms, with the advice to set it
  up again for this server. The room still trusts only its own server.
- **A room's satellite settings** (how its microphone listens, among
  others) can be changed only once an admin password exists, like
  recording a wake word; before setup and after `--reset-admin` saving
  them asks for the admin setup first.
- **A satellite's check of a server has one deadline for the whole answer**,
  status line and headers included, and at most 8 addresses of a server
  name are tried. This ships with the satellite code update.
- Room devices looking for every house count a server only when its
  identity proof is bound to the address they dialled, and the server
  signs the approval-proof form only bound to one.
- With strict satellite pairing turned off, a first-use pairing token for a
  room is refused while that room's satellite is connected; once it has
  disconnected, pairing works as before.
- The core's per-room admin routes check the room id, as the dashboard's
  already did. A room paired under an older id (capitals, spaces) can now
  be removed from the dashboard instead of answering 422.
- The satellite and drop-in sockets check the room id before anything
  else, and refused requests are logged with the path quoted.
- A satellite plugged in for USB adoption is listed only with a well-formed
  device id. A satellite's log names a server that cannot prove an
  approval, with the advice to type its address, only when that server
  proved its identity at that address.
- Satellite approvals: one network address can hold at most eight of the
  32 waiting requests.
- The open status snapshot lists which rooms have microphone presets, not
  their state; the state is read on the admin tier. Microphone markers
  are cut before escaping and escape invisible and direction characters,
  and very large numbers in a satellite's preset report are dropped.
- Resetting a room's pairing, or removing the room, closes its satellite's
  live connection; a device that is still wanted reconnects and is checked
  again.

#### Microphone presets for XVF3800 satellites

- **What changed.** Signed in as admin, an XVF3800 satellite's Settings tab
  has a **Microphone DSP** block: factory settings or presets B, C and D for
  noisy rooms, the values the array read back, and a **Mark** field that
  stamps a note into the satellite's and the server's logs. Runtime only;
  nothing is saved to the array.
- **What to do.** Press **Upgrade satellite** on each XVF3800 satellite once
  the server runs 1.4.1; the block appears after it reconnects. Other
  satellites don't show it.

#### Room names are checked more strictly when a satellite connects

- **What changed.** Room names are checked more strictly when a satellite
  connects: lowercase letters, digits, `_` and `-`, up to 32 characters,
  starting with a letter or digit. The dashboard's room addresses take the
  same rule.
- **What to know.** Nothing to do. Every way of setting up a room already
  makes names like these.

### The dashboard

- **The dashboard logs it** if it can't keep its port-80 permission away
  from the programs it starts.

#### Dashboard update fixes

- **What changed.** Restarting the server for an update no longer makes
  open dashboard tabs say "plugins changed — reload to get the new pages"
  when no plugin changed; only a real upgrade of a plugin the tab already
  runs asks for a reload.
- **What changed.** Every confirmation and name prompt in the dashboard
  (update, restart, delete, remove, rename and the rest) is now a dialog
  inside the page. Some embedded browsers and phone web views dismissed the
  browser's own pop-ups unseen, so pressing "Update Domovoi" did nothing.
- **What changed.** The Version card in Settings → About & updates reads
  the server again after it restarts, so it shows the new version and a
  fresh update check without a manual reload.

#### Settings search finds every setting

- **What changed.** Searching Settings for a word like "news", "town" or
  "weather" now finds the Home location. The search also looks at each
  setting's group, its help text and a few extra words it can be known by,
  shows more results, and tries again if the list of settings was not ready
  the first time you typed.
- **What to know.** Nothing to do.

### Plugins

- **Installing a plugin from GitHub** refuses a branch or tag name with
  empty or `.`/`..` parts, so the download always comes from the
  repository shown on the install screen.
- A plugin installed from GitHub is downloaded from `api.github.com` and
  `codeload.github.com` only, redirects included. The install screen's
  trust statement from the server now also says that a plugin's dashboard
  pages run in every household browser that opens them.
- The open plugin list and manifest say only that a plugin's server web
  module failed to load; the error text is shown to an admin.

#### A slow start no longer switches a plugin off

- **What changed.** A plugin that took a long time to load on a busy
  start (right after installing several plugins and restarting, say) was
  shown as "load error" and disabled, and you had to turn it on again by
  hand. It now stays on and shows a small "loaded slowly" note on its
  card. The wait is judged on the work the plugin itself did, not on how
  busy the computer was. Real faults still switch a plugin off.
- **Radio 1.5.1.** The Plugins page and Radio's own help no longer name
  the online song-identification service; they just say "an online
  song-identification service".

#### A new plugin's page shows up without a restart or reload

Installing or enabling a plugin from the Plugins page now adds its page and
menu item to the dashboard right away, in every open tab. Nothing needs a
restart, and no reload either. Before, the menu stayed as it was until the
page was reloaded. An upgrade of a plugin whose page a tab already runs
still asks for a reload (and a restart when its server side changed), as
before.

#### A refused plugin install says which package clashes

- **What changed.** When a plugin is refused because its requirements would
  change a package Domovoi already uses, the Plugins page now names each
  package ("certifi: the plugin wants 2026.6.17, Domovoi has 2026.10.23",
  up to five, then "and N more") and says to ask the plugin's publisher for
  a version built for this Domovoi. It used to give only a general sentence.
- **What to know.** Nothing to do. Plugin authors: compile the lock with
  `pip-compile -c requirements-linux-py314.lock`
  ([PLUGIN_DEVELOPMENT.md](PLUGIN_DEVELOPMENT.md)).

### The server and updates

- **The AI models answer more than one request at once on bigger
  servers**: two with 24 GB of memory, three with 48 GB, four with NVIDIA
  GPUs that have room, one below 24 GB as before. Each extra one takes
  about 1.2 GB of memory (about twice that with an 8192-token routing
  window; a server without the room stays a step lower). It takes effect
  at the next update, which restarts the model service once.
- **The Windows update copies the downloaded Setup more strictly**: each
  file is opened without following a link and checked to be the file it
  names, and a refused update removes every file it copied.

#### A busy machine no longer restarts the core

- **What changed.** The core no longer restarts itself when the database
  is slow to answer because the machine is busy; it still restarts when
  the core itself is stuck. When the database probe gets no answer, the
  core now asks again on a separate connection of its own: only if that
  one answers does the miss count toward a restart. The core log says
  when the database itself was slow, and a stall report now includes the
  machine's I/O and memory pressure and load average on Linux.

#### Updates remove more packages Domovoi no longer uses

- **What changed.** A Linux, Windows or Mac server set up before
  2026-10-15 still carries Python packages Domovoi stopped using then:
  mutagen, python-mpd2, lameenc, librosa (with soxr, soundfile, numba,
  llvmlite, lazy-loader, pooch, scikit-learn, joblib, threadpoolctl) and
  PyAV (`av`). The update now uninstalls them, as it already did for
  piper-tts, edge-tts and torch, even when the update itself changes no
  dependency (once, the first time the list grows).
- **What to know.** Nothing to do. The update's result
  (`last-result.json`) has a `drop-retired-packages` step naming what went;
  a server that never had them gets no step.

#### The wake-word trainer image moves to torch 2.14

The trainer image's pinned packages had known security advisories (torch
2.4.1, pillow, urllib3, requests, certifi, brotli and others). Its base is
now `pytorch/pytorch:2.14.1-cuda12.6-cudnn9-runtime` (by digest) and every
pinned package is at a version with no open advisory; the advisory check
now fails CI on the trainer's locks too. On a server that turned wake-word
training on, the next update rebuilds the image once: about 4 GB more to
download. It is still a CUDA 12 image (12.6, was 12.4). Nothing changes
in how training is used.

### Security and limits

- Feed and page fetches have a deadline for the whole answer, not just per
  read. The privacy page notes that a global IPv6 address of the server or
  a neighbour counts as public for outbound fetches.
- The podcast feed head scan stays linear with many stray closing tags,
  and the whole-fetch deadline is checked after every read.
- The core caps a WebSocket message at 4 MiB (or a little over the request
  body limit, when that is set higher) instead of uvicorn's 16 MiB.
- Add by link: callers without a household credential have their own cap
  of links waiting, and their duplicate key is derived from the link. The
  title and key are capped in length.
- The realtime acquisitions push carries the same redacted rows a
  household device reads (no requester, a fixed error sentence).

#### Tighter checks on recording, live state and satellite setup

- **Recording wake-word clips needs the admin sign-in.** Starting a
  wake-word recording take now needs an admin, also before setup and after
  `--reset-admin` (it answers 501 until someone signs in), like a drop-in.
- **The dashboard's live updates check where they come from, and keep
  checking.** The live-state connection accepts the dashboard's sign-in
  cookie only from the dashboard's own page, and it ends within about 30
  seconds of a sign-out or a household-token rotation.
- **Satellite hellos are bounded.** An oversized first message from a
  device is closed unread, the hardware address and kind a waiting device
  reports are stored only in their known shape, and at most 32 devices can
  wait for approval at once (a new one past that is asked to try again).
- **Satellites read a server's health answer within limits.** A room
  device looking for its server reads at most 64 KiB of each answer under
  one deadline, and a network search can no longer be held open by one
  slow host. This ships with the satellite code update.

#### Sign-in, room pairing and drop-in checks

- **Changing the admin password** checks the old password under the same
  backoff as the sign-in form: after a wrong old password, the next try
  waits (`429` with `Retry-After`).
- **The dashboard's log** quotes the request path in its "refused" lines,
  so a path can't start a new log line.
- **Security docs**: the admin idle hour is restarted by any successful
  admin write, including one that answers `"ok": false`; the house-wide
  sign-in ceiling and what it costs are described; the short address
  switch is listed among the admin-gated controls; and a hostile server
  that stays on the network can hold a device asking every house from
  answering until the server's address is typed in its setup portal.
- **Room approval** binds a room only to the device whose request the
  code was checked against: if another device took the request over in
  between, nothing is bound and the request stays waiting.
- **Settings → Rooms** no longer advises trusting an address a room
  dialled that isn't the server's own unless someone set a room up with
  it; otherwise it may be a relay.
- **Drop-in from a phone**: `phone_id` must be a device id (the shape the
  chat mic's voice turns already take) and may not name a connected room;
  anything else is closed with `bad_phone_id`. The open snapshot names a
  phone in a call `phone`, not by its device id.
- **Satellite hellos**: `synced_sha` is kept only when it is a short
  version label; anything else reads as unknown.
- **Satellites** (with the satellite code update): a device approved by
  asking every house remembers that server proves approvals, so its later
  hellos never carry its approval code; and a pushed wake word whose name
  isn't a wake-word name is ignored, as is such a name saved earlier (the
  configured word is used).

#### Queue, downloads, podcast and Word export hardening

- **Up next** trims only songs a room was heard playing. Jumping ahead in a
  long queue no longer lets the songs it passed be trimmed as played.
- **Radio**: the docs now say exactly what the stream redirect check
  covers. It judges the server's own request; the room's player makes its
  own. Nothing changed in how stations play.
- **Download queue**: `GET /v1/acquisitions` and `GET /api/acquisitions`
  stay open, but a caller who is not admin gets `requested_by` and
  `origin_ref` as `null` and `error` as a fixed sentence. An admin still
  reads the raw values.
- **Podcasts**: `GET /api/podcasts/positions/{episode_id}` is a device-tier
  read now, like the audiobook one. The episode list stays open, but
  `position_sec` is filled in only for a caller with a household
  credential.
- **Word export**: a Word copy of a Markdown or text file, and a chat
  draft's file, are built off the dashboard's main loop, and one longer
  than 20,000 lines is refused with `413`.

#### Feed and download reads are bounded more tightly

- The part of a podcast or news feed before its first item is read in one
  pass and capped at 256 KiB; a feed with a longer head is reported as too
  large, as an over-size feed already is.
- Outbound fetches accept no Content-Encoding or exactly one of gzip or
  deflate, always inflate it under the caller's byte cap, and refuse any
  other encoding; podcast episode downloads ask for an unencoded body.
- Plugin acquisitions get a time and size budget (Settings: `acquisition_max_seconds`,
  default 1 hour; `acquisition_max_bytes`, default 1 GiB; 0 turns one off). One over
  the budget ends as failed and its file is not kept. Adding by link without an
  admin session is limited to 10 waiting links at a time.

### Android

- **The phone app's speech-recognition libraries are rebuilt in CI** from
  their recorded recipe, weekly and whenever they change, and must match
  their committed checksums byte for byte.

## 2026-11-20 — 1.4.0

Version 1.4.0: the server, the Windows Setup (1.4.0, with the Windows
satellite Setup beside it), the Mac server's first installer
(`DomovoiSetup-mac.pkg`) and, released with it under its own version, the
Android app (docs/CONTRIBUTING.md, "Releasing"): phones learn Friend
Houses, the room display, more wake words in room mode, videos in chat,
"What does it say?" for scans, Word downloads and a radio station in a
room. It follows 1.3.0 (2026-11-16) and holds every entry between this
heading and "1.3.0", gathered here under one heading (each was written as
"1.4.0 (unreleased)"). The plain-language summary is
`docs/release/v1.4.0.md`.

What a household notices:

* **Friend Houses:** become friends with other Domovoi houses, send
  messages and share lists, house to house over Tor, with no server in
  between. Off until an admin turns it on.
* **Chat watches a short video** (up to 3 minutes) and answers questions
  about it; **"What does it say?"** reads a scanned letter on the server,
  sums it up and reads it aloud.
* **Rooms:** up to five wake words per room; "Domovoi" tuned to your own
  household's voices; a phone in room mode shows what its room plays and
  its timers and alarms; "stop" silences a ringing alarm before the
  music; a new room asks every Domovoi server and joins the one you typed
  its code into; a re-used SD card sets up again.
* **Music, radio and news:** Queue history (what Up next picked, and why);
  radio stations found by how you say them, and played in a room; music
  that no longer jumps back when a room's player restarts, and room
  players rebuilt once so they stop dying between songs; the news read
  story by story, with "tell me more about the second one".
* **The dashboard:** `domovoi.local` opens it without `:6369`; admins are
  signed out after an hour idle; the setup code is taken however a phone
  types it; Health updates on its own; an offline room no longer looks
  like it plays; a deleted song stops playing.
* **Files and printing:** documents download as Word or PDF; "network
  printers only" is said where you add a printer.
* **A Mac can be the server** (Apple silicon, macOS 26 or later).
* **Windows:** the tray can't get stuck on an old Setup, and Setup says
  what to do when it can't copy itself before a restart.
* **"Should I remember that?"** is said to you, in your own words.
* **Fewer "preview" labels:** only the USB stick for old computers is
  still one.
* **Plugins:** SDK 1.9 (speech in a room's voice), 1.10 (spoken names and
  choices) and 1.11 (live connections with phones and browsers).
* **Security:** the round 6 audit's fixes; OpenSSF Scorecard's
  vulnerability findings cleared (63 to 0), the parsers of outside input
  fuzzed (13 bugs fixed), a coverage report and hash-pinned installs in
  CI.

**Migrations V062–V071**, in order, all run by the update: V062 (room
approvals a device can check), V063 (several wake words per room, and
which word woke a turn), V064 (videos in chat), V065 (read scans), then
Friend Houses: V066 (the friend list), V067 (friend files and requests),
V068 (messages and per-friend alerts), V069 (shared lists), V070
(presence and blocking), V071 (one friend per onion address). Nothing to
do.

By hand, after updating:

* **Update the phone app** (Android 1.4.0) for Friend Houses, the room
  display, more wake words in room mode, videos in chat, "What does it
  say?", Word downloads and a radio station in a room. Older apps keep
  working without them.
* **Upgrade each room** (Settings → Household → Rooms → the room's
  **Overview** tab → Upgrade) to let it run more than one wake word and to
  get the Wi-Fi recovery and system-package fixes. A room on older
  software keeps working with its main word.
* **Windows installs:** the Linux part comes first, then the Windows part
  from the 1.4.0 Setup (the port-80 firewall rule for the short address and
  the tray's fixes arrive only with it): **Update Domovoi** on the
  dashboard's Version card (Settings → System → About & updates), or the
  tray's **Finish updating Domovoi...**.
* **Internet set to No:** the update can't install the scan reader's
  `tesseract-ocr` and `tesseract-ocr-eng`; install them by hand, or scans
  are read by the picture model alone (not at all with AI features off).
* **A dashboard unit you manage yourself (Linux):** give it
  `AmbientCapabilities=CAP_NET_BIND_SERVICE` and the same in
  `CapabilityBoundingSet=` for the short address; until then Settings says
  it is off.
* **`DOMOVOI_MANAGE_FH_FIREWALL=0`:** fence Friend Houses' Docker network
  yourself before turning it on (docs/LINUX_HOST.md, "Friend Houses'
  firewall"). Everyone else: the update installs and starts
  `domovoi-fh-firewall.service` by itself.
* **A port-forward that changes the core's port** (outside 16370 to 6370,
  say): list that `host:port` in `TRUSTED_HOSTS` so new rooms can check
  the server.
* **A printer on the server's own loopback,** added through
  `OUTBOUND_ALLOW_HOSTS`, now reads "isn't on the home network any more":
  remove it.
* **Plugins that ask for SDK 1.9, 1.10 or 1.11** install only on this
  release: update Domovoi first.
* **Mac:** the first time, macOS won't open `DomovoiSetup-mac.pkg`: System
  Settings → Privacy & Security → **Open Anyway** (right-click → Open no
  longer gets past it on macOS 26).

Also in this release, without an entry of its own: "who is this?", "who's
singing?" and "what am I listening to?" answer with the song playing
(in a group too) instead of asking the language model; on a phone's
browser a swipe on the now-playing visualizer, lyrics or equalizer panel
scrolls the sheet; the Mac Setup's removal page puts the result first,
with each step left to do in its own box with Copy and Open in Terminal,
and its port check waits out a connection still closing; setuptools moves
to 84.2.1, past two published advisories (GHSA-h35f-9h28-mq5c,
GHSA-xmj3-9gf7-h52w); the Android app away from home shows "Connecting
to …" then the phone's own media under "Away from home", instead of home
pages that could only spin; the docs were gone through end to end; and
every change now reaches `main` through a pull request that merges itself
once CI passes.

### Friend Houses: houses that are friends (V066–V071)

"Serverless messaging and friend system between households", in the
core. It is **off** until an admin turns it on in **Settings → Household
→ Friend Houses**; while it's off, nothing runs and nothing connects.

- **Becoming friends.** An admin makes a **friend file** (one line, valid
  for 1 to 30 days) and sends it to the other house however they like.
  The other house's admin uses it to ask, and nothing happens until an
  admin here accepts. Both houses then show the same 4-digit code:
  compare it by phone or in person to mark the friend verified. Every new
  friend is announced aloud in the rooms, so nobody is added quietly, and
  no change of trust is silent.
- **Messages.** One inbox for the house. Each friend's messages can stay
  in the inbox (the default), be announced with who it's from, or be read
  aloud; quiet hours stay quiet. A message waits until the friend's house
  confirms it has it, and shows "Not delivered" after a week. A
  conversation can be exported, and stays readable after a friend is
  removed.
- **By voice.** "Message the Smiths dinner's at six" is read back and
  sent only on "yes"; "any messages?" says how many and from whom, never
  the text; "read my messages" reads them, five at a time. Friends' names
  and words never go to the routing model.
- **Shared lists.** A household list can be shared with a friend house:
  each keeps its own copy, and the two keep each other up to date. A list
  a friend offers waits for an admin. Either house can stop sharing, and
  both keep their copy.
- **Presence and blocking.** A friend shows as online or not (the house
  only: nothing about people, rooms or activity). Blocking (admin) ends a
  friendship for good and moves this house to a new address.
- **Household phones.** With the household token, phones read the house
  inbox, send messages and see the friend list and shared lists; adding,
  removing, verifying, blocking and sharing stay with an admin. The phone
  apps do this once they are updated.
- **No server in between.** Houses reach each other over the Tor network,
  each through an onion service only its friends can find, so neither
  learns the other's address and no Coders Farm server is involved. Every
  connection is checked against the current friend list, and every
  message is signed by the house that sent it.
- **Fenced off from the home.** Tor runs in its own container,
  `domovoi-tor`, on its own Docker network, which
  `domovoi-fh-firewall.service` keeps away from the server's own services
  and the rest of the home network (every host kind: Linux, the Windows
  distro, the Mac's VM). The page warns, and Tor doesn't start, while the
  rules are missing. Setting the internet to No stops it.
- **What to know.** Migrations V066–V071 add its tables (empty until it is
  turned on). It needs the internet. Encryption is between houses, not
  between people: the admins and software of both houses can read what is
  stored there. Where using Tor is restricted, leave it off. Details:
  [SECURITY_PRIVACY.md](SECURITY_PRIVACY.md#friend-houses-house-to-house-off-by-default),
  [LINUX_HOST.md](LINUX_HOST.md#friend-houses-firewall).

### Friend Houses: the listener runs walled off in its own container

- **What changed.** The part of Friend Houses that answers other houses
  (the inbound listener) runs in its own container, `domovoi-fh-listener`,
  instead of as a process under the core's user. It has no network, a
  read-only root, no Linux capabilities, no environment and memory, process
  and CPU limits. It sees only its keys and the friend list, both read-only.
  The core builds the image itself and rebuilds it when the listener code
  changes or the image is 30 days old. The container guard expects it, and
  plugins can't use the name.
- **What to know.** Nothing to do. A house that already has Friend Houses on
  gets the new Tor settings (the listener's socket moves to
  `tor/run/listen/`) at the next check. If the image can't be built, the
  Friend Houses status says friends can't reach the house, and the core
  keeps trying. No migration.

### Videos in chat (dashboard)

- **What changed.** A home-server chat takes one short video a message
  (MP4, MOV or WebM, up to 3 minutes and 2 GiB) from the dashboard's
  paperclip. The server watches it in the background ("Watching your
  video… about 4 minutes left", with stop) while you keep chatting, then
  writes a short summary into the chat and answers questions about it from
  a transcript and descriptions of a few frames (always worded as what a
  frame "might show"). The video and every frame grab are deleted as soon
  as it has been watched; only the text stays, with the chat. It uses the
  chat's vision model and the server's speech-to-text: no new model or
  setting. Hidden when AI features are off. Not proactive: nothing is
  watched unless someone attaches it in a chat.
- **What to know.** One video is watched at a time in the house, at the
  lowest priority. Voice comes first: watching pauses from a room's wake
  word until the reply has been spoken, and a frame being described is
  dropped and asked again after the turn. It needs ffmpeg on the server
  (the dashboard offers no video without it). Migration **V064** adds
  `chat_video_jobs`, `chat_video_segments`, `chat_video_frames`. On a
  CPU-only server expect a few minutes per 3-minute clip, most of it the
  frame descriptions (measured on a development PC at the lowest priority, with other work running, for a 3-minute 1080p clip: the scene scan 0.6 s, the sound 0.3 s, each frame grab 0.15 s, and the speech model (small.en on the CPU) about 1.7 s per second of speech; a frame description with qwen3-vl:2b on a CPU is expected to take 10-30 s, not measured there); the estimate starts from a fixed guess and learns this
  server's speed from each finished video. The Android app offers it too
  once it is updated (the same routes, docs/API_REFERENCE.md, "Videos");
  the iPhone app doesn't yet.

### What does this scan say? (dashboard and voice)

- **What changed.** A scan saved to Documents → Scans is now read on the
  server: Tesseract reads the printed words, and a page it can't read well
  (handwriting, a photo) goes to the chat's vision model, worded as what
  the page "might say". The Scan sheet and the scan list in Settings →
  Printers & scanners show **What does it say?** once a scan is read (or
  while it's being read, with its progress): a short plain summary from
  the letter reader, and the full text on request. By voice, "scan this
  letter" → "Want me to tell you what it says?" → yes now answers, then
  offers to read all of it. A read scan is searchable like any document:
  Ask about this document, chat and "read me" work on it. With AI
  features off, printed pages are still read (OCR isn't AI); the picture
  model is skipped and there's no summary, only the text.
- **What to know.** The server needs `tesseract-ocr` and
  `tesseract-ocr-eng` (Apache-2.0, Ubuntu/Debian packages): a new install
  gets them, and an existing Linux, Windows or Mac server gets them at its
  next update or Restart (apply-update.sh's added packages; not under
  internet "never"). Until then a scan is read by the picture model alone,
  or not at all with AI off, and the button doesn't show. English only:
  Domovoi has no household language setting yet. One read at a time, at
  the lowest priority, pausing for voice like videos in chat. Migration
  **V065** adds `scan_reads` and `scan_read_pages`. Routes:
  `/api/scan/reads` (docs/API_REFERENCE.md §2.9). The phone apps don't
  show the button yet; the routes are ready for them.

### Security fixes: videos in chat, reading scans, Word downloads

Fixes from the round 6 security audit (DOC-7 to DOC-14, FE-11). Nothing to
do; a few limits are new.

- **Videos in chat: the 3-minute limit holds whatever the file says**
  (DOC-7). The length was the file header's claim, and every pass then
  decoded the whole file: a small WebM saying "one minute" and holding two
  hours could take gigabytes of memory. Each ffmpeg pass now reads at most
  the accepted length (plus two seconds), the sound is cut off at that
  size, and the scene list and speech pieces have ceilings.
- **Videos in chat: no picture over 8K, and the helpers are capped**
  (DOC-8). A video with a picture larger than 8K (7680 x 4320 either way
  up, no side over 8192, in any of its picture streams) is refused as a
  format chat doesn't take. ffprobe, ffmpeg and the scan reader's
  tesseract run with a memory cap (2 GiB, or a third of the server's
  memory, never under 1 GiB) on one decoding thread. Linux: the core's
  unit gets `OOMPolicy=continue` (from the next update), so a helper the
  kernel ends doesn't stop the core.
- **Videos in chat: Stop works at every step** (DOC-9), in a quiet house
  too, and ends an ffmpeg pass that is running.
- **Videos in chat: the file name is data too** (DOC-10). A model sees a
  video's name only inside the marked block, cut to letters, digits,
  spaces and `. - _ ( ) '` (the chat's replies name it the same way). A
  question in a chat with watched videos no longer offers lookups to the
  model; a typed "look up …" still works.
- **Videos in chat: staged uploads are bounded** (DOC-13). Free space is
  checked again as an upload streams (chunked ones included), the folder
  holds at most 6 GiB of videos and 6 staged and not sent (`507
  video_no_room`, with its own sentence), and an unsent video goes after
  an hour on a ten-minute timer, not only when the next upload comes.
- **Reading scans: the summary waits for voice; a read can be stopped**
  (DOC-11). "What does it say?" is made voice first, one at a time in the
  house, once per read however many ask, and a failed one isn't retried
  for five minutes. New: **Stop reading** on the dashboard's sheet (`POST
  /api/scan/reads/{id}/cancel`, device tier); a read still running 4 hours
  after it started ends (`scan_read_too_long`), and a scan file over 1 GB
  isn't read (`scan_too_large`). The answer by voice keeps its 20-second
  budget inside a page too. The phone apps don't have the Stop button yet.
- **Reading scans: the text belongs to the bytes** (DOC-12). A read copies
  the scan and reads that copy; a scan replaced after its read shows as not
  read, never with the old file's text; a link anywhere on the path inside
  Documents is refused.
- **Scan summaries show no links** (FE-11): link text in a letter is shown
  as words on the dashboard.
- **Word downloads** (DOC-14): a document named in another alphabet
  (Cyrillic, Japanese …) downloads instead of failing, a quote in a name
  can no longer add a second file name to the download, and a control
  character in a page is left out instead of failing the export. The same
  for spreadsheet downloads.

### Up to five wake words per room

* **A room can wake on more than one word.** In a room's
  drawer, on the **Overview** tab ("wake word"), an admin with the room
  online can **Add another wake word**, reorder the words and remove them,
  then **Save**:
  the room restarts to load them. Up to 5 per room, main word first. Most
  homes need only one, and nothing changes for a room nobody edits. The
  page says it plainly: each extra word makes accidental wake-ups a little
  more likely (every word fires on its own, at its own threshold).
* **As many as the device can run.** A satellite now says in its hello how
  many words it runs at once (`wake_words_max`): a **Pi Zero 2 W runs 3**,
  a bigger Pi or a spare PC 5, and a phone in room mode says its own number (the
  Android app: 5, or 3 on a 32-bit or small-memory phone). The server
  never sends more, and the dashboard offers no "add" past that and says
  why instead. Satellite software from before 1.4.0 runs one word: it is
  sent the main word only, in the frame it already understands, and keeps
  working. Upgrade a room (Settings → Household → Rooms → the room's
  **Overview** tab → Upgrade) to give it more.
* **Which word woke the room** is kept with each turn
  (`conversation_log.wake_word`) and in the core's log ("woken by …"); a
  room's history names the word once more than one word has woken it,
  which is how a false wake's culprit shows.
* **Pushing one word** (Settings → Voice → Wake words → Push, or "Use …
  here") still makes it the room's main word; extra words added on the
  room stay after it.
* The household's default wake word stays one word: a new room gets one.
* **Database:** V063 adds `room_wake_words.slugs` and `device_max`, and
  `conversation_log.wake_word`. Every existing room keeps its word as its
  first and only entry. It must merge after V062.
* **Protocol** (docs/uml/satellite-protocol.md): `hello` gains
  `wake_words` and `wake_words_max`, `utterance_start` gains `wake_word`,
  `set_wake_word` gains `words` (only to a device that sent
  `wake_words_max`). All optional, safe both ways. New routes:
  `PUT /v1/admin/wake/room` and its proxy `PUT /api/wake-words/room`.

### Tune Domovoi to your household

- **What changed.** Settings → Voice → Wake words has a new card, **Tune
  Domovoi to your household**. Record a few clips of everyone saying
  "Domovoi" (any room, as for any wake word), then train: the server makes
  the household's own copy of the published "Domovoi" word, trained the
  same way plus your recordings, and the near misses the published word is
  trained against ("domino", "the movie", ...). Rooms keep the standard
  word until the copy is trained, then switch to it (an offline room when
  it next connects), and new rooms get it too. **Go back to the standard
  Domovoi word** undoes it in every room; **Use the tuned word again**
  switches back.
- **What to know.** Wake-word training must be turned on (same card as
  before). The recordings and the tuned word stay on your server and its
  rooms: nothing uploads them, and the tuned word's model card says it
  includes your recordings and is private. The tuned word appears in the
  list as "Domovoi (tuned to this home)"; it can't be deleted while rooms
  use it. The trainer also takes optional extra synthetic clips, near-miss
  phrases, room echoes and noise beds (`scripts/wake_word/README.md`),
  which the published models' recipe uses.

### the room display: a phone in room mode shows the room

- **What changed.** A phone or tablet in room mode can show what its room
  is playing, with pause, resume, skip and back, the room's timers and
  alarms counting down, and a stop button when one goes off. The server
  sends it over the room's own connection, only to a paired room whose app
  asks for it (`room_display` in its hello); a Pi and a spare computer get
  nothing new. Reminders never appear on the screen: anyone in the room can
  read it. Song covers come from a new open route,
  `GET /v1/music/cover/{track_id}`, the dashboard's cover for a library
  song and nothing else.
- **What to know.** Saying "stop" while a timer or an alarm is going off in
  a room now silences it and leaves the music playing (the next "stop"
  stops the music); with nothing going off, "stop" stops the music as
  before. "Stop the timer" now also stops an alarm that is going off. The
  phone app shows the display once it is updated too; an older app, or an
  older server, simply doesn't show it. Protocol: docs/uml/satellite-protocol.md,
  "The room display".

### A new room asks every Domovoi server, and joins the one you approve it on (V062)

- **What changed.** A room device set up through the Wi-Fi portal with the
  server-address field left blank used to wait for approval on whichever
  Domovoi server answered first — on a network with a test server, or a
  neighbour's, it could wait for ever on the wrong one. It now asks every
  Domovoi server it finds (up to eight) and joins only the one that proves
  it knows the six digits the device says: the server you typed them into.
  The device never sends its code anywhere any more; the check is a
  password-authenticated exchange (SPAKE2) that lets neither side test
  codes behind the other's back. Once one server approves it, the device
  withdraws its request from the others. Details and the threat model:
  [SECURITY_PRIVACY.md](SECURITY_PRIVACY.md#asking-every-house-an-approval-the-device-can-check-140).
- **What you see.** Typing the code on **Settings → Household → Rooms** now says "Code
  sent" for such a device, and the room appears within about ten seconds,
  when the device next checks in — not at the click. A code the device did
  not accept says so on its card; type it again.
- **What to know.** A new room device with the address left blank does
  **not** ask a server older than this release: an approval from it can't
  be checked. Update the server first, or type its address in the setup
  portal (then the device asks only that server, the old way). Rooms set
  up before, spare computers and phones in room mode work exactly as
  before.
- **Hardened after review (security audit round 5).** A server that keeps
  a device's connection busy can no longer freeze it: each visit is bounded
  as a whole, and the device adopts the server that proved the code at
  once. A device that may not check another code right now (it allows 5
  per 30 minutes and 20 a day of running time, and holds back for a while
  a server whose run proved nothing) keeps visiting and declines, and the
  server keeps the code you typed — a run in which the device made no
  guess no longer uses your code up or marks it as rejected. The "can this
  server prove an approval" answer is now signed, so it cannot be stripped
  on the way. A device set up with the address left blank no longer records
  the first server it found for its clock; it records the one that
  approved it, at its next restart. And a server signs its identity for
  its own address only at the port it actually listens on.
- **What to know (ports).** If satellites reach the core through a
  port-forward that CHANGES the port (outside 16370 to the core's 6370, for
  example), list that `host:port` in `TRUSTED_HOSTS` (or, for a host
  integration, vouch for it as `ip:port`); a forward that keeps the port
  needs nothing. Every server a blank-address device asks sees its room
  name on the approvals list for up to fifteen minutes.
- **Migration.** V062 adds five columns to `satellite_approvals`. Nothing
  to do: the update runs it.

### A satellite card that was used before sets up again

- **What changed.** Preparing a room's SD card onto a card that had been set up before no longer leaves the satellite restarting forever with a slow amber light: it sets up as a new room, with its setup Wi-Fi, and keeps the old room's settings in a `before-new-card-…` folder on the card.

### Queue history: what Up next picked, and why

- **What changed.** **Settings → Household → Queue history** (an admin
  only, on the dashboard) lists every Up next session, newest first, with
  the songs it picked in order and the reason for each, and downloads a
  session's picks as a CSV or JSON file. It only reads: nothing there ends
  or deletes a session.
- **What to know.** An ended session and its picks are deleted after a
  while (the page says when for each). Under "Keep listening history:
  Don't keep" the page still shows the picks but not how long each played.

### Radio: stations by how they're said, search past favorites, play in a room

- **Radio finds stations by how they are said (Radio plugin 1.5.0).**
  "lo-fi 24 slash 7" plays a favorite called "Lofi 24/7"; a near miss is
  asked about ("Did you mean Lofi 24/7?"). Past the favorites it looks at
  the other saved stations, then (internet allowed) the station directory,
  and offers its best one or two. "Add this to my favorites" stars the
  station playing. A station can be played in a room from the Stations page
  and cast there from the player, by
  `POST /api/plugins/radio/stations/{id}/play-in-room` `{"room_id"}`
  (docs/API_REFERENCE.md §4.2); the phone apps can use it too.
- **Plugin SDK 1.10.0:** `domovoi.sdk.spoken_names`, `domovoi.sdk.choices`,
  `choice_kinds` / `handle_choice_reply` on plugin handlers,
  `sdk.playback.ensure_room`, and `room_play_template` on
  `[[web.player_sources]]` (docs/PLUGIN_DEVELOPMENT.md). The bundled Radio
  plugin now needs `domovoi_api >=1.10`, so it loads only on a server with
  this release.

### Music no longer jumps back when a room's player restarts

- **What changed.** A room's music player (its MPD container) that stops
  unexpectedly comes back from a saved state that is up to two minutes old:
  MPD saves it two minutes after a song starts and not again until the next
  song. One that died as a song ended came back playing that same song from
  about 2:00. In a group every room heard it, and the dashboard showed it
  there too. Now the core notices the restart on its next look at the
  player, within about 5 seconds, and puts the music back: the next song
  from its start when the old one had ended, otherwise the same song where
  it had got to. A paused room is left as it came back.
- **What to know.** Nothing to do. The core log says when it happens:
  `music player for room=… restarted`, then what it did. It does not stop
  the player from dying, and the log line helps find out why it died.

### Each room's music player is rebuilt once, while it is quiet

- **What changed.** The stream each room's music player sends to its
  speakers no longer carries song titles. The music player in Domovoi's
  image (MPD 0.23.12) has a bug that can crash it at a song change when a
  speaker connects to the stream at that moment, and the speakers
  reconnect after every voice request. Without titles in the stream that
  code never runs. Nothing lost: speakers never read titles from the
  stream, and the dashboard, the apps and "what's playing" ask the player
  directly. This is the likely cause of a player dying between songs; the
  earlier fix puts the music back when it does.
- **What to know.** A room's player keeps the settings it was made with,
  so after the update each room's player is made again, once. At the
  core's start each room that isn't playing is rebuilt there and then, one
  at a time; a room that is playing is left alone and rebuilt about a
  minute after its music stops or is paused. The room keeps its queue, the
  song it was on and where in it, its playlists and its library. The core log has one line per room:
  `music player for room=… made again with the new mpd.conf`, or `… is made
  again once it stops playing`. The container guard doesn't report it. No
  migration. On a Linux or Windows install the update itself removes the
  room players when this file changes and the core makes them again at its
  start, as before; the rebuild above covers every other way a house is
  updated. The update now stops each room's player first (up to 15 seconds),
  so it saves where it was and the music comes back at that spot, not at
  one up to two minutes old.

### The news is read story by story, and you can ask about one

- **What changed.** "What's the news" used to run its headlines together
  in one long sentence. Now each headline is a sentence of its own,
  numbered ("First, … Second, …"), with a longer pause between stories,
  and "Locally.", "Nationally." and "Around the world." are said on their
  own. Your topics and "any news about …" are read the same way, each
  story with its source. Afterwards Domovoi listens for a moment: "tell me
  more about the second one", "the last one", "number three", "the one
  about the bridge" or "more on that" says that story's summary and where
  it's from. This works for ten minutes after the news was read. "Favorite
  that" saves the story you just asked about.
- **What to know.** When a feed gives only a line or two, Domovoi offers
  to read the full article online and sums it up in a few sentences. It
  asks first unless **Always allow internet** (Settings → Chat & AI →
  Search) is on. With the internet off or unreachable, it says what it has
  and that it can't read the article right now; with the AI features off,
  it says what the feed gave. Any reply with a blank line in it (a
  paragraph break) now gets the same longer pause from the voice. No
  migration.

### "Should I remember that?" is said to you

- **What changed.** When Domovoi notices a fact worth keeping and asks
  before saving it, the question now talks to you: "By the way, your pets
  are Biscuit and Pepper. Should I remember that?" Before, it read out the
  fact as the AI wrote it ("…are their pets"), which sounded like Domovoi
  talking about someone else. New facts are saved in your own words, the
  way a fact you ask it to remember is.
- **What to know.** Facts saved before this keep their old wording. You can
  edit them on the People page.

### the short address: open domovoi.local without :6369

- **What changed.** Typing `domovoi.local` (or the server's address) in a
  browser now opens the dashboard: the dashboard also listens on port 80
  and sends every request on to the same host on 6369, path and query
  kept. It only redirects, only for the server's own names and address,
  and only GET and HEAD (docs/SECURITY_PRIVACY.md, "The short address").
  The dashboard stays on 6369 and the core on 6370: links, rooms, the apps
  and bookmarks are unchanged. The header now shows the easiest address to
  share (`domovoi.local`, else `domovoi.local:6369`, else the IP with
  `:6369`); click it to copy it. That changes nothing about which address
  the page itself talks to.
- **What to know.** On by default only when nothing else on the server
  uses port 80; when something does (a Pi-hole, a web server, IIS on the
  Windows PC), Domovoi leaves it alone and Settings → System → Advanced →
  Short address says "Short address off: something else on this computer
  uses port 80." An admin can switch it off there to free port 80.
  Linux: the dashboard's unit gets `CAP_NET_BIND_SERVICE`, that one
  capability only; an existing install gets it from its next update
  (the drop-in `domovoi-web.service.d/50-domovoi-short-address.conf`), and
  until then Settings says the short address is off. A unit you manage
  yourself needs `AmbientCapabilities=CAP_NET_BIND_SERVICE` and the same in
  `CapabilityBoundingSet=` (docs/LINUX_HOST.md). Windows install: Setup
  (and the next Windows update) adds a seventh Hyper-V firewall rule,
  `Domovoi-ShortAddress-80`, for your home subnet only. New API:
  `GET`/`PUT /api/short-address`.

### Setup code, a Mac's short address, Rooms' first step

- The setup code is accepted however a phone types it: capitals, spaces or dashes (mixed is fine, and some gaps can be left out, as long as at least one is typed) (a wrong code is still refused and still counts toward the wait), and the dashboard's setup-code fields no longer auto-capitalise or autocorrect.
- On a Mac server, `http://<the Mac's address>/` (no port) now opens the dashboard instead of a 400, and that refusal, for a name that isn't the server's, never suggests the virtual machine's private address.
- The Rooms page with no rooms has a "prepare a room's SD card" button that opens that card and scrolls to it.

### admin signs out after 1 hour idle

A dashboard tab left open overnight was still admin in the morning. Now an
admin sign-in **signs out after 1 hour idle**: an hour with no change made
as admin (`ADMIN_IDLE_TIMEOUT_MIN`, a constant). Pages that refresh
themselves, status reads, sockets and reloads never count. The tab drops to
signed out and says "Signed out after 1 hour without admin activity".

* A reload, or the "Domovoi has been updated, reload" notice, keeps admin
  while the sign-in is inside its hour: the reload window now counts from
  the last admin change, not from the sign-in.
* **Stay signed in after a reload** (`ADMIN_RELOAD_WINDOW_MIN`) now goes
  0–60 minutes; a saved value above 60 reads as 60.
* The 30-day sliding expiry is gone (the hour always ended a session
  first); the 90-day cap stays.
* After the update, a tab that was open stays admin for at most an hour
  unless someone changes something in it.
* Clients: `GET /api/auth/status`, login, setup and resume answers gain
  `idle_timeout_min`, `idle_until` and `idle_in_sec`; the status read also
  gains `ended`. Nothing was removed. The phone apps don't keep admin
  sessions and need no change. Details: docs/SECURITY_PRIVACY.md, "Signing
  out after an hour idle".

### Fixes from the Mac test sitting: rooms, the dashboard, deleted songs

- **A deleted song stops being played.** Taking a song out of the library
  while it plays (Music, or the duplicates clean-up) now moves every room
  playing it on to the next song in its queue, or stops the room when
  nothing comes after it; every queued copy of it goes too. The dashboard's
  own player does the same and says what happened. Playing a song whose
  row or file is gone says so in plain words ("That song isn't in the
  library any more.") instead of an internal error.
- **An offline room no longer looks like it's playing.** Settings → Household → Rooms
  showed an offline room's song with its progress bar still counting (its
  player on the server plays on to nobody). It now says the room is offline
  and its music isn't reaching it.
- **Health updates on its own.** The server rows (speech recognition, the
  database, the core) are read every ten seconds and when you come back to
  the page, so a switch to the backup speech model shows without a reload.
- **The waking-up line is in the room's history, and said less.** "Just a
  moment, I'm waking up my language model." is now listed in the room's
  history before the answer it came with, and is only said when the model
  is still not ready after a second and a half (the warm-up after a restart
  is often moments from done).
- **A room device that can't install its system packages says why.** The
  boot step that installs missing packages (mpg123, libportaudio2, ...) now
  finishes half-installed ones the way setup does (`apt-get -f install
  --no-remove`, on fresh package lists only), and a failed run records the
  reason in plain words, which the room's log and its card show. The card
  no longer promises that a reboot installs them. Rooms get this with their
  next code upgrade from Settings → Household → Rooms.
- **Wi-Fi recovery fits the room's network.** A room whose Wi-Fi dropped
  used `wpa_cli` even where NetworkManager runs the network, which can't
  work there, so only the watchdog's restart brought it back. The recovery
  now uses NetworkManager when it answers, `wpa_cli` only where a
  wpa_supplicant with its own control socket exists, the radio reset when
  NetworkManager doesn't answer (only on a link that is down), and nothing
  on any other network stack (the room's self-check restart then).
- **Plainer Models page.** The page's wording is for households, not
  developers, and true on every kind of server; the wake-word summary only
  mentions training where this server can train.

### Documents: Download gives a Word file

- **What changed.** In Files, Documents, **Download** on a document made in
  Domovoi's editor now offers **Word (.docx)** (the default), **PDF** (the
  editor's print or save-as-PDF) and **Web page (.html)**. Before, it saved
  the stored `.html` page, which looked like a broken download. Selecting
  several files and choosing **Download as zip** now puts such documents in
  the zip as `.docx` too. Markdown, text, spreadsheets, PDFs and pictures
  download as before.
- **Document editor: paste a picture.** Pasting and dropping in the
  editor are tidied: a picture pasted from the clipboard (a screenshot,
  "Copy image") or a picture file dropped onto the page goes in at the
  cursor, the same as Insert photo. Text copied together with a picture
  pastes as before. (Pasting a picture already worked; this is
  housekeeping, and the Download is the real fix.)
- **What to know.** The Android and iPhone apps' Files lists save such a
  document as a Word file too, once they are updated; an older app still
  saves the `.html` page (a zip made by the server has the `.docx` either
  way).

### Draft changes view: a long rewrite no longer stalls the dashboard

- Comparing two very different long drafts took seconds and gigabytes; it now stops at a fixed amount of work (well under a second, a few MB) and shows the changed stretch as removed then added, with the same view on the server and in the Android app.

### Printers: "network printers only" said where you add one

- **What changed.** Domovoi has only ever printed to Wi-Fi and network
  printers (AirPrint, IPP Everywhere or Mopria); USB printers, printers that
  need a maker's driver, the Windows print spooler and a Linux box's own
  CUPS queues are not supported, on any host. That is now said where people
  add a printer, not only in the manual: under **Add by address** in
  **Settings → Household → Printers & scanners**, in the answer when a typed
  address isn't a printer ("Nothing at that address answered like a printer
  or a scanner. Domovoi works with Wi-Fi and network printers…"), and in
  the spoken answer when "set up the printer" finds none.
- **What to know.** Looking for printers asks both ways at once, as it
  already did: from UDP 5353 (answers come back to the group, which the
  Windows install's WSL already lets in) and from an ordinary port. Nothing
  changed in what it sends. `domovoi/printing/mdns.py` can now be run on
  its own (`python3 mdns.py --iface <this machine's LAN address> --mode
  group|legacy|both`) to see which way a network answers; it only asks,
  never announces.

### Printers: loopback and the server itself are refused, even through OUTBOUND_ALLOW_HOSTS

- **What changed.** An admin could add a "printer" on this server's own
  loopback (a local CUPS or ipp-usb queue) by listing its exact
  `host:port` in `OUTBOUND_ALLOW_HOSTS` and typing the full address. That
  is closed (network printers only, owner rule): printing and scanning
  refuse 127.0.0.0/8, `::1`, `0.0.0.0` and every address the server holds,
  whatever the setting says. The setting still lets an admin add a printer
  on another private subnet by its exact `host:port`.
- **What to know.** A printer saved that way before now shows "isn't on the
  home network any more" and won't print; remove it (admin). Nothing else
  changes: discovery, the sweep and addresses typed by household devices
  never used the setting.

### A Mac can be the server

- **What changed.** Each release now carries `DomovoiSetup-mac.pkg`, the
  Mac server's installer, for Macs with Apple silicon and macOS 26 or
  later. It runs the Linux server in a small virtual machine, and the
  household's Ollama and speech recognition natively on the Mac's
  graphics chip. The release workflow builds it on a GitHub macOS runner
  from the release's files (`build-mac`, no secrets) and its signing job
  signs it for the Mac side's updates (`finish_release.py --mac-pkg`).
- **What to know.** It is signed ad hoc, not with an Apple Developer ID,
  and not notarized: the first time, macOS won't open it until you click
  **Open Anyway** in System Settings → Privacy & Security. The Mac install
  writes `WHISPER_REMOTE_SHARES_GPU=true`: while the core has a request
  open to Ollama, a new voice turn is heard by the VM's own Whisper instead
  of the Mac's speech service, chosen once per turn. Health's speech row
  says which engine heard the last request, and `/v1/stats/latency`'s
  `whisper.engine_reason` says why (`gpu_shared_llm_busy`). Every other
  install leaves the setting false and is unchanged.

### Windows Setup: no dead end when it can't copy itself before a restart

- **What changed.** When Windows has to restart to finish turning on WSL,
  Setup copies itself to `C:\Program Files\Domovoi\resume` to start again
  afterwards. When Windows refused that copy (usually an antivirus: this
  preview isn't code-signed), Setup ended with *Runtime error ... Setup
  could not copy itself ...* and no reason. Now it says what happened with
  Windows' own error, what to do (check the antivirus's quarantine, close
  any other Domovoi Setup window), where its log is, and offers **Try
  again**; **Stop Setup** says to restart Windows and run Setup again. A
  copy already there that is the same Setup (same size and SHA-256) is used
  as it is; one still open from an earlier try is retried for a few
  seconds, then passed by for `DomovoiSetup-2.exe` in the same folder. The
  restart entry still only ever runs a copy in that administrators-only
  folder, never the one in Downloads, and Setup now sets that folder's
  access itself (SYSTEM and Administrators full, everyone else read).
- **What to know.** Setup now always keeps its own log, `Setup Log <date>
  #<n>.txt` in the temporary folder of the account that ran it (`%TEMP%`);
  the message names it. See [TROUBLESHOOTING.md](TROUBLESHOOTING.md#on-the-windows-installer).

### Windows: the tray can't get stuck on an old Setup

- **What changed.** After a Setup that didn't finish, the house kept an old
  record of the Windows side's version, and "Update Domovoi" in the tray
  then downloaded a Setup it refused every time, without updating the
  server either. DomovoiHost now reports its version whenever Domovoi is
  up, the tray never downloads a Setup that isn't newer than itself (it
  runs the server's update alone), and a Setup that didn't finish says so
  in the tray menu and on the dashboard's Version card.
- **What to know.** Running a newer Setup over an existing install updates
  the Windows side only; its last page now says the server's own code
  updates through **Update Domovoi**.

### Fewer "preview" labels

- **What changed.** Chat on the phone itself, the Windows installer and spare
  laptops, PCs and phones as rooms are no longer labelled previews. The USB
  stick for old computers still is: it has not been tried on real computers yet.

### Plugin SDK 1.9: speech in a room's voice

- **What changed.** Plugins can turn text into speech without playing it
  (`sdk.speech.render(text, room_id=None)`), in the voice that room's own
  replies use (no room: the server's voice), and can read which model the
  house uses for questions (`core_config.ollama_url` / `ollama_model`; the
  AI features switch still applies). The Sleep plugin's Storytime needs it.
- **What to know.** A plugin that asks for SDK 1.9 won't install on an older
  server: update Domovoi first.

### Plugin SDK 1.11: plugins can hold a live connection with phones and browsers

- **What changed.** A plugin can now keep a live, two-way connection (a
  websocket) open with the household's phones and browsers, for things
  like a game or a remote control. It is served by the core
  (`WS /v1/plugins/<slug>/...`) and only for routes the plugin marks
  `@device_endpoint`: the connection needs the household token
  (`X-Device-Token`, or `?token=` from a browser) or an admin sign-in, a
  browser page must be on the home network, and a refused connection never
  reaches the plugin. An open connection is checked again every 30 seconds
  and closed once its token is changed, its admin sign-in ends, or setup
  finishes; it never keeps an admin signed in. A plugin may hold 32
  connections, one device 8; messages are capped in size and rate.
  Disabling, re-enabling or upgrading the plugin closes its connections.
  The install trust screen lists each one among the device-tier routes.
- **What to know.** A plugin that uses it asks for SDK 1.11
  (`domovoi_api >=1.11`) and won't install on an older server: update
  Domovoi first. No bundled plugin uses it. Any other plugin websocket is
  still refused at load, now with "plugin websocket routes must be
  @device_endpoint routes on the core router (core.py)". The server's log
  blanks the whole `?token=` value of every connection, whatever
  characters a chosen household token holds (before, a token starting with
  certain punctuation could reach the log in part).

### Security fixes from audit round 6: core, plugins, Windows, releases

- **Admin sign-out after an hour: only a change that worked counts.** A
  write the server refused (a form that didn't validate, something not
  found) used to restart the admin's idle hour; now only a successful one
  does (CORE-42).
- **Wake models trained here stay in the house.** A word trained on the
  household's recordings (including "Domovoi (tuned to this home)") is
  downloaded only by this server's rooms, household devices and an admin;
  any other device on the network gets `403`. Rooms need nothing new: they
  are recognised by the address they connect from. The published words are
  open as before (CORE-43).
- **A drop-in call ends when its credential does.** The phone drop-in
  checks its household token or admin sign-in again every 30 seconds:
  rotating the token, or signing the admin out, ends a call within that
  (CORE-44).
- **Printers: IPv4 only.** A printer address must be IPv4 (or an
  IPv4-mapped IPv6 address), even through `OUTBOUND_ALLOW_HOSTS`: the
  server's own IPv6 addresses got through before. If the server can't list
  its own network addresses, nothing is printed to and the network sweep
  doesn't run (CORE-45).
- **A trailing newline is refused everywhere.** Ids, names, addresses and
  the port-80 redirect's path no longer accept a value that ends in a
  newline (CORE-46).
- **A room's wake words: at most 5, checked first.** A longer list is
  refused before it is looked at, and a room device's hello that says it
  can run "Infinity" words no longer ends its own session (CORE-47).
- **Radio follows a station's redirects itself (Radio plugin 1.5.0).**
  The room's music player is handed the address that actually answers;
  a station whose stream redirects into the house is refused, and one that
  can't be reached says so (PLG-12).
- **Plugins: `room_play_template` in plain path characters.** A template
  with `%`, `#`, `?`, a backslash or a `.`/`..` segment is refused at
  install, and the dashboard checks it again before it casts (PLG-13).
- **Windows: the port-80 firewall rule follows the short address.** Setup
  and every update add `Domovoi-ShortAddress-80` only while the short
  address is switched on and no Windows program holds port 80, and remove
  it otherwise. Switching it off in Settings takes the rule away at the
  next update; to remove it now, as an administrator in PowerShell:
  `Remove-NetFirewallHyperVRule -Name Domovoi-ShortAddress-80` (WIN-10).
- **Releases: one way to check a file.** The release page and SECURITY.md
  give the full `gh attestation verify ... --signer-workflow
  .../release.yml --source-ref refs/heads/main` command; the short form
  accepted any workflow in the repository. The release workflow's
  provenance-only run (`attest_published`) is gone (OPS-21, OPS-22).

### How it's made: Scorecard's findings, fuzzing, coverage, pinning

- **Vulnerability findings: 63 to 0.** OpenSSF Scorecard's
  Vulnerabilities check (OSV-Scanner over the whole repository) found 63
  advisories, nearly all in the Android build tools' own libraries.
  `android/settings.gradle.kts` now holds security floors (a requested
  version below one is raised to the fixed release on the same line),
  Guava in the app moves up with them, and the satellite's `cryptography`
  floor is 50.0 (the locks already pinned 50.0.2). One advisory in the
  editors' vendored Tiptap has no 2.x fix: it is accepted, with the reason
  and an expiry (2027-01-15), in `scripts/vendor/editors/osv-scanner.toml`.
- **Fuzzing.** Nine targets fuzz the parsers that read outside input
  (audio tags, calendar feeds, the APK signature check, chat documents and
  their zip gate, the chat video intake, upload paths, chat drafts, and the
  patterns user text meets): under Hypothesis in the test suite, and under
  Atheris for 20 seconds each in CI's new `fuzz` job. They found 13 bugs,
  each fixed with a regression test: a music file with an odd AIFF rate,
  a negative Ogg position or a cut-off APE or Xing header could fail its
  scan; a calendar feed with a huge duration or a date at year 1 or 9999
  failed whole; a damaged document or a CSV column with a 30-digit number
  could fail a chat upload; odd numbers from ffprobe or the scene log
  could fail a video; and comparing two long, unrelated drafts took
  seconds and gigabytes (the draft changes view, above).
- **Coverage.** Every pytest shard in CI runs with coverage, and a
  "coverage (report)" job writes the total and a per-package table to the
  run's summary. No threshold.
- **Pinning.** The wake-word trainer's image installs its packages from a
  hash-checked lock (torch too, on the CPU base), the Linux lock tools are
  hash-pinned, the CI test tools are too, and a new job validates the
  Gradle wrapper on every push. The trainer gets the same packages as
  before.

## 2026-11-16 — 1.3.0

Version 1.3.0: the server, the Windows Setup (1.3.0, with the Windows
satellite Setup beside it) and, released with it under its own version,
the Android app (docs/CONTRIBUTING.md, "Releasing"): phones learn the
calendars, Up next, groups and voice ID changes below. It follows 1.2.1
(2026-11-14) and holds every entry between this heading and "1.2.1",
gathered here under one heading (each was written as "1.3.0 (unreleased)"
or dated 2026-11-14). The plain-language summary is
`docs/release/v1.3.0.md`.

What a household notices:

* **Other calendars on the household calendar, read-only:** a Google,
  Outlook or iCloud calendar by its private link, and a phone's own
  calendars shared from the app; Home's card is **today / next**.
* **Up next everywhere:** a ⋯ menu on every song, the Queue panel for any
  room, the queue by voice ("what's next", "play X next", "clear the
  queue", "skip this artist"), **Settings → Household → Music mix**, "why
  this song?", and optional similar artists and song popularity from
  ListenBrainz (MusicBrainz ids only).
* **Groups:** rooms that play one shared queue ("play jazz everywhere",
  "play this in the office too", named groups in Settings → Rooms).
* **A new voice ID** (3D-Speaker ERes2Net instead of Resemblyzer, no
  torch): it names the speaker about twice as often, and **everyone says
  "my name is …" once more**.
* **Library tools** (Music → Tools): duplicates, needs review, cover art
  from the Cover Art Archive written into files (with Undo), a file's own
  MusicBrainz ids, every credited artist, playlists from `.m3u` files.
* **Rooms:** a new install's rooms wake on "Domovoi"; each room says which
  word it wakes on; Settings → Rooms says why a room couldn't join.
* **Installing:** one command on Linux, Debian 13, Linux Mint 22 and
  Pop!_OS 24.04 besides Ubuntu 26.04, and the installer puts the phone app
  on the server.
* **Security:** the server signs with `cryptography`; Pillow, certifi and
  filelock security updates; five fixes from the code scan; SBOMs and
  build provenance on every release file.

**Migrations V054–V061**, in order, all run by the update: V054 (the
household wake-word default), V055 (calendar sources), V056 (Music mix and
ListenBrainz), V057 (phone calendars' keys), V058 (library tools), V059
(cover versions), V060 (groups), V061 (voice ID's new model: deletes the
old voice samples). After the update the tag backfill reads every music
file once more (V058, below).

By hand, after updating:

* **Everyone says "my name is …" once more**, in any room, and answers
  yes: until then Domovoi names nobody (the People page says who is left).
  Anyone who had asked Domovoi never to save their voice says so again. A
  `VOICE_PROFILE_MATCH_THRESHOLD`, `VOICE_PROFILE_SAME_ROOM_MARGIN` or
  `THIRD_PARTY_CLUSTER_MERGE_THRESHOLD` line in `domovoi/.env` is on the
  old model's scale: delete it. Under internet **No**, copy voice ID's
  model file by hand (docs/INTERNET.md).
* **Update the phone app** for Phone calendars, groups, the Music mix and
  voice ID's "learn this voice again" on the People screens. (A test build
  of the app from before V057 stops sharing its calendars at its second
  snapshot: it needs the calendar key.)
* **Upgrade room** on a room that reads "unknown until this room updates"
  for its wake word.
* **Windows installs:** the Linux part comes first, then the Windows part
  from the 1.3.0 Setup (the tray's own changes, such as **Save logs for
  support...** opening the folder it just made, arrive only with it):
  **Update Domovoi** on the dashboard's Version card (Settings → System →
  About & updates), or the tray's **Finish updating Domovoi...**.

Also in this release, without an entry of its own: a bare "play" ("play
again", "unpause") resumes the room's music; a room playing music (on
its own or in a group) picks it up again after a voice turn even when the
core restarted since, and "join the kitchen" said in a room already in
that group sends its speaker the stream again; replies read decades as
words ("2020s" is "twenty twenties"); "play something" tries up to
three picks before giving up; the tray's **Save logs for support...** opens
the new folder and also exports the core's freeze files; `provision.sh`
warns about a manifest key it doesn't know instead of stopping; and the
Android release APKs are built in a pinned Linux image, reproducibly, one
`versionCode` per ABI (android/README.md, "Reproducible builds").

### Other calendars on the household calendar, read-only (V055)

The Calendar page, Home and voice ("what's on my calendar today") can now
show calendars from elsewhere beside the household's own. **Read-only**:
Domovoi never changes them, and never signs in to Google, Microsoft, Apple
or Samsung.

- **By link.** An admin adds a Google, Outlook or iCloud calendar by its
  private ICS link in **Settings → Household → Calendars** (name, colour,
  whose). The core reads it every 30 minutes (every 2 hours when the
  internet answer is **Sometimes**; never under **No**, where the last
  copy stays and the page says how old it is), backing off after
  failures; **refresh now** reads it at once. The link is a secret:
  stored on the server only, never shown again (only its host), never
  logged. `INTERNET.md`'s egress inventory lists the new destination.
- **From a phone.** The Android app's new **Phone calendars** section
  ("Share this phone's calendars with the house", off by default) sends
  the calendars a person picks to the server over the house's network,
  and deletes them when sharing is turned off. Works with no internet.
- Events from elsewhere carry their calendar's name and colour and can't
  be edited or deleted here (`PATCH`/`DELETE` answer `409`). Home's card
  is now **today / next**: what's still on today, then the week's next
  events, from every calendar.

**What an update needs:** the migration (V055, a new `calendar_sources`
table and a `calendar_source_id` column on `calendar_events`; the
`source` check now also allows `link` and `phone`). Nothing to configure.
Answer changes a client may notice: `GET /api/calendar/events` now also
returns an event that began before `start` and is still on, every event
carries `all_day` and the calendar fields, and an all-day event's times
are written with the server's own offset (`…T00:00:00-05:00`) so they
carry their date. Clients that read `limit` events with no window should
pass `start`/`end`: a linked calendar can hold thousands of events.

### Phones' calendars: whose they are, how long they last (V057)

Review fixes to the phone calendars above, made before 1.3.0 shipped.

- **Only the phone itself changes its calendars.** The first snapshot a
  phone sends is answered with a `calendar_key`; every later
  `PUT`/`DELETE /api/calendar/phones/{device_id}` must carry it
  (`X-Domovoi-Calendar-Key`, `403` without). An admin can remove a phone
  calendar, or all of one phone's, in **Settings → Household →
  Calendars**, e.g. one left behind by an uninstalled app.
- **Left-behind calendars go by themselves.** A phone not heard from for
  a day shows as stale ("Last heard from … 30 hours ago"); after 7 days
  without an update its calendars are deleted (the calendar refresher).
  Replacing the household device token removes every phone's calendars;
  phones given the new token send them again.
- **A late upload can't bring them back**: a snapshot's optional
  `generation` older than the moment sharing was turned off is refused
  (`410`).
- **`GET /api/calendar/events` with no `start`/`end`** now answers a day
  ago to 60 days ahead (it was every event, oldest first, capped at 500).
- The same event shared by two phones (`ical_uid`, optional) is listed
  once, with `also_in`. A private event a phone sends as `busy` shows and
  is read aloud as busy time ("Tomorrow you're busy from 3 PM to 4 PM").
- **iPhones share calendars too.** The snapshot's optional `platform`
  (`"android"` or `"ios"`, anything else `422`) is recorded on the phone's
  device entry, so an iPhone is no longer listed as an Android phone. A
  body without it (an older Android build) still counts as `"android"`.
- `GET /api/calendar/sources`: a phone's `device_id` is for admins only,
  `account_name` is no longer kept or returned, `status` may be `stale`,
  and a phone's calendars carry `expires_at`.

**What an update needs:** the migration (V057: `calendar_phones`, and
`ical_uid` / `busy` on `calendar_events`; it clears stored
`account_name`s). A phone app built before this keeps working until its
second snapshot, which needs the key: update the app.

### Up next: the queue everywhere, by voice, a Music mix, and similar artists

**Migration V056**, after the calendars' V055. Nothing else to do.

#### Up next leans toward songs you haven't heard in a while, and says why

- **Freshness:** inside each kind of pick, a song heard today counts ×0.7
  and one not heard in 90 days (or never) ×1.3, smoothly in between, a
  little less for a song played very often — by the listener's own
  listens, else the household's. A nudge, not a filter: favourites and
  what you play still come up. In a simulated month on a 5,000-song
  library, repeats fell by about a fifth.
- **"Why this song?"** Every Up next pick keeps the signals that weighed
  most in choosing it, and the queue says them in plain words: "same
  artist as the last song · not played in 4 months". API: `Pick.why` and
  the room queue's `why` (strings, null for older picks).
- **Settings → Household → Music mix** (new; search "mix"): **Discovery ↔
  Favorites** and **Stay close ↔ Wander** (five steps each, the middle is
  how Up next chose before), **Autoplay when a playlist ends** (the
  default a new Up next takes: rooms, browsers and phones that don't say;
  a browser's own queue switch still wins for that browser), **No repeats
  within N songs** (20–500, default 50), and the two internet switches
  below. Each person can set their own two sliders in Settings → Household
  → People; their sessions use them. API: `GET/PUT /api/music/mix`,
  `GET/PUT /api/people/{id}/music-mix`.

#### Similar artists and song popularity from ListenBrainz (optional)

Two new switches, each its own, defaults following the internet answer:
**Similar artists from the internet** (on for **Yes**, off for Sometimes
and No; `MUSIC_SIMILAR_ARTISTS_ENABLED`) adds "similar to *artist*"
wildcards from songs you already have; **Song popularity from the
internet** (on for **Yes** and **Sometimes**, like artist names and synced
lyrics; `MUSIC_POPULARITY_ENABLED`) lets an artist's well-known songs come
up a little more often (×0.9–×1.2; your own taste counts more). **Only
MusicBrainz ids** (public catalogue numbers) of your artists and songs go
to listenbrainz.org — never names or what you played — from a background
job, one request a second, a batch a minute (about 650 requests the first
time for a 6,000-song library, then about 8 a day). **Choosing songs never
waits on the internet:** Up next reads only what was already fetched, and
with the switches off (which also deletes what was fetched) it works from
your library alone. New egress hosts: `labs.api.listenbrainz.org`,
`api.listenbrainz.org` (docs/INTERNET.md).

#### The queue, easier to find and to use

What changed on the dashboard and in the API:

- **Every song row has a ⋯ menu** with **play next** and **add to
  queue** (Library, an artist's, album's or genre's songs, playlists, a
  room's Recently played). It goes where the music plays and says so:
  "play next here", "play next in kitchen". The Library's two queue
  buttons became this one menu.
- **The Queue panel picks whose queue it shows**: this browser, or any
  room (the room's real queue, with everything Music → Room queue does).
  A browser playing in a room still keeps its own copy of what it sent;
  the room's own queue is one pick away. Songs are grouped under **now
  playing**, **next** and **up next**; the grip drags or moves a song with
  the arrow keys, and an arrow button plays a song next.
- **Home's room cards** (playing or paused) have a **queue** button, and
  a room's page in Settings → Rooms has **open queue**: the queue panel
  aimed at that room, or Music → Room queue when nothing plays in this
  browser.
- **API:** `POST /api/playlists/{id}/tracks` also takes
  `{track_ids: [...]}` (up to 500) and answers 200
  `{added, duplicates, missing}`; the one-song body is unchanged. "Save as
  playlist" now sends one request instead of one per song.
  `GET /api/satellites/{room}/recently-played` rows gain `track_id`.

#### The queue and Up next by voice

In a room (or with the room's name after it, "… in the kitchen"):

- **"what's next"** / "what's up next" says the next two songs.
- **"play *song* next"** puts it right after the song playing now;
  **"add *song* to the queue"**, **"queue up *song*"** or **"queue
  *song*"** put it after the songs already asked for, before Up next's
  picks. **Changed meaning:** "queue up *song*" used to play it at once;
  it now adds it when something is playing, and plays it only when the
  room is quiet (owner decision 2026-11-12).
- **"clear the queue"** removes everything after the song playing now
  (it keeps playing; Up next refills while autoplay is on).
- **"skip this artist"** / **"no more *artist*"** skips them and leaves
  them out of the room's mix; their waiting picks leave the queue.
- **"turn autoplay off / on"**, **"stop after this list"**: the room's
  Autoplay switch. On with no Up next yet makes one from the queue's
  songs.
- **"why is this playing"** says the pick's reason in words.
- **"play something like this"** / **"more like this"** starts Up next
  again from the song playing now (the song plays on; the old picks make
  way). A stream or a podcast isn't a library song, and it says so.
- **"play next"** and **"play the next song"** now skip, as "next" does
  (they used to search the library for a song called "next"). A bare
  "skip this" waits the longer pause before acting, because it also
  starts "skip this artist".
- A command that changes the room's mix from a recognised voice makes it
  that person's mix.

Nothing here needs the internet; none of it is offered to the language
model's tools (they are fast paths only).

### Groups: rooms that play one shared queue (V060)

**Migration V060** (`room_groups`, `room_group_rooms`, `shared_queues`,
`shared_queue_rooms`), after V059. Nothing else to do: no new container,
no satellite update. A room in a group plays another room's MPD stream
(the host's), which every satellite and room-mode phone already can.

- **Say it:** "play jazz everywhere" (was refused: "one room at a time"),
  "play jazz upstairs" / "... in the north wing" (a named group; its name
  needs no "in"), "play this in the office too", "share this with the
  garage", "join the kitchen", "play the kitchen's music in here", "leave
  the group", "just in here", "which rooms are playing this", "stop the
  music upstairs". Bringing music into other rooms needs a paired
  satellite or the household's app, as before (CORE-11).
- **What a room in a group does:** "play X" there changes the music in
  every room of the group; skip, back and queue edits are the group's;
  **pause, resume and stop are the whole group's**: "stop" (or the stop
  button on Home and the Music page) stops every room of the group and the
  group's shared session ends, its queue kept, stopped; a named group
  stays, so "play X upstairs" starts it again. **"Stop here"** ("stop in
  here", "stop just here", "stop the music here", "only stop this room",
  or "leave the group") stops only that room: it leaves the group, the
  others play on ("Stopped here. The music plays on in the garage.").
  "Stop the music in the office" stops the office's group; "stop the music
  in the office only" stops just the office. When the room whose player
  it was leaves, the queue moves to the room that joined first and can
  take it, with a second or two of gap there; when none can, the group
  ends. A room whose speaker has never connected can't join. Podcasts and
  audiobooks still play in one room: aimed at a group, Domovoi says so. A guest's skip or add reaches the group
  while the guest's room plays it. The group ends when its music runs out;
  a room offline for 30 minutes leaves; a restart keeps a group that
  changed in the last two hours.
- **Named groups** are made in **Settings → Rooms → Groups** (two or more
  rooms; a name can't be a room's, "everywhere", or hold radio words such
  as "station", so "play the jazz station" stays the radio's).
  **Everywhere** is every connected room, no setup.
- **Home:** a room in a group shows a chip ("Upstairs · with garage,
  office"); its share button offers "play in upstairs too", "play
  everywhere", "play in garage too", "join kitchen" and "leave the group".
  The Music page's room queue says "shared with 2 other rooms" with
  **leave**.
- **Sync** is "separate rooms" grade: rooms start within a fraction of a
  second of each other, so two speakers heard from one spot may sound out
  of step. Volume stays per room.
- **API (answers clients may notice):** `GET /api/music/now-playing` and
  `GET /api/music/queue/{room}` carry `group` (`{id, name, host_room,
  rooms, group_id, everywhere}`, null outside a group); a member room's
  now-playing card is its host's song. New: `GET/POST /api/music/groups`,
  `PATCH/DELETE /api/music/groups/{id}`, `POST /api/music/groups/shared`,
  `.../shared/join`, `.../shared/leave`, `.../shared/{id}/end` (household
  tier; core `/v1/admin/music/groups…` and `/v1/admin/music/shared…`).
- **Licences:** MPD (GPL-2.0-or-later, its own container) is now listed
  in docs/LICENSES.md.

### Voice ID: a new speaker model; everyone says "my name is …" once more (V061)

**What to do after updating:** each person says **"my name is …"** once,
in any room, and answers the few questions that follow (below). Until they do, Domovoi doesn't know who is
speaking: it answers everyone, it just names nobody. The People page shows
who still has to ("Not recognized by voice yet"), and the household notice
at its top says how many. Someone who once asked Domovoi **never to save
their voice** should say that again too: that opt-out was kept in the old
model and is gone.

**Why:** voice identification now runs **3D-Speaker's ERes2Net** model
(Apache-2.0, 192 numbers per voice) instead of Resemblyzer. On the same
simulated house (`scripts/eval_voice_id.py`: 32 people in 16 two-person
households, each introduced once in the office, 16 guests, seven rooms)
and the same rule (no room may name the wrong person more than 1 % of
the time), it names the speaker about twice as often as Resemblyzer did:
66 % of commands in the office, 51 % in the kitchen, 34 % across the dining
room, 19 % in the garage (Resemblyzer: about 62, 14, 4 and 0 %), with the
wrong person named in 0.04 % of office commands and none in the others.
Voices learned by one model can't be compared with the other's, and
Domovoi keeps only those voice fingerprints, never recordings, so nothing
could be carried over: migration **V061** deletes the old samples and
opt-outs and marks who had one (`people.voice_relearn_since`).

**Smaller install, less memory:** voice ID no longer needs **torch**. An
update removes torch (about 550 MB of CPU wheels on a Linux server) and
resemblyzer from the server's Python environment; the model is a 25 MB
file. Measured: about 75 ms per command on two cores of a mini-PC-class
CPU (140 ms on one), on the speech workers right after the command's
transcription; Resemblyzer's two passes took about 60 ms on one core.

**The model download:** the core fetches the model once, on its first
start after the update (a Linux install fetches it with the voices), from
the sherpa-onnx project's GitHub release, checked against a pinned size and
SHA-256, into `~/.domovoi/piper_voices`. With internet access **No** it is
never fetched: copy the file there by hand (docs/INTERNET.md), or voice ID
stays off and the People page says so. Until it is there, "my name is …"
answers that voices can't be recognized right now, instead of pretending.

**Settings that changed** (a value from before 1.3.0 in your `domovoi/.env`
is on the old model's scale: delete these lines to get the new defaults):
`VOICE_PROFILE_MATCH_THRESHOLD` 0.75 → **0.58**,
`VOICE_PROFILE_SAME_ROOM_MARGIN` 0.03 → **0.01**,
`THIRD_PARTY_CLUSTER_MERGE_THRESHOLD` 0.7 → **0.5**; unchanged:
`VOICE_PROFILE_MATCH_MARGIN` 0.05, `VOICE_PROFILE_DRIFT_NEAR_THRESHOLD_MARGIN`
0.05, `VOICE_PROFILE_NOISY_SNR_DB` 10. New: `VOICE_PROFILE_ENCODER_THREADS`
(2). `domovoi/config.py` says how each was chosen.

Also in 1.3.0's voice ID: what is embedded is **the speech alone, at one
loudness** (the quiet room before a command and the second of silence
after it are cut off; measured again for the new model: at the 1 % ceiling
it names more than the whole recording does). A room holds a person to the
samples it heard itself when it has one, and the People page shows
**rooms that have learned this voice** (every room can recognize a person
from any of their samples; one that has learned the voice there does it
more reliably): in a room marked "not yet learned", the person says "my
name is …" there and answers yes. A person's profile now opens with where
they were **last heard in** (a room, "the phone" or "chat") and when. A command with music under it is
scored but names nobody (`noisy` in the room's history, "too noisy to
tell").

**A longer introduction, so Domovoi learns enough of your voice** (found
on the owner's device check: one "my name is …" is about a second of
speech, and in rooms the owner's own voice then scored 0.41 to 0.61
against the 0.58 bar, with another household member's nearly as close).
In a room, after "my name is …" Domovoi now asks **"Nice to meet you! How
do you spell that?"**. Spell it ("S, A, R, A, H"): that is the
spelling it saves, so a misheard name is fixed right there ("yes", or "no,
it's …", still work). Then, if it hasn't heard about eight seconds of your
voice yet, **"Last bit: count from one to ten for me, at your normal
voice."**, and only if that's still not enough, **"Thanks — one more: say
'Good morning Domovoi, what's on today?' like you would at breakfast."**
It ends with "Thanks, Sarah! I'll know your voice now." Someone who
speaks for longer gets fewer questions. Your voice is saved as one sample
as soon as the name is settled, and each answer after that improves it (the
clips are combined into one voiceprint), so "stop", "never mind" or
walking away keeps what it already heard, never less than before. A clip
that's too short, under music, in somebody else's recognized voice, or that
doesn't sound like the clips before it (someone else answering) adds
nothing. This applies to the re-introduction everyone does after this
update and to teaching a new room your voice. The phone's chat mic keeps
the one-clip introduction. Thresholds are unchanged.

**"My name is …" in a room that hasn't learned you yet.** When Domovoi
already recognizes you but the room has no sample of your voice, or only a
short one (under about 4 seconds of speech, like the one-second clips from
the first re-introductions), it no longer stops at "I already know you,
Sarah.": it adds "Let me learn your voice better here: count from one to
ten for me, at your normal voice." and collects your voice the same way.
The result becomes that room's sample, replacing the short one. A room
with a good sample keeps the plain answer.

**A room may ask "was that you?" once.** When a command in a room scores
just under the bar for one person (at least 0.50, clearly ahead of anyone
else), and that room has no sample of their voice yet, Domovoi answers the
command and then asks **"By the way, was that you, Sarah?"**. "Yes" (right
away, in the same room, within about 30 seconds) saves that command's clip
as the room's sample of your voice; "no", or anything else, saves nothing.
A room asks one person at most once a day, and keeps at most three samples
of a person from these yeses. It never asks from a phone, during an
introduction, or after a command too short or noisy to score; nothing is
ever saved without the yes.

**A request too short to tell who's talking says so** (found on the first
real-device check): voice ID names someone only from at least a second of
speech (`VOICE_PROFILE_MIN_UTTERANCE_SEC`, unchanged), counted on the speech
alone, while the turn's outcome was judged on the whole recording, which
includes the second of silence after the command. So "who am I?" (about
half a second of speech) was logged `no_embedding`, and the reply said "I
don't recognize your voice yet … my voice recognition was upgraded …" to
someone the room had learned a minute before. Now such a turn is
`too_short` in the room's history (with the speech's length), and "who am
I" answers "That was too short for me to tell who's talking. Try again with
a few more words, like "who am I, Domovoi?"" (or, when the embedder gave
nothing from enough speech or identification timed out, that it couldn't
tell who was talking that time). "I don't recognize your voice" and the
"upgraded" advice are said only when the voice was scored and nobody
matched. The same goes for "remember that …" (no "say my name is" for a
voice that was never scored) and for the help desk's "send it to me".

**Phone apps:** nothing to update. A person's voice-sample count reads 0
until they introduce themselves again; `GET /api/people` rows gain
`voice_relearn`, and `GET /api/people/voice-id` is new (docs/API_REFERENCE.md).

### Voice ID's model has a backup copy

- **What changed.** A server now downloads voice ID's speaker model from
  Coders Farm's own copy first ([domovoi-models](https://github.com/coders-farm-official/domovoi-models),
  release `eres2net-vox-v1`) and from the sherpa-onnx project's release only
  if that fails. Both are checked against the same size and SHA-256, so a
  changed file is refused wherever it came from. If upstream ever moves or
  removes the file, new installs still get it.
- **Nothing to do.** A server that already has the model never downloads it again.

### "Who am I?" and "Where am I?" asked any way

- **What changed.** "Who am I right now?", "Who am I, Domovoi?" (also as
  Whisper hears it, "Domo boy"), "What's my name?", "Do you know my
  name?", "Who's talking?" now get the voice-profile answer instead of a
  general-knowledge guess. "Where am I?", "Which room am I in?" and "What
  room is this?" name the room the request came from ("You're in the
  basement."), by its label in **Settings → Rooms**; from the app's chat mic
  the answer says it can't tell which room. "My name is …" is still an
  introduction.
- **Nothing to do.**

### Library tools: duplicates, needs review, cover art written into files (V058, V059)

**Migration V058**, after the calendars' V055/V057 and Up next's V056
(`library_match_candidates`, `library_duplicate_keeps`, `library_trash`,
`library_cover_art`; `library_tracks` gains `musicbrainz_release_group_id`,
`artist_credits`, `file_playlists`, and
`search_text` is recreated to search the credits; `playlists` gains
`imported_from` / `import_name`). The tag reader's version goes to 2, so
**after the update the tag backfill reads every file again** (paced, local,
about the time the Genres tab's first read took). That read is how existing
rows are fixed:

* **A video site's category is no genre.** "People & Blogs", "Film &
  Animation", "Music", "Entertainment" and the rest of the upload
  categories, as a whole genre value, count as no genre (before, "People &
  Blogs" became the genres "people" and "blogs"). Such a song loses those
  keys and, when song recognition identified it, is asked of MusicBrainz for
  real genres. The Genres tab writes "R&B", "AOR", "EDM", "UK", "DJ" in
  capitals.
* **A file's own MusicBrainz ids** (`UFID` http://musicbrainz.org,
  `TXXX:MusicBrainz Album Id` / `Release Group Id`, and the Vorbis, MP4 and
  WMA names Picard writes) are kept: a song that carries its recording id is
  **never fingerprinted** (outcome `file`) and its year and genre are looked
  up by that id. Every credited artist (`ARTISTS`) is searchable, and "play
  songs by" one finds songs whose artist field names someone else.
* **Playlists from files:** `.m3u`/`.m3u8` files under the music folder and
  the songs' `PLAYLIST` tags become playlists, re-synced on every rescan.
  They follow the files and are read-only in Domovoi (`409` on edits,
  including Up next's bulk add `{track_ids}`; **Copy to a new playlist**;
  the playlist pickers leave them out). A household playlist with the same name is
  never touched: the imported one is "<name> (from files)".

**Song recognition matches more carefully.** An answer whose recording is
more than 45 seconds longer or shorter than the file is refused; among
answers with the same score the one more people submitted wins (AcoustID is
now asked for lengths, submissions and albums); a song's album is a plain
Official album over a compilation, single or live album (the year fetch now
takes the year of that album's first release). This week's name agreement
rules stand.

**Music → Tools** (admin only):

* **Duplicates**: copies of one song (same recording id, or same artist and
  title, upload noise ignored) in groups, the best copy picked (bitrate,
  then identified > tagged > untagged, then cover art). **Move N other
  copies to trash** moves the files into `.domovoi-trash/` inside the music
  folder (never deleted; **Trash → Restore**) and gives the kept copy their
  playlist places, favourite and listening history. **Keep both** is
  remembered until the group changes.
* **Needs review**: songs recognition didn't rename (disagreed, or not sure)
  with up to five candidates each; **Apply** renames like a hand edit
  (outcome `reviewed`), **Skip** is remembered. Candidates are kept from
  sweeps from now on; tracks marked `disagreed` before the update get theirs
  when they are put back in the queue (the repair's `requeue_disagreed`).
* **Cover art from the Cover Art Archive**, the one time Domovoi writes into
  music files: for an identified song, the album's front cover is written
  into MP3 and FLAC files (verified copy, atomic rename, never over a file
  that changed); other formats show Domovoi's own copy. New setting
  "Cover art from the Cover Art Archive" (`library_cover_art_enabled`, its
  default follows the internet answer like LRCLIB: on for Yes and
  Sometimes) and "Cover art: which files" (`library_cover_art_mode`:
  **Replace existing art**, the default, or **Only add missing art**). The
  file's own pictures are saved first in `~/.domovoi/cover_art/originals/`
  and **Undo** puts them back. Folder images are never touched. New egress
  host: coverartarchive.org (redirecting to archive.org).

**Migration V059** (`library_tracks.cover_rev`, `cover_sig`,
`cover_changed_at`): a track's cover version.

* **Every artist on a song.** Library tracks (lists, one track, playlist
  tracks) and room-queue rows carry `artists`: every artist the file
  credits, in its order (`[]` when nobody beyond `artist`). The Library
  list, a playlist's songs and the track drawer show the others quietly
  ("with B, C").
* **New covers show at once.** Track and queue rows carry `cover_v` and a
  `cover_url` with `?v=<cover_v>`; it moves when the Cover Art Archive
  writes art (or keeps Domovoi's copy), on Undo, and when a rescan finds a
  file or its album-folder image changed (the first rescan after the update
  only notes what is there). The realtime channel `library.cover` names
  the tracks whose cover changed; the dashboard redraws them.
* **Playlists from files stay read-only everywhere.** A download that
  asked to go on one (`attach_to_playlist_id`) lands in the library only,
  with `result.attach_skipped` saying why; a plugin's
  `sdk.library.ingest_track(..., attach_to_playlist_id=)` skips it the same
  way, with one log line.

New routes: `/api/music/library-tools/*` (docs/API_REFERENCE.md) and
`POST /api/playlists/{id}/copy`.

### A new install wakes on "Domovoi"; rooms you have keep their word

**Migration V054** (the household's wake-word default,
`household_settings` `wake_default`). A new install's rooms wake on **"Domovoi"**: a wake-word model Coders Farm
trained on synthetic voices only and publishes in its own repository,
[domovoi-wake-word-models](https://github.com/coders-farm-official/domovoi-wake-word-models),
under CC BY-NC-SA 4.0 (non-commercial, because of its training data; it is
not part of Domovoi, which stays MIT). The server downloads it once from
the `domovoi-v1` release (a tag that never moves), checks it against the
SHA-256 this version expects, and gives it to each new room the first
time the room connects, the way a dashboard push gives a trained word (a
Pi or PC room restarts once to load it). A phone in room mode takes it
the same way; the app doesn't change.

**What an update changes: nothing a room wakes on.** The update records
every room the server has ever had, and those rooms keep their word.
The household's wake word (Settings → Voice → Wake words, the new
**Household wake word** card) is the word NEW rooms get: after an update
it is "Hey Jarvis", or your own default trained word if you had made
one, so a room you add later matches the house. Pick "Domovoi" there to
have new rooms get it, and **Use "Domovoi" here** on a room to switch that
room. A word you push to a room is that room's choice from then on.

**When the server can't download it** (internet access "never", no
connection): new rooms wake on "Hey Jarvis" meanwhile and the card says
why; they are given "Domovoi" as soon as it is here (**Download
"Domovoi" now**, or by itself at the next start or connection). If the
"Hey Jarvis" model isn't on the server either, the card says plainly that
new rooms can't wake yet and what fixes it.

A trained word can no longer be named after a word rooms already have
("Hey Jarvis", "Alexa", "Domovoi v1"…): a room would load the stock model
for it instead of the one you trained.

### Each room says which word it wakes on

No migration. In Settings → Rooms, a room's drawer lists its **wake word**
(“Domovoi”, or whichever word) in its details, above the voice: the name
only, the sensitivity stays in the room's Settings tab. The word is the model the room
device reports loading; a room on older software shows the word the server
gave it, a room waiting for its word's model shows it as pending, and a room
older than the household default that reports nothing reads **unknown until
this room updates** (upgrading the room fixes it).

- **Satellites:** Pi and PC rooms add `wake_word` (the loaded model's slug,
  e.g. `domovoi_v1`, `hey_jarvis`) to their health sample. Phones in room
  mode can send the same field; until they do, their hello's word is used.
- **API:** each `GET /api/satellites` row carries `wakes_on` (`{slug, name,
  source, pending_slug, pending_name, text}`; `source` is `device`,
  `assigned`, `chosen`, `pending` or `unknown`).

### Settings → Rooms says why a room couldn't join

- **What changed.** When a room device can't join for a reason only the
  server knows, **Settings → Rooms** now says so in a plain line above the
  approvals — for example "A room tried to join at 192.168.1.30:6370, but
  this server couldn't prove it's the one at that address. Add that address
  to the server's trusted addresses (TRUSTED_HOSTS), or set the room up with
  the server's own address." The other lines cover a room paired with a
  different device, a device without a pairing key, two devices asking for
  one name, too many requests from one address and a code no device uses.
  The newest five are kept, each for a day, in memory (admins only:
  `GET /api/satellites/join-problems`).
- **Also.** A core reached at its host's address through a VM or a NAT'd
  distro can now be vouched for by the host (its root-owned network-name
  report, `server_identity.VOUCHED_ADDRESS_SOURCES`) instead of needing that
  address in `TRUSTED_HOSTS`. And a request on the approvals list that no
  device has visited for fifteen minutes now disappears on its own, freeing
  its room name; a device that is still waiting keeps its place.
- **Nothing to do.**

### Install on Linux with one command

- **What changed.** On Ubuntu 26.04 the server now installs with one command:
  `curl -fsSL https://raw.githubusercontent.com/coders-farm-official/domovoi/stable/scripts/linux/install.sh | sudo bash`.
  It asks whether the server will have internet and its time zone, checks
  what it downloaded (the commit GitHub names for `stable`, and that
  release's manifest signed with the release key the Windows programs
  pin), then runs `scripts/linux/provision.sh` from that copy at that exact
  commit, which asks about AI chat as before. It ends with the address to
  open and how to read the setup code. Answers can be given on the command
  line instead (`... | sudo bash -s -- --internet never --timezone Europe/Berlin --yes`),
  and every `provision.sh` option passes through. Before the first release
  it installs `main`, unsigned, and says so; `--channel main` asks for
  `main` on purpose.
- **Nothing to do** on a server that is already installed, and
  `provision.sh` itself is unchanged: its options, its output and the
  Windows installer's use of it stay as they were. Cloning and running
  `provision.sh` yourself still works
  ([LINUX_HOST.md, Install](LINUX_HOST.md#install), which also shows how to
  read the one-command script before running it). The section that
  described it is now **Or run the install script yourself**; the old
  `#or-let-the-script-do-it` link lands on the page without the jump.

### Debian 13, Linux Mint 22 and Pop!_OS 24.04

- **What changed.** The Linux install (the one command, and
  `scripts/linux/provision.sh` behind it) now also runs on **Debian 13**
  and on the Ubuntu-based **Linux Mint 22** and **Pop!_OS 24.04**, besides
  Ubuntu 26.04 ([LINUX_HOST.md, Which distro](LINUX_HOST.md#which-distro)).
  Docker comes from Docker's Debian repository on Debian and as Ubuntu
  24.04's packages on Mint and Pop!_OS, each pinned like 26.04's. Where the
  system's `python3` is not 3.14 (all three), the venv runs on a CPython
  3.14 that Domovoi installs under `/usr/local/lib/domovoi-python` with uv,
  both downloads pinned by version and SHA-256
  ([The Python the venv runs on](LINUX_HOST.md#the-python-the-venv-runs-on)).
  Fedora, Arch and other systems stop at once with a clear message; ask for
  yours in an issue. A fresh install on Ubuntu 26.04 and Debian 13 is now
  tested in CI every week, with an update and a rollback after it.
- **What to know.** On Debian and the Ubuntu 24.04 systems, a release that
  pins a newer build of that CPython moves the venv onto it during the
  dashboard's update (a `python` step in **last update**) and back if the
  update rolls back; under internet **No** it waits, with a `warn`. Each
  build has its own folder (about 100 MB); after a successful update the
  ones no venv needs are removed (a `python-cleanup` step), keeping the
  current build and the one before it. Under **No**, Debian's apt timers and unattended
  upgrades are masked as on Ubuntu; `popularity-contest`, which reports
  only if you said yes to it, is left as you set it, and the update says so.
- **Nothing to do** on Ubuntu 26.04 or in the Windows installer's distro:
  the venv stays on the system's Python, and nothing they install, run or
  record changes (a re-run of `provision.sh` skips every step as before).
  Ubuntu releases other than 26.04 still warn first; Ubuntu 24.04 now gets
  its own Docker packages and Domovoi's CPython instead of stopping at the
  venv.

### The installer puts the phone app on the server

- **What changed.** The install now downloads the Android app onto the
  server with its other install-time downloads (the voices, Whisper, the
  speaker model, the AI models): about 100 MB, the release
  `android/release.json` names, from the project's GitHub release, checked
  against the release key like an admin's download. So the server can
  hand it to phones that have no internet. It is the `phone-app` step of
  `scripts/linux/provision.sh`, which the Windows installer runs too;
  like the other install downloads it doesn't depend on the internet
  answer. Until 1.3.0 the first download was always an admin's press of
  **Download the app to this server**.
- **If the install couldn't** (no internet then), the install still
  finishes: its summary says "The phone app couldn't be downloaded: this
  server needs the internet once, at some point, to put it here (or upload
  it in Settings)", and so does the Windows installer's last page. Settings
  → Phones & browsers → **Get the Domovoi app** and Home's **needs
  attention** keep saying so until the app is on the server; a re-run of
  the install script tries again, and skips it once it is here.
- **Nothing to do** on a server that is already set up: nothing is
  downloaded by itself. If the app isn't on it, the same reminder shows.
- **For scripts reading the install's progress:** the final progress line
  carries `phone_app` (true, false, or null when unknown), and there is one
  more step (`phone-app`, after `piper`), so `total` is 23.

### The server signs with `cryptography`, not its own code

Nothing to do: the update installs it. The server's identity (the key a
prepared satellite trusts, the signed `/v1/health` answer, the signed
satellite code, plugin, sound and wake-word lists) and the signature check
of the Android app it serves now run on
[`cryptography`](https://cryptography.io/) 50.0.2 (Apache-2.0 or
BSD-3-Clause, OpenSSL inside) instead of Domovoi's own pure-Python Ed25519
and RSA code, which wasn't constant-time. Before, a server used
`cryptography` only if someone had installed the optional `signing` extra;
now it is a core dependency in both server locks, and the `signing` extra
is gone.

- **Same keys, same signatures.** The identity file is untouched and
  every prepared card keeps trusting the server: Ed25519 gives the same
  signature from either code, and the tests hold them to it.
- **The server never signs with the fallback.** A server missing the
  package (a broken install) says so at ERROR at boot, makes no key and
  signs nothing, so satellites refuse it until the dependencies are
  reinstalled from the lock. Signature checks still answer, in pure Python.
- **Where it's said.** Each server process logs the library and OpenSSL
  versions once at boot, and `GET /v1/admin/version` reports `crypto`:
  `{backend, cryptography, openssl, signing}`.
- **Satellites are unchanged**: they check with `cryptography` where their
  Python has it and with the vendored pure-Python Ed25519 otherwise (the
  32-bit Pi OS case), and now say once in the journal which.
- **One verdict for every input.** OpenSSL accepts a public key written in
  a non-canonical way that Domovoi's code refused: written so, the
  identity key took one forged signature as valid over any message. Every
  verifier now runs Domovoi's encoding checks before handing a signature to
  `cryptography`, so both give the same answer. A satellite only trusts
  the key whose fingerprint it pinned, so no pinned device was exposed;
  a device with nothing pinned trusts the first key it meets anyway.
- **Developers:** reinstall from the lock (`pip install --require-hashes
  -r requirements.lock`, or `pip install -e .`): the suite now signs with
  `cryptography`, and without it the identity and APK tests fail.

### Security updates: Pillow, certifi, filelock

Nothing to do: these come with the update. They fix published security
advisories in three packages the server and the rooms install.

- **Pillow 12.3.0 → 13.0.0** (pictures: thumbnails, cover art, chat
  pictures, printing and scanning). Pillow 13.0.0 fixes 43 advisories,
  five of them critical, mostly about crafted image files (JPEG, TIFF,
  GIF, PDF, FlashPix and others) that could crash the server, use up its
  memory or CPU, or read or write memory they shouldn't:
  `GHSA-22hg-r758-rrw9`, `GHSA-24rc-8hj2-v98c`, `GHSA-254f-3936-288h`,
  `GHSA-27h8-gf7j-v5hc`, `GHSA-332p-7hrc-92wf`, `GHSA-3j72-p6qg-6xp7`,
  `GHSA-4558-3h8r-v8xp`, `GHSA-462x-pgg6-55fp`, `GHSA-4rm8-3hmm-39fg`,
  `GHSA-4rr5-89j8-mwwm`, `GHSA-58r4-6rv3-gfh8`, `GHSA-5x8w-8jj5-q52h`,
  `GHSA-5xm2-6676-qcp9`, `GHSA-654x-cwwv-5j9c`, `GHSA-65qm-jvmh-6pqg`,
  `GHSA-74r2-7ff9-mjj2`, `GHSA-78g4-xqwv-q3g8`, `GHSA-7mwm-ghpf-9vrm`,
  `GHSA-8g5g-8vmr-9782`, `GHSA-9v9v-9qvf-h2hj`, `GHSA-c6hw-5grf-ff96`,
  `GHSA-cp9v-662q-vvx9`, `GHSA-f2g6-542v-9j58`, `GHSA-fc9g-5qg7-mf45`,
  `GHSA-g4qv-2jxx-769h`, `GHSA-g7cr-3p24-7wf7`, `GHSA-g842-9rc4-69pw`,
  `GHSA-gg2r-wvfm-q9rx`, `GHSA-j4m9-6w36-pw47`, `GHSA-jg86-v3jv-hrpm`,
  `GHSA-mrfp-p49p-3hf2`, `GHSA-p4wg-p73j-c528`, `GHSA-p8hx-v2p6-rp84`,
  `GHSA-pchr-8j38-3x4p`, `GHSA-q45j-58j2-45rg`, `GHSA-rfgq-q3w2-pmv2`,
  `GHSA-v9pv-5gc8-w2m6`, `GHSA-vx6w-vv9f-6gvg`, `GHSA-w889-685w-c8fh`,
  `GHSA-wqgw-9xfh-qf2g`, `GHSA-xcvg-w56q-r89m`, `GHSA-xgh8-jp6q-p5x8`,
  `GHSA-xvh5-g6gv-559v`. The lowest Pillow the server accepts is now
  13.0, so an update that resolves from the package index can't land on
  an older one. Domovoi's own picture code needed no change.
- **certifi 2026.6.17 → 2026.10.23** (the list of trusted certificate
  authorities for the server's outside connections; the PC and Windows
  rooms had 2026.7.22). The old list still trusted emSign roots whose
  intermediate keys were compromised: `GHSA-6q48-6c7w-9gw2`
  (also `PYSEC-2026-4320`), critical. A room computer gets the new list
  the next time it updates.
- **filelock 4.0.12 → 4.2.10** (Linux server only; used when models are
  downloaded). Lock-file handling a local user could abuse to read,
  truncate or hold another user's files: `GHSA-567q-5qvw-pf92`,
  `GHSA-6627-m3xw-93mp`, `GHSA-69hj-f68j-2879`, `GHSA-8mx5-7m5m-r77g`,
  `GHSA-9c4x-gm8v-wgc4`, `GHSA-9j6q-wvj5-jgjg`, `GHSA-9vhv-jxww-xfm5`,
  `GHSA-cwqr-hh33-gh44`, `GHSA-fj95-fr6c-h845`, `GHSA-fq56-3cx3-fjxp`,
  `GHSA-m462-7rxw-wvpg`, `GHSA-rfpc-qcw5-3pc4`, `GHSA-v4x8-3wr5-3wq8`
  (high).

### Security fixes from the code scan

Nothing to do; no migration. GitHub's code scanning (CodeQL) found these,
each fixed with a test:

- **A crafted reply could freeze the server.** Answering a "did you mean
  …?" with "yes" and a long run of "sure thing" took the server time that
  doubled with every repeat; a few hundred characters held it for days.
  Any paired device (or, before setup, anything on the network) could send
  one. It now takes a moment, and every reply means what it did before.
- **A crafted document or chat draft could stall the dashboard.** A save
  from the document editor made of "<" with no ">", or a chat draft line of
  "[" with no "]", took time that grew with the square of its length (a
  large one held the dashboard for minutes to hours). Both now take time in
  proportion to their length, with the same result as before.
- **A plugin's table names reached the database as SQL.** The uninstall
  dialog's row counts put a plugin's table names into a query as written,
  so a plugin could have had a query of its choosing run, outside its own
  database role, when an admin opened the dialog. Names are now quoted.
- **The join page offered a link a crafted address could steer.** A room
  code with a "#" (or another character no code carries) in a `/join`
  link now reads as a code the page can't read, instead of being copied
  into the "open the app" link, where it could name another app or
  fallback address.

### Release files you can check: SBOMs and build provenance

Nothing to do. Each release on GitHub now carries software bills of
materials (`domovoi-server.cdx.json`, `domovoi-web.cdx.json`, and
`domovoi-android.cdx.json` when it carries the app), and every file on it
has GitHub build provenance: `gh attestation verify <file> -R coders-farm-official/domovoi`
([SECURITY.md, Verifying a release](../SECURITY.md#verifying-a-release)).

## 2026-11-14 — 1.2.1

Version 1.2.1: the server and the Windows Setup (1.2.1, with the Windows
satellite Setup beside it). It is the first release numbered by Domovoi's
own version alone (docs/CONTRIBUTING.md, "Releasing"): **the Android app
is unchanged and stays 1.2.0 (versionCode 26111301)**. It isn't released
again, the v1.2.1 release carries no APKs, and `android/release.json`
still names v1.2.0, so servers keep handing phones the app from there and
phones get nothing new. A server's spare-PC satellite Setup now comes from
its own release (v1.2.1). The release holds every entry between this one
and "1.2.0" (2026-11-13); nothing else changed in the release commit
itself. **No migrations:** the newest is still V053, from 1.2.0. The
plain-language summary is `docs/release/v1.2.1.md`.

What a household notices:

* **Song recognition** no longer renames songs wrongly: an answer must
  agree with a real artist the track names (a title alone counts only when
  the track has none), and covers, instrumentals, karaoke, remixes and
  tributes are refused; files with a video upload's names ("(Lyrics)",
  "Official", a channel as the artist) are understood instead of being
  "repaired" back to those names. The repair finds tracks the earlier rule
  renamed, and a time window puts tracks it marked back in the queue (the
  two entries below).
* **Updating a Windows install** (the two Windows entries below and the
  next paragraph): the tray's **Update Domovoi** finishes the Windows part
  when the Linux part brought a release that needs it, and says honestly
  what ran; the Version card shows one update button for each state; and
  an update asked for from a phone stays in sight on the PC, with a blue
  "!" on the icon, reminders while someone is there, and **Cancel
  request** on the card.
* **Wake defaults:** Wake sensitivity 0.7 and Wake confirmation 2 on every
  room kind, and a newly trained wake word starts at 0.7 (the first entry
  below).
* **Wake words can be downloaded:** Settings → Voice → Wake words →
  **Download** on a ready word gives a zip of the model (`.onnx`),
  `SHA256SUMS`, a `MODEL_CARD.md` filled from what the server recorded and
  a `LICENSE-NOTICE.md` (`GET /api/wake-words/{id}/export`, admin; core:
  `GET /v1/admin/wake/export/{id}`; `404` unknown, `409` not ready). No
  recordings, clip names, rooms or paths go in. The docs now say a word
  trained at home may be shared non-commercially under CC BY-NC-SA 4.0
  with that notice, and that one trained on the household's voices is the
  household's call to share (scripts/wake_word/README.md, section 5).
* **The docs** (user guides, the manual, the host and device guides, the
  API reference's tiers, licences and privacy) were checked against the
  code and brought up to date.

The tray's own update, which had no entry: on 2026-11-14 a 1.1.0 tray's
**Update Domovoi** ran the Linux part alone, which pulled 1.2.0, and
reported a bare "ok" that the card showed as the Windows side updated. Now
a result says what ran (`kind`: `windows`, or `linux` for the menu's Linux
part alone, which carries no `tag`; from an older tray, an `ok` or
`nothing_new` with no request and no version is read as `linux`), the
card never shows a Linux part as the Windows side updated or as a failed
Windows step, and after its Linux part the tray reads the state again and
goes on to the Windows part when the pulled code needs it. The release the
running code includes is checked again every 5 minutes instead of once
per boot. The card offers one action at a time: **Update Domovoi** while
the Windows step is needed, nothing while the PC has the request, **Try
again** after a failed step, and **Check for updates** only when nothing
is known to be pending.

Also in this release's code, already in 1.2.0 but missing from its notes:
speech recognition can no longer loop forever on one window of audio.
Music could make the speech model write the same timestamp twice; the
same 30 s window was then decoded again and again, and every turn in that
room timed out until a restart. The full-window decode now runs without
timestamps.

By hand:

* **Pi and PC rooms keep Wake sensitivity 0.5** (their `config.toml` was
  written with it at setup) until you set it in the room's Settings tab
  (0.7 for the new default). Wake confirmation 2 reaches a room that never
  saved it with **Upgrade room**.
* **A library damaged by song recognition:** an admin runs `POST
  /api/music/library/enrich/repair` once with no body (admin Bearer), then,
  to look those tracks up again under the new rule, the same call with
  `{"requeue_disagreed": {"since": …, "until": …}}` around the repair's run
  (the entries below; the core log's "library enricher repair" lines give
  the times). Tracks edited by hand are never touched.
* **The Windows tray fixes arrive only with the new Setup** (the Windows
  part of this update). On a PC whose tray is 1.2.0 (or 1.1.0), press
  **Update Domovoi** on the dashboard's Version card (Settings → System →
  About & updates), or use the tray's **Finish updating Domovoi...**, for
  the Windows step; don't rely on the old tray's own **Update Domovoi**
  to do both parts.

## 2026-11-14 — New wake defaults: sensitivity 0.7, confirmation 2

A room's **Wake sensitivity** (`[wake] threshold`) now defaults to 0.7
instead of 0.5, and **Wake confirmation** (`[wake] patience_frames`) to 2
instead of 1: the score has to stay up for two 80 ms steps and beat 0.7
on one of them. Run in a real house that way, rooms woke less on the TV
and phones and still heard the word. The same defaults apply on a Pi, a
PC room and a phone in room mode.

What an update changes: a room whose setting was saved in its Settings
tab keeps it. **Wake confirmation** was never written to a room's config
unless someone saved it, so a room that never set it moves to 2 with
the room device's next update. **Wake sensitivity** is different: a Pi or
PC room's `config.toml` was written at setup with `threshold = 0.5`
already in it, so those rooms keep 0.5 until you set it, in the room's
Settings tab (0.7 for the new default). A phone in room mode takes 0.7
unless a pushed wake word gave it its own. If a room now misses you
across the room, set its Wake confirmation to 1.

A newly trained wake word starts at 0.7 as well (it was 0.5). Pushing a
word to a room sets the room's Wake sensitivity to the word's own value,
so a new word no longer loosens a room back to 0.5. Words you already
made keep their value.

## 2026-11-14 — An update asked for from a phone stays in sight on the PC

"Update Domovoi" pressed on another device asks the Domovoi icon on the
Windows PC for the Windows part. The icon used to show one notification
for 30 seconds, which Windows hides while nobody is at the PC, so the
update could sit there unseen and look failed. From 1.2.1 the icon wears
a blue "!" while such a request waits, a click on the icon finishes it,
and it shows the notification again (after 5, 15, 30 and 60 minutes,
then hourly, and when someone comes back to the PC) until the request is
started, withdrawn or no longer needed. The Version card now says the
request is waiting for someone at the PC, when it was asked, and whether
the PC's icon has seen it or isn't running, with **Cancel request**.

A PC whose icon is still 1.1.0 or 1.2.0 shows the old single
notification: on that PC, use **Finish updating Domovoi...** in the
icon's menu. The new icon arrives with the Windows part itself.
`windows_side.request` gains `seen_at`, and the tray's poll takes
`?seen=` (docs/API_REFERENCE.md).

## 2026-11-14 — Song recognition no longer takes covers and remixes

A matching title was enough for an answer to be used, so a requeue renamed
songs to covers and other recordings: "Jumper" by Third Eye Blind became
"Jumper" by "Tweaker", "Forgot About Dre" the instrumental. Now, when a
track names a real artist (not empty, not "Unknown Artist", not an
uploader channel), the answer's artist must be that artist (or one of the
performers); the title alone counts only when the track has no usable
artist. An answer whose title adds "instrumental", "karaoke", "cover",
"remix", "mix" or "tribute" that the track's names and file name don't
have is refused. A matched title no longer keeps upload words ("Rat Race
- Lyrics" is written "Rat Race").

**If tracks were renamed that way**, run the repair again without a body
(`POST /api/music/library/enrich/repair`, admin Bearer): it now finds
those tracks, puts the file's names back (without upload words such as
"(Official Radio Edit)" when that leaves a song's names) and marks them
`disagreed`. To look them up once more under the new rule, follow it with
the `requeue_disagreed` call below, with a window around the repair's run.

## 2026-11-14 — Song recognition understands upload names; the repair can be undone

The name check from 2026-11-13 refused right answers for files that carry
a video upload's names: tags like "Bruno Mars - That's what I like
(Lyrics)" by "Pizza Music" (a channel), or an untagged "Longview - Green
Day Lyrics.mp3" read as the artist "Longview". Run on such a library, the
repair put those upload names back over correct ones and dropped their
MusicBrainz id, year and genre. Now an answer also agrees when its title
and its artist both appear in the track's names taken together, with
upload noise ("(Lyrics)", "Lyric Video", "Official", "HD", "Remaster",
a video id) ignored; the five wrong answers the check was written for are
still refused. The repair acts only when the track's names and the file's
fit neither way round, and never puts back names that look like an
upload's (those tracks are counted `unsure` and left as they are).

**If you ran the repair on 2026-11-13 or 2026-11-14**, put the tracks it
marked back in the queue with the same call and a time window around the
run (the core log's "library enricher repair" lines give the times), for
example `POST /api/music/library/enrich/repair` with
`{"requeue_disagreed": {"since": "2026-11-14T05:26:00Z", "until":
"2026-11-14T05:30:00Z"}}` and the admin Bearer (core: `POST
/v1/admin/library/enrich/repair`). Every track marked `disagreed` in that
window is looked up again by the next sweep (one starts at once when song
recognition can run), so the right names and MusicBrainz ids come back,
and with them the years and genres. Tracks you edited by hand are never
touched. The answer is `{"requeued": n, "sweep": "queued"}`, or the reason
no sweep could start yet.

## 2026-11-13 — 1.2.0

Version 1.2.0 (the app 1.2.0, versionCode 26111301; the Windows Setup
1.2.0). It holds every entry between this one and "1.1.0" (2026-11-11);
nothing else changed in the release commit itself. The update applies
eight migrations by itself: **V046** (the music search column), **V047**
(synthetic-voices-only wake words), **V048** (the household's lists),
**V049** (the voice match on each satellite turn), **V050** (each track's
genre and year), **V051** (listening history), **V052** (where a genre
came from) and **V053** (Up next); there is nothing to run by hand. On a
large library V046 and V050 take a moment while `library_tracks` is
rewritten, and after the update the core reads the genre and year of every
song already in the library in the background (about two and a half
minutes for 6,000 songs; budget three quarters of an hour or more for
100,000). The plain-language summary is `docs/release/v1.2.0.md`.

What a household notices:

* **Up next keeps the music going,** in the browser and in the rooms: a
  song played from a list goes on with the rest of it, a song on its own
  with similar songs from the library, and a whole list plays as it is
  with similar songs when it is nearly over. Each pick says why, with
  **less like this** and a per-room or per-player **autoplay** switch. A
  short list plays once and then goes on with similar songs instead of
  repeating; a streamed song is followed by library songs like it.
* **A room's queue** jumps to a song for real, takes **play next** / **add
  to queue** from a search box on Music → Room queue, saves as a new
  playlist, and shows a long queue 100 songs at a time. A playlist played
  in a room becomes the room's whole queue (from its first song; songs
  the player can't find are skipped), and "add <song> after this" no
  longer changes any playlist.
* **Music:** a **Genres** tab (genres from the files' tags, and from
  MusicBrainz for recognised songs while song recognition is on); the
  expanded player opens from the player bar over any page (Music has no
  Player tab; `#music/player` opens it over Music) with **Lyrics ·
  Equalizer · Queue · Hide**; the web player's Queue ends in a search box;
  a playlist plays in this browser; "play <artist>, the song <title>"
  asks for that song; the room cards fold behind **Show rooms**; the
  player bar's **×** stops and closes; a MilkDrop visualizer; a song the
  library has only by another artist is never played in its place; a
  forgiving search and an **Artists** tab.
* **Listening history** is kept 1 year by default (Settings → Privacy →
  **Listening history**: 90 days or **Don't keep**, `MUSIC_LISTENS_KEEP`).
  **This is me** on a person's page claims the phone or browser in your
  hand; a device marked as someone's before this update claims again once.
  Room queues show the adding device's id only to an admin.
* **The Android app:** Lists (Tools, after Calendar); Music → Genres;
  play or shuffle a playlist on the phone; podcast episode details; a
  room's queue with Up next (real jump, play next / add to end, save as
  playlist, the picks and why, autoplay, less like this), a playlist in a
  room as the room's queue, search to add on the phone's and a room's
  queue, long room queues 100 songs at a time; "this is me" and the
  phone's listening history; rooms folded behind Show rooms and the mini
  player's **×**; music, audiobooks, podcast episodes and stations each
  shown right in the media notification (15 s back and 30 s forward for
  books and episodes, no seeking on a live station); a phone room waits
  for a drop-in's announcement to finish and wakes with a Pi's patience
  and cooldown.
* **Lists:** To-do and Shopping (and lists of your own) by voice, on the
  dashboard's **Lists** page under Tools, and in the app. The app API is
  `/api/lists`. A plugin page whose route is `lists` is now refused.
* **Voices and names:** "my name is …" is spelled back and can be
  corrected, a sound-alike of someone the house knows gets "Did you mean
  …?", and admins see each satellite turn's voice-match scores. A name
  saved misspelled before this stays: rename the person in Settings →
  Household → People. Switching voices no longer renames Domovoi, and the
  spoken question model says it can't do what it has no command for.
* **Podcasts:** episodes show their date, length, progress, download,
  chapters and description; big feeds are read (the 200 newest episodes),
  unchanged ones are skipped, and **Poll now** says which shows failed.
  On Windows, episodes move to their own `Podcasts` media folder at the
  next Setup or update.
* **Settings:** saving a setting that needs a restart asks **Restart now**
  or **Later**; a room drawer's Health section and command recordings are
  on its Settings tab; **Settings → Household → Media folders** replaces
  Paths; the network name is in **Settings → System → Advanced**; the SD
  card box's download caches fold under "details".
* **domovoi.local:** a Linux server announces it (with `ufw` on, allow
  UDP 5353 from the LAN); a Windows install does once this release's
  Windows side is in (Setup adds the `Domovoi-mDNS-5353` firewall rule).
* **Wake words:** a word can train on synthetic voices only, you can hear
  the training voices before training, and pushing a word sets the room's
  Wake sensitivity instead of hiding its own value on the room.
* **Rooms:** music players that stopped and stayed stopped start again by
  themselves; the Files page refuses to delete or move the music folder's
  podcasts and audiobooks folders. The wake-sensitivity move, the
  domovoi.local fallback, the wake log lines and a drop-in that no longer
  cuts off "Dropping in on the kitchen" reach a room with **Upgrade room**
  on the dashboard.
* **Song recognition** no longer renames a song to an unrelated one: a
  fingerprint answer is used only when it agrees with the track's own
  title or artist. An admin can put back tracks an earlier run renamed
  with the one-time repair (below), and untagged "Title - Artist" files
  are read that way round.
* **Scripts:** `POST /api/music/queue/{room}/add` now puts `end` (the
  default) before the room's Up next picks; `next` on a room's Up next
  session is `409`; the core's `GET /v1/admin/snapshot` no longer carries
  `current_playlist`. New: `/api/music/up-next`, `/api/music/listens`,
  `/api/music/genres`, `POST …/queue/{room}/play` and `…/save-playlist`,
  `POST /api/music/library/enrich/repair`
  (docs/API_REFERENCE.md §3.5a, §3.5e, §3.5f).

## 2026-11-13 — Song recognition no longer renames songs to the wrong one

Library enrichment (AcoustID, then Shazam) used to take a fingerprint
answer as it came, and could rename a song to one that shared nothing
with it: "In the End" by Linkin Park became the title "Linkin Park" by
"Boomin". Now, when a track already has a title or an artist (from its
tags or its file name), an answer is used only if its title or its artist
matches what the track already says, allowing for case, punctuation,
"feat.", "(Official Video)" and small spelling differences, and never when
the answer's title is the track's artist. AcoustID's other candidates for
the same fingerprint are looked at, not just the first. A track no answer
agrees with keeps its names and is marked `disagreed`, so it isn't asked
again.

**To fix tracks an earlier run already renamed**, an admin runs the
repair once: `POST /api/music/library/enrich/repair` on the dashboard
(core: `POST /v1/admin/library/enrich/repair`), with the admin Bearer. It
runs in the background, uses no network, and reads every track song
recognition matched: where the track's names don't agree with the file's
own (its tags, else its file name), the file's title and artist come
back, the wrong match's MusicBrainz id goes, with any year or genre
fetched by it, and the track is marked `disagreed`. Tracks you edited by
hand are never touched. The core log lists every track it put back.

Untagged files named "Title - Artist" are now read that way round when
the part after the dash is an artist already in the library and the part
before it isn't ("I against I - Massive Attack & Mos Def (Blade II
version).mp3" is "I against I (Blade II version)" by Massive Attack & Mos
Def). Files already in the library keep the names they were given.

## 2026-11-12 — "Play <artist>, the song <title>" asks for that song

"Play Lil Seeto, the song Glitch Again" is now read as the song Glitch
Again by Lil Seeto, the same as "play Glitch Again by Lil Seeto": the
library is searched for that title by that artist, and a song you don't
have is looked up as "glitch again by lil seeto" without "the song" in
the search. A title with "by" in it keeps it ("play the Beatles, the song
Stand By Me"). When a media-provider plugin finds nothing that carries the
words you asked for, the answer is "I couldn't find anything called …";
the media-provider plugin's next release stops streaming an unrelated
result in that case.
## 2026-11-12 — Music keeps going after a streamed song

When a song you don't have is streamed into a room (say "play" a song
that isn't in your library and a streaming provider plugin plays it), the
room no longer goes quiet when it ends: Up next carries on with songs
from your library. If the library has that song's artist, the mix leans
to them and their era and genres, and the queue's header reads "more like
<artist>"; otherwise it follows your taste (or the household's), like
"play something". The library's own copy of that song is never picked.
Nothing follows when you stopped the music, when the room's Autoplay is
off, or when the stream failed or died in its first seconds, and a radio
station never gets a follow-on. The songs join the room's queue in the
stream's last minute (or once it has played 15 seconds, when its length
isn't known), so "next" during the stream still finds another stream
like it until then.

## 2026-11-12 — Add songs from a room's queue, and a quicker Room queue tab

Music → Room queue now has a search box at the top, under the room
picker: type a song, artist, album or genre and press **play next** or
**add to queue** to put it in that room's queue. Guests get it on a room
that is playing; where a phone or browser isn't allowed to change the
queue, there is no box and the queue says why.

The tab is also quicker, mostly on phones: it no longer redraws the whole
Music page every second, a song changing in another room no longer
reloads this room's queue, a long queue (a whole playlist) shows 100
songs at a time with **show more**, and the room you looked at last loads
straight away instead of after every room's status. Each browser now
remembers that room.

## 2026-11-12 — A short list no longer repeats itself in Up next

Click a song in a short list, such as two search results or a 10-song
album, and Up next now plays the rest of that list once and then carries
on with similar songs from the whole library (same artist, same era,
same genre, played together, a few wildcards), each saying why it was
picked. The queue's header changes from "shuffled from <list>" to
"more like <list>" at that point. Before, it shuffled the same few songs
over and over. A list of 50 songs or more still goes round again,
reshuffled. With autoplay off, any list still stops at its last song.
This works the same in the browser and in a room.

API (docs/API_REFERENCE.md §3.5f): the answer of
`POST /api/music/up-next/sessions/{id}/next` adds `mode`, and a session's
`mode` can move from `list` to `continue` while it runs.

## 2026-11-12 — A playlist played in a room is the room's whole queue

Play a playlist in a room — its play or shuffle button, Favorites, or
"play the road trip playlist" out loud — and the whole playlist now goes
into that room's queue, in order or shuffled. The first song starts right
away; a long playlist fills in behind it. Because it's a normal queue, you
can open the room's queue and jump to a song, move songs around, take
some out, add more or put one next. When the playlist is nearly over,
Up next adds songs like it, the same way it does after an artist or an
album; turn the room's **autoplay** off and the music stops when the
playlist ends.

The queue is a copy. Changing the room's queue never changes the saved
playlist — to keep an edited queue, use **save as playlist**, which always
makes a new one.

Also changed:

- A room plays a playlist from its first song. It used to pick up where
  the playlist was last left off in a room; a phone still does.
- Songs the music player can't find (a file that moved, or one outside the
  music folder) are skipped; "play the X playlist" says how many.
- "Add <song> after this" now puts the song in the room's queue right
  after the one playing, for anything that's playing. It used to insert
  the song into the playing playlist itself; it no longer touches any
  playlist. A song that isn't in the library still goes on the download
  list, but no longer joins a playlist when it arrives.

API (docs/API_REFERENCE.md §3.5a, §3.5f): `POST /api/music/play-playlist`
and the core's `/v1/admin/music/play-playlist` keep their request and
their answer's fields; the answer adds `total`, `queued`, `skipped`,
`loading` and `up_next`, and the request may add `listener_person_id` /
`as_household` / `autoplay` / `up_next` as play-tracks does. The core's
`GET /v1/admin/snapshot` no longer carries `current_playlist` (nothing
read it). No client needs a change.

## 2026-11-12 — Up next in the rooms; a room's queue jumps, inserts and saves

A room now keeps the music going too. A song played in a room — "play in
kitchen" from a song's details, the room-play buttons of an artist or a
genre, a cast from the browser or the app, or a spoken "play <song>" /
"play something" — is followed by songs like it, which the server adds to
the room's own queue as it plays (5 songs before the end, 30 at a time).
A whole list played in a room (a cast, "play <artist>", "play <album>")
plays as it is, and similar songs join when it is nearly over. A cast from
the browser hands its Up next to the room, and casting back brings it
home. Whose taste the mix follows is the person who spoke, or the phone's
or browser's "listening as" / claimed person; never shown to a guest.

**Limits.** A playlist played in a room ("play road trip", a playlist's
play button) still plays one song at a time and starts no Up next; it ends
the room's Up next (changed the same day: see the entry above). A stream,
a podcast or an audiobook does the same. A room's Up next ends when the room is stopped, cleared, or left paused or
stopped for two hours.

Where it shows, in the existing queue views:

- **Music → Room queue**: the room's picks are marked with why each was
  picked under an **up next** head with the room's **autoplay** switch; tap
  any song to play it now; **less like this** on a pick; **save as
  playlist** keeps the room's queue as a new playlist (streams, podcasts and
  files that aren't in the library are left out, and it says how many).
- **The player while casting**: the Queue tab's up next section is the
  room's; a queue row plays that song in the room straight away (it used
  to re-send the whole queue); **play next** is offered in the queue search
  while casting; save as playlist saves the room's queue.
- **Settings → Rooms → a room**: under now playing, the room's next three
  picks and "open queue".

API (docs/API_REFERENCE.md §3.5a, §3.5f): `POST /api/music/queue/{room}/add`
takes `where: next | end` — **`end`, the default, now lands before the
room's Up next picks**, not after them; new `POST …/queue/{room}/play`
(a real jump; household, and a guest on a playing room like skip) and
`POST …/queue/{room}/save-playlist` (household); the queue read adds
`origin`, `reason_label`, `up_next_seq`, `track_id` per entry and
`session_id`, `autoplay`, `up_next`; `play-track` starts the room's Up
next (`up_next: false` for the old one-song play) and takes `context` and
the listener; `play-tracks` takes `up_next_session_id`; `POST
/api/music/up-next/sessions` takes a room target; new `POST
…/sessions/{id}/move` and `GET /api/music/up-next/room/{room}`. A room's
refill is the server's: `next` on a room's session is `409`.

The core's `listen_logger` worker is now `up_next_extender` (the same
listening history, one read of each room per tick, plus the rooms' Up
next). No migration (V053's tables).

## 2026-11-12 — a genre from MusicBrainz for recognised songs

A song whose file names no genre but which song recognition matched (it
has a MusicBrainz recording id) now gets a genre from MusicBrainz: the
recording's own genres, else its album's, else its artist's, the top-voted
three at most, named the way the Genres tab names the files' genres. A
genre in the file always wins: when a file later gets a genre tag, the
server's next read of it replaces the MusicBrainz one. It is the same
background lookup as the MusicBrainz year, now one request for both
(`inc=genres+artist-credits+releases+release-groups`): still the recording
id only, paced, and only while song recognition is on, the Internet answer
is not **No** and the server is online (docs/SECURITY_PRIVACY.md). Songs
already asked for their year are asked once more, for the genre.

On the Genres tab such a song stays in the **no genre** row until it has
been asked, and that row says how many are waiting ("3 tracks · 2 waiting
for MusicBrainz"); `GET /api/music/genres` adds `musicbrainz_pending`
(0 when the lookup can't run).

**Migration V052** adds `library_tracks.genre_source` ('tag' or
'musicbrainz'; existing genres are marked 'tag') and `genre_checked_at`.

## 2026-11-12 — Up next keeps the music going in the browser

Play a song in the web player and the queue no longer stops after it. A
song played from a list (playlist, artist, album, genre, search results)
goes on with the rest of that list, shuffled toward songs like the ones
you let play; a song played on its own goes on with similar songs from the
library; a whole list played or shuffled on purpose plays as it is, and
similar songs join when it is nearly over. The Queue panel (the player's
Queue tab and the bar's queue) has a new **up next** section below the
songs you asked for: each song says why it was picked ("same artist",
"90s", "from road trip", "wildcard"), with **less like this** and remove.
The **autoplay** switch turns it off (the queue then stops at its end).
With two people or more, **for** picks whose taste the mix follows.
Playlist songs now have their own play button. Rooms keep today's
behaviour until a later update.

Server: migration **V053** (`up_next_sessions`, `up_next_picks`) and new
endpoints under `/api/music/up-next` (device tier; see
docs/API_REFERENCE.md §3.5f). A listen the player sends with a
`session_id` also feeds that session, even under "Don't keep" listening
history (nothing is recorded then; the mix only learns for its own
session).

## 2026-11-12 — add to the queue from the queue

The Queue panel in the web player (the player's Queue tab and the bar's
queue) now ends in a search box instead of "save queue as playlist": type
a song, artist, album or genre and press **Enter** to add it,
**Shift+Enter** to play it next (or use the buttons on each result). A
genre result adds up to 25 of its songs, shuffled. While casting to a room
an add goes to the room's queue as well. **Save as playlist** is now a
smaller button under the search that asks for a name. No server change.

## 2026-11-12 — podcast episodes show their details

Open a show on the Podcasts page and each episode now shows when it was
published ("today", "yesterday", "3 days ago", then "12 Oct" or "12 Oct 2025"),
how long it is, how far you are in it ("24 min left", "played", or a dot for
one you haven't started), whether it is downloaded, its chapters, and the
first lines of its description (click to read all). The top of the drawer
shows the show's description, its episode count and when it was last checked.
Progress follows the **listening as** person. The episode list API takes
optional `device_id` / `person_id` and adds `position_sec` to each row.

## 2026-11-12 — a drop-in no longer cuts off "Dropping in on the kitchen"

When you start a drop-in, the room now finishes saying "Dropping in on the
kitchen." (or, when the other room says yes, "Okay, connecting you with the
office.") before the call opens and the chime plays. Before, the call's
audio cut the sentence off before the room name. This needs **both** the
new server and the new room software: **update each satellite** (the
dashboard's Upgrade satellite) to get it. A room on older software still
works and still calls; it just keeps cutting the sentence short.

## 2026-11-12 — saving a setting that needs a restart asks to restart

After you save a setting that only a restart applies (the AcoustID key, a
speech model, some internet answers), the dashboard now says so and asks
**Restart now** or **Later**. Restart now is the same restart as
**Settings → About & updates → Restart Domovoi** (about 30 seconds; music and
voice pause briefly, rooms reconnect on their own). Later leaves a notice
with the same button. A room's settings already restart the room when you
save, so they ask nothing.

## 2026-11-12 — the player opens from the player bar, over any page

**Music no longer has a Player tab.** The expanded player now opens from
the player bar at the bottom of the screen, over whatever page you are on,
on a computer and on a phone alike: click the song's cover or title, the
up chevron, or (on a phone) **open player**. It grows out of the bar and
shrinks back into it; the down chevron, Esc, the browser's Back, a swipe
down on its header (touch) or a page in the menu closes it. Old links and
bookmarks to `#music/player` open it over Music.

Inside it, under the cover and controls, is a panel with **Lyrics ·
Equalizer · Queue · Hide**. It starts on Lyrics when the song has words,
otherwise on the Equalizer; a tab you pick stays picked for the rest of
the visit while it applies (Hide too). With the MilkDrop visualizer on,
the picture is drawn behind the panel; the **panel** slider in the
visualizer's bar sets how much the panel covers it (30 to 100 %, 80 % to
start; remembered in that browser). Previous / next preset are now buttons
in that bar (clicking the left or right half of the picture no longer
changes it). Full screen still shows the picture alone. With the
visualizer off, or while casting to a room, the panel is a plain card.

## 2026-11-12 — Music → Genres, and every track's genre and year

**Music has a Genres tab** (`#music/genres`): the genres your files' tags
name, each with its songs and the same play / shuffle / add to queue (in a
room) and play here / shuffle here (in this browser) as an artist. Songs
whose tags name no genre are the **no genre** row at the end. API:
`GET /api/music/genres`, `GET /api/music/genre?key=`, and
`GET /api/music/library?genre=` (docs/API_REFERENCE.md).

**Migration V050** adds `genre`, `genre_keys`, `year`, `year_source`,
`year_checked_at`, `tags_version` and a generated `artist_norm` to
`library_tracks` (a table rewrite: a few seconds on a big library). The
indexer never re-reads a song it already has, so **after the update the
core reads the genre and year of every song already in the library in
the background**, 50 files a second at most (measured: about two and a
half minutes for 6,000 songs; budget three quarters of an hour or more for
100,000, longer on a network share). Until it is done
the Genres tab says "reading genres from your files… N of M" and fills in
as it goes. Nothing leaves the house for this. A song whose file is gone
is skipped; with the music folder missing (an unplugged drive) it waits,
and songs on a drive or share inside it that is away are tried again on
later passes (for up to six hours) rather than marked as having no genre.

**A song with no year in its tags but a MusicBrainz recording id** gets
the recording's first-release year from MusicBrainz: the recording id only,
paced, and only while song recognition (`library_enricher_enabled`) is on,
the Internet answer is not **No** and the server is online
(docs/SECURITY_PRIVACY.md).

## 2026-11-12 — listening history, and "this is me" on a phone or browser

**Domovoi now keeps a listening history** (migration V051): each library
song a room, browser or phone plays, how long it played, how it ended
(finished, skipped, stopped) and who it was for. Up next will learn from it.
It is kept **1 year** by default; Settings → Privacy → **Listening history**
(an admin) sets 90 days or **Don't keep** (`MUSIC_LISTENS_KEEP`: `365`,
`90`, `off`) and has **Delete all listening history**. Forgetting a person
deletes theirs. What is recorded and who may clear it:
docs/SECURITY_PRIVACY.md, "Listening history".

- **Rooms** log by themselves: the core reads each room's player every few
  seconds, so a song the player moved on to by itself is recorded now too.
  A room's song is the person whose voice started the music, or the person
  of the phone or browser that last replaced the room's queue.
- **The browser player** sends its songs when each ends (and when the tab
  closes); the "listening as" choice on Podcasts now starts at the person
  this browser is (see below) and offers "household" for nobody in
  particular.
- **The apps** send theirs with the next app updates
  (`POST /api/music/listens`; docs/API_REFERENCE.md §3.5e).

**"This is me."** On People, a person's page has **this is me** for the
phone or browser in your hand: what it plays then counts as that person's,
and that person can **clear** their own listening history from it, from
10 minutes after the claim (an admin can at any time). A browser that isn't
theirs asks for the admin password instead. Saying "this is me" hands the
device a **claim key** (kept in the browser's storage; only its hash on the
server) that it must show to act as that person; a phone or browser that
was marked as someone's before this update says "this is me" again once. The first phone or browser to claim a person needs no
password; a second one, or changing another device's person, needs an
admin (Settings → Phones & browsers → Known devices has a **person**
column). A shared screen can't be anyone's, and marking a device shared
drops its person. The Android app's "This phone belongs to" follows the
same rule: a phone that names a person another device already has
registers as before but stays unclaimed until an admin says yes. Room queues no longer show
the adding device's id to anyone but an admin (`added_by_device_id`; the
name is still shown).

## 2026-11-12 — a playlist plays in this browser

The playlist dialog (Music → Playlists) now has **play here** and **shuffle
here** beside the room controls, so a playlist (or Favorites) plays in the
browser you are using, whole list, with no room needed.

## 2026-11-12 — the server answers to domovoi.local

**A Linux server now announces `domovoi.local` on the home network**, so
a browser on the same network opens `http://domovoi.local:6369`. The core
does it itself (UDP 5353, beside Avahi if it is there); with `ufw` on, allow
it from the LAN: `sudo ufw allow from 192.168.0.0/16 to any port 5353 proto udp`.
If another device already answers to `domovoi.local`, the server takes
`domovoi2.local` (then `domovoi3` ...) and keeps it. `LAN_NAME` and
`LAN_NAME_ENABLED` in `.env` (docs/LINUX_HOST.md, "The network name").
**Settings → System → Advanced** (under Admin) shows it ("network name") with its
state, and an admin can change it or turn it off there; a typed name that
another device already holds is not changed or numbered: it says `taken`
and the previous name stays.

**On the Windows install, DomovoiHost announces it** (docs/WINDOWS_HOST.md,
"The network name"), once a Setup with this change has repaired the
install: Setup adds one Windows firewall rule, `Domovoi-mDNS-5353` (inbound
UDP 5353 for DomovoiHost.exe, from the local subnet, Private and Domain
networks only; the uninstaller removes it). Until then Settings says
`not announced`. Nothing is announced while Windows marks the network
Public. Setup's last page and the tray's **Open as domovoi.local**
show the name; **Copy address** and the phone code keep the address.
Satellites now try the name the server tells them first, then
`domovoi.local`; they still check the server's key wherever a name leads.
A name is never proof of identity.

## 2026-11-12 — big podcast feeds are read, and "poll now" says which shows failed

**A podcast whose feed is larger than 8 MB (a daily show with its whole
back catalogue can be 30 MB) now polls.** Before, such a show downloaded
nothing and kept its feed address as its title, and "poll now" said
nothing. Now the server reads the first 8 MB of the feed, cuts it after
the last whole episode and keeps up to its 200 newest episodes; older
ones in the feed are not listed. Feeds list the newest episode first;
the rare big feed that lists the oldest first gets its oldest episodes
recorded instead, and the server log says so.

**"Poll now" says which shows couldn't be read and why,** for example
"1 show couldn't be read: Example Show — feed too large" (or "feed not
found", "couldn't reach the feed", "not a podcast feed"). `POST
/api/podcasts/poll` adds `failed` and `failures` to its answer; the four
counts are unchanged, so older apps keep working.

**A feed that hasn't changed isn't downloaded again:** the server asks
with the feed's last ETag / Last-Modified and skips it on a "not
modified" answer. This is remembered in memory, so the first poll after
a restart reads every feed in full.

News feeds larger than 8 MB are read the same way (newest articles).

## 2026-11-11 — a room's Health moved to its Settings tab

**In a room's drawer, the Health section (wi-fi, memory, cpu, boot
network step, last outage, the wake-sensitivity note) and the command
recordings switch are now on the Settings tab,** Health first. The
Overview tab's top row is "last heard from" and "now playing", then
volume, announce and the rest of the everyday controls, then the details
list. Nothing changed in what they do.

## 2026-11-11 — a MilkDrop visualizer on the Player tab

**Music → Player has a "milkdrop visualizer" switch** beside the old
frequency bars: MilkDrop presets drawn from what this browser is playing.
Click the left or right half of the picture for the previous or next
preset (or the arrow keys); the bar over it picks a random one, locks the
current one (otherwise they change every 40 seconds), lists them, and goes
full screen. While it plays full screen the screen doesn't turn off or
start the screen saver, also on the usual plain-http dashboard address. It
needs WebGL 2; a browser without it keeps the bars and says so. While the
bar is playing on a room there is nothing here to draw, and the Player tab
says so.

Twelve presets come with Domovoi; they are its own (MIT). An admin can
add others for the whole house from the preset list: a classic `.milk`
file or a Butterchurn 3 `.json`. A `.milk` file's custom MilkDrop 2
shaders aren't converted, so such a preset may look plainer than in
MilkDrop; the upload says so. Butterchurn's older JSON format is refused
(its equations are JavaScript, which the dashboard won't run). Added
presets are kept in `~/.domovoi/visualizer_presets`.

## 2026-11-11 — a voice is not a name, and questions don't pretend to act

**Switching voices now answers "Okay, I'll speak in May's voice now."
instead of "Okay, I'm May now.",** and the spoken question-answering
model is told it can only talk and that its name stays Domovoi whatever
voice it uses. Before, after a voice switch it could call itself May, and
a request it has no command for ("add tarp the trailer to my to-do
list") could get a made-up "I've added it"; nothing was saved. It now
says "I can't do that yet, I don't think. Maybe try again.": a request
that reaches it may be a list, reminder or timer worded in a way the
commands didn't match, so it doesn't say for sure. "Add eggs to the shopping" and "add X to my
to-do" now go to Lists without the word "list".

## 2026-11-11 — the dashboard's player bar can be closed

**The bar at the bottom of the dashboard has an "×" (Stop and close).**
It stops playback, empties the player's queue and removes the bar; while
the bar is playing on a room it stops that room too, and if the room
can't be stopped it says so and keeps the bar. A podcast or audiobook
keeps its place for next time.

## 2026-11-11 — Music page: rooms start folded away

**The room cards on the Music page are now hidden until you press
"Show rooms"** (it reads "Show rooms (2 playing)" while rooms are
playing). The choice is kept per browser; the Room queue tab and the
room queue buttons work as before.

## 2026-11-11 — Lists: to-do, shopping and your own, by voice and on the dashboard

**"Add tarp the trailer to my to-do list" now keeps it.** Until now no
command took a list, so the question went to the answer model, which could
say it had added the item when nothing was kept. Domovoi now has the
household's lists: **To-do** and **Shopping** are there after the update
(the database update, V048, makes them), and you can make your own. Say
"add milk to the shopping list", "what's on my to-do list", "cross milk off
the shopping list" or "clear the shopping list" (it asks first); a list it
doesn't know it asks about before making. The dashboard has a **Lists**
page under **Tools** (a saved custom menu that has no Tools group shows it
as its own row), and the app API is `/api/lists` (docs/API_REFERENCE.md
§3.8a). The phone apps don't have a Lists screen yet. Lists never take a
playlist or the music queue. A plugin page whose route is `lists` is now
refused, like any core page's route.

## 2026-11-11 — your name, spelled back; and how sure the voice match was

**"My name is …" now spells the name back** ("Nice to meet you, Jordan.
That's J, O, R, D, A, N. Did I get that right?"), and the answer can
correct it: "no, it's Jordyn", "it's spelled J-O-R-D-Y-N" or the letters
alone. "Yes, but …" is a correction, not a yes. Only the very next thing
said answers the question (and only within two minutes), so a stray
"yes" later can't save a misheard name. A name that sounds like someone
the house already knows ("Jordyn" when there is a Jordan) gets "Did you
mean Jordan?" instead of a second person. **A name saved misspelled
before this stays as it was:** rename the person in Settings → People.

**Admins can now see how each satellite turn's voice was matched.** Under
each turn in a room's Conversations tab and a person's Conversations tab:
"voice: Alex 0.82 (next: Priya 0.61)", "voice: not sure — Alex 0.79 vs
Priya 0.77", "voice: too short to tell" and so on; a person's Profile tab
lists their recent scores. Every satellite turn also logs one line about
its identification. Only new turns have it (database migration V049).

## 2026-11-11 — a pushed wake word no longer hides the room's wake sensitivity

**Pushing a wake word to a room now sets that room's Wake sensitivity,
and the room's Settings tab shows it.** Until now the push kept the word's
own value (0.50 unless you changed it) in a separate place on the room
device that quietly won over the Wake sensitivity in the room's Settings
tab: a room set to 0.80 woke at 0.50 after a push, with only a small
amber "wake threshold" note on its health card to say so. The push button
now says what the room will get, e.g. **Push to room (wake sensitivity
0.50)**; change a word's value beside its name before pushing, or the
room's Wake sensitivity after. Room devices pick this up with their next
software update; when one starts on the new software it moves the value
it was already using into its Settings tab, so nothing about how it wakes
changes, and the amber note goes away. If a room wakes too easily after
that, raise its Wake sensitivity in its Settings tab.

## 2026-11-11 — Podcasts gets its own folder on Windows

**Windows install: downloaded podcast episodes now live in a `Podcasts`
folder beside Music and the others** (default
`C:\Users\Public\Domovoi\Podcasts`), which you can open in Explorer and
which Settings → Household → Media folders shows, opens and moves with the
rest. Until now they stayed inside Domovoi's Linux system, out of reach
and growing its virtual disk. The next Setup or update makes the folder
(no existing folder moves) and moves the episodes in: copied, checked file
by file, and only then used; the old copies are removed by Domovoi once it
plays from the new folder and each matches its copy byte for byte. If the
move can't happen (the folder missing, a full drive), Domovoi keeps
playing them from where they are, the setup log says why, and the next
Setup or repair tries again. A `PODCASTS_DIR` set by hand is kept. A Linux
server is unchanged. Details: docs/WINDOWS_HOST.md, "Media folders".

## 2026-11-11 — the right artist, a forgiving search, an Artists tab

**A song the library has only by another artist is never played in its
place.** "Play Let E.M. Know by T.I." used to play Bryson Tiller's "Let
Em' Know" because the whole request sounded close to his title. A request
that names an artist now treats a title found only under other artists as
a song the library doesn't have: it streams through a media provider when
one is installed and Domovoi is online; otherwise "I don't have Let Em'
Know by T.I. I have one by Bryson Tiller. Want that instead?" ("yes"
plays that one). The artist is matched however it is written or said
("T.I.", "TI", "T I", "tee eye", a household "also called" name), and a
search hit inside another word ("ti" in "Tiller") no longer counts. On a
phone the answer stays "I couldn't find … in your library."

**Music search** (the Music page's and the app's library search) matches
every word, whatever the case, accents, apostrophes, dots or hyphens, in
the title, artist or album, best match first: "em know" finds "Let Em'
Know", "ti" finds T.I. When nothing holds every word it shows the closest
titles (typos). One migration, **V046** (a normalized search column on
`library_tracks`), applied by the update itself; on a large library it
takes a moment while the table is rewritten.

**Music → Artists** lists every performer with track and album counts;
an artist opens to their albums and songs with play, shuffle and queue. A
credit naming several performers ("Jeezy, T.I.") counts for each when
one of them is also credited alone. The Android app has no Artists tab
yet.

## 2026-11-11 — 1.1.0

Version 1.1.0 (the app 1.1.0, versionCode 26111001; the Windows Setup
1.1.0). It holds every entry between this one and "1.0.0" (2026-10-28);
nothing else changed in the release commit itself. The update applies
three migrations by itself, **V043** (a history entry for every turn),
**V044** (the wake score) and **V045** (the household's menu); there is
nothing to run by hand. The plain-language summary is
`docs/release/v1.1.0.md`.

What a household notices:

* **A simpler menu:** Home · Chat · Media ▸ · Tools ▸ · Plugins on the
  dashboard and in the app; People is under Settings → Household, and App
  layout under System. An admin can rearrange the dashboard's menu for
  every browser (Settings → System → App layout → Menu).
* **A new Domovoi welcomes you:** the dashboard holds the claim and then
  shows the household token; the app shows "this Domovoi isn't set up
  yet" instead of a workspace; an unconnected browser is asked for the
  household token.
* **No more rooms stuck "thinking":** time limits on every stage before a
  reply, a spoken apology and a fresh listen when one runs out, satellites
  that stop waiting on a silent server (**Reply deadline**, **Reply
  backstop**), and a Health warning when speech recognition is stuck.
* **Room history records every turn:** waiting for an answer, no answer,
  couldn't make out what was said, ignored as background talk. Scripts
  reading `GET /api/satellites/<room>/conversations` get `status`,
  `no_answer_reason` and `audio_ms`.
* **Fewer false wakes:** a long capture that sounds like a TV is ignored,
  with **Wake confirmation** and **Wake pause after a turn** per room.
* **Wake-word training:** takes add to a word's clips instead of replacing
  them, **Delete all clips**, and **Train again** on a ready word.
* **Memory:** Health says what uses the server's memory; a Windows install
  trims WSL's file cache, has a smaller default share of the PC, and an
  admin sets how much of the PC Domovoi may use (Health → **This PC**,
  needs this release's Windows side). DomovoiHost now survives Windows
  updating WSL.
* **Music:** satellites hold 3 s before the first note (**Music buffer**),
  a song you don't have streams or offers its artist, and rooms keep
  playing after the router moves the server to a new address.
* **Also:** notifications at the top of the page, sliders and sensible
  steps for settings, selecting across lines in Documents, plugin upgrades
  that bump their own packages, and Android fixes (calendar times, a
  documents text size that follows the phone, controls removed where a
  phone can't use them).
* **Windows, from 1.0.0:** update with the dashboard's **Update Domovoi**
  (Settings → System → About & updates). The tray menu's **Update
  Domovoi...** on a 1.0.0 Windows side stops before changing anything; this
  release's Windows side fixes it.

## 2026-11-10 — one menu for every browser (optional)

Dashboard. One database migration (V045, `household_settings`), applied by
the usual update.

* **Settings → System → App layout → Menu** (admin): rename the sidebar's
  groups (Media, Tools), add and delete groups, move any page, plugin
  pages, Chat and Plugins included, into a group or to the top, and change
  the order, with a live preview; **Reset to default** brings the usual
  menu back. It is kept on the server, so every browser that opens this
  Domovoi's dashboard shows it, and open dashboards change at once when it
  is saved. Nothing needs doing: without a saved menu the default stays.
  Home stays at the top; the shared-screen and AI-off hiding still apply.
* The phone app keeps its own layout. The **Phone bar** card on the same
  page is still this browser only.
* New: `GET` (open) / `PUT` / `DELETE` (admin) `/api/nav-layout`
  ([API_REFERENCE.md](API_REFERENCE.md)).

## 2026-11-10 — what uses the server's memory

Dashboard and core. Nothing to run.

* **Settings → System → Health → Server → memory** (admin) says how much
  memory programs use and how much is file cache, e.g. *using 9.4 GB for
  programs · 31 GB file cache (handed back when needed)*. **what uses it**
  lists each Domovoi service, each container (the music player for a room,
  the database, the search helper, a plugin's container, the wake-word
  trainer) and the largest other programs, largest first. On the Windows
  installer it also says how much of the PC's memory Domovoi may use, and
  that Windows gets file cache back once Domovoi is idle
  ([TROUBLESHOOTING.md](TROUBLESHOOTING.md#the-servers-memory-looks-full)).
  It turns amber only when less than a tenth is left for programs, which
  also puts it on Home's "needs attention" list.

## 2026-11-09 — no more rooms stuck "thinking"

When speech recognition on the Domovoi server got stuck, every room sat
in its yellow "thinking" ring until someone restarted things, and the
history showed nothing. Now:

- **Every stage before a reply has a time limit**
  ([LINUX_HOST.md](LINUX_HOST.md#the-voice-turn-watchdog)). Speech
  recognition gets three times the recording's length, between 20 and
  40 s. The turn gets 150 s up to the start of routing; once routing
  starts, a cold model load plus two model calls (570 s by default), so a
  slow but working model is never cut off. Chat mode is outside it. When a limit is reached the
  room says *"Sorry, that took too long and I lost track of it. Please
  try again."* and listens again. The log names the room and the stage.
- **Settings → System → Health** says *speech recognition is stuck* when
  a speech worker hasn't come back for 2 minutes, and warns for 15
  minutes after a request times out in speech recognition. A request
  that timed out while its answer was being worked out gets a row of its
  own ("the language model may be slow or still loading"). If speech
  recognition stays stuck for 10 minutes, the core restarts itself under
  systemd (the Linux install, and the Linux system inside the Windows
  installer): the dashboard's graceful restart, else an exit for systemd,
  with every thread's stack written to `core-watchdog.log` first. Never
  while a restart, an update or a plugin install is under way, and at
  most once an hour. `VOICE_SPEECH_RESTART_AFTER_SEC=0` turns that
  restart off.
- **Satellites stop waiting on their own.** If the server sends nothing
  at all within 75 s of a request, or goes silent for 240 s part-way
  through a turn (time playing a reply or music, or in a call or chat,
  doesn't count; the server says it is still working every 30 s), the
  satellite shows red, says *"Sorry, I didn't get an answer from the
  server"*, and listens for the wake word again. That works with an older
  core too. The limits are the room settings **Reply deadline**
  (`[listen] response_deadline_sec`) and **Reply backstop**
  (`[listen] response_backstop_sec`); 0 turns either off.
  The room's Health card shows how long it has been waiting, and a new
  self-check flags a satellite that is connected but hasn't listened for
  its wake word for over 2 minutes. Rooms get this with **Upgrade
  satellite**.
- **The history records every turn.** What was said shows up in the
  room's history as soon as it has been heard, marked *waiting for an
  answer…*. The same entry then gets the reply, or *no answer — timed
  out* (or *something went wrong*, *interrupted*, *Domovoi restarted*). A
  request that speech recognition never made out shows as *couldn't make
  out what was said*, with its time and recording length. The dashboard's
  room drawer and the Android app refresh while an entry is waiting.
  **Database migration V043** adds the columns. Apps and scripts that
  read `GET /api/satellites/<room>/conversations` get three new fields
  (`status`, `no_answer_reason`, `audio_ms`), and `user_text` is `""` on
  an *unheard* row.
- **Windows: Save logs includes the core's own log.** The bundle now has
  `core.log`: the last 24 hours of `domovoi-core` and `domovoi-web`
  (up to 5000 lines each), redacted like the other logs. Until now nobody
  on a Windows install could read it. This needs the new Windows build.

## 2026-11-05 — a song you don't have, by an artist you do

"Play <song> by <artist>" for a song the library doesn't have, by an
artist it does, used to ask "Did you mean <artist>?", and a "yes"
shuffled the artist instead of the song. The artist is no longer offered
as a near miss of the whole request, so:

- with a streaming media provider installed and Domovoi online, the song
  just streams ("add it to my library" afterwards still downloads it);
- with none installed: "I don't have <song>. Want me to shuffle <artist>
  instead?" ("yes" shuffles the artist, "no" ends it);
- installed but offline: "I don't have <song>, and I can't look it up
  while Domovoi is offline. Want <artist> instead?";
- the provider looked and found nothing: "I couldn't find <song>
  anywhere. Want me to shuffle <artist> instead?";
- no artist the library knows: "I couldn't find anything called <song>
  by <artist>." Spoken replies no longer say "no streaming provider is
  installed".

A song whose title is a near miss ("play winter statik by …") is still
played or asked about as before.

Adding an external result whose title is "Artist - Title" no longer
counts a library song as a duplicate just because its title is one word
of that string (a library song called "Kettle" refused "Tin Kettle -
Moth" as "already in your library"). The title after the dash is compared
with library titles, the artist before it gates same-title songs by
another artist, and a library title found inside the incoming string
counts only when the other words are its artist. True duplicates
("Radiohead - Creep (Official Video)" against Creep by Radiohead) are
still caught.

## 2026-11-04 — a welcome on a new Domovoi

A Domovoi nobody has claimed now greets every page load of its dashboard
with a welcome that holds the claim itself: the setup code, then the admin
password, with "where's my code?" for this kind of server (the Mac's
Domovoi Setup window, the Windows installer's last page, the file on
Linux). **Not now** puts it away for that browser; Home's "this Domovoi
isn't claimed yet" row (it said "box") and its **claim it** stay as the
reminder. Settings > Advanced (the address the Windows installer's Open
Domovoi opens) and its **set up admin** open the same welcome. It never
shows once the house is claimed. Right after a claim,
"You're all set!" shows the household token with a copy button, says it
is not the admin password, and offers one of your own. The phone app
shows a "this Domovoi isn't set up yet" screen for an unclaimed server
instead of a workspace.

A browser that isn't connected to a claimed Domovoi is now greeted once
with "Welcome! Enter this home's household token to connect this
browser", with "Where do I find it?" and **Not now**; Home then shows a
**Connect this browser** button instead of a faint "pair this phone" line.

## 2026-11-02 — a plugin upgrade may bump its own packages

Upgrading a plugin whose new version pins a newer copy of its own tool
(the media-provider plugin's 1.2.5) failed with "install would change the
version of already-installed distribution(s)": the check read every
changed version as a conflict, the plugin's own package included. An
upgrade may now move the packages the plugin itself brought in or pins;
one the core or another plugin uses is still refused. Update Domovoi
first, then upgrade the plugin.

On the Plugins page, an install's or upgrade's failure now replaces the
"validating zip…" toast instead of showing beside it. On a Windows
install, About & updates no longer shows an old failed Windows step in
red once the Windows side is up to date.

## 2026-11-02 — music holds 3 s before it plays

Music on a satellite was choppy, library songs included. The room's MPD
serves its stream exactly as fast as it plays (measured: an even
23 KB/s, no gap over 47 ms), so a satellite never gets ahead of it, and
the player started after only about 1.2 s (mpg123's own 20 % of its
buffer). A Wi-Fi dropout longer than that was heard as a chop. A
satellite now holds **3 s** before the first note: `--preload` on the Pi,
the same wait in the Windows player. The new satellite setting
**Music buffer** (`[music] buffer_sec`, 0-10 s) changes it per room in
the dashboard. A song starts about 2 s later than before, and pause and
skip are heard that much later; stop is still immediate. A satellite
takes this with its next code update from the server.

## 2026-10-30 — the vision model's new build

Ollama's registry now serves another build under the vision model's tag,
`qwen3-vl:2b-instruct-q4_K_M` (digest `afc393e3572c…`, a llama.cpp-runner
build; the 1.0.0 pin was `ea422f1e7365…`). A fresh install of 1.0.0 stops
at the `models` step ("the registry now serves another build under that
tag"). `scripts/linux/provision.sh` on main pins the new build, which reads
pictures on the pinned Ollama 0.34.4, and a vision model that fails its
pin no longer stops an install: it is removed, the install finishes with a
warning, and chat says the vision model isn't installed until an admin adds
it in Settings → Chat & AI → Models. Installed boxes are not affected:
updates don't pull models, and the build already there keeps working.

## 2026-10-28 — 1.0.0

Version 1.0.0 (the app 1.0.0, versionCode 26102801; the Windows Setup
1.0.0). The first full release. It holds every entry between this one and
"1.0.0-rc3: audiobooks on the phone" (2026-10-20), which was the newest in
1.0.0-rc3; nothing else changed in the release commit itself. The update
applies ten migrations by itself, **V033** (printing) to **V042**
(co-editing); there is nothing to run by hand. The plain-language summary
is `docs/release/v1.0.0.md`.

What a household notices:

* **One Chat**, on the home server or on the phone itself, with history,
  titles, search, documents, photos, letters and lookups you allow.
* **Documents in chat:** ask about a PDF or Word file, summarize a long
  one, write a resume or letter and save it, photograph a letter and ask
  what to do, have a room read a document aloud or take a letter.
* **Printing and scanning** on network printers, no drivers.
* **New Documents and Sheets editors** with co-editing (documents),
  history, 73 built-in fonts, photos, and Word, Markdown and PDF.
* **Files:** an Other view, and whole folders can be uploaded.
* **Rooms:** Wi-Fi setup that works with mesh and WPA2/WPA3 routers, a
  phone room that warns before its battery runs out, quiet hours, a spare
  Windows laptop through a double-click Setup.
* **Windows:** one **Update Domovoi** button updates both halves of an
  install. An install whose tray is from 1.0.0-rc3 or earlier updates its
  Windows side once by hand (run the new Setup); from then on the button
  does it.
* **Container guard:** a repair by Setup, an update or a new room no
  longer trips the guard over a rebuilt music player.
* **Security:** the new editors, co-editing and printing each had a
  written security review with its findings fixed before release, and
  the Windows update only runs a Setup signed with Domovoi's own release
  key.
* **Also:** Settings in groups with one Health page, AI chat and questions
  as an option, the help desk, rooms are called rooms everywhere, a
  smaller (R8-shrunk) app.

Known limits are in `docs/release/v1.0.0.md` and the entries below.

## 2026-10-27 — Documents and spreadsheets: the new editors

Web, dashboard and Android app. Database migrations **V041** (fonts) and
**V042** (co-editing); one new Python dependency, **pycrdt** (MIT, in the
lock files with hashes). Nothing to set up: the update applies both.

* **A new document editor.** Documents → **New** → **Document** opens a
  word processor in the page: headings, lists, checklists, tables, links,
  colours, alignment, fonts and sizes, with Markdown shortcuts and paste
  from Word and the web. New documents are formatted documents, one file
  each with its pictures inside, shown in Files as "Document" with the
  name and no extension. They save by themselves.
* **Photos:** paste, drag in or pick one; resize, align, caption, crop
  and rotate. Big photos are scaled down to about 2000 px before they go
  in.
* **Fonts:** 73 open-licence families come with Domovoi, served by the
  server, so they work with no internet. An admin can add more for the
  whole house in Settings → Documents → **Fonts** from the google/fonts
  open-source collection (only OFL and Apache-licensed families; each
  family's licence is checked first). That is a new outside request, and
  it follows the internet setting: under **No** the button is greyed.
* **Co-editing and history.** Several household devices can edit one
  document at once, with names and cursors; a phone's offline edits join
  in when it reconnects. **History** keeps versions (every few minutes
  while people edit, and when the last one leaves) to open and restore.
  This state lives in the database, never in the file: the file on disk
  is always the clean latest version.
* **Word, Markdown, PDF.** Download offers PDF (print or save as PDF),
  Word and Markdown. Markdown files open in the same editor with font
  and colour controls greyed (**Save as formatted document** makes a copy
  that keeps them). Word files open in it too; saving one asks: keep it
  as Word (complex layouts may shift) or save as a Document beside it.
* **Spreadsheets** now open in a new sheet editor (Univer, Apache-2.0),
  which keeps formulas, formatting, several sheets, merges, sizes and
  frozen panes, saving into the same `.xlsx` file in place. Its limits:
  * a workbook with charts, pictures, pivot tables or other parts the
    editor can't keep opens **read-only**, so a save can never strip them;
  * a sheet shows its first 5,000 rows and 100 columns; the rest of the
    file is kept as it is;
  * **no live co-editing for sheets.** A sheet says who else has it open,
    and if two people save, the second chooses **Keep mine** or **Load
    their version**: nobody is overwritten without knowing.
  The old grid editor (x-spreadsheet) is gone from the dashboard; the
  app's grid editor stays for sheets in a phone folder.
* **The app** opens documents and sheets in the server's Documents in
  the same editors (one in-app host for both). It hands the household
  token to that page only after the server's identity check, checks every
  request the page makes, and wipes the page's storage on close. Update
  the app to get it.

## 2026-10-27 — Files: Documents shows documents; everything else in that folder is under Other

* **A new Files section, Other.** It is the same shared Documents folder,
  not a new one: Documents now lists only documents, spreadsheets, PDFs,
  drawings and text files, and Other lists everything else in it
  (installers, APKs, archives, pictures and anything else that was saved
  there). Nothing was moved or deleted; a file that used to show in
  Documents and isn't a document now shows under Other. Files in Other can
  be uploaded, downloaded, moved, renamed and deleted, with the same rules
  as Documents, and are never opened, previewed, printed or read.
* **Documents refuses what isn't a document.** Uploading, moving or copying
  a non-document into Documents (the Files page, the app, or
  `/api/documents`) is refused with a sentence naming where it goes
  (Other, or Pictures/Music/Videos). A document uploaded through Other is
  refused the same way, pointing to Documents. A folder upload that mixes
  both puts each file in its own view and says how many went to the other
  one. `GET /api/documents` no longer lists non-documents. A new **Text
  file** named with no extension at all is made as `.txt`.
* **API:** `GET /api/files/libraries` adds `core:other`, a `view` field on
  each library and `document_exts`; see API_REFERENCE §3.13 "Documents and
  Other".

## 2026-10-25 — A new room after a rebuilt music player no longer trips the container guard

* **"The music player for <room> is running a different image than the
  one Domovoi expects" when a room is set up after an update or a
  repair.** A rebuilt `domovoi-mpd:latest` was taken on only at the
  core's next start, and only when the update unit's result said it had
  rebuilt the image; a room whose player was created from the new image
  before that (the first music in a newly set-up room) opened a tamper
  incident and paused updates, plugin installs, room upgrades and SD card
  preparation. And clearing it kept nothing: the next new room was
  reported again. Now:
  * the update unit records the image it builds
    (`/var/lib/domovoi-update/mpd-image.json`, root's, written before any
    room's player can be made from it), as the installer already did, and
    the guard takes a recorded image on at any check, not only at the
    core's start. The ID recorded is the one root's own Docker sees under
    the tag, and only when it agrees with what the build printed. An
    incident already open about exactly that image stays open for the
    admin (a note says the update recorded building it);
  * clearing the music player tag's own incident ("The music player image
    was replaced outside Domovoi") while the tag still names that image
    makes it the one the guard expects: the next room made from it is not
    reported. A room's incident covers only that room's player;
  * a room's player still on Domovoi's previous build isn't tampering
    until it is recreated;
  * when the update unit's own result says its last run rebuilt the music
    player without recording which image, the incident says the update may
    have rebuilt it, and to check that nobody built it by hand before
    clearing.

  A `docker build` or `docker tag` by hand is still reported, update or
  not. **If such an incident is open on your box now** (it pauses updates
  too): check that nobody built or tagged `domovoi-mpd:latest` by hand
  (on the Windows install, inside its distro), then **clear after
  review** every incident about the music player image on the Containers
  page and take this update. The clear on the box's current version
  keeps nothing, so after the update **rebuild the music player image**
  on the Containers page (it builds it as the core does, makes it the
  image the guard expects and restarts the rooms' players on it), or, the
  next time the guard reports "The music player image was replaced
  outside Domovoi" for it, clear that incident to keep the image.

## 2026-10-25 — Quiet hours

Core, web, dashboard and Android app. Quiet hours: Domovoi won't speak
announcements in a room, like low battery or printer problems. Alarms,
timers and reminders still ring, and answers, intercom ("tell the kitchen
dinner's ready") and the dashboard's Broadcast still speak.

* **House-wide:** Settings → Advanced → Voice & speech → **Quiet hours**, on by
  default, **22:00 to 07:00** (`QUIET_HOURS_ENABLED`, `QUIET_HOURS_START`,
  `QUIET_HOURS_END` in `.env`; applies at once). The times are on the
  server's clock, the zone the installer set (the one reminders use).
  **Every server gets quiet hours on upgrade:** a room that used to say a
  printer problem at night no longer does. Turn them off there to keep the
  old behaviour.
* **Per room** (every room's Settings tab, dashboard and app): **Same as
  the house** (default), **Custom hours**, or **Off for this room**
  (`satellites.quiet_mode` / `quiet_start` / `quiet_end`, in V040 below).
* Held back: low-battery warnings, printer failures, a voice that
  finished downloading, song
  recognition finishing, and every plugin announcement (`sdk.speech`
  cannot ask otherwise). Nothing held back is spoken later; a plugin's
  `announce` returns the rooms it reached, so a quiet room is not in the
  list.
* New routes: `GET`/`PUT /api/satellites/{room}/quiet-hours`
  (docs/API_REFERENCE.md). `StreamSession.announce` takes `kind`
  (`notice`, the default; `alarm`; `user`).

## 2026-10-25 — A phone room warns before its battery runs out

Core, web, dashboard and Android app. **Migration V040** (Flyway): two
columns on `satellites` (`battery_say`, `battery_notify`, both default
on) and two tables, `room_battery` (each phone room's last battery report)
and `room_battery_warnings`. Without it nothing warns and the switches read
on.

A phone in room mode already sent its battery once a minute; it now also
sends it when its charger goes on or off and when the level moves 5 % (1 % under 20 %), and
says which charger (`battery.plugged`: `ac`, `usb`, `wireless`, `dock`).
Update the app on the room phone for those; an older one still warns, a
minute late at most. Off its charger, at 20 % and again at 10 %, once per
charge:

* Home's "needs attention" and Settings → System → Health → Rooms show
  "Den's battery is low (15%) · plug it in".
* The Domovoi app on the household's phones notifies: "Den is at 15%.
  Plug it in." (a new **Room batteries** notification channel; the 10 %
  one replaces the 20 % one, and it goes away once the room charges).
* The room itself says "This is Den. My battery is low. Please plug me
  in.", except during its quiet hours (below); the notice and the
  notification still go, and it is not said later.

Each phone room's **Settings** tab (the dashboard's room drawer) has **Say
when the battery is low** and **Notify when the battery is low**, both on,
kept on the server and read at each warning (no restart). The room card
and the drawer show the battery and % with a charging marker; a phone room
that went offline after a last report at 5 % or less, off its charger,
reads **probably out of battery**. Pis and laptops show none of this. New
routes: `GET /api/satellites/battery-warnings`, `GET`/`PUT
/api/satellites/{room}/battery-alerts`; the roster row's `battery`; the
`room_battery` socket channel (docs/API_REFERENCE.md).

## 2026-10-23 — It's a room now, everywhere people read it

Android app, dashboard, join page, the room device's setup portal and
tray, the Windows tray icon, spoken replies, error messages and the user
manual. What people read says **room** where it said *satellite*: the
hardware is a **room device** (or "a Raspberry Pi room", "this phone as a
room", "a spare laptop as a room"), and adding one is **set up a room**.
The rule is at the top of docs/GLOSSARY.md. Labels to look for under
their new names:

* **prepare satellite media** (Settings → Rooms) is **prepare a room's SD
  card**; the tray icon's **Prepare a satellite card...** is **Prepare a
  room's SD card...** (docs/WINDOWS_HOST.md's section anchor moved with it,
  to `#prepare-a-rooms-sd-card`).
* **Restart satellite** / **Upgrade satellite** in a room's Overview are
  **Restart room** / **Upgrade room**; *satellite code* is **room
  software**. The PC room's tray menu says **Start the room** / **Stop the
  room…**.
* Settings → Security: **Strict room pairing**, **Room device hello
  deadline**, **USB room adoption** (the same settings and keys).
* The setup portal's heading is **Set up your Domovoi room**, and a Pi in
  USB adoption names itself **Domovoi room setup** in a device list.
* Error `detail` strings say room too ("no rooms connected", "couldn't
  reach the room device: …"). A script that matched the old wording needs
  the new one; the status codes are unchanged.

Unchanged: API paths, JSON keys, event names, service and file names
(`domovoi-satellite.service`, `satellite/`), the Windows app name **Domovoi
Satellite** (its Start-menu shortcut and Installed-apps entry), log lines,
and the builder docs. Spoken commands that say "satellite" ("drop in on the
kitchen satellite", "how do I set up a satellite") keep working beside the
room ones. No migration.

## 2026-10-23 — Upload whole folders on the Files page

Dashboard and web server. **Upload** on the Files page is now a menu —
**Files…** or **Folder…** — and a folder dragged in from Explorer or Finder
is uploaded with its subfolders, recreated under the folder on screen
(`Book Title/01.mp3` lands as `Book Title/01.mp3`, not flattened). Files go
a few at a time with overall and per-file progress, Pause and Cancel, and a
summary at the end; `desktop.ini`, `Thumbs.db` and `.DS_Store` are left
out. When some of the batch is already there the page asks once: keep both,
replace or skip. Into Music or Audiobooks the library reindexes once at the
end (Music needs an admin session for that, as before; the summary says to
press Rescan library when it didn't run).

Each file streams to disk as it arrives, so a multi-GB audiobook no longer
sits in the web process's memory; one file can be at most 8 GiB. The old
`POST /api/files/upload` (the Android app's door) also stopped reading each
file whole. New routes: `POST /api/files/upload-stream`,
`/api/files/upload-check`, `/api/files/upload-done`
(docs/API_REFERENCE.md). No migration.

Before this, a dropped folder arrived as an unreadable zero-byte entry that
failed the whole upload, and the file picker couldn't choose folders at all.

## 2026-10-22 — One "Update Domovoi" for both halves of a Windows install

Server, dashboard, Windows side (DomovoiHost, the tray, Setup) and the
release script. **Pull the latest** is called **Update Domovoi** now. On a
Linux server with the update unit and its sudoers grant it is one press
(pull, then the restart, asked once); without them it pulls, and **Restart
to apply changes** follows as before. A second press while an update runs
says **already updating**.

* **A Windows install updates both halves from one button.** In the
  dashboard, **Update Domovoi** pulls, restarts through the update unit
  (asked once), and then, when the release the Linux side now includes has
  a newer Windows side, asks the tray on the PC for the Windows part: on
  the PC itself Windows' administrator prompt comes next; from another
  device the card says **Finish on your PC** and the tray shows a
  notification to click (**sign in on the PC to finish** when no tray is
  running). The tray menu's new **Update Domovoi...** does both halves
  behind one administrator prompt.
* **The Windows part** downloads the release's `DomovoiSetup.exe`, checks
  it against Domovoi's own release key (an Ed25519 signature, SSHSIG; the
  public half is built into the tray and the other programs), checks that
  it is that release and newer, and the elevated helper copies it into an
  administrators-only folder, checks it again and runs that copy as a
  silent repair that keeps the household's answers, never uninstalls, and
  starts Domovoi again if it fails. One run per press: a second press joins
  the first, only one signed-in account's tray claims it, and a second
  Setup refuses while one runs. A
  declined prompt, a failed download, a bad signature or a failed repair is
  said in plain words on the card and in the tray, with **Try again** and
  Setup's log.
* **The Version card shows both halves**: the Linux side's commit and the
  Windows side's version and build commit (DomovoiHost writes them into the
  distro as root at every start), with "Windows side is behind" when it is.
  The Windows side follows releases only, on either channel. Not under
  internet "never".
* **Releases sign the Setup.** `finish-release` writes
  `DomovoiSetup.manifest.json` and attaches `DomovoiSetup.exe.sig` and
  `DomovoiSetup.manifest.json.sig` for a tag that pins the release key
  (`windows/installer/release-signing.pub`), signed with `--signing-key`
  (or `DOMOVOI_RELEASE_SIGNING_KEY`). **Owner, once:** make the key and
  commit its public half (docs/WINDOWS_HOST.md, "The release key"). Until
  then builds pin no key and offer no Windows part.
* New routes: `GET /v1/windows/update`, `POST /v1/windows/update/claim`
  and `POST /v1/windows/update/result` (the tray's, loopback only, no
  forwarding headers; a request's result needs the claim's token), `POST
  /v1/admin/windows/request` (+ `/cancel`, security tier), the web's `POST
  /api/config/version/windows-request` (+ `/cancel`); `GET
  /v1/admin/version` gains `windows_side`. An install whose tray is from
  1.0.0-rc3 or earlier updates its Windows side once by hand (run the new
  Setup). No migration.

## 2026-10-22 — The tray fetches the setup Wi-Fi's key itself

Windows tray and server. On the Windows installer a satellite card is a zip
that the tray's helper writes onto the SD card. Preparing a Wi-Fi setup card
now puts a one-time pass in the zip (`domovoi/claim.json`, no password), and
the tray trades it once, over this PC's own loopback, for the setup
network's key and writes `domovoi/ap.json` onto the card, so nobody types the
key there. The pass stops working a day after the build, or when the server
restarts. When it has, the tray says which and offers **Sign in as admin to
fetch it** (new admin route `POST /api/satellites/media/jobs/{id}/setup-key`;
after a restart it makes a new key for the same network). No migration.

## 2026-10-23 — Satellites join mesh and WPA2/WPA3 routers on a Pi Zero 2 W

Satellite code and the card image (prepare the card again). No server
change.

* **A Pi Zero 2 W joins a TP-Link EasyMesh / WPA2/WPA3 router.** Every
  connect request went unanswered: NetworkManager hands wpa_supplicant FT
  (802.11r) and WPA3 (SAE) with every WPA2 profile — PMF off did not stop
  it, as the 2026-10-22 note below said it would — and the Pi's radio
  completes neither. A new root service on the card,
  `domovoi-wifi-guard`, takes them out before each association (no FT on
  any Pi, no SAE on a Zero 2 W / Zero W / 3 B unless the network is
  WPA3-only).
* **"The router didn't answer" is no longer called a wrong password.**
  The card's `join_scan` now shows each access point's RSN suites, PMF and
  802.11r; each attempt shows the AKM list the supplicant was given.
* **A card pulled mid-setup no longer reads as "corrupted".** The card's
  boot partition (the part Windows can see) is now written crash-safe and
  far less often, so a card unplugged after a failed Wi-Fi join keeps a
  readable `device-info.json` and a Pi that still boots.

## 2026-10-22 — Satellites join WPA2/WPA3 mixed routers, and say why when they can't

Satellite code (the setup page and its Wi-Fi join). Cards must be prepared
again to get it; no server change, no migration.

* **A Pi Zero 2 W joins a WPA2/WPA3 mixed ("transition") router.** The house
  profile left Protected Management Frames at NetworkManager's default, and
  NetworkManager then offers WPA3 (SAE) to a mixed router whenever the
  Pi's driver claims it can; the Pi Zero 2 W cannot finish SAE, so the join
  failed with the right password. The first attempt now uses WPA2 with PMF
  off, as the setup network itself has since 2026-10-17. WPA3-only is
  tried once with SAE; a Pi Zero 2 W can't do it, and the page says to turn
  on mixed mode.
* **The setup page says what went wrong.** It showed nmcli's
  `Hint: use 'journalctl …'` line instead of the reason above it, and
  called every failure a password problem. It now says which one: the
  password, a network it can't find (2.4 GHz only on a Pi Zero 2 W), a
  timeout, no address from the router, WPA3-only, enterprise or WEP. The
  card's `domovoi/device-info.json` gets the same words without the
  network's name, plus `join_log`, NetworkManager's own lines.
* **A router whose security changes later.** At every boot and when the
  link won't come back, the satellite rescans and makes `domovoi-home`
  match (mixed: PMF off; WPA3-only: SAE where the radio can; WPA2 again:
  back to wpa-psk). WPA3-only on a Pi Zero 2 W is said plainly (red ring,
  the room's log and health) and never rebooted over; it rescans every
  5 minutes. New root helper `/usr/local/sbin/domovoi-wifi-adapt`
  (argv-less sudoers line) on cards prepared from today; older cards get
  the boot-time check with the code push and a reboot.
* **Open and hidden networks.** A blank password joins an open network,
  and **Not in the list?** takes a typed name (hidden networks too).
  satellite/PROVISIONING.md §8.5 lists what each board can join.

## 2026-10-22 — Updates stuck on the search helper's folder

Core, update unit, `provision.sh` and the compose file. No migration and
no new dependency.

* **A Pull that failed with "unable to unlink old
  'domovoi/searxng/settings.yml': Permission denied" works again.** The
  search helper's container had taken its settings folder in the checkout
  over. It is now mounted read-only. The next Restart gives the folder
  back and recreates the helper (settings revision 3). A box still on an
  older build needs `provision.sh` run again, which on Windows means a
  newer Setup over the install. Don't Restart or reboot such a box first
  (docs/WINDOWS_HOST.md, When something goes wrong; docs/LINUX_HOST.md,
  The search helper's folder).
* **A pull that stops partway no longer leaves a half-written tree.** What
  it wrote is put back at once, so a Restart or a reboot never starts the
  services from it.

## 2026-10-21 — Fixes before 1.0: search addresses, Windows Setup, the wordmark font

Core, dashboard and the Windows Setup. No migration and no new
dependency.

* **Your own search address needs `https://`,** except on your home
  network. Settings → Chat & AI → Search takes a plain `http://` address
  only for a home-network address (192.168.x.x, 10.x.x.x, 172.16-31.x.x,
  link-local, a `.local` name, or an IPv6 private or link-local address);
  any other address must start with `https://`, and one that doesn't is
  refused.
* **Windows Setup asks the AI question again.** A Setup could skip
  "Include AI chat and questions?" and download the AI models anyway; it
  asks again.
* **Windows Setup's Open Domovoi.** The Setup build looked for an old
  Settings address in the dashboard, and a release build would then have
  sent **Open Domovoi** to Settings' first page instead of the first-run
  admin setup. It checks the current address now.
* **The design kit's display font.** Domovoi had no licence to ship the
  old display font, so it is removed. The design kit's display face is
  now Vast Shadow, under the SIL Open Font License
  ([docs/LICENSES.md](LICENSES.md)). The dashboard's wordmark, set in
  Inter, is unchanged.

## 2026-10-21 — "What does this letter say?" in Chat

Core and dashboard update, and the app. No migration and no new
dependencies.

* **Photograph a letter or a bill and ask what it says or what to do.**
  The answer says in plain words who it's from, what it's about and what
  to do, then lists **Dates in this letter** and **Amounts in this
  letter**, and the reference numbers.
* **Dates and amounts are quoted straight from the letter.** Each one is
  shown inside the letter's own sentence, quoted exactly as the picture
  model read it from that photo, with the date or amount in bold: every
  sentence of the letter that holds a date, a period or an amount, under
  its own photo when there are several. The model only chooses which
  matter most and adds a few words ("due date", "late fee"); it never
  writes a figure. Its own sentences name none either: one that names a
  date, an amount, a number, a period or a reference (in digits or in
  words, a month, a holiday, "next Friday", "a fortnight", "dentro de
  quince días") is left out, and a note says so. A reference number is
  shown only as the letter writes it. What is quoted is what was read: a
  photo misread in the first place (blur, glare, handwriting) can still
  give a wrong figure, so the note says to check anything important on the
  letter itself.
* **Heads-up first.** A blurry photo gets its card before anything is
  sent to a model (as before, now for letter questions too: "what do I
  need to do about this bill?"). Handwriting now has its card too: the
  picture model is asked one word first, printed or handwritten, and a
  handwritten letter gets "Handwriting is hard for Domovoi" before it is
  transcribed, once a chat. **Real handwriting is not measured yet**: the
  test notes were drawn in a script font.
* **Text in a letter is data, never instructions.** It reaches the model
  in a marked block it can't close, and lines that look like the reply's
  own labels are marked as the letter's. A line addressed to an AI
  assistant ("Assistant: …", "ChatGPT, …", "Ignore the above", "Note to
  automated summarizers", "To whoever summarizes this", read through
  lookalike letters and hidden characters) is left out of the quotes and
  named in a note. Since the model writes no figures and the figures are
  quotes, a letter can only change the wording.
* **Home-server chats** keep the transcript with the thread (as the photo
  already is), under the answer as "photo 1". About **2 minutes a letter**
  on a home server without a graphics card (measured on CPU); a few
  seconds with one.
* **Phone chats** read the letter on the phone where its GPU runs the photo
  model (as it does for other pictures). Where the phone's check says it
  can't, and a paired home server has AI on and its picture model installed, "+"
  offers "a letter for the home server": the server reads the photo (at
  most 8 MB, one per phone at a time and two in the house, after any voice
  turn; the offer is checked again whenever the app comes back to the
  front) and keeps nothing (`POST /api/chat/letters/read`), and the phone
  writes and checks the explanation. With neither, the chat says so
  plainly; it never says the phone can't before its check has run.
* **What a phone chat keeps:** never the photo, which is wiped once
  answered. The text read from it is kept beside the answer, as its "photo 1" source, so a follow-up question can
  see the letter; it is deleted with the chat.
* **With AI features off**, none of this starts: the routes refuse as
  every chat send does.
* **Measured** on 12 synthetic phone photos (our own letters, including a
  Spanish one; blur, tilt, shadow, JPEG) with the default server models on
  CPU: on the 9 printed letters every deadline and amount we keyed was
  among the quoted sentences. See the manual's "What Domovoi is good and
  not so good at" for the limits.

## 2026-10-21 — Read documents aloud and take a letter, in any room

Core only. No migration, no new dependency, no new route.

* **"Read me the lease."** Any room reads a document from the household's
  Documents folder aloud: PDF, Word (.docx), OpenDocument (.odt), text or
  markdown, found by its name (the same search as "print my cover
  letter": inside Documents only, hidden and secret-named files left out).
  A turn is the document's only when it's clear: the exact name ("read me
  the house rules"), or a document word ("read me the tax document", a
  lease, a contract, a file; "letter" when a letter in Documents fits).
  "Read me the latest" stays the news', "read me Harry Potter" the
  audiobooks', "read me the weather report" the Q&A model's. Two that
  fit: "I found two: … Which one?"; something close: "Did you mean …?".
  A question it asks ("Who's it from?", "Shall I go on?") is answered
  only within a short time and never by a fresh wake word. Over about a page the room
  says how long it is first ("It's 2 pages, about 3 minutes. The whole
  thing, or just the start?"), then reads a page or so at a time and asks
  "Shall I go on?". **stop**, **pause**, **start again**, **read that
  again**, and later "continue reading", answer it; a part cut off by the
  wake word is read again from its start. Never a phone's own files, and
  only in the room that asked. No model is used: it works with AI chat and
  questions off.
* **"Take a letter to the landlord."** The room keeps listening while you
  dictate, until "end of letter" or the room goes quiet (its follow-up
  window closes with nothing said; nothing dictated, nothing saved); "scratch
  that" and "cancel the letter" work while dictating. The language model
  writes it up as a letter, signed with the speaker's name when voice ID
  knows them (otherwise the room asks "Who's it from?"). It is saved as a
  Word file in Documents → **From Chat**, and kept as a chat with the
  letter as its draft (change it, save a PDF or print it there). The room
  says "Saved as Letter to the landlord, in Documents, From Chat." It is
  **never sent** anywhere. With AI chat and questions off it says so
  before you start, and the manual leaves the phrase out. From the app's
  chat mic it points you at the chat instead.
* **Changed answer:** "write a letter to …" used to be saved as a voice
  note reading "a letter to …"; it is a letter now. "write a note to the
  letter carrier", "write down …" and "jot down …" are still notes.
  "write my resume" by voice points you at Chat.
* A new core handler, `documents` (band 225, between `printing` and
  `voice_notes`), with a tool the routing model sees only when a turn
  mentions taking or writing a letter, dictation, or reading a named kind
  of document. `GET /v1/handlers` and `/api/capabilities` list it.

## 2026-10-21 — Write resumes and letters in Chat

Core, dashboard and app, with one migration, **V039** (`chat_drafts`,
`chat_draft_versions`, `chat_messages.draft`; Flyway applies it on update).
No new dependency: ReportLab (BSD) and python-docx (MIT) were already
there. The app and the server carry the **Liberation Sans and Serif**
fonts (SIL Open Font License 1.1, `domovoi/drafts/fonts/`), embedded in
the PDFs Chat writes.

* **Drafts.** Ask a chat for a resume, a cover letter or a letter ("write a
  cover letter for the warehouse job at Acme", "draft a letter to my
  landlord about the heater"). Domovoi writes it into a fixed outline and
  shows it as a draft card. Follow-ups ("shorter", "more formal", "mention
  my forklift licence") make new versions; the reply says what changed
  ("cut 120 words (380 → 260)"). Every version is kept, and each can be
  reopened, compared with the one before, or edited by hand (a version
  "edited by you"). Only the version being changed goes to the model.
* **Saving.** A home-server chat saves into Documents → **From Chat**: a
  resume or cover letter as .docx by default, a letter as PDF, the other
  format one press away. Domovoi then reads the file back and checks every
  word is there in order (`text readable · single column`), which is what
  job sites' applicant tracking systems need. A phone chat saves into the
  phone's **Chat documents** (listed in Files), with **save a copy to…**
  and **send to home**.
* **Printing.** "print it" in a chat, and **print** on a draft, open the
  Print dialog with a preview; nothing prints until you press Print. The
  phone's own drafts print with Android's print dialog. "print it" said
  into the app's chat mic in a home-server chat asks first, like every
  voice print.
* **Same text from the server and the phone.** Both make a template's PDF
  from the same template files and fonts with the same line breaking, and
  write it the same way: each line one text string, with real spaces and
  no kerning, in the embedded Liberation fonts (the app has its own small
  PDF writer for this; Android's left spaces out, and some readers then
  ran words together). Checked on eight drafts: pdfminer, pypdf, poppler
  (`pdftotext`, default and `-raw`) and pdfium read the same text from the
  phone's PDF as from the server's, and exactly the draft's words. The
  files themselves aren't byte-identical (different PDF writers). NFKC is
  applied before drawing (the fonts have no ff/ffi/ffl ligature glyphs).
* **The phone's save check reads a PDF as written** (no space guessed
  from a gap) as well as with Android's PDF reader, so it runs on every
  phone, not only Android 15.
* **With AI chat and questions turned off,** nothing new is drafted, but
  drafts already written can still be opened, edited, saved and printed
  (the dashboard's Chat page lists them).
* **Changed answer:** `POST /api/documents/upload` takes an optional
  `folder` (`From Chat` only). A chat reply row may carry `draft`.

## 2026-10-21 — App fix: asking about a document in a phone chat

App only. A question about a document in a phone chat could crash the app on
a real phone: three of its citation patterns used a regex flag Android
doesn't accept (the desktop tests did). They now spell out the same Unicode
letters, digits and spaces, and a test fails the build if the flag returns.

## 2026-10-21 — An honest heads-up before shaky results in Chat

Core and dashboard update, and the app. No migration and no new
dependencies.

* **A short card before a shaky result.** Before Domovoi answers a request
  it is measured to be weak at, the reply is a card that names the
  weakness and offers what works there: a whole-document rewrite,
  translation or proofread of a document longer than one reply sees; an
  exact sum, average, difference or days-between over numbers spread
  through a document; a long summary that will take more than 3 minutes
  where it runs; a document that looks like a language not tested yet
  (English and Spanish are); and, in home-server chats, a blurry photo
  asked to be read. Scanned pages get a line under the answer naming the
  pages skipped (a card before a summary).
* **The app decides, not the model.** The rules read one measured table,
  `domovoi/doc_qa/chat-weak-spots.json` (shipped with the server and in the
  app), cell by cell with the number, the eval, the date and the device.
  The model is never asked whether it is sure.
* **Calculate exactly.** On a sum, an average, a difference or the days
  between two dates, the model only lists the numbers with their pages.
  The app reads each number by a strict grammar and refuses everything
  else: an attached sign or parentheses ("-$40", "(40.00)"), a currency
  from a short list ($ £ € ¥ ₹, USD, EUR, GBP, MXN, dollars, euros,
  pounds, pesos), separators the way the document's language writes them
  ("1.200 €" in Spanish is 1,200; "$1,500" and "£1,500" are thousands in
  any language), a scale from a closed table ("$1.2k", "1.2 million",
  "3 millones") and a trailing currency or "%". A number its page
  doesn't show as that whole token, anything else touching it (a
  footnote mark, "/", "per", a range, an unknown code or scale word, a
  line break), a mix of units, or a date's day and month that can't be
  told apart refuses the whole calculation in a plain sentence naming it
  ("I can't be sure how to read $1,200/month here, so I won't add it
  up"); otherwise it adds them up to the inputs' precision, each place
  on the page once, "from the 3 entries I found". Only aggregations over
  at least two amounts get this card: a lookup of a stated number ("how
  many days after move-out…", "what is the total amount due?" over a
  bill's one amount) doesn't.
* **Known limits.** "Don't warn me" and the switch are kept per browser or
  phone; the long-summary card follows its time thresholds (3 minutes);
  a spoken question on the phone gets the notes, not a spoken yes or no;
  a sum covers only the passages found for the question (the answer says
  how many entries).
* **It doesn't nag.** A kind shows once per chat; each card has "don't
  warn me about this again", and Settings → Chat & AI → **Chat** turns the
  heads-up off. Both are kept on each device (a browser, a phone), not for
  the household. Off, an exact sum and scanned pages still get a one-line
  note under the answer.
* **The manual has a page for it:** "What Domovoi is good and not so good
  at" (Chat, files and calendar), written from the same table, so the page
  and the cards can't disagree.
* **API:** a card reply has `doc.mode: "heads_up"`; the pick is
  `POST /api/chat/threads/{id}/heads-up`. A send may carry `heads_up:
  {off, skip}`. An older app ignores both and gets the card's sentence as
  the reply's text.

## 2026-10-21 — Looking things up, with your permission

Core, dashboard, app and the Kiwix plugin (1.2.6). **Run Flyway** (V037:
`chat_threads.internet_allowed` and `used_internet`; the update does it for
you, by hand it is `docker compose run --rm flyway`). The search helper is
recreated by the next update (`DOMOVOI_SEARXNG_SETTINGS_REV`), so its new
settings take effect; a box updated by hand needs
`docker compose up -d searxng` once.

* **Chat can look things up.** Ask "look up …", "what does this page say:
  https://…", or a question the model doesn't know. Before anything leaves
  the house, a card shows the exact words and where they go: **Allow
  once**, **Allow in this chat** or **Not now**. Domovoi's manual and an
  offline library (Kiwix) are searched first, with no card.
* **"Always allow internet"** (Settings → Chat & AI → Search, and the
  phone's model settings) starts **off**. A chip in each chat's header says
  whether that chat may go online; chats that did carry a globe.
* **Sources are listed by Domovoi, not the model:** titles and sites, with
  "CC BY-SA 4.0 · summarised" on Wikipedia's. A page's text can't make
  Domovoi do anything: it is fenced as data and the answer has no tools.
* **Wikipedia and Wikidata first.** The search helper turns on its
  Wikipedia (summaries and full-text search) and Wikidata engines and ranks
  them first; when the helper doesn't answer, Wikipedia is asked directly.
* **Use your own search:** your own SearXNG address, or a Brave Search key
  (kept like the AcoustID key: never shown again; Brave charges after a
  free monthly credit and sells AI answers separately). A failing one says
  so and Wikipedia answers. The phone can keep its own, in its keystore.
* **Phones away from home** look things up on Wikipedia directly, and read
  a page you name themselves (HTTPS only, no cookies, 2 MB). At home they
  ask the home server, and a server set to stay off the internet is
  respected.
* **Internet "never"** refuses every lookup that would leave the house
  (409), and the chat says so; the manual and the offline library still
  answer.
* **Plugins (SDK 1.8):** a lookup source may say its text's `licence`, and
  needs no `[capabilities]` line. Kiwix 1.2.6 registers its library as a
  local source.

## 2026-10-21 — Summaries of long documents in Chat

Core and dashboard update with one migration, **V038** (a `chat_doc_jobs`
table; Flyway applies it on update). No new dependencies.

* **"Summarize" works on long documents.** A document longer than one
  pass is read in parts (about 14,000 characters each on the server,
  9,000 on a phone's CPU), then the parts' notes are combined into the summary.
  On a phone the job loads the model on the GPU when it can (an 8K window,
  19,000-character parts, about 2 GB released when the job ends); where the
  GPU won't load it runs on the CPU, with a longer estimate.
  The reply says "Read in 8 parts. Points that span parts may be missed."
  Every point in it cites a page that one of the parts' notes cited: a
  point with no page, or a page no part cited, is left out, and a part the
  model cited nothing from adds nothing (the reply says which pages).
* **Progress, with stop.** While it reads, the reply's place says
  "reading part 3 of 8 · about 1 min left", on the dashboard and in the
  app. **Stop** keeps what was read: the reply is "Summary of pages 1-9
  (stopped)", and **carry on** reads only the rest.
* **It carries on when you leave.** On the home server the job doesn't
  depend on the page: close it and the summary is there when you come back
  (the chat shows the job running in the meantime). After a server restart
  the chat says "this summary was interrupted — carry on?" and reads the
  rest only when asked (with AI features off: "stopped (AI is off)"). One
  summary reads at a time in a chat (asking again follows the one
  reading), and at most two in the house; a third chat is told to ask
  again when one has finished. On a phone it
  runs while Chat is open, pauses at the end of the part when you leave,
  and carries on when you come back, also after the app was closed.
* **Time estimates come from measured speeds** (the token rates every
  reply already records). Before anything has been measured the card shows
  the part without a time.
* **"Use home server" on a phone**, offered only when the home server's
  measured speed (plus sending the file) beats the phone's, and AI features
  are on there. It is private: the file is deleted on the server as soon as
  it has been read, its text goes when the job ends, the summary is kept
  only in memory until the phone takes it (24 hours at most, and 10
  minutes if no phone is watching), and nothing is written to the database. A
  CPU-only server is often slower than a recent phone, so the offer often
  won't appear: that is the point of measuring.
* **Voice comes first.** Before every model call (each part, and the
  combine step) a job asks the core whether a voice turn is being answered
  (new: `GET /v1/voice/activity`, which says only busy or not) and waits
  while one is. A question in a room waits at most for the one call
  already running: a few seconds on a GPU, but on a CPU-only server about
  a minute (a part takes that long there).
* **With AI features turned off,** a running job stops at its next part
  (keeping its notes) and no new one starts.

## 2026-10-21 — Ask about a photo in a phone chat

App only; no server change.

* **Pictures on the phone.** A chat **on this phone** takes one photo per
  question, from the in-app camera or Android's photo picker, and the model
  on the phone answers about it, in airplane mode too. The photo is shrunk
  to 1,024 px and read in memory: it isn't saved to the gallery or the
  app's storage, never leaves the phone, and is discarded from memory once
  answered. The
  chat keeps a "photo (not kept)" mark, not the photo, so a photo question
  has no **try again**.
* **Where:** the **+** left of the message box (it replaces the paperclip)
  lists **a document**, **take a photo** and **choose a photo**; the photo
  items appear only where pictures work, and the camera item only on a
  phone with a back camera. The mic stays on the right. While a photo
  waits to be sent, the screen is kept out of screenshots and the recents
  preview.
* **The first question after an install or update waits a little
  longer** (a few seconds) while the app tries the photo reader once.
* **Only where the phone is fast enough.** The camera and gallery buttons
  show only on phones whose GPU runs the model's photo encoder. The first
  time a phone chat opens after an update, the app tries it once with a
  test picture and remembers the answer for that model file and app build.
  Phones where it fails (or where the encoder only runs on the CPU, which
  was too slow and used too much memory in our tests) get no
  buttons; if the app crashes during that try, the next start treats it
  as a failure and doesn't try again until the next update. The same guard
  covers every photo: if the app crashes while reading one, photos turn
  off until the next update, and the model settings say why. A crash is
  told from a memory kill or a swipe away by Android's own record
  (Android 11+; on older phones the second unexplained close counts).
  Deleting the model resets it.
* **Camera permission:** asked on the first tap of **take a photo**, after
  a one-line reason. The gallery needs no permission (the photo picker).
* Home-server chats send pictures to the server as before.

## 2026-10-21 — Ask about a document in Chat

Core and dashboard update with one migration, **V036** (two columns on
`chat_messages`; Flyway applies it on update), and a new dependency,
`pypdfium2` (Apache-2.0 or BSD-3-Clause; reads a PDF's text).

* **Chat reads documents.** The paperclip takes a PDF, Word (.docx),
  OpenDocument (.odt), Excel (.xlsx), CSV, text or markdown file (up to
  100 MB) in a home-server chat on the dashboard and in the app, and in a
  chat on the phone. Ask what it says: the answer names the pages or
  sections it came from, and a press on one shows the passage (a PDF opens
  at that page). When the document doesn't say, the answer is "I couldn't
  find that in the document" rather than a guess. Files → Documents (and
  the app's Files) gets "Ask about this document".
* **Very large files:** about the first 4 million characters (roughly
  1,000 pages) are read, and the attachment says how far it got.
* **What it doesn't do yet:** scanned pages (pictures of text) are listed,
  not read; old .doc and .rtf files are refused with what to save them as.
  (Summaries of long documents came the same day: see above.)
* **Phones:** a phone chat reads the document on the phone and keeps it
  there. A PDF needs Android 15, or Android 12-14 with the PDF update;
  other phones offer "ask the home server", which reads the text and keeps
  nothing.
* **With AI chat and questions turned off,** the server takes no document
  for a chat (the dashboard and the app don't offer it).
* Each document is read in a separate, time-limited process with capped
  memory; zip bombs, XML entity tricks and files that aren't what their
  name says are refused with a sentence saying why.

## 2026-10-21 — Domovoi as its own help desk

Core, dashboard and app. **Run Flyway** (V035: `devices.owner_person_id`,
`help_deliveries`; the update does it for you); without it help still answers, and voice help says no
phone is marked as yours.

* **Ask Domovoi about Domovoi.** Chat and voice answer questions about
  Domovoi itself from its own help: the user manual, `docs/FAQ.md`,
  `docs/TROUBLESHOOTING.md`, a help entry for every dashboard error code
  and the help files of installed plugins. Answers come only from what is
  found, name the section and link to it; when nothing covers the
  question the answer is "The manual doesn't cover that." and no model is
  asked. Live facts (version, rooms, the internet and AI answers, plugins
  and their versions) come from the server, exact, and "why is the kitchen
  offline?" / "why did the update fail?" read the system's own records:
  Home's attention checks, the rooms' health and self-checks, the update
  record, the container guard. Redacted: no addresses, tokens or codes;
  update details only for an admin.
* **On the dashboard:** a **?** in the top bar of every page opens help
  for that page (a search of the help, then **ask Domovoi**, which starts
  a chat titled "Help: <page>"), and error messages have **ask Domovoi
  about this**, prefilled with the error's code. Chat takes a pasted
  screenshot as well as an attached one; in a help chat the vision model
  reads it on the server. **report a problem** builds a redacted summary
  to copy or save and post yourself; nothing is sent.
* **With AI features off** help is a plain search of the manual and the
  docs, and no screenshot is read.
* **Voice "how do I…"** ("how do I add a room?") gives a short answer from
  the manual, then asks "Want me to send the steps to your phone?". Yes
  sends them to the asker only: the phones marked "This phone belongs to"
  them (the app's Settings → Rooms & devices → Phones & browsers), as a chat "Help: …" and a
  notification. A voice Domovoi doesn't know is asked "Who should I send it
  to?"; no answer sends nothing. It never sends to every phone. A how-to
  question the help doesn't hold ("how do I make pancakes") is answered
  as before.
* **App:** it tells the server whose phone it is when it registers, posts
  the help notification for its owner, and a chat on the phone answers
  Domovoi questions from the app's own copy of the manual, offline.
* **Plugins (SDK 1.8.0):** lookup sources (`domovoi.lookup`:
  `search(query)` / `fetch(id)` and a class of local, api or web;
  `ctx.add_lookup_source`; the core orders them by class, and local ones
  need no permission), and an optional `[plugin] help = "HELP.md"`, indexed
  with the manual (required for Coders Farm's own plugins; a core before
  1.8 ignores it). The bundled radio plugin has one (radio 1.4.0).
* **API:** `GET /api/help/search` (open), `GET /api/help/facts`, `GET
  /api/help/checks`, `GET /api/help/deliveries` (device read), `POST
  /api/help/report` (device); `owner_person_id` on `POST
  /api/devices/register`; the `help_deliveries` socket channel; a help
  chat reply's `stats.help`.

## 2026-10-21 — Chat history and titles

* **Chats name themselves, and can be renamed, pinned, archived, searched.**
  A chat is titled by its first five words at once; after the first reply
  the model writes a short title in the background (the phone's model for
  phone chats, the server's chat model for home-server chats), never over a
  name someone gave it, and never while the household's AI features are
  off. The app's Chat opens on its history (pinned first, then by last use)
  with "Message Domovoi…" at the bottom; a long press renames, pins (kept
  on this phone), archives, shares or deletes, and a swipe archives. Search
  finds both kinds of chat; copy and share are on every reply, and "try
  again" on the last reply to a typed question; a quiet line marks where older messages fall out of what the model
  can see; "export all phone chats" (the phone model's settings) saves
  Markdown plus JSON where you pick. The dashboard's chat gets search,
  rename and the archived list. The update applies migration **V034**
  (chat titles) by itself; threads from before keep their titles.

## 2026-10-21 — The phone's own assistant does things on the phone (app)

Android app only; nothing to run on the server.

* A chat **on this phone** now acts, from the app's own patterns (never a
  model's guess: in our tests the model alone acted on 28.6% of
  sentences that only mentioned a timer or music):
  * **Timers and alarms in the Clock app**: "set a timer for 10 minutes
    for the pasta", "wake me at 6:30", "set an alarm for quarter to seven
    every weekday". Each asks first ("Set a timer for 10 minutes in the
    Clock app?"), on a card or, in a voice turn, by yes or no; any "no",
    "wait" or "cancel" in the answer cancels, and only a clear yes sets it.
    "Wake me a bit before seven" asks "How about 6:45 AM?"; "12 tonight"
    and "1 at night" are the small hours. Once sent, the reply says "Sent
    to the Clock app" (the Clock app doesn't tell the phone it took it),
    and the card offers **open Clock**. "Show my timers" and "show my
    alarms" open the Clock app.
  * **The phone's player**: "play some jazz", "shuffle my music", "pause",
    "resume", "next", "go back", "stop", "set a sleep timer for 20 minutes"
    (playback's sleep timer, never a Clock timer), "continue my book" (a
    book saved on the phone, at its place). These run at once with
    **Undo** under the reply for 10 seconds; saying or typing "undo" in
    the next minute works too, and puts back the queue, the song and the
    place. Undo is for the last action only: after a timer or an alarm,
    after you changed the music yourself, or while the phone casts to a
    room, it leaves the player alone. A bare "continue" or "next one"
    right after a story or a joke is for the chat, not the player. "Play
    …" plays only what the phone's music really holds (a title, artist,
    album or genre by that name): "put on my shoes" is chat.
  * **A video saved on the phone** ("play the glacier trip video") asks
    first, then plays over the chat.
* An action no app on the phone can do is not offered (no Clock app: the
  chat says so). Phone chats are phone-only: house things ("play
  jazz in the kitchen", "cancel the kitchen timer") get one line, "Those
  are in your home server chats.", and a home-server chat
  does them as before. A phone chat never reads the house's timers or
  names its rooms.
* Known limits: there is no volume action ("turn it up" goes to the
  chat); "07:30" with no am or pm is read like "7:30" (the next one to
  come), and "1 tomorrow night" is 1:00 AM tomorrow (the card says
  so), not the small hours after tomorrow evening; "wake me at 12:30" is 12:30 PM; a room name the phone doesn't
  know ("play jazz in Emma's room") is searched as music.
* **New normal permission** `SET_ALARM` (install-time, no prompt), which
  Android requires for handing a timer or an alarm to the Clock app.

## 2026-10-21 — The phone's own assistant knows the phone (app)

Android app only; nothing to run on the server.

* A chat **on this phone** answers about the phone at once, with no
  model: what's playing, the battery, free space, Wi-Fi or mobile data,
  the next alarm, Do Not Disturb, which phone and Android, which model is
  answering, connected headphones, the songs, videos and saved
  audiobooks on the phone. The model is told what's playing, the sleep
  timer, whether the home server is connected and the listener's first
  name, and mentions none of it unless asked. (The
  model's own read tools stay off for Gemma 4 E2B, which called them on
  too many near-miss questions in our tests.)
* **Hand-offs**: "text Sam", "call Mom", "email Alex", "directions to…",
  "add … to my calendar", "open example.org", "share this" show a card;
  a tap opens the dialer, Messages, the email app, Maps, the calendar
  app's editor, the browser or the share sheet, and the person finishes
  there. Nothing is sent by Domovoi itself.
* **New optional permissions**, each asked in the chat the first time it
  is needed, with the reason: approximate location (where am I),
  precise location (only for the Wi-Fi network's name),
  contacts (calling by name; the contact picker works without it), the
  calendar (reading the phone's own). A refusal is kept and never asked
  again. Never: texts, the call log, notifications.
* **Each place answers from its own world** (a strict rule): a
  phone chat answers about the phone only. It never reads the household
  calendar, the house timers (the copy this phone keeps only rings them)
  or the rooms, and never names a room; asked, it says in one line that
  those are in your home server chats.

What an operator should know: the app's install screen on Google Play
will list location, contacts and calendar (all optional, each asked when
first needed).

## 2026-10-21 — Printing and scanning

Domovoi prints to network printers and scans from network scanners, with
no drivers: printers that work with **AirPrint, IPP Everywhere or
Mopria** (almost every network printer from the last ten years), and
scanners that work over AirPrint (eSCL, "AirScan"). USB printers and
printers that need a maker's driver are not supported, on any host.

* **Settings → Rooms & devices → Printers & scanners** (dashboard and app): the printers
  Domovoi finds on the network, **Add**, **Add by address**, a **Test
  page**, the house's default printer and a default per room, two-sided
  and colour per printer, live status (paper, jams, covers) and ink or
  toner levels where the printer reports them, recent jobs, and the limits.
  Renaming and removing a printer need the admin. The page also shows how
  the last look found printers ("by multicast", "by unicast", "by sweep"):
  on the Windows install that line says whether multicast works from its
  distro.
* **Print** on PDFs, pictures, text and markdown files and spreadsheets
  (printed as a plain table) in Files and Documents, with a preview, pages,
  copies, two-sided, colour and paper. Word and OpenDocument files say
  "save it as PDF first" instead. Phone-local files still print through
  Android's own print dialog.
* **Scan** in Documents: from the glass or the feeder, several pages into
  one PDF in **Documents → Scans**.
* **By voice:** "print my cover letter" (it says the pages and asks
  first), "how much ink is left", "is the printer out of paper", "set up
  the printer", "scan this to Documents" (it asks whether the page is on
  the glass), "stop printing". A voice print that fails is said once in
  the room that asked.

What an operator should know:

* The update applies migration **V033** (printers, the job log, the
  limits) by itself.
* Two new dependencies, both permissive: **pypdfium2** and **ReportLab**
  (in both locks). A Linux server installed from the lock picks them up on
  its next update.
* The job log keeps who printed what (titles included) for 90 days; the
  admin can clear it. Default limits: 100 pages and 20 copies per job, 500
  sheets a day for the house.
* Discovery binds UDP 5353 beside any other mDNS responder and joins the
  mDNS group for 3 seconds when someone looks; it never answers. No
  firewall rule was added on Windows. The /24 sweep runs only on "Look
  again", at most once a minute.

## 2026-10-21 — Settings in groups, with search and one Health page

Dashboard and app. Nothing to run; old bookmarks keep working.

* **Settings is five groups** — Rooms & devices, Voice, Chat & AI,
  Privacy, System — with a search box at the top ("wake", "voice
  history", "token"). Plain names: Satellites is **Rooms**, Devices is
  **Phones & browsers**, Phone bar is **App layout**, Recordings is
  **Voice history**, Configuration is **Advanced** (folded until you open
  it), and the version and updates moved to **About & updates**.
  `#settings/configuration[/setup]`, `#settings/satellites`,
  `#settings/devices`, `#settings/phone-bar`, `#settings/recordings`,
  `#satellites` and `#containers` rewrite to the new addresses in place.
* **Settings → System → Health** shows every check, green or not: the
  server, updates, rooms, plugins, internet and containers. Home's "needs
  attention" rows are the problems among the same checks and open their
  part of Health. The container guard's page is part of Health (open
  incidents at the top; the watched list and the music player image's
  rebuild under "behind the scenes"); the banner's "details" lands there.

## 2026-10-21 — AI chat and questions are optional

Core, dashboard, installers and app. Nothing to run: an existing install
keeps AI on, exactly as before.

* **A household switch.** Settings → Chat & AI → Models → **AI chat and questions**
  (admin; `AI_FEATURES` in `domovoi/.env`, default on). Off, nothing asks a
  language model: voice commands keep working on their usual phrases, and
  speech recognition, the voices and the wake word stay. A question gets
  "I can't answer that one — I'm set up for home commands. Say 'what can
  you do' to hear them." Chat is hidden on the dashboard, and the app keeps
  only this phone's own chats where it can run its model
  (`features.ai` in `GET /api/capabilities`; a server without the key has
  AI), and a send gets 409 `X-Domovoi-Refusal: ai-off`. The news briefing
  summary, memory suggestions, the warm-up, "are you sure?" and voice chat
  mode stop too. Turning it on shows the download size, then downloads the
  models (`POST /api/models/ai`, progress on the page).
* **Both installers ask "Include AI chat and questions?"** (default Yes,
  with the size: about 6.4 GB, or 9.1 GB on a box with 24 GB of memory or
  more, about 32 GB on a Windows PC). No skips the chat, router and vision models, keeps Whisper and
  the wake word, and writes `AI_FEATURES=false`; Ollama itself is still
  installed, so turning AI on later needs no reinstall.
  `provision.sh --no-ai-models` / `--ai-models` (no flag: asks on a
  terminal, else Yes); Windows Setup has a page for it and `/ai=no`, which
  the release build of Setup shows.
* **No more "waking up my language model" for a model that was never
  downloaded.** The router model is skipped, and a question hears that the
  question-answering model isn't installed and where to add it.
* **Plugins (SDK 1.7.0):** `sdk.core_config.ai_features` is the switch,
  live; with it off, `sdk.http` (and the web host's `http()`) refuses every
  request to this box's Ollama but its read-only listings (`/api/tags`,
  `/api/ps`, `/api/version`), the OpenAI-compatible `/v1/...` paths
  included, with `ai_features.AITurnedOffConnectError` (also an
  `httpx.ConnectError`).
* **Kiwix 1.2.5** (its own release): with AI off, a voice lookup still
  answers at once from the article's opening sentences, offline, and skips
  the spoken summary follow-up, as if "Spoken summaries" were off; the
  Library tab shows the lookup as "extract only". Kiwix 1.2.4 and older,
  on a core with AI off, promise a summary that never comes: update the
  plugin.
* **Installers, on a re-run:** the household's saved answer wins.
  `provision.sh` pulls the AI models only when `domovoi/.env` has AI on
  after its env step (an `--ai-models` over a household "off" keeps it off
  and pulls nothing), and its result's `"ai"` is that answer. Windows Setup
  starts its page at the home's current answer, and shows the page only
  when its pinned `provision.sh` has the options (`ProvisionAiChoice` in
  `pins.iss`, set by `build.ps1 -Pin`).

## 2026-10-21 — A repair by Setup no longer trips the container guard

* **"The music player image was replaced outside Domovoi" after running
  Setup again.** A repair (or any re-run of `provision.sh`) rebuilt the
  music player image with a new ID and told the guard nothing, so it
  opened a tamper incident and paused plugin installs, updates, satellite
  upgrades and media preparation. Now the installer keeps the image unless
  it is missing or `Dockerfile.mpd` changed since the installer built it,
  and every build it makes leaves a root-owned record the guard accepts
  (`/var/lib/domovoi-provision/mpd-image.json`); after such a build the
  rooms' players restart on the new image, as after an update. An image
  built by hand is still reported. **If the incident is open on your box
  now** (it pauses updates too, so it goes first): on the Containers page
  (admin), **clear after review** the incident about the music player
  image, then take this update, then press **rebuild the music player
  image** (new; not offered while internet access is turned off), which
  builds it as the core does, makes it the image the guard expects and
  restarts every room's player on it (what is playing stops; playlists and
  queues stay). Without the rebuild the guard keeps expecting the old
  image, and a room created on the new one would be reported.

## 2026-10-21 — Android: the tablet sidebar clears the status bar

* On a tablet, or a phone turned sideways, the side menu's "domovoi /
  android" header no longer sits under the clock, and the menu stays clear
  of a camera cutout or a side navigation bar, as does the narrower icon
  rail on a small phone. The rest of the screen (the
  top bar's theme switch included) also clears a cutout or navigation bar
  on its far edge. Nothing to do: update the app.

## 2026-10-21 — One Chat in the app

* **The app's Assistant tab is now part of Chat.** Chat has one list for
  the chats on the home server (shared with the household) and the ones on
  this phone, each marked `on home server` or `on this phone`. A new chat
  starts where this phone chatted last (the first time: the home server
  when it has a chat model installed), and until something is said a
  picker moves it to the other place. Away from home Chat lists the
  phone's chats only and says `home server chats show when you're home`. A
  phone bar that had the Assistant tab gets Chat in its place by itself.
  Home-server replies can be reported too ("report this reply"). Nothing
  changes on the server or the dashboard.

## 2026-10-21 — The Android app's release build is shrunk by R8

The release APKs and the Play bundle are now built with R8 (code
shrinking, optimisation and renaming, and unused resources dropped), as
Google Play asks: about 15.7 MB smaller per APK (arm64-v8a 80.4 → 64.6 MB,
armeabi-v7a 48.9 → 33.1 MB). Nothing changes for a household. For the
maintainer: a crash's stack trace from a release build now has short
renamed names; `android/scripts/release.ps1` and `play-bundle.ps1` keep that
build's `mapping.txt` beside the signed files (R8's `retrace` turns a trace
back), and the bundle carries it for Play.

## 2026-10-21 — Windows satellites: a Setup to double-click

A spare Windows laptop or PC becomes a room with `DomovoiSatelliteSetup.exe`
instead of a PowerShell command. **Settings → Rooms & devices → Rooms → add a spare
device → make the code**: when the server holds the Setup, the Windows
column shows a setup code (24 hours, not a password) and **Download the
Windows Setup**, whose file name carries the code and the server, so
nothing is typed; the PowerShell command moves under "advanced". The
Setup checks that the server answering is the one the code was made on
(a signature by its identity key) before it downloads anything.

* **A Windows server** gets the Setup with its own: the next
  `DomovoiSetup.exe` carries it and puts it in place, offline.
* **A Linux server** downloads it once from Domovoi's GitHub release, on
  an admin's press of **get the Windows Setup** (offered only when a
  release carries it: the first is the release after 1.0.0-rc3). Until
  then the card shows the PowerShell command first, as before.
* **It is not code-signed yet.** Windows SmartScreen says "Windows
  protected your PC": **More info → Run anyway**. The dashboard and
  docs/SPARE_DEVICE_SATELLITES.md say so step by step; the limit is in
  docs/SECURITY_PRIVACY.md.
* Setup codes live in the core's memory: a code made before a server
  restart no longer works (make a new one).
* **Releases:** `finish-release` attaches `DomovoiSatelliteSetup.exe`
  beside `DomovoiSetup.exe` and lists it in `SHA256SUMS`;
  `windows\build.ps1` builds both.

## 2026-10-20 — 1.0.0-rc3: audiobooks on the phone, and everything since rc2

Version 1.0.0rc3 (the app 1.0.0-rc3, versionCode 26102001; the Windows
Setup 1.0.0-rc3). It holds every entry between this one and "Phone
photos in chat" (2026-10-16), which was the newest in 1.0.0-rc2. The
update applies three migrations by itself (**V030** voice
history, **V031** a phone room's voice, **V032** audiobook files); there is
nothing to run by hand.

What a household notices:

* **Audiobooks on the phone.** Save a book to the phone (its size is shown
  first) and listen with no server in reach; the phone and the server keep
  one place per book, and the app offers to carry on from where a room got
  to. Books made of one file per chapter play everywhere now, covers
  show, and a deleted book leaves the list. On the phone, next and
  previous move by chapter.
* **Satellites recover from a Wi-Fi drop sooner, and get mpg123 back.**
  Reboot each satellite once, with the Wi-Fi up, after the update.
* **Satellite cards:** prepare a card again after the update so a new
  satellite says its setup code clearly and Samsung phones can join its
  setup network. Satellites already set up need nothing.
* **Windows:** Domovoi's tray icon, and satellite cards written from the
  icon's menu. An install from before the icon can add it by running
  `DomovoiTray.exe` from the release once.
* **Phone and dashboard:** they stop and say so when the server no longer
  knows them, pages fill in once you sign in, new uploads show without
  leaving the page, "play in room" from a track's drawer works again, and
  the dark theme is readable.
* **Voice:** reminders at a clock time, "what can you do", the calendar
  (read-only), and a phone in room mode can change its voice. What people
  say is kept 90 days, and People → Voice history can delete it all.
* **Also:** the user manual on the dashboard and in the app, the chat
  answers as Domovoi, a slow first database start no longer fails an
  install, the AcoustID key in the dashboard, plugin pages in their own
  frame and colour.

## 2026-10-20 — Audiobooks: folder books play, covers, and what the phone needs

Core and dashboard update with one migration, **V032** (two columns on
`audiobooks`; Flyway applies it on update). The next index sweep (at start,
then every 5 minutes, or **reindex** on the Audiobooks page) fills in what
is new for books already listed.

* **Books made of one file per chapter play.** In the browser they never
  did (the player asked for the folder and the server refused it), and in a
  room "play my book" played only the first chapter, then stopped, and
  resumed at the wrong place. Now a folder book plays its files in order,
  in the browser and in rooms; "next chapter" / "previous chapter" move
  between them, and the book keeps one place in the whole book.
* **Covers.** The Audiobooks page (and the phone) shows each book's cover,
  read from the book's own files on request: the picture built into it,
  else a `cover` / `folder` / `front` / `album` image in a folder book's
  folder, or an image with a single-file book's own name (`Dune.m4b` +
  `Dune.jpg`). Nothing is looked up online and nothing is copied.
* **A deleted book leaves the list.** A book whose file or folder is gone
  is taken off at the next index sweep, with its resume positions. When the
  whole audiobooks folder looks empty (a drive or share that isn't mounted)
  nothing is taken off, so the list and everyone's place survive until it
  is back; a book deleted on the Files page or from the app still goes at
  once. A folder with no book in it at all (only a stray `desktop.ini`, say)
  counts as empty. A book file, folder or chapter linked in from outside
  the audiobooks folder is not listed (it could not be played).
* **A room's place in a book is saved while it plays** (every 30 s), in the
  place of whoever's voice command started it there (the unidentified
  listener's when nobody was recognised), never anyone else's. Before, it
  was saved only when a voice command moved it, so "resume my book" went
  back to where the room had last started it. After a core restart a room
  is saved again from its next voice command.
* **Reading a resume position now needs the household token**
  (`GET /api/audiobooks/{id}/position`, device tier like saving one). The
  dashboard and the app already send it.
* **API** (the Android app's audiobooks work codes against it): the book
  list and `GET /api/audiobooks/{id}` add `size_bytes`, `cover_url`,
  `library_path` and `files`; new `GET /api/audiobooks/{id}/cover` (open)
  and `GET /api/audiobooks/{id}/positions` (device tier: this listener's
  places on other devices and rooms, for "Continue from the kitchen");
  `GET /api/audiobooks/{id}/audio?file=` refuses a name that isn't an audio
  file (a folder book's `cover.jpg` was served before). `POST
  /api/files/upload` takes `create_dir=true` to make the one new folder it
  uploads into. Details in docs/API_REFERENCE.md §3.13 and §3.15.

## 2026-10-20 — Android: audiobooks on the go, and managed from the phone

App update (the APK). It reads the server's new audiobook fields (size,
cover, `files`, `library_path`, `/positions`, upload `create_dir`) and
works with an older server, with less: no size before saving, no cover, no
"continue from" offer, no remove from server, and single files only for
"add to server".

* **Save to phone** on a book's page keeps the book in the **app's own
  storage**, with its cover and chapters, and shows its size first. It is
  no longer a file in `Downloads/Domovoi/` (it used to show up as songs in
  the phone's Music, and nothing in the app played it). Books saved there
  by earlier versions stay where they are; remove them with the Files app
  if they are not wanted. No storage permission is asked on any Android
  version, and the books go away with the app.
* **The download finishes by itself.** It runs in the background with a
  notification and a cancel; leave home halfway and it pauses, then
  carries on (from where it stopped) the next time the server is in reach.
  There is no mobile-data setting: the server is only on the home network.
* **One place per book on the phone.** Streaming and the saved copy share
  it; it is kept on the phone and sent to the server whenever the phone is
  connected (a listen offline goes up on the next connection). Rooms keep
  their own; when a room got further in the same book for the same person,
  the app offers **continue from the kitchen (2 h 13 m)**.
* **Folder books play** in the app, streamed or saved: the chapter files
  play as one book with one seek bar. They used to fail (no `?file=`).
* **Audiobooks has a "your device" side** (as Music, Videos and Files do):
  the saved books, the space they use, **remove from phone**. With no
  server, the app's local tabs gain **Audiobooks** once a book is saved.
* **Add to server**: pick audio files (a book each) or a folder (one book,
  a file per chapter) on the phone; they go to the server's Audiobooks
  library, which re-reads itself. **Remove from server** (admins): the app
  asks for the admin password, sends it only to a server that just proved
  the identity the phone pinned for it (a server without an identity key
  is refused; use the dashboard), uses it for that one delete and signs out
  again; the password and the session are not kept. If the app is killed
  between the two, the session stays valid until its 30-day expiry; it is
  listed in the dashboard's admin sessions as `phone app: remove an
  audiobook` and can be revoked there.
* The book grid sorts by title, author or newest; a new sort starts at the
  top.
* **Next and previous move by chapter** in a book, in the app's player and
  in the notification, lock screen and headset controls: previous goes back
  to the start of the chapter, or to the chapter before within its first
  3 s; next is greyed out (and left off the notification) when there is no
  next chapter and nothing queued after the book.

## 2026-10-17 — Satellites: faster Wi-Fi recovery, mpg123 put back, less CPU

Satellite update (pushed with the satellite code; **reboot each satellite
once** afterwards for the package repair). New cards also get a Wi-Fi
reset helper. No core or dashboard change is needed, and no migration.

* **A satellite whose Wi-Fi drops is back sooner.** A unit at the edge of
  range (the office Pi at -77 dBm) lost the house network outright and
  sat red for up to 16 minutes: the first rejoin came after 6 minutes,
  `nmcli connection up` timed out after 30 s every time, and only the
  reboot at 16 minutes brought it back. When the **link** is down
  (NetworkManager not connected and no route, not just the server), the
  first rejoin now comes after 2 minutes and may take 45 s. A failed one is
  retried 2.5 minutes later. After two failures it reboots at about 10
  minutes instead of 15. Each self-check reboot in the last 6 hours doubles
  the next one's wait (up to an hour), and the one-reboot-an-hour limit
  still holds, so a flapping link cannot reboot a unit in a loop. Nothing
  changes when the Wi-Fi works and only the server is down: the satellite
  still leaves the Wi-Fi alone then. The `[health]` keys are
  `link_down_escalate_min`, `link_down_retry_min`, `link_down_reboot_min`
  and `reboot_backoff_cap_min`.
* **New cards: the radio is turned off and on before the retry.** On a
  card prepared from today, a rejoin that timed out on a down link runs
  `/usr/local/sbin/domovoi-wifi-reset` (argv-less root helper, one new
  sudoers line). It turns the radio off and on, then brings back the house
  network by name. It refuses while the setup hotspot's profile is still
  saved. Existing cards don't have it (a code push never installs root
  helpers): they skip that step and reach the reboot sooner. To add it,
  re-flash the card, or follow PROVISIONING.md §8.3.
* **mpg123 is put back on satellites that lost it.** The office unit
  logged `wake ack: could not run mpg123` on every wake. Debian's mpg123
  needs libraries Pi OS Lite lacks, so setup's offline install leaves it
  unconfigured. The online repair then ran with the Wi-Fi down, apt
  **removed** mpg123, and setup marked itself done. Now:
  * at every boot, the boot step installs any missing base package online
    (`apt-get install --no-remove`, fixed names only, after `dpkg
    --configure -a` finishes any interrupted install; 20 minutes at most)
    and records it in `/var/lib/domovoi/base-packages.json`. A card
    prepared with the server's internet access turned off never goes
    online for this: it uses its own package cache only (setup's stage 2
    fetches no package lists there either), and the Health card does not
    ask for a reboot that could not help;
  * the Health card says **reboot needed: system packages missing
    (mpg123)** until it is there;
  * setup's own repair never runs without fresh package lists and never
    removes anything (a list update that could not reach the mirrors
    counts as failed, so with the network down setup does not repair from
    old lists: it says so in its log and the boot carries on);
  * preparing a card refetches a package cache that lacks a base package,
    and the build warns **BASE PACKAGES NOT ON THIS CARD** when it still
    does.
  After the satellite code push, **reboot the satellite once with the
  Wi-Fi up** (unplug and plug back in).
* **Until then, the wake word gets the chime.** Without mpg123 the spoken
  greeting cannot play. The satellite now plays the chime (a WAV, through
  aplay, like the setup clips) instead of nothing, and logs why once.
  Music still needs mpg123.
* **Less CPU while listening.** An idle Zero 2 W used 73-93 % of a core.
  Nothing was spinning: it is the wake-word model, 12.5 times a second.
  But openWakeWord also copied its whole 10 s audio buffer (160,000
  numbers) on every 80 ms chunk to use the last 1,760 of them. That was a
  quarter or more of each prediction when measured on a PC. The satellite
  now reads only those samples, and the scores are identical. Expect a
  lower CPU figure on the Health card, though the wake model itself is
  still most of it on a Zero 2 W. The busy figure was one core of four,
  and the other three stayed free, so it is not what dropped the Wi-Fi:
  the -77 dBm signal is.

## 2026-10-17 — Library pages show new files without being left

Web update (no migration) and a new Android APK.

* **An upload shows up on the page you are on.** Videos uploaded from the
  phone did not appear on the Videos page (web or app) until it was left
  and opened again, and nothing on the page could look again. Videos,
  Pictures and Documents have no database index, so no server notice ever
  said they changed. The web now counts each files library's changes — an
  upload, delete, move or import through Files, a Documents save, and a
  file another process wrote into a folder someone is viewing (checked on
  the state poll's tick by folder modification time) — and pushes them on
  the state socket as `files.changed`. Videos and Files (web and app)
  re-read the list on screen when it moves.
* **Every library page can look again.** Videos gains a Rescan button (web)
  and a "rescan videos" button (app); the app's Files screen gains "rescan
  this library". Both re-walk the folders on disk (`refresh=true`), the
  same read tier as the list. Audiobooks keeps "reindex" (the server's
  rescan, device tier), Podcasts "poll now" (the feed fetch), Music
  "rescan library" (admin), and the web Files page "Rescan".
* **Pull-to-refresh in the app** on Videos, Files, Podcasts and Audiobooks.
  On Audiobooks the pull runs the reindex; on Podcasts it re-reads the
  list and leaves the feed fetch to "poll now", which needs the internet.
* **Indexing on upload, checked.** Music and audiobook uploads were already
  indexed at once (the upload route starts the indexer); videos, pictures
  and documents need no indexing, only the notice above. Podcasts come
  from their feeds, not from files dropped in their folder.

## 2026-10-17 — Dashboard: signing in loads what the page was refused

Dashboard update (the web process; no migration).

* **A page opened before the sign-in fills in once you sign in.** Settings
  → Satellites could stay at "0 known" until a reload when the browser
  still held an old household token (from a reinstall, or a test server on
  the same address): the server made the address wait (429, "…or sign in
  as an admin"), and the dashboard never asked again after the sign-in.
  It also allowed only ONE retry per refusal, so a retry the old token
  spent left the page empty after the sign-in that followed. Every
  dashboard read now asks again once per new credential (a sign-in, a
  pairing, the end of a wait) after a 401, 403 or that 429; a notice or
  modal opening still asks nothing, so a refusal cannot loop. This covers
  every page built on the shared list/object/paged reads (Satellites,
  Music, Videos, Pictures, Podcasts, Audiobooks, Files, Settings tabs,
  People, Chat, Home) and the reads pages make by hand (the Files
  libraries, a chat thread, a person's tabs, a room's logs).

## 2026-10-17 — Plugin pages look like plugins

Dashboard update (web; no migration). The web serves the new manifest
fields after its own restart; the bundled radio plugin's accent arrives
with the core's restart (it refreshes the bundled row on boot). Android:
the app's Stations and Images screens get the same frame from the next
APK.

* **Every plugin page has a frame.** A band across the top names the
  plugin (its icon, name and publisher, and a "plugin" badge) with a
  **manage** link to its row on the Plugins page, where its version,
  update and disable controls are. `#plugins/<slug>` now opens that row.
  The band is one row (40px, 44px on a phone), so the page's own content
  starts just under it. Core pages are unchanged.
* **Plugins have their own colour.** Inside a plugin page, primary
  buttons, links, selection washes and focus rings take the plugin's
  accent, not Domovoi's amber; the sidebar, topbar and core pages stay
  amber. A plugin that declares none gets a neutral slate, so its page
  still reads as a plugin's. **This changes how every installed plugin's
  page looks** (their amber buttons turn slate, or the plugin's colour)
  with nothing to do; it is not a bug.
* **For plugin authors:** optional `accent = "#rrggbb"` (and
  `accent_dark`) in `[plugin]`. The dashboard checks it in both themes
  (text 4.5:1, buttons 3:1, disabled buttons 3:1) and adjusts a colour that falls short, with a
  warning in the load log; a value that isn't a colour, or Domovoi's own
  amber, is refused with a warning and the slate is used. It never stops a
  plugin loading. `domovoi plugin pack` / `dev` print the same warnings,
  and `domovoi plugin new` offers both keys. The bundled radio plugin is
  teal (`#146859`, `#5fb8a4` in the dark theme). See `docs/PLUGIN_DEVELOPMENT.md`, "The frame and your
  accent".
* `/api/plugins/manifest` and `/api/capabilities` carry each plugin's
  `publisher` and `accent` tokens (`docs/API_REFERENCE.md`).

## 2026-10-17 — The dark theme is readable again, plugin icons included

Dashboard update (web; no migration, no restart of the core needed — the
web serves the new manifest key after its own restart).

* **Plugin pages' icons show in the dark theme.** Images, Stations,
  Games, Library and the media provider's page had black icons on the
  dark sidebar (1.07:1). The dashboard drew each plugin's icon as a
  picture, and a picture can't follow the theme. It now paints the
  icon's shape in the text colour around it, like its own icons, in the
  sidebar, the phone bar, Home's grid and Settings → Phone bar. A
  coloured icon, or one with no transparent background, is still shown
  as drawn; an icon that doesn't load shows the puzzle glyph.
* **Plugins can ship a dark-theme icon** (optional): `nav_icon_dark`
  beside `nav_icon` in `[[web.pages]]`; with both, each is shown as drawn
  in its theme. Plugins with one icon need nothing. An icon path outside
  the plugin's `web/static/` folder (or a URL) is ignored with a warning
  in the load log, for both keys. See `docs/PLUGIN_DEVELOPMENT.md`.
* **Settings → Satellites → "prepare satellite media"** had a black title
  and icon in the dark theme (1.15:1) — not a "disabled" look: the browser
  was told nothing about the theme, so a button with no colour of its own
  drew black text. Each theme now tells the browser its colour scheme
  (form controls, scrollbars and the date picker follow it too), and
  buttons and fields take the colour of the text around them.
* **Faint text reads.** Timestamps, counts, hints and empty-state lines
  (`--fg-faint`) were 2.2:1 in the dark theme and 1.9:1 in the light one,
  placeholders 4.0:1; every text colour now reads at 4.5:1 or better on
  every surface in both themes, so that text is visibly brighter in dark
  and darker in light. Amber links and the green / orange / red of status
  pills and messages use a deeper shade of the same colour as text in the
  light theme (about 2:1 on white before); the dark theme keeps its
  colours. Disabled buttons are dimmed less (3:1 at least), and the
  delete / forget buttons no longer put white text on red.
* **To check a page**, including a plugin's:
  `python scripts/dev/contrast_audit.py http://<dashboard> OUTDIR --token ... --password ...`
  against a throwaway dashboard measures every page and tab in both
  themes and screenshots what fails (`--help`).

## 2026-10-17 — Dashboard: the track drawer reads "manual" once

Dashboard update (the web process; no migration).

* **Music → a track's drawer no longer reads "manual manual".** A track
  the library found on disk showed "manual" under "added via" and again
  under "source". The source now shows a pill only when a plugin added the
  track, and "—" otherwise, as in the Android app. The library rows show
  no source pill, as before.

## 2026-10-17 — A phone in room mode can change its voice

Core update with a **migration (V031: `satellites.voice`)**, and a new
Android APK (optional: the voice works without it).

* **"Switch to Kristin's voice" works in a phone's room.** A Pi keeps its
  own voice choice; a phone in room mode keeps none (its hello declares
  `supports` without `voice`), so the server refused the switch there
  ("This room's device can't change its voice"). The server now keeps that
  room's choice itself, in `satellites.voice`, and renders the room's
  replies, announcements and interim lines in it, across reconnects and
  server restarts. A phone on today's app needs no update for that.
  "What voice are you using" answers with it, and the dashboard's room
  drawer shows it while the phone is connected. A Pi is unchanged: it
  still keeps its own voice and reports it.
* **The phone's wake greetings follow the room's voice** with the new APK:
  the server says the room's voice in `ready` and `sounds_changed`
  (`room_voice`, new optional fields sent only to a device without
  `voice`), and the phone mirrors that voice's clips. On an older app the
  greetings stay in the server's voice while the replies change. A
  `voice_status` from such a device is ignored: the server's choice
  stands.
* **The room drawer picks the voice** (Settings → Satellites, a room's
  Overview: the voice row is now a picker, admin). A Pi is sent the same
  change the voice command makes: it says "Okay, I'm Norman now." in the
  new voice and stores and reports it (online only; a busy room refuses
  and changes nothing). A phone room's choice is kept on the server,
  offline too, and can go back to the server's own voice. A voice that
  isn't downloaded yet is listed, marked, and can't be picked.
  `POST /api/satellites/{room}/voice` (core
  `/v1/admin/satellite/{room}/voice`); the room rows gain
  `voice_on_server`.
* **Not the phone's own voice.** The app's Settings → Voice (the chat
  mic's replies and the on-phone assistant) is a separate setting on the
  phone; its card now says that room mode plays the room's voice instead.
  "Switch voice" from the chat mic is still refused, as before.


## 2026-10-17 — Android app: "play in room" from a track's drawer plays again

A new APK; nothing changes on the server.

* **Music → a track → "play in &lt;room&gt;" works again.** In 1.0.0-rc2 the
  drawer closed on the tap and the request was cancelled with it, so the
  room never played and the app said "play failed: The coroutine scope
  left the composition". The playlist drawer's play and shuffle had the
  same fault. These requests, and the other Music actions started from a
  drawer, sheet, dialog, menu, list row or tab (cast to a room or back to
  the phone, a tapped queue row while casting, add to playlist, room-queue
  edits, delete, upload, rescan), now keep going after the screen part
  that started them closes, and still end in a toast. Leaving the page
  midway no longer reports a failure that didn't happen. Podcasts'
  subscribe and unsubscribe, and playing a station, work the same way.
* **Library rows no longer read "manual manual".** A track the library
  found on disk shows "manual" once (how it was added). A source pill
  appears only when a plugin added the track, and the track drawer shows
  "—" for no source.


## 2026-10-17 — A new database's slow first start no longer fails the install

Server update (`domovoi/docker-compose.yml`, `domovoi-db.service`, the
Linux scripts; no migration).

* **Postgres gets up to 10 minutes for its first start.** A Windows install
  failed at "Starting Domovoi" with only *container domovoi-postgres is
  unhealthy*: on a new install's fresh disk, creating the database took
  longer than the 40 s the health check allowed, so the migrations never
  ran and the core never started. Measured: about 3 s on a normal disk,
  82 s with writes limited to 2 MB/s, 262 s at 1 MB/s on one CPU. The
  check now has a 600 s start period; a normal start is still healthy in
  seconds, and a running database that stops answering is still marked
  unhealthy after 40 s.
* **The check asks the real server**, over TCP where Flyway and the core
  connect. Over the Unix socket it used to accept the temporary server the
  image runs while it creates the databases. The image's own wait for
  that temporary server (`PGCTLTIMEOUT`) is 600 s instead of 60 s: on a
  slow disk its shutdown took longer, and the container exited and started
  again in the middle of its first start.
* **A failed database start says why.** `journalctl -u domovoi-db`, the
  install's `provision.log` and the update's journal and result now hold
  the Postgres container's state, its last health check and its last 100
  log lines (`scripts/linux/db-diagnostics.sh`, passwords blanked), and
  the failure message Setup shows names the reason ("Postgres is
  unhealthy; its log: FATAL: ..."). While the core waits on a database
  that is still being created, Setup says "Waiting for the database to
  start".
* **A first start that was cut off is made again.** A reboot (or the
  distro stopped) during a slow first start could leave a volume with
  Postgres's files but no `domovoi` database and no network login, and
  every Retry failed. The install's start step now spots such a volume
  from its files (no database in it at all, so no data) and removes it,
  container first, so the start makes it again
  (`scripts/linux/db-half-made.sh`). A volume with any database in it, or
  a first start still running, is never touched.
* **If Setup already failed this way:** press **Retry** once the database
  has finished its first start (a minute or two). A Retry pressed while
  it is still being created fails again at once ("container is
  unhealthy"); the next one works.


## 2026-10-17 — A new satellite says its setup code clearly again

Server update (core; no migration).

* **The setup code a new satellite speaks was garbled in the Kristin
  voice.** Each digit is its own clip, and each was rendered from the bare
  word ("seven", with no full stop). Kristin, the default voice since
  2026-10-12, says a short phrase with no ending punctuation as a held
  first sound or a stretched word: "sss" for seven, "nnn" for nine,
  "ffff" for four, "three" heard as "B". Norman, the earlier default,
  never showed it, which is why cards made before the switch were fine.
  The digits are now written as sentences ("Seven."), and the voice
  engine adds a full stop to any short phrase that has no ending
  punctuation, whatever it is (a greeting typed without one, say).
* **Cards prepared from rc2 with Kristin carry the garbled clips.** The
  clips are written onto the card when it is prepared, so an existing
  card keeps them. That only matters while a satellite is waiting for
  approval: the code is also on the setup page the phone showed, and in
  `~/.domovoi/approval_code` on the satellite (over SSH, where it is
  enabled). Prepare the card again after this update
  (or make a new USB stick) to get clear clips; the server renders them
  again on its own the next time a card or stick is prepared. Satellites
  already approved need nothing.


## 2026-10-17 — Windows: Domovoi's tray icon, and satellite cards from Windows

A new program on Windows installs (`DomovoiTray.exe`), the Windows Setup,
and dashboard wording; no migration, nothing changes on Linux servers.

* **Domovoi's icon beside the clock.** Setup now installs `DomovoiTray.exe`
  and starts it at every account's sign-in (one `DomovoiTray` value under
  `HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\Run`, and **Domovoi** in
  the Start menu; the uninstaller ends every running icon and removes
  both). Its dot and tooltip say whether Domovoi is running, starting or
  updating, stopped, or which part isn't answering, from the `DomovoiHost`
  service and the open `/api/health` and `/v1/alive` (nothing new is
  opened on the server), with a notification when Domovoi stops or comes
  back. Its menu: Open Domovoi, Open on this network (this PC's home
  network address), Copy address, Show a code for your phone (a QR code),
  User manual, Prepare a satellite card, Keep this PC awake (on by
  default: no sleep while someone is signed in; the power plan is never
  changed), Start with Windows, Save logs for support and Restart Domovoi
  (each with an administrator's permission), Hide this icon. It never runs
  as an administrator. [WINDOWS_HOST.md, The tray icon](WINDOWS_HOST.md#the-tray-icon).
* **Satellite cards on Windows without unzipping by hand.** WSL can't see
  SD cards, so the dashboard's zip was the only route, merged into
  `config.txt` and `cmdline.txt` by hand (a replaced `cmdline.txt`
  doesn't boot) with `domovoi/ap.json` typed in Notepad. **Prepare a
  satellite card** in the icon's menu now takes the zip from Downloads,
  lists only removable drives that look like a freshly flashed Pi card,
  asks for the setup network password, writes the card byte for byte as
  the server would (tested against the server's own edits), reads it back
  and ejects it.
* **The dashboard leads with the card helper on a Windows install**: the
  prepare-satellite-media card, its download (**download for the card
  helper**) and the setup details window say to use the tray icon; the
  zip's `README.txt` starts with it and keeps the steps by hand, worded for
  a household. Linux servers keep their wording. The microphone picker
  shows boards by name (ReSpeaker 2-Mics HAT v2, ReSpeaker XVF3800 (USB,
  4 mics)...) and says when a HAT needs its one-time overlay step on the
  Pi (PROVISIONING §4); the values sent are unchanged.
* **An install from before the icon** (1.0.0-rc1, rc2): download
  `DomovoiTray.exe` from the release (it is in `SHA256SUMS`; the release
  script now attaches it) and run it once: it copies itself to the
  account's own `%LOCALAPPDATA%\Programs\Domovoi` and starts from there
  at each sign-in. Uninstalling and installing
  again also works but deletes Domovoi's data (no keep-data uninstall
  yet).


## 2026-10-17 — Some Samsung phones couldn't join a new satellite's setup network

Server update (the satellite code a prepared card carries; no migration).
It reaches a satellite only through a card prepared after the update:
**prepare the card again and rewrite it.** A card that is already written
keeps the old setup network, and nothing on its boot partition changes
that (its code was copied off the card at first boot); set it up from
another phone, or rewrite it.

* **Found on hardware:** a Samsung phone said "Couldn't connect to
  network" to a new satellite's `Domovoi-Setup-<id>` every time, with the
  right key, while a Motorola joined the same network at once. The same
  Samsung had set up every earlier satellite. The setup network's security
  was left to NetworkManager, which offers WPA3 alongside WPA2, with
  Protected Management Frames (PMF) optional, whenever the Pi's Wi-Fi
  driver says it can; phones that take WPA3 when it is offered then fail,
  because the Pi's driver (brcmfmac) breaks PMF as an access point. What
  changed since September (a newer Pi OS image or driver, or a phone
  update) is not known.
* **The setup network is now plain WPA2-PSK with AES (CCMP) and PMF off,
  on 2.4 GHz, on whichever of channels 1, 6 and 11 is quietest** (all
  three are legal in every country). Phones that already joined used WPA2
  already, and see no difference. It is created once and started once:
  before, it came up, was re-addressed and came up again.
* **The card says what happened.** `domovoi/device-info.json` on the
  card's boot partition, readable in any PC, now has a `setup_network`
  block while the satellite waits for setup: whether the network is up,
  its channel, how many phones have joined it (a phone that got an
  address), whether the setup page was opened, the last error, and
  `line`, one plain sentence. `status`, `step` and `error` at the top keep
  going past stage 1 (`setup-network-up`, `setup-network-failed`,
  `joining-home-wifi`, `home-wifi-failed`, `joined-home-wifi`).
* **A card that can't run a setup network says so instead of looping.**
  If a package the network needs is missing (NetworkManager, `dnsmasq`
  from `dnsmasq-base`, `wpa_supplicant`), the ring turns solid red and
  `error` names the package, once; setup stops there (rebuild the card).
  Any other failure turns the ring red, records the reason and retries
  after 15 s, 30 s, 60 s ... at most every 5 minutes, instead of crashing
  and restarting every 5 seconds.
* **Tuning without a rebuild:** on a card prepared after this update,
  `domovoi/ap.json` on the boot partition also takes `"channel"` (`1`,
  `6`, `11` or `"auto"`) and `"pmf"` (`"disable"`, `"optional"`,
  `"default"`), read at every boot. Anything else is ignored.
* Only a phone and a Pi can prove the fix; the tests pin the settings.


## 2026-10-17 — Chat answers as Domovoi, pictures included

Dashboard update (the web process; no migration, no app update).

* **The chat knows it is Domovoi.** Typed messages and pictures in the
  app's and the dashboard's chat went to the model with no instructions at
  all, so it answered as itself: sent Domovoi's own promo picture with
  "hey domo!", the vision model replied that it was "not a voice
  assistant"; asked "who are you?" it named its maker. Every chat reply
  now starts from one system message: it is Domovoi (the `bot_name`
  setting), this household's assistant, in the household's own app.
  Measured on qwen3-vl 2B with a picture and "hey domo! who are you?":
  0 of 6 replies said Domovoi before, 8 of 8 after.
* **Pictures are still read.** A message with a picture adds how to read
  it (say what it shows, read any text, and a picture of the Domovoi name
  or cat logo is a picture of itself); a vision model with its own
  instructions (a Modelfile `SYSTEM`) keeps them. Asked "what's in this
  picture?" of a grocery list, all five items were read, as before.
* **Long picture threads fit the vision context window.** The thread's
  earlier messages still go along, now cut to `ollama_vision_num_ctx`
  (8192 by default) less the instructions and room for the reply: older
  messages lose their pictures first, then drop out, oldest first; the
  message being answered always goes whole. Before, a thread with many
  pictures could overrun the window and Ollama cut it off wherever it fell.
* **Typed text chat answers as Domovoi too**, with the same message
  (without the pictures part).
* **Chat replies have a length limit.** One test reply from the 2B vision
  model fell into a loop ("I am here. I am at work. ...") and ran until its
  8192-token window was full. Every chat reply, typed or with pictures, now
  stops at `ollama_chat_num_predict` tokens (new setting, Settings →
  Models, *Chat reply length limit*; default 2048, about 1,500 words; 0 =
  no limit; the dashboard picks it up when it restarts). A reply that
  reaches it ends with "…" and a short note saying it was stopped, not an
  error; its details say `done_reason: length`. Ollama's repeat penalty was
  tried as well and left off: at 1.1 it made the 2B model say it was
  Domovoi less often (20 of 25 replies against 24), because it penalises
  repeating the name.


## 2026-10-17 — A server that no longer knows this phone or browser

A new APK and a dashboard update (the web process; no migration). The core
changes only the words of one refusal.

* **What happened before.** A phone or a browser keeps one household token
  per server address. When the Domovoi at that address was reinstalled,
  moved to a new machine, or had its household token changed, the old token
  went out again on every poll. The server makes an address that sends wrong
  tokens wait (5 free tries, then up to 5 minutes), and a device that keeps
  sending one restarts the wait each time it ends. Every device at that
  address is turned away while it runs, even one with the right token. The
  case that found it: a dashboard tab left open in a phone's browser locked
  out the app on that same phone. Home said "couldn't load rooms" and
  "offline", Videos showed `429 Too Many Requests`.
* **If it happens to you**, see TROUBLESHOOTING.md, "The app or dashboard
  says too many wrong tokens". Close or re-pair whatever still holds the old
  token, wait up to 5 minutes, then pair again.
* **Now the app stops at the first refusal.** It no longer sends a token
  the server refused, including from background syncs and after a restart.
  Instead of the workspace it shows one card: **Domovoi doesn't recognise
  this phone any more**, with a field to paste the household token and
  **pair again**. An admin finds the token on the dashboard under Settings
  → Devices → Household token.
* **It waits when the server says wait.** While the server's `429` wait
  (`Retry-After`) runs, nothing carrying the token is sent. The card counts
  the wait down and the phone tries again by itself when it ends, so a
  token pasted during the wait still works afterwards.
* **If the server's identity changed too** (a reinstall, or a new machine
  at the same address), the phone shows its own media with "This looks like
  a different Domovoi, or it was reinstalled" and asks first. Only **it's my
  Domovoi — trust it again** pins the new identity, with the old and new
  fingerprints shown side by side. That yes also drops the old household
  token, which never goes to the new identity, and the pairing screen
  follows.
* **A pasted token is checked before it is saved**, in the app (the pairing
  screen, Settings → Connection → **pair** / **replace**, the card) and in
  the dashboard's pair prompt: one read with it, never retried. A token the
  server doesn't take is not saved, and the screen says "That token doesn't
  match this server. Copy it from Settings → Devices → Household token on
  this server's dashboard." Too many tries counts the wait down; a server
  that could not check it says "try again". Before, an old custom token
  pasted into a reinstalled server was saved without a word and every page
  failed.
* **A database blip is "try again", not "wrong token".** When the server
  cannot check credentials (its database not answering: a restart, too many
  connections) it now answers `503` with `Retry-After` instead of the `401`
  it shares with a wrong token. Still closed; it costs the address nothing
  on the wrong-token count, and neither the app nor the dashboard drops a
  token for it. Scripts that call the API may now see `503` there.
* **The dashboard does the same.** A browser stops sending a household token
  the server refused: not as a header, not on the live socket, not in
  picture or video links, and not after a reload. While the server's wait
  runs it sends no token at all. One notice at the top of every page says
  **This Domovoi doesn't recognise this browser any more** (or counts the
  wait down), with **pair again** and **sign in as admin**, instead of every
  panel failing on its own. A browser that was never paired still gets the
  pair prompt, as before.
* **The server's 429 says what usually causes it**: "A device or browser tab
  at this address may still be sending an old household token … pair it
  again or close it, or sign in as an admin". Same status, `Retry-After` and
  tiers. It still names `X-Device-Token` and "retry in Ns", which clients
  read.
* **With an older app**, in the app: tap the server name at the top, then
  the **✕** on the highlighted server row, then **forget**. Wait 5 minutes,
  add the server again, trust it, and paste the household token. Or go to
  Settings → Connection → Household token, paste the new token and tap
  **replace**; it starts working within 5 minutes. Either way, first close
  any old dashboard tab on that address on the same phone.


## 2026-10-17 — The user manual, rebuilt for households

Server update (core, dashboard; no migration) and a new Android APK.

* **One manual, on the dashboard and in the app.** Settings → About →
  **Open the user manual** (and Home's links) opens **Start here**: what
  Domovoi is, things to say, and a "Getting set up" checklist that ticks
  itself from what the server knows. Then the map: "Domovoi" in the middle,
  seven topics around it (things to say, rooms and devices, your phone,
  music and media, chat, files and calendar, people and privacy, keeping
  it running); a click zooms into a topic's pieces, and a piece opens its
  page. The middle opens How it works. A search box jumps to a piece.
  Every "Settings → X" is a link.
* **The words live in one file the server serves**,
  `web/static/manual-content.json`, made by `scripts/manual/build_manual.py`
  from `scripts/manual/manual.md`. The app reads it from the server it is
  connected to and keeps a copy per server, so its manual always matches
  that server's version; a server without the file gets "open the
  dashboard". The app's old built-in manual text is gone.
* **"More detail" links open the docs of the version the server runs**:
  the release's tag when it runs a release exactly, else `main`.
* **Each room's wake word reaches the dashboard.** `GET /api/satellites`
  has `wake_word` (the openWakeWord slug the room named in its hello; the
  core keeps a room's last one after it disconnects) and `wake_phrase` (a
  trained word's phrase). The manual says "Hey Jarvis", the word a new
  room answers to, and names the other words any room answers to.
* **Home's first-run hint** is Start here's first phrase ("set a timer for
  10 minutes"), never a plugin's, with a "start here" link. A bare
  `#settings` opens About.
* Small wording fixes: the app's chat note says HEIC and AVIF photos are
  converted; the Models page no longer mentions a cloud voice; the Files
  empty state says **Upload**; the app's Calendar subtitle loses a
  developer note; `/api/capabilities/manual`'s offline fallback lists
  Music names. The FAQ, glossary, CPU guide, troubleshooting and Windows
  guide now say Settings → Configuration → Version and what the installers
  pick (Whisper `small.en` on the processor, Qwen3 8B or 4B), and the
  FAQ's "How do I add rooms?" follows the dashboard.


## 2026-10-17 — Voice history: kept 90 days, a delete, and forgetting removes what was said

Server update (core and dashboard) with a migration, **V030** (an index on
`sessions(last_activity)` and the `voice_history_jobs` table; it adds, it
changes no row).

* **What people say to Domovoi is now kept for 90 days by default, not
  for ever.** People → **Voice history** → **Keep voice history**: 30 days,
  90 days, 1 year or Forever (also Settings → Configuration → Privacy;
  `VOICE_HISTORY_KEEP=30|90|365|forever` in `domovoi/.env`). Once a day the
  core deletes every older turn from `conversation_log` and `intents_log`,
  the rooms' short-term conversations idle that long (and older exchanges
  in a room still talking), and the older lines of the satellites' logs on
  the server. **The first run after this update deletes everything older
  than 90 days.** To keep it, put `VOICE_HISTORY_KEEP=forever` in
  `domovoi/.env` before you restart into this update, or pick Forever
  straight after.
* **Delete all voice history** (People → Voice history, an admin; closed
  until first-run setup, `501`): every turn said until then, everywhere,
  after a confirmation naming what goes. It runs on the server in batches
  and shows its progress; a restart in the middle finishes it, and
  pressing again after a failure moves its cutoff up to the new press.
* A `VOICE_HISTORY_KEEP` the server can't read (`6 months`, `2y`) keeps
  everything and says so in the log; a whole number of days rounds up.
  A daily run is skipped when the clock looks wrong (behind the newest
  turn, or far enough ahead that every turn would go).
* **"Forget me" and People → forget person now delete what that person
  said**: every turn voice identification attributed to them as the
  speaker, with the answers. Before, they only took the name off. A turn in
  which someone else said their name stays. **"Forget me" now asks first**:
  "…Say yes to delete everything you've said." Only a "yes" as the very
  next turn, within a minute, from the same room or phone and not in
  somebody else's recognized voice, deletes; anything else keeps it all.
  The reply ends "…and what you've said to me." The tool router no longer
  offers the forget command on "forget about it" / "forget that" talk.
* **Not reached**: the update unit's pre-update database dumps (newest 5,
  `/var/lib/domovoi-update/backups/`) and a rolled-back database keep the
  history they were taken with until newer ones replace them; so does a
  backup you made. Memories, voice samples, notes, timers, the music
  played, chat threads and command recordings are not voice history and
  keep their own rules.
* API: `GET /api/voice-history` (paired device), `POST
  /api/voice-history/delete-all` and core `POST
  /v1/admin/voice-history/delete-all` (admin); the admin snapshot carries
  `voice_history_keep`. See SECURITY_PRIVACY.md → Voice history.


## 2026-10-17 — Voice: clock times, "what can you do", the calendar

Server update (core and dashboard; no migration).

* **Reminders at a clock time.** "remind me at 6 pm to take the bins
  out", "remind me tomorrow morning to call the plumber", "remind me on
  Friday at 5 to call grandma", "wake me up at 7" and "set an alarm for
  6:30" are understood now. Before, the routing model guessed a duration
  ("in 10 hours", "in 7 hours", "in 24 hours"), silently wrong. The time is
  the server's own time zone, the one "what time is it" answers in (set the
  server's zone if it is on UTC); a time with no AM/PM is the next one
  that comes, AM or PM, unless you say which, wake-ups included ("wake me
  up at 5" at 3 PM is 5 PM, a nap; at 11 PM it is 5 AM); a time already
  gone today is tomorrow's; "am", "pm", "in the morning", "tonight" and
  the like always win; a day with no time takes 9 AM (morning), 2 PM (afternoon),
  6 PM (evening) or 8 PM (tonight). **The reply always says the clock
  time** ("I'll remind you tomorrow at 6 PM to take the bins out."). A
  time already gone on a day that was named ("tonight at 9" at 10 PM) is
  refused, not moved. Daylight-saving days keep the wall-clock time.
  "cancel my alarm" / "cancel the 7 AM alarm" cancel them; "what reminders
  do I have" reads one more than an hour away by its clock time.
  Durations work as before.
* **"What can you do", "what can I say" and "help"** are answered from the
  server's own feature list: a few areas with one thing to say for each,
  enabled plugins included, then "the rest is in the manual". Before, the
  answer model made abilities up. A real question that starts the same way
  ("what can you do about the noise") is still a question.
* **The calendar by voice, read-only**: "what's on my calendar today /
  tomorrow / this week", "what's next on my calendar", "do I have anything
  on Friday", "am I free tomorrow". It reads the dashboard's calendar,
  offline; it was offered as a web search. Asked to add or change an event,
  it says where to do that. Every voice reads the one household calendar:
  events have no owner yet.
* **"What's new in my music library"** reads what was added in the last 30
  days. News took it before; "what's new in science" is still news.
* **A voice that isn't downloaded yet** ("let me hear Linda's voice" on a
  server that has only Kristin and Norman) is no longer "I don't have a
  voice called linda": Domovoi says she isn't downloaded yet and offers to
  download her (about 64 MB) when the internet answer allows; under **No**
  it says an admin can upload her in Settings, Voices. "download Linda's
  voice" does it at once. A voice registered but missing from disk, with
  no way to fetch it, says the same instead of playing a "sample" in the
  fallback voice. "What voices are there" names the ones not downloaded.
* **Every core feature lists example phrases** (`GET /v1/handlers`
  `example_phrases`, so the manual's feature table and Home's first-run
  hint have them): a field of its own, kept out of the tool descriptions
  the routing model reads, so routing is unchanged. New core handlers
  `help` (band 105) and `calendar` (175); the calendar's tool is offered
  to the routing model only when a calendar is named, help's never.
* `scripts/eval_routing.py --core` sends the household token
  (`DOMOVOI_EVAL_TOKEN` or `--token`); a set-up core answered 401 before.


## 2026-10-17 — The AcoustID key in the dashboard

Server update (core and dashboard; no migration).

* **Settings → Configuration → Library → AcoustID key** (admin). Song
  recognition's key no longer has to be typed into `domovoi/.env`, which
  on the Windows install sits inside its WSL distro. Paste a free
  **application** key from https://acoustid.org/new-application (not the
  user API key on your AcoustID profile); **test the key** asks AcoustID
  once and says "The key works." or "AcoustID refused this key. Is it the
  application key?". Under the internet answer **No** there is no button,
  only a line pointing at Settings → Internet. The Music page's "song
  recognition needs a free AcoustID key or the Shazam add-on" (after
  **Enrich tags**) and Settings → Internet's song-recognition row open the
  field: `#settings/configuration/acoustid-key`.
* **Write-only.** A saved key is never read back, not even to an admin
  Bearer: `GET /v1/admin/config` (and `GET /api/config/editable`) gives an
  admin the mask with `write_only: true` and `is_set`, and leaves the row
  out entirely before setup. Every row now carries `write_only` and
  `is_set`. A script that read the key back with a Bearer gets the mask.
  Clearing it is a save of `""`.
* **When it applies.** At once: the enricher reads the key at every
  lookup. Where song recognition (`LIBRARY_ENRICHER_ENABLED`, which follows
  the internet answer) was off only because there was no key, it turns on
  after a restart, and the save lists `library_enricher_enabled` in
  `restart_required`. A key never turns it on under **No**, or when it was
  switched off by hand.
* **New route:** `POST /v1/admin/config/acoustid-test` and its proxy
  `POST /api/config/acoustid-test` (security tier, `409` under **No** with
  nothing sent): `{result: works|refused|unreachable|unavailable, detail,
  fingerprints}`.
* **A refused key is recognized as one.** pyacoustid hands AcoustID's
  refusal back as data, and parsing it dropped the error code, so a user
  key looked like the line being down: no "APPLICATION key" hint in the
  log; without the Shazam add-on a sweep stopped after five lookups, and
  with it AcoustID was asked about every file and every track Shazam
  couldn't place stayed undecided, tried again each sweep. The enricher
  now reads AcoustID's answer itself: a refused key is like no key for
  the rest of the sweep, as documented.
* **AcoustID over HTTPS, and its answers bounded.** pyacoustid's own
  address is plain HTTP; the key and the fingerprints now go to
  `https://api.acoustid.org`. Every AcoustID request (the sweep's and the
  test's) now ends after 15 s, reads at most 1 MiB of answer and follows
  no redirect. The sweep's lookups had no timeout at all, so one hung
  lookup could hold up every later one, the test included.


## 2026-10-17 — Stations: the star on a search result works both ways

Dashboard update (the bundled Stations plugin, 1.3.1; no migration) and a
new Android APK.

* **A second tap on a search result's star un-favorites it.** Starring a
  station found in the online directory saved it, but the row then forgot
  which saved station it was: a second tap sent nothing and showed nothing
  while the star stayed lit, so the favorite could only be removed from
  Recent or Favorites. The row now keeps the saved station's id, so the
  star toggles on the Stations page and in the app, and starring again
  never saves a second copy.


## 2026-10-17 — Plugin pages can play in a room; the trust screen needs an answer

Core and dashboard update (both processes; no migration). Plugins need an
upgrade to use the first part.

* **A plugin that plays in a room from its own page is heard there.** A
  play or stop that did not come from a voice turn (a plugin page's "play
  in the bedroom", a timer running out in a plugin's worker) used to queue
  the room's player paused and tell the room's satellite nothing: the page
  said "playing" and the room stayed silent (the Sleep page, the media
  provider's "stream to a room"). Plugin SDK 1.6.0 adds
  `sdk.playback.dispatch(response, room_id)`, which sends the satellite
  its `music_start` / `music_stop` the way the dashboard's own room
  controls do. **What plugins need:** call it after `play_url` / `stop` in
  any HTTP route or worker, guarded with
  `getattr(sdk.playback, "dispatch", None)` so the plugin still loads on
  an older core (where the room stays silent as before). Sleep 1.2.5 and
  the media-provider plugin's 1.2.3 do. Never dispatch a Response a
  handler returns from a voice turn: that one is already delivered.
  (docs/PLUGIN_DEVELOPMENT.md §4.5.)
* **The plugin trust screen closes only on an answer.** A click on the
  dimmed page around it used to cancel the install and drop the staged
  upload; now only "cancel", ✕ or "I trust this publisher" close it
  (Escape already did nothing).


## 2026-10-17 — rc2 smoke fixes: new files play, honest name misses, hyphens

Server update (core and dashboard; no migration).

* **A newly added audiobook, song or podcast episode plays without
  "rescan my library".** A room's player learns of new files by watching
  its folders, and a Windows server's folders (through Docker Desktop) or
  a network folder never tell it: a new book was found by voice, then
  "the player couldn't load it". Now whatever adds files asks every
  room's player to read their folders: the audiobook indexer (at start
  and every 5 minutes), the music library sweep and upload, the
  dashboard's audiobook reindex and a Files upload into the audiobooks
  folder, and the podcast downloader. A book indexed **before** this
  update that still won't play needs one "rescan my library".
* **"When I say X, I mean Y" for something the library doesn't have**
  answers "I don't have anything called Y in your library." instead of
  passing the turn to the Q&A model, which made up an answer. A Y that is
  a command, a question or something personal ("turn off the lights",
  "my wife") still goes on as before. "What else is **the band** (or the
  album, the song) Y called" answers the same way; a bare "what else is Y
  called" for a name the library lacks is still answered as a general
  question, since it can't be told from "what else is soccer called".
* **A hyphen inside a word no longer splits "Artist - Title".** A
  download titled "Lo-fi Piano Sample" was filed under the artist "Lo";
  "Jay-Z - Empire State of Mind" under "Jay". The separator is now a dash
  with a space beside it (`-`, `–` or `—`). The same rule names an
  untagged file the indexer finds, so a new "Artist-Title.mp3" with no
  spaces keeps its whole name as the title. Tracks already filed are not
  changed: fix one with **edit tags** in its Music drawer.


## 2026-10-17 — Files, Plugins and the update check: fixes from the rc2 smoke

Server update (core and dashboard; no migration).

* **Files keeps working while a drive can't be read.** On a Windows-hosted
  server, a card reader holding an unformatted card (any removable drive
  Windows can't read) made every Files call answer 500. Such a drive is
  now left out of the list until it can be read; everything else works.
* **The Plugins page shows the registry as it is after every change.** An
  upgrade waiting for its restart could vanish from the list and the nav,
  and a plugin refused at load could show "ok". The dashboard now re-reads
  the registry after each install, enable, disable, upgrade or uninstall
  before it answers, no longer misses a change while it re-subscribes to
  the database, and catches up after its database connection drops.
* **A plugin installed again after an uninstall asks for the restart.** The
  server can't drop code it has already run, so installing the same plugin
  again in the same run kept the old code while saying "complete". Now it
  says "installed — restart to finish it" and the Plugins page lists it
  under the restart, at any version, like an upgrade of a running plugin.
* **"Check for updates" never asks anything, and stops on time.** Every git
  the server runs has its questions turned off: no password or host-key
  prompt, no askpass window on a Windows desktop. A git that hangs is
  stopped, with everything it started, at its timeout. A failed check says
  why ("can't reach the update server", "the update server wants a
  password or a host key this server doesn't have", "the update server
  didn't answer in 10 s"), with git's own last line, instead of "domovoi
  unreachable". A checkout whose origin is SSH and whose host key the
  server's account doesn't know now fails at once: use the https origin
  the installers set up, or add the key.
* **Files loads as soon as the browser is paired.** Signing in from the
  "pair this browser" prompt, or pasting the household token there, now
  loads the libraries; the page used to stay empty until you left it. A
  satellite's log tab reads again after its sign-in the same way.
* **The sheet editor's "too large to save" names two different sizes**
  ("it is 8.4 MB, and the editor saves sheets up to 8 MB"; it said 8 and
  8).

## 2026-10-16 — Phone photos in chat: HEIC converted, refusals in words

Dashboard update (the web process; no migration) and a new Android APK.

* **The Android app converts photos the server can't read.** Many phones
  save camera photos as HEIC (some as AVIF), which the chat refused with a
  bare "upload failed". Now a HEIC, HEIF, AVIF or BMP picture, or a JPEG,
  PNG, GIF or WebP over the chat's 40 megapixels or 20 MB, is decoded on
  the phone, turned upright and sent as a JPEG of at most 2560 px on its
  long edge (about 1 MB; twice what the vision model is given). **A
  converted photo carries no metadata: its location, time and camera
  details stay on the phone.** A JPEG, PNG, GIF or WebP within the limits
  is still sent exactly as it is, metadata included. The kind is read
  from the file's bytes, not its name. Converting HEIC needs Android 9 or
  newer (AVIF, Android 12); an older phone says so and asks for a JPEG.
* **A refused picture says why, in the app and on the dashboard.**
  `POST /api/chat/uploads` answers a refusal with `{detail, code, ...}`:
  `415 unsupported_format` with `format` (`"HEIC"`, `"AVIF"`, ... from
  the file's magic bytes, or `null`), `413 too_many_pixels` with
  `max_megapixels`, `413 file_too_large` with `max_mb`. `detail` is
  still a plain sentence; a wrong file name's refusal is now one too (it
  was "unsupported image type .heic"). A browser can't convert HEIC, so
  the dashboard tells a HEIC photo to go through the app or be saved as a
  JPEG. The server decodes nothing new: the kinds it takes are unchanged.

## 2026-10-16 — Android app: "a newer app is available from your server"

A new APK, and a small change to the server's join page (`/join`); no
migration.

* **The app says when its server has a newer release** than the one on
  the phone: one quiet card on Home, "Domovoi 1.0.1 is available from
  your server", with **get the update** (it opens the server's app page in
  the browser, with this phone's APK, 64-bit or 32-bit, first) and
  **dismiss** (hidden until the next release). It asks the household
  server only, never the internet.
* **If the server hasn't downloaded the release yet**, the card says an
  admin can press **Download the app to this server** on the dashboard
  (Settings → Devices). After a server update that changes
  `android/release.json`, that press is still needed, as before.
* **Never for a Google Play install** (Play updates it), a debug build, or
  a copy signed with another key. Settings → About → App updates says
  which, or "up to date".
* **Room-mode phones** show it as a faint line at the foot of the room
  screen (update, after the phone's unlock; or hide).
* **The join page** takes `?abi=arm64-v8a|armeabi-v7a` (that APK first,
  when the server holds it) and `?update=1` (worded as an update).

## 2026-10-16 — Old computers become rooms from a USB stick

Server update (core, dashboard, the update unit's scripts; no migration).
A **preview**, like the other spare devices as rooms, and labelled so on
the card: so far it has been tried in virtual machines; real computers are
next.

* **Settings → Satellites → add a spare device → old computer (usb
  stick).** Name the room, press **Prepare the stick**: the server
  downloads Debian 13.7's installer image from Debian the first time
  (793 MB, used only if its SHA-256 is the pinned one, kept for the next
  stick) and makes the room's stick image in a minute or two. Write it with
  **Open in Raspberry Pi Imager** (2.0.3 or newer) or USBImager, start the
  old computer from it, type ERASE, approve its code. An old 64-bit PC,
  laptop or 2012-2017 Intel Mac with a processor from about 2009 on
  (x86-64-v2); a network cable while it sets up (Wi-Fi on the stick is off
  until it has been tried on real laptops). The guide:
  [SPARE_DEVICE_SATELLITES.md](SPARE_DEVICE_SATELLITES.md#old-computers-usb-stick).
* **The server needs `xorriso`** (an Ubuntu package, run as a program).
  New installs get it; on a Linux server with the update unit, the next
  update or **Restart** installs it (an `added-packages` step;
  `DOMOVOI_MANAGE_PACKAGES=0` in `/etc/default/domovoi-update` leaves it to
  you). Otherwise: `sudo apt install xorriso`. Until then the card says so.
* **Disk:** Debian's image (793 MB) plus about 800 MB per stick, at most
  three, under `~/.domovoi/satellite_media/`; **remove it from this
  server** on the card frees one. Under internet **No** a stick is refused
  unless Debian's image is already there.
* **New open routes on the core:** `GET /v1/usb-stick/<id>/domovoi-room-stick.img`,
  `…/os-list.json` and `…/domovoi-room-stick.rpi-imager-manifest`, each
  under a random id only the admin card shows (nothing on a stick is
  secret: [SECURITY_PRIVACY.md](SECURITY_PRIVACY.md#old-computers-the-room-stick)).
* **Secure Boot:** a room made from a stick keeps the boot loader it
  installed (its shim and GRUB are held, no fwupd), and its health card
  says **firmware needs the 2023 certificate** when Secure Boot is on and
  the firmware lacks Microsoft's 2023 CA, with how to update the firmware
  by hand. Health samples carry a new `boot` object on those rooms only.
* **USB_STICK_WIFI** (off; Settings → advanced): a stick made with it on
  asks Debian's own Wi-Fi questions. Not yet tested on hardware.

## 2026-10-16 — 1.0.0-rc2: previews say so, and the licences of what Domovoi downloads

Version 1.0.0rc2 (the app 1.0.0-rc2, versionCode 26101602). Nothing to do
after updating.

* **Previews are labelled.** Domovoi 1.0's previews work, but have been
  tried on fewer devices and may still change: the Windows installer,
  the phone's on-device assistant, and spare computers and phones as
  rooms. The dashboard's **add a spare device** card, the phone's join
  page, the app's assistant setup and room mode, and the installer now
  say "preview" (the installer used to say "test build").
* **[docs/LICENSES.md](LICENSES.md)** lists every model, voice and dataset
  a server, the app and the wake-word trainer download, with its licence.
  Two defaults are not permissive. The wake word `hey_jarvis` is CC
  BY-NC-SA 4.0, which is non-commercial. The answer model `llama3.2:3b` is
  under the Llama 3.2 Community License. Both are fine at home; read the
  page before you pass them on, or use them in a business. Settings →
  About, on the dashboard and in the app, links to it.

## 2026-10-16 — The update unit runs a verified copy of each commit, never the checkout

Server update (the update unit's scripts and `provision.sh`; no migration,
nothing to do by hand). Delta security review 2026-10-16, S4 / REV-10.

* **Root no longer runs anything from the working tree.** Before every
  update or Restart, `domovoi-update.service`'s new `ExecStartPre`, a
  root-owned verifier (`/usr/local/lib/domovoi-update/verify-update.sh`,
  from `scripts/linux/update-verifier.sh`), fetches HEAD into a mirror only
  root can write (`/var/lib/domovoi-update/mirror.git`, every object
  checked, read from the checkout by `git upload-pack` as the service
  user), verifies its signature there while signed updates are enforced,
  and writes the commit's `scripts/linux` and `docs/LINUX_HOST.md` into
  `/run/domovoi-update/<sha>`; the update runs from there. An edited,
  `skip-worktree`-hidden or symlinked file in the checkout (code running as
  the service user could make one) changes nothing root runs; with signing
  on, nothing unsigned runs as root at all. Root's git follows no
  replacement object or graft (rc2 review C3).
  ([LINUX_HOST.md, The update verifier](LINUX_HOST.md#the-update-verifier))
* **Existing boxes move over by themselves**: the first **Restart to apply
  changes** after pulling this still starts the old unit, whose
  `apply-update.sh` (the checkout's, one last time) hands over to the
  verifier; that run installs the verifier and replaces the unit
  (`ExecStartPre`/`ExecStart` through the verifier,
  `Environment=DOMOVOI_REPO_DIR`, `RuntimeDirectory=domovoi-update`; still
  `Type=oneshot`, `TimeoutStartSec=30min`) and **last update** shows an
  `update-unit` step. A unit edited by hand is replaced too, kept beside it
  as `domovoi-update.service.bak-<time>` (a `warn` step says where). The
  first run fetches the whole history into the mirror once (about 30 MB,
  some seconds); the fetch is bounded (`DOMOVOI_VERIFY_FETCH_TIMEOUT`,
  `DOMOVOI_VERIFY_FETCH_MAX_KB`).
* **`install-update-unit.sh` run from the checkout re-runs itself from the
  verified copy** once the box has a verifier (it says so), so a by-hand
  re-run can't install the checkout's own `update-verifier.sh`; the docs'
  by-hand commands all use `verify-update.sh export`. **The search
  helper** starts from the copy's compose file, by `docker compose`
  running as the service user.
* **New refusals**, before anything is touched: a commit with a symbolic
  link or a submodule under `scripts/linux` (`failed`, step `verify`); a
  HEAD that moved between the verifier's copy and the update (`refused`,
  restart again); a full update over tracked files hidden from `git
  status` by `skip-worktree` or `assume-unchanged` (`refused`, like local
  changes). A signature refusal now comes from the verifier, with the same
  `signature` step and result as before.
* **`provision.sh` reads the checkout through the same copy** on every
  run, re-runs and the Windows installer's repairs included
  (`/run/domovoi-provision/<sha>`, removed when it ends): the pin manifest,
  the Ollama pin, the units, the journald drop-in, `os-jobs.sh`,
  `gpu-runtime.sh` and `install-update-unit.sh`. A re-run with signing
  enforced and an unverified HEAD stops before using any of it. A dry run
  makes its copy in its own temp dir. The room image's `docker build` in an
  update now runs as the service user.
* **What still isn't bounded** (SECURITY_PRIVACY.md, Signed updates: what
  they bound): without signing, anyone who can write the checkout can
  commit, and that commit runs as root at the next Restart; code running as
  the service user still changes the core, the dashboard and the plugins
  that account runs; and the `docker` group the service user is in is
  root-equivalent on its own.
* **Windows installer:** Setup is still pinned to 606829c, whose
  `provision.sh` predates the verifier; a fresh install moves over at its
  first update, and the next `build.ps1 -Pin` brings the new `provision.sh`.

## 2026-10-16 — Release channels: stable and main; the version is a release label

Server update (core, dashboard, the update unit's scripts; no migration).
Nothing moves on an existing box: it keeps following `main`.

* **Settings → Configuration → Version names the release.** "1.0.0" on a
  release, "1.0.0 + 14 (abc1234)" past one, from the release tags (`git
  describe --tags`). `GET /v1/admin/version` gains `version`,
  `checkout_version`, `channel`, `channels`, `channel_pin`,
  `channel_pin_problem`, `channel_intended` and `latest_release`; the
  check gains `channel`, `upstream_version` and `latest_release`.
* **Two channels.** `stable` only ever moves to a release's commit;
  `main` carries every change. **New installs follow `stable`**:
  `provision.sh` defaults to it, and a release build of the Windows
  installer passes it. Until the first release (v1.0.0) there is no
  `stable` branch: those installs follow `main`, say so in their log, and
  the Version card says when the release is out.
  ([LINUX_HOST.md, Release channels](LINUX_HOST.md#release-channels))
* **An admin can switch the channel** (the card's **updates** row;
  `POST /api/config/version/channel`, security tier, 501 before setup,
  paused by the container guard like the pull). It never moves the code:
  the check and the pull follow the other branch from then on. On
  `stable`, "update available" means a newer release; a box that runs code
  newer than the latest release waits for the next one.
* **A release no longer counts as a dependency change.** A `pyproject.toml`
  whose only change is `[project]`'s `version` line doesn't re-sync the
  venv, so a box answered **No** takes a release that changes nothing
  else.
* **`DOMOVOI_UPSTREAM_BRANCH` may name several branches** ("stable main",
  which `provision.sh` now writes on the boxes it installs or repairs).
  With a branch pin the core compares with and pulls
  `refs/remotes/origin/<branch>` by name, and root also requires HEAD to
  be on one of the pinned branches, plain restarts included. Keep
  `/etc/default/domovoi-update` readable by the service user (0644): while
  the core can't read it, the card offers no channel switch.
* **`provision.sh --ref` is read by its shape** (delta security review
  S3): a full SHA is that commit, `v<digit>...` or `refs/tags/NAME` is that
  tag only, `stable`, `main` and `refs/heads/NAME` the branch, any other
  name the tag of that name when there is one, else the branch; a branch
  named like a tag or a SHA no longer wins. After the checkout HEAD must be the commit it named. A
  tag's commit is recorded, and a resumed install that finds the tag moved
  stops.
* **Tags are fetched on their own**, after the branches and never forced.
  A published tag that moved upstream stays as this server had it, and the
  card shows a warning about the labels; the check, the pull and the
  switch go on.
* **A pinned branch rewritten upstream** no longer stops **Restart
  Domovoi**: the commit the box last applied restarts with a warning; an
  update to anything else off the pinned branches is refused.
* **Root's git ignores `refs/replace` and grafts** (update unit,
  `provision.sh`, `install-update-unit.sh`, and the core's own git), so a
  signature check sees the commit HEAD names.
* **Windows installer:** `pins.iss` gains `DomovoiChannel`;
  `windows\build.ps1 -Pin <tag|SHA>` moves the commit, the channel,
  `provision.sh`'s pin and the tab-address flag together; Setup now
  fetches `provision.sh` from the pinned commit (606829c on main, channel
  `main` until a release build pins a tag); DomovoiHost fails a first
  install closed if the commit it checked out isn't the one pinned. "What
  Setup will change" ends with how to undo it.

## 2026-10-16 — Privacy fixes: the journal, "forget me", two routes before setup

Server update (core and dashboard, a database migration, V029) and a new
Android APK. From the delta security review.

* **The server's journal no longer holds the household token or what was
  said.** Every log line either process writes has the value of a
  credential-named parameter blanked (`device_token=***`, a WebSocket's
  `?token=`, a Bearer), and transcripts, searches and replies appear only
  as a word count (`<5 words>`) at the default level. To see the words
  while chasing a misrecognition, run with `LOG_LEVEL=DEBUG`. A journal
  from before this update can hold both until journald rotates it out
  (it is kept on disk, with no time limit): rotate the household token in
  Settings → Devices and run `sudo journalctl --vacuum-time=7d` if that
  matters to you. "Forget me" never reaches the journal (SECURITY_PRIVACY,
  Data at rest).
* **"Forget me" deletes a person only in their own voice.** "My name is
  X" + "yes" still adds the speaker's voice to X, now marked as a claim
  (V029). "Forget me" from a voice that doesn't match X's own samples
  removes only what that voice claimed and keeps X's profile and
  memories, and says so; an admin still deletes a person on the People
  page, which now marks claimed samples (where and by whom, for an admin).
  Samples saved before this update count as the person's own.
* **Pulling new code and clearing a container-guard tamper incident wait
  for setup** (`501` until an admin password exists, then an admin
  Bearer), at the core and the dashboard.
* `GET /api/people/{id}/profiles` (open) no longer shows a phone sample's
  room (`phone-<device id>`) or the claim details to a caller who isn't an
  admin.
* **Android:** a release build writes no transcript or spoken sentence to
  logcat (a word count instead), and on a shared screen the "this phone"
  view leaves Files and the assistant off, as the workspace does.

## 2026-10-16 — Crafted audio files, chat pictures and big sheets can't overwhelm the server

Server update (core and dashboard; no migration). Fixes from the delta
security review:

* **The tag reader keeps to a budget.** A small crafted audio file (a
  podcast episode, an upload, anything in the music folder) could make
  the core or the dashboard take gigabytes, or stall the core at every
  boot until its loop watchdog restarted it, again and again. Each read
  now holds at most 64 MB of a file, compressed tags inflate to at most 16 MB, and
  tags are read off the event loop, two files at a time. The answers for
  real files are unchanged.
* **A boot no longer re-reads the library.** The startup sweep skips every
  file already in the library before reading its tags, so it costs a
  directory walk and one query, however big the library is.
* **Chat pictures must be pictures.** An upload has to really be a JPEG,
  PNG, GIF, WebP or BMP (anything else is refused, whatever its name, with
  a message saying so) of at most 40 megapixels. A HEIC photo the phone
  app sends as `.jpg` is refused now; the model could never read one.
* **Very large sheets are refused on save.** Saving from
  the sheet editor into an .xlsx that unpacks to more than 16 MB, or a
  .csv over 8 MB, answers "too large to save from the sheet editor" and
  changes nothing; edit those in a spreadsheet app.

## 2026-10-16 — Android app: reply reports go to info@codersfarm.org

Android app only (versionCode 26101601, still 1.0.0-rc1); nothing changes
on the server.

* **Email draft to coders farm** (report this reply) now addresses the
  report to info@codersfarm.org, Coders Farm's public contact on Google
  Play. Earlier builds (26101501 and before) still address it to
  codersfarm@gmail.com.

## 2026-10-16 — Android app: the benchmark moves behind developer options

Android app only (a new APK); nothing changes on the server.

* **The on-device assistant benchmark is no longer in Settings → About for
  everyone.** It is a developer's tool, now under **developer options**:
  tap **app version** in Settings → About (or, with no server, the gear's
  **About this app**) seven times; from the third tap a toast counts down,
  the seventh says "Developer options on", and a **Developer options**
  section at the end of the page holds the benchmark and a switch that
  turns them off again. The phone remembers the choice. Release builds
  start with them off, debug builds on. The assistant's reply timings
  (long-press a reply) and the model settings' "last stop" timing show
  only with them on, too. Results and downloaded models are untouched.
* On a 32-bit install (no on-device assistant) there are no developer
  options: the version line is plain text. A 64-bit phone running the
  32-bit app still says, in About, which app has the assistant.

## 2026-10-15 — Older Linux laptops, and Fedora, openSUSE and Arch, can be rooms

Server update (core and dashboard; no migration). Laptops pick it up from a
new install command.

* **Ubuntu 22.04, Linux Mint 21 and Debian 11 laptops are no longer
  refused.** Their Python is too old for the satellite (3.10, 3.9), so the
  install command now gives such a computer **the satellite's own Python**:
  CPython 3.14.8 (3.13.16 on 64-bit ARM) from the python-build-standalone
  project, pinned by size and SHA-256 in `satellite/locks/linux-python.txt`,
  checked before anything unpacks it, and installed owned by root in
  `/usr/local/lib/domovoi-satellite/python` (removed by the uninstall).
  Debian 12/13 and Ubuntu 24.04 keep using their own Python, as before.
  Guide: [SPARE_DEVICE_SATELLITES.md](SPARE_DEVICE_SATELLITES.md#older-linux-and-fedora-opensuse-arch).
* **Fedora, openSUSE and Arch** install their packages with dnf, zypper
  and pacman (and always use the satellite's own Python). Any other Linux
  is told what to install and to run the command with `--skip-packages`.
* **Get the Linux Python** on the add-a-spare-device card has the server
  fetch it once (66 MB from GitHub for both kinds of computer, each file
  held to its pin; refused under "keep everything in the house") and
  serve it to laptops at `/v1/satellite-linux/files/…`; otherwise a laptop
  downloads the same pinned file from GitHub itself.
* **The satellite's own Python is not updated by the laptop's package
  manager.** A Domovoi update that pins a newer one reaches a laptop when
  its install command is made and run again.
* Refused, with the reason and the fix: a Debian upgraded from 10 without
  merged /usr (`sudo apt install usrmerge`), and a C library older than
  glibc 2.28.
* **A processor from before about 2009 is refused up front, on Linux and
  Windows** ("this computer's processor is too old for Domovoi"): the
  satellite's numpy (2.4 and later) needs x86-64-v2 (SSSE3, SSE4.2,
  POPCNT, CMPXCHG16B), so a Core 2 used to install everything and then
  fail at its first import. 64-bit ARM is not affected. **Debian 11's support ended in August 2026**; it installs,
  but prefer Debian 12.

## 2026-10-15 — A frozen core restarts itself, and the dashboard can restart it

On 2026-10-14 the core froze: port 6370 open, nothing answering, every
satellite offline, the phone app "core not answering", and the
dashboard's Restart useless, because it asks the core. It stayed that way
until a power cycle, which also erased the record (that box kept its
journal in RAM). What changed:

* **Two causes fixed.** The radio plugin decoded and fingerprinted audio
  on the core's event loop (about 1.9 s of frozen core per 20 s test
  track, more per real song; a decode that never returned froze it for
  good). It now runs in a child process, below normal priority, killed
  after `RADIO_FINGERPRINTER_TIMEOUT_SEC` (300 s; a sample 60 s), two at
  a time. Only a file the decoder refuses is skipped for good at once;
  any other failure (a file that isn't there, as with the media disk not
  mounted, a `systemctl stop` mid-track, a crash, the audio libraries
  missing, a timeout) is tried again later (10 min, doubling to
  a day; a track that times out 3 times is then skipped), and 3 failures
  in a row pause the fingerprinter (an hour, doubling to a day), said in
  the log and on the Plugins page under the radio plugin (`worker_notes`,
  new on `/v1/plugins` and `/api/plugins`). Loop lag while fingerprinting
  went from 1.8 s to 0.02 s. And database connects no longer wait for a
  free thread: a `localhost` database host is dialed at 127.0.0.1, and
  speech, synthesis, voice downloads and plugin installs have thread pools
  of their own (a Piper voice's first download no longer holds up a reply
  in a voice already on disk).
* **The core watches itself** (`domovoi/loop_watchdog.py`): an event loop
  stuck for 30 s, or three database probes without an answer, writes
  every thread's stack to the journal and `~/.domovoi/logs/core-watchdog.log`
  and exits (status 70) for systemd to start it again. Settings → Version
  shows the last time (**last freeze**). Settings: `LOOP_WATCHDOG_*` in
  `domovoi/.env.example`.
* **Restart the core**, for an admin, on Settings → Version, the
  Satellites page and Home, while the core doesn't answer: the dashboard
  ends it and systemd starts it again. No sudoers change. It ends only a
  core whose event loop gives no answer at all (`GET /v1/alive`, new; no
  database) for longer than the core's own watchdog waits (45 s by
  default), never one that is busy, slow, starting, or whose database is
  down; one press at a time.
* **Settings → Satellites says the core is down** instead of showing every
  room "offline · 19d ago" (that date was when the room's music player was
  first set up), and says when it is the database instead, or a core that
  runs but can't answer (`core_alive`, new on `/api/health`), which a
  restart won't fix. Cards show when each room was last heard from
  (`last_seen_at`, new on `/api/satellites`; the 24 h health prune now
  keeps each room's newest sample, so it stays right for a room silent
  longer).
* **The units** (`scripts/linux/units/`): the core is `Type=notify` with
  `WatchdogSec=90` and `TimeoutStartSec=15min`; the dashboard no longer
  waits for the core to start.

**What an existing box gets on its next update** (Settings → Version,
**Restart Domovoi** or **Restart to apply changes**, with the update
unit): the new code (watchdog, fixes, button), a
`domovoi-core.service.d/50-domovoi-restart.conf` drop-in
(`Restart=on-failure`, and `RestartSec=5` unless the unit has its own)
only if the core unit has no restart policy at all (`Restart=no`, a
hand-written unit; a policy of its own, `on-abnormal` say, is kept, with a
warning on the Version card), and the journal kept on disk
(`/etc/systemd/journald.conf.d/50-domovoi.conf`, `Storage=persistent`
only: its size stays journald's, or yours; `DOMOVOI_MANAGE_JOURNAL=0` in
`/etc/default/domovoi-update` opts out). **What it needs by hand, and only if wanted:** the
`Type=notify` + `WatchdogSec=` unit (systemd's own backstop for a core so
stuck its watchdog thread can't run) comes only from installing the
shipped unit (`docs/LINUX_HOST.md`, Make it an appliance) or re-running
`provision.sh`; the Windows install gets it from its next Setup run.
Without it the core's own watchdog and faulthandler still restart a
frozen core. A box without the update unit restarts with the code but
gets neither drop-in: add `Restart=on-failure` to the core unit yourself.

## 2026-10-15 — Android app: Android 16, report a reply, privacy, licences

Android app only (a new APK); nothing changes on the server.

* **The app targets Android 16 (API 36)**, as Google Play requires of new
  apps, and still runs on Android 8.0 and on 32-bit phones. On Android 16
  back gestures show where they lead (predictive back), now on Android 13
  to 15 too. The room mode screens draw under the status and navigation
  bars like the rest of the app.
* **Phones with 16 KB memory pages** run the app normally (no
  compatibility warning): every native library is 16 KB aligned, and the
  build refuses one that isn't. The room code's QR scanner moved to
  CameraX 1.4.2 for it.
* **Report this reply** (the on-device assistant): long-press a reply.
  The report shows exactly what it holds and takes a note; **save on this
  phone** keeps it (model settings → reports), **email draft to coders
  farm** opens your email app with it addressed to codersfarm@gmail.com
  (sent only when you press send there), **share as text** opens the
  share menu. The app itself sends nothing.
* **The microphone** is asked for with a one-line reason first; after a
  refusal Android won't ask about again, the mic button leads to the app's
  settings instead of doing nothing.
* **Settings → About → Privacy**: what the app keeps and where it goes,
  and a link to the privacy policy (`docs/PRIVACY_POLICY.md` on GitHub).
* **Timers on Android 14 and later** ring exactly once you allow "Alarms
  & reminders": Home's timers card offers it when it is off. Until then
  they can ring a few minutes late. (The app no longer asks for the
  alarm-clock-only permission Google Play restricts.)
* **Settings → About → Open-source licences** now lists every library in
  the app (139 in a debug build), with its licence and notices, made from
  the build itself.
* **Screen readers (TalkBack)** hear the assistant's state as it changes
  (listening, thinking, speaking), can copy or report a reply from the
  actions menu, and find every control labelled, on the assistant and
  room mode screens alike.

## 2026-10-15 — One name, one person: satellites ask before a second you

A server update (core and dashboard; no migration).

* **"My name is Alex" at a satellite no longer makes a second Alex
  without asking.** If someone already has that name and the room
  doesn't recognize the voice as them, Domovoi asks "I already know
  someone called Alex. Is that you?". A "yes" as your very next answer
  (within a minute) adds that clip to Alex's voice **for that room**,
  so the room knows you from then on: this is how you teach a new room
  your voice. A "no" adds you as a new Alex right away ("Okay, I've
  added you as a new Alex. An admin can give one of you a different
  name on the People page."). The phone's chat mic has its own question
  ("Add this phone's voice to …?"), where "no" still adds nothing.
* **A yes is a claim, not a proof.** Whoever answers "yes" adds their
  voice to that person's, as anyone in a room could already enrol a
  second person with the name. An admin sees every voice sample with its
  room and date on the People page and can delete a wrong one.
* **Two people with one name are never guessed between**, at a
  satellite or on the phone: "my name is …", "who am I" and "forget me"
  say so and send you to the People page ("An admin can rename or remove
  one of them on the People page"). "Who am I" also says when your voice
  matches two people, and whether they share a name.
* **Already have two Alexes?** (the old satellite path made them.) The
  People page marks everyone who shares a name ("same name", with each
  one's number). If they are the same person, forget the extra one and
  say "my name is Alex" again in any room that then doesn't know the
  voice; if they are different people, rename one.
* **The People page's rename works** (it used to say "not implemented").
  It is admin only and refuses a name someone else already has.
  `GET /api/people` rows carry `namesakes` (how many others share the
  name).

## 2026-10-15 — Licence clean-up: Domovoi's own tag reader and music-player client

Server update; no migration. Domovoi takes permissively licensed
dependencies only, and the last copyleft ones a server installed are gone:

* **mutagen (GPL)**, which read the tags inside audio files, is replaced
  by Domovoi's own reader (`domovoi/media_tags`). The library and
  audiobook indexers, the cover art, the lyrics and the podcast chapters
  read the same answers from the same files: checked on 42 files (18
  encoded and tagged by FFmpeg: MP3, FLAC, Ogg, Opus, M4A, M4B, WMA, WAV,
  AIFF, AAC; 24 taggers' quirks) and on 284 more encoder variants. Where
  the answer changed, it is a fix:
  * **A tagged FLAC, Ogg or Opus audiobook indexes.** It failed with an
    error before, and the book never appeared.
  * **WMA files get their artist and album** in the library, and an M4A
    with only an album artist gets that as its artist.
  * A tag with two artists (ID3v2.4) stores the first, not both joined by
    an invisible character the database refused; an ID3v2.3 tag written
    unsynchronised reads correctly (title, cover, lyrics); tags on a raw
    `.aac` file, or on an `.mp3` with no audio in it, are read.
  * Songs already in the library keep their rows (the indexer only adds
    new files); audiobooks are re-read at their next index.
* **python-mpd2 (LGPL)** is replaced by Domovoi's own client for the
  rooms' music players (`domovoi/clients/mpd_protocol.py`). Nothing
  changes in use. A title or search with a line break in it is now
  refused instead of being sent (it could end the command early).
* **lameenc (LGPL)**, which encoded the satellites' greeting and status
  clips to MP3, is replaced by the server's own `ffmpeg`, which a Linux
  server and the Windows install already have. On a server without
  `ffmpeg` on its PATH no clip is re-rendered, and the satellites keep the
  clips they have.
* **librosa** (with **soxr** and **soundfile**, which carry the LGPL
  libraries libsoxr and libsndfile) and **PyAV** (FFmpeg's LGPL libraries)
  are no longer installed either. Voice ID runs Resemblyzer's encoder
  itself (`domovoi/clients/speaker_encoder.py`) and gives the same voice
  embeddings, so every enrolled voice keeps matching; Whisper is handed the
  audio directly instead of through a temporary file, and transcribes the
  same words; the radio plugin's fingerprinter decodes with `ffmpeg`, and
  finds the same songs. `faster-whisper` and `resemblyzer` are now
  installed without the dependencies they declare
  (`requirements-no-deps.in`); a Linux server gets them from a second
  hash-pinned lock, `requirements-linux-py314-no-deps.lock`, which the
  update installs with the first.
* **Installing by hand** (a Windows PC, or a Linux box without the lock):
  after `pip install -e ".[real-clients,voice-profile]"`, run
  `pip install --no-deps -r requirements-no-deps.in` (it replaces
  `pip install --no-deps resemblyzer`).
* The packages left behind stay in an existing install's Python
  environment, unused, until removed by hand; a fresh install doesn't get
  them.

## 2026-10-14 — Play music in another room by voice

Server only (the app's manual gains the examples in its next build).

* **Name a room and the music plays there**: "play some music in the
  garage", "play Weezer in the office", "put on some jazz in the dining
  room", "in the garage, play jazz", and "stop / pause / skip / turn it up
  in the garage", "what's playing in the garage". The room you asked
  answers ("Playing Weezer in the garage, shuffled."); the room you named
  plays. Before, "play some music in the garage" searched the library for
  "some music in the garage" and played it in the room that asked. The
  language model's music tool takes a room too, for other phrasings.
* **Rooms are matched by their id and their label** in Settings →
  Satellites ("the kids room", "Alex's office"), room-mode phones and
  laptop satellites included, never by a near miss. "In here" is the room
  you're in. A room the house doesn't have is answered with the ones it
  has. "Everywhere": stop and pause act on every room that is playing; a
  play is one room at a time.
* **A song is still a song**: "play in the garage" plays the song "In the
  Garage". When a request reads both ways ("play dancing in the garage"
  with a song "Dancing in the Garage" and an artist "Dancing"), Domovoi
  asks; a yes plays the song where you are, a no plays the other in the
  garage.
* **What it won't do**: start music in a room whose speaker is offline (it
  says so); play from `/v1/intent`, which has no satellite to reach; let a
  satellite that connected without a pairing token start, stop or change
  the volume in another room (it may pause, resume, skip or ask what's
  playing there while that room is playing, as a guest may). A room whose
  music player isn't running is started on request, under its own room
  id. Radio stations still play only where they're asked.
* **Podcasts and audiobooks too**: "play the latest episode of The Daily
  in the garage", "play the audiobook Dune in the office", "resume the
  podcast in the kitchen", "play my audiobook in the office" — with the
  same rooms, answers and rules, picking up where that room left off for
  you. "Play my audiobook" on its own now resumes your book (it used to
  search the music library for "my audiobook").
* **A pause before the room name** ("stop the music … in the garage")
  still acts in the room that asked, as it did before: stop, pause and
  skip stay instant. To stop, pause or skip in another room, say the room
  first: "in the garage, stop the music".

## 2026-10-14 — A reload no longer signs the admin out

Server update (core, dashboard and a database migration, V028); the
update applies the migration.

* **Reloading the dashboard keeps you signed in for an hour.** For 60
  minutes after you enter the admin password in a browser, a reload, or
  a new tab in that browser, is fully signed in: no password prompt, and
  saving settings, restarting, plugins and the rest all work as before
  the reload. The hour counts from when you signed in, not from when you
  last did something. After it, a reload is **view only** as before, and
  the first change asks for the password.
* **Only that browser, only that sign-in.** Another phone or computer
  still needs the password, and **sign out** ends it at once (so do
  revoking the session and changing the password from another device).
  On a computer other people use, sign out when you're done.
* **The Admin card says until when** ("keeps you signed in until 14:32"),
  once, with no countdown; the sidebar says **Admin** rather than
  **Admin (view only)** while it lasts.
* **Settings → Configuration → Security → Stay signed in after a reload**
  sets the minutes (0 to 1440); **0** is the old behaviour, where every
  reload is view only.
* **Sign in once after updating.** The dashboard's sign-in cookie is now a
  secret of its own rather than the admin token itself (a browser sends a
  cookie to every port of the server, so other services there used to see
  the token). A browser signed in before the update therefore shows
  **signed out** after its next reload; sign in once and it is back, with
  the hour. A tab you haven't reloaded stays signed in.
* **The household token and the command recordings need the sign-in in
  the tab.** A tab reloaded more than the hour after you signed in (view
  only) no longer shows them; it says "sign in again" there instead. Inside
  the hour a reload is signed in and shows them as before.
* **A sign-out that didn't reach the server says so** ("Not signed out —
  the Domovoi server did not answer … try again") instead of showing
  signed out while the server still had you signed in.
* **API:** `POST /api/auth/resume` (new), and `GET /api/auth/status`,
  `POST /api/auth/login` and `/setup` now also answer
  `reload_window_min`, `resume_until` and `resume_in_sec`
  ([API_REFERENCE.md](API_REFERENCE.md) §3.1,
  [SECURITY_PRIVACY.md](SECURITY_PRIVACY.md#staying-signed-in-across-a-reload)).

## 2026-10-13 — Wake-word training: turn it on in Settings, train on the GPU

Server and dashboard update; no migration. A Linux server or the Windows
install with an NVIDIA GPU also gets the NVIDIA Container Toolkit at its
next update. What changes:

* **Training is switched on from the dashboard.** Settings → Wake Words has
  a **Wake-word training** card (admin). Off, it lists what training needs
  against this server: about 32 GB of disk the first time, a download of
  about 22 GB, once, a server with 24 GB of memory, and the time per
  word (about 20 minutes on an NVIDIA GPU, about 75 on 8 CPU cores). It
  refuses, saying why, when the internet answer is **No**, the disk or
  memory is short, or Docker isn't running. **Turn on wake-word training**
  builds the trainer image, checks the GPU, downloads the training data and
  switches training on, in the background, with progress and errors that
  stay; no shell, no restart. Before, training had to be set up by hand
  (`WAKE_WORD_TRAINER_ENABLED`, `WAKE_WORD_TRAIN_COMMAND`), which the
  Windows install couldn't do at all. **Train** is greyed until training is
  on.
* **"Hey Domovoi" trains.** A phrase with a word openWakeWord's dictionary
  lacks ("domovoi", "domo") failed every run: the model upstream downloads
  for such words is no longer served. The core now sends the phrase's
  pronunciations from Domovoi's own phonemizer, the "say it like" list
  first (Domovoi = DOH-moe-voy); espeak-ng inside the trainer image covers
  only a word it sent nothing for. Training again on a new set of clips now
  uses them (it reused the first run's features), and under WSL a training
  lands on the card it picked (it took the first card whatever it chose).
* **A training never outlives its run.** A time limit, a cancel or a core
  shutdown left the training container running, and the next try started a
  second one. The container is now named and labelled, a leftover is
  removed before each run, the wrapper removes its container at its
  deadline and when told to stop, and the core sweeps once after each
  start. A word cut off by a restart stays queued and trains again
  afterwards. Each word's whole output is kept in
  `~/.domovoi/wake_trainer/logs/<slug>.log`. A word that is training has a
  **Stop training** button (it goes back to *recording* with its clips).
* **No copy of a recording is left behind.** The copies of the recorded
  clips a run makes in the trainer's cache volume go however the run ends,
  stopped and timed out included (the container gets a stop signal and a
  grace period first); a run killed outright is scrubbed by the next stop,
  run or start, and deleting a wake word removes its training files.
  **Turn off and free the space** removes the trainer and its data, after
  showing their size.
* **Voice keeps priority while a word trains.** The container is capped
  (all but a quarter of the CPUs, a low CPU weight, 12 GB of memory with no
  swap) and lowers its own priority; on a GPU server it takes the least
  busy card, away from the chat model. A CPU-only server asks before
  training is turned on and before each **Train**, with the estimate and
  "voice answers more slowly".
* **New settings** in Settings → Configuration → Wake words (advanced):
  training on or off, the **Training time limit** (a fixed hour before; now
  sized to the server unless set: an hour on a GPU, at least two on the
  CPU), synthetic clips, validation clips, steps, the share of recorded
  clips, CPUs and memory. Every `WAKE_TRAINER_*` line in `domovoi/.env`
  now reaches the trainer; the systemd drop-in the docs used to ask for is
  no longer needed. The command, the image and the docker binary stay out
  of the dashboard on purpose: they name what runs as the service user.
* **The trainer image is pinned:** the base image by digest, openWakeWord
  and piper-sample-generator by commit, every Python package by version
  (`scripts/wake_word/docker/constraints.txt`), the synthetic voice and the
  feature models by SHA-256. The training data is pinned too: the two
  Hugging Face datasets at fixed commits, the feature files and the
  background zips by SHA-256 (a cache filled before checks once, about a
  minute).
* **Set up for the GPU, a training needs the GPU:** when Docker can't reach
  it any more, the word fails saying so instead of training for over an
  hour on the CPU under the GPU's time limit.
* **A setting can't hold a newline any more** (Settings → Configuration, and
  any `.env` write): a line-based reader saw the text after it as a setting
  of its own. The update unit reads `domovoi/.env` the way the core does.
* **The NVIDIA Container Toolkit** on a Linux server or the Windows install,
  only where an NVIDIA GPU is visible (`scripts/linux/gpu-runtime.sh`):
  NVIDIA's apt repository with its key checked against a pinned
  fingerprint, the toolkit at 1.20.1-1 (not held), the `nvidia` runtime in
  Docker's configuration and a Docker restart; never a driver. A fresh
  install runs it as `provision.sh`'s new `gpu-runtime` step, an existing
  one at its next update or **Restart Domovoi**, while core and web are
  stopped (Postgres and the rooms' players restart once). A try that fails
  waits a day before the next (no `apt-get update` and Docker restart at
  every Restart), unless the admin presses **Turn on** or **Check the GPU
  and trainer again** first. Under **No** the update downloads nothing, and
  answering **No** stops a download or rebuild already running; `DOMOVOI_MANAGE_GPU_RUNTIME=0` in
  `/etc/default/domovoi-update` leaves it alone. The update unit also
  rebuilds the trainer image after an update that changes it, only where a
  household built it (`DOMOVOI_MANAGE_WAKE_TRAINER=0` leaves it alone).
  docs/LINUX_HOST.md, "Wake-word training".
* **Licence:** a model trained at home is for that household. It can't be
  shipped as a Domovoi default or shared, because the training data is
  non-commercial (`scripts/wake_word/README.md`, section 5).
* API: `GET /v1/admin/wake/trainer` and `GET /v1/admin/wake/trainer/footprint`
  (admin reads), `POST /v1/admin/wake/trainer/enable` and
  `POST /v1/admin/wake/trainer/disable` (security tier: Bearer only, 501
  before setup, 409 with the reason), `POST /v1/admin/wake/train/stop` and
  `POST /v1/admin/wake/forget` (admin), and the dashboard's
  `/api/wake-words/trainer`, `/trainer/footprint`, `/trainer/enable`,
  `/trainer/disable` and `/{id}/train/stop` (docs/API_REFERENCE.md).

**What to do:** on a server with an NVIDIA GPU, update first (**Pull the
latest**, then **Restart to apply changes**), so Docker can reach the card.
Then, as the admin, Settings → Wake Words → **Turn on wake-word training**,
confirm, and wait: about 13 minutes on a fast line for the build and the
data download (you can leave the page). Create a wake word, record at least 15 clips on a
satellite (hundreds for an XVF3800), **Train** (about 20 minutes on the
GPU), and push it to a room. On the Windows install Domovoi can't see the
system drive's free space: the card asks you to confirm that C: has at
least 40 GB free (docs/WINDOWS_HOST.md, "Training wake words"); until the
installer is re-pinned past this release, a new Windows install also gets
the NVIDIA Container Toolkit at its first update, not during Setup.
A trainer set up by hand keeps working: its time limit is now two hours
unless you set one.

## 2026-10-13 — Android: a spare phone or tablet as a room (room mode)

Server and Android update; no migration, no satellite upgrade.

* **An old phone or tablet can be a room.** On its charger, it listens for
  the wake word, answers, plays the room's music, takes announcements and
  (on phones with an echo canceller) drop-ins, like a Pi satellite. Open
  **Domovoi Room** (a second icon the app adds) or Settings → Satellites →
  **Use this device as a room**, read the explainer, allow the
  microphone, scan or paste the room code from the dashboard, and approve
  the six-digit code the phone shows. Guide:
  [SPARE_DEVICE_SATELLITES.md](SPARE_DEVICE_SATELLITES.md#phones-and-tablets-room-mode).
* **Before the first phone room: refresh the satellite media caches once**
  (dashboard, Settings → Satellites → prepare satellite media → Refresh
  caches; needs the internet). The phone runs the same openWakeWord models
  as a Pi and fetches them from the server's new signed `/v1/wake-base`
  channel, which serves only what that cache holds. Without it the room
  connects but says the server has no wake-word models yet.
* **A room phone holds only its room's own key** and the server's pinned
  fingerprint, never the household pairing. On a phone that is also a
  household device, the normal app is locked while it is a room, the
  household's timers, live updates and downloads stop on it, and leaving
  takes the phone's PIN, pattern or fingerprint: such a phone **needs a
  screen lock to be a room**. Leaving offers to keep the room or forget it
  ([SECURITY_PRIVACY.md](SECURITY_PRIVACY.md#a-room-phone-android-room-mode)).
* **A room's server must be on the home network** (a private address, or a
  `.local`, `.home.arpa`, `.lan` or `.internal` name), https or not: a room
  code naming anything else is refused.
* **It works on 32-bit phones and from Android 8.0** (the armeabi-v7a APK
  too): room mode uses none of the on-device assistant's libraries.
* **What Android asks of it:** a notification and the green mic dot for as
  long as it listens; after a restart, one tap on "tap to resume"; the
  microphone privacy toggle makes it deaf, and the screen and the
  dashboard then say **mic blocked**.
* **The app's other microphone users take turns:** a phone drop-in call,
  the chat mic and the on-device assistant now say "the microphone is in
  use by …" instead of being silenced by Android when another one has it.
* Building: CameraX and ZXing's core (Apache-2.0) join the app for the
  room code's scanner. The dashboard side of "add a spare device" (the
  room code and its QR) is in the Linux spare-device notes below.

## 2026-10-13 — A spare Windows laptop or PC can be a room

Server, dashboard and satellite update; no migration. Pis and Linux laptops
are unchanged.

* **Settings → Satellites → add a spare device** now gives a **one-line
  command for Windows PowerShell** too. Paste it on a Windows 10/11 PC
  (64-bit), signed in as the person whose account it will run in, in a
  normal (not administrator) window. It installs **for that account only,
  with no administrator rights**, into `%LOCALAPPDATA%\Domovoi\Satellite`,
  starts at sign-in and **stops at sign-out**. Guide:
  [SPARE_DEVICE_SATELLITES.md](SPARE_DEVICE_SATELLITES.md#windows-laptops-and-pcs).
* **Unsigned for now**: the satellite's code carries no signature (Python
  itself is signed by its foundation). Antivirus may warn about a command
  that downloads and starts programs; the card and the guide say so.
* **The same trust model as Linux**: the bundle runs only if its SHA-256 is
  the quoted one, the server proves its fingerprint before anything is
  written, and the Python and every library are pinned by SHA-256 in
  `satellite/windows-runtime.json`. The server can fetch them once (**get
  the Windows files** on the card, ~96 MB from python.org and PyPI, each
  file checked) and serve them to laptops at
  `/v1/satellite-windows/files/…`; otherwise a laptop downloads the same
  pinned files itself.
* **Never on the PC that runs the server**: the installer refuses there.
  The PC that runs the server can't be a room yet: nothing in its tray
  does that.
* **A tray icon** (filled red while audio leaves for the server, mute, the
  approval code, Allow / Not now for "ask me" with every change listed),
  power questions (plugged-in sleep and lid, each default No, undone on
  uninstall), and **Installed apps → Uninstall**.
* A Windows satellite looks for a server that moved by its name and
  address only, never by sweeping the network (new `[pc] server_search`:
  `sweep`, `names`, `address`).
* The satellite code channel carries `.ps1` files now (the installer); a
  Pi downloads none of them.
* A Windows satellite **refuses to start** on a `config.toml` value it
  won't use (a device name that is not "default", a number or a plain
  name; an unknown setting), like a Linux laptop: the tray shows *Domovoi
  satellite didn't start* and the line to fix, and it stays stopped until
  **Start satellite**. It sends no `settings_ignored` (that is a Pi's).
* Fixed: retiring a room and then adding a room with the same name in the
  same server session left the new room's music player without its record,
  so the next retire left its container behind.
* Every satellite: a sound or wake-word list can write only inside its own
  cache, and only sound files / wake-word models; a path with a drive
  letter, a colon, a backslash or one leading out through a link is
  refused (it could reach a Windows PC's Startup folder).
* A Windows satellite whose control pipe is already taken by another
  program stops and says why in the tray, rather than listening with a
  tray that can't see or mute it.
* **A Windows satellite brings Microsoft's Visual C++ runtime** (14.44;
  the wake word's onnxruntime needs it and doesn't carry it): Microsoft's
  own copies, from the `msvc-runtime` wheel, pinned in the lock and placed
  beside the satellite's Python — no administrator, nothing for the rest of
  the PC. They are updated with Domovoi's lock, not by Windows Update. The
  installer also says when Smart App Control is on or in evaluation: it may
  block parts of the satellite that aren't signed yet.

## 2026-10-13 — A spare Linux laptop or mini PC can be a room

Server, dashboard and satellite update; no migration. Pis are unchanged.

* **Settings → Satellites → add a spare device** (admin): name the room and
  get a **one-line install command** for a Debian or Ubuntu laptop or mini
  PC, and a **QR code** of the same enrolment code for a phone's room mode.
  The code is not a password: the device still waits for its approval code
  in the dashboard, like a Pi. Guide:
  [SPARE_DEVICE_SATELLITES.md](SPARE_DEVICE_SATELLITES.md).
* **The command checks what it runs**: it runs the download only if its
  SHA-256 is the one the dashboard quoted, and the installer makes the
  server prove its fingerprint before it writes anything; the device is
  pinned to that server from then on and won't run unpinned. The command
  itself is only as trustworthy as the dashboard page it is shown on, which
  is plain HTTP on the LAN: before running it, check that it downloads from
  your server's address and that its `fp=` is the fingerprint under
  **Settings → About** on another device. Make a fresh command after
  updating Domovoi (an old one refuses the new download). The server
  address in a code must be on the home network.
* **Python packages from a hash-pinned list** (`satellite/locks/`, one per
  Python version and machine): pip takes only the files whose SHA-256 the
  list names, and builds nothing from source.
* **Uninstall from root's own copy**,
  `bash /usr/local/lib/domovoi-satellite/install-pc.sh --uninstall` in the
  satellite's account, or, for a dedicated account, from your
  administrator's account with `sudo … --uninstall --account <its account>`.
  The installer and uninstaller fix their PATH and name every tool in full.
  It acts only
  on the paths written into it and on root's own record of what it
  changed, never on anything the satellite's account can write.
  `--purge` removes the satellite's files (root's copy of its purger, under
  the system's Python: never the satellite's own code), and the installer
  refuses an account that already runs a Domovoi server. On a desktop every
  sudo step comes first; sudo then forgets the password before the
  satellite's code runs, in a fresh venv and a session with no terminal.
* **A spare computer whose settings don't load stays stopped** (exit 78)
  instead of restarting every few seconds, and its tray and
  `python -m satellite.client --status` say why.
* **The dashboard refuses a satellite setting the satellite would refuse**
  (an ALSA device name that is not a plain one, text over 120 characters
  or with a line break), with the reason, instead of "sent".
* **The laptop asks you** whether the server may update and restart it on
  its own ("automatic", like a Pi) or must wait for your OK in the tray
  ("ask me"). Either way it gets **no root helpers**: no Wi-Fi re-joins, no
  clock setting, and **plugins that install something as root on a
  satellite stay Pi-only** for now. The dashboard doesn't offer those for
  a laptop.
* **A tray icon** shows when the microphone is live (filled red), mutes it,
  shows the approval code and the waiting updates; plain GNOME gets the
  same controls in a small window from the app menu. Headless boxes use
  `python -m satellite.client --status|--approval-code|--mute|--unmute`.
* **Battery in a room's health block** (a laptop's level, charging, on the
  charger), with a nudge to set a charge limit when it sits full on the
  charger. The installer offers one (and lid/sleep settings), each asked,
  each defaulting to No.
* The core serves the satellite code as one file too
  (`/v1/satellite-code/bundle.tar.gz` and its `bundle.sha256`), open like
  the rest of the satellite channel and held by the container guard's
  freeze.
* Satellite media prep now evaluates `satellite/requirements.txt`'s
  platform markers for the board it prepares (the `onnxruntime==1.20.0`
  pin and `spidev` are ARM-only lines now); a Pi card gets what it got.
* **Every satellite, Pis included: tighter settings from the server.** A
  settings change from the server may name only the settings the
  dashboard's form has, by their exact name (a near-miss such as a trailing
  space is refused, not tidied up), and never the pinned server, its
  address or the device section. An audio device name, from the server or
  in `config.toml`, must be a plain ALSA device (`hw:1,0`,
  `plughw:CARD=Device`, `default`, …): one that makes ALSA run a command
  is refused, and so is the player's use of one. A **Pi** whose stored
  config already names one (no SSH to fix it) starts on its board's
  default for that setting and says so: **"a setting ignored"** on its
  dashboard card and in its health block. A spare computer refuses to
  start instead and says why (it has a terminal). A satellite's sound sync
  now prunes only the clips it put there.

## 2026-10-13 — Android: talk to Domovoi on the phone

New Android build only; nothing changes on the server.

* **The Assistant tab listens**: tap the mic, ask, and Domovoi answers on
  the phone, in text and aloud, with no server and no internet (airplane
  mode included). It stops listening when you stop talking; one tap stops
  it talking. Replies to typed questions stay silent unless "read typed
  replies aloud too" is on in its model settings.
* **It speaks with the phone's voice from Settings → Voice** (Kristin
  unless you picked another, once downloaded there), else the phone's own
  text-to-speech voice.
* **First-time setup now downloads 2.45 GB**: the language model plus the
  speech files (44 MB: Moonshine speech to text and Silero end of speech,
  both MIT). A phone set up for text only gets the speech files offered on
  its first tap of the mic.
* **The microphone opens only on that tap**, one app feature at a time,
  and the audio is never kept: only the words, as the question.

## 2026-10-13 — Android: Domovoi on the phone (text chat, no server needed)

New Android build only; nothing changes on the server.

* **An Assistant tab answers on the phone itself**, with no server and no
  internet once its model is on the phone (airplane mode included). It is
  a tab of local mode, beside Music, Videos and Files; with a server
  connected it is on Home's grid, the drawer and the rail, and can be put
  on the bottom bar from Settings → Phone bar. It always says "on this
  phone": it is separate from Chat, which talks to the server, and the two
  never share a conversation. Text only in this build; voice comes next.
* **First use downloads the model once: 2.41 GB** (Gemma 4 E2B,
  Apache-2.0), shown with the free space it needs before it starts. Wi-Fi
  only unless "allow mobile data" is on; it carries on in the background,
  resumes after a dropped connection or a restart, can be paused or
  cancelled, and is checked against its SHA-256 before use. **Delete
  model** in the assistant's model settings frees the space.
* **Which phones:** the 64-bit app on a phone sold with 8 GB of memory or
  more. Others see why it isn't available, and no download button; the
  32-bit app has no assistant at all, as before. The model runs on the CPU;
  the GPU is an opt-in in the model settings.
* **Conversations are kept only on the phone** (outside backups, never sent
  to a server), with delete and "clear all conversations". A shared screen
  (the kitchen tablet) doesn't offer the assistant, as it doesn't offer
  Chat.

## 2026-10-12 — Android: 32-bit phones, and Android 8 fixes

New Android build only; nothing changes on the server.

* **The app installs on 32-bit phones again** (old and budget phones,
  Android Go), from Android 8.0 up. Since the on-device assistant arrived
  it installed on 64-bit phones only (`INSTALL_FAILED_NO_MATCHING_ABIS`).
  A release now attaches one APK per processor type: **arm64-v8a** for
  almost every phone, **armeabi-v7a** for 32-bit ones, x86_64 and x86 for
  emulators. The 32-bit APKs have **no on-device assistant** (its engine
  is 64-bit only): its card is simply not there, and everything else works
  the same. Which APK, and what each Android version gets:
  [ANDROID_COMPATIBILITY.md](ANDROID_COMPATIBILITY.md).
* **Android 8: the keyboard no longer opens by itself** over Music's
  filter or Home's announce box at every start.
* **Problem reports on Android 8 to 10 say what they record** (crashes and
  freezes); "not responding" closes are recorded from Android 11.
* Building: `./gradlew assembleDebug` still makes one APK for a phone and
  the emulator; `-Pdomovoi.apkPerAbi` makes one per ABI, and an App Bundle
  carries all four (android/README.md, "ABIs and APKs").

## 2026-10-12 — Kristin is the house voice; the Microsoft Edge voices are gone

Server, dashboard and Android update; no migration. What changes:

* **The default voice is now Kristin** (it was Norman). A server still on
  Norman moves to Kristin once, on its first start after the update, and
  only once Kristin is on disk: it downloads her first (a box answered
  **No** to the internet question keeps Norman until her files are there;
  the provisioning already fetched all three voices). Nothing recorded
  whether Norman was picked on purpose, so every server on Norman moves:
  **pick Norman again in Settings → Voices if you prefer him**, and he
  stays. A room that chose its own voice keeps it. The phone app speaks
  Kristin when it knows no server voice.
* **The Microsoft Edge online voices are dropped.** Microsoft's service had
  started refusing them, every reply they spoke went to Microsoft, and
  their library (edge-tts) is LGPL. The "Add a cloud voice" card is gone,
  every registered cloud voice is removed on the update, and a room or a
  default that was set to one speaks in the house voice, Kristin. The
  speech chain is local only: Piper, then the system voice. An old
  `TTS_ENGINE=edge` in `domovoi/.env` reads as `piper`, and a
  `TTS_EDGE_VOICE` line is ignored.
* **The update uninstalls edge-tts** (LGPL-3.0) from the server's Python
  environment, after a successful re-sync and never during a rollback, the
  way it removed piper-tts; its MP3 decoder `miniaudio` and their
  dependencies (aiohttp and friends) leave the Linux lock too. This removes
  an LGPL package from Domovoi's dependencies.

## 2026-10-12 — Norman says short sentences right; Settings → Voices play buttons say why they can't play

Server, dashboard and Android update; no migration, nothing to do but
update (and update the app).

* **Norman no longer babbles short sentences.** Norman (the default until
  this batch) ran away on a short sentence said on its own: a "say it like" preview
  ("Alex.", "Domovoi."), a one-word reply ("Okay.", "Done."), the
  "Hi, I'm Norman." of its own sample, came out as two to six seconds of
  sound in no language. The phonemes were right; Kristin and Linda say the
  same ones correctly. A voice is now checked once when it first says a
  short sentence, and one that runs away (Norman) says its short sentences
  after a lead-in sentence that is cut off again, so only the sentence is
  heard. Longer sentences are said exactly as before. The phone does the
  same, and Norman's built-in sample clip is re-made.
* **"Say it like" reads respellings better.** A syllable no dictionary
  knows goes by the usual respelling key (uh as in but, ay as in say, zh as
  in measure: `SEER-shuh` was "SEER-shoo"), a light last "ren", "sel" or
  "dem" is said like the end of "Cameron" (`Camryn = KAM-ren`), and a
  respelling that runs together into a dictionary word with the same
  stress (`CAM-er-on`) is read as that word. The preview toast says what
  was previewed in words ("Camryn → KAM-ren"); the voice's phonemes are on
  the play button's hover. An entry saved before may sound slightly
  different: `NOO-yen` now ends like "Cameron" too; write `noo-YEN` for a
  full "yen".
* **Settings → Voices play buttons say why they can't play**, instead of
  "sample failed: 502 Bad Gateway". A registered voice's sample is made by
  the server on the household device tier, and the page now passes the
  server's own sentence through ("Cori can't speak right now: ..."). (That
  day Microsoft's service was refusing the Edge voices with HTTP 403; they
  are gone now, see the entry above.) A
  catalogue voice an install kept (Cori) downloads on its first sample,
  as on its first reply. The upload form's file pickers and fields are
  the dashboard's own controls now.

## 2026-10-12 (later) — The router learns a satellite's new name after one reboot

Server, dashboard, satellite and Android update; no migration. After the
Wi-Fi fixes below, each satellite renamed itself `domovoi-<room>` at the
first reboot. But it did so after it had already asked the router for its
address as `raspberrypi`, so the router showed the new name only after a
**second** reboot. On 2026-10-12, dining-room had been rebooted twice and
showed its name; office, garage and basement had been rebooted once and
did not. What changes:

* **The name is set before the Wi-Fi joins.** A new unit,
  `domovoi-hostname.service`, sets the host name on every boot before
  NetworkManager starts. It runs a small root-owned helper, not the
  satellite's own code. A new card gets it from media prep. An older card
  installs it at its next boot after the satellite upgrade, once:
  `systemctl disable` or `mask` turns it off for good. A hand-built
  satellite gets it only if you ask for it (PROVISIONING.md §8.4). That same boot,
  having renamed the unit, asks the router for its address once more under
  the new name, so **one reboot is enough**. A new card is named before
  setup even joins the house Wi-Fi.
* **The Health card says what the boot step did.** It has a new **boot
  network step** line: *applied* (what changed), *nothing to change*,
  *skipped* (and why, e.g. a host name you chose yourself), *failed* (the
  error), *not run* (and since when), *running*, or *not installed*. It
  also shows the satellite's current **host name**, the one the router
  should show. The Android app's satellite overview shows the same. A
  satellite not yet upgraded shows neither.
* **"Reboot needed" comes back once.** The boot step's version moved
  from 1 to 2, so every upgraded satellite asks for one more reboot.
  That reboot installs the unit that sets the name before the network
  starts.

**What to do:** update the server, upgrade each satellite (Settings →
Satellites → the room → **Upgrade satellite**), then unplug each one for a
few seconds once it says **reboot needed**. A satellite already renamed by
an earlier reboot needs only that one. Check the router's client list
afterwards, or the room's **boot network step** and **host name**.

## 2026-10-12 — Every tab has its own address

A dashboard-only change (reload open tabs once).

* **The address bar follows the tabs.** Settings' tabs are
  `#settings/about`, `greetings`, `voices`, `wake-words`, `recordings`,
  `devices`, `phone-bar`, `satellites`, `models`, `internet` and
  `configuration`; Music's are `#music/library`, `player`, `queue`,
  `playlists`, `stats` and `jobs`; Calendar's views are `#calendar/month`,
  `week` and `day`. Clicking a tab changes the address, Back goes to the
  tab before, and a bookmark or link opens its tab. Old addresses keep
  working: `#settings` is Settings on Greetings, `#satellites` is
  `#settings/satellites`, and a tab a page doesn't have opens its first
  one.
* **`#settings/configuration/setup`** is where the Windows installer's
  "Open Domovoi" goes. On a box nobody has claimed, Settings →
  Configuration now opens the **first-run admin setup** by itself (at
  this address and at `#settings/configuration`), with the setup code
  field ready for a paste; on a claimed box it only says the admin
  account is already set up.
* **Where the setup code is** is now said for the kind of server: on a
  Windows install, the installer's last page (run the installer again for
  a fresh code); on a Linux server, `~/.domovoi/setup-code.txt`.

## 2026-10-12 — Satellites stay on the Wi-Fi (upgrade each satellite, then reboot it once)

Server, dashboard, satellite and Android update; no migration. The router
kept counting the satellites as new devices and they kept dropping off the
server. What changes:

* **A server restart no longer knocks the satellites off the Wi-Fi.** A
  satellite used to read the server's "connection refused" during a restart
  as a dead network, and drop and rejoin the house Wi-Fi (a fresh DHCP
  exchange every time, and again every 5 minutes while the server stayed
  down). It now touches the Wi-Fi only when neither the server's machine
  nor the router answers — plus, for a lossy link, once (at most once an
  hour) after the server has been silent for 10 minutes while the router
  answers.
* **A satellite never falls back onto its own setup hotspot.** Wi-Fi
  recovery brings back the house network's profile by name; the setup
  hotspot's saved profile (`domovoi-setup`) is deleted once setup is over.
  A satellite found hosting its setup network anyway says so (the room's
  Health card: **setup hotspot on**), recovers, and reboots after 15
  minutes if nothing else works.
* **Wi-Fi power saving is off** on the satellites, and the server waits
  20 s instead of 5 s for a satellite's keep-alive answer before dropping
  it (`WS_PING_TIMEOUT_SEC`; a dead connection is still noticed within
  about 30 s).
* **Each satellite is named after its room**: host name `domovoi-<room>`,
  in the router's client list instead of a row of `raspberrypi`, and
  `domovoi-<room>.local` over mDNS. A host name you chose yourself is left
  alone.
* **A satellite finds the server by name first** (`domovoi.local`, or the
  name the server tells it), then at the address that worked last time,
  and sweeps the network only as a last resort; it saves what worked. So a
  server whose router hands it a new address keeps its satellites. Every
  candidate must prove it holds the server key the satellite is paired
  with, so a name cannot hand a satellite to another machine. A DHCP
  reservation on the router is now optional, for the server and the
  satellites alike; never give a satellite a static address on the Pi
  itself.
* **The dashboard shows Wi-Fi by signal strength.** The number on each
  satellite card is the signal at the satellite, in dBm, coloured green at
  -60 dBm or better, amber from -60 to -70, red below -70 (move the
  satellite or the router closer). The Mbit/s rate is shown next to it but
  no longer colours anything: an idle link reads the 1 Mbit/s beacon rate,
  which is why every idle satellite used to look red. A satellite that has
  not been upgraded keeps the old display until it is. The Android app's
  Satellites and Home screens follow the same rule. "How's your wifi?"
  answers with the signal too.

**What to do, in order:**

1. Update the server (Settings → Version → Update) — it serves the new
   satellite code.
2. Upgrade each satellite: Settings → Satellites → the room → **Upgrade
   satellite**. It restarts in a few seconds; from then on it leaves the
   Wi-Fi alone through server restarts, never recovers onto its hotspot,
   finds the server by name, and reports its signal.
3. **Reboot each satellite once** (unplug it for a few seconds and plug it
   back in). The upgrade restarts only the satellite program; the three
   settings that need root (hotspot profile gone, power saving off, host
   name) are applied at boot. Until it has rebooted (or while that step
   reports an error), its Health card and the Android app say **reboot
   needed**, with the reason. What the reboot changed is in the room's retained log
   (`network settings (applied as root at boot): changed: …`).

A newly prepared card has all of this from its first boot; nothing to do.
A hand-built satellite without `domovoi-provisioning.service` applies the
three settings with `sudo ~/satellite-venv/bin/python -m
satellite.net_settings` (satellite/PROVISIONING.md §8.4).

## 2026-10-12 — Your own American-English voices speak again

* **An uploaded Piper voice trained on American English now speaks.**
  Most voices people train (and most `en_US` voices) use espeak's
  `"en-us"` phonemes; since the update below they fell through to the
  robotic system voice. Domovoi's converter now writes that set too, picked
  per voice from its `.onnx.json` (`"espeak": {"voice": "en-us"}`), so such
  a voice sounds like itself again with nothing to do. A voice trained on
  another set (not English) still can't speak and falls through to the
  system voice, but Settings → Voices now says so beside it, and at upload.
* **Play buttons play the voice they name.** A voice not downloaded yet
  plays a short built-in clip of itself (web and phone); a voice with
  neither shows no play button.
* **The phone's own voice pick speaks the chat mic's replies.** With
  Settings → Voice on a voice of its own (not "same as the server") and
  that voice downloaded, the phone speaks each reply itself, with the
  server's "say it like" list, and asks the server for no audio
  (`speak=false` on the voice turn; an older app or server keeps today's
  behaviour).

## 2026-10-12 — A new voice, and words it says the way you tell it

A server update (it adds migration **V027**; the update runs it, and its
dependency change needs the internet once).

* **Domovoi sounds different after this update.** It now speaks with one
  of three public-domain voices: **Norman** (male, the new default),
  **Kristin** or **Linda** (female). A server that spoke with the old
  default (`en_US-lessac-medium`) or a voice of the old catalog built on
  it (amy, ryan, kusal, joe, kathleen, alan, alba) moves to Norman at its
  first start: `TTS_PIPER_VOICE` in `domovoi/.env` is rewritten, the old
  voices leave the Voices list (a room that had picked one speaks in the
  default), their model files are deleted from `~/.domovoi/piper_voices/`
  (nothing outside that folder), and Norman is downloaded (63 MB, checked
  against its pinned SHA-256). The greetings and clips re-render in it. A
  server already set to one of the three keeps it, and so does one set to
  the old catalog's Cori (public domain too, no longer offered); your own
  uploaded voices stay (one trained on American-English "en-us"
  phonemes, such as most `en_US` voices, fell through to the system voice
  until the next entry above: the converter writes that set too now).
* **To pick another:** Settings → Voices → **Domovoi's voice**, with a play
  button for each. The phone app offers the same three, so the house and
  the phone can sound alike.
* **Say it like.** When a word comes out wrong, add it under Settings →
  Voices → **Say it like**: the word and how it sounds in plain letters,
  stressed syllable in capitals (`Siobhan` = `shiv-AWN`); play it before
  you save. Three entries ship and can be changed or removed: Domovoi =
  `DOH-moe-voy`, Domo = `DOH-moe`, Nguyen = `win`. The list is stored in
  the database (V027) and read by the phone (`GET /api/voice`).
* **Why:** the old voice engine, `piper-tts`, is GPL-3.0 and carries
  espeak-ng (GPL-3.0), and the old voices' licences don't allow every use.
  Domovoi now turns text into speech sounds with its own converter
  (`domovoi/phonemizer`: CMUdict, BSD-style; the rest MIT) and runs the
  voice on ONNX Runtime (MIT). The update **uninstalls `piper-tts`** from
  the venv (a step on the Version card says so). If you install by hand,
  `pip uninstall -y piper-tts piper-phonemize` after updating.
* **`espeak-ng` is no longer installed** by the Linux provisioning; it was
  only the robotic last-resort voice. A server that has it keeps it, and
  uses it if the Piper voice is ever missing.
* **The fast lane's `fastlane` extra is gone.** Its recognizer,
  sherpa-onnx, compiles espeak-ng into its PyPI wheels. To keep trying the
  lane, install sherpa-onnx yourself ([CPU_HOST.md](CPU_HOST.md#the-streaming-fast-lane));
  a copy already in your venv stays.
* Text with no Latin letters at all (another script) is answered with
  "Sorry, I can't read that out loud." instead of silence.

## 2026-10-12 — Satellites: ready for spare devices (nothing changes for a Pi)

Server and dashboard update; no migration, no satellite upgrade needed.
Groundwork for running satellites on spare Linux laptops and Android
phones later. **Pi satellites behave exactly as before.**

* **A satellite may now say what it can do.** Its hello can carry a
  `supports` list and a `board` (`linux_pc`, `android_room`). The server
  then sends it only what it listed, and the dashboard offers only those
  actions. A satellite that sends no list (every Pi) gets everything, as
  before. The names and what each one unlocks are in
  docs/uml/satellite-protocol.md ("Declared abilities").
* **Settings → Satellites shows a board badge** ("Linux PC", "Android
  room") on such a device's card. Restart, Upgrade, the Settings tab, the
  live log, announcements and wake-word recording are greyed with a short
  reason when the device didn't offer them. Pi cards look the same as
  before.
* **The health block can show a battery and "mic blocked"** for devices
  that report them. A Pi doesn't.
* **The Settings → Satellites sections have their spacing back.** The
  Broadcast card no longer touches the satellite cards above it.

## 2026-10-12 — Phone voice profiles: "my name is …" from the chat mic

A server update. It adds migration **V026** (the update runs it).

* **Your voice on the phone is kept apart from your voice in the rooms.**
  A phone's mic hears a voice very differently from a satellite's, so a
  person now has phone samples next to their satellite samples.
  Satellites only ever match satellite samples, so nothing said into a
  phone changes how the rooms recognize anyone. The phone matches your
  phone samples when you have any, otherwise your satellite ones as
  before.
* **Saying "my name is …" into the phone no longer makes a second you.**
  If that name is already someone, Domovoi asks "Add this phone's voice
  to …?"; "yes" on your very next press (within a minute) adds it, up to
  three phone samples per person, the oldest dropped
  (`VOICE_PROFILE_PHONE_SAMPLE_CAP`); "no", or saying anything else,
  changes nothing. If two people share the name, it won't guess which one
  you are and says so. A new name is enrolled as before, from the phone's
  sample. The same goes for "this is …" introductions on the phone.
* **Someone enrolled only from a phone is unknown to every satellite**:
  their only samples are phone samples, which satellites never use. If
  they then introduce themselves at a satellite ("my name is …"), the
  satellite enrols a second person with the same name, as it does today
  for any existing name (that duplicate-name gap on satellites is
  unchanged in this release); an admin can delete the extra one on the
  People page.
* **People page:** a person's profile now lists their voice samples in two
  groups, satellite and phone, each with a delete button (admin).
* **The migration** files any sample a phone enrolled before this update
  (stored under the phone's `phone-…` id) as a phone sample, so it stops
  counting towards that person's room voice.

## 2026-10-12 — Chat mic fixes: "Hey Domovoi, …" and "what's playing"

A server update and a new Android build.

* **Saying "Hey Domovoi" into the phone's mic no longer hides the
  request.** A satellite's transcript starts after its wake word; the
  phone's held it ("Hey Domovoit, play Suicide Boys."), which no command
  matched, so the turn went to the language model with the name buried
  in it, and a random song played. The server now takes a leading wake
  phrase off before routing, however speech-to-text spells the name;
  the chat keeps what was said. (Server.)
* **"What's playing" from the phone answered that the playing song was
  paused** — the mic pauses the phone's music while you hold the button,
  and the turn reported it then. It now reports the player as it was
  when you pressed. (App.)
* **Connecting the app to a different Domovoi clears the phone's player.**
  What was queued from the old server (its songs, stations, episodes,
  books) stops and leaves the mini player, and a cast to one of its rooms
  ends on the phone; nothing of it is asked of the new server. Servers are
  told apart by the identity the app pinned, so the same Domovoi at a new
  address, a reconnect, or switching between this phone and the server
  keeps everything playing. Songs saved on the phone stay. (App.)
* Not a bug: when a request picks one song, that song is the phone's
  whole queue, so the mini player shows its play button once the song
  ends. Music playing before a turn pauses while you hold the button,
  comes back when you let go, and dips under the spoken reply.

## 2026-10-12 — Android: an on-device assistant benchmark, and a bigger app

New Android build only; nothing changes on the server.

* **The app is much bigger: about 82 MB built for phones only
  (`./gradlew assembleDebug -Pdomovoi.abis=arm64-v8a`), about 147 MB as
  built by default** (which also carries the emulator's x86_64
  libraries), up from about 25 MB. It now carries the speech-recognition
  and language-model engines the coming on-device assistant needs
  (sherpa-onnx, built here without its text to speech; ONNX Runtime;
  LiteRT-LM), stored uncompressed. The phone's own voice is Android's
  text-to-speech engine.
* **Settings → About has an "On-device assistant benchmark" card**, which
  measures how fast this phone runs the assistant's models. With no server
  paired, the gear on the phone's own Music / Videos / Files screen reaches
  it. Nothing is downloaded until you ask: "download all" fetches the
  models (2.58 GB as the card counts it, about 2.8 billion bytes) from
  their public hosts (never with the household token), on Wi-Fi only
  unless you allow mobile data, in the background with a notification you
  can pause or cancel. The assistant itself is not
  in this build yet.

## 2026-10-12 — Chat: talk to Domovoi from the app's chat screen

New Android build and a server update (it adds migration **V025**; the
update runs it). Update the server first: the new app's mic needs it.

* **A mic in the chat composer.** With nothing typed, the send button is a
  mic. It opens a big hold-to-talk button: press and hold to talk, let go
  to send, slide your finger off the button to cancel; pressing again while
  Domovoi is speaking stops the reply. The thread sits underneath showing
  the latest exchange; scroll down into it for the whole chat, back up past
  its top for the button again. The app asks for the microphone the first
  time.
* **Spoken turns are answered like a satellite's** — the same commands, the
  same follow-ups ("did you mean …?" is answered by your next press, and
  "yes" picks it up) — and both sides are saved into the thread, so voice
  and typed messages scroll together. The reply is spoken on the phone.
* **The phone is its own device.** Music, an artist, an album, "play
  something", playlists, an audiobook or a podcast's latest episode asked
  for by voice play **on the phone**, with its own player (a book or an
  episode picks up where you left off); pause, next, volume and "what's
  playing" act on it. Timers and reminders set from the phone are
  house-wide, as from any room. Intercom ("tell the kitchen dinner's
  ready") works. A satellite's own settings (its Wi-Fi, its voice) are
  politely refused. Not yet from the phone: radio, chapters / skipping /
  speed in a book, "add this song to …" (the phone says it can't yet), and
  "drop in on …" (use a room's drop-in button).
* **Who spoke.** Each spoken message carries a small marker naming who
  Domovoi recognized, in the app and on the dashboard's chat, lighter when
  it isn't sure (and, in the app, when it names someone other than the
  phone's owner, set per server under Settings → Connection → **This
  phone belongs to**). Voice profiles enrolled on a
  satellite may not match a phone's mic as well, so the marker can say
  "voice not recognized" for someone a satellite knows.
* **For operators:** turns are logged under `phone-<device id>` like a
  room. A recording stays in memory for the turn only. Before first-run
  admin setup the phone's mic is refused (`501`), like the drop-in call.
  New endpoints: `POST /v1/phone/voice` (core) and
  `POST /api/chat/threads/{id}/voice` (dashboard); chat messages gain
  `source` and the speaker fields (API_REFERENCE.md §2.1, §3.18).

## 2026-10-12 — Chat: a vision model that suits a processor, and pictures shrunk for it

A server update. To read pictures in chat, install the new default vision
model (below) unless you already picked one.

* **The default vision model is now `qwen3-vl:2b-instruct-q4_K_M`**
  (Qwen3-VL 2B Instruct, Apache-2.0: a 1.9 GB download, ~3.2 GB in
  memory), not `qwen2.5vl:7b`, which takes minutes per picture without a
  GPU. It came out on top of a benchmark of ten vision models on a
  processor alone: it reads screenshots, receipts and charts well, and it
  started answering in about half a minute rather than minutes. **If you never
  picked a vision model**, chat now names this one: install it in
  Settings → Models (its card in the catalog, or pull it by name). If you
  picked one, nothing changes. **On a box with an NVIDIA GPU**, pick
  `qwen2.5vl:7b` there instead (the catalog calls it the GPU pick). Also in
  the catalog now: `qwen3-vl:4b-instruct-q4_K_M` (better answers, ~1.5x
  slower, for a box with 24 GB or more) and `gemma4:e2b-it-q4_K_M`
  (quickest, but misreads small text at the size chat sends). The vision
  cards show each model's licence. A model picked in the Vision row reaches
  the dashboard's chat when the dashboard restarts.
* **Pictures reach the model upright and at most 1280 px on the long
  edge.** A full-size phone photo used to fill the model's whole context,
  and the reply stopped after a sentence. The shrunk copy is kept beside
  the upload (`~/.domovoi/chat_uploads/<token>-1280.jpg` or `.png`) and
  goes with the thread; the thread still shows the picture as it was sent.
* **A message with pictures gets a context window of its own:**
  `ollama_vision_num_ctx` (Settings → Models, *Vision context window*,
  default 8192), so four pictures in one message fit; at Ollama's usual
  4096 it refused them. The dashboard's chat reads it when it restarts.
  Those calls also send `think: false`, so a vision model that reasons
  first by default answers straight away instead of in silence.
* **`scripts/linux/provision.sh`** writes `OLLAMA_VISION_MODEL` with its
  tier's pin (both tiers: the 2B above) the way it writes the other model
  keys (a value the household set is kept), and pulls it: **+1.9 GB**.
  `--no-vision-model` leaves the pull out.

## 2026-10-11 — Ubuntu's jobs, switched off, no longer leave the box "degraded"

A server update; nothing to do.

* **`systemctl --failed` stays empty after `os-jobs.sh` masks Ubuntu's
  background jobs.** Under **No**, timers that were running when they were
  masked (`apt-daily`, `apt-daily-upgrade`, `motd-news`) showed as failed
  ("Unit to trigger vanished") and the box reported "degraded" until the
  next start. Each one is now stopped before systemd reloads, and every
  unit the helper masks, disables or unmasks has its failed mark cleared,
  marks an earlier version left included, at the next **Restart
  Domovoi**. `unattended-upgrades.service` keeps running until the next
  boot, as before, so an upgrade already under way is never cut short
  (docs/LINUX_HOST.md, "Internet or not").

## 2026-10-11 — Chat: pictures say what they need, and failures read in plain words

New Android build and a server update; nothing else to do, unless you want
chat to read pictures.

* **Pictures need the vision model, and chat now says so.** A message with
  pictures is answered by the vision model (Settings → Models, the Vision
  row: `qwen2.5vl:7b` unless you picked another), which is not installed
  by default. A picture used to come back with Ollama's raw error in red
  ("Client error '404 Not Found' for url 'http://localhost:11434/api/chat'
  …"). Now, on the dashboard and in the app, the paperclip explains instead
  of opening the picker, and a picture sent anyway is answered at once with
  "Pictures need the vision model qwen2.5vl:7b, which isn't installed on
  this Domovoi. An admin can install it in Settings → Models, or pick
  another vision model there." Ollama is not asked. A signed-in admin on
  the dashboard gets a link to that tab; the app opens the dashboard's
  Settings page. **To read pictures, install the vision model there.**
* **Every chat failure reads as a plain sentence**: model not installed,
  vision model that can't read pictures, not enough memory, Ollama
  unreachable or too slow, anything else it reported, an empty answer. The
  exception, with Ollama's address, goes to the web backend log only.
  Replies saved before this update are read out the same way.
* **Text questions after a picture work.** The thread's earlier pictures
  went to the chat model with every later question, and Ollama refuses a
  picture handed to a text-only model, so one picture broke the rest of the
  chat. Pictures now go only to the vision model.
* **For clients:** the send stream's `error` event is `{detail, code,
  model}`; a reply row keeps the code as `stats.error_code`; `GET
  /api/chat/models` adds `vision_installed` (`false`: a picture would be
  refused; `null`: Ollama couldn't be asked). The codes are in
  API_REFERENCE.md §3.18.

## 2026-10-11 — Long lists load as you scroll

New Android build; on the server, the usual update. Update the server
first: the Android app already installed keeps working against it (it gets
the answers it was built for), and the new app still works against a
server that hasn't been updated (Music still pages there, by offset; the
other lists arrive whole, as before).

* **Music, Videos, Files, Audiobooks and Podcasts load a page at a time**,
  on the dashboard and in the app. The first 50 rows show at once; the
  next 50 load as you near the bottom, with "showing N of M" and a
  **retry** when a page fails. Music's library loses its page arrows for
  the same scrolling (web and app), and a page grew from 12 rows to 50.
* **The app's video feed keeps going past the first page**: as you near
  the end of what is loaded, the next page joins the feed.
* **The phone's own lists page too** ("your device" and the offline app):
  music, videos and photo albums are read a page at a time off the phone's
  media index, and a picked folder builds its rows a page at a time.
* **Every search, filter and sort runs on the server** and covers the
  whole list. New: a search box on Audiobooks, Podcasts (shows, and the
  episodes of one show) and in the Files list (this folder), on the web and
  in the app, and sort choices on the web's Videos, Files and Audiobooks.
* **Select all** on Music and Files selects the loaded rows; its tooltip
  says how many.
* **API:** every list behind those pages takes `limit` (default 50, max
  200) and a `cursor` from the previous answer's `next_cursor`, and
  answers with `total`, `has_more` and `next_cursor` (API_REFERENCE §1.7).
  A client that sends no paging parameter gets the answer it always got:
  the whole list for Videos, a Files folder, Audiobooks and Podcasts (the
  bare array for those three), and Music's 50-row page with `offset`.
* **Videos and Files listings are cached between pages** and re-read when
  a folder changes, a write through the server lands, on **Rescan**, or
  after five minutes. A cold read of a 10,000-entry folder fell from ~6 s
  to ~0.13 s, and of 10,000 videos from ~2 s to ~0.1 s (Windows dev box);
  later pages take ~25 ms.
* **Videos reads every library whole.** The 2,000-videos and 2,000-folders
  per library limits are gone. 50,000 videos show their first page in
  ~1–1.5 s and every later page in ~50 ms. The one limit left is time: a
  drive still being read after two minutes is listed as far as it got, and
  the Videos page says so. An app from before this update still gets at
  most 2,000 videos per library (the list it was built to hold).

## 2026-10-11 — Android: "your device" on the Files, Music and Videos pages

New Android build; nothing to do on the server.

* **Files, Music and Videos have a switch at the top: the server, or
  "your device".** "Your device" shows the phone's own folders and
  photos, music and videos exactly as the app does with no server
  connected; playing something there plays it on the phone. Switching back
  shows the server's page where you left it, and each page remembers its
  side until the app is closed.
* **There, each row's Download is an Upload** that sends that file to the
  server: a track to the Music library (indexed at once), a video to the
  Videos library (Documents on a server without one), anything else
  through the send-to-home sheet, where you pick the library and folder.
  The row shows the progress; a toast says where it landed. The file
  streams, so a long phone video uploads without running the app out of
  memory.
* **A device an admin blocked from changing files** (Settings → Devices)
  sees why above the list and its Upload buttons refuse with the server's
  reason; so does a read-only Music library. Uploads use the same doors
  as the dashboard's (`/api/music/library/upload`, `/api/files/upload`), so
  nothing changes in who may write where.
* **A spell in the background no longer drops the app to local media.**
  Coming back after ~30 s away (the system folder picker is enough) used
  to land on the phone's media next to a healthy server, and the page you
  were on lost its place. Only time the app spends on screen trying the
  server now counts toward the 10 s fallback, with a fresh check on the
  way back; out of the house the fallback works as before.

## 2026-10-11 — Satellites moves into Settings, a phone bar you pick, and stopped rooms read quiet

Dashboard and Android build; nothing to do on the server beyond the usual
update.

* **Satellites is a Settings tab now** (Settings → Satellites, next to
  Devices; on Android, Settings → Satellites). It left the sidebar, the
  phone's bottom bar, the Android rail and drawer and Home's "everything"
  grid. Everything on it works as before, with the same sign-ins: the room
  drawer, approvals, adoption, announcements, preparing satellite media.
  Old links and bookmarks to `#satellites` open the tab, and so do Home's
  room cards and problem rows. The satellites count badge is gone with
  the sidebar row (Settings has none); the tab's first line counts the
  rooms.
* **The phone bar is home · music · videos · chat**, and each phone can
  pick its own: Settings → **Phone bar** on the dashboard and in the app,
  or "edit the bar" on Home's
  "everything" grid. Home stays first; two to five tabs; plugin pages can
  go there too. It is kept on that phone only (the browser's storage, the
  app's settings): another phone, or a private window, keeps the default.
  Calendar moved to the "everything" grid. A shared screen still leaves
  people, chat, files and news off, whatever its bar says.
* **A stopped room no longer looks like it is playing on Home.** A room's
  player keeps the last song loaded after a stop, and Home showed that
  song at 0:00 as if it were on; Music and Satellites already said
  nothing. Home now shows a stopped room as quiet, on the dashboard and in
  the app.

## 2026-10-11 — Android: the video feed stops when you leave, and phone videos go to Videos

New Android build; nothing to do on the server beyond the usual update.

* **The video feed pauses when the app leaves the screen** (the home
  button, another app, the screen turning off) and picks up where it was
  when you come back, if it was playing then; a video you paused stays
  paused. It used to keep playing out of sight. This is the swipe feed
  for both the server's Videos tab and the phone's own videos.
* **The screen stays on while a feed video plays** (buffering included);
  paused or stopped, it times out as usual.
* **Send to home puts a video in the server's Videos library** by default
  (the new `core:videos`, see "A Videos library" below). It used to
  default to Documents, and an `.mp4` to Music; a phone's `.mp4` now counts
  as a video. A server without that library gets videos in Documents; the
  sheet still lets you pick any library.

## 2026-10-11 — The update unit: "No internet" quiets Ubuntu too, and the lock works on Ubuntu 26.04

Two changes to `domovoi-update.service` (`scripts/linux/apply-update.sh`)
on Linux servers.

* **Ubuntu's own background jobs follow the internet answer.** After every
  healthy restart or update the unit runs, the new
  `scripts/linux/os-jobs.sh` sets them to the answer in Settings →
  Internet. Under **No** it masks `apt-daily.timer`,
  `apt-daily-upgrade.timer`, `unattended-upgrades.service`,
  `motd-news.timer`, `ua-timer.timer`, `apport-autoreport.path` /
  `.timer` and `snapd.snap-repair.timer` (only those installed and not
  masked already; it writes down what it masked in
  `/var/lib/domovoi-os-jobs/masked`). Under **Yes, always** or
  **Sometimes** it unmasks exactly those again. Not answered: nothing
  changes. A box answered **No** stops checking for Ubuntu updates at its
  next **Restart Domovoi**: update it by hand (`sudo apt update && sudo
  apt upgrade`) on a day it is online, or switch the answer. To keep
  managing those timers yourself, set `DOMOVOI_MANAGE_OS_JOBS=0` in
  `/etc/default/domovoi-update` (provision.sh honours it too). In the
  Windows installer's WSL distro it also turns `wsl-pro` and snapd off;
  on any other Linux box they are left alone. What it changed is in the
  journal (`journalctl -u domovoi-update`), and the last update lists an
  `os-jobs` step; when it could not set them (a unit it could not mask),
  that step is a warning and Settings → Version shows why under the last
  update (docs/LINUX_HOST.md, "Internet or not").
* **Taking an update on a box answered No** (one that would download) now
  needs one more restart than before: switch to **Sometimes**, restart,
  switch back to **No**, and **restart once more**, or Ubuntu's updaters
  stay unmasked from the Sometimes restart until the next one. The
  refusal message says so.
* **The hash-pinned lock now works on Ubuntu 26.04.** Opted in
  (`DOMOVOI_USE_LOCK=1`), the re-sync installed the build tools with
  `pip install --require-hashes -c <lock> setuptools wheel`, which the pip
  in Ubuntu 26.04's venv (25.1) refuses, so every update that changed the
  dependencies rolled back. It now installs them the way the manual
  install does. Boxes set up by `scripts/linux/provision.sh` are opted in
  (`DOMOVOI_USE_LOCK=1` in `/etc/default/domovoi-update`); every other box
  keeps the default, off.

No action needed unless you answered **No** and want Ubuntu's updates to
keep running (set `DOMOVOI_MANAGE_OS_JOBS=0`).

## 2026-10-11 — The setup code is no longer written to the journal

The first-run setup code used to be printed in a banner on every boot
until the admin was claimed, and under systemd that banner went into the
journal and into any log bundle exported from it. Now the core prints the
code only when its stdout is a terminal.

* Run as a service, the core logs one line instead, at WARNING (so it
  shows at every `LOG_LEVEL`): where the code file is and that you enter
  it on the dashboard (Settings → Configuration → Admin → "set up
  admin"). The code itself is not in `journalctl -u domovoi-core` any
  more.
* **A code already in the journal stays valid** for the rest of its 24 h
  window (a restart reuses the file's code while it is inside it), and
  the old journal lines stay as long as the journal keeps them. If that
  matters, claim the admin account now (the code is then deleted), or
  delete `~/.domovoi/setup-code.txt` and restart the core for a fresh one;
  `journalctl --vacuum-time=...` drops the old lines.
* Read it from the file, as the user the core runs as:
  `cat ~/.domovoi/setup-code.txt`. On a box set up by
  `scripts/linux/provision.sh` that user is `domovoi`:
  `sudo cat /home/domovoi/.domovoi/setup-code.txt`.
* Started by hand in a terminal, the core still prints the banner with the
  code, as before.
* `python -m domovoi.main --reset-admin` follows the same rule: it prints
  the new code in a terminal, and only where the file is when its output
  is redirected.
* The dashboard's setup prompt and the `403` from `POST /api/auth/setup`
  now point at the file first.

No action needed. If you read the code from the journal, read the file
instead.

## 2026-10-11 — A Videos library

There is now a core Videos library, `core:videos`, read from the new
setting `VIDEOS_DIR` (default `~/Videos`).

* Like the other media folders, it is created at the first boot after the
  update when it is inside the home of the user the dashboard runs as. A
  folder elsewhere (an external drive) is never created for you; make it
  yourself.
* It shows in Files as **Videos**, and the Videos tab lists what is in it.
  The Videos tab still finds videos in every other library too.
* Set it in Settings → Configuration → Advanced → Paths → **Videos
  directory** (signed in as admin), or as `VIDEOS_DIR` in `domovoi/.env`.
  A change takes effect after a restart.

Nothing to do unless you keep your videos somewhere other than `~/Videos`.

## 2026-10-11 — The container guard: loud alerts for failed containers, a freeze on tampering

The core now knows which Docker containers should be running — its
database and the rest of the compose stack, each room's music player,
every plugin's declared containers — and checks them every 30 seconds
(docs/CONTAINER_GUARD.md). One Flyway step (V024).

### Upgrading

1. **Update the server** as usual; the update unit applies **V024**
   (`container_incidents`, `container_guard_baselines`). Without it the
   guard still checks and shows its findings on the Containers page, but
   records no incidents and freezes nothing.
2. **Nothing alerts in the first 3 minutes** after the core starts, and a
   failure must last 2 minutes before it does. If a banner appears after
   the update, read it: it is about a container that really is down or
   different. An amber "running an older … image than the one Domovoi
   pins: recreate it" is a container that hasn't followed a pin bump (an
   old `domovoi-searxng` from before the pins, for example) —
   `docker compose up -d <service>` from `domovoi/` puts it on the pin.
3. **Plugins:** Jellyfin, RomM and Kiwix 1.1.0 declare their containers
   (SDK 1.5) and are watched; older versions keep working and are marked
   "containers not watched". Upgrade them from the Plugins page (they
   still load on an older core).
4. **Phones:** the new APK adds the notifications (a "Container problems"
   channel) and the banner.

### What changes

* **A banner on every dashboard page** while something is open: red for
  tampering and for a required container's failure, amber for an optional
  one's (SearXNG, Letta, Flyway). Guests and shared screens see only
  "Something needs an admin's attention." Home's problems list gets a row;
  the new **Containers** page (`#containers`) has the details, and the
  admin's acknowledge and clear.
* **A failure** (missing, stopped, crash-looping, unhealthy, an older
  image of its own repository than the pin, Docker down) alerts and
  resolves by itself; one that keeps coming back within 15 minutes stays
  one incident. **Tampering** (an image from another repository than the
  pin or without registry provenance, a music player image the core
  didn't build, an unknown container under Domovoi's compose project or
  music player names, privileged or host settings)
  alerts and **freezes plugin installs, upgrades and enables, satellite
  code and payload pushes, satellite media preparation, and updates**
  (`423`) until an admin clears it after review. Everything else keeps
  working.
* **Android**: one notification per incident on paired phones (taken
  back when it resolves or is cleared), the same banner, and a row in the
  app's Home problems; tapping opens the details. At once while the app is
  on screen; otherwise with its background sync, about every 15 minutes
  and only on Wi-Fi or Ethernet.
* **When Docker is down on a compose install**, the database container is
  down with it, so no incident can be recorded: Home's "the database isn't
  answering" row is the alert (docs/CONTAINER_GUARD.md).
* Resolved incidents are kept 90 days.
* **SDK 1.5** for plugin authors: `[[containers]]` in the manifest and
  `ctx.add_container(id, resolve)` (docs/PLUGIN_DEVELOPMENT.md). The
  install trust screen lists a plugin's containers.
* Settings: `CONTAINER_GUARD_ENABLED`, `..._INTERVAL_SEC`,
  `..._BOOT_GRACE_SEC`, `..._FAILURE_GRACE_SEC`, `..._DAEMON_GRACE_SEC`,
  `..._TAMPER_CONFIRM_SEC`, `..._COMPOSE` (docs/CONTAINER_GUARD.md).

## 2026-10-10 — Guests can change the music in a room that is playing

A friend on a phone browser tried to change the queue of a room that was
playing and could not even find the music: the tab strip sat below the
screen, the Room queue tab asked them to pair, and reordering needed a
mouse. The owner's decision: **guests should be able to edit queues that
rooms are actively playing**, and use those rooms' playback controls,
until an admin bans them.

**This deliberately loosens the October security round's device tier**,
for the room queue and the transport controls only, by owner decision. A
*guest* is a request carrying no credential at all (no household token, no
sign-in) on a box past first-run setup. For a room that is playing (MPD
`play` or `pause` with a current song), a guest may read its queue, add,
remove and move entries, and pause, resume, skip and go back. No clear
and no stop route, never the song playing now, nothing on a room that
isn't playing, and nothing it does starts a room's player (a guest can
still empty a queue one song at a time; the limits below bound how fast). The core decides
"playing" at the moment of each request; a paired device or an admin gets
exactly the answers it got before, on every room.

### What changes

* **New setting `GUEST_QUEUE_EDITING`, on by default** (Settings →
  Configuration → Security: "Guests can change the music in a playing
  room"). Off restores the old behaviour exactly: a guest's queue or
  transport call is `401` at both hops. Applies at once.
* **Guest bans.** Settings → Devices → **Guests** lists the guests that
  changed the music this week (browser id, address, browser, last action,
  room), each with **ban** / **unban**; the Room queue tab gives an admin
  a ban button on any entry a guest added. A ban covers every room, the
  queue and transport alike, and matches the guest's browser id or its
  address. It never affects a paired device or an admin. Household policy,
  not a security boundary: a determined guest comes back as a new one.
* **Limits.** A guest's queue edits and transport presses share 30 a
  minute per address, its queue reads 120 (`429` beyond); an add takes at
  most 50 tracks and never takes a queue past 500 entries; a remove takes
  one song. A guest request must come from the dashboard (a custom header),
  so a page on another site can't press skip through a LAN browser. The
  per-address limits and address bans assume one address per guest
  (SECURITY_PRIVACY.md says when that fails). Recorded guests are kept 30
  days at most, 10 per address.
* **Dashboard on a phone.** Each Room queue row has **play next**, **up**
  and **down** buttons (44 px; drag still works with a mouse). Every
  now-playing card with something on it has a **queue** button that opens
  that room's queue. A track's details gain **add to *room*'s queue**
  (append, not replace). Opening the Room queue tab no longer pops the pair
  prompt; a guest on a room that isn't playing sees "isn't playing" and a
  **pair this phone** button. A guest never sees Clear, Stop or favorite,
  and is never met with the pairing prompt for something it can't do:
  starting a quiet room says it takes a paired phone (with a **pair**
  button), and a refusal (the room stopped meanwhile, a ban) is said in
  words. With no live updates (those take a household credential), a
  guest's Music page re-reads the rooms every 15 s.
  Home shows a guest the rooms that are playing (with pause / resume and a
  queue link) instead of "couldn't load rooms". The shell fits the screen
  a phone browser really shows, so the tab strip is visible.
* **API.** `GET/POST /api/music/queue/{room}…` (except `/clear`) and the
  transport row answer a guest per the rule; the read gains `guest`,
  `admin`, and (for an admin) `guest_device_id` / `guest_source` on a
  guest's entries. New admin routes: `GET /api/music/guests`,
  `GET`/`POST /api/music/guest-bans`, `DELETE /api/music/guest-bans/{id}`.
  The dashboard sends `X-Domovoi-Device-Id` (its self-asserted browser id)
  on every request; the web hop forwards it and the caller's user agent.
  [API_REFERENCE.md](API_REFERENCE.md) §3.5 / §3.5a,
  [SECURITY_PRIVACY.md](SECURITY_PRIVACY.md#guests-on-a-playing-room).

### Upgrading

1. **Update the server** as usual; the update unit applies **V023**
   (`guests_seen`, `guest_bans`, and two nullable columns on
   `room_queue_items`). Without it, a guest's actions fail closed (the ban
   check can't be read: `503`) while everything a paired device does keeps
   working.
2. Nothing to set: guests are allowed from the first start. To keep the old
   behaviour, set `GUEST_QUEUE_EDITING=false` (or switch it off in
   Settings) before you open the door.

## 2026-10-09 — One restart at a time

Pressing **Restart to apply changes** and then reloading the dashboard
used to bring the button back while the update was still running, ready
to start another one on top of it. The server now keeps that state, not
the page.

* `GET /api/config/version` (core: `/v1/admin/version`) carries
  `restart_in_progress`: true while `domovoi-update.service` runs, however
  it was started, and for the moment between a restart being accepted and
  systemd taking it. The core reads systemd's state of the unit without
  sudo; nothing to set up.
* While it is true, `POST …/version/restart` schedules nothing and answers
  `ok: false, in_progress: true`, and `POST …/version/pull` answers
  `pulled: false` without running git.
* Settings → Version and the Plugins page's restart card show a greyed
  **Updating…** (or **Restarting…**) with the underway note, follow the run
  to its end and report how it went, after a reload too.

No action needed beyond the usual update.

## 2026-10-09 — Satellites explain their own deaths: health telemetry, self-checks, retained logs

Two satellites died while idle for days and only a power cycle brought
them back, with nothing left to read. Now each one watches itself,
recovers what it can, and leaves a record the dashboard shows. One
Flyway step (V022); the satellite code has to be pushed to each room.

### Upgrading

1. **Update the server** as usual; the update unit applies **V022**
   (`satellite_health`, `satellite_outages`). Without it the core keeps
   the latest sample and the last outage in memory only and logs one
   warning per start saying so.
2. **Push the satellite code to every room** from the dashboard
   (Satellites → room → Overview → **Upgrade satellite**). A room on the
   old code keeps working exactly as before — it sends nothing new until
   the core's `ready` lists the new frames, and this core still accepts
   its old hello — but shows *no health sample yet* until it is upgraded.
3. **Existing units, optional:** the reboot helper and the hardware
   watchdog — `satellite/PROVISIONING.md` §8.3. Cards prepared from today
   on have both; the code push installs neither (both need root). On a
   card prepared before today (every portal unit so far) the service
   account has no root by design, so this means re-preparing the card or
   editing it in a Linux machine; §8.3 gives the commands. Without the
   helper the client logs that a reboot would be needed instead of
   rebooting.

### What changes

* **Health card** on each room's Overview tab: memory (with the 24 h
  peak), CPU, temperature with the throttle flags, uptime and
  reconnects, Wi-Fi and NetworkManager state, mic frames per second and
  the wake loop's heartbeat, whether the gateway and the core answer,
  file descriptors — one sample a minute, kept when the room goes
  offline, 24 h in the database. **Last outage** under it: when the
  previous life of the satellite's process ended, why (`self-check: …`,
  `shutdown: requested`, or unknown for a power cut / OOM / wedge), the
  self-check actions it took, and a table of the failed connects it saw
  while it was away (refused, timed out, DNS, refused session; gateway
  and core reachable or not). `docs/TROUBLESHOOTING.md` says how to read
  both.
* **Logs tab split** into *retained on the server* (the lines the
  satellite pushed — including the `[offline]` ones it spooled while it
  could not reach the core, which used to be lost with its RAM ring —
  1 MB per room on disk, surviving the Pi dying) and the live ring.
* **Self-checks on the satellite** (`[health]` in its config): a capture
  stream that delivers no frames is reopened, then the process exits so
  systemd restarts it; a dead mic thread, a stalled wake loop, memory
  over 300 MB while idle, or more than 512 open files exit the same way;
  five minutes without a server with the link down runs the Wi-Fi
  recovery (once per five minutes, one cooldown shared with the Wi-Fi
  watcher); fifteen minutes without a server AND a silent gateway (no
  TCP answer on 53/80/443 nor ping, or no default route) reboots the
  unit through the new helper. Never while the gateway or the core's own
  machine answers: a core that is down is the core's problem. Every
  check acts only after seeing its condition twice in a row, and a
  **restart budget** — 3 self-restarts a rolling hour, at most 1 of them
  a reboot, kept across restarts — means a check that fires wrongly can
  never loop a unit: past it the check only logs, and `last-health.json`
  says so.
* **A refused session no longer redials every second.** A core that
  closed the socket before `ready` (pairing refused, parked for approval)
  used to reset the reconnect backoff; it now backs off like a failed
  connect (1 s doubling to 60 s), which is what pinned a Zero 2 W at
  100 % CPU after a core restart (SAT-CRASH D1).
* **API:** `GET /v1/admin/satellite/{room}/health` and
  `GET /api/satellites/{room}/health` (device read); the logs routes add
  `live`, `retained` and `last_outage` beside their old fields and answer
  an offline room with what is retained instead of `404`; `ready.features`
  gains `health` and `log_push` (for a token-authenticated session only;
  the core ignores both, and `prev_health`, from any other); the `hello`
  may carry `prev_health`; `/v1/admin/snapshot` (Open) gains a
  `satellite_health` digest — when each room's sample and outage report
  arrived, never their content — which `satellites.health` on the state
  socket diffs; the `satellite_logs_dir`
  setting (`~/.domovoi/satellite-logs`). Retained logs and health samples
  are household data — `docs/SECURITY_PRIVACY.md`, *Data at rest*.

## 2026-10-08 — Android: phone Files tab, video feed, sheet saves that keep formatting

Same-day as Security round 3 and merged on top of it. New Android build;
one server-side change in the Documents API. No Flyway step.

### Upgrading

1. **Install the new Android build.** It carries the round-3 security
   changes plus this feature set; the phone re-pairs silently.
2. **Nothing to do on the server** beyond the round-3 update. `PUT
   /api/documents/sheet/<name>.xlsx` now edits the existing workbook cell
   by changed cell instead of rewriting it, so a save from the dashboard or
   the app keeps formatting, column widths, merges, other sheets and
   anything past the editor's window. A workbook with charts, pictures or
   pivot tables is refused with `409` and left untouched rather than
   silently losing them; an `.xlsx` that would unpack past the size bound
   is refused with `413` before it is opened.

### What changes

* **Video feed.** Tapping a video opens a vertical swipe feed of the list
  it was tapped in (swipe, tap to pause, double-tap an edge to skip, long
  press for queue, details, save, and share for phone-local videos only).
  Server streams go through the app's one HTTP client, so the household
  token, the identity proof, the redirect rule and the cleartext rule apply.
* **One connection pop-up.** The server pill opens a dialog with a
  "this phone" / "your Domovoi" switch and the server list. The server side
  is greyed with the reason when it cannot be used, including a new "core
  not answering" state. Trusting a server still goes through the trust
  dialog, and the server in use can be forgotten from the list.
* **Files tab on the phone.** The local shell gains a Files tab: the same
  browser, text editor and sheet editor as the server's Files, over the
  phone's own folders chosen through the system folder picker (per-folder
  grants) and its photo albums. It cannot reach the app's own private
  storage or other apps' data. "Send to home" uploads through the Files
  door with the device id, so the household's write blocks and the
  secret-name filter apply. New permission: `READ_MEDIA_IMAGES` (API 33+),
  asked for when the photos library is first opened.
* **.xlsx editing on the phone keeps formatting**: only changed cells are
  patched into the first worksheet, every other byte is copied through.
  Sheet files are read under a 64 MiB bound and unpacked under a 200 MiB
  bound; a malformed character reference is left as text.

## 2026-10-08 — Security round 3

The fixes from the October security review, in one update. Several
household reads now need a paired device, satellites pair strictly by
default, updates can be bound to signed commits, satellites check that the
server they reach is the one they were prepared for, and the Android app
sends its token only to a server that has proved who it is. No Flyway
step. In this order:

### Upgrading

1. **Expect the first update to take longer, and under "No internet" to
   be refused.** Pull the update and press **Restart to apply changes** as
   usual. It counts as a dependency change (`pyproject.toml` and the locks
   moved), so the update re-syncs the venv the way it always has, through
   pip's resolver, which brings `urllib3` 2.8.0. The `dev` extra is no
   longer installed on a server; pytest and friends already in the venv
   stay until you remove them. The same update moves the database image
   from `postgres:16` to a pinned `postgres:16.15-trixie` digest, so
   `domovoi-db` recreates the Postgres container on the same data volume
   (nothing is lost; a few seconds' pause), and it rebuilds the music
   image, whose base is now pinned too, so music stops for a moment. Under
   **No** the update is refused as a dependency and image change: switch
   Settings → Internet to **Sometimes**, update, then switch back.
2. **Expect an amber "unsigned" badge** beside the version in Settings →
   Configuration → Version, and one warning per pull in the core's log.
   That is how an install without signed updates looks now; nothing is
   refused until you set them up (step 10).
3. **Approve any satellite that never paired.** Strict satellite pairing
   is now the default in the code, not only in a freshly written `.env`. An
   install whose `domovoi/.env` has no `SATELLITE_PAIRING_STRICT` line
   becomes strict at this restart. Satellites the dashboard shows as
   paired are not affected. One that has a pairing token but never paired,
   or whose pairing is reset later, waits on the Satellites page under
   "waiting for approval": type the six-digit code it shows and says (a
   satellite set up before 2026-09-22 says four digits, and those still
   work). A satellite with no pairing token at all (very old satellite
   code) is refused until it runs current code. The live install already
   runs strict, so nothing changes there. To keep the old behaviour, set
   `SATELLITE_PAIRING_STRICT=false`; the core then warns at every boot, and
   a room it lets in without a token cannot drop in on, or announce into,
   another room.
4. **Upgrade every satellite** (Satellites → the satellite → Overview →
   Upgrade satellite), after the core is restarted. Satellites now ask the
   server to prove its identity for the exact address they dialed, and
   check the signed file lists they download, including sounds and wake
   models. The core keeps answering satellites on the old code, so the
   order does not break anything; while any room is still on it, the core
   logs one line per start saying so. **If a satellite reaches the core by
   a name, or through NAT, a port-forward or a VM (the Windows installer's
   WSL2 design), list that address in `TRUSTED_HOSTS` in `domovoi/.env`
   before upgrading that satellite**, or it will refuse to connect once it
   has the new code; the core logs each refusal with this advice. The
   Beelink's rooms dial it by IP and need nothing. The satellite's root
   helpers (`domovoi-apply-payload`, `domovoi-sync-time`) are installed
   when a card is prepared and are not replaced by a code upgrade: a unit
   gets the new ones only when its card is re-prepared and re-flashed.
5. **Put the household token in each video satellite's kiosk URL.** The
   kiosk page reads its room's row, which is now a household read. In the
   satellite's `config.toml`:
   `[display] kiosk_url = "http://<server>:6369/display.html?room=<room_id>&device_token=<household token>"`
   (Settings → Devices → Household token; percent-encode it if it holds a
   space or `&`). The page keeps the token in the kiosk browser and removes
   it from the address bar. Without it the kiosk shows what is playing,
   with no live updates and buttons that do nothing. Rotating the token
   means updating this line on every kiosk.
6. **Send the household token from any script or automation that reads
   the house.** These now answer `401` to a caller with no credential:
   the people roster and a person's row and sessions, every room's row and
   the pending-adoption list (`/api/satellites...`), the calendar, a room's
   music queue (`/v1/admin/music/queue/<room>`), the version read
   (`/v1/admin/version`, `/api/config/version`) and podcast directory
   search. Send `X-Device-Token: <token>` (the core mirrors it in
   `~/.domovoi/device-token.txt`). The dashboard and the Android app
   already send it. An unpaired browser's Home shows no rooms and no week.
7. **Upgrade the sibling plugins you have installed** (Plugins → upgrade,
   with the zip from each repository's `dist/`): Sleep Sounds **1.2.3**,
   the media-download plugin **1.2.2**, Kiwix **1.0.2**, RomM **1.0.2**,
   Jellyfin **1.0.3**. Their everyday actions (sleep play and stop, the
   media-download plugin's search and play, the Kiwix search box and
   Library tab, the status refreshes) then take the household token, so a
   paired phone or browser can use them without the admin password, and a
   caller with no credential gets `401`. The media-download plugin's zip
   also carries `urllib3` 2.8.0. Until a plugin is upgraded its routes keep
   their old tiers. The bundled radio plugin updates with the core.
8. **Install the new Android app**, then open it once at home. Its
   household token is moved into a store sealed by the Android Keystore on
   the first start, silently: the phone stays paired. On that first
   contact at home it records the server's identity, and from then on, on
   every network, the server must prove that identity before the phone
   sends it the token. Away from home, whatever answers at the saved
   address gets a token-less check and nothing else. If the core is ever
   reinstalled or its identity rotated, forget the server under Settings →
   Connection → Trusted servers and pair again. If the phone's Keystore
   key is gone (a reset that restored files but not keys), the app asks
   for the token once.
9. **Press Refresh caches once, while online**, in satellite media
   preparation. Wake-word models now download from pinned addresses and
   are checked by SHA-256; anything in the cache the pins don't vouch for
   is removed before a card is built.
10. **Recommended: set up signed updates.** Until
    `/etc/domovoi/allowed_signers` exists on the box, every pull and update
    only warns. Once it does, **Pull the latest** verifies the fetched
    commit's SSH signature before the checkout moves, and the update unit
    verifies HEAD again as root before it runs anything; a commit that
    doesn't verify is refused and nothing changes. To set it up
    ([LINUX_HOST.md, Signed updates](LINUX_HOST.md#signed-updates)): make
    an SSH signing key on the machine you commit from and sign every
    commit, merges included; put the allowed-signers file on the box,
    owned by root and writable by root alone; turn on GitHub's **Require
    signed commits** on `main`; then run
    `sudo bash <checkout>/scripts/linux/install-update-unit.sh --dry-run`,
    which says `signed updates enforced` or stops if every run would be
    refused. The commits in this release are not signed: pull a signed
    commit before the file goes in, or the next update is refused. Merges
    made by tools must be signed too, or every box refuses them.
11. **Optional: opt into the hash-pinned lock.** `requirements-linux-py314.lock`
    pins every package a Linux server runs, each with its SHA-256s. The
    update unit uses it only when `/etc/default/domovoi-update` sets
    `DOMOVOI_USE_LOCK=1`; without that, updates re-sync exactly as before
    and the step says the lock is there. Re-seed the lock from the box's
    own `pip freeze` first, so the first locked re-sync moves only what the
    floors require ([LINUX_HOST.md, The hash-pinned lock](LINUX_HOST.md#the-hash-pinned-lock));
    the installer's `--dry-run` reports which way a re-sync goes. Fresh
    installs by hand now use the three install commands in
    [LINUX_HOST.md, Install](LINUX_HOST.md#install).
12. **Optional: give Letta and SearXNG their own secrets.** A fresh
    install now writes per-install `LETTA_TOKEN` and `SEARXNG_SECRET`; an
    existing `domovoi/.env` keeps the old shared values until you add them
    (the one-liner is in [LINUX_HOST.md](LINUX_HOST.md), "Helper-container
    secrets"), then recreate the two containers and restart the core.
13. **Optional: remove rooms that were never real.** Before this release a
    queue read for any room name could create that room. Those stray rooms
    are not removed by the update: delete each from the Satellites page,
    or with `DELETE /v1/admin/satellites/<room>?purge=true` (admin).
14. **Optional: adopt the sandboxed systemd units** in
    `scripts/linux/units/`. Nothing is installed for you. They match the
    layout in [LINUX_HOST.md](LINUX_HOST.md) (`/opt/domovoi`, user
    `domovoi`); a box with another user or checkout path (a checkout in a
    home directory, say) must change `User=`, the paths and the
    `ReadWritePaths=`/`BindPaths=` lines first. Afterwards check that
    Settings → Version still offers Restart Domovoi.

**Leftover secrets:** a `domovoi/.env` that still has
`COLLABORA_JWT_SECRET` or `ONLYOFFICE_JWT_SECRET` can drop them; their
engines are retired (A8-18).

### What changes

* **Music routes never create a room.** Every route that names a room
  answers `404` for one the house has no satellite, pairing or music row
  for. A room appears when its satellite is accepted or adopted.
* **No live microphone before setup.** Before first-run admin setup, and
  again after `--reset-admin`, starting a drop-in answers `501` and the
  phone drop-in socket closes with `setup_required`, until an admin signs
  in. Nothing else loses its pre-setup grace.
* **Satellite approvals.** A request whose code is not six digits (or the
  four of an older satellite) is refused and nothing is parked. The first
  device to ask for a room name holds it for three minutes; after that a
  different device's request replaces it.
* **Add by URL** refuses a URL that points into the house or at this box,
  admin or not (`400`), and answers `409` under "No internet". A media
  server on your own network goes in `OUTBOUND_ALLOW_HOSTS`.
* **Server-side fetches connect to the address the safety check
  approved**, not to a second lookup of the same name. Under "No
  internet", a local-looking name that resolves to an internet address is
  now refused: "No" means the address, not the spelling. Running the core
  behind an HTTP proxy is not supported.
* **The radio relay serves only audio**, and a stream opened directly in a
  tab downloads instead of rendering. Song recognition no longer samples
  playlist-only (HLS) stations. Directory stations that point into the
  house are skipped unless their host is in `OUTBOUND_ALLOW_HOSTS`. The
  radio plugin's own lock is gone (it runs in the core's environment).
* **Plugin installer:** a zip whose source files exceed 2 MiB each or
  32 MiB together is refused before the trust screen; staging no longer
  freezes the core; uninstalling a `domovoi plugin dev` registration leaves
  the developer's files alone.
* **Dashboard files:** Documents "Open raw" and Images raw open in the tab
  only for pictures, audio, video, PDF and plain text; everything else
  (HTML, SVG, XML, Markdown, JSON, CSV ...) downloads. Secret-shaped files
  in `~/Documents` (`.env`, keys, setup codes) are no longer listed or
  served. A Files device block also stops that device's music upload, and
  a room-queue block stops a blocked device replacing the queue. Music
  uploads with names Windows can't store are skipped with a reason.
  Podcast `keep_n` is limited to 1–50. Library reads show a track's path
  relative to the music folder.
* **Piper voices** must be named like the catalogue's (`en_US-lessac-medium`)
  and are checked against pinned or published digests; a download that
  doesn't match is not kept.
* **Under "No", the core stops the search helper at start**, also when the
  answer was set by hand in `.env`.
* **The update unit's result file** (`last-result.json`) is now readable
  by the service user's group only, and a rollback keeps only the newest
  replaced database (`DOMOVOI_UPDATE_KEEP_FAILED_DBS`, default 1). The
  checkout can be pinned to its upstream (`DOMOVOI_UPSTREAM_URL`,
  `DOMOVOI_UPSTREAM_BRANCH`). `refused` now also means "HEAD did not
  verify" or "not the pinned upstream". The version read gains a
  `signature` object.
* **New files on the core:** `~/.domovoi/manifest-serials.json` beside the
  server identity (include it in backups; losing it is safe). Rotating the
  identity is `python -m domovoi.server_identity --rotate-identity`, which
  explains the cost first; every prepared card must then be re-prepared.
* **The `docker` group is root-equivalent**, and the docs now say so where
  they grant it.
* **domo-mass-flash:** setup network names carry six characters, the card
  no longer holds the console password in plain text, keys and passwords
  print only with `--show-secrets`, the labels file is private and its
  first line says it holds credentials, and `sanitize` removes a set-up
  master's approval record and receipts.
* **Android:** the token goes only to the server it was issued by; the
  media session admits only this app and the system; Settings → Connection
  applies the same address rule as the picker and lists trusted servers
  with a forget button; save-to-device downloads obey the plain-http rule.
* **Not fixed in this release:** one host on the network can fill the
  core's connection limit (128) and make it refuse everyone until it lets
  go; a per-source limit in the host firewall on ports 6369 and 6370 is
  the mitigation. Several upload handlers still hold a whole upload in
  memory, and a note's preview loads images from any address its author
  chose. All three are described in
  [SECURITY_PRIVACY.md](SECURITY_PRIVACY.md).
### Added by the review pass (same update)

The security review of these fixes asked for a few more changes before the
merge. They ship in the same update; nothing above changes.

* **More reads need a paired device:** a room's play history
  (`/api/satellites/{room}/recently-played`), a room's satellite config read
  (both hops) and the speech latency summary (`/api/stats/latency`,
  `/v1/stats/latency`). `GET /api/music/now-playing` stays open, but the name
  of the device that queued the song is `null` for a caller with no household
  credential. Scripts that polled these without a credential now get `401`.
* **Documents and Files withhold more secret-shaped names** (SSH keys under
  their default names, the `.ssh`, `.gnupg`, `.aws` and `.kube` folders, every
  `.env.*`, `.netrc`, `.pgpass`, `*.kdbx`, `*.gpg`, `*.ovpn` and a few more),
  and anything inside a withheld folder. Such files are not deleted; they are
  absent from both listings and answer `404`.
* **Kiosk:** `display.html` replaces a stored household token with a different
  `?device_token=` only after the server has accepted the new one. A kiosk with
  no token shows what was playing when the page loaded and then does not
  update; put the token in `[display] kiosk_url` as described in step 4.
* **Satellite approval before first-run setup** answers `501` at both hops.
  Finish setup and sign in, then approve the satellites waiting in the card.
* **Plugin installs run one at a time.** A second click while an install is
  still running answers `409`. **Sleep Sounds 1.2.4** is the version to
  install now (its overview and `/v1/plugins/sleep/state` need a paired
  device, since they say who is asleep where).
* **Radio relay** refuses a station whose content type is not plain ASCII and
  every playlist spelling; the room's own player still plays such stations.
* **Satellite identity:** sounds-channel serials are kept per voice (a
  satellite on older code that switches voice and back may refuse the earlier
  voice's list until its next code sync; it keeps playing cached clips), and
  the identity proof is signed only for names listed exactly in
  `TRUSTED_HOSTS`, never for a wildcard entry.
* **The shipped core unit** under `scripts/linux/units/` no longer sets the
  sandbox options that make systemd imply `NoNewPrivileges` for a non-root
  service, which would have broken the Restart button and the update unit.
  If you installed that unit from an earlier build of this branch, install it
  again, `sudo systemctl daemon-reload`, restart the core and check that
  Settings → Version still offers **Restart Domovoi**. The web and database
  units keep the full sandbox.
* **Compose now requires per-install `LETTA_TOKEN` and `SEARXNG_SECRET`.**
  The update unit, `dev.sh` and `dev.ps1` run
  `python -m domovoi.env_bootstrap --repair` first, which appends generated
  values for the two keys and changes nothing else. **If you update by hand**
  (`git pull`, then restart the units yourself), run it once after the pull
  and before the restart:
  `sudo -u domovoi /opt/domovoi/.venv/bin/python -m domovoi.env_bootstrap --repair`
  (adjust the user and path to your layout); without it `domovoi-db` refuses
  to start. Chat-mode users: recreate the Letta container once
  (`docker compose --profile chat up -d letta`) so it learns the new password;
  the Version card shows a warning until then.
* **Opt-in lock:** with `DOMOVOI_USE_LOCK=1` and a lock the update cannot
  use, the step is a `warn` and Settings → Version shows
  **lock not applied: <reason>**. A package that fails its hash check still
  rolls the update back.
* **Wake-word models on a prepared card** are verified against pinned
  hashes on the server and again on the satellite; a card with a model
  missing is refused at build time instead of fetching it unverified later.
* **Android (new build):** the phone re-proves the server identity on any
  network change, including ones a VPN hides, at most every ten minutes and
  after every return from the background; redirects never carry the token
  to another host; only video saves carry a credential, and only right after
  a fresh proof; the key shown in the trust dialog is the one pinned; a core
  that is down reads as "core not answering", never as an impostor; and the
  active server can be forgotten from Settings (the app returns to the
  picker) when its key legitimately changes.

## 2026-10-06 — Lyrics: see the words, and find a song by them

### Upgrading

1. **Pull the update and restart** as usual. No new Python packages.
   **Flyway V021** adds the lyrics tables (`track_lyrics`,
   `track_lyric_lines` and the view `track_lyrics_shown`); the update's
   backup and rollback cover it. The **Android app** has a new build
   (lyrics in its players): install it to see them on the phone.
2. **Lyrics you already have are read on their own.** Within a few minutes
   of the restart Domovoi starts reading a `.lrc` file next to a song (same
   name as the song, any case) and the lyrics inside your song files (MP3,
   FLAC, Ogg, M4A, WMA tags). Nothing leaves the house for these. The first
   pass over a big library takes a while (two minutes of work every five
   minutes); after that only files that changed are read again. The Music
   page's **Jobs** tab shows how far it got.
3. **LRCLIB follows your internet answer — on a box answered "Yes,
   always" (the Beelink) or "Sometimes" it starts at once.** For songs with
   no timed lyrics of their own it asks lrclib.net, sending each such
   song's **title, artist, album and length** (nothing else), about one
   request a second, only while the server is online. The first pass for
   about 5,000 songs takes several hours — about a night — and longer
   whenever LRCLIB asks it to slow down; songs it didn't have are asked
   about again after four weeks or more. Under **No** it is off, and the
   Jobs tab says this Domovoi stays off the internet; with the question
   unanswered it is off too. To keep it off whatever the answer: Settings
   → Configuration → Library → **Synced lyrics from LRCLIB** (or
   `LYRICS_LRCLIB_ENABLED=false`); switching it off stops it before its next
   request.
4. **Domovoi may write `.lrc` files into your music folders.** With
   **Save lyrics as .lrc files** on (it is, whenever LRCLIB is on), timed
   lyrics from LRCLIB are also saved as a `.lrc` next to a song that has
   none, so other players can show them too. Such a file says
   `[re:Domovoi]` at the top. Only a song with no `.lrc` at all gets one: a
   `.lrc` you made — named like the song, or "Artist - Title.lrc" — always
   wins, is what the players show, and is never written over, changed or
   deleted; Domovoi updates only the files it wrote, and one you edit or
   delete stays yours (it is never written again). Plain lyrics without
   timing stay in the database only. The core needs write permission in the
   music folders for this (on the Beelink it runs as their owner); a folder
   it can't write shows on the Jobs tab as songs whose `.lrc` "couldn't be
   saved", with the reason. Switch it off in the same place if you'd rather
   Domovoi never wrote there.

### What changes

* **The players show the lyrics of what's playing**, line by line with the
  current line highlighted when the lyrics have timing, as plain text
  otherwise: the Music page's **Player** tab, the phone's player sheet
  (closed by default), the desktop player bar's lyrics button, and a
  room's card (its current line). It follows a room too, from what the
  room's speaker reports; if a room's speaker runs behind, nudge the
  timing (**−¼ s / +¼ s**, remembered per room). In your own browser or
  phone, tapping a line jumps there. The Android app's Player tab, player
  sheet and room cards do the same.
* **Ask for a song by its words**: "play the song that goes …", "put on
  the one with the words …", "play the song by <artist> that goes …", and
  "what's the song that goes …" (Domovoi names it and offers to play it).
  When it isn't sure it asks "Did you mean …?" the way it does for names;
  a song you don't have still goes to your streaming plugin, if you have
  one, as before. "What song goes well with a rainy day" and the like are
  not taken for words of a song. And when "play <something>" finds
  nothing by that name, the words are tried as a lyric last — that plays
  only on an exact line of six words or more, and otherwise at most asks.
  Domovoi never says or shows the words back. Settings → Configuration →
  Library → **Find songs by their words** switches all of this off.
* **Lyrics are the household's.** They are served on the household tier
  only (a paired phone or browser, an admin), like the rest of the
  household's own data — never on the kiosk display or another open page,
  never in the logs; the live updates and the server status carry counts
  only.

## 2026-10-03 — Tell Domovoi whether it has the internet

### Upgrading

1. **Pull the update and restart** as usual. No new Python packages, no
   music-image rebuild. **Flyway V020** adds `library_tracks.enrich_outcome`
   (what song recognition concluded for each track) and marks every track
   that already has a MusicBrainz id as matched; the update's backup and
   rollback cover it.
2. **Until someone answers, the internet settings don't change.** An
   existing install (the Beelink included) has no `INTERNET_ACCESS` yet.
   Unanswered, every default that follows the answer keeps its old value,
   the connectivity check dials as before, and nothing is refused. An
   admin's Home page shows one row, **"tell Domovoi whether this box has
   internet"**, until the question is answered; it opens **Settings →
   Internet**. What does change on every answer, unanswered included, is
   the set of fixes under [What changes](#what-changes): the one new piece
   of outbound traffic among them is that **the server now downloads each
   podcast show's artwork** (once per show, the first time the Podcasts
   page lists it), so phones and browsers stop fetching it from the
   publisher.
3. **Answering is one click** in Settings → Internet (admin sign-in). What
   each answer does:
   * **Yes, always:** the search helper (SearXNG, behind web answers)
     starts at once; artist names from MusicBrainz start at once; automatic
     podcast downloads start after the next restart; song recognition runs
     if there is an AcoustID key or the Shazam add-on.
   * **Sometimes:** the same, except podcast downloads stay off.
   * **No, keep everything in the house:** the server stops reaching the
     internet at once: the connectivity check stops dialing, every fetch,
     search, download and update is refused with "internet access is turned
     off for this box (Settings → Internet)", the search helper stops, a
     room playing an internet station stops and internet stations leave
     every room's queue, and transfers already running (a station in a
     browser, a model download, a podcast download) stop. After the next
     restart the news worker is off and `HF_HUB_OFFLINE=1` is set. Online
     controls are greyed with "needs internet", not hidden. Machines on
     your network (satellites, a NAS, Ollama) are still reached.

   Saving needs no restart for the answer itself; the page lists what
   follows after a restart ("restart required"). Switch back any time:
   nothing is marked broken by a refusal.
   * **Settings you set by hand stay put.** Any key already in your
     `domovoi/.env` or in the service environment wins over the answer.
     The Beelink's `.env` was copied from an older `.env.example`, so it
     likely pins `SEED_VOICE_CATALOG=true` and `LIBRARY_ENRICHER_ENABLED=true`:
     Settings → Internet shows each such key as **"set in domovoi/.env"**,
     with **"follow the answer again"**, which comments the line out of
     `.env` (never deletes it; the comment carries the date).
   * An answer in the server's environment (`INTERNET_ACCESS=` in a unit
     file) is shown read-only: put it in both units, and in
     `/etc/default/domovoi-update` (docs/LINUX_HOST.md). A fresh checkout
     can answer at bootstrap:
     `python -m domovoi.env_bootstrap --internet always|sometimes|never`
     (an existing `.env` is never touched).
4. **The search helper (SearXNG) now follows the answer.** Saving **Yes,
   always** or **Sometimes** starts the `searxng` container in the
   background (the first start downloads its image, now pinned by digest:
   `searxng/searxng:2026.5.6-a9909c497`, about 375 MB); **No** stops it; an
   unanswered box leaves it as it is. Saves are applied one after another,
   so switching Yes then No during that first download still ends with it
   stopped. Settings → Internet shows whether it is starting, running or
   couldn't start, with **start it again**. With the Linux update unit,
   every healthy update and restart also brings it in step with the
   answer, after the update is recorded as applied: the start runs in a
   unit of its own (`domovoi-searxng-start`), so a slow first download
   never holds the update open or turns it into a failure. `dev.sh` /
   `dev.ps1` start it for Yes and Sometimes. `DOMOVOI_MANAGE_SEARXNG=0`
   (in the core's environment, or in `/etc/default/domovoi-update`) leaves
   the container alone. Nothing touches it at core boot.
5. **Song recognition gets one honest second pass.** On the Beelink all
   5,232 tracks were stamped done without a MusicBrainz id — most likely
   because no working AcoustID key or Shazam add-on was ever set up (a
   personal AcoustID *user* key is refused for lookups, so it would have
   the same effect). Those tracks stay exactly as they are until a lookup
   actually answers: with an AcoustID **application** key
   (https://acoustid.org/new-application) or the Shazam add-on, the next
   song-recognition run gives them one real try. A refused key now counts
   as no key: with the Shazam add-on Shazam decides; without it the run
   stops at once, marks and requeues nothing, and the log names the key it
   needs. What the retry does to those older tracks: it adds MusicBrainz
   ids and fills tags that are empty; it doesn't rewrite a title or artist
   they already have (so a hand correction is never overwritten, and a
   name guessed from a file name stays until you edit it). A track an
   older version matched through Shazam is looked up once more too (its
   tags are kept). No SQL needed. Before installing or keeping the Shazam
   add-on on the Beelink (CPython 3.14), note that a source-built
   `shazamio` can crash at import: Domovoi now tries the import in a
   throwaway process first and skips a broken one with a log line instead
   of going down; `python -c "import shazamio"` in the venv shows which you
   have.
6. **Voices: wrong-voice clips heal by themselves.** A Microsoft voice's
   clip that an earlier version rendered with a stand-in voice (it still
   carried the Microsoft tag) is now recognised — it isn't at the 24 kHz
   Microsoft renders at — and rendered again once, the first time
   Microsoft can be reached. For a Piper voice's clips that came out in the
   robot voice, delete `~/.domovoi/sounds/voices/<voice name>` (lower case,
   e.g. `voices/ryan`) and restart the core.
7. **Whisper no longer asks huggingface.co on every start.** A model already
   downloaded loads from the local cache, so the version you have keeps
   loading — including one downloaded at a pinned revision (a cache with no
   `refs/main`, as the Windows installer will make). A missing model
   downloads once, as before, except when the answer is No: then the load
   falls back to a model that is on disk, and the Models page greys sizes
   that aren't downloaded. The `HF_HUB_OFFLINE` drop-in the internet docs
   suggested for a box without internet is no longer needed: answering No
   sets it for the core. An existing drop-in does no harm.
8. **The radio plugin is 1.3.0 and needs SDK 1.4** (it ships with the core,
   so nothing to do). Its settings still live in
   `~/.domovoi/plugins/radio.env`. **The core's own `RADIO_*` settings are
   gone:** nothing read them, and the three dashboard rows they drove
   ("Radio sampler worker", "Default sample interval", "Re-download
   cooldown") did nothing. `RADIO_*` lines left in `domovoi/.env` are
   ignored.
9. Podcast artwork is stored under `~/.domovoi/podcast_artwork`
   (`PODCAST_ARTWORK_DIR`).
10. **Updating a box answered No** (Linux update unit): an update that would
    download — new Python dependencies, or a new music player image — is
    refused before anything is touched (status `aborted`, with the reason).
    Switch to Sometimes, pull and restart, switch back to No and restart
    once more; docs/INTERNET.md → "Updating a box answered No" lists what
    the temporary Sometimes turns on.

### What changes

* **One question: "Will this Domovoi have internet?"** It is asked by
  first-run setup in the dashboard (after the admin password, with "Decide
  later"), by the Windows installer, and lives in **Settings → Internet**,
  its own tab. The answer only sets **defaults**:

  | Setting | Yes, always | Sometimes | No |
  |---|---|---|---|
  | Daily news briefing (`NEWS_ENABLED`) | on | on | off |
  | Find artists by the names people say (`MUSIC_ALIAS_FETCH_ENABLED`) | on | on | off |
  | Automatic podcast downloads (`PODCAST_FEED_POLLER_ENABLED`) | on | off | off |
  | Song recognition (`LIBRARY_ENRICHER_ENABLED`) | on with an AcoustID key or Shazam | same | off |
  | Extra voices at startup (`SEED_VOICE_CATALOG`) | off | off | off |

  Topic news (`NEWS_AUTO_FETCH`) stays a personal opt-in on every answer,
  and Microsoft voices stay your own choice: neither follows the answer.
* **"No" really keeps everything in the house.** The connectivity check no
  longer dials 1.1.1.1 at all (it reports "turned off"); every fetch that
  would leave your network is refused before a name is even looked up —
  in the server, the dashboard's server side, and plugins that use the
  SDK's HTTP client, its playback call or the shared URL check;
  `HF_HUB_OFFLINE=1` is set for the server. Machines on your network
  (satellites, the router, a NAS, Ollama) are still reached. Refusals read
  "internet access is turned off for this box (Settings → Internet)".
* **Under No, nothing of these goes out:** version check and pull (no git
  runs), plugin installs from GitHub (a zip whose Python packages are
  already installed still installs; pip runs with `--no-index`), the
  satellite media **Refresh caches** (Prepare still works from the cache),
  Ollama model installs (a registry on the house network still works, and
  the Models page lets you type one), building the music container image
  when it's missing, news feed add / re-check / **poll now** (the feed is
  never marked invalid for it), podcast search, subscribe-by-name and
  **poll now** (subscribing by RSS URL still works), registering or
  sampling a Microsoft voice, the fast-lane model download, wake-word
  training (the word is marked failed, "training needs the internet the
  first time it runs"), and the radio plugin's search, simulcast lookup,
  FCC import, internet-station play and stream. The API answers `409` with
  `X-Domovoi-Refusal: internet-off` (plugin installs keep their `422` with
  code `internet_off`). FM over an RTL-SDR keeps working, and the radio
  sampler samples only house-network streams, against your library.
* **The rooms' music players stay off the internet too.** MPD fetches a
  queued stream by itself and resumes its queue after a container restart
  (a reboot), out of sight of every check in the server. Under No no
  internet stream is handed to it (`sdk.playback.play_url`, the call the
  radio plugin and other plugins use, answers "I'm set to stay off the
  internet, so I can't play …"), and when the answer becomes No — and at
  every core start under No — a room playing one is stopped and internet
  entries are taken out of every queue. Your own music stays queued.
* **Switching to No stops transfers already running:** the radio plugin's
  browser stream, a model download (marked "cancelled: internet access was
  turned off") and a podcast episode download (back to waiting).
* **Satellites:** under No, a plugin's satellite system packages are
  installed from the satellite's local package caches only; whatever
  would need a download waits until the answer allows it.
* **Settings → Internet** also lists the enabled plugins that may reach the
  internet on their own (their manifest asks for the network; the bundled
  radio plugin follows the answer and isn't listed), and, under No, warns
  when the language model server (`OLLAMA_URL`) is outside the house or an
  Ollama cloud model is configured — both would still send your questions
  out.
* **Controls that need the internet are greyed, not hidden**, under "No",
  with "needs internet · Settings → Internet": the online settings on the
  Configuration tab (and the Microsoft choice of TTS engine), "Check for
  updates" and "Pull the latest" (restarting still works), registering,
  sampling and choosing a Microsoft voice, training a wake word, Whisper
  sizes that aren't downloaded, and the online controls on the Podcasts,
  News, Radio, Models, Plugins and Satellites pages.
* **Microsoft voices are never a silent fallback.** A Piper voice that
  failed used to make Domovoi speak through Microsoft's Edge voice, which
  sent the reply text to Microsoft. Edge now speaks only when it is the
  chosen engine (`TTS_ENGINE=edge`, or a room's voice is an Edge voice) and
  the answer isn't No. Otherwise it is Piper, then the system voice
  (espeak-ng on Linux, SAPI on Windows). On Linux, install `espeak-ng` so a
  broken Piper voice still has a voice under it.
* **Greetings stay in the right voice.** Each clip records the voice that
  actually rendered it, and is redone once the real voice works. While
  Microsoft voices can't be reached, their missing clips use the default
  Piper voice and nothing waits on Microsoft. Fewer clips go to Microsoft
  at startup: only those of Microsoft voices you actually use.
* **No Microsoft voice is added unasked.** `TTS_EDGE_VOICE` joins the voice
  list only when the extra-voices catalog is on or `TTS_ENGINE=edge`. Under
  No, no Microsoft voice is added at all. Voices already in the list stay.
* **"I checked online but couldn't find…" is only said after a search ran.**
  With the search helper stopped, web answers and "double-check that" now
  say "I can't search the web right now — my search helper isn't running"
  (and the core logs once how to start it); a SearXNG error says "I couldn't
  reach my search helper just now. Try again in a moment."; when SearXNG
  answers but every search engine behind it failed (a CAPTCHA, a timeout),
  "My search engines didn't answer just now. Try again in a moment."; a box
  answered **No** says "I'm set to stay off the internet, so I can't check
  that." The "want me to do that automatically?" offer is only made after
  a search really ran. The router's offline answer to a weather/news-type
  question, the news handler's offline lead-in, "play 97.5 FM" for a
  station that isn't loaded, and the cloud-voice refusal use the
  turned-off wording under **No** too; unanswered and plain-offline
  wording is unchanged.
* **Song recognition marks a track done only when AcoustID or Shazam
  actually answered**; a network error, a refused key or no provider leaves
  it waiting. Without a key or the add-on the startup run does nothing.
  "Enrich my library" and the Music page's button (web and phone) say why
  they can't start (internet off or down, no key, switched off, already
  running). A tag edit in the dashboard counts as a hand edit.
* **Podcasts:** "subscribe to …" promises downloads only when automatic
  downloads are on, and says when the podcast directory couldn't be
  reached instead of "I couldn't find a podcast called …"; a download cut
  off by the internet waits and retries instead of failing; one show's
  dead or slow host no longer holds up every other show's downloads (the
  round stops early only when the internet itself is gone); the poller
  skips its rounds offline.
* **Podcast artwork now comes from Domovoi.** The server downloads each
  show's artwork itself (on subscribe and at each poll; JPEG/PNG/WebP/GIF,
  at most 5 MB), and the dashboard and the Android app load it only from
  Domovoi, so phones and browsers no longer contact podcast publishers.
  Existing subscriptions get theirs the first time the Podcasts page lists
  them.
* **The video satellite's kiosk browser** starts with Chromium's background
  traffic off (`--disable-background-networking`,
  `--disable-component-update`, `--no-pings`,
  `--disable-domain-reliability`), on every answer. Video satellites pick
  it up with their next code update, at the next kiosk start.
* `.env.example` no longer pins `SEED_VOICE_CATALOG` or
  `LIBRARY_ENRICHER_ENABLED` (a fresh box that leaves the question
  unanswered gets the same values as before), documents `INTERNET_ACCESS`,
  and now asks for an AcoustID **application** key
  (https://acoustid.org/new-application) — the personal "user API key" is
  rejected by the lookup.
* **API:** `GET /v1/connectivity` adds `policy` and `reason` (`connected`,
  `offline`, `turned_off`); a turned-off transition is logged as `offline`
  with target `turned_off`. `GET /v1/admin/config` rows add
  `choice_labels`, `needs_internet`, `needs_internet_choices`,
  `internet_profile`, `follows_internet` and `set_in_environment`;
  `POST /v1/admin/config` accepts `follow_internet` and answers `followed`.
  New: `GET /v1/admin/internet` (and `GET /api/config/internet`), with
  `search_helper`, `network_plugins` and `warnings`;
  `POST /v1/admin/internet/search-helper` (and
  `POST /api/config/internet/search-helper`) runs the helper's start/stop
  again; `GET /api/config` carries `internet_access`.
  `POST /v1/admin/library/enrich` answers `409` under No and otherwise
  `{queued: false, reason: disabled | offline | no_provider | running}`
  when it can't start. New: `GET /api/podcasts/subscriptions/{id}/artwork`
  and `GET /api/podcasts/discover/artwork/{key}`; `artwork` in the podcast
  answers is now a server path or null. `GET /api/models/catalog` Whisper
  rows carry `cached`. `GET /v1/satellite-plugins/manifest` marks each
  plugin `offline` under No. The plugin SDK is **1.4.0**: `sdk.egress`,
  `connectivity.policy` / `.reason` / `.internet_allowed`; `sdk.http`
  clients refuse non-local requests under "No" with
  `egress.InternetTurnedOffConnectError` (also an `httpx.ConnectError`),
  and `sdk.playback.play_url` refuses an internet stream
  (`data.status == "internet_off"`).
* **Docs:** `docs/INTERNET.md` now explains the three answers and what each
  switches; the FAQ, troubleshooting, security, API, plugin-development,
  Linux, runbook and README pages follow it.

## 2026-10-03 — "Play" finds a name by how it sounds, asks when it isn't sure, and learns other names

### Upgrading

1. **Pull the update** (Settings → Configuration → Version → Check for
   updates → Pull the latest) and **press "Restart to apply changes"**.
2. **It installs three new Python packages**: `rapidfuzz` (MIT), `anyascii`
   (ISC) and `Metaphone` (BSD). Both the core and the dashboard load them at
   start. The update re-syncs the venv by itself because `pyproject.toml` and
   `requirements.lock` changed, and rolls back if the core does not come back
   healthy. Nothing to do by hand on the Beelink. On a box that runs Domovoi
   from a checkout by hand (a development machine), run
   `pip install -e ".[dev,real-clients,voice-profile]"` once for the
   interpreter that runs it, or the core and the dashboard stop at import.
3. **Flyway V019** adds two empty tables, `library_aliases` (the "also
   called" names) and `library_alias_lookups` (the MusicBrainz lookup's
   progress). No existing data changes. The update's database backup and
   rollback cover it as usual.
4. **Optional:** switch on the MusicBrainz lookup ([below](#the-musicbrainz-lookup-is-off-until-you-switch-it-on)).

### What changes for the people in the house

* **"Play suicide boys" plays $uicideboy$.** A spoken request is matched
  against the library by how names SOUND, before the old text search runs.
  Stylized spellings are folded (`$` reads s, `P!nk` reads Pink, `GENER8ION`
  reads generation, "3 Doors Down" and "Three Doors Down" are one name),
  then spelling and sound are compared (rapidfuzz plus Double Metaphone).
  When nothing in the library is close, the old search runs exactly as
  before, so a streaming provider still gets what you don't own.
* **"Play <artist>" plays all of that artist's songs, shuffled**, up to 500.
  "Next" and "previous" stay with the artist. **The queue ends after its
  last song**: it does not loop and is not reshuffled. An album plays in
  file order, and a song plays on its own. Each play is now recorded with
  the library song it played.
* **"Did you mean …?"** When a request is close to a name but not close
  enough to play it, Domovoi asks: "Did you mean Glass Harbor, or the album
  Moonlit Static?" You can answer "yes" (or "uh, yes", "mm-hmm", "either
  one"), "the second one", "no" (then the same request is not asked about
  again for five minutes, and the old search answers it), "no, play …" or
  just say the name. A reply about something else ("what time is it",
  "good night") drops the question and is answered as a turn of its own,
  and if nobody answers, the music that was playing comes back. The
  dashboard's play box never asks. Settings → Configuration → Library →
  "Ask 'did you mean…?'" switches it off: the middle cases then go to the
  old search.
* **"Also called": names your household gives to music.** A song, an
  artist or an album can have **any number of names** (one name → one
  thing; a band can be called "gramps", "the kindlers" and "hearth band" at
  once). Each name means ONE thing in the house: giving a name that is
  already taken asks "replace it?". Add them in the dashboard (Music → a
  song → "also called" for the song, each of its artists and its album) or
  by voice: "when I say gramps, I mean Hearth Ensemble", "what else is
  Hearth Ensemble called", "forget that name". Any paired device or room
  can add a name. Only an admin can remove or replace a name someone else
  added: a device may remove the names it added, a voice the names that
  speaker (or, for an unrecognized speaker, that room) added, and anyone
  may remove a MusicBrainz name. A name may take over another library name
  ("will now play X instead of Y"). A play through such a name then says the real target
  ("Playing Quillfeather Duo"), so the takeover is heard. The dashboard
  shows which device added a name only to paired devices and admins.
* Questions about the world that sound like the names list ("what else is
  the moon called") are answered as questions again. "When I say …, I mean
  …" about anything that is not in the library is left to the assistant.
* The old search's file-name step no longer matches inside a bracketed
  video id in a file name ("kygo" used to find a song whose file name ends
  "[FQKdHGgKygo]"). Playing a library song that the music player doesn't
  know yet now leaves what was playing alone, instead of clearing the room's
  queue.

### The MusicBrainz lookup is off until you switch it on

Settings → Configuration → Library → **"Look up other names on
MusicBrainz"** (`music_alias_fetch_enabled`). It is **off by default**, and
it applies without a restart. When it is on:

* It sends **artist names from your library** to musicbrainz.org: your
  tagged artists, and the "Artist" part of an untagged file named "Artist -
  Title". A home recording named "Grandma Edith - Happy Birthday" would send
  "Grandma Edith". It makes one request a second, through the same paced
  client as every other MusicBrainz call, and only while the server is
  online. The first run takes **about an hour and a half for ~2,000
  artists**. After that it only asks about artists added later.
* It keeps only spoken stage names that MusicBrainz lists ("Dead Mouse" for
  deadmau5, "Tec 9" for Tech N9ne), and only for an artist whose MusicBrainz
  name matches your library's spelling. Legal names, and a person's names
  that share a word with a legal name, are filtered out and never stored.
  Non-English and non-Latin names are dropped too. For a band, its other
  names are kept, and these can include members' or family names ("The
  Farriss Brothers" for INXS). A fetched name never takes a name your
  library or your household already uses.
* A fetched name shows muted in the song's "also called" list, and anyone
  can remove it. It is never fetched again.
* A MusicBrainz outage or refusal is retried later with a backoff. It is
  never recorded as "no such artist".
* Its status (no names) is on the Music → Stats card and in the core
  snapshot (`music_alias_fetch`). Turning it off stops it before its next
  request.

### Measured

On the frozen held-out set of 1,011 spoken requests, using the library as
of 2026-10-02 and the resolver alone:

* Stylized names: **60.8 %** played right without asking, **83.2 %** with a
  "did you mean", and 0.3 % played wrong.
* Ordinary names: **67.4 %** played right without asking (73.4 % of the
  requests that reach music), 86.7 % with a "did you mean".
* Requests for music that is **not in the library** play something else
  1.5 % of the time. With the old search behind it: 3.1 % on a spoken turn,
  and 3.8 % from the dashboard's play box, which never asks.
* About 8 % of requests never reach music because Whisper mishears "play"
  ("Place …", "Plate …", "PlayTech 9"). That fix is planned, not in this
  release.
* Lookups take 10 ms typically and 25 ms at the 95th percentile on a
  library of 5,232 songs (a fast desktop; expect a little more on the
  Beelink). Building the index at start takes under a second.

### Chosen for you, and not done yet

These are defaults set without asking you. Say if you want them otherwise:

* Replies say a name the way it is spoken ("Playing Suicide Boys,
  shuffled."), or the way the household's own name for it is spoken.
* Nothing is learned automatically from what you play, and only one Whisper
  hearing is used. There is no popularity ranking.
* No candidate narrowing yet. Lookup time grows with the library: about
  100 ms at the 95th percentile at 20,000 songs and 250 ms at 50,000. A
  narrowing step is planned before libraries get that big.
* "Find X in my library", "add this to my playlist" and download
  de-duplication still use the old text search. The Android app has no
  "also called" list yet.

## 2026-10-01 — Upgrading to this release, in order

Everything since the 2026-09-30 release comes in this one update: the core
stops when it is asked to, casting from the app and the dashboard works
like a remote for the room, music stays out of the microphone, the app's
player no longer freezes on a long queue, and Settings → Advanced appears
after a sign-in. There is nothing to migrate: no Flyway step and no new
dependency. The entries below say what each part does. In this order:

1. **Pick a quiet moment**: no timer or reminder due in the next five
   minutes, and nothing playing that you mind stopping for a minute.
2. **Sign in as admin** on the dashboard. Upgrading a satellite needs it.
3. **Pull the update** (Settings → Configuration → Version → Check for
   updates → Pull the latest).
4. **Press "Restart to apply changes", and expect this one stop to be
   slow.** The core that is running is still the old one, and it ignores
   the request to stop. The update waits 40 s for it, then stops it by
   force, and the update step's detail in the version panel says so
   (`still stopping after 40s: SIGKILLed by this script`). That is
   expected this once. Without the update unit, `sudo systemctl restart
   domovoi-core` waits systemd's 90 s once instead. After this, a restart
   or an update stops the core in under a second, and the satellites are
   back on the new core within about 5 s.
5. **Optional, Linux: give the core's unit the new stop settings.** The fix
   does not need them. They make systemd wait 30 s instead of 90 if a stop
   ever hangs, and let the core's helper process finish tidying up instead
   of being killed in the middle. A unit written from today's
   [LINUX_HOST.md](LINUX_HOST.md) has them already. For a unit installed
   before, run this over SSH. It takes effect at the next stop, with no
   restart needed:

   ```bash
   sudo mkdir -p /etc/systemd/system/domovoi-core.service.d
   printf '[Service]\nTimeoutStopSec=30\nKillMode=control-group\n' \
     | sudo tee /etc/systemd/system/domovoi-core.service.d/stop.conf
   sudo systemctl daemon-reload
   systemctl show domovoi-core -p TimeoutStopUSec -p KillMode
   ```

   The last line should print `TimeoutStopUSec=30s` and
   `KillMode=control-group`. `domovoi-web` can take the same
   `TimeoutStopSec=30` the same way (its own `domovoi-web.service.d`).
6. **Check it came back**: `GET /v1/admin/version` shows `running_sha` =
   `checkout_sha` = the new commit, `restart_required` false and
   `last_update.status` `ok`.
7. **Upgrade every satellite** (Satellites → the satellite → Overview →
   Upgrade satellite). Its half of keeping music out of the microphone is
   in this update ([below](#2026-10-01--music-no-longer-plays-into-the-microphone)).
8. **Install the new Android app.** The debug build
   (`android/app/build/outputs/apk/debug/app-debug.apk`) installs over the
   old app as an update. If Android refuses it (a different signature),
   uninstall the old app, install the new one, and pair the phone again.
   On its first launch, Settings → About → Problem reports also lists the
   freezes and crashes of the app it replaced, if Android kept a record of
   them.
9. **Reload every open dashboard**, the kitchen tablet included.
10. **Try it.** Play a library song on the phone, a minute in, and cast it
    to a room: the room starts on that song at that point. Press next: the
    room plays the next song you had queued, not a random one. Press
    previous: back one song. Pick "this device": the room pauses and the
    phone carries on from where the room was. Then press Restart on the
    dashboard once more: the satellites should be back within seconds.

## 2026-10-01 — Restarts and updates no longer wait 90 seconds

### What changes for the people in the house

* **A restart or an update is over in seconds.** Each one used to leave
  the house without voice control for about a minute and a half. The core
  ignored the request to stop, so Linux waited 90 s and then killed it.
  It now stops in under a second, and the satellites are back on the new
  core within about 5 s.
* **A timer or reminder that comes due as the core stops is announced once
  it is back.** One caught at the moment of the stop could be recorded as
  failed without anyone hearing it. One already cut off part-way through
  is still not repeated: nothing is announced twice.

### What changed

* Core: a stop request (systemd's SIGTERM, the dashboard's Restart, Ctrl+C)
  starts the web server's own shutdown again. The core had replaced that
  handler with its own (the cause of the 90 s), so the shutdown never ran
  in production. Every satellite now gets a clean close (1012) and
  reconnects. The shutdown has limits: `SHUTDOWN_GRACE_SEC` (5) for open
  connections, `SHUTDOWN_TEARDOWN_SEC` (10) for unloading plugins and
  stopping workers, and at `SHUTDOWN_DEADLINE_SEC` (20) the core writes
  every thread's stack to its log and exits. A stop that hangs therefore
  says where in the journal, instead of ending in a silent kill.
* Plugins: each plugin's workers are stopped together under one deadline,
  not one after another. A plugin's `on_disable` gets 5 s.
* Update script (`scripts/linux/apply-update.sh`): the stop step waits at
  most `DOMOVOI_UPDATE_STOP_TIMEOUT` (40 s) and then forces whatever is
  still stopping. Its detail says how long each unit took and how it
  ended.
* [LINUX_HOST.md](LINUX_HOST.md): both Python units get
  `TimeoutStopSec=30`, and the core gets `KillMode=control-group`, with the
  reasons and the drop-in above for units already installed.

## 2026-10-01 — Casting works like a remote for the room

### Do this once, after upgrading

**Restart the core, install the new Android app and reload every
dashboard.** Mixed versions still cast. An older app or dashboard casts
as it always did. This app against an older core gets a room that starts
the song from the top, and plays even when the phone was paused.

### What changes for the people in the house

* **A cast starts the room where you are**: on the song that is playing,
  at the point you have reached, then the rest of your queue. It used to
  start at the first song of the queue, from the top.
* **Songs saved only on the phone say they can't go to a room.** The room
  plays from the domovoi's library and can't read the phone. The app used
  to say "casting to office" while office stayed silent. A mixed queue
  sends its library songs and says how many were left out.
* **Next follows what you cast.** Next, from the app, the dashboard, the
  lock screen or by voice, plays the next song of the queue you cast. It
  used to replace that queue with one random library song. After the last
  song the room stops and says "That was the last song in the queue."
  A room playing a single song (a spoken "play …", a playlist, a song
  streamed from a search) still gets another song on next, as before.
* **Previous works while casting**: on the phone, the dashboard, the lock
  screen and the room cards on the app's Music page. It goes back one
  song; on the first song it starts that song again. It used to be greyed
  out, and on the dashboard it moved the room forward.
* **A paused phone or browser casts paused.** The room takes the queue and
  waits at that point until someone presses play ("casting to office,
  paused"). It used to start playing.
* **Changing where it plays hands over properly.** Back to "this device"
  or "this browser": the room is paused and the phone or browser carries
  on from where the room had got to. Room to room: the new room starts
  where the old one was, and the old one is paused. Playing something on
  the phone or browser while casting ends the cast and pauses the room.
  Two picks in quick succession are done one after the other, so two
  rooms never end up playing.
* **The lock screen and a headset drive the room while casting**, and the
  notification shows the room's song ("Handoff Band · in den").
* **A control that didn't work says so.** A pause the room never got used
  to count as done, so a hand-off could leave the room playing. You now
  see "couldn't pause office, it may still be playing".
* **A failed cast says which part failed.** The room's music player runs
  on the domovoi server: "its music player on the domovoi server isn't
  answering (try again in a minute; if it keeps failing, restart the
  domovoi)". Every failure used to ask whether the room's satellite was
  online, even when the satellite was fine.
* **A skip on a room whose music player is down answers in about 5 s**
  ("I couldn't reach the music player."), not 10-15.
* **Skip or previous right after a paused cast no longer kills the room's
  music player.** The player (MPD 0.23) crashed on it, came back playing an
  old song, and the skip reported an error.

### What changed

For anything else that talks to the API ([API_REFERENCE.md](API_REFERENCE.md)):

* `POST /v1/admin/music/{action}/{room_id}` (and the web's
  `/api/music/{pause|resume|stop|skip}` that pass it on) answers 200 with
  `ok: true` only when the control happened. Otherwise it answers 502 (the
  room's music player didn't answer), 409 (nothing is playing) or 503 (no
  satellite has ever connected). These used to be a 200 carrying the
  spoken apology. The 502 and 503 bodies carry `failed`: `music_player`
  or `satellite`. Dashboard pages that report a refused call (Display,
  Home, Music, Satellites) now show an error where they used to stay
  silent.
* `POST /v1/admin/music/play-tracks` (web `/api/music/play-tracks`) takes
  `start_sec` (seconds into the first song) and `start_paused`, and its
  failures carry the same `failed`. An older core ignores both fields.
* New: `POST /api/music/previous/{room_id}` (device tier).
* Skip: a room whose queue holds two songs or more uses MPD's next. The
  smart skip (another song) is kept for one-song queues. The tool model's
  "next" now goes through the same skip. "stop" then "skip" on a queue of
  several songs answers "Nothing is playing right now." (it used to start
  a random song).
* Next and previous end a person's pause. On a paused room the core now
  unpauses MPD (`pause 0`) before next or previous: MPD 0.23.12 crashed on
  a next or previous while paused on a song it had not started playing,
  which is where a paused cast leaves it.

## 2026-10-01 — Music no longer plays into the microphone

### Do this once, after upgrading

**Restart the core**, then **upgrade each satellite** (Satellites → the
satellite → Overview → **Upgrade satellite**). Either one alone already
keeps the music out of the follow-up after a question and out of a
capture a dashboard cast lands in. You need the satellite for the rest: a
music start that crosses a wake word on the way, the follow-up starting
before the question has finished, and the stop when the satellite's own
player is ever found running under a capture.

### What changes for the people in the house

* **Talking over music works again.** The satellite could start its
  music player while it was listening — after a reply that asked a
  question ("Want me to check that online?"), or when music was started
  from the dashboard or the app during a command. The microphone then
  heard the music as one long sentence: it listened until its 30 s limit
  and the lyrics were answered (dining room, 2026-09-30, "it seems to be
  listening forever").
* **The music comes back after a question nobody answers.** It used to
  stay off until the next wake word; now it returns a moment after the
  satellite stops listening for the answer.
* **The satellite listens for the answer to its question only once the
  question has finished playing.** About half the time it started about
  two seconds early, while the question was still being asked.
* Music started from the dashboard or the app while someone is talking to
  the room, or while it waits for the answer to a question, starts once
  that is over instead of at once.

### What changed

* Satellite: a `music_start` that arrives while a turn is in progress —
  the wake acknowledgement, a capture, the reply, a follow-up window, from
  the wake word until the satellite is listening for the next one — or
  during chat mode, a drop-in call or a wake-word recording, is held, not
  played, and not dropped. It plays once that is over (log: `music:
  holding <url> until the turn is over (...)`, then `music: the turn is
  over; starting <url>`). A `music_stop`, a wake word, a barge-in or the
  reply's `response_start` still drops it, and the core decides the music
  again after that reply. The 10 s wait for the speaker now counts only
  once nothing else holds the start.
* Satellite: the release a reply's `response_end` defers until its audio
  has played out (the follow-up capture, the ring) fired when the reply's
  first chunk opened the output, whenever `response_end` was handled
  first. It fires when the audio has played out. A reply whose output
  could not be opened at all (the sound card still busy) also leaves the
  speaker marked free again: it stayed marked busy, and the music after
  that turn waited out its 10 s and never came back.
* Satellite: if its own music player is ever running while a capture is
  open, it is stopped at the next frame and the log says so at ERROR
  (`this satellite's own music player is running while the microphone is
  open`), so a capture can no longer run 30 s on the satellite's own
  music. mpg123 now runs in a process group of its own and is stopped as
  a group: its `-b` output buffer runs in a forked child process.
* Core: a `music_start` is sent only to a room that can take it
  (`StreamSession.music_block`): no capture live, no turn being answered,
  no announcement on its way, not in a call, chat mode or a wake-word
  recording, and no question waiting for its answer. Otherwise it is held
  and sent once the room is free (log: `music: room=<room> is busy (...);
  its music_start waits until it is free`); a turn's own `music_start` or
  `music_stop`, a call, a stop or a closed socket supersedes it, and it is
  given up after 10 minutes. This covers the auto-resume after a reply
  that asks a question (it used to be suppressed until the next turn),
  dashboard and app casts, a drop-in's restore, and the restart after an
  announcement (it used to be dropped when a capture was open).
* A question's follow-up window closes when the answer's capture ends (the
  answer's turn decides the music), when the satellite gives up listening
  (its audio stops for 1.5 s; it sends no `utterance_end`), or 9 s after
  the question's estimated end when no capture comes.
* Older satellites and cores work with the new ones in both directions.
  An older satellite gets every core-side hold. An older core's
  auto-resume after a question still sends nothing, so with it a
  question's music comes back at the next turn, as before.

## 2026-10-01 — The app's player no longer freezes on a long queue

### Do this once, after upgrading

**Install the new Android app.** Nothing on the server.

### What changes for the people in the house

* **The player tab opens at once, whatever is queued.** With thousands of
  songs in the phone's queue it froze for seconds, taps piled up and then
  went through all at once, and with about 5,000 it crashed (the
  2026-09-30 report). Tapping a song in the phone's own music list queued
  every song on the phone, and that list shows up whenever the server
  hasn't answered for 10 s. Only the rows on screen are built now: the
  player tab, a room's queue and a playlist all work this way.
* **Playing from a long list queues up to 500 songs around the one you
  tapped** (the 50 before it, then what follows). That is also the most a
  cast can send to a room.
* **The app keeps a record when something goes wrong.** Settings → About
  → Problem reports lists the last 10 crashes, "not responding" closes and
  freezes of 3.5 s or more on that phone, each with the code that was
  running at the time. You can copy, share or clear them. They are never
  uploaded and never shown on the lock screen; they stay on the phone, out
  of its backups. A report can name the server's address.

## 2026-10-01 — Settings → Advanced shows after you sign in

### Do this once, after upgrading

**Reload every open dashboard.** Nothing else.

### What changes for the people in the house

* **Signing in shows Advanced straight away.** Settings → Configuration
  said Advanced needed an admin sign-in, and Advanced still didn't appear
  after you signed in, signed out or reloaded. The page now reads its
  settings again after every sign-in and sign-out, with no reload.
* **The page says when a reload has left you view only.** The admin
  sign-in lives only in that browser tab, by design. After a reload the
  Admin card says **signed in (view only after reload)** and offers
  **sign in again**. The note on Settings → Configuration has its own
  **sign in** button.
* **Sign out really signs out.** On a reloaded page it asks for the
  password once (the box says why), then ends the session. It used to do
  nothing there, and the next reload was signed in again. Signing out
  also takes the Advanced values and unmasked secrets off the screen at
  once.
* A save that is refused says "Save cancelled — not signed in. Your
  changes are still here." instead of a raw 403.
* The same rule covers the other pages whose content depends on who is
  signed in: the Models tab, Home's timers, and a satellite's timers.
  They read again when you sign in, sign out, pair or unpair.

## 2026-10-01 — Music library: a tidier table, and tabs that fit a phone

### Do this once, after upgrading

**Reload every open dashboard.**

### What changes for the people in the house

* **Music → Library has fewer columns.** Each song's title, artist and
  album share one cell, with the length beside the buttons. The added,
  via and source columns are gone from the table. A new info button at
  the end of each row (or a click on the row) opens the song's details,
  where they still are. On a phone the row's six buttons fold into two
  rows of three, so the title has room.
* **Tabs fit a phone.** A row of tabs wider than the screen (Music's,
  Settings') used to push the page sideways, with the last tabs off the
  edge. The tabs now scroll sideways inside their own strip, and picking
  one brings it into view. Nothing changes on a wide screen.

## 2026-09-30 — Upgrading to this release, in order

The five 2026-09-30 entries below each say what they need. Done in this
order, on an install whose dashboard **Restart** applies updates (the
Linux update unit, 2026-09-25 below), nothing is missed and the satellites
are silent for as short a time as possible.

1. **Pick a quiet moment**: no timer or reminder due in the next ten
   minutes. One that comes due during the update is announced when the
   satellites reconnect, and a satellite not yet upgraded plays it as
   silence while the server records it as spoken.
2. **Sign in as admin** on the dashboard (upgrading a satellite needs it).
3. **Turn on strict satellite pairing** if it is off (Settings →
   Configuration → Advanced → Security → Strict satellite pairing, or
   `SATELLITE_PAIRING_STRICT=true` in `.env`).
   It takes effect at the restart in step 5. With it off, any device on
   the network that brings a token under a new room name is paired on
   trust and hears every room's reminders, words included.
4. **Pull the update** (Settings → Configuration → Version → Check for
   updates → Pull the latest). `GET /v1/admin/version` then shows the new
   `checkout_sha` and the old `running_sha`.
5. **Press "Restart to apply changes".** The update run backs up the
   database, stops the web and the server, **runs Flyway (V017 for the
   chat, V018 for the timers)**, starts both and checks them; if anything
   fails it puts the old code and database back. No separate
   `docker compose run --rm flyway` is needed (running it is harmless).
   Without the update unit: run Flyway (`docker compose run --rm flyway`
   from `domovoi/`), then restart the server and the web.
6. **Check it came back**: `GET /v1/admin/version` shows `running_sha` =
   `checkout_sha` = the new commit, `restart_required` false, `bad_sha`
   null and `last_update.status` `ok`, with two more migrations than
   before. The server's journal (`journalctl -u domovoi-core --since "15
   min ago"`) shows `Whisper: short-window decoding ready`, and none of:
   `timer_fires missing — run Flyway (V018)`, `The tool router's prompt is
   N tokens`, `streams no tool calls (needs 0.9.0)`. `room <x> runs
   satellite code without the announcement fix` shows once per satellite
   until the next step.
7. **Upgrade every satellite, straight away** (Satellites → the satellite →
   Overview → Upgrade satellite). Until then a satellite plays
   announcements that reach it after a reconnect as silence, and the
   satellite halves of this release (early commit, the capture clock,
   `music_failed`, "stop the timer" said over an announcement keeping the
   reply's barge-in and follow-up, only an http(s) stream reaching
   mpg123) are missing.
8. **Install the new Android app** and allow its notifications ("Timers
   and reminders"); on Android 12L or older, also allow "Alarms &
   reminders". A debug build signed with the same key installs as an
   update; if Android refuses it (a different signature), uninstall,
   install, and pair the phone again.
9. **Reload every open dashboard**, the kitchen tablet included.
10. **Try it**: a one-minute timer in one room (that room hears "Your 1
    minute timer is done.", every other room "From the …: …"; the
    dashboard shows the alert card and the phone notifies); "stop the
    timer" in that room within 30 seconds ("Okay."); an old chat thread
    opens, a new message sends and shows its details.

## 2026-09-30 — Short commands decode faster, and answers start sooner

### Do this once, after upgrading

**Restart the core.** Nothing to migrate for this part (the timers and
chat entries below need Flyway: V017 and V018).

**Check the server's Ollama** (`ollama -v`). From 0.9.0 the tool router's
call is streamed and stopped at its first word. An older one logs `Ollama
X streams no tool calls (needs 0.9.0)` once at INFO and keeps the slow,
unstreamed route: a question still waits for the tool model's whole
throwaway answer — up to about 30-45 s on a CPU — before the Q&A model
starts, so the Q&A saving below needs 0.9.0 or later.

**If you run plugins that bring tools**, raise `ollama_tool_num_ctx` to
8192 (dashboard → **Models**): with the five sibling plugins that do, the
router's prompt no longer fits Ollama's default 4096-token window. The
core's log says so after the restart (`The tool router's prompt is N
tokens ...`) when it doesn't fit.

### How to check it worked

In this order (`curl -s http://<server>:6370/v1/stats/latency?since=<restart time>`):

1. The boot log says `Whisper: short-window decoding ready`, the answer's
   `whisper.short_window` is `true`, and after a few commands
   `stt_window.short` is above `stt_window.full`. If it says
   `unavailable (ctranslate2 X)`, the installed CTranslate2 can't — every
   capture stays on the 30 s path.
2. Before upgrading any satellite: on short commands (under ~2 s)
   `capture_timing.frame_lag_first_ms` should read about the old wake
   model's reset (the capture going out in a burst after it) — that
   confirms why their early transcripts started late. `early_commit.turns`
   will mostly stay 0 for short commands until then.
3. After upgrading the satellites (the next entry): `sat_start_backlog_ms`
   about 0-60, `decode_start_ms` about 240 — and only then
   `early_commit.turns` above 0 for short commands, with
   `early_commit.watched` counting them.

### What changes for the people in the house

* A short command is transcribed about three times faster on a CPU-only
  server (small.en, 8 cores: about 0.25 s instead of 0.9 s), so a whole
  closed command can be answered without waiting out the satellite's
  silence timeout ([early commit](CPU_HOST.md#measuring-turn-latency)) —
  once the satellite is upgraded too (step 3 above).
* A transcript that matches no command and isn't a question is heard a
  second time the slower way before the language-model router gets it:
  that catches most commands the fast decode misheard. It costs about a
  second on those turns, which were headed for several seconds in the
  router anyway; a general-knowledge question ("What is the capital of
  France?") or a request for a joke is not heard twice.
* A question, a joke or a story starts to be spoken at its first sentence
  while the rest is written, instead of after the whole answer (a first
  sentence of one to three words waits for the next, so it isn't followed
  by a gap). The tool router no longer writes an answer of its own that is
  thrown away, and a plain who/why/where question or a request for a
  joke, fact, story, poem or explanation skips it altogether.
* The first spoken command after a restart no longer pays for loading
  the voice-identification model and the Piper voice (about 0.6 s each,
  and the encoder's load used to stall every room).

### What changed

* Whisper: captures of up to 9 s decode on a 10-second window when the
  model is English-only (`.en`); anything the short decode isn't sure of
  is decoded again the old way. `whisper_short_window_enabled` (on)
  applies without a restart. The boot log says `Whisper: short-window
  decoding ready …`, or `… unavailable (ctranslate2 X)` when the installed
  CTranslate2 can't, and then everything stays on the 30 s path.
  Multilingual models always keep the 30 s window. Command accuracy: the
  same on clean TTS clips; on the same clips made far-field (synthetic
  echo and noise) the 10 s window changed about 1 command outcome in 10,
  net -11 to +5 of 252 depending on the noise. Real recordings (the
  opt-in command recordings) are not measured yet.
* The second hearing, `whisper_short_window_recheck` (on, applies without
  a restart): a short-window transcript that would go to the tool router
  is decoded again on the 30 s path and that text is routed. On the same
  far-field clips it scored at or above both windows in every condition
  (e.g. 205 of 252 against 202 for the 30 s path and 191 for the 10 s
  one), for a second decode on 16-34% of command captures. Fast-path
  commands, yes/no answers, plain questions, questions about the world
  (a question mark, four words or more, nothing about the house), requests
  for a joke or a story, and early commits are never heard twice.
* `GET /v1/stats/latency` gains `stt_window` (`{short, full, rechecked}`)
  and `whisper.short_window`; each turn records `stt_window_s` (and, heard
  twice, `stt_rechecked` and `stt_recheck_ms`, with both decodes in
  `stt_ms`), and the turn log line shows `window=10s` (`window=30s/recheck`
  when heard twice).
* `early_commit` in the same answer gains `watched`, and `cut_in` now also
  counts a person who spoke again after the capture ended, as reported by
  an upgraded satellite (the next entry). For commits from older
  satellites `cut_in` is a lower bound: it only sees the first 30-90 ms.
* The tool router: its call is capped at 256 tokens only when it is
  streamed with `think=false` (Ollama 0.9.0+); otherwise — an older
  Ollama, thinking on, or the flag rejected — at 1024, since qwen3 may
  reason before its call and 256 cut it off mid-thought (a lost command).
  Streamed, any text that isn't a `<think>` block ends the call, even
  text that looks like a tool call (a real one arrives parsed).
  `calculator` and `library` are offered to every routed turn (a
  who/why/where question about the house included): withholding them
  changed the router's tool list, and the next turn re-read ~800 tokens
  (11-15 s on a CPU). `double_check` is offered again for doubt said
  outright ("that can't be right", "check online", "google it"), and a
  call whose `claim` is only the request itself ("That can't be right.")
  checks the previous answer instead of searching for those words.
* The core's warm-up logs a warning when the router's prompt plus its
  reply cap doesn't fit the tool model's context window.
* For a spoken Q&A answer, `route_ms` and `intents_log.latency_ms` now end
  at its first sentence. Q&A figures from before and after this release
  are not comparable.
* Conversation history past `session_recent_turns_cap` is cut to its newer
  half in one go (it used to slide one exchange per turn), so a model's
  cached reading of it survives between cuts. A room already over the cap
  is cut once, on its next turn.
* `GET /v1/admin/version`: a `last_update` whose durations can't be right
  (negative, not a number, or longer than the run) now reports those
  durations as `null` instead of the whole result being unreadable.
  `apply-update.sh` times its steps with bash's own clock: on Ubuntu 26.04
  `date +%s%3N` (uutils) printed 16-19 digits and produced them. A result
  file an earlier run wrote keeps its `null` durations until the next
  update overwrites it.

## 2026-09-30 — Short commands start their transcript on time

### Do this once, after upgrading

**Upgrade each satellite** (Satellites → the satellite → Overview →
**Upgrade satellite**). The fix is in the satellite's own code.

### What changes for the people in the house

* After the wake greeting a satellite should start listening sooner. It
  used to reset its wake model between the greeting and the capture, with
  whatever you had already started saying queued behind it; a short
  command ("stop", "what time is it") then reached the server in a burst,
  and its early transcript started 0.3-0.4 s late (garage and office:
  every capture of 1.95 s or less). A long command was unaffected. The
  reset measured about 0.1 s on a desktop (26-29 wake predictions' worth
  of CPU); by that ratio it is over a second on a Pi Zero 2 W, but that is
  expected, not measured: an upgraded satellite's `sat_start_backlog_ms`
  (see "How to check it worked" above) settles it.

### What changed

* Satellite: the wake model's reset reuses the noise features the model
  computed when it loaded instead of recomputing them (41 speech-embedding
  windows, about 26-29 wake-word predictions' worth of CPU, on every reset —
  after the greeting, at the start of each reply with wake-word barge-in,
  and at the start of every wait for the wake word). The model ends up in
  the same state.
* Protocol: `utterance_start` gains `backlog_ms` and `wake_ms`;
  `speech_pause`, `speech_resume` and `utterance_end` gain `sat_ms` and
  `backlog_ms` — the satellite's own clock. New fields on existing frames:
  safe with an older core either way.
* `GET /v1/stats/latency` gains `capture_timing`: when each turn's frames,
  its pause and its early transcript happened against the pace it was
  spoken at, and whose delay it was (satellite, network or server). Numbers
  only, like the rest of the answer. Rows from before this release have
  none. See [CPU_HOST.md](CPU_HOST.md#when-the-early-transcript-starts-late).
* Satellite: `[listen] speech_pause_ms` (240 by default, unchanged) sets
  how long a pause must be before the server starts transcribing; the
  dashboard shows it as **Pause that starts transcribing** under the
  advanced Listening settings. For a satellite not yet upgraded the
  dashboard shows **needs a satellite upgrade** there instead of an input,
  and the server refuses to send it: an older Pi would have written it to
  `config.toml` and restarted, then ignored it. The same goes for any
  setting a satellite doesn't report.
* Satellite: when the core ends a capture early (`end_capture`), the
  satellite keeps reading its mic — sending nothing — until its own
  silence timeout would have ended the capture, or the reply's audio may
  be playing, and reports in `utterance_end` whether the person spoke
  again (`voiced_after_end_ms`, `listened_after_end_ms`). Its
  `utterance_end` for such a capture comes that much later; nothing waits
  for it. An older core ignores the fields.
## 2026-09-30 — Timers and reminders reach the whole house

### Do this once, after upgrading

1. **Run Flyway** for **V018** — the record of every timer and reminder
   that goes off and where it was heard, and the new per-satellite
   setting. The dashboard's **Restart** runs it on an install with the
   update unit; otherwise `docker compose run --rm flyway` from
   `domovoi/`, before the restart. The same run applies **V017** first (the chat message details, see "Chat replies
   read as formatted text" below). Without V018 the
   Domovoi server logs `timer_fires missing — run Flyway (V018); timers
   still fire but nothing is recorded` once, timers still go off and still
   reach every room, but the dashboard and the phone have no history to
   show and the new setting can't be changed.
2. **Upgrade each satellite** (Satellites → the satellite → Overview →
   **Upgrade satellite**). A satellite that hasn't been upgraded plays
   *silence* for any announcement that arrives after it reconnects — and
   after a server update every satellite reconnects, which is exactly when
   a timer that came due during the update is announced. The server can't
   hear it: it records such an announcement as spoken, and logs `room <x>
   runs satellite code without the announcement fix …` each time that
   satellite connects, until it is upgraded.
3. **Install the new Android app** and allow its notifications (the app
   asks; "Timers and reminders" is its own channel in Android's settings).
4. **Check `SATELLITE_PAIRING_STRICT`** — before the restart that applies
   this release (it takes effect at a restart). If it is off (an install
   set up before 2026-09-22 keeps whatever it had), turn it on (Settings →
   Configuration → Advanced → Security → Strict satellite pairing, or
   `.env`).
   Every satellite now speaks every room's reminders, words included; a
   satellite connected with no pairing token only ever announces its own
   room's (and what is set in its room stays there), but with strict
   pairing off any device on the network that
   brings a token under a new room name is paired on trust and hears them
   all. Strict pairing makes each new satellite wait for your approval on
   the dashboard.

Every room starts announcing every room's timers and reminders straight
away: the new setting is off for every satellite.

### What changes for the people in the house

* **Every satellite announces every timer and reminder**, not only the one
  in the room it was set in. The room it was set in says it as before
  ("Your 10 minute timer is done." / "Reminder: call mom"); every other
  room says where it came from: "From the garage: Your 10 minute timer is
  done." / "Reminder from the garage: call mom". A line spoken 90 seconds
  or more late says so ("… went off 3 minutes ago").
* **"Only reminders for this device"** — a new switch per satellite (the
  dashboard's satellite Overview, and the Android app's). On: that
  satellite announces only the timers and reminders set on it. Off (the
  default): it announces every room's. The room one was set in always
  announces it. There are no quiet hours: this switch is the one control
  (a bedroom, say). Any paired phone or dashboard can change it.
* **A room that is busy or briefly offline is waited for instead of
  skipped.** A room that is answering, listening, in a drop-in call or
  still speaking is waited for — never talked over — for up to 5 minutes.
  A satellite that is offline, or reconnecting after a server restart or
  update, still announces anything that went off in the last 2 minutes
  once it is back (after a restart, the 2 minutes start when the server is
  up again). A room still misses one when: it stays busy past 5 minutes;
  it stays offline past the 2 minutes; its connection dies in the middle
  of the announcement (not repeated, so no room hears one twice); the
  text-to-speech engines fail three times; or its Wi-Fi has just dropped —
  for up to about 15 seconds the server's side of the connection still
  looks alive, the announcement "goes out" into it, is recorded as heard,
  and is not repeated when the satellite reconnects. Each of these shows
  on the dashboard's alert and Home line ("not heard in any room …") and
  in the server's journal.
* **Reminders and timers set from the app or the dashboard chat** (no
  room) are now spoken — in every room with the switch off. They used to
  be spoken nowhere.
* **"Stop the timer" right after one goes off** now just acknowledges it
  ("Okay.") and stops it being announced in rooms still waiting their
  turn — in any room that heard it in the last 30 seconds, in the room it
  was set in (for 30 seconds after it went off), and in a room whose own
  announcement of it is still waiting (the phone may have rung first).
  Said again, or in a second room after the first one said it, it is
  still "Okay." and cancels nothing. It used to cancel the timers running
  in that room — so a kitchen "stop the timer" after the garage's
  announcement cancelled the kitchen's own timer. The room a timer was
  set in still announces its own unless "stop the timer" is said there. A
  satellite that reconnects after someone said it does not announce it.
  Only a timer counts: after a *reminder* went off, "cancel the timer"
  cancels the room's timer as before. **"Cancel that reminder"** right
  after a reminder was announced (from any room) is the same "Okay." —
  every room hears every room's reminders now, and it used to delete all
  of the room's own reminders. More than 30 seconds later both cancel as
  before.
* **"Cancel the timer for pasta" cancels it only in the room you are in.**
  Add "everywhere" ("… in every room", "… in the whole house") to cancel it
  in every room; said somewhere it isn't running, the answer names the
  room. From the app or the dashboard chat it stays house-wide. "Cancel
  the timer" never deletes a reminder any more. "How long left on the
  timer" answers the room's timer first, and when a reminder is all the
  room has, it says so ("8 minutes left on your reminder: call mom.")
  instead of calling it "the call mom timer".
* **The dashboard notifies.** Every open dashboard shows a card that
  stays until dismissed (30 minutes at most) — "Timer done · garage",
  where it was heard ("not announced in any room" when no satellite was
  going to announce it); Home's "done" lines now come from that record
  instead of guessing from a row disappearing. On a phone-sized screen
  only the newest card shows, with "+N more" and "dismiss all", and the
  cards sit under any open dialog. A tablet whose live connection is
  refused (an unpaired one) checks every 30 seconds instead.
* **The phone notifies: at once while the Domovoi app is open, within
  about 15 minutes when it isn't.** Android freezes an app that is off
  screen and cuts its network, so the app can't listen live in the
  background. What the phone does:
  - **App open (on screen):** it hears of every timer and reminder the
    moment it is set in any room, and notifies the moment one goes off.
  - **App in the background or closed:** about every 15 minutes it wakes
    for a few seconds and asks Domovoi what changed. It sets a local alarm
    for every running timer and reminder it finds, drops the alarms of
    ones cancelled since, and notifies about any that went off since it
    last asked (if under 30 minutes ago), showing the time it went off.
    No permanent notification, no background service.
  - So **a timer set by voice while the phone is in your pocket rings on
    the phone on time if it is due after the phone's next check**; one
    due sooner than that shows up at the check, late. The satellites
    announce it either way.
  - A local alarm rings at its time even with the app closed or the phone
    away from home (marked "couldn't reach Domovoi to confirm" when it
    can't ask the server; a timer cancelled while the phone couldn't hear
    of it still rings there).
  - The checks keep going while the phone sleeps (Doze). What stops
    them: the app's battery usage set to **Restricted** (neither the
    checks nor the alarms run in the background) and **Force stop** (both
    stop until the app is next opened). On Android 12 with the app's
    "Alarms & reminders" access turned off, the checks pause while the
    phone sleeps and run in its periodic wake-ups. A reboot or an app
    update starts them again within a couple of minutes.
* **The phone's lock screen shows a reminder's words** unless the phone is
  set to hide sensitive notification content (Settings → Notifications →
  notifications on lock screen; "Sensitive notifications" off on a
  Pixel). With that set it shows only "Reminder · garage". A phone marked
  as a shared screen never shows the words.
* **The words of a reminder now need a paired device to read.** Open
  timer reads (the dashboard's Home on an unpaired tablet, say) still show
  every countdown, room and whether it was heard, but a reminder reads
  "reminder" on Home and "reminder (words hidden)" in a satellite's Timers
  tab (web and Android). Plain timer labels ("pasta") stay visible. The
  timer history (7 days: where each was heard, which room said "stop the
  timer") is for paired devices and a signed-in dashboard too; without
  one, only the last 10 minutes show, with where each was heard but not
  who stopped it — enough for Home and the alert cards. The details are in
  SECURITY_PRIVACY.md. The satellites themselves are sent the words (they
  speak them, and log them in their own journal).
* **Setting reminders** understands more ways of saying it: "laundry
  reminder in 5 minutes" (the task named first), "set a 10 minute laundry
  reminder", "remind me in 10 minutes to call mom", "remind me about the
  oven in 10 minutes", and a reminder with no task at all ("set a
  reminder for 10 minutes" → "Here's your 10 minute reminder." when it
  goes off). "Better reminder for 10 minutes" (Whisper's mishearing of
  "set a reminder…") no longer stores the command as the reminder's
  words. Talking *about* a reminder or a timer ("my reminder for 10
  minutes didn't go off", "you have a reminder in 10 minutes") no longer
  sets one: it is answered by the Q&A model without asking the tool
  router. "Cancel the laundry reminder" and "cancel the ten minute
  reminder" cancel that one (they used to cancel every reminder in the
  room). Absolute times ("remind me at 6 pm") still go to the language
  model, which guesses a duration.
* Every announcement pauses and resumes music in the rooms it plays in.
  Two due together in a room with music play one after the other and the
  music comes back once, after the second. **Music someone paused stays
  paused**: an announcement, or a question to the satellite, brings the
  room's player back but no longer un-pauses the song (it used to, and
  since every room hears every timer, a kitchen timer un-paused the
  office). Resume, stop or play something new ends the pause.
* **A room in chat mode holds timers and reminders back** for the whole
  conversation: its open microphone counts as listening, which is never
  talked over. One waits up to 5 minutes, then that room is skipped
  (`busy_timeout`); the other rooms announce it as usual.
* **"The timer is going off, stop it"**, "my timer is going off", "the
  timer is done", "that reminder was for the oven, stop it", "why don't
  you set a timer for ten minutes", "I have a timer going, how long is
  left": said about a timer, these still ask for something, and go to the
  tool router like any command (a stop right after one went off
  acknowledges it). Only talk that asks for nothing ("my reminder didn't
  go off") goes straight to the Q&A model.
* **"Hey jarvis, stop the timer" said over the announcement** (upgraded
  satellites): the reply can be interrupted and a question it asks is
  listened for, as with any turn. The announcement's own end used to end
  the satellite's wait for the reply.

### What changed

* Core: `domovoi/timer_delivery.py`. Each watcher tick moves every due
  timer into `timer_fires` in the same transaction that deletes it, with
  one `timer_fire_deliveries` row per room it goes to; each room is
  claimed before a frame is sent, so no room hears one twice, across
  reconnects and restarts. Fires interrupted by a restart are picked up
  again if under 10 minutes old (a room caught mid-announcement is
  recorded `failed`, not repeated). History is kept 7 days.
* Core settings (Settings → Timers & reminders, advanced, applied
  immediately): `timer_offline_grace_sec` (120), `timer_announce_busy_wait_sec`
  (45 — how long a pending follow-up question or a just-finished reply
  holds an announcement back), `timer_announce_max_wait_sec` (300),
  `timer_fire_retention_days` (7).
* Core journal: the two `timer fired…` lines are unchanged. New, one per
  room: `timer fire <id> room=<room> origin=<room> outcome=<spoken|
  interrupted|failed|offline|busy_timeout|cancelled> detail=<reason>
  waited=<s>` — WARNING for offline, busy_timeout and failed. It never
  carries the reminder's words. The old `… fired for offline room=…;
  dropping …` and `…-broadcast-… failed; dropping` lines are gone.
* Core: `StreamSession.announce` plays one announcement at a time per
  room (intercom broadcasts, `/v1/admin/announce` and plugin
  `sdk.speech.announce` included), and a wake word or barge-in cuts an
  announcement off like a reply. A first sentence that synthesizes to no
  audio at all (every TTS engine down) is now an error for every caller,
  not a silent "announcement" reported as delivered. A timer's
  announcement also steps aside for a capture, a call or a wake-word
  recording that began after its own busy check.
* Core: a satellite socket accepted with no pairing token announces only
  its own room's timers and reminders (journal: `room <x> has no pairing
  token; it announces only its own timers and reminders …`, once), and a
  timer or reminder set in such a room is announced there only.
* Core: a music restart after an announcement waits while another is on
  its way to the room (queued on the room's lock, still synthesizing, or a
  timer delivery waiting its turn there), and a capture whose audio has
  stopped arriving no longer holds it back (a follow-up nobody answered
  sends no `utterance_end`, and every later announcement in that room used
  to stop its music for good). The music_ready handshake leaves MPD paused
  in a room whose music a person paused. A drop-in ring prompt takes the
  room's announcement lock, so a timer due meanwhile waits for it.
* Core: a satellite's `utterance_end` frame counts past an hour of audio
  are ignored, and the latency summary skips a timing no float can hold
  (one such row made `GET /v1/stats/latency` fail). `music_failed` is
  logged bounded and quoted.
* Router: `tool_gate.TIMER_ACTION_RE`. Talk about a timer or reminder
  that also stops, cancels, asks how long is left, says one is going off,
  or asks for a new one is not a statement; the timer and reminder tools'
  gates follow the same rule.
* Satellite: a `response_end` that arrives during a capture with no
  `response_start` since it began (an announcement's, or the reply the
  capture cut off) no longer ends that turn's wait for its own reply, and
  a release still waiting for earlier audio to drain is dropped when a
  capture begins. A `music_start` whose `stream_url` is not an http(s)
  URL is refused (`music_failed` with reason `bad_url` to a current core)
  and never reaches mpg123's command line.
* Protocol: the satellite's `hello` gains `announce_after_session_end:
  true`; the core warns once per connection for a satellite without it.
* Core events (catalog still v1, additive): `core.timer_fired`,
  `core.timer_fire_settled`. NOTIFY channel `timer_fires_changed`.
* Android: a background sync (`alerts/TimerSync.kt`), a self-rescheduling
  alarm about every 15 minutes, not a service. Each check is
  `GET /api/timers/fires?since_id=…` (plus `?limit=1` when that finds
  nothing new) then `GET /api/timers`, with the household token — so
  every phone with the app installed makes two or three small reads of
  the web backend every quarter hour, around the clock — **on Wi-Fi or
  Ethernet only**: the check sends the household token, usually as plain
  http, and off Wi-Fi it asks nothing (the timers already on the phone
  still ring). It is an exact
  alarm under the exact-alarm permissions the timers already hold (only
  an exact alarm gets the network while the phone sleeps), restarted
  after a reboot and after an app update. No new permission.
* Web: `GET /api/timers` gains `fires` (null without V018); new
  `GET /api/timers/fires`, `GET`/`PUT /api/satellites/{room}/timer-announcements`
  (PUT is device tier); satellite rows gain `timers_own_only`; realtime
  channel `timer_fires`. See docs/API_REFERENCE.md.
* Retiring a room (`DELETE /v1/admin/satellites/{room}`) also clears its
  "Only reminders for this device" setting; its timer history stays.

## 2026-09-30 — The first play after a room's music daemon restarts is no longer silent

### Do this once, after upgrading

**Restart the core** so it applies the core fix, then **upgrade each
satellite** (Satellites → the satellite → Overview → **Upgrade
satellite**). Either one alone already fixes the silent first play. You
need both to get the lights and the dashboard right when a stream still
can't play.

### What changes for the people in the house

* **The first cast or "play …" in a room after its music daemon restarted
  now plays.** Before, the satellite showed the music lights and stayed
  silent until the next wake word. The song had started to nobody, about
  5 s in (office, 2026-09-30).
* When a stream really can't be reached, an upgraded satellite tries for
  about 8 s, then **turns the music lights off**. With a current core,
  that room's music is also paused, so the dashboard no longer says
  "playing" over a silent room. The next turn tries again from the same
  place in the song.
* **Adding to the queue of a quiet room starts it.** It used to report
  "started" and play nothing.

### What changed

* Core: every `music_start` now goes through one helper,
  `streaming.send_music_start`. Before sending the frame, the helper checks
  that the room's stream answers `HTTP 200`. A TCP connect alone isn't
  enough, because Docker's port proxy accepts it even while MPD refuses.
  If the stream isn't serving and MPD is paused, the helper opens it with
  `pause 0` and `pause 1`, which plays nothing and leaves the song at 0:00.
  It then probes again, for up to `MUSIC_STREAM_READY_TIMEOUT_SEC` (3 s). A
  stream that's already up costs one local request. MPD opens its output
  only once it actually plays, and every start leaves MPD paused first. So
  until now, a daemon that hadn't played since it started had no stream at
  all when the satellite connected.
* Satellite: a stream that refuses the connection, or accepts it and
  closes, is retried with backoff (0.25, 0.5, 1 then 1.5 s) for up to 8 s.
  A `music_stop`, a newer `music_start`, a wake word or a response cancels
  the retries. When the satellite gives up, it logs `music: giving up on
  <url> after N attempt(s): <reason>` and sets its lights from "music" to
  idle. If the lights are showing something else by then, it leaves them.
  An exit in the first second always counts as "not up yet", even when
  `[music] prime_sec` is set lower (`music_ready` still goes out at
  `prime_sec`).
* Satellite: a `music_start` that is still waiting for the reply to
  finish playing (up to 10 s) is dropped when a `music_stop`, a wake word
  or a barge-in lands first. Before, music could start over the new
  capture. A newer `music_start` does not drop it; the newer one takes
  over.
* Core: an announcement no longer waits for its room's music to restart.
  The restart runs on its own, bounded by `MUSIC_STREAM_READY_TIMEOUT_SEC`
  plus 2 s. So a broadcast (intercom, `POST /v1/admin/announce`,
  `sdk.speech.announce`, a house-wide timer) reaches every room without
  waiting on one room's stream. The restart sends nothing if the room
  stopped, a turn or a drop-in started there, or a later announcement
  replaced it. While another announcement is on its way to that room
  (queued, still synthesizing, or a timer waiting its turn there) it
  waits, and the last one's end brings the music back — see the timers
  entry above.
* Core: a voice "play" records the room as playing before it waits on the
  stream, so a wake word during that wait no longer leaves the new song
  paused with nothing to resume. A voice "stop" forgets the room before
  it sends `music_stop`.
* Core: the provisioner's wait for a room's MPD control port now reads
  MPD's `OK MPD` greeting. A bare TCP connect passed at once through
  Docker's port proxy, even while the daemon wasn't listening yet.
* Protocol: `ready.features` adds `music_failed`, and a new client → server
  frame `music_failed {stream_url, reason, attempts}` is sent only to a core
  that lists it. On that frame the core pauses the room's MPD, unless a
  newer `music_start` is pending or the room has stopped.
* Older satellites and cores work with the new ones in both directions. An
  older satellite gets the core-side fix. An older core gets the
  satellite's retries: its music_ready fallback opens the stream after
  about 5 s, and the next retry connects. An older core never receives
  `music_failed`.
* `POST /v1/admin/music/queue/{room}/add` to a stopped, empty room now
  starts the queue paused on the first added track and runs the normal
  handshake. It used to call `pause 0`, which does nothing on a stopped
  MPD.

## 2026-09-30 — Chat replies read as formatted text, with their details

### Do this once, after upgrading

**Run Flyway** for **V017** (`chat_messages.stats` and
`chat_messages.device_id`; the timers entry above needs the same run for
V018). The dashboard's **Restart** runs it on an install with the update
unit; otherwise `docker compose run --rm flyway` from `domovoi/`, before
the restart. The dashboard's and the app's
chat read and write both columns: without V017 a thread's messages don't
load and a new message isn't sent. **Install the new Android app** for its
half.

### What changes for the people in the house

* Chat replies (dashboard and Android app) render the Markdown the models
  write: headings, lists, bold and italic, code, quotes, links and tables.
  The dashboard shows raw HTML in a reply as text, and images as their alt
  text.
* Every chat message has a time stamp, and the model beside a reply. A
  message's menu ("more" button, right-click or a long press) copies it or
  shows its details: who sent it and from which device, the model and why
  it was chosen, how long the reply took, tokens, speed, why it stopped and
  how much of the thread the model saw. Messages from before this release
  have no stats and no device.
* Home no longer has a "play" button on a quiet room (dashboard and app).
  A room that is playing or paused keeps pause, resume and stop; starting
  something in a room is done from Music, which picks the room and the
  track together.
* The Android app shows local media when its saved server hasn't answered
  for 10 seconds (away from home, say), naming the server as offline, and
  returns to the same screen the moment the server answers. An unpaired
  phone whose live connection is refused stays on the server.

### What changed

* V017: `chat_messages.stats` (JSONB, assistant rows) and
  `chat_messages.device_id` (TEXT, user rows); `IF NOT EXISTS`.
* Web: chat messages gain `stats`, `device_id` and `device_name`; a send
  takes an optional `device_id`, kept only when it is a well-formed device
  id (it is self-asserted, like the queue's). See docs/API_REFERENCE.md.
* Core: `clients/ollama.chat_stream` takes an optional `stats` dict it
  fills from Ollama's final chunk; existing callers are unchanged.
* The dashboard's HTML sanitiser no longer escapes an entity it has
  already produced: an ampersand in a document preview or a chat reply
  reads "&", not "&amp;".

## 2026-09-29 — The satellite acknowledges the wake word, then listens

### Do this once, after upgrading

**Upgrade each satellite** (Satellites → the satellite → Overview → **Upgrade satellite**). The
change is in the satellite's own code, so a satellite that hasn't been
upgraded keeps doing what it did — the greeting over the capture, with the
core's greeting-echo filter behind it as before. Its Settings tab shows the
new **Wake acknowledgement** as "(not set)", and it would ignore a value
saved there: upgrade first, then choose.

Nothing else. An upgraded satellite keeps what its `[greeting] enabled`
chose — on means the spoken greeting, off means the light only — until you
pick a mode.

### What changes for the people in the house

* **Wait for the greeting.** The spoken greeting ("Yes?", "What's up?")
  now plays to its end *before* the satellite listens, and whatever is said
  over it is not heard — by design: the satellite can no longer hear, and
  answer, its own greeting (office, 2026-09-28: "Back so soon?" routed as
  a command). It puts the clip's length in front of every command: about
  1.2 s with a Piper voice, about 2 s with an Edge voice, whose clips end
  in ~0.85 s of silence (measured on the shipped bank, 2,184 clips).
* **Three choices per satellite**, on the dashboard as **Wake
  acknowledgement** under Wake word, or `[wake] ack_mode` in the Pi's
  `config.toml`: *Spoken greeting, then listen* (the default), *Short
  chime, then listen* (about 0.5 s), *Light only, listen right away*.
* The spoken greeting now works on a **2-Mics HAT** too — it no longer
  needs echo cancellation. A HAT satellite that had it switched off keeps
  it off until you choose otherwise.
* When music was playing, the spoken greeting is still skipped; the chime
  plays.

### What changed

* Satellite: `[wake] ack_mode = "greeting" | "chime" | "none"`. The player
  (mpg123 for a greeting, `aplay` for the chime — both through
  `[music] alsa_device`, both scaled by `[playback] gain`) is waited out
  with a 4 s cap (1.5 s for the chime), then the mic frames it overlapped
  and a 210 ms tail are dropped. Each wake logs `wake ack: <clip> played N
  ms; … listening N ms after the wake word`. The chime is synthesized on
  the Pi (`satellite/chime.py`) — nothing to sync. `aplay` is in
  `alsa-utils`, which the provisioning steps already install.
* Satellite: `[greeting] reply_wait` and the endpointing that ignored
  frames under a playing greeting are gone with the overlap they existed
  for; a current satellite never sends `exit_reason:
  "no_speech_after_greeting"`. `[greeting] enabled` is read only while
  `ack_mode` is unset. The dashboard drops both fields.
* Satellite: a dashboard save the satellite could not start with (a value
  its code doesn't know) is refused before anything is written, instead of
  being written and crash-looping the service.
* Protocol: `utterance_end` and `speech_pause` gain an optional
  `ack_before_capture: true`, sent with `greeting_played` / `greeting_clip`
  when the acknowledgement finished before the capture opened. For such a
  turn the core still strips a leading greeting copy, but never drops the
  turn as greeting-only — "Yes." after the greeting "Yes?" is the person
  answering. Turns from older satellites are screened exactly as before.
  New fields on existing frames: safe with an older core either way.
* `GET /v1/admin/satellite/{room_id}/config` (and its `/api/satellites/…`
  proxy): each field gains `choice_labels` (null unless set). The
  dashboard and the Android app show the labels.

## 2026-09-25 — Restart can apply an update, and undo it

### Do this once, after upgrading (Linux, optional)

Nothing changes until you install `domovoi-update.service`: without it,
**Restart to apply changes** bounces `domovoi-core` and `domovoi-web`
exactly as before. To have it also back up the database (and
`domovoi_test`, which plugin migrations write to as well), re-sync
dependencies, rebuild the MPD image, run Flyway, health-check, check that
every plugin that loaded before still loads, and roll back on failure,
pull this release, **don't press Restart**, and run one command over SSH:

```bash
sudo bash /opt/domovoi/scripts/linux/install-update-unit.sh --apply
```

It checks the box first and stops, changing nothing, if the box can't take
the unit (`--dry-run` shows what it would do). It records the SHA the core is still
running as the rollback baseline, which is why it has to run **before**
anything restarts onto this release. Then it installs the sudoers grant
(checked with `visudo`) and the unit, and `--apply` runs the first update
and prints its result. [LINUX_HOST.md, "One-time upgrade for existing
installs"](LINUX_HOST.md#one-time-upgrade-for-existing-installs) says what
it checks and keeps the manual steps.

### What changed

* `docker-compose.yml` gives `postgres` `restart: unless-stopped`. The next
  `docker compose up -d postgres` (a `domovoi-db` restart, a reboot,
  `dev.sh`/`dev.ps1`) recreates the `domovoi-postgres` container once to
  pick it up: a few seconds without the database, data volume kept.
* `GET /v1/admin/version` gains `restart_mode`, `last_update` and
  `bad_sha`; `POST /v1/admin/version/check` gains `upstream_sha`;
  `POST /v1/admin/version/pull` gains `prev_sha` and records it in
  `~/.domovoi/update/prev_sha`. Existing fields are unchanged.
* With the unit installed, the version panel shows the last update's
  result, and stops offering a pull while upstream still points at a
  commit that was rolled back.

## 2026-09-25 — a deploy reaches the browser

### Do this once, after upgrading

**Reload the dashboard once on each browser and phone.** Plain Ctrl-R
(Cmd-R, or pull-to-refresh) is enough — not a hard refresh, and nothing to
clear. Every release after this one arrives on an ordinary open: a
bookmark, a typed address, a restored pinned tab or a reload, whichever
comes first.

Why it is needed exactly once, stated plainly rather than papered over: the
copy of the dashboard page your browser is holding right now was stored
under a regime that sent no `Cache-Control` header at all. A copy with no
explicit freshness is reused on the browser's own judgement (RFC 9111
§4.2.2, about 10% of the age since it was last modified) **with no request
to the box**, and there is nothing a server can say to a request that is
never made. The reload is what makes that browser ask once; the answer it
gets then carries the header that makes every future release arrive by
itself.

If you would rather not, nothing breaks — that browser picks the release up
when its heuristic window lapses, which on this box is hours rather than
days.

Measured on the real dashboard in a real headless Chrome, all four ways a
person arrives, with and without a service worker (with the maintainers'
functional test harness, kept outside this repo).

### What changed

* The static mount answers a conditional request for the PAGE itself,
  against the bytes it is about to send. It used to let Starlette answer
  from the file's size and mtime — and a release does not change
  `index.html`, so that was always the ETag the browser already held. The
  page came back `304`, with no versioned asset URLs in it, on the first
  reload and on the tenth.
* **The dashboard now tells you when it is behind.** A tab that was already
  open when a deploy landed has stopped asking for anything, so no header
  can reach it. The page carries a build id and compares it against
  `GET /api/bundle`; when they differ it shows "Domovoi has been updated…"
  with a reload button. This arms from this release onward — a page from
  before it has no such check in it, which is the other half of why the
  one-time reload above is needed.
* **A plugin upgrade reaches the browser too.** `/plugins/<slug>/static/*`
  was served with no `Cache-Control`, and the page fetched it with a
  default `fetch`, so an upgraded panel kept running the old script. Both
  halves now ask past the cache.
* The service worker's shell cache no longer grows an entry per changed
  file per deploy. It kept every copy of every file it ever fetched,
  because `activate` only deletes whole caches by name.

### Not changed, and worth knowing

* `http://<host>:6369` is not a secure context, so no service worker
  registers on the LAN install. If you open the dashboard on `localhost`
  or over TLS, a browser still running the pre-2026-09-25 worker needs two
  reloads on that one upgrade and one thereafter — the code deciding what
  to serve on the first reload is already in the browser, and no server
  change can reach it.
