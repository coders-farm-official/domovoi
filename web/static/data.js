/* Tiny data layer — API fetch helpers + a single shared WebSocket
 * subscription to /ws/state, exposed as React hooks that page
 * components consume. Loaded via Babel-in-browser like the rest of
 * the bundle (so it can use JSX / hooks freely).
 *
 * Design constraints:
 *   * One WebSocket per page-load, multiplexed across hooks. The
 *     server already supports per-channel filtering; we subscribe
 *     to every channel we know about and let each hook filter what
 *     it cares about.
 *   * Hooks are fire-and-forget — `useApiList('/api/music/library')`
 *     returns `{ items, loading, error, refresh }`, and the page
 *     just renders against `items`.
 *   * Server pushes don't require a refetch. The poll loop on the
 *     backend already publishes the new state in the event payload
 *     (`data` field). Hooks merge those pushes in place.
 *   * Errors degrade silently in the UI — the page renders empty
 *     states / dashes rather than red banners. Console gets the
 *     details for debugging.
 */

// What this browser keeps per house is named for the house that answers
// (House, auth.js); without auth.js (a test harness) the bare name.
const _houseKey = (name) => (typeof House !== 'undefined' ? House.key(name) : name);
const _houseHeld = () => typeof House !== 'undefined' && House.hold();
const _houseNeeds = (writes) => typeof House !== 'undefined' && House.needs(writes);
const _houseUnsure = () => typeof House !== 'undefined' && !House.safe();
// Before a send that builds its own request (an XHR upload, a raw fetch).
const houseReady = async (writes) => {
  if (_houseNeeds(writes) && !(await House.check(writes))) {
    // Fails like an unreachable server; `held` says nothing was sent.
    const err = new TypeError('Failed to fetch');
    err.held = true;
    throw err;
  }
};
const _houseStale = () => { if (typeof House !== 'undefined') House.markStale(); };

// ─── Server selection ───────────────────────────────────────────────
// Multi-domovoi homes: the dashboard can point at a different
// backend than the one that served it. '' = same-origin (default).
// Selection + the saved server list persist in localStorage; switching
// reloads the page so every hook and the WebSocket re-init cleanly.
//
// A server is only ever SELECTED once the user has trusted it (FE-2):
// the switcher shows the discovered address and asks first, because
// selecting a server means running its plugin JS in this origin and
// sending it the admin password at login. Same-origin — the box that
// served the page — is trusted by construction; every other address
// sits in the trusted list only after that confirmation.

const SERVER_KEY = 'domovoi-server';
const SERVERS_KEY = 'domovoi-servers'; // [{url, name}]
const TRUSTED_KEY = 'domovoi-trusted-servers'; // [url, ...]

const API_BASE = (() => {
  try { return localStorage.getItem(SERVER_KEY) || ''; } catch { return ''; }
})();
const WS_PATH = '/ws/state';
// Must match web/backend/main.py WS_DEVICE_TOKEN_SUBPROTOCOL[_B64].
//
// The household token rides the handshake base64url-encoded. RFC 6455
// requires every Sec-WebSocket-Protocol element to be an RFC 9110 token —
// no space, none of " ( ) , / : ; < = > ? @ [ \ ] { } — and `new
// WebSocket(...)` THROWS on anything else before a byte leaves the tab.
// base64url's alphabet is a legal token for any value, which is what lets
// the household token itself be any printable ASCII.
const WS_DEVICE_TOKEN_SUBPROTOCOL = 'domovoi.device-token.';      // legacy, still read
const WS_DEVICE_TOKEN_SUBPROTOCOL_B64 = 'domovoi.device-token-b64.';

// RFC 9110 tchar: a token that matches this may ALSO be offered raw.
const WS_TCHAR_ONLY = /^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$/;

const WS_B64URL_ALPHABET =
  'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_';

// Hand-rolled rather than btoa(): btoa is byte-oriented (it throws on any
// code point above 0xFF) and neither it nor TextEncoder exists in the Node
// vm the pairing tests run auth.js/data.js inside.
const wsUtf8Bytes = (s) => {
  const out = [];
  for (let i = 0; i < s.length; i++) {
    const c = s.codePointAt(i);
    if (c > 0xffff) i++;                       // surrogate pair, consumed
    if (c < 0x80) out.push(c);
    else if (c < 0x800) out.push(0xc0 | (c >> 6), 0x80 | (c & 63));
    else if (c < 0x10000) out.push(0xe0 | (c >> 12), 0x80 | ((c >> 6) & 63), 0x80 | (c & 63));
    else out.push(0xf0 | (c >> 18), 0x80 | ((c >> 12) & 63),
                  0x80 | ((c >> 6) & 63), 0x80 | (c & 63));
  }
  return out;
};

// base64url with the '=' padding stripped; the server puts it back.
const wsBase64Url = (s) => {
  const b = wsUtf8Bytes(s);
  let out = '';
  for (let i = 0; i < b.length; i += 3) {
    const n = (b[i] << 16) | ((b[i + 1] || 0) << 8) | (b[i + 2] || 0);
    const left = b.length - i;
    out += WS_B64URL_ALPHABET[(n >> 18) & 63] + WS_B64URL_ALPHABET[(n >> 12) & 63];
    if (left > 1) out += WS_B64URL_ALPHABET[(n >> 6) & 63];
    if (left > 2) out += WS_B64URL_ALPHABET[n & 63];
  }
  return out;
};

// What this browser offers on the handshake, b64 FIRST. The legacy raw
// element is added only when the token is itself a legal RFC 9110 token —
// the constructor validates EVERY element, so offering an illegal one
// alongside a legal one throws the whole call away. It is worth adding
// when it is legal: a server that has not been restarted yet does not know
// the b64 prefix, and a browser whose offers are all unrecognised gets no
// subprotocol echoed back and drops the socket.
const wsDeviceSubprotocols = (token) => {
  if (!token) return null;
  const offers = [`${WS_DEVICE_TOKEN_SUBPROTOCOL_B64}${wsBase64Url(token)}`];
  if (WS_TCHAR_ONLY.test(token)) offers.push(`${WS_DEVICE_TOKEN_SUBPROTOCOL}${token}`);
  return offers;
};

const ServerStore = {
  current: () => API_BASE, // '' = same-origin
  currentLabel() {
    if (!API_BASE) return window.location.host;
    try { return new URL(API_BASE).host; } catch { return API_BASE; }
  },
  // The host:port a person can check against the box — what the trust
  // prompt shows, prominently, before anything is persisted.
  hostOf(url) {
    if (!url) return window.location.host;
    try { return new URL(url).host; } catch { return String(url).replace(/^https?:\/\//, ''); }
  },
  list() {
    try { return JSON.parse(localStorage.getItem(SERVERS_KEY) || '[]'); } catch { return []; }
  },
  _save(list) {
    try { localStorage.setItem(SERVERS_KEY, JSON.stringify(list)); } catch {}
  },
  upsert(url, name) {
    const clean = url.replace(/\/+$/, '');
    const list = this.list().filter((s) => s.url !== clean);
    list.push({ url: clean, name: name || null });
    this._save(list);
  },
  remove(url) {
    this._save(this.list().filter((s) => s.url !== url));
    this.untrust(url);
  },
  // ── Trust ──────────────────────────────────────────────────────────
  // Servers the user has confirmed in the switcher. Dashboards from
  // before the trust list existed carry a saved list that was only ever
  // filled by explicit "use" clicks, so the first load seeds the trusted
  // list from it (plus the current selection) rather than re-asking.
  trustedList() {
    let raw = null;
    try { raw = localStorage.getItem(TRUSTED_KEY); } catch {}
    if (raw === null) {
      const seed = this.list().map((s) => s.url);
      if (API_BASE && !seed.includes(API_BASE)) seed.push(API_BASE);
      try { localStorage.setItem(TRUSTED_KEY, JSON.stringify(seed)); } catch {}
      return seed;
    }
    try { return JSON.parse(raw) || []; } catch { return []; }
  },
  isTrusted(url) {
    const clean = (url || '').replace(/\/+$/, '');
    if (!clean) return true; // same-origin: the server that served this page
    return this.trustedList().includes(clean);
  },
  trust(url) {
    const clean = (url || '').replace(/\/+$/, '');
    if (!clean) return;
    const list = this.trustedList().filter((u) => u !== clean);
    list.push(clean);
    try { localStorage.setItem(TRUSTED_KEY, JSON.stringify(list)); } catch {}
  },
  untrust(url) {
    const clean = (url || '').replace(/\/+$/, '');
    const list = this.trustedList().filter((u) => u !== clean);
    try { localStorage.setItem(TRUSTED_KEY, JSON.stringify(list)); } catch {}
  },
  // Point the dashboard at `url` and reload. Refused — nothing written,
  // no reload, returns false — for a server that has not been trusted;
  // the switcher asks first and calls trust() on confirmation.
  select(url) {
    const clean = (url || '').replace(/\/+$/, '');
    if (clean && !this.isTrusted(clean)) return false;
    try {
      if (clean) localStorage.setItem(SERVER_KEY, clean);
      else localStorage.removeItem(SERVER_KEY);
    } catch {}
    window.location.reload();
    return true;
  },
  // Probe one base URL for a live web backend; resolves {url, name} or null.
  async probe(base, timeoutMs = 1200) {
    const clean = base.replace(/\/+$/, '');
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), timeoutMs);
    try {
      const r = await fetch(`${clean}/api/health`, { signal: ctrl.signal });
      if (!r.ok) return null;
      let name = null;
      try {
        const cfg = await fetch(`${clean}/api/config`).then((x) => x.json());
        name = cfg.bot_name || null;
      } catch {}
      return { url: clean, name };
    } catch {
      return null;
    } finally {
      clearTimeout(timer);
    }
  },
  // Scan the /24 around the current host for backends on :6369. Only
  // possible when the page was loaded by IPv4 address (the browser
  // can't learn its own LAN address); callers fall back to manual add.
  scanPrefix() {
    let host = window.location.hostname;
    if (API_BASE) { try { host = new URL(API_BASE).hostname; } catch {} }
    const m = host.match(/^(\d+\.\d+\.\d+)\.\d+$/);
    return m ? m[1] : null;
  },
  async scan(onProgress) {
    const prefix = this.scanPrefix();
    if (!prefix) return null; // caller shows the "load by IP to scan" hint
    const found = [];
    let done = 0;
    const hosts = Array.from({ length: 254 }, (_, i) => i + 1);
    const CONC = 24;
    const worker = async () => {
      while (hosts.length) {
        const n = hosts.shift();
        const hit = await this.probe(`http://${prefix}.${n}:6369`, 900);
        if (hit) found.push(hit);
        done += 1;
        if (onProgress) onProgress(done, 254, found.length);
      }
    };
    await Promise.all(Array.from({ length: CONC }, worker));
    return found;
  },
};

// Admin auth (auth.js, loaded first): the in-memory bearer token AND the
// stored household device token ride along on every API call
// (Auth.headers() carries both); a 401/403 from an admin-gated endpoint
// pops the login modal so the user can authenticate, and one that names
// the device token pops the pair modal instead. The one refusal that
// pops NOTHING is an admin's per-device file block — no credential this
// dashboard can collect lifts it, so asking for one only misleads.
const _authHeaders = () => {
  try { return (typeof Auth !== 'undefined' && Auth.headers()) || {}; }
  catch { return {}; }
};

// A refusal on the DEVICE tier: the server's detail names the header it
// wanted ("X-Device-Token or admin session required", or the cookie-only
// 403). Anything else that is 401/403 is the admin tier's business.
// A caller from outside the home network with no credential (or a household
// token the server didn't take) is answered 401 with this code
// (domovoi/outside_gate.py). Pairing or signing in is the answer.
const _isOutsideRefusal = (status, text) => (
  status === 401 && /"code"\s*:\s*"outside_home"/.test(String(text || ''))
);

const _isDeviceTokenRefusal = (status, text) => (
  ((status === 401 || status === 403) && /x-device-token|device token/i.test(String(text || '')))
  || _isOutsideRefusal(status, text)
);

/* ── A device an admin BLOCKED, told apart from a missing credential ──
 *
 * An admin can block one device in Settings → Phones & browsers; the server then
 * refuses that device's writes 403, with the block's own reason as the
 * body. 403 is also what "sign in" looks like, so the retry below used
 * to open the admin-password modal over the editor and replay the save.
 * That is useless — the block is on the DEVICE and no password lifts it
 * — and it is misleading, because being asked implies it would. The
 * person whose tablet was deliberately blocked ends up typing the
 * household's admin password to be refused a second time.
 *
 * It must not be fixed by matching words in the refusal: the sentence
 * is copy, and copy moves. Ask the SERVER instead. /api/files/browse
 * answers `writable` and `blocked_reason` for a named device on the
 * READ tier (reading is never blocked), and both that field and the
 * write refusal are rendered by the same function on the server — so a
 * refusal whose body IS this device's blocked_reason is the block,
 * however anyone rewords it later.
 *
 * Deliberately narrow. Anything else on 401/403 keeps the prompt it
 * needs, including a DELETE refused for want of an admin bearer on a
 * device that also happens to be blocked: delete is admin-gated and
 * does not consult the block, so its refusal is a different sentence
 * and this comparison says no. */
// Any library answers for all of them: a block is on the DEVICE, not on
// a library (web/backend/api/files.py `_block_status` takes a device id
// and nothing else), so one library's `writable` is the whole answer.
// If this one is missing the probe simply fails and the old behaviour
// stands, which is the safe direction.
const BLOCK_PROBE_LIBRARY = 'core:documents';

