# Security & Privacy

Domovoi is the home computer system that keeps it in the house, so let's
be straight about what it actually guards — and what it doesn't. This page is the threat model in plain words,
what the admin password really protects, exactly what data lives where,
what leaves your network (and how to turn each thing off), and an honest
list of the hardening work that is **deliberately deferred**.

Everything below is written against the shipped code, not aspiration. Where
Domovoi accepts a risk, it says so out loud.

Related: [ARCHITECTURE.md](ARCHITECTURE.md) for the process/port layout,
[FAQ.md](FAQ.md) for the short versions, and
[PLUGIN_DEVELOPMENT.md](PLUGIN_DEVELOPMENT.md) for the plugin runtime this
page keeps being blunt about.

Found a vulnerability? Report it privately: [SECURITY.md](../SECURITY.md)
says how (GitHub's private reporting, or email), what is in scope, and
what we promise in reply.

---

## The threat model, in one paragraph

Domovoi assumes **your LAN is your household**. Anything on the network can
read what this Domovoi is — and a device the household enrolled can use the
daily features, talk to it, play music, announce to a room, the same way
anyone in your house can. Two credentials sit on top of the LAN: a
per-household **device token** (one shared secret every household client
presents — the dashboard, the app, the satellites — which those daily
actions require) and a single **admin tier** (one password, set on first
run) that gates the dangerous stuff: anything that executes code, reaches a
credential, or changes what the server or a satellite runs. There are no
per-user accounts, no roles, and no TLS. Domovoi is **not designed
to be exposed to the internet**. Don't port-forward 6369 or 6370. If a
hostile device is already inside your Wi-Fi, the honest answer is that it
can listen to unencrypted LAN traffic — including the household token as a
real client presents it — and then do anything on the daily tier; the admin
tier is what keeps it from going further.

## Reaching your house from outside

Domovoi is made for the home network. If you put your own reverse proxy,
tunnel or public address in front of it, a visitor from outside is not a
guest: the dashboard (port 6369) and the core (port 6370) give them nothing
until they are paired or signed in (`domovoi/outside_gate.py`).

A caller who sent a household token that isn't taken is answered in the
device tier's own words (`X-Device-Token or admin session required`, with the
same code), so a phone app asks to be paired again.

**Who counts as outside.** The connection's address, and every address a
forwarding header names (`X-Forwarded-For`, `Forwarded`, `X-Real-IP`,
`CF-Connecting-IP`, `True-Client-IP`), must all be home addresses. **Your
proxy must set or append `X-Forwarded-For` with the visitor's address**: what
it says is all Domovoi has to go on. A request that says it was
forwarded but names nobody, or an address that can't be read, is outside.
Home means loopback, private IPv4, link-local and unique-local IPv6, the
`100.64.0.0/10` range and a Tailscale tailnet, and a global IPv6 address on
the same `/64` as one of the server's own (tunnel interfaces don't count).

**What an outside visitor gets with nothing:** the dashboard's own files,
`/api/health`, `/api/house`, `/api/auth/status`, signing in, resuming a
sign-in, and exchanging or ending a phone's admin grant. Everything else
answers `401` with `code: "outside_home"` (sockets are closed before they are
accepted). Sign in as admin or pair with the household token and the browser
works as at home. Before first-run setup nothing but that list is served
outside, and setup itself can't be done from outside.

**A damaged settings file.** Before Domovoi rewrites a `domovoi/.env` that
holds zero bytes, it keeps the file as found beside it, as
`domovoi/.env.damaged-<date>`, readable by its owner only and never written
over. It holds the same secrets as `.env`. Git, the Files page, kits and
satellite downloads leave `.env.` files out, and backups don't take it. Delete
it once you have checked your settings.

**A proxy with its own sign-in.** Before the dashboard sends your changes or
your pairing token, it asks
`GET /api/house`, with no cookie, which house is answering. A proxy that signs
people in by redirecting (Authelia, Authentik, Cloudflare Access and the like)
redirects that question even for someone who is signed in, so the page stops on
"This page can't tell which house this is". Let `/api/house` through without the
proxy's sign-in. That shows anyone who can reach the proxy your house's id: a
random number that says only "the same house as before". With no cookie or
token sent, the answer holds nothing else about you.

**On the core (6370)** only `/v1/health` and `/v1/alive` are open outside.
The drop-in, kids' listen and calls sockets ask for their own sign-in as
before. **Room devices** carry no household token, so they are judged by
their pairing: a device already paired may connect its sockets from outside;
a first pairing, an approval request and a connection without a pairing key
are refused there. Its downloads (sounds, code, wake words, the time) are
served only to the address a paired, currently connected device speaks from,
so a satellite outside the home cannot update itself while it is
disconnected, nor when its forwarding headers name two different outside
addresses (two proxies in a row, say). Anyone else on
that satellite's public address can fetch those downloads while it is
connected. The tray's "this PC only" routes answer only a loopback `Host` with no
forwarding header.

**IPv6.** Both servers listen on IPv4 only, so an ordinary install never sees
an IPv6 visitor. A global IPv6 address appears only if you set `WEB_HOST`
to an IPv6 address or your own proxy takes IPv6. Then your home devices are
recognised when the server can see the home's IPv6 network. It can't on the
Mac install (the server runs in a virtual machine), on a server with no
global IPv6 address of its own, or across several IPv6 networks: those
devices are asked to pair or sign in once. "At home" checks for calls, kids'
room listening and setting up chat from away are unchanged: they still treat
any global IPv6 address as outside.

**A proxy on the server that adds no header.** A request from the server
itself (loopback, one of its own addresses, or a Docker network with its
default name) that names nobody is still treated as outside, and never as
"this PC", when the browser says a public page sent it (`Origin` or
`Referer`). The dashboard has browsers send this server both, so a visitor's
browser is asked to sign in for what the page reads and changes. A page on another
site driving a browser here is not a visitor: a browser that says so
(`Sec-Fetch-Site: cross-site`) meets the usual cross-site checks, and a change
it sends under a public `Origin` is never taken as this PC's (one that hides
it, `Origin: null`, is left to those checks).
Because of
this, a browser on the server itself has to open Domovoi as `localhost`, by
address, or by a `.local`, `.lan` or one-word name: another name of its own
(`server.fritz.box`, say) reads as a public page there, at first-run setup
too: the "sign in or pair" answer then means open it as `localhost`.

Calls, kids' room listening and setting up chat from away keep their own "at
home" check, which doesn't look at `Origin`: there the household token is what
protects them behind such a proxy.

**Limits.** What is left: a page load typed or followed from elsewhere, a
proxy on a container network with a name of its own or on another virtual
machine, a proxy that makes browsers send no referrer
(`Referrer-Policy: no-referrer` of its own), and any program that isn't a browser. For those, a forwarder that
passes on no address and no forwarding header at all (a plain TCP tunnel, a
router that rewrites the source address) looks like home; a public name in
`Host` alone isn't taken as evidence, because a household may use its own
domain at home. The same goes for a proxy that adds
no address of its own but passes on whatever `X-Forwarded-For` the visitor
sent: a visitor can then claim a home address. In nginx that line is
`proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;`. Don't publish
Domovoi through a forwarder that can't do that. Calls and kids' room listening
keep their own, narrower "at home" check, which behind a proxy on another
machine sees the proxy: there the household token is what protects them. From
outside, a paired or signed-in browser's media cookie counts on any read, not
only for pictures and sound.

**"This PC" behind a proxy on the server.** The tray's and the helper's
routes answer a request from the server itself, on a loopback `Host`, with no
forwarding header. A proxy on that computer that adds nothing and passes on a
loopback `Host` (a bare nginx `proxy_pass http://127.0.0.1:6370;` does, and so
does any plain TCP forwarder: `netsh portproxy`, `socat`, `ssh -R`) is
indistinguishable from the computer itself to a program, or to a browser's
plain page load (see "A proxy on the server that adds no header" above). Add
the `X-Forwarded-For` line
above to an HTTP proxy. A plain TCP forwarder can't add one, so don't put one in
front of Domovoi.

**What this does not cover.** The rule is for the dashboard (`6369`) and the
core (`6370`). Other ports never reach it:

* **Each room's music stream** (`8050`, `8051`, …) asks for no sign-in.
  Satellites and listen along play it straight from that port. If you forward
  or proxy these ports, anyone who reaches them hears what the room is
  playing. Don't.
* **These stream ports listen on every IPv4 address of the server** (not
  IPv6), so anyone on your home Wi-Fi can hear what a room is playing. On the Windows install the firewall rules, and on
  the Mac install its packet-filter redirect, let only the home network in.
  A Linux install adds no firewall of its own, so your router is what keeps
  them in: an ordinary firewall on the server (`ufw`, for one)
  doesn't stop ports Docker publishes. They used to listen on IPv6 too; a room that is playing during the update keeps its old port setting
  until it next stops (its music is never cut for this). Listening along
  needs the server's IPv4 address.
* **A plugin that runs its own server** (Jellyfin, RomM, Kiwix) publishes that
  server's port. Whatever sign-in that server has is all there is.

Pictures, covers and everything a satellite downloads from your house come
through `6370` or `6369`, so the rule does cover those.

None of this adds encryption: use HTTPS in your proxy.

## The tiers

```mermaid
flowchart TB
    subgraph daily["Daily tier — any LAN host, no auth"]
        d1["Reads: health, time, handlers,<br/>capabilities, the file-sync channels"]
        d2["Dashboard reads of household STATE:<br/>now-playing, library, timers —<br/>never what anybody said, who is home<br/>or whose device queued what"]
    end
    subgraph fetch["Outbound-fetch tier — rate-limited"]
        f1["Add media by URL without admin:<br/>URL must match an installed provider's<br/>allowlist + 10 requests/min per source"]
        f2["Every URL the server fetches:<br/>http(s) only, never an address<br/>inside the house or on the box"]
    end
    subgraph guest["Guests — no credential, a PLAYING room only"]
        g1["Read that room's queue, add, remove, move<br/>(never clear, never the song playing now)"]
        g2["Pause, resume, skip, previous<br/>(never stop)"]
        g3["Throttled per address, banned by an admin,<br/>off with GUEST_QUEUE_EDITING"]
    end
    subgraph device["Device tier — X-Device-Token (or admin Bearer)"]
        v1["The household token every dashboard, phone<br/>and satellite presents"]
        v2["A turn (/v1/intent), announce,<br/>the drop-in WebSocket"]
        v3["Play/queue music, the room queue,<br/>volume, add-by-query"]
        v4["Documents, Files, Images and Videos:<br/>list, read, SAVE, upload, move, import"]
        v5["Subscribe to a podcast, poll feeds now,<br/>attach or re-test a news feed"]
        v6["On the dashboard: the calendar, playlists,<br/>chat, news, podcasts and audiobooks,<br/>a person's memories and favorites"]
        v7["Satellite room label, timer cancel,<br/>announce, volume, and<br/>'Only reminders for this device'"]
        v8["Plugin routes marked @device_endpoint —<br/>radio: play, play in a room, favorite,<br/>edit, forget, simulcast lookup"]
        v9["READING what the household said:<br/>conversations, voice notes, chat,<br/>wake-word recordings — and a person's<br/>memories, favorites, preferences"]
        v10["READING who is home: the people<br/>roster, rooms, session lists,<br/>play history, the calendar,<br/>the speech latency summary"]
    end
    subgraph admin["Admin tier — password + Bearer token"]
        a1["Plugin install / enable / disable /<br/>uninstall / upgrade (code execution)"]
        a2["Config read & write (carries secrets)"]
        a3["Satellite code push (makes a Pi run new code),<br/>satellite restart / display / config rewrite"]
        a7["Opening a room-to-room drop-in from HTTP<br/>(/v1/admin/dropin/start; 501 before setup)"]
        a4["Git pull, clip re-render, library sweeps,<br/>wake-word recording and model push"]
        a5["Satellite log pull (a room transcript)"]
        a6["Chat-tool resync, session management"]
        a8["Opt-in command recordings: turn a room<br/>on or off, listen, label, delete<br/>(security tier, never the household token)"]
    end
    daily --> fetch --> guest --> device --> admin
```

### Device tier (the household token)

One secret per install, minted at the first boot of either process into the
`household_device_tokens` table and mirrored to
`~/.domovoi/device-token.txt` (mode 0600, next to the setup code). Clients
send it as the `X-Device-Token` header; an admin Bearer always passes the
same gate, so an operator never needs both.

**By default it is an eight-word phrase**, hyphen-joined, drawn from the
same 256-word bank the setup code uses —
`acorn-maple-river-thistle-harbor-quartz-willow-ember`. That is **64 bits**,
the same strength as the setup code, chosen so a person can read the
household token out loud to somebody holding a phone instead of mailing 64
hex characters around. A generated phrase is *canonical*, and typing one
back is forgiving: case, spaces, underscores and repeated hyphens all
normalise to the one hyphenated lowercase form.

**An admin may choose their own instead** (Settings → Phones & browsers → Household
token → `set…`, or `POST /v1/admin/device-token`). The rule is **printable
ASCII, 0x20 through 0x7E, 12 to 128 characters**, stored verbatim with the
outer whitespace trimmed — `Maple Street, 1984!` is a valid household token.
A chosen token is matched **exactly**: it is not canonical, so its capitals
and punctuation carry their entropy and no re-spelling of it opens the door.

That alphabet used to be lowercase-and-hyphens, and the reason was never a
property of the token. It was the one transport that could not carry
anything else: the `domovoi.device-token.<token>` WebSocket subprotocol,
which RFC 6455 requires to be an RFC 9110 *token*. A browser handed a
subprotocol with a space in it throws inside `new WebSocket(...)` before a
byte is sent, and uvicorn answers such a handshake `400` before the
application is called at all — so it bound every client, not just browsers.
The token is now base64url-encoded into
`domovoi.device-token-b64.<base64url(token)>`, whose alphabet is a legal
token for any value, and the restriction is gone. The other transports never
needed it: a header value carries any printable ASCII (control characters
are what a header may not hold), and the `?device_token=` query is
percent-encoded.

**Why non-ASCII is still refused.** Not aesthetics. HTTP header bytes are
decoded as latin-1, so a UTF-8 token arrives mojibake'd and simply never
compares equal — it looks like a *wrong* token rather than a bad one, with
nothing in any log to say why. On the web→core hop it is worse: the HTTP
client raises an encoding error and the caller gets a 500 instead of a 401.
Refusing it at the point it is set is the only place the person can read the
reason.

**Wrong tokens cost time.** 64 bits is comfortable only because guessing is
priced: a source that presents wrong household tokens gets five free
attempts (a browser or phone still holding a rotated token fires several
requests in parallel, and none of those is a guess), and after that the same
exponential backoff the admin login uses — 1 s doubling to a 5-minute cap,
answered `429` with `Retry-After`. The Android app and the dashboard take
the hint: a token the server refused is not sent again, and nothing carrying
one is sent while a `Retry-After` runs. So a phone or a forgotten browser tab
left holding a rotated token, or a reinstalled server's old one, cannot keep
its address locked out for every device there (`android/README.md`, "A
refused token"; `web/static/auth.js`). The 429 detail names that usual cause
in words, and nothing about the token. A correct token clears the counter; a
request that also carries a live admin Bearer is never charged, so the
device tier can never lock an admin out of the page that fixes it. The
throttle is per source and has **no aggregate ceiling**, deliberately:
unlike the admin login, this is the ordinary household surface, and a
household-wide 429 that any host on the LAN could trigger would be a worse
failure than the guessing it prevents. Every transport goes through the
same throttle, including the WebSocket subprotocol.

**Another site's page can't use up your allowance.** A page on the internet
can make your browser send this server a wrong token from your own address.
On a socket or a cross-origin call the browser names the page (`Origin`): a
token from a page that is not on the home network is refused without being
looked at or counted. (A reverse proxy under a public name has to be listed
in `TRUSTED_HOSTS`, or its pages count as that.) A picture or video loaded by
URL names no page, so wrong `?device_token=` values are counted apart from
the header's, and those a browser marks `Sec-Fetch-Site: cross-site` (it does
on https and localhost) apart again: they can make query reads wait, never
the address's header requests or sockets. The kiosk and document pages try a
token from their address the same way, as a query, so junk a page sends over
plain http from the same address can make pairing from a link wait (up to
five minutes at a time; the kiosk asks again by itself). The price is that a
guesser that is not a browser can set those headers itself and gets three
per-address allowances instead of one. A page served by another device or
port on the home network is not covered.

**What that means for a token you chose.** The backoff is the *only* thing
standing behind it. A generated phrase is 64 bits and no guesser reaches it;
a memorable one may be in the first million a wordlist tries, and while the
per-source ladders cap one address at roughly three dozen tries an hour (a
dozen on each of the three allowances above), they cap a /24 at about nine
thousand and nothing raises an alert. The 12
character floor does not fix that — it is a floor, not a strength test. Pick
something a wordlist has not seen, and know that this is a choice Domovoi
lets you make rather than one it checks.

**And it is stored in the clear.** The plaintext token is in Postgres, in
`~/.domovoi/device-token.txt`, in the settings page's DOM, in every paired
browser's `localStorage`, in the phone's DataStore — and, because the phone
apps' media loads (and a dashboard pointed at another Domovoi) carry it as
`?device_token=`, in the server's own access log, blanked there since
2026-10-16. Anyone
already signed in on a browser in the house can read it without re-entering
a password. **Do not reuse a password from anywhere else as the household
token.**

**Upgrading an existing install.** A Domovoi that was set up before the
phrase change still holds a 64-hex token, and it keeps working — hex is
canonical, so it validates by both paths, nothing is invalidated and no
client has to be re-paired. Only a **rotation** or a **set** issues a new
value, so moving is a deliberate act: `rotate` (a fresh phrase) or `set…` (a
token you choose) under Settings → Phones & browsers → Household token, then pair each
browser and phone again (an admin login re-pairs a browser by itself). An admin reads it from the
dashboard (`GET /api/auth/device-token`, or `GET /v1/admin/device-token` on
the core) to enrol a new phone, and rotates it from the `/rotate` sibling —
after which every household client has to be re-enrolled. It is rotated
automatically the moment first-run setup completes, so a token that was
readable during the open pre-setup window does not survive it. The gate
(`require_device`) keeps the pre-setup grace: a fresh install still works
before setup.

The ordinary actions now sit behind it: a text or voice turn
(`POST /v1/intent`), announcements and drop-in, playback and the room
queue, per-room volume, add-by-query. Two of those also take a **guest**
while a room is playing — its queue and its pause / resume / skip /
previous — see [Guests on a playing room](#guests-on-a-playing-room). So do the media surfaces: reading
AND saving in the Documents folder — creating, uploading, and writing a
document, a spreadsheet or a drawing, each editor limited to the kinds of
file it actually opens so that a save can never quietly replace a PDF, a
photo or a spreadsheet with text — and browsing / downloading /
uploading / moving / importing across Files, Images and Videos. So do the
routes that make the server go and fetch something a caller chose —
podcast subscribe, poll and directory search (since 2026-10-08, WEB-18: a
search is a request to Apple carrying the caller's words), news feed attach
and re-test.

The **dashboard's** ordinary mutations are on it too, which is what closed
the last of them: playing, queueing, tagging and uploading music; the
calendar; playlists; chat threads and messages; news topics, feeds and
favorites; podcast and audiobook listening; a person's memories, favorites
and preferences; a client registering or renaming itself; and the satellite
verbs the core keeps on this tier — room label, cancelling a timer,
announcing and setting the volume — plus a room's "Only reminders for this
device" setting (see [Timers and reminders](#timers-and-reminders-house-wide)).
The rest of the satellite drawer —
restart, the screen, the config push — is admin tier, because the core route
behind each of those is. Where the two hops disagreed, the call used to be
accepted here and refused one process later; now the first hop answers.

**Plugins can put a route on it too.** A plugin route decorated
`@device_endpoint` (`domovoi.sdk` / `domovoi.webkit`) answers to exactly
this gate — `require_device`, with the same `401` / cookie-only `403` /
`429` answers and the same pre-setup grace — in both processes, instead of
the admin default. The bundled radio plugin uses it for its everyday
mutations: play, play in a room (1.4.0), favorite, the interval / stream-URL
edit and unfavorite, forget, and the simulcast lookup (web and core hop alike — the web hop
forwards the caller's household token). Its FCC bulk import stays admin.
Forget sits here because the core's nearest precedents do: unsubscribing
from a podcast drops that show's episode rows and deleting a news topic
drops its feed attachments, both device tier. Forget likewise drops the
station's song-detection log with it, but a station is one search away and
the log is a record of what played, not the kind of row whose loss costs
the household something it owns (a person, an audio file). A stream URL a
device sets goes through the outbound-URL check on the way in and again at
fetch time.

A client that presents nothing gets `401`; the dashboard cookie alone gets
`403`, because rendering a page is not the same as acting in a room. The web dashboard forwards whatever
the browser presented on every hop to the core, so signing in is enough
there; the Android app and the satellites carry the token itself.

**The drop-in socket.** The phone drop-in **WebSocket**
(`WS /v1/dropin/{room_id}`) is on this tier too, and is checked on the
UPGRADE rather than inside the handler: by the time a drop-in session
object exists it has already joined the room's live microphone, so a
caller without a credential is closed (`1008`) before one is built, and
the room never learns a call was attempted. A browser cannot set request
headers on a WebSocket, so that route — and only that route — also accepts
the token as `?token=`; every HTTP route takes the header, because a query
string ends up in access logs and `Referer` headers. Unlike the rest of the
device tier it has **no pre-setup grace**: before an admin exists — on a
fresh box (or a Mac put back there by `--reset-admin`) — the upgrade is closed `1008`
with `code: setup_required` whatever it presents, and the HTTP way of
opening a call (`POST /v1/admin/dropin/start`) answers `501` with the
security tier. Nothing needed to finish setting a box up listens to a
room (CORE-14). While a call is open, the credential that opened it is
read again every 30 seconds, as a plugin socket's is: once the household
token has been rotated (a lost phone), or the admin session behind a
Bearer has been signed out, idled out or revoked, the call ends and the
socket is closed `1008`; if the database can't answer three checks in a
row it is closed `1011` (CORE-44, round 6). Before that only the upgrade
was checked, and an open call kept carrying the room's microphone until
it was hung up or fell silent.
A call from away (a phone's direct link, not a socket) is held to the
same bound: every 30 seconds, and at once when the phone's away connection
closes, the house reads again whether the phone is still a household
member's own, its away enrolment still counts (a rotated household token,
a changed device key or dropped away keys end it) and away chat is still
on; if not, the call ends, and three reads the database can't answer end
it too (R8M-ROOMS-1).

**The chat mic.** A push-to-talk turn from the app's chat screen
(`POST /v1/phone/voice`, reached through the dashboard's
`POST /api/chat/threads/{id}/voice` on the server the phone is paired
with) carries a recording of someone in the house and is answered as any
room's turn, so it takes the same rule as the drop-in socket: the
household token or an admin Bearer, and **no pre-setup grace** (`501`
before an admin exists). The recording is kept only in memory for the
turn — transcribed, matched against the household's voice profiles, then
dropped; the transcript and the reply are written into the chat thread
(with who voice identification heard), and the turn is logged like a
room's under `phone-<device id>`. A phone turn never adds a voice sample
by itself: a room's satellite saves one after a run of confident matches
(`domovoi/voice_identifier.py`), but a phone id is self-asserted and new
on every reinstall, so phones only match. A person's phone-mic samples
are a set of their own (V026): satellites never match them, so a phone
cannot move the voice every satellite matches against. They are added
only on purpose: "my name is X" said into the chat mic, for an X who
exists, asks "Should I add this phone's voice to X?" and a "yes" adds that clip to
X's phone samples (at most three by default, the oldest dropped) rather
than enrolling a second X; a new name enrols into the phone set. Only the
chat mic does this. An admin sees and deletes phone samples apart from
satellite samples in Settings → Household → People.

**"My name is …" at a satellite** follows the same one-name-one-person
rule (2026-10-15): for an X who exists, and who the voice was not matched
as, the satellite asks "I already know someone called X. Is that you?",
and a "yes" as the very next turn (within 60 s) adds that clip to X's
**satellite** samples for that room; a "no" enrols a new person called X
from that clip, and Settings → Household → People flags the pair.

**An introduction is still one sample, a few clips long** (2026-11-16). At
a satellite, "my name is …" goes on to "How do you spell that?" and, until
about eight seconds of speech were heard, "count from one to ten" and one
more sentence. What is kept is the same as before: one voice fingerprint
per introduction, never a recording. The fingerprints of the answers
(each clip's, made and dropped as every turn's is) are carried in the
session's pending question until the introduction ends, and the saved
sample's fingerprint is replaced by all the clips' combined. An answer in
a voice recognized as somebody else, too short, under music, or unlike
the clips before it (cosine to their mean under
`VOICE_PROFILE_INTRO_CLIP_MIN_SIMILARITY`, 0.45) adds nothing.

**"By the way, was that you, X?"** (2026-11-16). A room that scores a
voice just under the match threshold for one person, clearly ahead of
everyone else, and has no sample of them, asks once after its answer (at
most once a day per person and room; never from a phone). Only a "yes" as
the very next turn in that room, within 30 seconds, adds that turn's clip
to X's satellite samples for the room (marked as claimed, V029, like
every sample a yes adds; at most three per person per room); anything else
adds nothing. Nothing is learned from a borderline match without that
yes. The yes is scored too: one that sounds like someone else (another
person scores higher, or over their own bar, or X scores well under the
asking turn) adds nothing. A yes too short or noisy to score counts, on
the asking turn's own score (owner decision 2026-12-02): someone else in
the room could say yes for X, and one near-match clip would then be
saved, which an admin can delete.

Next to the learning from a run of confident matches, these answers are
the only ways a satellite sample is added to someone who already exists,
and they rest on
what the speaker says: a voice is not a password, and anyone in a room can
claim a name — as anyone could already enrol a second X before. What it
changes is that the clip joins X's voice (so the speaker may then be
recognized as X, with X's memories and favorites) rather than starting a
person of its own. An opted-out voice is never added, and an admin sees
each sample with its room and date in Settings → Household → People and deletes a wrong
one there. Two people who already share a name are never guessed between:
every path says so and leaves the choice to an admin, who renames
(`PATCH /api/people/{id}`, admin tier; a name someone else has is refused)
or removes one.

**A name claim is not proof, so it can't delete anyone** (delta review S1,
owner decision 2026-10-16). Saying a known person's name and "yes" still
adds that clip to them, on the phone or at a satellite: it teaches rooms
the voice. But nothing there shows the clip is that person's, and "forget
me" used to delete whoever the voice was then recognized as — a
stranger's phone could say "my name is Sam", "yes", "forget me" and
Sam's profile and memories were gone. Now every sample added that way
is marked (V029: when, the room or phone where the yes was said, and who
the voice was recognized as at the time, if anyone), and so is a sample a
room later learns from a voice recognized only through such a claim.
"Forget me" is never taken from typed chat (round 7, R7-CHAT-2): a typed
turn is credited to the person its device belongs to, not to a voice, so
the core runs every typed turn through its fast paths only and none of the
chat's own handlers, and the voice-profile handler refuses "forget me" and
its "yes" on any typed turn ("say it in your own voice, or ask an admin").
"Forget me" deletes the person — their profile, every voice sample, their
memories and favorites, and what they said (their turns, see
[Voice history](#voice-history-whats-kept-for-how-long)) — only when the
voice matches the person's **own**
samples (the ones they enrolled with, or learned from their own voice) at
the usual match threshold, or when an admin does it in Settings → Household → People. Any
other voice loses only the samples it claimed (and what rooms learned
through them), and Domovoi says so: "I've forgotten the voice you added to
Sam. I kept Sam's profile and memories …". A voice that matches
neither the person nor a claim of its own forgets nothing, and is told why.
A household with no claims sees no change. Settings → Household → People marks each
claimed sample; where it was claimed and by whom are shown to an admin
only, who deletes a wrong one there (a phone sample's room names the phone,
so `GET /api/people/{id}/profiles`, a household device's read, leaves it out for
everyone else, N4). Limits, said plainly: samples saved before V029 count
as the person's own, whoever added them; a claim still makes the speaker
recognized as that person until it is removed ("who am I" says "You're
Sam"), with what that person's recognition gives — their memories and
favorites in answers; and the record of turns already taken (chat
messages, `intents_log`, `conversation_log`) keeps naming whoever the voice
was recognized as at the time: a claim's "forget me" deletes none of them.
A claim never takes the place of the person's own samples either (round 7,
R7-VOICE-1): "yes, that's me" adds beside them, even in a room where all
of theirs are short; a room learns a voice recognized only through a claim
as part of that claim, beside the person's samples, never replacing them;
and a claimed sample never holds the person to its room, so their own
voice keeps matching there. Only the person's own voice replaces their
short samples in a room: what a room learns (recognized, or after "was
that you?") is first held against the person's OWN samples alone, and a
voice that matches them only through claims (claims are part of the
person's mean, so repeated claims can make a voice recognized as them) is
saved as part of its claim, beside theirs. A person keeps at most three
claim samples in one room; the oldest goes first.
That room-learning save is the only one whose sample, claimed by the
person themselves, counts as their own (V093 `self_claim_checked`, round 7
final R7F-VOICECHAT-1): a yes to "By the way, was that X?" in X's own voice
says nothing about whose voice the introduced clip is, so it is saved as a
claim by nobody. That question takes its answer only from the person who
made the introduction, within a minute. Self-named claims written before
1.5.0 (some by that path) stay claims, as they were then (R7F-VOICECHAT-4);
nothing is deleted, the per-room cap leaves them alone, and rooms learn the
person's own voice again as they hear it.

A room's question about who is speaking or about its microphone ("forget
me"'s yes, "Is that you?", an introduction, a drop-in invitation) is
answered only by a turn from that room's own connection or the phone's own
key (round 7, R7-VOICE-2). A `POST /v1/intent` turn names its room and
session in the request body, so it never answers one: the question stays
for the room.

A credential says *who* is calling, not that the room agreed. That is what
`DROPIN_ACCEPT_MODE` is for: `auto` (the default) opens the target's
microphone as soon as a call is placed, `confirm` asks first when the call
was asked for out loud, and **`ring` asks for every caller** — spoken,
dashboard and phone alike. Under `ring` nothing is bridged until someone in
that room answers their own satellite, so a stolen or shared household token
cannot open a microphone by itself. Households that want consent on every
call should set it.

**Reads the browser fetches by URL.** An `<img src>`, a `<video src>` and a
`window.open` cannot set a header, so the READ half of this tier
(`require_device_read`) also accepts the dashboard's session cookie and the
same token as a `?device_token=` query parameter. Nothing that writes looks
at the query — a token in a URL lands in history and logs, which is a
reasonable price for rendering a thumbnail and not for changing a file.

**The read-only media cookie.** The routes a page loads by URL — pictures,
video streams and posters, the raw document serves and exports, file and
audiobook downloads, chat uploads and draft exports, wake-word clips — wear
their own gate, `require_device_media`. It takes everything
`require_device_read` takes, plus one more credential on GET and HEAD
only: the **media cookie** (`domovoi_media_<port>`). The web process sets
it, HttpOnly and SameSite=Strict, on the answer to any request whose
household token checked out. Its value is an expiry and an HMAC over that
expiry and the household token's stored hash, keyed by a random server key
kept in the database: it never holds the token, and the token cannot be
worked out from it. It lasts 24 hours (the dashboard renews it every 4),
and rotating or changing the household token ends every cookie at once.
With it, the dashboard puts no token in the URLs it loads from its own
server; only a URL on another Domovoi (the server switcher) still carries
`?device_token=`, since a SameSite=Strict cookie does not ride a
cross-site `<img>`. The phone apps still send `?device_token=` until their
loaders move. No other gate reads the cookie: `require_device_read` and
every write ignore it. **Plugins, per plugin:** a plugin that marks the
GETs its pages load by URL (`@device_endpoint(by_url=True)`, SDK 1.27) has
only those take the cookie; its other device-tier GETs take the household
read gate, which the cookie does not open. The install preview lists the
marked routes ("loaded by URL"), and both processes refuse a plugin whose
runtime marker is not on that list. A plugin that marks nothing keeps the
older rule, every device-tier GET on the cookie, so an older plugin build
keeps working; the release after 1.6.0 removes that older rule, and from
then on only marked GETs open with the cookie. Image Gen marks its picture file; Sleep marks its two web
streams and also its core sounds-files read, because its web relay calls
that route forwarding the caller's credential, so the cookie opens that
one JSON read too. Like every cookie, it reaches every port of the host.

**Reading what the household said is for paired devices only.** Every turn
anybody speaks to Domovoi is written down (`conversation_log`), and so is
what the house keeps about a person. Reading any of it back used to need
nothing but the LAN — while the two other places that carry the same
speech, the `/ws/state` push and the satellite log pull, were already
gated. The rule now (2026-09-26) is that household speech and personal
content are read by a **paired device** — one presenting the household
token, or an admin session — and by nothing else on the network:

* a room's conversations and voice notes (`GET /api/satellites/{room}/conversations`, `/notes`);
* a person's conversations, the voice notes that name them, their
  memories (the pending ones Domovoi extracted too), favorites and
  preferences (`GET /api/people/{id}/conversations`, `/notes`,
  `/memories`, `/favorites`, `/preferences`);
* the dashboard's text chat — the thread list (a title and the last-message
  snippet are message text), a thread's messages, and the images sent into
  it (`GET /api/chat/threads`, `/threads/{id}/messages`, `/uploads/{token}`);
* a recorded wake-word clip — somebody's voice saying the phrase
  (`GET /api/wake-words/{id}/clips/{name}/audio`).

They take the READ half of the device tier, `require_device_read`, the same
gate as the Documents, Files and Videos lists: the household token
(header) or an admin Bearer, the dashboard's session cookie, or the
household token as `?device_token=`. The gate takes the query on every one
of these reads, as it does on every read of that tier. The two a browser
fetches by URL (a chat image, a clip's `<audio>`) wear
`require_device_media` instead, which also takes the read-only media cookie
above; on its own server the dashboard puts no token in their URLs (the
cookie carries them), and its JSON reads send the header, so the token does
not land in a URL for any of them. No credential, a stale token or a wrong query token is
`401`, and the pre-setup grace still applies. They are device tier rather
than admin because the people reading them are the household — somebody
checking what they asked the kitchen this morning from their own phone —
and the household token is what every paired phone and browser already
holds; the satellite log pull stays an admin read, because it is a whole
room's raw log ring, not a history view. All of these are the web
process's own database reads, so there is no second hop to gate; the
core's own speech-carrying surfaces (a turn, the satellite stream, the
drop-in socket, the log pull) were gated already. The dashboard asks an
unpaired browser to pair when one of these is refused and shows the
history once it has; the Android app sends the token on every request
anyway.

**Is my house OK? reads, it never collects (1.6.0).** "Is my house OK?"
(1.6.0: Home's card, the top of Settings → System → Health, and the
voice and typed answer; `GET /api/house-check`,
`domovoi/house_check.py`) collects and stores nothing new: it reads the
state Health, the loop watchdog, the container guard, the update notice
and Friend Houses already keep, each check bounded to 5 s. It is the
device tier's read (a paired phone or browser, or an admin; never a
guest), and it follows the household's "Who sees problems" setting
(`home_problems_visibility`) on the server, the voice included: under
`summary` a household member hears only how many things need attention,
under `admins` nothing. The numbers and reasons Health shows only an
admin (how full the disk is, why the server froze, why Friend Houses
stopped) are in an admin's answer only. A room is never an admin, so the
voice says the household's words. Whether a friend's house was heard
from lately is a count, never a name.

**The freeze details are an admin's sign-in.** Settings → System → Health →
freezes and restarts (`GET /api/health/freezes`, core `GET
/v1/admin/health/freezes`, `domovoi/freeze_report.py`) reads the loop
watchdog's own files and stores nothing. It is a security-tier read at both
hops: an admin Bearer only, `501` before setup. What it passes on is
rebuilt, not copied: the event loop's stack as file (without the folders
above the install, the library or the plugin), line, function and source
line, and the thread-pool and load figures. Any other line of the log is
dropped, and credentials and home folders are blanked.

**Where the server's memory goes is an admin read (2026-11-10).**
Settings → System → Health's memory row (`GET /api/models/memory`, and the
core's `GET /v1/admin/memory` behind it) names the services, the Docker
containers and the largest programs running on the box, so it takes
`require_admin_read` at both hops, like the container guard's status and
the disk row beside it: a household member's browser never asks for it.
Programs are named by the kernel's `comm` only (`/proc/<pid>/comm`, at most
15 characters); their command lines and environments are never read, since
an argument can carry a password or a token. Nothing in it changes
anything on the host.

**Which AI models the house runs is a household read (R8-MAIN151-7).**
The Models page's reads named every installed model, which were loaded
right now, the Ollama server's exact version (which tells someone which
Ollama advisories apply) and every model being pulled, to anyone on the
network. `GET /api/models/installed`, `/api/models/jobs` and
`/api/models/catalog` (whose Whisper rows say which models this host has
cached) take `require_device_read` now, as `GET /api/models/ai` already
answered only its on/off switch to anyone else. The role slots, the
hardware and "Answers at once" (`/api/models/active`, `/hardware`, `/slots`)
were never answered by this process alone: it forwards the caller's
credentials and the core decides (an admin read and two device reads), so
a refused caller gets the core's `401` and nothing else.

**So is who is home, and the calendar (2026-10-08).** The `/ws/state`
push needed a household credential because it carries presence, calendar
titles and satellite details — but the same state answered any LAN host
over plain HTTP, so polling `GET /api/people` every few seconds was the
presence feed the socket gate withheld (WEB-15). These reads take the
same `require_device_read` now, with the same credentials, the same `401`
and the same pre-setup grace:

* the people roster and one person's row — names, `last_seen_at`, the
  free-text note (`GET /api/people`, `/api/people/{id}`) — and a
  person's or a room's session list, which says when and where somebody
  spoke (`/api/people/{id}/sessions`, `/api/satellites/{room}/sessions`);
* every room's row — presence, Wi-Fi SSID, hardware, the code it synced,
  who it is in a call with (`GET /api/satellites`, `/api/satellites/{room}`)
  — and a satellite being adopted, with its MAC, board and model
  (`GET /api/satellites/pending`);
* the calendar (`GET /api/calendar/events`, `/api/calendar/events/{id}`);
* and, closing the siblings that first pass left open (REV-11), what still
  said when a room was in use: a room's play history, each play with its
  `started_at` (`GET /api/satellites/{room}/recently-played`); a room's
  satellite config, whose 200 or 404 says whether that satellite is
  connected and whose body is the mic, Wi-Fi and audio hardware it
  reported (`GET /api/satellites/{room}/config`, and the core's
  `GET /v1/admin/satellite/{room}/config` behind it); and the speech
  latency summary (below).

**The calendar by voice (2026-10-17)** reads the same events aloud in the
room that asked ("what's on my calendar today", "do I have anything on
Friday"): a turn from a satellite or a paired phone, which `/v1/intent`'s
device tier already admits. Read-only — nothing is added, moved or deleted
by voice — and every voice reads the one household calendar (events carry
no owner).

**Calendars from elsewhere (1.3.0, V055).** The house can show other
calendars beside its own, **read-only** (owner decisions 2026-11-14: no
two-way sync, no sign-in with Google, Microsoft, Apple or Samsung):

* **By link.** An admin pastes a calendar's private ICS address (Google's
  "secret address in iCal format", an Outlook published calendar, an
  iCloud public calendar) in Settings → Household → Calendars. **That
  address is a secret**: anyone holding it can read the calendar. It is
  stored in one column (`calendar_sources.url`) and nowhere else; no API
  answer carries it (`GET /api/calendar/sources` gives its host and `/…`);
  no log line holds it: `domovoi/calendar_feeds.py` logs a calendar's id
  and host, never an exception's text (which can quote the address), and
  blanks the path out of httpx's own `HTTP Request: GET …` line. Adding,
  changing, removing and **refresh now** are admin
  (`require_admin_mutation`); seeing the list is household. The core
  fetches it through the outbound gate (`domovoi/net_safety.py`: http(s)
  only, no address inside the house unless `OUTBOUND_ALLOW_HOSTS` names
  it, every redirect vetted, 10 MB at most) and only when the internet
  answer allows: every 30 minutes, every 2 hours under **Sometimes**,
  never under **No**. Its parser is the standard library only
  (`domovoi/calendar_ics.py`), bounded in events, occurrences and steps.
  Nothing but the address goes out with the request (a fixed user agent,
  the last ETag/date).
  A database backup holds the addresses: treat it like the calendars
  themselves. Removing the calendar deletes the address and its events.
* **From a phone.** A person can switch on "Share this phone's calendars
  with the house" in the Android app (off by default; it asks
  `READ_CALENDAR` then), or in the iPhone app, which asks for calendar
  access then, and pick calendars. So the person can choose, the
  Android picker shows each visible calendar's event count, read on the
  phone and never sent. The phone sends each event's
  title, time, place and the calendar's name and colour (never
  descriptions or guests) for 30 days back to 180 ahead, to its own
  household server only, over the house's network with the household
  token (`PUT /api/calendar/phones/{device_id}`, device tier, once a
  minute at most, 8 MB). Unpicking a calendar or turning sharing off
  deletes the server's copy (`DELETE …/phones/{device_id}`; the app keeps
  retrying a delete it couldn't send). A device id is self-asserted, so
  the phone's first snapshot is handed a **calendar key** (only its
  SHA-256 is kept, V057 `calendar_phones`) and every later PUT or DELETE
  for that id must carry it (`X-Domovoi-Calendar-Key`, else `403`): another
  household device can't write or delete that phone's calendars. A
  snapshot may carry a growing `generation`; turning sharing off records
  it, and an upload made earlier that lands after the delete is refused
  (`410`). Calendars left behind (an uninstalled app, a lost phone, a
  server the phone forgot) show as stale after a day without an update
  (an Android phone sends every 6 hours; an iPhone when the app is open) and are deleted after 7 days by the
  calendar refresher; an admin can remove one, or all of a phone's,
  sooner (Settings → Household → Calendars), and replacing the household
  device token removes every phone's. The list gives a phone's device id
  to admins only, and the account a calendar lives in (usually an e-mail
  address) is not kept. A private event the phone sends as `busy` is kept
  as "Busy", with no title or place.
* **Everywhere they show** they are household data like the calendar: the
  same device-read tier, masked to "busy" on a shared screen's Home, and
  read aloud by voice with the rest. An imported event can't be edited or
  deleted through Domovoi (`409`).

**Documents by voice (2026-10-21).** "Read me the
lease" reads a file from the household's Documents folder aloud in the
room that asked: the same tier that can already open everything there
(`require_device_read`; a satellite's turn is a household device, and a
guest has neither a satellite nor Documents). The lookup is the voice
printer's (`domovoi/printing/lookup.py`): inside the folder only, links
that lead out skipped, no hidden folders, the Files tab's secret-name
filter. Never a phone's own files, never another room. "Take a letter"
writes one new file into `Documents/From Chat/` (through the same writer
as the chat's Save, which refuses a `From Chat` link that leads elsewhere)
and a home-server chat holding the dictation as its first message and the
letter as a draft (kept like any chat, until the chat is deleted; the file
in `From Chat` stays until someone deletes it); nothing is sent anywhere.
Like "scan this to Documents" by voice, a voice turn names no device, so
the per-device file block (Settings → Phones & browsers, keyed on a
device's id or name) has
nothing to match; a phone's chat mic is pointed at its own chat instead.
The room's "saved" line names the title, never the letter's words.

`GET /api/music/now-playing` stays open — the kiosk reads it unpaired —
but its `added_by`, the registered name of the device that queued what a
room is playing ("Alex's Pixel"), is named only to a household
credential (the tiers `/ws/state` admits) and is `null` for anyone else,
so the open poll says what plays, not whose phone is driving which room.

The dashboard and the Android app already send the household token on
every read, so a paired client sees what it saw before. An unpaired
browser's Home renders without its rooms and its week, and the sidebar
shows no counts for them; nothing prompts until somebody opens one of
those pages. The video satellite's kiosk reads its room's row too, which
is why it is now paired by its URL (the kiosk table under
[Guests on a playing room](#guests-on-a-playing-room)).

**Left open, on purpose, pending a decision.** Next to those lists sit
reads that carry no words anybody said and no presence, and they still
answer the LAN: voice-profile enrolment metadata (never an
embedding), timers and reminders (their countdowns, rooms and kinds, and
where a fired one was heard, for the last 10 minutes — but no longer a
reminder's WORDS: since 2026-09-30 every open timer read holds those back
from a caller without a household credential, rule M1, and the fire history
beyond Home's 10 minutes (and who stopped a timer where) likewise, rule F1, in
[Timers and reminders](#timers-and-reminders-house-wide); cancelling one is
device tier),
and the wake-word clip list (names and quality numbers, no
audio). (A person's
followed news topics, the stories fetched for them and their briefing,
the voice denylist and the media request queue (the acquisitions
list, at both hops) were on this list until security review round 7:
they are device reads now, like the person's memories and favorites,
R7-ROUTE-4 and R7-VOICE-4; a phone's opt-out note no longer names its
device id.) Each is pinned in
`domovoi/tests/test_route_auth_matrix.py`, so moving one is a recorded
decision rather than a side effect. The dashboard's Home page, now the page
every browser lands on, renders several of them to an unpaired browser as
it stands: the house's countdowns and where a fired one was heard (a
reminder shows only as "reminder"); the media request queue it shows
only to a paired browser or an admin since security review round 7.

**What a device id means now.** Files writes still name a `device_id`, and
the admin block list (`files_device_blocks`) still matches on it or on the
device's registered name — but only requests that already carry the
household token (or an admin Bearer) reach that check at all. So an
unpaired device can't write regardless of what it calls itself, while
within the household the id stays self-asserted and the block stays
*household policy* rather than a security boundary, exactly as the room
queue's does.

The block covers the Documents folder through **both** doors into it.
`/api/files` and `/api/documents` write into the same directory
(`core:documents`), and since saving became a household action both are
device tier — so a rule only one of them kept would be a rule neither
kept, because a caller picks the door. The documents saves therefore call
the files module's own check rather than carrying a copy of it, and they
apply the same secret-shaped-name filter — on reads as well as saves since
2026-10-08: a `.env`, a `*.pem` / `*.key` / `*.p12` or a `pairing_token`
sitting in `~/Documents` is not listed, zipped or served by either door
(WEB-14; before, the documents door listed and served what the Files door
withheld). The filter also knows the secrets people keep in a home folder
(REV-12): SSH keys under their default names (`id_rsa`, `id_ed25519`, …)
and the `.ssh`, `.gnupg`, `.aws` and `.kube` folders, dotenv variants
(`.env.local`), `.netrc`, `.git-credentials`, `.pgpass`,
`credentials.json`, `secrets.json`, password databases (`*.kdbx`),
encrypted files (`*.gpg`) and VPN profiles (`*.ovpn`). Every segment of a
path is asked about, as sent and as resolved, so nothing inside such a
folder is served either (`.ssh/config`), and neither is a harmless-looking
name that links to one. The rule judges the name a folder **holds**, not
the spelling that was asked for (R8M-ARCHIVES-1): on a FAT drive and on
NTFS a file also answers to an 8.3 short name (`DOMOVO~1.TAR`,
`ID_ED2~1`) that no name on the list matches. `safe_join`, which every
read and write of a library path passes (and the Documents door's own
resolver), looks each existing segment up in its parent's listing
(`os.scandir` gives long names only) and answers `404` when the spelling
sent is not an entry there (compared with case folded, because some file
systems ignore case); `has_sensitive_segment` then applies the list to the
entry's own name, and an upload that would overwrite a file by its short
name is refused. One listing per existing segment per request, nothing
kept between requests. The list is a backstop, not a vault: keep secrets
out of the Documents folder. The music library has a door of its own, the dashboard's music
upload (`POST /api/music/library/upload`), and since 2026-10-08 it asks the
same block before writing a byte (WEB-12), identifying the caller the same
way. One difference remains, and it
is a client limitation rather than a decision: `device_id` is **required**
on an `/api/files` write and **optional** on a documents save, because the
in-app editors and the Android Documents screen do not name a device on
those routes yet. A documents save that does name one is blocked exactly
as the files door would block it; a blocked device whose client omits the
field still saves. Requiring it is a client change first.

**How a client gets it.** The dashboard keeps the token in `localStorage`,
per server, and sends it on every request; a refusal that names the header
opens a *pair this browser* prompt (the phrase is typed or pasted once — the
browser stores it verbatim, bar the outer whitespace — and the refused
request is replayed), and an admin login pairs the browser without a prompt
by reading `GET /api/auth/device-token`. An admin sees the token
under **Settings → Phones & browsers → Household token**, with copy, `set…` and
rotate.
The Android app asks for it once under **Settings → Phones & browsers**, keeps it
sealed with AES-256-GCM under a key that never leaves the Android Keystore
(`data/TokenVault.kt`; a token an older build kept in the plain DataStore
is moved across at the first start, the plain copy going only once the
sealed record is on disk, and every file is outside Android backups and
device transfers) and sends it on every HTTP request **to that
server** — scheme, host and port, like a browser's origin — on `/ws/state`
and on the drop-in call socket to the core's port on the same host, and on
nothing addressed anywhere else (`net/TokenScope.kt`; before 2026-10-08 the
shared HTTP client put it on every request it made). A refusal returns the
app to that pairing screen. Rotating the token from either surface
invalidates the old one everywhere: every browser and phone has to be
paired again. The CI's build is a debuggable APK, and on a debuggable
build anyone with USB debugging authorised can drive the app's own process
to decrypt — the Keystore protects the file, not a debugger. The signed
release build a server hands out through its join page is not debuggable,
which closes that (android/README.md).

### Trusting a server before talking to it

Both clients discover Domovoi servers by sweeping the LAN for anything that
answers `/api/health`. Choosing one is consequential — the dashboard runs
that server's plugin scripts in its own origin and posts the admin password
to it at login — so choosing is a deliberate step: the picker shows the
address it found and asks *trust this server?* before anything is stored.
Until that confirmation nothing is persisted, no plugin JS is fetched or
executed, no credential is sent, and on Android no capability or plugin
route is loaded. (The phone's LAN sweep and its probe of a typed address do
ask `/api/health` and `/api/config` of the hosts they find — open reads —
and since 2026-10-08 do so on a client with no token on it; before, both
carried the active server's household token to every address swept.)
Same-origin (the box that served the dashboard) is trusted by construction.
A **satellite** verifies its server cryptographically — see "Server identity
(which core a satellite belongs to)" below — and so, since 2026-10-08, does
the **phone**: `GET /api/health` passes the core's identity block through
(the Ed25519 public key and the `SHA256:…` fingerprint **Settings → About**
shows), and with `?challenge=<nonce>` the core's signature over that nonce.
The pin is the trust decision: the picker's dialog shows the key the server
advertises (to compare with **Settings → About**) and pins it when the
person says yes, so the first proof has to match that key and not whoever
answers first on some network; a server trusted by a build from before
this is pinned the first time it proves one, and a server trusted while it
offered none is never pinned behind the person's back (the topbar says
"unverified", and **Settings → Phones & browsers** shows the key it proves now
with a button to pin it). The proof is demanded before the first request
that would carry the household token on every network — each verdict is
keyed to a fingerprint of every network the phone could reach the server
over (the default network and every Wi-Fi or Ethernet network, so a VPN
that stays the default cannot hide the Wi-Fi changing under it, with their
addresses, from all four ConnectivityManager callbacks;
`net/NetworkWatch.kt`), stands at most ten minutes, and is taken again
whenever the app returns from the background (`net/IdentityGate.kt`):
whatever answers at the saved address on another network — a hotspot
redirecting port 6369, a home-subnet twin, the new Wi-Fi under a VPN that
never changed — gets a token-less probe and, failing the proof, nothing
else; the shell says the server did not prove it is the one this phone
paired with. A web backend whose core is not answering
(`domovoi_reachable` false) is not an impostor: the token is held, nothing
is cached, and the shell says the server is not fully up. The pinned
fingerprint and every trusted server are listed under **Settings →
Phones & browsers**, each with a forget button — the server in use included,
after a confirmation that shows the pinned key next to the one it proves
now, which is how a phone re-pairs after a reinstalled or replaced
server — and a server switch drops trust (only the trust) that is no
longer attached to a listed server. When the server in use proves a
different key, the phone's warning can also **trust it again** (both
fingerprints shown, after a valid signature from the new key): that pins
the new key and forgets the household token first, so the old token never
travels to the new key and the phone pairs again (`Prefs.replacePin`).
**Known limit:** the token it forgets is the one saved under the address
spelling in use. Tokens are keyed by the saved address as typed (trimmed,
not lowercased) and pins by `scheme://host:port`, so a second saved
spelling of the same server (a host-name case variant, say) would keep its
old token under the new pin. That takes two saved spellings of one server,
which is unlikely in practice; forgetting a spelling under **Settings →
Phones & browsers** drops its token. This is the pre-TLS interim, and the
proof is a signed nonce with no address bound to it: a relay that can reach
the real core from a hostile network (a port-forward, an overlay network)
would still pass it. TLS with a pinned certificate closes that and stays on
the hardening backlog. The browser does not pin a key yet: the dashboard
does not check, by signature, which server answers, unlike the apps. Since 1.6.2 it does
keep what it stores apart per house (a random id from `GET /api/house`, and
device cookies named after it), so two houses it visits at one address
(`domovoi.local` on two networks) no longer mix each other up. That stops
accidents between honest houses only. It is **no defence** against a
hostile server answering at the same address: a page it serves reads all of
the browser's storage for that address, and the browser sends it every
cookie for that name, and it can claim another house's id.

**A tab left open.** It takes the first id it gets as the house it was
opened on and asks again before every change (not a send from a page that is
closing, nor what goes down a socket already open), when the last answer is
older than about ten seconds, and after going offline, coming back into view,
a failed request, or the state or co-editing socket closing. Once it has an
id, any other id, or none (a 404, 405, 401 or 403 included), holds those
sends, closes its sockets (plugins' too) and puts a card
over the page; it never reloads itself into what answers. A redirect is not
followed: the card says the page can't tell which house this is. A 5xx or
unreadable answer (a sign-in page served as an ordinary page) is "can't reach
the house": no
card. In both the page's own requests send no token, claim key or change (cookies,
the device key and admin session among them, still go with anything the
browser loads). A tab playing music keeps asking while in the background.
Some
reads still go while held: the dashboard's health read (bare, no cookie or
header), the restart button's health check and the visualizer's preset reads
(both with cookies). None of them proves which house is there.
What this does **not** cover:

* a tab whose first answer had no id (an older house, or a proxy that wants
  its own sign-in): it cannot tell another answerer with no id from that one
  (it does show the card if an id appears later);
* **scripts loaded when first needed** (the editors, drawing, terminal,
  visualizer, plugin and game files): they come from whatever answers, and run in the page;
* someone who has been on the home network: they can listen in, pass
  messages through to the real house, or copy the house's id and answer with
  it (the id is in an open route, and half of it in the cookie names);
* a page that is reloaded or opened fresh, or a tab the phone discarded;
* cookies, which the browser attaches to any request by itself;
* pictures and video, and audio (the next song is not fetched ahead unless
  the house has just answered, but a song change while the house cannot be
  reached still tries to load it), the listen-along stream, links and `window.open`
  (including the server switcher's `device_token` addresses), downloads of
  fonts named in CSS, iframes and workers inside editors;
* the few seconds between a silent network change and the next question, and
  a change between a question and the send it allowed;
* plugin pages: their code runs in the page and reads the same storage;
* the first answer of a page drawn while the house was silent;
* a wall screen nobody touches: after the house is set up again from scratch
  or put back to 1.6.1 or earlier it keeps the card until someone presses the two buttons;
* this browser's old id (not a sign-in), which is kept under its old name for
  tabs still running the dashboard from before, so an older house at the same
  address is sent it.

### Which names the server answers to

Both processes refuse an HTTP request whose `Host` header is not a name
that can only mean this box on this LAN, with `400`, before routing. This
is the DNS-rebinding guard: a page on the public internet can point a name
it owns at `127.0.0.1`, and from the browser's point of view the result is
same-origin — so CORS never sees it, and nothing but the `Host` header can
tell the difference.

What passes: a private, loopback or link-local IP; a single-label name
(`localhost`, `domovoi`, a container name — a bare label cannot be bought,
because public DNS names always contain a dot); anything under `.local`,
`.lan`, `.home.arpa`, `.internal`; and anything the operator lists in
`TRUSTED_HOSTS`. A request with no `Host` at all passes, because rebinding
needs a name. Set `TRUSTED_HOSTS` if you reach Domovoi through a name of
your own — a reverse proxy, a tailnet — or it will answer you with a 400.

WebSocket upgrades are judged on `Origin` instead, in the route: a page may
open a socket to any host it can reach, exempt from the same-origin policy,
and `Origin` is the only thing that says which page did. Both
`WS /v1/stream/{room_id}` and `WS /v1/dropin/{room_id}` refuse an `Origin`
outside the LAN regex — the same regex the web process enforces for CORS,
so a page that cannot call the REST API cannot open a socket either. An
**absent** `Origin` passes, and must: the satellites, the Android app and
every command-line client send none, and only a browser is bound by the
rule this enforces.

### The wake-word phrase never reaches a shell

Automatic wake-word training runs a command, `WAKE_WORD_TRAIN_COMMAND`,
with the phrase substituted in. Settings → Voice → Wake words → **Turn on
wake-word training** writes it, and always writes the repo's own wrapper
(`scripts/wake_word/train_wake_word.py`, run by the server's Python),
which starts the training container with `docker run` and hands it the
phrase as one `-e WAKE_PHRASE=<phrase>` argument. Two rules keep the
phrase an argument and nothing more, whatever the command is:

* the template is split into tokens FIRST and each value is substituted
  inside a single token, so **a substituted value is always exactly one
  element of argv** — it cannot become several arguments, and cannot land
  ahead of an image name. The command is run with a list, never through a
  shell;
* a phrase must match `^[A-Za-z0-9 ,.'-]+$` — letters, digits, spaces and
  the punctuation that appears inside a spoken name. The dashboard route
  answers `422` for anything else, and the trainer re-checks every queued
  row before it runs, for rows that predate the bound.

Training stays off by default: it needs both `WAKE_WORD_TRAINER_ENABLED`
and a non-empty `WAKE_WORD_TRAIN_COMMAND`, and the card sets both only after
an admin's yes, on the security tier
([What the admin password actually gates](#what-the-admin-password-actually-gates)).

**The command, the image and the docker binary are not dashboard
settings.** `WAKE_WORD_TRAIN_COMMAND`, `WAKE_TRAINER_IMAGE`,
`WAKE_TRAINER_CACHE_VOLUME` and `WAKE_TRAINER_DOCKER` name what the core
runs as its service user (a program, a Docker image and the volume it
mounts, the docker binary), so they are left out of the editable-settings
registry: no HTTP request, not even an authenticated admin's, can set them,
because that would be code execution. They live in `domovoi/.env` or the
process environment, written by whoever owns the machine; the card writes
only the command, and only the repo's own wrapper. The trainer's numbers
(samples, steps, CPUs, memory, the time limit) are ordinary admin settings
in Settings → Advanced → Wake words.

### Wake-word training: the GPU runtime, the trainer image and what it downloads

**The NVIDIA Container Toolkit**, on a Linux server or the Windows install's
distro, only where an NVIDIA GPU is visible (in WSL `/dev/dxg` and
`/usr/lib/wsl/lib/libcuda.so.1`; on bare metal the driver's `nvidia-smi`
listing a GPU). `scripts/linux/gpu-runtime.sh`, run as root by
`provision.sh` and by the update unit, adds a second third-party apt
repository beside Docker's,
`https://nvidia.github.io/libnvidia-container/stable/deb/amd64`. Its key is
checked the way Docker's is: the downloaded key file must hold exactly one
primary key, with the fingerprint pinned in
`scripts/linux/provision-manifest.conf`
(`C95B321B61E88C1809C4F759DDCAE044F796ECB0`), and that key alone is
exported to `/etc/apt/keyrings/nvidia-container-toolkit.asc`, named by that
source only (`Signed-By`). apt then checks the four packages
(`nvidia-container-toolkit`, `-base`, `libnvidia-container-tools`,
`libnvidia-container1`) against the index it signs. They go in at the
manifest's versions (1.20.1-1) and are not held, like docker-ce: `apt
upgrade` moves them later. That is trust in NVIDIA's repository on the same
terms as Docker's: what it serves under those names, signed by that key, is
installed as root. A simulated install that would also bring a driver,
kernel or compute package refuses the run before anything is installed. It
then adds the `nvidia` runtime to `/etc/docker/daemon.json` and restarts
Docker. The toolkit is Apache-2.0, an operating-system package, not bundled
with Domovoi. A try that failed or refused is recorded in
`/var/lib/domovoi-gpu-runtime/last-failure` (root's, world-readable: the
pins it was for, when, and the summary line) and not repeated for a day,
so a box where it can't be set up doesn't run `apt-get update` or restart
Docker at every Restart; new pins, provision.sh, or the dashboard's
**Turn on** / **Check the GPU and trainer again** (a flag file the
service user leaves in `~/.domovoi/wake_trainer/`, which root only tests
for and the service user removes) try at once. A box with no NVIDIA GPU gets none of it;
`DOMOVOI_MANAGE_GPU_RUNTIME=0` in `/etc/default/domovoi-update` leaves it to
the administrator ([LINUX_HOST.md, Wake-word training](LINUX_HOST.md#wake-word-training)).

**The trainer image**, built by the core as its service user when an admin
turns training on, and rebuilt by the update unit when
`scripts/wake_word/docker` changes (only on a box that built it). Its build
fetches:

| What | From | Checked |
|---|---|---|
| Base image `pytorch/pytorch:2.14.1-cuda12.6-cudnn9-runtime` | Docker Hub | By digest (`sha256:1262abc8…`, the full value in the Dockerfile). |
| openWakeWord and piper-sample-generator (the `dscripka` repositories) | GitHub, `git clone` | Checked out at pinned commits (`368c037`, `f1988a4`). |
| Every Python package the pip installs bring in | PyPI | Version and SHA-256: `requirements.lock`, installed with `pip install --require-hashes`. |
| `en-us-libritts-high.pt` (the synthetic voice); `melspectrogram.onnx` and `embedding_model.onnx` (the feature models every trained word depends on) | GitHub release assets | SHA-256. openWakeWord's own download brings its other bundled models along with the two feature models; those are not checked, and training doesn't use them. |
| `espeak-ng`, `ffmpeg`, `build-essential`, `git`, `wget` and their dependencies | The base image's Ubuntu archive | Not pinned: apt's signature check against the archive only. |

espeak-ng (GPL) is inside this image only, as a separate program the
synthetic voice generator runs; nothing of it is bundled with Domovoi.

**The training data**, downloaded into the Docker volume `domovoi_oww_cache`
by the image's `--warm` run when an admin turns training on (and by a
training that finds it missing). It is read as data (feature arrays and
audio), and pinned in `scripts/wake_word/docker/entrypoint.py`:

| What | From | Checked |
|---|---|---|
| `davidscripka/openwakeword_features` (17.5 GB: the negative features and the validation set) | Hugging Face | Downloaded at a pinned dataset commit (`985bf1b`); both `.npy` files checked against their SHA-256 (their LFS ids at that commit) before the first training uses them, and a cache filled before the pins is checked once. A mismatch refuses the run. |
| `davidscripka/MIT_environmental_impulse_responses` (270 short WAVs) | Hugging Face, streamed through `datasets` | At a pinned dataset commit (`b824a1e`). The WAVs are not hashed one by one: the commit is what holds them. |
| `fma_sample.zip`, `fsd50k_sample.zip` (background clips) | Backblaze B2, `f002.backblazeb2.com/file/openwakeword-resources/` | SHA-256 of each zip, checked before it is unpacked; a mismatch refuses the run. |
| `test-clean.tar.gz`, `test-other.tar.gz` (LibriSpeech, 0.68 GB: the speech the false-wake test listens to) | `www.openslr.org/resources/12/` | Size and SHA-256 of each (`wake_speech.py`); a file that differs is removed. Read straight from the archive, nothing unpacked to disk. A failed download fails nothing. |

What can't be pinned: the Ubuntu packages in the image (the table above),
the `datasets` library's own resolution of the impulse-response files
inside the pinned commit, and anything Hugging Face or B2 do to serve a
commit or a URL (the hashes catch a changed file, not an unavailable one).

These downloads are made from inside containers (the build, the warm
container, a training container), so they don't pass through the core's
outbound-URL check. The core gates them instead: nothing is fetched until an
admin turns training on, and under the internet answer **No** (`never`) the
card refuses to turn it on, every training is refused before its command
runs, and the update unit neither rebuilds the image nor installs the
toolkit. Answering **No** while something is already downloading stops it:
a "Turn on" job's build or data download (the download container is
removed), and a rebuild the update unit left running in the background
(the core stops that unit's `docker build`), at once and again when the
core starts. The training container runs on Docker's default network, so it
could reach the internet while it trains; nothing in it needs to once the
data is cached. What the household recorded only goes into it read-only and
into the cache volume ([Data at rest](#data-at-rest)); nothing uploads it.
Rooms take a trained model from the wake-model channel
(`GET /v1/wake-models/{file}`), and since round 6 (CORE-43) a model
trained here is served there only to the address a room that passed
pairing connects from (its live socket, or one seen in the last 30 days:
a phone checks its models before it reconnects), to a household device
(`X-Device-Token`) or to an admin; any other host gets `403`. None of the
room kinds sends a credential on that fetch, so the room's address is
what ties a download to a room. The list (names and digests) stays open,
and so do the published words, which anyone can download from where they
are published. The channel is plain HTTP, so a host that can already read
a room's traffic on the LAN can read a download too. Otherwise a trained
model leaves the server only when an admin presses **Download**
(`GET /v1/admin/wake/export/{wake_word_id}`): a zip of the `.onnx`,
`SHA256SUMS`, `MODEL_CARD.md` and `LICENSE-NOTICE.md`, with no
recordings, clip names, rooms or paths. Sharing it is allowed under
CC BY-NC-SA 4.0 with that notice. A model trained on the household's
voices holds learned weights, not the recordings, but those voices shaped
it, so sharing it is the household's call; a **Synthetic voices only**
word carries nobody's voice
([`scripts/wake_word/README.md`, section 5](../scripts/wake_word/README.md#5-licence-sharing-a-model-trained-here)).

**Adding a wake word from a file.** An admin can add a Download zip, from
this house or someone else's, under Settings → Voice → Wake words (core
`POST /v1/admin/wake/import/check` and `POST /v1/admin/wake/import`,
dashboard `POST /api/wake-words/import/check` and `POST
/api/wake-words/import`; all security tier: Bearer only, `501` before setup,
and the body is read after that check). It is a file from outside that every
room it is pushed to will load, so the core (`domovoi/wake_import.py`):

* takes at most 6 MiB, and reads only one `<name>.onnx` (4 MiB at most), its
  `.onnx.json` if it has one (64 KiB), `SHA256SUMS`, `MODEL_CARD.md` and
  `LICENSE-NOTICE.md` (256 KiB each), flat or in one folder. Any other member,
  a path, an encrypted member or a checksum that doesn't match refuses the
  whole file. Nothing is unpacked under a name from the zip: the model is
  saved under the name the admin gives it;
* reads the model's structure itself and allows only the plain operators
  Domovoi's trainer writes, in ONNX's own domain, each with only its known
  settings: no custom operators, weights kept in other files, subgraphs,
  functions or training graphs. It works out how big every step's result is
  and how much each step reads, and refuses a model that would ask a room
  device for more than a wake word does;
* loads and runs it in a separate process with a time limit and 128 MB
  of memory above what the process already uses (a Linux resource limit, a
  Windows job object; if the limit can't be set the file is refused), and
  refuses one that doesn't have a wake word model's shape or takes over
  50 ms a run. macOS offers no
  such limit: there the server watches the process and ends it at 512 MB,
  which is a weaker bound.

The model card and licence notice are shown as plain text before anything is
added, with the wake sensitivity the card suggests, held to 0.3 to 0.95 and
changeable there. A name a room already knows (openWakeWord's stock words, the
published words and their tuned copy) or one already in use is refused, and
nothing is overwritten. The word is then an ordinary trained word, served
over the signed wake-model channel as above, except that it takes no
recordings and isn't trained here; its card and notice are kept beside it
(`wake_models/<slug>.import`, in backups, never served) and go out again with
**Download**. What no check can tell: what phrase really wakes the model, how
often it wakes by mistake, or whether its card is true. Add files only from
people you trust.

**"Tune Domovoi to your household" (1.4.0).** A household can make its own
copy of the published "Domovoi" word, trained the same way plus its own
recordings (`domovoi/wake_tuning.py`). It is an ordinary trained word under
a reserved name (`domovoi_v1_tuned`, which no other word may take), so
everything above holds for it: the clips stay under `wake_clips/`, the model
under `wake_models/`, served only to this server's own rooms, household
devices and an admin over the signed wake-model channel (above: by the
room's address, CORE-43), and nothing uploads either. It is never one of the
published words: "use a published word" and the default-word download
refuse it. Its **Download** is the same admin-only zip as any trained word's,
and its model card says it includes the household's recordings and is
private. The routes (`GET /v1/admin/wake/tuning`, admin read;
`POST /v1/admin/wake/tuning`, `/tuning/undo`, `/tuning/use`, admin mutation)
sit at the trainer's own tiers. Rooms move to the copy only once it is
trained, and back with "Go back to the standard Domovoi word"; the copy
can't be deleted while rooms use it.

### How much a request may weigh

Both processes refuse a request body over 1 MiB with `413`, before it is
read. FastAPI buffers the whole body into memory before validation runs,
so without a cap one request decides how much memory the process uses,
however small the model it was going to be parsed into. A declared
`Content-Length` over the limit is refused without reading anything; a
body sent without one is counted as it streams and cut off the moment it
crosses. The upload routes — a music zip, a Piper voice, satellite media,
documents and files, a plugin zip — keep their own much larger ceilings
(`domovoi/transport_guard.py`), on top of the domain limits they already
enforced. Within those ceilings several upload handlers still hold the
whole upload in the dashboard process's memory before writing it (WEB-19,
not yet fixed): `POST /api/music/library/upload` up to 8 GiB, every member a music zip extracts up to 1 GiB, a
documents upload up to 512 MiB and a chat image up to 64 MiB before its
20 MB check — so one paired device can make that process allocate that
much in a single request. Saving a spreadsheet in place
(`PUT /api/documents/sheet/{path}`) is the same class: the whole workbook
is loaded and rewritten in memory, several times its size on disk (S6).
The Piper voice upload already streams to disk under a running budget,
and so do the Files uploads: `POST
/api/files/upload-stream` (one file per request, the body written to disk a
chunk at a time, at most 8 GiB a file) and `POST /api/files/upload`, which
copies each part from the parser's disk spool in 1 MiB chunks instead of
reading it whole. Doing the same for the rest is the fix (WEB-19, a
known limit).
`MAX_REQUEST_BYTES` moves the default.

Two smaller bounds go with it. `Intent.transcript` and `room_id` are
length-bounded, so a body that is not a spoken turn is refused by the
model instead of being carried into the router, the LLM prompt and
`intents_log`; a config push is bounded by key count. And both processes
run uvicorn with `--limit-concurrency`
(`MAX_CONCURRENT_CONNECTIONS`, default 128): over it uvicorn answers 503
rather than accepting work it has no memory for, because every satellite
WebSocket holds an utterance buffer and a frame buffer for as long as it
is open. That ceiling counts every caller together; there is **no
per-source limit** yet (CORE-15). One LAN host that opens and holds that
many connections — an idle TCP connection counts, and uvicorn never closes
one that has not sent a request — has every other client answered 503
until it lets go: satellites trying to reconnect, the dashboard, the web
process's calls into the core. It protects the box's memory, not its
availability. A per-source ceiling has to sit below the ASGI layer, which
never sees a connection that sends nothing, and has not been built; a
per-source connection limit in the host's firewall on ports 6370 and 6369
is the way to get one today. On the Windows install the Hyper-V firewall
rules can't limit connections per source, so there is no workaround there
(CORE-15, a known limit). Relatedly, a second connect for a room now **closes** the socket
it replaced (1001) instead of leaving it open and unread.

### Daily tier (LAN-trust)

The reads that tell a client what this Domovoi is and let a satellite sync
itself — health, time, handlers, capabilities, the sounds / satellite-code
/ wake-model channels — answer anything on the LAN (the core's state
snapshot, `GET /v1/admin/snapshot`, is a device read). So does everything on a fresh install, until first-run setup
completes: the pre-setup grace is what lets you set the thing up.

Acting in a room is one step up, on the device tier above, and so is every
ordinary mutation the dashboard makes: your household shouldn't log in to
ask for a song or add a calendar entry, but the ask should come from a
device the household enrolled. So is reading back anything the household
SAID — conversations, notes, chat, wake-word recordings — or what the house
keeps about a person (above). What is left on this tier is reads of
household state, the pre-setup grace and the kiosk below — and none of
those reads names a place on the server's disk: a library track's
`file_path` is relative to the music library (since 2026-10-08, WEB-16;
it used to be the absolute path, which named the operator's account, and
the library search matched that stored path, so it could be recovered a
character at a time — it matches the relative one now), as
podcasts, audiobooks and the Files registry already were. The accepted risk is now narrower and
still real — one shared household secret, no per-device identity, and
anything holding it can do everything on that tier. Keep your Wi-Fi password good; use a
guest VLAN for devices you don't trust.

### Guests on a playing room

**Owner decision, 2026-10-10, and a deliberate loosening of the October
round's device tier.** A friend's phone on the Wi-Fi, holding no household
token and no sign-in, could not find the music, let alone change it. Now a
**guest** — a request carrying no credential at all (no `X-Device-Token`,
no `Authorization`, no dashboard cookie) on a box that has finished setup —
may, for a room that is **actively playing**:

* read that room's queue, add to it, remove entries and move them;
* play one of its entries now (the queue's "play this one", Up next P4 —
  a skip by another name);
* read the room's Up next session (`GET /api/music/up-next/room/{room}`),
  without whose taste it follows (`person` is left out for a guest);
* pause, resume, skip and go back.

A guest never changes a room's Up next itself: its Autoplay switch and
"less like this" are household writes (`/api/music/up-next/sessions/…`,
device tier), and so is saving a room's queue as a playlist.

"Playing" is MPD `play` or `pause` with a current song, decided by the
**core** at the moment of each request (`domovoi/guest_queue.py`): only the
core can see MPD. Two choices here are the owner's (2026-10-11), kept
knowingly after the security review raised them:

* **A room paused for any length of time counts as playing.** A guest can
  resume a room someone paused yesterday, as long as a song is loaded.
* **A guest may remove any entry except the one playing now**, one per
  call — not only the entries guests added. Removing the playing entry
  would be a skip by the back door, so that one is refused (`403`).

A guest has no clear and no stop (each ends the room's session) and gets
nothing at all on a room that isn't playing — `403` with a sentence that
names the device token, the same answer for an idle room and for one that
doesn't exist. That is softer than "never clear, never stop" sounds: a
guest can still empty a queue one entry at a time and then skip off the
last song, which ends the room's playing; the per-call caps and the
throttle below bound how fast, not whether. A jump ahead removes nothing
by itself: Up next trims only songs the room was heard playing, never the
entries a jump passed (`domovoi/up_next/rooms.py`). Deciding "playing" never
starts anything: a room with no running player is simply not playing, and
the queue routes skip their self-healing restart of a room's player for a
guest.

| Route | Guest | Household token / admin |
|---|---|---|
| `GET /v1/admin/music/queue/{room}` (web: `GET /api/music/queue/{room}`) | Playing room only | Any room, as before |
| `POST /v1/admin/music/queue/{room}/add` (web: `/api/music/queue/{room}/add`) | Playing room only; at most 50 tracks a call, never past 500 entries in the queue (`400` / `409`); never starts a stopped room | Any room, as before |
| `POST /v1/admin/music/queue/{room}/remove` | Playing room only; one song a call (`400`); not the entry playing now (`403`) | Any room, as before |
| `POST /v1/admin/music/queue/{room}/move` | Playing room only | Any room, as before |
| `POST /v1/admin/music/queue/{room}/play` (web: `/api/music/queue/{room}/play`, Up next P4) | Playing room only; never starts a stopped room | Any room; a stopped room is left paused on the entry and told to play |
| `GET /v1/admin/music/up-next/room/{room}` (web: `/api/music/up-next/room/{room}`) | Playing room only; no `person` | Any room |
| `POST /v1/admin/music/queue/{room}/clear` | **No** (`401`) | As before |
| `POST /v1/admin/music/{pause,resume,skip,next,previous}/{room}` (web: `/api/music/{verb}/{room}`) | Playing room only | Any room, as before |
| `POST /v1/admin/music/stop/{room}` | **No** (`401`) | As before |

Around that:

* **The household switch.** `GUEST_QUEUE_EDITING` (default on, the owner's
  call; Settings → Advanced → Security) turns it off, and off is the
  old behaviour to the word: a guest gets the device tier's `401` at either
  hop. The core reads it per request; the web hop reads the live value from
  the core's snapshot.
* **A credential is judged as before.** A request carrying one in a header
  or the cookie — valid, stale, or a cookie on a write — gets exactly the
  answer the device tier gave it (`401`, cookie-only `403`, throttled
  `429`), never the guest rule. The pre-setup grace is unchanged. One
  thing that looks like a credential is not: a `?device_token=` on the
  dashboard's queue read (`GET /api/music/queue/{room}`) is not forwarded
  to the core and never was, so that caller is a guest and gets the
  guest's view.
* **Not from another site.** A guest needs no credential, so a page on any
  web site could otherwise make a browser on the LAN send a "simple"
  cross-site `POST …/skip/{room}` (no custom header, so no CORS preflight)
  and have it count. The core refuses a guest request that carries neither
  `X-Requested-With` nor `X-Domovoi-Device-Id` (`403`); the dashboard sends
  both on every call, the web hop forwards them, the kiosk sends the first.
  A household request is not asked: its credential header already forces
  the preflight.
* **The web hop never upgrades a guest.** It forwards only what the caller
  sent (`auth_forward_headers`: no credential means none on the core hop),
  plus self-asserted hints: `X-Domovoi-Device-Id` (the dashboard's browser
  id), `X-Requested-With`, and the caller's user agent as
  `X-Forwarded-User-Agent`, which the core believes only from a trusted
  proxy, like `X-Forwarded-For`.
* **Throttles.** A guest's queue edits and transport presses share a budget
  of 30 a minute per source address (`429` with `Retry-After` beyond it) at
  the core, and the web hop keeps the same budget of its own for the routes
  it gates (the queue edits and previous; the kiosk row's pause, resume
  and skip stay open there and are counted at the core). A guest's queue
  reads have a bucket of their own, 120 a minute per address, and reuse a
  room's playing / not-playing answer for a second. A household credential
  is never on either budget.
* **Blocks and bans still apply.** A queue-device block matches a guest's
  self-asserted `device_id` like anyone's, but a guest is told only that
  an admin has stopped this phone changing the queue — never the block's
  own message, which names the household device and carries the admin's
  note. And an admin can **ban a guest** (below).
* **What a guest sees.** A guest's own queue entries read "added by a
  guest" — never a device name looked up from an id it merely claimed —
  and a guest is shown no household device names, ids or times in the
  queue (the now-playing read's rule). The web hop takes "guest" from the
  core's answer as well as from what it saw itself, and either one gives
  the guest's view. The dashboard answers a guest's look at an idle room
  quietly ("Pair this phone to change a room that isn't playing"), with no
  pairing prompt nobody asked for, and has no live push (that takes a
  household credential): it re-reads every 15 s.
* **One address per guest is assumed.** The throttles and an address ban
  key on the request's source address. That holds on a LAN where each
  phone has its own address and the web hop forwards it from loopback. It
  does not hold behind anything that puts many callers on one address — a
  reverse proxy, a NAT in front of the server, or a WSL2 distro in NAT
  mode: there every guest shares one bucket (and one address ban), and on a
  Linux server a caller that reaches the core from a trusted proxy address
  can choose its own `X-Forwarded-For`. On a WSL host loopback is not
  trusted that way (the dashboard proves itself with a secret). Not an
  issue on a Linux server on the LAN.

**Guest bans — household policy, not a security boundary.** Guests never
register (an unpaired browser can't), so the core records each guest
action it lets through — the guest's self-asserted device id, its source
address, its user agent, the room and the action — in `guests_seen`
(V023; see *Data at rest*), and Settings → Phones & browsers → **Guests** lists the
last week of them with a **ban** button; the Room queue tab gives an admin
the same button on an entry a guest added. A ban (`guest_bans`) matches the
guest's device id **or** its source address, on every room, for queue
edits and transport alike, at both hops (the core checks it too, because a
guest can call port 6370 directly), and is never consulted for a caller
holding a household credential — a paired phone on the banned address is
untouched. A ban check that can't reach the database refuses the guest
(`503`). Read it as exactly what it is: the id is whatever the browser
says (clearing the browser mints a new one) and the address is a DHCP
lease (a new lease, or a second phone, is a new guest). It keeps a known
phone out of the music; it does not stop someone determined. The household
token is the real key, and turning `GUEST_QUEUE_EDITING` off closes the
door entirely. Managing bans is admin-only (`GET /api/music/guests`,
`GET`/`POST /api/music/guest-bans`, `DELETE /api/music/guest-bans/{id}`).

The video satellite's kiosk page renders unattended, with no interactive
login, so there is nobody in front of it to pair it — which is why it
**pairs itself from its own URL**: open it as
`/display.html?room=<room_id>&device_token=<household token>` (on the
satellite, set `[display] kiosk_url` to that; see
`satellite/VIDEO_SATELLITE.md`). The page stores the token the way the
pair prompt stores a pasted one (per server, in the kiosk browser's own
profile) and takes it back out of the address. A browser that already
holds a different token keeps it unless the address's token passes one
read on the device tier first (that token alone, no cookie), so a link to
`display.html` carrying a wrong token cannot unpair a paired browser. Exactly what each call on
the screen needs, named rather than implied:

| Kiosk call | Tier | What it gives away, or does |
|---|---|---|
| `GET /display.html?room=<room_id>` | Open | The kiosk page itself. It is a page, not data — everything on it comes from the calls below. |
| `GET /api/music/now-playing` | Open | What **every** room is playing right now: track, artist, album art path, elapsed seconds, and the room ids themselves. Not just the room in the query string. Not whose device queued it: `added_by` is `null` without a household credential. |
| `GET /api/satellites/{room_id}` | Device read (2026-10-08) | The room's label and its idle mode. Unpaired, the kiosk shows the room id and the clock instead. |
| `POST /api/music/pause/{room_id}` · `POST /api/music/resume/{room_id}` · `POST /api/music/stop/{room_id}` · `POST /api/music/skip/{room_id}` | Open at the web hop; **device tier at the core hop**, or a guest on a playing room | Pauses, resumes, stops or skips that room's playback — the kiosk's transport row. The web route asks for nothing, but it forwards to `/v1/admin/music/{action}/{room_id}`, which takes the household token — or, since 2026-10-10, a guest while that room is playing, for pause, resume and skip but never stop ([Guests on a playing room](#guests-on-a-playing-room)). A bare LAN request to an idle room is `403`, a stop `401`. |
| `WS /ws/state` | Household credential on the handshake | The live push (below). An unpaired kiosk is refused, so after its first read its screen does not update. |

That is the whole kiosk surface. What an unpaired client on your Wi-Fi can
do with it is see what every room is playing, and — as a guest, while a
room is playing, until an admin bans it — pause, resume or skip that room;
a stop, and anything on a room that isn't playing, needs the household
token. An unpaired kiosk is not a working
kiosk: it shows the first answer it got and then freezes, because the
live push refuses it and nothing else refreshes it. All four verbs are writes, so they
also need the `X-Requested-With` header like every other write, which
keeps a page on another site from triggering them from a browser you
happen to have open. A kiosk URL that carries the token puts the
household token in the satellite's config file and in the kiosk browser's
profile — treat the satellite's `~/.domovoi` like any other paired
device's storage.

**The speech latency summary carries only numbers, and still takes a paired
device.** `GET /v1/stats/latency` (and its dashboard proxy
`GET /api/stats/latency`, the "recent speech timings" line on the Models
page) reports how long recent voice turns took, per stage: per-stage
counts and p50 / p95 / max milliseconds, how many turns took each route
(`fast`, `qa`, ...), and the Whisper settings (model, device, compute type,
CPU threads). It reads one column, `intents_log.timings`, which the core
fills with integers and the Whisper settings, plus the row's route and
time. The one text that column can hold is opt-in: while the streaming
fast lane runs in shadow mode (`fastlane_mode`, off by default), a turn it
would have acted on also records `fastlane_text`, the closed command it
heard ("pause the music"), and the fast path it matched: its own hearing
of the words whose Whisper transcript the row's `transcript` column
already holds, kept so a disagreement with Whisper can be read later. Its
log line on the Domovoi server (`journalctl -u domovoi-core | grep
fastlane`) names both the lane's text and Whisper's transcript for those
turns. The summary reads the lane's counts and milliseconds and never
those two keys. No transcript, no reply, no person and no session is
read, so none can be returned. What it does reveal is that turns
happened, when (by narrowing `since`) and in which room (by naming it):
`?room=kitchen&since=<thirty seconds ago>` says whether somebody just
spoke in the kitchen. Since 2026-10-08 that makes it a household read,
like the room's session list it used to duplicate: `require_device_read`
at both hops (the household token, an admin session or the dashboard
cookie; `401` otherwise; the pre-setup grace kept). It was open by the
2026-09-28 decision, so a person tuning Whisper could read it without a
credential; a paired dashboard still can, and the route-walk pins both
routes to the household tier.

**Device identity is self-asserted, and the room-queue blocklist depends on
it.** A browser or phone introduces itself with an id it generates locally
(`POST /api/devices/register`, itself device tier now), and the server takes
that at face value — one household token says the device belongs to the
house, not which device it is. So the queue and files blocklists (see the
table below) are
*household policy*: they apply where the dashboard and the app ask, they
reliably keep a known device out of a room's queue, and someone determined
can claim a different id. The core's own queue routes now want the household
token too, so a caller without it can't use them; but the blocks are checked
only on the dashboard's routes (port 6369), not by the core, so a blocked
device that holds the household token can still call port 6370 directly and
skip them. And the queue block covers
the routes that REPLACE a room's queue as well as those that edit it
(2026-10-08, WEB-11): play, play-track, the browser player's cast
(play-tracks) and play-playlist refuse a blocked device with the block's
message, identifying it from the body, `X-Device-Id`, `?device_id=` or the
registration cookie, as the files door does; before, a blocked tablet had
its "add to queue" refused and simply cast over the whole queue instead.
The transport verbs (pause, resume, stop, skip, previous) are not covered,
by decision: they move the playhead, not what is queued, and they are the
kiosk's buttons. A **guest** ban (2026-10-10) does cover a guest's
transport presses as well as its queue edits; it is the same kind of
household policy, keyed on the same self-asserted id plus the guest's
address. Binding a device id to a
per-device credential would close that; nothing does yet. The same goes for the chat's message details: "sent from" names the
device id the sending client put on the message (kept only when it is a
well-formed id), which any household-token holder can set to another
device's.

**Links that come from outside are opened only when they are web links.**
Feed articles (News) and a provider plugin's now-playing `source_url` are
data the household did not write. The core stores an article link only when
it is an absolute `http(s)://` URL — anything else is dropped at ingest and
the story is kept without a link — and both clients re-check the scheme on
their own before acting: the dashboard renders a hyperlink only for
`http(s)`, and the Android app hands a link to the system browser only when
it is `http(s)`, never any other kind of intent.

### Outbound-fetch tier

Several features make the server fetch a **caller-chosen URL**: media
acquisition (`POST /v1/admin/music/add-by-url`), a podcast feed and its
episode files, a news feed, an internet radio stream (the browser proxy, the rooms'
players' relay and the song sampler), a model pull. A plugin that plays a remote URL in a room asks the core
for a relay URL (`sdk.playback.relay_url`, SDK 1.17) instead of handing
the room's player the URL, so the player never fetches it and the
core's own fetch makes every check below; the URL is fixed when the
relay token is minted, so the relay is not a proxy anyone can point. A
plugin written for an older core plays the URL directly, as before. A server that fetches what it is told to
is a server-side request-forgery surface — the thing it can reach that you
cannot is *everything else in your house*, plus its own admin endpoints on
localhost. Two rules apply.

**Who may ask** (`domovoi/admin_auth.py::check_outbound_fetch`, for
add-by-URL):

- An admin session passes outright.
- Without one, the URL must match an **installed media-provider plugin's
  allowlist** (its registered `url_matcher`), **and** the caller is limited
  to **10 URL requests per 60 seconds per source IP**.
- Anything else is refused.

Podcast subscribe/poll, news feed attach/re-test and the radio plugin's
station writes (favorite, play, a stream-URL edit, the simulcast lookup)
sit on the device tier; model pull, cancel and delete on the admin tier.

A podcast subscribe by feed URL reads the feed once before storing it (to
refuse a web page). That read is paced by the same per-source limit (an
admin passes; anyone else gets the 10-a-minute budget, `429` past it, with
no allowlist: the address is checked by the rules below first), at most
**3 run at once** house-wide (one more is `503` "busy, try again"), and the
fetch itself has the 6-second budget the subscribe waits, so a slow server
can't hold one of the web process's shared threads after the answer went
back.

**Where the server will go** (`domovoi/net_safety.py`, used by every
fetcher — the podcast poller, the news fetcher, the radio stream relays
(the browser's, and the core's player relay for any plugin's room play) and sampler, the model pull):

- `http` and `https` only. Not `file:`, not `concat:`, nothing else — the
  radio sampler never hands ffmpeg the station URL at all: it opens the
  stream through these same rules and feeds ffmpeg the bytes on stdin under
  `-protocol_whitelist pipe`, so the tool cannot resolve a name, follow a
  redirect or open a playlist's segment URLs on its own. It refuses a
  playlist, and the browser relay serves only audio (as a download with
  `nosniff` and a sandbox policy, never as a page of the dashboard).
- Every hostname is resolved, and the URL is refused when **any** address it
  resolves to is loopback, link-local (including `169.254.169.254`), RFC
  1918, CGNAT, an IPv6 ULA, multicast or unspecified. The shorthand
  spellings resolvers accept (`127.1`, `0x7f000001`, `2130706433`) and the
  IPv6 forms that wrap an IPv4 (`::ffff:10.0.0.1`, 6to4, NAT64) are read as
  the address they denote, not as text.
  **A limit:** a global IPv6 address is public by this rule, including the
  server's own and its neighbours' on a home network that hands out global
  IPv6. A feed or a redirect naming one of those (`http://[that address]:6370/`)
  is fetched: a blind GET at a device in the house, which anything on the
  home network can already reach. Nothing checks the prefixes on the
  server's own network interfaces. (This is the rule for what the server
  fetches. Who counts as a visitor from outside is judged differently: see
  [Reaching your house from outside](#reaching-your-house-from-outside).)
- The connection is then opened to one of the addresses that check judged,
  **not to the name again**. Left to itself an HTTP client looks the name
  up a second time when it connects, and a name whose DNS answers
  differently on each query (rebinding: a public address for the check,
  `127.0.0.1` or a LAN address for the connect) would pass the check and
  reach a service on the box. The name still travels in the `Host` header
  and as the TLS server name, so the site sees an ordinary request and its
  certificate is checked against the name. The one endpoint fetched by the
  name you wrote is an `OUTBOUND_ALLOW_HOSTS` entry (you named it, and the
  check does not resolve it). A tool that opens its own connection (ffmpeg
  in the radio sampler) is outside this guarantee.
- Redirects are followed **one hop at a time** (five at most), each target
  re-checked — and its connection pinned the same way — before it is
  opened: a public URL cannot bounce the server into your LAN. One gap in
  the certificate check, not the address check (REV-21, a known
  limit): within one fetch, two https hops whose names share an address
  reuse the first hop's TLS connection, so the second name's certificate
  is not checked; each hop's address is still vetted. A fresh connection
  per hop when the name changes is the fix.
- Every fetcher caps how many bytes it will read, so a "feed" that is really
  a firehose stops instead of filling the disk.

Endpoints that only *store* a URL for later (subscribe to a feed, favorite a
station) apply the same rules, minus the "must resolve right now" part, so a
household that is offline can still save one; the fetch itself resolves and
re-checks. None of this replaces network segmentation — it is the server
declining to be your attacker's proxy.

**When the server is told to stay off the internet**
(`INTERNET_ACCESS=never`, the **No** answer in Settings → Privacy → Internet — see
[The internet switch](#the-internet-switch-what-it-closes-and-what-it-cant)),
the same check refuses every URL whose host is not on this box or the house
network, **before** resolving it: under `never` a public name is never even
looked up, because a DNS query is egress too. "On the house network" is
judged from the URL as written (an IP literal in a private, loopback or
link-local range; `localhost`; a single-label name; a `.local`, `.lan`,
`.home.arpa`, `.internal`, `.localdomain` or `.localhost` name). An
`OUTBOUND_ALLOW_HOSTS` entry survives `never` only if it is local by that
same rule, so a public name in the allowlist cannot punch through. Saving a
URL for later still works.

**The one exception, and it is yours to grant** (`OUTBOUND_ALLOW_HOSTS`,
empty on every install unless you set it). Some households genuinely do
host something on the box or the LAN they want Domovoi to fetch — a feed
mirror, a self-hosted registry, a test harness serving its own fixtures.
List those endpoints, comma-separated, in your `.env`:

```
OUTBOUND_ALLOW_HOSTS=127.0.0.1:6391,feeds.home.arpa
```

What an entry does and does not buy:

- It is matched against the host **as written in the URL**, never against
  what a name resolves to. Allowlisting `127.0.0.1:6391` therefore does
  *not* allow `http://something-an-attacker-owns.example/` merely because
  its DNS points at `127.0.0.1` — the rebinding hole a resolved-address
  allowlist would open.
- The match is **exact** after lower-casing: no wildcards, no subdomains,
  no substrings. `feeds.home.arpa` does not cover
  `evil.feeds.home.arpa`, and `127.0.0.1` does not cover `127.0.0.10`.
  An IP written in a shorthand spelling (`127.1`) is read as the address
  it denotes, so it matches the same entry — it is the same endpoint.
- The **port** compared is the one in the URL, or 80/443 by scheme. An
  entry with a port opens only that port (`127.0.0.1:6391` leaves
  `127.0.0.1:6370`, Domovoi's own admin API, refused); an entry with no
  port opens every port on that host, which is a much bigger hammer —
  prefer `host:port`.
- It relaxes the address rules and nothing else. `http`/`https` only
  still holds, every redirect hop is still checked against the same list,
  and the byte caps still apply.
- For printers and scanners it counts only for an address an admin types
  in Settings; a printer announced on the network or found by the sweep
  never uses it ("Printers and scanners", below).

`OUTBOUND_ALLOW_HOSTS` is **server configuration**: it is read from the
environment or `.env` and is deliberately absent from the dashboard's
editable-settings registry, so no HTTP request — not even an
authenticated admin's — can add an entry to it. Changing it takes effect
without a restart, and the server logs a warning naming the endpoints it
will now fetch, so an allowlist is visible to anyone reading the log
after an incident.

### Admin tier

Everything that executes code or rewrites configuration. Details next.

### What the server publishes to the LAN

**The network name is a convenience, not proof of which server you
reached.** The server announces `domovoi.local` (or `domovoi2.local`, or a
name set in Settings > System > Advanced) with its own small mDNS
responder: the core on Linux, DomovoiHost on the Windows install
(`domovoi/lan_name/`, `windows/common/MdnsResponder.cs`). Anyone on the
LAN can answer for any `.local` name, before Domovoi does or instead of
it, so nothing rests on the name: satellites resolve it and then check the
server's key at the address they reached (see *Server identity*), and the
phone apps keep the address they paired with. On a network you don't
trust, type the server's address, or use the paired app, before you sign
in as the admin. The responder answers only for its own name, parses what
the LAN sends with a per-packet budget and at most a couple of hundred
packets a second, ignores packets from outside the LAN adapter's subnet
(and, on Linux, from any other interface), and sends a goodbye when it
stops. It can be turned off in the same Settings row.

The core also tells each satellite that has finished its handshake the
names this host answers to on the LAN (`server_names` in `ready`: the
network name it holds, such as `domovoi.local`, then `<hostname>.local`),
so the satellite can find it again by name when its address moves; a satellite announces itself as `domovoi-<room>.local`
over mDNS (avahi on Pi OS), which is also its host name and what the
router lists. Neither is new exposure: avahi publishes both host names on
any stock install, and a name is only ever a hint the identity check
settles (see *Server identity*).

Only three kinds of port face the LAN from Domovoi's own stack: the core
(`6370`), the dashboard (`6369`) and each room's MPD **stream** port
(`8050`, `8051`, …) that the satellites fetch audio from, plus the
dashboard's **short address** on port `80` described next. (A plugin that
runs a server in a container, such as Jellyfin, RomM or Kiwix, publishes
that server's own port too. Looking for printers binds UDP 5353 for a few
seconds and answers no one; the network name above keeps UDP 5353 open and
answers for its one name only. On the Windows install, the firewall rules that
let the LAN in name Domovoi's ports and your home subnet only.) Everything
else the stack runs — Postgres
(`6432`), Letta (`6283`), SearXNG (`6888`) and each room's MPD **control**
port (`6650`, `6651`, …) — is published on `127.0.0.1` only, so a device
on your Wi-Fi cannot open the database, drive the chat agent or control a
room's player directly; it has to go through the core or the dashboard
and whatever tier those apply. A per-room MPD container created before the
loopback bind existed is recreated on the core's next start (its data
volume is kept; that room's playback stops once).

Each room's player runs confined like Domovoi's other containers (round 7,
R7-SUPPLY2-3): as the core's own account rather than root (the account
that can read the media library), with no capabilities, no new
privileges, a read-only root with a small no-exec `/tmp`, at most 1 GB of
memory and 128 processes. Its data volume (database, queue, playlists) is
handed to that account by a one-off container of the same image that may
only change owners and has no network. A room made before this is made
again with these settings like a room on an older `mpd.conf`: at the
core's start when it is quiet, otherwise once it has been stopped or
paused for a minute. Its queue and place are kept. A file in the library
that only root could read before (mode 0600 by another account) is no
longer readable by the player.

### The short address (port 80): a redirect and nothing else

So a person can type `domovoi.local` without `:6369`, the dashboard
process also listens on port `80` (1.4.0, `web/backend/short_address.py`)
and answers every request with a `302` to the **same host** on `6369`,
path and query kept. It is a few lines of asyncio, not a second web app:
it reads one request head (8 KB at most, 5 seconds at most, 64
connections at once), never a body, never reads or logs a cookie (the
dashboard cookie is sent to every port of the host, this one included, and
is ignored), serves no file and no API, and closes every connection after
one answer.

* **Never an open redirect.** The redirect keeps the host the browser
  asked for, and only when that host is this server's own: the address the
  connection arrived on, its host name, its network name (with and without
  `.local`, and the one the core holds now, `domovoi2.local` say), an exact
  name in `TRUSTED_HOSTS`, or `localhost` from the server itself. Any other
  `Host` (or none, or two) is a `400` whose text names this server's own
  address. The request target must be `/path?query` in printable ASCII; an
  absolute URL, `*` or a control character is a `400`, so nothing can
  point the `Location` elsewhere or split the header (including a newline
  at the very end, which a pattern ending in `$` used to let through:
  every validator now ends in `\Z` or uses `fullmatch`, CORE-46, round 6,
  and `domovoi/tests/test_regex_anchors.py` keeps it so). A `Host` with a
  port other than 80 is refused too.
* **GET and HEAD only.** Every other method is a `405` with
  `Allow: GET, HEAD`; nothing is ever forwarded to the dashboard, so a
  form posted to port 80 goes nowhere.
* **Temporary, uncached.** `302` with `Cache-Control: no-store`, so a
  browser never remembers it: when port 80 later belongs to something else
  of the household's, nothing is stuck pointing at Domovoi.
* **Only when port 80 is free.** The bind at start is the probe. If
  anything else holds the port (a Pi-hole, a web server, IIS or another
  HTTP.sys program on the Windows install's PC), Domovoi leaves it alone
  and Settings says "Short address off: something else on this computer
  uses port 80." An admin switches it off or on in Settings → System →
  Advanced → Short address (`PUT /api/short-address`, admin tier; kept in
  `~/.domovoi/short_address.json`). Off frees the port at once.
* **One capability, for the dashboard alone.** Binding a port below 1024
  needs `CAP_NET_BIND_SERVICE`. The dashboard's unit
  (`scripts/linux/units/domovoi-web.service`) grants that one capability,
  its bounding set cut down to the same one, with `NoNewPrivileges=yes`
  and the rest of its sandbox unchanged; an install from before 1.4.0 gets
  it from its next update as the drop-in
  `domovoi-web.service.d/50-domovoi-short-address.conf`
  (`scripts/linux/apply-update.sh`). The process clears its ambient set at
  start, so the programs it runs (ffmpeg, the office converters, a
  plugin's helper) don't inherit it. The core and database units hold no
  capability at all. On the Windows install, Setup adds the Hyper-V
  firewall rule `Domovoi-ShortAddress-80` (your home subnet only, removed
  on uninstall like the others) only while the short address can use it:
  its switch on (as DomovoiHost last read it from the distro, every 30
  seconds, as the service user, into `host-state.json`) and no Windows
  program on port 80. Otherwise Setup and every update leave it out and
  remove an earlier one (WIN-10, round 6). The rule matches every WSL VM,
  so while it is there a household distro of your own in mirrored mode
  listening on port 80 is reachable from your subnet too. DomovoiHost is
  not an administrator and can't change the firewall, so switching the
  short address off takes the rule away at the next update, not at once
  (`Remove-NetFirewallHyperVRule -Name Domovoi-ShortAddress-80`, as an
  administrator, does it now). Setup only reads what holds port 80 and
  `netsh http show urlacl` for its log: it never changes a URL reservation.
* **No new egress.** It sends nothing anywhere; it answers browsers on
  your network.

### Uploads and dependencies

Browser uploads into the library (`POST /api/music/library/upload`) accept
zip archives; an archive is refused with `413` before anything is inflated
when it declares more than 5000 members, a member over 1 GiB, or more than
4 GiB in total. The third-party packages that parse what comes in over the
network (`starlette`, `python-multipart`, `requests`, `urllib3`,
`pillow`) carry one-way version floors in `pyproject.toml`.

A Linux server installs its Python packages from
`requirements-linux-py314.lock`: the core, the dashboard, the
`real-clients` and `voice-profile` extras (no torch since 1.3.0),
each at an exact version with its SHA-256s, for CPython 3.14 on x86_64
([LINUX_HOST.md, Install](LINUX_HOST.md#install)). pip refuses a download
that doesn't match its hash, and the packages that publish only source are
built against hash-checked build tools rather than ones fetched unchecked
for the build. `scripts/linux/provision.sh` — the one-command install on a
fresh Linux box, and the Windows installer's distro — installs from the
lock and opts the box in to locked updates (`DOMOVOI_USE_LOCK=1` in
`/etc/default/domovoi-update`); a server built by hand opts in itself
([LINUX_HOST.md, The hash-pinned lock](LINUX_HOST.md#the-hash-pinned-lock)).
Once opted in, the update unit's re-sync installs from the same lock, so a
tampered package fails the update and it rolls back. What is not
hash-checked, said plainly (OPS-9, a known limit):

- **An update on a box that hasn't opted in.** A server built by hand
  without `DOMOVOI_USE_LOCK=1` (or one whose administrator set it to 0)
  re-syncs from the index, unchecked, as it did before the lock existed;
  its step says the lock is there.
- **Another Python or platform.** With no lock for the venv's Python (an
  older Ubuntu, a `uv`-installed 3.13, a core run natively on Windows
  rather than in the installer's distro), pip's resolver installs
  whatever the index serves within the floors. On a box that opted in,
  the update unit records that re-sync as a `warn` step and Settings →
  About & updates shows **lock not applied: <reason>**, so the opt-in never turns
  itself off silently.
- **Extras outside the lock** (`cuda`, `fastlane`, `shazam`, `chat`) go
  through the resolver too, when you add them. (`cryptography`, the
  `signing` extra until 1.3.0, is a core dependency in both locks now.)
- **The `dev` lock** (`requirements.lock`, core + `dev`, Python 3.12) is
  the suite's set, not a server's.
- **A plugin's own lock** is hash-checked by the plugin installer
  ([PLUGIN_DEVELOPMENT.md](PLUGIN_DEVELOPMENT.md)). A spare Linux or
  Windows computer enrolled as a room installs its Python packages from
  hash-pinned locks (`satellite/scripts/install-pc.sh`,
  `satellite/win_install.py`); a Raspberry Pi card does not yet (SAT-11, a
  documented limit until the cards are re-flashed): the server downloads
  the card's wheels, the `openwakeword` package among them, without
  `--require-hashes`, the card's first boot installs them without it, and
  its stage 2 retries online. The XVF3800 tool is pinned by commit and SHA-256. The wake-word base models
  are pinned by SHA-256 and size on the server, which fetches every one
  and refuses to prepare an offline card unless the cache holds all of
  them verified; stage 2 on the satellite checks them again against the
  same pins, and runs openWakeWord's own download only for a card that
  carries no models (prepared with offline off), deleting anything that
  download brings that the pins don't vouch for.
- **The wake-word trainer image and the NVIDIA Container Toolkit** have
  pins of their own and gaps of their own (PyPI by version only, Ubuntu's
  packages and the training data unpinned):
  [Wake-word training: the GPU runtime, the trainer image and what it downloads](#wake-word-training-the-gpu-runtime-the-trainer-image-and-what-it-downloads).

### Signed updates: what they bound

A Linux server (and the Windows install's distro) runs Domovoi out of a git
checkout that belongs to the service user, and its update unit runs as
root. Root takes nothing from that checkout but **the verified copy of a
commit** ([LINUX_HOST.md, The update verifier](LINUX_HOST.md#the-update-verifier)):
before every update or Restart, a root-owned verifier fetches HEAD into a
mirror only root can write (every object checked; the checkout is read by
`git upload-pack` running as the service user, never by root), verifies
its SSH signature there while signed updates are enforced, and writes the
commit's `scripts/linux` and `docs/LINUX_HOST.md` into
`/run/domovoi-update/<sha>`, plain files only. The update script, its
helpers, the units, the drop-ins, the verifier itself and the compose
file the search helper starts from all come from that copy; so do
`provision.sh`'s reads on every run, and a by-hand
`install-update-unit.sh` run from the checkout re-runs itself from it.
What root hands to Docker (the room image's build, the search helper's
compose) runs as the service user. Root's git never follows a replacement
object or a graft. Said plainly:

- **With signed updates enforced** (`/etc/domovoi/allowed_signers`,
  [LINUX_HOST.md, Signed updates](LINUX_HOST.md#signed-updates)), root runs
  only commits signed by a listed key: neither an upstream compromise (a
  stolen token, a merged pull request) nor code running as the service user
  (the core, the dashboard, a plugin) can choose what the update runs as
  root. An edited, hidden (`skip-worktree`) or symlinked file in the
  working tree changes nothing; an unsigned commit is refused before any of
  it runs as root. A refusal does not move the checkout back, though: a
  pull that skipped the core's check (a bare `git pull` by hand) leaves the
  unsigned commit's files on disk, and the core and the dashboard, which run
  from them as the service user, start from them at their next restart (a
  reboot or a crash as much as a Restart). The refusal says so when HEAD is
  not the commit last installed, with the command that moves the files back
  (R7F-UPDATE-1). The dashboard's own pull checks the signature, and on
  `stable` the signed release, before it moves the tree.
- **Without them** (the default until signing is switched on), the copy is
  simply the commit HEAD names. Edits that aren't committed still change
  nothing root runs, but anyone who can write the checkout (code running as
  the service user included) can commit and move HEAD, and that commit
  runs as root at the next Restart. Turning signing on is what closes it.
  The branch pin (`DOMOVOI_UPSTREAM_BRANCH`) is no bound here either: it is
  checked against the branches the checkout last fetched, which that user
  can rewrite.
- **On `stable`, signed releases only** (from 1.5.0, R7-SUPPLY-3; owner
  decision 2026-11-30). Whatever the allowed-signers file says, a box
  following `stable` installs only a commit that a signed release names:
  the release's manifest, signed with Domovoi's release key (the one
  `install.sh` pins), must name that commit. The core checks it before the
  pull moves the tree, and root's verifier checks it again, with its own
  copy of the key, before anything of the commit runs as root (a checkout
  moved there some other way keeps its files, as above); the manifest
  reaches root as two refs fetched with HEAD, and only its signature is
  trusted. So a stolen GitHub token or a compromised maintainer session
  that moves `stable` to a commit no release signed gets nothing onto a
  default house: "This update isn't signed, so Domovoi won't install it."
  What this still trusts: the release key and the release run that uses it
  ([The release pipeline](#the-release-pipeline-what-githubs-settings-bound-and-what-they-dont)),
  and an older signed release is still a release (below). The commit a box
  last applied may restart as it is. An install that asks for `stable`
  when the repository has no `stable` branch is refused; it never falls
  back to `main`.
- **A refusal leaves the checkout where it found it** (R7F-UPDATE-1).
  Root runs nothing of a refused commit, but the core runs its Python
  from the checkout, so after a `git pull` by hand a restart outside the
  update unit (a reboot, systemd starting a core that ended) would run
  code that was never verified as root. From 1.6.0 the Version card says
  so while the last update was refused and HEAD is not the commit the
  unit last applied, and offers **Put the files back**: an admin's, at
  the security tier (Bearer only, 501 before setup), confirmed every
  time, never automatic. The core does it as the service user
  (`git reset --keep` to the commit in root's `applied_sha`), and
  refuses while tracked files have local changes. It is no new power:
  the service user can already move its own checkout; the offer only
  makes the safe direction one press for the household.
- **A hand-made install checks no signature.** `git clone` and then
  `provision.sh` by hand trusts that clone, the same as running any script
  from it. Nothing checks that the commit is a signed release. `install.sh`
  and the Windows and Mac Setup do check it. Later updates on `stable` are
  checked either way.
- **The development channel is unsigned, by choice.** A box on `main`
  (Settings → Updates, **Development channel (unsigned)**, off by default,
  warned as "Development updates aren't signed. Use them only if you test
  Domovoi for Coders Farm.") updates to the tip of `main` with no release
  signature, as every box did before 1.5.0: whoever can push to `main` can
  run code as root there at the next update. Only TLS to GitHub protects
  it. Houses that followed `main`
  before 1.5.0 keep doing so, and are told once. Which channel a box is on
  is the service user's word (the checkout's upstream), as the branch pin
  is: that user is root-equivalent through Docker already (below), so the
  rule bounds the repository, not the box's own accounts.
- **What signing doesn't bound yet: an older signed commit.** Moving HEAD
  back to a commit that was signed then, and has since been fixed, is not
  refused (a rollback needs older commits). Nothing bounds it today, not
  even in the releases made since signed updates came in: a later release
  may.
- **What signing doesn't bound: the service user's own processes.** Code
  running as the service user can still change the core, the dashboard and
  the plugins that account runs (their code is in its checkout and its
  home), and through them everything those can do. The verifier keeps that
  code from root through the update, not from them.
- **The `docker` group is root-equivalent.** The service user is in it
  (Postgres, the music players and the helpers run in containers it
  starts), so code running as that user can reach root through Docker
  without any update. That is a property of Docker, not of the update
  path, and the reason the update unit's own root steps were never the
  only way in; it is why the service user must not be a login anyone
  shares.

### The release pipeline: what GitHub's settings bound, and what they don't

What a release is checked against is decided partly in this repository and
partly in GitHub's settings, which no file here can change. As of round 6
(OPS-21, OPS-22, 2026-11-17):

- **Provenance comes only from a release run.** The release workflow's
  `attest` job attests the files its own signing job listed in
  `SHA256SUMS`, in a run the owner approved through the `release`
  environment. The `attest_published` box, which ran `attest` alone with no
  approval and attested whatever `SHA256SUMS` a published release held, is
  gone (OPS-21).
- **The verify command is the strict one.** Every release page and
  [SECURITY.md](../SECURITY.md#verifying-a-release) print
  `gh attestation verify <file> -R coders-farm-official/domovoi --signer-workflow coders-farm-official/domovoi/.github/workflows/release.yml --source-ref refs/heads/main`.
  Without the last two options any workflow in the repository can make an
  attestation that passes, including one pushed on a branch by anyone with
  write access (OPS-22). Release pages published before this change
  (1.3.0 and earlier) still print the short form.
- **Known limit: a pull request decides its own required check.** `main`
  takes changes only through pull requests, and the one required check,
  `ci passed`, is a job in `.github/workflows/ci.yml` as the pull request
  itself has it. A pull request that edits `ci.yml` (or the release
  workflow, or `scripts/release/`) can make that check pass; since
  2026-11-29 it still needs one approving review from a maintainer other
  than its author, so that reviewer is the gate (a reviewer who doesn't
  read the workflow diff lets it through). A change to the signing
  job's code then runs with the signing secrets at the next release the
  owner approves; the approval is the one gate in between, and it shows the
  run, not the diff since the last one.
- **One approving review per pull request** (owner decision 2026-11-29;
  before, from 2026-11-17, nobody had to review anything). Every pull
  request needs one approving review from a maintainer other than its
  author, and auto-merge merges it once both that review and the required
  `ci passed` check are in. Known limit: there is no `CODEOWNERS`, so any
  maintainer's approval counts, for the release and signing code too.
- **Known limit: `stable` has no rule of its own.** The one-line Linux
  install fetches `stable` and runs it as root. The release run moves it
  (fast-forward only, never forced), and nothing on GitHub refuses a force
  push or a deletion there. A deleted `stable` makes new installs stop;
  they never fall back to `main`.
- **Where the release key lives.** Releases are signed with a key held as
  a secret of the repository's `release` environment in GitHub Actions.
  The key is used only after the maintainer approves a release run. So
  signed updates protect a house on `stable` from anything short of a
  takeover of the maintainer's own GitHub account (which uses two-factor
  sign-in), or code merged to `main`, which runs in the release job while
  the key is loaded (`scripts/release/finish_release.py` runs from
  `main`'s tip). A house on `main` is not covered by signatures; it relies on
  TLS to GitHub only. [SECURITY.md](../SECURITY.md#where-the-release-key-lives)
  says the same.

**Options for the owner** (none changed by this repository; each is a
GitHub setting):

1. A `CODEOWNERS` file naming the owner for `.github/`, `scripts/release/`,
   `android/scripts/` and `windows/installer/`, with "Require review from
   Code Owners" on the `main` rule. Every change already waits for one
   maintainer's approval; these would wait for the owner's. The cheapest
   real fix for the first two limits.
2. Keep the "no force push" and "no deletion" rules on `main` and `stable`
   switched on always, including while a release runs. The pull-request
   rule stays on too: the release workflow commits the app's
   `android/release.json` on `release/v<version>` and opens a pull request
   into `main` for it (docs/CONTRIBUTING.md, "Releasing"); only the local
   fallback's app path pushes `main` itself. The release never
   force-pushes or deletes, so these never get in its way.
3. Make the required check come from `main`, not the pull request: a
   ruleset "required workflow" (an organization feature, once the
   repository moves to Coders Farm) runs `ci.yml` as `main` has it.
4. Before approving a release run, compare `release.yml` and
   `scripts/release/` with the last release's tag
   (`git diff v<last>..main -- .github scripts/release`); the approval
   screen doesn't show it.

## What the admin password actually gates

Verified against `domovoi/admin_auth.py`, `domovoi/auth.py`, and the route
declarations in `domovoi/main.py`, `domovoi/plugins_runtime/installer.py`,
and the web backend. The list is deliberately short — the point of the
admin tier is code execution and configuration, not day-to-day use.

| Surface | Endpoints | Behavior before first-run setup |
|---|---|---|
| **Plugin management** (install pipeline = code execution) | `POST /v1/plugins/install`, `/v1/plugins/install/{staged_id}/confirm`, `/v1/plugins/{slug}/enable`, `/disable`, `/uninstall`, `/upgrade`, `/v1/plugins/updates/check` | **Fails closed** — 501 until an admin password exists. Local development uses the `domovoi plugin dev` CLI, which never crosses HTTP. |
| **Configuration** (values include plugin secrets, so *reads* are gated too) | Core: `GET/POST /v1/admin/config`. Dashboard: `GET/PATCH /api/config/editable` (which forwards your credentials to the core — both processes enforce the gate independently). | **Writes fail closed** — 501 until an admin password exists (a write can point the core at another database or change what it runs). Reads keep the pre-setup grace so a fresh install can finish setup. |
| **Service restart** (bounces `domovoi-core` + `domovoi-web`, or starts the root `domovoi-update.service` where it is installed) | Core: `POST /v1/admin/version/restart`. Dashboard: `POST /api/config/version/restart`. | **Fails closed** — 501 until setup. |
| **Update channel** (stable or main: which branch every later pull, and so the update unit's root run, follows; never moves the code itself) | Core: `POST /v1/admin/version/channel`. Dashboard: `POST /api/config/version/channel`. | **Fails closed** — 501 until setup. Only `stable` and `main`, and only those `DOMOVOI_UPSTREAM_BRANCH` in root's `/etc/default/domovoi-update` allows (the update unit refuses any other branch itself). The pin binds the dashboard and catches mistakes; the service user can rewrite its own `.git` refs, so only signed updates bound what root runs. In the dashboard `main` is the **Development channel (unsigned)** switch; on `stable` only signed releases install (core and root both check). |
| **Development-channel notice** (the one-time "Your house follows development updates, which aren't signed" on a house that followed `main` before 1.5.0) | Core: `POST /v1/admin/version/dev-notice/dismiss`. Dashboard: `POST /api/config/version/dev-notice/dismiss`. | **Fails closed** — 501 until setup. Only stops the notice coming back; changes nothing else. |
| **Satellite code push** (makes a Pi download and run fresh code) | Core: `POST /v1/admin/satellite/upgrade`. Dashboard: `POST /api/satellites/{room_id}/upgrade`. | **Fails closed** — 501 until setup. |
| **Satellite pairing reset / preseed / delete** (lets the next device re-pair as a room; mints a room's token; frees a room name) | Core: `DELETE /v1/admin/satellites/{room_id}/pairing`, `POST .../pairing/preseed`, `DELETE /v1/admin/satellites/{room_id}`. Dashboard: `POST /api/satellites/{room_id}/pairing/reset`, `POST /api/satellites/pending/{id}/adopt`, `DELETE /api/satellites/{room_id}`. | **Fails closed** — 501 until setup. |
| **Satellite media preparation** (builds the code and the first-boot scripts a Pi will run as root) | Dashboard: the whole `/api/satellites/media/*` router. Reads (`/status`, `/targets`, `/jobs`) take an admin **read** — `/jobs` lists the ids that name a build, and `/targets` enumerates the drives plugged into this server. The two reads that hand out a secret, `/jobs/{id}/credentials` (the setup network's key and the console login) and `/jobs/{id}/download` (whose `claim.json` a program on this PC can trade for that key), are **Bearer-only** since security review round 7 (R7-ROUTE-2): the cookie reaches every port of the server's host, so it alone is `403`. Writes (`/prepare`, `/cancel`, `/cache/refresh`) stay Bearer-only. | Pre-setup grace. The **downloadable zip carries no plaintext passwords**: `userconf.txt` holds the console password's hash, and the setup-AP key and console login are shown once in the dashboard from process memory. A card written directly to a **drive** still carries `domovoi/ap.json` and `domovoi/console.json` — stage 1 reads the first to raise its setup network, and anyone holding the card can read either anyway. |
| **Device token** (the household credential) | Core: `GET /v1/admin/device-token` (Bearer-only since 2026-10-14), `POST /v1/admin/device-token` (set a chosen one), `POST /v1/admin/device-token/rotate`. Dashboard: the same three at `/api/auth/device-token[/rotate]`. | **Fails closed** — 501 until setup (and the token is rotated when setup completes). Reading, setting and rotating are all Bearer-only: the dashboard cookie alone reads nothing here (it reaches every port of the host — see [Staying signed in across a reload](#staying-signed-in-across-a-reload)). |
| **Satellite approval and rejection** (binds a parked device to a room for good, or drops its request) | Core: `POST /v1/admin/satellites/approvals/{room_id}/approve`, `/reject`. Dashboard: `POST /api/satellites/approvals/{room_id}/approve`, `/reject`. The list of parked requests is an admin **read** (Bearer or cookie). | **Fails closed** — 501 until setup (2026-10-08, REV-32). With strict pairing the default, a satellite that connects to an unclaimed core parks; before this, any LAN host could park a device of its own there and approve it with no credential, and that pairing outlived the setup. Finish first-run setup, then approve. |
| **Satellite support sessions** (an admin's shell on one satellite, as its service account; see [Support sessions](#support-sessions-an-admins-shell-on-one-satellite)) | Core: `POST /v1/admin/satellites/{id}/support/open` and `/support/allow` (security tier, a password sign-in within 5 minutes, and for open the password typed again), `/support/disallow` (admin), `POST /v1/admin/support-sessions/{id}/end` (device tier), the audit list and transcripts `GET /v1/admin/support-sessions[/{id}/transcript]` (security-tier reads, Bearer only), `DELETE` (security tier). Dashboard: the same under `/api/satellites/{id}/support/*` and `/api/support-sessions/*`. | **Fails closed** — 501 until setup. A session minted from a phone grant never opens one. |
| **Chat-tool resync** (regenerates and uploads tool source to the chat agent) | `POST /v1/admin/chat/resync` | Pre-setup grace. |
| **Command recordings for tuning** (audio of what was said in a room an admin opted in; see [below](#command-recordings-for-tuning-opt-in-per-room)) | Dashboard: `PUT` / `DELETE /api/captures/rooms/{room_id}` (turn a room on; turn it off, which deletes everything it kept), `PATCH` / `DELETE /api/captures/clips/{room_id}/{capture_id}` (label, delete one), and the reads `GET /api/captures` and `GET /api/captures/clips/{room_id}/{capture_id}/audio`. | **Fails closed** — 501 until setup, reads included. Reads and writes are Bearer-only (the dashboard cookie alone reads nothing here since 2026-10-14). The household token never reads these, unlike the rest of the household's speech. |
| **Shared screens** (marks a device, such as the kitchen tablet, as one the whole household uses) | Dashboard: `PATCH /api/devices/{device_id}/shared-screen`; the flag reads back on `GET /api/devices` and on the device's own `POST /api/devices/register`. | Pre-setup grace. Admin tier, not the device tier the device's own rename takes, so the tablet's own household token cannot switch it back to personal. **Presentational, not a boundary, and a thin one.** The dashboard leaves personal content off a shared screen: calendar titles and locations, a reminder's text on Home and in the timer alert cards, the problem detail on Home, and People, Chat, Files and News on every launcher. But the tablet is paired, so it can read everything Home hides that way — the calendar and the rooms are household reads (since 2026-10-08) it holds the credential for — and the rest is an **open read** that anyone on the network can fetch with no credential at all (`/api/health`, `/api/plugins`). A reminder's words are the exception since 2026-09-30: every open timer read masks them for a caller without a household credential (rule M1, [Timers and reminders](#timers-and-reminders-house-wide)) — but the shared screen IS paired, so it receives them (and the `/ws/state` push carries them) and hides them only on screen. The pages dropped from the launchers still open by URL, and the tablet is paired, so it can read every device-tier page too (chat threads, files). Home also never masks a browser that can't register: an unpaired browser, **including a private window on the tablet itself**, gets the full Home. And the flag hangs off a **self-asserted device id** that the browser keeps in its own storage (`domovoi-client-id`). Clearing the tablet's site data, or registering under a new id, gives an unmarked device until an admin marks it again. A device that already holds the flag learns a change within about two minutes. The Android app applies the same masking to its own Home and launchers, from the same register answer, with the same limits: its device id lives in the app's own storage, an app that can't register (unpaired, on a claimed box) is never masked, and a web backend too old to send the flag is taken as "not shared". Enforcement would take a restricted display pairing of its own, which this is not. |
| **Listening history: delete all; another person's clear; another device's person** (2026-11-12) | Dashboard: `POST /api/music/listens/delete-all` (security tier); `DELETE /api/music/listens/people/{id}` and `PUT /api/devices/{device_id}/person` are device tier, with the person's own device allowed too when it presents its claim key (see [Listening history](#listening-history-whats-kept-for-how-long-who-clears-it)). | Delete-all **fails closed** (501); the other two keep the pre-setup grace: **before setup anyone on the LAN can set or clear any device's person and clear anyone's listening history** (everyone is the admin then). |
| **Guest bans** (takes a playing room's queue and transport away from a guest, every room — 2026-10-10) | Dashboard: `POST /api/music/guest-bans`, `DELETE /api/music/guest-bans/{id}`; reads via `GET /api/music/guest-bans` and `GET /api/music/guests` (the guests seen in the last week). | Pre-setup grace (there are no guests before setup). Gated so a ban can't be lifted by the guest it bans — not because a ban is a security boundary (it isn't; see [Guests on a playing room](#guests-on-a-playing-room)). |
| **Room-queue device blocks** (takes queue editing away from a named device) | Dashboard: `POST /api/music/queue-blocks`, `DELETE /api/music/queue-blocks/{id}`; reads via `GET /api/music/queue-blocks` and `GET /api/devices`. | Pre-setup grace. Gated so a block can't be lifted from the device it was applied to — not because the block itself is a security boundary (it isn't; see the daily tier above). |
| **Documents: deleting one, or zipping a selection** (not saving one) | Dashboard: `POST /api/documents/delete` and `POST /api/documents/download-zip`. Everything else on that surface is **device tier**: the reads (`GET /api/documents`, `/text`, `/sheet`, `/raw`, `/export/*`, `/drawings/read`) AND the saves (`POST /api/documents/create`, `/upload`, `PUT /api/documents/text/{path}`, `PUT /api/documents/sheet/{path}`, `POST /api/documents/drawings/write`), and the same saves through `/api/files` when the target library is `core:documents`. | Pre-setup grace. Saving is a household action — a phone or a tablet writes a shopping list without the admin password (2026-09-24). Deleting is not, and neither is `/download-zip`: it is the one request that turns "can read the library" into "holds a copy of the library". |
| **File deletion** (the verb that destroys something) | Dashboard: `POST /api/files/delete`. Browsing, downloading a file or a whole folder, uploading, moving and importing under `/api/files`, and the `/api/images` / `/api/videos` serves, are **device tier**: a paired phone shouldn't need the admin password to drop a file into the music folder. A **folder** download is device tier too since 1.4.1 (owner decision 2026-11-24; it was admin tier while its zip was built whole in memory): the zip now streams as it is built, at most 5000 files, skipping hidden secret-shaped names, links that leave the library and the server's private folders. The dashboard's Download first asks `POST /api/files/download-ticket` (same tier and checks) for a link whose `?download_token=` is the only credential on the download: random, bound to that one path, one use, 60 seconds, held in the web process's memory only, and blanked in the access log like every `…token=` query. | Pre-setup grace. |
| **Files device blocks** (takes uploading / moving / importing away from a named device; it can still browse and download) | Dashboard: `POST /api/files/device-blocks`, `DELETE /api/files/device-blocks/{id}`; reads via `GET /api/files/device-blocks`. The block also covers `/api/documents` saves — the same folder through the other door. The caller is identified from the request, not only from the body: body `device_id`, `X-Device-Id`, `?device_id=`, or the `domovoi-device-id` cookie the server sets on `POST /api/devices/register`. A browser is therefore covered without any client change; the Android app keeps no cookie jar and stays unidentified there until it sends the header. | Pre-setup grace. Same reasoning as the queue blocks: gated so it can't be lifted from the blocked device, household policy rather than a security boundary. |
| **Voices, greetings and wake words** (what every satellite says, in whose voice, and what it listens for; a Piper upload puts a model file on the server) | Dashboard: every `POST` / `PATCH` / `DELETE` under `/api/greetings`, `/api/voices` and `/api/wake-words` (including clip selection and deletion and the record / score / push proxies). Reads stay open. [Adding a wake word from a file](#wake-word-training-the-gpu-runtime-the-trainer-image-and-what-it-downloads) (`POST /api/wake-words/import[/check]`, core `POST /v1/admin/wake/import[/check]`) is security tier. | Pre-setup grace, but for adding a wake word from a file (501 until setup) and for starting a recording take (`POST /api/wake-words/{id}/record/start` and `POST /v1/admin/wake/record/start`), which opens a room's microphone and so **fails closed** (501 until setup). The core routes behind them (`/v1/admin/wake/*` but for the training switch, the next row, and `/v1/admin/sounds/regenerate`) take the same admin tier, so both hops refuse. |
| **Wake-word training on and off** (on: builds and runs a Docker image as the service user, downloads the training data, and writes `WAKE_WORD_TRAIN_COMMAND` into `.env`; off: writes the two settings off and removes the image, its build cache and the cache volume) | Core: `POST /v1/admin/wake/trainer/enable` and `POST /v1/admin/wake/trainer/disable`, Bearer-only. Their status, `GET /v1/admin/wake/trainer`, and what turning off would free, `GET /v1/admin/wake/trainer/footprint`, are admin **reads** (Bearer or cookie): they name the server's free disk, memory, Docker, GPUs and Docker's sizes, nothing more. Dashboard: `POST /api/wake-words/trainer/enable`, `POST /api/wake-words/trainer/disable`, `GET /api/wake-words/trainer` and `GET /api/wake-words/trainer/footprint`, at the same tiers, forwarding the caller's credentials. Stopping a training (`POST /v1/admin/wake/train/stop`, `POST /api/wake-words/{id}/train/stop`) and removing a deleted word's training files (`POST /v1/admin/wake/forget`) are the admin tier, like Train. | **Fails closed** — 501 until setup (the reads keep the pre-setup grace). |
| **Voice history** (how long what people say is kept, and deleting all of it; see [Voice history](#voice-history-whats-kept-for-how-long)) | "Keep voice history" is the setting `voice_history_keep`, written through the configuration row above (Core: `POST /v1/admin/config`; Dashboard: `PATCH /api/config/editable`). Delete all: Core `POST /v1/admin/voice-history/delete-all`, Dashboard `POST /api/voice-history/delete-all` (forwards your credentials; both gate). What is kept and since when, `GET /api/voice-history`, is a **paired device's** read (no words in it). | **Fails closed** — 501 until setup, for the setting (every configuration write) and for Delete all (review 2026-10-17: on an unclaimed box nobody on the LAN can wipe the history; the version pull's rule). |
| **Deleting a person, a library track or a denylist entry** (the rows whose removal loses something the household cannot get back) | Dashboard: `DELETE /api/people/{id}` (cascades to that person's voice profiles, and deletes what they said: their turns), `DELETE /api/people/{id}/profiles/{profile_id}`, `DELETE /api/music/library/{track_id}` (with `?also_file=true` it unlinks the audio file too), `DELETE /api/denylist/{id}`. Listing and browsing them stays open. | Pre-setup grace. Same principle as file deletion above: delete is the verb that destroys something, so it answers to the operator even where the matching read does not. |
| **Renaming a person** (who voice identification calls them, and the name "my name is …" finds them by) | Dashboard: `PATCH /api/people/{id}`. A name someone else already has is refused (`409`): one name, one person. | Pre-setup grace. Beside deleting one: it changes who the household's history, memories and favorites answer to. |
| **Satellite restart, screen and config push** (bounces the Pi's service, drives its panel, rewrites its `config.toml`) | Dashboard: `POST /api/satellites/{room_id}/restart`, `POST /api/satellites/{room_id}/display`, `PATCH /api/satellites/{room_id}/config`. The core routes behind them (`/v1/admin/satellite/restart`, `/display`, `/{room_id}/config`) carry the same tier. | Pre-setup grace. Both hops name the tier, so the refusal lands at the first one rather than after the dashboard has already accepted the call. |
| **Pulling new code, and clearing a tamper incident** (the pull moves the code on disk that the core runs and serves to satellites, and on an install no one has claimed yet it would move a pinned Windows install to upstream's tip; clearing the last open tamper incident lifts the container guard's freeze) | Core: `POST /v1/admin/version/pull`, `POST /v1/admin/containers/incidents/{id}/clear`. Dashboard: `POST /api/config/version/pull`, `POST /api/containers/incidents/{id}/clear`. | **Fails closed** — 501 until setup (delta review N5, 2026-10-16; both had the pre-setup grace before). Acknowledging a failure and running a check now stay on the admin tier with the grace. |
| **Putting the program files back after a refused update** (1.6.0, R7F-UPDATE-1: moves the checkout back to the commit the update unit last applied, `git reset --keep` as the service user; offered only while the last update was refused and HEAD is not that commit) | Core: `POST /v1/admin/version/put-back`. Dashboard: `POST /api/config/version/put-back` (About & updates's **Put the files back**). | **Fails closed** — 501 until setup; an admin Bearer only (not the household token, not the cookie alone), and `X-Requested-With` on the dashboard hop like every write. Only on that request, after a confirmation, with both commits the card showed; never automatic. Refused while tracked files have local changes, while a restart or update is under way, or when the files moved since the card read them. Logged as a warning in the core's log (Settings → System → Health's recent problems). |
| **Library sweeps** (long server-side jobs) | Dashboard: `POST /api/music/library/reindex`, `POST /api/music/library/enrich`, `POST /api/music/library/enrich/repair`. The version *check* beside the code pull is device tier — it fetches and reports, it never moves HEAD — and so is the version *read* (`GET /v1/admin/version`, `GET /api/config/version`), because beside the running commit it carries the update unit's last run, its error text included, and whether this host can restart itself (CORE-21). | Pre-setup grace. |
| **Song recognition's re-match and undo** (put a file's own names back on tracks song recognition renamed, library-wide, after the owner approved the dry run's list; undo a batch of name changes; 1.5.0) | Core: `POST /v1/admin/library/enrich/rematch`, `POST /v1/admin/library/tag-changes/undo` (security tier); `GET /v1/admin/library/enrich/rematch/status` and `GET /v1/admin/library/tag-changes` (security reads, Bearer only). Dashboard: the same under `/api/music/library/`. The one-time repair (`POST .../enrich/repair` without a body) is retired: `410`. | **Fails closed** — 501 until setup. |
| **Plugin mutations on the default tier** (every non-GET plugin route its author did not mark `@device_endpoint` or `@open_endpoint`) | Core: `/v1/plugins/<slug>/…`. Dashboard: `/api/plugins/<slug>/…`. For the bundled radio plugin that is the FCC bulk import (`POST /api/plugins/radio/fcc-import` and the core route it forwards to) — a long server-side job, like the library sweeps; its everyday mutations are device tier (above). | Pre-setup grace. |
| **Short address** (whether port `80` redirects to the dashboard; see [The short address](#the-short-address-port-80-a-redirect-and-nothing-else)) | Dashboard: `PUT /api/short-address`. The read (`GET /api/short-address`) is device tier. | Pre-setup grace. On or off, it only starts or stops a redirect to the same dashboard behind the same gates; it changes no setting, credential or code. |
| **Auth/session management** | `POST /api/auth/logout`, `DELETE /api/auth/sessions/{token_hash}`, `POST /api/auth/password`, `POST /api/auth/phone-grant` and `GET` / `DELETE /api/auth/phone-grants[/{id}]` ([Admin on a phone](#admin-on-a-phone-the-days-grant)); `POST /api/auth/resume` (the session cookie, same origin, inside the reload window — [Staying signed in across a reload](#staying-signed-in-across-a-reload)); every admin session signs out after an hour without an admin action ([Signing out after an hour idle](#signing-out-after-an-hour-idle)) | n/a — these only exist once setup is done. |

The `admin` in a `/v1/admin/...` path means "used by the dashboard," not
"requires the admin password" — but none of those routes is open any more.
They split across the two tiers: announce, a turn, playback and the room
queue, per-room volume, the room label, a version check and a voice sample
take the household **device token**; wake-word recording and model push,
sound regeneration, the library sweeps, satellite restart / display / config,
drop-in start and chat resync take the **admin**
tier; and the rows in the table above fail closed on top of that — the
satellite approvals among them. The
dashboard's `/api/...` twins name the same tier as the core route each one
proxies to. `domovoi/tests/test_route_auth_matrix.py` walks both apps and
keeps the short list of deliberately open mutations honest.

### Writes answer only to this dashboard's own kind of request

Independently of the tiers, every `POST` / `PUT` / `PATCH` / `DELETE` under
`/api/` must carry an `X-Requested-With` header, or it is refused **403**
before the router sees it. That closes a gap the tiers leave open: a form
post, a multipart upload and a body-less POST are requests a browser will
send to this server from *any* page you happen to have open elsewhere,
without asking it first — so on a daily-tier route the side effect would
land before the server had a say, and a cookie would not be involved either
way. A header outside that set makes the browser ask first, and the asking
is something this server can refuse.

It is a backstop, not a gate — it answers "could a page on another origin
have caused this", not "may this caller do it" — so it sits underneath the
tiers above rather than replacing any of them. The dashboard, the Android
app and every plugin page send the header; so must any script or harness
that writes to this API (`docs/API_REFERENCE.md` §1.2).

The rows marked **fails closed** are the *security tier*
(`require_admin_security`): the same posture plugin management has always
had. Before setup the setup code protects *who becomes admin*; the security
tier makes sure nothing that changes what the server runs or trusts can
happen *meanwhile*. A forgotten password is reset
[with a code](#the-reset-code), and the house never goes back to before setup
for it. Only on a Mac, where there is no reset code yet, does `--reset-admin`
still return a claimed house to the pre-setup state; that reopens only the
daily surface, and never a room's live microphone: the phone drop-in socket,
an HTTP-opened drop-in and a wake-word recording take stay closed until
someone signs in again.
`domovoi/tests/test_route_auth_matrix.py` walks every mutating route of both
processes and fails when one has no gate and is not allowlisted with a
reason, so a new route cannot quietly ship open.

### How the credential works

- **First run: the setup code.** On boot with no admin credential, the core
  writes an **8-word code** (256-word list, 64 bits of entropy) to
  `~/.domovoi/setup-code.txt` on the server (**mode 0600** — owner-readable
  only) — before any model loads, so a Whisper setting that can't load
  never keeps a fresh box from being claimed and fixed. The code is
  **printed only when the core's stdout is a terminal**. Run as a service,
  stdout is the journal, and anything there travels with every log
  export; so the core logs one line saying where the file is and how to
  use it, never the code. `--reset-admin` on a house never set up follows the
  same rule. `POST /api/auth/setup` requires that code before it
  will accept your chosen admin password —
  this is **proof of possession of the server machine**, and it closes the
  race where some other LAN host claims the admin tier before you do. The
  code is **valid for 24 hours** from when it was written: a restart inside
  that window re-uses the same code rather than invalidating the one you
  already wrote down; a restart after it writes a fresh one. The code file
  is deleted the moment setup completes.
- **The Linux installer at a terminal.** When `provision.sh` finishes and a
  person is there (it was started at a terminal, and `/dev/tty` opens), it
  writes the address, the setup code and the QR code to **`/dev/tty` only**:
  not to stdout or stderr (which the Windows and Mac installers, the journal
  and logs read), not through its log, and never as a command's argument. It
  reads the file as the service user and shows only text shaped like a code,
  and of the service user's QR output only the square's own lines.
  Nothing is shown from cron, a service, a redirected run or a remote command
  without a terminal, or once the admin is set up. What remains is the
  screen itself: the code stays in the terminal's scrollback, and anyone
  watching or recording the screen or session (screen sharing, `script`,
  `tlog`, sudo's `log_output`, an automation tool that opens its own
  terminal) sees it.
  Anyone with the code can become the admin until it is used or expires.
- **The setup-code QR (1.5.0).** Where the code is already on a screen,
  a QR code of it is shown next to it, which a phone's camera opens:
  `http://<server's LAN address>:6369/#setup-code=<code>`. The places are
  the core's first-run banner and `--reset-admin` (only when stdout is a
  terminal, the rule above), `python -m domovoi.setup_qr` run as the
  core's user at a terminal (it reads the same 0600 file; redirected, it
  prints only where the file is), and the Windows installer's last page
  (**Set up from a phone**: the helper sends the modules over the same
  stdout pipe as the code, and Setup draws them; no image file holds the
  code). Nothing else shows it, and **no endpoint returns the code or its
  QR**: the dashboard never has the code to show. The rules:
  - **The fragment only.** The code is after the `#` and nowhere else:
    never in the path or the query. A browser does not send the fragment
    to the server, not in the request line and not in a `Referer`, so the
    code does not reach the web process's access log, a proxy's log, or
    another site. `domovoi/setup_qr.py` refuses a dashboard address that
    has a path, query or fragment of its own.
  - **Read in the page, then cleared.** `web/static/setup_fragment.js`, the
    first script in `index.html` (before the hash router reads the
    address), takes the code, puts the address back without the fragment
    (`history.replaceState`, path and query kept; any other fragment, such
    as a page route, is left alone), and keeps the code in the page's
    memory only: no storage, no cookie, no request. The claim form (the
    first-run welcome, which a scan opens even after "Not now", and the
    admin setup dialog) starts with the code filled in and posts it exactly
    as a typed one: `POST /api/auth/setup` with the code in the body, the
    same backoff, the same checks.
  - **Nothing else changes.** The code's 24-hour window, its single use
    and the file it lives in are as above.
  - **Residual.** The phone's browser may keep the opened address, with
    its fragment, in its own history list (`replaceState` changes the
    address bar and the Back entry, not every browser's history store).
    The code is single-use and expires after 24 hours, so that copy is
    useless once the house is claimed. Anyone who can see the screen can
    scan the QR, as they could read the code; show it where you would show
    the code.
- **The password** is hashed with **argon2id**; only the hash is stored (a
  single row in Postgres). Minimum 10 characters. **Changing it revokes
  every other session** — only the session that made the change stays
  logged in — and every phone grant ([Admin on a phone](#admin-on-a-phone-the-days-grant)).
- **Sessions** are 256-bit bearer tokens; the database stores **only the
  sha256** of each token. A session **signs out after 1 hour idle**: an
  hour after its last *admin action* (a change made as admin), whatever
  the page does by itself in the meantime, under a **90-day absolute cap**
  (a session older than that is refused however recently it acted). See
  [Signing out after an hour idle](#signing-out-after-an-hour-idle). The
  sessions can be listed and revoked over the API
  (`GET /api/auth/sessions`).
- **The Android app's "remove from server"** (Audiobooks, since
  2026-10-20) is the one place the app takes the admin password. It sends
  it only to a server that has just proved, on the phone's current
  network, the identity the phone pinned for it (a server with no identity
  key is refused: use the dashboard), signs in for that one delete
  (`POST /api/files/delete`) and signs out at once; neither the password
  nor the session is written anywhere on the phone. **Residual:** if the
  app is killed between the sign-in and the sign-out, that session stays
  valid at the server until it has gone an hour without an admin action
  (the delete was its last). It is listed in the sessions as
  `phone app: remove an audiobook` and can be revoked.
- **Login is throttled** per source IP: exponential backoff starting at 1 s
  and doubling per consecutive failure, capped at 5 minutes. The attempt is
  counted **before** the password is verified, so concurrent attempts from
  one source cannot slip through together. Failed setup codes count against
  the same backoff. The throttle is in-memory (a server restart resets it —
  accepted: argon2id keeps offline guessing expensive, and the setup code is
  single-use). Dashboard callers are throttled by their own address: the
  core trusts `X-Forwarded-For` only from loopback, where the web process
  runs. On a Windows (WSL) install loopback is every program on the PC, so
  there it takes the address only with the dashboard's own secret
  ([WINDOWS_HOST.md](WINDOWS_HOST.md#the-trust-boundary-on-a-shared-pc)). Behind the per-address backoff sits a **house-wide ceiling**: 50
  failed attempts from any addresses within 5 minutes refuse every
  sign-in (`429`) until the oldest of them is 5 minutes old, so spreading
  guesses over many addresses buys nothing. **Residual:** the ceiling
  counts everyone, so a LAN host with a handful of addresses can keep
  sign-in refused for as long as it keeps failing; it gets no guesses
  out of it. The remedy is finding that host and taking it off the
  network.
- **CSRF stance:** login also sets a `SameSite=Strict`, `HttpOnly` cookie —
  a random secret of its own, never the Bearer (see *What a service on the
  same box can do with the cookie*, below) — but the cookie by itself can
  only *render* authenticated GET state.
  **Every mutation requires the `Authorization: Bearer` header** (the
  dashboard holds the token in JS memory). A cross-site POST carries
  nothing that authorizes it. The one thing the cookie does beyond
  rendering is let the dashboard's own page take its Bearer back after a
  reload, inside the reload window — below.
- **Forgot the password?** A one-time [reset code](#the-reset-code).

### The reset code

The code is made on the server and typed into the dashboard
(**Forgot password?**) with a new password (`POST /api/auth/reset`). It is 12
characters (60 bits), lasts 15 minutes, works once and dies after five wrong
tries; only its SHA-256 is kept (`~/.domovoi/admin-reset.json`, not in
backups), and neither it nor the password is logged. The old password works
until the new one is set, and a setup, a password change or a sign-in drops a
waiting code. Who made it decides who may use it:

| Made by | May be finished from |
|---|---|
| Windows: the tray icon, after Windows' administrator prompt (or `--reset-admin` inside the Windows install's Linux system) | a browser on that PC only: a loopback connection, a loopback `Host` |
| A Linux server or by-hand install: `--reset-admin` in a terminal | a browser on the home network (these are often headless) |

Both also need `X-Requested-With` and the dashboard's own origin, and refuse a
request that carries a proxy's or tunnel's forwarding headers. A refusal uses
none of the five tries. Away chat, friend houses and the Tor addresses have no
way to it. For a server's code the home network is judged by the caller's
address (a Tailscale tailnet counts as home): a forwarder on the server that adds no headers looks like a home
caller, and then the code alone protects the house.

Finishing one sets the password, ends every other admin session and every
phone grant, and signs that browser in, in one transaction. The household
token, paired phones, rooms and the house's identity key are unchanged, as are
things an intruder may have set up while admin (approved devices, friend
houses, plugins). Signed-in admins (nobody else) see a notice for seven days,
or until one of them dismisses it. Every reset stays on record, with its date
and whether it was started from the Windows tray (behind Windows'
administrator prompt) or by a `--reset-admin` command (which has none, also
inside the Windows install's Linux system, where it is still PC-only): no
dismissal or route removes it, and it is listed for admins under Phones &
browsers and About. The record stays with the machine: it is not in backups, so moving the house
to another computer does not carry it.

**On Windows, any administrator of the PC can reset the password.** Give
children standard accounts. With UAC off there is no prompt. A program already
running as you with administrator rights is not stopped, and neither is one
that can watch your screen or keyboard while you reset. A Mac install has no
reset yet.

### Signing out after an hour idle

2026-11-16: a dashboard tab left open all night was still admin in the
morning, and updated the server with no password prompt. A session used
to last 30 days from its last *use*, and an open tab uses it every few
seconds by itself (its status reads carry the Bearer), so it never ran
out.

**The rule.** An admin session ends **1 hour after its last admin
action** (`ADMIN_IDLE_TIMEOUT_MIN` in `domovoi/config.py`, a constant,
not a setting), and at 90 days whatever happens. Signing in is the first
action. The dashboard says it where it explains admin sign-in ("signs out
after 1 hour idle"), says on the Settings → Advanced Admin card when it
will happen unless you change something first, and when it does happen
drops the page to signed out and says "Signed out after 1 hour without
admin activity". Admin-only controls then hide or ask for the password,
as they do for anyone not signed in.

**What counts as an admin action, and why it is decided by the server.**
Only a request that *changes something* (`POST`, `PUT`, `PATCH`,
`DELETE`), passes an admin *write* gate with the session's Bearer, and
is answered with a success (2xx): the admin and security tiers on both
processes, plugin management, a plugin's admin routes, and the session
and password routes. A write the server refuses (a body that fails
validation, a 404, a 409, a wrong old password) changed nothing and does
not count: the gate only notes the session, and the stamp is made after
the route has answered (CORE-42, round 6). The test is the status code,
not what the route did: a few admin writes answer 2xx with `"ok": false`
when there was nothing to do (`POST /api/config/core/restart` while the
core answers is one), and those count as actions too. Nothing else
moves the clock: no `GET` (status probes, health, the version check,
admin reads), no WebSocket, no page load with the cookie, no reload
taking its sign-in back (`POST /api/auth/resume`), and not the device
tier's writes, even when a browser without a household token makes them
on its admin Bearer — every write the dashboard sends by itself (device
registration, presence, listens, up next, printer discovery) is on the
device tier. The alternative, a header the dashboard sets on calls a
person caused, was rejected: every call site would have to remember it,
and any script holding the Bearer could add it to a poll and keep the
session alive for ever. Under this rule a script can keep a session
alive only by making admin writes (most of which change things, which
is what an admin does; the `"ok": false` answers above are the
exception), and the 90-day cap still ends it. A credential holder who deliberately
scripts admin changes is not something any timeout can tell from a
person.

**One session per sign-in.** Each password sign-in is its own session,
with its own clock. Tabs of the browser that signed in share it (a reload
or a new tab takes back that same session), so a change in one keeps the
others signed in; another browser, another device, or a second sign-in in
the same browser has its own, and one device's activity never keeps
another's session alive.

**Clocks.** Every stamp and every comparison uses the database's clock
(`now()`), so the two processes, the phones and the browsers never
disagree about an hour; a browser counts down the *seconds left* the
server gave it, never a wall-clock time. When its count runs out it asks
the server once (`GET /api/auth/status` with the Bearer, which moves
nothing): another tab of the browser may have acted, and then it counts
again. A request refused for the Bearer asks the same question first, so
a background tab whose timers ran late drops to signed out quietly rather
than popping a password prompt. A last-action stamp from the future (the
database clock stepped back) more than a minute ahead is not trusted:
that session is refused rather than kept alive by the step.

**The 30-day sliding expiry is gone.** An hour of idleness always came
first, so it meant nothing; `admin_sessions.expires_at` now holds the
idle deadline, and `last_used_at` the last admin action. A session
ended more than a day ago is deleted at the next sign-in.

**Sessions from before the change** keep the `last_used_at` their last
request stamped, polls included. So a tab that was open across the
upgrade stays admin for at most an hour more unless someone acts in it,
and nobody is signed out in the middle of the update itself; its 30-day
`expires_at` is not believed. A session that never stamped
`last_used_at` counts from its creation, so it has long since ended.

### Staying signed in across a reload

Owner decision, 2026-10-14: "If someone logs in with admin, from that
device, that exact session, they should be good for within 60 mins of
signing in. Refreshing should not lose admin on the same machine, same
session." Since the idle timeout (2026-11-16) the minutes count from the
session's **last admin action**, the same clock as the session itself.

**What a reload can do now.** For **60 minutes** after your last admin
change in a browser (signing in counts), reloading the dashboard, or
opening it in another tab of that same browser, is fully signed in: no
password prompt, and every admin action works, the security tier
included, exactly as before the reload. That includes the reload the
"Domovoi has been updated" notice asks for right after you pressed
Update. A reload itself is not an admin action, so a page that reloads
itself on a timer does not keep the session alive. After the hour the
session is over and the person signs in again. The Settings → Advanced
Admin card says until when a reload keeps you signed in. The length is
Settings → Advanced → Security → **Stay signed in after a reload**
(`ADMIN_RELOAD_WINDOW_MIN`, minutes, 0–60, default 60, applies at once):
it can be shorter than the hour (past it, inside the hour, a reload is
**view only**: pages render, and the first change asks for the password),
never longer; **0** makes every reload view only.

**How.** The server stamps each session with its last admin action
(`admin_sessions.last_used_at`; a sign-in stamps it too). The cookie the
sign-in set is a 256-bit secret of its own; the session row keeps only its
sha256, beside the session's Bearer *wrapped* under it (XOR with an
HMAC-SHA256 of the cookie), so the database alone never yields the Bearer.
A reloaded page asks `POST /api/auth/resume`, which unwraps that
session's **own** Bearer and hands it back — nothing new is minted, and
nothing about the session moves — only when all of these hold:

* the request carries the session cookie, and that session is live: not
  idle for an hour, signed out, revoked or past the 90-day cap;
* the last admin action is inside the window (and not in the future past
  the minute of slack: a database clock stepped back does not stretch
  the window);
* it carries `X-Requested-With`;
* it is **same-origin**: `Origin` is exactly the scheme, host and port the
  request was sent to (its `Host`); a request with no `Origin` must carry
  `Sec-Fetch-Site: same-origin`, and one with neither is refused;
* it carries the session's **resume key** (`X-Domovoi-Resume-Key`, 1.5.0,
  V092): a second 256-bit secret the sign-in minted and returned in its
  answer only. The dashboard keeps it in its own `localStorage`, which a
  browser scopes to the exact origin, port included; the row keeps only
  its sha256. A key from another session, or none, is refused. A session
  signed in before 1.5.0 has no key and never resumes: its owner signs in
  once more.

The page puts the token back into memory and nowhere else — never
`localStorage` or `sessionStorage` (the resume key is there; alone it
unlocks nothing) — and the cookie stays `HttpOnly; SameSite=Strict`. A
refusal changes nothing about the session.

**Why this is not a CSRF hole.** A page on another site cannot use it:
`SameSite=Strict` keeps the browser from attaching the cookie to its
request at all, and `X-Requested-With` forces a CORS preflight that this
server only answers for its own port. The same-origin rule closes the
case those two leave open: a page on the same *host* but another port — a
different service on the box, or a second Domovoi dashboard reached
through the server switcher — is the same *site*, so the browser does
attach the cookie, and the CORS allowance for the server switcher would
let that page read the answer. It is refused before the cookie is looked
at. And a page that could make the request without reading the answer
would gain nothing: the token travels in the response body, and the
request itself changes nothing.

**What ends it, at once:** signing out in any tab of that browser (it
revokes the session and drops the cookie), revoking the session, changing
the password from another session (every other session is revoked),
a password reset, setting the window to 0, and an hour without an admin
action. **Another device never inherits it:** it holds its own cookie, or
none, and a fresh sign-in on another device does not extend this
browser's window. Sessions from before V028 carry no cookie of their
own: their old cookie (which was the Bearer) stops working at all after
the upgrade, so that browser reads as signed out once and its owner signs
in again; a tab still holding the Bearer in memory keeps working (until
its idle hour). The dashboard reads the window live from the core; while
the core is down or restarting it uses the smaller of the last value it
saw and the one it started with, so an admin who turned it off is not
turned back on by a core restart. A dashboard process that has just
started (a server update restarts it) and has seen no live value yet uses
the one it started with — read from the same `.env` a Settings save
writes — so the reload after an update keeps admin; it used to answer 0
then, which lost the sign-in of the person who had just pressed Update.

**What a service on the same box can do with the cookie.** A browser
sends a cookie to every *port* of the host that set it, so every other
service on the Domovoi server — a plugin's container, a room's MPD
stream, anything else the household runs there — receives the dashboard
cookie with each request the browser makes to it. Until 2026-10-14 that
cookie *was* the admin Bearer: such a service held a full admin token for
up to 90 days. Now it holds the cookie only. With it, a service that
chooses to misuse it can still read what an admin's view-only page
reads — the admin-read tier: settings with their secrets masked,
satellite logs, the session list — while the session lives. Those reads
move nothing: the cookie can not keep a session alive. It can **not**
read the
security tier: the household token and the command recordings answer
the Bearer only, so a view-only tab says "sign in again" there. And it
can **not** trade the cookie for the Bearer: until 1.5.0 it could, inside
the reload window, by calling `POST /api/auth/resume` itself with forged
`Origin` and `X-Requested-With` headers (security review R7F-ROUTES-1).
Now the resume also needs the resume key, which lives only in the
dashboard origin's page storage and is never sent to another port. So
the cookie is never a Bearer. Not running services you don't trust on
the Domovoi server removes the rest. An expired session's cookie, or one past the
90-day cap, renders nothing at all.

**What it costs, said plainly.** Inside the window, anyone at the unlocked
computer — the next person at a shared family PC — gets the admin tier by
reloading the page, exactly as they would have by using the tab before
the reload. Sign out when you are done on a shared computer (that ends it
immediately), or set the window to 0; either way it ends by itself an
hour after the last admin change. And a script running inside the
dashboard's own origin (an injected script, if one ever got in) can now
take the token from a reloaded tab within the window, where before it
could read it only from a tab that had signed in; this does not widen
what such a script could do to a signed-in tab. Behind a reverse proxy
that shows the browser a different scheme or port than the dashboard
sees, the same-origin rule refuses the resume and a reload is view only,
as before (uvicorn believes `X-Forwarded-Proto` from loopback only).

### Admin on a phone: the day's grant

1.5.0, owner-approved 2026-11-22. The phone apps let an admin sign in
with the password and then keep admin **for the rest of the day** behind
the phone's fingerprint or Face ID, without the phone ever storing the
password or a Bearer.

**How.** The phone signs in with the password (`POST /api/auth/login`) and
holds that Bearer in memory, like the dashboard. With the switch on, it
then asks for a **phone grant** (`POST /api/auth/phone-grant`): 256 random
bits, bound to the phone's device id, ending **24 hours after it was
issued**. The server keeps only its sha256. The phone keeps the grant
encrypted under a key its biometrics unlock (Android Keystore, iPhone
Keychain), and when it needs a Bearer again (the idle hour lapsed, the app
restarted) it unlocks the grant and swaps it for a fresh admin session
(`POST /api/auth/phone-grant/exchange`): an ordinary one, labelled
`phone: <label>`, with the usual idle hour.

**The rules the server holds.**

* **A grant needs a fresh password sign-in.** It is issued only to a
  session that proved the password within the last **5 minutes**
  (`admin_sessions.signed_in_at`). That stamp is set by a password
  sign-in, first-run setup and a password change, and by nothing else: an
  admin action, a reload resume or a grant exchange never moves it. So a
  Bearer that was stolen, or kept alive by admin changes, cannot mint a day
  of access, and a session minted **from** a grant has no `signed_in_at` at
  all: a grant cannot make another grant. A new day needs the password.
* **Both credentials, every time.** Issuing and exchanging take the
  household token itself (`X-Device-Token`); an admin Bearer is no
  substitute. The exchange also needs the device id the grant was issued
  for: a copied grant presented under another id is refused like a wrong
  one (compared in constant time).
* **Bound to the device key (1.5.0, V086).** Once the phone's device row
  holds a device key ([Private chats](#private-chats)), a grant is issued
  only to a request that presents that key (`X-Domovoi-Device-Key`; 403
  otherwise), and swapped only by one (a missing or wrong key is refused
  exactly like a wrong grant, and counted the same). The device id alone
  is self-asserted; the key is a per-device secret, so a copied grant and
  the phone's id are no longer enough without the key too. A device that
  has no key yet is not held to it.
* **The login's own throttle.** A wrong grant counts against the same
  per-source backoff as a wrong password, both ways (a run of wrong grants
  delays the password login from that address, and the reverse).
* **One grant per phone.** A new grant for a device id replaces the old,
  and the sessions the old one minted end with it.
* **The end is the server's.** 24 hours after issue the grant is refused
  (and deleted) whatever the phone thinks the time is.

**What ends a grant, at once:** the phone's sign-out
(`POST /api/auth/phone-grant/revoke`: holding the grant is the credential,
and the answer is the same whether or not it existed), an admin's revoke
on the dashboard (Settings → Advanced, **Admin on phones**: label, until
when, last used), a password change or reset, and the 24 hours.
Ending a grant also ends every admin session the phone made with it
(`admin_sessions.phone_grant_id`). Biometrics enrolled anew on the phone
invalidate its key, so the phone drops the grant and asks for the password.

**What it costs, said plainly.** The grant does not rotate on each
exchange (a new one would need a second biometric prompt to store it), so
one grant is good, through one endpoint, for at most a day. Someone who
copied the phone's stored grant AND has the household token AND the
phone's device id can be admin until the grant ends or is revoked; the
grant is encrypted under a biometric-gated key on the phone, so copying it
means unlocking that key. The traffic is plain LAN HTTP like every other
admin flow ([No TLS](#1-no-tls-on-admin-flows-or-anything-else)): a
listener on the Wi-Fi who sees an exchange sees the grant and the Bearer.
A session a grant minted ends when its grant does: at the grant's 24
hours (`admin_sessions.hard_expires_at`, which no admin action moves), or
at once when the grant is revoked, replaced or deleted, or earlier at its
own idle hour. Ended grants are deleted at the next sign-in or exchange,
where ended sessions are. Never logged: the grant, the token, the password; the log names
the device id and the label.

## Plugin trust model — read this before installing anything

This is the part where we are exactly as honest as the code is.

**Plugins are arbitrary Python running inside the Domovoi core process.**
There is no sandbox. The install confirmation screen shows you the trust
statement verbatim, and it means every word:

> "This plugin runs with full access to your Domovoi server. It can read
> and modify your library, database, configuration, and anything else this
> machine can reach. Its dashboard pages run as part of the dashboard in
> every household browser that opens it, with the same access as whoever is
> using it — a signed-in admin session and the household token included.
> Only install plugins from publishers you trust."

The browser half is not a figure of speech (FE-7): the dashboard fetches
every script a plugin's manifest names and runs it in the dashboard's own
origin, so in an admin's signed-in tab it can act as that admin (the
bearer lives in the page's memory), and on a kiosk or tablet it can read
the household token the browser stores.

What the install flow *does* do (verified in
`domovoi/plugins_runtime/installer.py`):

- **Plugins from any git host (1.6.0)** go through one wrapper,
  `domovoi/plugins_runtime/git_source.py`, for the install, the upgrade and
  **Check for updates** (`git ls-remote`) alike:
  - *The link* is rebuilt from its parts (https, the lower-case ASCII host,
    punycode for a non-ASCII name, port, path) and only that reaches git. A
    user name or password, control characters, spaces, backslashes, `%`
    encodings, a query or fragment, and anything starting with `-` are
    refused; the ref must be a branch or a tag of that repository, from an
    allow-list of characters (no pull-request heads, no bare commit ids).
  - *The egress decision comes before git runs*, by the one address rule
    (`net_safety.is_public_address`): with the internet answered **No**, a
    host that isn't on this network as written is refused with no DNS
    lookup; otherwise the name is resolved once, every address home-network
    is the home network, every address public is the internet (refused
    under **No**), and a mix is refused. git is pinned to that address
    (`http.curloptResolve`), with redirects, packfile URIs and bundle URIs
    off, so it connects nowhere else; a git older than 2.37 (which would
    ignore the pin) is refused.
  - *git runs hardened*: by absolute path, with an environment built from
    nothing (no proxy variables, no user or system config, an empty HOME,
    no prompt, no askpass, no credential helper, no LFS), `-c` options for
    https only, certificate checks on, `fsckObjects` on, `protectHFS` /
    `protectNTFS` on, no submodules, an empty hooks folder, no maintenance,
    `--git-dir` naming its temp repo on every call and `--` before every
    link and ref. Nothing is checked out: `git archive` packs the fetched
    commit into a zip for the ordinary staging, which refuses links and
    bad names; our own `info/attributes` cancels the repo's
    `export-ignore`, `export-subst`, `ident`, `eol` and filters. Object
    sizes are read from their headers before anything is unpacked; the
    work folder is measured while git runs; time caps kill the whole
    process tree; git's own messages (which carry the remote's words) are
    never shown or logged: the page gets fixed sentences.
  - *The trust screen* names the host: "From GitHub", "From GitLab", "From
    Codeberg"; for any other host "Domovoi doesn't know this host. Install
    only from people you trust: the plugin's code runs on your house."; for
    a repo on the home network "This repo is on your home network (<host>).
    Install only code you trust: it runs on your house." It shows the
    fetched commit beside what was staged: the staged content is what is
    hashed and trusted, the commit says where it came from.
  - *Updates are decided by commit*: the repo's newest version tag (an
    annotated tag by the commit it points to) against the commit
    installed, and a tag that now names another commit is said plainly.
  - *Accepted on purpose*: an admin can point the house at any https
    service on the home network (an admin already decides what code runs
    on the house; git speaks only its own protocol there, and a service
    that isn't a git repo reads "couldn't fetch that link"). The house's
    own git is exposed to the repos it fetches from (we require 2.37 or
    newer and keep git's risky features off, but a fault in git itself is
    the house's exposure). And an update comes from whoever controls that
    address today: a lapsed domain or a taken-over host can serve a new
    version. Until signed tags exist nothing ties an update to the source
    you installed from; "the tag moved" covers only the same tag. Private
    repos and stored credentials are not supported yet.

- **Two-step install.** Staging (zip validation with symlink/path-traversal
  rejection, manifest parse, an **inert pip dry-run** that resolves the full
  transitive dependency set without installing anything) is separated from
  **confirm**, which is when code actually lands. Nothing executes until you
  confirm.
- **The lockfile can only name distributions on the configured package
  index.** Every line is parsed as an exact `name==version` pin plus
  `--hash=` options; global pip options, direct URLs (`name @ https://…`,
  `file://…`, VCS specs) and local paths are refused with a `422` before
  pip runs. The trust screen shows where each resolved distribution would
  be fetched from and flags any origin outside the configured index.
- **The trust screen** shows: publisher, version, license, the manifest's
  declared permissions and warnings, **the satellite payload in its own
  panel** (the apt packages, the root post-install script by path, the
  pinned pips, and the file count and size — what `apply-payload` will run
  as root on every satellite), **every HTTP route the plugin moved off
  the admin gate**, in two separately headed lists — the routes anyone on
  the network can call (`@open_endpoint`) and the routes any paired
  household device can call (`@device_endpoint`) — found by scanning the
  staged source for both decorators (under their own names or a local
  alias), so neither list depends on the publisher's goodwill (a route
  carrying both is refused at staging), direct **and transitive** Python
  dependencies with the origin each resolves from, the handlers it
  registers, how many database migrations it ships, and the trust
  statement above. A package the scanner cannot parse is refused rather
  than previewed incompletely. At load, both processes hold every route
  that is actually off the admin tier to that same scan and refuse the
  plugin if one is missing from it: a marker set by hand, or applied by a
  call rather than a decorator, is a load error, never a route the screen
  did not show.
- **Update checks run only when an admin asks, and never install
  anything** (owner decision 2026-12-09: no daily check, nothing at boot;
  the house contacts nothing about plugins until someone presses **Check
  for updates** or **Check all**, and each answer says when it was made).
  For a plugin installed from GitHub the core asks `api.github.com` for
  the repo's newest `vX.Y.Z` release; a zip install is asked about only
  when its manifest's homepage is a GitHub repo. No token or credential is sent, no other
  host is contacted (a redirect elsewhere is refused), nothing is asked
  with the internet answered **No**, and a private or unreachable repo
  reads "can't check for updates", never "up to date". **Update to
  X.Y.Z** downloads the release's own `<slug>-X.Y.Z.zip` and refuses it
  unless its SHA-256 matches the release's `SHA256SUMS` (only
  `api.github.com`, `github.com` and GitHub's two storage hosts, every
  redirect hop included); a release without both files falls back to the
  tag's source archive, and the page and the trust screen say so. Either
  way it is the ordinary GitHub upgrade: the same staging checks and trust
  screen, and nothing runs until an admin confirms. The checksum proves the
  zip is the one the release lists, not who wrote it: whoever controls the
  repo controls both. **The repository's identity is pinned** (M6, review
  of 2026-11-23): `owner/repo` is only a name, which a renamed,
  transferred or deleted-and-re-registered repository passes to someone
  else. Each check first reads the repository itself without following a
  redirect, and keeps its numeric repository and owner ids per plugin
  (the `plugin_repo_pins` table, V081). They are read when the plugin is
  staged from GitHub and pinned when the admin confirms the install; a
  plugin installed before 1.5.0 is pinned by its first check, and pins kept
  in the earlier `~/.domovoi/plugin_repo_pins.json` are imported once (the
  file is then renamed `.imported`). A redirect or other ids read "the
  repository moved or changed owner", no update is offered, and an update
  from the pinned address, by the release's zip or the tag's source
  archive, is refused at staging. Reinstalling the plugin from another
  address pins that repository. An answer for a plugin is dropped when it
  was reinstalled from another repository, and an answer the check can't
  read fails that plugin's check, not the others'. On the trust screen for
  an update, a changed publisher and any permission the installed version
  didn't declare are listed above the rest. Release notes are shown as plain text, never as HTML. The
  check reads release metadata, which proves nothing about the code: the
  trust screen is still where you decide.
- **Downgrades require `force`** — installing an older version than what's
  present is refused by default, because it may reintroduce fixed
  vulnerabilities.
- **What was confirmed is what loads (PLG-5).** The staged tree is hashed
  at preview and again at confirm, and an install staged but never
  confirmed is removed after 24 hours. At confirm the core also records a
  hash of the installed folder (outside it, in
  `~/.domovoi/plugins/.tree-hashes/<slug>.json`, by the version the
  registry row holds), and every later load (core start, enable, the
  uninstall hook's cleanup-only load, and the dashboard process before it
  imports the plugin's web module) hashes the folder again before its
  migrations run or its code is imported: a folder whose files changed is
  not loaded, and the plugin's status is `load_error` with that reason.
  Editing the version in the folder's own manifest finds no fresh record:
  a plugin with a record file but none for the row's version is refused
  too. Only a plugin with no record at all (installed before the record
  was kept) is recorded, at its first core load. This catches files changed
  behind the installer's back; it is not a boundary against someone who
  can already write to the server's files (they can rewrite the record
  too). `__pycache__` folders are not hashed, because Python writes them
  at import; instead both processes delete every `__pycache__` in the
  folder after the hash matches and before the import, so a compiled file
  planted there (one whose header matches the untouched source, or an
  "unchecked" one) never runs: Python compiles again from the checked
  source. A cache that can't be deleted refuses the load
  (R8F-PLUGLOAD-1). What a folder is held to follows the registry row's
  install source, never the folder's place: a zip or GitHub install must
  be `installed/<slug>` itself (not a symlink, not elsewhere), and its
  record is read only from beside `installed/`. Bundled plugins and dev
  registrations are not hashed, because git and the developer change
  them. A plugin may not put a module file (`.py`,
  `.pyc`, `.pyd`, `.so`) at the top of its folder, which goes first on the
  import path and would shadow that module (the standard library's
  included) for the whole process; both processes refuse to load one
  (except a `domovoi plugin dev` registration, the developer's own working
  copy).
  Every path the manifest names (the lockfiles, the migrations, sounds
  and satellite folders, the satellite script) must stay inside the
  plugin: no absolute path or `..`, and no symlink leading out, checked at
  install and at load.
- **Database containment — a guard against mistakes, not a wall:** each
  plugin gets its own Postgres schema, and its migration files run **as a
  per-plugin `NOLOGIN` role** with the search path pinned to that schema.
  An honest migration therefore stays inside its schema: an unqualified
  name never falls through to `public`, the role holds no privilege on
  core tables, a lint refuses `COPY`, server and role changes and
  transaction control before Postgres sees the file, and the runner
  refuses to record a file that did not finish as the plugin role on the
  pinned path. **None of that stops a hostile migration.** The lint reads
  SQL the way Postgres does, so it cannot see inside a function body, and
  the role is entered on the application's own connection, which can
  switch back to its own user: SQL run from inside a PL/pgSQL function
  can return to the application's database user (the bootstrap superuser
  in the shipped `docker-compose.yml`, which can also run programs on the
  database host), do anything that user can, and switch back before the
  runner checks. That matches [PLUGIN_DEVELOPMENT.md
  §6.3](PLUGIN_DEVELOPMENT.md#63-per-schema-db-only): the containment
  covers mistakes in the install/upgrade step, and the plugin's *runtime*
  code is in-process, unsandboxed Python running as the application's
  database user anyway. The boundary against malice is the publisher you
  trust.
- **The lookup-source rules hold against honest plugins, not hostile ones.**
  The core decides a lookup source's class at registration and puts its
  own sources first (`domovoi/lookup.py`): a plugin's "local" claim counts
  only for an allowlisted plugin, and a later change to the claim changes
  nothing. Those rules bind a plugin that registers through
  `ctx.add_lookup_source`. Plugin code runs in the core's own process, so a
  hostile plugin could build a `RegisteredSource(core=True)` itself and
  register it directly, or patch the module; nothing in-process can stop
  that. Same boundary as above: install plugins from publishers you trust.
- **A plugin's decode-only containers are the one place plugin code runs
  outside the core (core 1.5.0).** A plugin that declares an `[isolated]`
  decoder gets containers the core builds and runs
  (`domovoi/plugins_runtime/isolated.py`), for decoding input it doesn't
  trust; a plugin with the `friend_houses` permission must have one, and
  its install is refused otherwise. Reworked after the 2026-11-23 design
  review:
  - *The image is the core's.* The core writes it, never from a plugin's
    Dockerfile: the same digest-pinned Debian base as the Friend Houses
    listener, Python and up to three allowlisted Debian packages (no pip,
    installed before any plugin file is in), the core's runner and image
    helper, and only the `.py` files of the decoder's own top-level
    package (`domovoi_isolated_<slug>`, Python only, imports checked at
    install), copied and byte-compiled, never run, at build. It is built
    only for a loaded (admin-confirmed) plugin, only when the internet
    answer isn't "never" and, for a `friend_houses` plugin, Friend Houses
    is on and a friend has "Apps with this friend" on; rebuilt on a
    content hash and at 30 days with `--pull --no-cache`; capped at 1 GB
    and a low CPU weight on Docker's classic builder (on a Docker without
    it the core refuses to build). The container guard is told the image
    ID before any container runs it; an image it has no record of is
    rebuilt, never run; any container under the `domovoi-plugin-dec-`
    prefix but outside the plugin's slots is reported as tampering.
  - *One container per friend.* A friend's bytes are decoded only in that
    friend's own container, started on demand and stopped after 2 minutes
    idle (at most 4 per plugin, 8 in all), so a friend who exploits a
    decoder never sees, or answers for, another friend's mail. The friend
    is never named to the container; the core keeps the request id and the
    friend on its own side, one request at a time, and any byte the
    container writes unasked kills it.
  - *The wall.* No network, read-only root, no tmpfs, no mounts, no
    capabilities, no new privileges, a fixed unprivileged uid, 128 MB with
    no extra swap, 16 processes, a quarter of a CPU, 64 files, no
    environment, no logs; stderr goes nowhere. It talks over stdin and
    stdout only.
  - *Hostile answers.* Every answer is held to size, UTF-8, depth, total
    values, keys per object, key and string length, integer size, no NaN
    or infinity, no duplicate keys and no NUL, control characters or lone
    surrogates, re-serialized by the core and checked in the core's
    process against the plugin's registered schema (none: nothing is
    accepted). A hang, crash or broken stream kills that friend's
    container and backs off that friend only; an item that faults twice is
    dropped; three faults from one friend in an hour pause that friend
    for that plugin, while every other friend carries on.
  - *Images.* The container only decodes: the core's helper opens the
    bytes with the core's `open_image` (PNG, JPEG or WebP; at most 4
    megapixels by the header; first frame; at most 768 pixels a side out)
    and answers raw pixels. The core checks that the pixel count matches
    and writes the PNG itself (header, pixels, end), so no byte the
    container chose reaches a browser in a file format, and EXIF, GPS, XMP,
    ICC profiles and text can't exist in it. It is served as `image/png`
    with `nosniff`. Pieces of an image are reassembled by the core as
    opaque bytes, with bounds and an expiry; the plugin never holds them.

  What this buys: a parser bug reachable by hostile bytes (a decompression
  bomb, a native image decoder flaw) lands in a box that can't reach the
  network, the database, the house keys or another friend's mail, and
  whatever it answers is checked and rebuilt by the core. What it doesn't:
  the plugin's own in-process code is still unsandboxed, and a decoder's
  checked answers are still the friend's data. The boundary against a
  hostile *plugin* remains the publisher you trust. Without Docker the
  decoder is inert (nothing is decoded); there is no in-process fallback.
- **Plugin HTTP routes are admin-gated by default in both processes.** A
  plugin's routers on the core (`/v1/plugins/<slug>/…`) and on the web
  dashboard (`/api/plugins/<slug>/…`) sit behind the same rule
  (`domovoi.webkit.enforce_route_tier`, one body for both): every non-GET
  route requires an admin session (Bearer-only — the dashboard cookie
  alone answers `403`, no credential answers `401`) unless the plugin
  author put it on another tier. `@device_endpoint` moves it to the
  **device tier** — the household token or an admin Bearer, exactly the
  core's `require_device` — for daily household actions; `@open_endpoint`
  opens it to anyone, with no credential at all. Every route on either is
  listed on the trust screen under its own heading, so a plugin cannot
  ship a mutation the household's devices — let alone the LAN — can call
  unnoticed. The gate is a router dependency, which FastAPI runs for its
  own route classes only, so a plugin router carrying a plain Starlette
  `Route` (`router.add_route`), `Mount` or `Host` — which would answer
  with no tier at all, even while the plugin is disabled — is refused at
  load in both processes, nested routers included. A plugin websocket
  (SDK 1.11) is served by the core only and only on the device tier: the
  gate runs on the upgrade and refuses it before it is accepted for a
  disabled plugin, a `Host` that is not this server on the LAN, a browser
  `Origin` off the LAN, or a caller with neither the household token
  (header, or `?token=` from a browser) nor an admin Bearer — the HTTP
  device tier's rule, cookie alone refused, same backoff. An open socket
  is held to it too: its credential is checked again every 30 seconds (a
  changed household token, an admin session that signed out or idled out,
  or finished setup closes it), it never counts as admin activity, its
  messages are capped in size (the request-body cap) and rate (50 a
  second), a plugin holds at most 32 sockets and one device 8 of them,
  and disabling or reloading the plugin closes them all. An unmarked or
  `@open_endpoint` socket, a Starlette `WebSocketRoute` (which skips the
  gate) and any socket on the dashboard process are refused at load. The
  bundled
  radio plugin's everyday mutations (play, favorite, edit, forget,
  simulcast lookup) and its reads of what the house listens to and searches
  for (station search, the station list and each station, recents, detected
  songs) are `@device_endpoint`, and its FCC bulk import keeps the admin
  default. Four of its reads answer the LAN with no credential: the audio
  stream the browser and phone players load by URL (like the other audio
  streams; it takes a station's id, so a caller on the LAN who tries ids
  can hear which stations are saved, though its refusals name nothing), the
  sidebar's count of favorites, the tuner's state and the import's progress. Its stations reach a room through the core's player
  relay (`GET /v1/player-relay/<token>`, below).

And the crucial caveat: **the manifest's permission flags and warnings are
honesty devices, not enforcement.** A flag like `network = true` is the
publisher *declaring* what the plugin does so the trust screen can show
you; nothing stops a malicious plugin from doing things it didn't declare.
The trust decision is about the **publisher**, full stop. The bundled
`plugins/radio` plugin is published by Coders Farm and lives in this repo
where you can read every line — that's the standard to hold third-party
plugins to.

## Stored files are data, never pages of the dashboard

A file in a media library is content the household put there — and the
dashboard is served from the same origin as the routes that hand it back,
with the operator's session alongside. Two rules keep one from becoming
the other:

- **Only what a browser shows inertly is rendered; everything else is a
  download.** `GET /api/documents/raw/{path}` and `GET /api/images/raw`
  open a file in the tab only when it is on a short allowlist: raster
  pictures (PNG, JPEG, GIF, WebP, BMP, AVIF, ICO, TIFF, HEIC), `audio/*`,
  `video/*`, PDF and plain text. Anything else — HTML, XHTML, SVG, the
  whole `+xml` family (`.rss`, `.atom`, `.xsl`, `.rdf`, `.kml`, `.xaml`
  …, which a browser parses as an XML document that can carry a script),
  Markdown, JSON, CSV, a type the host's registry could not name — comes
  back as `Content-Disposition: attachment` with
  `X-Content-Type-Options: nosniff` (believe the declared type, don't
  guess from the bytes) and `Content-Security-Policy: sandbox` (if it is
  rendered anyway, render it in an opaque origin). It used to be the other
  way round, a list of types to download, and the list missed the generic
  XML family (WEB-10): which names map to which `+xml` type depends on the
  host's mimetypes registry, so a denylist can never be complete. The
  classifier is `web/backend/api/inline_serve.py`, and it looks at the
  extension as well as the media type: a name that is a document's
  (`.html`, `.svg`, `.rss`, `.xsl`, …) is a download even under a type
  that would otherwise be allowed.
- **Documents are sanitised on the server, on every load and every
  save.** The Documents editor's formatted documents are `.html` files,
  and an `.html` file in Documents can come from anywhere. The server
  rebuilds each one from an allowlist (`domovoi/richdoc/sanitize.py`):
  only the tags and attributes the editor itself writes, `style` cut down
  to the properties the editor sets on that element (colour, highlight,
  font, size, alignment, widths) with each value matched whole (no
  `url()`, `expression()`, escapes or comments), links to `http(s)`,
  `mailto` and `tel` only, and pictures only as embedded raster
  `data:image/…` (never SVG, never an outside address, so opening a
  document fetches nothing from anywhere). Scripts, styles, frames,
  objects, SVG and MathML go with their contents. The browser applies
  the same allowlist before anything reaches the editor
  (`sanitizeDocumentHtml` in `web/static/sanitize_html.js`), and the
  editor's schema keeps only what it knows. A picture pasted from a web
  page is copied into the document when the site allows it and dropped
  when it doesn't. The raw file is still only ever served as a download
  with the sandbox headers (below). `domovoi/tests/test_documents_formatted.py`
  holds the cases. Two documented limits:
  - The phone app's editor checks every request its page makes against
    the server's verified identity, but Android doesn't show it WebSocket
    connections, so the co-editing socket opened from that page isn't
    re-checked on its own. The page itself (and the token it holds, in
    memory only) was handed over only after the identity check.
  - Sanitising runs in linear time, but a pathological 32 MB document
    (deeply nested, all markup) still takes about 20 seconds of the
    documents pool on load or save; a real document takes about a second.
    Word copies of a formatted document run in their own time-limited
    process instead. A Word copy of a Markdown or text file, and a chat
    draft's Word or PDF file, are built in the documents pool, and one
    longer than 20,000 lines is refused (`413`): building one costs more
    per line the longer it gets.
- **Co-editing keeps the Documents tiers and its own state apart from the
  file.** The co-editing socket (`/api/collab/{doc_id}`,
  `web/backend/api/collab.py`) admits the same household devices the
  Documents routes do; a session that rests only on the dashboard cookie,
  a `?device_token=` link or a blocked device is view-only (its edits are
  dropped), and the `Host` and `Origin` checks guard against DNS
  rebinding. The shared state and version history live in Postgres
  (V042: `collab_docs`, `collab_updates`, `collab_snapshots`), never in
  the file, and go when the document is deleted. Each open document is
  held by its own worker subprocess, the only place pycrdt runs, behind
  a pre-filter that refuses malformed or deeply nested updates; a worker
  that crashes costs only the update that did it, and a document whose
  stored state breaks the worker twice opens single-editor from its file.
  Sizes, rates and the number of open documents, editors and viewers are
  capped (API reference §3.14a). People editing together see each other's
  names and cursors: the presence name is the one the server gives the
  device, never one a client sets.
- **Spreadsheets are checked on the server and never co-edited.** The
  sheet editor's whole-workbook save (`PUT /api/documents/workbook/…`,
  `web/backend/api/sheet_workbook.py`) is parsed and validated in the
  documents pool, not the web process: 400 for a malformed snapshot, 413
  past 50 sheets, 250,000 cells or 5,000 merges, and a 32 MiB transport
  limit. A workbook with parts openpyxl would drop on a load-and-save
  (charts, pictures, pivot tables, slicers, embedded objects, …) opens
  read-only and both sheet save routes refuse it, so a save never strips
  them. A save from a stale copy is refused (409) unless the person
  chooses to keep theirs. openpyxl opens and saves a workbook only in a
  short-lived worker process with a memory cap and a time limit
  (`web/backend/sheet_runner.py`): a few kilobytes of valid XML can cost
  gigabytes to build, so past the cap that one file is refused and the web
  process is untouched. That worker is memory- and time-capped but is not
  inside the document sandbox: it runs as the web server's user, because it
  writes the file. A save looks at the file again just before replacing it,
  and is refused (409) if anything else wrote it meanwhile. Each device has
  one spreadsheet job at a time and one waiting; past that, or a short total
  queue, the answer is that the house is busy (429). "Also open" presence (`POST
  /api/documents/presence/…`) is kept in memory only, names the other
  devices that have the sheet open, and is capped per sheet and in all.
- **Rendered markdown is sanitised before it reaches the page.** Chat
  replies and other markdown previews run `marked` output through
  `web/static/sanitize_html.js`, an allowlist-and-escape pass that keeps
  markdown's own elements, drops every `on*` attribute, drops
  `<script>`/`<style>`/`<iframe>` with their contents, and accepts only
  relative, `http(s)`, `mailto` and inline raster-image URLs in `href` /
  `src` (entity-decoded first, so `java&#115;cript:` is refused too). A
  link's `rel` is the sanitiser's own (`noopener noreferrer nofollow`,
  written first), never the author's. A note never loads a picture from a
  website (FE-5): chat replies render no images at all
  (`web/static/chat_markdown.js`), and the document editor keeps only
  pictures embedded in the file (`data:image/…`). One pasted from a web page
  is fetched once, by the browser that pasted it, and embedded.
  Without the sanitiser loaded there is no preview at all.
  `domovoi/tests/test_markdown_preview_sanitised.py` renders the real
  pipeline and asserts on what the preview would put in the page.

## Data at rest

All of it on hardware you own. Locations, verified against the code:

| Where | What |
|---|---|
| **Postgres** (`domovoi` DB, in Docker, published on `127.0.0.1:6432` only — unreachable from the LAN; password generated per install by `python -m domovoi.env_bootstrap`, rotation in [LINUX_HOST.md](LINUX_HOST.md#two-more-linux-notes)) | Every routed voice turn: one `intents_log` row and one `conversation_log` row — i.e. **transcripts of what your household says to Domovoi** live here, with each room's short-term conversation in `sessions.context` — **kept as long as "Keep voice history" says: 90 days by default** (30 days, 1 year or forever; see [Voice history](#voice-history-whats-kept-for-how-long)); the dashboard reads them back to a paired device only (the household token or an admin session — see the device tier above). A spoken turn's `intents_log` row also carries its stage timings (`timings`: milliseconds and the Whisper settings, no text), which the latency summary (a paired device's read) reads. Also: media play history (default 90-day retention), news items (default 90-day retention), plugin registry, admin credential hash + session token hashes, per-plugin schemas, and `command_capture_rooms` (which rooms an admin opted in to command recording, and since when — no audio). |
| **Postgres: timer history** (V018 `timer_fires`, `timer_fire_deliveries`, `timer_own_only_rooms`) | Every timer and reminder that went off: when it was set, due and fired, the room it was set in, its label and message, the line the origin room spoke (`base_text`) and, per room, whether and when it was announced there and the exact line spoken (`spoken_text`). Kept `timer_fire_retention_days` (default 7), pruned hourly by the core. No web route or push serializes `base_text` or `spoken_text`; the same words are spoken, and logged, on every satellite that announces them (the Pi rows below). Plus which rooms have "Only reminders for this device" on, and since when. See [Timers and reminders](#timers-and-reminders-house-wide). |
| **`~/.domovoi/` on the server** | `setup-code.txt` (only until setup completes; mode 0600), `device-token.txt` (the household device token; mode 0600), `logs/`, `plugins/<slug>.env` (**plugin config including secrets, in plain text** — protect this directory with filesystem permissions), `wake_clips/` (**recordings of your voice** made when you train a custom wake word; played back to paired devices only), `wake_models/` (trained `.onnx` models), `piper_voices/` (downloaded TTS models), `wake_trainer/` (`setup.json`, the wake-word training setup's progress and last error; `logs/<slug>.log`, the whole output of each wake word's last training, no audio), and `captures/` (**recordings of commands spoken in a room an admin opted in**, with their transcripts; at most 14 days, admin-only — see the next section). |
| **Docker volume `domovoi_oww_cache` on the server** (only once wake-word training is on) | The trainer's downloaded training data (about 18 GB) and, per wake word, `runs/<slug>/`: the synthetic clips generated for it and the features computed from them and from its recorded clips. The copies of the recorded clips a run makes there (`positive_train/real_*.wav`) are removed at the end of every run: finished, failed, stopped from the dashboard, timed out, or stopped by a core shutdown (the container runs under `--init`, so its entrypoint gets the stop signal and removes them before it exits; the wrapper stops it with `docker stop` and a 10 s grace before `docker rm -f`). A run killed outright (SIGKILL, out of memory, the box losing power) can't clean up after itself, so the wrapper's stop path, every run's start, and the trainer worker's first pass after the core starts each scrub any `real_*.wav` left in the volume. The originals stay in `~/.domovoi/wake_clips/`. Deleting a wake word in the dashboard removes its folder in the volume too (a training of it is stopped first), and the worker's first pass after a start removes the folder of any word that no longer exists (a delete made while the core was down). **Settings → Voice → Wake words → Turn off and free the space** removes the whole volume, the trainer image and Docker's build cache for it, after showing their size; trained models and recordings stay. By hand: `docker volume rm domovoi_oww_cache` (the next training downloads the data again). The trainer image itself (12.4 GB) holds no household data. |
| **Postgres: rolled-back databases** (Linux update unit only) | When a rollback restores the pre-update dump, the database it replaced is renamed `domovoi_failed_<UTC time>` (and `domovoi_test_failed_<UTC time>`) and kept for inspection: a full copy of everything the row above lists. Only the newest one of each is kept (`DOMOVOI_UPDATE_KEEP_FAILED_DBS`, default 1); older ones are dropped at the next restore. Same credential as the live database. **Voice history in it is as old as the copy**: "Keep voice history", "Delete all voice history" and forgetting a person act on the live database only, so this copy keeps what was said until it is dropped (`DROP DATABASE` it by hand to be rid of it sooner). |
| **`/var/lib/domovoi-update/` on the server** (Linux update unit only) | `backups/pre-<sha>-<UTC time>.dump` and `.test.dump`: a `pg_dump` of `domovoi` and `domovoi_test` taken before every full update, so **everything the database holds** — transcripts, voice embeddings, the admin password hash, session token hashes and the household device token, in plain text inside the dump. Directory 0700 and files 0600, root only; the newest 5 of each are kept (`DOMOVOI_UPDATE_KEEP_BACKUPS`). **They keep the voice history they were taken with**: a shorter "Keep voice history", "Delete all voice history" or forgetting a person doesn't reach them, so older history lasts until five more full updates have replaced them (delete the files as root to be rid of it sooner; a rollback then has nothing to restore). Also `last-result.json` (the last run's steps, with the tail of each failed command's output; mode 0640, readable by root and the service user's group, which is how the core reads it), `pip-freeze-pre.txt` (package versions) and the applied / bad commit SHAs. |
| **The systemd journal on the server** (Linux; the Windows install keeps one inside its WSL distro) | What the core and the dashboard print to stdout: start-ups and shut-downs, warnings and errors, the loop watchdog's stall reports, one line per HTTP request but the routine polls (method, path, status, the caller's address), which room a turn came from and which handler answered it, and voice identification's scores (person ids and numbers). **Since 2026-10-16 no line holds a credential or what was said** at the default level: both processes blank the value of every credential-named parameter in every log line, whatever logger wrote it (`?device_token=` in the URLs the dashboard builds, a WebSocket's `?token=`, a Bearer: `device_token=***`, `domovoi/log_privacy.py`; in a query string the whole value is blanked, whatever characters a chosen household token holds), and a transcript, a search, an announcement or a reply appears only as a word count (`<5 words>`); with `LOG_LEVEL=DEBUG` the words are written too, for as long as it is set. Kept **on disk** (`Storage=persistent`, installed by `provision.sh` and every update so a freeze's record survives a power cycle, [LINUX_HOST.md](LINUX_HOST.md#the-loop-watchdog)) within journald's own limits: by default at most 10% of the file system, capped at 4 GB, with **no time limit** — the oldest entries go only when the cap is reached, which on a quiet box can be months. Readable by root and members of `adm` / `systemd-journal`. **"Forget me", deleting a person or a chat conversation, "Keep voice history", "Delete all voice history" and "never save my voice" do not reach it**: lines already written stay until journald rotates them out. To remove them sooner, as root: `journalctl --vacuum-time=7d` (or set `MaxRetentionSec=` in a drop-in of your own). A journal from before 2026-10-16 can hold the household token (the dashboard's access log printed `?device_token=` URLs) and transcripts (the core logged some at INFO) until it rotates: rotate the household token (Settings → Phones & browsers) and vacuum the journal if that matters to you. Setup's **Copy logs** on Windows copies the last 200 journal lines of a failed start into `provision.log`, with `device_token=` blanked there too (`Redact.KeyValue`). |
| **Media directories on the server** | Your music (`~/Music` by default) and documents (`~/Documents` by default), plus flat podcast and audiobook directories under the config dir (`~/.domovoi/podcasts` and `~/.domovoi/audiobooks` by default; all paths configurable). A page scanned through Domovoi is saved as a PDF in `Documents/Scans/` (its words, as the server read them, are in the database: [Reading scans](#reading-scans)); a draft saved from a chat, a draft a phone sent home and a letter taken by voice are saved as files in `Documents/From Chat/`, and stay there until someone deletes them (deleting the chat does not). |
| **Postgres: listening history** (V051 `music_listens`, `music_room_listeners`, 2026-11-12) | One row per library song each room, browser and phone played: the song id, the room or device id, when, how long, how it ended, and the person it was for (or the household); and, per room, whose its music is now. Kept 1 year by default, 90 days, or not at all ("Keep listening history"); see [Listening history](#listening-history-whats-kept-for-how-long-who-clears-it). |
| **Postgres: chat** (`chat_threads`, `chat_messages`, V034–V039; `help_deliveries`, V035) | The home-server chats of the dashboard and the app: each thread's title, whether you or the chat model named it, whether it is archived, and every message (what was typed or, for a chat-mic turn, transcribed; the dictation of a letter taken by voice; the reply; the model; the device it came from; who the voice was recognized as). A reply that looked something up keeps the search words or page address, the sources shown under it and whether the internet was used, and the thread keeps whether "Allow in this chat" is on. A message that carried documents keeps a one-line summary of each (name, kind, pages, word count, notes); a reply answered from documents keeps the passages the model was given, with their text; a reply about a letter photo keeps the text read from the photo beside it. A long summary's per-part notes (`chat_doc_jobs`, V038) are kept only until the summary is finished, or while a stopped one waits to carry on. Drafts (`chat_drafts`, `chat_draft_versions`, V039) keep every version of a letter or other document the chat wrote: the text, the instruction that produced it, whether the model or a person wrote it, the model, the files saved from it, and the device (and person, when known) that made it. A voice photo search sent to a phone ("Do you want them on your phone?") leaves a `help_deliveries` row: the person, the chat and its title, no text (voice help wrote these too before 1.5.0; it no longer sends anything). **Kept until the thread is deleted** (any paired device can delete one): there is no age limit, and "Keep voice history" does not touch chat. Deleting a thread removes its messages, document jobs, drafts and delivery rows; copies in the pre-update database dumps and in a rolled-back database (the rows above) stay until those are replaced. |
| **`~/.domovoi/chat_uploads/` on the server** | Pictures sent into a home-server chat, letter photos included (the upload and the smaller copy the vision model was sent; up to 20 MB each and 4 a message) and, under `documents/`, the documents attached to a chat or copied in by "Ask about this document" (PDF, Word, OpenDocument, Excel, CSV, text or markdown; up to 100 MB each and 4 a message): the original as `<token><ext>` and the text read from it as `<token>-parts.json`, under random names. They go with the thread they belong to; a document picked in the composer and never sent is cleared out after an hour. Readable by a paired device only. See [Documents in chat](#documents-in-chat). |
| **Postgres: photos and videos** (V078 `media_items`, `media_frames`, `media_segments`, `media_summaries`, `media_faces`, `face_groups`, `face_denylist`, 1.5.0) | What Domovoi works out about the photos and videos in Pictures and Videos, once an admin turns it on: per file its path, size, a fingerprint, the date taken, a caption, tags, text found, a video's transcript with times and summary; with faces on, each face's box and 128-number embedding and the groups and names; with places on, a photo's GPS position and town. Since 1.6.0 (V105) also the albums (`photo_albums`, `photo_album_items`; household or one person's), each person's favorites (`photo_favorites`) and the memberships of files in excluded folders (`photo_parked`, by path), see [Photos organizing](#photos-organizing-albums-favorites-places-memories). `face_denylist` holds anonymous patterns of people who asked to be forgotten and is kept when faces are turned off. See [Photos and videos](#photos-and-videos-understanding-the-library). |
| **Postgres: the guest Wi-Fi card** (V096 `guest_wifi`, `guest_wifi_screens`, 1.6.0) and **`~/.domovoi/secret-box.key`** | The guest network's name, security and whether it is hidden; its password sealed with AES-256-GCM under the key in `secret-box.key` (0600), never as text. The screens an admin chose to show it on: a label, when it was chosen and last read the card, and the sha256 of that browser's key. Kept until an admin removes it. See [The guest Wi-Fi card](#the-guest-wi-fi-card-160). |
| **Postgres: recipes** (V100 `recipes`, 1.6.0) | The household's recipes: name, ingredients, steps, times, how much it makes, notes, and for one added from a link the link, the site's name, the author it names and its picture (at most 1 MB). Kept until someone in the household deletes it. Which recipe a room is cooking, and its step, is kept in the core's memory only and goes after "stop cooking", six idle hours or a restart. See [Recipes and cooking](#recipes-and-cooking-160). |
| **`domovoi/.env` in the repo checkout** | Settings changed from the dashboard's Settings page, persisted as plain text — **including secrets** (e.g. `ACOUSTID_API_KEY`, which the dashboard writes and never reads back: Settings → Advanced shows an admin only whether one is set). Protect it like `~/.domovoi/plugins/`. No value written there may hold a newline or another control character (the configuration page refuses it, and the writer refuses it for every key): the core reads a quoted newline as part of the value, but a line-based reader would see a second setting, which a value could smuggle past the core. The update unit (root) reads it through the checkout's own reader, as the core does. |
| **Postgres: guests** (V023 `guests_seen`, `guest_bans`, `room_queue_items.guest_*`, 2026-10-10) | `guests_seen`: one row per (self-asserted browser id, source address) that a GUEST (no household credential) changed the music from — the id, the address, the user agent, the room, the last action, first and last seen. Written by the core each time it lets a guest act; at most 10 rows per address (newest kept), and a row not seen for 30 days is deleted by the core's hourly `guests_seen_pruner` worker. `guest_bans`: the admin's bans (an id and/or an address, an optional note), kept until lifted. `room_queue_items.guest_device_id` / `guest_source`: which guest queued an entry, gone with the entry's provenance row. All three are read only by an admin (`GET /api/music/guests`, `/api/music/guest-bans`, the admin's queue read); a guest never sees them. No transcript, no recording. |
| **Postgres: satellite problems** (V131 `satellite_link_events`) | For each satellite the house has: the last 20 times its voice socket closed and the last 20 `error` frames the server sent it, nothing older than 30 days. Each row is the time, a code from a fixed list (and the WebSocket close code), whether the house can vouch for who it was (an accepted connection that proved the pairing key), how long the connection had lasted, the satellite's software version, IPv4 or IPv6, and how many times it happened. Everything the house can't vouch for (a refusal before `ready`, a session without a pairing key) is marked unverified, kept apart (errors one row per reason, written at most every few seconds) and never the headline while a verified problem exists, so someone on the network using a satellite's name can't push out its verified history; a name the house doesn't have stores nothing and is only counted in memory. A satellite also reports its own red-light problems (`problem_report`): a time and one of seven codes, anything else dropped, at most 30 in 10 minutes per satellite, only on a session that proved the pairing key. It keeps up to 20 on its card (`~/.domovoi/problems.json`) until the house acknowledges them. The house also notes a too-loud capture itself on any accepted session; without a proven pairing key that entry is marked unverified. No audio, transcript, message text, address or person. Read by an admin only (`GET /v1/admin/satellites/{satellite_id}/problems`); the household's room list still carries only the last disconnect, as before. Removed with the satellite. |
| **Postgres: satellite health** (V022 `satellite_health`, `satellite_outages`, 2026-10-09) | One row per health sample a satellite sends (about one a minute: its memory, fds, CPU, temperature and throttle flags, uptime, mic frames/s, queue depths, link rate and SSID, NetworkManager state, whether its gateway and this core answered; a spare laptop or phone may add its battery level and charging state and whether its mic is blocked), pruned to 24 h per room; and the last 20 outage reports per room (what the satellite's previous process life wrote down before it died: its last sample, the failed connects it saw, the self-check actions it took, why it exited). Numbers and short strings — never a transcript, a recording or a person. Household data on the device-read tier (`GET /v1/admin/satellite/{room}/health`): a paired device learns the room's SSID, uptime, whether a turn or call is open right now, and whether anyone has been reconnecting it, nothing more. The `/v1/admin/snapshot` (device read since security review round 7) carries only when the latest sample and report arrived, never their content. Written only from a session whose `hello` matched the room's pairing token. |
| **Postgres: phone room batteries** (V040 `room_battery`, `room_battery_warnings`, `satellites.battery_say` / `battery_notify` / `quiet_mode` / `quiet_start` / `quiet_end`, 2026-10-25) | Every room's quiet-hours choice (the house's, its own times, or off); each phone room's last battery report (level, charging, on its charger, when), one row per low-battery warning (the room, 20 or 10, the level, whether the room said it, when it opened and when charging closed it) and the room's two switches. Numbers only. Household data on the device-read tier (the room list, `GET /api/satellites/battery-warnings`, the `room_battery` socket channel): a paired device learns whether a phone room is on its charger. **Kept:** the last report and the switches until removed by hand; a warning 30 days after charging closed it. |
| **`~/.domovoi/satellite-logs/` on the server** (`satellite_logs_dir`, 2026-10-09) | The log lines each satellite pushes (`log_push`): what it spooled while it was disconnected and the last 30 s of its ring every 30 s, one file per room (`<room>.log`, 1 MB plus one `.log.1` rotation; a room id that is not plain letters, digits, `.`, `_`, `-` — or a Windows device name — gets a hash of the full id in its file name, so the name never leaves the directory and two rooms never share a file), each line prefixed with the server's receive time, and written only from the room's own token-authenticated session. **The same content as the Pi's ring** — a `heard: <transcript>` line for every utterance and the text of every reply and announcement — so it is served only through the admin-read logs route, like the live ring, and nothing else reads the directory. Lines older than "Keep voice history" are removed with the rest of the voice history every day, and "Delete all voice history" removes every line written until then. Delete a room's file to forget it. |
| **`~/.domovoi/` on each Pi** | `config.toml`, synced sound clips, synced wake models, small state sidecars (`voice`, `wake`, last-synced version, and the `pairing_token` WS-auth secret — mode 0600), a tarball backup of the previous satellite code kept for upgrade rollback, and since 2026-10-09 two small diagnostic files: `last-health.json` (the satellite's last health sample, the failed connects it saw while disconnected, the self-check actions it took and why it exited — written every 10 minutes and before anything it does to itself; carried to the core in its next `hello` and deleted once acknowledged) `log-spool.txt` (a 256 KB ring file of the log lines written while disconnected — transcripts included, as in the ring — pushed to the core on reconnect and cleared), and `self-restarts.json` (when the client last exited or rebooted itself for a self-check, and why: the restart budget, at most 3 an hour). Both stay on the SD card only while the unit is away from its core. |
| **RAM on each Pi** (not on disk) | The satellite's last 10 MB of its own log output, which **includes a `heard: <transcript>` line for every utterance** and the text of every reply and announcement it spoke — since 2026-09-30 that is **every room's timers and reminders** it announced, a reminder's words included (see [Timers and reminders](#timers-and-reminders-house-wide)) — so it holds recent spoken content. Kept in memory only (a log ring is the write pattern that kills SD cards) and lost on restart. Readable through the dashboard's per-satellite **Logs** tab, gated at the same admin-read tier as a config read for exactly that reason. Journald on the Pi keeps its own durable copy, subject to your `systemd` retention. |
| **The Android app's private storage** (on each phone; excluded from cloud backup and device-to-device transfer by `dataExtractionRules`) | The saved servers and the household token for each, the timer alerts' alarm mirror (a reminder's words included, see [Timers and reminders](#timers-and-reminders-house-wide)), and since 2026-09-30 the app's own **problem log** (`files/diagnostics/`): the last 10 crashes, "not responding" closes and main-thread freezes on that phone, each with a trimmed stack trace and Android's description of the exit. A stack can carry an exception message, which may name the server's address. The log is never uploaded and never shown on the lock screen; the owner reads, copies, shares or clears it under Settings → About & updates → Problem reports. Since 2026-10-13, on a phone with **phone chats** (Domovoi on this phone): its language model (`files/models/`, about 2.4 GB, downloaded once from a pinned upstream URL and checked against its SHA-256 before use; "delete model" frees it), the **phone chats** (`files/assistant/`, one JSON file per conversation holding every question and reply as typed or, for a spoken question, as transcribed, with each reply's timing; a lookup's words, where it went and the titles and addresses of its sources; the text read from a photo or a letter photo, beside its answer (since 2026-10-22, any photo's, so a follow-up can reach it); the audio itself is never written anywhere, and a photo asked about is not either: the conversation keeps a "photo" mark), the documents attached to a phone chat and the text read from them (`files/chat-docs/attachments/<conversation>/`) and its drafts with every version (`files/chat-docs/drafts/<conversation>/`), all deleted with the chat; drafts saved as files (`files/Chat documents/`, kept until deleted there); the own search for lookups, if one is set (the SearXNG address or Brave key, sealed with a Keystore key); and its few choices (`shared_prefs/assistant.xml`: CPU or GPU, Wi-Fi only, whether typed replies are read aloud, which conversation is on screen). A phone chat is never uploaded or copied to a Domovoi server as a whole (and the server's chat history never comes to the phone); the model reads only the conversation it is in. What leaves the phone from a phone chat is only what the person allows or picks, each time: a lookup's words ([Looking things up](#looking-things-up-chat-lookups); at home a search's words first go to the home server's own sources, which stay in the house, and the allow card comes before anything goes to the internet), a document or letter photo handed to the home server, or a draft sent home ([Documents in chat](#documents-in-chat)). The owner deletes one, or all with "clear all conversations", in the assistant; uninstalling removes everything. Since 2026-10-15, the **reply reports** the owner chose to make ("report this reply", `files/assistant-reports/`, one JSON file each): the reported reply, the question before it, the model, when, the app version and the owner's note, nothing else. They stay on the phone, apart from the conversations (clearing those keeps a report), until deleted in the assistant's model settings; "email draft to coders farm" opens the owner's email app with one addressed to info@codersfarm.org and "share as text" hands one to Android's share menu; nothing leaves the phone unless the owner sends it from there. Since 2026-10-21 (One Chat) a home-server chat's reply can be reported the same way; such a report is handed on (email draft or share) and never saved on the phone, and it holds the same fields with `place: "home server"` and the server's model name, no thread id or household detail. No report is sent anywhere by the app itself (`REPORT_DESTINATION`; the HTTPS option, when chosen, sends only the report's own fields, without the household token). |

Nothing is stored anywhere else. Backup story = back up Postgres, the
directory trees above, and `domovoi/.env` — see the
[FAQ's backup answer](FAQ.md#how-do-i-back-up-and-restore).

## Voice history: what's kept, for how long

Owner, 2026-10-17 (before 1.0): what people say to Domovoi was kept with no
limit, forgetting a person only took their name off it, and there was no
delete. Now there is a limit, a delete, and forgetting someone removes what
they said. Everything below is `domovoi/voice_history.py`,
`domovoi/workers/voice_history_pruner.py`, V030, Settings → Privacy → **Keep voice
history** on the dashboard (the setting's one control since 1.5.0; Settings → Household →
People → **Voice history**, which holds Delete all, and Settings → System → Advanced → Privacy show
it and link there) and Settings → Privacy → **Command recordings** (the opt-in command
recordings, below; it was called "Voice history" before 1.5.0, and its old address
`#settings/voice-history` still opens it). Chat is not voice history: a
home-server chat is kept until it is deleted (see [Data at rest](#data-at-rest)).

Names as a hint to speech-to-text: with each voice command's audio the house
also sends a few command words, the household's people's names and the rooms' names to the speech
service (the home one it already sends the audio to), so it spells them right.
Nothing else goes with them, nothing logs them, and the `stt_name_hints_enabled` setting (on by
default) turns it off.

| | |
|---|---|
| **What voice history is** | Every routed turn — what was said and what Domovoi answered (`conversation_log`: the Conversations and Sessions tabs read it) and its routing record with the transcript (`intents_log`; the dashboard's `[ui]` actions are rows there too, and so is the fast lane's own hearing, inside `timings`) — plus each room's short-term conversation (`sessions.context`: the last exchanges, the last answer for "say that again", what a turn parked waiting for a "yes") and the satellites' logs kept on the server (`~/.domovoi/satellite-logs/`, a `heard:` line for every utterance and the text of every reply). A turn said into the app's chat mic is one of these too (room `phone-<device id>`). |
| **How long** | **Keep voice history**: 30 days, **90 days (the default)**, 1 year, or forever. Once a day the core deletes everything older: both logs' rows, a session idle that long, the older exchanges of a room that is still talking, and the older lines of the satellites' logs. Saving a shorter setting does it at once (Settings → Privacy → Keep voice history asks first). Forever deletes nothing on its own. The setting is `VOICE_HISTORY_KEEP` (`30`, `90`, `365`, `forever`); a value written in `.env` by hand rounds **up** to the next choice, never down (45 keeps 90 days; 0 or more than a year keeps everything), and anything unreadable (`6 months`, `2y`, a typo) deletes nothing: it reads as forever until it is fixed, and the log says so once. **The first run after the update that brings this deletes everything older than 90 days** unless `VOICE_HISTORY_KEEP` says otherwise. A run is skipped, with a warning in the log, when the server's clock looks wrong: earlier than the newest turn, or so far ahead that every turn would go; so a house that has said nothing for longer than the setting keeps its last turns until somebody speaks again. |
| **Deleting it all** | Settings → Household → People → Voice history → **Delete all voice history** (an admin), after a confirmation that names what goes and what stays. Everything said until that moment goes, everywhere: the rows of both logs, every room's short-term conversation and the satellites' logs. It runs on the server as a job (`voice_history_jobs`), in the same small batches as the daily run; the page shows its progress, a restart in the middle finishes it at the next start, and a failure is retried within the hour. Something said after the press stays. |
| **Forgetting one person** | "Forget me" in the person's own voice (said to a room or the app's chat mic; never typed), answered **yes** to "Say yes to delete everything you've said" (the very next turn, within a minute, in the same room or on the same phone, and not in somebody else's recognized voice; anything else deletes nothing), or People → a person → **forget person** (an admin), deletes **what they said**: every turn voice identification attributed to them as the **speaker** (the turn's `person_id`), with Domovoi's answers, and the short-term conversation of each session they spoke in (those entries name no speaker, so the whole of it goes); then the person, their voice samples, memories, favorites and preferences — one transaction. **A turn in which somebody else said their name is not theirs and stays**: it carries the other speaker's id, or none, and the text is never searched. A voice that only *claimed* their name loses only the samples it added and deletes no turns (S1 above); what that voice said while it was recognized as them stays filed under them, and goes with their own "forget me". The "forget me" and the question are theirs and go with the rest; the "yes" is written with nobody's id on it and goes when the setting's window passes. The tool router never offers the forget command on talk about forgetting something else ("forget about it", "forget that"). |
| **Who can read it** | Unchanged (the 2026-10-16 delta review left this tier as it is): any **paired device** — one holding the household token (a header, or `?device_token=`), or an admin's session (the Bearer, or the dashboard's cookie) — reads a room's Conversations and Sessions (`GET /api/satellites/{room}/conversations`, `/sessions`) and a person's (`GET /api/people/{id}/conversations`, `/sessions`); anything else on the LAN gets `401`. Before first-run setup everything is open to the LAN, as everywhere. `GET /api/voice-history` — the setting, how many turns are kept and since when, the last cleanup and delete, never a word — is the same tier. Changing the setting and deleting it all are an admin's (Bearer; `501` before setup); forgetting a person from the dashboard is an admin's (Bearer; the pre-setup grace kept, like every person and profile delete). |
| **What stays** | Memories already extracted from conversations (their own table; delete one on the person's Memory tab), voice samples, voice notes, timers and their 7-day history, the music played ("Recently played", its own 90-day setting; the listening history, its own setting, below), chat threads (a chat-mic turn is also a message in its thread, kept until the thread is deleted; forgetting the speaker clears its speaker mark), the opt-in command recordings (14 days at most), the names a person taught for an artist, and people themselves. |
| **What other features keep or lose** | **Memories**: the extractor reads only the turns since its last pass, for people heard in the last week, so the memories it made stay and nothing new is missed at 30 days or more. **"Recently played"**: its own table and setting, unaffected. **The routing eval** (`scripts/eval_routing.py`): its own fixed corpus, unaffected; looking through `intents_log` by hand for misroutes reaches back only as far as the setting. **Voice ID's room learning ("drift")**: counts confident matches in memory and keeps samples, not turns, unaffected. The latency summary reads the last week's timings, unaffected. In a room idle longer than the setting, "say that again" and "play that again" start fresh (the session went). A room's "last heard" comes from the satellites' health rows and `people.last_seen_at`, not from turns. |
| **What it doesn't reach** | Copies taken before: the Linux update unit's pre-update database dumps (the newest 5, root only) and a rolled-back database (the newest one) keep the history they were taken with until they are replaced ([Data at rest](#data-at-rest)); a backup you made yourself; the server's journal (word counts only since 2026-10-16) until journald rotates it; each satellite's RAM ring and its own journal; a Pi's `~/.domovoi/log-spool.txt` (its `heard:` lines while it is away from the core, cleared once pushed); a Windows laptop satellite's `logs\satellite.log` (rotated by size, `heard:` lines included); and, with chat mode on (off by default), what the Letta server keeps of a conversation. |
| **What it sends anywhere** | Nothing. The log line for a run says how many rows went, never what they said. |

## Listening history: what's kept, for how long, who clears it

Up next P1, owner decisions 2026-11-12. Domovoi now remembers the songs each
player played and who they were played for, so Up next can learn what a
person (or the house) lets play and what they skip. Everything below is
`domovoi/music_listens.py`, `domovoi/workers/listen_logger.py`,
`domovoi/workers/music_listens_pruner.py`, `web/backend/api/music_listens.py`,
`web/backend/api/devices.py` and V051; on the dashboard it is Settings →
Privacy → **Listening history** and each person's People page.

| | |
|---|---|
| **What is recorded** | One row per **library song** a player played (`music_listens`): the song (by id; no title is copied), the room or the phone/browser id, which kind of player, when it started, how many seconds really played, its length, and how it ended (`finished` at 90 % or more, `skipped`, `stopped`), plus the person it was for, or nobody (the household). Streams, podcasts, audiobooks, radio and files outside the library are never recorded. No words anybody said, no address. |
| **Who writes it** | **Rooms**: the core watches each room's music player every few seconds and writes a song when it ends; a skip from any skip path (voice "next", the dashboard's and the app's skip) marks it skipped. **Browsers and phones**: the player posts its own songs (`POST /api/music/listens`, household token), in batches, up to 7 days late from a phone that was offline; a batch sent twice lands once. The server doesn't take the player's word for everything: it works the outcome out again from the seconds played and the length (only "skipped" is the player's), refuses a batch in which one device played longer in total than the time since its first song began, and drops a device's rows past 3,000 in a day, and all phones' and browsers' rows together past 20,000 (a device id is the client's own word, so a new one each batch would slip the first cap). |
| **Whose a song is** | **A room's**: the person whose recognised voice last started music there (an unrecognised voice: the household), or the person the phone or browser that last replaced the room's queue is claimed by (`music_room_listeners`, one row per room). That record holds only for the music it started: once the room stops, a song played after it is the household's until someone starts music again, and a room stopped for 30 minutes forgets it. **A phone's or browser's**: the person picked in its "listening as", else the person the device is claimed by ("this is me", below), else the household. **A shared screen's** are always the household's: a "listening as" pick there is ignored by the server, and the browser forgets a saved pick when it is marked shared. The "listening as" pick and every device id are **self-asserted** within the household, exactly like the spoken-audio resume positions: the household tier trusts the household, so a family member can file a song under someone else. Room queues and their "added by" stay household-visible; nothing here shows a person on a guest's screen. |
| **How long** | **Keep listening history**: **1 year (the default)**, 90 days, or **Don't keep** (`MUSIC_LISTENS_KEEP`: `365`, `90`, `off`). The core deletes what is older every 6 hours and at once when the setting is saved (the page asks first when the new choice keeps less). **Don't keep** records nothing new and deletes everything kept, and prunes once more a minute after the save (a batch a player had on its way when the setting changed); Up next then picks from the library alone. A value written in `.env` by hand never deletes more than asked: a number rounds up (30 keeps 90 days; 0 or more than a year keeps a year), and only `off` / `don't keep` / `none` / `no` turn it off; anything unreadable keeps a year, and the log says so once. |
| **Each person clears their own** | People → a person → **listening history · clear** deletes that person's songs, everywhere (`DELETE /api/music/listens/people/{id}`). The server allows it to **an admin** (Bearer, or a box before setup), and to **a phone or browser claimed as that person** that is not a shared screen, **presents its claim key** (below), and said "this is me" **more than 10 minutes ago**. Anything else is refused (`403`, saying why and who may) and the dashboard offers the admin password. The household's songs and other people's stay. |
| **Deleting it all** | Settings → Privacy → Listening history → **Delete all listening history** (`POST /api/music/listens/delete-all`): every song, everyone's and the household's, from every room and device, and whose each room's music was. **Admin, security tier**: Bearer only, `501` before setup, like "Delete all voice history". |
| **Forgetting a person** | Deletes their listening history with them (`ON DELETE CASCADE`), whichever way the person is forgotten; a room whose music was for them becomes the household's, and a phone or browser claimed as them becomes nobody's. |
| **Who can read it** | `GET /api/music/listens/summary` (how long it is kept and how many songs each person has, never a song) is the **device read** tier, like the rest of the People page. Up next reads the songs on the server. The one route that returns them is the admin's **Queue history** (`GET /api/music/up-next/history/…`, **admin read**, 1.4.0): one Up next session's picks with how long each played and how it ended, read-only. |
| **What it doesn't reach** | A phone's outbox of songs not yet sent (on the phone, until sent or 7 days old) and a browser's (`domovoi-listen-outbox` in that browser's storage, at most 500 rows); database backups taken before a delete, until they are replaced ([Data at rest](#data-at-rest)). |
| **What it sends anywhere** | Nothing. The log line for a delete says how many rows went, and whether an admin or the person's own device did it. |

### Whose phone or browser this is ("this is me")

A phone or browser can say it is one person's (`devices.owner_person_id`,
V035; `PUT /api/devices/{device_id}/person`; People → a person → **this is
me**, or the app's "This phone belongs to"). What it plays is then that
person's listening history (and, in a later phase, their favourites), and
it may clear that person's history without the admin password. That second
part is why a claim is not free for all. A claim can also be **confirmed**,
and a confirmed one shows that person's private chats
([Chats follow the person](#chats-follow-the-person)). The rules, in one place
(`claim_decision` in `web/backend/api/devices.py`), also applied to the
`owner_person_id` the Android app sends with a registration that changes it
(where a refusal is quiet: the device registers and keeps the person it
had; a registration that names the same person, or none, touches nothing):

| Who asks | To do what | Answer |
|---|---|---|
| A guest (no household credential) | anything | `401` — the route is device tier |
| A shared screen (`devices.shared_screen`) | claim anyone, even with an admin | `409` — a shared screen is nobody's; marking a device shared drops its person |
| The device itself, claimed by nobody | claim a person **nobody** has claimed | allowed; the answer carries its **claim key**, once. A device that holds a device key proves itself with it: named by its id alone it is "another device" (next rows), and a registration naming an owner for it without its key changes nothing (round 7 final R7F-CLAIMS-1: otherwise anyone with the household token could claim a nobody's device, so its private chats became that person's, then release it). The same holds for a keyless device that is nobody's and owns private chats (a 1.4.x device's, V086): its first device key, or an admin, comes first, and the chats become the person's when that claim lands |
| The device itself, claimed | claim the same person again, let go, or switch to a person nobody has claimed | allowed **with its claim key** (`X-Domovoi-Claim-Key`); a new key on a claim, none after letting go. Without the key: `403` |
| The device itself, claimed before keys (V035, or set by an admin) | say "this is me" again for the same person | allowed **only with the row's device key** (1.5.0, R7-CHAT-1), and it gets a key; named by its id alone: `403 claim_needs_approval` (its first device key needs a yes, below); letting go or switching first: `403`, "say this is me again" |
| The device itself | claim a person **another device already has** | `403 claimed_elsewhere` — one of that person's devices says yes (claim approval, below), or an admin |
| Any device | change **another** device's person (claim or release) | `403` — an admin's |
| An admin (Bearer) | set or clear any device's person (Settings → Phones & browsers → Known devices) | allowed, except on a shared screen; the device's claim key is wiped (it says "this is me" again to act as the person) |
| Anyone on the LAN, **before first-run setup** | set or clear any device's person | allowed — before setup everyone is the admin, as on every surface that keeps the pre-setup grace |

**The claim key.** A device id is self-asserted within the household (the
registration cookie, `X-Device-Id`, `X-Domovoi-Device-Id` or
`?device_id=`), and the household could read other devices' ids (a room
queue's entries carried the adding device's id until 2026-11-12; now only an
admin's read does). So the id alone never lets a device act as its person.
When the device itself says "this is me", the answer carries a **claim key**
once (`secrets.token_urlsafe(32)`); the server keeps only its SHA-256
(`devices.claim_key_hash`, V051) and compares a presented key in constant
time. The browser keeps it in its storage, per server, and sends it on its
API calls; the app keeps it in its own storage. Acting as the person —
clearing their listening history, switching or letting go of the claim,
later their favourites — needs it; an admin doesn't. A new claim issues a
new key; an admin setting or clearing the device's person, marking it a
shared screen, or the device letting go wipes it. A claim and an admin
marking the device shared at the same moment take turns (the device row is
locked, and the write refuses a shared screen).

**Since 1.5.0 (L39 and L40 of the review of 2026-11-22, closed in 1.5.0).**
Chat reads no longer hand out the device ids messages and draft versions
were sent from (`GET /api/chat/threads/{id}/messages`,
`GET /api/chat/drafts/{id}`): each row says `mine` instead — true when it
was sent with the id the caller names in its own `X-Device-Id` header,
false for every row when there is none — and keeps `device_name`. `mine`
is a display hint only ("this browser", "edited by you"), so the
self-asserted header is enough for it. Writes still carry `device_id` as
before. And a person's own music-mix sliders (`PUT
/api/people/{id}/music-mix`) now take the same claim-key check as clearing
their history: from a device claimed as that person, the request carries
`X-Domovoi-Claim-Key`; without a matching key it is refused `403`
`{"detail", "code": "claim_key_required"}`. An admin skips the check.

**Claim approval (1.5.0).** A second phone or browser of someone who
already has one asks that person's devices instead of an admin
(`web/backend/api/claim_requests.py`). The asker must BE the device in the
path, proven by its own **device key** (a keyless app from before 1.5.0,
or a caller that doesn't present the key, gets the admin route), may not
be a shared screen, asks at most 3 times in 10 minutes, and has one ask
waiting per person. An **approver** is a device linked to that person and
proven by ITS device key (never the asker, never a shared screen), or an
admin; the first answer wins (one conditional update), a "no" blocks the
pair for an hour, a request lives 5 minutes (a "Someone new" one, which
only an admin answers, until an admin answers or the asker cancels, at
most 7 days, and its yes is collected within as long) and an approved one is
collected within 10. Because a "Someone new" ask waits so long, and a script
holding the household token can register fresh device ids that each pass
the per-device limit, those asks are also capped (R8-MAIN151-3): at most
**20 wait house-wide** (one more is `429 too_many_waiting`, "too many people
are already waiting for an admin to add them", until an admin answers some
or they run out) and at most **5 an hour from one network address** (`429
too_many_from_here`), whatever device ids it uses; an ask takes its place
before any database work, so a burst from one address can't pass the check
all at once, and gives it back if it comes to nothing. The admin's list shows
the oldest 100 waiting asks with a `total`, and an admin (a live Bearer,
as for a single answer) can decline every waiting "Someone new" ask at
once (`POST /api/admin/claim-requests/decline-new`). The asker's first read after the yes links it and
mints its claim key through the claim route's own write, returned once,
to the asker alone (anyone else reading the request gets 404). Every
route is device tier, so a LAN stranger sees nothing; the realtime events
carry ids only (`claim_request`, `claim_request_answered`,
`device_owner_changed`), and names reach only proven approvers and admins
through their reads. Any paired device may read how many requests wait
for an admin (`GET /api/claim-requests/waiting`, since 1.5.1): a count and
the newest one's time, never who, so a browser whose admin sign-in lapsed
says "Someone is waiting for an admin to say yes" and offers the sign-in. Every approval is recorded (who, when) and shown on
People → the person → Devices to the person's own devices and admins,
where an admin can remove any device; the approval card names the asking
device and its kind, and both screens show a four-digit code to compare.
**The weakest case:** a confirmed phone or browser that someone left signed
in and unattended (a family tablet, a browser others use that isn't marked
shared). Whoever is at it sees the chats that follow its person, and can say
yes to another device, which then shows them too. Both stay visible: the new
device is listed under People → the person → Devices. To close it, press
"this is not me" on the device, or mark it a shared screen. Replacing another
device's key is never theirs to approve (below).

**First device keys (R7-CHAT-1).** A device id is self-asserted, so the
household token alone no longer mints a row's FIRST device key when the
row already has a person or owns chats (migrated 1.4.x chats included, even
when the registration is what inserts the row): someone who knew the id
would otherwise take that device's private chats and everything that
follows its person. Such a row gets its key only with its claim key (a
1.4.x phone kept it), from a registration carrying a live admin Bearer (never
the pre-setup grace), or after a yes from one
of that person's keyed devices or an admin (the `device_key` ask: the key
is handed to the asker at the ask, inactive, and becomes the row's on the
yes). Until then the device works as a keyless household caller: shared
chats only, its private chats hidden. A row whose person has no keyed
device anywhere, or that has no person, is an admin's to confirm. A device
that lost its key recovers the same way under the same id (a yes replaces
exactly the key it lost); the server never takes a re-registration under a
new id as proof the old id's chats are abandoned, and only an admin's
"move them to it" (audited, `device_moves`, security tier) re-points them.
A fresh id with no person and no chats still gets its key at once.
**Every device-key yes needs the typed code, with one exception** (owner decision
2026-11-30, closing the R7-CHAT-1 residual): since an id can be named by
anyone with the household token, whoever asks first under a 1.4.x phone's
id holds its first-key request. The approval card therefore never shows
the code of a `device_key` ask, a first key or a replacement: the approver
types the four digits the asking device shows, so a yes reaches only the
device in their hand. A missing or wrong code is refused and counted; the
fifth closes the request. **Replacing a key is an admin's** (review of
1.5.0's claim approval, finding 1; round 7 final R7F-CLAIMS-2, owner
decision 2026-11-30): an ask that would REPLACE a row's key says so on the
card ("Yes signs out the device called … that uses this key now"), only an
admin with a live Bearer may say yes to it (one of the person's own
devices could otherwise ask under the other device's id, read the code
from its own ask, and approve it), and the device holding the key is told
(an id-only event) and may say no. A key never presented since the update
counts as in use, not idle. An answer never counts the pre-setup window as
an admin. **The exception** (owner decision 2026-12-31): a browser asking for
its own key while signed in as admin is approved with one press, no code.
The server decides it from the request alone: a live admin Bearer (not the
cookie), the ask's new key in the device-key cookie (the key is given to
the asker alone), the dashboard's header naming the asker's id,
and an ask still waiting. An admin anywhere else types the code. **What
this still allows:** an approver who types the code of an ask that isn't
theirs, which needs that device's screen in front of them; and whoever uses
an unlocked browser that is signed in as admin can give that browser a new
key without the code (which was on its screen anyway).

**A private chat is the device's AND the person's (owner decision,
1.5.0).** A private chat belongs to the device and the person it was made
under (`chat_threads.owner_person_id`, V090; a chat that also follows the
person records it in `chat_threads.follow_person_id`, V133, below).
Unclaimed ("This is not me"),
or claimed by someone else, the device sees shared chats only; claimed
again by the same person, they come back. A device that was nobody's
keeps the chats it made meanwhile when it takes a person: they become that
person's, so a first "this is me" hides nothing. Nothing is deleted, the
device id and key never change, and admins see every chat as before. A
phone's photo deliveries follow the same rule. The unclaim answer says
`refresh: "full"` and every open screen of that device reloads. A change
of whose a device is (not its first claim) also ends an admin sign-in on
it (owner decision 2026-11-30): its phone admin grant and the sessions it
minted are revoked, and so is the admin session the device presents when
it makes the change itself; its tabs drop their admin token on the
`device_owner_changed` event. Every admin session is bound to the phone or
browser it was signed in on (V090), so the server revokes all of that
device's sessions, a closed tab's cookie included. Sessions from before
V090 name no device and end once at the upgrade (every admin signs in
again); a sign-in that names no device at all (a script) is unbound, and
only a password change ends it.

**What this still allows.** Claiming a person **nobody has claimed** stays
easy on purpose (owner decision 2026-11-12: "this is me" should just work).
So any household device can claim, for example, a child or anyone else who
only uses voice and never claimed a phone, and after 10 minutes clear that
person's listening history. The 10 minutes is the brake: within them only
an admin can clear it, so a claim made to wipe someone's history at once
doesn't; after them it is a household member deleting another's music
history, visible on the People page (the device shows as theirs). Whoever
can read a device's own storage (the browser's site data, the phone's app
data) holds its key. Song attribution (a "listening as" pick, a room's
starter) stays self-asserted: a household member can still file songs under
someone else.

## Satellite diagnostics (read-only, admin)

Owner decision 2026-11-22: the safe alternative to a remote terminal. A
room drawer's **Diagnostics** tab shows what an admin would otherwise SSH
in for, and nothing more (`satellite/diagnostics.py`,
`domovoi/satellite_diagnostics.py`).

| | |
|---|---|
| **No command input** | The core sends `diag_request` with a probe NAME and no other field. The device looks the name up in a fixed allowlist (`recent_logs`, `network`, `system`, `audio`, `versions`, `service`, and `mic_dsp` on an XVF3800 that declared it) and refuses any other, running nothing. Nothing the core or the dashboard sends reaches a subprocess, a file path or a pattern. |
| **What runs** | Only what the satellite's own account may: `/proc` and `/sys` reads, `ip route`, `iwgetid -r`, `systemctl show` for its own unit, a TCP connect to the server and the gateway, one DNS lookup of the server's name, the audio device list, and on an XVF3800 the five DSP reads `satellite/mic_dsp.py` already makes (no write, no new `xvf_host` call or sudo rule). No sudo rule was added for it, and none may be. |
| **What leaves the device** | Each answer is cut to 4000 characters, control characters are taken out, the pairing token is replaced wherever it appears, and so is anything secret-looking: `Bearer …`, `token=` / `password:` / `api_key` / `psk` / `cookie` values, private-key blocks, long hex and base64 runs. A `key=value` secret, or one after `password` / `secret` / `psk`, is blanked to the end of its line (all of a multi-word value). The Wi-Fi network's name is never sent: the network probe shows the first 8 hex digits of an HMAC-SHA-256 keyed with the house's server fingerprint (two rooms of one house compare; a table of common names made elsewhere doesn't apply), and the recent-logs probe replaces the name wherever a log line holds it. The device runs at most 8 probes at once, refilled about one every three seconds, whatever the server asks. The core cleans every answer again with the same rules before serving it, and keeps none: the socket's receive loop only cuts the answer to 32,000 characters, and the cleaning runs on a worker thread with a 5-second deadline. Every rule is bounded and starts at a word, so its work is linear in the text: an answer built to make a rule backtrack can't hold the core (one did, for about 18 minutes, before 1.5.0 shipped). |
| **Who can run it** | An admin (Bearer, the admin tier at both hops; not the household token). The recent-logs probe carries the satellite's log lines, which include what the room heard, the same content the drawer's Logs tab already gates. Rate-limited per satellite (18 probe runs a minute). Nothing is kept: results live in the admin's browser tab. |
| **Which devices** | Only a connected device whose hello declared `diagnostics`; the dashboard shows the tab for no other (and the core sends no frame to it). |

## Support sessions: an admin's shell on one satellite

Owner decision 2026-11-22 (1.5.0), with the owner's answers of 22 Nov. For
the rare fault that diagnostics and the fixed actions can't fix, an admin
may open a real shell on ONE satellite from the dashboard
(`domovoi/support_sessions.py`, `domovoi/support_routes.py`,
`satellite/support_shell.py`, `web/backend/api/support_sessions.py`).

**Why it gives a thief of the server nothing new.** The server already
controls its satellites: a code push runs new code as the service account
and a plugin payload runs a declared script as root. So a shell is held to
three rules: it is no easier to get than a code push, it is obvious, and it
gives the satellite no new power over the server.

| | |
|---|---|
| **Who can open one** | An admin on the web dashboard, at the security tier (Bearer only; the cookie opens nothing; 501 before setup), whose session proved the password within the last **5 minutes** (`admin_sessions.signed_in_at`), and who types the **password again** in the Open dialog (checked behind the login backoff). A session minted from a phone grant has no `signed_in_at`, so it never opens one; the phone apps don't offer it. |
| **Which satellites** | Only one whose hello declared `support_shell` (never assumed, not even for a Pi), and only a **Raspberry Pi on a prepared card** that holds the **root-owned server pin** (`/etc/domovoi/server-identity.json`), whose account can't use sudo, and that has **no known way from its account to root**: the device declares it only when stage 1's `/var/lib/domovoi` exists, the root pin is there, its unit gives it a watchdog socket (`NotifyAccess=main`), no `domovoi*.service` running as root starts code from a path the account can write, `sudo -n true` fails, and no rule in `sudo -n -l` lets it run `ALL` or hand the XVF3800 tool free arguments. A hand-built Pi whose user is in `sudo` never declares it (the shell would be root there). **A card prepared before 1.5.0 offers it only once its update has switched it** (the first reboot after the satellite update; "The satellite service account" below): until then its provisioning unit starts the account's own code as root at boot and its sudoers allows `xvf_host` with any arguments, both ways to root from the shell, and the check refuses it. Spare PCs and phones never declare it in 1.5.0, and the core refuses one that does. And only while that satellite's **Allow support sessions** switch is on: off by default; turning it on needs the same 5-minute sign-in; turning it off needs any admin and ends an open session. |
| **Only the server can open one** | The satellite's WebSocket is plain `ws` and its frames carry no authentication of their own, so a host in the middle of the LAN could otherwise inject frames. Every frame that arms, opens or types into a shell is therefore **signed by the server's identity key** (Ed25519, the key a satellite pins; context `domovoi-support-v1`, used for nothing else, so no health answer or manifest signature can stand in for one). The signed document holds the frame's kind, the **satellite's id**, a **nonce the satellite sent in this connection's hello** (new on every connect), the **satellite's pinned support key** (below), the issue time (within 2 minutes of the device's clock) and the frame's own fields: the session id and limits for `support_open`; a sequence number, the bytes and whether a key was pressed for each `support_input`; the switch for `support_allow`. The satellite checks it against its **root-owned** pin and acts only on the signed values; an unsigned, forged, stale, replayed (a used session id, an input number not past the last), other-satellite, other-connection or other-key frame is refused. **The satellite holds its own copy of the switch**: off at every connect, set only by a signed `support_allow` the core sends after `ready` and whenever an admin flips it; an open before it is refused. While the device offers sessions, a remote `set_config` may not turn `leds.enabled` off, set `leds.brightness` below 4 or `leds.num_leds` below 1, so the magenta light can't be switched off from the network first. **And the other way:** every frame the satellite sends about a session (`support_opened`, `support_refused`, `support_output`, `support_echo`, `support_closed`) is **signed by the satellite's own support key** (below), under the same context with a direction label (`domovoi-support-v1`, then `satellite-to-server`, then the document, so a frame signed one way can never pass as one signed the other), over its kind, the satellite's id, this connection's nonce, the session id, a **sequence number that rises on every frame the satellite sends on the connection**, and the frame's fields (the output bytes, the echo state, the end reason), which travel only inside the signature. The core refuses an unsigned, tampered, replayed, out-of-order, other-kind, other-satellite, other-connection or other-session frame, logs the refusal (kind, satellite, the session's first digits, why; never the content), and counts it for nothing: a forged `support_closed` ends no session, and no run of forged frames closes the socket. A close that never arrives runs into the session's own limits. |
| **The satellite's support key** | An Ed25519 key the satellite makes once (`~/.domovoi/support_key`, 0600, its account's; the shell's sandbox hides it), sent as `support_key` in every hello. The satellite had no key of its own before 1.5.0 (the pairing token travels in the clear in the hello, so it proves nothing against a host in the middle). The core **pins** it (`satellites.support_key`, V082/V083) when an admin **approves the satellite's pairing**, a step a person already confirms. A device that proves its approval (the exchange in `satellite/pairing_proof.py`, version 3, used with a server that signed `pairing_proof >= 3`) binds the `support_key` of its hello into the exchange's transcript, after the pairing token, so the key the admin approved is the one the device holds: a host in the middle that swaps, adds or strips the key makes the device's confirmation fail, and nothing is bound or pinned. A request approved by the code the core compares (the device's code in its hello: a device whose server could not prove an approval, or a phone) keeps the key its parked hello presented and pins it on approval; that hello carries the pairing token too, so the key there is exactly as safe as the pairing itself. A **re-pair** (resetting the room's pairing, then approving again) pins the key the device holds then, or drops the pin when it presents none; turning the switch off no longer clears it. A satellite presenting any other key on a later connection (a reflashed card, or a key put in the hello on the way) is sent a signed "not allowed" and no open, the switch refuses to turn on for it, its normal voice use is unchanged, and the room drawer says "this satellite's support key changed; re-pair it to use support sessions". **A satellite paired before this** has no key pinned until it is re-paired. For one of those, turning the switch on pins the key the connected satellite presents at that moment, as 1.5.0 did before; the switch's confirm dialog says the key is being trusted now (see "Not closed yet"). The switch can't be turned on for a satellite that isn't connected or sent no key. The core also names the pinned key in every frame it signs, and the satellite refuses one that names a key other than its own, so a swapped key never reaches the shell. A device that can't make or read its key doesn't declare `support_shell` (fail closed). |
| **What it is** | A PTY running the account's login shell as the service account, which on a device that declares it has no known way to root (the qualification check above enforces it on every connect), inside the satellite's own locked-down unit (`ProtectSystem=strict`; writable to the client only `~/.domovoi`, `~/domovoi`, `/tmp`), with a clean environment and `TERM=xterm-256color`, and inside a **sandbox of its own** (`satellite/support_sandbox.py`), so nothing the shell writes outlives the session: its own user, mount, PID and IPC namespaces, made by a helper running as the account (unprivileged user namespaces: no root, no setuid helper, no new sudo rule); **every mount read-only**, the home folder, `~/.domovoi` and `~/domovoi` included (the code sync's layout leaves `~/domovoi` writable to the account, because the client runs from it, so the sandbox is what makes it read-only to the shell); a **private, size-capped, in-memory tmpfs** on `/tmp`, `/dev/shm` and `/dev/mqueue`, which holds the session's working directory, `HOME` and `TMPDIR` (`/tmp/session`, made fresh at open); its own `/proc`, so the shell sees and signals only its own processes; the shell is PID 1 of its namespace, holds no capabilities after it starts (it can't undo a mount), and runs with `no_new_privs`. The tmpfs exists only in that mount namespace and is freed with its last process, so every end (`exit`, the limits, End, the service restart, a client crash, a power cut) removes it, and there is never anything on disk to clean up at the next start. The helper kills the namespace when it is hung up and dies with the client. A device that can't build the sandbox (the helper's probe at start: built, and the home folder, `~/.domovoi` and `~/domovoi` refuse a write from inside) doesn't declare `support_shell`. One cost: the shell can read the configuration but not change it; changes go through the dashboard, as before. No new sudoers line, no new helper, no new port: the bytes ride the satellite's existing WebSocket as base64 in JSON text frames (docs/uml/satellite-protocol.md). A root task is done the ways that already exist: the fixed sudo helpers, a code update or plugin payload, or a screen and keyboard. |
| **The browser's socket** | `POST /api/satellites/{id}/support/open` answers a **single-use ticket** (30 seconds, bound to the admin session and the satellite; the core keeps only its sha256). The page offers it as a WebSocket subprotocol, never in the URL, together with its own admin Bearer (`bearer.<token>`: a browser socket can't send an Authorization header). The dashboard's socket checks `Origin` (present, and a dashboard's: the `collab.origin_ok` rule), then relays to the core over loopback with the ticket and `Authorization: Bearer`; the core burns the ticket whether or not it was good and refuses it unless the Bearer's hash is the opener's, so a ticket picked up on the network is not enough on its own. The terminal is xterm.js with only its fit add-on: no links add-on, no clipboard (OSC 52) add-on, `windowOptions` all off, and a link handler that does nothing, so a link the satellite's output draws never opens. Output is drawn by xterm and never becomes HTML. |
| **Limits** (both ends; the satellite keeps its own copy) | **30 minutes**, with warnings at 5 and 1 minutes left shown in the terminal's frame (never typed into the shell); the satellite refuses a session asking for more than 60. **One per satellite** (`409`; a unique index holds it too). **10 minutes without input** (output alone, `top` or `tail -f`, doesn't count, and neither do the terminal's own automatic answers to a program's queries: only key presses and pastes, which the browser marks and the server signs into each input frame, so both ends count the same), warning at 9. Output at most **16 KB a frame and 64 KB/s** (over that the satellite stops reading the PTY, so the shell slows rather than floods); input at most 4 KB a frame. |
| **How it ends** | The admin's End; **any paired household device** (End on the banner: ending only removes power, so the device tier is enough); **the room's voice** ("end support session", a fixed handler that needs no network; the room answers "Support session ended."); the switch turned off; the satellite unpaired; `exit` in the shell; the transcript reaching its cap ("log full"); the time and idle limits; a closed tab, a reload or a dashboard restart (no reattach); **any satellite disconnect or restart** (it never resumes); a core restart (rows left open are marked "server restarted" at start); and within **5 seconds of the admin session ending** (a password change, a revoke, `--reset-admin`, the idle hour, the 90-day cap, its phone grant ending): the core re-checks the opener's session every 5 seconds and before each input. Shell input counts as an admin action for the idle hour. At the end the satellite hangs up the shell's process group and **restarts its own service**, so nothing started with `nohup` or `setsid` lives on (the unit's cgroup kill takes every child); if the restart can't be asked for, the client exits non-zero and systemd restarts the unit. The core records the close before it tells the satellite, so a stalled socket can't keep a session looking open; removing a satellite ends its session too. **The shell's own user can't hold the end off**: input reaches the PTY from a worker thread through a bounded queue (a program that stops reading fills it and the session ends, "the shell stopped reading its input"), so the client's event loop never blocks on it; while a session is open the event loop feeds a **systemd watchdog** (30 s, armed with `WATCHDOG_USEC` at open), so a client frozen or stopped from inside the shell (`kill -STOP`) is killed with every process in its unit and started again; and at open the client makes itself non-dumpable, so the shell (the same account) can't attach a debugger to it. |
| **Who can see it** | **In the room:** one spoken line when it opens ("A support session has started in this room.") and when it ends ("The support session has ended."), and the light: **magenta (#FF00C8) breathing slowly** (4 s), clearly not violet's "awaiting approval"; on the XVF3800 ring a magenta dot over the state's colour while the room listens, thinks or speaks. A drop-in call's solid red would win, so a call and a shell at once are refused at both ends: the satellite refuses an open during a call, and the core starts no call while either side has a session. The opening line is said (retried for up to three tries) before the server reads the first byte of input from the browser. **On every dashboard page, for every viewer** (household too: it is their room): "Support session open on Kitchen, 23 min left", with End. **Afterwards:** the audit list and the transcript. There is no consent step in the room before it opens (the broken device is often in an empty room); the light, the line, the banner and the voice end are the room's say. |
| **The transcript** | Written by the core as asciicast v2 under `~/.domovoi/support-sessions/<id>.cast` (mode 0600): input as the server received it from the browser, output as the satellite sent it. **Redaction is best effort**, at write time, a whole line at a time per direction (so a secret typed one key per frame, or split over two output frames, is still one line), matched with the line's escape codes taken out too (coloured `grep` output): input typed while the shell asks for a hidden line (ECHO off with the line discipline canonical, the way `sudo`, `passwd` and `read -s` ask) is logged as `[hidden input: N bytes]` for each frame, and only for the first line: echo off past it is not a password prompt, so later input is logged as typed; the household token and the setup code are blanked; so are `psk=`, `password` / `token` / `secret` / `key` assignments, private-key blocks, and any 32+ character token after `pairing_token`. **No string can stop the log**: a private key leaves `[private key removed]`; a line inside one that isn't base64 or a header, or 16 KB without an END line, ends the key with a marker and logging resumes; every character redaction holds back still counts against the cap. Nothing runs unlogged: input is written before it is passed on, output before it reaches the browser (a line not yet ended waits in memory, at most 4 KB per direction, and is written at the end), and at **8 MB** the session ends. The redaction rules are linear in the text: a hostile line can't make them run for seconds. Kept **30 days** and **200 MB** in all (oldest first, swept hourly); an admin can delete one or all. Because redaction is best effort, the transcript is an admin-only read (security tier, Bearer only). The viewer shows it as plain text with escape codes taken out (never HTML); the download is `text/plain`, an attachment, with `nosniff` and the `sandbox` CSP. The core log gets one line per open and close (who, which satellite, why), never the content. |
| **The audit list** | `support_sessions` (V077): id, satellite and room, the opener's session label and the first 12 hex digits of its token hash, opened, closed, end reason, bytes in and out, whether the log filled. Settings → System → **Support sessions**, linked from the satellite's Settings tab. |
| **A satellite talking back** | Declaring `support_shell` only lets the server *offer* a session; a satellite can never start one. Its `support_*` frames are accepted only when signed by its pinned support key (above), only for the session open on that same connection, capped in size and rate, stored as data and never parsed or run. Frames for no open session are dropped and counted; a run of 20 closes its socket. A satellite can lie about its output, but it runs the commands anyway, so that gains it nothing. No new server route a satellite can call; the one new credential on the satellite is its support key, which only signs its own frames about a session. |
| **What to know** | The shell runs as the account that owns the microphone, so an admin could record the room; the magenta light is the warning, as solid red is for a drop-in call. Someone in the house can't open one without the admin password, but can see it and end it. |
| **Not closed yet** | (1) **The card-side switch is not yet checked on hardware.** The two ways from the account to root found in review (the provisioning unit running the account-writable `~/domovoi` code as root at every boot; sudoers allowing `/opt/xvf3800/xvf_host` with any arguments) are closed by root's own copy of the code and the `domovoi-xvf` wrapper ("The satellite service account" below), and a card prepared before 1.5.0 switches at its first reboot after the update. Until a real card has passed the check after the switch, read it as: no known way from the account to root, enforced by the qualification check; a card that still has either path does not declare `support_shell`. (2) **The sandbox is not yet checked on hardware** either: it needs unprivileged user namespaces, which Raspberry Pi OS allows, and a device where the helper's probe fails doesn't offer sessions. What the shell can still change outside the sandbox is not files: hardware it can reach as the account (the light, the audio devices, GPIO) until the service restarts at the end, and the network (it can reach other hosts like any program on the device). (3) **A satellite paired before support keys were pinned at approval** gets its key pinned on first sight, when the switch is first turned on (the dashboard asks first and says so): a host in the middle of the LAN at that very moment could put its own key in the hello and have it pinned. It still never reaches the shell (the satellite refuses every frame naming a key other than its own), but it could then show the admin a made-up session. Re-pairing the satellite removes the risk: its key is then pinned at the approval, inside the exchange. A satellite paired or re-paired on 1.5.0 by the proving exchange has no such moment. (4) The spoken lines and the light are best effort: the room's volume is a household setting, and a line said over a playing answer may be missed. |

## Command recordings for tuning (opt-in per room)

To decide how early Domovoi may stop listening after someone finishes a
command, the end-of-turn options in the 2026-09-28 early-endpointing design
have to be measured against real household speech. Owner decision the same
day: collect it **opt-in per room**, admin only, 14 days. Everything below
is `domovoi/command_captures.py`, `web/backend/api/captures.py` and V016.

| | |
|---|---|
| **Off by default** | For every room, including rooms added later. A room records only while it has a row in `command_capture_rooms`, and only an admin can add one (the room's drawer in the dashboard's Settings → Rooms → *command recordings*, which asks for confirmation). The core also records nothing while no admin credential exists, so `--reset-admin` pauses every room until the server is claimed again. There is no configuration switch that turns it on. |
| **What is kept** | For each **wake-word or follow-up command** that reached the router: the full capture exactly as the satellite streamed it, up to where the core ended it early when it did (`<id>.wav`, 16 kHz mono), and a sidecar (`<id>.json`) with the room, time, trigger, length, why the capture ended (`server_endpoint` for an early commit, `no_speech_after_greeting` for an older satellite's capture that waited out the greeting's reply wait) and its frame counts, the room's listen settings, the final transcript, the handler and path it routed to, the stage timings, and later an admin's label. No person, session or voice embedding. |
| **What is never kept** | Wake-word **training clips** (their own pipeline, never routed). **Chat-mode** turns (open conversation, not commands; the design never ends those early). **Barge-ins** (the capture opens while the satellite is still talking, so it carries the reply's own audio). **Push-to-talk** (a button ends it, not silence). Any command captured **during a drop-in call**, judged over the whole capture: a call live when it opened, one that started while it was open, or one hung up before it closed (the speaker was playing the other room, whose people never opted in). A blank capture, a self-echo, a turn that was only the wake greeting coming back through the mic, or a turn whose speech-to-text is down. |
| **Where** | `COMMAND_CAPTURES_DIR`, default `~/.domovoi/captures/<room>/` on the Domovoi server; files `0600` in `0700` directories on Linux. **No web file route serves it**: the only reader is the admin API below. The core refuses to write at all (and the dashboard refuses to turn a room on) when the directory is inside, or around, a media library, the sounds / wake-model / wake-clip channels, the plugin directory, the repo, the home or config directory itself, and when the setting is not an absolute path (the core writes and the dashboard deletes, each from its own working directory). The Files surface refuses any path into `~/.domovoi` except its media subdirectories, even through a library rooted above it, and any path into `COMMAND_CAPTURES_DIR` wherever it points (a removable drive or a plugin's library root included); a folder listing, a folder zip and an import copy leave both out of what they walk. |
| **How long** | 14 days (`COMMAND_CAPTURE_RETENTION_DAYS` may shorten it, never lengthen it), swept hourly by the core's `command_capture_pruner` and, at most as often, on the write path too (so a core running without workers still forgets); recordings past it are hidden from the list and refused by the audio route immediately. Disk cap `COMMAND_CAPTURE_MAX_MB` (500 MB) for all rooms together, oldest first, enforced on every write. |
| **Who can read it** | An admin: `GET /api/captures` (list, with transcripts) and `GET /api/captures/clips/{room}/{id}/audio`, with the admin Bearer only (not the dashboard cookie alone), **501 before setup**. Not the household token and not `?device_token=` — the rest of the household's speech is readable by any paired device; this is not. Settings → Privacy → Voice history plays, labels ("cut off too early" / "fine" / "waited too long") and deletes them. |
| **Who can see that it is on** | Everyone. The open satellites list carries `capture_commands` / `capture_since` (true exactly when the core would keep that room's commands: opted in and an admin credential exists, so a room `--reset-admin` paused reads as off), and the dashboard marks the room *recording commands for tuning* on its satellite card, in its drawer and on Home's room row. |
| **How it goes away** | Turning a room off deletes its row and then every recording it kept, in the same request (the core re-checks the opt-in after each write, and the pruner sweeps any room with files but no row, so a write that raced the opt-out does not survive it). Retiring a room does the same. An admin can delete one at a time. Deletion only ever touches capture-shaped names. Moving `COMMAND_CAPTURES_DIR` leaves the old directory to the operator. |
| **What it sends anywhere** | Nothing. The files stay on the Domovoi server; the log line for a kept recording carries the room, the id, the length and the end reason, never the words. |

## Microphone DSP presets (XVF3800, admin only)

1.4.1: an admin can switch an XVF3800 satellite's on-chip AGC and noise
suppression between a few fixed presets from the room's Settings tab, to
compare them in a noisy room without SSH (`domovoi/mic_dsp.py`,
`satellite/mic_dsp.py`).

| | |
|---|---|
| **Who** | An admin: the change and the marker need the admin Bearer at both hops; reading the state takes the admin read tier. Not the household token. |
| **Which satellites** | Only one whose hello sent `"mic_dsp": true` (an XVF3800 with `xvf_host` installed). The ability is never assumed, so an older satellite, a 2-Mic HAT, a spare computer or a phone never gets the frame or the control (409). |
| **What crosses the socket** | A preset NAME. The core refuses a name not in its list (422); the satellite refuses one not in its own fixed table and writes nothing. No parameter name, value or command ever comes from the server: every value written is a literal in the satellite's table, or a value it read from the chip itself at start (`factory`). It runs the same `xvf_host` the LED ring uses, through the same `sudo -n` entry: the root-owned wrapper `domovoi-xvf`, which accepts these five parameters only with plain non-negative numbers (and the LED verbs), never `SAVE_CONFIGURATION` or an option, so "runtime only" holds below the Python table too (a card from before 1.5.0 not yet switched still names the tool itself). |
| **What it can't do** | Save to the chip's flash (`SAVE_CONFIGURATION` is never sent): unplugging the array restores its own settings. The worst a stolen admin session can do is pick one of four presets. |
| **Test markers** | Plain text, control characters escaped, at most 120 characters, written to the satellite's log and the server's log with a timestamp. |
| **What is kept** | On the satellite, `~/.domovoi/mic_dsp.json`: the chosen preset and the chip's start-up values. On the server, the last reported state, in memory only. |

## Timers and reminders (house-wide)

Owner decision 2026-09-30: when a timer or a reminder goes off, **every**
online satellite announces it ("From the garage: your 10 minute timer is
done."), and the phone app and every open dashboard say so too — because a
timer set in the garage was missed by someone who wasn't in the garage.
Everything below is `domovoi/timer_delivery.py` (the core),
`web/backend/timer_fires.py` and `web/backend/api/satellites.py` (the web)
and migration V018.

| | |
|---|---|
| **Timer history (V018)** | One `timer_fires` row per timer or reminder that went off (moved out of `timers` in the same transaction), and one `timer_fire_deliveries` row per room it was announced in: outcome (`spoken`, `interrupted`, `offline`, `busy_timeout`, …), a reason code (never speech), and the exact line spoken there. Kept 7 days (`timer_fire_retention_days`), then deleted with its deliveries. |
| **Who reads a reminder's words** | A caller with a household credential — the device token, an admin Bearer, the dashboard cookie, or the pre-setup grace (a paired shared screen holds the device token) — on every open timer read: `GET /api/timers` (and its `fires`), `GET /api/satellites/{room}/timers` and `GET /api/timers/fires`. The `/ws/state` push (`timers`, `timer_fires`) is device tier already and carries them too. **Rule M1:** anyone else gets every reminder, whatever room it was set in, with `message` and `label` null and `masked: true`. Until 2026-09-30 only reminders set with no room were masked, and an unauthenticated GET answered a room's reminder text. **Satellite sockets receive the words too:** an announcement is the line itself, as text (`response_start.text`) and as audio, sent to every room that announces it. |
| **Which satellites hear another room's words** | Only one whose hello matched its room's pairing token (or claimed an unpaired room with one). A socket the core accepted with **no** token — `SATELLITE_PAIRING_STRICT` turned off (strict is the default) and a room name nobody paired — announces only the timers and reminders set in its own room; the core logs `room <x> has no pairing token; it announces only its own timers and reminders` once. Nor does such a room speak to the house: a timer or reminder set there is announced there only, and no room joins it later (while that room is connected when it goes off; one set there that goes off while it is offline, or is picked up after a core restart before it reconnects, follows the ordinary rule). The same holds when the pairing check itself could not run (a database error, strict off). **With strict pairing off, a LAN device that presents any token under a new room name is paired on trust and then hears every room's timers and reminders, words included, from then on, and up to 2 minutes of what already went off** (10 minutes after a core restart) — and that room shows in `heard_in` and on the dashboard's satellite list. Keep `SATELLITE_PAIRING_STRICT=true`, the default (every first pairing then waits for an admin's approval). |
| **Who reads the fire history** (rule F1) | The whole of it — 7 days of when every timer and reminder went off, each room's outcome, reason code and finish time, and which room said "stop the timer" and when — only the same household credentials that read a reminder's words: the device token (the Android app, a paired shared screen), an admin Bearer, the dashboard cookie, or the pre-setup grace. That is exactly the tier the `/ws/state` handshake admits, so the `timer_fires` push (the last hour, whole) goes to nobody the HTTP read would cut down. `GET /api/timers/fires` classifies every caller (the answer tells a good token from a bad one, so a wrong token pays the device-token backoff) and says which view it gave in `window_sec`. Until 2026-09-30's follow-up (rule F1) the whole 7 days were an open read. |
| **What the open read still shows** | To a caller with no household credential — or a stale token, or a source throttled for guessing — `GET /api/timers/fires`, the `fires` in `GET /api/timers` and the per-room history the satellite drawer lists answer **only the last 10 minutes** (`window_sec: 600`), each fire cut to what Home's "done · garage" line and the alert card draw on an unpaired kitchen tablet: which timer or reminder (ids, kind, the room it was set in, when it was set, due and went off — all of which its running row showed openly), the rooms that heard it (`heard_in`) and the `summary` line ("heard in garage, kitchen · still announcing", "not heard in any room (garage offline)" — the open satellite list already says which rooms are offline), a reminder read as "reminder" (M1), and a plain timer's label ("pasta"), which its running row served openly until the moment it went off. **Held back from it:** each room's own row (`deliveries: []` — its outcome, where `interrupted` means someone started talking there and `busy_timeout` that a room was in a call; its live reason code, `in_call`, `recording`, `capturing`, `responding`; its finish time), who stopped it and when (`acked_by`, `acked_at`, and the summary's " · stopped in kitchen" — a log of which room somebody spoke in), `settled_at`, and anything older than 10 minutes. Home, the alert cards (a catch-up alerts only fires under 10 minutes old anyway) and the countdowns keep working on an unpaired tablet. |
| **What is never served** | No web route or push serializes the lines the core spoke (`base_text`, `spoken_text`). They are spoken, and logged at INFO, on each satellite that announces them (the Pi rows above), and they ride in the `core.timer_fired` event payload (`message`, `text`) to in-process plugin subscribers — admin-installed code that already has database access, so no wider than before. The core's two existing "timer fired" log lines are unchanged (the reminder one already carried `message=`); its new per-room delivery log line carries no message or label. |
| **On a shared screen** | A paired shared screen (the kitchen tablet an admin marked) receives the words and hides them on screen — on Home, in the dashboard's timer alert cards, in the satellite drawer's Timers tab and its "recently fired here" list, and in the phone app's notifications. Presentational, like the rest of the shared view (see the Shared screens row above). |
| **On a room phone's screen** (1.4.0) | The room display (`domovoi/room_display.py`) shows only that room's timers and alarms, with their labels, and one going off there: **never a reminder**, since anyone in the room can read the screen. It is sent only over the room's own socket, to a device that asked for it in its hello and proved its room with the pairing token; no HTTP route serves it. Its stop button acknowledges the fire the way "stop the timer" said in that room does. The song covers it shows come from the open `GET /v1/music/cover/{track_id}`, which serves a library song's cover and nothing else, as the dashboard's open cover route does. |
| **On the phone** | The Android app posts a notification that is `VISIBILITY_PRIVATE` with a public version saying only the kind and the room ("Reminder · garage"). Android shows that public version on the lock screen **only when the phone is set to hide sensitive notification content**; its default shows the whole notification there, a reminder's words included, and an app cannot force otherwise. A shared screen never carries the words, locked or not. The local alarm mirror keeps a reminder's words in the app's private storage, excluded from cloud backup and from device-to-device transfer (`dataExtractionRules`; `allowBackup=false` alone stops only the first from Android 12), and its alarms carry ids only. |
| **"Only reminders for this device"** (per satellite, default off) | A row in `timer_own_only_rooms` turns it on: that satellite then announces only the timers and reminders set on it; the room a timer was set in always announces its own. Read open (`GET /api/satellites/{room}/timer-announcements`, and `timers_own_only` on every roster row) — anyone in the house may see how a room behaves, like `capture_commands`. Written on the **device tier** (`PUT` with the household token or an admin Bearer, plus the `X-Requested-With` header every write needs; the dashboard cookie alone is `403`), like volume and the room label, because it only changes what a room *says* — on, the room says less; off, the default, it announces every room's timers. It is neither a privacy control (command recording, which records audio, is the admin security tier) nor device configuration (the satellite config push rewrites the Pi and is admin), and the Android app, which holds only the household token, carries the same switch. |
| **The dashboard's alert** | A card per fire in the corner of every open dashboard page, until dismissed (dismissals are per browser, kept in its own storage) or 30 minutes on. No browser notification and no sound: a plain-http LAN page is not a secure context, and Web Push would need a third-party push service. |
| **What it sends anywhere** | Nothing new. No Web Push, no FCM: the phone learns of a fire over its existing socket to the Domovoi server while the app is open, from a background check it makes to that same server about every 15 minutes while it is not (two reads with the household token, from an alarm, not a service), or from its own alarm. **The background check goes only over Wi-Fi or Ethernet**: it sends the household token, usually as plain http to the server's private address, and off Wi-Fi it asks nothing (the timers already on the phone still ring). **On any network, the token goes out only after the server at the saved address has proved its identity** — a token-less `GET /api/health?challenge=` whose signed answer must match the key this phone pinned (see "Trusting a server before talking to it"): on a foreign Wi-Fi that reuses the home subnet, or a hotspot redirecting the port, whatever answers there gets that probe and, failing it, nothing — not from the background check, not from the open app's socket and reachability loop, not from a ringing alarm's confirm (which has no Wi-Fi gate and so used to send the token over mobile data too). Before 2026-10-08 the token went to whatever held the address, and the phone did not remember which network it was paired on. |

## Routines (house-wide, admin-made)

A routine (1.6.0, `domovoi/routines/`, migration V097) does several things
the house already does, in order, when someone says its words, presses
**run now**, or its time comes.

| | |
|---|---|
| **Who makes and changes them** | An admin: creating, changing and deleting take `require_admin_mutation` (an admin Bearer; the dashboard cookie alone is `403`), with the pre-setup grace like the other daily-surface admin writes. A routine can act in every room on a schedule, so it is the house's setting, not one person's. |
| **Who runs them** | The household: **run now** is device tier (the household token or an admin Bearer), and saying a routine's words works in any room, as any command does. A guest (no household credential) can't read or run one: a guest's typed chat turn naming a routine is answered "Only the household can run routines" and nothing runs (`Context.guest`, from `admin_auth.request_is_guest` on the chat's hop). A step does no more than the same words said in that room would; a routine grants nothing. |
| **What the steps can do** | Only the fixed list the house offers (stop the music, set the volume, say something, read today's calendar and weather, play something, stop phones listening along, set a timer or a reminder) plus the steps an installed plugin registers. A core step runs as its spoken equivalent through the router's fast path, checked first to land on the handler it expects; no step ever asks a language model, and a step can't start another routine. Conditions are a fixed set of facts (the time, the day, whether music plays in a room, whether anyone has talked to Domovoi lately); there are no expressions and no code. |
| **"Someone home"** | Domovoi can't tell who is home, and a routine doesn't pretend to: its nearest condition is "someone has (or nobody has) talked to Domovoi in the last N hours", read from the conversation log (a yes or no only; nothing about who or what). |
| **What is stored** | Each routine's name, phrases, room, schedules, conditions and steps (the words of a "say something" step and a reminder's message included). The run log keeps the newest 20 runs per routine: when, how it was started (voice, chat, button, schedule), the room it was said in, and each step's outcome in plain words. No transcript and no person is kept in the log; each step's own command lands in `intents_log` and `conversation_log` as that command would (marked `utterance_trigger = 'routine'`). Deleting a routine deletes its log. |
| **Who reads them** | The household tier (`require_device_read`): the household token, an admin Bearer or the dashboard cookie. Don't put anything private in a routine you wouldn't want every paired device to read. |
| **What leaves the house** | Nothing new. A "today's calendar and weather" step reads the weather only when the internet answer allows it, through the same lookup as asking for the weather; a plugin's step does whatever that plugin does. |
| **Schedules** | The Domovoi server's clock. Each scheduled time is claimed once in the database before it runs, so a restart, a suspend or a second core never runs it twice; a time more than five minutes old when the house sees it is logged as missed and never run late. |

## Announcements that wait for a call

A line for a room on a call is kept in memory and said afterwards. A small
row (migration V127) records that it is waiting: the room, the route it was
sent by (dashboard, a room, a chat thread or a routine) and a random ref.
**The words are never written**, so a restart drops the line and the sender
is told. Rows are removed after a day. `GET /v1/admin/announce/held` (device
tier) answers only for refs the caller already holds, with the room and why
it was not said.

## The web menu layout (house-wide, admin)

Settings → System → App layout → **Menu** lets an admin rename the
sidebar's groups, add and delete groups, and move or reorder pages for every
browser on this Domovoi (`web/backend/api/nav_layout.py`, migration V045
`household_settings`).

| | |
|---|---|
| **Who changes it** | An admin: `PUT` / `DELETE /api/nav-layout` take `require_admin_mutation` (an admin Bearer plus the `X-Requested-With` header every write needs; the dashboard cookie alone is `403`, the household token `401`). Like the other daily-surface admin writes it keeps the pre-setup grace: on a box nobody has claimed yet, anyone on the LAN can change it, as they can everything else then. |
| **Who reads it** | Anyone who can open the dashboard: `GET /api/nav-layout` is open, like the plugin manifest the shell reads beside it before anyone signs in, and the `nav_layout.changed` push carries the same value to sockets that hold a household credential. It holds group names and page addresses only: no person, device or usage. Don't put anything private in a group's name. |
| **What a layout can't do** | Show a page the screen would hide: the shared-screen rule (People, Chat, Files, News off a marked device) and the AI switch are applied in the browser after the layout, so a page the household hid never appears, whichever group it is in. Move Home (the brand row is fixed). Grant access to anything: a page's own tier is unchanged, the layout only says where its link sits. |
| **What it stores** | One JSON object, validated by the server before it is kept: at most 8 KB, 12 groups, 40 pages per group, 60 top-level pages; group ids `^[a-z][a-z0-9-]{0,31}$`, unique; names plain text, 1 to 24 characters, no `<`, `>` or control characters (and drawn escaped anyway); routes in the manifest's route charset. The table itself refuses anything but a JSON object of at most 32 KB. A stored layout that no longer validates is read as the default. |
| **The phone app** | Keeps its own layout on the phone and never reads this. |

## Lyrics (household tier only)

Owner decision 2026-10-03: the players show the words of what is playing —
line by line when they are timed — and "play the song that goes …" finds a
song by them. Song lyrics are copyrighted text; the household keeps its own
copy for its own songs, and nobody else reads it. Everything below is
migration V021 (`track_lyrics`, the `track_lyrics_shown` view,
`track_lyric_lines`), the core's lyrics workers and
`web/backend/api/lyrics.py`.

| | |
|---|---|
| **Where they come from** | A `.lrc` next to the song (same base name, any case), then the lyrics inside the song file (its tags), then — only when switched on — LRCLIB (below). Reading the first two sends nothing anywhere. |
| **Who reads them** | The household tier only — the device token (`X-Device-Token` or `?device_token=`), an admin Bearer, the dashboard cookie, or the pre-setup grace: `GET /api/music/library/{id}/lyrics`, `GET /api/music/now-playing/{room}/lyrics` and the counts of `GET /api/music/lyrics/status`. A request with no credential, or a stale token, is `401` and reads nothing. Every answer is `Cache-Control: no-store`, and a refused viewer's dashboard shows no lyrics surface at all. |
| **Where they never appear** | On an open page: the open library, now-playing and cover reads carry no lyrics, and the kiosk display (`display.html`) never loads the lyrics view. On Home, in a toast, in a browser tab's title. On the realtime socket: its `lyrics.changed` push is a digest of counts and states, never a title or a line. In the core snapshot: its `lyrics` / `lyrics_index` keys are the workers' status only. In a log: the workers log ids, counts and timings, the routes log nothing about a song's words, and no error message or error body carries a line. The household's own spoken words in a voice turn ("play the song that goes …") are a transcript like any other turn's (see *Data at rest*); the lyric data Domovoi matches them against is not logged. |
| **What LRCLIB receives** | Only while "Synced lyrics from LRCLIB" is on (its default follows the internet answer: on for **Yes** and **Sometimes**, off for **No** and while unanswered; a hand-set value wins) and the server is online: for songs that have no timed lyrics of their own, each song's title, artist credit and primary performer, album and length in seconds, to lrclib.net, about one request a second. Also, when someone asks for a song by words the library's lyrics don't have: the title and artist of up to three songs the house's own Ollama guessed from those words, to check them against LRCLIB's lyrics (`domovoi/handlers/shared/lyric_guess.py`). The words themselves are not sent, and a guess that repeats six or more of them in a row is not sent either; a title can still be a line of the song. No guess is made with the AI switch off, and neither the words nor the guesses are logged. Nothing else — no file, no path, no account, no listening history. See the table below. |
| **What is written to your music folders** | With "Save lyrics as .lrc files" on (only while LRCLIB is), LRCLIB's TIMED lyrics are saved as a `.lrc` next to a song that has none, marked `[re:Domovoi]`. Domovoi never changes or deletes a `.lrc` it did not write — nor one it wrote that you have since edited or deleted — and never writes outside `MUSIC_DIR`. Plain-only lyrics stay in the database. |

## Music files Domovoi changes: cover art, and the duplicates trash

Domovoi keeps what it learns about your music (names, genres, years,
song recognition's answers) in its database and never writes it into the
files. Since 1.3.0 (V058) there are two exceptions, both admin-only and
both reversible, and since 1.5.0 a one-off repair (names put back into
files the cover check lists):

| | |
|---|---|
| **Cover art written into a file** | Only with "Cover art from the Cover Art Archive" on (its default follows the internet answer: on for **Yes** and **Sometimes**, off for **No** and while unanswered; a hand-set value wins), and only for a song whose identity is confirmed: song recognition's match that passed its name and length checks, a "Needs review" choice an admin applied, or the MusicBrainz id the file itself carries. The album's front cover from coverartarchive.org becomes the file's front cover, in MP3 (ID3v2.3/2.4 `APIC`) and FLAC (`PICTURE`) files only; under "Replace existing art" (the default) it replaces the front-cover pictures the file has, under "Only add missing art" only a file with no picture and no cover image in its folder gets one. Nothing else in the file changes: the other tags and pictures are kept byte for byte and the audio is copied unchanged (`domovoi/cover_art_writer.py`). A file is written only when every byte of its tag reads one way only: four-character frame ids (an old tagger's `TCP` padded with a NUL or `COM ` inside a v2.3 tag is not one), every frame inside the tag, nothing but zero bytes after the last one, a tag size with no high bit, and for ID3v2.4 one reading of the frame sizes (syncsafe; plain integers only when a size byte proves syncsafe wrong; a tag both readings walk differently is skipped). Anything else is skipped and the file left byte for byte as it was. Before 1.5.0 the writer kept only the frames in front of such an id and the rest of the tag was lost (R7-MEDIA2-3); [Troubleshooting](TROUBLESHOOTING.md#song-names-missing-from-files-domovoi-added-a-cover-to) has the read-only check for files written before then. Folder images (cover.jpg and the like) are never touched. M4A, Ogg, Opus, WMA and other files are not written: the cover is kept in Domovoi's cover folder and shown from there. |
| **How a write is made safe** | A new copy is written beside the file (same folder), read back (it must parse, keep the length and hold the new cover, its audio must hash the same as the original's, and its tag must hold every frame of the original but the replaced covers, ids, flags and bytes alike), the original is checked not to have changed since it was read, and only then does the copy replace it in one rename. The file is read once more in place, and should its frames differ, the original tag is put back. Any failure leaves the file exactly as it was and records why. A write that raises an error nobody planned for is recorded as not written and tried again after 7 days, so one file never holds up the rest. A folder or file Domovoi may not write is skipped with a note. A file whose cover is already the same picture is not rewritten. |
| **Undo** | Before the FIRST write to a file, the pictures it is about to lose (their bytes, type and description) are saved in `~/.domovoi/cover_art/originals/` on the server, never in the music folder, and that first copy is kept across later writes. Since 1.5.0 the file's whole original tag is kept beside it (`<snapshot>.tag`). Music → Tools → Cover art → **Undo** puts that whole original tag back when the file's tag is still exactly what Domovoi wrote; otherwise (someone edited the tag since, or the write was before 1.5.0) it takes Domovoi's picture out and puts the saved ones back (a file that had none just loses the added picture). Either way it goes the same safe way, and Domovoi leaves that song alone afterwards. A pre-1.5.0 snapshot holds only the pictures, so it can't bring back other frames. |
| **Names put back (a one-off repair, 1.5.0)** | Only from the list of Music → Tools → Cover art → **Check files**, only into the MP3 files an admin ticks there, behind one confirmation that lists every name per file: the library's title, artist and album that the file's tag lacks, as new `TIT2` / `TPE1` / `TALB` frames appended after the tag's other frames. A frame already there (even empty) is never replaced, nothing else is written (no year, genre or ids), and it goes the same safe way as a cover (strict tag walk or skip, verified copy, one rename, read back in place, previous tag put back on any difference). The tag as it was is kept in `~/.domovoi/cover_art/originals/` (`<track>-<hash>.names.tag`); **Undo** per file or per run puts it back when nobody changed the tag since, else takes out only the added frames. Some of these names may never have been in the file's tag (the library also names songs from the file name and from song recognition); the confirmation says so. There is no setting that writes names into files in general (`domovoi/cover_art_names.py`). |
| **What the archive receives** | The album's MusicBrainz release (or release group) id in the request path, and the client's User-Agent; for a song whose album isn't known yet, its recording id first goes to musicbrainz.org. Through the outbound gate (`domovoi.net_safety` on an `egress` client: every redirect hop checked, at most 2 MiB read; only a JPEG or PNG that decodes whole through `domovoi.image_safety`, 100 to 4000 pixels a side, is kept). |
| **The duplicates trash** | Music → Tools → Duplicates → **Move N other copies to trash** moves files into `.domovoi-trash/` inside your music folder (a rename on the same drive), never deletes them; the kept copy takes over their playlist places, favourite and listening history, and their library rows go. Tools → Trash → **Restore** moves a file back (refused when something now has its name). The indexer, the playlist import and the rooms' music players never look inside the trash; empty it with a file manager. |
| **Playlists from files** | `.m3u`/`.m3u8` files in the music folder and the songs' own `PLAYLIST` tags are read (never written) and kept as read-only Domovoi playlists; a household playlist of the same name is never touched (the imported one is called "<name> (from files)"). |

## Asking Domovoi for help: screenshots, records and the problem report

Chat and voice answer questions about Domovoi from its own help (the
manual, the FAQ, the troubleshooting guide, installed plugins' help files)
and from the system's own state (`domovoi/help_desk`, `/api/help`).

* **Screenshots stay at home.** A screenshot pasted or attached in a
  home-server chat is an ordinary chat picture: stored under
  `~/.domovoi/chat_uploads` like every other, read by the vision model on
  this server, shown to the household like the rest of the chat, deleted
  with the chat. Nothing about it leaves the network. With AI features off
  no screenshot is read at all. A chat on the phone can't read a
  screenshot for the help desk; it offers a home-server chat instead and
  sends nothing by itself. (A phone chat can answer about one photo you
  take or pick, on a phone fast enough for it: the photo is read on the
  phone, held in memory only and never saved; the words read from it are
  kept beside the answer and deleted with the chat. Letter photos are in
  [Documents in chat](#documents-in-chat).)
* **The records help reads are summaries, and redacted.** Troubleshooting
  picks named fields from the rooms' health samples and outage reports,
  the update record, plugins' status and the container guard's household
  view; the network-name, gateway, host-name and boot-id fields are never
  read. A free-text value (an exit reason, an error line, a plugin's load
  error) can still hold anything, so every one goes through two passes
  (`domovoi/help_desk/redact.py`): first the values this install actually
  holds, by **exact match** (`domovoi/help_desk/known.py`, read per
  request: the household token, the setup code, the admin password's and
  sessions' and pairings' hashes, the Wi-Fi network names, host names and
  gateways the satellites reported, this server's host name, the hosts and
  domains of its configured URLs, people's names); then patterns as a
  backstop (addresses, MACs, `host:port`, domain names, URLs, e-mail
  addresses, quoted text, long tokens, word-phrase and six-digit codes,
  secret or network `key=value` pairs, home folders). What neither can
  promise is a value Domovoi never saw, written in a way no pattern
  matches. Reading the checks is household tier (`GET /api/help/checks`),
  and what Home shows only to an admin (the update's details, the internet
  question, approvals waiting) is shown only to one, on that page — **never
  in a chat, even a proven admin's**: a help answer in any chat, private
  ones included, uses the household view whoever asks (a private chat is
  readable by every admin and by its device, which may not be an admin's),
  and says where an admin reads the rest. What a chat does show a proven
  admin (below) is the **steps** of an admin's job — add a room, update,
  install a plugin, the admin password, deleting files — which are the
  public manual's own words; a member asking the same gets who can do it
  and where. The
  passages and records reach a model only on this box, in a block marked
  as data with a marker no passage can know; a plugin's help file is quoted
  as third-party text with its web addresses removed, and a reply keeps
  only links to Domovoi's own pages.
* **"Report a problem" sends nothing.** `POST /api/help/report` builds a
  Markdown summary (version, host kind, the AI and internet answers,
  plugins, how many rooms in which state, the checks' findings, what the
  person wrote) and returns it. Room names become `room 1`, `room 2`…
  unless the person ticks "include room names". The same two passes take
  out the values the install knows and what the patterns recognise, what
  the person typed included, and the whole text once more at the end. Its
  first line tells the person to read it all before they post it, because
  a value Domovoi never saw can still be in a free-text line. The server
  keeps no copy; the person reads it, then copies or saves it and posts it
  themselves.
* **Voice help sends nothing.** Voice "how do I…" speaks the best page's
  first sentences and says the full answer is in the manual. Since 1.5.0
  it no longer offers to send the steps to a phone, so it writes no chat
  and no delivery row. Rows an older version wrote stay where they were
  (the person, the chat and its title) until the chat is deleted.
* **Results sent to a phone go to one of the asker's own phones.** The one
  voice feature that still sends (a photo search's "Do you want them on
  your phone?", [PHOTOS_AND_VIDEOS.md](PHOTOS_AND_VIDEOS.md)) sends only to
  the most recently seen of the phones marked "This phone belongs to
  <person>" for the speaker voice ID recognised (1.5.0), never to every phone, at most 3 sends an hour to a person
  (their phones share it) and 3 from one asking session, and the same
  search to the same person once an hour. That mark
  (`devices.owner_person_id`, V035) is self-asserted like the rest of the
  device row. The results are a home-server chat private to that phone
  (by its device key; shared when the phone has no key yet, an app from
  before 1.5.0), see [Private chats](#private-chats); the delivery row holds
  the person, the chat, its title and that phone, and only that phone's
  catch-up read lists it.
* **A "proven admin" changes words, never what is allowed.** A turn's
  `Context.proven_admin` (N1, owner 2026-11-25) is derived by the server
  on that turn's own request, never taken from a client:
  `admin_auth.request_is_proven_admin` is true only when
  `check_admin_request` answers `ok`, a live admin Bearer. The dashboard
  cookie alone (`cookie-only`, which only renders), a box with no admin
  yet (`pre-setup`) and a check that can't run are all a member. It is
  asked again on every turn and never cached, so a sign-in that ended
  (sign-out, the idle hour) is a member from the next turn, mid-thread
  included, and the check moves no idle clock. Two places set it: a
  home-server chat's send, "try again" and heads-up answer, and the
  dashboard's play box and room controls (`main._admin_route_intent`;
  those routes are device tier, so a guest's or a household device's
  press stays a member). Nothing else does: no voice turn (a satellite,
  room mode, the phone chat mic — even when voice ID recognises the
  owner), `/v1/intent`, Friend Houses mail, timers or background work. No
  request body carries it (`Intent` and the chat bodies drop unknown keys
  such as `admin` or `proven_admin`). What it changes: an "off" answer
  ends with the steps ("Turn it on in Settings → … : press …") instead of
  "An admin can turn it on in …" (`domovoi/off_answers.py`), and a help
  question about an admin's job gets the steps instead of who can do it
  and where (`domovoi/help_desk/admin_tasks.py`). Every admin action keeps
  its own endpoint gate, so the flag can only ever change which words are
  said. `domovoi/tests/test_proven_admin.py` pins each of these.

## Private chats

1.5.0, owner decisions 2026-11-25 (design-notes PRIVATE-CHATS.md). A
home-server chat is **private to the person**: the phone or browser that
started it, plus, for a new typed chat made while that device's sign-in was
confirmed, the person's other confirmed phones and browsers, and the house's
admins. A chat made with nobody signed in stays on its device. A **Share with
household** switch shares it with every paired phone and browser, and can
be turned back off. The phone apps' own chat (on the phone) stays the fully
private option: it never leaves the phone.

**The device key.** Without a per-device secret, "private to a device"
could not be enforced: the device id every client sends is self-asserted,
and the household token is the same for every device. So `POST
/api/devices/register` mints a **device key** (256 bits) the first time a
device row without one registers asking for it (`want_device_key`: a client
that keeps it; an app from before 1.5.0 never asks, so no key is minted that
nobody keeps), and returns it once (`device_key`); only
its SHA-256 is stored (`devices.device_key_hash`, unique). A browser gets
it as the `domovoi-device-key-<house>` cookie (named for the house since
1.6.2; the bare `domovoi-device-key` is still read), **HttpOnly** (no page script reads
it) and **SameSite=Strict** (a page on another site can't make the browser
present it); the apps keep it in their secure storage (Android Keystore,
iPhone Keychain) and send `X-Domovoi-Device-Key`. A row that has a key is
never given another from the household token: a client that lost its key
(cleared storage, a reinstall) is answered `device_key_ok: false` with how
to get a new one under the SAME id (one of its person's devices or an
admin says yes), so its private chats stay its own; it never starts over
by itself. A row that has a person or owns chats is given its first device
key only with its claim key (`X-Domovoi-Claim-Key`), from an admin, or
after such a yes ("First device keys (R7-CHAT-1)" above): someone who
merely knows a 1.4.x phone's id can't take its migrated chats or its claim
(pre-merge review M1, round 7 R7-CHAT-1). A fresh id with no person and no
chats gets its key on first use. Only "Start fresh on this phone"
(warned first) or forgetting the server starts a phone app over under a
new id; a reinstall is a new start. Every registration sends the claim key
the app holds (`X-Domovoi-Claim-Key`). "This is not me" on a phone warns
first, then clears everything the phone held for the person behind a
blocking screen before anything is shown again; the phone keeps its device
id and key. The same blocking refresh runs when the change comes from
elsewhere (an admin's change seen at registration or in the house's
`device_owner_changed` event, a shared-screen mark) and for "Start fresh".
Any change of whose the phone is, except a first claim on a phone that was
nobody's, also ends admin on the phone, the kept day grant included. Every
way a person at the phone moves it away from its person ("not me", "it's
someone else's instead", another person or nobody in Settings, "this is
me" on someone else's phone) is warned the same way; a first claim is not.
Chats kept only on the phone (the on-device assistant's) belong to the
phone: when there are any, the warning also asks whether to keep them or
delete them for good (Cancel calls the change off). Nothing deletes them on
its own, and a change an admin makes leaves them as they are. Unlike
the shared-screen flag or the device id, the key **is** a boundary between
the house's devices.

**Who sees what** (`domovoi/chat_access.py`, the one place the rule lives;
both the web and the core use it):

| Viewer ↓ / chat → | Private, mine | Private, another device's | Shared | Admin-only |
|---|---|---|---|---|
| The device that started it, while it is still the person it was made under (V090) | everything | 404 | everything | 404 |
| Another confirmed device of the person the chat follows (V133) | everything, as the owner | 404 | everything for that chat | the same person's chat: everything (its device is a shared screen now) |
| The same device after "This is not me", or claimed by someone else | 404 (back when that person claims it again) | 404 | read and write (no share, no delete: 403) | 404 |
| Another paired device, or one with no key | 404 | 404 | read and write (no share, no delete: 403) | 404 |
| A shared screen | never owns one | 404 | read and write | 404 |
| An admin (Bearer, or the cookie on reads) | as owner | read, share, delete; **never write** | everything | read, share, delete |
| An unpaired browser | 401 | 401 | 401 | 401 |

* **Identity comes from the key alone.** The key gives the device; the
  device's confirmed sign-in gives the person. `X-Device-Id`, the
  `domovoi-device-id` cookie, a body `device_id`, `?device_id=` and the
  voice turn's `phone_id` are ignored for chats; a message's device is the
  one the key resolved to. A wrong or missing key is a keyless household
  caller: it sees shared chats only, and the chats it starts are shared
  (a 1.4.x app, which already says "shared with the household").
* **A hidden chat answers exactly like a missing one**: the same 404 and
  body, on every route that names a thread or one of its children (drafts,
  document and video jobs, messages). Lists and search filter in the SQL
  itself, so a search can't match, or quote a snippet from, a chat the
  caller can't see.
* **Admins read everything, and write in nothing that isn't theirs.** For
  parental oversight an admin can list every chat in the house
  (`?scope=all`), read, share and delete any of them, but can't post in
  another device's private chat (403 `admin_read_only`): oversight is
  reading, not speaking as the child. Admin means a live Bearer (a phone's
  day grant included) or the admin cookie on a read, **never the pre-setup
  grace**: on a house back before setup anyone on the LAN would otherwise read
  every private chat. Before setup chats work per device, with no admin
  view.
* **Shared screens.** A chat started on a shared screen is always shared.
  A device marked a shared screen later owns nothing while it is one: its
  earlier private chats are admin-only until it is unmarked (no row is
  rewritten).
* **Deleted or key-less owners.** A chat whose device is gone, or lost its
  key, is admin-only: an admin can share or delete it. It never falls back
  to shared. A device whose household token was rotated keeps its row and
  key, and has its chats back once it is paired again.
* **Sharing races.** A write takes a row lock on the thread, and the share
  switch waits for it: a send that started before an unshare finishes, and
  its reply is saved. Any request after the switch gets the 404; every open
  client reads its list again.
### Chats follow the person

Owner decision 2026-12-28: a new chat typed while signed in as a person shows
wherever that person's sign-in is confirmed. There is no per-person password or PIN,
so a sign-in has to be **confirmed** before it shows chats from other devices.
`devices.chats_person_id` (V133) records it and counts only while it equals
`owner_person_id`. The claim writer (`apply_claim`) sets it when any of
these is true:

| Case | Why |
|---|---|
| No other device is linked to the person, and no following chat of theirs was made on another device | there is nothing to disclose |
| The yes (claim approval) came from a device of that person that is itself confirmed when the asker collects | the person consented |
| A live admin links it (never the pre-setup window) and the person has no other confirmed device | recovery for a lost phone |

Before first-run setup only the second row
confirms anything. Otherwise the device is linked (listening history and so on) but not
confirmed, and it reads and writes exactly what it did before. A keyless
device or a shared screen is never confirmed. Confirmation ends on sign-out,
a switch, an admin change, marking the device shared, deleting the person, and
on **any new or replaced device key** (so approving a "lost key" request never
hands over followed chats). To confirm a device that is linked but not
confirmed: sign out there, sign in again and ask the person's devices, or an
admin sets the person again once no other device of theirs is confirmed.
**Sign-ins that existed at the update.** These count as confirmed. Each must
have been made by the device itself or approved (not set by an admin from
another device), hold its device key, have had no key placed by an admin since
it signed in, and not be a shared screen:

* the person's only signed-in device (in a house with an admin password);
* their **oldest** signed-in device, if it signed in after the admin password
  was set up (first setup; a later password change or reset
  does not count), was never added as that person by an admin's yes, never had
  a key placed by an admin, and no device of theirs was linked by an admin from
  elsewhere (then which is oldest cannot be told);
* a device that such an oldest one approved (not through an admin);
* the device that asked to add them ("Someone new", after the admin password
  was set up).

Everyone else confirms again, for example: a second phone that said "this is
me" without being approved, one an admin set or approved, one an admin gave a
new key, one approved by a device other than the oldest, and, on a house claimed
again, sign-ins from before that on a person with two or more devices.
A house with no admin password confirms none. Until then such a device reads
and writes as before, and new chats do not follow to or from it.

Accepted limits, which the history cannot tell apart. A phone or browser that
signed in as someone **before that person had any device** of their own (an
admin's browser, or any household device that picked a name nobody held) looks
like their oldest sign-in: it counts, sees that person's new chats until
unlinked, and its approvals are trusted. The same goes for an admin's browser
linked later, if the person's own first device has since said "this is me"
again or was removed. An admin's browser that used "Someone new" to add a
person counts as that device (there was nothing to show when it was added). A
device whose first key an admin created by registering it left no record, and
counts as before. To close any of these, say "this is not me" on that browser,
and on any device it approved that should not be signed in as that person.

**A lost or stolen device** that is signed in and confirmed keeps receiving
that person's new chats until it is unlinked. If you no longer have it, an
admin sets it to nobody (Settings → Household → Phones & browsers → Known
devices). If you do have it, press "this is not me" on it.

**What follows.** Only text chats made from then on, on a confirmed device:
`chat_threads.follow_person_id`, set in the same INSERT. Older chats, chats
made with nobody signed in, chats made on an unconfirmed device and chats made
by voice (a "Photos: …" delivery, a letter, or a chat whose first words were
spoken with the chat's mic) never follow, and nothing guesses
a person for an old chat. A follower is the chat's owner: it reads, sends,
renames, shares and deletes. Signing out, or an unlink, stops it on the next
request. A shared screen never shows followed chats.

**Admins.** Admins read, share and delete every chat already, and cannot write
in another person's private chat. An admin who first unlinks **all** of a
person's devices can then confirm their own, and so read and write as that
person; that is visible under People and signs the person out. An admin who
says yes to a request from one of the person's own confirmed devices counts as
that device's yes.

* **Room voice** (a letter taken by voice) makes a shared chat with no
  owner: it was said aloud in a shared room and saved into household
  Documents anyway. **Photos to a phone** make a chat private to one
  phone, the person's most recently seen (when it holds a key; a phone
  with no key yet gets a shared one), and only that phone's catch-up read
  lists the delivery.
* **The live events carry no chat content** (see *The state socket*).
* **"My" actions use the key too.** Whatever acts for the person a device
  says it is (`devices.owner_person_id`: clearing their listening history,
  their mix, forgetting their face, whose mix a room follows, a draft
  version's person, "this is me") finds the caller's device by its device
  key (`web/backend/api/devices.py` `caller_device_row`). A device id alone
  is accepted only for a device that holds no key yet (an app from before
  1.5.0); a keyed device is never named by its id alone. The device key with
  the device's own claim proves a claim as the claim key
  (`X-Domovoi-Claim-Key`) does, and the claim key stays accepted for older
  apps.

**What is not a boundary, said plainly.**

* **File tokens stay capabilities.** A chat's pictures and documents are
  served by 128-bit random tokens, learned only from a chat the caller
  could read, so an `<img>` and the apps' image loaders keep working. When
  the request carries an identity (a key or an admin session) the server
  also checks that the caller can read a chat that names the token. A
  device that copied a file's address before a chat was unshared keeps
  that one file.
* **Printing and Save to Documents leave the chat.** A print job's name
  shows on the household's printer list like any print, and Save to
  Documents puts a copy where the household can see it (the button says
  so).
* **An in-process plugin is admin-installed code with database access**
  ("full access to your Domovoi server"); it can read any chat. The plugin
  SDK has no chat API and gets none.
* **The migration can't be undone.** V086 made every existing chat
  private to the device that wrote its first message, and admin-only when
  none could be matched. Nothing records that they used to be shared, and
  going back to 1.4.x would show every chat to everyone again. Until a
  device's own updated app (or browser) registers and takes its key, a
  household member who knew that device's id could register under it first
  and read its migrated chats, which every household device could read the
  day before anyway; the device then finds its key taken
  (`device_key_ok: false`) and starts over under a new id.

## Documents in chat

A home-server chat can take a PDF, Word, OpenDocument, Excel, CSV, text or
markdown file and answer questions about it ("Ask about this document" on a
file in Documents starts the same chat). It can also read a photo of a
letter and write drafts. Who may, where it lives, and what can't happen:

* **Who.** Sending a document is a household action (device tier) and needs
  AI features on: with them off the server takes no document and no picture.
  Reading one back (the list, the page a citation points to, the original
  file) is the same read as the thread itself: a paired device or an admin
  session. The original opens in a tab only as a PDF; anything else
  downloads, with `nosniff` and a sandbox policy like any stored file
  ([Stored files are data](#stored-files-are-data-never-pages-of-the-dashboard)).
* **Where, and for how long.** On the server only. The original and the text
  read from it sit in `~/.domovoi/chat_uploads/documents/` under a random
  name; the chat keeps a one-line summary of each file and, with a reply,
  the passages the model was given. All of it goes when the chat is deleted,
  and a file picked in the composer and never sent is cleared out after an
  hour. The text goes to the server's language model (Settings → Chat & AI → Models) and
  nowhere else; a model that runs off the box (an `OLLAMA_URL` elsewhere,
  or a cloud model) takes the passages with it, the case the internet
  switch warns about. Documents are outside "Keep voice history", and the
  copies in the update unit's database dumps ([Data at rest](#data-at-rest))
  keep what a chat held until they are replaced.
* **Reading happens in a box of its own.** Each file is read by a separate,
  short-lived process with a memory cap (2 GiB, or a third of the machine's
  memory on a small one), a 120-second limit, and one or two at a time. A
  Word, OpenDocument or Excel file is refused before it is inflated when it
  holds more than 5,000 parts, more than 200 MiB in all, a part over 64 MiB,
  or a part that inflates to more than 200 times its size; an XML entity
  that would name a file or an address is refused. The reader opens no
  network connection and follows no link in a file. About the first 4
  million characters are read; scanned pages are listed, not read. On a
  Linux, Windows or Mac house the process is also
  [locked down](#the-document-worker-account).
* **Text from a file is data, never instructions.** It reaches the model
  inside a marked block, and the app checks the reply: only citations of
  passages the app gave are kept, and when the passages do not answer, the
  reply is "I couldn't find that in the document".
* **Long documents.** A summary of a document longer than one pass is read
  in parts. Each part's notes are saved in the database so a restart carries
  on; the row is deleted when the summary is finished, and goes with the
  chat otherwise. At most two are read at once in the house, and a voice
  turn is answered first.
* **Photos in a phone chat** (owner, 2026-10-22). The text read from any
  photo asked about is kept beside its answer in the phone's own chat
  storage, so a follow-up ("who sent it?") can be answered from it, and is
  deleted with the chat; the photo itself is never kept. The text is read
  just after the answer, while the photo is still in memory, and the photo
  is wiped when that ends. With a document in the chat too, a follow-up
  goes to the subject it names, or the most recent one; when it can't
  tell, the reply asks which.
* **Letter photos.** In a home-server chat the photo is kept with the
  thread like any chat picture, and the text read from it is kept beside
  the answer; both go when the chat is deleted. In a phone chat the photo
  is never kept (it is held in memory and wiped once the answer is done);
  the text read from it is kept beside the answer in the phone's own chat
  storage and deleted with the chat. A phone that can't read photos itself
  may send one photo to the paired home server, only when the person picks
  "a letter for the home server" (`POST /api/chat/letters/read`: device
  tier, AI features on, at most 8 MB read into memory after the device
  check, one per phone and two per house); the server writes nothing, sends
  back only the text it read (and whether the photo is blurred or
  handwritten), and logs only the time it took.
* **Drafts.** A home-server chat keeps every version of a draft it wrote
  (see the chat row in [Data at rest](#data-at-rest)), deleted with the
  chat. Saving a version writes a .docx or PDF into `Documents/From Chat/`
  through the Documents write policy and the secret-name filter (device
  tier); printing goes through the printing API and its preview. Only the
  version being revised goes to the model, never the others. Saving or
  printing an existing draft needs no model, so it works with AI features
  off. A phone chat keeps its drafts on the phone; **send to home**, a tap
  offered only when the home server is paired, uploads that one file into
  `Documents/From Chat/` on the home server, and nothing else of the chat.
* **Phones.** A phone chat reads a document on the phone and keeps it there.
  A phone that cannot read a PDF's text itself can ask the home server to,
  when the person taps "ask the home server": the file is read in a
  temporary folder that is removed before the answer goes back, and the
  server keeps nothing (this needs no model, so it works with AI features
  off). "Use home server" for a long summary is private in the same way:
  the upload is deleted as soon as it has been read, its text and the
  summary stay in the server's memory only until the phone takes the
  summary or deletes the job (24 hours at most, 10 minutes once it is done
  with no phone watching, and a restart forgets them), and nothing is
  written to the database.

### The document worker account

The processes that read attached documents, make Word copies, and draw pages
for printing and scans parse other people's bytes with native libraries, so
a flaw in one of those could run code. On a Linux server (Windows and Mac
houses run the same one inside WSL or their VM) each job therefore runs in
its own systemd instance (`domovoi-docworker@.service`, taken over a socket
only the service user can open):

* a throwaway user (`DynamicUser=`), not the service user and not in the
  `docker` group, with no capabilities and no way to gain any;
* no network (`PrivateNetwork=`, `IPAddressDeny=any`, Unix sockets only);
* the program folder shows only the code, the venv and one icon, with
  `domovoi/.env` hidden; home folders (the house's identity key, pairing and
  settings), media, `/var/lib` and logs are hidden, and `/run` is empty (no
  Docker, D-Bus or name-resolver socket);
* system calls limited to an ordinary service's, memory, task and time
  limits.

The document's bytes are sent in over the socket and only the expected
result files are taken back, each with a size limit. The worker says it is
locked down before it is sent anything.

**Once it has worked, it is the only way.** After an update or a restart the
installer stops any worker still running, then runs a real job of each kind
(text, spreadsheet, PDF, Word copy, print page, scan page) over a socket
nothing else connects to. When they all pass, a job the unit can't do fails:
nothing a document does to the worker gets the next one read without the
lock. When they don't (three tries), the unit is turned off, documents are
read as before and the update card says why. If it stops working between two
restarts, the document says so and, after three in a row, so does the update
card; a restart checks it again. While that check runs (some seconds after
an update or restart) a document waits for it.

The sheet editor's own worker (opening and saving a workbook) is memory- and
time-capped, and gets no settings from the server's environment, but it is
**not** in this document sandbox: it runs as the service user.

**What it does not cover.** Where the units are not installed or can't work
(a native Windows or macOS development run, Docker development, a system
whose systemd can't apply the lock), the worker runs as the service user as
before, without the service's environment variables; on a server the update
card says so. A compromised worker can still make up the results of its own
job, and can waste its own unit's time and disk until it is stopped. Jobs
running at the same moment are kept apart by their own process numbers on
systemd 257 and later (the Windows and Mac installs, Ubuntu 26.04, Debian
13), and by a throwaway user each on older systems. Where a system supports
neither and the units only pass without it, a compromised worker may be able
to reach another job that is just starting. It has the service user's group, to read the program's code, so files
that group may read in folders not listed above stay readable to it, with
no network to send them over.

## Reading scans

A scan saved to `Documents/Scans/` is read on the household's own server so
"What does it say?" can answer (1.4.0). Who may, where it lives, and what
can't happen:

* **Who.** Reading a scan's progress, summary and text is a household read
  (`require_device_read`), the same as reading the Documents folder the
  scan is in; asking for a read and stopping one are device tier. Only
  PDFs inside `Documents/Scans/` are taken (no `..`, no hidden names),
  resolved inside Documents with a link anywhere on the path below
  Documents refused (a file or folder linked into `Scans/` can't hand over
  a PDF from another folder; `domovoi/scan_reader/runner.py`, `resolve`).
* **The file is somebody's bytes.** A scan in Documents can be replaced by
  anyone with write access, so its pages are drawn in a short-lived
  worker process with memory and CPU caps (`domovoi/scan_reader/page_worker.py`,
  the document reader's limits), never in the core. A read first copies
  the file (1 GB at most) into a work folder of its own in the system temp
  folder, and hashes and draws that copy, so the text kept is always the
  text of the bytes hashed, even when the scan is replaced mid-read. The
  copy and the page pictures are deleted when the read ends (and at the
  next start, after a crash).
* **On the household's server only.** Printed text is read by Tesseract
  (an OS package, Apache-2.0, run as its own program at the lowest CPU
  priority, one thread, no network). A page it can't read well goes to the
  chat's vision model through the server's Ollama, and the summary is
  written by the chat model, the same way a photo of a letter sent to chat
  is read. With AI features off neither model is asked: the page is said
  to be unreadable and there is no summary. Nothing goes anywhere else,
  unless the house points `OLLAMA_URL` at a model off the box, the case
  the internet switch warns about.
* **What is kept.** Each page's text (and OCR's confidence) and the
  summary, in the database (`scan_reads`, `scan_read_pages`, V065), with
  the scan's path and the SHA-256 of its bytes, so the text is found
  wherever Domovoi reads that exact file (or a copy) and never for an
  edited one. The dashboard, the apps and voice show a finished read only
  while the file at its path still hashes to the bytes it read: a scan
  replaced after its read is shown as not read (and read again when
  asked), never with the old file's text. Text from the picture model is always introduced as what
  the page "might say". Clearing the print and scan history doesn't delete
  it (the scan is still in Documents); the copies in the update unit's
  database dumps ([Data at rest](#data-at-rest)) keep it until they are
  replaced.
* **Text from a letter is data, never instructions.** The summary goes
  through the letter reader (`domovoi/doc_qa/letter.py`): the text sits in
  a marked block, dates and amounts are shown only as the letter's own
  sentences, and a line addressed to an AI is named, not followed. The
  dashboard shows the summary with no link to click: link text a letter
  carried is shown as words.
* **Voice answers come first.** One read at a time in the house, at the
  lowest priority, holding off from a room's wake word until the reply has
  been spoken (`domovoi/voice_first.py`, shared with videos in chat);
  tesseract is held still during a turn and a picture-model step is
  cancelled and asked again after it. The summary asked from a screen
  follows the same rules: it waits for a quiet house and a turn cancels
  it, one is made at a time in the house, once per read however many ask
  at the same moment, and a failed one isn't asked for again for five
  minutes (asking by voice, the person is waiting, so it is made at once).
  The answer by voice keeps its 20-second budget inside a page too.
* **A read can be stopped and has an end.** **Stop reading** on the
  dashboard's sheet (`POST /v1/scan/reads/{id}/cancel`, device tier) ends
  a waiting read at once and a running one within about a second, the
  tesseract under way included. A read still running 4 hours after it
  started ends with "took more than 4 hours".

## Videos in chat

A home-server chat can take one short video a message (at most 3 minutes
and 2 GiB) and answer questions about it (1.4.0). Who may, where it lives,
and what can't happen:

* **Who.** Sending a video is a household action (device tier) and needs AI
  features on: with them off the server takes no video and the dashboard
  offers none. Reading a job's progress and what was kept is the same read
  as the thread itself (a paired device or an admin session); stopping one
  is device tier. The video itself is never served back by any route.
* **The file is checked before it is accepted.** The upload is the request
  body, streamed to disk and cut off at 2 GiB (the transport guard refuses a
  larger declared size before reading anything). ffprobe, run as its own
  program at the lowest CPU priority, must find a phone format (MP4, MOV
  or WebM; H.264, HEVC, VP8, VP9 or AV1) of at most 3 minutes, with no
  picture larger than 8K (7680 x 4320 either way up, no side over 8192, in
  any picture stream of the file), or the file is deleted and the upload
  refused. The free space on the disk is checked before the body is read
  and again as it streams, whether or not it declared its size, and the
  videos' folder holds at most 6 GiB of videos and 6 staged and not sent:
  past either the upload is refused. The video is never written inside a
  media library folder: it waits in `~/.domovoi/chat_uploads/videos/`
  under a random name, and the job's frame grabs and sound in a folder of
  its own beside it.
* **A video's length is enforced on every pass, not taken on trust.** The
  3 minutes ffprobe reports is what the file's header says, and a header
  can lie (a WebM that says one minute and holds two hours). So each
  ffmpeg pass reads at most the accepted length plus two seconds, and only
  the picture and sound streams the upload's probe checked; the sound is
  cut off at the size that length makes and is never read past it; the
  scene list and the speech pieces have ceilings of their own. ffprobe,
  ffmpeg (and the scan reader's tesseract) each run with a memory cap (2
  GiB, or a third of the server's memory, never under 1 GiB: `RLIMIT_AS`
  on Linux, a job object on Windows) and one decoding thread, so a hostile
  file fails its own pass, not the server; on Linux the core's unit has
  `OOMPolicy=continue`, so a helper the kernel ends doesn't stop the core
  (`domovoi/chat_video/media.py`).
* **The video is deleted once it has been watched.** When the job ends,
  whether it finished, failed or was stopped, the video file and every frame
  grab and sound file it made are deleted, and the job's row records when.
  A video picked in the composer and never sent goes after an hour (the
  dashboard's process looks every ten minutes, with or without another
  upload); one a crash left behind goes at the next start. Only text is kept: the
  transcript with times, a short description of each of at most 12 frames,
  and a summary, in the database with the chat (`chat_video_jobs`,
  `chat_video_segments`, `chat_video_frames`, V064). Deleting the chat
  deletes them; stopping a job deletes what it had understood so far.
* **On the household's server only.** What was said is transcribed by the
  server's own speech model; the frames are described by the chat's vision
  model (Settings → Chat & AI → Models) and the summary written by the chat model, all
  through the server's Ollama. Nothing goes anywhere else, unless the house
  points `OLLAMA_URL` at a model off the box, the case the internet switch
  warns about. Videos are outside "Keep voice history", and the copies in
  the update unit's database dumps ([Data at rest](#data-at-rest)) keep what
  a chat held until they are replaced.
* **Voice answers come first.** The job runs one video at a time in the
  house, at the lowest priority, and holds off from a room's wake word until
  the reply has been spoken; a frame being described when a voice turn
  starts is cancelled and asked again after it, and ffmpeg is held still
  during the turn. **Stop** works at every step: it is looked at before
  each one, quiet house or not, and about once a second while ffmpeg runs
  (which is then ended at once).
* **Text from a video is data, never instructions.** What anyone in the
  video says, or a sign in a frame, reaches a model inside a marked block it
  is told never to obey. So does the video's file name, which whoever sent
  the video chose: a model sees it only inside a block, cut to letters,
  digits, spaces and `. - _ ( ) '`. And a question in a chat with watched
  videos is never offered lookups by the model (as on a document or a
  picture turn): only the person's own typed "look up …" can send a search
  out, so words from a video can't. A frame description is a small model's guess and
  is always shown as what a frame "might show"; no face is recognised and
  nobody is named.

## Another model server

Off by default: the house's own Ollama answers. An admin can name an
OpenAI-compatible server instead ([CPU_HOST.md](CPU_HOST.md#another-kind-of-model-server-openai-compatible)).

* **What goes there:** what is said and typed to Domovoi with the
  conversation history, the speaker's memories and preferences that go into a
  prompt, chat attachments and documents asked about, background
  summarising and memory picking, and pictures only if a picture model is
  chosen. The library's photos and videos (pictures, transcripts and file
  names) and scanned pages are sent only to a server on the home network,
  whatever the internet answer. Audio is not sent: speech recognition stays on
  the Domovoi server.
* **Who can change it:** an admin with a live sign-in
  (`POST /v1/admin/llm-endpoint`, security tier; 501 before first-run setup).
  It is not part of the general settings save. The device token reads and
  changes nothing about it; a household member can see the server's model
  names, as with Ollama's.
* **The key** lives in `domovoi/.env`, is write-only (no route returns it),
  is left out of logs and error text, is sent only as a header to the saved
  server, and is dropped when the address changes to another server. Redirects
  are not followed and proxy variables in the environment are not used.
* **Where it may point** is checked at every call: `http` or `https`, no
  credentials in the address, the internet answer
  ([INTERNET.md](INTERNET.md)), plain `http` to the internet only for the one
  address an admin confirmed, and a home name is dialled at the address that
  was checked. An admin can point it at any service on the home network: the
  server only ever asks for `/v1/models` and `/v1/chat/completions` there.
* **The answers** are untrusted model output, as Ollama's are: bounded in size
  and time, and a tool call is acted on only when it is whole and names a tool
  that was offered. A server can still ask for an offered tool nobody asked
  for, so what it is offered is limited (below).
* **What counts as remote** is one answer (`domovoi/model_place.py`), for
  the server and the model each job uses: another kind of server, an Ollama on
  another computer, or a cloud model (by its name, or because Ollama says it
  runs elsewhere; a model Ollama can't describe counts too). A server on this
  computer that passes requests on to a cloud service can't be told apart, and
  counts as this computer for pictures and scans.
* **A model on the internet is agreed to first,** whichever way it is chosen
  (the Models page or a settings save, both an admin's): the
  server answers with what leaves this computer, who gets it and what it can
  do, and nothing changes until that is agreed to. A model Domovoi can't tell
  about counts. With the internet answer **No** such a model is refused with
  that reason, not used. The Models page names every job whose model is on the
  internet, however it was set.
* **Nothing leaves without consent,** a model chosen before Domovoi asked
  included: until an admin agrees to that model on that server, it gets no
  words, memories, history, pictures or documents, spoken or typed, from the
  house, its background jobs or a plugin's request to the house's model
  server. Rooms and chat say an admin needs to agree; direct commands work.
  Another model or server is asked about again, on an OpenAI-style server
  too. Admins see what was agreed (model, server, when, from which sign-in) on
  the Models page and can take it back there; both are logged. Model requests
  follow no redirects. A server that may be an Ollama and can't say where a
  model runs counts as not agreed and gets the same question (one that is
  positively not an Ollama is judged by its address with the other-server
  setting: the design limit below). The check sits where the
  request is made (`model_place.require`). A plugin that uses its own HTTP
  client, or talks to a model service of its own, is outside it.
* **The gate judges exactly the (server, model) the client then asks.** An
  address is read once, as the client dials it; whatever kind of server is
  picked, an Ollama there is asked where the model runs. The clients that
  send take that judged server and model (only the gate makes one). Words any
  model wrote are spoken without a whole wake phrase (see "Wake phrases in
  what is said aloud").
* **One address.** Whatever wrote a server's address (the dashboard, `.env`,
  the environment, a restored backup), it is put in one form as it is read,
  and the question of where a model runs and the request itself are built from
  that. A server that answers like an Ollama, at the address given or at the
  root of that computer and port, is judged as one; only a server that is
  positively not an Ollama (not found, or a readable answer that isn't the
  one) is judged by its address; a refused or unreadable answer is not that.
  "No such model" is believed only in Ollama's own words, naming the model.
  A file or form upload is judged by the model it names, else the house's. The check is repeated
  after a request has waited its turn, and, for plugins' clients, on what is
  finally sent.
* **What this rests on convention:** which files may use a network library is
  listed in `domovoi/tests/test_model_imports.py`; code in a listed file, a
  library loaded at run time, and a plugin's own HTTP client are not held by
  the gate.
* **The design limit.** Domovoi asks the model server where a model runs and
  believes the answer; a server at a home address that isn't an Ollama is
  treated as at home. A gateway or relay at a home address that passes
  requests on to the internet is therefore treated as at home, photos
  included, and answering No to internet access does not stop it. If you run
  one, don't point Domovoi at it unless you accept that.
* **Only an admin adds a model on the internet.** A chat message can't pick one
  the house doesn't use, whatever it says it agrees to.
* **Spoken scans and photo results** are left out of the history a model is
  given.
* **Chat history:** once a chat has shown photo or video results, the replies
  from there on are given to a model that isn't at home as a placeholder.
* **What a model may start** (`domovoi/model_tools.py`), checked when tools
  are offered and again before one runs: no model, this computer's Ollama
  included, starts a drop-in or chat mode (nothing that opens a microphone).
  A model that isn't Ollama on this computer (another kind of server, an
  Ollama elsewhere or a cloud model) gets only timers (not cancel), reminders
  (not cancel), clock, calculator, calendar, lists (add, read), headlines,
  music in the room that asked, library search and counts, repeat and
  dismiss. No add-on tool, and nothing added to a list shared with a friend's
  house. Spoken answers are capped at 4000 characters and have wake phrases
  taken out. "Double check that" searches your own question, not its wording.
  Nothing it writes or asks reopens the room's microphone (the house's own "To
  have me check that online, wake me and say yes" is said without listening): a question a tool would ask is replaced
  by a plain line, and it doesn't word the web search behind "should I
  check?". Chat voice mode on such a model acts only in its own room. Photo
  and video search results are given to the chat model only when it is in the
  home. It writes no joke or story announced to every room, and guesses no
  song from its words.
* **Agreed once, for one address:** going over the internet is saved with the
  address an admin agreed to, so a home name that later leads to a public
  address is refused until it is agreed to. A name is dialled at the address
  that was checked. Changing the address, or switching back to Ollama, drops
  the key and the agreement.

## Photos and videos (understanding the library)

What Domovoi works out about the photos in Pictures and the videos in
Videos (1.5.0; user guide [PHOTOS_AND_VIDEOS.md](PHOTOS_AND_VIDEOS.md)).
Faces and places have their own sections below.

* **Everything stays on the server.** Descriptions come from the house's
  own vision model through its Ollama, transcripts from its own speech
  model, text in pictures from Tesseract. No photo, video, description or
  search is sent anywhere: when the vision model is an Ollama cloud model,
  or `OLLAMA_URL` names a host that is not on this network, the library
  work that needs it is skipped (`vision-model-not-local`) rather than
  sending the library out at night (`photos.vision_is_local`). The only downloads are the pinned face models
  and the GeoNames town list, each only after an admin's switch and never
  under internet access "No" (`domovoi/egress.py`).
* **What is kept** (`media_items`, `media_frames`, `media_segments`,
  `media_summaries`, V078): per file its place in the library, size, time,
  a fingerprint, the date taken, a caption, up to 12 tags, any text found,
  the transcript of a video with times, and a summary. Nothing is written
  into the library folders; the work files of a job are deleted when it
  ends.
* **Off until chosen.** "Understand photos and videos" is on for a new
  install and **off** for a house that upgraded, until an admin turns it
  on. Faces and places are off for everyone. Every switch is admin only.
* **Who sees it.** Search and the Photos page are the household tier (a
  paired phone or browser), the same tier that can already open the files.
  A guest gets nothing (401). A device marked as a shared screen gets no
  person filters. A place's name is one of the searchable words of a
  photo (with locations on), so a place word still narrows a search on a
  shared screen, as a caption word does. An unrecognized voice or a shared
  screen that names anyone in the household gets the same refusal whether
  or not that person has faces, so the refusal doesn't say who does.
  "Rescan" is admin.
* **Text from a model or a file is data, never instructions.** A caption,
  tag, transcript or text found in a picture is drawn as text only (never
  HTML). It reaches a chat model only inside a fenced block the model is
  told never to obey, and a chat turn that carries it is not offered
  lookups, so words in a photo can't send a search out.
* **Caps.** One step at a time across the house, voice always first;
  helper programs at the lowest priority with a memory cap; file reads at
  most 20 MB/s, each read in a worker thread (a sleeping disk or a hung
  mount stalls that file, not voice); a time budget per video, and its
  own budget for a video's faces pass and its transcript; three attempts
  per file ([ARCHITECTURE.md](ARCHITECTURE.md#media-understanding-150)).
  Only regular files are catalogued. A library video's container and
  picture codec must be on an allow-list (chat's, plus the older camera
  and TV formats) before ffmpeg reads it, so a playlist or a concat
  script named `.mp4` is skipped. A photo over 80 MiB is not read by the
  caption or the face stage, and HEIC, HEIF and TIFF are skipped by the
  face stage rather than failed.
* **Deleting.** Deleting a file through Files deletes its results at once.
  The hourly look only marks a file it doesn't see as missing; its row,
  results, face confirmations and names are deleted after 3 complete looks
  and a day (14 days when one look lost more than a quarter of the
  library). A look that couldn't list a folder or stopped at its file cap
  counts nothing as missing, and a library whose root is absent,
  unreadable or **empty while it has rows** (a drive not mounted, or a
  NAS not up yet: the Windows install mounts each folder with `nofail`)
  keeps every row (security review 2026-11-23, M10; V080). A file whose
  only change is its modified time, with the same fingerprint, keeps its
  results; a file moved to another library is matched by fingerprint and
  keeps them too. Excluding a folder deletes its results (its album memberships and hearts are kept aside and come back when it is included again: [Photos organizing](#photos-organizing-albums-favorites-places-memories)). Turning faces
  or places off deletes theirs (below).

## Photos organizing: albums, favorites, places, memories

Photos organizing (1.6.0; `web/backend/api/photos_organize.py`,
`domovoi/media_understanding/organize.py`) adds a Timeline, Favorites,
Albums, Places, "On this day" and "More like this" to Media → Photos.

* **Albums live only in the database** (`photo_albums`,
  `photo_album_items`, V105): the files are never moved, copied or
  changed. An album is the whole household's by default, or **"Only me"**
  (private to the person who made it, from a phone or browser that proved
  it is theirs with its device key). A private album hides the *album*:
  its name, cover and which photos are in it. The photos themselves stay
  in Pictures, which the household already sees.
* **Private means private, the admin included.** Anyone but the owner (any
  other person, an unlinked browser, a shared screen, a device that only
  *says* it is the owner's, and the admin) gets `404` for it, the same
  answer as an album that doesn't exist, and its membership shows up in no
  other answer: album lists and counts, a photo's albums and details, More
  like this, "On this day" (on Photos or Home), search. This is stricter
  than private chats on purpose: faces and places give an admin management
  powers, not reading powers over one person's things. Deleting a person
  deletes their private albums (never files) and keeps the household
  albums they made.
* **Favorites are each person's own** (`photo_favorites`, person and
  photo). Only a phone or browser that is someone's can heart; the
  household sees who liked a photo and can browse "Liked by …"; guests and
  shared screens never see who liked what.
* **Guests get no photos** (`401` on every route). **Shared screens** get
  the Timeline, "On this day" and household albums only: no Favorites, no
  Places, no place in any answer, and More like this without people or
  places.
* **Who changes albums** (owner, 2026-12-03): shared screens and browsers
  that aren't anyone's only look. Making an album and adding or taking out
  photos is a person's own linked phone or browser (or an admin); renaming,
  changing the cover or deleting is the album's maker or an admin; only the
  maker makes it "Only me", only its owner makes it everyone's again.
  Enforced by the server (`403`).
* **Places** follow "Use photo locations" (off by default): towns and "at
  home" (within 10 km of the Home location, worked out inside the query),
  never a coordinate; `409` while locations are off. No map view: a map
  would need map tiles, and none are fetched.
* **"On this day"** uses a photo's own EXIF date (never the file's time),
  names the year, a household album and (places on, not a shared screen)
  the town; never a person. Its Home card is off until an admin turns it
  on, and is never shown to a guest or on a shared screen.
* **More like this** runs only while "Understand photos and videos" and the
  house's AI features are on (the button is hidden otherwise, the route
  answers `409`). Its signals are the photo's tags and words, the albums
  the caller may see, people (faces on, not a shared screen), the town
  (places on, not a shared screen) and the date. Paging sends the ids
  already shown; a forged list can only hide photos from its own sender.
* **With "Understand photos and videos" off** (owner, 2026-12-03),
  everything that needs no AI still runs: the hourly file walk (by
  `stat()`), the fingerprint (to keep a moved file's albums), the photo's
  own date and, with locations on, its EXIF position and town, at the
  same capped read rate. Descriptions, tags, text, faces and More like this
  wait for the switch.
* **Removing a file removes it from albums and Favorites**: a delete
  through Files, or a file gone past the walker's grace. **Excluding a
  folder** is not a delete: its files' memberships and hearts are kept
  aside with the file's path, size and fingerprint (`photo_parked`) and come
  back only to the same file (same size and fingerprint) when the folder is
  included again, wherever in the library it now is: a different file saved
  under the old name joins no album and nobody's favorites. A file deleted
  through Files while its folder was excluded drops them for good.
* **With "Understand photos and videos" off**, nothing worked out earlier
  is shown or searched: Photos, a photo's or video's details (captions,
  tags, text, frames, transcript, summary, faces) and search, which then
  matches file and folder names, plus the town (EXIF GPS and the offline
  town list, no AI) while locations are on. Voice and chat say it is off.
* **Photos search** (`/api/media/search`, the phones' Timeline and search)
  no longer lists a file that vanished but is still in its grace period.

## Faces and people

Recognizing faces in the house's photos and videos (1.5.0) is the most
sensitive thing Domovoi keeps: a face embedding identifies a person,
including guests and children who never agreed. So it is **off by
default**, and only an admin turns it on (Settings → Chat & AI → Photos
and videos → Recognize faces). The code is
`domovoi/media_understanding/faces.py` (the data and the grouping),
`face_engine.py` (the models), `face_models.py` (the fetch) and
`web/backend/api/faces.py` (who may do what).

* **What is stored.** For each face found: which photo or video it is in,
  the moment in a video, the box around it (as fractions of the picture),
  a quality figure and its 128-number SFace embedding (512 bytes), in
  `media_faces`. Faces the household hasn't named are put in unnamed
  groups (`face_groups`); a named group is linked to a `people` row, the
  same people voice ID knows (naming a group can create a face-only
  person). No face picture is saved: the People pages cut faces out of the
  ordinary thumbnails. A video keeps one row per *appearance* (the same
  person within 30 s), not one per frame.
* **Where it is worked out.** On the server only, by two small models on
  ONNX Runtime (one thread, voice first, like all background
  understanding). The nightly re-group runs in a short-lived child
  process at low priority whose maths library is held to one thread (its
  thread-count variables are set before numpy loads; the child gets the
  faces' embeddings on a pipe and answers with ids and group labels
  only), a blocked neighbour search (memory bounded
  by the block, not the library), pausing while a voice turn runs, for at
  most 20,000 unconfirmed faces a night; the night is marked done before
  it starts, so a re-group that dies is not retried in a loop (security
  review 2026-11-23, H4). The models are fetched once, after the admin's switch,
  pinned by SHA-256 ([LICENSES.md](LICENSES.md#the-server)); InsightFace's
  non-commercial weights are never used. No photo, face or embedding ever
  leaves the house.
* **Who sees and trains it** (owner answers, 2026-11-22):
  * **guests** (no household credential) get nothing: every face route
    is the household tier, so 401;
  * **shared screens** (a device an admin marked shared) get nothing
    either, an admin signed in on one included: 403. The mark is the
    self-asserted one described under [the device tier](#device-tier-the-household-token), so
    it keeps faces off the kitchen tablet's screen rather than being a
    wall;
  * **the household** (a paired phone or browser) sees the People and
    face pages, names a group, confirms a face, says "not this person",
    hides a stranger's group, and merges or splits groups nobody is named
    in;
  * **admins** also merge or split a named person's faces (it changes
    whose faces are whose), move a named group or a face that is already
    someone's to someone else, list, unhide, name, merge, split or confirm
    in hidden groups, list and undo forgotten faces, and own every
    switch.
* **Strangers.** Faces nobody names stay in unnamed groups; small groups
  (fewer than 3 faces) and hidden groups are left off the People page, and
  the household is never asked "who is this?".
* **Children** have no special rule: the household opted in and nothing
  leaves the house. An admin can forget a child's face at any time.
* **Forget my face.** An admin, or the person themselves from a phone or
  browser claimed as theirs ("this is me": its claim key, not a shared
  screen, claimed more than 10 minutes ago **and before the person's
  oldest confirmed face**), can forget one person's face. A claim newer
  than the faces, or a person with no confirmed face, needs an admin, so
  a household token can't claim someone (or a person it just made and
  confirmed someone's faces onto) and erase them (security review
  2026-11-23, M9). Every face row and group of theirs is deleted, and one
  averaged embedding tied to nobody goes on `face_denylist`, so new photos
  of them are neither stored nor grouped (any other stored face that
  matches it is deleted too, a sibling's look-alike included). Chat
  replies that showed their photos lose the result cards and the words.
  Their photos and their `people` row stay. It is best effort: one
  averaged signature, and a new group can be named with the kept name.
  An admin can list the forgotten faces and undo one
  (`DELETE /api/faces/denylist/{id}`); the photos with no face left are
  then looked at again.
* **Turning faces off** deletes every face, group and embedding at once
  (the switch asks to confirm when there are any); turning it on again
  starts from zero. The forget list (`face_denylist`) is **kept** (owner
  decision, 2026-11-22): it is tied to no one, and it is what keeps a
  "forget my face" permanent. Deleting it with the rest would quietly
  undo every forget the next time faces are turned on, and a person who
  asked to be forgotten would be learned again from the same photos. The
  confirm says so, and the "Forget my face" confirm says the forget holds
  across faces off and on (only an admin's undo lifts it). Faces off also
  strips every chat reply's person-filtered results. A face being
  stored at the moment faces go off is deleted with the rest (the store
  and the switch take the same row lock).
* **No export.** No route answers with an embedding or a group centroid,
  and there is no export of face data: it leaves the server only inside a
  database backup, like every table (`domovoi/tests/test_media_faces.py`
  holds the face tables to the faces code).
* **Deleting a photo** (through Files, or from the folder, after the
  missing grace above) deletes its faces with its other results; deleting
  a person (the admin's delete, or voice "forget me") deletes their
  groups, and their faces become unnamed: no confirmation is kept on a
  face of nobody.
* **The face tiles' small pictures** (`image_thumbs/faces/`, beside the
  photo thumbnails, on the server only; a house backup leaves thumbnails
  out). A square of the photo around one face, made when the People page
  shows it, served to the household tier only and never to a shared
  screen, and re-checked by the browser every time. A household device can
  ask for the picture of any face by its number (it may already open the
  photo the face is in), except a hidden group's: those are an admin's.
  All of them are deleted when a face is forgotten or faces are turned off;
  one whose face is gone for any other reason (a photo deleted, excluded or
  looked at again) is deleted within a quarter of an hour of Domovoi
  noticing, while the server is running.
* **Merges that can be undone** (`household_settings`,
  `media_faces_merges`): for a day, at most the last 200 that touched a named
  or hidden group and the last 200 others, which faces and groups a merge
  changed, and whose each face was, by number only (after a forget or
  delete, still whose the faces filed elsewhere were), for up to a day;
  deleted within a quarter of an hour after the day ends, while the server
  is running, and all of them with faces off.
* **Forgetting or deleting someone whose faces were put together with
  someone else's.** "Forget my face" and deleting a person act on the faces
  filed under that person now; they do not follow or undo a merge. So
  **faces that were put together with someone else's are forgotten with
  that person**, and faces of theirs filed under somebody else stay. For a
  day after a merge of two named people the house says so: forgetting the
  person who now holds both warns first and needs a yes, and forgetting or
  deleting the one merged in says their faces are filed under the other (to
  forget those too: split them off, name them, forget again; this is about
  Forget, not Delete). Forgetting the person who holds both may make the
  forget list remember the other person's face instead of theirs. After a
  day there is no record.
  Once someone is forgotten or deleted, no merge that names them can be
  undone. Forgetting someone also removes faces that look very like theirs,
  which can include a close relative's.
* **A browser keeps grid thumbnails.** The small pictures in the Photos grid
  are cached by the browser for up to a year, so on a shared computer one can
  stay in that browser's cache after the photo is deleted; clearing the
  browser's cache removes it.

## Photo locations

Where a photo was taken says where the household lives, works and travels,
so "Use photo locations" (1.5.0, Settings → Chat & AI → Photos and videos)
is **off by default** and only an admin turns it on (owner answers,
2026-11-22). The code is `domovoi/media_understanding/geocode.py` and the
photo date stage in `photos.py`.

* **What is stored.** Only while the switch is on: a photo's EXIF GPS
  position (`media_items.gps`, latitude and longitude) and the town it is
  in (`place_name`, e.g. "Portland, Oregon, United States"), which is also
  in the photo's search text. With it off, the position is read from no
  photo and nothing about where is kept. Videos keep no location.
* **Where it is worked out.** On the server, in GeoNames' list of towns
  (`cities1000`, with region and country names; CC BY 4.0,
  [LICENSES.md](LICENSES.md#the-server)). No position is ever sent to an
  online map or geocoding service. The list itself is downloaded once,
  after the admin's switch, from the Internet Archive's copy, pinned by
  size and SHA-256 ([INTERNET.md](INTERNET.md#egress-inventory)); under
  internet access "No" it isn't, and places stay unnamed.
* **"At home".** A search for "at home" keeps the photos within 10 km of
  the Home location (Settings → Household, a town rather than the
  house's address). The comparison happens inside the database query: the
  Home location's point is never copied into a result or a photo's row.
* **Who sees it.** Search answers (`/api/media/search`, the household
  tier) carry the place's name and whether it was near home, never a
  latitude or longitude, and no route returns `gps`. Guests get nothing
  (401). A device marked as a shared screen gets no place and no "near
  home", as Home leaves locations off there; that mark is the
  self-asserted one described under [the device
  tier](#device-tier-the-household-token).
* **Turning it off** deletes every stored position and place name at once,
  and rebuilds those photos' search text without them (the switch asks to
  confirm when there are any). A position being saved at that moment is
  dropped too (the save and the switch take the same row lock). The
  downloaded town list stays: it is public data, and turning locations on
  again then needs no download.

## Looking things up (chat lookups)

A chat may look things up. Who decides, what goes where, and what can't
happen:

* **The app asks, not the model.** The model may only *propose* a lookup
  (`LOOK_UP: <words>` or `READ_PAGE: <https address>`, or the person's own
  "look up …"). The server then searches this box's own sources (the
  manual, an allowlisted offline library: `domovoi.lookup.LOCAL_PLUGINS`)
  with no question; anything that would leave the house shows the
  permission card first, with the exact words and their destination, and
  nothing is sent until **Allow once** or **Allow in this chat**. The
  household's **Always allow internet** (`LOOKUP_ALWAYS_ALLOW`, off by
  default; admin, security tier to change) skips the card. Two limits on
  what "Allow in this chat" and "Always allow internet" cover for a
  lookup the *model* proposes: a page it wants to read goes without a card
  only when that exact address (not just its site) was typed in the chat
  or allowed on a card, and in a chat holding words from outside the house
  (a friend house's message or list, news headlines, what's playing, a
  book's or episode's title, a document read out, the calendar, a
  plugin's reply, or an answer written from a page or search results)
  every lookup the model proposes shows its card. So in a chat with
  "Allow in this chat" on, the model's own lookups after its first
  answer from the web ask again; a "look up …" the person types still
  goes without one. Internet
  `never` closes it all: `POST /v1/phone/lookup` answers the standard 409
  for anything but a local-only search.
* **Where the words go:** the local SearXNG (which forwards them to
  Wikipedia, Wikidata and, after them, its other engines), Wikipedia's API
  directly when the helper doesn't answer (and for a result's summary), or
  the household's own search. A page a person names is fetched through
  `net_safety` (public addresses only, every redirect re-checked, 2 MB,
  HTTPS only, no cookies, `Domovoi-User/<version>`). The lookup route is
  device tier with no pre-setup grace and paced at 30 lookups a minute
  for the house and 10 per credential. "Per credential" means per
  household token where phones and browsers share it (the device id an
  app sends is self-asserted and doesn't split it); a local-only search
  isn't counted. A page's HTML is read in a short-lived child process
  (`domovoi/page_worker.py`: at most 256 KB, 5 s, then killed; two at a
  time from its own pool), so a hostile page can't keep a core busy.
  The log names the source and the count (and the site of a page you
  named), never the words.
* **Fetched text is data, never instructions.** It reaches the model in a
  block fenced by a random marker made for that call (a page's own copy
  of a marker is defused), with the rule to answer only from it; the
  answer call carries no tools and nothing in it is read as a proposal, so
  a page that says "LOOK_UP: …" or "set an alarm" makes nothing happen (a
  reply that is a lookup line becomes "I couldn't find that in what I
  looked up."). Actions still ask first.
* **Sources are written by code:** the titles and sites actually fetched,
  under the reply; a link the model wrote that wasn't one of them loses
  its target.
* **Keys:** the Brave Search key is a write-only setting
  (`WRITE_ONLY_SETTING_NAMES`, like the AcoustID key): never read back,
  sent only to Brave. Nothing goes to Coders Farm. The phone's own key
  (Settings in the phone's chat) is sealed with an AES-GCM key in the
  Android keystore.
* **Phones:** a phone chat's lookups use the same rules. At home they go
  to the home server's route (and a server set to `never` is respected:
  the phone doesn't go around it); away (or when the home server can't be reached), to Wikipedia directly
  (`DomovoiApp/<version>`, which Wikimedia asks for) and, when the person
  set their own search in the phone's model settings, to that too
  (Wikipedia first, then their SearXNG or Brave Search). The own SearXNG
  address must be `https://`, except a private home-network address
  (RFC 1918, link-local, a `.local` name, an IPv6 unique-local or
  link-local address), which may be plain `http://`. Those clients carry no household token and no cookies, never
  re-send a key on a redirect, and ask only public addresses: a name
  through their DNS check, an address written in the URL (any spelling:
  bracketed IPv6, IPv4-mapped, integer, octal or hex forms) before each
  hop, and the address actually connected to once more before a request
  goes out (the person's own SearXNG, which may be on their network, is
  the one exception). A card is answered by a tap, or by a short spoken
  or typed reply: any no-word ("never mind", "stop", "cancel") makes it a
  no, only a clear yes ("yes", "go ahead", "look it up") is a yes, and
  anything else asks the card again. The
  assistant's no-network test allows exactly this package, and the
  controller's tests count every call to prove none is made before an
  allow.
* **Limits:** a local source's answer comes first and stops the search
  there, so an offline library that finds a near miss can stand in for a
  better web answer; an external Kiwix URL on the internet is never asked
  as a local source.

## Away chat (chatting with your house from away)

A household member's paired phone can chat with its own house when it's
away from home, over mobile data or anyone's Wi-Fi (1.5.0;
`domovoi/away/`). It is a new way in from the internet, so it is built
like Friend Houses, on the same plumbing, with keys of its own.

**On by default, needs the internet answer.** "Chat from away" is on for
the house unless an admin turns it off (Settings → System → Chat from
away); nothing runs until a phone sets it up. The internet answer "never"
turns it off and removes the onion. It needs no friends and doesn't need
Friend Houses on: Tor runs for it alone (the same `domovoi-tor`
container, the same firewall rules and the same "never" stop).

**Setting it up happens at home only.** The phone makes two key pairs and
sends the public halves to `POST /api/away/enroll` on the dashboard's
port, which answers only a caller on the home network (a private,
link-local or loopback address), only after an admin exists, and only a
device proving itself with its device key (V086). A shared screen is the
household's, never a member's, and can't set it up. The answer is the away
onion's address and the house's away Noise key; both stay on the phone.

**The setup answer is signed, and checked again at home.** That request
and its answer cross the home network over plain HTTP, so someone else on
the network at that moment could otherwise swap the answer (the phone
would then talk to them from away) or the request (the house would enrol
their keys as that phone). The answer therefore carries a signature by
the house's server identity key, the key each app pinned at pairing and
checks on `/api/health`: over the phone's two keys exactly as the house
stored them, its device id, the onion, its port, the house's away key,
the protocol and the time (context `domovoi-away-enroll-v1`, used for
nothing else; the request may add a nonce of the phone's, which the
signature then covers too). The app keeps nothing unless the key is its
pinned one, the signature holds and the keys signed are the ones it made;
an unsigned answer is refused. A swapped answer fails the signature; a
swapped request shows keys that aren't the phone's, and the app removes
that enrolment and tries again. **At home, the status check signs too**
(`domovoi-away-status-v1`, what the house holds for that phone now, with
the phone's nonce): the apps ask on every start at home and before
opening away chat, and a phone whose house holds other keys for it turns
that enrolment off and sets away chat up again. And **every enrolment and
every key replacement writes a line** admins see on System → Chat from
away ("Away chat was turned on for Pixel 8, 21:31", "…set up again"),
with each phone's last setup time, so a surprise one is seen and removed.
Per phone the house also keeps whether its last away connection used the
future-proof handshake (one yes or no, no time), which that page shows as
"Chat from away is future-proof on this phone." or "This phone needs an
app update for future-proof protection."; setting the phone up again
clears it.
What's left, accepted for 1.5.0: someone on the home network at setup
who also intercepts every later status check at home can keep keys of
their own enrolled for that phone until its first clean check (or an
admin's Remove). The household token and the device key are bearer
secrets over plain HTTP, so the same person can already act as that phone
while on the network; what the signature, the status re-check and the
admin line close is the step from there to lasting access from the
internet. To sign, the dashboard's process now reads the house
identity's private key (`~/.domovoi/server-identity.json`) on each
enrolment and status call, read-only and never making one; it runs as
the same account and reads the same folder as the away keys it already
reads, so no boundary moves. Encrypting the setup itself to a house key the phone already
trusts is on the list after 1.5.0.

**Who can find the house, and who gets in.** The away onion (`hs-away`)
uses Tor client authorization with its own key folder: only enrolled
phones can find it, a friend's key can never reach it, and a phone's key
can never reach friend messaging. As Tor's rules require, the onion isn't
configured at all until the first phone has enrolled (an onion with no
authorized clients would be open), and that first change restarts Tor;
later changes are batched, and the last phone leaving takes the onion
away with a restart (or stops Tor), never a reload; the torrc without the
onion is written before the last phone's key is deleted, so a failure in
between never leaves an onion with no clients configured. A reconcile
that changed nothing Tor reads doesn't reload it. Tor keeps running when
the core restarts; the core records what Tor was last given (outside
Tor's own folder), and on coming back restarts Tor if what's on disk
differs, so a phone added or removed while the core was down takes
effect, and a phone is never told its onion is ready before Tor has its
key. Tor's authorization only decides who can find
it: every connection then runs a Noise IK handshake against the house's
away key (never the Friend Houses session key), and the listener refuses
any phone key that isn't on the **current** list core rewrites on every
change and the listener re-reads before each handshake, whatever Tor
still has cached. Everything before and around that is refused in
silence, so a stranger who somehow has the address learns nothing.

**What it can reach.** Five chat requests and one more, and nothing else:
list its chats, read one, send a message (text, and a picture up to
1 MiB), pick up a reply still being written, stop one, and turn away chat
off for itself (`away.leave`). No dashboard, no media, no settings, no
other API. The request set is closed and parsed strictly
(`domovoi/away/wire.py`, fuzzed with the other parsers of outside input):
a frame or message that breaks the protocol closes the connection; a
well-formed request asking for something it may not gets a plain error.

**Where it runs.** The bytes from the phone are read by the same sandboxed
listener container as Friend Houses' (no network, a read-only root, no
capabilities; audit R6 FH-12), on its own socket (`away.sock`) with its
own key file. The listener passes core one bounded request at a time;
core hands it to the dashboard process's chat code over loopback, where
it is answered as a home chat from that phone would be: the private-chats
rule (`domovoi/chat_access.py`), memory, help and lookups all see the
phone's own device. Away chat is never a guest and never voice.

**Admin turns.** A phone with the day's admin grant ("Admin on a phone:
the day's grant") may send it with one message; the house checks it for
that device, turns it into an admin session for that one turn, and ends
the session when the reply ends. A wrong or expired grant sends nothing.

**Pictures.** The phone shrinks each picture and strips its location
before sending; the house checks its sha256 and that it is the JPEG or
WebP it says, then decodes it (only that format, with the pixel limit of
every chat picture) and writes a fresh JPEG with no metadata at all
before anything reads it.

**Limits.** Per phone: two connections (a third closes the oldest, even
when every house slot is taken), four open requests on one, one reply
being written, 10 messages a minute and 200 an hour, 60 other requests a
minute, 30 pictures and 20 MB an hour, 12 handshakes a minute. Across the
house: 16 phone connections, 60 handshakes a minute, and past that a
reserve of 16 a minute for phones that haven't connected in the last
minute, so one busy phone can't lock a quiet one out. A handshake is
counted only once the Noise check says which current phone sent it: a
lost or removed phone, or any key not on the list, is refused without
using up anything a current phone needs. 12 MiB of pictures may be
received at once. A connection that says nothing for two minutes is closed, and so
is one whose request in pieces, or whose picture, isn't finished within
two minutes. The listener's container is capped at 192 MB of memory.

**Taking it away.** The phone turning it off (at home, or from away with
`away.leave`, which the core answers itself and which only ever removes
the phone that proved its key on that connection), an admin's **Remove**,
"Chat from away" off, the internet answer "never", marking the device a
shared screen, the device losing the key it enrolled with, or **changing
the household token** each stop the phone. The dashboard's chat code
refuses its next request at once (it checks on every request); the
listener's phone list is rewritten as soon as the core hears of the
change (each of these tells it), and at the latest within 30 seconds by
the core's own check, so the phone's next handshake is refused and an
open connection is closed within seconds of that (the listener checks its
list every two seconds and on every message).

**Changing the household token cuts off every phone's away chat.** It is
the lost-phone step (see "Device tier (the household token)", above): an enrolment
counts only if it was made after the token last changed, so a lost phone
that still holds its away keys can't chat from away either. Every other
phone sets away chat up again at home, with the new token, as it already
has to for everything else.

**Messages that haven't reached the house (Android).** So that a note
isn't lost when the phone's system closes the app, a message sent from
away is kept on the phone until the house says it has it: its words, a
picture if it had one, and which house and chat it was for. It is sealed
under an Android Keystore key of its own, in the app's private files,
which no backup or device-to-device transfer includes (the same
protection as the away keys). At most 50 messages and 5 pictures are
kept, each for 7 days; Delete removes one sooner. Forgetting the house,
"forget the token", turning chat from away off on the phone and "not me"
wipe them. Revoking the phone at the house wipes them **when the phone
hears it**: an open connection is told "revoked", but a phone that wasn't
connected only finds the house silent, and keeps them (unsendable through a
house that refuses it) until the 7 days are up or one of the above. A kept
message is shown and sent only while the phone still has the same pinned
identity for that house; otherwise it is dropped. A kept message is **never
sent by itself**: after the app was closed it shows as not sent until the
person taps **Send now**, and it goes with the id it first had, so the
house stores it once (the house remembers ids for 24 hours; after that the
phone warns that it may already be in the chat). Nothing from it is logged.

**Messages that haven't reached the house (iPhone).** A message sent from
away is kept on the phone until the house says it has it, sealed
(AES-256-GCM) under a key of its own in the Keychain, in the class of the
away keys (this phone only, never synchronised), in the app's private
storage, which is left out of every backup. Each is kept for the house and
chat it was for; at most 50 messages and 5 pictures are kept, each for 7
days. A kept message is **never sent by itself**: it shows as not sent,
after the app was closed too, until the person taps **Send now** (or **Send
all**), and it goes with the id it first had. At home the chat list shows the
same "not sent" line; opening it reaches the house the way chat from
away does (over Tor, not the home network), so the id and the house's
24-hour memory of it still apply, and nothing is sent by opening it. Tor
runs at home only while that screen is open, and only for the house it
was opened for. After 23 hours it says "May
already be in the chat", and **Send all** leaves it out. A kept message is
removed when the person deletes it, when the house answers that chat is
off, and when the house is forgotten, chat from away is turned off **on this
phone**, the phone is unpaired or its access is removed or the token
changes, the person starts over, or the phone changes hands ("not me"); a
changed identity for the house drops them too. Turning chat from away off
at the house, or an admin signing out, doesn't remove them. A revoke made
while the app was closed takes effect only when the phone next hears of it:
until then they stay until they expire. If the phone is locked when a
message is sent, it is still sent, but it may say "not kept". Nothing from a
message is logged.

**Logs.** Nothing from a message's text or a picture is logged, by the
listener, the core or the dashboard process: device ids, request kinds and
error codes only.

**What it doesn't protect against.** The phone holds the keys: a phone
someone else has unlocked can chat as its owner until it is removed. Tor
hides where the phone and the house are from each other and from the
network in between, not from a phone that is already enrolled.

## Friend Houses (house to house, off by default)

Messages and shared lists with friends’ houses, house to house, with no
company server in between
(`domovoi/friend_houses/`). It is **off** until an admin turns it on
(Settings, `friend_houses_enabled`). While it's off, nothing runs and
nothing connects: no keys are made, no image is built, no daemon starts.

**How houses reach each other.** Each house runs C tor in two containers
the core builds itself, from one image (docs/CONTAINER_GUARD.md): the
**serving** Tor (`domovoi-tor`) runs this house's onions and has no SOCKS
port at all, and the **client** Tor (`domovoi-fh-torclient`) dials friends
through its SOCKS socket with the keys this house holds for their onions,
and runs no onion of its own (1.6.0, R8M-STRANGER-2). A house is
an onion service with client authorization: only its friends hold a key
that lets them find it at all. The Tor network carries the connection, so
neither house learns the other's IP address and no Coders Farm server is
involved. A determined former friend can still narrow down which Tor guard
a house uses over time, so "friends never see your IP" is a strong claim
about the network, not an absolute one. The container's only openings are
unix sockets in a folder it shares with the core: no control port and no
TCP port, so nothing else on the box or the LAN can use it as a proxy.
The internet answer "never" **stops the container**, not just Domovoi's
calls. The container has no restart policy, so Docker can't bring it back
by itself (after a reboot, say) with an old answer: only the core starts
it, with the settings in force at that moment. A Tor that crashes is
started again by the core within a minute, unless the answer is now
"never" or Friend Houses is off; after 5 crashes in 10 minutes the core
stops trying and the Friend Houses page says so.
The installer also fences the container's network off with firewall rules,
so it can reach the internet but not this server's own ports or the rest of
the home network (docs/LINUX_HOST.md, "Friend Houses' firewall"). The
Friend Houses page warns while those rules are missing.

**Who can connect.** Tor's client authorization decides who can find the
house; it doesn't prove who is calling, and a removed friend can keep
reaching the onion for minutes. So every connection also runs a Noise
handshake bound to both houses' keys, and the house checks the caller
against its **current** friend list before reading anything else, and
again on every frame, so a friend removed or blocked mid-connection is cut
off at its next one. Tor's SOCKS port reaches onion addresses only.

**The listener is walled off.** The code that reads what other houses
send (the inbound listener) runs in a container of its own, `domovoi-fh-listener`, built by
the core like the Tor image (`domovoi/Dockerfile.fh-listener`: the same
pinned Debian base, Debian's Python and cryptography, and only the
listener's own modules). The container has **no network at all**, a
read-only root, no capabilities, no new privileges, no variables from the
core's environment and no logs kept by Docker. It sees three things: a
reduced key file and the listener's files (the friend list, this house's
hello, the open friend files), both read-only, and the folder its two sockets
live in, which holds nothing else. The serving Tor resolves those sockets
in its own view, and that view holds no SOCKS socket and no control port;
the client Tor, which has the SOCKS socket and the friends' keys, never
mounts the listener's folder. So nothing the listener can place there, a
link included, leads a Tor to a way out (R8M-STRANGER-2). So a
defect in the listener can't read the database, the settings or the
house's files, can't change who is a friend, and can't reach the network:
the most it can do is say something false to the core over its pipe, and
the core checks every event again before acting on it. The container ends
with the core, and the guard pins its image (docs/CONTAINER_GUARD.md).
What a defect there could still read is the house's session key and
public key, which the listener needs to answer the handshake, and one
secret per open friend file (the core derives each from the house key and
lists it in the file's entry): the key file the container is given has
neither the house's signing seed nor its ML-DSA seed, so a taken-over
listener can't sign anything as this house. It shares the kernel with the
rest of the server, like any container. The core also doesn't take the
listener's word for what ends a friendship or uses up a friend file: a
`request` event naming a house that is already a friend only lists the
request beside the friend, and the admin's accept replaces the old
friendship.

What the listener parses is small and bounded. Most frames have a fixed
size and layout. Since 1.5.0 two don't: a friend's `CAPS` (at most 1,059
bytes, checked to the exact length) and a plugin mail envelope (at most
about 16.5 KiB). Of a plugin mail the listener reads only the kind and the
app's name, to sort it and to check it against the friend's allowed apps,
then checks the signature; **the payload stays opaque there**, because the
listener holds the house keys. Payloads are decoded only in the plugin's
decode-only container, one per friend.

**Plugin mail ("apps with friends", 1.5.0).** Two houses' copies of one
plugin exchange mail, and only with friends an admin turned **"Apps with
this friend"** on for, and per friend only the plugins allowed for it. A
plugin installed later with the permission (or upgraded to gain it) is
allowed for nobody until an admin confirms it. Turning the toggle on is
announced like a new friend, and its text says the friend's house will see
which of these apps this house has.

Plugin mail is its own envelope kind on its own path, and **it never
reaches people's messages**: the listener sorts it by kind before spending
any budget and sends it to the core as a separate event; the core puts it
on a lane of its own (64 waiting, 2 workers, apart from the 24 events
above), and the core's message code accepts text and list changes only.
The lane re-checks everything (friend, toggle, app allowed and installed,
epoch and sequence, quotas) and stores the mail; **an acknowledgement
means the mail is committed here**. No plugin code and no decoding runs in
the lane: mail is decoded later, only in that plugin's decode-only
container for that friend, and the plugin gets core's own checked value
with **every piece of text as `FriendText`**, on every delivery.

- **Replays.** Each (friend, app) has a sequence number inside the signed
  envelope and a high-water mark here that outlives deleted mail: a mail
  at or below the mark is acknowledged and dropped, so a resend or a
  replay never reaches the plugin twice. The friend's sending epoch must
  match the connection's, and the last 16 epochs a friend left behind are
  never accepted again. The sending side can't go backwards either: a
  sequence number is at least the clock in milliseconds, and the core
  writes a fresh restore marker at every start, so a database restored
  from a backup starts a new epoch instead of having its mail dropped as
  replays.
- **Quotas and expiry.** Inbox and outbox each hold at most 125 mails or
  1 MiB per (friend, app), 1,000 or 8 MiB per app and 4,000 or 32 MiB for
  the house; every (friend, app) keeps 16 mails / 128 KiB the totals can't
  take, so friends who are offline for days can't fill an app for
  everyone. Mail lives at most 3 days (the sender's choice, sent as the
  time left) and is deleted when it expires.
- **One friend can't break an app for the others.** Each (friend, app)
  has a breaker kept in the database: a decoder fault while that friend's
  own request was in flight, a reply that fails the core's re-check, or a
  plugin handler that raises or runs past 10 seconds (also one that
  returns but whose own steps held the core longer than that, counted
  step by step so time something else held the core isn't charged to
  it) weighs 1; a sequence number above 2^53 is refused unstored and
  counted as a refusal; three in an
  hour pause that friend's mail to that app for an hour, doubling up to a
  day; 150 refusals of malformed mail in an hour pause it for an hour (the
  two houses may run different versions). A mail that faults twice is
  deleted. **Mail is marked as being worked on before the decoder or the
  plugin's handler sees it**, so a mail whose handler takes the whole core
  down is found at the next start, charged 3 (the pause starts at once,
  and the notice says Domovoi restarted) and deleted the second time:
  never a restart loop. A container that fails before it is ready, dies
  while idle, or dies with others at once (Docker restarting) charges
  nobody. The admin sees each pause on the Friend Houses page and can
  resume it or turn apps off with that friend; it is logged, never spoken.
- **Closing.** Turning the toggle off, revoking an app, disabling or
  uninstalling the plugin (or an upgrade that drops the permission),
  removing or blocking the friend each delete that app's queued and stored
  mail in one transaction, cancel a running handler and close the
  connection; the listener's friend list is rewritten at once by its only
  writer, which reads the database under its own lock. Going dark ("never")
  or turning Friend Houses off stops every sender (each closes its own
  connection) and keeps queued mail until it expires.
- **What a friend learns.** A house tells a friend which apps it may mail
  in a `CAPS` frame: a protocol number and the apps' names, never their
  versions, and only to friends with "Apps with this friend" on, so other
  friends don't learn that the house runs 1.5.0; turning it off sends one
  empty `CAPS`. The listener takes at most one `CAPS` per connection, only
  from a current friend, and passes a changed one to the core at once
  (repeats within 12 an hour). A house before 1.5.0 closes the connection
  on `CAPS`; it is recorded as "older" only after two closes 5+ minutes
  apart, never as offline, and people's messages work as before. A friend
  refused plugin mail learns only a reason (full, not allowed, rate,
  unavailable) and a wait; a wait caused by this house's overall budgets
  is a fixed minute, so it says nothing about other friends. One
  "not allowed" deletes only that mail; the rest waits until the friend's
  `CAPS` confirms it. A friend that sends 16 mails for unlisted apps on one
  connection is disconnected.
- **Sending.** One mail at a time per friend, on one held connection (at
  most 8 held for the house, 30 connects an hour per friend), with fixed
  deadlines (an answer 30 seconds, a connection idle 110 seconds) and
  backoffs that only an acknowledgement resets; the sending budgets match
  the receiving ones and are kept in the database, so a restart refills
  nothing. A plugin can't send to a friend it isn't allowed with.
- **What a plugin sees of a friend.** `friends()` lists only the friends
  with "Apps with this friend" on and that plugin allowed, each by an id
  the core derives for that plugin alone (HMAC under a key derived with
  HKDF from the house's signing key, never the signing key itself), so two
  plugins can't compare notes about this house's friends; the id never
  leaves the server. A friend's name reaches the plugin as `FriendText`.
  The list is empty while Friend Houses is off or dark.
- **Open routes can't reach friends.** `friends()`, `send_mail` and
  `send_image` refuse a call made while serving a plugin route that asked
  for no credential (an `@open_endpoint`, or a GET that is neither
  `@device_endpoint` nor behind the admin check): the route gate records
  the tier each request came in on, and the calls read it. Voice turns,
  workers and mail handlers aren't routes and aren't affected.
- **Images.** A plugin may send a picture (`send_image`): a short label
  and the image bytes, at most 16 KiB together. The receiving house never
  lets its plugin or its plugin's decoder touch those bytes: the core's
  image helper in that friend's decode-only container opens them (PNG,
  JPEG or WebP, 4 megapixels at most by the header, first frame) and
  answers raw pixels at most 768 a side, which the core checks and writes
  as its own PNG (no metadata, colour profile or text can exist in it),
  kept with the mail until the plugin's handler has it, and counted in the
  inbox quota. A plugin gets images only if it asked for them; otherwise
  an image is refused like malformed mail. A pixel count that doesn't
  match weighs 1 on the friend's breaker.
- **Friend words in what a room says (M5).** For a plugin holding the
  `friend_houses` permission, every reply its voice handlers give is
  filtered before a room says it, exactly like a friend's message read
  aloud: whole wake phrases are taken out and the line is cut at 400
  characters. The chat history,
  the conversation log and the chat model (in a conversation) keep
  "[text from a friend house]" instead, unless the plugin gives its own
  history line (`friend_reply` does, with the friend's words stood in
  for). The plugin's `sdk.speech` lines get the same filter and cap.

**Limits that keep one house from swamping this one.** A friend can send
at most 30 messages in any 5 minutes and 300 an hour (text and list changes
only: plugin mail never spends it; over either, a message is refused and the
friend's house keeps it and sends it again later); plugin mail has budgets of its own, each a sustained rate
plus a burst: 2,400 an hour per friend and app (burst 120), 3,600 an hour
per friend over all its apps (180), 16 MiB an hour per friend (1 MiB),
7,200 an hour for the whole house (360), and 64 MiB an hour of it
(4 MiB); mail for an app the friend isn't allowed is refused before any
budget is spent; connects, "I'm back" and
accepts are capped at 120 an hour per house, and one accept ends its connection; friend
requests have their own 8 connection slots and only a request naming an
open friend file counts toward that file's 20 an hour; frames that ask
nothing (a pong not asked for, "I'm back" again) are capped per
connection; the handshake must finish
within 20 seconds. The core handles at most 24 events from the listener
at once and drops the rest (the other house simply tries again). A
friend's offered lists (5 waiting at most), the changes waiting on an
offer (2,000) and the items a shared list remembers (5,000) are capped
too.

**Friend files are bearer secrets.** A friend file (one line,
`domovoi-friend:1:…`) lets whoever holds it ask to be a friend, **once**,
until it expires (1–30 days). Nothing happens unless an admin here
accepts. While any file is unused, the house runs a second, open onion
service for requests (the pairing address), rate-limited and answering
only for open files; it is deleted, and a new address made for the next
file, as soon as none is left. That address is open by design, so it can
be flooded: at most 4 callers wait to name a file, and a fifth closes the
oldest, so someone who knows the address (it is in every friend file made
while it lives) and opens connections faster than a real asker's first
message can arrive keeps real requests out for as long as they keep at it.
Nothing is stored or shown, and the asking house simply tries again
(R8M-STRANGER-6); an open service with no proof-of-work can't fully avoid
it. The file's secret isn't stored: it is
derived from the house key when needed, so a database dump can't be used
to answer a file. Making, listing and cancelling files, and everything that changes who is
trusted or what the house does (accepting, alert levels, marking a code
as verified, renaming or removing a friend, sharing lists, deleting or
exporting a conversation) is admin security tier, reads included. What
makes sense with friends the house already has is open to every household
phone (the household token): reading the house inbox, sending a message,
marking a conversation read, and seeing the friend list and the shared
lists. The friend list includes each friend's 4-digit code: it is a value
to compare, not a secret (a code read here can't make a swapped friend
file match), and only an admin can mark it verified.

**The 6-digit code.** Both houses compute the same 6-digit code from
random values each side committed to before seeing the other's (the
asking house commits to its house key too, so it can't generate keys
until the code comes out the way it wants), so
someone who swapped a friend file in transit can't make the codes match
except by a 1-in-1,000,000 chance per try, and the tries are limited by
the 20 requests an hour above and by the file's expiry. A request broken
off after the two houses' random values are out counts as a try: the
inviting house closes the friend file after three (runs in parallel
included: each holds a try until it ends; the core keeps each file's count
in its database and lists it for the listener, so a listener restart
doesn't give the tries back), and the asking house
stops retrying on its own after one and says so (withdraw and import the
file again, or ask for a new one). Comparing codes
(by phone, in person) is optional; a friend shows "Not verified" until
someone does. The code was 4 digits before 1.5.0; friends made then keep
the 4-digit code they were shown.

**Pairing versions, and no way back to 4 digits.** The 6-digit code
belongs to pairing version 2 (1.5.0). The version is a byte inside the
friend file, under the inviting house's signature, and it is bound into
the request's handshake (its own preface, and a Noise prologue and code
context of its own, so a v2 handshake hash or code can't be mixed with a
v1 one). A house from 1.5.0 on asks only with a version-2 file and answers
only version-2 requests; it doesn't speak version 1 at all, in either
role. So there is nothing to negotiate down to: a house, or someone in
the middle, that claims to be older gets no answer and no code, and a
file relabelled as version 1 fails its signature. With an older house:

- importing an older house's friend file is refused at once with "Your
  friend's Domovoi needs updating to add friends." (a request imported
  before this house updated shows the same message and isn't retried);
- an older house importing a new friend file is told by its own Domovoi
  that the file "is from a newer Domovoi";
- friends made before either house updated are unaffected: only the
  making of new friends changed, and the friend-to-friend connection
  (messages, presence, lists) is the same protocol as before.

**Every new friend is announced** aloud in the rooms and logged, and so
is every list shared with a friend, so a friend added without the
household knowing (for example by someone on the LAN who captured an
admin sign-in) doesn't go unnoticed. During the house's quiet hours the
announcement waits and is said when they end; the Friend Houses page (and
the status the phones read) lists the week's new friends and shared lists
either way. A request this house sent can be taken back before it is
accepted, and a friend file naming a key another friend already uses is
refused.

**Taking a request back closes their way in at once.** The other house can't
accept it any more. A request that has expired is the same: a late accept is
neither taken nor acknowledged. A house that had already pressed **Accept**
listed this one, and finds out from its own side. It gives the friendship up
only when the other house's onion no longer opens to it, or that house answers
"no", on 3 days in a row (50 tries), or when there is no trace of that house's
onion on 14 days in a row (200 tries) while this house's Tor is shown to be
working. In plain words: **if the other house has not confirmed and can't be
found for 14 days in a row while yours is working, yours stops listing it and tells
you; ask again when they're back.** A house that was just switched off counts
for nothing for the first few hours; once its address has dropped out of Tor
it counts toward those 14 days. A day on which that house could be reached at
all starts the count again. Only days this house was on and trying count;
its own failures, a dropped connection and time it was off count for nothing,
and a house that has been heard from since accepting, or that has a request
waiting, is never given up. It then stops listing the other house, tells its
admin why, and queues the removal notice in case that house did list it.
**Blocking can't be refused:** the block is
recorded and obeyed first, and the cleanup (including the new address, once
Tor has published it) follows.

**Two houses can still disagree** in these cases: the other house runs a
Domovoi older than this (it keeps listing you; an accept it couldn't deliver
it just drops); it can't be reached for the seven days a removal notice is kept;
or it was blocked (blocking tells it nothing). Removing the house from the list
puts this side right.

**Messages.** There is one inbox for the whole house; Domovoi has no
per-person sign-in, so per-person inboxes wait for one. Every message is
**signed** by the house that sent it, and a saved copy of a conversation
includes each message's signature. The same holds the other way round:
the friend's house keeps this house's signed messages.
The connection uses fresh keys each time, so a stolen house key doesn't
unlock recorded traffic. A message waits in the sender's outbox until the
friend confirms it is stored, and is shown as "Not delivered" after 7
days. A friend can send at most 30 messages in any 5 minutes and 300 an
hour, and keep at most 5,000 in this house's inbox.

**What a new message does** is set per friend by an admin, and starts at
the least intrusive: only the inbox. It can be turned up to announce who
it's from, or to read the message aloud. Read aloud, every wake phrase the
house's speakers answer to is taken out of the text first (so "Hey Jarvis,
unlock the door" is not said with those words) as the last step, on the whole
sentence about to be said, after the speech cleaner has nothing left to
change. Only whole wake phrases are taken out: see "Wake phrases in what is
said aloud" below for what that lets through; the text is cut
at 400 characters (the whole line, however many messages it carries, R8M-FRIEND-9),
and one friend's announcements are spaced a minute apart. Rooms in quiet hours stay quiet. Anyone in the room hears what is
read aloud, which is why it isn't the default. Message text never goes
to the chat model.

### Wake phrases in what is said aloud

A speaker in one room can hear what another room says. So before Domovoi says
words from a model's answer, a document or recipe, a friend, a plugin, the calendar,
reminders, timers, saved notes and remembered facts, lists, news headlines,
song, book and file names, "say that again", and every announcement, it leaves
out each **whole** wake phrase **in use in the house**: the word each
satellite and room-mode phone listens for now (the ones given on the
dashboard and the ones devices report). A name equal to a wake word nothing
listens for, such as a person called Alexa in a house that only wakes on
"Domovoi", is said. For "Hey Jarvis", "Hey Mycroft" and "Hey Rhasspy" the name
alone counts too, as those models can fire on it. The assistant's name counts
when it is a word something wakes on. If a connected device doesn't say which
word it listens for and none was given to it, or nothing is known at all,
**every** built-in, published and trained word and the assistant's name are
left out; if the list can't be read, or hasn't been read in time, the last one
read is used. A spoken turn never waits for that read, and announcements made
by code use the last list, so just after a wake word changes one line may still
say the new one.

The filter is on by default: every spoken reply and announcement goes through
it unless the code says the line is the house's own. Not filtered: the
greetings an admin types for the house to say on waking; the answer to "what's
your wake word"; spoken Wi-Fi details
(a password with a word missing is wrong); and what a chat only shows on screen.
The help, about-this-house, music, printing, home-server, media-search and voice replies
keep the assistant's name, a song title holding it included, as do a few fixed
lines elsewhere (a phone being told a setting belongs to the room device, the
notes about a news article that couldn't be read, a model still waiting).

- A whole phrase is its words, in order, each a whole word: any capitals and
  any punctuation or spacing between them ("Hey, JARVIS!", "hey-jarvis",
  "heyjarvis").
- A wake word inside a longer word stays ("Alexandra").
- A shorter form counts only when it is a phrase of its own. "Jarvis",
  "Domovoi", "Domo", "Alexa", "Mycroft" and "Rhasspy" are; a trained "Hey
  Biscuit" leaves "Biscuit" alone.
- The assistant's name is left out as you wrote it when it has three or more
  characters made of letters, digits, spaces and `. ' ’ - _`. A name written
  with vowel signs or other combining marks (most Hindi or Thai names, say),
  or shorter than three characters, is **not** filtered. A name holding other
  symbols is matched only by its a to z letters run together (three or more).
  Whatever the name, its a to z letters run together (three or more) are left
  out too, so an assistant called "Renée" also removes "Rene".
- A word broken by two or more invisible joiners in a row may be read as two.
- A trained word is matched as its phrase is written in Settings and, if you
  respelled that for the training voices ("hey ko lin"), as its name too
  ("Hey Colin"), when the name reads as a spelling of that phrase. A plain
  label ("Kitchen"), or a piece of the phrase ("Alex" for "alexa"), is not cut
  out. A phrase starting with "hey" (or "hi", "hello", "ok") takes a name
  starting the same way; there a label that happens to look like the rest
  ("Hey Kevin" for "hey ko lin") is taken too, and only that whole name is
  left out. A respelling that looks very unlike the name ("neev"
  for "Niamh") is not matched by it, and then only the phrase is left out.
- A saved name that is exactly a wake word in use is left out too: where a
  room wakes on "Hey Jarvis", a dog called Jarvis is not named aloud.
- **Near spellings, sound-alikes and look-alike letters from other alphabets
  are said** ("Alex", "jarvice", "a lexa"),
  so that real names are never dropped. This is therefore not proof against a
  model, a calendar feed or a friend who tries to get a wake word said: it
  helps against slips. A speaker might still wake on a near spelling.
- A wake word glued to more characters ("Alexa2", "AlexaPlay") is also left in.
  Whether the voice then says "alexa" clearly depends on the speech engine;
  these are cases for the planned test with synthesized speech.

Removing a friend keeps the conversation, marked "no longer a friend", so
it can be read or exported before it is deleted.

**Removing tells the other house (1.6.0).** In the same step as the removal,
this house queues the friend one signed notice (an envelope of its own
kind, signed under its own context, with no content but its version): the
other house learns only that this house removed it, and when (it already
knows who this house is). It drops the friendship on its side and shows
"<house> removed you as a friend"; messages, shared photos and files that
already arrived stay at both houses, and shares still on their way end (here
with the removal, there when the notice arrives). The
notice is sent at once; an offline friend gets it when it comes back: it is tried again, at most every six hours, for seven days, during
which this house keeps only what reaching that one house takes (its keys,
Tor's client key for its onion, how it accepts calls, and the signed
notice), never a way for it to reach this house. Only a house that said it
reads the notice gets it (each house says so to its friends whatever is
turned on); an older house is never sent it (it couldn't read it) and sees
no error. A notice from a house that isn't a
current friend, one for an earlier friendship with the same house, or one
that arrives again, changes nothing: each notice names the friendship it
ends. A friend removed in the friendship's first moments, before its house
said it reads the notice, keeps a way to call this house for at most 24
hours, for saying that only (nothing else it sends is taken), so the
notice can follow; after 24 hours the notice is dropped and that way in
closes. **Blocking
sends nothing.**

**Blocking** is removing, plus three things. The house's key is kept on a
blocked list, and anything signed by it is refused: it can't ask to be a
friend again with a new file, and this house won't send it a request. By
default this house also **moves to a new address** (a fresh onion key) and
tells its remaining friends the new one, each in a signed statement on its
next connection; a friend that was offline is told when it is next reached.
So the blocked house no longer knows where this one is, even if it kept a
copy of a reach key. Blocking can delete the conversation too; by default
it is kept. Unblocking only lifts the refusal: the house is not a friend
again until it asks with a new friend file and an admin accepts.

**Presence.** Friends show as "Online" when this house has heard from them
in the last 15 minutes, and otherwise "Last seen" with a time. It says only
that the other house is running and reachable, never who is home. Since
1.6.0 the house checks only its **close friends** (up to 8, picked by an
admin): every 10 minutes for any it hasn't heard from. Other friends are
never checked on a timer; the house connects to one only to send something,
to tell it a new address, or once when someone opens its card (at most once
every 10 minutes). So fewer friends learn when this house is on, and its
Tor connection does far less work. When the house starts it tells only its
close friends it's back (and friends it has something waiting for), four at
a time. A check is the same kind of call a message makes, so a friend
learns no more than it already could by sending one.

**42 friends unless an admin chooses more.** Friend Houses is for friends and
family. The house's friends-only Tor address admits only
friends: each friend's key is listed, encrypted, in the address's published
descriptor, and Tor limits a descriptor's size. Measured on the real Tor
network, 368 friends fit on one address with Tor's default 3 introduction
points (fewer with more); at 369 Tor stops publishing the descriptor and no
friend can reach the house at all. So one address never holds more than 64
friends, whatever the household's limit is. A test keeps the friends' address
at Tor's default introduction points, since more would lower that room.

The household's limit counts friends, requests sent and friend files not used
yet; adding one more is refused, and a house asking to be friends is told the
house is full. The default is 42. Only an admin can change it (Settings →
Household → Friend Houses → This house), never below what the house already
has. Above 64 the admin must confirm a warning (more than one hidden address,
slower start-up and reaching friends). Above 150, the previous limit, a second
confirmation with a ticked box is needed. No house that large has been run:
what was measured is 150 friends' keys on one address (and the ceiling of 368
on one address), not a house with 150 friends or three addresses of 64. The
code can make at most 1,000 addresses, so 63,936 is the most it can hold. An update never removes a friend: a house with more than
42 gets its own number as its limit, and its addresses don't change.

**Several hidden addresses, 64 friends each.** To spread that limit, a house
keeps its friends over several friends-only addresses of its own ("shards"),
64 friends each, each with its own key and its own list of friends' keys. The
first is the house's address from before; another is made only when every
earlier one is full (so a house reaches a second address only past 64
friends). A friend's key sits on its own address (and,
while it is being moved, on the one it is leaving too), and a friend is only
ever told the address this house wants it on: no connection carries the
signed statement of an address the friend is not meant to use, whichever
address's socket it called on. **A friend's new address is a claim until this
house has reached the friend there** (R8M-FRIEND-2, -5, -6): a signed statement
naming another address is held, this house calls that address itself, and only
a session there that proves the friend (its own key) makes it the friend's
address; until then the old one stays in use, whether or not the named address
belongs to another friend, so what a friend can see after naming an address
does not depend on this house's other friends, and a friend cannot hold an
address that is another house's. A friend may have one new address looked at
an hour (each one costs a Tor key file and a reload), and an address that is
not a valid onion key is never written to Tor's key folder. An accept that
names another friend's address is answered "not stored", so the accepting
house keeps trying and its page shows the friendship isn't made yet. Nothing
on the wire changes, so friends on any earlier version see an ordinary
address. Each address's key is in the whole-house backup; if one comes back
missing after a restore, its friends are told the new address and the Friend
Houses page says so. Admins can see the addresses, shut by default, under
"Advanced" at the bottom of the page; nobody else is shown them. A house that
has more friends on one address than it holds moves the extra ones, a few at a
time and only on the house's own decision. The friend is told the new
address only two minutes after the reload that included its key (a time, not
a check: the house knows the signal was delivered, not that Tor serves the
key yet). Its key is on both addresses until it has called in on the new one,
or for seven days after it was told, and then comes off the old one. A friend
that was never told is put back on its old address after seven days, and is
not picked again for seven days.

**By voice.** "Any messages?" says how many are new and from which friend
houses, never the text. "Read my messages" reads them aloud (five at a
time, wake phrases taken out as above), only when asked. "Message the
Smiths …" (or "tell the Smiths …" when AI features are on) reads the
message back and sends it only on "yes", within two minutes. Neither a
friend's message nor a friend's name goes to the chat model: the session's
history keeps a stand-in ("I read 2 friend house messages aloud"), and
"double check that" declines a reply that was read out from a friend house
or a shared list. The same holds in a chat on the phone or the dashboard
(the chat mic, a typed "read my messages", away chat): the reply's row
shows the person the words, and is marked as words from outside the house,
so the chat model's history (and a chat's title) gets the stand-in, or
"[a message from outside the house was read out]", never the words. News
headlines, what's playing (a song's tags, a station's title), a book's or
episode's title, a document read out, the calendar's events and a
plugin's reply are kept from the chat model the same way.
In a chat that holds such a row, a page read or a lookup the chat model
proposes always shows its permission card first, even for a site already
allowed.

**Shared lists.** An admin can share a household list with a friend house.
Anyone in the household (the household token or an admin) can then use
it, accept or decline a list a friend offers, and stop sharing; making
and removing friends stays with the admin.
Each house keeps its own copy in its own Lists, and the two exchange
signed changes (items added, edited, ticked off, removed; not its order
or who in the house did what). The list's name goes with the first change,
as the title the friend sees on the offer. A friend's changes can
only touch the one list its share is linked to here. A list a friend
offers waits for someone in the household to accept it, and declining
tells nobody. Text a
friend adds to a list is cleaned, cut at 200 characters, and has every
wake phrase taken out before it is stored (off the core's event loop, and
for at most 12,000 characters of one friend's batch; R8M-FRIEND-3), because the Lists voice
handler reads items aloud. Either house can stop sharing at any time;
both keep their copy.

**What's stored, and where.**

- The house's keys: a file in `~/.domovoi/friend-houses/`, mode 0600,
  never in Postgres (so the update unit's database dump never holds them).
  Losing it means friending everyone again.
- Friends, friend files, requests, messages and shared-list changes: Postgres (`friend_houses_*`). A key
  this house gives a friend to reach it, and a friend file it is still
  trying to send, are kept only until delivered.
- Encryption is **between houses**, not end to end between people: the
  admins and the software of both houses can read what's stored there.

### Photos between friend houses (1.6.0)

A household album, or a few selected photos, can be shared with a friend
house over fast transfer. What protects each side:

* **Only pixels and a date leave.** The sending house rebuilds each photo
  from its pixels (orientation applied, colour converted, the ICC profile
  dropped) and writes exactly one detail into the new file: the date taken,
  to the minute, as a UTC time (the time zone the camera was set to, which
  can show where a photo was taken, is read to find the moment and never
  kept or sent; R8M-FRIEND-8). GPS and every location field, camera make, model and
  serial numbers, maker notes, the embedded thumbnail (which can show the
  uncropped original), XMP (face names, edit history), IPTC, text chunks,
  comments and the file name never travel. Tests feed photos carrying each
  of these and read the output with our own parser.
* **Photo ids** are `HMAC(house secret, friend's house key, SHA-256 of the
  original, resize flag)`, cut to 16 bytes: stable for one friend (so a
  photo isn't sent twice), different for every friend (two friends can't
  compare ids), and never the original's hash.
* **The offer** is a small signed envelope over Tor, under its own signing
  context (`domovoi-fh-share-v1`), charged to fast transfer's signalling
  budget, never people's messages'. It names the sender as their house
  names them ("<person> at <friend>"): the house signs it, not the person.
  The photos move only over fast transfer, never over Tor.
* **Who:** a linked adult or an admin shares and sends; children, shared
  screens and unlinked browsers never. With face recognition on, a photo
  showing someone marked as a child waits for an admin's OK, and so does a
  photo the face check has not scanned yet (no face rows is not the same as
  no faces). In a shared album such a photo is left out of the offer until
  it has been scanned, then goes if no child shows. A picture sent as a file,
  or inside a folder, goes through the same check (a picture is told the same
  way as when its location is cut out: by its name, else by what its first
  bytes say); one the house does not catalogue as a photo (in Documents or on
  a drive) cannot be checked, so it waits for an admin's OK too. Pictures
  inside an archive (a .zip file the person picks) are not looked at: the
  check sees the archive as one file. Adding photos to an album that is already
  shared with a friend house needs the same right as sharing (the "Only
  admins may share" setting, and the responsibility notice), and the record
  names the person who added them. A private album is shared only by its
  owner. The receiving house's admin allows each new
  sender once; then linked adults accept. Children can't accept.
* **Passing on:** a received photo, a "From <friend>" album or an album
  that follows a friend's has no send control, and the server refuses a
  request of only received photos (`409 received_item`) on every send
  path; an album holding received photos sends only the house's own. This
  is Domovoi not offering it, not a promise it can't happen: a person can
  "Make my own copy", and anyone can photograph a screen. Each send sheet
  says the friend can make their own copy of anything sent.
* **Arriving:** core checks the share's index against the signed offer
  (and every item's size in it against the size in the offer that was
  accepted: a different size, or an item the offer did not have, stops the
  share) and each finished file against the index, then decodes it only in a
  decode-only container (no network, read-only, no capabilities, a memory
  cap, a time limit per photo, the 40-megapixel cap checked from the header
  before anything is decoded) in one of two fixed slots the container
  guard expects, running only the image the core built and recorded. Only
  raw pixels come out; core checks the
  buffer is exactly width × height × channels bytes and encodes the stored
  file itself, with the date from the signed offer when it is sane. Folder
  names that come from the friend (their name, their album's title) are
  cleaned like file names. Received photos' thumbnails and understanding
  run on this house's rebuilt file.
* **One way:** only the sharing house's album changes apply; a friend's add
  or remove for an album it doesn't own is refused and logged. A photo
  deleted here is never sent again, and the sender isn't told.
* **Faces** of received photos are grouped only among themselves, never
  named or suggested as one of this house's people (so they can't link to a
  child's rules by accident), are never sent anywhere, and are deleted with
  the photos or when the friendship ends.
* **Logged:** each share (direction, friend, purpose, sending person or the
  name the friend gave, counts, bytes, who accepted, declined or cancelled
  it and when, the signed offer) and its items (date-based name, type,
  size, final SHA-256, where it landed). Never internet addresses, keys,
  tokens or contents. Kept like Friend Houses history.
* **Speed:** the household's "use at most N Mbit/s" applies to the photos
  this house sends.
* **Staging:** prepared photos wait in the helper's outbox, which the
  helper mounts read-only (a test pins the mount options); partial files in its inbox are deleted when a
  share ends, expires (14 days without progress) or is cancelled.

### Files between friend houses (1.6.0)

Any file or folder in Files can be sent to a friend house over fast
transfer (⋮ "Send to a friend"; never from the Music, Videos or other
library pages). What protects each side:

* **Who:** the same people as photos: a linked adult or an admin sends;
  children, shared screens and unlinked browsers never. The route answers
  `404` while the feature is off for the caller, so it isn't discoverable.
* **What goes:** each file as it is, from a snapshot in the helper's
  read-only outbox (a hard link on the same disk, else a copy). A folder
  goes as one zip made by the house's own writer: links and devices are
  left out, and so are secret-shaped names (`.ssh`, `.env`, key files),
  counted on the sheet. JPEG, PNG and WebP go **without their location**
  by default (the GPS block is cut out of EXIF, XMP, IPTC and PNG text are
  dropped, the picture data is copied byte for byte); HEIC, camera RAW,
  TIFF and videos keep theirs, and the sheet says "Keeps its location"
  before anything is sent. The cleaner runs when the sheet is made, so a
  `.jpg` that is really something else says "Keeps its location"; a file
  the sheet promised to clean goes cleaned or not at all. A JPEG ends where
  its main picture ends: a second picture, a motion photo's video or a
  gain map after it (each can carry its own location) doesn't go. A
  folder's files are opened without following links at the moment they
  are zipped. File names travel (they are what the friend sees); folder
  paths and library names don't.
* **Program flags** (shown to both sides, the receiver's check counts):
  by name (`.exe .dll .bat .cmd .ps1 .vbs .js .jar .apk .msi .lnk .scr
  .com .sh .app .docm .xlsm .pptm .hta .wsf .reg .url .desktop .pkg .dmg
  .iso .img .vhd .xll .dotm .xltm .potm .ppam .xlam .one`), by content
  (MZ/PE, ELF, Mach-O thin and fat, `#!`), an Office file with macros
  (`vbaProject.bin`), a zip holding any of these (read through SafeZip,
  never unpacked); "Locked zip: can't be checked", "Can't be fully checked"
  (a zip inside, or a part Domovoi can't read), and "Old Office file: can't be checked" for `.doc
  .xls .ppt`. Flags inform; they don't block.
* **Receiving:** a share bigger than this house's limits, or one that
  would take the disk under its floor (5% or 10 GB) once the shares
  already accepted and not yet arrived are counted too, is refused before
  anyone sees it, and the sender is told why. The floor also holds while
  bytes arrive: the disk is looked at again as data comes in, and a share
  that would go under it pauses (its progress is kept) until there is room. Otherwise a card waits for a
  person: each item with its flags, where it lands, the free space after,
  and "Domovoi checks the size and the type, not what's inside". An admin
  can let a friend's files in without asking up to N GB a share (off by
  default), never for a flagged item or a sender not allowed yet. That
  decision is made before anything moves, on the names and on the flags
  the sender's house reports, so a locked zip, a zip inside a zip or a
  program under an innocent name can come in without asking; it is
  flagged by its content when it lands, and is never opened. Each
  finished file is re-hashed against the signed index, checked for
  programs again, named cleanly (no paths, device names, control or bidi
  characters, leading dots; at most 100 bytes; " (2)" on a clash) and
  moved into Documents → From <friend>, mode 0644: never executable,
  never opened.
* **The received mark** (`friend_received_files`) follows the file through
  Files' moves; a zip, an import or an extract made from a marked file is
  marked too; a Files write whose mark can't be written is undone (a move
  put back, a zip, import or extract removed), and an arriving file's
  mark is committed on its own before any of its bytes are at a path in a
  library (the file is written under a hidden name beside its place and
  renamed in whole; if anything fails the file and the mark both go), so
  no other part of the house can see the bytes before it can see the mark
  (R8M-FRIEND-1). Paths are compared in NFC and lower
  case, so a volume that ignores case or folds Unicode (a Mac's APFS, FAT,
  exFAT and NTFS drives) can't reach a marked file by another spelling. While a file is marked and its bytes are the friend's, the
  house's own readers stay away **wherever it is**: no thumbnail or video
  poster is made, the media catalogue leaves it out (no understanding, no
  faces), the music indexer doesn't read its tags, and reading aloud,
  printing, "Ask about this document", co-editing and the Documents
  editor's server-side parsers refuse it; the audiobook indexer doesn't
  read a received book. The web print route knows which Files file it
  prints only from what the page sends with the bytes: Files hides Print on
  a received file, and the route refuses one it is told about, but bytes
  sent without that note are printed like any upload. A person opens it in their own browser,
  under the inline allowlist, or downloads it. Only "Make my own copy" makes
  an unmarked copy. Photos received as photos (rebuilt from pixels here)
  are marked too, for sending on, but the house reads them like its own.
* **Nothing a friend sent renders on the dashboard's origin:** Files'
  download is always an attachment with `nosniff`, and now also with
  `Content-Security-Policy: sandbox` for any type the inline allowlist
  doesn't vouch for; Documents' and Images' raw serves use the allowlist.
  A test serves a received `.html`, `.svg` and `.xml` through each route
  and checks none renders inline.
* **Passing on** is a courtesy, not a lock, exactly as for photos: every
  send path leaves marked files out (`409 received_item` when only those
  were picked), and the sheet says the friend can make their own copy of
  anything sent.
* **Logged:** the share and its items (name, type, size, final SHA-256,
  flag, where it landed), as for photos. Never contents.

### Faster direct connections between friend houses (1.6.0)

"Fast transfer" lets two friend houses connect straight to each other over
the internet for bulk data (photos and files, from later 1.6.0 releases),
instead of through Tor, which is too slow for them
(`domovoi/friend_houses/direct*.py`, the helper in `domovoi/fh_direct/`).
It is **off** until an admin turns it on, and then off per friend until
an admin turns it on for that friend.

**What Tor still does, and what it doesn't.** Tor carries only the
coordination: small `DIRECT` frames on the existing friend session
(protocol 3), parsed in the listener's container (size, then header, then
type, then exact length) and again in core. Bulk data never goes over
Tor, and never falls back to it: when no direct link can be made, the page
says why and waits. There is no relay or hole-punch service of any kind,
no public directory, and nothing run by Coders Farm.

**What the friend learns.** A direct link needs each house to know the
other's internet address, which shows roughly where a house is and which
internet provider it uses. So, besides turning fast transfer on:

- an admin must accept a **data-use warning** first (a monthly data cap
  counts what is sent and received);
- for each friend, an admin must agree that **this friend's house may see
  this house's internet address**. Addresses are sent only when both houses
  have agreed, only inside the authenticated Tor session, and only for an
  attempt one of the two houses started. Taking the consent back stops new
  attempts at once and ends a live one.

`STATUS` frames tell a friend whether fast transfer is on for them, whether
consent is given, and what kind of router this house has (UPnP or not,
"keeps the port", carrier NAT): never an address.

**Who else learns the address.** To learn its own public address, the
helper asks two servers from an editable list (by default only
`stun.nextcloud.com` and `stun.freeswitch.org`, run by open-source projects;
no big-company servers), only when a Test or an attempt needs it. They see
this house's address and the time, nothing else. **Don't ask outside
servers** (off by default) stops that; Domovoi then uses only UPnP, a port
forward and a guess. Nobody else learns anything: no directory, no
announcement, and the helper sends UDP only to the router (UPnP/NAT-PMP,
SSDP on the home network), a STUN server during its lookup, and a friend's
addresses during a live attempt. Anything else is refused inside the
helper.

**The router.** With UPnP on (the default), the helper asks the router to
open one UDP port (6372 by default, changeable), only to this computer,
**only while a Test or a transfer runs**, with a one-hour lease as a
backstop, and removes it after (owner decision, 2026-12-02). Never TCP,
never a range. A port forward made by hand is never required.

If Domovoi or the helper stops suddenly, the lease closes that port within
an hour (on a router that honours leases), and the next start tries to remove
it sooner: the port is noted before the router is asked, and forgotten only
once the removal is confirmed, even if fast transfer has been turned off
since: the core then runs the helper for a few seconds, only to remove it,
with an image it has already built (nothing is built or downloaded, and
nothing runs under the internet answer "No").

What Domovoi removes is narrow: a UPnP mapping only when it leads to this
computer's same port **and** carries the name "Domovoi fast transfer", and
only while Domovoi's own helper holds that port. So another device's mapping
is never removed, nor is a port forward you made yourself, which stays until
you remove it in your router. Before opening the port Domovoi reads the
router's list: a port that leads to another device is not taken over, and one
you already forward to this computer is used as it is. (NAT-PMP has no list
and no names; its removal only ever touches this computer's own mapping.)

Some openings are therefore left to the lease:

- this computer's address on the home network changed before the removal
  (the old entry no longer looks like ours, and a new one can't take its
  place until it ends);
- another program, or a second house on this computer, holds the port;
- the router doesn't keep the mapping's name, or its list can't be read;
- fast transfer's port was changed before an old opening was removed.

A router that ignores leases keeps such an opening until you remove it in its
settings. Nothing of Domovoi's listens behind it once the helper stops or
moves.

**The socket.** Only the router mapping is limited to a Test or a transfer.
The helper's own UDP socket is bound on all interfaces from the moment fast
transfer is turned on until it is turned off (or the internet answer is
"No"), so a device on the home network can always send to that port in the
meantime; a packet that is not a probe with the right MAC, or a reply to a
question the helper asked, gets no answer.

**The direct link.** For each attempt each house makes a fresh key pair
and a random 32-byte token half, sent over Tor. The link is UDX (reliable
streams over UDP) with secret-stream on top (a Noise handshake, then
XChaCha20-Poly1305 on every byte). Each side refuses the link unless the
other's key is exactly the one sent over Tor for this attempt, and the
first message each side sends is an HMAC of both token halves over the
handshake hash. Hole-punch probes carry only a MAC'd attempt id and a
counter; a probe with a wrong MAC gets no answer at all, so to a scanner
the port looks closed, and an answer is never larger than the probe. At
most 16 address pairs and 4,000 probes per attempt; no "try harder" probe
spray (owner decision, 2026-12-02). The keys and tokens are forgotten when
the attempt ends.

**What arrives is checked.** Data moves in 1 MiB chunks, each hashed with
SHA-256 against a hash list whose own hash came over Tor; a damaged chunk
is asked for again, and three bad copies of one chunk (or 64 in a share)
end the share. Every chunk is compressed in transit, and decompression is
capped at the chunk's declared size. Daily limits (defaults: 20 GB a day
from each friend, 50 GB a day into the house, 50 GB a day out, of which one
friend may use at most half; an admin changes them; a friend that asks again
for a share already sent more than 10 times ends it, R8M-FRIEND-4) and at most one attempt per friend, four per house and 30 an
hour per friend bound what a friend can make this house do.
A sending house never has more than one chunk read and unsent per link,
whatever order a friend's requests arrive in; requests that pile up on a
link are held back by the transport's own window, and a friend that keeps
sending past a fixed backlog has its link ended.

**The helper's box.** `domovoi-fh-direct` is the only Domovoi container
with **host networking** (UPnP discovery is LAN multicast, and a Docker
bridge would rewrite the port). That is its biggest exposure, so it
otherwise has nothing: a non-root user, a read-only root, every capability
dropped, no new privileges, Docker's default seccomp, a 256 MB memory cap
with no swap, no database and no keys, and only its two staging folders
(the outbox read-only). Its JavaScript dependencies are pinned in a
lockfile with integrity hashes, every licence is permissive, and CI fails
if a package that carries a public directory or a relay ever enters the
tree. The house never runs npm: the release vendors the modules
(`domovoi-fh-direct-modules.tar`, made by the same script in CI and in the
release and listed in its SHA256SUMS), and a house uses that file only
when its SHA-256 is the one its own code pins
(`domovoi/fh_direct/vendor.json`); until then the page says fast transfer
isn't available yet. On a Windows house the helper's UDP port gets one
Hyper-V firewall rule, from any address, added by Setup or an update while
fast transfer is on. Turning fast transfer off does not remove it at once
(DomovoiHost isn't an administrator): it goes at the **next update or Setup
run**, or now with `Remove-NetFirewallHyperVRule -Name Domovoi-FastTransfer-6372`
as an administrator. Nothing of Domovoi's listens on that port while the
helper is stopped
([WINDOWS_HOST.md](WINDOWS_HOST.md#fast-transfers-firewall-rule)). The
internet answer "No" stops the helper. A Mac house shows fast transfer as
not available yet: there the helper would have to run on the Mac itself,
outside the VM.

**What is logged and stored.** Per attempt: the friend, the purpose, which
step worked or the reason it failed, bytes, and NAT labels ("keeps port",
"carrier NAT"), kept 90 days (`friend_houses_direct_attempts`), plus daily
byte counts. **Never** an internet address, a key, a token or any data: log
lines pass a redaction filter as a backstop. Addresses appear only live on
the Test screen, and in the text for a helper only when the person ticks
"include my addresses".

### Future-proof connections (1.6.0, post-quantum hybrid)

Someone could record encrypted traffic today and keep it until a large
quantum computer can break X25519, the key exchange Friend Houses and away
chat rest on ("record now, decrypt later"). Since 1.6.0, every connection
between two upgraded houses (and between an upgraded house and an upgraded
phone app) also runs a post-quantum key exchange, **ML-KEM-768** (FIPS 203),
and mixes both secrets into the session keys, so breaking X25519 alone is
not enough. People see it as a **"Future-proof"** badge on a friend's card,
with "What does this mean?" one tap away; nothing is shown for a friend that
hasn't updated yet. It is always on, with no switch. The byte layouts are in
[FRIEND_HOUSES_WIRE.md](FRIEND_HOUSES_WIRE.md).

- **What it protects:** what houses say to each other after the handshake
  (messages, shared lists, plugin mail, fast-transfer signalling), the
  friending exchange (pairing v3, including the reach key it carries), and
  away chat. A fresh ML-KEM key per connection; every sending direction
  rekeys at least every 10 minutes; connections are redialled after 24 hours.
- **No downgrade between upgraded houses:** a friend once seen to speak the
  new handshake is called with it only, and its old-style calls are refused.
  A failed new-style call falls back only if the stream closed before the
  answer, and even then the fallback says "I speak the new one" first and
  sends nothing else until the other house answers: an upgraded house closes
  instead, so interference makes a call fail, never makes it classical. The
  "fell back" memory (a day of old-style first calls) is made only once the
  other house has shown it is older, by answering the old-style call.
- **Long-term identity, prepared:** each house makes an ML-DSA-65 key (kept
  with its other keys in `house-keys.json`, and beside the server identity
  for away chat; both in the whole-house backup). Only a hash of it is sent,
  inside the signed address statement, and friends pin it from first sight
  (from any verified statement at the issue time they hold or later, so the
  v2 statement a house signs beside its v1 one is not missed).
  Nothing signs with it yet; it lets a later Domovoi switch signatures
  without anyone re-friending. A house restored without that key says so
  instead of quietly making a new one.
- **The admin's allowance:** if a pinned friend went back to an older
  Domovoi, connections stop and its card says "Can't connect safely". An
  admin may allow that one friend without the extra protection for at most
  7 days (it ends sooner once they update); it is logged and shown on the
  card, and never resets the pinned key.
- **Away chat's own readiness:** chat from away follows its own checks (core,
  listener, the house's ML-DSA key beside the server identity), not Friend Houses'
  key state, and the listener is told again whenever they change. While a
  listener has not finished starting the house closes a classical hello from a
  pinned phone or an updated app instead of answering it, counted from that
  listener's own start; the first phone's enrolment waits a bounded time for
  the house to say it speaks the new handshake (or that it can't) before it is
  signed, and keeps nothing if neither comes.
- **Only when it works:** a house uses it only when both its core and its
  Friend Houses listener passed an ML-KEM self-check at start; otherwise it
  stays classical and says "This house can't make future-proof connections
  right now". The listener container now uses the same pinned, hash-locked
  `cryptography` release as the core (its OpenSSL has ML-KEM) instead of
  Debian's older package.
- **What it does NOT cover:** Tor itself (onion addresses, Tor's own
  handshakes and client authorization stay classical until Tor ships
  post-quantum handshakes); the handshake payloads, which say which houses
  or phones talked (not what they said); metadata such as timing and sizes;
  anything sent before both sides updated; data stored on the house or the
  phones; and fast transfer's bulk data until that transfer itself says it
  is protected. Signatures (house keys, the server identity) stay classical
  for now: forging one needs a quantum computer at the moment of the
  handshake, not years later.

## The container guard (what it does and does not detect)

Owner decision 2026-10-11: a container Domovoi expects that fails alerts
loudly, and signs of tampering with Domovoi's containers also freeze the
operations that change what code runs on the house's machines until an
admin reviews them (docs/CONTAINER_GUARD.md). Migration V024
(`container_incidents`, `container_guard_baselines`),
`domovoi/container_guard/`.

| | |
|---|---|
| **What it detects** | An expected container missing, stopped, crash-looping or unhealthy, and Docker not answering (only where the database isn't in that Docker — below). A compose or plugin container on another registry image of its own repository than its pin: a failure, "recreate it". As tampering: any running Domovoi container — expected right now or not, a one-off `compose run` included — on an image from another repository than its pin or with no registry provenance (compose services and plugins that pin by digest; a disabled plugin's container against its declared repository), a different repository:tag (plugins that pin only a tag; another tag of the same repository from the registry is "outdated", a failure), or a different image ID than the music player image the core built. An unknown running container wearing the compose project's label, or one named with the music player or decoder prefix that carries this house's label (a house that knows its Docker identity); an unlabelled container under those prefixes is listed as unrecognized, not judged, so it does not alarm or freeze by itself. Privileged mode, the host's network or process namespace, or a bind mount of the Docker socket or the host's root (`/`, or the system drive on Windows — not another drive's root) on any container that is Domovoi's, when its declaration allows none of it; since 1.5.0 also, as an amber failure (no freeze) in 1.5.0, capabilities added beyond Docker's defaults, host devices, seccomp/AppArmor/system paths `unconfined`, the host's IPC, UTS or user namespace, and bind mounts of `/etc`, `/proc`, `/sys`, `/var/lib/docker` or the folders that hold the Docker socket (docs/CONTAINER_GUARD.md, T3). The pins are read from the committed compose file (`git show HEAD:…`), so editing the file on disk doesn't move them. |
| **What it does not detect** | **Anything a root user on the host does.** The guard asks the Docker daemon what is running; root (or anyone in the `docker` group, which is root-equivalent) controls the daemon, the images, the database the incidents live in and the core itself, and can make all of them say whatever it likes. The guard is a tripwire for an unexpected change, not a defence against the host's own administrator. Nor does it see: a different image retagged under a tag a plugin pins by tag only; what happens INSIDE a container that runs the right image (a compromised process, changed files in a volume); a change made and undone between two checks (30 s); containers of plugins that declare none (older Jellyfin, RomM and Kiwix — their Plugins card says "containers not watched"); containers that only look like Domovoi's (`domovoi-…`) but nothing claims, which it lists and never alarms on; a host that doesn't run the compose stack (`CONTAINER_GUARD_COMPOSE`). **Docker or the database being down on a compose install**: the incidents live in the compose Postgres, so nothing can be recorded — Home's "the database isn't answering" row is what shows. The first music player image it sees is trusted (no record exists before it), and so is a new one the installer or the update unit recorded building (root-owned records under `/var/lib`, each naming the exact image ID; taken on at any check, not only at start; an incident already open about it is never closed by a record, only noted), one an admin kept by clearing the tag's own incident while the tag named it, Domovoi's previous build in a room's player still on it from before the baseline moved, and a new one found at start on a host whose update unit's record is missing or unreadable (adopted "unverified", logged and shown on Settings → Health): only root can remove that record, and only someone with Docker access — root-equivalent — can replace the image. The installer's record (`/var/lib/domovoi-provision/mpd-image.json`), like the update unit's (`/var/lib/domovoi-update/mpd-image.json`), vouches for whatever its `docker build` produced, from the checkout's `Dockerfile.mpd` and Docker's build cache: the service user can edit that file before a repair, and anyone in the `docker` group can poison the build cache, and either gets the result vouched for. Both are root-equivalent through the `docker` group, so the guard does not claim to catch them. Since 1.5.0 the installer and the update unit build from root's verified copy of the commit and their records say so (`"input": "verified-copy"`); every other adoption (a rollback's rebuild, an image loaded from an offline kit, an "unverified" one) is still taken on but also opens an amber incident, "image to check", until an admin acknowledges it. A plugin container whose resolver keeps raising is checked only for its repository and settings after 30 minutes. |
| **What freezes** | While a tamper incident is open: plugin install, upgrade and enable; satellite code upgrades and the code and plugin payload channels; satellite media preparation; handing out the Android app (the join page's download, and the admin's fetch and upload); the update pull, switching the update channel, and a restart that would load new code. `423`, naming the incident to a caller who passed the route's own gate; the open satellite channels say only that they are paused. The freeze is in the database, so a restart doesn't lift it; turning the guard off doesn't either. When the database can't be read, the last answer read stays in force, and the open channels served from disk (the satellite code and payload channels, the Android app files, the stick images and kit downloads) refuse until it can be read again (since 1.5.0, security review round 7). |
| **Who sees what** | Anyone (no credential): only "Something needs an admin's attention." and its colour, over the open `GET /api/containers/summary` — never a container, an image or what failed; a shared screen shows the same. The household tier: what failed in plain words, when, and whether it is acknowledged or cleared (the banner, Home, Settings → Health, Android notifications, the `containers` realtime event). Admins: also the expected and found image references, digests and IDs, settings and exit codes, and who acknowledged or cleared what. |
| **Who acts** | Acknowledging a failure and clearing a tamper incident are admin mutations (Bearer), recorded with the admin's source address and an optional note. A household device can do neither, nor can the Android app (it holds no admin credential). |
| **What it stores** | Container names, image references and IDs, exit codes and timestamps — nothing about a person. Resolved incidents are kept 90 days, then pruned; open incidents and cleared findings still accepted are kept until they end. |

**The freeze is not a boundary against the service account.** Everything
that defines what the guard expects, and the freeze itself, is written or
read by the core, which runs as the service account: the compose pins
(read from the checkout's `HEAD`), the music player's prefix and tag and
the guard's on/off switches (its `.env`), and the rooms, image baselines,
incidents and the freeze (Postgres, whose password is in that `.env`).
So code running as that account can turn the guard off, blind it, rewrite
a baseline, or close an open incident with one SQL statement and so lift
the freeze; and the account is in the `docker` group, root-equivalent
anyway. The guard and its freeze catch outside tampering and mistakes (a
hand-built image, a container someone started with the wrong settings, a
plugin's container swapped under it) and stop the risky operations while
an admin looks; "an admin must clear it" holds against everyone except
code that already runs as the service account or root. A real boundary
there would need a root-side record and a root-side freeze check before
root acts (as the music player image's root-owned record is), which
Domovoi doesn't have for the freeze.

## Memory use: the household's talking hours

Memory use "Smart" (1.6.0, `domovoi/smart_memory.py`) keeps the AI models
loaded during the hours the household usually talks to Domovoi. Those hours
are **derived personal data**: they say when people are home.

- **What it is**: an hour of the week counts when there were voice turns in
  it (`conversation_log` rows with a wake word or push-to-talk trigger) in
  at least 2 of the last 4 weeks. House-wide counts only: no person, no
  room, no words are read. Typed chat isn't counted.
- **Where it lives**: in the core's memory only, counted again about once an
  hour. Nothing new is stored; there is no table or file of them.
- **Who sees it**: an admin only (`GET /v1/admin/memory-use`, admin read at
  both hops). Not household members, guests or shared screens, not the
  snapshot every paired device reads (it carries the choice alone), not
  the phone apps, Friend Houses or the away bridge. Not plugins either:
  `core_config.ollama_keep_alive` is the Always ready value (or Lowest
  memory's fixed 2 minutes), which doesn't depend on the hours, and the
  SDK's HTTP layer sets each call's real keep-alive in its transport, as the
  bytes go out (`/api/chat`, `/api/generate`, `/v1/chat/completions`; after a
  `/v1/completions` answer, a native `/api/generate` touch with no prompt), so a plugin can't read it back from its request hooks or
  `response.request`. Only the core counts the hours; the web process uses
  the default ones.
- **What still shows it**: the keep-alive values go to Ollama, and Ollama's
  own `GET /api/ps` reports when each loaded model expires (`expires_at`),
  which follows the talking hours. Anything that can reach this server's
  Ollama (port 11434, on 127.0.0.1 by default: the core, the web process,
  and a plugin that asks it directly) can read that. Whether a model is
  loaded at all is visible the same way.
- **How it is forgotten**: it follows voice history. "Keep voice history"
  (30 days at least) bounds what it is counted from; "Delete all voice
  history", "forget me" and People → delete person drop the learned hours at
  once (`core.voice_history_deleted`) and they are counted again from what
  is left. Under 14 days of history the default hours (outside the quiet
  hours) are used, which say nothing about the household.

Memory use's offers in Lowest memory change nothing on their own: the smaller
tool model is downloaded only after an admin says yes to a question that
names its size (the Models page's own download, `POST /api/models/pull`),
and the 10 GB Windows ceiling only after an admin says yes (the This PC
card's own request, applied when Domovoi's Linux system next starts).

## The file-cache trim and the Windows ceiling

Two features added on 2026-11-10, and Ollama's answers at once (1.5.0),
cross a privilege line, so here is what each one trusts.

**The file-cache trim** ([LINUX_HOST.md](LINUX_HOST.md#the-file-cache-trim))
is a new root unit: `domovoi-cache-trim.service`, started every 2 minutes by
its timer.

- **What runs as root** is `/usr/local/lib/domovoi-cache-trim/cache-trim.py`,
  root's copy in a folder only root can write. `provision.sh` and the update
  unit copy it from the verified copy of the commit (never the checkout the
  service user can edit), as they do every other root-run file; the update
  refuses a folder others can write. The unit runs it as `python3 -I -S`
  (no environment, no site-packages, no current folder on the import path),
  standard library only, under `ProtectSystem=strict`, `ProtectHome`,
  `NoNewPrivileges` and a private `/tmp`.
- **What it does** is fixed: the bytes over its limit, with `swappiness=0`,
  into the root cgroup's `memory.reclaim`, or, where the kernel can't take
  that (and after a reclaim that let swap grow), `sync` then `1` into
  `/proc/sys/vm/drop_caches` (clean page cache only: nothing a program holds,
  no data written or lost), at most once per interval, never while an update
  or restart runs. That is why the unit leaves `/sys/fs/cgroup` writable (no
  `ProtectControlGroups=`). It reads `/proc`, asks systemd whether
  `domovoi-update.service` runs, and writes its own status file.
- **What it takes from outside** is one number and one word, from
  `/etc/domovoi/cache-trim.conf`, and only while root owns that file and its
  folder and nobody else can write either; never through a link, never a
  FIFO, at most 1 KiB, two keys (`enabled=auto|on|off`, `limit_gb=1..1024`).
  Anything else and the whole file is ignored. **The core has no way to
  change it**: there is no dashboard setting and no file the service user
  can write that the trim reads (owner decision 2026-11-10: the defaults are
  meant to need none). Nothing it reads reaches a shell.
- **When the core may start it** (1.6.0, Memory use): after a big job (a
  library scan, photo and video understanding, a backup or restore, an
  import, wake-word training) the core touches
  `/var/lib/domovoi-cache-trim/request/now`, in the one folder there the
  service user may write, and `domovoi-cache-trim-now.path` starts the same
  trim. The file is a doorbell: its content is never read. The core can make
  the trim run sooner, nothing more: the same limit, the same skips (an
  update running, a trim under 100 s ago), and at most 10 rings a minute
  (`TriggerLimitBurst`, a margin over the core's own once-a-minute limit;
  past it the path unit stops and the 2-minute timer carries on).
- **What it tells the core** is `/var/lib/domovoi-cache-trim/status.json`
  (root's, 0644): the cache size, the limit and the last trim. Numbers only;
  the core checks each field before Health shows it.

**Ollama's answers at once** (1.5.0,
[LINUX_HOST.md](LINUX_HOST.md#how-many-answers-at-once)) is a root unit
the core can start: `domovoi-ollama-parallel.service`, started by its path
unit when the core rewrites one file.

- **What runs as root** is
  `/usr/local/lib/domovoi-ollama-parallel/ollama-parallel.py`, root's copy
  in a folder only root can write, put there by `provision.sh` and the
  update unit from the verified copy of the commit, like the trim above;
  `python3 -I -S`, standard library only, `ProtectSystem=strict` with only
  `/etc/systemd/system` and its own state folder writable, `ProtectHome`,
  `NoNewPrivileges`.
- **What it takes from the core** is one digit. The request
  (`/var/lib/domovoi-ollama-parallel/request/parallel`, in the one folder
  the service user may write there) is read never through a link, never
  from a pipe, at most 16 bytes, and must be exactly `1`-`4` with an
  optional newline; anything else changes nothing, and the state and the
  journal say only that it was refused, never what the file held. The
  paths are fixed in the script; nothing from the request reaches a
  shell, a path or a command line.
- **What it can do with it** is fixed: set or remove the one
  `Environment=OLLAMA_NUM_PARALLEL=` line in Domovoi's own
  `ollama.service` (a unit without `ExecStart=/usr/local/bin/ollama serve`
  is refused and left alone), then `daemon-reload` and restart Ollama,
  only when the text changed. The worst a core gone wrong can do is
  restart Ollama, and the unit's start limit (6 runs in 10 minutes) caps
  that.
- **What it tells the core** is
  `/var/lib/domovoi-ollama-parallel/applied.json` (root's, 0644): the
  numbers asked for and applied, whether Ollama restarted, and a fixed
  error sentence. A refused request leaves `applied` empty.
- **Turning it off**: `DOMOVOI_MANAGE_OLLAMA_PARALLEL=0` makes the next
  provision or update run `systemctl disable --now` the path unit, so
  nothing the core writes restarts Ollama any more.

**The model queue's hold** (`POST /v1/model-slots/hold`,
`domovoi/model_slots.py`): the web process holds a slot at the house's
Ollama by keeping one response open. Only the web may: it presents a
secret the core mints at each boot and writes to
`~/.domovoi/model-slots-secret.txt` (0600, the service user's), compared
in constant time. The household device token (every paired phone,
satellite and browser has it) and an admin Bearer are refused there, so
no device can tie up the queue. Even so, a voice turn never waits behind
these holds (the queue counts only the core's own requests for voice),
voice can't be asked for over the route, and at most 16 holds may be
open at once.

**The Windows ceiling** ("Domovoi may use up to N GB / N processor cores",
[WINDOWS_HOST.md](WINDOWS_HOST.md#how-much-of-this-pc-domovoi-may-use)) is a
new channel from the core to DomovoiHost, which runs on Windows as the
hidden `domovoi-svc` account and writes that account's `.wslconfig`.

- **Who can ask**: an admin (`POST /v1/admin/host-limits`, the admin tier at
  both hops; reads are admin reads). The core checks the numbers against the
  PC's bounds and writes `~/.domovoi/hardware_limits/request.json` (0600):
  `{"v": 1, "memory_gb": N|null, "processors": N|null, "restart_id":
  32 hex|null, "at": "YYYY-MM-DDTHH:MM:SSZ"}` (`at`: when it was written;
  DomovoiHost reports which request it has read by it, and acts on no
  restart id older than 15 minutes).
- **How DomovoiHost reads it**: every 30 s, as the distro's **service
  user** (`wsl.exe -u domovoi --exec /usr/bin/head -c 2049 <path>`), so a
  link there can't make it read anything that user couldn't, and it never
  reads more than 2 KiB. Interop and automount stay off: nothing in the
  distro can reach a Windows file or program.
- **What it takes from it**: only data. Any key besides those, a number
  that isn't a whole number, an id that isn't 32 lowercase hex digits, or a
  file over 2 KiB, and the request is refused (logged; the last choice
  stays). The numbers are clamped into this PC's own bounds (memory 8 GB to
  RAM − 4 GB, processors 2 to all), then written as `memory=<N>GB` and
  `processors=<N>` in `[wsl2]` of the installer's own `.wslconfig` text,
  replacing those two lines and nothing else. Nothing from the request
  reaches a shell, a path, a command line or another key of `.wslconfig`.
- **The restart**: a new restart id makes DomovoiHost restart Domovoi's
  Linux system once (`wsl --shutdown` as `domovoi-svc`, which ends that
  account's WSL only, never the household's own distros or Docker), at most
  once per 10 minutes. A compromised core could already stop Domovoi, so
  this adds no new harm; the gap keeps a looping caller from keeping the
  house offline.
- **What DomovoiHost tells the core**: `/var/lib/domovoi-windows/limits.json`,
  written as root on `wsl.exe`'s stdin (as `side.json` is), believed by the
  core only while root owns it and its folder alone: the PC's RAM and
  processor count, the bounds, the default and the choice. That is the one
  new fact about the Windows PC the Linux side learns, and only an admin
  reads it. Since 1.6.0 it also says where the choice was made last
  (`chosen_from`: the dashboard, or Windows).
- **The memory limit from Windows (1.6.0)**: Setup's memory page and the
  tray icon's **Memory** item set the same memory limit
  ([WINDOWS_HOST.md](WINDOWS_HOST.md#how-much-of-this-pc-domovoi-may-use)).
  The tray runs as the household's user and can't write the hidden
  account's files: it runs Setup's helper from `C:\Program Files\Domovoi`
  behind Windows' administrator prompt, and the helper writes a one-off
  request into `host\in`, which only administrators can write. DomovoiHost
  takes a whole number inside this PC's range (refused, not clamped,
  outside it) and a restart flag, nothing else. A restart from there is
  DomovoiHost's own (`wsl --shutdown` as `domovoi-svc` only), asked again
  in words before it happens, and refused while an update or a restart of
  Domovoi runs. DomovoiHost tells the tray in `host\out\memory.json`,
  readable by the PC's accounts: the PC's memory, the range, the limit and
  how much of it the VM holds (`/proc/meminfo`'s totals, read as the
  service user). Nothing in it comes from the Linux side except those two
  numbers, and the tray only displays them.

## The media folders channel (Windows install)

Settings → Household → Media folders ([WINDOWS_HOST.md](WINDOWS_HOST.md#media-folders))
adds two requests from the core to the Windows side, and one report back.
Like the ceiling above, it is a channel from the Linux side into what
DomovoiHost (the hidden `domovoi-svc` account) does on Windows, and it is
wider: **the request names a path**. Read this before changing it.

**The boundary, plainly.** This feature lets the Linux service user (an
admin through the dashboard, or anything that can write that user's home,
a compromised core included) choose which folders `domovoi-svc` can reach
are mounted into the distro. No Windows administrator approves a move. What
stops it going further is DomovoiHost's own checks, listed below. The
distro's root could already mount any folder `domovoi-svc` reaches with
drvfs, so the account gains no new reach; the move makes that reach a
dashboard choice.

- **Who can ask**: a move, an admin at the **security tier** at both hops
  (`POST /v1/admin/media-folders/location`, Bearer only, 501 before setup);
  "open on the Domovoi PC", an admin from a browser on that PC (the web's
  loopback rule, and the core's: `local_peer.relayed_from_this_pc`). Reads
  are admin reads.
- **The move request**: `~/.domovoi/media_folders/request.json` (0600),
  `{"v": 1, "root": "<Windows folder>", "id": 32 hex, "at": UTC time}`,
  read by DomovoiHost every 30 s **as the service user** (`head -c 2049`
  under `timeout`), as the ceiling's is. Anything else in it, an id or time
  of another shape, or a root that fails the shape rules is refused and
  reported. The shape rules (`MediaPaths.Problem`, the same in the core and
  Setup): a drive letter path, not a whole drive, not a network folder, no
  `.` or `..`, no reserved characters, no device name (`CON`, `NUL`,
  `COM1`, ...), at most 200 characters. A new move whose path has `~` and a
  digit is asked for the full name by the core; DomovoiHost refuses an 8.3
  short name only when Windows gives the path another long name (so a
  folder really called `Music~2024`, chosen in Setup, keeps working).
- **What it reaches on Windows** (`windows/host/MediaPrep.cs`), in order:
  - **a path check**: a local (fixed or removable) drive formatted NTFS; not
    a system, program, ProgramData or profile folder, a profile's AppData,
    the Users folder, nor anything holding one of them (Setup's own list,
    `MediaFolders.SystemFoldersHere`), checked on the path as written **and**
    on its long, final form from Windows (`GetFinalPathNameByHandle` on the
    deepest part that exists), so a short name or another case can't slip
    past; no junction or symbolic link anywhere in the path.
  - **folder creation**: the root and its six folders, made by
    `domovoi-svc` where missing; it can make folders only where any
    standard account may.
  - **access rules**: only on a folder it has just made (it owns it):
    `domovoi-svc` Modify and, on a root it made, Users Modify, as Setup's
    media step does. An existing folder's rules are never changed; a folder
    the account can't write (it proves each with a test file) is refused.
  - **root's `/etc/fstab`**: the Domovoi block rewritten as root with the
    exact lines `provision.sh` writes, from lines DomovoiHost composed
    itself; the script refuses any mount point but the five and any source
    but a drive path, runs with globbing off and keeps every line outside
    the block (a BEGIN marker with no END drops only that marker).
  - **a restart** of Domovoi's Linux system, under the ceiling's rules: at
    most one per 10 minutes for both (kept across DomovoiHost restarts),
    never during an update, never for a request older than 15 minutes, and
    only once the request's id is recorded as done.
  - Last looks: the path checks run again after the folders are made, just
    before the restart, before every `provision.sh` run, and at every
    start of DomovoiHost; a stored choice that fails them is dropped and
    the distro goes back to Setup's folders.
- **What DomovoiHost tells the core**: `/var/lib/domovoi-windows/media.json`
  as root (believed only while root owns it and its folder alone): the
  folders and how the last move went. The core shows what `/etc/fstab`
  (root's) actually mounts when the two disagree.
- **What it tells the tray**: `host\out\media-folders.json`, the same
  folders, with one extra rule: the household's accounts (Users) may read
  it. It holds folder paths only. The tray treats it as a list, not as an
  instruction (below).
- **"Open on the Domovoi PC"**: the core writes `open.json` naming a media
  **kind**, never a path (dropped after 60 s). Three routes answer the tray,
  each to a loopback peer with no forwarding header only:
  `GET /v1/windows/media/open` (the request), `POST .../claim` (first tray
  only, O_EXCL, returns a token) and `POST .../result` (only with that
  token). The tray acts only in the session at the PC's screen, looks the
  kind up in DomovoiHost's list, and starts `explorer.exe` with the folder
  as its one argument only for a folder that exists on a local drive, with
  no link in its path and not a system or profile folder by its long name.
  Any program on the PC can reach loopback (the shared-PC boundary above),
  so the most a local program can do is open or not open a media folder's
  window.
- **Not covered**: a household member with an administrator account can do
  all of this, and more, by hand. A downgrade (an older Setup run after a
  move) puts Setup's own folders back at its repair; until the newer Windows
  side runs again its report is stale and the page shows what is mounted,
  with neither action.

## Restart on a Mac: no password, one fixed action

On the Mac installer, **any process under any local account** (a person
signed in at the Mac, an SSH login, the Guest account, a service account)
may ask Domovoi to restart, without a password (owner decision,
2026-11-11). The permission is granted once, when Setup installs Domovoi as
an administrator, and the uninstall takes it away again. How it is kept
narrow:

- **One root job, one process, one fixed action.** `com.domovoi.mac.restart`
  is a LaunchDaemon with a launchd `Sockets` entry: launchd makes the UNIX
  socket `/Library/Application Support/Domovoi/run/restart.sock` (mode 0666)
  in a root-owned 0755 folder and starts `DomovoiHelper restart-trigger
  --system` as root when someone connects. That ONE process takes the
  socket from launchd (`launch_activate_socket`) and accepts every
  connection itself; it is never one process per connection. It holds at
  most 32 connections at once (more get `BUSY` and are closed), sets send
  and receive timeouts and no SIGPIPE on each, and leaves after 30 idle
  seconds; launchd starts it again on the next connection. Program and
  arguments are fixed in the job file in `/Library/LaunchDaemons`; the
  program is in Domovoi's root-owned folder. No RunAtLoad, no KeepAlive. It does what the menu's
  Restart did with a password: restart Domovoi's services, and its virtual
  machine when that isn't enough.
- **Connecting is the request.** The job reads at most one byte (`R`, or
  nothing within 200 ms); anything else is answered `ERROR` and closed.
  Nothing an account sends becomes an argument, a path or a program, and
  nothing an account owns is left on disk. The asking account is logged in
  `/Library/Logs/Domovoi/helper.log` (`getpeereid`), at most one line a
  second (the rest as "N more connections").
- **One at a time.** The restart runs on a worker thread of that process.
  A request while it runs (from any account) is told `RUNNING` and gets
  that run's result; it never starts a second.
- **Rate limit.** After a restart that acted the next one is refused for
  two minutes, counted from when that restart finished. "Acted" means any
  restart step ran: one that then failed part-way, or that ended with
  Domovoi still not answering, counts. Only a refusal in the checks before
  any step (Domovoi switched off in Login Items, an update, Setup or the
  uninstall at work) doesn't start the two minutes. A finish time in the future (the
  clock went back) doesn't block. The last result is kept in the
  root-owned `state/restart.json`.
- **The busy lock.** Setup, updates and restarts take an exclusive lock on
  `/Library/Application Support/Domovoi/.busy`, mode 0600, so no other
  account can open it and hold a lock that makes theirs fail. The menu reads
  who holds it (install, repair, update, restart, uninstall or setup) from
  the root-written `state/busy.json`, never by locking; the uninstall
  removes that file before it removes Domovoi's folders.
- **Deleting as root, without following links.** The uninstall (and a
  repair, for the requests folder an early test build of this feature
  made) removes files and folders with an fd-relative, no-follow walk:
  every folder is opened with `O_NOFOLLOW`, checked to be the folder that
  was looked at, taken over (root, 0700) so nothing more can be added, and
  emptied with `unlinkat`. A folder swapped for a link mid-walk is never
  entered; the link itself is removed. Flags are cleared only on what the
  walk opened. Empty folders go with `rmdir`.
- **What it can't stop.** Any local process can restart Domovoi, once every
  two minutes after a restart that acted, and can keep up to 32 connections
  of the one root process busy (others are told `BUSY`), which may delay a
  real request until it tries again. The restart's health checks ask Domovoi on `127.0.0.1`: a local
  program that takes Domovoi's ports while it is down could answer them and
  make the menu say "back" too early (accepted for now; the checks are
  unchanged).
- **Older installs** have no such job: the menu then asks macOS for an
  administrator's password as before and says that a Repair stops it
  asking. Release builds of the app ignore the `DOMOVOI_HELPER` and
  `DOMOVOI_UNINSTALL` environment overrides, so an account's environment
  can't choose what runs behind that password prompt.

## Printers and scanners

Domovoi prints to network printers (IPP Everywhere, AirPrint, Mopria) and
scans from eSCL (AirScan) scanners on the home network, with its own code
(`domovoi/printing/`): no drivers, no CUPS, no USB, no Windows spooler.

**Who may do what.**

| Action | Tier |
|---|---|
| The printer list, status, ink, the job log, the limits | device read (`require_device_read`) |
| Look for printers (mDNS; the /24 sweep on "Look again"), add one, set the default and room defaults, test page, identify, preview, print, cancel, scan | device (`require_device`); a satellite's turn is its room's device |
| Rename, remove, trust a changed certificate, change the limits, clear the job log | admin (`require_admin_mutation`) |
| Guests (no credential) | nothing |

Every mutation on the web door also needs `X-Requested-With`.

**Every address must be on the home network** (`lan_target.py`).
`net_safety` refuses private addresses because it guards internet fetches;
printing needs the opposite, so it has its own check, built from the same
parts:

- allowed: an IPv4 address inside the server's own home subnet: on Linux,
  the subnets routed out of the interface that holds the default route
  (`/proc/net/route`), which leaves Docker's bridge networks (where
  Postgres, SearxNG and MPD live) out by construction; elsewhere, the /24
  around the server's LAN address. In a Mac install's VM, only the /24
  around the Mac's LAN address (from `lan.json`), and the VM's default
  gateways (the Mac itself) count as the server's own addresses;
- refused: public addresses, loopback, the server's own addresses, the
  subnet's network and broadcast addresses, link-local (169.254/16, cloud
  metadata included), CGNAT, multicast, private ranges that aren't the home
  subnet, and IPv6 (a v1 limit: printers also answer on IPv4);
- names: an IP literal in any spelling (`127.1` and `0x7f000001` are judged
  as the address they denote), or a LAN name (`printer.local`, a single
  label). A dotted public name is refused before it is looked up. A name is
  resolved once, every address it gives must pass, and the connection goes
  to the vetted address, never to the name again (no DNS rebinding). Each
  later connection checks the stored address again;
- ports: IPP on 631 and 443; eSCL on 80, 443, 8080, 8081, 8082, 9090 and
  9095. Any other port only when an admin typed the full URL;
- a typed address is saved only after it answers like a printer (an IPP
  answer with a `printer-uuid`) or a scanner (eSCL capabilities XML), so
  "add a printer" can't be used to probe a router's admin page and keep a
  record of it;
- **loopback (127.0.0.0/8, `::1` and its IPv4-mapped spellings, `0.0.0.0`)
  and the server's own addresses are refused before anything else, on
  every check and every later connection, whatever any setting says**
  (owner, 2026-11-16: network printers only, so no local CUPS or ipp-usb
  queue, ever). A row saved earlier that points there stops working.
  **Every IPv6 address that isn't an IPv4-mapped one is refused the same
  way** (CORE-45, round 6): the list of the server's own addresses holds
  IPv4 only, so `fd00::20` or `fe80::20` (the server itself), `::127.0.0.1`
  and `64:ff9b::7f00:1` used to pass an admin's allowlisted entry; printers
  are reached by IPv4. If the server's network interfaces can't be read,
  nothing is dialled and the sweep doesn't run, rather than trusting a
  short list;
- the one escape hatch is the existing operator setting
  `OUTBOUND_ALLOW_HOSTS`, and only for an address an **admin typed**: an
  entry naming an exact `host:port` lets that address be added even though
  it isn't on the home subnet (a printer on another private subnet, say;
  the row remembers it was let in that way). It can't reach loopback or
  the server itself (above). Anything announced by mDNS, found by the sweep
  or typed by a household device is held to the home-network rules
  whatever the setting says. An entry without a port doesn't count, and
  the setting ships empty;
- the test suite's fake printers on 127.0.0.x get in through
  `lan_target.ALLOW_LOOPBACK_UNDER_STUBS`, a module constant (not a
  setting: no `.env` line or Settings page reaches it) that is honoured
  only while `USE_STUBS` is on, which a real install never runs with.
  It's the same shape as the repo's other test-only switches
  (`room_music.RESTORE_AT_STARTUP_IN_STUBS`,
  `wake_default.ALLOW_DOWNLOAD_UNDER_STUBS`). The Linux printing harness
  drives the IPP and eSCL clients directly and doesn't go through the
  check at all;
- a saved printer seen at a new address (a new DHCP lease) moves only
  after the new address proves it is the same printer: it answers with the
  same `printer-uuid` (or eSCL UUID), over the same scheme, with the pinned
  certificate when the printer has one, and only once the old address no
  longer answers as it. Announcing a UUID proves nothing. Settings says
  when a printer moved ("The office printer moved to …"). A row the admin
  added through the operator setting never moves.

**The internet switch.** Printing and scanning are LAN only and work under
`INTERNET_ACCESS=never`. A printer's own web page (`printer-more-info`) is
shown as a link for the person's browser, only when it points at the
printer itself, and never fetched by the server.

**Discovery.** One 3-second mDNS look when Settings → Printers & scanners opens, on
"Look again", and for "set up the printer". It binds UDP 5353 with
`SO_REUSEADDR` beside any other responder and joins 224.0.0.251 on the LAN
interface, and in the same 3 seconds also sends a legacy-unicast query
from an ephemeral port (both at once, not one after the other, so either
failing costs nothing). It never answers anyone. On the Windows install, WSL's own Hyper-V rule
already lets multicast answers in, so no firewall rule was added. The /24
sweep (TCP 631, then one IPP question; eSCL on 80/443 of what answered)
runs only when someone presses "Look again" or says it, at most once a
minute, never in the background.

**Certificates.** Printers' TLS certificates are self-signed, so IPPS and
eSCL-over-https pin the certificate's SHA-256 when the device is added and
compare it on every connection, after the handshake and before anything is
sent. A different certificate stops printing to that device ("the
printer's security certificate changed"); only an admin can trust the new
one, because a changed certificate is what someone in the middle would
cause, and firmware updates and factory resets cause it too. Plain IPP
stays allowed for printers without TLS, as every phone and PC does on a
home network.

**Printer data is data.** Answers are capped (IPP: 1 MB per answer, 2,000
values per attribute, 1,023 bytes per string, collections 8 deep; eSCL
XML: 256 KB, and any document with a DOCTYPE or an ENTITY is refused before
parsing). Control characters are stripped and everything is shown escaped.
Voice only ever says the printer's given name and sentences Domovoi chose,
through `speech_sanitize`, never the printer's own status message. A swatch
colour is used only when it is exactly `#rrggbb`. Nothing a printer says
reaches a model prompt.

**Drawing pages.** PDFs, pictures, text and spreadsheets are drawn (with
PDFium through pypdfium2, and ReportLab) in a short-lived worker process: a
wall-clock time limit, a memory cap (`RLIMIT_AS` on Linux, a job object on
Windows; 2 GiB or a third of the machine's memory), a CPU-time cap, and a
pixel budget checked before anything is drawn (a page over 60 in or
stranger than 1:25, a sheet over 90 M pixels, is refused). One worker at a
time on a small box, two otherwise. Paper sizes must be ones the printer
takes (a custom size inside its own range), never past 13.5 × 30 in. A bad
document costs one job, not the core.

**The job log** (`print_jobs`, `scan_jobs`, V033): who (the device's name,
or the room for voice), the document's title and path, pages, copies,
options, when, which printer and the result. Titles can be personal
("Letter to the doctor"), so it is a household read only, kept 90 days
(pruned by the core) and an admin can clear it.

**Scans** are written by the core into `Documents/Scans/` under a name it
makes ("Scan 2026-10-21 15.40.pdf"), inside the Documents folder (a
`Scans` link that leads elsewhere is refused). The per-device file block
(Settings → Phones & browsers) applies on both doors: the web's, and the core's own
`/v1/scan` routes (for the device the request names); the dashboard and the
app don't offer Scan where the device can't write. Pages are spooled to a
private temporary folder, not held in memory, and a page that isn't a
JPEG of a sane size (truncated, or a decompression bomb by its header) ends
the scan with a plain message. We
never fetch another person's scan job, and never act on a scanner's
"push scan" destination.

**Limits** an admin can change: 100 pages and 20 copies per job, 200
sheets per job, 20 jobs an hour per device (counted per address, since a
device's self-asserted id could change per job), 500 sheets a day for the
household, 50 pages per scan, one scan at a time per scanner. Every voice
print is confirmed first.

## The guest Wi-Fi card (1.6.0)

An admin sets the guest network's name, security and password in Settings
→ Household → Guest Wi-Fi (`domovoi/guest_wifi.py`, V096). The house shows
it as a card (the name and password in words, and a standard `WIFI:` QR
code) and prints it.

**The password at rest.** Sealed with AES-256-GCM before it reaches the
database (`guest_wifi.password_sealed`), under a key kept in its own file,
`~/.domovoi/secret-box.key` (32 random bytes, mode 0600, made on first use;
`domovoi/secret_box.py`). A database dump, a rolled-back copy or a backup of
Postgres alone doesn't hold it. Restoring a house onto a new server needs
`~/.domovoi` too (a whole-house backup carries it); without the key file the
card says the password can't be read, and an admin types it again.

**Never spoken, never logged.** Asked "what's the Wi-Fi password?", by
voice or in a typed chat, Domovoi says it doesn't give it out and offers
the card instead, with only what works there: "Should I print the guest
Wi-Fi card, or show it on a screen?" (`domovoi/handlers/guest_wifi.py`). No
log line, error or job title holds it (the print job is "Guest Wi-Fi
card"). Printing puts it, as the page itself, in the job's work folder
(`domovoi-print-*` in the temp directory, the request and the PDF) until
the job ends, like any printed document.

**Who sees the card.**

| Where | When |
|---|---|
| A household browser or phone (the household token, or an admin) | On Home, folded behind "Show the card"; in Settings → Household → Guest Wi-Fi. `GET /api/guest-wifi` takes the token in its header only: never the dashboard cookie alone nor `?device_token=`. |
| A shared screen or a guest's browser | Only where an admin pressed "Show on this screen" in that browser: it keeps a random key (`X-Guest-Wifi-Screen`); only the key's sha256 is stored (`guest_wifi_screens`), with the label and when it last read the card. "Stop showing" deletes the row. The open read is budgeted per address (30 a minute). |
| A room's screen (a phone in room mode, a video satellite's kiosk) | For two minutes after someone in that room answered "show" to the offer: anyone in the room asked for it out loud, as they could ask for it to be printed. |
| Guests, anyone else | Nothing. |

Setting, changing and removing it, and choosing screens, are the admin's
(`require_admin_mutation`); printing it is the household's
(`require_device`), with printing's own limits.

## Files: compress and extract (1.6.0)

Files → ⋮ → **Compress to .zip** and **Extract here**
(`web/backend/api/files_archive.py`). Both follow the Files write rules of an
upload: the household device tier, the per-device block, the admin for a
removable drive, an editable library.

**Extracting is somebody else's file.** It goes through SafeZip
(`domovoi/doc_extract/safe.py`), the same checks a document the chat reads
gets, with the Files limits: at most 5,000 parts and 20 GB unpacked, no part
that inflates 1,000 times its packed size past 1 MB, and every part read
through a bounded stream, so a size the zip lies about is caught as it
inflates. Only stored and Deflate parts are read: BZip2, LZMA and other
methods refuse the zip, because Python's zipfile (before a fix that not
every install has) inflates a whole block of them before any limit applies (a 277-byte zip took about 437 MiB). The
friend-file check reads such a zip's names, and only the first few bytes of
those parts (with a capped decompressor), and marks it "can't be fully
checked", or as a program when a part starts like one. Before a zip goes to
openpyxl, which reads parts whole, no part may declare over 128 MB, all of
them over 256 MB, or inflate over 200 times past 1 MB, and no part may hold
a DOCTYPE or an entity declaration. A part whose name climbs out of the folder (`..`, an absolute
path, a drive letter) refuses the whole zip; links, devices and pipes are
never created; secret-shaped names (`.ssh`, `.env`, keys) and names the
server can't store are left out and listed. The unpacked size plus 512 MB
must be free first. Everything is unpacked into a hidden folder beside the
zip and moved into place only once every part checked out, so a refusal, a
wrong password or a damaged part leaves nothing behind.

**Passwords.** A password zip is written as WinZip AES-256 (AE-2; Windows,
macOS and 7-Zip open it; `domovoi/zip_aes.py`, on `cryptography`), and
ZipCrypto and WinZip AES zips are read. A password is used for that one
request: never logged, stored or put in an answer. A locked zip's names and
sizes can be read but its contents can't be checked until it is unpacked:
the Files list marks it "locked, can't be checked", and the Extract dialog
says so before asking for the password. An AES part's authentication code is
checked as it is unpacked, so a changed or damaged part is refused.

## Kids' room listen-in

An admin can mark a room as a kids' room (Settings › Household › Rooms › the room ›
Settings › Kids' room) and pick its parents. A parent, or any admin, can
then listen in from the phone app: the room's sound comes to the phone,
and the phone can talk back ("go back to bed"). It is a remote microphone
into a child's room, so it has rules of its own
(`domovoi/kids_room.py`, `domovoi/kids_listen.py`; the contract is
[API_REFERENCE.md §3.13c](API_REFERENCE.md#313c-kids-room-listen-in-160)).

**Who can listen: the room's parents and any admin. Nobody else.** The
server decides, from the request alone, at the start, at every renew, and
every 30 seconds while it runs:

* the phone is proven by its **device key** (the key the house gave it when
  it registered), never by a name or id the phone sends about itself;
* the person is that phone's **claim** ("This phone belongs to …"). The
  first claim of a person nobody has claimed is self-asserted, so for a kids'
  room a parent's phone counts only when its claim was set by an admin,
  approved by one of that parent's own devices or an admin, or made before
  the admin picked that parent (or last pressed **Allow <name>'s devices**).
  A sibling who claims "Mum" on their own phone afterwards gets nothing;
* an admin is a live admin session (the phone's day grant counts) on a
  phone with a device key;
* a **shared screen** (the kitchen tablet) can't listen, even with an
  admin signed in on it; a **child** can't, and can't be made a parent;
  a **guest** never gets past the household token.

**The room is shown it, as its device can.** A satellite's solid red call
light stays on for the whole session, and it can't be turned off. A phone or
tablet in room mode has no light: it shows who is listening on its screen
for the whole session instead. A laptop satellite's tray icon shows its
microphone is live while the tray app runs. A device with no light is not
refused (owner decision, 2026-12-07: a room may be a phone in room mode); a
Pi with its LEDs off shows nothing, so there the chime is the only sign. The
room hears a chime when listening starts and stops, unless an admin turns
the chime off for that room; the log records whether the chime was on. The
kids' room card says plainly which of these the room's device can do.

**30 minutes at a time.** A session ends after 30 minutes unless the
listener taps **Renew**, which is checked like a new start. The listener's
phone shows that it is listening for as long as it is.

**Nothing is recorded, ever.** The room's sound goes from the satellite to
the phone and nowhere else: no file, no database row, no transcript. A
command said in the room during a session ("Domovoi, …") is answered as
always but never kept as a training recording.

**The log.** Every session (who, on which phone, which room, from when to
when, renewals, how it ended), every refused attempt from a registered
phone, and every clearing. Every household member who isn't marked as a
child can read it (on a phone linked to them), and admins can. Only an
admin can clear it; a running session isn't cleared, and the line saying an
admin cleared N entries stays: the database itself refuses to delete or
change it.

**Home network only.** The away path (Tor) carries chat, never a call, so
listening in works only on the home network; a caller on the public
internet is refused. Ordinary drop-in calls (from a phone, from another
room, or the dashboard's start call) can't reach a kids' room. The house
reads this again just before any call opens a microphone, so a room marked
while a call to or from it is on its way is not connected; if it can't read
it, it opens nothing. A listen-in refused at that point is logged as refused.

**What this can't do.** Domovoi has one admin password per house, not one
per person: anyone who knows it is "an admin" and can listen, turn the chime
off and clear the log (the clearing line stays). After a separation, change
the admin password and end every admin session. A phone's device key proves
the phone, not the hand holding it: a parent's unlocked phone in someone
else's hand is the parent (the app asks for the phone's lock screen first).
Whoever controls the server or a satellite's code controls everything, the
light included. A VPN into the home network looks like home. And nothing
stops a listener's phone from being recorded by another device.

## Calls

From 1.6.0 a room can ring a person: "Domovoi, call Mom" rings every phone
Mom said is hers that is connected to the house right now, and the first one
to answer is connected to the room. "Call the kitchen" is another way to say
"drop in on the kitchen". This first part works on the home network only
(`domovoi/calls.py`, `domovoi/calls_store.py`; the contract is
[API_REFERENCE.md §3.13d](API_REFERENCE.md#313d-calls-160-phase-c1-ringing-at-home)).

**Nothing is recorded.** A call is live audio passed from the room to the
phone and back, never written down. The call list keeps who called whom,
from which room, when, which phone answered and how it ended, for as long as
voice history. Never sound, an internet address, a key or a token. Each
person sees the calls they made or received; admins see every call.

**Who can be rung.** A household member, on a phone that is theirs ("This
is me"), children included. Never a guest, a shared screen (the kitchen
tablet) or a phone nobody claimed. Each person chooses in the app whether
**rooms can ring** them, and can turn on **Don't ring me** for an hour, until
morning, or until they turn it off. An admin can turn ringing off for anyone
(a young child, say). A speaker that connected without pairing can't call
anyone.

**A kids' room.** Nobody can call into a kids' room: only listen-in reaches
its microphone. A child in a kids' room can call out ("call Mom"). Then only
the phones confirmed for that kids' room ring (the same rule listen-in uses),
because the phone that answers hears the child's room. A child there can
also drop in on another room by voice. If that room is asked first and says
yes, the child's room is then asked "Do you still want to talk?", and only a
yes there opens the call: a child who has walked away leaves it closed.

**No log, no call.** A call whose row can't be written in the call log doesn't
open, and the room or phone is told. A "hang up" said while a call is still
opening stops it.

**What the room hears.** "Calling Mom", a soft ringback, then "Mom answered"
and the connected chime, or how it ended: "Mom didn't answer" (a decline
and no answer sound the same), "Mom is on another call", "Mom's phone isn't
connected to the house right now", "Mom has asked not to be rung right
now". Nothing else is offered. These answers tell whoever is in the room
something about Mom: that her phone is off or away, or that she asked not
to be rung. That is what a household expects from a call; the alternative,
a room that pretends to ring, would be a control that lies. Speakers that
connected without pairing can't call a person, and no record is kept of when
anyone's phone could be rung.

**Mute during a call.** Muting during the call itself is done on the device:
it stops sending audio, and the house does not check that. A command said
during a call (after the wake word) is kept for that room's own turn and is not passed to the other room.
If it is muted or cancelled, the house also throws away the next 0.3 s of that
device's audio, so a last piece of the command that was already on its way is
not played in the other room. An older app that mutes part-way through a
command and says nothing about it is treated as muted until its audio starts
again.

**The light and the chime, always.** Every call that opens a room's
microphone has the call's red light and the connected and disconnected
chimes, as a drop-in does. Ringing doesn't open the microphone. A phone
never answers by itself: a person presses Answer.

**How a phone proves it is that phone.** Every phone already has a device
key, a secret the house checks against a hash. For calls each phone also
makes a **ring key**, a signing key whose private half never leaves the
phone. It is registered once, on the home network, with the device key.
Before the house lets a phone wait for calls, or opens a call's sound to
it, the house sends a fresh random challenge and the phone signs it,
together with its device (or the call) and the house's own fingerprint, the
one the phone saved when it paired. So a copied device key alone can't
answer Mom's calls, an old signature can't be replayed, and a look-alike
house can't use the signature. Five wrong signatures in ten minutes lock the
phone out for ten minutes (a dropped or slow connection doesn't count). A new household token, a reset device key or
removing the phone drops its ring key.

**The phone checks the house first.** The app proves the house with its
saved key (the same check away chat uses) before it sends the household
token, the device key or a signature on the line that waits for calls, so a
network that only looks like home learns nothing.

**"Home network only"** means the phone's address isn't a public one:
home ranges, and a Tailscale tailnet's addresses, count; an address that
can't be read doesn't. On a house whose server sits behind a NAT or a port
proxy (the Windows install, which runs the house in WSL, or a Docker port
mapping) every caller looks like it's at home, so there "home only" rests
on the household token, the phone's device key and its ring key.

**A call's own id.** The answering phone opens the call's sound with an id
of 32 random bytes that works once, for that phone only, within 10 seconds
of answering, and never alone (the phone's keys and a signature are needed
too). It is kept out of the logs.

**When a phone could be rung is never written down.** The house knows a
phone can ring only while its line is open, in memory. No table, no log line
and no page records when a phone's line came or went, because that would be
a record of when someone was home.

**Ask first.** Each room has **Ask first for calls from away and in quiet
hours**, off by default. With it on, a call into that room during its quiet
hours rings the room first ("Sam is calling from a phone. Should I let them
in?") and opens only when someone there says yes.
If the setting or the room's quiet hours can't be read, the call rings and
asks first: it fails closed, and never opens the microphone unasked.

**Which rooms a phone from away is told.** So a phone that has never been
home on this install can still pick a room, the house's answer to its
waiting request on the away link names the rooms it may call: their ids and
names, at most 32, only rooms that are online with a microphone that cancels
echo, never a kids' room. It goes only to a household member's own phone,
over the away link, and only while the house can carry a call's sound. If
the house can't check which rooms are kids' rooms, it names none. The list
opens nothing: each call is checked again, and a room that asks first still
asks.

**Limits.** A room starts at most 10 calls in 10 minutes (refused ones
count); one room rings one person at most 6 times an hour; a phone calls
rooms at most 20 times an hour.

**Calls from away.** A phone that is away asks for calls over its away
chat link (Tor, the same keys and checks as away chat): ringing, answering
and starting a call are signalling only. **The sound never goes over
Tor**: it travels on a direct, encrypted link between the phone and the
house's fast-transfer helper, keyed for that call only and checked against
the key the phone sent over Tor. When the away connection is the hybrid
one (DAC2) and the helper mixed the call's extra secret into the link's
keys, the phone shows "Future-proof"; otherwise no label. Keys, tokens and
addresses live in memory for the call and are never stored or logged; the
call log notes only that the call went "direct" and whether it was
Future-proof. A call that can't connect says why, and the room is never
disturbed. Before the house would ever send a packet to an address a phone
offers, the address must be a public internet address that isn't the
house's own: never one on the home network, a carrier's shared range, or a
local or special one, nor an IPv6 tunnel or translator address (Teredo,
6to4, NAT64) that could carry a home-network address inside, so a phone
(or a stolen one) can't aim the house at the home network. The core checks this, again after it learns its own
public addresses, and the helper checks it a third time, refusing any of
the house's own addresses on any port. The same rule is applied to the
address a verified probe came from before the house answers it or sends the
call there, and one attempt learns only 16 addresses it wasn't told of. When a
phone offers no address the house can send to (a mobile network that only
gives it an IPv6 address, say), the house sends nothing first: it only
answers the phone's probe, and only when it has a confirmed router mapping
or a forward you set up for the phone to call into. Hanging up, or switching calls from
away off, while a call connects stops it before the room is reached; a
room that asks first stops ringing at once. A room never rings an away
phone when the house can't carry the sound. The house opens
its router mapping (UPnP) for the call only.

**The sound from the internet is decoded in the helper**, never in the
core: the helper is already the sandbox for bytes from the internet (its
own container, not root, read-only, no capabilities, memory-capped). It
decodes Opus with libopus 1.5.2 (BSD-3-Clause), which Domovoi compiles
itself to plain WebAssembly: from xiph's release tarball, checked against
its published SHA-256, with a pinned Emscripten, no JavaScript glue and
fixed memory, exporting only libopus's encode and decode functions
(`scripts/dev/fh_direct_opus.sh`; the vendoring builds it into the
helper's modules, so the pin every house checks covers it). The helper's
own small loader gives it only a few do-nothing imports (no files, no
network, no clock), refuses any other, and calls libopus directly. Nothing
in it generates code from strings, so the helper keeps running with that
switched off (`node --disallow-code-generation-from-strings`). To bump
libopus, change its version and SHA-256 in that script together; CI
rebuilds it and the new pin is committed.
Every message is checked before decoding: a 10-byte header, a body of at
most 400 bytes, a replay and duplicate guard, at most 120 messages a second
looked at, and 50 bad ones end the call. A packet the decoder refuses is
dropped and counted (that 20 ms plays as silence); it can't stop the
helper. The core gets only 20 ms frames of exactly 640 bytes and checks
their length and nothing else. While a call is live, any fast transfer is
slowed to 4 Mbit/s so the call keeps its room. A call from away
into a room opens that room's microphone with the light and the chime as
the only notice, unless the room's "Ask first" is on (an owner decision,
CALLS.md 10). Android's optional "Ring this phone when I'm away" keeps a
ring-only link open: it can only ring, answer and end calls, never start a
call or chat, it is renewed with a fresh handshake every 24 hours (never
during a call), and nothing records when it was up. While it is on, the
networks the phone uses can see that it is using Tor all the time, though
not what for. With chat from away set up, the Android app also keeps a
listen open while it is on screen away from home, so its Call button knows
whether the house can be reached and a room can ring it. A call goes on when
the person leaves the app or locks the phone only while its notification,
with Hang up, can show; with notifications or "Calls in progress" switched
off, the call ends when the app leaves the screen. One exception: a file or
photo picker, camera or share menu that the app itself opened keeps it, until
the app is back in front, for at most two minutes and only while the screen
is on; that window has no Hang up of its own. While a call is on, every screen, full-screen page and
sheet of the app also has Hang up (a small pop-up closes with a tap outside
it or Back, or, while it is saving, when that is done). The phone does not open that listen for a
house that said, when last at home, that it takes no calls, unless the person
taps Call. An admin can
turn calls from away off (Settings → Drop-in → "Calls
from away", `CALLS_AWAY_ENABLED=false`): away phones then can't call or be
rung, and calls going on end within a second.

**What it can't do.** Someone holding Mom's unlocked phone is Mom to the
house. The other end could record the call with another device: software
can't prevent that. And a phone in room mode is a room, not a person's
phone: it can be called as a room.

## Phone backup (1.6.0)

A phone copies the folders its owner chose to the house, one way only
(`web/backend/api/phone_backup.py`, V101, V109, V116; the contract is
[API_REFERENCE.md §3.13b](API_REFERENCE.md#313b-phone-backup-160)).

**Visible to the household, on purpose** (owner decision). Backups land in
Pictures › Phone backups › *person* › *phone* › *folder* (videos in Videos ›
Phone backups › the same folders), which everyone who can open Files can
browse and download; the photos show up in Photos and the videos on Videos
(an admin can leave either folder out with **Excluded folders**). It is not a private vault: the app says so before
the first backup. Deleting a backup is the Files delete, admin only.

**Who can back up.** Only a paired phone, at home:

* the household token, without the pre-setup grace (so a house back before
  setup never opens uploads to the LAN);
* the phone's own device key, in the header the app sends. The browser's
  key cookie is refused (the dashboard can't back up), and so is a device
  marked a shared screen and a phone that doesn't belong to a person yet:
  the backup is filed under the phone's owner, and its limit is theirs;
* not over the away path. A request the away bridge built, or one carrying
  the away hop's headers, is refused with "Phone backup works only at
  home". The away bridge doesn't route these requests in the first place;
  the refusal is the second wall, and no bulk data ever goes over Tor.

A guest has no household token and gets nowhere. A phone can only address
its own folders and its own uploads (another phone's ids are a 404).

**What a phone can't do.** Delete or overwrite anything on the house but
its own edit (below): a changed file keeps its earlier version beside it, a
file in the way is never replaced. Choose where a file lands: the person, phone and folder
names are the house's own (made safe once and kept), and every segment of
a file's path passes the Files upload rules, so `..`, absolute paths,
drive letters, device names, secret-shaped names (`.ssh`, `.env`) and
names the disk can't store are refused, not repaired. Every folder made is
re-checked inside Pictures, so a link planted in the tree can't lead out.
Learn about other people's files: `/check` answers `linked` only from the
asking person's own backups; the household-wide one-copy-on-disk step runs
after an upload is checked and is never reported to the phone.

**A phone's own edit** (V116, owner 2026-12-08). The house keeps a
photo's original, its JPEG copy and the latest edit (`<stem>-edited.jpg`).
A new edit may take the place of the phone's earlier edit (no "(earlier)"
copy), and Revert may remove it (`POST /api/phone-backup/remove`), only
when all three hold: the name's stem ends in `-edited`; this phone's
backup wrote that file, for this person, in this folder, with exactly the
SHA-256 the phone names; and nobody changed it on the house since (its
inode, size and time match what the backup recorded). The check runs when
the upload starts and again just before the file is put in place, so an
edit someone changed in Files meanwhile is never overwritten: the house
refuses (`not_replaceable`) and the phone sends it as a plain upload,
which keeps the changed file as "(earlier)". So a phone can never replace
or remove an original, a JPEG copy, another phone's or person's file, or
anything a person changed; and a copy of the same bytes that dedupe
hard-linked elsewhere stays when the edit is replaced or removed. Removing
is the same tier, rate limit and home-network rule as every other backup
write.

**Integrity.** Each file is checked against the SHA-256 the phone declared
before it is put in place; a mismatch deletes the upload. The bytes placed
are the bytes hashed (R8M-ARCHIVES-2): the staging folder
(`Phone backups/.domovoi-upload-staging`) is refused by Files in every
path, and `finish` trusts the running hash only while the part file's
inode, size and modification time are the ones noted after the last chunk
(otherwise it reads the file), and refuses a part that is not a regular
file with a single name and the declared size. A backed-up file
is trusted to still be the one written only while its inode, size and
modification time match what the house recorded, so a file someone
replaced or edited in Files is never taken for the backup (or linked as a
copy of it): it is backed up again instead.

**Limits.** Each person has a limit (default: the smaller of 50 GB and a
tenth of the free space when it is first needed, stored; an admin changes
it per person, admin tier, server-side). Open uploads count toward it, so
parallel uploads can't overshoot it. The house always keeps 5 GB (or 5% of
the disk, if more) free and refuses a file, or a chunk, that would eat into
it. One file is at most 20 GB, one chunk 16 MiB (the transport cap on the
route refuses a bigger body before reading it), a phone has at most 4
uploads open and 240 requests a minute; an upload left alone for a week is
deleted. A replacing edit counts as its size less the edit it replaces, and
only the latest edit counts afterwards.

**Stored as sent.** Nothing is stripped (location data in a photo stays:
these are the household's own files) and nothing is opened, run or
converted by the backup. The upload waits in a hidden folder
(`Phone backups/.domovoi-upload-staging`, in Pictures or in Videos, where
the file is going) until it is checked. Photos reads
the pictures as it reads any other.

**What is kept.** V101 keeps each person's limit, the phones and folders
backed up (by the app's own folder key and the folder's name), and per
file its path on the phone, size, time on the phone, SHA-256 and where it
landed. Forgetting a person deletes these rows; the files stay in
Pictures until an admin deletes them in Files.
## Whole-house backup and move (1.6.0)

Settings → System → **Backup & move** (`domovoi/house_backup/`). An admin
saves the whole house to one file in a folder or on a drive they choose,
and restores one, on this server or a new PC. Backups are made only when
someone presses **Back up now**: nothing is scheduled.

**What a backup holds: everything.** The database (every person, voice
sample and voice-ID enrolment, chat, memory, the admin password's hash,
the household token, the sealed guest Wi-Fi password), `~/.domovoi` with
`secret-box.key` (without which the sealed values don't open),
`server-identity.json` (the house identity's private key, which rooms and
phones trust) and `device-token.txt`, the plugins and their data, the
dashboard settings, and the media folders unless the admin leaves them
out. Left out: the models and voices a new install downloads again, logs,
run and update state, and the setup code. The folder the backup is written
to is never read into it.

**Who can make or restore one.** Admins only, enforced by the server: the
security tier (no grace before setup) and a password sign-in within the
last five minutes, as for the house identity backup. A phone's day-long
admin grant never qualifies. The suggested places are removable drives and
a folder in the server's home; any folder must be one Domovoi's account can
write, not a system folder, and not inside `~/.domovoi`.

**The password is optional, never forced.** With one, the file is sealed:
scrypt (n = 2^17, r = 8, p = 1) derives the key, and AES-256-GCM seals it
in 1 MiB chunks, each bound to its place, the file's header and whether it
is the last; a wrong password, an edited, reordered or missing chunk, or a
cut file are refused. **A lost password is a lost backup: nobody can open
it, the Domovoi project included.** The page says so. The password is sent
once in a POST body, used by the job and dropped: never logged, stored, put
in a URL or in the job's state. Without a password the file is a plain tar
that any archive tool opens, and it holds every secret above: the page
says to keep it like a house key. Its list of SHA-256s catches damage, not
a deliberate edit. Whether a file is locked is never taken from the file
alone (R8M-ARCHIVES-3): when a password is given, or the name ends `.enc`,
a file with no lock is refused ("supposed to be locked ... may have been
replaced"), the list of backups says so beside it and offers neither Check
nor Restore, and the page's restore question for a file with no lock says
that anyone who could reach it could have changed it. "Check this backup"
reports a lock as opened only when it opened one, never by the archive's own
header (R8M-ARCHIVES-4). The file is created owner-only (0600) from its
first byte (R8M-ARCHIVES-6), and only plain files are accepted from it, so a
sparse member cannot make the check hash zeros without end
(R8M-ARCHIVES-10).

**Never a half-written backup.** The file is written under a hidden
`.partial` name and renamed only once its manifest (every part's size and
SHA-256) is in and it is on disk. Stopping, a failure or a full disk
delete it. Before starting, the size is estimated and the destination's
free space checked. **Check this backup** reads a backup back in full.

**Restoring replaces the house.** The whole file is checked before
anything changes, and a backup from a newer Domovoi (a migration this one
doesn't have, or a higher version) is refused. The database is restored
into a new database and swapped in by rename; the replaced one is kept as
`<db>_before_restore_<time>` (the newest one only) until an admin drops it.
Each replaced file in `~/.domovoi` is copied to
`~/.domovoi/house_backup/before-restore-<time>/` first (inside the house's
own state folder, which no backup holds and Files never shows; the restore's
staging folder is there too, R8M-ARCHIVES-7; Files also refuses the old
`.domovoi-before-restore-` and `.domovoi-restore-` names beside it). Media files are copied only
where nothing is: a file already there is never overwritten, and media
files on the house but not in the backup are kept (a restore never deletes
files). The database's stored full file paths under the backed-up house's
media folders and `~/.domovoi` are pointed at this house's folders before
the swap, so the first scan doesn't list them twice; a path under none of
them is left as it was and listed in the result. Only regular
files are restored, each path checked to stay inside its own place (no
`..`, absolute paths, links or devices). Restoring runs whatever the
backup holds, including its plugins: restore only a backup you made.
After it, the admins and their passwords are the backed-up house's, and
this sign-in ends.

Logged: that a backup or restore started and finished, its size, whether it
had a password and media. Kept: a row per backup in `house_backups` (when,
whether it worked, its size, the folder, the file name, the reason it
failed), the newest 50.

## Recipes and cooking (1.6.0)

Tools → Recipes keeps the household's recipes (`domovoi/recipes/`, V100),
and a room reads one aloud a step at a time ("let's cook banana bread").

**Who.** Household data, like the lists: reading takes the read half of
the device tier, and adding, changing or deleting a recipe takes the
device tier (the household token or an admin). A guest's browser can't
read or change them. Voice cooks only saved recipes.

**The outbound fetch, only on request.** "Add from link" is the one
thing in cooking mode that uses the internet, and it happens only when
someone presses it (`POST /v1/recipes/import`, at most 10 a minute from
one address). The core asks the internet answer first (under "No" nothing
is fetched, not even a name lookup) and then the outbound-URL gate
(`domovoi/net_safety.py`): http or https only, no name or password in the
address, every address the name resolves to public (never this network,
this house or a loopback), each of at most five redirects checked the same
way, the connection made to the address that was checked, no cookies, at
most 3 MB read. Nothing on the page is run, and nothing else it links to
is fetched except the recipe's own picture, through the same gate, at most
1 MB, and kept only when its first bytes are a JPEG, PNG, WebP or GIF. A
link already saved is answered from the library, without asking the site
again.

**The page is untrusted.** It is parsed in a short-lived `python -I` child
process (`domovoi/recipes/worker.py`) with only the standard library,
killed after 8 seconds, its memory capped and its priority lowered, so a
page built to make the HTML parser slow costs nothing lasting. Only the
schema.org `Recipe` data is read; every string is reduced to plain text
(tags and control characters dropped) and capped before it is stored, and
the dashboard and the room screens show it as text, never markup. The
picture is served back with its sniffed type, `nosniff` and a sandboxing
CSP. A page with no recipe data is refused ("I couldn't find a recipe on
that page."); no model is asked to fill anything in.

**Attribution.** A recipe added from a link always keeps the link and the
site's name, shown on the recipe.

**Cooking sessions.** Which recipe a room (or a chat) is cooking, and the
step, live only in the core's memory: nothing about cooking is written to
the database, and the session ends with "stop cooking", after six idle
hours, or at a restart. While a room cooks, its "next", "repeat" and "go
back" are the recipe's; nowhere else is anything taken from music or the
other commands. A room's screen shows the step (the `room_display`
frame's `cooking` part, and `GET /v1/recipes/cooking/room/{room}` on the
device tier). A timer offered by a step is an ordinary timer, set only on
a yes.

## What leaves your network — and how to turn each thing off

Local-first is the default posture: **Whisper (STT), Ollama (both LLMs),
Piper (TTS), MPD, and the optional Letta chat agent all run on your
hardware and send nothing out.** One setting closes everything in this
table at once: **No, keep everything in the house** (`INTERNET_ACCESS=never`,
[below](#the-internet-switch-what-it-closes-and-what-it-cant)). On a server
that does use the internet, the complete list of things that *can* create
outbound traffic, each with its own off switch:

Every host behind these rows, with the answer that allows it, is in the
[egress inventory](INTERNET.md#egress-inventory) (a test fails when the
code gains a host the inventory doesn't list), and
[Check it yourself](INTERNET.md#check-it-yourself) has the commands to
watch the server's traffic under **No**.

| Traffic | When | Off switch |
|---|---|---|
| **Connectivity probe** — a TCP connection with no payload to `CONNECTIVITY_PROBE_TARGET` (`1.1.1.1:443`) | Every 30 s | Under `never` it doesn't dial. Otherwise keep it on an internet address: it is how the core knows the line is down. |
| **Piper voice download** — one-time fetch of a voice model from Hugging Face. The voices Domovoi offers come from a pinned revision and are checked against pinned SHA-256 digests; any other standard voice name is checked against the digests Hugging Face publishes for it. Nothing that fails the check is kept, the body is capped, and every redirect is re-checked | First use of a Piper voice you don't have locally | Pre-place the `.onnx` in `~/.domovoi/piper_voices/`; after that, nothing to fetch. |
| **Fast-lane model download** — one-time fetch of the streaming recognizer's model (103 MB) from the sherpa-onnx project's GitHub releases, checked against a pinned SHA-256 | Only if you set `fastlane_mode` to `shadow` (off by default) and the model isn't in `~/.domovoi/models/fastlane/` yet | Leave `fastlane_mode` off, or run `python -m domovoi.fast_lane fetch` once on a connected machine and copy `~/.domovoi/models/fastlane/` across. |
| **Whisper model download** — the configured model (and its CPU fallback) from Hugging Face | Only when the model isn't on disk yet: every load tries the local cache first | Download the models while online; under `never` the core also sets `HF_HUB_OFFLINE=1` for itself. |
| **News** — RSS feed fetches, plus SearXNG queries for feed discovery (the SearXNG container is local, but it forwards queries to public search engines) | Daily pre-fetch (default 5 a.m.) and when you ask for news | `news_enabled = false` (master switch); per-person topic fetch is separately opt-in (`news_auto_fetch`). |
| **Web answers** — "check that online", "double-check that", the weather: search queries through the local SearXNG container to public search engines. **The container also fetches on its own every time it starts**, with no query sent: the ClearURLs rule lists (rules1/rules2.clearurls.xyz, raw.githubusercontent.com), a Wikidata SPARQL query, and the radio-browser server list | While the `searxng` container runs. It follows the internet answer: started when **Yes** or **Sometimes** is saved (and by the dev scripts and the Linux update unit), stopped on **No** and at every core start while the answer is No (an answer set by hand in `.env` is never "saved") — which is why **No** stops it rather than only refusing searches; never started at boot | Answer **No**, or stop the container (`docker stop domovoi-searxng`); `DOMOVOI_MANAGE_SEARXNG=0` (process environment) stops Domovoi starting it. Under `never` no query is sent even if it runs, but its startup fetches would be, so leave it stopped. |
| **Chat lookups** — a chat's search words to the local SearXNG (Wikipedia, Wikidata, then its other engines), Wikipedia's own API, the household's own SearXNG or Brave Search (with its key, in `X-Subscription-Token`, to Brave only), and a page a person names (`domovoi/lookup_web.py`, [below](#looking-things-up-chat-lookups)) | Only after the person allows it on the chat's card, or in a chat set to "Allow in this chat", or with **Always allow internet** on (off by default) | Leave **Always allow internet** off and answer **Not now**. Under `never` nothing is sent: the route refuses with 409, and only the manual and an offline library answer. |
| **Podcasts** — the subscribed feeds and the episode files they point at; each show's artwork, fetched once by the server; a show's name to Apple's iTunes search when you subscribe by voice or use Discover | Only for shows you subscribed to, when the poller runs (on for the **Yes** answer, off otherwise) or you press "poll now"; the search only when you ask | `podcast_feed_poller_enabled = false`; unsubscribe from a show to stop fetching it. The browser and the phone load artwork from the server, never from the publisher. |
| **Calendars by link** — a request for each calendar's ICS file at the private address an admin added (Google, Microsoft, Apple, or wherever the link points), with the last answer's ETag/date; nothing else is sent ([above](#the-tiers): the address is a secret, kept in one column, never logged or returned) | Every 30 min (every 2 h under `sometimes`), and when an admin presses **refresh now** or adds one | Remove the calendar (Settings → Household → Calendars). Under `never` nothing is fetched and each calendar keeps its last copy. Phones' shared calendars never use the internet: the phone sends them to the server on the LAN |
| **More fonts** — the list of open-licence font families (GitHub's API for the google/fonts repository's folder listing, then each family's `METADATA.pb` from raw.githubusercontent.com) and, for a family an admin adds, its licence file and font files (`web/backend/api/fonts.py`). Nothing about the house is sent: no document, no name, only the requests for those public files | Only when an admin opens "More fonts" (Settings → Documents → Fonts; the list is then kept for a week) or adds a family | Don't use it: the bundled fonts never need the internet. Under `never` the button is greyed and the server refuses with the turned-off reason before asking GitHub. |
| **Library enricher** — audio fingerprints (Chromaprint → AcoustID, with the AcoustID key, over HTTPS since 2026-10-17: pyacoustid's own default is plain HTTP; with the optional Shazam add-on, `shazamio`, a Shazam audio signature of the file when AcoustID has no answer) and metadata lookups (MusicBrainz) to identify/clean up untagged music files. An answer that shares nothing with the names the file already has is not used (`disagreed`). Settings → Advanced's **test the key** sends the key with one made-up fingerprint (`library_enricher.KEY_CHECK_FINGERPRINT`, never one of your files) | Background, when unenriched tracks exist; the test only when an admin presses it, never under **No** | `library_enricher_enabled = false`. Note: fingerprints of your files go out; the files themselves never do. |
| **MusicBrainz year and genre** — for a library track whose own tags give no year or no genre but which has a MusicBrainz recording id (from song recognition or a provider download), `GET musicbrainz.org/ws/2/recording/<id>?inc=genres+artist-credits+releases+release-groups` for its first-release date and genres (the recording's, else its album's, else its artist's — all in that one answer, so no artist id is ever sent; a recording on so many releases that the answer is over 2 MB is asked once more with `inc=genres+artist-credits`, V052). **Only the recording id** (a public MusicBrainz identifier, checked to be one before it is sent) and the User-Agent leave the house: no title, artist, file name or anything about who listens (`domovoi/workers/library_year_fetch.py`, V050, V052) | Background, a batch of at most 25 every 30 s at one request a second through the same paced client as every other MusicBrainz call, only while the connectivity probe reports online, once per recording (a recording asked for its year before V052 is asked once more, for its genre); a 503/429 or no answer pauses it | Follows song recognition: `library_enricher_enabled = false` stops it before its next request, and it never runs under **No**. The genres and years read from your files' own tags (the Genres tab) never leave the house. |
| **MusicBrainz alias lookup** — artist names from your library are searched on musicbrainz.org for the spoken names people use for them ("Tec 9" for Tech N9ne), so a spoken request finds a stylized name. The names sent are the library's artist credits, **including the "Artist" part of an untagged file named "Artist - Title"** (a home recording "Grandma Edith - Happy Birthday" would send "Grandma Edith"). Only stage names are kept: legal names, a person's names sharing a word with one, non-English and non-Latin forms and, for a person, names that don't sound like the stage name are dropped and never stored; for a band (a MusicBrainz group) its other names are kept, which may include members' or family names ("The Farriss Brothers" for INXS) (`domovoi/workers/library_alias_fetch.py`) | **Only if you opt in** — off by default. Then one search per artist (a library of a few thousand tracks takes on the order of an hour and a half the first time), one request a second through the same paced client as every other MusicBrainz call, only while the connectivity probe reports online, and afterwards only for artists added to the library | On when the internet answer is **Yes** or **Sometimes**; set `music_alias_fetch_enabled` off (Settings → Advanced → Library → "Look up other names on MusicBrainz") to keep it off anyway; switching it off stops the fetch before its next request. A fetched name can be removed from a track's "also called" list by anyone and is never fetched back. |
| **ListenBrainz similar artists and song popularity (Up next)** — the **MusicBrainz ids** of the library's artists (similar artists: `GET labs.api.listenbrainz.org/similar-artists/json`) and of its songs that have one (popularity: `POST api.listenbrainz.org/1/popularity/recording`, a read with no account or key, 100 ids a request) go to ListenBrainz, with a User-Agent naming the project. No title, name, file, play history or person. The answers (similar artists with a score, listen and listener counts) are stored in `artist_similarity` / `recording_popularity` (V056) and read by the Up next picker from the database: **building or extending a queue never makes a network call**, cache miss included (`domovoi/workers/listenbrainz_fetch.py`, `domovoi/clients/listenbrainz.py`; `tests/test_up_next_offline.py`) | Two switches, each its own. Similar artists: on when the internet answer is **Yes**, off for **Sometimes**, **No** and while unanswered. Popularity: on for **Yes** and **Sometimes**, off for **No** and while unanswered. Then a background job only, at most one request a second, a small batch a minute, only while the connectivity probe reports online; each artist again after 90 days, each song after 30; a 429/503 pauses it | Settings → Household → Music mix (or Settings → Advanced → Library): `music_similar_artists_enabled`, `music_popularity_enabled`. Switching one off stops it before its next request and deletes what it fetched; Up next then works from the library alone. |
| **LRCLIB synced lyrics** — for library songs with no timed lyrics of their own (no `.lrc` next to them, none in their tags), the song's **title, artist credit and primary performer, album and length in seconds** go to lrclib.net, which answers with its lyrics, timed when it has them; and, for a song asked for by words the library doesn't have, the title and artist of up to three guessed songs ([Lyrics](#lyrics-household-tier-only)) (`domovoi/workers/lyrics_fetch.py`, `domovoi/clients/lrclib.py`; [Lyrics](#lyrics-household-tier-only) above) | **Only if you opt in** — on when the internet answer is **Yes** or **Sometimes**, off for **No** and while unanswered. Then about one request a second (several hours the first time for 5,000 songs, about a night, longer when LRCLIB asks it to slow down), only while the connectivity probe reports online; a song LRCLIB didn't have is asked about again after 4, 8 and then 16 weeks | Set `lyrics_lrclib_enabled` off (Settings → Advanced → Library → "Synced lyrics from LRCLIB") to keep it off anyway; switching it off stops the lookup before its next request. Lyrics in `.lrc` files and in the songs' own tags never need it. |
| **Cover Art Archive** — for an identified library song (song recognition's checked match, a "Needs review" choice, or the file's own MusicBrainz id), the album's MusicBrainz release or release-group id goes to coverartarchive.org, which redirects to archive.org's storage; the front cover that comes back is written into MP3 and FLAC files (with Undo) or kept in Domovoi's own copy (`domovoi/workers/library_cover_art.py`; [Music files Domovoi changes](#music-files-domovoi-changes-cover-art-and-the-duplicates-trash)) | **Only if you opt in** — on when the internet answer is **Yes** or **Sometimes**, off for **No** and while unanswered. About one request a second, only while the connectivity probe reports online; a song the archive has no cover for is asked again after 30 days or after **Rescan library** | Set `library_cover_art_enabled` off (Settings → Advanced → Library → "Cover art from the Cover Art Archive"); switching it off stops it before its next request. |
| **Face models** — one-time fetch of OpenCV Zoo's YuNet (face detection, MIT) and SFace (face embedding, Apache-2.0) from `media.githubusercontent.com`, each pinned to one commit, its size and its SHA-256; a file that doesn't match is never used ([Faces and people](#faces-and-people)) | Only after an admin turns on **Recognize faces** (off by default), and only while the files aren't on the server | Leave faces off. Under `never` nothing is fetched and faces stay unavailable; or place the two pinned files in `~/.domovoi/face_models/` yourself. |
| **Satellite setup AP** — a portal-onboarded satellite hosts a WPA2 network with a per-device key until it is provisioned | Only while unprovisioned; it drops the moment credentials are accepted | The key is printed on the device. Plain HTTP over WPA2 is deliberate: a self-signed certificate would train customers through a security warning while typing their Wi-Fi password. The house PSK goes phone→device and never transits the server. The portal's server-address field takes a `ws://`/`wss://` address on an RFC 1918 range or a `.local` name only (the satellite hands its pairing token to whatever it dials), its form body is capped at 8 KB and refused with a 413 before it is read, and the confirmation page shows the resolved address. The network name is checked on both join paths (1-32 bytes, no control characters, no quote or brace) before it touches a root-owned configuration; the wpa_supplicant fallback (used only where NetworkManager is absent) writes `ssid=` as hex and `psk=` as the derived key, and never the passphrase. |
| **Satellite approval** — a portal-onboarded satellite waits for a human before it is paired | Every first connection from a device presenting a setup code | Type the satellite's six-digit code into the approval card. The dashboard never shows you the code — it is on the device, which is what ties the request on screen to the unit in the room. The server compares it and allows five attempts per room per five minutes. A device that brings a code must bring six digits (or the four that satellites set up before 2026-09-22 were given and still say), or nothing is parked (a request no code could ever approve would only take the name away from the real device). The first device to park holds that room name for three minutes, or until someone approves or rejects it; a different device asking for the same name inside that window is refused as a conflict (`approval_conflict`), and after it the newcomer's request **replaces** the parked one — its token and its own code together, so the code the operator hears from the device in the room is still the only one that approves anything. Being first with an unapprovable request therefore delays onboarding by minutes; it no longer blocks it until someone presses Reject (CORE-22). This is what replaces trust-on-first-use for that path; `SATELLITE_PAIRING_STRICT` still governs tokenless connects. A device set up with the server address left blank never sends its code at all: it checks the approval itself ([Asking every house](#asking-every-house-an-approval-the-device-can-check-140)). |
| **Version check / pull** — `git fetch`/`pull` against the GitHub repo; for a new release, its signed `DomovoiSetup.manifest.json` and `.sig` from the GitHub release (each at most 64 KiB, github.com and its release-asset hosts only) | The check: once a day and at start when the internet answer is **Yes** and **Check for updates by itself** is ticked (the default), else only when someone presses **Check for updates**. The pull: only when an admin presses **Update Domovoi** | Untick **Check for updates by itself**, or answer Sometimes or No, and don't click. Nothing is ever installed by itself. Under `never` both buttons are greyed and the core answers with the turned-off reason without running git. The follow-up **restart** is admin-gated and can only work if you granted the sudoers line in [LINUX_HOST.md](LINUX_HOST.md). A plain restart bounces systemd units and reaches no network. With the update unit installed it also re-syncs Python dependencies from PyPI (and the PyTorch CPU index) when the pull changed them, and rebuilds the MPD image (Debian's package mirrors) when that changed; it rebuilds the wake-word trainer image when that changed (on a box that built one) and, on an NVIDIA box, installs the NVIDIA Container Toolkit while it is missing (rows below). |
| **Recipes from a link** — the page of a recipe someone adds on the Recipes page, and the recipe's picture: plain requests with no cookies, nothing about the house (`domovoi/recipes/fetch.py`, through the outbound-URL gate: public addresses only, redirects re-checked, at most 3 MB, the picture at most 1 MB) | Only when someone presses **add from link**; never on a schedule, never by voice | Don't add recipes by link (type them in, or paste Cooklang). Under `never` the page is never asked for and the Recipes page says the internet is off. |
| **Media acquisition** — provider plugins fetching from external sources; add-by-URL fetches the URL you gave | When you ask for something the library doesn't have, or add by URL | Don't install provider plugins / uninstall them; add-by-URL is governed by the outbound-fetch tier above. |
| **Radio streams** — fetched by the core, for a room's music player (MPD container) or the dashboard's browser player | While you're listening to an internet station (bundled radio plugin, or a plugin that plays a URL through `sdk.playback`). MPD also resumes whatever it had queued after its container restarts | Don't play internet radio; FM/SDR paths in the same plugin are local RF. Under `never` no internet URL is handed to MPD, a room playing one is stopped and internet entries are removed from every queue (at the switch and at every core start), and an open relay is cut off. Since 1.5.0 a room's player never fetches an internet station itself: the radio plugin hands it a one-use relay URL on the core (`/v1/player-relay/<token>`, the core's player relay any plugin can use, SDK 1.17), and the core makes the only request to the station, through the outbound-URL check with every redirect hop checked and pinned to the address its check judged, and passes the audio on. A station that answers the core's first look with audio and a later request with a redirect into the house is refused at the relay, and nothing plays (M11, review of 2026-11-22; before 1.5.0 the player made its own request and followed its own redirects). The token is random, good for one connection, opened within 30 seconds, bound to one room and one station, and served only to the address that room's player calls from; a new play in the room ends the old relay. The relay passes audio only (no playlist, which the player would open entry by entry), judged by the bytes and not the type the server claims (R7-MEDIA-1, round 7): the start must be an audio container or stream it recognises (MPEG audio or ADTS frames, ID3 and what follows the tags, Ogg, FLAC, WAV, MP4/M4A, Matroska, AIFF, ASF and a few more; for a plugin's file also video containers), and the player's probe window must carry no manifest, playlist, XML or HTML marker (HLS, DASH, IMF, SDP, ffconcat, PLS, XSPF, ASX, SMIL), since the player's decoder would open the URLs written in one from the player's container; a seek into a file whose start the relay hasn't seen looks at the start first. A downloaded podcast episode is held to the same check before it is kept under its audio name, and a plugin's local file before it is served. The room players' own inputs for other protocols (ffmpeg's, mms, smb, nfs) and their playlist readers for remote lists (m3u, pls, xspf, asx, rss) are off in `mpd.conf`. The relay reads no faster than 512 KiB/s after an 8 MiB start, ends after 24 hours, and passes the station's ICY title blocks through unchanged so "now playing" still names the song. **No raw internet URL sits in a room's queue** (L20, review of 2026-11-23): every add to a player's queue, whatever asks for it, refuses an internet address that is not a relay URL the core minted (the tuner's stream and anything else on this network still go in), and `sdk.playback.play_url` puts a raw internet URL through the relay first. At core start, after every start of a room's player and when a player is seen to have restarted, each room's queue is checked: an internet entry that isn't relayed is rewritten to a fresh relay URL for that room when the core can tell what it was (its relay record, or the room's play history: a station or a plugin-played file), else removed; a relay URL with no record (it can never play) is removed, and one made for another room is made again for this one. The log names a hash of an address, never the address. A group hand-off makes each relay entry again for the receiving room (tokens are bound to one room and never copied) and refuses a raw internet URL. A relay URL stays in a queue longer than a token lives, so each minted token leaves a record core-side (room, station or file address, kind; in memory and in an owner-only file under `~/.domovoi/player_relay/`, keyed by a hash of the token): when the token's grant is gone (its one connection spent, a file's hours up, a core restart), the request is admitted again only from that room's player's address while that player has this very entry as its current song, playing or paused. So a station resumed after a restart, or after a long pause, plays through the relay again, and a stop still ends the stream at once. The open reads (the status snapshot, the dashboard's now-playing, the room queue a guest can read) show a relay entry with the token replaced by a hash of it (L23), and the play history records the station's own address, not the token. FM is not relayed: the player reads the tuner's own listener on this machine. On a development box running the core natively on Windows or macOS (Docker Desktop) the player's connection arrives from loopback, so there the token alone binds it. A plugin playing a finite file through the same relay (`kind="file"`) gets a token good for byte-range requests (a seek, a resume) for 6 hours from minting rather than one connection, the first within 30 seconds; every request re-checks the room's token, the caller's address and the internet answer, a newer request ends the token's earlier stream, and no ICY is asked for. A request from another address, or one carrying a forwarding header (`X-Forwarded-For`, `Forwarded`, `X-Real-IP`; a local process could otherwise claim the player's address through the server's loopback-trusting rewrite), is answered 404 and changes nothing (L23, L24 of the review of 2026-11-23: the token is readable on the open now-playing reads, so a stranger presenting it no longer ends the room's stream; the access log blanks it). The relay asks for identity and refuses any `Content-Encoding`, reading the station's raw bytes in chunks of at most 16 KiB, so a few kilobytes of nested gzip can't become hundreds of megabytes in the core (H2). The station has 15 seconds to answer with its headers and first bytes (else 504), a running stream ends after 30 seconds without bytes, and a stop or internet set to No ends a stalled read within 2 seconds (M4). A relay is minted only for a room that has a music player, after the outbound check (L25). |
| **Radio detectors and lookups** — ICY "now playing" polls of favorited internet stations, short clips of them to Shazam, station-directory searches (radio-browser.info), an FM favorite's call sign to find its simulcast, the FCC import | While favorited internet stations exist (detectors), and when you search, favorite FM or import | `RADIO_SAMPLER_ENABLED=false` / `RADIO_ICY_POLLER_ENABLED=false` in `~/.domovoi/plugins/radio.env`. Offline the sampler samples only house-network streams, against your own library. |
| **Video-satellite kiosk browser** — Chromium's own background traffic | Never: the kiosk is launched with `--disable-background-networking`, `--disable-component-update`, `--no-pings` and `--disable-domain-reliability` | Nothing to do. The page itself talks only to the Domovoi server. |
| **Wake-word base models** — one-time openWakeWord model download (GitHub release assets) | At install, with the other install-time downloads (`scripts/linux/provision.sh`, its `piper` step, which the Windows and Mac installers run too), whatever the internet answer; never fatal. Else when an admin refreshes the satellite media cache on the server; on the Pi only for a card prepared with offline off | One-time. Every file is checked against pinned SHA-256 digests on the server and again on the Pi; a mismatch is deleted, never loaded. Under `never` the server refuses the refresh (the install still fetches them: that answer is for later, and a box with no internet at all is set up from the offline kit). |
| **Domovoi's published wake word** — `domovoi_v1.onnx` from the `domovoi-v1` release of github.com/coders-farm-official/domovoi-wake-word-models (a tag that never moves), held to its pinned size and SHA-256 (`domovoi/wake_default.py`) | At install, with the other install-time downloads (the `piper` step), whatever the internet answer; never fatal. When the core starts while it is the household's wake word and isn't here yet (an install that couldn't fetch it), when an admin picks it or presses **Download now** (Settings → Voice → Wake words), and when a room waiting for it connects (at most every 15 minutes after a failure) | Set the household's wake word to Hey Jarvis or a trained word. Under `never` the core requests nothing (the install still fetches it): without it new rooms wake on Hey Jarvis and the card says why. A copy that doesn't match the pin is deleted at start and never served to rooms. |
| **Wake-word training** — the trainer image's build (Docker Hub's base image, two GitHub repositories, PyPI packages, GitHub release assets, Ubuntu's package archive) and its training data (Hugging Face `davidscripka/openwakeword_features` and `MIT_environmental_impulse_responses`, openWakeWord's background-clip zips on Backblaze B2, and LibriSpeech's two test sets from openslr.org for the false-wake test): about 23 GB, once | Only after an admin turns training on in Settings → Voice → Wake words: the build and the data download then, a rebuild by the Linux update unit when `scripts/wake_word/docker` changes, and a training that finds its data missing. All of it from inside containers, outside the core's outbound-URL check ([details](#wake-word-training-the-gpu-runtime-the-trainer-image-and-what-it-downloads)) | Don't turn it on. Under `never` the card refuses, every training is refused before it starts, and the update unit doesn't rebuild; answering `never` stops a setup job's build or download and the update unit's rebuild that are already running. |
| **NVIDIA Container Toolkit** — NVIDIA's apt repository (`nvidia.github.io`) | Only on a Linux server (or the Windows install's distro) where an NVIDIA GPU is visible: at install, and at an update or Restart while it is missing; `apt upgrade` afterwards, like any package | `DOMOVOI_MANAGE_GPU_RUNTIME=0` in `/etc/default/domovoi-update`. Under `never` the update unit downloads nothing (the install itself still does, as for every package it installs). |
| **Debian's installer image** — the amd64 netinst (793 MB) from `cdimage.debian.org`, kept only if its size and SHA-256 are the pinned ones, for old computers' room sticks; and `xorriso` from Ubuntu's archive on a server installed before it (the update unit) | Only when an admin presses **Prepare the stick** and the image isn't on the server yet (it is kept for the next stick). The old computer itself then downloads Debian's packages and the satellite's libraries while it sets up, as a Linux laptop does | Don't prepare a stick. Under `never` it is refused unless the image is already here, and the update unit installs nothing. |
| **The offline kit** — a USB stick image of everything an install would download (Settings → System → Offline kit): the release's files from GitHub, Ollama, the pinned AI models (Ollama's registry), Whisper and the voices (Hugging Face), the Python packages (PyPI), Ubuntu's and Docker's packages and images (a package-mirror container and Docker Hub), the WSL and Mac parts, each held to its pin ([below](#the-offline-kit)) | Only when an admin presses **Make the kit**, and only for what the server doesn't hold yet | Don't make a kit. Under `never` nothing is fetched: a kit is made only from what the server already holds, else the card says what is missing. |
| **The Android app for phones** — the APKs `android/release.json` names, from this project's GitHub release, each held to its pinned size, SHA-256 and signing certificate (`domovoi/android_app.py`; [below](#the-app-from-your-own-server-the-join-page)) | At install, with the other install-time downloads (`scripts/linux/provision.sh`, the `phone-app` step, which the Windows installer runs in its distro too), whatever the internet answer; never fatal (owner decision 2026-11-15). Else when an admin presses **Download the app to this server**; afterwards, under any answer but **No**, the newer release an update names, once per start, held to the same pins and signature | Installing needs the internet (an install without it finishes without the app and says so). After that, don't press it, or drop the APKs in by hand. Under `never` the dashboard's download and the refresh are refused. |
| **Admin downloads** — Ollama model installs (the Ollama registry), plugin installs (GitHub, PyPI), **Refresh caches** for satellite media (PyPI, Docker Hub, Debian's mirrors, GitHub), and the spare-device card's **get the Windows files** (python.org, PyPI) and **get the Linux Python** (python-build-standalone's GitHub releases), each file held to its pinned SHA-256 | Only when an admin starts one | Don't start them. Under `never` they are refused. |
| **Plugins** — a plugin's own requests | Whatever the plugin does; its install screen says | Requests made through the SDK's HTTP client (`sdk.http`, or the web host's `http()`) and streams played through `sdk.playback` are refused under `never`; a plugin that opens its own connections (raw HTTP, its own downloads, `docker pull`) is outside the switch. Settings → Privacy → Internet lists every enabled plugin whose manifest asks for the network. |
| **Satellite plugin payloads** — a plugin's `[satellite]` system packages, installed by the satellite's root helper | When an enabled plugin declares `apt_packages` (none of the bundled ones do) | Under `never` the payload manifest marks each plugin `offline` and the helper installs from the satellite's local package caches only (`apt-get --no-download`); a satellite whose helper predates that leaves the apt work for later. |

Turn off news and the enricher, leave the MusicBrainz alias lookup and
the LRCLIB lyrics lookup off (both are on for **Yes** and **Sometimes**),
turn the podcast poller off or don't subscribe to podcasts (it is on for
**Yes**), skip provider plugins, and
Domovoi's steady-state outbound traffic is **zero**, apart from the
connectivity probe (a TCP connection with no payload to
`CONNECTIVITY_PROBE_TARGET` every 30 s) and the radio plugin's detectors
while you have favorited internet stations. A chat looks something up only
after a person allows it, so it adds nothing on its own. Answer **No** and
it is zero, probe included. The
[touchpoint table](INTERNET.md#every-touchpoint-and-how-to-turn-each-off)
lists every outbound touchpoint, and [INTERNET.md](INTERNET.md) covers a
server that has internet, one that only sometimes does, and one that never
does.

**If you turn AI features off** (Settings → Chat & AI → Models), nothing in Domovoi
asks a language model. Chat takes no new text, picture or document; a
question no command answers gets a fixed line; the web-answer row above
("check that online", the weather) says "I can't look that up with AI
turned off" instead of searching; the news briefing is read as headlines,
not summarised; and the memory extractor does not read conversations.
Voice commands, speech recognition, the voices and the wake word keep
working, and none of those sends anything out. Things that need no model
keep working too: saving or printing a draft a chat already wrote, a
phone's "ask the home server" for a PDF's text, and chat lookups (the
lookup route doesn't follow the AI switch).

### The internet switch: what it closes and what it can't

`INTERNET_ACCESS` (`always` | `sometimes` | `never`; Settings → Privacy → Internet)
is read from the process environment first, then `domovoi/.env`, by both
the core and the web process, through one module (`domovoi/egress.py`).
An answer pinned in the environment is shown read-only in the dashboard,
so the two processes can never disagree. Unanswered means exactly the
behaviour before the switch existed.

**What `never` closes** — every way the server itself reaches past your
network:

- the connectivity probe (it stops dialing; the state reads "turned
  off");
- every fetch that goes through the outbound-URL check above: news and
  podcast feeds and episodes, podcast artwork, radio streams, ICY polls,
  add-by-URL, a model registry;
- the paths that never went through that check: SearXNG searches (the
  container is local, the engines it asks are not),
  Piper and Whisper downloads (`HF_HUB_OFFLINE=1` is set for the core),
  the fast-lane model, wake-word training (turning it on, which builds
  the trainer image and downloads its data, and every training), the
  library enricher
  (AcoustID, Shazam, MusicBrainz), the MusicBrainz name lookup, the
  LRCLIB lyrics lookup, Apple's iTunes search, "More fonts", the radio plugin's
  directory, simulcast and FCC lookups and its Shazam step,
  `git fetch` / `pull`, plugin downloads from GitHub
  (and PyPI: pip runs with `--no-index`), the satellite media cache
  refresh, Ollama model pulls from a public registry, building the
  music container image, and (Linux update unit) an update that would
  re-sync Python dependencies or rebuild that image, which is refused
  before anything is touched, and the unit's rebuild of the wake-word
  trainer image and install of the NVIDIA Container Toolkit, which it
  skips;
- internet streams in the rooms' music players: MPD fetches a queued URL
  itself, so none is queued (`sdk.playback.play_url` refuses it), and
  existing ones are stopped and removed from every queue when the answer
  becomes `never` and at every core start;
- transfers already running when the answer changes: the radio stream
  relays (the browser player's and the rooms' players'), a model pull and
  a podcast episode download stop;
- plugins' requests through the SDK's HTTP client (`sdk.http` in the core,
  the web host's `http()`), which refuse any non-local URL;
- the SearXNG container, which is stopped when the answer is saved and
  again at every core start (its startup fetches, above, would otherwise
  go out each time `restart: unless-stopped` brings it back).

**What `never` can't see:** a language model server (`OLLAMA_URL`) that
isn't on your network, or an Ollama cloud model (a name ending in
`-cloud` or `:cloud`), which Settings → Privacy → Internet warns about; and a plugin's own
connections that bypass the SDK.

A refusal is never recorded as "this is broken": no feed is marked
invalid, no episode failed, no track "no match", no station unreachable.
Switching the answer back picks everything up where it was.

**How a refusal looks:**

- an HTTP route that would reach the internet answers **`409`** with
  `{"detail": "internet access is turned off for this box (Settings → Privacy → Internet)"}`
  and the header **`X-Domovoi-Refusal: internet-off`**, so a client can
  tell it from any other 409;
- the plugin installer keeps its own envelope: `422` with
  `detail.error.code` = `internet_off`;
- the version check and pull answer `{"ok": false, "error": <that reason>}` /
  `{"pulled": false, "error": <that reason>}` without running git;
- the voice says "I'm set to stay off the internet, so …";
- the dashboard greys the control with "needs internet · Settings →
  Internet" (greyed, not hidden, so the household can find it again).

**What it can't close**, because it isn't the server:

- **browsers and phones** — they reach Domovoi on your network, but a link
  someone opens, or a picture pasted into a document from a website, loads
  from wherever it points. A phone chat away from home (or when the home
  server can't be reached) can look things up on Wikipedia, or the
  person's own search, by itself, after its own allow card; at home it
  respects `never` and doesn't go around it;
- **the satellites' operating system** (Raspberry Pi OS): time
  synchronisation with public NTP servers, and the package install a
  satellite runs on its second boot while it is being set up. The Domovoi
  client on it talks only to the server;
- **Docker, Ollama and the host operating system**, which check for
  their own updates;
- **a plugin that opens its own connections** instead of using the SDK's
  client (its install screen lists what it does).

For a house where nothing should reach out, block the server (and the
satellites, once set up) at the router as well.

## Server identity (which core a satellite belongs to)

Pairing, above, protects the **server** from a device pretending to be one
of your rooms. Server identity is the other direction: it protects the
**device** from a host pretending to be your core.

It matters because the satellite runs that core's code. A satellite whose
address is the `auto` sentinel sweeps its own /24 and keeps whatever
answers `GET /v1/health` like Domovoi; the core it settles on can then push
a self-upgrade, and a plugin payload whose `post_install` runs as root. The
per-file sha256 in the code manifest proves the bytes arrived intact — it
says nothing about who sent them, because the same host served the
manifest.

**The install has a key.** The core generates an Ed25519 key pair the first
time it needs one and keeps it at `~/.domovoi/server-identity.json`
(mode 0600). Its **fingerprint** — `SHA256:<base64 of sha256(public key)>`,
the shape ssh prints — is shown under **Settings → About** and is the
string you can compare by eye.

**A prepared card is baked with it.** Preparing satellite media writes the
public half to `domovoi/server-identity.json` on the boot partition and
records the fingerprint in `build-info.json`. First boot installs it
root-owned at `/etc/domovoi/server-identity.json`, and adoption copies the
fingerprint into `[satellite] server_fingerprint` in the device's
`config.toml`. The satellite user can read all of that and cannot forge the
root-owned copy — and the root-owned copy is the one the device trusts.
`config.toml` belongs to the satellite account, so a `server_fingerprint`
there that disagrees with `/etc/domovoi/server-identity.json` is logged at
ERROR and ignored; it is consulted only on a unit that has no root-owned
pin (hand-built, or a card from before server identities). Otherwise a
shell as that account could point every trust decision below at a core of
its own by editing one line.

**What the fingerprint then buys, on every boot and every reconnect:**

| Moment | Check |
|---|---|
| finding the server (its name, then the last-known address, then the sweep) | a host is only a candidate if it signs a nonce this probe just invented — and the `host:port` the probe dialed — with the key that hashes to the pinned fingerprint. A name (`domovoi.local`, or one the core listed in its `ready`) is resolved **on the satellite** and only the addresses it resolves to are dialled and challenged, so the proof binds to an address and a name answered by an impostor over mDNS gets nowhere; a unit with nothing pinned and an address someone typed never looks a name up at all |
| before each connect | the same challenge, again — an address written down months ago can be answered by something else today |
| code upgrade | `/v1/satellite-code/manifest.sig`, verified before a single body is fetched; a bad signature writes nothing, and so does a list whose serial is behind the last one this device accepted |
| plugin payloads | `/v1/satellite-plugins/manifest.sig`, same rule — these are the files whose `post_install` runs as root. The verified envelope is saved beside the mirror, and the root helper verifies it again itself (see below) before it stages or runs anything |
| sounds and wake models | `/v1/sounds/manifest.sig` and `/v1/wake-models/manifest.sig`, same envelope; every clip and model body is checked against the signed list before it is written. Nothing here is executed, but these are what the room says and what it listens for. A phone in room mode also takes the openWakeWord base models from `/v1/wake-base/manifest.sig` the same way, each body checked against the list AND the pins the core holds |
| clock and zone | the root helper takes its time source from the root-owned pin, not from an argument the satellite user chose, and makes the server sign for the pinned address before copying its clock |

**The proof names the address.** A signature over a nonce alone proved
that *some* holder of the key had seen the nonce — so a LAN host that
forwarded `/v1/health` to the real core and handed back its answer passed
every check above, and, being probed before the core in a nearest-address
sweep, could be written down as "the server" and sit between the room and
the core for good. The satellite now sends `?challenge=<nonce>&addr=<host:port
it dialed>`; the core signs `domovoi-health-v1\n<nonce>\n<addr>` **only
when that address is one of its own** (an interface address, loopback, or a
name or address the operator listed in `TRUSTED_HOSTS` — names are never
resolved to decide, because on a LAN a name is answered by whoever is
quickest), and the satellite accepts only an answer that names the address
it dialed. A relay's address is refused by the core; an answer signed for
the core's own address is not the one the satellite dialed; a stripped
question gets the unbound answer, which a pinned device refuses. A
household whose satellites reach the core by a name, or through a NAT or a
port-forward whose outside address the core does not own, lists that
address in `TRUSTED_HOSTS`; the core logs every refusal with that advice.
The proof binds only to a name listed **exactly**: a wildcard entry
(`*.local`, `*.lan`) keeps working for the `Host` check above, but the core
signs for no name it matches (REV-08) — on a LAN anyone can claim
`evil.local` over mDNS, and a wildcard would have signed for that relay
too.
The nonce and the address are restricted to URL-safe characters on the
core, because a nonce that could carry a newline would let an unbound
signature over `nonce\naddr` pass as a bound one.

**The port is part of the address (1.4.0).** An address this box owns, a
loopback or `localhost` is signed for only at the port the question
arrived at — the port the core listens on. Before, the port was ignored, so
anything else listening on the server's own machine at another port and
forwarding to the core (a relay any local account could start) got a
signature for its own `host:port` and passed a pinned device's key check.
A `TRUSTED_HOSTS` entry with a port matches that port only; one without a
port is the operator's word for any port.

**Addresses the host vouches for (1.3.0).** A core that runs inside a VM
or a NAT'd distro is reached at the HOST's LAN address, which no interface
of the core owns, so the core would refuse to sign for it. The machine
hosting the core can vouch for such an address
(`server_identity.VOUCHED_ADDRESS_SOURCES`, checked after the interface
check): today the one source is the root-owned network-name report the
host already writes (`/var/lib/domovoi-windows/lan_name.json` under
DomovoiHost; a Mac host adds its own file to the same list), which is
believed only while root owns it and its folder alone. Only IP literals
count — a source cannot vouch for a name — and an address no source names
is refused exactly as before. A source must be something only the host
(root) can write: an address in it is one the core signs its identity for.
Since 1.4.0 a bare vouched IP counts at the core's own port only (a
forward that keeps the port, like DomovoiHost's); a source whose forward
changes the port vouches for it as `ip:port`.

**Why a room couldn't join is said on the dashboard (1.3.0).** When the core
refuses to sign for the address a room dialled, or refuses a room's hello
for a reason only the server knows (paired with a different device, no
pairing key under strict pairing, two devices asking for one name, too many
requests from one address, a code no device uses), it keeps one plain line
about it in memory (`domovoi/join_problems.py`), and Settings → Rooms shows
the newest five to admins (`GET /v1/admin/satellites/join-problems`, admin
read). Bounded because most of these are reached by unauthenticated
traffic: five lines, one per kind and subject, a repeat bumps a count, a
day's age drops a line, a restart clears them. The address in a line is the
one the device SAID it dialled (validated to `host:port` characters) — text
for an admin to read, never anything the core acts on.

One line is the server's own inference (1.4.1): an address that has this
server sign its identity for the address it dialled, and then opens no room
socket for two and a half minutes, is a room set up for a different server
(another house, or this one before a reinstall gave it a new key). It is
text only: the device's pin is untouched, nothing the server says can move
it, and the only way to bring it over is setting it up again. Only an IP
address is ever named, and never a loopback address or a trusted proxy with
no forwarded address, which stand for every device at once.

**A signed list says when, not only who.** Every `manifest.sig` envelope
carries `issued_at` and a per-channel `serial` that only grows when the
list changes, under a second signature (`signature_v2`), and a satellite
remembers the last serial it accepted on each channel
(`~/.domovoi/manifest-serials.json`; the root helper keeps its own record
for the payload channel in `/var/lib/domovoi/plugin_payload_serial.json`).
A genuine envelope recorded earlier and served again is refused as older
rather than installed as new, which is what closes replaying a
superseded tree or re-running a superseded root `post_install`. The core
keeps the original `signature` over the list for the transition: a
satellite still on earlier code verifies that one, takes the new code
with it, and verifies `signature_v2` from then on. The core serves both
until every room has taken the new code; a later release drops the old
form. The core's own serials live beside its key in
`~/.domovoi/manifest-serials.json` as `max(previous + 1, now)`, so losing
that file still moves forward — which holds only while no serial runs
ahead of the clock. The sounds channel serves one list per voice, chosen
by an open `?voice=`, and while every voice shared one serial a LAN host
alternating two voices minted a new serial per request and pushed it
ahead of the clock by its request rate (V-st-01); a later lost or
restored store would then mint below what pinned satellites remember, and
they would refuse the sounds lists until the clock caught up. Since
2026-10-08 each voice's list keeps its own serial (minted only when that
list changes, from the channel's highest), a name with no rendered clips
shares one entry, and a satellite remembers the sounds serial per voice
too, so switching voice and back is not mistaken for a replay. What is
still not signed is which voice a list belongs to: a host on the path can
serve one genuine voice's signed list in place of another's (a greeting
in the wrong voice, never a clip the server did not render).

**Root checks the list itself.** `domovoi-apply-payload` used to run
whatever the satellite account's mirror held under a slug the account's
request named, trusting that account's process to have verified where the
mirror came from. On a device with the root-owned pin it now reads the
saved envelope, verifies it with the root-owned verifier
(`/usr/local/lib/domovoi/domovoi_ed25519.py`) against
`/etc/domovoi/server-identity.json`, takes each slug's packages and
script from the *signed* `meta` (the request only names slugs; a request
asking for other packages is logged and ignored), stages only files the
signed list names and only when their bytes hash to what it says, and
refuses an envelope whose serial is behind the last it applied. Without a
root pin there is nothing to check against and the helper behaves as it
did, and says so in its log. Root helpers under `/usr/local/sbin` are
installed at prepare time and are **not** refreshed by a code upgrade, so
a card prepared before this change keeps its earlier helper until it is
re-prepared; on such a unit the account is still kept from choosing the
server by the client code it receives on its next upgrade (the root pin
wins over `config.toml`), but the helper itself re-checks nothing.

**A discovered address is not configuration.** It waits in
`~/.domovoi/pending-server.json` and is written into `config.toml` only once
the core answers `ready` — which happens only after someone approved the
device on the dashboard. A wrong answer during a sweep is no longer
permanent.

**Verify if known, not verify always.** A device prepared before any of
this has no fingerprint. It keeps working: it records the first identity it
meets in `~/.domovoi/server-fingerprint.json` and is held to that one
afterwards, and its code sync falls back to the unsigned manifest with a
warning in the journal. The core serves both the signed and the unsigned
manifest for exactly this reason. Baking the fingerprint in at prepare time
is what turns trust-on-first-use into real authentication from boot one —
so a satellite that matters should be prepared from the dashboard rather
than built by hand.

**Rotation, and what a disclosed key costs.** The private key at
`~/.domovoi/server-identity.json` is the whole identity: every card
prepared from this install trusts exactly that key, root-owned on the card,
and nothing the core can say over the wire changes a card's pin. So if the
key file is ever copied off the box — a backup of `~/.domovoi` carries it,
as does a developer checkout's config dir and the Windows installer's WSL
image — whoever holds the copy can answer the health challenge and sign
code and payload lists as your core to every card ever prepared from it,
for as long as those cards exist. The remedy today is to rotate and
re-provision: `python -m domovoi.server_identity --rotate-identity` prints
what that means and does nothing; add `--confirm-reprovision` and it
retires the current key file beside itself (`server-identity.json.retired-
<stamp>`, mode 0600, kept so a later release can publish a successor
statement signed by it), mints a new key, and tells you to restart the
core and re-prepare and re-flash every satellite card (a hand-built unit:
replace `/etc/domovoi/server-identity.json` and
`~/.domovoi/server-fingerprint.json` by hand). Until it is re-prepared, a
card refuses the rotated core as "a different server". An in-band
successor path — the core publishing a new key under a statement signed
by the old one, which a satellite accepts once and re-pins through a root
helper — is designed and not built; this release has the explicit path and
the honest sentence. Keep backups of `~/.domovoi` where you would keep a
private key.

**What this is not.** Without TLS the channel is still plain HTTP on the
LAN: the identity proves *who* answered and that the code manifest is the
one your core published, not that nothing in between could read the
traffic. See the hardening backlog.

### Keeping the house identity across a reinstall

1.5.0 (S3-4). A reinstall used to mint a new key, and every room set up
for the old one then refused the new install: rightly, since nothing tells
a reinstalled house from an impostor at the same address. The fix is to
keep the key, never to teach rooms to accept a new one: re-pinning over the
network was considered and rejected (owner decision 2026-11-22). Three
ways keep it:

- **A keep-data uninstall**, the default on every host. Linux
  (`scripts/linux/uninstall.sh`) leaves `~/.domovoi` with the key, the
  database volumes and the settings where they are; Windows moves the
  distro's disk (database, settings, key) to an administrators-only
  `C:\ProgramData\Domovoi-kept-<time>` and the next Setup offers to import
  it in place. **Remove everything** deletes the key with the rest and is
  asked for explicitly (typed on Linux, a second confirmation on Windows).
- **The house identity backup**, Settings → System → About & updates →
  **Download house identity backup** (`POST /api/config/server-identity/backup`,
  then the core's `POST /v1/admin/server-identity/backup`). The file is the
  private key, so it is guarded like nothing else on the dashboard: the
  security tier (an admin session; fails closed before setup; never the
  household token or a phone grant's session), a password sign-in within
  the last 5 minutes **and** the password typed again behind the login
  backoff, at both hops. The answer is `Cache-Control: no-store` and an
  attachment; the dashboard relays it and keeps nothing. The core logs that
  a backup was downloaded and the (public) fingerprint, never the key or
  the password. It is in no household-tier export: the route is the only
  code that builds one (`test_identity_backup.py` holds that). The page
  says plainly that the file is the key and should be kept like one. From
  a shell on the server: `python -m domovoi.server_identity --write-backup FILE`
  (a new file, mode 0600).
- **A restore at install**: `install.sh --restore-identity FILE` (and
  `provision.sh --restore-identity FILE`), Windows Setup's **Restore the
  house identity from a backup file**, or Mac Setup's **Restore from a
  Backup...** (on its media-folder page). The backup is checked completely
  before anything is written: its kind and schema, the algorithm, a 32-byte
  private key, that the public key and fingerprint are the ones the private
  key makes, and a signature over a fresh message that verifies. A damaged,
  edited or foreign file (a room's public record, a different algorithm) is
  refused and nothing is written. On Linux root hands the file's bytes to
  the service user's own python on stdin, which writes
  `~/.domovoi/server-identity.json` (0600) itself, right before Domovoi's
  first start; on Windows Setup checks the file's shape, DomovoiHost copies
  it into the distro root-only, and the same check runs there (the copy is
  deleted once used, and a later repair or update never restores it again).
  On a Mac, Setup checks the file's shape and copies it into the account's
  own private work folder (0600); the root helper reads it there once,
  refusing a link or a file another account owns, and puts it in the VM
  root-only (0600) for that one `provision.sh` run, deleting it afterwards
  whether the run worked or not. The answer is never saved in the install
  record, so a repair never restores it again. A Mac that kept Domovoi's
  data from an earlier install offers no restore: its identity is there.
  Mac Setup's **Remove everything** says the rooms will need setting up
  again and where the backup is.
  A restore never replaces a **different** identity already in place: the
  install stops instead (by hand, `--restore-identity FILE
  --replace-existing` retires the current key beside the new one, never
  deleting it).

A restore weakens nothing a room checks: the room still holds the server to
its pinned fingerprint, and a restored key either is that fingerprint or is
refused like any other.

**A room whose server changed says so.** A room (1.5.0 code) that gets a
complete, valid proof at its own address, signed over its nonce and the
address it dialled, for a key that is not its pin, refuses it exactly as
before (nothing recorded, no re-pin) and tells the household instead of
blinking the generic no-server light: a teal LED pattern (a double blink on
the 2-Mics HAT, a slow breath on the XVF3800) and the spoken line "My Domovoi
server has changed, so I can't connect to it. Please set me up again"
(`server_changed.mp3`, rendered by the core per voice and synced while the
room was still connected). The line is said when the change is first seen,
then at most every 12 hours (the time is kept on disk, so a restart doesn't
repeat it), and whenever someone says the wake word. A relayed answer, an
unsigned one or one not bound to the dialled address never counts as
"changed". A rogue host at the room's address can make it say the line (any
key can sign); it can't make the room trust it, and the room sends it
nothing it doesn't send any server (a nonce and the dialled address, never
its pin).

### Which crypto library does the arithmetic

Since 1.3.0 the server signs and checks signatures with
[`cryptography`](https://cryptography.io/) (Apache-2.0 or BSD-3-Clause,
OpenSSL inside), a core dependency pinned with its hashes in both server
locks. The signing and signature checks below go through one module,
`domovoi/crypto_backend.py`. Friend Houses and away chat call `cryptography`
directly for what they need: X25519 and ChaCha20-Poly1305 (the Noise
handshake, `friend_houses/noise.py`), and ML-KEM-768 and ML-DSA-65, which
OpenSSL 3.5 or later does inside `cryptography` 47 or later
(`friend_houses/pq.py`, `identity.py`). There is deliberately no pure-Python
fallback for ML-KEM or ML-DSA: they touch secret data, and pure Python is not
constant time. A house without them stays classical and says so (see
[Future-proof connections](#future-proof-connections-160-post-quantum-hybrid)).

| Where | What | Library |
|---|---|---|
| The core and the dashboard (the server) | The identity's key pair, the signed `/v1/health` answer, the signed `manifest.sig` lists, the key baked into a prepared card | `cryptography` (Ed25519). **Never** the pure-Python code: without `cryptography` the server makes no key and signs nothing (`/v1/health` answers without `identity`, and every satellite refuses it) |
| The core | The Android APK's v2/v3 signature, before the app is kept or served | `cryptography` (RSA PKCS#1 v1.5, SHA-256 or SHA-512). Parsing the APK and its content digest stay Domovoi's own Python |
| A satellite (Raspberry Pi, spare computer) | Checking the server's signatures | `cryptography` where the satellite's Python has it (64-bit Pi OS, spare computers: their locks pin it), else the vendored pure-Python Ed25519 in `satellite/_ed25519.py`: the 32-bit Pi OS case, which may have no wheel. A check touches only public data, so not being constant-time costs nothing there |
| The Pi's root helper (`domovoi-apply-payload`) | Re-checking the plugin payload list as root | The same pure-Python file, copied to `/usr/local/lib/domovoi/domovoi_ed25519.py` at prepare time (stdlib only, by design) |
| Release and update signatures | The Windows Setup, the release manifest, signed commits for the Linux update unit | `ssh-keygen` (OpenSSH), not Python; the Windows programs use their own verifier (C#) |

The backend is said once at boot in each server process's log (INFO with
the `cryptography` and OpenSSL versions; ERROR if the package is missing)
and reported by `GET /v1/admin/version` as `crypto`: `{backend,
cryptography, openssl, signing}`. A satellite says once in its journal
which one it checks with.

**Same answers whichever library does it.** The pure-Python checks refuse
some encodings OpenSSL would take: a public key written non-canonically
(its `y` at or above the field prime, or x = 0 with the sign bit set),
with which OpenSSL accepts a signature `R = [S]B` over any message for the
identity key spelled that way. So every verifier, the server's and the
satellites', runs the pure-Python encoding checks first (canonical points,
no small-order key or R, S below the group order: `precheck` in
`_ed25519.py`) and only then hands the equation to `cryptography`; the RSA
check likewise refuses a signature of the wrong length or above the
modulus, and a key OpenSSL won't load, before either backend. The tests
hold both backends to identical results on the RFC 8032 vectors, the
Windows Setup's edge vectors, every APK fixture and random keys
(`domovoi/tests/test_crypto_backend.py`).

### The two identity files are not the same file

`~/.domovoi/server-identity.json` is a **core's private key**, mode 0600.
`~/.domovoi/server-fingerprint.json` is a **satellite's public record** of
which core it met. They live in the same directory and until now shared the
same name — harmless on a Pi, which has no core, and not harmless on a
developer box, an all-in-one install, or a container satellite running
beside a core, where one process's private key and another's trust-on-first-
use pin were one path. Nothing was destroyed only because the core's
document happens to carry a `fingerprint` field and the satellite writes its
record only when none exists.

Both sides now refuse the other's document rather than relying on that:

- the satellite ignores any record file containing a private key, and says
  so at ERROR rather than pinning itself to whatever core shares its disk;
- the satellite only ever *creates* its record (`O_EXCL`) — it never
  overwrites a file it did not write;
- the core refuses to generate a key over a public-only fingerprint
  document, because doing so would mint a new server identity and orphan
  every satellite image ever prepared from that install. `/v1/health` then
  reports no identity and the signed-manifest routes fail, which is the
  fail-closed direction; move the stray file aside to recover.

**Upgrading a satellite that is already pinned.** A device that recorded its
pin at the old path is migrated the first time it reads it: the public
fields (`fingerprint`, `public_key`, `algorithm`) are copied to
`server-fingerprint.json` and the old file is left exactly where it is. The
device stays pinned across the upgrade — silently becoming unpinned would
be the security regression the rename was meant to avoid. A satellite with
nothing recorded is unaffected.

`/etc/domovoi/server-identity.json`, the root-owned copy first boot installs
from the card, keeps its name: it is a different directory, root-owned, and
no core keeps a key there.

## Spare-device satellites (laptops and phones)

Since 2026-10-13 a spare Linux laptop or mini PC can be a room
([SPARE_DEVICE_SATELLITES.md](SPARE_DEVICE_SATELLITES.md)), a Windows
laptop or PC ([below](#windows-laptops-and-pcs)), and an Android
phone through the app's room mode. Neither is a dedicated, root-managed Pi,
so three things differ: how the device learns which server is yours, what
it holds, and what that server may do to it.

### The enrolment code, and the install command on a LAN without TLS

The admin's **Settings → Rooms → add a spare device** (admin tier,
`POST /api/satellites/enrolment`) makes one enrolment payload,
`domovoi-room:1?core=<address>&fp=<fingerprint>&room=<name>`
([uml/satellite-protocol.md](uml/satellite-protocol.md#enrolling-a-spare-device-domovoi-room1)),
shown inside a one-line Linux command and as a QR code. The trust model:

1. **The command pins the download — and is only as trustworthy as the
   page it came from.** It quotes the SHA-256 of the exact satellite bundle
   the core serves (`/v1/satellite-code/bundle.tar.gz`, built
   deterministically) and runs nothing unless `sha256sum -c` matches, so a
   host that answers the *download* in the core's place, or changes it on
   the way, is refused. But the command, digest included, arrives on the
   dashboard page, which is **plain HTTP**: whoever can rewrite that page
   in transit can hand you a different command, digest and fingerprint
   altogether (see "What this does not cover" below).
2. **The device pins the server before it writes anything.** The verified
   installer makes the address in the code sign a fresh nonce and the
   address it dialed (the same `/v1/health` challenge every satellite runs),
   checks the key against the fingerprint in the code, and only then writes
   the pin into its config. Then a spare computer **refuses to start
   without one** (exit 78; its unit does not retry) and never falls back to
   trusting the first server that answers. What the pin covers, exactly:
   the challenge runs over HTTP **before** each websocket connection, and
   code updates, wake-model and sound lists must carry the pinned key's
   signature. The websocket frames themselves (commands, settings, audio)
   are **not** authenticated: a host on the path after the challenge can
   still inject or read them, as with a Pi, until the LAN gets TLS. That is
   why what a frame may do is limited on the device itself (below).
3. **The code is not a credential.** It carries an address, a public
   fingerprint and a room name. Joining still needs a person to type the
   device's six-digit approval code into the dashboard (strict pairing), as
   for a Pi.

The address must be on the home network — an RFC 1918 IPv4 address, IPv6
unique-local or link-local, or a name ending in `.local`, `.home.arpa`,
`.lan` or `.internal` — or the device refuses the code
(`not_home_network`), https or not: a code shown on some web page cannot
point a room's microphone at a server outside the house.

**What this does not cover, plainly.** The dashboard page itself is plain
HTTP on the LAN (TLS is on the [backlog](#hardening-backlog--deferred-in-v1-on-purpose)):
someone able to rewrite that page in transit could hand you a different
command, exactly as they could read the admin password typed into it, and
running that command is running their code: what it prints afterwards
proves nothing. So check **the command itself, before running it**: the
address it downloads from is your Domovoi server's, and the `fp=` in the
enrolment code is the fingerprint under **Settings → About**, looked at on
another device. The satellite's audio and its websocket frames are
unencrypted and unauthenticated on the LAN, as a Pi's are.

**The whole chain an install trusts:** the dashboard page (plain HTTP,
above); your Domovoi server, which built the bundle and holds the key the
device pins; the computer's own package sources (apt, dnf, zypper or
pacman), for the system packages; and PyPI, for the satellite's Python
packages — which the installer takes only from the hash-pinned list for
that Python in the bundle (`satellite/locks/`, `pip --require-hashes
--only-binary=:all:`), so PyPI supplies the files but cannot choose them.
The wake-word models are held to pinned SHA-256s the same way.

**The satellite's own Python (2026-10-15).** A computer whose `python3`
won't do (older than 3.11, missing, or not a Debian-family system's:
Ubuntu 22.04, Mint 21, Debian 11, Fedora, openSUSE, Arch) gets
python-build-standalone's CPython (Astral's relocatable build; 3.14.8 on
x86-64, 3.13.16 on 64-bit ARM), pinned by size and SHA-256 in
`satellite/locks/linux-python.txt` inside the bundle the command checked.
GitHub supplies it (or your server's cache of the same file, which an
admin fetches through the outbound gate) but cannot choose it: the
installer reads at most one byte past the pinned size and unpacks nothing
that isn't the pinned file. It asks your server for it only at an address
the identity check would itself accept (the payload read as that check
reads it: a home-network address, the right shape) and follows no
redirect from it; from GitHub it follows redirects to `https` only, with
curl or wget alike. It unpacks it first in a folder of the installing
account that no other account can change, all the way up (its home,
root's for root; else a new 0700 folder in `/tmp`), to check the server's
identity before anything is written, then **root copies the file into its
own folder and checks that copy again** (the first one is the account's to
change) before unpacking it, owned by root, readable by all and writable
by no one else whatever the umask, into
`/usr/local/lib/domovoi-satellite/python`; the satellite's venv is made
from it as from `/usr/bin/python3`. **Both copies get an empty
`lib/python3XY.zip` before they first run**, and each run checks its
standard library is its own: CPython looks for that file in every folder
above its `bin/`, so without it a library planted higher up (`/tmp/lib/…`
by any local account) would have been imported first, `-I` or not
(found in security review). Every Python the installer runs,
the first copy included, runs with `-I`; root runs only `/usr/bin/python3`
or its own copy (root's folders all the way down, no link, nobody else may
write), and refuses any other (the record and the purge helper below).
Its `dbm` module's Berkeley DB (a copyleft licence) is deleted from both
copies; nothing in it is GNU readline or GDBM. The archive itself is
upstream's, unmodified (its SHA-256 is the pin): your server fetches it
from GitHub and hands it only to your own computers; Domovoi never ships
or hosts it. **It is not updated by the computer's own package
manager**: a newer pin arrives with a Domovoi update and reaches a laptop
when its install command is run again, as on Windows.

### What a spare computer holds, and what the server may do to it

* **Its own room's key only.** A laptop holds its pairing token
  (`~/.domovoi/pairing_token`, 0600) and the pinned fingerprint — never the
  household device token, so it can reach no file, chat, people or music
  route of the dashboard. **Retire satellite** (or **Reset pairing**) in the
  dashboard (the room's **Satellites** tab, the satellite) revokes it. A phone in room mode holds the same: its room's key
  and the pin.
* **No root helpers, ever.** The installer never installs
  `domovoi-apply-payload`, `domovoi-sync-time`, `domovoi-reboot`, a sudoers
  line or `wpa_cli`. The hello declares only what such a device can do, so
  the server never sends — and the dashboard never offers — Wi-Fi, LED,
  mic-gain, clock, display or root plugin-payload actions
  ([Declared abilities](uml/satellite-protocol.md#declared-abilities-supports-and-board));
  plugins that install something as root on a satellite stay Pi-only. A
  code update to a laptop carries `"plugin_payloads": false` and the laptop
  applies none in any case.
* **Unprivileged services.** Desktop: a `systemd --user` unit of the
  account the installer ran as, with linger (it starts at boot), so it runs
  where that account's sound server is. Headless: a system unit as its own
  nologin account `domovoi-sat`, which owns only `/var/lib/domovoi-sat`,
  with the rest of the system read-only (`ProtectSystem=strict`,
  `ProtectHome`). Both are `NoNewPrivileges`; a restart is the engine
  exiting 75 for its unit to start it again, so the satellite itself never
  uses sudo. The installer does, for apt, linger, the headless account and
  the power settings the person agrees to (each asked first), and keeps
  root's own record of what it changed in
  `/var/lib/domovoi-satellite/install.json` and root's own copy of itself
  in `/usr/local/lib/domovoi-satellite/install-pc.sh`. `--uninstall` is
  run from that copy and acts only on paths written into the script (the
  unit, the lid-switch drop-in, the charge-limit rule, the four sleep
  targets); it never runs code, or reads a list of paths, from anything
  the satellite's account can write — not the satellite's code tree, not
  its venv, not its PATH. A desktop install is removed by its own account
  (its part first, with no sudo used yet: the user unit, the tray, the
  files; then root's part; it ends with `sudo -k`), or, for a dedicated
  account, as root from an administrator's account
  (`sudo bash … --uninstall --account NAME`): root then stops the
  account's user unit through that account's systemd
  (`systemctl --user -M NAME@`) and removes its files as the account
  (`runuser`, a clean environment). Either way `--purge` is root's copy of
  `satellite/scripts/purge-satellite-files.py` under `/usr/bin/python3
  -I` (or root's own copy of the satellite's Python, `-I`, above), run as
  the account, and removes only the satellite's files from
  `~/.domovoi`; the uninstall then removes that Python's folder, a fixed
  path of root's. On a
  headless box the account's own files are removed as that account, and
  `--purge` ends with `userdel -r`. The **installer** does run the
  satellite's code, as the satellite's account and only after every sudo
  step: on a desktop it then makes sudo forget the password (`sudo -k`)
  first, builds a fresh venv (an old one is removed unrun), and runs that
  code in a session with no terminal (`setsid`), so nothing it starts can
  use a sudo ticket of yours. Both fix `PATH` to the system's directories,
  drop the caller's exported shell functions, `BASH_ENV`, `ENV`, `CDPATH`,
  `GLOBIGNORE` and `PYTHON*` settings before anything runs, and name
  every tool by its full path (`/usr/bin/sudo`, `/usr/bin/python3`, …).
  What an account's own shell does before a script starts (its rc files,
  `BASH_ENV`, a process waiting for the next sudo) no script can undo:
  for an everyday account that is the trade above; a dedicated account is
  uninstalled from an administrator's account instead.
  The installer refuses an account whose `~/.domovoi` belongs to a Domovoi
  server.
* **The person chooses what the server may do on its own**
  (`[pc] permissions`):

  | | "automatic" | "ask" |
  |---|---|---|
  | signed code updates, restarts, settings and wake-word pushes | run on arrival, like a Pi | held until the person allows each (tray, or `--approve`) |
  | runs as | the satellite's account, no way to gain privileges | the same |

  With "automatic", your server's key can run code as that account — the
  same trust a Pi gives it. **On a desktop that account is a person's, and
  the installer needed it to be a sudoer**: code running as an account that
  can use sudo can reach root (it can wait for the next time sudo is used,
  or for a cached sudo ticket). So "nothing runs as root" describes the
  satellite, not what code as that account could do. Use a **dedicated
  account without sudo** for a desktop satellite where you can (give it
  sudo for the install, take it away afterwards with `sudo deluser
  <account> sudo`; it never needs sudo again, and nobody should type an
  administrator's password into it), or the headless mode, whose
  `domovoi-sat` account has no sudo and no login. **The trade, plainly:**
  a satellite in someone's everyday account (the simple, usual choice) has
  that account's rights, so code the server sends could do whatever that
  person's programs can, using sudo the next time they type their password
  there included; that is the trust any installed program gets, and the
  installer does not ask for more. A dedicated account keeps it apart, and
  is uninstalled from an administrator's account (`--account`, below). Whatever the permission, the device itself refuses what a
  frame must not do (security review findings B1/B2): a `set_config`
  may carry only the settings the dashboard's own form has, as exact
  `section.key` names (a key with a space, a capital or an extra dot is
  refused, not tidied up), never the pin, the server address, the
  permission or the `[device]` section, on any board; and an audio device
  name is accepted only if it is a plain ALSA device (`hw:1,0`,
  `plughw:CARD=Device`, `default`, …), never a `file`, `pipe` or other
  plugin that makes ALSA run a command. "Ask me" shows every change it
  holds in full, or refuses it.

### The local control socket

The engine and its tray talk over `~/.domovoi/control.sock`, created 0600
in a 0700 directory; a connecting process whose uid (`SO_PEERCRED`) is
neither the engine's nor root, or can't be read, is closed at once. Nothing on it reaches the
network. Anything already running as that account can mute, unmute, set
the volume, read the approval code and **allow a held update** — "ask me"
protects the computer from the server, not from software its own account
already runs. The approval code is never written to the journal: the
engine and the installer print it only to a real terminal (an install
piped into `tee` gets a pointer instead), and otherwise it is in the tray,
`--approval-code`, and `~/.domovoi/approval_code` (0600).

### The microphone indicator

A laptop has no LED ring, so the tray's icon is the indicator: a **filled
red microphone whenever audio is leaving for the server** (a command, an
intercom call, a chat, a wake-word recording), an outline while it only
listens locally for the wake word, struck through when muted. Mute closes
the capture stream itself, so the desktop's own microphone indicator goes
out too, and it is kept across restarts. A headless box has no visible
indicator; the guide says so.

### Windows laptops and PCs

Since 2026-10-13 a Windows 10/11 PC can be a room too
([SPARE_DEVICE_SATELLITES.md](SPARE_DEVICE_SATELLITES.md#windows-laptops-and-pcs)).
The enrolment code, the pin, the strict pairing, the room-only key and the
"automatic" / "ask me" choice are the Linux laptop's, above. What Windows
changes:

**The trust chain, said honestly.** The one-line PowerShell command is as
trustworthy as the dashboard page it was copied from, and that page is
plain HTTP on the LAN: someone able to rewrite it in transit could hand you
a different command (compare the fingerprint the installer prints with
**Settings → About** on another device to rule that out). From the command
on, every byte is checked before it is used: the bundle against the
SHA-256 in the command; the embeddable Python and every wheel against the
SHA-256 and size pinned in `satellite/windows-runtime.json` inside that
bundle (whether they came from your server's cache or from python.org /
PyPI, which the server's own fetch reaches only through its outbound gate);
the server against the fingerprint, with the address-bound `/v1/health`
challenge, **before anything is written**. pip installs the pinned wheels
with `--require-hashes --no-index --no-deps` and a PATH holding only the
new Python and System32, so nothing is resolved or built on the laptop.
The installed Python sees only its own library, its own `site-packages`
and the satellite: no `import site`, so the account's user site-packages
(`%APPDATA%\Python\…`, its `.pth` files, `usercustomize`) never loads
into a satellite process.
After install, as for every satellite, the room's audio and the WebSocket
frames are unencrypted and unauthenticated on the LAN until TLS lands
([backlog](#hardening-backlog--deferred-in-v1-on-purpose)); code, sound and
wake-model lists are signed by the pinned key.

**What it holds and where.** `%LOCALAPPDATA%\Domovoi\Satellite`, or another
empty folder inside the account's own folder (`-InstallRoot`; one outside
it, or reached through a link or junction, is refused). The installer
sets that folder's permissions itself — the account, SYSTEM and
Administrators, inherited by everything inside, nothing inherited from
above — and refuses a folder another account owns. In it: the embeddable
Python, the satellite code, its config with
the pin, its room's pairing token, logs (`logs\satellite.log`, rotated,
never the approval code). The engine runs with that folder as its home,
so nothing lands in the account's own `~\.domovoi` — where a Domovoi server
on the same account would keep its identity and voices. It holds **no
household token**: it reaches no dashboard route.

**What it runs, and what it can't do.**

* A background process of the signed-in account, started at sign-in by an
  `HKCU\…\Run` value (listed and switchable in Settings → Apps → Startup),
  ended by Windows at sign-out. **No service, no scheduled task, no
  administrator**: the installer refuses an elevated PowerShell window, and
  nothing it installs ever asks for elevation. Its rights are the
  account's; "ask me" protects the computer from the server, not from
  software that account already runs.
* No root-equivalent helpers exist on Windows, and the POSIX paths a Pi
  trusts would, on Windows, name files at the root of the system drive
  that **any** account may create (`C:\etc\domovoi\…`,
  `C:\usr\local\sbin\…`). So on Windows the satellite reads no
  root-owned pin (its pin is its config's, in its own profile), never runs
  the setup-status or reboot helper (that path would otherwise run another
  account's program, and hand it the approval code), and never reads root's
  network record. It declares no Wi-Fi, LED, mic-gain, clock, display or
  plugin-payload ability, and applies no plugin payload.
* It never sweeps the home network for a server that moved (security
  software reads that as a port scan): its address, then your server's
  announced names, each held to the pin.
* The sound and wake-word lists (signed by the pinned key, synced on
  connect without "ask me", like a Pi's) can write only inside their own
  cache folders, and only their own types (`.mp3`/`.wav`; `.onnx`/
  `.onnx.json`): a path with a drive, colon, backslash, UNC or device
  prefix, `..`, or one that resolves outside the cache (a link or
  junction) is refused — the same rule on every board, and for the code
  and plugin channels too.
* Microsoft's C++ runtime (`msvcp140.dll`, `msvcp140_1.dll`, 14.44+,
  which onnxruntime needs and doesn't carry) is shipped beside the
  satellite's Python: Microsoft's unmodified, Microsoft-signed files from
  the `msvc-runtime` wheel on PyPI, the wheel and each DLL pinned by
  SHA-256 (the lock tool checks the signature and version before pinning).
  **These copies are updated with Domovoi's lock, not by Windows Update**:
  a fix Microsoft ships for them reaches a satellite when the lock moves.
  The engine checks at start and, if they are gone, says how to put them
  back. Smart App Control's state is read, never changed.
* The health sample runs no Linux tool (`ip`, `vcgencmd`, `nmcli`) on
  Windows: Windows looks for a bare program name in the current folder
  and on PATH before System32. `powercfg` is called by its full path.
* `set_config` from the core takes only the dashboard's own settings, by
  exact key (`satellite/remote_config.py`, the same rule as Linux): never
  the pin, the server address, `pc.*` (the permission, `server_search`) or
  `device.*`. "Ask me" shows every change, each in full, before Allow.
* Device names from config (`[audio] input_device` / `output_device`,
  `[music] alsa_device`) must be "default", a number, or a plain name
  (letters, digits, spaces and `()._,:+[]-`): the core's settings check
  holds a `windows_pc` satellite's device names to that rule instead of
  the ALSA one (`satellite_config_schema.spec_for_board`), so the dashboard
  shows a refusal rather than "sent"; the satellite refuses anything else
  at the frame (`remote_config.screen(..., windows=True)`) and again
  before it is written; a bad name already in the file stops the
  satellite at start (exit 78: its supervisor leaves it stopped and the
  tray shows the reason), as on a Linux laptop — only a Pi falls back to a
  default; and the player checks the name again before it is used. Nothing
  else ever reaches PortAudio or the player's command line.

**The control channel** is the named pipe
`\\.\pipe\domovoi-satellite-<account SID>` with the Linux socket's verbs:
its DACL grants that account alone (no Everyone, no Administrators;
low-integrity and app-container processes of the same account can't write
to it either), `PIPE_REJECT_REMOTE_CLIENTS` keeps it off the network, the
engine claims the name with `FILE_FLAG_FIRST_PIPE_INSTANCE` and, when
something else already holds it (another account signed in first, or a
low-integrity process of this one — pipe names are machine-wide and a
sandbox can create one), does not run at all: it exits 78 before the
microphone opens, and the tray says why. Each end checks the other's
process: this account, at medium integrity or above — and the tray and
CLI also require the server to be the install's own Python — so neither
another person on the same PC nor a sandboxed program of this one can
talk to it, or sit on its name and show the tray a "muted" that isn't
true. The tray and the
CLI open the pipe at identification level (`SECURITY_SQOS_PRESENT |
SECURITY_IDENTIFICATION`): whoever serves it can learn who connected, never
act as them.

**Test hooks.** `DOMOVOI_DEBUG_MIC_DIR` / `DOMOVOI_DEBUG_AUDIO_SINK` (a
microphone fed from WAV files, speakers that write WAV files; what the
end-to-end tests use instead of a person's real devices) reach the engine
only when its supervisor is started with `--test-audio-hooks`, which
nothing in an install does, and the engine logs a warning whenever one is
in use. The installer's own test seams (`-TestCorePcSignals <file>`,
`-TestRegistryFile`, `-TestAsAdministrator`) are parameters given on its
command line, which the dashboard's command never passes; no environment
variable steers it. A running satellite is stopped for a reinstall only
after the server has proven its fingerprint.

**Stopping and uninstalling.** The tray's Stop and the uninstaller set a
per-account named event that the supervisor and the engine both wait on.
The uninstaller is a copy taken from the verified bundle at install time,
outside the code tree a code update may rewrite; it runs nothing from the
satellite's code, takes no path from any file the satellite can write (the
folder is the one it sits in; the registry value names are fixed, and what
they hold is only compared with that folder, never followed), restores
only power values that parse as a plan id and numbers, and deletes folders
with `rmdir /s`, which removes a link inside rather than following it. It
removes only what an install puts there, by name; `-Purge` removes only the
satellite's own files in `.domovoi` (the list Linux's purge uses), and its
sound and wake-word folders only when no Domovoi server's files are there.
The installer refuses a folder that isn't empty or an earlier install, and
an account (or install folder) holding a Domovoi server's files — the
engine refuses to start beside them too.

**Never on the server PC.** The installer refuses a PC with the Domovoi
server's Windows service, its install record, its data folder, a server
identity in the account's `~\.domovoi`, or a server answering on
`127.0.0.1:6370`.

**Quoting.** The dashboard's command and the Start-menu shortcut quote
every value as a PowerShell string with every character PowerShell reads
as a single quote doubled — the ASCII one and the typographic ones
(U+2018–U+201B), which a phone types in a room name and an account's
folder may contain.

**The microphone indicator.** Windows' own microphone icon is on whenever
the satellite listens for the wake word (always); the satellite's tray icon
is a filled red microphone while audio is leaving for the server, and Mute
closes the capture stream itself (Windows' icon goes out too). The
approval code is shown in the tray, its toast and the installer's window,
never logged.

**The double-click Setup and its setup codes (2026-10-21).** Most
households install with `DomovoiSatelliteSetup.exe` instead of the
command. It is only a wizard in front of the same install
(`windows/installer/DomovoiSatelliteSetup.iss`, its worker
`satellite-setup.ps1`), so everything above holds; what it adds:

* **A setup code is not a credential.** The dashboard's "make the code"
  (admin tier, `POST /v1/admin/satellite-setup/codes`) gives a 12-character
  code (Crockford base 32): **60 bits of the SHA-256 of the room's
  enrolment payload**, which holds the server's fingerprint. It names
  that payload for **24 hours**, in the core's memory only (a restart
  forgets every code; at most 64 live). `GET /v1/satellite-setup/codes/{code}` is
  public on the LAN, like the bundle, and answers with the payload and the
  bundle's SHA-256: exactly what the PowerShell command carries, and
  nothing secret (an address, a public fingerprint, a room name). So the
  code may sit in the Setup's file name and in the download URL
  (`/v1/satellite-setup/download/{code}`, `/win/{code}`), where a browser's
  history or a log can keep it: it expires, and guessing one gains
  nothing the server's `/v1/health` doesn't already say. Joining still
  needs the device's six-digit approval code typed into the dashboard.
* **The answer is bound to your server** (security review). The Setup asks for the code with a fresh 16-byte challenge.
  The answer must carry a payload whose own hash **is** that code, the
  public key whose fingerprint that payload names, and that key's Ed25519
  signature over the challenge, the code, the payload and the bundle's
  SHA-256 (`domovoi-satellite-setup-v1`, `domovoi/satellite_setup.py`
  `setup_message`; the worker verifies it with its own Ed25519, since
  .NET Framework has none). Only then does it download the bundle, and it
  runs nothing unless the bundle has that signed SHA-256; the bundle's
  `install-windows.ps1` then proves the fingerprint again before anything
  is written. So a rogue host on the LAN, a renamed download pointing at
  it, or something on the path of the plain-HTTP talk can't make the Setup
  run its code: it can't sign as your server. What protects the code
  itself is the work of finding another payload with the same code (one
  with its own fingerprint in it): an offline 2^60 second-preimage search.
  A room's code is fixed (the same payload always has the same code, and
  the payload is public: an address, the fingerprint, the room's name), so
  the 24 hours don't bound it; the search does, at roughly $10,000 to
  $20,000 of rented GPU time per room (2026 prices). A household worried
  about that can rename the room, which gives it a new code. Every request goes direct,
  never through the system proxy (no WPAD detour), and follows no
  redirect.
* **What it still trusts.** The code itself, as it reaches the PC. Typed
  from the dashboard, it is as good as the dashboard page (plain HTTP on
  the LAN, as for the command): someone who can rewrite that page can
  show you their own code. In a file name, it is as good as the file:
  someone who hands you a renamed Setup can name their own server and
  code in it, which is why the Setup shows the code and asks you to check
  it against the dashboard, and the server's fingerprint beside it (the
  same as **Settings → About**).
* **Only a home-network server.** The Setup talks to an address on the
  home network (the enrolment code's rule: a private address, or a name
  ending in `.local`, `.home.arpa`, `.lan` or `.internal`) or to the PC
  itself, and refuses any other, whether it came from its file name or
  was typed. **A limit:** a name is taken by its ending, not resolved and
  checked, so a `.lan` or `.internal` name the network's DNS points
  elsewhere is still asked; what keeps that harmless is the signature
  above, not the name.
* **No elevation, nothing of its own left.** It runs as the signed-in
  account (`PrivilegesRequired=lowest`), stops if started elevated, copies
  no file, writes no registry value and has no uninstaller of its own; its
  worker runs from its temporary folder, which Setup deletes when it
  closes. The satellite it installs is removed by its own uninstaller, as
  above.
* **Where the Setup file comes from.** On a server installed by
  Domovoi's Windows Setup: from that Setup, which carries the
  `DomovoiSatelliteSetup.exe` of the same build; DomovoiHost places it,
  with its SHA-256 in a record, in the core's cache at every start, and
  the core serves it only while its bytes match. Nothing is fetched from
  GitHub for it there. On a Linux server: only when an admin presses
  **get the Windows Setup**, which the card offers only when a release
  has it (the core reads that release's `SHA256SUMS`, at most every six
  hours and never under `INTERNET_ACCESS=never`), the core downloads it
  from Domovoi's GitHub release (the one `android/release.json` names,
  preferred because it matches this server's version, else the latest),
  through the outbound gate, and keeps it only if its SHA-256 is the one
  that release's `SHA256SUMS` lists and it is a Windows program; it serves
  it only while its bytes are still those. `scripts/release/finish-release`
  builds both Setups from the tag's own files and attaches them.

**The unsigned installer, plainly.** The Setup is **not code-signed**
(owner decision 2026-10-21; signing is on hold), so nothing
cryptographic ties the file to Coders Farm: what vouches for it is the
server's own Setup (on Windows) or GitHub's HTTPS and the release's own
`SHA256SUMS` (on Linux), and then your server, which hands the laptops the
copy it checked. What the Setup then runs is bound to your server's key
(above); the Setup program itself is not. Someone who
could replace a release asset and its checksum list on GitHub, or the
file in your server's cache, could hand out a different program, and
nothing on the laptop would notice. Windows SmartScreen says "Windows
protected your PC" for it (an unrecognised, unsigned app): the dashboard
and [SPARE_DEVICE_SATELLITES.md](SPARE_DEVICE_SATELLITES.md#2-run-the-setup)
say to press **More info → Run anyway** for this file, from your own
server, and only for it. Smart App Control, when on, may block it with no
way round it. When signing comes back, the same Setup is signed
(`windows/build.ps1 -Sign`, the `SignTool` hook in the `.iss`) and these
warnings go away.

### Old computers: the room stick

Since 2026-10-16 an old PC, laptop or Intel Mac can become a room from a
USB stick the server makes ([SPARE_DEVICE_SATELLITES.md](SPARE_DEVICE_SATELLITES.md#old-computers-usb-stick)).
The stick is **Debian's own netinst image, unmodified**, with about 1 MB of
Domovoi's files added; booted, it erases the computer's disk (after one
typed word) and installs Debian and the satellite. What that means for
trust:

**What a stick holds, and who may have it.** Debian's public image; the
public satellite bundle the core serves to any satellite; the installer's
answers and Domovoi's own scripts (`domovoi/usb_stick/stick/`); the room
code (`stick.json`: the server's address, its **public** fingerprint, the
room's name) and the household's time zone; on most sticks, the spoken
digits. **Nothing on it is a secret**: no password, no token, no Wi-Fi key
(with Wi-Fi off there is none to type; with `USB_STICK_WIFI` on, the
password is typed at the computer and never on the stick). Someone who
copies a stick can make a computer *ask* to be that room; it still waits
for the six-digit code an admin types, as any device does (strict
pairing). That is why the image, its Raspberry Pi Imager list and manifest
are served **without a login** (`GET /v1/usb-stick/<id>/…` on the core:
Imager and a browser download can't send one), each under a random
32-character id that only the admin's card shows, so the list of rooms is
not on the network. Making one is an admin's (`POST
/api/satellites/usb-stick`, admin write tier), and the core takes only a
room code carrying **its own** fingerprint.

**The chain a room trusts.** Debian's image: downloaded by the server from
`cdimage.debian.org` only (through the outbound gate), kept only if its
size and SHA-256 are the ones pinned in `domovoi/usb_stick/debian-image.json`
(read from Debian's `SHA256SUMS`, whose signature by the Debian CD signing
key was checked when the pin was set). The installer then takes the rest of
Debian from `deb.debian.org` (apt checks every package against Debian's
signed archive). At first boot the room checks the satellite bundle against
the SHA-256 in `stick.json`, and `install-pc.sh` makes the server prove the
pinned fingerprint before it writes anything (the same chain as the Linux
one-liner above: PyPI supplies the hash-pinned wheels, the server can't
choose them). **What this does not cover:** the stick is only as
trustworthy as the place it was written from. The image and its list come
over the LAN in plain HTTP; Imager checks the image against the SHA-256 in
the list, but a host that can rewrite one can rewrite both, exactly as it
could rewrite the dashboard page (see above). And anyone who can change the
stick itself (physical access) can change what it installs, as with a Pi's
SD card.

**Only the stick's answers.** Debian's installer would take a preseed URL
from a DHCP server's boot-file name (`network-preseed`) and load it over
the stick's own answers: a rogue DHCP server on the network could then
replace the ERASE page, erase the disk without asking and run its own
commands as root in the new system (found in security review and
shown in QEMU). The stick's first command in the installer (`installer/early.sh`)
records `network-preseed` as installed, so it is never unpacked or run, and
wraps udhcpc's script so the boot-file name is dropped before the lease is
written; the ERASE step refuses ("Something on this network tried to set up
this computer") if a preseed URL is set anyway or `network-preseed` was
installed. The answers come only from the stick (`/preseed.cfg` in its own
initrd) and its boot menu's kernel command line; changing those needs the
stick or the keyboard in hand. A QEMU case with a DHCP boot file pointing
at an "evil" preseed checks that the file is never fetched and the ERASE
page still shows.

**It erases a disk: the guards.** Nothing is written before the person
types ERASE on the computer (any case; three wrong answers, Go Back or
turning it off: "Nothing was changed"), on a page that names the disk by
make, size and device. It fails closed: a refusal powers the computer off
and, if the firmware ignores that, waits there for ever rather than return
to the partitioner, and the partitioner's own confirmations (wipe the disk,
remove old LVM or RAID, write the new table) are given only after ERASE,
never in the answers file, so if the ERASE step ends any other way Debian's
partitioner asks the person itself. The disk is chosen by
`installer/lib.sh`: never the disk the stick is on, never a USB, Thunderbolt
or USB4 disk (anything behind a port the kernel marks removable or external),
never a removable, read-only or memory-card disk, never one under 8 GB; a
solid-state disk before a spinning one, then the largest. An eSATA disk can't
be told from an internal one (the kernel doesn't say), and neither can a
Thunderbolt drive on computers from before about 2019 whose firmware doesn't
mark the port external (a known limit: it could be the disk chosen), so the
guide says to unplug external disks first and the ERASE page names the disk
by make, size and device. Before that page the stick stops, with nothing
written, for no usable disk, a processor older than x86-64-v2, a T2 Mac, no
internet, or a chosen disk holding an LVM physical volume or a RAID member
while any other disk, USB ones included, holds one too (it would erase or
break more than the one disk it names; the page names every one). blkid
doesn't say which volume group or array a member belongs to, so two
unrelated ones are refused as well, with no way past that page (a known
limit; the guide says how to wipe the other disk first). The
"this computer is already a room" check mounts the chosen disk's ext4
partitions read-only without replaying their journals (`ro,noload`). The
scripts are tested whole against stand-ins for debconf and the installer's
tools (`domovoi/tests/test_usb_stick_scripts.py`) and in QEMU each time the
pin moves (`scripts/dev/usb-stick/matrix.py`), including that a refused run
never writes to the disk and a power-off that returns never goes on.

**Root on the room.** Root's password is locked and there is no user
account, so nobody logs in at the keyboard. Root runs: the first-boot
install (once: the bundle's SHA-256, then `install-pc.sh --mode headless`
with the stick's room code, the same install as a Linux mini PC), a
per-boot read of the firmware's Secure Boot variables (it writes only
`/run/domovoi-stick/boot.json`), and Debian's `unattended-upgrades` (with a
03:30 restart when a kernel needs it). The satellite runs as
`domovoi-sat`, with no login, no sudo and no root helper, exactly as on a
headless Linux install ([above](#what-a-spare-computer-holds-and-what-the-server-may-do-to-it));
the server can update its code (signed, **automatic** permissions: the
computer is a room, not someone's laptop) and restart it, and nothing more.
Two programs the stick adds run as `domovoi-sat` too: the room's screen and
`/usr/local/sbin/domovoi-status`, which plays the code's clips with
`aplay` when the satellite calls it (root's file, the satellite's rights).

**Secure Boot: a frozen boot loader.** Debian's shim on the stick is signed
by Microsoft with its 2011 and its 2023 certificates; Microsoft now signs
new shims with the 2023 one only, so once Debian ships one, firmware that
never got the 2023 certificate won't start it. So on UEFI the room **holds** the shim and GRUB packages it
installed (`apt-mark hold`, and an `unattended-upgrades` blacklist,
`/etc/apt/apt.conf.d/52domovoi-stick`) and never installs fwupd: nothing
changes the firmware's certificates or its revocation list from the room.
The trade, accepted by the owner (2026-10-15): the boot loader gets no
security updates on that computer; kernels still do (Debian signs them, the
held shim checks them). The room reports each boot whether Secure Boot is on
and whether the firmware has the 2023 certificate, and the dashboard warns
on its health card when it doesn't, with how to update the firmware by
hand. The image itself boots on firmware with either certificate; a
"Secured-core" PC with Microsoft's third-party certificate switched off
refuses it until that setting is changed.

**On the server.** The image is made by `xorriso` (GPL-3.0-or-later, an OS
package run as a separate program as the core's own user, never bundled)
from a folder the core writes; the core keeps Debian's image and at most
three stick images (about 800 MB each) under
`~/.domovoi/satellite_media/`. Two environment variables are test seams for
the QEMU kit and are never set on a household's server:
`DOMOVOI_USB_STICK_REPACK` (run the repack step elsewhere, for a core with no
xorriso) and `DOMOVOI_USB_STICK_DEBUG=1` (the kit's serial-port markers).

### The offline kit

Since 1.5.0 the server can make an **offline kit**: a FAT32 USB stick image
holding everything an install would download, for a house with no
internet ([OFFLINE_KIT.md](OFFLINE_KIT.md)). The builder is
`domovoi/kit_builder/`; the stick's format and its checker are
`domovoi/offline_kit/`.

**Routes.** On the core: `GET /v1/admin/offline-kit` (the card; admin
read tier), `POST /v1/admin/offline-kit/build` and
`POST /v1/admin/offline-kit/cancel` (admin write tier),
`DELETE /v1/admin/offline-kit/builds/<id>` and
`POST /v1/admin/offline-kit/builds/<id>/ticket` (admin write tier), and
`GET /v1/offline-kit/<id>/<name>`: the image, its Raspberry Pi Imager list
(`os-list.json`) and its Imager manifest. On the dashboard:
`GET /api/offline-kit` (admin read tier), `POST /api/offline-kit`,
`POST /api/offline-kit/cancel`, `DELETE /api/offline-kit/<id>` and
`POST /api/offline-kit/<id>/ticket` (admin write tier, forwarded to the
core with the caller's credentials), and
`GET /api/offline-kit/<id>/<image>`, which streams the image from the core
with the caller's credentials or its `ticket` and adds none of its own.

**Who may download a kit.** A plain kit holds a public release and public
models, nothing of the household's (design section 7; a test seeds a
server's secrets and greps a built kit for them), so its files are served
**without a login** under a random 32-character id only the admin's card
shows, as the room stick's are: Imager and a browser download can't send
one. A kit with **household items** ticked (models this house added, with
their system prompts, and wake words it trained) is the house's own, so
`GET /v1/offline-kit/<id>/…` answers it only to the **admin's Bearer**
or to a **download ticket** that Bearer minted (401 otherwise, Imager
included). The card says so: its download button asks for a ticket
(`POST …/ticket`, admin write tier) and the browser then downloads
`/api/offline-kit/<id>/<image>?ticket=…` straight to disk, as any
download. A ticket is 32 random bytes, good for 5 minutes, for that one
kit's image, and for one download: the core keeps only its SHA-256, in
memory (a restart voids them), and refuses it once used, once expired, or
for another kit. It does travel in the URL, so the browser's download
history holds it, used up. The saved image is then written with Imager's
**Use custom**. The id travels in plain HTTP on the LAN like
everything else ([no TLS](#1-no-tls-on-admin-flows-or-anything-else)).

**What goes on it, and how it is held to its pin.** Every file comes from
a pin in the release commit (`domovoi/kit_builder/pins.py` names where
each lives) or is the house's own household item, marked "not checked
against a release" in kit.json and on the card. Downloads go through the
outbound gate, each held to its pinned SHA-256 and size; a pin with no
size stops the card (it caps the download and counts in the free-space
check). Files copied from the server's own stores (Ollama's blobs, named
by their digest; Whisper, the voices, voice ID's model, the wheels, the
mirror's `.deb`s, every pinned upstream file) are hashed **as they are
written** and the kit is refused, nothing kept, when one doesn't match:
a damaged or changed file never reaches a stick under its pin's name.
The package mirror is made in a container from Ubuntu's image pinned by
digest (`APT_MIRROR_IMAGE`), unprivileged (`no-new-privileges`, no mount
but its output folder); only regular files are taken from its output
(a link or a device stops the build), and each `.deb` must match its
signed index.

**On the server.** One kit at a time, on a thread; its state is in
memory. A cancel stops the next chunk, or within a second the running
command (the package container, an image pull or save, the source
bundle); the container has a known name and is removed on a cancel or a
timeout, and at the core's start the kit containers and half-made images
a restart left are removed. A kit image is kept three days, and only the
newest.

**The checker** (`python -m domovoi.offline_kit verify`, and the
installers) reads kit.json of at most 64 MiB, with a `part_size` of at
least 1 MiB and files of at most 1 TiB, and counts parts arithmetically,
so a damaged or hostile kit.json can't make it build a huge list. It
names every entry kit.json doesn't account for: an unlisted file, a link
or other non-regular entry (a link to a folder is not walked into), and
a folder kit.json lists nothing in (M12, review of 2026-11-23). Windows
Setup walks the stick the same way before it uses anything on it
(`OfflineKit.Unaccounted` in `windows/common/OfflineKit.cs`, run by the
helper's kit-check right after kit.json is read, before the release
signature): any reparse point (a symlink, a junction or anything else
Windows redirects) is refused and not walked into, files and folders
kit.json doesn't account for are refused in the checker's words, and an
apt suite or component folder outside `^[a-z0-9][a-z0-9.+-]{0,63}$` is
refused even when kit.json lists it (kit.json itself is not signed). The
refusal is one message in Setup's "This offline kit can't be used"
dialog that names up to five entries. The only entries let be, never
read or copied, are the operating system's own: its files (`.DS_Store`,
`Thumbs.db`, `desktop.ini`, `.metadata_never_index`, `._*`, as the
checker) in any folder, only as plain files (a link or folder with such a
name is refused); and its folders (`System Volume Information`,
`$RECYCLE.BIN`, `.Trashes`, `.Spotlight-V100`, `.fseventsd`,
`.TemporaryItems`, `.DocumentRevisions-V100`, `lost+found`) only at the
top of the drive when the kit is the drive itself (deeper down they are
refused). provision.sh then holds the package folders again, as below.

**The kit's packages go through apt's signature check.** Each suite and
component of the kit's Ubuntu packages is a folder name on the stick, and
the installers write it into the apt source stanza. A name outside
`^[a-z0-9][a-z0-9.+-]{0,63}$` (a newline could add a line of its own, such
as `Trusted: yes`) or a folder that is a link stops the install before apt
runs (`kit_apt_name` in `scripts/linux/install.sh` and
`scripts/linux/provision.sh`; M12, review of 2026-11-23). The stanza
always names Ubuntu's keyring (`Signed-By`) and never `Trusted`, and apt
is run with insecure and unauthenticated sources refused. Whisper's files
are copied off a stick only by name (`model.bin`, `config.json`,
`tokenizer.json`, `preprocessor_config.json`, `vocabulary.*`); `model.bin`
is held to the release's pin, the small files only to kit.json (L39 of the
same review, open: they have no release pin of their own yet).

## Satellite pairing (WS auth)

The satellite WebSocket (`/v1/stream/{room_id}`) authenticates each device
with a **pairing token** — this closes the hole where any LAN host could
connect claiming to be one of your rooms (e.g. `kitchen`) and be treated as
that room's satellite, and via drop-in listen in on it.

**The model is a pairing token per device, bound to its room once a person
approves it (strict pairing, the default).** Each satellite generates
a random per-device token on first boot (`secrets.token_hex(32)`, stored in
`~/.domovoi/pairing_token`, mode 0600) and sends it in its `hello` frame. The
server stores **only the sha256** of the token (in the `satellite_pairings`
table — the raw token never leaves the Pi). The five cases are:

| `hello` presents | server has | strict (the default) | lenient (`SATELLITE_PAIRING_STRICT=false`) |
|---|---|---|---|
| a token | no pairing row | **PARK** for approval by the device's six-digit code | **PAIR** — claim the room for this token on trust (a device that brings a setup code parks either way) |
| a token | matching hash | accept (bump `last_seen_at`) | the same |
| a token | a *different* hash | **REFUSE** — impostor / wrong token; error frame + close | the same |
| no token | a pairing row | **REFUSE** — a paired room requires its token | the same |
| no token | no pairing row | **REFUSE** | accept, **unauthenticated** (below) |

So any room that has *ever* paired is protected against impersonation: a
tokenless impostor, or one with the wrong token, is refused before its `hello`
is honored — a warning is logged, an
`{"type":"error","reason":"pairing_rejected"}` frame is sent, and the socket
is closed. **No audio is ever relayed to it and it can never join a drop-in**,
so it cannot listen in or speak into the room.

**A database outage suspends the key check when pairing is lenient.** While
the database can't answer, a satellite that isn't connected (off, restarting,
just after a core restart) can be stood in for by any LAN device, with any key
or none, until the real one reconnects after the database is back. It never
replaces a connected one. With strict pairing (the default) the check fails
closed.

**What lenient leaves open, said plainly.** With strict pairing off, a room
name nobody has paired still accepts a connection with no token at all, so
satellites from before pairing keep working — and so does **any LAN device
that picks such a name** (`zz-anything`). The core accepts that socket as a
room without the household token: it can stream audio, get transcripts and
do by voice what any room's satellite can — set timers and reminders, play
music, and write household data the way a spoken turn does (memories,
voice-profile enrolment). What it can **not** do is reach another room: it
starts no drop-in (the request is refused aloud, and the streaming layer
refuses it again if anything else asks), makes no announcement in another
room, hears no other room's timers and reminders, and no other room hears
its own. A tokenless
socket can also take over a room name that has never paired from another
tokenless one (a second connect for a room replaces the first). Until
2026-10 lenient was the **code default**, so every install whose `.env`
lacked the line ran it, and a tokenless device could call itself a new room
and drop in on any echo-cancelling room in the house (CORE-11). The core
now logs a warning naming this at every boot that runs lenient.

**The first-connect race (the TOFU caveat).** With strict pairing OFF, the
*first* token wins, so there is a one-time window: for a room that has never
paired, whoever connects first — your real satellite or an attacker already
on your LAN who raced it — claims the room. This is the standard
trust-on-first-use trade: after the legitimate device pairs, the impostor is
locked out; but if an attacker pairs *first*, your real satellite is the one
refused (and you'd notice — the room won't work — and reset the pairing).
Pairing narrows the threat from "any LAN host, any time" to "an attacker who
is already on your LAN at the exact moment a room first pairs." On a trusted
home LAN that window is normally the moment you provision the Pi.

A first-use token is refused (`pairing_rejected`) while another socket for
that room is connected, so a device can't claim a room that is in use and
hear it; the real device retries once its old socket has dropped. What
stays open: **while a room's real device is offline** (switched off, or
after "Reset pairing" before it reconnects), a first-use token can still
take that room's id, as above.

**Strict mode (the default).** `SATELLITE_PAIRING_STRICT` defaults to
`true` in the code, is written as `true` into a FRESH `.env` (from
`domovoi/.env.example`) so the file says so, and is editable from the
dashboard's Settings → Advanced → Security (restart-tier). It does two
things:

* a tokenless `hello` is refused, for every room;
* **every** first pairing for an unpaired room is parked under *waiting for
  approval* — with or without a token, with or without a setup code. A
  device that brings no code is given one by the server and says it out
  loud. That closes the first-connect race completely: connecting first
  wins you a row on a dashboard, not a room.

An install that UPGRADES into this release and never set the line is
strict from its next restart; an existing `.env` is never rewritten, so a
household that wrote `SATELLITE_PAIRING_STRICT=false` keeps lenient (and
the boot warning). Under strict a room that already paired connects as
before; a satellite that brings a token but has no pairing row parks for
approval **once** — type the code it says; a satellite that brings no
token at all is refused until it runs satellite code that has one (every
satellite build since pairing tokens existed does, and an older one picks
it up from its next code sync, then parks).

**The hello gate.** Pairing is checked on the `hello` frame, so the server
does nothing for a room until an accepted `hello` has arrived: no MPD
container or `mpd_rooms` row, no entry in Settings → Rooms, no `ready`.
A socket that opens `/v1/stream/<room>` and then says nothing is closed
after `SATELLITE_HELLO_TIMEOUT_SEC` (default 5 s) with nothing created; one
that sends any other frame first is refused the same way. Without this,
any LAN host could mint rooms (and their MPD ports) by opening a bare
socket, or bump a live satellite out of its slot, without ever presenting
a token. The HTTP side keeps the same promise: no route provisions a room
either. The music routes that name one (the queue read, play-track,
play-tracks, play-playlist, the queue edits) answer `404` for a room the
house has no `mpd_rooms`, pairing or inventory row for, and the queue read
— which used to answer, and start a player for, any name with no
credential at all (CORE-13) — is on the device tier's read half like the
rest of the room's music. A guest (2026-10-10) reaches the queue only for
a room whose player is already running and playing; for any other name,
known or not, it gets the same `403` and nothing is started.

**Approval gates the microphone — at boot.** A satellite that no core has
ever accepted opens no capture stream, starts no mic thread, and never
loads the wake model: it answers no wake word at all, and says only its
approval code (F-V013). Read that claim exactly as written, because it is
a **boot-time** gate and the edges matter:

* The verdict lives in `~/.domovoi/approved` — `approved` or
  `not-approved`. The core is authoritative: an `awaiting_approval` answer
  writes `not-approved`, and re-provisioning a device writes it too, so a
  re-homed unit is deaf again on its next boot.
* **A file on an SD card is not a source of truth, and the gate does not
  treat it as one.** The record is written to a sibling and renamed over
  the old one, so a power cut mid-write leaves the previous verdict rather
  than half of the new one. A record that says neither word — torn,
  corrupt, unreadable — is read as *no evidence at all* and the microphone
  stays shut, unless the device also carries a receipt that only a
  core-accepted session can have produced. Fail closed on damage; fail
  open only where a receipt agrees.
* A device that is **already listening** when its core parks it (an admin
  pressing **Reset pairing** while it is up) keeps its microphone open for
  the rest of that boot. Nothing it hears can go anywhere — the core has
  closed the socket — but the wake word still answers until the unit
  restarts. Tearing capture down underneath a running wake loop is a
  hazard of its own and buys nothing that the closed socket has not
  already bought. **Reboot the unit (or restart `domovoi-satellite`) if
  you want it deaf immediately.** The one exception is a device whose
  refusal **cannot be written down** — a full or read-only config dir, or
  anything else that stops the record being replaced. There no restart
  would settle it, so capture is stopped on the spot instead, and that
  unit logs at ERROR and answers no wake word for the rest of the session.
  It is not bricked and needs no reflash: **approving the room again gives
  the microphone straight back**, because the `ready` frame that accepts a
  session is the core's acceptance and is obeyed exactly as its refusal
  was. Restarting the unit is the other way back, and on a device whose
  disk is still broken it lands wherever the record on that disk says.
* **Nothing in this gate needs a person at the device.** Every deaf state
  it can produce is healed either by one `ready` frame — approve the room
  on the dashboard — or by a restart the core can command remotely. A
  satellite whose config dir refuses writes cannot make a refusal survive a
  reboot, so it re-derives its answer at every boot and is re-shut the
  moment its core answers; that is noisy on purpose, and a card that
  refuses writes is worth replacing, but it never costs you the room.
* A satellite already installed when this landed had no record to read, so
  the client accepts the receipts the old code left — a synced-sha
  sidecar, a pending-upgrade marker, a dashboard-pushed wake word or voice
  — as proof that a core once accepted it, and writes the record once.
  None of those can exist on a parked device: the core refuses an unpaired
  room's `hello` before the socket carries anything it could act on.

**Pending requests expire (1.3.0).** A request on the approvals list that
no device has refreshed for 15 minutes is deleted, and with it its hold on
the room name: a device that was switched off, or set up again elsewhere,
no longer keeps a name for good. A device that is still waiting re-asks far
more often (a Pi at least every minute, a phone every 35 s) and keeps its
row, its code and its place.

### Asking every house: an approval the device can check (1.4.0)

**The problem.** A room device set up through the Wi-Fi portal with the
server-address field left blank (`domovoi_url = "auto"`) and no server key
on its card used to keep the FIRST host that answered as Domovoi and wait
there for approval forever. On a network with two Domovoi servers — a live
house and a test server on the same /24, neighbours on a shared building
network — that is a coin toss, and losing it strands the device. Worse, the
device sent its approval code in its `hello`, so whichever server it
reached learned the code.

**What it does now.** Such a device asks EVERY Domovoi server it can find
(names, the last-known address, then the /24 sweep — `discovery.locate_all`,
rediscovered every two minutes, each asked again every ten seconds;
`satellite/house_pairing.py`) and parks a request with each. It asks at
most eight at once, and the eight are not whoever answered first
(`discovery.choose_houses`): a server that proved its identity at an
address found by name or as the last-known address always gets a place,
the rest take turns (sorted by address, the window moving at every
rediscovery), and a host that proves no identity, or does not SIGN that it
speaks the proof, takes no place at all. It accepts an approval only from a server that PROVES it knows the
six digits the person read off the device and typed into that server's
dashboard. A server that merely says `ready` (or sends a proof that does
not check out) is ignored and logged, and the device keeps waiting. Once one
server proves the code, the device writes that server's address and key
into config.toml — from then on it talks only to that key-checked server,
exactly like a device approved the old way — and withdraws its request from
every other server it asked (a `hello` with `approval_withdraw: true`,
authenticated by the token that request was parked with). Requests also
expire on every server after fifteen minutes without a visit — which is
also how long every server the device asked keeps seeing the room's name
(and the device's board and kind) in its list of rooms waiting for
approval. A device set up this way announces its room name to every
Domovoi server on the network; name the room accordingly.

**Bounded visits.** A visit to one server is bounded as a whole (30 s:
connect, hello, answer, exchange), not frame by frame, so a server that
keeps a socket alive with other frames cannot freeze the device. Once the
device has sent its confirmation it waits 6 s for the server's proof and
accepts nothing else. Only one exchange runs at a time (so two servers with
the code typed cannot both bind the device), a challenge waits at most 10 s
for that, and the round returns the moment one server has proved the code:
the device adopts it at once and records the approval then, not at the
first `ready` (a restart in between used to leave it half-paired).

**The advert is signed.** Which servers can prove an approval is in
`/v1/health`'s `pairing_proof`. A 1.4.0 device asks with a challenge that
starts with `pairing-proof.`, and a 1.4.0 core then signs
`pairing_proof=N` as part of its identity proof for the address dialled. A
host in the middle that strips or changes the field breaks the signature
instead of passing the server off as an older one. The core signs a
`pairing-proof.` challenge only bound to the address dialled, and a device
counts a server as found at an address only when its answer is bound to
that address: an unbound answer holds no fingerprint, so it can't stand in
for the real server when the device looks for every house.

**The exchange binds the pairing token (version 2, 1.5.0; L9 of the review
of 2026-11-22, closed in 1.5.0).** In version 1 the exchange's transcript
named the room and the server's key but not the pairing token the core
then stored for the room, so something relaying a device's connection at
the server's own address could forward the exchange unchanged and put its
own token in the `hello`. A 1.5.0 core signs `pairing_proof=2`, and a
1.5.0 device that sees that signed adds `pairing_proof: 2` to its `hello`
and runs the version-2 transcript, which also carries `SHA-256(pairing
token)`: the device hashes the token it sent, the core the token it
received. A swapped token makes the two transcripts differ, so the
device's confirmation fails as a wrong code would, nothing is bound and
the device gets no proof. The device uses version 2 only with a server
that signed version 2 (the advert is signed, so it can't be raised or
lowered on the way); with a 1.4.0 core it runs version 1 as before, and a
1.5.0 core still serves a 1.4.0 device's version-1 `hello`. A `hello` that
names any other version is refused (`approval_pake_invalid`). Removing
`pairing_proof: 2` from a version-2 device's `hello` on the way only makes
the run fail: the device computes version 2 whatever the core does.

**The exchange binds the support key (version 3, 1.5.0).** A support-session
satellite's Ed25519 support key (the `support_key` of its `hello`;
"Support sessions" above) is pinned when its pairing is approved, so it
rides the exchange too: a 1.5.0 core signs `pairing_proof=3`, and a 1.5.0
device that sees that signed sends `pairing_proof: 3` and runs the
version-3 transcript, which carries the hello's `support_key` string
(empty for none) right after the token hash. A key swapped, added or
stripped on the way makes the transcripts differ: the run fails as a wrong
code would, and nothing is bound or pinned. When the run approves the
device, the core pins exactly the key it bound. With a server that signed
2 the device runs version 2 and no key is pinned at approval.

*Known limit.* The setup portal still accepts an address the person types
in and, on a device with no server key recorded, keeps the old approval
flow with a server whose answer isn't bound to an address. That keeps
servers from before the address binding working. This will be revisited
once those servers are no longer in use. The request rides in the
challenge, not in a query flag of its own, because a flag could be stripped
too. A device whose one server was chosen for it (an address typed in the
portal, a card's key) asks that server again before EVERY session that
would use the old flow, uses the old flow only after the server signed that
it cannot prove an approval, and remembers on disk every server it has seen
sign that it can (`~/.domovoi/approval-proof-servers.json`): such a server
is never asked the old way again, and the device's code never goes into its
hello.

**The proof.** Six digits is a million possibilities, which a computer tries
in under a second, so nothing either side sends may let the other test codes
offline: not the code, not a hash of it, not an HMAC under it (whoever sees
`HMAC(code, nonce)` with the nonce can try every code). Two parties sharing a
short secret, either of which may be lying, need a password-authenticated key
exchange: this is **SPAKE2** over the 2048-bit MODP group of RFC 3526
(group 14), in stdlib Python (`satellite/pairing_proof.py`, imported by both
the device and the core — one implementation):

1. hello: the device sends `X = g^x·M^w` (`w` from the code, `x` fresh per
   connection) — and **never the code**;
2. the core, holding a code the person typed, sends `Y = g^y·N^w`;
3. both derive `K = SHA-256(context, room, server fingerprint, X, Y, Z, w)`
   with `Z = g^xy`; the device answers with `HMAC(K, "device confirms")`;
4. the core checks that in **constant time**, and only then binds the room
   and sends `HMAC(K, "server confirms")`;
5. the device checks that before it believes anything.

`X` and `Y` each look uniformly random to anyone without `w`, so an
eavesdropper learns nothing, and a party that is lying can test exactly
ONE guessed code per run — and only by taking part in a run the other side
counts. The transcript binds the room and the fingerprint the device proved
for the address it dialled, so a proof from one house's run is worthless in
any other run, with any other key.

**Who can guess, and how often.**

| Who | What they can do | Limit |
|---|---|---|
| A neighbour's or hostile server the device asks | run the exchange with guessed codes | the device answers at most **5 challenges per 30 minutes and 20 a day**, across every server, and a server (its key, and separately its address) whose run did not end in a valid proof is not answered again for 30 s, doubling to 5 minutes. Kept across restarts (`~/.domovoi/approval-proof-budget.json`) and counted in the device's RUNNING time, so a clock that jumps forward (or a server it copies the time from) cannot reset it; a budget file that cannot be read or written counts as spent. At one in a million each, at most about **1 in 50,000 per day of waiting**, however many servers take part |
| A rogue device parked under your room's name | answer the exchange for the code you typed | each typed code serves **one guess** (a confirmation that does not check out uses it up; gone after ten minutes), and the approve route takes five codes per room per five minutes; a failed run is shown on the card ("the room device didn't accept the last code"). Declining, staying silent or leaving is not a guess: the code is put back and nothing is counted |
| Someone watching the network | nothing | no message can be tested against a code |
| Someone relaying between the device and your server | relay the exchange — and win nothing | the device's key check binds the address dialled, port included; the core will not sign for a relay's address — nor for its own address at a port it does not listen on |
| Hostile servers spending the device's budget | delay approval | they cannot approve. While the device may not answer it keeps visiting every server (so its requests do not expire) and DECLINES each challenge; the server it was approved on keeps the typed code (the device's decline puts it back) until the device can answer, within its ten minutes, or the code is typed again. Servers that spend the budget once and leave delay approval by 30 minutes of running time at most for the five-per-window cap, and up to a day if many different servers each spend a share and the daily cap is reached. A hostile server that **stays** and keeps challenging is not bounded that way: answered again each time its hold runs out, it can keep the budget spent for as long as it is on the network. The remedy is to type your server's address in the device's setup portal: the device then asks only that server, and the budget refills. The core caps the arithmetic too: the per-source limit is consulted before any modular exponentiation, which runs off the event loop, and withdrawals count against it |

What the proof does **not** do: it does not encrypt anything, it does not
protect a room after pairing (the pairing token and the server key do that,
as before), and an active man-in-the-middle who can also forge your server's
key is out of scope here as everywhere else on the LAN. A device that loses
power in the half-second between the core binding the room and the device
saving it comes back unpaired while the core thinks it paired; **Reset
pairing** in the room's drawer fixes it.

**Root's records.** A prepared card's root-owned records — the server's
address (`/etc/domovoi/server.url`) and key (`server-identity.json`), which
the clock helper trusts over the satellite account — are not written at
setup for a device that asks every server: the first server that answered
setup's search is nobody's choice, and recording it (and copying its clock)
used to make the clock helper refuse the real server for good. Instead,
once a server has proved the code and the device saved its address and key
in config.toml, the root boot step (`net_settings.refresh_server_pin`)
writes both records — only when root has none, and only after that address
has signed, to root itself, for that key.

**One code for every house, and its own token for each.** The device has one
code — the portal's, shown as the setup network closes, and said out loud —
because the exchange already makes a code worthless outside the house the
person typed it into. Its pairing token, a bearer secret, is a different
matter: each server gets `HMAC-SHA256(token, fingerprint)`, so no server
learns a token it could present to another. The approving server's token
replaces the device's own.

**Mixed versions.**

| Device | Server | What happens |
|---|---|---|
| new, address left blank, no key | new (`pairing_proof` signed in `/v1/health`) | asked, proof required |
| new, address left blank, no key | older | **never asked**: an approval from it cannot be checked. The device logs that it found one and says to update it — or to type its address in the portal |
| new, address typed in the portal (or a prepared card's key) | new | that server only, with the proof; remembered, so never the old way again |
| new, address typed in the portal (or a prepared card's key) | older | the old flow (the code in the hello): the person chose that server — but only once the server has proved its key and signed that it cannot prove an approval, asked again before every session. Without that signed answer (no answer, one that does not verify) the device still connects — so a server that moved is found again — but sends no code; an older server hands out its own |
| older | new | the old flow, unchanged: the core compares the code it was sent |

Spare computers (enrolled with a room code that pins the server's key) and
phones in room mode keep the old flow: their server was chosen by a
key-pinning enrolment, never by discovery.

**Re-pairing.** Re-flashing a Pi, swapping the device, or moving a room to
new hardware gives that room a new token that won't match — so the device is
refused until you clear the old pairing. **Reset pairing** from the dashboard
(Settings → Rooms → room → Overview → Reset pairing) deletes the room's pairing row
so the next connect re-pairs: under strict pairing it parks for approval by
the new device's code like any first pairing. That reset is on the
**security tier** (Bearer-only, `require_admin_security`, `501` before
setup) — it's a security operation, since it lets the next device ask for
the room (and, with strict pairing off, claim it outright).

**Pre-seeded pairing (USB adoption).** The plug-in-and-adopt flow removes
the first-connect race entirely for adopted rooms: at adopt time the core
generates the room's token and stores its sha256 (`POST
/v1/admin/satellites/{room}/pairing/preseed`, admin-gated like the reset),
and the raw token is written once into the device's provision file — so the
device's very first `hello` matches as an already-paired room (case 2, not
a trust-on-first-use claim). This also works under strict mode. Trade-offs
to know: the Wi-Fi password and the raw token sit in cleartext on the FAT
gadget volume for the seconds between adopt and the device applying them
(consistent with the LAN-cleartext posture above — the device deletes the
file before ever re-exposing the volume, and destroys the whole image after
success); the raw token appears once in the preseed HTTP response on the
LAN (same exposure as every admin call until TLS lands); and neither secret
is ever logged on either side. A force re-adopt **rotates** the token, so
the previous device for that room stops matching — deliberate, and the UI
warns before doing it. The scanner treats a removable volume as a setup
volume only when its label is `DOMOVOI-SET` **and** it carries a parseable
`device-info.json` — on Linux the label is read from udev's `by-label`
entry or `lsblk`, so a stick that merely carries the file is not offered
for adoption (the `SATELLITE_ADOPTION_SCAN_DIRS` dev harness is the one
path that skips the label).

**Known limitation — connect-time disruption.** The pairing check runs on the
`hello` frame, but the socket is accepted and the room's in-memory session
slot is claimed a moment earlier, on connect (this ordering is load-bearing:
the server sends `ready` and becomes reachable for broadcasts immediately,
before the satellite has said anything). So an attacker who knows a room's id
can, by repeatedly connecting and being refused, briefly bump the real
satellite out of the broadcast registry — a nuisance denial-of-service on that
room's intercom/timer announcements until it reconnects. They still **cannot
eavesdrop or inject audio** (that needs a validated `hello`), so this is an
availability nuisance, not a confidentiality break. Closing it fully means
gating the session registration on the pairing check, which would change the
connect handshake; it's a candidate follow-up if the nuisance ever matters on
your network.

**Plugin payloads run as root on satellites.** A plugin declaring
`[satellite]` apt packages or a post-install script runs **arbitrary root
code on every satellite** (via the sudoers-allowlisted
`domovoi-apply-payload` helper). This is gated by the plugin's
`permissions.satellite_root` + a mandatory warnings entry surfaced at
install-confirm time — and the trust screen itself lists the packages,
the script and the payload size, not just the flag — transfer is
sha256-manifest-verified, and only
admin-enabled plugins' payloads flow — but there is **no sandbox**, by
design and named honestly. Treat "installed a plugin with
`satellite_root`" as "trusted its publisher with your satellites".

**The satellite service account — what it can and cannot do.** On a card
from media prep, the account the client runs as (`domovoi`) is **not in the
`sudo` group**, Pi OS's `010_pi-nopasswd` drop-in is masked by the
bootstrap, and its root access is exactly the lines in
`/etc/sudoers.d/domovoi-satellite`: `wpa_cli … reassociate`, `nmcli
connection up id domovoi-home` (the house network's profile, by name, since
2026-10-12; cards prepared before then have `nmcli device connect wlan0`
instead, which the client runs only where it cannot raise the setup
hotspot), `systemctl --no-block restart` of its own two units,
`domovoi-apply-payload`, `domovoi-sync-time`, `domovoi-reboot` (argv-less:
`systemctl reboot`, for the no-server self-check), `domovoi-wifi-reset`
(argv-less, cards prepared since 2026-10-17: the Wi-Fi radio off and on,
then the `domovoi-home` profile by name; it refuses while the setup
hotspot's profile is saved) and `domovoi-xvf` (since 1.5.0: the XVF3800 tool
through a root-owned wrapper, `satellite/xvf_guard.py`, that runs it only
for the LED verbs and the five DSP parameters with plain numbers; cards
prepared earlier named `xvf_host` with any arguments until their update
switches them). No rule runs `ALL`. Every one of
those targets is a root-owned path the account cannot edit, and every
script root runs on the device (stage 1, stage 2 as
`/usr/local/sbin/domovoi-stage2`, the two helpers, `domovoi-status`) lives
outside the account's home. `domovoi-apply-payload` reads the request file
only for *which* plugin slugs to apply; it copies each slug's files out of
the account's mirror into a root-owned staging directory of its own,
skipping anything that is not a regular file, runs the post-install script
from there, and writes its log (`/var/log/domovoi-payload-apply.log`) and
state (`/var/lib/domovoi/plugin_payload_state.json`) to root-owned paths
it chose itself. `sudo -n true` as the service account fails. The client's
unit runs under `ProtectSystem=strict`: the file system is read-only to it
except `~/.domovoi`, `~/domovoi` and `/tmp` (`NoNewPrivileges` is
deliberately not set, nor anything that implies it — sudo has to gain
privileges for the helpers to work; `domovoi-apply-payload` re-runs itself
as a transient unit to get out of the read-only view before it touches
apt). The kiosk unit on a video satellite carries the same directive with
the home directory writable.

What that does **not** buy, stated plainly: a plugin with `satellite_root`
still runs root code, because that is what the permission means — the
account is prevented from *choosing* what root runs, not from *receiving*
it from the server it trusts. Which server that is comes from the
root-owned pin the account cannot edit (a `server_fingerprint` it writes
into `config.toml` is ignored when the pin exists), and the payload helper
verifies the signed list against that pin itself before it stages or runs
anything, so the account cannot route root code to itself by choosing the
server either — see *Root checks the list itself* under Server identity.
And `domovoi-provisioning.service` (root, every boot) runs **root's own
copy** of the code (since 1.5.0, `satellite/root_code.py`): the system
Python (`/usr/bin/python3 -E -s -m satellite.root_entry`) from
`/usr/local/lib/domovoi/root-code`, a link to one release under
`root-code.d/`, root's and writable by nobody else; the unit names the
account (`DOMOVOI_SATELLITE_USER`), no path in its home. The account's
synced tree stays where it is, for the client. Root's copy changes only by a
root step at boot that checks the code channel's signed manifest itself
(the one the client kept, `~/.domovoi/code-manifest.sig.json`): the
signature against the root-owned pin, the serial against root's own record
(`/var/lib/domovoi/root-code-serial.json`), then each file's SHA-256, and it
writes only the bytes it checked; a card without the root-owned pin keeps
the copy it has. A card prepared before 1.5.0 switches once, at the first
reboot after its update: that run (the old unit, so the account's tree one
last time) writes root's copy, the wrapper, the new unit and sudoers
(`visudo -cf` first) and reloads systemd, undoing every step on any
failure. So a switched card has no known way from the account to root, and
the support-session check enforces that on every connect; this is not yet
confirmed on a real card. Since
2026-10-12 that root path does real work on every provisioned boot, not
only until adoption: it applies three network settings
(`satellite/net_settings.py`) — it deletes the `domovoi-setup` hotspot
profile (by that name only), turns Wi-Fi power saving off on the house
profile and the radio, and sets the host name to `domovoi-<room>` (with
`/etc/hosts`' `127.0.1.1` line, restarting avahi when it runs; a name it
did not set itself is left alone), keeps root's server-address record
(`/etc/domovoi/server.url`) with a server that moved — only after the new
address, read from the satellite user's `config.toml`, signs a fresh
challenge for itself with the root-owned identity pin, checked by root —
then records what it changed in `/var/lib/domovoi/net-settings.json`,
root's own directory. Root writes nothing into the satellite user's home
for this, and the files it does hand that user at adoption are chowned
without following a link (a planted link is refused): a reviewer showed
the first version overwriting and chowning a root helper through one. The
clock helper on a card prepared since then follows a moved server the same
way, checking the signature itself before it updates its record. This is how a
satellite prepared before those settings gets them: the satellite upgrade
replaces the code this root service runs, and the next boot applies it.
The owner accepted that on 2026-10-12, knowing it widens what the
root-runs-updatable-code path carries; the step touches nothing beyond
those three settings and the record, and the record is the satellite
user's to read, not an input to root. The account can still edit the code
this service runs, exactly as before — the same remaining item. Later that
day the same path gained two more actions, so the router learns the new name
at the first boot instead of the second. First, it installs
`domovoi-hostname.service` (root, a oneshot ordered before NetworkManager),
which does **not** run the account's code: it runs
`/usr/bin/python3 -I /usr/local/lib/domovoi/set-hostname`, a self-contained,
root-owned (`root:root 0755`) helper that imports nothing from the code
tree, cannot see `/home` (`ProtectHome=yes`), and reads only two root-owned
records: `/var/lib/domovoi/hostname-target` (the name the boot step last
confirmed, validated as a host name) and `hostname-set`. It never reads
`config.toml`. The boot step writes the helper and the unit from text it
carries, atomically and without following a link: the same accepted
path, nothing the account did not already control. Media prep writes the
same text on a new card. The unit is enabled once; after that an operator's
`systemctl disable` or `mask` is left alone. On a hand-built unit, the
manual `sudo python -m satellite.net_settings` installs no boot unit unless
it is given `--install-early-unit`, so such a unit still runs nothing at
boot as root that it did not run before. Second, after a rename it made
itself, the boot step asks DHCP once more under the new name
(`nmcli device modify wlan0 ipv4.dhcp-hostname …`). That changes only the
active connection, and nothing is saved. Since 2026-10-17 the same
boot step also puts back a missing **base system package**
(`satellite/base_packages.py`; the office satellite never got mpg123,
because stage 2's offline `apt-get -f install` removed the copy stage 1
had left unconfigured). Once stage 2 has finished, it asks `dpkg-query`
which of the base packages are missing, and only when some are does it run
`apt-get update` and `apt-get install --no-install-recommends --no-remove`
for exactly those names, which are constants in that file: nothing is read
from the account's files or the server, and apt may add dependencies but
never remove a package. It records what it found and did in
`/var/lib/domovoi/base-packages.json`. Before installing it runs
`dpkg --configure -a`, which finishes an interrupted install and removes
nothing, and the whole run has one 20-minute deadline. On a card prepared
while the server's internet access was turned off (stage 1 leaves the
root-owned flag `/var/lib/domovoi/internet-off`) it never goes online: no
package lists are fetched, a package the card's own deb cache holds is
installed from it with `dpkg -i`, and any other with `apt-get install
--no-download`, as `domovoi-apply-payload` does; setup's stage 2 skips
its online package step (no `apt-get update`, no install) there too. The names
being constants does not make them root-owned: like the network settings,
this runs from the satellite account's code tree. It is the same accepted
path again, widened by one more action. The console
login media prep prints on the label is this same account: it gives an
operator a shell and the logs, not root. Root on a shipped unit means the
card in another machine, or a re-flash — and these guarantees hold only
for cards prepared after the change that made them (an earlier Pi keeps
its `sudo` membership until it is re-prepped and re-flashed, and a card
prepared before the helper learned to verify the payload list keeps the
earlier helper until it is re-prepared, because root helpers are not
refreshed by a code upgrade).

**This does not add encryption.** Pairing authenticates *which device is this
room*; it does not encrypt the audio. Combined with the deferred TLS item
below, satellite audio still crosses the LAN in the clear — the pairing token
itself is sent (and only its hash stored), so on a hostile LAN a passive
sniffer could capture a token in transit. Pairing raises the bar from "walk
up and impersonate any room" to "already-on-the-wire at pairing time or
sniffing the token," but the LAN is still the trust boundary.

### The state socket

`/ws/state` is the dashboard's live push channel, and what it pushes is the
household: presence (`people.last_seen`), calendar entries with their
titles, satellite and device details, what each room is playing. Reading it
needs a household credential on the **handshake**:

* `X-Device-Token` — the Android app and anything else that can set a
  header;
* an admin `Bearer`, or the dashboard's `SameSite=Strict` session cookie —
  this socket renders state and nothing more, which is the read tier's bar,
  and a page on another site cannot bring that cookie to the handshake;
* `Sec-WebSocket-Protocol: domovoi.device-token-b64.<base64url(token)>` —
  a browser can set no header on a WebSocket handshake, and a query string
  would print the token into every access log, so a paired-but-not-signed-in
  browser (a kiosk) offers it as a subprotocol instead. It is base64url
  with the padding stripped because RFC 6455 requires each element to be an
  RFC 9110 *token*, which a household token an admin chose need not be; the
  legacy `domovoi.device-token.<token>` spelling is still accepted for a
  browser on a cached bundle. The server echoes back exactly the element it
  chose, which is what keeps the browser from dropping the connection.

Anything else is refused: the socket is closed before it is accepted (the
server answers the upgrade **403**), so it is never registered with the
broadcaster and is pushed nothing at all. Before first-run setup there is
no token to hold and the socket keeps the same pre-setup grace as the rest
of the surface.

The choice here was to gate the socket rather than trim what it carries: a
client that belongs to the household sees exactly what it saw before, and
one that does not sees nothing, instead of everyone getting a redacted
stream that is still a presence feed. Until 2026-10-08 that held for the
socket only — the HTTP reads of the same presence, calendar and satellite
state still answered the LAN, so polling them was the feed this gate
denied. They take the household tier now (see *Device tier*, "So is who is
home"), so the socket and the reads beside it answer the same callers.

**Chats are not on the socket (1.5.0).** Every paired phone and browser gets
every event, so the two that concern chats carry no chat content.
`chat.changed` is an opaque digest (an HMAC under a key that lives only in
the web process's memory) that moves when any chat is written: no thread
count, no time, no id. Each client then reads its own list over HTTP,
which shows it only the chats it may see (`domovoi/chat_access.py`).
`help_deliveries.changed` rows carry ids and a time, and as the title only
the kind ("Photos from Domovoi", or nothing), never the chat's own title;
`person_id` and `thread_id` stay so the phone apps can tell which rows are
theirs. Until 1.5.0 the first carried the house's chat count and last-write
time, and the second each delivered chat's title.

## A room phone (Android room mode)

A spare phone or tablet can be a room (docs/SPARE_DEVICE_SATELLITES.md, "Phones and tablets";
`android/.../roommode/`). It speaks the satellite protocol on
`/v1/stream/{room}` like a Pi and is approved like one (strict pairing, the
approval card, the code shown on its screen). What it holds, and what it
does not (owner decision 2026-10-12, "room key only"):

| Holds | Where | Notes |
|---|---|---|
| The room's pairing key | `shared_prefs/domovoi-room-vault.xml`, AES-256-GCM under its OWN non-exportable Android Keystore key (`domovoi-room-key`), the household vault's format | 32 random bytes minted on the phone; only its sha256 is ever stored by the core. A new room or server mints a new one |
| The pinned server fingerprint, the core's address, the room | `shared_prefs/domovoi-room.xml` | From the room code (`domovoi-room:1?core=…&fp=…&room=…`), which carries no secret. Nothing is trusted on first use: the fingerprint is the decision. The core must be on the home network, https or not (RFC 1918 IPv4, IPv6 fc00::/7 or fe80::/10, or a name ending in .local, .home.arpa, .lan or .internal; never loopback, 100.64/10 or 169.254/16): a room code from a web page naming a public host is refused, so no room streams its mic out of the house. The parser is held to the shared contract, `docs/uml/spare-device-enrol-fixture.json` (the reference is `satellite/enrolment.py`) |
| The approval code, the pushed wake word, the last signed-list serials | `shared_prefs/domovoi-room.xml` | |
| The listening models and the sound clips | `files/room/` | Each checked against a list our server signed; the openWakeWord base models also against the pins the core holds (`OWW_MODEL_FILES`) |
| **Not** the household device token | | A phone that is also a household device keeps its token in the app's vault, **unused**: while room mode is on no request carries it (the app's one client asks `RoomStore.isActive` before attaching it, `AppContainer.kt`), the live state socket is closed, and the normal app is locked (`MainActivity` sends anyone to the room screen) until the person exits with the phone's device credential (`KeyguardManager`). Room mode's own requests go out on a client with no token interceptor at all |

Every backup and device-to-device transfer excludes these files, like the
rest of the app's data.

**Before every connect** the phone proves the core is the pinned one, the
Pi's way (`satellite/server_identity.py` `verify_server`, ported in
`RoomIdentity.kt`): `GET <core>/v1/health?challenge=<fresh nonce>&addr=<host:port
dialed>` must come back signed by the pinned key over the nonce AND that
address; an unbound answer, another address, another key or a relayed
answer (`addr_refused`) is refused and nothing is sent. Not the app's
`IdentityGate`, which proves the web backend on 6369, unbound, per network.

**File lists** — `/v1/wake-base` (the openWakeWord base models, a channel
added for phones), `/v1/wake-models` and `/v1/sounds` — are taken only
inside an envelope the pinned key signed (`signature_v2`, freshness by
serial), and every body only when its digest is the one listed. A model is
parsed by ONNX Runtime in the app, so a host on the path does not get to
choose it.

**Network:** the room's traffic is bound to the Wi-Fi (or Ethernet)
network: with no Wi-Fi the room is offline rather than carrying its
microphone over mobile data. The room's client follows **no redirect**,
HTTP or WebSocket (its upgrade is also tagged, which the app's own redirect
rule never follows): a 3xx from the proved core is an error, never a hop
that would hand another host the hello with the room's pairing key. Plain `ws://` / `http://` on the LAN, as for
Pi satellites, and only to home-network addresses (the app's cleartext
rule).

**The microphone:** a foreground service of type microphone, started only
from the room screen (Android's rule; a restart Android makes by itself
never takes the mic, it posts "tap to resume"), with Android's
notification and green dot for as long as it runs. Mute closes the
recorder within one frame in every state (listening, the acknowledgement,
a command, the wait for a reply, a drop-in): the mic class itself refuses
to read or open while muted, and a command muted half-way is cancelled,
never sent for transcription. The screen's mic chip follows the recorder
itself, so it never says "mic off" while one is open. A drop-in (the
microphone streamed to another room) is accepted only on a phone with an
echo canceller and only when the core says the call is full duplex. The
room screen shows over the lock screen so anyone in the room can see its
state and mute it. **Its controls work over the lock screen too, and do
exactly what saying it in that room does:** anyone in the room can pause,
resume or skip what plays (for a group, the whole group, as the server
applies a group's pause or skip to the group when it is said), change
this room's volume, and stop a timer or alarm ringing there; nothing
else. Leaving room mode takes the device credential (on a
phone with no screen lock, a confirmation that says so). **The screen
stays on only while the phone is locked and on its charger**
(`RoomLockRules.keepScreenOn`, the one place the room screen sets
`FLAG_KEEP_SCREEN_ON`): over the lock screen, Home or Recents meets the
lock. Once someone unlocks it, the screen times out as the phone's
settings say and the phone locks itself; the room screen says so in one
line ("press the power button to lock this phone"). A phone with no
secure lock has nothing to lock behind and stays on while charging. The
decision is re-made on screen on/off, unlock, focus change, plug and
unplug, and every few seconds while shown. **A phone that
holds a household token needs a screen lock to be a room**: room mode
does not start without one, and stops listening if it is removed while it
runs (re-checked at every start and return to the room screen); a
room-only phone may have none. Leaving offers to keep the room or forget
it (its key deleted). The notification's Stop listening only turns the
mic off; on Android 12+ it asks for the unlock first, below 12 it does
not (and does not leave room mode either way).

**The household side while a room:** entering room mode cancels any
save-to-device download still carrying the household token, stops the
background timer sync and cancels every household timer alarm mirrored
onto the phone (the timer receivers also stand down while room mode is
on, so nothing household rings on a room phone), closes the live state
socket, and removes the household app's task from Recents (no screenshot
of it stays there). A room the phone was casting to plays on: the phone
detaches, it does not stop another room's music.

**The room display (1.4.0):** a room phone that asks for it in its hello
shows what its room is playing and its timers and alarms, sent over the
room's own socket and nothing else; never a reminder, since anyone in the
room can read the screen ([Timers and reminders](#timers-and-reminders-house-wide),
"On a room phone's screen"). A song's cover is fetched only from the
room's own core and only at `/v1/music/cover/<digits>` (any other path,
percent-encoding or `..` is refused), and its size is read before it is
decoded: a cover with a side over 4096 px or longer than 8:1 is not
drawn, and the rest are decoded to at most 1024 px on the long side, so
a crafted cover cannot crash the room. Since 1.5.0 the frame may also
carry photo and video results asked for by voice in that room, for 90
seconds (`domovoi/room_media.py`): never filtered by a person's face for a
guest's voice, captions drawn as text only, and thumbnails from the open
`GET /v1/room-media/{token}`, where a random token kept only in the core's
memory names one shown item, works only while those results are on the
screen (10 minutes at most), is answered `no-store` and is blanked in the
access log. A recognized voice's "photos of Sarah" does show on the
room's screen for those 90 seconds, to whoever is in the room: the person
who asked is in that room. The video satellite's kiosk reads the same
results from the device-read `GET /v1/admin/room-media/{room_id}`
through the dashboard; the `GET /v1/admin/snapshot` (device read since
security review round 7) carries only `{room: results id}` (security review 2026-11-23, H1).

**One microphone owner:** room mode, the phone drop-in call, the chat mic
and phone chats (Domovoi on this phone) ask `audio/MicArbiter` first; while room mode
is on the others are refused with words, not silenced by Android.

**Debug builds only:** a test feed (`src/debug`, `DebugFeedReceiver`) can
replace the room's microphone with recorded audio for the emulator run.
Its receiver requires `android.permission.DUMP` (adb's shell holds it, an
installed app cannot) and is not in a release APK; the main code's hook
(`RoomTestHooks.feed`) is never set there.

**Residual:** a debuggable build can be driven to open the room key by
anything running as the app (`run-as`, a debugger), as for the household
token; a release build closes that.

### The app from your own server (the join page)

Since 2026-10-15 the server hands phones the Android app itself
(`domovoi/android_app.py`): the spare-device QR code opens the core's join
page, `GET /join` (`domovoi/join_page/`), which downloads the APK from the
same server and then opens the app as the room. An executable served to
devices, so:

* **What may be served is pinned in the repo, not chosen by the server.**
  `android/release.json` (written by the owner's release script, committed
  with the release) names, per ABI, the APK's file name, size and SHA-256,
  and the SHA-256 of the **release key's signing certificate**. The key
  itself never leaves the owner's machine; no key, password or keystore is
  in the repo or CI.
* **Every APK is checked the way Android checks it, not by a hash from the
  same file.** Before an APK is kept, and again (once per change on disk)
  before it is served: its size and SHA-256 are the manifest's; its own APK
  Signature Scheme v2 block (and v3, when present) is verified — the
  signer's RSA PKCS#1 v1.5 signature over its signed data, the first
  certificate carrying that same public key, and the content digest over
  every byte of the ZIP entries, central directory and end record
  (`domovoi/apk_signature.py`; the RSA arithmetic by `cryptography`
  since 1.3.0, see [Which crypto library does the arithmetic](#which-crypto-library-does-the-arithmetic);
  cross-checked against `apksigner` on the test fixtures); that certificate's SHA-256 is the
  pinned one; and it carries native libraries for exactly its entry's ABI.
  A v2 block is required (Android 8 reads no v3), and a v3 block its
  stripping-protection attribute names must be there (Android refuses a
  stripped one too); any v3.1 block is refused, since an Android 13+ phone
  would believe its signer over v3's; RSA-PSS, ECDSA, DSA, keys under
  2048 or over 8192 bits, exponents over 2^32, several signers and key
  rotation are refused. The security review's forgeries (another key's
  v3.1 beside the release blocks, v3 stripped, a second signer in v2 or
  v3, the pinned certificate signed by another key) are test fixtures.
* **Where it comes from:** only
  `https://github.com/coders-farm-official/domovoi/releases/download/<tag>/<file>`
  (the URL is fixed by the manifest's tag and file name), through the
  outbound gate (public addresses only, each redirect vetted): at install,
  where `scripts/linux/provision.sh` (its `phone-app` step, as the service
  user) calls the same `fetch` and `check_apk` with the gate held open for
  that one call, whatever the internet answer, like the voices and models
  it fetches ahead (owner decision 2026-11-15, which replaced the
  2026-10-15 rule that only an admin's press starts the first download; a
  failure there is never fatal, and the install says so); or when an admin
  presses **Download the app to this server**
  (`POST /v1/admin/android-app/fetch`), refused under
  `INTERNET_ACCESS=never`. The core itself never starts a first download.
  Until the app is here the dashboard says the server needs the internet
  once to download it, or an admin uploads it.
  One more exception keeps the app current: after an update
  brings a newer release, a server that already holds an older one and
  whose internet answer is `always`, `sometimes` or not given yet fetches
  the new one by itself, once per start with backoff
  (`android_app.auto_refresh`, owner decision 2026-12-07; never under
  `never`, never during a container-guard freeze), through the same
  `fetch` and `check_apk`: each file's pinned size, SHA-256 and release-key
  signature. Until it is here the older release keeps serving: its files are
  held to the pinned release key's signature and their ABI (their folder
  and names say which release; nothing else in it is trusted), and
  `min_served_version_code` in `release.json` rules out releases that must
  not be served any more. Or an admin's upload
  (`POST /v1/admin/android-app/upload`), kept only if it is byte for byte
  one of the manifest's files and passes the same checks. Nothing partial is
  ever in place: a download or upload lands under a temporary name and is
  moved in only after the checks.
* **Serving** (`GET /v1/android-app/files/{name}`) is open on the LAN, like
  the satellite code bundle, because the phone asking has not joined the
  household; only a name the manifest lists, only bytes that still pass
  (re-checked whenever the file's size, mtime, inode or ctime changes).
  Paused (423, "Paused by Domovoi's container guard…") while a tamper
  incident is open, with the fetch and the upload. The upload route reads
  its body only after the admin gate, so nobody else's upload is ever read
  or spooled to disk (`/api/voices/piper` likewise, since the same review).
* **The join page** is static, served by the core with its own
  `Content-Security-Policy` (`default-src 'none'`, this server's script and
  style only, nothing inline, no frames, `connect-src 'self'`) and
  `Referrer-Policy: no-referrer`. The room code rides in the URL fragment,
  which browsers never send, so it is in no server's log; the page shows
  the room's name with `textContent` only, and refuses, in plain words, a
  code that names any server but the one the page came from. Its button is
  an Android
  `intent:` link to the app's `domovoi-room:` handler restricted to package
  `com.domovoi.app`; the app then checks the code it was handed in full
  and makes the server that code names prove the key that code names (the
  link only fills the form). That is only as good as the code the page
  handed over: see below.

**What this does not cover, plainly.** The join page trusts the LAN like
any plain-HTTP page: it and the APK travel unencrypted, like the
dashboard, and the page cannot prove which server sent it. **Someone
who can answer for the server's address on your network can swap the
room code the page hands to the app**, its core address and fingerprint
included: the app then pins *their* server, which proves *their* key, and
the "this server" check on the page proves nothing to them. For an intact
pin, scan the dashboard's code with the app's own scanner (Domovoi Room
→ scan): that code comes straight from the dashboard's screen, and the
app makes the server prove the key in it before it writes anything.
The same attacker
(a spoofed router, ARP or DNS) could also show a phone a different page
with a different APK; Android accepts any validly
signed app the first time it is installed, and the phone has no way to
know our key. After that first install, Android refuses an update signed
by another key, so a phone that has the real app keeps it. Someone who can
change the server's own checkout can change what it hands out, as they can
change everything else it runs. Chrome may warn before a plain-HTTP APK
download, Android asks once to allow installs from the browser, and Play
Protect may offer to scan the app; the page says so. From some date in
2027 Google's developer verification is to block sideloaded apps from
unregistered developers on certified phones: the release key's
certificate has to be registered before then
(android/README.md, "Publishing a release").

## A room phone (iPhone room mode)

The iPhone app can be a room too (`ios/.../RoomMode/`), with the same
protocol, approval, pinned server key and signed file lists as the Android
room above. The room's pairing key is in the Keychain under room mode's own
service; a phone that is also a household device keeps its household token,
**unused**, while room mode is on (`HouseholdLock`), and the normal app is
sealed until the person leaves room mode with Face ID, Touch ID or the
passcode. As on Android, a phone that holds a household token needs a
passcode to be a room.

**The phone stays unlocked while it is a room.** iOS stops an app's
microphone when the phone locks or the app leaves the screen, so a room
only listens while Domovoi is open on its room screen, and the app keeps
the screen from locking (`isIdleTimerDisabled`) for as long as the room
runs; it dims instead. That means anyone in the room can swipe up to the
phone's other apps: Messages, Photos, Mail and whatever else is on it. The
Domovoi household app itself stays sealed (leaving room mode takes the
phone's unlock), but nothing else on the phone is protected by room mode.
Android's room screen, by contrast, shows over the lock screen and the
phone itself stays locked.

What to do about it, as the setup says:

* **Guided Access** keeps the phone in Domovoi: Settings → Accessibility →
  Guided Access, turn it on and set its passcode, then triple-click the
  side button on the room screen and Start. Ending it takes a triple-click
  and that passcode.
* Or **use a spare iPhone with nothing personal on it**.

The setup's explainer and its passcode screen say this in those words. On
a phone that holds a household token (someone's own phone, not a spare
used only as a room) the room screen keeps a line saying the phone stays
unlocked, with the way to Guided Access, for as long as Guided Access is
off (`UIAccessibility.isGuidedAccessEnabled`); it cannot be hidden. On a
room-only phone it is a tip that can be hidden (`RoomGuidedAccessTip`).

## Response headers and cross-origin rules

Every response this process makes — the dashboard shell, the static
bundle, plugin assets, API JSON, and the refusals above — carries:

| Header | Value | What it buys |
|---|---|---|
| `Content-Security-Policy` | see below | Nothing may frame this page; no plugin or object embeds; no `<base>` rewriting every relative URL on it. |
| `X-Frame-Options` | `DENY` | The same, for anything that predates `frame-ancestors`. |
| `X-Content-Type-Options` | `nosniff` | A stored file served back from `/api/files/raw` is treated as the type the server declared, never guessed into a page. |
| `Referrer-Policy` | `same-origin` | Media reads may carry the household token in the query string (`?device_token=`), and a referrer would hand that URL to whatever you click through to: no other site is sent one. This server is, so a public page behind a proxy that hides its visitors can be told from a home one. |

The policy is `default-src 'self'` with `object-src`, `base-uri` and
`frame-ancestors` set to `'none'`, and three deliberate loosenings:

* `script-src` allows `'unsafe-inline'` and `'unsafe-eval'`. The dashboard
  compiles its own JSX in the browser (`@babel/standalone`) and runs a
  plugin's page code through `new Function`; without both, the bundle is a
  blank page. This is the cost of the zero-build frontend, and it is why
  the other directives are worth having.
* `connect-src` is open. The server switcher points one dashboard at
  *another* Domovoi on the LAN, and CSP cannot express "any RFC 1918 host"
  the way the CORS regex can.
* `img-src` / `media-src` are open, because a plugin page renders artwork
  from whatever service it fronts.

**CORS is pinned to this process's own port.** A LAN host (or `localhost`,
or an mDNS `.local` name) *on the web port* may make credentialed
cross-origin calls — that is the server switcher, and nothing else. The
previous rule allowed any port on a LAN host, and a port is not a site: a
page served by some other service on the same machine sat inside the
allowance and could read this API with the dashboard's cookie attached.

The plugin-install proxy also refuses a body over 64 MB (`413`) rather than
buffering it, since the core — not this process — is what decides whether
the caller may install anything.

**A wrongly shaped request never comes back.** On both processes a `422`
for a body or query in the wrong shape keeps where and why (`loc`, `msg`,
`type`) and leaves out the value itself (pydantic's `input`, and its
`ctx`): a too-short new admin password, or a secret posted in the wrong
shape, does not come back in the answer, and so never reaches a toast, the
browser console or a proxy that logs bodies. These hand-written refusals
say what is wrong in words, without the value sent or a server folder: a
document path outside the Documents folder, a podcast file outside the
Podcasts folder, an unknown board or microphone on a satellite card; the
log keeps the detail. Other hand-written refusals may still quote back an
id or a name the caller sent (an unknown room, plugin or list, say).

## HARDENING BACKLOG — deferred in v1, on purpose

These are not oversights; they're documented scope decisions. Plain
statements of each, with the risk you accept by running Domovoi as it is:

### 1. No TLS on admin flows (or anything else)

All HTTP — including **first-run setup, admin login, and every
Bearer-authenticated request** — runs over **plain HTTP on the LAN**. The
session cookie is deliberately not marked `Secure` (it would never be sent).

**Risk accepted:** anyone who can capture packets on your network (a
compromised machine, a hostile Wi-Fi client, a bad AP) can read the admin
password as you set or enter it, and can lift a live bearer token and
replay it while it lives: an hour from its last admin action, and longer
if the replays themselves are admin changes, up to its 90-day cap. On a healthy WPA2/WPA3 home LAN
the capture bar is real but not high — a compromised laptop on the same
network clears it.

**Until it lands:** treat the admin password as LAN-visible-in-transit —
don't reuse a password you care about elsewhere. Note that a satellite
pairing token is likewise sniffable in transit on a hostile LAN even though
the server only stores its hash. Do admin work from a machine you trust on a
network segment you trust, and never expose either port past your router.

TLS is the top of the hardening list. (Satellite pairing tokens,
previously deferred alongside it, shipped — see "Satellite pairing (WS auth)"
above.)

**The Android app's side of this.** The app accepts plain HTTP (and `ws://`)
only towards the home network — RFC 1918 addresses, loopback, link-local,
the emulator host, and names under `.local`, `.home.arpa`, `.internal`,
`.lan` and `.home`; any other server address must be `https://`, and a
plain-http address outside that set is refused before a connection is
attempted, with a message that says so — in the picker, in **Settings →
Phones & browsers** (which until 2026-10-08 saved any string unchecked) and for
the save-to-device downloads, which go through the system `DownloadManager`,
a separate HTTP stack the app's client never sees, and are refused before
they are queued. That stack keeps every request header in its own database
and replays it on retries and resumes, so it is handed the household token
only for the one save on the device tier (the video stream), after a fresh
identity proof, over unmetered networks only, and an unfinished
token-bearing download is cancelled when the network changes; music,
podcast and audiobook saves are open reads and carry no credential. A
finished video download's row keeps the header in that private database
until the download is removed (android/README.md). The platform half is
`android/app/src/main/res/xml/network_security_config.xml` (system trust
store only; the TOFU pin for the server certificate lands there when TLS
does); since Android's config cannot express an IP range, the whole rule is
enforced in `net/CleartextPolicy.kt` on the app's single HTTP client. That
client puts the household token only on requests to the active server
itself and strips it from everything else (`net/TokenScope.kt`) — on every
hop: the app follows redirects itself (`net/RedirectPolicy.kt`), so a
`3xx` to another host loses the token, a plain-http hop to a public host
is refused before any connection, and a WebSocket upgrade is never
redirected — and the exported media session — which any app on the phone may bind to, as every
`MediaSessionService` is — admits only this app, the system's own
controllers and Android Auto, and takes no media item from any of them
(`player/SessionAccess.kt`), so no other app can make the authenticated
player fetch a URL of its choosing. The app also opts out of device
backups (`allowBackup="false"`, `dataExtractionRules`), so nothing it stores
— server address, device id, the pinned server identity and the sealed
pairing token, and the phone chats' model and conversations — is
copied to a cloud or `adb` backup or moved in a device-to-device transfer.

**Phone chats** (Domovoi on this phone; android/README.md) answer on the
phone. Their own network requests are few, and each is started by the
person: the model download its owner starts, over HTTPS to a URL pinned
to one Hugging Face commit, through the app's client without the
household token (the redirect rules above apply), Wi-Fi only unless the
owner allows mobile data, and the file is used only once its SHA-256
matches the one compiled into the app; a lookup after its allow card
([Looking things up](#looking-things-up-chat-lookups)); and, when the
person picks it, a document, a letter photo or a draft handed to the
paired home server ([Documents in chat](#documents-in-chat)). The model
itself reaches nothing: a unit test holds that, in the phone chat's code,
only the downloader and the lookup clients name an HTTP client (the
home-server hand-offs are made by the chat screens, on a tap), and that
LiteRT-LM's and sherpa-onnx's Java layers name no networking class; the
first measured runs, before lookups existed, were 0 bytes in and out while
it answered. Asking it by voice adds the **microphone**: it opens only on a
tap of the chat's mic (the permission is asked then), one owner at a
time (`audio/MicArbiter.kt`), and closes at the end of speech, on stop, or
when the assistant leaves the screen; the audio stays in memory and is
dropped once transcribed on the phone, and only the transcript is kept, as
the question. Its spoken replies come from the phone's own voice, opened
without asking the server for anything. Debug builds alone can be fed test
audio in place of the microphone, from the app's private storage.

### 2. "This is me": anyone may claim a person nobody has claimed

A phone or browser claimed as a person (2026-11-12) files the songs it
plays under them and, holding its claim key, may clear their listening
history ([Whose phone or browser this is](#whose-phone-or-browser-this-is-this-is-me)).
The key closed the copied-device-id hole; what stays open is the first
claim itself, which needs no password by the owner's choice.

**Risk accepted:** any household device can claim a person nobody has
claimed yet — a child, or anyone who only uses voice — and 10 minutes later
clear their listening history from it. Song attribution ("listening as", a
room's starter) stays self-asserted.

### 3. Smaller known limits

- **Pairing proof and the satellite's own token.** The pairing proof is not
  yet bound to the satellite's own token. A device at the server's own
  address could make a room's pairing fail, but cannot take the room over.
  A protocol update is planned.
- **A claim made before claim keys existed.** A person's device claim made
  before claim keys existed can be re-claimed by another household device
  that says "this is me". Re-claiming from your own device, with a key,
  closes it, and a later update stops chat reads from showing device ids.
- **The music-mix sliders and the claim key.** For now the sliders accept a
  change from any household device for its own claim without the claim key.
  The apps will start sending the key, and the server will then require it.

**Until it lands:** the People page shows whose each device is, and an
admin can see and change every device's person in Settings → Phones &
browsers → Known devices (which wipes that device's key). If later phases
hang more on a claim than listening history and favourites, the next step
is an admin's yes for the first claim of a person, too.

---

*If something here worries you, [FAQ.md](FAQ.md) has the shorter
reassurances and [TROUBLESHOOTING.md](TROUBLESHOOTING.md) the practical
fixes. If you find a vulnerability, please report it privately as
[SECURITY.md](../SECURITY.md) describes, not in a public issue.*
