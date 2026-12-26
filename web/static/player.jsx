/* Browser Music Player — shared playback foundation.
 *
 * This file is the architectural heart of the browser music player. It
 * introduces an APP-LEVEL playback context that lives ABOVE the page
 * router (see index.html integration), so audio keeps playing while the
 * user navigates between pages. Everything the player needs — the Web
 * Audio graph, the queue, the current item, position, EQ, visualizer,
 * sleep timer, Media Session wiring, keyboard shortcuts, the offline
 * cache, and the cast target — lives here.
 *
 * It is deliberately FEATURE-AGNOSTIC. The queue holds generic "items"
 * (see the item shape below), not library-specific rows, so a later
 * Podcasts/Audiobooks feature can push podcast episodes / audiobook
 * chapters through the same graph and mini-player. Podcast-only concerns
 * (playbackRate memory, chapters, resume-from-position) are already
 * threaded through as generic hooks (`playbackRate`, `item.meta`,
 * `item.chapters`) that this feature simply doesn't populate yet.
 *
 * Loaded via Babel-in-browser like the rest of the bundle. It uses the
 * `React.` prefix for hooks (matching data.js) rather than destructuring,
 * because Babel-in-browser shares one top-level scope across every
 * <script type="text/babel"> tag and components.jsx already declares
 * `const { useState, useEffect, useRef } = React`.
 *
 * ── Generic queue item shape ───────────────────────────────────────────
 *   {
 *     uid:        string   // stable unique id within the queue
 *     kind:       'library' | 'radio'      // (future: 'podcast','audiobook')
 *     trackId:    number | null            // library_tracks.id when kind==='library'
 *     title, artist, album: string
 *     src:        string   // audio URL (Range endpoint / radio proxy)
 *     coverUrl:   string | null
 *     durationSec:number | null
 *     seekable:   boolean  // false for live radio
 *     cacheable:  boolean  // false for live radio
 *     meta:       object   // free-form (podcast chapters / resume, later)
 *   }
 */

/* ── EQ band definitions (10-band graphic EQ) ─────────────────────────── */
/* 8 kHz is written 8e3 so port-number greps never
 * false-positive on an audio frequency. */
const EQ_BANDS = [31, 62, 125, 250, 500, 1000, 2000, 4000, 8e3, 16000];
const EQ_LABELS = ['31', '62', '125', '250', '500', '1k', '2k', '4k', '8k', '16k'];
const EQ_MIN_DB = -12;
const EQ_MAX_DB = 12;

/* Crossfade duration in seconds. 0 = gapless hard-cut (start next the
 * instant the current ends). Non-zero fades the outgoing/incoming pair. */
const DEFAULT_CROSSFADE_SEC = 0;

/* Client-side "recent" list, kept in localStorage so the offline
 * auto-cache has something to prioritise. It is not the listening history:
 * since 2026-11-12 (V051) each library song this browser plays is also
 * logged to the server when it ends (ListenLog, below), and that is what
 * Up next learns from. */
const RECENT_KEY = 'domovoi-player-recent';
const RECENT_MAX = 60;
// What is kept per house (House, auth.js).
const _playerKey = (name) => (typeof House !== 'undefined' ? House.key(name) : name);
const _playerCacheTag = () => (typeof House !== 'undefined' ? House.cacheTag() : null);
// May the browser be given an address to load now? If not, the house is asked.
const _playerHouseSafe = () => {
  if (typeof House === 'undefined' || House.safe()) return true;
  House.check(false);
  return false;
};

/* ── URL builders (single source of truth for the new endpoints) ──────── */
/* Media srcs must honor the selected server (ServerStore / API_BASE in
 * data.js) — a relative src would stream from the origin that served the
 * page, not the backend the dashboard is pointed at. */
const absMedia = (p) => (p && p.startsWith('/') ? `${API_BASE}${p}` : p);
const playerUrls = {
  // `?h=` for a house new to this browser: its songs are cached apart from
  // another house's (song #5 there is not song #5 here; sw.js). A random tag
  // of this browser's, never the house's id: addresses are seen.
  audio: (trackId) => {
    const tag = _playerCacheTag();
    return absMedia(`/api/music/library/${trackId}/audio${tag ? `?h=${tag}` : ''}`);
  },
  // Versioned (?v=, V059) through the shared builder, so a cover the
  // Cover Art Archive or an Undo changed is fetched anew (components.jsx).
  // Unsized: one item is drawn at several sizes (the bar's 44px tile, the
  // sheet's 200px one, the OS media controls), and each sizes it there
  // with coverUrlAtSize.
  cover: (trackId, coverV) => libraryCoverUrl(trackId, coverV),
};

/* ── Plugin player-source registry (design §5.2 step 4) ────────────────
 * Seeded by the app bootstrap from /api/plugins/manifest
 * `player_sources` entries: kind → { plugin, stream_url_template }.
 * A plugin page builds live-stream queue items via itemFromSource();
 * an unknown kind resolves to null and the item is skipped with a
 * console warn — never a crash. */
window.DomovoiPlayerSources = window.DomovoiPlayerSources || {};

const resolveSourceStreamUrl = (kind, id) => {
  const src = window.DomovoiPlayerSources[kind];
  if (!src || !src.stream_url_template) return null;
  return absMedia(src.stream_url_template.replace('{id}', encodeURIComponent(id)));
};

/* Build a generic live-stream queue item for a registered plugin
 * player-source kind. `row` needs {id, title}; `subtitle` renders in
 * the artist slot. Returns null (with a warning) for unknown kinds. */
const itemFromSource = (kind, row, { subtitle = '' } = {}) => {
  const src = resolveSourceStreamUrl(kind, row.id);
  if (!src) {
    console.warn(`player: unknown source kind "${kind}" — is its plugin enabled?`);
    return null;
  }
  return {
    uid: `${kind}-${row.id}-${Math.random().toString(36).slice(2, 7)}`,
    kind,
    trackId: null,
    itemId: row.id,
    title: row.title || row.name || kind,
    artist: subtitle || row.subtitle || '',
    album: '',
    src,
    coverUrl: row.coverUrl || null,
    durationSec: null,
    seekable: false,   // live streams
    cacheable: false,
    meta: {},
  };
};

/* Build a generic queue item from a library `Track` row (schemas.Track). */
const itemFromTrack = (t) => ({
  uid: `lib-${t.id}-${Math.random().toString(36).slice(2, 7)}`,
  kind: 'library',
  trackId: t.id,
  title: t.title || (t.file_path || '').split(/[\\/]/).pop() || 'unknown',
  artist: t.artist || '',
  album: t.album || '',
  src: playerUrls.audio(t.id),
  coverUrl: playerUrls.cover(t.id, t.cover_v),
  durationSec: t.duration_sec ?? null,
  seekable: true,
  cacheable: true,
  meta: {},
});

/* ═══════════════════════════════════════════════════════════════════════
 * Up next (V053, phase P3, 2026-11-12): when a library song plays here, the
 * server keeps a session that hands out songs like it
 * (/api/music/up-next, web/backend/api/up_next.py). Its picks join the
 * queue as AUTO items, after every song somebody asked for:
 *   origin       'explicit' (asked for) | 'list' (a whole list played on
 *                purpose) | 'auto' (an Up next pick)
 *   upNextSeq    the pick's number in its session
 *   reasonLabel  why it was picked ("same artist", "90s", "from road trip")
 *   why          the same in a plain sentence, from the picker's real signals
 *   sessionId    the session the song belongs to (the listening history
 *                carries it back, which is how skips and finishes feed it)
 * The queue panels show auto items in their own "up next" section
 * (PlayerUpNext) with the Autoplay switch. Autoplay is remembered per
 * browser; off, nothing more is added and the queue stops at its end
 * (a song clicked inside a list still plays the rest of that list).
 * ═══════════════════════════════════════════════════════════════════════ */
const UP_NEXT_REFILL_AT = 5;          // ask for more when this few songs are left
const UP_NEXT_AUTOPLAY_KEY = 'domovoi-upnext-autoplay';
const UP_NEXT_IDS_CAP = 500;
const upNextAutoplayPref = () => {
  try { return localStorage.getItem(UP_NEXT_AUTOPLAY_KEY) !== '0'; } catch { return true; }
};
const _upNextSetAutoplayPref = (on) => {
  try { localStorage.setItem(UP_NEXT_AUTOPLAY_KEY, on ? '1' : '0'); } catch {}
};
/* A pick as a queue item. */
const itemFromPick = (pick, sessionId) => Object.assign(
  itemFromTrack({ id: pick.track_id, title: pick.title, artist: pick.artist, album: pick.album,
                  duration_sec: pick.duration_sec }),
  { origin: 'auto', upNextSeq: pick.seq, reasonLabel: pick.reason_label || '', why: pick.why || '', sessionId });
/* What "less like this" takes out of a mix for the rest of its session:
 * the song's artist (any case), or the song itself when it names none (the
 * server's rule, UpNextSession.less_like_this). A queue item (trackId) or
 * a room queue entry (track_id). Pressed on one song, every waiting pick
 * with the same key leaves, including one that arrives later from a batch
 * that was already on its way, so "No more <artist> in this mix" is true
 * (MUS-25). */
const upNextOutKey = (it) => {
  if (!it) return null;
  const a = String(it.artist || '').trim().toLowerCase();
  if (a) return `a:${a}`;
  const t = it.trackId != null ? it.trackId : it.track_id;
  return t != null ? `t:${t}` : null;
};
/* Up next's calls that nobody pressed a button for (the start that rides
 * on a play, a refill, a removed pick): `noPrompt`, so a refused sign-in
 * never opens a prompt over the music. */
const _upNextCall = (method, path, body) => apiFetch(path, {
  method, body: JSON.stringify(body || {}), noPrompt: true });
/* This browser may ask for Up next: it is paired, or signed in (and the
 * page has its data layer: a test harness without one asks nothing). */
const _upNextPaired = () => {
  if (typeof apiFetch !== 'function') return false;
  try { return typeof Auth === 'undefined' || !!(Auth.isPaired ? Auth.isPaired() : false) || !!(Auth.isLoggedIn && Auth.isLoggedIn()); }
  catch { return false; }
};
/* A session from the server, as the provider keeps it. */
const _upNextFrom = (s) => ({
  id: s.id, mode: s.mode, autoplay: !!s.autoplay, person: s.person || null, seed: s.seed || null,
  haveThrough: s.have_through_seq || 0, ended: !!s.ended, loading: false, offline: false,
});
/* Whose taste a new mix follows, as a start or a cast sends it: the
 * "listening as" person picked here, "household" picked on purpose (or a
 * shared screen with no pick), else nothing (the server uses this
 * browser's claimed person). */
const upNextListenerFields = () => {
  let shared = false;
  try { shared = !!(DeviceIdentity.sharedScreen && DeviceIdentity.sharedScreen() === true); } catch {}
  let picked;
  try { picked = SpokenAudio.explicitPerson(); } catch { picked = undefined; }
  if (picked === 'none') return { as_household: true };
  if (picked !== undefined && picked !== null) return { listener_person_id: picked };
  return shared ? { as_household: true } : {};
};

/* Where an explicit "add to queue" lands: after the last song somebody
 * asked for, before the first Up next pick still to come. */
const _upNextAddAt = (q, index) => {
  for (let i = Math.max(0, index + 1); i < q.length; i++) if (q[i] && q[i].origin === 'auto') return i;
  return q.length;
};

/* ═══════════════════════════════════════════════════════════════════════
 * Offline cache manager (PWA). Stores audio blobs in Cache Storage under a
 * named cache, and pin/LRU metadata in localStorage. Manual pins never
 * evict; auto-cached (recent/favorite) entries evict LRU under a budget.
 * Radio is never cacheable (live). Best-effort — every method degrades to a
 * no-op if the browser lacks Cache Storage.
 * ═══════════════════════════════════════════════════════════════════════ */
const OfflineCache = (() => {
  const META_KEY = 'domovoi-offline-meta';
  const cacheName = () => {
    const tag = _playerCacheTag();
    return tag ? `domovoi-audio-v1-${tag}` : 'domovoi-audio-v1';
  };
  const DEFAULT_BUDGET_BYTES = 500 * 1024 * 1024; // 500 MB

  const supported = () => typeof caches !== 'undefined';

  const loadMeta = () => {
    try { return JSON.parse(localStorage.getItem(_playerKey(META_KEY)) || '{}'); }
    catch { return {}; }
  };
  const saveMeta = (m) => {
    try { localStorage.setItem(_playerKey(META_KEY), JSON.stringify(m)); } catch {}
  };

  // meta shape: { [trackId]: { pinned:bool, bytes:num, at:ms, title, artist } }
  const isCached = (trackId) => {
    const m = loadMeta();
    return !!m[trackId];
  };
  const isPinned = (trackId) => {
    const m = loadMeta();
    return !!(m[trackId] && m[trackId].pinned);
  };

  const _touch = (trackId) => {
    const m = loadMeta();
    if (m[trackId]) { m[trackId].at = Date.now(); saveMeta(m); }
  };

  const _budget = () => {
    const raw = Number(localStorage.getItem('domovoi-offline-budget'));
    return Number.isFinite(raw) && raw > 0 ? raw : DEFAULT_BUDGET_BYTES;
  };
  const setBudget = (bytes) => {
    try { localStorage.setItem('domovoi-offline-budget', String(bytes)); } catch {}
  };

  const usage = () => {
    const m = loadMeta();
    return Object.values(m).reduce((a, e) => a + (e.bytes || 0), 0);
  };

  const _evictIfNeeded = async (incomingBytes) => {
    const m = loadMeta();
    let used = usage();
    if (used + incomingBytes <= _budget()) return;
    // Evict least-recently-used unpinned entries until we fit.
    const candidates = Object.entries(m)
      .filter(([, e]) => !e.pinned)
      .sort((a, b) => (a[1].at || 0) - (b[1].at || 0));
    const cache = await caches.open(cacheName());
    for (const [tid, e] of candidates) {
      if (used + incomingBytes <= _budget()) break;
      await cache.delete(playerUrls.audio(tid));
      used -= (e.bytes || 0);
      delete m[tid];
    }
    saveMeta(m);
  };

  /* Download a track's audio into the cache. `pinned` marks a manual pin
   * (never auto-evicted). Returns true on success. */
  const cache = async (item, { pinned = false } = {}) => {
    if (!supported() || !item || !item.cacheable || item.trackId == null) return false;
    const trackId = item.trackId;
    const url = playerUrls.audio(trackId);
    try {
      if (typeof House !== 'undefined' && !House.safe() && !(await House.check(false))) return false;
      const resp = await fetch(url);
      if (!resp.ok) return false;
      const blob = await resp.clone().blob();
      await _evictIfNeeded(blob.size);
      const store = await caches.open(cacheName());
      await store.put(url, resp);
      const m = loadMeta();
      m[trackId] = {
        pinned: pinned || !!(m[trackId] && m[trackId].pinned),
        bytes: blob.size, at: Date.now(),
        title: item.title, artist: item.artist,
      };
      saveMeta(m);
      return true;
    } catch (e) {
      console.warn('offline cache failed', e);
      return false;
    }
  };

  const pin = (item) => cache(item, { pinned: true });
  const autoCache = (item) => cache(item, { pinned: false });

  const unpin = async (trackId) => {
    if (!supported()) return;
    try {
      const store = await caches.open(cacheName());
      await store.delete(playerUrls.audio(trackId));
    } catch {}
    const m = loadMeta();
    delete m[trackId];
    saveMeta(m);
  };

  const list = () => loadMeta();

  return { supported, isCached, isPinned, pin, unpin, autoCache, cache,
           list, usage, setBudget, budget: _budget, touch: _touch };
})();

/* ═══════════════════════════════════════════════════════════════════════
 * Spoken audio (podcasts + audiobooks) — resume positions, chapters, speed,
 * and the "listening as [person]" identity. Extends the generic player
 * WITHOUT forking it: spoken items are ordinary queue items with
 * kind='podcast'|'audiobook' and a populated `meta`/`chapters`. The browser
 * has no voice ID, so a lightweight person selector (persisted per client)
 * feeds `person_id`; `device_id` is a stable per-client id.
 * ═══════════════════════════════════════════════════════════════════════ */
const SpokenAudio = (() => {
  const PERSON_KEY = 'domovoi-listener-person';

  // One device id for the whole dashboard — DeviceIdentity (data.js) owns
  // the same 'domovoi-client-id' key this used to mint itself. Keeping them
  // unified is what makes "added by <device>" and the resume positions refer
  // to the same thing, and what makes an admin device block cover both.
  const clientId = () => DeviceIdentity.id();
  /* What this browser was told to listen as: a person id, 'none' (nobody
   * in particular, on purpose), or undefined (nothing picked: follow the
   * device). */
  const explicitPerson = () => {
    try {
      const v = localStorage.getItem(_playerKey(PERSON_KEY));
      if (v === 'none') return 'none';
      return v ? Number(v) : undefined;
    } catch { return undefined; }
  };
  /* The person whose this browser's listening is: the one picked in
   * "listening as", else the person this browser is claimed by ("this is
   * me" on the People page), unless it is a shared screen. null = the
   * household. */
  const devicePerson = () => {
    try {
      if (DeviceIdentity.sharedScreen && DeviceIdentity.sharedScreen() === true) return null;
      const o = DeviceIdentity.owner ? DeviceIdentity.owner() : null;
      return o ? o.id : null;
    } catch { return null; }
  };
  const getPerson = () => {
    const v = explicitPerson();
    if (v === 'none') return null;
    return v !== undefined ? v : devicePerson();
  };
  /* Picking the device's own person (or nobody, on a browser nobody
   * claimed) goes back to following the device; "nobody" on a claimed
   * browser is remembered as such. */
  const setPerson = (pid) => {
    try {
      const dev = devicePerson();
      if (pid == null) {
        if (dev == null) localStorage.removeItem(_playerKey(PERSON_KEY));
        else localStorage.setItem(_playerKey(PERSON_KEY), 'none');
      } else if (Number(pid) === dev) localStorage.removeItem(_playerKey(PERSON_KEY));
      else localStorage.setItem(_playerKey(PERSON_KEY), String(pid));
    } catch {}
  };

  // ── Endpoint helpers (podcast episode vs audiobook differ in path) ──
  const posUrl = (item) => {
    const pid = getPerson();
    const q = `device_id=${encodeURIComponent(clientId())}` + (pid != null ? `&person_id=${pid}` : '');
    if (item.kind === 'podcast') return { get: `/api/podcasts/positions/${item.itemId}?${q}`, post: `/api/podcasts/positions/${item.itemId}` };
    if (item.kind === 'audiobook') return { get: `/api/audiobooks/${item.itemId}/position?${q}`, post: `/api/audiobooks/${item.itemId}/position` };
    return null;
  };

  const fetchPosition = async (item) => {
    const u = posUrl(item);
    if (!u) return null;
    try { return await apiGet(u.get); } catch { return null; }
  };
  // `positionSec` is the place in the ITEM; a folder book's file items
  // carry their start in the book (meta.offsetSec), and the server keeps
  // one place per book.
  const savePosition = async (item, positionSec, speed) => {
    const u = posUrl(item);
    if (!u) return;
    const offset = (item.meta && item.meta.offsetSec) || 0;
    const body = { device_id: clientId(), position_sec: Math.round(offset + positionSec) };
    const pid = getPerson();
    if (pid != null) body.person_id = pid;
    if (speed != null) body.speed = speed;
    try { await apiPost(u.post, body); } catch {}
  };

  // Forget the "listening as" pick (a device marked a shared screen).
  const forgetPick = () => { try { localStorage.removeItem(_playerKey(PERSON_KEY)); } catch {} };

  return { clientId, getPerson, setPerson, explicitPerson, devicePerson, forgetPick,
           fetchPosition, savePosition };
})();

/* ═══════════════════════════════════════════════════════════════════════
 * Listening history (V051, Up next P1, 2026-11-12). Each LIBRARY song this
 * browser plays is one row on the server, written when it ends:
 *   track_id, this browser's id, when it started, how long it really
 *   played (wall clock while playing; a pause or a seek adds nothing, and
 *   a song that runs to its end is NOT padded up to its length: owner
 *   decision 2026-11-14, count real time), its length, and how it ended:
 *   `finished` when it ran to its own end or at 90 % or more, else `skipped` (next,
 *   or a queue row picked) or `stopped` (stop, a new play, casting to a
 *   room, the page closed).
 * Whose it is: the "listening as" person when one was picked, "nobody" as
 * picked, else the server's own answer (the person this browser is
 * claimed by, unless it is a shared screen). The same rule as the rooms
 * (domovoi/music_listens.py outcome_for).
 *
 * Rows wait in a small outbox in localStorage and go to POST
 * /api/music/listens in batches: a few seconds after a song ends, when the
 * browser comes back online, and on pagehide (a keepalive fetch, which can
 * carry the household token; sendBeacon can't set a header). An unsent
 * row survives a reload; the server drops rows more than 7 days old. Only
 * a refused BATCH SHAPE (a 4xx other than 401/403/408/429) drops rows here.
 * Streams, podcasts, audiobooks and files outside the library are never
 * logged. Nothing is sent from a browser that isn't paired.
 * ═══════════════════════════════════════════════════════════════════════ */