// Raw fetch on purpose: apiFetch would come back through the retry
// below and could open the very modal this exists to avoid.
const _blockProbeReason = async () => {
  try {
    const id = DeviceIdentity.id();
    if (!id) return null;
    const r = await fetch(
      `${API_BASE}/api/files/browse?library_id=${encodeURIComponent(BLOCK_PROBE_LIBRARY)}`
      // One row is plenty: only `writable` / `blocked_reason` are read.
      + `&path=&device_id=${encodeURIComponent(id)}&limit=1`,
      { credentials: 'include', headers: apiHeaders() },
    );
    if (!r.ok) return null;
    const j = await r.json();
    if (!j || j.writable !== false) return null;
    return (typeof j.blocked_reason === 'string' && j.blocked_reason) ? j.blocked_reason : null;
  } catch { return null; }
};

// The refused body as the server's own sentence (FastAPI wraps it in
// {"detail": …}); null for a body that is not one.
const _refusalDetail = (text) => {
  try {
    const j = JSON.parse(String(text || ''));
    return typeof j.detail === 'string' ? j.detail : null;
  } catch { return null; }
};

const _deviceBlockRefusal = async (text) => {
  const said = _refusalDetail(text);
  if (!said) return null;
  const reason = await _blockProbeReason();
  return (reason && said.indexOf(reason) === 0) ? reason : null;
};

// Before first-run setup the security tier (config write, service
// restart, satellite code push, pairing changes) answers 501 rather than
// letting the request through — the setup modal is the right prompt for
// that, exactly as it is for a 401 once setup is done. Only while the
// status probe says setup is incomplete: a 501 from a set-up server is a
// real "not implemented" and stays an error.
const _setupPending = () => {
  try {
    return typeof Auth !== 'undefined' && !!Auth.status
      && Auth.status.setup_complete === false;
  } catch { return false; }
};
const _maybeRequestLogin = (status) => {
  if (status !== 401 && status !== 403 && !(status === 501 && _setupPending())) return;
  try { if (typeof Auth !== 'undefined') Auth.requestLogin(); } catch {}
};

// The preflight-forcing header (WEB-6). A multipart or body-less POST is a
// CORS "simple request" — a page on any other origin can submit one and the
// side effect lands even though it can't read the answer. A header the
// fetch spec doesn't allow on a simple request makes the browser preflight
// the call instead, so the server gets to refuse it first. Every API call
// from this dashboard carries it; the app sends the same one.
const REQUESTED_WITH = { 'X-Requested-With': 'XMLHttpRequest' };

// This browser's self-asserted id (DeviceIdentity, below), on every call.
// It is NOT a credential: it is what a GUEST — no household token, no
// sign-in — is known by on a playing room (owner decision 2026-10-10), so
// an admin's guest ban and "guests seen recently" can name this browser.
// The server never trusts it for anything else. Wrapped: DeviceIdentity is
// declared further down this script.
const GUEST_DEVICE_HEADER = 'X-Domovoi-Device-Id';
const _deviceIdHeader = () => {
  if (_houseHeld()) return {};
  try {
    const id = DeviceIdentity.id();
    return id ? { [GUEST_DEVICE_HEADER]: id } : {};
  } catch { return {}; }
};

// The claim key this browser was handed when it said "this is me" on a
// person's People page (web/backend/api/devices.py): it proves this browser
// is that person's when it acts as them (clearing their listening history).
// Kept per server, like the household token; sent on every API call to that
// server, never anywhere else. Only its hash is on the server.
const CLAIM_KEY_HEADER = 'X-Domovoi-Claim-Key';
const _claimKeyName = () => {
  try { return (typeof Auth !== 'undefined' && Auth.perServerKey) ? Auth.perServerKey('domovoi-claim-key') : _houseKey('domovoi-claim-key'); }
  catch { return 'domovoi-claim-key'; }
};
const ClaimKey = {
  get: () => { try { return localStorage.getItem(_claimKeyName()) || null; } catch { return null; } },
  set: (key) => {
    try {
      if (key) localStorage.setItem(_claimKeyName(), key);
      else localStorage.removeItem(_claimKeyName());
    } catch { /* no storage: this browser can't act as its person, and says so */ }
  },
};
const _claimKeyHeader = () => {
  const k = _houseHeld() ? null : ClaimKey.get();
  return k ? { [CLAIM_KEY_HEADER]: k } : {};
};

// Every header an /api call carries. Exported because a handful of callers
// need a RAW fetch (streamed downloads with progress, uploads that report
// bytes) and must send the same set these helpers do.
const apiHeaders = () => ({ ..._authHeaders(), ..._deviceIdHeader(), ..._claimKeyHeader(), ...REQUESTED_WITH });

// Media the BROWSER fetches by URL — <img src>, <video src>, window.open —
// can't carry a header. On THIS page's own server those reads ride the
// read-only media cookie (R7F-WEB-1, domovoi/admin_auth.py): HttpOnly,
// SameSite=Strict, set by the server on the answer to any API call whose
// X-Device-Token was good, and not the token itself. It opens only the
// routes a page loads by URL (the server's media gate, R7F-WEB-2), never a
// JSON read or a write. So a same-origin URL
// is returned UNCHANGED: the household token no longer lands in history,
// access logs or a copied link.
//
// The one exception is a dashboard pointed at ANOTHER Domovoi (the server
// switcher, API_BASE): an <img> from this page to that host is a cross-site
// request, which never carries a SameSite=Strict cookie, so there the token
// still rides in the query (the server honours it for reads only), as it
// did before. Returns the url unchanged when this browser holds no token.
// Auth owns the storage and keys the token PER SERVER (`<key>@<base>`,
// bare key for same-origin), so read through it rather than guessing the
// key here: otherwise a dashboard pointed at another Domovoi would put no
// token on these URLs at all. The bare key stays as the pre-Auth fallback.
const DEVICE_TOKEN_KEY = 'domovoi-device-token';
const deviceToken = () => {
  try {
    if (typeof Auth !== 'undefined' && Auth.deviceToken) return Auth.deviceToken() || null;
  } catch { /* Auth not loaded yet - fall through */ }
  try { return localStorage.getItem(_houseKey(DEVICE_TOKEN_KEY)) || null; } catch { return null; }
};
// True only when `url` provably points at another origin than this page.
// Anything unparseable, or no window to compare with, counts as same-origin:
// the safe failure is a picture that needs a reload, not a token in a URL.
const _isCrossOriginUrl = (url) => {
  try {
    const here = window.location;
    return new URL(String(url), here.href).origin !== here.origin;
  } catch { return false; }
};
const withDeviceToken = (url) => {
  if (!_isCrossOriginUrl(url)) return url;
  if (typeof House !== 'undefined' && House.blocked()) return url;
  const token = deviceToken();
  if (!token) return url;
  return `${url}${url.includes('?') ? '&' : '?'}device_token=${encodeURIComponent(token)}`;
};

// Keeping the media cookie alive. Any API call carrying a good token renews
// it once it is past half its 24 h life, but a page can sit open with no API
// call at all (the room display, a tab over a weekend) and outlive it; its
// pictures would then 401. So, on this page's own server only (another
// server's media carries its token in the query, above):
// * every 4 h, and when the page comes back into view after 4 h away, one
//   cheap device-tier call (GET /api/auth/media-cookie) renews it;
// * recover(), for a picture that failed: the same call, shared by every
//   picture failing at once and at most one per 30 s, so the caller can
//   retry its picture once after it settles.
// No token held: nothing to renew, and nothing is asked.
const MEDIA_COOKIE_RENEW_MS = 4 * 3600 * 1000;
const MEDIA_COOKIE_RECOVER_GAP_MS = 30 * 1000;
const MediaCookie = (() => {
  let last = 0;          // the last renewal asked for, by any path
  let lastRecover = 0;   // the last one a failed picture asked for
  let lastOk = false;    // ...and whether it went through
  let pending = null;
  // The token whose renewal the server REFUSED (401/403): never sent
  // again from here until the page holds a different one, so a stale
  // token is not presented on every failed picture (and charged for it).
  let refusedToken = null;
  // A monotonic clock where there is one: a wall clock set back must not
  // make a real timer look early.
  const mono = () => {
    try { if (typeof performance !== 'undefined' && performance.now) return performance.now(); }
    catch { /* no performance */ }
    return Date.now();
  };
  // The renewal clock. It runs only on a real browser page (a document
  // with a visibilityState) and only while this browser holds a token:
  // armed at load when it already does, and by any renewal that goes out.
  // One timer at a time; a timer that fires early by more than half its
  // interval (a test harness's immediate or fake setTimeout) is NOT
  // re-armed, so it can never spin; and it never holds a Node process open
  // (unref).
  let armed = false;
  const realPage = () => {
    try {
      return typeof document !== 'undefined' && typeof document.visibilityState === 'string'
        && typeof document.addEventListener === 'function';
    } catch { return false; }
  };
  const arm = () => {
    if (armed || !realPage()) return;
    armed = true;
    const due = mono() + MEDIA_COOKIE_RENEW_MS;
    try {
      const t = setTimeout(() => {
        armed = false;
        if (mono() < due - MEDIA_COOKIE_RENEW_MS / 2) return;   // fired early: not a real timer
        if (Date.now() - last >= MEDIA_COOKIE_RENEW_MS) touch(); else arm();
      }, MEDIA_COOKIE_RENEW_MS);
      if (t && t.unref) t.unref();
    } catch { armed = false; }
  };
  const touch = () => {
    if (API_BASE && _isCrossOriginUrl(API_BASE)) return Promise.resolve(false);
    if (_houseNeeds(false)) return House.check(false).then((ok) => (ok ? touch() : false));
    const token = deviceToken();
    if (!token || token === refusedToken) return Promise.resolve(false);
    if (pending) return pending;
    last = Date.now();
    arm();
    pending = fetch(`${API_BASE}/api/auth/media-cookie`, {
      credentials: 'include', cache: 'no-store', headers: apiHeaders(),
    }).then((r) => {
      if (r.status === 401 || r.status === 403) refusedToken = token;
      return r.ok;
    }, () => false).then((ok) => { pending = null; return ok; });
    return pending;
  };
  const recover = () => {
    if (pending) return pending;
    // Inside the gap, every picture gets the answer the last renewal got.
    if (Date.now() - lastRecover < MEDIA_COOKIE_RECOVER_GAP_MS) return Promise.resolve(lastOk);
    lastRecover = Date.now();
    return touch().then((ok) => { lastOk = ok; return ok; });
  };
  // Not at once: the page's own first API calls set the cookie on load.
  last = Date.now();
  if (realPage()) {
    let hasToken = false;
    try { hasToken = !!deviceToken(); } catch { /* storage refused */ }
    if (hasToken && !(API_BASE && _isCrossOriginUrl(API_BASE))) arm();
    try {
      document.addEventListener('visibilitychange', () => {
        if (document.visibilityState === 'visible' && Date.now() - last >= MEDIA_COOKIE_RENEW_MS) touch();
      });
    } catch { /* no listener */ }
  }
  return { touch, recover };
})();

// ─── Resuming an action across a sign-in ────────────────────────────
//
// A 401/403 on a mutation used to end the story: the login modal popped
// and the caller's promise rejected, so the operator signed in and then
// had to go find the button and press it again. The request is replayed
// here instead — once, as soon as a new bearer exists — so the thing the
// user asked for is the thing that happens. Doing it in this layer is
// what makes that true of every button on every page, rather than the
// three that had hand-rolled it.
//
// Mutations only. A GET that 401s is a panel that renders empty, and the
// hooks below already refetch after login; parking every admin-gated GET
// of a page load behind the modal would turn a dismissible prompt into a
// dashboard that looks hung.
//
// At MOST one replay, and only carrying a token the refused attempt did
// not have. A 401 that persists against a fresh bearer is a real bug — a
// web→core hop that forgets to forward credentials, say — and prompting
// for it forever is a login-modal loop standing where a visible error
// belongs.
const _isAuthStatus = (status) => (
  status === 401 || status === 403 || (status === 501 && _setupPending())
);

// A 403 that is about what was typed, not about who is asking: the 4-digit
// code of a claim approval, or the admin password typed again (support
// sessions, the identity backup). Signing in would not make it right, and
// sending it again would spend another try (of the request's five, or
// toward the sign-in wait).
const _TYPED_REFUSALS = ['claim_code_mismatch', 'admin_password_mismatch'];
const _isTypedRefusal = (status, text) => {
  if (status !== 403) return false;
  try { return _TYPED_REFUSALS.includes(JSON.parse(String(text || '')).code); }
  catch { return false; }
};

const _isMutation = (method) => {
  const m = (method || 'GET').toUpperCase();
  return m !== 'GET' && m !== 'HEAD';
};

// Bodies that survive being sent twice: fetch re-reads a string, a
// FormData or a file on each call, where a stream is consumed by the first.
const _replayableBody = (body) => (
  body === undefined || body === null || typeof body === 'string'
  || (typeof FormData !== 'undefined' && body instanceof FormData)
  || (typeof Blob !== 'undefined' && body instanceof Blob)
);

const _authToken = () => {
  try { return typeof Auth !== 'undefined' ? Auth.token : null; }
  catch { return null; }
};

