/* Games page — the games hub's dashboard page.
 *
 * Loaded per the plugin manifest ([web].scripts), wrapped in an IIFE and
 * Babel-compiled by the dashboard shell. Exported ONLY through
 * window.DomovoiPlugins.games.
 *
 * PROFILES ARE DEVICE-ONLY. They live in this browser's localStorage and
 * travel to the server only inside the live connection's `hello`, with the
 * profile's KEY: a secret made with it that proves this device is that
 * player (tablemates see a per-table seat id, never the profile id, and the
 * key goes nowhere but the hello). The server forgets them when the player
 * leaves. One profile is loaded at a time; the most recently used one loads
 * on the next visit. Download /
 * Upload move a profile between devices as a small JSON file.
 *
 * The live connection is the core's device-tier websocket
 * (ws://<this host>:<core port>/v1/plugins/games/live; the core port is the
 * one the dashboard's own server names in its plugin manifest, 6370 only
 * when it names none). The household token goes in the handshake as the
 * domovoi.device-token-b64.<base64url> subprotocol (liveProtocols), never
 * in the URL: a URL is printed in the console when a socket fails, and
 * lands in any proxy's log (SDK 1.26).
 *
 * Games render themselves: each game plugin exports a component at
 * window.DomovoiPlugins[<plugin>].games[<game id>] taking
 * { view, act, room, me, players }.
 *
 * Core-bundle globals used: React, Card, Button, PageHeader, Empty, Pill.
 */

const GAMES_STORE = 'domovoi.games.v1';
const DEFAULT_CORE_PORT = 6370;
const PALETTE = ['#e0563b', '#e89a2c', '#d6c53a', '#4fae5b', '#2f9c9a', '#3d7fd9', '#7a5bd6', '#c955a8'];

/* ── profile pictures: cartoon faces drawn on the profile's colour ── */
const INK = '#2b2533', WH = '#ffffff', PINK = '#f4a7b9', ORNG = '#f08a3c', TAN = '#d9a066',
  BROWN = '#8a5a3b', GREY = '#b8b8c4', GREEN = '#7cc36a', YEL = '#f6cf3f', PURP = '#9b7be0';
