/* Admin auth wiring (design §7.2/§7.3, v1 lightweight model) + the
 * household device token (the device tier, 2026-09-22).
 *
 * The bearer token lives ONLY in JS memory — mutations send it as
 * `Authorization: Bearer` explicitly (data.js attaches it), while the
 * HttpOnly SameSite=Strict cookie the login endpoint sets lets plain
 * GET page loads render authenticated state after a reload.
 *
 * A reload forgets the token — but NOT within the reload window (owner
 * decision 2026-10-14: "refreshing should not lose admin on the same
 * machine, same session"). For ADMIN_RELOAD_WINDOW_MIN (default 60)
 * minutes after the password was entered in this browser, the status read
 * says so (`resume_in_sec`) and `resume()` asks POST /api/auth/resume for
 * the session's own token back: the HttpOnly cookie proves the browser,
 * the server checks the origin and the window. The shell's boot waits on
 * it (`ready()`, index.html), so a reload inside the window renders signed
 * in, with no prompt and no "view only" in between; a refused action
 * tries it before it opens the sign-in prompt (ensureLoggedIn /
 * requestLogin). The token goes back into memory ONLY, never into web
 * storage. The window counts from the sign-in, not from use.
 *
 * THE IDLE TIMEOUT (2026-11-16). The server ends a session an hour
 * (`idle_timeout_min`) after its last ADMIN ACTION — a change made as
 * admin. Polls, page loads and resumes never count, so a tab left open
 * overnight is no longer admin in the morning. Every auth answer says how
 * long is left (`idle_in_sec`); this tab counts that down on its own clock
 * and, when it runs out, asks the server once (GET /api/auth/status with
 * the Bearer): still live — another tab of this browser acted — and it
 * counts again; over, and the tab drops the token, says "Signed out after
 * 1 hour without admin activity" (signedOutNotice), and renders as signed
 * out. A request refused 401 for the Bearer asks the same question first
 * (data.js), so a read that lands after the hour drops the tab quietly
 * instead of popping the password prompt over the page. The reload window
 * counts from the last action too.
 *
 * Past the window a reloaded tab is VIEW-ONLY: `status.authenticated` (the
 * cookie) with no token, while the session itself lives. It renders; every change asks for the password
 * again, and the settings it reads come back with secrets masked and
 * without the advanced section (CORE-6). The Settings Admin card says so
 * and offers "sign in again", and the reads whose answer depends on the
 * credential re-read on every credentialVersion change (data.js
 * refetchOnAuth).
 *
 * The DEVICE TOKEN is different: it is the household's credential for
 * ordinary actions (queue edits, announcements, intents…), not a
 * person's, so it persists in localStorage — one entry per server this
 * dashboard has been pointed at — and rides along on every request as
 * `X-Device-Token`. A browser learns it in one of two ways: an admin
 * login fetches it (`GET /api/auth/device-token`) and stores it
 * silently, or a request refused for want of it pops the "pair this
 * browser" modal, where the household token (Settings → Phones & browsers on an
 * admin's dashboard) is pasted once. Nobody is cornered by that modal:
 * it also offers "sign in as an admin instead" (signInInstead) — the
 * first way, spelled as a button.
 *
 * `Auth` is a tiny global store: components.jsx's <AuthModalHost/>
 * subscribes and shows the login/setup modal whenever an API call
 * comes back 401/403 (data.js calls Auth.requestLogin()) and the pair
 * modal whenever the refusal names the device token
 * (Auth.requestPairing()).
 *
 * Loaded before data.js in index.html.
 */

/* Which house is this browser talking to? (two Domovois, one browser)
 *
 * Two houses can be one origin to a browser: `domovoi.local` on two
 * different networks, or the same router-given address. So what this browser
 * keeps per house is stored as `name#<house id>`, the id coming from the
 * open GET /api/house (domovoi/house_id.py), asked with no cookie and no
 * header BEFORE anything that names this person goes out.
 *
 * The pages that are the dashboard set `window.DomovoiAsksHouse`
 * (index.html, doc.html, sheet.html, display.html). Inside the phone apps
 * the page keeps the bare names: the app pins the house's identity itself.
 * An older house (no such route) keeps the bare names too.
 *
 * Values from before this (the bare names) move to a house's names only
 * once that house accepts the stored household token (or, when it refuses
 * it, knows this browser's device key: the same house, its token changed).
 * A house that does neither starts fresh ('refused') and the bare set is
 * left for its owner; once that house accepts a new token it is asked
 * again whether it knows this browser (rescue). The claim key, resume key
 * and guest screen key never go out under their bare names before a house
 * has shown it is theirs. Until the first answer nothing credentialed is sent.
 *
 * AN OPEN TAB. The id it first gets is the house this page was opened on.
 * It is asked again after offline, visibility, socket close and a failed
 * request, when the last answer is older than MAX_AGE_MS, and before every
 * write. Anything else answering (another id, or no id at all) holds every
 * send, closes the sockets and puts a card over the page; the card goes
 * when this house answers again. The page NEVER reloads itself into
 * whatever answers: only the person can ("Open what's here", asked twice).
 *
 * This stops mix-ups between honest houses. It is no defence against a
 * hostile house served at the same address: its own page script reads all of
 * this storage, and the browser sends it every cookie for the name.
 */
