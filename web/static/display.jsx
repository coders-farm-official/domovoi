/* Fullscreen now-playing display for VIDEO satellites (the kiosk browser
 * on a Radxa Zero 3W or similar renders this page — see
 * satellite/VIDEO_SATELLITE.md). Standalone on purpose (display.html):
 * no app shell, no service worker, no icon library — minimal RAM.
 *
 * Data path mirrors the satellites-page cards exactly:
 *   * initial GET /api/music/now-playing (retried every 5 s until it
 *     lands, so a server reboot self-heals);
 *   * refetch on `music.now_playing.changed` over /ws/state (the event
 *     deliberately carries no elapsed_sec — the refetch reads it fresh
 *     from MPD via the web backend);
 *   * a 1 s local tick extrapolates elapsed between refetches;
 *   * `_status` events from the shared stateBus drive a reconnect
 *     overlay (the bus already reconnects with backoff).
 *
 * The now-playing read is open; the room's own row (label, idle mode), the
 * live push and the transport buttons need the household token (WEB-15,
 * docs/SECURITY_PRIVACY.md "The video satellite's kiosk page"). Nobody is
 * in front of a kiosk to pair it, so it pairs itself from its URL: a
 * `device_token` parameter is stored exactly as the pair modal stores a
 * pasted token (Auth.pair, per server, in localStorage — the kiosk browser
 * keeps its own profile) and then taken back out of the address.
 *
 * A browser that already holds a token keeps it unless the URL's token
 * proves itself first: anyone can send a household browser a link to
 * display.html with `device_token=junk`, and storing that unchecked would
 * unpair it. So a DIFFERENT token is tried on one credentialed read (that
 * token alone, no cookie) and stored only if the server accepts it — which
 * still lets a kiosk whose URL carries a rotated token re-pair itself. The
 * same rule holds for a browser with nothing stored.
 *
 * The try sends the token as `?device_token=`, never as the header: the
 * server counts wrong query tokens apart, so a page that keeps opening this
 * one with junk can't make this address's own requests wait (CORE-27).
 *
 * An unpaired kiosk shows what was playing when the page loaded, with the
 * room id for a name and the clock for idle, and then does NOT update:
 * the live push refuses it, so no change ever reaches the screen, and its
 * buttons do nothing. Pair it.
 *
 * URL: /display.html?room=<room_id>[&device_token=<household token>][&theme=light]
 */

const dpParams = new URLSearchParams(window.location.search);
const DP_ROOM = (dpParams.get('room') || '').trim();
if (dpParams.get('theme') === 'light') {
  document.documentElement.dataset.theme = 'light';
}
// The server's answer to `candidate` as the household token: the status of
// one read on the device tier carrying that token ALONE, in the query
// (`credentials: 'omit'`, so the dashboard cookie cannot vouch for it), or
// 0 when there was no answer in time. The path is fixed: nothing from this
// page's address goes into it, or a link could aim the try at a URL that
// answers without judging the token.
const DP_TRY_TIMEOUT_MS = 8000;
const DP_TRY_AGAIN_MS = 30000;
const DP_TRIES = 20;
const dpTryToken = async (candidate) => {
  // Not sent to whatever else answers here: that counts as no answer.
  if (typeof _houseNeeds === 'function' && _houseNeeds(false) && !(await House.check(false))) return 0;
  const stop = new AbortController();
  const timer = setTimeout(() => stop.abort(), DP_TRY_TIMEOUT_MS);
  try {
    const r = await fetch(`${API_BASE}/api/satellites?device_token=${encodeURIComponent(candidate)}`,
      { credentials: 'omit', cache: 'no-store', signal: stop.signal });
    return r.status;
  } catch { return 0; } finally { clearTimeout(timer); }
};

// Store the URL's token, and only once the server has accepted it. No
// answer, a server error or a throttle is not a refusal: ask again for a
// while (about ten minutes), so a kiosk that boots before its server is
// ready still pairs. Resolves after the first answer.
const dpTryAndStore = (candidate, triesLeft) => dpTryToken(candidate).then((status) => {
  if (status >= 200 && status < 300) { try { Auth.pair(candidate); } catch {} return; }
  const later = status === 0 || status === 429 || status >= 500;
  if (later && triesLeft > 1) {
    setTimeout(() => dpTryAndStore(candidate, triesLeft - 1), DP_TRY_AGAIN_MS);
    return;
  }
  console.warn('the device_token in this address was not accepted');
});

