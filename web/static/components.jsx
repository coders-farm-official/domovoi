/* Shared primitives for the Domovoi Web UI kit. Loaded via Babel. */

const { useState, useEffect, useRef } = React;

/* ---- Lucide icon helper ------------------------------------- */
/*
 * Lucide's runtime works by scanning the DOM for ``<i data-lucide="…">``
 * placeholders and swapping them for inline SVG. The App-level
 * ``createIcons`` effect only fires on route / theme changes — not
 * when a child page mutates its own state. So icons that mount
 * inside dynamically-loaded content (search result rows, paginated
 * pages, async-fetched lists) stayed invisible. Trigger a debounced
 * rescan after every Icon mount so any newly-attached placeholder
 * gets converted regardless of where it appeared from. Already-
 * converted icons short-circuit inside lucide, so the cost is just
 * a single querySelectorAll per debounce window.
 */
let _lucideScanPending = false;
const _scheduleLucideScan = () => {
  if (_lucideScanPending) return;
  _lucideScanPending = true;
  setTimeout(() => {
    _lucideScanPending = false;
    if (window.lucide) {
      window.lucide.createIcons({ attrs: { 'stroke-width': 1.5 } });
    }
  }, 0);
};

/*
 * Icon renders a lucide glyph, but through a wrapper the way it does for a
 * reason: lucide converts a placeholder by REPLACING the <i data-lucide> node
 * with a fresh <svg> (parentNode.replaceChild). If React owns that <i>, the
 * swap desyncs React's tree — so a later `name` change (play⇄pause, mute,
 * chevrons) patches the now-detached <i> and the visible <svg> never updates,
 * leaving the glyph frozen on whatever it first rendered.
 *
 * The fix: React owns only the stable <span>. On mount and on every `name`
 * change we imperatively drop a fresh <i data-lucide> inside it and let lucide
 * swap THAT node — it's ours, not React's, so recreating it is safe and the
 * icon actually updates. The class/size/stroke live on the inner <i> (lucide
 * copies them onto the <svg>), so descendant CSS like `.nav-item .ico` and
 * `.btn .ic` matches exactly as before. `style` goes on the wrapper, so a
 * `color` there is the glyph's colour (it used to be dropped without a word:
 * a light star on the amber playlist cover in the dark theme, 1.39:1).
 */
const Icon = ({ name, size = 16, stroke = 1.5, className = '', style = null }) => {
  const ref = React.useRef(null);
  React.useEffect(() => {
    const host = ref.current;
    if (!host) return;
    host.textContent = '';
    const i = document.createElement('i');
    i.setAttribute('data-lucide', name);
    i.setAttribute('data-stroke-width', stroke);
    if (className) i.className = className;
    i.style.cssText = `width:${size}px;height:${size}px;display:inline-flex;flex-shrink:0`;
    host.appendChild(i);
    _scheduleLucideScan();
  }, [name, size, stroke, className]);
  return <span ref={ref} style={{ display: 'inline-flex', flexShrink: 0, lineHeight: 0, ...(style || {}) }}/>;
};

/* ---- Cat glyph (the only custom mark in chrome) ------------- */
const DomovoiGlyph = ({ size = 22, className = '' }) => (
  <svg width={size} height={size} viewBox="0 0 24 24" fill="none"
       stroke="currentColor" strokeWidth="1.4"
       strokeLinecap="round" strokeLinejoin="round" className={className} aria-hidden>
    <path d="M5 13 C5 9.4 7.5 7.5 12 7.5 C16.5 7.5 19 9.4 19 13 L19 16.2 C19 18 17.4 19.4 15.6 19.4 L8.4 19.4 C6.6 19.4 5 18 5 16.2 Z"/>
    <path d="M5.6 9.5 L4.4 5.6 L8.5 7.6"/>
    <path d="M18.4 9.5 L19.6 5.6 L15.5 7.6"/>
    <circle cx="9.6"  cy="13.4" r="0.55" fill="currentColor" stroke="none"/>
    <circle cx="14.4" cy="13.4" r="0.55" fill="currentColor" stroke="none"/>
    <path d="M11.3 15.4 L12 16.1 L12.7 15.4"/>
    <path d="M12 16.1 L12 17"/>
    <path d="M7.6 15.4 L9.4 15.7 M7.6 16.4 L9.4 16.3"/>
    <path d="M16.4 15.4 L14.6 15.7 M16.4 16.4 L14.6 16.3"/>
  </svg>
);

const SleepingDomovoi = ({ size = 80 }) => (
  <svg width={size} height={size * 0.5} viewBox="0 0 64 32" fill="none"
       stroke="currentColor" strokeWidth="1.4"
       strokeLinecap="round" strokeLinejoin="round" aria-hidden>
    <path d="M6 22 C6 14 14 10 24 11 C36 12 46 14 56 16 C58 16.4 58.6 18.4 57 19.6 C50 24.4 40 26 30 25.6 C18 25 6 26 6 22 Z"/>
    <path d="M50 16.6 C54 14 56 11.4 54 9 C52 7 49 8 48 11"/>
    <path d="M11.5 13 L10 8.4 L15 10.6"/>
    <path d="M18 11.4 L18 6.6 L22 9.4"/>
    <path d="M12 18 Q14 19.4 16 18"/>
    <path d="M9 19.6 L11 19.4 M9 21 L11 20.6"/>
    <path d="M28 7 L34 7 L28 12 L34 12" strokeWidth="1.1" opacity="0.5"/>
    <path d="M37 4 L41 4 L37 8 L41 8" strokeWidth="1" opacity="0.35"/>
  </svg>
);

/* Domovoi with headphones — for music page empty states */
const HeadphonesDomovoi = ({ size = 96 }) => (
  <svg width={size} height={size * 0.78} viewBox="0 0 80 62" fill="none"
       stroke="currentColor" strokeWidth="1.4"
       strokeLinecap="round" strokeLinejoin="round" aria-hidden>
    {/* sitting body */}
    <path d="M22 52 C22 38 30 30 40 30 C50 30 58 38 58 52 Z"/>
    {/* head */}
    <ellipse cx="40" cy="26" rx="13" ry="11"/>
    {/* ears */}
    <path d="M30 18 L28 10 L34 14"/>
    <path d="M50 18 L52 10 L46 14"/>
    {/* face */}
    <path d="M36 26 Q37.5 27.2 39 26" strokeWidth="1.2"/>
    <path d="M44 26 Q42.5 27.2 41 26" strokeWidth="1.2"/>
    <path d="M40 28.6 L40 30 M37 30 L43 30" strokeWidth="1.1"/>
    {/* whiskers */}
    <path d="M28 28 L34 29 M28 30.5 L34 30" strokeWidth="0.9" opacity="0.55"/>
    <path d="M52 28 L46 29 M52 30.5 L46 30" strokeWidth="0.9" opacity="0.55"/>
    {/* tail curling forward */}
    <path d="M58 50 C66 48 68 42 64 38" opacity="0.8"/>
    {/* headphones — band over head + cups */}
    <path d="M28 22 C28 12 52 12 52 22" strokeWidth="1.6"/>
    <rect x="24" y="20" width="6" height="9" rx="2" fill="currentColor" opacity="0.18"/>
    <rect x="24" y="20" width="6" height="9" rx="2" strokeWidth="1.5"/>
    <rect x="50" y="20" width="6" height="9" rx="2" fill="currentColor" opacity="0.18"/>
    <rect x="50" y="20" width="6" height="9" rx="2" strokeWidth="1.5"/>
    {/* music notes drifting up */}
    <path d="M18 18 L18 8 L23 6" strokeWidth="1.1" opacity="0.55"/>
    <ellipse cx="16.5" cy="18.5" rx="2.4" ry="1.6" strokeWidth="1.1" opacity="0.55"/>
    <path d="M64 14 L64 6 L68 4" strokeWidth="1" opacity="0.4"/>
    <ellipse cx="62.6" cy="14.5" rx="2" ry="1.4" strokeWidth="1" opacity="0.4"/>
  </svg>
);

/* ---- Status dot (with optional live pulse) ------------------ */
const StatusDot = ({ tone = 'idle', live = false }) => {
  // 'live' is the brand colour, as Pill draws it (news.jsx's valid feed
  // read grey: NEWS-04/08, F-029).
  const colorVar = {
    ok: 'var(--ok)', warn: 'var(--warn)', err: 'var(--err)',
    idle: 'var(--idle)', brand: 'var(--brand)', live: 'var(--brand)'
  }[tone] || 'var(--idle)';
  const haloVar = {
    ok:    'oklch(0.72 0.17 145 / 0.30)',
    brand: 'var(--brand-halo)',
    live:  'var(--brand-halo)',
    warn:  'oklch(0.80 0.16 60 / 0.30)',
    err:   'oklch(0.62 0.21 25 / 0.30)',
  }[tone] || 'transparent';
  if (!live) return <span className="dot" style={{ background: colorVar }}/>;
  return (
    <span className="dot-wrap">
      <span className="halo" style={{ background: haloVar }}/>
      <span className="core" style={{ background: colorVar }}/>
    </span>
  );
};

/* ---- Pill (inline status) ----------------------------------- */
const Pill = ({ tone = 'idle', live = false, children }) => (
  <span className={`pill ${tone}`}>
    <StatusDot tone={tone === 'live' ? 'brand' : tone} live={live}/>
    {children}
  </span>
);

/* ---- Up next: a pick's reason chip, with "why this song?" ---------
 * `label` is the short reason chip ("same artist", "90s"); `why` is the
 * plain sentence the server built from the signals the picker really used
 * ("same artist as the last song · not played in 4 months"). With a `why`
 * the chip is a button that shows or hides that line under the row; it
 * never starts the row's own action (play now). No `why` (an older pick):
 * just the chip. */
const UpNextWhy = ({ label, why, className = 'mp-un-why' }) => {
  const [open, setOpen] = React.useState(false);
  if (!label && !why) return null;
  if (!why) return <span className={className}>{label}</span>;
  const stop = (e) => { if (e && e.stopPropagation) e.stopPropagation(); };
  return (
    <>
      <button type="button" className={`${className} un-why-btn`} aria-expanded={open}
              title="why this song?" aria-label={`why this song? ${label || ''}`.trim()}
              onClick={(e) => { stop(e); setOpen((v) => !v); }}
              onKeyDown={stop}>
        {label || 'why?'}
      </button>
      {open && <span className="un-why-line" role="note">{why}</span>}
    </>
  );
};

/* ---- Preview tag -------------------------------------------- */
/* "preview" beside something that ships with 1.0 but isn't yet held to its
   promise (owner decision 2, 2026-10-16): the Windows installer, the phone's
   on-device assistant, spare computers and phones as rooms. A label, not a
   control; the title says what it means. */
const PREVIEW_MEANS = 'A preview: it works, but it has been tried on fewer devices than the rest of Domovoi and may still change.';
const PreviewTag = () => (
  <span className="preview-tag" title={PREVIEW_MEANS}>preview</span>
);

/* ---- Room chip ---------------------------------------------- */
const RoomChip = ({ name, online }) => (
  <span className="room-chip">
    <StatusDot tone={online ? 'ok' : 'idle'} live={online}/>
    {name}
  </span>
);

/* ---- "recording commands for tuning" ------------------------ */
/* A room an admin opted in to keeping its command recordings (V016). The
 * chip goes wherever that room is shown — its satellite card and drawer,
 * Home's room row — so nobody in the house has to go looking to learn
 * that a room records. A neutral chip, not a status pill: it is a
 * standing setting, not a fault, and it doesn't pulse, because nothing
 * is happening until somebody speaks. `short` for tight rows. */
const CaptureChip = ({ short = false }) => (
  <span className="capture-chip"
        title="recording commands for tuning: each command said here is kept for a while, then deleted; only admins can listen">
    <Icon name="mic" size={12}/>{short ? 'recording' : 'recording commands for tuning'}
  </span>
);

/* Is an admin signed in on this browser — a Bearer in memory, or a cookie
 * session the server vouched for? Re-renders on login and logout. The
 * security-tier surfaces (command recordings) show their controls off it;
 * the server makes the actual decision on every request. */
const useAdminSignedIn = () => {
  const [, force] = React.useReducer((n) => n + 1, 0);
  React.useEffect(() => {
    if (typeof Auth === 'undefined') return undefined;
    try {
      const off = Auth.subscribe(force);
      if (!Auth.status && Auth.refreshStatus) Auth.refreshStatus();
      return off;
    } catch { return undefined; }
  }, []);
  try {
    if (typeof Auth === 'undefined') return false;
    return !!(Auth.isLoggedIn() || (Auth.status && Auth.status.authenticated));
  } catch { return false; }
};

/* The admin sign-in as THIS tab holds it, with the reload window (owner
 * decision 2026-10-14: a reload within the hour stays signed in; counted
 * from the last admin change since the idle timeout, 2026-11-16). What the
 * Settings Admin card, the sidebar footer and the Advanced note all read,
 * so they never disagree:
 *   live       — the Bearer is in this tab's memory;
 *   resumable  — not yet, but this browser's session cookie is inside its
 *                reload window: the first action takes the sign-in back
 *                with no prompt (auth.js resume), so it is signed in too;
 *   signedIn   — either of those;
 *   viewOnly   — only the cookie, past the window: pages render, a change
 *                asks for the password;
 *   until      — "14:32", when a reload stops being signed in, while it
 *                still is (null otherwise); endsAt is the same instant;
 *   windowWords— the window's length ("an hour"), null when it is off or
 *                the server is too old to say;
 *   idleEndsAt / idleUntil — when the sign-in signs out with no further
 *                admin change ("14:32"), while signed in;
 *   idleWords  — the idle timeout in words ("1 hour");
 *   signedOut  — "Signed out after 1 hour without admin activity" (or
 *                that the sign-in ended), once this tab's sign-in was
 *                dropped and until someone signs in or dismisses it.
 * Every Auth method is optional here: a page under an older auth.js (or a
 * test's stub) reads as it did before the window existed. */
const adminReloadState = () => {
  const out = { live: false, resumable: false, signedIn: false, viewOnly: false,
                endsAt: null, until: null, windowWords: null,
                idleEndsAt: null, idleUntil: null, idleWords: '1 hour', signedOut: null };
  try {
    if (typeof Auth === 'undefined') return out;
    const st = Auth.status;
    const cookie = !!(st && st.authenticated);
    out.live = !!(Auth.isLoggedIn && Auth.isLoggedIn());
    out.resumable = !out.live && cookie && !!(Auth.canResume && Auth.canResume());
    out.signedIn = out.live || out.resumable;
    out.viewOnly = !out.signedIn && cookie;
    const ends = out.signedIn && Auth.resumeEndsAt ? Auth.resumeEndsAt() : null;
    if (ends) {
      out.endsAt = ends;
      out.until = new Date(ends).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
    }
    out.windowWords = (Auth.reloadWindowWords && Auth.reloadWindowWords()) || null;
    out.idleWords = (Auth.idleWords && Auth.idleWords()) || out.idleWords;
    const idleEnds = out.signedIn && Auth.idleEndsAt ? Auth.idleEndsAt() : null;
    if (idleEnds) {
      out.idleEndsAt = idleEnds;
      out.idleUntil = new Date(idleEnds).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
    }
    out.signedOut = (!out.signedIn && Auth.signedOutNotice && Auth.signedOutNotice()) || null;
  } catch { /* auth.js absent or older: the defaults above */ }
  return out;
};

/* adminReloadState(), re-rendered on every sign-in, sign-out and status
 * read, and ONCE more when the window closes — so "a reload keeps you
 * signed in until 14:32" is gone at 14:32, with no countdown on the way. */
const useAdminReloadState = () => {
  const [, force] = React.useReducer((n) => n + 1, 0);
  React.useEffect(() => {
    if (typeof Auth === 'undefined' || !Auth.subscribe) return undefined;
    try { return Auth.subscribe(force); } catch { return undefined; }
  }, []);
  const state = adminReloadState();
  React.useEffect(() => {
    if (!state.endsAt) return undefined;
    const t = setTimeout(force, Math.max(0, state.endsAt - Date.now()) + 500);
    return () => clearTimeout(t);
  }, [state.endsAt]);
  // auth.js drops the sign-in itself when the idle hour runs out (and
  // notifies); this only re-renders a resumable tab's "until" away.
  React.useEffect(() => {
    if (!state.idleEndsAt || state.live) return undefined;
    const t = setTimeout(force, Math.max(0, state.idleEndsAt - Date.now()) + 500);
    return () => clearTimeout(t);
  }, [state.idleEndsAt, state.live]);
  return state;
};

/* "Signed out after 1 hour without admin activity" (2026-11-16): said
 * once, in the shared toast stack, when THIS tab's admin sign-in ends on
 * its own (auth.js signedOutNotice), so the page dropping to signed out is
 * explained rather than noticed. It stays until someone signs in or
 * dismisses it; the login prompt says the same while it is open, so the
 * toast steps aside for it. */
const AdminSignedOutNotice = () => {
  const { signedOut } = useAdminReloadState();
  let modalOpen = false;
  try { modalOpen = typeof Auth !== 'undefined' && !!Auth.modalOpen; } catch { /* older Auth */ }
  if (!signedOut || modalOpen) return null;
  return (
    <ToastNotice text={signedOut}
                 detail="Admin changes ask for the password again. Everyday use carries on as before."
                 actions={[
                   { label: 'sign in', onClick: () => Auth.openModal() },
                   { label: 'not now', onClick: () => Auth.dismissSignedOutNotice() },
                 ]}/>
  );
};

/* "AI is off on this house, so I can't make pictures. An admin can turn it
 * on in Settings → Chat & AI → Models." (2026-11-25): a plugin's action the
 * core refused because the household's AI switch is off (data.js,
 * PLUGIN_AI_OFF_EVENT). Said here, in the shared toast stack, because a
 * plugin page released before the refusal existed shows only its own
 * failure words. Stays until dismissed; a second refusal replaces it. */
const PluginAiOffNotice = () => {
  const [text, setText] = React.useState(null);
  React.useEffect(() => {
    const on = (ev) => setText((ev && ev.detail && ev.detail.text) || null);
    window.addEventListener(PLUGIN_AI_OFF_EVENT, on);
    return () => window.removeEventListener(PLUGIN_AI_OFF_EVENT, on);
  }, []);
  if (!text) return null;
  return <ToastNotice text={text} tone="warn" onDismiss={() => setText(null)}/>;
};

/* Announcements held for a room's call: the announce answer's `held` refs
 * are kept in this browser until the server says how each ended, and one
 * never said stays on screen ("Your announcement for the kitchen wasn't
 * said: the call ran too long.") until dismissed. A closed tab hears it
 * the next time the dashboard opens (within a day). */
const HELD_ANNOUNCE_KEY = 'domovoi-held-announcements';
// What is kept per house (House, auth.js).
const _shellKey = (name) => (typeof House !== 'undefined' ? House.key(name) : name);
const HELD_ANNOUNCE_EVENT = 'domovoi:held-announcements';
const HELD_ANNOUNCE_POLL_MS = 15 * 1000;
const readHeldAnnouncements = () => {
  try {
    const v = JSON.parse(localStorage.getItem(_shellKey(HELD_ANNOUNCE_KEY)) || '[]');
    return Array.isArray(v) ? v.filter((r) => typeof r === 'string') : [];
  } catch { return []; }
};
const writeHeldAnnouncements = (refs) => {
  try { localStorage.setItem(_shellKey(HELD_ANNOUNCE_KEY), JSON.stringify(refs.slice(-20))); } catch { /* private window */ }
};
const watchHeldAnnouncements = (held) => {
  const refs = Object.values(held || {}).filter((r) => typeof r === 'string');
  if (!refs.length) return;
  writeHeldAnnouncements([...readHeldAnnouncements(), ...refs]);
  window.dispatchEvent(new CustomEvent(HELD_ANNOUNCE_EVENT));
};
const HeldAnnouncementNotices = () => {
  const [notices, setNotices] = React.useState([]);
  React.useEffect(() => {
    let timer = null;
    let gone = false;
    let busy = false;
    const check = async () => {
      clearTimeout(timer);
      const refs = readHeldAnnouncements();
      if (gone || busy || !refs.length) return;
      busy = true;
      try {
        const q = refs.map((r) => `ref=${encodeURIComponent(r)}`).join('&');
        const got = await apiGet(`/api/satellites/announcements/held?${q}`, { quiet: true });
        const ended = (got?.announcements || []).filter((a) => a.state !== 'waiting');
        const done = new Set(ended.map((a) => a.ref));
        writeHeldAnnouncements(readHeldAnnouncements().filter((r) => !done.has(r)));
        const unsaid = ended.filter((a) => a.state === 'not_said' && a.notice);
        if (!gone && unsaid.length) setNotices((cur) => [...cur, ...unsaid]);
      } catch { /* signed out or unreachable: asked again */ }
      busy = false;
      if (!gone && readHeldAnnouncements().length) timer = setTimeout(check, HELD_ANNOUNCE_POLL_MS);
    };
    check();
    window.addEventListener(HELD_ANNOUNCE_EVENT, check);
    return () => {
      gone = true;
      clearTimeout(timer);
      window.removeEventListener(HELD_ANNOUNCE_EVENT, check);
    };
  }, []);
  return notices.map((n) => (
    <ToastNotice key={n.ref} text={n.notice} tone="warn"
                 onDismiss={() => setNotices((cur) => cur.filter((x) => x.ref !== n.ref))}/>
  ));
};

/* ---- the internet answer (INTERNET_ACCESS, Settings → Privacy → Internet) ----
 * The household says once whether this box has internet: '' (not
 * answered yet — today's behaviour), 'always', 'sometimes' or 'never'.
 * Under 'never' the server refuses everything that would reach the
 * internet (409, INTERNET_OFF_MESSAGE) and the dashboard GREYS — never
 * hides — the controls that need it, so a household can find them and
 * change its mind:
 *   * the control gets `disabled` when `off` is true,
 *   * and `title={NEEDS_INTERNET_TEXT}`,
 *   * a <NeedsInternetNote compact/> sits beside it (or one per card),
 *   * a refused request where isInternetOffError(e) toasts
 *     INTERNET_OFF_MESSAGE, never a raw JSON body.
 * useInternetPolicy() is ONE shared read of /api/config for the whole
 * page (a module-level cache plus subscribers, re-read every 60 s and on
 * INTERNET_CHANGED_EVENT) — never one fetch per component. */
const INTERNET_OFF_MESSAGE = 'internet access is turned off for this box (Settings → Privacy → Internet)';
const NEEDS_INTERNET_TEXT = 'needs internet · Settings → Privacy → Internet';
const INTERNET_CHANGED_EVENT = 'domovoi:internet-changed';   // window CustomEvent, detail {access}
const INTERNET_ANSWERS = ['always', 'sometimes', 'never'];
const INTERNET_POLICY_REFRESH_MS = 60 * 1000;

/* The answer from a /api/config read a page already makes (useApiObject):
 * a page that reads it anyway greys from that, with no second request. */
const internetOffIn = (cfg) => !!(cfg && cfg.internet_access === 'never');

const InternetPolicyStore = (() => {
  let state = { access: '', loaded: false };
  const subs = new Set();
  let inflight = null;
  let started = false;
  const notify = () => subs.forEach((fn) => { try { fn(state); } catch { /* one bad subscriber */ } });
  const set = (access) => {
    const a = INTERNET_ANSWERS.includes(access) ? access : '';
    if (state.loaded && state.access === a) return;
    state = { access: a, loaded: true };
    notify();
  };
  const refresh = () => {
    if (inflight) return inflight;
    inflight = (async () => {
      try {
        // quiet: an unasked background read never opens a prompt.
        const cfg = await apiGet('/api/config', { quiet: true });
        set((cfg && cfg.internet_access) || '');
      } catch { /* keep the last answer we heard */ }
      finally { inflight = null; }
    })();
    return inflight;
  };
  const onChanged = (e) => {
    const d = e && e.detail;
    if (d && typeof d.access === 'string') set(d.access);
    refresh();
  };
  const start = () => {
    if (started) return;
    started = true;
    try { window.addEventListener(INTERNET_CHANGED_EVENT, onChanged); } catch { /* no window events */ }
    try { setInterval(() => { if (subs.size) refresh(); }, INTERNET_POLICY_REFRESH_MS); } catch { /* no timers */ }
  };
  return {
    get: () => state,
    set,
    refresh,
    subscribe(fn) {
      subs.add(fn);
      start();
      if (!state.loaded) refresh();
      return () => { subs.delete(fn); };
    },
  };
})();

const useInternetPolicy = () => {
  const [s, setS] = useState(InternetPolicyStore.get());
  useEffect(() => InternetPolicyStore.subscribe(setS), []);
  return {
    access: s.access,
    off: s.access === 'never',
    unanswered: s.loaded && s.access === '',
    loaded: s.loaded,
    refresh: InternetPolicyStore.refresh,
  };
};

/* Tell every page the answer changed (Settings → Privacy → Internet, the first-run
 * step): the shared read takes the new value at once and re-reads. */
const announceInternetChange = (access) => {
  InternetPolicyStore.set(access);
  try { window.dispatchEvent(new CustomEvent(INTERNET_CHANGED_EVENT, { detail: { access } })); }
  catch { /* no CustomEvent (old browser, test sandbox) — the set() above is enough */ }
};

/* ── The player's queue follows the song playing ────────────────────────
 * The same rule as the Android app (PlayerSheetLayout.queueFollows): when
 * the song changes and its row is out of view, the list moves to it, one
 * row kept above. Never while they hold a row or are in the search box,
 * nor after they scrolled the list themselves until it is shown again or
 * has been left alone for QUEUE_FOLLOW_PAUSE_MS. Only the
 * list's own box scrolls: scrollIntoView would move the whole player and
 * push the buttons off a phone's screen. */
const QUEUE_SCROLL_BOXES = '.q-panel-body, .q-panel .q-room-view, .mp-panel';
const _QUEUE_SCROLL_KEYS = ['PageUp', 'PageDown', 'Home', 'End'];
/* How long a scrolled list stays put after the person's last touch (the
 * phone apps wait as long). */
const QUEUE_FOLLOW_PAUSE_MS = 20000;
const useQueueFollow = (rowRef, playingKey, playingRow, dragFrom) => {
  const touchedAt = React.useRef(null);   // the last scroll by hand
  const watched = React.useRef(null);   // { box, off }
  React.useEffect(() => () => { if (watched.current) watched.current.off(); }, []);
  React.useEffect(() => {
    const row = rowRef.current;
    if (playingKey == null || !row || typeof row.closest !== 'function') return;
    const box = row.closest(QUEUE_SCROLL_BOXES);
    if (!box) return;
    if (!watched.current || watched.current.box !== box) {
      if (watched.current) watched.current.off();
      const mark = () => { touchedAt.current = Date.now(); };
      // A press on the box itself is a press on its scrollbar.
      const press = (e) => { if (e.target === box) mark(); };
      const key = (e) => { if (_QUEUE_SCROLL_KEYS.includes(e.key)) mark(); };
      // The 20 s run from the finger lifting; a tap on an unscrolled list is
      // not a scroll.
      const lift = () => { if (touchedAt.current != null) mark(); };
      const on = [['wheel', mark], ['touchmove', mark], ['touchend', lift], ['pointerdown', press],
        ['pointerup', press], ['keydown', key]];
      on.forEach(([type, fn]) => box.addEventListener(type, fn, { passive: true }));
      watched.current = { box, off: () => on.forEach(([type, fn]) => box.removeEventListener(type, fn)) };
    }
    if (dragFrom.current != null) return;
    if (touchedAt.current != null && Date.now() - touchedAt.current < QUEUE_FOLLOW_PAUSE_MS) return;
    const at = typeof document !== 'undefined' ? document.activeElement : null;
    if (at && at.classList && at.classList.contains('mp-q-search')) return;
    const b = box.getBoundingClientRect();
    const r = row.getBoundingClientRect();
    if (r.top >= b.top && r.bottom <= b.bottom) return;
    // The rects are scaled while the player is still opening.
    const scale = (box.offsetHeight && b.height / box.offsetHeight) || 1;
    // Near the top the list goes to the top, head and all.
    box.scrollTop = playingRow <= 2 ? 0 : box.scrollTop + (r.top - b.top - r.height) / scale;
  }, [playingKey, playingRow]); // eslint-disable-line
};

/* ── Addresses: a hash route per page, and per tab ───────────────────
 *
 * #<page> opens a page on its default tab, as it always has. Since
 * 2026-10-12 a tab has an address too, #<page>/<tab>: #settings/advanced,
 * #music/queue, #calendar/week. Clicking a tab writes its address as a new
 * history entry (Back goes to the tab before), opening an address selects
 * its tab, and a tab the page doesn't have opens the page's default tab
 * (the address is corrected to #<page>). A tab is named by its `slug` (the
 * words in the address), its `id` (the name in the code) or one of its
 * `aliases` (the words it had before a rename: Settings' regroup of
 * 2026-10-21 renamed configuration → advanced, satellites → rooms, …);
 * an id or an alias is rewritten to the slug in place, markers kept.
 *
 * A segment after the tab is a marker for that tab. The ones there are:
 * #settings/advanced/setup (SETUP_ROUTE; the Windows installer's "Open
 * Domovoi" opens its old spelling, #settings/configuration/setup, which
 * lands here). Advanced always shows the first-run admin setup on an
 * unclaimed box; the marker only adds a short "already set up" note on a
 * claimed one. #settings/advanced/acoustid-key (ACOUSTID_KEY_ROUTE):
 * Advanced scrolls to the AcoustID key field and puts the cursor in it —
 * where "song recognition needs a free AcoustID key" (Music, Settings →
 * Internet) sends people; any other setting's name does the same (the
 * settings search). And #settings/health/<part> scrolls Health to that
 * part (server, updates, rooms, plugins, internet, containers). Addresses
 * are hash segments only: no query strings, no key=value pairs.
 *
 * The shell (index.html) shows the page named by the first segment; the
 * page's tabs follow the rest through useRouteTab. */
const SETUP_ROUTE = 'settings/advanced/setup';
const ACOUSTID_KEY_ROUTE = 'settings/advanced/acoustid-key';

// '#Settings/configuration/' → ['settings', 'configuration']
const routeParts = (route) => {
  let s = String(route == null ? '' : route).trim();
  if (s.charAt(0) === '#') s = s.slice(1);
  return s.split('/').map((p) => p.trim().toLowerCase()).filter(Boolean);
};

// The page a route opens: its first segment ('' for none).
const routePage = (route) => routeParts(route)[0] || '';

