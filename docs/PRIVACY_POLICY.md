# Domovoi for Android and iPhone: privacy policy

Effective 17 November 2026 (first published 21 October 2026; the iPhone and
iPad app added 14 November 2026). Published by Coders Farm, the makers of Domovoi
(github.com/coders-farm-official/domovoi). Questions: **info@codersfarm.org**.

Domovoi is a home computer system that runs on your own hardware: your
music, videos and files in every room and on your phone, with voice and AI
when you want them. This policy covers the Domovoi Android app
(`com.domovoi.app`), from Google Play, from GitHub, or from your own
Domovoi server, and the Domovoi iPhone and iPad app (`com.domovoi.app`, from
the App Store). The sections below describe the Android app; the iPhone and
iPad app is described in its own section, "The iPhone and iPad app", which
says where it differs. The short version:

- **Coders Farm collects nothing from the app.** There is no account with
  us, no analytics, no advertising, no crash reporting and no tracking of
  any kind. The app never sends us anything unless you choose to email us
  a report (below).
- **What the app shares, it shares with your own Domovoi server**, on your
  home network, which you or your household run. We cannot see it. (The
  iPhone app can also reach your own house over Tor when you are away, and
  send things to a friend's house when you choose to: see "The iPhone and
  iPad app".)
- **Phone chats run on the phone** (Android; the iPhone app has no phone
  chat yet). A chat with "Domovoi on this phone" is answered by a model on the phone, and what you ask it and what it
  answers stay on the phone, with two exceptions you choose each time: a
  lookup you allow sends the words of that lookup to the service that
  answers it (see "Lookups you allow"), and a document, a photo of a
  letter or a draft you choose to hand to your home server goes to that
  server only (see "Documents, letters and drafts").

## What stays on the phone

The app keeps these in its private storage on the phone. Other apps can't
read it, it is left out of cloud backups and phone-to-phone transfers, and
uninstalling the app deletes it.

- **Settings**: the address of your Domovoi server, the theme, this phone's
  name, the person it is "listening as", the phone bar, and the servers you
  trusted with their identity keys.
- **The household pairing token**, sealed with a key in Android's Keystore
  that never leaves the phone (but see "save to device" for videos, below).
- **Phone chats**: the models (downloaded once, see below), the
  **conversations** (one file each, until you delete them; "clear all
  conversations" deletes every one), with what a lookup found (the titles
  and addresses of its sources) and the text read from a photo or a letter photo,
  the **documents** you attach and the **drafts** written in them (deleted
  with the chat), drafts you save to the phone's "Chat documents", and
  **reply reports** you save.
- **Your own search**, if you set one for lookups: the SearXNG address or
  the Brave Search key, sealed with a key in Android's Keystore.
- **Problem reports**: crashes and "not responding" closes of the app,
  kept so you can copy one if you want help. They are never sent anywhere.
- **Timer and reminder alarms** this phone mirrors from your server, with a
  reminder's words, so it can ring when the app is closed.
- **Room mode's** room key and settings, when you make the phone a room.
- **Audiobooks you save to the phone** and your place in them.
- **Phone backup's record**, if you turn it on: the folders you chose,
  and for each server a list of the files it has backed up there with
  their fingerprints (SHA-256), so nothing is sent twice, plus a summary
  of the last backup.

## The microphone

The app uses the microphone only for features you start, and Android shows
its microphone indicator whenever it is on.

- **Phone chats**: the microphone opens only when you tap the mic button,
  and closes when you stop talking, when you tap again, or when you leave
  the screen. The sound is turned into text **on the phone** and then
  discarded: audio is never saved and never sent anywhere. Only the text of
  your question is kept, as part of the conversation.
- **Chat with your server, and the intercom ("drop in")**: while you hold
  the mic or are in a call, the sound goes to **your Domovoi server** to be
  transcribed or to reach the other room.
- **Room mode** (a spare phone or tablet as a room speaker, which you turn
  on yourself after a screen that explains it): the microphone stays on to
  hear the wake word, on the phone. Only what is said **after** the wake
  word goes to your Domovoi server, like any Domovoi room. A notification
  that cannot be hidden stays while it listens, and "Stop listening" turns
  the microphone off.

**Voice ID** (recognising who in the household is speaking) is a feature
of your Domovoi server, not of the app. If your household turned it on,
your server may compare the speech it receives from the app with the voice
samples stored on that server. Nothing about voices is stored by the app
or sent to us.

## The camera

The camera is asked for only when you first use it, and you can always say
no. Room mode can scan the room code your dashboard shows: the camera opens
only when you press "Scan", the picture is read on the phone and never
stored or sent, and you can paste the code instead. In a phone chat you can
take a photo to ask about (see below); the photo is held in memory, not
saved.

## What phone chats read on the phone

A phone chat can answer questions about the phone itself, read on the
phone at the moment you ask and never sent anywhere (not to your Domovoi
server, not to us): what is playing, the battery, free space, whether you
are on Wi-Fi or mobile data, your next alarm, Do Not Disturb, the phone's
model and Android version, connected headphones, and the music, videos and
saved audiobooks on the phone. What it reads goes only into that
conversation, which stays in the app's private storage.

Three things need your permission, asked the first time you ask for them,
with the reason, and always optional:

- **Approximate location**, for "where am I" (the last location Android
  already has, shown as coordinates; never looked up online, never in the
  background). The app never asks for precise location, so a phone chat
  can't read the Wi-Fi network's name, and says so.
- **Contacts**, to call or text someone by name. Without it, you choose the
  person in your contacts app each time.
- **Calendar**, to read what is on this phone's calendar (and, only if
  you turn on calendar sharing, below, to send the calendars you pick to
  your Domovoi server).