// Resolves when the page may render, or null to render at once. With a
// token already stored (refused and waiting ones count) the screen starts
// with it; with nothing stored it waits for the first answer, so the first
// read and the /ws/state handshake carry the token.
const dpAdoptUrlToken = (candidate) => {
  if (!candidate || typeof Auth === 'undefined' || !Auth.pair) return null;
  let stored = null;
  try { stored = Auth.storedDeviceToken ? Auth.storedDeviceToken() : null; } catch {}
  if (stored === candidate) return null;
  const tried = dpTryAndStore(candidate, DP_TRIES);
  return stored ? null : tried;
};

// The house is asked first (House, auth.js), so the token and everything
// read is this house's; a silent server doesn't hold the screen back long.
const dpHouse = (typeof House !== 'undefined' && House.blocked())
  ? Promise.race([House.ready(), new Promise((resolve) => setTimeout(resolve, 4000))])
  : null;
let dpReady = dpHouse;
if (dpParams.has('device_token')) {
  const dpToken = (dpParams.get('device_token') || '').trim();
  try {
    dpReady = dpHouse
      ? dpHouse.then(() => dpAdoptUrlToken(dpToken)).catch(() => {})
      : dpAdoptUrlToken(dpToken);
  } catch {}
  dpParams.delete('device_token');
  try {
    const rest = dpParams.toString();
    window.history.replaceState(null, '',
      `${window.location.pathname}${rest ? `?${rest}` : ''}${window.location.hash}`);
  } catch {}
}

const dpFmtDur = (s) => {
  if (s == null || !isFinite(s)) return '0:00';
  const t = Math.max(0, Math.round(s));
  const m = Math.floor(t / 60);
  const sec = String(t % 60).padStart(2, '0');
  return `${m}:${sec}`;
};

/* The same gradient the dashboard's cards fall back to when a track has
 * no embedded art (or the source is a stream). */
const DP_GRADIENT = 'linear-gradient(135deg, oklch(0.86 0.06 75), oklch(0.62 0.14 50))';

/* The cover fills most of the screen (up to 62vh), so it asks for the
 * largest thumbnail, ?size=xl (768px long edge, a WebP) rather than the
 * original picture. This page doesn't load components.jsx; its
 * coverUrlAtSize is the dashboard's version of the same rule. */
const DpCover = ({ trackId, size }) => {
  const [failed, setFailed] = React.useState(false);
  React.useEffect(() => setFailed(false), [trackId]);
  const style = {
    width: size, height: size, borderRadius: 'var(--r-md)',
    border: '1px solid var(--border)', flexShrink: 0,
    background: DP_GRADIENT, objectFit: 'cover',
  };
  if (trackId == null || failed) return <div style={style}/>;
  return (
    <img
      src={`${API_BASE}/api/music/library/${trackId}/cover?size=xl`}
      alt=""
      style={style}
      onError={() => setFailed(true)}
    />
  );
};

/* Inline stroke icons (no icon library on this page). */
const DpIcon = ({ d, size = 26, filled = false }) => (
  <svg width={size} height={size} viewBox="0 0 24 24"
       fill={filled ? 'currentColor' : 'none'} stroke="currentColor"
       strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round">
    {d}
  </svg>
);
const dpIcons = {
  play:  <polygon points="6 3 20 12 6 21 6 3"/>,
  pause: <>{[7, 15].map(x => <rect key={x} x={x} y="4" width="3.5" height="16" rx="1"/>)}</>,
  skip:  <><polygon points="5 4 15 12 5 20 5 4"/><line x1="19" y1="5" x2="19" y2="19"/></>,
  stop:  <rect x="5" y="5" width="14" height="14" rx="2"/>,
};

const DpButton = ({ icon, onClick, disabled, primary }) => (
  <button
    onClick={onClick}
    disabled={disabled}
    style={{
      width: 64, height: 64, borderRadius: 'var(--r-full)',
      display: 'inline-flex', alignItems: 'center', justifyContent: 'center',
      font: 'inherit', cursor: 'pointer',
      background: primary ? 'var(--brand)' : 'var(--card)',
      color: primary ? 'oklch(0.2 0.02 75)' : 'var(--fg)',
      border: primary ? '1px solid transparent' : '1px solid var(--border)',
      opacity: disabled ? 0.45 : 1,
      transition: 'transform .12s ease, opacity .12s ease',
    }}
  >
    <DpIcon d={icon} filled={primary}/>
  </button>
);