// Which credential this browser holds, as a number that moves on every
// sign-in, sign-out, pairing and unpairing (auth.js credentialVersion).
const _credentialVersion = () => {
  try { return typeof Auth !== 'undefined' ? Auth.credentialVersion : null; }
  catch { return null; }
};

/* ── A restart this dashboard asked for ──────────────────────────────
 *
 * restartDomovoiServer (components.jsx) opens this window once the
 * server has accepted a restart (or the connection dropped mid-request,
 * which is the same restart cutting the answer off) and closes it when
 * the wait for the server is over, whichever way. Inside it the server
 * is going away ON PURPOSE, so:
 *   * a READ refused 401/403/501 opens no sign-in or pair prompt — nobody
 *     pressed anything, no password can be checked by a server that is
 *     on its way down, and the restart's own progress is the story on
 *     screen (2026-10-01: the owner signed in to restart, the restart ran,
 *     and an admin login modal was on screen through it saying "Failed to
 *     fetch");
 *   * the login modal, if something a person pressed opens one anyway,
 *     says the server is restarting instead of "can't reach the server".
 * Counted, not a flag: two restart buttons (Settings, Plugins) share it. */
const ServerRestart = (() => {
  let open = 0;
  const listeners = new Set();
  const notify = () => listeners.forEach((fn) => { try { fn(); } catch {} });
  return {
    active: () => open > 0,
    // Returns the function that closes this window (idempotent).
    begin() {
      open += 1;
      notify();
      let closed = false;
      return () => {
        if (closed) return;
        closed = true;
        open = Math.max(0, open - 1);
        notify();
      };
    },
    subscribe(fn) {
      listeners.add(fn);
      return () => listeners.delete(fn);
    },
  };
})();

const _signInAgain = async (refusedToken) => {
  try {
    if (typeof Auth === 'undefined') return false;
    return await Auth.ensureLoggedIn(refusedToken);
  } catch { return false; }
};

const _deviceToken = () => {
  try { return typeof Auth !== 'undefined' && Auth.deviceToken ? Auth.deviceToken() : null; }
  catch { return null; }
};

/* ── The admin idle timeout (2026-11-16) ─────────────────────────────
 *
 * The server ends an admin sign-in an hour after its last admin change.
 * A request refused 401 while it carried this tab's Bearer may be the
 * first to find that out (a background tab's timers run late): auth.js
 * asks the server once, and if the sign-in is over it drops the token and
 * says "Signed out after 1 hour without admin activity". That moves the
 * credential, so a READ refused for it opens no prompt (the stale-refusal
 * rule below) — the page just drops to signed out — while a change
 * someone pressed still gets the password prompt and its replay.
 * Resolves true when the sign-in was dropped. */
const _checkAdminIdle = async (status, sentToken) => {
  if (status !== 401 || !sentToken) return false;
  try {
    if (typeof Auth === 'undefined' || !Auth.checkIdle) return false;
    return await Auth.checkIdle(sentToken);
  } catch { return false; }
};

// A change that went through on this tab's Bearer: if it was an admin
// action the server restarted the hour, so auth.js reads the new count.
const _noteAdminWrite = (method, sentToken, ok) => {
  if (!ok || !sentToken || !_isMutation(method)) return;
  try { if (typeof Auth !== 'undefined' && Auth.noteAdminWrite) Auth.noteAdminWrite(sentToken); } catch {}
};

const _pairAgain = async (refusedDeviceToken) => {
  try {
    if (typeof Auth === 'undefined' || !Auth.ensurePaired) return false;
    return await Auth.ensurePaired(refusedDeviceToken);
  } catch { return false; }
};

const _noteOutsideHome = () => {
  try { if (typeof Auth !== 'undefined' && Auth.noteOutsideHome) Auth.noteOutsideHome(); } catch {}
};
// Only a change says where this browser is: from outside, a cookie alone
// still reads, but a change that gets past the refusal is from home or signed
// in or paired. Routes anyone may ask (web/backend/outside_policy.py) say
// nothing.
const _isOpenPath = (path) => /^(https?:\/\/[^/]+)?\/api\/(health(\?|$)|house(\?|$)|auth\/)/.test(String(path || ''));
const _noteHomeAnswer = (method, path) => {
  if (!_isMutation(method) || _isOpenPath(path)) return;
  try { if (typeof Auth !== 'undefined' && Auth.noteHomeAnswer) Auth.noteHomeAnswer(); } catch {}
};

const _maybeRequestPairing = () => {
  try { if (typeof Auth !== 'undefined' && Auth.requestPairing) Auth.requestPairing(); } catch {}
};

/* ── A household token the server no longer takes (2026-10-17) ────────
 *
 * What a refusal says about the token this browser SENT (auth.js keeps
 * it): a device-tier 401/403 to a request that carried it marks it
 * refused, and a 429 for wrong household tokens sets the server's wait.
 * Either way the token stops going out (auth.js usableDeviceToken), so a
 * forgotten tab can no longer keep its address locked out, and
 * DeviceTokenNotice (components.jsx) says what happened instead of every
 * panel failing on its own. */
const _deviceTrouble = () => {
  try { return typeof Auth !== 'undefined' && Auth.deviceTrouble ? Auth.deviceTrouble() : null; }
  catch { return null; }
};

// A device-tier throttle: the server's detail names the header ("too many
// wrong X-Device-Token values …"). A login's or a URL fetch's 429 is not
// about the household token.
const _isDeviceTokenThrottle = (status, text) => (
  status === 429 && /x-device-token|device token|household token/i.test(String(text || ''))
);

// Seconds from Retry-After, which a cross-origin page cannot read (it is
// not a CORS-safelisted header), then from the server's own "retry in Ns".
const _retryAfterSeconds = (r, text) => {
  try {
    const h = r && r.headers && typeof r.headers.get === 'function' ? r.headers.get('Retry-After') : null;
    const n = parseInt(h, 10);
    if (Number.isFinite(n) && n > 0) return n;
  } catch { /* fall through to the words */ }
  const m = /retry in (\d+)\s*s/i.exec(String(text || ''));
  return m ? parseInt(m[1], 10) : 60;
};

const _noteDeviceAnswer = (status, text, r, sentDevice) => {
  if (typeof Auth === 'undefined' || !sentDevice) return;
  try {
    // Only the server's own refusal, word for word (auth.js): a plugin's 401
    // naming the header, or a 503 while the server cannot check credentials,
    // says nothing about the token.
    const refusal = Auth.isServerDeviceRefusal ? Auth.isServerDeviceRefusal(status, text)
      : _isDeviceTokenRefusal(status, text);
    if (refusal && Auth.noteDeviceRefusal) Auth.noteDeviceRefusal(sentDevice);
    else if (_isDeviceTokenThrottle(status, text) && Auth.noteDeviceWait) {
      Auth.noteDeviceWait(_retryAfterSeconds(r, text));
    }
  } catch { /* best effort */ }
};

// Shared tail for apiFetch/apiUpload. `send` MUST rebuild its headers on
// each call — that is how the replay carries the bearer (or the device
// token) the first attempt was missing.
//
// Two prompts, chosen by what the refusal asked for: a body naming the
// device token opens the "pair this browser" modal and replays once the
// household token is stored; any other 401/403 opens the admin login
// and replays once a fresh bearer exists. The replay is the only reason
// a refused response body is read before the error is built.
//
// `raw` hands the Response back instead of the parsed JSON, for the
// callers that must read the body themselves (a streamed download with a
// progress bar, an SSE reply that fills in live). They used to call
// fetch() directly and got none of this: no prompt, no replay, and a
// thrown "403 Forbidden" with the reason discarded.
//
// `quiet` is for READS a page makes on its own, unasked — the Home page
// every browser lands on. A refused quiet GET opens NO prompt: nobody
// pressed anything, so a sign-in or pair modal would be the page
// ambushing a guest's phone. The read just fails (the panel renders its
// empty state) and `loginPrompted` stays false, because nothing was
// shown. A mutation ignores it: an action someone pressed still gets its
// prompt and its replay.
//
// `noPrompt` is the same promise for a WRITE nobody pressed: the device
// registration the dashboard sends at boot, on focus and every few
// minutes (DeviceIdentity). A refused one opens nothing and replays
// nothing — it just fails, and the next attempt tries again. Every other
// mutation leaves it unset.
//
// Two more refusals open NO prompt (and are not `loginPrompted`, so the
// caller's own error shows):
//   * one sent under a credential this browser no longer holds — a read in
//     flight while the operator signed in, refused for the cookie it
//     carried, lands just after the sign-in succeeded. Answering it with
//     the login modal again is a prompt nobody can satisfy (the sign-in
//     already happened) standing in front of whatever the sign-in was for.
//     The hooks below re-read it under the new credential instead.
//   * a READ while a restart this dashboard asked for is under way
//     (ServerRestart, above).
const _sendWithAuthRetry = async (send, { method, body, raw, quiet, noPrompt, keepalive, path } = {}) => {
  const quietRead = (!!quiet && !_isMutation(method)) || !!noPrompt;
  // Which house is this? Asked (again) before anything goes out, always
  // before a change or an admin's read; no answer fails like an unreachable
  // server. A send from a page on its way out can't wait: it is dropped
  // unless this house has just answered.
  if (keepalive) {
    if (_houseUnsure()) throw new TypeError('Failed to fetch');
  } else {
    const writes = _isMutation(method) || !!_authToken();
    if (_houseNeeds(writes)) await houseReady(writes);
  }
  const refusedToken = _authToken();
  const refusedDeviceToken = _deviceToken();
  const sentUnder = _credentialVersion();
  let r;
  try { r = await send(); }
  catch (e) {
    // Unreachable may mean the network moved: ask which house it is again.
    if (!e || e.name !== 'AbortError') _houseStale();
    throw e;
  }
  let promptedHere = false;
  let signInDismissed = false;
  let text = null;
  let deviceRefusal = false;
  let deviceBlock = null;
  let wrongTyped = false;

  if (_isAuthStatus(r.status) || r.status === 429) {
    text = await r.text().catch(() => '');
    deviceRefusal = _isDeviceTokenRefusal(r.status, text);
    // A refused token can mean the network moved under this tab: ask which
    // house this is before the refusal is recorded against this one.
    if (deviceRefusal && typeof House !== 'undefined') {
      House.markStale();
      if (_houseNeeds(false)) await houseReady(false);
    }
    // The token this request carried was refused, or the address was told
    // to wait: it stops going out at once (auth.js), before anything below
    // prompts or replays.
    _noteDeviceAnswer(r.status, text, r, refusedDeviceToken);
    // Said once a page, on a read nobody pressed too: otherwise a visitor
    // from outside gets empty panels and no reason.
    if (_isOutsideRefusal(r.status, text)) _noteOutsideHome();
    else if (r.status === 401 || r.status === 403) _noteHomeAnswer(method, path);
    wrongTyped = _isTypedRefusal(r.status, text);
    // Only a mutation can be the block — reads are never blocked — and
    // probing on every refused GET would cost a request per empty panel.
    if (!deviceRefusal && !wrongTyped && _isMutation(method) && !noPrompt && _isAuthStatus(r.status)) {
      deviceBlock = await _deviceBlockRefusal(text);
    }
  }
  // Refused for the Bearer: is this tab's admin sign-in over (the idle
  // hour)? If so it is dropped before anything below decides on a prompt.
  if (!deviceRefusal) await _checkAdminIdle(r.status, refusedToken);
  // While the server makes this address wait, pairing cannot be answered
  // (the token is held until the wait is over): no prompt, no replay; the
  // notice counts the wait down.
  const waiting = (() => { const t = _deviceTrouble(); return !!t && t.waitMs > 0; })();

  if (_isAuthStatus(r.status) && !deviceBlock && !wrongTyped && _isMutation(method) && _replayableBody(body)
      && !noPrompt && !(deviceRefusal && waiting)) {
    promptedHere = true;
    const again = deviceRefusal ? _pairAgain(refusedDeviceToken) : _signInAgain(refusedToken);
    if (await again) {
      if (_houseNeeds(true)) await houseReady(true);
      r = await send(); text = null;
    }
    else signInDismissed = true;
  }
  _noteAdminWrite(method, _authToken(), r.ok);
  if (r.ok) _noteHomeAnswer(method, path);

  if (!r.ok) {
    if (text === null) text = await r.text().catch(() => '');
    // Never re-open a modal we have just come back from — that is the
    // loop. And never open one at all for a device block: no credential
    // this dashboard can collect will lift it. Nor for a refusal of a
    // credential since replaced, nor for a read while the server is
    // restarting on purpose (above).
    const staleRefusal = !promptedHere && _isAuthStatus(r.status) && sentUnder !== _credentialVersion();
    const restartQuiet = !_isMutation(method) && ServerRestart.active();
    // A stored token the server refused (or a wait) is the notice's to say,
    // with its own "pair again": a READ refused for it opens no modal, so
    // every panel of the page does not each ask.
    const noticeSays = _isDeviceTokenRefusal(r.status, text) && !!_deviceTrouble();
    // Refused for being outside: the pair prompt opened once by itself
    // (noteOutsideHome). A read doesn't open it again; a button still does.
    const outsideRead = !_isMutation(method) && _isOutsideRefusal(r.status, text);
    const prompts = !promptedHere && !deviceBlock && !wrongTyped && !quietRead && !staleRefusal && !restartQuiet
      && !noticeSays && !outsideRead;
    if (prompts) {
      if (_isDeviceTokenRefusal(r.status, text)) _maybeRequestPairing();
      else _maybeRequestLogin(r.status);
    }
    const err = new Error(`${r.status} ${r.statusText}: ${text.slice(0, 200)}`);
    err.status = r.status;   // callers branch on auth failures
    // X-Domovoi-Refusal (ai-off, internet-off): the code help explains.
    try { err.refusal = (r.headers && r.headers.get('X-Domovoi-Refusal')) || null; } catch { err.refusal = null; }
    // Lets a caller say "cancelled" instead of "failed": the operator
    // dismissed the sign-in (or the pairing), they did not hit a broken
    // endpoint.
    if (signInDismissed) err.authCancelled = true;
    // A refusal no password can lift. The caller renders it where the
    // button was pressed; nothing here offered a sign-in for it, so it
    // is NOT a loginPrompted failure and must not be swallowed as one.
    if (deviceBlock) { err.deviceBlocked = true; err.blockedReason = deviceBlock; }
    // The login (or pair) modal was shown for THIS refusal (and, on a
    // mutation, dismissed) — see isAuthFailure. Deliberately false for a
    // 401 that came back against the fresh credential: no modal was
    // re-opened for it, so the caller's error toast is the only thing
    // the operator will see.
    err.loginPrompted = signInDismissed || (prompts && _isAuthStatus(r.status));
    // Refused for a credential this browser has since replaced: the hooks
    // read again under the new one (useApiObject / useApiList).
    if (staleRefusal) err.staleCredential = true;
    err.deviceTokenRequired = _isDeviceTokenRefusal(r.status, text);
    // The server asked this address to wait (wrong household tokens): the
    // notice says it; a caller may too, in its own words.
    if (_isDeviceTokenThrottle(r.status, text)) err.deviceTokenWait = true;
    try { err.detail = JSON.parse(text); } catch { /* non-JSON body */ }
    throw err;
  }
  if (raw) return r;
  if (r.status === 204) return null;
  return r.json();
};