const eyes = (y = 33, dx = 7, r = 2.8, fill = INK) => (
  <><circle cx={32 - dx} cy={y} r={r} fill={fill} /><circle cx={32 + dx} cy={y} r={r} fill={fill} /></>
);
const ICONS = {
  cat: () => <g><path d="M15 27 L19 10 L29 21 Z M49 27 L45 10 L35 21 Z" fill={WH} /><path d="M18 24 L20 15 L25 21 Z M46 24 L44 15 L39 21 Z" fill={PINK} />
    <circle cx="32" cy="36" r="17" fill={WH} />{eyes(34)}<path d="M29.5 39.5 h5 l-2.5 3 z" fill={PINK} />
    <path d="M22 41 h-9 M22 44 l-8 2 M42 41 h9 M42 44 l8 2" stroke={INK} strokeWidth="1.2" strokeLinecap="round" /></g>,
  fox: () => <g><path d="M13 14 L27 22 L19 32 Z M51 14 L37 22 L45 32 Z" fill={ORNG} /><path d="M14 22 Q32 6 50 22 L41 46 Q32 54 23 46 Z" fill={ORNG} />
    <path d="M20 33 Q26 46 32 47 Q38 46 44 33 Q38 40 32 40 Q26 40 20 33 Z" fill={WH} />{eyes(30, 8, 2.6)}<circle cx="32" cy="45" r="2.6" fill={INK} /></g>,
  owl: () => <g><path d="M16 16 L22 24 L18 26 Z M48 16 L42 24 L46 26 Z" fill={BROWN} /><ellipse cx="32" cy="36" rx="18" ry="19" fill={BROWN} />
    <circle cx="24" cy="31" r="7.5" fill={WH} /><circle cx="40" cy="31" r="7.5" fill={WH} />{eyes(31, 8, 3.4)}<path d="M29 38 h6 l-3 5 z" fill={ORNG} />
    <path d="M22 46 q4 3 8 0 M34 46 q4 3 8 0" stroke={TAN} strokeWidth="1.6" fill="none" /></g>,
  bear: () => <g><circle cx="17" cy="18" r="7" fill={BROWN} /><circle cx="47" cy="18" r="7" fill={BROWN} /><circle cx="17" cy="18" r="3.4" fill={TAN} /><circle cx="47" cy="18" r="3.4" fill={TAN} />
    <circle cx="32" cy="34" r="18" fill={BROWN} /><ellipse cx="32" cy="41" rx="8" ry="6.5" fill={TAN} />{eyes(31, 7, 2.6)}<ellipse cx="32" cy="38.5" rx="3.2" ry="2.3" fill={INK} />
    <path d="M32 41 v2.5 M29 44 q3 2 6 0" stroke={INK} strokeWidth="1.2" fill="none" strokeLinecap="round" /></g>,
  frog: () => <g><circle cx="21" cy="20" r="8" fill={GREEN} /><circle cx="43" cy="20" r="8" fill={GREEN} /><circle cx="21" cy="20" r="4.5" fill={WH} /><circle cx="43" cy="20" r="4.5" fill={WH} />
    <circle cx="21" cy="20.5" r="2.4" fill={INK} /><circle cx="43" cy="20.5" r="2.4" fill={INK} /><ellipse cx="32" cy="37" rx="20" ry="15" fill={GREEN} />
    <path d="M20 38 Q32 48 44 38" stroke={INK} strokeWidth="2" fill="none" strokeLinecap="round" /><circle cx="22" cy="42" r="2.4" fill={PINK} /><circle cx="42" cy="42" r="2.4" fill={PINK} /></g>,
  bunny: () => <g><ellipse cx="24" cy="15" rx="5" ry="13" fill={WH} /><ellipse cx="40" cy="15" rx="5" ry="13" fill={WH} /><ellipse cx="24" cy="16" rx="2.4" ry="9" fill={PINK} /><ellipse cx="40" cy="16" rx="2.4" ry="9" fill={PINK} />
    <circle cx="32" cy="38" r="15" fill={WH} />{eyes(36, 6, 2.5)}<ellipse cx="32" cy="41" rx="2.4" ry="1.8" fill={PINK} />
    <path d="M32 43 v2 M29 46 h6" stroke={INK} strokeWidth="1.1" strokeLinecap="round" /></g>,
  penguin: () => <g><ellipse cx="32" cy="34" rx="19" ry="20" fill={INK} /><circle cx="25.5" cy="33" r="8" fill={WH} /><circle cx="38.5" cy="33" r="8" fill={WH} />
    <ellipse cx="32" cy="42" rx="11" ry="9" fill={WH} />{eyes(32, 6, 2.6)}<path d="M28 38 h8 l-4 4 z" fill={ORNG} /></g>,
  panda: () => <g><circle cx="17" cy="18" r="7" fill={INK} /><circle cx="47" cy="18" r="7" fill={INK} /><circle cx="32" cy="35" r="18" fill={WH} />
    <ellipse cx="24.5" cy="33" rx="5" ry="6.5" fill={INK} transform="rotate(-20 24.5 33)" /><ellipse cx="39.5" cy="33" rx="5" ry="6.5" fill={INK} transform="rotate(20 39.5 33)" />
    {eyes(32, 7.5, 1.6, WH)}<ellipse cx="32" cy="40" rx="3" ry="2.2" fill={INK} /><path d="M29 44 q3 2 6 0" stroke={INK} strokeWidth="1.2" fill="none" /></g>,
  mouse: () => <g><circle cx="16" cy="22" r="10" fill={GREY} /><circle cx="48" cy="22" r="10" fill={GREY} /><circle cx="16" cy="22" r="5.5" fill={PINK} /><circle cx="48" cy="22" r="5.5" fill={PINK} />
    <ellipse cx="32" cy="38" rx="15" ry="14" fill={GREY} />{eyes(35, 6, 2.4)}<circle cx="32" cy="42" r="2.4" fill={PINK} />
    <path d="M24 43 h-9 M24 45 l-8 3 M40 43 h9 M40 45 l8 3" stroke={INK} strokeWidth="1" strokeLinecap="round" /></g>,
  dog: () => <g><ellipse cx="15" cy="30" rx="6" ry="13" fill={BROWN} transform="rotate(15 15 30)" /><ellipse cx="49" cy="30" rx="6" ry="13" fill={BROWN} transform="rotate(-15 49 30)" />
    <circle cx="32" cy="33" r="16" fill={TAN} /><ellipse cx="32" cy="41" rx="8" ry="6" fill={WH} />{eyes(30, 6, 2.5)}<ellipse cx="32" cy="38" rx="3.2" ry="2.4" fill={INK} />
    <path d="M30 44 q2 5 4 0 z" fill={PINK} /></g>,
  robot: () => <g><path d="M32 8 v7" stroke={INK} strokeWidth="2" /><circle cx="32" cy="8" r="3" fill={ORNG} /><rect x="14" y="16" width="36" height="32" rx="8" fill={GREY} />
    <rect x="19" y="23" width="26" height="12" rx="5" fill={INK} /><circle cx="26" cy="29" r="2.8" fill="#7fe0ff" /><circle cx="38" cy="29" r="2.8" fill="#7fe0ff" />
    <path d="M24 41 h16" stroke={INK} strokeWidth="2" strokeDasharray="3 2" /><rect x="10" y="26" width="4" height="10" rx="2" fill={INK} /><rect x="50" y="26" width="4" height="10" rx="2" fill={INK} /></g>,
  ghost: () => <g><path d="M15 50 V30 Q15 13 32 13 Q49 13 49 30 V50 l-5.5 -5 l-5.5 5 l-5.5 -5 l-5.5 5 l-5.5 -5 z" fill={WH} />{eyes(29, 7, 3)}
    <ellipse cx="32" cy="38" rx="3" ry="3.6" fill={INK} /><circle cx="22" cy="35" r="2.4" fill={PINK} /><circle cx="42" cy="35" r="2.4" fill={PINK} /></g>,
  octopus: () => <g><path d="M18 44 q-6 6 -2 9 M26 46 q-2 8 2 9 M38 46 q2 8 -2 9 M46 44 q6 6 2 9" stroke={PURP} strokeWidth="5" fill="none" strokeLinecap="round" />
    <ellipse cx="32" cy="31" rx="17" ry="17" fill={PURP} />{eyes(31, 7, 3, WH)}{eyes(31.5, 7, 1.6)}<path d="M28 39 q4 3 8 0" stroke={INK} strokeWidth="1.6" fill="none" strokeLinecap="round" /></g>,
  bee: () => <g><ellipse cx="22" cy="20" rx="8" ry="6" fill={WH} opacity=".85" transform="rotate(-25 22 20)" /><ellipse cx="42" cy="20" rx="8" ry="6" fill={WH} opacity=".85" transform="rotate(25 42 20)" />
    <circle cx="32" cy="36" r="16" fill={YEL} /><path d="M17 33 h30 M17 41 h30" stroke={INK} strokeWidth="4" /><circle cx="32" cy="36" r="16" fill="none" stroke={INK} strokeWidth="1.2" />
    <path d="M27 18 q-3 -6 -7 -6 M37 18 q3 -6 7 -6" stroke={INK} strokeWidth="1.5" fill="none" />{eyes(28, 6, 2.2)}</g>,
  dragon: () => <g><path d="M19 20 L14 9 L25 16 Z M45 20 L50 9 L39 16 Z" fill={YEL} /><path d="M14 26 Q32 10 50 26 Q54 44 32 50 Q10 44 14 26 Z" fill={GREEN} />
    <ellipse cx="32" cy="42" rx="11" ry="6" fill="#a6db8f" />{eyes(30, 8, 2.8)}<circle cx="28" cy="42" r="1.4" fill={INK} /><circle cx="36" cy="42" r="1.4" fill={INK} /></g>,
  star: () => <g><path d="M32 9 l6.6 13.6 15 2.1 -10.9 10.5 2.6 14.9 -13.3 -7.1 -13.3 7.1 2.6 -14.9 -10.9 -10.5 15 -2.1 z" fill={YEL} stroke={ORNG} strokeWidth="1.5" strokeLinejoin="round" />
    {eyes(31, 5, 2.2)}<path d="M28.5 36 q3.5 3 7 0" stroke={INK} strokeWidth="1.5" fill="none" strokeLinecap="round" /></g>,
};
const ICON_IDS = Object.keys(ICONS);
/* A key the object itself holds: never one it inherits ("constructor",
 * "__proto__", "toString"). Every lookup by a string a player, a friend
 * house or a stored file chose goes through it (security F). */
const own = (obj, key) => (obj != null && typeof key === 'string'
  && Object.prototype.hasOwnProperty.call(obj, key) ? obj[key] : undefined);
const iconOf = (p) => {
  const draw = own(ICONS, p && p.icon);
  return typeof draw === 'function' ? draw : null;
};