const DpTransport = ({ np, busy, act }) => {
  const playing = np.state === 'play';
  return (
    <div style={{ display: 'flex', gap: 20, alignItems: 'center' }}>
      <DpButton
        primary
        icon={playing ? dpIcons.pause : dpIcons.play}
        disabled={busy}
        onClick={() => act(playing ? 'pause' : 'resume')}
      />
      <DpButton icon={dpIcons.skip} disabled={busy} onClick={() => act('skip')}/>
      <DpButton icon={dpIcons.stop} disabled={busy} onClick={() => act('stop')}/>
    </div>
  );
};

const DpProgress = ({ elapsed, duration }) => {
  const pct = duration ? Math.min(100, (elapsed / duration) * 100) : 0;
  return (
    <div style={{ display: 'flex', alignItems: 'center', gap: 14, width: '100%' }}>
      <span className="mono" style={{ fontSize: 15, color: 'var(--fg-muted)', minWidth: 52, textAlign: 'right' }}>
        {dpFmtDur(elapsed)}
      </span>
      <div style={{ flex: 1, height: 5, borderRadius: 3, background: 'var(--sunken)', overflow: 'hidden' }}>
        <div style={{ height: '100%', width: `${pct}%`, background: 'var(--brand)',
                      transition: 'width .9s linear' }}/>
      </div>
      <span className="mono" style={{ fontSize: 15, color: 'var(--fg-muted)', minWidth: 52 }}>
        {duration ? dpFmtDur(duration) : '–:––'}
      </span>
    </div>
  );
};

const DpClock = ({ dim }) => {
  const [now, setNow] = React.useState(() => new Date());
  React.useEffect(() => {
    const t = setInterval(() => setNow(new Date()), 1000);
    return () => clearInterval(t);
  }, []);
  const hh = now.getHours();
  const mm = String(now.getMinutes()).padStart(2, '0');
  const date = now.toLocaleDateString(undefined, {
    weekday: 'long', month: 'long', day: 'numeric',
  });
  return (
    <div style={{ textAlign: 'center', opacity: dim ? 0.55 : 1 }}>
      <div className="mono" style={{ fontSize: 128, fontWeight: 300, letterSpacing: '-0.02em',
                                     color: 'var(--fg)', lineHeight: 1 }}>
        {hh}:{mm}
      </div>
      <div style={{ fontSize: 22, color: 'var(--fg-muted)', marginTop: 16 }}>{date}</div>
    </div>
  );
};

const DpIdle = ({ mode, lastTrackId, roomName }) => {
  if (mode === 'blank') return <div style={{ width: '100%', height: '100%', background: 'oklch(0.08 0 0)' }}/>;
  if (mode === 'art' && lastTrackId != null) {
    return (
      <div style={{ height: '100%', display: 'flex', alignItems: 'center',
                    justifyContent: 'center', opacity: 0.5 }}>
        <DpCover trackId={lastTrackId} size="min(62vh, 62vw)"/>
      </div>
    );
  }
  return (
    <div style={{ height: '100%', display: 'flex', flexDirection: 'column', gap: 40,
                  alignItems: 'center', justifyContent: 'center' }}>
      <DpClock dim/>
      <div style={{ fontSize: 16, color: 'var(--fg-faint)' }}>{roomName}</div>
    </div>
  );
};

/* Slow ±8 px drift so static chrome never burns into the panel. */
const DpBurnInShifter = ({ children }) => {
  const [offset, setOffset] = React.useState([0, 0]);
  React.useEffect(() => {
    let i = 0;
    const spots = [[0, 0], [8, 4], [0, 8], [-8, 4], [-4, -6], [6, -8]];
    const t = setInterval(() => {
      i = (i + 1) % spots.length;
      setOffset(spots[i]);
    }, 60000);
    return () => clearInterval(t);
  }, []);
  return (
    <div style={{ height: '100%',
                  transform: `translate(${offset[0]}px, ${offset[1]}px)`,
                  transition: 'transform 2s ease' }}>
      {children}
    </div>
  );
};