const apiFetch = (path, opts = {}) => {
  const url = path.startsWith('http') ? path : `${API_BASE}${path}`;
  // `quiet` and `noPrompt` are this layer's, not fetch's (see
  // _sendWithAuthRetry). Copied out by hand, NOT with `{ quiet, ...init }`:
  // the in-browser Babel compiles object rest to a top-level
  // `const _excluded`, every script shares one global scope, and
  // components.jsx already declares its own — a second one is a
  // SyntaxError that takes components.jsx (and the whole app) down.
  const init = Object.assign({}, opts);
  const quiet = init.quiet;
  const noPrompt = init.noPrompt;
  delete init.quiet;
  delete init.noPrompt;
  const send = () => fetch(url, {
    credentials: 'include',
    ...init,
    headers: {
      'Content-Type': 'application/json',
      ...apiHeaders(),
      ...(init.headers || {}),
    },
  });
  return _sendWithAuthRetry(send, { method: init.method, body: init.body, quiet, noPrompt, path,
                                    keepalive: !!init.keepalive })
    .catch((e) => {
      if (path === '/api/health' && !init.method && e && e.held) return _bareHealth(url, e);
      _announcePluginAiOff(path, e);
      throw e;
    });
};

/* The health read names nobody. While the house can't be told apart (a web
 * server restarted with its database down can't say which it is) it still
 * goes, bare (no cookie, no header), so the page can say what is wrong. */
const _bareHealth = (url, failed) => fetch(url, { credentials: 'omit', cache: 'no-store' })
  .then((r) => { if (!r.ok) throw failed; return r.json(); });

/* A plugin's action refused because the household's AI switch is off
 * (owner, 2026-11-25: AI off turns image generation off too). The core
 * answers it with X-Domovoi-Refusal: ai-off and the whole line ("AI is
 * off on this house, so I can't make pictures. An admin can turn it on
 * in …"); a plugin page released before that gate only knows its own
 * failure words, so the shell says the line (PluginAiOffNotice,
 * components.jsx) beside whatever the page says. */
const PLUGIN_AI_OFF_EVENT = 'domovoi-plugin-ai-off';
const _announcePluginAiOff = (path, e) => {
  if (!e || e.refusal !== 'ai-off' || !String(path || '').startsWith('/api/plugins/')) return;
  const d = e.detail && typeof e.detail === 'object' ? e.detail.detail : null;
  if (typeof d !== 'string' || !d) return;
  try { window.dispatchEvent(new CustomEvent(PLUGIN_AI_OFF_EVENT, { detail: { text: d } })); }
  catch { /* no window events (test harness) */ }
};

/* apiFetch's raw-Response twin, for the calls that read the body
 * themselves: a zip streamed so a progress bar can move, an SSE reply
 * rendered token by token. Same headers, same 401/403 prompt, same
 * replay, same error object — it just hands back the Response rather
 * than parsed JSON, and leaves Content-Type to the caller (a multipart
 * body must not have one).
 *
 * The rule this exists to make keepable: EVERY mutation in this
 * dashboard goes through apiFetch, apiUpload or apiFetchRaw. A raw
 * fetch() sends the right headers but skips the retry, so a refused save
 * on a browser whose in-memory bearer is gone dies with no prompt and no
 * replay, taking the operator's typing with it. */
const apiFetchRaw = (path, opts = {}) => {
  const url = path.startsWith('http') ? path : `${API_BASE}${path}`;
  const send = () => fetch(url, {
    credentials: 'include',
    ...opts,
    headers: { ...apiHeaders(), ...(opts.headers || {}) },
  });
  return _sendWithAuthRetry(send, { method: opts.method, body: opts.body, raw: true });
};

/* Fit a sentence into somewhere that has a size, WITHOUT stopping
 * mid-word.
 *
 * A refusal is advice, and the end of the advice is usually the part
 * that says how to recover: the core's approval throttle finishes by
 * naming the three places the six digits can still be read. A bare
 * `slice(n)` cut that to "…it is the code column of th" in the
 * operator's face — the recovery route lost, and a sentence stopping
 * mid-word reads as a broken dashboard rather than as advice. So back
 * up to the last word boundary and say plainly that it was cut.
 *
 * `max` falsy (0, null, Infinity) means DO NOT CLIP. That is the right
 * answer wherever the text lands somewhere it can wrap — a card, a
 * field error — and it is why this is a parameter rather than a
 * constant: a toast has a size, a card does not. */
const clipSentence = (s, max) => {
  const text = String(s);
  if (!max || !Number.isFinite(max) || text.length <= max) return text;
  const cut = text.slice(0, max - 1);
  const space = cut.lastIndexOf(' ');
  const kept = space > Math.floor(max / 2) ? cut.slice(0, space) : cut;
  return kept.replace(/[\s.,;:—-]+$/, '') + '…';
};

/* The human-readable half of a rejected apiFetch.
 *
 * `err.detail` is the PARSED RESPONSE BODY, not a string — FastAPI's is
 * `{detail: "..."}`, so the useful text is one level down. Reaching for
 * `e.detail` directly renders "[object Object]" in a toast, which is how this
 * helper came to exist. A coded refusal (the plugin installer's
 * `{detail: {error: {code, message, details}}}`) gives its message, not the
 * JSON around it. Falls back to the message (which already carries
 * "<status> <statusText>: <body>") and finally to String(e).
 *
 * `max` is a size, not a policy: pass 0 where the text can wrap. */
const apiErrorText = (e, max = 160) => {
  const nested = e && e.detail && e.detail.detail;
  const coded = nested && typeof nested === 'object' && nested.error
    && typeof nested.error.message === 'string' && nested.error.message;
  const text = (typeof nested === 'string' && nested)
    || coded
    || (nested && JSON.stringify(nested))
    || (e && e.message)
    || String(e);
  return clipSentence(text, max);
};

/* The plugin installer's `requirements_conflict` as plain words: which
 * package(s) the plugin's lock pins differently from what Domovoi has
 * installed ({detail: {error: {code, details: {conflicts: [{package,
 * installed, requested}]}}}}). One line per package, five at most, then
 * "and N more", then what to do about it. `headline` leads the text.
 * Returns null for any other error (or one with no usable conflicts), so
 * the caller keeps its existing message. */
const REQUIREMENTS_CONFLICT_SHOWN = 5;
const requirementsConflictText = (errBody, headline) => {
  const err = errBody && typeof errBody === 'object' ? errBody : {};
  if (err.code !== 'requirements_conflict') return null;
  const list = ((err.details || {}).conflicts);
  const rows = (Array.isArray(list) ? list : []).filter(
    (c) => c && typeof c.package === 'string' && c.package
      && c.requested != null && c.installed != null);
  if (rows.length === 0) return null;
  const lines = rows.slice(0, REQUIREMENTS_CONFLICT_SHOWN).map(
    (c) => `${c.package}: the plugin wants ${c.requested}, Domovoi has ${c.installed}`);
  if (rows.length > REQUIREMENTS_CONFLICT_SHOWN) {
    lines.push(`and ${rows.length - REQUIREMENTS_CONFLICT_SHOWN} more`);
  }
  return [headline, ...lines,
    "Ask the plugin's publisher for a version built for this Domovoi."].join('\n');
};

/* The code a refused request carries, for "ask Domovoi about this"
 * (help.jsx; every code has a help entry, domovoi/help_desk/error_codes.py):
 * the plugin installer's {detail: {error: {code}}}, a coded {detail, code}
 * or {detail: {code}}, else the X-Domovoi-Refusal header. null for none. */
const apiErrorCode = (e) => {
  const body = e && e.detail;
  const nested = body && body.detail;
  const code = (nested && typeof nested === 'object' && nested.error && nested.error.code)
    || (nested && typeof nested === 'object' && nested.code)
    || (body && typeof body === 'object' && typeof body.code === 'string' && body.code)
    || (e && e.refusal);
  return typeof code === 'string' && /^[a-z0-9_-]{2,60}$/.test(code) ? code : null;
};

/* The reason an admin's per-device block refused this write, or null.
 * A caller that holds the operator's unsent work renders it beside the
 * button rather than in a toast — the block is not transient and the
 * sentence names the person's own device. */
const deviceBlockReason = (e) => ((e && e.deviceBlocked && e.blockedReason) || null);

/* True when the login modal already owns a rejected apiFetch: the request
 * was refused for want of a sign-in and the modal was shown for it. A
 * mutation's catch should stay quiet then — `delete failed: 401 Unauthorized:
 * {"detail":"admin session required"}` sitting behind the password prompt
 * reads as a crash, not as "please sign in" (F-006), and if the operator
 * dismissed the prompt they already know the action did not happen.
 *
 * NOT true for a 401 that survived a fresh sign-in (the replay above was
 * refused too): that is a real bug — a web→core hop dropping credentials,
 * say — no modal was re-opened for it, and the visible error belongs. */
const isAuthFailure = (e) => !!(e && e.loginPrompted);

/* What an editor should say when a save (or any other mutation that holds
 * the operator's unsent work) was refused. Returns null for "say nothing".
 *
 * Four outcomes, and only the last is a failure:
 *   * an admin blocked this DEVICE — `deviceBlocked`. Not a credential
 *     problem and not transient: name the reason the server gave and
 *     who can lift it, and never the word "sign in", which is what a
 *     bare 403 used to turn into here.
 *   * the sign-in (or pairing) prompt was shown and DISMISSED —
 *     `authCancelled`. Nothing broke and nothing was lost: the request was
 *     never authorised, so say cancelled, and say the work is still here.
 *     Reporting "Save failed: 403 …" for this is how the editor came to
 *     look broken when the operator simply changed their mind.
 *   * the prompt owns the story and is still on screen (`isAuthFailure`) —
 *     stay quiet, the modal IS the message (F-006).
 *   * anything else — a real error, with the server's own detail rather
 *     than a bare status line. */
const mutationErrorText = (e, verb = 'Save', { kept = true } = {}) => {
  // An admin blocked this DEVICE. Say that, and say who can lift it —
  // never "sign in", which is what a bare 403 used to become.
  const blocked = deviceBlockReason(e);
  if (blocked) {
    return `${verb} refused — ${blocked}. An admin lifts the block in `
      + `Settings → Phones & browsers.${kept ? ' Your changes are still here.' : ''}`;
  }
  if (e && e.authCancelled) {
    const what = e.deviceTokenRequired ? 'this browser is not paired' : 'not signed in';
    // `kept` is for the callers that hold an editor buffer: the whole
    // point of saying cancelled is that the typing is still on screen.
    // A page action that had nothing to keep passes kept: false.
    return `${verb} cancelled — ${what}.${kept ? ' Your changes are still here.' : ''}`;
  }
  if (isAuthFailure(e)) return null;
  const conflict = requirementsConflictText(
    (((e && e.detail) || {}).detail || {}).error,
    `${verb} failed: this plugin needs different package versions than Domovoi has.`);
  if (conflict) return conflict;
  return `${verb} failed: ${apiErrorText(e, 120)}`;
};

/* Toast a refused page action — or say nothing. mutationErrorText's rule
 * for the many catch blocks that only ever had a toast to give: a refusal
 * the pair / sign-in prompt owns stays quiet, a dismissed prompt reads
 * "play cancelled — this browser is not paired.", and a real failure
 * names the server's own reason instead of `play failed: 401
 * Unauthorized: {"detail":…}`, which is what `${e.message}` put in front
 * of the operator. `kept` defaults to false — pass { kept: true } where a
 * form the operator typed into stays open after the failure. `key`: the
 * key of the progress toast this failure ends ("validating zip…"), which it
 * replaces instead of showing beside it. Returns the text it fired (or
 * null). The radio Stations page's reportFailure is the same rule for a
 * plugin page that may meet an older dashboard. */