const House = (() => {
  const asks = (() => {
    try {
      return !!window.DomovoiAsksHouse
        && !(window.DomovoiAppBridge || window.DomovoiApp || window.DomovoiSheetHost);
    } catch { return false; }
  })();
  const SHAPE = /^[0-9a-f]{32}$/;
  const TOKEN = 'domovoi-device-token';
  const REFUSED = 'domovoi-device-token-refused';
  // Kept per server picked in the switcher (`name@server`), then per house.
  const PER_SERVER = [TOKEN, REFUSED, 'domovoi-device-token-wait', 'domovoi-resume-key',
    'domovoi-claim-key', 'domovoi-who-snooze', 'domovoi-welcome-dismissed', 'domovoi-connect-dismissed'];
  // Kept once per browser before 1.6.2; per house now.
  const GLOBAL = ['domovoi-client-id', 'domovoi-device-name', 'domovoi-device-owner',
    'domovoi-shared-screen', 'domovoi-listener-person', 'domovoi-player-recent',
    'domovoi-listen-outbox', 'domovoi-offline-meta', 'domovoi-held-announcements',
    'domovoi-timer-fire-seen', 'domovoi-timer-fire-dismissed', 'domovoi-guest-wifi-screen',
    'domovoi-guest-wifi-screen-id'];
  // Old values whose presence means "something from before is here".
  const IDENTITY = ['domovoi-client-id', 'domovoi-device-owner', 'domovoi-device-name',
    'domovoi-shared-screen', 'domovoi-listener-person', 'domovoi-listen-outbox',
    'domovoi-guest-wifi-screen'];
  // Never read by their bare name once a house has an id: they move first.
  const SECRETS = ['domovoi-claim-key', 'domovoi-resume-key', 'domovoi-guest-wifi-screen'];
  // Never taken through the server switcher to another house: the page
  // house's guest screen permission and the listens not yet sent to it.
  const STAYS_HOME = ['domovoi-guest-wifi-screen', 'domovoi-guest-wifi-screen-id',
    'domovoi-listen-outbox'];
  const PROBE_TIMEOUT_MS = 8000;
  const MAX_AGE_MS = 10 * 1000;       // an answer older than this is asked again
  const BEAT_MS = 8000;               // ... by itself while the tab is in view

  const get = (k) => { try { return localStorage.getItem(k); } catch { return null; } };
  const set = (k, v) => { try { localStorage.setItem(k, v); return true; } catch { return false; } };
  const drop = (k) => { try { localStorage.removeItem(k); } catch { /* private window */ } };
  // A page that asks keeps the server it loaded with: another tab picking a
  // different one must not move this tab's question away from its sends.
  const loadedServer = asks ? get('domovoi-server') || '' : null;
  const base = () => (loadedServer !== null ? loadedServer : get('domovoi-server') || '');
  const suffixed = (name) => (base() ? `${name}@${base()}` : name);

  let phase = asks ? 'unasked' : 'older';   // 'unasked' | 'known' | 'older'
  let id = null;
  let stale = false;       // ask again before the next send
  let staleSeq = 0;        // ... and how often that was said
  let opening = false;     // the person chose "Open what's here": send nothing
  let foreign = false;     // something else answers: send nothing, show the card
  let confirmedAt = 0;     // when this house last said its id
  const stateListeners = [];
  const sockets = new Set();
  const tags = {};         // cache tags, when storage can't keep them
  const busy = [];         // "still in use in the background" (keepAsking)
  const backListeners = new Set();   // told when the house is heard again (onBack)
  let missed = false;      // something was held since it was last heard
  let inflight = null;
  let readyPromise = null;
  let retryTimer = null;
  let retryMs = 2000;
  const settleListeners = [];

  const lastKey = () => suffixed('domovoi-house-last');
  // 'adopted' | 'own' | 'refused' (set aside; rescue may still move it) |
  // 'pending' (set aside undecided: asked again at the next load).
  const markerKey = (h) => `${suffixed('domovoi-house')}#${h}`;
  // The id whose names are read and written now. Before the first answer,
  // the last one heard from this server: reading storage sends nothing.
  const current = () => {
    if (phase === 'known') return id;
    if (phase === 'unasked') { const h = get(lastKey()); return h && SHAPE.test(h) ? h : null; }
    return null;
  };
  // The browser id left under its bare name for tabs still running the
  // dashboard from before (move) is not something that still has to move.
  const leftForOldTabs = (n) => n === 'domovoi-client-id' && get(n) === get('domovoi-house-shim');
  const hasOld = () => [TOKEN, 'domovoi-resume-key', 'domovoi-claim-key'].some((n) => get(suffixed(n)) !== null)
    || IDENTITY.some((n) => get(n) !== null && !leftForOldTabs(n));

  // `name` (with its @server when it has one) as this house's.
  const key = (name) => {
    const h = current();
    if (!h) return name;
    if (get(markerKey(h))) return `${name}#${h}`;
    // Not decided yet: the bare names, but never for a secret.
    if (hasOld()) return SECRETS.some((s) => name === s || name.startsWith(`${s}@`)) ? `${name}#${h}` : name;
    set(markerKey(h), 'own');
    return `${name}#${h}`;
  };

  // ── Moving the old values to a house that has shown it is theirs ────
  const transfer = (from, to, remove, overwrite) => {
    const v = get(from);
    if (v === null || (!overwrite && get(to) !== null)) return true;
    if (!set(to, v)) {
      if (!remove) return false;
      drop(from);
      if (!set(to, v)) { set(from, v); return false; }
      return true;
    }
    if (remove) drop(from);
    return true;
  };
  const otherServerTokens = () => {
    try {
      for (let i = 0; i < localStorage.length; i += 1) {
        const k = localStorage.key(i);
        if (k && k.startsWith(`${TOKEN}@`) && k.indexOf('#') === -1) return true;
      }
    } catch { /* no listing: nothing to keep a copy for */ }
    return false;
  };
  // `overwrite`: the old values replace what was made at this house meanwhile.
  const move = (h, overwrite) => {
    // Through the server switcher, the once-per-browser values are the
    // page's own house's too: copied, not taken. And before the page's own
    // house takes them, a copy is kept for a switcher server not asked yet.
    const viaSwitcher = !!base();
    if (!viaSwitcher && otherServerTokens()) {
      GLOBAL.filter((n) => !STAYS_HOME.includes(n)).forEach((n) => transfer(n, `${n}#legacy`, false));
    }
    const token = suffixed(TOKEN);
    if (!transfer(token, `${token}#${h}`, true, overwrite)) return;   // no room: stay as before
    // (A resume key already there is the sign-in just made: it stays.)
    PER_SERVER.forEach((n) => {
      const k = suffixed(n);
      transfer(k, `${k}#${h}`, true, overwrite && n !== 'domovoi-resume-key');
    });
    GLOBAL.forEach((n) => {
      if (viaSwitcher && STAYS_HOME.includes(n)) return;
      transfer(n, `${n}#${h}`, !viaSwitcher, overwrite);
      if (viaSwitcher) transfer(`${n}#legacy`, `${n}#${h}`, false);
    });
    // A tab still running the old dashboard reads the bare id. Without one
    // it makes a new id and, signed in as admin, registers it: this
    // browser's device key is then replaced. Leave it the same id.
    const mine = !viaSwitcher && get(`domovoi-client-id#${h}`);
    if (mine && set('domovoi-client-id', mine)) set('domovoi-house-shim', mine);
    set(markerKey(h), 'adopted');
  };

  // Every question has a time limit.
  const timed = async (url, opts) => {
    const stop = typeof AbortController !== 'undefined' ? new AbortController() : null;
    const timer = stop ? setTimeout(() => stop.abort(), PROBE_TIMEOUT_MS) : null;
    try {
      // Never followed: these carry a token or a cookie.
      const r = await fetch(url, { ...opts, cache: 'no-store', redirect: 'manual', ...(stop ? { signal: stop.signal } : {}) });
      if (r.type === 'opaqueredirect') throw new TypeError('redirected');
      return r;
    }
    finally { if (timer) clearTimeout(timer); }
  };

  // Does this house take the old token? One read carrying it alone.
  const tryToken = async (token) => {
    try {
      const st = await timed(`${base()}/api/auth/status`, { credentials: 'omit' });
      // Whether the house is claimed must be known before its yes counts.
      if (!st.ok) return st.status === 503 ? 'none' : 'later';
      // An unclaimed (or --reset-admin) house takes any token: that proves
      // nothing, and refuses nothing.
      const s = await st.json();
      if (s && s.setup_complete === false) return 'unclaimed';
      const r = await timed(`${base()}/api/satellites`, {
        credentials: 'omit', headers: { 'X-Device-Token': token },
      });
      if (r.ok || r.status === 404) return 'accepted';
      if (r.status === 429) {
        // Told to wait: the token stays home until then.
        set(suffixed('domovoi-device-token-wait'), String(Date.now() + 60000));
        return 'later';
      }
      // The house is there but can't say: decide another day.
      if (r.status >= 500 && r.status !== 503) return 'later';
      const text = await r.text().catch(() => '');
      if ((r.status === 401 || r.status === 403) && /x-device-token|"outside_home"/i.test(text)) return 'refused';
    } catch { /* no answer */ }
    return 'none';
  };
  // Is this the house that knows this browser? By its device key cookie
  // (which the page load already sent here) or, with a token the house
  // takes, by the browser id it kept before.
  const knowsMe = async (token) => {
    try {
      const id0 = token ? get('domovoi-client-id') : null;
      const r = await timed(`${base()}/api/house`, {
        credentials: 'include',
        ...(id0 ? { headers: { 'X-Device-Token': token, 'X-Domovoi-Device-Id': id0 } } : {}),
      });
      if (!r.ok) return null;
      const j = await r.json();
      return !!(j && j.known_browser);
    } catch { return null; }
  };
  // Resolves false when the house did not answer enough to decide.
  const adopt = async (h) => {
    const mark = get(markerKey(h));
    if (mark === 'refused' || mark === 'pending') {
      const held = get(`${suffixed(TOKEN)}#${h}`);
      const old = get(suffixed(TOKEN));
      if (held) await rescue(h, held);
      else if (mark === 'pending' && old) {
        // Only the old token now: a device key may have been made here since.
        const verdict = await tryToken(old);
        if (verdict === 'accepted') move(h, true);
        else if (verdict === 'refused') set(markerKey(h), 'refused');
      }
      return true;
    }
    if (mark) return true;
    if (!hasOld()) { set(markerKey(h), 'own'); return true; }
    const token = get(suffixed(TOKEN));
    if (!token) return true;                       // unpaired: decided at pairing
    const verdict = get(suffixed(REFUSED)) === token ? 'refused' : await tryToken(token);
    if (verdict === 'none') return false;
    if (get(markerKey(h))) return true;            // another tab settled it meanwhile
    if (verdict === 'accepted') move(h);
    else if (verdict === 'refused' || verdict === 'unclaimed') {
      const known = await knowsMe(null);
      if (known === null) return false;
      if (get(markerKey(h))) return true;
      // Only a real refusal is recorded against the token.
      if (known) { if (verdict === 'refused') set(suffixed(REFUSED), token); move(h); }
      else set(markerKey(h), verdict === 'refused' ? 'refused' : 'pending');
    }
    return true;                                   // 'later': decided another day
  };
  // This house accepted `token` (a pairing, a sign-in) and the old values
  // were not moved to it. Only the old token itself moves them now. The
  // device key cookie was asked about at the refusal (adopt); by now this
  // house may have made the key it would be shown. The browser id proves
  // much less (before 1.6.2 every house at an address saw the same one), so
  // it only brings back the id and the name: no key of any kind, and the
  // old set stays where it is.
  const rescue = async (h, token) => {
    const mark = get(markerKey(h));
    if (mark === 'adopted' || mark === 'own' || !hasOld()) return;
    if (token === get(suffixed(TOKEN))) { move(h, true); return; }
    const byId = await knowsMe(token);
    // No answer: the new token goes under this house's name, so it never
    // overwrites the old one, and the next load asks again.
    if (byId === null) { if (!mark) set(markerKey(h), 'pending'); return; }
    if (byId) {
      ['domovoi-client-id', 'domovoi-device-name'].forEach((n) => {
        const v = get(n);
        if (v !== null) set(`${n}#${h}`, v);
      });
    }
    set(markerKey(h), 'own');
  };

  // ── Asking ──────────────────────────────────────────────────────────
  const ask = async () => {
    const stop = typeof AbortController !== 'undefined' ? new AbortController() : null;
    const timer = stop ? setTimeout(() => stop.abort(), PROBE_TIMEOUT_MS) : null;
    try {
      const r = await fetch(`${base()}/api/house`, {
        credentials: 'omit', cache: 'no-store', redirect: 'manual', ...(stop ? { signal: stop.signal } : {}),
      });
      // Sent elsewhere (a proxy's or a network's sign-in page): not followed,
      // and said so, since nothing is sent until it stops.
      if (r.type === 'opaqueredirect') return { redirected: true };
      // No such route (an older house), or something in front that wants a
      // sign-in of its own: as before 1.6.2.
      if (r.status === 404 || r.status === 405 || r.status === 401 || r.status === 403) return { older: true };
      if (!r.ok) return null;
      const j = await r.json();
      if (j && typeof j.house_id === 'string' && SHAPE.test(j.house_id)) return { id: j.house_id };
      return j && typeof j === 'object' && j.house_id === undefined ? { older: true } : null;
    } catch { return null; }
    finally { if (timer) clearTimeout(timer); }
  };

  const retryLater = () => {
    if (retryTimer) return;
    try {
      retryTimer = setTimeout(() => {
        retryTimer = null;
        probe();
      }, retryMs);
      if (retryTimer && typeof retryTimer.unref === 'function') retryTimer.unref();
    } catch { retryTimer = null; }
    retryMs = Math.min(retryMs * 2, foreign ? 5000 : 15000);
  };

  // ── The card (plain DOM: the room display has no components.jsx) ────
  let card = null;
  let cardKind = null;     // 'other' (another answerer) | 'turned' (redirected)
  let stilled = [];
  const el = (tag, style, text) => {
    const node = document.createElement(tag);
    node.style.cssText = style;
    if (text) node.textContent = text;
    return node;
  };
  // The page's own keyboard shortcuts stay quiet under the card.
  const keys = (e) => { if (card) e.stopPropagation(); };
  const hideCard = () => {
    if (!card) return;
    window.removeEventListener('keydown', keys, true);
    stilled.forEach((n) => { n.inert = false; });
    stilled = [];
    card.remove();
    card = null;
  };
  const showCard = (kind = 'other') => {
    if (typeof document === 'undefined' || !document.body || !document.createElement) return;
    if (card && cardKind === kind) return;
    hideCard();
    cardKind = kind;
    const turned = kind === 'turned';
    const title = turned ? 'This page can\u2019t tell which house this is'
      : 'This isn\u2019t the house this page was opened on';
    card = el('div', 'position:fixed;inset:0;z-index:2147483647;display:flex;align-items:center;'
      + 'justify-content:center;padding:20px;overflow:auto;background:var(--canvas,#fff);color:var(--fg,#111)');
    card.id = 'house-hold';
    card.setAttribute('role', 'alertdialog');
    card.setAttribute('aria-label', title);
    const box = el('div', 'max-width:460px;font:15px/1.5 system-ui,sans-serif');
    box.appendChild(el('h2', 'font-size:19px;margin:0 0 10px', title));
    if (!turned) {
      box.appendChild(el('p', 'margin:0 0 10px', 'Something else is answering at this address, so this '
        + 'page has stopped sending. If you changed Wi-Fi, it carries on by itself when you\u2019re back. '
        + 'What you typed is still on this page.'));
      box.appendChild(el('p', 'margin:0 0 10px', 'If your house was just set up again from scratch, or put '
        + 'back to an older version of Domovoi, this stays. If that is so and you\u2019re on your home network, '
        + 'open what\u2019s here.'));
    } else {
      box.appendChild(el('p', 'margin:0 0 10px', 'The address it asks first, /api/house, is being sent '
        + 'on to another page, so this page has stopped sending. What you typed is still on this page.'));
      box.appendChild(el('p', 'margin:0 0 10px', 'This is usually a sign-in page in front of Domovoi: a '
        + 'Wi-Fi network\u2019s, or a reverse proxy\u2019s. If the proxy is yours, let /api/house through '
        + 'without its sign-in.'));
    }
    const row = el('div', 'display:flex;flex-wrap:wrap;gap:8px;margin-top:14px');
    const button = (label, onClick) => {
      const b = el('button', 'font:inherit;padding:8px 14px;border-radius:8px;cursor:pointer;'
        + 'border:1px solid currentColor;background:transparent;color:inherit', label);
      b.type = 'button';
      b.addEventListener('click', onClick);
      row.appendChild(b);
      return b;
    };
    const sure = el('p', 'margin:12px 0 0;display:none', 'Only do this on a Wi-Fi you trust. What is here '
      + 'can read the sign-ins this browser has saved for every Domovoi at this address, and what you '
      + 'typed on this page is lost.');
    button('Check again', () => { probe(); });
    // Nothing to open where no house has answered.
    if (!turned) {
      const first = button('Open what\u2019s here', () => {
        first.style.display = 'none';
        second.style.display = '';
        sure.style.display = '';
      });
      const second = button('Yes, open it', () => {
        opening = true;      // nothing goes out as the page leaves
        try { window.location.reload(); } catch { /* no page */ }
      });
      second.style.display = 'none';
    }
    box.appendChild(row);
    if (!turned) box.appendChild(sure);
    card.appendChild(box);
    // The page underneath keeps what was typed but takes no more.
    stilled = Array.from(document.body.children || []).filter((n) => !n.inert);
    stilled.forEach((n) => { n.inert = true; });
    document.body.appendChild(card);
    window.addEventListener('keydown', keys, true);
    // A full-screen video would cover the card.
    try { if (document.fullscreenElement) document.exitFullscreen(); } catch { /* */ }
  };

  const tell = () => stateListeners.forEach((fn) => { try { fn(foreign); } catch { /* one listener */ } });
  const setForeign = (on) => {
    if (on === foreign) return;
    foreign = on;
    if (on) {
      retryMs = 2000;
      sockets.forEach((ws) => { try { ws.close(); } catch { /* closing already */ } });
      showCard();
    } else {
      hideCard();
    }
    tell();
    // Back again: what was refused meanwhile is read again.
    if (!on) settleListeners.forEach((fn) => { try { fn(); } catch { /* one listener */ } });
  };

  const probe = () => {
    if (inflight) return inflight;
    inflight = (async () => {
      const seq = staleSeq;
      let answer = await ask();
      const turned = !!(answer && answer.redirected);
      if (turned) answer = null;
      if (phase === 'unasked') {
        let settled = false;
        if (answer && answer.older) { phase = 'older'; settled = true; }
        else if (answer) {
          let decided = false;
          try { decided = await adopt(answer.id); } catch { /* ask again */ }
          if (decided) { id = answer.id; phase = 'known'; set(lastKey(), id); settled = true; }
        }
        if (!settled) retryLater();
        else {
          confirmedAt = Date.now();
          settleListeners.forEach((fn) => { try { fn(); } catch { /* one listener */ } });
        }
      } else if (answer) {
        // Any other id, or none at all, is not this page's house.
        const same = phase === 'known' ? answer.id === id : !!answer.older;
        if (seq === staleSeq) stale = false;       // said again meanwhile: ask again
        if (same) confirmedAt = Date.now();
        setForeign(!same);
        if (foreign) retryLater();
      } else {
        stale = true;                              // can't reach the house: hold
        if (foreign) retryLater();
      }
      // The other house's card outranks this one.
      if (!foreign) {
        if (turned) showCard('turned');
        else if (answer) hideCard();
      }
      inflight = null;
      // Heard again after holding (the card, or no answer): what could not
      // be sent or read meanwhile is tried again.
      if (!answer || foreign || phase === 'unasked') missed = true;
      // (Only where the house has an id: elsewhere any answer looks alike.)
      else if (missed && !stale && phase === 'known') {
        missed = false;
        backListeners.forEach((fn) => { try { fn(); } catch { /* one listener */ } });
      }
    })();
    return inflight;
  };

  const blocked = () => asks && (phase === 'unasked' || stale || foreign || opening);
  const aged = () => asks && phase !== 'unasked' && Date.now() - confirmedAt > MAX_AGE_MS;
  // May something go out this instant, without asking?
  const safe = () => !blocked() && !aged();
  // Must the house be asked before this send? (Always before a write.)
  const needs = (writes) => asks && (!!writes || !safe());
  // Resolves true once it may go out. A send made ready for one house is
  // not sent to another that turns out to answer.
  const check = (writes) => {
    if (!needs(writes)) return Promise.resolve(true);
    if (opening) return Promise.resolve(false);    // the page is leaving
    const assumed = current();
    return probe()
      .then(() => (stale && !foreign && phase !== 'unasked' ? probe() : null))
      .then(() => !blocked() && (assumed === null || current() === assumed));
  };

  // For the page's plain scripts (index.html's version check).
  if (asks) window.DomovoiHouseSafe = safe;

  // Every socket this page opens (the state socket, co-editing, the support
  // terminal, plugins') goes through here: none opens while held, and all
  // are closed when something else answers.
  if (asks) {
    try {
      const Native = globalThis.WebSocket;
      if (typeof Native === 'function') {
        const Guarded = function WebSocket(url, protocols) {
          if (!safe()) {
            const refused = new Native(url);        // no token offered, and
            try { refused.close(); } catch { /* */ } // closed before it opens
            check(false);
            return refused;
          }
          const ws = protocols === undefined ? new Native(url) : new Native(url, protocols);
          sockets.add(ws);
          try { ws.addEventListener('close', () => sockets.delete(ws)); } catch { /* a stub */ }
          return ws;
        };
        Guarded.prototype = Native.prototype;
        Object.assign(Guarded, { CONNECTING: 0, OPEN: 1, CLOSING: 2, CLOSED: 3 });
        globalThis.WebSocket = Guarded;
      }
    } catch { /* no sockets here */ }
    try {
      const beat = setInterval(() => {
        if (phase !== 'unasked' && !opening
            && (typeof document === 'undefined' || document.visibilityState !== 'hidden'
              || busy.some((fn) => { try { return fn(); } catch { return false; } }))) probe();
      }, BEAT_MS);
      if (beat && typeof beat.unref === 'function') beat.unref();
    } catch { /* no timers: sends still ask by age */ }
  }

  if (asks) {
    try {
      const again = () => { if (phase !== 'unasked') { stale = true; staleSeq += 1; } };
      const back = () => { again(); probe(); };
      window.addEventListener('offline', again);
      window.addEventListener('online', back);
      document.addEventListener('visibilitychange', () => {
        if (document.visibilityState === 'visible') back();
      });
    } catch { /* no events */ }
  }

  return {
    key,
    suffixed,
    server: base,
    check,
    needs,
    safe,
    blocked,
    // Nothing naming this person may be put on a request.
    hold: () => blocked(),
    // Not known yet, or something else answering.
    away: () => asks && (phase === 'unasked' || foreign || opening),
    foreign: () => foreign,
    onState(fn) { stateListeners.push(fn); },
    // `fn()` once the house is heard again after a hold. Returns the undo.
    onBack(fn) {
      backListeners.add(fn);
      return () => { backListeners.delete(fn); };
    },
    // `fn()` true: ask by itself even while the tab is out of view.
    keepAsking(fn) { busy.push(fn); },
    // A random tag of this browser's own for a house it started fresh, to
    // cache its audio apart. Never the house id: it goes out in addresses.
    cacheTag() {
      const h = current();
      const mark = h ? get(markerKey(h)) : null;
      if (!mark || mark === 'adopted') return null;
      const at = `domovoi-cache-tag#${h}`;
      let tag = get(at) || tags[at];
      if (!tag || !/^[0-9a-f]{16}$/.test(tag)) {
        tag = '';
        while (tag.length < 16) tag += Math.floor(Math.random() * 16).toString(16);
        tags[at] = tag;
        set(at, tag);
      }
      return tag;
    },
    // Resolves after the first answer, or the first silence.
    ready() {
      if (!asks) return Promise.resolve();
      if (!readyPromise) readyPromise = probe();
      return readyPromise;
    },
    // A send that got no answer (or a socket that closed): asked again, and
    // what was not sent or read is tried again once the house is heard.
    markStale() { if (asks && phase !== 'unasked') { stale = true; staleSeq += 1; missed = true; } },
    // This house accepted `token`: see rescue.
    accepted(token) {
      return asks && phase === 'known' ? rescue(id, token).catch(() => {}) : Promise.resolve();
    },
    onSettle(fn) { settleListeners.push(fn); },
    // This browser holds another house's pairing for this address. (A bare
    // token this house refused is not proof of another house.)
    otherRemembered() {
      const h = current();
      if (!h) return false;
      const t = suffixed(TOKEN);
      try {
        for (let i = 0; i < localStorage.length; i += 1) {
          const k = localStorage.key(i);
          if (k && k.startsWith(`${t}#`) && k !== `${t}#${h}`) return true;
        }
      } catch { /* no listing */ }
      return false;
    },
  };
})();