// The address bar's route, without the '#'.
const currentRoute = () => {
  try { return String((window.location && window.location.hash) || '').replace(/^#/, ''); } catch { return ''; }
};

/* Pages that became a part of Settings, by their old route → where they
 * are now (the segments after #settings). Since 2026-10-11 Satellites
 * lives in Settings, Rooms since 2026-10-21; the old #satellites (a
 * bookmark, a link in the docs) still lands there. The container guard's
 * page (#containers: a phone's notification, an old bookmark) is part of
 * Settings → System → Health since 2026-10-21. People is Settings →
 * Household → People since 2026-11-09 (#people/… keeps what follows). */
const SETTINGS_TAB_ROUTES = { satellites: ['rooms'], containers: ['health', 'containers'], people: ['people'] };

/* Pages that became a part of another page (not Settings), by their old
 * route → where they are now. Faces is Photos ▸ People since 2026-12-06:
 * #faces is #photos/people, and #faces/person/7 is #photos/people/person/7. */
const PAGE_ROUTE_MOVES = { faces: ['photos', 'people'] };

/* The route an address means, tidied: no '#', no empty segments, lower
 * case; an old route of a Settings tab (#satellites, and anything after
 * it) is that tab's address, #settings/<tab>, and an old page's route
 * (#faces) is where it lives now (PAGE_ROUTE_MOVES). Pure: nothing is
 * written. */
const resolveRoute = (route) => {
  const parts = routeParts(route);
  const own = (table) => (parts.length && Object.prototype.hasOwnProperty.call(table, parts[0]) ? table[parts[0]] : null);
  const tab = own(SETTINGS_TAB_ROUTES);
  if (tab) return ['settings', ...tab, ...parts.slice(1)].join('/');
  const moved = own(PAGE_ROUTE_MOVES);
  return (moved ? [...moved, ...parts.slice(1)] : parts).join('/');
};

/* The route the shell shows for `route` (resolveRoute). When that is not
 * what the address bar says (an old #settings/rooms), the address is replaced,
 * not pushed, so Back doesn't bounce off the old one. */
const settingsTabRoute = (route) => {
  const to = resolveRoute(route);
  if (to !== routeParts(route).join('/')) {
    try { window.history.replaceState(null, '', `#${to}`); } catch { /* the old hash stays; the page is still right */ }
  }
  return to;
};

// A tab's words in the address: its slug, else its id.
const tabSlug = (tabs, id) => {
  const t = (tabs || []).find((x) => x.id === id);
  return (t && (t.slug || t.id)) || id;
};

/* What `route` says about `page`'s tabs ([{id, slug?}]): the tab (the
 * fallback when it names none or one the page doesn't have), the markers
 * after it, and the address to show instead when it isn't the canonical
 * one (an id for a slug, an unknown tab), else null. */
const readRouteTab = (route, page, tabs, fallback) => {
  const parts = routeParts(resolveRoute(route));
  if (parts[0] !== page || parts.length < 2) return { tab: fallback, rest: [], fix: null };
  const hit = (tabs || []).find((t) => (t.slug || t.id) === parts[1] || t.id === parts[1])
    || (tabs || []).find((t) => (t.aliases || []).includes(parts[1]));
  if (!hit) return { tab: fallback, rest: [], fix: page };
  const slug = hit.slug || hit.id;
  const fix = slug === parts[1] ? null : [page, slug, ...parts.slice(2)].join('/');
  return { tab: hit.id, rest: parts.slice(2), fix };
};

/* A page's tabs, kept in the address (#<page>/<tab>). Returns
 * [tab, setTab, rest]: setTab writes the tab's address as a new history
 * entry; Back, Forward and a link to another tab of this page move the tab
 * here; `rest` holds the markers after the tab (['setup']). An address for
 * another page leaves the tab alone (the page is on its way out). */
/* A choice this browser remembers (a list's sort): React state kept in
 * localStorage under `key`. Only a value in `allowed` is ever returned, so
 * an old or hand-edited one is the default again; a browser that keeps
 * nothing (private window) just doesn't remember. */
const usePersistedState = (key, fallback, allowed) => {
  const [value, setValue] = React.useState(() => {
    try {
      const v = localStorage.getItem(key);
      if (v != null && allowed.includes(v)) return v;
    } catch { /* not kept */ }
    return fallback;
  });
  const set = React.useCallback((v) => {
    setValue(v);
    try { localStorage.setItem(key, v); } catch { /* not kept */ }
  }, [key]);
  return [value, set];
};

const useRouteTab = (page, tabs, fallback) => {
  const tabsRef = React.useRef(tabs);
  tabsRef.current = tabs;
  const [at, setAt] = useState(() => readRouteTab(currentRoute(), page, tabs, fallback));
  useEffect(() => {
    const follow = () => {
      const route = currentRoute();
      if (routePage(resolveRoute(route)) !== page) return;
      setAt(readRouteTab(route, page, tabsRef.current, fallback));
    };
    window.addEventListener('hashchange', follow);
    return () => window.removeEventListener('hashchange', follow);
  }, [page, fallback]);
  // An id where the slug goes, or a tab this page doesn't have: say what is
  // showing, in place (no new history entry).
  useEffect(() => {
    if (at.fix == null || routePage(currentRoute()) !== page) return;
    try { window.history.replaceState(null, '', `#${at.fix}`); } catch { /* the address stays as typed */ }
  }, [at.fix, page]);
  const setTab = React.useCallback((id) => {
    setAt({ tab: id, rest: [], fix: null });
    const to = `${page}/${tabSlug(tabsRef.current, id)}`;
    try { if (currentRoute() !== to) window.location.hash = to; } catch { /* no location */ }
  }, [page]);
  return [at.tab, setTab, at.rest];
};

/* Open Settings on a tab (by its id or slug): its address. A Settings page
 * already on screen follows the address (useRouteTab). */
const settingsTabHref = (tab) => `#settings/${tab}`;
const openSettingsTab = (tab) => {
  try { window.location.hash = `settings/${tab}`; } catch { /* no location */ }
};

/* "needs internet · Settings → Privacy → Internet", the link opening that tab. */
const NeedsInternetNote = ({ compact = false }) => (
  <span className={`needs-internet${compact ? ' compact' : ''}`} title={INTERNET_OFF_MESSAGE}
        style={{ display: 'inline-flex', alignItems: 'center', gap: 4,
                 fontSize: compact ? 11 : 12, color: 'var(--fg-muted)' }}>
    <Icon name="wifi-off" size={compact ? 12 : 13}/>
    <span>needs internet · </span>
    <a href="#settings/internet" className="needs-internet-link">
      Settings → Privacy → Internet
    </a>
  </span>
);

/* What to say for a field a save answered with a reason: a change that is
 * live but not saved (`off_unsaved`) says so itself; anything else wasn't
 * saved. */
const saveRefusal = (res, name, why) => (
  ((res && res.off_unsaved) || []).includes(name) ? why : `not saved: ${why}`);

/* Was this rejected apiFetch the server refusing because the internet is
 * turned off? 409 with INTERNET_OFF_MESSAGE as the detail — or the plugin
 * installer's coded envelope, code `internet_off`. */
const isInternetOffError = (err) => {
  if (!err) return false;
  const nested = err.detail && err.detail.detail;
  if (nested && typeof nested === 'object' && nested.error && nested.error.code === 'internet_off') return true;
  if (err.status !== 409) return false;
  const text = (typeof nested === 'string' && nested) || String(err.message || '');
  return text.includes(INTERNET_OFF_MESSAGE);
};

/* ---- Avatar (deterministic colour from initial) ------------- */
const avaPalette = {
  K: ['oklch(0.86 0.05 75)',  'oklch(0.72 0.12 60)'],
  S: ['oklch(0.86 0.05 200)', 'oklch(0.62 0.14 220)'],
  A: ['oklch(0.86 0.05 145)', 'oklch(0.62 0.14 160)'],
  R: ['oklch(0.86 0.05 30)',  'oklch(0.62 0.14 30)'],
  default: ['oklch(0.86 0.04 80)', 'oklch(0.66 0.04 80)']
};
const Avatar = ({ name = '', size }) => {
  const initial = (name[0] || '?').toUpperCase();
  const [a, b] = avaPalette[initial] || avaPalette.default;
  return (
    <span className={`ava ${size === 'lg' ? 'lg' : ''}`}
          style={{ background: `linear-gradient(135deg, ${a}, ${b})` }}>
      {initial}
    </span>
  );
};

/* ---- Card --------------------------------------------------- */
const Card = ({ title, sub, action, padded = false, children }) => (
  <section className="card">
    {(title || action) && (
      <div className="card-head">
        <div>
          {title && <div className="t">{title}</div>}
          {sub   && <div className="s">{sub}</div>}
        </div>
        {action}
      </div>
    )}
    <div className={`card-body ${padded ? 'padded' : ''}`}>{children}</div>
  </section>
);

/* ---- Empty state -------------------------------------------- */
const Empty = ({ title, sub, glyph = 'sleeping', action }) => {
  const Glyph = glyph === 'headphones' ? HeadphonesDomovoi : SleepingDomovoi;
  const size = glyph === 'headphones' ? 104 : 92;
  return (
    <div className="empty">
      <div className="ill"><Glyph size={size}/></div>
      <div className="t">{title}</div>
      {sub && <div className="s">{sub}</div>}
      {action && <div style={{ marginTop: 12 }}>{action}</div>}
    </div>
  );
};

/* What a panel shows when its read was refused for want of the household
 * token — a room's conversations, a person's memories: household speech
 * and personal content, which the server reads to paired devices only.
 * data.js has already opened the "pair this browser" prompt (and the page
 * re-reads once a credential arrives); this keeps the panel from saying
 * "nothing here" while that prompt is up, or after it was dismissed. */
const PairedOnlyEmpty = ({ what }) => (
  <Empty glyph="sleeping" title="paired devices only"
         sub={`pair this browser, or sign in, to read ${what}`}/>
);

/* ---- Buttons ------------------------------------------------ */
const Button = ({ variant = 'secondary', icon, children, ...rest }) => (
  <button className={`btn btn-${variant}`} {...rest}>
    {icon && <Icon name={icon} size={14}/>}
    {children}
  </button>
);
// type="button" unless the caller says otherwise: an icon button inside a
// form (a row's remove, a "hear it" play) must never submit it, which a
// bare <button> does (Routines' editor, Testing's web board, 2026-12-04).
const IconButton = ({ name, type = 'button', ...rest }) => (
  <button type={type} className="btn btn-ghost btn-icon" {...rest}>
    <Icon name={name} size={14}/>
  </button>
);

/* ---- Info tip ----------------------------------------------- */
/* A small (i) button that shows a longer explanation. It opens on hover,
 * on keyboard focus and on click or tap (touch screens have no hover).
 * A click pins it open; Esc or a tap outside closes it. The text sits
 * in a plain panel next to the button and is announced as the button's
 * description while it shows. */
let _infoTipSeq = 0;
const InfoTip = ({ label, children, width = 320 }) => {
  const [hover, setHover] = React.useState(false);
  const [pinned, setPinned] = React.useState(false);
  const [focused, setFocused] = React.useState(false);
  const wrapRef = React.useRef(null);
  const btnRef = React.useRef(null);
  const idRef = React.useRef(null);
  if (idRef.current == null) { _infoTipSeq += 1; idRef.current = `info-tip-${_infoTipSeq}`; }
  const open = hover || pinned || focused;
  const close = () => { setHover(false); setPinned(false); setFocused(false); };
  React.useEffect(() => {
    if (!open) return undefined;
    const onDoc = (e) => { if (wrapRef.current && !wrapRef.current.contains(e.target)) close(); };
    const onKey = (e) => {
      if (e.key !== 'Escape') return;
      e.preventDefault();
      setHover(false); setPinned(false); setFocused(false);
    };
    document.addEventListener('pointerdown', onDoc);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('pointerdown', onDoc);
      document.removeEventListener('keydown', onKey);
    };
  }, [open]);
  return (
    <span ref={wrapRef} style={{ position: 'relative', display: 'inline-flex', verticalAlign: 'middle' }}
          onPointerEnter={(e) => { if (e.pointerType === 'mouse') setHover(true); }}
          onPointerLeave={(e) => { if (e.pointerType === 'mouse') setHover(false); }}>
      <button ref={btnRef} type="button" className="btn btn-ghost btn-icon" aria-label={label}
              aria-expanded={open} aria-describedby={open ? idRef.current : undefined}
              onClick={() => { if (pinned) close(); else setPinned(true); }}
              onFocus={() => setFocused(true)}
              onBlur={() => setFocused(false)}>
        <Icon name="info" size={14}/>
      </button>
      {open && (
        <span id={idRef.current} role="tooltip"
              style={{ position: 'absolute', top: '100%', left: 0, zIndex: 50, marginTop: 4,
                       width, maxWidth: 'calc(100vw - 32px)', padding: '8px 10px',
                       background: 'var(--surface)', color: 'var(--fg)',
                       border: '1px solid var(--border)', borderRadius: 8,
                       boxShadow: 'var(--shadow-md)', fontSize: 12, lineHeight: 1.45,
                       whiteSpace: 'normal', textAlign: 'left' }}>
          {children}
        </span>
      )}
    </span>
  );
};

/* ---- Cover art ---------------------------------------------- */
/* GET /api/music/library/{id}/cover (web/backend/api/music.py
 * track_cover) answers with the picture built into the file, else the
 * album folder's cover / folder / front / album image, read on request,
 * or a 404 when there is neither. <CoverArt> draws any cover URL at a
 * fixed size — width and height set up front, so a row never jumps when
 * the picture lands — lazily and decoded off the main thread, over a quiet
 * placeholder that simply stays when there is nothing to show.
 *
 * A URL that failed is remembered for the life of the page (coverMisses),
 * so a re-render, a page flipped back to, or the same track in another
 * row never asks again: one request per artless track per visit, not one
 * per render, and nothing logged from here. A library cover is remembered
 * without its ?size= (coverMissKey): a track with no art has none at any
 * size, so the 40px row's 404 also spares the 200px player its request.
 *
 * Sizes: the original picture can be 1.5 MB, so every library cover the
 * dashboard draws asks for a thumbnail, `?size=` s (160px long edge), m
 * (320), l (512) or xl (768), a WebP with its own ETag (track_cover). The
 * bucket is the smallest whose edge covers the tile at 2x (coverBucket):
 * table cells and cards (<= 80px) get s, the expanded player's 200px tile
 * l, the OS media controls xl. A server too old to know `size` ignores it
 * and sends the original, as before. */
const coverMisses = new Set();
const COVER_BUCKETS = [['s', 160], ['m', 320], ['l', 512], ['xl', 768]];
/* The bucket for a tile `css` px wide (or a bucket name, passed through). */
const coverBucket = (css) => {
  if (typeof css === 'string' && COVER_BUCKETS.some(([b]) => b === css)) return css;
  const need = Number(css) * 2;
  if (!Number.isFinite(need)) return 'xl';
  const hit = COVER_BUCKETS.find(([, edge]) => edge >= need);
  return hit ? hit[0] : 'xl';
};
const MUSIC_COVER_PATH = /\/api\/music\/library\/[^/?#]+\/cover(?:\?|$)/;
/* `url` with its ?size= set to `css`'s bucket (or dropped, css == null),
 * every other parameter (?v=) kept. Only a music library cover is touched:
 * an audiobook's or a podcast's URL comes back as it was. */
const coverUrlAtSize = (url, css) => {
  if (typeof url !== 'string' || !MUSIC_COVER_PATH.test(url)) return url;
  const at = url.indexOf('?');
  const path = at < 0 ? url : url.slice(0, at);
  const params = (at < 0 ? '' : url.slice(at + 1)).split('&')
    .filter((p) => p && p !== 'size' && !p.startsWith('size='));
  if (css != null) params.push(`size=${coverBucket(css)}`);
  return params.length ? `${path}?${params.join('&')}` : path;
};
/* What a miss is remembered under: the URL without its size. */
const coverMissKey = (url) => coverUrlAtSize(url, null);
const coverMissed = (url) => !!url && coverMisses.has(coverMissKey(url));
/* The cover's version (V059): a track row's `cover_v`, carried on the URL
 * as ?v= so the browser's cached picture (and a remembered miss) is
 * replaced exactly when the art changes. `library.cover.changed` names the
 * tracks whose version just moved; remembered here, so a tile drawn from a
 * row read before the change (the player bar, a room card) asks for the
 * new picture on its next render too. */
const coverVersions = new Map();
let coverVersionsListening = false;
/* Listen once the page's state socket is running anyway: never starts it
 * (a page without live state, or a test harness, keeps none open). */
const listenForCoverVersions = () => {
  if (coverVersionsListening || typeof stateBus === 'undefined' || !stateBus
      || !stateBus.shouldRun || !stateBus.subscribe) return;
  coverVersionsListening = true;
  stateBus.subscribe((ev) => {
    if (!ev || ev.type !== 'library.cover.changed') return;
    const tracks = (ev.data && Array.isArray(ev.data.tracks)) ? ev.data.tracks : [];
    for (const t of tracks) {
      if (t && t.id != null && Number.isFinite(t.cover_v)) {
        coverVersions.set(t.id, Math.max(t.cover_v, coverVersions.get(t.id) || 0));
      }
    }
  });
};
/* A track's cover URL. `size` is the tile's CSS px (or a bucket name) and
 * adds ?size=; left out, the URL names the original picture (the player's
 * queue items keep that form, and each place that draws one sizes it). */
const libraryCoverUrl = (trackId, coverV, size) => {
  if (trackId == null) return null;
  listenForCoverVersions();
  const known = coverVersions.get(trackId);
  const v = Math.max(Number.isFinite(coverV) ? coverV : 0, known || 0);
  const url = `${typeof API_BASE === 'string' ? API_BASE : ''}/api/music/library/${encodeURIComponent(trackId)}/cover`
    + (v > 0 || Number.isFinite(coverV) ? `?v=${v}` : '');
  return size == null ? url : coverUrlAtSize(url, size);
};
/* The artists a track credits beyond the one its artist line already
 * names (schemas.Track `artists`, in the file's order): what the library
 * shows, quietly, as "with B, C". '' when there are none. */
const creditedWith = (t) => {
  const names = (t && Array.isArray(t.artists)) ? t.artists : [];
  const shown = String((t && t.artist) || '').toLowerCase();
  const extra = names.filter((n) => typeof n === 'string' && n.trim()
    && !shown.includes(n.trim().toLowerCase()));
  return extra.length ? `with ${extra.join(', ')}` : '';
};
const CoverArt = ({ src, size = 40, radius = 'var(--r-sm)', icon = 'music',
                    background = 'var(--sunken)', iconColor = 'var(--fg-faint)' }) => {
  // 'loading' (the <img> is in, still invisible) · 'shown' · 'none', held
  // with the src it belongs to. A tile that stays mounted while its src
  // changes (the player bar, a room card moving to the next track) starts
  // over in the very render that brings the new src — not one commit later
  // from an effect, which drew the new URL under the last picture's 'shown'
  // and put a known-missing cover into an <img> (a second request and a
  // second 404 line on the console).
  const fresh = src && !coverMissed(src) ? 'loading' : 'none';
  const [held, setHeld] = React.useState({ src, state: fresh });
  if (held.src !== src) setHeld({ src, state: fresh });
  const state = held.src === src ? held.state : fresh;
  const shown = state === 'shown';
  return (
    <span data-cover={state}
          style={{ position: 'relative', display: 'inline-flex', alignItems: 'center', justifyContent: 'center',
                   width: size, height: size, flexShrink: 0, overflow: 'hidden', verticalAlign: 'middle',
                   borderRadius: radius, border: '1px solid var(--border)',
                   background: shown ? 'transparent' : background, color: iconColor }}>
      {!shown && icon && <Icon name={icon} size={Math.max(10, Math.round(size * 0.4))}/>}
      {state !== 'none' && (
        <img src={src} alt="" width={size} height={size} loading="lazy" decoding="async" draggable={false}
             onLoad={() => setHeld({ src, state: 'shown' })}
             onError={() => { coverMisses.add(coverMissKey(src)); setHeld({ src, state: 'none' }); }}
             style={{ position: 'absolute', inset: 0, width: '100%', height: '100%',
                      objectFit: 'cover', opacity: shown ? 1 : 0 }}/>
      )}
    </span>
  );
};

/* ---- Delete confirmation ------------------------------------ */
/* The one confirm every destructive delete in the dashboard goes
 * through. Files shipped its own while Settings had none at all — the
 * first click on a trash icon deleted a trained wake word, its recorded
 * clips or an uploaded Piper voice with nothing in between (F-009).
 * `children` is the body (default: the plain "can't be undone" line);
 * `title` names what is about to go, so the operator can tell a
 * misclick from the row they meant. Clicking the backdrop cancels,
 * except while the delete is in flight. */
const DeleteConfirmDialog = ({ open = true, title = 'Delete?', busy = false, confirmLabel = 'Delete',
                               icon = 'trash-2', onCancel, onConfirm, confirmDisabled = false, children }) => {
  if (!open) return null;
  return (
    <div style={{ position: 'fixed', inset: 0, zIndex: 90, background: 'rgba(0,0,0,0.45)',
                  display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 20 }}
         onClick={busy ? undefined : onCancel}>
      <div role="dialog" aria-modal="true" aria-label={title} onClick={(e) => e.stopPropagation()}
           style={{ width: 'min(460px, 100%)', background: 'var(--card)',
                    border: '1px solid var(--border)', borderRadius: 'var(--r-lg)',
                    boxShadow: 'var(--shadow-md), var(--inner-highlight)', overflow: 'hidden' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10, padding: '13px 16px',
                      borderBottom: '1px solid var(--border-soft)' }}>
          <Icon name={icon} size={16}/>
          <strong style={{ fontSize: 14 }}>{title}</strong>
        </div>
        <div style={{ padding: '14px 16px', display: 'flex', flexDirection: 'column', gap: 10,
                      fontSize: 13, color: 'var(--fg-muted)' }}>
          {children || <div>This can’t be undone.</div>}
        </div>
        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, padding: '12px 16px',
                      borderTop: '1px solid var(--border-soft)' }}>
          <Button icon="x" disabled={busy} onClick={onCancel}>Cancel</Button>
          <Button variant="primary" icon={icon} disabled={busy || confirmDisabled} onClick={onConfirm}
                  style={{ background: 'var(--danger)', borderColor: 'var(--danger)',
                           color: 'var(--danger-fg)' }}>
            {busy ? 'Deleting…' : confirmLabel}
          </Button>
        </div>
      </div>
    </div>
  );
};

/* ---- In-page confirm / prompt -------------------------------- */
/* The dashboard's own answer to window.confirm and window.prompt, which an
 * embedded browser (and some phone webviews) dismisses without ever showing,
 * so the press that asked did nothing. Both return a promise:
 *
 *   if (!await askConfirm('Restart now?', { confirmLabel: 'Restart' })) return;
 *   const name = await askPrompt('Rename chat', { value: title });   // null = cancelled
 *
 * One dialog at a time; a second ask waits for the first. Escape and the
 * backdrop cancel. `message` keeps its line breaks. */
const InPageAsk = ({ ask, onDone }) => {
  const [text, setText] = React.useState(ask.value || '');
  // `check` = { label, note, checked, onDone }: one optional tick beside the
  // question; onDone hears its value when the person says yes.
  const [checked, setChecked] = React.useState(!!(ask.check && ask.check.checked));
  const done = (ok) => {
    if (ok && ask.check) ask.check.onDone(checked);
    onDone(ask.input ? (ok ? text : null) : !!ok);
  };
  React.useEffect(() => {
    const h = (e) => { if (e.key === 'Escape') done(false); };
    window.addEventListener('keydown', h);
    return () => window.removeEventListener('keydown', h);
  });
  return (
    <div style={{ position: 'fixed', inset: 0, zIndex: 110, background: 'rgba(0,0,0,0.45)',
                  display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 20 }}
         onClick={() => done(false)}>
      <div role="dialog" aria-modal="true" aria-label={ask.title} onClick={(e) => e.stopPropagation()}
           style={{ width: 'min(480px, 100%)', background: 'var(--card)',
                    border: '1px solid var(--border)', borderRadius: 'var(--r-lg)',
                    boxShadow: 'var(--shadow-md), var(--inner-highlight)', overflow: 'hidden' }}>
        <div style={{ padding: '13px 16px', borderBottom: '1px solid var(--border-soft)' }}>
          <strong style={{ fontSize: 14 }}>{ask.title}</strong>
        </div>
        <div style={{ padding: '14px 16px', fontSize: 13, color: 'var(--fg-muted)',
                      whiteSpace: 'pre-wrap', display: 'flex', flexDirection: 'column', gap: 10 }}>
          <div>{ask.message}</div>
          {ask.check && (
            <label className="ask-check" style={{ display: 'flex', gap: 8, alignItems: 'flex-start',
                                                  color: 'var(--fg)', cursor: 'pointer' }}>
              <input type="checkbox" checked={checked} onChange={(e) => setChecked(e.target.checked)}/>
              <span>
                {ask.check.label}
                {ask.check.note && <span style={{ display: 'block', color: 'var(--fg-muted)' }}>{ask.check.note}</span>}
              </span>
            </label>
          )}
          {ask.input && (
            <input autoFocus value={text} onChange={(e) => setText(e.target.value)}
                   onKeyDown={(e) => { if (e.key === 'Enter') done(true); }}
                   style={{ font: 'inherit', padding: '6px 8px', borderRadius: 'var(--r-md)',
                            border: '1px solid var(--border)', background: 'var(--bg)', color: 'var(--fg)' }}/>
          )}
        </div>
        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, padding: '12px 16px',
                      borderTop: '1px solid var(--border-soft)' }}>
          <Button onClick={() => done(false)}>Cancel</Button>
          <Button variant="primary" onClick={() => done(true)}>{ask.confirmLabel}</Button>
        </div>
      </div>
    </div>
  );
};
const inPageAsks = { queue: [], root: null, host: null, busy: false };
const inPageNext = () => {
  const st = inPageAsks;
  if (st.busy || !st.queue.length) return;
  const ask = st.queue.shift();
  st.busy = true;
  if (!st.host) {
    st.host = document.createElement('div');
    document.body.appendChild(st.host);
    st.root = ReactDOM.createRoot(st.host);
  }
  const finish = (v) => { st.root.render(null); st.busy = false; ask.resolve(v); inPageNext(); };
  st.root.render(<InPageAsk ask={ask} onDone={finish}/>);
};
const inPageAsk = (message, o) => new Promise((resolve) => {
  inPageAsks.queue.push({ message: String(message), title: 'Are you sure?', confirmLabel: 'OK', ...o, resolve });
  inPageNext();
});
const askConfirm = (message, o = {}) => inPageAsk(message, o);
/* What upgrading a satellite does to its room, in the same words wherever
 * one is asked for: the room drawer, and About & updates. */
const SAT_UPGRADE_EFFECT = 'It is out for a minute or so, then comes back on the house’s version. '
  + 'If the new software won’t start, it goes back by itself.';
const askPrompt = (message, o = {}) => inPageAsk(message, { title: message, confirmLabel: 'OK', ...o, input: true });

/* The pending-delete state a list panel needs to put DeleteConfirmDialog
 * in front of its delete handler:
 *
 *   const del = useDeleteConfirm((item) => remove(item));
 *   <IconButton name="trash-2" onClick={() => del.request(item, { title, body })}/>
 *   {del.node}
 *
 * `perform` runs on confirm and the dialog closes once it settles — a
 * failure is the caller's to report (its guard/toast), not the dialog's. */
const useDeleteConfirm = (perform) => {
  const [pending, setPending] = React.useState(null);   // { item, title, body, confirmLabel }
  const [busy, setBusy] = React.useState(false);
  const performRef = React.useRef(perform);
  performRef.current = perform;
  const request = (item, { title, body, confirmLabel } = {}) =>
    setPending({ item, title, body, confirmLabel });
  const cancel = () => { if (!busy) setPending(null); };
  const confirm = async () => {
    if (!pending) return;
    setBusy(true);
    try { await performRef.current(pending.item); }
    finally { setBusy(false); setPending(null); }
  };
  const node = pending ? (
    <DeleteConfirmDialog title={pending.title} busy={busy} confirmLabel={pending.confirmLabel}
                         onCancel={cancel} onConfirm={confirm}>
      {pending.body}
    </DeleteConfirmDialog>
  ) : null;
  return { request, cancel, confirm, pending, node };
};

/* ---- Time helpers ------------------------------------------- */
/* Use wall-clock NOW so relative timestamps tick as data flows in.
 * The skill's demo bundle pinned NOW to a fixed sample date so its
 * static fixtures rendered deterministic "2m ago" labels; the wired
 * UI takes timestamps from the live DB and needs the real clock. */
const relTime = (iso) => {
  if (!iso) return '—';
  const t = new Date(iso);
  const s = (new Date() - t) / 1000;
  if (s < 30) return 'just now';
  if (s < 90) return '1m ago';
  if (s < 3600) return `${Math.round(s/60)}m ago`;
  if (s < 86400) return `${Math.round(s/3600)}h ago`;
  return `${Math.round(s/86400)}d ago`;
};
/* A server- or feed-supplied link that may be rendered as an <a href>:
 * only http(s) qualifies, everything else (and a missing value) is null so
 * the caller renders plain text instead. Pages re-check even though the
 * server nulls other schemes at ingest — the page stays safe on its own. */
const webHref = (url) => (typeof url === 'string' && /^https?:/i.test(url.trim()) ? url.trim() : null);
/* Bytes → "1.2 MB". Lives HERE, in the shared kit, because every page script
 * shares one global scope under Babel-in-browser: two pages each declaring
 * their own top-level `const fmtBytes` is a SyntaxError that kills whichever
 * script loads second — and a page that never registers falls back to the
 * Music page (index.html's route map), which is how a duplicate helper once
 * turned the Files tab into Music. One definition, used everywhere. */
const fmtBytes = (n) => {
  if (n == null) return '—';
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
};

const fmtDur = (sec) => {
  if (sec == null) return '—';
  const m = Math.floor(sec / 60); const s = Math.floor(sec % 60);
  return `${m}:${s.toString().padStart(2,'0')}`;
};

/* Spare-device satellites (S0, 2026-10-12). `s.supports` is what a
 * connected device declared it can do (domovoi/satellite_abilities.py);
 * null means it sent no list — every Pi — and then everything is offered,
 * exactly as before. Shared here because the Satellites tab and the Wake
 * words tab both ask. A phone in room mode always sends its list, so a
 * null list on a phone board (offline, or not known) offers nothing: a
 * Restart or config it would refuse is a misleading control. */
const SAT_PHONE_BOARDS = ['android_room', 'ios_room'];
const satCan = (s, ability) => {
  if (!s) return true;
  if (Array.isArray(s.supports)) return s.supports.includes(ability);
  return !SAT_PHONE_BOARDS.includes(s.board);
};
const SAT_BOARD_LABELS = { linux_pc: 'Linux PC', windows_pc: 'Windows PC', android_room: 'Android room' };
/* The board badge: the spare-device kinds by name, any other board only
 * when the device declared a list. A Pi (adopted board, no list) gets
 * none, as before. */
const satBoardLabel = (s) => {
  if (!s || !s.board) return null;
  if (SAT_BOARD_LABELS[s.board]) return SAT_BOARD_LABELS[s.board];
  return Array.isArray(s.supports) ? s.board : null;
};

/* ---- Satellites inside their room (1.5.0) ----------------------------
 * A room is a place; a satellite is a device in it. Health is the
 * server's, defined once (domovoi/room_health.py, on GET /api/rooms): each
 * satellite carries `kind` and `health` {state: ok|warn|down|off, reasons,
 * label, hears}, each room `health` {state: ok|warn|deaf|empty, label}.
 * Nothing here works health out: it only draws what the server said, and
 * never by colour alone (a label, an aria name and a shape go with it). */
// Icon by kind: a Pi or a spare PC, a phone in room mode, a tablet.
// A video satellite gets none yet.
const SAT_KIND_ICON = { voice: 'audio-lines', phone: 'smartphone', tablet: 'tablet' };
const SAT_HEALTH_TONE = { ok: 'ok', warn: 'warn', down: 'err', off: 'idle' };
const ROOM_HEALTH_TONE = { ok: 'ok', warn: 'warn', deaf: 'err', empty: 'idle' };
// The shape that goes with a room's colour: never colour alone.
const ROOM_HEALTH_ICON = { ok: 'circle-check', warn: 'triangle-alert', deaf: 'circle-x' };
const satelliteName = (sat, roomName) =>
  (sat && sat.name) || (roomName ? `Satellite for the ${roomName}` : (sat && sat.satellite_id) || 'satellite');
// "Kitchen phone, online, needs upgrade": what a tooltip and a screen reader say.
const satHealthName = (sat, roomName) => {
  const label = sat && sat.health && sat.health.label;
  return `${satelliteName(sat, roomName)}${label ? `, ${label}` : sat && sat.connected ? ', online' : ', offline'}`;
};
/* The room drawer's address (Settings → Rooms): the room, or the room on
 * one satellite (its Satellites tab, that device open). The page reads it
 * on load and on every change (satellites.jsx roomDrawerTarget), so a link
 * from Home, Health or a notification lands in the drawer. */
const roomDrawerHref = (roomId, satId) =>
  `#settings/rooms/room/${encodeURIComponent(roomId)}${satId ? `/sat/${encodeURIComponent(satId)}` : ''}`;
const satDrawerHref = (satId) => `#settings/rooms/sat/${encodeURIComponent(satId)}`;
/* The room a GET /api/satellites row belongs to (`rooms`: GET /api/rooms's
 * list): the room with its id, else the room holding the satellite of that
 * id (a second device has a row of its own). Null when neither. */
const roomForRow = (row, rooms) => {
  const roomList = Array.isArray(rooms) ? rooms : [];
  if (!row) return null;
  return roomList.find((r) => r.room_id === row.room_id)
    || roomList.find((r) => (r.satellites || []).some((x) => x.satellite_id === row.room_id))
    || null;
};
/* The name a person reads for a room: its display name from GET /api/rooms
 * (`rooms`, what the room drawer's header shows: "Kitchen"), found by the
 * room's id or by one of its satellites' ids; the id ("kitchen") only when
 * the room has no name or the rooms aren't known (a guest, before the read
 * answers). Owner decision 2026-11-30: a room card never shows the id. */
const roomDisplayName = (id, rooms) => {
  if (id == null) return '';
  const room = roomForRow({ room_id: id }, rooms);
  return (room && room.name) || String(id);
};
/* A room card's title: the room it belongs to (roomForRow), else the id. */
const roomCardName = (row, room) => (room && room.name) || (row ? row.room_id : '');
/* A row that is a satellite of ANOTHER room, already drawn by that room's
 * card: the Rooms page and Home don't draw it as a room of its own. A room
 * with no row of its own (its satellites all still waiting to connect, so
 * no music player yet) is drawn by its first satellite's row, which then
 * stands in for the room. Before GET /api/rooms answers (or for a guest,
 * who can't read it) a row another row lists among its `devices` is hidden
 * too, so the card doesn't show and then vanish. */
const rowIsOtherRoomsSatellite = (row, rooms, rows) => {
  const rowList = Array.isArray(rows) ? rows : [];
  if (!row) return false;
  if (Array.isArray(rooms)) {
    if (rooms.some((r) => r.room_id === row.room_id)) return false;
    const home = roomForRow(row, rooms);
    if (!home) return false;
    if (rowList.some((x) => x.room_id === home.room_id)) return true;
    const ids = new Set((home.satellites || []).map((x) => x.satellite_id));
    const first = rowList.find((x) => ids.has(x.room_id));
    return !!first && first.room_id !== row.room_id;
  }
  return rowList.some((x) => x !== row && x.room_id !== row.room_id
    && (x.devices || []).some((d) => d.satellite_id === row.room_id));
};

/* One small icon per satellite of a room, each a link to the room drawer
 * on that satellite, coloured by its health with a shape mark in the
 * corner (dot ok, triangle warn, square down, ring off) and its health in
 * words as the aria name and tooltip. Before them, the room's roll-up in
 * words with its own shape. On a phone the row shows four and "+N". */
const SAT_ICONS_PHONE_MAX = 4;
const SatelliteHealthIcons = ({ room, className = '' }) => {
  if (!room || !Array.isArray(room.satellites)) return null;
  const shown = room.satellites.filter((s) => SAT_KIND_ICON[s.kind || 'voice']);
  const rh = room.health;
  if (!shown.length && !(rh && rh.state && rh.state !== 'empty')) return null;
  const more = shown.length - SAT_ICONS_PHONE_MAX;
  return (
    <div className={`sat-hicons ${className}`.trim()} data-health={rh ? rh.state : undefined}>
      {rh && rh.state !== 'empty' && (
        <span className="room-health-label" data-health={rh.state} title={`${room.name}: ${rh.label}`}>
          {ROOM_HEALTH_ICON[rh.state] && <Icon name={ROOM_HEALTH_ICON[rh.state]} size={12}/>}
          <span>{rh.label}</span>
        </span>
      )}
      {shown.map((s, i) => {
        const state = (s.health && s.health.state) || (s.connected ? 'ok' : 'down');
        const name = satHealthName(s, room.name);
        return (
          <a key={s.satellite_id} href={roomDrawerHref(room.room_id, s.satellite_id)}
             className={`sat-hicon${i >= SAT_ICONS_PHONE_MAX ? ' extra' : ''}`} data-state={state}
             title={name} aria-label={name}>
            <Icon name={SAT_KIND_ICON[s.kind || 'voice']} size={14}/>
            <span className="sat-hmark" aria-hidden="true"/>
          </a>
        );
      })}
      {more > 0 && (
        <a className="sat-hmore" href={roomDrawerHref(room.room_id)}
           aria-label={`${more} more satellites in the ${room.name}`}>+{more}</a>
      )}
    </div>
  );
};

/* ---- Toast (page-level helper) ----------------------------- */
/*
 * Stacked: every fire() gets its OWN toast box with its OWN removal
 * timer. The old single-slot version let a burst of messages truncate
 * each other — toast A's cleanup timer would clear replacement toast B
 * after a few hundred ms, so long error details vanished unread.
 * Longer messages linger longer (up to 12 s); click a toast to dismiss.
 *
 * An error that must be read can STAY: fire(msg, { stay: true }) gives a
 * toast with no timer, an error dot and its own close button, and only
 * that button (or the page) removes it: a tap on its text doesn't, so it
 * can be read, or selected, on a phone. `detail` is a second, muted line;
 * `actions` ([{ label, onClick, title }]) are buttons under it, each of
 * which closes the toast; `key` names it, so a later toast with the same
 * key replaces it and the third return value, dismissKey(key), removes it
 * (a page clears an action's error when that action is tried again). The
 * Models page's pulls, deletes and switches use it (2026-10-13: an error
 * there vanished on its own before it could be read).
 *
 * "Ask Domovoi about this" (help.jsx): an error that stays has it always;
 * any toast has it with `help: { code }` (reportMutationFailure passes the
 * error's code). It opens help prefilled with the code, the message and the
 * page. `help: false` leaves it off.
 *
 * `tone` ('info' | 'ok' | 'warn' | 'err') colours the toast's left rail
 * and dot. Default: 'err' for one that stays or carries help (a failure:
 * reportMutationFailure), 'info' otherwise. An error is announced as an
 * alert, anything else as a polite status.
 *
 * Where (2026-11-05, owner: toasts at the bottom went unnoticed): at the
 * TOP of the screen, centred, just under the topbar and the container
 * guard's banner (--guard-banner-h, set while it shows), 15px text, and in
 * the OTHER theme's palette (.theme-invert, colors_and_type.css): a light
 * toast on a dark page, a dark one on a light page. Inside a plugin's
 * frame the brand tokens are the plugin's accent for that other theme
 * (PluginPageFrame, styles.css), never amber.
 */
const TOAST_TONES = ['info', 'ok', 'warn', 'err'];
const useToast = () => {
  const [items, setItems] = React.useState([]);
  const nextId = React.useRef(0);
  const dismiss = (id) => setItems((cur) => cur.filter((t) => t.id !== id));
  const dismissKey = React.useCallback(
    (key) => setItems((cur) => cur.filter((t) => t.key !== key)), []);
  const fire = (msg, opts) => {
    const o = opts && typeof opts === 'object' ? opts : {};
    const id = ++nextId.current;
    const text = String(msg);
    const item = { id, text, key: o.key || null, stay: !!o.stay,
                   detail: o.detail ? String(o.detail) : null,
                   actions: Array.isArray(o.actions) ? o.actions : null,
                   help: o.help === false ? null : (o.help || (o.stay ? {} : null)) };
    item.tone = TOAST_TONES.includes(o.tone) ? o.tone
      : (item.stay || (item.help && o.help) ? 'err' : 'info');
    setItems((cur) => [...cur.filter((t) => !item.key || t.key !== item.key), item]);
    if (item.stay) return;
    const ttl = Math.min(12000, 2400 + text.length * 35);
    setTimeout(() => dismiss(id), ttl);
  };
  /* z-index 110 — ABOVE every layer in the ladder styles.css states
   * (overlays 80, files modal 90, modals 100). At 60 it sat UNDER the
   * full-screen editor overlays, which are opaque: every "Saved" and
   * every "Save failed" fired from inside the document, spreadsheet or
   * whiteboard editor was painted behind the thing that fired it, so the
   * editor looked like it had done nothing at all. A toast reports what
   * just happened to the surface the operator is looking at, so it has to
   * clear whatever that surface is — the same argument that raised
   * .cal-modal-bg from 30 to 100. Above the timer alert cards
   * (TimerFireAlerts, 85), which stay until dismissed: the answer to a
   * press must never sit under them. At the top since 2026-11-05 (it was
   * lifted off the bottom edge by --dock-bottom and --player-h), so the
   * phone's tab strip and the docked player are no longer in its way. The
   * stack spans the viewport less a 16px gutter each side and lets clicks
   * through between toasts (.toast-stack, styles.css).
   *
   * ONE stack for the whole dashboard (2026-11-05, owner: notifications as
   * uniform as possible): index.html has a static #toast-host, and every
   * useToast, the shell's notices (ToastNotice) and the "Domovoi has been
   * updated" bar go into it, so toasts from two hooks (a page's and the
   * container guard's) stack instead of overlapping. Without the host (the
   * standalone doc/sheet pages, the test harnesses) a hook draws its own
   * stack in the same place. Inside a plugin's frame the group carries the
   * plugin's other-theme accent (PluginToastAccent), never amber. */
  const askAbout = (t) => {
    dismiss(t.id);
    if (window.DomovoiHelp) {
      window.DomovoiHelp.open({ code: (t.help && t.help.code) || null,
                                message: [t.text, t.detail].filter(Boolean).join(' — ') });
    }
  };
  const accent = useToastAccent();
  const node = items.length > 0 && toastInStack(
    <div className="toast-group" style={accent || undefined}>
      {items.map((t) => (t.stay ? (
        <div key={t.id} className="toast toast-stay" data-tone={t.tone}
             role={t.tone === 'err' ? 'alert' : 'status'}>
          <div className="toast-stay-row">
            <span className="toast-stay-dot"><StatusDot tone={t.tone === 'info' ? 'brand' : t.tone}/></span>
            <div className="toast-stay-body">
              <div className="toast-stay-text">{t.text}</div>
              {t.detail && <div className="toast-stay-detail">{t.detail}</div>}
            </div>
            <IconButton name="x" title="dismiss" aria-label="dismiss" onClick={() => dismiss(t.id)}/>
          </div>
          {((t.actions && t.actions.length > 0) || t.help) && (
            <div className="toast-stay-actions">
              {(t.actions || []).map((a, i) => (
                <Button key={i} variant={i === 0 ? 'primary' : 'secondary'} title={a.title}
                        onClick={() => { dismiss(t.id); a.onClick(); }}>{a.label}</Button>
              ))}
              {t.help && (
                <Button icon="circle-help" title="open help about this error" onClick={() => askAbout(t)}>
                  ask Domovoi about this
                </Button>
              )}
            </div>
          )}
        </div>
      ) : (
        <div key={t.id} className="toast toast-brief" data-tone={t.tone} onClick={() => dismiss(t.id)} title="dismiss"
             role={t.tone === 'err' ? 'alert' : 'status'}>
          <StatusDot tone={t.tone === 'info' ? 'brand' : t.tone} live={t.tone === 'info'}/>
          <span className="toast-text">{t.text}</span>
          {t.help && (
            <button type="button" className="toast-help" title="open help about this error"
                    onClick={(e) => { e.stopPropagation(); askAbout(t); }}>ask Domovoi about this</button>
          )}
        </div>
      )))}
    </div>
  );
  return [fire, node, dismissKey];
};

/* The plugin frame's accent for the OTHER theme, for toasts drawn inside
 * it (PluginPageFrame provides it). createContext is absent in the render
 * harness, so both ends tolerate its absence. */
const PluginToastAccent = React.createContext ? React.createContext(null) : null;
const useToastAccent = () => (PluginToastAccent && React.useContext ? React.useContext(PluginToastAccent) : null);

/* Put a toast group (or a notice) into the one shared stack, #toast-host
 * (index.html), or, where there is none, into a stack of its own. */
