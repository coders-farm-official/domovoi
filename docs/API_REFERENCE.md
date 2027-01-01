# Domovoi HTTP API Reference

Domovoi runs two FastAPI processes. This document covers both, endpoint by
endpoint, as implemented in `domovoi/main.py`, `domovoi/plugins_runtime/installer.py`,
and `web/backend/`. A machine-readable spec for the web process lives at
[`web/openapi.json`](../web/openapi.json) (regenerate with
`python -m web.scripts.dump_openapi`).

| Process | Base URL | Source |
|---|---|---|
| **Core voice service** | `http://<server>:6370` | `domovoi/main.py` (+ plugin routers) |
| **Web dashboard backend** | `http://<server>:6369` | `web/backend/main.py` (+ plugin routers) |

Related reading: [ARCHITECTURE.md](ARCHITECTURE.md) for how the two processes
relate, [SECURITY_PRIVACY.md](SECURITY_PRIVACY.md) for the trust model behind
the auth tiers, [PLUGIN_DEVELOPMENT.md](PLUGIN_DEVELOPMENT.md) for writing
plugin routes, and [uml/satellite-protocol.md](uml/satellite-protocol.md) for
the satellite WebSocket frame contract.

---

## 1. Conventions

### 1.0 Callers from outside the home network

A caller whose address, or any address a forwarding header names, is not on
the home network must present the household token or an admin Bearer (or,
on `GET`/`HEAD` and sockets, the admin cookie, the media cookie or
`?device_token=`), whatever the route's tier says below; the pre-setup grace
never applies. Otherwise: `401` with `{"detail": ..., "code": "outside_home"}`
(`429` with `code: "outside_home"` once a source keeps sending wrong tokens),
and a socket is closed `1008` before it is accepted. Open to outside callers
on `:6369`: the dashboard's files, `GET /api/health`, `/api/house`,
`/api/auth/status`, and `POST /api/auth/login`, `resume`,
`phone-grant/exchange`, `phone-grant/revoke`. On `:6370`: `GET /v1/health`
and `/v1/alive`; the drop-in, kids-listen and calls sockets keep their own
sign-in check; `/v1/stream` and `/v1/room-audio` take an already paired
device only; a room device's downloads are served to the address of a paired
device connected now. Rules:
[SECURITY_PRIVACY.md](SECURITY_PRIVACY.md#reaching-your-house-from-outside).
`GET /api/health/recent-problems` (and the core's `GET /v1/admin/health/recent-problems`) adds `outside_refused_at` (UTC ISO) once an
outside caller has been turned away since the servers started. Flag:
`outside_signin`.

### 1.1 Auth tiers

Domovoi's posture is LAN trust with two credentials layered on top: a
per-household **device token** for ordinary actions and an **admin
password** for destructive / code-adjacent ones. First boot writes an 8-word
**setup code** to `~/.domovoi/setup-code.txt` (mode 0600, valid for 24 h —
a restart after that writes a fresh one); the core prints it only when its
stdout is a terminal, and its log carries the file's path, never the code;
`POST /api/auth/setup` exchanges that code + a chosen password for the admin
credential (argon2id hash) and a session token. Tokens are 256-bit bearer
values — only their sha256 is stored. A session **signs out after 1 hour
idle**: `ADMIN_IDLE_TIMEOUT_MIN` (60) minutes after its last admin action —
a write (`POST`/`PUT`/`PATCH`/`DELETE`) that passed an admin write gate
with its Bearer; reads, the status probe, sockets and resumes never count —
under a 90-day absolute cap (there is no 30-day sliding expiry any more).
Changing the password revokes every other session. Both
processes validate against the same `admin_sessions` table, so a token
minted by the dashboard works on the core too. See `domovoi/admin_auth.py`.
The dashboard keeps the token in page memory only; for
`ADMIN_RELOAD_WINDOW_MIN` (default 60, at most the idle hour) minutes after
the session's last admin action a reloaded page takes the same token back
through the HttpOnly session cookie (`POST /api/auth/resume`, same origin
only; §3.1). The cookie is a secret of
its own, never the token: the session row keeps its sha256 and the token
wrapped under it. The resume also needs the session's **resume key**
(1.5.0, V092): a second secret the sign-in answer carries, which the
dashboard keeps in its own origin's `localStorage` (the cookie reaches
every port of the host; the key does not).

The **device token** is one secret per install, minted at the first boot of
either process into the `household_device_tokens` table and mirrored to
`~/.domovoi/device-token.txt` (mode 0600, next to the setup code). Clients
present it as the `X-Device-Token` header; an admin Bearer always passes the
same gate. Admins read it from `GET /v1/admin/device-token` /
`GET /api/auth/device-token`, replace it with one of their own on the bare
`POST` and rotate it from the `/rotate` siblings. It is rotated
automatically when first-run setup completes, so a token read during the
pre-setup window does not outlive it — read the file *after* claiming admin.

**Format.** Treat the value as **opaque**. A *generated* token is eight
words from a 256-word bank, hyphen-joined and lowercase —
`acorn-maple-river-thistle-harbor-quartz-willow-ember`, 64 bits, the same
strength and the same bank as the setup code. An admin may replace it with
anything they like, so a parser must not assume that shape: the rule the
server enforces is **printable ASCII (0x20–0x7E), 12 to 128 characters**,
stored verbatim with the outer whitespace trimmed. `Maple Street, 1984!` is
a valid household token. Do not match `^[a-z-]+$`, do not assume a fixed
length, and do not lowercase it.

Non-ASCII is refused at the point it is set, and clients should refuse it
too: HTTP header values are decoded as latin-1, so a UTF-8 token arrives
mojibake'd and silently never matches, and OkHttp throws on the request
builder rather than returning an error.

**Matching.** Two forms are accepted. The *exact* stored value always (after
trimming what the client sent), and the *canonical* form — trimmed,
lowercased, every run of whitespace / underscores / hyphens collapsed to one
hyphen — but only when the stored token is itself canonical. A generated
phrase is, so typing one back with spaces or capitals still pairs; a
`MyT0ken!!` an admin chose is not, so it is matched exactly and its capitals
carry their entropy. Installs created before 2026-09-23 hold a 64-hex token,
which is canonical and keeps validating unchanged.

**Wrong tokens are throttled.** Presenting a wrong `X-Device-Token` (in the
header, the query or the WebSocket subprotocol) is charged to a per-source
exponential backoff after five free attempts: 1 s doubling to a 5-minute
cap. While a source is throttled the gates answer **429** with
`Retry-After` — including for a *correct* token — and the value presented
is not looked at. A correct token clears the counter, and a request that
also carries a live admin Bearer is never charged.

Clients carry it without being asked twice. The dashboard stores the token
per server in `localStorage` and attaches the header to every call; a refusal
whose detail names the header opens a "pair this browser" prompt and the
refused request is replayed once the phrase is entered (the browser
canonicalises it first, so the value it stores and offers as a WebSocket
subprotocol is always the hyphenated form), while an admin login
fetches `GET /api/auth/device-token` and pairs the browser silently. The
Android app keeps it sealed under an Android Keystore key (AES-256-GCM,
`data/TokenVault.kt`) and sends it on every request to the server it was
issued by — and to no other scheme, host or port, on any redirect hop — on
the `/ws/state` socket and on the drop-in call socket, after that server
has proved its identity against the key pinned when it was trusted, on the
current network, within the last ten minutes and since the app last came
to the foreground (`GET /api/health?challenge=`). Browser
WebSockets cannot set headers, so the dashboard's first `/ws/state` frame
carries `{"subscribe": [...], "device_token": "..."}` instead; the Android
socket uses the header.

Every endpoint below is labeled with one of these tiers:

| Tier | Meaning |
|---|---|
| **Open** | No auth. Daily-use surface, LAN trust. |
| **Device (`X-Device-Token` or Bearer)** | `require_device`: a valid `X-Device-Token` header **or** an admin Bearer. `401` with neither or with a stale token; `403` with only the dashboard cookie. Keeps the pre-setup grace so a fresh install works. This is the tier for ordinary household actions on BOTH hops: a turn, an announcement, playback and the room queue, and on the dashboard also the calendar, lists, playlists, chat, news, podcasts, audiobooks, a person's memories and favorites, device registration, and the satellite verbs the core puts on the same tier (label, timers, announce, volume). |
| **Device read** | `require_device_read`, the READ half of the device tier: everything **Device** accepts, plus the dashboard's session cookie and the household token as a `?device_token=` query (for what a browser fetches by URL — an `<img>`, a `<video>`, an `<audio>`, `window.open`). `401` with none of them, with a stale token or a wrong query token; nothing that writes reads the query. Wrong query tokens are counted apart from wrong headers (and `Sec-Fetch-Site: cross-site` ones apart again), and a token presented with an `Origin` that is not on the home network is `401` and counted nowhere. Same pre-setup grace. The tier for the Documents / Files / Images / Videos reads and — because household speech and personal content are for paired devices only (2026-09-26) — for reading back conversations, voice notes, chat, wake-word recordings and a person's memories, favorites and preferences; and for who is home and the calendar (the people roster, the rooms and their session lists, the pending-adoption list, the calendar reads) and for when a room is in use (a room's play history, its satellite's reported config, the speech latency summary). |
| **Device media** | `require_device_media`: everything **Device read** accepts, plus the dashboard's read-only media cookie (`domovoi_media_<port>`, HttpOnly, SameSite=Strict, an HMAC that is not the token and ends when the token rotates) on `GET`/`HEAD` only. Worn only by the routes a page loads by URL (an `<img>`, `<video>`, `<audio>`, `window.open` or download link): image raw and thumbnails, video stream and poster, document raw and exports, chat uploads, chat document files and draft exports, file and audiobook downloads, wake-word clip and preview audio; a plugin's `@device_endpoint(by_url=True)` GETs, and every `@device_endpoint` GET of a plugin that marks none (per plugin, SDK 1.27). No other JSON read and no write takes the media cookie. |
| **Device or guest (playing room)** | `require_device_or_active_room_guest` (core) / `require_device_or_guest` (web), and the read half `require_device_read_or_active_room_guest`. A request carrying ANY credential is judged by exactly the **Device** (or **Device read**) gate, answers included. A request carrying none, on a box past setup, is a **guest**: the core lets it act only while that room is playing (MPD `play` or `pause` with a current song; `403` otherwise, the same sentence for a room that doesn't exist), only with `X-Requested-With` or `X-Domovoi-Device-Id` on the request (`403` without — a cross-site "simple" request carries neither), throttled to 30 actions a minute per address and its queue reads to 120 (`429`), and not once an admin has banned it (`403`; `503` if the ban can't be checked). A guest's add takes at most 50 tracks and never takes the queue past 500 entries (`400` / `409`); a guest's remove takes one song id (`400`). The web hop cannot see MPD, so it passes a guest through with nothing but what it sent, after the switch, the queue blocks, the ban and its own throttle. `GUEST_QUEUE_EDITING=false` makes a guest the **Device** tier's `401` again at both hops. Worn by the room queue's read, add, remove and move and by the transport row except `stop` (§3.5, §3.5a; [SECURITY_PRIVACY.md](SECURITY_PRIVACY.md#guests-on-a-playing-room)). |
| **Chat callback** | `require_chat_callback`: the per-boot secret the chat agent's generated proxy tools carry in `X-Chat-Callback`. One endpoint (`POST /v1/admin/chat-tool`) wears it, because Letta's sandbox holds no admin session. A core restart mints a new secret, so the tools must be regenerated (`POST /v1/admin/chat/resync`). |
| **Admin (Bearer)** | `require_admin_mutation`: requires `Authorization: Bearer <token>`. The dashboard cookie is *never* enough for a mutation (CSRF stance). Before first-run setup completes, these endpoints allow requests (pre-setup grace) so a fresh install works. |
| **Admin (Bearer read)** | `require_admin_bearer_read`: an admin GET that hands out a secret a person needs before setup is done (a prepared satellite card's setup details and zip). `Authorization: Bearer` only after setup, `403` for the dashboard cookie alone (it reaches every port of the server's host); keeps the pre-setup grace, unlike the **Security read** gate. |
| **Admin read (Bearer or cookie)** | `require_admin_read`: a GET that carries secrets. Either a Bearer token or the `domovoi_admin` cookie (set at login, `HttpOnly`, `SameSite=Strict`; a random secret of its own, never the token — presented as a Bearer it is nothing) renders it. Same pre-setup grace. |
| **Admin, security tier** | `require_admin_security` (mutations) / `require_admin_security_read` (the device-token read and the command recordings): Bearer-only, reads included (the dashboard cookie alone is `403`). **No pre-setup grace — 501 until admin setup completes**, and `--reset-admin` closes them again. Config write, service restart, satellite code push, pairing preseed / reset, approving or rejecting a parked satellite, satellite delete, device-token rotation, opening a drop-in from HTTP, pulling new code (`/v1/admin/version/pull`), putting the program files back to the installed commit after a refused update (`/v1/admin/version/put-back`) and clearing a container-guard tamper incident, which lifts the freeze, and every route of the opt-in command recordings (§3.12a) — reads included, which take `require_admin_security_read`. |
| **Admin, fail-closed** | `domovoi.auth.require_admin`, plugin management (it is code execution). Same posture as the security tier: **501** until admin setup completes, Bearer-only for mutations. |
| **Outbound-fetch** | `check_outbound_fetch`: the server will fetch a caller-chosen URL. Passes with an admin Bearer session, **or** when the URL matches an installed media-provider plugin's `url_matcher` allowlist *and* the caller is within a per-source rate limit (10 requests / 60 s). |

Whatever the tier, a URL the **server** then fetches also has to pass
`domovoi.net_safety.check_outbound_url`: `http`/`https` only, every hostname
resolved, and refused when any address it resolves to is loopback,
link-local, RFC 1918, CGNAT, an IPv6 ULA, multicast or unspecified —
including the shorthand spellings of those (`127.1`, `0x7f000001`, `[::1]`)
and IPv6 forms that wrap an IPv4. Redirects are followed one hop at a time
(five at most) and each target is checked before it is opened, and each
fetcher caps how many bytes it will read. Endpoints that merely *store* a
URL (subscribe to a feed, favorite a station) apply the same rules but skip
the "must resolve right now" part, so an offline household can still save
one; the fetch re-checks. A refused URL is `400` where a caller typed it and
`409` where it came off a stored row. The only way past the address rules is
`OUTBOUND_ALLOW_HOSTS` — server configuration, empty by default, naming
specific `host` / `host:port` endpoints matched on the host **as written in
the URL** and exactly (see SECURITY_PRIVACY.md §"Where the server will go").
It is not an editable setting, so no request can add to it.

Failure codes across tiers: `401` missing/invalid/expired token (Bearer,
device or chat callback), `403` cookie-only mutation attempt (or a
rejected outbound fetch),
`403` a write that arrived without `X-Requested-With` (see 1.2),
`413` a request body whose declared `Content-Length` is over its route's
budget (one that arrives without a declared length is cut off instead, and
the route reports the interrupted read),
`429` login backoff / rate limit (with a `Retry-After` header), `501` a
security-tier or plugin-management endpoint before setup.

The web process proxies several calls to the core. Where the core applies the
gate, the web endpoint forwards `Authorization`, `X-Device-Token` and the real
client address (`X-Forwarded-For`) and returns the core's status + JSON
verbatim. `domovoi/tests/test_route_auth_matrix.py` walks every mutating
route of both apps and fails when one lacks a gate and is not allowlisted
with a reason; it also holds every GET that answers with household speech or
personal content to **Device read**, and pins the reads beside them that
were deliberately left **Open**.

### 1.2 `X-Requested-With` on every write

Every `POST` / `PUT` / `PATCH` / `DELETE` under `/api/` must carry an
`X-Requested-With` header. Any non-empty value does; the dashboard sends
`XMLHttpRequest` and the phone apps send `DomovoiApp`. Without it the
request is refused **403** by
`web.backend.middleware.RequireRequestedWithMiddleware`, in front of the
router — no endpoint runs, no body is read, nothing is written.

The reason is the shape of the request rather than who sent it: a form
post, a multipart upload and a body-less POST are "simple requests", which
a browser sends to another origin without asking this server first. A
header outside that set makes the browser preflight instead, and a
preflight is something the server can refuse. `GET` and `HEAD` are
untouched, and so is the CORS `OPTIONS` preflight itself.

This is a backstop, not a gate: it answers "could a page on another origin
have caused this", not "may this caller do it". The auth tiers above are
what decide the second question.

Any non-browser client — a script, a harness, `curl` — has to send the
header too:

```bash
curl -X POST http://domovoi.local:6369/api/podcasts/poll \
     -H 'X-Requested-With: curl'
```

Plugin routes mounted under `/api/plugins/<slug>/...` are covered by the
same rule; a plugin page that uses the dashboard's `apiPost` / `apiPatch` /
`apiDelete` helpers inherits the header, and one that builds its own
`fetch` must add it.

### 1.3 Request limits, Host and response headers

**Request bodies.** Both processes refuse a body over 1 MiB
(`MAX_REQUEST_BYTES`) with `413` before reading it — a declared
`Content-Length` is rejected outright, an undeclared one is cut off as it
streams. The upload routes (music library zip, Piper voice, satellite
media, documents, files, chat uploads, plugin install) carry their own much
larger ceilings. `POST /v1/intent` additionally bounds `transcript`
(4096 chars) and `room_id` (120), and a config push is bounded by key
count (500) — all `422`. Both processes run uvicorn with
`--limit-concurrency` (`MAX_CONCURRENT_CONNECTIONS`, default 128).

**Host and Origin.** Both processes answer only to a `Host` that names this
box on the LAN — a private/loopback IP, a single-label name, anything under
`.local` / `.lan` / `.home.arpa` / `.internal`, or a name listed in
`TRUSTED_HOSTS`. Anything else gets `400` before routing (the DNS-rebinding
guard). WebSocket upgrades are judged on `Origin` instead, against the same
LAN pattern the dashboard's CORS policy uses; an absent `Origin` passes,
which is how satellites and every non-browser client connect.

**Response headers.** Every response carries `Content-Security-Policy`, `X-Frame-Options: DENY`,
`X-Content-Type-Options: nosniff` and `Referrer-Policy: same-origin`. The
CSP allows inline and `eval`'d script (the dashboard compiles JSX in the
browser) but forbids framing, objects and `<base>`; see
`docs/SECURITY_PRIVACY.md`.

Credentialed cross-origin requests are allowed only from a LAN host on
**this process's own port** — the server switcher, and nothing else.

### 1.4 Error shapes

* Standard errors are FastAPI-shaped: `{"detail": "<message>"}` with an
  appropriate 4xx/5xx status.
* Request-validation failures return `422` with FastAPI's structured
  `{"detail": [{loc, msg, type}, ...]}` list, on both processes. The value
  that was sent (pydantic's `input`) and its `ctx` are left out, so a
  wrongly shaped request never comes back (a too-short password, a secret
  in the wrong shape). Other refusals are hand-written: the ones
  SECURITY_PRIVACY.md lists name neither the value sent nor a server
  folder; others may quote back an id or a name the caller sent.
* Plugin install/lifecycle errors return `422` with a typed envelope:
  `{"detail": {"error": {"code": "<machine_code>", "message": "...", "details": {...}}}}`.
* **The container guard's freeze.** While a tamper incident is open
  (docs/CONTAINER_GUARD.md), the operations it freezes answer `423` with
  the typed envelope
  `{"detail": {"error": {"code": "container_guard_frozen", "message": "Plugin installs are paused: the container guard found signs of tampering (incident #12: ...). An admin must review and clear it on Settings → Health first.", "details": {"operation", "incidents": [{id, summary, opened_at}], "opened_at"}}}}`
  — after the route's own credential check, so a caller without one still
  gets its `401`. The satellite code and plugin payload channels, which take
  no credential, answer `423` with only
  `"Paused by Domovoi's container guard until an admin reviews a problem."`
  and empty `details`. Frozen: `POST /v1/plugins/install`,
  `/v1/plugins/install/{id}/confirm`, `/v1/plugins/{slug}/upgrade`,
  `/v1/plugins/{slug}/enable`, `/v1/admin/satellite/upgrade`, every
  `GET /v1/satellite-code/*` and `/v1/satellite-plugins/*`,
  `/v1/admin/version/pull`, `/v1/admin/version/restart` when it would load
  new code, and the web's `POST /api/satellites/media/prepare` and
  `/cache/refresh`. The web proxies pass the core's `423` through.
* Web endpoints that proxy the core pass its status and body through
  unchanged. Plugin-management proxies return `503` when the core process
  itself is unreachable.
* **Internet turned off.** When the server is answered `never` to the
  internet question (`INTERNET_ACCESS`, see §1.6), a route that would reach
  the internet answers `409` with exactly
  `{"detail": "internet access is turned off for this box (Settings → Privacy → Internet)"}` and the header `X-Domovoi-Refusal: internet-off`,
  before doing anything (no job row, no fetch, no subprocess, no proxy to
  the core). The plugin installer keeps its own body, with the same `409`
  (1.6.0; it was `422` before, for a GitHub link):
  `409 {"detail": {"error": {"code": "internet_off", "message": "internet access is turned off for this box (Settings → Privacy → Internet)", "details": {}}}}`.

### 1.5 Realtime WebSockets

| Socket | Process | Purpose |
|---|---|---|
| `WS /ws/state` | web :6369 | Dashboard state push. **The handshake needs a household credential** — an `X-Device-Token` header, an admin `Bearer`, the dashboard's session cookie, or (for a browser, which can set no header here) the `domovoi.device-token-b64.<base64url(token)>` subprotocol, which the server echoes back **exactly as offered** or the browser drops the socket. The token is base64url-encoded (padding stripped) because RFC 6455 requires each subprotocol element to be an RFC 9110 *token*, which a chosen household token need not be; the legacy `domovoi.device-token.<token>` spelling is still accepted for clients on a cached bundle. Every offered element is scanned for the b64 prefix before any is read as the legacy form. Without one the upgrade is answered **403** and nothing is ever pushed to that socket. The pre-setup grace applies, so a fresh install's dashboard connects. Client optionally sends `{"subscribe": ["music.now_playing", "satellites.presence", ...], "device_token": "..."}` (the `device_token` field is accepted and ignored — the credential is settled in the handshake); no frame (or an empty list) means all channels. Server pushes `{"type": "<channel>.changed", "data": <full new snapshot>}` events, driven by a 1.5 s poll loop accelerated by Postgres LISTEN/NOTIFY. Core channels: `music.now_playing`, `acquisitions`, `satellites.presence`, `satellites.wifi`, `satellites.health` (a per-satellite digest from the admin snapshot — when the latest health sample and the last outage report arrived, and the sample's `seq`, never their content, plus `connected`, `version` (the code version its hello reported) and `upgrade` (its upgrade's state: `running`, `done`, `rolled_back`, `no_news`) — so it fires about once a minute per satellite and whenever a device connects, comes back on new code or its upgrade moves; the page refetches the room's device-read `/health`, and the room cards on Home and Settings → Rooms, web and apps, read `GET /api/rooms` again), `people.last_seen`, `calendar.events`, `lists` (the household's lists, V048: a digest — `{lists, list_ids, lists_at, items, item_ids, done, items_at}`, counts, id sums and the newest change, never a name or an item; fires on every list or item write, by voice or from any screen, and the Lists page reads again), `library.indexer`, `library.cover` (V059: `{tracks: [{id, cover_v, cover_url}]}`, the 50 most recent cover changes, newest first; fires when a track's art changes — a Cover Art Archive write or Domovoi's own copy, an Undo, a rescan that finds the file or its folder image changed; a client redraws the tracks whose `cover_v` differs from the one it holds), `wake_words`, `timers` (every running timer and reminder, the rows `GET /api/timers` lists without its `server_now`; fires when one is set, cancelled by voice or from a dashboard, or goes off), `timer_fires` (the timers and reminders that went off in the last hour, newest first, at most 20 — the Fire objects `GET /api/timers/fires` serves, unmasked and whole like `timers`: the handshake admits exactly the tier that reads the whole fire history over HTTP, rule F1; fires on every write to the fire history (V018): one going off, each room's announcement being claimed, spoken or given up on, an acknowledgement, the fire settling; `[]` without V018), `lyrics` (a digest of the lyrics table — counts, the newest change and the lyrics workers' states, never a title or a lyric; §3.5c), `chat` (`{changed}`: an opaque digest that moves when any chat is written, never a count, time or id; each client reads its own `GET /api/chat/threads` again, 1.5.0), `help_deliveries` (results sent by voice to a person's phones in the last hour, since 1.5.0 only a voice photo search's, `[{id, person_id, thread_id, title, created_at}]` newest first, at most 20, V035; fires when one is sent; a phone notifies only for rows whose `person_id` is its owner, §3.18a; since 1.5.0 `title` is never the chat's: `Photos from Domovoi` for a photo search's, else `""`, the full title being in `GET /api/help/deliveries`; `[]` without V035), `containers` (the container guard's household view — the body `GET /api/containers/incidents` gives a household caller, without the admin-only `expected`/`found`; fires on every incident write: one opening, changing, resolving, being acknowledged or cleared; §3.9a), `room_battery` (the phone rooms' batteries, V040: `{warnings: [{id, room_id, name, threshold, percent, text, created_at}], rooms: [{room_id, percent, charging, on_power}]}` — the open low-battery warnings of the rooms whose "Notify when the battery is low" is on, oldest first, as `GET /api/satellites/battery-warnings` gives them, and each phone room's last report; fires when a level, a warning or a room's switch changes; the app's low-battery notification rides it; empty lists without V040), `files` (`{library_id: count}`: how often each filesystem library — Videos, Pictures, Documents, any Files library, none of them indexed in the DB — changed as far as the web knows: a write through `/api/files` or `/api/documents`, or a change on disk under a listing someone viewed in the last two minutes, which the poll tick checks by folder mtime; the Videos and Files pages, web and app, re-read the list on screen when it moves), `fonts` (`[{slug, fetched_at}]`, the font families an admin added for the house, V041; fires when one is added or removed; `[]` without V041). Enabled plugins add their own via manifest `[[realtime]]` entries. |
| `WS /v1/stream/{room_id}` | core :6370 | The satellite voice stream: bidirectional audio + control frames (hello, wake, audio chunks, transcripts, TTS, music start/stop handshake, drop-in, config/volume/voice status, wake-word recording). The full frame contract is documented in [uml/satellite-protocol.md](uml/satellite-protocol.md); the implementation is `domovoi/streaming.py`. The client's first frame must be `hello`; the server provisions nothing, lists nothing, and sends no `ready` until that `hello` has passed the pairing check (a socket that stays silent for `SATELLITE_HELLO_TIMEOUT_SEC`, default 5 s, or sends any other frame first is closed with nothing created). One session per `room_id` — a second connect with the same id evicts the first for broadcasts (and closes the socket it replaced), but only once its own `hello` is accepted. `Origin`, when present, must be a LAN origin; satellites send none, which passes. `ready.features` lists the message types this core understands beyond protocol 0.1 (`speech_pause`, `end_capture`, `music_failed`, `health` — the satellite's minute-by-minute health sample — and `log_push` — its log lines for the retained per-room log; these two are listed only to a session whose `hello` proved its room with the pairing token, and are ignored from any other); a satellite sends a new type only when it is listed, because an older core answers an unknown type with `error` and the satellite takes that as the end of the turn — see [Adding to the protocol](uml/satellite-protocol.md#adding-to-the-protocol). The core sends `end_capture {utt}` (stop listening, it is answering — [Early commit](uml/satellite-protocol.md#early-commit)) only to a satellite whose `hello` declared `capture_control`. Since 1.4.0 a paired device whose `hello` lists `room_display` in `supports` (a phone in room mode) also gets `room_display` in `ready.features`, then `room_display` frames (the room's music, its timers and alarms, one going off: once after `ready`, then on change, at most one a second) and may send `room_control` (pause, resume, skip, previous, stop a ringing timer or alarm; no reply) — [The room display](uml/satellite-protocol.md#the-room-display-room_display). Since 1.5.0 the frame also carries `media`: null, or the photo and video results asked for by voice in that room (`{id, said, count, more, expires_in_ms, items: [{kind, thumb, caption, date, at_s}]}`, at most 6 items, for 90 s; `thumb` is `/v1/room-media/{token}`; `caption` is what a picture MIGHT show, untrusted text to draw as text). They go with the next frame sent for any other reason, newer results, or `expires_in_ms`; a guest's voice never puts person-filtered results there. A client from before 1.5.0 ignores the key (`docs/uml/satellite-fixtures.json`, `room_display_frames`). |
| `WS /api/support-sessions/{id}/terminal` | web :6369 | 1.5.0. A satellite support session's terminal. The browser offers the subprotocols `domovoi-support`, `ticket.<hex>` (the single-use, 30-second ticket from `POST /api/satellites/{id}/support/open`, never in the URL) and `bearer.<token>` (the admin's own Bearer); `Origin` must be present and a dashboard's. The dashboard relays it to the core's `WS /v1/admin/support-sessions/{id}/terminal` (loopback, ticket in `X-Support-Ticket` and the Bearer as `Authorization`; the ticket is burned there and refused unless the Bearer is the opener's). Frames are JSON text: browser → `{t:"in", d:<base64, at most 4 KB>, k:<true for a key press or paste>}`, `{t:"resize", cols, rows}`; → browser `{t:"opened", max_sec, idle_sec, ends_in_sec}`, `{t:"out", d:<base64>}`, `{t:"warn", text}` (5 and 1 minutes left, 9 minutes idle), `{t:"end", reason, text}`. [SECURITY_PRIVACY.md](SECURITY_PRIVACY.md#support-sessions-an-admins-shell-on-one-satellite). |
| `WS /v1/dropin/{room_id}` | core :6370 | Phone drop-in only: joins the intercom bridge as a call peer *without* registering as a satellite. Query param `phone_id` identifies a caller with no device key (its leg is `phone-anon-<phone_id>`, so it can never collide with a room or with a keyed phone's `phone-<device id>`; a phone whose `X-Domovoi-Device-Key` names its device is `phone-<device id>` whatever the query says): a device id, 3 to 64 of `A-Z a-z 0-9 . _ : -` starting with a letter or digit; one of another shape, or one that names a connected room, is closed 1008 with `bad_phone_id` (1.4.1). The open `GET /v1/admin/snapshot` lists a phone in a call as `phone`. **Device tier, checked on the upgrade:** send the household token as the `X-Device-Token` header, or as `?token=` when the client is a browser and cannot set headers, or an admin `Authorization: Bearer`. Anything else gets `{"type":"error","code":"unauthorized"}` and a `1008` close before any session exists, so the target room is never disturbed and `active_dropins` gains no entry. **No pre-setup grace:** until first-run admin setup completes (and again after `--reset-admin`) every upgrade gets `{"type":"error","code":"setup_required"}` and a `1008` close, whatever it presents — the socket form of the security tier's `501`. With `DROPIN_ACCEPT_MODE=ring` the call does not open on connect: the server sends `{"type":"dropin_ringing","peer_room":"kitchen","peer_label":"Kitchen"}` (since 1.6.0 `peer_label` is the room's Settings name, as is `dropin_start`'s on a phone's leg), rings the room, and only bridges when someone there says yes (`dropin_end` with `reason: "no_answer"` after `DROPIN_RING_TIMEOUT_SEC`, or `reason: "declined"` at once when the room says no; since 1.6.0, a "yes" after either is answered "That call has ended." and opens nothing). The rung room hears the phone's person ("Mom is calling from a phone", "connecting you with Mom"), or "a phone", never its id. `Origin`, when present, must be a LAN origin. See `domovoi/phone_dropin.py`. |
| `WS /v1/kids-listen/{room_id}` | core :6370 | 1.6.0. Kids' room listen-in from a parent's or an admin's phone: the room's sound to the phone with talk-back, 30 minutes at a time (`listen_renew`), the chime by default and the satellite's light on. Household credential AND the phone's `X-Domovoi-Device-Key` (and an admin's Bearer); home network only. `/v1/dropin` to a kids' room is refused with `kids_room`. Frames and refusal codes: [§3.13c](#313c-kids-room-listen-in-160). |

### 1.6 The internet answer and its refusals

`INTERNET_ACCESS` is `always`, `sometimes`, `never`, or unset (`""`, the
behaviour before the setting existed). Both processes read it from their
environment first, then `domovoi/.env` (`domovoi/egress.py`); it is set
with `POST /v1/admin/config` / `PATCH /api/config/editable`
(`{"changes": {"internet_access": "<answer>"}}`) and described in
[INTERNET.md](INTERNET.md). Under `never` these routes answer the `409`
of §1.4:

| Process | Routes |
|---|---|
| core | `POST /v1/admin/library/enrich`; `POST /v1/admin/config/acoustid-test`; `POST /v1/plugins/updates/check`; the radio plugin's `POST /v1/plugins/radio/fcc-import` and `POST /v1/plugins/radio/stations/{id}/resolve-simulcast` |
| web | `GET /api/podcasts/discover`; `POST /api/podcasts/subscriptions` with a `query` (subscribing by feed URL is allowed: it only stores the URL); `POST /api/podcasts/poll`; `POST /api/news/topics/{id}/feeds`; `POST /api/news/feeds/{id}/validate`; `POST /api/news/poll`; `POST /api/models/pull` (unless the model names a registry on the house network); `POST /api/satellites/media/cache/refresh`; the radio plugin's `GET /api/plugins/radio/search`, `POST …/stations/{id}/resolve-simulcast`, `POST …/fcc-import`, `POST …/play` for an internet station, and `GET …/stations/{id}/stream` for one |

Others report it in their own shape: `POST /v1/admin/version/check` →
`{"behind": 0, "ahead": 0, "upstream": false, "upstream_sha": null, "error": "internet access is turned off for this box (Settings → Privacy → Internet)"}`
and `POST /v1/admin/version/pull` → `{"pulled": false, "new_sha": null, "error": "internet access is turned off for this box (Settings → Privacy → Internet)", "prev_sha": null}`,
neither running git; `POST /v1/plugins/install` with a GitHub link or a
git link off the home network → the installer's `409` with code
`internet_off` (a zip still installs when
its Python packages are already present; otherwise the same code, with
"needs the internet to download its Python packages" and
`details.missing`). Voice replies say "I'm set to stay off the internet,
so …".

### 1.7 Paging (the files-like lists)

Every list behind the Music, Videos, Files, Audiobooks and Podcasts pages
pages the same way (`web/backend/api/paging.py`), so no client ever has to
take a whole list at once and every sort, filter and search covers the
whole list on the server:

| Request | Meaning |
|---|---|
| `limit` | Page size. Default **50**, max **200** (`422` above it or below 1). |
| `cursor` | Opaque, from the previous answer's `next_cursor`. A keyset position (the last row's sort key), so a row added or removed between two pages neither repeats a row nor skips one. A cursor cut for a different `sort` is `400` ("start again from page one"); a garbled one is `400`. |
| `offset` | Also accepted (rows to skip). Stable only while the list doesn't change; use `cursor`. |

The answer adds `total` (rows matching the active filters, not the page),
`limit`, `has_more`, `next_cursor` (`null` on the last page) and, for an
offset request, `offset`. Clients start again from page one whenever a
filter, search or sort changes.

**Old clients.** A request that sends none of `limit` / `cursor` /
`offset` is treated as a client built before paging (the Android app
installed before 2026-10-11): `GET /api/videos/list` and
`GET /api/files/browse` answer with every entry as before (Videos at
most 2,000 per library, the bound such a client was built against) plus
`total` and `has_more: false`;
`GET /api/audiobooks`, `GET /api/podcasts/subscriptions` and
`GET /api/podcasts/subscriptions/{id}/episodes` answer with the bare JSON
array they always did. `GET /api/music/library` was always paged (default
50) and still takes `offset`.

**Filesystem lists are cached.** Videos and Files have no index: the
server keeps each library walk / folder listing between requests
(`listing_cache.py`) and checks, on every request, the mtime of each
folder it read (~0.5 ms for 100 folders). A file added, removed or renamed
anywhere it read, a write through this server into the library (upload,
delete, move, import, a document save), a host media watcher's report
(`media_files_changed`, from `POST /v1/host/media-changed`),
`refresh=true`, or six hours' age re-reads it (a listing that read more
than 2,000 folders re-checks them at most every 2 s). The Videos walk is
also kept on disk (`~/.domovoi/cache/listings`) and survives a restart,
checked the same way on its first read; libraries are walked one at a
time. While a page is open, its folders are checked for outside changes
at most every 20 s (`files.changed`). Memory: a budget of 256 MB estimated at ~600 B a
row plus ~200 B a row per sorted view; past it the least recently used
idle listings go, and a listing read in the last two minutes is never
evicted for room — one library bigger than the whole budget stays cached
while it is being scrolled instead of being re-walked per page.

**No count caps.** A library is walked whole.
The one remaining limit is time: a walk still running after 2 minutes
stops, keeps what it found, and the answer says `truncated: true`,
`truncated_reason: "time"`. Measured on synthetic trees (Windows dev box,
other agents' test runs also loading it): 10,000 videos ~0.1 s cold (was
~2 s), a 10,000-entry folder ~0.13 s (was ~6 s); 50,000 videos in 500
folders ~1.0–1.5 s for the cold first page and ~50 ms for each later page
or a search's page (end to end through the app, ~28 MB cached), a
50,000-entry folder ~1.0–1.2 s cold and ~45 ms later (~38 MB). The walk,
the sort and a search's scan run in worker threads, never on the event
loop.

---

## 2. Core API (`:6370`)

### 2.1 Health and introspection

| Method & path | Auth | Request | Response / purpose |
|---|---|---|---|
| `GET /v1/alive` | Open | — | `{alive: true}` (no `pid` since security review round 7, R7-ROUTE-16), answered by the event loop itself, with no database and nothing else: liveness only. A core whose database is down still answers it (and `/v1/health` gives its `503`); a frozen core doesn't. What the dashboard's **Restart the core** asks (`/api/config/core/restart` below). |
| `GET /v1/health` | Open | `challenge` (optional) | `{"status":"ok","bot_name","use_stubs","stt","speech","identity"}`; `503` when the DB is unreachable or no handlers registered. Liveness probe. `stt` is the speech-recognition state — `ok`, `fallback` (the configured Whisper didn't load and `whisper_cpu_fallback_model` is transcribing on cpu/int8), `unavailable` (nothing loaded; the core runs without STT and a spoken turn gets a "can't understand speech" reply), `stub` or `not_loaded`. It never makes health fail; the details are on `GET /v1/admin/hardware`. `bot_name` is always `"Domovoi"`: this answer is open, and satellites only need the field to be there. `speech` (since 1.1.0) is the voice turn watchdog's view ([LINUX_HOST.md](LINUX_HOST.md#the-voice-turn-watchdog)): `{state, workers, stuck_workers}`, `state` `ok` or `stalled` (a speech worker has been on one call for `VOICE_SPEECH_STUCK_AFTER_SEC`; only a restart frees it). Nothing here says when anybody spoke: the timeouts, their times and `slow` are in the signed-in `GET /v1/house-check` `speech`. `identity` is `{algorithm:"ed25519", fingerprint:"SHA256:…", public_key}` — this install's server identity. Pass `?challenge=<nonce>` (≤128 URL-safe chars, `400` beyond or on whitespace) and the block also carries that `challenge` back plus a `signature` over it, which is how a satellite tells this household's core from anything else listening on 6370. Add `&addr=<host:port>` — the address the caller dialed — and the block carries `addr` back with the signature covering it, but only when that address is one of this server's own (an interface address, loopback, or a name or address listed in `TRUSTED_HOSTS`; names are never resolved to decide) **at the port the request arrived at** (since 1.4.0: something else on the server's machine listening on another port and forwarding to the core is refused like any relay; a `TRUSTED_HOSTS` entry with a port matches that port, one without a port any); otherwise the block carries `addr_refused` and no signature, and the core logs the refusal with the `TRUSTED_HOSTS` advice. That binding is what stops a LAN host that relays this request from passing the answer off as its own. A `challenge` without `addr` is still answered the old way for satellites on earlier code (logged once per start). The pre-identity fields are unchanged. `pairing_proof` (since 1.4.0, an integer, currently `3`; `0` from a core without the exchange): the newest approval-exchange version this server runs (`1`: 1.4.0; `2` since 1.5.0: the exchange also binds the pairing token; `3` since 1.5.0: it binds the satellite's support key too, which the core pins on approval; a core still runs the older versions for a device whose `hello` names one, and version 1 for one whose `hello` names none, [uml/satellite-protocol.md](uml/satellite-protocol.md#an-approval-the-device-can-check-140)) — this server can PROVE an approval to a room device with the exchange in `satellite/pairing_proof.py` — a device with no server address and no key asks only servers that say so ([SECURITY_PRIVACY.md](SECURITY_PRIVACY.md#asking-every-house-an-approval-the-device-can-check-140)). **Signed when asked:** a `challenge` that starts with `pairing-proof.` (what 1.4.0 devices send; the request flag rides in the challenge so it cannot be stripped without breaking the signature) gets, for a bound answer, `pairing_proof` in the document and the signature over `domovoi-health-v1\n<challenge>\n<addr>\npairing_proof=<N>` — a host in the middle that strips or changes the field breaks the signature instead of passing the server off as one that cannot prove an approval. Any other challenge is signed exactly as before, so older devices and the root clock helper are unaffected; outside a signed answer the field is informational only. A refused `addr` is also kept as a line for Settings → Rooms (`GET /v1/admin/satellites/join-problems`). An IP address the machine hosting the core vouches for (its root-owned network-name report; `server_identity.VOUCHED_ADDRESS_SOURCES`) is signed for like an interface address, at the core's own port; a source vouches for a forwarded port that differs with an `ip:port` entry. |
| `GET /v1/music/cover/{track_id}` | Open | — | Since 1.4.0. A library song's cover art, for a room's screen (the room display's `now_playing.art`): exactly the dashboard's `GET /api/music/library/{id}/cover` (§3.5), the same bytes, content type, strong `ETag`, `Cache-Control: public, max-age=86400` and `304` on `If-None-Match`. Open for the same reason: an image request carries no credential, and a room phone holds only its room key, which no HTTP route takes. Library tracks only: the integer id is looked up in `library_tracks` and its file containment-checked inside MUSIC_DIR (`400` for a row outside it, naming no path); `404` for an unknown id, an id outside 1..2^31-1, or a track with no cover; `422` for anything that is not an integer. No path from the caller reaches the disk. |
| `GET /v1/admin/room-media/{room_id}` | **Device read** | — | Since 1.5.0. `{media: null \| {id, said, count, more, expires_in_ms, items: [{kind, thumb, caption, date, at_s}]}}`: the photo and video results on the room's screen now (domovoi/room_media.py), `thumb` being the dashboard's thumbnail or poster route. The dashboard's `GET /api/satellites/{room_id}/media` reads it with the caller's credentials. |
| `GET /v1/room-media/{token}` | Open | — | Since 1.5.0. A thumbnail for a room's screen: the room display frame's `media.items[].thumb` (domovoi/room_media.py). The token IS the credential, as a room phone holds only its room key: random (32 URL-safe characters), made when results are shown in a room with a screen, naming one item of those results, kept in the core's memory only (a restart forgets it), good for 10 minutes and only while those results are on the screen: results replaced, cleared or timed out (90 s) take their tokens with them. The bytes are the dashboard's own `GET /api/images/thumb?…&size=m` (a photo, WebP) or `GET /api/videos/poster` (a video, JPEG), with `Cache-Control: no-store`. The token never reaches a log: the access line shows `/v1/room-media/***`. `404` for an unknown, expired or malformed token; no path from the caller reaches the disk. |
| `GET /v1/time` | Open | — | `{tz, epoch, iso, utc_offset_sec}` — this host's IANA zone name (`null` if the host cannot name it) and its clock. Satellites copy both on every connect, and stage 2 of a prepared card calls it before anything else, through the root helper `domovoi-sync-time`; a Pi has no battery clock and Pi OS boots in Europe/London. The helper takes the address from its root-owned pin (`/etc/domovoi/server.url`) rather than from the unprivileged caller, and where a fingerprint is pinned it makes the server sign a nonce and the address it dialed first (`/v1/health?challenge=&addr=`). |
| `GET /v1/stats/latency` | **Device read** | `since` (ISO 8601; no offset = UTC; default the last 7 days), `room` (≤120 chars) | Where recent voice turns spent their time, from `intents_log.timings` (V015). `{since, room, limit, turns, stages, paths, whisper_seen, whisper, speculative, early_commit, stt_window, capture_timing, fastlane?}`. `stages` has one entry per stage — `capture_audio_ms`, `endpoint_silence_ms`, `stt_ms`, `stt_wait_ms`, `identify_ms`, `route_ms`, `tts_first_ms`, `total_ms`, `speech_to_reply_ms` — each `{count, p50, p95, max}` in whole milliseconds (linear-interpolation percentiles; `count: 0` and nulls for a stage nobody recorded), over the most recent `limit` (1000) timed turns at or after `since`. `turns` counts those rows; `paths` is how they routed (`{"fast": 12, "qa": 3}`); `whisper_seen` lists the Whisper settings they ran on, `[{model, device, compute_type, cpu_threads, turns}]`, most turns first — more than one entry means the window spans a settings change; `whisper` is what is transcribing now, `{state, model, device, compute_type, cpu_threads, short_window}` (`cpu_threads` null off the cpu; `short_window` true when captures of up to 9 s decode on the 10 s window — `whisper_short_window_enabled` on and the loaded CTranslate2 able to — false when not, null with no real model loaded); `speculative` is how the transcripts started at a pause fared, `{turns, reused, decodes}` — turns that had one, how many of those used it, speculative decodes started; `early_commit` counts the captures the core ended early, `{turns, A, B, cut_in, watched}` — by tier, how many of them the person was still talking at (`cut_in`), and how many had a satellite that listened on after the capture to find out (`watched`, satellites from 2026-09-30 on); for the others `cut_in` is a lower bound, since it only sees the frames already on their way when the capture ended (30-90 ms). `stt_window` is `{short, full, rechecked}`: turns whose transcript was decoded on the 10 s window, and on faster-whisper's 30 s one (a longer capture, the setting off, a short decode that came back blank or unsure and fell back, or a second hearing), and how many turns were heard a second time (`whisper_short_window_recheck`: a short-window transcript bound for the tool router, decoded again on the 30 s path — counted under `full` when that text was used, under `short` when the second hearing heard nothing usable). `capture_timing` is `{count, p50, p95, max}` per capture-clock key — when a turn's frames, its pause and its speculative decode happened against the pace the audio was spoken at: `sat_wake_ms`, `sat_start_backlog_ms`, `sat_pause_ms`, `sat_pause_backlog_ms`, `sat_end_backlog_ms` (the satellite's own clock; only from satellites that send it), `frame_lag_first_ms`, `frame_lag_max_ms`, `pause_rx_lag_ms`, `end_rx_lag_ms`, `pause_net_ms` (signed), `pause_to_decode_ms`, `decode_wait_ms`, `decode_start_ms`, `stt_decode_wait_ms` ([the capture clock](uml/satellite-protocol.md#the-capture-clock); reading them: [CPU_HOST.md](CPU_HOST.md#when-the-early-transcript-starts-late)). `fastlane`, present only while `fastlane_mode` is on or the window holds fast-lane shadow records, counts them: `{mode, state, model, observed, would_commit, agree, disagree, missed, preempted, speech_after_commit, commit_ms, lead_ms, cpu_ms}` — `observed` turns the lane followed, `would_commit` the ones it would have acted on, of which `agree` / `disagree` matched Whisper's command or not, `missed` turns Whisper heard as a committable command the lane didn't catch, `preempted` such turns the core's early commit ended before the lane's hold ran out (not counted as missed), `speech_after_commit` commits the person talked on past; `commit_ms` (last voiced frame to the lane's decision), `lead_ms` (how long before `utterance_end` it came) and `cpu_ms` (the lane's decode time per turn) are `{count, p50, p95, max}` ([CPU_HOST.md](CPU_HOST.md#the-streaming-fast-lane)). Stage meanings are in [CPU_HOST.md](CPU_HOST.md#measuring-turn-latency). Numbers only — no transcript, person or session — but a paired device's read: a turn count for one room over a short window says somebody just spoke there ([SECURITY_PRIVACY.md](SECURITY_PRIVACY.md#daily-tier-lan-trust)). `401` with no credential; `422` for a malformed `since`; `503` when the database is unreachable or V015 is missing. |
| `GET /v1/connectivity` | Open | — | `{online, last_checked_at, last_online_at, target, policy, reason}` — the internet-connectivity probe the offline-first router consults. `policy` is the internet answer (`""` \| `always` \| `sometimes` \| `never`); `reason` is `connected`, `offline` (the probe's dial failed) or `turned_off` (the answer is `never`: the probe doesn't dial, and `online` is `false`). |
| `GET /v1/handlers` | Open | — | List of `HandlerInfo`: `{name, requires_network, tool_schema, fast_path_count, priority_band, origin, display, example_phrases, chat_exposed}`. `origin` is `"core"` or a plugin slug. `chat_exposed` (1.5.1): whether chat mode offers the handler as a tool (`Handler.chat_exposed`; a plugin's is its manifest's `[[handlers]] chat_exposed`, held to its code at load). `example_phrases` is what a person can say to use the handler: its own `example_phrases` (`Handler.example_phrases`, kept out of the tool description the routing model reads), else the quoted phrases of a trailing `Example: '…'` in a plugin's tool description. Every core handler lists some; `chat_mode` lists its phrase only while chat mode is on. Powers the dashboard's manual page, Home's first-run hint and the spoken "what can you do". |
| `POST /v1/model-slots/hold?priority=typed\|background&label=` | **The web process only: `X-Model-Slots`** (the secret the core writes to `~/.domovoi/model-slots-secret.txt`, 0600, at boot; compared in constant time). The household device token and an admin Bearer are refused (401). | — | The model queue (`domovoi/model_slots.py`): holds one of the core's slots at the house's Ollama for as long as the response stays open. At most 16 holds and waits open at once (429 past that). A voice turn never waits behind these holds. The body is `granted` on its own line once the slot is the caller's, then a blank line every 10 s; closing the response gives it back (also after 900 s). Voice can't be asked for (422): a voice turn's calls are the core's own. The web process asks before each chat reply, title and document part (`web/backend/model_slot_client.py`) and goes ahead without a slot when the core can't be asked or hasn't granted one in 120 s. With the queue off (stubs) it answers `granted` at once and holds nothing. |
| `GET /v1/admin/model-slots` | **Device read** | — | "Answers at once": `{mode, slots, decided, reason, line, managed, server_slots, pending, applying, error, checked_at, applied_at, measured: {mem_total_mib, mem_available_mib, cpu_cores, slot_mib, on_gpu}, queue: {slots, running, waiting, paused, granted, queued}, fit}`. `line` is the sentence the Models page shows ("Running 2 requests at once", "1 at a time: not enough memory"). `fit` is null unless the two voice models don't fit on the graphics card together and something can be done: `{action: "switching"}`, `{action: "one_at_a_time"}` or `{action: "small_model", model, installed, download_gb}`. |
| `GET /v1/voice/activity` | **Device (`X-Device-Token` or Bearer)** | — | Whether a voice turn is being answered now (`domovoi/voice_activity.py`): `{busy}` and nothing else. A turn counts from speech to text to the end of its answer, for a satellite's utterance, the app's chat mic and `POST /v1/intent`; one open longer than 300 s no longer counts. The web process's document jobs ask before every model call and wait while `busy`, so a voice turn waits at most for the one call running (about a minute per part on a CPU-only box). |
| `POST /v1/intent` | **Device (`X-Device-Token` or Bearer)** | `{transcript, room_id?, session_id?, synthesize?}` | Routes a text utterance through the full intent pipeline. The room and session are the body's word, not a proven room, so a turn here never answers a question a room parked about who is speaking or its microphone ("forget me"'s yes, "Is that you?", an introduction, a drop-in invitation): it stays parked for the room (round 7, R7-VOICE-2). Returns the `Response` JSON (`{text, session_id, matched_handler, matched_path, online, data, music_action, music_stream_url, ...}`); with `synthesize: true` returns `audio/wav` bytes instead, with the text and metadata in `X-Response-Text`, `X-Session-Id`, `X-Matched-Handler`, `X-Matched-Path`, `X-Online` headers. A turn that fails (a handler or plugin raising, the database going away) still answers `200` with the same shape: `text` "Sorry, that didn't work.", `matched_path: "error"`, the exception in the server log only. |
| `POST /v1/phone/lookup` | **Device (`X-Device-Token` or Bearer), no pre-setup grace** | `{"query": "...", "internet": true, "limit": 3}` or `{"url": "https://..."}` (one of the two; `query` at most 300 characters, `limit` 1-3) | A lookup for a chat (the phone app at home through `POST /api/chat/lookup`, and the dashboard's chat): the sources in the core's order, this server's own first (its manual, an offline library: class `local`), then Wikipedia and Wikidata through the search helper (`api`), then the open web or the household's own search (`web`), asking no further once it has `limit` results. `internet: false` asks only the `local` sources (no permission needed, works under `never`). `url` reads that page: HTTPS only, no cookies, no JavaScript, 2 MB at most, its main text. Answers `{kind, query, results: [{title, url, site, snippet, extract, source, source_name, source_class, licence, section}], internet_used, notice, destination}`; `notice` is a plain sentence when the household's own search failed and Wikipedia answered instead. `409` internet-off (§1.6) under `never` for anything that would leave the house (nothing sent); `422` `{detail, code}` for a page that isn't HTTPS, isn't public, is over 2 MB or isn't HTML or text (codes `not_https`, `bad_address`, `not_public`, `too_large`, `not_a_page`, `empty`, `unreachable`, `http_error`), or for neither or both of `query` / `url`; `429` (`too_many`) past 30 lookups a minute for everyone together, or 10 for one credential (the household token, normalised, is one credential: phones and browsers sharing it share its 10; a local-only search isn't counted); `422` `too_slow` when a page's text took longer than 5 s to read (its reader process is killed); `501` before first-run admin setup. The AI switch doesn't apply. See `domovoi/lookup_web.py`. |
| `GET /v1/lookup/sources` | **Device read** | — | The lookup sources in the order they are asked: `{sources: [{slug, registered_as, name, lookup_class, needs_permission, core}], order, always_allow, own_search, destination, internet}`. Names no key and no address. |
| `POST /v1/phone/voice` | **Device (`X-Device-Token` or Bearer), no pre-setup grace** | multipart: `audio` (16 kHz mono PCM16, raw or a WAV of that format, at most 30 s), `phone_id` (the app's device id), `thread_id`, `player` (optional JSON: the phone player's `{title, artist, kind, playing}`), `speak` (optional, default `true`; `false` when the phone speaks the reply itself in its own voice pick: no text-to-speech here and `audio` is `null`) | One push-to-talk turn from the app's chat mic, answered like a satellite turn: speech-to-text, voice identification, the router satellites use, text-to-speech. A leading wake phrase ("Hey Domovoi, …", however speech-to-text spells the name) is taken off before routing, as a satellite's transcript never holds one; `transcript` and the thread keep what was said. Never registers a satellite session (no room's Pi is evicted); logged under `phone-<phone_id>`. Writes both turns into chat thread `thread_id` (`source: "voice"`, the speaker on the user row) and fires `chat_changed`. Answers `{heard, reason, transcript, reply, audio: {mime: "audio/wav", b64} \| null, speaker: {person_id, name, confidence, confident} \| null, expect_followup, actions, matched_handler, matched_path, session_id, room_id, messages: [user row, assistant row], error}`. `heard: false` (`reason` `too_short` under 0.3 s, `blank` when nothing was said) writes nothing. `actions` is what the phone itself should do — `play` (with `items`), `pause`, `resume`, `stop`, `next`, `previous`, `volume` — because a phone is its own device: media plays on it, timers and reminders set from it are house-wide, a satellite's settings (Wi-Fi, its voice) are refused aloud, and it is never handed a room's music player. The routing session is kept per phone and thread, so a question Domovoi asks is answered by the next press (`expect_followup: true`; "yes" resumes it). Voice identification matches each person's phone samples when they have any, else their satellite samples, and never learns from a phone turn; "my name is X" for an X who exists asks "Add this phone's voice to X?", and a "yes" as the very next press (within 60 s; any other turn drops the question) adds the clip to X's phone samples (at most `VOICE_PROFILE_PHONE_SAMPLE_CAP`, default 3, oldest dropped) instead of enrolling a second X; with two people of that name it refuses rather than guess; a new name enrols into the phone set (V026). An enrolment question is answered only where it was asked: a "yes" from anywhere but the same phone's chat mic (say, `/v1/intent` with the phone's `session_id`) is refused. A failed turn is still written, with `error: {detail, code: "turn_failed"}`. `404` (`thread_not_found`) for an unknown thread or one the caller can't see (private chats: the caller's `X-Domovoi-Device-Key`, forwarded by the web on this hop, decides, as in §3.18; `phone_id` is never trusted for it), `403` `admin_read_only` for an admin in another device's private chat, `403` `not_this_phone` (one wording, whatever the id) when a caller with a key names another device as `phone_id`; a keyless caller is routed in its chat's own session (`phone-chat-<thread_id>`) whatever `phone_id` it names, so it never answers a question parked for a named phone (round 7); the user row records the device the key resolved to. `409` the phone's previous turn is still running, `400` an unreadable WAV, `413` over 30 s, `415` a WAV of another format, `422` a malformed `phone_id` or a `thread_id` outside 1..2^63-1, `500` (`save_failed`) when the answered turn could not be written, `503` speech recognition not running, `501` before first-run admin setup (as the drop-in socket). The app reaches it through `POST /api/chat/threads/{id}/voice`. See `domovoi/phone_voice.py`. |
| `POST /v1/phone/text` | **Device (`X-Device-Token` or Bearer), no pre-setup grace** | JSON: `text` (at most 2000 characters), `phone_id`, `thread_id`, `user_message_id?` (the typed row already in the thread), `player?` (`{title, artist, kind, playing}`), `plays_here?` (default `false`); a `fast_paths_only` field is ignored (every typed turn is fast paths only; round 7) | One TYPED turn, answered as the chat mic answers a spoken one (`POST /v1/phone/voice`, the same turn function in `domovoi/phone_voice.py`) without speech-to-text or text-to-speech: the router satellites use, the phone's routing session per phone and thread (so "yes" or "announce that" continues what the last turn asked, by voice or typed), the same private-chats checks, `phone_id` rules and refusals. Credited to the person the caller's device KEY belongs to (`devices.owner_person_id`); a keyless caller, a device nobody owns and a shared screen are nobody, as an unrecognised voice is on the mic. Logged under `phone-<phone_id>` with `trigger` `typed` (never a voice sample). With `user_message_id` only the reply is written, and only while that row has no reply (the row is locked and the insert is conditional; else `404 message_not_found` / `409 already_answered`); without it both rows are written, `source: "typed"`. The reply row has `stats.model_role: "action"` (never retryable), `matched_handler`, `matched_path`, and `expect_followup: true` when Domovoi asked something back. A satellite's own setting answers "I can't do that from chat yet. It's a setting on the room's speaker, so say it in that room."; with `plays_here: false`, a play meant for the phone's player is not played or recorded (no listening history, no "last played") and the reply says so (`stats.fixed_reply: "no_player"`, `stats.actions_dropped`), and anything else about the phone's player (transport, volume, a play that found nothing) is left to the caller. Every typed turn runs only the router's fast tiers, whatever the caller sends (`domovoi/typed_chat.py`; the router enforces it for any `trigger` `typed` turn): a question parked for this phone and thread, or a core or plugin fast path; never a model, never the chat's own handlers (help, house facts, memory, voice enrolment and "forget me", "say that again", "never mind", chat mode, double-check; memory's "remember to <task>" excepted: it is stored, "I'll remember: <task>.", and with a time it is a reminder, as by voice), and never a music, intercom or lists fast path for a message ending in "?" unless it is a polite request, read as voice reads it ("Can you announce that dinner is ready?", "please" anywhere). A turn none takes is not answered (`handled: false`, `matched_path: "deferred"`, nothing written or logged, no model call): the caller's own chat model answers it. A keyless caller's `phone_id` must be `chat-<thread_id>` for the same thread, its chat's own session (`403 not_this_phone` otherwise, one wording whatever the id: never another phone's, keyed or not). Announcements to other rooms are paced, shared with the chat mic and `POST /v1/admin/announce`: at most 3 a minute from one device (a keyless caller: its address), checked with the house's before either is counted, and 10 a minute house-wide; one over the pace is not sent and the reply says so (`stats.fixed_reply: "announce_pace"`). Answers `/v1/phone/voice`'s JSON without `audio`, plus `handled`. The web's typed send uses it (`POST /api/chat/threads/{id}/messages`, §3.18); for a phone's away turn the web also sends `X-Domovoi-Away-Bridge` (the core's bridge secret of this start) and `X-Domovoi-Away-Device` (the phone its away key proved), honoured from loopback only (`401` otherwise). `409` (`busy`) while the phone's previous turn runs, `413` over 2000 characters, `422` a malformed body. |

### 2.2 File-sync channels (pulled by satellites)

While the container guard's freeze is on (§1.4, docs/CONTAINER_GUARD.md),
every `/v1/satellite-code/*` and `/v1/satellite-plugins/*` route answers
`423` with no detail, so a satellite upgrade gets nothing to install; the
sounds and wake-model channels keep working.

Three parallel manifest+file channels. A satellite hash-compares the manifest
against its local cache and downloads only changed files, verifying each
body's sha256 against the manifest.

| Method & path | Auth | Request | Response / purpose |
|---|---|---|---|
| `GET /v1/sounds/manifest` | Open | `?voice=<name>` (optional; defaults to the registry default voice) | `{relative_path: sha256}` for every rendered MP3 in that voice's subtree (greetings, `network_issues.mp3`, `sample.mp3`). |
| `GET /v1/sounds/manifest.sig` | Open | `?voice=` optional | The same clip list inside the signed envelope described under `/v1/satellite-code/manifest.sig`, with `channel: "satellite-sounds"`. A pinned satellite asks for this and refuses a list its own server did not sign — these are the clips the room says — and checks every body against the list before writing it. |
| `GET /v1/sounds/{path}` | Open | `?voice=` optional | Serves one rendered clip (`audio/mpeg`). Locked to `.mp3` files strictly inside the voice subtree (no traversal). |
| `GET /v1/satellite-code/manifest` | Open | — | `{relative_path: sha256}` for allowlisted files under `satellite/` (`.py .toml .txt .md .service .sh .ps1 .json .example`; never `__pycache__`, `.pyc`, `.bak`, `.env*`). Basis for in-field satellite upgrades. |
| `GET /v1/satellite-code/manifest.sig` | Open | — | The same list inside a signed envelope: `{algorithm, fingerprint, public_key, channel:"satellite-code", manifest, issued_at, serial, signature, signature_v2}`. `signature` is over the channel and the list (what satellites on earlier code verify); `signature_v2` is over the channel, the list, `issued_at` (epoch seconds) and `serial` — a per-channel number that only ever grows when the list changes. A satellite prepared with this server's fingerprint asks for this instead, installs nothing if `signature_v2` does not verify, and refuses an envelope whose `serial` is behind the last one it accepted, so a recording of a genuine older list cannot roll it back. The manifest travels INSIDE the envelope so the list that was signed and the list that is used are the same object. The unsigned `manifest` above keeps serving devices prepared before server identities. |
| `GET /v1/satellite-code/bundle.tar.gz` | Open; `423` while the container guard's freeze is on | — | The same files as `/v1/satellite-code/manifest`, under `satellite/`, as one deterministic tar.gz (sorted, times and owners zeroed, no gzip time): what a spare computer's install command downloads (Settings → Rooms → add a spare device, 2026-10-13). The command runs it only when its SHA-256 matches the one the dashboard quoted. `X-Content-SHA256` carries the digest. Declared before the catch-all. |
| `GET /v1/satellite-code/bundle.sha256` | Open; `423` while frozen | — | `{sha256, size, files, path}` of that bundle: what the dashboard writes into the install command. |
| `GET /v1/satellite-code/{path}` | Open | — | Serves one allowlisted satellite source file (`application/octet-stream`). Traversal-guarded. |
| `GET /v1/satellite-windows/files/{name}` | Open; `423` while frozen | — | One file of the Windows satellite's runtime (2026-10-13): the embeddable Python or a wheel, served only when `satellite/windows-runtime.json` lists `name` and the cached bytes still match its SHA-256 and size; `404` otherwise (the installer then fetches the same pinned file upstream). |
| `GET /v1/admin/satellite-windows` | **Admin read** | — | `{ready, python, files, missing, bytes_total, bytes_cached, fetch}`: whether this server holds every file of the Windows runtime, and the last fetch. |
| `POST /v1/admin/satellite-windows/fetch` | **Admin** | — | Starts fetching the missing files from python.org / PyPI through the outbound gate, each held to its pin; answers at once with `started` and the status. Refused (the status says why) under `INTERNET_ACCESS=never`. |
| `POST /v1/admin/satellite-setup/codes` | **Admin** | `{payload}` | A setup code for a room's enrolment payload (2026-10-21, the Windows satellite Setup): `{code, code_display, expires_at, server, file_name, download_path, short_path}`. Live 24 hours in the core's memory; the same payload while it lives gets the same code, renewed. `422` for a payload the devices would refuse. Not a credential (docs/SECURITY_PRIVACY.md). |
| `GET /v1/satellite-setup/codes/{code}?challenge=` | Open; `423` while frozen | — | What the Setup gets for a live code (case, dashes, O/I/L ignored; the code is 60 bits of the payload's SHA-256): `{format: 1, code, payload, core, room, room_id, fingerprint, bundle_sha256, bundle_size, bundle_path, expires_at}`, the payload and the bundle digest the PowerShell command carries. With `challenge` (32 lower-case hex digits) also `{challenge, algorithm: "ed25519", public_key, signature}`: the identity key's signature over `domovoi-satellite-setup-v1\n<challenge>\n<code>\n<payload>\n<bundle_sha256>`, which the Setup verifies. `404` for an unknown or expired code, `422` for a malformed challenge. |
| `GET /v1/satellite-setup/download/{code}` | Open; `423` while frozen | — | `DomovoiSatelliteSetup.exe`, named `DomovoiSatelliteSetup_<code>_<host>_<port>.exe` (the code only for an https or IPv6 server) so the Setup reads them back. `404` with a plain sentence for an expired code or when this server doesn't hold the Setup. `GET /win/{code}` is the same, at an address short enough to type. |
| `GET /v1/admin/satellite-setup` | **Admin read** | — | `{ready, file, size, sha256, release, bundled, fetched_at, windows_install, fetchable, internet_off, fetch}`: whether this server holds the Setup and where it came from (`bundled`: the Windows server's own Setup brought it); `fetchable` the release a fetch would take it from (a Linux server, a release on GitHub that has it, looked up at most every six hours, never under `INTERNET_ACCESS=never`), else `null`. |
| `POST /v1/admin/satellite-setup/fetch` | **Admin** | — | Starts fetching the Setup from this server's own GitHub release, `v` + its `pyproject.toml` version (else the latest) through the outbound gate, kept only if that release's `SHA256SUMS` lists its SHA-256; answers at once with `started` and the status. Refused under `INTERNET_ACCESS=never` and on a Windows install (whose own Setup brings it); a failure is said in plain words, the details go to the log. |
| `GET /join` | Open | — | The page a phone's camera opens from the spare-device QR code, and the "get the Domovoi app" page for household phones (2026-10-15, `domovoi/join_page/`): static HTML whose script (`/join/join.js`, `/join/join.css`; nothing inline, its own `Content-Security-Policy`, `Referrer-Policy: no-referrer`) reads the room code from the URL **fragment** (never sent to the server), offers the APK from this server, then opens the app as the room (an Android `intent:` link to `domovoi-room:`, package `com.domovoi.app`, falling back to `/join?app=missing`). The app's update notice opens it as `/join?abi=arm64-v8a|armeabi-v7a&update=1` (2026-10-16): that APK first when the server holds it, worded as an update. Not in the OpenAPI spec. |
| `GET /v1/admin/usb-stick` | **Admin read** | — | Old computers' room sticks (2026-10-16, `domovoi/usb_stick/`): `{debian: {version, name, size, cached, shim_signatures}, refusal: {reason, message} \| null, internet_off, disk_free, need_bytes, job, builds}`. `refusal` is why **Prepare the stick** can't start now (`busy`, `no_xorriso`, `internet_off` while Debian's image isn't cached, `disk`); `job` is `{running, stage (download\|check\|build), room, room_id, started_at, finished_at, ok, message, reason, bytes_done, bytes_todo, build}` (the last failure stays until the next try); `builds` the finished sticks, newest first, each `{id, room, room_id, made, size, sha256, debian, wifi, spoken_code, image_url, os_list_url, manifest_url}`. |
| `POST /v1/admin/usb-stick/build` | **Admin**; `423` while frozen | `{payload}` | Starts preparing a stick for the room code `payload` (the spare-device enrolment payload): Debian's netinst from its pinned URLs the first time (cdimage.debian.org, through the outbound gate, kept only at the pinned size and SHA-256), then the room's image (`xorriso`). The code must carry this server's own fingerprint (`422 {reason: not_this_server}`); `422` for one the room couldn't use; `409 {reason, message}` for a refusal above. Answers at once with `started` and the status. |
| `DELETE /v1/admin/usb-stick/builds/{build_id}` | **Admin** | — | Removes a finished stick's image (about 800 MB); the status. `404` for an unknown id. |
| `GET /v1/usb-stick/{build_id}/domovoi-room-stick.img` | Open; `423` while frozen | — | One stick's image (an attachment), by its random 32-character id; `404` for an unknown id or an image whose size changed. Open because Raspberry Pi Imager and a browser download can't send a credential, and nothing on a stick is secret (SECURITY_PRIVACY.md, "Old computers: the room stick"). |
| `GET /v1/usb-stick/{build_id}/os-list.json` | Open; `423` while frozen | — | Raspberry Pi Imager's custom list for that stick: one device (`A computer`), one image (`Domovoi room stick`) with its `url`, `extract_size`, `extract_sha256` (Imager checks it while writing); no `init_format`. |
| `GET /v1/usb-stick/{build_id}/domovoi-room-stick.rpi-imager-manifest` | Open; `423` while frozen | — | The same list as a file Imager opens on a double-click (`application/vnd.raspberrypi.imager-manifest+json`, an attachment). |
| `GET /v1/admin/offline-kit` | **Admin read** | `?targets=&includes=&household=&stick_gb=` (comma-separated; defaults: `pc-x86_64`, `ai,vision,rooms`, none) | The offline kit card (1.5.0, `domovoi/kit_builder/`): `{plan, refusal, warning, latest_release, job, builds, keep_days}`. `plan` is `{release, selection, targets, includes, household, refused_models, total_bytes, exact, download_bytes, download_labels, stick: {needed_gb, chosen_gb, fits, over_by, message}, stick_sizes, disk_free, need_disk, refusal}`; `refusal` (`not_release`, `busy`, `no_target`, `release`, `no_tools`, `docker`, `internet_off`, `disk`) says why **Make the kit** can't start; `warning` (`behind`) is the server behind the latest release. Off a release (`not_release`) the card still gets `plan`, for the release this checkout comes from (the nearest release tag behind it, named in `plan_release`), so the contents and size can be read; making one stays refused (`plan` is null only when there is no release behind it). `job`: `{running, stage (download\|write\|check), line, bytes_done, bytes_todo, ok, message, reason, build, cancelling}`; `builds`: the finished kit, `{id, made, expires, domovoi_version, tag, size, sha256, targets, includes, installers, household, image_url, os_list_url, manifest_url}`. Reads only. |
| `POST /v1/admin/offline-kit/build` | **Admin**; `423` while frozen | `{targets, includes, household, stick_gb, force, core}` | Starts making the kit in the background (the old kit image is deleted first). `409 {reason, message}` for a refusal above, or `behind` without `force`. `core` is the server's address as Imager reaches it (the dashboard sends it). |
| `POST /v1/admin/offline-kit/cancel` | **Admin** | — | Stops the kit being made; nothing it made is kept. `{cancelling, job}`. |
| `DELETE /v1/admin/offline-kit/builds/{build_id}` | **Admin** | — | Removes a finished kit image; the card. `404` for an unknown id. |
| `GET /v1/offline-kit/{build_id}/{name}` | Open, but **Admin Bearer** for a kit with household items; `423` while frozen | — | One kit's `domovoi-offline-kit-<version>.img`, its Raspberry Pi Imager list `os-list.json`, or `domovoi-offline-kit.rpi-imager-manifest`. A plain kit is public by its random 32-character id, like the room stick: it holds a public release and public models. A kit carrying household items (the house's own models, trained wake words; `needs_admin` on the card) answers only the admin's Bearer, or for the image `?ticket=` from the ticket route below (single use, 5 minutes, this kit only), `401` otherwise (SECURITY_PRIVACY.md, "The offline kit"). |
| `POST /v1/admin/offline-kit/builds/{build_id}/ticket` | **Admin** | — | `{ticket, expires, image_name}`: a single-use download ticket for that kit's image, good for 5 minutes; only its SHA-256 is kept. `404` for an unknown kit. |
| `GET /v1/admin/offline-kit/update` | **Admin read** | — | Updating from a newer offline kit (1.5.0 P5, `domovoi/kit_update.py`): `{session, running_version}`. `session` is null, or `{id, version, tag, commit, target, state (uploading\|applying\|failed\|refused\|done), error, files: [{path, size, received}], bytes_total, bytes_received, files_left, chunk_max, sends (bytes by kind: release, source, python, images, packages, phone, rooms), apps, created_at, applied_at, finished_at}`. Reading it finishes up after the update unit ran: on success the kit's APKs go through `accept_upload` and the upload is removed (`state` `done`, `apps: {kept, refused}`). |
| `POST /v1/admin/offline-kit/update` | **Security** | the kit's `kit.json`, as on the stick (raw body, at most 64 MiB) | Starts, or picks up, an update from that kit: answers the view above with the files the server lacks. `409/422 {reason, message}`: `kit_damaged`, `kit_newer_format`, `not_newer` (older or the same release), `wrong_arch`, `kit_incomplete`, `cannot_update` (not on stable, no update unit), `disk` (`needed`, `free`), `busy`. No internet is used. |
| `PUT /v1/admin/offline-kit/update/{sid}/file` | **Security** | `?path=&offset=`; raw body, at most 16 MiB | One piece of one kit file (its stick path, a part for a split file). `{path, received, complete}`. `409 offset` with `received` when the server holds another amount (send from there); `422 pin` when the finished file isn't kit.json's size and SHA-256 (thrown away); `422 signature` when the release manifest, once here, doesn't verify with the release key (the upload is removed); `404` for a file the update doesn't need or an old session; `507` when the disk is full. |
| `POST /v1/admin/offline-kit/update/{sid}/apply` | **Security**; `423` while frozen | — | Every file here: joins split files, checks the release signature, fetches the kit's tag from `source/domovoi.bundle` (must be the signed commit, a descendant of HEAD, signed by an allowed signer while enforced), moves `origin/<channel>` (forward only) and fast-forwards the checkout, writes `request` (`commit=<sha>`) for the update unit, then starts it like **Restart**. The view plus `restart`. `409 not_complete`, `bundle`, `not_newer`, `checkout`, `busy`; `422 signature`. |
| `DELETE /v1/admin/offline-kit/update` | **Security** | — | Cancels the update from a kit and removes what was uploaded; `409 busy` while the update unit applies it. |
| `GET /v1/android-app` | Open | — | The app release this server hands out: `{release: {version_name, version_code, cert_sha256} \| null, apks: [{abi, file, size, ready, path, version_code?}], ready}`; `release` is null before the first release (`android/release.json`), `ready` per APK when this server holds a copy that passes every check. Since per-ABI versionCodes (2026-11-14) each APK's own `version_code` (base\*10 + its ABI's digit) is there too, and the release's is base\*10; a release from before has none per APK. What the join page reads, and the app's update notice. |
| `GET /v1/android-app/files/{name}` | Open; `423` while the container guard's freeze is on | — | One release APK (`application/vnd.android.package-archive`, as an attachment), served only when `android/release.json` names `name` and the cached copy passes `domovoi/android_app.py` `check_apk`: its size and SHA-256, its own v2 (and v3) signature verified, by the release key whose certificate SHA-256 the manifest pins, with libraries for that ABI only. `404` otherwise. |
| `GET /v1/admin/android-app` | **Admin read** | — | The public view plus `{missing, bytes_total, bytes_cached, upload_max, internet_off, fetch, auto}`; `fetch` is `{running, started_at, finished_at, ok, message, bytes_done, bytes_todo}` (the cards' progress, and the last failure until the next try); `auto` is the core's refresh after an update, `{state, reason, tries, next_at}`, where `state` is `idle`, `waiting`, `running`, `done`, `skipped` or `failed`. |
| `POST /v1/admin/android-app/fetch` | **Admin**; `423` while frozen | — | Starts fetching the missing APKs from the release's GitHub URLs (only `https://github.com/coders-farm-official/domovoi/releases/download/<tag>/<file>`, through the outbound gate), each kept only if it passes `check_apk`; answers at once with `started` and the status. `409` before the first release; refused (the status says why) under `INTERNET_ACCESS=never`. |
| `POST /v1/admin/android-app/upload` | **Admin**; `423` while frozen | multipart `file` | An admin hands the server one of the release's APKs (a house with internet access off): kept only if its size and SHA-256 are one the manifest names and it passes `check_apk`; answers `{accepted, abi, …status}`. `422 {reason, message}` otherwise (`unknown`, `signature`, `cert`, `abi`); `413` when bigger than any of the release's files; `409` before the first release; `415` unless multipart. The body is read only after the admin gate (a refused caller's upload is never read). |
| `GET /v1/satellite-linux/files/{name}` | Open; `423` while frozen | — | The Linux satellite's own Python (2026-10-15): python-build-standalone's CPython for one machine, served only when `satellite/locks/linux-python.txt` lists `name` and the cached bytes still match its SHA-256 and size; `404` otherwise (the installer then fetches the same pinned file from GitHub). Used by `install-pc.sh` on a computer whose own `python3` won't do. |
| `GET /v1/satellite-linux/wheels/{lock}/` | Open; `423` while frozen | — | A Linux room's Python packages from this server (offline kit, 1.5.0): pip's `--find-links` page (plain links) for `satellite/locks/{lock}.txt` (`pc-cp313-x86_64` and the like), offered only when this server holds a wheel the lock allows for every package (a server installed from a kit with Rooms ticked); `404` otherwise, and `install-pc.sh` then uses PyPI. |
| `GET /v1/satellite-linux/wheels/{lock}/{name}` | Open; `423` while frozen | — | One wheel of that page: only a file whose SHA-256 the lock lists for its package; `404` otherwise. pip checks the hash again (`--require-hashes`). |
| `GET /v1/admin/satellite-linux` | **Admin read** | — | `{ready, pythons: [{machine, version, size}], files, missing, bytes_total, bytes_cached, fetch, wheels: {lock: served}, kit_note}`: whether this server holds the Linux satellite's Python for every machine the lock names, and the last fetch. `503` when the lock is unreadable. |
| `POST /v1/admin/satellite-linux/fetch` | **Admin** | — | Starts fetching the missing files from python-build-standalone's GitHub releases through the outbound gate, each held to its pin; answers at once with `started` and the status. Refused (the status says why) under `INTERNET_ACCESS=never`. |
| `GET /v1/wake-models/manifest` | Open | — | `{relative_path: sha256}` for trained wake-word models (`.onnx` / `.onnx.json`) under the server's wake-models dir. |
| `GET /v1/wake-models/manifest.sig` | Open | — | The same model list inside the signed envelope, with `channel: "satellite-wake-models"`. A pinned satellite takes only a list its own server signed: the model is what the room listens for, and its body is parsed in the client. |
| `GET /v1/wake-models/{path}` | Open | — | Serves one wake-model file. Extension-allowlisted and traversal-guarded. |
| `GET /v1/wake-base/manifest.sig` | Open | — | For a phone in room mode: `{name: sha256}` of the openWakeWord base models (melspectrogram, embedding, the stock wake words, Silero VAD) inside the signed envelope, `channel: "satellite-wake-base"`. Lists only pinned `.onnx` files (`OWW_MODEL_FILES`) the satellite media cache holds with their pinned size and digest; empty until the install has fetched them (its `piper` step, whatever the internet answer) or Settings → Rooms → prepare satellite media → Refresh caches has run. Signed only (domovoi/wake_base_models.py). |
| `GET /v1/wake-base/{name}` | Open | — | One model the list names; `404` for anything else. |

### 2.3 Capabilities, plugins, and observability

| Method & path | Auth | Request | Response / purpose |
|---|---|---|---|
| `GET /v1/capabilities` | Open | — | `{"capabilities": {<slug>: [provider, ...]}}` — the live capability registry (what the dashboard "+ add" affordances and the Android app gate on). |
| `GET /v1/plugins` | Open | — | `{"plugins": [{slug, name, version, publisher, enabled, bundled, install_source, status, last_error, installed_at, updated_at, pending_restart}]}` — the plugin registry rows. `pending_restart` is `{slug, from_version, to_version, since, where}` for an upgrade staged for the next restart (see confirm below), else `null`. `worker_notes` is what the plugin's running workers say about themselves, `[{worker, note}]` (a note at most 300 characters; the radio fingerprinter's pause after failures in a row, say), `[]` when they say nothing. Since security review round 7 (R7-ROUTE-5) `last_error` (the core's exception text) and `worker_notes` go to an admin (Bearer or the dashboard cookie) or anyone before setup only; anyone else reads `"the plugin failed to load"` for a plugin that failed, and no notes. |
| `GET /v1/plugins/updates` | Open | — | Plugin update checks (1.5.0): `{plugins: {slug: {slug, repo, origin, installed, state, checked_at, ...}}, last_run_at, rate_limited_until, internet_off}`, one entry per plugin whose source is known: `origin` `github` (installed from GitHub: its `source_ref`), `homepage` (a zip install whose manifest `homepage` is `https://github.com/<owner>/<repo>`), or `git` (1.6.0: installed from another git host; adds `host_label_kind`, and on `update_available` `commit` and `source_url` for `POST /v1/plugins/{slug}/upgrade`; `tag_moved`, a plain sentence, when the installed tag now names another commit; state `tag_moved` when that is all). Every answer comes from an admin's click (no check runs by itself since 1.6.0); `checked_at` is when. `state`: `update_available` (adds `latest`, `tag`, `notes` as plain text with `notes_format: "text"`, `published_at`, `release_url`, and `github_url`, the `https://github.com/<owner>/<repo>@<tag>` to hand to `POST /v1/plugins/{slug}/upgrade`), `up_to_date`, `unreachable` (a private or missing repo, or no answer: never reported as up to date; `reason`), `rate_limited` (`retry_at`), `internet_off`, `not_checked`. Answers live in the core's memory; nothing installs by itself. The per-plugin answers name each repo (private ones too) and carry release notes, so only an admin or anyone before setup reads them; anyone else gets `plugins: {}` and `details_hidden: true` (R7-ROUTE-5). |
| `GET /v1/plugins/{slug}/status` | Open | — | Per-plugin live status: registry row + handlers registered under the slug + live worker and startup-hook state (`workers`, `startup_hooks`) from the shared worker registry, plus `pending_restart` as in `GET /v1/plugins` (handlers and workers are empty while an upgrade waits for its restart). Each worker carries `note`: its own word on its state, or `null`. `404` for an unknown slug. This is also where **worker observability** lives — there is no separate `/v1/admin/workers` endpoint. Error text (`last_error`, each worker's `last_error` and `note`, each hook's `error`) likewise only for an admin or before setup, the worker and hook text cut to 500 characters; anyone else reads `"the plugin failed to load"` (R7-ROUTE-5, R7-RUNTIME-5). |

Plugin lifecycle (from `domovoi/plugins_runtime/installer.py`; all **Admin,
fail-closed** — `501` until first-run setup, Bearer-only after). Install and
upgrade are two-phase: stage → preview → confirm. Install (stage and
confirm), upgrade (stage and confirm) and enable answer `423` while the
container guard's freeze is on (§1.4); disable and uninstall don't. The
preview carries `containers` (the `[[containers]]` the plugin declares:
`{id, name, image, pinned, required, label, allow}`) and
`containers_unwatched` (it needs Docker and declares none).

| Method & path | Auth | Request | Response / purpose |
|---|---|---|---|
| `POST /v1/plugins/install` | Admin, fail-closed | multipart zip in field `file`, **or** JSON `{"source_url": "..."}` (`github_url` is the older name, still read) | Phase A: stage + validate. A `https://github.com/<owner>/<repo>[@ref]` link downloads GitHub's archive; any other https link is fetched with git (1.6.0: one branch or tag, see docs/SECURITY_PRIVACY.md, and the preview adds `source: {kind: "git", url, host, ref, ref_kind, commit, commit_short, label_kind: "known" \| "lan" \| "unknown", label}`; a GitHub link's preview adds `source: {kind: "github", ...}`). Git-link refusals: `source_url_invalid`, `source_url_credentials`, `source_needs_login` ("This repo needs a login; Domovoi can install only from public repos for now."), `source_ref_not_branch_or_tag`, `source_mixed_addresses`, `source_too_large`, `source_timeout`, `internet_off` (`409`), `git_missing` / `git_too_old` (`503`). Returns `{staged_id, preview}` — the trust screen: `{slug, name, version, publisher, license, description, permissions, requirements: {direct, transitive: [{name, version, hashed, origin, origin_ok}]}, handlers, migration_count, capabilities, open_endpoints: [{method, path, module, function, process}], device_endpoints: [same shape], satellite: {apt_packages, post_install, pip_requirements, files_count, payload_mb} \| null, trust_statement}`. `422` with `detail.error.code` on rejection: `endpoint_tier_conflict` (a route decorated both `@open_endpoint` and `@device_endpoint`), `lockfile_option` (a global pip option in the lockfile), `lockfile_requirement` (a line that is not an exact `name==version` pin — direct URLs, local paths, ranges), plus `409` `internet_off` (a GitHub install, an internet git link, or a dependency that would have to be downloaded, while the server is answered `never` — §1.6; the same status on every path since 1.6.0), plus `github_unreachable` (GitHub didn't answer: no connection, a timeout or a certificate problem), plus the zip / manifest / layout / migration-lint codes. |
| `POST /v1/plugins/install/{staged_id}/confirm` | Admin, fail-closed | — | Phase B: run pip + plugin migrations + hot-load. Returns `{installed, loaded, slug, version, status, restart_required}` (`loaded: false` with `status: "load_error"` and `error` when the contract checks refuse the load). Also confirms staged *upgrades* (adds `upgraded_from`): an upgrade of a plugin the core has already imported is **staged for restart** — migrations applied, files swapped, row written, not hot-loaded (Python would hand back the old module) — and answers `loaded: false, restart_required: true`; the upgrade is then listed in `GET /v1/admin/version` → `plugins_pending_restart` until the next restart loads it. A fresh install of a plugin whose code the core imported earlier in the same process (uninstalled, then installed again) is staged the same way, at any version. An upgrade keeps the plugin's enabled state: a disabled plugin stays disabled and unloaded (`enabled: false, loaded: false`; `restart_required` only when the core still holds its old code, which a later enable would otherwise re-register). A migration problem rolls the install back with `422` and `detail.error.code` `migration_drift` (an applied migration file changed on disk), `migration_lint` or `migration_failed`; the message names the file. When an *upgrade* fails after some of its migrations ran, those stay applied (migrations never run backwards) and the previous version is restored to run against them; the error's `detail.error.details.migrations_kept` names them per database, `{"<database>": ["V002__x.sql", ...]}`, and the Plugins page shows the list. One plugin step runs at a time: a confirm, an upgrade, an uninstall and an install preview's dependency check wait for each other (two pip runs against the core's environment at once corrupt each other's bookkeeping), and a second confirm of a staged id whose confirm is still running answers `409` with `detail.error.code` `confirm_in_progress` instead of running it twice. |
| `POST /v1/plugins/{slug}/check-source` | Admin, fail-closed | — | 1.6.0, **Check for updates** for one plugin installed from a git link: `git ls-remote --tags` through the hardened wrapper, no code downloaded. Answers as `GET /v1/plugins/updates`. `404` for a plugin with no git link; `409` under `never` when the repo isn't on the home network (decided without a DNS lookup), or while another check runs. |
| `POST /v1/plugins/sources/check-all` | Admin, fail-closed | — | 1.6.0, **Check all**: every plugin from a git link, one at a time, grouped by host, under one overall limit (5 minutes; the rest read `not_checked`, `reason` "time ran out"), then every GitHub-installed plugin. Under `never` an internet repo reads `internet_off` and GitHub isn't asked. `409` while another check runs. Never upgrades. |
| `POST /v1/plugins/updates/check` | Admin, fail-closed | `{}` or `{"slug"}` | **Check for updates**: every GitHub-installed plugin, or one plugin (a zip install with a GitHub homepage included). Answers as `GET /v1/plugins/updates`. Only `api.github.com`, no credentials, `If-None-Match` with the last `ETag`; GitHub's rate-limit headers hold every check until its reset. `404` for a slug with no GitHub repo; `409` under `never` (§1.4), with no request made. |
| `POST /v1/plugins/{slug}/enable` | Admin, fail-closed | — | Enable and hot-load a disabled plugin. Runs the migration catch-up first; a refusal or failure there is a `422` with the same `migration_*` codes as confirm, and the plugin stays disabled. While an upgrade of the plugin waits for its restart, enable marks it enabled without loading and answers `{enabled: true, slug, restart_required: true}`. |
| `POST /v1/plugins/{slug}/disable` | Admin, fail-closed | — | Disable: unload handlers/workers; the plugin's HTTP routes start returning `404`. |
| `POST /v1/plugins/{slug}/uninstall` | Admin, fail-closed | `{"data": "keep" \| "purge", "cleanup": "run" \| "skip"}` (defaults `keep`, `run`) | Remove the plugin; `purge` also drops its Postgres schema. Returns `{uninstalled, slug, data, bundled}`. A plugin with an uninstall hook (SDK 1.22, `[uninstall] hook = true`) has it run first, enabled or disabled, and the answer adds `cleanup: {ok, error, skipped}`; when the hook fails or outruns its budget (180 s for a plugin that declares `[[containers]]`, else 60 s) the uninstall still completes and adds `warning` ("<plugin>'s cleanup failed: <reason>; its server may still be running"). `cleanup: "skip"` removes a plugin with the hook without running it (`cleanup.skipped: true`, `error` "you chose to remove it without running its cleanup"). A disabled plugin's hook runs only when this version's code has run on the house before (registry `ran_version`, V091); otherwise it is skipped, `error` "it never ran". A plugin whose code failed to load before is not loaded again: `cleanup.skipped: true` and the `warning` says the cleanup was skipped. While an upgrade of a plugin with the hook waits for a restart the uninstall is refused, `409` `restart_required`. A plugin without the hook, or an already-uninstalled (tombstoned) bundled row, answers exactly as before. |
| `POST /v1/plugins/{slug}/upgrade` | Admin, fail-closed | zip or `{"source_url" (or "github_url"), "force"?, "release_asset"?}` | Stage an upgrade (returns `{staged_id, preview}`; confirm via the shared confirm endpoint). A link that isn't GitHub's is fetched with git, as for install (1.6.0). With `release_asset: true` (the Plugins page's **Update to X.Y.Z**, `github_url` naming a `vX.Y.Z` tag) the core downloads the release's `<slug>-X.Y.Z.zip` and checks its SHA-256 against the release's `SHA256SUMS` first, and the answer adds `download`: `{from: "release_asset", asset, sha256}`, or `{from: "source", reason}` when the release doesn't attach both files and the tag's source archive was used instead. A mismatch is a `422` `checksum_mismatch` (`details.expected`, `details.actual`), a `SHA256SUMS` without the zip's line `checksum_missing`; neither falls back. Dev-mode installs refuse upgrade. A bundled plugin refuses with `422` `bundled_plugin` ("bundled plugins update with the core"): it lives in the Domovoi checkout and updates with a pull and restart, and an upgrade would move its folder out of the checkout. Install refuses a zip whose slug is a bundled plugin the same way. |

### 2.4 Acquisitions (generic media queue)

The acquisition queue exists even with no media-provider plugin installed —
rows wait `pending` and responses carry graceful-absence copy; installing a
fulfiller later drains the backlog.

| Method & path | Auth | Request | Response / purpose |
|---|---|---|---|
| `GET /v1/acquisitions` | **Device read** (security review round 7: what the household asked to download; the web's availability hop presents the household token) | `?status=&limit=50` (max 200) | `{"acquisitions": [...], "fulfillers": [...], "can_fulfill_query", "can_fulfill_url"}` — rows from `media_acquisitions`, newest first. A caller who is not admin gets `requested_by` and `origin_ref` as `null` and `error` as a fixed sentence; an admin (Bearer or the dashboard cookie) reads the raw values. |
| `POST /v1/acquisitions/url-allowed` | **Device (`X-Device-Token` or Bearer)** | `{urls: [...]}` (≤500) | `{allowed: {url: bool}}`: which of these URLs an installed fulfiller's URL allowlist recognizes, so a client shows "+ add to library" only where a non-admin press would pass (the web's recently-played `can_add` asks it). Runs the matchers in a worker thread; no fetch, no queue row, and it does not spend add-by-url's rate limit. |
| `POST /v1/admin/music/add-by-query` | **Device (`X-Device-Token` or Bearer)** | `{room_id, query, artist?, attach_to_playlist_id?}` | Enqueue a free-text acquisition. `attach_to_playlist_id` is a soft reference: when the download completes the song goes on the end of that playlist, unless the playlist is gone or was made from the music files (read-only, V058) — then it is only added to the library, and for the second the acquisition's `result.attach_skipped` says why. Returns `{queued, outcome, message, already_in_library, already_downloading, acquisition_id, fulfiller_available, title}`. |
| `POST /v1/admin/music/add-by-url` | **Outbound-fetch** | `{room_id, url, title?, dedup_key?, attach_to_playlist_id?}` | Enqueue an acquisition for an exact external URL (skips fuzzy library dedup; honors `dedup_key`). Gated because it triggers provider code against a caller-chosen URL. Whoever asks — an admin session included — the URL also has to pass the outbound-URL check in store mode (§1.1): `400` for a non-http(s) scheme, `localhost`, or a host that is or resolves to a loopback / private / link-local address. `409` with `X-Domovoi-Refusal: internet-off` under the **No** internet answer (§1.6), before anything is queued. Without an admin session, `429` once `acquisition_open_url_pending_cap` (10) link adds are already waiting. Every acquisition runs under the acquisition budget (`acquisition_max_seconds`, `acquisition_max_bytes`): past either it ends `failed` and its file is not kept. A caller with NO credential (a guest) must send `X-Requested-With` or `X-Domovoi-Device-Id` (`403` without: a cross-site "simple" request carries neither), checked before the per-source limit; its `attach_to_playlist_id` is ignored (adding to a playlist is a device-tier write) and its intent-log line is a fixed `[ui] add by url (guest)` under no room, never its title or URL (security review round 7, R7-ROUTE-8). |

### 2.5 Admin: live state and satellite actions

Used primarily by the web backend (a separate process that can't read the
core's `app.state`). Unlabeled endpoints here are **Open** — the LAN-trust
posture; the specifically dangerous ones carry the Bearer gate.

| Method & path | Auth | Request | Response / purpose |
|---|---|---|---|
| `GET /v1/admin/snapshot` | Device read | — | Process-state snapshot for the dashboard's poll loop (device read since security review round 7, R7-ROUTE-1: it is a live occupancy feed; the web poll loop presents the household token): `{active_rooms, resumable_music, wifi_status, now_playing, active_dropins, ringing_rooms, satellite_full_duplex, satellite_sat_type, satellite_mic_enabled, satellite_supports, satellite_board, satellite_supports_by_satellite, satellite_board_by_satellite, satellite_display, satellite_voice, satellite_volume, satellite_synced_sha, satellite_upgrades, satellite_health, domovoi_version, home_problems_visibility, memory_use, music_alias_fetch, lyrics, lyrics_index, room_media}`. `ringing_rooms` lists the rooms ringing a person right now (room ids only); `GET /api/satellites` shows it as `ringing_person: true`, and `POST /api/satellites/{room_id}/dropin/end` stops the ringing. `satellite_full_duplex` is `{id: echo cancelling}`: kept per satellite, and a ROOM's entry is its speaker's, the satellite a drop-in into the room opens. `memory_use` (1.6.0) is the live Memory use choice (`smart` \| `always_ready` \| `lowest`) for the web's own model calls; never the learned talking hours (admin read, `GET /v1/admin/memory-use`). `room_media` (1.5.0) is `{room: results id}` for the rooms whose screen shows photo or video results now: never what was said, a caption, a name, a date or a path (those are device read, `GET /v1/admin/room-media/{room_id}`). `satellite_health` (2026-10-09) is a per-room DIGEST — `{received_at, seq, outage_reported_at}`, when the latest health sample and the last outage report arrived — never the sample or the report themselves, which are device read (`GET /v1/admin/satellite/{room_id}/health`) because they say whether a turn or call is open, the SSID and the gateway. `satellite_supports` / `satellite_board` (2026-10-12) list, per connected room, the abilities its `hello` declared and the board it named — only for a device that sent them, so a Pi is absent from both; in a room with several satellites they describe the room's speaker only. `satellite_supports_by_satellite` / `satellite_board_by_satellite` (1.5.0) are the same by SATELLITE id, for every connected satellite, `null` when its hello carried no `supports` (a Pi) or no board: a second satellite of a room reads its own here, never its speaker's. `satellite_upgrades` (2026-10-13) is, per room, a satellite code upgrade under way or finished within the last 10 minutes — `{state, expected_sha, from_sha, back_sha, started_at, deadline_at, finished_at}`, `state` one of `running` \| `done` \| `rolled_back` \| `no_news` (domovoi/satellite_upgrades.py); in memory only. `home_problems_visibility` is the LIVE value of that one setting, which the web's `GET /api/config` reads from here (a config save changes only the core's copy). `music_alias_fetch` is the opt-in MusicBrainz "also called" lookup's STATUS only — `{enabled, state, last_tick_at, last_request_at, last_error, rate_limited_until, artists_total, artists_due}` (`state`: `off` \| `offline` \| `rate_limited` \| `running` \| `idle` \| `done` \| `error`; `last_error` an error type or a short code) — never an artist name or an alias; `GET /api/music/aliases/status` adds the database counts. `lyrics` is the lyrics workers' STATUS only (§3.5c) — `{scan: {state, last_tick_at, last_pass_at, tracks, unscanned, read_last_pass, last_error}, fetch: {enabled, write_lrc, state, last_tick_at, last_request_at, due, rate_limited_until, paused_until, last_error}}` (`fetch.state`: `off` \| `internet_off` \| `offline` \| `rate_limited` \| `paused` \| `running` \| `idle` \| `done` \| `error`), and `lyrics_index` the lyric-search index's — `{state, pending, indexed, last_tick_at, last_error, search_enabled}` (`search_enabled` the live "Find songs by their words" setting); never a title or a lyric. `GET /api/music/lyrics/status` adds the database counts. |
| `POST /v1/admin/announce` | **Device (`X-Device-Token` or Bearer)** | `{room_id?, message}` (1–500 chars) | Speak `message` on one satellite, or all when `room_id` is null. `{"announced_to": [rooms], "after_call": [rooms], "held": {room: ref}}` (a room in `after_call` has its speaker on a call and hears it once the call ends; it is held for up to 30 minutes; a restart drops it, and every held line that is never said is logged and reported by `GET /v1/admin/announce/held`); `503` if nothing is connected, `404` for an unknown room, `429` ("That's a lot of announcements in a minute, …") for a household caller past the announcement pace it shares with typed chat and the chat mic (3 a minute from one device or address, 10 house-wide; an admin's sign-in is not paced; round 7). The dashboard's per-room and announce-all routes come here. |
| `GET /v1/admin/announce/held?ref=…` | **Device (`X-Device-Token` or Bearer)** | `ref` (repeated, at most 50) | What became of announcements that waited for a call. `{"announcements": [{ref, room_id, state, notice}]}`; `state` is `waiting`, `said`, `not_said` (`notice` is the sentence to show, e.g. "Your announcement for the kitchen wasn't said: the call ran too long.") or `unknown` (no such ref, or older than a day). The words of an announcement are never stored or returned. |
| `POST /v1/admin/dropin/start` | **Admin, security tier** | `{initiator_room, target_room}` | Open a two-way drop-in between two connected, AEC-capable rooms — a live microphone bridge nobody in either room was asked about, so it takes an admin Bearer, and answers `501` before setup (no pre-setup grace for a live microphone). `400` same room, `404` room offline, `409` disabled / no AEC / already in a call / `log_unavailable` (the call log couldn't be written, so nothing opened; the drop-in socket sends the same code, with a `detail` sentence). Under `DROPIN_ACCEPT_MODE=ring` it returns `{"status": "ringing"}` and opens nothing until the target room answers. |
| `POST /v1/admin/dropin/end` | **Device (`X-Device-Token` or Bearer)** | `{room_id}` | Hang up whatever call the room is in, and stop what it is still ringing (another room, or a person's phones). `404` when it is in no call and rings nothing. A kids' room listen-in ends only for someone who may listen to that room, or an admin (`403`); the listen log names who ended it. |
| `POST /v1/admin/satellite/restart` | **Admin (Bearer)** | `{room_id}` | Ask a connected satellite to restart its own service. `503`/`404`/`502` as above. `409` when the device's `hello` declared `supports` without `restart` (spare-device satellites, see docs/uml/satellite-protocol.md "Declared abilities"); a Pi never gets it. Writes an `intents_log` audit row. |
| `POST /v1/admin/satellite/set-volume` | **Device (`X-Device-Token` or Bearer)** | `{room_id, level}` (0–100) | Set the satellite's master hardware output volume (scales both TTS and music). |
| `POST /v1/admin/satellite/display` | **Admin (Bearer)** | `{room_id, action}` (`on` \| `off` \| `restart_kiosk`) | Drive a **video** satellite's screen (panel power via its configured mechanism, or a kiosk-browser restart). `409` when the room isn't a video satellite, or when the device's `hello` declared `supports` without `display` (spare-device satellites, see docs/uml/satellite-protocol.md "Declared abilities"); a Pi never gets it. `503`/`404`/`502` as above. Writes an `intents_log` audit row. |
| `POST /v1/admin/satellite/upgrade` | **Admin, security tier**; `423` while the container guard's freeze is on | `{room_id}` | Tell a satellite to mirror `/v1/satellite-code`, verify sha256s, self-restart, and roll back if it doesn't reconnect in time. Returns `{requested, room_id, expected_sha, upgrade}`, `upgrade` being the room's new record (the snapshot's `satellite_upgrades` entry). One at a time per room: from the request until the satellite says `hello` again (`done` on `expected_sha`, `rolled_back` on another) or its window ends (`no_news`, twice `SATELLITE_UPGRADE_RECONNECT_TIMEOUT_SEC` plus two minutes), a second request is `409` ("already upgrading"), since a second `upgrade` frame mid-sync would start a second sync over the first; a frame that never went out (`502`) leaves no record. `409` also when the device's `hello` declared `supports` without `code_sync` (spare-device satellites, see docs/uml/satellite-protocol.md "Declared abilities"); a Pi never gets it. A device that declared `code_sync` but not `plugin_payloads` gets `"plugin_payloads": false` in its `upgrade` frame. |
| `POST /v1/admin/satellites/{room_id}/pairing/preseed` | **Admin, security tier** | `{sat_type?, room_label?, hardware?, board?, mac?, force?}` | USB adoption: mint the room's pairing token (sha256 stored; RAW token returned once, never logged) + upsert the inventory row. `409` already paired unless `force` (rotates). |
| `DELETE /v1/admin/satellites/{room_id}/pairing` | **Admin, security tier** | — | Delete the room's pairing row so the NEXT `hello` for that room re-pairs. Returns `{room_id, reset}` (`reset: false` when there was nothing to clear). |
| `DELETE /v1/admin/satellites/{room_id}` | **Admin, security tier** | — | Remove a never-connected satellite (inventory + preseeded pairing). `409` when the room is provisioned (has an MPD instance). `?purge=true` retires a connected room (pairing, approval, `mpd_rooms` row, its music player); its player is removed FIRST and only when it is provably this house's own, else nothing changes: `409` "isn't provably this house's own (an admin can see why in Health)", `503` Docker isn't answering (try again; a Health line until it gets through). |
| `POST /v1/admin/satellites/{room_id}/label` | **Device (`X-Device-Token` or Bearer)** | `{room_label}` (null clears) | Set the satellite's display room label (grouping tag; cosmetic, daily-tier). `404` for a room the house does not have: a label never creates one. |
| `GET /v1/admin/satellite/{room_id}/config` | **Device read** | — | Editable satellite config: the schema joined with the values the Pi reported, `{room_id, reported, fields:[{name, label, group, section, tier, type, min, max, choices, choice_labels, unit, help, step, widget, slider_labels, value}]}`. `choice_labels` (null unless set) maps each choice to the words the dashboard shows for it (`wake.ack_mode`: `greeting` → "Spoken greeting, then listen"); the value saved is still the choice. `step`, `widget` and `slider_labels` as in `GET /v1/admin/config` below. `value` is null for a setting the Pi did not report (a satellite older than the setting). `supported`: whether this satellite has the setting at all — a satellite reports every setting it has (null when unset), so `false` is one missing from its report (its code predates it; the dashboard shows "needs a satellite upgrade" instead of an input), null until it has reported. `404` when the room isn't connected. `409` when the device's `hello` declared `supports` without `config` (spare-device satellites, see docs/uml/satellite-protocol.md "Declared abilities"); a Pi never gets it. A device that declared a list without `wifi`, `mic_gain`, `leds`, `display` or `sounds` is not shown that section's settings. |
| `POST /v1/admin/satellite/{room_id}/config` | **Admin, security tier** (`501` before setup) | `{"changes": {field: value}}` | Validate and push config edits; the Pi rewrites its `config.toml` and restarts. Returns `{sent, rejected, restarting}`. A setting the satellite's report doesn't have (`supported: false` above) is rejected ("upgrade it first") rather than sent: an older Pi would write it, restart, and ignore it. `409` when the device's `hello` declared `supports` without `config` (spare-device satellites, see docs/uml/satellite-protocol.md "Declared abilities"); a Pi never gets it. A setting in a section the device didn't declare is rejected ("it didn't declare 'leds'"). |
| `POST /v1/admin/satellite/{room_id}/voice` | **Admin (Bearer)** | `{"voice": "<name>" \| null}` | The room drawer's voice picker: what "switch to <name>'s voice" said in the room does (`domovoi/room_voice.py`). A connected satellite that keeps its own voice (a Pi, a PC) is sent the change as an announcement in the new voice ("Okay, I'll speak in Norman's voice now.") whose `response_end` carries `pi_action: set_voice`; it stores the name and reports it back in `voice_status`. A room whose device keeps none (a phone in room mode: `supports` without `voice`, or offline, board `android_room`) has it kept in `satellites.voice` (V031), offline too, then says the confirmation if connected; `null` is the server's own voice there. A shipped voice whose files are on disk but has no registry row is registered first. Returns `{room_id, voice, kept_on: "device"\|"server", said}`. `404` an unknown voice or room, `409` a voice not downloaded (or one that can't speak here), an offline Pi, or a busy room (nothing changed), `400` `null` for a Pi. |
| `GET /v1/admin/satellite/{room_id}/mic_dsp` | **Admin read (Bearer or cookie)** | — | 1.4.1: an XVF3800 satellite's microphone DSP preset. `{room_id, presets:[{name, label}], state}`; `state` is what the satellite last reported (`{preset, applied, factory, readback, ok, error, at}`, `readback` the chip's values per parameter after the change) or null until it has. `404` offline, `409` a satellite that didn't declare `mic_dsp`. |
| `POST /v1/admin/satellite/{room_id}/mic_dsp` | **Admin (Bearer)** | `{"preset": "factory" \| "B" \| "C" \| "D"}` | Send a preset NAME (`set_mic_dsp`); the satellite applies it from its fixed table at runtime and reports the read-back (read it with the GET). Never parameters or values. `{room_id, preset, sent}`. `422` an unknown preset (nothing sent), `404` offline, `409` no `mic_dsp`, `502` a dead socket. |
| `POST /v1/admin/satellite/{room_id}/mic_dsp/mark` | **Admin (Bearer)** | `{"text": "block 2, 1m"}` | A test marker, written with a timestamp to this server's log and the satellite's (`mic_dsp_mark`). Control characters are escaped and the text is cut to 120 characters. `{room_id, text, at}`; `422` when nothing is left of it; `404`/`409`/`502` as above. |
| `GET /v1/admin/health/recent-problems` | **Admin (Bearer), security read** (`501` before setup; `403` on the cookie alone) | `?limit=` (1–200) | The core's last warnings and errors since it started, newest first: `{lines: [{at, level, logger, message, count, first_at, last_at}], max}`. A line whose logger and message match one already held is that line said again: `count` goes up, `last_at` (and `at`, the same) move to now and it becomes the newest; `first_at` is when it was first logged. `at` is UTC ISO with milliseconds; `message` is the formatted line plus the last line of an exception, through `domovoi/log_privacy.py` like the journal's, cut at 500 characters; `max` is the buffer's size (200 distinct lines). Memory only (`domovoi/recent_problems.py`): nothing on disk, a restart empties it. The web merges it with its own (`GET /api/health/recent-problems`). |
| `GET /v1/admin/health/freezes` | **Admin (Bearer), security read** (`501` before setup; `403` on the cookie alone) | — | The times Domovoi froze or was restarted, from the loop watchdog's files (`domovoi/freeze_report.py`): `{week_count, total, freezes: [{at, kind, seconds, title, waited_sec, reason, stack: [{where, code}], stack_of, machine}]}`, newest first, at most 20. `waited_sec` is how long the restart was held for a stalled disk first (else `null`; `title` says it too). `kind` is `frozen`, `database`, `speech`, `startup`, `dashboard`, `crash` or `other`; `title` is the plain sentence; `stack` is the event loop's (innermost first, at most 14 frames), empty when nothing was recorded. Older freezes come from the retained log, the newest also from `core-watchdog-last.json`, matched by time. Missing or garbled files give a shorter or empty answer. |
| `GET /v1/admin/docker-names/copy` | **Admin (Bearer), security read** (`501` before setup; `403` on the cookie alone) | — | Whether this house is marked as a copy of another Domovoi on this machine (1.6.0): `{marked, folder, original_here, open_question, can_clear}`. `original_here` is `true` while the recorded folder exists and still holds the identity this house had before; `null` when no folder was recorded. |
| `POST /v1/admin/docker-names/copy/clear` | **Admin (Bearer), security tier** (`501` before setup) | — | "This is the house now": clears the copy mark and the plugins' declined Docker-name decisions (their adopted ones and the core's own stay; the house keeps its identity), so plugins decide again at their next start. `{cleared, folder, folder_known, restart_needed}`. `409` with a plain line when the house isn't marked, a copy question is open, or the other house is still there. Logged with who and when; a note on Health. |
| `GET /v1/admin/satellite/{room_id}/logs` | **Admin read (Bearer or cookie)** | `?max_bytes=` (1 KB–10 MB, default 10 MB) | The satellite's logs, two of them. `text`/`bytes`/`buffered_bytes`/`truncated`/`chunks` are the tail of the satellite's in-RAM log ring, pulled live over its WS (`get_logs` → chunked `logs_chunk`), exactly as before; `live` repeats them as one object (`null` while the room is offline); `retained` is the tail (up to `max_bytes`) of the log the core keeps on disk for the room — the lines the satellite pushed (`log_push`), including what it spooled while disconnected, each prefixed with the server's receive time and `[offline]` for spooled lines — `{text, bytes, file_bytes, rotated_bytes, max_bytes, updated_at, truncated}`, or `null` when nothing is retained (a satellite on older code); `last_outage` is the room's last `prev_health` report (below) or `null`; `connected` says which. Gated like a config read: both logs hold what the room said (the satellite logs each transcript). An **offline** room answers `200` with `live: null` and whatever is retained — that is what retaining is for — and `404` only when the core holds nothing for it at all; `503` disconnected mid-transfer, `504` stopped answering, `502` when the answer comes to more than `max_bytes` allows for (the reassembly buffer is capped per request, so a session cannot answer one pull with frames for as long as the timeout permits). A connected device whose `hello` declared `supports` without `logs` is answered like an offline room, plus `live_supported: false`: no `get_logs` goes to it. |
| `POST /v1/admin/satellite/{room_id}/diagnostics` | **Admin** | — | 1.5.0. Run every read-only diagnostics probe on a connected satellite whose hello declared `diagnostics` (one `diag_request` per probe over its WS, answered by `diag_result`). `200 {room_id, probes: {name: label}, results: [{probe, label, ok, text, at}]}` in the order of `probes`: `recent_logs`, `network`, `system`, `audio`, `versions`, `service`, and `mic_dsp` (the XVF3800's active DSP preset and its five values, read back through `satellite/mic_dsp.py`) only for a satellite that also declared `mic_dsp`. `text` is at most 4096 characters, control characters and anything secret-looking taken out (on the device and again here); `at` is the device's Unix time. A probe that gets no answer in 15 s is listed with `ok: false`. `404` not connected, `409` not declared (nothing sent), `429` over the per-satellite limit (18 probe runs a minute, a run-all counting one per probe; `Retry-After`). There is no command input of any kind. |
| `POST /v1/admin/satellites/{satellite_id}/support/allow` | **Security** | — | 1.5.0. Turn the satellite's **Allow support sessions** on (off by default). Also needs a password sign-in within 5 minutes (`403` otherwise; a phone-grant session never has one). `404` unknown satellite. |
| `POST /v1/admin/satellites/{satellite_id}/support/disallow` | **Admin** | — | 1.5.0. Turn it off; an open session on it ends (`{support_allowed: false, ended}`). |
| `POST /v1/admin/satellites/{satellite_id}/support/open` | **Security** | `{password, cols?, rows?}` | 1.5.0. Open a support session: a password sign-in within 5 minutes AND the password again (behind the login backoff: `403` with `code: "admin_password_mismatch"` when wrong, `429` throttled), the switch on (`409`), connected (`404`), its hello declared `support_shell` and it is not a spare computer (`409`), not in a drop-in call or recording wake-word clips (`409`), none open on it (`409`). `200 {session_id, ticket, ticket_ttl_sec: 30, max_sec: 1800, idle_sec: 600}`, `Cache-Control: no-store`. The satellite hears nothing until the terminal socket attaches; unattached, it ends after the ticket's 30 seconds. |
| `POST /v1/admin/server-identity/backup` | **Security** | `{password}` | 1.5.0. The house identity backup: this server's PRIVATE key as a file (`domovoi-house-identity.json`), for a reinstall to be given (`install.sh --restore-identity`, Windows Setup's restore) so the rooms keep trusting it. A password sign-in within 5 minutes AND the password again (behind the login backoff: `403` with `code: "admin_password_mismatch"` when wrong, `429` throttled; the dashboard's proxy passes the code on); a phone-grant session never. `200` the file, `Cache-Control: no-store`, `Content-Disposition: attachment`. Logged: that it was downloaded, and the fingerprint; never the key. [SECURITY_PRIVACY.md](SECURITY_PRIVACY.md#keeping-the-house-identity-across-a-reinstall). |
| `POST /v1/admin/support-sessions/{id}/end` | **Device** | — | 1.5.0. End an open session: the admin's End (`reason: admin_ended`) or any paired household device (`household_ended`). `404` none open. |
| `GET /v1/admin/support-sessions/active` | **Device read** | — | 1.5.0. The open sessions for the banner: `{sessions: [{id, satellite_id, room_id, ends_at, state}]}` (`ends_at` Unix time). The admin snapshot carries the same list (`support_sessions`) and `satellite_support_shell` (who declared it). |
| `GET /v1/admin/support-sessions` | **Security read** (Bearer only) | `?satellite_id=` | 1.5.0. The audit list, newest first: `{sessions: [{id, satellite_id, room_id, opener_label, opener_hash_prefix, opened_at, closed_at, end_reason, end_text, bytes_in, bytes_out, truncated, transcript_bytes, has_transcript}]}`. |
| `GET /v1/admin/support-sessions/{id}/transcript` | **Security read** (Bearer only) | — | 1.5.0. `{session, cast, text}`: the asciicast v2 file as stored, and its output as plain text (escape codes taken out). `404` unknown or its file gone. |
| `DELETE /v1/admin/support-sessions/{id}`, `DELETE /v1/admin/support-sessions` | **Security** | — | 1.5.0. Delete one closed session (row and transcript) or all closed ones. |
| `POST /v1/admin/satellite/{room_id}/diagnostics/{probe}` | **Admin** | — | 1.5.0. Run one probe by name, same answer with one result. A name not in the list above is `404` and nothing is sent; `mic_dsp` on a satellite that didn't declare `mic_dsp` is `409`. |
| `GET /v1/admin/satellite/{room_id}/health` | **Device read** | — | The room's health (2026-10-09): `{room_id, connected, latest, last_outage, outages, history}`. `latest` is the newest `health` sample the satellite sent (`{received_at, sample}` — memory, fds, CPU, load, free memory, SoC temperature and throttle flags, uptime and boot id, mic frames/s, the wake loop's heartbeat age, queue depths, the WebSocket state and reconnect count, the Wi-Fi link and NetworkManager state, gateway and core reachability; numbers and short strings, never speech), kept by the core across the room disconnecting and, with V022, read back from the database after a core restart; `last_outage` is the record the satellite's previous process life left behind and sent in its `hello` (`{reported_at, prev_boot_id, report}` — the report holds its last sample, `offline_diag` (one entry per failed connect while it was disconnected: the failure class, whether the gateway and the core answered, the link), the self-check `actions` it took and `last_exit_reason`); `outages` the last five such reports; `history` a 24 h summary (`samples`, `from`/`to`, min/max/last of `rss_kb`, `cpu_pct`, `soc_temp_c`, `mic_fps`, `fds`, `mem_avail_kb`, `throttled_any`, `reconnects`), `null` without V022. `200` with nulls for a room nothing is known about. Device read because every field is about the hardware and the link, like the reported config. |

### 2.6 Admin: version, config, chat, hardware

| Method & path | Auth | Request | Response / purpose |
|---|---|---|---|
| `GET /v1/admin/version` | **Device read** (`X-Device-Token`, Bearer or the dashboard cookie) | — | `401` with no credential (the answer carries the update unit's last run, its error text included, and what this host can restart). `{sha, running_sha, checkout_sha, version, checkout_version, channel, channels, channel_pin, restart_required, code_restart_required, plugins_pending_restart, restart_capable, restart_hint, restart_command, restart_mode, restart_in_progress, started_at, uptime_sec, last_update, last_update_problem, bad_sha}`. `version` is the release label of the running code, captured at boot from `git describe --tags --match "v[0-9]*"`: `1.0.0` on a release, `1.0.0 + 14 (abc1234)` past one, the pyproject version and the short SHA with no release tag in its history; `checkout_version` is the same for the tree now. `channel` is the branch of origin the check and the pull follow (`stable`, `main`, another, or `null`), read from the checkout's config; `channels` the ones the dashboard offers (`["stable", "main"]`); `channel_pin` the branches root's update unit allows (`DOMOVOI_UPSTREAM_BRANCH`), `null` when it pins none. `sha`/`running_sha` are captured at boot (the code actually loaded); `checkout_sha` is read live from the tree. `restart_required` is true when either the checkout moved past the running code (`code_restart_required`) or a plugin upgrade is staged for restart: `plugins_pending_restart` lists those as `[{slug, from_version, to_version, since, where: ["core"]}]`. `restart_mode` is `update` when the restart starts `domovoi-update.service`, else `restart`. `restart_in_progress` is true while a restart or update is under way: the restart this process accepted, for the moment before systemd has the job (and, without the unit, until the bounce ends this process), or `domovoi-update.service` running, however it was started (systemd's `ActiveState`, read without sudo; the unit's own `running` record, at most 30 minutes old, when systemctl can't say). While it is, the restart and the pull below are refused, and the dashboard offers neither and follows the run to its end, after a reload too. `restart_capable` says whether this host can do the restart unattended (the sudoers grant for its mode); when it can't, `restart_hint` says why and `restart_command` is the command that does it by hand (`sudo systemctl start domovoi-update.service`, or `sudo systemctl restart domovoi-core domovoi-web`), `null` on a host without systemd (Windows, a development box). `started_at` is the core process's boot time (Unix seconds): a restart moves it. `last_update` is that unit's last run (`null` on a host without it): `{status, mode, from_sha, to_sha, prev_source, bad_sha, started_at, finished_at, duration_sec, deps_changed, mpd_changed, mpd_record, migrations_before, migrations_after, db_restored, error, steps: [{name, status, duration_sec}]}`, where `status` is `ok`, `running`, `rolled_back`, `rollback_failed`, `failed`, `aborted` or `refused`. A step's `status` is `ok`, `failed`, `refused` or `warn` (it went ahead, but not as configured); a `warn` step of `sync-deps`, `rollback-deps` or `env-secrets` also carries `detail`, one line the script wrote itself ("lock not applied: <why>; ..." when `DOMOVOI_USE_LOCK=1` could not be honoured, what `env-secrets` added to `domovoi/.env`), at most 300 characters; every other step's detail, raw tool output included, stays on the box. The run's `duration_sec` is `null` while it goes on, and any `duration_sec`, the run's or a step's, is `null` when it can't be right: negative, longer than the run by `started_at`/`finished_at`, or over a day (what an `apply-update.sh` from before 2026-09-30 recorded on Ubuntu 26.04, whose uutils `date` broke its clock). `last_update_problem` says why `last_update` is `null` when it shouldn't be: `missing` (the unit is installed but has no result), `unreadable`, `too_large`, `invalid` (not JSON) or `not_a_result`; `null` when there is a result or no unit. `bad_sha` is the commit the unit rolled back; don't offer it again. `files_not_installed` (since 1.6.0) is set while the unit's last run was `refused` and the checkout's HEAD is not the commit the unit last applied (`applied_sha` beside its result): `{checkout_sha, checkout_version, installed_sha, installed_version, installed_present, running_installed}`, full SHAs and release labels, `installed_present` whether the checkout holds the installed commit (the put-back needs it), `running_installed` whether the core still runs it; `null` otherwise. The files a restart outside the update unit would run were never installed; About & updates offers an admin `POST /v1/admin/version/put-back`. `signature` is the checkout's commit-signature verdict, `{status, signer, key, enforced, allowed_signers, detail}`, where `status` is `verified`, `unsigned`, `unverified` (signed, but not by a key in the allowed-signers file, or no file to check against) or `unknown`, and `enforced` says whether that file exists; `last_update` carries the unit's own `signature` object too. `last_watchdog_restart` is the last time the core was ended for freezing on this box, `{at, reason, pid, log}` from `~/.domovoi/logs/core-watchdog-last.json` (its loop watchdog, faulthandler's backstop, systemd's watchdog, or the dashboard's **Restart the core**; `log` is the file name of the log in that folder that holds the stacks, never its full path), or `null`; a `warn` step of `core-restart` or `journal` (the update unit's drop-ins) carries its `detail` too. `crypto` (since 1.3.0) is the library that signs and checks signatures on the core (`domovoi/crypto_backend.py`): `{backend, cryptography, openssl, signing}`, where `backend` is `cryptography`, or `pure` on an install missing that package (then `signing` is false, the core has no identity and only signature checks run, in pure Python), and `cryptography` and `openssl` are their versions (`null` without it). `windows_side` is a Windows install's other half (`domovoi/windows_side.py`): `{"present": false}` on a Linux-only server; on a Windows install `{present, version, build_commit, reported_at, setup, target, step_needed, why_not, follows, request, result, tray}`, where `version` and `build_commit` are what DomovoiHost last wrote into `/var/lib/domovoi-windows/side.json` (believed only while root owns it and its folder and nobody else can write either; the version the tray reports itself never decides the step), `setup` (since 1.4.0) how the last Setup's bring-up went, from the same file: `{result, version, step, error, at, generation}` with `result` `ok` or `failed` (`step` is provision.sh's step id, `error` plain text of at most 300 characters), or `null` from a DomovoiHost before 1.4.0, `target` `{tag, version, commit}` the newest release tag the running code includes (`git describe`; on `stable` release candidates don't count), `step_needed` whether that release is newer than the Windows side, and `why_not` otherwise: `no_windows_side`, `internet_off` (the Setup is downloaded from the release, so not under `never`), `no_release`, `up_to_date` or `unsigned_release` (the tray found no release-key signature for it). `follows` is always `releases`. `request` is the admin's request for the Windows step (`{id, on_this_pc, after_linux, at, claimed, seen_at}`; `seen_at`, since 1.2.1, is when a tray on the PC first said it noticed the request, `null` until one has, and a tray before 1.2.1 never says) or `null`; `result` the tray's last outcome, `{outcome, detail, log, version, at, request_id, tag, after_linux, kind}` (`log`: the whole path only for a log under `ProgramData\Domovoi` on the PC, or the Mac's own log folders; any other Windows path is cut to its file name, so no home folder is ever sent), where `kind` is `windows` (the Windows step) or `linux` (the tray menu's Linux part alone, nothing on Windows ran; `tag` is then `null`), and `outcome` is `ok`, `nothing_new`, `declined` (Windows' permission prompt was declined), `download_failed`, `no_signed_setup`, `bad_signature`, `not_newer`, `no_key`, `repair_failed` (with Setup's `log`), `linux_failed`, `internet_off`, `not_installed` or `failed`; `tray` `{running, seen_at, version}`: whether a tray has polled in the last two minutes (memory only). `kind` (since 1.4.0) is `windows`, or `mac` on a Mac install, whose host side the Mac's root helper reports in `/var/lib/domovoi-mac/side.json` (the same fields plus `"kind": "mac"`, believed by the same root-only rule; DomovoiHost's own file wins when both exist). A Mac card also carries `updates` (since 1.4.0): whether that file says `"updates": 1`, a Mac side with the updater. Then the Mac step is the Windows step's twin (the same `step_needed`, `why_not`, `request`, `result` and `tray`, the tray being the Domovoi app in the Mac's menu bar, through `/v1/mac/update` below; `unsigned_release` means the release has no signed `DomovoiSetup-mac.pkg`). Without it (a Mac side from before the updater) no step is offered (`step_needed` false), and a newer release is `why_not: mac_by_hand` (the card says to open the release's `DomovoiSetup-mac.pkg` on the Mac when it includes one; the core knows release tags, not their downloads, and a release may carry no Mac package). `updates` (since 1.5.0, update notices; `null` when it can't be read) is `{auto_check: {enabled, active, why_off, last_at, last_ok}, latest_release: {version, tag, commit, signed, highlights} | null, relation, changes_since, notice}`: `auto_check.enabled` is the `update_auto_check` setting, `active` whether automatic checks run now, `why_off` `null` or one of `setting_off`, `internet_sometimes`, `internet_never`, `internet_unanswered`, `no_git` (automatic checks run only when the setting is on AND the internet answer is exactly `always`), `last_at`/`last_ok` the last automatic check; `latest_release` is `origin/stable`'s release as last fetched (`null` before any fetch), `signed` whether its `DomovoiSetup.manifest.json` checked out against the release key, naming that tag and commit, and `highlights` its three Highlights (`[]` when there are none or it isn't signed), read from `docs/release/<tag>.md` at the release's commit (on `main`, main's copy when the tag's has none) and to be shown as plain text only; `relation` is `same`, `ahead`, `behind` or `unknown` (no fetch yet, not signed, no git), `changes_since` the first-parent count of the release..HEAD when `ahead`, else `null`; `notice` is the same object as `GET /v1/updates/notice`. Only a signed release is ever `behind` (its commit missing from HEAD, its version newer than HEAD's newest digits-only `v` tag, and not the rolled-back `bad_sha`); commits on `main` never are. `schema_version` (since 1.5.0, `"V086"`) is the highest database migration Flyway applied successfully (`flyway_schema_history`), read-only and cached for a minute; it is in the answer **only for an admin** (a live Bearer, or the dashboard cookie), never for the household token or a box with no admin yet, and is left out when the history can't be read. About & updates shows it as "database schema". See [LINUX_HOST.md](LINUX_HOST.md#updates-from-the-dashboard), [Signed updates](LINUX_HOST.md#signed-updates), [The loop watchdog](LINUX_HOST.md#the-loop-watchdog) and [WINDOWS_HOST.md](WINDOWS_HOST.md#updates-and-the-release-channel). |
| `POST /v1/admin/version/check` | **Device (`X-Device-Token` or Bearer)** | — | `git fetch --no-tags`, then the tags on their own (never forced), then report `{behind, ahead, upstream, upstream_sha, error, channel, upstream_version, latest_release, tag_warning}`. `tag_warning` is set when the tags could not be fetched, a published tag that moved upstream included (git keeps this server's copy): the labels may be off, the counts and the pull are not affected. `upstream_sha` is the full SHA a pull would move to, for comparing with `bad_sha`; `upstream_version` its release label (on `stable`, the release that is available); `latest_release` the label of `origin/stable`, `null` before the first release. Read-only, best-effort. Under `never` no git runs: `upstream: false` with the turned-off reason as `error` (§1.6). Since 1.5.0 the answer also carries `updates` (as `GET /v1/admin/version`), freshly computed: after a fetch that worked, the latest release's signed `DomovoiSetup.manifest.json` and `.sig` are downloaded from its GitHub release (once per tag and commit, each at most 64 KiB, 20 s, github.com and its release-asset hosts only) and the notice is updated. The daily automatic check (only under `always`, with `update_auto_check` on) runs this same check; a press while it runs waits for it and answers its result. And `signed_update`: `{required, ok, message}`, whether what a pull would install may be installed under "stable = signed releases only": `required` on `stable`; `ok` `true` (the signed latest release), `false` (no signed release names it: `message` is "This update isn't signed, so Domovoi won't install it."), or `null` (nothing to install, or it couldn't be told; the pull checks again). Highlights carry `highlights_source`: `release` (the signed commit's) or `development` (on `main` only, from main's tip, unsigned). |
| `GET /v1/updates/notice` | **Device read** (`X-Device-Token`, Bearer or the dashboard cookie) | — | Since 1.5.0, for Home's "Domovoi 1.5.0 is available": `{available: true, version, highlights, found_by, found_at, updating}`, or `{available: false, updating}`. `updating` is the house's real update state with or without a notice (the version read's `restart_in_progress`): while it is `true`, show "Domovoi is restarting…" (an update and a plain restart look the same here) and no Update button. Each highlight is 8 to 80 Unicode code points (an emoji counts once). Only a newer **signed** release makes one, never a commit on `main`; `found_by` is `auto` (the daily check: an admin's unticking **Check for updates by itself** drops it) or `manual`; the house no longer behind (updated, pulled, another channel) or the release rolled back drops it on the next read; under `never` it is `available: false` (kept, and back with another answer). `highlights` is `[]` or three plain-text strings of 8 to 80 characters; `version` is `X.Y.Z`. No SHA, no channel, no error text. `401` with no credential: an unpaired guest never reads it. |
| `GET /v1/house-check` | **Device read** (`X-Device-Token`, Bearer or the dashboard cookie) | — | Since 1.6.0, "Is my house OK?" (`domovoi/house_check.py`): Home's card, the top of Settings → System → Health, and the voice and typed answer, from what the house already knows (nothing new is collected or stored). `{ok, summary, problems, notes, attention, checks, admin, audience, checked_at}`: `summary` is the one sentence ("Everything looks fine." or "Two things need attention: …"; an update waiting is added as a note, never a problem), `problems` the short phrases it lists, `attention` how many checks need attention, and `checks` `[{key, label, tone, text, at?, fix?, fix_label?}]` in the page's order: `server` (the database answers; a loop-watchdog restart in the last 24 hours, or three or more in a week, needs attention; after that the line is `ok` and says when the last one was. Its `fix` is the freeze details, given to an admin only), `speech`, `disk` (the home disk: 90 % full a warning, 95 % an error), `rooms` (a room is online when any of its satellites is connected), `containers` (the container guard's banner), `update`, `friend_houses` (only while Friend Houses is on: whether its connection runs, and how many friend houses were heard from lately: a note, never a problem) and `backup` ("not set up" until a whole-house backup module registers its status). `tone` is `ok`, `warn`, `err`, `idle` (not checked, not set up) or `info`; a check that can't be read in 5 s is `idle` "couldn't check right now". **Who sees what** follows `home_problems_visibility`: `audience` is `all` for an admin (a live Bearer, the dashboard cookie, or the pre-setup grace: the disk's numbers and the reasons Health keeps for an admin are in its `text`), `open` for everyone else under `everyone` (the plain words), `summary` under `summary` (`checks`, `problems` and `notes` empty; the count only: "Two things need an admin's attention.") and `none` under `admins` (`ok` and `attention` `null`). `401` with no credential. |
| `POST /v1/admin/version/pull` | **Admin, security tier** (`501` before setup); `423` while the container guard's freeze is on | — | `git fetch --no-tags` and the tags on their own (a tag that could not be fetched is `tag_warning` in a successful answer, never a refusal), then the fetched tip's signature is checked, then `git merge --ff-only` to that exact SHA; a dirty/diverged tree returns `pulled: false` + stderr. The answer carries the same `signature` object as `GET /v1/admin/version`; while the allowed-signers file exists, a tip that does not verify answers `pulled: false` with the reason in `error` and the tree does not move (without the file the pull goes ahead and the core logs a warning). A checkout with no upstream branch answers `pulled: false` saying so. Admin-tier: it changes the code on disk that this process and `/v1/satellite-code` serve from. Never restarts the process — that's the separate restart below. A successful pull also returns `prev_sha` and records it in `UPDATE_STATE_DIR/prev_sha`: the SHA the update unit rolls back to before it has a record of its own (the running SHA while an earlier pull is still waiting for its restart, else the pre-pull HEAD). Under `never`: `pulled: false` with the turned-off reason, and no git runs. While a restart or update is under way (`restart_in_progress`): `pulled: false`, "a restart or update is under way; pull again once it has finished", and no git runs (the update unit applies the HEAD it read when it started). Since 1.5.0, on the `stable` channel the tip must be the commit a signed release names (its `DomovoiSetup.manifest.json`, signed with the release key, downloaded as the check does); otherwise `pulled: false`, `unsigned: true`, `error` starting "This update isn't signed, so Domovoi won't install it.", and the tree does not move. On success the manifest and its signature are left as the blob refs `refs/domovoi/release/manifest` and `refs/domovoi/release/manifest-sig`, which the update unit's verifier checks again as root. A stable checkout at code off the release line answers `pulled: false`, `stays: true`. The `main` channel (the development channel) pulls unsigned. |
| `POST /v1/admin/version/dev-notice/dismiss` | **Admin, security tier** (`501` before setup) | — | Since 1.5.0: the one-time "Your house follows development updates, which aren't signed" notice (`dev_channel_notice` in `GET /v1/admin/version`, set once for a checkout that followed `main` before stable took signed releases only) has been read and doesn't come back. Changes nothing else. `{ok: true}`. |
| `POST /v1/admin/version/put-back` | **Admin, security tier** (`501` before setup) | `{"checkout_sha": "<40 or 64 hex>", "installed_sha": "<40 or 64 hex>"}` | Since 1.6.0 (R7F-UPDATE-1): put the program files back to the commit the update unit last applied, after a refused update left the checkout at one it never installed (`files_not_installed` in `GET /v1/admin/version`). The body names both commits the card showed; anything else now changes nothing. The core runs `git reset --keep <installed_sha>` in the checkout, as the service user, under the lock the update unit and the pull share, and logs a warning saying from what to what. Only on this request, never by itself; restarts nothing. `{ok, changed, sha, version, message, error, restart_needed}`: on success `message` is "Put back to 1.5.0." (plus "Restart Domovoi so it runs that version again." when the core was already running the other files, `restart_needed: true`). Refused with `ok: false`, `changed: false` and the reason in `error`, nothing changed: no refusal on record or HEAD already the installed commit; the files moved since the card read them; a restart or update under way; tracked files with local changes, or hidden from `git status` by skip-worktree or assume-unchanged ("Some program files were changed by hand on this server, so Domovoi didn't put anything back …", with up to five paths); the checkout doesn't hold the installed commit; a SHA that isn't one. Not held by the container guard's freeze: it moves the files to the installed version, never to new code. |
| `POST /v1/admin/version/channel` | **Admin, security tier**; `423` while the container guard's freeze is on | `{"channel": "stable"\|"main"}` | Follow that channel from now on: the local branch of that name is made at HEAD and set to track `origin/<channel>`. HEAD never moves and no file changes; the next check says what is new there, and the pull stays its own action. `{ok, changed, channel, error}`; `changed: false` when it already follows that channel. Refused with `ok: false`, nothing changed: another channel name; under `never` (it fetches); while a restart or update is under way; when `DOMOVOI_UPSTREAM_BRANCH` in `/etc/default/domovoi-update` pins other branches (the dashboard can't edit that file); when origin has no such branch (`stable` before the first release); when HEAD is not on that branch's line (a pull could never fast-forward there); when a local branch of that name holds commits nothing else has. `501` before first-run setup. |
| `GET /v1/admin/satellites/approvals` | **Admin read** | — | Satellites waiting for a human (portal onboarding). A request is parked by the satellite's hello: a code it brings must be six ASCII digits, or the four a satellite set up before 2026-09-22 still carries (`error{reason:"approval_code_invalid"}` otherwise, nothing parked); a different device asking for the same room is `approval_conflict` for three minutes after the first one parked, and then replaces it with its own token and code. Returns `room_id`, `has_code`, `mac`, `board`, `sat_type`, `attempts`, timestamps, and (since 1.4.0) `proof` (the device checks the code itself and sent none: see the approve row), `waiting_for_device` (a code was typed for such a request and waits for the device's next visit, ten minutes at most), `code_rejected` (the last code typed for it was not the device's) and `proof_failures`. Neither the pairing token hash nor the code is returned: the operator reads the code off the device. A request nobody has refreshed for 15 minutes (`APPROVAL_EXPIRY_SEC`) is deleted, freeing its room name; a waiting device re-asks far more often. Since 1.5.0 also `satellite_id`, `requested_room` and `requested_room_name` (§3.7a). |
| `GET /v1/admin/satellites/join-problems` | **Admin read** | — | Why room devices could not join lately, for reasons only the server knows (1.3.0, `domovoi/join_problems.py`): `{problems: [{kind, subject, text, count, at}]}`, newest first. `kind` is `addr_refused` (it would not sign its identity for the address a device dialled), `paired_elsewhere`, `no_key`, `name_taken`, `throttled` or `bad_code`; `text` is the plain line Settings → Rooms shows. At most five lines, one per kind and subject (a repeat bumps `count`), each kept a day, in memory (a restart clears them). |
| `POST /v1/admin/satellites/approvals/{room_id}/approve` | **Admin, security tier** | `{code}` | `501` before first-run setup (2026-10-08): approving binds a room to a device for good, so a LAN host cannot park its own satellite on an unclaimed core and approve it. Promote a pending satellite into a real pairing, copying the token hash it presented — approval binds a device, not just a room name. `code` is the six digits the satellite is showing and saying; it is compared in constant time. `400` without a numeric code, `422` when it does not match (the request stays parked), `409` when nothing is pending or the pending row carries no code, `429` after five attempts for that room in five minutes. A wrong code is never `401`/`403`: those two mean the CALLER is not admitted, and the dashboard turns them into the admin-password prompt, so a mistyped digit answered with `403` cost the operator a re-login. For a `proof` request (1.4.0) the core holds no code to compare: the typed code (six digits, `422` otherwise) is kept for ONE exchange with the device on its next visit and the answer is `{approved: false, waiting_for_device: true, room_id}`; the room is bound only if the device confirms the code, and a code it did not confirm shows on the list as `code_rejected`. Since 1.5.0 the body may also carry `room_id` or `new_room_name`: the room the device goes in (§3.7a). |
| `POST /v1/admin/satellites/approvals/{room_id}/reject` | **Admin, security tier** | — | `501` before first-run setup, like approve. Drop a pending request. Not a ban: the device keeps retrying until approved or powered off. |
| `POST /v1/admin/windows/request` | **Admin, security tier** (`501` before setup); `423` while the container guard's freeze is on | `{"on_this_pc": bool}` | A Windows install: ask the tray on the PC for the Windows step (download the target release's `DomovoiSetup.exe`, check its release-key signatures, run it as a silent repair behind one Windows permission prompt). `on_this_pc` (the web sets it from the browser's own address, by the loopback rule below): the tray starts at once; otherwise it shows a notification and a click starts it. `after_linux`: this press updated the Linux side first (the card words a declined prompt by it). A press while a request waits joins it (`joined: true`, the same request): never a second run; a new request forgets the last `result`. `{ok, request: {id, on_this_pc, after_linux, at, claimed, seen_at}, joined, tray: {running, seen_at, version}}` (`tray` is remembered across core restarts, in `tray.json`); `409` with the reason as `detail` when `windows_side.step_needed` is false (not a Windows install, internet `never`, no release, up to date, no signed Setup for that release). |
| `POST /v1/admin/windows/request/cancel` | **Admin, security tier** | — | Withdraw the request. A tray that already started the step carries on. `{ok}`. |
| `GET /v1/windows/update` | **The tray on this PC only**: a loopback TCP peer, on a loopback `Host` (`localhost`, `127.0.0.1`, `[::1]`), that sent no forwarding header (`X-Forwarded-For`, `Forwarded`, `X-Real-IP`, `X-Forwarded-Host`, `X-Forwarded-Proto`, `Via`, `CF-Connecting-IP`, `True-Client-IP`); anything else is `403` `{reason: "not_local"}` | `?tray=<its version>&seen=<request id>` | The tray's poll (every 30 s; `Cache-Control: no-store`): `{schema: 1, windows: {version, build_commit, written_at} \| null, target: {tag, version, commit} \| null, step_needed, why_not, internet, channel, linux: {busy, last_update: {status, started_at, finished_at, error} \| null}, request: {id, on_this_pc, after_linux, at, claimed, seen_at} \| null}`. Records that a tray is there (`windows_side.tray`). `seen` (since 1.2.1): the tray noticed that request and is showing it to whoever is at the PC; the first time is kept as the request's `seen_at` (words on the Version card only: it authorises nothing, and an id that isn't the waiting request's changes nothing). Carries nothing the household tier can't already read about the version, no credential and no secret: every Windows account on the PC shares that loopback (the shared-PC trust boundary, [WINDOWS_HOST.md](WINDOWS_HOST.md#the-trust-boundary-on-a-shared-pc)). |
| `POST /v1/windows/update/claim` | **The tray on this PC only**, as above | `{request_id}` | One tray takes the admin's request before it starts anything: the first caller gets `{ok, claim}` (a token; the claim is a file made with O_EXCL), any other `409 {reason: "claimed"}`, and `404 {reason: "gone"}` when the request is no longer there. The request then reads `claimed: true`, and no other tray acts on it. |
| `POST /v1/windows/update/result` | **The tray on this PC only**, as above | `{request_id, claim, outcome, detail, log, version, kind, after_linux}` | The tray's outcome of a Windows step (or of its own **Update Domovoi**): kept for the Version card as `windows_side.result` (with the request's `after_linux`, or for no request the tray's own). `kind` says what ran, `windows` or `linux`; from a tray that doesn't send it, an `ok` or `nothing_new` for no request with no `version` is taken as `linux` (a Setup run's `ok` always names its release). With a `request_id`, only the tray that claimed it may answer (`claim`, its token; `403` otherwise), which ends the request; only that answer's `no_signed_setup` marks the target release, which is then not offered (`why_not: unsigned_release`). Without one (the tray menu's own run) it is shown and changes nothing else. Only the outcomes listed under `GET /v1/admin/version` are taken (`422` otherwise); `detail` is kept as plain printable text (400 characters), `log` only when it is a Windows path, `version` only when it is a version. `{ok}`. |
| `GET /v1/mac/update` | **The Domovoi app on this Mac only**: the same loopback rule (the app reaches the core through Lima's forward of `127.0.0.1:6370`, which arrives in the VM as loopback; a LAN client arrives through pf with its own address) | `?app=<its version>` | The Mac app's poll, as `GET /v1/windows/update` with the side under `mac` instead of `windows`. On a server that isn't a Mac install: `mac: null`, `step_needed: false`, `why_not: "no_mac_side"`, `request: null`. Only a poll with `app` records that an app is there (the helper's own wait on the update unit polls without it). |
| `POST /v1/mac/update/claim` | **The Domovoi app on this Mac only**, as above | `{request_id}` | As `POST /v1/windows/update/claim`; `409 {reason: "no_mac_side"}` on a server that isn't a Mac install. |
| `POST /v1/mac/update/result` | **The Domovoi app on this Mac only**, as above | `{request_id, claim, outcome, detail, log, version}` | As `POST /v1/windows/update/result`, with `log` kept only when it is a path in Domovoi's own folders on the Mac (`/Library/Logs/Domovoi/...`, `/Library/Application Support/Domovoi/...`); `409 {reason: "no_mac_side"}` on a server that isn't a Mac install. |
| `POST /v1/host/media-changed` | **The host side on this machine only**: a loopback TCP peer that sent no forwarding header, as the tray routes above (`403` `{reason: "not_local"}` otherwise) | `{"paths": [...]}` (at most 256, absolute, as this machine names them: `/srv/media/music/Artist/Album/01.mp3`) | Since 1.4.0. A VM install's media folders are a share from its host, whose own file changes raise no inotify event in the VM; the host side's watcher (FSEvents on a Mac, mac-installer PLAN 4.6) says which paths changed. In the background (`domovoi/host_media.py`, one run at a time, later requests merged into the next): music files that exist are indexed (the upload path's bounded index) and every room's player reads their folders, which also drops removed files; audiobook paths run the audiobook sweep (removed books pruned) and the players' read; podcasts the players' read; pictures, videos and documents nothing (read when their page opens). A library folder itself asks for that whole library, at most once every 5 minutes. Paths outside the library folders (`..`, links out, relative) are refused and counted. `202 {queued, refused, libraries}`; `422` for more than 256 paths. |
| `POST /v1/admin/ai-engine/update` | **Admin, security tier** | — | Start this server's update of its AI engine (Ollama): on Linux and WSL `domovoi-ollama-upgrade.service`, on a Mac install a request the Mac's root helper picks up. `{ok, error, in_progress}`. |
| `GET /v1/mac/ai-engine`, `POST /v1/mac/ai-engine/claim`, `POST /v1/mac/ai-engine/report` | **Loopback only** (the Mac's root helper, `DomovoiHelper serve`; no credential) | `claim`: `{request_id}`; `report`: `{request_id, claim, phase}` or `{…, outcome, reason}` | The Mac side of that update ([LINUX_HOST.md](LINUX_HOST.md), "The AI engine on a Mac host"). |
| `POST /v1/admin/version/restart` | **Admin, security tier**; `423` while the container guard's freeze is on and the restart would load new code (pulled code or a staged plugin upgrade) | — | Load pulled code, or just restart (the dashboard's **Restart Domovoi**, so a hand edit of `domovoi/.env` takes effect). With `domovoi-update.service` installed it starts that unit (back up, sync dependencies, rebuild MPD, migrate, restart, health-check, roll back on failure; with nothing new since the commit it last applied, only stop, start and health-check, with no backup and no migrations); otherwise it bounces `domovoi-core` + `domovoi-web`. Returns `{ok, mode, units, delay_sec, error, in_progress}` **before** the restart fires, so the client can tell "restarting" from "the server broke". One at a time: while a restart or update is already under way (`restart_in_progress` above) it schedules nothing and answers `ok: false, in_progress: true` with the reason in `error`; a client follows the run under way instead of reporting a failure. Needs the sudoers grant for the current `mode` in [LINUX_HOST.md](LINUX_HOST.md); without it returns `ok: false` and the reason rather than prompting, and never falls back from `update` to a plain bounce. |
| `GET /v1/admin/config` | **Admin read (Bearer or cookie)** | `?section=common\|advanced` (optional) | The editable-config registry joined with live values (`{fields, plugin_fields, advanced_available}`). What comes back depends on how the caller authenticated: a **Bearer** reads everything; a **cookie-only** caller gets the `common` section with every credential value replaced by a mask (`masked: true` on the field) and no `advanced` section at all — `?section=advanced` answers `401` for it. Masked settings: `database_url`, `acoustid_api_key`, `letta_token`, `lookup_brave_key` (`config_schema.SECRET_SETTING_NAMES`); plugin secrets arrive pre-masked as before. A plugin row also carries `set_in_environment`, and a number row its `min`, `max` and `step`. **Write-only** settings (`config_schema.WRITE_ONLY_SETTING_NAMES`: `acoustid_api_key`, `lookup_brave_key`) are never read back, not even to a Bearer: an admin (Bearer or cookie) gets the mask with `masked: true`, `write_only: true` and `is_set` (bool); any other caller (the pre-setup grace) gets no row for them. Every row carries `write_only`, and `is_set` (`null` unless write-only). Each field row also carries `choice_labels` (dict or `null`), `needs_internet` (the dashboard greys it under `never`), `needs_internet_choices` (choice values greyed under `never`; none of the core's fields use it now that the Microsoft Edge voices are gone, but a plugin's field may), `internet_profile` (the field follows the internet answer), `follows_internet` (it does right now: the answer is set and nobody set the field by hand) and `set_in_environment` (its key is in the process environment). Every row also carries `step` (int/float fields: how far one arrow press or spinner click moves the number, the field's own or about a twentieth of its range rounded to 1, 2 or 5 × 10ⁿ, never below 1 for a whole number, from `config_schema.effective_step`; `null` for other types; typing is not held to it: any value inside `min`..`max` saves), `widget` (`"slider"` for the everyday sensitivity-style settings, drawn from `min` at the left to `max` at the right; `null` for a plain box) and `slider_labels` (`[left, right]`: what each end does, e.g. `wake.threshold` → `["more sensitive", "fewer false wakes"]`; `null` unless a slider). A client that ignores `widget` shows a number box. The first row is `internet_access` (group `Internet`, choices `always` / `sometimes` / `never`); an installer can detect the feature by finding it. |
| `POST /v1/admin/config/search-test` | **Admin, security tier** | `{"kind": "brave" \| "searxng", "key"?, "url"?}` | Settings → Chat & AI → Search → "Use your own search" → **test**: one search of a fixed word with the typed Brave key or SearXNG address, else the saved one. `{result: works\|refused\|unreachable\|error, detail}`. `409` internet-off under `never` (nothing sent); `422` with nothing to test or a key that isn't one. The key is never echoed, logged or stored here. |
| `POST /v1/admin/config/acoustid-test` | **Admin, security tier** | `{"key": "<typed key>"?}` (at most 256 characters; absent or empty tests the saved `ACOUSTID_API_KEY`) | Settings → Advanced's **test the key**: one AcoustID lookup of a fixed fingerprint with that key, through pyacoustid like the library enricher. `{result, detail, fingerprints}`: `result` is `works`, `refused` (AcoustID refused the key, e.g. a user API key), `unreachable` (no answer about the key: the line, the service, another AcoustID error, in `detail`) or `unavailable` (pyacoustid isn't installed); `fingerprints` says whether this server can fingerprint songs (Chromaprint's `fpcalc`). `409` internet-off (§1.6) under `never`, with nothing sent; `422` when there is no key to test or the typed one isn't a key. The key is never echoed or logged. |
| `POST /v1/admin/config` | **Admin, security tier** | `{"changes": {...}, "plugin": "<slug>"?}` | Validate, persist to `.env` (or the plugin's `~/.domovoi/plugins/<slug>.env`), live-apply `hot`/`reapply` tiers, and report `{applied, restart_required, rejected, normalized, off_unsaved}`. `.env` is written before anything applies; when it can't be, nothing changes and the fields are `rejected` (plus `__persist__`), **except a change toward off, safer or quieter** (`domovoi/off_switches.py`: a feature switch turned off, quiet hours on, internet `never`, drop-in asking more, problems on Home shown to fewer): that applies for this run and is listed in `off_unsaved`, in `applied` and, with a sentence saying it isn't saved, in `rejected`; the core retries the write every 30 s. What is held is also written to `/run/domovoi/held-off.json` and, where the disk allows, beside `.env` and in `~/.domovoi`, and both processes (and the update unit's internet check) read it at start; the sentence says how long it lasts. `POST /v1/admin/version/restart` answers `ok: false` (with `needs_confirm`, overridden by `restart_anyway: true`) while something is unsaved, and never lets an update run past an unsaved internet `never` that is on no record. Restart-tier settings and plugin settings have no such exception. Saving `acoustid_api_key` (write-only: send the key, or `""` to clear it; surrounding whitespace is dropped; anything but letters, digits, `.`, `_`, `-` is `rejected`) applies at once, and lists `library_enricher_enabled` in `restart_required` when song recognition's next boot changes because of it (it follows the internet answer and turns on only with a key or the Shazam add-on; never under `never` or when set by hand). `whisper_device` and `whisper_compute_type` are checked as a pair as the next boot will read them: a write that names a compute type the device can't run (`float16` on `cpu`) is `rejected` together with any device in the same write; a write that only changes the device resets a saved compute type that can't run there to `auto` and says so in `normalized` (`{field: note}`, `{}` when nothing was adjusted). **The internet answer:** `changes.internet_access` takes `always`, `sometimes` or `never`; it is `rejected` ("set in the server's environment (INTERNET_ACCESS); change it there") when `INTERNET_ACCESS` is in the process environment. Saving it re-derives the fields that follow the answer — live ones land in `applied`, restart-tier ones in `restart_required` (plus `internet_access` itself when the change crosses `never`, for `HF_HUB_OFFLINE`) — and starts (`always` / `sometimes`) or stops (`never`) the SearXNG container in the background. **`follow_internet`** (`["<field>", ...]`, at most 16) hands fields back to the answer: each one's `.env` line is commented out (never deleted) and the answer's value applied; the response gains `followed`, and a field outside the profile or pinned in the environment lands in `rejected`. |
| `POST /v1/admin/held-off/dismiss` | **Admin, security tier** | — | Put away the house check's `lost_settings` line (settings switched off, never saved and on no record that lasted a restart): `{dismissed: [names], left: [names]}` (`left`: a mark on a read-only disk stays). |
| `POST /v1/admin/voice-history/delete-all` | **Admin, security tier** (Bearer; the cookie alone is `403`; `501` before setup) | — | Delete all voice history (`domovoi/voice_history.py`): writes a `delete_all` job to `voice_history_jobs` (V030) with everything said until now as its cutoff, starts it in the background and answers `{job}` (`{id, kind, cutoff, requested_at, started_at, finished_at, deleted, error, state}`) at once. It deletes every `conversation_log` and `intents_log` row from before the cutoff, every session idle since before it (and the older exchanges in one still in use), and the satellites' logs kept on the server, in batches like the daily cleanup. A second call while a job waits (not started, or failed and waiting for its retry) moves that job's cutoff up to now and answers it; while one is running it answers a follow-up job (one at most) that runs after it. A restart in the middle finishes it at the next boot (the `voice_history_pruner` worker); a failure keeps its `error` and is retried within the hour. Writes one `[ui] delete all voice history` intents_log row (no speech). |
| `POST /v1/admin/voice-history/announce-forgets` | **Admin** (`require_admin_mutation`; the web's People delete forwards its caller's credentials) | — | Tell plugins now about voice history deletions recorded in `voice_history_forgets` (V079, SDK 1.18): emits `core.voice_history_deleted` `{person_id}` once per row, oldest first, and deletes the rows. No input; idempotent. `{announced}`: how many were emitted. The same drain runs at core start and on the `voice_history_pruner` tick. |
| `GET /v1/admin/internet` | **Admin read (Bearer or cookie)** | — | The Settings → Privacy → Internet page: `{answer, answer_locked, answer_source, choices: [{value, label, summary, detail}], privacy_note, connectivity: {online, reason, target, last_checked_at, last_online_at}, hf_hub_offline, features: [{name, label, value, next_boot_value, answer_values: {always, sometimes, never}, follows, set_by, applies, condition, condition_met}], restart_required, search_helper: {state, detail, at, managed}, network_plugins: [{slug, name, bundled}], warnings: [str]}`. `search_helper.state` is the last start/stop of the search helper (SearXNG) in this process: `unknown` (nothing since the core started), `starting`, `stopping`, `running`, `stopped`, `failed` (with `detail`), `left` (unanswered) or `unmanaged` (`DOMOVOI_MANAGE_SEARXNG=0`); `network_plugins` are the loaded plugins whose manifest sets `permissions.network` (`bundled` ones follow the answer); `warnings` is filled only under `never`: an `OLLAMA_URL` host outside the house, or an Ollama cloud model. `answer_source` is `unset`, `env_file` or `environment` (then `answer_locked` is true); `set_by` is `default`, `answer`, `env_file` or `environment`; `applies` is `live` or `restart`; `condition` names a requirement (song recognition: "needs an AcoustID key or the Shazam add-on") and `condition_met` says whether it holds — the key itself is never sent. |
| `POST /v1/admin/internet/search-helper` | **Admin** | — | Runs the search helper's start/stop for the CURRENT answer in the background (what saving the answer does), for a first start that failed or timed out: `{scheduled, search_helper: {state, detail, at, managed}}`, `scheduled` false while the answer is unset or `DOMOVOI_MANAGE_SEARXNG=0`. Nothing is saved. |
| `GET /v1/admin/friend-houses` | **Device tier** (the household token or an admin Bearer; header only: no cookie, no query token; no pre-setup grace: `501` until an admin exists). Every household phone may use it with existing friends | — | Friend Houses (messages and shared lists with friends’ houses, house to house) at a glance: `{status, detail, fingerprint, onion_ready, pairing_ready, listener_running, firewall, protection, house_name, invite_days, unread, changes, limits: {min_days, max_days, max_open_files}}` (`firewall`: `in_place`, `missing` or `unknown`: whether the installer's rules that keep the Tor container off this server and the home network are in place and were checked in the last five minutes; on a Linux server the Tor container doesn't start while they're missing) (`unread`: unread messages in the house inbox) (`changes`: the last week's new friend houses and lists shared with one, newest first: `[{kind: "friend"|"shared_list"|"apps", friend, list, at}]`, so a change nobody in the house made is seen even when quiet hours held its announcement back). `status` is `off` (the default: nothing runs), `stopped` (on, but nothing to do or the internet answer is "never"; `detail` says which), `starting`, `on`, `unavailable` (a core running natively on Windows) or `error` (`detail` says what failed). `fingerprint` is this house's public fingerprint once its keys exist. `protection` (1.6.0): this house's future-proof state, `{ready, problem, text, action, explainer}`: `problem` `null`, `cant` (the core or the listener failed its ML-KEM start-up check: the house stays classical) `key_missing` (`action`: make a new key; the old key is kept on this machine, outside backups) or `key_unknown` (the key state couldn't be read; no action, read again every few minutes); `explainer` the "What does this mean?" text. No keys or addresses are returned. |
| `PUT /v1/admin/friend-houses/settings` | **Admin, security tier** | `{"house_name"?: "...", "invite_days"?: 1-30}` | The name this house gives itself in friend files (at most 40 bytes; control and bidi characters dropped) and the household's default friend-file length. `400` with a plain message outside 1–30. |
| `GET /v1/admin/friend-houses/invites` | **Admin, security tier** (read) | — | `{invites: [{id, label, created_at, expires_at}]}`: the friend files made here that are still unused. |
| `POST /v1/admin/friend-houses/invites` | **Admin, security tier** | `{"days"?: 1-30, "label"?: "..."}` | Make a friend file: `{id, label, created_at, expires_at, file}`. `file` is `{text, filename, older_houses_cannot_use}` (one line, `domovoi-friend:1:…`, a `.domovoi-friend` name, and true when the file is version 3, which a house before 1.6.0 refuses as "from a newer Domovoi"), or `null` while its pairing address is being set up (usually under a minute, while Tor's next reload is due; a few minutes the first time, while the Tor image is built): fetch it again with the next route. It returns at once either way. At most 10 unused files; `400` beyond that, or when Friend Houses is off or the internet answer is "never". A friend file is a bearer secret: anyone holding it can ask to be a friend, once. |
| `GET /v1/admin/friend-houses/invites/{id}` | **Admin, security tier** (read) | — | The invite and its `file` again, while it is unused (the invite secret is derived from the house key, never stored). `404` once used, cancelled or expired. |
| `DELETE /v1/admin/friend-houses/invites/{id}` | **Admin, security tier** | — | Cancel an unused friend file. `404` when it is already used, cancelled or expired. |
| `POST /v1/admin/friend-houses/preview` | **Admin, security tier** | `{"file": "..."}` | What another house's friend file says, without sending anything: `{name, fingerprint, expired, already_friends, already_asked, blocked}`. `name` is what that house calls itself. `400` with a plain message for anything that isn't a valid, untampered friend file. (A POST so the file never sits in a URL.) |
| `POST /v1/admin/friend-houses/requests` | **Admin, security tier** | `{"file": "...", "name": "..."}` | Import another house's friend file and ask to be friends; `name` is what this household calls them. A friend file from a house before 1.5.0 (pairing version 1) is refused with `400` "Your friend's Domovoi needs updating to add friends. …" (also from `/preview`). Returns `{id, state: "unsent"}` at once; the request is sent over Tor in the background and retried every few minutes until the file expires. |
| `GET /v1/admin/friend-houses/requests` | **Admin, security tier** (read) | — | `{requests: [{id, direction: "in"|"out", state, their_name, name, fingerprint, code, created_at, expires_at, trying, last_error}]}`. In: `waiting` (for an admin here) or `accepted` (still telling them). Out: `unsent` (their house not reached yet; `last_error` says why) or `sent`. `code` is the 6-digit code both houses computed (4 digits for a request made before 1.5.0); comparing it is optional. An outgoing request from an older house's friend file stays `unsent` with `trying: false` and `last_error` saying the other house needs updating. |
| `POST /v1/admin/friend-houses/requests/{id}/accept` | **Admin, security tier** | `{"name": "..."}` | Accept a waiting request: `{friend_id, name}`. The new friend is announced aloud and logged on both houses, and shows "Not verified" until someone compares the codes. |
| `POST /v1/admin/friend-houses/requests/{id}/decline` | **Admin, security tier** | — | Forget a waiting request. The other house is never told. |
| `DELETE /v1/admin/friend-houses/requests/{id}` | **Admin, security tier** | — | Take back a request this house sent, before the other house accepts: `{withdrawn: true}`. The key it gave that house to reach this one is withdrawn. `404` once it was accepted, expired or is an incoming one. |
| `GET /v1/admin/friend-houses/friends` | **Device tier** (the household token or an admin Bearer; header only: no cookie, no query token; no pre-setup grace: `501` until an admin exists). Every household phone may use it with existing friends | — | `{friends: [{id, name, fingerprint, house, alert, code, verified, added_at, online, last_seen_at, protection}]}` (`alert`: see the alert route below). `protection` (1.6.0, future-proof connections; [FRIEND_HOUSES_WIRE.md](FRIEND_HOUSES_WIRE.md)): `null` (nothing to show: the friend's house isn't upgraded, or this house can't do it, which `GET /v1/admin/friend-houses` says once in `protection`), or `{state, label, text, action, ...}` with `state` `protected` (the "Future-proof" badge; `explainer`), `went_back` ("Can't connect safely"; `action` and `confirm` for the allowance below), `override` (an allowance lasts: `from`, `until`, `by`) or `key_changed` (no action: friend them again). Every word comes from the core. `online` is true when this house heard from that one in the last 15 minutes; `last_seen_at` is when it last did (`null`: not reached yet). `quiet_hours`: `null`, or `{rooms, until, read_later}` while quiet hours (see `/api/satellites/{room_id}/quiet-hours`) are on now: `rooms` `all` (every connected room, or the house's hours when none is connected) or `some`; `until` `"HH:MM"` on the house's clock (the first quiet room's end for `all`, the last one's for `some`); `read_later` `true` (a message alert a quiet room held back is said there when that room's quiet hours end, if the message is still unread, the friend's alert is still on and it is under 24 hours old; once per room). |
| `GET /v1/admin/friend-houses/shards` | **Admin, security tier** (read) | — | This house's hidden addresses, for the Friend Houses page's "Advanced" detail (the friends list above is read by the whole household and never carries them): `{shards: [{shard, onion, friends, size}]}`. `onion` is the address Tor runs now (`null` while that one isn't running); `friends` the active friends on it; `size` how many an address holds (64). A house starts with one and makes another only when every earlier one is full. The web page reads it at `GET /api/friend-houses/shards`. |
| `POST /v1/admin/friend-houses/friends/{id}/allow-classical` | **Admin, security tier** | — | "Allow without future-proof protection" for one friend whose house went back to an older Domovoi: its old-style (DFH1) connections work for at most 7 days, or until its next new-style handshake: `{until}`. Logged. `400` for a friend that isn't pinned or whose security key changed. Never resets the friend's pinned key. |
| `DELETE /v1/admin/friend-houses/friends/{id}/allow-classical` | **Admin, security tier** | — | End that allowance now (logged): `{ended: true}`; `404` when none lasts. |
| `GET /v1/admin/friend-houses/friends/{id}/protection-log` | **Admin, security tier** (read) | — | `{log: [{event, by, until, at}]}`, newest first: `allowed`, `ended_expired`, `ended_updated`, `ended_admin`. |
| `POST /v1/admin/friend-houses/protection/new-key` | **Admin, security tier** | — | After this house's future-proof (ML-DSA) key went missing (a restore from a backup made before 1.6.0): make a new one, `{made: true}`. Friends that saw the old key must friend this house again. The key it replaces is kept on this machine (`friend-houses/old-keys/`, never in a backup). `409` unless the key is known to be missing (also while its state couldn't be read: `protection.problem` `key_unknown`). |
| `POST /v1/admin/friend-houses/friends/{id}/verified` | **Admin, security tier** | — | Someone compared the codes (6 digits; 4 for friends made before 1.5.0) and they matched: clears "Not verified". |
| `PATCH /v1/admin/friend-houses/friends/{id}` | **Admin, security tier** | `{"name": "..."}` | Rename a friend house (this household's name for it). |
| `DELETE /v1/admin/friend-houses/friends/{id}` | **Admin, security tier** | — | Remove a friend house: refused from its next connection; Tor's key for it is withdrawn at the next batched reload. |
| `POST /v1/admin/friend-houses/friends/{id}/block` | **Admin, security tier** | `{"keep_messages"?: true, "new_address"?: true}` | Block a friend house: `{blocked, new_address, messages_deleted}`. It is removed, and its house key is refused from then on (no new requests from it, none sent to it). With `new_address` (the default) this house moves to a new Tor address and tells its remaining friends; the house is unreachable for a few minutes while it moves. `keep_messages: false` also deletes the conversation. `404` for an unknown friend. |
| `GET /v1/admin/friend-houses/friends/{id}/apps` | **Admin, security tier** (read) | — | Apps with this friend (SDK 1.19): `{friend_id, apps_on, apps: [{slug, name, allowed, needs_confirm, both_have_it, paused, paused_for_sec, pause_cause}], notices: [{kind, friend_id, friend, slug, app, text, ...}]}` (`name`, `app`: the plugin's display name). `apps` lists every enabled plugin with the `friend_houses` permission (and any still allowed). `needs_confirm`: installed (or upgraded to gain the permission) after the toggle went on, so allowed for nobody until an admin confirms it. `both_have_it`: the friend's last word (same epoch; within 6 hours for a close friend, however old for any other) said it has the plugin too. `pause_cause`: `faults`, `handler`, `restart` (a mail from this friend made Domovoi restart while the plugin handled it) or `versions` (the two houses may run different versions). `notices` `kind`: `paused`, `confirm`, `plugin` (two or more friends paused for one plugin) or `docker`; logged, never spoken. `404` for an unknown friend. |
| `PUT /v1/admin/friend-houses/friends/{id}/apps` | **Admin, security tier** | `{"on": true|false, "apps"?: ["slug", ...]}` | Turn "Apps with this friend" on (with the plugins in `apps`, default every one with the permission; the friend's house will see which of them this house has) or off (every app's queued and stored mail with that friend is deleted, a running handler is cancelled, and the friend is told once that none are open). Turning it on is announced like a new friend (`changes` gains `{kind: "apps"}`). Returns the view above. |
| `PUT /v1/admin/friend-houses/friends/{id}/apps/{slug}` | **Admin, security tier** | `{"allowed": true|false}` | Allow (or confirm, after an install) or revoke one plugin with one friend. Revoking deletes that app's queued and stored mail with the friend. `400` when the toggle is off or the plugin can't use apps with friends; `404` for an unknown friend. |
| `POST /v1/admin/friend-houses/friends/{id}/apps/{slug}/resume` | **Admin, security tier** | — | End a pause of that friend's mail to that plugin; the next pause starts at an hour again, and the friend is told so it doesn't wait out the old pause. Returns the view above. |
| `GET /v1/admin/friend-houses/apps/notices` | **Admin, security tier** (read) | — | Every notice about apps with friends, for the Friend Houses page's admin zone and an admin's Home (1.5.0): `{notices: [{kind, friend_id, friend, slug, app, text, cause?, paused_for_sec?}]}`. `kind`: `paused` (one friend's mail to one plugin; `cause` `faults`, `handler`, `restart` or `versions`, and `text` says which in plain words), `confirm` (a plugin installed or upgraded with the permission waits for an admin to allow it with that friend), `plugin` (two or more friends paused for one plugin: "it may need an update") or `docker` (the decoder containers' host had a problem; no friend was charged). Logged, never spoken. |
| `GET /v1/admin/friend-houses/blocked` | **Admin, security tier** (read) | — | `{blocked: [{house, name, fingerprint, blocked_at}]}`: the blocked houses. |
| `DELETE /v1/admin/friend-houses/blocked/{house}` | **Admin, security tier** | — | Unblock a house (house key in hex): `{unblocked: true}`. It isn't a friend again; it can ask with a new friend file. `404` when it isn't blocked. |
| `GET /v1/admin/friend-houses/direct` | **Admin, security tier** (read) | — | Faster direct connections between friend houses ("fast transfer", 1.6.0): `{available, unavailable, internet_off, settings: {enabled, data_use_accepted, monthly_cap_gb, port, upnp, forward, punch, no_outside_lookups, stun: [{host, port}], stun_is_builtin, limits: {file_gb, share_gb, share_items, friend_in_day_gb, house_in_day_gb, house_out_day_gb, mbit}}, builtin_stun, limit_defaults, helper: {running, problem}, this_house: {router, mapping_ok, nat, carrier_nat, two_routers, ipv6, stun: [{name, ok}], at} \| null, usage_today: {in, out}, friends: [{id, name, enabled, consent, peer \| null, needs_update, last: {outcome, text, at} \| null, live}]}`. `available` false with `unavailable` a sentence on a Mac house ("Fast transfer isn't available on a Mac house yet."), when this version of Domovoi pins no helper files yet ("Fast transfer isn't available yet: this house doesn't have the helper."), or while Friend Houses is off. Pinned helper files that aren't on the server yet are downloaded from its release when fast transfer is on; while that fails, `helper.problem` is `not_installed`. `peer` is what the friend's house said in its last `STATUS`: `{on, consent, router, mapping_works, forward, ipv6, helper_up, not_available, carrier_nat, two_routers, at}`. **No internet address appears here.** |
| `PUT /v1/admin/friend-houses/direct/settings` | **Admin, security tier** | Any of `{"enabled", "accept_data_use", "monthly_cap_gb", "port", "upnp", "forward", "punch", "no_outside_lookups", "stun", "limits"}` | Change the house's fast-transfer settings; answers the view above. `enabled: true` needs `accept_data_use: true` now or before (`400` in plain words otherwise); `accept_data_use: false` turns it off. `port` 1024-65535, not 6369 or 6370. `stun`: a list of at most 8 `{host, port}` (names, not addresses), or `null` for the built-in list. `limits`: whole numbers in range (`mbit` may be `null`). Anything else is `400 That request wasn't understood.` |
| `PUT /v1/admin/friend-houses/direct/friends/{id}` | **Admin, security tier** | `{"enabled"?: bool, "consent"?: bool}` | Fast transfer with one friend, and whether that friend's house may see this house's internet address (both houses must agree before any address is sent). Turning either off ends a live attempt at once. `404` for no such friend. Answers the view above. |
| `POST /v1/admin/friend-houses/direct/test` | **Admin, security tier** | — | Test this house alone: `{ok, checks: [{id, ok: true\|false\|null, text}], addresses: {lan, ipv6, router_external, outside_saw, port} \| null}`. Checks the helper, the port, the router (UPnP or NAT-PMP; the port is opened only while the test runs), outside lookups, the router's behaviour, IPv6. `addresses` is for the screen only: never stored or logged. |
| `POST /v1/admin/friend-houses/direct/friends/{id}/test` | **Admin, security tier** | — | Test with a friend's house (both online over Tor): a full attempt, each step in order (dial back, dial, the direct punch) until one works, then 4 MB each way. `{ok, text, steps: [{step, ok, text}], speed?: {bytes_each_way, ms, mbit, rtt_ms, tor_rtt_ms}, pq_protected?, reason?, hint?}`; `pq_protected` (on success) is true only when this attempt's direct stream had the post-quantum secret mixed in and both halves of it travelled over hybrid (`DFH2`) Friend Houses sessions; `text` is a plain sentence, `reason` a code (`off_here`, `no_consent`, `version`, `no_packets`, ...). Takes up to a few minutes. |
| `GET /v1/admin/friend-houses/shares?dir=&friend_id=&cursor=` | **Household read** (`require_device_read`; guests 401) | — | Photos between friend houses (1.6.0): `{shares: [{id, direction, purpose, friend_id, friend_name, album, album_name, album_id, person, sender_name, state, reason, item_count, items_done, total_bytes, bytes_done, note, resize, left_out, held, text, live, new, data_cap_line?, can_cancel, can_answer?, can_approve?, needs_sender_ok?, sender_question?, default_album_name?, created_at, updated_at, finished_at, expires_at}], next_cursor, can_accept, admin}`. `text` is the plain sentence to show; the apps don't map codes. `new`: arrived and not seen yet. `data_cap_line` (offers whose size is exact, only when the household entered a monthly cap): "This uses about 6% of what's left this month.", from the cap and what fast transfer really moved this month. States: offered, waiting, checking, accepted, moving, paused, done, declined, cancelled, expired, failed. Web: `GET /api/friend-houses/shares`. |
| `GET /v1/admin/friend-houses/shares/available` | **Household read** | — | `{can_share, friends: [{id, name, ready, why, connect_note}], can_accept, admin}`: whether this phone or browser may share at all (the controls are hidden otherwise). Web: `GET /api/friend-houses/shares/available`. |
| `GET /v1/admin/friend-houses/shares/events` | **Household read** | — | `{events: [{kind: "share_offer"\|"share_arrived", id, friend_id, friend_name, sender_name, count, album, at, text}], unread: {offers, arrived, total}}`: offers waiting here and arrivals nobody has looked at, for the phones' Friend Houses alerts and the pages. Never a note, a file name or a photo. Web: `GET /api/friend-houses/shares/events`. |
| `POST /v1/admin/friend-houses/shares/seen` | **Device tier** | `{ids?: [share id]}` | These arrivals were seen (all when `ids` is left out): they leave the events and the count. A shared screen clears nothing. Web: `POST /api/friend-houses/shares/seen`. |
| `GET /v1/admin/friend-houses/shares/{id}` | **Household read** | — | One share as above, plus `items: [{index, name, type, size, state, taken_at, flag, flag_text}]`. A files share (P3) also has `flags` (the lines to show, once each), and while it waits here `free_after` ("Free here after it arrives: …"); its list row has `saved_to` ("Saved to: Documents → From <friend>") and `checks` ("Domovoi checks the size and the type, not what's inside. <person> is responsible for what they send."). |
| `POST /v1/admin/friend-houses/shares/{id}/accept` | **Device tier** (`require_device_after_setup`) | `{album_name?, private?, allow_sender?}` | A linked adult or an admin (`403` for a child, a shared screen or an unlinked browser). The first share from a new sender needs `allow_sender: true` from an admin (`409` with `code: "sender"` otherwise). `private` needs a linked person. `409 disk_full` when the free space would drop under 5% or 10 GB. Answers `{id, state, album_id, already_here}`. |
| `POST /v1/admin/friend-houses/shares/{id}/decline` · `/later` | **Device tier** | — | The same people as accept. Decline keeps nothing and tells the friend. |
| `POST /v1/admin/friend-houses/shares/{id}/cancel` · `/retry` | **Device tier** | — | Out: the person who sent it or an admin; in: anyone who may accept. |
| `POST /v1/admin/friend-houses/shares/{id}/approve` | **Admin, security tier** | — | An adult checked the photos of children in an outgoing share (owner question 2). |
| `GET`, `PUT /v1/admin/friend-houses/shares/settings` | **Admin, security tier** | `{who_may_share: "people"\|"admins", resize_default, strip_location_in_files}` | House-wide share settings. |
| `GET /v1/admin/friend-houses/shares/senders` · `DELETE …/senders/{friend_id}/{handle}` | **Admin, security tier** | — | The people at friend houses allowed to send here. |
| `GET`, `PUT /v1/admin/friend-houses/direct/friends/{id}/sharing` | **Admin, security tier** (`GET`: admin read) | `{auto_accept_gb, ask_each_batch}` | Per friend: "Ask before each new batch of photos in a followed album" (off: batches flow); accept files without asking up to `auto_accept_gb` GB a share (`null`: off, the default; never for a program, a locked zip, a zip inside a zip, an old Office file, or a sender not allowed yet). Web: the same paths under `/api/friend-houses/`. |
| `POST /v1/admin/friend-houses/files/preview` | **Device tier** | `{items: [{library_id, path}] (≤ 500), friend_id?}` | Files ⋮ "Send to a friend" (P3), the sheet: `{items: [{library_id, path, name, folder, label, size, flag, flag_text, location}], count, total_bytes, total_text, left_out: [sentence], received, secrets, flags, data_cap_line, responsible, repass, notice, note_max, friends}`. Every Files tab counts (removable drives and plugin folders included); paths go through the Files rules (`404` for a missing or secret-shaped path, `422` for a whole library). A folder is one item (`<folder>.zip`); its links, secret-shaped names and files received from a friend are left out and counted. `location`: "Location removed" (JPEG, PNG, WebP while the house setting is on) or "Keeps its location" (HEIC, RAW, video, or the setting off). Web: `POST /api/files/send-preview`. |
| `POST /v1/admin/friend-houses/files/send` | **Device tier** | `{friend_id, items: [{library_id, path}] (≤ 500), note? (≤ 200), accept_notice?}` | A linked adult or an admin (owner question 3; `403` otherwise). Files marked as received are left out and counted; only those is `409 received_item`. `409` with `code: "notice"` until the person ticks the responsibility notice; `413 too_many` when the item list doesn't fit one offer ("Too many files at once. Send fewer, or put them in a folder (it goes as one zip)."), `413 too_big` past the share limits. `200 {id, count, left_out, total_bytes}`; the offer goes once the items are in the outbox. Web: `POST /api/files/send-to-friend` (with `X-Requested-With`; `404` while Friend Houses, fast transfer or a ready friend is missing, or this person may not send). |
| `POST /v1/admin/friend-houses/photos/preview` | **Device tier** | `{album_id}` or `{item_ids}`, `friend_id?` | The share sheet: `{count, left_out: [sentence], received, heic, children, children_line, unchecked, unchecked_line, estimate_bytes: {smaller, full}, what_leaves, responsible, repass, notice, friends}`. Web: `POST /api/photos/share-preview`. |
| `POST /v1/admin/friend-houses/photos/albums/{id}/share` | **Device tier** | `{friend_id, resize?, accept_notice?}` | Share an album, kept in step one way. The album's maker or an admin (a private album only its owner; `404` if not visible); never an album that follows a friend's. `409` with `code: "notice"` until the person ticks the responsibility notice; `409 received_item` when it holds only received photos. Web: `POST /api/photos/albums/{id}/share`. |
| `DELETE /v1/admin/friend-houses/photos/albums/{id}/share/{friend_id}` | **Device tier** | — | Stop sharing; their copy stays as an ordinary album. Web: `DELETE /api/photos/albums/{id}/share/{friend_id}`. |
| `POST /v1/admin/friend-houses/photos/albums/{id}/stop-following` | **Device tier** | — | The person who accepted it, or an admin. Web: `POST /api/photos/albums/{id}/stop-following`. |
| `POST /v1/admin/friend-houses/photos/send-to-friend` | **Device tier** | `{friend_id, item_ids (≤ 500), resize?, accept_notice?}` | One-off photos; received photos are left out and counted; only received photos is `409 received_item`. Web: `POST /api/photos/send-to-friend`. |
| `POST /v1/admin/friend-houses/photos/items/{id}/make-own-copy` | **Device tier** | — | A linked person, on a received photo only (`409` otherwise): a copy in their Pictures with no received mark. Web: `POST /api/photos/items/{id}/make-own-copy`. |
| `PUT /v1/admin/friend-houses/friends/{id}/alert` | **Admin, security tier** | `{"alert": "inbox"|"sender"|"read"}` | What a new message from this friend does, least intrusive first: `inbox` (only the inbox: the default after accepting), `sender` (the rooms hear "A message from <name>."), `read` (the rooms hear the name and the message, with wake words taken out and long texts cut at 400 characters). Rooms in quiet hours stay quiet; one friend's announcements are at least a minute apart. |
| `GET /v1/admin/friend-houses/conversations` | **Device tier** (the household token or an admin Bearer; header only: no cookie, no query token; no pre-setup grace: `501` until an admin exists). Every household phone may use it with existing friends | — | The house inbox (one for the whole house): `{conversations: [{house, name, friend_id, unread, last_id, not_delivered}], unread}`. `friend_id` is `null` for a house that is no longer a friend; its messages are kept until deleted. |
| `GET /v1/admin/friend-houses/unread` | **Device tier** (as the inbox above) | — | `{unread, shares}`: how many inbox messages are unread and (1.6.0) how many shares wait for an answer or arrived unseen, nothing else. The dashboard's Home reads it (as `GET /api/friend-houses/unread`) for its "needs attention" row. |
| `GET /v1/admin/friend-houses/conversations/{house}` | **Device tier** (the household token or an admin Bearer; header only: no cookie, no query token; no pre-setup grace: `501` until an admin exists). Every household phone may use it with existing friends | `?before=<id>&limit=50` | One conversation, oldest first: `{messages: [{id, direction, body, state, sent_at, created_at, delivered_at, last_error, held}]}`. `last_error` is outgoing only (`null` on an incoming one). `held`: `"quiet_hours"` on an incoming message whose alert (say who it's from / read aloud) no room said when it came, because quiet hours held it back, else `null`. `read_out_at`: when a held message was first said after quiet hours (ISO time), else `null`. `state`: in `unread`/`read`; out `queued` (waiting; `last_error` says why), `sent` (the friend stored it) or `failed` (not delivered in 7 days, or the house was removed or blocked first). `sent_at` is the sender's clock, for display only. `house` is the friend's house key in hex. |
| `POST /v1/admin/friend-houses/conversations/{house}/read` | **Device tier** (the household token or an admin Bearer; header only: no cookie, no query token; no pre-setup grace: `501` until an admin exists). Every household phone may use it with existing friends | — | Mark that conversation read: `{marked}`. |
| `GET /v1/admin/friend-houses/conversations/{house}/export` | **Admin, security tier** (read) | — | Every message with that house as JSON (`format: domovoi-friend-houses-export-v1`), each with its signed envelope (hex) and whether the signature checks against the sender's house key. |
| `DELETE /v1/admin/friend-houses/conversations/{house}` | **Admin, security tier** | — | Delete every message with that house: `{deleted}`. Can't be undone. |
| `POST /v1/admin/friend-houses/messages` | **Device tier** (the household token or an admin Bearer; header only: no cookie, no query token; no pre-setup grace: `501` until an admin exists). Every household phone may use it with existing friends | `{"friend_id": "...", "text": "..."}` | Send a message (1–2,000 characters): `{id, state: "queued", created_at}`. It is signed, queued and sent at once; if the friend is offline it is retried every few minutes and as soon as that house says it's back online, for up to 7 days. `400` when the house isn't a friend, the text is empty or too long, or 200 messages are already waiting for it. |
| `GET /v1/admin/friend-houses/shared-lists` | **Device tier** (the household token or an admin Bearer; header only: no cookie, no query token; no pre-setup grace: `501` until an admin exists). Every household phone may use it with existing friends | — | Lists shared with friend houses: `{shared_lists: [{id, state, origin, title, list_id, list_name, friend, friend_id, created_at, waiting_to_send}]}`. `state` is `active` or `invited` (a friend shared a list and nobody here has accepted it yet); stopped shares aren't listed. `origin` is `us` (our list) or `them`. `title` is what the sharing house called it; `list_id` and `list_name` are the list here (`null` while invited). `waiting_to_send` counts our changes not delivered yet. |
| `POST /v1/admin/friend-houses/shared-lists` | **Admin, security tier** | `{"list_id": 7, "friend_id": "..."}` | Share one of this household's lists with a friend house: `{id, state}`. Its items go across; from then on, items added, edited, ticked off or removed in either house show up in both, usually within a minute. Each house keeps its own copy under its own name. `400` when the list is already shared, gone, or the house isn't a friend. |
| `POST /v1/admin/friend-houses/shared-lists/{id}/accept` | **Device tier** (the household token or an admin Bearer; header only: no cookie, no query token; no pre-setup grace: `501` until an admin exists). Anyone in the household may use it with existing friends (since 1.4.1) | `{"name"?: "..."}` | Accept a list a friend shared: it becomes a new list here, named as they named it unless `name` says otherwise: `{list_id, name}`. `400` when that name is taken here. Items a friend adds have wake words taken out and are at most 200 characters. |
| `POST /v1/admin/friend-houses/shared-lists/{id}/decline` | **Device tier** (the household token or an admin Bearer; header only: no cookie, no query token; no pre-setup grace: `501` until an admin exists). Anyone in the household may use it with existing friends (since 1.4.1) | — | Forget a list a friend offered. The friend isn't told. |
| `DELETE /v1/admin/friend-houses/shared-lists/{id}` | **Device tier** (the household token or an admin Bearer; header only: no cookie, no query token; no pre-setup grace: `501` until an admin exists). Anyone in the household may use it with existing friends (since 1.4.1) | — | Stop sharing. Both houses keep their own copy as an ordinary list; the friend is told sharing stopped. Deleting the shared list here, or removing the friend, stops it too. |
| `GET /v1/admin/device-token` | **Admin, security tier** (read: Bearer only; the cookie alone is `403`) | — | `{token, header}` — the household device token (`header` is `X-Device-Token`). Opaque: a generated one is an eight-word hyphenated phrase, a chosen one is any printable ASCII. `501` before setup. |
| `POST /v1/admin/device-token` | **Admin, security tier** | `{"token": "..."}` | Replace the household token with one an admin chose: printable ASCII 0x20–0x7E, 12 to 128 characters, stored verbatim with the outer whitespace trimmed. Returns `{token, header, rotated: true}` — setting IS a rotation. `400` with a message a person can act on (`at least 12 characters`, `at most 128 characters`, `letters, digits, punctuation and spaces only — …`) and the row unchanged; the rejected value is never echoed back. `501` before setup. **Restart both processes before setting one:** core and web share this row, and a process still running a build from before the two-form match canonicalises the presented candidate first, so it refuses every device-tier call until it is restarted. A generated phrase is canonical and is accepted by either build, which is why rotating is the way back. |
| `POST /v1/admin/device-token/rotate` | **Admin, security tier** | — | Mint a replacement household token in the eight-word phrase format: `{token, header, rotated: true}`. The previous token is refused from now on; `~/.domovoi/device-token.txt` is rewritten. Every household client has to be re-enrolled. This is also the way back from a chosen token. |
| `POST /v1/admin/chat-tool` | **Chat callback** | `{tool, args}` + `X-Chat-Callback` | Execute a chat-mode tool call on behalf of the chat agent's sandboxed proxy tools. The header must carry this boot's callback secret, which the generated tool source embeds — `401` otherwise. Degrades to an apology string rather than 500ing; returns `{"text": "..."}`. Regenerate the tools after a core restart (`POST /v1/admin/chat/resync`). |
| `POST /v1/admin/chat/resync` | **Admin (Bearer)** | — | Rebuild the chat tool surface and re-attach it to every chat agent. The install/enable/disable pipeline runs this automatically; this is the manual trigger. |
| `GET /v1/admin/hardware` | **Device read** | — | Host hardware snapshot for the Models page: `{gpus, cpu, ram, disk, stt}`; each field degrades to empty/null independently. `stt` is what speech recognition loaded at boot: `{state, configured: {model, device, compute_type, compute_type_resolved}, loaded: {model, device, compute_type} \| null, fallback_reason, error}` — `state` as in `/v1/health`; the Models page shows a banner for `fallback` and `unavailable`. |
| `GET /v1/admin/memory` | **Admin read** | — | Where the server's memory goes (`domovoi/host_memory.py`), cached 15 s. On Linux (the Windows installer's WSL distro included): `{available: true, host: "linux"\|"wsl", checked_at, total_bytes, programs_bytes, cache_bytes, shared_bytes, free_bytes, available_bytes, swap_total_bytes, swap_used_bytes, breakdown, missing}`. `programs_bytes` is `MemTotal − MemAvailable`; `cache_bytes` is `Cached + Buffers − Shmem` from `/proc/meminfo`. `breakdown` is `[{kind, name, label, bytes, count?}]`, largest first: `service` (the Domovoi units and `ollama.service`, `systemctl show -p MemoryCurrent`), `container` (`docker stats --no-stream`, with a plain label: the container guard's, else "music player for <room>", "database", "web search helper", "wake-word trainer", "other container") and `process` (the five largest other process names over 20 MB, grouped by name with `count`, leaving out processes in a container or one of those units). A process is named by its kernel `comm` only, never its command line. Each source has its own time limit (systemctl 5 s, docker 10 s, the process scan 2 s); one that fails or runs out is left out and listed in `missing` as `{source: "services"\|"containers"\|"processes", why}`. Any other host: `{available: false, host, checked_at, why: "not available on this system"}`. Since 1.1.0 also `cache_trim`: what the root-owned file-cache trim (`scripts/linux/cache-trim.py`, every 2 minutes) found at its last run, `{enabled, why_enabled: "wsl"\|"not-wsl"\|"operator", limit_bytes, action: "off"\|"skip"\|"under"\|"trim"\|"failed", checked_at, last_trim: {at, freed_bytes}\|null}`, or `null` where it has never run. |
| `GET /v1/admin/memory-use` | **Admin read** | — | Memory use (1.6.0, `domovoi/smart_memory.py`; Settings → System → Health → Memory use). `{mode: "smart"\|"always_ready"\|"lowest", choices, learned, hours_text, hours: [hour of week 0-167], history_days, min_history_days: 14, ready_now, keep_alive: {tool, qa}, training_borrowing, router_on_gpu, numbers, smaller_model, ceiling_offer}`. `hours` are the household's talking hours (an hour of the week with voice turns in at least 2 of the last 4 weeks; `learned` false: fewer than 14 days of voice history, and the default hours outside the quiet hours are used). They say when people are home, so this route is admins only, and nothing else carries them (not the snapshot, plugins, phones or other houses). `keep_alive` is what a voice or typed turn would send each voice model now. `numbers`: `{available, in_use_bytes, up_to_bytes, ceiling: "windows"\|"system", pending_gb, models_bytes, cache_bytes, rest_bytes}`: "using X GB now, up to Y GB", X being MemTotal − MemFree (file cache included, the tray's and Task Manager's figure), Y what the system runs on now (its MemTotal: on Windows the `.wslconfig` cap the VM started with), `pending_gb` a saved Windows limit that applies after the next restart (else null); `models_bytes` counts each loaded model's `size − size_vram` (what sits in this memory). `router_on_gpu`: whether Ollama reports the tool router in a graphics card's memory (`size_vram`); in Smart a processor-only host keeps its router loaded. `smaller_model`: `{model, in_use, installed, download_gb, internet_off}` (Lowest memory's offer: the page asks, naming the size, before it calls `POST /api/models/pull`; nothing downloads on its own). `ceiling_offer`: `{available, gb: 10, current_gb, processors, training_gb}` (Lowest memory's Windows ceiling, sent through `POST /v1/admin/host-limits`, applied when Domovoi's Linux system next starts). The choice is saved through `POST /v1/admin/config` (`memory_use`, admin security). |
| `GET /v1/admin/host-limits` | **Admin read** | — | How much of the PC Domovoi may use, on the Windows install (`domovoi/host_limits.py`; DomovoiHost reports the PC into `/var/lib/domovoi-windows/limits.json`, believed only while root's alone). `{available: true, ram_gb, logical_processors, memory_gb: {min, max, default, chosen, in_file}, processors: {min, max, default, chosen, in_file}, running: {memory_gb, processors}, pending, waiting_for_host, requested, request: "none"\|"ok"\|"clamped"\|"invalid", request_problem, restart: "none"\|"waiting"\|"busy"\|"done"\|"failed", reported_at, chosen_from: "dashboard"\|"windows"\|null, warn_below_gb: 16, training_gb: 24}`. `chosen` null: automatic (the installer's value, `default`). `chosen_from` "windows": the memory limit was last set on Windows (Setup's memory page or the tray icon's **Memory** item, `windows/common/MemoryShare.cs`); `requested` is then null, and this core's older request no longer counts (DomovoiHost takes a request again only once it is newer than that choice). `pending`: the VM still runs on other limits than `.wslconfig` says (from its own MemTotal and processor count). Anywhere else `{available: false, why}`. |
| `POST /v1/admin/host-limits` | **Admin** | `{memory_gb: int\|null, processors: int\|null, restart_now: bool}` | Ask DomovoiHost for "Domovoi may use up to N GB / N processor cores" (null: automatic). Writes `~/.domovoi/hardware_limits/request.json` (0600), which DomovoiHost reads as the service user within 30 s, validates and clamps again, and puts into `.wslconfig` (`memory=`, `processors=`). Applies when the VM next starts; `restart_now` adds a fresh restart id, for which DomovoiHost restarts Domovoi's Linux system once (offline a couple of minutes). `400` outside this PC's bounds (8 GB to RAM − 4, 2 cores to all) or off the Windows install; `409` for `restart_now` while an update or Restart of Domovoi runs (DomovoiHost waits for one too: `restart: "busy"`). `waiting_for_host` clears once DomovoiHost's report names the request's `at` (it read it, clamped or not); a restart id the VM no longer needs is taken back out of the request. Returns the read above. |
| `GET /v1/admin/media-folders` | **Admin read** | — | Where each media folder really is (`domovoi/media_folders.py`): `{host_kind: "linux"\|"windows", place, root, source: "report"\|"fstab"\|null, kinds: [{kind, label, field, linux_path, location, where: "server"\|"host"\|"internal", editable, exists, readable, connected}], open: {available, why, last: {id, outcome, detail, at}\|null}, change: {available, why, state, problem, requested_root, previous_root, waiting_for_host}, default_root}`. On the Windows install `location` is the Windows folder from DomovoiHost's report (`/var/lib/domovoi-windows/media.json`, believed only while root's alone), or, from a DomovoiHost before it, the Domovoi block of `/etc/fstab` (then no open or move); `where: "internal"` is a folder inside Domovoi's own Linux system (podcasts). On a Linux server `location` is the path itself. |
| `POST /v1/admin/media-folders/open` | **Admin** | `{kind}` | Ask the tray on the Domovoi PC to open that kind's folder in File Explorer: writes `~/.domovoi/media_folders/open.json` (`{v, id, kind, at}`: a kind, never a path; dropped after 60 s). `400` with the reason on a Linux server, with a Windows side from before it, with no tray running, or for a kind that has no Windows folder; `403` unless the caller is on the Domovoi PC (a loopback peer on a loopback `Host` whose `X-Forwarded-For`, if any, is loopback too, with no other forwarding header: `local_peer.relayed_from_this_pc`). `{ok, id}`. |
| `POST /v1/admin/media-folders/location` | **Admin (security tier)** | `{root}` | Move the media root to another folder on the Domovoi PC: writes `~/.domovoi/media_folders/request.json` (`{v, root, id, at}`, 0600), which DomovoiHost reads as the service user within 30 s, checks on Windows (local NTFS drive, no system or profile folder, no link, writable by Domovoi's account), makes the six folders in, points the distro's mounts at, and restarts Domovoi's Linux system for (at most one restart per 10 minutes with the limits' restarts; never during an update). Files are not moved. `400` for a path of the wrong shape, the root it already has, a move under way, or off the Windows install; `409` while an update or Restart of Domovoi runs. Returns the read above. |
| `POST /v1/admin/media-folders/location/cancel` | **Admin (security tier)** | — | Withdraw a move DomovoiHost hasn't started on; `409` once it has. |
| `GET /v1/lan-name` | **Device read** | — | The server's name on the home network (`domovoi/lan_name/`; Settings → System → Advanced, under Admin): `{requested, claimed, fqdn, state, taken, error, enabled, host_kind, addresses, hint, help}`. `state`: `announced`, `held` (this machine's own name service, Avahi or Windows, answers to it with the server's LAN address; looked at again every minute), `public` (the Windows install on a network Windows marks Public: nothing announced), `checking` (being probed, or the Windows host hasn't read the request yet), `taken` (a typed name another device holds: `claimed` is the name kept, or null), `off`, `no_lan` (no private address on the default-route adapter), `failed` (UDP 5353 can't be opened) or `no_host` (nothing on this machine announces: a development box, or a DomovoiHost from before the feature). `taken` names what was found held by another device (`domovoi` when the default moved to `domovoi2`). Linux: the core's own responder; the Windows install: DomovoiHost's report `/var/lib/domovoi-windows/lan_name.json`, believed only while root's alone. |
| `PUT /v1/lan-name` | **Admin** | `{name?: str, enabled?: bool}` | Change the name (`kitchen` or `kitchen.local`: 1-63 letters, digits and hyphens, no hyphen at either end, not `localhost`) or turn it off. Saved to `.env` (`LAN_NAME`, `LAN_NAME_ENABLED`); on Linux the responder probes it at once, on the Windows install the core writes `~/.domovoi/lan_name/request.json` (`{v: 1, id, name, enabled, at}`, 0600), which DomovoiHost reads within 5 s. `202` with the read above (usually `checking`); `400` with the reason for a name that can't be one. A typed name another device holds is never changed or suffixed: `taken`, and the previous name stays. |
| `GET /v1/windows/media/open` | Loopback only | — | The tray's poll: `{request: {id, kind, at}\|null}`. `403 not_local` to anyone but a loopback peer with no forwarding header. |
| `POST /v1/windows/media/open/claim` | Loopback only | `{request_id}` | One tray takes the request: `{ok, claim}` (a token its result must carry; only its hash is kept); `409 claimed` for another, `404 gone`. |
| `POST /v1/windows/media/open/result` | Loopback only | `{request_id, claim, outcome: "opened"\|"missing"\|"refused"\|"failed", detail}` | How the claimed open went, for the page; `403` without the claim's token. |

### 2.6a Admin: the container guard

The guard runs in the core and is the only writer of `container_incidents`
(V024); docs/CONTAINER_GUARD.md says what it watches and why. The web
dashboard reads the incidents itself and proxies these.

| Method & path | Auth | Request | Response / purpose |
|---|---|---|---|
| `GET /v1/admin/containers` | **Admin read** (Bearer or cookie) | — | `{guard, incidents_readable, freeze_operations, mpd_rebuild, incidents, banner, frozen, attention}`. `mpd_rebuild`: `{available, why}`, whether the music player image can be rebuilt from the dashboard (not with internet access turned off) and why not. `guard` is the last check: `{state: ok\|holding\|docker_unreachable\|docker_missing\|disabled\|starting, checked_at, interval_sec, hold, holds, database_ok, docker: {ok, error, cli_missing}, compose_project, watched: [{name, owner, role, label, state, required, image, image_id, pin: digest\|id\|repository\|tag\|none, allow, hold, observed: {status, health, image, image_id, restart_count}}], held, unrecognized, unwatched_plugins, failing_resolvers: [{slug, container, for_sec}], mpd_image, pending: [{key, class, kind, container, seen, for_sec}], findings, last_opened, last_resolved}`. `failing_resolvers` are plugin containers whose resolver has kept raising past 30 minutes (not watched until it answers); `mpd_image` says how this start placed the music player image (adopted after the installer's or the update unit's rebuild, adopted unverified, or reported), `null` when nothing changed. `incidents` are the open ones and those resolved in the last 24 h, open first, at most 50 rows, in full (§3.9a's admin view). |
| `POST /v1/admin/containers/check` | **Admin (Bearer)** | — | Run a check now: `{guard}`. The debounce still applies — one check never opens an incident by itself. |
| `POST /v1/admin/containers/mpd-image/rebuild` | **Admin, security tier** (`501` before setup) | — | Rebuild the music player image now, exactly as the core builds it when it is missing; it becomes the image the guard expects (baseline source `core-build`), and every room's player on another image is removed and created again on it with its data volume (what it plays stops; playlists and queues stay). Waits for the build (seconds with Docker's build cache, a minute or so without). `{image_id, baseline, rooms: [{room, recreated, error}], guard}`. `409` while one is running or an update or restart is under way, `503` when it can't run (internet access turned off, no `MPD_IMAGE_TAG`) or the build failed. Every room is held for the guard from before the build until the last one is done. A tamper incident stays open until it is cleared. |
| `POST /v1/admin/containers/incidents/{id}/acknowledge` | **Admin (Bearer)** | — | Acknowledge an open **failure**: the banner hides it until something new happens; it still resolves by itself. `{incident}`. `409` for a tamper incident ("review it, then clear it") or a resolved one, `404` for none. Recorded as `admin via <source>`. |
| `POST /v1/admin/containers/incidents/{id}/clear` | **Admin, security tier** (`501` before setup) | `{"note": "..."}` (optional, at most 500 characters) | Clear an open **tamper** incident after review: `{incident, frozen, kept_image}` — `frozen` is false once no tamper incident is open. Recorded (who, when, the note). Clearing the music player tag's own incident ("The music player image was replaced outside Domovoi") while the tag still names that image makes it the image the guard expects: `kept_image` is its ID (else `null`), and the next room set up from it isn't reported; a room's incident covers only that container. `409` for a failure (it resolves by itself) or one already cleared, `404` for none. |

### 2.7 Admin: voices, sounds, wake words

| Method & path | Auth | Request | Response / purpose |
|---|---|---|---|
| `POST /v1/admin/sounds/regenerate` | **Admin (Bearer)** | — | Kick a background re-render of all voices' greeting/canned clips, then notify satellites to re-sync. Returns `{"started": true}` immediately. |
| `POST /v1/admin/sounds/setup-clips` | **Admin (Bearer)** | — | Render the satellite's setup phrase set in the household's default voice, synchronously (sixteen short lines, seconds), for media prep to copy onto a prepared card. The web process cannot import the TTS clients, so its prepare job calls this with the operator's credentials forwarded. Returns `{written, problems}`. |
| `POST /v1/admin/voices/sample` | **Device (`X-Device-Token` or Bearer)** | `{"name": "<voice>"}` | Live-synthesize a sample line in a registered voice; returns `audio/wav` with the text in `X-Sample-Text`. `404` for an unknown voice; `409` when the voice's own engine gave nothing and another would answer, the detail saying why in words (`"Eric can't speak right now: Microsoft's voice service answered HTTP 403"`). |
| `POST /v1/admin/pronunciations/reload` | **Admin (Bearer)** | — | Load the "say it like" list from the database (V027, over the shipped defaults) into the text-to-phoneme converter, then re-render in the background the clips whose words it changes. `{"reloaded": true, "left_out": [<entries it could not use>]}`. The web backend calls it after an edit. |
| `POST /v1/admin/voice/say-like` | **Device (`X-Device-Token` or Bearer)** | `{"word", "say_like", "voice"?}` | Say `word` as `say_like` asks, unsaved, in `voice` (one of the three) or the server's voice: `audio/wav`, the phonemes in `X-Phonemes` (URL-encoded, sentences joined by ` \| `). `400` with the reason for an entry the converter can't use or an unknown voice; `502` when the voice can't speak. |
| `POST /v1/admin/wake/record/start` | **Admin, security tier** | `{room_id, wake_word_id}` | Tell a connected satellite to record positive training clips (it opens the room's microphone for the take, so `501` before setup). A take **appends**: its clips are numbered after the word's existing ones (and after the last trained clip), from any room, and `clip_count` is set to the clips on disk, then grows; a `ready` word stays ready, its model in use. Each clip's sidecar records `room`, `take_started_at` and `recorded_at`. `404` room/word unknown, `409` mid drop-in, the word training, the word already recording (in this room or another; the detail names the room), this room recording another word, or a device that declared `supports` without `wake_clips`, `502` send failure. |
| `POST /v1/admin/wake/record/stop` | **Admin (Bearer)** | `{room_id, wake_word_id?}` | Stop an in-progress recording; the Pi resumes its wake loop. With `wake_word_id`, every room recording that word is stopped, whichever `room_id` names (the dashboard sends both); with none recording it, `room_id` is stopped. Answers `{recording: false, room_id, rooms}`. |
| `POST /v1/admin/wake/train/stop` | **Admin (Bearer)** | `{wake_word_id}` | Stop a word's training. The one running now: its run is cancelled (the container gets `docker stop`, so it removes its copies of the recordings, then `rm -f`) and, when the run has ended, the word goes back to `recording` (`ready` when it already had a model) with its clips, error "Training stopped from the dashboard."; `{stopping: true}`. A queued one goes back at once; `{stopping: false, stopped}`. Not queued again either way. `404` no such word, `409` not training. |
| `GET /v1/admin/wake/preview` | **Admin read (Bearer or cookie)** | — | "Hear the training voices" (`domovoi/wake_preview.py`): `{state: idle\|running\|done\|failed, job, phrase, started_at, elapsed_sec, last_line, clips: ["preview_1.wav", …], spoken_as, error, available, unavailable_reason}`. `available` is false, with the sentence the dashboard shows instead of the control, when wake-word training is off or the training command isn't the repo's wrapper. |
| `POST /v1/admin/wake/preview` | **Admin (Bearer)** | `{phrase}` (a speakable phrase, as for a wake word) | Speak the phrase with the trainer's own synthetic voices: the wrapper's `--preview` runs the trainer image's `entrypoint.py --preview` (its piper-sample-generator, the settings train.py uses for the positives, the household's pronunciations; four clips, four speaker pairs from the training's own set), on the CPU, with no network, no cache volume and no clips. Background; poll the `GET`. The clips land in `~/.domovoi/wake_trainer/preview/<job>/` (the previous job's folder goes). `409` when training is off, a setup job or another preview runs. Never another voice. |
| `POST /v1/admin/wake/forget` | **Admin (Bearer)** | `{slug}` (`^[a-z0-9_]+$`) | A deleted word's training files (synthetic clips, features, any copies of its recordings) leave the trainer's cache volume, in the background (a training of it is stopped first); `{scheduled: true}`. The dashboard's delete calls it; the worker's first pass after a start removes the files of any word that no longer exists. |
| `GET /v1/admin/wake/default` | **Admin read** | — | The household's wake word (`default`: slug, name, `kind` builtin/published/trained, `available`, `reason`), `options`, `pending` rooms, `note`, `rooms` (each room's reported word). |
| `PUT /v1/admin/wake/default` | **Admin (Bearer)** | `{slug}` | Set the word new rooms are given (`household_settings` `wake_default`, V054); a trained word must be ready. Fetches a published word that isn't here, and gives it to rooms waiting for it. Never changes a room that has a word. |
| `POST /v1/admin/wake/default/download` | **Admin (Bearer)** | — | Download the household's published word (pinned URL + SHA-256, the outbound gate: refused under `never` with the reason), then give it to waiting rooms. |
| `POST /v1/admin/wake/use` | **Admin (Bearer)** | `{room_id, slug}` | `set_wake_word` with a built-in (`hey_jarvis`) or published (`domovoi_v1`) word; the room's own choice from then on. `409` when the word isn't on the server, or for a device without `wake_models`. |
| `PUT /v1/admin/wake/room` | **Admin (Bearer)** | `{room_id, slugs}` | A connected room's wake words (1.4.0, V063): 1 to 5 slugs, main word first, each a built-in, published or trained word that is on the server. `set_wake_word` carries the first as `slug` and the whole list as `words` to a device whose hello sent `wake_words_max`; the room restarts to load them. The room's own choice from then on (`room_wake_words.slugs`). `200` `{pushed, room_id, slugs, limit}`. `404` when the room isn't connected; `409` for a list longer than the device says it can run (one for a device that never said: older software), a repeated or unknown word, a word not trained or not downloaded, or a device without `wake_models`; `502` on a send failure. `/push` and `/use` now make their word the main word and keep the room's extra words. |
| `GET /v1/admin/wake/tuning` | **Admin read** | — | "Tune Domovoi to your household" (`domovoi/wake_tuning.py`): `state` (`off`, `recording`, `training`, `failed`, `in_use`, `standard`), `use`, `ready`, the copy's `slug` (`domovoi_v1_tuned`) and `wake_word_id` (record and train it like any word), `clip_count`, `min_clips`, `can_start` + `reason`, `rooms_on_standard`, `rooms_on_tuned`, `private: true`. |
| `POST /v1/admin/wake/tuning` | **Admin (Bearer)** | — | Start: make the copy's word (status `recording`) and mark the household as wanting it. Rooms move only once it is trained (the trainer worker moves them). `409` with the reason when training is off or the word isn't published. `moved`: `{moved, waiting, failed}`. |
| `POST /v1/admin/wake/tuning/undo` | **Admin (Bearer)** | — | "Go back to the standard Domovoi word": rooms on the copy are given the published word (an offline room on its next hello) and the household default goes back. The copy is kept. `409` when tuning was never started. |
| `POST /v1/admin/wake/tuning/use` | **Admin (Bearer)** | — | Use the copy again: rooms on the published word move to it once it is trained. |
| `POST /v1/admin/wake/push` | **Admin (Bearer)** | `{room_id, wake_word_id}` | Push a trained model: the Pi writes the slug to its wake sidecar, writes the word's `threshold` into its `[wake] threshold` (the room's Wake sensitivity setting, shown on its ⚙ tab), syncs from `/v1/wake-models`, and restarts. `409` when not trained yet, or for a device that declared `supports` without `wake_models`. |
| `POST /v1/admin/wake/score` | **Admin (Bearer)** | `{wake_word_id}` | Offline-score recorded clips against the trained model (per-clip max score + silence baseline). The summary (counts and ratios, no clip names) is kept with the model file's SHA-256 for the model card. `409` no model, `501` when openWakeWord isn't installed. |
| `GET /v1/admin/wake/test/{wake_word_id}` | **Admin read (Bearer or cookie)** | `?sensitivity=` (0–1), `?all_voices=` (both optional; `all_voices` adds `all_voices: {conditions, voices, samples}`) | A word's test (`domovoi/wake_test.py`): `{shown, message, can_test, can_stop, test_again, result}`. `result` (null until tested): the figures at the word's wake sensitivity (`headline`, `rows`, `sound_alikes`, `false_wakes` (null: not measured), `verdict`, `verdict_text`, `next_step`, `notes`, `tested_at`) and `at`, the same figures at `sensitivity`. Numbers only: no recordings, rooms or people. `404` no such word. |
| `POST /v1/admin/wake/test/{wake_word_id}` | **Admin (Bearer)** | — | Test this word: queued for the trainer worker, which runs the trainer image's `--test` (no network, no recordings) after any waiting trainings, then on a time limit of its own (30 min GPU, 60 min CPU). Answers the `GET`'s shape. `409` with the reason when it can't (not ready, added from a file, training off, a server or image that can't test). |
| `POST /v1/admin/wake/test/{wake_word_id}/stop` | **Admin (Bearer)** | — | Stop a running or waiting test; the word isn't touched. `409` when none is. |
| `GET /v1/admin/wake/export/{wake_word_id}` | **Admin read (Bearer or cookie)** | — | A `ready` word packed to share: `application/zip` named `<slug>-wake-word.zip`, holding `<slug>/<slug>.onnx` (+ `.onnx.json` when present), `SHA256SUMS`, `MODEL_CARD.md` and `LICENSE-NOTICE.md` (`domovoi/wake_model_card.py`). The card is filled from the row, the model file, the training record the worker keeps in `~/.domovoi/wake_trainer/models/<slug>.json` and the trainer's own config in `scripts/wake_word/docker`; anything else says "not recorded". No recordings, clip names, room, display name or paths. `404` no such word, `409` not `ready` or its model file is gone. |
| `POST /v1/admin/wake/import/check` | **Admin, security tier** | the zip Download makes, as the body (≤ 6 MiB) | Looks inside without adding: `{name, phrase, threshold, card, notice, size, sha256, name_problem, test_problem}` (`test_problem`: the card's wake-word test results couldn't be read; the word is added without them). `422` (one sentence) for anything but the model (+ `.onnx.json`), `SHA256SUMS`, `MODEL_CARD.md` and `LICENSE-NOTICE.md`, a checksum mismatch, or a model that isn't a plain wake word (`domovoi/wake_import.py`); `413` over the size limits. |
| `POST /v1/admin/wake/import` | **Admin, security tier** | `?name=&phrase=&threshold=`, the same zip as the body | Checks it again and adds it as a `ready` word: `201 {id, slug, name}`. `409` for a name that is taken or reserved. |
| `GET /v1/admin/wake/trainer` | **Admin read (Bearer or cookie)** | — | Settings → Wake words' training card (`domovoi/wake_trainer_setup.py`): `{enabled, job, gpu_name, training_active, testing_active, timeout_sec, timeout_auto, requirements}`. `enabled`: training is on (the setting, and a command). `job` is the "Turn on wake-word training" job, kept in `~/.domovoi/wake_trainer/setup.json`: `{state: idle\|running\|failed\|done, stage: image\|gpu\|data\|settings\|null, percent, message, error, log_tail: [str], needs_cpu_confirm, started_at, finished_at}`; a job the core stopped in the middle of reads `failed` with "Interrupted: …". `gpu_name`: the card the job's GPU check found. `training_active`: a word is training now. `timeout_sec`: the time limit a training gets now, `timeout_auto` when that is sized to the server (`wake_word_train_timeout_sec` = 0). `requirements` (cached for about 10 s, and for as long as a setup job or a training runs): `{docker: {ok, version, os, runtimes, error}, gpus: [{name, mem_used_mb, mem_total_mb}], gpu, estimate, disk: {free_gb, need_gb, headroom_gb, path, total_first_gb, confirm_gb}, memory: {total_gb, need_gb, pc_need_gb}, wsl, download_gb, image: {name, present, current}, data_ready, refusals: [str], notes: [str]}`, where `estimate` is `{device: "gpu", minutes_per_word, first_minutes, gpu_names}` or `{device: "cpu", minutes_per_word, first_minutes, cpus, physical_cores, measured}`, and a non-empty `refusals` is what the enable below would answer `409` with. On the Windows install's distro (`wsl: true`) Domovoi can't see the Windows drive: `disk.free_gb` is `null` (never the distro's virtual disk), `disk.confirm_gb` (40) is what the admin confirms C: has free, and a memory refusal is worded in the PC's terms ("this PC has about 24 GB", by the installer's rule: the distro gets 10 GB on a PC under 24 GB, otherwise about half the PC's memory, at most 32 GB and never more than the memory minus 8 GB; `memory.pc_need_gb` 32, the PC that is enough). `memory.total_gb` is always what Domovoi itself has; no PC size is shown when nothing is refused (a distro without the installer's cap would make it a guess). Elsewhere `confirm_gb` and `pc_need_gb` are `null`. |
| `POST /v1/admin/wake/trainer/enable` | **Admin, security tier** | `{"cpu_ok": bool, "disk_ok": bool}` (both default `false`) | Turn wake-word training on: one background job, as the service user, builds the trainer image (labelled with the git tree id of `scripts/wake_word/docker`), checks the GPU with `--gpus all` when the host has an NVIDIA card, downloads the training data (`--warm`), then writes `WAKE_WORD_TRAINER_ENABLED=true` and `WAKE_WORD_TRAIN_COMMAND` to `domovoi/.env`, applies them and starts the trainer worker. Returns the status above at once; poll the `GET`. `cpu_ok: true` is the admin's yes to training on the CPU; `disk_ok: true` the admin's word that C: has `disk.confirm_gb` free (required on the Windows install only). `409` with the reason in `detail` when it can't start: a refusal (internet turned off, too little disk or memory, no Docker), the Windows install without `disk_ok`, a server that would train on the CPU without `cpu_ok`, a job already running or starting (one at a time: two overlapping calls start one job), or a word training or being tested right now. Where the host has an NVIDIA card Docker can't use, it also leaves `~/.domovoi/wake_trainer/gpu-runtime-retry`, so the next update or Restart sets the GPU runtime up at once. Under internet **never** a running job stops (its build or download) and fails saying so. `501` before setup. A GPU Docker can't reach is not a `409`: the job stops at `stage: "gpu"` with `needs_cpu_confirm: true`, and the same call with `cpu_ok: true` goes on without it. |
| `GET /v1/admin/wake/trainer/footprint` | **Admin read (Bearer or cookie)** | — | What turning training off would free, as Docker sizes it: `{image, image_bytes, image_present, volume, volume_bytes, volume_present, total_bytes}`; a size Docker can't give is `null`, never a guess. Up to about two minutes (`docker system df -v`). |
| `POST /v1/admin/wake/trainer/disable` | **Admin, security tier** | — | Turn wake-word training off and free the space: `WAKE_WORD_TRAINER_ENABLED=false` and an empty `WAKE_WORD_TRAIN_COMMAND` in `domovoi/.env` and live, then the trainer image, Docker's build cache and the cache volume (`domovoi_oww_cache`: the training data and every word's training files) removed. Trained models and recorded clips stay; queued words go back to `recording`. `{freed: <the footprint before>, errors: [str]}`. `409` while a setup job runs or a word trains or is being tested. `501` before setup. |

### 2.8 Admin: music and library

Voice-equivalent calls (`play`, the transport actions) re-enter the regular
routing pipeline so they land in `intents_log`/`conversation_log` exactly like
a spoken turn. Direct-play endpoints bypass the router, write only an
`intents_log` row (transcript prefixed `[ui]`), and never fall through to an
external streaming provider.

The `queue/*` endpoints are the exception to "music actions replace the
queue": they edit the room's existing MPD queue in place. Entries are
always addressed by MPD **songid**, never by position — a songid is stable
for the life of a queue entry, so a concurrent reorder can't turn "remove
entry 3" into "remove the wrong song". They know nothing about devices;
the "added by" provenance and the device blocklist live in the web
process (§3.5a).

Everything in this table is on the **Device** tier (`X-Device-Token` or an admin Bearer) — ordinary household playback — except the queue read, which is **Device read** (the same, or the dashboard cookie), and the two library sweeps at the end, which are **Admin (Bearer)**.

None of them creates a room. The routes that name a room (`play-track`, `play-tracks`, `play-playlist`, the queue routes) start that room's music player if it is down, and answer **`404`** for a room the house does not have — no `mpd_rooms`, pairing or inventory row — before a port is allocated or a container started. A room appears when its satellite's hello is accepted (or it is adopted), never from a URL.

| Method & path | Request | Response / purpose |
|---|---|---|
| `GET /v1/player-relay/{token}` | — (open, `@open_endpoint`; the token is the credential) | A room's music player fetching a remote stream or file through the core (SDK 1.17, `sdk.playback.relay_url`; 1.5.0). The token is minted by a plugin's play, fixed to one room, one remote URL and the address of that room's player, opened within 30 s, and ended by the room's next relay or a stop. `radio` token: one connection; ICY title blocks passed on when the player sends `Icy-MetaData: 1`. `file` token: any number of requests for 6 h; one `Range: bytes=N-M` is passed on and the `206` with `Content-Range`, `Content-Length` and `Accept-Ranges` passed back; a newer request ends the token's earlier stream. The core fetches the URL through the outbound-URL check, every redirect re-checked, audio or media only. `404` an unknown, spent, late, expired or misaddressed token (a misaddressed one is ended); `409` a URL the server won't fetch, or internet set to No; `416` a range the remote server can't satisfy; `502` unreachable, an error, a playlist or not media. Not for clients. |
| `POST /v1/admin/music/play` | `{room_id, query}` | Route `"play <query>"` through the full pipeline; dispatches the music-start frame to the room's Pi. Returns `{text, matched_handler, matched_path, music_action, online}`. |
| `POST /v1/admin/music/play-track` | `{room_id, track_id, context?, person_id?, autoplay?, up_next?}` | Play one `library_tracks` row directly via MPD (tag → filename → basename lookup). The song **starts the room's Up next** (§3.5f): `list` mode when `context` names the list it was clicked in (the `/api/music/up-next` shape), else `library`; `person_id` is whose taste the mix follows (the web hop works it out; null = the household); the first batch is queued after the song before the room is told to play. `up_next: false` plays the song alone (and ends the room's session). Returns `{played, track_id, title, artist, latency_ms, up_next: {session_id} \| null}`. `404` unknown/unfindable track or a `context` list nobody has (the room is not touched), `422` a malformed `context`, `502` MPD error. |
| `POST /v1/admin/music/play-tracks` | `{room_id, track_ids: [..], start_sec?, start_paused?}` (≤500) | Load an ordered queue of library tracks into the room's MPD and start playback (the browser and phone players' "cast to room"). The room starts on the first id, `start_sec` into it when given (dropped if that id or its file is missing); clients send their CURRENT track first. `start_paused: true` (a cast from a paused phone or browser): the room takes the queue and waits paused there — a person's pause, which no handshake or auto-resume undoes — until `resume`. Up next: `up_next_session_id` moves the caster's own session to the room (its picks are among `track_ids`; the web hop checked it is the caller's); without one the room arms a `continue` session for what was cast (`context`, else the cast songs as "this queue") that adds similar songs once it is nearly over; `person_id`, `autoplay`, `up_next: false` as for play-track. Returns `{played, queued, requested, latency_ms, paused, up_next: {session_id} \| null}`. A cast that fails names the part that failed beside the words: `502 {"failed": "music_player", "detail": …}` the room's music player on the server didn't answer; `503 {"failed": "satellite", …}` no satellite has ever connected, so no room has a player. A room whose satellite is offline is not a failure: its player takes the queue and the satellite joins when it connects. `404` when none of the ids (or their files) can be found. |
| `POST /v1/admin/music/play-playlist` | `{room_id, playlist_id, shuffle?, person_id?, autoplay?, up_next?}` | Play a playlist in the room (`playlist_id` 0 = the virtual Favorites, its songs by id). Since 1.2.0 the **whole playlist becomes the room's queue**, from its top in playlist order, or shuffled with `shuffle: true`; the queue routes below then edit it like any queue. The queue is a copy: no queue edit ever changes the playlist (and a room play no longer moves its `resume_position`). A long playlist starts once its first 50 songs are in; the rest follow in the background, 100 at a time, and stop if something else replaces or clears the queue. A song whose file is outside the music folder or that MPD refuses is skipped. Up next: a `continue` session is armed with the playlist as its source (`seed.list` `{kind: "playlist", name}`; Favorites: `ids` named "favorites"), so similar songs join once 5 or fewer are left — none with `autoplay: false`, none while the rest is still loading; `person_id` / `up_next: false` as for play-tracks. Returns `{played, playlist_id, playlist_name, mode, track_id, title, artist, latency_ms, total, queued, skipped, loading, up_next: {session_id} \| null}` — `total` the playlist's songs, `queued` those in the queue at the answer, `skipped` those left out so far, `loading` true while the rest is still being added (refusals among them are logged, not counted). `404` an unknown playlist or none of its songs playable (the room is not touched), `400` an empty playlist, `502` MPD error. |
| `GET /v1/admin/music/groups` (**Device read**), `POST /v1/admin/music/groups`, `PATCH`/`DELETE /v1/admin/music/groups/{group_id}`, `POST /v1/admin/music/shared`, `POST /v1/admin/music/shared/join`, `POST /v1/admin/music/shared/leave`, `POST /v1/admin/music/shared/{share_id}/end` (**Device**) | as `/api/music/groups…` | Groups (V060, `domovoi/music_groups_routes.py`): the core owns them, because it routes every room's music — a member room's commands reach its host's player (`clients/mpd.get_mpd_client_for`). Never a guest's. `GET /v1/admin/music/queue/{room_id}` carries `group` too. |
| `POST /v1/admin/music/listen/join`, `POST /v1/admin/music/listen/leave`, `POST /v1/admin/music/listen/heartbeat` (**Device**) | as `/api/music/listen/…` | Listen along (1.5.0, `domovoi/music_listeners.py`, V089 mirror). The stream URL is built on `X-Forwarded-Host` when the web passes it (an IPv6 address bracketed, `[fe80::1]`; a bare one is read whole too), else on the request's own host: always `http://<that address>:<the player's stream port>`, whatever `MPD_HTTP_BASE` says (`lan_address.stream_url_for_phone`). The host is checked again at the end of a join and on every heartbeat, so a room that joined a shared queue meanwhile still hands the phone on. Not reachable from away chat (no away op; the stream is a home-network address). Never a guest's. |
| `POST /v1/admin/music/{action}/{room_id}` (**Device or guest**) | — | Transport controls; `action` ∈ `pause`, `resume`, `stop`, `skip`, `next`, `previous` (routed as the spoken equivalents). A guest may use every one but `stop` (`401`), on a playing room only. `skip`/`next` in a room whose queue holds two songs or more (a cast, queue adds) goes to the queue's next song, and after its last song the queue ends; a one-song queue keeps the smart skip (provider search, another library track). A playlist in a room is its whole queue (play-playlist), so its "next" is the queue's. `previous` is MPD's (the queue's first song starts again). `stop` in a room of a group (a shared queue: a named group, "everywhere", or rooms joined) takes `?scope=`: `group` (the default, and what a caller that sends none gets) stops every room of the group, as `pause` pauses it, and ends the shared queue (its queue kept, stopped; the reply says "Stopped in the garage and the dining room.", `data.stopped_group`); `room` stops this room alone, which leaves the group while the others play on (the spoken "stop here"; `data.left_group`). `scope` is ignored for the other actions and for a room in no group (1.3.0, 2026-11-15; before, a stop was always the room alone). A control that did not happen is never a 200: `502` the room's player didn't answer, `409` nothing is playing, `503` no room has a player yet; the `502` and `503` bodies also name the part that failed (`failed`: `music_player` — the room's music player on the server — or `satellite`), beside `detail` in words. A 200 carries `ok: true` with `{text, matched_handler, matched_path, music_action, online}`. `400` for an unknown action. |
| `GET /v1/admin/music/queue/{room_id}` (**Device read or guest**) | — | The room's live MPD queue in order: `{room_id, items:[{song_id, pos, file, title, artist, album, duration_sec, origin, reason_label, up_next_seq, track_id}], current_song_id, guest, session_id, autoplay, up_next}` — `guest: true` when the answer was given to a guest (the web hop shows the guest view on it). Up next: `origin` is `auto` for an entry the room's session picked (with `reason_label` and its `up_next_seq`), else `explicit`; `track_id` the library song the entry's file is (null for a stream, a podcast or a file the library doesn't know); `session_id` / `autoplay` / `up_next` (`{session_id, mode, autoplay, seed, ended}`) the room's active session, all null without one — never a person. `401` with a bad credential (or none, with guests off), `404` for a room the house does not have, `502` MPD error. A guest reads a playing room only (`403` otherwise), and nothing is started for it. |
| `POST /v1/admin/music/queue/{room_id}/add` (**Device or guest**) | `{track_ids: [..], where?: "next" \| "end"}` (≤500) | **Add** library tracks without clearing — the one music path that doesn't replace the queue. `where`: `next` inserts them right after the song playing now; `end` (the default) after the last song somebody asked for and **before the room's Up next picks** (the end of the queue when none wait). Starts playback when the room was idle with an empty queue — never for a guest. A guest adds at most 50 tracks a call (`400`) and never past 500 entries in the queue (`409`). `{queued:[{song_id, file}], requested, started, position}` (`position`: where they went, null = appended). `404` when MPD can't resolve any of them. |
| `POST /v1/admin/music/queue/{room_id}/remove` (**Device or guest**) | `{song_ids: [..]}` | Drop entries by songid. `{removed:[..], skipped:[..]}` — an id MPD no longer has is reported, not an error. A guest removes one id per call (`400` for more) and may not drop the entry playing now (`403`). |
| `POST /v1/admin/music/queue/{room_id}/move` (**Device or guest**) | `{song_id, to_position}` | Reorder (`to_position` is where it lands once taken out). `404` when the id isn't in the queue any more. |
| `POST /v1/admin/music/queue/{room_id}/play` (**Device or guest**) | `{song_id}` | Play that queue entry now (MPD `playid`): a real jump within the room's queue. The song it leaves ends as a skip in the listening history. A stopped room is left paused on the entry and told to play (the stream handshake resumes it) — a household caller's; a guest only reaches a playing room. `{played, song_id, started}`. `404` when the entry is gone, `502` the room's player didn't answer. |
| `POST /v1/admin/music/queue/{room_id}/clear` (**Device**) | — | Empty the queue and stop the room (dispatches the music-stop frame); the room's Up next session ends. Never a guest's. |
| `GET /v1/admin/music/up-next/room/{room_id}` (**Device read or guest**) | — | `{session}`: the room's active Up next session (`Session`, §3.5f) or null. A guest's answer leaves `person` out. |
| `POST /v1/admin/music/tracks-removed` | **Admin** | `{file_paths: [..]}` (library paths, at most 200) | Library songs just taken out of the library leave every room's player: a room playing (or paused on) one goes on to the next song in its queue, or stops (and its satellite is told) when nothing comes after it; every queued copy is removed. `{rooms: [{room_id, action, removed}]}`. The web calls it after `DELETE /api/music/library/{id}` and the duplicates clean-up. |
| `POST /v1/admin/music/mpd-rescan` | — | Tell every provisioned room's MPD to rescan the music dir — the playability half of a reindex, without the library sweep. `{rooms, updated}`. Device tier on purpose: no caller input, no database, and the web calls it after an upload has already written the files. |
| `POST /v1/admin/library/reindex` (**Admin**) | — | Background: sweep the music dir into `library_tracks`, then make every per-room MPD rescan. Returns `{"queued": true}` immediately. |
| `POST /v1/admin/library/enrich` (**Admin**) | — | Background: metadata enrichment pass (rate-limited; can take minutes). `{"queued": true}`. When nothing can run: `{"queued": false, "reason": "disabled" \| "offline" \| "no_provider"}` (`no_provider`: no AcoustID key and no Shazam add-on). `409` under `never` (§1.6). |
| `POST /v1/admin/library/enrich/repair` (**Admin**) | optional `{"requeue_disagreed": {"since", "until"}}` | **Without a body: retired (1.5.0).** `410` `{"detail": {"reason": "retired", "use": "/v1/admin/library/enrich/rematch", "message"}}`: under the strict name check the immediate repair would rewrite every track the re-match lists, unasked; the re-match does that work behind a dry run the owner approves by its `batch_id`. `{"queued": false, "reason": "running"}` while a sweep runs. With `requeue_disagreed` (ISO 8601 with a timezone, `since < until`, else `422`) it repairs nothing: every track marked `disagreed` with `since <= enriched_at < until` goes back in the enrichment queue (outcome and stamp cleared; a missing year or genre is asked of MusicBrainz again once a match brings the id back), and a sweep is started when one can run: `{"requeued": n, "sweep": "queued"}`, or the reason the sweep isn't (`disabled`, `offline`, `no_provider`, `running`, `internet_off`); the tracks then wait for the next sweep. |
| `POST /v1/admin/library/enrich/rematch` (**Admin, security tier**) | optional `{"apply": false}`, or `{"apply": true, "batch_id": "<uuid>", "track_ids": [ids]?}` | The re-match (`domovoi/workers/library_rematch.py`): holds every track the enricher matched (outcome `matched`) to the strict name check a sweep now makes (the title must be the file's song as well as the artist its performer), against the file's own tags and its file name. **No body, or `apply: false`: the dry run**, which changes nothing and answers once every matched file's tags are read (minutes on a large library): `{"dry_run": true, "batch_id", "counts": {"restore_rematch", "restore_review", "bad_encoding", "total"}, "checked", "unreadable", "rows": [...]}`, each row `{id, file, db: {title, artist, album, recording_id}, file_tags: {title, artist}, reason, action, action_label, put_back: {title, artist, album} \| null, shared_recording_with: [ids], title_belongs_to: [ids]}`. `action` is `restore_rematch` ("restore file names, then re-match": the names go back, the recording id and the year and genre fetched by it go, and the track goes back in the enrichment queue), `restore_review` ("restore only, needs review": the names go back, the track is marked `disagreed` and waits in "Needs review" with the old match as its candidate; for a file with no usable artist or upload-style names) or `bad_encoding` (a lone surrogate, a control character or U+FFFD in the names or the file's tags: listed only, never changed). `shared_recording_with`: other tracks with the same recording id whose files name another song; `title_belongs_to`: tracks whose file name is this track's (wrong) title. `batch_id` is derived from exactly that list. **`apply: true` with that `batch_id`** runs the dry run again and applies it only if it still gives the same `batch_id`, in one transaction: every row it proposes, or only `track_ids` among them (drop the rows you disagree with). A row whose title, artist, album or recording id changed after the dry run read it is left alone (`changed_since`). Every change is logged in `library_tag_changes` (cause `rematch`) under that `batch_id`, or, for `track_ids`, a `batch_id` derived from it and the chosen ids (the answer's `batch_id`; the undo takes it). A sweep starts for the requeued tracks when one can run: `{"applied", "batch_id", "dry_run_batch_id", "rematch", "review", "changed_since", "already_applied", "skipped": "", "sweep": "queued" \| "not_needed" \| <reason>, "job_id"}`. The same apply again changes nothing and answers `already_applied: true`. **Jobs:** the dry run, an apply and an undo each run in the background; the answer comes inline when the job ends within about 20 s, else `202` `{"running": true, "job", "status": "/v1/admin/library/enrich/rematch/status"}`, and the job carries on if the caller goes away. The same request while its job runs joins it; a different one is `409` `{"reason": "busy", "job"}`. Refusals come back as `{"detail": {...}, "job_id"}`: `409` `changed` (`detail.batch_id` is the current one: run the dry run again), `409` `running` (a sweep or repair runs), `422` `not_in_dry_run` (`detail.track_ids`); also `422` for `apply: true` without a `batch_id`, or a `batch_id` / `track_ids` on a dry run. Hand-edited (`manual`), reviewed and file-identified tracks are never proposed. `501` before setup. No network. |
| `GET /v1/admin/library/enrich/rematch/status` (**Admin, security read**) | — | The running or last re-match job: `{"job": {"id", "kind": "dry_run" \| "apply" \| "undo", "params", "state": "running" \| "done" \| "failed", "started_at", "finished_at", "error", "result"}}`, or `{"job": null}`. `result` is what the route would have answered. |
| `POST /v1/admin/library/tag-changes/undo` (**Admin, security tier**) | `{"batch_id": "<uuid>"}` | Undo one batch of `library_tag_changes` (an enricher sweep, a repair, a re-match or an undo), newest change first, in one transaction: each track gets the change's `old` values back (names, album, MusicBrainz ids, year and genre with their sources, enrichment stamp and outcome) only while its title, artist and recording id still equal the change's `new` (the album isn't compared: the year and cover-art lookups fill an empty album afterwards, and the old one comes back with the rest), and never when a person edited it (outcome `manual` or `reviewed`). Where `old` would leave the track waiting for song recognition (an undone sweep match), the next sweep would only match it again, so it is stamped `disagreed` instead (`stamped`), and the undone answer waits in "Needs review" as its candidate. The undo is logged as a batch of its own (cause `undo`), which can be undone the same way; undoing a batch again changes nothing. `{"batch_id", "changes", "restored", "stamped", "changed_since", "hand_edited", "undo_batch_id", "job_id"}`. Runs as a re-match job (inline, or `202` and the status route). `409` while a sweep, repair or other job runs; `422` for a `batch_id` that isn't a UUID; `501` before setup. |
| `GET /v1/admin/library/tag-changes` (**Admin, security read**) | `?limit=` (1-500, default 50) | The most recent batches of song-recognition name changes, newest first: `{"batches": [{"batch_id", "cause", "changes", "undone", "first_at", "last_at"}]}`. A sweep's batch id is also in the core log's "library enricher: scanned=…" line, a repair's in each "library enricher repair" line. |

### 2.8a Admin: routines (1.6.0)

`GET/POST /v1/admin/routines`, `GET/PUT/DELETE /v1/admin/routines/{id}` and
`POST /v1/admin/routines/{id}/run`: the routines the web's `/api/routines`
proxies (§3.8b), at the same tiers (reads **Device read**, changes **Admin
(Bearer)**, the run **Device**). A routine's steps run as their spoken
equivalents through the router's fast paths, in the step's room, exactly as
the dashboard's room buttons do, so each lands in `intents_log` and
`conversation_log` (with `utterance_trigger` `routine`). The scheduler
(`routine_scheduler_interval_sec`, 10 s) claims each scheduled time once and
logs a time more than five minutes old as `missed` instead of running it.

### 2.9 Printers, printing and scanning

Network printers only (IPP Everywhere, AirPrint, Mopria) and eSCL
(AirScan) scanners: no USB, no Windows spooler (`domovoi/printing/`).
**Device read** (household token, admin Bearer or the dashboard cookie):
the lists, status and the job log. **Device** (`X-Device-Token` or an admin
Bearer): look, add, defaults, test page, preview, print, cancel, scan.
**Admin (Bearer)**: rename, remove, trust a changed certificate, change the
limits, clear the job log. A guest gets `401` on all of them. The web
proxies each one (§3.23); the two print routes take a Files reference
there. Every address passes the LAN-only check
(`domovoi/printing/lan_target.py`; docs/SECURITY_PRIVACY.md, "Printers and
scanners").

| Method & path | Request | Response / purpose |
|---|---|---|
| `GET /v1/printers?refresh=` (**Device read**) | — | `{printers:[PrinterRow], has_printer, has_scanner, default_printer_id, rooms:[{id,label}], printable:{exts, pdf_first_exts, pdf_first_message}, limits, discovery}`. `refresh=true` re-reads the status of rows older than ~50 s (Settings sends it every minute while open; a worker otherwise polls every 10 minutes). A PrinterRow: `id, name, make_and_model, location, address, uri, added_via, can_print, can_scan, color, duplex, is_default, rooms, two_sided_default, color_default, defaults{sides,color,media}, choices{sides,color,media[{id,label}],copies_max}, status{state, tone, words, message, checked_at}, supplies[{name, level, color, kind, low}], supplies_reported, admin_url, needs_attention, identify, scan{sources,color,resolutions}, active_job, moved` (`moved`: "The office printer moved to …" for a week after a verified move, also in `status.words`). Printer-supplied strings are data (capped, control characters stripped). |
| `POST /v1/printers/discover` (**Device**) | `{look_again: bool}` | One mDNS look (group mode and legacy unicast at once, 3 s). `look_again: true` also sweeps the home /24 for IPP on 631 (and eSCL on 80/443 of what answered), at most once a minute, never in the background, and only when mDNS found nothing new. `{found:[{key, make_and_model, location, address, prints, scans, color, duplex, via, already_added}], diagnostics:{ran_at, found, by_multicast, by_unicast, by_sweep, typed, sweep: "ran"\|"rate_limited"\|"not_needed"\|"skipped", sweep_retry_sec, errors}}`. A `key` is good for ten minutes. At most 6 looks a minute per address (`429`). A saved printer announced at a new address moves only when the new address answers with its UUID (and pinned certificate) and the old one no longer does. |
| `POST /v1/printers` (**Device**) | `{key}` or `{address}`, optional `name`, `room_id` | Add one: a `key` from the last look, or a typed address (an IP, `printer.local`, or an `ipp://` / `ipps://` / `http://…/eSCL` URL). Saved only after the device answers like one (an IPP `printer-uuid`, or eSCL capabilities XML); a printer that also scans is one row. `201` PrinterRow. `400` not on the home network, or not its usual port (an admin's typed full URL may use any port, and only an admin's typed address may use `OUTBOUND_ALLOW_HOSTS`, which never reaches loopback or the server's own addresses: those are refused for everyone); `409` nothing answered like a printer, or already added. |
| `PATCH /v1/printers/{id}` (**Device**) | `{is_default?, rooms?, two_sided_default?, color_default?}` | Household defaults (`null` follows the printer). PrinterRow. |
| `POST /v1/printers/{id}/rename` (**Admin**) | `{name}` | PrinterRow. |
| `DELETE /v1/printers/{id}` (**Admin**) | — | `{removed}`. Its jobs stay in the log. |
| `POST /v1/printers/{id}/trust-certificate` (**Admin**) | — | Pin the certificate it now presents (IPPS, or eSCL over https). `409` when it hasn't changed. |
| `POST /v1/printers/{id}/refresh` (**Device**) | — | Re-read the status now. PrinterRow. |
| `POST /v1/printers/{id}/identify` (**Device**) | — | Identify-Printer (flash or sound, as the printer supports). `{ok}`. |
| `POST /v1/printers/{id}/test-page` (**Device**) | `{who?, source?}` | Print Domovoi's test page. JobRow. |
| `POST /v1/print/preview` (**Device**) | multipart `file` + `meta` (JSON: `filename, title, printer_id?, options{pages, copies, sides, color, media}`) | `{printer_id, printer_name, title, kind, pages_total, pages, copies, sheets, options, summary, thumbs:[{page, src}], notes, adjustments, over_limit, choices}`. `415` a Word/ODT file (`detail` says to save it as PDF) or anything that doesn't print; `409` no printer; `422` a document that can't be drawn (or a page past the size limits); `400` a paper size the printer doesn't take or past 13.5 × 30 in; `429` past 30 previews a minute per address. |
| `POST /v1/print/jobs` (**Device**) | as preview, plus `who?, source?, library_id?, path?` in `meta` | `202` JobRow `{id, printer_id, printer_name, title, pages, copies, sheets, options, state: queued\|printing\|done\|failed\|canceled, pages_done, progress, error, who, source, created_at, finished_at, can_cancel}`. `413` over a per-job limit, `429` over the hourly or daily limit (each with the sentence to show). |
| `GET /v1/print/jobs?printer_id=&limit=` (**Device read**) | — | `{jobs:[JobRow], scans:[{id, scanner_name, state, pages, name, path, incomplete, error, who, source, created_at, finished_at, read, readable}]}`, newest first; kept 90 days. `read` is the scan's newest ScanRead (below) or null; `readable` its `readable` (1.4.0). |
| `GET /v1/print/jobs/{id}` (**Device read**) | — | JobRow, refreshed from the printer while the job is in flight. |
| `POST /v1/print/jobs/{id}/cancel` (**Device**) | — | Cancel-Job at the printer. JobRow. |
| `DELETE /v1/print/jobs` (**Admin**) | — | Clear the print and scan log. `{cleared}`. |
| `GET /v1/print/limits` (**Device read**), `PUT` (**Admin**) | `{max_pages_per_job, max_copies, max_sheets_per_job, max_jobs_per_hour_per_device, max_sheets_per_day, max_scan_pages}` (any subset) | The limits (defaults 100, 20, 200, 20, 500, 50) plus `history_days` (90, fixed). |
| `POST /v1/scan/jobs` (**Device**) | `{printer_id?, source: auto\|platen\|adf\|adf_duplex, color: color\|grey, resolution: 300, who?, origin?}` | Scan the glass (one page) or the whole feeder (`auto`: the feeder when it's loaded), then wait. `201` ScanRow `{id, printer_id, scanner_name, state: scanning\|waiting\|saving\|done\|failed\|canceled, source_used, pages, thumbs, can_scan_more, name, library_id, path, incomplete, error, read, readable}`. `409` no scanner, busy, the feeder jammed or empty, or a page that isn't a readable JPEG of a sane size (the scan ends, never stuck). `403` when Settings, Devices blocks the device the request names from changing files (also on `next` and `finish`). One scan at a time per scanner. |
| `GET /v1/scan/jobs/{id}` (**Device read**) | — | ScanRow. |
| `POST /v1/scan/jobs/{id}/next`, `/finish`, `/cancel` (**Device**) | — | Another glass page; save all pages as one PDF in `Documents/Scans/` ("Scan 2026-10-21 15.40.pdf"); or drop them. A session left waiting is saved after 10 minutes. A saved scan is queued for the scan reader (1.4.0) when this server can read scans: `read` is its ScanRead (below; null when it can't), and `readable` turns true once the read is done and found words. |
| `GET /v1/scan/reads?path=` (**Device read**) | — | The newest reading of a scan in `Documents/Scans/` (`path` Documents-relative, a PDF inside `Scans/`, no hidden or `..` parts, else `400`; a link anywhere on the path below Documents is not followed): `{read: ScanRead `{id, path, state: queued\|running\|done\|failed\|cancelled, pages, pages_done, pages_guessed, pages_unread, waiting_for_voice, readable, reading, error, error_code, created_at, finished_at}` or null, can_read}`. `read` is null too when the file was replaced since it was read (a done read shows only for the bytes it read). `can_read`: tesseract is installed, or the picture model is available (AI features on and a vision model set). |
| `POST /v1/scan/reads` (**Device**) | `{path}` | Read a scan (an older one, or one whose read failed). `201` ScanRead: the read already queued, running or done for the file's exact bytes when there is one, else a new one. `409` when this server can't read scans; `404` when the file is gone. |
| `GET /v1/scan/reads/{id}` (**Device read**) | — | ScanRead: its state and progress. `waiting_for_voice` while it holds off for a voice turn. A read runs in the background, one at a time, a page at a time: Tesseract OCR first; a page OCR can't read well goes to the vision model (`ollama_vision_model`), its text worded as what the page "might say" (`pages_guessed`); with AI features off that step is skipped and the page is one Domovoi couldn't read (`pages_unread`). `error_code` on a failed read: `scan_missing`, `scan_no_reader`, `scan_read_interrupted`, `scan_read_failed`, `scan_read_too_long` (still running 4 hours after it started), `scan_too_large` (a file over 1 GB). The pages are read from a copy taken when the read starts, the copy that is hashed. |
| `POST /v1/scan/reads/{id}/cancel` (**Device**) | — | Stop a read (1.4.0): a queued one ends now, a running one within about a second (a helper program under way is ended). `200` ScanRead (`state: cancelled`; unchanged when it had already ended); `404` for an unknown id. The pages read so far stay with it; reading it again is a new `POST /v1/scan/reads`. |
| `GET /v1/scan/reads/{id}/summary` (**Device read**) | — | "What does it say?" for a done read (`409` while it is still reading): `{read, ai, content, said, notes:[{code, text}], failed?}`. `content` is the letter reader's summary in markdown (who it's from, what it's about, what to do, then the letter's own date and amount sentences, quoted), made once by the chat model and kept; `said` the spoken version. Made voice first (it waits while a room answers), one at a time in the house, and once however many ask at the same moment; a failed one (`failed: true`, `said` the start of the text) isn't asked for again for five minutes. With AI features off, `ai: false`, `content: null` and `said` the start of the text ("Here's how it starts: …"). Notes: `letter_checked`, `scan_pages_guessed`, `scan_pages_unread`. |
| `GET /v1/scan/reads/{id}/text` (**Device read**) | — | The full text: `{read, pages:[{page, method: ocr\|vision\|none, confidence, text}], text}`. A `vision` page's text starts "(This page was hard to read. The picture model thinks it might say:)"; a `none` page's is "(Domovoi couldn't read this page.)". A read scan's text is also what every document reader sees (Ask about this document, chat, "read me"): found by the file's SHA-256, so a copy finds it and an edited file doesn't; such a document carries the note `scan_read`. |

### 2.9a The guest Wi-Fi card (1.6.0)

`domovoi/guest_wifi.py`, `domovoi/guest_wifi_routes.py` (V096). The guest
network's name, security and password, set by an admin; the password is
sealed at rest (AES-256-GCM, the key in `~/.domovoi/secret-box.key`,
`domovoi/secret_box.py`) and never logged. A Card is `{ssid, security
("WPA"|"WPA2"|"WPA3"|"nopass"), security_label, hidden, password (null when
open), broken, qr_text ("WIFI:T:WPA;S:…;P:…;;", escaped), qr (the QR's
rows: one string each, "#" dark, no quiet zone), updated_at}`; `broken:
true` (password, qr_text and qr null) when the key file is missing.

| Method & path | Request | Response / purpose |
|---|---|---|
| `GET /v1/guest-wifi` (**Device**: the household token in its header or an admin Bearer; not the cookie nor `?device_token=`) | — | `{configured, card: Card \| null}`. |
| `PUT /v1/guest-wifi` (**Admin**) | `{ssid, security, password?, hidden}`; no `password` keeps the saved one | As `GET`. `422` with a sentence: no name, a name past 32 bytes, a password not 8 to 63 characters, a control character. |
| `DELETE /v1/guest-wifi` (**Admin**) | — | Forget it, and every chosen screen. |
| `POST /v1/guest-wifi/print` (**Device**) | `{printer_id?, who?, source?}` | Print the card (printing's limits and job log; the job is titled "Guest Wi-Fi card"). JobRow. `404` not set up. |
| `GET /v1/guest-wifi/screens` (**Admin read**) | — | `{screens: [{id, label, created_at, last_seen_at}]}`: the screens an admin chose "Show on this screen" on. |
| `POST /v1/guest-wifi/screens` (**Admin**) | `{label}` | `201 {id, label, key}`: the key is shown once and kept by that browser; only its sha256 is stored. At most 50. `409` not set up. |
| `DELETE /v1/guest-wifi/screens/{id}` (**Admin**) | — | Stop showing it there. |
| `GET /v1/guest-wifi/screen` (open, with `X-Guest-Wifi-Screen: <key>`) | — | `{configured, card}` for a chosen screen; `403` any other key; 30 a minute per address (`429`). |
| `GET /v1/guest-wifi/room/{room}` (**Device**) | — | `{shown, card, expires_in_ms}`: the card while voice put it on that room's screen (two minutes after "show"). A room phone gets the same in its `room_display` frame's `guest_wifi` part. |

### 2.9b Whole-house backup and move (1.6.0)

`domovoi/house_backup/` (V099 `house_backups`). One file holds the whole
house: the database (`pg_dump -Fc`), `~/.domovoi` (the secret-box key, the
house identity, the device token, voice, plugin data and installed plugins;
not the downloadable models, logs or run state), the dashboard settings set
in `.env` (common ones only), and the media folders unless left out. A
plain tar (`domovoi-backup-<UTC time>.tar`), or sealed with a password
(`.tar.enc`: scrypt, AES-256-GCM in 1 MiB chunks). One job at a time; its
state is in memory (`job`: `{id, kind: backup|verify|restore, state:
running|done|failed|stopped, stage, done, total, message, result, started,
finished, can_stop, stopping}`). A password is only ever in a POST body;
never logged, stored or echoed. See
[SECURITY_PRIVACY.md](SECURITY_PRIVACY.md#whole-house-backup-and-move-160).

| Method & path | Tier | Request | Response / purpose |
|---|---|---|---|
| `GET /v1/admin/backup` | **Security read** (Bearer only) | — | `{job, history: [{at, ok, size, location_label, file, encrypted, include_media, error}] (newest 10), places: [{path, label, kind: drive\|server, free}], last_restore: {at, message, result} \| null}`. |
| `GET /v1/admin/backup/estimate` | **Security read** | `?folder=&media=true\|false` | `{database, settings, media: {kind: bytes}, media_total, include_media, total, free, needed, fits}`; `409` with a sentence for a folder that can't be used. Walks the media folders. |
| `GET /v1/admin/backup/archives` | **Security read** | `?folder=` | `{archives: [{path, name, size, encrypted, modified, problem?}]}`: the backups in that folder, newest first. `problem` (a sentence) is present when the name says the backup is locked (`.enc`) but the file has no lock: it may have been replaced, and a check or restore of it fails. |
| `POST /v1/admin/backup` | **Security** + a password sign-in within 5 minutes | `{folder, include_media, password?}` | **Back up now**. `{job}`; `403` sign in again; `409` with one sentence (no such folder, a system folder, inside `~/.domovoi`, can't write, another job running, Domovoi restarting). Not enough free space fails the job before anything is written. |
| `POST /v1/admin/backup/verify` | **Security** | `{path, password?}` | Read the whole backup back and check every SHA-256: `{job}`; the result says when it was made, by which version, what it holds, and `encrypted` (true only when a lock was opened; the archive's own header is not believed). Fails when a password is given, or the name ends `.enc`, and the file has no lock. An unlocked file's answer adds that anyone who could reach the file could have changed it. |
| `POST /v1/admin/backup/restore` | **Security** + a password sign-in within 5 minutes | `{path, password?}` | **Restore** (move to a new PC). Checks the whole file first; refuses a backup from a newer Domovoi; then replaces the database (the old one kept as `<db>_before_restore_<time>`), puts `~/.domovoi` files back (replaced ones copied to `~/.domovoi/house_backup/before-restore-<time>/`), copies in media files that aren't there (never overwrites, never deletes), points the restored database's stored full file paths from the backed-up house's folders at this house's (before the swap; see below), runs the migrations for an older backup and restarts Domovoi when it can. The admin's session ends with the old database: polls answer `401` until the next sign-in. |
| `POST /v1/admin/backup/cancel` | **Security** | — | `{stopping, job}`. A backup or check stops and leaves nothing; a restore can be stopped until it starts replacing the database. |

**Stored paths on restore** (`domovoi/house_backup/paths.py`). A backup's
header carries `roots`: `{music|videos|pictures|documents|audiobooks|podcasts|home:
[folder as set, real folder when a link makes it differ]}` (`home` is
`~/.domovoi`). A restore rewrites every value under one of those folders,
longest first, to the same place below this house's folder of the same
kind, in `library_tracks.file_path`, `library_trash.original_path` /
`trash_path`, `library_cover_art.snapshot_path` / `cache_path`,
`audiobooks.file_path`, `podcast_episodes.file_path`,
`podcast_subscriptions.artwork`, `plugins.install_dir` and
`satellite_media_jobs.artifact_path`, in one transaction on the restored
database before it is swapped in. A value already under this house's
folders, or one whose new path another row holds, stays. A header without
`roots` (an earlier 1.6.0 build) has them worked out from the media
members it carries. The restore job's `result` (and `last_restore.result`)
adds `paths_moved` (count), `paths_moved_by` (`{"table.column": n}`),
`paths_outside` (up to 20 full paths left under none of this house's
folders), `paths_outside_count`, `paths_roots` (`backup`, `worked out` or
`none`) and `paths_note` (a sentence, also appended to the job's
`message`, or `null`). Stage `paths` is reported while it runs.

`domovoi.house_backup.last_backup()` → `{at, ok, size, location_label}` or
`None` is the "last backup" line of "Is my house OK?" (`house_check`,
registered with `set_backup_source`): no backup yet (info), the last one
didn't finish or is over 30 days old (attention), else when.

### 2.9c Recipes and cooking (1.6.0)

`domovoi/recipes/` (V100). The household's recipe library is read and
written by the web (§3.8c); the core does the two things that need it:
fetching a recipe page, and knowing what each room is cooking.

| Method & path | Request | Response / purpose |
|---|---|---|
| `POST /v1/recipes/import` (**Device**) | `{url}` (http or https, no name or password in it) | Add the recipe on that page: `{recipe: Recipe, outcome: "added" \| "already"}`; `already` when that link is saved (nothing fetched). The page is fetched only now, through the outbound gate (`domovoi/net_safety.py`: public addresses only, each of at most 5 redirects checked, at most 3 MB, no cookies), parsed in a child process killed after 8 s (schema.org `Recipe` as JSON-LD, then microdata), and its picture fetched the same way (at most 1 MB, kept only if its first bytes are JPEG, PNG, WebP or GIF). Refusals `{detail: {code, message}}`: `422` `no_recipe` ("I couldn't find a recipe on that page."), `recipe_link_bad`, `recipe_link_not_public`, `recipe_page_too_large`; `502` `recipe_page_unreachable`, `recipe_page_error`; `504` `recipe_page_too_slow`; `409` `too_many_recipes`; `409` with `X-Domovoi-Refusal: internet-off` under "No internet"; `429` past 10 a minute from one address. |
| `GET /v1/recipes/cooking/room/{room}` (**Device**) | — | `{cooking: bool, step: {recipe_id, title, step, of, text, section, ingredients} \| null}`: the step that room is cooking by voice, from the core's memory. A room phone gets the same (without `ingredients`) as its `room_display` frame's `cooking` part. |

Voice and typed chat (`domovoi/handlers/cooking.py`, band 177): "let's
cook <a saved recipe>", "start cooking …", "stop cooking"; while a room (or
a chat) cooks, "next", "repeat", "go back", "step 3", "start over", "what
are the ingredients", "how much flour", "how many does it serve", "how many
steps are left". A step that names a time offers a timer (confirmation kind
`core.cooking_timer`); yes sets an ordinary timer in that room.

---

## 3. Web API (`:6369`)

All routes are `/api/...` (plus `/plugins/{slug}/static/*` for plugin assets
and `WS /ws/state`). The frontend itself is served statically from `/`.
Unlabeled endpoints are **Open** (LAN trust). CORS allows localhost, RFC 1918
ranges, and `*.local` origins only.

**Device** in these tables is the tier from §1.1: a valid `X-Device-Token`
header **or** an admin Bearer, `401` with neither, `403` with only the
dashboard cookie, and the pre-setup grace kept so a fresh install works. The
dashboard's ordinary mutations are on it — the reads beside them are not, and
stay Open unless the row says otherwise. The exception is anything that reads
back what the household SAID or what the house keeps about a person — a room's
or a person's conversations and voice notes, a person's memories, favorites
and preferences, the chat threads, messages and images, a wake-word clip's
audio — which is **Device read** (§1.1): paired devices only. So is who is
home and the calendar: the people roster and a person's row, a person's or
a room's session list, every room's row and the pending-adoption list, and
the calendar reads. Each of those is the web process's own read, not a
proxy, so there is no core hop behind it.

An **Open** label here describes this hop only. Every web route that forwards
to the core passes the caller's `Authorization`, `Cookie`, `X-Device-Token`
and real client address along with it, so the tier on the core route (§2) is
what finally decides — a proxied playback call needs the device token or an
admin Bearer even though the web hop asks for nothing. The web process's own
timer-driven calls (the state poll, a background media build) present the
household device token instead of a caller's credential.

### 3.1 Auth

| Method & path | Auth | Request | Response / purpose |
|---|---|---|---|
| `GET /api/auth/status` | Open | — | `{setup_complete, authenticated, ended, reload_window_min, resume_until, resume_in_sec, idle_timeout_min, idle_until, idle_in_sec}` — the dashboard's setup-vs-login probe. `authenticated` reflects the Bearer when one is sent, else the cookie. `reload_window_min` is the live `ADMIN_RELOAD_WINDOW_MIN` (0 = off). `resume_until` (ISO 8601, the server's clock) and `resume_in_sec` (whole seconds left, rounded up — what a client should count from) are set while the session the `domovoi_admin` cookie names is inside its reload window, `null` otherwise. `idle_timeout_min` is the idle timeout (60); `idle_until` / `idle_in_sec` say when the session the request's credential names (the Bearer, else the cookie) signs out with no further admin action, `null` when it names no live session. `ended`: for a Bearer whose session is over, `"idle"` (an hour without an admin action) or `"ended"` (signed out, revoked, a password change, the 90-day cap); `null` otherwise. Read-only: it moves nothing, and a cookie whose session is over is cleared. `reset_waiting: true` is added only for a caller that could finish a waiting password reset code (1.6.2); the key is absent otherwise. |
| `POST /api/auth/reset` | A reset code; `X-Requested-With`, same origin, one `Host`, no forwarding headers; and for a code made on Windows a loopback peer and `Host`, for one made on a Linux server a home-network peer | `{code, password, device_id?}` | Finish a forgotten-password reset (1.6.2, [the reset code](SECURITY_PRIVACY.md#the-reset-code)). Same answer and cookie as login. Ends every other admin session and phone grant. `403` a caller the code's gate refuses (no try used) or a wrong code, `400` not a code (no try used), `409` no code waiting or no password set, `500` the household notice could not be written (nothing changed). |
| `GET /api/auth/reset-notice` | Device read (household token, cookie or admin) | — | `{resets: [{at, source}], show}`: the last resets, newest first, and the stamp to show this reader as a notice (`null` after 7 days or once they dismissed it). |
| `POST /api/auth/reset-notice/dismiss` | Device tier | `{reset}` (the stamp) | Dismiss it for the person (or device) the caller's device key proves; nobody else's view changes and the date stays listed. `{ok, stored}`; `stored: false` without a device key. `404` unknown stamp. |
| `POST /api/auth/setup` | Open (requires setup code) | `{setup_code, password, device_id?}` (password ≥10 chars; `device_id` as for login) | First-run claim of the admin tier. `403` wrong/missing/expired code (the code is valid for 24 h from when it was written), `409` already set up. Returns `{ok, token, resume_key, reload_window_min, resume_until, resume_in_sec, idle_timeout_min, idle_until, idle_in_sec}` with `Cache-Control: no-store` (`resume_key` as for login) and sets the session cookie (its own secret, not the token). Deletes the code file and rotates the household device token. |
| `POST /api/auth/login` | Open (backoff-throttled) | `{password, label?, device_id?}` | **The session is bound to the phone or browser signing in** (V090, owner decision 2026-11-30): the device its `X-Domovoi-Device-Key` (or the browser's key cookie) proves, else `device_id`, else the id the request names itself by (the registration cookie, `X-Domovoi-Device-Id`); a change of whose that device is (not its first claim) revokes every session bound to it, server-side; a sign-in naming no device (a script) is unbound and only a password change ends it. Verify the password (per-source exponential backoff; `429` + `Retry-After` while throttled, `401` wrong password, `409` before first-run setup), mint a token, set the cookie (its own secret, not the token). Returns `{ok, token, resume_key, reload_window_min, resume_until, resume_in_sec, idle_timeout_min, idle_until, idle_in_sec}` with `Cache-Control: no-store`; `resume_key` (1.5.0, V092; null on a database before it) is what `POST /api/auth/resume` needs beside the cookie, and the row keeps only its sha256 — the dashboard keeps it in its own origin's `localStorage`, nothing else needs it — signing in is the session's first admin action, so its hour and the reload window start now. Sessions that ended more than a day ago are deleted. |
| `POST /api/auth/resume` | The session cookie, its resume key in `X-Domovoi-Resume-Key`, same origin, `X-Requested-With` | — (an empty JSON object) | A reloaded dashboard page takes its admin sign-in back (2026-10-14). Returns `{ok, token, reload_window_min, resume_until, resume_in_sec, idle_timeout_min, idle_until, idle_in_sec}`, where `token` is the Bearer of the session the cookie names, unwrapped with the cookie (nothing is minted), with `Cache-Control: no-store`. Moves nothing: a resume is not an admin action. Only while the session is live and its last admin action is less than `ADMIN_RELOAD_WINDOW_MIN` minutes ago (2026-11-16; it used to count from the sign-in). `403` without `X-Requested-With`, or when the request is not same-origin: `Origin` must be exactly this request's scheme, host and port (`Host`), or, with no `Origin`, `Sec-Fetch-Site` must be `same-origin`; neither header is a `403` too. `401` with no cookie, without the resume key the same sign-in answer carried (none, a wrong one, another session's; 1.5.0, V092: a session signed in before 1.5.0 has none and never resumes, and `GET /api/auth/status` says `resume_in_sec: null` for it), or a cookie whose session is idle for an hour, signed out, revoked, past the 90-day cap, from before V028, or outside the window (and always with the window at 0). While the core's live value is unknown since the dashboard process started, the dashboard uses its own `.env` copy. A refusal changes nothing. A Bearer alone resumes nothing. |
| `POST /api/auth/logout` | Bearer only | — | Revoke the *calling* session and clear the cookie. `401` without a Bearer (a cross-site POST with just the cookie can't log you out). |
| `GET /api/auth/sessions` | Bearer or cookie | — | `{"sessions": [{token_hash, label, created_at, expires_at, last_used_at, live, current}]}` for the revoke UI. `expires_at` is when the session ends (its idle deadline or its 90-day cap, whichever is sooner), `last_used_at` its last admin action, `live` whether it still works. |
| `DELETE /api/auth/sessions/{token_hash}` | Bearer only | — | Revoke a session by hash (an admin action). `404` unknown hash. |
| `POST /api/auth/password` | Bearer only | `{old_password, new_password}` | Change the admin password (old one re-verified). Every other session is revoked (and with it any reload window it had), and every phone grant is deleted, with the sessions they minted; the calling session's own hour and reload window start again. Returns `{ok, revoked_sessions}`. |
| `POST /api/auth/phone-grant` | Bearer **and** `X-Device-Token` (the household token itself; a Bearer is no substitute) | `{device_id, label}` (`device_id` 3–64 chars, `label` 1–60) | A phone keeps admin for the rest of the day (1.5.0). Returns `{grant, expires_at}` with `Cache-Control: no-store`: `grant` is 64 hex characters (256 bits), in this answer only (the server keeps its sha256); `expires_at` is 24 hours from now and never moves. One grant per `device_id`: a new one replaces the old and ends the sessions the old one minted. `403` unless the Bearer's session proved the **password** in the last 5 minutes (`admin_sessions.signed_in_at`; admin actions, a resume and a grant exchange never move it, so a kept-alive Bearer and a grant-minted one are both refused), or with the cookie alone. `401` without a live Bearer or the household token, `429` while the household token is throttled, `501` before setup. An admin action. Since 1.5.0 a device row that holds a device key (V086) must be presented it in `X-Domovoi-Device-Key`: issuing answers `403` without it, the exchange `401` exactly as for a wrong grant. |
| `POST /api/auth/phone-grant/exchange` | `X-Device-Token`, then the grant (behind the login's backoff) | `{grant, device_id}` | Swap the grant for a fresh admin session. Returns `{token, grant_expires_at, idle_timeout_min, idle_until, idle_in_sec}` with `Cache-Control: no-store`; `token` is an ordinary admin Bearer labelled `phone: <label>` with the usual idle hour, but NOT freshly signed in, so it cannot mint a grant, and it ends at `grant_expires_at` however recently it acted (`idle_until` is never later). Shares `POST /api/auth/login`'s per-source backoff both ways (`429` + `Retry-After`). `401` `phone grant not valid` for a wrong grant or a `device_id` it is not bound to; `401` `phone grant has expired` once past `expires_at` (the row is deleted). `401` without the household token, `501` before setup. Since 1.5.0 a device row that holds a device key (V086) must be presented it in `X-Domovoi-Device-Key`: issuing answers `403` without it, the exchange `401` exactly as for a wrong grant. |
| `POST /api/auth/phone-grant/revoke` | None (holding the grant is the credential) | `{grant}` | The phone's own sign-out: deletes that grant and the sessions it minted. Always `{"ok": true}`, whether or not it existed. |
| `GET /api/auth/phone-grants` | Bearer or cookie | — | `{"grants": [{id, device_id, label, created_at, expires_at, last_used_at, live}]}`, newest first, for the dashboard list (Settings → Advanced, "Admin on phones"). Never the grant or its hash. `last_used_at` is the last exchange. |
| `DELETE /api/auth/phone-grants/{id}` | Bearer only | — | Revoke a grant and the sessions it minted (an admin action). `404` unknown id. |
| `GET /api/auth/device-token` | **Admin, security tier** (read: Bearer only; the cookie alone is `403`) | — | `{token, header}` — the household device token, from the same table the core reads. `401` unauthenticated, `501` before setup. The dashboard calls it right after a login to pair the browser, and Settings → Phones & browsers renders it for an admin. |
| `POST /api/auth/device-token` | **Admin, security tier** | `{"token": "..."}` | Set the household token to one an admin chose — the web mirror of the core's `POST /v1/admin/device-token`, same table, same rule, same 400s. Settings → Phones & browsers → Household token → `set…` calls this. It writes the shared row directly, so the same restart-both warning applies: a web on the new build can set a chosen token that a core still on the old build will refuse. |
| `POST /api/auth/device-token/rotate` | **Admin, security tier** | — | Rotate the household token (`{token, header, rotated}`); the core sees the new one immediately and the file mirror is rewritten. |

### 3.2 Plugins (management proxies + host)

| Method & path | Auth | Request | Response / purpose |
|---|---|---|---|
| `GET /api/plugins/manifest` | Open | — | Everything the frontend shell needs to render plugin pages without a rebuild (pages, nav entries, realtime channels, load errors), and for the plugin page frame each plugin's `publisher` and `accent`: `{source: "plugin"|"default", light: {...}, dark: {...}}`, each theme's `brand`, `brand_hover`, `brand_press`, `brand_fg`, `brand_soft`, `brand_halo`, `brand_ring`, `brand_ink` as `#rrggbb` / `#rrggbbaa`, already contrast-checked (the neutral plugin slate when the plugin declares no `[plugin].accent`). `core_port`: the port a page opens the core's own sockets on (the games hub's live connection), from the core's `core_port` setting (`CORE_PORT`), else the port of a same-machine `DOMOVOI_URL`, else `6370`. Served by the plugin host router, ahead of the `/{slug}` matchers. |
| `GET /plugins/{slug}/static/{path}` | Open | — | A plugin's `web/static` assets. Containment-checked; `404` when the plugin is disabled. |
| `GET /api/plugins` | Open | — | Installed plugins with the fields the admin list renders: manifest metadata, permissions, capabilities, handlers, pages, `web_load_error`, and `worker_notes` (the core's `GET /v1/plugins` `worker_notes`, asked with a 1.5 s limit; `[]` when the core doesn't answer). `source_ref`, `last_error` and `worker_notes` only for an admin (Bearer or the cookie) or before setup; anyone else reads `source_ref` null, `"the plugin failed to load"` for a plugin that failed, and no notes (R7-ROUTE-5). |
| `GET /api/plugins/updates` | Open | — | The core's `GET /v1/plugins/updates`, asked with a 3 s limit; `{plugins: {}, core_unavailable: true}` when the core doesn't answer (never "up to date"). The caller's credential is forwarded; see the core row for what an open caller gets. |
| `POST /api/plugins/updates/check` | Admin, fail-closed (core) | `{}` or `{"slug"}` | Proxy of **Check for updates** (GitHub). |
| `POST /api/plugins/{slug}/check-source` | Admin, fail-closed (core) | — | Proxy of core `POST /v1/plugins/{slug}/check-source` (1.6.0). Needs `X-Requested-With`, like every write. |
| `POST /api/plugins/sources/check-all` | Admin, fail-closed (core) | — | Proxy of core **Check all** (1.6.0). Needs `X-Requested-With`. |
| `GET /api/plugins/{slug}/purge-preview` | **Admin (read)** (R7-ROUTE-5: the counts are an activity signal) | — | What uninstall-with-purge would drop: `{schema: "plugin_<slug>", tables: [{table, rows}]}`. |
| `POST /api/plugins/install` | Admin, fail-closed (core gates) | zip upload or `{"github_url"}` | Proxy to core `POST /v1/plugins/install`, auth forwarded, response verbatim. `503` when the core is down; `413` for a zip over 100 MB (101 MB with its form; `WEB_PLUGIN_MAX_UPLOAD_BYTES` can lower it). The same holds for `POST /api/plugins/{slug}/upgrade`. A body over the ordinary request size is read for an admin only. |
| `POST /api/plugins/install/{staged_id}/confirm` | Admin, fail-closed (core) | — | Proxy of the confirm phase. |
| `POST /api/plugins/{slug}/enable` | Admin, fail-closed (core) | — | Proxy. |
| `POST /api/plugins/{slug}/disable` | Admin, fail-closed (core) | — | Proxy. |
| `POST /api/plugins/{slug}/uninstall` | Admin, fail-closed (core) | `{"data": "keep"\|"purge", "cleanup": "run"\|"skip"}` | Proxy. `GET /api/plugins` gives each plugin's `uninstall` as `{hook, keep, purge, has_run}` or `null`; `has_run` says whether this version's code has run here, so whether uninstalling it while disabled runs its cleanup. |
| `POST /api/plugins/{slug}/upgrade` | Admin, fail-closed (core) | zip or `{"github_url", "force"?}` | Proxy. |

#### The household's web menu (Settings → System → App layout → Menu)

`web/backend/api/nav_layout.py`, stored in `household_settings` (V045, key
`nav_layout`). The sidebar's default (Home · Chat · Media ▸ · Tools ▸ ·
Plugins) needs no row; an admin's layout applies to every browser that opens
this Domovoi's dashboard (sidebar, Home's "everything" grid, the phone
strip's rows). The Android app keeps its own layout and doesn't read it.
Shared-screen and AI-off hiding still apply on top in the browser.

| Method & path | Auth | Request | Response / purpose |
|---|---|---|---|
| `GET /api/nav-layout` | Open (like the manifest, which the shell reads beside it before anyone signs in) | — | `{layout, updated_at, limits}`. `layout` is `null` for the default, else `{version: 1, groups: [{id, label, items: [route]}], top: [route], order: [route \| "group:<id>"]}`; `limits` holds `max_groups`, `max_group_items`, `max_top`, `label_max`, `max_bytes`. A stored layout that no longer validates reads as `null`. |
| `PUT /api/nav-layout` | **Admin (Bearer)**, pre-setup grace; the cookie alone is `403` | the layout | Save it (the answer is the GET's shape). `422` with the reason, and nothing saved, for: a body over 8 KB; more than 12 groups, 40 pages in a group or 60 top-level pages; a group id that isn't lowercase letters, digits and dashes (`^[a-z][a-z0-9-]{0,31}$`) or is used twice; a name that is empty, over 24 characters, holds `<` or `>` or a control character (names are plain text and drawn escaped); a route outside the manifest's route charset, `home` (the brand row is fixed), or a page placed twice; an `order` entry listed twice or naming neither a `top` page nor a declared group; any unknown field. A route this server doesn't offer (a plugin not installed) is kept and ignored when drawn. |
| `DELETE /api/nav-layout` | **Admin (Bearer)** | — | Back to the default (deletes the row). |

A save or reset fires `pg_notify('nav_layout_changed')`; the `nav_layout`
realtime channel (`nav_layout.changed`, the layout or `null`) redraws every
open dashboard holding a household credential at once. A browser without the
socket (a guest) reads it again when its tab comes back into view, or on the
next load.

### 3.3 Capabilities

| Method & path | Auth | Response / purpose |
|---|---|---|
| `GET /api/capabilities` | Open | The live capability map (proxied view of the core registry) the sidebar's "+ add" affordances gate on. Each plugin entry carries `name`, `publisher` and the same `accent` object as `/api/plugins/manifest` (the phone apps' own screens for Coders Farm's plugins take their colour from it; a plugin adds no screens to the apps). Also `host_kind` — `linux`, `wsl`, `windows`, `darwin` or `mac` (`DOMOVOI_HOST_KIND` overrides the detection); `wsl` is a Windows install and `mac` the macOS installer's Linux VM, where Settings → Rooms explains that USB adoption and writing a card aren't available. `mac_card_helper` is `true` on a Mac whose menu-bar icon has **Prepare an SD card...** (its side.json says `"card_helper": 1`), `false` everywhere else. `features` holds `chat` (voice chat mode), `office` and `ai`: the household's AI switch (`AI_FEATURES`, Settings → Chat & AI → Models), read live from `.env`; `false` hides Chat in the app and turns the dashboard's Chat to house commands only (a notice at the top of every chat, no paperclip), and a server without the key has AI. `api_features` is the list of [feature flags for apps](#feature-flags-for-apps). |
| `GET /api/house` | Open | `{house_id, known_browser}`: `house_id` is a random id for this house (made once, kept in the database, so a restore or a copy keeps it; not the signing fingerprint). The dashboard asks it with no cookie and no header before it sends anything that names the person, and keeps what it stores per house under it, so two houses a browser visits at one address don't mix each other up. `known_browser` is true only when the request carries a device key this house holds, or a household token it takes with an `X-Domovoi-Device-Id` it has a row for (asked those ways only after the house refused the stored household token). `Cache-Control: no-store`; while the database is away the id last read is answered (`503` only if none was). It is not proof of which server this is (see [SECURITY_PRIVACY.md](SECURITY_PRIVACY.md)). The browser's two device cookies are named for the house (`domovoi-device-key-<house>`, `domovoi-device-id-<house>`); the bare names from before are still read. |
| `GET /api/capabilities/build` | **Device read** | Which build the web process runs: `{server_version, commit, channel, release, commits_since_release, modified}`. `server_version` alone is pyproject's number, which a house built from `main` between releases shares with the release. `commit` is git's short SHA, `channel` is `stable`, `main` or `other` (any other branch, never its name), `release` is `true` only for an unchanged tree at a release tag. A value git can't give is `null`. Read once, when the web process starts. |
| `GET /api/capabilities/manual` | Open | Handler metadata + example phrases for the "What can I say?" manual page (from core `GET /v1/handlers`). |

#### Feature flags for apps

A released app meets houses older and newer than itself. It decides by name,
never by version number or by probing for an error code.

* `api_features` (`GET /api/capabilities`): web routes, parameters and fields.
* `ready.features` (room socket): what the core does on that socket.

A flag means "this house's code answers this", not "it is switched on" or
"there is data": the route may still say the feature is off, or return nothing.
No flag depends on a setting. **A missing `api_features` (1.6.1 and older)
means none of them**: keep the app's behaviour for 1.6.1.

`features` is something else (a name → true/false map of household switches).

The names and what each covers are in `domovoi/feature_flags.py`. **Adding a
feature an app can see: add its flag there, in the same change.** A test fails
for a new web route or query parameter with no flag. Never rename or remove a
flag while its feature exists.

### 3.4 Acquisitions

| Method & path | Auth | Request | Response / purpose |
|---|---|---|---|
| `GET /api/acquisitions` | **Device read** (security review round 7; `401` without the household token, an admin or the cookie) | `?status=&limit=100` | The generic acquisition queue for the Downloads-style page (reads the DB directly; fulfiller availability included). Rows are shown to a caller who is not admin as `GET /v1/acquisitions` shows them: no `requested_by` or `origin_ref`, a fixed sentence for `error`. |

### 3.5 Music: library, player, transport

| Method & path | Auth | Request | Response / purpose |
|---|---|---|---|
| `GET /api/music/library` | Open | `?q=&artist=&album=&genre=&source=&favorited=&sort=added_desc&limit=50&cursor=` (or `&offset=`) | Paged library listing (§1.7): `{total, items, limit, has_more, next_cursor, offset?}`; sorts `added_desc` (default), `added_asc`, `title`, `artist`, `duration`, `album` (album A-Z, the files' order within one; NULL titles / artists / durations / albums last). Each track's `file_path` is relative to the music library (`Artist/Album/01 Song.mp3`, `uploads/song.mp3`; a row outside it shows its file name alone), never the absolute server path — the same in every read that answers with a track, playlists included. `q` (2026-11-11, `web/backend/api/music_search.py`, V046 `search_text`): every word of it, case-, accent-, apostrophe-, dot- and hyphen-blind ("em know" finds "Let Em' Know", "ti" finds T.I.), somewhere in the title, artist or album — or `q` as a substring of that same relative path, so nothing above the music library is searchable either. Best match first (a title that is the query, then whole words, then word starts), `sort` ordering equal matches; when no track holds every word, the tracks most like the query (trigram word similarity: typos). A cursor names the search it was cut for. `artist` (the Artists view): that performer's tracks, every credit that names them (`GET /api/music/artists`); `album` narrows it to one of their albums (`''` = no album). `genre` (the Genres view, V050): the tracks of that genre key, as `GET /api/music/genres` names it (a track with two genres is under both); `genre=` empty is the tracks whose tags have been read and name no genre. Every track (here, `GET /api/music/library/{track_id}`, its `PATCH`, `GET /api/playlists/{id}/tracks`) also carries `artists` (every artist the file credits — its `ARTISTS` tag and the like, V058 — in the file's order; `[]` when it credits nobody beyond `artist`, which stays the primary credit), `cover_v` (an integer that moves whenever the track's art changes: a Cover Art Archive write or Domovoi's own copy, an Undo, a rescan that finds the file or its album-folder image changed; V059) `cover_url` (`/api/music/library/{id}/cover?v=<cover_v>`, so a cached picture is replaced exactly when there is a new one; the route may still answer `404`), and `genre` (the file's genre tag as written) and `year`, each `null` when the library has none (the track drawer shows them). |
| `GET /api/music/artists` | Open | `?q=&sort=name\|tracks&limit=50&cursor=` (or `&offset=`) | The library's performers, paged like the library: `{total, items: [{name, track_count, album_count, cover_track_id}], ...}`. A credit is split as the spoken-name resolver splits it — "feat." / "ft." / "x" / "vs" always; "," / ";" / "&" only when one of the names is credited on its own elsewhere ("Jeezy, T.I." counts for T.I.; "Earth, Wind & Fire" stays one band); spellings that read the same ("T.I.", "TI") are one performer. `q` searches names by the library search's rules, best match first. |
| `GET /api/music/artist` | Open | `?name=` | One performer: `{name, track_count, albums: [{name, track_count, cover_track_id}], track_ids, track_ids_truncated}` — albums A-Z (no album last, `name: null`), every track id in album order (at most 2000) for play / shuffle. `404` for a name no credit has. |
| `GET /api/music/genres` | Open | `?q=&sort=name\|tracks&limit=50&cursor=` (or `&offset=`) | The library's genres (V050, 2026-11-12), paged like the Artists list: `{total, items: [{key, name, track_count, cover_track_id}], ..., tags_read, tags_total, reading, untagged_count, musicbrainz_pending}`. A genre is a key of `library_tracks.genre_keys`: the files' own genre tags (or, for a track whose file names none but which song recognition matched, MusicBrainz's genres for it, V052: `library_tracks.genre_source` is `tag` or `musicbrainz`), normalised by `domovoi/library_genres.py` (lower-cased; split on `;` `/` `,` `\|` and ` & `, except a known whole such as "Drum & Bass"; ID3 numbers such as `(17)` read as their names; a few spellings joined: "Hip-Hop", "Hip Hop" and "Rap" are `hip hop`, "RnB" and "Rhythm and Blues" are `r&b`); `name` is how the dashboard writes it (`Hip Hop`, `R&B`). A track with two genres counts under both. `tags_read` of `tags_total` is how far the server's reading of genres has got (`reading` while they differ: the list is partial until then); `untagged_count` is the read tracks that have no genre (the "no genre" row); `musicbrainz_pending` (V052) is how many of those have a MusicBrainz recording id and are still waiting for the core to ask MusicBrainz for a genre — 0 whenever that lookup can't run (song recognition off, or the Internet answer **No**), so it never counts a wait that would not end. `q` searches names by the library search's rules, best match first. |
| `GET /api/music/genre` | Open | `?key=` | One genre: `{key, name, track_count, track_ids, track_ids_truncated}` — every track id in artist order (at most 2000) for play / shuffle; its tracks as rows are `GET /api/music/library?genre=<key>&sort=artist`. `key=` empty is the tracks with no genre (`name: "no genre"`). `404` for a key no track has. |
| `GET /api/music/library/stats` | Open | — | Library totals for the Stats card. |
| `GET /api/music/library/matching` | Open | — | Smart matching (song recognition) for the Music page's tab, counts only: `{"enabled", "internet_allowed", "total", "matched", "disagreed", "no_match", "by_hand", "waiting", "needs_review", "last_run_at"}`. `enabled` is `library_enricher_enabled` (the tab shows only while it is true); `by_hand` counts outcomes `manual` and `reviewed`; `waiting` is songs never answered for (`enriched_at` empty); `needs_review` is songs with an undecided "Needs review" entry; `last_run_at` is the newest answer song recognition itself gave (matched, no match, disagreed, missing file), or `null`. |
| `GET /api/music/library/{track_id}` | Open | — | One track. |
| `PATCH /api/music/library/{track_id}` | **Device** | `TrackPatch` (title/artist/favorited/...) | Edit track metadata. |
| `DELETE /api/music/library/{track_id}` | **Admin (Bearer)** | `?also_file=false` | Remove a track row (optionally the file too). `204`. Then the song leaves every room's player (the core's `POST /v1/admin/music/tracks-removed`, best-effort): a room playing it goes on to the next song in its queue, or stops when nothing comes after it. `401` without an admin session, `403` for the dashboard cookie alone — the row and the file are left alone either way. |
| `GET /api/music/library/{track_id}/playlists` | Open | — | Playlists containing this track. |
| `POST /api/music/library/upload` | **Device** | multipart audio file(s) and/or `.zip`, optional `device_id` field | Upload straight into the library. `403` when the calling device is under a Files block (§3.13), checked before anything is written; the caller is identified as on the Documents door — the `device_id` field, `X-Device-Id`, `?device_id=` or the `domovoi-device-id` cookie. The files just written are indexed **in-process** (`library_indexer.index_paths`, bounded to this request's own files) and then the core is asked for an MPD rescan — deliberately *not* the admin-gated library-wide sweep, which a device-tier caller cannot reach. `reindex_triggered` reports whether that index ran. A zip is checked before anything is inflated: `413` when it has more than 5000 members, any member declares more than 1 GiB, or the members declare more than 4 GiB in total. Each name is judged as it will be stored, as on the Files and Documents doors: a control character anywhere, and on a Windows host a `:` (an NTFS stream) or a trailing dot or space, lands in `skipped` with the reason. `400` when nothing supported was found. |
| `GET /api/music/library/{track_id}/audio` | Open | `?download=` | Stream the file to the browser player (range requests). `?download=1` serves it as an attachment (save to device) named from the on-disk basename. `404` "file missing on disk" and the `400` for a row outside `MUSIC_DIR` name the track id, never its path. |
| `GET /api/music/library/{track_id}/cover` | Open | `If-None-Match` | Cover art, read from the file on every request the client's cache doesn't answer — nothing is stored. The picture built into the file (ID3 `APIC`, front cover preferred; MP4 `covr`; FLAC pictures; Vorbis/Opus `METADATA_BLOCK_PICTURE` / `COVERART`; WMA `WM/Picture`), else the first image in the track's own folder named `cover` / `folder` / `front` / `album` (`.jpg` `.jpeg` `.png` `.webp`, any case). Else, for a file Domovoi doesn't write pictures into, Domovoi's own copy of the Cover Art Archive's cover (V058). `?v=` (the track's `cover_v`, as `cover_url` gives it) is ignored by the route and only makes the URL change with the art. Served as-is with the content type its bytes show, a strong `ETag` (the audio file's path, mtime and size, plus the folder image's) and `Cache-Control: public, max-age=86400`; `304` when `If-None-Match` matches; `404` when there is none or it is over 8 MiB (cacheable for 5 minutes); `400` for a row outside `MUSIC_DIR`, as `/audio`. Open because `<img>` tags and the phone's lock screen fetch it by URL. The answer for each version of a file is kept in memory (32 MiB of pictures at most) and a file is read once however many ask; tags are read two files at a time, each read within the tag reader's budget. |
| `DELETE /api/music/acquisitions/{acq_id}` | **Device** | — | Cancel a pending acquisition. `204`. |
| `GET /api/music/now-playing` | Open | — | Per-room now-playing (from the cached core snapshot + MPD), with source attribution. `added_by` (the device that queued the song) is named only to a household credential — the household token, an admin session or the dashboard cookie, or the pre-setup grace; for anyone else it is `null`. `group` (V060, 1.3.0): the shared queue the room hears, `{id, name, host_room, rooms, group_id, everywhere, listeners}` (`rooms` host first; `name` the named group's, `"Everywhere"`, or null), else null; a member room's card is its host's song (state, song, elapsed, `stream_url`). `listeners` (1.5.0, V089): the phones listening along to what the room hears (its own player, or its shared queue's host's), `[{device_id, name}]` in the order they joined, `name` the device's name or `"A phone"`; named, like `added_by`, only to a household credential, else `[]`. |
| `POST /api/music/now-playing/{room_id}/favorite` | **Device** | — | Heart whatever the room is playing (re-searches by title into the library/queue). |
| `POST /api/music/play` | **Device** | `{room_id, query, device_id?}` | Proxy → core `/v1/admin/music/play` (full voice pipeline). `403` when the calling device is blocked from this room's queue (§3.5a). |
| `POST /api/music/play-track` | **Device** | `{room_id, track_id, device_id?, context?, listener_person_id?, as_household?, autoplay?, up_next?}` | Proxy → core direct-play (no conversation log, no external fallback). The song starts the room's Up next (§3.5f): `context` the list it was clicked in; the mix follows `listener_person_id`, else this device's claimed person unless it is a shared screen (`as_household`: nobody in particular), worked out here and sent on as `person_id`; `422` for a person nobody has. `403` when the calling device is blocked from this room's queue (§3.5a). |
| `POST /api/music/play-tracks` | **Device** | `{room_id, track_ids, start_sec?, start_paused?, device_id?, up_next_session_id?, context?, listener_person_id?, as_household?, autoplay?, up_next?}` | Proxy → core queue cast (`start_sec` forwarded only when > 0, `start_paused` only when true). `up_next_session_id`: this device's Up next session carries on in the room — `403` when it is another device's; an unknown or ended one is simply not carried and the room arms its own. `403` when the calling device is blocked from this room's queue (§3.5a). |
| `POST /api/music/play-playlist` | **Device** | `{room_id, playlist_id, shuffle?, device_id?, listener_person_id?, as_household?, autoplay?, up_next?}` | Proxy → core playlist play: the whole playlist becomes the room's queue with Up next armed (2026-11-12; the answer adds `total`, `queued`, `skipped`, `loading`, `up_next`). The Up next fields are optional and work as for play-tracks. `403` when the calling device is blocked from this room's queue (§3.5a). |
| `POST /api/music/add-by-query` | **Device** | `{room_id, query, artist?, attach_to_playlist_id?}` | Proxy → core acquisition enqueue. |
| `POST /api/music/add-by-url` | **Outbound-fetch (core decides)** | `{room_id, url, title?, dedup_key?, attach_to_playlist_id?}` | Proxy with credentials + source address forwarded; the core's verdict passes back verbatim. |
| `POST /api/music/{pause\|resume\|stop\|skip}/{room_id}` | Open at this hop; the core route is **Device or guest** | — | Transport proxies → core `/v1/admin/music/{action}/{room_id}`; `stop` passes its optional `?scope=group|room` on (a room in a group stops the whole group unless `scope=room`); its status passes through (a control that didn't happen is `502`/`409`/`503`, not 200). This hop asks for nothing (they are the video satellite's kiosk transport row), but the core route behind them takes the device tier — or a guest while the room is playing, for pause, resume and skip (never stop) — so the kiosk has to be paired for all its buttons to work (§3.7, [SECURITY_PRIVACY.md](SECURITY_PRIVACY.md)). Not covered by queue blocks (§3.5a); a guest ban covers a guest's presses. |
| `POST /api/music/previous/{room_id}` | **Device or guest** | — | Proxy → core `/v1/admin/music/previous/{room_id}`: back one song in the room's queue (the app's and the dashboard's previous while casting). Not a kiosk verb, so not open; a guest's press is passed through (the core decides) unless guests are off or the guest is banned. |
| `POST /api/music/library/reindex` | **Admin (Bearer)** | — | Proxy → core background reindex. |
| `POST /api/music/library/enrich` | **Admin (Bearer)** | — | Proxy → core background enrichment. |
| `POST /api/music/library/enrich/repair` | **Admin (Bearer)** | optional `{"requeue_disagreed": {"since", "until"}}` | Proxy → core: without a body, `410` (the repair is retired; use the re-match below); with the body, the requeue of tracks marked `disagreed` in a time window. |
| `POST /api/music/library/enrich/rematch` | **Admin (Bearer), security tier** | optional `{"apply": false}`, or `{"apply": true, "batch_id", "track_ids"?}` | Proxy → core re-match: the dry run (no body; changes nothing) or the apply of the list a dry run gave, or part of it (§2.8). `202` while the job runs: ask the status route. |
| `GET /api/music/library/enrich/rematch/status` | **Admin (Bearer), security read** | — | Proxy → core: the running or last re-match job and its answer (§2.8). |
| `POST /api/music/library/tag-changes/undo` | **Admin (Bearer), security tier** | `{"batch_id"}` | Proxy → core undo of one batch of song-recognition name changes (§2.8). `202` while the job runs. |
| `GET /api/music/library/tag-changes` | **Admin (Bearer), security read** | `?limit=` | Proxy → core list of recent batches of name changes (§2.8). |
| `GET /api/music/library-tools/duplicates` | **Admin** (Bearer or cookie) | — | Groups of copies of one song (V058): the same MusicBrainz recording id, or the same first artist and title with "Artist - " and bracketed upload noise taken off. `{"groups": [{"key", "kind", "label", "best_id", "members": [{"id", "title", "artist", "album", "duration_sec", "bitrate_kbps", "identity" (identified / tagged / untagged), "has_art", "path" (below the music folder), "playlists", "missing"}]}], "total", "kept"}`. `kind`: `same_recording` (every length within 3 s), `same_id_lengths_differ` (one recording id, lengths over 20 s apart), `different_length`. `best_id`: highest bitrate (within 5 % equal), then identified > tagged > untagged, then has art. Groups marked "Keep both" are left out until their members change. |
| `POST /api/music/library-tools/duplicates/resolve` | **Admin (Bearer)** | `{"keep_id", "member_ids"}` | Moves every member but `keep_id` into `.domovoi-trash/<time>/<path>` inside the music folder (never deletes); their playlist entries, favourite flag and listening history go to the kept copy; their library rows are removed. `{"moved": [ids], "failed": [{"id", "reason"}], "kept"}`; `400` when `keep_id` isn't a member, `404` when it is gone. |
| `POST /api/music/library-tools/duplicates/keep-both` | **Admin (Bearer)** | `{"member_ids"}` | Remembers the group as it is. `{"key"}`. |
| `GET /api/music/library-tools/trash` | **Admin** (Bearer or cookie) | — | Copies moved to the trash and not restored: `{"items": [{"id", "path", "title", "artist", "kept_track_id", "moved_at", "in_trash"}], "folder"}`. |
| `POST /api/music/library-tools/trash/{item_id}/restore` | **Admin (Bearer)** | — | Moves the file back and indexes it again with the names it had (not back into playlists). `404` nothing to restore; `409` the place is taken or the file is gone from the trash. |
| `GET /api/music/library-tools/review` | **Admin** (Bearer or cookie) | — | "Needs review": tracks song recognition didn't rename (`reason` `disagreed`: its answer didn't agree with the file's names or length; `low_confidence`: under the score), with the file's own names and length and up to 5 `candidates` (`title`, `artist`, `album`, `length_sec`, `score`, `sources`, `recording_id`, `release_group_id`, `source`). |
| `POST /api/music/library-tools/review/{track_id}/apply` | **Admin (Bearer)** | `{"index"}` (0-4) | Sets the candidate's names and MusicBrainz id like a hand edit (outcome `reviewed`: never recognised again); a year or genre the previous id brought is dropped and the year / genre fetch asks about the new one. `404` nothing waiting. |
| `POST /api/music/library-tools/review/{track_id}/skip` | **Admin (Bearer)** | — | Keeps the file's names; remembered. `404` nothing waiting. |
| `GET /api/music/library-tools/cover-art` | **Admin** (Bearer or cookie) | — | Cover Art Archive status: `{"enabled", "mode", "counts": {state: n}, "items": [{"track_id", "state" (written / cached / skipped), "note", "had_art", "written_at", "title", "artist", "album", "cover_v"}]}` (the latest 300; `cover_v` as on a library track, for a `?v=` cover URL). |
| `POST /api/music/library-tools/cover-art/check` | **Admin (Bearer)** | — | Since 1.5.0. Starts the read-only check of the files Domovoi wrote a cover into (before 1.5.0 the writer could drop ID3 frames; `domovoi/cover_art_check.py`, also `python -m domovoi.cover_art_check`) as one background job in the web process; while one runs, a second `POST` answers with it. Answers the job as `GET` does. It reads the files' tags and changes nothing. |
| `GET /api/music/library-tools/cover-art/check` | **Admin** (Bearer or cookie) | — | Since 1.5.0. The check job: `{"state" (idle / running / done / failed), "done", "total", "started_at", "finished_at", "error", "result"}`; `result` once done: `{"checked", "suspects", "missing_files", "unreadable", "groups": {"lost", "never", "unknown"}, "reasons": {"<group>:<reason>": names}, "kept": {"original_tag", "pictures", "none"}, "folders": [{"folder", "count"}], "group_folders": [{"group", "folder", "count"}], "items": [{"track_id", "path" (relative to the music folder), "folder", "group", "missing": ["title" / "artist" / "album" / "year" / "genre"], "names": {each missing name: {"group", "reason"}}, "lost_frames": [frame ids], "problem", "library": {each missing name: the library's value}, "state", "picture_snapshot", "original_tag"}], "truncated"}` (at most 1000 items, sorted by group, folder, path; the counts cover them all). `group` per name: `lost` (proof the tag had it: reason `original_tag`, `read_from_tag`, `not_file_name`), `never` (proof it didn't: `original_tag`, `no_tag`), `unknown` (`file_name`, `id3v1`, `renamed`, `musicbrainz`, `plugin`, `unreadable`); `empty_frames`: names whose ID3v2 frame is there but empty (the repair never replaces a frame, so it leaves these out); per file `lost` when any name (or a kept-tag frame) was lost, `never` when every name was never there, else `unknown`. `missing`: a title, artist or album the library has, or a year or genre the library read from that file's tag, that the tag lacks now. `lost_frames`: frames of the kept original tag (writes since 1.5.0) the file no longer has. Lyrics, ReplayGain and other frames lost by a write before 1.5.0 can't be detected. `picture_snapshot`: Domovoi kept the pictures it replaced (Undo can put them back); `original_tag`: it kept the whole original tag. |
| `POST /api/music/library-tools/cover-art/names/preview` | **Admin (Bearer)** | `{"track_ids": [int, ...]}` (1-1000) | Since 1.5.0. What putting names back would write, from the finished check's list (`409` before a check has finished): `{"digest", "files": [{"track_id", "path", "folder", "group", "names": {"title" / "artist" / "album": value}, "name_groups"}], "total", "names", "folders": [{"folder", "count"}], "groups", "name_groups", "maybe_new", "left_out": [{"track_id", "path", "reason"}]}`. Only MP3 files the check listed, whose tag reads, and only the title, artist and album it said the tag lacks. Changes nothing. |
| `POST /api/music/library-tools/cover-art/names` | **Admin (Bearer)** | `{"track_ids": [int, ...]` (1-1000)`, "digest"}` (the preview's) | Since 1.5.0. A one-off repair (`domovoi/cover_art_names.py`): starts one paced background job that appends those names to each file's ID3 tag (new `TIT2` / `TPE1` / `TALB` frames; an existing frame is never replaced; strict tag walk or the file is skipped; verified copy, one rename, read back in place, the previous tag put back on any difference). Each file's library row is read when its turn comes: a file whose names changed, or whose song moved to another file, since the check is skipped. While a names job runs, answers with it. Answers the job as `GET` does. `400` when no ticked file has a name to put back; `409` before a check has finished, or `"the list changed; review it again"` when the plan rebuilt now doesn't match `digest`. |
| `GET /api/music/library-tools/cover-art/names` | **Admin** (Bearer or cookie) | — | Since 1.5.0. `{"job": {"state", "kind" (write / undo), "run_id", "done", "total", "started_at", "finished_at", "counts": {"written" / "undone" / "skipped" / "failed": n}, "results": [{"track_id", "path", "outcome", "fields", "reason"}], "error"}, "runs": [{"run_id", "at", "files", "undone"}]}` (runs newest first, from the snapshots on disk). |
| `POST /api/music/library-tools/cover-art/names/{track_id}/undo` | **Admin (Bearer)** | — | Since 1.5.0. Takes the names the repair added out of one file: the tag as it was before when nobody changed it since, else only the added frames. `{"undone", "track_id", "fields"}`; `404` no such song or no names put into it; `409` it can't be done safely, or a names run or undo job is going. |
| `POST /api/music/library-tools/cover-art/names/undo-run` | **Admin (Bearer)** | `{"run_id": "<32 hex>"}` | Since 1.5.0. The same for every file of one run that isn't undone yet, as one paced job (answers the job; while one runs, the running one). `404` nothing left to undo; `422` not a run id. |
| `POST /api/music/library-tools/cover-art/{track_id}/undo` | **Admin (Bearer)** | — | Puts the file back as it was before Domovoi's first cover write (its whole original tag, for a write since 1.5.0 whose tag nobody changed since; else its own pictures back, or none), or drops Domovoi's own copy for a file it doesn't write; the song is then left alone. `404` nothing to undo; `409` the file can't be changed safely (read-only, changed, no record of the original). |

### 3.5a Music: the room queue (editable) and device names

The room queue is MPD's, shared by every client — as opposed to each client's
own player queue, which never leaves the device. This surface is what makes it
editable, and what answers "who put this on?".

Provenance lives in `room_queue_items`, keyed by `(room_id, MPD songid)`. The
read prefers the device's CURRENT name and falls back to the snapshot taken at
add time, so renaming a device relabels its queue entries while a device that
has since been forgotten still shows the name it used. Entries with no record
— voice commands, casts from before devices had names, anything that reached
MPD from outside Domovoi — return `added_by: null`, and the UI renders nothing
rather than guessing. `GET /api/music/now-playing` carries the same
`song_id` + `added_by` pair for whatever each room is currently playing
(`added_by` named only to a household credential, `null` otherwise).

**Guests:** the read, add, remove and move take
a caller with no credential while the room is playing — see the **Device or
guest** tier above. For a guest the read sets `guest: true` — when this hop sees no
credential, and also whenever the core says its answer went to a guest (a
`?device_token=` here is not forwarded, so it buys nothing) — shows no
household device names, ids or times (an entry a guest queued reads
`added_by: "a guest"`, never the name of a device whose id the guest
claimed), gives a blocked guest a generic `blocked_reason` rather than the
block's own message, and
answers a room that isn't playing with `200`, no items, `editable: false`
and `blocked_reason: "Pair this phone to change a room that isn't
playing"`, so the dashboard opens no pairing prompt for a look. A banned
guest reads `editable: false` too. Every dashboard request carries the
browser's self-asserted `X-Domovoi-Device-Id`, and the web hop forwards it,
the caller's `X-Requested-With` and its user agent (`X-Forwarded-User-Agent`)
to the core, which matches guest bans on the id, refuses a guest request
with neither custom header, and lists the guests it saw. For an **admin**
reader the read sets `admin: true` and gives each guest-added entry
`guest_device_id` and `guest_source` — what a ban takes.

| Method & path | Auth | Request | Response / purpose |
|---|---|---|---|
| `GET /api/music/queue/{room_id}` | **Device read or guest (core decides)** | `?device_id=` | The queue with provenance joined: `{room_id, items:[{song_id, pos, file, title, artist, album, duration_sec, added_by, added_by_device_id, added_at, guest_device_id, guest_source, playing, origin, reason_label, up_next_seq, track_id, artists, cover_v, cover_url}], current_song_id, editable, blocked_reason, guest, admin, session_id, autoplay, up_next, group}` (the Up next fields as the core's read; `group` as now-playing's — a member room's queue IS its host's, and edits to it are the group's). For an entry that is a library song, `artists`, `cover_v` and `cover_url` are the library track's (see `GET /api/music/library`); `[]` / `null` / `null` otherwise. `added_by_device_id` is an admin's (null for everyone else since 1.2.0: the household reads the device's name, and a device id is what "this is me" rides on). Reading is **never** blocked — a blocked device still sees what's on, and `editable:false` + `blocked_reason` say why it can't change anything. Reaps provenance rows whose songid has left the queue. |
| `POST /api/music/queue/{room_id}/add` | **Device or guest** | `{track_ids:[..], device_id, where?: "next" \| "end"}` | Add (`next`: right after the song playing; `end`, the default: before the room's Up next picks), then stamp provenance (a guest's: `added_by` "a guest", with its id and address kept for an admin). Proxy → core. `403` when the device is blocked here or the guest banned. |
| `POST /api/music/queue/{room_id}/remove` | **Device or guest** | `{song_ids:[..], device_id}` | Drop entries and their provenance rows. `403` when blocked or banned, or (core) for a guest naming the entry playing now. |
| `POST /api/music/queue/{room_id}/move` | **Device or guest** | `{song_id, to_position, device_id}` | Reorder. No DB write — provenance is keyed by songid, which is exactly why. `403` when blocked or banned. |
| `POST /api/music/queue/{room_id}/play` | **Device or guest** | `{song_id, device_id}` | Play that entry now: the real jump a queue row's tap does (the browser used to re-cast the rest of its copy, the app to move the entry up and skip). Proxy → core. `403` when blocked or banned, `404` when the entry is gone. |
| `POST /api/music/queue/{room_id}/save-playlist` | **Device** | `{name, device_id?}` | Save the room's queue, in order, as a new playlist. Each entry's file becomes its library song (the core's `track_id`); what isn't a library song (a stream, a podcast, an audiobook, a file the library doesn't know) is left out and counted, a song in the queue twice is saved once. `201 {playlist_id, name, saved, skipped, duplicates}`. `409` a playlist of that name exists, `422` nothing in the queue is a library song. Never a guest's (`401`). |
| `POST /api/music/queue/{room_id}/clear` | **Device** | `{device_id}` | Empty the queue and wipe the room's provenance; the room's Up next ends. `403` when blocked. Never a guest's (`401`). |
| `GET /api/music/groups` | **Device read** | — | Groups (V060, 1.3.0): `{groups: [{id, name, rooms}], shared: [{id, name, host_room, rooms, group_id, everywhere, listeners}]}` — the named groups and the shared queues playing now; `listeners` (1.5.0) the phones listening along to the host, `[{device_id, name}]`. Proxy → core `GET /v1/admin/music/groups`. |
| `POST /api/music/groups` | **Device** | `{name, rooms:[≥2 room ids]}` | Make a named group. `400` with a sentence in `detail`: name taken, a room's name, a place word ("everywhere"), a radio word ("station", "radio", "playlist", …), over 40 characters, an unknown room, fewer than two rooms. |
| `PATCH /api/music/groups/{id}` · `DELETE /api/music/groups/{id}` | **Device** | `{name?, rooms?}` | Rename or re-room a group; delete it (music playing in its rooms plays on). `404` unknown id. |
| `POST /api/music/groups/shared` | **Device** | `{host_room, rooms?:[..], group_id?, everywhere?, device_id?}` | Other rooms hear `host_room`'s music: the rooms listed, a named group's connected rooms, or every connected room. A room in another shared queue leaves it; joining pauses the room's own player. Answers the shared queue. `409` nothing plays in `host_room`, or no other room to share with. |
| `POST /api/music/groups/shared/join` | **Device** | `{room_id, host_room, device_id?}` | `room_id` hears `host_room`'s music (any room of a shared queue stands for its host). `409` nothing plays there. |
| `POST /api/music/groups/shared/leave` | **Device** | `{room_id}` | `room_id` leaves its shared queue and goes quiet; the others play on (when the host leaves, the queue moves to the earliest member). `{left, group}` (`group` null when it ended). `404` not in one. |
| `POST /api/music/groups/shared/{id}/end` | **Device** | — | End a shared queue: the other rooms stop, the host plays on. `404` unknown id. |
| `POST /api/music/listen/join` | **Device** | `{room_id, device_id}` | Listen along (1.5.0, `domovoi/music_listeners.py`; the dashboard uses the same three routes since 1.6.2, with its browser id as `device_id`): this phone plays the music of `room_id` itself, as a listener of its queue (never one of a shared queue's rooms). `200 {room_id, host_room, stream_url, state, group, listeners, heartbeat_sec}`: `host_room` the room whose player it hears (the room itself, or its shared queue's host); `stream_url` that player's live MP3 stream on the address the phone dialed (the web passes it on as `X-Forwarded-Host`), never on `MPD_HTTP_BASE`'s host: the apps refuse a stream that isn't on their house's own host; `state` `play` or `pause`; `group` the shared queue (as on now-playing) or null; `listeners` `[{device_id, name}]`, `name` "Sam's phone" (or "Sam's browser") for a device linked to a person, else the device's own name, else "A phone"; `heartbeat_sec` 15. A phone listening elsewhere moves. Refusals are `detail: {code, message}` (`message` a sentence the phone may show): `400 no_device` (`device_id` missing), `400 bad_device` (`device_id` isn't the devices tier's shape: a letter or digit, then 2–63 of letters, digits and `. _ : -`; checked at both hops), `404 no_such_room`, `409 no_player` (the room never connected), `409 nothing_playing` (its player isn't playing or paused), `409 too_many_listeners` (32 phones listen along already, house-wide; a phone already listening may still move). A room that stops or hands its queue on while the join is being answered is `409 nothing_playing` too. A `leave` from the same device that arrives while the join is being answered (a tab closing) wins, as if it had arrived just after: the join is answered as usual and no listener is kept. **A caller may only name itself** (1.6.2; join, leave and heartbeat): a request presenting a device key (`X-Domovoi-Device-Key`, or the browser's cookie) may name that device only; one presenting none may not name a device that has sent its key since it was given it, except an `android-` or `ios-` id (released apps send no key on these routes, so they are taken at their word). Refused: `403 not_your_device` (heartbeat: `listening: false`, `not_listening`), and the named device's listening is untouched. An admin may name any device. Never a guest's (`401`). Proxy → core. |
| `POST /api/music/listen/leave` | **Device** | `{device_id}` | This phone stops listening along; nothing changes in any room. `{left: "<host_room>"}`; `404 not_listening`, `400 no_device` or `bad_device` (same `detail` shape). |
| `POST /api/music/listen/heartbeat` | **Device** | `{device_id}` | Every `heartbeat_sec` while listening, in the background too. Always `200` (a missing or ill-shaped `device_id` is `not_listening`); `state` is the player's last known one when it doesn't answer: still listening, the join's fields plus `listening: true` (a different `stream_url` means the music moved to another room on a hand-off: switch to it); else `{listening: false, reason, message}`, `reason` one of `stopped` (a person stopped the host's music: "The music in Kitchen stopped."), `ended` (its queue ran out, or a skip went past its last song) or `not_listening` (left, no heartbeat for 60 s, or the core restarted and the phone sent none within 60 s of boot). A member room leaving its group, or the dashboard ending the shared queue, changes nothing for a listener. |
| `GET /api/music/queue-blocks` | **Admin (read)** | — | Every block: `[{id, device_id, device_name, room_id, note, created_at}]`. `room_id: null` = every room. |
| `POST /api/music/queue-blocks` | **Admin (mutation)** | `{device_id?, device_name?, room_id?, note?}` | Block a device from editing a queue. Needs at least one of id/name (`400` otherwise); `409` when that device is already blocked at that scope. |
| `DELETE /api/music/queue-blocks/{id}` | **Admin (mutation)** | — | Unblock. `204`; `404` unknown id. |
| `GET /api/music/guests` | **Admin (read)** | — | The guests that changed a room's music in the last 7 days, newest first (≤100): `[{device_id, source, user_agent, room_id, last_action, first_seen, last_seen, ban_id}]` — `ban_id` is the ban that covers that guest now, by id or by address. Recorded by the core (V023 `guests_seen`: at most 10 rows per address, deleted 30 days after last seen by the hourly `guests_seen_pruner`). |
| `GET /api/music/guest-bans` | **Admin (read)** | — | Every guest ban: `[{id, device_id, source, note, created_at}]`. |
| `POST /api/music/guest-bans` | **Admin (mutation)** | `{device_id?, source?, note?}` | Ban a guest from every room's queue edits and transport, matching its device id OR its address. Needs one of the two (`400`); `409` for a duplicate. Never affects a household credential. Household policy, not a security boundary. |
| `DELETE /api/music/guest-bans/{id}` | **Admin (mutation)** | — | Unban. `204`; `404` unknown id. |
| `POST /api/devices/register` | **Device** | `{device_id, name?, platform?, user_agent?, owner_person_id?, want_device_key?}` | Upsert this client's row and bump `last_seen_at`. `owner_person_id` (V035) is the app's "This phone belongs to" for this server: a `people.id`, or `null` to clear it; left out, the stored value stays (a browser never sends it); an id no person has is stored as nobody. Since 1.2.0 a registration that CHANGES the person follows the claim rules of `PUT /api/devices/{device_id}/person` with the registering device as the caller (and the `X-Domovoi-Claim-Key` it sends); one they refuse is not an error: the row keeps its person and the answer says which. One they allow answers `claim_key` once. A registration naming the person it already has, or none, touches neither the person nor the key. Voice help sends steps to the phones marked as the asker's (§3.18a). Idempotent — clients call it every boot (the dashboard only once it can pass this tier, again whenever a credential arrives, when the tab comes back, and every 2 minutes while it is visible; a refusal never prompts). `name` seeds the row only when it is NEW, so a client that always sends its platform default can't overwrite a chosen name. Answers the device's own row, `{device_id, name, platform, user_agent, first_seen_at, last_seen_at, shared_screen, owner_person_id, owner_person_name, owner_claimed_at, chats_follow, claim_key, device_key, device_key_ok}` (`chats_follow`, V133: this sign-in is confirmed, so its person's new chats are listed here and the ones made here follow them) (`claim_key` null except in the answer that minted it). **`device_key`** (1.5.0, V086) is the device's private-chats key, in the answer of the first registration of a row that has none **and asks for one** (`"want_device_key": true`: a client that keeps it; the dashboard always asks) and never again; a row that holds a claim (a claim key from "this is me") is minted its first key only when the registration also presents that claim key as `X-Domovoi-Claim-Key`, else `device_key` is null and `device_key_ok` false; a registration that doesn't ask (an app from before 1.5.0) mints none, so the updated app's first registration gets the key without pairing again; a browser also gets it as the `domovoi-device-key` cookie (HttpOnly, SameSite=Strict); an app keeps it in secure storage and sends `X-Domovoi-Device-Key` on every `/api/chat*`, `/api/help/deliveries` and `/ws/state` request (and phone-grant request). Only its SHA-256 is stored. `device_key_ok` says whether the key this request presented is this row's (null without V086): `false` on a row that has a key means the key is lost, and the client should start over under a new device id — `shared_screen` is how the dashboard (and the Android app, which registers once it is paired or its live connection is up, again when either changes, and every 2 minutes while it is on screen) learns an admin marked it a shared screen. `400` malformed id. |
| `PUT /api/devices/{device_id}/person` | **Device**, then the claim rules | `{person_id \| null}` | "This is me" (2026-11-12): set the person this phone or browser is, or `null` for nobody in particular; answers the device row. What it plays is then that person's listening history (§3.5e), and it may clear that person's history. The rules (`web/backend/api/devices.py` `claim_decision`): an admin (Bearer, or a box before setup) may set or clear any device's person, which wipes the device's claim key; otherwise only the device itself (the path id must be the id the caller names itself by: the registration cookie, `X-Device-Id`, `X-Domovoi-Device-Id` or `?device_id=`) may change whose it is. A device that is nobody's may claim a person nobody has claimed; one another device already has is `403 {detail, code: "claimed_elsewhere", approval: {available}}` (1.5.0: ask that person's devices, `POST /api/devices/{device_id}/claim-requests`, when `available`; else an admin's yes; the dashboard offers both). A claimed device acts as its person, so claiming the same person again, switching to someone unclaimed or letting go (`null`) needs its claim key in `X-Domovoi-Claim-Key` (`403` without it); a claim from before keys may only claim the same person again, and since 1.5.0 only from a caller presenting the row's device key (`403 claim_needs_approval` otherwise, R7-CHAT-1). **When the device itself claims, the answer carries `claim_key` once** (url-safe, 43 characters; the server keeps its SHA-256 only): keep it, and send it to act as the person. A new claim issues a new key; letting go, an admin's change and marking the device shared wipe it. Changing another device's person is `403`, and so is a row that holds a device key named by its id alone, without that key (round 7 final R7F-CLAIMS-1: "only that phone or browser itself, or an admin"), or a keyless row that is nobody's and owns private chats named by its id (it gets its first device key through a yes first, `POST /api/devices/{device_id}/claim-requests` `{kind: "device_key"}`, or an admin sets its person); a registration (`POST /api/devices/register` with `owner_person_id`) for such a row leaves its person as it was. A shared screen is nobody's: `409`, to an admin too (unmark it first; marking one clears its person and key). A keyed device naming itself without its device key (an app too old to send it, a browser whose key cookie is gone) is refused with `403 {detail, code: "device_key_missing", update_app}` (since 1.5.1; `update_app` true for a phone, whose app should say "Update the Domovoi app"; an app that doesn't know the code shows `detail`). `404` unknown device or person, `503` on a database without V051. |
| `PATCH /api/devices/{device_id}` | **Device** | `{name}` | Rename. Whitespace is collapsed so two names can't look identical yet block differently. `404` if the device has never registered. |
| `PATCH /api/devices/{device_id}/shared-screen` | **Admin (mutation)** | `{shared_screen: bool}` | Mark a device as a shared screen (the kitchen tablet), or back to a personal one; answers the device row. Admin tier on purpose — the device's own household token is refused (`401`/`403`), so a device cannot un-share itself through this route. Presentational only: what the dashboard's Home hides on a shared screen (calendar titles and locations, a reminder's text, problem rows) is readable by the tablet itself, which is paired — and the problem rows (`/api/health`) are readable with no credential at all — an unpaired browser (a private window on the tablet included) is never masked, and the flag belongs to a self-asserted device id kept in the browser's storage — clearing it, or registering under a new id, gives an unmarked device. The device learns a change on its next register (at most about two minutes while the page is open). Marking a device shared also drops the person it was claimed for (a shared screen is nobody's). Leaves `last_seen_at` alone. `404` unregistered, `400` malformed id, `503` on a database without V014. |
| `GET /api/devices` | **Admin (read)** | `?limit=200` | The device roster, most-recently-seen first, each row with its `shared_screen` flag. Admin-gated: it's an inventory of what's on the network. Feeds the blocklist editor and the shared-screen toggle, so an admin picks a device from a list instead of typing an id. |
| `GET /api/devices/android-app` | Open | — | Settings → Phones & browsers → **get the Domovoi app** (2026-10-15): `{join_url, join_problem, release, apks, ready}` — the server's join page without a room code (`<core>/join`, or `null` with `join_problem` when this server's address is not on the home network) and the core's public `GET /v1/android-app` (`unreachable: true` when the core doesn't answer). Open, like the page it points at. The Android app's "a newer app is available from your server" notice reads it too (2026-10-16, `android/…/update/AppUpdate.kt`; a room-mode phone reads the core's `GET /v1/android-app` instead). |
| `POST /api/devices/{device_id}/claim-requests` | **Device**, then the asker rules | `{person_id}` (kind `claim`, the default), `{kind: "device_key"}`, or `{kind: "new_person", name}` | **Claim approval** (1.5.0, V090, `web/backend/api/claim_requests.py`). *claim*: "be this person too" when another device has them; the caller must BE the device in the path, proven by its **device key** (`X-Domovoi-Device-Key` or the HttpOnly cookie), not a shared screen, not blocked, and one of the person's other devices must hold a device key. `201` `{id, kind, person_id, status: "pending", collected: false, created_at, expires_at, answered_at, match_code, proposed_name}`; `200` the same request while one waits. *device_key*: confirm a keyless row's first device key (it has a person or chats: R7-CHAT-1) or a lost one; the caller names itself by its id; the `201` carries `device_key` once, inactive until a yes, which then proves the asker on its reads (and, as the cookie, a browser's). *new_person*: "Someone new" on Home: a nobody's device asks to add a person by `name` (cleaned: 1-60 printable characters, `422` otherwise); only an admin answers; with People → "New people can add themselves" on, the person is created and the device claimed in this answer (`status: "approved", collected: true, claim_key, device`). Refusals `{detail, code}`: `403 claim_needs_admin` (an unproven or keyless caller, or nobody of theirs can say yes), `403 claim_blocked` (a "no" in the last hour), `403 claim_key_required` (it is someone else's and can't prove it), `409 claim_not_needed`, `409 shared_screen`, `409 claim_request_pending`, `409 person_exists` (`people: [{id, name}]`: "There's already a Sam. Is that you?"), `429 too_many_requests` (more than 3 asks in 10 minutes from this device), `429 too_many_from_here` (new_person only: more than 5 in an hour from one network address, whatever device ids it uses; checked before anything else), `429 too_many_waiting` (new_person only: 20 such asks already wait for an admin, house-wide). Request views carry `expires_in` (seconds left). A request waits 5 minutes for an answer; a new_person one (since 1.5.1) until an admin answers or the asker cancels, at most 7 days. Fires `claim_request` `{person_id, request_id}`. **A signed-in admin** (a live Bearer, never the cookie or the pre-setup window; flag `admin_adds_self`) asking `claim` or `new_person` from the device itself is not asked to wait, needs no device key and meets no ask limits: the answer is the collected one above (`201`, `claim_key`, `device`), and an unproven browser gets its device key as the cookie. Only a nobody's device (`409 claim_not_needed` otherwise). |
| `GET /api/devices/{device_id}/claim-requests` | **Device**, the device itself | — | Since 1.5.1. The device's own open `claim` and `new_person` asks, newest first (waiting, or approved and not yet collected), in the shape below, so a browser that reloaded or a phone that restarted takes a days-long "Someone new" ask up again. Proof: its device key; anyone else `[]`. A `device_key` ask comes back on the registration's `device_key_pending` instead. |
| `GET /api/devices/{device_id}/claim-requests/{id}` | **Device**, the asker only | — | The asker's own request (poll every 3 s at first; the dashboard slows to 30 s after 2 minutes and 60 s after 30, and reads at once on `claim_request_answered`). The first read after a yes to a claim or new_person **collects**: the device is linked and its claim key minted exactly as `PUT /person` does, and that answer alone carries `claim_key` and `device` (the device row); later reads say `collected: true`. A collected claim reads `status: "approved"`. Proof: its device key for a claim or new_person ask, the key it was handed for a device_key ask; anyone else `404`. An approved claim not collected within 10 minutes reads `expired`; an approved new_person one within 7 days (the phone may have been off when the admin said yes). |
| `DELETE /api/devices/{device_id}/claim-requests/{id}` | **Device**, the asker only | — | Cancel a waiting request (the approvers' cards go): the request with `status: "cancelled"`; again answers it again; one answered or run out `409 claim_request_closed`. Fires `claim_request`. |
| `GET /api/people/{person_id}/claim-requests` | **Device read**, then a device linked to that person (proven by its device key, not a shared screen) or an admin (a live Bearer, or the dashboard cookie; never the pre-setup window) | — | The person's waiting requests for the approval card: `[{id, kind, person_id, proposed_name, asker_device_id, asker_name, asker_kind, created_at, expires_at, match_code, replaces_key, admin_only}]`. `match_code` is `null` on every `kind: "device_key"` row, a first key or a replacement (the approver types it from the asking device, never reads it), and the 4 digits on `claim` and `new_person` rows. `replaces_key`: a device_key ask under an id whose row has a key: a yes signs out the device that uses it now; `admin_only`: only an admin may say yes (every `replaces_key` row: key replacement is admin-only since the round 7 final pass). `403 claim_not_approver` otherwise. |
| `POST /api/claim-requests/{id}/answer` | **Device**, then the same approvers (never the asker) or an admin (a live Bearer only) | `{answer: "yes" \| "no", code?}` | The first answer wins (one conditional UPDATE): `200 {id, status: "approved" \| "denied"}`; a later one, or one after it ran out or was cancelled, `409 claim_request_closed`. A "no" blocks that (person, device) pair for an hour. A yes to a device_key ask makes the asker's key the row's device key (replacing exactly the lost one), only while the row is still the request's person's (`409 claim_request_closed` otherwise); every yes to a device_key ask (a first key or a replacement) needs `code`, the 4 digits the asking device shows (missing or wrong: `403 claim_code_mismatch`, "N tries left"; the fifth wrong one closes the request, `409 claim_request_closed`, and the asker reads `status: "closed", closed_reason: "too_many_wrong_codes"`); no `code` is needed from a live admin Bearer on the asking browser itself, proven by the ask's new key in the device-key cookie and `X-Domovoi-Device-Id` naming the asker; a live admin yes that sends no `code` and only names the asker there, or only holds that key, is `409 claim_code_needed`, not counted; for one that `replaces_key` only an admin with a live Bearer may say yes (`403 claim_needs_admin` to anyone else, checked before the code, so their try isn't counted); the device holding that key may answer `no` with its own device key. A `no` from whoever presents a device_key ask's own new key takes the ask back (`200 {id, status: "cancelled"}`, nothing blocked). A yes to new_person creates the person (`409 person_exists` if the name was taken meanwhile). Fires `claim_request_answered` `{request_id, device_id}` and `claim_request`; a replacement ask fires `device_key_replace_requested` `{device_id, request_id}` when made. `403 claim_not_approver`, `404` unknown id. |
| `GET /api/admin/claim-requests` | **Admin (read)** | — | `{requests: [the approver row + person_name + this_browser (the caller is proven to be the asker; for a `device_key` row, by the cookie and header that let it say yes without the code)], total, new_person_waiting, blocks: [{person_id, person_name, device_id, device_name, until}]}`. `requests` is the oldest 100 waiting asks at most; `total` is how many wait; `new_person_waiting` how many of them are "Someone new" asks. |
| `POST /api/admin/claim-requests/decline-new` | **Admin**, a live Bearer (never the pre-setup window) | — | "No to all" (Settings → Phones & browsers): every waiting "Someone new" (`new_person`) ask is declined at once, `200 {declined: N}`; other kinds wait on, and nothing is blocked (a "Someone new" no names no person). Each asker hears `claim_request_answered` and reads `denied`. `403 claim_needs_admin` without a live admin Bearer. |
| `GET /api/claim-requests/waiting` | **Device read** | — | Since 1.5.1. `{admin_waiting, latest_at}`: how many waiting requests only an admin can say yes to (new_person, a device_key for a row with no person, a key replacement) and when the newest was made (`null` with none). A count and a time only: no name, code, person or device, for the dashboard's "Someone is waiting for an admin to say yes · sign in" and an admin phone's notification. The caller's own asks (its device id) never count, nor one that ran out. Re-read on `claim_request`. |
| `DELETE /api/admin/claim-blocks/{person_id}/{device_id}` | **Admin (mutation)** | — | Lift a "no"'s wait: `{cleared: bool}`. |
| `GET /api/people/{person_id}/devices` | **Device read**, then the person's proven device or an admin | — | People → the person → Devices: `[{device_id, name, platform, kind, last_seen_at, linked_at, linked_by: "approval" \| "this_is_me" \| "admin", approved_by_name, approved_by_admin, approved_at, has_device_key, chats_follow, this_device}]`. `403 claim_not_approver` otherwise. |
| `GET /api/people/self-add` | **Device read** | — | People → "New people can add themselves": `{on}` (off by default). |
| `PUT /api/people/self-add` | **Admin (mutation)** | `{on}` | Turn it on or off: `{on}`. |
| `GET /api/admin/devices/{device_id}/earlier` | **Admin (read)** | — | "This phone has earlier chats under an old id": the ids that own chats and look like this device's earlier life, `[{device_id, name, platform, last_seen_at, newest_chat_at, why: ["same_person" \| "same_platform" \| "not_seen_recently" \| "no_device_row"], counts}]`. Nothing moves on a read. `409` for a shared screen. |
| `GET /api/admin/devices/move-preview` | **Admin (read)** | `?from_device_id=&to_device_id=` | `{from_device_id, to_device_id, counts}`: `chats`, `chat_messages`, `draft_versions`, `photo_deliveries`, `listens`, `playback_positions`, `video_positions`, and `chats_hidden_on_target` (private chats made under a person the target isn't). |
| `POST /api/admin/devices/move` | **Admin (security tier: a live Bearer, `501` before setup)** | `{from_device_id, to_device_id}` | Re-point every device-owned row (the counts above; a resume position the new id already has stays) from the old id to the new one in one transaction, and write the audit line: `{moved, move: {id, from_device_id, to_device_id, from_name, to_name, moved_by, counts, moved_at}}`. The old row stays; away keys, phone admin grants, phone calendars and blocks don't move. `400` the same id, `404` an unregistered target, `409` a shared screen. |
| `GET /api/admin/device-moves` | **Admin (read)** | `?limit=50` | The moves, newest first. |

**The registration answer and keys (R7-CHAT-1, recovery).** A row's FIRST
device key is not minted from the household token alone when the row has a
person or owns chats: the answer is `device_key: null, device_key_ok: null,
device_key_pending: {reason: "person" | "chats", person_id, person_name,
has_chats, via: ["approval", "admin"] | ["admin"], approval: {available},
request}` and the client works keyless until a yes (the device_key ask
above). A row with a key the registration didn't present answers
`device_key_ok: false` with `device_key_pending.reason: "lost"` (and `via`
gains `new_id` only when the row has no person and no chats): recover under
the same id; never start over by itself. "This is me" again for the same
person on a row with no claim key, without the row's device key, is `403
{detail, code: "claim_needs_approval"}`. The claim route's refusal for a
person another device has is `403 {detail, code: "claimed_elsewhere",
approval: {available}}` (the words keep "already claimed by another phone
or browser"); a change that takes the device away from a person answers
`refresh: "full"` and `admin_ended: true` (owner decision 2026-11-30: the
device's phone admin grant, and the admin session the request presents
when the device made the change itself, are revoked; not on the first claim
of a device that was nobody's), and every change of a device's person fires
`device_owner_changed` `{device_id, owner_person_id}` (the new person, null
when released) on `/ws/state`. A registration never mints a new device key
for a row that has one. Private chats follow
the device AND the person they were made under (`chat_threads.owner_person_id`,
V090): see SECURITY_PRIVACY.md. The full contract the apps build on is the
design note CLAIM-APPROVAL.md.

`device_id` is **required** on every edit and optional only on the read. Not
because it proves anything — it is self-asserted — but because a blocklist
anyone evades by omitting the field is no control at all, and leaving it out is
far easier than claiming someone else's id. A missing `device_id` on an edit is
a `422`.

**The block also covers the routes that replace a queue:**
`POST /api/music/play`, `/play-track`, `/play-tracks` (the browser player's
cast) and `/play-playlist` answer `403` with the block's message for a blocked
device, before the core is asked. There `device_id` is optional — no client
sends it on those routes yet — and the caller is identified as the Files and
Documents doors identify it: the body's `device_id`, then `X-Device-Id`,
`?device_id=`, then the `domovoi-device-id` cookie every browser carries from
`POST /api/devices/register`. A caller that names itself nowhere (today's
Android app, which keeps no cookie jar and sends no `X-Device-Id`) is not
identified, so no block matches it. **Not covered, by decision:** the transport
verbs — pause, resume, stop, skip, previous. They move the playhead through
what is queued rather than changing it, they are the kiosk's buttons, and a
block on them would hold only for a caller that volunteered its id.

A block matches on device **id** OR device **name**. Both matter: the id
survives a rename (the obvious way to slip a block), the name survives a
reinstall (new id, same household label). Creating a block from the roster
fills both. A name block can only catch a device whose name the server knows —
an id it has never seen has no name to compare, so it passes.

**This is household policy, not a security boundary.** A `device_id` is
self-asserted by the client over a trusted LAN, exactly like the rest of the
daily tier, so someone determined can claim a different one. It reliably keeps
a known device out of a queue; it is not a defence against an attacker.
Managing blocks is admin-gated precisely so it can't be undone from the device
it was applied to. See [SECURITY_PRIVACY.md](SECURITY_PRIVACY.md).

### 3.5b Music: "also called" names

Other names the household says for a library artist, album or song — a
nickname, how a styled name is actually said, a name speech-to-text keeps
hearing — so "play <name>" finds the right thing (table `library_aliases`,
migration V019). The track drawer shows them as an editable list per target
(the song, each of its artists, its album), and the voice can teach them too:
"when I say X I mean Y" / "forget that name" / "what else is Y called"
(handler `music_alias`, band 295).

* **One row per name → target.** A target can have any number of names; a
  NAME means exactly one thing in the household. Names are compared by their
  spoken key (`spoken_names.alias_key`: case, punctuation and spelling-out are
  ignored, so "Gramps", "gramps!" and "GRAMPS" are one name).
* **A name already meaning something else is a question, never a second
  meaning:** `409` with `{"detail": {"code": "alias_taken", "existing":
  LibraryAlias, "can_replace": bool, "message": str}}`; the dashboard asks
  "Replace it?" and, on yes, POSTs again with `replace: true` (which moves the
  existing row to the new target). The same name for the same target is a
  `200` no-op.
* **A name MAY take over another library name** (a song title taught to mean
  an album): the answer's `shadows` lists what it now plays instead of, and
  the resolver prefers a household name on an exact tie. MusicBrainz names
  (the opt-in lookup) never do, and never displace a household name.
* **Who may remove or replace what:** an admin anything; anyone a MusicBrainz
  name (removing one hides it — `suppressed` — so the next lookup does not add
  it back); a paired device the names IT added, by the device id its request
  carries (the dashboard's `domovoi-device-id` cookie or `X-Device-Id`); a
  voice speaker the names the same recognized person added (or, unrecognized,
  ones added by voice from the same room). Everything else is `403` "Only an
  admin can remove a name someone else added." A device id is self-asserted,
  exactly as for the queue blocks above: **household policy, not a security
  boundary.** A client that sends no id (the Android app today) adds names
  only an admin can remove.

`LibraryAlias` = `{id, alias, alias_key, target_type: artist|album|track,
target_key, target_name, target_artist_key, target_track_id, source:
manual|voice|musicbrainz, created_by_kind: admin|device|voice|system, added_by,
created_at, suppressed, can_remove}`. `added_by` is "admin", the adding
device's name, "voice in <room>" or "MusicBrainz" — never another device's raw
id, and the device's NAME only for a caller on the device tier (a device token,
an admin Bearer, the dashboard cookie or the pre-setup grace): an open read
with no credential gets "a device" instead, since `GET /api/devices`, the
inventory those names come from, is admin-only. `can_remove` is for the caller
of THIS request.

| Route | Tier | Body / query | Notes |
|---|---|---|---|
| `GET /api/music/aliases` | Open | `?target_type=&target_key=&track_id=&source=&include_suppressed=false&limit=200&offset=0` (`limit` ≤ 500) | `{items:[LibraryAlias], total}`, household names first. |
| `GET /api/music/aliases/for-track/{track_id}` | Open | — | The drawer in one call: `{track:{id, title, aliases}, artists:[{name, key, credit, aliases}], album:{name, key, artist_key, artist_name, aliases}\|null}`. One `artists` row per performer in the credit; a credit that reads like one band's name ("Earth, Wind & Fire" — only `,` `&` `;` between at most four parts) also gets a row for the whole credit, first, with `credit: true`. `404` unknown track. |
| `POST /api/music/aliases` | **Device** | `{alias, target_type: artist\|album\|track, target_name?, target_artist_name?, target_track_id?, replace=false}` | `201 {status: "added"\|"replaced", alias, shadows:[{type, name}]}`; `200 {status: "exists", ...}`; `409 alias_taken` (above); `403` replacing someone else's; `404` the target is not in the library (an album with `target_artist_name` must have a track whose primary artist is that artist); `422 {"detail": {"code": "empty"\|"too_long"\|"nothing_to_say"\|"already_its_name", "message"}}` — a name is 1–120 characters after trimming (control and format characters — NUL, a right-to-left override, zero-width ones — are dropped first), says at most 240 characters' worth of spoken key (a long run of digits reads as many words: `too_long` too), and the target's own library name is not another name for it. |
| `DELETE /api/music/aliases/{alias_id}` | **Device** | — | `204`. A MusicBrainz name is hidden, a household one deleted. `403` someone else's (admin only); `404` unknown or already hidden. |
| `GET /api/music/aliases/status` | Open | — | The Stats card: `{household, musicbrainz, suppressed, fetch:{enabled, state, artists_total, checked, matched, no_match, ambiguous, errors, aliases_added, last_lookup_at, last_error}}`. Counts come from the database; `enabled` / `state` / `last_error` from the core's snapshot key `music_alias_fetch` (`enabled: null, state: "unknown"` until the core reports one). |

Every write is a plain database write: the core's spoken-name resolver sees it
on its next request through a cheap library/aliases fingerprint (a voice add
drops the fingerprint in-process, so "play <name>" works on the very next
turn).

### 3.5c Music: lyrics

Lyrics for the library's songs (migration V021: table `track_lyrics`, view
`track_lyrics_shown`), which the dashboard's and the app's players show for
what is playing — line by line, the current line highlighted, when they are
timed; as plain text otherwise. The core fills the table: its local scan reads
a `.lrc` next to each song (same base name, any case) and the lyrics inside the
file (ID3 `USLT` / `SYLT`, Vorbis `LYRICS` / `UNSYNCEDLYRICS`, the MP4 lyrics
atom, `WM/Lyrics`, APE `Lyrics`; LRC-formatted text counts as timed), and, only
when switched on, its LRCLIB lookup adds timed lyrics for songs that have none
of their own (and may save them as a Domovoi-marked `.lrc` beside the song).
What is SHOWN is decided by the view, never by the client: the owner's own
`.lrc` first, whatever it holds; then timed lyrics beat plain ones, and within
each kind the song's own tags beat LRCLIB.

**Household tier only — Device read** (the household token in `X-Device-Token`
or `?device_token=`, an admin Bearer, the dashboard cookie, or the pre-setup
grace); a bare request is `401`. Unlike `/api/music/library`, `/now-playing`
and `/cover`, which stay open and carry no lyrics, nothing here answers an
open page — the kiosk display (`display.html`) never shows lyrics. Lyrics are
the household's own copy of copyrighted text for its own songs. Every answer,
the refusals included, carries `Cache-Control: no-store`. On a database that
has not taken V021 every route answers `503 {"detail": "lyrics are not set up
on this server yet"}`. Nothing here writes, and no error body or log line
carries a lyric.

| Route | Tier | Notes |
|---|---|---|
| `GET /api/music/library/{track_id}/lyrics` | **Device read** | One song's `LyricsDoc` (below). `404 {"detail": "track N not found"}` when the track is not in the library; `422` for an id that is not a positive 32-bit integer. |
| `GET /api/music/now-playing/{room_id}/lyrics` | **Device read** | What the room plays and where, with its lyrics, in one read — the room's MPD read (the same as `GET /api/music/now-playing`) plus the doc: `{room_id, state: play\|pause\|stop, track_id, elapsed_sec, duration_sec, read_at, line_index, lyrics: LyricsDoc\|null}`. `track_id` and `lyrics` are null when nothing plays or the song is not a library track (a stream). `line_index` (only for timed lyrics, else null) is the last line whose `t` is at most `elapsed_sec` × 1000, `-1` before the first. `read_at` is the server's clock right after the MPD read — informational: a client carries the position forward from when IT received the answer, since the two clocks need not agree. `404` for a room that is not provisioned. |
| `GET /api/music/lyrics/status` | **Device read** | The Music page's Jobs card: counts from the database merged with the core snapshot's `lyrics` and `lyrics_index` keys (§2.5): `{tracks, scanned, with_lyrics, synced, plain, instrumental, by_source: {sidecar, embedded, lrclib}, lrclib: {enabled, state, asked, found, not_found, instrumental, skipped, errors, due, next_retry_at, rate_limited_until, paused_until, last_error}, lrc_files: {enabled, written, exists, edited, deleted, failed, last_error}, scan: {state, unscanned, last_pass_at}, index: {state, pending, indexed}, search_enabled}`. `next_retry_at` is the earliest LRCLIB retry of a "not found"; `lrc_files.enabled` is the LRCLIB lookup on AND "Save lyrics as .lrc files" on; `lrc_files.last_error` the most frequent reason a `.lrc` could not be saved (`permission`, `outside_music_dir`, `io`, `name`); `index.pending` the songs whose words are not searchable yet. States, `due`, the timers and the switches come from the core; until it has reported, the states read `"unknown"` and the switches `null`. Counts and short codes only — never a title or a lyric. |

`LyricsDoc` = `{track_id, status: synced|plain|instrumental|none, checking,
source: sidecar|embedded|lrclib|null, source_label, lines: [{t, text}]|null,
text|null, updated_at}`:

* `status` — `synced` (timed `lines`, and the same words as plain `text`),
  `plain` (`text` only), `instrumental` (LRCLIB says the song has no words) or
  `none`;
* `lines` — `t` in milliseconds from the start of the song, the file's
  `[offset:]` already applied, in time order; `text: ""` marks an
  instrumental gap;
* `checking` — Domovoi is still looking: the song has no lyrics row yet, the
  local scan has not read its files yet, or nothing is shown while the LRCLIB
  lookup is on, has not asked about the song, and the file is there;
* `source_label` — where the shown words came from, in words: `from <the .lrc's
  file name>`, `from the song file` or `from LRCLIB`.

**Realtime.** `WS /ws/state` (household tier, §1.5) pushes `lyrics.changed`
with a digest of the table — `{count, with_lyrics, synced, asked, lrc_written,
index_pending, max_updated, fetch_state, scan_state, index_state}` (`{}`
without V021) — whenever it moves (the core's lyrics workers bump
`updated_at` on every change they make). Counts and states only, never a
title and never a lyric: it tells the Jobs card, and a player that is still
"looking for lyrics…", to read again.

### 3.5e Music: listening history

`web/backend/api/music_listens.py`, `domovoi/music_listens.py`, V051.
One `music_listens` row per LIBRARY song a
player played, written when it ends: `{track_id, person_id, room_id |
device_id, player: room|browser|android|ios, session_id?, origin:
explicit|list|auto, started_at, played_sec, duration_sec, outcome:
finished|skipped|stopped}`. `finished` = 90 % or more played (whatever
ended it), else `skipped` when a skip ended it, else `stopped`. A room's
rows are written by the core's `up_next_extender` worker (the listen logger; each room's player
read every `playback_sweeper_interval_sec`; a skip from any room skip path
stamps the song); a browser's and a phone's by the player itself, through
the route below. Kept `music_listens_keep` ("Keep listening history":
`365` days by default, `90`, or `off` = record nothing and delete what is
kept; the `music_listens_pruner` worker, and at once on a save). Who may
see and clear what: docs/SECURITY_PRIVACY.md, "Listening history".

Whose a listen is (`person_id`, null = the household): a room's, the
identified voice that last started music there, or the claimed person of
the phone or browser that last replaced its queue (`play`, `play-track`,
`play-tracks`, `play-playlist`; `music_room_listeners`); a phone's or
browser's, the `listener_person_id` it names, else the household when it
says `as_household`, else the person the device is claimed by
(`PUT /api/devices/{device_id}/person`, §3.5a); a shared screen's are
always the household's. A room's record holds only for the music it
started: once the room stops, later songs are the household's until
someone starts music again, and 30 minutes stopped forgets it. Forgetting
a person deletes their listens. Saving "Don't keep" prunes at once and once
more a minute later.

| Method & path | Auth | Request | Response / purpose |
|---|---|---|---|
| `POST /api/music/listens` | **Device** | `{listens: [{track_id, device_id, listener_person_id?, as_household?, session_id?, origin?, started_at, played_sec, duration_sec?, outcome, player?}]}`, 1 to 200 rows | `{accepted, dropped, recording}`. A batch with a malformed row is `422` whole (an outbox should drop it), and so is one in which a device played longer in total than the time since its earliest row began. `played_sec` is the time really heard (pauses and seeks left out, never padded up to the length). The server works `outcome` out again from `played_sec` and `duration_sec` (`finished` at 90 % or more); of the player's own word only `skipped` and `finished` (the song ran to its own end, however little of it was heard) are kept. A shared screen's rows are the household's whatever `listener_person_id` says. A device adds at most 3,000 listens a day; past that its rows are dropped. Dropped, not refused: a start more than 7 days old or more than 10 minutes ahead of the server, a song the library doesn't have, a row already recorded (the same device, song and start time: a batch sent again after its answer was lost lands once). `origin` defaults to `explicit`; `player` to the device's registered platform (`android`, `ios`, else `browser`). `listener_person_id` is self-asserted within the household (an id nobody has is the household). Under "Don't keep" nothing is recorded: `{accepted: 0, recording: false}`. |
| `GET /api/music/listens/summary` | **Device read** | — | `{keep, keep_label, keep_days, choices: [{value, label}], total, oldest_at, household, people: [{person_id, name, listens}]}`: the setting (`keep_days` null for `off`) and counts, never a song. The setting is the core's live value (its snapshot). |
| `DELETE /api/music/listens/people/{person_id}` | **Device**, then the person's own device or an admin | — | Clear one person's listening history (each person clears their own): `{deleted}`. Allowed to an admin (Bearer, or a box before setup) and to a phone or browser claimed as that person that is not a shared screen (the caller named by the registration cookie, `X-Device-Id`, `X-Domovoi-Device-Id` or `?device_id=`), sends its claim key in `X-Domovoi-Claim-Key` (constant-time compare), and claimed more than 10 minutes ago. Anything else: `403` saying why — "only Alex's own phone or browser, or an admin, can clear Alex's listening history", the say-"this is me"-again sentence for a claim from before keys, "can't prove it is Alex's" for a missing or wrong key, "less than 10 minutes ago" for a fresh claim (the dashboard then offers the admin password). `404` for a person nobody has. The household's rows and other people's stay. |
| `POST /api/music/listens/delete-all` | **Admin, security tier** (`501` before setup) | — | Delete every listen, everyone's and the household's, and forget whose each room's music is: `{deleted}`. |

The setting is written like any other: `PATCH /api/config/editable` with
`music_listens_keep` (§3.9).

A listen that names an Up next session (`session_id`) of the same device
also feeds that session (§3.5f): it moves its drift seeds and applies its
early-skip rule, whatever "Keep listening history" says.

### 3.5f Music: Up next (browsers, phones and rooms)

`web/backend/api/up_next.py`, `domovoi/up_next/` (engine, `store.py`,
`service.py`, `rooms.py`), V053 (Up next). When a
library song plays in a browser or a phone, the web keeps a session for
that device that hands out songs like it; the player adds them to its
queue as `auto` items, after every song somebody asked for. One active
session per device or room (a new start ends the one before; ended
sessions are deleted after 30 days).

**Rooms.** A room's session lives in the core, which refills the
room's own queue as it plays (the `up_next_extender` worker, docs/ARCHITECTURE.md):
nobody calls `next` for a room (`409`). Every way a room starts playing
starts or ends its session: `play-track` (and `POST …/sessions` with a room
target) — `list` or `library`, the song and its first batch queued at once;
`play-tracks` — the caster's session moved, or a `continue` session armed;
voice "play <song>" / "play something" — `library`, for the person who
spoke; voice "play <artist>" / "<album>" — `continue`, armed; a playlist
(`play-playlist`, voice "play the <name> playlist", 2026-11-12) — the whole
playlist as the queue, `continue` armed with the playlist as its source.
Anything else that replaces the room's queue (a stream; a podcast), a
clear, a stop once it played, or two hours paused or stopped ends it. The room's queue read (`GET /api/music/queue/{room}`)
marks each pick (`origin: auto`, `reason_label`, `up_next_seq`) and names
the session (`session_id`, `autoplay`, `up_next`); `PATCH` (Autoplay off:
the waiting picks leave the room's queue on the extender's next look, a
list keeps itself) and `feedback` (`less_like_this`: the artist's waiting
picks leave it the same way, never the song playing) work on a room's
session like a phone's — any household phone or browser may change it,
unless an admin blocked that one from the room's queue (`403`). The
extender trims the queue to 50 songs behind the current one.

Modes: `list` (a song clicked inside a list: the rest of that list,
weighted toward songs like the ones playing; with autoplay on, a list of
50 songs or more goes round again reshuffled, and a shorter one plays
once and then the session turns into `continue`, so the next picks come
from the whole library with their own reasons; with autoplay off it
stops at the list's end), `library` (a
song on its own: similar songs from the whole library by quota, same
artist / era / genre / played together / wildcard), `continue` (a whole
list played on purpose: nothing until it is nearly over, then like
`library`, seeded by the list).

Whose mix it is (`person`, null = the household): the
`listener_person_id` the start names, else the household when it says
`as_household`, else the person the device is claimed by unless it is a
shared screen. Self-asserted within the household. A caller that names
itself (`X-Domovoi-Device-Id`, `X-Device-Id`, the registration cookie,
`?device_id=`) acts on its own device's sessions only: `403` otherwise.

`Session` = `{id, target: {kind: "device", device_id}, mode, autoplay,
person: {id, name} | null, seed: {track_id, title, artist, label, list:
{kind, name} | null}, picks: [Pick], batch_no, have_through_seq, ended}`.
`Pick` = `{seq, track_id, title, artist, album, duration_sec, reason_code,
reason_label, why, status, mpd_song_id, batch_no}`; `why` (1.3.0, V056) is
"why this song?" in plain words, said from the signals the picker really
used — what made it a candidate, then the scoring factor that lifted it
most, if one did ("same artist as the last song · not played in 4
months", "from the 90s, like the song you started with · you play this
often"); null for a pick made before 1.3.0. The room queue's auto items
carry the same `why`; `reason_code` is
`same_artist`, `same_era`, `same_genre`, `played_together`, `wildcard`,
`similar_artist` or `from_list`; `reason_label` is what the queue shows
(`same artist`, `90s`, `from 1997-ish`, `soul`, `from road trip`,
`played together`, `wildcard`) and never names a person. A list pick's
label says what it shares with the song the session started from, else
`from <list>`.

| Method & path | Auth | Request | Response / purpose |
|---|---|---|---|
| `POST /api/music/up-next/sessions` | **Device** | `{target: {kind: "device", device_id} \| {kind: "room", room_id}, start: {track_id, context?} \| {context, whole_list: true, track_id?}, listener_person_id?, as_household?, autoplay?}`; `context` = `{kind: playlist\|album\|artist\|genre\|ids, ref?, track_ids?, name?}` (`ref`: a playlist id, `"<artist>\|<album>"`, an artist's name, a genre key; `track_ids`: up to 500, for `ids`; `name`: what the queue calls the list, a playlist's own name is read from the database) | `Session` with its first batch (`list`, `library`; none for `continue`). A **room** target plays the song in that room through the core's `play-track` (it replaces the room's queue: the queue block applies, `403`) and answers the room's session; a whole list for a room is `422` (cast it with `play-tracks`). `404` for a song or playlist nobody has, `422` for a malformed start or a person nobody has, `403` for another device's target. |
| `GET /api/music/up-next/sessions/{id}` | **Device read** | — | `Session` with the picks still waiting (`status` `queued`). `404` for an unknown id. |
| `POST /api/music/up-next/sessions/{id}/next` | **Device** | `{have_through_seq}` (the highest seq the player holds) | `{batch_no, picks, ended, removed, mode}`. `mode` is the session's mode after this answer: a `list` shorter than 50 songs that has played out comes back `continue` (its picks are library picks; the queue's head reads "more like <list>"). **Idempotent:** picks after `have_through_seq` already handed out come back as they were (the earliest such batch), so a retried request never skips one; otherwise the next batch is drawn. `removed`: the seqs the session took back ("less like this", two early skips of one artist), for the player to drop. `ended` true and no picks once there is nothing more (autoplay off outside a list, a list played out with autoplay off, a session a new start replaced). |
| `POST /api/music/up-next/sessions/{id}/feedback` | **Device** | `{seq \| track_id, kind: skip\|less_like_this\|remove, played_sec?, duration_sec?}` | `{removed}`. `remove`: that pick out. `less_like_this`: its artist (a track with no artist: that track) is out for the rest of the session, and every waiting pick by them is taken back. `skip`: within 30 s demotes the artist ×0.3 and its first genre ×0.6 for the session; a second early skip of one artist excludes it (its waiting picks come back in `removed`). Session-only: nothing here outlasts the session. |
| `PATCH /api/music/up-next/sessions/{id}` | **Device** | `{autoplay?, listener_person_id?}` (`listener_person_id: null` = the household; left out = unchanged) | `Session`. Autoplay on again restarts a list that stopped at its end. The new listener counts from the next batch. |
| `POST /api/music/up-next/sessions/{id}/move` | **Device** | `{target: {kind: "room", room_id} \| {kind: "device", device_id}}` | Casting: the session carries on on another player — to a room after the cast (`play-tracks` can do both in one call: `up_next_session_id`; the room's own session ends, the core finds the picks in its queue by their files), or back to this device when playback comes home (only to the device asking: `403` otherwise). A device's session moves only at that device's request. `409` for an ended session. `Session`. |
| `GET /api/music/up-next/room/{room_id}` | **Device read or guest (core decides)** | — | The room's active `Session`, or `null`. Read like the room's queue: open to the household, and to a guest while the room plays; a guest's leaves `person` out. |

**Queue history (1.4.0)** (`web/backend/api/up_next_history.py`; the
dashboard's Settings → Household → Queue history, `#settings/queue-history`,
one session at `#settings/queue-history/<session id>`). Looking back at
what Up next picked and why, in every room, browser and phone. **Read-only**
(nothing here writes, ends or deletes a session or a pick) and **admin
only** (`require_admin_read`: a Bearer, or the dashboard cookie, so a
download link works from a tab; the household device token is `401`).
It reads only what is kept: an ended session and its picks are deleted 30
days after it ended (`ENDED_KEEP_DAYS`, unchanged; the answer says when as
`kept_until`, null while the session runs). Each pick that played or was
skipped is joined with the listening history: the session's `auto` listens
of the same song, paired in order (the first such pick with the first such
listen); `listen` is null for a removed or unreached pick, and for every
pick while the household keeps no listening history.

| Method & path | Auth | Request | Response / purpose |
|---|---|---|---|
| `GET /api/music/up-next/history` | **Admin read** | `room?` (one room's only), `limit` / `cursor` / `offset` (the paging contract: default 50, max 200) | `{sessions, kept_days, total, limit, has_more, next_cursor, offset?}`, newest first. Each session: `{id, target: {kind: room, room_id, name} \| {kind: device, device_id, name}, mode, mode_words, person: {id, name} \| null, started_at, last_active_at, ended_at, kept_until, seed: {track_id, title, artist, list: {kind, name} \| null}, picks, played, skipped, removed}`. |
| `GET /api/music/up-next/history/{id}` | **Admin read** | `limit` / `cursor` / `offset` over the picks | `{session, summary, picks, total, limit, has_more, next_cursor, offset?}`. `picks` in the order they were made: `{seq, batch_no, track_id, title, artist, album, year, duration_sec, reason_code, reason (the code in plain words: "same era"), reason_label (the chip the queue showed: "60s"), why, seed: {track_id, title, artist} \| null (the song it followed), status (played\|skipped\|removed\|queued), status_words ("not reached" for queued), listen: {played_sec, duration_sec, outcome, started_at} \| null}`. `summary` covers the whole session on every page: `{picks, played, skipped, removed, not_reached, listened_sec, distinct_artists, closest_repeat: {songs, artist, from_seq, to_seq} \| null (the two closest picks of one artist, that many songs apart; 1 = back to back), reasons: [{code, words, count}], decades: [{decade ("1990s" or "unknown"), count}]}`. `404` for an unknown or deleted session. |
| `GET /api/music/up-next/history/{id}/download` | **Admin read** | `format=csv\|json` (default csv) | The whole session as a file (`Content-Disposition: attachment`, `up-next-<where>-<date>.<ext>`). CSV: one row per pick, columns `seq, title, artist, album, year, reason_code, reason, reason_label, why, seed_title, seed_artist, status, played_sec, duration_sec, outcome, listened_at`; a cell that starts like a spreadsheet formula gets a leading `'`. JSON: `{session, summary, picks}`, the shapes above. `404` / `422` (another format). |

**How picks are weighed (1.3.0).** Inside each bucket a song's weight is
favourite × personal affinity × **freshness** × **popularity** × the
session's early-skip demotions. Freshness leans a little toward songs not
heard in a while (×0.7 heard today up to ×1.3 for 90 days or never, by
the listener's listens, else the household's; a nudge, not a filter).
Popularity (×0.9–×1.2, how a song stands among its artist's songs on
ListenBrainz) and `similar to <artist>` wildcards come from what the
core's background `listenbrainz_fetch` worker stored (V056): **choosing
songs never calls the network**, and with nothing stored (switches off,
or never online) the mix is the library's alone.

**The Music mix** (`web/backend/api/music_mix.py`, `domovoi/up_next/mix.py`;
Settings → Household → Music mix). Two five-step sliders instead of
weights: `discovery_favorites` (1 = Discovery: a wider freshness range;
3 = the default; 5 = Favorites: a narrow one, more weight on play count)
and `close_wander` (1 = Stay close: few wildcards, lists follow the song
they started from; 5 = Wander: many wildcards); `autoplay`, the default a
new session takes when its start doesn't say (rooms, browsers, phones);
`list_repeat_min` (20–500, default 50), "no repeats within N songs": a
shorter list plays through once, then similar songs follow. A person may
set their own sliders (`people.music_mix`): sessions for that listener
use them, the household's otherwise. The two internet switches are core
settings (`music_similar_artists_enabled`, `music_popularity_enabled`),
changed with `PATCH /api/config/editable` (admin); `internet` reports them
as the core last did (null while it hasn't).

| Method & path | Auth | Request | Response / purpose |
|---|---|---|---|
| `GET /api/music/mix` | **Device read** | — | `{discovery_favorites, close_wander, autoplay, list_repeat_min, steps: [1..5], list_repeat_min_range: [20, 500], internet: {similar_artists, popularity, state}, people_with_own_mix: [person id]}` |
| `PUT /api/music/mix` | **Admin** | any of `{discovery_favorites, close_wander, autoplay, list_repeat_min}` (the rest stay) | The new mix, as `GET`. `422` out of range. |
| `GET /api/people/{id}/music-mix` | **Device read** | — | `{person_id, override: {discovery_favorites?, close_wander?} \| null, uses: {discovery_favorites, close_wander}}` (`null` = uses the household's). `404` for a person nobody has. |
| `PUT /api/people/{id}/music-mix` | **Admin, or that person's own device** (`owner_person_id`, not a shared screen; `403` for any other) **with its claim key** in `X-Domovoi-Claim-Key` (since 1.5.0; an admin needs none) | `{override: {discovery_favorites, close_wander} \| null}` | As `GET`; `null` goes back to the household's. The person's device without a matching key (none sent, an old one, or a claim from before keys): `403` `{detail, code: "claim_key_required"}`. |

### 3.5c1b Photos and videos: media understanding (1.5.0)

Settings → Chat & AI → Photos and videos (`web/backend/api/media_understanding.py`,
`domovoi/media_understanding/`, V078). The core catalogues the image and
video files of every Files library by `stat()` alone (`media_catalog`, a
walk an hour or after a rescan): images and videos in Pictures, plugins'
media libraries and removable drives; videos only in Videos, Music,
Audiobooks, Podcasts and Documents (album covers and scanned pages are not
photos). A root inside another library's is left out, so no file is
catalogued twice and works through them in the background
(`media_understanding`): chat videos first, then the backlog in the night
window (the household's quiet hours) and, by day, only new arrivals after
10 minutes without a voice turn, at a 1:1 duty cycle. Every model step
gives way to a voice turn; reads go through a 20 MB/s bucket; helper
programs run at `nice 19` and `ionice -c 3`. Photos, videos, faces and places are
analysers on that runner (below and §3.5c1c).

The switches live in `household_settings` key `media_understanding`:
`enabled` is on for a new install and off for a house that upgraded until
an admin turns it on; `faces` and `places` are off by default. Turning
faces off deletes every face and group (`confirm_delete_faces: true` when
there are any; the denylist of forgotten faces stays); turning it on
starts the one-time pinned model fetch (§3.5c1c). Turning `places`
("Use photo locations") off deletes every stored GPS position and place
name and rebuilds those photos' search text (`confirm_delete_places: true`
when there are any); turning it on makes the core fetch the GeoNames town
list once (pinned by SHA-256, never under internet access "No") and read
the photos' positions again. Excluding a library or a folder in one
deletes what was worked out about it (captions, tags, text, transcripts,
summaries, faces, with their groups worked out again, places and the
search words) and the walker never catalogues it again; a file deleted
through Files, in any library, loses its results at once. Changes fire
`media_understanding.changed` on `/ws/state`.

| Method & path | Auth | Request | Response / purpose |
|---|---|---|---|
| `GET /api/media-understanding` | **Device read** | — | `{settings: {enabled, faces, places, paused, run_now, frame_cap_mode: "auto"\|"manual", frame_cap}, frame_cap_range: [3, 1000], ai_on, progress: {photos: {total, done, left, failed}, videos: {…}, phase: "off"\|"paused"\|"idle"\|"working"\|"waiting_for_window"\|"waiting_for_memory", waiting_for_voice, rescan_requested, benchmark: {model, s_per_frame, frames_per_s, tier: "cpu"\|"gpu", vram_bytes, measured_at} \| null, updated_at}, estimate: {seconds, nights}, face_count, places: {count, ready, problem, fetch_error}, libraries: [{id, label, present, kinds: ["image"\|"video"…]}], excluded: [{library_id, prefix}]}`. `libraries`: every library the catalogue walks, then any it still has results for that isn't there now (an unplugged drive: `present: false`, `label` its id, `kinds: []`), so that one can be excluded too. |
| `PUT /api/media-understanding/settings` | **Admin** | any of `{enabled, faces, places, frame_cap_mode, frame_cap}`, plus `confirm_delete_faces`, `confirm_delete_places` | `{settings}`. `422` malformed (a manual cap is 3–1000); `409` turning faces off while faces are saved, without `confirm_delete_faces`, or locations off while photos have one, without `confirm_delete_places`. |
| `POST /api/media-understanding/pause` | **Admin** | `{paused: bool}` | `{settings}`. Pausing also ends Run now; the item under way stops at its next step and carries on later. |
| `POST /api/media-understanding/run-now` | **Admin** | — | `{settings}`: ignore the night window until the backlog is done (still voice first, still capped). `409` while understanding is off. |
| `POST /api/media-understanding/rescan` | **Admin** (1.5.0 security review) | — | `{ok: true}`: the core walks the libraries at its next look (within a minute). |
| `POST /api/media-understanding/excluded` | **Admin** | `{library_id, prefix: "Folder/Sub", confirm_delete: bool}`: any id in `libraries` (`""` prefix = the whole library) | `{library_id, prefix, deleted}`: the rows (and results) deleted. When the folder has catalogued files, `confirm_delete: true` is required: without it `409` `{detail: {message, files}}` (`files`: how many would lose their results) and nothing changes. `404` unknown library, `422` a path with `.`/`..`. |
| `DELETE /api/media-understanding/excluded?library_id=&prefix=` | **Admin** | — | `{ok: true}`; the next walk catalogues the folder again (any excluded row, its library present or not). `404` when it wasn't excluded. |

**Photos (slice 2).** Each photo gets two stages: `photo_date` (EXIF
`DateTimeOriginal`, with `OffsetTimeOriginal` when present, else the
household's wall clock; else the file's time; EXIF GPS saved only while
`places` is on, with the town it is in, named on the server from the
GeoNames town list: `place_name`, in `search_doc` at weight B) and `photo_caption` (one call to the vision slot,
`ollama_vision_model`, with Ollama structured output
`{caption, tags, has_text}` on a 768 px copy; Tesseract reads the text
only when `has_text` is true; with AI features off, Tesseract reads every
photo and keeps a reading of 70 % confidence or more, and the stage is
`skipped` with `ai-off`). Results are in `media_frames` (`idx` 0,
`at_s` null) and the item's `search_doc` (tags A, captions B, text C,
names D, `english`). Captions out of date go back in the backlog (night
window only): when AI is turned on, the photos done with it off; when the
vision model changes, those whose caption (`media_items.vision_model`)
another model made. Only the caption stage reruns; Tesseract's text is
kept.

| Method & path | Auth | Request | Response / purpose |
|---|---|---|---|
| `GET /api/media/search?q=&kind=&from=&to=&limit=&offset=&cursor=` | **Device read** | `q` (≤ 300 chars): words, a kind ("photos", "videos") and a time ("last summer", "July 2024", "Christmas", "2023", "yesterday", "last month"; a month, season or holiday without a year means every year's); `kind` `image`\|`video`; `from`/`to` `YYYY-MM-DD` (household days, `to` included); `limit` 1–100 (40); `offset` | `{query: {words, kind, when, at_home}, items: [{id, library_id, path, name, kind, analysed, state: "pending"\|"running"\|"done"\|"failed"\|"skipped", taken_at, date_from: "photo"\|"file", might_show, tags, has_text, text, place, near_home, score}], more, has_more, next_cursor}`; `cursor` (the page before's `next_cursor`) stands in for `offset`, so the dashboard's Photos grid loads as it scrolls. `place`: the town the photo was taken in ("Portland, Oregon, United States"), only while `places` is on, so "photos from Portland" finds it by its words; `near_home`: within 10 km of the Home location (null when locations are off or no Home location is set), and "at home" / "near home" in `q` keeps only those (`query.at_home`). Never a coordinate; a device marked as a shared screen gets `place` and `near_home` null and no "at home" filter. All words must match (`websearch_to_tsquery`: quotes for a phrase, `-word` to leave one out) in the captions, tags, text and names, or in the file and folder names by trigram (so a file not looked at yet is found by its name). Ranked by text score, then date taken, newest first. While **Understand photos and videos** is off, words match file and folder names, and the photo's town while **Use photo locations** is on (no AI: EXIF and the offline town list; never on a shared screen), and `might_show`, `tags` and `text` are empty (1.6.0). A file not seen at the last look (kept for its grace period in case it comes back) is left out (1.6.0). `might_show`, `tags` and `text` (≤ 500 chars) are untrusted text a model or OCR made: show them as text, never HTML, and a caption as "Might show: …". Thumbnails: `/api/images/thumb`. `422` for a bad `kind`, date, range or `limit`; `500` `{detail: "the search failed"}` when the search itself fails. **The words are never logged:** the access log's request line for this route has `q` blanked (`q=<words>`) at every log level, DEBUG included (`domovoi/log_privacy.py` `ALWAYS_BLANK_PATHS`), and a failure logs only the kind of error. |
| `GET /api/media/items/{item_id}/details?frames_from=&frames_limit=&segments_from=&segments_limit=` | **Device read** (1.5.0, the Photos Info sheet; `web/backend/api/media_details.py`) | `frames_limit` 1–500 (100), `segments_limit` 1–1000 (200), `*_from` offsets | Everything the house worked out about one photo or video: `{id, kind, name, folder, library_id, library, path, size_bytes, duration_s, taken_at, date_from: "photo"\|"file", missing, understanding: {on, faces_shown, places_shown}, analysis: {state: "pending"\|"running"\|"done"\|"failed"\|"skipped", stage, error_code, attempts, analysed_at, vision_model, frame_pass, stages: [{analyser, state, error_code, pass_kind, capped}]}, might_show, tags, text, text_cut, place?, faces?, favorite, can_like, can_organize, liked_by?, albums, similar}`, and for a video also `frames: [{at_s, might_show, tags, text}]`, `frames_page`, `transcript: [{start_s, end_s, text}]`, `transcript_page` (each page `{offset, limit, total, more, next}`: pass `next` as `*_from` for the rest) and `summary: {text, suggested_title, model} \| null`. `text` (OCR) is cut at 5,000 characters (`text_cut`), a summary at 10,000, faces at 200. **Gates:** a guest `401`; `place` (a town's name, never a coordinate) only while **Use photo locations** is on and never on a device marked as a shared screen; `faces` only while **Recognize faces** is on and never on a shared screen. Otherwise the key is left out and `understanding` says so. Faces follow the `/api/faces` tiers: `[{person_id, name, confirmed, group_id, at_s, end_s}]` (`name` null for an unnamed group, `confirmed` false for a suggestion); a face in a hidden group only for an admin (with `hidden: true`), left out and uncounted for anyone else. Never an embedding, a centroid or a box. Captions, tags, OCR text, transcripts, summaries and file names are untrusted text returned as stored: show them as text, never HTML, and a caption as "Might show: …". `404` unknown id; `422` a page past its cap. |
| `GET /api/media/items/details?library_id=&path=&frames_from=&frames_limit=&segments_from=&segments_limit=` | **Device read** (Media ▸ Videos' Info button) | as above, plus `library_id` and `path` (the file's place in its library) | The same answer as `/api/media/items/{item_id}/details`, found by the file's library and path, for a list that names files rather than catalogue rows. `404` `{detail: "not catalogued yet"}` when the catalogue hasn't got the file (understanding off, or the folders not walked yet). |
### 3.5c1c Faces and people (1.5.0)

`web/backend/api/faces.py`; the data and the grouping in
`domovoi/media_understanding/faces.py` (tables `media_faces`,
`face_groups`, `face_denylist`, V078). Faces are found only while the
`faces` switch is on (§3.5c1b; off by default, admin); turning it on makes
the core fetch the two pinned models once and queue the photos again.
Every route below answers `409` while faces are off (except `/status`),
`401` to a guest, and `403` to a device marked as a shared screen (an
admin's Bearer included). No answer carries an embedding or a centroid;
there is no export route.

A face row: `{face_id, item_id, library_id, rel_path, kind: "image"|"video",
at_s, end_s (both null for a photo; in a video one row is an appearance, from the first sighting, `at_s`, to the last, `end_s`, sightings under 30 s apart, the best look kept), box: [x, y, w, h] (fractions of the picture),
quality, group_id, person_id, confirmed, suggested}`. `suggested` = put
under a person by the grouping, not yet confirmed.

| Method & path | Auth | Request | Response / purpose |
|---|---|---|---|
| `GET /api/faces/status` | **Device read** | — | `{enabled, models_ready, fetch_error, faces, people}` |
| `GET /api/faces/people?more=` | **Device read** | — | `{people: [{id, name, faces, confirmed, group_id}], groups: [{group_id, hidden: false, faces}], shown_min_faces: 3}`: named people, and unnamed groups of 3 or more faces (`more=true`: all of them). Never hidden groups. |
| `GET /api/faces/hidden` | **Admin** (on the device tier) | — | `{groups}`: the hidden groups. |
| `GET /api/faces/groups/{group_id}?limit=&offset=` | **Device read**; a hidden group **admin** | — | `{group_id, person_id, hidden, faces: [face row]}`, confirmed first then by quality. `404` unknown. |
| `GET /api/faces/people/{person_id}/items?confirmed=&kind=&limit=&offset=&cursor=` | **Device read** | — | `{person_id, items: [{item_id, library_id, rel_path, kind, taken_at, moments: [at_s…], appearances: [{at_s, end_s}…], confirmed, faces}], has_more, next_cursor}` (`cursor`: the page before's `next_cursor`, in place of `offset`): every photo and video the person is in, newest first; `appearances` are when they are in a video, first to last sighting, in time order, and `moments` each appearance's start (where a hit opens the player; the search hook for "photos of Sarah"). |
| `POST /api/faces/groups/{group_id}/name` | **Device**; a group that already has another person, or a hidden group, **admin** | `{person_id}` or `{name}` (a new name makes a face-only person; an existing one, case aside, is that person) | `{group_id, person_id, faces}`: the group's faces become the person's, confirmed (except faces already said not to be them); a person who already has a group gets them in it. `409` a name two people share. |
| `POST /api/faces/face/{face_id}/confirm` | **Device**; **admin** to move a face that is already someone else's (suggested, confirmed or in their group) or one in a hidden group | optional `{person_id}` | `{face_id, person_id, group_id}`: "yes, this is them". Without `person_id`, the face's suggested person; `409` when it has none. |
| `POST /api/faces/face/{face_id}/not-this-person` | **Device** | — | `{face_id, rejected_person_id, group_id}`: the face leaves the person, is never suggested for them again, and is grouped again. On a face CONFIRMED for a named person: an admin, or that person's own phone or browser under the "forget my face" claim rules (claim key, not a shared screen, claimed over 10 minutes ago and before the face was found); anyone else `403` (security review round 7, R7-ROUTE-9). A suggestion stays any household device's. `409` a face that is nobody's. |
| `POST /api/faces/groups/{group_id}/hide` | **Device** to hide; **admin** to unhide | `{hidden: bool}` | `{group_id, hidden}`. `409` hiding a named person's group. |
| `POST /api/faces/merge` | **Device**; **admin** when any group is a named person's or hidden | `{into: group_id, groups: [group_id…]}` (≤ 50) | `{group_id, person_id, merged}`: one group; two named people become `into`'s person (faces only: voice and memories untouched). |
| `POST /api/faces/split` | **Device**; **admin** when the faces are a named person's or in a hidden group | `{face_ids: [id…]}` (≤ 500, one group) | `{group_id, from_group_id, faces}`: a new unnamed group; the faces are pinned there, and never suggested again for the person they left. |
| `POST /api/faces/people/{person_id}/forget` | **Admin**, or **that person's own device** (`owner_person_id`, not a shared screen, claimed over 10 minutes ago **and before the person's oldest confirmed face**; a person with no confirmed face: admin only) **with its claim key** in `X-Domovoi-Claim-Key` | — | `{person_id, faces, groups, denylisted}`: their faces and groups deleted, one averaged embedding (tied to nobody) added to the denylist so they aren't learned again, and chat replies that showed their photos lose the results and the words. Photos and the `people` row stay. `404` unknown person; `403` anyone else. |
| `GET /api/faces/denylist` | **Admin** (on the device read tier) | — | Since 1.5.0. `{entries: [{id, model, created_at}]}`: the forgotten faces. Never the signature. |
| `DELETE /api/faces/denylist/{entry_id}` | **Admin** | — | Since 1.5.0. `{deleted, requeued}`: undo a "forget my face". Photos with no face left are looked at again for faces, so the person can be learned again. `404` unknown entry. |

The nightly re-group (in the night window, once a night) never moves a
confirmed face. The video analyser uses
`faces.VideoFaces.start(item_id)` / `.frame(at_s, image, ctx=)` per
keyframe; for search, `faces.items_for_person` and
`faces.person_ids_with_faces(name)`.

### 3.5c1d Photos organizing (1.6.0)

`web/backend/api/photos_organize.py`; the queries in
`domovoi/media_understanding/organize.py`; design note PHOTOS-ORGANIZE.
Data (V105): `photo_albums`, `photo_album_items`, `photo_favorites`
(person, photo), `photo_parked`, `household_settings.photos`.

**Who sees what.** Reads are the device read tier, writes the device tier:
a guest gets `401` on every route. "Linked" means a phone or browser that
proved itself with its device key, belongs to a person and is not a shared
screen (`chat_memory.device_person`). A **private album** ("Only me") is
visible to its owner alone: anyone else, the admin and a shared screen
included, gets `404` for it (the same answer as an album that doesn't
exist), and its name and membership appear in no other answer (album
lists and counts, a photo's albums, details, More like this, Memories).
**Shared screens and unlinked browsers** view household albums but change
nothing (owner, 2026-12-03): making an album, adding or taking out photos
is a person's own linked phone or browser, or an admin (`403`
otherwise; answers carry `can_create`, `can_change_items`, `can_edit`).
On a shared screen Favorites and Places are `403`
there, no answer carries a place, and More like this ignores people and
places. **Favorites** are each person's own: only a linked device hearts
(`403` otherwise); the household sees who liked a photo. Every photo in an
answer has the shape of `/api/media/search`'s items without `score` and
`near_home`; never a coordinate. **Photos only** (owner, 2026-12-06): no
list here ever holds a video, phone camera clips included (they live on the
Videos page), and no album cover is one. Files in their grace period
(`missing_since`) are left out everywhere. Every paged list (Timeline,
Favorites, an album, a place) also answers `total`: how many the whole
list holds (a month jump's: from that month down), the same on every page.
More like this has none (it ranks as it goes, at most the 300 closest).
While **Understand photos and videos** is off, no caption, tag or text is
in any answer.

| Route | Tier | Body / query | Response |
|---|---|---|---|
| `GET /api/photos/timeline?month=YYYY-MM&cursor=&limit=` | **Device read** | `limit` 1–100 (40); `month`: start at the end of that month (household days) | `{items, has_more, next_cursor, total}`: date taken (the file's time when nothing better is known), newest first, the id breaking ties. The cursor is a keyset (`"<epoch µs>.<id>"`), so new arrivals never shift a page. `422` a bad cursor or month. |
| `GET /api/photos/months` | **Device read** | — | `{months: [{year, month, count}]}`, newest first, on the household's clock: the month jump. |
| `GET /api/photos/favorites?person_id=&cursor=&limit=` | **Device read**; shared screen `403` | `person_id`: whose ("Liked by"), the caller's own when left out | `{person: {id, name, me}, items, has_more, next_cursor}`. `422` no `person_id` from an unlinked device; `404` unknown person. |
| `GET /api/photos/favorites/people` | **Device read**; shared screen `403` | — | `{people: [{id, name, count}], me}`: everyone who has liked something. |
| `PUT` / `DELETE /api/photos/items/{item_id}/favorite` | **Device**, linked only (`403` otherwise) | — | `{id, favorite, liked_by: [{id, name}]}`. Idempotent. `404` unknown photo; `422` on `PUT` for a video ("Only photos can be hearted"; taking an old heart off one still works). |
| `GET /api/photos/items/{item_id}/albums` | **Device read** | — | `{id, albums: [{id, name, private}], favorite, can_like, liked_by?}` (`liked_by` left out on a shared screen). |
| `GET /api/photos/albums` | **Device read** | — | `{albums: [{id, name, private, count, can_edit, can_change_items, mine, cover: {id, library_id, path, kind} \| null}], can_create, can_make_private}`: the albums the caller may see. 1.6.0: each album also has `follows: {friend_name, their_title} \| null` (an album that follows a friend house's: `can_change_items` false, and adding or taking out photos answers `409`), `shared_with: [friend name]` and `shared_with_friends: [{id, name}]` (only to people who can see the album). `GET /api/photos/items/{id}/albums` gains `received: {friend_name, can_copy} \| null`. |
| `POST /api/photos/albums` | **Device**: a linked device or an admin, never a shared screen (`403`) | `{name (1–80), private: bool}` | The album. `private: true` needs a linked device (`403`). |
| `GET /api/photos/albums/{album_id}?cursor=&limit=` | **Device read** | — | `{album, items, has_more, next_cursor}`. `404` unknown or not the caller's to see. |
| `PATCH /api/photos/albums/{album_id}` | **Device**: a private album's owner; a household album's maker (linked) or an admin; never a shared screen | `{name?, private?, cover_item_id?}` | The album. Making a household album private: its maker only. The cover must be a photo in the album. |
| `DELETE /api/photos/albums/{album_id}` | as PATCH | — | `{ok, id}`. Deletes the album, never a file. |
| `POST` / `DELETE /api/photos/albums/{album_id}/items` | **Device**: a household album, a linked device or an admin; a private one, its owner; never a shared screen or an unlinked browser (`403`) | `{item_ids: [≤ 500]}` | `{added \| removed, album}`. `404` not visible, or deleted while the request was on its way. `POST`: `422` when any id is a video ("Only photos go in albums"); nothing is added. |
| `GET /api/photos/places` | **Device read**; shared screen `403`; `409` while photo locations are off | — | `{places: [{name, count, cover}], at_home: {count} \| null, no_town}`. |
| `GET /api/photos/places/items?name=\|at_home=true\|no_town=true&cursor=&limit=` | as above | one of the three | `{items, has_more, next_cursor}`. |
| `GET /api/photos/memories?year=` | **Device read** | `year`: that one day, all of it (≤ 200) | `{date, groups: [{year, years_ago, count, title, items (≤ 12)}]}`: photos (not videos) whose own EXIF date is today's month and day in an earlier year, on the household's clock. `title`: "3 years ago", a household album holding most of the day, and the town when places may be shown; never a person, never a private album. |
| `GET /api/photos/items/{item_id}/similar?cursor=` | **Device read**; `409` unless Understand photos and videos and AI features are on | `cursor`: the page before's `next_cursor` | `{id, items (with an integer score), has_more, next_cursor, capped}`: up to 30 photos like this one, by shared tags (300 each, ≤ 5), smart words (400 × rank), visible albums (400, ≤ 2), people (500, ≤ 3; faces on, not a shared screen), the town (300; places on, not a shared screen) and a nearby date (up to 300 within 30 days); at least 300; `score` then id, descending. The cursor is the ids already shown (sorted, delta-encoded, base64url), so a page never repeats one whatever changes between pages; at most 300 (`capped`). `422` a malformed cursor or one past 300; `404` a video or unknown id. |
| `GET /api/photos/settings` | **Device read** | — | `{memories_on_home}` (off by default). |
| `PUT /api/photos/settings` | **Admin** (`require_admin_mutation`) | `{memories_on_home: bool}` | The same. |

`/api/media/items/{item_id}/details` gains `favorite` (the caller's own
heart), `can_like`, `can_organize` (may add it to an album; both false for a video; and while
understanding is off its captions, tags, text, a video's frames,
transcript and summary, and faces, are left empty), `liked_by` (not on a shared screen), `albums` (the
visible ones) and `similar` (More like this is on offer).

**Excluded folders and albums.** Excluding a folder deletes its catalogue
rows; just before, the files' album memberships and hearts are kept aside
(`photo_parked`, with the file's size and fingerprint) and come back when
the walker lists the same file again (same size, then same fingerprint;
at its old path or anywhere in the library). A different file saved under
the old name gets nothing; after a complete walk, parked rows outside any
excluded folder that matched nothing are dropped. A file deleted for real (Files,
or gone past the walker's grace) leaves its albums and hearts for good.

### 3.5c2 Home location (1.4.1)

The household's town, Settings → Household → Home location
(`domovoi/home_location.py`, stored in `household_settings` key
`home_location`). Weather answers and local news use it; plugins read it
with `sdk.household.home_location()`. Suggestions come from the town list
bundled with Domovoi (GeoNames `cities15000`, CC BY 4.0,
`domovoi/places/`); nothing is sent anywhere.

| Method & path | Auth | Request | Response / purpose |
|---|---|---|---|
| `GET /api/household/home-location` | **Device read** | — | `{place: {name, lat, lon, country} \| null, needs_pick, carried_over, attribution}`. `needs_pick`: a name with no town (lat/lon null), e.g. carried over from the old `news_location`; the card asks to pick the town. |
| `PUT /api/household/home-location` | **Admin** | `{name, lat?, lon?, country?}` (a suggestion as given); `{name: ""}` clears it | As `GET`. A name without coordinates that clearly names one town gets that town's. `422` a malformed place (lat/lon out of range or only one of them, a country that isn't two letters). |
| `GET /api/places/suggest?q=&limit=8` | **Device read** | `q` up to 100 characters, `limit` 1–20 | `{places: [{name: "Denver, Colorado, US", lat, lon, country}], attribution}`: towns whose name starts with `q` (case and accents ignored; `"denver, co"` also narrows by state or country), biggest first. |

### 3.5d Music: the visualizer's presets

`web/backend/api/visualizer.py`, `web/backend/visualizer_presets.py`. The
Player tab's MilkDrop visualizer (`web/static/visualizer.jsx`, Butterchurn
3 in the browser) offers Domovoi's standard set, plain static files
(`/visualizer/presets/index.json` and the files it names), and the presets
an admin added for the house, kept on the server in
`VISUALIZER_PRESETS_DIR` (default `~/.domovoi/visualizer_presets`), one
JSON file each, so every browser gets them. No database table.

A preset is Butterchurn 3 JSON: `version` (1 or 2), `baseVals` (numbers),
four `shapes` and four `waves` (`baseVals` and `*_eqs_eel`), the equations
as MilkDrop EEL (`init_eqs_eel`, `frame_eqs_eel`, `pixel_eqs_eel`; the
browser compiles them to WebAssembly) and `warp` / `comp` shaders as GLSL
(empty: the engine's standard ones). Anything else is dropped. The older
Butterchurn format, whose equations are JavaScript (`*_eqs_str`), is
refused: the dashboard never runs a preset's code as JavaScript.

| Method + Path | Auth | Notes |
|---|---|---|
| `GET /api/visualizer/presets` | Device read | `{presets: [{id, name, source: "json"\|"milk", added_at, notes}], limits: {max_bytes, max_presets, name_max, accepts}}`, sorted by name. The standard set isn't listed here. |
| `GET /api/visualizer/presets/{id}` | Device read | `{id, name, preset}`. `404` for an id that isn't there or isn't id-shaped (`^[a-z0-9][a-z0-9-]{0,62}$`, checked before a path is built). |
| `POST /api/visualizer/presets` | **Admin (Bearer)** · `{filename, content}` | Add one preset for the house: `content` is the file's text (256 KB at most), `filename` names it (the name is the file name without its extension and folders). `.json` must be a Butterchurn 3 preset (above). `.milk` is converted here: its settings and its per-frame, per-pixel, shape and wave equations come across as they are; its MilkDrop 2 shaders (`warp_N`, `comp_N`, HLSL) can't be converted without a shader compiler, so they are left out and `notes` says the preset uses the standard shaders. **201** `{id, name, source, added_at, notes}`; **400** with the reason in words (not a preset, JavaScript equations, too large, a value that isn't a number…); **409** when the same preset is already there; **400** past 300 added presets. |
| `DELETE /api/visualizer/presets/{id}` | **Admin (Bearer)** | **204**; **404** when it isn't there. |

### 3.6 People

What a person said and what the house keeps about them — their conversation
turns, the notes that name them, their memories, favorites and preferences —
is read on the **Device read** tier (§1.1): a paired device only, `401` for
anything else on the LAN. So are the roster, one person's row and their
session list: `last_seen_at` and "when and in which
room they spoke" are presence, which `/ws/state` already withheld from an
unpaired client. The voice-profile rows stay **Open** (enrolment metadata,
no words anybody said). The memory /
favorite / preference edits are **Device**
tier — a person's own content, written by whichever household client they are
using. The two deletes that lose identification data — forgetting a person and
dropping a voice profile — are **Admin (Bearer)**: `401` without an admin
session, `403` for the dashboard cookie alone.

Person-centric views over the voice-profile / memory tables.

| Method & path | Request | Purpose |
|---|---|---|
| `GET /api/people` | **Device read** | Everyone Domovoi has voice-identified, with `last_seen_at`, and `namesakes`: how many OTHER people have the same full name (case, Unicode case folding, NFC and spacing aside). Since 1.6.0 no path adds or renames a person to a full name someone has (`409`, "There's already someone called Joe. Add a last initial or a nickname to tell them apart."); "Joe" and "Joe Jr", "Amber B" and "Amber C" are different names. A non-zero `namesakes` is a pair from before that rule, which voice won't guess between, so the People page flags it. Each row also carries `device_count`: how many phones and browsers are claimed as that person ("this is me", `PUT /api/devices/{device_id}/person`), and `voice_relearn` (1.3.0): their voice samples went with the speaker model 1.3.0 replaced (V061) and they have none of the new one, so nobody is named by their voice until they say "my name is …" again. `voice_profile_count` counts samples of the current speaker model only. |
| `GET /api/people/voice-id` | **Device read** | Whether voice ID can recognize anyone on this server (1.3.0): `ready` (its speaker model is on disk), `problem` (why not, in words for the household: internet access off, a failed download, not fetched yet; null when ready) and `relearn` (how many people still have to say "my name is …" after the model change). The People page's household notice. |
| `GET /api/people/{person_id}` | **Device read** | One person (with `namesakes` and `voice_relearn`). |
| `PATCH /api/people/{person_id}` | **Admin** · `{name}` (1-60 characters; runs of whitespace become one space) | Rename a person: what voice ID calls them and the name "my name is …" finds them by. A name someone else already has is `409` (one name, one person); changing only the case of a person's own name is fine. `404` unknown person, `422` an empty name or one with control characters. Answers the updated person. |
| `DELETE /api/people/{person_id}` | **Admin** | Forget a person (1.5.0: their phones and browsers stop being theirs first, as any owner change: each one's phone admin grant, bound admin sessions and claim key end, and each fires `device_owner_changed` `{device_id, owner_person_id: null}`): what they said (every `conversation_log` and `intents_log` row voice identification attributed to them as the speaker, and the short-term conversation of the sessions those turns were in), then the person with their voice samples, memories, favorites, preferences and listening history (§3.5e), in one transaction (2026-10-17). A turn in which someone else said their name is that speaker's and stays. The forget is recorded for plugins in the same transaction (`voice_history_forgets`, V079); after the commit the web asks the core to announce it (`POST /v1/admin/voice-history/announce-forgets`, SDK 1.18 `core.voice_history_deleted`). A core that is down announces it at its next start or hourly voice-history tick: the delete never waits on or fails with the core. `404` unknown person, nothing deleted. |
| `GET /api/people/{person_id}/sessions` | **Device read** · `?limit=20` | Recent conversation sessions. |
| `GET /api/people/{person_id}/conversations` | **Device read** · `?limit=50` | Recent conversation turns. Each carries `voice_match` for an admin, as in `GET /api/satellites/{room_id}/conversations`. |
| `GET /api/people/{person_id}/voice-matches` | **Device read** · `?limit=10` (max 100) | The latest satellite turns on which this person was the closest voice or the runner-up, named or not (V049), newest first, as conversation turns with `voice_match`: whether their voice is being recognized and how close it comes to someone else's. **Admins only**: any other caller gets `[]` (not a refusal). |
| `GET /api/people/{person_id}/notes` | **Device read** | Notes mentioning them. |
| `GET /api/people/{person_id}/profiles` | Device (read) | Their voice samples (metadata only, never an embedding), newest first: `id, person_id, model, enrolled_at, room_id, sample_seconds, source`. `source` is `satellite` (heard by a room's satellite: what satellites match) or `phone` (said into the app's chat mic, filed under `phone-<device id>`: what a phone turn matches first; satellites never use them), V026. Also `claimed` and `claimed_at` (V029): the sample is not the person's own voice — it was added because somebody said their name and "yes", or a room learned it from a voice recognized only through such a sample; "forget me" from a voice that doesn't match the person's own removes only these. For an admin caller (Bearer, the dashboard cookie, or before setup) also `claim_room` (where the yes was said), `claimed_by_person_id` / `claimed_by_name` (who that voice was recognized as; null: an unknown voice) and `claim_of` (the claim a learned sample stands on). A household device's read, like the rest of the People page; for anyone but an admin a phone sample's `room_id` is null (it names the phone) and the claim details are null. The dashboard's People page lists the two sets apart and marks the claims. |
| `GET /api/people/{person_id}/voice-rooms` | **Device read** | Every room of the house (its satellites, and any room this person has a sample from) as `room_id, current`: whether the room has a satellite sample of their voice, of the current speaker model (samples of another model are never used). A room recognizes a voice best from a sample it heard itself; the People page shows the gaps and says how to fill one ("my name is …" in that room). |
| `DELETE /api/people/{person_id}/profiles/{profile_id}` | **Admin** | Drop one voice sample, either set; a claimed one takes what rooms learned through it (V029). |
| `GET /api/people/{person_id}/memories` | **Device read** · `?status=` | Extracted memories (pending ones included). |
| `POST /api/people/{person_id}/memories` | `MemoryCreate` | Add a memory manually. |
| `PATCH /api/people/{person_id}/memories/{memory_id}` | `MemoryPatch` | Edit/confirm/reject a memory. |
| `DELETE /api/people/{person_id}/memories/{memory_id}` | — | Delete a memory. |
| `GET /api/people/{person_id}/favorites` | **Device read** · `?kind=` | Favorites (songs, stations, …). |
| `POST /api/people/{person_id}/favorites` | `FavoriteCreate` | Add a favorite. |
| `DELETE /api/people/{person_id}/favorites/{favorite_id}` | — | Remove a favorite. |
| `GET /api/people/{person_id}/preferences` | **Device read** | Per-person preferences. |
| `PATCH /api/people/{person_id}/preferences` | `PreferencesPatch` | Update preferences. |

Related: the voice-identification denylist — `GET /api/denylist` (**Device
read** since security review round 7, R7-VOICE-4: it says when and where
each person opted out; a phone's note reads `room=phone`, never the
phone's device id) and
`DELETE /api/denylist/{entry_id}` (**Admin (Bearer)**: removing an opt-out
puts someone back in front of the matcher, so it answers to the operator).

**Voice history** (Settings → Privacy → Keep voice history since 1.5.0, People →
Voice history for Delete all, 2026-10-17; `domovoi/voice_history.py`).
"Keep voice history" is the setting
`voice_history_keep` (`30`, `90` (the default), `365` or `forever`), written
like any other through `PATCH /api/config/editable` (**Admin, security
tier**); a save deletes what is now older at once, and the core's daily
cleanup does it from then on.

| Method & path | Request | Purpose |
|---|---|---|
| `GET /api/voice-history` | **Device read** | `{keep, keep_label, keep_days, choices: [{value, label}], turns, oldest_at, delete_all, last_cleanup}`: the setting (`keep_days` is `null` for forever), how many conversation turns are kept and the oldest one's time, and the latest "Delete all voice history" and daily cleanup, each a job `{id, kind, cutoff, requested_at, started_at, finished_at, deleted, error, state}` (`state`: `queued`, `running`, `failed`, `done`; `deleted`: counts per store — `conversation_log`, `intents_log`, `sessions_deleted`, `sessions_trimmed`, `satellite_log_lines`) or `null`. Counts and times only, never what was said. The setting is the core's live value (its snapshot), or this process's copy while the core hasn't answered. |
| `POST /api/voice-history/delete-all` | **Admin, security tier** (`501` before setup) | Delete all voice history: every turn said until now, everywhere, with Domovoi's answers, the routing log, every room's short-term conversation, and the satellites' logs kept on the server. Forwarded to the core's `POST /v1/admin/voice-history/delete-all` with the caller's credentials; answers `{job}` at once and runs in the background (read its progress from `GET /api/voice-history`). `502` when the core is unreachable. |

### 3.7 Satellites

Reads are **Open**, except a room's conversations and voice notes — what was
said there — which are **Device read** (paired devices only), and the log pull,
which carries the same speech raw and is an **Admin read** at both hops. The
room list, one room's row, a room's session list and the pending-adoption
list are **Device read** too: presence, Wi-Fi SSIDs,
hardware, synced code, call partners, who spoke when, and the MAC of a device
being adopted are household state the `/ws/state` handshake already gated. The
kiosk display reads its own room's row, so it is paired by its URL
(`/display.html?room=<room_id>&device_token=<household token>`); unpaired, it
falls back to the room id and the clock. The
action endpoints carry the tier the core route behind
each one carries, so the two hops agree: room label, timer cancel, announce,
announce-all and volume are **Device**; restart, display and the config push
are **Admin (Bearer)**; code push, pairing reset, adopt and delete are the
**security tier**. Live state comes from the cached core snapshot; actions
proxy to the core admin endpoints with the caller's credentials forwarded.
The per-room "Only reminders for this device" setting is written straight to
the shared database on the **Device** tier.

**Timers and rule M1.** A reminder's words are household speech. Every open
timer read — `GET /api/timers` (and its `fires`), `GET /api/satellites/{room_id}/timers`
and `GET /api/timers/fires` — answers a caller that holds no household
credential (the device token, an admin Bearer, the dashboard cookie, or the
pre-setup grace) with every reminder's `message` and `label` null and
`masked: true`, whatever room it was set in. The row itself stays: countdown,
room, kind and, for a fire, where it was heard — so Home keeps working on an
unpaired kitchen tablet. A plain timer's label ("pasta") is not masked.

**Rule F1 — the fire history.** The same credentials read the whole fire
history (V018, kept 7 days): every room's outcome and reason code, who
stopped a timer and when. Anyone else — no credential, a stale token, a
throttled source — reads **the last 10 minutes only**, and each fire cut down
to what Home's done line and the alert card draw: `deliveries` is `[]`,
`acked_at`, `acked_by` and `settled_at` are null, and `summary` loses its
` · stopped in <room>`; the ids, kind, origin room, times, `heard_in`, the
rest of `summary` and a plain timer's label stay. `GET /api/timers/fires`
says which view it answered with `window_sec` (`null` = the whole history,
`600` = the last 10 minutes); an empty windowed answer says nothing about
older fires. The caller is classified only when the answer depends on it —
a reminder in it (M1), a fire in it (F1) — so an ordinary read charges no
token backoff; `GET /api/timers/fires` always classifies, since how far back
it reaches depends on the caller.

**Fire** (the object `fires` / `GET /api/timers/fires` / the `timer_fires`
channel carry): `{id, timer_id, kind: "timer"|"reminder", is_reminder, label,
message, masked, room_id, created_at, due_at, fired_at, settled_at, acked_at,
acked_by, heard_in: [room], summary, deliveries: [{room_id, is_origin,
outcome, detail, finished_at}]}`. `room_id` is the room it was SET in (null =
set with no room). `deliveries` lists the origin room first, then the rest
A→Z; `outcome` is `pending`, `sending`, `spoken`, `interrupted`, `failed`,
`offline`, `busy_timeout` (older history only) or `cancelled`; `detail` is a
reason code (`capturing`, `forced_over:followup`, `acknowledged:kitchen`, …),
never speech. A busy room is never skipped: after the longest wait it is
interrupted (`forced_over:recording`, `forced_over:responding`, …), and a
stuck satellite is passed over for another speaker of its room
(`other_speaker`) or reconnected (`failed` / `stuck` if that fails too). A
call never skips a room either: the line waits up to 45 s for the call to
end, then is said over it with that room's call microphone muted
(`forced_over:in_call`). `heard_in` is the rooms where it was `spoken` or `interrupted`.
`summary` is computed by the server and shown verbatim: `heard in garage,
kitchen` (+ ` · still announcing`), `announcing…`, `not announced in any
room` (no room was going to: none online, or every online room announces
only its own), `not heard in any room` (+ ` (garage offline)`), each + ` · stopped
in kitchen` once acknowledged (the household tier only, rule F1). The words the
core spoke are never served. Without a household credential a fire comes cut
down (rule F1): `deliveries: []`, `acked_at` / `acked_by` / `settled_at` null.

| Method & path | Auth | Request | Purpose |
|---|---|---|---|
| `GET /api/satellites` | **Device read** | — | All known rooms with presence, wifi, volume, active voice (`voice`; with `voice_on_server`: true for a room whose voice the server keeps, a phone in room mode, whose `voice` is then the kept one while it is offline too), synced code SHA, full-duplex capability, and `capture_commands` / `capture_since`: whether the room is recording commands (§3.12a) — an admin opted it in and an admin credential exists, exactly what the core acts on — and since when. Every paired device can see that a room records; what it recorded is admin-only. Each row also carries `timers_own_only`: the room's "Only reminders for this device" setting (`false` without V018); `board`, the hardware kind (`linux_pc`, `android_room`, or the board USB adoption recorded for a Pi; kept for offline rooms); and `supports`, what the connected device declared it can do (`null` for a device that sent no list — every Pi — and for an offline room); and `upgrade`, a code upgrade under way or just finished (the core snapshot's `satellite_upgrades` entry, else `null`): the dashboard and the app keep the room's Upgrade button locked while its `state` is `running`. `last_seen_at` is when the room was last heard from: the newest of its health samples (the 24 h prune keeps each room's newest one, so this stays right for a room silent longer), its last paired hello and its music player row's time; `last_connected_at` is only that last one (set when the room's MPD row was allocated, not at each connect), kept for older clients. While the core doesn't answer every room reads `offline` (presence comes from the core): ask `GET /api/health`'s `domovoi_reachable` before calling a room offline. `battery` (V040) is a phone room's last battery report, kept after it goes offline: `{percent, charging, on_power, reported_at, low, probably_out}`; `low` = a low-battery warning is open, the room is online and off its charger, and its "Notify when the battery is low" is on; `probably_out` = offline after a last report at 5 % or less off its charger. `null` for every other room (a Pi has no battery; a laptop's stays on its Health card) and before a phone's first report. `wakes_on` says which word the room wakes on (`{slug, name, source, pending_slug, pending_name, text}`); since 1.4.0 (V063) also `words` (the room's words, main word first, each `{slug, name, running}`: `running` false for a word the server gave it that its device isn't running), `device_max` (how many words its device said it can run; `null`: it never said, so one), `limit` (what it runs) and `max_words` (5). |
| `GET /api/satellites/{room_id}` | **Device read** | — | One room (the kiosk's label and idle mode). |
| `GET /api/satellites/battery-warnings` | **Device read** | — | The phone rooms' open low-battery warnings (V040), oldest first: `{warnings: [{id, room_id, name, threshold, percent, text, created_at}]}`, e.g. `text` "Den is at 15%. Plug it in.". The core opens one at 20 % and one at 10 % while a phone room is off its charger, once per discharge, and closes them when it charges (or its level is back above 25 %). Only rooms whose "Notify when the battery is low" is on. The app's catch-up read beside the `room_battery` socket channel. `{warnings: []}` without V040. |
| `GET /api/satellites/{room_id}/media` | **Device read** | — | Since 1.5.0. The photo and video results asked for by voice in this room while a video satellite's kiosk shows them (`web/static/display.html`): `{media: null \| {id, said, count, more, expires_in_ms, items: [{kind, thumb, caption, date, at_s}]}}`, `thumb` being the dashboard's thumbnail or poster route. Only a room with a screen (a room display or a video satellite) ever has any; read from the core's device-read `GET /v1/admin/room-media/{room_id}` with the caller's credentials (the open snapshot carries only `{room: results id}`). `/ws/state` pushes `satellites.room_media.changed` (its own topic since 1.5.1; the SD-card build jobs keep `satellites.media`) with `{room: results id}` (a digest, never a caption) when they come or go. |
| `GET /api/satellites/{room_id}/sessions` | **Device read** | `?limit=20` | Recent sessions in this room, each with the `person_id` who spoke. |
| `GET /api/satellites/{room_id}/conversations` | **Device read** | `?limit=50` | Recent turns in this room. Each carries `utterance_trigger` (`wake_word`/`barge_in`/`followup`/`push_to_talk`; null before V011). Since V043 (2026-11-09) a satellite's turn is here from the moment its transcript exists, and each row carries `status`: `answered`; `pending` (said, the reply still being worked out); `no_answer` with `no_answer_reason` (`timed_out`, `error`, `interrupted`, `disconnected` — since 1.6.0, the room's connection closed while the turn was under way —, `restarted`, `speech_off`, `overheard` — since 1.1.0, a long capture that sounded like background talk and was deliberately left unanswered (`domovoi/overheard.py`; the dashboard and the app show it as "ignored", not as a failure) — or `null` for a pending row older than 10 minutes whose turn never finished); `unheard` (speech recognition failed or timed out, or since 1.6.0 the turn was cut off before it had a transcript, `no_answer_reason` `interrupted` or `disconnected`: `user_text` is `""`). `audio_ms` is the request's recording length (`null` for typed turns and older rows). `wake_score` (V044, 2026-11-09) is the wake word's peak score, 0..1, on a wake-word turn from a current satellite; `null` otherwise. `wake_word` / `wake_word_name` (V063, 1.4.0): which of the room's wake words opened the mic, by slug and by name; `null` for older satellites and other turns. Rows from before V043 read `answered`. The routed turn fills in its pending row: still one row per turn. `voice_match` (V049, 2026-11-11; **admins only**: `null` for any other caller, for rows from before V049 and for turns not from a satellite) says how voice identification scored the turn: `outcome` is `confident` or `match` (somebody was named), `ambiguous` (two people both over the threshold, too close to tell apart: nobody named), `no_match` (the closest was under `voice_profile_match_threshold`), `noisy` (1.3.0: music or a TV under the voice, the speech under `voice_profile_noisy_snr_db` above the rest of the recording — scored, nobody named), `too_short` (the recording was under `voice_profile_min_utterance_sec`), `no_embedding`, `no_samples` (nobody enrolled yet), `timeout`, `denylist` (an opted-out voice; no scores kept) or `error`; `best_person_id` / `best_name` / `best_score` and `runner_up_person_id` / `runner_up_name` / `runner_up_score` (cosine, 0..1; names are the current ones, and a person since forgotten reads `null`) are set for the first four outcomes and `noisy`. |
| `GET /api/satellites/{room_id}/logs` | **Admin (read)** | `?max_bytes=` (1 KB–10 MB, default 1 MB) | Satellite's logs: the live ring over its WS and the log the core retains for it on disk, with its last outage — the core route's shape (§2.5) passes through. Gated: both hold every transcript the room heard. An offline room answers with `live: null` and what is retained; `404` only when nothing is held for it at all. |
| `POST /api/satellites/{room_id}/diagnostics` | **Admin** | — | Proxies the core route above (the drawer's Diagnostics tab). |
| `POST /api/satellites/{room_id}/diagnostics/{probe}` | **Admin** | — | Proxies the one-probe route. |
| `POST /api/satellites/{id}/support/allow`, `/support/disallow`, `/support/open` | **Security** / **Admin** / **Security** | as the core | 1.5.0. Proxy the core routes above; `allow` and `open` check the 5-minute sign-in here too. |
| `POST /api/config/server-identity/backup` | **Security** | `{password}` | 1.5.0. Proxies `POST /v1/admin/server-identity/backup` (the house identity backup) and checks the 5-minute sign-in here too; the file is relayed, never kept. |
| `POST /api/support-sessions/{id}/end` | **Device** | — | 1.5.0. The banner's End. |
| `GET /api/support-sessions/active` | **Device read** | — | 1.5.0. The banner's list; live on the state socket as `support_sessions.changed`. |
| `GET /api/support-sessions`, `GET /api/support-sessions/{id}/transcript` | **Security read** | — | 1.5.0. Proxy the audit list and transcript. |
| `GET /api/support-sessions/{id}/transcript.cast` | **Security read** | — | 1.5.0. The asciicast file as a download: `text/plain`, `attachment`, `nosniff`, `Content-Security-Policy: sandbox`. |
| `DELETE /api/support-sessions/{id}`, `DELETE /api/support-sessions` | **Security** | — | 1.5.0. Proxy the deletes. |
| `GET /api/satellites/{room_id}/health` | **Device read** | — | Proxy → core `GET /v1/admin/satellite/{room_id}/health` (§2.5): the latest health sample, the last outage report and a 24 h summary. The drawer's Health card and Last outage block. |
| `GET /api/satellites/{room_id}/notes` | **Device read** | — | Notes taken in this room. |
| `GET /api/satellites/{room_id}/recently-played` | **Device read** | `?limit=100` | Play history for the room (each play's `started_at` says when the room was in use, so a paired device's read). Each row's `track_id` is the library song it was while the library still has it (null for streams, podcasts and plugin plays): the drawer's "play next" / "add to queue" on it. |
| `GET /api/satellites/{room_id}/timers` | Open, M1 | — | Active timers/reminders in this room: `[{id, expires_at, created_at, label, message, room_id, is_reminder, masked}]`, soonest first. `is_reminder` is true when the stored row has a message; a reminder set with no task ("set a reminder for 10 minutes") stores `message: ""` and the label `"10 minute reminder"`, and fires as "Here's your 10 minute reminder." Without a household credential every reminder reads `message`/`label` null, `masked: true` (rule M1 above). |
| `DELETE /api/satellites/{room_id}/timers/{timer_id}` | **Device** | — | Cancel a timer. `204`; `404` when it isn't in that room. Fires `timers_changed`. |
| `GET /api/satellites/{room_id}/timer-announcements` | Open | — | The room's "Only reminders for this device" setting: `{room_id, own_only, since}`. `own_only: false` (the default) = this satellite announces every room's timers and reminders, each named by the room it was set in; `true` = only the ones set on it. The room a timer was set in always announces it. `since` = when it was turned on. `404` for a room this server has never known (neither connected nor adopted). Reads off (`{own_only: false, since: null}`) without V018. |
| `GET /api/satellites/{room_id}/battery-alerts` | **Device read** | — | A phone room's two switches (V040): `{room_id, say, notify}`. `say`: "Say when the battery is low", the room says so out loud (not during its quiet hours). `notify`: "Notify when the battery is low", Home's notice and the app's notification. Both `true` by default and without V040. `404` unknown room. |
| `PUT /api/satellites/{room_id}/battery-alerts` | **Device** | `{say?: bool, notify?: bool}` (nothing else) | Change either or both. Stored on the server; the core reads both at each warning (no restart). Works for an offline room. Answers the GET's shape. `404` unknown room; `422` bad id or body; `503` without V040. |
| `GET /api/satellites/{room_id}/quiet-hours` | **Device read** | — | Any room's quiet hours: `{room_id, mode, start, end}`. `mode` `house` (the default: the house's hours, settings `quiet_hours_enabled` / `quiet_hours_start` / `quiet_hours_end`, 22:00-07:00, on the server's clock), `custom` (`start`-`end`, `"HH:MM"`, start after end crosses midnight) or `off`. During them the room speaks no announcement of kind `notice` (low battery, printer failures, a voice that finished downloading, plugins through `sdk.speech`); alarms, timers, reminders, answers (the end of a letter dictated in the room included), intercom and Broadcast still speak. `404` unknown room; `house` without V040. |
| `PUT /api/satellites/{room_id}/quiet-hours` | **Device** | `{mode: "house"|"custom"|"off", start?, end?}` (nothing else) | Set it; `custom` needs both times (`"21:30"`). Read by the core at each announcement (no restart). Works for an offline room. `404` unknown room; `422` bad id, mode or times; `503` without V040. |
| `PUT /api/satellites/{room_id}/timer-announcements` | **Device** | `{own_only: bool}` (nothing else) | Turn the setting on or off. Idempotent: on again keeps the original `since`. Answers the same shape as the GET. Works for an offline room. `404` unknown room; `422` bad room id or body; `503` without V018. Device tier like volume and the room label: it only makes a room say less, and the phone app (household token only) carries the same switch. |
| `GET /api/timers` | Open, M1, F1 | — | Every running timer and reminder in the house, soonest first — including the ones set with no room, which no per-room route lists — plus what went off in the last 10 minutes: `{server_now, timers: [{id, expires_at, created_at, label, message, room_id, is_reminder, masked}], fires: [Fire] \| null}`. `server_now` is the database clock (the one timers fire against), so a page counts down against the server rather than the phone's clock; `created_at` + `expires_at` give each timer's full length. `fires` is newest first, at most 20 — Home's "done · kitchen" lines come from it, never from a row vanishing (which is what a cancel looks like too); `null` = this server keeps no fire history (V018 missing), `[]` = nothing went off lately. Every reminder, timer row or fire, is masked for a caller without a household credential (rule M1 above), and each fire cut down for it (rule F1 above). Changes push on the `timers` and `timer_fires` channels. |
| `GET /api/timers/fires` | Open, M1, F1 | `?since_id=` (0 to 2^63−1), `?room_id=` (the room it was SET in, ≤ 120), `?timer_id=` (0 to 2^31−1), `?limit=` (1–200, default 50); out of range is `422` | The fire history (kept `timer_fire_retention_days`, default 7): `{server_now, fires: [Fire], window_sec}`. With `since_id`, only `id > since_id`, OLDEST first — how a client that was away catches up; without it, newest first. **Tiered inside (rule F1 above):** a household credential (the Android app, a paired shared screen, a signed-in dashboard, an admin Bearer) reads the whole history, `window_sec: null`; anyone else only fires from the last 10 minutes, each cut down, `window_sec: 600` — the filters apply within that window. The caller is always classified here (a wrong token pays the backoff). **`503`** `{"detail": "timer fire history needs database migration V018 — run Flyway"}` when the server keeps no history — not an empty list, so a client can tell "unknown" from "none". |
| `DELETE /api/timers/{timer_id}` | **Device** | — | Cancel any timer or reminder, with or without a room. `204`; `404` unknown id. Fires `timers_changed`. |
| `POST /api/satellites/{room_id}/announce` | **Device** | `{message}` | Proxy → core announce (one room). |
| `POST /api/satellites/announce-all` | **Device** | `{message}` | Proxy → core announce (broadcast). |
| `GET /api/satellites/announcements/held?ref=…` | **Device** | `ref` (repeated) | Proxy → core `GET /v1/admin/announce/held`. |
| `POST /api/satellites/{room_id}/dropin/start` | Proxy — core requires an admin Bearer (security tier: `501` before setup) | `{target_room}` | Proxy → core drop-in start; the caller's credentials are forwarded. |
| `POST /api/satellites/{room_id}/dropin/end` | Open | — | Proxy → core drop-in end (also stops the room ringing a person: `ringing_person` in `GET /api/satellites`). |
| `GET /api/satellites/{room_id}/dropin/phone-info` | **Device (`X-Device-Token` or Bearer)** | — | What a phone client needs to join this room's drop-in (`/v1/dropin/...` URL + capability info). The phone presents the same token again on the upgrade. |
| `GET /v1/satellite-plugins/manifest` (core) | Open | — | `{files: {"<slug>/<rel>": sha256}, meta: {slug: {...}}}` — enabled plugins' `[satellite]` payloads; satellites mirror it like the code channel. Under `INTERNET_ACCESS=never` each `meta` entry carries `"offline": true`, and the satellite's root helper installs that plugin's apt packages from its local caches only. |
| `GET /v1/satellite-plugins/manifest.sig` (core) | Open | — | The payload list inside the same signed envelope shape (`issued_at`, `serial`, `signature`, `signature_v2`), with `channel: "satellite-plugins"`. These are the files whose `post_install` runs as root on the device, so a pinned satellite refuses an unsigned, wrongly-signed or older-than-last-accepted list before it downloads anything, saves the verified envelope beside its mirror, and the device's root helper (`domovoi-apply-payload`) verifies that envelope again with its own root-owned verifier against the root-owned pin before it stages or runs anything — taking each slug's packages and script from the signed `meta`, staging only files the signed list names with the hashes it gives. |
| `GET /v1/satellite-plugins/{path}` (core) | Open | — | One payload file by its `<slug>/<rel>` channel path. |
| `GET /api/satellites/media/status` | **Admin (read)** | — | Media-prep card data: boards, cache state, docker availability, per-plugin payload summary, and what this host can do: `host_kind`, `drive_targets` (`false` inside WSL and the Mac installer's VM, which see no removable drives) `default_setup_transport` (`usb`, or `portal` there) and `mac_card_helper` (a Mac whose menu-bar icon writes cards; the card's words then point there instead of Finder). |
| `GET /api/satellites/media/targets` | **Admin (read)** | — | Removable drives that look like a flashed Pi boot partition. Always empty inside WSL. |
| `POST /api/satellites/media/prepare` | **Admin (Bearer)**; `423` while the container guard's freeze is on | `{board, mic_profile, target: {kind: drive\|zip, token?}, offline?, setup_transport?: usb\|portal, wifi_country?}` | Start (or attach to) a media build; progress rides the `satellites.media` realtime channel. An omitted `setup_transport` is `usb`, or `portal` inside WSL. Inside WSL a `drive` target is refused with `422` (use the zip). |
| `GET /api/satellites/media/jobs` | **Admin (read)** | `?limit` | Recent build jobs (no server paths; `has_artifact` flags downloadables; `has_credentials` says whether this web process still holds the build's setup details, which a restart clears: the dashboard then shows a plain line instead of the "show setup details" button). |
| `POST /api/satellites/media/jobs/{id}/cancel` | **Admin (Bearer)** | — | Mark a build cancelled (best-effort). |
| `GET /api/satellites/media/jobs/{id}/download` | **Admin (Bearer read)** | — | The overlay zip for a `kind=zip` build. Bearer-only since security review round 7 (R7-ROUTE-2): `403` for the dashboard cookie alone, because a program on the server's own PC can trade the zip's `claim.json` for the setup key; it keeps the pre-setup grace. The dashboard fetches it with its Bearer. It carries no plaintext passwords: `userconf.txt` holds the console password's hash, and the setup-AP key and console login are shown once in the dashboard (`/jobs/{id}/credentials`, memory only). A Wi-Fi setup (`portal`) zip also carries `domovoi/claim.json`, `{schema: 1, job_id, secret, expires_at}`: a one-time pass, not a password, that the tray's card helper trades over loopback for the setup key (`POST /claim`, below) and never copies onto the card. Every zip carries `domovoi/card-manifest.json` (`{schema: 1, files: {name: sha256}}`, every file but `README.txt` and the two manifest files) and `domovoi/card-manifest.sig` (base64 Ed25519 by the server identity over `domovoi-card-zip-v1\n` + the manifest's bytes); the Windows card helper refuses a zip without a good signature from the server on its PC, and copies neither file to the card. A card written straight to a **drive** still gets `domovoi/ap.json` + `domovoi/console.json`, which stage 1 needs. |
| `GET /api/satellites/media/jobs/{id}/credentials` | **Admin (Bearer read)** | — | `{ap: {ssid, psk} \| null, console: {username, password}}` (`ap` is null for a USB-adoption card) for a finished build, from the web process's memory. Bearer-only since security review round 7 (R7-ROUTE-2): `403` for the dashboard cookie alone; keeps the pre-setup grace. Answered `no-store`, and as often as asked until the dashboard restarts (`404` then). The dashboard's "show setup details" reads it, for drive and zip builds alike; for a zip it is the only place the passwords appear. After `setup-key` (below) has made them again, these are the new ones and `reissued` is true (the `userconf` line is never in this answer). |
| `POST /api/satellites/media/jobs/{id}/setup-key` | **Admin (Bearer)** | `{ssid}` (the setup network's name, from the zip's `domovoi/device-info.json`) | The setup network's key and the console login for a finished `kind=zip` build, for the tray's **Sign in as admin to fetch it**: `{ap: {ssid, psk}, console: {username, password} \| null, userconf: string \| null, reissued}`. While the web process still remembers the build's credentials they are answered unchanged (`userconf` null for the build's own: the zip's `userconf.txt` already matches; `409` for a different network name). After a restart a NEW key for the same network and a NEW console password are made (`reissued: true`), with `userconf`, the `userconf.txt` line (`user:$6$...` and a newline, hashed the way the build does) the tray writes in place of the zip's, and remembered like the first (memory only), so "show setup details" shows them. That is sound because both live only on the card (`domovoi/ap.json`, and the hash in `userconf.txt`) and the card being written hasn't booted. `console` and `userconf` are null when the host can't hash a password (no openssl): the card keeps the zip's console login. `404` when there is no finished zip build with that id (prepare the card again); `422` for a name that isn't `Domovoi-Setup-XXXX`. |
| `POST /api/satellites/media/claim` | **None: loopback only** (the zip's one-time pass is the credential) | `{job_id, secret}` (from the zip's `domovoi/claim.json`) | The Windows tray's card helper trades a Wi-Fi setup zip's one-time pass for `{ap: {ssid, psk}}`, so nobody types the key; `Cache-Control: no-store`. Answered only when the TCP peer is loopback and the request carries no `X-Forwarded-For`, `Forwarded`, `X-Real-IP` or `X-Forwarded-Host` (a loopback peer's `X-Forwarded-For` is believed on a Linux server, and on WSL from the dashboard, so a forwarded request is never taken as local). Refusals are `{detail, reason}`: `403 not_local`; `410 forgotten` (the web process restarted and no longer has the key, checked before the secret); `403 invalid` (not this build's secret); `410 expired` (24 h after the build); `409 used` (good once). The server keeps only the secret's SHA-256, in memory, beside the credentials it unlocks. Still needs `X-Requested-With`, like every write. |

| `POST /api/satellites/media/cache/refresh` | **Admin (Bearer)**; `423` while the container guard's freeze is on | — | Refresh the wheel/deb/model caches (slow on a cold cache). Returns `{bucket: {ok, message}}` per bucket. `409` under `never` (§1.6); preparing a card still works from what is cached. |
| `GET /api/satellites/pending` | **Device read** | — | Unprovisioned satellites presenting a USB adoption volume on the server, with MAC, board and model (empty when adoption is off, and inside WSL, which sees no USB drives). |
| `POST /api/satellites/pending/{pending_id}/adopt` | **Admin, security tier** | `{room_id, room_label?, wifi_ssid, wifi_psk, wifi_country?, wifi_hidden?, device_profile?, initial_volume?, force?}` | Adopt: preseed pairing on the core and write the provision file to the device. `409` room exists / device re-nonced, `410` device unplugged. |
| `DELETE /api/satellites/{room_id}` | **Admin, security tier** | — | Proxy → core delete (remove a `waiting` room). |
| `PATCH /api/satellites/{room_id}` | **Device** | `{room_label}` | Proxy → core room-label update. |
| `POST /api/satellites/{room_id}/volume` | **Device** | `{level}` | Proxy → core set-volume. |
| `POST /api/satellites/{room_id}/display` | **Admin (Bearer)** | `{action}` (`on` \| `off` \| `restart_kiosk`) | Proxy → core satellite display (video satellites only; `409` otherwise). |
| `POST /api/satellites/{room_id}/restart` | **Admin (Bearer)** | — | Proxy → core satellite restart. |
| `POST /api/satellites/{room_id}/upgrade` | **Admin, security tier** | — | Proxy → core satellite code sync + self-restart; the core applies the same gate (credentials forwarded). `409` while an upgrade of the room is already running (the row's `upgrade.state` says `running`). |
| `GET /api/satellites/update-all` | **Device read** | — | `satellite_upgrade_all`. Proxy → core: `{hold, house_ready, behind[], newer[], offline[], updatable[], pending, run}`. Each satellite is `{satellite_id, name, room_name}`. `run` (the current one, or one finished within a day) is `{id, state: running\|done\|stopped, stop_reason, source: button\|after_update, sha, started_at, finished_at, items[]}`; an item adds `state` (`waiting`, `upgrading`, `done`, `failed`, `skipped`) and `reason` (`offline`: not connected; also on a `waiting` one, which is tried after the others; `no_code_sync`, `no_version`, `newer`, `already`, `busy_<why>`, `rolled_back`, `not_back`, `refused`, `interrupted`, or the run's `stop_reason`). `stop_reason`: `house_changed`, `house_update_failed`, `expired`, `frozen`, `stopped_after_failures`, `stopped_by_admin`, `interrupted`, `house_unknown`, `host_part_failed`, `host_part_pending`, `error`. A running run has `stopping: true` once Stop was pressed. `hold` is null, or why no run can start now: `moving`, `tray`, `host_step`, `host_update`. |
| `POST /api/satellites/update-all` | **Admin, security tier** | — | Upgrades every connected satellite that is behind the house, one at a time, each through the single-satellite upgrade. `409` while a run goes, while the house hasn't restarted onto its downloaded code, or with nothing behind; `423` under the container guard. |
| `POST /api/satellites/update-all/stop` | **Admin, security tier** | — | `satellite_upgrade_all_stop`. No further satellite is started; the one being upgraded finishes. `409` with no run going. |
| `POST /api/satellites/update-all/after-update` | **Admin, security tier** | `{enabled}` | Remember (or withdraw) "upgrade the satellites once the house has updated", for the downloaded commit a restart will start (`409` when there is none). The core carries it out after the restart, only when the house is healthy on that commit, once, within 24 hours. |
| `POST /api/satellites/{room_id}/pairing/reset` | **Admin, security tier** | — | Proxy → core `DELETE /v1/admin/satellites/{room_id}/pairing`; the core applies the same gate. |
| `GET /api/satellites/{room_id}/config` | **Device read** | — | Proxy → core per-satellite editable config (the same tier at both hops; the caller's credential is forwarded). |
| `PATCH /api/satellites/{room_id}/config` | **Admin, security tier** (`501` before setup) | `{"changes": {...}}` | Proxy → core config push (Pi rewrites `config.toml`, restarts). |
| `GET /api/satellites/{room_id}/mic_dsp` | **Admin read** | — | Proxy → core `GET /v1/admin/satellite/{room_id}/mic_dsp`. The room rows' `mic_dsp` (true for a connected satellite that declared it) says when the Settings tab offers it. |
| `POST /api/satellites/{room_id}/mic_dsp` | **Admin (Bearer)** | `{"preset": "<name>"}` | Proxy → core preset change. |
| `POST /api/satellites/{room_id}/mic_dsp/mark` | **Admin (Bearer)** | `{"text": "<marker>"}` | Proxy → core test marker. |
| `POST /api/satellites/{room_id}/voice` | **Admin (Bearer)** | `{"voice": "<name>" \| null}` | Proxy → core room voice (`POST /v1/admin/satellite/{room_id}/voice`): the drawer's voice picker. The room rows' `voice_on_server` says which kind of room it is (true: a phone in room mode, whose voice the server keeps; its `voice` is then the kept one, offline too). |

### 3.7a Rooms and satellites (1.5.0)

A **room** is a place; a **satellite** is a device in one room. A room may
hold several satellites (`rooms` and `satellites`, V073). A device keeps its
`satellite_id` for life; which room it is in is the server's assignment. Every
device from before 1.5.0 has `satellite_id` equal to its room's `room_id`.
Each route below proxies the core route of the same name under `/v1/admin`
(`/api/rooms` → `/v1/admin/rooms`, `/api/satellites/{id}/room` →
`/v1/admin/satellites/{id}/room`) at the same tier on both hops, forwarding
the caller's credential. Errors use the usual `{"detail": "..."}` shape.
Satellite ids and room ids follow one rule (`domovoi/room_ids.py`: lowercase
letters, digits, `_` and `-`, starting with a letter or digit, at most 32
characters); a path or body id that breaks it is `422` before anything is
read. Phones show household words ("This phone is in the Kitchen") and never show
ids.

| Method + path | Tier | Body | Answer |
|---|---|---|---|
| `GET /api/rooms` | **Device read** | — | `RoomList` (below) |
| `POST /api/rooms` | **Admin (Bearer)** | `{"name": "Porch"}` | `{"room_id": "porch", "name": "Porch"}`: an empty room. Its id comes from the name (lowercase, `_`, unique: `porch_2` when taken) and never changes. |
| `PATCH /api/rooms/{room_id}` | **Admin (Bearer)** | `{"name": "Back porch"}` | `{"room_id", "name"}`. `404` no such room, `422` blank name. |
| `DELETE /api/rooms/{room_id}` | **Admin (Bearer)** | — | `{"room_id", "deleted": true}`. Only an EMPTY room: `409` while it has satellites (move them first), `404` no such room. History keeps the id. Empty rooms are otherwise kept. |
| `POST /api/rooms/{room_id}/merge` | **Admin (Bearer)** | `{"rooms": ["kitchen_2"]}` | `{"room_id", "merged": [...], "moved_satellites": [...], "learned_samples_dropped": N}`. Moves every satellite of `rooms` into `room_id` (each as a move, below) and deletes those rooms. Never done on its own: `GET /api/rooms` only offers it. `404` for an unknown room, `409` when a tokenless satellite would end up sharing a room, `422` when no other room is named. |
| `POST /api/rooms/{room_id}/links` | **Admin (Bearer)** | `{"room_id": "den"}` | `{"room_id", "linked_rooms": [...], "added": bool}`. "Rooms that can hear this one": the two rooms form one wake group, so one wake word heard in both is one turn (docs/uml/satellite-protocol.md, "One turn per wake word"). Live 1.5.0 devices whose `room.claim` changes get a `room` frame. `added: false` when already linked. Clears the pair's suggestion count. `404` unknown room, `422` the same room or a bad id. |
| `DELETE /api/rooms/{room_id}/links/{other_room_id}` | **Admin (Bearer)** | — | `{"room_id", "linked_rooms": [...], "removed": bool}`. The rooms answer separately again. |
| `POST /api/rooms/{room_id}/links/{other_room_id}/dismiss` | **Admin (Bearer)** | — | `{"rooms": [a, b], "dismissed": true}`. "Keep them separate" on a `link_suggestions` entry: that pair is never suggested again (linking it by hand still works). Kept in `household_settings` (`room_hear_suggest`). |
| `POST /api/rooms/{room_id}/calibrate` | **Admin (Bearer)** | — | `Calibration` (below). "Tune the speakers": each speaker that can take part plays a short chirp in turn while every device records, and each one's output latency is measured and sent to it (docs/ROOM_AUDIO_PROTOCOL.md §11). Takes a few seconds per speaker. `409` with a sentence in `detail` when it cannot run: fewer than two connected speakers that can take part, something playing in the room, or a run already going. `404` no such room. |
| `POST /api/satellites/{satellite_id}/room` | **Admin (Bearer)** | `{"room_id": "den"}` or `{"new_room_name": "Den"}` (exactly one) | `{"satellite_id", "room_id", "from_room_id", "moved": bool, "learned_samples_dropped": N, "connected": bool}`. Moves the satellite. Its id never changes and its history stays with the old room; its learned voice samples go (enrolled ones stay); its speaker calibration is cleared. A connected 1.5.0 device gets a `room` frame on its stream; an older one is closed (1001) and reconnects into the new room. `moved: false` when it is already there. `404` no such satellite or room, `409` when a tokenless satellite would share a room, `422` neither or both choices. |
| `PATCH /api/satellites/{satellite_id}/name` | **Admin (Bearer)** | `{"name": "Kitchen phone"}` (`null` or blank clears it) | `{"satellite_id", "name"}`. The device's display name. `404` no such satellite. |
| `GET /api/satellites/{satellite_id}/problems` | **Admin read** | — | `{"satellite_id", "last_problem", "errors": [...], "closes": [...]}`, newest first. An entry is `{at, reason, code, label, times, unverified, connected_sec, version, address_family}`: `errors` are the `error` frames the server sent it and the problems it reported itself (`reason` a fixed code, `label` its words; `times` above 1 only for a refusal before `ready`, kept once per reason), `closes` each time its voice socket closed (`code` the WebSocket close code). `last_problem` is the newest verified error, else the newest unverified one, else `null`. `unknown_attempts` is `{count, last_at}` for connections under names the house doesn't have, since the server started, or `null`. The last 20 of each are kept for 30 days. |
| `GET /api/satellites/approvals` | **Admin read** | — | `[Approval]` (below), oldest first. |
| `POST /api/satellites/approvals/{satellite_id}/approve` | **Admin, security tier** | `{"code": "123456", "room_id": "kitchen"}` or `{"code": "123456", "new_room_name": "Kitchen 2"}` or `{"code": "123456"}` | `{"approved": true, "room_id": <satellite id>, "satellite_id", "into_room_id"}`, or for a device that checks the code itself `{"approved": false, "waiting_for_device": true, "room_id", "satellite_id", "into_room_id"}` (it lands in that room once it confirms). With no room sent the device goes to its `requested_room` when that room exists, else to a room of its own named by its id (as before 1.5.0). `404` unknown `room_id`, `409` when the room holds a tokenless satellite, `422` both choices sent or a wrong code (nothing is bound and no room is made); otherwise as in §2.5. |
| `POST /api/satellites/approvals/{satellite_id}/reject` | **Admin, security tier** | — | `{"rejected": bool, "room_id"}` as before. |

`RoomList`:

```json
{
  "rooms": [
    {
      "room_id": "kitchen",
      "name": "Kitchen",
      "shared": true,
      "linked_rooms": [],
      "tunable_speakers": 1,
      "calibration": null,
      "satellites": [
        {"satellite_id": "kitchen", "name": null, "sat_type": "voice",
         "board": null, "paired": true, "connected": true, "speaks_for_room": true,
         "output_latency_us": 0, "calibrated_at": "2026-11-22T15:00:00+00:00",
         "needs_update": false, "kind": "voice", "supports": null, "version": "ab12cd3",
         "last_seen_at": "2026-11-29T09:58:00+00:00",
         "health": {"state": "warn", "label": "online, needs upgrade", "hears": true,
                    "reasons": [{"code": "needs_upgrade", "label": "needs upgrade",
                                 "severity": "warn"}]}},
        {"satellite_id": "kitchen_2", "name": "Kitchen phone", "sat_type": "voice",
         "board": "android_room", "paired": true, "connected": false,
         "speaks_for_room": false, "output_latency_us": null, "calibrated_at": null,
         "needs_update": false, "kind": "phone", "supports": null, "version": null,
         "last_seen_at": "2026-11-28T21:10:00+00:00",
         "health": {"state": "down", "label": "offline", "hears": false,
                    "reasons": [{"code": "offline", "label": "offline", "severity": "down"}]}}
      ],
      "health": {"state": "warn", "label": "2 satellites need attention",
                 "hearing": 1, "total": 2, "problems": 2}
    }
  ],
  "merge_offers": [{"name": "Kitchen", "rooms": ["kitchen", "kitchen_3"]}],
  "link_suggestions": [{"rooms": ["den", "kitchen"], "count": 3}]
}
```

`link_suggestions` (1.5.0): pairs of unlinked rooms whose satellites woke on
the same wake word within a second of each other at least three times in
the last 14 days (`domovoi/room_hear_suggestions.py`), not linked and not
dismissed. A satellite's `needs_update` is true for a connected listener
that can't claim a wake word (a phone app or image from before 1.5.0) in a
room that takes one turn per wake word: the drawer reads "Update the app on
this phone." (owner answer Q6).

Rooms come sorted by `room_id`, satellites by `satellite_id`. `shared`: more
than one satellite. `paired`: the device holds a pairing key (a tokenless one,
with strict pairing off, is `false` and may only be a room on its own).
`speaks_for_room`: the live device that the room's timers, announcements and
replies go to until synced playout lands. `merge_offers`: rooms with the same
name (case-insensitive), offered for a merge. Nothing merges unless an admin
asks for it. `output_latency_us` / `calibrated_at`: the satellite's measured
speaker delay in this room (relative: the room's lowest is 0) and when; `null`
until it is tuned, and cleared by a move. `tunable_speakers`: connected
speakers of the room that can take part in tuning (it needs two).
`calibration`: the last run's `Calibration`, or `null` (kept until the core
restarts). `supports` (1.5.0): what THIS satellite's live hello declared
(sorted ability names), `null` when it is not connected or declared none (a
Pi, which does everything). A device's controls follow its own list, never
its room speaker's: with `null` on a room-mode board (`android_room`,
`ios_room`) offer neither Restart nor the config editor, which such a
device refuses. `GET /api/satellites` rows carry the same per device in
`devices[]` (`board`, `supports`); a row's top-level `board`/`supports`
stay the room speaker's, for older readers.

#### Room and satellite health (1.5.0)

Health is worked out once, on the server (`domovoi/room_health.py`), and
carried here; the dashboard and the phone apps show it and never work it
out themselves. Each satellite adds `kind` (its icon: `voice` for a Pi or a
spare PC, `phone` for a phone in room mode, `tablet` for a room-mode device
whose hello said `"form_factor": "tablet"`, `video` for a screen, which
gets no icon yet; a room-mode device that never said, an older app, is
`phone`),
`version` (the code it last synced, `null` when it never reported one),
`last_seen_at` (when it was last heard from: its newest health sample, else
its last accepted hello after its pairing; `null` when it was never heard
from), `music` (how a connected satellite gets its room's music:
`{path, label}`, `path` `synced` in step with the room, `own_player` its own
stream player, or `none` when other speakers play in step and it can't;
`null` while offline), `last_close` (`{at, code, label}`: when and why its
voice socket last closed; kept 30 days over a restart, `null` if it never
did) and
`health`:

| Field | Meaning |
|---|---|
| `state` | `ok` online and fine · `warn` online with a problem, or upgrading (it still works) · `down` offline, or online but it can't hear · `off` not set up yet (never connected, approved or not) |
| `reasons` | `[{code, label, severity}]`, most serious first; `severity` is the state the reason pushes it to (`off`, `down`, `warn`) or `info` (said, changes nothing) |
| `label` | one line for a tooltip or a screen reader: `online` when connected, then each reason's label (`"online, needs upgrade"`, `"offline"`) |
| `hears` | it can hear a wake word now: connected, its microphone on and expected on, no `down` reason |

Reason codes and their labels:

| `code` | `severity` | `label` | When |
|---|---|---|---|
| `not_set_up` | off | not set up yet | not connected and never heard from (approved or adopted, but it never connected) |
| `offline` | down | offline | not connected (and not upgrading) |
| `mic_blocked` | down | microphone blocked | its health sample says the OS hands the mic silence (a phone's privacy switch) |
| `mic_silent` | down | microphone not working | the mic is expected on and delivers no frames |
| `not_listening` | down | not listening for its wake word | no turn open and the wake loop hasn't beaten for 30 s (or never armed) |
| `upgrading` | warn | upgrading | an upgrade this server asked for is running (offline meanwhile is expected) |
| `needs_upgrade` | warn | needs upgrade | it can sync its code and its version differs from the server's |
| `update_on_device` | warn | needs an update on the device | it can't share a wake word with the room's other satellites (older app or image; same as `needs_update`) |
| `upgrade_rolled_back` | warn | last upgrade rolled back | its last upgrade came back on the old code |
| `reboot_needed` | warn | needs a restart | its health sample asks for a reboot |
| `mic_dropping` | warn | microphone dropping sound | the mic delivers 20 frames a second or fewer |
| `power_weak` | warn | power supply too weak | under-voltage now (not only in the past) |
| `setting_ignored` | warn | a setting was ignored | it replaced a stored setting with its default |
| `battery_low` | warn | battery low | 20 % or less and not on its charger |
| `mic_off` | info | microphone turned off | its health sample says the mic isn't expected on now (a phone in room mode paused, a Pi's voice gate): `hears` is false |
| `no_mic` | info | no microphone | a build with no voice input (a screen, a mic-less kiosk): `hears` is false, by design |

A health sample older than five minutes is ignored. Low disk, a speaker
that fails to play, a model it can't reach and a satellite switched off on
purpose are not reported: no satellite sends those signals today.

Each room adds `health`: `{state, label, hearing, total, problems}`.
`state` is `empty` with no satellites, `deaf` when no satellite can hear
(`hears` false for all) and at least one is meant to, `warn` when some
satellite is `warn` or `down` but one still hears, else `ok` (a satellite
that isn't set up yet is no problem on its own). A room whose satellites
all have `no_mic` never listens by design: `ok` (`warn` with a problem),
label `no microphone`, never `deaf`. `label`: `no satellites`, `can't
hear`, `no microphone`, `a satellite needs attention` / `N satellites need
attention`, `all satellites fine` (one: `satellite fine`). `hearing`: satellites that hear, `problems`: satellites
`warn` or `down`.

The room drawer's address on the dashboard is
`#settings/rooms/room/<room_id>`, on one satellite
`#settings/rooms/room/<room_id>/sat/<satellite_id>`, and
`#settings/rooms/sat/<satellite_id>` opens whichever room that satellite is
in now.

`Calibration`:

```json
{"room_id": "kitchen", "status": "partial", "reason": "admin",
 "finished_at": "2026-11-22T15:00:00+00:00",
 "message": "Tuned 2 of 3 speakers. Shelf speaker keeps its previous setting: the others could not hear it clearly.",
 "satellites": [
   {"satellite_id": "kitchen", "output_latency_us": 0, "tuned": true, "note": null},
   {"satellite_id": "kitchen_3", "output_latency_us": null, "tuned": false,
    "note": "No other satellite heard its chirp: too far apart, or too noisy."}]}
```

`status`: `done`, `partial` (some kept their previous value) or `failed`
(nothing changed). `reason`: `admin` (the button) or `joined` (the automatic
run when a satellite joins or moves into the room, setting
`room_calibration_auto`, on by default: once per join or move, only while the
room is idle, and in quiet hours it waits until they end).

`Approval` (one row per waiting device):

```json
{
  "satellite_id": "kitchen_2", "room_id": "kitchen_2",
  "requested_room": "kitchen", "requested_room_name": "Kitchen",
  "has_code": true, "proof": false, "waiting_for_device": false,
  "code_rejected": false, "proof_failures": 0,
  "mac": null, "board": "android_room", "sat_type": "voice",
  "first_seen_at": "2026-11-22T18:00:00Z", "last_seen_at": "2026-11-22T18:02:10Z",
  "attempts": 3
}
```

`room_id` repeats `satellite_id` for older readers. `requested_room` is the
room the device asked to join (its hello's `requested_room`, from an
enrolment's `in=`) or the room an operator already chose for a device that
checks its own code. `requested_room_name` is that room's name, `null` when
no such room exists. The approval card asks "Which room is it in?": preselect
`requested_room` when it has a name, else offer a new room named after the
device.

The stream protocol side (hello `satellite_id` / `requested_room`,
`ready.satellite_id` / `ready.room`, the `room` frame, the
`tokenless_shared_room` refusal) is in `domovoi/streaming.py`'s protocol
header.

One turn per wake word (1.5.0, slice 3): in a room with several satellites,
or rooms linked as hearing each other (`linked_rooms`), the first device to
claim a wake owns the turn and the server transcribes the command once,
from the microphone that heard it best; the answer, timers and
announcements play from every room-audio speaker of the room. The frames
(`wake_claim`, `wake_grant`, `capture_keep`, `quiet_end`, `ready.room.claim`)
are in docs/uml/satellite-protocol.md, "One turn per wake word". A turn's
history row names its owner (`satellite_id`) and the microphone it was
transcribed from (`mic_satellite_id`).

### 3.8 Calendar

Reads are **Device read** (titles, places and
descriptions of the household's appointments, which `/ws/state` already
withheld from an unpaired client); every write is **Device** tier.

| Method & path | Request | Purpose |
|---|---|---|
| `GET /api/calendar/events` | **Device read** · `?start=&end=&limit=500` (at most 2000) | Events in a window (ISO datetimes): starting in it, or (1.3.0) begun before `start` and still on at it, in start order, at most `limit`. With **neither** bound the window is a day ago to 60 days ahead (before 1.3.0: every event ever, oldest first); one bound alone stays open on the other side. The same event in two calendars (same iCalendar UID and start: two phones sharing one family calendar, or a phone and a link) is listed once, `also_in` naming the other calendars (`["Family · Galaxy"]`). A private event a phone shared as busy has `busy: true`, `title: "Busy"` and no place. Each event carries `all_day` and, for one from another calendar (1.3.0), `calendar_id`, `calendar_name`, `calendar_color` (`#rrggbb`), `calendar_kind` (`link` / `phone`), `owner_name` (the person, or the phone's name) and `read_only: true`; `source` is `local`, `link` or `phone`. An all-day event's `starts_at` / `ends_at` are its local midnights written with the server's own offset (`2026-11-26T00:00:00-05:00`), so the text carries its date. |
| `POST /api/calendar/events` | `CalendarEventCreate` | Create an event. |
| `GET /api/calendar/events/{event_id}` | **Device read** | One event. |
| `PATCH /api/calendar/events/{event_id}` | `CalendarEventPatch` | Edit an event. `409` for one from another calendar: "this event comes from <calendar>; change it there". |
| `DELETE /api/calendar/events/{event_id}` | — | Delete an event. `409` for one from another calendar, as above. |

#### Calendars from elsewhere (1.3.0, V055)

Read-only, both kinds: nothing is written back, and nothing signs in to a
calendar company. `domovoi/calendar_feeds.py` keeps them; their events sit
in `calendar_events` beside the household's own, so the Calendar page,
Home and voice ("what's on my calendar today") read them all.

| Method & path | Tier · request | Purpose |
|---|---|---|
| `GET /api/calendar/sources` | **Device read** | Every calendar the house shows besides its own: `[{id, kind: "link"\|"phone", name, color, person_id, owner_name, url_display, device_id, device_name, account_name, event_count, last_refreshed_at, last_attempt_at, next_refresh_at, expires_at, last_error, last_error_words, status: "ok"\|"error"\|"waiting"\|"internet_off"\|"stale"}]`. A phone's `device_id` is given to an admin only (`null` otherwise); `account_name` is always `null` (no longer kept). A phone not heard from for 24 hours (phones send every 6) is `status: "stale"`, `last_error: "stale"`, `last_error_words` "Last heard from Pixel 8 30 hours ago. …"; `expires_at` is when its calendars are deleted unless it sends again (7 days after its last snapshot). A link's address is **never** in it: `url_display` is its host and `/…`. `last_error_words` says a failure in plain words (`not_found`: "The link doesn't work any more…"; `internet_off`: "…can't refresh. Showing the last copy."). |
| `POST /api/calendar/sources` | **Admin (mutation)** · `{url, name, color?, person_id?}` | Add a calendar by its private ICS link (`https://`, `http://`, or `webcal://`, read as `https://`). `422` with plain words for anything else, or for an address inside the house (the outbound gate's rule; `OUTBOUND_ALLOW_HOSTS` opens one). `409` when the same link is already added. It is read once at once (unless internet access is **No**): `201 {source, ok, events}`, the calendar kept even when that first read fails (`ok: false`, the reason in `source.last_error_words`). |
| `PATCH /api/calendar/sources/{source_id}` | **Admin (mutation)** · `{name?, color?, person_id?, url?}` | Rename, recolour, re-own; a new `url` replaces a link that was reset (read again at once). A phone's calendar takes its name and colour from the phone (`409`). |
| `DELETE /api/calendar/sources/{source_id}` | **Admin (mutation)** | Remove a calendar and its events (the calendar itself is untouched). For a phone's calendar left behind; a phone still sharing it sends it again with its next update. |
| `POST /api/calendar/sources/{source_id}/refresh` | **Admin (mutation)** | **Refresh now**: `{source, ok, events}` (`events: null` when unchanged, a `304`). Under internet **No** nothing is fetched (`ok: false`, `internet_off`). `409` while another read of it runs. |
| `PUT /api/calendar/phones/{device_id}` | **Device** · `{phone_name?, platform?, window_start_ms?, window_end_ms?, calendars: [{calendar_id, name, account_name?, color?, events: [{uid, title?, starts_at_ms, ends_at_ms?, all_day, location?}]}]}` | The Android app's "Share this phone's calendars with the house": the COMPLETE set this phone shares. Each listed calendar's events are replaced; a calendar of this phone not listed is deleted (unpicked); `calendars: []` deletes them all. All-day instances come as CalendarContract keeps them (UTC midnights) and are stored by their date. One row per (phone, calendar), so a phone never overwrites another's; the id is self-asserted, as everywhere in the device tier. `200 {calendars, events}`. At most one a minute per phone (`429` + `Retry-After`); `413` past 25 calendars, 5,000 events in one, 20,000 in all, or an 8 MB body. **Since V057:** the first snapshot this server stores from a phone answers `calendar_key` (once; `null` after); every later PUT or DELETE for that id must send it as `X-Domovoi-Calendar-Key` (`403` without or wrong). Optional `generation` (an integer that only grows on the phone, e.g. the epoch ms the snapshot was read): `410` when sharing was turned off at or after it (an upload that landed after the DELETE), `409` when a higher one is already stored; drop the upload on either, don't retry it. Optional per event: `ical_uid` (CalendarContract `UID_2445`, used to list one event shared by two phones once) and `busy: true` (a private event: stored as "Busy", title and place dropped). `account_name` is accepted and ignored. Optional `platform`: `"android"` (the default when absent, for older app builds) or `"ios"` (the iPhone app), recorded on the phone's devices row when the snapshot creates it (with `phone_name`); anything else is `422`. A phone not heard from for 7 days has its calendars deleted. |
| `DELETE /api/calendar/phones/{device_id}` | **Device** (with the phone's `X-Domovoi-Calendar-Key`) or **Admin** · `?generation=` | Every calendar the phone shared leaves the house (`204`, also when there was none). From the phone (sharing turned off): its key (`403` without, once it has one) and optionally the `generation` it was at, which refuses a later-arriving older upload (`410`). From an admin (Settings → Household → Calendars, "remove all from this phone"): no key, and the phone's key is forgotten (its next snapshot, if it still shares, is handed a new one). Replacing the household device token (`POST /api/auth/device-token` or its `/rotate`, and the core's `/v1/admin/device-token` equivalents) removes every phone's calendars. |
| `DELETE /api/calendar/phones/{device_id}` | **Device** | Sharing turned off on the phone: every calendar it shared leaves the house. `204`. |

Refreshing (the core's `calendar_feed_refresher` worker, every
`CALENDAR_FEED_TICK_SEC`): a link is read every 30 minutes (every 2 hours
when the internet answer is **Sometimes**, never under **No**), with
`If-None-Match` / `If-Modified-Since`, through `domovoi/net_safety.py`
(every redirect vetted, 10 MB at most); a failure backs off from 15
minutes, doubling, to 12 hours. Recurrences are expanded from 30 days back
to a year ahead (`domovoi/calendar_ics.py`).

### 3.8a Lists

The household's lists (V048, `web/backend/api/lists.py`): To-do and
Shopping from the start, and any list the house makes. The same lists the
voice handler keeps ("add milk to the shopping list"), through the same
code (`domovoi/lists.py`). Like the calendar, reads are **Device read** and
every write is **Device** tier. Every write fires `lists_changed`, pushed as
`lists.changed` on `/ws/state` (a digest, never a name or an item): a page
on screen reads again.

A list is found by a key folded from its name: lowercase letters and
digits, a trailing "list" dropped ("Camping list" is kept as `Camping`),
and "todo" / "to do" / "to-do" / "to-dos" fold onto the To-do list's key,
"grocery" / "groceries" onto Shopping's. Two lists can't share a key.

`HouseholdList`: `{id, name, position, open_count, done_count, created_at,
updated_at}`. `HouseholdListItem`: `{id, list_id, text, done, done_at,
position, added_by_person_id, added_by_name, added_by_room, added_via
("voice" | "screen"), created_at, updated_at}`; `added_by_*` are set only
for a voice add (the recognised person, the room it was said in).

| Method & path | Request | Purpose |
|---|---|---|
| `GET /api/lists` | **Device read** | Every list, in order, with its open and crossed-off counts. |
| `POST /api/lists` | `{name}` (1–60 characters after trimming) | Make a list → `201 HouseholdList`. `409 {detail: {code: "list_name_taken", message}}` when another list has the same key; `409 too_many_lists` past 50. |
| `GET /api/lists/{list_id}` | **Device read** | `{list: HouseholdList, items: [HouseholdListItem]}`, all items in list order (open and crossed off). |
| `PATCH /api/lists/{list_id}` | `{name}` | Rename → `HouseholdList`; `409 list_name_taken`. |
| `DELETE /api/lists/{list_id}` | — | Delete the list and its items → `204`. Clients ask first. |
| `POST /api/lists/{list_id}/items` | `{text}` (1–200) | Add at the end → `201 {item, outcome}`. `outcome`: `added`; `reopened` (the same item, matched by its words, was crossed off: it is open again, at the end); `already` (it is open on the list already: nothing changed). `409 list_full` past 500 items. |
| `PATCH /api/lists/{list_id}/items/{item_id}` | `{text?, done?}` | Change the words, or cross off (`done: true`, sets `done_at`) / put back. `400` for an empty body. |
| `DELETE /api/lists/{list_id}/items/{item_id}` | — | Remove one item → `204`. |
| `PUT /api/lists/{list_id}/items/order` | `{item_ids: [int]}` | Those items first, in that order; any item not named (one added meanwhile) keeps its place after them. Answers the whole list. `400` for an id that isn't on the list. |
| `POST /api/lists/{list_id}/clear-done` | — | Delete the crossed-off items → `{removed}`. |

A list or item that isn't there is `404`; an empty or too-long name or
text, or one holding control characters, is `422`.

### 3.8b Routines (1.6.0)

Routines (V097, `domovoi/routines/`): a name, the words that start it, a
button, optional schedules, optional if-conditions, and an ordered list of
steps the house already knows how to do. The core owns them (it runs them,
keeps their voice words and their schedule); `web/backend/api/routines.py`
proxies `/api/routines…` to the core's `/v1/admin/routines…` at the same
tiers. No routine ships: an empty house lists none.

Tiers: reading is **Device read**; making, changing and deleting are
**Admin (Bearer)** (`require_admin_mutation`, with the pre-setup grace);
**Run now** is **Device** (a household action, like saying its name in a
room).

`Routine`: `{id, name, enabled, definition, next_run_at, last_run_at,
last_result, last_detail, created_at, updated_at, schedule_text,
condition_text, say, name_note}`. `last_result` / a run's `result`: `ok`,
`partial` (some steps didn't work), `failed`, `skipped` (a condition wasn't
met, or it was already running), `missed` (its time passed while the house
was off: never run late). `say`: the words that start it ("Goodnight",
its phrases, "run Goodnight"); `name_note`: set when the bare name is
already a command (it still works after "run").

`definition`:

```json
{"phrases": ["bedtime"],                       // 0-3, each 1-60 characters
 "room": "bedroom",                            // or null: "the room I'm in" off a room
 "schedules": [{"time": "22:30", "repeat": "weekly", "days": [0, 1, 2, 3, 4]}],
 "conditions": [{"kind": "time_between", "start": "20:00", "end": "02:00"}],
 "actions": [{"type": "stop_music", "room": "all", "args": {}, "when": [], "stop_on_fail": false}]}
```

- `schedules` (at most 6): `repeat` `daily`, `weekly` (`days` 0 = Monday …
  6 = Sunday) or `monthly` (`days` 1-31, `-1` the last day). The Domovoi
  server's clock. A date the month lacks is skipped; a time the clocks skip
  runs at the same instant read on the new clock (2:30 → 3:30); a time the
  clocks repeat runs the first time only.
- `conditions` (at most 4, all must hold) and a step's `when` (at most 2):
  `time_between {start, end}` (an end before the start runs past midnight),
  `days {days}`, `music_playing {room}`, `music_not_playing {room}`,
  `talked_recently {hours}`, `quiet_recently {hours}` (1-48: someone has, or
  nobody has, talked to Domovoi; a routine's own steps don't count). Nothing
  else: no expressions.
- `actions` (1-20): `type` is one of the list's `actions[].type`. Core:
  `stop_music`, `set_volume {percent}`, `announce {text}`,
  `calendar_weather {calendar, weather}`, `play {query}`,
  `stop_listen_along`, `timer {minutes}`, `reminder {minutes, message}`.
  A plugin's are `<slug>.<id>` (the `routine-actions` capability,
  [Plugin development](PLUGIN_DEVELOPMENT.md)); one whose plugin is off is
  kept and fails plainly when run. `room`: a room id, `here` or `all` (the
  steps whose `allows_all` is true). A failing step doesn't stop the
  later ones unless `stop_on_fail`.

| Method & path | Request | Purpose |
|---|---|---|
| `GET /api/routines` | **Device read** | `{routines: [Routine], actions: [{type, label, hint, uses_room, allows_all, fields: [{name, label, kind, required, min, max, default, placeholder}], plugin}], conditions: [{kind, label}], example, timezone_note}`. `example` is the empty page's starting point, never saved by itself. |
| `POST /api/routines` | **Admin**, `{name, enabled, definition}` | Make one → `201 Routine`. `400 {detail}`, one plain sentence: a phrase that is already a command ("“stop the music” already does something else (Music)"), a name or phrase another routine has, a step the house can't take, a bad time or day, past 100 routines. |
| `GET /api/routines/{id}` | **Device read** | `Routine` plus `runs` (the newest 20, newest first): `{id, trigger ("voice", "typed", "button", "schedule"), room_id, scheduled_for, started_at, finished_at, result, detail, steps: [{n, type, label, room, status ("ok", "failed", "skipped", "not_run"), detail}]}`. |
| `PUT /api/routines/{id}` | **Admin**, as POST | Change one → `Routine`; its next time is worked out again from now. |
| `DELETE /api/routines/{id}` | **Admin** | Delete it and its log → `{deleted}`. Clients ask first. |
| `POST /api/routines/{id}/run` | **Device**, `{room_id?}` | Run it now (even when turned off; its conditions still apply) → `{result, detail, steps, said}`. `room_id` is "the room I'm in" for this run (default: the routine's room). `said`: words it had for no room. |

The core's routes are the same paths under `/v1/admin/routines` on `:6370`
(§2.8a).

### 3.8c Recipes (1.6.0)

The household's recipes (V100, `web/backend/api/recipes.py`, Tools →
Recipes), through the same code voice cooks from (`domovoi/recipes/store.py`).
Like the lists, reads are **Device read** (the picture, loaded by an
`<img>`, takes the media gate: the read-only media cookie, as the other
pictures do, never a token in its address) and every write is **Device** tier:
anyone in the household may add, change or delete a recipe.

`Recipe`: `{id, title, description, ingredients: [string], steps: [{text,
section}], servings, prep_s, cook_s, total_s, source_url, site_name,
author, notes, has_image, created_at, updated_at}`. `section` is the heading
a step sits under, or null; the times are seconds or null; `source_url` and
`site_name` say where it came from (always kept for an imported one). A
summary row (the list) is `{id, title, site_name, servings, total_s, prep_s,
cook_s, ingredient_count, step_count, has_image, source_url, created_at,
updated_at}`. Text is plain (tags and control characters dropped); at most
200 ingredients and 200 steps, 2,000 recipes a household.

| Method & path | Request | Purpose |
|---|---|---|
| `GET /api/recipes` | `?q=&limit=&offset=` | `{recipes: [summary], total}`, newest change first; `q` searches titles, ingredients, descriptions and site names. |
| `POST /api/recipes` | `Recipe` fields (`title` and at least one ingredient or step) | `201 Recipe`. `422 {detail: {code: recipe_invalid \| recipe_too_long \| recipe_empty, message}}`; `409 too_many_recipes`. |
| `POST /api/recipes/import` | `{url}` · `X-Requested-With` | §2.9c's import, with the caller's credentials. |
| `POST /api/recipes/parse-cooklang` | `{text, title?}` | Cooklang text as recipe fields, for the editor (`{recipe}`); nothing saved. `422 no_recipe` when it has no steps. |
| `GET /api/recipes/{id}` | — | `Recipe`; `404`. |
| `PATCH /api/recipes/{id}` | any `Recipe` fields | The changed `Recipe`; refusals as `POST`. |
| `DELETE /api/recipes/{id}` | — | `204`; `404`. |
| `GET /api/recipes/{id}/image` | — | The picture, as the type its first bytes showed, with `X-Content-Type-Options: nosniff` and a sandboxing CSP; `404` none. |
| `DELETE /api/recipes/{id}/image` | — | `204`: drop the picture. |
| `GET /api/satellites/{room}/cooking` (**Device**) | — | §2.9c's room step (the video satellite's kiosk shows it in large text). |

### 3.9 Config and version

| Method & path | Auth | Request | Purpose |
|---|---|---|---|
| `GET /api/config` | Open | — | Static UI bootstrap: `{bot_name, tts_voice, rooms, web_version, wake_word_min_clips, home_problems_visibility, internet_access}`. `internet_access` is the internet answer (`""` while unanswered, `always`, `sometimes`, `never`), read from this process's environment and `domovoi/.env`: the dashboard greys online controls under `never` and shows the Home row while it is `""`. `home_problems_visibility` (`everyone` \| `summary` \| `admins`, the admin-set `HOME_PROBLEMS_VISIBILITY`) decides who sees the Home page's problem rows; it is the one household setting this response carries, read live from the core's snapshot. |
| `GET /api/config/editable` | **Admin read (Bearer or cookie)** | — | Proxy → core `GET /v1/admin/config` (live values; plugin secrets pre-masked). |
| `PATCH /api/config/editable` | **Admin, security tier** | `{"changes": {...}, "follow_internet": [...]?, "plugin": "slug"?}` | Proxy → core `POST /v1/admin/config`. With `plugin`, `changes` are that plugin's own settings (the rows `plugin_fields` lists): validated by its model, written to `~/.domovoi/plugins/<slug>.env`; `404` when it has none. Returns `{applied, restart_required, rejected, normalized}` (plus `followed` when `follow_internet` was sent). |
| `POST /api/config/held-off/dismiss` | **Admin, security tier** | — | Proxy → core `POST /v1/admin/held-off/dismiss`. |
| `POST /api/config/search-test` | **Admin, security tier** | `{"kind", "key"?, "url"?}` | Proxy → core `POST /v1/admin/config/search-test`; gated at both hops. |
| `POST /api/config/acoustid-test` | **Admin, security tier** | `{"key": "..."?}` | Proxy → core `POST /v1/admin/config/acoustid-test` (auth forwarded); gated at both hops. |
| `GET /api/config/internet` | **Admin read (Bearer or cookie)** | — | Proxy → core `GET /v1/admin/internet` (auth forwarded): what Settings → Privacy → Internet shows. |
| `POST /api/config/internet/search-helper` | **Admin** | `{}` | Proxy → core `POST /v1/admin/internet/search-helper`: Settings → Privacy → Internet's "start it again". |
| `GET /api/config/version` | **Device read (core decides)** | — | Proxy → core `GET /v1/admin/version`; the caller's token and cookie are forwarded, and the core's `401` comes back as it is (version label, restart mode, the update unit's `last_update` and `bad_sha`). This process adds to `plugins_pending_restart` every plugin whose web module it imported at an older version than the registry row now holds, or that was uninstalled and installed again since it imported it (`where` gains `"web"`; a plugin only this process holds old code for is its own entry), and sets `restart_required` when anything is listed. |
| `GET /api/config/server-identity` | Open | — | Proxy → the `identity` block of core `GET /v1/health`: `{algorithm, fingerprint, public_key}`. What Settings → About shows, so a person can compare this server's fingerprint with the one printed on a prepared satellite card. |
| `POST /api/config/version/check` | **Device** | — | Proxy → core upstream check (with `updates`, since 1.5.0). |
| `GET /api/updates/notice` | **Device read** (token or cookie, forwarded) | — | Since 1.5.0. Proxy → core `GET /v1/updates/notice` (Home's update row, on the dashboard and on both phone apps, which read it with the household token and show the household member's row). An unpaired browser gets `401` and no row. |
| `GET /api/house-check` | **Device read** (token or cookie, forwarded) | — | Since 1.6.0. Proxy → core `GET /v1/house-check` (Home's "is my house OK?" card and the top of Settings → System → Health); the core decides from the forwarded credential whether the answer is an admin's. An unpaired browser gets `401` and no card. |
| `POST /api/config/version/pull` | **Admin, security tier** (`501` before setup) | — | Proxy → core pull (fetch, signature check, fast-forward to the checked SHA); the core's answer, `signature` included, comes back as it is. |
| `POST /api/config/version/channel` | **Admin, security tier** | `{"channel": "stable"\|"main"}` | Proxy → core channel switch (Settings → About & updates's **updates**: the **Development channel (unsigned)** switch, `main` on, `stable` off). Gated at both hops. |
| `POST /api/config/version/dev-notice/dismiss` | **Admin, security tier** | — | Proxy → core `POST /v1/admin/version/dev-notice/dismiss` (the one-time development-channel notice's **Got it**). Gated at both hops. |
| `POST /api/config/version/put-back` | **Admin, security tier** | `{"checkout_sha": "…", "installed_sha": "…"}` | Since 1.6.0: proxy → core `POST /v1/admin/version/put-back` (About & updates's **Put the files back**, after its confirmation). Gated at both hops; like every write under `/api/`, refused without `X-Requested-With`. |
| `POST /api/config/version/windows-request` | **Admin, security tier** | `{"after_linux": bool}` (optional) | A Windows install's **Update Domovoi**, its Windows half: proxy → core `POST /v1/admin/windows/request`, with `on_this_pc` set here from the browser's own address (a loopback peer on a loopback `Host` with no forwarding header: `domovoi/local_peer.py`, the rule the tray's routes and the satellite card's `POST /claim` use). Gated at both hops. |
| `POST /api/config/version/windows-request/cancel` | **Admin, security tier** | — | Proxy → core `POST /v1/admin/windows/request/cancel`. |
| `GET /api/lan-name` | **Device read** | — | Proxy → core `GET /v1/lan-name` (Settings → System → Advanced, the network name card under Admin). |
| `PUT /api/lan-name` | **Admin** | `{name?, enabled?}` | Proxy → core `PUT /v1/lan-name`; `202` while the name is checked on the network, `400` with the reason. |
| `GET /api/short-address` | **Device read** | — | The short address (1.4.0, `web/backend/short_address.py`; Settings → System → Advanced, under the network name; the header reads it to choose the address it shows): `{enabled, state, port, dashboard_port, message}`. `state`: `on` (port 80 answers with a redirect to the same host on `dashboard_port`), `off` (switched off), `taken` (something else on the computer uses port 80; on a Mac install also when the Mac's helper reports that another program on the Mac itself serves port 80, so the Mac doesn't redirect it: `/var/lib/domovoi-mac/short_address.json`, believed only while root's alone; the message then names that program), `no_permission` (the dashboard may not bind a low port: a service unit from before 1.4.0, until the next update), `failed`, or `unsupported` (not a Linux server). `message` is the line Settings shows, e.g. "Short address off: something else on this computer uses port 80." Answered by the web process itself, no core hop. |
| `PUT /api/short-address` | **Admin** | `{enabled: bool}` | Switch it off (frees port 80 at once) or on (binds port 80 again if it's free). Saved in `~/.domovoi/short_address.json`; the answer is the read above. `422` for anything but a boolean. |
| `GET\|HEAD http://<server>/<path>` (port 80) | Open | — | Not an API: the short address. `302` to `http://<same host>:6369/<path>` (query kept, `Cache-Control: no-store`) when the `Host` is the server's own address or name (its host name, its network name with or without `.local`, the claimed name, an exact `TRUSTED_HOSTS` name; `localhost` only from the server itself); `400` for any other host, no host, two hosts, a port other than 80, or a target that isn't `/path?query` in printable ASCII; `405` (`Allow: GET, HEAD`) for every other method; `431` for a head over 8 KB. Never serves anything else. |
| `POST /api/satellites/enrolment` | **Admin** | `{room, core?}` or `{in_room, room?, core?}` | Settings → Rooms → add a spare device (2026-10-13). With `in_room` (1.5.0, a room id: "Add a satellite to the Kitchen") the core names the device (`POST /v1/admin/rooms/{in_room}/invite`: "Kitchen 2", or `room` again when it names a code made before), the payload carries `in=<in_room>`, the answer's `in_room` says so and `conflict` is `null`; the core remembers the invitation (30 days), so the approval card pre-selects the room even for an app that ignores `in=`. Answer: `{payload, join_url, room, room_id, in_room, core, fingerprint, bundle_sha256, bundle_size, command, command_windows, windows_runtime, linux_runtime, android_app, usb_stick, conflict}`; `join_url` is what the QR code carries, `<core>/join#<payload>` (the server's join page, which hands the phone the app; the app's scanner reads the payload out of it), `android_app` the core's `GET /v1/admin/android-app` answer or `null` (read only: making a code never downloads the app); `command_windows` is the one-line Windows PowerShell command (the same digest check, then `satellite/scripts/install-windows.ps1`), `windows_runtime` the core's `GET /v1/admin/satellite-windows` answer or `null`, `linux_runtime` the core's `GET /v1/admin/satellite-linux` answer or `null` — the enrolment payload (`domovoi-room:1?…`, docs/uml/satellite-protocol.md "Enrolling a spare device"), the room id it connects as, the core it pins (`core` overrides the address this server finds for itself), the one-line Linux install command, and why the room is taken when it is. Writes nothing. `422 {reason, message}` for a room name or address the payload can't carry (`not_home_network` included); `503` when the core gives no identity; the core's `423` passes through while frozen. |
| `GET /api/satellites/usb-stick` | **Admin read** | — | Proxy → core `GET /v1/admin/usb-stick` (the old-computer card). The enrolment answer carries the same status as `usb_stick`. |
| `POST /api/satellites/usb-stick` | **Admin** | `{room, core?}` | **Prepare the stick**: the enrolment payload for `room` (as `POST /api/satellites/enrolment` makes it) handed to core `POST /v1/admin/usb-stick/build`; its answer plus `{room, room_id, core, conflict}`, or the core's `409 {reason, message}` verbatim. `422` for a room the code can't carry, before the core is asked. |
| `DELETE /api/satellites/usb-stick/{build_id}` | **Admin** | — | Proxy → core `DELETE /v1/admin/usb-stick/builds/{build_id}` (**remove it from this server**); `404` for an id that isn't one. |
| `GET /api/offline-kit` | **Admin read** | `?targets=&includes=&household=&stick_gb=` | Proxy → core `GET /v1/admin/offline-kit` (Settings → System → Offline kit); the finished kit's links made absolute with the server's address. |
| `POST /api/offline-kit` | **Admin** | `{targets, includes, household, stick_gb, force}` | **Make the kit**: core `POST /v1/admin/offline-kit/build` with the server's address as phones and Imager reach it (the join page's); the core's `409 {reason, message}` verbatim. |
| `POST /api/offline-kit/cancel` | **Admin** | — | Proxy → core `POST /v1/admin/offline-kit/cancel` (**stop**). |
| `DELETE /api/offline-kit/{build_id}` | **Admin** | — | Proxy → core `DELETE /v1/admin/offline-kit/builds/{build_id}` (**delete the kit**); `404` for an id that isn't one. |
| `POST /api/offline-kit/{build_id}/ticket` | **Admin** | — | Proxy → core `POST /v1/admin/offline-kit/builds/{build_id}/ticket`, plus `url`: the dashboard link below with the ticket. |
| `GET /api/offline-kit/{build_id}/{image}` | Open here; the core checks (`?ticket=` or the Bearer) | `?ticket=` | The kit's image streamed from core `GET /v1/offline-kit/{build_id}/{image}` with the caller's credentials and ticket, as a normal download (to disk): how the card downloads a kit with household items. `404` for a name that isn't a kit image; the core's `401`/`404`/`423` passed on. |
| `GET /api/offline-kit/update` | **Admin read** | — | Proxy → core `GET /v1/admin/offline-kit/update` (About & updates → **Update from an offline kit**). |
| `POST /api/offline-kit/update` | **Security** | raw `kit.json` | Proxy → core `POST /v1/admin/offline-kit/update`, the body forwarded as it is; refusals verbatim. |
| `PUT /api/offline-kit/update/{sid}/file` | **Security** | `?path=&offset=`; raw body ≤ 16 MiB | Proxy → core `PUT /v1/admin/offline-kit/update/{sid}/file`: one piece of a kit file. |
| `POST /api/offline-kit/update/{sid}/apply` | **Security** | — | Proxy → core `POST /v1/admin/offline-kit/update/{sid}/apply` (**update now**). |
| `DELETE /api/offline-kit/update` | **Security** | — | Proxy → core `DELETE /v1/admin/offline-kit/update` (**cancel**). |
| `GET /api/backup` | **Security read** | — | Proxy → core `GET /v1/admin/backup` (Settings → System → Backup & move). |
| `GET /api/backup/estimate` | **Security read** | `?folder=&media=` | Proxy → core `GET /v1/admin/backup/estimate`. |
| `GET /api/backup/archives` | **Security read** | `?folder=` | Proxy → core `GET /v1/admin/backup/archives`. |
| `POST /api/backup` | **Security** | `{folder, include_media, password}` | Proxy → core `POST /v1/admin/backup` (**Back up now**); refusals verbatim. |
| `POST /api/backup/verify` | **Security** | `{path, password}` | Proxy → core `POST /v1/admin/backup/verify` (**Check this backup**). |
| `POST /api/backup/restore` | **Security** | `{path, password}` | Proxy → core `POST /v1/admin/backup/restore` (**Restore**). |
| `POST /api/backup/cancel` | **Security** | — | Proxy → core `POST /v1/admin/backup/cancel` (**stop**). |
| `GET /api/satellites/windows-runtime` | **Admin read** | — | Proxy → core `GET /v1/admin/satellite-windows`. |
| `POST /api/satellites/windows-runtime/fetch` | **Admin** | — | Proxy → core `POST /v1/admin/satellite-windows/fetch` (the card's **get the Windows files**). |
| `GET /api/satellites/windows-setup` | **Admin read** | — | Proxy → core `GET /v1/admin/satellite-setup`. |
| `POST /api/satellites/windows-setup/fetch` | **Admin** | — | Proxy → core `POST /v1/admin/satellite-setup/fetch` (the card's **get the Windows Setup**). |
| `GET /api/satellites/android-app` | **Admin read** | — | Proxy → core `GET /v1/admin/android-app`: `ready` (a phone can install the app from here now), `current_ready` (and it is the release this server's version names; `newer` set while an older one serves), `missing`, sizes, `fetch`, `auto` (the refresh after an update), `internet_off`. |
| `POST /api/satellites/android-app/fetch` | **Admin** | — | Proxy → core `POST /v1/admin/android-app/fetch`: the cards' **Download the app to this server**. The other downloads are the install's (`scripts/linux/provision.sh`, the `phone-app` step, with the other install-time downloads, 2026-11-15) and the core's own refresh after an update, where an older release is already held and internet access is anything but `never` (`domovoi/android_app.py` `auto_refresh`). |
| `POST /api/satellites/android-app/upload` | **Admin** | multipart `file` | Streamed through to core `POST /v1/admin/android-app/upload` without being held here (the card's **upload an APK**); the core's answer verbatim. `415` for anything but a multipart upload. |
| `GET /api/satellites/linux-runtime` | **Admin read** | — | Proxy → core `GET /v1/admin/satellite-linux`. |
| `POST /api/satellites/linux-runtime/fetch` | **Admin** | — | Proxy → core `POST /v1/admin/satellite-linux/fetch` (the card's **get the Linux Python**). |
| `GET /api/satellites/{satellite_id}/problems` | **Admin read** | — | Proxy → core `GET /v1/admin/satellites/{satellite_id}/problems`: what went wrong between the satellite and the server lately (§3.7a). |
| `GET /api/satellites/approvals` | **Admin read** | — | Proxy → pending approvals. Declared before `/{room_id}` so the path parameter can't shadow it. |
| `POST /api/satellites/approvals/{room_id}/approve` | **Admin, security tier** | `{code}` | Proxy → approve (`501` before setup at both hops). `code` must be digits; the core compares it and counts the attempt — or, for a device that checks the code itself, answers `{approved: false, waiting_for_device: true}` until the device confirms on its next visit. |
| `GET /api/satellites/join-problems` | **Admin read** | — | Proxy → `GET /v1/admin/satellites/join-problems`: why room devices could not join lately, `{problems: [{kind, subject, text, count, at}]}`, shown in Settings → Rooms. |
| `POST /api/satellites/approvals/{room_id}/reject` | **Admin, security tier** | — | Proxy → reject (`501` before setup at both hops). |
| `GET /api/config/core/restart` | **Device read** | — | Whether the core's event loop answers (any answer on `GET /v1/alive` within 3 s), and when it doesn't, what `POST` below would do: `{answering, db_down, health, capable, how, why, starting, manual_command, silent_sec, silence_needed_sec}`. While it answers, `health` is the status `/v1/health` gave (`null`: none in 3 s) and `db_down` is true for its database's `503`; nothing is offered. `silent_sec` is how long the core has given no answer, as this process has watched it (each read counts; more than 12 s between two silent probes starts the count again), and `silence_needed_sec` how long a press needs (`LOOP_WATCHDOG_STALL_SEC` + 15 s, at least 45). `how` is `signal` (the web ends the core's main process; systemd's `Restart=` starts it again) or `sudo` (the core's own restart grant, where this process can use it); `why` says why not, `starting` is true while the core is starting (systemd says so, or, under a unit that isn't `Type=notify`, it hasn't left its ready note, one naming its PID written after it started, and started less than `LOOP_WATCHDOG_STARTUP_SEC` ago) or was just restarted, and must be left to it, `manual_command` is the command for a person (`null` without systemd). |
| `POST /api/config/core/restart` | **Admin, security tier, checked by the web** | — | Restart a core that doesn't answer: the web checks the Bearer against the shared `admin_sessions` table itself (the core can't), refuses while the core's loop answers at all (`ok: false, answering: true`, with `db_down` when its database is down: a restart can't help; otherwise use the restart below) or is starting, waits until it has given no answer for `silence_needed_sec` (asking every second; an answer meanwhile ends the wait with `answering: true`, a new main PID with `starting: true`), reads every guard again for the same process, then sends the core SIGUSR1 (faulthandler writes every stack to `~/.domovoi/logs/core-faulthandler.log`) and SIGKILL, and notes it for `last_watchdog_restart`. One press at a time: another meanwhile gets `ok: false` and *a restart is already under way*. `{ok, how, error, answering, db_down, starting, manual_command}`; clients then poll `GET /api/health` until `domovoi_reachable` is true. No privilege: the shipped web unit keeps `NoNewPrivileges`. See [LINUX_HOST.md](LINUX_HOST.md#the-loop-watchdog). |
| `POST /api/config/version/restart` | **Admin, security tier** | — | Proxy → core service restart (or update unit start). Gated at both hops. The connection drops moments after the response; clients treat that as success and poll `GET /api/config/version` until the server is back on a fresh start with `restart_required` clear: `started_at` differs from a read taken at the press (the old process answers for a moment after the response, and a restart with nothing waiting never set `restart_required`). In `update` mode they stop instead when `last_update` shows a finished run newer than the one before the press: a refused or rolled-back update never clears `restart_required` the way a successful one does. Either way the wait also outlasts `restart_in_progress`. An answer of `ok: false, in_progress: true` (or a read at the press that already shows `restart_in_progress`) means another restart got there first: clients poll until `restart_in_progress` clears and report that run's `last_update`, and so does a dashboard loaded while one is under way. |

### 3.9a The container guard

Reads straight from `container_incidents`; actions proxy to the core (§2.6a)
with the caller's credential forwarded and the same gate at both hops.

| Method & path | Auth | Request | Purpose |
|---|---|---|---|
| `GET /api/containers/summary` | Open | — | `{attention, tone: "err"\|"warn"\|null, text}` — for a browser with no household credential: whether something needs an admin's attention (`text` is "Something needs an admin's attention.") and the banner's colour. Never which container or what failed. |
| `GET /api/containers/incidents` | **Device read** | — | `{incidents, banner, frozen, attention}`. `incidents`: the open incidents and those resolved in the last 24 h, open first then newest, **at most 50 rows**: `{id, class: failure\|tamper, kind: missing\|stopped\|restarting\|unhealthy\|oneshot_failed\|daemon\|outdated\|image\|unknown\|config, severity: error\|warn, label, summary, owner, container, opened_at, last_seen_at, resolved_at, resolution: recovered\|no_longer_expected\|cleared\|null, acknowledged, acknowledged_at, cleared_at, open, freezes, can_acknowledge, can_clear}`; an admin caller (Bearer or cookie) also gets `expected`, `found`, `acknowledged_by`, `cleared_by`, `clear_note`. `banner`: `{show, tone: tamper\|error\|warn\|null, text, count, incident_ids, frozen}` — shown while a tamper incident is open or a failure is open and unacknowledged. `outdated` is a failure (amber): a compose or plugin container on another registry image of its own repository than its pin (recreate it). A failure back within 15 minutes of resolving reopens its row (same `id`, no new notification). `[]` / no banner when V024 is missing, and nothing at all while the database is down (on a compose install that includes Docker being down: Home's `db` row is what shows then). Live on the `containers` channel (§1.5). |
| `GET /api/containers/status` | **Admin read** | — | Proxy → core `GET /v1/admin/containers`. |
| `POST /api/containers/check` | **Admin (Bearer)** | — | Proxy → core check. |
| `POST /api/containers/mpd-image/rebuild` | **Admin, security tier** (`501` before setup) | — | Proxy → core music player image rebuild (waits up to 12 minutes). |
| `POST /api/containers/incidents/{id}/acknowledge` | **Admin (Bearer)** | — | Proxy → core acknowledge. |
| `POST /api/containers/incidents/{id}/clear` | **Admin, security tier** (`501` before setup) | `{"note"?}` | Proxy → core clear. |

`GET /api/plugins` rows carry `containers` (as the install preview, §2.3),
`containers_watched` and `containers_unwatched`.

### 3.10 Playlists

Reads are **Open**; every write is **Device** tier. A playlist made from
the music files (`"imported": true`: an `.m3u`/`.m3u8` file or the songs'
own `PLAYLIST` tags, V058) is read-only: `PATCH`, `DELETE`, adding,
removing and reordering answer `409`; copy it to change it.

| Method & path | Request | Purpose |
|---|---|---|
| `GET /api/playlists` | — | All playlists (plus the virtual Favorites). |
| `POST /api/playlists` | `PlaylistCreate` | Create a playlist. |
| `PATCH /api/playlists/{playlist_id}` | `PlaylistPatch` | Rename / edit. |
| `DELETE /api/playlists/{playlist_id}` | — | Delete. |
| `GET /api/playlists/{playlist_id}/tracks` | — | Ordered tracks. |
| `POST /api/playlists/{playlist_id}/tracks` | `PlaylistTrackAdd` | Add a library track: `{track_id}` (204; 404 unknown song, 409 already there), or many at once: `{track_ids: [...]}` (up to 500, in order, after the last song; songs already there or sent twice are kept once, ids the library doesn't have are left out) → 200 `{added, duplicates, missing}`. The browser's "save as playlist" sends the whole queue in one request. Favorites (`0`) is refused with 400 either way; a playlist made from the music files with 409, either way (nothing is added). |
| `PATCH /api/playlists/{playlist_id}/order` | `PlaylistReorder` | Reorder. |
| `DELETE /api/playlists/{playlist_id}/tracks/{track_id}` | — | Remove a track. |
| `POST /api/playlists/{playlist_id}/copy` | — | A new household playlist with the same songs in the same order, named "<name> (copy)" (V058); how a playlist made from the music files is changed. `201` with the `Playlist`. |

### 3.11 Voices and greetings

Reads are **Open**; every mutation (`POST` / `PATCH` / `DELETE`) is
**Admin (Bearer)** via `require_admin_mutation` — these rows decide what
every satellite says and in whose voice, and a Piper upload puts a model
file on the server. Mutations trigger the core's background clip re-render
(`/v1/admin/sounds/regenerate`) so satellites pick up new audio.

| Method & path | Request | Purpose |
|---|---|---|
| `GET /api/greetings` | — | The wake-greeting bank (`{name}` placeholder resolves to the bot name). |
| `POST /api/greetings` | `GreetingCreate` | Add a greeting line. |
| `PATCH /api/greetings/{greeting_id}` | `GreetingPatch` | Edit / enable / disable. |
| `DELETE /api/greetings/{greeting_id}` | — | Delete. |
| `GET /api/voices` | — | The voice registry (engine, model ref, default flag), and per row `sample`: what its play button plays (`"voice"` live, `"clip"` a shipped voice's built-in clip before it is downloaded, `null` nothing: no button) and `problem`: why a Piper voice can't speak here, in words (a voice trained on espeak phonemes other than English `"en"` / `"en-us"`; rooms set to it speak with the system voice), else `null`. |
| `GET /api/voices/{voice_id}/sample` | — | WAV sample — proxies the core's live TTS (`/v1/admin/voices/sample`); the web process has no TTS of its own. A shipped voice not downloaded yet answers its built-in clip (`audio/ogg`, Opus). `409` for a leftover Microsoft Edge row (the core removes them at boot), for a Piper voice that can't speak here (with the reason), and from the core when another voice would have answered. Every refusal from the core passes through with its status and its own `detail` (a `4xx`; anything else is a `502` whose detail names it): the page shows that sentence, never a bare "502 Bad Gateway". A catalogue voice registered but not downloaded yet (an install's kept Cori) is fetched on its first sample, waiting up to 120 s. |
| `POST /api/voices/piper` | multipart (`.onnx` + config) | Upload a local piper voice: trained on espeak's English phonemes, American (`"en-us"`) or British (`"en"`), as its config's `espeak.voice` says. `201` with the row (its `problem` says why another phoneme set can't speak here; it is kept). Both files are streamed to disk under a byte budget — the model at 200 MB, the config at 4 MB — and an upload over either one is answered `413` while it is still arriving, leaving nothing on disk. A request whose declared `Content-Length` is over 210 MB is refused before its body is read at all. |
| `PATCH /api/voices/{voice_id}` | `VoicePatch` | Rename / set default. |
| `DELETE /api/voices/{voice_id}` | — | Remove a voice. `204`. |

### 3.11a Domovoi's voice and the "say it like" list

Domovoi speaks with one of three public-domain Piper voices, fed by its own
text-to-phoneme converter (`domovoi/phonemizer`), and an owner can tell the
converter how to say a word. The phone runs the same converter and voices
and reads the server's choice and list here (`web/backend/api/voice.py`;
the data model in `domovoi/voice_settings.py`; the "say it like" format in
`domovoi/phonemizer/README.md`). Reads are **Device** (`X-Device-Token` or
an admin Bearer); changes are **Admin (Bearer)**. Every write answers with
the `GET /api/voice` body, then asks the core to reload the list
(`/v1/admin/pronunciations/reload`) or re-render the clips
(`/v1/admin/sounds/regenerate`), best-effort.

| Method & path | Auth | Request | Purpose |
|---|---|---|---|
| `GET /api/voice` | Device | — | `{"voices": [{"id", "name", "sex", "sample_rate", "size_bytes", "sha256"}], "server_voice": "<id>", "pronunciations": [{"word", "say_like"}], "updated_at": "<UTC, ISO 8601, Z>"}`. `voices`: the three (`en_US-norman-medium` Norman, `en_US-kristin-medium` Kristin, `en_US-ljspeech-medium` Linda), each `.onnx` with its size and SHA-256 at rhasspy/piper-voices revision `c10ece1a…`. `server_voice`: the voice registry's default when it is one of the three, else `TTS_PIPER_VOICE`. `pronunciations`: the effective list (the shipped entries with the owner's changes and removals applied), in order. `updated_at` moves whenever the list or the server's voice changes. |
| `GET /api/voice/samples` | Device | — | `{"samples": {"<id>": "voice" \| "clip" \| null}}`: what each of the three voices' play button plays: synthesized live (the voice is on this server), its built-in clip (not downloaded yet), or nothing (no button). |
| `GET /api/voice/sample/{voice_id}` | Device | — | A sample in one of the three voices: a sentence synthesized live, `audio/wav` (proxies `/v1/admin/voices/sample`), when the voice is on this server; else its built-in clip, `audio/ogg` (Opus, `domovoi/voice_clips/`, "Hi, I'm Norman. This is how Domovoi sounds."). `X-Sample-Source` says which. `404` for another id. |
| `PUT /api/voice/server` | Admin | `{"voice": "<id>"}` | Make one of the three the server's voice: the registry's default (rooms without a voice of their own speak in it); clips re-render. `400` for another id. |
| `POST /api/voice/pronunciations` | Admin | `{"word", "say_like"}` | Add a word, or change how a listed one is said (matched without regard to case or accents). `400` with the reason when the converter can't use it; `409` past 500 words of the owner's own (the shipped words don't count). |
| `DELETE /api/voice/pronunciations/{word}` | Admin | — | Take a word off the list: the owner's own word is deleted; a shipped one stays off until added again or the defaults are put back. `404` when it isn't listed. |
| `POST /api/voice/pronunciations/defaults` | Admin | — | Put the shipped entries back: the owner's changes to them are deleted, so the defaults of the release the box runs apply (later releases' too); the owner's own words stay. |
| `POST /api/voice/pronunciations/preview` | Device | `{"word", "say_like", "voice"?}` | Hear an entry before saving it: `audio/wav` from `/v1/admin/voice/say-like`, phonemes in `X-Phonemes`. `400` for an unusable entry or unknown voice; a refusal from the core passes through with its own `detail`, as for the samples. |

### 3.12 Wake words

Reads are **Open**, except a clip's audio — a recording of somebody in the
house saying the phrase — which is **Device read** (paired devices only; the
dashboard's `<audio>` carries the token as `?device_token=`), and the
training card's status and footprint, **Admin reads**. Every mutation
(`POST` / `PATCH` / `DELETE`, including
clip selection and deletion and the record / score / push proxies) is
**Admin (Bearer)** via `require_admin_mutation` — this surface decides what
the house listens for — except turning training on or off, which is the
**Admin, security tier**. Recording, scoring, pushing, stopping a training and
the training switch proxy to the core (which owns the satellite sessions, openWakeWord, the model files
and the trainer); training is picked up by the core's background trainer.
A new room is given the household's wake word the first time it connects
(`domovoi_v1`, "Domovoi", on a new install; `hey_jarvis` on an older one;
rooms that already have a word keep it: `domovoi/wake_default.py`); this
surface sets that word and trains custom ones.

| Method & path | Request | Purpose |
|---|---|---|
| `GET /api/wake-words` | — | Registry: slug, status (`recording`/`training`/`ready`/`failed`), clip counts, threshold, and `new_clips`: the clips recorded since the last successful training (0 for a word with no model). |
| `POST /api/wake-words` | `WakeWordCreate` | Create a wake word (starts in `recording`). `201`. `phrase` must match `^[A-Za-z0-9 ,.'-]+$` (letters, digits, spaces and spoken punctuation, ≤ 120 chars) — it becomes an argument to the training command (`WAKE_WORD_TRAIN_COMMAND`), so `422` for anything else. |
| `POST /api/wake-words/{id}/record/start` | `{room_id}` | Admin, security tier (`501` before setup). Proxy → core: satellite starts capturing positive clips, added after the existing ones (any status but `training`; the core's `409` reasons pass through). |
| `POST /api/wake-words/{id}/record/stop` | `{room_id}` | Proxy → core: stop capturing. |
| `POST /api/wake-words/{id}/train` | — | Queue training (the background trainer picks it up). Needs the word in `recording`, `failed` (it trains again on the clips it has) or `ready` (Train again: every selected clip, the new ones included; its current model stays in use until the new one lands, and a failed or stopped retrain leaves it `ready` with the reason in `error`), not already `training`, with at least `wake_word_min_clips` (15) selected clips, else `409`. The route doesn't check that training is on: the dashboard greys **Train** until it is, and a word queued while it is off waits in `training`. |
| `GET /api/wake-words/trainer` | **Admin read** | Proxy → `GET /v1/admin/wake/trainer` (§2.7) with the caller's credentials: whether training is on, the setup job, and what training needs against this server. |
| `POST /api/wake-words/trainer/enable` | **Admin, security tier** · `{cpu_ok, disk_ok}` | Proxy → `POST /v1/admin/wake/trainer/enable` (§2.7): `200` with the status (the job runs in the background), `409` with the reason it can't start, `501` before setup. |
| `GET /api/wake-words/trainer/footprint` | **Admin read** | Proxy → `GET /v1/admin/wake/trainer/footprint` (§2.7): what **Turn off and free the space** removes, with Docker's sizes. |
| `POST /api/wake-words/trainer/disable` | **Admin, security tier** | Proxy → `POST /v1/admin/wake/trainer/disable` (§2.7): training off, the trainer image, its build cache and the cache volume removed. `409` while it is busy. |
| `POST /api/wake-words/{id}/train/stop` | — | Proxy → `POST /v1/admin/wake/train/stop` (§2.7): stop this word's training; it goes back to `recording` (`ready` when it had a model) with its clips. |
| `GET /api/wake-words/{id}/clips` | — | Recorded clips in clip-number order, with quality analysis, selection state and origin (`room`, `take_started_at`, `recorded_at`; null for clips recorded before 2026-11). |
| `GET /api/wake-words/{id}/clips/{name}/audio` | **Device read** · `?variant=raw\|trimmed` | Listen to one clip. |
| `PATCH /api/wake-words/{id}/clips/{name}` | `{selected}` | Include/exclude one clip from training. |
| `POST /api/wake-words/{id}/clips/selection` | `ClipSelectionBody` | Bulk select/deselect. |
| `POST /api/wake-words/{id}/clips/reanalyze` | — | Re-run clip quality analysis. |
| `DELETE /api/wake-words/{id}/clips/{name}` | **Admin** | Delete a clip (and its analysis); `clip_count` follows the files. `204`. |
| `DELETE /api/wake-words/{id}/clips` | **Admin** | Delete every clip of the word, with its analysis and training copy; the word, its model and its rooms are untouched, and later clips keep numbering after the last trained one. `{deleted, clip_count}`. `409` while the word trains. |
| `POST /api/wake-words/{id}/score` | — | Proxy → core offline scoring (`501` when openWakeWord isn't installed). |
| `POST /api/wake-words/{id}/push` | `{room_id}` | Proxy → core: deploy the trained model to a satellite. |
| `GET /api/wake-words/default` | **Admin read** | Proxy → `GET /v1/admin/wake/default`: the household's wake word, the words it can be, rooms waiting for it, and `note` when rooms can't be given it (or can't wake at all). |
| `PUT /api/wake-words/default` | **Admin** · `{slug}` | Proxy → core: the word NEW rooms are given. `409` for an unknown or untrained word. Rooms that have a word keep it. |
| `POST /api/wake-words/default/download` | **Admin** | Proxy → core: download the household's published word now; `download: {ok, message}` says why not. |
| `POST /api/wake-words/use` | **Admin** · `{room_id, slug}` | Proxy → `POST /v1/admin/wake/use`: give a room `hey_jarvis` or a published word. |
| `PUT /api/wake-words/room` | **Admin** · `{room_id, slugs}` | Proxy → `PUT /v1/admin/wake/room`: set a room's wake words (up to 5, main word first; the room's Settings in the dashboard). |
| `GET /api/wake-words/tuning` | **Admin read** | Proxy → `GET /v1/admin/wake/tuning`: the "Tune Domovoi to your household" card's state. |
| `POST /api/wake-words/tuning`, `/tuning/undo`, `/tuning/use` | **Admin** | Proxy → core: start tuning, go back to the standard Domovoi word, use the tuned word again. `DELETE /api/wake-words/{id}` answers `409` for the tuned copy while rooms use it. |
| `GET /api/wake-words/{id}/test` | **Admin read** · `?sensitivity=`, `?all_voices=` | Proxy → `GET /v1/admin/wake/test/{id}` (§2.7). |
| `GET /api/wake-words/{id}/test/samples/{name}/audio` | **Device read** | One of the test's kept clips (`s01.wav` … `s12.wav`, synthetic voices); `404` once a newer test or training replaced it. |
| `POST /api/wake-words/{id}/test` | **Admin** | Proxy → core: **Test this word**. |
| `POST /api/wake-words/{id}/test/stop` | **Admin** | Proxy → core: stop the test. |
| `GET /api/wake-words/{id}/export` | **Admin read** | Proxy → `GET /v1/admin/wake/export/{id}` (§2.7): **Download**, the zip with the model, `SHA256SUMS`, `MODEL_CARD.md` and `LICENSE-NOTICE.md`. The core's `404`/`409` pass through; `502` when it can't be reached. |
| `PATCH /api/wake-words/{id}` | `WakeWordPatch` | Edit name / threshold / default, and `phrase`: how the trainer's voices say the word (a respelling; the slug the rooms use stays). `409` for a new phrase while the word trains. |
| `POST /api/wake-words/import/check` | **Admin, security tier** · the zip as the body | "Add a wake word from a file": proxy → `POST /v1/admin/wake/import/check` (§2.7). Adds nothing. At most 6 MiB (`413`). |
| `POST /api/wake-words/import` | **Admin, security tier** · `?name=&phrase=&threshold=`, the zip as the body | Proxy → `POST /v1/admin/wake/import` (§2.7): `201 {id, slug, name}`; `409` for a taken or reserved name; `422`/`413` for a file that isn't a plain wake word. A word added this way has `imported: true`: recording, `…/score`, `…/train` and `…/synthetic-copy` answer `409`. `threshold` is 0.3 to 0.95. |
| `POST /api/wake-words/{id}/synthetic-copy` | **Admin** | "Train on synthetic voices only" for a word that uses recordings: a new word "<name> (synthetic voices)", slug `<slug>_synthetic`, same phrase and threshold, `synthetic_only: true`, queued for training at once. Its own model file, so the recorded word's model is never replaced. `201`; `409` when the copy exists or the word is synthetic-only itself. |
| `GET /api/wake-words/preview` | **Admin read** | Proxy → `GET /v1/admin/wake/preview` (§2.7). |
| `POST /api/wake-words/preview` | **Admin** · `{phrase}` | Proxy → `POST /v1/admin/wake/preview` (§2.7): the phrase as typed, saved or not. |
| `GET /api/wake-words/preview/{job}/{name}/audio` | **Device read** | One preview clip (`preview_N.wav`), from the core's preview folder; `404` once a newer preview replaced it. |
| `DELETE /api/wake-words/{id}` | — | Delete the wake word (+ artifacts: its model, its recorded clips, and, through `POST /v1/admin/wake/forget`, its training files in the trainer's cache volume). `204`, also when the core can't be reached (the worker's sweep removes those files after its next start). |

### 3.12a Command recordings (opt-in per room)

Rooms an admin opts in keep each wake-word or follow-up command that reached
the router — the capture as a 16 kHz mono WAV plus a JSON sidecar — for 14
days, to tune when Domovoi stops listening (early-endpointing design,
2026-09-28). Off for every room by default; the opt-in is a row in
`command_capture_rooms` (V016). What is and is never kept, where, and for how
long: SECURITY_PRIVACY.md §"Command recordings for tuning".

Every route is the **security tier**: reads take `require_admin_security_read`
and writes `require_admin_security`, both Bearer-only (the
dashboard cookie alone is `403` on the reads too), and both answer **501
before first-run setup**. The household
token — in the header or as `?device_token=` — is `401` here, although it
reads every other kind of household speech. The dashboard plays audio by
fetching it with the admin's credentials, never through a URL token.

| Method & path | Request | Purpose |
|---|---|---|
| `GET /api/captures` | `?room_id=` (optional) | `{rooms: [{room_id, enabled, enabled_at, count, bytes}], captures: [sidecar + bytes], count, bytes, cap_bytes, retention_days, labels, problem}`, newest first. `rooms` lists every opted-in room and any room that still has recordings. A sidecar is `{version, id, room_id, captured_at, trigger, duration_ms, sample_rate, end_reason, capture: {frames, voiced_frames, trailing_silent_frames, silence_limit_frames} \| null, listen: {silence_timeout, …}, transcript, matched_handler, matched_path, interrupted, timings, label, labeled_at}` — no person, session or embedding. `problem` is why nothing can be recorded (an unsafe `COMMAND_CAPTURES_DIR`), else null. Recordings past the retention are left out. |
| `GET /api/captures/clips/{room_id}/{capture_id}/audio` | — | The WAV, `Cache-Control: no-store`. `404` for an id that is not a capture id, a recording of another room, or one past the retention. |
| `PATCH /api/captures/clips/{room_id}/{capture_id}` | `{label: "cut_off" \| "fine" \| "waited_too_long" \| null}` | Record whether the capture ended at the right moment ("cut off too early" / "fine" / "waited too long"); null clears it. Returns the updated sidecar. `422` any other label, `404` unknown recording. |
| `DELETE /api/captures/clips/{room_id}/{capture_id}` | — | Delete one recording (audio and sidecar). `204`; `404` unknown. |
| `PUT /api/captures/rooms/{room_id}` | — | Opt the room in. Idempotent (keeps the first `enabled_at`). `404` a room that has neither connected nor been adopted; `409` when `COMMAND_CAPTURES_DIR` sits in or around a directory something serves; `503` before V016 is applied. Returns `{room_id, enabled: true, enabled_at, deleted: 0}`. |
| `DELETE /api/captures/rooms/{room_id}` | — | Opt the room out **and delete every recording it kept**, in the same request (row first, files second). Returns `{room_id, enabled: false, enabled_at: null, deleted}`. |

Retiring a room (`DELETE /api/satellites/{room_id}`, and the core route
behind it) also opts it out and deletes its recordings.

### 3.13 Files (multi-library browser)

**Device tier** (`X-Device-Token` or an admin Bearer; the byte serves also
take the dashboard cookie and a `?device_token=` query, because an `<img
src>` can't set a header) with three exceptions that take **admin
(mutation)**:

- `POST /delete` — the one verb that destroys something;
- `GET /download` when the path is a **directory** — the server builds the
  zip in memory and hands back a whole tree in one request;
- any write whose target library is a **removable drive** — writing onto a
  stick somebody plugged into the server is a different risk from saving
  into the household's own libraries.

`core:documents` (§3.14) is **not** one of them: saving into the Documents
library through `/api/files` is device tier, exactly as it is on
`/api/documents`.

Everything else — browsing, downloading a file, uploading, moving,
importing — belongs to the household: a paired phone shouldn't need the
admin password to drop a file into the music folder. The pre-setup grace is
kept throughout.

The device model the room queue uses (§3.6) still rides on top: every write
names the calling `device_id` (**required** — a blocklist anyone evades by
omitting the field is no blocklist), and an admin can take file writes away
from a named device with the **device blocks** below. What the token
changed is what that id means: only a caller already holding the household
credential reaches the block check, so an unpaired device can't write
whatever it calls itself. Within the household the id stays self-asserted,
so the block is household policy rather than a security boundary — same as
the queue's. Reads are never blocked; `browse` reports `writable` /
`blocked_reason` for the calling device so a client can disable its own
controls and say why.

This is the generic surface behind the **Files** tab: one router browses/
downloads/uploads/deletes/imports across every root the dashboard exposes —
the core media dirs (`core:music` / `core:audiobooks` / `core:podcasts` /
`core:documents` / `core:pictures` / `core:videos`, from `MUSIC_DIR`,
`AUDIOBOOKS_DIR`, `PODCASTS_DIR`, `DOCUMENTS_DIR`, `PICTURES_DIR` and
`VIDEOS_DIR`), enabled-plugin `[[media_libraries]]` roots, and present
removable drives. It
is **additive** and does not touch `/api/documents/*` (§3.14), which the
Files page still calls for the Documents library's in-place editing.

The client only ever sends a `library_id` + a **relative** `path`; the absolute
`root_path` of each library is resolved and validated server-side and never
serialized. Containment rejects `..`, drive-absolute (`C:/…`), UNC (`//host/…`)
and symlink escapes; secret-shaped names under `~/.domovoi` are filtered from
every listing/serve/copy. Whatever sits inside `~/.domovoi` (bar its media
subdirectories) or inside `COMMAND_CAPTURES_DIR` (§3.12a) is refused by
location as well: `404` for a typed path, and left out of a listing, a
directory zip and an import copy, even from a library rooted above it.

| Method & path | Request | Purpose |
|---|---|---|
| `GET /api/files/libraries` | — | 1.6.0: `can_send_to_friend` (whether ⋮ "Send to a friend" shows for this phone or browser). The library registry: `{ "libraries": [ … ], "document_exts": [ … ] }`, ordered core, plugin, removable. Each record carries `id, label, kind (core\|plugin\|removable), icon, kind_icon, owner, editable, importable, doc_editing, reindex_kind, present, view` — `root_path` is stripped. `view` is `documents` for `core:documents`, `other` for `core:other` and `null` for every other library; `document_exts` is the extensions the Documents view holds (see "Documents and Other" below). |
| `GET /api/files/browse` | `?library_id=&path=&device_id=&q=&kind=&sort=&limit=&cursor=&refresh=` | One directory level (each `.zip` entry carries `locked`: true when a part has a password, null when that can't be read cheaply; 1.6.0), folders first under every `sort` (`name` default · `newest` · `oldest` · `largest`), paged (§1.7). `q` is a case-insensitive substring of the name and `kind` keeps one entry kind (`folder` = folders only), both over the whole folder. Returns `{ library_id, path, editable, importable, doc_editing, breadcrumb:[…], entries:[…], writable, blocked_reason, total, folder_total, limit, has_more, next_cursor }` (`total` counts the matches, `folder_total` the folder; no paging params → every entry, as before); the listing is cached between pages and re-read when the folder changes (§1.7); each entry is `{ name, rel, is_dir, size, mtime, kind (folder\|audio\|doc-office\|doc-text\|image\|pdf\|other), locked_by }` (`locked_by` non-null only for `core:documents`). `device_id` is optional and only affects `writable` / `blocked_reason` — `editable` is the library's property, `writable` is the calling device's. `400` traversal · `404` missing dir / unknown library · `410` ejected removable. |
| `GET /api/files/download` | `?library_id=&path=`, or `?download_token=` alone | Serve a file as an attachment (audio via Range/`206`) or a directory as a zip streamed as it is built (`{name}.zip`, 5000-member cap, no `Content-Length`). A directory is the **device tier** like a file (it was admin tier until 1.4.1). With `download_token` (from `/download-ticket`) the token is the only credential and names the file; it works once, within 60 s (`401` after). `404` missing · `413` cap · `400` traversal. |
| `POST /api/files/download-ticket` | JSON `{library_id, path}` · `X-Requested-With` | `200 {url, expires_in}`: a one-use link to `GET /download` for that one path, good for 60 s, so the browser downloads it natively (the dashboard's Download button). Same tier and the same checks as the download; refusals come back here, not on the link. Tickets live in the web process's memory only. |
| `POST /api/files/upload` | multipart: `library_id`, `path`, `device_id`, `files[]`, optional `create_dir` · `X-Requested-With` | Upload into the browsed directory. `200 {saved, skipped, reindex_triggered, created_dir}`. With `create_dir=true` the destination `path` is made first — exactly ONE new level under a folder that exists (`404` when its parent doesn't); the new name is refused (`400`) when it holds a separator, is `.` / `..`, has a control character, a leading/trailing space, a trailing dot, any of `< > : " \| ? *`, is a Windows device name (`CON`, `NUL`, `COM1`, `LPT9`, … with any extension) or a secret-shaped name; it is containment-checked like any destination (a link may point inside the library, never out). A folder already there is fine (`created_dir: false`); one made for an upload that saved nothing is removed again. Same tier as the upload. How the app adds a per-chapter folder to `core:audiobooks` as one book: the folder and its files, then the usual reindex. `401` no device token, or a **removable** target without an admin session (Documents is device tier like any other core library) · `403` non-editable, device blocked, **or the preflight-forcing header missing** · `404` bad dest · `400` none saved · `422` no `device_id`. Each name is sanitized to a bare basename, deduped, and re-containment-checked before write. |
| `POST /api/files/upload-stream` | query: `library_id`, `rel_path`, `device_id`, optional `path` (the folder on screen), `on_conflict` (`keep_both` default · `replace` · `skip`), `reindex` (default `true`) · body: the file's raw bytes · `X-Requested-With` | One file of a folder upload (the dashboard's Upload → Folder… and a dropped folder). `rel_path` is the file's place inside what was picked (`Book Title/Disc 1/01.mp3`); every segment is refused (`400`) when it is empty, `.`/`..`, holds a backslash or a control character, starts or ends with a space or ends with a dot, is over 255 bytes, is a Windows device name, is secret-shaped, or (on a Windows server only) holds `< > : " \| ? *`; an absolute or drive path is refused; at most 32 levels. Missing folders are made inside the target one level at a time, each re-checked inside the library (a link may point inside, never out; a file where a folder should go is `409`). The body streams to a hidden part-file beside its destination and is renamed into place when complete, so memory stays flat whatever the size and a cancelled upload leaves nothing. `200 {saved, skipped, replaced, bytes, reindex_triggered}` (`saved` is the library-relative path, `""` when skipped). `413` over 8 GiB for one file · `401`/`403`/`404` as `/upload`. |
| `POST /api/files/upload-check` | JSON `{library_id, path, rel_paths[≤5000], device_id}` | Before a batch: `200 {existing: [rel], refused: {rel: why}}` — which paths are already there (so the page asks once: keep both, replace, skip) and which the server would refuse. Writes nothing; same gates as the upload. |
| `POST /api/files/upload-done` | JSON `{library_id, device_id}` | The end of a batch sent with `reindex=false`: the listing is re-read everywhere and an indexed library (Music, Audiobooks) reindexes once. `200 {reindex_triggered, reindex_kind}`; same gates as the upload. |
| `POST /api/files/delete` | **Admin (mutation)** · `{ library_id, paths:[…], recursive:false }` | Delete files; folders need `recursive:true` (bounded, symlink-confined). Refuses to delete a library root. `200 {deleted, failed, reindex_triggered}`. `401` no admin session · `403` non-editable. For `core:documents`, releases any editor lock on a deleted path. |
| `POST /api/files/move` | `{ source_library_id, paths:[…], target_library_id, target_path, device_id }` | Move files/folders into another folder — the drag-and-drop verb. Within one library or between two, as long as **both are editable** (a move deletes from the source, so a read-only root can only ever be a destination; removables stay copy-only via `/import`). Per-path outcome: `200 {moved, skipped, failed, reindex_triggered}` — `skipped` holds harmless no-ops (dropped into the folder it was already in) so they don't read as errors. Refuses a library root, a folder into itself or a descendant, a name that already exists at the destination (never overwrites), and secret-shaped names. `403` either side read-only **or device blocked** · `404` missing target dir · `422` no `device_id`. Reindexes **both** sides when either is an indexed library. |
| `POST /api/files/import` | `{ source_library_id, source_path, target_library_id, target_path, device_id }` | Copy a file/dir from a **removable** source into an **importable** library (server-side, member+byte capped). `200 {copied, skipped, reindex_triggered}`. `403` device blocked · `409` source not removable / target not importable · `410` ejected source · `404` missing · `422` no `device_id`. |
| `POST /api/files/compress` | `{library_id, paths:[…] (one folder's), name?, password?, device_id}` · `X-Requested-With` | 1.6.0: files and folders into a new .zip beside them (`name`, default the one item's name or `Archive.zip`, `.zip` added; never over an existing file: `(1)`…). With `password`: WinZip AES-256 (AE-2), which Windows, macOS and 7-Zip open (`domovoi/zip_aes.py`); never logged or stored. Folders walk as a folder download does (no links, no secret-shaped or private paths); at most 5,000 files and 20 GB, and that much plus 512 MB free. `200 {saved, files, bytes, locked, reindex_triggered}`. The Files write rules as upload: `403` device blocked or read-only, `401` a removable drive without the admin, `400` paths from two folders or a bad name, `404` a missing or secret-shaped path, `413` too many/too big, `507` not enough space. |
| `GET /api/files/archive-info` | `?library_id=&path=` (a .zip) · **Device read** | `{files, bytes, locked, problem}`: what Extract would do; `problem` is the sentence it would refuse with (SafeZip). `locked`: a password, so its contents can't be checked until unpacked. |
| `POST /api/files/extract` | `{library_id, path, password?, device_id}` · `X-Requested-With` | 1.6.0: a .zip into a new folder beside it (its one top folder, or one named after the zip; never over an existing one). Through SafeZip (`domovoi/doc_extract/safe.py`, `EXTRACT_LIMITS`): at most 5,000 parts and 20 GB, no part inflating 1,000 times past 1 MB, each read through a bounded stream; a name that climbs out (`..`, absolute, a drive letter) refuses the whole zip (`422`); links, devices, secret-shaped and unstorable names are left out and listed. Needs the unpacked size plus 512 MB free (`507`). Unpacked into a hidden folder first and moved into place only when every part checked out: a refusal leaves nothing. ZipCrypto and WinZip AES (AE-1/AE-2) with `password`: `409 {detail: {code: "password_needed" \| "wrong_password", message}}`. `200 {saved, files, bytes, skipped, reindex_triggered}`. Write rules as compress. |
| `POST /api/files/make-own-copy` | `{library_id, path, to_path?, to_library_id?, device_id}` · `X-Requested-With` | 1.6.0 (the Files write rules here, then the core's `POST /v1/admin/friend-houses/files/make-own-copy`, device tier, which decides who is asking and copies): "Make my own copy" of a file received from a friend house: a copy in `to_path` (default the same library's root; the page sends the file's own folder) with no received mark, so it can be sent and the house reads it like its own; the original keeps its mark. A linked person only (`403` for a shared screen or an unlinked browser), the Files write rules for the target, `409` on a file that is already the house's own. `200 {library_id, path, name}`. |
| `GET /api/files/device-blocks` | **Admin (read)** | Every files block: `[{id, device_id, device_name, note, created_at}]`. |
| `POST /api/files/device-blocks` | **Admin (mutation)** · `{device_id?, device_name?, note?}` | Block a device from uploading, moving or importing anywhere (it can still browse and download) — every door into a library: `/api/files`, the `/api/documents` saves and `POST /api/music/library/upload`. Matches id **or** name, like the queue blocks. Needs at least one of id/name (`400` otherwise); `409` when that device is already blocked. |
| `DELETE /api/files/device-blocks/{id}` | **Admin (mutation)** | Unblock. `204`; `404` unknown id. |

**Documents and Other.** `core:documents` and `core:other`
are two views of ONE folder (`DOCUMENTS_DIR`), split by type
(`web/backend/api/doc_types.py`): Documents lists document types (text and
markdown, `.html`/`.htm` formatted documents, Word/ODT/RTF, spreadsheets,
drawings, PDF); Other lists every other file; folders are listed by both.
Other is listed right after the last core library whenever Documents is
there; it has no folder or setting of its own, and it carries Documents'
`editable`/`importable` flags and write policy (device block,
admin-write list, secret-name and containment filters) because it IS that
library server-side. `doc_editing` is `false` and `reindex_kind` `null`
for Other; `/api/images/*`, `/api/videos/*` and printing do not resolve it
(`404`, and `409` "Files in Other can only be downloaded." for a print).
A new FILE written through a view must fit it: `/upload` skips the rest with
the reason (`415` with the reasons when nothing else was saved),
`/upload-stream` and a single-file `/import` answer `415`, `/upload-check`
lists them under `refused`, and `/move` fails them per path. The reasons:
"Documents shows documents, spreadsheets and PDFs. Upload this in Other;
it's the same shared folder." (pictures, audio and video name Pictures,
Music and Videos), and in Other "This is a document. Upload it in
Documents." A folder moves or imports into either view; its files then
show in theirs. `/download`, `/delete` and folder zips act on the folder as
it is, whichever view names it.

After a successful write to an indexed library (`reindex_kind == "music"`) the
web process proxies the core `POST /v1/admin/library/reindex` with the caller's
credentials forwarded; `audiobooks` runs the in-process indexer; `podcasts` /
`documents` / removable are no-ops.

### 3.13b Phone backup (1.6.0)

`web/backend/api/phone_backup.py`, V101, V109, V116. A paired phone copies the
folders it chose to the house, **one way only**: phone → house. **Videos
land in the Videos library, everything else (photos and any other file) in
Pictures**, both under `Phone backups/<person>/<phone>/<folder>/<path on
the phone>`. A file is a video when the media catalogue would call it one:
its extension is in `domovoi/media_understanding/catalog.py`
`VIDEO_EXTENSIONS` (`.mp4 .m4v .mov .mkv .webm .avi .mpg .mpeg .3gp .wmv
.ts .mts .m2ts`, any case). The household sees them in Files (Pictures ›
Phone backups, Videos › Phone backups); photos appear in Photos and videos
on the Videos page, each once. Deleting on the phone never deletes on the
house, with one exception: the phone's own **edit** of a photo, which a
new edit replaces and Revert removes (below, "Edits"). The limit, the
reserve and dedupe work across both folders.

**Who may call.** Every phone route needs all of:

* the household token (`X-Device-Token`) — the device tier **without** the
  pre-setup grace (`501` before an admin password exists); `401` without it
  (a guest);
* the phone's own device key in the `X-Domovoi-Device-Key` **header** (the
  key `POST /api/devices/register` minted). Refusals, each `{"detail",
  "code"}` with `detail` written to be shown as is:

  | Status | `code` | When |
  |---|---|---|
  | 403 | `not_paired` | no key, or a key the house doesn't know |
  | 403 | `phones_only` | only the browser's key cookie (the dashboard can't back up) |
  | 403 | `shared_screen` | the device is marked a shared screen |
  | 409 | `no_owner` | the phone doesn't belong to a person yet ("This phone belongs to") |
  | 403 | `away` | the request came over the away path (Tor); "Phone backup works only at home. It starts again when this phone is back on your home Wi-Fi." |
  | 429 | `slow_down` | more than 240 requests a minute from one phone (`Retry-After`) |
  | 503 | `no_pictures_folder` | the house has no Pictures folder |

* `X-Requested-With` on every write (as on every app call).

The person is the phone's owner at the time of the request; a phone claimed
by someone else later backs up into that person's place.

**Sizes and times.** Sizes are bytes. `mtime_ms` is the file's modification
time on the phone in milliseconds since 1970 (optional); the house sets the
stored file's time to it. `sha256` is the file's SHA-256, 64 lowercase hex
characters. `path` is the file's place inside its folder, `/`-separated
(`2024/IMG_0001.HEIC`): at most 1024 characters and 24 levels; every
segment must pass the Files upload rules (no `.`/`..`, no `\`, no control
characters, no leading/trailing space or trailing dot, at most 255 bytes,
no Windows device names such as `con`, no secret-shaped names such as
`.ssh` or `.env`, and on a Windows house none of `< > : " | ? *`). A path
that breaks a rule is `refused` with the reason, never renamed.

**`GET /api/phone-backup/status`** — what the backup screen shows before it
starts:

```json
{
  "allowed": true,
  "person": {"id": 3, "name": "Sam"},
  "device_name": "Pixel 8",
  "house_path": "Pictures › Phone backups › Sam › Pixel 8",
  "videos_house_path": "Videos › Phone backups › Sam › Pixel 8",
  "limit_bytes": 53687091200, "limit_set_by": "default",
  "used_bytes": 1234, "left_bytes": 53687089966,
  "limit_reached": false, "limit_message": null,
  "house_disk": {"total_bytes": 0, "free_bytes": 0, "reserve_bytes": 0, "available_bytes": 0},
  "videos_disk": {"total_bytes": 0, "free_bytes": 0, "reserve_bytes": 0, "available_bytes": 0},
  "last_backup_at": "2026-12-02T20:15:00+00:00",
  "folders": [{"id": 7, "key": "camera", "label": "Camera",
               "house_path": "Pictures › Phone backups › Sam › Pixel 8 › Camera",
               "videos_house_path": "Videos › Phone backups › Sam › Pixel 8 › Camera",
               "files": 812, "bytes": 2900000000, "last_backup_at": "…"}],
  "rules": {"chunk_max_bytes": 16777216, "max_file_bytes": 21474836480,
            "max_check_files": 500, "max_folders": 50, "max_open_uploads": 4}
}
```

`house_disk.available_bytes` is what the house can still take (free space
minus the reserve it always keeps: 5 GB, or 5% of the disk if more). Show
it beside the phone's own free space. `limit_message` is set once
`used_bytes >= limit_bytes`. `house_disk` is the Pictures folder's disk,
`videos_disk` the Videos folder's (often the same disk). `videos_house_path`
and `videos_disk` are null when the house has no Videos folder now: videos
are then refused with `no_videos_folder` (never put in Pictures instead).
`POST /folders` answers `videos_house_path` too.

**`POST /api/phone-backup/folders`** `{"key", "label"}` — add a folder (the
same `key` again answers the same folder). `key` (1-200 characters) is the
phone's own stable id for the folder: on Android the folder pick's id, on
the iPhone `ios-photos` for the Photos library; it is never a path on the
house. `label` (1-120) names the folder on the house; the house makes it a
safe folder name (unsafe characters become spaces, at most 60 characters,
`Camera (2)` when the phone already has a `Camera`). Answers `{"id", "key",
"label", "house_path", "created"}`. At most 50 folders a phone (`409
too_many_folders`). There is no route to remove a folder: a phone that
stops backing a folder up just stops sending it; what was backed up stays.

**`POST /api/phone-backup/check`** `{"folder_id", "files": [{"path",
"size", "mtime_ms", "sha256", "replaces_sha256"?}]}` (1-500 files) — what
the house still needs (`replaces_sha256`: an edit only, see "Edits").
Answers `{"files": [{"path", "status", "replaces"?, "code"?, "detail"?}],
"used_bytes", "limit_bytes", "house_disk"}`, one entry per file in order,
`status` one of:

* `have` — this exact file (same path, same sha256) is on the house,
  unchanged;
* `linked` — the person already backed up the same bytes somewhere else
  (another folder, another phone, an old name): the house put a copy at
  this path itself (a hard link, no extra space). Nothing to upload;
* `upload` — upload it (below); with `"replaces": true` when the file
  came with `replaces_sha256` and may take the place of the edit there;
* `refused` with `code` `bad_name` (the path breaks a rule; `detail` says
  which), `bad_hash`, `too_big` (over 20 GB), `not_replaceable` (an edit
  that may not replace what is there: "Edits") or `no_videos_folder` (a video,
  and the house has no Videos folder now: "The house has no Videos folder
  right now, so it can't take backups of videos. An admin can set one in
  Settings → Household → Media folders."). Skip it and show `detail`.

A folder id that isn't this phone's (for this person) is `404 no_folder`.
Only the person's own backups are looked at for `linked`; whether anyone
else in the house has the same file is never said.

**`POST /api/phone-backup/uploads`** `{"folder_id", "path", "size",
"mtime_ms", "sha256", "replaces_sha256"?}` — start one file, or resume it:
the same folder, path and sha256 again answers the same upload (with
`replaces_sha256` as sent this time). Answers `{"upload_id", "received",
"size", "chunk_max_bytes", "resumed"}`; send from `received`. Refusals:

| Status | `code` | When |
|---|---|---|
| 400 | `bad_name` / `bad_hash` | as in `/check` |
| 413 | `too_big` | over 20 GB (`max_file_bytes`) |
| 403 | `limit_reached` | the person's backups plus their open uploads plus this file would pass the limit. `detail`: "You've reached your 50 GB phone backup limit. An admin can change it in Settings → Household → People." Also `limit_bytes`, `used_bytes`, `changed_by: "admin"`. Bytes the person already backed up don't count again. An edit with `replaces_sha256` counts as its size less the edit it replaces (unless the person has those old bytes backed up elsewhere too). |
| 409 | `not_replaceable` | `replaces_sha256` was sent and a condition in "Edits" fails |
| 507 | `house_full` | the file would eat into the house's reserve; `available_bytes` |
| 429 | `too_many_uploads` | the phone already has 4 unfinished uploads (finish or cancel one) |
| 503 | `no_videos_folder` / `no_pictures_folder` | the folder this file goes to isn't there now (as in `/check`) |

An upload nobody touched for 7 days is dropped with its bytes.

**`PUT /api/phone-backup/uploads/{upload_id}?offset=N`** — one chunk; the
body is the raw bytes (`Content-Type: application/octet-stream`), at most
`chunk_max_bytes` (16 MiB) and never past `size`. `offset` must equal what
the house has: otherwise `409 wrong_offset` with `received` (go on from
there). Answers `{"received", "size"}`. `413 chunk_too_big` (a body over 16
MiB is refused before it is read), `507 house_full`, `404 no_upload` (it was
cancelled or dropped: start the file again).

**`GET /api/phone-backup/uploads/{upload_id}`** — `{"upload_id", "received",
"size", "chunk_max_bytes"}`: where to resume after the app was stopped.

**`POST /api/phone-backup/uploads/{upload_id}/finish`** — once `received ==
size`: the house checks the whole file's SHA-256 and puts it in place.
Answers `{"status": "saved", "stored", "library", "house_path",
"kept_earlier", "replaced", "used_bytes", "limit_bytes"}` (`stored` is the
path inside `library`'s folder: `pictures` or `videos`; `house_path` starts
with "Pictures" or "Videos"; `replaced`: an edit took the place of the
earlier one). `409 not_complete` with `received`; `422 hash_mismatch` (the
bytes don't match: the upload is deleted, start the file again); `409
not_replaceable` (an edit's conditions checked again and failing now: the
upload stays, whole; start it again with `POST /uploads` **without**
`replaces_sha256`, which answers the same upload with everything received,
and finish it: it is then kept as a plain upload, the file there kept as
`(earlier)`). Finishing twice is harmless.

**`DELETE /api/phone-backup/uploads/{upload_id}`** — give up on one; its
bytes are deleted.

**Edits** (V116; design note 1.6.0/HEIC-ON-PHONE.md §2b, §6). The house
keeps the original as shot, its JPEG copy and **the latest edit** of a
photo, as `<stem>-edited.jpg` beside them (`IMG_0001.HEIC`,
`IMG_0001.jpg`, `IMG_0001-edited.jpg`; with the collision fallback
`IMG_0001.HEIC.jpg`, the edit is `IMG_0001.HEIC-edited.jpg`). The first
edit is a plain upload. A later one is sent to the same path with
`replaces_sha256`, the sha256 of the edit the phone backed up there (64
lowercase hex), and takes its place with no `(earlier)` file. Revert
removes it. Both are allowed only when **all** of these hold:

1. the path's last segment's stem ends in `-edited` (any case);
2. this phone's backup wrote the file at that path, for this person, in
   this folder, with exactly the bytes named (`replaces_sha256`, or
   `sha256` for `/remove`);
3. nobody changed it on the house since (the house compares the file with
   what it wrote).

Otherwise `not_replaceable` (`/check`: `refused`; `/uploads`, `/finish`,
`/remove`: `409`), with a `detail` to show. The house never replaces or
removes an original, a JPEG copy, another phone's or person's file, or a
file someone changed in Files. When a replace is refused, send the edit
again without `replaces_sha256`: it lands as usual (the file there kept as
`(earlier)`). Only the path changes: if dedupe had hard-linked the old
bytes elsewhere, that other file stays. From then on only the new edit
counts toward the limit (use counts each distinct content once).

**`POST /api/phone-backup/remove`** `{"folder_id", "path", "sha256"}` —
Revert: remove this phone's own edit at `path`, under the three conditions.
Answers `{"status": "removed", "used_bytes", "limit_bytes"}`. `404 no_file`
when nothing is on disk there (a repeat call too, or a file already deleted
in Files); `409 not_replaceable` when a condition fails, including a file
that is there but this phone's backup didn't write ("That file wasn't put
there by this phone's backup, so the house keeps it as it is."); `404
no_folder` for a folder that isn't this phone's. The same tier and rate limit as the other
writes; home network only.

**What the house does with files.**

* Never overwrites (but for the phone's own edit, above). A file whose
  bytes changed on the phone (same path, new sha256) takes the name, and the earlier version stays beside it as
  `<name> (earlier).<ext>` (`kept_earlier: true`); both count toward the
  limit. A folder or link where a file should go makes the file land as
  `<name> (1).<ext>`.
* A renamed or moved file on the phone is a new path with known bytes:
  `/check` answers `linked`, and the house shows it under both names
  without using more space.
* The same bytes from two people are stored once on disk (a hard link
  made after the upload is checked; each person's use still counts them).
* A backed-up file that was deleted, moved or changed on the house (in
  Files) stops counting toward the limit and is backed up again at the
  next `/check` (the house compares each file with what it wrote).
* Files are stored exactly as sent: nothing is stripped, converted, opened
  or run. Photos makes thumbnails as it does for any picture.

**Phone behaviour the house expects** (so both apps match): back up only on
the home network (the house refuses the away path anyway), hash each file
before `/check`, batch `/check` in at most 500 files, keep at most 4 uploads
open, resume from `received` after any failure, stop on `limit_reached` and
`house_full` and show `detail`, and retry `slow_down` / `too_many_uploads`
after `Retry-After`. Send `replaces_sha256` only for an edit the phone's
ledger says it backed up, and fall back to a plain upload on
`not_replaceable`. On the iPhone, say plainly: "Backed up when the phone
lets the app run."

**The household view and limits.**

* `GET /api/phone-backup/people` (device-tier read: any paired phone or
  browser, or an admin) — every person: `{"person_id", "name",
  "used_bytes", "limit_bytes", "limit_set_by", "limit_stored", "phones":
  [{"name", "last_backup_at", "house_path", "videos_house_path",
  "files_path", "folders": [{"label", "files", "bytes", "house_path"}]}]}`,
  plus `can_change_limits` (the caller is an admin), `house_disk`,
  `files_library` (`core:pictures`), `videos_files_library` (`core:videos`)
  and `files_path` (`Phone backups`, the same in both). The dashboard draws
  it on each person's Profile tab (Settings → Household → People);
  `#files/phone-backups` opens Pictures › Phone backups in Files and
  `#files/phone-backups/videos` opens Videos › Phone backups.
* `PUT /api/phone-backup/people/{person_id}/limit` `{"limit_bytes": n |
  null}` — admin only. `null` puts the default back, computed now. Lowering
  a limit below what is used deletes nothing; new files wait.

The default limit is the smaller of 50 GB and a tenth of the house's free
space, computed the first time the person's limit is needed (the phone's
first `/status`) and **stored**, so it never changes by itself as the disk
fills.

### 3.13c Kids' room listen-in (1.6.0)

`domovoi/kids_room.py` (the rules), `domovoi/kids_listen.py` (the session),
`web/backend/api/kids_rooms.py` (settings and log), V102. An admin marks a
room as a kids' room and picks its parents; a parent, or any admin, listens
in **from the phone app**: the room's sound to the phone, and the phone's
microphone to the room (talk-back). It rides the drop-in bridge
(`/v1/dropin`'s audio format) on its own socket with its own rules. Plain
words: [SECURITY_PRIVACY.md, "Kids' room listen-in"](SECURITY_PRIVACY.md#kids-room-listen-in).

**Who is the caller.** Every route below and the socket read the caller
from the request alone:

* the **device**: the device key in the `X-Domovoi-Device-Key` header (the
  key `POST /api/devices/register` minted). `phone_id`, `X-Device-Id` and
  every other self-asserted id are ignored;
* the **person**: that device's claim ("This phone belongs to");
* an **admin**: a live admin `Authorization: Bearer` (the phone's day grant
  counts). An admin must also present a device key.

A parent's phone counts when its claim was set by an admin, approved
through a claim request, or made at or before the moment an admin picked
that parent or pressed "Allow <name>'s devices". A phone that claimed the
parent later, without an approval, is refused with
`parent_device_unconfirmed` until an admin allows it.

#### The socket: `WS /v1/kids-listen/{room_id}` (core :6370)

Query: `phone_id` (the same device-id shape `/v1/dropin` takes; the leg is
named after the device the key proves, `phone-<device id>`, not the query). Headers: the household token (`X-Device-Token`) or an admin
Bearer, AND `X-Domovoi-Device-Key`; an admin adds its Bearer. Nothing before
first-run setup. Refusals are one `{"type":"error","code":…}` frame and a
`1008` close, before anything opens in the room:

| `code` | When | What the app says |
|---|---|---|
| `unauthorized` / `setup_required` | no household credential / before setup | as for `/v1/dropin` |
| `not_home_network` | the caller's address is on the public internet | "Listening in works only on your home Wi-Fi." |
| `not_kids_room` | the room isn't a kids' room | hide the room |
| `device_key_missing` | no device key, or one the house doesn't know | "Register this phone with the house again." |
| `shared_screen` | the device is a shared screen | "A shared screen can't listen in." |
| `not_allowed` | not a parent of this room and not an admin (a child, another adult, an unclaimed phone) | "Only this room's parents and admins can listen in." |
| `parent_device_unconfirmed` | a parent's phone linked after the admin picked them, not approved | "Ask an admin to allow this phone (Settings › Household › Rooms › the room › Settings › Kids' room)." |
| `target_offline`, `target_no_aec`, `target_busy`, `initiator_busy`, `disabled` | as for `/v1/dropin` | as for drop-in |
| `log_unavailable`, `unavailable` | the house couldn't write the log or run the check | "Try again in a moment." |

A refusal from a phone with a valid device key is written to the listen log
(at most once a minute per phone and room).

**Frames, server → phone** (text, JSON):

| Frame | Meaning |
|---|---|
| `{"type":"dropin_start","peer_room":…,"audio_sample_rate":16000,"full_duplex":true}` | the call is open (as `/v1/dropin`) |
| `{"type":"listen_start","room_id":…,"room_name":…,"chime":true,"expires_at":"<ISO 8601 UTC>","limit_sec":1800}` | the listen-in started: show **Listening to <room_name>** with the time left until `expires_at`, an **End** button and a **Renew** button |
| `{"type":"listen_expiring","expires_at":…,"seconds_left":60}` | one minute left: offer **Renew** prominently |
| `{"type":"listen_renewed","expires_at":…,"limit_sec":1800}` | renewed: 30 minutes from now (never added on top) |
| `{"type":"listen_renew_refused","code":…}` | not renewed; with `not_allowed` / `parent_device_unconfirmed` the session ends next |
| `{"type":"listen_time_up"}` | 30 minutes passed without a renew; `dropin_end` follows |
| `{"type":"listen_stopped","code":…,"detail":…}` | the 30-second recheck found the listener may no longer listen here; the socket closes next with code `1008` and the reason `code`. `code` is a refusal code from the table above: `not_allowed` (taken off the room's parents, or marked a child: "You're no longer a parent for the Nursery, so listening stopped."), `not_kids_room` (the room was unmarked), `parent_device_unconfirmed`, `shared_screen`, `device_key_missing`. Show `detail` as written |
| `{"type":"dropin_end","reason":…}` | over (either side, the time limit, or the listener lost the right to listen) |

Binary frames both ways: 16 kHz mono int16 PCM, as `/v1/dropin` (the
phone hears the connected/disconnected chimes and the room; the room hears
the phone's talk-back).

**Frames, phone → server**: binary talk-back audio; `{"type":"listen_renew"}`
(an explicit renew, checked like a start: never send it on a timer);
`{"type":"listen_end"}` or `{"type":"dropin_end"}` to hang up.

Every 30 s while it runs, the household credential (or admin session) and
the listener's right to this room are read again; either failing ends it.
A lost right sends `listen_stopped` and closes `1008` with its code as the
reason; a lost credential (a rotated household token, an admin signed
out) closes `1008` with "household device token or admin session
required", as every live-microphone socket does.
It never rings, whatever `DROPIN_ACCEPT_MODE` says. A room whose device
has no light is NOT refused (since 2026-12-07; a pre-release core sent
`target_no_light`, which no core sends now): the room shows the listen-in
with whatever it has, and the room hears the connected and disconnected
chimes unless an admin turned the chime off for that room. The room's
device gets

```json
{"type":"dropin_start","peer_room":"phone-…","peer_label":"Sam","audio_sample_rate":16000,
 "full_duplex":true,"listen_in":true,"listener":"Sam"}
```

`listener` is the listener's person name (at most 80 characters), or null
for an admin with no person; `peer_label` is the same name, or `"a phone"`,
so an app that doesn't know `listen_in` still shows "Drop-in with Sam".
What each device does with it:

| Device (`listen_sign`) | What the room sees |
|---|---|
| `light`: a satellite that declared `listen_light` (its LEDs run) | the solid red call light, held for the whole session |
| `screen`: a phone or tablet in room mode (`room_display`) | the app draws **Sam is listening** (or **Someone is listening** when `listener` is null) over everything else on the room screen, from `dropin_start` with `listen_in: true` until `dropin_end` or the socket drops; it is not dismissable and no reply, media or display frame hides it |
| `tray`: a `linux_pc` / `windows_pc` satellite | its tray icon's red microphone (the microphone is live), while the tray app runs |
| `none`: anything else (a Pi with its LEDs off or no LED driver) | only the chime, when it is on |

`/v1/dropin/{room_id}` to a kids' room is refused with `kids_room`, as are
the voice "drop in on the …" (spoken with the room's name from Settings:
"The Nursery is a kids' room. Only its parents or an admin can listen in,
from the phone app.") and `POST /v1/admin/dropin/start` with a kids' room
on either side (`409 kids_room`). The dashboard's drop-in picker leaves
kids' rooms out, a kids' room's own drawer says drop-in can't start there,
and a `kids_room` refusal is shown in those words. Phone apps should do the
same for `kids_room` (Android and iPhone show the raw code today).

#### Routes (web :6369)

| Method + path | Who | What |
|---|---|---|
| `GET /api/kids-rooms/mine` | household device (`X-Device-Token`) + `X-Domovoi-Device-Key` | `{"rooms":[{"room_id","name","chime","allowed","code"}],"reason","limit_sec"}`: the kids' rooms THIS phone may listen to (`allowed: true`), and ones it would once an admin allows it (`code: "parent_device_unconfirmed"`). `reason` is `device_key_missing` or `shared_screen` when the list is empty for that reason. The phone shows a **Listen in** entry only for these rooms. |
| `GET /api/kids-rooms/log?limit=&before_id=` | an admin, or a household member not marked as a child (a keyed, non-shared device claimed by a person); else `403 not_a_household_adult` | `{"entries":[…],"can_clear"}`, newest first. Entry: `id`, `kind` (`listen`, `refused`, `cleared`), `room_id`, `room_name`, `person_name`, `device_name`, `as_admin`, `chime`, `started_at`, `expires_at`, `ended_at`, `end_reason` (`ended`, `time_limit`, `not_allowed`, `not_kids_room` (the room was unmarked), `room_ended`, `did_not_start`, `failed`; for `refused` the refusal code), `renewals`, `cleared_count` (a `cleared` line), `live` (a session still running). |
| `DELETE /api/kids-rooms/log` | admin (Bearer) | `{"cleared": n}`: every finished `listen` and `refused` line goes; a running session stays; a `cleared` line records who and how many, and is never cleared. |
| `GET /api/kids-rooms` | admin (Bearer or the dashboard cookie) | `{"rooms":[{"room_id","name","chime","listen_sign","parents":[{"person_id","name","added_at","devices_confirmed_at","devices":[{"device_id","name","platform","can_listen","why_not"}]}]}],"people":[{"id","name","is_child"}],"limit_minutes"}`. `why_not`: `no_device_key`, `shared_screen`, `parent_device_unconfirmed`. `listen_sign`: how the room's connected device shows a listen-in (`light`, `screen`, `tray`, `none`, as above), null while it is offline; the card says it in words. |
| `PUT /api/kids-rooms/{room_id}` | admin (Bearer) | Body `{"enabled", "chime", "parents": [person ids]}`. `enabled: false` unmarks the room (and drops its parents). `404 room_not_found` / `person_not_found`; `409 child_as_parent`. Returns the settings. |
| `POST /api/kids-rooms/{room_id}/parents/{person_id}/allow-devices` | admin (Bearer) | Every phone linked to that parent up to now may listen. `404 not_a_parent`. |
| `PUT /api/kids-rooms/people/{person_id}/child` | admin (Bearer) | Body `{"is_child"}`. Marking a child takes them off every kids' room's parents and out of the log's readers. |

#### Phone app work (Android and iPhone)

* A **Listen in** entry per room from `GET /api/kids-rooms/mine` (Rooms,
  and the room's screen), behind the phone's lock-screen or biometric check
  before every start (the device key proves the phone, not the hand).
* The listening screen: **Listening to <room>**, the time left, **End**,
  **Renew** (one tap, never automatic), a mute for talk-back (hold to talk
  is fine), and a persistent "listening" notification while it runs, so the
  phone always shows it is listening, also from the lock screen.
* Each refusal code's words (table above).
* The listen log (`GET /api/kids-rooms/log`) for adults: People or the
  room's screen; hide it on `403`.
* Home network only: no **Listen in** over the away path.

### 3.13d Calls (1.6.0, phase C1: ringing at home)

`domovoi/calls.py` (the core's ringing and the call sockets),
`domovoi/calls_store.py` (the stored rules, both processes),
`web/backend/api/calls.py` (settings, ring key, history), the voice side in
`domovoi/handlers/dropin.py`, V114. Plain words:
[SECURITY_PRIVACY.md, "Calls"](SECURITY_PRIVACY.md#calls).

* **"Call <room>"** is another way to say "drop in on <room>": the room's
  accept mode, the kids' room refusal and every drop-in rule apply. The
  reply is "Calling the kitchen."
* **"Call <person>"**, "ring <person>", "ring <person>'s phone" ring every
  phone that person claimed that holds a line to the house right now
  (`/v1/calls/listen` below). The first to answer wins; every other phone
  gets `ring_cancel` `answered_elsewhere`; the room hears "Mom answered."
  and then the drop-in bridge opens it (the call light, the connected
  chime, music paused, the call log).
* Who X is decides it, never a model: a room, then a person of the
  household, then a friend house ("I can't call other houses yet. You can
  send them a message instead."); a phone number gets "I can only call rooms
  and people in this house. I can't call phone numbers." The call path takes
  only those, plus one plain word that is nobody's name here ("call
  Victor": "I don't know anyone called Victor here."); anything else ("call
  the police", "ring the alarm", "call the dog", "call me Bob") goes on
  through the rest of the router. A name several people have (two people
  called Joe, or three whose first name is Alex): "There are two people
  called Joe. Say their full name." A room and a
  person with one name: "There's a room and a person called Dad. Say "ring
  Dad's phone" for the person, or "drop in on the dad" for the room."
* Typed chat, a phone's chat and the dashboard: "Calls start from a room or
  from the app's Rooms screen." No pretend call.

**Who can be rung.** A household member's own phones: claimed by them
(`devices.owner_person_id`), holding a device key and a ring key, not a
shared screen. Never a guest, a shared screen or an unclaimed phone. A
phone in room mode is a room, not a person's phone: the app closes its
ringing line while it is in room mode. A call started IN a kids' room rings
only the phones that pass that kids' room's confirmed-device rule (the
person must be one of its parents, and the phone's claim confirmed there),
the rule listen-in uses.

**What the room says** (nothing else is offered after any of these):

| When | The room says | Log `end_reason` |
|---|---|---|
| ringing | "Calling Mom." then a soft ringback every few seconds | `ringing` (status) |
| answered | "Mom answered." then the connected chime | `ended` / `timed_out` / `failed` when it ends |
| every phone declined, or nobody answered in `DROPIN_RING_TIMEOUT_SEC` (30 s) | "Mom didn't answer." (the same words for both) | `no_answer` |
| every phone that answered said busy | "Mom is on another call." | `busy` |
| none of her phones holds a line now | "Mom's phone isn't connected to the house right now, so I can't ring it." | `unreachable` |
| "Rooms can ring me" off, or "Don't ring me" on | "Mom has asked not to be rung right now." | `not_rung` |
| an admin turned ringing off for her | "An admin has turned ringing off for Mom." | `not_rung` |
| from a kids' room, no phone confirmed there | "I can't ring Mom from this room. An admin can confirm Mom's phones in this room's kids' room settings." | `no_confirmed_phone` |
| answered, but the phone's audio never opened | "Mom's phone couldn't open the call." | `not_connected` |
| the room said "hang up" / "cancel the call" while it rang | "Okay, I stopped calling Mom." | `cancelled` |
| too many calls | "That's a lot of calls. Try again in a few minutes." | (none) |

**A room asked first** (ring mode, confirm mode, or its "Ask first" in
quiet hours) has `DROPIN_RING_TIMEOUT_SEC` (30 s) to say yes, from a room or
a phone alike. No answer, or a "no": a calling room hears "The office didn't
answer." (the same words for both); a phone gets `dropin_end` `no_answer` or
`declined` (at once). A phone's call from away that stops while the room is
asked is logged `cancelled` with its own `end_reason`: `caller_cancelled`
(the phone hung up) or `calls_off` (calls, or calls from away, were
switched off); the room's question is withdrawn at once. A "yes" after that is "That call has ended." and opens
nothing. A phone's call into a room is logged with the phone as the caller,
also when the room declined (`declined`) or never answered (`missed`,
`no_answer`).

Limits: a room starts at most 10 calls (any kind) in 10 minutes, and a
"call Mom" that was refused or found nobody reachable counts too; one
person is rung by one room at a time, and at most 6 times an hour from any
one room (each room has its own budget); a phone starts at most 20 calls
into rooms an hour (`/v1/dropin` refuses the 21st with `rate`); a room that
is ringing someone is busy for drop-ins.

**"Home network only"** means the caller's address is not a public one
(`net_safety.is_home_peer`, one rule for the core and the web): private ranges,
loopback, link-local and the 100.64.0.0/10 shared range (a Tailscale tailnet counts
as home); an address that can't be read is refused. **Its limit:** on a house whose
core sits behind a NAT or a port proxy (the Windows install's WSL distro, a Docker
port mapping) every caller looks private, so there "home only" rests on the
household token, the device key and the ring key, not on the address.


#### The ring key

When a person first turns calls on for a phone, the app makes an
**Ed25519** key pair (Android: `net/Ed25519.kt`; iPhone: CryptoKit
`Curve25519.Signing`), keeps the private half next to the device key, and
registers the public half with `POST /api/calls/ring-key`, only after
`IdentityGate` has proved the house on this network:

```
POST /api/calls/ring-key          (web :6369, home network only)
X-Device-Token: <household token>
X-Domovoi-Device-Key: <device key>
X-Requested-With: <anything>
{"pub": "<32-byte Ed25519 public key, unpadded base64url, 43 characters>"}

200 {"ok": true, "device_id": "<this device's id>", "claimed": true,
     "fingerprint": "SHA256:<the house identity fingerprint>"}
400 {"code": "bad_key"}            not 32 bytes of unpadded base64url (or all zeros)
401 {"code": "device_key_required"} (or the device tier's own 401)
403 {"code": "lan_only"}           not from the home network
409 {"code": "guest"}              a guest or a shared screen
```

One per device: a new one replaces the old. `DELETE /api/calls/ring-key`
(device tier + device key) drops it. The key counts only while it is no
older than the device's key and newer than the household token's last
change: **a device key reset or a household token change drops it** (the
app registers again), and so does removing the device. The phone should
check `fingerprint` equals the one it pinned and use **its pinned value**
when signing, never this answer's.

#### The proof (both sockets)

Right after the socket is accepted, before anything else, the house sends

```json
{"type":"challenge","challenge":"<32 random bytes, unpadded base64url, 43 characters>"}
```

and the phone answers within **10 seconds** with one text frame

```json
{"sig":"<64-byte Ed25519 signature, unpadded base64url, 86 characters>"}
```

signed with its ring key over the UTF-8 bytes of four lines joined by a
single `\n` (no trailing newline, no spaces added):

```
domovoi-calls-listen-v1          (the audio socket: domovoi-calls-audio-v1)
<device_id>                      (the audio socket: the call_id)
<challenge, exactly as received>
<house identity fingerprint as the phone pinned it, e.g. SHA256:Xx...>
```

A wrong, late, malformed or missing signature (or a binary frame first)
closes the socket with code **4401**, reason `ring_key_proof`. A challenge
is good once. **Five bad signatures in ten minutes** refuse that device for
ten minutes (`too_many_tries`, before a challenge). Only a `sig` that
arrived and didn't verify counts: a timeout, a dropped socket, a binary,
oversize or unreadable frame closes the socket the same way but doesn't
count toward the lockout.

#### `WS /v1/calls/listen` (core :6370): the ringing line

Headers: `X-Device-Token` (or an admin Bearer) AND `X-Domovoi-Device-Key`.
Home network only. Refusals are one `{"type":"error","code":…}` frame and
a `1008` close, before a challenge:

| `code` | When |
|---|---|
| `unauthorized` / `setup_required` | no household credential / before setup |
| `not_home_network` | the caller's address is public, or can't be read |
| `cross_origin` | a browser page from another origin |
| `device_key_missing` | no device key, or one the house doesn't know |
| `shared_screen` | the device is a shared screen |
| `not_claimed` | nobody has said "This is me" on this phone |
| `no_ring_key` | no ring key, or one a reset or token change dropped: register it again |
| `too_many_tries` | locked out after failed proofs (ten minutes) |
| `identity_unavailable`, `unavailable` | the house can't run the check now: try again later |

After the proof:

| Frame (server → phone) | Meaning |
|---|---|
| `{"type":"listening","calls":1,"ring_timeout_sec":30}` | the line is up: this phone can be rung |
| `{"type":"ring","call_id":"<43 chars>","from":{"kind":"room","room_id":"kitchen","label":"Kitchen"},"ring_until":"<ISO 8601 UTC>"}` (`label`: the room's name in Settings) | ring: show the incoming call ("Kitchen is calling") with Answer and Decline. Never answer by itself |
| `{"type":"ring_cancel","call_id":…,"reason":"answered_elsewhere" \| "caller_ended" \| "timeout"}` | stop ringing; a missed call for the Calls list |
| `{"type":"answered","call_id":…,"audio_path":"/v1/calls/<call_id>/audio","open_within_sec":10}` | this phone won: open the audio socket now |
| `{"type":"error","code":"already_answered" \| "not_ringing","call_id":…}` | the answer lost, or the call is gone |
| `{"type":"pong"}` | to `ping` |

| Frame (phone → server) | Meaning |
|---|---|
| `{"type":"answer","call_id":…}` | a person pressed Answer |
| `{"type":"decline","call_id":…,"reason":"declined" \| "busy"}` | a person pressed Decline, or the phone is already in a call (Domovoi's or the phone network's): `busy` |
| `{"type":"ping"}` | optional keepalive |

Text frames over 1 KiB are ignored. One line per phone: a newer line ends
the older one (close `1000`, reason `replaced`). Every 30 seconds the house
reads again the household credential, the device key, its claim and its
ring key; a change closes `1008` (`device_changed`, or the live-microphone
reason for a lost credential). A phone that drops its line while it rings
counts as not answering. **The line's coming and going is never written
anywhere**: not a table, not a log line, not the device's "key last used".

#### `WS /v1/calls/{call_id}/audio` (core :6370): the answering phone's audio

Open it within **10 seconds** of `answered`, from the phone that answered,
with the same headers as the line. Gates: the line's, then the call id
must be an answered call for THIS device, still in its 10 seconds, and not
used before (`no_such_call` otherwise, `bad_call_id` for a malformed id);
the id is used up when the socket is accepted. Then the proof, with
`domovoi-calls-audio-v1` and the call id. After it: the `/v1/dropin` wire
exactly, both ways:

* server → phone: `{"type":"dropin_start","peer_room":"kitchen","peer_label":"Kitchen","audio_sample_rate":16000,"full_duplex":true}` (`peer_label`: the room's Settings name, as in the ring; every frame a phone gets names a room this way), binary 16 kHz mono int16 PCM (the chimes and the room), and `{"type":"dropin_end","reason":…}`;
* phone → server: binary 16 kHz mono int16 PCM from the voice-communication
  (echo-cancelled) path, and `{"type":"dropin_end"}` to hang up.

`{"type":"error","code":"call_gone"}` then a close: the room hung up first.
The call id is 32 random bytes; it never appears in a log (the core logs
the path as `/v1/calls/{call_id}/audio`). The room's own `dropin_start`
carries `peer_label` set to the person who answered.

#### Routes (web :6369)

| Method + path | Who | What |
|---|---|---|
| `POST` / `DELETE /api/calls/ring-key` | device tier + device key; `POST` home network only, not before setup | above |
| `GET /api/calls/me` | device tier + the device key of a claimed device (`409 not_claimed`, `409 guest`) | `{"person_id","name","rooms_can_ring","do_not_ring","do_not_ring_until","do_not_ring_until_turned_off","ringing_off_by_admin","can_be_rung","phones":[{"device_id","name","platform","can_ring","why_not"}],"this_device"}`. `why_not`: `no_device_key`, `shared_screen`, `calls_not_set_up`. Whether a phone is connected right now is not here (it isn't kept) |
| `PUT /api/calls/me` | the same, device tier | Body `{"rooms_can_ring"?: bool, "do_not_ring"?: "hour" \| "morning" \| "until_off" \| "off"}`. `morning` lasts until the house's quiet hours end (07:00 when none). Returns the same as `GET` |
| `GET /api/calls/people` | admin (Bearer or the dashboard cookie) | `{"people":[{"person_id","name","is_child",…the choices…,"phones_that_can_ring"}]}` |
| `PUT /api/calls/people/{person_id}` | admin (Bearer) | Body `{"ringing_off": bool}`: turn ringing off for one person. `404 person_not_found` |
| `GET /api/calls/rooms/{room_id}` | household read | `{"room_id","ask_first"}` |
| `PUT /api/calls/rooms/{room_id}` | admin (Bearer) | Body `{"ask_first": bool}` (`404` for a room the house does not have): the room's "Ask first for calls from away and in quiet hours", **off by default**. On: during the room's quiet hours a call into it rings the room first ("The kitchen wants to drop in. Should I let them in?", or "Sam is calling from a phone. Should I let them in?"), whatever `DROPIN_ACCEPT_MODE` says. A phone's call from away asks too, at any hour |
| `GET /api/calls/history?room=&limit=&before_id=` | an admin (every call), or a household member (a keyed, non-shared device claimed by a person: the calls they made or received); else `403 not_a_household_member` | `{"calls":[…],"scope":"all" \| "mine"}`, newest first. Call: `id`, `kind` (`room_room`, `phone_room`, `room_person`), `from` (`{"kind":"room","room_id","name","person_id","person_name"}` or `{"kind":"phone","person_id","name","device_name"}`), `to` (`room`, `person` or `phone`), `answered_by` (`{"device_name"}` or null), `status`, `outcome` (the table above, and `declined` for a phone's call a room said no to), `via` (`lan`, or `direct` for a call from away), `future_proof` (a call from away whose link was Future-proof), `started_at`, `answered_at`, `ended_at`, `duration_sec`, `live` |

The log keeps who called, from which room or phone, whom, when and how it
ended; never audio, an address, a key or a token. It is kept as long as
voice history.

#### Calls from away (1.6.0: the signalling, C2 and C2b; the audio, C3)

`domovoi/calls_away.py` (the core's answers), `domovoi/away/wire.py` (the
schema), `domovoi/away/listener.py` (the ring-only link). New `op`s inside
the away chat link (AWAY-CHAT-WIRE.md section 4; DAC1 or DAC2, no `proto`
change). An older house answers them `ERR bad_request` ("unknown op"): hide
away calling there. **Audio never goes over Tor**: it goes on a direct link
through the fast-transfer helper (`domovoi/calls_away_media.py`,
`domovoi/fh_direct/src/call.js`). That needs the helper running (Friend
Houses and fast transfer on, the internet answer not "never", not a Mac
house) with its Opus codec. When it isn't, `call.listen`'s answer says
`"audio": false` and every call from away ends with `ERR helper_down`; the
apps show away calling only when `audio` is true. While it is, the signed
away **status** document carries `"calls": 1` (the enrolment document
never does).

| `REQ` | Body (closed: any other key is `ERR bad_request`) | Answer |
|---|---|---|
| `call.listen` | `{"op": "call.listen", "ring_only"?: bool}` | `RESP {"calls": 1, "audio": bool, "ring_timeout_sec": 30, "stun": [{"host", "port"}], "outside_lookups": bool, "rooms"?: [{"id", "name"}]}` (`rooms`: see "The room list" below; the house's STUN list, as `call.media` gives it, so the phone can learn its own internet address before it sends its candidates; empty and `false` when the house doesn't ask outside servers), and the request **stays open**: `EVENT`s `{"type": "ring", "call_id", "from": {"kind": "room", "room_id", "label"}, "ring_until"}` and `{"type": "ring_cancel", "call_id", "reason": "answered_elsewhere" \| "caller_ended" \| "timeout"}`, exactly as on the home line (§3.13d). A newer listen of the same phone (home or away) ends the older one with the last `EVENT` `{"type": "listen_ended", "reason": "replaced"}`. |
| `call.answer` | `{"op", "call_id"}` | `RESP {}`, or `ERR already_answered` / `not_ringing`. Then send `call.media`; the room's call must be connected within 45 s. |
| `call.decline` | `{"op", "call_id", "reason"?: "declined" \| "busy"}` | `RESP {}` |
| `call.start` | `{"op", "room_id", "client_id"}` (a lower-case UUID): a phone calls a room, **from the app's open screen on an unlocked phone only** | `RESP {"call_id", "state": "connecting"}` (nothing reaches the room yet), or `ERR` below. Then send `call.media` within 20 s. |
| `call.media` | `{"op", "call_id", "pub", "token_half", "pq_half", "candidates"}`: `pub`, `token_half`, `pq_half` 32 bytes each, unpadded base64url (43 characters); `candidates` at most 16 of `{"family": 4 \| 6, "kind": "lan" \| "ipv6" \| "upnp" \| "forward" \| "stun" \| "guess" \| "cached", "address", "port"}` | `RESP {"pub", "token_half", "pq_half", "candidates", "stun": [{"host", "port"}], "outside_lookups": bool, "go_delay_ms", "step": "punch" \| "dial"}` (the house's key, token half and `pq_half`, the same encoding; its internet-facing candidates, never its LAN addresses), and the request **stays open** for the call: `EVENT`s `{"type": "connected", "future_proof": bool}`, `{"type": "room_ringing", "label"}` (an ask-first room is being asked), `{"type": "open", "label"}` (the room is in the call), and last `{"type": "ended", "reason"}`, which ends it (a `timeout` carries a `detail` sentence too). `reason`: `ended`, `link_lost`, `damaged`, `timeout` (the direct link was tried and didn't connect in time), `no_direct_path`, `helper_down`, `calls_off`, `calls_away_off`, `declined`, `no_answer`, `target_busy`, `failed`. Before the `RESP`: `ERR no_direct_path` when there is no way through (below), `ERR helper_down`, `ERR busy` (this call is already connecting), `ERR cancelled` (hung up, or the away connection closed, while it connected), `ERR calls_off` / `calls_away_off` (switched off meanwhile). A call stopped while it connects never reaches the room, and an ask-first room's ringing stops at once. At most 2 per call (`ERR rate`). |
| `call.result` | `{"op", "call_id", "connected": true, "step": "dial" \| "ipv6" \| "punch"}` or `{"op", "call_id", "connected": false, "reason": "no_direct_path" \| "link_lost" \| "timeout" \| "udp_blocked" \| "cancelled" \| "failed"}` | `RESP {}`; `ERR not_ringing` from a phone that isn't the call's |
| `call.hangup` | `{"op", "call_id"}` | `RESP {}` |

**The room list** (1.6.1). `rooms` in `call.listen`'s answer names the
rooms `call.start` would take now, so a phone that has never been home on
this install can still pick one: online, with a microphone that cancels
echo, never a kids' room (not even for its parents). A room that asks
first is listed, and the call asks it. A busy room is listed too. Ids and
names only, by name, at most 32, each name at most 64 UTF-16 units. It is
on the away link only, to a household member's own phone. `[]` means no
room can take a call. The key is left out when `audio` is false or the
house can't check which rooms are kids' rooms: the phone keeps what it
knew. It is as of the listen; `call.start` checks again.

**The phone's addresses are filtered** before the helper would send a
single probe (Security's C3): never loopback, multicast, unspecified,
link-local, reserved, broadcast or IPv4-mapped IPv6 (the friend-house
rule), and only a **globally routable** address (no 10/8, 172.16/12,
192.168/16, 100.64/10, fc00::/7, and no Teredo 2001::/32, 6to4 2002::/16
or NAT64 64:ff9b::/96 and 64:ff9b:1::/48, which can carry a private IPv4
address), never one of the house's own, the family
matching the address, each once. Dropped ones are counted, never probed.
After the house's NAT probe the list is filtered again with its public and
mapped addresses, and the helper checks every address once more itself, refusing too any of the house's
own addresses (LAN, IPv6, public, mapped) on any port.

**A phone with no address the house can send to** (IPv6 only and a house
without IPv6, or nothing that passed the filter): the house only answers.
It runs `step` `dial` whatever its punch setting says, sends nothing until
a verified probe arrives, and the phone dials the house's port. That needs
a confirmed UPnP or NAT-PMP mapping, or the owner's port forward, at a
public address (an address only STUN or a guess knows of doesn't count);
without one the answer is `ERR no_direct_path`, with a `detail` that says
whether the phone offered nothing usable or the house has no open port. In
a call, the address a verified probe **came from** must pass the same rule
as a candidate before it is answered or becomes the pair, and one attempt
learns at most 16 addresses it wasn't given; probes past either are not
answered.

**The direct link** (CALLS.md 4): the phone is the initiator, the house
the responder. The attempt id is the call id's first 16 bytes (the call
id is 32 bytes, base64url). Both ends run `step` after `go_delay_ms`, with
TRANSPORT.md's probes, tokens and key checks. The psk mixed into the
link's keys is `HKDF-SHA256(salt = the call id's 32 bytes, ikm =
pq_half_phone || pq_half_house, info = "domovoi-call-direct-pq-v1")`.
Audio is Opus (16 kHz mono, VOIP, 20 ms frames, 24 kbit/s, FEC and DTX) in
secret-stream's unordered messages, each with the 10-byte call header
(`cver` 1, `kind` 1 audio / 2 keepalive / 3 report / 4 bye, `seq` u32 BE,
`ts` u32 BE, then the body: an Opus packet of 1 to 400 bytes, or a report
of loss %, late %, jitter ms and buffer ms as u8, u8, u16, u16). A
keepalive every second when there is nothing else to send, a report every
2 s, and no message for 10 s ends the call (`link_lost`). 50 bad messages
end it (`damaged`); at most 120 messages a second are looked at.
**`future_proof`** is true only when the helper mixed the psk into the
link's keys (secret-stream derives its message keys from the mixed
handshake hash) and this away connection is DAC2. Show "Future-proof" then
and no label otherwise. A lost packet is recovered from the next packet's in-band FEC when that
has arrived, else concealed by libopus (never played as silence). A call whose link is lost isn't reconnected in
this build: it ends.
`go_delay_ms` is 250; the `RESP` usually comes within a few seconds (a
call's NAT probe reuses the router it last found and waits for STUN at
most 2.5 s). A room's call answered away says "Dad answered." only once
the link is up; the room hears the ringback until then.

**`ERR` codes**, each with `detail` in plain words the app may show as it
is: `calls_off` ("Calls are turned off in this house."), `calls_away_off`
("Calls from away are turned off in this house."), `room_offline`,
`room_no_aec` ("That room can't take calls. It needs a microphone that
cancels echo."), `room_busy`, `kids_room`, `not_allowed` (the ring-only
link), `no_direct_path` ("This network doesn't give the phone an address
the house can reach."), `helper_down` ("This house can't carry calls from
away right now."), `already_answered`, `not_ringing`, `busy` (one live away call
per phone, two for the house, counting rooms' calls an away phone answered), `rate` (`retry_after`; 20 calls into rooms
an hour per phone), `not_a_member` (an unclaimed phone or a shared screen),
`unavailable`, `cancelled` ("The call was ended before it connected.").

**The ring-only link** (Android's "Ring this phone when I'm away", CALLS.md
5.5): a connection whose **first** request is `{"op": "call.listen",
"ring_only": true}`. From then on only `call.listen`, `call.answer`,
`call.decline`, `call.media`, `call.result` and `call.hangup` pass;
`call.start`, every `chat.*` request and `away.leave` are `ERR
not_allowed`. A ring-only listen that isn't the connection's first request
is `ERR not_allowed`. The house closes it after `CALLS_RING_LINK_MAX_AGE_H`
hours (24; at least 0.1, a smaller value is read as 0.1) with `BYE {"code": "max_age"}` (a new `BYE` code), never during
a call; then make a fresh handshake. It never lives past 26 hours (38
while a call's `call.media` is open on it). Any away link with a `call.media` open is never closed as idle (120 s
without a frame from the phone), so a call's link stays while the audio goes
direct; the apps still `PING` it about once a minute during a call. Nothing
records when a phone's link was up.

**Who is rung away:** a household member's own phone (claimed, not a
shared screen) holding a current away chat enrolment, while its
`call.listen` is open. A call from a kids' room rings only phones confirmed
there, as at home.

#### Phone app work (Android and iPhone, the Mac session)

The exact contract for the apps is in the design note CALLS-PHONE-C1.md;
in short: the ring key (make, store, register, sign); the ringing line
only after `IdentityGate`; the incoming call screen with Answer and
Decline, never answering by itself; the audio socket within 10 seconds of
`answered`; "Rooms can ring me", "Don't ring me" and "Phones that ring for
you" in Settings → Calls; a Calls list from `/api/calls/history`; a phone
starts a call only from the open, unlocked app; a phone in room mode closes
its ringing line.

### 3.14 Documents (homegrown editors)

**Saving is a household action; deleting is an admin action.** **Reads are
device tier** (`X-Device-Token`, an admin Bearer, the dashboard cookie, or
`?device_token=` for the browser-fetched `/raw` and `/export` URLs).
**Saves — `/create`, `/upload`, `PUT /text`, `PUT /sheet`,
`/drawings/write` — are device tier too**: a valid `X-Device-Token` or an
admin Bearer. The dashboard cookie *alone* is still refused `403` on any of
them (that split is the CSRF backstop, not a claim about who owns the
folder), and a mutation never reads `?device_token=`. **`/delete` and
`/download-zip` are admin tier** (`Authorization: Bearer`): delete is the
verb that destroys something, and `/download-zip` is the one request that
turns "can read the library" into "holds a copy of the library". All three
keep the pre-setup grace.

**A save writes only what its editor edits, and this is one of TWO DOORS
into the same folder.** `documents_dir` defaults to the operator's real
`~/Documents` and one household token is shared by every paired client, so
the tier alone is not the whole rule:

* `PUT /text` writes markdown and text — the kinds of file the text editor
  opens. A target that belongs to another editor (`.xlsx`, `.csv`,
  `.excalidraw`), to no editor (`.pdf`, an image, a legacy office format),
  or that is binary / larger than the editor's read limit is refused `415`
  and **nothing on disk changes**. `PUT /sheet` likewise refuses anything
  outside `.xlsx`/`.csv` with `415` before it creates anything, and
  `/drawings/write` refuses anything outside `.excalidraw`/`.svg` with
  `400`. Without these, a household save would be a general-purpose
  overwrite primitive over the operator's documents — a delete with extra
  steps, and delete is the verb that stayed admin.
* A save may create `documents_dir` itself but never a folder tree inside
  it: a path whose parent folder does not exist is `404`, matching
  `POST /api/files/upload`.
* `/api/documents/*` and `/api/files/*` both write into `core:documents`,
  so **both enforce the same rules**: the per-device write block
  (`files_device_blocks`), the admin-write library list, the library's
  `editable` flag, and the secret-shaped-name filter that skips `.env`
  and every `.env.*`, `*.key`, `*.pem`, `*.crt`, `*.p12`, `*.pfx`,
  `*.kdbx`, `*.gpg`, `*.ovpn`, SSH keys under their default names
  (`id_rsa*`, `id_dsa*`, `id_ecdsa*`, `id_ed25519*`), `.netrc`,
  `.git-credentials`, `.pgpass`, `credentials.json`, `secrets.json`,
  `pairing_token`, `setup-code.txt` and the folders `.ssh`, `.gnupg`,
  `.aws`, `.kube`, `tls` and `.domovoi`. A name one door refuses is refused by the other
  (`400`, or `skipped` on an upload). The filter covers **reads** too:
  such a file already in `~/Documents` is left out of
  `GET /api/documents`, out of `/download-zip`, and every read route
  (`/raw`, `/text`, `/sheet`, both `/export`s, `/drawings/read`) answers
  `404` for it — and for anything under a folder with such a name (`tls`,
  `.ssh`), or reached through a link that resolves onto one — exactly as
  `/api/files` does (its `/browse` and `/download` ask about every segment
  of the path too).
* **Who the caller is does not depend on the caller mentioning it.**
  `device_id` in the body is still required on `/api/files` writes and
  optional on `/api/documents` saves — no client sends it there, and
  requiring it would `422` every Save — but it is no longer what decides.
  The server takes the first well-formed id it finds in the body, the
  `X-Device-Id` header, `?device_id=`, or the `domovoi-device-id` cookie
  it sets itself on `POST /api/devices/register`, which every browser
  calls on every dashboard load. A device an admin blocked in Settings is
  therefore refused on both doors from a browser, with no client change.
  Still open, and stated rather than implied: the Android app builds its
  HTTP client with no cookie jar, so it is unidentified on these routes
  until it sends `X-Device-Id`; and within the household an id is
  self-asserted either way, which is why this is household policy rather
  than a security boundary.
* **A path is normalised before it is judged, and refused when it cannot
  be.** Every gate above asks about the name the caller SENT, and the
  filesystem may store the bytes under a different one. `400` for: a
  control character anywhere in the path (a percent-encoded NUL or tab
  — previously an unhandled `500` out of `stat()`); on a Windows host, a
  `:` anywhere (`tax.pdf:stash.md` wrote into an NTFS alternate data
  stream that no listing, zip or export could see, while the extension
  gate read `.md`); and, on a Windows host, a path segment with a trailing
  dot or space (`.env.` and `.env ` are stored as `.env`, which is how
  they slipped the reserved-name filter on all four doors). The
  reserved-name filter itself now judges every name a name could become,
  on every platform.

The former OnlyOffice/Collabora sidecars — and
with them the open/close locks, JWT capability tokens, save callbacks, and
WOPI routes — are retired. Editing is homegrown/in-page: a markdown doc editor
(`/text` + `/export/doc`), a spreadsheet grid (`/sheet` + `/export/sheet`,
.xlsx/.csv round-trip via openpyxl), and Excalidraw for drawings. Every
row's `category` tells the UI how to open it
(`doc | sheet | drawing | newtab | download | text`); legacy office formats
(.docx/.doc/.odt/.rtf/.xls/.ods) list and download but don't edit in-app.

| Method & path | Request | Purpose |
|---|---|---|
| `GET /api/documents` | **Device read** · `?kind=all` | List documents with `category` routing (also `/api/documents/`). Secret-shaped names are not listed. |
| `POST /api/documents/create` | **Device** · `CreateRequest` (optional `device_id`) | Create a blank file (`doc` → .md, `sheet` → .xlsx, `drawing` → .excalidraw, `text` → verbatim name). `400` for a secret-shaped name (including one wearing a trailing dot or space), for a stream separator or a control character; `409` if it already exists. |
| `POST /api/documents/upload` | **Device** · multipart (optional `device_id` field, optional `folder`) · `X-Requested-With` | Upload documents. `403` without the preflight-forcing header. Secret-shaped names land in `skipped`, exactly as on `POST /api/files/upload`. `folder` may be `From Chat` (the one folder a client may name; made when missing): the app's "Send to home" for a phone chat's draft. `saved` then lists `From Chat/<name>`. |
| `POST /api/documents/delete` | **Admin (mutation)** · `DeleteRequest` | Delete documents. |
| `POST /api/documents/download-zip` | **Admin (mutation)** · `ZipRequest` | Zip + download a selection. Written to a temporary file (never whole in memory), sent with a `Content-Length`, the file deleted once sent. |
| `GET /api/documents/text/{rel_path}` | **Device read** | Read a text/markdown file (415 for binary/too-large). |
| `PUT /api/documents/text/{rel_path}` | **Device** · `TextWriteRequest` (optional `device_id`) | Write a text/markdown file. `415` — with the bytes untouched — for a target another editor owns, for a binary, or for one over the editor's read limit; `400` for a secret-shaped name, for a path the filesystem would store elsewhere (stream separator, trailing dot/space) or one it cannot use at all; `404` when the parent folder does not exist. |
| `GET /api/documents/sheet/{rel_path}` | **Device read** | The sheet grid model (`rows[[{v,f}]]`); 415 for non-.xlsx/.csv. |
| `PUT /api/documents/sheet/{rel_path}` | **Device** · `SheetWriteRequest` (optional `device_id`) | Write the grid back (.xlsx keeps formulas as formulas). `415` for anything outside .xlsx/.csv, raised before anything is created. `413` before anything is read when the existing sheet is too large to save into (an .xlsx that unpacks to more than 16 MiB, a .csv over 8 MiB). Saves run one at a time, off the event loop. |
| `GET /api/documents/export/doc/{rel_path}` | **Device read** · `?fmt=docx` | Export markdown/text as .docx (python-docx). |
| `GET /api/documents/export/sheet/{rel_path}` | **Device read** · `?fmt=csv\|xlsx` | Export a sheet as .csv or .xlsx. |
| `GET /api/documents/raw/{rel_path}` | **Device read** | Raw file bytes. Inline only for the allowlist a browser renders inertly — raster images, `audio/*`, `video/*`, PDF, plain text; everything else (HTML, SVG, XHTML, every `+xml` type such as `.rss` / `.xsl` / `.xaml`, Markdown, JSON, an unknown type) comes back as an attachment with `X-Content-Type-Options: nosniff` and `Content-Security-Policy: sandbox` (`web/backend/api/inline_serve.py`). |
| `POST /api/documents/drawings/read` | **Device** · `DrawingReadRequest` | Read a drawing document. |
| `POST /api/documents/drawings/write` | **Device** · `DrawingWriteRequest` (optional `device_id`) | Save a drawing. `400` for anything outside .excalidraw/.svg. |
| `GET /api/documents/doc/{rel_path}` | **Device read** | A document for the editor: `{rel_path, format: "html"\|"md"\|"docx", html?, markdown?, size, modified_at}`. A formatted document comes back sanitised (`domovoi/richdoc`), body only; `.md` as its text; `.docx` with no body (the browser converts `/raw` with mammoth). |
| `PUT /api/documents/doc/{rel_path}` | **Device** · `{html, markdown?, device_id?, allow_empty?}` + Files write policy | Save the editor's document as the file it is: a formatted document sanitised and wrapped in its self-contained page, `.md` from `markdown`, `.docx` converted on the server (python-docx, in its own capped process). Written through a temporary file. A co-editing save carries `X-Domovoi-Collab` (§3.14a) and is refused `409` before anything is written when stale. An EMPTY document (no text, picture, table or rule) over a `.html`/`.htm`/`.md` file that has content is refused `409` `{reason: "empty_over_content"}` unless `allow_empty` is true; the editor sends it only from a live editor (on a synced shared document when co-editing), so a passing state (loading, closing) can never blank a file. |
| `POST /api/documents/doc-save-as` | **Device** · `{from_path, format: "html"\|"docx"\|"md", html?, markdown?}` | "Save as formatted document" / "Save as Word": a NEW file beside `from_path`, named after it (` (1)` and so on when taken). Nothing existing is overwritten. |
| `POST /api/documents/convert/docx` | **Device read** · `{html, title?}` | The editor's content as a Word file for "Download → Word". Nothing is written on the server. |
| `GET /api/documents/workbook/{rel_path}` | **Device read** | The sheet editor's whole workbook (`web/backend/api/sheet_workbook.py`): `{workbook, version, editable, why, format, truncated, window}`. Read-only (`editable: false`, with `why`) for a workbook with parts openpyxl can't keep (charts, pictures, pivot tables, slicers, embedded objects, …) or past 200,000 cells; a sheet shows its first 5,000 rows and 100 columns (`truncated`). |
| `PUT /api/documents/workbook/{rel_path}` | **Device** · `{workbook, base_version, force?, device_id?}` + Files write policy | Save the workbook into the existing file in place. Parsed and checked in the documents pool: `400` malformed, `413` past 50 sheets / 250,000 cells / 5,000 merges; `409 {detail: {reason: "changed"}}` when someone saved since `base_version` (send `force` to keep yours); `409` for a read-only workbook, or a rename/delete of a sheet that names, rules or formulas refer to. Transport limit 32 MiB. Sheets are not co-edited. |
| `POST /api/documents/presence/{rel_path}` | **Device** · `{session_id, leaving?}` | "Also open" for a sheet: `{others: [device names]}`, in memory only (15 s heartbeat, 40 s expiry); the device comes from the request. `404` for a file that isn't a readable sheet, `429` past 500 sheets or 20 sessions a sheet. |

#### Fonts (the document and sheet editors)

`web/backend/api/fonts.py`, `web/backend/fonts_store.py`. The editors offer
the families the house has: a bundled set of about 70 (`web/static/fonts`,
made by `scripts/vendor/fonts.py` from the google/fonts repository at a
pinned commit) and the ones an admin added. **Only OFL-1.1 and Apache-2.0
families exist here**: an add reads the family's `METADATA.pb` and its
licence file and refuses unless both say the same allowed licence (the
Ubuntu Font Licence, CC BY-SA and anything unknown are `422`). Every file
is served by this server, so fonts work with no internet.

| Route | Tier · body | What it does |
|---|---|---|
| `GET /api/fonts` | Device read | `{families: [{family, slug, category, source: "bundled"\|"fetched", licence, licence_url, weights, italic, faces: [{url, style, weight: [lo, hi], format, unicode_range?}]}], css: "/fonts/fonts.css", internet_off, categories}`. `category` is one of sans, serif, mono, display, handwriting. Lists the bundled set even before V041 runs. |
| `GET /api/fonts/catalogue` | **Admin (Bearer)** · `?refresh=` | The open-licence families an admin may add: every folder under `ofl/` and `apache/` at the repository's newest commit whose METADATA says OFL or APACHE2 (`ufl/` and `cc-by-sa/` are never read), `{commit, built_at, families: [{family, slug, path, category, licence, variable, styles, installed}]}`. Built by the server (about two thousand small reads of raw.githubusercontent.com) and kept for a week in `FONTS_DIR/catalogue.json`; `?refresh=true` rebuilds it at most every 10 minutes, and a build has 240 s in all. **409** (`X-Domovoi-Refusal: internet-off`) under `INTERNET_ACCESS=never`, before anything is asked; **502** when GitHub can't be reached. Bearer even though it is a GET: building it reaches the internet, which the dashboard cookie alone must not start. |
| `POST /api/fonts/fetch` | **Admin (Bearer)** · `{family}` | Add one family for the whole house. Checks the licence (above), downloads the regular, bold, italic and bold italic files (or the variable ones) **unchanged**, each checked for a real font signature (`0x00010000`/`true`, `OTTO`, `wOF2`, `wOFF`) and capped (16 MB a file, 40 MB a family), stores them with the licence file in `FONTS_DIR/<slug>/`, records a `fonts` row (V041) and fires `fonts_changed`. One add at a time, within 180 s in all (`504` past it); the house holds at most 200 added families and 1.5 GB of their files (`409` when full). GitHub's answers are never followed through a redirect. `{added, family}`; an already-added family answers `added: false`. `409` for a bundled family or under `never`, `404` for an unknown one, `422` for a licence, file or size refusal (nothing is kept), `502` when GitHub can't be reached. |
| `DELETE /api/fonts/{slug}` | **Admin (Bearer)** | Remove an added family: its row and its folder. `409` for a bundled one, `404` for one that isn't there. Documents that name it show it in a fallback face, marked "not installed". |
| `GET /fonts/{slug}/{file}` | Open (like the rest of the page's files) | A font file or licence file: the bundled tree first, then `FONTS_DIR`. Both names are checked against fixed patterns before a path is built (`404` otherwise). `Cache-Control: public, max-age=86400`. `/fonts/fonts.css` (the bundled @font-face rules) and `/fonts/manifest.json` are plain static files. |

The `fonts` realtime channel (`fonts.changed`, `[{slug, fetched_at}]`)
tells an editor on screen that a family was added or removed. The browser
side is `window.DomovoiFonts` and `window.DomovoiFontPicker`
(`web/static/fonts.jsx`).

### 3.14a Co-editing (several people in one document)

Documents can be edited by several household devices at
once. Browsers and the app run Yjs; the web process runs pycrdt and speaks
the standard y-websocket sync and awareness protocol, so the stock
`y-websocket` client provider works. The shared state lives in Postgres
(V042), never in the file: the file in Documents stays the clean latest
version, written by the last active editor's client through the ordinary
save route (see `web/backend/collab/__init__.py`). The tiers are exactly
the Documents tiers (§3.14).

| Route | Tier | What |
|---|---|---|
| `GET /api/collab/doc?path=` | Device read | The document's co-editing id (made on first use; the same path checks as `GET /api/documents/text`, `415` for a type that isn't co-edited), its `epoch`, whether this caller's session would be `readonly`, the caller's `user` `{name, color}` (the person who owns the device, else the device's name), and the socket path `ws`. |
| `WS /api/collab/{doc_id}?epoch=` | Device read to join; device tier to edit | y-websocket protocol (0 sync, 1 awareness, 3 query awareness) plus message type 100: small JSON control messages (`hello`, `seed`, `ready`, `save`, `saved`, `reset`, `restored`). Credentials: `X-Device-Token`, an admin Bearer, the `domovoi.device-token-b64.` subprotocol (echoed back), the dashboard cookie or `?device_token=` (both **read-only sessions**: edits from them are dropped), or the pre-setup grace. The `Host` must be a name this box answers to on the LAN (DNS rebinding), and a session that rests only on the cookie or the grace must come from a Domovoi page on this server's port and a LAN name (`Origin`). The device tier also needs the Files write policy (a blocked device reads only). Refusals close the socket with a 44xx code, which the stock client does not retry: `4401` no credential, `4403` wrong origin, `4404` unknown or deleted document, `4413` message or document too large, `4415` not co-edited, `4429` too many wrong tokens; `4409` means the file changed outside the editor and the shared document was rebuilt from it (reopen); `4410` that it was moved or renamed (reopen by the new path, sent first as a `moved` control message). Transient: `4503` too many people or documents open, `4508` too fast. Limits: 8 MiB a message, 48 MiB a document, 16 editors and 8 view-only sessions a document (counted apart), 32 documents open by default (`DOMOVOI_COLLAB_MAX_DOCS`; each holds a worker process of about 25-35 MB; the last quarter only for editors), 24 sockets per device, 20 documents opened (worker processes started) a minute per device (`4503`, retried), 60 messages a second (bursts of 300), 24 MiB per 10 s. Each open document lives in its own worker subprocess (`web/backend/collab/worker.py`); pycrdt never runs in the web process. An update is relayed and stored only after the worker has applied it. A cheap pre-filter (`guard.py`) first refuses malformed updates, numbers past 32 bits, values nested past 64, sub-documents and roots no editor writes; the worker then refuses shared types nested past 64, and an update that would wait on another client's changes the document has never received (only a client's own earlier changes may still be on their way, as after reconnecting). Either way the sender is closed (`4400`). If the worker crashes on an update, that update is refused, its sender closed (`4400`), and a new worker loads the document from Postgres while the others stay connected; if it only answers too slowly, the sender is closed with the retried `4502` instead and sends the update again; a device whose updates break workers 3 times in 10 minutes is refused for a while (`4429`). `4502` (the server could not open the document just now) is retried by the client. `4416`: co-editing is off for this document (its stored state broke the worker twice); the editor opens the file on its own until the file changes, and `GET /api/collab/doc` answers `unavailable: true` meanwhile. The presence name and colour are the server's. |
| `GET /api/collab/history?path=` | Device read | Versions, newest first: `{id, at, kind, label, editors, size}`. A version is kept every 5 minutes while someone edits, when the last editor leaves, when it is first opened from the file, and before a restore or a rebuild. Retention: everything from the last 2 hours, then one an hour for a week, one a day for 90 days, one a week after that (the survivor keeps the names), at most 200 versions or 256 MiB a document. Offline copies (a device's edits from before the document was rebuilt from a changed file, kept because they cannot be merged) have their own budget and never push out a version: one per device per epoch, the newest 10, 64 MiB, 30 days. |
| `GET /api/collab/history/{id}?path=` | Device read | One version: its Yjs state (`update`, base64) for an editor to render read-only, its plain `text`, and `blank` (it says nothing at all: no text, picture, table or list, as a new document's first version). `404` unless the version belongs to that path. |
| `POST /api/collab/restore` | Device (+ Files write policy) | `{path, version_id, allow_empty?}`: the version comes back as a NEW change everyone connected receives; what the document said just before is kept as a version too. A blank version (it would clear the document) is refused `409` `{reason: "empty_version"}` unless `allow_empty` is true (the history panel asks first). |

A save through a Documents save route that carries `X-Domovoi-Collab:
<doc_id>;<epoch>;<rev>` is recorded as the clean file of that revision. It
is refused `409` before anything is written when the revision is older than
what the file already holds, newer than the document, from another epoch,
or for a document that has since moved.
A save without it, an upload over the file or another program changing it
makes the server rebuild the shared document from the file (the co-edited
state is kept in history first). Deleting a document deletes its shared
state and history; moving it inside Documents keeps them.

### 3.15 Podcasts and audiobooks

Reads are **Open**, except the directory search and an audiobook's resume
places (`/position`, `/positions`: **Device read**); every write is **Device**
tier — subscribing, unsubscribing, polling, saving a resume position and
re-walking the audiobooks folder. Subscribing and polling also make the server
fetch a URL, so the feed URL must pass the outbound-URL rules (§1.1). So does
the directory search (`GET /api/podcasts/discover`: the server queries Apple
with the caller's term), which is why it is **Device** too; the
artwork a search result points at stays open, for the `<img>`. Feeds are polled by core background
workers; audio is served by this process.

| Method & path | Request | Purpose |
|---|---|---|
| `GET /api/podcasts/subscriptions` | `?q=&sort=title\|newest&limit=&cursor=` | Subscribed feeds, paged (§1.7: `{items, total, …}`; the bare array when no paging param is sent). `q` matches title, author and feed URL. Each row's `artwork` is a path on this server (`/api/podcasts/subscriptions/{id}/artwork?v=…`) or `null`, never the publisher's URL: the server downloads each show's artwork itself, so clients load nothing from outside the house. |
| `POST /api/podcasts/subscriptions` | `SubscribeRequest` (`feed_url` or `query`, `keep_n` 1–50, default 5) | **Device.** Subscribe to a feed URL, or by `query` (a directory search). `keep_n` is how many of the newest episodes stay downloaded; outside 1–50 is `422` (each episode is a download of up to 512 MB). `400` for a URL the server won't fetch. With the internet allowed, a feed URL is read once first (at most 6 s; a page that isn't RSS or Atom is `422`, a feed that can't be reached now is still stored): that read is paced like other caller-chosen fetches (`429` past 10 a minute per source for a caller without an admin session) and at most 3 run at once (`503` "busy" otherwise). Under `never` subscribing by `query` is `409`; a feed URL is stored and fetched once the internet is allowed. |
| `GET /api/podcasts/subscriptions/{sub_id}/artwork` | — | Open, like episode audio (an `<img>` can't send headers). The show's artwork as the server stored it (JPEG, PNG, WebP or GIF, at most 5 MB), `Cache-Control: max-age=86400`; `404` when it isn't downloaded. |
| `GET /api/podcasts/discover/artwork/{key}` | — | Open. Artwork for a Discover result, by a key the server minted for that result; a key it didn't mint is `404` without any fetch, so a client can never make the server fetch a URL of its choosing. |
| `DELETE /api/podcasts/subscriptions/{sub_id}` | — | Unsubscribe. |
| `GET /api/podcasts/subscriptions/{sub_id}/episodes` | `?q=&downloaded=&sort=newest\|oldest&device_id=&person_id=&limit=&cursor=` | Episodes for one subscription, paged (§1.7; the bare array when no paging param is sent), undated episodes last. `q` matches the title; `downloaded=true` keeps the ones with a file here. Each row includes `has_file` and `file_ext` (e.g. `".mp3"`, or `null` when not downloaded) instead of the private server path. With `device_id` (and `person_id`, the same slot the resume position uses) each row also carries `position_sec`, the listener's place in the episode (`0`/`null` = not started); without `device_id`, or without a device-tier credential (the list itself is open), it is `null`. Rows also carry `published_at`, `duration_sec`, `chapters`, `download_status`, `description`. |
| `GET /api/podcasts/discover` | `?q=` (required) | **Device.** Search a podcast directory (the server fetches Apple's search, so a caller without the household token or an admin Bearer is `401` before anything leaves the house). Hits whose feed URL would be refused are left out. A hit's `artwork` is a server path (`/api/podcasts/discover/artwork/{key}`) or `null`. `409` under `never`. |
| `POST /api/podcasts/poll` | — | **Device.** Poll feeds now (instead of waiting for the worker). Answers `{polled, new, downloaded, evicted, failed, failures}`: `failures` lists the shows whose feed couldn't be read, `[{subscription_id, title, reason, message}]`, `reason` one of `too_large` (not one whole episode in the first 8 MiB), `not_found`, `http_error`, `not_a_feed`, `unreachable`, `refused`, `error`, and `message` the same in plain words ("feed too large"); `failed` is their count (both added 2026-11-12; the four counts are unchanged). A feed longer than 8 MiB is not refused: its first 8 MiB are read, cut after the last whole episode, and at most its first 200 episodes kept (feeds list the newest first). An unchanged feed is not read again (the server sends the feed's last `ETag` / `Last-Modified`, remembered per process). `409` under `never`. |
| `GET /api/podcasts/episodes/{episode_id}/audio` | `?download=` | Stream a downloaded episode. `?download=1` serves it as an attachment named from the episode title plus its on-disk extension. |
| `GET /api/podcasts/positions/{episode_id}` | `?device_id=&person_id=` | Resume position. **Device read** (`X-Device-Token`, an admin Bearer, the dashboard cookie or `?device_token=`): it names a person, like the audiobook twin. |
| `POST /api/podcasts/positions/{episode_id}` | `PositionSave` | Save position. |
| `GET /api/audiobooks` | `?q=&sort=title\|author\|newest&limit=&cursor=` | Indexed books (also `/api/audiobooks/`), paged (§1.7: `{items, total, …}`; the bare array when no paging param is sent). `q` matches title, author and narrator. Each row includes, instead of the private server path: `is_folder`; `file_ext` (single-file books; `null` for folder books, which download as a zip); `library_path`, the book's path inside the `core:audiobooks` library in POSIX form (`"Dune"` for a folder book, `"Dune.m4b"` for a file: what `POST /api/files/delete` takes, with `recursive: is_folder`); `size_bytes`, the whole book on disk (`null` until the indexer has measured it); `cover_url`, `/api/audiobooks/{id}/cover` when the indexer found a cover, else `null` (`artwork` carries the same value, for clients built before it); and `files`, what the book is made of in play order, `[{file, title, start_sec, duration_sec, size_bytes}]` — one entry per chapter file for a folder book (`file` is what `/audio?file=` takes), one entry for a single-file book. A book whose file or folder is gone is pruned at the next reindex (with its resume positions); an AUDIOBOOKS_DIR that walks empty prunes only what a Files delete just removed, so a share that isn't mounted doesn't empty the list. |
| `GET /api/audiobooks/{book_id}` | — | One book, with the fields above. |
| `POST /api/audiobooks/reindex` | — | Re-walk the audiobooks dir; when a book was added, ask the core for an MPD rescan (`POST /v1/admin/music/mpd-rescan`, the caller's credentials forwarded) so every room can play it. |
| `GET /api/audiobooks/{book_id}/audio` | `?file=&download=` | Stream a book file, with Range (`206`). A folder book plays file by file: `?file=` is one of its `files[].file` (a bare name, resolved inside the book's folder; `400` without it, `404` for a name that isn't an audio file). Single-file books ignore it. `?download=1` serves it as an attachment — a single chapter for folder books, the whole file for single-file books. |
| `GET /api/audiobooks/{book_id}/cover` | `If-None-Match` | Open (an `<img>` and a lock screen can't send a credential). The book's cover read from its own files on request: the picture built into it (a single-file book, or a folder book's first chapter file: MP4 `covr`, ID3 APIC, FLAC / Vorbis / Opus pictures), else an image beside it — in a folder book's folder `cover` / `folder` / `front` / `album` `.jpg` / `.jpeg` / `.png` / `.webp` (any case), beside a single-file book an image of the same name (`Dune.jpg`; never a `cover.jpg` loose in AUDIOBOOKS_DIR). No online lookup and nothing stored: a strong `ETag` (the files' paths, sizes and times), `Cache-Control: max-age=86400`, `304` while it matches, `404` (cacheable 5 min) when there is none. An image linked out of AUDIOBOOKS_DIR is not followed. |
| `GET /api/audiobooks/{book_id}/download` | — | Save a whole book to the device: single-file books come back as the file itself (attachment); folder books are zipped (one `<title>/<chapter>` entry per chapter) as the response goes out, nothing written to disk; a chapter that resolves outside `AUDIOBOOKS_DIR` (a link out of the library) is left out, as `/audio` and the indexer refuse it (R7-MEDIA2-2). **Device read** since security review round 7 (R7-ROUTE-7): the household token (header or `?device_token=`), an admin or the dashboard cookie; `401` without. |
| `GET /api/audiobooks/{book_id}/position` | **Device read** · `?device_id=&person_id=` | Resume position: the place in the BOOK (for a folder book, the file's `start_sec` plus the place in the file). Exactly that person's slot on that device; without `person_id`, the unidentified listener's slot only. Device tier (it names any person). |
| `POST /api/audiobooks/{book_id}/position` | `PositionSave` | Save position, as above. |
| `GET /api/audiobooks/{book_id}/positions` | **Device read** · `?device_id=` (required) `&person_id=` | This listener's places in the book on OTHER devices and rooms, newest first: `[{device_label, room, position_sec, updated_at}]` — what the app's "Continue from the kitchen (2 h 13 m)" offers. `room` is the room id for a place a room saved (`device_label` the same), `null` for a phone or a browser (`device_label` its name in the device list, else `phone` / `browser`; for the unidentified listener always `phone` / `browser`, never a device's name, since that place could be anybody's). Only rows for exactly this `person_id` (without one, the unidentified listener's), never another person's; the asking `device_id`'s own row, places at 0, and turns that named no room are left out. A room playing a book has its place saved every 30 s (`room_book_positions_interval_sec`), into the slot of whoever's voice command started or resumed it there (the unidentified listener's when nobody was recognised) and no one else's. |

### 3.16 Videos

Videos are discovered live from the same media-library registry the Files
tab uses — any video file (`.mp4` `.m4v` `.mov` `.webm` `.mkv`) inside any
core / plugin / removable library appears, keyed by `(library_id, rel_path)`.
The core library meant for them is `core:videos` (`VIDEOS_DIR`, default
`~/Videos`, created at first boot like the other core media dirs), but a
video in Music, Pictures or a plugin library shows up just the same.
Nothing is indexed into the DB except resume positions (`video_positions`,
per device × person, like the podcasts store). All **device tier**: the
file-content endpoints serve the same libraries the Files surface (§3.13)
lets a paired household client browse, so the reads take
`X-Device-Token` / an admin Bearer / the dashboard cookie / a
`?device_token=` query (a `<video src>` can't set a header), and the two
position writes take the header-only form of the same gate. Position saves
fire the `video_positions.changed` WS event; a change to the videos themselves
(an upload from a phone, a delete, a file another process wrote) fires
`files.changed`, and `GET /api/videos/list?refresh=true` (the pages' Rescan
and pull-to-refresh) re-walks the folders.

| Method & path | Request | Purpose |
|---|---|---|
| `GET /api/videos/list` | `?q=&library_id=&sort=&limit=&cursor=&refresh=` | Videos across every present library (each walked whole — no count cap; hidden dirs skipped), paged (§1.7) as `{videos, total, limit, has_more, next_cursor, libraries, truncated, truncated_reason}`. `sort`: `library` (default: library, then path) · `name` · `newest` · `oldest` · `largest`. `q` is a case-insensitive substring of the name or path; `library_id` keeps one library. `libraries` is `[{library_id, library_label, total}]` — the matches per library with `q` applied — for section headers; `truncated` says the list is short of the disk: `truncated_reason` `"time"` (a walk ran past its 2-minute budget) or `"unpaged"` (no paging params: every match, as before, at most 2,000 per library — the bound clients from before paging were built against). The walk is cached between pages (§1.7). |
| `GET /api/videos/stream` | `?library_id=&path=&download=` | Range/206 playback with the container's native MIME. `.mkv` serves as `x-matroska` — Chromium-family browsers and ExoPlayer play it; others fall back to `?download=1` (attachment). |
| `GET /api/videos/poster` | `?library_id=&path=&v=` | Cached ffmpeg-extracted poster frame (`video_posters_dir`), made by the one paced background worker (`web/backend/api/media_thumbs.py`: one job at a time, newest request first, a gap and a read budget between files, held during a voice turn). Never waits for ffmpeg: a poster not made yet answers `204` with `Cache-Control: no-store` and is queued; `/ws/state` pushes `media_thumbs.ready` `{items: [{kind: "poster", library_id, path}]}` once it is saved, naming it as it was asked for. A saved poster has its cache key as a strong `ETag` (`304` for a matching `If-None-Match`); `v` is that key (each `/list` row carries it as `v`), and with it the answer is `private, max-age=31536000, immutable`, without it `private, no-cache`. `204` with a day's cache when ffmpeg definitely can't read the file (no frame at 10 s or at 0 s); a timeout is retried later, never marked. |
| `GET /api/videos/position` | `?library_id=&path=&device_id=&person_id=` | Resume position (`{position_sec, duration_sec}`). |
| `POST /api/videos/position` | `PositionSave` | Upsert a resume row (also carries `duration_sec` + `title` for the recent strip). |
| `DELETE /api/videos/position` | `PositionClear` | Drop one resume row ("remove from recently played"). |
| `GET /api/videos/recent` | `?device_id=&person_id=&limit=` | Newest resume rows for a device, existence-checked against the current registry (rows for ejected drives / deleted files are skipped, not deleted). |

### 3.17 Images (library-image serving)

Two generic endpoints over the media-library registry, keyed by
`(library_id, rel_path)` with the same containment as the Files surface.
Both **device tier** — they serve the same libraries a paired household
client can browse in §3.13, and a phone that can list a folder should see
its thumbnails. Because an `<img src>` can't set a header, both also take
the dashboard cookie and a `?device_token=` query. The Files tab's per-row
**Open** action for images uses `/raw`; `/thumb` backs image tiles anywhere
the dashboard needs one.

Image *generation* is not a core feature — it ships as the separately
installed **Image Generation plugin** (Coders Farm,
`domovoi-plugin-imagegen`), which manages a local ComfyUI engine
(in-dashboard install + supervised process), curated model downloads,
and its own Images page/history under `/api/plugins/imagegen/…`. The
plugin declares the `imagegen` capability, which gates the apps' own
Images screen (the plugin adds no code to the apps).

| Method & path | Request | Purpose |
|---|---|---|
| `GET /api/images/thumb` | `?library_id=&path=&size=s\|m\|l\|xl&v=` | Pillow-resized WebP thumbnail from the size-bucketed cache, made by the same paced worker as the video posters (§3.16): a thumbnail not made yet answers `204` + `Cache-Control: no-store` and `media_thumbs.ready` `{items: [{kind: "thumb", library_id, path, size}]}` follows once it is saved. A saved one carries its cache key as a strong `ETag` (`304` on a match; `immutable` when `v` is that key). Thumbnails and posters are keyed by the file's canonical library-relative path (resolved and confined like every Files path, Unicode NFC, and casefolded where the disk ignores case), so every spelling of one file is one cache entry; the in-memory caches are bounded. `204` with a day's cache for a picture that can't be decoded; a read error is retried later, never marked. |
| `GET /api/images/raw` | `?library_id=&path=` | The original, inline (the Files tab's Open target) when it is a raster picture. An **SVG** is a document a browser executes, so it comes back as an attachment with `X-Content-Type-Options: nosniff` and `Content-Security-Policy: sandbox` instead of rendering on the dashboard's origin — as does anything else off the inline allowlist (§3.14 raw). |

### 3.18 Chat

**Private chats (1.5.0, V086).** A thread is private to the device that
started it unless it is shared with the household. Since V133 a chat made on
a confirmed sign-in also belongs to that person's other confirmed devices
(`follows: true`); those are its owner too. Every route below also
filters by the caller's **device key** (`X-Domovoi-Device-Key`, or a
browser's HttpOnly `domovoi-device-key` cookie; minted once by `POST
/api/devices/register`), never by a self-asserted device id
(`X-Device-Id`, a body `device_id`, `?device_id=`, `phone_id` are all
ignored here). The rule (`domovoi/chat_access.py`, docs/SECURITY_PRIVACY.md
"Private chats"):

* the owning device (and a confirmed device of the person a chat follows)
  does everything with its chats; another device, or a
  caller without a key, gets **`404 {"detail": "thread not found"}`** for
  a chat it can't see (the same body as a missing one; a child route
  answers its own missing-child 404: `draft not found`, `job not found`,
  `video job not found`, `upload not found`, `document not found`, `no such
  lookup card`), and may read and write a shared chat but not share or
  delete it (**`403 {"detail", "code": "not_yours"}`**);
* an **admin** (a live Bearer, a phone's day grant included, or the admin
  cookie on a GET; never the pre-setup grace) reads, shares and deletes
  every chat, and can't write in another device's private chat (**`403`
  `admin_read_only`**);
* a **shared screen** owns nothing: what it starts is shared;
* a caller with no key (a 1.4.x app) sees shared chats only and starts
  shared ones.

Thread JSON (the list, a create, a `PATCH`, and `thread` in `GET
.../messages`) carries `shared`, `mine` (the caller owns it), `can_write`,
`can_share`, `can_delete`, `follows` (the chat is listed wherever its
person is signed in; V133), `admin_view` (visible only because the caller
is an admin) and `owner_name` (the owning device's name, for an admin;
else `null`). A file token (`/uploads/{token}`, `/documents/{token}/…`,
`/attachments/{token}/print/…`) stays a capability for a caller with no
identity; with a key or an admin session the caller must also be able to
read a chat that names it.

Claude-desktop-style threaded text chat answered by the local Ollama
(`clients/ollama.chat_stream`). Independent of the voice pipeline's chat
mode (Letta, per-room sessions); `chat_threads.letta_agent_id` is the
parked bridge for backing a thread with a stateful agent later. A message
carrying image uploads is answered by `ollama_vision_model` (the Vision
role slot on the Models page) instead of the Q&A model. When that model is
not installed, or none is set, such a message is answered at once with the
`vision_model_missing` refusal and Ollama is never asked; when Ollama can't
be asked what is installed, the send goes ahead. A text turn sends the
thread's earlier pictures to no one: they ride along only to the vision
model, because Ollama refuses a request that hands a text-only model an
image. Each picture goes to the model upright (EXIF orientation applied)
and at most 1280 px on its long edge, from a copy kept beside the upload
(`<token>-1280.jpg` or `.png`; a picture already that small and upright
goes as it is); the upload itself, which `GET /api/chat/uploads/{token}`
serves, is unchanged. Only those five kinds are decoded, at most 40
megapixels, three at a time and off the event loop; a bigger picture is
left out of what the model gets. A call that carries pictures also sends
`think: false` (a refusal of the flag is retried once without it) and
`ollama_vision_num_ctx` as its context window. Every call opens with one
system message (`ollama.chat_system_prompt`): the model answers as Domovoi
(the `bot_name` setting), this household's assistant, with the profile of
the thread's person (`chat_threads.person_id`) when the thread has one. A
call that may carry pictures adds how to read them (describe, read any text,
a picture of the Domovoi name or cat logo is a picture of itself) and keeps
the vision model's own Modelfile `SYSTEM` (from `/api/show`), and its
history is cut to fit the vision window, less the system message and room
for the reply: the message being answered always goes, older
messages lose their pictures first (about 1,200 tokens each) and then
drop out, oldest first. Every call also asks for at most
`ollama_chat_num_predict` tokens (2048; 0 = no cap; with a cap, that much of
the vision window is what is kept for the reply). A reply stopped there
(`done_reason` `length`) ends with `…` and a short italic note, in the
stream and in the kept row alike; it is not an error. Mutations fire the
`chat.changed` WS event, which carries no content (`{changed}`, an opaque
digest): a client reads its thread list again.

Titles (V034): a thread's first message, typed or spoken, titles it with its
first five words ("…" when there were more). Once a reply has finished, the
chat model (`ollama_model`) writes a title of at most five words in the
background, once per thread; the reply never waits for it, and the next
message to the thread stops it (it runs again after that reply). It never
writes over a name a person set (`PATCH` with a `title`: the thread's
`title_by_user`), and doesn't run while the household's AI features are off;
a title the model can't give (an error, nothing usable) leaves the first
words. Threads from before V034 keep the titles they had. Title jobs run one
at a time, from one queue; any message, try again or app voice turn stops the
one running (it is written after that reply). A thread whose title was given
on purpose is never retitled: `title_generated` already true (whoever makes a
thread with a deliberate title sets it, as the help desk does for its "Help: …"
threads), or a title starting `Help:`. Titles lose control and format
characters (bidi overrides, zero-width marks), as do names given with `PATCH`.
Limit: a satellite's voice turn goes to the core directly, so it doesn't stop
a title job; at most one short title (16 tokens) can share the model with it.

Reads are **Device read** — the thread list (titles and snippets are message
text), a thread's transcript and the images sent into it are the household's
conversation, for paired devices only; an image's `<img src>` carries the
token as `?device_token=`. The model picker (`/models`) stays **Open**. Every
write — creating, renaming or deleting a thread, sending a message, staging an
upload — is **Device** tier.

**Drafts** (`web/backend/api/chat_drafts.py`, V039). A
message asking for a resume, a cover letter or a letter ("write a cover
letter for the warehouse job at Acme") is a draft turn: the model writes
markdown in the kind's skeleton (`domovoi/drafts`), it streams as `delta`
events after a `status` event `{state: "drafting", action}`, and the `done`
row is the draft card: `content` is one line ("First draft of your cover
letter: 245 words.", "Version 2: cut 120 words (380 → 260)."), and `draft`
is `{id, version, kind, title, template, words, action, change, parts,
based_on, newer}` (`action` `create`, `revise` or `print`; `parts` when a
long version was revised section by section; `based_on` the version a
revision was written from, and `newer` the version that came in while it
was written, when one did: both are kept, and the reply line says so). In
a thread with a draft, a message is a revision only when it clearly means
the draft: it names it ("make the letter shorter"), edits "it"/"this"
("make it more formal", "rewrite it"), or, right after the reply that
wrote or revised it, is an edit-only instruction ("shorter"); anything
else is an ordinary message. `SendBody.revise_draft` (a draft id in this
thread, `404` otherwise; the card's Revise box) makes the message a
revision of that draft whatever it says. A revision makes the next version
from the latest one alone (the only text the model sees), and "print it" answers with the
print card (`action: print`) and no model asked. Every version is kept in
`chat_drafts` / `chat_draft_versions`; only a saved version becomes a file,
in Documents → From Chat. The drafts go with their thread. A draft row is
not `retryable`. A phone chat said into the chat mic ("print it", "print the
letter") prints the thread's latest version after the usual spoken
confirmation.

**Documents** (`web/backend/api/chat_documents.py`, V036).
A PDF, Word (.docx), OpenDocument (.odt), Excel (.xlsx), CSV, text or
markdown file staged with `POST /api/chat/documents` is kept under
`~/.domovoi/chat_uploads/documents/<token><ext>`, read once in a short-lived
worker process (`domovoi/doc_extract`: a 120 s time limit, a memory and CPU
cap, zip-bomb and size checks, an XML parser that refuses DOCTYPEs and
entities, no network), and its text cached beside it as
`<token>-parts.json`: an ordered list of parts, each with the label an
answer cites (`p. 7`, `Section: Deposit`, `Section: Deposit (para 3)`,
`para 14`, `Sheet Budget, rows 2-41`, `Sheet Budget, column totals`,
`page header`, `footnotes`). A user row that attached documents carries
`documents: [{token, name, kind, pages, words, parts, scanned_pages,
garbled_pages, summary, notes, size}]`; the text itself is never in the
transcript. A thread with documents is answered from them (find, then
answer; `domovoi/doc_qa`), unless the message carries pictures: an
attachment with no words gets `I've read lease.pdf (30 pages). Ask me
anything about it.`; a question gets the best passages (BM25, at most 4
and about 1,200 tokens, the previous question's words added for a
follow-up) in a marked block of data after the rules, and the reply is
checked before it is kept — citations of a passage the app didn't give are
taken out, quotes must match their passage, and a reply saying the
passages don't answer becomes exactly `I couldn't find that in the
document.`; when no passage matches, that sentence is the reply and the
model is never asked. "Summarize" (and "overview", "key points", "tl;dr")
reads a document of up to 10,000 characters whole; a longer one is read in
parts by a **job** (below). The reply
row carries `doc: {mode: "question" | "summary" | "attached", found,
sources: [{token, name, label, page, text, match, cited}], notes: [{code,
text}]}` (`sources` are the passages given, best first; `cited` the ones
the checked reply names) and `stats.model_role` `documents`. A document turn streams no model text: an `event: status` `{state: "checking"}` comes first, then the checked reply as one `delta`. The passages sit between per-prompt random markers and document text can't write a label or a marker; the check is by label only (a fact cited to a passage that was given but doesn't hold it is a known limit). A document keeps at most 4,000,000 characters of text (a note says what was read), a sheet at most 256 columns and 200,000 cells, and a staged document no message took is removed after an hour. Deleting the
thread deletes its documents' files when no other thread refers to them.
While the household's AI features are off (the AI-optional switch, where
the server has it) the routes that feed a chat refuse with `409`; reading
text for a phone (`/documents/extract`) asks no model and stays open.

**Long documents** (`web/backend/api/chat_doc_jobs.py`, V038). A summary
of documents longer than one pass is a map/reduce **job**: the documents
are cut into parts of about 3,500 tokens (14,000 characters, never across
documents; a bigger part is sliced), each part gets "the main points of this
part, at most 8 bullets, each with its label" (its notes keep only labels of
passages in that part, and a line whose every label was made up goes), and
the notes are combined into the summary (in groups first when they don't
fit one pass), whose labels are checked against every part. A summary of a
document that fits one part is one call. The send's SSE stream then
carries `event: job` (the job's view), `event: progress` whenever the view
changes (and the time left at least every 2 s), and, when the job ends,
the checked reply as one `delta`, `error` if it failed, and `done` with the
persisted row. The job does not depend on the stream: a reader who leaves
loses nothing, and the job writes the reply itself. A job's **view** is
`{id, state, waiting_for_voice, part, parts, read, eta_s, estimate_s, line,
private, thread_id, question, covers, elapsed_s, result?, error?}`:
`state` `running`, `reducing` (writing the summary), `stopped`, `failed`,
`done`, or `interrupted` (a restart took its runner: `line` "this summary
was interrupted — carry on?", or `state` `stopped` with `line` "stopped (AI
is off)" while AI features are off; nothing restarts it but **resume**); `line` the progress in words (`reading part 3 of 8 · about 1
min left`, `waiting for a voice question to finish · part 4 of 8 next`,
`writing the summary · …`); `estimate_s` the whole job's time when it
started and `eta_s` the time left (null until something was measured);
`covers` what the parts read cover (`pages 1-9`, `the first 3 of 8
parts`); `result` `{content, doc, message?}` once it ended (a failed
private job carries `error` and no `result`). A part's notes keep only lines
citing a passage of that part; the summary keeps only lines citing a page
some part's notes cited (a line with no label, a page no note cited and a
made-up page all go); a part with nothing cited adds nothing and the note
`nothing_cited` names it; nothing cited anywhere gives a sentence saying
so. The reply's
`doc` adds `job: {id, state, parts, read, estimate_s, wall_s}` and the note
`read_in_parts` ("Read in 8 parts. Points that span parts may be
missed."); its `sources` are only the cited parts. Each part's notes are
saved as it finishes (`chat_doc_jobs.notes`); **stop** keeps them, and the
reply is "Summary of pages 1-9 (stopped)" over the notes so far (note
`stopped`; no model call), and **resume** ("carry on") reads only the rest
and writes the whole summary as a new reply. A job the web process lost (a
restart) reads as `interrupted` and carries on only when resumed, with the
model its message named. One live job per thread: another summary request
there follows it (the same stream); at most 2 jobs read at once in the house
(`MAX_RUNNING`, phones' private jobs included): a home-server chat gets a
reply saying so, a phone's job `429 busy`. Before every model call (each
part and each combine step) a job asks the core `GET /v1/voice/activity`
and waits while a voice turn is being answered (`waiting_for_voice`; a core
that can't be asked counts as not busy, and it waits at most 180 s), so a
voice turn waits at most for the call already running: seconds on a GPU,
about a minute per part on a CPU-only box; parts of different jobs take
turns. AI features turned off
stop a job at its next part (note `ai_off`, the notes kept) and refuse a new
one or a carry on with `409`. **Time estimates** come from measured speeds:
the QA model's last 50 replies' `prompt_tokens`/`prompt_ms` (prompts of 400
tokens or more preferred) and `output_tokens`/`generate_ms` in `stats`,
with `prompt_chars` where a job recorded it (characters per token); during
a job the time left comes from its own parts. A finished job's row is
deleted (the reply has it); a deleted thread stops its jobs.

**A phone's private job** ("Use home server" from a phone chat): the phone sends the file and the request; the file is read in
the capped worker and deleted as soon as it has been read, the text lives
only in the web process's memory (the text goes when the job ends), nothing
is written to the database, and the job and its summary are forgotten when
the phone deletes it, 24 hours after it began, 10 minutes after a phone last
watched it, or at a restart; a sweep runs every 2 minutes, and a GET of an
expired job is `404`. A leftover upload folder, a read's temporary folder
and a half-written parts file are removed by the sweep and at boot.

**Videos** (1.4.0, `web/backend/api/chat_videos.py`, `domovoi/chat_video/`,
V064). One video a message: MP4, MOV or WebM (H.264, HEVC, VP8, VP9 or AV1),
at most **3 minutes** and **2 GiB** (three minutes of 4K at 60 fps from a
phone is about 1.9 GB). `POST /api/chat/videos?name=` takes the file as the
request body (no multipart), streams it to
`~/.domovoi/chat_uploads/videos/<token><ext>`, and checks it with ffprobe
before accepting it; a staged video no message took goes after an hour. A
send with `videos: [{token}]` queues a job (`chat_video_jobs`) and answers
at once, with no model asked ("I'm watching party.mp4 (2:31) now. It should
take about 6 minutes. You can keep chatting meanwhile. …"; the row's
`stats.model_role` is `video`). The **core** runs the jobs
(`domovoi/chat_video/runner.py`), one at a time in the house: pass 0 finds
scene changes (key frames only) and where someone may be speaking; pass 1
transcribes the speech in pieces of at most 9 s with the server's speech
model; pass 2 describes at most 12 frames (scene changes, near-duplicates
dropped) through the chat's vision model (`ollama_vision_model`); then the
chat model writes a short summary, and answers the question sent with the
video, if any. Each piece is saved as it finishes; a restart carries on from
the last saved step (a job started more than 3 times fails with
`video_interrupted`). **Voice first:** the job holds off from a room's wake
word until the reply has been spoken (plus 2 s), a frame being described when
a turn starts is cancelled and asked again after it, and an ffmpeg pass is
suspended during a turn. When the job ends, however it ends, the video and
every frame grab are deleted; the transcript, the frame descriptions and the
summary stay with the chat, and go when the chat is deleted. The core writes
the summary (and the answer) into the chat as assistant rows with
`stats.model_role: video` and `stats.video_job`; a failed job writes
"I couldn't finish watching party.mp4. <reason>" with `error` and
`stats.error_code` (`video_missing`, `video_interrupted`, `video_failed`,
`video_unreadable`, `vision_model_missing`, `model_missing`,
`model_unreachable`, `ai-off`). Later questions in the chat are answered from
the saved text, the frames always worded as what they "might show". A job's
view: `{id, thread_id, message_id, name, question, duration_s, size, state:
queued|running|done|failed|cancelled, stage: scan|transcribe|frames|combine,
line, waiting_for_voice, estimate_s, eta_s, progress: {pieces_done, pieces,
frames_done, frames}, summary, notes, error, error_code, cancel_requested,
created_at, finished_at}`; `line` is what the attachment shows ("Watching
your video… about 4 minutes left", "… paused while someone talks to
Domovoi", "Waiting to start…", "Watched", "Stopped", "Couldn't watch it").
Progress also fires `chat_video_changed` NOTIFY → the `chat.video.changed` WS
event. `GET /api/chat/models` adds `video: {available, reason, max_seconds,
max_mb, accept, extensions}`: `available` is false with AI features off
(`reason: ai-off`), no ffmpeg on the server (`no-ffmpeg`), or the vision
model known not to be installed (`no-vision-model`, 1.5.0), and then
clients offer no video control at all.

**Photos and videos in a chat** (1.5.0, media understanding slice 6;
`web/backend/api/chat_media.py`, `domovoi/media_understanding/ask.py`).
A message that asks for them in so many words ("show me photos of the beach
from last summer", "find the video where we sang happy birthday", "do we
have any pictures from Christmas") is answered by the app with no model
asked; a text turn that mentions photos or videos also tells the model it
may reply with only `FIND_MEDIA: <words>`, which the app runs instead of
showing (held back like `LOOK_UP`). The reply says the count, what they
might show, when, and where they are ("They're on the Photos page." for
photos, "the Videos page" for videos, "the Photos and Videos pages" for
both); or, honestly, "Photo
understanding is off; an admin can turn it on in Settings." (switch off),
"I haven't looked through your photos yet." (nothing of that kind
analysed). The row's `stats.model_role` is `media` (not retryable) and
`stats.media`, also read out as the message's `media`, is `{state:
off|empty|people_refused|none|found, query: {words, kind, when}, person,
count, more, items: [{id, kind, name, library_id, path, thumb, taken_at,
date_from, might_show, tags, text, at_s}]}` (at most 12 items; `count` up
to 100, `more` past it). `thumb` is `/api/images/thumb?…&size=m` for a
photo and `/api/videos/poster?…` for a video; `at_s` is a video's best
moment when known. `might_show`, `tags` and `text` (≤ 300 characters) are
untrusted text from a model or OCR: draw them as text, never HTML, and a
caption as "Might show: …". A person's name is a filter only with
"Recognize faces" on, for a person with confirmed faces; a device marked as
a shared screen gets "Photos of people aren't shown on a shared screen." and
no items. A later text turn in the chat gives the model the latest results
inside a fenced block with a per-call code (as chat video does) and is not
told about `LOOK_UP` / `READ_PAGE`.

| Method & path | Request | Purpose |
|---|---|---|
| `GET /api/chat/threads` | `?archived=`, `?q=`, `?scope=mine\|all` | Thread list, newest first, with message counts, last snippet, `archived`, `title_by_user` and the access fields above. `scope=mine` (the default, for everyone): this device's chats and the shared ones; `scope=all`: every chat in the house, for an admin only (`403` `admin_required` otherwise). `q` and `archived` work within the scope, and a search never matches or quotes a chat the caller can't see. Without `q` it lists the threads that aren't archived (`archived=true`: the archived ones). `q` (at most 200 characters) searches: the threads whose title or any message contains it, case ignored and literally (`%` and `_` are characters), archived ones too unless `archived` says which, at most 100, each with `match_snippet` (the words around the first match in a message, or `null` when only the title matched). The answer also carries `ai_off` (bool: the household's AI switch is off) and `ai_off_notice` (the line "AI is off on this house, so I can only do house commands, like timers, music and announcements." while AI is off, else `null`): the apps show that line at the top of every chat while `ai_off` is true, as the dashboard does. |
| `POST /api/chat/threads` | `{"title"?, "shared"?}` | New thread, answered as the list gives it. A title given here counts as the person's (`title_by_user`); without one, the first message titles it. `shared` defaults to `false` (private to this device) for a caller with a device key and `true` for one without; a shared screen's chats are always shared. `409` with a `code`: `device_key_missing` (`shared: false` without a key: register again), `shared_screen` (`shared: false` on a shared screen). |
| `PATCH /api/chat/threads/{id}` | `{"title"?, "archived"?, "internet_allowed"?, "shared"?}` | Rename (`title`, which becomes the person's: the model's title job never writes over it; a blank one is `400`), archive (`archived`), the internet chip, and **Share with household** (`shared`: the owning device or an admin; `403` `not_yours` for anyone else who can see it; `409` `shared_screen` to unshare a shared screen's chat). Answers `{ok: true, …the thread}`. Sharing fires `chat_changed` (`thread-shared` / `thread-unshared`); a send that started before the switch finishes and is saved (the switch waits on the thread's row lock), and any request after it from a device that can no longer see the chat is a `404`. |
| `DELETE /api/chat/threads/{id}` | — | The owning device or an admin (`403` `not_yours` on a shared chat that isn't yours, `404` when the caller can't see it). Delete thread + messages; unreferenced upload files (and the model's copies of them) are removed, and its videos' kept text (transcripts, frame descriptions, summaries) with any video file a job still had. |
| `GET /api/chat/threads/{id}/messages` | — | Full transcript, and `jobs`: the thread's long-document jobs (running, stopped, failed) as views, and `videos`: the thread's video jobs as views (each with the `message_id` it was sent with). Each message: `id, role, content, images, model, error, created_at`, plus `stats` (replies), `device_name` (the sender's install, looked up at read time) and `mine` (since 1.5.0: true when the row was sent with the id the caller names in its own `X-Device-Id` header; false everywhere without one — the read never returns the sender's `device_id`), and `source` (`typed`, or `voice` for both rows of a turn spoken into the app's chat mic). A voice user row also carries `speaker_person_id`, `speaker_name` (looked up at read time; null once the person is forgotten), `speaker_confidence` (the voice match score) and `speaker_confident` (the score clears the bar voice identification learns from; the app draws a softer marker below it). Every row carries `retryable`: whether "try again" may replace it (only ever true for an assistant row). Also `ai_off` and `ai_off_notice`, as the thread list gives them. |
| `POST /api/chat/threads/{id}/messages` | `SendBody` | Persist the user turn and stream the reply as **SSE** (`delta` events per chunk, one final `done` with the persisted row, `error` `{detail, code, model}` when there is no reply or it broke off — see the codes below). **House commands** (1.5.0): after the memory step, house facts, the owner joke, drafts and print and the photo search, a typed message that is a house command (a router fast path, a reply to a question the house asked in the last reply, or, while the core answers, one the router would hand its tool model) goes to the core's `POST /v1/phone/text` (§2.1, fast paths only, `plays_here: false`) with the caller's credentials, after a `status` event `{state: "house_command"}`: a reply to a question the house asked in the last reply, a core fast path the chat doesn't answer itself, or, while the core answers, anything else (a plugin's fast path only the core knows). Never in a thread with documents, videos or photo results, a help thread, or for a lookup. The core's reply row (`stats.model_role: "action"`, not retryable) is the `done` event and no model is asked. When no fast tier takes it, the chat answers as before, with no model call at the core. When the core is down, not set up, busy or refuses a fast-path command or a follow-up, the reply is a fixed line ("I can't do that from chat yet. …", `stats.error_code` `core_unreachable` / `core_not_set_up` / `core_busy` / `core_refused`), never the model's, written only while the message has no reply. When the core is too slow, nothing is written: the stream ends with `error` `{code: "core_timeout", detail: "Still working on that. The answer will appear here."}` and the core's reply shows when it lands; a chat deleted meanwhile ends with `error` `thread_not_found`. Messages over 400 characters or of more than one line never go to the router. **AI off** (`ai_features`): the memory step, house facts, the owner joke, "print it", the photo search and the house command hop still run (the hop before the reply starts); a message only the chat model could answer, or one with pictures, documents, a video or `revise_draft`, answers `409` with `X-Domovoi-Refusal: ai-off` and `detail` "AI is off on this house, so I can only do house commands, like timers, music and announcements.", and nothing of it is kept (the user row and the title it gave a new thread are taken back). A new chat's first reply with AI off (a house command's, the core's fixed line, or the house's own: memory, house facts, the owner joke, the photo search) starts with that same sentence as its own first line, then a blank line, then the reply; it is stored in the row (`content`, and `stats.ai_off_notice: true`), so the `delta` and `done` events, a later read and away chat all carry it. Once a thread: only the thread's first reply, never a later one, and not in a thread that had replies before AI was turned off. A reply the core writes after a `core_timeout` doesn't get it. `SendBody.device_id` (optional) records the sending install; self-asserted, and kept only when it is a well-formed device id (anything else is stored as none). A message with pictures that asks what a letter says or what to do about it ("what does this letter say?", "how much do I owe?", "¿qué dice esta carta?") is a **letter turn**: `status` events `reading_letter` (`{photo, photos}`) and `checking_letter`; the vision model says per photo whether it is printed or handwritten (a handwritten one gets the `handwriting` heads-up card first, once a thread), transcribes each photo on its own, then the chat model explains it in words only (a sentence of its that names a figure is left out, note `letter_dropped`) and picks, by number, which of the letter's date and amount sentences matter; the reply quotes every one of those sentences verbatim, figure in bold, under its photo, and references only as the letter's own tokens; a line addressed to an AI assistant is left out of the quotes and named (`letter_injection`). The reply's `doc` is `{mode: "letter", sources: [{label: "photo 1", text: <the transcript>}], notes, letter: {dates: [{photo, sentence, figures, label}], amounts: [...], references: [[photo, label, number]], dropped, shaped, injection, kind, photos}}`; `stats.model_role: "letter"` (not retryable). |
| `POST /api/chat/threads/{id}/retry` | — | "Try again": a new reply to the thread's last question, streamed as **SSE** like a send, in place of the reply it got. The model doesn't see the reply being replaced. Once the new reply is complete, the old row is deleted and the new one written in one transaction, and the `done` event says so with `replaces` (the old row's id); if the old row is already gone (another try again replaced it), nothing is written and the stream ends with an `error` event, code `already_retried`. A retry that fails writes nothing: the stream ends with its `error` event and a `done` carrying the kept reply (`kept: true`), and it can be tried again. Only the chat model's reply to a typed message can be tried again (a message row's `retryable`; `stats.model_role` `chat`, `vision` or `override`, or none on a typed row from before V017). `409` with a `code`: `nothing_to_retry` (the thread doesn't end with a reply to a question), `not_retryable` (a spoken turn's reply, which may have set a timer, or another writer's, such as the help desk's `model_role: "help"`), `already_retried` (a try again on it is already streaming); `404` unknown thread. |
| `POST /api/chat/threads/{id}/lookups/{message_id}` | `{"decision": "once" \| "chat" \| "no", "device_id"?}` | The person's answer to a permission card: an assistant row whose `stats.lookup_card` is `{kind: search\|page, query, destination, state: pending}` (a send writes one, with an `event: lookup_permission` before `done`, when a lookup would leave the house and neither the chat's `internet_allowed` nor the household's `LOOKUP_ALWAYS_ALLOW` lets it go). `once` and `chat` look it up through the core's `POST /v1/phone/lookup` and stream the answer like a send (`delta`, `replace` when the reply became the honest line, `done`, `error`); `chat` also sets the thread's `internet_allowed`; `no` answers without looking (the model is told it didn't). The answer's row carries `stats.lookup` `{kind, query, internet_used, sources: [{title, url, site, source_name, source_class, licence}], notice, covered, model_asked}`, and its text ends with the sources line written by the server (Wikipedia's with "CC BY-SA 4.0 · summarised"); the thread's `used_internet` is set when anything left the house. Under `never` the answer says so and nothing is sent. `404` no such card, `409` a card already answered, `409` ai-off. |
| `POST /api/chat/lookup` | `{"query"?, "url"?, "internet"?, "limit"?}` | The app's phone chats at home: forwarded with the caller's credentials to the core's `POST /v1/phone/lookup` (§2.1), its answer and refusal (with `X-Domovoi-Refusal`) as given. Device tier; stores nothing. `502` / `504` when the core can't be reached or took too long. |
| `GET /api/chat/internet` | — | The conversation header's chip: `{internet: "always"\|"sometimes"\|"never"\|"", always_allow, lookups}`. Device read. |
| `GET /api/chat/lookup-sources` | — | Proxy of the core's `GET /v1/lookup/sources` (Settings → Chat & AI → Search). Device read. |
| `POST /api/chat/threads/{id}/heads-up` | `{message_id, option, heads_up?}` | The pick on a heads-up card (Device, AI features on). A reply that is a card has `doc.mode: "heads_up"` and `doc.heads_up: {kind, text, options: [{id, label}], never_label, note, op, chosen}`, with no model asked (`stats.model_role: "heads_up"`, not retryable). The pick is kept on the card (`chosen`) and the question before it answered that way, streamed as **SSE** like a send: `try_anyway` / `go_ahead` / `send_anyway` as it would have been (with a note saying what it means), `calculate` the model only lists the numbers with their pages and the app reads each strictly and works it out (`doc.calc`, notes `calc_worked`, `calc_only_found`, `calc_repeated`), or refuses the whole calculation naming the number it can't read or find on its page (note `calc_unsure`); `choose_another` answers nothing (`{chosen, message_id}`). `409` with a `code`: `not_a_card`, `already_answered`, `stale` (a newer message followed the card), `bad_option`; `404` unknown thread or message. Cards come from the measured weak spots (`domovoi/doc_qa/chat-weak-spots.json`), never the model: a whole-document rewrite, an exact sum over the document, a long summary that will take a while here (its measured estimate), a document in an untested language, a blurry picture asked to be read. Each kind shows once per thread. A send's `heads_up: {off, skip: [kind]}` is the device's own switch and "don't warn me" kinds; silenced, an exact sum and scanned pages become a one-line note (`heads_up_calc`, `heads_up_scanned`). |
| `POST /api/chat/threads/{id}/voice` | multipart `audio`, `phone_id`, `player?`, `speak?` | A push-to-talk turn from the app's chat mic, answered into this thread: forwarded with the caller's credentials to the core's `POST /v1/phone/voice` (§2.1), whose answer or refusal comes back as it was given. `413` over 30 s of audio, `502` (`core_unreachable`) when the core isn't answering, `504` (`core_timeout`) after 180 s. |
| `POST /api/chat/uploads` | multipart `file` | Stage an image (20 MB cap) → `{token, name}`. It must really be a JPEG, PNG, GIF, WebP or BMP (`415` otherwise, whatever its name) of at most 40 megapixels (`413`), read from its header. A refusal is `{detail, code, ...}`: `detail` is a plain sentence to show, `code` a stable one to word it by — `415 unsupported_format` with `format` naming what the bytes are when they show a camera format (`"HEIC"`, `"HEIF"`, `"AVIF"`, `"JPEG XL"`, `"TIFF"`; read from the magic bytes, nothing decoded) or `null`; `413 too_many_pixels` with `max_megapixels`; `413 file_too_large` with `max_mb`. (A body past the transport cap gets the body guard's bare `413` with no `code`.) The Android app converts what the server can't read (HEIC and the like, or a photo over the limits) to a JPEG of at most 2560 px on its long edge before it uploads, and the dashboard words the refusal (a HEIC photo: send it from the app, or save it as a JPEG). |
| `GET /api/chat/uploads/{token}` | — | Serve a chat image inline. |
| `POST /api/chat/documents` | multipart `file` | Stage a document for a message (Device, AI features on; 100 MB) → `{token, name, kind, pages, words, parts, scanned_pages, garbled_pages, summary, notes, size}`. `kind` is `pdf`, `docx`, `odt`, `xlsx`, `csv`, `txt` or `md`; `pages` is a PDF's (else null); `summary` the one-line marker (`lease.pdf · 30 pages · about 9,800 words`); `notes` `[{code, text}]` with `code` `scanned_pages` (pages that are pictures of text, not searched), `garbled_pages` (text the file stores scrambled), `formulas_without_value`, `long_document`. A refusal is `{detail, code}`, `detail` the sentence to show: `415 old_format` (.doc, .rtf, .xls, .ods, .pages: what to save it as) or `415 unsupported_format`; `413 file_too_large` with `max_mb`; `422 unreadable` (damaged, a zip bomb, XML entities, encrypted, a password-protected PDF, a scan with no text, a file that isn't what its name says, a read that took too long); `409` with AI features off. Then send `documents: [{token}]` (at most 4) in `SendBody`; `content` may be empty when documents go with it. |
| `POST /api/chat/documents/extract` | multipart `file` | Read a document's text for a phone that can't read a PDF itself (Device; works with AI features off; nothing is kept: the file is read in a temporary folder that is removed before the answer) → `{kind, pages, parts: [{label, page, text, head}], scanned_pages, garbled_pages, words, chars, notes}`. Refusals as above. |
| `GET /api/chat/documents/{token}/parts` | — | Device read. `{meta, parts: [{label, page, text, head}]}`: the text a citation points at (the app's page sheet). `404` unknown token. |
| `GET /api/chat/documents/{token}/file` | — | Device read (`?device_token=` allowed). The original file: a PDF inline (`application/pdf`; the dashboard opens it at `#page=N`), any other kind as a download; `nosniff`, and a sandbox CSP on anything not shown inline. |
| `GET /api/chat/threads/{id}/documents` | — | Device read. `{documents: [...]}`: the thread's documents in the order attached. `404` unknown thread. |
| `POST /api/chat/threads/from-document` | `{rel_path}` | "Ask about this document" (Device, AI features on): a new thread `About <name>` about a file in the Documents library (`rel_path` relative to `documents_dir`, read through the Documents routes' containment and secret-name checks; `400` outside it, `404` missing or secret-shaped), copied into the chat's uploads and read, with the attachment and its reply already in it → `{thread, document}`. Refusals as for `/documents`. |
| `GET /api/chat/threads/{id}/drafts` | — | Device read. `{drafts: [{id, thread_id, kind, template, title, format, kind_label, version, words, first_lines, source, created_at, updated_at}]}`: the thread's drafts, each with its latest version. `404` unknown thread. |
| `GET /api/chat/drafts` | `?limit=` (≤ 200) | Device read. Every chat's drafts, newest first, each with its thread's `thread_title` (the Chat page lists them while AI features are off, so a draft can still be saved). |
| `GET /api/chat/drafts/{id}` | — | Device read. `{draft, versions: [{version, body, display, instruction, author, source, model, saved, words, changes, based_on, mine, device_name, person_id, created_at}], templates: [{id, label}], formats}`, oldest version first. `body` is the markdown; `display` the plain text the changes view shows; `changes` `[[op, text], …]` against the version before (`=` kept, `+` added, `-` removed; `null` for v1); `source` `first`, `revision` (with its `instruction`) or `edited` (`author: person`); `mine` (since 1.5.0) true when the version was made with the id the caller names in its own `X-Device-Id` header (false everywhere without one: "edited by you"), `device_name` the install that made it ("edited on <name>"); the read never returns the version's `device_id`; `saved` `[{format, rel_path, check: {ok, line, read, expected}, template, at}]`. `draft.format` is the kind's default save format (`docx` for a resume or cover letter, `pdf` for a letter). `404` unknown draft. |
| `POST /api/chat/drafts/{id}/versions` | `{text, base_version, device_id?}` | A hand edit (characters XML can't hold are dropped), saved as the next version "edited by you" (Device; works with AI features off) → `{version: {…, change}}` (`change` the one line of what changed), or `{version, unchanged: true}` when the text is the latest version's. `409 {detail, code: "stale_version", latest}` when a newer version was written after `base_version` (two edits at once: one is saved, the other gets the `409`); `422` for a text with no words. |
| `POST /api/chat/drafts/{id}/save` | `{version?, format?, template?, device_id?}` | Save a version (default the latest) as `docx` or `pdf` (default the kind's) into Documents → **From Chat** (made when missing), through the Documents write policy (the per-device block, `403`) and the secret-name filter; a taken name gets ` (1)`. Then the ATS self-check reads the saved file back (a PDF's text layer, a .docx's paragraph XML) and compares it word for word with the draft → `{rel_path, name, format, version, check: {ok, line, read, expected}, library_id: "core:documents"}`; `line` is `text readable · single column` when it matches, else says where it differs. Device; works with AI features off. `template` another template of the same kind (`422` otherwise). |
| `GET /api/chat/drafts/{id}/export` | `?version=&format=&template=` | Device read (`?device_token=` allowed). The version as a file to download (`Content-Disposition: attachment`, `nosniff`); nothing is kept on the server. |
| `POST /api/chat/drafts/{id}/print/preview` | `{version?, template?, printer_id?, options}` | The print preview of a version's PDF, the same answer as `POST /api/print/preview` (Device). |
| `POST /api/chat/drafts/{id}/print/jobs` | `{version?, template?, printer_id?, options}` | Print a version's PDF on the home's printer, the same answer as `POST /api/print/jobs` (Device, `202`). The dashboard and the app call it from their Print dialog, after its preview; a chat's "print it" only offers that dialog. |
| `GET /api/chat/doc-jobs/speed` | `?chars=` | Device read. This server's measured speed for documents and, with `chars`, the time a summary of that many characters would take here → `{ai, model, speed: {prefill_tps, decode_tps, chars_per_token, samples} \| null, chunk_tokens, parts, estimate_s}` (`null` until measured). What a phone compares with its own time before it offers "Use home server"; `ai: false` when the household turned AI features off. |
| `POST /api/chat/doc-jobs` | multipart `file`, `question` | A phone's private summary job (Device, AI features on): **SSE** `job`, `progress`, `done` (the view, with `result: {content, doc}`), `error` first if it failed. Refusals as for `/documents`, and `429 busy` with 2 jobs reading in the house. |
| `GET /api/chat/doc-jobs/{id}` | — | Device read. A job's view (a private one's, with its `result`, until it is deleted). `404` unknown. |
| `GET /api/chat/doc-jobs/{id}/events` | — | Device read. The job's progress as SSE from now on (`job` first, then as above): coming back to a job. |
| `POST /api/chat/doc-jobs/{id}/stop` | — | Device. Stop: the part being read is abandoned, the notes kept; the reply is the summary of what was read. Answers the view. |
| `POST /api/chat/doc-jobs/{id}/resume` | — | Device, AI features on. Carry on a stopped, failed or interrupted thread job (`429 busy` with 2 reading): only the parts not read, then the whole summary as a new reply. `409 private` for a phone's job (its document is gone), `409 not_stopped`. |
| `POST /api/chat/videos` | `?name=`; body: the video file | Stage a video for a message (Device, AI features on) → `{token, name, duration_s, size, width, height, has_audio, estimate_s, estimate_text}`. Refusals `{detail, code}`: `413 video_too_large` (`max_mb`; also on a declared `Content-Length` before anything is read), `415 video_unsupported` (not MP4/MOV/WebM, or a codec phones don't record), `422 video_too_long` (`duration_s`, `max_seconds`; `detail` starts "Videos up to 3 minutes can be attached."), `422 video_unreadable`, `503 video_no_tools` (no ffmpeg), `507 video_no_room` (the disk is short of space, checked again as the body streams, chunked or not; or the server already holds as many videos as it takes: 6 GiB in all, or 6 staged and not sent; `detail` says which), `409` ai-off. `415 video_unsupported` also covers a picture larger than 8K (7680 x 4320 either way up, no side over 8192, any picture stream in the file). Then send `videos: [{token}]` (at most 1) in `SendBody`; `content` may be empty, and words sent with it are the question answered when it has been watched. |
| `GET /api/chat/video-jobs/{id}` | — | Device read. One video job's view (above). Poll while `state` is `queued` or `running` (the dashboard polls every 3 s). `404` unknown. |
| `GET /api/chat/video-jobs/{id}/results` | — | Device read. `{job, summary, transcript: [{start_s, end_s, text}], frames: [{at_s, might_show}]}`: what was kept. `might_show` is a small model's guess, never to be shown as fact. |
| `POST /api/chat/video-jobs/{id}/cancel` | — | Device (works with AI features off). Stop: a queued job ends at once (`state: cancelled`), a running one within about a second (`cancel_requested: true`, `line: "Stopping…"` until then); the video, its frames and anything understood so far are deleted. Answers the view. |
| `DELETE /api/chat/doc-jobs/{id}` | — | Device. A phone took its private job's summary: the job and its text go. `404` for anything else. |
| `POST /api/chat/letters/read` | multipart `file` (at most **8 MB**), `stop_if_handwritten` (default `true`) | A phone chat's letter photo, read by the home server for a phone whose GPU can't run the photo model (Device, AI features on, `409` ai-off otherwise) → `{blur, kind, text, stopped, seconds}`: `blur` the variance of the Laplacian of the grey picture at 384 px (low is blurry; the phone shows the blurry card itself), `kind` `"printed"`, `"handwritten"` or `null` (the vision model's one word), `text` the transcript. With `stop_if_handwritten` a handwritten photo answers `stopped: true` with no text, so the phone can show the handwriting card first and ask again with `false`. The caller is checked before the body is read; the body is read into memory, never spooled to disk, and **nothing is kept**: the photo is never written, and the explanation is written on the phone. One read per phone at a time (keyed on the phone's `X-Device-Id` header) and two in the house (`429 busy`, a plain `detail`); a voice turn in a room goes first. `413 file_too_large` (`{detail, code, max_mb: 8}`, also from the transport guard) / `too_many_pixels`, `415 unsupported_format`, `503 vision_model_missing` / `read_failed`. |
| `GET /api/chat/letters/ready` | — | Device read. Whether this server can read a phone's letter photo now: `{ai, vision, max_mb}` (`vision`: its picture model is installed; `null` when Ollama couldn't be asked; with AI features off, `ai` and `vision` are both false and Ollama isn't asked). The phone offers "a letter for the home server" only when `ai` and `vision` are both true. |
| `GET /api/chat/models` | Open | `{installed, default_model, vision_model, vision_installed}`: the installed Ollama models and the configured defaults. `vision_installed` is `false` when a picture would be refused (the vision model isn't installed, or none is set), `null` when Ollama couldn't be asked; the clients explain the first before a picture is attached. |

A reply's `stats` (V017) is an object whose keys are all optional:
`prompt_tokens`, `output_tokens`, `tokens_per_sec`; `total_ms`, `load_ms`,
`prompt_ms`, `generate_ms` (Ollama's own timings — `load_ms` well above zero
means the model had to be loaded first); `first_token_ms`, `wall_ms`
(measured by the server); `done_reason` (`stop`, or `length` when the reply
was cut off); `context_sent`, `context_in_thread`, `context_limit` (messages
sent to the model against those in the thread — fewer sent means older ones
fell out of what it saw); `num_ctx` (the context window the call asked
for: `ollama_vision_num_ctx` when it carried pictures); `model_role`
(`chat`, `vision` when images were attached, `override` when the request
named a model, `voice` for a spoken turn's reply); and
`error_code` when the reply has an `error`; `window_from_id` when the model
didn't see the whole thread: the id of the oldest message it was sent, where
the app draws its quiet "earlier messages are beyond what Domovoi can keep in
mind" divider. A spoken turn's reply keeps
`matched_handler`, `matched_path` and its stage times instead of Ollama's:
`audio_ms` (the recording), `stt_ms`, `stt_window_s`, `identify_ms`,
`route_ms`, `tts_ms`, `wall_ms`; its one error code is `turn_failed` (the
turn itself failed; the reason is in the core's log).

A failed reply never carries the exception's own text (it named internal
hosts, ports and library help URLs); that goes to the web process's log.
`error` is a plain sentence, and `code` / `stats.error_code` says which:

| Code | When |
|---|---|
| `vision_model_missing` | Pictures, and the vision model isn't installed or none is set (answered up front) — or Ollama said it is not found. |
| `model_missing` | The model for a text turn isn't installed (Ollama `404`). |
| `vision_unsupported` | The vision model can't take pictures (it is a text-only model). |
| `model_memory` | Not enough free memory to load the model. |
| `model_unreachable` | Ollama could not be reached, or the connection broke mid-reply. |
| `model_timeout` | Ollama took too long to take the request. |
| `model_error` | Anything else Ollama reported. |
| `empty_reply` | The model answered with nothing. |

The first four are fixed in Settings → Chat & AI → Models; both clients word
`vision_model_missing` themselves and link an admin there. A row written
before the codes existed is read out the same way (the code worked out from
its text); the row itself is not changed.

**Help turns** (part 9, §3.18a). In a thread titled `Help: …` (the
dashboard's "ask Domovoi" and voice help start these), or for a message in
any thread that asks about Domovoi itself and whose answer Domovoi's help
holds, the model is given the help desk's instruction and the passages
found (the manual, the FAQ, the troubleshooting guide, the error codes'
entries, installed plugins' help files), the live facts and what the
system's own records show, instead of the chat persona. It answers only
from those. The reply ends with a `*From:*` line of the sections given,
written by the server (links the model made up lose their target), and the
row's `stats.help` is `{covered, sources: [{title, section, link, kind}],
model_asked}`. A help thread whose question the help doesn't cover is
answered "The manual doesn't cover that." and Ollama is not asked. A
picture in a help turn is first read by the vision model (which page, what
error), and that reading is searched too; the picture stays on the server.

### 3.18b Away chat (1.5.0)

A household member's paired phone chats with its own house from anywhere,
over a Tor onion service of the house's own (`hs-away`), with the same
chat code and the same answers as at home (`domovoi/away/`,
`web/backend/api/away.py`, `web/backend/away_bridge.py`; docs/SECURITY_PRIVACY.md
"Away chat"). These routes are the phone's setup, at home, and System's
switch; the onion itself carries only the five chat requests below, never
these routes or any other API.

The phone's routes take its identity exactly as the chat routes do: the
device tier (`X-Device-Token` or an admin Bearer) and its **device key**
(`X-Domovoi-Device-Id` + `X-Domovoi-Device-Key`, V086). The device is the
one its key resolves to, never an id the caller names. Errors are
`{"detail": "...", "code": "..."}`.

| Route | Tier | Body / query | Notes |
|---|---|---|---|
| `POST /api/away/enroll` | Device, **after setup** (501 before an admin exists), **LAN only** | `{"tor_auth_pub": "<52 chars: base32, upper case, no padding>", "noise_pub": "<43 chars: base64url, no padding>", "challenge": "<optional nonce>"}` | Sets away chat up for this phone, or replaces both of its keys (re-pairing, a lost Keychain). `200 {"onion": "<56>.onion", "port": 80, "house_noise_pub": "<43 chars>", "proto": 1, "state": "ready" \| "publishing" \| "starting", "seconds_left": int \| null, "signed": {...}}`. `signed` is `{"algorithm": "ed25519", "public_key": "<server identity public key, standard base64>", "doc": {...}, "signature": "<standard base64>"}`, the server identity key (the one `/api/health?challenge` proves and the app pinned at pairing) signing `domovoi-away-enroll-v1` + `\n` + the canonical JSON of `doc` (keys sorted, `,` and `:` with no spaces, UTF-8). `doc` is `{"kind": "away_enroll", "device_id", "noise_pub", "tor_auth_pub", "onion", "port", "house_noise_pub", "proto", "issued_at"}`: the phone's two keys exactly as the house stored them (`noise_pub` base64url without padding, `tor_auth_pub` upper-case base32 without padding), the same onion, port, house key and protocol as the top level, and `issued_at` in integer epoch seconds; plus `"challenge"` when the request sent one (the health challenge's alphabet, at most 128 characters), so an old answer can't be replayed as this one. The app keeps nothing until the key is its pinned one, the signature verifies, `doc` holds its own keys and device id, and `doc` matches the top level; an answer without `signed` is refused. `domovoi/tests/data/away_enroll_vector.json` is a fixed test vector (a test seed, the doc, the signed bytes, the signature) for checking an encoder. Every enrolment and key replacement adds a line to System → Chat from away. `house_noise_pub` is the house's away Noise key, never the Friend Houses session key. `starting`: the onion is being brought up (the first phone's enrolment restarts Tor; later ones ride a batched reload); connect anyway. `publishing`: Tor has this phone's key and is putting the onion's new descriptor out (about a minute after a reload, two after a Tor start; it ends early once a request from the phone arrives over the onion); connect anyway. `seconds_left`: while `publishing`, the core's estimate of the seconds left in that window (an int, rounded up, never negative; the descriptor may land sooner); null in every other state. An app treats a state it doesn't know as `starting`. Refusals: `400 bad_key` (a key's shape or length, the two keys the same, or a key another phone holds), `401 device_key_required` (no or a wrong device key) or the device tier's own 401/403, `403 lan_only` (the caller's address isn't private, link-local or loopback), `409 away_off` (an admin turned it off), `409 internet_off` (the internet answer is "never"), `409 guest` (a shared screen, or a caller with no household credential), `400 bad_challenge` (a challenge with characters that can't be signed), `503 identity_unavailable` (the server identity key can't be read; nothing was enrolled), `503 starting` (the house can speak the new handshake but is not ready; nothing was enrolled; for the first phone the call waits up to 45 seconds first). |
| `DELETE /api/away/enroll` | Device, **LAN only** | — | This phone turns away chat off for itself (or is unpairing): its keys are revoked at once for the Noise check, and its Tor key goes in the next batched reload. Always `200 {"ok": true}`. Away from home, the onion's `away.leave` request does the same. |
| `GET /api/away/status?challenge=` | Device | — | `{"house": "on" \| "away_off" \| "internet_off", "enrolled": bool, "state": "ready" \| "publishing" \| "starting" \| null, "seconds_left": int \| null, "signed": {...}}`: why the onion can or can't be reached (the onion itself never says). `publishing` and `seconds_left` as for the enrolment above. `signed`, only while this phone is enrolled: the same envelope as the enrolment's, with `doc.kind` `"away_status"`, over what the house holds for this device NOW (`device_id`, `noise_pub`, `tor_auth_pub`, `onion`, `port`, `house_noise_pub`, `proto`, `issued_at`, and `challenge` when the optional `?challenge=` was given), signed as `domovoi-away-status-v1` + `\n` + the canonical JSON. A signed status whose keys aren't the phone's own means another enrolment replaced them: the app turns it off (`DELETE /api/away/enroll`) and enrols again. No `signed` when the phone isn't enrolled. `400 bad_challenge` as above. Works off the LAN, but only at home is it useful. |
| `GET /api/away/phones` | Admin (read) | — | System → Chat from away: `{"on", "house", "phones": [{"device_id", "name", "platform", "enrolled_at", "updated_at", "last_enrolled_at", "current", "pq"}], "log": [{"at", "device_id", "name", "kind": "enrolled" \| "set_up_again"}]}`. `current` is false for an enrolment that no longer counts (the device holds another key now, or is a shared screen). `last_enrolled_at`: its last enrolment or key replacement. `pq`: `"protected"` (the phone is pinned to the hybrid DAC2 protocol), `"needs_update"` (not pinned, and its last connection since it enrolled was the older DAC1 protocol, so its app is older than the first one that speaks DAC2) or `null` (it hasn't connected since it enrolled, it isn't `current`, or this house doesn't speak DAC2 itself); the page words them with the Future-proof lines. `log`: one line per enrolment and key replacement, newest first, the last 50 (household setting `away_chat_log`), so a surprise enrolment is seen. |
| `DELETE /api/away/phones/{device_id}` | Admin, security tier (`X-Requested-With`) | — | Removes one phone's away chat, as the phone's own DELETE does. 404 when it has none. |
| `GET /api/away/calls` | Admin (read) | — | System → Chat from away, "Calls from away": `{"on": bool, "reason", "detail", "helper": {"running": bool, "call_audio": bool}}`. `detail` is one sentence saying they are on, or the first thing in the way; `reason` is null when on, else `calls_off`, `calls_away_off`, `chat_away_off`, `internet_off`, `mac`, `not_linux`, `friend_houses_off`, `fast_transfer_off`, `not_installed`, `helper_down`, `port_busy`, `no_call_audio` or `unknown`. Needs no enrolled phone; no address or port number. Asks the core (`GET /v1/admin/away/calls`, admin read) with the caller's credentials; 502 when it doesn't answer. |
| `PUT /api/away/setting` | Admin, security tier (`X-Requested-With`) | `{"on": bool}` | "Chat from away" for the house (on by default; stored as the household setting `away_chat`). Off removes the away onion and closes open connections with `BYE away_off`; enrolled phones keep their keys for when it's back on. `200 {"on", "house"}`. |

Revocation: a phone's own DELETE, an admin's **Remove**, the setting off,
the internet answer "never", marking the device a shared screen, the
device row going, the device holding another key, or **a new household
token** (`POST /api/auth/device-token[/rotate]`: every phone enrols again
at home) are refused by the chat code at once; the core is told, rewrites
the listener's phone list (at the latest within 30 s by its own check),
and the phone's next handshake is refused and an open connection closed
within seconds.

Inside the house (not API for clients): `POST /api/away/bridge` (not in
the OpenAPI document) is the core's relay of one phone request to the chat
code here, taken only from loopback with the household token **and** the
core's bridge secret of this start; the core's own `POST /v1/away/reconcile`
and `GET /v1/away/state?device=` (device tier after setup, 501 before an
admin exists: `{"state", "seconds_left", "pq", "pq_pending", "pq_idle", "calls"}`; `pq`: the house speaks
DAC2, so the enrolment and status documents are v2, see
[FRIEND_HOUSES_WIRE.md](FRIEND_HOUSES_WIRE.md); `pq_pending`: it can but is not
ready yet, so nothing v1 is signed; `pq_idle`: pending only because no listener
runs yet, no phone being enrolled)
let the web say the phones changed and ask whether the onion is up.

**On the onion** (the wire is the phone builders' contract, design note
AWAY-CHAT-WIRE, kept outside the repo): a 4-byte preface `DAC1`, Noise
`IK_25519_ChaChaPoly_SHA256` with the prologue `domovoi-away-v1` (the
phone's enrolled `noise_pub` as its static key), framed messages with a
`kind`/`req`/`flags` header, and strict JSON (no duplicate keys, depth at
most 4, unknown keys refused). The request set is closed: `chat.list`,
`chat.history` (both also say `ai_off` and `ai_off_notice`, as the home
thread list and messages do, and `person_id`: the person the calling phone
is linked to, or null; a phone drops a kept copy bound to someone else, and
takes a reply without the key, as from an older house), `chat.send` (text up to 32,000 code points, an optional
JPEG or WebP picture up to 1 MiB with its sha256, an optional phone admin
grant counting for that turn only), `chat.stream`, `chat.cancel`,
`chat.lookup` (1.6.0: `{chat_id, message_id, decision}` with `decision`
`once`, `chat` or `no`, the answer to a web-lookup permission card on that
assistant row, run through the home `POST /api/chat/threads/{id}/lookups/{message_id}`;
`RESP {chat_id, message_id}` then the reply's events as a send's, `ERR
already_answered` for a card already answered, `not_found` for no card;
it counts as a send, and `chat.history` says `lookup_cards: true` on a house
that takes it) and
`away.leave` (no fields: the phone turns away chat off for itself, the
same as its `DELETE /api/away/enroll` at home; the core answers it, only
ever for the calling phone, with `RESP {}`, then closes that phone's
connections with `BYE revoked`, and its next handshake is refused). A
`chat.send` always ends with a `done` or `error` event; the same
`client_id` within 24 hours answers the first send again (and its reply)
and posts nothing; one reply runs per device. Limits per device: 4 open
requests per connection, 2 connections, 10 sends a minute and 200 an
hour, 60 other requests a minute (of them at most 5 `away.leave`), 30
pictures and 20 MB an hour; 16 connections and 60 handshakes a minute
across the house.

### 3.18a Help (Domovoi's own help desk)

| Route | Tier | Body / query | Notes |
|---|---|---|---|
| `GET /api/help/search` | Open | `?q=&limit=5` (1-10) | Domovoi's help for a question, best first: `{query, covered, results: [{id, title, section, snippet, link, kind, confident}], not_covered}`. `kind` is `manual`, `faq`, `troubleshooting`, `error` or `plugin`; `link` is a dashboard route (`#manual/wake-word`) or the doc on GitHub. `covered: false` (with `not_covered: "The manual doesn't cover that."`) when nothing holds most of the question's words. No model: the "?" panel's search, and all of help while AI features are off. Open, like the manual it searches. |
| `GET /api/help/facts` | Device read | — | Live facts, exact: `{version, internet, internet_words, ai, rooms: [{name, status}], plugins: [{slug, name, version, enabled, status}]}`. |
| `GET /api/help/checks` | Device read | — | What the system's own records show right now: `{findings: [{key, tone, text, link, scope, details, room}]}` — Home's attention checks, each room's health sample and last outage report (offline, couldn't reach the server or the router, weak signal, heat, under-voltage, the mic privacy switch, a pending reboot, its self-check actions), plugins that failed or are degraded, the container guard, the last update. Redacted: no addresses, tokens, codes, network or host names. The update's details and the internet question are an admin's (`scope: "admin"`, present only for an admin caller). |
| `POST /api/help/report` | Device | `{what_happened?, include_room_names?, include_recent_problems?}` | "Report a problem": `{text, filename}`, a Markdown summary for the person to read, then copy or save and post themselves. Version, host kind, AI and internet answers, plugins, rooms (as `room 1`, `room 2`… unless `include_room_names`), the checks' findings and the person's own words, all redacted. `include_recent_problems` (default `false`): a signed-in admin's choice (the Bearer, the tier of `GET /api/health/recent-problems`) to add a "Recent problems" section, its newest 50 lines, through the same redaction; ignored for anyone else, the cookie alone and before setup included. Built on request, returned, never stored or sent. |
| `GET /api/help/deliveries` | Device read | `?person_id=&since_id=&limit=20` | Results sent by voice to a person's phones (V035): `{deliveries: [{id, person_id, thread_id, title, created_at}]}`, newest first, or oldest first after `since_id`. The app's catch-up read beside the `help_deliveries` socket channel. `thread_id` is the chat holding them. Since 1.5.0 the only sender is a voice photo search's "Do you want them on your phone?" (a `Photos: …` chat, [PHOTOS_AND_VIDEOS.md](PHOTOS_AND_VIDEOS.md)); voice help no longer sends anything, so no new `Help: …` rows are written (older ones are still listed). The path and the channel keep their names for the apps that read them. Since 1.5.0 (V086) a delivery made to one phone (a photo search's, private to the person's most recently seen phone) is listed only to that phone, by its `X-Domovoi-Device-Key`, and to admins; one with no phone to everyone as before. |

Voice "how do I…" (the core's `help_desk` handler, band 106) answers with
the best page's first sentence or two, then "The full answer is in the
manual." ("The full answer is in that plugin's help." for a plugin's
page). It asks nothing and writes nothing. Before 1.5.0 it asked "Want me
to send the steps to your phone?" and wrote a `Help: …` chat and a
`help_deliveries` row; that offer is gone.

### 3.19 Models (LLM management)

The reads of the catalog, the installed models and the pull jobs are a
**Device read** at this process (after 1.5.1, R8-MAIN151-7: open, they told
anyone on the network which models the house runs, which are loaded, and
the Ollama server's exact version); the hardware and "Answers at once" are
a **Device read** decided by the core on the credentials this process
forwards. The role slots go through the core's config:
`GET /api/models/active` is an **Admin read** there and `POST
/api/models/active` a config write on the **security tier** (`501` before
setup), the core deciding both on the credentials this process forwards.
Pulling, cancelling a pull and deleting a model are **Admin (Bearer)** on
this process. Talks to the local Ollama instance; hardware facts proxy to the
core (which owns the CUDA context). Domovoi runs **two** models — the
conversational one and the tool-routing one — switchable independently.

| Method & path | Request | Purpose |
|---|---|---|
| `GET /api/models/catalog` | — | **Device read.** The curated model catalog with size/VRAM hints. Each `whisper` row also carries `cached` (true / false / null): whether that model is already in this host's Hugging Face cache, so the page can grey a size that can't load under `INTERNET_ACCESS=never`. |
| `GET /api/models/installed` | — | **Device read.** Models present in Ollama, and which are loaded now. `ollama_version` (since 1.4.0): `{version, ok, min}`, the configured Ollama's `GET /api/version` against the oldest Domovoi runs on (`min`, 0.12.7); `ok` is `false` when it is older (the page says so), `null` when that can't be told. `ai_engine` (null with another model server): `{ships, remote, installs, phase, reason, on_hand, host_side}`: the Ollama release this Domovoi checked, whether the configured one is on another computer, and, when the running one differs, `ready` / `installing` (with `phase`) / `failed` (with `reason`) / `needs-internet` / `not-ready` / `kept` / `not-managed` / `unknown`; `on_hand`: an offline kit left the file here (flag `ai_engine_version`). |
| `GET /api/models/active` | — | Which models are active for each role. The `stt` row also carries `device` and `compute_type` (the Whisper pair). Every row says `installed` (in Ollama's list for an Ollama role, in the model cache for `stt`; null when that can't be told) and `model_source`: `config` (the live config), `startup` (a cookie-only read leaves the Whisper fields out of the config, so the `stt` row takes what the core loaded at boot from `/v1/admin/hardware`) or null (unknown). The `qa` and `vision` rows add `chat_model` and `chat_restart_required`: the dashboard's chat reads those models when the dashboard starts, so a model saved since then reaches the chat after a restart. |
| `POST /api/models/active` | `SetActiveBody` | Switch the active model for a role. For `stt`, an optional `compute_type` is written as `whisper_compute_type` in the same config write (checked against the device; `400` on any other role). |
| `GET /api/models/endpoint` | — | **Admin read** at both hops. Proxy → core `GET /v1/admin/llm-endpoint`: which model server answers: `{kind: "ollama"\|"openai", url, key_set, model, tool_model, vision_model, locked}`. The API key is never returned. |
| `POST /api/models/ai-engine/update` | — | **Admin security.** Proxy → core `POST /v1/admin/ai-engine/update`: start this server's own update of its Ollama (the Models page's **Update**; flag `ai_engine_update`). Nothing in the request is used: the version and checksum are the ones this server's release wrote beside the root script. `{ok, error, in_progress}`; refused while one runs, during a Domovoi update or restart, and when there is nothing to install here. |
| `POST /api/models/endpoint/test` | `{url?, api_key?, confirm?}` | **Admin security.** Proxy → core `POST /v1/admin/llm-endpoint/test`: `{ok, models, message}`, or `confirm` when plain http to the internet needs a yes. Saves nothing. A saved key is used only for the server it was saved for. |
| `POST /api/models/endpoint` | `{kind?, url?, api_key?, model?, tool_model?, vision_model?, confirm?}` | **Admin security.** Proxy → core `POST /v1/admin/llm-endpoint`. Saves and applies at once; `{saved: false, confirm: [{code, text}]}` (nothing written) until the warnings are agreed to; `400` with a plain sentence for an address that isn't allowed. With `kind: "openai"`, `GET /api/models/installed` lists that server's models (`kind: "openai"`), `POST /api/models/active` changes its choice, and pull/delete answer `409`. |
| `GET /api/models/hardware` | — | **Device read** (at the core). Proxy → core `GET /v1/admin/hardware` (GPU/CPU/RAM/disk fit badges). |
| `GET /api/models/slots` | — | **Device read** (at the core). Proxy → core `GET /v1/admin/model-slots`: "Answers at once" on the Models page. |
| `POST /api/models/slots` | `{mode: "auto"\|"1"\|"2"\|"3"}` | **Admin.** Saves `ollama_parallel` through the core's `POST /v1/admin/config`; the core checks again within seconds. |
| `GET /api/models/memory` | — | **Admin read.** Proxy → core `GET /v1/admin/memory`: where the server's memory goes, for Settings → System → Health's memory row. |
| `GET /api/models/memory-use` | — | **Admin read.** Proxy → core `GET /v1/admin/memory-use`: Health's Memory use card (the choice, the learned talking hours, the honest numbers, Lowest memory's offers). |
| `POST /api/models/memory-use` | `{mode: "smart"\|"always_ready"\|"lowest"}` | **Admin security.** Saves `memory_use` through core `POST /v1/admin/config`; the loaded voice models get the new choice's keep-alive at once. |
| `GET /api/models/host-limits` | — | **Admin read.** Proxy → core `GET /v1/admin/host-limits`: Health's "This PC" card (the Windows install). |
| `POST /api/models/host-limits` | `{memory_gb, processors, restart_now}` | **Admin.** Proxy → core `POST /v1/admin/host-limits`. |
| `GET /api/config/media-folders` | — | **Admin read.** Proxy → core `GET /v1/admin/media-folders`, plus `on_this_pc` (this browser runs on the Domovoi server: the loopback rule of `domovoi/local_peer.py`). Settings → Household → Media folders. |
| `POST /api/config/media-folders/open` | `{kind}` | **Admin.** Proxy → core `POST /v1/admin/media-folders/open`; `403` from any browser but one on the Domovoi PC. |
| `POST /api/config/media-folders/location` | `{root}` | **Admin (security tier).** Proxy → core `POST /v1/admin/media-folders/location`. |
| `POST /api/config/media-folders/location/cancel` | — | **Admin (security tier).** Proxy → core `POST /v1/admin/media-folders/location/cancel`. |
| `DELETE /api/models/{name}` | — | **Admin (Bearer).** Remove an installed model. |
| `GET /api/models/jobs` | — | **Device read.** Running/finished pull jobs with progress. |
| `POST /api/models/pull` | `PullBody` | **Admin (Bearer).** Start downloading a model (background job). A reference that names its own registry host (`host/ns/model:tag`) is `400` when that host fails the outbound-URL rules. Under `never` it is `409` before any `model_jobs` row is written and before Ollama is asked, unless the reference names a registry on the house network. |
| `POST /api/models/pull/{job_id}/cancel` | — | **Admin (Bearer).** Cancel a pull: `{cancelled: <job_id>}`. `404` for an id with no pull; a pull that already ended answers `{cancelled: null, status}` (nothing was stopped). |
| `GET /api/models/ai` | — | The household's AI switch for Settings → Chat & AI → Models. **Tiered:** any caller (signed out, the household device token, a member's phone) gets `{enabled}` only; an admin (Bearer, the dashboard cookie, or a box with no admin yet) gets `{enabled, locked, ollama_reachable, internet_off, models: [{role, model, installed, download_gb, duplicate}], missing: [model], missing_gb}`. `models` are the `qa`, `tool` and `vision` role models; `installed` is null when Ollama can't be asked; `download_gb` is the size the repo records for the installers' models (null for another); `missing_gb` is what turning AI on would download (null when part of it is unknown). `locked`: `AI_FEATURES` is set in the server's environment, so the dashboard can't change it. |
| `POST /api/models/ai` | `{enabled: bool, install?: bool}` | **Admin (Bearer).** Turn AI chat and questions on or off: writes `ai_features` through `POST /v1/admin/config` (answers as that does, plus `pulls` and `pull_errors`). With `enabled` and `install`, then starts a pull (as `POST /api/models/pull`) for each role model Ollama doesn't have; one that can't start is named in `pull_errors` with why. While AI is off, `POST /api/chat/uploads` answers `409` with `X-Domovoi-Refusal: ai-off`, and `POST /api/chat/threads/{id}/messages` does house commands only (its row says how); reading threads stays open. |

### 3.20 News

The category list is **Open**. Every other read (a person's topics, a
topic's feeds, a person's stories and briefing) is **Device read** since
security review round 7 (R7-ROUTE-4): what the house keeps about a person,
like their memories and favorites. Every write is **Device** tier — following a topic,
dropping a topic or a feed, hearting a story, attaching or re-testing a feed,
and polling now. The ones that make the server fetch something (feed attach,
re-test, poll) also have to pass the outbound-URL rules (§1.1). Scheduled
fetching runs in a core background worker.

| Method & path | Request | Purpose |
|---|---|---|
| `GET /api/news/categories` | — | Available topic categories. |
| `GET /api/news/people/{person_id}/topics` | — | A person's followed topics. |
| `POST /api/news/people/{person_id}/topics` | `NewsTopicCreate` | Follow a topic. |
| `DELETE /api/news/topics/{topic_id}` | — | Unfollow. |
| `GET /api/news/topics/{topic_id}/feeds` | — | Feeds attached to a topic. |
| `POST /api/news/topics/{topic_id}/feeds` | `NewsFeedCreate` | **Device.** Attach a feed. `400` for a URL the server won't fetch. `409` under `never`, before the feed is fetched or stored. |
| `DELETE /api/news/topics/{topic_id}/feeds/{feed_id}` | — | Detach a feed. |
| `POST /api/news/feeds/{feed_id}/validate` | — | **Device.** Fetch-test a feed. `409` under `never`; the feed's `valid` flag is left as it was. |
| `GET /api/news/people/{person_id}/items` | `?limit=50` | Fetched items for a person. An item's `url` is either an absolute `http(s)://` link or `null`: the core keeps only web links at ingest (any other scheme is dropped, the story itself is kept), and the dashboard and Android app re-check the scheme before rendering a hyperlink or opening the link. The same rule applies to a now-playing `source_url`. |
| `POST /api/news/items/{item_id}/favorite` | `NewsItemFavorite` | Star an item. |
| `GET /api/news/people/{person_id}/briefing` | — | The assembled spoken-style briefing. |
| `POST /api/news/poll` | `?person_id=` | Fetch now. `409` under `never`. |

### 3.21 Health and statistics

| Method & path | Auth | Response / purpose |
|---|---|---|
| `GET /api/health` | Open | `{status: "ok"\|"degraded", db_reachable, domovoi_reachable, stt, speech, identity, core_alive}`. `speech` passes the core's `/v1/health` `speech` block through (the voice turn watchdog: `state` `ok`/`stalled`; `null` from an older core); the Health page's speech recognition row reads it, and takes the timeouts from `GET /api/house-check` `speech` when signed in. `core_alive`: `true` when the core answers, or when `/v1/health` doesn't but its event loop answers `GET /v1/alive` (running but can't serve, most likely its database); `false` when neither answers (stopped or frozen); `null` from an older web. Returns `200` even when degraded so the UI can render a partial-degradation banner. `stt` passes the core's `/v1/health` speech-recognition state through (`ok` / `fallback` / `unavailable` / `stub` / `not_loaded`; `null` when the core did not answer with one); it never makes `status` degraded. `identity` passes the core's identity block through from the same ping (`algorithm`, `public_key`, `fingerprint` — public by construction, the string Settings → About shows), and `?challenge=<nonce>` (1–128 characters from `A-Z a-z 0-9 . _ ~ -`, the alphabet the core signs; anything else is `400` here, before the hop) is forwarded to the core so the block also carries `challenge` and the core's `signature` over `domovoi-health-v1\n<nonce>`. `null` when the core did not answer or predates identity. The Android app pins the key the first time it talks to a server and demands this proof again after every network change before it sends the household token. |
| `GET /api/health/recent-problems` | **Admin (Bearer), security read** (`501` before setup; `403` on the cookie alone) | Settings → System → Health → Recent problems; the page doesn't draw it before setup. `?limit=` (1–400). `{lines: [{at, level, logger, message, process, count, first_at, last_at}], max, core}`, newest first: the web's own last warnings and errors and the core's (`GET /v1/admin/health/recent-problems`, the caller's credential forwarded), each tagged `process: "core"\|"web"`. A line said again is one line: `count` (1 for a core from before it), `first_at`, `last_at`; the page shows "×37, last just now" beside it, and Copy and the report add " (×37 since <first_at>)". `max` is how many each process keeps (200). `core`: `"ok"`; `"unreachable"` when the core didn't answer (or answered 5xx), with the web's lines alone; `"unavailable"` when it answered otherwise (an older core without the route). Memory only, redacted like the log file (`domovoi/log_privacy.py`), and the core's lines are scrubbed once more here. |
| `GET /api/health/freezes` | **Admin (Bearer), security read** (`501` before setup; `403` on the cookie alone) | Settings → System → Health → freezes and restarts. Proxy → core `GET /v1/admin/health/freezes`, the caller's credential forwarded. |
| `GET /api/docker-names/copy` · `POST /api/docker-names/copy/clear` | **Admin (Bearer), security tier** (`501` before setup; `403` on the cookie alone) | — | Settings → System → Health → "This is the house now" (shown only while the house is marked as a copy): the core's two routes above, relayed with the caller's credential. |
| `GET /api/stats/latency` | **Device read** | Proxy → core `GET /v1/stats/latency` (§2.1), same `since` / `room` query and the same answer. `since` is parsed here, so a malformed one is this process's `422`; `502` when the core doesn't answer. The same tier at both hops; like every web→core hop it forwards the caller's headers. The Models page shows it as the "recent speech timings" line under speech-to-text. |

### 3.22 The static mount, and how a front-end change reaches a browser

Everything under `/` that is not `/api` or `/ws` is the dashboard itself,
served from `web/static` by `web.backend.static_cache.RevalidatingStaticFiles`.
It is worth a section because it is the delivery mechanism for every
front-end change in the product, and getting it wrong is invisible: the
server holds the fix, the browser runs the old file, and nothing says so.

| What is asked for | What comes back |
|---|---|
| `GET /` or any `*.html` | The page, with every same-origin `<script src>` / `<link href>` / `<img src>` rewritten to carry `?v=<that file's token>`, plus `window.__DOMOVOI_BUNDLE__` set to a digest of the bytes being sent. `Cache-Control: no-cache` and an `ETag` computed over the REWRITTEN bytes. A conditional request for a page is answered **here**, against those bytes — see "The 304 that ate the deploy" below. |
| `GET /files.jsx?v=<current token>` | The file, `Cache-Control: public, max-age=31536000, immutable`. No revalidation, no round trip. |
| `GET /files.jsx` (no token, or a stale one) | The file, `Cache-Control: no-cache`. Store it, but ask before reusing it. |

The token is that one file's size and mtime, **per file, not per tree**:
`web/static` is 12 MB, 11 of it vendored bundles that change only when
somebody re-vendors them, and a tree-wide token would re-download all of
it on every release.

Why not simply `Cache-Control: no-cache` on everything? Because it was
measured not to work: a browser only learns a new header by making a
request, and a copy held under heuristic freshness (RFC 9111 §4.2.2) is
served with no request at all. Changing the URL is what makes a deploy
arrive. Cost on the LAN: one conditional `GET` per page load (the page,
`304`, no body) and a full download of exactly the files that changed,
not the ~35 revalidations a uniform `no-cache` would cost.

#### The 304 that ate the deploy

A release almost never changes `index.html`, and `git pull --ff-only`
rewrites only files whose content changed, so the page keeps its size and
mtime. `StaticFiles` derives its `ETag` from exactly those two things and
answers `304` before the rewrite is consulted, so a warm browser would keep
a page whose asset URLs it already holds. So the mount drops
`If-None-Match` / `If-Modified-Since` / `If-Range` from a request whose
path names a page, and compares against the bytes it is about to send.
Assets keep their `304`s: an asset's stat `ETag` does describe what it
sends.

The result: a reload, a bookmark, a typed address or a link all load the
new release; a tab left open is told by the check below.

#### `GET /api/bundle` — is this tab running what the box has?

| Method & path | Auth | Response / purpose |
|---|---|---|
| `GET /api/bundle` | Open | `{bundle: "<hex>" \| null}` — a digest of the page the mount would serve right now. |

The one staleness no cache header can reach: headers govern the NEXT
request, and a tab that has finished loading makes none. A dashboard left
open on a tablet runs last week's bundle until somebody closes it, and
nothing says so. The page carries the same digest in
`window.__DOMOVOI_BUNDLE__`; the page polls this route (20 s after load,
on becoming visible, and every 10 minutes) and shows a reload notice when
the two differ. Open, because a dashboard that cannot tell it is stale is
the thing this exists to stop, and the digest describes a page anyone on
the LAN can already `GET`. `null` means there is no static tree, and the
browser-side check treats that as no opinion.

#### Plugin assets are the same door

`GET /plugins/<slug>/static/<path>` (section 4.1) carries
`Cache-Control: no-cache` for the same reason. A plugin upgrade changes
those files WITHOUT changing their names — the manifest a plugin author
writes has no version in it — so they are revalidated rather than
versioned: one conditional `GET` per declared script per page load,
answered `304` with no body until the operator actually upgrades
something. `index.html`'s own loader asks with `cache: 'no-cache'` as
well, so a copy stored without the header is revalidated too.

`web/static/sw.js` is the other half. A service worker answers before the
HTTP cache is consulted, so it is network-first for the shell and re-fetches
with `cache: 'no-cache'`; its cache is the offline fallback, not the source
of truth. After each successful store it drops the other copies of that
same path, so the shell cache holds one entry per file rather than one per
file per deploy — `activate` only ever deletes whole caches by name, so
without that a phone would carry every copy of every file it ever fetched.
A service worker only registers on a secure context, so on a plain-HTTP
LAN install (`http://<host>:6369`) there is no worker at all and the static
mount is the only layer.

### 3.23 Printers, printing and scanning

`web/backend/api/printers.py` proxies the core's §2.9 routes under
`/api/printers`, `/api/print` and `/api/scan`, forwarding the caller's
credentials, with the same tiers checked here first. Every write needs
`X-Requested-With`. The differences:

| Method & path | Request | Response / purpose |
|---|---|---|
| `POST /api/print/preview` (**Device**) | `{library_id, path, printer_id?, options}` | The file is named the way the Files tab and Documents know it (`core:documents` and its path for a document). The web resolves it with the Files containment (`safe_join`) and the secret-name filter (`404` for `.env`, `.ssh/…`), refuses files over 100 MB (`413`), and sends the bytes to `POST /v1/print/preview`. |
| `POST /api/print/jobs` (**Device**) | as preview | The same, to `POST /v1/print/jobs`, labelled with the calling device's name (Settings → Phones & browsers) and `source` `app` or `dashboard`. `202` JobRow. |
| `POST /api/scan/jobs`, `/api/scan/jobs/{id}/next`, `/finish` (**Device**) | as §2.9 | A scan writes into Documents, so the Documents write policy applies first (the per-device block, `403`). `finish` drops the Documents listing cache, so the new PDF shows at once. Scan ids are 32 hex characters (`404` otherwise). |
| everything else | | One to one with §2.9: `GET /api/printers`, `POST /api/printers/discover`, `POST /api/printers`, `PATCH /api/printers/{id}`, `POST /api/printers/{id}/rename` (**Admin**), `DELETE /api/printers/{id}` (**Admin**), `POST /api/printers/{id}/trust-certificate` (**Admin**), `/refresh`, `/identify`, `/test-page`, `GET /api/print/jobs` and `/api/print/jobs/{id}`, `POST /api/print/jobs/{id}/cancel`, `DELETE /api/print/jobs` (**Admin**), `GET` and `PUT /api/print/limits`, `GET /api/scan/jobs/{id}`, `POST /api/scan/jobs/{id}/cancel`, and the scan reader's `GET /api/scan/reads?path=`, `POST /api/scan/reads` (**Device**), `GET /api/scan/reads/{id}`, `/summary`, `/text`, `POST /api/scan/reads/{id}/cancel` (**Device**) (1.4.0; read ids are 32 hex characters). |

### 3.23a The guest Wi-Fi card (1.6.0)

`web/backend/api/guest_wifi.py` proxies §2.9a with the caller's
credentials, the same tier checked here first; every write needs
`X-Requested-With`. `GET /api/guest-wifi`, `PUT` / `DELETE /api/guest-wifi`,
`POST /api/guest-wifi/print` (labelled with the calling device, as a print
is), `GET` / `POST /api/guest-wifi/screens`, `DELETE
/api/guest-wifi/screens/{id}`, `GET /api/guest-wifi/screen` (the
`X-Guest-Wifi-Screen` header passed on), and `GET
/api/satellites/{room}/guest-wifi` (the video satellite's kiosk; §2.9a's
room route).

---

## 4. Plugin-mounted routes

Plugins ship their own HTTP surfaces, mounted by each process at a
slug-namespaced prefix. See [PLUGIN_DEVELOPMENT.md](PLUGIN_DEVELOPMENT.md)
for how to declare them.

### 4.1 Conventions

**Core process — `/v1/plugins/<slug>/...`** (`domovoi/plugin_http.py`):

* **Enable gate**: a disabled plugin's routes return `404` (a per-slug flag
  guards them). Each enable mounts the routers that load registered in
  place of the previous load's, so a re-enabled plugin answers from its
  live state and a plugin re-enabled with a different route set serves
  exactly that set; the route table does not grow.
* **Auth gate, default-deny for mutations**: every non-GET route requires an
  admin session unless the plugin author put it on another tier with a
  decorator on the route function:
  * `@device_endpoint` — the **device tier**: the household `X-Device-Token`
    or an admin Bearer, answered exactly like the core's own device-tier
    routes (`401` with nothing, `403` on the dashboard cookie alone, `429`
    with `Retry-After` once a source keeps presenting wrong tokens). On a GET
    it gates the read like the core's media reads (header, cookie or
    `?device_token=`).
  * `@open_endpoint` — no credential at all.

  Every route on either tier is listed on the install preview's trust screen
  (`device_endpoints` and `open_endpoints`, under separate headings); a route
  carrying both is refused at staging and at load, and so is a route whose
  marker the preview's source scan cannot see (one applied by a call or set
  by hand rather than stacked as a decorator). So is a route the gate cannot
  cover: a plain Starlette `Route` (`router.add_route`), `Mount` or `Host`
  on a plugin router would mount without the gate dependency, so it fails
  the load. GETs are open unless the plugin adds its own
  `Depends(admin_required)` or marks the GET `@device_endpoint`.
* **Plugin websockets (SDK 1.11): core only, device tier only.** A
  `@router.websocket` route marked `@device_endpoint` is served at
  `WS /v1/plugins/<slug>/...`. The gate runs on the upgrade and refuses it
  before it is accepted (handshake `403`; ASGI close `1008`) when the
  plugin is disabled, the `Host` is not a LAN name of this server, a
  browser's `Origin` is not a LAN page, or the caller presents neither the
  household token (`X-Device-Token`, or `?token=` from a browser) nor an
  admin Bearer — the HTTP device tier's rule exactly: pre-setup grace,
  cookie alone refused, the same wrong-token backoff. Full (32 sockets per
  plugin, 8 per device) or the credential check could not run: `1013`.
  While open: the credential is checked again every 30 s and the socket
  closed `1008` once it no longer passes (household token changed, admin
  session signed out or idle for an hour, setup finished); the socket
  never counts as admin activity; a message over the request-body cap
  (`MAX_REQUEST_BYTES`) closes it `1009`, more than 50 messages a second
  (bursts of 100) `1008`; disabling, re-enabling or upgrading the plugin
  closes it `1001`. An unmarked or `@open_endpoint` socket, a Starlette
  `WebSocketRoute`, and any socket on the plugin's web router fail the
  load with "plugin websocket routes must be @device_endpoint routes on
  the core router (core.py)".
* Pre-setup grace applies: until the admin credential exists, the gate
  allows everything (LAN-trust, matching the core's daily-use surfaces).
* Reserved path: the core itself serves `GET /v1/plugins/{slug}/status`
  (section 2.3), so a plugin cannot mount its own `/status`.

**Web process — `/api/plugins/<slug>/...`** (`web/backend/plugin_host.py`):

* Routers registered via the plugin's web entry point (`register_web(ctx)`,
  `ctx.add_router(...)`) mount behind a slug-enable gate (`404` when
  disabled) **and the same default-deny auth gate as the core** (one body,
  `domovoi.webkit.enforce_route_tier`): every non-GET route requires an
  admin session (`401` with no credential, `403` when only the dashboard
  cookie is present — mutations are Bearer-only) unless its route function
  carries `@domovoi.webkit.device_endpoint` (household token or admin
  Bearer) or `@domovoi.webkit.open_endpoint`. GETs are open unless the
  plugin adds `Depends(domovoi.webkit.admin_required)`. The dashboard
  attaches its Bearer and the stored household token to every plugin call;
  a device-tier refusal opens the "pair this browser" prompt and an admin
  one the sign-in modal, and the refused call is replayed once the
  credential exists. The pre-setup grace applies here too. A plugin web
  route that proxies to its core routes forwards the caller's Bearer,
  cookie and household token (`CoreClient.post_admin`).
* Static assets serve from `GET /plugins/<slug>/static/<path>` (containment-
  checked), with `Cache-Control: no-cache` — an upgrade changes these files
  without changing their names, so they have to be revalidated or the old
  panel keeps running (§3.22). A pre-compressed file is sent as stored
  with a `Content-Encoding` (1.6.0): `.gz` → `gzip` always; `.br` → `br`
  only when `Accept-Encoding` allows it, otherwise the uncompressed file
  of the same name without `.br` when there is one, else `406`, all with
  `Vary: Accept-Encoding`; `.unityweb` by its first bytes (gzip, Unity's
  brotli, or unlabelled). `Content-Type` is the inner file's (`.js` →
  `application/javascript`, `.wasm` → `application/wasm`, unknown →
  `application/octet-stream`). A `.tar.gz` is sent unlabelled as before.
  Pages, nav entries, and realtime channels are
  announced through `GET /api/plugins/manifest` so the frontend needs no
  rebuild.
* Plugin web code runs under an import guard: it can never pull core runtime
  modules into the web process.

### 4.2 Live example: the bundled radio plugin

`plugins/radio` (publisher Coders Farm) mounts both surfaces and is the
reference implementation.

Core router → mounted at `/v1/plugins/radio` (the FCC import keeps the
admin default; the simulcast lookup and play-in-room are `@device_endpoint`;
the rooms' players reach stations through the core's own relay, §2.8):

| Method & path | Auth | Purpose |
|---|---|---|
| `POST /v1/plugins/radio/fcc-import` | Admin (default mutation gate) | Start the FCC FM bulk import as a background job (`?state=` optional); returns immediately. A long server-side job, like the core's library sweeps. `409` under `never`. |
| `GET /v1/plugins/radio/fcc-import` | Open | Import job progress. |
| `POST /v1/plugins/radio/stations/{station_id}/resolve-simulcast` | Device (`@device_endpoint`) | Find an online simulcast stream for an FM station. `409` under `never`. |
| `POST /v1/plugins/radio/stations/{station_id}/play-in-room` | Device (`@device_endpoint`) | `{"room_id": "kitchen"}`: play a saved station in a room of the house, the same play a voice request makes (egress and outbound-URL checks, the FM tuner), then tell the room's satellite. `200 {ok, room_id, station: {id, name}, text}`. `404` an unknown station, or a room the house doesn't have (a name never creates a room); `409` a station that can't play now (internet set to No, no FM tuner, no stream address; `detail` says which in words); `502` the room's music player refused it; `503` the room couldn't be looked up. |
| `GET /v1/plugins/radio/state` | Open | Live tuner state: `{sdr_available, sdr_frequency_mhz, fcc_import}`. (Named `/state` because the core reserves `/status`.) |

Web router → mounted at `/api/plugins/radio` (slug-enable gate; the reads of
what the house listens to and searches for are device tier, the other GETs
open; the everyday mutations are
device tier — a paired phone plays and favorites without the admin
password — and the FCC import keeps the admin default; no write is `@open_endpoint`):

| Method & path | Auth | Request | Purpose |
|---|---|---|---|
| `GET /api/plugins/radio/search` | Device (`@device_endpoint`) | `?q=&country_code=&tag=&language=&limit=30&offset=0` | Station-directory search; hits already saved locally carry their row id + favorited flag. `409` under `never`. |
| `GET /api/plugins/radio/stations` | Device (`@device_endpoint`) | `?favorited_only=&source=online\|fm&q=&frequency_mhz=&limit=200&offset=0` | Saved stations. |
| `GET /api/plugins/radio/stations/{station_id}` | Device (`@device_endpoint`) | — | One station. |
| `GET /api/plugins/radio/recent` | Device (`@device_endpoint`) | — | The ten most recently played stations. |
| `POST /api/plugins/radio/play` | Device (`@device_endpoint`) | `{source, external_id?, station_id?, ...}` | Stamp a station as played (resolve-or-create, not a favorite) and return the row to stream. A new `stream_url` passes the outbound-URL check before it becomes a row. Under `never` an internet station (`source: "online"` with a stream outside the house network) is `409` before anything is written; FM plays. |
| `POST /api/plugins/radio/stations` | Device (`@device_endpoint`) | station body | Save (favorite) a station. `201`. Idempotent on `external_id`. `422` for a null `name` / `source` / `tags` / `sample_interval_sec` or a `frequency_mhz` outside 0-9999.9 (the column is `NUMERIC(5,1)`). |
| `PATCH /api/plugins/radio/stations/{station_id}` | Device (`@device_endpoint`) | `{name?, stream_url?, favorited?, sample_interval_sec?, tags?}` | Edit / favorite / unfavorite. A `stream_url` passes the outbound-URL check before it is stored. An explicit `null` clears `stream_url` or `tags`; for `name`, `favorited` or `sample_interval_sec` (NOT NULL columns) it is a `422` naming the field, and nothing is written. |
| `POST /api/plugins/radio/stations/{station_id}/play-in-room` | Device (`@device_endpoint`) | `{"room_id": "kitchen"}` (1-64 characters) | Play a saved station in one of the house's rooms (the room list is the room ids `GET /api/music/now-playing` reports). Proxied to the core route above with the caller's household token (or Bearer); answers what the core answers, plus `404` for an unknown station and `409` under `never` for an internet station before the core is asked. A play that started is stamped on Recent. The Stations page's room chips and the browser player's cast use it (the manifest's `room_play_template`); it is also the call for a phone app's own Stations screen. |
| `DELETE /api/plugins/radio/stations/{station_id}` | Device (`@device_endpoint`) | — | Forget a station (cascades to its detections). `204`. |
| `POST /api/plugins/radio/stations/{station_id}/resolve-simulcast` | Device (`@device_endpoint`) | — | Simulcast resolution from the dashboard; the caller's household token (or Bearer) is forwarded to the core's own device-tier gate. `409` under `never`, before the core is asked. |
| `POST /api/plugins/radio/fcc-import` | Admin (default mutation gate) | `?state=` | Start the FCC import (Bearer forwarded to the core). `409` under `never`. |
| `GET /api/plugins/radio/fcc-import` | Open | — | Poll the FCC import. |
| `GET /api/plugins/radio/detections` | Device (`@device_endpoint`) | filters | Passive song-detection history. |
| `GET /api/plugins/radio/badge` | Open | — | `{favorites: N}` — the sidebar badge count. |
| `GET /api/plugins/radio/stations/{station_id}/stream` | Open | — | Proxy a station's audio through the web backend for the browser player (dodges CORS/mixed-content). FM/SDR stations return `409` — those play only through a satellite room. Under `never` an internet stream is `409` with the turned-off reason (§1.4) before any lookup. |

---

*When this document and the code disagree,
the code wins — and please open an issue. See also
[TROUBLESHOOTING.md](TROUBLESHOOTING.md) for what common error responses mean
in practice.*