const DpReconnect = ({ show }) => show ? (
  <div style={{ position: 'fixed', top: 20, left: '50%', transform: 'translateX(-50%)',
                background: 'var(--overlay, var(--card))', border: '1px solid var(--border)',
                borderRadius: 'var(--r-full)', padding: '8px 18px',
                display: 'flex', alignItems: 'center', gap: 10, zIndex: 10 }}>
    <span style={{ width: 8, height: 8, borderRadius: '50%', background: 'var(--warn)' }}/>
    <span style={{ fontSize: 13, color: 'var(--fg-muted)' }}>reconnecting</span>
  </div>
) : null;

/* Photo and video results asked for by voice in this room (1.5.0,
 * domovoi/room_media.py): GET /api/satellites/{room}/media, read again on
 * `satellites.room_media.changed`. Shown over everything until the server drops
 * them (the push says so) or `expires_in_ms` runs out here. Captions are a
 * picture model's words: text only, never markup, as "Might show: …".
 * Thumbnails go through the dashboard's own routes on the read-only media
 * cookie (withDeviceToken), as the other images on this page do. */
const dpMediaDate = (iso) => {
  if (!iso) return null;
  const d = new Date(`${String(iso).slice(0, 10)}T12:00:00`);
  if (Number.isNaN(d.getTime())) return null;
  return d.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' });
};

/* A picture not made yet (204) stays an empty box until the worker says it
 * is saved (useMediaThumb, data.js). */
const DpMediaThumb = ({ src }) => {
  const thumb = useMediaThumb(src ? withDeviceToken(`${API_BASE}${src}`) : null);
  const style = { width: '100%', aspectRatio: '4 / 3', objectFit: 'cover', display: 'block',
                  borderRadius: 'var(--r-md)', border: '1px solid var(--border)', background: 'var(--sunken)' };
  if (!src || thumb.waiting) return <div style={style}/>;
  return <img src={thumb.src} alt="" style={style} onError={thumb.onError}/>;
};

const DpMedia = ({ media }) => (
  <div className="dp-media" style={{ position: 'fixed', inset: 0, zIndex: 5, background: 'var(--canvas)',
                                     display: 'flex', flexDirection: 'column', boxSizing: 'border-box',
                                     padding: 'min(5vh, 40px) min(5vw, 48px)', gap: 20, overflow: 'hidden' }}>
    <div className="dp-media-said" style={{ fontSize: 'min(3.2vh, 24px)', color: 'var(--fg)', lineHeight: 1.4 }}>
      {String(media.said || '')}
    </div>
    <div style={{ flex: 1, minHeight: 0, display: 'grid', gap: 18, alignContent: 'start',
                  gridTemplateColumns: 'repeat(auto-fill, minmax(min(240px, 40vw), 1fr))' }}>
      {(media.items || []).map((it, i) => (
        <div key={i} className="dp-media-item" style={{ display: 'flex', flexDirection: 'column', gap: 6, minWidth: 0 }}>
          <div style={{ position: 'relative' }}>
            <DpMediaThumb src={it.thumb}/>
            {it.kind === 'video' && it.at_s != null && (
              <span className="mono dp-media-at" style={{ position: 'absolute', right: 8, bottom: 8, fontSize: 13,
                                                          padding: '2px 8px', borderRadius: 'var(--r-sm)',
                                                          background: 'var(--overlay)', color: 'var(--fg)' }}>
                {dpFmtDur(it.at_s)}
              </span>
            )}
          </div>
          {it.caption && (
            <div className="dp-media-caption" style={{ fontSize: 15, color: 'var(--fg-muted)', overflow: 'hidden',
                                                       display: '-webkit-box', WebkitLineClamp: 2, WebkitBoxOrient: 'vertical' }}>
              {`Might show: ${String(it.caption)}`}
            </div>
          )}
          {dpMediaDate(it.date) && (
            <div className="mono" style={{ fontSize: 13, color: 'var(--fg-faint)' }}>{dpMediaDate(it.date)}</div>
          )}
        </div>
      ))}
    </div>
  </div>
);