const ListenLog = (() => {
  const OUTBOX_KEY = 'domovoi-listen-outbox';
  const OUTBOX_MAX = 500;
  const BATCH = 200;
  const PAGEHIDE_BATCH = 100;   // a keepalive body is capped at 64 KB
  const FINISHED_SHARE = 0.9;
  const KEPT_ERRORS = [401, 403, 408, 429];
  let cur = null;   // { uid, trackId, startedAt, played, since, duration, skipped }
  let timer = null;
  let sending = false;

  const load = () => {
    try { const v = JSON.parse(localStorage.getItem(_playerKey(OUTBOX_KEY)) || '[]'); return Array.isArray(v) ? v : []; }
    catch { return []; }
  };
  const save = (rows) => {
    try { localStorage.setItem(_playerKey(OUTBOX_KEY), JSON.stringify(rows.slice(-OUTBOX_MAX))); } catch {}
  };
  // Remove exactly the rows a flush sent, by their uid: a song that ended
  // while that flush was on its way is not dropped with them.
  const dropSent = (uids) => {
    const gone = new Set(uids);
    save(load().filter((r) => !gone.has(r.uid)));
  };
  const newUid = () => `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
  const outcome = (played, duration, skipped, ended) => {
    if (ended) return 'finished';
    if (duration > 0 && played >= FINISHED_SHARE * duration) return 'finished';
    return skipped ? 'skipped' : 'stopped';
  };
  const playedNow = () => {
    if (!cur) return 0;
    return cur.played + (cur.since != null ? (Date.now() - cur.since) / 1000 : 0);
  };

  /* The song now playing here: `item` (a library one, or anything else),
   * and whether it is playing. Called on every change of item or status;
   * the same item again only moves the clock. */
  const follow = (item, playing, durationSec) => {
    const lib = item && item.kind === 'library' && item.trackId != null ? item : null;
    if (cur && (!lib || lib.uid !== cur.uid)) close();
    if (!lib) return;
    if (!cur) {
      cur = { uid: lib.uid, trackId: lib.trackId, startedAt: new Date().toISOString(),
              played: 0, since: null, duration: lib.durationSec || null, skipped: false,
              origin: lib.origin || 'explicit', sessionId: lib.sessionId || null };
    }
    // Up next: the session can arrive after the song started.
    if (lib.sessionId && !cur.sessionId) cur.sessionId = lib.sessionId;
    if (durationSec > 0 && Number.isFinite(durationSec)) cur.duration = durationSec;
    if (playing && cur.since == null) cur.since = Date.now();
    if (!playing && cur.since != null) { cur.played = playedNow(); cur.since = null; }
  };
  // The song now playing was skipped (next, a queue row picked).
  const skip = () => { if (cur) cur.skipped = true; };
  // The song now playing has ended, however. `natural`: it ran to its end.
  const close = (natural = false) => {
    if (!cur) return;
    // The time really heard: a natural end doesn't pad it up to the length
    // (a seek to the last seconds isn't listening).
    let played = playedNow();
    const duration = cur.duration || 0;
    if (duration > 0) played = Math.min(played, duration);
    const row = {
      uid: newUid(),
      track_id: cur.trackId, device_id: DeviceIdentity.id(), started_at: cur.startedAt,
      played_sec: Math.round(played), outcome: outcome(played, duration, cur.skipped && !natural, natural),
    };
    if (duration > 0) row.duration_sec = Math.round(duration);
    // An Up next session's song: the server feeds it back to the session.
    if (cur.sessionId) row.session_id = cur.sessionId;
    if (cur.origin === 'auto' || cur.origin === 'list') row.origin = cur.origin;
    // A shared screen's songs are the household's (the server says so too).
    let shared = false;
    try { shared = !!(DeviceIdentity.sharedScreen && DeviceIdentity.sharedScreen() === true); } catch {}
    const picked = shared ? undefined : SpokenAudio.explicitPerson();
    if (picked === 'none') row.as_household = true;
    else if (picked !== undefined) row.listener_person_id = picked;
    cur = null;
    if (played < 1) return;
    const rows = load();
    rows.push(row);
    save(rows);
    clearTimeout(timer);
    timer = setTimeout(() => flush(), 5000);
  };

  const paired = () => {
    try { return typeof Auth === 'undefined' || !!(Auth.isPaired() || Auth.isLoggedIn()); }
    catch { return false; }
  };
  /* Send what waits, through apiFetch with `noPrompt` (nobody pressed
   * anything, so a refusal never opens a prompt). `keepalive` (the page
   * is being hidden or closed): one smaller batch, a fetch the browser
   * finishes after the page has gone; the answer, if it comes, clears
   * what it took. */
  const flush = async ({ keepalive = false } = {}) => {
    if (sending || !paired()) return;
    const rows = load();
    if (!rows.length) return;
    const batch = rows.slice(0, keepalive ? PAGEHIDE_BATCH : BATCH);
    const uids = batch.map((r) => r.uid);
    // The uid is this outbox's own; the server isn't sent it.
    const body = JSON.stringify({ listens: batch.map((r) => { const o = Object.assign({}, r); delete o.uid; return o; }) });
    sending = !keepalive;
    try {
      await apiFetch('/api/music/listens', { method: 'POST', body, noPrompt: true, keepalive });
      dropSent(uids);
      if (!keepalive && load().length) setTimeout(() => flush(), 1000);
    } catch (e) {
      const st = e && e.status;
      // A batch the server can't take as it is would fail forever: drop it.
      if (st >= 400 && st < 500 && !KEPT_ERRORS.includes(st)) dropSent(uids);
    } finally { if (!keepalive) sending = false; }
  };

  /* Listen for the page going away and the network coming back once this
   * browser has played (or has left unsent) a library song: not at load,
   * so a page that never plays music adds no handlers. */
  let armed = false;
  const arm = () => {
    if (armed) return;
    armed = true;
    try {
      window.addEventListener('online', () => flush());
      window.addEventListener('pagehide', () => { close(); flush({ keepalive: true }); });
      document.addEventListener('visibilitychange', () => {
        if (document.visibilityState === 'hidden') flush({ keepalive: true });
      });
    } catch { /* no window (a test harness) */ }
  };
  // What an earlier visit left behind goes out a little after load.
  try {
    setTimeout(() => { if (load().length) { arm(); flush(); } }, 8000);
  } catch { /* no timers */ }

  return { follow: (...a) => { if (a[0] && a[0].kind === 'library') arm(); return follow(...a); },
           skip, close, flush, outbox: load };
})();

/* Build a generic queue item from a downloaded podcast episode row.
 * `artwork` is the server path of the show's stored artwork (fix B11); a
 * remote URL is dropped, so the media session never makes the browser
 * fetch a publisher's image. */
const itemFromEpisode = (ep, showTitle, artwork) => ({
  uid: `pod-${ep.id}-${Math.random().toString(36).slice(2, 7)}`,
  kind: 'podcast',
  itemId: ep.id,
  trackId: null,
  title: ep.title || 'episode',
  artist: showTitle || 'podcast',
  album: showTitle || '',
  src: absMedia(`/api/podcasts/episodes/${ep.id}/audio`),
  coverUrl: (typeof artwork === 'string' && artwork.startsWith('/api/')) ? absMedia(artwork) : null,
  durationSec: ep.duration_sec ?? null,
  seekable: true,
  cacheable: true,
  chapters: ep.chapters || null,
  meta: { itemType: 'podcast_episode' },
});

/* Build a generic queue item from an audiobook row (single-file books). */
const itemFromBook = (book) => ({
  uid: `book-${book.id}-${Math.random().toString(36).slice(2, 7)}`,
  kind: 'audiobook',
  itemId: book.id,
  trackId: null,
  title: book.title || 'audiobook',
  artist: book.author || '',
  album: book.narrator || '',
  src: absMedia(`/api/audiobooks/${book.id}/audio`),
  coverUrl: absMedia(book.cover_url || book.artwork) || null,
  durationSec: book.duration_sec ?? null,
  seekable: true,
  cacheable: true,
  chapters: book.chapters || null,
  meta: { itemType: 'audiobook' },
});

/* The queue items an audiobook plays as: a per-chapter FOLDER book is one
 * item per file (the audio route serves it file by file, `?file=`), in
 * order, each knowing where it starts in the book (meta.offsetSec) so the
 * book keeps ONE resume position; a single-file book is itemFromBook.
 * Before 2026-10-20 a folder book was one item with no `?file=` and the
 * server refused it (400): it never played. */
const itemsFromBook = (book) => {
  const files = book && book.is_folder && Array.isArray(book.files)
    ? book.files.filter((f) => f && f.file) : [];
  if (!files.length) return [itemFromBook(book)];
  const tag = Math.random().toString(36).slice(2, 7);
  return files.map((f, i) => ({
    uid: `book-${book.id}-${i}-${tag}`,
    kind: 'audiobook',
    itemId: book.id,
    trackId: null,
    title: f.title || f.file,
    artist: book.author || '',
    album: book.title || '',
    src: absMedia(`/api/audiobooks/${book.id}/audio?file=${encodeURIComponent(f.file)}`),
    coverUrl: absMedia(book.cover_url || book.artwork) || null,
    durationSec: f.duration_sec ?? null,
    seekable: true,
    cacheable: true,
    chapters: null,
    meta: { itemType: 'audiobook', offsetSec: f.start_sec || 0 },
  }));
};

/* ═══════════════════════════════════════════════════════════════════════
 * Listen along (the dashboard's half of the phones' 1.5.0 feature).
 *
 * This browser plays a room's LIVE stream (the room's own music player,
 * MP3) while the room plays on. The house does the following of the room
 * (domovoi/music_listeners.py, the same routes the phones use): nothing
 * here ever sends the room a command unless a person presses one of the
 * bar's previous / pause / next buttons, as on the phones.
 *
 * Staying in step: a live stream carries every skip, seek and pause as it
 * happens (a paused room's stream is silence), so there is no clock to
 * agree on. What can drift is this browser's own buffer: more than
 * LA_BEHIND_SEC buffered ahead of what is heard is jumped over (to
 * LA_LAND_SEC behind the newest), at most once per LA_JUMP_GAP_MS, so an
 * ordinary buffer never stutters.
 *
 * It plays on a plain <audio> element of its own, not the player's Web
 * Audio graph: the graph needs the stream to allow cross-origin reads
 * (another port), stops with a suspended AudioContext on a locked phone,
 * and the equalizer is not one of the controls listening along has.
 * ═══════════════════════════════════════════════════════════════════════ */
const LA_TICK_MS = 3000;
const LA_HEARTBEAT_SEC = 15;
const LA_BEHIND_SEC = 4;
const LA_BEHIND_ON_RETURN_SEC = 3;
const LA_LAND_SEC = 1.5;
const LA_REOPEN_BEHIND_SEC = 10;
const LA_JUMP_GAP_MS = 20000;
const LA_STUCK_TICKS = 4;
const LA_RETRY_MS = [1000, 2000, 4000, 8000];
const LA_GIVE_UP_AFTER = 4;           // failures of a stream that never played
/* A browser the house forgot joins again by itself only this soon after it
 * was last heard: hours later (a laptop that slept) nothing should start. */
const LA_REJOIN_WITHIN_MS = 5 * 60 * 1000;
const LA_BEAT_GIVEN_UP_MS = 30000;    // a heartbeat that never answered
const LA_GONE_MS = 60000;             // silent this long, the house has dropped it
/* A hundredth of a second of silence, played inside the tap: a phone
 * browser only lets an element make sound if a tap started it, and the
 * house's answer comes after the tap is over. */
const LA_SILENCE = 'data:audio/wav;base64,'
  + 'UklGRnQAAABXQVZFZm10IBAAAAABAAEAQB8AAEAfAAABAAgAZGF0YVAAAACAgICA'
  + 'gICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICA'
  + 'gICAgICAgICAgICAgICAgICAgICAgICAgICAgA==';

/* The household, not a guest: the listen routes are the device tier's
 * (`require_device`): a paired browser, a signed-in admin, or a box not
 * set up yet. A dashboard cookie alone is refused there, so it doesn't
 * count here. */
const _laAllowed = () => {
  try {
    if (typeof Auth === 'undefined') return false;
    if (Auth.status && Auth.status.setup_complete === false) return true;
    return !!((Auth.isPaired && Auth.isPaired()) || (Auth.isLoggedIn && Auth.isLoggedIn()));
  } catch { return false; }
};
/* The house's stream is plain http on the music player's own port: a
 * dashboard opened over https can't play it, and neither can a browser
 * with no MP3. */
const _laCanPlayHere = () => {
  try {
    if (typeof Audio !== 'function') return false;
    if (window.location && window.location.protocol === 'https:') return false;
    const probe = typeof document !== 'undefined' && document.createElement
      ? document.createElement('audio') : null;
    return !(probe && probe.canPlayType && probe.canPlayType('audio/mpeg') === '');
  } catch { return false; }
};
/* The stream URL, only if it is this house's (the phones' rule, R7-APP-2):
 * http, on the host this page reaches the house by. */
const _laHouseStream = (raw) => {
  if (!raw) return null;
  try {
    const page = new URL(API_BASE || window.location.href, window.location.href);
    const u = new URL(raw);
    return u.protocol === 'http:' && u.hostname.toLowerCase() === page.hostname.toLowerCase()
      ? u.href : null;
  } catch { return null; }
};
/* A listen-along call: never opens a pairing prompt over the music. */
const _laCall = (verb, body, extra) => (typeof apiFetch === 'function'
  ? apiFetch(`/api/music/listen/${verb}`,
             { method: 'POST', body: JSON.stringify(body), noPrompt: true, quiet: true, ...extra })
  : apiPost(`/api/music/listen/${verb}`, body));
const _laSaid = (e) => (e && e.detail && e.detail.detail && typeof e.detail.detail === 'object'
  ? e.detail.detail : {});

/* One per PlaybackProvider. `hooks`: onState(state|null), onNotice(text),
 * beforeStart() (quiet this browser's own player), level() (the player's
 * volume, 0 when muted). Its methods never change identity. */
const _laController = (hooks) => {
  let s = null;            // what the bar shows; null: not listening
  let el = null;
  let gen = 0;             // bumped by every join and end: older work stops
  let chain = Promise.resolve();   // joins and leaves reach the house in order
  let timer = null;
  let retryTimer = null;
  let failures = 0;
  let everPlayed = false;
  let lastBeat = 0;
  let lastHeard = 0;       // the last answer that said "listening"
  let beating = 0;         // when the heartbeat in flight was sent
  let asked = 0;           // room readings are numbered; an older one that
  let shown = 0;           // answers late is dropped
  let beatMs = LA_HEARTBEAT_SEC * 1000;
  let rejoined = false;
  let rejoinedAt = 0;
  let held = false;        // muted until the house says it is still listening
  let lastTick = 0;
  let lastJump = 0;
  let lastTime = -1;
  let stuck = 0;
  let settable = true;
  let tabs = null;
  let takenOver = false;

  const set = (next) => { s = next; hooks.onState(next); };
  const patch = (change) => { if (s) set(Object.assign({}, s, change)); };
  const device = () => DeviceIdentity.id();

  const element = () => {
    if (el) return el;
    el = new Audio();
    el.preload = 'none';
    // iOS keeps its own volume: a slider there would do nothing.
    try { el.volume = 0.5; settable = el.volume === 0.5; } catch { settable = false; }
    const live = () => !!(s && s.phase === 'on');
    el.addEventListener('playing', () => {
      if (!live()) return;
      failures = 0;
      everPlayed = true;
      patch({ reconnecting: held, needsTap: false });
    });
    // A background tab's timers can be slowed to one a minute, past what
    // the house waits for; the sound arriving is not slowed.
    el.addEventListener('timeupdate', () => {
      if (!live()) return;
      // Just woken: the sound can run before the tick does.
      if (Date.now() - lastTick > LA_GONE_MS) hush();
      if (Date.now() - lastBeat >= beatMs) beat();
    });
    el.addEventListener('error', () => { if (live()) dropped(); });
    el.addEventListener('ended', () => { if (live()) dropped(); });   // a live stream has no end
    // Paused by something else (a call, headphones pulled out, another
    // app): say so, with a button that plays again. The room plays on.
    el.addEventListener('pause', () => {
      if (live() && el.paused && !el.ended && !el.error) patch({ needsTap: true });
    });
    return el;
  };
  const level = () => {
    if (!el) return;
    const v = hooks.level();
    try { el.muted = held || v === 0; if (v > 0) el.volume = v; } catch {}
  };
  const release = () => {
    if (!held) return;
    held = false;
    level();
    patch({ reconnecting: false });
  };
  const play = () => {
    const p = el && el.play();
    if (p && p.catch) {
      p.catch((e) => {
        // Refused without a tap; any other failure comes as 'error'.
        if (e && e.name === 'NotAllowedError' && s && s.phase === 'on') patch({ needsTap: true });
      });
    }
  };
  const quiet = () => {
    if (!el) return;
    try { el.pause(); } catch {}
    try { el.removeAttribute('src'); el.load(); } catch {}
  };
  const open = (url) => {
    element();
    el.src = url;          // a new connection starts at the live edge
    lastTime = -1; stuck = 0;
    level();
    // Paused by something else: nothing sounds again until the tap.
    if (!(s && s.needsTap)) play();
  };

  const clearRetry = () => { if (retryTimer) clearTimeout(retryTimer); retryTimer = null; };
  const dropped = () => {
    if (retryTimer || !s || s.phase !== 'on') return;
    failures += 1;
    if (!everPlayed && failures >= LA_GIVE_UP_AFTER) {
      end({ message: `This browser couldn't play the music from ${s.name}.` });
      return;
    }
    patch({ reconnecting: true });
    const mine = gen;
    retryTimer = setTimeout(() => {
      retryTimer = null;
      if (mine === gen && s) open(s.url);
    }, LA_RETRY_MS[Math.min(failures, LA_RETRY_MS.length) - 1]);
  };

  /* Catch up when this browser has fallen behind the room. */
  const catchUp = (behindSec) => {
    if (!el || el.paused || !el.buffered || !el.buffered.length) return;
    const newest = el.buffered.end(el.buffered.length - 1);
    const behind = newest - el.currentTime;
    if (!(behind > behindSec) || Date.now() - lastJump < LA_JUMP_GAP_MS) return;
    if (el.seekable && el.seekable.length) {
      lastJump = Date.now();
      try { el.currentTime = newest - LA_LAND_SEC; } catch {}
    } else if (behind > LA_REOPEN_BEHIND_SEC) {
      lastJump = Date.now();
      open(s.url);
    }
  };

  // Something else answers at the house's address: stop listening to it.
  if (typeof House !== 'undefined' && House.onState) {
    House.onState((gone) => { if (gone) end({ tell: false }); });
  }

  const stopTimers = () => {
    if (timer) clearInterval(timer);
    timer = null;
    clearRetry();
  };
  const end = ({ tell = true, message = null } = {}) => {
    if (!s) return;
    gen += 1;
    stopTimers();
    quiet();
    set(null);
    if (tell) {
      const id = device();
      // Nothing to undo if the house doesn't hear it: it drops a listener
      // with no heartbeat within 60 s.
      chain = chain.then(() => _laCall('leave', { device_id: id })).catch(() => {});
    }
    if (message) hooks.onNotice(message);
  };

  const apply = (a) => {
    const url = _laHouseStream(a.stream_url);
    const moved = !!url && url !== s.url;
    if (a.stream_url && !url) return;     // not the house's: nothing of it is kept
    // The room the house says this is (its queue handed on): the bar and
    // its buttons name the same one.
    if (a.room_id && a.room_id !== s.room) patch({ room: a.room_id, name: a.room_id });
    patch({
      host: a.host_room || s.host,
      url: url || s.url,
      state: a.state || s.state,
      listeners: a.listeners || s.listeners,
    });
    // The music moved to another room's player: play that one's stream.
    if (moved) { clearRetry(); open(url); readRoom(); }
  };
  const beat = () => {
    if (!s || s.phase !== 'on' || (beating && Date.now() - beating < LA_BEAT_GIVEN_UP_MS)) {
      return Promise.resolve();
    }
    beating = Date.now();
    lastBeat = beating;
    const mine = gen;
    const room = s.room;
    return _laCall('heartbeat', { device_id: device() }).then(async (a) => {
      // (An answer that arrives after a move is about the room left.)
      if (mine !== gen || !s || !a || s.room !== room) return;
      if (a.listening) { rejoined = false; lastHeard = Date.now(); release(); apply(a); return; }
      // Once, and again only when the last time was long enough ago to be
      // another gap (not the house refusing to keep this browser). Not for
      // a hidden tab waiting for a tap (headphones pulled): it plays
      // nothing, and joining again would keep it on the room's list.
      const left = !!s.needsTap && typeof document !== 'undefined' && !!document.hidden;
      if (a.reason === 'not_listening' && !left && (!rejoined || Date.now() - rejoinedAt >= LA_GONE_MS)
          && Date.now() - lastHeard < LA_REJOIN_WITHIN_MS) {
        // The house forgot this browser (asleep too long, a restart): join
        // again, quietly, once.
        rejoined = true;
        rejoinedAt = Date.now();
        // In line with the joins and leaves: a Leave or another room picked
        // meanwhile reaches the house after it.
        const sent = chain.then(() => (mine === gen && s && s.room === room
          ? _laCall('join', { room_id: room, device_id: device() }).catch(() => null) : null));
        chain = sent.then(() => {}, () => {});
        const again = await sent;
        // (Moved to another room meanwhile: this answer is not about it.)
        if (mine !== gen || !s || s.room !== room) return;
        if (again && _laHouseStream(again.stream_url)) {
          lastHeard = Date.now(); release(); apply(again); return;
        }
      }
      end({ tell: false,
            message: a.reason === 'not_listening' ? "This browser isn't listening along any more."
              : (a.message || `The music in ${s.name} stopped.`) });
    }).catch((e) => {
      // No answer: keep the music and try again. Refused: it is over.
      // (Held silent after a sleep, it stays so and asks again at once.)
      if (mine === gen && held) lastBeat = Date.now() - beatMs + LA_TICK_MS;
      if (mine === gen && s && e && (e.status === 401 || e.status === 403)) {
        end({ tell: false,
              message: "This browser isn't connected to the house any more, so it stopped listening along." });
      }
    }).finally(() => { beating = 0; });
  };

  /* How far what is heard here runs behind the stream, in seconds: what
   * this browser has received and not yet played. null: it can't say. */
  const behindSec = () => {
    if (!el || !el.buffered || !el.buffered.length) return null;
    const behind = el.buffered.end(el.buffered.length - 1) - el.currentTime;
    return behind >= 0 && behind < 30 ? behind : null;
  };

  /* The bar's song and progress, and the room's play / pause, as the
   * room's card shows them. */
  const readRoom = () => {
    if (!s || s.phase !== 'on') return Promise.resolve();
    const mine = gen;
    const host = s.host;
    const n = ++asked;
    return apiGet('/api/music/now-playing').then((rows) => {
      if (mine !== gen || !s || s.host !== host || n < shown) return;
      shown = n;
      const np = (rows || []).find((r) => r && r.room_id === host);
      if (!np) return;
      // Stopped: the house says so, and why, on the heartbeat.
      if (np.state !== 'play' && np.state !== 'pause') { beat(); return; }
      // What the lyrics follow: the room's clock as heard HERE. A paused
      // room has nothing left on the way.
      const behind = np.state === 'play' ? behindSec() : 0;
      patch({
        np: {
          room_id: host, track_id: np.track_id == null ? null : np.track_id, state: np.state,
          elapsed_sec: (Number(np.elapsed_sec) || 0) - (behind || 0),
          duration_sec: (np.song && np.song.duration_sec) || null, readAt: _roomClock(),
        },
        measured: s.measured || behind != null,
        state: np.state,
        title: (np.song && np.song.title) || null,
        artist: (np.song && np.song.artist) || null,
        elapsedSec: Number(np.elapsed_sec) || 0,
        durationSec: (np.song && np.song.duration_sec) || 0,
        trackId: np.track_id == null ? null : np.track_id,
      });
    }).catch(() => {});
  };

  /* So long unheard that the house has dropped this browser (the computer
   * slept): say so, and sound nothing until the house has answered. */
  const hush = () => {
    if (Date.now() - lastHeard <= LA_GONE_MS) return;
    held = true;
    level();
    patch({ reconnecting: true });
  };

  const tick = () => {
    if (!s || s.phase !== 'on') return;
    // A long gap between ticks: the computer slept with the page in front.
    if (Date.now() - lastTick > LA_GONE_MS) hush();
    lastTick = Date.now();
    if (Date.now() - lastBeat >= beatMs) beat();
    readRoom();
    if (!el || el.paused || retryTimer) return;
    // A stream that stopped arriving without saying so (Wi-Fi gone).
    stuck = el.currentTime === lastTime ? stuck + 1 : 0;
    lastTime = el.currentTime;
    if (stuck >= LA_STUCK_TICKS) { stuck = 0; dropped(); return; }
    catchUp(LA_BEHIND_SEC);
  };

  const listen = (room, name, after = null) => {
    takenOver = false;
    if (!room || (s && s.room === room)) return chain;
    const before = s && s.phase === 'on' ? s : null;
    const mine = ++gen;
    held = false;
    stopTimers();
    element();
    // In the tap, a mute left from a sleep would spoil it (open() sets the
    // person's own again). A room still playing keeps theirs.
    if (before) level();
    else { try { el.muted = false; } catch {} }
    if (!before) {
      // Inside the tap, before anything is awaited.
      el.src = LA_SILENCE;
      const p = el.play();
      if (p && p.catch) p.catch(() => {});
      set({ phase: 'joining', room, name: name || room, host: room, url: null, state: 'play' });
    }
    chain = Promise.all([chain, after]).then(async () => {
      if (mine !== gen) return;
      let a = null;
      try { a = await _laCall('join', { room_id: room, device_id: device() }); }
      catch (e) {
        if (mine !== gen) return;
        const said = _laSaid(e);
        hooks.onNotice(said.code === 'too_many_listeners' ? 'Too many devices are listening along already.'
          : (said.message || `Couldn't listen along in ${name || room}.`));
        // A refused move leaves it listening where it was.
        if (before) resume(before); else { quiet(); set(null); }
        return;
      }
      if (mine !== gen) {
        // Left (or something else started) while the house was answering:
        // it has this browser as a listener now. (Not when another tab took
        // over: the listener is that tab's now.)
        if (!takenOver) await _laCall('leave', { device_id: device() }).catch(() => {});
        return;
      }
      const url = _laHouseStream(a && a.stream_url);
      if (!url) {
        set(before || { room, name: name || room });
        end({ message: `Couldn't listen along in ${name || room}.` });
        return;
      }
      hooks.beforeStart();
      failures = 0; everPlayed = false; rejoined = false;
      const hb = Number(a.heartbeat_sec);
      beatMs = 1000 * (hb > 0 ? Math.min(30, Math.max(5, hb)) : LA_HEARTBEAT_SEC);
      lastBeat = Date.now();
      lastHeard = lastBeat;
      lastTick = lastBeat;
      set({
        phase: 'on', room, name: name || room, host: a.host_room || room, url,
        state: a.state || 'play', listeners: a.listeners || [],
        title: null, artist: null, elapsedSec: 0, durationSec: 0, trackId: null, np: null, measured: false,
        reconnecting: false, needsTap: false, volumeSettable: settable,
      });
      open(url);
      timer = setInterval(tick, LA_TICK_MS);
      try { if (tabs) tabs.postMessage('took'); } catch {}
      readRoom();
    });
    return chain;
  };
  // A refused move to another room: go on with the one before.
  const resume = (before) => {
    set(before);
    timer = setInterval(tick, LA_TICK_MS);
    // A reconnect that was waiting went with the timers.
    if (before.reconnecting) open(before.url);
  };

  /* Previous, pause, resume and next act on the room that has the music,
   * as on the phones: every room of its queue hears them. */
  const control = (verb) => {
    if (!s || s.phase !== 'on') return Promise.resolve();
    const host = s.host;
    return _roomControl(verb, host).then(
      () => { if (verb === 'pause') patch({ state: 'pause' }); if (verb === 'resume') patch({ state: 'play' }); },
      () => { hooks.onNotice(`That didn't reach ${host}. Try again.`); });
  };

  /* The page came back to the front: ask the house now, and catch up. */
  const returned = () => {
    if (!s || s.phase !== 'on') return;
    hush();
    beat();
    readRoom();
    if (el && (el.error || el.ended)) { clearRetry(); open(s.url); return; }
    if (el && el.paused) { if (!s.needsTap) play(); return; }
    lastJump = 0;
    catchUp(LA_BEHIND_ON_RETURN_SEC);
  };

  /* The tab is closing (or reloading): say so now, rather than leave this
   * browser on the room's list until the house gives up on it. */
  const gone = () => {
    if (!s) return;
    const id = device();
    end({ tell: false });
    // keepalive: the browser finishes it after the page has gone.
    _laCall('leave', { device_id: id }, { keepalive: true }).catch(() => {});
  };

  // This browser is ONE listener to the house: a second tab that starts
  // listening takes over from this one.
  try {
    if (typeof BroadcastChannel === 'function') {
      tabs = new BroadcastChannel('domovoi-listen-along');
      tabs.onmessage = () => { takenOver = true; end({ tell: false }); };
    }
  } catch {}

  return {
    listen,
    end,
    control,
    returned,
    gone,
    readRoom,
    // Inside a tap: play again after something else paused it.
    tapToHear: () => { if (s && s.phase === 'on') { patch({ needsTap: false }); if (el.error || el.ended) open(s.url); else play(); } },
    level,
    active: () => !!s,
    element: () => el,
    close: () => { stopTimers(); quiet(); try { if (tabs) tabs.close(); } catch {} },
  };
};

/* "Listen along" on a room that is playing (or "Leave" while this browser
 * listens to it). Nothing at all where it couldn't work: a guest, a quiet
 * room, a browser that can't play the stream. */
const ListenAlongButton = ({ np, name = null, className = '' }) => {
  const p = usePlayback();
  if (!np || !p || !p.canListenTo) return null;
  const who = name || np.room_id;
  const l = p.listening;
  if (l && (l.room === np.room_id || (l.phase === 'on' && l.host === np.room_id))) {
    return (
      <div className={className}>
        <Button variant="secondary" icon="headphones" onClick={p.stopListening}
                aria-label={`stop listening along with ${who}`} title={`stop listening along with ${who}`}>
          Leave
        </Button>
      </div>
    );
  }
  if (!p.canListenTo(np)) return null;
  return (
    <div className={className}>
      <Button variant="secondary" icon="headphones" onClick={() => { p.listenTo(np.room_id, who); }}
              aria-label={`Listen along with ${who}`} title={`hear ${who} here too; it keeps playing`}>
        Listen along
      </Button>
    </div>
  );
};

/* The docked bar while listening along: what it is, the room's song,
 * previous / pause / next (they act on the room, as on the phones), this
 * browser's volume, and Leave. */
const ListenAlongBar = ({ p, lyrics = false, showLyrics = false, onLyrics = null }) => {
  const l = p.listening;
  const joining = l.phase === 'joining';
  const what = joining ? `Joining ${l.name}…`
    : l.reconnecting && !l.needsTap ? 'Reconnecting…'
      : `Listening along with ${l.name}`;
  const paused = l.state === 'pause';
  const dur = l.durationSec || 0;
  const pct = dur > 0 ? Math.min(100, ((l.elapsedSec || 0) / dur) * 100) : 0;
  return (
    <div className="mini-player mp-listen" role="region" aria-label="listening along">
      <div className="mp-line mp-phone" aria-hidden="true"><span style={{ width: `${pct}%` }}/></div>
      <div className="mp-info">
        <CoverTile item={{ coverUrl: l.trackId != null && typeof libraryCoverUrl === 'function'
          ? libraryCoverUrl(l.trackId) : null }} size={44}/>
        <span className="mp-text">
          <span className="mp-title">{l.title || what}</span>
          <span className="mp-sub mono" role="status">
            <span style={{ color: 'var(--brand-ink)' }}>{l.title ? what : (l.artist || '')}</span>
            {l.title && l.artist ? ` · ${l.artist}` : ''}
            {paused && !joining ? ' · paused' : ''}
          </span>
        </span>
      </div>
      <div className="mp-center">
        <div className="mp-transport">
          {l.needsTap ? (
            <button className="btn btn-primary" onClick={p.tapToHear}>
              <Icon name="volume-2" size={14}/> Tap to hear
            </button>
          ) : !joining && (
            <>
              <button className="btn btn-ghost btn-icon mp-desk" onClick={() => p.listenControl('previous')}
                      title={`previous song in ${l.name}`} aria-label={`previous song in ${l.name}`}>
                <Icon name="skip-back" size={14}/>
              </button>
              <button className="btn btn-primary btn-icon mp-play"
                      onClick={() => p.listenControl(paused ? 'resume' : 'pause')}
                      title={`${paused ? 'resume' : 'pause'} ${l.name}`} aria-label={`${paused ? 'resume' : 'pause'} ${l.name}`}>
                <Icon name={paused ? 'play' : 'pause'} size={16}/>
              </button>
              <button className="btn btn-ghost btn-icon" onClick={() => p.listenControl('skip')}
                      title={`next song in ${l.name}`} aria-label={`next song in ${l.name}`}>
                <Icon name="skip-forward" size={14}/>
              </button>
            </>
          )}
        </div>
      </div>
      <div className="mp-side">
        {/* At every width: there is no expanded player while listening. */}
        {lyrics && (
          <IconButton name="mic-vocal" title="lyrics" aria-label="lyrics" aria-pressed={showLyrics}
                      onClick={onLyrics} style={showLyrics ? { color: 'var(--brand-ink)' } : undefined}/>
        )}
        <div className="mp-side-desk mp-desk">
          <div className="mp-vol">
            <IconButton name={p.muted || p.volume === 0 ? 'volume-x' : 'volume-2'} onClick={p.toggleMute}
                        title={p.muted ? 'unmute' : 'mute'} aria-label={p.muted ? 'unmute' : 'mute'}/>
            {l.volumeSettable !== false && (
              <input type="range" min={0} max={1} step={0.01} value={p.muted ? 0 : p.volume}
                     aria-label="volume" onChange={(e) => p.setVolume(Number(e.target.value))}
                     style={{ width: 70 }}/>
            )}
          </div>
          {!joining && typeof openRoomQueue === 'function' && (
            <IconButton name="list-music" onClick={() => openRoomQueue(l.host)}
                        title={`${l.name}'s queue`} aria-label={`${l.name}'s queue`}/>
          )}
        </div>
        <button className="btn btn-ghost" onClick={p.stopListening}
                title={`stop listening along with ${l.name}`} aria-label={`stop listening along with ${l.name}`}>
          Leave
        </button>
      </div>
    </div>
  );
};