const toastInStack = (el) => {
  const host = typeof document !== 'undefined' && document.getElementById
    ? document.getElementById('toast-host') : null;
  if (host && typeof ReactDOM !== 'undefined' && ReactDOM.createPortal) return ReactDOM.createPortal(el, host);
  return <div className="toast-stack theme-invert">{el}</div>;
};

/* A notice that stays until acted on (the shell's "plugins changed —
 * reload"): the toast look, in the same stack, above the fading toasts
 * (.toast-notice, styles.css). `actions` [{ label, onClick, title }], the
 * first one primary; `onDismiss` adds a close button. A status, or an
 * alert for tone 'err'. */
const ToastNotice = ({ text, detail = null, tone = 'info', actions = [], onDismiss = null }) => toastInStack(
  <div className="toast toast-stay toast-notice" data-tone={tone} role={tone === 'err' ? 'alert' : 'status'}>
    <div className="toast-stay-row">
      <span className="toast-stay-dot"><StatusDot tone={tone === 'info' ? 'brand' : tone}/></span>
      <div className="toast-stay-body">
        <div className="toast-stay-text">{text}</div>
        {detail && <div className="toast-stay-detail">{detail}</div>}
      </div>
      {onDismiss && <IconButton name="x" title="dismiss" aria-label="dismiss" onClick={onDismiss}/>}
    </div>
    {actions.length > 0 && (
      <div className="toast-stay-actions">
        {actions.map((a, i) => (
          <Button key={i} variant={i === 0 ? 'primary' : 'secondary'} title={a.title} onClick={a.onClick}>{a.label}</Button>
        ))}
      </div>
    )}
  </div>
);

/* ---- The dashboard's one restart ------------------------------ */

// The update unit's last result (last_update.status) → pill.
const UPDATE_RESULT_PILL = {
  ok:              { tone: 'ok',   label: 'applied' },
  running:         { tone: 'live', label: 'in progress' },
  rolled_back:     { tone: 'warn', label: 'rolled back' },
  rollback_failed: { tone: 'err',  label: 'rollback failed' },
  failed:          { tone: 'err',  label: 'failed' },
  aborted:         { tone: 'warn', label: 'not applied' },
  refused:         { tone: 'warn', label: 'not applied' },
};

/* What a GET /api/config/version answer says is waiting for a restart.
 * restart_required covers both halves; code_restart_required is the
 * pulled-code half alone (a core from before plugin staging has no such
 * field, and then restart_required meant exactly that). */
const pendingRestart = (v) => {
  const plugins = (v && Array.isArray(v.plugins_pending_restart)) ? v.plugins_pending_restart : [];
  const code = !!(v && (v.code_restart_required !== undefined ? v.code_restart_required : v.restart_required));
  return { any: !!(v && v.restart_required), code, plugins };
};
// "radio 1.1.0 → 1.2.0"
const pluginUpgradeLabel = (p) => `${p.slug} ${p.from_version} → ${p.to_version}`;

/* The commit the update unit's next run compares the checkout with: the
 * one it last applied and saw healthy (apply-update.sh keeps it as
 * applied_sha), as the unit's last result (last_update) tells it. An `ok`
 * run, a plain restart's or a full update's, applied its to_sha; any other
 * left that record where it found it, at its from_sha (a rolled-back
 * update writes it back; a failed, refused or aborted one never touches
 * it). Null without a result, or from one that can't say. */
const unitAppliedSha = (last) => {
  if (!last || typeof last !== 'object') return null;
  const sha = last.status === 'ok' ? last.to_sha : last.from_sha;
  return typeof sha === 'string' && /^[0-9a-f]{7,64}$/.test(sha) ? sha : null;
};

/* Why a restart pressed now would be the update unit's FULL update and not
 * its plain restart, as a clause for the confirm; null when it would not
 * be, or the GET /api/config/version answer `v` can't say.
 *
 * With domovoi-update.service (restart_mode "update") every restart runs
 * apply-update.sh, which compares the checkout's HEAD with the commit it
 * last applied (unitAppliedSha). The same commit: its plain restart (stop,
 * start, health check; seconds). Anything else: the full update (a backup
 * first, about 70 s on the Beelink, dependencies and migrations if they
 * changed, health and plugin checks, a rollback on failure). "Restart
 * Domovoi" means the first and meets the second when
 *   - pulled code is waiting to load (code_restart_required), which the
 *     page may learn only at the press: pulled after the panel read the
 *     version;
 *   - code was loaded outside the unit (pulled, then the core restarted by
 *     hand): nothing is waiting, but the unit last applied another commit.
 * A staged plugin upgrade sets restart_required too, but leaves the
 * checkout the unit's commit: its plain restart loads it. Without the unit
 * a restart is the same bounce either way. */
const restartRunsFullUpdate = (v) => {
  if (!v || v.restart_mode !== 'update') return null;
  const checkout = String(v.checkout_sha || '').replace(/-dirty$/, '');
  const pulled = pendingRestart(v).code
    ? `Pulled code is waiting to load (running ${v.running_sha || v.sha}, checked out ${checkout})`
    : null;
  const applied = unitAppliedSha(v.last_update);
  // The unit's record decides, as it does in the script; what the core
  // happens to run doesn't.
  if (applied && /^[0-9a-f]{4,64}$/.test(checkout)) {
    if (applied.startsWith(checkout)) return null;
    return pulled || `The checkout (${checkout}) isn’t the commit the update unit last applied (${applied.slice(0, 7)})`;
  }
  // No readable record (last_update null): nothing to compare with, so a
  // restart with nothing waiting is taken for the plain one. Pulled code
  // waiting is a full update all the same: what the unit starts from (its
  // record, or the commit the pull recorded, git_version.pull) is the
  // running commit, not the checkout.
  return pulled;
};

/* What a restart the server says is under way (restart_in_progress) runs,
 * in RestartUnderwayNote's props: with the update unit, its update, unless
 * the unit's own record says this run is its plain restart (nothing new
 * since the commit it last applied); without the unit, the bounce, `plain`
 * when nothing was waiting to load. */
const underwayRuns = (v) => {
  if (v && v.restart_mode === 'update') {
    const run = v.last_update;
    const quick = !!(run && run.status === 'running' && run.mode === 'restart');
    return { updating: !quick, plain: quick };
  }
  return { updating: false, plain: !pendingRestart(v).any };
};

/* Follow a restart or update the server says is under way to its end,
 * asking for nothing: one this page did not start, or started before a
 * reload (the page forgets its press; the server doesn't), from another
 * tab, or by hand (sudo systemctl start domovoi-update). The same quiet
 * wait as restartDomovoiServer's, inside the same ServerRestart window:
 * the server goes away on purpose, and no read refused meanwhile opens a
 * prompt.
 *
 *   core       the version answer that said it is under way
 *   live       false once the caller is gone: the wait stops and says
 *              nothing, and onSettled is not called
 *   onSettled  the wait is over, whichever way — re-read what you show
 *
 * Over when the server answers with restart_in_progress clear. How it went
 * is the update unit's result when that is the run followed: the one
 * running when the follow began, or a newer one. Resolves true when it
 * went well. */
const followServerRestart = async ({ core, fire, live = () => true, onSettled = () => {} }) => {
  const updating = !!(core && core.restart_mode === 'update');
  const what = underwayRuns(core).updating ? 'update' : 'restart';
  const startRun = core && core.last_update;
  let endWindow = () => {};
  try { endWindow = ServerRestart.begin(); } catch { /* data.js without it */ }
  const settled = async () => {
    endWindow();
    endWindow = () => {};
    try { await onSettled(); } catch { /* the caller's re-read reports itself */ }
  };
  const deadline = Date.now() + (updating ? 15 * 60000 : 90000);
  while (Date.now() < deadline) {
    await new Promise((r) => setTimeout(r, 2000));
    if (!live()) { endWindow(); return false; }
    let v = null;
    try { v = await apiGet('/api/config/version', { quiet: true }); } catch { continue; }
    if (!live()) { endWindow(); return false; }
    if (!v || typeof v !== 'object' || v.restart_in_progress) continue;
    await settled();
    const run = v.last_update;
    const followed = !!run && (!startRun || run.started_at !== startRun.started_at
                               || startRun.status === 'running');
    if (followed && run.status !== 'ok' && run.status !== 'running') {
      fire(run.error || `${what} ${(UPDATE_RESULT_PILL[run.status] || {}).label || run.status} — see journalctl -u domovoi-update`);
      return false;
    }
    fire(`restarted — now running ${v.running_sha || v.sha || 'new code'}`);
    return true;
  }
  if (!live()) { endWindow(); return false; }
  fire(updating
    ? `the ${what} is taking longer than expected — check journalctl -u domovoi-update`
    : 'restart is taking longer than expected — check the service by hand');
  await settled();
  return false;
};

/* For a card that offers a restart (Settings → About & updates, the Plugins page's
 * restart card): while the server says one is under way that the card is
 * not waiting on itself, follow it (followServerRestart) and return what
 * runs (underwayRuns); null otherwise. The card offers nothing that would
 * start another meanwhile.
 *
 *   core       the card's GET /api/config/version answer
 *   busy       the card's own restart is in flight (restartDomovoiServer
 *              is already waiting on it)
 *   enabled    false while the card shows nothing a restart concerns
 *   onSettled  the follow is over — re-read the version
 *
 * A server still busy after a follow ends (another run started meanwhile)
 * is followed again. */
const useServerRestartFollow = ({ core, fire, onSettled, busy = false, enabled = true }) => {
  const serverBusy = !!(enabled && core && core.restart_in_progress);
  const [following, setFollowing] = React.useState(null);
  const [round, setRound] = React.useState(0);
  const latest = React.useRef(null);
  latest.current = { core, fire, onSettled };
  React.useEffect(() => {
    if (!serverBusy || busy) return undefined;
    let live = true;
    const { core: c, fire: f, onSettled: s } = latest.current;
    setFollowing(underwayRuns(c));
    followServerRestart({ core: c, fire: f, live: () => live, onSettled: () => (s ? s() : undefined) })
      .finally(() => { if (live) { setFollowing(null); setRound((n) => n + 1); } });
    return () => { live = false; setFollowing(null); };
  }, [serverBusy, busy, round]);
  if (busy) return null;
  return following || (serverBusy ? underwayRuns(core) : null);
};

/* Bounce domovoi-core + domovoi-web — or, with domovoi-update.service
 * installed, start it — and wait until the server is back with nothing
 * left to restart. Settings → About & updates ("Restart to apply changes", and
 * "Restart Domovoi" whenever nothing is waiting) and the Plugins page
 * ("restart to finish the upgrade") all press this one, so they can't
 * drift into different restarts.
 *
 *   core      the last GET /api/config/version answer (restart_mode,
 *             last_update, started_at). The wait measures against a fresh
 *             read taken at the press: the panel's copy can predate a
 *             restart done some other way, and the first answer after the
 *             press would then look like this restart already done.
 *   question  the confirm's first line; the default is the pulled-code one
 *   plain     a restart with nothing waiting to load (About & updates'
 *             "Restart Domovoi", after editing domovoi/.env by hand, say):
 *             the confirm says what a restart interrupts rather than what
 *             applying code does, and with the update unit its plain
 *             restart (no backup, no migrations) is what runs. Unless the
 *             unit would run its full update instead (restartRunsFullUpdate):
 *             then the press is asked as that before anything happens — in
 *             the one confirm when the panel's copy already shows it, in a
 *             second one when only the fresh read at the press does (code
 *             pulled, or loaded by hand, after the panel read the
 *             version) — and it is told and waited for as the update it is
 *   onStart   the operator said yes and the restart is being asked for.
 *             Its argument is what they said yes to, as RestartUnderwayNote's
 *             props: { updating, plain }, `updating` for the update unit's
 *             update and `plain` for a restart with nothing to load
 *   onUnderway the server took it (or went away answering): from here
 *             until onSettled it is restarting, and the caller says so.
 *             Its argument is what runs, in the same props (a second
 *             confirm, or a server changed since, can make it differ)
 *   onSettled the wait is over, whichever way — re-read what you show (a
 *             full update declined at the second confirm ends here too:
 *             the panel's copy was out of date)
 *
 * Resolves true once the server is back on a fresh start (its started_at
 * moved; with the update unit, a finished run newer than the press) with
 * restart_required clear. restart_required alone is no proof: a plain
 * restart never set it, and the old server still answers for a moment
 * after the press.
 *
 * One at a time. A restart already under way when the press reads the
 * server (restart_in_progress: another tab's, one started by hand, or this
 * page's own from before a reload), or that the server names when it
 * refuses this one (in_progress), is followed instead (followServerRestart)
 * and nothing more is asked for; the wait for this one also waits out
 * restart_in_progress.
 *
 * A view-only tab (reloaded, so it holds the cookie and no admin sign-in)
 * is refused the restart and data.js pops the login modal; the modal comes
 * down the moment the sign-in succeeds (auth.js signedIn) and data.js
 * replays the restart. Everything after that is THIS flow's to report:
 * the server going away mid-answer is the restart working, every poll
 * while it is away is quiet, and no read refused while it is coming back
 * opens a prompt (ServerRestart, data.js). */
// `confirmed`: the caller asked already (a Windows install's one "Update
// Domovoi" asks once for the pull, the restart and the Windows part).
const restartDomovoiServer = async ({ core, fire, question, plain = false, confirmed = false, onStart = () => {},
                                      onUnderway = () => {}, onSettled = () => {} }) => {
  const updating = !!(core && core.restart_mode === 'update');
  const updateText =
    'This backs up the database, updates dependencies and migrations if ' +
    'they changed, and restarts domovoi-core and domovoi-web. If they ' +
    'don’t come back healthy it rolls everything back. Voice is ' +
    'unavailable meanwhile, usually for under a minute, longer when ' +
    'dependencies change.';
  // A plain press the update unit would run as its full update, asked as
  // that. `again`: the operator has already said yes to a quick restart.
  const fullUpdateText = (why, again) =>
    `${again ? 'Run the full update instead?' : 'Restart Domovoi now, as a full update?'}\n\n` +
    `${why}, so this restart runs the update unit’s full update, not ` +
    `${again ? 'the quick restart you said yes to' : 'a quick restart'}. ${updateText}`;
  const fullBy = (v) => (plain ? restartRunsFullUpdate(v) : null);
  // How the card tells a restart (onStart's and onUnderway's argument): a
  // plain one as such, anything else through the update unit as its update.
  const told = (fullUpdate, mode) => ({
    updating: mode === 'update' && (!plain || !!fullUpdate),
    plain: plain && !fullUpdate,
  });
  // What the confirm asks, from the panel's copy.
  const asked = fullBy(core);
  if (!confirmed && !await askConfirm(asked
    ? fullUpdateText(asked, false)
    : plain
    ? `${question || 'Restart Domovoi now?'}\n\n` +
      'domovoi-core and domovoi-web restart, so changes to domovoi/.env ' +
      'take effect. Voice and this dashboard are back in a few seconds, and ' +
      'rooms reconnect on their own. Music playing in a room may stop; ' +
      'ask for it again if it does.'
    : updating
    ? `${question || 'Apply the pulled code?'}\n\n${updateText}`
    : `${question || 'Restart the Domovoi services to load the pulled code?'}\n\n` +
      'This bounces domovoi-core and domovoi-web. Voice is unavailable for ' +
      'a few seconds and connected rooms reconnect on their own.'
  )) return false;
  onStart(told(asked, updating ? 'update' : 'restart'));
  // The server as it is now, not as the panel last read it (see `core`).
  const readNow = async (fallback) => {
    try {
      const now = await apiGet('/api/config/version', { quiet: true });
      if (now && typeof now === 'object') return now;
    } catch { /* the copy in hand will have to do */ }
    return fallback;
  };
  let before = await readNow(core);
  // Already under way: follow that one; asking for another would bounce
  // the services out from under it.
  const join = async (v) => {
    try { onUnderway(underwayRuns(v)); } catch {}
    fire(`${underwayRuns(v).updating ? 'an update' : 'a restart'} is already under way — waiting for it to finish`);
    return await followServerRestart({ core: v, fire, onSettled });
  };
  if (before && before.restart_in_progress) return await join(before);
  let full = fullBy(before);
  if (full && !asked) {
    // Asked as a quick restart, and the server as it is now says the unit
    // would run its full update (a pull landed after the panel read the
    // version, say): ask again, as that, before anything happens.
    if (!await askConfirm(fullUpdateText(full, true))) {
      // Nothing was asked for, and the panel's copy is out of date.
      try { await onSettled(); } catch { /* the caller's re-read reports itself */ }
      return false;
    }
    // A question can stand a while: measure against the server after it.
    before = await readNow(before);
    full = fullBy(before);
  }
  const kind = before && before.restart_mode === 'update' ? 'update' : 'restart';
  // What runs.
  const how = told(full, kind);
  const plainRun = how.plain;
  const previousRun = before && before.last_update ? before.last_update.started_at : null;
  const previousStart = before && before.started_at != null ? before.started_at : null;
  // The server has been seen away since the press: a poll went unanswered,
  // or the restart's own answer was cut off.
  let wentAway = false;
  // A new process since the press: its boot time moved — or, from a server
  // that can't say when it started, it has been away.
  const startedAgain = (v) => (previousStart != null && v.started_at != null
    ? v.started_at !== previousStart : wentAway);
  const what = plainRun ? 'restart' : 'update';

  // From the moment the server takes the restart until the wait is over:
  // reads that are refused while it comes back open no prompt, and a login
  // modal still standing (one that opened between the press and the
  // answer) comes down — no password can be checked by a server on its way
  // down, and the progress here is what the operator needs to see.
  let endWindow = () => {};
  const underway = () => {
    try { endWindow = ServerRestart.begin(); } catch { /* data.js without it */ }
    try { if (typeof Auth !== 'undefined' && Auth.modalOpen) Auth.closeModal(); } catch {}
    try { onUnderway(how); } catch {}
  };
  // Waits for the caller's re-read (onSettled may return a promise), so
  // the button does not offer the restart again for a moment on the
  // version the panel read before it.
  const settled = async () => {
    endWindow();
    endWindow = () => {};
    try { await onSettled(); } catch { /* the caller's re-read reports itself */ }
  };

  // After the bounce the server is briefly gone; a failed poll is the
  // expected middle of a successful restart, not an error to report — and
  // so is any other answer a server still coming up gives (a 502 from a
  // web whose core is still booting, say). The poll is quiet: it never
  // opens a prompt.
  //
  // With the update unit the wait is longer (a backup, maybe a dependency
  // sync, a migration and a health check), and it ends early when the unit
  // records a result for THIS run: a refused or rolled-back update never
  // clears restart_required the way a successful one does, or it clears it
  // by going BACK, which must not read as "restarted onto the new code".
  //
  // Without it, the server is back when a NEW core answers (startedAgain)
  // with nothing left to restart. The old one keeps answering for a moment
  // after the press (the bounce fires a second after the answer), and with
  // nothing waiting it has nothing left to restart either.
  const waitForServer = async (mode) => {
    const deadline = Date.now() + (mode === 'update' ? 15 * 60000 : 90000);
    while (Date.now() < deadline) {
      await new Promise((r) => setTimeout(r, 2000));
      try {
        const v = await apiGet('/api/config/version', { quiet: true });
        const run = v && v.last_update;
        const newRun = run && run.started_at !== previousRun && run.status !== 'running';
        if (mode === 'update' && newRun && run.status !== 'ok') {
          await settled();
          // The script's error already says what happened ("update to … failed
          // at health and was rolled back to …").
          fire(run.error || `${what} ${(UPDATE_RESULT_PILL[run.status] || {}).label || run.status} — see journalctl -u domovoi-update`);
          return false;
        }
        if (v && !v.restart_required && !v.restart_in_progress
            && (mode === 'update' ? newRun : startedAgain(v))) {
          await settled();
          fire(`restarted — now running ${v.running_sha || v.sha || 'new code'}`);
          return true;
        }
      } catch (e) {
        // still down, or not all the way up — keep waiting
        wentAway = true;
      }
    }
    fire(mode === 'update'
      ? `the ${what} is taking longer than expected — check journalctl -u domovoi-update`
      : 'restart is taking longer than expected — check the service by hand');
    await settled();
    return false;
  };

  try {
    let res = await apiPost('/api/config/version/restart', {});
    // Something is switched off but not saved: the server says what, and
    // asks before it restarts.
    if (res && res.needs_confirm) {
      if (!await askConfirm(`${res.error} Restart anyway?`, { confirmLabel: 'Restart anyway' })) return false;
      res = await apiPost('/api/config/version/restart', { restart_anyway: true });
    }
    if (res && res.ok) {
      underway();
      fire(how.updating ? 'updating…' : 'restarting…');
      return await waitForServer(res.mode || kind);
    }
    // Another restart got there first (a second tab, a double press).
    if (res && res.in_progress) return await join(before);
    fire(`restart failed: ${(res && res.error) || 'unknown'}`);
    return false;
  } catch (e) {
    // A status means the SERVER answered — most often 403, because
    // mutations are Bearer-only and the dashboard cookie alone doesn't
    // authorize them. Treating that as "probably restarting" leaves the
    // button spinning for 90s over a request that never left the house.
    // Only a connection-level failure (no status) can mean the bounce cut
    // us off mid-request, and that is the case worth polling through.
    //
    // data.js signs in and re-sends the restart on its own, so a 401/403
    // still arriving here is a dismissed prompt, not a lost action.
    if (e && e.authCancelled) {
      fire('restart cancelled — not signed in');
    } else if (e && e.status) {
      reportMutationFailure(fire, 'restart', e);
    } else {
      wentAway = true;
      underway();
      fire(how.updating ? 'updating…' : 'restarting…');
      return await waitForServer(kind);
    }
    return false;
  }
};

/* The line a restart button's card shows while restartDomovoiServer
 * waits for the server (between onUnderway and onSettled): the server is
 * away on purpose, and the card says so instead of leaving a spinning
 * button and a two-second toast to explain a dashboard that stopped
 * answering. */
const RestartUnderwayNote = ({ updating, plain = false }) => (
  <div className="restart-underway" style={{ fontSize: 12, color: 'var(--fg-muted)' }}>
    {plain
      ? 'Restarting — the dashboard can’t reach the Domovoi server for a few seconds; this shows the version it’s running when it answers.'
      : updating
      ? 'Updating — backing up, applying and restarting the Domovoi services. The dashboard can’t reach the server meanwhile (usually under a minute); this shows the new version when it answers.'
      : 'Restarting — the dashboard can’t reach the Domovoi server for a few seconds; this shows the new version when it answers.'}
  </div>
);

/* What to run instead when the host can't restart itself
 * (restart_capable false). The core names the command (restart_command):
 * null on a host without systemd — a Windows or development box — where
 * there is no one command to give. From a core older than that field, the
 * command for its restart_mode, which is what this always said. */
const restartByHandCommand = (v) => {
  if (v && Object.prototype.hasOwnProperty.call(v, 'restart_command')) return v.restart_command || null;
  return v && v.restart_mode === 'update'
    ? 'sudo systemctl start domovoi-update.service'
    : 'sudo systemctl restart domovoi-core domovoi-web';
};

/* The line a restart button gives way to on such a host (Settings →
 * Version, the Plugins page's restart card): why, and what to run. */
const RestartByHandHint = ({ version, style }) => {
  const cmd = restartByHandCommand(version);
  // The core's reason is a clause ("systemctl not found — not a systemd host").
  const why = String((version && version.restart_hint) || 'This host can’t restart itself')
    .replace(/[.\s]*$/, '.');
  return (
    <div className="mono restart-by-hand" style={{ fontSize: 11, color: 'var(--fg-faint)', ...(style || {}) }}>
      {why}
      {cmd ? ' Run by hand:' : ' Restart the Domovoi services the way they were started.'}
      {cmd && <div style={{ userSelect: 'all', color: 'var(--fg-muted)', marginTop: 4 }}>{cmd}</div>}
    </div>
  );
};

/* "Restart now?" after a save that only a restart applies (OWNER REQUEST
 * 2026-11-12: after adding the AcoustID key there was no hint where the
 * restart button was). Every place that gets a restart_required answer
 * from a save renders this under the save: Settings → Advanced, Internet,
 * the model switch.
 *
 *   words  what the save touched, in words ("song recognition key"); the
 *          caller's own labels, as it showed them before
 *   asked  true right after a save: the question, with Restart now and
 *          Later. false (a page read that still lists names): only the
 *          standing notice, since nobody has just saved anything
 *   fire   the page's toast, else this card's own
 *
 * Restart now is restartDomovoiServer, the same restart About & updates'
 * "Restart Domovoi" runs (same Bearer, same wait for the server to come
 * back, same "one at a time"); the card IS the question, so the first
 * confirm is skipped — except where the update unit would run its full
 * update, which is still asked as that. Later leaves the notice, and the
 * restart stays at Settings → About & updates. Not signed in as an admin:
 * the button signs in first. A host that can't restart itself (no sudoers
 * grant, no systemd) gets the command to run instead of a button that
 * can't work. */