/* ── device-only profile storage ─────────────────────────────────── */
const loadStore = () => {
  try {
    const s = JSON.parse(window.localStorage.getItem(GAMES_STORE) || 'null');
    if (s && typeof s === 'object' && s.profiles) {
      const profiles = {}; let added = false;
      Object.keys(s.profiles).forEach((id) => {
        profiles[id] = withKey(s.profiles[id]);
        added = added || profiles[id] !== s.profiles[id];
      });
      const out = { ...s, profiles };
      if (added) saveStore(out);          // the same key every time from now on
      return out;
    }
  } catch (_) { /* private window, blocked storage: start empty */ }
  return { current: null, profiles: {} };
};
const saveStore = (s) => {
  try { window.localStorage.setItem(GAMES_STORE, JSON.stringify(s)); } catch (_) { /* not kept */ }
};
// The player id and its secret key come from the browser's secure random
// source only: a key made any other way could be guessed, so without one
// no profile is made (every supported browser has it).
const randomHex = (n) => {
  if (!(window.crypto && window.crypto.getRandomValues)) {
    throw new Error("This browser can't make a safe player key.");
  }
  const a = new Uint8Array(n);
  window.crypto.getRandomValues(a);
  return Array.from(a, (b) => b.toString(16).padStart(2, '0')).join('');
};
const newId = () => 'p-' + randomHex(12);
const newKey = () => 'k-' + randomHex(24);
const KEY_OK = /^[A-Za-z0-9_-]{16,128}$/;
/* Every profile carries a key; one made before keys existed gets one now. */
const withKey = (p) => (p && !KEY_OK.test(p.key || '') ? { ...p, key: newKey() } : p);
const newProfile = (name) => ({
  id: newId(), key: newKey(), name: name || 'Player', color: PALETTE[Math.floor(Math.random() * PALETTE.length)],
  icon: ICON_IDS[Math.floor(Math.random() * ICON_IDS.length)], character: null, version: 1,
});
const validProfile = (p) => p && typeof p === 'object' && /^[A-Za-z0-9_-]{8,64}$/.test(p.id || '')
  && !own(Object.prototype, p.id) && p.id !== '__proto__'
  && typeof p.name === 'string' && p.name.trim();

function useProfiles() {
  const [store, setStore] = React.useState(loadStore);
  const update = (fn) => setStore((s) => { const n = fn({ ...s, profiles: { ...s.profiles } }); saveStore(n); return n; });
  const current = (store.current && own(store.profiles, store.current)) || null;
  return {
    current,
    all: Object.values(store.profiles),
    use: (id) => update((s) => ({ ...s, current: id })),
    save: (p) => update((s) => { s.profiles[p.id] = withKey(p); s.current = p.id; return s; }),
    // The server says another device holds this profile's id: keep the
    // profile, give it a fresh id and key.
    reissue: (id) => update((s) => {
      const old = s.profiles[id];
      if (!old) return s;
      const p = { ...old, id: newId(), key: newKey() };
      delete s.profiles[id];
      s.profiles[p.id] = p;
      if (s.current === id) s.current = p.id;
      return s;
    }),
    remove: (id) => update((s) => { delete s.profiles[id]; if (s.current === id) s.current = null; return s; }),
  };
}