/* ═══════════════════════════════════════════════════════════════════════
 * Playback context + provider.
 * ═══════════════════════════════════════════════════════════════════════ */

/* Safe default so pages that call usePlayback() before the provider is
 * mounted (e.g. during the pre-integration window, or a page rendered
 * outside the shell in a test) don't crash — they see `available:false`
 * and hide the browser-player affordances. */
const _noop = () => {};

/* Casting to a room hands the server library track ids; a room plays from the
 * domovoi's own library, so podcasts and audiobooks (no library id) stay in
 * the browser. The room starts on the FIRST id sent, so callers pass the
 * queue from the current item on, never the whole queue. An error carrying
 * `castRefused` says why nothing went, in words for the person. */
const _castTrackIds = (items) => (items || [])
  .filter((it) => it && it.kind === 'library' && it.trackId != null)
  .map((it) => it.trackId);
/* A plugin's live item (a radio station) its plugin can start in a room by
 * itself: the source's `room_play_template` (SDK 1.10, seeded by index.html
 * from the plugin manifest) with the item's id filled in. The room is sent
 * that one item, by the plugin's own route, with `{ room_id }`. Null for
 * anything else, so a library song still goes as track ids. */
const _castRoomPlayPath = (item) => {
  if (!item || item.kind === 'library' || item.itemId == null) return null;
  const src = (window.DomovoiPlayerSources || {})[item.kind];
  const tpl = src && src.room_play_template;
  if (!tpl) return null;
  const path = tpl.replace('{id}', encodeURIComponent(item.itemId));
  // PLG-13: the filled-in path must be what the browser will POST to,
  // under the plugin's own prefix (an id of ".." is a dot segment too).
  // A browser resolves "." and ".." segments (and their %2e spellings), and
  // treats a backslash as a slash: none may be in the path it POSTs to.
  const own = `/api/plugins/${src.plugin}/`;
  const bad = (seg) => seg === '.' || seg === '..' || /%2e/i.test(seg) || seg.includes('\\');
  if (!path.startsWith(own) || /[#?]/.test(path) || path.split('/').some(bad)) return null;
  return path;
};
const _castRefused = () => {
  const e = new Error('nothing from here on can play in a room — podcasts, audiobooks and files outside the library play in this browser only');
  e.castRefused = true;
  return e;
};
/* The queue row holding the song the room is on: `index` itself, else the
 * first after it, else the last before it; -1 when no library row is it. By
 * library id (`trackId`), by title only for a reading that names none. */
const _roomRow = (queue, index, trackId, title) => {
  const q = queue || [];
  const from = Math.max(0, Math.min(index, q.length - 1));
  const is = (it) => !!it && it.kind === 'library'
    && (trackId != null ? it.trackId === trackId : !!title && it.title === title);
  for (let i = from; i < q.length; i++) if (is(q[i])) return i;
  for (let i = from - 1; i >= 0; i--) if (is(q[i])) return i;
  return -1;
};
/* What the player shows while casting: the song the room's reading `np`
 * names, so title, cover, times and the queue row are one song's. `at` is
 * its row in this browser's copy of the queue, -1 when it has none (added
 * in the room, by voice or another device): then the item is made from the
 * reading. Null when there is no reading or the room names no song. */
const _roomHeard = (queue, index, np) => {
  const cur = (queue || [])[index] || null;
  if (!cur || !np || (np.track_id == null && !np.title && !np.file)) return null;
  // A station sent to the room is still that station: its stream's own
  // words when it has some.
  if (cur.kind !== 'library' && np.track_id == null && !np.other_stream) {
    return { at: index, item: np.title ? { ...cur, title: np.title, artist: np.artist || cur.artist } : cur };
  }
  const at = _roomRow(queue, index, np.track_id, np.title);
  if (at >= 0) return { at, item: queue[at] };
  const id = np.track_id;
  return { at: -1, item: {
    uid: `room-${np.song_id ?? id ?? np.file}`, kind: id != null ? 'library' : 'room', trackId: id,
    title: np.title || String(np.file || '').split(/[\\/]/).pop() || 'unknown',
    artist: np.artist || '', album: np.album || '', src: id != null ? playerUrls.audio(id) : null,
    coverUrl: id != null ? playerUrls.cover(id) : null,
    durationSec: np.duration_sec, seekable: id != null || np.duration_sec != null,
    // A library song added in the room can still be saved for offline.
    cacheable: id != null, meta: {},
  } };
};
/* Where a room playing this queue has got to: the row holding its
 * now-playing song (`np` is the room's /api/music/now-playing row), at the
 * room's elapsed time. Without a usable reading: `index`, from its top
 * (`known: false`). The Android app's CastPlanner.followRoom / handBack. */
const _castFollowRoom = (queue, index, np) => {
  const q = queue || [];
  const from = Math.max(0, Math.min(index, q.length - 1));
  const title = np && np.song && np.song.title;
  const at = np ? _roomRow(q, from, np.track_id ?? null, title) : -1;
  if (at >= 0) {
    const sec = Number(np.elapsed_sec);
    return { at, sec: Number.isFinite(sec) && sec > 0 ? sec : 0, known: true };
  }
  return { at: from, sec: 0, known: false };
};
/* A room's transport control (pause / resume / skip / previous), waited
 * for: resolves when the room did it, rejects when it didn't. The core
 * answers a control MPD never got with 502 / 409 / 503 since 2026-10-01
 * (before, a 200 carrying "I couldn't reach the music player.", which every
 * hand-off took for "paused"); a 2xx saying `ok: false` is refused too. */
const _roomControl = async (verb, roomId) => {
  const r = await apiPost(`/api/music/${verb}/${encodeURIComponent(roomId)}`);
  if (r && r.ok === false) throw new Error(`${verb} didn't happen in ${roomId}`);
  return r;
};
// performance.now(), Date.now() only where there is none (the node
// harnesses): lyrics.jsx reads the same clock back.
const _roomClock = () => (typeof performance !== 'undefined' && performance && performance.now
  ? performance.now() : Date.now());

const PlaybackContext = React.createContext({
  available: false,
  queue: [], index: -1, current: null, status: 'stopped',
  positionSec: 0, durationSec: 0, buffered: 0,
  volume: 1, muted: false,
  eqBands: EQ_BANDS.map(() => 0), eqEnabled: false,
  playbackRate: 1,
  target: { kind: 'browser' },
  // The cast room's last now-playing reading, while casting (lyrics.jsx
  // follows a room by it): {room_id, track_id, state, elapsed_sec,
  // duration_sec, readAt}; null when the target is this browser.
  remoteNp: null,
  sleepRemainingSec: null,
  recent: [],
  listenerPersonId: null, setListenerPersonId: _noop,
  spoken: SpokenAudio,
  playSpoken: _noop, jumpToChapter: _noop,
  itemFromEpisode: (x) => x, itemFromBook: (x) => x, itemsFromBook: (x) => [x],
  playItems: _noop, enqueue: _noop, playNext: _noop,
  upNext: null, autoplay: true, playFromList: _noop, playList: _noop,
  setAutoplay: _noop, lessLikeThis: _noop, setUpNextListener: _noop,
  removeAt: _noop, moveItem: _noop, clearQueue: _noop, jumpTo: _noop,
  toggle: _noop, play: _noop, pause: _noop, stop: _noop, closePlayer: _noop,
  next: _noop, prev: _noop, seek: _noop, seekBy: _noop,
  setVolume: _noop, toggleMute: _noop,
  setEqBand: _noop, resetEq: _noop, setEqEnabled: _noop,
  setPlaybackRate: _noop,
  setSleep: _noop, cancelSleep: _noop,
  castTo: _noop,
  getAnalyser: () => null,
  offline: OfflineCache,
  // Listen along: null, or what the bar shows (_laController).
  listening: null, listenNotice: null, canListenTo: () => false,
  listenTo: _noop, stopListening: _noop, listenControl: _noop, tapToHear: _noop,
});

const usePlayback = () => React.useContext(PlaybackContext);

/* The volume a browser starts at, from what it stored last time (a string,
 * or null when it never stored one). Nothing stored is full volume:
 * `Number(null)` is 0, which used to start every new browser silent — and
 * the effect below then stored that 0, so it stayed silent, with the
 * volume only reachable from the desktop bar or the phone's player sheet.
 * A stored 0 is read the same way: it is what that bug left behind, and
 * starting muted-by-volume is never what someone opening the player
 * wants (mute itself is not remembered either). */
const _playerStartVolume = (raw) => {
  const v = raw == null || String(raw).trim() === '' ? NaN : Number(raw);
  return Number.isFinite(v) && v > 0 && v <= 1 ? v : 1;
};

const PlaybackProvider = ({ children }) => {
  // ── Queue + current item ───────────────────────────────────────────
  const [queue, setQueue] = React.useState([]);
  const [index, setIndex] = React.useState(-1);
  const [status, setStatus] = React.useState('stopped'); // playing|paused|loading|stopped
  // Where the song is and how long it is, with the queue item (`uid`) the
  // numbers were read for. Shown only for that item: the title changes the
  // moment the index does, the new file's length arrives later.
  const [times, setTimes] = React.useState({ uid: null, pos: 0, dur: 0 });
  const readTimes = (uid, pos, dur) => setTimes((t) => (
    t.uid === uid && t.pos === pos && t.dur === dur ? t : { uid, pos, dur }));
  const [buffered, setBuffered] = React.useState(0);
  const [volume, setVolumeState] = React.useState(() => {
    try { return _playerStartVolume(localStorage.getItem('domovoi-player-volume')); }
    catch { return 1; }
  });
  const [muted, setMuted] = React.useState(false);
  const [eqBands, setEqBands] = React.useState(() => {
    try { const s = JSON.parse(localStorage.getItem('domovoi-player-eq') || 'null');
          if (Array.isArray(s) && s.length === EQ_BANDS.length) return s; } catch {}
    return EQ_BANDS.map(() => 0);
  });
  const [eqEnabled, setEqEnabledState] = React.useState(
    () => localStorage.getItem('domovoi-player-eq-on') === '1');
  const [playbackRate, setPlaybackRateState] = React.useState(1);
  const [target, setTarget] = React.useState({ kind: 'browser' });
  // The target as of the last change, read at once. A cast picked while
  // another is still on its way runs after it (castTo) and has to start from
  // where that one left things, which this render's `target` doesn't show.
  // Every change of target goes through moveTarget.
  const targetRef = React.useRef(target);
  const moveTarget = (t) => { targetRef.current = t; setTarget(t); };
  // Counts the "play here"s (playItems / playSpoken). A cast picked before
  // one and still on its way when it comes has lost: it does nothing more
  // (castToNow), and a room that already took its queue is paused again.
  // Before 2026-10-01 the cast landed after the play here and silenced it.
  const playHereGenRef = React.useRef(0);
  const statusRef = React.useRef(status); statusRef.current = status;
  const [sleepRemainingSec, setSleepRemainingSec] = React.useState(null);
  const [recent, setRecent] = React.useState(() => {
    try { return JSON.parse(localStorage.getItem(_playerKey(RECENT_KEY)) || '[]'); } catch { return []; }
  });
  // "Listening as [person]" — browser has no voice ID, so spoken-audio resume
  // positions key off this (defaults to the dashboard user = null/anon).
  const [listenerPersonId, setListenerPersonIdState] = React.useState(() => SpokenAudio.getPerson());
  const setListenerPersonId = React.useCallback((pid) => {
    SpokenAudio.setPerson(pid); setListenerPersonIdState(SpokenAudio.getPerson());
  }, []);
  // Nothing picked here follows the device: when the server says whose
  // this browser is ("this is me", People page) or that it is a shared
  // screen, "listening as" moves with it.
  React.useEffect(() => {
    const sync = () => {
      // Marked a shared screen: a "listening as" pick saved here goes.
      try { if (DeviceIdentity.sharedScreen && DeviceIdentity.sharedScreen() === true) SpokenAudio.forgetPick(); } catch {}
      setListenerPersonIdState(SpokenAudio.getPerson());
    };
    const offs = [];
    try {
      if (DeviceIdentity.subscribeOwner) offs.push(DeviceIdentity.subscribeOwner(sync));
      if (DeviceIdentity.subscribeShared) offs.push(DeviceIdentity.subscribeShared(sync));
    } catch { /* data.js absent */ }
    sync();
    return () => offs.forEach((off) => { try { off(); } catch {} });
  }, []);

  const current = index >= 0 && index < queue.length ? queue[index] : null;

  // This browser's own player stops while something else answers. While it
  // plays, the house is asked even with the tab in the background, so a
  // song change there is as fresh as one in view.
  React.useEffect(() => {
    if (typeof House === 'undefined' || !House.onState) return;
    if (House.keepAsking) {
      House.keepAsking(() => {
        const g = graphRef.current;
        return !!g && g.els.some((el) => !el.paused);
      });
    }
    House.onState((gone) => {
      const g = graphRef.current;
      if (gone && g) g.els.forEach((el) => { try { el.pause(); } catch {} });
    });
  }, []);

  // ── Listen along (a room's music, played here while it plays on) ────
  const [listening, setListening] = React.useState(null);
  const [listenNotice, setListenNotice] = React.useState(null);
  const levelRef = React.useRef(1);
  levelRef.current = muted ? 0 : volume;
  const listenHooksRef = React.useRef({});
  const listenCtlRef = React.useRef(null);
  if (!listenCtlRef.current) {
    listenCtlRef.current = _laController({
      onState: setListening,
      onNotice: (text) => setListenNotice({ text, at: Date.now() + Math.random() }),
      beforeStart: () => listenHooksRef.current.beforeStart(),
      level: () => levelRef.current,
    });
  }
  const listenCtl = listenCtlRef.current;
  React.useEffect(() => { listenCtl.level(); }, [volume, muted]); // eslint-disable-line
  // Pairing or signing in changes whether "Listen along" is offered.
  const [, authChanged] = React.useReducer((n) => n + 1, 0);
  React.useEffect(() => {
    if (typeof Auth === 'undefined' || !Auth.subscribe) return undefined;
    try { return Auth.subscribe(authChanged); } catch { return undefined; }
  }, []);
  React.useEffect(() => {
    const back = () => { if (!document.hidden) listenCtl.returned(); };
    const offs = [];
    try {
      document.addEventListener('visibilitychange', back);
      offs.push(() => document.removeEventListener('visibilitychange', back));
    } catch {}
    // A page kept for Back (persisted) may come back: it is left to the
    // heartbeat.
    const closing = (ev) => { if (!(ev && ev.persisted)) listenCtl.gone(); };
    try {
      window.addEventListener('pagehide', closing);
      offs.push(() => window.removeEventListener('pagehide', closing));
    } catch {}
    // A video or sound element on the page starting ends listening along
    // (media events don't bubble: caught on the way down).
    const other = (ev) => {
      const m = ev && ev.target;
      if (m && !m.muted && m !== listenCtl.element()) listenCtl.end();
    };
    try {
      document.addEventListener('play', other, true);
      offs.push(() => document.removeEventListener('play', other, true));
    } catch {}
    try {
      offs.push(stateBus.subscribe((ev) => {
        if (ev && ev.type === 'music.now_playing.changed') listenCtl.readRoom();
      }));
    } catch {}
    return () => { offs.forEach((off) => { try { off(); } catch {} }); listenCtl.close(); };
  }, []); // eslint-disable-line
  const canListenTo = (np) => !!(np && np.room_id && np.stream_url
    && (np.state === 'play' || np.state === 'pause') && _laAllowed() && _laCanPlayHere());

  // ── Up next (the session this browser's queue is following) ─────────
  // null: none. Else { id, mode, autoplay, person, seed, haveThrough,
  // ended, loading, offline, failedAt }. The ref is read by callbacks made
  // once; every change goes through setUpNext. upNextGenRef counts the
  // plays that started (or dropped) a session: an answer for an older one
  // is ignored.
  const [upNext, setUpNextState] = React.useState(null);
  const upNextRef = React.useRef(null);
  const setUpNext = (v) => {
    const nv = typeof v === 'function' ? v(upNextRef.current) : v;
    upNextRef.current = nv;
    setUpNextState(nv);
  };
  const upNextGenRef = React.useRef(0);
  // The keys (upNextOutKey) "less like this" took out, for one session id.
  const upNextOutRef = React.useRef({ id: null, keys: new Set() });
  const upNextOut = (id) => (upNextOutRef.current.id === id ? upNextOutRef.current.keys : new Set());
  const refillingRef = React.useRef(false);
  const [autoplayPref, setAutoplayPrefState] = React.useState(upNextAutoplayPref);
  const autoplayPrefRef = React.useRef(autoplayPref); autoplayPrefRef.current = autoplayPref;
  const dropUpNext = () => { upNextGenRef.current += 1; refillingRef.current = false; setUpNext(null); };

  // ── Web Audio graph (lazily built on first play — needs a user gesture) ──
  const graphRef = React.useRef(null);   // { ctx, els:[A,B], gains, eq, analyser, master, active }
  const crossfadeSec = DEFAULT_CROSSFADE_SEC;
  const rafRef = React.useRef(0);
  const sleepTimerRef = React.useRef(null);
  const sleepEndOfTrackRef = React.useRef(false);
  const remotePollRef = React.useRef(null);
  const remoteNpRef = React.useRef(null);       // the cast room's last now-playing row
  // The same reading for whoever renders (lyrics.jsx follows a room by it):
  // the room's song id, state, elapsed and length, and when it was read
  // (performance.now(), so a view can carry the position forward).
  const [remoteNp, setRemoteNp] = React.useState(null);
  // Room readings are numbered as they are asked for: one asked before the
  // newest applied (or before a row was picked) is dropped.
  const roomReadRef = React.useRef({ asked: 0, applied: 0 });
  const rereadRoomRef = React.useRef(() => {});
  // A button for the room: readings asked before the press, or before the
  // room had done it, are not shown; then it is read once at once.
  const dropRoomReads = () => { roomReadRef.current.applied = roomReadRef.current.asked; };
  const rereadRoom = React.useCallback((roomId) => {
    if (targetRef.current.kind !== 'room' || targetRef.current.roomId !== roomId) return;
    dropRoomReads();
    rereadRoomRef.current();
  }, []);
  const roomDid = (verb, roomId) => {
    dropRoomReads();
    apiPost(`/api/music/${verb}/${encodeURIComponent(roomId)}`).then(() => rereadRoom(roomId)).catch(() => {});
  };
  const stationRef = React.useRef(null);        // { uid, file }: a cast station's stream
  // While casting, everything shown is the song in the room's reading.
  const roomNp = target.kind === 'room' && remoteNp && remoteNp.room_id === target.roomId ? remoteNp : null;
  const heard = target.kind === 'room' ? _roomHeard(queue, index, roomNp) : null;
  const shown = heard ? heard.item : current;
  const playingIndex = heard ? heard.at : index;
  const timesAreCurrent = !!current && times.uid === current.uid;
  const positionSec = target.kind === 'room' ? (roomNp ? roomNp.elapsed_sec : 0)
    : (timesAreCurrent ? times.pos : 0);
  const durationSec = target.kind === 'room' ? (roomNp && roomNp.duration_sec) || 0
    : (timesAreCurrent ? times.dur : 0);
  // The stored row follows the room, so the hand-back, "play next" and the
  // queue work from the song it is on.
  React.useEffect(() => {
    if (heard && heard.at >= 0 && heard.at !== index) setIndex(heard.at);
  }, [heard ? heard.at : null, index]); // eslint-disable-line
  const heldRef = React.useRef(null);           // { uid, sec }: where this browser stopped to cast
  const lastPosSaveRef = React.useRef(0);      // throttle spoken-audio position saves
  const sleepEndOfChapterRef = React.useRef(false);

  // Best-effort resume-position save for the current spoken-audio item.
  const saveSpokenPosition = React.useCallback((flush = false) => {
    const g = graphRef.current;
    const it = queueRef.current[indexRef.current];
    if (!g || !it || !(it.meta && it.meta.itemType)) return;
    const now = Date.now();
    if (!flush && now - lastPosSaveRef.current < 10000) return;
    lastPosSaveRef.current = now;
    const el = g.els[g.active];
    if (el) SpokenAudio.savePosition(it, el.currentTime || 0, playbackRate);
  }, [playbackRate]);

  const buildGraph = React.useCallback(() => {
    if (graphRef.current) return graphRef.current;
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!AC) return null;
    const ctx = new AC();
    const els = [new Audio(), new Audio()];
    els.forEach((el) => { el.crossOrigin = 'anonymous'; el.preload = 'auto'; });
    const sources = els.map((el) => ctx.createMediaElementSource(el));
    const gains = sources.map(() => ctx.createGain());
    sources.forEach((s, i) => { s.connect(gains[i]); gains[i].gain.value = i === 0 ? 1 : 0; });
    // 10-band EQ in series.
    const eq = EQ_BANDS.map((f, i) => {
      const b = ctx.createBiquadFilter();
      b.type = i === 0 ? 'lowshelf' : i === EQ_BANDS.length - 1 ? 'highshelf' : 'peaking';
      b.frequency.value = f;
      b.Q.value = 1.0;
      b.gain.value = eqEnabled ? eqBands[i] : 0;
      return b;
    });
    // gains → eq[0] → eq[1] → … → analyser → master → destination
    gains.forEach((g) => g.connect(eq[0]));
    for (let i = 0; i < eq.length - 1; i++) eq[i].connect(eq[i + 1]);
    const analyser = ctx.createAnalyser();
    analyser.fftSize = 1024;
    analyser.smoothingTimeConstant = 0.82;
    eq[eq.length - 1].connect(analyser);
    const master = ctx.createGain();
    master.gain.value = muted ? 0 : volume;
    analyser.connect(master);
    master.connect(ctx.destination);
    // Wire per-element event handlers.
    els.forEach((el) => {
      el.addEventListener('ended', () => onElementEnded(el));
      el.addEventListener('progress', () => updateBuffered(el));
    });
    graphRef.current = { ctx, els, sources, gains, eq, analyser, master, active: 0 };
    return graphRef.current;
  }, []); // eslint-disable-line

  const activeEl = () => (graphRef.current ? graphRef.current.els[graphRef.current.active] : null);
  const idleEl = () => (graphRef.current ? graphRef.current.els[graphRef.current.active ^ 1] : null);

  const updateBuffered = (el) => {
    try {
      if (el.buffered && el.buffered.length && el.duration) {
        setBuffered(el.buffered.end(el.buffered.length - 1) / el.duration);
      }
    } catch {}
  };

  // ── Master volume / mute ───────────────────────────────────────────
  React.useEffect(() => {
    if (graphRef.current) {
      graphRef.current.master.gain.value = muted ? 0 : volume;
    }
    localStorage.setItem('domovoi-player-volume', String(volume));
  }, [volume, muted]);

  // ── EQ live update ─────────────────────────────────────────────────
  React.useEffect(() => {
    if (graphRef.current) {
      graphRef.current.eq.forEach((b, i) => { b.gain.value = eqEnabled ? eqBands[i] : 0; });
    }
    localStorage.setItem('domovoi-player-eq', JSON.stringify(eqBands));
    localStorage.setItem('domovoi-player-eq-on', eqEnabled ? '1' : '0');
  }, [eqBands, eqEnabled]);

  // ── playbackRate live update (podcasts will drive this) ────────────
  React.useEffect(() => {
    const g = graphRef.current;
    if (g) g.els.forEach((el) => { el.playbackRate = playbackRate; });
  }, [playbackRate]);

  // ── Recent list persistence ────────────────────────────────────────
  const pushRecent = React.useCallback((item) => {
    if (!item || item.trackId == null) return;
    setRecent((prev) => {
      const next = [{ trackId: item.trackId, title: item.title, artist: item.artist, at: Date.now() },
        ...prev.filter((r) => r.trackId !== item.trackId)].slice(0, RECENT_MAX);
      try { localStorage.setItem(_playerKey(RECENT_KEY), JSON.stringify(next)); } catch {}
      return next;
    });
    // Auto-cache recent items in the background (best-effort, respects budget).
    if (item.cacheable && OfflineCache.supported() && navigator.onLine) {
      OfflineCache.autoCache(item);
    }
  }, []);

  /* ── Core: load an item into the active element and play ──────────── */
  const loadAndPlay = React.useCallback(async (item, { resumeSec = 0 } = {}) => {
    // Nothing is loaded from whatever else answers at this address.
    if (typeof House !== 'undefined' && House.foreign()) return;
    // Never two things at once: this browser's own music ends listening along.
    listenCtl.end();
    const g = buildGraph();
    if (!g || !item) return;
    if (g.ctx.state === 'suspended') { try { await g.ctx.resume(); } catch {} }
    const el = activeEl();
    el.queueUid = item.uid;
    // Prefer an offline-cached blob when present (Cache Storage / SW serves it).
    el.src = item.src;
    el.playbackRate = playbackRate;
    g.gains[g.active].gain.cancelScheduledValues(g.ctx.currentTime);
    g.gains[g.active].gain.value = 1;
    g.gains[g.active ^ 1].gain.value = 0;
    setStatus('loading');
    try {
      await el.play();
      // Listening along started while this song was still loading.
      if (listenCtl.active()) { el.pause(); setStatus('paused'); return; }
      if (resumeSec > 0 && item.seekable) { try { el.currentTime = resumeSec; } catch {} }
      setStatus('playing');
      pushRecent(item);
      updateMediaSession(item);
    } catch (e) {
      console.warn('play failed', e);
      setStatus('paused');
      // A library song that won't load may have been deleted: then it
      // leaves the queue instead of sitting in the bar (S2-18).
      if (item.kind === 'library' && item.trackId != null && dropGoneRef.current) {
        dropGoneRef.current.check([item.trackId]);
      }
    }
  }, [buildGraph, playbackRate, pushRecent]);

  /* Preload the next item into the idle element (gapless / crossfade). */
  const preloadNext = React.useCallback(() => {
    const g = graphRef.current;
    if (!g) return;
    const nextItem = queue[index + 1];
    const el = idleEl();
    // Not ahead of time unless the house has just answered.
    if (nextItem && el && el.src !== nextItem.src && _playerHouseSafe()) {
      try { el.src = nextItem.src; el.load(); } catch {}
    }
  }, [queue, index]);

  /* Crossfade / gapless advance to a specific queue index. */
  const advanceTo = React.useCallback((nextIndex, { crossfade = false } = {}) => {
    if (typeof House !== 'undefined' && House.foreign()) return;
    const g = graphRef.current;
    if (nextIndex < 0 || nextIndex >= queue.length) { stop(); return; }
    const nextItem = queue[nextIndex];
    if (!g) { setIndex(nextIndex); loadAndPlay(nextItem); return; }

    if (crossfade && crossfadeSec > 0) {
      const other = g.active ^ 1;
      const el = g.els[other];
      el.queueUid = nextItem.uid;
      if (el.src !== nextItem.src) { el.src = nextItem.src; }
      el.playbackRate = playbackRate;
      el.currentTime = 0;
      el.play().then(() => {
        const now = g.ctx.currentTime;
        g.gains[g.active].gain.cancelScheduledValues(now);
        g.gains[other].gain.cancelScheduledValues(now);
        g.gains[g.active].gain.setValueAtTime(1, now);
        g.gains[g.active].gain.linearRampToValueAtTime(0, now + crossfadeSec);
        g.gains[other].gain.setValueAtTime(0, now);
        g.gains[other].gain.linearRampToValueAtTime(1, now + crossfadeSec);
        g.active = other;
        setIndex(nextIndex);
        setStatus('playing');
        pushRecent(nextItem);
        updateMediaSession(nextItem);
      }).catch((e) => { console.warn('crossfade play failed', e); });
    } else {
      // Gapless hard cut: reuse the idle element if it was preloaded.
      const other = g.active ^ 1;
      const el = g.els[other];
      if (el.src === nextItem.src && el.readyState >= 2) {
        el.queueUid = nextItem.uid;
        g.gains[other].gain.value = 1;
        g.gains[g.active].gain.value = 0;
        el.currentTime = 0;
        el.play().catch(() => {});
        g.active = other;
        setIndex(nextIndex);
        setStatus('playing');
        pushRecent(nextItem);
        updateMediaSession(nextItem);
      } else {
        setIndex(nextIndex);
        loadAndPlay(nextItem);
      }
    }
  }, [queue, loadAndPlay, playbackRate, pushRecent]);

  const onElementEnded = (el) => {
    // Only react to the currently-active element ending.
    const g = graphRef.current;
    if (!g || el !== g.els[g.active]) return;
    // The listening history: this song ran to its end.
    ListenLog.close(true);
    if (sleepEndOfTrackRef.current) {
      sleepEndOfTrackRef.current = false;
      setSleepRemainingSec(null);
      stop();
      return;
    }
    // Use the functional index to avoid a stale closure.
    setIndex((i) => {
      const ni = i + 1;
      if (listenCtl.active()) {
        setStatus('paused');
        if (ni >= queueRef.current.length) return i;
        cueAt(queueRef.current[ni], 0);
        return ni;
      }
      if (ni < queueRef.current.length) { advanceRef.current(ni, { crossfade: false }); return i; }
      // End of queue.
      setStatus('stopped');
      return i;
    });
  };

  // Keep refs fresh for event handlers created once.
  const queueRef = React.useRef(queue); queueRef.current = queue;
  const indexRef = React.useRef(index); indexRef.current = index;
  const advanceRef = React.useRef(advanceTo); advanceRef.current = advanceTo;

  /* A library song deleted while it plays or waits in the queue (S2-18,
   * the owner's rule): it doesn't stay in the bar. It (every copy of it)
   * leaves the queue; the song after it plays, or, with nothing after it,
   * the player stops. Looked at on every library change (an upload, a
   * rescan, a delete: `library.indexer.changed`) for the song playing and
   * the next one, and when a library song fails to load. A room the
   * browser casts to is the server's to fix (it skips or stops the room,
   * web/backend/api/music.py delete_track). */
  const [goneNotice, setGoneNotice] = React.useState(null);
  const dropGoneRef = React.useRef(null);
  const dropGoneTracks = (goneIds) => {
    const gone = new Set(goneIds);
    const q = queueRef.current;
    const cur = indexRef.current;
    const isGone = (it) => !!it && it.kind === 'library' && gone.has(it.trackId);
    if (!q.some(isGone)) return;
    const curItem = cur >= 0 && cur < q.length ? q[cur] : null;
    const nq = q.filter((it) => !isGone(it));
    // Where an old index lands once the gone songs are out.
    const moved = (i) => q.slice(0, i).filter((it) => !isGone(it)).length;
    let after = -1;
    for (let i = cur + 1; i < q.length; i++) { if (!isGone(q[i])) { after = i; break; } }
    setQueue(nq);
    if (!isGone(curItem)) { setIndex(curItem ? moved(cur) : -1); return; }
    const browser = target.kind === 'browser';
    setGoneNotice({ title: curItem.title || null, skipped: after >= 0, at: Date.now() });
    if (after >= 0) {
      const ni = moved(after);
      setIndex(ni);
      if (browser && listenCtl.active()) cueAt(nq[ni], 0);
      else if (browser) { ListenLog.skip(); loadAndPlay(nq[ni]); }
    } else {
      if (browser) stop();
      setIndex(-1);
    }
  };
  dropGoneRef.current = {
    drop: dropGoneTracks,
    // Which of these library songs are no longer in the library (a 404 on
    // the song's own row; any other answer keeps it).
    check: async (ids) => {
      const unique = Array.from(new Set(ids.filter((id) => id != null)));
      const gone = [];
      await Promise.all(unique.map(async (id) => {
        try { await apiGet(`/api/music/library/${id}`, { quiet: true }); }
        catch (e) { if (e && e.status === 404) gone.push(id); }
      }));
      if (gone.length && dropGoneRef.current) dropGoneRef.current.drop(gone);
    },
  };
  React.useEffect(() => {
    if (typeof stateBus === 'undefined' || !stateBus.subscribe) return undefined;
    return stateBus.subscribe((ev) => {
      if (!ev || ev.type !== 'library.indexer.changed') return;
      const q = queueRef.current;
      const i = indexRef.current;
      const near = [q[i], q[i + 1]].filter((it) => it && it.kind === 'library' && it.trackId != null);
      if (near.length && dropGoneRef.current) dropGoneRef.current.check(near.map((it) => it.trackId));
    });
  }, []);

  // The listening history (ListenLog): the library song playing in THIS
  // browser, and whether it is playing. A new item closes the one before
  // (as stopped, or skipped when next / a queue row ended it); casting to
  // a room closes it too (the room's own logger takes over there).
  const currentUid = current ? current.uid : null;
  React.useEffect(() => {
    if (target.kind !== 'browser') { ListenLog.follow(null, false); return; }
    ListenLog.follow(current, status === 'playing', durationSec);
  }, [currentUid, current ? current.sessionId : null, status, target.kind, durationSec]); // eslint-disable-line

  /* ── position ticker (rAF) + crossfade trigger ────────────────────── */
  React.useEffect(() => {
    const tick = () => {
      const g = graphRef.current;
      if (g && target.kind === 'browser') {
        const el = g.els[g.active];
        if (el) {
          // No length yet (or a stream): none, never the last song's.
          readTimes(el.queueUid, el.currentTime || 0,
            el.duration && Number.isFinite(el.duration) ? el.duration : 0);
          // Spoken-audio: throttled resume-position save + end-of-chapter stop.
          const it = queueRef.current[indexRef.current];
          if (status === 'playing' && it && it.meta && it.meta.itemType) {
            saveSpokenPosition(false);
            if (sleepEndOfChapterRef.current && Array.isArray(it.chapters) && it.chapters.length) {
              const starts = it.chapters.map((c) => c.start_sec || 0);
              let nextStart = null;
              for (const s of starts) { if (s > el.currentTime) { nextStart = s; break; } }
              const boundary = nextStart != null ? nextStart : el.duration;
              if (boundary && el.currentTime >= boundary - 0.5) {
                sleepEndOfChapterRef.current = false;
                setSleepRemainingSec(null);
                pause();
              }
            }
          }
          // Crossfade trigger.
          if (crossfadeSec > 0 && status === 'playing' && el.duration) {
            const remaining = el.duration - el.currentTime;
            const nextI = index + 1;
            if (remaining <= crossfadeSec && nextI < queue.length && !g._fading) {
              g._fading = true;
              advanceTo(nextI, { crossfade: true });
              setTimeout(() => { if (graphRef.current) graphRef.current._fading = false; }, crossfadeSec * 1000 + 200);
            }
          }
          // Preload the next when we cross the 60%-through mark.
          if (el.duration && el.currentTime / el.duration > 0.6) preloadNext();
        }
      }
      rafRef.current = requestAnimationFrame(tick);
    };
    rafRef.current = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(rafRef.current);
  }, [status, index, queue, target, advanceTo, preloadNext, saveSpokenPosition]);

  /* Load `item` PAUSED at `sec`: a hand-back from a room that wasn't playing
   * waits here where the room was, and play() starts it there. An element
   * with no metadata yet keeps the time as its default playback start
   * position (HTMLMediaElement), which play() honours. */
  const cueAt = React.useCallback((item, sec) => {
    if (typeof House !== 'undefined' && House.foreign()) return;
    const g = buildGraph();
    if (!g || !item) return;
    const el = activeEl();
    try { el.pause(); } catch {}
    el.queueUid = item.uid;
    el.src = item.src;
    el.playbackRate = playbackRate;
    if (sec > 0 && item.seekable) { try { el.currentTime = sec; } catch {} }
    readTimes(item.uid, sec > 0 ? sec : 0, 0);
    setStatus('paused');
    // Listening along, the lock screen names the room's music, not this.
    if (!listenCtl.active()) updateMediaSession(item);
  }, [buildGraph, playbackRate]);

  /* ── Leaving a room ────────────────────────────────────────────────────
   * The hand-off rules (2026-10-01), the same in the Android app
   * (PlayerController): a room that is LEFT — for this browser, for another
   * room, or by a "play here" while casting — is paused, never left playing
   * unheard. Paused rather than stopped: a person's pause holds against every
   * automatic restart (a voice turn's auto-resume, an announcement's restart:
   * domovoi/music_pause.py), so it cannot come back on by itself; the room
   * keeps its queue and place for someone there to resume; a later cast back
   * to it is a new start, which clears the hold. Stop would throw the place
   * away and tear down the satellite's music stream for nothing. */
  /* `onLeft(room, paused)` hears how the room's pause went — `paused` false
   * when it didn't happen (the core's 502 for a player that never answered),
   * so the caller can say "couldn't pause office" instead of "paused". */
  const leaveRoom = React.useCallback((onLeft) => {
    const t = targetRef.current;
    if (t.kind !== 'room' || !t.roomId) return null;
    const room = t.roomId;
    _roomControl('pause', room).then(
      () => { if (onLeft) onLeft(room, true); },
      (e) => { console.warn(`pausing ${room} failed`, e); if (onLeft) onLeft(room, false); });
    remoteNpRef.current = null;
    setRemoteNp(null);
    moveTarget({ kind: 'browser' });
    return room;
  }, []);

  /* ═══ Public actions ═══════════════════════════════════════════════ */
  /* Replace the queue and play it IN THIS BROWSER. Every caller is a "play
   * here" (a library row's "play in this browser", a station, a podcast or
   * an audiobook), so while casting this ends the cast — the room is paused
   * and no longer watched (leaveRoom) — rather than sending the list to the
   * room. It used to re-cast: the toast said "playing in this browser" over
   * a room, and a station (nothing a room can play) replaced the queue and
   * played nowhere. Starting a room is the cast picker's job; a queue row
   * picked while casting (jumpTo) still re-casts. Same rule as the Android
   * app's PlayerController.playItems. Returns the room it left, if any;
   * `onLeft(room, paused)` hears whether that room's pause happened.
   *
   * A play here wins over a cast still on its way (playHereGenRef): that
   * cast stops where it is, or pauses the room again if it took the queue. */
  const playItems = React.useCallback((items, startIndex = 0, { onLeft } = {}) => {
    if (!items || !items.length) return null;
    const at = Math.max(0, Math.min(startIndex, items.length - 1));
    playHereGenRef.current += 1;
    const left = leaveRoom(onLeft);
    dropUpNext();
    setQueue(items);
    setIndex(at);
    loadAndPlay(items[at]);
    return left;
  }, [loadAndPlay, leaveRoom]);

  /* Play a single spoken-audio item (podcast episode / audiobook), resuming
   * from a saved position + speed. The page fetches the position first and
   * passes it here; we set the queue, seek on load, and apply the remembered
   * playbackRate. A room can't play spoken audio, so while casting this
   * ends the cast like playItems — it used to play here while the room
   * played on. A folder book comes as its list of file items
   * (itemsFromBook): `resumeSec` is the place in the BOOK, so it starts in
   * the file that holds it, that far into the file. */
  const playSpoken = React.useCallback((itemOrItems, { resumeSec = 0, speed = 1 } = {}) => {
    const items = (Array.isArray(itemOrItems) ? itemOrItems : [itemOrItems]).filter(Boolean);
    if (!items.length) return;
    const offsetOf = (it) => (it.meta && it.meta.offsetSec) || 0;
    let at = 0;
    items.forEach((it, i) => { if (resumeSec >= offsetOf(it)) at = i; });
    playHereGenRef.current += 1;
    leaveRoom();
    dropUpNext();
    setQueue(items);
    setIndex(at);
    if (speed && speed !== playbackRate) setPlaybackRateState(Math.max(0.5, Math.min(3, speed)));
    loadAndPlay(items[at], { resumeSec: Math.max(0, resumeSec - offsetOf(items[at])) });
  }, [loadAndPlay, leaveRoom, playbackRate]);

  const enqueue = React.useCallback((items) => {
    const add = Array.isArray(items) ? items : [items];
    setQueue((q) => {
      // After the songs somebody asked for, before Up next's picks.
      const at = _upNextAddAt(q, index);
      const nq = [...q.slice(0, at), ...add, ...q.slice(at)];
      // If nothing is playing, start at the first appended item.
      if (index < 0 && target.kind === 'browser') {
        setIndex(at);
        // Listening along, a song added to an empty queue waits.
        if (listenCtl.active()) cueAt(add[0], 0);
        else loadAndPlay(add[0]);
      }
      return nq;
    });
  }, [index, loadAndPlay, cueAt, target]);

  const playNext = React.useCallback((item) => {
    setQueue((q) => {
      const at = index < 0 ? q.length : index + 1;
      const nq = [...q.slice(0, at), item, ...q.slice(at)];
      if (index < 0 && target.kind === 'browser') {
        setIndex(at);
        if (listenCtl.active()) cueAt(item, 0);
        else loadAndPlay(item);
      }
      return nq;
    });
  }, [index, loadAndPlay, cueAt, target]);

  const removeAt = React.useCallback((i) => {
    // An Up next pick taken out: the session hears it (best-effort).
    const gone = queueRef.current[i];
    const un = upNextRef.current;
    if (gone && gone.origin === 'auto' && un && un.id && gone.sessionId === un.id && gone.upNextSeq) {
      _upNextCall('POST', `/api/music/up-next/sessions/${un.id}/feedback`, { seq: gone.upNextSeq, kind: 'remove' })
        .catch(() => {});
    }
    setQueue((q) => {
      const nq = q.filter((_, idx) => idx !== i);
      setIndex((cur) => {
        if (i < cur) return cur - 1;
        if (i === cur) {
          // Removing the current item — advance to what slid into its slot.
          // For the listening history that is a skip of it.
          if (target.kind === 'browser') ListenLog.skip();
          if (nq.length === 0) { stop(); return -1; }
          const ni = Math.min(cur, nq.length - 1);
          if (target.kind === 'browser') loadAndPlay(nq[ni]);
          return ni;
        }
        return cur;
      });
      return nq;
    });
  }, [loadAndPlay, target]);

  const moveItem = React.useCallback((from, to) => {
    setQueue((q) => {
      if (from === to || from < 0 || to < 0 || from >= q.length || to >= q.length) return q;
      const nq = [...q];
      const [m] = nq.splice(from, 1);
      nq.splice(to, 0, m);
      setIndex((cur) => {
        if (cur === from) return to;
        if (from < cur && to >= cur) return cur - 1;
        if (from > cur && to <= cur) return cur + 1;
        return cur;
      });
      return nq;
    });
  }, []);

  const clearQueue = React.useCallback(() => { stop(); dropUpNext(); setQueue([]); setIndex(-1); }, []);

  /* ── Up next: starting, refilling, the switch, "less like this" ──────
   * `start` is the body's start ({track_id, context?} or {context,
   * whole_list}); the queue is already playing. The first batch joins it
   * as auto items when the server answers; a play made meanwhile wins. */
  const startUpNext = (start) => {
    if (!_upNextPaired()) return null;
    const gen = upNextGenRef.current;
    setUpNext({ loading: true, autoplay: autoplayPrefRef.current, mode: null, seed: null });
    const body = Object.assign({ target: { kind: 'device', device_id: DeviceIdentity.id() }, start,
                                 autoplay: autoplayPrefRef.current }, upNextListenerFields());
    return _upNextCall('POST', '/api/music/up-next/sessions', body).then((s) => {
      if (gen !== upNextGenRef.current || !s || !s.id) return;
      setUpNext(_upNextFrom(s));
      const picks = Array.isArray(s.picks) ? s.picks : [];
      setQueue((q) => [
        // The songs this start played are the session's too (listens feed it).
        ...q.map((it) => (it && it.upNextGen === gen ? Object.assign({}, it, { sessionId: s.id }) : it)),
        ...picks.map((pk) => itemFromPick(pk, s.id)),
      ]);
    }).catch((e) => {
      if (gen !== upNextGenRef.current) return;
      // Refused (a song the library lost, a sign-in): no Up next for this
      // play, quietly. Unreachable or failing: say Up next needs the home
      // server, and try again when the song changes.
      const st = e && e.status;
      if (st && st < 500) setUpNext({ refused: true, autoplay: autoplayPrefRef.current });
      else {
        // failedAt is filled in by the refill effect, on the song playing then.
        setUpNext({ loading: false, offline: true, autoplay: autoplayPrefRef.current, start,
                    failedAt: null });
      }
    });
  };

  /* Items for a start, tagged with the generation the start's playItems
   * makes, so the session id can be put on them when it comes. */
  const _startItems = (tracks, origin) => {
    const gen = upNextGenRef.current + 1;
    return tracks.map((t) => Object.assign(itemFromTrack(t), { origin, upNextGen: gen }));
  };
  /* A song clicked inside a list (`tracks`, `at`): it plays here, and Up
   * next goes on with the rest of the list (with autoplay on: round again
   * when the list has 50 songs or more, else similar songs from the
   * library once it has played). `context` names the list: {kind, ref?, name}; an `ids` list
   * takes its songs from `tracks`. No context: the song on its own,
   * similar songs from the whole library. */
  const playFromList = (tracks, at = 0, context = null, opts = {}) => {
    const list = (tracks || []).filter(Boolean);
    const track = list[Math.max(0, Math.min(at, list.length - 1))];
    if (!track) return null;
    const left = playItems(_startItems([track], 'explicit'), 0, opts);
    const start = { track_id: track.id };
    if (context) {
      start.context = Object.assign({}, context);
      if (context.kind === 'ids') {
        start.context.track_ids = list.map((t) => t.id).filter((x) => x != null).slice(0, UP_NEXT_IDS_CAP);
      }
    }
    startUpNext(start);
    return left;
  };
  /* A whole list played (or shuffled) on purpose: the list is the queue,
   * as it is; Up next carries on with similar songs when it is nearly
   * over, while autoplay is on. */
  const playList = (tracks, context = null, opts = {}) => {
    const list = (tracks || []).filter(Boolean);
    if (!list.length) return null;
    const left = playItems(_startItems(list, 'list'), 0, opts);
    const ctx = context ? Object.assign({}, context) : { kind: 'ids', name: 'this list' };
    if (ctx.kind === 'ids') ctx.track_ids = list.map((t) => t.id).filter((x) => x != null).slice(-UP_NEXT_IDS_CAP);
    startUpNext({ context: ctx, whole_list: true, track_id: list[0].id });
    return left;
  };

  /* Ask for more once this few songs are left after the one playing. The
   * same call again (have_through_seq) returns the same batch, so a retry
   * never skips one. Picks the session took back ("less like this", two
   * early skips of one artist) leave the queue. A queue of library songs
   * with no session (added from search, handed back from a room) gets one
   * when it is nearly over, built from the queue itself, while autoplay is
   * on. Only while playing HERE: a room keeps its own queue. */
  const refill = () => {
    const u = upNextRef.current;
    const gen = upNextGenRef.current;
    refillingRef.current = true;
    const at = indexRef.current;
    return _upNextCall('POST', `/api/music/up-next/sessions/${u.id}/next`, { have_through_seq: u.haveThrough })
      .then((r) => {
        if (gen !== upNextGenRef.current || !r) return;
        const gone = new Set(r.removed || []);
        // A batch asked for before a "less like this" can still carry that
        // artist: it never joins (the server took those picks back meanwhile).
        const out = upNextOut(u.id);
        const picks = (r.picks || []).filter((pk) => pk.seq > u.haveThrough && !gone.has(pk.seq)
          && !out.has(upNextOutKey(itemFromPick(pk, u.id))));
        const top = (r.picks || []).reduce((m, pk) => Math.max(m, pk.seq), u.haveThrough);
        setQueue((q) => {
          const cur = indexRef.current;
          const kept = q.filter((it, i) => !(i > cur && it && it.origin === 'auto'
            && it.sessionId === u.id && gone.has(it.upNextSeq)));
          return [...kept, ...picks.map((pk) => itemFromPick(pk, u.id))];
        });
        // Nothing new and not over: ask again when the song changes, not in a loop.
        const idle = !picks.length && !r.ended;
        // A short list played out goes on in the library: the mode moves on
        // ('list' -> 'continue'), and the header with it ("more like …").
        setUpNext((x) => (x && x.id === u.id
          ? Object.assign({}, x, { haveThrough: top, ended: !!r.ended, offline: false,
                                   failedAt: idle ? at : null, mode: r.mode || x.mode }) : x));
      })
      .catch(() => {
        if (gen !== upNextGenRef.current) return;
        // Tried again when the song changes.
        setUpNext((x) => (x && x.id === u.id ? Object.assign({}, x, { offline: true, failedAt: at }) : x));
      })
      .finally(() => { if (gen === upNextGenRef.current) refillingRef.current = false; });
  };
  React.useEffect(() => {
    if (target.kind !== 'browser' || index < 0 || refillingRef.current) return;
    const left = queue.length - 1 - index;
    if (left > UP_NEXT_REFILL_AT) return;
    const u = upNextRef.current;
    if (!u) {
      if (!autoplayPref || !_upNextPaired()) return;
      const lib = queue.filter((it) => it && it.kind === 'library' && it.trackId != null);
      if (!lib.length) return;
      const gen = upNextGenRef.current + 1;
      upNextGenRef.current = gen;
      setQueue((q) => q.map((it) => (it && it.kind === 'library' ? Object.assign({}, it, { upNextGen: gen }) : it)));
      startUpNext({ context: { kind: 'ids', name: 'this queue',
                               track_ids: lib.map((it) => it.trackId).slice(-UP_NEXT_IDS_CAP) },
                    whole_list: true, track_id: lib[0].trackId });
      return;
    }
    if (u.failedAt === index) return;
    if (!u.id) {
      if (u.offline && u.start && !u.loading) {
        if (u.failedAt == null) setUpNext(Object.assign({}, u, { failedAt: index }));
        else startUpNext(u.start);
      }
      return;
    }
    if (u.loading || u.ended) return;
    if (!u.autoplay && u.mode !== 'list') return;
    refill();
  }, [index, queue.length, upNext, target.kind, autoplayPref]); // eslint-disable-line

  /* The Autoplay switch. Off: the waiting picks of a mix leave the queue
   * and nothing more is added (a list keeps the rest of itself, then
   * stops). Remembered for this browser. Rejects when the server didn't
   * take it (the switch still says what this browser does). */
  const setAutoplay = async (on) => {
    _upNextSetAutoplayPref(!!on);
    setAutoplayPrefState(!!on);
    autoplayPrefRef.current = !!on;
    const u = upNextRef.current;
    if (!u) return;
    setUpNext(Object.assign({}, u, { autoplay: !!on, ended: on ? false : u.ended, failedAt: null }));
    if (!on && u.mode !== 'list') {
      setQueue((q) => q.filter((it, i) => !(i > indexRef.current && it && it.origin === 'auto')));
    }
    if (u.id) await apiPatch(`/api/music/up-next/sessions/${u.id}`, { autoplay: !!on });
  };
  /* "Less like this" on the pick at queue row `i`: that artist is out of
   * the mix for the rest of the session, every waiting pick of theirs with
   * it (the ones the server took back, and any of theirs it didn't know
   * was waiting). Null when nothing was changed (not a pick of this mix),
   * so the page doesn't claim it was. */
  const lessLikeThis = async (i) => {
    const it = queueRef.current[i];
    const u = upNextRef.current;
    if (!it || it.origin !== 'auto' || !u || !u.id || it.sessionId !== u.id) return null;
    const r = await apiPost(`/api/music/up-next/sessions/${u.id}/feedback`,
      { seq: it.upNextSeq, kind: 'less_like_this' });
    const gone = new Set((r && r.removed) || []);
    gone.add(it.upNextSeq);
    const key = upNextOutKey(it);
    if (key) {
      if (upNextOutRef.current.id !== u.id) upNextOutRef.current = { id: u.id, keys: new Set() };
      upNextOutRef.current.keys.add(key);
    }
    const isOut = (x) => gone.has(x.upNextSeq) || (key != null && upNextOutKey(x) === key);
    const ahead = queueRef.current.filter((x, j) => j > indexRef.current && x && x.origin === 'auto'
      && x.sessionId === u.id && isOut(x));
    setQueue((q) => q.filter((x, j) => !(j > indexRef.current && x && x.origin === 'auto'
      && x.sessionId === u.id && isOut(x))));
    return ahead.length ? ahead.map((x) => x.upNextSeq) : [it.upNextSeq];
  };
  /* Whose taste the mix follows (the "for" selector): the same "listening
   * as" the rest of the player uses; the session follows it from its next
   * batch. */
  const setUpNextListener = async (pid) => {
    setListenerPersonId(pid);
    const u = upNextRef.current;
    if (!u || !u.id) return;
    const s = await apiPatch(`/api/music/up-next/sessions/${u.id}`, { listener_person_id: pid == null ? null : pid });
    if (s && upNextRef.current && upNextRef.current.id === u.id) {
      setUpNext(Object.assign({}, upNextRef.current, { person: s.person || null }));
    }
  };

  const jumpTo = React.useCallback((i) => {
    if (i < 0 || i >= queue.length) return;
    if (target.kind === 'browser') { ListenLog.skip(); setIndex(i); loadAndPlay(queue[i]); return; }
    // While casting: the room plays that row now — a real jump within the
    // room's own queue (POST /api/music/queue/{room}/play, Up next P4),
    // found by its library song; a row the room's queue doesn't hold any
    // more is cast again from there, as before. The highlight moves only
    // once the room has moved (a row a room can't play moves nothing).
    // In line with the casts (castTo): it waits for one still on its way,
    // and a "play here" that comes meanwhile wins — the jump is not sent,
    // or the room that took it is paused again.
    const gen = playHereGenRef.current;
    const run = castChainRef.current.then(async () => {
      // No longer casting by its turn (a play here, a hand-back): nothing to do.
      const t = targetRef.current;
      if (t.kind !== 'room') return;
      if (!(await castRoomPlayEntry(t.roomId, queueRef.current[i]))) await castRoomJump(t.roomId, i);
      if (gen !== playHereGenRef.current) {
        await _roomControl('pause', t.roomId).catch((e) => console.warn(`pausing ${t.roomId} failed`, e));
        return;
      }
      setIndex(i);
      const it = queueRef.current[i];
      roomReadRef.current.applied = roomReadRef.current.asked;
      stationRef.current = null;
      if (it) {
        setRemoteNp((old) => ({
          ...(old || {}), room_id: t.roomId, state: 'play', track_id: it.kind === 'library' ? it.trackId : null,
          song_id: null, title: it.title, artist: it.artist, album: it.album, file: null, other_stream: false,
          elapsed_sec: 0, duration_sec: it.durationSec || null, readAt: _roomClock(),
        }));
      }
      rereadRoomRef.current();
    });
    castChainRef.current = run.catch(() => {});
    run.catch((e) => console.warn('re-cast to room failed', e));
  }, [queue, loadAndPlay, target]);

  function play() {
    // A headset or lock-screen key reaches this with the card up.
    if (typeof House !== 'undefined' && House.foreign()) return;
    if (listenCtl.active()) return;
    if (target.kind === 'room') { roomDid('resume', target.roomId); return; }
    const el = activeEl();
    if (el) { el.play().then(() => setStatus('playing')).catch(() => {}); }
    else if (current) loadAndPlay(current);
  }
  function pause() {
    if (target.kind === 'room') { roomDid('pause', target.roomId); return; }
    const el = activeEl();
    if (el) { el.pause(); setStatus('paused'); saveSpokenPosition(true); }
  }
  function stop() {
    if (target.kind === 'room') { roomDid('stop', target.roomId); setStatus('stopped'); return; }
    const g = graphRef.current;
    if (g) g.els.forEach((el) => { try { el.pause(); } catch {} });
    ListenLog.close();
    setStatus('stopped');
    setTimes((t) => (t.pos === 0 ? t : { ...t, pos: 0 }));
  }
  /* The bar's "Stop and close": the spoken-audio resume position is saved
   * first (before anything is paused or cleared), a cast room is really
   * stopped (a refusal rejects, and the caller keeps the bar), then the
   * queue is emptied — which is what removes the bar — and the browser's
   * media controls are cleared. Nothing of the queue is kept in storage,
   * so a reload does not bring the bar back. */
  const closePlayer = async () => {
    saveSpokenPosition(true);
    if (target.kind === 'room') await _roomControl('stop', target.roomId);
    stop();
    setQueue([]);
    setIndex(-1);
    if ('mediaSession' in navigator) {
      try { navigator.mediaSession.metadata = null; navigator.mediaSession.playbackState = 'none'; } catch {}
    }
  };
  const toggle = () => { (status === 'playing' || status === 'loading') ? pause() : play(); };

  const next = React.useCallback(() => {
    if (listenCtl.active()) return;
    // While casting: the room's next song. The core follows the queue the
    // room was cast (since 2026-10-01; before, skip swapped it for one
    // random library track).
    if (target.kind === 'room') { roomDid('skip', target.roomId); return; }
    ListenLog.skip();
    const ni = index + 1;
    if (ni < queue.length) advanceTo(ni, { crossfade: false });
    else stop();
  }, [index, queue, advanceTo, target]);

  const prev = React.useCallback(() => {
    if (listenCtl.active()) return;
    // While casting: back one song in the room's queue (/api/music/previous,
    // the core's MPD previous; on the queue's first song it starts again).
    // The buttons, the p / shift+left keys and the OS media controls'
    // previoustrack all land here. It used to post skip — previous moved the
    // room FORWARD — and then did nothing while there was no previous
    // route. Same as the Android app (PlayerController.prev).
    if (target.kind === 'room') { roomDid('previous', target.roomId); return; }
    // Restart current if >3s in, else go to previous.
    const el = activeEl();
    if (el && el.currentTime > 3) { el.currentTime = 0; return; }
    const pi = index - 1;
    if (pi >= 0) advanceTo(pi, { crossfade: false });
    else if (el) el.currentTime = 0;
  }, [index, advanceTo, target]);

  const seek = React.useCallback((sec) => {
    if (target.kind === 'room' || !current || !current.seekable) return;
    const el = activeEl();
    if (el && Number.isFinite(el.duration)) {
      el.currentTime = Math.max(0, Math.min(sec, el.duration));
      const at = el.currentTime;
      setTimes((t) => ({ ...t, pos: at }));
    }
  }, [current, target]);
  const seekBy = React.useCallback((delta) => { seek(positionSec + delta); }, [seek, positionSec]);

  const setVolume = React.useCallback((v) => { setVolumeState(Math.max(0, Math.min(1, v))); setMuted(false); }, []);
  const toggleMute = React.useCallback(() => setMuted((m) => !m), []);

  const setEqBand = React.useCallback((i, gain) => {
    setEqBands((b) => { const nb = [...b]; nb[i] = Math.max(EQ_MIN_DB, Math.min(EQ_MAX_DB, gain)); return nb; });
  }, []);
  const resetEq = React.useCallback(() => setEqBands(EQ_BANDS.map(() => 0)), []);
  const setEqEnabled = React.useCallback((b) => setEqEnabledState(!!b), []);
  const setPlaybackRate = React.useCallback((r) => {
    const clamped = Math.max(0.5, Math.min(3, r));
    setPlaybackRateState(clamped);
    // Persist per-item speed memory for spoken audio (podcasts/audiobooks).
    const it = queueRef.current[indexRef.current];
    if (it && it.meta && it.meta.itemType) SpokenAudio.savePosition(it, positionSec, clamped);
  }, [positionSec]);

  /* Jump to a chapter by index (spoken audio). */
  const jumpToChapter = React.useCallback((chIdx) => {
    const it = queueRef.current[indexRef.current];
    if (!it || !Array.isArray(it.chapters) || !it.chapters[chIdx]) return;
    seek(it.chapters[chIdx].start_sec || 0);
  }, [seek]);

  // ── Sleep timer ────────────────────────────────────────────────────
  const cancelSleep = React.useCallback(() => {
    if (sleepTimerRef.current) { clearInterval(sleepTimerRef.current); sleepTimerRef.current = null; }
    sleepEndOfTrackRef.current = false;
    sleepEndOfChapterRef.current = false;
    setSleepRemainingSec(null);
  }, []);
  const setSleep = React.useCallback((arg) => {
    cancelSleep();
    if (arg === 'end-of-chapter') { sleepEndOfChapterRef.current = true; setSleepRemainingSec(-1); return; }
    if (arg === 'end-of-track') { sleepEndOfTrackRef.current = true; setSleepRemainingSec(-1); return; }
    const mins = Number(arg);
    if (!Number.isFinite(mins) || mins <= 0) return;
    let remaining = Math.round(mins * 60);
    setSleepRemainingSec(remaining);
    sleepTimerRef.current = setInterval(() => {
      remaining -= 1;
      setSleepRemainingSec(remaining);
      if (remaining <= 0) { cancelSleep(); if (listenCtl.active()) listenCtl.end(); else pause(); }
    }, 1000);
  }, [cancelSleep]);

  // ── Media Session API ──────────────────────────────────────────────
  const listeningNow = !!listening;
  const currentRef = React.useRef(current); currentRef.current = current;
  const updateMediaSession = (item) => {
    if (!('mediaSession' in navigator) || !item) return;
    try {
      // No `type`: a library cover is whatever the file carries (JPEG,
      // PNG, WebP). A cover the page already knows is missing isn't offered.
      // A library cover asks for the largest thumbnail (xl, 768px): a lock
      // screen or a car display draws it big; audiobook and podcast
      // artwork is passed through as it is.
      const artwork = item.coverUrl && !coverMissed(item.coverUrl)
        ? [{ src: coverUrlAtSize(item.coverUrl, 'xl'), sizes: '768x768' }] : [];
      navigator.mediaSession.metadata = new window.MediaMetadata({
        title: item.title || 'unknown',
        artist: item.artist || '',
        album: item.album || 'Domovoi',
        artwork,
      });
    } catch {}
  };
  // While casting, the OS media controls name the room's song too.
  React.useEffect(() => {
    if (target.kind === 'room' && shown) updateMediaSession(shown);
  }, [target.kind, shown ? shown.uid : null, shown ? shown.title : null]); // eslint-disable-line
  React.useEffect(() => {
    if (!('mediaSession' in navigator)) return;
    const ms = navigator.mediaSession;
    const set = (a, h) => { try { ms.setActionHandler(a, h); } catch {} };
    if (listeningNow) {
      // A headset key or a pulled headphone plug sends "pause": it stops
      // THIS browser, never the room.
      set('play', () => listenCtl.tapToHear());
      set('pause', () => listenCtl.end()); set('stop', () => listenCtl.end());
    } else {
      set('play', play); set('pause', pause);
      set('previoustrack', prev); set('nexttrack', next);
      set('seekbackward', () => seekBy(-10));
      set('seekforward', () => seekBy(10));
      set('seekto', (d) => { if (d.seekTime != null) seek(d.seekTime); });
      set('stop', stop);
    }
    return () => ['play','pause','previoustrack','nexttrack','seekbackward','seekforward','seekto','stop']
      .forEach((a) => set(a, null));
  }, [next, prev, seek, seekBy, listeningNow]);

  // The lock screen says what this is, and puts the own song back after.
  const listenTitle = listening ? listening.title : null;
  const listenName = listening ? listening.name : null;
  React.useEffect(() => {
    if (!('mediaSession' in navigator)) return;
    if (!listeningNow) {
      if (currentRef.current) updateMediaSession(currentRef.current);
      else { try { navigator.mediaSession.metadata = null; } catch {} }
      return;
    }
    updateMediaSession({ title: listenTitle || `Listening along with ${listenName}`,
                         artist: [listening.artist, `with ${listenName}`].filter(Boolean).join(' · ') });
  }, [listeningNow, listenTitle, listenName]); // eslint-disable-line

  React.useEffect(() => {
    if ('mediaSession' in navigator) {
      navigator.mediaSession.playbackState =
        listeningNow || status === 'playing' ? 'playing' : status === 'paused' ? 'paused' : 'none';
    }
  }, [status, listeningNow]);

  // ── Keyboard shortcuts (ignore when typing in a field) ─────────────
  React.useEffect(() => {
    const onKey = (e) => {
      const t = e.target;
      if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT' || t.isContentEditable)) return;
      // Space on a focused button would both click it and toggle playback —
      // let the button handle its own key.
      if (e.key === ' ' && t && t.tagName === 'BUTTON') return;
      // Listening along: the keys never reach the room; volume only.
      if (listenCtl.active() && e.key !== 'ArrowUp' && e.key !== 'ArrowDown') return;
      switch (e.key) {
        case ' ': e.preventDefault(); toggle(); break;
        case 'ArrowRight': if (e.shiftKey) next(); else seekBy(5); break;
        case 'ArrowLeft': if (e.shiftKey) prev(); else seekBy(-5); break;
        case 'ArrowUp': e.preventDefault(); setVolume(volume + 0.05); break;
        case 'ArrowDown': e.preventDefault(); setVolume(volume - 0.05); break;
        case 'n': next(); break;
        case 'p': prev(); break;
        default: break;
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [toggle, next, prev, seekBy, setVolume, volume]);

  // ── Casting (Spotify-Connect-style hand-off) ───────────────────────
  // `startSec`: how far into items[0] the room should start (the listener's
  // place in the current song). Sent only when items[0] is itself the first
  // id, i.e. a library track: otherwise it belongs to a song not sent.
  // `paused`: the room takes the queue and waits there, paused, until play
  // (`start_paused`) — a cast from a player that was paused. A core from
  // before 2026-10-01 ignores it and plays, as every cast used to.
  const castRoomLoad = React.useCallback(async (roomId, items, startSec = 0, { paused = false } = {}) => {
    const trackIds = _castTrackIds(items);
    if (!trackIds.length) throw _castRefused();
    const body = { room_id: roomId, track_ids: trackIds };
    const first = (items || [])[0];
    const at = Math.floor(Number(startSec) || 0);
    if (at >= 2 && first && first.kind === 'library' && first.trackId === trackIds[0]) body.start_sec = at;
    if (paused) body.start_paused = true;
    // Up next goes with the queue (P4): this browser's session carries on
    // in the room (the room's server refills it from there); without one
    // the room arms its own for what was cast.
    const u = upNextRef.current;
    if (u && u.id && !u.ended) body.up_next_session_id = u.id;
    if (!autoplayPrefRef.current) body.autoplay = false;
    Object.assign(body, upNextListenerFields());
    await apiPost('/api/music/play-tracks', body);
  }, []);
  /* The room plays `item` now, if its queue holds that song: the entry
   * after the one playing first, else the nearest before it. True when it
   * jumped. */
  const castRoomPlayEntry = async (roomId, item) => {
    if (!item || item.trackId == null) return false;
    let q = null;
    try { q = await apiGet(`${roomQueuePath(roomId)}?device_id=${encodeURIComponent(DeviceIdentity.id())}`); }
    catch { return false; }
    const items = (q && q.items) || [];
    const cur = items.findIndex((x) => x && x.playing);
    const hits = items.map((x, j) => ({ x, j })).filter(({ x }) => x && x.track_id === item.trackId);
    const hit = hits.find(({ j }) => j > cur) || hits[hits.length - 1];
    if (!hit) return false;
    await roomPlayEntry(roomId, hit.x.song_id);
    return true;
  };
  const castRoomJump = React.useCallback(async (roomId, i) => {
    // Re-cast from the chosen index onward so "play this queue item" works remotely.
    const items = queueRef.current.slice(i);
    // A station the room plays through its plugin (SDK 1.10).
    const roomPlay = _castRoomPlayPath(items[0]);
    if (roomPlay) { await apiPost(roomPlay, { room_id: roomId }); return; }
    await castRoomLoad(roomId, items);
  }, [castRoomLoad]);

  /* A room's now-playing row, read now; null when it can't be read. */
  const readRoom = async (roomId) => {
    try {
      const all = await apiGet('/api/music/now-playing');
      return (all || []).find((r) => r && r.room_id === roomId) || null;
    } catch { return null; }
  };

  /* Where playback goes: a room, or back to this browser. Resolves to what
   * happened — { kind, roomId?, startIndex, startSec, left, leftPaused,
   * playing?, paused? } — so the picker can say when a room it left would
   * not pause.
   *
   *   browser → room   the room starts on the current track at this
   *                    browser's position; it is told first, and this
   *                    browser goes quiet only once it has taken the queue.
   *   room → room      the new room starts where the old one had got to
   *                    (_castFollowRoom on a fresh reading), then the old
   *                    room is paused.
   *   room → browser   the room is paused first, then this browser picks up
   *                    on the room's track at the room's time — playing only
   *                    if the room was playing and took the pause, else
   *                    waiting there, paused.
   * The room starts the way the player it takes over from was: playing, or
   * PAUSED at that place (`paused: true`, the core's start_paused) when
   * this browser or the old room was paused — Spotify Connect's hand-off.
   * Before 2026-10-01 a cast from a paused browser started the room playing.
   * A queue with nothing a room can play is refused before anything
   * changes, with an error carrying `castRefused`.
   *
   * One change of target at a time: castTo below queues this behind any
   * cast still on its way, and it reads where playback is from targetRef.
   * A "play here" made after the pick (`gen` is the play-here count at the
   * pick) wins: what is left of this is not done, and a room that already
   * took the queue is paused again — { kind: 'superseded', roomId, sent,
   * undone }. */
  const castToNow = React.useCallback(async (nextTarget, gen = playHereGenRef.current) => {
    const superseded = () => gen !== playHereGenRef.current;
    if (superseded()) return { kind: 'superseded', roomId: nextTarget.roomId || null, sent: false };
    const target = targetRef.current;
    if (nextTarget.kind === 'room') {
      const from = target.kind === 'room' ? target.roomId : null;
      let at = Math.max(0, index);
      let startSec = 0;
      let sourcePlaying = true;
      const liveEl = from ? null : activeEl();
      if (from) {
        const np = (await readRoom(from)) || remoteNpRef.current;
        ({ at, sec: startSec } = _castFollowRoom(queue, index, np));
        // A room that can't be read at all is taken to be playing, as before.
        if (np) sourcePlaying = np.state === 'play';
        if (superseded()) return { kind: 'superseded', roomId: nextTarget.roomId, sent: false };
      } else {
        if (liveEl) startSec = liveEl.currentTime || 0;
        sourcePlaying = liveEl ? !liveEl.paused : statusRef.current === 'playing';
      }
      const items = queue.slice(at);
      // A station (a plugin item with a room route, SDK 1.10) goes to the
      // room by its plugin's route, alone: it is live, so it starts playing
      // there whatever this browser was doing.
      const roomPlay = _castRoomPlayPath(items[0]);
      // Nothing a room can play: say so before touching playback, and never
      // switch the target to a room that was sent nothing.
      if (!roomPlay && !_castTrackIds(items).length) throw _castRefused();
      const paused = !sourcePlaying && !roomPlay;
      try {
        if (roomPlay) await apiPost(roomPlay, { room_id: nextTarget.roomId });
        else await castRoomLoad(nextTarget.roomId, items, startSec, { paused });
      } catch (e) {
        // The room refused: this browser (or the old room) plays on.
        console.warn('cast to room failed', e);
        throw e;
      }
      if (superseded()) {
        // A play here came while the room was taking the queue. It has
        // already paused the room it left and is playing in this browser;
        // the room that took this queue must not start it.
        let undone = true;
        try { await _roomControl('pause', nextTarget.roomId); }
        catch (e) { undone = false; console.warn(`pausing ${nextTarget.roomId} failed`, e); }
        return { kind: 'superseded', roomId: nextTarget.roomId, sent: true, undone };
      }
      // Only now that the room has it: silence this browser.
      const g = graphRef.current;
      if (g) g.els.forEach((el) => { try { el.pause(); } catch {} });
      if (liveEl && queue[at]) heldRef.current = { uid: queue[at].uid, sec: startSec };
      remoteNpRef.current = null;
      setRemoteNp(null);
      setIndex(at);
      moveTarget(nextTarget);
      setStatus(paused ? 'paused' : 'playing');
      const left = from && from !== nextTarget.roomId ? from : null;
      let leftPaused = false;
      if (left) {
        try { await _roomControl('pause', left); leftPaused = true; }
        catch (e) { console.warn(`pausing ${left} failed`, e); }
      }
      return { kind: 'room', roomId: nextTarget.roomId, startIndex: at, startSec, left, leftPaused, paused };
    }
    if (target.kind !== 'room' || !target.roomId) {
      return { kind: 'browser', left: null, playing: status === 'playing' };
    }
    const room = target.roomId;
    // Where the room is (the last poll's row if it can't be read now), and
    // whether it was playing; then pause it BEFORE this browser makes a sound.
    const np = (await readRoom(room)) || remoteNpRef.current;
    const wasPlaying = !!(np && np.state === 'play');
    let leftPaused = true;
    try { await _roomControl('pause', room); }
    catch (e) { leftPaused = false; console.warn(`pausing ${room} failed`, e); }
    // A play here came meanwhile: it paused the room and plays here already.
    if (superseded()) return { kind: 'superseded', roomId: null, sent: false, left: room, leftPaused };
    const follow = _castFollowRoom(queue, index, np);
    const item = queue[follow.at] || null;
    // The room's track unknown (stopped, or playing something not in this
    // queue): where this browser was when it cast, if it is that item.
    const held = heldRef.current;
    const sec = follow.known ? follow.sec : (held && item && held.uid === item.uid ? held.sec : 0);
    remoteNpRef.current = null;
    setRemoteNp(null);
    moveTarget({ kind: 'browser' });
    // Up next comes home with the music: the session the room carried on
    // moves back to this browser (P4). One the room no longer has (another
    // play replaced it) is dropped here; the queue starts a new one when
    // it is nearly over.
    const un = upNextRef.current;
    if (un && un.id) {
      _upNextCall('POST', `/api/music/up-next/sessions/${un.id}/move`,
        { target: { kind: 'device', device_id: DeviceIdentity.id() } })
        .catch(() => { if (upNextRef.current && upNextRef.current.id === un.id) dropUpNext(); });
    }
    // A "Listen along" pressed while this hand-back was on its way is the
    // newer choice: hold the song here, silent, and let the join go on
    // (playing it would end the join, with nothing said).
    const overtaken = listenCtl.active();
    const playing = !!(item && wasPlaying && leftPaused && !overtaken);
    if (item) {
      setIndex(follow.at);
      if (playing) loadAndPlay(item, { resumeSec: sec });
      else cueAt(item, sec);
    } else {
      setStatus('stopped');
    }
    return { kind: 'browser', left: room, leftPaused, leftWasPlaying: wasPlaying, playing,
             startIndex: follow.at, startSec: sec };
  }, [queue, index, status, castRoomLoad, loadAndPlay, cueAt]);

  /* A cast takes seconds (the room readies its stream first), and the
   * picker can be closed and opened again meanwhile, so a second pick can
   * come while the first is on its way. Before 2026-10-01 both started from
   * the target as it was: office then den from this browser left BOTH rooms
   * playing, office never paused or watched again; office then "This
   * browser" did nothing and the cast to office landed after. Now each pick
   * waits for the one before it and starts from where it left things. Same
   * rule as the Android app's PlayerController.castTo. The play-here count
   * is read at the PICK: a play here after it beats it, even while it
   * waits its turn. */
  const castChainRef = React.useRef(Promise.resolve());
  const castTo = React.useCallback((nextTarget) => {
    listenCtl.end();
    const gen = playHereGenRef.current;
    const run = castChainRef.current.then(() => castToNow(nextTarget, gen));
    castChainRef.current = run.catch(() => {});
    return run;
  }, [castToNow]);

  /* The house took the join: this browser's own music pauses, and a cast
   * is let go of with its room playing on (nothing is sent to it), as on
   * the phones. A cast still on its way finishes first (listenTo). */
  listenHooksRef.current.beforeStart = () => {
    saveSpokenPosition(true);
    const g = graphRef.current;
    if (g) g.els.forEach((el) => { try { el.pause(); } catch {} });
    if (targetRef.current.kind === 'room') {
      remoteNpRef.current = null;
      setRemoteNp(null);
      moveTarget({ kind: 'browser' });
      // The cast's Up next session stays with its room.
      dropUpNext();
      // The queue's row followed the room's song: this browser's player
      // holds that row too, waiting, not the song it was cast from.
      const row = queueRef.current[indexRef.current];
      if (row && row.src) cueAt(row, 0);
    }
    // Set for this browser's own song, which is not what plays now.
    if (sleepEndOfTrackRef.current || sleepEndOfChapterRef.current) cancelSleep();
    // A video (or any sound) on the page stops.
    try {
      document.querySelectorAll('video, audio').forEach((m) => { if (!m.muted) m.pause(); });
    } catch {}
    if (statusRef.current !== 'stopped') setStatus('paused');
  };
  const listenTo = React.useCallback((roomId, name) => {
    // After any cast still on its way, so joining lets go of where it landed.
    return listenCtl.listen(roomId, name, castChainRef.current);
  }, []); // eslint-disable-line
  const stopListening = React.useCallback(() => listenCtl.end(), []); // eslint-disable-line

  // Remote-mode poller: mirror the room's now-playing into our state.
  React.useEffect(() => {
    if (target.kind !== 'room') {
      if (remotePollRef.current) { clearInterval(remotePollRef.current); remotePollRef.current = null; }
      setRemoteNp(null);
      return;
    }
    // A reading that lands after the target moved on (back here, or to
    // another room) is dropped: it would mark this browser paused while it
    // plays, or hand the next cast the old room's place.
    let live = true;
    stationRef.current = null;
    const poll = async () => {
      const asked = ++roomReadRef.current.asked;
      try {
        const all = await apiGet('/api/music/now-playing');
        const np = (all || []).find((r) => r.room_id === target.roomId);
        if (np && live && asked > roomReadRef.current.applied) {
          roomReadRef.current.applied = asked;
          const before = remoteNpRef.current;
          remoteNpRef.current = np;
          const song = np.song || {};
          const q = queueRef.current;
          const i = indexRef.current;
          // The same song queued twice in a row: a new entry in the room is
          // the second one.
          if (before && before.song_id != null && np.song_id != null && before.song_id !== np.song_id
              && np.track_id != null && q[i] && q[i + 1]
              && q[i].trackId === np.track_id && q[i + 1].trackId === np.track_id) setIndex(i + 1);
          const cur = q[i];
          let otherStream = false;
          if (cur && cur.kind !== 'library' && np.track_id == null && song.file) {
            const first = stationRef.current;
            if (!first || first.uid !== cur.uid) stationRef.current = { uid: cur.uid, file: song.file };
            else otherStream = first.file !== song.file;
          }
          setStatus(np.state === 'play' ? 'playing' : np.state === 'pause' ? 'paused' : 'stopped');
          setRemoteNp({
            room_id: np.room_id, track_id: np.track_id ?? null, state: np.state,
            song_id: np.song_id ?? null, title: song.title || null, artist: song.artist || null,
            album: song.album || null, file: song.file || null, other_stream: otherStream,
            elapsed_sec: Number(np.elapsed_sec) || 0,
            duration_sec: song.duration_sec || null,
            readAt: _roomClock(),
          });
        }
      } catch {}
    };
    rereadRoomRef.current = poll;
    poll();
    remotePollRef.current = setInterval(poll, 2000);
    // A change made by voice or from another device: read now, not in 2 s.
    const off = typeof stateBus !== 'undefined' && stateBus.subscribe
      ? stateBus.subscribe((ev) => { if (ev && ev.type === 'music.now_playing.changed') poll(); }) : null;
    return () => {
      live = false;
      rereadRoomRef.current = () => {};
      if (off) off();
      if (remotePollRef.current) { clearInterval(remotePollRef.current); remotePollRef.current = null; }
    };
  }, [target]);

  const getAnalyser = React.useCallback(() => (graphRef.current ? graphRef.current.analyser : null), []);

  // Cleanup on unmount.
  React.useEffect(() => () => {
    cancelAnimationFrame(rafRef.current);
    if (sleepTimerRef.current) clearInterval(sleepTimerRef.current);
    if (remotePollRef.current) clearInterval(remotePollRef.current);
    const g = graphRef.current;
    if (g) { try { g.ctx.close(); } catch {} }
  }, []);

  // Register the PWA service worker once (best-effort). The manifest link
  // is added by the integration in index.html; SW registration lives here
  // so it ships with the player.
  React.useEffect(() => {
    if ('serviceWorker' in navigator) {
      navigator.serviceWorker.register('/sw.js').catch((e) => console.debug('sw register skipped', e));
    }
  }, []);

  const value = {
    available: true,
    queue, index, current: shown, playingIndex, status,
    positionSec, durationSec, buffered,
    volume, muted, eqBands, eqEnabled, playbackRate,
    target, remoteNp, sleepRemainingSec, recent, goneNotice,
    playItems, enqueue, playNext, removeAt, moveItem, clearQueue, jumpTo,
    // Up next.
    upNext, autoplay: autoplayPref, playFromList, playList, setAutoplay, lessLikeThis, setUpNextListener,
    toggle, play, pause, stop, closePlayer, next, prev, seek, seekBy,
    setVolume, toggleMute,
    setEqBand, resetEq, setEqEnabled, setPlaybackRate,
    setSleep, cancelSleep,
    castTo, rereadRoom, getAnalyser,
    offline: OfflineCache,
    // Listen along.
    listening, listenNotice, canListenTo, listenTo, stopListening,
    listenControl: listenCtl.control, tapToHear: listenCtl.tapToHear,
    // Spoken audio (podcasts / audiobooks).
    playSpoken, jumpToChapter, spoken: SpokenAudio,
    listenerPersonId, setListenerPersonId,
    // Helper builders exposed so pages don't re-import them.
    itemFromTrack, itemFromSource, itemFromEpisode, itemFromBook, itemsFromBook,
  };

  return (
    <PlaybackContext.Provider value={value}>
      {children}
      <MiniPlayer/>
    </PlaybackContext.Provider>
  );
};

/* ═══════════════════════════════════════════════════════════════════════
 * Global docked mini-player. Rendered by the provider so it appears on
 * every page. Collapses to nothing when the queue is empty.
 *
 * One bar, two layouts (styles.css, "Docked player"):
 *   desktop  cover and title | transport over a seek bar | sleep timer,
 *            volume, queue, cast target, and "open full player" (the
 *            expanded player, PlayerSheet). The queue and the cast target
 *            float above the bar.
 *   phone    (760px and below) one 64px row of what a thumb needs: cover,
 *            title/artist, play/pause, next, and "open player" — which
 *            opens the same PlayerSheet, where everything else went. A 2px
 *            line on the bar's top edge keeps the position visible.
 * The cover and title are a button too: it opens PlayerSheet at any width.
 * `mp-desk` marks what only a desktop shows and `mp-phone` what only a
 * phone shows, so the phone never gets a squeezed copy of the desktop row.
 * ═══════════════════════════════════════════════════════════════════════ */
// styles.css's phone breakpoint, for the few things CSS can't do alone.
const _MP_PHONE = '(max-width: 760px)';
// Listen to a MediaQueryList (null: nothing to listen to); returns the
// unsubscribe. addListener is the pre-2020 Safari spelling.
const _mpOnMediaChange = (mq, fn) => {
  if (!mq) return () => {};
  if (mq.addEventListener) { mq.addEventListener('change', fn); return () => mq.removeEventListener('change', fn); }
  if (mq.addListener) { mq.addListener(fn); return () => mq.removeListener(fn); }
  return () => {};
};
/* The expanded player's address. The Music page's Player tab was
 * #music/player until 2026-11-12; the player is now a sheet over any page,
 * and that address (a bookmark, the manual, an old link) opens it over
 * Music. The address is rewritten to #music in place before anything reads
 * it — at load, and first among the hashchange listeners (this file's is
 * added before the shell's and the pages') — so the Music page never sees
 * a tab it doesn't have, and the sheet's own history entry (pushed by
 * MiniPlayer) sits on top of #music: Back closes the sheet, then leaves. */
const PLAYER_SHEET_ROUTE = 'music/player';
const _mpSheetHub = { openers: new Set(), atLoad: false };
/* Open the expanded player from anywhere (a link, another page). False
 * when there is nothing to show (nothing queued) or no player mounted. */
const openPlayerSheet = () => {
  let opened = false;
  _mpSheetHub.openers.forEach((fn) => { if (fn()) opened = true; });
  return opened;
};
const _mpTakeSheetRoute = () => {
  let route = '';
  try { route = String(window.location.hash || '').replace(/^#/, '').toLowerCase().replace(/\/+$/, ''); } catch { return false; }
  if (route !== PLAYER_SHEET_ROUTE) return false;
  try { window.history.replaceState(window.history.state, '', '#music'); } catch { /* the old address stays */ }
  return true;
};
try {
  if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
    _mpSheetHub.atLoad = _mpTakeSheetRoute();
    window.addEventListener('hashchange', () => { if (_mpTakeSheetRoute()) openPlayerSheet(); });
  }
} catch { /* no window: nothing to route */ }

const MiniPlayer = () => {
  const p = usePlayback();
  const [showQueue, setShowQueue] = React.useState(false);
  // Which queue the queue panel shows: 'browser' or a room (PlayerQueueView).
  const [queueView, setQueueView] = React.useState('browser');
  const [sheetQueue, setSheetQueue] = React.useState(0);   // bumped: the sheet opens on Queue
  const [showCast, setShowCast] = React.useState(false);
  const [showLyrics, setShowLyrics] = React.useState(false);
  // 'closed' | 'open' | 'closing' (the shrink back into the bar is running).
  const [sheet, setSheet] = React.useState('closed');
  const sheetOpen = sheet !== 'closed';
  const hasItem = !!(p.available && p.current);
  const listening = !!p.listening;
  // A failed "Stop and close" is said here, in the page's usual toast.
  const [fire, toastNode] = (typeof useToast === 'function' ? useToast : () => [null, null])();
  // A song deleted from the library while it played (S2-18): say what
  // happened to it, once.
  const goneAt = p.goneNotice ? p.goneNotice.at : null;
  React.useEffect(() => {
    if (!goneAt || typeof fire !== 'function') return;
    const n = p.goneNotice;
    const what = n.title ? `“${n.title}”` : 'That song';
    fire(`${what} isn't in the library any more, so ${n.skipped ? 'the next song is playing' : 'the music stopped'}.`);
  }, [goneAt]); // eslint-disable-line
  // Why listening along didn't start, or ended: the house's sentence.
  const noticeAt = p.listenNotice ? p.listenNotice.at : null;
  React.useEffect(() => {
    if (noticeAt && typeof fire === 'function') fire(p.listenNotice.text);
  }, [noticeAt]); // eslint-disable-line
  React.useEffect(() => {
    if (!listening) return;
    setShowQueue(false); setShowCast(false); setShowLyrics(false);
  }, [listening]);
  const closeBar = async () => {
    try { await p.closePlayer(); }
    catch (e) {
      if (typeof fire !== 'function') return;
      if (typeof reportMutationFailure === 'function') reportMutationFailure(fire, 'stop', e);
      else fire("couldn't stop the room — the player is still open", { tone: 'err' });
    }
  };
  // The library song whose lyrics the bar offers (lyrics.jsx, loaded after
  // this file); none for radio, podcasts, audiobooks and plugin streams. A
  // lyrics.jsx that failed to load must not take the player down with it.
  const lyrId = (hasItem || listening) && typeof lyricsTrackIdFor === 'function' ? lyricsTrackIdFor(p) : null;
  // Read the song's lyrics as it starts — one quiet read, shared with every
  // lyrics surface (useLyrics): the float and the sheet open on them at
  // once, and a viewer the server refuses loses the button as the song
  // starts, not when it is pressed. (Which function runs is fixed for the
  // life of the page, so the hooks inside always run in the same order.)
  (typeof useLyrics === 'function' ? useLyrics : () => null)(lyrId);
  React.useEffect(() => { if (lyrId == null) setShowLyrics(false); }, [lyrId]);

  // The expanded player (PlayerSheet) is a history entry of its own, so
  // Back (the phone's gesture, the browser's button) closes it instead of
  // leaving the page it was opened over. Closing it any other way pops that
  // entry again — unless something else (a tab in the strip, a link) has
  // already pushed past it, which closes the sheet too. Closing it in place
  // (chevron, Escape, Back, a swipe down) hands focus back to the bar
  // control that opened it; a close that came with a new page leaves focus
  // to that page. Opening and closing animate in PlayerSheet: it grows out
  // of the bar (barRef) and shrinks back into it, then says onClosed.
  const barRef = React.useRef(null);
  const infoRef = React.useRef(null);     // the cover and title (every width)
  const deskOpenRef = React.useRef(null); // the desktop's chevron
  const expandRef = React.useRef(null);   // the phone's "open player"
  const openerRef = React.useRef('expand');
  const refocusRef = React.useRef(false);
  const openHashRef = React.useRef('');
  const sheetRef = React.useRef('closed');
  sheetRef.current = sheet;
  const openSheet = (from) => {
    if (sheetRef.current !== 'closed') return;
    setShowQueue(false);
    setShowCast(false);
    setShowLyrics(false);
    openerRef.current = from || 'expand';
    openHashRef.current = window.location.hash;
    try { window.history.pushState({ domovoiPlayerSheet: true }, ''); } catch {}
    sheetRef.current = 'open';
    setSheet('open');
  };
  // `instant`: no shrink (the bar itself is going away).
  const closeSheet = React.useCallback((refocus, instant) => {
    if (sheetRef.current === 'closed') return;
    refocusRef.current = refocus !== false;
    sheetRef.current = instant ? 'closed' : 'closing';
    setSheet(instant ? 'closed' : 'closing');
    try {
      const st = window.history.state;
      if (st && st.domovoiPlayerSheet) window.history.back();
    } catch {}
  }, []);
  // A step in history already happened: just close (no back of our own).
  const sheetGone = React.useCallback((refocus) => {
    if (sheetRef.current !== 'open') return;
    refocusRef.current = refocus;
    sheetRef.current = 'closing';
    setSheet('closing');
  }, []);
  const sheetClosed = React.useCallback(() => {
    sheetRef.current = 'closed';
    setSheet('closed');
  }, []);
  // openPlayerSheet() and #music/player reach this bar through the hub.
  const openRef = React.useRef(null);
  openRef.current = () => {
    if (!hasItem || listening) return false;
    if (sheetRef.current === 'closed') openSheet('info');
    return true;
  };
  // openQueueFor(room): the queue panel, aimed at that room.
  const queueRef = React.useRef(null);
  queueRef.current = (room) => {
    if (!hasItem || listening) return false;
    setQueueView(room || 'browser');
    let phone = false;
    try { phone = typeof window.matchMedia === 'function' && window.matchMedia(_MP_PHONE).matches; } catch {}
    if (phone) {
      setSheetQueue((n) => n + 1);
      if (sheetRef.current === 'closed') openSheet('queue');
    } else {
      setShowCast(false); setShowLyrics(false); setShowQueue(true);
    }
    return true;
  };
  React.useEffect(() => {
    const fn = (room) => (queueRef.current ? queueRef.current(room) : false);
    _mpQueueHub.openers.add(fn);
    return () => { _mpQueueHub.openers.delete(fn); };
  }, []);
  React.useEffect(() => {
    const fn = () => (openRef.current ? openRef.current() : false);
    _mpSheetHub.openers.add(fn);
    // An address that asked for the player as the page loaded: open it if
    // something is already queued, else Music is where it lands.
    if (_mpSheetHub.atLoad) { _mpSheetHub.atLoad = false; fn(); }
    return () => { _mpSheetHub.openers.delete(fn); };
  }, []);
  React.useEffect(() => {
    if (!sheetOpen) return undefined;
    // Any history step while it is open leaves the entry it pushed — the
    // back gesture, or a tab's new hash. (Not only a step to a state-less
    // entry: after a tab and back again, the entry behind this sheet's can
    // be an older sheet's, and back must still close this one.)
    const onPop = () => sheetGone(window.location.hash === openHashRef.current);
    // A new address closes it — except #music/player rewritten to the
    // #music it was opened over (the link asked for what is showing).
    const onHash = () => {
      if (window.location.hash === openHashRef.current) return;
      sheetGone(false);
    };
    // Escape: unless something inside took it (the visualizer's preset
    // list), or the visualizer is full screen (Escape leaves that first).
    const onKey = (e) => {
      if (e.key !== 'Escape' || e.defaultPrevented) return;
      try { if (document.fullscreenElement || document.webkitFullscreenElement) return; } catch {}
      closeSheet();
    };
    // A page in the sidebar or the phone's strip closes it — the one
    // already showing too, which changes no hash. React has handled the tap
    // at its root before it bubbles up to the document, so a page that
    // navigated has already pushed past the sheet's entry and closeSheet
    // doesn't go back.
    const onTap = (e) => {
      const t = e && e.target;
      if (t && t.closest && t.closest('.sidebar .nav-item')) closeSheet(false);
    };
    window.addEventListener('popstate', onPop);
    window.addEventListener('hashchange', onHash);
    window.addEventListener('keydown', onKey);
    document.addEventListener('click', onTap);
    return () => {
      window.removeEventListener('popstate', onPop);
      window.removeEventListener('hashchange', onHash);
      window.removeEventListener('keydown', onKey);
      document.removeEventListener('click', onTap);
    };
  }, [sheetOpen, closeSheet, sheetGone]);
  React.useEffect(() => {
    if (sheetOpen || !refocusRef.current) return;
    refocusRef.current = false;
    // Back to what opened it; a control the width now hides can't take
    // focus, so the cover-and-title button (shown at every width) does.
    const want = { info: infoRef, desk: deskOpenRef, expand: expandRef }[openerRef.current] || expandRef;
    const shown = (r) => r.current && r.current.focus && (r.current.offsetParent !== null || r.current.offsetParent === undefined);
    const b = shown(want) ? want.current : (infoRef.current || want.current);
    if (b && b.focus) { try { b.focus({ preventScroll: true }); } catch {} }
  }, [sheetOpen]);
  // Clearing the queue from the sheet empties the player out from under it.
  React.useEffect(() => { if (sheetOpen && (!hasItem || listening)) closeSheet(false, true); },
    [sheetOpen, hasItem, listening, closeSheet]);
  // While the bar shows, <html> carries .mp-docked: styles.css turns it
  // into --player-h, which toasts and notices add to their offset so they
  // float above the bar instead of over its play button.
  React.useEffect(() => {
    const root = document.documentElement;
    if (!(hasItem || listening) || !root || !root.classList) return undefined;
    root.classList.add('mp-docked');
    return () => root.classList.remove('mp-docked');
  }, [hasItem, listening]);
  // The other way round: a desktop window narrowed to a phone's width
  // hides the buttons that toggle the floating queue, cast target and
  // lyrics (and the 380px queue is wider than the screen), so close them.
  const panelOpen = showQueue || showCast || showLyrics;
  React.useEffect(() => {
    if (!panelOpen || typeof window.matchMedia !== 'function') return undefined;
    const mq = window.matchMedia(_MP_PHONE);
    return _mpOnMediaChange(mq, () => {
      if (mq.matches) { setShowQueue(false); setShowCast(false); setShowLyrics(false); }
    });
  }, [panelOpen]);

  if (p.listening) {
    const l = p.listening;
    return (
      <>
        {showLyrics && lyrId != null && typeof LyricsFloat === 'function' && (
          // The room's song at the moment it is heard here. A measured delay
          // has its own nudge; else the room's clock and the room's nudge.
          <LyricsFloat trackId={lyrId}
                       follow={{ kind: 'room', roomId: l.host, np: l.np,
                                 nudgeKey: l.measured ? `listening:${l.host}` : l.host }}
                       onClose={() => setShowLyrics(false)}/>
        )}
        {toastNode}
        <ListenAlongBar p={p} lyrics={lyrId != null && typeof LyricsFloat === 'function'}
                        showLyrics={showLyrics} onLyrics={() => setShowLyrics((v) => !v)}/>
      </>
    );
  }
  if (!hasItem) return toastNode || null;
  const it = p.current;
  const dur = p.durationSec || it.durationSec || 0;
  const pct = dur > 0 ? Math.min(100, (p.positionSec / dur) * 100) : 0;
  const remote = p.target.kind === 'room';
  // A song still loading will play: the button stays Pause between songs.
  const playing = p.status === 'playing' || p.status === 'loading';

  return (
    <>
      {showQueue && <QueuePanel p={p} onClose={() => setShowQueue(false)}
                                view={queueView} onView={setQueueView} fire={fire}/>}
      {showCast && <CastMenu p={p} onClose={() => setShowCast(false)}/>}
      {showLyrics && lyrId != null && typeof LyricsFloat === 'function' && (
        <LyricsFloat trackId={lyrId}
                     follow={remote ? { kind: 'room', roomId: p.target.roomId } : { kind: 'local' }}
                     onClose={() => setShowLyrics(false)}/>
      )}
      {sheetOpen && <PlayerSheet p={p} closing={sheet === 'closing'} originRef={barRef}
                                 onClose={() => closeSheet()} onClosed={sheetClosed}
                                 queueView={queueView} onQueueView={setQueueView} queueAsk={sheetQueue}
                                 fire={fire}/>}
      {toastNode}
      {/* `--dock-bottom` is 0 on a desktop and the phone strip's height at
          760px and below (styles.css), so on a phone the player docks ON
          TOP of the five tabs instead of covering them. */}
      {/* Hidden (not removed) while the expanded player covers it: on a
          desktop its left end, under the sidebar, would show beside the
          sheet. It is back as the sheet shrinks into it. */}
      <div className={`mini-player${sheet === 'open' ? ' under-sheet' : ''}`} ref={barRef}>
        <div className="mp-line mp-phone" aria-hidden="true"><span style={{ width: `${pct}%` }}/></div>
        {/* left: cover + title — a button: click, Enter or Space opens the
            expanded player, at every width */}
        <button type="button" className="mp-info" ref={infoRef} onClick={() => openSheet('info')}
                title="open player" aria-haspopup="dialog" aria-expanded={sheet === 'open'}>
          <CoverTile item={it} size={44}/>
          <span className="mp-text">
            <span className="mp-title">{it.title}</span>
            <span className="mp-sub mono">
              {remote && <span style={{ color: 'var(--brand-ink)' }}>◆ {p.target.roomId} · </span>}
              {it.artist || (it.seekable === false ? 'live stream' : '—')}
            </span>
          </span>
        </button>
        {/* center: transport + progress */}
        <div className="mp-center">
          <div className="mp-transport">
            <button className="btn btn-ghost btn-icon mp-desk" onClick={p.prev} title="previous" aria-label="previous">
              <Icon name="skip-back" size={14}/>
            </button>
            <button className="btn btn-primary btn-icon mp-play" onClick={p.toggle}
                    title={playing ? 'pause' : 'play'} aria-label={playing ? 'pause' : 'play'}>
              <Icon name={playing ? 'pause' : 'play'} size={16}/>
            </button>
            <button className="btn btn-ghost btn-icon" onClick={p.next} title="next" aria-label="next">
              <Icon name="skip-forward" size={14}/>
            </button>
          </div>
          <div className="mp-seek mp-desk">
            <span className="mono" style={{ fontSize: 10, color: 'var(--fg-faint)', width: 34, textAlign: 'right' }}>{fmtDur(p.positionSec)}</span>
            <div onClick={(e) => {
                   if (!it.seekable) return;
                   const r = e.currentTarget.getBoundingClientRect();
                   p.seek(((e.clientX - r.left) / r.width) * dur);
                 }}
                 style={{ flex: 1, height: 4, borderRadius: 2, background: 'var(--sunken)', overflow: 'hidden', cursor: it.seekable ? 'pointer' : 'default' }}>
              <div style={{ height: '100%', width: `${pct}%`, background: 'var(--brand)' }}/>
            </div>
            <span className="mono" style={{ fontSize: 10, color: 'var(--fg-faint)', width: 34 }}>{it.seekable ? fmtDur(dur) : 'live'}</span>
          </div>
        </div>
        {/* right: volume + queue + cast + expand (desktop) / open player (phone) */}
        <div className="mp-side">
          <div className="mp-side-desk mp-desk">
            {p.sleepRemainingSec != null && (
              <span className="mono mp-sleep" title="sleep timer">
                <Icon name="moon" size={11}/>{p.sleepRemainingSec < 0 ? 'end' : fmtDur(p.sleepRemainingSec)}
              </span>
            )}
            {!remote && (
              <div className="mp-vol">
                <IconButton name={p.muted || p.volume === 0 ? 'volume-x' : 'volume-2'} onClick={p.toggleMute}/>
                <input type="range" min={0} max={1} step={0.01} value={p.muted ? 0 : p.volume}
                       onChange={(e) => p.setVolume(Number(e.target.value))}
                       style={{ width: 70 }}/>
              </div>
            )}
            {/* lyrics: one floating panel at a time with the queue and the cast target */}
            {lyrId != null && (
              <IconButton name="mic-vocal" title="lyrics" aria-label="lyrics" aria-pressed={showLyrics}
                          onClick={() => { setShowQueue(false); setShowCast(false); setShowLyrics((s) => !s); }}
                          style={showLyrics ? { color: 'var(--brand-ink)' } : undefined}/>
            )}
            <IconButton name="list-music" onClick={() => { setShowLyrics(false); setShowQueue((s) => !s); }} title="queue"/>
            <IconButton name={remote ? 'cast' : 'monitor-speaker'}
                        onClick={() => { setShowLyrics(false); setShowCast((s) => !s); }}
                        title="cast target"
                        style={remote ? { color: 'var(--brand-ink)' } : undefined}/>
            {/* The expanded player, over this page (2026-11-12: it was the
                Music page's Player tab). */}
            <button ref={deskOpenRef} type="button" className="btn btn-ghost btn-icon"
                    onClick={() => openSheet('desk')} title="open full player" aria-label="open full player"
                    aria-haspopup="dialog" aria-expanded={sheet === 'open'}>
              <Icon name="chevron-up" size={14}/>
            </button>
          </div>
          <button ref={expandRef} className="btn btn-ghost btn-icon mp-phone mp-expand" onClick={() => openSheet('expand')}
                  title="open player" aria-label="open player"
                  aria-haspopup="dialog" aria-expanded={sheet === 'open'}>
            <Icon name="chevron-up" size={16}/>
          </button>
          <button className="btn btn-ghost btn-icon mp-close" onClick={closeBar}
                  title="Stop and close" aria-label="Stop and close">
            <Icon name="x" size={16}/>
          </button>
        </div>
      </div>
    </>
  );
};

/* ═══════════════════════════════════════════════════════════════════════
 * The expanded player (2026-11-12; it was the Music page's Player tab and,
 * on a phone, a sheet of its own). One component for every width, opened
 * from the docked bar — its cover and title, the desktop's chevron, the
 * phone's "open player", or #music/player — and grown out of it.
 *
 * Where it sits (styles.css, "The expanded player"): over everything but
 * the navigation. On a desktop that is the column right of the sidebar,
 * top to bottom, the topbar and the docked bar included; on a phone the
 * screen above the tab strip. The sidebar stays live so another page is
 * still one click away (a page there closes the sheet).
 *
 * What it carries: the cover, title and artist, the seek bar, previous /
 * play / next, volume and speed, where it plays, the sleep timer, offline
 * download, the spoken-audio skips and chapters — and a stage: the MilkDrop
 * visualizer (visualizer.jsx) drawn BEHIND a panel with three tabs, Lyrics
 * · Equalizer · Queue, plus Hide (no panel: the picture alone). The panel
 * is see-through by the amount the visualizer's own bar sets. With the
 * visualizer off, unsupported or casting, the panel is a plain card.
 *
 * Motion: opening animates the sheet's clip from the bar's box to its own
 * (280 ms) while the content fades up; closing runs it back (240 ms) and
 * unmounts after. The house ease, cubic-bezier(0.2, 0, 0, 1). With
 * prefers-reduced-motion: a 120 ms fade, nothing grows.
 *
 * A dialog (aria-modal): focus moves to its close chevron, Tab stays
 * inside, and closing hands focus back to the bar (MiniPlayer). Closes
 * with the chevron, Escape, Back, a swipe down on its header (touch), or a
 * page in the sidebar / strip.
 * ═══════════════════════════════════════════════════════════════════════ */
const _MP_OPEN_MS = 280;
const _MP_CLOSE_MS = 240;
const _MP_FADE_MS = 120;
const _MP_EASE = 'cubic-bezier(0.2, 0, 0, 1)';
const _MP_CLIP_FULL = 'inset(0px 0px 0px 0px)';
const _mpReducedMotion = () => {
  try { return !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches); }
  catch { return false; }
};
const _mpRect = (el) => {
  try { return el && typeof el.getBoundingClientRect === 'function' ? el.getBoundingClientRect() : null; }
  catch { return null; }
};
// The clip that leaves only `f` (the bar's box) of `s` (the sheet's box).
const _mpClipTo = (s, f) => `inset(${Math.max(0, f.top - s.top)}px ${Math.max(0, s.right - f.right)}px `
  + `${Math.max(0, s.bottom - f.bottom)}px ${Math.max(0, f.left - s.left)}px)`;

/* The panel the person picked last, kept for this browser tab's session
 * (sessionStorage, and in memory when that is refused). */
const _MP_TAB_KEY = 'domovoi-player-tab';
const _mpTabMem = { v: null };
const _mpTabGet = () => {
  try { const v = sessionStorage.getItem(_MP_TAB_KEY); if (v) return v; } catch { /* memory below */ }
  return _mpTabMem.v;
};
const _mpTabSet = (v) => {
  _mpTabMem.v = v;
  try { sessionStorage.setItem(_MP_TAB_KEY, v); } catch { /* kept in memory */ }
};

/* Which panel shows. `here`: the tab the open sheet has settled on or was
 * given by a tap (it stays through every song, even Lyrics on a song with
 * none found: skipping a song moves nothing untouched). Else the
 * session's pick while it still applies — Hide and Queue always do, the
 * Equalizer while this browser plays (not casting), Lyrics while the song
 * has some (or they are still loading) — else the default: Lyrics when
 * the song has them, otherwise the Equalizer, otherwise the Queue. */
const playerSheetTab = ({ here, picked, lyricsTab, lyricsFound, lyricsLoading, eqTab }) => {
  const usable = (t) => t === 'hide' || t === 'queue' || (t === 'eq' && eqTab) || (t === 'lyrics' && lyricsTab);
  if (here && usable(here)) return here;
  const withLyrics = lyricsTab && (lyricsFound || lyricsLoading);
  if (picked === 'hide' || picked === 'queue') return picked;
  if (picked === 'eq' && eqTab) return 'eq';
  if (picked === 'lyrics' && withLyrics) return 'lyrics';
  if (withLyrics) return 'lyrics';
  return eqTab ? 'eq' : 'queue';
};

const _MP_TAB_LABELS = { lyrics: 'Lyrics', eq: 'Equalizer', queue: 'Queue', hide: 'Hide' };

const PlayerSheet = ({ p, closing = false, originRef, onClose, onClosed,
                       queueView = 'browser', onQueueView = null, queueAsk = 0, fire = null }) => {
  const sheetRef = React.useRef(null);
  const innerRef = React.useRef(null);
  const closeRef = React.useRef(null);
  const drag = React.useRef(null);
  const onClosedRef = React.useRef(onClosed);
  onClosedRef.current = onClosed;

  // Focus moves in, to the close chevron.
  React.useEffect(() => {
    const b = closeRef.current;
    if (b && b.focus) { try { b.focus({ preventScroll: true }); } catch {} }
  }, []);

  // Grow out of the bar. (No Web Animations — an old browser, the test
  // harness — : it just appears.)
  React.useLayoutEffect(() => {
    const el = sheetRef.current;
    if (!el || typeof el.animate !== 'function') return;
    const inner = innerRef.current;
    const fade = (ms) => el.animate([{ opacity: 0 }, { opacity: 1 }], { duration: ms, easing: 'linear' });
    if (_mpReducedMotion()) { fade(_MP_FADE_MS); return; }
    const s = _mpRect(el);
    const f = _mpRect(originRef && originRef.current);
    if (!s || !f || !f.width || !f.height) { fade(_MP_FADE_MS); return; }
    el.animate([{ clipPath: _mpClipTo(s, f) }, { clipPath: _MP_CLIP_FULL }],
               { duration: _MP_OPEN_MS, easing: _MP_EASE });
    if (inner && typeof inner.animate === 'function') {
      inner.animate([{ opacity: 0, transform: 'translateY(24px)' }, { opacity: 1, transform: 'none' }],
                    { duration: _MP_OPEN_MS, easing: _MP_EASE });
    }
  }, []);

  // Shrink back into the bar, then let MiniPlayer unmount it.
  React.useEffect(() => {
    if (!closing) return undefined;
    let done = false;
    const finish = () => {
      if (done) return;
      done = true;
      if (onClosedRef.current) onClosedRef.current();
    };
    const el = sheetRef.current;
    if (!el || typeof el.animate !== 'function') { finish(); return undefined; }
    try { if (el.getAnimations) el.getAnimations({ subtree: true }).forEach((a) => a.cancel()); } catch {}
    const inner = innerRef.current;
    const d = drag.current;
    let anim;
    if (_mpReducedMotion()) {
      anim = el.animate([{ opacity: 1 }, { opacity: 0 }], { duration: _MP_FADE_MS, easing: 'linear', fill: 'forwards' });
    } else if (d && d.dy > 0) {
      // A swipe down carries on down, off the screen.
      anim = el.animate([{ transform: `translateY(${d.dy}px)` }, { transform: 'translateY(100%)' }],
                        { duration: 200, easing: _MP_EASE, fill: 'forwards' });
    } else {
      const s = _mpRect(el);
      const f = _mpRect(originRef && originRef.current);
      if (s && f && f.width && f.height) {
        anim = el.animate([{ clipPath: _MP_CLIP_FULL }, { clipPath: _mpClipTo(s, f) }],
                          { duration: _MP_CLOSE_MS, easing: _MP_EASE, fill: 'forwards' });
        if (inner && typeof inner.animate === 'function') {
          inner.animate([{ opacity: 1, transform: 'none' }, { opacity: 0, transform: 'translateY(24px)' }],
                        { duration: _MP_CLOSE_MS, easing: _MP_EASE, fill: 'forwards' });
        }
      } else {
        anim = el.animate([{ opacity: 1 }, { opacity: 0 }], { duration: _MP_FADE_MS, easing: 'linear', fill: 'forwards' });
      }
    }
    anim.onfinish = finish;
    anim.oncancel = finish;
    // A hidden browser tab may never run it: close all the same.
    const t = setTimeout(finish, _MP_CLOSE_MS + 400);
    return () => clearTimeout(t);
  }, [closing]);

  // A swipe down on the header (touch) closes it; a short one springs back.
  const onTouchStart = (e) => {
    const t = e.touches && e.touches[0];
    if (!t || closing) return;
    drag.current = { y0: t.clientY, t0: Date.now(), dy: 0 };
  };
  const onTouchMove = (e) => {
    const d = drag.current;
    const t = e.touches && e.touches[0];
    const el = sheetRef.current;
    if (!d || !t || !el || closing) return;
    d.dy = Math.max(0, t.clientY - d.y0);
    el.style.transform = d.dy ? `translateY(${d.dy}px)` : '';
  };
  const onTouchEnd = () => {
    const d = drag.current;
    const el = sheetRef.current;
    if (!d || !el || closing) return;
    const fast = d.dy > 32 && d.dy / Math.max(1, Date.now() - d.t0) > 0.6;
    if (d.dy > 96 || fast) { onClose(); return; }
    drag.current = null;
    const from = el.style.transform;
    el.style.transform = '';
    if (from && typeof el.animate === 'function' && !_mpReducedMotion()) {
      el.animate([{ transform: from }, { transform: 'none' }], { duration: 180, easing: _MP_EASE });
    }
  };

  // Tab and Shift+Tab stay inside.
  const onKeyDown = (e) => {
    if (e.key !== 'Tab') return;
    const el = sheetRef.current;
    if (!el || typeof el.querySelectorAll !== 'function') return;
    const list = Array.from(el.querySelectorAll(
      'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), '
      + 'textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
    )).filter((x) => x.offsetParent !== null);
    if (!list.length) return;
    const a = document.activeElement;
    const first = list[0];
    const last = list[list.length - 1];
    if (e.shiftKey && (a === first || !el.contains(a))) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && (a === last || !el.contains(a))) { e.preventDefault(); first.focus(); }
  };

  // "Playing on …" under the transport: where it plays, and the way to the
  // "play on" list, which sits at the bottom of the sheet — below the tall
  // panel, off a phone's screen (2026-11-28). It scrolls the list into
  // view and moves the focus there.
  const onRef = React.useRef(null);
  const toPlayOn = () => {
    const el = onRef.current;
    if (!el) return;
    try {
      if (typeof el.scrollIntoView === 'function') {
        el.scrollIntoView({ behavior: _mpReducedMotion() ? 'auto' : 'smooth', block: 'start' });
      }
    } catch {}
    try { if (el.focus) el.focus({ preventScroll: true }); } catch {}
  };

  const it = p.current;
  const dur = p.durationSec || it.durationSec || 0;
  const pct = dur > 0 ? Math.min(100, (p.positionSec / dur) * 100) : 0;
  const remote = p.target.kind === 'room';
  const playsOn = remote ? p.target.roomId : 'this browser';
  // A song still loading will play: the button stays Pause between songs.
  const playing = p.status === 'playing' || p.status === 'loading';
  const spoken = !!(it.meta && it.meta.itemType);
  const seekAt = (e) => {
    if (!it.seekable) return;
    const r = e.currentTarget.getBoundingClientRect();
    p.seek(((e.clientX - r.left) / r.width) * dur);
  };

  // ── the panel's tabs ───────────────────────────────────────────────
  // lyrics.jsx, music_player_panel.jsx and visualizer.jsx load after this
  // file; one that failed to load takes its part away, not the player.
  // (Which of them exist is fixed for the life of the page, so the hooks
  // below always run in the same order.)
  const lyrId = typeof lyricsTrackIdFor === 'function' && typeof LyricsView === 'function'
    ? lyricsTrackIdFor(p) : null;
  const lyr = (typeof useLyrics === 'function' ? useLyrics : () => null)(lyrId);
  const lyrDoc = lyr && lyr.state === 'ready' ? lyr.doc : null;
  const lyricsFound = !!(lyrDoc && ((lyrDoc.status === 'synced' && Array.isArray(lyrDoc.lines) && lyrDoc.lines.length)
    || (lyrDoc.text && (lyrDoc.status === 'plain' || lyrDoc.status === 'synced'))));
  const eqTab = !remote && typeof EqPanel === 'function';
  // The tab this opening of the sheet holds: only a tap (or a "queue"
  // link) moves it, never a change of song. The Android app does the same.
  const [here, setHere] = React.useState(() => (queueAsk ? 'queue' : null));
  // A "queue" link (openQueueFor) while the sheet is open: to the Queue tab.
  React.useEffect(() => { if (queueAsk) setHere('queue'); }, [queueAsk]);
  const [picked, setPicked] = React.useState(_mpTabGet);
  const lyricsLoading = !!(lyr && lyr.state === 'loading');
  const tab = playerSheetTab({
    here, picked, lyricsTab: lyrId != null, lyricsFound, lyricsLoading, eqTab,
  });
  // Settled once it is an answer: not while the first song's lyrics are
  // still loading, nor before a cast room has been read.
  const settled = !(lyricsLoading && tab === 'lyrics') && !(remote && !p.remoteNp);
  React.useEffect(() => { if (here == null && settled) setHere(tab); }, [here, settled, tab]);
  const tabs = [lyrId != null && 'lyrics', eqTab && 'eq', 'queue', 'hide'].filter(Boolean);
  const pickTab = (t) => {
    setHere(t);
    setPicked(t);
    _mpTabSet(t);
  };
  const tabKey = (e) => {
    const i = tabs.indexOf(tab);
    const to = e.key === 'ArrowRight' ? tabs[(i + 1) % tabs.length]
      : e.key === 'ArrowLeft' ? tabs[(i - 1 + tabs.length) % tabs.length]
      : e.key === 'Home' ? tabs[0] : e.key === 'End' ? tabs[tabs.length - 1] : null;
    if (!to) return;
    if (e.preventDefault) e.preventDefault();
    pickTab(to);
    try {
      const b = typeof document.getElementById === 'function' ? document.getElementById(`mp-tab-${to}`) : null;
      if (b && b.focus) b.focus();
    } catch {}
  };
  const tabStrip = (
    <div className="mp-tabs" role="tablist" aria-label="player panel" onKeyDown={tabKey}>
      {tabs.map((t) => (
        <button key={t} id={`mp-tab-${t}`} type="button" role="tab"
                className={`mp-tab${t === tab ? ' on' : ''}`} aria-selected={t === tab}
                aria-controls={t === 'hide' ? undefined : 'mp-tabpanel'} tabIndex={t === tab ? 0 : -1}
                title={t === 'hide' ? 'hide the panel' : undefined}
                onClick={() => pickTab(t)}>
          {_MP_TAB_LABELS[t]}
        </button>
      ))}
    </div>
  );
  const panel = tab === 'hide' ? null : (
    <div className={`mp-panel mp-panel-${tab}`} id="mp-tabpanel" role="tabpanel"
         aria-labelledby={`mp-tab-${tab}`}>
      {tab === 'lyrics' && (
        <LyricsView trackId={lyrId} height={480}
                    follow={remote ? { kind: 'room', roomId: p.target.roomId } : { kind: 'local' }}/>
      )}
      {tab === 'eq' && <EqPanel p={p}/>}
      {tab === 'queue' && (
        <PlayerQueueView p={p} sheet view={queueView} onView={onQueueView} fire={fire}/>
      )}
    </div>
  );
  const stage = typeof NowPlayingVisualizer === 'function'
    ? <NowPlayingVisualizer p={p} remote={remote} head={tabStrip} panel={panel}/>
    : (
      <div className="mp-stage-solid">
        <div className="viz-head">{tabStrip}</div>
        {panel}
      </div>
    );

  return (
    <div ref={sheetRef} className="mp-sheet" role="dialog" aria-modal="true" aria-label="now playing"
         onKeyDown={onKeyDown}>
      <div ref={innerRef} className="mp-sheet-inner">
        <div className="mp-sheet-head" onTouchStart={onTouchStart} onTouchMove={onTouchMove}
             onTouchEnd={onTouchEnd} onTouchCancel={onTouchEnd}>
          <button ref={closeRef} className="btn btn-ghost btn-icon" onClick={onClose}
                  title="close" aria-label="close player">
            <Icon name="chevron-down" size={18}/>
          </button>
          <span className="mp-sheet-title">now playing</span>
          <span className="mp-sheet-grip" aria-hidden="true"/>
        </div>
        <div className="mp-sheet-body">
          <div className="mp-sheet-grid">
            <div className="mp-sheet-now">
              <CoverTile item={it} size={200} radius="var(--r-md)"/>
              <div className="mp-sheet-meta">
                {remote && <Pill tone="live" live>casting to {p.target.roomId}</Pill>}
                <div className="mp-sheet-name">{it.title}</div>
                <div className="mp-sheet-by">{it.artist || (it.seekable === false ? 'live stream' : '—')}</div>
                {it.album && <div className="mp-sheet-album">{it.album}</div>}
              </div>
              <div className="mp-sheet-seek">
                <span className="mono">{fmtDur(p.positionSec)}</span>
                <div className="mp-sheet-track" onClick={seekAt} style={{ cursor: it.seekable ? 'pointer' : 'default' }}>
                  <div><span style={{ width: `${pct}%` }}/></div>
                </div>
                <span className="mono">{it.seekable ? fmtDur(dur) : 'live'}</span>
              </div>
              <div className="mp-sheet-transport">
                <button className="btn btn-ghost btn-icon" onClick={p.prev} title="previous" aria-label="previous">
                  <Icon name="skip-back" size={20}/>
                </button>
                <button className="btn btn-primary btn-icon mp-sheet-play" onClick={p.toggle}
                        title={playing ? 'pause' : 'play'} aria-label={playing ? 'pause' : 'play'}>
                  <Icon name={playing ? 'pause' : 'play'} size={20}/>
                </button>
                <button className="btn btn-ghost btn-icon" onClick={p.next} title="next" aria-label="next">
                  <Icon name="skip-forward" size={20}/>
                </button>
              </div>
              <button type="button" className="btn btn-ghost mp-sheet-where" onClick={toPlayOn}
                      aria-label={`playing on ${playsOn}, choose where it plays`}
                      title="choose where it plays">
                <Icon name="speaker" size={16}/>
                <span>playing on <b>{playsOn}</b></span>
              </button>
              {!remote && (
                <div className="mp-sheet-vol">
                  <button className="btn btn-ghost btn-icon" onClick={p.toggleMute}
                          title={p.muted ? 'unmute' : 'mute'} aria-label={p.muted ? 'unmute' : 'mute'}>
                    <Icon name={p.muted || p.volume === 0 ? 'volume-x' : 'volume-2'} size={16}/>
                  </button>
                  <input type="range" min={0} max={1} step={0.01} value={p.muted ? 0 : p.volume}
                         aria-label="volume" onChange={(e) => p.setVolume(Number(e.target.value))}/>
                  {/* Spoken audio has its own speeds in SpokenControls. */}
                  {!spoken && typeof p.setPlaybackRate === 'function' && (
                    <select className="mp-sheet-speed" value={p.playbackRate ?? 1} aria-label="speed"
                            title="speed" onChange={(e) => p.setPlaybackRate(Number(e.target.value))}>
                      {[0.75, 1, 1.25, 1.5, 2].map((r) => <option key={r} value={r}>{r}×</option>)}
                    </select>
                  )}
                </div>
              )}
            </div>
            <div className="mp-sheet-stage">{stage}</div>
            {(typeof SleepTimerControl === 'function' || typeof OfflineControl === 'function'
              || (!remote && spoken)) && (
              <section className="mp-sheet-sec mp-sheet-more" aria-label="more">
                {!remote && typeof SpokenControls === 'function' && <SpokenControls p={p} bare/>}
                {typeof SleepTimerControl === 'function' && <SleepTimerControl p={p}/>}
                {typeof OfflineControl === 'function' && <OfflineControl p={p}/>}
                {!remote && typeof ChapterList === 'function' && <ChapterList p={p} bare/>}
              </section>
            )}
            <section ref={onRef} tabIndex={-1} className="mp-sheet-sec mp-sheet-on" aria-label="play on">
              <div className="mp-sheet-sec-head">play on</div>
              <PlayerCastTargets p={p} big/>
            </section>
          </div>
        </div>
      </div>
    </div>
  );
};

/* Cover tile — the item's cover (a library track's comes from the file
 * itself, see CoverArt in components.jsx) over the player's own fallback:
 * the warm gradient for a track, a sunken tile with a radio glyph for a
 * live stream. A cover that 404s stays on the fallback, quietly. A library
 * cover asks for the thumbnail that fits the tile (coverUrlAtSize: the bar's
 * 44px gets s, the sheet's 200px gets l). */
const CoverTile = ({ item, size = 44, radius = 'var(--r-sm)' }) => {
  const live = !!item && item.seekable === false;
  const grad = 'linear-gradient(135deg, oklch(0.86 0.06 75), oklch(0.62 0.14 50))';
  return <CoverArt src={coverUrlAtSize((item && item.coverUrl) || null, size)} size={size} radius={radius}
                   icon={live ? 'radio' : 'music'} background={live ? 'var(--sunken)' : grad}
                   iconColor="inherit"/>;
};

/* The queue's rows, shared by the desktop's floating QueuePanel and the
 * phone sheet (styles.css sizes them: 48px rows with 44px buttons in the
 * sheet). The same parts as a room's queue (components.jsx QueueGrip,
 * QueueSectionHead; music.jsx QueueTab): "now playing" over the song
 * playing and "next" over what somebody asked for after it; the grip
 * drags, or moves a song one place with the arrow keys; tap a song to play
 * it now; "play next" moves it right after the song playing; x removes
 * it. Memoised on the queue and its actions, which are stable between
 * frames, so the position ticker re-rendering the player doesn't
 * re-render every row. */
const PlayerQueueRows = React.memo(function PlayerQueueRows({ queue, index, jumpTo, removeAt, moveItem, grip = true,
                                                             playingAt = index }) {
  const dragFrom = React.useRef(null);
  const playingRef = React.useRef(null);
  const playing = queue[playingAt];
  (typeof useQueueFollow === 'function' ? useQueueFollow : () => {})(
    playingRef, playing ? playing.uid : null, playingAt, dragFrom);
  // Up next's picks still to come have their own section (PlayerUpNext).
  const shown = queue.filter((it, i) => !_upNextWaiting(it, i, index));
  const firstNext = queue.findIndex((it, i) => i > index && index >= 0 && !_upNextWaiting(it, i, index));
  const count = queue.length;
  // Where "play next" puts a song: right after the one playing (the move
  // takes the place the song lands at once it has been taken out).
  const nextSlot = (i) => {
    if (index < 0 || i === index) return null;
    const to = i < index ? index : index + 1;
    return to === i ? null : to;
  };
  const play = (i) => jumpTo(i);
  return (
    <>
      {queue.map((it, i) => (_upNextWaiting(it, i, index) ? null : (
        <React.Fragment key={it.uid}>
          {i === playingAt && <QueueSectionHead>now playing</QueueSectionHead>}
          {i === firstNext && <QueueSectionHead>next</QueueSectionHead>}
          <div className={`mp-q-row${i === playingAt ? ' cur' : ''}`} ref={i === playingAt ? playingRef : null}
               draggable onDragStart={() => { dragFrom.current = i; }}
               onDragEnd={() => { dragFrom.current = null; }}
               onDragOver={(e) => e.preventDefault()}
               onDrop={() => { const f = dragFrom.current; dragFrom.current = null; if (f != null && f !== i) moveItem(f, i); }}>
            {grip && <QueueGrip index={i} count={count} onMove={moveItem} label={it.title || 'this song'}/>}
            <div className="mp-q-num mono">
              {i === playingAt ? <Icon name="volume-2" size={12}/> : i + 1}
            </div>
            <div className="mp-q-main" role="button" tabIndex={0}
                 title={i === playingAt ? undefined : 'play now'}
                 onClick={() => play(i)}
                 onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { if (e.preventDefault) e.preventDefault(); play(i); } }}>
              <div className="mp-q-title">{it.title}</div>
              <div className="mp-q-sub mono">{it.artist || '—'}</div>
            </div>
            <div className="mp-un-acts">
              {nextSlot(i) != null && (
                <IconButton name="list-start" onClick={() => moveItem(i, nextSlot(i))}
                            title="play next" aria-label={`play ${it.title || 'this song'} next`}/>
              )}
              <IconButton name="x" onClick={() => removeAt(i)} title="remove" aria-label={`remove ${it.title}`}/>
            </div>
          </div>
        </React.Fragment>
      )))}
      {shown.length === 0 && <div className="mp-q-empty">queue is empty</div>}
    </>
  );
});

/* An Up next pick still to come (after the song playing). */
const _upNextWaiting = (it, i, index) => !!(it && it.origin === 'auto' && i > index);
/* The queue's count: what plays and what somebody asked for, not the picks. */
const playerQueueCount = (queue, index) => (queue || []).filter((it, i) => !_upNextWaiting(it, i, index)).length;

/* ── The queue's "up next" section (both queue panels) ──────────────────
 * Below the songs somebody asked for: what Up next will play after them,
 * each with why it was picked, a "less like this" (that artist is out of
 * the mix for the rest of the session) and remove. Its head says what the
 * mix is built from ("based on <song>", "shuffled from <list>") and holds
 * the Autoplay switch; "for <name>" picks whose taste it follows when the
 * household has two people or more. Tap a row to play it now.
 *
 * No misleading controls: nothing at all when the queue has no library
 * song (streams, podcasts, books), for a browser that isn't paired (a
 * guest), or when the server refused this play's Up next. "up next needs
 * the home server" when it couldn't be reached, instead of picks that
 * won't come. */
const PlayerUpNext = ({ p }) => {
  // While casting, Up next is the room's: the picks its server adds as it
  // plays, read from the room's own queue (P4).
  if (p.target && p.target.kind === 'room' && p.target.roomId) return <RoomUpNext roomId={p.target.roomId}/>;
  return <PlayerUpNextHere p={p}/>;
};

const PlayerUpNextHere = ({ p }) => {
  const [note, setNote] = React.useState('');
  const [busy, setBusy] = React.useState(null);      // the row whose "less like this" is on its way
  const u = p.upNext || null;
  const paired = _upNextPaired();
  const library = (p.queue || []).some((it) => it && it.kind === 'library' && it.trackId != null);
  const show = !!(p.available && paired && library && !(u && u.refused));
  // The roster is a household read; quiet, so it never opens a prompt.
  const { items: people } = useApiList(show ? '/api/people' : null,
    { eventTypes: ['people.last_seen.changed'], quiet: true });
  if (!show) return null;
  const on = u ? !!u.autoplay : !!p.autoplay;
  const listMode = !!(u && u.mode === 'list');
  const listName = u && u.seed && u.seed.list ? u.seed.list.name : null;
  const rows = [];
  (p.queue || []).forEach((it, i) => { if (_upNextWaiting(it, i, p.index)) rows.push({ it, i }); });
  const basis = upNextBasis(u);
  const roster = (people || []).filter((x) => x && x.id != null);
  const showFor = roster.length >= 2 && !!(u && u.id);
  const forValue = u && u.person ? String(u.person.id) : '';
  const toggle = async (next) => {
    setNote('');
    try { await p.setAutoplay(next); }
    catch (e) { if (!isAuthFailure(e)) setNote(`Couldn't tell the home server: ${apiErrorText(e)}`); }
  };
  const lessLike = async (row) => {
    setNote(''); setBusy(row.it.uid);
    try {
      const gone = await p.lessLikeThis(row.i);
      if (gone == null) { setNote("Couldn't change the mix: that song isn't one of this mix's picks."); return; }
      const n = Math.max(0, gone.length - 1);
      setNote(`No more ${row.it.artist || 'of that'} in this mix${n ? ` (${n} more taken out)` : ''}.`);
    } catch (e) {
      if (!isAuthFailure(e)) setNote(`Couldn't change the mix: ${apiErrorText(e)}`);
    } finally { setBusy(null); }
  };
  const pickFor = async (v) => {
    setNote('');
    try { await p.setUpNextListener(v === '' ? null : Number(v)); }
    catch (e) { if (!isAuthFailure(e)) setNote(`Couldn't change whose mix this is: ${apiErrorText(e)}`); }
  };
  let line = null;
  if (u && u.offline) line = 'up next needs the home server';
  else if (!on) {
    // A list keeps the rest of itself: say where it stops.
    line = listMode && rows.length ? `autoplay is off — stops after the last song of ${listName || 'this list'}`
      : 'autoplay is off — the queue stops at the end';
  }
  else if (u && u.loading) line = 'finding songs like this one…';
  else if (!rows.length && on) line = 'similar songs join here when the queue is nearly over';
  return (
    <section className="mp-un" aria-label="up next">
      <div className="mp-un-head">
        <div className="mp-un-what">
          <span className="mp-un-name">up next</span>
          {basis && <span className="mp-un-basis">{basis}</span>}
        </div>
        <label className="mp-un-auto" title="keep playing similar songs when the queue ends">
          <input type="checkbox" role="switch" checked={on} aria-checked={on}
                 aria-label="autoplay: keep playing similar songs when the queue ends"
                 onChange={(e) => toggle(!!e.target.checked)}/>
          <span>autoplay</span>
        </label>
      </div>
      {showFor && (
        <label className="mp-un-for">
          <span>for</span>
          <select value={forValue} aria-label="whose taste this mix follows"
                  onChange={(e) => pickFor(e.target.value)}>
            <option value="">household</option>
            {roster.map((x) => <option key={x.id} value={String(x.id)}>{x.name}</option>)}
          </select>
        </label>
      )}
      {line && <div className="mp-un-line" role="status">{line}</div>}
      {rows.length > 0 && (
        <div className="mp-q-list mp-un-list">
          {rows.map((row) => (
            <div key={row.it.uid} className="mp-q-row mp-un-row">
              <div className="mp-q-num mono" aria-hidden="true"><Icon name="sparkles" size={12}/></div>
              <div className="mp-q-main" role="button" tabIndex={0} title="play now"
                   onClick={() => p.jumpTo(row.i)}
                   onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { if (e.preventDefault) e.preventDefault(); p.jumpTo(row.i); } }}>
                <div className="mp-q-title">{row.it.title}</div>
                <div className="mp-un-sub">
                  <span className="mp-q-sub mono">{row.it.artist || '—'}</span>
                  <UpNextWhy label={row.it.reasonLabel} why={row.it.why}/>
                </div>
              </div>
              <div className="mp-un-acts">
                <IconButton name="thumbs-down" onClick={() => lessLike(row)} disabled={busy === row.it.uid}
                            title={`less like this: no more ${row.it.artist || 'of this artist'} in this mix`}
                            aria-label={`less like this: ${row.it.artist || row.it.title}`}/>
                <IconButton name="x" onClick={() => p.removeAt(row.i)} title="remove"
                            aria-label={`remove ${row.it.title}`}/>
              </div>
            </div>
          ))}
        </div>
      )}
      <div className="mp-q-note" role="status" aria-live="polite">{note}</div>
    </section>
  );
};