const RestartAfterSave = ({ words = [], asked = true, fire: fireProp = null }) => {
  const [ownFire, toastNode] = useToast();
  const fire = fireProp || ownFire;
  const admin = useAdminSignedIn();
  const [core, setCore] = React.useState(null);
  const [later, setLater] = React.useState(!asked);
  const [runs, setRuns] = React.useState(null);
  const [busy, setBusy] = React.useState(false);
  const [done, setDone] = React.useState(false);
  React.useEffect(() => {
    let live = true;
    apiGet('/api/config/version', { quiet: true })
      .then((v) => { if (live && v && typeof v === 'object') setCore(v); })
      .catch(() => { /* the restart reads it again at the press */ });
    return () => { live = false; };
  }, []);
  const list = (words || []).filter(Boolean).join(', ');
  const many = (words || []).filter(Boolean).length > 1;
  const capable = !(core && core.restart_capable === false);
  const go = async () => {
    if (!admin) { try { Auth.openModal(); } catch { /* auth.js absent */ } return; }
    setBusy(true);
    try {
      const ok = await restartDomovoiServer({
        core, fire, plain: true, confirmed: !restartRunsFullUpdate(core),
        onStart: (how) => setRuns(how || { plain: true }),
        onUnderway: (how) => setRuns(how || { plain: true }),
        onSettled: () => {},
      });
      if (ok) setDone(true);
      return !!ok;
    } finally {
      setBusy(false); setRuns(null);
    }
  };
  if (done) {
    return (
      <div className="restart-after-save restart-done" style={{ fontSize: 12, color: 'var(--ok-ink)', marginBottom: 8 }}>
        restarted ✓{list ? ` — ${list} ${many ? 'are' : 'is'} in effect now` : ''}
        {toastNode}
      </div>
    );
  }
  const button = !capable ? null : (
    <Button variant={later ? 'secondary' : 'primary'} icon="rotate-cw" onClick={go} disabled={busy}>
      {busy ? 'Restarting…' : admin ? 'Restart now' : 'Sign in to restart'}
    </Button>
  );
  const note = busy && runs ? <RestartUnderwayNote updating={!!runs.updating} plain={!!runs.plain}/> : null;
  const byHand = !capable ? <RestartByHandHint version={core} style={{ marginTop: 6 }}/> : null;
  if (later && !busy) {
    return (
      <div className="restart-after-save restart-notice"
           style={{ fontSize: 12, color: 'var(--warn-ink)', marginBottom: 8, display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
        <span>saved — restart the Domovoi server to apply{list ? `: ${list}` : ''}</span>
        {button}
        {byHand}
        {toastNode}
      </div>
    );
  }
  return (
    <div className="restart-after-save restart-prompt" role="group" aria-label="Restart Domovoi now?"
         style={{ padding: '10px 12px', marginBottom: 8, borderRadius: 'var(--r-sm)',
                  background: 'oklch(0.8 0.16 60 / 0.12)', border: '1px solid var(--warn)',
                  fontSize: 13, lineHeight: 1.5 }}>
      <div className="restart-prompt-text">
        {list
          ? <>{many ? 'Saved: ' : ''}<strong>{many ? list : list.charAt(0).toUpperCase() + list.slice(1)}</strong>{many ? '. ' : ' saved. '}</>
          : 'Saved. '}
        {many ? 'They take' : 'It takes'} effect after Domovoi restarts (about 30 seconds; music and voice pause briefly).
      </div>
      {note}
      <div style={{ display: 'flex', gap: 8, marginTop: 8, alignItems: 'center', flexWrap: 'wrap' }}>
        {button}
        {!busy && <Button variant="ghost" onClick={() => setLater(true)}>Later</Button>}
      </div>
      {byHand}
      {toastNode}
    </div>
  );
};

/* ---- a core that doesn't answer (incident 2026-10-14) ------------------
 * Every other restart in the dashboard asks the CORE to restart itself,
 * which a frozen core can't do: on 2026-10-14 the dashboard was up, the
 * core wasn't, and only a power cycle helped. Here an admin gets "Restart
 * the core": the web process ends it and the system starts it again
 * (GET/POST /api/config/core/restart, web/backend/core_restart.py), then
 * this waits for /api/health to say the core answers. Only a core whose
 * event loop gives no answer at all for longer than its own watchdog waits
 * is ever ended (a busy core, or one whose database is down, is not), so a
 * press can take up to that long: the status read is polled meanwhile, and
 * each read counts toward it. Shown only where it works (the read says
 * `capable`); otherwise the reason and the command to run by hand, or that
 * the core is starting. Nothing at all for a viewer without the admin
 * sign-in, or while the core's loop answers. Settings → About & updates, Settings →
 * Rooms, Settings → Health (a core that is down) and Home's "isn't answering"
 * row use it. */
const CORE_BACK_WAIT_MS = 4 * 60 * 1000;
const CORE_BACK_POLL_MS = 2000;
const CORE_STATUS_POLL_MS = 5000;

const coreAnswersAgain = async (deadline) => {
  while (Date.now() < deadline) {
    await new Promise((r) => setTimeout(r, CORE_BACK_POLL_MS));
    try {
      const r = await fetch('/api/health', { cache: 'no-store' });
      if (r.ok) {
        const h = await r.json();
        if (h && h.domovoi_reachable) return true;
      }
    } catch { /* the dashboard itself restarting: keep waiting */ }
  }
  return false;
};

const CoreRestart = ({ onBack, style }) => {
  const admin = useAdminSignedIn();
  const { data: st, refresh } = useApiObject(admin ? '/api/config/core/restart' : null, { quiet: true });
  const [fire, node] = useToast();
  const [busy, setBusy] = React.useState(false);
  // While the core is silent, read again now and then: the button follows
  // the core, and the server counts the silence a press needs.
  const silent = !!(admin && st && !st.answering);
  React.useEffect(() => {
    if (!silent || busy) return undefined;
    const t = setInterval(() => { refresh(); }, CORE_STATUS_POLL_MS);
    return () => clearInterval(t);
  }, [silent, busy, refresh]);
  if (!admin || !st || st.answering) return null;
  const press = async () => {
    if (!await askConfirm(
      'Restart the Domovoi core?\n\n' +
      'It isn’t answering. The dashboard first makes sure it is really stuck ' +
      '(no answer at all for about a minute, longer than the core waits before ' +
      'it restarts itself), then ends it, and the system starts it again. ' +
      'Rooms and the app reconnect by themselves.'
    )) return;
    setBusy(true);
    try {
      const res = await apiPost('/api/config/core/restart', {});
      if (!res || !res.ok) {
        fire(res && res.answering
          ? 'the core is answering again'
          : `couldn’t restart the core: ${(res && res.error) || 'no answer'}`);
        refresh();
        return;
      }
      const back = await coreAnswersAgain(Date.now() + CORE_BACK_WAIT_MS);
      fire(back ? 'the core is back' : 'the core hasn’t answered yet: it may still be loading');
      refresh();
      if (back && onBack) onBack();
    } catch (e) {
      reportMutationFailure(fire, 'restart the core', e);
    } finally {
      setBusy(false);
    }
  };
  let body;
  if (busy) {
    body = (
      <Button variant="primary" icon="refresh-cw" disabled
              title="Restart the core only acts on a core that stays silent; this can take up to a minute">
        Making sure it’s stuck, then restarting…
      </Button>
    );
  } else if (st.starting) {
    body = <span className="core-restart-why" style={{ fontSize: 12, color: 'var(--fg-muted)' }}>{st.why || 'the core is starting · give it a minute'}</span>;
  } else if (st.capable) {
    body = (
      <Button variant="primary" icon="rotate-cw" onClick={press}
              title="The core isn’t answering: end it and let the system start it again">
        Restart the core
      </Button>
    );
  } else {
    body = (
      <span className="mono core-restart-why" style={{ fontSize: 11, color: 'var(--fg-faint)' }}>
        {String(st.why || 'The dashboard can’t restart the core here').replace(/[.\s]*$/, '.')}
        {st.manual_command && (
          <> Run by hand: <span style={{ userSelect: 'all', color: 'var(--fg-muted)' }}>{st.manual_command}</span></>
        )}
      </span>
    );
  }
  return (
    <span className="core-restart" style={{ display: 'inline-flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', ...(style || {}) }}>
      {body}
      {node}
    </span>
  );
};

/* ---- Tabs (page-level helper) ------------------------------ */
// Keeps the active tab visible in a strip that has scrolled sideways.
// Moves only the strip's own scrollLeft — scrollIntoView would also
// scroll the page vertically.
const revealTab = (el) => {
  const strip = el && el.parentElement;
  if (!strip || strip.scrollWidth <= strip.clientWidth) return;
  const left = el.offsetLeft - strip.offsetLeft;
  if (left < strip.scrollLeft) strip.scrollLeft = left;
  else if (left + el.offsetWidth > strip.scrollLeft + strip.clientWidth)
    strip.scrollLeft = left + el.offsetWidth - strip.clientWidth;
};

// A strip wider than its card (Music's six tabs at 375px) scrolls
// sideways inside the card instead of pushing the page wider.
const Tabs = ({ tabs, value, onChange, padX = 0 }) => (
  // The baseline is an inset shadow, not a border-bottom: a scrolling
  // box clips at its padding edge, which would cut the active tab's
  // underline where it overlaps a real border.
  <div className="tabs-strip" style={{ display: 'flex', alignItems: 'center', gap: 0,
                boxShadow: 'inset 0 -1px 0 var(--border)',
                padding: `0 ${padX}px`, overflowX: 'auto' }}>
    {tabs.map(t => {
      const active = t.id === value;
      return (
        <button key={t.id} onClick={() => onChange(t.id)} ref={active ? revealTab : undefined}
          // Icon-only mode (set `icon` on a tab) keeps a row of many tabs from
          // overflowing — the label rides as a native hover tooltip. Tabs
          // without `icon` render their text label exactly as before.
          title={t.icon ? t.label : undefined}
          aria-label={t.icon ? t.label : undefined}
          style={{ font: 'inherit', fontSize: 13, fontWeight: 500,
                   background: 'transparent', border: 'none', cursor: 'pointer',
                   padding: t.icon ? '12px 13px' : '12px 14px', color: active ? 'var(--fg)' : 'var(--fg-muted)',
                   borderBottom: `2px solid ${active ? 'var(--brand)' : 'transparent'}`,
                   display: 'inline-flex', alignItems: 'center', gap: 6,
                   flexShrink: 0, whiteSpace: 'nowrap' }}>
          {t.icon ? <Icon name={t.icon} size={17}/> : t.label}
          {t.count != null && <span className="mono" style={{ fontSize: 10, color: 'var(--fg-faint)' }}>{t.count}</span>}
        </button>
      );
    })}
  </div>
);

/* ---- Sidebar ------------------------------------------------ */
const NavItem = ({ icon, label, badge, active, onClick }) => (
  <div className={`nav-item ${active ? 'active' : ''}`} onClick={onClick}>
    <Icon name={icon} className="ico" size={16}/>
    <span>{label}</span>
    {badge != null && <span className="badge">{badge}</span>}
  </div>
);

/* Core nav items. `order` values are the published core_nav numbers
 * (design §5.2, echoed in /api/plugins/manifest) so plugin authors can
 * slot pages deliberately. No core item shows a count (owner 2026-11-20):
 * a number beside a nav item reads as "something new here", and a
 * total of songs or people never is. Plugin badges stay, for things
 * that are happening (downloads in progress).
 *
 * The phone strip (760px and below) is this device's phone bar
 * (PHONE_BAR_DEFAULT, home · music · videos · chat, unless someone here
 * picked others in Settings → App layout); everything else is one tap away on
 * Home's "everything" grid. The desktop sidebar shows every item EXCEPT
 * home: there the brand row is the link to it (`brandLink`).
 *
 * Satellites is not here: since 2026-10-11 it is part of Settings
 * (Settings → Rooms since 2026-10-21), and the old #satellites still lands
 * on it (SETTINGS_TAB_ROUTES below). People is not a sidebar page either
 * since 2026-11-09: it is Settings → Household → People (#people opens
 * it), and only a phone bar someone set up with it still carries it
 * (`barOnly`, below). */
const CORE_NAV_ITEMS = [
  { route: 'home',       icon: 'house',       label: 'Home',       order: 1, brandLink: true },
  { route: 'chat',       icon: 'message-square', label: 'Chat',    order: 8 },
  { route: 'music',      icon: 'music',       label: 'Music',      order: 10 },
  { route: 'podcasts',   icon: 'podcast',     label: 'Podcasts',   order: 12 },
  { route: 'audiobooks', icon: 'book-open',   label: 'Audiobooks', order: 14 },
  { route: 'videos',     icon: 'film',        label: 'Videos',     order: 15 },
  // order 16 is deliberately free — the Image Generation plugin's Images
  // page slots there (nav_order 16 in its manifest) when installed.
  // Photos (1.5.0, photos.jsx): the photos, by what is in them, and the
  // people in them (its People tab while faces are on; no page of its own
  // since 2026-12-06: #faces lands there, PAGE_ROUTE_MOVES). 18 belongs to
  // News, in Tools.
  { route: 'photos',     icon: 'images',      label: 'Photos',     order: 17 },
  { route: 'news',       icon: 'newspaper',   label: 'News',       order: 18 },
  // A Settings section since 2026-11-09, on no launcher but the phone bar,
  // and there only when someone here picked it (Settings → App layout):
  // a bar saved with People keeps its tab, which opens Settings → People.
  { route: 'people',     icon: 'users',       label: 'People',     order: 20, barOnly: true },
  { route: 'calendar',   icon: 'calendar',    label: 'Calendar',   order: 40 },
  // The household's lists (V048, lists.jsx): to-do, shopping, any list it names.
  { route: 'lists',      icon: 'list-checks', label: 'Lists',      order: 42 },
  // Routines (1.6.0, routines.jsx): several things at once, from a phrase,
  // a button or a schedule.
  { route: 'routines',   icon: 'workflow',    label: 'Routines',   order: 43 },
  // The household's recipes (1.6.0, recipes.jsx): read aloud a step at a time.
  { route: 'recipes',    icon: 'chef-hat',    label: 'Recipes',    order: 44 },
  { route: 'files',      icon: 'folder',      label: 'Files',      order: 45 },
  { route: 'plugins',    icon: 'blocks',      label: 'Plugins',    order: 95 },
];

/* The sidebar's groups (owner design, 2026-11-09): Home · Chat · Media ▸ ·
 * Tools ▸ · Plugins, and a plugin page with no group stays a top-level row.
 * THE one table for a group's name and its core pages: renaming "Media" is
 * this label. A plugin page joins a group by its manifest's `nav_group`
 * (one of these ids; domovoi/plugins_runtime/manifest.py NAV_GROUPS keeps
 * the same list). `open`: open on a browser that never toggled it, so Music
 * is one click from a cold load. resolveNavTree turns this, the plugins'
 * groups and a household's own layout into what every launcher draws. */
const NAV_GROUPS = [
  { id: 'media', label: 'Media', icon: 'circle-play', open: true,
    routes: ['music', 'podcasts', 'audiobooks', 'videos', 'photos'] },
  { id: 'tools', label: 'Tools', icon: 'wrench', open: false,
    routes: ['news', 'calendar', 'lists', 'routines', 'recipes', 'files'] },
];

/* The nav tree a launcher draws, from three inputs:
 *   items    — the pages this screen may show, in nav order (navItemsFor:
 *              core and plugin, already filtered for a shared screen and
 *              the AI switch); a plugin page's manifest group rides on it
 *              as `navGroup`;
 *   override — a household's own layout, or null for the defaults:
 *              { groups: [{ id, label, items: [route, …] }], top: [route, …],
 *                order: [route | 'group:<id>', …] }
 *              (Settings → System → App layout's menu editor keeps it on
 *              the server: GET /api/nav-layout, NavLayoutStore below);
 *   groups   — the default table (NAV_GROUPS);
 *   opts     — { raw: true } for the editor: every group the layout has,
 *              empty and one-page ones too, never flattened.
 * Returns [{ kind: 'item', item } | { kind: 'group', id, label, icon, open,
 * items }] in sidebar order.
 *
 * Rules. Without an override every page sits in its default group (core:
 * the table; plugin: its nav_group), else at the top level. With one, the
 * groups are the override's, with its labels (a default group it leaves
 * out is gone); a page it lists in a group goes there, in the listed
 * order, one it lists in `top` is a top-level row; the first mention wins,
 * and a route this screen doesn't offer (unknown, a removed plugin, hidden
 * here) is ignored. A page it doesn't mention keeps its default group when
 * that group still exists, after the listed ones, else goes to the top
 * level. Rows and groups sort by nav order, a group at its first page;
 * with an override that has `order`, the top level follows it instead (a
 * top-level page by its route, a group as 'group:<id>'), and whatever it
 * doesn't name (a plugin page installed since) follows in nav order.
 * Last, the shape: a group with exactly one page is that page's row (no
 * group around one item), and an empty group is not drawn (both kept in
 * raw mode). Home (the brand row) and bar-only pages are never part of
 * it. Pure. */
const resolveNavTree = (items, override = null, groups = NAV_GROUPS, opts = null) => {
  const raw = !!(opts && opts.raw);
  const list = (items || []).filter((it) => it && !it.brandLink && !it.barOnly);
  const byRoute = new Map();
  list.forEach((it) => { if (!byRoute.has(it.route)) byRoute.set(it.route, it); });
  const pos = new Map([...byRoute.keys()].map((r, i) => [r, i]));
  const table = Array.isArray(groups) ? groups : [];
  const defaultGroup = (it) => {
    if (!it.core) return typeof it.navGroup === 'string' ? it.navGroup : null;
    const g = table.find((x) => (x.routes || []).includes(it.route));
    return g ? g.id : null;
  };
  const ov = override && typeof override === 'object' && !Array.isArray(override) ? override : null;
  const routesOf = (v) => (Array.isArray(v) ? v.filter((r) => typeof r === 'string') : []);
  let out;   // the groups: { id, label, icon, open, listed }
  if (ov && Array.isArray(ov.groups)) {
    const seen = new Set();
    out = ov.groups.filter((g) => g && typeof g.id === 'string' && g.id && !seen.has(g.id) && seen.add(g.id))
      .map((g) => {
        const base = table.find((x) => x.id === g.id) || {};
        const label = typeof g.label === 'string' && g.label.trim() ? g.label.trim() : (base.label || g.id);
        return { id: g.id, label, icon: base.icon || 'folder', open: !!base.open, listed: routesOf(g.items) };
      });
  } else {
    out = table.map((g) => ({ id: g.id, label: g.label, icon: g.icon, open: !!g.open, listed: [] }));
  }
  const ids = new Set(out.map((g) => g.id));
  const placed = new Map();   // route → group id, or null for the top level
  out.forEach((g) => g.listed.forEach((r) => { if (byRoute.has(r) && !placed.has(r)) placed.set(r, g.id); }));
  if (ov) routesOf(ov.top).forEach((r) => { if (byRoute.has(r) && !placed.has(r)) placed.set(r, null); });
  byRoute.forEach((it, r) => {
    if (placed.has(r)) return;
    const g = defaultGroup(it);
    placed.set(r, ids.has(g) ? g : null);
  });
  const members = new Map(out.map((g) => [g.id, []]));
  out.forEach((g) => g.listed.forEach((r) => {
    const m = members.get(g.id);
    if (placed.get(r) === g.id && !m.includes(r)) m.push(r);
  }));
  byRoute.forEach((it, r) => {
    const g = placed.get(r);
    if (g != null && !members.get(g).includes(r)) members.get(g).push(r);
  });
  const entries = [];
  byRoute.forEach((it, r) => { if (placed.get(r) == null) entries.push({ at: pos.get(r), key: r, e: { kind: 'item', item: it } }); });
  out.forEach((g) => {
    const its = members.get(g.id).map((r) => byRoute.get(r));
    if (!its.length && !raw) return;
    const at = its.length ? Math.min(...its.map((it) => pos.get(it.route))) : Infinity;
    entries.push({ at, key: `group:${g.id}`, e: its.length === 1 && !raw
      ? { kind: 'item', item: its[0] }
      : { kind: 'group', id: g.id, label: g.label, icon: g.icon, open: g.open, items: its } });
  });
  const rank = new Map();
  if (ov && Array.isArray(ov.order)) {
    ov.order.forEach((t) => { if (typeof t === 'string' && !rank.has(t)) rank.set(t, rank.size); });
  }
  const rankOf = (x) => (rank.has(x.key) ? rank.get(x.key) : Infinity);
  return entries.sort((a, b) => {
    const ra = rankOf(a);
    const rb = rankOf(b);
    if (ra !== rb) return ra < rb ? -1 : 1;
    if (a.at === b.at) return 0;
    return a.at < b.at ? -1 : 1;
  }).map((x) => x.e);
};

/* ---- the household's menu (Settings → System → App layout) ----------
 * The layout an admin saved for every browser on this Domovoi (GET
 * /api/nav-layout, open like the plugin manifest; web/backend/api/
 * nav_layout.py), or null for the default. Read before the first render
 * (index.html's bootstrap), then kept current: `nav_layout.changed` on
 * /ws/state when a save or reset lands (a browser holding a household
 * credential), and a re-read whenever the tab comes back into view (any
 * browser, a guest's too). The Android app has its own layout and never
 * reads this. */
const NavLayoutStore = (() => {
  let layout = null;
  let limits = null;
  let loaded = false;
  let asking = null;
  const subs = new Set();
  const tell = () => subs.forEach((fn) => { try { fn(); } catch { /* one bad subscriber */ } });
  const take = (v) => {
    const next = v && typeof v === 'object' && !Array.isArray(v) ? v : null;
    if (JSON.stringify(next) === JSON.stringify(layout) && loaded) return;
    layout = next;
    loaded = true;
    tell();
  };
  const load = () => {
    if (asking) return asking;
    asking = Promise.resolve()
      .then(() => apiGet('/api/nav-layout', { quiet: true }))
      .then((r) => {
        if (r && typeof r === 'object') {
          if (r.limits && typeof r.limits === 'object') limits = r.limits;
          take(r.layout);
        }
      })
      .catch(() => { /* unknown: keep what we had (the default on a cold load) */ })
      .then(() => { asking = null; return layout; });
    return asking;
  };
  let watching = false;
  const watch = () => {
    if (watching) return;
    watching = true;
    try {
      if (typeof stateBus !== 'undefined' && stateBus.subscribe) {
        stateBus.subscribe((ev) => { if (ev && ev.type === 'nav_layout.changed') take(ev.data); });
      }
    } catch { /* no realtime here */ }
    try {
      document.addEventListener('visibilitychange', () => { if (!document.hidden) load(); });
    } catch { /* no document (a test sandbox) */ }
  };
  return {
    get: () => layout,
    limits: () => limits,
    isLoaded: () => loaded,
    load,
    // What a save or reset answered: shown here at once, before the socket.
    set: (v) => take(v),
    subscribe(fn) { watch(); subs.add(fn); return () => { subs.delete(fn); }; },
  };
})();

/* The household's menu layout, or null for the default; re-renders when
 * it changes. */
const useNavLayout = () => {
  const [v, setV] = React.useState(() => NavLayoutStore.get());
  React.useEffect(() => {
    const sync = () => setV(NavLayoutStore.get());
    const off = NavLayoutStore.subscribe(sync);
    sync();
    if (!NavLayoutStore.isLoaded()) NavLayoutStore.load();
    return off;
  }, []);
  return v;
};

/* The editor's working copy: every page and group of `layout` (null = the
 * default) made explicit — { groups: [{ id, label, items }], top, order }
 * — over `items` (buildNavItems: every page this server has, nothing
 * hidden, so a save never drops a page this screen happens to hide). */
const navLayoutFull = (items, layout) => {
  const tree = resolveNavTree(items, layout, NAV_GROUPS, { raw: true });
  return {
    groups: tree.filter((e) => e.kind === 'group')
      .map((e) => ({ id: e.id, label: e.label, items: e.items.map((it) => it.route) })),
    top: tree.filter((e) => e.kind === 'item').map((e) => e.item.route),
    order: tree.map((e) => (e.kind === 'group' ? `group:${e.id}` : e.item.route)),
  };
};

/* A new group's id from its name: lowercase letters, digits and dashes,
 * unique in `layout` (web/backend/api/nav_layout.py GROUP_ID_RE). */
const navGroupId = (layout, label) => {
  let base = String(label || '').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 24);
  if (!/^[a-z]/.test(base)) base = `group${base ? `-${base}` : ''}`.slice(0, 24);
  const taken = new Set(((layout && layout.groups) || []).map((g) => g.id));
  let id = base;
  for (let n = 2; taken.has(id); n += 1) id = `${base}-${n}`;
  return id;
};

/* One edit of a full layout (navLayoutFull), returning a new one; the
 * input is never changed. Pure.
 *   'rename'       { id, label }
 *   'add-group'    { id, label }          appended at the end
 *   'delete-group' { id }                 its pages go to the top level, where it was
 *   'move'         { route, to }          to: a group id, or null for the top level (at the end)
 *   'up' / 'down'  { token }              a top-level page or 'group:<id>' along the top
 *                                         level; a page in a group, within its group */
const navLayoutEdit = (layout, op, a = {}) => {
  const L = {
    groups: (layout.groups || []).map((g) => ({ ...g, items: [...(g.items || [])] })),
    top: [...(layout.top || [])],
    order: [...(layout.order || [])],
  };
  const swap = (list, i, j) => {
    if (i < 0 || j < 0 || i >= list.length || j >= list.length) return;
    const t = list[i]; list[i] = list[j]; list[j] = t;
  };
  const groupOf = (route) => L.groups.find((g) => g.items.includes(route)) || null;
  const takeOut = (route) => {
    const g = groupOf(route);
    if (g) g.items = g.items.filter((r) => r !== route);
    L.top = L.top.filter((r) => r !== route);
    L.order = L.order.filter((t) => t !== route);
  };
  if (op === 'rename') {
    const g = L.groups.find((x) => x.id === a.id);
    if (g) g.label = String(a.label == null ? '' : a.label);
  } else if (op === 'add-group') {
    if (!a.id || L.groups.some((g) => g.id === a.id)) return L;
    L.groups.push({ id: a.id, label: String(a.label || 'New group'), items: [] });
    L.order.push(`group:${a.id}`);
  } else if (op === 'delete-group') {
    const g = L.groups.find((x) => x.id === a.id);
    if (!g) return L;
    const at = L.order.indexOf(`group:${a.id}`);
    L.groups = L.groups.filter((x) => x.id !== a.id);
    L.top.push(...g.items);
    if (at >= 0) L.order.splice(at, 1, ...g.items);
    else L.order.push(...g.items);
  } else if (op === 'move') {
    if (!a.route) return L;
    const dest = a.to == null ? null : L.groups.find((g) => g.id === a.to);
    if (a.to != null && !dest) return L;
    takeOut(a.route);
    if (dest) dest.items.push(a.route);
    else { L.top.push(a.route); L.order.push(a.route); }
  } else if (op === 'up' || op === 'down') {
    const step = op === 'up' ? -1 : 1;
    const g = typeof a.token === 'string' && !a.token.startsWith('group:') ? groupOf(a.token) : null;
    const list = g ? g.items : L.order;
    const i = list.indexOf(a.token);
    if (i >= 0) swap(list, i, i + step);
  }
  return L;
};

/* Which sidebar groups are open, in this browser (localStorage, a
 * per-device convenience: { <group id>: true | false }). A group never
 * toggled here is its table default. Storage that can't read or keep it
 * keeps it for the visit. */
const NAV_GROUPS_KEY = 'domovoi-nav-groups';
const NavGroupsStore = (() => {
  let memory = {};
  const subs = new Set();
  const get = () => {
    try {
      const v = JSON.parse(localStorage.getItem(NAV_GROUPS_KEY) || 'null');
      if (v && typeof v === 'object' && !Array.isArray(v)) return { ...memory, ...v };
    } catch { /* blocked or junk: this visit's memory */ }
    return { ...memory };
  };
  const set = (id, open) => {
    const next = { ...get(), [id]: !!open };
    memory = next;
    try { localStorage.setItem(NAV_GROUPS_KEY, JSON.stringify(next)); } catch { /* kept for the visit */ }
    subs.forEach((fn) => { try { fn(); } catch { /* one bad subscriber */ } });
  };
  return { get, set, subscribe(fn) { subs.add(fn); return () => { subs.delete(fn); }; } };
})();

const useNavGroupsOpen = () => {
  const [state, setState] = React.useState(() => NavGroupsStore.get());
  React.useEffect(() => NavGroupsStore.subscribe(() => setState(NavGroupsStore.get())), []);
  return state;
};

/* Pages a shared screen (an admin marks the device in Settings → Phones & browsers;
 * the kitchen tablet) leaves off EVERY launcher — the sidebar, the phone
 * strip and Home's "everything" grid, through navItemsFor below, so the
 * three can't drift apart. One person's things: the household's names and
 * notes (People), every chat thread (Chat), the files and documents
 * (Files, which is where Documents lives), and each person's followed
 * topics (News). Presentational, like the rest of the shared view: the
 * pages still open by URL, and the tablet still holds the household
 * token. */
const SHARED_SCREEN_HIDDEN = new Set(['people', 'chat', 'files', 'news']);

/* Is this device a shared screen? DeviceIdentity (data.js) remembers the
 * server's last answer, so a reload paints the right mode first. No answer
 * yet (null) on a browser that CAN register — it may well be the kitchen
 * tablet — counts as shared until the server says otherwise; a browser
 * that can't register (unpaired, claimed box) never learns, so it is
 * never treated as one. Re-renders when the answer or the credentials
 * change. */
const useSharedScreen = () => {
  const read = () => {
    try {
      if (typeof DeviceIdentity === 'undefined' || !DeviceIdentity.sharedScreen) return false;
      const v = DeviceIdentity.sharedScreen();
      if (v != null) return v === true;
      return !!(DeviceIdentity.canRegister && DeviceIdentity.canRegister());
    } catch { return false; }
  };
  const [shared, setShared] = React.useState(read);
  React.useEffect(() => {
    const sync = () => setShared(read());
    const offs = [];
    try {
      if (typeof DeviceIdentity !== 'undefined' && DeviceIdentity.subscribeShared) {
        offs.push(DeviceIdentity.subscribeShared(sync));
      }
    } catch { /* data.js absent */ }
    try { if (typeof Auth !== 'undefined' && Auth.subscribe) offs.push(Auth.subscribe(sync)); } catch { /* auth.js absent */ }
    sync();   // an answer that landed between render and subscribe
    return () => offs.forEach((off) => { try { off(); } catch {} });
  }, []);
  return shared;
};

/* Every nav destination, core and plugin, in sidebar order. Core items
 * carry `core: true` and their CORE_NAV_ITEMS fields; plugin pages carry
 * `core: false`, their `slug`, `iconSrc` (the manifest's nav_icon) and
 * `iconSrcDark` (its optional nav_icon_dark).
 * Interleaved by nav order; equal values sort core-first, then plugin slug
 * (design §5.2). The Sidebar draws it, and Home's "everything" grid draws
 * the part of the same list that is not on the phone bar, so the two
 * can't disagree about what exists. */
const buildNavItems = (manifest) => {
  const items = CORE_NAV_ITEMS.map((it) => ({ ...it, core: true, slug: '' }));
  (manifest?.plugins || []).forEach((p) => (p.pages || []).forEach((pg) => {
    items.push({
      route: pg.route, label: pg.nav_label || pg.route,
      iconSrc: pg.nav_icon, iconSrcDark: pg.nav_icon_dark || null, order: pg.nav_order ?? 50,
      // The sidebar group its manifest asked for (resolveNavTree), or none.
      navGroup: typeof pg.nav_group === 'string' ? pg.nav_group : null,
      core: false, slug: p.slug,
    });
  }));
  items.sort((a, b) => (a.order - b.order)
    || (a.core === b.core ? 0 : (a.core ? -1 : 1))
    || String(a.slug).localeCompare(String(b.slug))
    || String(a.route).localeCompare(String(b.route)));
  return items;
};

/* GET /api/capabilities, asked once per page load and shared (the host
 * kind, the feature flags). `ask(true)` asks again: the Models page does
 * after it changes the AI switch, and every page does when its tab comes
 * back into view, so a switch flipped on another device reaches this one.
 * A failed ask is tried again by the next caller. */
const CapabilitiesStore = (() => {
  let caps = null;
  let asking = null;
  const subs = new Set();
  const tell = () => subs.forEach((fn) => { try { fn(caps); } catch { /* one bad subscriber */ } });
  return {
    get: () => caps,
    ask(force = false) {
      if (asking) return asking;
      if (caps && !force) return Promise.resolve(caps);
      asking = Promise.resolve()
        .then(() => apiGet('/api/capabilities', { quiet: true }))
        .then((c) => { if (c && typeof c === 'object') caps = c; })
        .catch(() => { /* unknown: keep what we had */ })
        .then(() => { asking = null; tell(); return caps; });
      return asking;
    },
    subscribe(fn) { subs.add(fn); return () => { subs.delete(fn); }; },
  };
})();

/* The household's AI switch (Settings → Chat & AI → Models; features.ai in
 * /api/capabilities, domovoi/ai_features.py). Chat stays on the launchers
 * while it is off: typed house commands still work there (chat.jsx says
 * so above its composer, owner 2026-11-28). AI_ONLY_ROUTES names a page
 * that can't work at all with AI off, and is empty today. Until
 * the server answers, this browser's last answer (localStorage, a per-
 * device convenience) or on: a server too old to say has AI. */
const AI_FEATURES_KEY = 'domovoi-ai-features';
const AI_ONLY_ROUTES = new Set();
const aiFeaturesOn = () => {
  const caps = CapabilitiesStore.get();
  const f = caps && caps.features;
  if (f && typeof f.ai === 'boolean') return f.ai;
  try { return localStorage.getItem(AI_FEATURES_KEY) !== 'off'; } catch { return true; }
};
CapabilitiesStore.subscribe((caps) => {
  const f = caps && caps.features;
  if (!f || typeof f.ai !== 'boolean') return;
  try { localStorage.setItem(AI_FEATURES_KEY, f.ai ? 'on' : 'off'); } catch { /* not kept */ }
});
let aiFeaturesWatching = false;
const useAiFeatures = () => {
  const [on, setOn] = useState(aiFeaturesOn());
  useEffect(() => {
    const un = CapabilitiesStore.subscribe(() => setOn(aiFeaturesOn()));
    CapabilitiesStore.ask();
    if (!aiFeaturesWatching) {
      aiFeaturesWatching = true;
      try {
        document.addEventListener('visibilitychange', () => {
          if (!document.hidden) CapabilitiesStore.ask(true);
        });
      } catch { /* no document events */ }
    }
    setOn(aiFeaturesOn());
    return un;
  }, []);
  return on;
};

/* Photos ▸ People (1.5.0, photos.jsx; design MEDIA-UNDERSTANDING §6/§8;
 * a tab of Photos since 2026-12-06, the Faces page before) is there only
 * while "Recognize faces" is on, and never for a guest or on a shared
 * screen: no misleading controls, and the household's faces are nobody
 * else's. GET /api/faces/status decides. It is the household
 * tier and refuses a shared screen (403) and a guest (401), so a refusal
 * means "not here"; a guest isn't asked at all. Unknown (not answered yet)
 * is hidden. Asked again when a credential changes, the tab comes back
 * into view, or `media_understanding.changed` arrives (the switch), at
 * most once every few seconds (progress fires that event often). */
const FACES_ASK_GAP_MS = 5000;
const FacesPageStore = (() => {
  let on = null;
  let asking = null;
  let last = 0;
  let trailing = null;
  let watching = false;
  const subs = new Set();
  const set = (v) => {
    if (v === on) return;
    on = v;
    subs.forEach((fn) => { try { fn(on); } catch { /* one bad subscriber */ } });
  };
  const ask = () => {
    if (asking) return asking;
    let guest = false;
    try { guest = typeof isGuestViewer === 'function' && isGuestViewer(); } catch { guest = false; }
    if (guest) { set(false); return Promise.resolve(false); }
    last = Date.now();
    asking = Promise.resolve()
      .then(() => apiGet('/api/faces/status', { quiet: true }))
      .then((st) => set(!!(st && st.enabled === true)), () => set(false))
      .then(() => { asking = null; return on; });
    return asking;
  };
  // A later ask, no sooner than the gap after the last one.
  const soon = () => {
    if (trailing) return;
    const wait = Math.max(0, FACES_ASK_GAP_MS - (Date.now() - last));
    trailing = setTimeout(() => { trailing = null; ask(); }, wait);
  };
  const watch = () => {
    if (watching) return;
    watching = true;
    try { document.addEventListener('visibilitychange', () => { if (!document.hidden) soon(); }); } catch { /* no document */ }
    try { if (typeof Auth !== 'undefined' && Auth.subscribe) Auth.subscribe(soon); } catch { /* auth.js absent */ }
    try {
      if (typeof stateBus !== 'undefined') {
        stateBus.subscribe((ev) => { if (ev && ev.type === 'media_understanding.changed') soon(); });
      }
    } catch { /* data.js absent */ }
  };
  return {
    get: () => on === true,
    ask, watch,
    subscribe(fn) { subs.add(fn); return () => { subs.delete(fn); }; },
  };
})();
const facesPageOn = () => FacesPageStore.get();
// facesPageOn() that re-renders when the answer changes (asks once on mount).
const useFacesPage = () => {
  const [on, setOn] = useState(facesPageOn());
  useEffect(() => {
    const un = FacesPageStore.subscribe(() => setOn(facesPageOn()));
    FacesPageStore.watch();
    FacesPageStore.ask();
    setOn(facesPageOn());
    return un;
  }, []);
  return on;
};

// buildNavItems as a launcher shows it: on a shared screen, without the
// SHARED_SCREEN_HIDDEN pages; with the household's AI features off,
// without AI_ONLY_ROUTES (`ai`: the caller's useAiFeatures(), so it re-renders).
// Faces is on no launcher: it is Photos ▸ People (photos.jsx) since 2026-12-06.
const navItemsFor = (manifest, { shared = false, ai = aiFeaturesOn() } = {}) =>
  buildNavItems(manifest).filter((it) => !(shared && SHARED_SCREEN_HIDDEN.has(it.route))
    && !(!ai && AI_ONLY_ROUTES.has(it.route)));

/* ---- the phone bar ----------------------------------------------------
 * The tabs along the bottom of a phone-width screen (760px and below).
 * home · music · videos · chat unless someone on THIS device picked others
 * in Settings → App layout: Home always first, at most five, at
 * least two, any page a launcher may show (navItemsFor — so plugin pages
 * too, and on a shared screen never the personal ones, whatever was saved).
 * Kept in this browser's localStorage: a per-device convenience, so a
 * browser that can't keep it (a private window, blocked storage) keeps it
 * for the visit and starts from the default next time. */
const PHONE_BAR_DEFAULT = ['home', 'music', 'videos', 'chat'];
const PHONE_BAR_MAX = 5;
const PHONE_BAR_MIN = 2;
const PHONE_BAR_KEY = 'domovoi-phone-bar';

const PhoneBarStore = (() => {
  let memory = null;       // this visit's bar when storage can't keep it
  let unkept = false;      // a write failed: memory is the truth until reload
  const subs = new Set();
  const notify = () => subs.forEach((fn) => { try { fn(); } catch { /* one bad subscriber */ } });
  const get = () => {
    if (unkept) return memory;
    try {
      const raw = localStorage.getItem(PHONE_BAR_KEY);
      if (raw == null) return null;
      const v = JSON.parse(raw);
      return Array.isArray(v) ? v.filter((r) => typeof r === 'string') : null;
    } catch { return memory; }
  };
  // `routes` null = back to the default. True when the browser kept it.
  const set = (routes) => {
    const list = Array.isArray(routes) ? routes.filter((r) => typeof r === 'string') : null;
    memory = list;
    let kept = true;
    try {
      if (list == null) localStorage.removeItem(PHONE_BAR_KEY);
      else localStorage.setItem(PHONE_BAR_KEY, JSON.stringify(list));
      unkept = false;
    } catch { kept = false; unkept = true; }
    notify();
    return kept;
  };
  let listening = false;
  return {
    get,
    set,
    subscribe(fn) {
      subs.add(fn);
      // Another tab of this browser changed it.
      if (!listening) {
        listening = true;
        try {
          window.addEventListener('storage', (e) => { if (!e || e.key === PHONE_BAR_KEY || e.key == null) notify(); });
        } catch { /* no window events */ }
      }
      return () => { subs.delete(fn); };
    },
  };
})();

/* This device's saved phone bar (a list of routes), or null for the
 * default; re-renders when it changes. */
const usePhoneBar = () => {
  const [bar, setBar] = React.useState(() => PhoneBarStore.get());
  React.useEffect(() => {
    const sync = () => setBar(PhoneBarStore.get());
    const off = PhoneBarStore.subscribe(sync);
    sync();
    return off;
  }, []);
  return bar;
};

/* The routes the phone bar shows, left to right, from `items` (what
 * navItemsFor offers this screen) and the saved list (null = default):
 * Home first, then the saved pages that exist here, at most
 * PHONE_BAR_MAX. A saved bar left with fewer than PHONE_BAR_MIN (its
 * pages gone: a plugin removed, the screen made shared) falls back to the
 * default. */
const phoneBarRoutes = (items, saved) => {
  const offered = new Set((items || []).map((it) => it.route));
  const pick = (list) => {
    const out = ['home'];
    (list || []).forEach((r) => {
      if (out.length < PHONE_BAR_MAX && r !== 'home' && offered.has(r) && !out.includes(r)) out.push(r);
    });
    return out;
  };
  const mine = Array.isArray(saved) ? pick(saved) : null;
  return mine && mine.length >= PHONE_BAR_MIN ? mine : pick(PHONE_BAR_DEFAULT);
};

/* One edit to the bar `current` (phoneBarRoutes' answer): 'add' a page at
 * the right end, 'remove' one, or move one 'left' / 'right'. Home never
 * moves or goes, and the limits hold: an edit past them is no edit. */
const phoneBarEdit = (current, op, route) => {
  const rest = (current || []).filter((r) => r !== 'home');
  const i = rest.indexOf(route);
  const size = rest.length + 1;
  if (op === 'add' && route !== 'home' && i < 0 && size < PHONE_BAR_MAX) {
    rest.push(route);
  } else if (op === 'remove' && i >= 0 && size > PHONE_BAR_MIN) {
    rest.splice(i, 1);
  } else if ((op === 'left' || op === 'right') && i >= 0) {
    const j = op === 'left' ? i - 1 : i + 1;
    if (j < 0 || j >= rest.length) return current;
    const moved = rest[i];
    rest[i] = rest[j];
    rest[j] = moved;
  } else {
    return current;
  }
  return ['home', ...rest];
};

/* Poll each plugin page's declared badge endpoint on a shared, jittered
 * 30 s cadence (design §5.3 badge contract): open GET returning JSON;
 * render body[key] when it's a positive int; non-200 / non-JSON /
 * missing key / 0 ⇒ no badge, never an error surface. The shell (App)
 * runs it ONCE and hands the result to the Sidebar and to the page;
 * pass `null` for no polling at all. Quiet reads (a mis-tiered badge
 * endpoint must not prompt a guest), and none while the tab is hidden. */
const usePluginBadges = (manifest) => {
  const [badges, setBadges] = React.useState({});   // route → int
  React.useEffect(() => {
    const pages = [];
    (manifest?.plugins || []).forEach((p) => (p.pages || []).forEach((pg) => {
      if (pg.badge && pg.badge.endpoint && pg.badge.key) pages.push(pg);
    }));
    if (!pages.length) return;
    let cancelled = false;
    let timer = null;
    const poll = async () => {
      const hidden = typeof document !== 'undefined' && !!document.hidden;
      if (!hidden) {
        const next = {};
        await Promise.all(pages.map(async (pg) => {
          try {
            const body = await apiGet(pg.badge.endpoint, { quiet: true });
            const v = body && body[pg.badge.key];
            if (typeof v === 'number' && v > 0) next[pg.route] = v;
          } catch { /* no badge — by contract */ }
        }));
        if (cancelled) return;
        setBadges(next);
      }
      timer = setTimeout(poll, 30000 + Math.random() * 3000);
    };
    poll();
    return () => { cancelled = true; if (timer) clearTimeout(timer); };
  }, [manifest]);
  return badges;
};

/* Is the dashboard showing its dark theme? Follows the <html data-theme>
 * attribute the theme toggle sets, so a component deep in a page re-renders
 * when it flips without the toggle's state being handed down to it. */
const useDarkTheme = () => {
  const read = () => {
    try { return document.documentElement.getAttribute('data-theme') === 'dark'; } catch { return false; }
  };
  const [dark, setDark] = React.useState(read);
  React.useEffect(() => {
    if (typeof MutationObserver === 'undefined') return undefined;
    const mo = new MutationObserver(() => setDark(read()));
    mo.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
    setDark(read());
    return () => mo.disconnect();
  }, []);
  return dark;
};

/* How a plugin icon is drawn when the plugin ships one icon for both
 * themes: 'mask' (the default) paints the icon's shape in the surrounding
 * text colour, like the lucide glyphs beside it; 'image' shows it as it
 * is; 'missing' (it didn't load) falls back to the puzzle glyph. An <img>
 * can't follow the theme: an SVG drawn with currentColor, or a black
 * silhouette, is black on the dark sidebar (1.07:1 — Images, Stations,
 * Games, Library… on 2026-10-17). So the icon's shape is what counts,
 * whatever colour the plugin drew it in, unless it is real artwork: a
 * coloured icon, or one with no transparent background (a mask of that
 * would be a solid square). Judged once per URL from a small canvas copy
 * (the icons are same-origin, so it can be read). */
const PLUGIN_ICON_LOOK = new Map();
const pluginIconLook = (src) => new Promise((resolve) => {
  const img = new Image();
  img.onload = () => {
    try {
      const n = 24;
      const c = document.createElement('canvas');
      c.width = n; c.height = n;
      const x = c.getContext('2d', { willReadFrequently: true });
      x.drawImage(img, 0, 0, n, n);
      const d = x.getImageData(0, 0, n, n).data;
      let shown = 0; let clear = 0; let chroma = 0;
      for (let i = 0; i < d.length; i += 4) {
        if (d[i + 3] < 16) { clear += 1; continue; }
        shown += 1;
        chroma += Math.max(d[i], d[i + 1], d[i + 2]) - Math.min(d[i], d[i + 1], d[i + 2]);
      }
      const artwork = shown > 0 && (chroma / shown > 48 || clear < (n * n) / 20);
      resolve(artwork ? 'image' : 'mask');
    } catch { resolve('mask'); }
  };
  img.onerror = () => resolve('missing');
  img.src = src;
});

/* A plugin page's nav icon (sidebar, phone strip, Home's grid, the phone
 * bar editor). With `srcDark` (the manifest's nav_icon_dark) the plugin
 * drew one icon per theme, and the one for the theme showing is used as it
 * is — unless the dark one doesn't load, when the light one gets the
 * one-icon treatment above. No icon at all: the puzzle glyph. */
const PluginNavIcon = ({ src, srcDark = null, size = 16 }) => {
  const dark = useDarkTheme();
  const [, judged] = React.useReducer((n) => n + 1, 0);
  React.useEffect(() => {
    let live = true;
    [src, srcDark].forEach((u) => {
      if (u && !PLUGIN_ICON_LOOK.has(u)) {
        pluginIconLook(u).then((v) => { PLUGIN_ICON_LOOK.set(u, v); if (live) judged(); });
      }
    });
    return () => { live = false; };
  }, [src, srcDark]);
  const lookOf = (u) => PLUGIN_ICON_LOOK.get(u);
  const pair = !!(src && srcDark);
  const darkOne = pair && dark && lookOf(srcDark) !== 'missing';
  const url = darkOne ? srcDark : src;
  const asItIs = darkOne || (pair && !dark) || lookOf(url) === 'image';
  if (!url || lookOf(url) === 'missing') return <Icon name="puzzle" className="ico" size={size}/>;
  if (asItIs) {
    return <img src={url} alt="" className="ico plugin-ico-img" draggable={false}
                style={{ width: size, height: size, flexShrink: 0 }}/>;
  }
  return <span className="ico plugin-ico" aria-hidden="true"
               style={{ width: size, height: size, '--plugin-ico': `url(${JSON.stringify(url)})` }}/>;
};

/* ---- The plugin page frame (2026-10-17) ----------------------
 * Every plugin page is shown inside this frame, so it reads as a plugin
 * and not as part of Domovoi: a band naming the plugin (its icon, name,
 * publisher and a "plugin" badge) with a link to its row on the Plugins
 * page (version, update, disable), and, inside the frame, the brand
 * tokens re-scoped to the plugin's accent. The server sends the accent
 * already checked for contrast in both themes (plugins_runtime/accent.py;
 * the neutral plugin slate when the plugin declares none), so a plugin's
 * primary buttons, links and washes take its colour while the shell
 * around the frame keeps Domovoi's amber. */
const PLUGIN_ACCENT_VARS = {
  brand: ['--brand'], brand_hover: ['--brand-hover'], brand_press: ['--brand-press'],
  brand_fg: ['--brand-fg', '--fg-on-brand'], brand_soft: ['--brand-soft'],
  brand_halo: ['--brand-halo'], brand_ring: ['--brand-ring'], brand_ink: ['--brand-ink'],
};
const PLUGIN_ACCENT_HEX = /^#[0-9a-f]{6}(?:[0-9a-f]{2})?$/i;

/* The CSS variables a plugin page's frame sets for the theme showing:
 * only the brand family, only well-formed hex (anything else is left to
 * the page's surroundings). */
const pluginAccentStyle = (accent, dark) => {
  const set = accent && (dark ? accent.dark : accent.light);
  const out = {};
  if (!set || typeof set !== 'object') return out;
  Object.entries(PLUGIN_ACCENT_VARS).forEach(([key, names]) => {
    const v = set[key];
    if (typeof v === 'string' && PLUGIN_ACCENT_HEX.test(v)) names.forEach((n) => { out[n] = v; });
  });
  return out;
};

/* The OTHER theme's accent, for a toast fired inside the frame: toasts
 * draw in the other theme's palette (.theme-invert, useToast) in the one
 * shared stack, outside the frame's DOM, so the frame hands these brand
 * variables down through PluginToastAccent and the toast's group sets them
 * inline. All or nothing: with any one missing the toast keeps the
 * inverted defaults. */
const PLUGIN_ACCENT_NAMES = Object.values(PLUGIN_ACCENT_VARS).flat();
const pluginAccentInverseStyle = (accent, dark) => {
  const set = pluginAccentStyle(accent, !dark);
  return PLUGIN_ACCENT_NAMES.every((n) => n in set) ? set : null;
};

const PluginPageFrame = ({ plugin, page = null, children }) => {
  const dark = useDarkTheme();
  const p = plugin || {};
  const pg = page || {};
  const name = p.name || p.slug || 'plugin';
  const inverse = pluginAccentInverseStyle(p.accent, dark);
  const content = PluginToastAccent
    ? <PluginToastAccent.Provider value={inverse}>{children}</PluginToastAccent.Provider>
    : children;
  return (
    <div className="plugin-frame" data-plugin={p.slug || ''}
         data-accent={(p.accent && p.accent.source) || 'none'}
         style={pluginAccentStyle(p.accent, dark)}>
      <div className="plugin-frame-band" role="region" aria-label={`${name} plugin`}>
        <span className="plugin-frame-icon">
          <PluginNavIcon src={pg.nav_icon || null} srcDark={pg.nav_icon_dark || null} size={18}/>
        </span>
        <span className="plugin-frame-who">
          <span className="plugin-frame-name">{name}</span>
          {p.publisher && <span className="plugin-frame-publisher">by {p.publisher}</span>}
        </span>
        <span className="plugin-frame-badge">plugin</span>
        <a className="plugin-frame-manage" href={`#plugins/${p.slug || ''}`}
           title={`${name} on the Plugins page: version, update, disable`}>
          {p.version && <span className="mono plugin-frame-version">v{p.version}</span>}
          <span>manage</span>
          <Icon name="chevron-right" size={14}/>
        </a>
      </div>
      {content}
    </div>
  );
};

/* One nav row's classes. `primary` keeps the row in the phone strip (it is
 * on this device's phone bar); `brand-link` hides it in the desktop
 * sidebar, where the brand row is that link; `more-active` lights the home
 * tab on a phone while a page that lives on Home's "everything" grid is
 * open, the way the Android app's home tab does (styles.css only honours
 * it at 760px and below). */
const navItemClass = (it, route, primaryRoutes) => [
  'nav-item',
  route === it.route ? 'active' : '',
  primaryRoutes.has(it.route) ? 'primary' : '',
  it.brandLink ? 'brand-link' : '',
  it.barOnly ? 'bar-only' : '',
  it.brandLink && route !== it.route && !primaryRoutes.has(route) ? 'more-active' : '',
].filter(Boolean).join(' ');

/* `badges` is App's one usePluginBadges result; a Sidebar rendered without
 * it polls for itself. On a shared screen the personal pages drop off the
 * sidebar and the strip alike (navItemsFor), whatever the phone bar says. */
const Sidebar = ({ route, setRoute, counts, manifest, badges: given }) => {
  const own = usePluginBadges(given ? null : manifest);
  const badges = given || own;
  const shared = useSharedScreen();
  const ai = useAiFeatures();
  const items = navItemsFor(manifest, { shared, ai });
  const strip = phoneBarRoutes(items, usePhoneBar());
  const primaryRoutes = new Set(strip);
  // Groups (resolveNavTree over the household's menu layout, null for the
  // default: Settings → App layout). The phone strip is these same rows:
  // at 760px and below the groups dissolve (display: contents) and only
  // the bar's rows show, in the bar's order. `items` is already cut for a
  // shared screen and the AI switch, so a hidden page never shows,
  // wherever the layout puts it.
  const layout = useNavLayout();
  const tree = resolveNavTree(items, layout);
  const stored = useNavGroupsOpen();
  const activeGroup = (tree.find((e) => e.kind === 'group' && e.items.some((it) => it.route === route)) || {}).id || null;
  // Folding the group of the page on screen holds until the next page.
  const [foldedAt, setFoldedAt] = useState(null);
  const isOpen = (g) => (g.id === activeGroup && foldedAt !== route)
    || (typeof stored[g.id] === 'boolean' ? stored[g.id] : !!g.open);
  const toggle = (g) => {
    const open = isOpen(g);
    if (open && g.id === activeGroup) setFoldedAt(route);
    if (!open) setFoldedAt(null);
    NavGroupsStore.set(g.id, !open);
  };
  const badgeOf = (it) => (it.core
    ? (it.countKey ? counts[it.countKey] : null)
    : badges[it.route]);
  const row = (it) => (
    <a key={it.route} href={`#${it.route}`}
       className={navItemClass(it, route, primaryRoutes)}
       aria-current={route === it.route ? 'page' : undefined}
       // The phone strip's left-to-right order (styles.css reads
       // it only at 760px and below).
       style={primaryRoutes.has(it.route) ? { '--strip-order': strip.indexOf(it.route) + 1 } : undefined}
       onClick={(e) => { if (e && e.preventDefault) e.preventDefault(); setRoute(it.route); }}>
      {it.core
        ? <Icon name={it.icon} className="ico" size={16}/>
        : <PluginNavIcon src={it.iconSrc} srcDark={it.iconSrcDark}/>}
      <span>{it.label}</span>
      {badgeOf(it) != null && <span className="badge">{badgeOf(it)}</span>}
    </a>
  );
  // Home and a bar-only page (People) are rows for the phone strip only.
  const stripOnly = items.filter((it) => it.brandLink || (it.barOnly && primaryRoutes.has(it.route)));
  return (
    <aside className="sidebar">
      {/* The way home on a desktop. An anchor, not an onClick div, so it
          takes keyboard focus, Enter, and a middle-click into a new tab;
          the hash router follows the hashchange. (No version here: the
          "/ 1.0" this row used to carry was never the running version —
          Settings → About & updates reads the real
          one.) */}
      <a href="#home" className="brand-row" title="home" aria-label="domovoi home">
        <DomovoiGlyph size={22} className="glyph"/>
        <div className="word">domovoi</div>
      </a>

      <div className="nav-wrap">
        <div className="nav-section">workspace</div>
        <nav className="nav" aria-label="pages">
          {stripOnly.map(row)}
          {tree.map((e) => {
            if (e.kind === 'item') return row(e.item);
            const open = isOpen(e);
            // A folded group shows a quiet dot when a page in it has a count.
            const dot = !open && e.items.some((it) => { const b = badgeOf(it); return b != null && b !== 0 && b !== '0'; });
            return (
              <div key={`group:${e.id}`} className={`nav-group${open ? ' open' : ''}${e.id === activeGroup ? ' has-active' : ''}`}
                   data-group={e.id}>
                <button type="button" className="nav-group-head"
                        aria-expanded={open} aria-controls={`nav-group-${e.id}`}
                        onClick={() => toggle(e)}>
                  <Icon name={e.icon} className="ico" size={16}/>
                  <span>{e.label}</span>
                  {dot && <span className="nav-group-dot" aria-hidden="true"/>}
                  <span className="nav-group-chev"><Icon name="chevron-right" size={14}/></span>
                </button>
                <div className="nav-group-items" id={`nav-group-${e.id}`} role="group" aria-label={e.label}>
                  {e.items.map(row)}
                </div>
              </div>
            );
          })}
        </nav>
      </div>

      <SidebarFooter/>
    </aside>
  );
};

/* The address to share (share_address.js picks it): domovoi.local when the
 * short address and the network name both work, else domovoi.local:6369,
 * else the IP with :6369. One read of /api/lan-name and /api/short-address
 * for the whole page (the topbar and the sidebar both show it), again every
 * minute and when this browser pairs or signs in. Display only: it never
 * changes which address the page talks to. null until known, and for a
 * browser that may read neither: the header then shows ServerStore's label. */
const ShareAddressStore = (() => {
  let value = null;
  let loading = null;
  let timer = null;
  const subs = new Set();
  const here = () => {
    try {
      const base = ServerStore.current();
      return { hostname: new URL(base || window.location.href).hostname };
    } catch { return { hostname: window.location.hostname }; }
  };
  const load = () => {
    if (loading) return loading;
    loading = Promise.all([
      apiGet('/api/lan-name', { quiet: true }).catch(() => null),
      apiGet('/api/short-address', { quiet: true }).catch(() => null),
    ]).then(([lan, short]) => {
      let next = null;
      try { next = window.ShareAddress ? window.ShareAddress.pick(lan, short, here()) : null; } catch { next = null; }
      const changed = JSON.stringify(next) !== JSON.stringify(value);
      value = next;
      if (changed) subs.forEach((fn) => { try { fn(); } catch { /* one bad subscriber */ } });
    }).finally(() => { loading = null; });
    return loading;
  };
  return {
    get: () => value,
    refresh: load,
    subscribe(fn) {
      subs.add(fn);
      if (subs.size === 1) {
        load();
        timer = setInterval(load, 60000);
      }
      return () => {
        subs.delete(fn);
        if (subs.size === 0 && timer) { clearInterval(timer); timer = null; }
      };
    },
  };
})();

const useShareAddress = () => {
  const [, force] = React.useReducer((n) => n + 1, 0);
  React.useEffect(() => ShareAddressStore.subscribe(force), []);
  // Pairing or signing in may make the reads possible.
  React.useEffect(() => {
    try { return Auth.subscribe(() => ShareAddressStore.refresh()); } catch { return undefined; }
  }, []);
  return ShareAddressStore.get();
};

// The address, click to copy ("copied" for a moment). `fallback` is shown
// (and copied) while no shareable address is known.
const ShareAddressButton = ({ className, fallback, style }) => {
  const addr = useShareAddress();
  const [copied, setCopied] = React.useState(false);
  const text = addr ? addr.text : fallback;
  const copyText = addr ? addr.url : fallback;
  const onClick = async (e) => {
    e.stopPropagation();
    const ok = await copyToClipboard(copyText);
    setCopied(ok ? 'copied' : 'couldn’t copy');
    setTimeout(() => setCopied(false), 1500);
  };
  return (
    <button type="button" className={`share-address ${className || ''}`} onClick={onClick} style={style}
            title={`${copyText} · click to copy this address to share`}
            aria-label={`copy the address ${text}`}>
      <Icon name={copied === 'copied' ? 'check' : 'copy'} size={12} className="ic"/>
      <span className="mono" aria-live="polite">{copied || text}</span>
    </button>
  );
};

// Who you are and which server you're pointed at.
//
//   * host — the address to share (ShareAddressButton), the same one the
//     Topbar shows; ServerStore.currentLabel() until it is known.
//   * name — Domovoi has no per-user login, only an admin gate. So report
//     the auth state honestly rather than inventing a person: the sidebar
//     doubles as the answer to "why is that page asking me to sign in?".
const SidebarFooter = () => {
  // Auth lives in JS memory and changes on login/logout — re-render with it.
  // `signedIn` covers a reload inside the reload window too (it takes the
  // sign-in back on its own). `viewOnly` is the cookie a reload keeps past
  // the window, with no admin sign-in in this tab: the Settings Admin card
  // calls it "view only", so this says the same rather than "Not signed
  // in" beside a card that says signed in.
  const { signedIn, viewOnly } = useAdminReloadState();

  // Whose this browser is (owner, 2026-12-02: a claimed browser read "Not
  // signed in", as if it were nobody's). The admin state goes under it.
  const [owner, setOwner] = React.useState(() => {
    try { return typeof DeviceIdentity !== 'undefined' && DeviceIdentity.owner ? DeviceIdentity.owner() : null; }
    catch { return null; }
  });
  React.useEffect(() => {
    try {
      if (typeof DeviceIdentity === 'undefined' || !DeviceIdentity.subscribeOwner) return undefined;
      return DeviceIdentity.subscribeOwner((o) => setOwner(o || null));
    } catch { return undefined; }
  }, []);
  const [, reShared] = React.useReducer((n) => n + 1, 0);
  React.useEffect(() => {
    try {
      if (typeof DeviceIdentity === 'undefined' || !DeviceIdentity.subscribeShared) return undefined;
      return DeviceIdentity.subscribeShared(() => reShared());
    } catch { return undefined; }
  }, []);
  const shared = (() => {
    try { return typeof DeviceIdentity !== 'undefined' && DeviceIdentity.sharedScreen && DeviceIdentity.sharedScreen() === true; }
    catch { return false; }
  })();
  const canAsk = (() => {
    try { return typeof DeviceIdentity !== 'undefined' && DeviceIdentity.canRegister && DeviceIdentity.canRegister(); }
    catch { return false; }
  })();
  const adminText = signedIn ? 'Admin' : (viewOnly ? 'Admin (view only)' : 'Not signed in');
  const ownerName = owner && owner.name ? owner.name : null;
  const signIn = async () => {
    try { if (Auth.ensureLoggedIn) await Auth.ensureLoggedIn(); } catch { /* still not signed in */ }
  };
  const whoIsUsing = () => {
    try { if (window.WhoIsUsing) window.WhoIsUsing.reopen(); } catch {}
    try { window.location.hash = 'home'; } catch { /* no location */ }
  };

  const host = (() => {
    try { return ServerStore.currentLabel(); } catch { return window.location.host; }
  })();

  const label = shared ? 'Shared screen' : (ownerName || adminText);
  return (
    <div className="footer">
      <div className="who">
        <Avatar name={shared ? 'Shared' : (ownerName || (signedIn || viewOnly ? 'Admin' : 'Guest'))}/>
        <div style={{ minWidth: 0 }}>
          <div className="name" title={shared || ownerName ? `this browser: ${label}` : undefined}>{label}</div>
          {(shared || ownerName) && (
            <div className="who-admin">
              {signedIn ? 'admin' : viewOnly ? 'admin (view only)' : (
                <span>not signed in as admin · <button type="button" className="who-link" onClick={signIn}>sign in</button></span>
              )}
            </div>
          )}
          {!shared && !ownerName && canAsk && (
            <div className="who-admin">
              <button type="button" className="who-link" onClick={whoIsUsing}>who’s using this?</button>
            </div>
          )}
          <ShareAddressButton className="host" fallback={host}/>
        </div>
      </div>
    </div>
  );
};

/* ---- Domovoi config fields (rendered by the Settings page) ----
 * These primitives back the Configuration tab in settings.jsx (ConfigPanel).
 * They used to feed a gear-icon modal in the Topbar; that modal is gone —
 * the config surface now lives as the last tab on the Settings page. */
const _cfgInput = {
  font: 'inherit', fontSize: 13, height: 30, padding: '0 10px',
  borderRadius: 'var(--r-sm)', border: '1px solid var(--border)',
  background: 'var(--card)', color: 'var(--fg)', boxShadow: 'var(--inner-highlight)',
};

// Why a typed number can't be saved, worded as the server words its own
// refusal (config_schema.coerce_and_validate), or null when it can. The
// editors hold Save until every edited number passes, so an out-of-range
// value is never silently capped and never sent. Off-step values are fine:
// `step` is only how far an arrow press moves the number.
const configFieldProblem = (f, value) => {
  if (!f || (f.type !== 'int' && f.type !== 'float')) return null;
  if (value == null) return null;               // untouched (e.g. not reported)
  if (value === '' || typeof value !== 'number' || !Number.isFinite(value))
    return f.type === 'int' ? 'expected a whole number' : 'expected a number';
  if (f.type === 'int' && !Number.isInteger(value)) return 'expected a whole number';
  if (f.min != null && value < f.min) return `must be at least ${f.min}`;
  if (f.max != null && value > f.max) return `must be at most ${f.max}`;
  return null;
};

// The edited fields of an editor whose values can't be saved yet.
const configEditProblems = (fields, edits) => Object.keys(edits).filter((name) => {
  const f = (fields || []).find((x) => x.name === name);
  return !!(f && configFieldProblem(f, edits[name]));
});

// A focused number box changes its value on a mouse wheel in some browsers:
// scrolling the page over it nudged a setting. Letting go of the focus
// first leaves the wheel to scroll the page.
const _cfgBlurOnWheel = (e) => {
  const el = e.currentTarget;
  try { if (el && document.activeElement === el) el.blur(); } catch { /* no document */ }
};

// The step the server sends (config_schema.effective_step); a server too
// old to send one gets whole steps for ints and a twentieth of the range
// for decimals — never the browser's 1 across a 0–1 range.
const _cfgStep = (f) => {
  if (typeof f.step === 'number' && f.step > 0) return f.step;
  if (f.type === 'int') return 1;
  if (f.min != null && f.max != null && f.max > f.min) return (f.max - f.min) / 20;
  return 'any';
};

const ConfigField = ({ f, value, onChange, internetOff = false }) => {
  // Under INTERNET_ACCESS=never a field that needs the internet is greyed —
  // never hidden — with "needs internet"; so is each choice that does
  // (a field's needs_internet_choices), unless it is the value already set.
  const greyed = !!internetOff && !!f.needs_internet;
  const greyChoices = internetOff ? (f.needs_internet_choices || []) : [];
  const greyTitle = greyed ? NEEDS_INTERNET_TEXT : undefined;
  // A slider only with both ends and words for them (the server sends
  // `widget` only then too; this guards a hand-made field).
  const isSlider = f.widget === 'slider' && f.min != null && f.max != null
    && Array.isArray(f.slider_labels) && f.slider_labels.length === 2;
  const problem = configFieldProblem(f, value);
  const problemId = `cfg-${f.name}-problem`;
  const endsId = `cfg-${f.name}-ends`;
  let input;
  if (f.type === 'bool')
    input = <input type="checkbox" checked={!!value} onChange={e => onChange(e.target.checked)}
                   disabled={greyed} title={greyTitle}
                   style={{ width: 16, height: 16, cursor: greyed ? 'not-allowed' : 'pointer' }}/>;
  else if (f.type === 'choice') {
    // choice_labels: words for a value that isn't any ("greeting" → "Spoken
    // greeting, then listen"). A value that is none of the choices shows as
    // itself — or "(not set)" when there is none, e.g. a satellite too old
    // to report the setting — rather than silently as the first choice.
    const choices = f.choices || [];
    const labels = f.choice_labels || {};
    const known = choices.includes(value);
    input = <select value={known ? value : ''} onChange={e => onChange(e.target.value)}
                    disabled={greyed} title={greyTitle} style={{ ..._cfgInput, minWidth: 150 }}>
      {!known && <option value="" disabled>{value == null || value === '' ? '(not set)' : String(value)}</option>}
      {choices.map(c => {
        const off = greyChoices.includes(c);
        return (
          <option key={c} value={c} disabled={off && c !== value} title={off ? NEEDS_INTERNET_TEXT : undefined}>
            {labels[c] || c}{off ? ' · needs internet' : ''}
          </option>
        );
      })}
    </select>;
  }
  else if (f.type === 'int' || f.type === 'float') {
    // Arrows and the spinner move by `step`; typing is free (an off-step
    // value saves), and an out-of-range one is named under the row.
    const box = (extra) => (
      <input type="number" value={value ?? ''} min={f.min ?? undefined} max={f.max ?? undefined}
             step={_cfgStep(f)} disabled={greyed} title={greyTitle}
             aria-invalid={problem ? true : undefined} aria-describedby={problem ? problemId : undefined}
             onWheel={_cfgBlurOnWheel}
             onChange={e => onChange(e.target.value === '' ? '' : Number(e.target.value))}
             {...extra}/>
    );
    // A slider: min at the left end, max at the right, so a value outside
    // the range can't be picked; the box beside it still takes a typed one.
    // No reported value yet: the box alone (an empty box, not a thumb
    // parked at one end pretending to be the setting).
    const num = typeof value === 'number' && Number.isFinite(value) ? value : null;
    if (isSlider && num != null) {
      const [leftWords, rightWords] = f.slider_labels;
      const shown = Math.min(f.max, Math.max(f.min, num));
      const unit = f.unit ? ` ${f.unit}` : '';
      const valueText = shown <= f.min ? `${shown}${unit}, ${leftWords}`
        : shown >= f.max ? `${shown}${unit}, ${rightWords}` : `${shown}${unit}`;
      input = (
        <div className="config-slider">
          <div className="config-slider-track">
            <input type="range" min={f.min} max={f.max} step={_cfgStep(f)} value={shown}
                   disabled={greyed} title={greyTitle} aria-label={f.label}
                   aria-valuetext={valueText} aria-describedby={endsId}
                   onChange={e => onChange(Number(e.target.value))}/>
            <div className="config-slider-ends" id={endsId}>
              <span>{leftWords}</span>
              <span>{rightWords}</span>
            </div>
          </div>
          {box({ 'aria-label': `${f.label}, exact value`, className: 'config-slider-number',
                 style: { ..._cfgInput, width: 72, textAlign: 'right' } })}
        </div>
      );
    } else {
      input = box({ 'aria-label': f.label, style: { ..._cfgInput, width: 110, textAlign: 'right' } });
    }
  }
  else if (f.write_only) {
    // A write-only secret (the AcoustID key): the server never sends it
    // back, to anyone, so there is nothing to show but whether one is set
    // (the pill below). `value` is null when untouched, the new key while
    // one is typed, '' for "clear" (ConfigPanel). Emptying the box makes it
    // untouched again, never a clear: only the button clears.
    input = value === ''
      ? <span className="config-secret-clearing"
              style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 12, color: 'var(--warn-ink)' }}>
          removed when you save
          <Button variant="ghost" onClick={() => onChange(undefined)}>keep it</Button>
        </span>
      : <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
          <input type="password" value={value || ''} autoComplete="new-password" spellCheck={false}
                 aria-label={f.label} className="config-secret-input"
                 placeholder={f.is_set ? 'paste a new key to replace it' : 'paste the key'}
                 onChange={e => onChange(e.target.value === '' ? undefined : e.target.value)}
                 style={{ ..._cfgInput, minWidth: 220 }}/>
          {f.is_set && <Button variant="ghost" onClick={() => onChange('')}>clear</Button>}
        </span>;
  }
  else if (f.masked)
    // A secret the server would not read back to this caller (CORE-6).
    // Read-only, so nobody saves the mask over the real value.
    input = <input type="text" value={value ?? ''} readOnly
                   title="sign in as admin to read or change this value"
                   style={{ ..._cfgInput, minWidth: 240, color: 'var(--fg-faint)' }}/>;
  else
    input = <input type="text" value={value ?? ''} onChange={e => onChange(e.target.value)}
                   disabled={greyed} title={greyTitle}
                   style={{ ..._cfgInput, minWidth: 240 }}/>;
  return (
    // A write-only row wraps on a narrow screen (its box below the label)
    // rather than squeezing the label under the box.
    // So does a slider row: the slider takes the width under the label
    // rather than squeezing it (styles.css .config-field-slider).
    <div data-config-field={f.name} className={isSlider ? 'config-field-slider' : undefined}
         style={{ display: 'flex', alignItems: 'center', gap: 10, padding: '9px 0', borderTop: '1px solid var(--border-soft)',
                  flexWrap: f.write_only || isSlider || problem ? 'wrap' : undefined }}>
      <div style={{ flex: f.write_only ? '1 1 auto' : 1, minWidth: 0, display: 'flex', alignItems: 'center', gap: 6 }}>
        <span style={{ fontSize: 13, fontWeight: 500 }}>{f.label}</span>
        <span title={f.help} style={{ color: 'var(--fg-subtle)', cursor: 'help', display: 'inline-flex' }}>
          <Icon name="info" size={13}/>
        </span>
        {f.tier === 'restart' && <Pill tone="warn">restart</Pill>}
        {f.write_only
          ? <Pill tone={f.is_set ? 'ok' : 'idle'}>{f.is_set ? 'set' : 'not set'}</Pill>
          : f.masked && <Pill>hidden</Pill>}
        {f.follows_internet && (
          <span className="config-follows-internet" title="its default follows the answer in Settings → Privacy → Internet; saving a value here pins it"
                style={{ fontSize: 11, color: 'var(--fg-muted)' }}>follows the internet answer</span>
        )}
        {greyed && <NeedsInternetNote compact/>}
      </div>
      <div className={isSlider ? 'config-field-control' : undefined}
           style={{ display: 'flex', alignItems: 'center', gap: 6, flexShrink: 0,
                    marginLeft: f.write_only || isSlider ? 'auto' : undefined }}>
        {input}
        {f.unit && <span className="mono" style={{ fontSize: 11, color: 'var(--fg-faint)', width: 34 }}>{f.unit}</span>}
      </div>
      {problem && (
        <div id={problemId} className="config-field-problem" role="alert"
             style={{ flexBasis: '100%', textAlign: 'right', fontSize: 12, color: 'var(--err-ink)' }}>
          {f.min != null && f.max != null
            ? `${problem} (${f.min}–${f.max}${f.unit ? ` ${f.unit}` : ''}) — fix it to save`
            : `${problem} — fix it to save`}
        </div>
      )}
    </div>
  );
};