Say no and the phone chat says it can't do that, and doesn't ask again;
you can change it in Android's settings for the app. Calls, texts, emails,
directions, calendar events, timers, alarms, links and sharing open the
app that does them (timers and alarms, the Clock app), after you tap or
say yes; you finish there. The app never reads your texts, call log or
notifications.

In a phone chat you can ask about a photo, on phones fast enough to read
one. The camera is asked for the first time you tap "take a photo";
choosing a photo uses Android's photo picker and needs no permission. The
photo is shrunk and read by the model on the phone, in memory: it isn't
saved to your gallery or the app's storage, it isn't sent anywhere (except
a letter you choose to have your home server read, below), and it is
discarded from memory once Domovoi has answered. The chat keeps a "photo"
mark, not the photo. Since 2026-10-22 the words read from the photo are
kept beside its answer in the phone's own chat storage, so you can ask
about it afterwards; they are deleted with the chat.

## Lookups you allow

A phone chat can look something up online, but only when you allow it.
Before anything goes to the internet, a card shows the exact words (or the
page address) and where they would go, and you choose **Allow once**,
**Allow in this chat** or **Not now**. "Always allow internet", in the
model settings, is off until you turn it on. Nothing goes to Coders Farm.

- **At home**, with your Domovoi server connected, the phone asks your
  server. A search first looks in the server's own manual and libraries,
  which stay in your house, with no card. Only if you allowed the lookup,
  and your server's own internet setting allows it, does the server go on
  to Wikipedia, Wikidata and the web through the search your household set
  up, or read the page you named. A server set to keep everything in the
  house refuses, and the phone does not go around it.
- **Away from home**, or when your server can't be reached, the phone
  itself sends the words to **Wikipedia** (en.wikipedia.org). If you chose
  "Use your own search" in the model settings, it sends them to Wikipedia
  first and then to your own SearXNG address or to **Brave Search** with
  your own key. The key is sent only to Brave. Those services see the
  words, the phone's internet address and the app's name and version, and
  treat them under their own policies. The phone sends no account,
  household token or cookie.
- **A page you name** (such as "what does this page say"), away from home,
  is fetched by the phone from that page's own site, with no cookies, and
  only its text is read (2 MB at most). The site sees the request like any
  visit. Pages must start with https://.

What comes back is read on the phone. The conversation keeps your question,
the answer, the titles and addresses of the sources, and whether the chat
may go online. It stays in the app's private storage until you delete the
chat.

## Documents, letters and drafts

Documents you attach or write in a phone chat stay in the app's private
storage, and are deleted with the chat. Three things can go to your own
Domovoi server, each only when you tap it:

- **"Ask the home server"**, for a PDF this phone can't read itself: the
  server reads its text in a temporary folder, sends the text back and
  keeps nothing.