// A request that waits until this house has answered (asked again before a
// write), and fails like an unreachable server otherwise. No extra tick
// when nothing has to be asked.
const houseGated = (send, writes) => (House.needs(writes)
  ? House.check(writes).then((ok) => {
    if (!ok) throw new TypeError('Failed to fetch');
    return send();
  })
  : send());

const Auth = (() => {
  let token = null;              // in-memory bearer (never persisted)
  let modalOpen = false;
  // Which opening of the login modal this is. <AuthModalHost/> keys the
  // modal on it, so every opening is a fresh form — a prompt that comes
  // back never shows the password or the error of the one before it.
  let modalSeq = 0;
  let pairModalOpen = false;
  // The server said this browser is outside the home network and not yet
  // signed in or paired: the pair prompt says so, and opens once by itself.
  // Cleared by an answer that shows otherwise; the opening is not repeated.
  let outsideHome = false;
  let outsideAsked = false;
  // Why the login modal is up, when it is not the usual "an admin action
  // needs you": 'sign-out' (logout, below). The modal says so.
  let loginReason = null;
  // null = not yet probed; {setup_complete, authenticated} afterwards.
  let status = null;
  // Bumped whenever a credential appears or goes away (login, setup,
  // logout, pair, unpair, resume) so a hook that errored can tell
  // "something changed since my 401" from "the modal merely opened".
  let credentialVersion = 0;
  // The reload window (owner decision 2026-10-14). `resumeEndsAt`: when
  // this browser's session stops being resumable, on THIS browser's clock
  // (Date.now() + the server's `resume_in_sec`, never its wall-clock
  // `resume_until`: a device whose clock is off would otherwise ask, or
  // say, the wrong thing); null = not resumable. `windowMin`: the window's
  // length as the server last said it (null = never said: an older server).
  let resumeEndsAt = null;
  let windowMin = null;
  let resuming = null;       // the one POST /api/auth/resume in flight
  // The idle timeout. `idleMin`: its length as the server last said it
  // (null = an older server). `idleEndsAt`: when THIS tab's token signs
  // out with no further admin action, on this browser's clock (Date.now()
  // + the server's `idle_in_sec`); a lower bound — an action in another
  // tab only ever moves it later, which the check finds out. `idleTimer`:
  // the one check scheduled for then. `signedOutReason`: why the token
  // went ('idle' | 'ended'), until a sign-in, a resume or a dismissal.
  let idleMin = null;
  let idleEndsAt = null;
  let idleTimer = null;
  let idleCheck = null;       // the one Bearer status read in flight
  let idleCheckedAt = 0;      // when one last found the session live
  let writeNoteTimer = null;  // noteAdminWrite's debounce
  let signedOutReason = null;
  // The server refused a resume on this page (the window closed early, the
  // session ended, or this origin is not the page's own — a proxy in
  // front, say). Not asked again until a sign-in or a fresh page load:
  // every status read would otherwise send one more refused request.
  let resumeRefused = false;
  // Why the last sign-out did not happen ("the Domovoi server did not
  // answer"), or null. Set by logout() when the server never confirmed it;
  // cleared by any sign-in, a resume, or a sign-out that went through.
  let signOutError = null;
  let statusRead = null;     // the one GET /api/auth/status in flight
  let readyPromise = null;   // ready(): the first status read (+ resume)
  const listeners = new Set();
  // The modal host's own channel (subscribeModal): told about EVERY
  // change, like any listener, and also — alone — the moment a sign-in
  // succeeds, before the household-token fetch and before the flows
  // waiting on ensureLoggedIn hear about it (signedIn, below).
  const modalListeners = new Set();
  const notifyModal = () => modalListeners.forEach((fn) => { try { fn(); } catch {} });
  const notify = () => {
    listeners.forEach((fn) => { try { fn(); } catch {} });
    notifyModal();
  };

  const DEVICE_TOKEN_HEADER = 'X-Device-Token';
  const DEVICE_TOKEN_KEY = 'domovoi-device-token';
  // The resume key (security review R7F-ROUTES-1): a second secret the
  // sign-in answer carries, which POST /api/auth/resume needs beside the
  // cookie. The browser sends the cookie to every port of this host; it
  // keeps localStorage per origin, port included, so another service on
  // this box never reads the key. Not the Bearer: alone it unlocks nothing.
  const RESUME_KEY_HEADER = 'X-Domovoi-Resume-Key';
  const RESUME_KEY_STORE = 'domovoi-resume-key';

  // What gets STORED: the token exactly as it was given, with the outer
  // whitespace trimmed and nothing else. An admin may set the household
  // token to any printable ASCII of 12 characters or more, so `MyT0ken!!`
  // has to stay `MyT0ken!!` — lowercasing it here would pair the browser
  // to a token that does not exist and every request would 401.
  //
  // This used to canonicalise, because the token rode the WebSocket
  // handshake raw and a subprotocol must be an RFC 9110 token. It no
  // longer does: data.js base64url-encodes the token into the
  // `domovoi.device-token-b64.` element, so the transport's grammar is
  // the transport's problem. See normalize_device_token in
  // domovoi/admin_auth.py — the server still accepts the CANONICAL form of
  // a token that is itself canonical, which is what keeps typing a
  // generated eight-word phrase forgiving about case and spaces.
  const storableDeviceToken = (value) => String(value == null ? '' : value).trim();

  // The canonical form, for display and for comparing two spellings of a
  // generated phrase. Nothing on the storage path may call this.
  const normalizeDeviceToken = (value) =>
    String(value == null ? '' : value).trim().toLowerCase()
      .replace(/[\s_-]+/g, '-').replace(/^-+|-+$/g, '');

  // The same server House asks about: a sign-in or a token never goes to one
  // this tab has not asked (another tab may have picked a different one).
  const base = () => House.server();

  // One stored token per server: the household token of the box that
  // served the page (same-origin, '') and, separately, of each selected
  // server — they are different households with different tokens.
  // ... and per house that answers there (House, above).
  const perServer = (key) => House.key(House.suffixed(key));
  const deviceTokenKey = () => perServer(DEVICE_TOKEN_KEY);
  const readResumeKey = () => {
    try { return localStorage.getItem(perServer(RESUME_KEY_STORE)) || null; } catch { return null; }
  };
  const writeResumeKey = (value) => {
    try {
      if (value) localStorage.setItem(perServer(RESUME_KEY_STORE), value);
      else localStorage.removeItem(perServer(RESUME_KEY_STORE));
    } catch { /* no storage: a reload asks for the password */ }
  };
  // The key THIS tab's sign-in got, so its sign-out removes only that one
  // (another tab may have signed in since and stored its own).
  let ownResumeKey = null;
  // A token held for this page only, never written to storage: the phone
  // app hands its token to the document editor's page (doc_page.jsx) this
  // way, so nothing stays in the WebView after it closes, and a page served
  // later from the same address by another machine finds nothing. null =
  // not in this mode (the stored token is used).
  let memoryToken = null;
  let memoryRefused = null;
  const readDeviceToken = () => {
    if (memoryToken !== null) return memoryToken || null;
    try { return localStorage.getItem(deviceTokenKey()) || null; } catch { return null; }
  };

  // ── A household token the server no longer takes (2026-10-17) ────
  //
  // The server answers a wrong household token 401, and an address that
  // keeps sending wrong ones 429 (five free, then a doubling wait to five
  // minutes, per address: DEVICE_TOKEN_BACKOFF in domovoi/admin_auth.py).
  // A tab left open on a server that was reinstalled, or whose household
  // token was changed, used to send its old token on every poll and every
  // socket reconnect, for as long as it stayed open, and kept that wait
  // running for EVERY device at its address: the owner's phone app was
  // locked out by a forgotten browser tab on the same phone.
  //
  // So two facts are kept, per server, beside the token:
  //   * REFUSED: the token the server answered "wrong" to (the value itself,
  //     so a new token, typed here or stored by another tab, is not
  //     refused). It is not sent again: not as the header, not on the state
  //     socket, not in a media URL. Requests go out without it, which the
  //     server does not count. The shell says "this Domovoi doesn't
  //     recognise this browser any more" (DeviceTokenNotice).
  //   * WAIT: until when the server asked this address to wait (429
  //     Retry-After). Until then the token is not sent either.
  // A token is only ever marked refused from a refusal of a request that
  // CARRIED it (data.js); "no token" is the pair modal's business, as before.
  const DEVICE_TOKEN_REFUSED_KEY = 'domovoi-device-token-refused';
  const DEVICE_TOKEN_WAIT_KEY = 'domovoi-device-token-wait';
  const readRefused = () => {
    if (memoryToken !== null) return memoryRefused;
    try { return localStorage.getItem(perServer(DEVICE_TOKEN_REFUSED_KEY)) || null; } catch { return null; }
  };
  const writeRefused = (value) => {
    if (memoryToken !== null) { memoryRefused = value || null; return; }
    try {
      if (value) localStorage.setItem(perServer(DEVICE_TOKEN_REFUSED_KEY), value);
      else localStorage.removeItem(perServer(DEVICE_TOKEN_REFUSED_KEY));
    } catch {}
  };
  const readWaitUntil = () => {
    try { return Number(localStorage.getItem(perServer(DEVICE_TOKEN_WAIT_KEY))) || 0; } catch { return 0; }
  };
  const writeWaitUntil = (ms) => {
    try {
      if (ms) localStorage.setItem(perServer(DEVICE_TOKEN_WAIT_KEY), String(Math.round(ms)));
      else localStorage.removeItem(perServer(DEVICE_TOKEN_WAIT_KEY));
    } catch {}
  };
  const waitLeftMs = () => Math.max(0, readWaitUntil() - Date.now());
  // The token that may go out now: the stored one, unless the server
  // refused it or asked this address to wait.
  const pairedToken = () => {
    const stored = readDeviceToken();
    if (!stored || readRefused() === stored || waitLeftMs() > 0) return null;
    return stored;
  };
  // ... and only while this house is the one known to be answering.
  const usableDeviceToken = () => (House.hold() ? null : pairedToken());

  // The core's and the web's own device-tier refusals, word for word
  // (domovoi/admin_auth.py): the only bodies that mean "this household token
  // is not accepted". A plugin's own 401 that merely names the header must
  // not make this browser drop its token (review N-T2, 2026-10-17).
  const SERVER_DEVICE_REFUSALS = [
    `${DEVICE_TOKEN_HEADER} or admin session required`,
    `${DEVICE_TOKEN_HEADER} required — the dashboard cookie does not authorize device-tier actions`,
  ];
  const isServerDeviceRefusal = (status, text) => {
    if (status !== 401 && status !== 403) return false;
    try {
      const j = JSON.parse(String(text || ''));
      // From outside the home the server answers a token it doesn't take
      // with its sign-in-or-pair refusal instead (domovoi/outside_gate.py).
      if (status === 401 && j.code === 'outside_home') return true;
      return typeof j.detail === 'string' && SERVER_DEVICE_REFUSALS.indexOf(j.detail) !== -1;
    } catch { return false; }
  };

  // Seconds from a 429: Retry-After, which a cross-origin page cannot read,
  // then the server's own "retry in Ns", then a minute.
  const retryAfterSeconds = (r, text) => {
    try {
      const n = parseInt(r && r.headers && r.headers.get ? r.headers.get('Retry-After') : '', 10);
      if (Number.isFinite(n) && n > 0) return n;
    } catch { /* the words */ }
    const m = /retry in (\d+)\s*s/i.exec(String(text || ''));
    return m ? parseInt(m[1], 10) : 60;
  };

  // A device-tier read (the satellites list) any household token may make.
  const TOKEN_CHECK_PATH = '/api/satellites';

  // Any new value (or none) is not the token the server refused.
  const writeDeviceToken = (value) => {
    if (memoryToken !== null) { memoryToken = value || ''; writeRefused(null); return; }
    try {
      if (value) localStorage.setItem(deviceTokenKey(), value);
      else localStorage.removeItem(deviceTokenKey());
    } catch {}
    writeRefused(null);
  };

  // The dashboard only talks to a server the user has explicitly trusted
  // (ServerStore in data.js — same-origin always is). Until then nothing
  // that carries a secret goes out: no password, no device token.
  const trusted = () => {
    try {
      if (typeof ServerStore === 'undefined' || !ServerStore.isTrusted) return true;
      return ServerStore.isTrusted(base());
    } catch { return true; }
  };

  // Login, setup and password change are writes like any other, so they
  // carry the preflight-forcing header too (data.js REQUESTED_WITH; the
  // value is spelled out here because auth.js loads first).
  //
  // A request that never got an answer (the server is down, restarting,
  // or unreachable from here) rejects with the browser's own words —
  // "Failed to fetch", "NetworkError when attempting to fetch resource" —
  // which read as "your password failed". It is re-thrown as `unreachable`
  // so the login modal can say what actually happened.
  //
  // A sign-in names this browser (V090, owner decision 2026-11-30): the
  // session is bound to it, and a change of whose this browser is ends it
  // on the server. The id data.js's DeviceIdentity keeps; null before it
  // made one (the server then reads the registration cookie, if any).
  const signInDeviceId = () => {
    try { return localStorage.getItem(House.key('domovoi-client-id')) || null; } catch { return null; }
  };
  const post = async (path, body, extraHeaders) => {
    if (!trusted()) {
      const err = new Error('this server has not been trusted yet — pick it in the server switcher first');
      err.status = 0;
      err.untrusted = true;
      throw err;
    }
    let r;
    try {
      r = await houseGated(() => fetch(`${base()}${path}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest',
                   ...(extraHeaders || {}) },
        credentials: 'include', // receive/carry the GET-state cookie
        body: JSON.stringify(body || {}),
      }), true);
    } catch (e) {
      const err = new Error('the Domovoi server did not answer');
      err.status = 0;
      err.unreachable = true;
      err.cause = e;
      throw err;
    }
    let data = null;
    try { data = await r.json(); } catch {}
    if (!r.ok) {
      const detail = (data && data.detail) || `${r.status} ${r.statusText}`;
      const err = new Error(detail);
      err.status = r.status;
      throw err;
    }
    return data;
  };

  // An admin session can read the household token: store it so this
  // browser is paired without ever seeing the modal. Best effort — a
  // failure here (e.g. the pre-setup 501, or an old server without the
  // endpoint) leaves the browser unpaired, which the modal handles later.
  const autoPair = async () => {
    if (!token) return false;
    try {
      const r = await houseGated(() => fetch(`${base()}/api/auth/device-token`, {
        headers: { Authorization: `Bearer ${token}` },
        credentials: 'include',
      }), true);
      if (!r.ok) return false;
      const data = await r.json();
      if (data && data.token) {
        await House.accepted(storableDeviceToken(data.token));
        writeDeviceToken(storableDeviceToken(data.token));
        credentialVersion += 1;
        // If the "pair this browser" prompt is standing, it has just
        // been answered without anyone typing (or seeing) the token —
        // take it down. Nothing about the pairing itself changes:
        // ensurePaired still resolves off the stored token and data.js
        // still replays the refused request exactly once.
        pairModalOpen = false;
        return true;
      }
    } catch { /* stays unpaired; the pair modal covers it */ }
    return false;
  };

  // ── The reload window ───────────────────────────────────────────
  // What a status / login / setup / resume answer says about it.
  // `forToken`: the answer is about the session this tab's token names (a
  // sign-in, a resume, a status read made WITH the Bearer), so its idle
  // count is this tab's. A plain status read (the cookie) is about the
  // cookie's session, which is this tab's only while it holds no token.
  const noteWindow = (data, forToken) => {
    if (!data || typeof data !== 'object') return;
    if (typeof data.reload_window_min === 'number') windowMin = data.reload_window_min;
    const sec = data.resume_in_sec;
    resumeEndsAt = (typeof sec === 'number' && sec > 0) ? Date.now() + sec * 1000 : null;
    if (typeof data.idle_timeout_min === 'number' && data.idle_timeout_min > 0) {
      idleMin = data.idle_timeout_min;
    }
    if (forToken || !token) {
      const idle = data.idle_in_sec;
      idleEndsAt = (typeof idle === 'number' && idle > 0) ? Date.now() + idle * 1000 : null;
    }
    scheduleIdle();
  };

  // ── The idle timeout (2026-11-16) ───────────────────────────────
  // One check, when this tab's count runs out (a second late, so the
  // server's own hour has passed too). No token, or no count from the
  // server (an older one): nothing is scheduled, and the tab behaves as
  // it did before.
  const scheduleIdle = () => {
    if (idleTimer) { try { clearTimeout(idleTimer); } catch {} idleTimer = null; }
    if (!token || idleEndsAt === null) return;
    const wait = Math.max(0, idleEndsAt - Date.now()) + 1000;
    try {
      idleTimer = setTimeout(() => { idleTimer = null; checkIdle(); }, wait);
      // (Node's timers keep a test harness alive; a browser's are numbers.)
      if (idleTimer && typeof idleTimer.unref === 'function') idleTimer.unref();
    } catch { idleTimer = null; }
  };

  // The tab's sign-in is over on the server: drop it, say why, and read
  // the status again — the cookie may name another live sign-in of this
  // browser (another tab signed in since), which resumes as usual.
  const endSignIn = (reason) => {
    token = null;
    signedOutReason = reason || 'ended';
    idleEndsAt = null;
    resumeEndsAt = null;
    scheduleIdle();
    if (status) status = Object.assign({}, status, { authenticated: false });
    credentialVersion += 1;
    notify();
    try { Promise.resolve(Auth.refreshStatus()).catch(() => {}); } catch { /* the next read */ }
  };

  // Is this tab's sign-in still live? Asked with the Bearer: when its count
  // runs out, when a request carrying it came back 401 (data.js), and a
  // moment after an admin change (noteAdminWrite). Resolves true when the
  // token was dropped (the server said the session is over), false
  // otherwise — still live (the count is renewed), a token that is no
  // longer this tab's, or no answer (tried again in a minute). Never
  // throws; one read at a time.
  const checkIdle = (sent) => {
    const held = token;
    if (!held || (sent && sent !== held)) return Promise.resolve(false);
    if (idleCheck) return idleCheck;
    idleCheck = (async () => {
      let data = null;
      try {
        const r = await houseGated(() => fetch(`${base()}/api/auth/status`, {
          credentials: 'include', cache: 'no-store',
          headers: { Authorization: `Bearer ${held}` },
        }), true);
        if (r.ok) data = await r.json();
      } catch { /* no answer */ }
      idleCheck = null;
      if (token !== held) return false;             // signed out or in meanwhile
      if (!data || typeof data !== 'object' || data.setup_complete === false) {
        // No answer (a restart, say): ask again in a minute.
        if (idleEndsAt !== null && idleEndsAt <= Date.now()) {
          idleEndsAt = Date.now() + 60 * 1000;
          scheduleIdle();
        }
        return false;
      }
      if (data.authenticated) {
        idleCheckedAt = Date.now();
        noteWindow(data, true);
        notify();
        return false;
      }
      endSignIn(data.ended === 'idle' ? 'idle' : 'ended');
      return true;
    })();
    return idleCheck;
  };

  // The idle timeout's length in words for the notices: "1 hour", "90
  // minutes", "2 hours". The server always says it; an older one does not,
  // and then the hour is assumed.
  const idleWords = () => {
    const m = (typeof idleMin === 'number' && idleMin > 0) ? idleMin : 60;
    if (m % 60 === 0) return m === 60 ? '1 hour' : `${m / 60} hours`;
    return m === 1 ? '1 minute' : `${m} minutes`;
  };
  const resumeOpen = () => resumeEndsAt !== null && resumeEndsAt > Date.now();
  // A reloaded tab whose browser can take its sign-in back: no token in
  // memory, the cookie session good, the window open, the server trusted.
  const mayResume = () => !token && !resumeRefused && !!status && !!status.authenticated
    && resumeOpen() && trusted();

  // Take this browser's admin sign-in back after a reload (POST
  // /api/auth/resume). The server answers only the page holding the
  // session cookie, from this origin, inside the window, with that
  // session's OWN token — this exact session, nothing new — which goes into
  // memory and nowhere else. (The cookie is a secret of its own, never the
  // token: it is what the server unwraps the token with.) Resolves true when a token is in memory afterwards.
  // One request at a time; never throws. A refusal closes the window here
  // (the cards say "view only"); an unreachable server leaves it, so the
  // next action tries again.
  const resume = () => {
    if (token) return Promise.resolve(true);
    if (!mayResume()) return Promise.resolve(false);
    if (resuming) return resuming;
    resuming = (async () => {
      let data = null;
      try {
        // post(): the cookie rides along, with the preflight-forcing header,
        // and the key only this origin's storage holds (R7F-ROUTES-1).
        const key = readResumeKey();
        data = await post('/api/auth/resume', {}, key ? { [RESUME_KEY_HEADER]: key } : null);
      } catch (e) {
        // Unreachable: the window stays and nothing else changes, so the
        // next action tries again. Any answer that is not a yes closes it.
        if (!(e && e.unreachable)) { resumeRefused = true; resumeEndsAt = null; }
      }
      resuming = null;
      // A sign-in that landed meanwhile stands; it is the newer credential.
      if (token) return true;
      if (!data || typeof data.token !== 'string' || !data.token) {
        if (data) { resumeRefused = true; resumeEndsAt = null; }
        notify();
        return false;
      }
      token = data.token;
      // The key that resumed it is this tab's sign-in's key now.
      ownResumeKey = readResumeKey();
      signOutError = null;
      signedOutReason = null;
      status = Object.assign({}, status, { setup_complete: true, authenticated: true });
      noteWindow(data, true);
      credentialVersion += 1;
      // The sign-in paired this browser; a browser whose storage was
      // cleared since gets the household token the same way (autoPair).
      // So is one whose stored token the server has refused since.
      if (!readDeviceToken() || readRefused() === readDeviceToken()) {
        try { await autoPair(); } catch { /* best effort */ }
      }
      notify();
      return true;
    })();
    return resuming;
  };

  // How long the window is, in words for a sentence ("an hour", "90
  // minutes"); null when it is off or the server never said.
  const windowWords = () => {
    const m = windowMin;
    if (typeof m !== 'number' || !(m > 0)) return null;
    if (m % 60 === 0) {
      const h = m / 60;
      if (h === 1) return 'an hour';
      if (h === 24) return 'a day';
      return `${h} hours`;
    }
    return m === 1 ? 'a minute' : `${m} minutes`;
  };

  // The login prompt itself, opened once (no resume attempt).
  const openLogin = () => {
    if (modalOpen) return;
    modalOpen = true;
    modalSeq += 1;
    notify();
  };

  // The bearer a 2xx login/setup answer carries. An answer without one
  // signed nobody in, and says so in the modal rather than closing it on
  // a sign-in that did not happen.
  const sessionToken = (data) => {
    if (data && typeof data.token === 'string' && data.token) return data.token;
    const err = new Error('the server answered without a session — try again');
    err.status = 0;
    throw err;
  };

  // The rest of a sign-in, once the server has handed over a bearer.
  //
  // THE SIGN-IN IS DONE when the bearer arrives, so the login modal comes
  // down HERE — before the household-token fetch, before anyone is told,
  // and so before data.js replays the request the prompt was opened for.
  // What that request does next is its own business: a replayed restart
  // takes this very server away a second later, and nothing that happens
  // after this line may land in the login modal as if the password had
  // failed (2026-10-01: the owner signed in to restart, the restart went
  // ahead, and the modal stayed up saying "Failed to fetch"). Nothing
  // after this point throws: once the server has said yes, login() and
  // setup() resolve, whatever the token fetch or the replay meets.
  //
  // Only the modal host hears about it at once (notifyModal): the flows
  // waiting on ensureLoggedIn are told after the household token has been
  // fetched, as before, so a replayed request still carries both. The one
  // exception is "sign in as an admin instead" (signInInstead), where the
  // pair modal waits underneath: closing the login first would flash that
  // prompt for the length of the token fetch, so both come down together
  // once autoPair has answered it. A login modal opened AGAIN meanwhile
  // (a new opening, modalSeq) is a new prompt and is left alone.
  const signedIn = async (newToken, data) => {
    token = newToken;
    // The sign-in's resume key: what lets a reload of this browser take
    // it back. An older server sends none, and nothing is stored.
    ownResumeKey = (data && typeof data.resume_key === 'string' && data.resume_key) || null;
    writeResumeKey(ownResumeKey);
    status = { setup_complete: true, authenticated: true };
    // The answer says when a reload stops being signed in (the window
    // starts now). An older server says nothing, and nothing is assumed.
    resumeRefused = false;
    signOutError = null;
    signedOutReason = null;
    noteWindow(data, true);
    credentialVersion += 1;
    const opening = modalSeq;
    if (modalOpen && !pairModalOpen) {
      modalOpen = false;
      notifyModal();
    }
    try { await autoPair(); } catch { /* best effort, as autoPair says */ }
    if (modalSeq === opening) modalOpen = false;
    notify();
  };

  House.onSettle(() => {
    credentialVersion += 1;
    notify();
    // A page drawn before the house answered never got its sign-in status.
    if (!status) { try { Promise.resolve(Auth.refreshStatus()).catch(() => {}); } catch { /* */ } }
  });

  return {
    get token() { return token; },
    isLoggedIn: () => !!token,
    get modalOpen() { return modalOpen; },
    get modalSeq() { return modalSeq; },
    get loginReason() { return loginReason; },
    get pairModalOpen() { return pairModalOpen; },
    get outsideHome() { return outsideHome; },
    noteOutsideHome() {
      if (!outsideHome) { outsideHome = true; notify(); }
      if (outsideAsked) return;
      outsideAsked = true;
      this.requestPairing();
    },
    // A change got an answer other than the outside refusal: this browser is
    // home again, or signed in or paired.
    noteHomeAnswer() {
      if (!outsideHome) return;
      outsideHome = false;
      notify();
    },
    get status() { return status; },
    get credentialVersion() { return credentialVersion; },
    // Why the last sign-out did not go through, or null (logout()).
    get signOutError() { return signOutError; },
    DEVICE_TOKEN_HEADER,

    // ── The reload window (owner decision 2026-10-14) ───────────────
    // When a reload of this browser stops being signed in (Date.now()
    // milliseconds), while it still is; null otherwise.
    resumeEndsAt: () => (resumeOpen() ? resumeEndsAt : null),
    // A reloaded tab that will take its sign-in back on its first action
    // (or right now, resume()) without a prompt.
    canResume: () => mayResume(),
    // The window's length in words ("an hour"), null when it is off.
    reloadWindowWords: () => windowWords(),
    resume: () => resume(),

    // ── The idle timeout (2026-11-16) ───────────────────────────────
    // When this tab's sign-in signs out with no further admin action
    // (Date.now() milliseconds), while it is signed in; null otherwise.
    idleEndsAt: () => ((token || mayResume()) && idleEndsAt !== null && idleEndsAt > Date.now()
      ? idleEndsAt : null),
    // The timeout in words: "1 hour".
    idleWords: () => idleWords(),
    // "Signed out after 1 hour without admin activity" (or that the
    // sign-in ended some other way) once this tab's sign-in was dropped,
    // until a sign-in, a resume or dismissSignedOutNotice(); null otherwise.
    signedOutNotice: () => {
      if (token || !signedOutReason) return null;
      return signedOutReason === 'idle'
        ? `Signed out after ${idleWords()} without admin activity`
        : 'Signed out: this admin sign-in has ended';
    },
    get signedOutReason() { return token ? null : signedOutReason; },
    dismissSignedOutNotice() {
      if (!signedOutReason) return;
      signedOutReason = null;
      notify();
    },
    // Is the sign-in this tab holds still live? (data.js: a 401 for the
    // Bearer `sent`.) Resolves true when it was over and has been dropped.
    // A check that found it live less than 10 s ago is not repeated: a
    // route that refuses for some other reason must not cost a status
    // read per refusal.
    checkIdle(sent) {
      if (!token || (sent && sent !== token)) return Promise.resolve(false);
      if (!idleCheck && Date.now() - idleCheckedAt < 10 * 1000) return Promise.resolve(false);
      return checkIdle(sent);
    },
    // A change made with this tab's Bearer went through (data.js): the
    // server restarted the session's hour if it was an admin action, so
    // read the new count a moment later (once per burst of changes).
    noteAdminWrite(sent) {
      if (!token || (sent && sent !== token)) return;
      if (writeNoteTimer) return;
      try {
        writeNoteTimer = setTimeout(() => {
          writeNoteTimer = null;
          idleCheckedAt = 0;
          checkIdle();
        }, 1500);
        if (writeNoteTimer && typeof writeNoteTimer.unref === 'function') writeNoteTimer.unref();
      } catch { writeNoteTimer = null; }
    },
    // The shell waits on this before it renders (index.html): the first
    // status read and the resume it may lead to. Never rejects.
    ready() {
      if (!readyPromise) {
        readyPromise = House.ready()
          .then(() => this.refreshStatus())
          .catch(() => status);
      }
      return readyPromise;
    },

    // ── Device token ────────────────────────────────────────────────
    normalizeDeviceToken,
    // The token that goes out now (header, socket, media URLs): null when
    // none is stored, when the server refused it, or while it asked this
    // address to wait.
    // (Kept while the house is only being asked again: a page that rebuilds
    // its socket when the token changes must not. No socket opens meanwhile,
    // House guards that.)
    deviceToken: () => (House.away() ? null : pairedToken()),
    // This page uses `token` and keeps it in memory only (see memoryToken).
    holdDeviceTokenInMemory: (token) => {
      memoryToken = storableDeviceToken(token);
      memoryRefused = null;
    },
    // Still paired while the house is only being asked again.
    isPaired: () => !House.away() && !!pairedToken(),
    // This browser remembers another house at this address (the pair prompt).
    otherHouseRemembered: () => House.otherRemembered(),
    // A localStorage key for the current server, as the household token's
    // own (`key@<server>`; the bare key for the box that served the page):
    // the first-run welcome's and the connect prompt's "Not now" are one
    // household's answer, not every server's.
    perServerKey: (key) => perServer(key),
    // What is stored, refused or not (the Household token card's "this
    // browser holds it").
    storedDeviceToken: () => readDeviceToken(),

    // The server answered a device-tier 401/403 to a request that carried
    // `sent` (data.js): if that is still the stored token, it is not sent
    // again. Not a credential change (credentialVersion stays): nothing
    // new can be tried with it.
    noteDeviceRefusal(sent) {
      if (!sent || readDeviceToken() !== sent || readRefused() === sent) return;
      writeRefused(sent);
      notify();
    },
    // The server answered 429 for wrong household tokens from this
    // address: wait `seconds` before the token goes out again. When the
    // wait is over the token counts as usable again (credentialVersion),
    // so the reads it refused are asked once more.
    noteDeviceWait(seconds) {
      const s = Math.min(Math.max(Number(seconds) || 60, 1), 15 * 60);
      const until = Date.now() + s * 1000;
      if (until <= readWaitUntil()) return;
      writeWaitUntil(until);
      notify();
      try {
        const t = setTimeout(() => {
          if (waitLeftMs() > 0) return;
          credentialVersion += 1;
          notify();
        }, s * 1000 + 50);
        // (Node's timers keep a test harness alive; a browser's are numbers.)
        if (t && typeof t.unref === 'function') t.unref();
      } catch { /* no timers (a test harness): the next read still finds it over */ }
    },
    // What stands between this browser and the server, for the notice:
    // null, or {kind: 'refused' | 'waiting', waitMs}. Nothing while no
    // token is stored: that is the pair modal's business.
    deviceTrouble() {
      const stored = readDeviceToken();
      if (!stored) return null;
      const waitMs = waitLeftMs();
      if (readRefused() === stored) return { kind: 'refused', waitMs };
      if (waitMs > 0) return { kind: 'waiting', waitMs };
      return null;
    },
    isServerDeviceRefusal,
    retryAfterSeconds,

    // Ask the server ONCE whether it takes `candidate` (2026-10-17: a pasted
    // token used to be saved unchecked, and an old custom one left every
    // page failing). One device-tier read carrying the candidate alone
    // (credentials: 'omit', so no cookie vouches for it). Resolves
    //   {kind: 'accepted'} | {kind: 'refused'} | {kind: 'waiting', waitMs}
    //   | {kind: 'unavailable'} (a 503, no answer, an untrusted server).
    // While the server makes this address wait nothing is sent. Never
    // retried: a wrong paste costs one wrong token on the server's count.
    async checkDeviceToken(candidate) {
      const clean = storableDeviceToken(candidate);
      if (!clean) return { kind: 'refused' };
      const left = waitLeftMs();
      if (left > 0) return { kind: 'waiting', waitMs: left };
      if (!trusted()) return { kind: 'unavailable' };
      let r = null;
      let text = '';
      try {
        r = await houseGated(() => fetch(`${base()}${TOKEN_CHECK_PATH}`, {
          credentials: 'omit', cache: 'no-store',
          headers: { [DEVICE_TOKEN_HEADER]: clean, 'X-Requested-With': 'XMLHttpRequest' },
        }), true);
        text = await r.text().catch(() => '');
      } catch { return { kind: 'unavailable' }; }
      if (r.ok || r.status === 404) return { kind: 'accepted' };
      if (isServerDeviceRefusal(r.status, text)) return { kind: 'refused' };
      if (r.status === 429 && /x-device-token|device token|household token/i.test(text)) {
        this.noteDeviceWait(retryAfterSeconds(r, text));
        return { kind: 'waiting', waitMs: waitLeftMs() };
      }
      return { kind: 'unavailable' };
    },
    // The pair prompt's "pair": check, and store only what the server takes.
    async checkAndPair(candidate) {
      const out = await this.checkDeviceToken(candidate);
      if (out.kind === 'accepted') {
        await House.accepted(storableDeviceToken(candidate));
        this.pair(candidate);
      }
      return out;
    },
    // "try the old token again": the refusal may have been a blip. ONE probe
    // with the refused token; only when the server takes it is it released
    // to every panel (credentialVersion). Before, every open panel re-read at
    // once with it, which could start the address's wait (review N-T1).
    async retryRefusedDeviceToken() {
      const refused = readRefused();
      if (!refused) return { kind: 'accepted' };
      const out = await this.checkDeviceToken(refused);
      if (out.kind === 'accepted' && readRefused() === refused) {
        writeRefused(null);
        credentialVersion += 1;
      }
      notify();
      return out;
    },
    // Store the household token for the current server (pasted in the
    // pair modal, fetched at login, or handed over by a rotation).
    pair(value) {
      // Verbatim (trimmed): the server stores what an admin chose, and
      // this browser must present exactly that.
      const clean = storableDeviceToken(value);
      if (!clean) return false;
      writeDeviceToken(clean);
      credentialVersion += 1;
      pairModalOpen = false;
      notify();
      return true;
    },
    unpair() {
      writeDeviceToken(null);
      credentialVersion += 1;
      notify();
    },

    // Every credential this browser holds for the current server, as
    // request headers. data.js attaches these to each API call.
    headers() {
      const h = {};
      if (House.hold()) return h;
      if (token) h.Authorization = `Bearer ${token}`;
      const device = usableDeviceToken();
      if (device) h[DEVICE_TOKEN_HEADER] = device;
      return h;
    },

    subscribe(fn) {
      listeners.add(fn);
      return () => listeners.delete(fn);
    },
    // For <AuthModalHost/> only: every change subscribe() hears, plus the
    // modal coming down the moment a sign-in succeeds (signedIn).
    subscribeModal(fn) {
      modalListeners.add(fn);
      return () => modalListeners.delete(fn);
    },

    // Called by data.js on a 401/403 — pops the login modal once. Inside
    // the reload window the sign-in comes back first, with no prompt
    // (resume); the modal opens only if it can't.
    requestLogin() {
      if (modalOpen) return;
      if (mayResume()) {
        resume().then((ok) => { if (!ok && !token) openLogin(); });
        return;
      }
      openLogin();
    },

    // Called by data.js when a refusal names the device token — pops
    // the "pair this browser" modal once. An admin session never needs
    // it: the login path pairs the browser itself.
    requestPairing() {
      if (pairModalOpen) return;
      pairModalOpen = true;
      notify();
    },

    // The pair modal's way out for someone who does NOT have the
    // household token — the case that made this exist: a browser with
    // cleared storage 401s on its first device-tier request and is
    // shown a prompt asking for a secret it has never heard of.
    // Signing in as an admin is the answer, because login() fetches the
    // household token itself (autoPair), so it is offered as an action
    // rather than described in a hint.
    //
    // The pair modal deliberately STAYS open underneath:
    // <AuthModalHost/> renders the login modal in preference to it, so
    // only one is ever on screen, and dismissing the login falls back
    // to the pairing prompt instead of a dead end — the flow waiting on
    // ensurePaired is still waiting, and can still be answered with the
    // token or cancelled.
    signInInstead() {
      if (modalOpen) return;
      modalOpen = true;
      modalSeq += 1;
      notify();
    },

    // Resolve true once a live Bearer exists (popping the login modal
    // if needed), false if the user closes the modal without signing
    // in. Lets a flow that hit a 401/403 pause, authenticate, and
    // RESUME — instead of dying after the login (the failed action was
    // previously just lost).
    //
    // `refusedToken` is the bearer the caller actually sent and the
    // server actually rejected. Handing that same token straight back
    // would resume the flow with the credential that just failed, so a
    // match counts as not-signed-in and prompts. Omit it and any live
    // token satisfies the call, which is what a caller asking "is
    // anyone signed in?" means.
    //
    // Inside the reload window a tab with no token takes this browser's
    // sign-in back first (resume) and only prompts if that fails — the
    // replayed request then goes out with no modal at all. The resumed
    // token is the session's own, so a refusal of THAT token still
    // prompts, as above.
    ensureLoggedIn(refusedToken) {
      const usable = () => !!token && token !== refusedToken;
      if (usable()) return Promise.resolve(true);
      const prompt = () => {
        openLogin();
        return new Promise((resolve) => {
          const un = this.subscribe(() => {
            if (usable()) { un(); resolve(true); }
            else if (!modalOpen) { un(); resolve(false); }
          });
        });
      };
      if (!mayResume()) return prompt();
      return resume().then(() => (usable() ? true : prompt()));
    },

    // The pairing twin of ensureLoggedIn: resolve true once a device
    // token OTHER than the refused one is stored (the pair modal, or an
    // admin login's auto-pair), false when the modal is dismissed.
    ensurePaired(refusedDeviceToken) {
      const usable = () => {
        const current = usableDeviceToken();
        return !!current && current !== refusedDeviceToken;
      };
      if (usable()) return Promise.resolve(true);
      this.requestPairing();
      return new Promise((resolve) => {
        const un = this.subscribe(() => {
          if (usable()) { un(); resolve(true); }
          else if (!pairModalOpen) { un(); resolve(false); }
        });
      });
    },
    openModal() {
      if (!modalOpen) modalSeq += 1;
      modalOpen = true;
      notify();
    },
    closeModal() { modalOpen = false; notify(); },
    closePairModal() { pairModalOpen = false; notify(); },

    // One read at a time: a second caller while one is in flight gets
    // that one's answer. A tab inside the reload window takes its sign-in
    // back before this resolves, so whoever waits on it (ready(), the
    // Settings Admin card) sees "signed in", never "view only" first.
    refreshStatus() {
      if (statusRead) return statusRead;
      statusRead = (async () => {
        try {
          const r = await houseGated(() => fetch(`${base()}/api/auth/status`, { credentials: 'include' }));
          if (r.ok) { status = await r.json(); noteWindow(status); }
        } catch { /* server unreachable — leave stale */ }
        statusRead = null;
        if (mayResume()) await resume();
        notify();
        return status;
      })();
      return statusRead;
    },

    async setup(setupCode, password) {
      const data = await post('/api/auth/setup', {
        setup_code: setupCode, password, device_id: signInDeviceId(),
      });
      // Setup ROTATES the household token: whatever this browser held
      // from the pre-setup window is stale now. signedIn fetches the
      // fresh one (autoPair).
      await signedIn(sessionToken(data), data);
      return data;
    },

    async login(password, label) {
      // A paired browser says so (its household token, when the server
      // still takes it): the sign-in is then held by this address's own
      // wait only, never by the house-wide failed-login ceiling another
      // LAN host can trip (security review round 7, R7-ROUTE-12).
      const paired = usableDeviceToken();
      const data = await post('/api/auth/login', {
        password, label: label || 'dashboard', device_id: signInDeviceId(),
      }, paired ? { [DEVICE_TOKEN_HEADER]: paired } : null);
      // An admin login pairs the browser without a prompt (autoPair).
      await signedIn(sessionToken(data), data);
      return data;
    },

    // Whether a password reset code is waiting that THIS page could finish
    // (the server says so to nobody else). False on any failure.
    async resetWaiting() {
      try {
        const r = await houseGated(() => fetch(`${base()}/api/auth/status`, {
          credentials: 'include', headers: { 'X-Requested-With': 'XMLHttpRequest' },
        }));
        return r.ok ? (await r.json()).reset_waiting === true : false;
      } catch { return false; }
    },

    // A forgotten password: the code made on the server, and the new one.
    async resetPassword(code, password) {
      const data = await post('/api/auth/reset', { code, password, device_id: signInDeviceId() });
      await signedIn(sessionToken(data), data);
      return data;
    },

    // Resolves true once signed out, false when a cookie-only tab's
    // password prompt (below) was dismissed and nothing changed, or when
    // the server never confirmed the sign-out (then `signOutError` says
    // why, and the tab is still signed in).
    async logout() {
      // A reload keeps the HttpOnly cookie but forgets the bearer, and the
      // server ends a session only for a Bearer (POST /api/auth/logout: a
      // cross-site POST carrying just the cookie must not sign anyone
      // out). Sending the cookie alone was refused 401, the cookie
      // survived, and this tab said "signed out" until the next reload
      // said "signed in" again. So a tab holding only the cookie asks for
      // the password once, and revokes the session that proves — unless
      // the reload window is still open, when it takes the sign-in back
      // without asking (ensureLoggedIn → resume) and signs THAT out.
      if (!token && status && status.authenticated) {
        loginReason = 'sign-out';
        let proved = false;
        try { proved = await this.ensureLoggedIn(); } finally { loginReason = null; }
        if (!proved) { notify(); return false; }
      }
      let answer = null;
      try {
        answer = await houseGated(() => fetch(`${base()}/api/auth/logout`, {
          method: 'POST',
          headers: { ...this.headers(), 'X-Requested-With': 'XMLHttpRequest' },
          credentials: 'include',
        }), true);
      } catch { answer = null; }
      // Signed out only when the server says so (2xx), or says there was
      // nothing left to end (401: the session had already gone). Anything
      // else — no answer, a 5xx — leaves the session AND its cookie alive
      // on the server, and saying "signed out" would be a lie the next
      // status read takes back: inside the reload window it would resume
      // full admin on its own (review finding 1, 2026-10-14). So this tab
      // keeps its sign-in and says the sign-out did not happen.
      if (!answer || !(answer.ok || answer.status === 401)) {
        signOutError = answer
          ? `the Domovoi server answered ${answer.status}`
          : 'the Domovoi server did not answer';
        notify();
        return false;
      }
      signOutError = null;
      token = null;
      signedOutReason = null;
      if (ownResumeKey && readResumeKey() === ownResumeKey) writeResumeKey(null);
      ownResumeKey = null;
      if (status) status.authenticated = false;
      // The session is gone server-side and its cookie with it: nothing
      // left to resume, and no hour left to count.
      resumeEndsAt = null;
      idleEndsAt = null;
      scheduleIdle();
      credentialVersion += 1;
      // The device token stays: it is the household's, not the admin's.
      notify();
      return true;
    },
  };
})();