const _groupBy = (list) => {
  const g = {};
  list.forEach(f => { (g[f.group] = g[f.group] || []).push(f); });
  return g;
};

/* ---- Topbar ------------------------------------------------- */
const Topbar = ({ route, setRoute, theme, setTheme }) => {
  const labels = { home: 'Home', chat: 'Chat', music: 'Music', podcasts: 'Podcasts', audiobooks: 'Audiobooks', videos: 'Videos', news: 'News', people: 'People', calendar: 'Calendar', lists: 'Lists', routines: 'Routines', recipes: 'Recipes', plugins: 'Plugins', settings: 'Settings', files: 'Files', manual: 'User Manual' };
  // Plugin routes take their crumb label from the manifest.
  if (!labels[route]) {
    const manifest = window.DomovoiPluginManifest || { plugins: [] };
    for (const p of manifest.plugins || []) {
      for (const pg of p.pages || []) {
        if (pg.route === route) labels[route] = pg.nav_label || route;
      }
    }
  }
  const [showServers, setShowServers] = React.useState(false);
  return (
    <header className="topbar">
      <div className="crumbs">
        {/* The way home on a phone, where the sidebar's brand row is
            hidden (styles.css, 760px and below). Same anchor on desktop. */}
        <a href="#home" className="crumb-home" title="home">domovoi</a>
        <span className="sep">/</span>
        <strong>{labels[route]}</strong>
      </div>
      <div className="spacer"/>
      {/* No search box here: there is no command palette yet, and a
          tab-focusable "search anything ⌘K" that did nothing advertised
          one (F-007). Add the control back together with the feature. */}
      {/* Where this Domovoi is, to share (click copies it), and beside it
          the switch to another Domovoi. */}
      <ShareAddressButton className="theme-toggle" fallback={ServerStore.currentLabel()}
                          style={{ fontSize: 12 }}/>
      <button className="theme-toggle" onClick={() => setShowServers(true)}
              title="switch domovoi" aria-label="switch domovoi">
        <Icon name="server" size={14} className="ic"/>
      </button>
      {/* Help (help.jsx): Domovoi's own help desk, about this page. */}
      <button className="theme-toggle" title="help: ask about this page" aria-label="help"
              onClick={() => window.DomovoiHelp && window.DomovoiHelp.open({ page: labels[route] || route })}>
        <Icon name="circle-help" size={14} className="ic"/>
      </button>
      <button className={`theme-toggle ${route === 'settings' ? 'active' : ''}`}
              onClick={() => setRoute('settings')} title="settings">
        <Icon name="settings" size={14} className="ic"/>
      </button>
      <button className="theme-toggle" onClick={() => setTheme(theme === 'dark' ? 'light' : 'dark')}
              title="toggle theme">
        <Icon name={theme === 'dark' ? 'sun' : 'moon'} size={14} className="ic"/>
        <span style={{ fontSize: 12 }}>{theme === 'dark' ? 'light' : 'dark'}</span>
      </button>
      {showServers && <ServerSwitcher onClose={() => setShowServers(false)}/>}
    </header>
  );
};

/* ---- Server switcher (multi-domovoi homes) --------------- */
/* Pick which backend this dashboard talks to: same-origin (default),
 * a saved server, a scan hit, or a manually typed ip:port. Selection
 * lives in localStorage (ServerStore, data.js) and switching reloads. */
const ServerSwitcher = ({ onClose }) => {
  const [saved, setSaved] = React.useState(ServerStore.list());
  const [found, setFound] = React.useState([]);
  const [scanning, setScanning] = React.useState(false);
  const [progress, setProgress] = React.useState(null);
  const [manual, setManual] = React.useState('');
  const [manualBusy, setManualBusy] = React.useState(false);
  const [manualErr, setManualErr] = React.useState(null);
  const current = ServerStore.current();
  const canScan = !!ServerStore.scanPrefix();

  const scan = async () => {
    setScanning(true); setFound([]); setProgress([0, 254, 0]);
    const hits = await ServerStore.scan((done, total, n) => setProgress([done, total, n]));
    setFound(hits || []);
    setScanning(false);
  };

  // A server the user has not trusted yet is shown — address first — and
  // confirmed before anything is written or loaded from it (FE-2).
  const [pendingTrust, setPendingTrust] = React.useState(null); // {url, name}

  const pick = (url, name) => {
    if (url && !ServerStore.isTrusted(url)) { setPendingTrust({ url, name }); return; }
    if (url) ServerStore.upsert(url, name);
    ServerStore.select(url); // reloads
  };

  const confirmTrust = () => {
    if (!pendingTrust) return;
    const { url, name } = pendingTrust;
    ServerStore.trust(url);
    ServerStore.upsert(url, name);
    setPendingTrust(null);
    ServerStore.select(url); // reloads
  };

  const addManual = async () => {
    setManualBusy(true); setManualErr(null);
    let url = manual.trim().replace(/\/+$/, '');
    if (!url) { setManualBusy(false); return; }
    if (!/^https?:\/\//.test(url)) url = `http://${url}`;
    if (!/:\d+$/.test(url.replace(/^https?:\/\//, ''))) url = `${url}:6369`;
    const hit = await ServerStore.probe(url, 3000);
    setManualBusy(false);
    if (hit) pick(hit.url, hit.name);
    else setManualErr("couldn't reach a dashboard there");
  };

  const Row = ({ url, name, removable }) => {
    const active = (url || '') === current;
    return (
      <div style={{ display: 'flex', alignItems: 'center', gap: 10, padding: '8px 10px',
                    borderRadius: 6, background: active ? 'var(--brand-soft)' : 'transparent' }}>
        <StatusDot tone={active ? 'brand' : 'idle'} live={active}/>
        <div style={{ flex: 1, minWidth: 0 }}>
          <div style={{ fontWeight: 500 }}>{name || (url ? 'domovoi' : 'this host')}</div>
          <div className="mono" style={{ fontSize: 11, color: 'var(--fg-muted)' }}>
            {url || window.location.host}
          </div>
        </div>
        {!active && <Button onClick={() => pick(url, name)}>use</Button>}
        {removable && !active && (
          <IconButton name="x" aria-label="forget" title="forget" onClick={() => {
            ServerStore.remove(url); setSaved(ServerStore.list());
          }}/>
        )}
      </div>
    );
  };

  const savedUrls = new Set(saved.map((s) => s.url));
  return (
    <div style={{ position: 'fixed', inset: 0, zIndex: 70, background: 'oklch(0 0 0 / 0.4)',
                  display: 'flex', alignItems: 'center', justifyContent: 'center' }}
         onClick={onClose}>
      <div className="card" style={{ width: 420, maxWidth: '92vw', maxHeight: '80vh',
                                     overflow: 'auto', padding: 16 }}
           onClick={(e) => e.stopPropagation()}>
        <div style={{ display: 'flex', alignItems: 'center', marginBottom: 10 }}>
          <div className="eyebrow">domovois</div>
          <div style={{ flex: 1 }}/>
          <IconButton name="x" aria-label="close" title="close" onClick={onClose}/>
        </div>

        <Row url="" name={null}/>
        {saved.map((s) => <Row key={s.url} url={s.url} name={s.name} removable/>)}
        {found.filter((f) => !savedUrls.has(f.url)).map((f) => (
          <Row key={f.url} url={f.url} name={f.name}/>
        ))}

        <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginTop: 12 }}>
          <Button onClick={scan} disabled={scanning || !canScan}>
            {scanning ? `scanning… ${progress ? progress[0] : 0}/254` : 'scan network'}
          </Button>
          {scanning && progress && (
            <span className="meta">{progress[2]} found</span>
          )}
          {!canScan && (
            <span className="meta">open the dashboard by IP address to enable scanning</span>
          )}
          {!scanning && progress && !found.length && (
            <span className="meta">no domovois found</span>
          )}
        </div>

        <div style={{ display: 'flex', gap: 8, marginTop: 12 }}>
          <input placeholder="192.168.1.30:6369" value={manual}
                 style={{ flex: 1, font: 'inherit', fontSize: 13, height: 32,
                          padding: '0 10px', borderRadius: 'var(--r-sm)',
                          border: '1px solid var(--border)', background: 'var(--card)',
                          color: 'var(--fg)' }}
                 onChange={(e) => { setManual(e.target.value); setManualErr(null); }}
                 onKeyDown={(e) => { if (e.key === 'Enter') addManual(); }}/>
          <Button onClick={addManual} disabled={manualBusy || !manual.trim()}>
            {manualBusy ? 'checking…' : 'add'}
          </Button>
        </div>
        {manualErr && <div className="meta" style={{ color: 'var(--err-ink)', marginTop: 6 }}>{manualErr}</div>}
        <div className="meta" style={{ marginTop: 10 }}>
          switching reloads the page pointed at the selected backend
        </div>

        {pendingTrust && (
          <TrustServerPrompt url={pendingTrust.url} name={pendingTrust.name}
                             onCancel={() => setPendingTrust(null)} onConfirm={confirmTrust}/>
        )}
      </div>
    </div>
  );
};

/* Before a server is used for the first time: its address, plainly, and a
 * yes/no. Confirming is what puts it in the trusted list; only then does
 * the switcher persist it, and only a trusted server has its plugin JS
 * loaded or receives the admin password at login (data.js / auth.js). */
const TrustServerPrompt = ({ url, name, onCancel, onConfirm }) => {
  const host = ServerStore.hostOf(url);
  return (
    <div style={{ marginTop: 14, padding: 14, borderRadius: 'var(--r-md)',
                  border: '1px solid var(--warn, #c98a1a)', background: 'var(--sunken)' }}
         role="dialog" aria-label="trust this server?">
      <div style={{ fontWeight: 600, marginBottom: 6 }}>trust this server?</div>
      <div className="mono" style={{ fontSize: 16, fontWeight: 600, marginBottom: 8 }}>{host}</div>
      <div style={{ fontSize: 12, color: 'var(--fg-muted)', lineHeight: 1.5 }}>
        {name ? `It calls itself “${name}”. ` : ''}
        Check that this address is your Domovoi box before continuing: the
        dashboard will load this server's plugin pages and send your admin
        password to it when you log in. Nothing is saved until you confirm.
      </div>
      <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, marginTop: 12 }}>
        <Button icon="x" onClick={onCancel}>cancel</Button>
        <Button variant="primary" icon="shield-check" onClick={onConfirm}>trust this server</Button>
      </div>
    </div>
  );
};

/* ---- Page header (used by every route) ---------------------- */
const PageHeader = ({ title, sub, actions }) => (
  <div className="page-header">
    <div className="l">
      <h1 className="h2">{title}</h1>
      {sub && <div className="meta" style={{ color: 'var(--fg-muted)', fontSize: 12 }}>{sub}</div>}
    </div>
    {actions && <div className="actions">{actions}</div>}
  </div>
);

/* ---- Stat (summary card) ------------------------------------ */
const Stat = ({ label, value, sub }) => (
  <div className="stat">
    <div className="lab">{label}</div>
    <div className="val num-tab">{value}</div>
    {sub && <div className="sub">{sub}</div>}
  </div>
);

/* ---- Admin login / first-run setup modal (design §7.2/§7.3) --
 * Minimal v1 wiring: pops on any 401/403 (data.js calls
 * Auth.requestLogin()) or on demand from the Settings page. The
 * bearer token lives in JS memory only (auth.js); the cookie the
 * login endpoint sets just renders GET state after a reload.
 *
 * What this modal reports is the SIGN-IN and nothing else. It comes down
 * the moment the server accepts the password (auth.js signedIn), before
 * data.js replays whatever the prompt was opened for; that action's
 * outcome is its own to show. A sign-in that could not reach the server
 * says so in words — "Failed to fetch" read as "wrong password" on
 * 2026-10-01, while the restart the owner had signed in for was running. */

// The sentence for a sign-in that did not happen.
const loginErrorText = (e) => {
  const restarting = (() => {
    try { return typeof ServerRestart !== 'undefined' && ServerRestart.active(); } catch { return false; }
  })();
  const status = e && e.status;
  if (e && (e.unreachable || e instanceof TypeError)) {
    return restarting
      ? 'The Domovoi server is restarting, so it can’t check the password yet. Sign in again once it’s back.'
      : 'Couldn’t reach the Domovoi server — check that it’s running, then try again.';
  }
  if (status === 502 || status === 503 || status === 504) {
    return restarting
      ? 'The Domovoi server is restarting, so it can’t check the password yet. Sign in again once it’s back.'
      : `The Domovoi server isn’t answering right now (${status}) — it may be restarting. Try again in a moment.`;
  }
  return String((e && e.message) || e);
};

/* What kind of machine the Domovoi server is (GET /api/capabilities
 * host_kind: linux | wsl | windows | darwin | mac, domovoi/host_kind.py), or
 * null until known and from a server too old to say. Asked once per page
 * load and shared; a failed ask is tried again by the next component that
 * wants it. "wsl" is the Linux system the Windows installer sets up, "mac"
 * the one the Mac installer runs in its VM. */
const HostKindStore = (() => {
  const kindOf = (caps) => (caps && typeof caps.host_kind === 'string' && caps.host_kind) || null;
  return {
    get: () => kindOf(CapabilitiesStore.get()),
    // Unknown after a failed ask: the words cover both kinds of server.
    ask: () => (kindOf(CapabilitiesStore.get())
      ? Promise.resolve(kindOf(CapabilitiesStore.get()))
      : CapabilitiesStore.ask(true).then(kindOf)),
    subscribe: (fn) => CapabilitiesStore.subscribe((caps) => fn(kindOf(caps))),
  };
})();