const useDpMedia = () => {
  const [media, setMedia] = React.useState(null);
  const refresh = React.useCallback(async () => {
    try {
      const r = await apiGet(`/api/satellites/${encodeURIComponent(DP_ROOM)}/media`);
      setMedia(r && r.media && Array.isArray(r.media.items) && r.media.items.length ? r.media : null);
    } catch { setMedia(null); }
  }, []);
  React.useEffect(() => { refresh(); }, [refresh]);
  useStateEvents(['satellites.room_media.changed'], () => refresh());
  useStateEvents(['_status'], (ev) => { if (ev && ev.connected) refresh(); });
  // Gone by `expires_in_ms` even if no push comes (a dropped socket).
  React.useEffect(() => {
    if (!media) return undefined;
    const ms = Math.max(1000, Math.min(Number(media.expires_in_ms) || 90000, 300000));
    const t = setTimeout(() => setMedia(null), ms);
    return () => clearTimeout(t);
  }, [media && media.id]);
  return media;
};

/* The guest Wi-Fi card, for two minutes after someone in this room said
 * "show" to the house's offer (1.6.0, domovoi/guest_wifi.py): GET
 * /api/satellites/{room}/guest-wifi, read every few seconds while the page
 * is open (it answers from the core's memory, no database read until the
 * card is up). The QR comes as rows of modules ('#' dark). */
const DP_WIFI_POLL_MS = 5000;
const DpWifiQr = ({ rows }) => {
  const n = rows.length + 8;
  const rects = [];
  rows.forEach((row, y) => {
    for (let x = 0; x < row.length; x += 1) {
      if (row[x] === '#') rects.push(<rect key={`${x}-${y}`} x={x + 4} y={y + 4} width="1.02" height="1.02"/>);
    }
  });
  return (
    <svg viewBox={`0 0 ${n} ${n}`} role="img" aria-label="QR code to join the guest Wi-Fi" shapeRendering="crispEdges"
         style={{ width: 'min(60vh, 45vw)', height: 'min(60vh, 45vw)', background: '#fff', borderRadius: 12 }}>
      <g fill="#000">{rects}</g>
    </svg>
  );
};

const DpWifi = ({ card }) => (
  <div className="dp-wifi" style={{ position: 'fixed', inset: 0, zIndex: 6, background: 'var(--canvas)',
                                    display: 'flex', alignItems: 'center', justifyContent: 'center',
                                    gap: 'min(5vw, 48px)', padding: 'min(5vh, 40px)', boxSizing: 'border-box',
                                    flexWrap: 'wrap' }}>
    {Array.isArray(card.qr) && card.qr.length > 0 && <DpWifiQr rows={card.qr}/>}
    <div style={{ display: 'flex', flexDirection: 'column', gap: 18, minWidth: 0 }}>
      <div style={{ fontSize: 'min(5vh, 40px)', fontWeight: 600 }}>Guest Wi-Fi</div>
      <div>
        <div style={{ fontSize: 'min(2.6vh, 20px)', color: 'var(--fg-muted)' }}>Network</div>
        <div style={{ fontSize: 'min(4.4vh, 36px)', fontWeight: 600, wordBreak: 'break-all' }}>{String(card.ssid || '')}</div>
      </div>
      <div>
        <div style={{ fontSize: 'min(2.6vh, 20px)', color: 'var(--fg-muted)' }}>Password</div>
        <div className="mono" style={{ fontSize: 'min(4.4vh, 36px)', fontWeight: 600, wordBreak: 'break-all' }}>
          {card.password ? String(card.password) : 'No password needed'}</div>
      </div>
      <div style={{ fontSize: 'min(2.6vh, 20px)', color: 'var(--fg-muted)' }}>Point your phone's camera at the code to join.</div>
    </div>
  </div>
);

const useDpWifi = () => {
  const [card, setCard] = React.useState(null);
  React.useEffect(() => {
    let alive = true;
    const read = async () => {
      try {
        const r = await apiGet(`/api/satellites/${encodeURIComponent(DP_ROOM)}/guest-wifi`, { quiet: true });
        if (alive) setCard(r && r.shown && r.card ? r.card : null);
      } catch { if (alive) setCard(null); }
    };
    read();
    const t = setInterval(read, DP_WIFI_POLL_MS);
    return () => { alive = false; clearInterval(t); };
  }, []);
  return card;
};

/* The step this room is cooking (1.6.0, domovoi/recipes/cooking.py), in
 * large text while someone cooks a saved recipe by voice ("let's cook
 * banana bread", then "next"): GET /api/satellites/{room}/cooking, read
 * every few seconds while the page is open (the core answers from memory).
 * The words are a saved recipe's: shown as text, never markup. */