- **"Use home server"** on a long summary: the document is deleted on the
  server as soon as it has been read; its text and the summary are held in
  the server's memory only until the phone has taken the summary. If the
  phone never comes back for it, the server forgets it after at most 24
  hours (10 minutes once it is done and no phone is watching), and a
  restart forgets it at once.
- **"A letter for the home server"**, on a phone that can't read photos
  itself: that one photo goes to your home server, is read there in memory
  and isn't kept there; only the text read from it comes back.

When you ask what a letter says, the text read from the photo is kept
beside the answer in that phone chat, so you can ask about it again; it is
deleted when you delete the chat. The photo itself is never kept.

**Send to home** on a draft puts that one file (Word or PDF) into your home
server's Documents, in the "From Chat" folder, where it stays like any
file there. Nothing else of the chat is sent.

## Photos, music, videos and files on the phone

When no server is connected, the app can play the music and videos on the
phone and show its photos and the folders you add, with the media
permissions Android asks you for. They are read on the phone and not sent
anywhere. A file goes to your Domovoi server only when you upload it there
yourself, or when phone backup, which you turn on, copies the folders you
chose (see "Phone backup" below). On Android 14 and later you can allow
only the photos and videos you select; the app then sees, shows and backs
up only those.

Music, podcasts and videos you save from your server with "save to device"
are handed to Android's download manager and land in the Downloads/Domovoi
folder, where other apps with media access can see them; they are not in
the app's private storage, and removing the app does not remove them. For a
saved video the download manager also keeps your household token in its
own private database until you remove that download from Android's list.
Music, podcast and audiobook saves carry no token. "Save to phone" for an
audiobook stays in the app's private storage.

## What goes to your Domovoi server

When you connect the app to a Domovoi server (at an address you give it,
or one it finds on your home network by asking the addresses there whether
they are a Domovoi server), it talks to that server and to nothing else of
ours. It sends what each feature needs: your chat messages and mic audio,
what you play and control, files you upload, the documents, letters,
drafts and lookups you hand to it, timers you set or cancel, this phone's
name, and the pairing token so the server knows the phone. Documents and
spreadsheets you edit in the app open in your server's own editor page
(the page and its fonts come from the server, and what you type, and the
edits of other household devices editing the same document, go to and
from the server only). In room
mode the phone also sends the room's health to the server: battery level,
whether it is charging, Wi-Fi signal and speed, memory, temperature and
whether the microphone is working.