const reportMutationFailure = (fire, verb, e, { kept = false, key = null } = {}) => {
  const msg = mutationErrorText(e, verb, { kept });
  // "ask Domovoi about this" on the toast, with the error's code (help.jsx).
  if (msg) fire(msg, { help: { code: apiErrorCode(e) }, key });
  return msg;
};

// apiGet(path, { quiet: true }) — a read that never opens a prompt.
// apiGet(path, { headers }) — extra request headers (e.g. callerDeviceHeaders()).
const apiGet = (path, opts) => {
  const init = {};
  if (opts && opts.quiet) init.quiet = true;
  if (opts && opts.headers) init.headers = opts.headers;
  return apiFetch(path, init);
};

// This browser's device id as X-Device-Id, for the reads that answer
// "is this row mine?" (chat messages, draft versions: their `mine`) — the
// server no longer hands out the stored ids themselves.
const callerDeviceHeaders = () => {
  try {
    const id = typeof DeviceIdentity !== 'undefined' ? DeviceIdentity.id() : null;
    return id ? { 'X-Device-Id': id } : {};
  } catch { return {}; }
};
const apiPost = (path, body) => apiFetch(path, { method: 'POST', body: JSON.stringify(body || {}) });
const apiPatch = (path, body) => apiFetch(path, { method: 'PATCH', body: JSON.stringify(body || {}) });
const apiPut = (path, body) => apiFetch(path, { method: 'PUT', body: JSON.stringify(body || {}) });
const apiDelete = (path, body) => apiFetch(path, {
  method: 'DELETE',
  body: body !== undefined ? JSON.stringify(body) : undefined,
});

// Save a server-side media file to THIS device (music track, podcast
// episode, audiobook). The endpoints serve Content-Disposition: attachment
// (the ?download=1 variants and /download routes), so the browser saves the
// file — even when API_BASE points at a cross-origin Domovoi server (the
// selected server), where the <a download> attribute alone would be ignored.
// The server also picks the filename, so no name is set here.
const deviceDownload = (path) => {
  // A download is a navigation: asked first, like any other send.
  if (_houseNeeds(false)) {
    House.check(false).then((ok) => { if (ok) deviceDownload(path); });
    return;
  }
  const a = document.createElement('a');
  a.href = path.startsWith('http') ? path : `${API_BASE}${path}`;
  a.download = '';
  document.body.appendChild(a);
  a.click();
  a.remove();
};

// Multipart upload (file + fields). Doesn't set Content-Type — the
// browser fills in the multipart boundary. Used by the Voices page to
// upload Piper .onnx models.
const apiUpload = (path, formData) => {
  const url = path.startsWith('http') ? path : `${API_BASE}${path}`;
  const send = () => fetch(url, {
    method: 'POST',
    body: formData,
    credentials: 'include',
    // Deliberately no Content-Type (the browser writes the multipart
    // boundary) — but the preflight-forcing header rides along, which is
    // what stops a cross-site form posting here.
    headers: apiHeaders(),
  });
  return _sendWithAuthRetry(send, { method: 'POST', body: formData });
};

// ─── Shared WebSocket bus ───────────────────────────────────────────
// One socket per page-load; subscribers get every event and filter
// client-side. The protocol's server-side filter is a perf
// optimization not a correctness gate, so subscribing-to-all and
// distributing locally is fine at homelab scale.

class StateBus {
  constructor() {
    this.subscribers = new Set();
    this.ws = null;
    this.connected = false;
    this.reconnectDelayMs = 1000;
    this.shouldRun = false;
  }

  start() {
    if (this.shouldRun) return;
    this.shouldRun = true;
    this._connect();
  }

  _connect() {
    if (!this.shouldRun) return;
    // Which house? Asked again before a reconnect: another one gets no token.
    if (_houseNeeds(false)) {
      House.check(false).then((ok) => (ok ? this._connect() : this._scheduleReconnect()));
      return;
    }
    const httpBase = API_BASE
      || `${window.location.protocol}//${window.location.host}`;
    const url = httpBase.replace(/^http/, 'ws') + WS_PATH;
    // The state stream needs a household credential (WEB-9). A signed-in
    // browser has the session cookie, which rides the handshake on its own;
    // a paired one that is not signed in offers its device token as a
    // SUBPROTOCOL instead. That is the one place a browser can put a
    // credential on a WebSocket handshake — it cannot set a header, and a
    // query string would end up in every access log.
    const device = deviceToken();
    const protocols = wsDeviceSubprotocols(device);
    let ws;
    try {
      ws = protocols ? new WebSocket(url, protocols) : new WebSocket(url);
    } catch (e) {
      // The constructor throws a SyntaxError whose MESSAGE contains the
      // whole subprotocol string — i.e. the household token. Never log the
      // exception, and do not schedule a reconnect that will throw again
      // forever: retry once with no subprotocol, which still authenticates
      // a signed-in browser by its cookie (a kiosk, which has only the
      // token, is then refused by the server rather than silently looping).
      console.warn('ws connect failed with a device subprotocol — retrying without one');
      try {
        ws = new WebSocket(url);
      } catch {
        console.warn('ws connect failed');
        this._scheduleReconnect();
        return;
      }
    }
    this.ws = ws;

    ws.addEventListener('open', () => {
      this.connected = true;
      this.reconnectDelayMs = 1000;
      // Empty subscribe = subscribe to all channels (server contract).
      // `device_token` in the frame is the older FE-2 spelling; the
      // credential that counts rode the handshake above (subprotocol
      // or cookie), and the server accepts and ignores this field.
      const hello = { subscribe: [] };
      if (device) hello.device_token = device;
      try { ws.send(JSON.stringify(hello)); } catch {}
      this._notifyAll({ type: '_status', connected: true });
    });

    ws.addEventListener('message', (ev) => {
      let msg;
      try { msg = JSON.parse(ev.data); } catch { return; }
      this._notifyAll(msg);
    });

    ws.addEventListener('close', () => {
      this.connected = false;
      _houseStale();
      this._notifyAll({ type: '_status', connected: false });
      this._scheduleReconnect();
    });

    ws.addEventListener('error', () => {
      // 'error' precedes 'close' in browsers; the close handler does
      // the reconnect bookkeeping. Just log here.
      // (Don't spam — most "errors" on close are normal.)
    });
  }

  _scheduleReconnect() {
    if (!this.shouldRun) return;
    const delay = this.reconnectDelayMs;
    this.reconnectDelayMs = Math.min(delay * 1.6, 15000);
    setTimeout(() => this._connect(), delay);
  }

  _notifyAll(event) {
    for (const cb of this.subscribers) {
      try { cb(event); } catch (e) { console.warn('ws subscriber threw:', e); }
    }
  }

  subscribe(cb) {
    this.subscribers.add(cb);
    if (!this.shouldRun) this.start();
    return () => this.subscribers.delete(cb);
  }
}

const stateBus = new StateBus();

// ─── React hooks ────────────────────────────────────────────────────
//
// We reach the hooks via the `React.` prefix here rather than
// destructuring `const { useState, useEffect } = React;`. Babel-in-
// browser shares top-level scope across every
// `<script type="text/babel">` tag, so a destructure in data.js plus
// the same destructure in components.jsx would collide with a
// SyntaxError and kill the whole bundle. The verbose `React.X` form
// sidesteps that without forcing components.jsx (which is the
// canonical first-declared place for these names) to change.

// The post-login / post-pairing retry. useApiList, useApiObject and
// usePagedList (below) run it on their own refusals; a page that fetches
// by hand calls it itself — a person's tabs on the People page, a chat
// thread's messages, the Files page's libraries.
// Pass the error that refused the fetch (null once one succeeds) and the
// function that repeats it: `retry` runs when a CREDENTIAL arrives after
// the refusal (a login, or the household token through the pair modal) —
// once per credential. Never on a notify that changed none (the modal
// opening or closing): the retried read that is refused again re-opens
// the modal, and retrying on THAT notify is the modal loop. A second
// token typed into the modal after a mistyped one is a new credential,
// so it gets its own retry — and so does the admin sign-in that follows
// a retry the old token spent (the hooks used to allow ONE retry per
// refusal, so a page whose retry went out under a stale household token
// stayed empty after the sign-in, until a reload: batch 15, Settings →
// Satellites at "0 known").
const useRetryAfterCredential = (refusal, retry) => {
  // The credentialVersion the last retry ran on.
  const retriedAtRef = React.useRef(null);
  React.useEffect(() => {
    // Refused for want of a credential: a 401/403, or the 429 the server
    // answers while it makes this address wait for wrong household tokens
    // (an old install's token left in this browser). That 429's own words
    // say "sign in as an admin", so the sign-in must reload the read too.
    const refused = !!refusal && (refusal.status === 401 || refusal.status === 403
      || (refusal.status === 429 && !!refusal.deviceTokenWait));
    if (!refused) return;
    if (typeof Auth === 'undefined') return;
    try {
      const seen = Auth.credentialVersion;
      return Auth.subscribe(() => {
        const version = Auth.credentialVersion;
        if (version === seen || version === retriedAtRef.current) return;
        if (!Auth.isLoggedIn() && !(Auth.isPaired && Auth.isPaired())) return;
        retriedAtRef.current = version;
        retry();
      });
    } catch { /* auth.js absent — nothing to recover from */ }
  }, [refusal, retry]);
};

/* A read that got no answer (or was held, auth.js House) is made again once
 * the house is heard again. A refusal with a status is not: that was an
 * answer. */
const useRetryWhenBack = (failure, retry) => {
  // A read that keeps failing by itself is not asked for ever.
  const triesRef = React.useRef(0);
  React.useEffect(() => {
    if (!failure) triesRef.current = 0;
    if (!failure || failure.status || typeof House === 'undefined' || !House.onBack) return undefined;
    return House.onBack(() => {
      if (triesRef.current >= 3) return;
      triesRef.current += 1;
      retry();
    });
  }, [failure, retry]);
};

/* ── Reads whose ANSWER depends on the credential ─────────────────────
 *
 * Most reads are allowed or refused, and the retry in the hooks below
 * recovers a refused one once a credential arrives. A few are allowed
 * EITHER way and answer differently by who asks:
 *   * Settings → Advanced (and the Models tab's active models, read
 *     from the same registry): the advanced section and the unmasked
 *     secrets come back only for a live admin Bearer. The cookie a
 *     reload keeps is view-only (CORE-6).
 *   * the timer reads: a reminder's words, and the whole fire ledger,
 *     only for a household credential (rules M1 and F1).
 * Such a read SUCCEEDS under the weaker credential, so "retry after a
 * 401" never ran for it: signing in left Advanced hidden until the panel
 * happened to remount (switching Settings tabs), and signing out left the
 * advanced values and unmasked secrets on screen.
 *
 * `refetchOnAuth: true` on useApiObject / useApiList opts a read into:
 *   * ONE re-read per credential change — sign-in, first-run setup,
 *     sign-out, pairing, unpairing, a rotated household token — keyed on
 *     Auth.credentialVersion and never on a notify that changed none (a
 *     modal opening or closing), so a refused re-read cannot loop. The
 *     re-read is quiet: nobody pressed anything, and the read that follows
 *     a sign-out must not answer it with a sign-in prompt.
 *   * the answer DROPPED at once when a credential went away (the Bearer,
 *     the cookie session, the household token) instead of when the re-read
 *     lands — a refused re-read would otherwise leave on screen what only
 *     the stronger credential was shown.
 *   * an answer to a request SENT under an older credential thrown away
 *     when it lands: the re-read under the current one owns the state.
 * Opt-in, not the default: a read that is merely allowed-or-refused gains
 * nothing from re-reading on every change. */
// What this browser holds right now, as far as a re-read cares.
const _credentialState = () => {
  try {
    if (typeof Auth === 'undefined') return null;
    return {
      version: Auth.credentialVersion,
      bearer: !!(Auth.isLoggedIn && Auth.isLoggedIn()),
      cookie: !!(Auth.status && Auth.status.authenticated),
      device: (Auth.deviceToken && Auth.deviceToken()) || null,
    };
  } catch { return null; }
};

// `reread` once per credential change; `drop` first when one went away.
// Every notify refreshes what "before" means (a status probe landing
// changes no credential but does say whether the cookie is good), and
// only a new credentialVersion re-reads.
const useRefetchOnCredential = (enabled, reread, drop) => {
  React.useEffect(() => {
    if (!enabled || typeof Auth === 'undefined' || !Auth.subscribe) return undefined;
    try {
      let was = _credentialState();
      return Auth.subscribe(() => {
        const now = _credentialState();
        if (!now) return;
        const before = was;
        was = now;
        if (before && now.version === before.version) return;
        const lost = !!before && ((before.bearer && !now.bearer) || (before.cookie && !now.cookie)
          || (!!before.device && !now.device));
        if (lost) drop();
        reread();
      });
    } catch { return undefined; }
  }, [enabled, reread, drop]);
};