/* ── A room's "up next" section (P4) ────────────────────────────────────
 * What the room's own Up next will play after what somebody asked for,
 * read from the room's queue: each pick with why it was picked; tap one to
 * play it now (a real jump); "less like this" (that artist is out of the
 * mix) and remove. The head says what the mix is built from and holds the
 * Autoplay switch. The player's queue while casting and a room's drawer
 * (`limit`: its first few, with "open queue") show it; the Music page's
 * Room queue tab draws the same rows inside its own list.
 *
 * No misleading controls: nothing at all when the room has no Up next;
 * no switch and no "less like this" for a guest (a guest may remove, and
 * jump, on a playing room). The queue is re-read when the room's song
 * changes, every 10 s while shown (the server adds picks as it plays), and
 * after every press. */
const ROOM_UP_NEXT_POLL_MS = 10000;
const RoomUpNext = ({ roomId, limit = null, onOpenQueue = null, send = null, className = '' }) => {
  const [note, setNote] = React.useState('');
  const [busy, setBusy] = React.useState(null);
  const [gone, setGone] = React.useState(() => new Set());
  // The artists (upNextOutKey) "less like this" took out of this session:
  // their picks stay off the list for the rest of it, even one the room's
  // queue still holds for a few seconds or that a refill already on its
  // way put there (MUS-25). A new session starts with none.
  const [outKeys, setOutKeys] = React.useState(() => ({ sid: null, keys: new Set() }));
  const deviceId = DeviceIdentity.id();
  const { data: q, refresh } = useApiObject(
    roomId ? `${roomQueuePath(roomId)}?device_id=${encodeURIComponent(deviceId)}` : null,
    { eventTypes: ['music.now_playing.changed'], quiet: true });
  React.useEffect(() => {
    if (!roomId) return undefined;
    const t = setInterval(() => {
      try { if (typeof document !== 'undefined' && document.hidden) return; } catch {}
      refresh();
    }, ROOM_UP_NEXT_POLL_MS);
    return () => clearInterval(t);
  }, [roomId]); // eslint-disable-line
  // Songs taken out here leave the list at once; a fresh read of the queue
  // (its entries changed) is the truth again.
  const qKey = ((q && q.items) || []).map((x) => x && x.song_id).join(',');
  React.useEffect(() => { setGone(new Set()); }, [qKey]);
  if (!q || !q.session_id) return null;
  const guest = !!q.guest;
  const editable = q.editable !== false;
  const post = send || apiPost;
  const out = outKeys.sid === q.session_id ? outKeys.keys : null;
  const all = roomUpNextRows(q.items).filter(({ it }) => !gone.has(it.song_id)
    && !(out && out.has(upNextOutKey(it))));
  const rows = limit ? all.slice(0, limit) : all;
  const basis = roomUpNextBasis(q);
  const line = roomUpNextLine(q, all);
  const act = async (key, verb, fn) => {
    setNote(''); setBusy(key);
    try { await fn(); refresh(); }
    catch (e) { if (!isAuthFailure(e)) setNote(`Couldn't ${verb}: ${apiErrorText(e)}`); }
    finally { setBusy(null); }
  };
  const toggle = (on) => act('autoplay', 'change autoplay', () =>
    apiPatch(`/api/music/up-next/sessions/${q.session_id}`, { autoplay: !!on }));
  const playNow = (it) => act(it.song_id, 'play that', () => roomPlayEntry(roomId, it.song_id, post));
  const remove = (it) => act(it.song_id, 'remove that', async () => {
    await post(roomQueuePath(roomId, '/remove'), { song_ids: [it.song_id], device_id: deviceId });
    setGone((g) => new Set([...g, it.song_id]));
  });
  const lessLike = (it) => act(it.song_id, 'change the mix', async () => {
    const r = await apiPost(`/api/music/up-next/sessions/${q.session_id}/feedback`,
      { seq: it.up_next_seq, kind: 'less_like_this' });
    // The server takes that artist's picks out of the room's queue on its
    // next look; they leave this list now.
    const seqs = new Set((r && r.removed) || []);
    const key = upNextOutKey(it);
    if (key) {
      setOutKeys((o) => ({ sid: q.session_id,
        keys: new Set([...(o.sid === q.session_id ? o.keys : []), key]) }));
    }
    const ahead = roomUpNextRows(q.items).map(({ it: x }) => x);
    const taken = ahead.filter((x) => seqs.has(x.up_next_seq) || (key != null && upNextOutKey(x) === key))
      .map((x) => x.song_id);
    setGone((g) => new Set([...g, ...taken, it.song_id]));
    const n = Math.max(0, new Set([...taken, it.song_id]).size - 1);
    setNote(`No more ${it.artist || 'of that'} in this mix${n ? ` (${n} more taken out)` : ''}.`);
  });
  return (
    <section className={`mp-un${className ? ` ${className}` : ''}`} aria-label={`up next in ${roomId}`}>
      <div className="mp-un-head">
        <div className="mp-un-what">
          <span className="mp-un-name">up next</span>
          {basis && <span className="mp-un-basis">{basis}</span>}
        </div>
        {!guest && editable && (
          <label className="mp-un-auto" title="keep playing similar songs when the queue ends">
            <input type="checkbox" role="switch" checked={!!q.autoplay} aria-checked={!!q.autoplay}
                   disabled={busy === 'autoplay'}
                   aria-label={`autoplay in ${roomId}: keep playing similar songs when the queue ends`}
                   onChange={(e) => toggle(!!e.target.checked)}/>
            <span>autoplay</span>
          </label>
        )}
      </div>
      {line && <div className="mp-un-line" role="status">{line}</div>}
      {rows.length > 0 && (
        <div className="mp-q-list mp-un-list">
          {rows.map(({ it }) => (
            <div key={it.song_id} className="mp-q-row mp-un-row">
              <div className="mp-q-num mono" aria-hidden="true"><Icon name="sparkles" size={12}/></div>
              <div className="mp-q-main" role="button" tabIndex={0} title={`play now in ${roomId}`}
                   onClick={() => editable && playNow(it)}
                   onKeyDown={(e) => { if (editable && (e.key === 'Enter' || e.key === ' ')) { if (e.preventDefault) e.preventDefault(); playNow(it); } }}>
                <div className="mp-q-title">{it.title || 'unknown'}</div>
                <div className="mp-un-sub">
                  <span className="mp-q-sub mono">{it.artist || '—'}</span>
                  <UpNextWhy label={it.reason_label} why={it.why}/>
                </div>
              </div>
              {editable && (
                <div className="mp-un-acts">
                  {!guest && (
                    <IconButton name="thumbs-down" onClick={() => lessLike(it)} disabled={busy === it.song_id}
                                title={`less like this: no more ${it.artist || 'of this artist'} in this mix`}
                                aria-label={`less like this: ${it.artist || it.title}`}/>
                  )}
                  <IconButton name="x" onClick={() => remove(it)} disabled={busy === it.song_id}
                              title="remove" aria-label={`remove ${it.title || 'this song'}`}/>
                </div>
              )}
            </div>
          ))}
        </div>
      )}
      {onOpenQueue && (
        <div className="mp-un-line">
          <a href="#music/queue" onClick={(e) => { if (e.preventDefault) e.preventDefault(); onOpenQueue(); }}>
            open {roomId}'s queue{all.length > rows.length ? ` · ${all.length - rows.length} more` : ''}
          </a>
        </div>
      )}
      <div className="mp-q-note" role="status" aria-live="polite">{note}</div>
    </section>
  );
};