const DP_COOK_POLL_MS = 3000;
const DpCooking = ({ step }) => (
  <div className="dp-cooking" style={{ position: 'fixed', inset: 0, zIndex: 5, background: 'var(--canvas)',
                                       display: 'flex', flexDirection: 'column', justifyContent: 'center',
                                       gap: 'min(3vh, 24px)', padding: 'min(6vh, 56px) min(6vw, 64px)',
                                       boxSizing: 'border-box' }}>
    <div style={{ fontSize: 'min(3vh, 24px)', color: 'var(--fg-muted)' }}>
      {String(step.title || '')} · Step {Number(step.step) || 1} of {Number(step.of) || 1}
      {step.section ? ` · ${String(step.section)}` : ''}
    </div>
    <div style={{ fontSize: 'min(6.5vh, 56px)', lineHeight: 1.25, fontWeight: 600, overflowWrap: 'anywhere' }}>
      {String(step.text || '')}
    </div>
    <div style={{ fontSize: 'min(2.6vh, 20px)', color: 'var(--fg-muted)' }}>
      Say "next", "repeat", "go back" or "stop cooking".
    </div>
  </div>
);

const useDpCooking = () => {
  const [step, setStep] = React.useState(null);
  React.useEffect(() => {
    let alive = true;
    const read = async () => {
      try {
        const r = await apiGet(`/api/satellites/${encodeURIComponent(DP_ROOM)}/cooking`, { quiet: true });
        if (alive) setStep(r && r.cooking && r.step ? r.step : null);
      } catch { if (alive) setStep(null); }
    };
    read();
    const t = setInterval(read, DP_COOK_POLL_MS);
    return () => { alive = false; clearInterval(t); };
  }, []);
  return step;
};