// One-shot list fetch with refresh. `eventTypes` is a list of WS
// event types that should trigger a refetch (server doesn't always
// embed the full new payload, so a refetch is the safest move).
// `quiet: true` makes a refused read open no prompt (see apiGet).
// `refetchOnAuth: true` for a read whose answer depends on the
// credential (above).
const useApiList = (path, { eventTypes = [], pickItems = (x) => x, quiet = false,
                            refetchOnAuth = false } = {}) => {
  const [items, setItems] = React.useState([]);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState(null);

  // `quietRead`: THIS read opens no prompt even when the hook's do (the
  // re-read after a credential change).
  const load = React.useCallback(async (quietRead) => {
    // No path (a read made only for the admin, say): nothing is asked and
    // the list is empty, as useApiObject does.
    if (!path) {
      setItems([]);
      setError(null);
      setLoading(false);
      return;
    }
    const sentUnder = _credentialVersion();
    let data; let failed = null;
    try { data = await apiGet(path, { quiet: quiet || quietRead === true }); }
    catch (e) { failed = e; }
    // Sent under a credential this browser no longer holds: the re-read
    // under the current one owns the state (refetchOnAuth, above).
    if (refetchOnAuth && sentUnder !== _credentialVersion()) return;
    // Refused for the credential it carried, which a sign-in (or a
    // pairing) replaced while it was in flight. No prompt was opened for
    // it (_sendWithAuthRetry), so read again now, under the new one.
    if (failed && failed.staleCredential) { load(quietRead); return; }
    if (failed) {
      console.warn(`fetch ${path}:`, failed);
      setError(failed);
    } else {
      setItems(pickItems(data) || []);
      setError(null);
    }
    setLoading(false);
  }, [path, quiet, refetchOnAuth]);
  const refresh = React.useCallback(() => load(false), [load]);
  const reread = React.useCallback(() => load(true), [load]);
  const drop = React.useCallback(() => { setItems([]); setError(null); setLoading(true); }, []);

  React.useEffect(() => { refresh(); }, [refresh]);
  useRefetchOnCredential(refetchOnAuth, reread, drop);

  // Recover after login (or pairing). An admin-gated path 401s on first
  // mount (the token lives only in JS memory, so a page load always starts
  // unauthenticated), which pops the login modal via _maybeRequestLogin —
  // but nothing re-ran the request once the user authenticated, leaving
  // the panel stuck on a stale error against a now-valid session. Re-fetch
  // once per credential that arrives after the refusal
  // (useRetryAfterCredential): a 401 that persists while logged in is a
  // real failure (e.g. a web→core hop that forgets to forward
  // credentials), and retrying it on every Auth notify would be an
  // infinite login-modal loop rather than surfacing the bug.
  //
  // Not for a refetchOnAuth read: it re-reads on EVERY credential change
  // already, so this would read twice.
  useRetryAfterCredential(refetchOnAuth ? null : error, refresh);
  useRetryWhenBack(error, reread);

  React.useEffect(() => {
    if (!eventTypes || eventTypes.length === 0) return;
    return stateBus.subscribe((ev) => {
      if (eventTypes.includes(ev.type)) refresh();
    });
  }, [refresh, eventTypes.join(',')]);

  // `reread`: the same read, never opening a sign-in prompt (a background
  // poll must not prompt every few seconds on an expired credential).
  return { items, loading, error, refresh, reread, setItems };
};

// One-shot single-resource fetch (e.g. /api/config). Same shape as
// useApiList minus the array-ness — `data` instead of `items`.
// `quiet: true` makes a refused read open no prompt (see apiGet).
// `refetchOnAuth: true` for a read whose answer depends on the
// credential (above useApiList).
const useApiObject = (path, { eventTypes = [], quiet = false, refetchOnAuth = false } = {}) => {
  const [data, setData] = React.useState(null);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState(null);

  // `quietRead`: THIS read opens no prompt even when the hook's do (the
  // re-read after a credential change).
  const load = React.useCallback(async (quietRead) => {
    // Skip when path is null/empty (drawers fetch conditionally
    // and pass null when they're closed). Without this guard,
    // `apiGet(null)` would issue a request against the literal
    // string 'null'.
    if (!path) {
      setData(null);
      setLoading(false);
      return;
    }
    const sentUnder = _credentialVersion();
    let got; let failed = null;
    try { got = await apiGet(path, { quiet: quiet || quietRead === true }); }
    catch (e) { failed = e; }
    // Sent under a credential this browser no longer holds: the re-read
    // under the current one owns the state (refetchOnAuth, above useApiList).
    if (refetchOnAuth && sentUnder !== _credentialVersion()) return;
    // Refused for a credential replaced while it was in flight: read
    // again under the new one (as useApiList does).
    if (failed && failed.staleCredential) { load(quietRead); return; }
    if (failed) {
      console.warn(`fetch ${path}:`, failed);
      setError(failed);
    } else {
      setData(got);
      setError(null);
    }
    setLoading(false);
  }, [path, quiet, refetchOnAuth]);
  const refresh = React.useCallback(() => load(false), [load]);
  const reread = React.useCallback(() => load(true), [load]);
  const drop = React.useCallback(() => { setData(null); setError(null); setLoading(true); }, []);

  React.useEffect(() => { refresh(); }, [refresh]);
  useRefetchOnCredential(refetchOnAuth && !!path, reread, drop);

  // Recover after login (or pairing). An admin-gated path 401s on first
  // mount (the token lives only in JS memory, so a page load always starts
  // unauthenticated), which pops the login modal via _maybeRequestLogin —
  // but nothing re-ran the request once the user authenticated, leaving
  // the panel stuck on a stale error against a now-valid session. Re-fetch
  // once per credential that arrives after the refusal
  // (useRetryAfterCredential): a 401 that persists while logged in is a
  // real failure (e.g. a web→core hop that forgets to forward
  // credentials), and retrying it on every Auth notify would be an
  // infinite login-modal loop rather than surfacing the bug.
  //
  // Not for a refetchOnAuth read: it re-reads on EVERY credential change
  // already, so this would read twice.
  useRetryAfterCredential(refetchOnAuth ? null : error, refresh);
  useRetryWhenBack(error, reread);

  React.useEffect(() => {
    if (!eventTypes || eventTypes.length === 0) return;
    return stateBus.subscribe((ev) => {
      if (eventTypes.includes(ev.type)) refresh();
    });
  }, [refresh, eventTypes.join(',')]);

  return { data, loading, error, refresh };
};

/* ─── Load as you scroll ─────────────────────────────────────────────
 * Owner decision 2026-10-11: no files-like page (Music, Videos, Files,
 * Audiobooks, Podcasts) ever loads a whole list. Every one of those lists
 * speaks the server's one paging contract (web/backend/api/paging.py):
 * `limit` + an opaque keyset `cursor`, answered with `total`, `has_more`
 * and `next_cursor`. Sorting, filtering and search are the SERVER's, so
 * they cover the whole list; a page only ever holds what was scrolled to.
 *
 * usePagedList(basePath, opts) — `basePath` carries the filters and sort
 * (no limit / cursor). A new basePath (a filter, search or sort changed,
 * another folder) drops what was loaded and starts again at page one.
 *   items, total, hasMore, loading, error, extra (the latest answer, for
 *   per-list fields such as a folder's breadcrumb),
 *   loadMore()  — the next page (PagedListFooter calls it near the end),
 *   reload({fresh}) — re-read what is loaded, keeping the scroll position
 *                 (WS change events, after a mutation); `fresh` adds
 *                 refresh=true so a filesystem list re-walks,
 *   updateItem(key, patch) / removeItem(key) — in-place edits that need
 *                 no round trip.
 * Rows are keyed (`key`, default `id`): a row already loaded is never
 * appended twice, whatever the server sends. A response that lands after
 * the list was reset is dropped. */
const PAGED_DEFAULT_SIZE = 50;
const PAGED_SERVER_MAX = 200;
// A reload re-reads at most this many rows; past it the list starts over
// at page one (a person 1,000 rows deep is rare, and the cursor would be
// re-reading 5 pages on every change event).
const PAGED_RELOAD_CAP = 1000;

const pagedUrl = (basePath, limit, cursor, fresh) => {
  let u = basePath + (basePath.indexOf('?') >= 0 ? '&' : '?') + `limit=${limit}`;
  if (cursor) u += `&cursor=${encodeURIComponent(cursor)}`;
  if (fresh) u += '&refresh=true';
  return u;
};

const usePagedList = (basePath, { pageSize = PAGED_DEFAULT_SIZE, pick = (d) => d && d.items,
                                  key = (it) => it.id, eventTypes = [], quiet = false } = {}) => {
  const empty = { items: [], total: null, nextCursor: null, hasMore: false, loading: !!basePath,
                  error: null, extra: null };
  const [st, setSt] = React.useState(empty);
  const stRef = React.useRef(st);
  stRef.current = st;
  const gen = React.useRef(0);          // bumped by every reset / reload
  const busy = React.useRef(false);
  const pickRef = React.useRef(pick); pickRef.current = pick;
  const keyRef = React.useRef(key); keyRef.current = key;

  const merge = (base, got) => {
    const k = keyRef.current;
    const seen = new Set(base.map(k));
    const out = base.slice();
    for (const it of got || []) {
      const id = k(it);
      if (seen.has(id)) continue;
      seen.add(id);
      out.push(it);
    }
    return out;
  };

  const loadMore = React.useCallback(async () => {
    const s = stRef.current;
    if (!basePath || busy.current || !s.hasMore || !s.nextCursor) return;
    const mine = gen.current;
    busy.current = true;
    setSt((p) => ({ ...p, loading: true, error: null }));
    let data; let failed = null;
    try { data = await apiGet(pagedUrl(basePath, pageSize, s.nextCursor), { quiet }); }
    catch (e) { failed = e; }
    if (mine !== gen.current) return;   // reset meanwhile: its own load owns `busy`
    busy.current = false;
    if (failed) { setSt((p) => ({ ...p, loading: false, error: failed })); return; }
    setSt((p) => ({
      items: merge(p.items, pickRef.current(data)),
      total: data && typeof data.total === 'number' ? data.total : p.total,
      nextCursor: (data && data.next_cursor) || null,
      hasMore: !!(data && data.has_more),
      loading: false, error: null, extra: data,
    }));
  }, [basePath, pageSize, quiet]);

  // Page one (want = 0) or the loaded window again (want = rows loaded).
  const readFromTop = React.useCallback(async (want, { fresh = false, quietRead = false } = {}) => {
    if (!basePath) { setSt({ ...empty, loading: false }); return; }
    const mine = ++gen.current;
    busy.current = true;
    if (!want) setSt({ ...empty, loading: true });
    else setSt((p) => ({ ...p, loading: true, error: null }));
    let items = []; let last = null; let cursor = null;
    const target = Math.max(pageSize, Math.min(want || 0, PAGED_RELOAD_CAP));
    try {
      do {
        const lim = Math.min(PAGED_SERVER_MAX, Math.max(pageSize, target - items.length));
        // eslint-disable-next-line no-await-in-loop
        last = await apiGet(pagedUrl(basePath, lim, cursor, fresh && !cursor),
                            { quiet: quiet || quietRead });
        if (mine !== gen.current) return;
        items = merge(items, pickRef.current(last));
        cursor = last && last.has_more ? last.next_cursor : null;
      } while (cursor && items.length < target);
    } catch (e) {
      if (mine !== gen.current) return;
      busy.current = false;
      if (e && e.staleCredential) { readFromTop(want, { fresh, quietRead }); return; }
      console.warn(`fetch ${basePath}:`, e);
      setSt((p) => ({ ...p, items: want ? p.items : [], loading: false, error: e,
                      hasMore: want ? p.hasMore : false }));
      return;
    }
    busy.current = false;
    setSt({
      items, total: last && typeof last.total === 'number' ? last.total : items.length,
      nextCursor: cursor, hasMore: !!cursor, loading: false, error: null, extra: last,
    });
  }, [basePath, pageSize, quiet]);

  // A new list (filters, sort, folder): start over at page one.
  React.useEffect(() => { readFromTop(0); }, [readFromTop]);

  const reload = React.useCallback((opts = {}) => {
    const n = stRef.current.items.length;
    return readFromTop(n > PAGED_RELOAD_CAP ? 0 : n, opts);
  }, [readFromTop]);

  // The first page failed: retry it; a later page failed: retry that page.
  const retry = React.useCallback(() => {
    const s = stRef.current;
    if (s.items.length === 0) return readFromTop(0);
    return loadMore();
  }, [readFromTop, loadMore]);

  // Change events re-read the loaded window, debounced: an indexer sweep
  // fires many in a row.
  React.useEffect(() => {
    if (!eventTypes || eventTypes.length === 0) return undefined;
    let t = null;
    const off = stateBus.subscribe((ev) => {
      if (!eventTypes.includes(ev.type)) return;
      if (t) clearTimeout(t);
      t = setTimeout(() => { t = null; reload({ quietRead: true }); }, 400);
    });
    return () => { if (t) clearTimeout(t); off(); };
  }, [reload, eventTypes.join(',')]);

  // A read refused for want of a credential retries once one arrives.
  useRetryAfterCredential(st.error, retry);

  const updateItem = React.useCallback((id, patch) => setSt((p) => ({
    ...p,
    items: p.items.map((it) => (keyRef.current(it) === id
      ? (typeof patch === 'function' ? patch(it) : { ...it, ...patch }) : it)),
  })), []);
  const removeItem = React.useCallback((id) => setSt((p) => {
    const items = p.items.filter((it) => keyRef.current(it) !== id);
    const gone = p.items.length - items.length;
    return { ...p, items, total: typeof p.total === 'number' ? Math.max(0, p.total - gone) : p.total };
  }), []);

  return { ...st, loadMore, reload, retry, updateItem, removeItem, pageSize };
};