/* "Save queue as playlist" — the library tracks in the queue, in order.
 * A secondary control under the queue's search: a button that opens a small
 * name prompt (2026-11-12; it used to take the place of the search box). */
const PlayerQueueSave = ({ queue, roomId = null }) => {
  const [open, setOpen] = React.useState(false);
  const [saving, setSaving] = React.useState(false);
  const [name, setName] = React.useState('');
  const [note, setNote] = React.useState('');
  const trackIds = queue.filter((it) => it.kind === 'library' && it.trackId != null).map((it) => it.trackId);
  const saveAsPlaylist = async () => {
    if ((!roomId && !trackIds.length) || !name.trim() || saving) return;
    setSaving(true); setNote('');
    try {
      if (roomId) {
        // While casting: the room's own queue, as the room holds it (P4).
        const r = await apiPost(roomQueuePath(roomId, '/save-playlist'),
          { name: name.trim(), device_id: DeviceIdentity.id() });
        setNote(roomSaveNote(r, name.trim()));
        setName(''); setSaving(false); setOpen(false);
        return;
      }
      // One request for the whole list (track_ids[], P5): a song in it
      // twice is saved once, and the answer says how many were saved.
      const pl = await apiPost('/api/playlists', { name: name.trim() });
      const r = await apiPost(`/api/playlists/${pl.id}/tracks`, { track_ids: trackIds });
      const n = r && typeof r.added === 'number' ? r.added : trackIds.length;
      setNote(`Saved as "${name.trim()}" (${n} song${n === 1 ? '' : 's'}).`);
      setName(''); setSaving(false); setOpen(false);
    } catch (e) {
      setSaving(false);
      console.warn('save queue failed', e);
      // A refused sign-in already has its own prompt on screen.
      if (!isAuthFailure(e)) setNote(`Couldn't save the playlist: ${apiErrorText(e)}`);
    }
  };
  if (!open) {
    return (
      <div className="mp-q-saverow">
        <Button icon="save" onClick={() => { setOpen(true); setNote(''); }}
                disabled={!roomId && !trackIds.length}
                title={roomId ? `save ${roomId}'s queue as a playlist`
                  : trackIds.length ? 'save this queue as a playlist' : 'no library songs in the queue to save'}>
          save as playlist
        </Button>
        {note && <span className="mp-q-note" role="status">{note}</span>}
      </div>
    );
  }
  return (
    <div className="mp-q-saverow" role="group" aria-label="save queue as playlist">
      <input value={name} onChange={(e) => setName(e.target.value)} placeholder="name your playlist…"
             aria-label="playlist name" autoFocus
             onKeyDown={(e) => {
               if (e.key === 'Enter') saveAsPlaylist();
               if (e.key === 'Escape') { if (e.stopPropagation) e.stopPropagation(); e.preventDefault(); setOpen(false); }
             }}/>
      <Button variant="primary" icon="save" onClick={saveAsPlaylist} disabled={saving || !name.trim()}>save</Button>
      <Button onClick={() => setOpen(false)}>cancel</Button>
      {note && <span className="mp-q-note" role="status">{note}</span>}
    </div>
  );
};