const useHostKind = (wanted = true) => {
  const [kind, setKind] = useState(HostKindStore.get());
  useEffect(() => {
    if (!wanted) return undefined;
    const un = HostKindStore.subscribe(setKind);
    HostKindStore.ask();
    return un;
  }, [wanted]);
  return kind;
};

/* Where the setup code is, for the first-run admin setup (the Admin card
 * and the dialog). A Windows install (the installer's WSL system) never
 * shows anyone ~/.domovoi: its installer shows the code on its last page,
 * and running the installer again writes a fresh one (docs/WINDOWS_HOST.md).
 * Unknown: both, so neither kind of owner is sent somewhere that isn't.
 *
 * "mac" is the Linux VM the macOS installer runs (domovoi/host_kind.py on
 * the Mac installer's branch). Its Setup window shows the code when it
 * finishes; the menu-bar cat has no setup-code item of its own, but its
 * "Repair or Uninstall Domovoi…" opens Setup's installed page, which has
 * "Show Setup Code…" (mac/Sources/Domovoi/SetupViews.swift, MenuItems.swift).
 * "darwin" is the core run straight on macOS (a developer's): the file. */
const SetupCodeWhere = ({ kind }) => {
  if (kind === 'mac') {
    return (
      <span className="setup-code-text">
        Paste the setup code from the Domovoi Setup window on the Mac it’s
        installed on, and choose an admin password. Closed that window? Click
        the Domovoi cat in the Mac’s menu bar, choose Repair or Uninstall
        Domovoi…, then Show Setup Code… (the Mac asks for its own
        administrator password first).
      </span>
    );
  }
  if (kind === 'wsl') {
    return (
      <span className="setup-code-text">
        Paste the setup code from the last page of Domovoi’s Windows
        installer and choose an admin password. Lost the code, or is it more
        than a day old? Run the installer again: it shows a fresh one.
      </span>
    );
  }
  if (kind) {
    return (
      <span className="setup-code-text">
        Enter the setup code from <code>~/.domovoi/setup-code.txt</code> on
        the Domovoi server (the core also prints it when it runs in a
        terminal) and choose an admin password.
      </span>
    );
  }
  return (
    <span className="setup-code-text">
      Enter the setup code and choose an admin password. On Windows the
      Domovoi installer showed the code on its last page; on a Mac the
      Domovoi Setup window shows it; on a Linux server it is in{' '}
      <code>~/.domovoi/setup-code.txt</code> (the core also prints it when it
      runs in a terminal).
    </span>
  );
};

/* Put the caret in a dialog's first field: focus it and place the caret at
 * the end of whatever it holds. Only ever an input — never the dialog box
 * or the backdrop, which take the focus (and on a phone, the keyboard)
 * somewhere no keystroke lands. */
const focusFirstField = (el) => {
  if (!el || typeof el.focus !== 'function') return;
  try { el.focus({ preventScroll: true }); } catch { try { el.focus(); } catch { return; } }
  try {
    const end = String(el.value == null ? '' : el.value).length;
    if (typeof el.setSelectionRange === 'function') el.setSelectionRange(end, end);
  } catch { /* a field type without a caret position */ }
};

/* The auth dialogs' first field, focused the moment it is on screen: in
 * the layout pass that puts it there, so a dialog a tap opens (AuthModalHost
 * renders it inside that tap, below) focuses inside the tap too — what a
 * phone needs to raise its keyboard on the field. `which` names the field
 * that should have it ('setup', 'login', ...): when it changes, the new
 * first field takes the focus. A dialog that opens on its own (a refused
 * request, the installer's setup address) focuses the field all the same;
 * a phone may then want one tap on it for the keyboard. */
const useFirstFieldFocus = (which) => {
  const ref = React.useRef(null);
  React.useLayoutEffect(() => { focusFirstField(ref.current); }, [which]);
  return ref;
};

/* The code a setup-code QR brought (setup_fragment.js: read from the
 * address's #setup-code=... and already taken out of it), or ''. The
 * claim form starts with it in its field and posts it exactly as a typed
 * code. Never stored anywhere, never put in an address. */
const setupFragmentCode = () => {
  try { return (typeof window !== 'undefined' && window.SetupFragment) ? window.SetupFragment.code() : ''; }
  catch { return ''; }
};
const forgetSetupFragment = () => {
  try { if (typeof window !== 'undefined' && window.SetupFragment) window.SetupFragment.forget(); } catch { /* gone */ }
};

// The first-run form's own checks, before anything is sent: the same two
// for the admin setup dialog and the welcome (FirstRunWelcome below).
const setupFormError = (password, confirm) => {
  if (password.length < 10) return 'password must be at least 10 characters';
  if (password !== confirm) return 'passwords do not match';
  return null;
};

/* ---- Forgot the password (domovoi/admin_reset.py) --------------
 * The code is made on the server: the Windows tray's "Reset the admin
 * password...", or `--reset-admin` on a Linux server. The fields show only
 * while a code is waiting that this page could finish; a Mac has no reset
 * yet, and says so. */
const onServerPc = () => ['localhost', '127.0.0.1', '[::1]'].includes(window.location.hostname);

const ResetSteps = ({ kind }) => {
  const windows = (
    <>
      On the PC that runs Domovoi, right-click the Domovoi cat by the clock,
      choose <strong>Reset the admin password…</strong> and approve Windows’
      prompt. Then open <code>http://localhost:6369</code> on that PC and type
      the code here.
    </>
  );
  const server = (
    <>
      On the Domovoi server, as the user Domovoi runs as, run{' '}
      <code>python -m domovoi.main --reset-admin</code>. Type the code it
      shows here.
    </>
  );
  if (kind === 'mac') return <span>Domovoi on a Mac can’t reset the admin password yet.</span>;
  if (kind === 'wsl') return <span>{windows}</span>;
  if (kind) return <span>{server}</span>;
  return <span>On Windows: {windows} On a Linux server: {server}</span>;
};

const ForgotPassword = ({ onBack, onDone }) => {
  const kind = useHostKind();
  const [waiting, setWaiting] = useState(false);
  const [code, setCode] = useState('');
  const [password, setPassword] = useState('');
  const [confirm, setConfirm] = useState('');
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState(null);
  const busyRef = React.useRef(false);

  // The code is usually made after this opens: keep asking.
  useEffect(() => {
    let alive = true;
    const ask = () => Auth.resetWaiting().then((w) => { if (alive) setWaiting(w); });
    ask();
    const t = setInterval(ask, 3000);
    return () => { alive = false; clearInterval(t); };
  }, []);

  const submit = async () => {
    if (busyRef.current) return;
    const bad = setupFormError(password, confirm);
    if (bad) { setErr(bad); return; }
    setErr(null);
    busyRef.current = true;
    setBusy(true);
    try {
      await Auth.resetPassword(code.trim(), password);
      onDone();
      return;
    } catch (e) {
      setErr(loginErrorText(e));
    }
    busyRef.current = false;
    setBusy(false);
  };

  return (
    <>
      <div className="cal-modal-body">
        <div className="hint reset-steps"><ResetSteps kind={kind}/></div>
        {kind === 'wsl' && !onServerPc() && (
          <div className="hint">Do this on the PC that runs Domovoi, not on this device.</div>
        )}
        {waiting && kind !== 'mac' && (
          <>
            <div className="field">
              <label>reset code</label>
              <input className="cal-inp" value={code} autoComplete="off" autoCapitalize="characters"
                     autoCorrect="off" spellCheck={false} placeholder="XXXX-XXXX-XXXX"
                     onChange={(e) => setCode(e.target.value)}/>
            </div>
            <div className="field">
              <label>new admin password (min 10 chars)</label>
              <input className="cal-inp" type="password" value={password}
                     onChange={(e) => setPassword(e.target.value)}/>
            </div>
            <div className="field">
              <label>confirm password</label>
              <input className="cal-inp" type="password" value={confirm}
                     onChange={(e) => setConfirm(e.target.value)}
                     onKeyDown={(e) => { if (e.key === 'Enter') submit(); }}/>
            </div>
          </>
        )}
        {err && <div className="err">{err}</div>}
        <div className="hint">
          Your old password keeps working until the new one is set. Phones and
          rooms stay connected.
        </div>
      </div>
      <div className="cal-modal-foot">
        <Button onClick={onBack}>back</Button>
        {waiting && kind !== 'mac' && (
          <Button variant="primary" onClick={submit} disabled={busy || !code || !password}>
            {busy ? 'working…' : 'set new password'}
          </Button>
        )}
      </div>
    </>
  );
};

/* ---- After a reset: the admins are told --------------------------
 * GET /api/auth/reset-notice, signed-in admins only. One admin's dismiss
 * takes the notice down for all of them; the record stays listed under
 * Phones & browsers and on About, and nothing removes it. Quiet when not
 * signed in as admin, and on a house without the route. */
const resetWhen = (at) => {
  const d = new Date(at);
  return Number.isNaN(d.getTime()) ? at
    : d.toLocaleDateString(undefined, { weekday: 'long', day: 'numeric', month: 'long', year: 'numeric' });
};
const resetHow = (source) => (source === 'windows'
  ? 'from the server PC’s tray icon' : 'with the server’s --reset-admin command');

const useAdminResets = () => {
  const [data, setData] = useState(null);
  const signedIn = useAdminSignedIn();
  const read = React.useCallback(() => {
    if (!signedIn) { setData(null); return; }
    apiGet('/api/auth/reset-notice', { quiet: true })
      .then((d) => { setData(d && Array.isArray(d.resets) ? d : null); })
      .catch(() => {});
  }, [signedIn]);
  useEffect(() => {
    read();
    const t = setInterval(read, 60 * 1000);
    return () => clearInterval(t);
  }, [read]);
  return [signedIn ? data : null, read];
};

const AdminResetNotice = () => {
  const [data, reread] = useAdminResets();
  const [fire, toast] = useToast();
  const [gone, setGone] = useState(null);
  if (!data || !data.show || data.show === gone) return toast || null;
  const latest = data.resets[0] || {};
  const dismiss = async () => {
    try {
      await apiPost('/api/auth/reset-notice/dismiss', { reset: data.show });
      setGone(data.show);
      reread();
    } catch (e) {
      reportMutationFailure(fire, 'dismiss the notice', e);
    }
  };
  return (
    <>
      <div className="guard-banner admin-reset-banner" role="status">
        <span className="guard-banner-text">
          The admin password was reset {resetHow(latest.source)} on {resetWhen(data.show)}.
          If that wasn’t someone you trust, change the password and rotate the
          household token under <a className="guard-banner-link" href="#settings/phones-and-browsers">Phones &amp; browsers</a>.
        </span>
        <span className="guard-banner-actions">
          <button type="button" className="btn btn-ghost guard-banner-ack mono" onClick={dismiss}>
            dismiss
          </button>
        </span>
      </div>
      {toast}
    </>
  );
};

const AdminResetHistory = () => {
  const [data] = useAdminResets();
  if (!data || data.resets.length === 0) return null;
  return (
    <Card title="Admin password resets" padded>
      <div style={{ fontSize: 13, color: 'var(--fg-muted)' }}>
        {data.resets.map((r) => (
          <div key={r.at}>Reset {resetHow(r.source)} on {resetWhen(r.at)}.</div>
        ))}
        <div>
          Not someone you trust? Change the password, rotate the household
          token, and remove any device you don’t know under{' '}
          <a href="#settings/phones-and-browsers">Phones &amp; browsers</a>.
        </div>
      </div>
    </Card>
  );
};

const LoginModal = ({ onClose }) => {
  const [status, setStatus] = useState(Auth.status);
  const [code, setCode] = useState(setupFragmentCode);
  const [password, setPassword] = useState('');
  const [confirm, setConfirm] = useState('');
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState(null);
  // Enter in the field submits too, and the button's `disabled` does not
  // reach the keyboard: one sign-in at a time.
  const busyRef = React.useRef(false);
  // Which opening of the modal this is (Auth.modalSeq): after a sign-in
  // succeeds, onClose runs only if no NEW prompt has opened since.
  const openingRef = React.useRef(Auth.modalSeq);
  // A restart this dashboard asked for is under way (data.js).
  const [restarting, setRestarting] = useState(() => {
    try { return typeof ServerRestart !== 'undefined' && ServerRestart.active(); } catch { return false; }
  });

  useEffect(() => {
    if (!status) Auth.refreshStatus().then(setStatus);
  }, []);
  useEffect(() => {
    try {
      if (typeof ServerRestart === 'undefined') return undefined;
      return ServerRestart.subscribe(() => setRestarting(ServerRestart.active()));
    } catch { return undefined; }
  }, []);

  const needsSetup = status && status.setup_complete === false;
  const hostKind = useHostKind(!!needsSetup);
  // Auth.logout() on a tab that holds only the cookie (the page was
  // reloaded): the server ends a session only for a Bearer, so the
  // password is asked for once, and this modal says why.
  let signingOut = false;
  try { signingOut = !needsSetup && Auth.loginReason === 'sign-out'; } catch { /* older Auth */ }
  // Inside the reload window a sign-out never gets here (auth.js takes the
  // sign-in back and signs it out); past it, the hint says how long it was.
  const authState = adminReloadState();
  const reloadWords = signingOut ? authState.windowWords : null;
  // This tab's sign-in ended on its own (the idle hour): said at the top.
  const signedOutWhy = !needsSetup && !signingOut ? authState.signedOut : null;
  // The first field of the form on screen: the setup code on an unclaimed
  // box, the password otherwise. Once the status read says which, the
  // caret is there.
  const firstField = useFirstFieldFocus(needsSetup ? 'setup' : 'login');
  const [forgot, setForgot] = useState(false);

  const submit = async () => {
    if (busyRef.current) return;
    setErr(null);
    if (needsSetup) {
      const bad = setupFormError(password, confirm);
      if (bad) { setErr(bad); return; }
    }
    busyRef.current = true;
    setBusy(true);
    let failed = null;
    try {
      if (needsSetup) await Auth.setup(code.trim(), password);
      else await Auth.login(password);
    } catch (e) {
      failed = e;
    }
    busyRef.current = false;
    setBusy(false);
    // Only the sign-in's own refusal lands here: login()/setup() reject
    // only when the server did not say yes.
    if (failed) { setErr(loginErrorText(failed)); return; }
    // First-run setup done: "you're all set" and the household token next
    // (FirstRun below), then the internet question, when nobody (the
    // Windows installer, env_bootstrap) has answered it yet.
    if (needsSetup) { forgetSetupFragment(); FirstRun.claimed(); }
    // Signed in: auth.js has already taken the modal down. A host whose
    // onClose does more than that still hears about it — unless a NEW
    // prompt opened meanwhile, which is not this one to close.
    if (Auth.modalSeq === openingRef.current) onClose();
  };

  if (forgot && !needsSetup) {
    return (
      <div className="cal-modal-bg" onClick={onClose}>
        <div className="cal-modal" onClick={(e) => e.stopPropagation()}>
          <div className="cal-modal-head">
            <div className="ttl">forgot password</div>
            <IconButton name="x" aria-label="close" title="close" onClick={onClose}/>
          </div>
          <ForgotPassword onBack={() => setForgot(false)}
                          onDone={() => { if (Auth.modalSeq === openingRef.current) onClose(); }}/>
        </div>
      </div>
    );
  }

  return (
    <div className="cal-modal-bg" onClick={onClose}>
      <div className="cal-modal" onClick={(e) => e.stopPropagation()}>
        <div className="cal-modal-head">
          <div className="ttl">{needsSetup ? 'first-run admin setup' : (signingOut ? 'sign out' : 'admin login')}</div>
          <IconButton name="x" aria-label="close" title="close" onClick={onClose}/>
        </div>
        <div className="cal-modal-body">
          {signedOutWhy && (
            <div className="hint login-signed-out-why">{signedOutWhy}.</div>
          )}
          {needsSetup ? (
            <>
              <div className="hint setup-code-where">
                <SetupCodeWhere kind={hostKind}/>
              </div>
              <div className="field">
                <label>setup code</label>
                <input className="cal-inp" value={code} ref={firstField}
                       autoComplete="off" autoCapitalize="none" autoCorrect="off" spellCheck={false}
                       placeholder="eight-words-separated-by-dashes"
                       onChange={(e) => setCode(e.target.value)}/>
              </div>
              <div className="field">
                <label>admin password (min 10 chars)</label>
                <input className="cal-inp" type="password" value={password}
                       onChange={(e) => setPassword(e.target.value)}/>
              </div>
              <div className="field">
                <label>confirm password</label>
                <input className="cal-inp" type="password" value={confirm}
                       onChange={(e) => setConfirm(e.target.value)}
                       onKeyDown={(e) => { if (e.key === 'Enter') submit(); }}/>
              </div>
            </>
          ) : (
            <div className="field">
              <label>admin password</label>
              <input className="cal-inp" type="password" value={password} ref={firstField}
                     onChange={(e) => setPassword(e.target.value)}
                     onKeyDown={(e) => { if (e.key === 'Enter') submit(); }}/>
              <button type="button" className="btn btn-ghost mono login-forgot"
                      onClick={() => setForgot(true)}>
                Forgot password?
              </button>
            </div>
          )}
          {err && <div className="err">{err}</div>}
          {restarting && !err && (
            <div className="hint login-restarting">
              The Domovoi server is restarting. Sign in once it’s back —
              Settings → About & updates says when.
            </div>
          )}
          {signingOut ? (
            <div className="hint login-sign-out-why">
              {reloadWords
                ? `This page was reloaded more than ${reloadWords} after your last admin change, so `
                : 'This page was reloaded, so '}
              this tab no longer holds the admin sign-in, and the server ends
              a session only for a tab that can prove it holds one. Enter the
              password once to sign this browser out.
            </div>
          ) : (
            <div className="hint">
              Admin actions (deleting files, settings, plugins, room
              upgrades) need this; saving, playback and browsing never do.
              {' '}Signs out after {authState.idleWords} idle.
            </div>
          )}
        </div>
        <div className="cal-modal-foot">
          <Button onClick={onClose}>cancel</Button>
          <Button variant="primary" onClick={submit} disabled={busy || !password}>
            {busy ? 'working…' : (needsSetup ? 'set password' : (signingOut ? 'sign out' : 'log in'))}
          </Button>
        </div>
      </div>
    </div>
  );
};

/* ---- Pair this browser (the household device token) ---------
 * Pops when a request is refused for want of the device token
 * (data.js calls Auth.requestPairing()). The token is pasted once and
 * stored for this server; the refused request is replayed with it.
 *
 * TWO ways out, because a browser with cleared storage lands here
 * before anyone has had a chance to sign in, and the household token is
 * a secret most people have never heard of (F-048). "sign in as an
 * admin instead" opens the login modal on top of this one — logging in
 * fetches the household token itself (auth.js autoPair), so the token
 * is never seen or typed, and the refused request is replayed the same
 * way. Dismissing that login comes back here rather than nowhere. */
// What the pair prompt says when the server did not take a pasted token
// (Auth.checkAndPair, 2026-10-17: an old custom token used to be stored
// unchecked, and every page then failed).
const PAIR_REFUSED_TEXT = "that token doesn't match this server — copy it from Settings → Phones & browsers → "
  + "Household token on this server's dashboard, or sign in as an admin instead";
const PAIR_UNCHECKED_TEXT = "couldn't check it with the server — try again";
const pairWaitText = (ms) => `too many tries — wait ${tokenWaitClock(ms)} before the next one`;

const PairModal = ({ onClose }) => {
  const [value, setValue] = useState('');
  const [err, setErr] = useState(null);
  const [busy, setBusy] = useState(false);
  const [waitUntil, setWaitUntil] = useState(0);
  const [, tick] = React.useReducer((x) => x + 1, 0);
  const tokenField = useFirstFieldFocus('pair');
  const waitLeft = Math.max(0, waitUntil - Date.now());
  useEffect(() => {
    if (!(waitUntil > Date.now())) return undefined;
    const t = setInterval(tick, 1000);
    return () => clearInterval(t);
  }, [waitUntil]);

  // Checked with the server before it is stored: one read carrying the
  // candidate, never retried by itself. Refused, unchecked or waiting: the
  // prompt stays, says why, and nothing is stored.
  const submit = async () => {
    setErr(null);
    if (!value.trim()) { setErr('type the household token first'); return; }
    if (busy || waitLeft > 0) return;
    if (!Auth.checkAndPair) { Auth.pair(value); onClose(); return; }
    setBusy(true);
    let out;
    try { out = await Auth.checkAndPair(value); } catch { out = { kind: 'unavailable' }; }
    setBusy(false);
    if (out.kind === 'accepted') { onClose(); return; }
    if (out.kind === 'refused') setErr(PAIR_REFUSED_TEXT);
    else if (out.kind === 'waiting') setWaitUntil(Date.now() + (out.waitMs || 0));
    else setErr(PAIR_UNCHECKED_TEXT);
  };

  // NOT onClose: this modal stays open underneath the login, so
  // cancelling the login lands back here (AuthModalHost renders the
  // login modal in preference, so only one shows).
  const signIn = () => { setErr(null); Auth.signInInstead(); };

  return (
    <div className="cal-modal-bg" onClick={onClose}>
      <div className="cal-modal" onClick={(e) => e.stopPropagation()}>
        <div className="cal-modal-head">
          <div className="ttl">pair this browser</div>
          <IconButton name="x" aria-label="close" title="close" onClick={onClose}/>
        </div>
        <div className="cal-modal-body">
          {Auth.otherHouseRemembered && Auth.otherHouseRemembered() && (
            <div className="hint">
              <strong>This is a different Domovoi.</strong> This browser was set up
              for another one at this address. It is still remembered. Enter this
              house's household token to use it here.
            </div>
          )}
          {Auth.outsideHome && (
            <div className="hint" data-pair-outside="1">
              <strong>You're connecting from outside your home network.</strong> Sign
              in or pair this browser to continue.
            </div>
          )}
          <div className="hint">
            This Domovoi asks devices to prove they belong to the household
            before they can change things. It normally wants the household
            token — but if you set this Domovoi up, just sign in and it
            pairs this browser for you.
          </div>
          <div className="pair-signin">
            <Button variant="primary" icon="key" onClick={signIn}>
              sign in as an admin instead
            </Button>
          </div>
          <div className="pair-or">
            <span/>
            <span className="lab">or type the household token</span>
            <span/>
          </div>
          <div className="field">
            <label>household token</label>
            <input className="cal-inp mono" value={value} ref={tokenField}
                   placeholder="household token"
                   onChange={(e) => setValue(e.target.value)}
                   onKeyDown={(e) => { if (e.key === 'Enter') submit(); }}/>
            {/* True whichever kind of token this household runs: a
                generated phrase is canonical, so the server also accepts
                its canonical form and case/spacing do not matter; a token
                an admin chose is matched exactly. */}
            <div className="hint">type it exactly as the dashboard shows it —
                 capitals and punctuation count. A generated eight-word phrase
                 is forgiving about spaces and capitals; a token an admin
                 chose is not.</div>
          </div>
          {err && <div className="err">{err}</div>}
          {waitLeft > 0 && <div className="err">{pairWaitText(waitLeft)}</div>}
          <div className="hint">
            An admin finds the token on their dashboard under
            <strong> Settings → Phones & browsers → Household token</strong>. It is also
            in the file <code>~/.domovoi/device-token.txt</code> on the
            Domovoi server.
          </div>
        </div>
        <div className="cal-modal-foot">
          <Button onClick={onClose}>cancel</Button>
          <Button icon="link" onClick={submit} disabled={!value.trim() || busy || waitLeft > 0}>
            {busy ? 'checking…' : 'pair'}
          </Button>
        </div>
      </div>
    </div>
  );
};

/* Mounted once in the App shell — re-renders on Auth store changes.
 *
 * The login modal WINS when both flags are set, and that ordering is
 * load-bearing: "sign in as an admin instead" leaves the pair modal
 * open behind the login so that cancelling the login returns to it.
 * Exactly one modal is ever on screen. */
/* ---- First-run: "Will this Domovoi have internet?" -----------------
 * The third step of first-run setup, after the admin password: the same
 * three answers as Settings → Privacy → Internet, plus "Decide later" (which leaves
 * the Home row asking). Offered only when /api/config says nobody has
 * answered — the Windows installer and `env_bootstrap --internet` answer
 * before the dashboard ever opens. The save is the same PATCH Settings →
 * Internet makes, with the Bearer the setup just minted. */
const INTERNET_FIRST_RUN_CHOICES = [
  { value: 'always', label: 'Yes, always', summary: "It's on our home internet." },
  { value: 'sometimes', label: 'Sometimes', summary: "The connection comes and goes, or it's slow or metered." },
  { value: 'never', label: 'No, keep everything in the house', summary: "There's no internet here, or I don't want Domovoi to use it." },
];

/* The AI model is on the internet and nobody has agreed to it, so nothing is
 * sent to it (domovoi/model_place.py). Said to an admin on Home and Health
 * until it is answered: agree, or pick a model in the house. */
const ModelWaitingCard = ({ admin }) => {
  const { data, refresh } = useApiObject(admin ? '/api/models/endpoint' : null,
                                         { quiet: true, refetchOnAuth: true });
  const [err, setErr] = React.useState(null);
  const waiting = ((data && data.internet_models) || []).filter((m) => m.ask);
  const note = data && data.server_note;
  const unchecked = ((data && data.internet_models) || []).find((m) => m.check);
  // It clears by itself once the server answers.
  React.useEffect(() => {
    if (!unchecked) return undefined;
    // One at a time: a server that hangs would otherwise collect questions.
    let stopped = false;
    let timer;
    const again = async () => {
      try { await refresh(); } catch (e) { /* asked again */ }
      if (!stopped) timer = setTimeout(again, 10000);
    };
    timer = setTimeout(again, 10000);
    return () => { stopped = true; clearTimeout(timer); };
  }, [!!unchecked]);
  if (!admin || (!waiting.length && !note && !unchecked)) return null;
  if (!waiting.length && !note) {
    return (
      <div role="alert" className="model-waiting" style={{ padding: 12, border: '1px solid var(--warn)', borderRadius: 8, marginBottom: 12 }}>
        <strong>The AI is waiting.</strong>
        <div style={{ margin: '4px 0 8px' }}>{unchecked.check}</div>
        <Button onClick={() => refresh()}>try again</Button>{' '}
        <Button onClick={() => { window.location.hash = '#settings/models'; }}>open Models</Button>
      </div>
    );
  }
  if (!waiting.length) {
    return (
      <div role="alert" className="model-waiting" style={{ padding: 12, border: '1px solid var(--warn)', borderRadius: 8, marginBottom: 12 }}>
        <strong>The AI’s address needs changing.</strong>
        <div style={{ margin: '4px 0 8px' }}>{note}</div>
        <Button onClick={() => { window.location.hash = '#settings/models'; }}>open Models</Button>
      </div>
    );
  }
  const names = [...new Set(waiting.map((m) => m.model))].join(', ');
  const agree = async () => {
    const asks = [...new Map(waiting.map((m) => [m.ask.key, m.ask])).values()];
    for (const ask of asks) {
      if (!await askConfirm(ask.text, { title: ask.title, confirmLabel: 'yes, use it' })) return;
    }
    setErr(null);
    try {
      // The server records exactly what was shown, or says it changed.
      const res = await apiPatch('/api/config/editable', {
        changes: { model_agreement_give_keys: asks.map((a) => a.key) },
      });
      const why = res && res.rejected && (res.rejected.model_agreement || res.rejected.__persist__);
      if (why) setErr(why);
    } catch (e) {
      setErr(mutationErrorText(e, 'Saving your answer'));
    }
    await refresh();
  };
  return (
    <div role="alert" className="model-waiting" style={{ padding: 12, border: '1px solid var(--warn)', borderRadius: 8, marginBottom: 12 }}>
      <strong>The AI is waiting for you.</strong>
      <div style={{ margin: '4px 0 8px' }}>
        {`${names} runs on the internet, or the server can’t tell Domovoi where it runs, so Domovoi sends it nothing until you agree. Timers, music and other direct commands still work.`}
      </div>
      <Button variant="primary" onClick={agree}>agree and use it</Button>{' '}
      <Button onClick={() => { window.location.hash = '#settings/models'; }}>pick a model in the house</Button>
      {err && <div className="err">{err}</div>}
    </div>
  );
};

const InternetAsk = (() => {
  let open = false;
  const subs = new Set();
  const notify = () => subs.forEach((fn) => { try { fn(); } catch { /* one bad subscriber */ } });
  return {
    get open() { return open; },
    subscribe(fn) { subs.add(fn); return () => { subs.delete(fn); }; },
    close() { open = false; notify(); },
    // Ask only when the server says nobody has answered ('' — a server
    // from before the question has no `internet_access` at all).
    async offer() {
      try {
        const cfg = await apiGet('/api/config', { quiet: true });
        if (cfg && cfg.internet_access === '') { open = true; notify(); }
      } catch { /* the Home row will ask instead */ }
    },
  };
})();