const downloadProfile = (p) => {
  const blob = new Blob([JSON.stringify({ kind: 'domovoi-games-profile', profile: p }, null, 2)], { type: 'application/json' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = `${p.name.replace(/[^A-Za-z0-9_-]+/g, '_') || 'profile'}.domovoi-profile.json`;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
};

/* ── the live connection ─────────────────────────────────────────── */
const deviceToken = () => {
  try { return (typeof Auth !== 'undefined' && Auth.deviceToken && Auth.deviceToken()) || null; } catch (_) { return null; }
};
/* The core's socket lives on the SERVER the dashboard is talking to: the
 * one picked in the server switcher (data.js's API_BASE, a dashboard
 * address like http://192.168.1.20:6369), else the box that served this
 * page. The port is the one that server's plugin manifest names
 * (core_port: the household token goes to the core and nothing else), 6370
 * only when it names none (an older dashboard). */
const corePort = () => {
  let m = null;
  try { m = window.DomovoiPluginManifest; } catch (_) { m = null; }
  const p = m && m.core_port;
  return Number.isInteger(p) && p > 0 && p < 65536 ? p : DEFAULT_CORE_PORT;
};
const coreHost = () => {
  let base = '';
  try { base = (typeof API_BASE !== 'undefined' && API_BASE) || ''; } catch (_) { base = ''; }
  try {
    const u = new URL(base || window.location.origin);
    return { secure: u.protocol === 'https:', host: u.hostname };
  } catch (_) {
    return { secure: window.location.protocol === 'https:', host: window.location.hostname };
  }
};
const liveUrl = () => {
  const { secure, host } = coreHost();
  const h = host.includes(':') && !host.startsWith('[') ? `[${host}]` : host;   // an IPv6 literal
  return `${secure ? 'wss' : 'ws'}://${h}:${corePort()}/v1/plugins/games/live`;
};
/* The token as the subprotocol the core reads (only the base64url form:
 * it is a legal subprotocol whatever the token holds, so the constructor
 * can't throw with the token in its message). */
const liveProtocols = (token) => {
  if (!token) return [];
  const bytes = new TextEncoder().encode(token);
  let bin = '';
  bytes.forEach((b) => { bin += String.fromCharCode(b); });
  const b64 = btoa(bin).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  return [`domovoi.device-token-b64.${b64}`];
};

/* The hub sends each big picture once per connection and then
 * {"$pic": id} in its place (hub.Hub._out): keep what arrived, fill the
 * references back in before a game sees its view. */
const PICS_KEEP = 128;
function fillPictures(cache, pics, view) {
  if (pics && typeof pics === 'object') {
    Object.keys(pics).forEach((id) => {
      if (typeof pics[id] === 'string') { cache.delete(id); cache.set(id, pics[id]); }
    });
  }
  const used = new Set();
  const fill = (v, depth) => {
    if (depth > 12 || v === null || typeof v !== 'object') return v;
    if (Array.isArray(v)) return v.map((x) => fill(x, depth + 1));
    const keys = Object.keys(v);
    if (keys.length === 1 && keys[0] === '$pic' && typeof v.$pic === 'string') {
      used.add(v.$pic);
      const url = cache.get(v.$pic);
      if (url !== undefined) { cache.delete(v.$pic); cache.set(v.$pic, url); }
      return url || '';
    }
    const out = {};
    keys.forEach((k) => { out[k] = fill(v[k], depth + 1); });
    return out;
  };
  const filled = fill(view, 0);
  // Trim only after filling, and never a picture this view shows.
  for (const id of Array.from(cache.keys())) {
    if (cache.size <= PICS_KEEP) break;
    if (!used.has(id)) cache.delete(id);
  }
  return filled;
}

function useHub(profile, onTaken) {
  const [state, setState] = React.useState({ status: 'idle', games: [], rooms: [], room: null, view: null, error: null });
  const wsRef = React.useRef(null);
  const picsRef = React.useRef(new Map());     // pictures this page was sent, by id
  const token = deviceToken();

  React.useEffect(() => {
    if (!profile) return undefined;
    let closed = false; let retry = 0; let timer = null;
    const open = () => {
      setState((s) => ({ ...s, status: 'connecting' }));
      const ws = new WebSocket(liveUrl(), liveProtocols(token));
      let opened = false;
      wsRef.current = ws;
      ws.onopen = () => {
        retry = 0; opened = true;
        const { key, ...pub } = profile;
        ws.send(JSON.stringify({ t: 'hello', profile: pub, key }));
      };
      ws.onmessage = (ev) => {
        let m; try { m = JSON.parse(ev.data); } catch (_) { return; }
        if (m.t === 'view') m = { ...m, view: fillPictures(picsRef.current, m.pics, m.view) };
        if (m.t === 'error' && m.code === 'profile_taken' && onTaken) { onTaken(profile.id); return; }
        setState((s) => {
          switch (m.t) {
            case 'welcome': return { ...s, status: 'online', you: m.you, games: m.games, rooms: m.rooms, error: null,
                                     online: !!m.online, invites: m.invites || [], tables: m.tables || [] };
            case 'tables': return { ...s, tables: m.tables };
            case 'invites': return { ...s, invites: m.invites };
            case 'friends': return { ...s, friends: m.friends };
            case 'invited': return { ...s, notice: 'Invite sent — it reaches their house in a moment.' };
            case 'joining': return { ...s, notice: "Joining your friend's table…" };
            case 'notice': return { ...s, notice: m.message };
            case 'deal_check': return m.ok ? { ...s, notice: m.message } : { ...s, error: m.message };
            case 'games': return { ...s, games: m.games };
            case 'rooms': return { ...s, rooms: m.rooms };
            case 'room': return { ...s, room: m.room, view: m.room.state === 'lobby' ? null : s.view };
            case 'view': return { ...s, view: m.view };
            case 'left': return { ...s, room: null, view: null, notice: null };
            case 'error': return { ...s, error: m.message };
            default: return s;
          }
        });
      };
      ws.onclose = (ev) => {
        if (closed) return;
        // A refused handshake reaches the browser as 1006, the same as a
        // server that is down — so "never opened" covers both.
        const refused = !opened || ev.code === 1008;
        setState((s) => ({ ...s, status: refused ? 'refused' : 'offline' }));
        retry = Math.min(retry + 1, 6);
        timer = setTimeout(open, refused ? 5000 : 500 * 2 ** retry);
      };
    };
    open();
    return () => { closed = true; clearTimeout(timer); if (wsRef.current) wsRef.current.close(); };
  }, [profile && profile.id, profile && profile.key, profile && profile.name, profile && profile.color, token]);

  const send = React.useCallback((msg) => {
    const ws = wsRef.current;
    if (ws && ws.readyState === 1) ws.send(JSON.stringify(msg));
  }, []);
  return { ...state, token, send, clearError: () => setState((s) => ({ ...s, error: null, notice: null })) };
}

/* ── small pieces ─────────────────────────────────────────────────── */
const portraitOf = (p) => {
  const src = p && p.character && p.character.portrait;
  return typeof src === 'string' && /^data:image\/(jpeg|png|webp);base64,/.test(src) ? src : null;
};
const Avatar = ({ p, size = 32 }) => (!portraitOf(p) && iconOf(p)) ? (
  <svg viewBox="0 0 64 64" width={size} height={size} aria-hidden="true"
       style={{ flex: 'none', borderRadius: '50%', opacity: p.connected === false ? 0.45 : 1 }}>
    <circle cx="32" cy="32" r="32" fill={p.color || '#888'} />
    {iconOf(p)()}
  </svg>
) : portraitOf(p) ? (
  <img src={portraitOf(p)} alt="" width={size} height={size}
       style={{ width: size, height: size, borderRadius: '50%', objectFit: 'cover', flex: 'none',
                border: `2px solid ${p.color || '#888'}`, opacity: p.connected === false ? 0.45 : 1 }} />
) : (
  <span style={{
    width: size, height: size, borderRadius: '50%', background: p.color || '#888', color: '#fff',
    display: 'inline-flex', alignItems: 'center', justifyContent: 'center', fontWeight: 600,
    fontSize: Math.round(size * 0.42), flex: 'none', opacity: p.connected === false ? 0.45 : 1,
  }} aria-hidden="true">{(p.name || '?').trim().charAt(0).toUpperCase()}</span>
);

const Row = ({ children, style }) => (
  <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', ...style }}>{children}</div>
);

/* ── Unity builds, started in the page ─────────────────────────────
 * The dashboard forbids framing, so a Unity WebGL build runs on a canvas
 * right here. A build directory holds Unity's Build/ folder and a
 * build.json written by the Domovoi build menu:
 *   {name, loader, data, framework, code, version}  (paths relative to it)
 * The build calls window.DomovoiUnity.emit(msg) (its jslib); the page
 * answers with instance.SendMessage(objectName, method, json). One build
 * runs at a time. */
const unityScripts = {};
const loadScript = (src) => unityScripts[src] || (unityScripts[src] = new Promise((resolve, reject) => {
  const el = document.createElement('script');
  el.src = src; el.onload = resolve; el.onerror = () => { delete unityScripts[src]; reject(new Error(`could not load ${src}`)); };
  document.head.appendChild(el);
}));
const buildInfo = {};
const fetchBuild = (base) => buildInfo[base] || (buildInfo[base] = fetch(`${base}/build.json`, { cache: 'no-store' })
  .then((r) => (r.ok ? r.json() : null)).catch(() => null));

let unityCanvasSeq = 0;
function UnityHost({ base, onMessage, onInstance, aspect = '16 / 10' }) {
  const canvasRef = React.useRef(null);
  // Unity 2022.3's WebGL runtime binds its input to "#" + canvas.id: an
  // empty id is "'#' is not a valid selector" and the build never runs.
  const canvasId = React.useMemo(() => `domovoi-unity-${++unityCanvasSeq}`, []);
  const handler = React.useRef(onMessage);
  handler.current = onMessage;
  const [progress, setProgress] = React.useState(0);
  const [error, setError] = React.useState(null);
  React.useEffect(() => {
    let instance = null; let cancelled = false; let quitting = false;
    // Unity's shutdown frame can throw after Quit() (Android Chrome:
    // "reading 'deleteFramebuffer'"), and its loader turns an unhandled
    // error into a blocking alert(). Swallow errors only while quitting.
    const errorHandler = (message) => {
      const q = quitting || !!(instance && instance.Module && instance.Module.shouldQuit);
      if (q) console.warn('Unity error while quitting, ignored:', message);
      return q;
    };
    const emit = (msg) => handler.current && handler.current(msg, instance);
    window.DomovoiUnity = { emit };
    fetchBuild(base).then((b) => {
      if (!b) throw new Error('no build here');
      return loadScript(`${base}/${b.loader}`).then(() => window.createUnityInstance(canvasRef.current, {
        dataUrl: `${base}/${b.data}`, frameworkUrl: `${base}/${b.framework}`, codeUrl: `${base}/${b.code}`,
        streamingAssetsUrl: `${base}/StreamingAssets`, companyName: 'Domovoi', productName: b.name, productVersion: b.version || '1',
        errorHandler,
      }, (p) => !cancelled && setProgress(p)));
    }).then((inst) => {
      if (cancelled) { quitting = true; inst.Quit().catch(() => {}); return; }
      instance = inst;
      onInstance && onInstance(inst);
    }).catch((e) => !cancelled && setError(String(e.message || e)));
    return () => {
      cancelled = true;
      if (window.DomovoiUnity && window.DomovoiUnity.emit === emit) delete window.DomovoiUnity;
      if (instance) { quitting = true; instance.Quit().catch(() => {}); }
    };
  }, [base]);
  return (
    <div style={{ position: 'relative', width: '100%', aspectRatio: aspect, background: '#000', borderRadius: 10, overflow: 'hidden' }}>
      <canvas ref={canvasRef} id={canvasId} tabIndex={-1} style={{ width: '100%', height: '100%', display: 'block' }} />
      {(progress < 1 || error) && (
        <div style={{ position: 'absolute', inset: 0, display: 'grid', placeItems: 'center', color: '#fff', fontSize: 13 }}>
          {error ? `could not start: ${error}` : `loading ${Math.round(progress * 100)}%`}
        </div>
      )}
    </div>
  );
}

/* Character creators: game plugins register them as
 * window.DomovoiPlugins[<slug>].creators = [{ id, label, base }] (only when
 * their build is installed). A creator build emits
 * {type:'domovoi.creator.ready', object} and
 * {type:'domovoi.creator.save', character}; the page sends the profile's
 * current character to its OnLoad. What it saves becomes the profile's
 * `character` — still only on this device. */
function useCreators() {
  const [list, setList] = React.useState([]);
  React.useEffect(() => {
    const scan = () => setList(Object.values(window.DomovoiPlugins || {})
      .flatMap((p) => (p && Array.isArray(p.creators) ? p.creators : []))
      .filter((c) => c && c.id && c.base));
    scan();
    window.addEventListener('domovoi-games-creators', scan);
    return () => window.removeEventListener('domovoi-games-creators', scan);
  }, []);
  return list;
}

function CreatorModal({ creator, character, onSave, onClose }) {
  const onMessage = (msg, instance) => {
    if (!msg || typeof msg !== 'object') return;
    if (msg.type === 'domovoi.creator.ready' && instance) {
      instance.SendMessage(msg.object || 'DomovoiCreator', 'OnLoad', JSON.stringify(character || {}));
    } else if (msg.type === 'domovoi.creator.save' && msg.character && typeof msg.character === 'object') {
      onSave(msg.character);
    }
  };
  // The build may say "ready" before the instance promise resolves: replay it.
  const pendingReady = React.useRef(null);
  return (
    <div role="dialog" aria-label={creator.label}
         style={{ position: 'fixed', inset: 0, background: 'rgba(0,0,0,0.6)', zIndex: 1000, display: 'grid', placeItems: 'center', padding: 16 }}>
      <div style={{ width: 'min(1100px, 100%)', background: 'var(--card)', borderRadius: 12, overflow: 'hidden', display: 'grid' }}>
        <Row style={{ justifyContent: 'space-between', padding: '8px 12px' }}>
          <b>{creator.label}</b><Button onClick={onClose}>close</Button>
        </Row>
        <UnityHost base={creator.base}
                   onMessage={(msg, inst) => { if (msg && msg.type === 'domovoi.creator.ready' && !inst) pendingReady.current = msg; else onMessage(msg, inst); }}
                   onInstance={(inst) => { if (pendingReady.current) { onMessage(pendingReady.current, inst); pendingReady.current = null; } }} />
      </div>
    </div>
  );
}

/* ── back to where the person came from ──────────────────────────────
 * A page that sends someone here to make a profile can say where to come
 * back to: #household-games?return=<its route, encodeURIComponent'd>
 * (e.g. #household-games?return=ranch). Saving the profile then goes
 * straight back there. Without one, the route the person was on inside
 * the dashboard before Play (remembered from the shell's hash changes
 * since this script loaded) is offered as a "back to …" button once the
 * profile is saved. Only a dashboard route is ever followed: a hash, so
 * it can't leave the dashboard. */
const PLAY_ROUTE = 'household-games';
const RETURN_ROUTE_OK = /^[A-Za-z0-9_-]+(\/[A-Za-z0-9_.~-]+)*$/;
const cleanReturn = (raw) => {
  let r = String(raw || '').trim();
  if (r.charAt(0) === '#') r = r.slice(1);
  if (!RETURN_ROUTE_OK.test(r) || r.length > 200) return null;
  return r.split('/')[0].toLowerCase() === PLAY_ROUTE ? null : r;
};
const routeOf = (url) => {
  try { return String(new URL(url).hash || '').replace(/^#/, ''); } catch (_) { return ''; }
};
const askedReturn = () => {
  const m = /[?&]return=([^&]*)/.exec(routeOf(window.location.href));
  if (!m) return null;
  try { return cleanReturn(decodeURIComponent(m[1])); } catch (_) { return null; }
};
let cameFrom = null;
try {
  window.addEventListener('hashchange', (e) => {
    const to = routeOf(e.newURL).split(/[/?]/)[0].toLowerCase();
    const from = cleanReturn(routeOf(e.oldURL).split('?')[0]);
    if (to === PLAY_ROUTE && from) cameFrom = from;
  });
} catch (_) { /* no window events: no back button */ }
/* What a route is called in the nav: a plugin page's nav label, else its
 * first segment ("settings" → "Settings"). */
const routeLabel = (route) => {
  const first = String(route).split('/')[0].toLowerCase();
  let m = null;
  try { m = window.DomovoiPluginManifest; } catch (_) { m = null; }
  for (const pl of (m && m.plugins) || []) {
    for (const pg of pl.pages || []) {
      if (pg.route === first && pg.nav_label) return pg.nav_label;
    }
  }
  return first.charAt(0).toUpperCase() + first.slice(1).replace(/[-_]+/g, ' ');
};

function ProfileEditor({ profiles, onDone }) {
  const cur = profiles.current;
  const [draft, setDraft] = React.useState(cur || newProfile(''));
  const fileRef = React.useRef(null);
  const [msg, setMsg] = React.useState(null);
  const creators = useCreators();
  const [creating, setCreating] = React.useState(null);
  const save = () => {
    const name = draft.name.trim().slice(0, 24);
    if (!name) { setMsg('Give your profile a name.'); return; }
    profiles.save({ ...draft, name });
    onDone && onDone();
  };
  const upload = async (e) => {
    const f = e.target.files && e.target.files[0];
    e.target.value = '';
    if (!f) return;
    try {
      const data = JSON.parse(await f.text());
      const p = data && data.kind === 'domovoi-games-profile' ? data.profile : null;
      if (!validProfile(p)) throw new Error('bad');
      profiles.save(p);
      setDraft(p);
      setMsg(`Loaded ${p.name}.`);
      onDone && onDone();
    } catch (_) { setMsg('That file is not a games profile.'); }
  };
  return (
    <Card title="your profile" sub="kept on this device only — download it to use it on another one" padded>
      {/* one column that may shrink below its contents: nothing here sets the card's width */}
      <div style={{ display: 'grid', gap: 12, gridTemplateColumns: 'minmax(0, 1fr)', minWidth: 0 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10, minWidth: 0 }}>
          <Avatar p={draft} size={56} />
          <input className="cal-inp" value={draft.name} maxLength={24} placeholder="Name"
                 aria-label="profile name" onChange={(e) => setDraft({ ...draft, name: e.target.value })}
                 style={{ flex: '1 1 0', minWidth: 0, width: '100%', boxSizing: 'border-box' }} />
        </div>
        <div style={{ fontSize: 12, color: 'var(--fg-muted)' }}>your picture</div>
        <div role="radiogroup" aria-label="picture"
             style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(48px, 1fr))', gap: 8,
                      width: '100%', maxWidth: 520, minWidth: 0, boxSizing: 'border-box' }}>
          {ICON_IDS.map((id) => (
            <button key={id} type="button" role="radio" aria-checked={draft.icon === id} aria-label={id}
                    onClick={() => setDraft({ ...draft, icon: id })}
                    style={{ padding: 2, borderRadius: 12, minWidth: 0, width: '100%', aspectRatio: '1 / 1', cursor: 'pointer', background: 'transparent', display: 'grid', placeItems: 'center',
                             border: draft.icon === id ? '3px solid var(--brand)' : '2px solid transparent',
                             transform: draft.icon === id ? 'scale(1.08)' : 'none', transition: 'transform 120ms' }}>
              <Avatar p={{ ...draft, icon: id, character: null }} size={40} />
            </button>
          ))}
        </div>
        <div style={{ fontSize: 12, color: 'var(--fg-muted)' }}>your colour</div>
        <Row aria-label="colour">
          {PALETTE.map((c) => (
            <button key={c} type="button" aria-label={`colour ${c}`} onClick={() => setDraft({ ...draft, color: c })}
                    style={{ width: 28, height: 28, borderRadius: '50%', background: c, cursor: 'pointer',
                             border: draft.color === c ? '3px solid var(--fg)' : '2px solid var(--border)' }} />
          ))}
        </Row>
        <Row>
          <Button variant="primary" onClick={save}>save</Button>
          {cur && <Button onClick={() => downloadProfile(cur)}>download</Button>}
          <Button onClick={() => fileRef.current && fileRef.current.click()}>upload</Button>
          <Button onClick={() => setDraft(newProfile(''))}>new profile</Button>
          {creators.map((c) => <Button key={c.id} onClick={() => setCreating(c)}>{c.label}</Button>)}
          <input ref={fileRef} type="file" accept=".json,application/json" hidden onChange={upload} />
        </Row>
        {profiles.all.length > 1 && (
          <Row>
            <span style={{ color: 'var(--fg-muted)', fontSize: 12 }}>on this device:</span>
            {profiles.all.map((p) => (
              <Button key={p.id} variant={cur && cur.id === p.id ? 'primary' : 'secondary'}
                      onClick={() => { profiles.use(p.id); setDraft(p); onDone && onDone(); }}>{p.name}</Button>
            ))}
          </Row>
        )}
        {msg && <div style={{ color: 'var(--fg-muted)', fontSize: 12 }}>{msg}</div>}
      </div>
      {creating && (
        <CreatorModal creator={creating} character={draft.character}
                      onClose={() => setCreating(null)}
                      onSave={(character) => {
                        const name = draft.name.trim().slice(0, 24) || 'Player';
                        const next = { ...draft, name, character: { ...(draft.character || {}), ...character } };
                        setDraft(next);
                        profiles.save(next);
                        setCreating(null);
                        setMsg('Character saved to this profile.');
                      }} />
      )}
    </Card>
  );
}

/* ── Play Online: invites from friend houses ─────────────────────── */
function Invites({ hub }) {
  const invites = hub.invites || [];
  return (
    <Card title="play with friend houses" sub="tables friend houses have invited you to" padded>
      {invites.length === 0 ? (
        <div style={{ color: 'var(--fg-muted)', fontSize: 12 }}>
          no invites right now — to play with a friend house, start a table and invite them from it
        </div>
      ) : invites.map((iv) => (
        <Row key={iv.house + iv.invite} style={{ justifyContent: 'space-between', padding: '6px 0' }}>
          <span><b>{iv.host_name}</b> at {iv.house_name} · {iv.game_name}{iv.mode === 'mail' ? ' by mail' : ''} · {iv.seats} seat{iv.seats === 1 ? '' : 's'} open</span>
          <Row>
            <Button variant="primary" onClick={() => hub.send({ t: 'accept_invite', house: iv.house, invite: iv.invite })}>join</Button>
            <Button onClick={() => hub.send({ t: 'decline_invite', house: iv.house, invite: iv.invite })}>no thanks</Button>
          </Row>
        </Row>
      ))}
    </Card>
  );
}

/* Inviting a friend house to the table you host. friends() lists only
 * friends an admin turned "Apps with this friend" on for; each row says
 * plainly why it can't be invited when it can't. */
function InviteFriends({ hub, room }) {
  React.useEffect(() => { hub.send({ t: 'friends' }); }, [room.code]);
  const friends = hub.friends;
  // A friend house's seat says which house (its id is a seat id, R7-KINFIELD-4;
  // an older hub sent "<house>|<id>").
  const houseOf = (p) => p.house || (String(p.id).includes('|') ? String(p.id).split('|')[0] : null);
  const seated = new Set(room.players.map(houseOf).filter(Boolean));
  const why = (f) => {
    if (!f.has_plugin) return "hasn't turned games on for your house yet";
    if (room.game.max_friend_houses != null && !seated.has(f.house) && seated.size >= room.game.max_friend_houses)
      return `${room.game.name} plays with one friend house at a time`;
    if (f.checking) return 'checking which games they have…';
    if (!f.games[room.game.id]) return `can't play ${room.game.name} with you (a different version, or not installed)`;
    return null;
  };
  return (
    <div style={{ marginTop: 12, display: 'grid', gap: 6 }}>
      <div style={{ fontSize: 12, color: 'var(--fg-muted)' }}>invite a friend house</div>
      {friends == null ? <div style={{ fontSize: 12 }}>looking…</div>
        : friends.length === 0 ? (
          <div style={{ fontSize: 12, color: 'var(--fg-muted)' }}>
            no friend houses to play with — an admin turns on "Apps with this friend" (and allows Games) on the Friend Houses page, and your friend's house does the same
          </div>
        ) : friends.map((f) => {
          const no = why(f);
          return (
            <Row key={f.house} style={{ justifyContent: 'space-between' }}>
              <span style={{ fontSize: 13 }}>
                <span aria-hidden="true" style={{ display: 'inline-block', width: 8, height: 8, borderRadius: '50%', marginRight: 6,
                      background: f.online ? 'var(--ok)' : 'var(--idle)' }} />
                {f.name}{f.online ? '' : ' · away'}
                {no && <span style={{ color: 'var(--fg-muted)', fontSize: 12 }}> · {no}</span>}
              </span>
              <Button disabled={!!no} onClick={() => hub.send({ t: 'invite', house: f.house })}>invite</Button>
            </Row>
          );
        })}
    </div>
  );
}

/* By-mail tables: moves over hours or days, kept across restarts. The
 * player comes and goes; "your move" floats to the top. */
function YourTables({ hub }) {
  const tables = [...(hub.tables || [])].sort((a, b) => (b.your_move ? 1 : 0) - (a.your_move ? 1 : 0));
  if (tables.length === 0) return null;
  return (
    <Card title="your tables" sub="games by mail — take your turn whenever you like (two days per move)" padded>
      {tables.map((t) => (
        <Row key={t.where} style={{ justifyContent: 'space-between', padding: '6px 0' }}>
          <span>
            <b>{t.game}</b>{t.with ? <> at {t.with}</> : null} · {t.players.join(', ')}
            <span style={{ color: t.your_move ? 'var(--brand)' : 'var(--fg-muted)', fontSize: 12 }}>
              {' · '}{t.your_move ? 'your move' : t.state === 'finished' ? 'finished' : t.state === 'lobby' ? 'waiting to start' : 'waiting for others'}
            </span>
          </span>
          <Button variant={t.your_move ? 'primary' : undefined} onClick={() => hub.send({ t: 'open', where: t.where })}>open</Button>
        </Row>
      ))}
    </Card>
  );
}

function Lobby({ hub }) {
  const [code, setCode] = React.useState('');
  const open = hub.rooms.filter((r) => r.state === 'lobby');
  return (
    <div style={{ display: 'grid', gap: 16 }}>
      <Card title="start a game" padded>
        {hub.games.length === 0 ? (
          <Empty title="no games installed" sub="install a game plugin (cards, …) to play" />
        ) : (
          <div style={{ display: 'grid', gap: 8 }}>
            {hub.games.map((g) => (
              <Row key={g.id} style={{ justifyContent: 'space-between', borderBottom: '1px solid var(--border-soft)', paddingBottom: 8 }}>
                <div style={{ minWidth: 0 }}>
                  <div style={{ fontWeight: 600 }}>{g.name}</div>
                  <div style={{ color: 'var(--fg-muted)', fontSize: 12 }}>
                    {g.description} · {g.min_players === g.max_players ? g.min_players : `${g.min_players}–${g.max_players}`} players
                  </div>
                </div>
                <Row>
                  <Button variant="primary" onClick={() => hub.send({ t: 'create', game: g.id })}>play now</Button>
                  {hub.online && g.by_mail && (
                    <Button title="a table that keeps going over days — for friend houses that can't all play at once"
                            onClick={() => hub.send({ t: 'create', game: g.id, mode: 'mail' })}>play by mail</Button>
                  )}
                </Row>
              </Row>
            ))}
          </div>
        )}
      </Card>
      <YourTables hub={hub} />
      {hub.online && <Invites hub={hub} />}
      <Card title="join a room" padded>
        <Row style={{ marginBottom: 12 }}>
          <input className="cal-inp" value={code} maxLength={4} placeholder="CODE" aria-label="room code"
                 onChange={(e) => setCode(e.target.value.toUpperCase())} style={{ width: 96, letterSpacing: 2, fontFamily: 'var(--ff-mono, monospace)' }} />
          <Button onClick={() => code && hub.send({ t: 'join', code })}>join</Button>
        </Row>
        {open.length === 0 ? <div style={{ color: 'var(--fg-muted)', fontSize: 12 }}>no open rooms right now</div> : open.map((r) => (
          <Row key={r.code} style={{ justifyContent: 'space-between', padding: '6px 0' }}>
            <span><b style={{ fontFamily: 'var(--ff-mono, monospace)' }}>{r.code}</b> · {r.game_name} · {r.host} · {r.players}/{r.max_players}</span>
            <Button onClick={() => hub.send({ t: 'join', code: r.code })}>join</Button>
          </Row>
        ))}
      </Card>
    </div>
  );
}

/* One game's page failing (a bug, or a view it can't draw) shows a small
 * note in its place instead of taking the whole Play page down. */
class GameBoundary extends React.Component {
  constructor(props) { super(props); this.state = { failed: false }; }
  static getDerivedStateFromError() { return { failed: true }; }
  componentDidCatch(err) { try { console.error('games: a game page failed', err); } catch (_) { /* nothing */ } }
  componentDidUpdate(prev) { if (prev.resetKey !== this.props.resetKey && this.state.failed) this.setState({ failed: false }); }
  render() {
    if (this.state.failed) {
      return <Card padded><Row style={{ justifyContent: 'space-between' }}>
        <div style={{ color: 'var(--fg-muted)' }}>{this.props.what || "This game couldn't be shown."}</div>
        <Button onClick={() => this.setState({ failed: false })}>try again</Button>
      </Row></Card>;
    }
    return this.props.children;
  }
}

function RoomView({ hub }) {
  const { room, view, you } = hub;
  const me = room.me || you;          // at a friend's table the host names us its own way
  const isHost = room.host === me;
  const byMail = room.mode === 'mail';
  const g = room.game;
  const Game = (((window.DomovoiPlugins || {})[g.plugin] || {}).games || {})[g.id];
  const act = React.useCallback((payload) => hub.send({ t: 'act', ...payload }), [hub.send]);
  return (
    <div style={{ display: 'grid', gap: 16 }}>
      <Card padded>
        <Row style={{ justifyContent: 'space-between' }}>
          <div>
            <div style={{ fontWeight: 600 }}>{g.name}</div>
            <div style={{ color: 'var(--fg-muted)', fontSize: 12 }}>
              {room.remote
                ? <>at {room.host_house || 'a friend house'} · {room.state}</>
                : <>room <b style={{ fontFamily: 'var(--ff-mono, monospace)', letterSpacing: 2 }}>{room.code}</b> · {room.state}</>}
              {byMail ? ' · by mail' : ''}
            </div>
          </div>
          <Row>
            {isHost && room.state === 'lobby' && <Button variant="primary" onClick={() => hub.send({ t: 'start' })}
              disabled={room.players.length < g.min_players}>start</Button>}
            {isHost && room.state === 'finished' && <Button variant="primary" onClick={() => hub.send({ t: 'rematch' })}>play again</Button>}
            {byMail && <Button onClick={() => hub.send({ t: 'back' })}>back to tables</Button>}
            <Button onClick={() => {
              if (!byMail || room.state !== 'playing' || window.confirm('Resign from this table? A computer player takes your seat for the rest of the game.'))
                hub.send({ t: 'leave' });
            }}>{byMail && room.state === 'playing' ? 'resign' : 'leave'}</Button>
          </Row>
        </Row>
        <Row style={{ marginTop: 12 }}>
          {room.players.map((p) => (
            <Row key={p.id} style={{ gap: 6 }}>
              <Avatar p={p} size={24} />
              <span style={{ fontSize: 13 }}>{p.name}{p.id === room.host ? ' · host' : ''}{p.connected ? '' : ' · away'}</span>
            </Row>
          ))}
        </Row>
        {room.state === 'lobby' && (g.options || []).length > 0 && (
          <Row style={{ marginTop: 12 }}>
            {g.options.map((o) => (
              <label key={o.key} style={{ fontSize: 12, color: 'var(--fg-muted)' }}>
                {o.label}{' '}
                <select className="cal-inp" disabled={!isHost} value={String(own(room.options, o.key))}
                        onChange={(e) => {
                          const v = o.choices.find((c) => String(c) === e.target.value);
                          hub.send({ t: 'options', options: { ...room.options, [o.key]: v } });
                        }}>
                  {o.choices.map((c) => <option key={String(c)} value={String(c)}>{String(c)}</option>)}
                </select>
              </label>
            ))}
          </Row>
        )}
        {isHost && !room.remote && room.state === 'lobby' && hub.online && g.online && <InviteFriends hub={hub} room={room} />}
        {room.state === 'lobby' && room.players.length < g.min_players && (
          <div style={{ marginTop: 12, color: 'var(--fg-muted)', fontSize: 12 }}>
            waiting for players — share the code {room.code}
          </div>
        )}
      </Card>
      {view && (Game
        ? <GameBoundary resetKey={`${room.where || room.code}:${g.id}`}>
            <Game view={view} act={act} room={room} me={me} players={room.players} />
          </GameBoundary>
        : <Card title="game" padded><pre style={{ whiteSpace: 'pre-wrap', fontSize: 11 }}>{JSON.stringify(view, null, 2)}</pre></Card>)}
    </div>
  );
}

function GamesPage() {
  const profiles = useProfiles();
  const [editing, setEditing] = React.useState(!profiles.current);
  // Where to go back to once a profile is made (see cleanReturn above):
  // read when the page opens, so the address can change under it.
  // Only for the person's FIRST profile here: editing one later stays on Play.
  const [sentFrom] = React.useState(askedReturn);
  const [firstProfile, setFirstProfile] = React.useState(!profiles.current);
  const [backTo, setBackTo] = React.useState(null);
  const profileSaved = () => {
    setEditing(false);
    if (!firstProfile) return;
    setFirstProfile(false);
    if (sentFrom) { window.location.hash = '#' + sentFrom; return; }
    if (cameFrom) setBackTo(cameFrom);
  };
  // The hub says another device holds this profile (its id is bound to
  // that device's key): stop connecting and ask, never start over silently.
  const [taken, setTaken] = React.useState(null);
  const heldHere = !!(taken && profiles.current && taken === profiles.current.id);
  const hub = useHub(editing || heldHere ? null : profiles.current, setTaken);

  React.useEffect(() => {
    if (!hub.error && !hub.notice) return undefined;
    const t = setTimeout(hub.clearError, 5000);
    return () => clearTimeout(t);
  }, [hub.error, hub.notice]);

  const cur = profiles.current;
  return (
    <div className="page" style={{ maxWidth: 960 }}>
      <PageHeader title="Play" sub={cur && !editing ? `playing as ${cur.name}` : 'make a profile to play'}
        actions={cur && !editing ? <Button onClick={() => setEditing(true)}>profile</Button> : null} />
      {backTo && !editing && (
        <div role="status" style={{ margin: '0 0 12px', padding: '8px 12px', borderRadius: 8, background: 'var(--brand-soft)',
             fontSize: 13, display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap', justifyContent: 'space-between' }}>
          <span>Profile saved. Pick a game below, or go back.</span>
          <span style={{ display: 'flex', gap: 8 }}>
            <Button icon="arrow-left" onClick={() => { const to = backTo; setBackTo(null); window.location.hash = '#' + to; }}>
              back to {routeLabel(backTo)}
            </Button>
            <Button onClick={() => setBackTo(null)}>stay</Button>
          </span>
        </div>
      )}
      {hub.notice && !hub.error && (
        <div role="status" style={{ margin: '0 0 12px', padding: '8px 12px', borderRadius: 8,
             background: 'var(--brand-soft)', fontSize: 13 }}>{hub.notice}</div>
      )}
      {hub.error && (
        <div role="alert" style={{ margin: '0 0 12px', padding: '8px 12px', borderRadius: 8,
             background: 'var(--err-soft)', color: 'var(--err-ink)', fontSize: 13 }}>{hub.error}</div>
      )}
      {heldHere && !editing ? (
        <div role="alert" style={{ padding: '14px 16px', borderRadius: 10, background: 'var(--bg-elev)',
             border: '1px solid var(--border)', fontSize: 14, display: 'grid', gap: 10 }}>
          <div style={{ fontWeight: 600 }}>{cur.name} is playing on another device</div>
          <div>To play as the same player here, open Play on that device, choose profile, download it, then upload
            it here. Or start fresh on this device: you keep the name and look, but not your seats at tables.</div>
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
            <Button onClick={() => setTaken(null)}>try again</Button>
            <Button onClick={() => { profiles.reissue(taken); setTaken(null); }}>start fresh here</Button>
          </div>
        </div>
      ) : editing || !cur ? (
        <ProfileEditor profiles={profiles} onDone={profileSaved} />
      ) : hub.status === 'refused' ? (
        <Empty title="can't reach the games server"
               sub={hub.token ? 'the core service may be down, or it did not accept this browser\'s household token (pair it again in Settings) — retrying'
                              : 'this browser is not paired: pair it with the household token (Settings) to join games — retrying'} />
      ) : hub.status !== 'online' ? (
        <Empty title="connecting…" sub="the games server runs on the core service" />
      ) : hub.room ? (
        // One bad player (or a friend house's odd room) can't blank the page.
        <GameBoundary resetKey={hub.room.where || hub.room.code} what="This table couldn't be shown.">
          <RoomView hub={hub} />
        </GameBoundary>
      ) : (
        <Lobby hub={hub} />
      )}
    </div>
  );
}

/* Shared helpers for game plugins' renderers (cards, draw, …). */
const GameKit = { Avatar, Row, PALETTE, ICONS, ICON_IDS, iconOf, UnityHost, fetchBuild };

window.DomovoiPlugins = window.DomovoiPlugins || {};
window.DomovoiPlugins.games = window.DomovoiPlugins.games || {};
window.DomovoiPlugins.games.pages = Object.assign({}, window.DomovoiPlugins.games.pages, { GamesPage });
window.DomovoiPlugins.games.kit = GameKit;