/* What the queue's search box asks, one picked at random each time the panel
 * opens (and kept while typing). Warm and light; no brands. */
const _QUEUE_ASK_PROMPTS = [
  "What's next? Name a song, artist or vibe…",
  'Feed me a song…',
  'Who should we hear from next?',
  'Something for the mood…',
  'Got a song stuck in your head?',
  'What are we in the mood for?',
  'Add a little something…',
  'Name a tune, an album, a feeling…',
  "Who's up next on the stage?",
  'Whisper a song title…',
  'Hungry for a genre? Say which…',
  'Keep it going: what else?',
  'An old favorite, or something new?',
  'Tell the house what to play next…',
  'Dig up a song, any song…',
];
const _queueAskPrompt = () => _QUEUE_ASK_PROMPTS[Math.floor(Math.random() * _QUEUE_ASK_PROMPTS.length)];
const _QUEUE_SEARCH_MIN = 2;
const _QUEUE_GENRE_TAKE = 25;   // songs a genre row adds, shuffled

/* Search the library and add what is found, to a queue: by title, artist
 * or album (GET /api/music/library?q=, the library search) and by genre
 * (GET /api/music/genres?q=; a genre row adds up to 25 of its songs,
 * shuffled). Only library songs. Combobox + listbox; Enter adds the
 * highlighted row, Shift+Enter plays it next, Up/Down move, Esc clears.
 *
 * Shared by the player's queue (PlayerQueueAdd, below) and the Music
 * page's Room queue tab (music.jsx QueueTab): each says where an add goes
 * through `onAdd(tracks, next, label)`, which resolves to the line to show
 * (or throws: said through components.jsx queueAddErrorText, the house's
 * sentence alone, unless a sign-in prompt has it).
 * `unavailable`: a sentence said instead of adding, when nothing can take
 * the songs. `idBase` keeps the listbox's ids apart when both are on
 * screen. `where` names the room in the buttons' titles. */