const InternetFirstRunStep = ({ onClose }) => {
  const [choice, setChoice] = useState(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState(null);
  const save = async () => {
    if (!choice || busy) return;
    setBusy(true); setErr(null);
    try {
      const res = await apiPatch('/api/config/editable', { changes: { internet_access: choice } });
      const refused = res && res.rejected && res.rejected.internet_access;
      if (refused) {
        // "No" that couldn't be saved is off all the same: say so, and the
        // pages follow it.
        const unsaved = (res.off_unsaved || []).includes('internet_access');
        if (unsaved) announceInternetChange(choice);
        setErr(unsaved ? refused : `not saved — ${refused}`); setBusy(false); return;
      }
      announceInternetChange(choice);
      onClose();
    } catch (e) {
      const text = typeof mutationErrorText === 'function'
        ? mutationErrorText(e, 'Save', { kept: false }) : apiErrorText(e);
      if (text) setErr(text);
      setBusy(false);
    }
  };
  return (
    <div className="cal-modal-bg">
      <div className="cal-modal internet-first-run" onClick={(e) => e.stopPropagation()}>
        <div className="cal-modal-head">
          <div className="ttl">will this Domovoi have internet?</div>
          <IconButton name="x" aria-label="close" title="close" onClick={onClose}/>
        </div>
        <div className="cal-modal-body">
          <div className="hint">
            Domovoi understands everything you say right here on this box either way.
            The internet only adds extras — web answers, podcast downloads, finding
            artists by the names people say. Change it any time in Settings → Privacy → Internet.
          </div>
          {INTERNET_FIRST_RUN_CHOICES.map((c) => (
            <label key={c.value} className={`internet-choice${choice === c.value ? ' on' : ''}`} data-choice={c.value}
                   style={{ display: 'flex', gap: 8, alignItems: 'flex-start', padding: '8px 0', cursor: 'pointer' }}>
              <input type="radio" name="internet-first-run" value={c.value}
                     checked={choice === c.value} onChange={() => setChoice(c.value)}/>
              <span>
                <span style={{ fontWeight: 600 }}>{c.label}</span>
                <span style={{ display: 'block', fontSize: 12, color: 'var(--fg-muted)' }}>{c.summary}</span>
              </span>
            </label>
          ))}
          <div className="hint">
            Your voice and recordings never leave this box, whatever you answer.
          </div>
          {err && <div className="err">{err}</div>}
        </div>
        <div className="cal-modal-foot">
          <Button onClick={onClose}>Decide later</Button>
          <Button variant="primary" onClick={save} disabled={busy || !choice}>
            {busy ? 'saving…' : 'Save'}
          </Button>
        </div>
      </div>
    </div>
  );
};

/* ---- First run: the welcome, and "you're all set" -----------------
 * Owner, 2026-11-04, after a real Mac install: a new owner opened the
 * dashboard, everything looked usable, and nothing said "start here" —
 * the only way in was a small Home row. Now, while the house is unclaimed,
 * every page load opens a welcome that holds the claim itself (setup code
 * → admin password), with where the code is on THIS kind of server. Its
 * words also suit someone who is not the owner: anyone on the network
 * lands here before the claim.
 *
 * "Not now" puts it away for this browser (localStorage; a browser that
 * refuses storage forgets it at the next load) and the Home row stays as
 * the reminder; that row's "claim it" opens the welcome again. It NEVER
 * shows once the house is claimed: only a status read that says
 * `setup_complete: false` opens it, so a guest on a claimed house, or a
 * browser that could not read the status at all, never sees it.
 *
 * After a claim made in this tab (here or in the admin setup dialog) comes
 * "you're all set" with the household token: what every phone, tablet and
 * browser asks for once, which is not the admin password. "Want an easier
 * one?" sets the household's own (POST /api/auth/device-token, the rule
 * checked server-side as in Settings); "Keep this one" is one click. Then
 * the internet question, as before.
 *
 * The token and the setup code stay in memory and in the request bodies:
 * never in the address, the console, or an error line (the server's
 * refusals don't repeat them, and none of these lines do either). */
const WELCOME_DISMISS_KEY = 'domovoi-welcome-dismissed';
const HOUSEHOLD_TOKEN_MIN = 12;

// A "Not now" key for the server this page talks to (Auth.perServerKey).
const firstRunKey = (key) => {
  try { if (typeof Auth !== 'undefined' && Auth.perServerKey) return Auth.perServerKey(key); } catch { /* below */ }
  return key;
};

/* Copy a secret to the clipboard. The dashboard is usually opened over
 * plain http on the LAN, where browsers withhold navigator.clipboard
 * (secure contexts only), so the hidden-textarea copy is the fallback
 * (chat.jsx chatCopyText, help.jsx). Resolves true when it copied. */
const copyToClipboard = async (text) => {
  try {
    if (navigator.clipboard && window.isSecureContext !== false) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch { /* the fallback below */ }
  try {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.setAttribute('readonly', '');
    ta.style.cssText = 'position:fixed;top:0;left:0;opacity:0;pointer-events:none';
    document.body.appendChild(ta);
    ta.select();
    let ok = false;
    try { ok = document.execCommand('copy'); } catch { ok = false; }
    document.body.removeChild(ta);
    return !!ok;
  } catch { return false; }
};

const FirstRun = (() => {
  let claiming = false;   // a claim from the welcome is on its way
  let allSet = false;     // a claim just landed in this tab
  let naming = false;     // ... and "What's your name?" comes next
  // "claim it" asked for the welcome again; so did scanning the setup-code
  // QR (its code is in the form), past an earlier "Not now".
  let wanted = setupFragmentCode() !== '';
  let putAway = null;     // "Not now" in this page (its key), whatever storage does
  let tokenVersion = 0;   // bumped by every household token saved from "you're all set"
  const subs = new Set();
  const notify = () => subs.forEach((fn) => { try { fn(); } catch { /* one bad subscriber */ } });
  const stored = () => {
    try { return localStorage.getItem(firstRunKey(WELCOME_DISMISS_KEY)) === '1'; } catch { return false; }
  };
  return {
    get claiming() { return claiming; },
    get allSet() { return allSet; },
    get naming() { return naming; },
    get wanted() { return wanted; },
    get tokenVersion() { return tokenVersion; },
    subscribe(fn) { subs.add(fn); return () => { subs.delete(fn); }; },
    // A save of the household token settled. The "you're all set" step on
    // screen may not be the one that started it: a save refused for want
    // of the sign-in puts the login in front (unmounting the step), and
    // data.js replays the save only after the step came back and read the
    // OLD token. Every mounted step re-reads on this (review 2026-11-04).
    tokenChanged() { tokenVersion += 1; notify(); },
    dismissed: () => putAway === firstRunKey(WELCOME_DISMISS_KEY) || stored(),
    dismiss() {
      putAway = firstRunKey(WELCOME_DISMISS_KEY); wanted = false;
      try { localStorage.setItem(putAway, '1'); } catch { /* this page only */ }
      notify();
    },
    // The Home row's "claim it": the welcome again, past a "Not now".
    open() { wanted = true; notify(); },
    setClaiming(on) { claiming = !!on; notify(); },
    claimed() { claiming = false; wanted = false; allSet = true; notify(); },
    finish() {
      allSet = false;
      tokenVersion = 0;
      naming = true;
      notify();
    },
    // The name step is over (answered, put off, or not needed).
    named() {
      if (!naming) return;
      naming = false;
      notify();
      InternetAsk.offer();
    },
  };
})();

// Whether the welcome is on screen. Pure, so the rule is testable alone:
// only a status read that says unclaimed opens it; a claim on its way
// keeps it up until the answer (the status flips to claimed first).
const welcomeShows = (status, { dismissed = false, wanted = false, claiming = false } = {}) => {
  if (claiming) return true;
  if (!status || status.setup_complete !== false) return false;
  return wanted || !dismissed;
};

const FirstRunWelcome = () => {
  const [code, setCode] = useState(setupFragmentCode);
  const [password, setPassword] = useState('');
  const [confirm, setConfirm] = useState('');
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState(null);
  const [showWhere, setShowWhere] = useState(false);
  const busyRef = React.useRef(false);
  const hostKind = useHostKind(true);
  const firstField = useFirstFieldFocus('welcome');

  const submit = async () => {
    if (busyRef.current) return;
    setErr(null);
    if (!code.trim()) { setErr('enter the setup code first'); return; }
    const bad = setupFormError(password, confirm);
    if (bad) { setErr(bad); return; }
    busyRef.current = true;
    setBusy(true);
    FirstRun.setClaiming(true);
    let failed = null;
    try { await Auth.setup(code.trim(), password); } catch (e) { failed = e; }
    // busy stays on through the re-check below: a second Enter in the gap
    // would start another claim.
    const idle = () => { busyRef.current = false; setBusy(false); };
    if (!failed) idle();
    if (failed) {
      // A welcome left standing on a house claimed since (another tab or
      // browser claimed it, or this claim landed and its answer was lost)
      // would answer 409 for ever. Ask again: a claimed house closes the
      // welcome, and a 409 opens the admin sign-in in its place.
      let st = null;
      try { st = Auth.refreshStatus ? await Auth.refreshStatus() : null; } catch { st = null; }
      idle();
      FirstRun.setClaiming(false);
      const claimedSince = !!st && st.setup_complete !== false;
      if (claimedSince || (failed && failed.status === 409)) {
        try { Auth.requestLogin(); } catch { /* the Home row says how */ }
        return;
      }
      setErr(loginErrorText(failed));
      return;
    }
    forgetSetupFragment();
    FirstRun.claimed();
  };
  // Claimed elsewhere while this stood open: coming back to the tab asks
  // again, and a claimed house closes it (welcomeShows).
  useEffect(() => {
    const again = () => {
      try {
        if (typeof document !== 'undefined' && document.hidden) return;
        if (!busyRef.current && Auth.refreshStatus) Auth.refreshStatus();
      } catch { /* keep what is known */ }
    };
    try {
      window.addEventListener('focus', again);
      document.addEventListener('visibilitychange', again);
    } catch { return undefined; }
    return () => {
      try {
        window.removeEventListener('focus', again);
        document.removeEventListener('visibilitychange', again);
      } catch { /* gone */ }
    };
  }, []);
  const enter = (e) => { if (e.key === 'Enter') submit(); };

  return (
    <div className="cal-modal-bg">
      <div className="cal-modal first-run" role="dialog" aria-modal="true"
           aria-label="Welcome to Domovoi" onClick={(e) => e.stopPropagation()}>
        <div className="cal-modal-body">
          <div className="first-run-hero">
            <span className="first-run-cat"><DomovoiGlyph size={44}/></span>
            <div className="first-run-title">Welcome to Domovoi!</div>
            <div className="first-run-lede">
              Your house spirit has moved in and is ready to look after your
              music, files, rooms and more. One quick step makes it yours:
              claim it with the setup code, then choose an admin password.
            </div>
          </div>
          <div className="first-run-who">
            Setting up Domovoi? Enter the setup code from the computer it’s
            installed on. Someone else in your home setting it up? Choose
            “Not now” — everything keeps working while they finish.
          </div>
          <div className="field">
            <label>setup code</label>
            <input className="cal-inp" value={code} ref={firstField}
                   autoComplete="off" autoCapitalize="none" autoCorrect="off" spellCheck={false}
                   placeholder="eight-words-separated-by-dashes"
                   onChange={(e) => setCode(e.target.value)} onKeyDown={enter}/>
            <button type="button" className="home-link first-run-where-toggle"
                    aria-expanded={showWhere} onClick={() => setShowWhere(!showWhere)}>
              where’s my code?
            </button>
            {showWhere && (
              <div className="hint setup-code-where first-run-where">
                <SetupCodeWhere kind={hostKind}/>
              </div>
            )}
          </div>
          <div className="field">
            <label>admin password (min 10 chars)</label>
            <input className="cal-inp" type="password" value={password}
                   autoComplete="new-password"
                   onChange={(e) => setPassword(e.target.value)} onKeyDown={enter}/>
          </div>
          <div className="field">
            <label>confirm password</label>
            <input className="cal-inp" type="password" value={confirm}
                   autoComplete="new-password"
                   onChange={(e) => setConfirm(e.target.value)} onKeyDown={enter}/>
          </div>
          <div className="hint first-run-why">
            The setup code is used once, to claim Domovoi. The admin password is yours to
            keep: Domovoi asks for it only when someone changes settings.
          </div>
          {err && <div className="err">{err}</div>}
        </div>
        <div className="cal-modal-foot">
          <Button onClick={() => FirstRun.dismiss()} disabled={busy}>Not now</Button>
          <Button variant="primary" icon="key" onClick={submit} disabled={busy || !password}>
            {busy ? 'working…' : 'set password'}
          </Button>
        </div>
      </div>
    </div>
  );
};

const FirstRunAllSet = () => {
  const [token, setToken] = useState(null);
  const [loadErr, setLoadErr] = useState(false);
  const [copied, setCopied] = useState(null);   // 'ok' | 'failed' | null
  const [easier, setEasier] = useState(false);
  const [mine, setMine] = useState('');
  const [saving, setSaving] = useState(false);
  const [saveErr, setSaveErr] = useState(null);
  const [changed, setChanged] = useState(false);
  const load = async () => {
    setLoadErr(false);
    try {
      const out = await apiGet('/api/auth/device-token', { quiet: true });
      if (out && out.token) setToken(out.token); else setLoadErr(true);
    } catch { setLoadErr(true); }
  };
  // Once on mount, and again whenever a save settles anywhere
  // (FirstRun.tokenChanged): a save replayed after a sign-in lands after
  // this step was remounted and had read the old token.
  const tokenVersion = FirstRun.tokenVersion;
  useEffect(() => { load(); }, [tokenVersion]);
  const changedHere = changed || tokenVersion > 0;

  const copy = async () => {
    setCopied((await copyToClipboard(token)) ? 'ok' : 'failed');
  };
  const wanted = mine.trim();
  const tooShort = wanted.length < HOUSEHOLD_TOKEN_MIN;
  const useMine = async () => {
    if (tooShort || saving) return;
    setSaveErr(null);
    setSaving(true);
    try {
      const out = await apiPost('/api/auth/device-token', { token: wanted });
      if (out && out.token) {
        try { Auth.pair(out.token); } catch { /* re-paired by the next sign-in */ }
        setToken(out.token);
        setChanged(true);
        setEasier(false);
        setMine('');
        setCopied(null);
        // Every mounted step reads it back (this one may have been
        // unmounted by a sign-in prompt meanwhile).
        FirstRun.tokenChanged();
      }
    } catch (e) {
      // The server's own words ("at least 12 characters"); they never
      // repeat the token.
      if (!isAuthFailure(e)) setSaveErr(apiErrorText(e));
    } finally { setSaving(false); }
  };

  return (
    <div className="cal-modal-bg">
      <div className="cal-modal first-run" role="dialog" aria-modal="true"
           aria-label="You're all set" onClick={(e) => e.stopPropagation()}>
        <div className="cal-modal-body">
          <div className="first-run-hero">
            <span className="first-run-cat"><DomovoiGlyph size={44}/></span>
            <div className="first-run-title">You’re all set!</div>
            <div className="first-run-lede">
              Domovoi is yours. One last thing worth keeping: your household
              token.
            </div>
          </div>
          <div className="field">
            <label>household token</label>
            {token ? (
              <div className="first-run-token-row">
                <code className="mono first-run-token" data-testid="first-run-token">{token}</code>
                <Button icon="copy" onClick={copy}>copy</Button>
              </div>
            ) : loadErr ? (
              <div className="first-run-token-missing">
                Couldn’t load it just now.{' '}
                <button type="button" className="home-link" onClick={load}>try again</button>
                {' '}· It’s always in Settings → Household → Phones & browsers → Household token.
              </div>
            ) : (
              <div className="first-run-token-missing">loading…</div>
            )}
            {copied === 'ok' && <div className="hint">copied</div>}
            {copied === 'failed' && <div className="hint">copy failed — select the token and copy it by hand</div>}
            {changedHere && <div className="hint">Saved: this is the household token now.</div>}
          </div>
          <div className="first-run-explain">
            <strong>This is not your admin password.</strong> It’s the house
            key: every phone, tablet and browser asks for it once, the first
            time it connects to Domovoi. Your admin password is only for
            changing settings.
          </div>
          {token && !easier && (
            <button type="button" className="home-link first-run-easier"
                    onClick={() => { setEasier(true); setSaveErr(null); }}>
              Want an easier one?
            </button>
          )}
          {easier && (
            <div className="field first-run-mine">
              <label>your own household token</label>
              <input className="cal-inp mono" value={mine} autoFocus
                     autoComplete="off" spellCheck={false}
                     placeholder="maple-river-lamp"
                     onChange={(e) => setMine(e.target.value)}
                     onKeyDown={(e) => { if (e.key === 'Enter') useMine(); }}/>
              <div className="hint">
                At least {HOUSEHOLD_TOKEN_MIN} characters, so a neighbour can’t
                guess it. A few words you can say out loud work well, like
                maple-river-lamp.
              </div>
              {saveErr && <div className="err">{saveErr}</div>}
              <div className="first-run-mine-acts">
                <Button onClick={() => { setEasier(false); setMine(''); setSaveErr(null); }} disabled={saving}>
                  cancel
                </Button>
                <Button variant="primary" onClick={useMine} disabled={tooShort || saving}>
                  {saving ? 'saving…' : 'Use this'}
                </Button>
              </div>
            </div>
          )}
        </div>
        <div className="cal-modal-foot">
          <Button variant="primary" onClick={() => FirstRun.finish()} disabled={saving}>
            {changedHere || !token ? 'Done' : 'Keep this one'}
          </Button>
        </div>
      </div>
    </div>
  );
};

/* ---- First run: "What's your name?" -------------------------------
 * The person who has just set the admin password gets a person of their
 * own, and this browser becomes theirs: the same ask Home's "add me" sends,
 * which the house does at once for a signed-in admin. Only right after a
 * claim in this tab, and only on a house with nobody in it, so it never
 * comes back. Not on a shared screen. "Not now" leaves Home's card. */
const FirstRunName = () => {
  const [ask, setAsk] = useState(false);
  const [name, setName] = useState('');
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState(null);
  useEffect(() => {
    (async () => {
      let nobody = false;
      try {
        if (!DeviceIdentity.owner() && DeviceIdentity.sharedScreen() !== true) {
          const r = await apiGet('/api/people', { quiet: true });
          nobody = Array.isArray(r) && r.length === 0;
        }
      } catch { /* not asked: Home's card is still there */ }
      if (nobody) setAsk(true); else FirstRun.named();
    })();
  }, []);
  if (!ask) return null;
  const save = async () => {
    if (busy || !name.trim()) return;
    setErr(null);
    setBusy(true);
    try {
      await DeviceIdentity.refresh();   // this browser's row, with the sign-in
      const r = await apiPost(`/api/devices/${encodeURIComponent(DeviceIdentity.id())}/claim-requests`,
                              { kind: 'new_person', name: name.trim() });
      if (r && r.device) DeviceIdentity.remember(r.device);
      await DeviceIdentity.refresh();
    } catch (e) {
      setErr(apiErrorText(e));
      setBusy(false);
      return;
    }
    FirstRun.named();
  };
  return (
    <div className="cal-modal-bg">
      <div className="cal-modal first-run" role="dialog" aria-modal="true"
           aria-label="What's your name?" onClick={(e) => e.stopPropagation()}>
        <div className="cal-modal-body">
          <div className="first-run-hero">
            <span className="first-run-cat"><DomovoiGlyph size={44}/></span>
            <div className="first-run-title">What’s your name?</div>
            <div className="first-run-lede">
              So your chats, music and reminders are yours. It stays in your home.
            </div>
          </div>
          <div className="field">
            <label>your name</label>
            <input className="cal-inp" value={name} maxLength={60} autoFocus autoComplete="off"
                   onChange={(e) => setName(e.target.value)}
                   onKeyDown={(e) => { if (e.key === 'Enter') save(); }}/>
          </div>
          {err && <div className="err">{err}</div>}
        </div>
        <div className="cal-modal-foot">
          <Button onClick={() => FirstRun.named()} disabled={busy}>Not now</Button>
          <Button variant="primary" icon="user-check" onClick={save} disabled={busy || !name.trim()}>
            {busy ? 'working…' : 'That’s me'}
          </Button>
        </div>
      </div>
    </div>
  );
};

/* ---- Connect this browser (a claimed house, an unpaired browser) ----
 * Owner, 2026-11-04 (Train 1): a browser that isn't paired with a claimed
 * house got only a faint "pair this phone…" line on Home — "phone" even in
 * a Mac's browser — and a page that looked half broken ("calendar
 * unavailable"). Now every such browser is greeted once: one field for
 * the household token, Connect, "Where do I find it?", and "Not now",
 * which keeps today's limited view and leaves Home a clear "Connect this
 * browser" button that opens this again.
 *
 * The same path the pair prompt uses (Auth.checkAndPair: one read carrying
 * the candidate, stored only when the server takes it), so the token goes
 * in a request header, never in an address, and a refusal never repeats
 * what was typed. Never on an unclaimed house (the welcome's job), never
 * to a paired or signed-in browser, and not to one holding a token the
 * server refused (the token notice and the pair prompt say that). "Not
 * now" is per server, as the welcome's. */
const CONNECT_DISMISS_KEY = 'domovoi-connect-dismissed';
const CONNECT_REFUSED_TEXT = "that isn't this home's household token — check it with whoever set up Domovoi and try again";
const CONNECT_WHERE_TEXT = 'Ask whoever set up Domovoi — it’s in Settings → Household → Phones & browsers → Household token.';

const ConnectAsk = (() => {
  let wanted = false;     // Home's "Connect this browser"
  let putAway = null;     // "Not now" in this page (its key)
  const subs = new Set();
  const notify = () => subs.forEach((fn) => { try { fn(); } catch { /* one bad subscriber */ } });
  const key = () => firstRunKey(CONNECT_DISMISS_KEY);
  return {
    get wanted() { return wanted; },
    subscribe(fn) { subs.add(fn); return () => { subs.delete(fn); }; },
    dismissed: () => {
      if (putAway === key()) return true;
      try { return localStorage.getItem(key()) === '1'; } catch { return false; }
    },
    dismiss() {
      wanted = false; putAway = key();
      try { localStorage.setItem(putAway, '1'); } catch { /* this page only */ }
      notify();
    },
    open() { wanted = true; notify(); },
    done() { wanted = false; notify(); },
    // The older pair prompt (data.js, a refused device-tier read) was just
    // closed without pairing: that was this page's answer too, so the
    // connect prompt doesn't ask again behind it (review 2026-11-04). For
    // this page only; nothing is stored.
    quietForPage() { wanted = false; putAway = key(); notify(); },
  };
})();

// Whether the connect prompt is on screen. Pure. `held`: this browser
// still holds a household token for the server (refused or waiting).
const connectShows = (status, { paired = false, signedIn = false, held = false,
                                dismissed = false, wanted = false } = {}) => {
  if (!status || status.setup_complete !== true) return false;
  if (paired || signedIn || status.authenticated) return false;
  if (wanted) return true;
  return !held && !dismissed;
};

const ConnectPrompt = () => {
  const [value, setValue] = useState('');
  const [err, setErr] = useState(null);
  const [busy, setBusy] = useState(false);
  const [where, setWhere] = useState(false);
  const field = useFirstFieldFocus('connect');
  const connect = async () => {
    setErr(null);
    if (!value.trim()) { setErr('type the household token first'); return; }
    if (busy) return;
    setBusy(true);
    let out;
    try { out = await Auth.checkAndPair(value); } catch { out = { kind: 'unavailable' }; }
    setBusy(false);
    if (out.kind === 'accepted') { ConnectAsk.done(); return; }
    if (out.kind === 'refused') setErr(CONNECT_REFUSED_TEXT);
    else if (out.kind === 'waiting') setErr(pairWaitText(out.waitMs || 0));
    else setErr(PAIR_UNCHECKED_TEXT);
  };
  return (
    <div className="cal-modal-bg">
      <div className="cal-modal first-run" role="dialog" aria-modal="true"
           aria-label="Connect this browser" onClick={(e) => e.stopPropagation()}>
        <div className="cal-modal-body">
          <div className="first-run-hero">
            <span className="first-run-cat"><DomovoiGlyph size={44}/></span>
            <div className="first-run-title">Welcome!</div>
            <div className="first-run-lede">
              Enter this home’s household token to connect this browser to
              Domovoi: your music, rooms, files and calendar, with live updates.
            </div>
          </div>
          <div className="field">
            <label>household token</label>
            <input className="cal-inp mono" value={value} ref={field}
                   autoComplete="off" spellCheck={false}
                   onChange={(e) => setValue(e.target.value)}
                   onKeyDown={(e) => { if (e.key === 'Enter') connect(); }}/>
            <button type="button" className="home-link first-run-where-toggle"
                    aria-expanded={where} onClick={() => setWhere(!where)}>
              Where do I find it?
            </button>
            {where && <div className="hint first-run-where connect-where">{CONNECT_WHERE_TEXT}</div>}
          </div>
          <div className="first-run-who">
            It’s the house key every phone, tablet and browser asks for once —
            not the admin password. Set up this Domovoi yourself?{' '}
            <button type="button" className="home-link" onClick={() => { try { Auth.openModal(); } catch { /* auth.js absent */ } }}>
              sign in as the admin
            </button>{' '}instead.
          </div>
          {err && <div className="err">{err}</div>}
        </div>
        <div className="cal-modal-foot">
          <Button onClick={() => ConnectAsk.dismiss()} disabled={busy}>Not now</Button>
          <Button variant="primary" icon="link" onClick={connect} disabled={busy || !value.trim()}>
            {busy ? 'checking…' : 'Connect'}
          </Button>
        </div>
      </div>
    </div>
  );
};

const AuthModalHost = () => {
  const [, force] = React.useReducer((x) => x + 1, 0);
  // subscribeModal: every change, plus the login modal coming down the
  // moment a sign-in succeeds (auth.js signedIn).
  //
  // A dialog that is OPENING renders at once (flushSync), inside the call
  // that opened it: "sign in" calls Auth.openModal() from its click, so the
  // modal, and the focus its first field takes (useFirstFieldFocus), land
  // inside that click handler, the surest place for a phone to treat the
  // focus as the tap's and raise its keyboard on the field. Left to React's
  // own schedule they landed after the handler had returned (2026-10-13:
  // on a phone the keyboard came up without the caret in the field; not
  // reproduced in an emulated phone, where both ways focus the field).
  // Every other change re-renders as before.
  useEffect(() => {
    let shown = { login: !!Auth.modalOpen, pair: !!Auth.pairModalOpen };
    const onChange = () => {
      const now = { login: !!Auth.modalOpen, pair: !!Auth.pairModalOpen };
      const opening = (now.login && !shown.login) || (now.pair && !shown.pair);
      shown = now;
      if (opening && typeof ReactDOM !== 'undefined' && typeof ReactDOM.flushSync === 'function') {
        try { ReactDOM.flushSync(force); return; } catch { /* rendering already: the normal path */ }
      }
      force();
    };
    return Auth.subscribeModal ? Auth.subscribeModal(onChange) : Auth.subscribe(onChange);
  }, []);
  useEffect(() => InternetAsk.subscribe(force), []);
  useEffect(() => FirstRun.subscribe(force), []);
  useEffect(() => ConnectAsk.subscribe(force), []);
  // The shell renders after the first status read (index.html, Auth.ready);
  // one that failed is asked again here, so the welcome can still find an
  // unclaimed house.
  useEffect(() => {
    try { if (!Auth.status && Auth.refreshStatus) Auth.refreshStatus(); } catch { /* auth.js absent */ }
  }, []);
  // Keyed on the opening: a prompt that comes back is a fresh form, never
  // the last one's typed password and error.
  if (Auth.modalOpen) return <LoginModal key={`login-${Auth.modalSeq || 0}`} onClose={() => Auth.closeModal()}/>;
  if (Auth.pairModalOpen) {
    return <PairModal onClose={() => { Auth.closePairModal(); ConnectAsk.quietForPage(); }}/>;
  }
  if (FirstRun.allSet) return <FirstRunAllSet/>;
  if (FirstRun.naming) return <FirstRunName/>;
  if (InternetAsk.open) return <InternetFirstRunStep onClose={() => InternetAsk.close()}/>;
  if (welcomeShows(Auth.status, { dismissed: FirstRun.dismissed(), wanted: FirstRun.wanted,
                                  claiming: FirstRun.claiming })) {
    return <FirstRunWelcome/>;
  }
  let paired = false; let signedIn = false; let held = false;
  try {
    paired = typeof Auth.isPaired !== 'function' || !!Auth.isPaired();
    signedIn = !!(Auth.isLoggedIn && Auth.isLoggedIn());
    held = !paired && !!(Auth.storedDeviceToken && Auth.storedDeviceToken());
  } catch { /* an Auth without them: say nothing */ paired = true; }
  if (connectShows(Auth.status, { paired, signedIn, held, dismissed: ConnectAsk.dismissed(),
                                  wanted: ConnectAsk.wanted })) {
    return <ConnectPrompt/>;
  }
  return null;
};

/* ---- "this device may not change files" -------------------------
 * The refusal an admin's per-device block produces, rendered AT the
 * button that was pressed rather than in a toast, and never as a
 * prompt.
 *
 * It exists because the alternative is worse than useless: the server
 * refuses a blocked device 403, the dashboard's generic auth retry read
 * that as "sign in", and the person whose tablet an admin deliberately
 * blocked was asked for the household's admin password — which implies
 * typing it would help, and it does not (the block is on the device).
 * data.js now marks that refusal `deviceBlocked`; this says what it is.
 *
 * `role="alert"` because it appears in answer to a press, and the
 * person may not be looking at this corner of the screen. */
const WriteBlockedNotice = ({ reason, children }) => {
  if (!reason) return null;
  return (
    <div style={{ display: 'flex', gap: 8, alignItems: 'flex-start',
                  padding: '8px 14px', borderBottom: '1px solid var(--border)',
                  background: 'var(--sunken)', color: 'var(--fg-muted)',
                  fontSize: 12, lineHeight: 1.5 }}>
      <Icon name="lock" size={13}/>
      {/* The live region is the SENTENCE, not the strip: a screen
          reader announcing a lock glyph helps nobody. */}
      <span role="alert">
        {reason}. An admin lifts the block in Settings → Phones & browsers.{children}
      </span>
    </div>
  );
};

/* ---- A timer or reminder went off: the dashboard's alert ----------
 * The owner missed a garage timer because he was not in the garage, and
 * the dashboard only listed timers. Now every room announces every
 * room's timers (the core), and an open dashboard says so too: a card
 * per fire, at the top, that STAYS until someone dismisses it — the
 * point is the person who was not in the room, so it is not the 12 s
 * toast. Rendered once, by the App shell in index.html.
 *
 * Sources: the `timer_fires.changed` push (the fires of the last hour,
 * unmasked — the socket is device tier) and a catch-up read of
 * GET /api/timers/fires on mount, whenever the socket comes back, and
 * every 30 s while it is down (an unpaired tablet's socket is refused
 * for good; the read is open, but to a browser with no household
 * credential it reaches back only 10 minutes — `window_sec: 600` —
 * which is as far back as a catch-up alerts anyway), so a fire that went
 * off while this tab slept still shows.
 *
 * The last fire this browser has seen is remembered (its id and when it
 * went off), so a reload does not replay the day: a first visit alerts
 * only what fired in the last 2 minutes, a catch-up only the last 10, and
 * a card hides on its own 30 minutes after the fire. Dismissals are per
 * device (no server state). When the server's history is BEHIND what was
 * remembered — a rebuilt or restored database, a reinstall on the same
 * address — the browser starts over as on a first visit (and forgets its
 * dismissals) instead of silently skipping every new fire up to the old id.
 *
 * On a phone (760px and below) only the newest card shows, with "+N
 * more" to open the rest and "dismiss all"; the stack sits under the
 * dialogs (z-index 85: over the full-screen editors at 80, under the
 * confirm dialogs at 90 and the modals at 100), so it never covers the
 * buttons of a dialog someone is using.
 *
 * Where (2026-11-05, owner: notifications as uniform as possible): top
 * centre with the toasts, in the toast look (.toast: the other theme's
 * palette, 15px, the tone as the left rail), but in a layer of its own
 * at 85, because the toast stack (111) is above the dialogs. The two
 * share one column: the cards start right under whatever the toast host
 * (#toast-host, index.html) holds — its height is watched and handed to
 * the cards as --toast-stack-h — so a toast never lies over a card.
 *
 * A reminder's words stay off a shared screen (the kitchen tablet an
 * admin marked), and off any browser the server masked them for (no
 * household credential). A plain timer's label ("pasta") shows.
 *
 * No browser notification, no sound: a plain-http LAN page is not a
 * secure context, and Web Push would need a third party.
 *
 * Every top-level name here starts with TimerFire / TIMER_FIRE_ (one
 * Babel scope for every script). */
const TIMER_FIRE_SEEN_KEY = 'domovoi-timer-fire-seen';
const TIMER_FIRE_DISMISSED_KEY = 'domovoi-timer-fire-dismissed';
const TIMER_FIRE_FIRST_LOAD_MS = 2 * 60 * 1000;    // a first visit alerts only this recent
const TIMER_FIRE_CATCHUP_MS = 10 * 60 * 1000;      // a catch-up alerts only this recent
const TIMER_FIRE_HIDE_MS = 30 * 60 * 1000;         // a card hides this long after the fire
const TIMER_FIRE_VISIBLE = 3;
const TIMER_FIRE_DISMISSED_KEEP = 50;
const TIMER_FIRE_PAGE = 50;
const TIMER_FIRE_PAGES = 5;                        // catch-up pages per (re)connect
const TIMER_FIRE_EVENTS = ['timer_fires.changed', '_status'];
const TIMER_FIRE_POLL_MS = 30 * 1000;              // catch-up while the socket is down
const TIMER_FIRE_PHONE = '(max-width: 760px)';

/* localStorage, every access guarded: a private window, blocked site data
 * or a full quota must never take the shell down. */
const TimerFireStore = {
  // The last fire taken in, `{ id, at }` (`at`: its fired_at; null for a
  // plain id stored before that was kept), or null: never, on this origin.
  seen() {
    try {
      const raw = localStorage.getItem(_shellKey(TIMER_FIRE_SEEN_KEY));
      if (raw == null) return null;
      let v = null;
      try { v = JSON.parse(raw); } catch { v = null; }
      if (typeof v === 'number') v = { id: v, at: null };
      if (!v || typeof v !== 'object') return null;
      const id = Number(v.id);
      if (!Number.isFinite(id) || id < 0) return null;
      return { id, at: typeof v.at === 'string' ? v.at : null };
    } catch { return null; }
  },
  setSeen(v) {
    try { localStorage.setItem(_shellKey(TIMER_FIRE_SEEN_KEY), JSON.stringify(v)); } catch { /* not kept */ }
  },
  forgetDismissed() {
    try { localStorage.removeItem(_shellKey(TIMER_FIRE_DISMISSED_KEY)); } catch { /* not kept */ }
    return [];
  },
  dismissed() {
    try {
      const list = JSON.parse(localStorage.getItem(_shellKey(TIMER_FIRE_DISMISSED_KEY)) || '[]');
      return Array.isArray(list) ? list.filter((x) => Number.isFinite(x)) : [];
    } catch { return []; }
  },
  // Add one id (the last 50 are kept) and return the new list; `fallback`
  // is what this page already knew, for when storage cannot be read.
  dismiss(id, fallback) {
    return TimerFireStore.dismissAll([id], fallback);
  },
  dismissAll(ids, fallback) {
    const stored = TimerFireStore.dismissed();
    const base = stored.length ? stored : (fallback || []);
    const next = base.filter((x) => !ids.includes(x)).concat(ids).slice(-TIMER_FIRE_DISMISSED_KEEP);
    try { localStorage.setItem(_shellKey(TIMER_FIRE_DISMISSED_KEY), JSON.stringify(next)); } catch { /* not kept */ }
    return next;
  },
};

// true at 760px and below (the phone layout), false above; false when the
// browser can't say.
const TimerFireUsePhone = () => {
  const mq = React.useMemo(() => {
    try { return typeof window.matchMedia === 'function' ? window.matchMedia(TIMER_FIRE_PHONE) : null; } catch { return null; }
  }, []);
  const [phone, setPhone] = React.useState(() => !!(mq && mq.matches));
  React.useEffect(() => {
    if (!mq) return undefined;
    const on = () => setPhone(!!mq.matches);
    if (mq.addEventListener) mq.addEventListener('change', on);
    else if (mq.addListener) mq.addListener(on);
    return () => {
      if (mq.removeEventListener) mq.removeEventListener('change', on);
      else if (mq.removeListener) mq.removeListener(on);
    };
  }, [mq]);
  return phone;
};

const TimerFireTitle = (f) => `${f.is_reminder ? 'Reminder' : 'Timer done'} · ${f.room_id || 'no room'}`;

/* The card's body line, or null. A reminder's words, unless this is a
 * shared screen or the server masked them; a timer's label, or its
 * length the way Home names an unlabelled timer. */
const TimerFireBody = (f, shared) => {
  if (f.is_reminder) return (shared || f.masked) ? null : (f.message || 'reminder');
  if (f.label) return f.label;
  const total = (Date.parse(f.due_at) - Date.parse(f.created_at)) / 1000;
  if (!(total > 0)) return 'timer';
  return total < 90 ? `${Math.round(total)}s timer` : `${Math.round(total / 60)} min timer`;
};

// Heard somewhere → ok; still on its way → warn; heard nowhere → err.
// A browser with no household credential gets no per-room rows (rule F1:
// `deliveries` is []), so its summary is what says a fire is on its way.
const TimerFireTone = (f) => {
  if ((f.heard_in || []).length) return 'ok';
  const rows = f.deliveries || [];
  if (rows.some((d) => d.outcome === 'pending' || d.outcome === 'sending')) return 'warn';
  if (!rows.length && String(f.summary || '').startsWith('announcing')) return 'warn';
  return 'err';
};

const TimerFireClock = (iso) => (window.fmtClock
  ? window.fmtClock(iso)
  : new Date(iso).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' }));

const TimerFireCard = ({ f, shared, onDismiss }) => {
  const body = TimerFireBody(f, shared);
  const openHome = () => { try { window.location.hash = 'home'; } catch { /* no location */ } };
  const when = TimerFireClock(f.fired_at);
  return (
    <div className="toast timer-fire-card" data-fire={f.id} data-tone={TimerFireTone(f)}>
      <span className="timer-fire-dot"><StatusDot tone={TimerFireTone(f)}/></span>
      <div className="timer-fire-open" role="link" tabIndex={0} title="open home" onClick={openHome}
           onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); openHome(); } }}>
        <div className="timer-fire-title">{TimerFireTitle(f)}</div>
        {body != null && (
          <div className="timer-fire-body">{body}</div>
        )}
        <div className="timer-fire-meta mono">
          {f.summary ? `${f.summary} · ${when}` : when}
        </div>
      </div>
      <IconButton name="x" title="dismiss" aria-label="dismiss" onClick={onDismiss}/>
    </div>
  );
};

const TimerFireAlerts = () => {
  const shared = useSharedScreen();
  const phone = TimerFireUsePhone();
  // On a phone the stack shows the newest card only, until "+N more".
  const [expanded, setExpanded] = React.useState(false);
  // Every fire that alerted on this page load, by id (a later push for the
  // same id replaces it, which is how its summary updates in place).
  const [alerts, setAlerts] = React.useState(() => new Map());
  const [dismissed, setDismissed] = React.useState(() => TimerFireStore.dismissed());
  // The last fire this browser has taken in, `{ id, at }` (null: never, on
  // this origin). A ref for the logic, state so it is stored after the render.
  const seenRef = React.useRef(TimerFireStore.seen());
  const [seen, setSeen] = React.useState(seenRef.current);
  React.useEffect(() => { if (seen != null) TimerFireStore.setSeen(seen); }, [seen]);
  const offsetRef = React.useRef(0);                 // server clock − this clock, ms
  const serverNow = () => Date.now() + offsetRef.current;
  const [, bump] = React.useReducer((n) => n + 1, 0);
  const [live, setLive] = React.useState(() => {
    try { return typeof stateBus !== 'undefined' && !!stateBus.connected; } catch { return false; }
  });

  /* The server's fire history is not the one this browser remembers (the
   * database was rebuilt or restored, or another install answers on this
   * address): its ids started again, so every new fire up to the old id
   * would be skipped. Start over as a first visit, dismissals included. */
  const startOver = () => {
    seenRef.current = null;
    setAlerts(new Map());
    setDismissed(TimerFireStore.forgetDismissed());
  };

  /* Take in a batch of fires. Only a fire newer than the last one seen
   * alerts, and with `windowMs` only one that young (server clock). With
   * nothing seen yet (a first visit), every fire older than 2 minutes is
   * taken as seen instead. A fire already on screen is updated either way. */
  const ingest = (fires, nowMs, windowMs) => {
    const list = (Array.isArray(fires) ? fires : []).filter((f) => f && Number.isFinite(f.id));
    const age = (f) => nowMs - Date.parse(f.fired_at);
    const was = seenRef.current;
    if (was && was.at && list.some((f) => f.id <= was.id && Date.parse(f.fired_at) > Date.parse(was.at))) {
      // A fire at or below the remembered id went off AFTER the remembered
      // one: the ids started again.
      startOver();
    }
    let base = seenRef.current == null ? null : seenRef.current.id;
    let win = windowMs;
    if (base == null) {
      base = list.filter((f) => !(age(f) <= TIMER_FIRE_FIRST_LOAD_MS))
        .reduce((m, f) => Math.max(m, f.id), 0);
      win = win == null ? TIMER_FIRE_FIRST_LOAD_MS : Math.min(win, TIMER_FIRE_FIRST_LOAD_MS);
    }
    const fresh = new Set(list.filter((f) => f.id > base && (win == null || age(f) <= win)).map((f) => f.id));
    if (list.length) {
      setAlerts((cur) => {
        let next = null;
        for (const f of list) {
          if (!fresh.has(f.id) && !cur.has(f.id)) continue;
          if (!next) next = new Map(cur);
          next.set(f.id, f);
        }
        return next || cur;
      });
    }
    const topFire = list.reduce((m, f) => (m == null || f.id > m.id ? f : m), null);
    const byId = new Map(list.map((f) => [f.id, f]));
    let top;
    if (topFire && topFire.id >= base) top = { id: topFire.id, at: topFire.fired_at || null };
    else if (seenRef.current && seenRef.current.id === base) top = seenRef.current;
    else top = { id: base, at: byId.has(base) ? (byId.get(base).fired_at || null) : null };
    seenRef.current = top;
    setSeen(top);
  };

  const busyRef = React.useRef(false);
  const againRef = React.useRef(false);
  const catchUp = async () => {
    if (busyRef.current) { againRef.current = true; return; }
    busyRef.current = true;
    try {
      for (let page = 0; page < TIMER_FIRE_PAGES; page += 1) {
        const from = seenRef.current == null ? null : seenRef.current.id;
        // A first visit reads the newest page; afterwards, everything
        // past the last fire seen, oldest first.
        const path = from == null
          ? `/api/timers/fires?limit=${TIMER_FIRE_PAGE}`
          : `/api/timers/fires?since_id=${from}&limit=${TIMER_FIRE_PAGE}`;
        const r = await apiGet(path, { quiet: true });
        if (!r || !Array.isArray(r.fires)) break;
        const at = Date.parse(r.server_now);
        if (Number.isFinite(at)) offsetRef.current = at - Date.now();
        if (from != null && page === 0 && r.fires.length === 0) {
          // Nothing past the last fire seen. If the newest fire the server
          // has is BEHIND it (or it has none at all), this browser
          // remembers another history: read the newest page as a first visit.
          // An answer held to a window (`window_sec`: no household
          // credential) that is empty only says nothing went off lately.
          const top = await apiGet('/api/timers/fires?limit=1', { quiet: true });
          if (!top || !Array.isArray(top.fires)) break;
          const newest = top.fires[0];
          const whole = top.window_sec == null;
          if (newest ? newest.id < from : (whole && from > 0)) { startOver(); continue; }
          break;
        }
        ingest(r.fires, serverNow(), TIMER_FIRE_CATCHUP_MS);
        if (from == null || r.fires.length < TIMER_FIRE_PAGE) break;
      }
    } catch {
      // Quiet on purpose: 503 without the fire history (V018), 404 on an
      // older server, or the network away. The next reconnect asks again.
    } finally {
      busyRef.current = false;
      if (againRef.current) { againRef.current = false; catchUp(); }
    }
  };

  React.useEffect(() => { catchUp(); }, []);

  /* A credential arrived or went (a pairing, a sign-in or sign-out): the
   * cards on screen were read under the old one — a reminder's words
   * masked for a browser with no household credential (rule M1), or
   * shown to one that has since lost it. Read the newest page again under
   * the new one; ingest() replaces a card already on screen by its id,
   * and alerts only what the catch-up rule would. Once per credential
   * change, never on a notify that changed none (a modal opening). */
  const rereadRef = React.useRef(null);
  rereadRef.current = async () => {
    try {
      const r = await apiGet(`/api/timers/fires?limit=${TIMER_FIRE_PAGE}`, { quiet: true });
      if (!r || !Array.isArray(r.fires)) return;
      const at = Date.parse(r.server_now);
      if (Number.isFinite(at)) offsetRef.current = at - Date.now();
      ingest(r.fires, serverNow(), TIMER_FIRE_CATCHUP_MS);
    } catch { /* quiet, like the catch-up */ }
  };
  React.useEffect(() => {
    if (typeof Auth === 'undefined' || !Auth.subscribe) return undefined;
    try {
      let seen = Auth.credentialVersion;
      return Auth.subscribe(() => {
        if (Auth.credentialVersion === seen) return;
        seen = Auth.credentialVersion;
        rereadRef.current();
      });
    } catch { return undefined; }
  }, []);

  useStateEvents(TIMER_FIRE_EVENTS, (ev) => {
    if (ev.type === '_status') { setLive(!!ev.connected); if (ev.connected) catchUp(); return; }
    if (Array.isArray(ev.data)) ingest(ev.data, serverNow(), null);
  });
  // No pushes while the socket is down — for good on an unpaired tablet,
  // whose /ws/state is refused: read the (open) history every 30 s
  // instead, as Home does for its timers. Skipped while the tab is hidden.
  const catchUpRef = React.useRef(catchUp);
  catchUpRef.current = catchUp;
  React.useEffect(() => {
    if (live) return undefined;
    const t = setInterval(() => {
      let away = false;
      try { away = typeof document !== 'undefined' && !!document.hidden; } catch { away = false; }
      if (!away) catchUpRef.current();
    }, TIMER_FIRE_POLL_MS);
    return () => clearInterval(t);
  }, [live]);

  const hidden = new Set(dismissed);
  const now = serverNow();
  const shown = [...alerts.values()]
    .filter((f) => !hidden.has(f.id) && now - Date.parse(f.fired_at) < TIMER_FIRE_HIDE_MS)
    .sort((a, b) => b.id - a.id);
  // A card hides by itself 30 minutes on: look again now and then.
  const anyShown = shown.length > 0;
  React.useEffect(() => {
    if (!anyShown) return undefined;
    const t = setInterval(bump, 30 * 1000);
    return () => clearInterval(t);
  }, [anyShown]);
  // Under the toasts, never under a toast: the cards start below whatever
  // the toast host holds (its height + the 8px gap, 0 while it is empty).
  const stackRef = React.useRef(null);
  React.useLayoutEffect(() => {
    const el = stackRef.current;
    const host = typeof document !== 'undefined' && document.getElementById
      ? document.getElementById('toast-host') : null;
    if (!el || !host) return undefined;
    const place = () => {
      const hgt = host.offsetHeight;
      el.style.setProperty('--toast-stack-h', hgt > 0 ? `${hgt + 8}px` : '0px');
    };
    place();
    let ro = null;
    try { ro = new ResizeObserver(place); ro.observe(host); } catch { /* placed once */ }
    return () => { if (ro) ro.disconnect(); };
  }, [anyShown]);
  if (!anyShown) return null;

  const dismiss = (id) => setDismissed((cur) => TimerFireStore.dismiss(id, cur));
  const dismissAll = () => {
    const ids = shown.map((f) => f.id);
    setDismissed((cur) => TimerFireStore.dismissAll(ids, cur));
    setExpanded(false);
  };
  const visible = phone && !expanded ? 1 : TIMER_FIRE_VISIBLE;
  const more = shown.length - visible;
  const chip = { fontSize: 13, color: 'var(--fg-muted)', background: 'var(--overlay)',
                 border: '1px solid var(--border-strong)', borderRadius: 'var(--r-sm)', padding: '2px 8px' };
  /* Top centre under the toast host (.timer-fire-alerts, styles.css).
   * z-index 85: over the full-screen editors (80), under the confirm
   * dialogs (90), the modals (100) and the toast (111), so a card that
   * stays never covers a dialog's buttons or a toast. */
  return (
    <div className="timer-fire-alerts theme-invert" role="alert" ref={stackRef}>
      {shown.slice(0, visible).map((f) => (
        <TimerFireCard key={f.id} f={f} shared={shared} onDismiss={() => dismiss(f.id)}/>
      ))}
      {shown.length > 1 && (
        <div className="timer-fire-foot">
          {phone && expanded && (
            <button type="button" className="btn btn-ghost timer-fire-fewer mono" style={chip}
                    onClick={() => setExpanded(false)}>fewer</button>
          )}
          {more > 0 && (phone ? (
            <button type="button" className="btn btn-ghost timer-fire-more mono" style={chip}
                    aria-label={`show ${more} more`} onClick={() => setExpanded(true)}>+{more} more</button>
          ) : (
            <div className="timer-fire-more mono" style={chip}>+{more} more</div>
          ))}
          <button type="button" className="btn btn-ghost timer-fire-dismiss-all mono" style={chip}
                  onClick={dismissAll}>dismiss all</button>
        </div>
      )}
    </div>
  );
};