const DisplayApp = () => {
  if (!DP_ROOM) {
    return (
      <div style={{ height: '100%', display: 'flex', alignItems: 'center',
                    justifyContent: 'center', padding: 40 }}>
        <div style={{ maxWidth: 520, background: 'var(--card)', border: '1px solid var(--border)',
                      borderRadius: 'var(--r-md)', padding: 28 }}>
          <div style={{ fontSize: 18, fontWeight: 600, marginBottom: 10 }}>no room set</div>
          <div style={{ fontSize: 14, color: 'var(--fg-muted)', lineHeight: 1.6 }}>
            open this page as <span className="mono">/display.html?room=&lt;room_id&gt;&amp;device_token=&lt;household token&gt;</span> —
            a video room's kiosk launcher builds this URL from its config
            (see <span className="mono">satellite/VIDEO_SATELLITE.md</span>). Without the
            token the screen shows what was playing when it loaded and then stops
            updating (the live push refuses an unpaired screen), with no room name,
            no idle mode and buttons that do nothing.
          </div>
        </div>
      </div>
    );
  }

  const [np, setNp] = React.useState(null);          // this room's NowPlaying
  const [fetchedAt, setFetchedAt] = React.useState(0);
  const [haveData, setHaveData] = React.useState(false);
  const [wsUp, setWsUp] = React.useState(true);
  const [tickNow, setTickNow] = React.useState(() => Date.now());
  const [busy, setBusy] = React.useState(false);
  const lastTrackIdRef = React.useRef(null);
  const media = useDpMedia();
  const wifi = useDpWifi();
  const cookingStep = useDpCooking();

  // Room metadata (label + configured idle mode) — refreshed on display
  // config changes; tolerant of the room being offline (defaults apply).
  const { data: sat } = useApiObject(`/api/satellites/${encodeURIComponent(DP_ROOM)}`, {
    eventTypes: ['satellites.display.changed', 'satellites.presence.changed'],
  });
  const idleMode = sat?.display?.idle_mode || 'clock';
  const roomName = sat?.room_label || DP_ROOM;

  const refresh = React.useCallback(async () => {
    try {
      const rooms = await apiGet('/api/music/now-playing');
      const mine = (rooms || []).find((r) => r.room_id === DP_ROOM) || null;
      setNp(mine);
      setFetchedAt(Date.now());
      setHaveData(true);
      if (mine?.track_id != null) lastTrackIdRef.current = mine.track_id;
    } catch (e) {
      console.warn('now-playing fetch failed:', e);
      setHaveData(false);   // re-arms the 5 s retry loop below
    }
  }, []);

  // Initial fetch + 5 s retry until the backend answers (server reboot
  // self-heal); afterwards events drive the refetches.
  React.useEffect(() => { refresh(); }, [refresh]);
  React.useEffect(() => {
    if (haveData) return;
    const t = setInterval(refresh, 5000);
    return () => clearInterval(t);
  }, [haveData, refresh]);

  useStateEvents(['music.now_playing.changed'], () => refresh());
  useStateEvents(['_status'], (ev) => {
    setWsUp(!!ev.connected);
    if (ev.connected) refresh();
  });

  // 1 s tick — extrapolates elapsed between refetches while playing.
  React.useEffect(() => {
    const t = setInterval(() => setTickNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, []);

  const act = async (verb) => {
    setBusy(true);
    try { await apiPost(`/api/music/${verb}/${encodeURIComponent(DP_ROOM)}`); }
    catch (e) { console.warn(`${verb} failed:`, e); }
    finally { setBusy(false); }
  };

  const active = np && np.state !== 'stop' && np.song;
  const elapsed = active
    ? (np.elapsed_sec ?? 0) + (np.state === 'play' ? (tickNow - fetchedAt) / 1000 : 0)
    : 0;
  const duration = active ? (np.song.duration_sec ?? 0) : 0;

  return (
    <DpBurnInShifter>
      <DpReconnect show={!wsUp || !haveData}/>
      {media && <DpMedia media={media}/>}
      {cookingStep && <DpCooking step={cookingStep}/>}
      {wifi && <DpWifi card={wifi}/>}
      {!active ? (
        <DpIdle mode={idleMode} lastTrackId={lastTrackIdRef.current} roomName={roomName}/>
      ) : (
        <div style={{ height: '100%', display: 'flex', flexDirection: 'column',
                      padding: 'min(6vh, 48px) min(7vw, 64px)', boxSizing: 'border-box' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
            <span style={{ width: 8, height: 8, borderRadius: '50%',
                           background: np.state === 'play' ? 'var(--ok)' : 'var(--idle)' }}/>
            <span style={{ fontSize: 16, color: 'var(--fg-muted)' }}>{roomName}</span>
            {np.source && (
              <span style={{ fontSize: 12, color: 'var(--fg-faint)',
                             border: '1px solid var(--border)', borderRadius: 'var(--r-full)',
                             padding: '2px 10px' }}>{np.source}</span>
            )}
            <span style={{ flex: 1 }}/>
            <span style={{ fontSize: 14, color: 'var(--fg-faint)' }}>
              {np.state === 'play' ? 'now playing' : 'paused'}
            </span>
          </div>

          <div style={{ flex: 1, display: 'flex', alignItems: 'center',
                        gap: 'min(6vw, 56px)', minHeight: 0, paddingTop: 24 }}>
            <DpCover trackId={np.track_id} size="min(52vh, 38vw)"/>
            <div style={{ flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column', gap: 18 }}>
              <div style={{ fontSize: 'min(6vh, 44px)', fontWeight: 650, letterSpacing: '-0.015em',
                            overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                {np.song.title || np.song.file?.split('/').pop() || 'unknown'}
              </div>
              {np.song.artist && (
                <div style={{ fontSize: 'min(3.4vh, 26px)', color: 'var(--fg-muted)',
                              overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                  {np.song.artist}
                </div>
              )}
              {np.song.album && (
                <div style={{ fontSize: 'min(2.6vh, 19px)', color: 'var(--fg-faint)',
                              overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                  {np.song.album}
                </div>
              )}
            </div>
          </div>

          <div style={{ display: 'flex', flexDirection: 'column', gap: 26, paddingTop: 18 }}>
            <DpProgress elapsed={elapsed} duration={duration}/>
            <div style={{ display: 'flex', justifyContent: 'center' }}>
              <DpTransport np={np} busy={busy} act={act}/>
            </div>
          </div>
        </div>
      )}
    </DpBurnInShifter>
  );
};

const dpRender = () => ReactDOM.createRoot(document.getElementById('root')).render(<DisplayApp/>);
if (dpReady) dpReady.then(dpRender); else dpRender();
