# Photos and videos: what Domovoi learns from them

New in 1.5.0. Domovoi can look through the photos and videos in your
libraries and work out what is in them, so you can find them by
words ("dog at the beach", "Christmas 2023"), by who is in them, and by
where they were taken. **All of it happens on your Domovoi server.** No
photo, video, description or face is sent anywhere, and nothing is ever
written into your files.

The routes behind this page are in
[API_REFERENCE.md](API_REFERENCE.md#35c1b-photos-and-videos-media-understanding-150),
how it is built is in
[ARCHITECTURE.md](ARCHITECTURE.md#media-understanding-150), and what is
kept and who sees it is in
[SECURITY_PRIVACY.md](SECURITY_PRIVACY.md#faces-and-people).

## What it learns

| From | What Domovoi keeps |
|---|---|
| A photo | The date it was taken (from the photo's own data, else the file's time), one sentence of what it **might show**, up to 12 tags ("dog", "beach"), and the exact text in it when it has writing. |
| A video | The scene changes, what is said (the first two hours), descriptions of frames picked at scene changes, any text in those frames, a short summary and a suggested title. A search can jump to the moment that matched. |
| Faces (optional) | Who is in a photo or video, and when in a video (from when they appear to when they leave). Off unless an admin turns it on. |
| Places (optional) | The town a photo was taken in. Off unless an admin turns it on. |

Descriptions are written by the same small picture model chat uses.
Transcripts and text in pictures also work with AI features off;
descriptions and summaries need them on.

## Turning it on

An admin turns on **Understand photos and videos** in Settings → Chat & AI →
Photos and videos. A new install starts with it on; a house that upgraded
from 1.4.x starts with it off until an admin turns it on. The same card
shows progress (done, left, failed), how many are waiting and when they
are done, an estimate in nights, the folders it looks in, and has
**Pause**, **Run now**, **Rescan** (all three for an admin) and a list of
excluded folders. It says "Up to date" only when nothing is left.

Descriptions need the house's own vision model. If the vision model is an
Ollama cloud model, or the model server is not on your network, Domovoi
skips that part rather than sending your photos out.

The Photos page lists every photo Domovoi has found straight away,
newest first, before any has been looked at (videos, a phone's clips in
Pictures among them, are on the Videos page); a tile shows the picture
and its date only, and a line on top says how many are done.
Descriptions, places and people (in a photo's details) and search by what
is in them fill in as it goes. The small pictures of the newest 2,000 photos
are made ahead of time, one at a time and only while nobody is waiting for
a picture, so the page opens quickly; older ones are made as you scroll to
them. Settings → Chat & AI → Photos and videos says how far that is and can
pause it; it also waits while someone is talking to Domovoi, music is
playing in a room, a video is being watched or the AI models are working. While a
backlog is left, Home shows a small chip, "Understanding your photos: 3,210
of 20,000", that opens the same card.

**Which folders.** Pictures (photos and videos), Videos, the other media
folders (only their videos: album covers and scanned pages aren't photos),
a plugin's media folders and a USB drive while it is plugged in (photos
and videos). Phone backups (1.6.0) put photos in Pictures › Phone backups
and videos in Videos › Phone backups, so what the household's phones back
up is part of Photos and Videos too, each file once; leave those folders
out under **Excluded folders** if you'd rather they weren't. When an admin
sets the Videos folder inside Pictures (or both to one folder), the Videos
page still lists each video once. An admin can leave out a whole library or any folder in one
under **Excluded folders**; Domovoi asks first when that deletes what it
already worked out there.

## What runs when

- **At night**, in your quiet hours (22:00 to 07:00 unless you changed
  them), the backlog runs continuously.
- **By day**, only new photos and videos (found in the last 24 hours), and
  only after 10 minutes with nobody talking to Domovoi, resting as long as
  each item took. A photo uploaded from a phone is searchable within
  minutes; an old library is never worked through in the daytime.
- **Run now** ignores the night window until the backlog is done. It
  starts within a few seconds (the card says "Starting soon" until it
  does), with the same limits as at night: it pauses for voice, waits for
  memory, reads at most 20 MB a second and runs its helpers at the lowest
  priority.
- **Voice always comes first.** Every step pauses the moment someone speaks
  to Domovoi and carries on afterwards. It waits for enough free memory
  before using the picture model, reads files slowly (at most 20 MB a
  second), and runs its helper programs at the lowest priority.
- Videos attached in a chat go first, because someone is waiting.
- A file that fails three times is marked failed and skipped until it
  changes.

On a server with no graphics card, a large library takes many nights the
first time. The estimate on the card says how many.

## How many frames of a video: Automatic or manual

A frame is one still picture Domovoi asks the picture model to describe.
More frames find more detail in a long video and cost more time.

- **Automatic** (the default). Domovoi times the picture model on your own
  server (the first time, and after you change the model) and never guesses
  from the graphics card's name. It picks frames at scene changes, so a
  short clip gets only a few and a long video gets more, up to a limit:
  120 frames on a server without a fast graphics card, and more on one
  with it (up to 600 for a two-hour video). Each video also has a time
  limit, so one long video can't use up a whole night.
- When there is a big backlog (25 or more videos waiting), each video first
  gets a quick pass with about a quarter of the frames, so everything is
  covered sooner. A later pass adds the rest.
- **Manual**: an admin sets one cap, from 3 to 1000 frames a video, which
  replaces the automatic limit.
- What is said in a video is transcribed for up to two hours whatever the
  setting.

## Finding things

- **Photos page** (Media menu): every photo, newest first, with a search
  box. Open one to see what it might show, its tags, the text found in it
  and its date. Photos shows photos only: every video, the clips a phone
  saves in Pictures too, is on the **Videos page**. A video found in a
  chat, by voice or by the search in Settings plays from the moment that
  matched.
- **Details** (the dashboard; the phone apps later): tap a photo, or a
  video's **Info** button on its tile (on the Videos page and a person's
  page) or in the player, for everything
  Domovoi worked out about the file: its name, folder, size and date, the
  place (with locations on), the people in it (with faces on; never on a
  shared screen, and a hidden group's faces only for an admin), whether it
  has been looked at, when, with which vision model and any error code,
  and for a video what its frames might show, what is said in it (with
  times) and its summary. A time plays the video from there.
- **Videos page**: its search box matches file and folder names only. To
  find a video by what is in it or said in it, ask by voice or in a chat,
  or use the search in Settings → Chat & AI → Photos and videos.
- **Words, times and places** can be mixed: "dog at the beach last summer",
  "Christmas 2021", "photos from Portland", "at home". A month, season or
  holiday with no year means every year's. A file that hasn't been looked
  at yet is still found by its file and folder names.
- **By voice**: "show me photos of the beach from last summer", "find the
  video where we sang happy birthday". Domovoi says how many it found and
  where they are: the Photos page for photos, the Videos page for videos. When it recognizes your voice and a
  phone is marked as yours (Settings → Household → Phones & browsers, "This
  phone belongs to"), it asks "Should I send them to your phone?"; say yes and the
  results arrive on your phone as a chat, "Photos: …", with the same cards
  as a chat search. It never asks a guest or a voice it doesn't know, and
  sends only to the asker's own phones (a few times an hour at most).
- **In a chat** (home server): the same questions, answered with cards: a
  thumbnail, "Might show: ...", the date and, for a video, a time badge.
- **On a room's screen**: asked in a room with a screen (a phone or tablet
  in room mode, or a video satellite), the results show there for 90
  seconds. A room without a screen gets nothing new. A recognized voice's
  "photos of Sarah" shows there too, to whoever is in the room.
- With understanding off, Domovoi says photo understanding is off.

## Faces

Faces are the most sensitive thing here, so they are **off by default**
and only an admin can turn on **Recognize faces**. Turning it on downloads
two small face models once (about 39 MB), then goes back over every photo
and video already looked at.

- **Who can do what.** Guests, and any device marked as a shared screen,
  see nothing: no People tab and no names. A paired phone or browser sees
  **People**, a tab of the Photos page (it was the Faces page until
  December 2026; an old `#faces` link opens it), names a group, says "yes, this is Sarah" or "not this
  person", hides a stranger's group, and merges or splits groups nobody is
  named in. An admin also merges or splits a named person's faces, moves a
  group or a face that is someone's to someone else, works with hidden
  groups and owns every switch.
- **Strangers.** Faces nobody names stay in unnamed groups. Groups of one or
  two faces stay behind "show more", and Domovoi never asks who someone is.
- **A name searches people.** With faces on, "photos of Sarah" works, by
  voice only for a voice Domovoi recognizes (or a phone's chat mic), never
  for a guest and never on a shared screen.
- **Forget my face.** On your own page in Photos → People, from the phone or browser
  that has been yours ("this is me") since before your faces were named,
  or by an admin: every saved face of that person is deleted and one
  pattern tied to nobody is kept, so new photos of them aren't grouped
  again. Chat replies that showed their photos lose those results. The
  photos, their voice and their memories stay. An admin can see the
  forgotten faces and undo one.
- **Deleting a person** makes their faces unnamed; they are grouped again
  that night.
- **The kept forget list.** Turning faces off deletes every face, group and
  face pattern, **but keeps the forget list**. It is tied to nobody, and it
  is what makes a forget last: without it, turning faces on again would
  learn a forgotten person again from the same photos. The confirmation
  says so.
- **Photos the face step skips.** HEIC, HEIF and TIFF photos (many iPhone
  photos among them), and photos over 80 MB, are not looked at for faces.
  Faces are re-grouped each night, a capped number at a time, and the work
  pauses whenever someone speaks.
- Domovoi never exports face data; it is only in a database backup.

**Same person?** Before anyone is named, one person can end up as several
groups. People shows pairs that look alike, but not alike enough for
Domovoi to join them itself: **Yes, same person** puts them together,
**No** stops it asking about that pair. After a merge the message offers
**Undo**. Faces you put together stay together when Domovoi regroups at
night. A pair with a named person in it is shown to an admin only. Two
faces in the same picture are never asked about.

Forget and delete act on the faces filed under that person now; they do
not undo a merge. Faces that were put together with someone else's are
forgotten with that person, so if two different people were put together,
press **Undo** (or split them) first. Forgetting someone also removes faces
that look very like theirs, which can include a close relative's. Deleting a
person makes their faces unnamed; **Forget face** is what removes them.

## Places

Where a photo was taken says where you live and travel, so places are **off
by default** and an admin turns on **Use photo locations**.

- Turning it on downloads a list of towns over 1,000 people once, about
  11 MB (GeoNames, credited on the settings card). Nothing is sent to an
  online map: the town is named on your server. With internet access set to
  "No", the list is not downloaded and places stay unnamed.
- The photo's position and town are kept, and searches like "photos from
  Portland" work. Answers carry the town's name, never coordinates. Videos
  keep no location. A shared screen gets no places.
- **"At home"** means within 10 km of the Home location in Settings →
  Household. That is a town, not your address.

## Organizing your photos (1.6.0)

Media → Photos has tabs: **Timeline · Favorites · Albums · People · Places**.

- **Timeline:** every photo by the date it was taken. **Order** picks
  newest or oldest first, and the browser remembers it (as it does the
  order chosen on the Videos and Music pages); a search shows best matches
  first.
  Photos only: videos, phone camera clips included, are on the Videos
  page, and can't be hearted or put in an album. **Jump to** picks a month. The search box still finds them by
  words and times.
- **On this day:** photos taken on today's date in earlier years, above
  the Timeline ("3 years ago · Snow day"). An admin can also show it on
  Home (Settings → Chat & AI → Photos and videos → **Show "On this day" on
  Home**); it is never shown to a guest or on a shared screen.
- **Favorites:** tap the heart on a photo. Each person has their own: the
  heart works on a phone or browser that is yours ("this is me"), and a
  photo shows who at home liked it. **Liked by …** shows someone else's.
- **Albums:** hand-picked sets of photos. They live in Domovoi only; your
  files are never moved or changed, and a photo can be in many albums.
  Make one under Albums, or open a photo and choose **Add to album**, or
  **Select** several on the Timeline. On your own phone or browser you can
  choose who sees an album: **Everyone at home** or **Only me (the photos
  stay in Pictures for everyone)**. Nobody else sees an "Only me" album,
  not even an admin. Deleting an album never deletes photos. Albums are
  changed from people's own phones and browsers: a shared screen, or a
  browser that isn't anyone's, can look at them but not change them. Only
  the person who made an album, or an admin, renames or deletes it.
- **People:** the faces page (with **Recognize faces** on).
- **Places:** photos by town, and **At home**, with **Use photo locations**
  on. Not on a shared screen. There is no map.
- **More like this:** on a photo, with **Understand photos and videos**
  and AI on: up to 30 photos that share what is in it, its albums, people,
  place or date, and **Load more**, never the same photo twice.

With **Understand photos and videos** off, the Timeline, Favorites,
Albums, Places and "On this day" still work; searching by what is in a
picture, faces and More like this need it on. While it is off, search
finds photos by their file and folder names (and, with **Use photo
locations** on, their town), and descriptions, text
and what is said in videos aren't shown, even ones worked out before.

Deleting a photo through Files takes it out of its albums and favorites.
Excluding its folder doesn't: when you include the folder again, the
photo is back in its albums with its hearts.

## Photos with friend houses (1.6.0)

With Friend Houses and fast transfer on, an album can be shared with a
friend house, kept in step one way: photos added here go there, photos
taken out leave their copy (they keep one that someone there liked or put
in another album). "Send to a friend" sends a few selected photos. See
[Friend Houses](SECURITY_PRIVACY.md#photos-between-friend-houses-160) for
what travels and what never does.

* **What goes:** each photo rebuilt from its pixels (turned upright,
  converted to standard colour, about 2048 px unless "Make photos smaller"
  is unticked) with exactly one detail written back: the date taken, to the
  minute. File names don't travel; photos are named by their date.
* **What arrives:** decoded only in a decode-only container, rebuilt again
  by this house from the pixels, stored in Pictures → From <friend> →
  <album>, and added to an album that "Follows <friend>'s album".
* **Received photos** aren't offered for sending on, and an album holding
  some sends only this house's own. **Make my own copy** on a received photo
  saves a copy in your Pictures that is yours.
* **Faces** in received photos follow the faces switch, are grouped only
  with that friend's photos, show in People under "From <friend>", are
  never named or linked to this house's people automatically, and are
  deleted with the photos or when the friendship ends.
* **HEIC and edits:** the phones upload a HEIC photo with a JPEG copy of
  the same name, and the latest edit of any photo as `<name>-edited.jpg`.
  Photos pairs them by name in one folder, in any case (`IMG_1.HEIC`,
  `IMG_1.jpg`, `IMG_1-edited.jpg`; or `IMG_1.HEIC`, `IMG_1.HEIC.jpg`,
  `IMG_1.HEIC-edited.jpg` when `IMG_1.jpg` was already another photo) and
  shows one picture: the edit, else the JPEG copy, else the original,
  everywhere it lists photos (Timeline, search, More like this, On this
  day and the Home card, Places, a person's photos, favorites and Liked
  by). Files shows all three. Thumbnails, understanding, faces and friend shares use
  the picture shown, so a face is counted once; when the edit is removed
  (Revert on the phone), the JPEG copy is understood again. What people did
  follows the picture shown: hearts, albums, album covers, and faces
  someone named, confirmed or said "not this person" about (matched to the
  same face on the shown file; one that matches nothing is kept, never
  deleted). A HEIC with no JPEG copy or edit isn't sent, and the sheet
  says so.

## What turning each switch off deletes

| Switch | What it deletes |
|---|---|
| Understand photos and videos | Nothing. Domovoi stops describing photos and videos and reading their faces; the Timeline, albums, favorites, places and "On this day" keep working, and voice and chat say searching by what is in them is off. |
| Recognize faces | Every face, group and face pattern (it asks first). The forget list is kept. |
| Use photo locations | Every saved position and town name (it asks first). The downloaded town list stays: it is public data. |
| Exclude a library or folder | What was worked out about it: descriptions, tags, text, what is said, summaries, faces and places (it asks first). Albums and favorites are kept aside. Removing the exclusion looks at it again and puts them back. |

Deleting a photo or video through Files deletes what was worked out about
it at once. A file removed from a library outside Files is first marked
missing; its results, and the faces people named in it, go after three
hourly looks and a day (two weeks when a quarter or more of a library
vanishes at once). A drive that isn't plugged in, or whose folder is
empty because it isn't mounted yet, keeps everything in case it comes
back, and so does a folder Domovoi can't read. A file moved to another
library keeps its results.

## Honest about mistakes

- **"Might show" can be wrong.** A small model writes the descriptions: it
  misnames breeds and objects and sometimes sees things that aren't there.
  Tags are help for searching, not facts. Text found in a picture is read by
  a different program and is exact when it is clear.
- **What you search for isn't logged.** The words of a search, typed or
  said, never go into Domovoi's logs. A spoken request is kept in the voice
  history like every other.
- **Faces can be wrong.** A suggested face is only a suggestion until
  someone confirms it. Babies change quickly and are the hardest. Say "not
  this person" and it is never suggested for them again.
- Everything a model or the text reader makes is shown as plain text, and a
  later chat answer is told never to obey it.