/* ---- the container guard (docs/CONTAINER_GUARD.md) ----------------
 * ONE shared read for the whole page, the way useInternetPolicy is: the
 * household list (/api/containers/incidents — plain words, the banner,
 * the freeze) when this browser holds a household credential, else the
 * open summary (/api/containers/summary — only "something needs an
 * admin's attention"). Live through `containers.changed` on the state
 * socket; re-read every 30 s while the socket is down (an unpaired
 * browser's socket is refused for good) and on every credential change.
 * The banner, Home's problems row and Settings → Health all read it. */
const CONTAINER_GUARD_POLL_MS = 30 * 1000;
const CONTAINER_GUARD_EVENT = 'containers.changed';
const CONTAINER_GUARD_GUEST_TEXT = "Something needs an admin's attention.";

const ContainerGuardStore = (() => {
  // tier: 'household' (the list) | 'open' (the summary) | null (not read yet)
  let state = { loaded: false, tier: null, data: null };
  const subs = new Set();
  let started = false;
  let busy = false;
  let again = false;
  const emit = () => subs.forEach((fn) => { try { fn(state); } catch { /* one bad subscriber */ } });
  const set = (next) => { state = next; emit(); };
  const refresh = async () => {
    if (busy) { again = true; return; }
    busy = true;
    try {
      let got = null;
      let tier = 'household';
      try { got = await apiGet('/api/containers/incidents', { quiet: true }); } catch { got = null; }
      if (!got || !Array.isArray(got.incidents)) {
        tier = 'open';
        try { got = await apiGet('/api/containers/summary', { quiet: true }); } catch { got = null; }
      }
      // An older server has neither: nothing to show, nothing broken.
      if (got) set({ loaded: true, tier, data: got });
    } finally {
      busy = false;
      if (again) { again = false; refresh(); }
    }
  };
  const start = () => {
    if (started) return;
    started = true;
    refresh();
    try {
      stateBus.subscribe((ev) => {
        if (ev.type === CONTAINER_GUARD_EVENT && ev.data && Array.isArray(ev.data.incidents)) {
          set({ loaded: true, tier: 'household', data: ev.data });
        } else if (ev.type === '_status' && ev.connected) {
          refresh();
        }
      });
    } catch { /* no socket at all: the poll below covers it */ }
    try {
      if (typeof Auth !== 'undefined' && Auth.subscribe) {
        let seen = Auth.credentialVersion;
        Auth.subscribe(() => {
          if (Auth.credentialVersion === seen) return;
          seen = Auth.credentialVersion;
          refresh();
        });
      }
    } catch { /* no auth module */ }
    setInterval(() => {
      let away = false;
      try { away = !!document.hidden; } catch { away = false; }
      let live = false;
      try { live = !!stateBus.connected && state.tier === 'household'; } catch { live = false; }
      if (!away && !live) refresh();
    }, CONTAINER_GUARD_POLL_MS);
  };
  return {
    get: () => state,
    refresh,
    subscribe(fn) {
      subs.add(fn);
      start();
      return () => subs.delete(fn);
    },
  };
})();

const useContainerGuard = () => {
  const [s, setS] = React.useState(() => ContainerGuardStore.get());
  React.useEffect(() => ContainerGuardStore.subscribe(setS), []);
  return s;
};

/* What the banner shows, from the store: `{show, tone, text, ids,
 * failures}`. tone: 'tamper' | 'error' | 'warn'. A shared screen (the
 * kitchen tablet) says only the guest line, like Home's problems. */
const containerGuardBanner = (s, { shared = false } = {}) => {
  const none = { show: false, tone: null, text: '', ids: [], failures: [] };
  if (!s || !s.loaded || !s.data) return none;
  if (s.tier === 'household') {
    const b = s.data.banner || {};
    if (!b.show) return none;
    const shown = new Set(b.incident_ids || []);
    const failures = (s.data.incidents || []).filter((i) => shown.has(i.id) && i.can_acknowledge);
    return { show: true, tone: b.tone || 'error', text: shared ? CONTAINER_GUARD_GUEST_TEXT : b.text,
             ids: [...shown], failures: shared ? [] : failures, frozen: !!b.frozen };
  }
  if (!s.data.attention) return none;
  return { show: true, tone: s.data.tone === 'warn' ? 'warn' : 'error',
           text: s.data.text || CONTAINER_GUARD_GUEST_TEXT, ids: [], failures: [] };
};

/* The banner on EVERY page (rendered by the shell, index.html), while
 * anything is open: red for tampering and a required container's
 * failure, amber for an optional one's. An admin may acknowledge the
 * failures it shows (hidden until something new happens); a tamper
 * incident is cleared on Settings → Health, after review. */
const ContainerGuardBanner = () => {
  const s = useContainerGuard();
  const shared = useSharedScreen();
  const admin = useAdminSignedIn();
  const [fire, toastNode] = useToast();
  const [busy, setBusy] = React.useState(false);
  const b = containerGuardBanner(s, { shared });
  // The banner sticks to the top of .main, the scroller every page shares,
  // so whatever a page scrolls into view (Music's queue button brings the
  // Room queue tab to the top of a phone's screen) must stop BELOW it, not
  // under it: its height goes to .main's scroll-padding-top (styles.css).
  const bannerRef = React.useRef(null);
  const measureBanner = () => {
    const el = bannerRef.current;
    if (el) document.documentElement.style.setProperty('--guard-banner-h', `${el.offsetHeight}px`);
  };
  // Every render (its words may have changed), and while it shows, every
  // resize (a phone turned); unset once it's gone.
  React.useLayoutEffect(measureBanner);
  React.useLayoutEffect(() => {
    const root = document.documentElement;
    if (!bannerRef.current) { root.style.removeProperty('--guard-banner-h'); return undefined; }
    let ro = null;
    try { ro = new ResizeObserver(measureBanner); ro.observe(bannerRef.current); } catch { /* renders still measure */ }
    return () => { if (ro) ro.disconnect(); root.style.removeProperty('--guard-banner-h'); };
  }, [b.show]);
  if (!b.show) return toastNode || null;
  const red = b.tone !== 'warn';
  const onlyFailures = b.failures.length > 0 && b.failures.length === b.ids.length;
  const acknowledge = async () => {
    setBusy(true);
    try {
      for (const f of b.failures) {
        await apiPost(`/api/containers/incidents/${f.id}/acknowledge`, {});
      }
      await ContainerGuardStore.refresh();
    } catch (e) {
      reportMutationFailure(fire, 'acknowledge', e);
    } finally {
      setBusy(false);
    }
  };
  return (
    <>
      <div ref={bannerRef} className={`guard-banner ${red ? 'guard-banner-err' : 'guard-banner-warn'}`}
           role="alert" data-tone={b.tone}>
        <StatusDot tone={red ? 'err' : 'warn'} live/>
        <span className="guard-banner-text">{b.text}</span>
        <span className="guard-banner-actions">
          <a className="guard-banner-link mono" href="#settings/health/containers">details</a>
          {admin && onlyFailures && (
            <button type="button" className="btn btn-ghost guard-banner-ack mono" disabled={busy}
                    onClick={acknowledge}>{busy ? 'acknowledging…' : 'acknowledge'}</button>
          )}
        </span>
      </div>
      {toastNode}
    </>
  );
};

/* ---- "this Domovoi doesn't recognise this browser any more" ------
 * (2026-10-17.) A browser whose stored household token the server
 * refused, or whose address the server told to wait after wrong tokens
 * (auth.js deviceTrouble). The token has already stopped going out
 * (data.js); this says so ONCE, at the top of every page, instead of
 * each panel failing on its own, and offers the ways back: pair again
 * (the pair modal, which also offers signing in), sign in as an admin
 * (which fetches the current token itself), or, for a refusal that may
 * have been a blip, try the old token once more. The server's 429 words
 * ("or sign in as an admin") are the server's; these are this page's. */
const tokenWaitClock = (ms) => {
  const s = Math.ceil(Math.max(0, ms || 0) / 1000);
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
};

const deviceTokenNoticeText = (trouble) => {
  if (!trouble) return '';
  const wait = trouble.waitMs > 0 ? tokenWaitClock(trouble.waitMs) : null;
  if (trouble.kind === 'refused') {
    return "This Domovoi doesn't recognise this browser any more: it no longer accepts the household "
      + 'token this browser was paired with (Domovoi was reinstalled, or someone changed the token). '
      + 'This browser has stopped sending it.'
      + (wait ? ` After the wrong tokens Domovoi wants this address to wait ${wait}; a new token is tried when that is over.` : '');
  }
  return `This Domovoi asked this address to wait ${wait || '0:00'}: something here sent too many wrong `
    + 'household tokens, often a tab or a device still holding an old one. This browser sends nothing '
    + 'until then, and tries again by itself.';
};

const DeviceTokenNotice = () => {
  const [, force] = React.useReducer((x) => x + 1, 0);
  useEffect(() => (typeof Auth !== 'undefined' && Auth.subscribe ? Auth.subscribe(force) : undefined), []);
  const trouble = (typeof Auth !== 'undefined' && Auth.deviceTrouble) ? Auth.deviceTrouble() : null;
  const counting = !!trouble && trouble.waitMs > 0;
  // The wait counts down on screen, and the notice goes when it ends.
  useEffect(() => {
    if (!counting) return undefined;
    const t = setInterval(force, 1000);
    return () => clearInterval(t);
  }, [counting]);
  if (!trouble) return null;
  return (
    <div className="device-token-notice" role="alert" data-kind={trouble.kind}>
      <StatusDot tone="warn"/>
      <span className="device-token-notice-text">{deviceTokenNoticeText(trouble)}</span>
      <span className="device-token-notice-actions">
        <Button type="button" variant="primary" icon="link" onClick={() => Auth.requestPairing()}>pair again</Button>
        <Button type="button" icon="key" onClick={() => Auth.openModal()}>sign in as admin</Button>
        {trouble.kind === 'refused' && !counting && (
          <Button type="button" variant="ghost" onClick={() => { Auth.retryRefusedDeviceToken(); }}>
            try the old token again
          </Button>
        )}
      </span>
    </div>
  );
};

/* ---- Voice match line (V049) --------------------------------------
 * How voice identification scored a satellite turn: `voice_match` on the
 * conversation lists (GET /api/satellites/{room}/conversations,
 * /api/people/{id}/conversations and /voice-matches). Admins only on the
 * server (null for anyone else), so nothing renders without it. One quiet
 * line under the turn: "voice: Alex 0.82 (next: Priya 0.61)",
 * "voice: not sure — Alex 0.79 vs Priya 0.77", "voice: too short to tell". */
const VOICE_MATCH_WORDS = {
  too_short: 'too short to tell',
  no_embedding: 'no voice to match',
  no_samples: 'nobody enrolled yet',
  timeout: 'timed out — not checked',
  denylist: 'opted out — not identified',
  error: 'couldn’t check',
};
const voiceMatchWho = (name, score) =>
  `${name || 'someone forgotten'}${typeof score === 'number' ? ` ${score.toFixed(2)}` : ''}`;
const voiceMatchText = (vm) => {
  if (!vm || !vm.outcome) return null;
  if (VOICE_MATCH_WORDS[vm.outcome]) return `voice: ${VOICE_MATCH_WORDS[vm.outcome]}`;
  const best = voiceMatchWho(vm.best_name, vm.best_score);
  const hasNext = vm.runner_up_person_id != null || vm.runner_up_name;
  const next = hasNext ? voiceMatchWho(vm.runner_up_name, vm.runner_up_score) : null;
  if (vm.outcome === 'ambiguous') return `voice: not sure — ${best}${next ? ` vs ${next}` : ''}`;
  if (vm.outcome === 'no_match') return `voice: no match — closest ${best}${next ? `, then ${next}` : ''}`;
  return `voice: ${best}${next ? ` (next: ${next})` : ''}`;
};
const VOICE_MATCH_TITLE = {
  confident: 'recognized clearly',
  match: 'recognized',
  ambiguous: 'two voices too close to tell apart — nobody was named',
  no_match: 'nobody was close enough to name',
  too_short: 'the recording was too short to match a voice',
  no_embedding: 'no voice print could be made from this recording',
  no_samples: 'nobody has a voice sample yet',
  timeout: 'voice identification ran out of time',
  denylist: 'this voice asked never to be saved',
  error: 'voice identification failed',
};
const VoiceMatchLine = ({ vm, style }) => {
  const words = voiceMatchText(vm);
  if (!words) return null;
  return (
    <div className="mono" data-voice-outcome={vm.outcome} title={VOICE_MATCH_TITLE[vm.outcome] || vm.outcome}
         style={{ fontSize: 11, color: 'var(--fg-muted)', marginTop: 4, ...style }}>
      {words}
    </div>
  );
};

/* ═══ Up next: the shared bits (V053 P3/P4) ════════════════════════════
 * Used by the player (player.jsx), the Music page's Room queue tab
 * (music.jsx) and a room's drawer (satellites.jsx). */
/* The Up next header's "why": what the mix is built from. */
const upNextBasis = (u) => {
  if (!u || !u.seed) return '';
  const list = u.seed.list && u.seed.list.name;
  if (u.mode === 'list' && list) return `shuffled from ${list}`;
  if (u.mode === 'continue' && list) return `more like ${list}`;
  if (u.seed.title) return `based on ${u.seed.title}`;
  return '';
};

/* ── A room's queue (Up next, phase P4) ─────────────────────────────────
 * The room's own MPD queue (GET /api/music/queue/{room}): each entry says
 * where it came from (`origin`: 'auto' for an Up next pick, with its
 * `reason_label` and `up_next_seq`), and the queue its room's session
 * (`session_id`, `autoplay`, `up_next`). These are the calls every room
 * queue view makes: the Music page's Room queue tab, the player's queue
 * while casting, a room's drawer. `send` is how a guest's page posts
 * (music.jsx guestSend); apiPost otherwise. */
const roomQueuePath = (room, suffix = '') => `/api/music/queue/${encodeURIComponent(room)}${suffix}`;
/* Play one entry now: the real jump (MPD playid), not a re-cast. */
const roomPlayEntry = (room, songId, send) => (send || apiPost)(
  roomQueuePath(room, '/play'), { song_id: songId, device_id: DeviceIdentity.id() });
/* The room's waiting Up next picks: auto entries after the one playing. */
const roomUpNextRows = (items) => {
  const list = items || [];
  const cur = list.findIndex((it) => it && it.playing);
  return list.map((it, i) => ({ it, i })).filter(({ it, i }) => it && it.origin === 'auto' && i > cur);
};
/* The Up next head's "why", from a room queue's `up_next`. */
const roomUpNextBasis = (q) => (q && q.up_next ? upNextBasis({ mode: q.up_next.mode, seed: q.up_next.seed }) : '');
/* The one muted line a room's Up next may show. */
const roomUpNextLine = (q, rows) => {
  if (!q || !q.session_id) return null;
  const u = q.up_next || {};
  if (!q.autoplay) {
    const name = u.seed && u.seed.list ? u.seed.list.name : null;
    return u.mode === 'list' && rows.length
      ? `autoplay is off — stops after the last song of ${name || 'this list'}`
      : 'autoplay is off — the queue stops at the end';
  }
  return rows.length ? null : 'similar songs join here when the queue is nearly over';
};

/* What saving a room's queue said: how many songs, and what was left out
 * (streams, podcasts and files the library doesn't know aren't songs a
 * playlist can hold). */
const roomSaveNote = (r, fallbackName) => {
  const n = (r && r.saved) || 0;
  const left = (r && r.skipped) || 0;
  const dup = (r && r.duplicates) || 0;
  let out = `Saved as "${(r && r.name) || fallbackName}" (${n} song${n === 1 ? '' : 's'})`;
  const why = [];
  if (left) why.push(`${left} left out: not songs from the library`);
  if (dup) why.push(`${dup} repeat${dup === 1 ? '' : 's'} saved once`);
  return why.length ? `${out}; ${why.join(', ')}.` : `${out}.`;
};

/* ── Queue rows, shared (Feature B, P5) ─────────────────────────────────
 * The player's queue (player.jsx PlayerQueueRows: the bar's floating
 * queue and the expanded player) and a room's queue (music.jsx QueueTab:
 * the Music page's Room queue, and the player's queue aimed at a room)
 * draw their rows with the same parts, so both look and work alike:
 *   * QueueGrip — drag it to reorder, or focus it and press Up / Down to
 *     move the song one place (the Lists page's pattern);
 *   * QueueSectionHead — "now playing", "next" (what somebody asked for);
 *     "up next" (the picks) has its own head with the Autoplay switch.
 * A tap on a row's title plays it now (a room: the real jump), the x
 * removes it, the "play next" arrow moves it right after the song
 * playing. */
const QueueGrip = ({ index, count, onMove, label = 'this song', disabled = false, className = '' }) => (
  <button type="button" className={`q-grip${className ? ` ${className}` : ''}`} disabled={disabled}
          title="drag to move, or press the up and down arrow keys"
          aria-label={`move ${label}: up and down arrow keys`}
          onKeyDown={(e) => {
            if (disabled || !onMove) return;
            const to = e.key === 'ArrowUp' ? index - 1 : e.key === 'ArrowDown' ? index + 1 : null;
            if (to == null) return;
            if (e.preventDefault) e.preventDefault();
            if (to < 0 || to >= count) return;
            onMove(index, to);
          }}>
    <Icon name="grip-vertical" size={13}/>
  </button>
);
const QueueSectionHead = ({ children, className = '' }) => (
  <div className={`q-sec${className ? ` ${className}` : ''}`}>{children}</div>
);

/* ── A failed add to a queue, in words a person can read (1.5.0) ────────
 * The house's own sentence (`{detail: "…"}`, `{detail: {code, message}}`,
 * `{detail: {error: {message}}}`) is said alone, with no "Couldn't add X:"
 * in front of it. One that reads like a program's error rather than a
 * sentence (an "error:" anywhere, MPD, errno, a traceback, an exception
 * name such as KeyError) is "The house couldn't play it there. Try again."
 * instead: the same rule and sentence as both phone apps (Android
 * plainHouseDetail, iPhone roomPlayErrorText). No sentence from the house
 * at all (the request never got there, or a bare status): "Couldn't add X.
 * Try again.", never a status or a body. */
const HOUSE_PLAY_FALLBACK = "The house couldn't play it there. Try again.";
const houseLooksTechnical = (text) => /error\s*:/i.test(text)
  || /\bmpd\b|\berrno\b|traceback/i.test(text)
  // Case-sensitive: "KeyError", not the plain word "error".
  || /\b[A-Za-z_][A-Za-z0-9_.$]*(?:Error|Exception)\b/.test(text);
const houseSentence = (e) => {
  const nested = e && e.detail && e.detail.detail;
  const said = (typeof nested === 'string' && nested)
    || (nested && typeof nested === 'object' && typeof nested.message === 'string' && nested.message)
    || (nested && typeof nested === 'object' && nested.error && typeof nested.error.message === 'string'
        && nested.error.message)
    || '';
  return said.trim() || null;
};
/* A refused add or subscribe, in the server's own words when it gave
 * plain ones: internet off says so; a 400/404/409/422 whose detail is a
 * plain sentence ("That address isn't a podcast feed…") says that;
 * anything else (a validation list, a technical message, a 5xx, no
 * answer) is ``fallback``. POD-07's reason never reached the person: the
 * toast said only "Subscribe failed" (2026-12-04). */
const REFUSAL_STATUSES = [400, 404, 409, 422];
const refusalText = (e, fallback) => {
  if (typeof isInternetOffError === 'function' && isInternetOffError(e)) return INTERNET_OFF_MESSAGE;
  if (!e || !REFUSAL_STATUSES.includes(e.status)) return fallback;
  const said = houseSentence(e);
  return said && !houseLooksTechnical(said) ? said : fallback;
};
const plainHouseDetail = (text) => {
  const said = String(text || '').trim();
  return !said || houseLooksTechnical(said) ? HOUSE_PLAY_FALLBACK : said;
};
const queueAddErrorText = (e, name, where = null) => {
  const said = houseSentence(e);
  if (said) return plainHouseDetail(said);
  return `Couldn't add ${name}${where ? ` to ${where}` : ''}. Try again.`;
};

/* ── "play next" / "add to queue" on a song row (P5) ────────────────────
 * One menu for every library song row: Library and search, an artist's,
 * album's or genre's songs, a playlist's songs, a room's Recently played.
 * It acts on where the music plays: this browser, or the room the player
 * casts to, and says which ("play next here", "play next in kitchen").
 * `room` aims it at one room whatever the player does (a room's own
 * drawer). `tracks` (default [track]) are library rows ({id, title, ...}).
 * `fire` is the page's toast; without one the menu says it under itself.
 *
 * No misleading controls: nothing at all when neither works (no player
 * in this page and no room to send to). A room's refusal (a guest on a
 * room that isn't playing, an admin's block) is said in words. */
let _songRowMenuSeq = 0;
const SongRowMenu = ({ track, tracks = null, room = null, fire = null, label = null, className = '' }) => {
  const p = typeof usePlayback === 'function' ? usePlayback() : null;
  const [open, setOpen] = React.useState(false);
  const [note, setNote] = React.useState('');
  const wrapRef = React.useRef(null);
  const btnRef = React.useRef(null);
  const itemRefs = React.useRef([]);
  const idRef = React.useRef(null);
  if (idRef.current == null) { _songRowMenuSeq += 1; idRef.current = `song-menu-${_songRowMenuSeq}`; }
  React.useEffect(() => {
    if (!open) return undefined;
    const onDoc = (e) => { if (wrapRef.current && !wrapRef.current.contains(e.target)) setOpen(false); };
    const onKey = (e) => {
      if (e.key !== 'Escape') return;
      e.preventDefault();
      setOpen(false);
      if (btnRef.current) btnRef.current.focus();
    };
    document.addEventListener('pointerdown', onDoc);
    document.addEventListener('keydown', onKey);
    const t = setTimeout(() => { if (itemRefs.current[0]) itemRefs.current[0].focus(); }, 0);
    return () => {
      clearTimeout(t);
      document.removeEventListener('pointerdown', onDoc);
      document.removeEventListener('keydown', onKey);
    };
  }, [open]);
  const list = (tracks || [track]).filter((t) => t && t.id != null);
  const casting = p && p.available && p.target && p.target.kind === 'room' ? p.target.roomId : null;
  const where = room || casting;                 // a room, or null: this browser
  const here = !where && !!(p && p.available);
  if (!list.length || (!where && !here)) return null;
  const name = label || (list.length === 1 ? (list[0].title || 'this song') : `${list.length} songs`);
  const say = (msg) => { if (!msg) return; if (typeof fire === 'function') fire(msg); else setNote(msg); };
  const act = async (next) => {
    setOpen(false); setNote('');
    try {
      // The room the player casts to: its queue AND the copy this browser
      // keeps of it (player.jsx playerAddTracks), as the queue's search does.
      if (p && p.available && where && where === casting && typeof playerAddTracks === 'function') {
        say(await playerAddTracks(p, list, next, name));
        return;
      }
      if (where) {
        await apiPost(roomQueuePath(where, '/add'), {
          track_ids: list.map((t) => t.id), device_id: DeviceIdentity.id(), where: next ? 'next' : 'end',
        });
        say(`${next ? 'Playing next' : 'Added'} in ${where}: ${name}`);
        return;
      }
      if (typeof playerAddTracks === 'function') say(await playerAddTracks(p, list, next, name));
    } catch (e) {
      if (typeof isAuthFailure === 'function' && isAuthFailure(e)) return;
      say(queueAddErrorText(e, name, where));
    }
  };
  const items = [
    { key: 'next', icon: 'list-start', text: where ? `play next in ${where}` : 'play next here' },
    { key: 'end', icon: 'list-plus', text: where ? `add to ${where}'s queue` : 'add to queue here' },
  ];
  const onMenuKey = (e) => {
    const els = itemRefs.current.filter(Boolean);
    const i = els.indexOf(document.activeElement);
    let to = null;
    if (e.key === 'ArrowDown') to = els[(i + 1) % els.length];
    else if (e.key === 'ArrowUp') to = els[(i - 1 + els.length) % els.length];
    else if (e.key === 'Tab') { setOpen(false); return; }
    if (to) { e.preventDefault(); to.focus(); }
  };
  return (
    <span ref={wrapRef} className={`song-menu${className ? ` ${className}` : ''}`}
          onClick={(e) => { if (e.stopPropagation) e.stopPropagation(); }}>
      <button type="button" className="btn btn-ghost btn-icon" ref={btnRef}
              title={where ? `play next or add to ${where}'s queue` : 'play next or add to the queue'}
              aria-label={`queue ${name}`} aria-haspopup="menu" aria-expanded={open}
              aria-controls={open ? idRef.current : undefined}
              onClick={() => setOpen((o) => !o)}>
        <Icon name="ellipsis" size={14}/>
      </button>
      {open && (
        <span id={idRef.current} role="menu" aria-label={`queue ${name}`} className="song-menu-pop"
              onKeyDown={onMenuKey}>
          {items.map((it, i) => (
            <button key={it.key} type="button" role="menuitem" tabIndex={-1} className="song-menu-item"
                    ref={(el) => { itemRefs.current[i] = el; }}
                    onClick={() => act(it.key === 'next')}>
              <Icon name={it.icon} size={14}/>
              {it.text}
            </button>
          ))}
        </span>
      )}
      {note && <span className="song-menu-note" role="status">{note}</span>}
    </span>
  );
};

/* expose to other Babel scripts */
Object.assign(window, {
  SAT_UPGRADE_EFFECT,
  saveRefusal,
  Icon, DomovoiGlyph, SleepingDomovoi, HeadphonesDomovoi, StatusDot, Pill, PreviewTag, PREVIEW_MEANS, RoomChip, Avatar,
  Card, Empty, Button, IconButton, InfoTip, Sidebar, Topbar, PageHeader, Stat, useToast, Tabs,
  CORE_NAV_ITEMS, NAV_GROUPS, resolveNavTree, NavGroupsStore,
  NavLayoutStore, useNavLayout, navLayoutFull, navGroupId, navLayoutEdit, buildNavItems, navItemsFor, FacesPageStore, facesPageOn, useFacesPage, CapabilitiesStore, useAiFeatures, aiFeaturesOn, AI_ONLY_ROUTES, PluginNavIcon, useDarkTheme, usePluginBadges,
  PluginPageFrame, pluginAccentStyle, ToastNotice,
  SHARED_SCREEN_HIDDEN, useSharedScreen,
  PHONE_BAR_DEFAULT, PHONE_BAR_MAX, PHONE_BAR_MIN, PhoneBarStore, usePhoneBar, phoneBarRoutes, phoneBarEdit,
  SETTINGS_TAB_ROUTES, PAGE_ROUTE_MOVES, settingsTabRoute, resolveRoute, routeParts, routePage, currentRoute,
  readRouteTab, useRouteTab, usePersistedState, tabSlug, settingsTabHref, openSettingsTab, SETUP_ROUTE, ACOUSTID_KEY_ROUTE,
  SetupCodeWhere, useHostKind, AdminResetNotice, AdminResetHistory,
  relTime, fmtDur, webHref, LoginModal, PairModal, AuthModalHost,
  FirstRun, welcomeShows, FirstRunWelcome, FirstRunAllSet, copyToClipboard,
  ConnectAsk, connectShows, ConnectPrompt,
  satCan, satBoardLabel, SAT_BOARD_LABELS,
  SAT_KIND_ICON, SAT_HEALTH_TONE, ROOM_HEALTH_TONE, ROOM_HEALTH_ICON, satelliteName, satHealthName,
  roomDrawerHref, satDrawerHref, roomForRow, roomDisplayName, roomCardName, rowIsOtherRoomsSatellite,
  SatelliteHealthIcons,
  DeleteConfirmDialog, useDeleteConfirm, askConfirm, askPrompt, TrustServerPrompt, WriteBlockedNotice,
  CaptureChip, useAdminSignedIn, adminReloadState, useAdminReloadState, AdminSignedOutNotice,
  PluginAiOffNotice,
  HeldAnnouncementNotices,
  watchHeldAnnouncements,
  TimerFireAlerts,
  CoverArt, libraryCoverUrl, coverMisses, coverVersions, creditedWith,
  coverBucket, coverUrlAtSize, coverMissKey, coverMissed,
  ContainerGuardStore, useContainerGuard, containerGuardBanner, ContainerGuardBanner,
  CONTAINER_GUARD_GUEST_TEXT,
  DeviceTokenNotice, deviceTokenNoticeText, tokenWaitClock,
  VoiceMatchLine, voiceMatchText,
  upNextBasis, roomQueuePath, roomPlayEntry, roomUpNextRows, roomUpNextBasis, roomUpNextLine, roomSaveNote,
  QueueGrip, QueueSectionHead, useQueueFollow, SongRowMenu,
});

/* The AI engine (Ollama): what GET /api/models/installed says (`kind`,
 * `ollama_version`, `ai_engine`) in words, for the card on Models and the one
 * line on About & updates. Domovoi's updates leave Ollama as it is; a newer
 * version this Domovoi has checked gets the card's button. Says nothing to a
 * server from before `ai_engine`. */
const AI_ENGINE_PHASES = {
  downloading: (v, mac) => `Getting Ollama ${v} (about ${mac ? '200 MB' : '2 GB'})… The one in use keeps answering.`,
  unpacking: () => 'Checking and unpacking the new version…',
  waiting: (v, mac) => (mac
    ? 'Waiting for a reply or a model download to finish (at most 10 minutes). If one is still going then, the update stops and you can try again.'
    : 'Waiting for a reply or a model download to finish (at most 10 minutes), then it switches.'),
  'waiting-update': () => 'Waiting for Domovoi’s own update to finish, then it switches.',
  switching: () => 'Switching over. Voice answers pause for about a minute.',
  'waiting-host': () => 'Waiting for the Mac’s own background helper to pick it up. It looks every 30 seconds and asks for no password.',
};

const aiEngineWords = (data) => {
  if (!data) return null;
  if (data.kind === 'openai') {
    return { value: 'a model server you set up (version not known)', note: null, button: null, busy: false };
  }
  const engine = data.ai_engine;
  if (!engine) return null;
  const version = data.ollama_version && data.ollama_version.version;
  const value = `Ollama ${version || '(version not known)'}`
    + (engine.remote ? ', on another computer' : '');
  const newer = `Ollama ${engine.ships}`;
  const out = { value, note: null, button: null, busy: false };
  switch (engine.installs) {
    case 'ready':
      out.note = `A newer version, ${newer}, that this Domovoi has checked is ready. `
        + (engine.on_hand ? 'It came from the offline kit, so nothing is downloaded. '
          : `About ${engine.host_side ? '200 MB' : '2 GB'} is downloaded. `)
        + 'Voice answers pause for about a minute when it switches.';
      out.button = 'Update';
      break;
    case 'installing':
      out.note = (AI_ENGINE_PHASES[engine.phase] || AI_ENGINE_PHASES.downloading)(engine.ships, engine.host_side);
      out.busy = true;
      break;
    case 'failed':
      out.note = `The update to ${newer} didn’t work. ${engine.reason || ''} You can try again.`;
      out.button = 'Try again';
      break;
    case 'needs-internet':
      out.note = `A newer version, ${newer}, has been checked, but it has to be downloaded and internet `
        + 'access is turned off. '
        + (engine.host_side ? 'Turn internet access on to update it.'
          : 'Turn internet access on to update it, or update Domovoi from an offline kit, which can bring it.');
      break;
    case 'kept':
      out.note = `This Domovoi has checked ${newer}; the newer one here is kept.`;
      break;
    case 'not-ready':
    case 'not-managed':
    case 'unknown':
      out.note = `This Domovoi has checked ${newer}. It can’t be updated from this page.`;
      break;
    default:
      break;
  }
  return out;
};

/* The Models page's card. `onRefresh` reads the installed list again. */
const AiEngineCard = ({ data, onRefresh, fire }) => {
  const admin = useAdminSignedIn();
  const [pressing, setPressing] = React.useState(false);
  // A press the server took, until it says it is at work: the run takes a
  // moment to start.
  const [started, setStarted] = React.useState(false);
  const words = aiEngineWords(data);
  const atWork = !!(words && words.busy);
  const busy = atWork || started;
  React.useEffect(() => {
    if (atWork) setStarted(false);
  }, [atWork]);
  React.useEffect(() => {
    if (!started) return undefined;
    const t = setTimeout(() => setStarted(false), 20000);
    return () => clearTimeout(t);
  }, [started]);
  React.useEffect(() => {
    if (!busy) return undefined;
    const t = setInterval(onRefresh, 3000);
    return () => clearInterval(t);
  }, [busy, onRefresh]);
  // The one it was busy with is in now.
  const wasBusy = React.useRef(false);
  const [updated, setUpdated] = React.useState(false);
  React.useEffect(() => {
    if (busy) { wasBusy.current = true; setUpdated(false); return; }
    const engine = data && data.ai_engine;
    const version = data && data.ollama_version && data.ollama_version.version;
    if (wasBusy.current && engine && !engine.installs && version) {
      wasBusy.current = false;
      setUpdated(true);
    }
  }, [busy, data]);
  if (!words) return null;
  const update = async () => {
    setPressing(true);
    try {
      const answer = await apiPost('/api/models/ai-engine/update', {});
      if (answer && answer.ok === false && !answer.in_progress) fire(answer.error);
      if (answer && (answer.ok || answer.in_progress)) setStarted(true);
      await onRefresh();
    } catch (e) {
      reportMutationFailure(fire, 'AI engine update', e);
    } finally {
      setPressing(false);
    }
  };
  return (
    <Card title="AI engine" sub="The program that runs the AI models." padded>
      <div className="ai-engine" style={{ display: 'flex', flexDirection: 'column', gap: 8, fontSize: 13 }}>
        <div className="ai-engine-version">{words.value}</div>
        {(started && !atWork) ? (
          <div className="ai-engine-note" role="status" style={{ color: 'var(--fg-muted)' }}>Starting…</div>
        ) : words.note && (
          <div className="ai-engine-note" role={words.busy ? 'status' : undefined}
               style={{ color: 'var(--fg-muted)' }}>{words.note}</div>
        )}
        {updated && <div className="ai-engine-done" role="status">Updated.</div>}
        {words.button && !started && (admin
          ? <div><Button variant="primary" icon="download" disabled={pressing} onClick={update}>
              {pressing ? 'Starting…' : words.button}
            </Button></div>
          : <div style={{ color: 'var(--fg-muted)' }}>An admin can update it.</div>)}
      </div>
    </Card>
  );
};
window.AiEngineCard = AiEngineCard;
window.aiEngineWords = aiEngineWords;