const QueueSearchAdd = ({ onAdd, unavailable = null, idBase = 'mp-q', where = null,
                          ariaLabel = 'search the library to add to the queue' }) => {
  const [prompt] = React.useState(_queueAskPrompt);
  const [q, setQ] = React.useState('');
  const dq = useDebouncedValue(q.trim(), 250);
  const [rows, setRows] = React.useState(null);        // null = nothing asked yet
  const [busy, setBusy] = React.useState(false);
  const [active, setActive] = React.useState(0);
  const [status, setStatus] = React.useState('');
  const asking = dq.length >= _QUEUE_SEARCH_MIN && dq === q.trim();
  React.useEffect(() => {
    if (dq.length < _QUEUE_SEARCH_MIN) { setRows(null); setBusy(false); return undefined; }
    let live = true;
    setBusy(true);
    const enc = encodeURIComponent(dq);
    (async () => {
      try {
        const [songs, genres] = await Promise.all([
          apiGet(`/api/music/library?q=${enc}&limit=8`, { quiet: true }),
          apiGet(`/api/music/genres?q=${enc}&limit=2`, { quiet: true }).catch(() => null),
        ]);
        if (!live) return;
        const out = [];
        for (const t of ((songs && songs.items) || [])) out.push({ kind: 'song', key: `s${t.id}`, track: t });
        for (const g of ((genres && genres.items) || [])) {
          if (g && g.key) out.push({ kind: 'genre', key: `g${g.key}`, genre: g });
        }
        setRows(out); setActive(0); setStatus('');
      } catch (e) {
        if (!live) return;
        setRows([]);
        if (!isAuthFailure(e)) setStatus(`Couldn't search the library: ${apiErrorText(e)}`);
      } finally { if (live) setBusy(false); }
    })();
    return () => { live = false; };
  }, [dq]);

  const tracksOf = async (row) => {
    if (row.kind === 'song') return [row.track];
    const r = await apiGet(`/api/music/library?genre=${encodeURIComponent(row.genre.key)}&limit=200`);
    const all = ((r && r.items) || []).slice();
    for (let i = all.length - 1; i > 0; i--) {      // shuffled: a genre is a mood, not an order
      const j = Math.floor(Math.random() * (i + 1));
      [all[i], all[j]] = [all[j], all[i]];
    }
    return all.slice(0, _QUEUE_GENRE_TAKE);
  };
  const label = (row) => (row.kind === 'song' ? (row.track.title || 'that song') : `${row.genre.name} songs`);
  const add = async (row, next) => {
    if (unavailable) { setStatus(unavailable); return; }
    try {
      const tracks = await tracksOf(row);
      if (!tracks.length) { setStatus(`Nothing to add from ${label(row)}.`); return; }
      const said = await onAdd(tracks, next, label(row));
      setStatus(said || '');
    } catch (e) {
      if (!isAuthFailure(e)) setStatus(queueAddErrorText(e, label(row)));
    }
  };
  const list = rows || [];
  const onKey = (e) => {
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      if (!list.length) return;
      e.preventDefault();
      setActive((a) => (e.key === 'ArrowDown' ? (a + 1) % list.length : (a - 1 + list.length) % list.length));
    } else if (e.key === 'Enter') {
      const row = list[active];
      if (row) { e.preventDefault(); add(row, !!e.shiftKey); }
    } else if (e.key === 'Escape' && q) {
      if (e.stopPropagation) e.stopPropagation();
      e.preventDefault();
      setQ(''); setStatus('');
    }
  };
  const showList = rows !== null && asking;
  const listId = `${idBase}-results`;
  return (
    <>
      <input type="search" className="mp-q-search" value={q} placeholder={prompt}
             onChange={(e) => { setQ(e.target.value); setStatus(''); }} onKeyDown={onKey}
             role="combobox" aria-label={ariaLabel}
             aria-autocomplete="list" aria-expanded={showList && list.length > 0}
             aria-controls={listId}
             aria-activedescendant={showList && list[active] ? `${idBase}-opt-${active}` : undefined}
             autoComplete="off"/>
      {showList && (
        <div className="mp-q-results" id={listId} role="listbox" aria-label="songs to add">
          {list.map((row, i) => (
            <div key={row.key} id={`${idBase}-opt-${i}`} role="option" aria-selected={i === active}
                 className={`mp-q-res${i === active ? ' on' : ''}`}
                 onMouseEnter={() => setActive(i)}>
              <div className="mp-q-res-main" onClick={() => add(row, false)}>
                {row.kind === 'song' ? (
                  <>
                    <div className="mp-q-title">{row.track.title || 'unknown'}{row.track.artist ? ` · ${row.track.artist}` : ''}</div>
                    <div className="mp-q-sub mono">{row.track.album || '—'}</div>
                  </>
                ) : (
                  <>
                    <div className="mp-q-title">{row.genre.name}</div>
                    <div className="mp-q-sub mono">genre · {row.genre.track_count} song{row.genre.track_count === 1 ? '' : 's'}, shuffled</div>
                  </>
                )}
              </div>
              <IconButton name="corner-down-right" tabIndex={-1} onClick={() => add(row, true)}
                          title={where ? `play next in ${where}` : 'play next'}
                          aria-label={`play ${label(row)} next`}/>
              <IconButton name="list-plus" tabIndex={-1} onClick={() => add(row, false)}
                          title={where ? `add to ${where}'s queue` : 'add to queue'}
                          aria-label={`add ${label(row)} to the queue`}/>
            </div>
          ))}
          {list.length === 0 && !busy && (
            <div className="mp-q-empty" role="status">Nothing matches "{dq}". Try an artist, an album or a genre.</div>
          )}
        </div>
      )}
      <div className="mp-q-note" role="status" aria-live="polite">
        {status || (busy && asking ? 'searching…' : '')}
      </div>
    </>
  );
};