const fmtCount = (n) => (typeof n === 'number' ? n.toLocaleString() : '—');

/* The end of a paged list: an IntersectionObserver sentinel that asks for
 * the next page as it comes within ~600px of view (no scroll math), the
 * "showing N of M" line, a retry row when a page failed, and a plain
 * "load more" button for a browser without IntersectionObserver (and for
 * the keyboard). `noun` names the rows ("tracks", "videos"). */
const PagedListFooter = ({ list, noun = 'items', compact = false }) => {
  const ref = React.useRef(null);
  const visible = React.useRef(false);
  const canObserve = typeof IntersectionObserver !== 'undefined';
  const { items, total, hasMore, loading, error, loadMore, retry } = list;

  React.useEffect(() => {
    if (!canObserve || !ref.current) return undefined;
    const io = new IntersectionObserver((entries) => {
      visible.current = entries.some((e) => e.isIntersecting);
      if (visible.current) loadMore();
    }, { rootMargin: '600px 0px' });
    io.observe(ref.current);
    return () => io.disconnect();
  }, [loadMore, canObserve]);

  // A page that didn't fill the screen leaves the sentinel in view, and an
  // observer only speaks on a CHANGE: ask again after every load.
  React.useEffect(() => {
    if (visible.current && hasMore && !loading && !error) loadMore();
  }, [items.length, hasMore, loading, error, loadMore]);

  const shown = items.length;
  // React.createElement, not JSX: data.js is also evaluated as plain
  // JavaScript (domovoi/tests run it uncompiled), so it stays JSX-free.
  const h = React.createElement;
  if (!loading && !error && shown === 0) return h('div', { ref });
  return h('div', {
    ref, className: 'paged-footer', 'data-paged-footer': '',
    style: { display: 'flex', alignItems: 'center', justifyContent: 'center', gap: 10,
             flexWrap: 'wrap', padding: compact ? '10px 12px' : '14px 16px',
             fontSize: 11, color: 'var(--fg-muted)' },
  },
  h('span', { className: 'mono' },
    total != null ? `showing ${fmtCount(shown)} of ${fmtCount(total)} ${noun}`
                  : `${fmtCount(shown)} ${noun}`),
  loading ? h('span', null, 'loading…') : null,
  error && !loading
    ? h('span', { style: { display: 'inline-flex', alignItems: 'center', gap: 8, color: 'var(--fg)' } },
        shown === 0 ? `couldn't load ${noun}` : "couldn't load the next page",
        h(Button, { icon: 'rotate-ccw', onClick: () => retry() }, 'retry'))
    : null,
  !loading && !error && hasMore
    ? h(Button, { onClick: () => loadMore(), title: 'load the next page' }, 'load more')
    : null);
};

// Debounce any value. Tail-edge: returns the latest value after it
// stops changing for `delay` ms. Used to avoid refetching on every
// keystroke when a filter input drives a server-side query.
const useDebouncedValue = (value, delay = 250) => {
  const [debounced, setDebounced] = React.useState(value);
  React.useEffect(() => {
    const t = setTimeout(() => setDebounced(value), delay);
    return () => clearTimeout(t);
  }, [value, delay]);
  return debounced;
};

// Subscribe to specific WS event types and feed every event to a
// callback. Useful for streaming updates (now-playing tick, satellite
// presence) where we don't want to refetch on every event.
const useStateEvents = (eventTypes, onEvent) => {
  const cbRef = React.useRef(onEvent);
  cbRef.current = onEvent;
  React.useEffect(() => {
    return stateBus.subscribe((ev) => {
      if (!eventTypes || eventTypes.length === 0 || eventTypes.includes(ev.type)) {
        cbRef.current?.(ev);
      }
    });
  }, [eventTypes.join(',')]);
};

// A poster or thumbnail tile (/api/videos/poster, /api/images/thumb). The
// server never makes one while the page waits: a picture not made yet
// answers 204 (the <img> errors) and is queued, one at a time
// (web/backend/api/media_thumbs.py); `media_thumbs.ready` names it once it
// is saved, and a tile still waiting asks again. Returns
// { src, waiting, onError }: draw the placeholder while `waiting`.
const mediaThumbIdent = (url) => {
  try {
    const at = new URL(url, window.location.href);
    const q = at.searchParams;
    const face = /\/api\/faces\/face\/(\d+)\/thumb$/.exec(at.pathname);
    if (face) return ['face', '', face[1], ''].join('\n');
    const kind = /\/api\/videos\/poster\?/.test(url) ? 'poster' : 'thumb';
    return [kind, q.get('library_id') || '', q.get('path') || '',
            kind === 'thumb' ? (q.get('size') || 'm') : ''].join('\n');
  } catch { return null; }
};
const useMediaThumb = (url) => {
  const [tries, setTries] = React.useState(0);
  const [waiting, setWaiting] = React.useState(false);
  // An <img> error cannot say 204 (not made yet) from 401 (the media cookie
  // ran out on a page left idle), so the FIRST error renews the cookie
  // (MediaCookie.recover, shared and rate-limited) and asks once more; only
  // an error after that waits for media_thumbs.ready.
  const recovered = React.useRef(false);
  React.useEffect(() => { setTries(0); setWaiting(false); recovered.current = false; }, [url]);
  const ident = React.useMemo(() => (url ? mediaThumbIdent(url) : null), [url]);
  useStateEvents(['media_thumbs.ready'], (ev) => {
    if (!waiting || !ident) return;
    const items = (ev && ev.data && Array.isArray(ev.data.items)) ? ev.data.items : [];
    const hit = items.some((it) => it && [it.kind, it.library_id || '', it.path || '',
      it.kind === 'thumb' ? (it.size || 'm') : ''].join('\n') === ident);
    if (hit) { setWaiting(false); setTries((n) => n + 1); }
  });
  const src = url && tries ? `${url}${url.includes('?') ? '&' : '?'}r=${tries}` : url;
  const onError = () => {
    if (recovered.current) { setWaiting(true); return; }
    recovered.current = true;
    MediaCookie.recover().then((renewed) => {
      if (renewed) setTries((n) => n + 1); else setWaiting(true);
    });
  };
  return { src, waiting, onError };
};

// Sidebar count badges. Computed from the same lists each page uses;
// kept here so the App shell can render counts without each page
// having to lift state up. (No satellites count since 2026-10-11:
// Satellites is a Settings tab, and Settings has no badge — the tab's
// own first line counts the rooms.)
const useSidebarCounts = () => {
  const [counts, setCounts] = React.useState({
    music: null, people: null, calendar: null,
  });

  React.useEffect(() => {
    let cancelled = false;
    const refresh = async () => {
      const [music, people, cal] = await Promise.all([
        // Library endpoint returns {total, items}; ask for 1 item so the
        // network payload stays tiny — we only want the count.
        apiGet('/api/music/library?limit=1').catch(() => null),
        // People and the calendar are household reads (WEB-15):
        // quiet, because a count badge nobody asked for must not pop the
        // pair prompt on an unpaired browser — it just shows no count, and
        // a credential arriving re-reads (below).
        apiGet('/api/people', { quiet: true }).catch(() => null),
        apiGet('/api/calendar/events', { quiet: true }).catch(() => null),
        // Plugin pages declare their own sidebar badges in the plugin
        // manifest (usePluginBadges in components.jsx) — nothing
        // plugin-specific is fetched here.
      ]);
      if (cancelled) return;
      const lenOf = (x) => Array.isArray(x) ? x.length : (x?.total ?? x?.items?.length ?? null);
      setCounts({
        music: typeof music?.total === 'number' ? music.total : null,
        people: lenOf(people),
        calendar: lenOf(cal),
      });
    };
    refresh();
    // Only refetch on events that actually CHANGE counts. Earlier
    // version subscribed to `people.last_seen.changed` and
    // `satellites.presence.changed` too — but those don't add or
    // remove rows from their tables (`last_seen` is a timestamp
    // update; presence is online/offline flag, not row creation), and
    // they fire frequently enough during normal operation to flood
    // the network with 5× parallel sidebar GETs each time. The
    // events listed here are the ones whose underlying tables
    // actually gain/lose rows.
    const off = stateBus.subscribe((ev) => {
      if (
        ev.type === 'library.indexer.changed'
        || ev.type === 'calendar.events.changed'
      ) refresh();
    });
    // Pairing or signing in (or out) changes which of the counts this
    // browser may read; re-read once per credential change.
    let seenCredential = _credentialVersion();
    let offAuth = () => {};
    try {
      if (typeof Auth !== 'undefined' && Auth.subscribe) {
        offAuth = Auth.subscribe(() => {
          const now = _credentialVersion();
          if (now === seenCredential) return;
          seenCredential = now;
          refresh();
        });
      }
    } catch { /* auth.js absent — counts stay as read */ }
    return () => { cancelled = true; off(); offAuth(); };
  }, []);

  return counts;
};

// ─── Device identity ────────────────────────────────────────────────
// This browser's stable id + human name. The id is the SAME one spoken
// audio has always used for resume positions ('domovoi-client-id'), so a
// device is one device everywhere — renaming it in Settings relabels its
// room-queue entries, and an admin block on it covers both features.
//
// register() upserts the row, refreshes last_seen_at, and seeds the name
// ONLY if the row is new (the server COALESCEs), so this can run on every
// load without stomping a rename. It is a device-tier write nobody
// pressed, so it never prompts (`noPrompt`): a refused one just fails.
// boot() is how the shell calls it — only for a browser that can
// register, and again whenever a credential arrives.