**Your chats on the server are private to you.** A chat you start
with your home server (not "Domovoi on this phone") is kept on that server.
The phone or browser that started it shows it. A new chat you type while your
sign-in there is confirmed also shows on your other confirmed phones and
browsers (signing out stops it); older chats and ones made by voice stay where
they are. Other people's phones and browsers can't see it. The house's admins can read and delete
every chat on the server (so a parent can see a child's), and can share
one with the household; they can't write in yours. "Share with household"
on a chat shares it with every phone and browser in the house, and you can
turn it off again. To keep the server from storing the chat at all, chat
with Domovoi on this phone. So the server can tell your phone from the
others, it gives the app a device key the first time the app connects; the
app keeps it in the phone's secure storage and sends it with your chats.
The server keeps only a scrambled form (a hash) of it.

**Wake-word recordings, only if your household makes them.** When an admin
records clips for a wake word (Settings → Voice → Wake words), including
"Tune Domovoi to your household", a room in room mode sends those clips of
people saying the word to your Domovoi server. They stay there, and so does
the wake word trained from them: the server gives the trained word only to
your own rooms. Neither is ever sent to Coders Farm or anywhere else.
Domovoi's published "Domovoi" wake word, which your server downloads, is
trained on synthetic voices only and holds nobody's recordings.

**Your phone's calendars, only if you choose to share them.** Off unless
you turn on "Share this phone's calendars with the house" (Settings →
Household → Phone calendars) and pick calendars. Then the app sends
those calendars' events to your Domovoi server: each event's title, time
and place, and the calendar's name and colour, for the last 30 days and
the next 180, again soon after a change and when it is due to move on (a
snapshot the server already has is not sent again, except once a day).
An event marked private or confidential is sent as "busy", with its time
and no title or place; a link in a place (a meeting link, which can
carry its passcode) is sent as "online meeting"; an event you declined
is not sent; and a calendar named after an email address is sent as
"Main calendar". Each event also carries the code its calendar gives it
(its iCalendar UID, so an event two phones share is shown once). Never
the descriptions, guests, reminders or the account a calendar belongs
to, and never any calendar you didn't pick. The server shows them on the
household calendar, read-only: everyone in your household can see them,
and Domovoi can read them out in any room. Unpick a calendar or turn
sharing off and the app deletes the server's copy; if the server can't
be reached, it keeps trying while that server is the one the app is
connected to. Forgetting the server, or unpairing the phone from it,
deletes the copy first, and says so if it couldn't. If you take back the
app's calendar permission, sharing turns off and the copy is deleted the
same way. Uninstalling the app does not reach the server: turn sharing
off first, or ask whoever runs the server, who can remove a phone's
calendars in its dashboard. Either way the server deletes a phone's
calendars by itself after 7 days without an update from that phone, and
when its household token is replaced.

**Phone backup, only if you turn it on** (since 1.6.0). Off until you set
it up (Files, or the card on Home), and only on a phone that is paired
with your Domovoi server and belongs to a person in the household, never
on a shared screen or a phone in room mode. You choose the folders:
Camera and Screenshots, and any folder you pick with Android's folder
picker. The app then copies their files (photos, videos and anything else
in them) to **your Domovoi server only**, never to Coders Farm or anyone
else, one way, and only on your home Wi-Fi: the server refuses a backup
that comes from away. It runs when you start it or, if you turn that on,
every few hours on Wi-Fi at home when the battery isn't low. With each
file it sends the file's place inside the folder, its size, the time it
was last changed and its fingerprint (SHA-256), and asks the server first
which files it already has, so nothing is sent twice.

- **Where they are kept.** On your server, as files: photos and other
  files in its Pictures folder, videos in its Videos folder, each under
  "Phone backups", your name, this phone's name and the folder's name.
  They are stored as sent; your server makes thumbnails of photos, as it
  does for any picture in its folders. Each person has a backup limit
  (50 GB, or less on a server with little free space, unless an admin
  changes it).
- **Who sees them.** Everyone in your household: the backups show in
  Files and Photos on every phone and browser in the house, and the
  household's admins can change your limit. The screen says so before the
  first backup.
- **Deleting.** Deleting something on the phone never deletes it from
  the house, and stopping a folder keeps everything already backed up from
  it. What is backed up stays until someone removes it in Files. A file
  that changes on the phone (other than a photo, below) is backed up again,
  and the house keeps the earlier version beside it.
- **JPEG copies.** A HEIC or HEIF photo (the format many phones and
  iPhones use) is backed up as it is, and the phone also makes a JPEG copy
  of it and sends it beside it (`IMG_1.HEIC` and `IMG_1.jpg`), so every
  screen can show it. The copy is made on the phone, at most 4096 pixels
  on its long side, and keeps the photo's date, the camera's details and,
  when the photo has one, the place it was taken; nothing else of the
  photo's hidden data. Copies count toward your limit. A phone that can't
  read HEIC (Android 8, or one without a HEIC decoder) backs up the photo
  only, and says so.
- **Edits.** If you edit a photo on the phone and the edit is saved over
  the photo, the house keeps the photo as it was first backed up and gets
  the edit as a separate `-edited` copy beside it (a JPEG, when the phone
  can make one). A later edit replaces that copy, and undoing the edit
  removes it: this is the one file the phone ever replaces or removes on
  the house, and only the copy this phone's backup sent there itself,
  never an original, a JPEG copy, someone else's file or a file changed in
  Files. Only your latest edit counts toward your limit. An edit saved as
  a new photo is backed up like any other photo.
- **Where your photos were taken.** Since Android 10, Android hides from
  apps the place written in a photo unless the app holds the permission
  to read it (`ACCESS_MEDIA_LOCATION`). The first time you start a
  backup of Camera or Screenshots, the app explains this and asks ("Keep
  where your photos were taken?"); it's optional, and "Back up without
  places" backs up the photos without it. Allowed, your backed-up photos and their JPEG copies
  keep the place, as they have it on the phone, and it goes only to your
  Domovoi server. This permission reads only the place already written in
  your photos, never the phone's own location, and the app never uses it
  to find where you are.

**Uploading a photo into Pictures.** When you upload a HEIC or HEIF photo
from the phone into your server's Pictures folder yourself (Files, "Your
device", or Files' own upload), the phone sends the photo as it is and then
a JPEG copy of it beside it, made the same way as backup's copies. Uploads
into any other folder are sent as they are. Whether an uploaded photo, and
so its copy, keeps the place it was taken follows the same permission as
phone backup (Android's own file picker may leave the place out).

Your server is run by you or your household, on your own hardware; what it
keeps is described in its own documentation
(`docs/SECURITY_PRIVACY.md` in the Domovoi repository). Coders Farm has no
access to it.

Traffic to your server may be plain HTTP: the app allows that **only** to
addresses on your home network (private addresses such as 192.168.x.x,
and local names). Every address on the internet must use HTTPS. The same
rule holds for your own search address: http:// only for an address on
your home network, https:// for anything else.

## What your Domovoi server does with videos and scans

This part is about your Domovoi server and its dashboard, not the phone
app.

When you attach a video to a home-server chat in the dashboard (new in
1.4.0), the server watches the video once to answer questions about it: it
keeps a transcript of what was said and short descriptions of a few frames (shown
as what each frame "might show", a guess), on your server only, with that
chat, and deletes the video and every frame it took from it as soon as it
has finished (or the job is stopped). Deleting the chat deletes the
transcript and descriptions. Nothing of the video goes to Coders Farm or
anywhere else.

Scans (1.4.0). A page you scan with Domovoi is saved in your server's
Documents, as before, and the server then reads its words so it can tell
you what the letter says: printed text is read by a program on your
server (OCR), and a page it can't read well by your server's own picture
model. The words are kept on your server only, with the scan's record, so
you can ask about the letter later. Nothing of the scan or its words goes
to Coders Farm or anywhere else.

## What goes to the internet

The app contacts the internet only for these, each started by you:

- **Phone chat models and phone voices**: downloaded once, when you ask,
  over HTTPS from Hugging Face (the language model, the speech
  recognition and voice detection models, and the Piper voices), each file
  pinned to one exact version and checked against its fingerprint. Hugging
  Face sees the request like any download (your IP address); nothing about
  you or your conversations is sent.
- **Lookups you allow** (see "Lookups you allow"): away from home, the
  words of the lookup go to Wikipedia and, if you set one, your own
  search, or the address of a page you named goes to that page's site.
  Never without your allow.
- **Internet radio and other streams** your server lists: when you play
  one, the phone fetches it from the station's own server, like a browser
  would.
- **Links you open**, such as this policy, open in your browser.

The app does not check for updates by itself: Google Play updates it, or
your Domovoi server offers new versions.

## Reports about Domovoi's replies

If one of Domovoi's answers in the app's Chat is offensive, harmful or
wrong, whether the model on the phone or the one on your home server wrote
it, long-press it and choose **report this reply**. The report shows
exactly what it holds: your question before that reply, the reply, which
model wrote it, where (this phone or the home server) and when, the app's
version, and an optional note.

- **Save on this phone** keeps it in the app only (offered for the phone's
  own replies, listed under its model settings).
- **Email draft to Coders Farm** opens your email app with the report
  addressed to info@codersfarm.org (codersfarm@gmail.com in the first
  release, build 26101501). Nothing is sent until you press send in your
  email app. If you send it, we receive what the report shows plus what any
  email carries (your email address), and use it only to look into the
  reply and improve Domovoi. Ask us at the address you sent it to, or at
  info@codersfarm.org, to delete it.
- **Share as text** hands it to any app you choose.

## The iPhone and iPad app

The iPhone and iPad app follows the same rules: **Coders Farm collects
nothing from it**, and what it shares, it shares only with your own Domovoi
server (and, when you choose, a friend's house, see below). It has no analytics, advertising, crash-reporting or tracking
service, creates no account, and sends nothing to an AI company. Where it
differs from the Android app:

- **No phone chats.** This version has no on-device assistant: no model is
  downloaded, and there are no lookups from the phone. Chat is with your
  Domovoi server only, so the sections "What phone chats read on the
  phone", "Lookups you allow" and "Documents, letters and drafts" do not
  apply, and the app asks for no location or contacts access. (It asks
  for calendar access only for Phone calendars, below.)
- **What stays on the phone.** Settings (your server's address, this
  phone's name, the person it is "listening as", the phone bar, and the
  servers you trusted with their identity keys) are kept in the app's own
  storage. The household pairing token is kept in the iPhone's **Keychain**,
  for this device only: it is not synced to iCloud Keychain or moved to
  another phone. The app's private storage also holds the audiobooks you
  save to the phone and your place in them, the timer and reminder alarms it
  mirrors from your server (left out of backups), problem reports that
  iOS hands the app about its own crashes (left out of backups, never sent
  anywhere), and, if you turn on phone backup, its record: your choices,
  and for each server a list of what it has backed up there with the
  files' fingerprints (SHA-256), so nothing is sent twice (the list is left
  out of backups). Deleting the app deletes its storage.
- **The microphone** is used only for features you start, and iOS shows its
  microphone indicator whenever it is on. Holding the talk button in Chat,
  and the intercom ("drop in"), send the sound to **your Domovoi server** to
  be transcribed or to reach the other room. **Room mode** (a spare iPhone
  set up as a room, which you turn on yourself) listens for the wake word
  on the phone, only while Domovoi is open on its screen; the microphone is
  never started in the background. Only what is said after the wake word
  goes to your Domovoi server. The wake-word and voice-detection models come
  from your own server. Recordings are not kept by the app.
- **The camera** is used only to read the room code your dashboard shows
  when you set the phone up as a room. The picture is read on the phone and
  never stored or sent.
- **Photos.** With your permission (all photos or only those you choose),
  the app shows your photos and videos so you can play them, or send one to
  your house when you choose to. Saving a photo or video from your house
  into your photos asks for permission to add to them. Nothing is sent
  anywhere unless you send it, or turn on phone backup (below).
- **Files and folders.** Folders you pick with the Files picker are read on
  the phone, and sent to your server only if you send a file or add the
  folder to phone backup. Files you save from your server ("save to
  device") are handed to the share sheet, and go wherever you put them.
- **Local network.** iOS asks before the app looks for your Domovoi server
  on your Wi-Fi; it asks the addresses there whether they are a Domovoi
  server. Plain HTTP is allowed only to addresses on your home network, as
  on Android.
- **Phone calendars, only if you choose to share them.** Off unless you
  turn on "Share this phone's calendars with the house" (Settings →
  Household → Phone calendars); only then does iOS ask for calendar access,
  and the app only reads, never changes, your calendars. It reads the
  calendars you tick (Apple's Calendar and any accounts on the phone) and
  sends their events to **your Domovoi server only**, never to Coders Farm
  or anyone else: each event's title, time and place, and the calendar's
  name and colour, for the last 30 days and the next 180. Never
  descriptions, guests, alarms, web links in a place (an online meeting
  says "online meeting"), events you declined, or the account a calendar
  belongs to (a calendar named after an email address is sent as "Main
  calendar"). iOS doesn't tell apps which events are marked private, so
  pick only calendars you're happy to share. Everyone in your household
  can see them, and Domovoi can read them out in any room. The copy is
  sent again when you open the app and when a calendar changes while it is
  open; iOS doesn't let the app update it on a schedule in the background,
  and the server removes a phone's calendars after a week without one.
  So that only this phone can change them, the server gives it a key,
  kept in the iPhone's Keychain for this device only.
  Turn sharing off, take away calendar access in iOS Settings, or forget
  the server in the app, and the app deletes the server's copy (if the
  server no longer accepts the phone, ask whoever runs it). Uninstalling
  the app does not reach the server: turn sharing off first.
- **Phone backup, only if you turn it on.** Off until you set it up (Files,
  or the card on Home), and only on a phone that is paired with your
  Domovoi server and belongs to a person in the household, never on a
  shared screen or a phone in room mode. You choose what it copies: the
  photos and videos in your Photos app (all of them, or only those you let
  the app see), and any folders you add with the Files picker. It copies
  them to **your Domovoi server only**, never to Coders Farm or anyone
  else, one way, and only on your home Wi-Fi: the server refuses a backup
  that comes from away. A photo kept only in iCloud is first downloaded to
  the phone by iOS, from Apple, as the Photos app would. With each file the
  app sends its place in the backup, its size, its time and its
  fingerprint (SHA-256), and asks the server first which files it already
  has, so nothing is sent twice. Backup runs only while the app is open
  (when you start it, or when you open the app) or when iOS gives the app
  time in the background, which it decides itself (usually overnight, on
  the charger).
  - **Where they are kept, and who sees them.** On your server, as files:
    photos and other files in its Pictures folder, videos in its Videos
    folder, under "Phone backups", your name and this phone's name, as
    sent. Everyone in your household can see them, in Files and Photos on
    every phone and browser in the house, and the screen says so before
    the first backup. Each person has a backup limit, set on the server.
  - **Deleting.** Deleting something on the phone never deletes it from
    the house, and removing a folder keeps everything already backed up
    from it. What is backed up stays until someone removes it in Files. A
    file in an added folder that changes on the phone is backed up again,
    and the house keeps the earlier version beside it.
  - **JPEG copies.** A HEIC or HEIF photo, and an iPhone ProRAW photo, is
    backed up as it is, and the phone also makes a JPEG copy and sends it
    beside it (`IMG_1.HEIC` and `IMG_1.jpg`), so every screen can show it.
    The copy is made on the phone, at most 4096 pixels on its long side,
    and keeps the photo's date, the camera's details and, when the photo
    has one, the place it was taken; nothing else of the photo's hidden
    data. Copies count toward your limit. They are made reliably only
    while the app is open.
  - **Edits.** The original goes as it was taken. If you edit a photo in
    the Photos app, its latest edit goes beside it as a separate `-edited`
    copy (a JPEG, when the phone can make one). A later edit replaces that
    copy, and reverting the edit removes it: this is the one file the phone
    ever replaces or removes on the house, and only the copy this phone's
    backup sent there itself. Only your latest edit counts toward your
    limit.
  - **Where your photos were taken.** When you allow the app to see your
    photos, iOS gives it each photo's original file, with the place it was
    taken written in it when the photo has one. There is no separate
    permission for this on an iPhone, so backed-up photos, their JPEG
    copies and their edits keep the place, and it goes only to your
    Domovoi server. The app never uses the phone's own location.
- **Uploading a photo into Pictures.** When you send a photo into your
  server's Pictures folder yourself (Files, "Your device"), the phone sends
  the photo as it is, then beside it a JPEG copy of a HEIC, HEIF or ProRAW
  photo, made the same way as backup's copies, and the latest edit of a
  photo from your library that you've edited, as an `-edited` copy. It is a
  one-off: nothing is replaced later. Uploads into any other folder are
  sent as they are. A photo from your library keeps the place it was taken,
  as in backup.
- **Notifications** for timers and reminders are made on the phone; no
  push service is used.
- **Away from home (Tor).** When you are off your home network and have set
  up chat from away, the app reaches your own house over **Tor**, an
  encrypted network of relays run by volunteers. What you send is encrypted
  between the phone and your own server, so the relays carry it without
  being able to read it, and no server of ours is on the way. Tor runs only
  while the away screen is open. Chat from away and calls from away go only
  to your own house.
- **Calls.** The sound of a call goes directly between the phone and your
  own house. To connect, the phone asks a **public STUN server** (one from
  the list your house gave it, and only if your house allows outside
  lookups) for the phone's own public internet address. What it sends is the
  phone's address, from which the server learns that address and nothing
  more: no sound, no name, no account. Calls use the audio background mode,
  so an answered call goes on when the phone is locked.
- **Friend houses.** If your household's admin has made friends with
  another Domovoi house, the app can message that house and send it lists,
  photos and files, and show what it sends you. Only what you choose to send
  goes, only to your friends' houses, and they go from your house to theirs.
  We are not part of it and receive none of it.
- **What goes to the internet:** internet radio and other streams your
  server lists, fetched from their own servers when you play them, and
  links you open, in your browser. The only other things that leave your
  house are the Tor and STUN traffic described above. The App Store updates
  the app.
- **Reports about Domovoi's replies.** A reply in Chat can be reported from
  its menu. The report shows exactly what it holds, and you choose to email
  it to info@codersfarm.org from your own email app or to share it as text.
  Nothing is sent until you send it.

## Children

Domovoi is a household app and is not directed at children. We do not
knowingly collect anything from anyone, of any age.

## Changes

If this policy changes, the new version will be published at the same
address with a new date, and the app's store listing will link to it.