/* The player's queue search (QueueSearchAdd). While casting, the panel
 * still shows the queue this browser keeps for the room, and an add goes
 * to both it and the room's own queue (POST /api/music/queue/{room}/add):
 * "add to queue" lands after what was asked for and before the room's
 * Up next picks, "play next" right after the song playing there
 * (`where`, P4). */
/* Add library songs to where the player plays: "play next" (right after
 * the song playing) or "add to queue" (after what was asked for, before
 * Up next's picks). While casting, to both the queue this browser keeps
 * and the room's own queue (`where`, P4). Resolves to the line to show;
 * the queue's search and every song row's menu (components.jsx
 * SongRowMenu) use it. */
const playerAddTracks = async (p, tracks, next, label) => {
  const casting = !!(p.target && p.target.kind === 'room');
  const items = tracks.map(itemFromTrack);
  if (next) {
    for (let i = items.length - 1; i >= 0; i--) p.playNext(items[i]);
  } else {
    p.enqueue(items);
  }
  if (casting) {
    try {
      await apiPost(roomQueuePath(p.target.roomId, '/add'),
        { track_ids: tracks.map((t) => t.id), device_id: DeviceIdentity.id(), where: next ? 'next' : 'end' });
    } catch (e) {
      if (isAuthFailure(e)) return '';
      // The house's sentence, through the same rule as a failed add
      // (components.jsx plainHouseDetail); none: no status or body either.
      const said = houseSentence(e);
      const why = said ? `: ${plainHouseDetail(said)}` : '. Try again.';
      return `Added "${label}" here, but ${p.target.roomId} didn't take it${why}`;
    }
  }
  const n = items.length;
  const where = casting ? ` in ${p.target.roomId}` : '';
  return `${next ? 'Playing next' : 'Added'}${where}: ${label}${n > 1 ? ` (${n} songs)` : ''}`;
};

const PlayerQueueAdd = ({ p }) => {
  const casting = !!(p.target && p.target.kind === 'room');
  const onAdd = (tracks, next, label) => playerAddTracks(p, tracks, next, label);
  return (
    <div className="mp-q-save">
      <QueueSearchAdd onAdd={onAdd} where={casting ? p.target.roomId : null}
                      unavailable={p.available ? null : "The browser player isn't available here."}/>
      <PlayerQueueSave queue={p.queue} roomId={casting ? p.target.roomId : null}/>
    </div>
  );
};

/* ── Which queue the panel shows (P5) ───────────────────────────────────
 * The queue panel (the bar's floating one and the expanded player's Queue
 * tab) shows this browser's queue, or a room's real queue: a picker in its
 * head lists "this browser" and the rooms. A room is the Music page's Room
 * queue view (music.jsx QueueTab, `embedded`), with everything it does:
 * the real jump, move, remove, play next, the room's Up next and its
 * Autoplay switch, add from the library, save as playlist, clear; a guest
 * gets what a guest may do there. While casting, "this browser" is still
 * the copy this browser sent (owner, 2026-11-12: no single shared queue);
 * the room's own queue is one pick away.
 *
 * `view` is 'browser' or a room id, kept by MiniPlayer so Home's and a
 * room drawer's "queue" links (openQueueFor) can aim it at a room. No
 * picker when there are no rooms, or the Music page's view isn't loaded. */
const PlayerQueueView = ({ p, view = 'browser', onView, fire = null, sheet = false, onClose = null }) => {
  const { items: nowPlaying, error: npError, loading: npLoading } = useApiList('/api/music/now-playing',
    { eventTypes: ['music.now_playing.changed'], quiet: true });
  const np = nowPlaying || [];
  const rooms = np.map((x) => x.room_id);
  const roomView = typeof QueueTab === 'function';
  const room = roomView && view && view !== 'browser' && (rooms.includes(view) || npLoading) ? view : null;
  const say = typeof fire === 'function' ? fire : () => {};
  const casting = p.target && p.target.kind === 'room' ? p.target.roomId : null;
  const picker = roomView && rooms.length > 0 ? (
    <select className="q-target" value={room || 'browser'} aria-label="which queue to show"
            onChange={(e) => onView && onView(e.target.value)}>
      <option value="browser">{casting ? `this browser (sent to ${casting})` : 'this browser'}</option>
      {rooms.map((r) => <option key={r} value={r}>{r}</option>)}
    </select>
  ) : null;
  const head = (
    <div className={sheet ? 'mp-sheet-sec-head q-head' : 'q-panel-head q-head'}>
      <span className="q-head-what">
        {picker || <span>queue · {playerQueueCount(p.queue, p.index)}</span>}
        {picker && !room && <span className="q-head-count">· {playerQueueCount(p.queue, p.index)}</span>}
      </span>
      <span className="q-head-acts">
        {!room && <IconButton name="trash-2" onClick={p.clearQueue} title="clear queue" aria-label="clear queue"/>}
        {onClose && <IconButton name="x" onClick={onClose} title="close" aria-label="close the queue"/>}
      </span>
    </div>
  );
  if (room) {
    return (
      <>
        {head}
        <div className="q-room-view">
          <QueueTab embedded rooms={rooms} nowPlaying={np} npError={npError} npLoading={!!npLoading}
                    fire={say} room={room} onRoom={onView}/>
        </div>
      </>
    );
  }
  return (
    <>
      {head}
      <div className={sheet ? 'mp-q-list' : 'mp-q-list q-panel-body'}>
        <PlayerQueueRows queue={p.queue} index={p.index} playingAt={p.playingIndex ?? p.index} grip={!sheet}
                         jumpTo={p.jumpTo} removeAt={p.removeAt} moveItem={p.moveItem}/>
        {!sheet && <PlayerUpNext p={p}/>}
      </div>
      {sheet && <PlayerUpNext p={p}/>}
      <PlayerQueueAdd p={p}/>
    </>
  );
};

/* Queue panel — the desktop bar's queue, floating above it. */
const QueuePanel = ({ p, onClose, view = 'browser', onView = null, fire = null }) => (
  <>
    <div onClick={onClose} style={{ position: 'fixed', inset: 0, zIndex: 46 }}/>
    <div className="q-panel"
         style={{ position: 'fixed', right: 14, bottom: 'calc(var(--dock-bottom, 0px) + 76px)', width: 380, maxHeight: '60vh', zIndex: 47,
                  background: 'var(--card)', border: '1px solid var(--border)', borderRadius: 'var(--r-md)',
                  boxShadow: 'var(--shadow-md)', display: 'flex', flexDirection: 'column' }}>
      <PlayerQueueView p={p} view={view} onView={onView} fire={fire} onClose={onClose}/>
    </div>
  </>
);

/* Open the queue panel aimed at a room (Home's room cards, a room's
 * drawer): the bar's floating queue on a desktop, the expanded player's
 * Queue tab on a phone. With nothing in this browser's player there is no
 * bar to open it from, so the Music page's Room queue (the same view, full
 * page) opens instead. */
const _mpQueueHub = { openers: new Set() };
const openQueueFor = (room) => {
  let opened = false;
  _mpQueueHub.openers.forEach((fn) => { if (fn(room)) opened = true; });
  if (!opened && typeof openRoomQueue === 'function') openRoomQueue(room);
  return opened;
};

/* A cast a room didn't take, in words for the person. The core names the
 * part that failed (`failed` in the error body, 2026-10-01): the room's
 * music player, which runs on the domovoi server, or — no satellite has
 * ever connected — the satellite. Every failure used to read "its speaker
 * isn't reachable (is the office satellite online?)", also when office's
 * satellite was connected and the server's music player had frozen (ft).
 * The app says the same (CastPlanner.failureNote). A refusal
 * (`castRefused`) already says why, as itself. */
const _castFailureNote = (e, roomId) => {
  if (e && e.castRefused) return String(e.message || e);
  const status = (e && e.status) || 0;
  const body = e && e.detail && typeof e.detail === 'object' ? e.detail : null;
  const part = body ? body.failed : null;
  const head = `Couldn't cast to ${roomId}`;
  if (part === 'music_player') {
    return `${head} — its music player on the domovoi server isn't answering. ` +
      'Try again in a minute; if it keeps failing, restart the domovoi.';
  }
  if (part === 'satellite') {
    return `${head} — no room has connected to the domovoi yet, so there is no speaker to play on.`;
  }
  if (e && e.deviceTokenRequired) return `${head} — this browser needs pairing with the domovoi again.`;
  if (status === 404) return `${head} — none of these songs are in the library now (try a library rescan).`;
  if (status >= 500) return `${head} — the domovoi couldn't start it (it said ${status}).`;
  if (status) return `${head} (the domovoi said ${status}).`;
  return `${head} — the domovoi can't be reached (offline?).`;
};

/* Where the player plays — this browser, or a room. The desktop bar's
 * CastMenu floats it above the bar; the phone sheet lists it inline with
 * 48px rows (`big`). `onPicked` runs after a switch succeeds. */
const PlayerCastTargets = ({ p, onPicked, big = false }) => {
  const { items: nowPlaying, loading } = useApiList('/api/music/now-playing', { eventTypes: ['music.now_playing.changed'] });
  const rooms = (nowPlaying || []).map((np) => np.room_id);
  const [busy, setBusy] = React.useState(null);   // roomId currently being cast to
  const [err, setErr] = React.useState(null);
  const pick = async (t) => {
    setErr(null);
    setBusy(t.kind === 'room' ? t.roomId : 'browser');
    try {
      const r = await p.castTo(t);
      // The room this left would not pause: it may still be playing, so say
      // so (and stay open) instead of closing as if all went well.
      if (r && r.left && !r.leftPaused) {
        setErr(`Couldn't pause ${r.left} — it may still be playing.`);
        return;
      }
      // A "play here" beat this pick. The room took the queue before it did
      // and wouldn't pause again: it may be playing.
      if (r && r.kind === 'superseded' && r.sent && !r.undone) {
        setErr(`Played here instead, but ${r.roomId} couldn't be paused — it may be playing.`);
        return;
      }
      if (onPicked) onPicked();
    }
    catch (e) {
      // Surface the failure instead of swallowing it — a silent catch made
      // the button look dead. In words (_castFailureNote), never the
      // server's reply.
      console.warn('cast failed', e);
      const msg = String((e && e.message) || e);
      setErr(t.kind === 'room' ? _castFailureNote(e, t.roomId)
        : `Couldn't switch playback here: ${msg.slice(0, 80)}`);
    } finally {
      setBusy(null);
    }
  };
  const remote = p.target.kind === 'room';
  // Rooms this browser can hear while they play on (the list above moves
  // this browser's own queue; picking "This browser" brings no room here).
  const hear = (nowPlaying || []).filter((np) => p.canListenTo && p.canListenTo(np));
  return (
    <>
      <button onClick={() => pick({ kind: 'browser' })}
              style={_castRow(!remote, big)}>
        <Icon name="monitor" size={15}/> This browser {!remote && <Icon name="check" size={14}/>}
      </button>
      {rooms.map((r) => (
        <button key={r} onClick={() => pick({ kind: 'room', roomId: r })} disabled={busy != null}
                style={_castRow(remote && p.target.roomId === r, big)}>
          <Icon name={busy === r ? 'loader' : 'speaker'} size={15}/> {r}
          {busy === r && <span style={{ fontSize: 11, color: 'var(--fg-muted)' }}>casting…</span>}
          {remote && p.target.roomId === r && <Icon name="check" size={14}/>}
        </button>
      ))}
      {/* The rooms read takes a moment (it asks every room's MPD), and
          the phone sheet mounts this list afresh on every open: until
          it answers, say so rather than "no rooms online". */}
      {rooms.length === 0 && (
        <div style={{ padding: 12, fontSize: 11, color: 'var(--fg-muted)' }}>
          {loading ? 'looking for rooms…' : 'no rooms online — set up a room'}
        </div>
      )}
      {hear.length > 0 && (
        <div style={{ padding: '8px 14px 4px', fontSize: 11, color: 'var(--fg-muted)' }}>
          hear a room here too (it keeps playing)
        </div>
      )}
      {hear.map((np) => (
        <button key={`hear-${np.room_id}`} disabled={busy != null} style={_castRow(false, big)}
                onClick={() => { p.listenTo(np.room_id, np.room_id); if (onPicked) onPicked(); }}>
          <Icon name="headphones" size={15}/> Listen along with {np.room_id}
        </button>
      ))}
      {err && <div style={{ padding: '10px 14px', fontSize: 11, color: 'var(--err-ink)', borderTop: '1px solid var(--border-soft)' }}>{err}</div>}
    </>
  );
};

/* Cast menu — the desktop bar's playback target, floating above it. */
const CastMenu = ({ p, onClose }) => (
  <>
    <div onClick={onClose} style={{ position: 'fixed', inset: 0, zIndex: 46 }}/>
    <div style={{ position: 'fixed', right: 14, bottom: 'calc(var(--dock-bottom, 0px) + 76px)', width: 260, zIndex: 47,
                  background: 'var(--card)', border: '1px solid var(--border)', borderRadius: 'var(--r-md)',
                  boxShadow: 'var(--shadow-md)', overflow: 'hidden' }}>
      <div style={{ padding: '10px 14px', borderBottom: '1px solid var(--border)', fontSize: 13, fontWeight: 600 }}>play on</div>
      <PlayerCastTargets p={p} onPicked={onClose}/>
    </div>
  </>
);
const _castRow = (active, big = false) => ({
  font: 'inherit', width: '100%', display: 'flex', alignItems: 'center', gap: 10,
  padding: big ? '0 14px' : '10px 14px', minHeight: big ? 48 : undefined,
  border: 'none', borderBottom: '1px solid var(--border-soft)',
  background: active ? 'var(--brand-soft)' : 'var(--card)', color: 'var(--fg)',
  cursor: 'pointer', textAlign: 'left', fontSize: 13,
});

/* expose to other Babel scripts */
Object.assign(window, {
  PlaybackProvider, MiniPlayer, PlaybackContext, usePlayback, openPlayerSheet, playerSheetTab,
  itemFromTrack, itemFromSource, itemFromEpisode, itemFromBook, itemsFromBook,
  resolveSourceStreamUrl,
  playerUrls, OfflineCache, SpokenAudio,
  CoverTile, EQ_BANDS, EQ_LABELS, EQ_MIN_DB, EQ_MAX_DB,
  ListenLog, PlayerUpNext, playerQueueCount,
  // The queue panel's parts (P5): components.jsx SongRowMenu, home.jsx, satellites.jsx.
  playerAddTracks, openQueueFor, PlayerQueueView,
  // A room's queue and its Up next (P4): music.jsx, satellites.jsx.
  RoomUpNext, PlayerQueueSave, upNextListenerFields,
  // Listen along: home.jsx's and music.jsx's room cards.
  ListenAlongButton,
});