const DeviceIdentity = (() => {
  const ID_KEY = 'domovoi-client-id';
  const NAME_KEY = 'domovoi-device-name';   // local echo, for instant render

  const unsaved = {};   // an id made before the house answered, per name
  const id = () => {
    let v = null;
    const k = _houseKey(ID_KEY);
    try { v = localStorage.getItem(k); } catch {}
    if (!v) {
      v = unsaved[k] || 'browser-' + Math.random().toString(36).slice(2, 12);
      unsaved[k] = v;
      if (!_houseHeld()) { try { localStorage.setItem(k, v); } catch {} }
    }
    return v;
  };

  /* A name a person will recognise in a queue, from what the browser will
   * actually tell us. Deliberately coarse: userAgent parsing is a losing
   * game, and this is only a SEED — the real answer is whatever the user
   * types in Settings. */
  const suggestedName = () => {
    const ua = (navigator.userAgent || '');
    const browser = /Edg\//.test(ua) ? 'Edge'
      : /OPR\//.test(ua) ? 'Opera'
      : /Firefox\//.test(ua) ? 'Firefox'
      : /Chrome\//.test(ua) ? 'Chrome'
      : /Safari\//.test(ua) ? 'Safari'
      : 'Browser';
    const os = /Windows/.test(ua) ? 'Windows'
      : /Android/.test(ua) ? 'Android'
      : /iPhone|iPad|iPod/.test(ua) ? 'iOS'
      : /Mac OS X/.test(ua) ? 'macOS'
      : /Linux/.test(ua) ? 'Linux'
      : null;
    return os ? `${browser} on ${os}` : browser;
  };

  const cachedName = () => {
    try { return localStorage.getItem(_houseKey(NAME_KEY)) || null; } catch { return null; }
  };
  const cacheName = (name) => {
    try {
      if (name) localStorage.setItem(_houseKey(NAME_KEY), name);
      else localStorage.removeItem(_houseKey(NAME_KEY));
    } catch {}
  };

  /* Shared screen (V014). An admin marks a device — the kitchen tablet —
   * as a shared screen in Settings → Phones & browsers, and every device row the
   * server returns carries `shared_screen`, this device's own registration
   * included. The last answer is echoed to localStorage so a reload paints
   * the shared view at once instead of flashing personal content while
   * register() is in flight. Presentational, not a boundary (V014). */
  const SHARED_KEY = 'domovoi-shared-screen';
  let lastShared = null;            // this session's answer, once there is one
  const sharedListeners = new Set();
  const cachedShared = () => {
    try {
      const v = localStorage.getItem(_houseKey(SHARED_KEY));
      return v === '1' ? true : v === '0' ? false : null;
    } catch { return null; }
  };
  /* Whose device this is ("this is me", People page): the person the
   * server says this browser is, {id, name}, or null. Every device row
   * carries it (owner_person_id / owner_person_name). Echoed to
   * localStorage like the shared-screen flag, so the player's "listening
   * as" starts from it at once on a reload. It decides whose the songs
   * played here are (POST /api/music/listens) and whether this browser
   * may clear a person's listening history without the admin password. */
  const OWNER_KEY = 'domovoi-device-owner';
  let lastOwner;                      // undefined until this session knows
  const ownerListeners = new Set();
  const cachedOwner = () => {
    try {
      const v = JSON.parse(localStorage.getItem(_houseKey(OWNER_KEY)) || 'null');
      return v && typeof v.id === 'number' ? v : null;
    } catch { return null; }
  };
  const owner = () => (lastOwner !== undefined ? lastOwner : cachedOwner());
  const rememberOwner = (row) => {
    if (!row || !('owner_person_id' in row)) return;
    const next = row.owner_person_id != null
      ? { id: Number(row.owner_person_id), name: row.owner_person_name || '',
          claimedAt: row.owner_claimed_at || null,
          // Whether this sign-in is confirmed (chats follow onto it);
          // absent on a house that doesn't say.
          chatsFollow: typeof row.chats_follow === 'boolean' ? row.chats_follow : undefined } : null;
    const before = owner();
    // The claim key comes once, in the answer to the claim that made it.
    // A device that is nobody's, or whose person changed without a new key
    // (an admin set it), holds none: the old one no longer works.
    if (row.claim_key) ClaimKey.set(row.claim_key);
    else if (!next || (before && before.id !== next.id)) ClaimKey.set(null);
    lastOwner = next;
    try { localStorage.setItem(_houseKey(OWNER_KEY), JSON.stringify(next)); } catch {}
    if ((before && before.id) !== (next && next.id) || (before && before.name) !== (next && next.name)
        || (before && before.chatsFollow) !== (next && next.chatsFollow)) {
      ownerListeners.forEach((fn) => { try { fn(next); } catch {} });
    }
  };
  // fn(owner) whenever whose this browser is changes. Returns the unsubscribe.
  const subscribeOwner = (fn) => { ownerListeners.add(fn); return () => ownerListeners.delete(fn); };

  const remember = (row) => {
    rememberOwner(row);
    if (!row || typeof row.shared_screen !== 'boolean') return row;
    const changed = row.shared_screen !== sharedScreen();
    lastShared = row.shared_screen;
    try { localStorage.setItem(_houseKey(SHARED_KEY), lastShared ? '1' : '0'); } catch {}
    if (changed) sharedListeners.forEach((fn) => { try { fn(lastShared); } catch {} });
    return row;
  };
  // true / false, or null while nothing is known yet (no answer this
  // session and none remembered) — a page that must not show personal
  // content on a shared screen treats null as "not yet".
  const sharedScreen = () => (lastShared != null ? lastShared : cachedShared());
  // fn(shared) whenever the answer changes (a refresh() after an admin
  // flipped it). Returns the unsubscribe.
  const subscribeShared = (fn) => { sharedListeners.add(fn); return () => sharedListeners.delete(fn); };

  let registered = null;   // in-flight / resolved registration promise
  let keyRetried = false;  // started over under a new id once (lost device key)

  /* The device key this browser needs a yes for (R7-CHAT-1, a first key
   * for a row with a person or chats; or a lost one): the registration's
   * `device_key_pending`, or null. ClaimApprovalHost shows the "ask"
   * notice from it. */
  let lastKeyPending = null;
  const keyPendingListeners = new Set();
  const rememberKeyPending = (row) => {
    if (!row || !('device_key_ok' in row)) return;
    const next = row.device_key_pending || null;
    // An ask still waiting: when it runs out, by this browser's own clock.
    const req = next && next.request;
    if (req && typeof req.expires_in === 'number') req.deadline = Date.now() + req.expires_in * 1000;
    // The time left alone is no news (a dismissed notice stays dismissed).
    const news = (v) => JSON.stringify(v, (k, x) => (k === 'expires_in' || k === 'deadline' ? undefined : x));
    const changed = news(next) !== news(lastKeyPending);
    lastKeyPending = next;
    if (changed) keyPendingListeners.forEach((fn) => { try { fn(next); } catch {} });
  };
  const keyPending = () => lastKeyPending;
  const subscribeKeyPending = (fn) => { keyPendingListeners.add(fn); return () => keyPendingListeners.delete(fn); };

  const register = () => {
    if (registered) return registered;
    registered = apiFetch('/api/devices/register', {
      method: 'POST',
      body: JSON.stringify({
        device_id: id(),
        name: suggestedName(),
        platform: 'browser',
        user_agent: (navigator.userAgent || '').slice(0, 400),
        // Private chats (1.5.0): the server keeps this browser's device key
        // in an HttpOnly cookie, so the browser always "keeps" it.
        want_device_key: true,
      }),
      // Nobody pressed anything: a refusal (an unpaired browser, a
      // household token rotated since this one was stored) must not open
      // the pair prompt on whatever page is showing.
      noPrompt: true,
    }).then((row) => {
      // Private chats (1.5.0): the server keeps this browser's device key in
      // an HttpOnly cookie, minted at its first registration. A row that has
      // a key this browser no longer presents (site data cleared, a cookie
      // lost) can't be this browser's any more: start over under a new id,
      // once. The old id's private chats stay, for the house's admins.
      // A server from 1.5.0 on says how to get a key back under the SAME id
      // instead (`device_key_pending`: ask the person's devices or an
      // admin, CLAIM-APPROVAL.md "Recovering a device"), so the browser
      // never starts over by itself there: a new id would leave its chats
      // behind.
      if (row && row.device_key_ok === false && !row.device_key && !row.device_key_pending && !keyRetried) {
        keyRetried = true;
        try { localStorage.removeItem(_houseKey(ID_KEY)); delete unsaved[_houseKey(ID_KEY)]; } catch {}
        registered = null;
        return register();
      }
      rememberKeyPending(row);
      if (row && row.name) cacheName(row.name);
      return remember(row);
    }).catch((e) => {
      // Never fatal: the dashboard works unnamed, queue entries just show
      // no "added by" tag. Retry on the next load.
      console.warn('device register failed:', e);
      registered = null;
      return null;
    });
    return registered;
  };

  // Ask the server again, past the once-per-load memo: how a page picks up
  // an admin's shared-screen change without a reload (on focus, say). Only
  // for a browser that can register — paired, signed in, or a box not yet
  // claimed. An unpaired browser's register would only be refused, so it
  // is not even sent.
  const canRegister = () => {
    try {
      if (typeof Auth === 'undefined') return true;
      return !!((Auth.isPaired && Auth.isPaired()) || (Auth.isLoggedIn && Auth.isLoggedIn())
        || (Auth.status && Auth.status.setup_complete === false));
    } catch { return false; }
  };
  const refresh = () => {
    if (!canRegister()) return Promise.resolve(null);
    registered = null;
    return register();
  };

  /* The shell's boot (index.html). Register once the server has said who
   * this browser is (Auth.status: is the box claimed yet?), and only when
   * it can: an unpaired, signed-out browser on a claimed box — a guest's
   * phone landing on Home — sends nothing at all. Then register again,
   * from whatever page the browser is on:
   *   * whenever a credential appears or changes (the pair prompt, a
   *     sign-in, the household token arriving through one) — how a freshly
   *     paired tablet learns it is a shared screen;
   *   * when the tab comes back (focus, or shown again), at most every 15 s;
   *   * every 2 minutes while the tab is visible — how a kitchen tablet
   *     that sits on one page and never loses focus learns an admin marked
   *     (or unmarked) it. Nothing pushes that change; the register is an
   *     upsert, so asking is cheap.
   * Once per page load. */
  const REFRESH_MS = 2 * 60 * 1000;
  const FOCUS_GAP_MS = 15 * 1000;
  let lastAsked = 0;
  const ask = () => { lastAsked = Date.now(); return refresh(); };
  const tabHidden = () => {
    try { return typeof document !== 'undefined' && !!document.hidden; } catch { return false; }
  };
  let booted = null;
  const boot = () => {
    if (booted) return booted;
    try {
      if (typeof Auth !== 'undefined' && Auth.subscribe) {
        let seen = Auth.credentialVersion;
        Auth.subscribe(() => {
          if (Auth.credentialVersion === seen) return;
          seen = Auth.credentialVersion;
          ask();
        });
      }
    } catch { /* auth.js absent */ }
    try {
      setInterval(() => { if (!tabHidden()) ask(); }, REFRESH_MS);
      const back = () => { if (!tabHidden() && Date.now() - lastAsked >= FOCUS_GAP_MS) ask(); };
      window.addEventListener('focus', back);
      if (typeof document !== 'undefined' && document.addEventListener) {
        document.addEventListener('visibilitychange', back);
      }
    } catch { /* no timers or events here (a test harness) */ }
    let statusKnown = Promise.resolve(null);
    try {
      if (typeof Auth !== 'undefined' && Auth.refreshStatus) statusKnown = Promise.resolve(Auth.refreshStatus());
    } catch { /* auth.js absent */ }
    booted = statusKnown.catch(() => null).then(() => ask());
    return booted;
  };

  const rename = async (name) => {
    const row = await apiPatch(`/api/devices/${encodeURIComponent(id())}`, { name });
    if (row && row.name) cacheName(row.name);
    return remember(row);
  };

  /* "This is me" (personId) or "not me" (null) for THIS browser. The
   * server's rules (web/backend/api/devices.py claim_refusal): a person
   * nobody has claimed, or releasing its own, is this browser's to do;
   * a person another device has claimed is an admin's, so that refusal
   * opens the sign-in prompt and is sent again once an admin is in. */
  /* `opts.noPrompt`: the caller answers a refusal itself (claim approval:
   * "claimed_elsewhere" offers "Ask Sam's devices" before the sign-in). */
  const setPerson = async (personId, opts) => {
    const noPrompt = !!(opts && opts.noPrompt);
    const row = await apiFetch(`/api/devices/${encodeURIComponent(id())}/person`, {
      method: 'PUT',
      body: JSON.stringify({ person_id: personId == null ? null : Number(personId) }),
      noPrompt,
    });
    return remember(row);
  };

  return { id, name: cachedName, suggestedName, register, refresh, rename, boot,
           canRegister, sharedScreen, subscribeShared, owner, subscribeOwner, setPerson,
           keyPending, subscribeKeyPending, remember };
})();

// ─── Time helpers (page-local NOW vs reference NOW) ─────────────────
// The skill's components.jsx exposes a frozen NOW for sample data.
// The wired pages need wall-clock NOW so relative times tick.
const liveNow = () => new Date();
const liveRelTime = (iso) => {
  if (!iso) return '—';
  const t = new Date(iso);
  const s = (liveNow() - t) / 1000;
  if (s < 30) return 'just now';
  if (s < 90) return '1m ago';
  if (s < 3600) return `${Math.round(s / 60)}m ago`;
  if (s < 86400) return `${Math.round(s / 3600)}h ago`;
  return `${Math.round(s / 86400)}d ago`;
};

/* ── A guest ────────────────────────────────────────────────────────────
 *
 * A GUEST is a browser holding no household credential — not paired, not
 * signed in, no cookie session — on a box that has finished setup: a
 * friend's phone on the Wi-Fi. Owner decision 2026-10-10: a guest may
 * change the queue of a room that is PLAYING and use its pause / resume /
 * skip / previous, but never clear or stop it. The server is the authority
 * (it re-checks everything); this only decides which buttons a page draws,
 * so a guest isn't shown a control whose only answer is a pairing prompt.
 * Unknown (status not fetched yet) is NOT a guest: the page draws what it
 * always drew. */
const isGuestViewer = () => {
  try {
    if (typeof Auth === 'undefined') return false;
    const st = Auth.status;
    if (!st || st.setup_complete === false || st.authenticated) return false;
    return !(Auth.isPaired && Auth.isPaired()) && !(Auth.isLoggedIn && Auth.isLoggedIn());
  } catch { return false; }
};

// isGuestViewer() that re-renders on every sign-in, pairing and status read.
const useGuestViewer = () => {
  const [, force] = React.useReducer((n) => n + 1, 0);
  React.useEffect(() => {
    if (typeof Auth === 'undefined') return undefined;
    try {
      const off = Auth.subscribe(force);
      if (!Auth.status && Auth.refreshStatus) Auth.refreshStatus();
      return off;
    } catch { return undefined; }
  }, []);
  return isGuestViewer();
};

/* ── "Show me this room's queue" ────────────────────────────────────────
 *
 * The queue buttons on a room's card (Music's now-playing cards, Home's
 * rooms) open Music's Room queue tab on THAT room and scroll it into view.
 * The router has no query string (index.html routes on the bare hash), so
 * the room rides here: openRoomQueue() leaves it and goes to #music/queue, and
 * the Music page takes it when it mounts — or, already showing, hears it. */
const RoomQueueIntent = (() => {
  let pending = null;
  const listeners = new Set();
  return {
    open(room) {
      pending = room;
      listeners.forEach((fn) => { try { fn(room); } catch {} });
    },
    // The room asked for, once (null when none is waiting).
    take() { const r = pending; pending = null; return r; },
    subscribe(fn) { listeners.add(fn); return () => listeners.delete(fn); },
  };
})();

const openRoomQueue = (room) => {
  RoomQueueIntent.open(room);
  try {
    // Straight to the Room queue tab's address; a Music page already on
    // screen hears the room above and opens the tab itself.
    // (data.js loads before components.jsx's routePage: the page is the
    // address's first segment.)
    const page = String(window.location.hash || '').replace(/^#/, '').split('/')[0].toLowerCase();
    if (page !== 'music') window.location.hash = 'music/queue';
  } catch { /* no location — a test harness */ }
};

// Expose to other Babel scripts (mirrors components.jsx's pattern).
Object.assign(window, {
  apiGet, apiPost, apiPatch, apiPut, apiDelete, deviceDownload,
  apiFetch, apiFetchRaw, apiUpload,
  apiHeaders, withDeviceToken, MediaCookie,
  stateBus, ServerStore, ServerRestart, DeviceIdentity, ClaimKey, apiErrorText, isAuthFailure,
  mutationErrorText, reportMutationFailure, deviceBlockReason, clipSentence,
  requirementsConflictText,
  useApiList, useApiObject, useStateEvents, useSidebarCounts,
  useMediaThumb,
  useDebouncedValue,
  liveNow, liveRelTime,
  isGuestViewer, useGuestViewer, RoomQueueIntent, openRoomQueue,
  PLUGIN_AI_OFF_EVENT,
});
