/* Satellites — per-room Pi grid + drill-in detail drawer + broadcast composer.
 * Since 2026-10-11 a Settings tab (Settings → Rooms, SatellitesPanel);
 * the old #satellites opens that tab (components.jsx settingsTabRoute).
 *
 * Data sources:
 *   * GET /api/satellites                                     — grid roster
 *   * GET /api/satellites/{room}/sessions                     — drawer · sessions tab
 *   * GET /api/satellites/{room}/conversations                — drawer · conversations tab (paired devices only)
 *   * GET /api/satellites/{room}/notes                        — drawer · notes tab (paired devices only)
 *   * GET /api/satellites/{room}/timers                       — drawer · timers tab
 *   * GET /api/timers/fires?room_id={room}                    — drawer · timers tab · "recently fired here"
 *   * PUT /api/satellites/{room}/timer-announcements          — drawer · overview · "Only reminders for this device"
 *   * GET /api/satellites/{room}/recently-played              — drawer · recently-played tab
 *   * POST /api/music/add-by-url|query                        — drawer · recently-played "+ add" (generic acquisition)
 *   * POST /api/satellites/{room}/volume                      — drawer · overview · volume slider (master output)
 *   * POST /api/satellites/{room}/restart                     — drawer · overview · Restart satellite
 *   * POST /api/satellites/{room}/upgrade                     — drawer · overview · Upgrade satellite (code sync + self-restart)
 *   * POST /api/satellites/{room}/pairing/reset               — drawer · overview · Reset pairing (admin-gated, V002 WS auth)
 *   * POST /api/satellites/{room}/voice                       — drawer · overview · the room's voice (admin; a Pi confirms aloud)
 *   * GET  /api/config/version                                — domovoi git SHA → "needs upgrade" comparison
 *   * POST /api/satellites/{room}/dropin/start                — drawer · overview · Drop in (→ target_room)
 *   * POST /api/satellites/{room}/dropin/end                  — drawer · overview · Hang up
 *   * GET  /api/satellites/{room}/config                      — drawer · settings tab (load)
 *   * PATCH /api/satellites/{room}/config                     — drawer · settings tab (save → Pi rewrites config.toml + restarts)
 *   * GET/POST /api/satellites/{room}/mic_dsp[/mark]           — drawer · settings tab · XVF3800 mic presets (admin, declared mic_dsp only)
 *   * GET  /api/satellites/{room}/logs                        — drawer · logs tab (lazy: fetched only when the tab is opened)
 *   * /ws/state · `satellites.presence.changed`               — refresh roster
 *   * /ws/state · `satellites.wifi.changed`                   — refresh roster
 *   * /ws/state · `satellites.dropins.changed`                — refresh roster (live drop-in pairings)
 *
 * Note: the backend's Session shape has `person_id`, not `person_name`,
 * so we don't try to render a person label in the row — the People page
 * is the right surface for that linkage. Same for ConversationTurn.
 */

/* ---- helpers ---------------------------------------------- */
// Wi-Fi, by SIGNAL since 2026-10-12: the received signal at the satellite
// (dBm) is what says whether its link is good. At or above -60 dBm good,
// -60 to -70 fair, below -70 weak (a 2.4 GHz link wants about -67 for
// steady real-time audio). Same bands as the voice answer
// (domovoi/handlers/wifi.py SIGNAL_GOOD_DBM / SIGNAL_FAIR_DBM).
const WIFI_SIGNAL_GOOD_DBM = -60;
const WIFI_SIGNAL_FAIR_DBM = -70;
const wifiSignalTone = (dbm) => dbm == null ? 'idle' : dbm >= WIFI_SIGNAL_GOOD_DBM ? 'ok' : dbm >= WIFI_SIGNAL_FAIR_DBM ? 'warn' : 'err';
const wifiSignalWord = (dbm) => ({ ok: 'good', warn: 'fair', err: 'weak', idle: '' }[wifiSignalTone(dbm)]);
// The rate is `iw`'s LAST frame, and an idle link's last frame is a beacon
// at 1 Mbit/s: by itself it is never a verdict. It colours only a
// satellite too old to report a signal, exactly as before.
const wifiRateTone = (rx) => rx == null ? 'idle' : rx < 5 ? 'err' : rx < 15 ? 'warn' : 'ok';
// The tone of a link: given the room's `wifi` object, by signal when it has
// one (and red while the radio hosts the setup hotspot), else by rate. A
// bare number is a rate (the older call form, kept for window.wifiTone).
const wifiTone = (w) => {
  if (w != null && typeof w === 'object') {
    if (w.mode === 'ap') return 'err';
    if (w.signal_dbm != null) return wifiSignalTone(w.signal_dbm);
    return wifiRateTone(w.rx_mbits);
  }
  return wifiRateTone(w);
};
// What the link reads as, main + secondary: "-52 dBm" + "72 Mbit/s" for a
// satellite that reports a signal, the rate alone for one that does not.
const wifiLinkText = (w) => {
  if (!w) return { main: '—', sub: null };
  if (w.mode === 'ap') return { main: 'setup hotspot', sub: 'not on the house Wi-Fi' };
  const rate = w.rx_mbits != null ? `${w.rx_mbits.toFixed(0)} Mbit/s` : null;
  if (w.signal_dbm != null) return { main: `${Math.round(w.signal_dbm)} dBm`, sub: rate };
  return { main: rate || '—', sub: null };
};
const wifiColor = (tone) => ({ ok: 'var(--ok)', warn: 'var(--warn)', err: 'var(--err)', idle: 'var(--fg-faint)' }[tone]);

const fmtRemaining = (sec) => {
  if (sec == null) return '—';
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = Math.floor(sec % 60);
  if (h > 0) return `${h}h ${m}m`;
  if (m > 0) return `${m}m ${s.toString().padStart(2,'0')}s`;
  return `${s}s`;
};

const remainingFromExpiresAt = (iso) => {
  if (!iso) return null;
  const ms = new Date(iso) - new Date();
  return Math.max(0, Math.round(ms / 1000));
};

/* When a room was last heard from: its newest health sample, paired hello
 * or MPD row time (the server's last_seen_at), else the MPD row's own time
 * from a server before 2026-10-15. last_connected_at alone is NOT that:
 * it changes only when the room's MPD row is (re)allocated, which is how
 * every card of a frozen core read "offline · 19d ago" (incident 2026-10-14). */
const satLastSeen = (s) => s.last_seen_at || s.last_connected_at || null;

/* ---- A phone room's battery (V040, domovoi/room_battery.py) ---------
 * `s.battery` = {percent, charging, on_power, reported_at, low,
 * probably_out} on a phone room once it has reported; null on every other
 * room (a Pi has no battery, a laptop's stays in its Health section). Kept
 * after the room goes offline: the card shows the last level, muted. */
const satRoomBatteryIcon = (b) => (b.charging ? 'battery-charging'
  : b.percent == null ? 'battery'
  : b.percent <= 20 ? 'battery-low'
  : b.percent <= 60 ? 'battery-medium' : 'battery-full');
const satRoomBatteryTone = (b, online) => (!online ? 'idle'
  : (b.charging || b.on_power) ? 'ok'
  : b.percent != null && b.percent <= 10 ? 'err'
  : b.percent != null && b.percent <= 20 ? 'warn' : 'idle');
const satRoomBatteryWords = (b) => {
  const pct = b.percent == null ? '—' : `${Math.round(b.percent)}%`;
  return b.charging ? `${pct} · charging` : b.on_power ? `${pct} · on the charger` : pct;
};
/* How a toast or a question names a satellite's room: the room's own
 * name, else the device's name, else its id (HOME-01's rule; the
 * satellite board read "ft-kitchen is offline", 2026-12-04). */
const satSaid = (s) => (s && ((s.room_label || '').trim() || (s.name || '').trim())) || (s ? String(s.room_id) : '');

const SatRoomBattery = ({ s, online }) => {
  const b = s && s.battery;
  if (!b) return null;
  const tone = satRoomBatteryTone(b, online);
  const color = tone === 'idle' ? 'var(--fg-muted)' : `var(--${tone}-ink, var(--${tone}))`;
  const title = online
    ? (b.charging ? 'battery · charging' : b.on_power ? 'battery · on its charger' : 'battery · not on its charger')
    : 'battery · the last level it reported';
  return (
    <span className="sat-battery" data-tone={tone} title={title}
          style={{ display: 'inline-flex', alignItems: 'center', gap: 4, color, whiteSpace: 'nowrap' }}>
      <Icon name={satRoomBatteryIcon(b)} size={13}/>
      <span className="mono" style={{ fontSize: 12 }}>{satRoomBatteryWords(b)}</span>
    </span>
  );
};

/* ---- Satellite card --------------------------------------- */
/* `coreDown`: the server's core isn't answering (/api/health), so nothing
 * here is live: no room can connect, and "offline" would say the
 * satellite is the problem. The card says "can't connect" and when the
 * room was last heard from instead. */
/* Which word the room wakes on (GET /api/satellites `wakes_on`), by name
 * only: its sensitivity is a separate setting (Settings tab). Display only,
 * in the room drawer's details above the voice (owner 2026-11-15: not on the
 * room card, not in the drawer header).
 * `source` says where the name came from; the tooltip says it in words. */
const SAT_WAKES_ON_WHY = {
  device: 'the wake word this room device reported loading',
  assigned: 'the household’s wake word, given to this room; it hasn’t reported its word itself yet',
  chosen: 'the word pushed to this room; it hasn’t reported its word itself yet',
  pending: 'this room is waiting for this word’s model to reach the server; it wakes on its first word until then',
  unknown: 'this room’s software doesn’t say which word it wakes on; upgrading it does',
};
const SatWakeWord = ({ s }) => {
  const w = s && s.wakes_on;
  if (!w || !w.text) return null;
  const known = w.source !== 'unknown';
  return (
    <div className="mono" title={SAT_WAKES_ON_WHY[w.source] || undefined}
         style={{ color: known ? 'var(--fg)' : 'var(--fg-faint)' }}>
      {known ? `“${w.text}”` : w.text}
    </div>
  );
};

/* A room's wake words (1.4.0, V063; domovoi/wake_default.py). Most rooms
 * have one, and that is all this shows until an admin, with the room
 * online, opens "Add another wake word": up to 5, main word first, as many
 * as the room's device can run (`wakes_on.limit`; a Pi Zero 2 W runs 3,
 * older room software 1). No add button where none can be added: the
 * reason shows instead. Reorder and remove are staged; Save sends the list
 * (PUT /api/wake-words/room) and the room restarts to load it. */
const WAKE_EXTRA_NOTE = 'Each extra word makes accidental wake-ups a little more likely.';
const wakeAddBlocked = (w, count, offered) => {
  if (count >= w.max_words) return `A room can have up to ${w.max_words} wake words.`;
  if (count >= w.limit) {
    return w.device_max
      ? `This room’s device can run ${w.limit} wake word${w.limit === 1 ? '' : 's'}.`
      : 'This room’s software runs one wake word. Upgrading it lets it run more.';
  }
  if (offered === 0) return 'No other wake words are on this server yet.';
  return null;
};
const RoomWakeWords = ({ s, fire, refresh }) => {
  const admin = useAdminSignedIn();
  const w = (s && s.wakes_on) || null;
  const listed = (w && Array.isArray(w.words)) ? w.words : [];
  const editable = !!(admin && w && s.status === 'online' && satCan(s, 'wake_models')
                      && w.source !== 'unknown' && listed.length > 0);
  const { data: st } = useApiObject(editable ? '/api/wake-words/default' : null,
    { quiet: true, refetchOnAuth: true });
  const [draft, setDraft] = React.useState(null);
  const [adding, setAdding] = React.useState(false);
  const [pick, setPick] = React.useState('');
  const [busy, setBusy] = React.useState(false);
  if (!w || !w.text) return null;
  if (!editable) return <SatWakeWord s={s}/>;

  const saved = listed.map(x => x.slug);
  const words = draft || saved;
  const names = {};
  for (const o of (st && st.options) || []) names[o.slug] = o.name;
  for (const x of listed) names[x.slug] = names[x.slug] || x.name;
  const nameOf = (slug) => names[slug] || slug;
  const notRunning = new Set(listed.filter(x => !x.running).map(x => x.slug));
  const offered = ((st && st.options) || []).filter(o => o.available && !words.includes(o.slug));
  const blocked = st ? wakeAddBlocked(w, words.length, offered.length) : null;
  const changed = words.join('|') !== saved.join('|');
  const tooMany = words.length > w.limit;

  const move = (i, by) => {
    const next = words.slice();
    const [x] = next.splice(i, 1);
    next.splice(i + by, 0, x);
    setDraft(next);
  };
  const remove = (i) => setDraft(words.filter((_, j) => j !== i));
  const add = () => {
    if (!pick) return;
    setDraft([...words, pick]);
    setPick(''); setAdding(false);
  };
  const save = async () => {
    setBusy(true);
    try {
      await apiPut('/api/wake-words/room', { room_id: s.room_id, slugs: words });
      fire(words.length === 1
        ? `${satSaid(s)} now wakes on “${nameOf(words[0])}”: it restarts to load it`
        : `${satSaid(s)} now wakes on ${words.map(x => `“${nameOf(x)}”`).join(', ')}: it restarts to load them`);
      setDraft(null);
      if (refresh) refresh();
    } catch (e) {
      reportMutationFailure(fire, 'change the wake words', e);
    } finally { setBusy(false); }
  };
  const small = { fontSize: 11.5, color: 'var(--fg-muted)', lineHeight: 1.5 };
  const iconBtn = { padding: '0 6px', height: 24, minWidth: 0 };
  return (
    <div className="room-wake-words" style={{ display: 'flex', flexDirection: 'column', gap: 6, minWidth: 0 }}>
      {words.length === 1 && !adding ? (
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
          <SatWakeWord s={s}/>
        </div>
      ) : (
        <ol style={{ margin: 0, padding: 0, listStyle: 'none', display: 'flex', flexDirection: 'column', gap: 4 }}>
          {words.map((slug, i) => (
            <li key={slug} className="room-wake-word" style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
              <span className="mono" style={{ color: 'var(--fg)' }}>“{nameOf(slug)}”</span>
              {i === 0 && words.length > 1 && <span style={small}>main word</span>}
              {(notRunning.has(slug) && !draft) && (
                <Pill tone="warn">not loaded on this device</Pill>
              )}
              {i >= w.limit && <Pill tone="warn">more than this device can run</Pill>}
              <span style={{ marginLeft: 'auto', display: 'inline-flex', gap: 2 }}>
                {i > 0 && (
                  <Button variant="ghost" style={iconBtn} disabled={busy} onClick={() => move(i, -1)}
                          aria-label={`move “${nameOf(slug)}” up`} title="move up">↑</Button>
                )}
                {i < words.length - 1 && (
                  <Button variant="ghost" style={iconBtn} disabled={busy} onClick={() => move(i, 1)}
                          aria-label={`move “${nameOf(slug)}” down`} title="move down">↓</Button>
                )}
                {words.length > 1 && (
                  <Button variant="ghost" style={iconBtn} disabled={busy} onClick={() => remove(i)}
                          aria-label={`remove “${nameOf(slug)}”`} title="remove">✕</Button>
                )}
              </span>
            </li>
          ))}
        </ol>
      )}
      {adding ? (
        <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
          <select aria-label="wake word to add" value={pick} disabled={busy}
                  onChange={e => setPick(e.target.value)}
                  style={{ flex: 1, minWidth: 0, maxWidth: 240, font: 'inherit', fontSize: 12, height: 28, padding: '0 6px',
                           borderRadius: 'var(--r-sm)', border: '1px solid var(--border)', background: 'var(--card)', color: 'var(--fg)' }}>
            <option value="">choose a word…</option>
            {offered.map(o => (
              <option key={o.slug} value={o.slug}>{o.name}{o.phrase ? ` (“${o.phrase}”)` : ''}</option>
            ))}
          </select>
          <Button variant="secondary" disabled={!pick || busy} onClick={add}>Add</Button>
          <Button variant="ghost" disabled={busy} onClick={() => { setAdding(false); setPick(''); }}>Cancel</Button>
        </div>
      ) : blocked ? (
        <div className="room-wake-add-blocked" style={small}>{blocked}</div>
      ) : st && (
        <div>
          <Button variant="ghost" icon="plus" disabled={busy} onClick={() => setAdding(true)}
                  title="optional: most rooms need only one">Add another wake word</Button>
        </div>
      )}
      {(words.length > 1 || adding) && <div className="room-wake-note" style={small}>{WAKE_EXTRA_NOTE}</div>}
      {changed && (
        <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
          <Button variant="primary" disabled={busy || tooMany} onClick={save}>{busy ? 'Saving…' : 'Save'}</Button>
          <Button variant="ghost" disabled={busy} onClick={() => setDraft(null)}>Cancel</Button>
          <span style={small}>the room restarts to load {words.length === 1 ? 'it' : 'them'}</span>
        </div>
      )}
    </div>
  );
};

/* "2 satellites" for a room with more than one; nothing for one or none. */
const roomSatCountText = (room) => {
  const n = room && Array.isArray(room.satellites) ? room.satellites.length : 0;
  return n > 1 ? `${n} satellites` : '';
};

/* One room's card. `room` (GET /api/rooms) adds the room's satellites as
 * small icons, bottom right above the "active now" line, each a link to
 * the room drawer on that satellite, and the room's health as a thin
 * accent with its words (components.jsx SatelliteHealthIcons). The icons
 * sit beside the card's button, not in it: a link can't live in a button.
 * The card is the room's way in: a real button (Enter and Space open it,
 * a focus ring shows), opening the room drawer on its Satellites tab. A
 * room with several satellites says how many beside its name. */
const SatCard = ({ s, room = null, onOpen, tick, coreDown = false }) => {
  const online = s.status === 'online' && !coreDown;
  const np = s.now_playing;
  // An offline room hears nothing, whatever its player on the server still
  // runs: no song and no counting bar for it (S2-14), as on Home.
  const playing = online && np?.state === 'play' && np.song;
  const unheard = !online && np?.state === 'play' && !!np.song;
  const songDur = np?.song?.duration_sec ?? 0;
  const ran = playing ? (np.elapsed_sec ?? 0) + tick : 0;
  const elapsed = songDur ? Math.min(ran, songDur) : ran;
  const progress = playing && songDur ? Math.min(100, (elapsed / songDur) * 100) : 0;
  const wTone = wifiTone(s.wifi);
  const wCol  = wifiColor(wTone);
  const wText = wifiLinkText(s.wifi);

  const icons = room && !coreDown ? <SatelliteHealthIcons room={room} className="sat-card-sats"/> : null;
  const count = roomSatCountText(room);
  return (
    <div className="sat-card-wrap" data-health={room && room.health && !coreDown ? room.health.state : undefined}
         data-icons={icons ? 'yes' : undefined}>
    <button type="button" onClick={() => onOpen(s)}
            className="sat-card"
            data-online={online}
            style={{ font: 'inherit', textAlign: 'left', cursor: 'pointer',
                     background: 'var(--card)', border: '1px solid var(--border)',
                     borderRadius: 'var(--r-md)', boxShadow: 'var(--inner-highlight)',
                     padding: 0, overflow: 'hidden',
                     transition: 'transform .18s ease, box-shadow .18s ease' }}
            onMouseEnter={e => { e.currentTarget.style.transform = 'translateY(-1px)'; e.currentTarget.style.boxShadow = 'var(--shadow-md), var(--inner-highlight)'; }}
            onMouseLeave={e => { e.currentTarget.style.transform = ''; e.currentTarget.style.boxShadow = 'var(--inner-highlight)'; }}>
      <div style={{ padding: '14px 16px 10px', display: 'flex', alignItems: 'center', gap: 10 }}>
        <StatusDot tone={online ? 'ok' : 'idle'} live={online}/>
        <div style={{ fontSize: 18, fontWeight: 600, letterSpacing: '-0.01em', flex: 1, minWidth: 0,
                      color: online ? 'var(--fg)' : 'var(--fg-muted)' }}>
          {roomCardName(s, room)}
        </div>
        {count && <span className="sat-card-count">{count}</span>}
        {satBoardLabel(s) && (
          <span className="sat-board-badge" title={`board: ${s.board}`}>
            <Icon name={s.board === 'android_room' ? 'smartphone' : 'laptop'} size={12}/> {satBoardLabel(s)}
          </span>
        )}
        {s.sat_type === 'video' && (
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4,
                         fontSize: 11, color: 'var(--fg-muted)', background: 'var(--sunken)',
                         border: '1px solid var(--border)', borderRadius: 'var(--r-sm)',
                         padding: '2px 7px' }}>
            <Icon name="monitor" size={12}/> video
          </span>
        )}
        {s.sat_type === 'video' && online && s.display && s.display.kiosk_alive === false && (
          <Pill tone="warn">kiosk dead</Pill>
        )}
        {online && Array.isArray(s.settings_ignored) && s.settings_ignored.length > 0 && (
          <Pill tone="warn" title={s.settings_ignored.join('\n') + '\n(it uses its board\u2019s default instead)'}>
            {s.settings_ignored.length === 1 ? 'a setting ignored' : `${s.settings_ignored.length} settings ignored`}
          </Pill>
        )}
        <span title={coreDown ? 'the server’s core isn’t answering, so no room can connect' : undefined}>
          {/* Online is the healthy state: green, like the dot beside the
            * name and "active now" (amber 'live' read like a warning). */}
          <Pill tone={online ? 'ok' : coreDown ? 'warn' : 'idle'} live={online}>
            {online ? 'online' : coreDown ? 'can’t connect' : s.status === 'waiting' ? 'waiting' : 'offline'}
          </Pill>
        </span>
      </div>

      <div style={{ padding: icons ? '0 16px 40px' : '0 16px 12px', minHeight: 56 }}>
        {playing ? (
          <>
            <div style={{ fontSize: 13, fontWeight: 500, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
              {np.song.title || np.song.file?.split('/').pop() || 'unknown'}
              {np.song.artist && <span style={{ color: 'var(--fg-muted)', fontWeight: 400 }}> · {np.song.artist}</span>}
            </div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginTop: 8 }}>
              <div style={{ flex: 1, height: 3, borderRadius: 2, background: 'var(--sunken)', overflow: 'hidden' }}>
                <div style={{ height: '100%', width: `${progress}%`, background: 'var(--brand)' }}/>
              </div>
              <span className="mono" style={{ fontSize: 10, color: 'var(--fg-muted)' }}>
                {fmtDur(elapsed)}{songDur ? ` / ${fmtDur(songDur)}` : ''}
              </span>
            </div>
          </>
        ) : unheard ? (
          <div className="sat-card-unheard" style={{ fontSize: 12, color: 'var(--fg-muted)' }}>
            offline · its music isn’t reaching it
          </div>
        ) : (
          <div style={{ fontSize: 12, color: 'var(--fg-faint)' }}>no music</div>
        )}
        {s.capture_commands && (
          <div style={{ marginTop: 8 }}><CaptureChip/></div>
        )}
      </div>

      <div style={{ borderTop: '1px solid var(--border-soft)', padding: '10px 16px',
                    display: 'flex', alignItems: 'center', gap: 10, background: 'var(--sunken)' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 6, color: wCol, minWidth: 0 }}
             title={s.wifi && s.wifi.signal_dbm != null ? `signal ${wifiSignalWord(s.wifi.signal_dbm)} (good at -60 dBm or more, weak below -70)` : undefined}>
          <Icon name="wifi" size={13}/>
          <span className="mono" style={{ fontSize: 12, color: s.wifi && s.wifi.mode === 'ap' ? wCol : 'var(--fg)' }}>
            {wText.main}
          </span>
          {wText.sub && (
            <span className="mono" style={{ fontSize: 11, color: 'var(--fg-muted)', whiteSpace: 'nowrap' }}>· {wText.sub}</span>
          )}
        </div>
        <SatRoomBattery s={s} online={online}/>
        <span style={{ flex: 1 }}/>
        <span className="mono sat-card-seen" style={{ fontSize: 11, color: online ? 'var(--ok-ink)' : 'var(--fg-faint)' }}>
          {online ? 'active now'
            : `${s.battery && s.battery.probably_out && !coreDown ? 'probably out of battery · ' : ''}${satLastSeen(s) ? `last heard ${relTime(satLastSeen(s))}` : 'never heard'}`}
        </span>
      </div>
    </button>
    {icons}
    </div>
  );
};

/* A room of GET /api/rooms that no card above draws: an empty room (added
 * with "Add a room", or emptied by a move) or one whose satellites haven't
 * connected yet, so no GET /api/satellites row. It was a line of the old
 * "rooms and their satellites" list; now a small card of its own that
 * opens the same drawer (its Satellites tab: "no satellites here yet",
 * Add a satellite, Delete this room for an admin). */
const RoomOnlyCard = ({ room, onOpen, coreDown = false }) => {
  const n = (room.satellites || []).length;
  const name = roomCardName({ room_id: room.room_id }, room);
  const live = !coreDown && (room.satellites || []).some((x) => x.connected);
  const icons = coreDown ? null : <SatelliteHealthIcons room={room} className="sat-card-sats"/>;
  return (
    <div className="sat-card-wrap room-only-card" data-health={room.health && !coreDown ? room.health.state : undefined}>
      <button type="button" onClick={() => onOpen(room)} className="sat-card" data-online={live}
              aria-label={`${name}: ${n === 0 ? 'no satellites yet' : n === 1 ? '1 satellite' : `${n} satellites`}`}
              style={{ font: 'inherit', textAlign: 'left', cursor: 'pointer', background: 'var(--card)',
                       border: '1px solid var(--border)', borderRadius: 'var(--r-md)',
                       boxShadow: 'var(--inner-highlight)', padding: 0, overflow: 'hidden' }}>
        <div style={{ padding: '14px 16px 10px', display: 'flex', alignItems: 'center', gap: 10 }}>
          <StatusDot tone={live ? 'ok' : 'idle'} live={live}/>
          <div style={{ fontSize: 18, fontWeight: 600, letterSpacing: '-0.01em', flex: 1, minWidth: 0,
                        color: live ? 'var(--fg)' : 'var(--fg-muted)' }}>{name}</div>
          {roomSatCountText(room) && <span className="sat-card-count">{roomSatCountText(room)}</span>}
          <Pill tone={live ? 'ok' : 'idle'} live={live}>
            {live ? 'online' : n === 0 ? 'no satellites' : 'waiting'}
          </Pill>
        </div>
        <div style={{ padding: n ? '0 16px 40px' : '0 16px 14px', fontSize: 12, color: 'var(--fg-faint)' }}>
          {n === 0 ? 'nothing set up here yet' : 'its satellites haven’t connected yet'}
        </div>
      </button>
      {n > 0 && icons}
    </div>
  );
};

/* ---- Drawer scoped session/conversation rows -------------- */
const SatSessionRow = ({ session, turns }) => {
  const [open, setOpen] = React.useState(false);
  const dur = session.last_activity && session.started_at
    ? (new Date(session.last_activity) - new Date(session.started_at)) / 1000
    : 0;
  return (
    <div style={{ borderBottom: '1px solid var(--border-soft)' }}>
      <div onClick={() => setOpen(o => !o)}
           style={{ padding: '12px 16px', display: 'grid',
                    gridTemplateColumns: '20px 1fr auto auto', gap: 12, alignItems: 'center', cursor: 'pointer' }}>
        <Icon name={open ? 'chevron-down' : 'chevron-right'} size={14}/>
        <div style={{ minWidth: 0 }}>
          <div style={{ fontSize: 13, fontWeight: 500 }}>{relTime(session.started_at)}</div>
          <div className="mono" style={{ fontSize: 11, color: 'var(--fg-muted)' }}>
            {(session.id || '').slice(0, 8)} · {fmtDur(Math.round(dur))}
            {session.person_id != null && ` · person #${session.person_id}`}
          </div>
        </div>
        <span className="mono" style={{ fontSize: 11, color: 'var(--fg-muted)' }}>{session.intent_count} turn{session.intent_count === 1 ? '' : 's'}</span>
        <span className="mono" style={{ fontSize: 11, color: 'var(--fg-faint)', minWidth: 80, textAlign: 'right' }}>last {relTime(session.last_activity)}</span>
      </div>
      {open && (
        <div style={{ padding: '4px 16px 14px 48px', background: 'var(--sunken)' }}>
          {turns.length === 0
            ? <div style={{ fontSize: 12, color: 'var(--fg-faint)', padding: '12px 0' }}>no turns recorded</div>
            : turns.map(c => (
                <div key={c.id} style={{ padding: '10px 0', borderTop: '1px solid var(--border-soft)' }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 4 }}>
                    <span className="mono" style={{ fontSize: 11, color: 'var(--fg-faint)' }}>{relTime(c.at)}</span>
                    <SatTurnPill c={c}/>
                    <span className="mono" style={{ fontSize: 10, color: 'var(--fg-faint)' }}>{c.matched_path}</span>
                  </div>
                  <SatTurnSaid c={c}/>
                  <div style={{ fontSize: 12, color: 'var(--fg-muted)', marginTop: 3, display: 'flex', alignItems: 'flex-start', gap: 6 }}>
                    <DomovoiGlyph size={12}/>{SatTurnUnanswered(c)
                      ? <span style={{ fontStyle: 'italic' }}>{SatTurnUnanswered(c)}</span>
                      : <span>{c.assistant_text}</span>}
                  </div>
                </div>
              ))}
        </div>
      )}
    </div>
  );
};

/* How a turn's mic was opened. "wake_word" is the ordinary case and would
 * just be noise on every row, so only the exceptions get a pill: a barge-in
 * (which on a board with imperfect AEC can be the satellite interrupting
 * ITSELF) and a follow-up (no wake word required, so an unexpected one
 * explains a turn nobody meant to start). Null on rows older than V011. */
const TRIGGER_PILL = {
  barge_in: { label: 'barge-in', tone: 'warn' },
  followup: { label: 'follow-up', tone: 'idle' },
  push_to_talk: { label: 'push-to-talk', tone: 'idle' },
};

/* Where a voice turn got to (V043; GET /api/satellites/{room}/conversations
 * `status`): every turn of a room is in its history from the moment its
 * transcript exists. "answered" (and rows from older servers, which have no
 * status) shows the reply; the others say plainly that there is none, or
 * none yet. */
const SAT_NO_ANSWER_WHY = {
  timed_out: 'timed out',
  error: 'something went wrong',
  interrupted: 'interrupted',
  // TURN-28 (1.6.0): the room's connection closed mid-turn.
  disconnected: 'the room lost its connection',
  restarted: 'Domovoi restarted',
  speech_off: 'speech recognition is off',
};
const satTurnStatus = (c) => (c && c.status) || 'answered';
// Left unanswered on purpose: a long capture that sounded like a TV or
// people talking among themselves, not a request (2026-11-09). Not a failure.
const satTurnIgnored = (c) => satTurnStatus(c) === 'no_answer' && c.no_answer_reason === 'overheard';
// The reply line's words when there is no reply to show, else null.
const SatTurnUnanswered = (c) => {
  const st = satTurnStatus(c);
  if (st === 'pending') return 'waiting for an answer…';
  if (satTurnIgnored(c)) return 'ignored — sounded like background talk';
  if (st === 'no_answer' || st === 'unheard') {
    const why = SAT_NO_ANSWER_WHY[c.no_answer_reason];
    return why ? `no answer — ${why}` : 'no answer';
  }
  return null;
};
const satSeconds = (ms) => `${(ms / 1000).toFixed(1)} s`;
// What was said: the transcript, or that speech recognition never made it out.
const SatTurnSaid = ({ c }) => {
  if (satTurnStatus(c) === 'unheard') {
    // Cut off before speech recognition finished (TURN-28): not a mishearing.
    const cut = c.no_answer_reason === 'interrupted' || c.no_answer_reason === 'disconnected';
    return (
      <div style={{ fontSize: 13, marginBottom: 4, fontStyle: 'italic', color: 'var(--fg-muted)' }}>
        {cut ? 'cut off before it was heard' : 'couldn’t make out what was said'}{typeof c.audio_ms === 'number' ? ` · ${satSeconds(c.audio_ms)} recording` : ''}
      </div>
    );
  }
  return <div style={{ fontSize: 13, marginBottom: 4 }}>“{c.user_text}”</div>;
};
// The turn's pill: who answered it, or that nothing has (yet).
const SatTurnPill = ({ c }) => {
  const st = satTurnStatus(c);
  if (st === 'pending') return <Pill tone="idle" live>waiting</Pill>;
  if (satTurnIgnored(c)) return <Pill tone="idle">ignored</Pill>;
  if (st === 'no_answer' || st === 'unheard') return <Pill tone="warn">no answer</Pill>;
  return <Pill tone={c.matched_handler ? 'live' : 'idle'}>{c.matched_handler || 'qa'}</Pill>;
};
/* While a turn in the list is still waiting for its answer, read the list
 * again every few seconds (there is no live channel for the history), and
 * stop once nothing is pending. `reread` is the quiet read: an expired
 * credential never opens a prompt from this poll. */
const SAT_PENDING_POLL_MS = 3000;
const useSatPendingRefresh = (items, refresh) => {
  const pending = (items || []).some((c) => satTurnStatus(c) === 'pending');
  React.useEffect(() => {
    if (!pending || !refresh) return undefined;
    const t = setInterval(() => {
      try { if (document.hidden) return; } catch { /* no document */ }
      refresh();
    }, SAT_PENDING_POLL_MS);
    return () => clearInterval(t);
  }, [pending, refresh]);
};

/* More than one wake word woke this room in its history (V063). */
const severalWakeWords = (convos) => new Set((convos || []).map(c => c && c.wake_word).filter(Boolean)).size > 1;
const SatConversationTurn = ({ c, showWake = false }) => {
  const long = (c.assistant_text || '').length > 140;
  const [more, setMore] = React.useState(false);
  const txt = c.assistant_text || '';
  const shown = long && !more ? txt.slice(0, 130).trimEnd() + '…' : txt;
  const unanswered = SatTurnUnanswered(c);
  return (
    <div style={{ padding: '12px 16px', borderTop: '1px solid var(--border-soft)' }} data-turn-status={satTurnStatus(c)}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 5 }}>
        <span className="mono" style={{ fontSize: 11, color: 'var(--fg-faint)' }}>{relTime(c.at)}</span>
        <SatTurnPill c={c}/>
        {TRIGGER_PILL[c.utterance_trigger] && (
          <Pill tone={TRIGGER_PILL[c.utterance_trigger].tone}>
            {TRIGGER_PILL[c.utterance_trigger].label}
          </Pill>
        )}
        {showWake && c.wake_word && (
          /* Which of the room's words woke it (V063). Shown once the room's
           * history has turns from more than one word: it names the word
           * behind a false wake. */
          <span className="mono turn-wake-word" title="the wake word that woke the room"
                style={{ fontSize: 11, color: 'var(--fg-faint)' }}>“{c.wake_word_name || c.wake_word}”</span>
        )}
        <span className="mono" style={{ fontSize: 10, color: 'var(--fg-faint)', marginLeft: 'auto' }}>#{c.id}</span>
      </div>
      <SatTurnSaid c={c}/>
      <div style={{ fontSize: 12, color: 'var(--fg-muted)', display: 'flex', alignItems: 'flex-start', gap: 6 }}>
        <DomovoiGlyph size={12}/>
        {unanswered ? <span style={{ fontStyle: 'italic' }}>{unanswered}</span> : <span>{shown}{long && (
          <button onClick={() => setMore(m => !m)}
                  style={{ font: 'inherit', fontSize: 12, marginLeft: 4, background: 'none', border: 'none',
                           color: 'var(--brand-ink)', cursor: 'pointer', padding: 0 }}>
            {more ? 'less' : 'more'}
          </button>
        )}</span>}
      </div>
      {c.heard_by && <SatTurnHeardBy c={c}/>}
      <VoiceMatchLine vm={c.voice_match}/>
    </div>
  );
};

/* Rooms with several satellites (1.5.0): the room answered, and the turn was
 * transcribed from the microphone that heard the person best. The server
 * sets heard_by only when there was a choice (the room has several
 * satellites, or another device's mic was used). */
const satHeardByText = (c) => `Answered in the ${c.room_name || 'room'}. Heard best by ${c.heard_by}.`;
const SatTurnHeardBy = ({ c }) => (
  <div className="turn-heard-by" style={{ fontSize: 12, color: 'var(--fg-muted)', marginTop: 4 }}>
    {satHeardByText(c)}
  </div>
);

/* ---- Health section + last outage (Settings tab) -------------- */
// GET /api/satellites/{room}/health: the latest `health` sample the Pi
// sent (one a minute; kept by the core across disconnects, so an offline
// room still shows its last minute), the record its previous process life
// left behind (`prev_health` in its hello), and a 24 h summary. Fetched on
// mount and re-read every minute while the drawer is open.
const satHealthAgeTone = (sec) => sec == null ? 'idle' : sec < 150 ? 'ok' : sec < 900 ? 'warn' : 'err';
const satHealthTempTone = (c) => c == null ? 'idle' : c < 70 ? 'ok' : c < 80 ? 'warn' : 'err';
const satHealthThrottle = (flags) => (flags || []).filter(f => !f.endsWith('_occurred'));
// The wake threshold in use when it isn't the [wake] threshold setting (a
// pushed wake word left its own on the device; 2026-11-09), else null.
// Older room devices send neither number: null. Current room software
// writes a pushed word's value into the setting itself and moves an old
// leftover there when it starts (2026-11-11), so this shows on a device
// still on older software, or one whose settings file couldn't be written.
const satWakeOverride = (s) => {
  if (!s || typeof s.wake_threshold !== 'number' || typeof s.wake_threshold_setting !== 'number') return null;
  if (Math.abs(s.wake_threshold - s.wake_threshold_setting) < 0.001) return null;
  return { inUse: s.wake_threshold.toFixed(2), setting: s.wake_threshold_setting.toFixed(2) };
};
const satHealthMb = (kb) => kb == null ? '—' : `${(kb / 1024).toFixed(0)} MB`;
// A spare device's battery, `{percent, charging, on_power}` (laptops and
// phones send the same object); null on a device without one (every Pi).
// onCharger: true / false / null.
const satBattery = (s) => {
  const b = s && s.battery;
  if (!b) return null;
  const onCharger = b.charging ? true : b.on_power == null ? null : !!b.on_power;
  return { percent: b.percent == null ? null : b.percent, onCharger, charging: !!b.charging,
           plugged: typeof b.plugged === 'string' ? b.plugged : null };
};
const satBatteryView = (b) => {
  const pct = b.percent;
  const value = pct == null ? '—' : `${Math.round(pct)}%`;
  const plugged = (b.charging ? 'charging' : 'on the charger') + (b.plugged ? ` (${b.plugged})` : '');
  const sub = b.onCharger === true
    ? (pct != null && pct >= 98 ? `${plugged} · set a charge limit if it stays here for weeks` : plugged)
    : b.onCharger === false ? 'on battery' : 'power unknown';
  const tone = pct == null ? 'idle'
    : b.onCharger === false ? (pct < 20 ? 'err' : 'warn')
    : (b.onCharger === true && pct >= 98) ? 'warn' : 'ok';
  return { value, sub, tone };
};
const satHealthUptime = (sec) => {
  if (sec == null) return '—';
  const d = Math.floor(sec / 86400), h = Math.floor((sec % 86400) / 3600), m = Math.floor((sec % 3600) / 60);
  return d ? `${d}d ${h}h` : h ? `${h}h ${m}m` : `${m}m`;
};
const satHealthWhen = (iso) => iso ? `${relTime(iso)} · ${iso.replace('T', ' ').slice(0, 16)} UTC` : '—';

const SatHealthStat = ({ label, value, sub, tone }) => (
  <div style={{ minWidth: 0 }}>
    <div className="label">{label}</div>
    <div className="mono" style={{ fontSize: 15, fontWeight: 600, marginTop: 2, color: tone ? wifiColor(tone) : 'inherit' }}>{value}</div>
    {sub && <div className="mono" style={{ fontSize: 10.5, color: 'var(--fg-muted)', marginTop: 1, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{sub}</div>}
  </div>
);

const SatLastOutage = ({ outage }) => {
  if (!outage || !outage.report) return null;
  const r = outage.report;
  const diag = Array.isArray(r.offline_diag) ? r.offline_diag.slice(-8) : [];
  const actions = Array.isArray(r.actions) ? r.actions.slice(-3) : [];
  const quiet = typeof r.last_exit_reason === 'string' && r.last_exit_reason.startsWith('shutdown:');
  return (
    <div style={{ marginTop: 12, paddingTop: 10, borderTop: '1px dashed var(--border-soft)' }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
        <div className="label">last outage</div>
        <Pill tone={quiet ? 'idle' : 'warn'}>{quiet ? 'restart on request' : 'the previous life died'}</Pill>
        <span className="mono" style={{ fontSize: 11, color: 'var(--fg-muted)' }}>reported {satHealthWhen(outage.reported_at)}</span>
      </div>
      <div style={{ fontSize: 12, marginTop: 6 }}>
        <span style={{ color: 'var(--fg-muted)' }}>exit reason: </span>
        <span className="mono">{r.last_exit_reason || 'unknown (no reason was written — a power cut, an OOM kill, or a crash the process never saw)'}</span>
      </div>
      {actions.length > 0 && (
        <div style={{ fontSize: 11.5, marginTop: 4, color: 'var(--fg-muted)' }}>
          self-checks: {actions.map((a, i) => <span key={i} className="mono">{i ? ' · ' : ''}{a.action}: {a.reason}</span>)}
        </div>
      )}
      {diag.length > 0 && (
        <table className="tbl" style={{ marginTop: 8, fontSize: 11 }}>
          <thead><tr><th>when</th><th>failure</th><th>gateway</th><th>core</th><th>link</th><th>action</th></tr></thead>
          <tbody>
            {diag.map((e, i) => (
              <tr key={i}>
                <td className="mono">{e.ts ? new Date(e.ts * 1000).toISOString().replace('T', ' ').slice(5, 16) : '—'}</td>
                <td className="mono">{e.failure || '—'}</td>
                <td className="mono">{e.gateway_ok == null ? '?' : e.gateway_ok ? 'answers' : 'silent'}</td>
                <td className="mono">{e.core_ok == null ? '?' : e.core_ok ? 'up' : 'down'}</td>
                <td className="mono">{e.nm_state && e.nm_state.state ? e.nm_state.state : (e.wifi ? wifiLinkText(e.wifi).main : '—')}</td>
                <td className="mono">{e.action || '—'}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {r.truncated && <div style={{ fontSize: 10.5, color: 'var(--fg-faint)', marginTop: 4 }}>the record was larger than the core keeps; the oldest entries were dropped</div>}
    </div>
  );
};

// What root's boot-time network step did on this boot (satellite/net_settings.py
// `assess`: the setup hotspot profile gone, Wi-Fi power saving off, the host
// name domovoi-<room> set before the Wi-Fi joins), with the reason, and the
// host name the router should be showing. A satellite older than this sends
// neither and the card reads exactly as before.
const SAT_NET_STEP = {
  applied: { tone: 'ok', word: 'applied' },
  unchanged: { tone: 'ok', word: 'nothing to change' },
  skipped: { tone: 'warn', word: 'skipped' },
  failed: { tone: 'err', word: 'failed' },
  not_run: { tone: 'warn', word: 'not run' },
  not_installed: { tone: 'idle', word: 'not installed' },
  running: { tone: 'idle', word: 'running' },
};
const SatNetStep = ({ step, hostname }) => {
  const m = (step && SAT_NET_STEP[step.state]) || null;
  return (
    <div className="sat-net-step" style={{ display: 'flex', alignItems: 'baseline', gap: 8, flexWrap: 'wrap', marginTop: 10, fontSize: 12 }}>
      <div className="label">{m ? 'boot network step' : 'network'}</div>
      {m && <Pill tone={m.tone}>{m.word}</Pill>}
      {hostname && <span className="mono" style={{ fontSize: 11.5 }}>host name {hostname}</span>}
      {m && step.detail && <span style={{ color: 'var(--fg-muted)', flexBasis: '100%', overflowWrap: 'anywhere' }}>{step.detail}</span>}
      {step && step.early && <span className="sat-net-step-early" style={{ color: 'var(--fg-muted)', flexBasis: '100%', overflowWrap: 'anywhere' }}>{step.early}</span>}
    </div>
  );
};

/* A computer set up from a room stick (2026-10-16, domovoi/usb_stick/):
 * what its firmware said about Secure Boot at this boot (root's boot-check
 * on the computer writes it; the satellite reports it). The stick freezes
 * the boot loader it installed (owner decision 2026-10-15), so no update
 * can swap in a shim this firmware won't start. When Secure Boot is on and
 * the firmware lacks Microsoft's 2023 certificate the card says so plainly,
 * with how to update the firmware by hand. Any other satellite sends no
 * `boot` and shows nothing here. */
/* A room missing system packages (satellite/base_packages.py reboot_note)
 * says what its boot step found, in its own words: not the network
 * settings' "reboot needed" text, which promised a fix it wasn't (S2-12). */
const satPackagesNote = (s) => {
  const note = s && typeof s.reboot_needed === 'string' ? s.reboot_needed : '';
  if (!note.startsWith('system packages missing')) return null;
  const text = note.charAt(0).toUpperCase() + note.slice(1).replace(/\.?$/, '.');
  return note.includes("couldn't install")
    ? `${text} Restarting the room tries again; its log (the >_ tab) has the installer's full answer.`
    : text;
};
const satNeeds2023 = (b) => !!(b && b.firmware === 'uefi' && b.secure_boot === true && b.ca_2023 === false);
const SatBootSecurity = ({ boot }) => {
  if (!boot || !boot.stick) return null;
  const uefi = boot.firmware === 'uefi';
  const words = [
    uefi ? 'UEFI' : 'BIOS',
    uefi ? (boot.secure_boot === true ? 'Secure Boot on' : boot.secure_boot === false ? 'Secure Boot off' : 'no Secure Boot setting') : null,
    uefi && boot.ca_2023 != null ? (boot.ca_2023 ? 'firmware has the 2023 certificate' : 'no 2023 certificate') : null,
    uefi && boot.loader_held ? 'boot loader frozen' : null,
  ].filter(Boolean).join(' · ');
  return (
    <div className="sat-boot-security" style={{ marginTop: 10, fontSize: 12 }}>
      <div style={{ display: 'flex', alignItems: 'baseline', gap: 8, flexWrap: 'wrap' }}>
        <div className="label">boot</div>
        <span className="mono" style={{ fontSize: 11.5 }}>{words}</span>
      </div>
      {uefi && boot.secure_boot == null && (
        <div className="sat-boot-nosb" style={{ color: 'var(--fg-muted)', lineHeight: 1.5, marginTop: 4 }}>
          This computer's firmware doesn't say whether Secure Boot is on (older firmware often has no
          Secure Boot at all). Nothing to do: the room starts the same either way.
        </div>
      )}
      {satNeeds2023(boot) && (
        <div role="note" className="sat-boot-2023" style={{ color: 'var(--warn-ink)', lineHeight: 1.5, marginTop: 4 }}>
          This computer's firmware doesn't have Microsoft's 2023 Secure Boot certificate. It keeps
          starting as it is: its boot loader is frozen at the one the USB stick installed. Once Debian
          ships a boot loader signed with the 2023 certificate only, a stick made after that will stop
          starting on it while Secure Boot is on. To fix it by hand: install the maker's latest BIOS/UEFI
          update for this model from their support site (many have a bootable USB updater), or turn
          Secure Boot off in its firmware settings.
        </div>
      )}
    </div>
  );
};

const SatHealthCard = ({ room, online }) => {
  const [data, setData] = React.useState(null);
  const [error, setError] = React.useState(null);
  const [tick, setTick] = React.useState(0);
  React.useEffect(() => {
    let alive = true;
    (async () => {
      try {
        const d = await apiGet(`/api/satellites/${encodeURIComponent(room)}/health`);
        if (alive) { setData(d); setError(null); }
      } catch (e) {
        if (alive) setError(e.message || String(e));
      }
    })();
    const timer = setInterval(() => setTick(t => t + 1), 60_000);
    return () => { alive = false; clearInterval(timer); };
  }, [room, tick]);

  const latest = data && data.latest;
  const s = latest && latest.sample;
  const ageSec = latest && latest.received_at ? Math.max(0, (Date.now() - Date.parse(latest.received_at)) / 1000) : null;
  const hist = data && data.history && data.history.samples ? data.history : null;
  const throttle = s ? satHealthThrottle(s.throttled_flags) : [];
  return (
    <div style={{ padding: '12px 16px', borderBottom: '1px solid var(--border-soft)' }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
        <div className="label">health</div>
        {s && <Pill tone={satHealthAgeTone(ageSec)}>{ageSec == null ? 'sample' : ageSec < 90 ? 'live' : `last sample ${relTime(latest.received_at)}`}</Pill>}
        {s && !online && <Pill tone="idle">kept from before it went offline</Pill>}
        {s && s.reboot_needed &&
          <Pill tone="warn" title={s.reboot_needed}>{satPackagesNote(s) ? 'system packages missing' : 'reboot needed'}</Pill>}
        {s && Array.isArray(s.settings_ignored) && s.settings_ignored.length > 0 &&
          <Pill tone="warn" title={s.settings_ignored.join('\n')}>settings ignored</Pill>}
        {s && s.wifi && s.wifi.mode === 'ap' &&
          <Pill tone="err" title="the radio is hosting the setup hotspot instead of being on the house Wi-Fi; the room device is bringing the house network back">setup hotspot on</Pill>}
        {s && satNeeds2023(s.boot) &&
          <Pill tone="warn" title="Secure Boot is on and the firmware lacks Microsoft's 2023 certificate (below)">firmware needs the 2023 certificate</Pill>}
        {satWakeOverride(s) &&
          <Pill tone="warn" title="a wake word pushed from the dashboard left its own value on this room device; it is the one in use">wake sensitivity {satWakeOverride(s).inUse}</Pill>}
        {s && s.mic_blocked === true &&
          <Pill tone="err" title="the device's microphone is switched off in its own settings (a phone's mic privacy toggle): it hears only silence">mic blocked</Pill>}
        {throttle.length > 0 && <Pill tone="err">{throttle.join(', ').replace(/_/g, ' ')}</Pill>}
        {s && s.throttled_flags && s.throttled_flags.length > throttle.length && throttle.length === 0 &&
          <Pill tone="warn" title={s.throttled_flags.join(', ')}>throttled earlier this boot</Pill>}
        {hist && <span className="mono" style={{ marginLeft: 'auto', fontSize: 11, color: 'var(--fg-faint)' }}>{hist.samples} samples in 24 h</span>}
      </div>
      {s && Array.isArray(s.settings_ignored) && s.settings_ignored.length > 0 && (
        <div style={{ fontSize: 12, color: 'var(--fg-muted)', marginTop: 6 }}>
          {s.settings_ignored.join('; ')}. It uses its board’s default instead; a new value from the settings below replaces the stored one.
        </div>
      )}
      {satWakeOverride(s) && (
        <div style={{ fontSize: 12, color: 'var(--fg-muted)', marginTop: 6 }}>
          It wakes at sensitivity {satWakeOverride(s).inUse}, not the {satWakeOverride(s).setting} in its settings below: a wake word pushed earlier left its own value behind. Setting the wake sensitivity again replaces it; updating the room device's software stops a push from doing this again.
        </div>
      )}
      {s && s.reboot_needed && satPackagesNote(s) && (
        <div className="sat-packages-note" style={{ fontSize: 12, color: 'var(--fg-muted)', marginTop: 6 }}>
          {satPackagesNote(s)}
        </div>
      )}
      {s && s.reboot_needed && !satPackagesNote(s) && (
        <div style={{ fontSize: 12, color: 'var(--fg-muted)', marginTop: 6 }}>
          {s.net_step && s.net_step.state === 'failed'
            ? 'Its network settings did not all apply at this boot (below); a reboot tries again.'
            : `Upgraded, but not rebooted yet: its network settings (no setup hotspot, Wi-Fi power saving off, host name domovoi-${room} set before the Wi-Fi joins) are applied at boot.`}
          {' '}Unplug it for a few seconds and plug it back in.
        </div>
      )}
      {error && !s && <div style={{ fontSize: 12, color: 'var(--fg-muted)', marginTop: 6 }}>couldn’t read health: {error}</div>}
      {!error && !s && data && (
        <div style={{ fontSize: 12, color: 'var(--fg-faint)', marginTop: 6 }}>
          no health sample yet — the room sends one a minute once it runs software from 2026-10-09 on (upgrade it from this tab)
        </div>
      )}
      {!data && !error && <div style={{ fontSize: 12, color: 'var(--fg-faint)', marginTop: 6 }}>loading…</div>}
      {s && (
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(4, 1fr)', gap: '10px 12px', marginTop: 8 }}>
          <SatHealthStat label="memory" value={satHealthMb(s.rss_kb)}
                         sub={`peak ${satHealthMb(s.hwm_kb)}${hist && hist.rss_kb && hist.rss_kb.max != null ? ` · 24 h max ${satHealthMb(hist.rss_kb.max)}` : ''}`}
                         tone={s.rss_kb != null ? (s.rss_kb > 250 * 1024 ? 'err' : s.rss_kb > 180 * 1024 ? 'warn' : 'ok') : 'idle'}/>
          <SatHealthStat label="cpu" value={s.cpu_pct == null ? '—' : `${s.cpu_pct.toFixed(0)}%`}
                         sub={`system ${s.sys_cpu_pct == null ? '—' : s.sys_cpu_pct.toFixed(0) + '%'} · load ${s.load1 == null ? '—' : s.load1.toFixed(2)}`}/>
          <SatHealthStat label="temperature" value={s.soc_temp_c == null ? '—' : `${s.soc_temp_c.toFixed(1)}°C`}
                         sub={s.throttled == null ? 'no throttle data' : s.throttled === 0 ? 'never throttled this boot' : `throttled 0x${s.throttled.toString(16)}`}
                         tone={satHealthTempTone(s.soc_temp_c)}/>
          <SatHealthStat label="uptime" value={satHealthUptime(s.uptime_s)}
                         sub={`process ${satHealthUptime(s.proc_uptime_s)} · ${s.reconnects == null ? '—' : s.reconnects} reconnects`}/>
          <SatHealthStat label="wi-fi" value={wifiLinkText(s.wifi).main}
                         sub={[s.wifi && s.wifi.mode !== 'ap' && s.wifi.signal_dbm != null ? wifiSignalWord(s.wifi.signal_dbm) : null,
                               s.wifi && s.wifi.signal_dbm != null ? wifiLinkText(s.wifi).sub : null,
                               s.nm_state && s.nm_state.state ? `NetworkManager: ${s.nm_state.state}` : (s.wifi && s.wifi.ssid ? s.wifi.ssid : 'no link data')]
                               .filter(Boolean).join(' · ')}
                         tone={s.wifi ? wifiTone(s.wifi) : 'idle'}/>
          <SatHealthStat label="microphone" value={s.mic_expected === false ? 'off' : s.mic_fps == null ? '—' : `${s.mic_fps.toFixed(1)} fps`}
                         sub={(s.wake_loop_age_s == null ? 'wake loop not armed' : `wake loop ${s.wake_loop_age_s.toFixed(1)}s ago · queue ${s.mic_q == null ? '—' : s.mic_q}`)
                              + (s.awaiting_response_s > 0 ? ` · waiting ${Math.round(s.awaiting_response_s)}s for the server` : '')}
                         tone={s.mic_expected === false ? 'idle' : s.mic_fps == null ? 'idle' : s.mic_fps > 20 ? 'ok' : s.mic_fps > 0 ? 'warn' : 'err'}/>
          <SatHealthStat label="reachability" value={s.gateway_ok == null ? '—' : s.gateway_ok ? 'gateway answers' : 'gateway silent'}
                         sub={`core ${s.core_ok == null ? '?' : s.core_ok ? 'reachable' : 'unreachable'} · ws ${s.ws || '—'}${s.ws_down_for_s ? ` for ${satHealthUptime(s.ws_down_for_s)}` : ''}`}
                         tone={s.gateway_ok == null ? 'idle' : s.gateway_ok ? 'ok' : 'err'}/>
          <SatHealthStat label="handles" value={s.fds == null ? '—' : `${s.fds} fds`}
                         sub={`${s.threads == null ? '—' : s.threads} threads · ${s.mem_avail_kb == null ? '—' : satHealthMb(s.mem_avail_kb)} free`}
                         tone={s.fds == null ? 'idle' : s.fds > 400 ? 'warn' : 'ok'}/>
          {satBattery(s) && (() => {
            const v = satBatteryView(satBattery(s));
            return <SatHealthStat label="battery" value={v.value} sub={v.sub} tone={v.tone}/>;
          })()}
        </div>
      )}
      {/* A room made from a USB stick has no Pi's boot-time network step:
          its "not installed" (and the Pi's command to run it) would only
          mislead. Its host name still shows. */}
      {s && (s.net_step || s.hostname) && (
        <SatNetStep step={s.boot && s.boot.stick && s.net_step && s.net_step.state === 'not_installed' ? null : s.net_step}
                    hostname={s.hostname}/>
      )}
      {s && s.boot && <SatBootSecurity boot={s.boot}/>}
      {s && (
        <div className="mono" style={{ fontSize: 10.5, color: 'var(--fg-faint)', marginTop: 8 }}>
          sampled {satHealthWhen(latest.received_at)}
        </div>
      )}
      <SatLastOutage outage={data && data.last_outage}/>
    </div>
  );
};

/* ---- Volume control (overview tab) ------------------------ */
// Master output volume for a room's satellite. Drives the Pi's hardware mixer
// (scales BOTH speech and music) via POST /api/satellites/{room}/volume, which
// the server relays as a `set_volume` frame. The slider debounces so a
// drag fires one request on settle; the Pi re-reports its real level via
// volume_status, which flows back through the snapshot as `s.volume`.
const VolumeControl = ({ s, fire }) => {
  const online = s.status === 'online';
  const known = s.volume != null;
  const [vol, setVol] = React.useState(known ? s.volume : 50);
  const [touched, setTouched] = React.useState(false);
  const dirtyRef = React.useRef(false);   // true while a local edit awaits commit
  const timerRef = React.useRef(null);

  // Follow the server-reported level (e.g. a spoken "turn it up", or another
  // dashboard) whenever the user isn't mid-adjustment.
  React.useEffect(() => {
    if (s.volume != null && !dirtyRef.current) setVol(s.volume);
  }, [s.volume]);
  // Clean up a pending debounce on unmount / room switch.
  React.useEffect(() => () => { if (timerRef.current) clearTimeout(timerRef.current); }, []);

  const commit = async (level) => {
    try {
      await apiPost(`/api/satellites/${encodeURIComponent(s.room_id)}/volume`, { level });
      fire(`${satSaid(s)} volume set to ${level}%`);
    } catch (e) {
      reportMutationFailure(fire, 'volume', e);
    } finally {
      dirtyRef.current = false;
    }
  };

  const onSlide = (v) => {
    setVol(v); setTouched(true); dirtyRef.current = true;
    if (timerRef.current) clearTimeout(timerRef.current);
    timerRef.current = setTimeout(() => commit(v), 300);
  };

  const nudge = (delta) => {
    const v = Math.max(0, Math.min(100, vol + delta));
    setVol(v); setTouched(true); dirtyRef.current = true;
    if (timerRef.current) clearTimeout(timerRef.current);
    commit(v);
  };

  return (
    <div style={{ padding: 16, background: 'var(--sunken)', borderTop: '1px solid var(--border-soft)' }}>
      <div className="label" style={{ marginBottom: 8, display: 'flex', alignItems: 'center', gap: 8 }}>
        volume
        <span className="mono" style={{ marginLeft: 'auto', fontSize: 12,
                                        color: (known || touched) ? 'var(--fg)' : 'var(--fg-faint)' }}>
          {(known || touched) ? `${vol}%` : 'unknown'}
        </span>
      </div>
      <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
        <IconButton name="volume-1" onClick={() => nudge(-5)} disabled={!online} title="quieter"/>
        <input type="range" min={0} max={100} step={1} value={vol}
               disabled={!online}
               onChange={e => onSlide(Number(e.target.value))}
               style={{ flex: 1, accentColor: 'var(--brand)',
                        cursor: online ? 'pointer' : 'not-allowed' }}/>
        <IconButton name="volume-2" onClick={() => nudge(5)} disabled={!online} title="louder"/>
      </div>
      <div className="mono" style={{ fontSize: 11, color: 'var(--fg-faint)', marginTop: 6 }}>
        master output — scales speech and music on {s.room_id}
        {!known && online && ' · move to set (this board may not report its level)'}
      </div>
    </div>
  );
};

/* ---- Drawer body tabs ------------------------------------- */
/* ---- Video-satellite display controls (type-gated drawer block) ----
 * Rendered only for sat_type === 'video'. Screen on/off + kiosk restart
 * proxy through /api/satellites/{room}/display → the core's set_display
 * frame; state pills come from the display_status the device reports.
 * Brightness is read-only in v1 (the frame has no brightness action). */
const VideoControls = ({ s, fire }) => {
  const d = s.display || {};
  const online = s.status === 'online';
  const sendDisplay = async (action) => {
    try {
      await apiPost(`/api/satellites/${encodeURIComponent(s.room_id)}/display`, { action });
      fire(action === 'restart_kiosk'
        ? `restarting kiosk on ${satSaid(s)}…`
        : `screen ${action} sent to ${satSaid(s)}`);
    } catch (e) {
      reportMutationFailure(fire, 'display action', e);
    }
  };
  const restartKiosk = async () => {
    if (!await askConfirm(
      `Restart the kiosk browser on ${satSaid(s)}?\n\n` +
      `The screen goes blank for a few seconds while it relaunches.`
    )) return;
    sendDisplay('restart_kiosk');
  };
  return (
    <div style={{ padding: 16, background: 'var(--sunken)', borderTop: '1px solid var(--border-soft)' }}>
      <div className="label" style={{ marginBottom: 6, display: 'flex', alignItems: 'center', gap: 8 }}>
        display
        {online && d.kiosk_alive === true && <Pill tone="live" live>kiosk running</Pill>}
        {online && d.kiosk_alive === false && <Pill tone="warn">kiosk dead</Pill>}
      </div>
      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
        <Button icon={d.on === false ? 'monitor' : 'monitor-off'} disabled={!online}
                onClick={() => sendDisplay(d.on === false ? 'on' : 'off')}>
          {d.on === false ? 'Screen on' : 'Screen off'}
        </Button>
        <Button icon="rotate-cw" disabled={!online} onClick={restartKiosk}>
          Restart kiosk
        </Button>
        {d.brightness != null && (
          <span className="mono" style={{ fontSize: 11, color: 'var(--fg-muted)' }}>
            backlight {d.brightness}%
          </span>
        )}
      </div>
      <div className="mono" style={{ fontSize: 11, color: 'var(--fg-faint)', marginTop: 6 }}>
        idle screen: {d.idle_mode || 'clock'} — change it (and the power mechanism) in the Settings tab
      </div>
    </div>
  );
};

/* ---- Command recordings for tuning (opt-in per room) -------
 * Off for every room until an admin turns it on here. While on, each
 * wake-word or follow-up command said to this satellite is kept on the
 * Domovoi server (audio + transcript) for tuning when Domovoi stops
 * listening; Settings → Command recordings plays and labels them. Turning it off
 * deletes what was kept, so both directions confirm first. The server's
 * security tier decides every call; the admin check here only picks
 * which controls to show. */
const SatCaptureControl = ({ s, fire, refresh }) => {
  const admin = useAdminSignedIn();
  const [busy, setBusy] = React.useState(false);
  // The kept-count read is Bearer-only (the cookie alone is refused since
  // 2026-10-14): asked only with the admin sign-in in this tab.
  const live = adminReloadState().live;
  const path = live ? `/api/captures?room_id=${encodeURIComponent(s.room_id)}` : null;
  const { data, refresh: refreshKept } = useApiObject(path, { quiet: true });
  // What the last toggle here set, shown until the roster (a slower read:
  // it asks every room's player) catches up — so the block never says
  // "on" right after it was turned off.
  const [justSet, setJustSet] = React.useState(null);
  React.useEffect(() => { setJustSet(null); }, [s.room_id, s.capture_commands]);
  const on = justSet !== null ? justSet : !!s.capture_commands;
  const room = data && (data.rooms || []).find((r) => r.room_id === s.room_id);
  const kept = room ? room.count : 0;
  const days = (data && data.retention_days) || 14;
  const plural = (n) => `${n} recording${n === 1 ? '' : 's'}`;

  const turnOn = async () => {
    if (!await askConfirm(
      `Record commands in ${satSaid(s)}?\n\n` +
      `Each command said in this room (after the wake word, or answering a ` +
      `follow-up question) is kept on the Domovoi server for ${days} days, the audio ` +
      `and what it heard, so admins can tune when Domovoi stops listening. ` +
      `Wake-word training, drop-in calls and chat are never kept.\n\n` +
      `Let the people who use this room know.`
    )) return;
    setBusy(true);
    try {
      await apiFetch(`/api/captures/rooms/${encodeURIComponent(s.room_id)}`, { method: 'PUT' });
      setJustSet(true);
      fire(`recording commands in ${satSaid(s)}`);
      refresh && refresh();
      refreshKept();
    } catch (e) {
      reportMutationFailure(fire, 'turn on recording', e);
    } finally { setBusy(false); }
  };

  const turnOff = async () => {
    if (!await askConfirm(
      `Stop recording in ${satSaid(s)}?\n\n` +
      (kept ? `The ${plural(kept)} kept so far will be deleted now. This can't be undone.`
            : 'Nothing kept here yet, so nothing to delete.')
    )) return;
    setBusy(true);
    try {
      const r = await apiDelete(`/api/captures/rooms/${encodeURIComponent(s.room_id)}`);
      const gone = (r && r.deleted) || 0;
      setJustSet(false);
      fire(`stopped recording in ${satSaid(s)}${gone ? ` · ${plural(gone)} deleted` : ''}`);
      refresh && refresh();
      refreshKept();
    } catch (e) {
      reportMutationFailure(fire, 'stop recording', e);
    } finally { setBusy(false); }
  };

  return (
    <div style={{ padding: 16, background: 'var(--sunken)', borderTop: '1px solid var(--border-soft)' }}>
      <div className="label" style={{ marginBottom: 6, display: 'flex', alignItems: 'center', gap: 8 }}>
        command recordings
        {on && <CaptureChip/>}
      </div>
      <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
        <div style={{ flex: '1 1 180px', fontSize: 12, color: on ? 'var(--fg)' : 'var(--fg-muted)' }}>
          {on
            ? <>on since <span className="mono">{s.capture_since ? relTime(s.capture_since) : 'just now'}</span>
                {admin && room && (
                  <span style={{ color: 'var(--fg-muted)' }}>
                    {' · '}{kept ? `${plural(kept)} · ${fmtBytes(room.bytes)}` : 'nothing kept yet'}
                  </span>
                )}</>
            : 'off · nothing said here is kept'}
        </div>
        {admin && (on ? (
          <Button icon="mic-off" disabled={busy} onClick={turnOff}>Stop and delete</Button>
        ) : (
          <Button icon="mic" disabled={busy} onClick={turnOn}>Record commands</Button>
        ))}
      </div>
      <div className="mono" style={{ fontSize: 11, color: 'var(--fg-faint)', marginTop: 6 }}>
        {admin
          ? `for tuning when domovoi stops listening · kept ${days} days · review in Settings → Command recordings`
          : 'admins turn this on or off · sign in to change it'}
      </div>
    </div>
  );
};

/* "Only reminders for this device" — which timers and reminders this
 * satellite announces. Off (the default): every room's, each named by the
 * room it was set in ("From the garage: your 10 minute timer is done").
 * On: only the ones set on this satellite. The room a timer was set in
 * always announces it. A household setting (device tier, like volume):
 * no admin check, and it works while the room is offline — it is a row
 * in the database the core reads each time something goes off. */
const SatTimerScopeControl = ({ s, fire, refresh }) => {
  const [busy, setBusy] = React.useState(false);
  // What the last change here set, until the roster (a slower read) agrees.
  const [justSet, setJustSet] = React.useState(null);
  React.useEffect(() => { setJustSet(null); }, [s.room_id, s.timers_own_only]);
  const on = justSet !== null ? justSet : !!s.timers_own_only;

  const onChange = async (e) => {
    if (busy) return;
    const next = !!(e && e.target && e.target.checked);
    setBusy(true);
    try {
      await apiFetch(`/api/satellites/${encodeURIComponent(s.room_id)}/timer-announcements`, {
        method: 'PUT', body: JSON.stringify({ own_only: next }),
      });
      setJustSet(next);
      fire(next
        ? `${satSaid(s)} now announces only its own timers and reminders`
        : `${satSaid(s)} now announces timers and reminders from every room`);
      refresh && refresh();
    } catch (err) {
      reportMutationFailure(fire, 'change timer announcements', err);
    } finally { setBusy(false); }
  };

  return (
    <div style={{ padding: 16, background: 'var(--sunken)', borderTop: '1px solid var(--border-soft)' }}>
      <div className="label" style={{ marginBottom: 6 }}>timers &amp; reminders</div>
      {/* .sat-timer-scope: a 44px target on a phone (styles.css). */}
      <label className="sat-timer-scope" style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 13,
                      cursor: busy ? 'default' : 'pointer' }}>
        <input type="checkbox" checked={on} disabled={busy} onChange={onChange}/>
        Only reminders for this device
      </label>
      <div className="mono" style={{ fontSize: 11, color: 'var(--fg-faint)', marginTop: 6 }}>
        Covers timers and reminders. Off: this room also announces the ones set in other rooms and says which room they came from. On: it announces only the ones set in this room. The room a timer or reminder was set in always announces it.
      </div>
    </div>
  );
};

/* ---- A satellite upgrade under way -------------------------------
 * The Domovoi server keeps a record per room from an upgrade request until
 * the satellite says hello again (domovoi/satellite_upgrades.py, the list
 * row's `upgrade`): `running`, then `done` (back on the new code),
 * `rolled_back` (back on its old code: the new code didn't stay up) or
 * `no_news` (never came back with an answer; a sync that fails before the
 * restart leaves it online on its old code without a word). The Upgrade
 * button locks on `running` the way Settings → About & updates locks on
 * restart_in_progress: across a reload and in every tab, and the server
 * refuses a second request meanwhile (409).
 *
 * satUpgradePresses holds THIS page's presses, room → { at, expected,
 * serverStartedMs }, kept while the drawer is closed and opened again: the
 * button locks the moment the server says yes, before any list carries the
 * record. A record started at or after the press's own is the press's. A
 * server that keeps no records (an older core) ends the press when the
 * satellite reports the expected version, or after SAT_UPGRADE_WAIT_MS. */
const satUpgradePresses = new Map();
const SAT_UPGRADE_WAIT_MS = 6 * 60 * 1000;
const SAT_UPGRADE_FINISHED = ['done', 'rolled_back', 'no_news'];

const satUpgradeView = (s, press, now = Date.now()) => {
  const rec = s && s.upgrade && typeof s.upgrade === 'object' && typeof s.upgrade.state === 'string'
    ? s.upgrade : null;
  const recMs = rec && rec.started_at ? Date.parse(rec.started_at) : NaN;
  const of = (state, r, expected, startedMs) => ({ state, running: state === 'running', rec: r, expected, startedMs });
  if (press) {
    const ours = !!rec && Number.isFinite(recMs) && press.serverStartedMs != null
      && recMs >= press.serverStartedMs - 1000;
    if (ours) return of(rec.state, rec, rec.expected_sha || press.expected, recMs);
    if (press.outcome) {
      return rec && rec.state === 'running'
        ? of('running', rec, rec.expected_sha, Number.isFinite(recMs) ? recMs : null)
        : of(press.outcome, null, press.expected, press.at);
    }
    // No record to wait for (a server that keeps none): the satellite's own
    // version says it.
    if (press.serverStartedMs == null && press.expected
        && s.status === 'online' && s.version === press.expected) {
      return of('done', null, press.expected, press.at);
    }
    // Never a word, and no record (or one long gone): stop waiting.
    if (now - press.at > SAT_UPGRADE_WAIT_MS) return of('no_news', null, press.expected, press.at);
    return of('running', null, press.expected, press.at);
  }
  if (rec) return of(rec.state, rec, rec.expected_sha, Number.isFinite(recMs) ? recMs : null);
  return of(null, null, null, null);
};

// "1:05"
const satUpgradeClock = (ms) => {
  const sec = Math.max(0, Math.floor(ms / 1000));
  return `${Math.floor(sec / 60)}:${String(sec % 60).padStart(2, '0')}`;
};

// How an upgrade ended, in a sentence (the toast) or a line (the drawer).
const satUpgradeOutcome = (room, v, { line = false } = {}) => {
  const to = v.expected || 'the new code';
  if (v.state === 'done') return line ? `upgraded to ${to}` : `${room} upgraded — now on ${to}`;
  const back = v.rec && v.rec.back_sha;
  if (v.state === 'rolled_back') {
    return `${line ? 'came back' : `${room} came back`} on its old code${back ? ` (${back})` : ''}: the new code didn’t stay up, so it rolled back — its Logs tab says why`;
  }
  if (v.state === 'no_news') {
    return `${line ? 'didn’t' : `${room} didn’t`} come back on ${to} in time — if it still shows its old version, the sync failed before the restart; its Logs tab says why`;
  }
  return '';
};

/* ---- The room's voice (drawer · overview) ------------------------ */
/* What "switch to Norman's voice" said in the room does, from here
 * (POST /api/satellites/{room}/voice, admin): a Pi is sent the change, says
 * the confirmation in the new voice and reports it back (online only: it
 * keeps the choice itself); a phone in room mode has the server keep it
 * (`voice_on_server`), offline too, and may go back to the server's own
 * voice. A voice that isn't downloaded is listed, marked as Settings →
 * Voices marks it, and can't be picked: the room would speak in the
 * fallback voice under its name. */
const RoomVoicePicker = ({ s, fire, refresh }) => {
  const admin = useAdminSignedIn();
  // refetchOnAuth: a list read before the sign-in landed came back empty.
  const { items: registry } = useApiList('/api/voices', { quiet: true, refetchOnAuth: true });
  const { data: shipped } = useApiObject('/api/voice', { quiet: true, refetchOnAuth: true });
  const { data: sampleInfo } = useApiObject('/api/voice/samples', { quiet: true, refetchOnAuth: true });
  const [busy, setBusy] = React.useState(false);

  const onServer = !!s.voice_on_server;
  const online = s.status === 'online';
  const changeable = onServer || (online && satCan(s, 'voice'));
  const rows = Array.isArray(registry) ? registry : [];
  const defaultName = (rows.find(v => v.is_default) || {}).name;
  const options = rows.map(v => ({
    name: v.name,
    ready: v.sample === 'voice' && !v.problem,
    why: v.problem ? 'can’t speak here' : 'not downloaded yet',
  }));
  // The voices Domovoi ships that the registry hasn't got yet.
  for (const v of (shipped && Array.isArray(shipped.voices) ? shipped.voices : [])) {
    if (rows.some(r => r.model_ref === v.id) || options.some(o => o.name === v.name)) continue;
    options.push({ name: v.name, ready: sampleInfo?.samples?.[v.id] === 'voice', why: 'not downloaded yet' });
  }
  const current = s.voice || '';
  if (current && !options.some(o => o.name === current)) options.push({ name: current, ready: false, why: 'not in the registry' });
  const serverLabel = `the server’s voice${defaultName ? ` (${defaultName})` : ''}`;

  const label = (
    <span className="mono" style={{ color: s.voice ? 'var(--fg)' : 'var(--fg-faint)' }}>{s.voice || serverLabel}</span>
  );
  // No registry (not loaded, or unreadable): nothing to offer honestly.
  if (!changeable || !admin || rows.length === 0) {
    const why = !admin ? 'sign in as an admin to change it here, or say “switch to <name>’s voice” in the room'
      : !changeable ? 'the room keeps its own voice: change it while the room is online'
      : 'say “switch to <name>’s voice” in the room to change it';
    return <div title={why}>{label}</div>;
  }

  const pick = async (value) => {
    if (value === current) return;
    setBusy(true);
    try {
      const res = await apiPost(`/api/satellites/${encodeURIComponent(s.room_id)}/voice`, { voice: value || null });
      const spoken = res?.voice || serverLabel;
      fire(res?.kept_on === 'device'
        ? `${satSaid(s)} switches to ${spoken}: it says so in the new voice`
        : `${satSaid(s)} now speaks as ${spoken}${online ? '' : ' (from its next connection)'}`);
      if (refresh) refresh();
    } catch (e) {
      reportMutationFailure(fire, 'change the voice', e);
    } finally { setBusy(false); }
  };

  return (
    <div style={{ display: 'flex', alignItems: 'center', gap: 8, minWidth: 0 }}>
      <select aria-label={`${satSaid(s)}’s voice`} value={current} disabled={busy}
              onChange={e => pick(e.target.value)}
              title={onServer ? 'kept on the server for this room: it applies offline too'
                              : 'the room keeps it: it says the change in the new voice'}
              style={{ flex: 1, minWidth: 0, maxWidth: 260, font: 'inherit', fontSize: 12, height: 28, padding: '0 6px',
                       borderRadius: 'var(--r-sm)', border: '1px solid var(--border)',
                       background: 'var(--card)', color: 'var(--fg)', boxShadow: 'var(--inner-highlight)' }}>
        {(onServer || !current) && <option value="" disabled={!onServer}>{serverLabel}</option>}
        {options.map(o => (
          <option key={o.name} value={o.name} disabled={!o.ready && o.name !== current}>
            {o.ready ? o.name : `${o.name} · ${o.why}`}
          </option>
        ))}
      </select>
      {busy && <Icon name="loader" size={14}/>}
    </div>
  );
};

// The kids' rooms (1.6.0) by id → name, for the drop-in picker: a call
// can't reach one (the server refuses with `kids_room`), so the picker
// leaves them out and the refusal is said in words. Admin read; without
// it the map is empty and the server's refusal is still put in words.
const useKidsRoomNames = () => {
  const admin = useAdminSignedIn();
  const { data } = useApiObject(admin ? '/api/kids-rooms' : null, { quiet: true });
  return React.useMemo(() => {
    const out = {};
    for (const r of (data && data.rooms) || []) out[r.room_id] = r.name || r.room_id;
    return out;
  }, [data]);
};

// The server's `kids_room` refusal of a drop-in, in words.
const kidsRoomRefusal = (names, ids) => {
  const hit = ids.find((id) => names[id]);
  const who = hit ? names[hit] : ids.length > 1 ? 'One of these rooms' : ids[0];
  return `${hit || ids.length === 1 ? `The ${who}` : who} is a kids’ room. Only its parents or an admin can listen in, from the phone app.`;
};

const OverviewBody = ({ s, sats, fire, onClose, refresh }) => {
  const waiting = s.status === 'waiting';
  const [msg, setMsg] = React.useState('');
  const [peer, setPeer] = React.useState('');
  const kidsNames = useKidsRoomNames();
  const np = s.now_playing;
  // Offline: nothing reaches the room, so no song is shown as playing in it
  // (S2-14). Paused stays: the queue is where it was.
  const roomOnline = s.status === 'online';
  const playing = roomOnline && np?.state === 'play' && np.song;
  const unheard = !roomOnline && np?.state === 'play' && !!np.song;
  const songDur = np?.song?.duration_sec ?? 0;

  // What this device declared (S0). A Pi sends no list: all true, as before.
  const canAnnounce = satCan(s, 'announce_after_session_end');
  const notOffered = satBoardLabel(s) ? `this ${satBoardLabel(s)}` : 'this device';

  const sendAnnounce = async () => {
    if (!msg.trim()) {
      fire('type a message first');
      return;
    }
    if (s.status !== 'online') {
      fire(`${satSaid(s)} is offline`);
      return;
    }
    try {
      // The server returns a 200 with `announced_to: []` when
      // the WS to this room is dead under the active-sessions map.
      // Inspect that to give an honest toast.
      const result = await apiPost(`/api/satellites/${encodeURIComponent(s.room_id)}/announce`, { message: msg });
      const delivered = Array.isArray(result?.announced_to) ? result.announced_to : [];
      if ((result?.after_call || []).includes(s.room_id)) {
        watchHeldAnnouncements(result?.held);
        fire(`${satSaid(s)} is on a call. It will be said when the call ends, within 30 minutes`);
        setMsg('');
        return;
      }
      if (delivered.includes(s.room_id)) {
        fire(`announced to ${satSaid(s)}`);
      } else {
        fire(`${satSaid(s)} accepted the request but didn't play — connection may be dead`);
      }
      setMsg('');
    } catch (e) {
      reportMutationFailure(fire, 'announce', e);
    }
  };

  // Drop-in: eligible peers are OTHER rooms that are online, AEC-capable
  // (full_duplex), and not already in a call. The server re-checks all
  // of this and refuses with a clear reason, but pre-filtering keeps the
  // dropdown honest.
  // A kids' room is never offered: only its parents or an admin reach it,
  // by listening in from the phone app.
  const peers = (sats || []).filter(
    p => p.room_id !== s.room_id && p.status === 'online' && p.full_duplex && !p.in_call_with && !p.ringing_person
      && !kidsNames[p.room_id]
  );
  const startDropIn = async () => {
    if (!peer) { fire('pick a room to drop in on'); return; }
    if (s.status !== 'online') { fire(`${satSaid(s)} is offline`); return; }
    try {
      await apiPost(`/api/satellites/${encodeURIComponent(s.room_id)}/dropin/start`, { target_room: peer });
      fire(`dropping in: ${satSaid(s)} → ${peer}`);
      setPeer('');
    } catch (e) {
      if (e && e.detail && e.detail.detail === 'kids_room') {
        fire(kidsRoomRefusal(kidsNames, [peer, s.room_id]), { tone: 'warn' });
        return;
      }
      if (e && e.detail && e.detail.detail === 'target_muted' && e.detail.message) {
        fire(e.detail.message, { tone: 'warn' });
        return;
      }
      if (e && e.detail && e.detail.detail === 'log_unavailable') {
        fire('The call didn’t connect, because it couldn’t be saved in the call log.', { tone: 'warn' });
        return;
      }
      reportMutationFailure(fire, 'drop-in', e);
    }
  };
  const hangUp = async () => {
    try {
      await apiPost(`/api/satellites/${encodeURIComponent(s.room_id)}/dropin/end`, {});
      fire(`hung up ${satSaid(s)}`);
    } catch (e) {
      reportMutationFailure(fire, 'hang up', e);
    }
  };

  return (
    <>
      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', borderBottom: '1px solid var(--border-soft)' }}>
        <div style={{ padding: '14px 16px', borderRight: '1px solid var(--border-soft)' }}>
          <div className="label">last heard from</div>
          <div style={{ fontSize: 16, fontWeight: 600, marginTop: 2 }}>{s.status === 'online' ? 'active now' : satLastSeen(s) ? relTime(satLastSeen(s)) : 'never'}</div>
          <div className="mono" style={{ fontSize: 11, color: 'var(--fg-muted)', marginTop: 2 }}>
            {satLastSeen(s) ? new Date(satLastSeen(s)).toISOString().replace('T',' ').slice(0,16) + ' UTC' : '—'}
          </div>
        </div>
        <div className="sat-nowplaying" style={{ padding: '14px 16px', minWidth: 0 }}>
          <div className="label">now playing</div>
          {unheard ? (
            <div className="sat-nowplaying-unheard" style={{ fontSize: 13, marginTop: 4, color: 'var(--fg-muted)' }}>
              Nothing: the room is offline, so its music isn’t reaching it.
            </div>
          ) : playing || (np?.state === 'pause' && np.song) ? (
            <>
              <div style={{ fontSize: 13, marginTop: 4, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                <strong style={{ fontWeight: 500 }}>{np.song.title || np.song.file?.split('/').pop() || 'unknown'}</strong>
                {np.song.artist && <span style={{ color: 'var(--fg-muted)' }}> · {np.song.artist}</span>}
              </div>
              <div className="mono" style={{ fontSize: 11, color: 'var(--fg-faint)', marginTop: 2 }}>
                {fmtDur(np.elapsed_sec)}{songDur ? ` / ${fmtDur(songDur)}` : ''}
              </div>
              {/* The room's whole queue, a tap away (P5): the queue panel
                  aimed at this room, or the Music page's Room queue. */}
              <button type="button" className="q-link" onClick={() => satOpenQueue(s.room_id)}>
                <Icon name="list-music" size={13}/> open queue
              </button>
              {s.sat_type === 'video' && (
                <div style={{ display: 'flex', gap: 2, marginTop: 4 }}>
                  <IconButton name={np.state === 'play' ? 'pause' : 'play'}
                              title={np.state === 'play' ? 'pause' : 'resume'}
                              onClick={async () => {
                                try { await apiPost(`/api/music/${np.state === 'play' ? 'pause' : 'resume'}/${encodeURIComponent(s.room_id)}`); }
                                catch (e) { reportMutationFailure(fire, np.state === 'play' ? 'pause' : 'resume', e); }
                              }}/>
                  <IconButton name="skip-forward" title="skip"
                              onClick={async () => {
                                try { await apiPost(`/api/music/skip/${encodeURIComponent(s.room_id)}`); }
                                catch (e) { reportMutationFailure(fire, 'skip', e); }
                              }}/>
                  <IconButton name="square" title="stop"
                              onClick={async () => {
                                try { await apiPost(`/api/music/stop/${encodeURIComponent(s.room_id)}`); }
                                catch (e) { reportMutationFailure(fire, 'stop', e); }
                              }}/>
                </div>
              )}
            </>
          ) : (
            <div style={{ fontSize: 12, color: 'var(--fg-faint)', marginTop: 4 }}>nothing playing</div>
          )}
        </div>
      </div>

      {/* What the room's Up next plays after this (P4): its next few picks,
          why each was picked, tap to play one now; the whole queue is a tap
          away. Nothing when the room has no Up next. */}
      {(playing || (np?.state === 'pause' && np.song)) && typeof RoomUpNext === 'function' && (
        <RoomUpNext roomId={s.room_id} limit={3} className="sat-upnext"
                    onOpenQueue={() => satOpenQueue(s.room_id)}/>
      )}

      {s.sat_type === 'video' && satCan(s, 'display') && <VideoControls s={s} fire={fire}/>}

      <div style={{ padding: 16, background: 'var(--sunken)', borderTop: '1px solid var(--border-soft)' }}>
        <div className="label" style={{ marginBottom: 6 }}>announce to {s.room_id}</div>
        {!canAnnounce && (
          <div className="mono sat-not-offered">{notOffered} doesn't take announcements — timers and reminders aren't spoken there</div>
        )}
        <div style={{ display: 'flex', gap: 8 }}>
          <input value={msg} onChange={e => setMsg(e.target.value)}
                 onKeyDown={e => { if (e.key === 'Enter') sendAnnounce(); }}
                 placeholder={`speak in the ${satSaid(s)} room…`}
                 disabled={s.status !== 'online' || !canAnnounce}
                 style={{ flex: 1, font: 'inherit', fontSize: 13, height: 32, padding: '0 10px',
                          borderRadius: 'var(--r-sm)', border: '1px solid var(--border)',
                          background: 'var(--card)', color: 'var(--fg)', boxShadow: 'var(--inner-highlight)' }}/>
          <Button variant="primary" icon="send" disabled={!msg.trim() || s.status !== 'online' || !canAnnounce} onClick={sendAnnounce}>
            send
          </Button>
        </div>
      </div>

      <SatTimerScopeControl s={s} fire={fire} refresh={refresh}/>

      <div style={{ padding: 16, background: 'var(--sunken)', borderTop: '1px solid var(--border-soft)' }}>
        <div className="label" style={{ marginBottom: 6 }}>drop in</div>
        {s.in_call_with ? (
          <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
            <Pill tone="live" live>in call with {s.in_call_with}</Pill>
            <Button icon="x" onClick={hangUp}>Hang up</Button>
          </div>
        ) : s.ringing_person ? (
          <div className="sat-ringing" style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
            <Pill tone="live" live>calling someone…</Pill>
            <Button icon="x" onClick={hangUp}>Hang up</Button>
          </div>
        ) : !s.mic_enabled ? (
          <div className="mono" style={{ fontSize: 11, color: 'var(--fg-faint)' }}>
            no microphone on this device — voice input is off
          </div>
        ) : !s.full_duplex ? (
          <div className="mono" style={{ fontSize: 11, color: 'var(--fg-faint)' }}>
            this room's mic can't do drop-in — it needs an echo-cancelling array (XVF3800)
          </div>
        ) : kidsNames[s.room_id] ? (
          <div className="kids-no-dropin" style={{ fontSize: 12, color: 'var(--fg-muted)' }}>
            This is a kids’ room, so drop-in calls can’t start here. Its parents or an admin can listen in, from the phone app.
          </div>
        ) : (
          <div style={{ display: 'flex', gap: 8 }}>
            <select value={peer} onChange={e => setPeer(e.target.value)}
                    disabled={s.status !== 'online' || peers.length === 0}
                    style={{ flex: 1, font: 'inherit', fontSize: 13, height: 32, padding: '0 8px',
                             borderRadius: 'var(--r-sm)', border: '1px solid var(--border)',
                             background: 'var(--card)', color: 'var(--fg)', boxShadow: 'var(--inner-highlight)' }}>
              <option value="">{peers.length ? 'choose a room…' : 'no eligible rooms'}</option>
              {peers.map(p => <option key={p.room_id} value={p.room_id}>{p.room_id}</option>)}
            </select>
            <Button variant="primary" icon="phone" disabled={!peer || s.status !== 'online'} onClick={startDropIn}>
              Start
            </Button>
          </div>
        )}
        <div className="mono" style={{ fontSize: 11, color: 'var(--fg-faint)', marginTop: 6 }}>
          live two-way audio — say "hang up" or use the button to end
        </div>
        {typeof window.RoomCallHistory === 'function' && <window.RoomCallHistory room={s.room_id}/>}
      </div>

      <div style={{ padding: '12px 16px', display: 'grid', gridTemplateColumns: '110px 1fr', rowGap: 8, fontSize: 12, borderBottom: '1px solid var(--border-soft)' }}>
        <div className="label">room id</div>
        <div className="mono" style={{ userSelect: 'all' }}>{s.room_id}</div>
        <div className="label">voice</div>
        <RoomVoicePicker s={s} fire={fire} refresh={refresh}/>
        <div className="label">room</div>
        <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
          <span className="mono" style={{ color: s.room_label ? 'var(--fg)' : 'var(--fg-faint)' }}>
            {s.room_label || 'ungrouped'}
          </span>
          <IconButton name="pencil" title="edit room label" onClick={async () => {
            const v = await askPrompt('Room label (empty to clear):', { value: s.room_label || '', confirmLabel: 'Save' });
            if (v === null) return;
            try {
              await apiPatch(`/api/satellites/${encodeURIComponent(s.room_id)}`, { room_label: v.trim() || null });
              fire(v.trim() ? `labeled ${s.room_id} as "${v.trim()}"` : `cleared ${s.room_id}'s room label`);
              refresh && refresh();
            } catch (e) {
              reportMutationFailure(fire, 'label update', e);
            }
          }}/>
        </div>
        <div className="label">mpd ports</div>
        <div className="mono">{s.mpd_ports ? <>control :{s.mpd_ports.control} · http :{s.mpd_ports.http}</> : <span style={{ color: 'var(--fg-faint)' }}>not provisioned yet</span>}</div>
        <div className="label">stream</div>
        <div className="mono" style={{ color: 'var(--fg-muted)' }}>{np?.stream_url || (s.mpd_ports ? `(http :${s.mpd_ports.http})` : '—')}</div>
      </div>
    </>
  );
};

/* ---- One satellite's maintenance (room drawer · Satellites tab) -------
 * Restart, Upgrade satellite, Reset pairing and Remove / Retire, for the
 * device `s` (its row, room_id = the satellite's id: the device routes
 * take a satellite id, domovoi/main.py _live_device). The upgrade lock is
 * the server's record (satUpgradeView), one at a time per device. */
const SatMaintenance = ({ s, fire, onClose, refresh }) => {
  const waiting = s.status === 'waiting';
  // Its name in sentences: the name it was given, else its id.
  const who = s.name || s.room_id;
  // The server's current git SHA. A satellite whose last-synced SHA
  // (s.version) differs is running older code and can be upgraded in place.
  // A null s.version (a Pi that has never reported a synced SHA — e.g. one
  // updated by hand, predating its first UI upgrade) is treated as UNKNOWN,
  // not behind, so we don't nag with a false "needs upgrade" pill.
  const { data: coreVer } = useApiObject('/api/config/version');
  const coreSha = coreVer && coreVer.sha;
  // Behind the server: the server's health says so (domovoi/room_health.py);
  // a row without it (a satellite in no room yet) compares versions as before.
  const needsUpgrade = s.health
    ? (s.health.reasons || []).some(r => r.code === 'needs_upgrade')
    : !!(coreSha && s.version && s.version !== coreSha);
  // The Upgrade button is enabled whenever the room is online and NOT known to
  // be up to date — i.e. unknown-version (bootstrap the first UI upgrade so the
  // Pi starts reporting its synced SHA) OR a confirmed mismatch. Only a
  // known-equal version disables it. Without the bootstrap case, a hand-updated
  // Pi (which reports no version yet) could never trigger its first UI upgrade.
  const upToDate = !!(coreSha && s.version && s.version === coreSha);
  // What this device declared (S0). A Pi sends no list: all true, as before.
  const canRestart = satCan(s, 'restart');
  const canUpgrade = satCan(s, 'code_sync');
  const notOffered = satBoardLabel(s) ? `this ${satBoardLabel(s)}` : 'this device';

  // The upgrade under way, if any (satUpgradeView above): this page's
  // press, or the server's record — what a reload or another tab sees.
  const [press, setPress] = React.useState(() => satUpgradePresses.get(s.room_id) || null);
  React.useEffect(() => { setPress(satUpgradePresses.get(s.room_id) || null); }, [s.room_id]);
  // The press in flight: the confirm said yes, the server hasn't answered
  // (a sign-in prompt may stand in between).
  const [asking, setAsking] = React.useState(false);
  const [upgradeErr, setUpgradeErr] = React.useState(null);
  const [nowMs, setNowMs] = React.useState(() => Date.now());
  const upView = satUpgradeView(s, press, nowMs);
  const upgrading = upView.running;
  // While it runs: the clock, and a fresh list every few seconds — the
  // satellite drops off and comes back, and that answer ends the wait.
  const refreshRef = React.useRef(refresh);
  refreshRef.current = refresh;
  React.useEffect(() => {
    if (!upgrading) return undefined;
    const tick = setInterval(() => setNowMs(Date.now()), 1000);
    const poll = setInterval(() => {
      try { if (refreshRef.current) refreshRef.current(); } catch { /* the next tick */ }
    }, 3000);
    return () => { clearInterval(tick); clearInterval(poll); };
  }, [upgrading]);
  // The wait is over: say how it went, once, and forget the press (the
  // server's record, when there is one, keeps saying it for a while).
  const lastUpState = React.useRef(upView.state);
  React.useEffect(() => {
    const was = lastUpState.current;
    lastUpState.current = upView.state;
    if (was !== 'running' || !SAT_UPGRADE_FINISHED.includes(upView.state)) return;
    fire(satUpgradeOutcome(who, upView));
    if (!press) return;
    if (upView.rec) {
      satUpgradePresses.delete(s.room_id);
      setPress(null);
    } else {
      // No record says it (an older server): the press keeps the outcome.
      const settled = { ...press, outcome: upView.state };
      satUpgradePresses.set(s.room_id, settled);
      setPress(settled);
    }
  }, [upView.state]);

  const restartSat = async () => {
    if (upgrading) { fire(`${who} is upgrading — it restarts itself when the new code is in`); return; }
    if (s.status !== 'online') { fire(`${who} is offline`); return; }
    if (!await askConfirm(`Restart ${who}? It'll drop offline for a few seconds while the service bounces.`)) return;
    try {
      await apiPost(`/api/satellites/${encodeURIComponent(s.room_id)}/restart`, {});
      fire(`restarting ${who}…`);
    } catch (e) {
      reportMutationFailure(fire, 'restart', e);
    }
  };

  const upgradeSat = async () => {
    if (upgrading || asking) return;
    if (s.status !== 'online') { fire(`${who} is offline`); return; }
    if (!await askConfirm(
      `Upgrade ${who} to ${coreSha || 'the latest domovoi code'}?\n\n` +
      `It pulls the new room software from the Domovoi server, backs up its current ` +
      `tree, and restarts. ${SAT_UPGRADE_EFFECT}\n\n` +
      `Some updates finish at the next boot: if the Health section of its Settings tab then says ` +
      `"reboot needed", unplug it for a few seconds and plug it back in.`
    )) return;
    setUpgradeErr(null);
    setAsking(true);
    try {
      const res = await apiPost(`/api/satellites/${encodeURIComponent(s.room_id)}/upgrade`, {});
      // Locked from here until the satellite is back (satUpgradeView).
      const rec = res && res.upgrade;
      const startedMs = rec && rec.started_at ? Date.parse(rec.started_at) : NaN;
      const p = { at: Date.now(), expected: (res && res.expected_sha) || coreSha || null,
                  serverStartedMs: Number.isFinite(startedMs) ? startedMs : null };
      satUpgradePresses.set(s.room_id, p);
      setPress(p);
      setNowMs(Date.now());
      fire(`upgrading ${who}…`);
      try { refresh && refresh(); } catch { /* the poll catches up */ }
    } catch (e) {
      // Refused, failed or cancelled: the button stays offered, and says why.
      const msg = reportMutationFailure(fire, 'upgrade', e);
      if (msg) setUpgradeErr(msg);
      // 409: one is already under way (another tab, the app): the list says so.
      if (e && e.status === 409) { try { refresh && refresh(); } catch { /* next poll */ } }
    } finally {
      setAsking(false);
    }
  };

  // Reset pairing (V002): delete this room's pairing row so the next
  // connect re-pairs trust-on-first-use. Needed after re-flashing a Pi or
  // moving a room to a new device (the old token no longer matches). Works
  // whether or not the room is online — the pairing lives in the DB.
  const resetPairing = async () => {
    if (!await askConfirm(
      `Reset pairing for ${satSaid(s)}?\n\n` +
      `The next device that connects as this room will re-pair and take it ` +
      `over. Do this after re-flashing the Pi or moving the room to a new ` +
      `device — otherwise leave it alone, since it lets a new device claim ` +
      `the room.`
    )) return;
    try {
      const r = await apiPost(`/api/satellites/${encodeURIComponent(s.room_id)}/pairing/reset`, {});
      fire(r && r.reset ? `pairing reset for ${satSaid(s)}` : `${satSaid(s)} had no pairing to reset`);
    } catch (e) {
      reportMutationFailure(fire, 'reset pairing', e);
    }
  };

  return (
    <>
      <div style={{ padding: 16, background: 'var(--sunken)', borderTop: '1px solid var(--border-soft)' }}>
        <div className="label" style={{ marginBottom: 6, display: 'flex', alignItems: 'center', gap: 8 }}>
          maintenance
          {needsUpgrade && canUpgrade && <Pill tone="warn">needs upgrade</Pill>}
        </div>
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
          {/* Nothing else restarts it mid-upgrade: a restart during the sync
              would leave a half-copied tree with no rollback armed. */}
          <Button icon="refresh-cw" disabled={upgrading || s.status !== 'online' || !canRestart} onClick={restartSat}
                  title={upgrading ? 'it restarts itself when the new code is in' : undefined}>
            Restart satellite
          </Button>
          <Button variant={needsUpgrade && canUpgrade ? 'primary' : 'secondary'} icon="download-cloud"
                  disabled={upgrading || asking || s.status !== 'online' || upToDate || !canUpgrade}
                  title={upgrading ? 'an upgrade is under way — this unlocks when the satellite is back' : undefined}
                  onClick={upgradeSat}>
            {upgrading || asking ? 'Upgrading…' : 'Upgrade satellite'}
          </Button>
          <Button icon="shield-off" disabled={!(s.pairing && s.pairing.paired)} onClick={resetPairing}>
            Reset pairing
          </Button>
          {waiting && (
            <Button icon="trash-2" onClick={async () => {
              if (!await askConfirm(
                `Remove ${satSaid(s)}?\n\nThis deletes the adopted-but-never-connected room and its ` +
                `preseeded pairing. Do this if the device was unplugged mid-setup or adopted by mistake.`
              )) return;
              try {
                await apiDelete(`/api/satellites/${encodeURIComponent(s.room_id)}`);
                fire(`removed ${satSaid(s)}`);
                onClose && onClose();
                refresh && refresh();
              } catch (e) {
                reportMutationFailure(fire, 'remove', e);
              }
            }}>
              Remove
            </Button>
          )}
          {/* A room that HAS connected. Retiring it is what frees the name:
              until every one of these rows is gone, the setup portal and the
              adopt flow both reject the name as taken, and a decommissioned
              satellite holds its room forever. Offline only - the server
              refuses to retire a room out from under a live device. */}
          {!waiting && s.status !== 'online' && (
            <Button icon="trash-2" onClick={async () => {
              if (!await askConfirm(
                `Retire ${satSaid(s)}?\n\n` +
                `Frees the name so a new room device can use it. Removes this room's ` +
                `pairing, any pending approval, and its music instance.\n\n` +
                `Saved playlists for the room and conversation history are kept.`
              )) return;
              try {
                await apiDelete(`/api/satellites/${encodeURIComponent(s.room_id)}?purge=true`);
                fire(`retired ${satSaid(s)} - the name is free again`);
                onClose && onClose();
                refresh && refresh();
              } catch (e) {
                reportMutationFailure(fire, 'retire', e);
              }
            }}>
              Retire satellite
            </Button>
          )}
        </div>
        {upgrading && (
          <div className="sat-upgrade-progress" style={{ fontSize: 12, color: 'var(--fg-muted)', marginTop: 8 }}>
            {s.status === 'online'
              ? `Syncing its code${upView.expected ? ` to ${upView.expected}` : ''} from the Domovoi server…`
              : 'Restarting into the new code…'}
            {upView.startedMs != null && (
              <span className="mono" style={{ marginLeft: 6, color: 'var(--fg-faint)' }}>
                {satUpgradeClock(nowMs - upView.startedMs)}
              </span>
            )}
            <div style={{ fontSize: 11, color: 'var(--fg-faint)', marginTop: 2 }}>
              It drops offline while it restarts. This unlocks when it is back on the new
              code, usually within a couple of minutes.
            </div>
          </div>
        )}
        {!upgrading && SAT_UPGRADE_FINISHED.includes(upView.state) && (
          <div className="sat-upgrade-result" data-state={upView.state}
               style={{ fontSize: 12, marginTop: 8,
                        color: upView.state === 'done' ? 'var(--ok-ink)' : 'var(--warn-ink)' }}>
            {satUpgradeOutcome(who, upView, { line: true })}
          </div>
        )}
        {upgradeErr && !upgrading && (
          <div className="sat-upgrade-error" style={{ fontSize: 12, color: 'var(--err-ink)', marginTop: 8 }}>
            {upgradeErr}
          </div>
        )}
        {canRestart && canUpgrade ? (
          <div className="mono" style={{ fontSize: 11, color: 'var(--fg-faint)', marginTop: 6 }}>
            restart bounces domovoi-satellite.service · upgrade syncs room software to {coreSha || 'the Domovoi server'} then restarts · reset pairing lets a re-flashed / new device re-pair as this room
          </div>
        ) : (
          <div className="mono sat-not-offered" style={{ marginTop: 6 }}>
            {notOffered} {!canRestart && !canUpgrade ? 'restarts and updates itself' : !canRestart ? 'restarts itself' : 'updates itself'} — it didn't offer {[!canRestart && 'restart', !canUpgrade && 'code sync'].filter(Boolean).join(' or ')} · reset pairing lets a new device re-pair as this room
          </div>
        )}
      </div>
    </>
  );
};

const RoomSessionsBody = ({ room }) => {
  const { items: sessions, loading } = useApiList(`/api/satellites/${encodeURIComponent(room)}/sessions?limit=100`);
  const { items: convos, reread } = useApiList(`/api/satellites/${encodeURIComponent(room)}/conversations?limit=300`);
  useSatPendingRefresh(convos, reread);
  if (loading && sessions.length === 0)
    return <div style={{ padding: 40, textAlign: 'center', fontSize: 12, color: 'var(--fg-muted)' }}>loading sessions…</div>;
  if (sessions.length === 0) return <Empty glyph="sleeping" title="no sessions in this room"/>;
  return <div>{sessions.map(s => (
    <SatSessionRow key={s.id} session={s} turns={convos.filter(c => c.session_id === s.id)}/>
  ))}</div>;
};

const RoomConversationsBody = ({ room }) => {
  const [q, setQ] = React.useState('');
  const { items: all, loading, error, reread } = useApiList(`/api/satellites/${encodeURIComponent(room)}/conversations?limit=300`);
  useSatPendingRefresh(all, reread);
  const filtered = all.filter(c => !q || ((c.user_text || '') + ' ' + (c.assistant_text || '')).toLowerCase().includes(q.toLowerCase()));
  const several = severalWakeWords(all);
  if (loading && all.length === 0)
    return <div style={{ padding: 40, textAlign: 'center', fontSize: 12, color: 'var(--fg-muted)' }}>loading conversations…</div>;
  if (error && error.deviceTokenRequired && all.length === 0)
    return <PairedOnlyEmpty what="what was said in this room"/>;
  return (
    <>
      <div style={{ padding: '12px 16px', borderBottom: '1px solid var(--border-soft)', display: 'flex', alignItems: 'center', gap: 10 }}>
        <div style={{ position: 'relative', flex: 1, maxWidth: 320 }}>
          <input value={q} onChange={e => setQ(e.target.value)} placeholder="search this room…"
                 style={{ font: 'inherit', fontSize: 13, width: '100%', height: 30, padding: '0 10px 0 28px',
                          borderRadius: 'var(--r-sm)', border: '1px solid var(--border)',
                          background: 'var(--card)', color: 'var(--fg)', boxShadow: 'var(--inner-highlight)' }}/>
          <span style={{ position: 'absolute', left: 9, top: 8, color: 'var(--fg-subtle)', pointerEvents: 'none' }}>
            <Icon name="search" size={13}/>
          </span>
        </div>
        <span className="mono" style={{ marginLeft: 'auto', fontSize: 11, color: 'var(--fg-faint)' }}>
          {filtered.length} of {all.length}
        </span>
      </div>
      {filtered.length === 0
        ? <Empty glyph="sleeping" title="nothing said in this room" sub={q ? `q = “${q}”` : 'the room has been quiet'}/>
        : <div>{filtered.map(c => <SatConversationTurn key={c.id} c={c} showWake={several}/>)}</div>}
    </>
  );
};

const RoomNotesBody = ({ room }) => {
  const { items: notes, loading, error } = useApiList(`/api/satellites/${encodeURIComponent(room)}/notes`);
  if (loading && notes.length === 0)
    return <div style={{ padding: 40, textAlign: 'center', fontSize: 12, color: 'var(--fg-muted)' }}>loading notes…</div>;
  if (error && error.deviceTokenRequired && notes.length === 0)
    return <PairedOnlyEmpty what="the notes taken in this room"/>;
  if (notes.length === 0)
    return <Empty glyph="sleeping" title="no notes from this room" sub="say: domovoi, jot this down — …"/>;
  return (
    <div>
      {notes.map(n => (
        <div key={n.id} style={{ padding: '14px 16px', borderTop: '1px solid var(--border-soft)' }}>
          <div className="mono" style={{ fontSize: 11, color: 'var(--fg-faint)', marginBottom: 4 }}>
            {relTime(n.captured_at)} · #{n.id}
          </div>
          <div style={{ fontSize: 13, lineHeight: 1.55 }}>{n.body}</div>
        </div>
      ))}
    </div>
  );
};

/* A reminder whose words the server held back: this browser holds no
 * household credential (rule M1). Pair it, or sign in, to read them. */
const SatTimerWordsHidden = 'reminder (words hidden)';

// What a fired timer or reminder is called in the "recently fired" list.
// A reminder's words stay off a shared screen (the kitchen tablet), as on
// Home and the alert cards.
const SatTimerFireTitle = (f, shared) => {
  if (f.is_reminder) {
    if (shared) return 'reminder';
    return f.masked ? SatTimerWordsHidden : (f.message || 'reminder');
  }
  if (f.label) return `${f.label} timer`;
  const total = (Date.parse(f.due_at) - Date.parse(f.created_at)) / 1000;
  if (!(total > 0)) return 'timer';
  return total < 90 ? `${Math.round(total)}s timer` : `${Math.round(total / 60)} min timer`;
};

/* What went off that was SET in this room lately (fire history, V018),
 * and where it was heard. Nothing when the server keeps no history. A
 * browser with no household credential is served only the last 10
 * minutes (rule F1), so on an unpaired screen the list is short. */
const SatTimerFiredList = ({ room }) => {
  const shared = useSharedScreen();
  // Masked and cut to 10 minutes without a household credential (rules
  // M1/F1): re-read when one arrives or goes.
  const { data } = useApiObject(`/api/timers/fires?room_id=${encodeURIComponent(room)}&limit=10`,
                                { eventTypes: ['timer_fires.changed'], quiet: true, refetchOnAuth: true });
  const fires = (data && Array.isArray(data.fires)) ? data.fires : [];
  if (!fires.length) return null;
  return (
    <div className="sat-timer-fired" style={{ padding: '12px 16px', borderTop: '1px solid var(--border-soft)' }}>
      <div className="label" style={{ marginBottom: 6 }}>recently fired here</div>
      {fires.map((f) => (
        <div key={f.id} className="sat-timer-fired-row mono" data-fire={f.id}
             style={{ fontSize: 12, color: 'var(--fg-muted)', padding: '3px 0', overflowWrap: 'anywhere' }}>
          {`fired ${relTime(f.fired_at)} · ${SatTimerFireTitle(f, shared)} · ${f.summary || ''}`}
        </div>
      ))}
    </div>
  );
};

// A running timer's label cell. A reminder's label holds its words, so on
// a shared screen it reads "reminder", like everywhere else there.
const SatTimerRowLabel = (t, shared) => {
  if (t.masked) return SatTimerWordsHidden;
  if (t.is_reminder && shared) return 'reminder';
  return t.label || (t.is_reminder ? t.message : '—');
};

const RoomTimersBody = ({ room, fire }) => {
  const shared = useSharedScreen();
  // A reminder's words answer to a household credential (rule M1):
  // re-read when one arrives or goes.
  const { items: rows, loading, refresh } = useApiList(`/api/satellites/${encodeURIComponent(room)}/timers`,
                                                       { refetchOnAuth: true });
  // Tick state so the remaining-time column counts down between fetches.
  const [, setTick] = React.useState(0);
  React.useEffect(() => {
    const i = setInterval(() => setTick(t => t + 1), 1000);
    return () => clearInterval(i);
  }, []);

  const onCancel = async (t) => {
    try {
      await apiDelete(`/api/satellites/${encodeURIComponent(room)}/timers/${t.id}`);
      fire(`cancelled ${t.is_reminder ? 'reminder' : 'timer'} #${t.id}`);
      refresh();
    } catch (e) {
      reportMutationFailure(fire, `cancel #${t.id}`, e);
    }
  };

  if (loading && rows.length === 0)
    return <div style={{ padding: 40, textAlign: 'center', fontSize: 12, color: 'var(--fg-muted)' }}>loading timers…</div>;
  if (rows.length === 0)
    return (
      <>
        <Empty glyph="sleeping" title="no active timers or reminders"/>
        <SatTimerFiredList room={room}/>
      </>
    );
  return (
    <>
    <table className="tbl">
      <thead><tr>
        <th>kind</th><th>label</th><th>fires</th><th className="num">remaining</th><th className="actions"></th>
      </tr></thead>
      <tbody>
        {rows.map(t => {
          const remaining = remainingFromExpiresAt(t.expires_at);
          const kind = t.is_reminder ? 'reminder' : 'timer';
          return (
            <tr key={t.id}>
              <td><Pill tone={kind === 'timer' ? 'live' : 'idle'}>{kind}</Pill></td>
              <td style={{ fontWeight: 500 }}>
                {SatTimerRowLabel(t, shared)}
              </td>
              <td className="mono">{relTime(t.expires_at)}</td>
              <td className="num mono" style={{ color: remaining != null && remaining < 600 ? 'var(--warn-ink)' : 'var(--fg)' }}>
                {fmtRemaining(remaining)}
              </td>
              <td className="actions">
                <Button icon="x" onClick={() => onCancel(t)}>cancel</Button>
              </td>
            </tr>
          );
        })}
      </tbody>
    </table>
    <SatTimerFiredList room={room}/>
    </>
  );
};

// A room's queue: the queue panel aimed at it (player.jsx openQueueFor),
// else the Music page's Room queue (data.js openRoomQueue).
const satOpenQueue = (room) => {
  if (typeof openQueueFor === 'function') openQueueFor(room);
  else if (typeof openRoomQueue === 'function') openRoomQueue(room);
};

// Source → pill tone for the recently-played table, served by
// /api/capabilities (design §8): handler/source names map to tone slugs
// (media/device/info/comms/neutral) which render as pill tones here.
// Unknown sources fall back to neutral — never an error.
const _TONE_TO_PILL = { media: 'warn', device: 'ok', info: 'idle', comms: 'live', neutral: 'idle' };
const useSourceTones = () => {
  const { data } = useApiObject('/api/capabilities');
  return React.useMemo(() => {
    const map = { library: 'live', playlist: 'idle' };
    if (data) {
      Object.entries(data.source_tones || {}).forEach(([k, tone]) => {
        map[k] = map[k] || _TONE_TO_PILL[tone] || 'idle';
      });
      (data.handler_display || []).forEach((h) => {
        if (!map[h.name]) map[h.name] = _TONE_TO_PILL[h.tone] || 'idle';
      });
    }
    return map;
  }, [data]);
};

const RoomRecentlyPlayedBody = ({ room, fire }) => {
  const { items: rows, loading, refresh } = useApiList(`/api/satellites/${encodeURIComponent(room)}/recently-played?limit=100`);
  const sourceTones = useSourceTones();
  // Fulfiller availability gates the "+ add" affordance (design §10.1:
  // the button appears while a media-acquisition-fulfiller capability
  // is registered; null = core unreachable — leave the button on and
  // let the enqueue answer honestly).
  const { data: acqAvail } = useApiObject('/api/acquisitions?limit=1');
  const fulfillerKnownAbsent = acqAvail?.can_fulfill_query === false;
  // Rows added this session — flip the button to "queued" optimistically,
  // since the row only truly drops off once the async acquisition lands.
  const [queued, setQueued] = React.useState(() => new Set());

  const onAdd = async (r) => {
    try {
      // Exact add when the play stored a URL (dedup-keyed so repeat
      // clicks don't queue duplicates); title/artist query otherwise.
      const res = r.url
        ? await apiPost('/api/music/add-by-url', {
            room_id: room, url: r.url, title: r.title,
            dedup_key: r.external_id ? `${r.source}:${r.external_id}` : null,
          })
        : await apiPost('/api/music/add-by-query', {
            room_id: room,
            query: [r.title, r.artist || r.channel].filter(Boolean).join(' '),
            artist: r.artist || null,
          });
      if (res?.already_in_library) fire(`already in library: ${r.title || 'track'}`);
      else if (res?.already_downloading) fire(`already queued: ${r.title || 'track'}`);
      else fire(res?.message || `queued for the library: ${r.title || 'track'}`);
      setQueued(prev => new Set(prev).add(r.id));
      refresh();
    } catch (e) {
      reportMutationFailure(fire, 'add', e);
    }
  };

  if (loading && rows.length === 0)
    return <div style={{ padding: 40, textAlign: 'center', fontSize: 12, color: 'var(--fg-muted)' }}>loading history…</div>;
  if (rows.length === 0)
    return <Empty glyph="sleeping" title="nothing played in this room yet" sub="play some music and it'll show up here"/>;
  return (
    <table className="tbl">
      <thead><tr>
        <th>when</th><th>source</th><th>track</th><th className="actions"></th>
      </tr></thead>
      <tbody>
        {rows.map(r => {
          const sub = r.artist || r.channel;
          return (
            <tr key={r.id}>
              <td className="mono" style={{ whiteSpace: 'nowrap', color: 'var(--fg-muted)' }}>{relTime(r.started_at)}</td>
              <td><Pill tone={sourceTones[r.source] || 'idle'}>{r.source}</Pill></td>
              <td>
                <div style={{ fontWeight: 500 }}>{r.title || '—'}</div>
                {sub && <div className="mono" style={{ fontSize: 11, color: 'var(--fg-faint)' }}>{sub}</div>}
              </td>
              <td className="actions">
                {r.track_id != null && typeof SongRowMenu === 'function' && (
                  <SongRowMenu track={{ id: r.track_id, title: r.title }} room={room} fire={fire}/>
                )}
                {r.can_add && !fulfillerKnownAbsent && (
                  queued.has(r.id)
                    ? <span className="mono" style={{ fontSize: 11, color: 'var(--fg-faint)' }}>queued</span>
                    : <Button icon="plus" onClick={() => onAdd(r)}>add</Button>
                )}
              </td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
};

// A setting this satellite's code predates (`supported: false` — missing
// from the report it sent): shown, but not editable. Saved, an older Pi
// would write it to config.toml and restart, then ignore it.
const SatelliteSettingNeedsUpgrade = ({ f }) => (
  <div style={{ display: 'flex', alignItems: 'center', gap: 10, padding: '9px 0', borderTop: '1px solid var(--border-soft)' }}>
    <div style={{ flex: 1, minWidth: 0, display: 'flex', alignItems: 'center', gap: 6 }}>
      <span style={{ fontSize: 13, fontWeight: 500, color: 'var(--fg-muted)' }}>{f.label}</span>
      <span title={f.help} style={{ color: 'var(--fg-subtle)', cursor: 'help', display: 'inline-flex' }}>
        <Icon name="info" size={13}/>
      </span>
    </div>
    <span title="This room's software doesn't have this setting yet. Upgrade it from its Overview tab." style={{ flexShrink: 0 }}>
      <Pill tone="warn">needs a room upgrade</Pill>
    </span>
  </div>
);

/* ---- A phone room's battery switches (V040) ------------------------
 * Kept on the server (PUT /api/satellites/{room}/battery-alerts, household
 * tier), so they work while the phone is offline and count at the next
 * warning, no restart. Phone rooms only. */
const SAT_BATTERY_SWITCHES = [
  { key: 'say', label: 'Say when the battery is low',
    help: 'At 20% and again at 10%, when it is not on its charger, this room says so out loud, except during its quiet hours.' },
  { key: 'notify', label: 'Notify when the battery is low',
    help: 'At the same times, Home shows a notice and the Domovoi app on your phones sends a notification.' },
];
const RoomBatterySettings = ({ room, fire }) => {
  const path = `/api/satellites/${encodeURIComponent(room)}/battery-alerts`;
  const { data, error, refresh } = useApiObject(path, { quiet: true });
  const [busy, setBusy] = React.useState(null);
  const [justSet, setJustSet] = React.useState({});
  // What the last change here set, until the read agrees.
  React.useEffect(() => { setJustSet({}); }, [room, data && data.say, data && data.notify]);
  const value = (k) => (k in justSet ? justSet[k] : !!(data ? data[k] : true));

  const onChange = (key) => async (e) => {
    if (busy) return;
    const next = !!(e && e.target && e.target.checked);
    setBusy(key);
    try {
      const res = await apiFetch(path, { method: 'PUT', body: JSON.stringify({ [key]: next }) });
      setJustSet((p) => ({ ...p, [key]: res && key in res ? !!res[key] : next }));
      fire(key === 'say'
        ? (next ? `${room} will say when its battery is low` : `${room} won't say when its battery is low`)
        : (next ? `you'll be told when ${room}'s battery is low` : `no more low-battery notices for ${room}`));
      refresh && refresh();
    } catch (err) {
      reportMutationFailure(fire, 'change the battery setting', err);
    } finally { setBusy(null); }
  };

  return (
    <div className="sat-battery-settings" style={{ padding: '12px 16px', borderBottom: '1px solid var(--border-soft)' }}>
      <div style={{ fontSize: 11, textTransform: 'uppercase', letterSpacing: '0.04em', color: 'var(--fg-muted)', fontWeight: 600, marginBottom: 6 }}>battery</div>
      {error && !data && <div style={{ fontSize: 12, color: 'var(--fg-muted)', marginBottom: 6 }}>couldn’t read these settings: {error}</div>}
      {SAT_BATTERY_SWITCHES.map((sw) => (
        <div key={sw.key} style={{ padding: '6px 0' }}>
          <label className="sat-timer-scope" style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 13,
                          cursor: busy ? 'default' : 'pointer' }}>
            <input type="checkbox" checked={value(sw.key)} disabled={!!busy || (!data && !error)}
                   onChange={onChange(sw.key)}/>
            {sw.label}
          </label>
          <div className="mono" style={{ fontSize: 11, color: 'var(--fg-faint)', marginTop: 4 }}>{sw.help}</div>
        </div>
      ))}
    </div>
  );
};

/* ---- A room's quiet hours (V040, domovoi/quiet_hours.py) -------------
 * Every room, Pi, laptop or phone: the house's hours (Settings → Voice &
 * speech), its own, or none. Kept on the server (PUT …/quiet-hours,
 * household tier) and read at each announcement, so it counts at once. */
const SAT_QUIET_CHOICES = [
  { mode: 'house', label: 'Same as the house' },
  { mode: 'custom', label: 'Custom hours' },
  { mode: 'off', label: 'Off for this room' },
];
const SAT_QUIET_HELP = 'Quiet hours: Domovoi won’t speak announcements in this room, like low battery or printer problems. Alarms, timers and reminders still ring.';
const RoomQuietHoursSettings = ({ room, fire }) => {
  const path = `/api/satellites/${encodeURIComponent(room)}/quiet-hours`;
  const { data, error, refresh } = useApiObject(path, { quiet: true });
  const [busy, setBusy] = React.useState(false);
  const [mode, setMode] = React.useState(null);
  const [start, setStart] = React.useState('');
  const [end, setEnd] = React.useState('');
  // `mode`: what was picked here (it stays what was saved); the stored
  // times fill the boxes when they arrive.
  React.useEffect(() => { setMode(null); }, [room]);
  React.useEffect(() => {
    setStart((data && data.start) || '22:00');
    setEnd((data && data.end) || '07:00');
  }, [room, data && data.start, data && data.end]);
  const shown = mode || (data && data.mode) || 'house';

  const save = async (next, s, e) => {
    if (busy) return;
    setBusy(true);
    try {
      const body = next === 'custom' ? { mode: next, start: s, end: e } : { mode: next };
      await apiFetch(path, { method: 'PUT', body: JSON.stringify(body) });
      fire(next === 'off' ? `${room} has no quiet hours now`
        : next === 'custom' ? `${room} keeps quiet ${s}–${e}`
        : `${room} follows the house's quiet hours`);
      refresh && refresh();
    } catch (err) {
      setMode(null);
      reportMutationFailure(fire, 'change quiet hours', err);
    } finally { setBusy(false); }
  };
  const pick = (next) => {
    setMode(next);
    if (next !== 'custom') save(next);
  };
  const timeStyle = { font: 'inherit', fontSize: 13, padding: '4px 6px', borderRadius: 'var(--r-sm)',
                      border: '1px solid var(--border)', background: 'var(--card)', color: 'var(--fg)' };

  return (
    <div className="sat-quiet-settings" style={{ padding: '12px 16px', borderBottom: '1px solid var(--border-soft)' }}>
      <div style={{ fontSize: 11, textTransform: 'uppercase', letterSpacing: '0.04em', color: 'var(--fg-muted)', fontWeight: 600, marginBottom: 6 }}>quiet hours</div>
      {error && !data && <div style={{ fontSize: 12, color: 'var(--fg-muted)', marginBottom: 6 }}>couldn’t read this setting: {error}</div>}
      {SAT_QUIET_CHOICES.map((c) => (
        <label key={c.mode} className="sat-timer-scope" style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 13,
                                                                 cursor: busy ? 'default' : 'pointer', padding: '3px 0' }}>
          <input type="radio" name={`quiet-${room}`} value={c.mode} checked={shown === c.mode}
                 disabled={busy || (!data && !error)} onChange={() => pick(c.mode)}/>
          {c.label}
        </label>
      ))}
      {shown === 'custom' && (
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', margin: '6px 0 0 24px', fontSize: 13 }}>
          <input type="time" aria-label="quiet hours start" value={start} style={timeStyle}
                 onChange={(e) => setStart(e.target.value)}/>
          <span>to</span>
          <input type="time" aria-label="quiet hours end" value={end} style={timeStyle}
                 onChange={(e) => setEnd(e.target.value)}/>
          <Button variant="primary" onClick={() => save('custom', start, end)}
                  disabled={busy || !start || !end}>{busy ? 'Saving…' : 'Save'}</Button>
        </div>
      )}
      <div className="mono" style={{ fontSize: 11, color: 'var(--fg-faint)', marginTop: 6 }}>{SAT_QUIET_HELP}</div>
    </div>
  );
};

/* ---- Kids' room (1.6.0, domovoi/kids_room.py) ------------------------
 * Admins mark this room as a kids' room, pick its parents, turn the chime
 * off or on, and allow a parent's phone linked after they were picked.
 * Listening itself is in the phone app. The listen log shows here to
 * anyone the server lets read it (admins, and household members not
 * marked as children); only admins can clear it. */
const KIDS_WHY_NOT = {
  no_device_key: 'hasn’t finished registering with the house',
  shared_screen: 'is a shared screen',
  parent_device_unconfirmed: 'was linked after you picked them: not allowed yet',
};
const KIDS_END = {
  ended: 'ended', time_limit: 'ended at 30 minutes', not_allowed: 'stopped: no longer allowed',
  not_kids_room: 'stopped: no longer a kids’ room',
  room_ended: 'the room hung up', did_not_start: 'didn’t connect', failed: 'failed',
};
const KIDS_REFUSED = {
  not_allowed: 'not a parent here', parent_device_unconfirmed: 'phone not allowed yet',
  shared_screen: 'a shared screen', device_key_missing: 'unregistered phone',
  not_kids_room: 'no longer a kids’ room', kids_room: 'the room couldn’t be checked',
};
const kidsWhen = (iso) => (iso ? new Date(iso).toLocaleString() : '');
// What the room sees while someone listens, from the core's live word on
// its device (`listen_sign`, domovoi/kids_listen.py). A device with no
// light can still be listened to (owner, 2026-12-07); the screen and tray
// parts are said only for a device that has them.
const kidsSignText = (sign, chime) => {
  const chimeOn = chime ? ', and the chime still plays' : '';
  const chimeLone = chime ? ' The chime still plays.' : ' The chime is off, so nothing in the room shows it.';
  if (sign === 'light') return 'The satellite’s light stays on while someone listens.';
  if (sign === 'screen') return `This room’s device has no light. Listening shows on its screen${chimeOn}.`;
  if (sign === 'tray') return `This room’s device has no light. Its tray icon shows the microphone is live while the tray app runs${chimeOn}.`;
  if (sign === 'none') return `This room’s device has no light and no screen to show listening.${chimeLone}`;
  return 'This room’s device is offline, so nobody can listen now. Once it’s back, this card says how listening shows there.';
};
const kidsWho = (e) => {
  const who = e.person_name || (e.as_admin ? 'An admin' : 'Someone');
  const on = e.device_name ? ` on ${e.device_name}` : '';
  return `${who}${e.person_name && e.as_admin ? ' (admin)' : ''}${on}`;
};
const kidsLabelStyle = { fontSize: 11, textTransform: 'uppercase', letterSpacing: '0.04em',
                         color: 'var(--fg-muted)', fontWeight: 600, marginBottom: 6 };
const kidsRowStyle = { display: 'flex', alignItems: 'center', gap: 8, fontSize: 13, padding: '3px 0' };

const KidsListenLog = ({ room, fire }) => {
  const { data, error, refresh } = useApiObject('/api/kids-rooms/log?limit=200', { quiet: true });
  const [busy, setBusy] = React.useState(false);
  if (error || !data) return null;
  const rows = (data.entries || []).filter((e) => e.kind === 'cleared' || e.room_id === room);
  if (!data.can_clear && !rows.some((e) => e.kind !== 'cleared')) return null;
  const clear = async () => {
    if (busy) return;
    if (!await askConfirm('Clear the listen log for every kids’ room? Sessions still running stay, and a line saying you cleared it is kept.')) return;
    setBusy(true);
    try {
      const r = await apiDelete('/api/kids-rooms/log');
      fire(`Cleared ${r && typeof r.cleared === 'number' ? r.cleared : 0} entries`);
      refresh();
    } catch (e) { reportMutationFailure(fire, 'clear the listen log', e); }
    finally { setBusy(false); }
  };
  return (
    <div className="kids-listen-log" style={{ marginTop: 12 }}>
      <div style={kidsLabelStyle}>who listened</div>
      {rows.length === 0 && <div style={{ fontSize: 12, color: 'var(--fg-muted)' }}>Nobody has listened yet.</div>}
      {rows.map((e) => (
        <div key={e.id} style={{ fontSize: 12, padding: '4px 0', borderBottom: '1px solid var(--border-soft)' }}>
          {e.kind === 'cleared' ? (
            <span style={{ color: 'var(--fg-muted)' }}>
              {kidsWho(e)} cleared the log ({e.cleared_count} {e.cleared_count === 1 ? 'entry' : 'entries'}), {kidsWhen(e.ended_at)}
            </span>
          ) : e.kind === 'refused' ? (
            <span style={{ color: 'var(--warn-ink)' }}>
              {kidsWho(e)} tried to listen and was refused ({KIDS_REFUSED[e.end_reason] || e.end_reason}), {kidsWhen(e.started_at)}
            </span>
          ) : (
            <span>
              <strong>{kidsWho(e)}</strong> listened from {kidsWhen(e.started_at)}
              {e.live ? <span style={{ color: 'var(--err-ink)', fontWeight: 600 }}> · listening now</span>
                : <> to {kidsWhen(e.ended_at)} ({KIDS_END[e.end_reason] || ((e.end_reason || '').startsWith('ended_by:') ? 'ended by ' + e.end_reason.slice(9) : e.end_reason)})</>}
              {e.renewals > 0 && ` · renewed ${e.renewals}×`}
              {e.chime === false && ' · no chime'}
            </span>
          )}
        </div>
      ))}
      {data.can_clear && (
        <div style={{ marginTop: 8 }}>
          <Button variant="ghost" icon="trash-2" disabled={busy} onClick={clear}>Clear the listen log</Button>
        </div>
      )}
    </div>
  );
};

const KidsRoomSettings = ({ room, admin, fire }) => {
  const { data, error, refresh } = useApiObject(admin ? '/api/kids-rooms' : null, { quiet: true });
  const [busy, setBusy] = React.useState(false);
  if (!admin) {
    return (
      <div className="kids-room-settings" style={{ padding: '12px 16px', borderBottom: '1px solid var(--border-soft)' }}>
        <KidsListenLog room={room} fire={fire}/>
      </div>
    );
  }
  const cfg = data ? (data.rooms || []).find((r) => r.room_id === room) || null : null;
  const people = data ? data.people || [] : [];
  const parentIds = cfg ? cfg.parents.map((p) => p.person_id) : [];
  const path = `/api/kids-rooms/${encodeURIComponent(room)}`;
  const run = async (fn, verb, said) => {
    if (busy) return;
    setBusy(true);
    try { await fn(); if (said) fire(said); refresh(); }
    catch (e) { reportMutationFailure(fire, verb, e); }
    finally { setBusy(false); }
  };
  const save = (next, verb, said) => run(() => apiPut(path, {
    enabled: true, chime: cfg ? cfg.chime : true, parents: parentIds, ...next,
  }), verb, said);
  const toggleRoom = async (on) => {
    if (!on && !await askConfirm(`Stop treating the ${room} as a kids’ room? Its parents list goes, and ordinary drop-in calls can reach it again.`)) return;
    save({ enabled: on }, on ? 'mark this as a kids’ room' : 'unmark this kids’ room',
         on ? `${room} is a kids’ room now` : `${room} is an ordinary room now`);
  };
  const toggleParent = (id, on) => save(
    { parents: on ? [...parentIds, id] : parentIds.filter((p) => p !== id) }, 'change who can listen');
  const allow = (p) => run(() => apiPost(`${path}/parents/${p.person_id}/allow-devices`),
                           'allow their devices', `${p.name}’s devices can listen now`);
  const setChild = (p, on) => run(() => apiPut(`/api/kids-rooms/people/${p.id}/child`, { is_child: on }),
                                  'change who is a child');

  return (
    <div className="kids-room-settings" style={{ padding: '12px 16px', borderBottom: '1px solid var(--border-soft)' }}>
      <div style={kidsLabelStyle}>kids’ room</div>
      {error && !data && <div style={{ fontSize: 12, color: 'var(--fg-muted)', marginBottom: 6 }}>couldn’t read this setting: {String(error.message || error)}</div>}
      <label style={{ ...kidsRowStyle, cursor: busy ? 'default' : 'pointer' }}>
        <input type="checkbox" checked={!!cfg} disabled={busy || !data} onChange={(e) => toggleRoom(e.target.checked)}/>
        This is a kids’ room
      </label>
      {cfg && (
        <>
          <div style={{ fontSize: 12, color: 'var(--fg-muted)', margin: '8px 0 4px' }}>
            Who can listen in from the phone app: any admin, and these parents.
          </div>
          {people.filter((p) => !p.is_child).map((p) => {
            const chosen = cfg.parents.find((x) => x.person_id === p.id);
            const waiting = chosen ? chosen.devices.filter((d) => d.why_not === 'parent_device_unconfirmed') : [];
            return (
              <div key={p.id} style={{ padding: '2px 0' }}>
                <label style={{ ...kidsRowStyle, cursor: busy ? 'default' : 'pointer' }}>
                  <input type="checkbox" checked={!!chosen} disabled={busy} onChange={(e) => toggleParent(p.id, e.target.checked)}/>
                  {p.name}
                </label>
                {chosen && (
                  <div style={{ margin: '0 0 4px 24px', fontSize: 12, color: 'var(--fg-muted)' }}>
                    {chosen.devices.length === 0 && <div>No phone linked to {p.name} yet.</div>}
                    {chosen.devices.map((d) => (
                      <div key={d.device_id}>
                        {d.name || d.device_id}: {d.can_listen ? 'can listen' : `can’t listen (${KIDS_WHY_NOT[d.why_not] || d.why_not})`}
                      </div>
                    ))}
                    {waiting.length > 0 && (
                      <Button variant="ghost" icon="check" disabled={busy} onClick={() => allow(chosen)}>
                        Allow {p.name}’s devices
                      </Button>
                    )}
                  </div>
                )}
              </div>
            );
          })}
          <label style={{ ...kidsRowStyle, marginTop: 8, cursor: busy ? 'default' : 'pointer' }}>
            <input type="checkbox" checked={cfg.chime} disabled={busy}
                   onChange={(e) => save({ chime: e.target.checked }, 'change the chime',
                                         e.target.checked ? 'The room will hear a chime' : 'No chime in this room')}/>
            Play a chime in the room when someone starts or stops listening
          </label>
          <div className="kids-listen-sign" style={{ fontSize: 12, color: 'var(--fg-muted)', marginTop: 6, lineHeight: 1.5 }}>
            {kidsSignText(cfg.listen_sign, cfg.chime)}
          </div>
          <div className="mono" style={{ fontSize: 11, color: 'var(--fg-faint)', marginTop: 6, lineHeight: 1.5 }}>
            Listening ends after {data.limit_minutes || 30} minutes unless it’s renewed. Nothing is recorded. It works on the home network only. Ordinary drop-in calls can’t reach this room.
          </div>
          <div style={{ ...kidsLabelStyle, marginTop: 12 }}>children</div>
          <div style={{ fontSize: 12, color: 'var(--fg-muted)', marginBottom: 4 }}>
            Children can’t be parents here and can’t read the listen log.
          </div>
          {people.map((p) => (
            <label key={p.id} style={{ ...kidsRowStyle, cursor: busy ? 'default' : 'pointer' }}>
              <input type="checkbox" checked={p.is_child} disabled={busy} onChange={(e) => setChild(p, e.target.checked)}/>
              {p.name} is a child
            </label>
          ))}
        </>
      )}
      <KidsListenLog room={room} fire={fire}/>
    </div>
  );
};

/* ---- Microphone DSP presets (1.4.1, domovoi/mic_dsp.py) --------------
 * An XVF3800 satellite that declared mic_dsp, admins only: pick a preset by
 * name (the satellite applies it from its fixed table, at runtime only),
 * see what the chip read back, and stamp a test marker into the
 * satellite's and the server's logs. Nothing here for any other device.
 * One block per XVF3800 (1.5.0): a shared room lists each of its devices
 * that declared mic_dsp (s.mic_dsp_satellites), addressed by satellite id. */
const SAT_MIC_DSP_MARK_MAX = 120;
const satMicDspTargets = (s) => {
  const ids = Array.isArray(s.mic_dsp_satellites) ? s.mic_dsp_satellites : [];
  if (ids.length) return ids;
  return s.mic_dsp ? [s.room_id] : [];  // an older server: the room's speaker
};
const SatMicDspControl = ({ s, satId, fire }) => {
  const room = satId || s.room_id;
  const named = room !== s.room_id;  // a device of a shared room: say which
  const path = `/api/satellites/${encodeURIComponent(room)}/mic_dsp`;
  const { data, error, refresh } = useApiObject(path, { quiet: true });
  const [busy, setBusy] = React.useState(false);
  const [mark, setMark] = React.useState('');
  const state = data && data.state;
  const presets = (data && data.presets) || [];
  const fmt = (v) => (Array.isArray(v) ? v.join(', ') : '?');

  // The satellite answers in a second or two: read again until it has.
  const settle = () => { [1500, 4000, 8000].forEach((ms) => setTimeout(() => refresh && refresh(), ms)); };

  const pick = async (preset) => {
    if (busy) return;
    setBusy(true);
    try {
      await apiFetch(path, { method: 'POST', body: JSON.stringify({ preset }) });
      fire(`${room}: mic preset ${preset} sent`);
      settle();
    } catch (err) {
      reportMutationFailure(fire, 'change the mic preset', err);
    } finally { setBusy(false); }
  };

  const stamp = async (e) => {
    e && e.preventDefault();
    const text = mark.trim();
    if (!text || busy) return;
    setBusy(true);
    try {
      const res = await apiFetch(`${path}/mark`, { method: 'POST', body: JSON.stringify({ text }) });
      fire(`marked “${(res && res.text) || text}”`);
      setMark('');
    } catch (err) {
      reportMutationFailure(fire, 'add the marker', err);
    } finally { setBusy(false); }
  };

  const params = state ? Object.keys(state.readback || {}) : [];
  return (
    <div className="sat-mic-dsp" style={{ padding: '12px 16px', borderBottom: '1px solid var(--border-soft)' }}>
      <div style={{ fontSize: 11, textTransform: 'uppercase', letterSpacing: '0.04em', color: 'var(--fg-muted)', fontWeight: 600, marginBottom: 6, overflowWrap: 'anywhere' }}>microphone dsp · admin{named && <> · <span className="mono" style={{ textTransform: 'none' }}>{room}</span></>}</div>
      {error && !data && <div style={{ fontSize: 12, color: 'var(--fg-muted)', marginBottom: 6 }}>couldn’t read the mic preset: {error}</div>}
      {presets.map((p) => (
        <label key={p.name} className="sat-timer-scope" style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 13,
                                                                 cursor: busy ? 'default' : 'pointer', padding: '3px 0' }}>
          <input type="radio" name={`micdsp-${room}`} value={p.name}
                 checked={!!state && state.preset === p.name} disabled={busy} onChange={() => pick(p.name)}/>
          {p.label}
        </label>
      ))}
      {state ? (
        <div className="mono" style={{ fontSize: 11, color: 'var(--fg-muted)', marginTop: 6 }}>
          {state.ok ? 'read back' : `not applied: ${state.error || 'unknown error'}`}
          {state.at && <> · {relTime(state.at)}</>}
          {params.map((k) => (
            <div key={k}>{k} = {fmt(state.readback[k])}</div>
          ))}
        </div>
      ) : data && (
        <div className="mono" style={{ fontSize: 11, color: 'var(--fg-faint)', marginTop: 6 }}>waiting for the satellite to report its values…</div>
      )}
      <form onSubmit={stamp} style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', marginTop: 8 }}>
        <input type="text" aria-label="test marker" placeholder="marker, e.g. block 2, 1m"
               value={mark} maxLength={SAT_MIC_DSP_MARK_MAX} onChange={(e) => setMark(e.target.value)}
               style={{ flex: '1 1 160px', font: 'inherit', fontSize: 13, padding: '4px 6px', borderRadius: 'var(--r-sm)',
                        border: '1px solid var(--border)', background: 'var(--card)', color: 'var(--fg)' }}/>
        <Button type="submit" disabled={busy || !mark.trim()}>Mark</Button>
      </form>
      <div className="mono" style={{ fontSize: 11, color: 'var(--fg-faint)', marginTop: 6 }}>
        runtime only · unplugging the array restores its own settings · the marker goes into this satellite’s log and the server’s
      </div>
    </div>
  );
};

// Per-satellite config editor. Reuses the global ConfigField + _groupBy
// from components.jsx (same field UI as the server gear). Saving
// pushes edits to the Pi, which rewrites config.toml and restarts.
const RoomSettingsBody = ({ room, fire }) => {
  const { data, loading } = useApiObject(`/api/satellites/${encodeURIComponent(room)}/config`);
  const fields = (data && data.fields) || [];
  const reported = data && data.reported;
  const [edits, setEdits] = React.useState({});
  const [saving, setSaving] = React.useState(false);
  const [result, setResult] = React.useState(null);
  const [advOpen, setAdvOpen] = React.useState(false);

  const setEdit = (name, v) => setEdits(prev => ({ ...prev, [name]: v }));
  const valueOf = (f) => (f.name in edits ? edits[f.name] : f.value);
  const dirtyCount = Object.keys(edits).length;
  // Edited numbers that can't be saved: each says why under its row, and
  // Save waits for them (configFieldProblem, components.jsx).
  const badEdits = configEditProblems(fields, edits);
  const common = fields.filter(f => f.section !== 'advanced');
  const advanced = fields.filter(f => f.section === 'advanced');
  const rejectedCount = result && result.rejected ? Object.keys(result.rejected).length : 0;

  const save = async () => {
    if (dirtyCount === 0 || badEdits.length > 0) return;
    if (!await askConfirm(`Save and restart the ${room} room? It'll drop offline for a few seconds while it applies the change.`)) return;
    setSaving(true); setResult(null);
    try {
      const res = await apiPatch(`/api/satellites/${encodeURIComponent(room)}/config`, { changes: edits });
      setResult(res);
      const rejected = (res && res.rejected) || {};
      setEdits(prev => { const n = {}; Object.keys(prev).forEach(k => { if (k in rejected) n[k] = prev[k]; }); return n; });
      if (res && res.restarting) fire(`${room} restarting to apply…`);
    } catch (e) {
      setResult({ error: e.message });
    } finally { setSaving(false); }
  };

  const renderGroups = (list) => {
    const grouped = _groupBy(list);
    return Object.keys(grouped).map(group => (
      <div key={group} style={{ marginBottom: 14 }}>
        <div style={{ fontSize: 11, textTransform: 'uppercase', letterSpacing: '0.04em', color: 'var(--fg-muted)', fontWeight: 600, marginBottom: 2 }}>{group}</div>
        {grouped[group].map(f => f.supported === false
          ? <SatelliteSettingNeedsUpgrade key={f.name} f={f}/>
          : <ConfigField key={f.name} f={f} value={valueOf(f)} onChange={v => setEdit(f.name, v)}/>)}
      </div>
    ));
  };

  if (loading && fields.length === 0)
    return <div style={{ padding: 40, textAlign: 'center', fontSize: 12, color: 'var(--fg-muted)' }}>loading settings…</div>;
  if (fields.length === 0)
    return <Empty glyph="sleeping" title="settings unavailable" sub="the room must be online to edit its config"/>;

  return (
    <div style={{ padding: '12px 16px' }}>
      <div style={{ margin: '0 0 12px', padding: '8px 12px', borderRadius: 'var(--r-sm)', background: 'var(--sunken)', border: '1px solid var(--border-soft)', fontSize: 12, color: 'var(--fg-muted)', lineHeight: 1.5 }}>
        Saving rewrites the Pi's <code>config.toml</code> and <strong>restarts the room</strong> to apply — it drops offline for a few seconds.
        {!reported && <div style={{ color: 'var(--warn-ink)', marginTop: 4 }}>waiting for the room to report its current config…</div>}
      </div>
      {renderGroups(common)}
      {advanced.length > 0 && (
        <div style={{ marginTop: 8, borderTop: '1px solid var(--border)', paddingTop: 10 }}>
          <button onClick={() => setAdvOpen(o => !o)}
                  style={{ font: 'inherit', fontSize: 13, fontWeight: 600, background: 'transparent', border: 'none', cursor: 'pointer', color: 'var(--fg)', display: 'flex', alignItems: 'center', gap: 6, padding: 0 }}>
            <Icon name={advOpen ? 'chevron-down' : 'chevron-right'} size={14}/> Advanced
          </button>
          {advOpen && <>
            <div style={{ margin: '10px 0', padding: '10px 12px', borderRadius: 'var(--r-sm)', background: 'oklch(0.8 0.16 60 / 0.12)', border: '1px solid var(--warn)', fontSize: 12, color: 'var(--fg)', lineHeight: 1.5 }}>
              <strong>⚠ These can take the room offline.</strong> A wrong audio device, LED, or mic-gain value can leave it without mic or sound until you SSH in and fix <code>~/.domovoi/config.toml</code> (a <code>.bak</code> is saved on every change).
            </div>
            {renderGroups(advanced)}
          </>}
        </div>
      )}
      <div style={{ marginTop: 12, paddingTop: 10, borderTop: '1px solid var(--border-soft)' }}>
        {result && result.error && <div style={{ fontSize: 12, color: 'var(--err-ink)', marginBottom: 8 }}>save failed: {result.error}</div>}
        {rejectedCount > 0 && <div style={{ fontSize: 12, color: 'var(--err-ink)', marginBottom: 8 }}>rejected: {Object.entries(result.rejected).map(([k, v]) => `${k} (${v})`).join('; ')}</div>}
        {result && result.restarting && <div style={{ fontSize: 12, color: 'var(--warn-ink)', marginBottom: 8 }}>saved — {room} is restarting to apply. It'll reconnect shortly; reopen to confirm.</div>}
        <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
          <span className="mono" style={{ fontSize: 11, color: 'var(--fg-faint)' }}>{dirtyCount > 0 ? `${dirtyCount} unsaved` : 'no changes'}</span>
          {badEdits.length > 0 && (
            <span className="config-save-held" style={{ fontSize: 12, color: 'var(--err-ink)' }}>
              {badEdits.length === 1 ? 'one value needs fixing' : `${badEdits.length} values need fixing`}
            </span>
          )}
          <div style={{ marginLeft: 'auto' }}>
            <Button variant="primary" icon="check" onClick={save} disabled={saving || dirtyCount === 0 || badEdits.length > 0}>{saving ? 'Saving…' : 'Save & restart'}</Button>
          </div>
        </div>
      </div>
    </div>
  );
};

/* ---- Logs tab --------------------------------------------- */
/* How much of the satellite's 10 MB ring we render. The whole ring is
 * reachable from the API (?max_bytes=), but a browser <pre> of 10 MB of
 * text janks the drawer on a Pi-class client for no benefit — the last
 * megabyte is thousands of lines, which is what anyone actually reads. */
const LOG_VIEW_BYTES = 1024 * 1024;

// `fmtBytes` comes from components.jsx (the shared kit). Don't redeclare it
// here: page scripts share one global scope, and a second top-level `const`
// of the same name is a SyntaxError that kills the next script to load.

const RoomLogsBody = ({ room, online }) => {
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState(null);
  const [data, setData] = React.useState(null);
  // Which of the two logs is shown: the server's retained file, or the
  // Pi's live ring. Declared with the other hooks (before any early
  // return) — hooks must run in the same order on every render.
  const [view, setView] = React.useState('retained');
  const preRef = React.useRef(null);

  // A refused read (the logs are an admin read) runs again once the
  // sign-in it prompted for lands (data.js useRetryAfterCredential), like
  // the Files page's libraries (F-052).
  const [refusal, setRefusal] = React.useState(null);
  const load = React.useCallback(async () => {
    setLoading(true); setError(null);
    try {
      setData(await apiGet(`/api/satellites/${encodeURIComponent(room)}/logs?max_bytes=${LOG_VIEW_BYTES}`));
      setRefusal(null);
    } catch (e) {
      setError(e.message || String(e));
      setRefusal(e && (e.status === 401 || e.status === 403
        || (e.status === 429 && e.deviceTokenWait)) ? e : null);
      setData(null);
    } finally { setLoading(false); }
  }, [room]);
  useRetryAfterCredential(refusal, load);

  // Fetch on mount only. The drawer renders this component solely while its
  // tab is selected, so mounting IS the visit — nothing is pulled off the
  // satellite until someone actually looks, and switching back re-reads.
  React.useEffect(() => { load(); }, [load]);

  // Land on the newest line, the way `tail` does. The buffer is oldest→newest
  // and the interesting part is always the bottom.
  React.useEffect(() => {
    if (data && preRef.current) preRef.current.scrollTop = preRef.current.scrollHeight;
  }, [data]);

  if (loading)
    return <div style={{ padding: 40, textAlign: 'center', fontSize: 12, color: 'var(--fg-muted)' }}>loading logs…</div>;

  if (error)
    return <Empty glyph="sleeping" title="couldn't read the log"
                  sub={online ? error : 'nothing is retained for this room yet, and the live ring needs the room online'}
                  action={<Button icon="rotate-cw" onClick={load}>Try again</Button>}/>;

  // Two logs since 2026-10-09: what the core RETAINS on disk for this room
  // (the lines the satellite pushed — including what it spooled while it
  // was disconnected, marked [offline] — survives the Pi dying) and the
  // live ring in the Pi's memory (the old pull; null while it is offline).
  // A core from before the change answers the old flat shape: `live` and
  // `retained` are then undefined and the ring is rendered as before.
  const live = data && (data.live !== undefined ? data.live : { text: data.text, bytes: data.bytes,
                                                                buffered_bytes: data.buffered_bytes, truncated: data.truncated });
  const retained = data && data.retained;
  // A connected device that declared no live log (S0) answers like an
  // offline one, with `live_supported: false`.
  const liveOffered = !(data && data.live_supported === false);
  const showRetained = view === 'retained' && !!retained;
  const text = showRetained ? (retained.text || '') : ((live && live.text) || '');
  const preStyle = {
    flex: 1, margin: 0, padding: '12px 16px', overflow: 'auto',
    background: 'var(--sunken)', color: 'var(--fg-muted)',
    fontSize: 11, lineHeight: 1.55, whiteSpace: 'pre',
    // pre-wrap would reflow long tracebacks into an unreadable
    // block; a horizontal scrollbar keeps one record on one line.
    tabSize: 4,
  };
  return (
    <div style={{ display: 'flex', flexDirection: 'column', height: '100%' }}>
      <div style={{ padding: '10px 16px', borderBottom: '1px solid var(--border-soft)',
                    display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
        <Button icon="rotate-cw" onClick={load}>Refresh</Button>
        <Tabs padX={0} value={showRetained ? 'retained' : 'live'} onChange={setView} tabs={[
          { id: 'retained', label: `retained on the server${retained ? ` · ${fmtBytes(retained.bytes)}` : ' · none'}` },
          { id: 'live', label: `live ring${live ? ` · ${fmtBytes(live.bytes)}` : liveOffered ? (online ? '' : ' · offline') : ' · not offered'}` },
        ]}/>
        {showRetained && retained.truncated &&
          <Pill tone="idle">last {fmtBytes(retained.bytes)} of {fmtBytes(retained.file_bytes)} on disk</Pill>}
        {!showRetained && live && live.truncated &&
          <Pill tone="idle">showing last {fmtBytes(live.bytes)} of {fmtBytes(live.buffered_bytes)}</Pill>}
        <span className="mono" style={{ marginLeft: 'auto', fontSize: 11, color: 'var(--fg-faint)' }}>
          {showRetained
            ? `on the server (last 1 MB) · [offline] = spooled while disconnected${retained.updated_at ? ` · ${relTime(retained.updated_at)}` : ''}`
            : 'in memory on the Pi · lost on restart'}
        </span>
      </div>
      {!showRetained && !live && !liveOffered
        ? <Empty glyph="sleeping" title="this device doesn't offer a live log"
                 sub="it didn't declare one in its hello — the retained log is what it pushed"/>
      : !showRetained && !live
        ? <Empty glyph="sleeping" title="the live ring needs the room online"
                 sub={retained ? 'the retained log above is what it pushed before it went offline' : 'the buffer lives in its own process'}/>
        : text === ''
          ? <Empty glyph="sleeping" title={showRetained ? 'nothing retained yet' : 'log is empty'}
                   sub={showRetained ? 'the room pushes its lines once it runs software from 2026-10-09 on' : 'the room has not written anything since it started'}/>
          : <pre ref={preRef} className="mono" style={preStyle}>{text}</pre>}
    </div>
  );
};

/* ---- Diagnostics tab ---------------------------------------- */
/* Read-only probes (1.5.0, owner decision 2026-11-22): what an admin would
 * otherwise SSH in for, from a fixed list of named probes the room device
 * runs as its own account — no command input of any kind. The tab is only
 * there for a device that declared `diagnostics` in its hello (s.diagnostics).
 * Each answer is capped and scrubbed on the device and again on the server. */
const satDiagStamp = (at) => (typeof at === 'number' ? new Date(at * 1000).toLocaleString() : '');

const RoomDiagnosticsBody = ({ room, fire }) => {
  const [results, setResults] = React.useState({});   // probe -> result
  const [order, setOrder] = React.useState([]);        // [[probe, label]]
  const [busy, setBusy] = React.useState(null);        // 'all' | probe name
  const [error, setError] = React.useState(null);
  React.useEffect(() => { setResults({}); setOrder([]); setError(null); }, [room]);

  const run = async (probe) => {
    setBusy(probe || 'all'); setError(null);
    try {
      const path = `/api/satellites/${encodeURIComponent(room)}/diagnostics${probe ? `/${encodeURIComponent(probe)}` : ''}`;
      const d = await apiPost(path);
      if (d && d.probes) setOrder(Object.entries(d.probes));
      setResults((prev) => {
        const next = { ...prev };
        for (const r of (d && d.results) || []) next[r.probe] = r;
        return next;
      });
    } catch (e) {
      setError(e.message || String(e));
    } finally { setBusy(null); }
  };

  const copyAll = async () => {
    const text = order.filter(([p]) => results[p]).map(([p, label]) => {
      const r = results[p];
      return `## ${label} (${p}) · ${r.ok ? 'ok' : 'failed'} · ${satDiagStamp(r.at)}\n${r.text}`;
    }).join('\n\n');
    const ok = await copyToClipboard(`Diagnostics for ${room}\n\n${text}`);
    fire(ok ? 'diagnostics copied' : 'couldn’t copy: select the text instead');
  };
  const any = order.some(([p]) => results[p]);

  return (
    <div style={{ padding: '12px 16px', display: 'flex', flexDirection: 'column', gap: 12 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
        <Button variant="primary" icon="stethoscope" disabled={!!busy} onClick={() => run(null)}>
          {busy === 'all' ? 'Running…' : 'Run all'}
        </Button>
        {any && <Button icon="copy" disabled={!!busy} onClick={copyAll}>Copy</Button>}
        <span style={{ marginLeft: 'auto', fontSize: 12, color: 'var(--fg-muted)' }}>
          read-only checks · secrets taken out
        </span>
      </div>
      {error && <div style={{ fontSize: 12, color: 'var(--err-ink)' }}>{error}</div>}
      {!any && !error && (
        <Empty glyph="sleeping" title="nothing run yet"
               sub="Run all checks the logs, network, disk and memory, audio devices, versions and restarts on the device itself"/>
      )}
      {order.map(([probe, label]) => {
        const r = results[probe];
        if (!r) return null;
        return (
          <div key={probe} style={{ border: '1px solid var(--border-soft)', borderRadius: 'var(--r-md)', overflow: 'hidden' }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, padding: '8px 12px',
                          borderBottom: '1px solid var(--border-soft)', flexWrap: 'wrap' }}>
              <div style={{ fontSize: 13, fontWeight: 600 }}>{label}</div>
              <Pill tone={r.ok ? 'ok' : 'err'}>{r.ok ? 'ok' : 'failed'}</Pill>
              <span className="mono" style={{ fontSize: 11, color: 'var(--fg-faint)' }}>{satDiagStamp(r.at)}</span>
              <div style={{ marginLeft: 'auto' }}>
                <Button icon="rotate-cw" disabled={!!busy} onClick={() => run(probe)}>
                  {busy === probe ? 'Running…' : 'Run again'}
                </Button>
              </div>
            </div>
            <pre className="mono" style={{ margin: 0, padding: '10px 12px', background: 'var(--sunken)',
                                           color: 'var(--fg-muted)', fontSize: 11, lineHeight: 1.55,
                                           whiteSpace: 'pre-wrap', wordBreak: 'break-word', maxHeight: 320, overflow: 'auto' }}>{r.text}</pre>
          </div>
        );
      })}
    </div>
  );
};

/* ---- One satellite, inside its room (1.5.0) -------------------------
 * A room may hold several satellites. Each one's own controls live in
 * the room drawer's Satellites tab: open one and its view holds what the
 * separate satellite drawer used to (maintenance with Upgrade satellite and
 * restart, volume, wake words, Health, the mic DSP, its settings with the
 * light ring and the microphone, the support switch, Logs, Diagnostics).
 * Every device route takes a satellite id (domovoi/main.py _live_device),
 * so the view's row is the device's own: room_id = its satellite id.
 *
 * satDeviceRow builds that row from what the page has: the device's own
 * GET /api/satellites row when there is one (every satellites row has one;
 * the room's first device shares the room's), the room row's per-device
 * facts (`devices`: diagnostics, support), and the rooms API's word on
 * whether it is connected, its version and its health, which wins. */
const satDeviceRow = (sat, room, sats, roomRow) => {
  const own = (sats || []).find((x) => x.room_id === sat.satellite_id) || null;
  const base = own || {
    room_id: sat.satellite_id, status: sat.connected ? 'online' : 'offline',
    sat_type: sat.sat_type || 'voice', board: sat.board || null, supports: null,
    mic_enabled: true, version: null, pairing: { paired: !!sat.paired }, devices: [],
  };
  const devs = [...(((roomRow && roomRow.devices) || [])), ...((own && own.devices) || [])];
  const dev = devs.find((d) => d.satellite_id === sat.satellite_id) || null;
  const connected = typeof sat.connected === 'boolean' ? sat.connected : base.status === 'online';
  // Its own Microphone DSP block: the room's list names each XVF3800 by
  // satellite id; an older server's row says only that the room's speaker
  // (the device whose id is the room's) has one.
  const dspList = (roomRow && roomRow.mic_dsp_satellites) || base.mic_dsp_satellites;
  const dsp = connected && (Array.isArray(dspList) && dspList.length
    ? dspList.includes(sat.satellite_id)
    : !!base.mic_dsp && base.room_id === sat.satellite_id);
  // What THIS device declared (`supports`) and its board: the rooms API's
  // per-satellite word, else the device entry's, else (an older server)
  // the row's, which is its room speaker's. A second satellite must never
  // borrow its speaker's list: a null list on a phone board offers neither
  // Restart nor config (satCan).
  const supports = sat.supports !== undefined ? sat.supports
    : (dev && dev.supports !== undefined) ? dev.supports : base.supports;
  const board = (dev && dev.board) || sat.board || base.board || null;
  return {
    ...base,
    room_id: sat.satellite_id,
    name: sat.name || null,
    status: connected ? 'online' : (base.status === 'waiting' ? 'waiting' : 'offline'),
    board,
    supports: Array.isArray(supports) ? supports : null,
    sat_type: base.sat_type || sat.sat_type || 'voice',
    version: sat.version !== undefined ? sat.version : base.version,
    kind: sat.kind || null,
    health: sat.health || null,
    diagnostics: dev ? connected && !!dev.diagnostics : connected && !!base.diagnostics,
    support_allowed: dev ? !!dev.support_allowed : !!base.support_allowed,
    support_shell: dev ? connected && !!dev.support_shell : !!base.support_shell,
    support_key_pinned: dev ? !!dev.support_key_pinned : !!base.support_key_pinned,
    support_key_changed: dev ? connected && !!dev.support_key_changed : !!base.support_key_changed,
    mic_dsp: dsp,
    mic_dsp_satellites: dsp ? [sat.satellite_id] : [],
    devices: [],
  };
};

// A satellite's health as a pill: the server's state and words.
const SatHealthPill = ({ sat }) => {
  const h = sat && sat.health;
  if (!h) {
    const on = !!(sat && sat.connected);
    // An older server sends no health: just whether it is connected.
    return <Pill tone={on ? 'live' : 'idle'} live={on}>{on ? 'connected' : 'not connected'}</Pill>;
  }
  return (
    <span className="sat-health-pill" data-state={h.state} title={h.label}>
      <Pill tone={SAT_HEALTH_TONE[h.state] || 'idle'} live={h.state === 'ok'}>{h.label}</Pill>
    </span>
  );
};

const SAT_DEVICE_TABS = [
  { id: 'controls', label: 'Controls' },
  { id: 'settings', label: 'Settings' },
  { id: 'logs', label: 'Logs' },
];

// What went wrong between this satellite and the house, for the admin: the
// newest problem in one line, the rest behind "details". Nothing is shown
// when there is nothing to tell (or without the sign-in).
const SatProblems = ({ satelliteId }) => {
  const adminSignedIn = useAdminSignedIn();
  const [data, setData] = React.useState(null);
  React.useEffect(() => {
    setData(null);
    if (!adminSignedIn) return undefined;
    let alive = true;
    const load = async () => {
      try {
        const d = await apiGet(`/api/satellites/${encodeURIComponent(satelliteId)}/problems`, { quiet: true });
        if (alive) setData(d);
      } catch (e) { /* keep the last */ }
    };
    load();
    const timer = setInterval(load, 15000);
    return () => { alive = false; clearInterval(timer); };
  }, [satelliteId, adminSignedIn]);
  if (!adminSignedIn || !data) return null;
  const last = data.last_problem;
  const errors = data.errors || [];
  const closes = data.closes || [];
  const unknown = data.unknown_attempts;
  if (!errors.length && !closes.length && !unknown) return null;
  const lines = (title, list) => list.length > 0 && (
    <>
      <div style={{ marginTop: 6, color: 'var(--fg-muted)' }}>{title}</div>
      <ul style={{ margin: 0, paddingLeft: 16 }}>
        {list.map((e, i) => (
          <li key={`${e.at}-${i}`}>
            {relTime(e.at)}: {e.label}
            <span style={{ color: 'var(--fg-faint)' }}>
              {e.times > 1 ? ` · ${e.times} times` : ''}
              {e.connected_sec != null ? ` · after ${satConnectedFor(e.connected_sec)} connected` : ''}
              {e.version ? ` · version ${e.version}` : ''}
              {e.address_family ? ` · ${e.address_family === 'ipv6' ? 'IPv6' : 'IPv4'}` : ''}
            </span>
          </li>
        ))}
      </ul>
    </>
  );
  return (
    <>
      <div className="label">history</div>
      <div className="sat-last-problem">
        {last ? <>Last problem: {relTime(last.at)}, {last.label}</> : 'No problems in the last 30 days.'}
        <details>
          <summary>details</summary>
          {lines('Problems', errors)}
          {lines('Disconnects', closes)}
          {unknown && (
            <div style={{ marginTop: 6, color: 'var(--fg-muted)' }}>
              Unknown devices tried to connect: {unknown.count} {unknown.count === 1 ? 'time' : 'times'},
              {' '}last {relTime(unknown.last_at)}.
            </div>
          )}
        </details>
      </div>
    </>
  );
};

const satConnectedFor = (sec) => (
  sec < 60 ? `${sec} s` : sec < 3600 ? `${Math.round(sec / 60)} min` : `${Math.round(sec / 3600)} h`
);

const SatDeviceView = ({ sat, room, roomRow, sats, fire, refresh, onBack, onClose }) => {
  const [tab, setTab] = React.useState('controls');
  React.useEffect(() => { setTab('controls'); }, [sat.satellite_id]);
  // The mic DSP block is admin-only: hidden without the sign-in.
  const adminSignedIn = useAdminSignedIn();
  const s = satDeviceRow(sat, room, sats, roomRow);
  const online = s.status === 'online';
  const roomName = room ? room.name : null;
  const name = satelliteName(sat, roomName);
  // Wake words are the room's (one list per room): offered here on the
  // device that is the room's own row, read-only on the others.
  const wakeHere = !room || !roomRow || sat.satellite_id === roomRow.room_id;
  const tabs = [...SAT_DEVICE_TABS, ...(s.diagnostics ? [{ id: 'diagnostics', label: 'Diagnostics' }] : [])];
  const reasons = (s.health && s.health.reasons) || [];
  return (
    <div className="sat-device-view" data-satellite={sat.satellite_id}>
      <div style={{ padding: '10px 16px', borderBottom: '1px solid var(--border-soft)',
                    display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
        {onBack && <IconButton name="chevron-left" title="All satellites" onClick={onBack}/>}
        {SAT_KIND_ICON[s.kind || 'voice'] && <Icon name={SAT_KIND_ICON[s.kind || 'voice']} size={16}/>}
        <div style={{ fontSize: 15, fontWeight: 600, flex: 1, minWidth: 120 }}>{name}</div>
        <SatRoomBattery s={s} online={online}/>
        {!online && s.battery && s.battery.probably_out && (
          <span style={{ fontSize: 12, color: 'var(--fg-muted)' }}>probably out of battery</span>
        )}
        <SatHealthPill sat={sat}/>
      </div>
      {!room && (
        <div className="sat-no-room" style={{ padding: '10px 16px', fontSize: 12, color: 'var(--fg-muted)',
                                               borderBottom: '1px solid var(--border-soft)' }}>
          Not in a room yet. Its controls are all here; it joins a room when it is approved into one or moved.
        </div>
      )}
      {reasons.length > 0 && (
        <ul className="sat-health-reasons" aria-label={`${name}: what needs attention`}
            style={{ listStyle: 'none', margin: 0, padding: '8px 16px', borderBottom: '1px solid var(--border-soft)',
                     display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
          {reasons.map((r) => (
            <li key={r.code} data-code={r.code} data-severity={r.severity}
                style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
              <span className="sat-hmark inline" data-state={r.severity === 'info' ? 'ok' : r.severity} aria-hidden="true"/>
              {r.label}
            </li>
          ))}
        </ul>
      )}
      <Tabs tabs={tabs} value={tab} onChange={setTab} padX={16}/>
      {tab === 'controls' && (
        <>
          <div style={{ padding: '12px 16px', display: 'grid', gridTemplateColumns: '110px 1fr', rowGap: 8, fontSize: 12,
                        borderBottom: '1px solid var(--border-soft)' }}>
            <div className="label">satellite id</div>
            <div className="mono" style={{ userSelect: 'all' }}>{sat.satellite_id}</div>
            {sat.music && (
              <>
                <div className="label">music</div>
                <div className="sat-music-path" data-path={sat.music.path}>{sat.music.label}</div>
              </>
            )}
            {sat.last_close && (
              <>
                <div className="label">last disconnect</div>
                <div className="sat-last-close">{relTime(sat.last_close.at)}: {sat.last_close.label}</div>
              </>
            )}
            <SatProblems satelliteId={sat.satellite_id}/>
            {(s.kind || 'voice') === 'voice' && (
              <>
                <div className="label">red light</div>
                <div className="sat-red-light">
                  A red light that stays solid usually means a call or drop-in is on in this room, not a fault.
                  If none is, the satellite couldn't start: check its microphone and restart it.
                </div>
              </>
            )}
            <div className="label">type</div>
            <div className="mono">
              {s.sat_type}
              {!s.mic_enabled && <span style={{ color: 'var(--fg-faint)' }}> · voice input off</span>}
            </div>
            {s.hardware && (
              <>
                <div className="label">hardware</div>
                <div className="mono" style={{ color: 'var(--fg-muted)' }}>{s.hardware}</div>
              </>
            )}
            {satBoardLabel(s) && (
              <>
                <div className="label">board</div>
                <div className="mono" style={{ color: 'var(--fg-muted)' }}>
                  {satBoardLabel(s)}{satBoardLabel(s) !== s.board ? ` · ${s.board}` : ''}
                </div>
              </>
            )}
            {s.wakes_on && s.wakes_on.text && (
              <>
                <div className="label">{(s.wakes_on.words || []).length > 1 ? 'wake words' : 'wake word'}</div>
                {wakeHere ? <RoomWakeWords s={s} fire={fire} refresh={refresh}/>
                          : <div className="mono">{s.wakes_on.text}</div>}
              </>
            )}
            <div className="label">voice</div>
            <RoomVoicePicker s={s} fire={fire} refresh={refresh}/>
            <div className="label">version</div>
            <div className="mono" style={{ color: s.version ? 'var(--fg)' : 'var(--fg-faint)' }}>{s.version || '—'}</div>
            <div className="label">last heard</div>
            <div className="mono" style={{ color: 'var(--fg-muted)' }}>
              {online ? 'active now' : (sat.last_seen_at || satLastSeen(s)) ? relTime(sat.last_seen_at || satLastSeen(s)) : 'never'}
            </div>
            <div className="label">pairing</div>
            <div style={{ fontSize: 12 }}>
              {s.pairing && s.pairing.paired
                ? <span style={{ color: 'var(--ok-ink)' }}>paired</span>
                : <span style={{ color: 'var(--fg-faint)' }}>unpaired</span>}
            </div>
          </div>
          {online && <VolumeControl s={s} fire={fire}/>}
          {s.sat_type === 'video' && satCan(s, 'display') && <VideoControls s={s} fire={fire}/>}
          <SatMaintenance s={s} fire={fire} onClose={onClose} refresh={refresh}/>
        </>
      )}
      {tab === 'settings' && <SatHealthCard room={s.room_id} online={online}/>}
      {tab === 'settings' && s.board === 'android_room' && <RoomBatterySettings room={s.room_id} fire={fire}/>}
      {tab === 'settings' && online && adminSignedIn && satMicDspTargets(s).map((id) => <SatMicDspControl key={id} s={s} satId={id} fire={fire}/>)}
      {tab === 'settings' && (satCan(s, 'config')
        ? <RoomSettingsBody room={s.room_id} fire={fire}/>
        : (s.board === 'android_room' || s.board === 'ios_room')
          ? <div style={{ padding: '12px 16px', fontSize: 12, color: 'var(--fg-muted)' }}>
              The phone’s other settings stay on the phone itself.
            </div>
          : <Empty glyph="sleeping" title="settings stay on the device"
                   sub={`${satBoardLabel(s) ? `this ${satBoardLabel(s)}` : 'this device'} didn't offer remote settings — change them on the device itself`}/>)}
      {/* support_session.jsx (1.5.0); a page that didn't load it has no control. */}
      {tab === 'settings' && typeof SatSupportControl !== 'undefined' && <SatSupportControl s={s} fire={fire} refresh={refresh}/>}
      {tab === 'logs' && <RoomLogsBody room={s.room_id} online={online}/>}
      {tab === 'diagnostics' && (s.diagnostics
        ? <RoomDiagnosticsBody room={s.room_id} fire={fire}/>
        : <Empty glyph="sleeping" title="no checks for this device"
                 sub={online ? 'this device didn’t offer diagnostics' : 'this device isn’t connected'}/>)}
    </div>
  );
};

/* ---- Broadcast composer ----------------------------------- */
/* The read-back before an announcement goes out, worded as typed chat's
 * ("Here's the announcement: X. Should I send it to every room?",
 * domovoi/handlers/intercom.py _announcement_line): the words as their own
 * sentence, then the question (HOME-01). */
const announceReadBack = (words) => {
  let said = String(words || '').split(/\s+/).filter(Boolean).join(' ');
  if (!/[.!?…]$/.test(said)) said += '.';
  return { said: `Here's the announcement: ${said}`, ask: 'Should I send it to every room?' };
};

/* Send or Cancel for the announcement on hold: focus lands on Send, and
 * Escape (anywhere in it) cancels. */
const AnnounceConfirm = ({ words, onSend, onCancel, busy }) => {
  const sendRef = React.useRef(null);
  // Focus moves to Send once the key event that opened this is over, never
  // inside it (the browser's Enter activation would press the button).
  React.useEffect(() => {
    const t = setTimeout(() => {
      try { if (sendRef.current && sendRef.current.focus) sendRef.current.focus(); } catch { /* no focus here */ }
    }, 0);
    return () => clearTimeout(t);
  }, [words]);
  const rb = announceReadBack(words);
  return (
    <div className="announce-confirm" role="alertdialog" aria-label="send this announcement?"
         onKeyDown={(e) => { if (e.key === 'Escape') { e.preventDefault(); onCancel(); } }}
         style={{ display: 'flex', flexDirection: 'column', gap: 8, padding: '10px 12px', fontSize: 13,
                  borderRadius: 'var(--r-sm)', border: '1px solid var(--border)', background: 'var(--card)' }}>
      <div style={{ wordBreak: 'break-word' }}>{`${rb.said} ${rb.ask}`}</div>
      <div style={{ display: 'flex', gap: 8, justifyContent: 'flex-end' }}>
        <button type="button" className="btn btn-secondary" onClick={onCancel} disabled={busy}>Cancel</button>
        <button type="button" className="btn btn-primary" ref={sendRef} onClick={onSend} disabled={busy}>
          <Icon name="megaphone" size={14}/>Send
        </button>
      </div>
    </div>
  );
};

/* `compact` is Home's one-line "say something in every room": the same
 * send, the same partial-delivery toast, in a row that fits a phone.
 * Neither form sends at once: the button (or Enter) reads the
 * announcement back with Send and Cancel first, as typed chat does
 * (HOME-01). */
const Broadcast = ({ onlineCount, fire, compact = false }) => {
  const [msg, setMsg] = React.useState('');
  const [held, setHeld] = React.useState(null);   // the words waiting for Send
  const [busy, setBusy] = React.useState(false);
  // Explicit feedback on the no-op branches. The button is also
  // styled `:disabled` for these cases, but Enter-key submission +
  // DevTools-tampering can still get here, and a silent bail leaves
  // the user thinking the button is broken.
  const ready = () => {
    if (!msg.trim()) {
      fire('type a message first');
      return false;
    }
    if (onlineCount === 0) {
      fire('no rooms connected — nothing to broadcast to');
      return false;
    }
    return true;
  };
  const ask = () => { if (ready()) setHeld(msg.trim()); };
  // Enter opens the read-back and nothing else: its default action is
  // stopped here. React renders the confirm and moves focus to its Send
  // within this same key event, and the browser's own Enter activation then
  // landed on that focused button and sent at once (HOME-01, Testing's web
  // board, 2026-12-04: "supper in five" + Enter spoke in every room).
  const askOnEnter = (e) => {
    if (e.key !== 'Enter') return;
    if (e.preventDefault) e.preventDefault();
    if (e.stopPropagation) e.stopPropagation();
    ask();
  };
  const cancel = () => setHeld(null);
  const send = async () => {
    const words = held;
    if (!words) return;
    if (onlineCount === 0) {
      fire('no rooms connected — nothing to broadcast to');
      setHeld(null);
      return;
    }
    // The read-back closes and the box clears the moment Send is pressed.
    // The core answers only once every room has been sent the speech (its
    // text-to-speech first), a few seconds in which the read-back used to
    // sit on screen with Send busy (HOME-01, Testing's web board
    // 2026-12-05). The outcome still arrives as a toast below, and a
    // failure puts the words back in an empty box to try again.
    setHeld(null);
    setMsg((m) => (m.trim() === words ? '' : m));
    setBusy(true);
    try {
      // Inspect the server's reported `announced_to` rather than
      // assuming everything reached the speakers. The core returns a
      // 200 even when some rooms had dead WSes underneath the active-
      // sessions map; the truth is in this list.
      const result = await apiPost('/api/satellites/announce-all', { message: words });
      const delivered = Array.isArray(result?.announced_to) ? result.announced_to : [];
      const later = Array.isArray(result?.after_call) ? result.after_call : [];
      watchHeldAnnouncements(result?.held);
      if (delivered.length === 0) {
        fire('broadcast queued but no rooms accepted it (dead connections?)');
      } else if (later.length) {
        fire(`broadcast to ${delivered.length} room${delivered.length === 1 ? '' : 's'}. ` +
             `On a call, so they hear it if the call ends within 30 minutes: ${later.join(', ')}`);
      } else if (delivered.length < onlineCount) {
        fire(`broadcast partial — ${delivered.length}/${onlineCount} reached (${delivered.join(', ')})`);
      } else {
        fire(`broadcasted to ${delivered.length} room${delivered.length === 1 ? '' : 's'}`);
      }
    } catch (e) {
      reportMutationFailure(fire, 'broadcast', e);
      setMsg((m) => (m.trim() ? m : words));
    } finally { setBusy(false); }
  };
  const confirm = held ? <AnnounceConfirm words={held} onSend={send} onCancel={cancel} busy={busy}/> : null;
  if (compact) {
    const none = onlineCount === 0;
    return (
      <Card title="announce"
            action={<Pill tone={none ? 'idle' : 'live'} live={!none}>{none ? 'no rooms online' : `${onlineCount} online`}</Pill>}>
        {/* Heights live in styles.css (.broadcast-compact), not inline,
            so Home's phone block can make both 44px touch targets; on a
            phone the label hides and the megaphone button is the send. */}
        <div className="broadcast-compact" style={{ display: 'flex', gap: 8, padding: '6px 16px 10px' }}>
          <input value={msg} onChange={e => { setMsg(e.target.value); setHeld(null); }}
                 onKeyDown={askOnEnter}
                 aria-label="announcement"
                 placeholder="say something in every room" disabled={none}
                 style={{ flex: 1, minWidth: 0, font: 'inherit', fontSize: 13, padding: '0 12px',
                          borderRadius: 'var(--r-sm)', border: '1px solid var(--border)',
                          background: 'var(--card)', color: 'var(--fg)', boxShadow: 'var(--inner-highlight)' }}/>
          <Button variant="primary" icon="megaphone" title="announce in every room"
                  aria-label="announce in every room"
                  disabled={!msg.trim() || none} onClick={() => { ask(); }}>
            <span className="broadcast-send-label">send</span>
          </Button>
        </div>
        {confirm && <div style={{ padding: '0 16px 10px' }}>{confirm}</div>}
      </Card>
    );
  }
  return (
    <Card>
      <div style={{ padding: '14px 16px', borderBottom: '1px solid var(--border-soft)',
                    display: 'flex', alignItems: 'center', gap: 10 }}>
        <Icon name="megaphone" size={15}/>
        <div style={{ fontSize: 14, fontWeight: 600 }}>Broadcast</div>
        <Pill tone={onlineCount > 0 ? 'live' : 'idle'} live={onlineCount > 0}>
          {onlineCount} online
        </Pill>
      </div>
      <div style={{ padding: 16, background: 'var(--sunken)' }}>
        <div style={{ fontSize: 12, color: 'var(--fg-muted)', marginBottom: 10 }}>
          Speaks in every connected room at once.
        </div>
        <div style={{ display: 'flex', gap: 8 }}>
          <input value={msg} onChange={e => { setMsg(e.target.value); setHeld(null); }}
                 onKeyDown={askOnEnter}
                 placeholder="dinner's ready" disabled={onlineCount === 0}
                 style={{ flex: 1, minWidth: 0, font: 'inherit', fontSize: 14, height: 38, padding: '0 12px',
                          borderRadius: 'var(--r-sm)', border: '1px solid var(--border)',
                          background: 'var(--card)', color: 'var(--fg)', boxShadow: 'var(--inner-highlight)' }}/>
          <Button variant="primary" icon="megaphone" disabled={!msg.trim() || onlineCount === 0} onClick={ask}>
            broadcast
          </Button>
        </div>
        {confirm && <div style={{ marginTop: 10 }}>{confirm}</div>}
      </div>
    </Card>
  );
};

/* ---- Groups (V060) ------------------------------------------------
 * Named sets of rooms the household makes ("upstairs", "the north wing"),
 * so "play jazz upstairs" plays in all of them at once: one shared queue,
 * the same music in each. Made, renamed, re-roomed and deleted here (no
 * screen of its own). "Everywhere" needs no group. */

const groupInputStyle = {
  width: '100%', font: 'inherit', fontSize: 13, height: 32, padding: '0 10px',
  borderRadius: 'var(--r-sm)', border: '1px solid var(--border)',
  background: 'var(--card)', color: 'var(--fg)', boxShadow: 'var(--inner-highlight)',
  boxSizing: 'border-box',
};

const MusicGroupForm = ({ initial, roomIds, busy, onSave, onCancel }) => {
  const [name, setName] = React.useState(initial ? initial.name : '');
  const [picked, setPicked] = React.useState(() => new Set(initial ? initial.rooms : []));
  const toggle = (r) => setPicked((p) => {
    const next = new Set(p);
    if (next.has(r)) next.delete(r); else next.add(r);
    return next;
  });
  const ready = name.trim().length > 0 && picked.size >= 2 && !busy;
  return (
    <form onSubmit={(e) => { e.preventDefault(); if (ready) onSave(name.trim(), [...picked]); }}
          style={{ display: 'flex', flexDirection: 'column', gap: 10, padding: '12px 16px',
                   background: 'var(--sunken)', borderBottom: '1px solid var(--border-soft)' }}>
      <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12, color: 'var(--fg-muted)' }}>
        name
        <input value={name} maxLength={40} onChange={(e) => setName(e.target.value)}
               placeholder="upstairs" aria-label="group name" style={groupInputStyle}/>
      </label>
      <fieldset style={{ border: 'none', padding: 0, margin: 0 }}>
        <legend style={{ fontSize: 12, color: 'var(--fg-muted)', marginBottom: 6 }}>rooms (two or more)</legend>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
          {roomIds.map((r) => (
            <label key={r} style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 13,
                                    padding: '6px 10px', borderRadius: 'var(--r-sm)', minHeight: 32,
                                    border: '1px solid var(--border)', background: 'var(--card)' }}>
              <input type="checkbox" checked={picked.has(r)} onChange={() => toggle(r)}/>
              {r}
            </label>
          ))}
        </div>
      </fieldset>
      <div style={{ display: 'flex', gap: 8, justifyContent: 'flex-end' }}>
        <Button type="button" onClick={onCancel} disabled={busy}>cancel</Button>
        <Button type="submit" variant="primary" icon="check" disabled={!ready}>save</Button>
      </div>
    </form>
  );
};

const MusicGroupsCard = ({ sats, fire }) => {
  const { data, error, refresh } = useApiObject('/api/music/groups',
                                                { eventTypes: ['music.now_playing.changed'], quiet: true });
  const [editing, setEditing] = React.useState(null);   // 'new' | group id | null
  const [busy, setBusy] = React.useState(false);
  const groups = (data && data.groups) || [];
  const roomIds = [...new Set(sats.map((s) => s.room_id))].sort();
  if (error && error.status === 401) return null;   // not the household's view

  const save = async (name, rooms) => {
    setBusy(true);
    try {
      if (editing === 'new') await apiPost('/api/music/groups', { name, rooms });
      else await apiPatch(`/api/music/groups/${editing}`, { name, rooms });
      fire(editing === 'new' ? `group ${name} made` : `group ${name} saved`);
      setEditing(null);
    } catch (e) {
      // The server says why a name can't be used, in words.
      if (e && e.status === 400) fire(apiErrorText(e));
      else reportMutationFailure(fire, 'save the group', e);
    } finally {
      setBusy(false);
      refresh();
    }
  };
  const remove = async (g) => {
    if (!await askConfirm(`Delete the group ${g.name}?\n\nMusic playing in its rooms keeps playing.`)) return;
    setBusy(true);
    try {
      await apiDelete(`/api/music/groups/${g.id}`);
      fire(`group ${g.name} deleted`);
    } catch (e) {
      reportMutationFailure(fire, 'delete the group', e);
    } finally {
      setBusy(false);
      refresh();
    }
  };

  return (
    <Card>
      <div style={{ padding: '14px 16px', borderBottom: '1px solid var(--border-soft)',
                    display: 'flex', alignItems: 'center', gap: 10 }}>
        <Icon name="speaker" size={15}/>
        <div style={{ fontSize: 14, fontWeight: 600 }}>Groups</div>
        <span style={{ flex: 1 }}/>
        {editing === null && roomIds.length >= 2 && (
          <Button icon="plus" disabled={busy} onClick={() => setEditing('new')}>new group</Button>
        )}
      </div>
      <div style={{ padding: '10px 16px', fontSize: 12, color: 'var(--fg-muted)',
                    borderBottom: '1px solid var(--border-soft)' }}>
        Rooms in a group play the same music together: say "play jazz upstairs", or use a room's
        share button on Home. "Everywhere" needs no group. Each room keeps its own volume. Speakers
        you can hear from the same spot may sound a little out of step.
      </div>
      {editing === 'new' && (
        <MusicGroupForm roomIds={roomIds} busy={busy} onSave={save} onCancel={() => setEditing(null)}/>
      )}
      {groups.length === 0 && editing !== 'new' && (
        <div style={{ padding: '14px 16px', fontSize: 13, color: 'var(--fg-faint)' }}>
          {roomIds.length >= 2 ? 'no groups yet' : 'set up two rooms to make a group'}
        </div>
      )}
      {groups.map((g) => (editing === g.id ? (
        <MusicGroupForm key={g.id} initial={g} roomIds={[...new Set([...roomIds, ...g.rooms])].sort()}
                        busy={busy} onSave={save} onCancel={() => setEditing(null)}/>
      ) : (
        <div key={g.id} className="music-group-row"
             style={{ display: 'flex', alignItems: 'center', gap: 10, padding: '10px 16px',
                      borderBottom: '1px solid var(--border-soft)', flexWrap: 'wrap' }}>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 2, minWidth: 0, flex: 1 }}>
            <span style={{ fontSize: 14, fontWeight: 500 }}>{g.name}</span>
            <span style={{ fontSize: 12, color: 'var(--fg-muted)' }}>{g.rooms.join(', ')}</span>
          </div>
          <IconButton name="pencil" title={`rename ${g.name} or pick its rooms`} aria-label={`edit ${g.name}`}
                      disabled={busy || editing !== null} onClick={() => setEditing(g.id)}/>
          <IconButton name="trash-2" title={`delete ${g.name}`} aria-label={`delete ${g.name}`}
                      disabled={busy || editing !== null} onClick={() => remove(g)}/>
        </div>
      )))}
    </Card>
  );
};

/* ---- Page ------------------------------------------------- */
/* ---- USB adoption: pending devices + adopt modal -------------------
 * An unprovisioned satellite plugged into the server's USB port shows up
 * here (satellites.pending.changed). Adopt = name it + hand it Wi-Fi; the
 * backend preseeds pairing and writes the provision file to the device.
 * The PSK lives only in modal state and is cleared on close. */

const adoptInputStyle = {
  width: '100%', font: 'inherit', fontSize: 13, height: 32, padding: '0 10px',
  borderRadius: 'var(--r-sm)', border: '1px solid var(--border)',
  background: 'var(--card)', color: 'var(--fg)', boxShadow: 'var(--inner-highlight)',
  boxSizing: 'border-box',
};

const AdoptModal = ({ pending, sats, force, onClose, onAdopted, fire }) => {
  const [roomId, setRoomId] = React.useState(force && pending.already_adopted_as ? pending.already_adopted_as : '');
  const [roomLabel, setRoomLabel] = React.useState('');
  const [ssid, setSsid] = React.useState('');
  const [psk, setPsk] = React.useState('');
  const [showPsk, setShowPsk] = React.useState(false);
  const [country, setCountry] = React.useState('');
  const profiles = pending.profiles_supported && pending.profiles_supported.length
    ? pending.profiles_supported
    : ['respeaker_2mic_hat', 'xvf3800_usb', 'radxa_zero3w_video'];
  const [profile, setProfile] = React.useState(
    pending.sat_type === 'video' && profiles.includes('radxa_zero3w_video')
      ? 'radxa_zero3w_video' : profiles[0]
  );
  const [busy, setBusy] = React.useState(false);
  const [err, setErr] = React.useState(null);

  const idOk = /^[a-z][a-z0-9_]{0,31}$/.test(roomId);
  const collision = !force && sats.some(s => s.room_id === roomId);
  const canSubmit = idOk && !collision && ssid.trim() && psk.length >= 8 &&
    (!country || /^[A-Z]{2}$/.test(country)) && !busy;

  const close = () => { setPsk(''); onClose(); };

  const submit = async () => {
    if (!canSubmit) return;
    setBusy(true);
    setErr(null);
    try {
      await apiPost(`/api/satellites/pending/${encodeURIComponent(pending.pending_id)}/adopt`, {
        room_id: roomId,
        room_label: roomLabel.trim() || null,
        wifi_ssid: ssid.trim(),
        wifi_psk: psk,
        wifi_country: country || null,
        device_profile: profile,
        force: !!force,
      });
      fire(`provisioned ${roomId} — safe to unplug once the drive disappears`);
      setPsk('');
      onAdopted(pending.pending_id, roomId);
    } catch (e) {
      if (e.status === 409) setErr(e.message.includes('re-announced') ? 'device re-announced itself — close and retry' : `room "${roomId}" already exists`);
      else if (e.status === 410) setErr('device was unplugged');
      else setErr(`adopt failed: ${e.message}`);
    } finally {
      setBusy(false);
    }
  };

  const row = (label, node) => (
    <div style={{ marginBottom: 12 }}>
      <div className="label" style={{ marginBottom: 4 }}>{label}</div>
      {node}
    </div>
  );

  return (
    <div style={{ position: 'fixed', inset: 0, zIndex: 60, display: 'flex',
                  alignItems: 'center', justifyContent: 'center',
                  background: 'oklch(0.1 0 0 / 0.5)' }}
         onClick={close}>
      <div onClick={e => e.stopPropagation()}
           style={{ width: 420, maxWidth: 'calc(100vw - 32px)', maxHeight: '90vh', overflowY: 'auto',
                    background: 'var(--card)', border: '1px solid var(--border)',
                    borderRadius: 'var(--r-lg)', boxShadow: 'var(--shadow-md), var(--inner-highlight)',
                    padding: 20 }}>
        <div style={{ fontSize: 16, fontWeight: 600, marginBottom: 4 }}>
          {force ? 'set up this room again' : 'adopt as a room'}
        </div>
        <div className="mono" style={{ fontSize: 11, color: 'var(--fg-muted)', marginBottom: 16 }}>
          {pending.model || pending.board || 'unknown board'}
          {pending.mac && ` · ${pending.mac.slice(-8)}`}
          {' · '}{pending.sat_type}
        </div>

        {row('room name', (
          <>
            <input value={roomId} onChange={e => setRoomId(e.target.value)} style={adoptInputStyle}
                   placeholder="kitchen, livingroom_tv, …" autoFocus disabled={force && !!pending.already_adopted_as}/>
            {roomId && !idOk && <div className="mono" style={{ fontSize: 11, color: 'var(--err-ink)', marginTop: 4 }}>lowercase letters, digits, _ — must start with a letter</div>}
            {collision && <div className="mono" style={{ fontSize: 11, color: 'var(--err-ink)', marginTop: 4 }}>that name is taken</div>}
          </>
        ))}
        {row('room label (optional — groups several devices in one room)', (
          <input value={roomLabel} onChange={e => setRoomLabel(e.target.value)} style={adoptInputStyle}
                 placeholder="Living Room"/>
        ))}
        {row('wi-fi network', (
          <input value={ssid} onChange={e => setSsid(e.target.value)} style={adoptInputStyle}
                 placeholder="SSID"/>
        ))}
        {row('wi-fi password', (
          <div style={{ display: 'flex', gap: 6 }}>
            <input value={psk} onChange={e => setPsk(e.target.value)} style={{ ...adoptInputStyle, flex: 1 }}
                   type={showPsk ? 'text' : 'password'} placeholder="8+ characters"/>
            <IconButton name={showPsk ? 'eye-off' : 'eye'} title={showPsk ? 'hide' : 'show'}
                        onClick={() => setShowPsk(v => !v)}/>
          </div>
        ))}
        {row('wi-fi country (optional, 2-letter)', (
          <input value={country} onChange={e => setCountry(e.target.value.toUpperCase())}
                 style={{ ...adoptInputStyle, width: 90 }} placeholder="US" maxLength={2}/>
        ))}
        {row('mic board profile', (
          <select value={profile} onChange={e => setProfile(e.target.value)}
                  style={{ ...adoptInputStyle, height: 34 }}>
            {profiles.map(p => <option key={p} value={p}>{p}</option>)}
          </select>
        ))}

        {err && <div className="mono" style={{ fontSize: 12, color: 'var(--err-ink)', marginBottom: 10 }}>{err}</div>}

        <div style={{ display: 'flex', gap: 8, justifyContent: 'flex-end', marginTop: 6 }}>
          <Button onClick={close}>Cancel</Button>
          <Button variant="primary" icon="plug" disabled={!canSubmit} onClick={submit}>
            {busy ? 'provisioning…' : force ? 'Re-provision' : 'Adopt'}
          </Button>
        </div>
      </div>
    </div>
  );
};

/* ---- Wi-Fi onboarding: satellites waiting for a human ---------------
 *
 * A satellite set up through its own Wi-Fi portal can't be preseeded — the
 * server was never part of that exchange — so it parks here instead of
 * claiming its room on trust. It shows a six-digit code and says it out
 * loud; typing that code in is what makes this a decision about the device
 * in the room rather than about whoever connected first.
 *
 * The code is deliberately NOT in this payload. A code printed next to the
 * approve button would be a label again — the whole point is that only
 * someone who can see or hear the device knows it. The server compares it
 * and counts the attempts.
 */
const APPROVAL_CODE_LEN = 6;

/* Which refusals belong BESIDE THE CODE BOX rather than in a toast.
 *
 * The approve route is admin-gated at both hops, so data.js's generic
 * auth retry treats any 401/403 on it as "sign in again" — it opens the
 * admin-password modal and replays once a bearer exists. That is right
 * for a refusal about WHO is asking and wrong for a refusal about WHAT
 * was typed: one mistyped digit used to throw the owner out of the approval
 * he was standing in front of and into the password prompt, and the
 * first refusal arrived as `approve failed: 403 Forbidden:
 * {"detail":"…"}` — a status line and a JSON blob — in a toast (F-050).
 *
 * The core answers every refusal about the request itself on a status
 * that is not about credentials — 422 wrong code, 400 no code or
 * non-digits, 409 nothing pending / no code on file, 429 the room's
 * budget for the moment. Those land here, at the field, in the server's
 * own words. Anything else — an unreachable core, a real 401 — is not
 * this field's business and keeps the toast (and, for a genuine sign-in
 * problem, the modal data.js opens for it).
 *
 * `tone` is the difference between "that did not work" and "not just
 * yet": a 429 is a WAIT. Nothing was lost, nothing is banned, and the
 * satellite is still asking — so it must not be painted as a failure.
 *
 * `marksTheCode` is narrower still, and only true when the DIGITS are
 * what was wrong (422, 400). A 409 says the request is no longer there
 * — someone else approved it, or it was rejected — and a 429 says not
 * yet; reddening the box in either case would accuse the operator of a
 * typo he did not make.
 */
const APPROVAL_REFUSALS = {
  400: { tone: 'err', marksTheCode: true },    // nothing typed, or not digits
  422: { tone: 'err', marksTheCode: true },    // wrong code
  409: { tone: 'err', marksTheCode: false },   // nothing pending / no code on file
  429: { tone: 'wait', marksTheCode: false },  // the room's budget, for now
};
/* NOT CLIPPED, and that is the whole point of the second argument.
 *
 * This text lands in a card that wraps, next to the box the operator is
 * typing into; there is no width it has to fit. It used to be cut at
 * 400 characters, which was longer than the refusals of the day and
 * shorter than the throttle sentence that replaced them — so the 429
 * arrived ending "…and it is the code column of th": mid-word, with the
 * third of the three recovery routes gone, reading like a broken
 * dashboard rather than like advice. A cap chosen to be "big enough"
 * is a cap somebody's next sentence walks past without telling anyone.
 *
 * `apiErrorText`'s clipping is fixed too (it now stops at a word and
 * says it was cut), because a toast still has a size. This one has
 * none, so it asks for none. */
const approvalFieldError = (e) => {
  const shape = APPROVAL_REFUSALS[(e && e.status) || 0];
  if (!shape) return null;
  return { ...shape, text: apiErrorText(e, 0) };
};

const ApprovalCard = ({ a, rooms = [], busy, error, onApprove, onReject, onClearError }) => {
  const [code, setCode] = React.useState('');
  // Which room is it in? The room the device asked for when that room has a
  // name here; otherwise a room of its own, as before 1.5.0 (or a new one).
  const asked = a.requested_room && a.requested_room_name
    && rooms.some(r => r.room_id === a.requested_room) ? a.requested_room : '';
  const [roomPick, setRoomPick] = React.useState(asked);
  const [roomName, setRoomName] = React.useState('');
  const roomOk = roomChoiceReady(roomPick, roomName, true);
  const ready = code.length >= 4 && !busy && roomOk;
  const submit = () => { if (ready) onApprove(a, code, roomChoiceBody(roomPick, roomName)); };
  // Typing is the operator answering the message, so it goes. The digits
  // stay: fixing the one that was wrong beats retyping all six, and the
  // budget is five tries.
  const retype = (v) => {
    setCode(v);
    if (error && onClearError) onClearError();
  };
  return (
    <Card>
      <div style={{ display: 'flex', alignItems: 'center', gap: 14, padding: '12px 16px',
                    flexWrap: 'wrap' }}>
        <div style={{ flex: 1, minWidth: 200 }}>
          <div style={{ fontWeight: 600 }}>{a.satellite_id || a.room_id}</div>
          <div style={{ fontSize: 12, color: 'var(--fg-muted)' }}>
            {(a.board && (SAT_BOARD_LABELS[a.board] || a.board)) || 'unknown board'}
            {a.mac ? ` · ${a.mac.slice(-8)}` : ''}
            {' · '}{a.sat_type || 'voice'}
            {/* How many times the DEVICE has re-announced itself, which is
              * not a budget and not the approval-code attempt counter
              * (that one is the server's, 5 per room per 5 minutes, and
              * lives nowhere on this page). "N attempts" next to a code
              * box read as a limit running down — F-049. */}
            {a.attempts > 1
              ? <span title="times this room has asked to be approved — not a limit">
                  {' · '}asked {a.attempts} times
                </span>
              : null}
          </div>
        </div>
        <div style={{ flexBasis: '100%', order: 5 }}>
          <div className="label" style={{ marginBottom: 4 }}>Which room is it in?</div>
          <RoomPicker rooms={rooms} value={roomPick} onChange={setRoomPick}
                      newName={roomName} onNewName={setRoomName}
                      none="A room of its own" label="which room is it in"/>
        </div>
        <input value={code}
               onChange={e => retype(e.target.value.replace(/\D/g, '').slice(0, 10))}
               onKeyDown={e => { if (e.key === 'Enter') submit(); }}
               inputMode="numeric" autoComplete="off" spellCheck={false}
               aria-label={`approval code for ${a.room_id}`}
               aria-invalid={error && error.marksTheCode ? true : undefined}
               placeholder={'0'.repeat(APPROVAL_CODE_LEN)} disabled={busy}
               className="mono"
               style={{ width: 130, fontSize: 20, letterSpacing: '0.16em', height: 38,
                        textAlign: 'center', padding: '0 10px',
                        borderRadius: 'var(--r-sm)',
                        border: `1px solid ${error && error.marksTheCode
                                   ? 'var(--err)' : 'var(--border)'}`,
                        background: 'var(--card)', color: 'var(--fg)',
                        boxShadow: 'var(--inner-highlight)' }}/>
        <Button variant="primary" icon="check" disabled={!ready}
                onClick={submit}>approve</Button>
        <Button variant="ghost" icon="x" disabled={busy}
                onClick={() => onReject(a)}>reject</Button>
      </div>
      {error && (
        <div role="alert"
             style={{ padding: '0 16px 10px', fontSize: 12, lineHeight: 1.5,
                      color: error.tone === 'wait' ? 'var(--warn-ink)' : 'var(--err-ink)' }}>
          {error.text}
        </div>
      )}
      {!error && a.waiting_for_device && (
        <div style={{ padding: '0 16px 10px', fontSize: 12, lineHeight: 1.5, color: 'var(--fg-muted)' }}>
          Code sent. Waiting for the room device to check it — it does on its next visit, within seconds.
        </div>
      )}
      {!error && !a.waiting_for_device && a.code_rejected && (
        <div role="alert" style={{ padding: '0 16px 10px', fontSize: 12, lineHeight: 1.5, color: 'var(--err-ink)' }}>
          The room device didn’t accept the last code typed here. Check the digits it’s saying and type them again.
        </div>
      )}
      <div style={{ padding: '0 16px 12px', fontSize: 12, color: 'var(--fg-muted)' }}>
        {a.has_code === false
          ? `This request arrived without a code — power-cycle the room device so it asks again with one.`
          : `Type the ${APPROVAL_CODE_LEN} digits the room device is showing and saying. Reading them off the device is what proves this request is the unit in front of you. Missed them? The code never changes — the room says it again every time it retries, and it is on the Pi in ~/.domovoi/approval_code.`}
      </div>
    </Card>
  );
};

const PendingSatCard = ({ p, adopted, onAdopt }) => {
  const failed = p.status === 'wifi_failed';
  const readopt = !!p.already_adopted_as;
  return (
    <div style={{ background: 'var(--card)', border: '1px solid var(--brand)',
                  borderRadius: 'var(--r-md)', boxShadow: 'var(--inner-highlight)',
                  padding: '14px 16px', display: 'flex', alignItems: 'center', gap: 12 }}>
      <Icon name="usb" size={18}/>
      <div style={{ flex: 1, minWidth: 0 }}>
        <div style={{ fontSize: 14, fontWeight: 600 }}>
          {p.parse_error ? 'unreadable setup drive' : (p.model || p.board || 'new room device')}
        </div>
        <div className="mono" style={{ fontSize: 11, color: 'var(--fg-muted)', marginTop: 2 }}>
          {p.parse_error
            ? p.parse_error
            : [
                p.mac && p.mac.slice(-8),
                p.sat_type,
                readopt && `already adopted as ${p.already_adopted_as}`,
              ].filter(Boolean).join(' · ')}
        </div>
        {failed && p.error && (
          <div className="mono" style={{ fontSize: 11, color: 'var(--err-ink)', marginTop: 2 }}>{p.error}</div>
        )}
      </div>
      {adopted ? (
        <Pill tone="live" live>provisioned — waiting for device</Pill>
      ) : p.parse_error ? (
        <Pill tone="warn">unreadable</Pill>
      ) : failed ? (
        <Button variant="primary" icon="wifi" onClick={() => onAdopt(p, true)}>Re-enter Wi-Fi</Button>
      ) : readopt ? (
        <Button icon="rotate-cw" onClick={async () => {
          if (await askConfirm(`Re-provision this device as "${p.already_adopted_as}"? Its pairing token is rotated — the previous device for that room stops matching.`)) onAdopt(p, true);
        }}>Re-provision</Button>
      ) : (
        <Button variant="primary" icon="plug" onClick={() => onAdopt(p, false)}>Adopt</Button>
      )}
    </div>
  );
};

/* ---- Add a spare device (S1, 2026-10-13) ------------------------------
 * A Linux laptop, a mini PC or a phone becomes a room. The admin names the
 * room; the server answers with one enrolment payload
 * (`domovoi-room:1?core=…&fp=…&room=…`, docs/uml/satellite-protocol.md)
 * shown two ways: inside a one-line install command for Linux, and as a
 * QR code for a phone's room mode. The payload carries no secret: the new
 * device still shows up above, waiting for its approval code. Admin only
 * (the route is too). The QR library loads only when a code is drawn. */
const _spareQrScript = { p: null };
const spareLoadQr = () => {
  if (window.qrcode) return Promise.resolve(window.qrcode);
  if (!_spareQrScript.p) {
    _spareQrScript.p = new Promise((resolve, reject) => {
      const el = document.createElement('script');
      el.src = '/vendor/qrcode/qrcode.js';
      el.onload = () => (window.qrcode ? resolve(window.qrcode) : reject(new Error('no qrcode')));
      el.onerror = () => { _spareQrScript.p = null; reject(new Error('the QR library did not load')); };
      document.head.appendChild(el);
    });
  }
  return _spareQrScript.p;
};

// The QR's modules, drawn as SVG squares (no innerHTML).
const SpareQr = ({ text }) => {
  const [matrix, setMatrix] = React.useState(null);
  const [err, setErr] = React.useState(null);
  React.useEffect(() => {
    let alive = true;
    setMatrix(null); setErr(null);
    spareLoadQr().then((qrcode) => {
      const qr = qrcode(0, 'M');
      qr.addData(text);
      qr.make();
      const n = qr.getModuleCount();
      const dark = [];
      for (let r = 0; r < n; r++) for (let c = 0; c < n; c++) if (qr.isDark(r, c)) dark.push([r, c]);
      if (alive) setMatrix({ n, dark });
    }).catch((e) => { if (alive) setErr(e.message || String(e)); });
    return () => { alive = false; };
  }, [text]);
  if (err) return <div style={{ fontSize: 12, color: 'var(--err-ink)' }}>couldn’t draw the QR code: {err}</div>;
  if (!matrix) return <div style={{ fontSize: 12, color: 'var(--fg-faint)' }}>drawing the QR code…</div>;
  const q = 4;   // the quiet zone, in modules
  const size = matrix.n + 2 * q;
  return (
    <svg className="spare-qr" role="img" aria-label="QR code of the enrolment payload"
         viewBox={`0 0 ${size} ${size}`} width="216" height="216" shapeRendering="crispEdges"
         style={{ background: '#fff', borderRadius: 'var(--r-sm)', flex: 'none' }}>
      <rect width={size} height={size} fill="#fff"/>
      {matrix.dark.map(([r, c]) => <rect key={`${r}-${c}`} x={c + q} y={r + q} width="1" height="1" fill="#000"/>)}
    </svg>
  );
};

/* The Windows laptop or PC (2026-10-13; the double-click Setup 2026-10-21).
 * First the Setup, DomovoiSatelliteSetup.exe, handed out by this server:
 * the link downloads it named so it carries this room's setup code and the
 * server, so nobody types anything (domovoi/satellite_setup.py; the code
 * names the enrolment payload for 24 hours and is not a password). It is
 * not signed by Microsoft yet (owner decision 2026-10-21), so SmartScreen
 * stops it once: the steps say what Windows shows and why. The PowerShell
 * command stays, under "advanced": the same trust model as the Linux one
 * (the bundle's SHA-256 is checked before anything runs, the server proves
 * its fingerprint before anything is written). Either way it installs for
 * the signed-in account only, with no administrator rights; the Python and
 * libraries come from this server's cache when an admin has fetched them,
 * else straight from python.org and PyPI, the same pinned files. */
const spareMb = (b) => b == null ? '—' : `${Math.round(b / 1e6)} MB`;
// The Setup's steps, when this server holds it: the code, the download,
// what the browser and SmartScreen show and why.
const SpareWindowsSetup = ({ ws, st }) => {
  const note = { fontSize: 12, color: 'var(--fg-muted)', lineHeight: 1.5 };
  return (
    <div className="spare-windows-setup" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
      <div className="spare-windows-code" style={{ display: 'flex', gap: 16, flexWrap: 'wrap', alignItems: 'baseline' }}>
        <div><span className="label">setup code</span>{' '}
          <b className="mono" style={{ fontSize: 18, letterSpacing: 1 }}>{ws.code_display || ws.code}</b></div>
        <div><span className="label">server</span> <span className="mono">{ws.server}</span></div>
      </div>
      <div style={{ fontSize: 11.5, color: 'var(--fg-faint)', lineHeight: 1.5 }}>
        The code works for 24 hours, for this room only. It is not a password: it tells Setup which
        server and which room, and Setup checks that the server answering really is this one.
      </div>
      <ol className="spare-windows-steps" style={{ ...note, margin: 0, paddingLeft: 18, display: 'flex', flexDirection: 'column', gap: 6 }}>
        <li>On that PC, signed in as the account it will run in, download the Setup:{' '}
          <a className="btn btn-primary spare-windows-download" href={ws.download_url}
             style={{ textDecoration: 'none', display: 'inline-flex', alignItems: 'center', gap: 6 }}>
            <Icon name="download" size={14}/>Download the Windows Setup ({spareMb(st.size)})
          </a>
          <div style={{ marginTop: 4 }}>Or type this into its browser:{' '}
            <span className="mono spare-windows-short" style={{ userSelect: 'all' }}>{ws.short_url}</span>.
            The file's name carries the code and the server, so Setup fills them in by itself.</div>
        </li>
        <li>Your browser may say the file isn't commonly downloaded or can't be downloaded securely
          (it comes over your home network, without https). Choose <b>Keep</b>.</li>
        <li>Open it. Windows shows a blue box, <b>“Windows protected your PC”</b>. Click <b>More info</b>,
          check that the app is <b>DomovoiSatelliteSetup</b>, then click <b>Run anyway</b>. Why: Domovoi isn't
          signed by Microsoft yet, so Windows doesn't recognise it; the file comes from your own
          Domovoi server.</li>
        <li>Follow Setup. Check that the setup code it shows is the one above. It needs no administrator
          rights, and stops on the PC that runs this Domovoi server. At the end it shows a six-digit
          approval code: type it above, under waiting for approval.</li>
      </ol>
    </div>
  );
};

// When this server doesn't hold the Setup: what would bring it, in plain
// words, and the button only when pressing it can work (a Linux server,
// and a release on GitHub that carries the Setup).
const SpareWindowsSetupOffer = ({ st, running, fetching, onGet }) => {
  const note = { fontSize: 11.5, color: 'var(--fg-faint)', lineHeight: 1.5 };
  if (!st) return null;
  if (st.windows_install) {
    return (
      <div className="spare-windows-setup-offer" style={note}>
        A double-click Setup comes with Domovoi's Windows Setup: once this server is updated with a
        DomovoiSetup.exe that carries it, it is offered here instead of the command.
      </div>
    );
  }
  if (!st.fetchable) {
    return (
      <div className="spare-windows-setup-offer" style={note}>
        {st.kit_note ? st.kit_note : st.internet_off
          ? 'Internet access is off (Settings → Privacy → Internet), so this server can’t get the double-click Setup; the command above does the same.'
          : 'A double-click Setup will be offered here once a Domovoi release carries it; until then, the command above does the same.'}
      </div>
    );
  }
  const where = st.fetchable === 'latest' ? 'the latest Domovoi release' : `Domovoi’s release ${st.fetchable}`;
  return (
    <div className="spare-windows-setup-offer" style={{ ...note, display: 'flex', flexDirection: 'column', gap: 6 }}>
      <div>Or, so nobody has to paste anything: this server can get the double-click Setup once (a few MB,
        from {where} on GitHub, checked against that release’s checksum list), and every Windows PC in
        the house then downloads it from here.</div>
      {st.fetch && st.fetch.ok === false && st.fetch.message &&
        <div role="alert" style={{ color: 'var(--err-ink)' }}>That didn’t work: {st.fetch.message}</div>}
      <div>
        <Button icon="download" disabled={running || fetching} onClick={onGet}>
          {running ? 'getting the Windows Setup…' : 'get the Windows Setup'}
        </Button>
      </div>
    </div>
  );
};

const SpareWindows = ({ res, fire }) => {
  const ws = res.windows_setup;
  const [rt, setRt] = React.useState(res.windows_runtime || null);
  const [fetching, setFetching] = React.useState(false);
  const [st, setSt] = React.useState((ws && ws.setup) || null);
  const [gettingSetup, setGettingSetup] = React.useState(false);
  React.useEffect(() => { setRt(res.windows_runtime || null); setSt((res.windows_setup && res.windows_setup.setup) || null); }, [res]);
  React.useEffect(() => {
    if (!rt || !rt.fetch || !rt.fetch.running) return undefined;
    const t = setInterval(async () => {
      try { setRt(await apiGet('/api/satellites/windows-runtime')); } catch (e) { /* keep the last */ }
    }, 3000);
    return () => clearInterval(t);
  }, [rt && rt.fetch && rt.fetch.running]);
  React.useEffect(() => {
    if (!st || !st.fetch || !st.fetch.running) return undefined;
    const t = setInterval(async () => {
      try { setSt(await apiGet('/api/satellites/windows-setup')); } catch (e) { /* keep the last */ }
    }, 3000);
    return () => clearInterval(t);
  }, [st && st.fetch && st.fetch.running]);
  const getFiles = async () => {
    setFetching(true);
    try {
      setRt(await apiPost('/api/satellites/windows-runtime/fetch', {}));
    } catch (e) {
      fire(apiErrorText(e, 0));
    } finally {
      setFetching(false);
    }
  };
  const getSetup = async () => {
    setGettingSetup(true);
    try {
      setSt(await apiPost('/api/satellites/windows-setup/fetch', {}));
    } catch (e) {
      fire(apiErrorText(e, 0));
    } finally {
      setGettingSetup(false);
    }
  };
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(res.command_windows);
      fire('Windows install command copied');
    } catch (e) {
      fire('select the command and copy it by hand (the browser refused the clipboard)');
    }
  };
  const running = !!(rt && rt.fetch && rt.fetch.running);
  // The Setup first only when this server can hand it out right now.
  const setupReady = !!(ws && st && st.ready);
  const command = (
    <>
      <div style={{ fontSize: 12, color: 'var(--fg-muted)', lineHeight: 1.5 }}>
        On the PC, signed in as the person whose account it will run in (a normal window, not
        "Run as administrator"), open Windows PowerShell or Terminal and paste this. It installs
        for that account only, needs no administrator rights, and listens while that account is
        signed in. Not on the PC that runs this Domovoi server: it refuses there.
      </div>
      <pre className="mono spare-command spare-command-windows" tabIndex={0}
           style={{ margin: 0, padding: 10, fontSize: 11.5, lineHeight: 1.45,
                    whiteSpace: 'pre-wrap', wordBreak: 'break-all', userSelect: 'all',
                    background: 'var(--bg-sunken, var(--bg))', border: '1px solid var(--border)',
                    borderRadius: 'var(--r-sm)', maxHeight: 160, overflow: 'auto' }}>{res.command_windows}</pre>
      <div><Button icon="copy" onClick={copy}>copy the Windows command</Button></div>
    </>
  );
  return (
    <div className="spare-windows" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
      <div className="label">windows laptop or pc (windows 10 or 11, 64-bit)</div>
      {setupReady ? <SpareWindowsSetup ws={ws} st={st}/> : command}
      {!setupReady && ws && <SpareWindowsSetupOffer st={st} fetching={gettingSetup}
                                                    running={!!(st && st.fetch && st.fetch.running)} onGet={getSetup}/>}
      <div role="note" className="spare-windows-unsigned"
           style={{ fontSize: 11.5, color: 'var(--warn-ink)', lineHeight: 1.5 }}>
        Not signed yet: neither the Setup nor the room's own software carries a signature (Python itself is
        signed by the Python Software Foundation). Windows Security or another antivirus may warn
        about a program that downloads and starts programs; Windows shows its microphone-in-use
        icon the whole time the room listens for the wake word.
      </div>
      {rt && (
        <div className="spare-windows-runtime" style={{ fontSize: 11.5, color: 'var(--fg-faint)', lineHeight: 1.5 }}>
          {rt.ready
            ? <>This server holds the Windows files (Python {rt.python} and its libraries,
                {' '}{spareMb(rt.bytes_total)}): the PC gets them from here.</>
            : <>This server doesn't hold the Windows files yet (Python {rt.python} and its libraries,
                {' '}{spareMb(rt.bytes_total)}{rt.bytes_cached ? `, ${spareMb(rt.bytes_cached)} so far` : ''}).
                Get them now, or the PC downloads the same pinned files from python.org and PyPI
                itself.{' '}
                {rt.fetch && rt.fetch.ok === false && rt.fetch.message
                  ? <span style={{ color: 'var(--err-ink)' }}>Last try: {rt.fetch.message}</span> : null}</>}
          {!rt.ready && rt.kit_note && <div className="spare-kit-note" style={{ marginTop: 6 }}>{rt.kit_note}</div>}
          {!rt.ready && (
            <div style={{ marginTop: 6 }}>
              <Button icon="download" disabled={running || fetching} onClick={getFiles}>
                {running ? 'getting the Windows files…' : 'get the Windows files'}
              </Button>
            </div>
          )}
        </div>
      )}
      {setupReady && (
        <details className="spare-windows-advanced">
          <summary style={{ fontSize: 12, cursor: 'pointer' }}>advanced: the PowerShell command instead of the Setup</summary>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 8, marginTop: 6 }}>{command}</div>
        </details>
      )}
    </div>
  );
};

/* The Android app on this server (2026-10-15, domovoi/android_app.py), the
 * admin's side, shared by Settings → Rooms → add a spare device and
 * Settings → Phones & browsers → get the Domovoi app. The release android/release.json
 * pins comes from the project's GitHub release at install, with the other
 * install-time downloads (owner decision 2026-11-15: scripts/linux/provision.sh,
 * the phone-app step), else when an admin presses "Download the app to this
 * server" (after an update brought a newer release the server may refresh
 * it by itself, android_app.auto_refresh), or as an APK an admin uploads
 * (internet access off). Until the app is here (the install couldn't
 * download it, or a server set up by hand) the card says so: the server
 * needs the internet once, at some point, to download it, or its files are
 * uploaded. The server
 * keeps a file only when it is one the release names, signed by the release
 * key. Progress while it downloads; a failure stays on the card until the
 * next try. No release yet: said plainly, no buttons. `app` is the admin
 * status (GET /api/satellites/android-app) when the caller has it; without
 * it the component reads it. `onReady` runs once phones can install it from
 * here, `onChange` with every status read. Without the admin sign-in in
 * this tab it says an admin needs to do the step, with the sign-in. */
const appOnServerMessage = (e) => {
  const d = e && e.detail && e.detail.detail;
  return (d && typeof d === 'object' && typeof d.message === 'string') ? d.message : apiErrorText(e, 300);
};
const AppOnServer = ({ app: initial, onReady, onChange }) => {
  const [app, setApp] = React.useState(initial || null);
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState(null);
  const [needAdmin, setNeedAdmin] = React.useState(false);
  const [kept, setKept] = React.useState(null);
  const fileRef = React.useRef(null);
  const adminState = useAdminReloadState();
  React.useEffect(() => { if (initial) setApp(initial); }, [initial]);
  React.useEffect(() => { if (app && onChange) onChange(app); }, [app]);
  React.useEffect(() => {
    if (initial) return undefined;
    let alive = true;
    apiGet('/api/satellites/android-app').then(r => { if (alive) setApp(r); })
      .catch(e => { if (alive) setError(appOnServerMessage(e)); });
    return () => { alive = false; };
  }, []);
  // A fetch an admin started, or the server's own refresh after an update
  // (domovoi/android_app.py auto_refresh): followed the same way.
  const running = !!(app && app.fetch && app.fetch.running);
  React.useEffect(() => {
    if (!running) return undefined;
    const t = setInterval(async () => {
      try { setApp(await apiGet('/api/satellites/android-app')); } catch (e) { /* keep the last */ }
    }, 2000);
    return () => clearInterval(t);
  }, [running]);
  const ready = !!(app && app.ready);
  React.useEffect(() => { if (ready && onReady) onReady(); }, [ready]);
  React.useEffect(() => { if (adminState.signedIn) setNeedAdmin(false); }, [adminState.signedIn]);
  const refused = (e) => {
    if (e && (e.status === 401 || e.status === 403)) { setNeedAdmin(true); return; }
    setError(appOnServerMessage(e));
  };
  const download = async () => {
    setBusy(true); setError(null); setKept(null);
    try { setApp(await apiPost('/api/satellites/android-app/fetch', {})); }
    catch (e) { refused(e); }
    finally { setBusy(false); }
  };
  const upload = async (file) => {
    if (!file) return;
    setBusy(true); setError(null); setKept(null);
    try {
      const fd = new FormData();
      fd.append('file', file);
      const r = await apiUpload('/api/satellites/android-app/upload', fd);
      setApp(r);
      setKept(r.accepted);
    } catch (e) {
      refused(e);
    } finally {
      setBusy(false);
      if (fileRef.current) fileRef.current.value = '';
    }
  };
  const note = { fontSize: 11.5, color: 'var(--fg-faint)', lineHeight: 1.5 };
  if (!app) {
    return <div className="spare-app" style={note}>{error ? `Couldn’t ask the server about the Android app: ${error}` : 'asking the server about the Android app…'}</div>;
  }
  if (!app.release) {
    return (
      <div className="spare-app spare-app-none" role="note" style={note}>
        No app release yet: the page tells the phone so. A phone that already has the Domovoi app
        can still use this code in Domovoi Room.
      </div>
    );
  }
  // What phones get now (an older release until the new one is here) and
  // the release this server's own version names.
  const v = app.release.version_name;
  const want = app.current_version_name || (app.newer && app.newer.version_name) || v;
  const sizes = (app.apks || []).map(a => `${a.abi === 'armeabi-v7a' ? '32-bit' : '64-bit'} ${spareMb(a.size)}`).join(', ');
  const current = app.current_ready != null ? app.current_ready : (app.ready && !app.newer);
  if (app.ready && current) {
    return (
      <div className="spare-app spare-app-ready" style={note}>
        {kept ? <>Kept {kept}. </> : null}This server hands out Domovoi {v} ({sizes}).
      </div>
    );
  }
  const f = app.fetch || {};
  const remaining = Math.max(0, (app.bytes_total || 0) - (app.bytes_cached || 0));
  const failed = !running && f.ok === false && f.message;
  const pct = f.bytes_todo ? Math.min(100, Math.round(100 * (f.bytes_done || 0) / f.bytes_todo)) : 0;
  const missing = (app.missing || []).join(', ');
  // A tab without the admin sign-in (a reload past its window): the
  // server would refuse the download, so say whose step it is.
  const adminNeeded = needAdmin || !adminState.signedIn;
  // The reminder (owner decision 2026-11-15): the install puts the app here,
  // so this shows only when it couldn't (no internet then) or on a server
  // set up by hand, and stays until the app is here. The way it names is
  // one this card offers: the download, or the upload when internet access
  // is off; without the admin sign-in, an admin's step (said below).
  const how = adminNeeded ? '. An admin does that.'
    : app.internet_off ? ', or upload its files.'
    : ': press “Download the app to this server”, or upload its files.';
  return (
    <div className={`spare-app ${app.ready ? 'spare-app-older' : 'spare-app-missing'}`}
         style={{ ...note, display: 'flex', flexDirection: 'column', gap: 6 }}>
      {!app.ready && !running && (
        <div role="note" className="spare-app-reminder" style={{ color: 'var(--warn-ink)' }}>
          {`The phone app isn’t on this server. To give it to phones that have no internet, this server needs the internet once, at some point, to download it (about ${spareMb(remaining)})${how}`}
        </div>
      )}
      {app.ready && (
        <div className="spare-app-older-line">
          Phones get Domovoi {v} from this server ({sizes}) until Domovoi {want}, which this server’s
          update brought, is here too.
        </div>
      )}
      {running ? (
        <div className="spare-app-progress">
          <div>Downloading Domovoi {want} to this server: {spareMb(f.bytes_done || 0)} of {spareMb(f.bytes_todo || remaining)}…</div>
          <div role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={pct}
               style={{ height: 4, borderRadius: 2, background: 'var(--border)', marginTop: 4, overflow: 'hidden' }}>
            <div style={{ width: `${pct}%`, height: '100%', background: 'var(--brand)' }}/>
          </div>
        </div>
      ) : app.internet_off ? (
        <div className="spare-app-offline">Internet access is turned off for this box (Settings → Privacy → Internet), so
          this server can’t download Domovoi {want}. Upload its APKs ({missing}) from the release on GitHub
          instead: download them on a computer that has internet, then choose them here.</div>
      ) : app.ready ? null : (
        <div>Domovoi {want} for phones: {spareMb(app.bytes_total)} from the project’s GitHub release, checked
          against the release key before this server keeps it.{failed ? null : <> No internet here? Download its
          APKs ({missing}) on a computer that has internet, then choose them with “upload an APK”.</>}</div>
      )}
      {failed && (
        <div role="alert" className="spare-app-error" style={{ color: 'var(--err-ink)' }}>
          The download failed: {f.message}. If this server has no internet right now, upload the
          APKs ({missing}) instead.
        </div>
      )}
      {error && <div role="alert" className="spare-app-error" style={{ color: 'var(--err-ink)' }}>{error}</div>}
      {kept && <div>Kept {kept}.</div>}
      {!running && adminNeeded && (
        <div className="spare-app-admin" role="note" style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
          <div style={{ color: 'var(--warn-ink)' }}>An admin needs to do this step: sign in as admin, then
            download the app to this server (or upload its APKs).</div>
          <div>
            <Button icon="key" onClick={() => { try { Auth.openModal(); } catch (e) { /* no auth.js */ } }}>
              sign in as admin
            </Button>
          </div>
        </div>
      )}
      {!running && !adminNeeded && (
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
          {!app.internet_off && (
            <Button icon="download" variant="primary" disabled={busy} onClick={download}>
              {`Download the app to this server (about ${spareMb(remaining)})`}
            </Button>
          )}
          <Button icon="upload" variant={app.internet_off ? 'primary' : 'secondary'} disabled={busy}
                  onClick={() => fileRef.current && fileRef.current.click()}>
            {busy ? 'checking…' : 'upload an APK'}
          </Button>
          <input ref={fileRef} type="file" accept=".apk,application/vnd.android.package-archive" hidden
                 aria-label="upload an APK of the release"
                 onChange={e => upload(e.target.files && e.target.files[0])}/>
        </div>
      )}
    </div>
  );
};

/* The phone column of "add a spare device" (2026-10-23). The QR code opens
 * the join page, and that page installs the app FROM THIS SERVER: so the
 * code is offered only once the server holds a checked copy (no misleading
 * controls: the owner's Moto scanned it and was told "the app isn't on this
 * server yet"). Until then the first step is putting the app here
 * (AppOnServer: the download, its progress, the upload when internet is
 * off, the admin sign-in), and the code appears the moment that is done. A
 * phone that already has the app can still have the code, under its own
 * heading: Domovoi Room scans it without the page. */
const SparePhone = ({ res }) => {
  const [app, setApp] = React.useState(res.android_app || null);
  React.useEffect(() => { setApp(res.android_app || null); }, [res]);
  const code = res.join_url || res.payload;
  const muted = { fontSize: 12, color: 'var(--fg-muted)', lineHeight: 1.5 };
  const ready = !!(app && app.release && app.ready);
  const asked = !!app;
  const hasApp = (
    <details className="spare-phone-has-app" style={{ fontSize: 12, color: 'var(--fg-muted)' }}>
      <summary style={{ cursor: 'pointer' }}>The phone already has the Domovoi app?</summary>
      <div style={{ display: 'flex', flexDirection: 'column', gap: 6, marginTop: 6 }}>
        <SpareQr text={code}/>
        <div style={muted}>Open Domovoi Room on the phone and scan this there.</div>
      </div>
    </details>
  );
  return (
    <div className="spare-phone" style={{ flex: '0 1 260px', minWidth: 216, display: 'flex', flexDirection: 'column', gap: 8 }}>
      <div className="label">phone or tablet (android 8 or newer)</div>
      <div className="spare-phone-charger" style={muted}>Keep the phone on its charger: rooms are always on.</div>
      {ready ? (
        <>
          <div className="spare-phone-qr"><SpareQr text={code}/></div>
          <div style={muted}>
            Scan it with the phone's camera: it opens a page on this server that installs the
            Domovoi app and starts it as this room. A phone that already has the app: open
            Domovoi Room and scan it there.
          </div>
          <AppOnServer app={app} onChange={setApp}/>
        </>
      ) : (
        <>
          {asked && app.release && (
            <div className="spare-phone-first" style={{ ...muted, color: 'var(--fg)' }}>
              <b>First, put the Domovoi app on this server, so a phone can install it from here and become a room.</b>{' '}
              The QR code for the phone appears here when it’s done.
            </div>
          )}
          <AppOnServer app={app} onChange={setApp}/>
          {asked && hasApp}
        </>
      )}
    </div>
  );
};

/* The Linux laptop's own Python (2026-10-15). A Debian or Ubuntu new enough
 * (Python 3.11+) uses its own; older ones (Ubuntu 22.04, Mint 21, Debian 11)
 * and Fedora, openSUSE and Arch get a pinned CPython, from this server's
 * cache when an admin has fetched it (here), else straight from GitHub —
 * the same pinned file either way, checked by its SHA-256 on the laptop. */
const SpareLinuxPython = ({ res, fire }) => {
  const [rt, setRt] = React.useState(res.linux_runtime || null);
  const [fetching, setFetching] = React.useState(false);
  React.useEffect(() => { setRt(res.linux_runtime || null); }, [res]);
  React.useEffect(() => {
    if (!rt || !rt.fetch || !rt.fetch.running) return undefined;
    const t = setInterval(async () => {
      try { setRt(await apiGet('/api/satellites/linux-runtime')); } catch (e) { /* keep the last */ }
    }, 3000);
    return () => clearInterval(t);
  }, [rt && rt.fetch && rt.fetch.running]);
  if (!rt) return null;
  const getIt = async () => {
    setFetching(true);
    try {
      setRt(await apiPost('/api/satellites/linux-runtime/fetch', {}));
    } catch (e) {
      fire(apiErrorText(e, 0));
    } finally {
      setFetching(false);
    }
  };
  const running = !!(rt.fetch && rt.fetch.running);
  const versions = (rt.pythons || []).map((p) => p.version).filter((v, i, all) => all.indexOf(v) === i).join(' / ');
  return (
    <div className="spare-linux-python" style={{ fontSize: 11.5, color: 'var(--fg-faint)', lineHeight: 1.5 }}>
      Older Linux (Ubuntu 22.04, Mint 21, Debian 11) and Fedora, openSUSE or Arch get the
      room software's own Python ({versions}).{' '}
      {rt.ready
        ? <>This server holds it ({spareMb(rt.bytes_total)}): the laptop gets it from here.</>
        : <>This server doesn't hold it yet ({spareMb(rt.bytes_total)}{rt.bytes_cached ? `, ${spareMb(rt.bytes_cached)} so far` : ''}).
            Get it now, or the laptop downloads the same pinned file from GitHub itself.{' '}
            {rt.fetch && rt.fetch.ok === false && rt.fetch.message
              ? <span style={{ color: 'var(--err-ink)' }}>Last try: {rt.fetch.message}</span> : null}</>}
      {!rt.ready && rt.kit_note && <div className="spare-kit-note" style={{ marginTop: 6 }}>{rt.kit_note}</div>}
      {!rt.ready && (
        <div style={{ marginTop: 6 }}>
          <Button icon="download" disabled={running || fetching} onClick={getIt}>
            {running ? 'getting the Linux Python…' : 'get the Linux Python'}
          </Button>
        </div>
      )}
    </div>
  );
};

/* Old computer (USB stick), 2026-10-16 (domovoi/usb_stick/ on the core).
 * An old 64-bit PC or laptop, or an Intel Mac, becomes this room from a USB
 * stick the server makes: "Prepare the stick" downloads Debian's netinst
 * from Debian the first time (pinned by size and SHA-256), then re-packs it
 * with this room's code. The stick asks one question on the old computer
 * (type ERASE, naming its disk) and nothing is erased before that. Written
 * with Raspberry Pi Imager (its custom-list link opens it with this stick
 * listed, nothing sent to Raspberry Pi) or USBImager. Refused up front with
 * the reason (internet "never" without Debian's image here, the disk short,
 * no xorriso on the server); a failure stays here until the next try. */
const SPARE_STICK_BOOT_KEYS = [
  ['Dell', 'F12'], ['HP', 'Esc, then F9'], ['Lenovo', 'F12 (some: the small Novo button)'],
  ['Acer', 'F12 (turn on "F12 Boot Menu" in the firmware first)'], ['ASUS', 'Esc (desktops: F8)'],
  ['Toshiba / Dynabook', 'F12'], ['MSI', 'F11'], ['Samsung', 'Esc or F10'], ['Sony VAIO', 'Assist button, or F11'],
  ['Fujitsu', 'F12'], ['Gigabyte / ASRock', 'F12 / F11'], ['Intel NUC', 'F10'],
  ['Intel Mac (2012-2017)', 'hold Option (Alt) from the start chime'],
];
const SpareStickStep = ({ n, icon, children }) => (
  <li style={{ display: 'flex', gap: 10, alignItems: 'flex-start' }}>
    <span aria-hidden style={{ flex: 'none', width: 32, height: 32, borderRadius: 'var(--r-sm)', border: '1px solid var(--border)',
                               display: 'inline-flex', alignItems: 'center', justifyContent: 'center', color: 'var(--fg-muted)' }}>
      <Icon name={icon} size={18}/>
    </span>
    <span style={{ fontSize: 12, lineHeight: 1.5, color: 'var(--fg-muted)' }}>
      <span className="mono" style={{ color: 'var(--fg)', marginRight: 6 }}>{n}</span>{children}
    </span>
  </li>
);
const spareStickWhen = (epoch) => epoch ? relTime(new Date(epoch * 1000).toISOString()) : '—';
const SpareUsbStick = ({ res, body, fire }) => {
  const [st, setSt] = React.useState(res.usb_stick || null);
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState(null);
  React.useEffect(() => { setSt(res.usb_stick || null); setError(null); }, [res]);
  const refresh = async () => {
    try { setSt(await apiGet('/api/satellites/usb-stick')); } catch (e) { setError(appOnServerMessage(e)); }
  };
  React.useEffect(() => { if (!res.usb_stick) refresh(); }, [res]);
  const job = (st && st.job) || {};
  const running = !!job.running;
  React.useEffect(() => {
    if (!running) return undefined;
    const t = setInterval(async () => {
      try { setSt(await apiGet('/api/satellites/usb-stick')); } catch (e) { /* keep the last */ }
    }, 2000);
    return () => clearInterval(t);
  }, [running]);
  const prepare = async () => {
    setBusy(true); setError(null);
    try { setSt(await apiPost('/api/satellites/usb-stick', body)); }
    catch (e) { setError(appOnServerMessage(e)); }
    finally { setBusy(false); }
  };
  const remove = async (id) => {
    try { setSt(await apiDelete(`/api/satellites/usb-stick/${id}`)); fire('the stick’s image is gone from this server'); }
    catch (e) { setError(appOnServerMessage(e)); }
  };
  const note = { fontSize: 12, color: 'var(--fg-muted)', lineHeight: 1.5 };
  const deb = st && st.debian;
  const builds = (st && st.builds) || [];
  const mine = builds.find(b => b.room_id === res.room_id) || null;
  const others = builds.filter(b => b.room_id !== res.room_id);
  const failed = !running && job.ok === false && job.message && job.room_id === res.room_id;
  const refusal = st && st.refusal && st.refusal.reason !== 'busy' ? st.refusal : null;
  const pct = job.bytes_todo ? Math.min(100, Math.round(100 * (job.bytes_done || 0) / job.bytes_todo)) : 0;
  const imagerLink = mine ? `rpi-imager://?repo=${encodeURIComponent(mine.os_list_url)}` : null;
  return (
    <div className="spare-usb-stick" style={{ display: 'flex', flexDirection: 'column', gap: 8, borderTop: '1px solid var(--border-soft)', paddingTop: 12 }}>
      <div className="spare-stick-title" style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
        <div className="label">old computer (usb stick)</div>
        <PreviewTag/>
      </div>
      <div style={note}>
        An old 64-bit PC or laptop, or an Intel Mac from 2012 to 2017, becomes this room: the stick
        installs a fresh system on it (Debian) and the room software, with no terminal and no password. It
        <b> erases that computer’s disk</b>, and asks first, on the computer itself, naming the disk.
        The stick is a preview: so far it has been tried in virtual
        machines; real computers are next.
      </div>
      <ul className="spare-stick-needs" style={{ ...note, margin: 0, paddingLeft: 18 }}>
        <li>A processor from about 2009 or newer (Intel Core i3/i5/i7 or later, AMD from about 2011). An older one is refused before anything is erased.</li>
        <li>A network cable from your router to that computer while it sets up (or a USB network adapter). Wi-Fi on the stick comes later.</li>
        <li>A USB stick of 2 GB or more (everything on it is replaced), and a disk of 8 GB or more in the computer.</li>
      </ul>
      {!st && !error && <div style={note}>asking the server about USB sticks…</div>}
      {refusal && !running && <div role="alert" className="spare-stick-refusal" style={{ fontSize: 12, color: 'var(--warn-ink)' }}>{refusal.message}</div>}
      {running ? (
        <div className="spare-stick-progress" style={note}>
          <div>{job.stage === 'download'
            ? `Downloading Debian ${deb ? deb.version : ''} from Debian: ${spareMb(job.bytes_done || 0)} of ${spareMb(job.bytes_todo)}…`
            : `Making the stick for ${job.room || 'the room'}…`}</div>
          <div role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={job.stage === 'download' ? pct : undefined}
               style={{ height: 4, borderRadius: 2, background: 'var(--border)', marginTop: 4, overflow: 'hidden' }}>
            <div style={{ width: job.stage === 'download' ? `${pct}%` : '100%', height: '100%', background: 'var(--brand)', opacity: job.stage === 'download' ? 1 : 0.5 }}/>
          </div>
        </div>
      ) : st && !refusal && (
        <div>
          <Button icon="usb" variant={mine ? 'secondary' : 'primary'} disabled={busy} onClick={prepare}>
            {busy ? 'starting…' : mine ? 'prepare it again' : 'Prepare the stick'}
          </Button>
          {deb && !deb.cached && (
            <span style={{ ...note, marginLeft: 8 }}>
              the first time, this server downloads Debian {deb.version} ({spareMb(deb.size)}) from Debian
            </span>
          )}
        </div>
      )}
      {failed && <div role="alert" className="spare-stick-error" style={{ fontSize: 12, color: 'var(--err-ink)' }}>Preparing the stick failed: {job.message}</div>}
      {error && <div role="alert" className="spare-stick-error" style={{ fontSize: 12, color: 'var(--err-ink)' }}>{error}</div>}
      {mine && (
        <div className="spare-stick-ready" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
          <div style={note}>
            The stick for <b>{mine.room}</b> is ready ({spareMb(mine.size)}, made {spareStickWhen(mine.made)}).
            {' '}SHA-256 <span className="mono" style={{ wordBreak: 'break-all' }}>{mine.sha256.slice(0, 16)}…</span>
          </div>
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
            <a className="btn btn-primary" href={imagerLink} style={{ textDecoration: 'none' }}><Icon name="external-link" size={14}/>Open in Raspberry Pi Imager</a>
            <a className="btn btn-secondary" href={mine.manifest_url} download style={{ textDecoration: 'none' }}><Icon name="file-down" size={14}/>the Imager file</a>
            <a className="btn btn-secondary" href={mine.image_url} download style={{ textDecoration: 'none' }}><Icon name="download" size={14}/>download the image</a>
            <Button icon="trash-2" variant="ghost" onClick={() => remove(mine.id)}>remove it from this server</Button>
          </div>
          <div style={{ fontSize: 11.5, color: 'var(--fg-faint)', lineHeight: 1.5 }}>
            Raspberry Pi Imager 2.0.3 or newer opens with this stick listed (“A computer”, then “Domovoi room
            stick”) and checks every byte while it writes; nothing is sent to Raspberry Pi for a list like this
            one. Don’t have it? <a href="https://www.raspberrypi.com/software/" target="_blank" rel="noopener noreferrer" style={{ color: 'var(--fg-muted)' }}>Get Raspberry Pi Imager</a>,
            then double-click the Imager file. Or write the image with{' '}
            <a href="https://bztsrc.gitlab.io/usbimager/" target="_blank" rel="noopener noreferrer" style={{ color: 'var(--fg-muted)' }}>USBImager</a>.
          </div>
          <ol className="spare-stick-steps" style={{ listStyle: 'none', margin: 0, padding: 0, display: 'flex', flexDirection: 'column', gap: 8 }}>
            <SpareStickStep n="1" icon="usb">Write it to a USB stick: in Raspberry Pi Imager choose “A computer”, “Domovoi room stick”, then your stick.</SpareStickStep>
            <SpareStickStep n="2" icon="power">Plug the stick into the old computer and switch it on, holding its boot-menu key (below); pick the USB stick.</SpareStickStep>
            <SpareStickStep n="3" icon="keyboard">It asks one question, naming the disk: type ERASE to make that computer “{mine.room}”. Anything else leaves it as it was.</SpareStickStep>
            <SpareStickStep n="4" icon="monitor">About 10 to 30 minutes later its screen shows a six-digit code in large digits, and says it if a speaker works: type it above, under waiting for approval.</SpareStickStep>
          </ol>
        </div>
      )}
      <details className="spare-stick-keys">
        <summary style={{ fontSize: 12, cursor: 'pointer' }}>boot-menu keys by maker</summary>
        <table className="tbl" style={{ marginTop: 6, fontSize: 11.5 }}>
          <tbody>{SPARE_STICK_BOOT_KEYS.map(([maker, key]) => <tr key={maker}><td>{maker}</td><td className="mono">{key}</td></tr>)}</tbody>
        </table>
        <div style={{ fontSize: 11.5, color: 'var(--fg-faint)', marginTop: 4 }}>Common keys; a model can differ. If none works, the computer’s firmware settings (often F2 or Del) can put USB first, or turn off “Fast Boot”.</div>
      </details>
      <details className="spare-stick-secure-boot">
        <summary style={{ fontSize: 12, cursor: 'pointer' }}>Secure Boot</summary>
        <div style={{ ...note, marginTop: 6, display: 'flex', flexDirection: 'column', gap: 6 }}>
          <div>The stick starts with Secure Boot on: its boot loader is Debian’s, signed by Microsoft with both
            its 2011 and its 2023 certificates{deb && deb.shim_signatures && deb.shim_signatures.length ? ` (${deb.shim_signatures.join(', ')})` : ''}.</div>
          <div>If the computer refuses it (“Access Denied”, “Secure Boot violation”), its firmware has
            Microsoft’s third-party certificate switched off (some Lenovo and Surface models since 2022): turn on
            “Allow Microsoft 3rd Party UEFI CA” in its firmware settings, or turn Secure Boot off.</div>
          <div style={{ color: 'var(--warn-ink)' }}>Some older PCs’ firmware only has Microsoft’s 2011 certificate,
            and Debian’s newer boot loaders are signed with the 2023 one only. So the room keeps the boot loader
            the stick installed (it is frozen, never updated), and this page warns in the Health section of that room’s Settings tab
            when its firmware lacks the 2023 certificate. To update the firmware by hand: install the maker’s
            latest BIOS/UEFI update for that model from their support site (do it before wiping, from Windows,
            if you can: Windows Update may also bring the certificate), or turn Secure Boot off.</div>
        </div>
      </details>
      <div className="spare-stick-power" style={{ fontSize: 11.5, color: 'var(--fg-faint)', lineHeight: 1.5 }}>
        A room runs day and night. An old desktop tower draws about 30 to 80 W: $50 to $130 a year at US
        prices, more than a new Raspberry Pi room costs. An old laptop (6 to 15 W, $10 to $25 a year) or a mini PC
        is the better room if you have the choice.
      </div>
      {others.length > 0 && (
        <div className="spare-stick-others" style={{ fontSize: 11.5, color: 'var(--fg-faint)', display: 'flex', flexDirection: 'column', gap: 4 }}>
          <div>Other sticks on this server (about {spareMb(others[0].size)} each):</div>
          {others.map(b => (
            <div key={b.id} style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
              <span>{b.room} · made {spareStickWhen(b.made)}</span>
              <Button icon="trash-2" variant="ghost" onClick={() => remove(b.id)}>remove</Button>
            </div>
          ))}
        </div>
      )}
    </div>
  );
};

const SpareDeviceCard = ({ fire, target = null }) => {
  const admin = useAdminSignedIn();
  const [open, setOpen] = React.useState(false);
  const [room, setRoom] = React.useState('');
  // "Add a satellite to the Kitchen" (1.5.0): the room drawer hands over an
  // existing room; the server names the device ("Kitchen 2") and the code
  // carries `in=kitchen`, so its approval card pre-selects the Kitchen.
  const [inRoom, setInRoom] = React.useState(null);   // {room_id, name}
  const cardRef = React.useRef(null);
  const [core, setCore] = React.useState('');
  const [editCore, setEditCore] = React.useState(false);
  const [busy, setBusy] = React.useState(false);
  const [res, setRes] = React.useState(null);
  const [err, setErr] = React.useState(null);
  const make = async (into = inRoom) => {
    if ((!into && !room.trim()) || busy) return;
    setBusy(true); setErr(null);
    try {
      const body = into ? { in_room: into.room_id } : { room: room.trim() };
      if (editCore && core.trim()) body.core = core.trim();
      const r = await apiPost('/api/satellites/enrolment', body);
      setRes(r);
      if (!editCore) setCore(r.core);
    } catch (e) {
      setRes(null);
      setErr(apiErrorText(e, 0));
    } finally {
      setBusy(false);
    }
  };
  React.useEffect(() => {
    if (!target || !admin) return;
    const into = { room_id: target.room_id, name: target.name };
    setInRoom(into); setRes(null); setOpen(true);
    make(into);
    const el = cardRef.current;
    if (el && el.scrollIntoView) el.scrollIntoView({ block: 'start', behavior: 'smooth' });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [target]);
  if (!admin) return null;
  const leaveRoom = () => { setInRoom(null); setRes(null); setErr(null); };

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(res.command);
      fire('install command copied');
    } catch (e) {
      fire('select the command and copy it by hand (the browser refused the clipboard)');
    }
  };

  return (
    <div className="spare-device-card" ref={cardRef}
         style={{ background: 'var(--card)', border: '1px solid var(--border)',
                  borderRadius: 'var(--r-md)', boxShadow: 'var(--inner-highlight)' }}>
      <button onClick={() => setOpen(o => !o)}
              style={{ font: 'inherit', width: '100%', textAlign: 'left', cursor: 'pointer',
                       background: 'none', border: 'none', padding: '14px 16px',
                       display: 'flex', alignItems: 'center', gap: 10, color: 'var(--fg)' }}>
        <Icon name="laptop" size={16}/>
        <span style={{ fontSize: 14, fontWeight: 600 }}>add a spare device</span>
        <span style={{ flex: 1 }}/>
        <span className="mono" style={{ fontSize: 11, color: 'var(--fg-faint)' }}>
          a laptop or PC (Linux, Windows, or an old one from a USB stick), or a phone
        </span>
        <Icon name={open ? 'chevron-up' : 'chevron-down'} size={14}/>
      </button>
      {open && (
        <div style={{ padding: '0 16px 14px', display: 'flex', flexDirection: 'column', gap: 10 }}>
          <div style={{ fontSize: 12, color: 'var(--fg-muted)', lineHeight: 1.5 }}>
            Name the room the device will be. It joins like a Pi: it waits above for its
            approval code, and nothing in this command or code is a password. Spare computers
            and phones work as rooms the same way. (The USB stick is a preview: see its column below.)
          </div>
          {inRoom ? (
            <div className="spare-in-room" style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
              <div style={{ fontSize: 13, flex: 1, minWidth: 200 }}>
                Adding a satellite to the {inRoom.name}.
              </div>
              <Button variant="ghost" disabled={busy} onClick={leaveRoom}>Make a new room instead</Button>
            </div>
          ) : (
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
            <input value={room} onChange={e => setRoom(e.target.value)} maxLength={64}
                   onKeyDown={e => { if (e.key === 'Enter') make(); }}
                   placeholder="room name, e.g. Kid's Room" aria-label="room name"
                   style={{ ...smInput, minWidth: 220 }}/>
            <Button variant="primary" icon="qr-code" disabled={!room.trim() || busy} onClick={() => make()}>
              {busy ? 'making…' : 'make the code'}
            </Button>
            <label style={{ fontSize: 12, color: 'var(--fg-muted)', display: 'flex', gap: 6, alignItems: 'center' }}>
              <input type="checkbox" checked={editCore} onChange={e => setEditCore(e.target.checked)}/>
              a different server address
            </label>
            {editCore && (
              <input value={core} onChange={e => setCore(e.target.value)} className="mono"
                     placeholder="http://192.168.1.20:6370" aria-label="server address"
                     style={{ ...smInput, minWidth: 220 }}/>
            )}
          </div>
          )}
          {err && (
            <div role="alert" style={{ fontSize: 12, color: 'var(--err-ink)' }}>
              {err}{/home network/.test(err) && !editCore
                ? ' — tick “a different server address” and give its address on your network.' : ''}
            </div>
          )}
          {res && (
            <>
              <div style={{ fontSize: 12, color: 'var(--fg-muted)' }}>
                {res.in_room && inRoom
                  ? `It joins the ${inRoom.name} as ${res.room}. It connects as `
                  : 'It connects as '}
                <span className="mono">{res.room_id}</span> to{' '}
                <span className="mono">{res.core}</span>.
              </div>
              {res.conflict && <div role="alert" style={{ fontSize: 12, color: 'var(--warn-ink)' }}>{res.conflict}</div>}
              <div className="spare-device-body" style={{ display: 'flex', gap: 16, flexWrap: 'wrap', alignItems: 'flex-start' }}>
                <div style={{ flex: '1 1 320px', minWidth: 0, display: 'flex', flexDirection: 'column', gap: 8 }}>
                  <div className="label">linux laptop or mini pc</div>
                  <div style={{ fontSize: 12, color: 'var(--fg-muted)', lineHeight: 1.5 }}>
                    On the device, signed in as the account it will run as, open a terminal and
                    paste this. It sets the device up as a room and shows the approval code.
                  </div>
                  <pre className="mono spare-command" tabIndex={0}
                       style={{ margin: 0, padding: 10, fontSize: 11.5, lineHeight: 1.45,
                                whiteSpace: 'pre-wrap', wordBreak: 'break-all', userSelect: 'all',
                                background: 'var(--bg-sunken, var(--bg))', border: '1px solid var(--border)',
                                borderRadius: 'var(--r-sm)', maxHeight: 160, overflow: 'auto' }}>{res.command}</pre>
                  <div><Button icon="copy" onClick={copy}>copy the command</Button></div>
                  <div style={{ fontSize: 11.5, color: 'var(--fg-faint)', lineHeight: 1.5 }}>
                    It runs the download only if it is exactly the bundle this server serves now
                    (SHA-256 <span className="mono">{res.bundle_sha256.slice(0, 16)}…</span>), then checks
                    the server is the one with fingerprint{' '}
                    <span className="mono" style={{ wordBreak: 'break-all' }}>{res.fingerprint}</span>{' '}
                    (Settings → About shows it) before it writes anything. Make a new command after
                    updating Domovoi.
                  </div>
                  <SpareLinuxPython res={res} fire={fire}/>
                </div>
                <SparePhone res={res}/>
              </div>
              {res.command_windows && <SpareWindows res={res} fire={fire}/>}
              <SpareUsbStick res={res} fire={fire}
                             body={{ room: res.room,
                                     ...(res.in_room ? { in_room: res.in_room } : {}),
                                     ...(editCore && core.trim() ? { core: core.trim() } : {}) }}/>
            </>
          )}
        </div>
      )}
    </div>
  );
};

/* The satellites view. `embedded` is how Settings → Rooms shows it
 * (SatellitesPanel): under the Settings header, with the roster's counts
 * as its first line. Without it, the same view as a page of its own, which
 * the shell no longer routes to (#satellites opens Settings → Rooms). Every
 * read, action and auth tier is the same either way. */
// How often the page asks whether the core answers (the web pings it).
const SAT_HEALTH_POLL_MS = 10000;

/* ---- Rooms and their satellites (1.5.0) ---------------------------------
 *
 * A room is a place; a satellite is a device in one room. The page's cards
 * stay one per device (their drawers hold the per-satellite tabs); this
 * block is the room view on top: each room with the satellites in it, and
 * the admin's way to rename, move, create, delete and merge. Reads are the
 * household's (GET /api/rooms); every change is the admin's, so the
 * controls only show to a signed-in admin. A merge is OFFERED from the
 * server's merge_offers and only ever runs from the admin's own click
 * (owner Q11). Words: "satellite" lives here on the admin page; a device
 * with no name of its own reads "Satellite for the Kitchen".
 */
const ROOM_NEW = '__new__';

const roomSatName = (sat, room) => sat.name || `Satellite for the ${room.name}`;
const roomSatIsPhone = (sat) => sat.board === 'android_room' || sat.board === 'ios_room';

const roomsErrText = (e, what) => {
  if (e && e.status === 409) return `${what}: that conflicts with how the room is set up now.`;
  if (e && e.status === 404) return `${what}: it was already changed. Refresh and try again.`;
  return mutationErrorText(e, what, { kept: false });
};

/* Which room: an existing one, or a new one by name. `none` is the extra
 * first choice for the approval's "a room of its own". */
const RoomPicker = ({ rooms, value, onChange, newName, onNewName, exclude, none, label }) => (
  <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
    <select value={value} aria-label={label} onChange={e => onChange(e.target.value)}
            style={{ ...adoptInputStyle, height: 34, width: 'auto', minWidth: 150 }}>
      {none ? <option value="">{none}</option> : <option value="" disabled>choose a room</option>}
      {rooms.filter(r => r.room_id !== exclude)
            .map(r => <option key={r.room_id} value={r.room_id}>{r.name}</option>)}
      <option value={ROOM_NEW}>a new room…</option>
    </select>
    {value === ROOM_NEW && (
      <input value={newName} onChange={e => onNewName(e.target.value)} aria-label="new room name"
             placeholder="Den" maxLength={120}
             style={{ ...adoptInputStyle, width: 150 }}/>
    )}
  </div>
);

/* A room choice as the API takes it: exactly one key, or none. */
const roomChoiceBody = (value, newName) =>
  value === ROOM_NEW ? { new_room_name: newName.trim() }
    : value ? { room_id: value } : {};

const roomChoiceReady = (value, newName, noneOk) =>
  value === ROOM_NEW ? newName.trim().length > 0 : (noneOk || !!value);

const RoomSatelliteRow = ({ room, sat, rooms, admin, canOpen = true, onOpen, fire, refresh }) => {
  const [mode, setMode] = React.useState(null);        // null | 'rename' | 'move'
  const [name, setName] = React.useState(sat.name || '');
  const [dest, setDest] = React.useState('');
  const [destName, setDestName] = React.useState('');
  const [busy, setBusy] = React.useState(false);
  const id = encodeURIComponent(sat.satellite_id);
  const done = () => { setMode(null); setBusy(false); refresh(); };
  const saveName = async () => {
    setBusy(true);
    try {
      await apiPatch(`/api/satellites/${id}/name`, { name: name.trim() || null });
      fire(name.trim() ? 'Satellite renamed' : 'Satellite name cleared');
      done();
    } catch (e) { setBusy(false); const t = roomsErrText(e, 'rename'); if (t) fire(t); }
  };
  const move = async () => {
    setBusy(true);
    try {
      const r = await apiPost(`/api/satellites/${id}/room`, roomChoiceBody(dest, destName));
      fire(r && r.moved === false ? 'It is already there'
        : r && r.learned_samples_dropped
          ? `Moved. ${r.learned_samples_dropped} learned voice samples were left behind`
          : 'Moved');
      done();
    } catch (e) { setBusy(false); const t = roomsErrText(e, 'move'); if (t) fire(t); }
  };
  const kindIcon = SAT_KIND_ICON[sat.kind || 'voice'];
  const state = sat.health ? sat.health.state : (sat.connected ? 'ok' : 'down');
  const title = roomSatName(sat, room);
  return (
    <div className="room-sat-row" data-state={state}
         style={{ padding: '10px 16px', borderBottom: '1px solid var(--border-soft)' }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
        {kindIcon
          ? <span className="sat-hicon static" data-state={state} aria-hidden="true">
              <Icon name={kindIcon} size={14}/><span className="sat-hmark"/>
            </span>
          : <StatusDot tone={sat.connected ? 'ok' : 'idle'} live={!!sat.connected}/>}
        {canOpen && onOpen ? (
          <button type="button" className="room-sat-open" onClick={() => onOpen(sat.satellite_id)}
                  aria-label={`Open ${satHealthName(sat, room.name)}`}
                  style={{ fontWeight: 600, flex: 1, minWidth: 140, textAlign: 'left', background: 'none',
                           border: 0, padding: 0, font: 'inherit', color: 'var(--fg)', cursor: 'pointer' }}>
            {title}
          </button>
        ) : <div style={{ fontWeight: 600, flex: 1, minWidth: 140 }}>{title}</div>}
        {sat.speaks_for_room && <Pill tone="live">speaks for the room</Pill>}
        <SatHealthPill sat={sat}/>
      </div>
      <div style={{ fontSize: 12, color: 'var(--fg-muted)', margin: '2px 0 0 22px' }}>
        {(sat.board && (SAT_BOARD_LABELS[sat.board] || sat.board)) || 'Raspberry Pi'}
        {' · '}{sat.sat_type || 'voice'}
        {sat.version ? <> · <span className="mono">{sat.version}</span></> : ''}
        {sat.paired === false ? ' · not paired' : ''}
        {sat.output_latency_us != null ? ` · speaker tuned (${(sat.output_latency_us / 1000).toFixed(1)} ms)` : ''}
      </div>
      {sat.needs_update && (
        /* Owner answer Q6: an older app (or image) still works here, but it
         * can't share a wake word with the room's other satellites, so its
         * duplicate turns are dropped. Words only: the update happens on
         * the device. */
        <div className="room-sat-update" style={{ fontSize: 12, color: 'var(--warn-ink)', margin: '4px 0 0 22px' }}>
          {roomSatIsPhone(sat) ? 'Update the app on this phone.' : 'Update the software on this satellite.'}
        </div>
      )}
      {mode === 'rename' && admin && (
        <div style={{ display: 'flex', gap: 6, marginTop: 8, marginLeft: 22 }}>
          <input value={name} onChange={e => setName(e.target.value)} aria-label="satellite name"
                 placeholder={`Satellite for the ${room.name}`} maxLength={120}
                 onKeyDown={e => { if (e.key === 'Enter') saveName(); }}
                 style={{ ...adoptInputStyle, flex: 1 }}/>
          <Button variant="primary" disabled={busy} onClick={saveName}>Save</Button>
          <Button variant="ghost" disabled={busy} onClick={() => setMode(null)}>Cancel</Button>
        </div>
      )}
      {mode === 'move' && admin && (
        <div style={{ display: 'flex', gap: 6, marginTop: 8, marginLeft: 22, flexWrap: 'wrap', alignItems: 'center' }}>
          <RoomPicker rooms={rooms} exclude={room.room_id} value={dest} onChange={setDest}
                      newName={destName} onNewName={setDestName} label="move to room"/>
          <Button variant="primary" disabled={busy || !roomChoiceReady(dest, destName, false)}
                  onClick={move}>Move</Button>
          <Button variant="ghost" disabled={busy} onClick={() => setMode(null)}>Cancel</Button>
          <div style={{ fontSize: 12, color: 'var(--fg-muted)', flexBasis: '100%' }}>
            Moving keeps its history with this room, forgets the voices it learned here, and
            clears its speaker tuning. Voices you enrolled stay.
          </div>
        </div>
      )}
      {mode === null && (
        <div style={{ display: 'flex', gap: 6, marginTop: 8, marginLeft: 22, flexWrap: 'wrap' }}>
          {canOpen && onOpen && <Button variant="ghost" icon="sliders-horizontal" onClick={() => onOpen(sat.satellite_id)}>Open</Button>}
          {admin && <Button variant="ghost" icon="pencil" onClick={() => { setName(sat.name || ''); setMode('rename'); }}>Rename</Button>}
          {admin && <Button variant="ghost" icon="arrow-right" onClick={() => setMode('move')}>Move to another room</Button>}
        </div>
      )}
    </div>
  );
};

/* "Upgrade all" for a room: every connected satellite the server says is
 * behind (health reason `needs_upgrade`, which it gives only to a device
 * that can sync its code), one at a time through the same per-device
 * endpoint and its one-upgrade-at-a-time lock. Truly one at a time: the
 * next starts only once the last is back on the new code (or said it
 * rolled back, or didn't come back within SAT_UPGRADE_WAIT_MS: reported,
 * and the next one goes ahead). So at most one satellite of the room is
 * restarting at any moment. Each press is recorded like the device's own
 * button's, so its view locks until it is back. Admin only. */
const ROOM_UPGRADE_POLL_MS = 3000;
const roomUpgradeTargets = (room) => (room && room.satellites || []).filter((s) =>
  s.connected && s.health && (s.health.reasons || []).some((r) => r.code === 'needs_upgrade'));

// Where one satellite's upgrade stands, from a GET /api/rooms answer (the
// server's health: `upgrading` while its record runs).
const roomUpgradeWatch = (doc, satId, expected) => {
  const sat = ((doc && doc.rooms) || []).flatMap((r) => r.satellites || [])
    .find((x) => x.satellite_id === satId);
  if (!sat) return 'running';
  const codes = ((sat.health && sat.health.reasons) || []).map((r) => r.code);
  if (codes.includes('upgrading')) return 'running';
  if (!sat.connected) return 'not_back';
  if (codes.includes('upgrade_rolled_back')) return 'rolled_back';
  if (expected && sat.version && sat.version !== expected) return 'old_code';
  return 'done';
};
const ROOM_UPGRADE_SAID = {
  done: 'upgraded', rolled_back: 'came back on its old code (its Logs say why)',
  old_code: 'is still on its old code (its Logs say why)', not_back: 'didn’t come back yet',
  timeout: 'no word within 6 minutes', already: 'was already upgrading', refused: 'refused',
};

const RoomUpgradeAll = ({ room, fire, refresh }) => {
  const [run, setRun] = React.useState(null);   // {at, index, total, name, results: [[name, outcome]]}
  const [nowMs, setNowMs] = React.useState(() => Date.now());
  const busy = !!(run && run.index != null);
  React.useEffect(() => {
    if (!busy) return undefined;
    const t = setInterval(() => setNowMs(Date.now()), 1000);
    return () => clearInterval(t);
  }, [busy]);
  const targets = roomUpgradeTargets(room);
  if (!targets.length && !run) return null;
  const waitBack = async (satId, expected) => {
    const start = Date.now();
    for (;;) {
      let doc = null;
      try { doc = await apiGet('/api/rooms', { quiet: true }); } catch { doc = null; }
      const v = roomUpgradeWatch(doc, satId, expected);
      if (v !== 'running') return v;
      if (Date.now() - start > SAT_UPGRADE_WAIT_MS) return 'timeout';
      await new Promise((r) => setTimeout(r, ROOM_UPGRADE_POLL_MS));
    }
  };
  const start = async () => {
    const list = targets.slice();
    const names = list.map((s) => roomSatName(s, room));
    if (!await askConfirm(
      `Upgrade ${list.length === 1 ? '1 satellite' : `${list.length} satellites`} in the ${room.name}?\n\n${names.join('\n')}\n\n` +
      `One at a time: each pulls the new software from the Domovoi server and restarts, and the next ` +
      `starts once it is back. While one restarts the room may stop listening for a moment. ` +
      `${SAT_UPGRADE_EFFECT}`)) return;
    const results = [];
    for (let i = 0; i < list.length; i += 1) {
      const s = list[i];
      const name = roomSatName(s, room);
      setRun({ at: Date.now(), index: i, total: list.length, name, results: results.slice() });
      setNowMs(Date.now());
      let outcome;
      try {
        const res = await apiPost(`/api/satellites/${encodeURIComponent(s.satellite_id)}/upgrade`, {});
        const rec = res && res.upgrade;
        const startedMs = rec && rec.started_at ? Date.parse(rec.started_at) : NaN;
        const expected = (res && res.expected_sha) || null;
        satUpgradePresses.set(s.satellite_id, {
          at: Date.now(), expected, serverStartedMs: Number.isFinite(startedMs) ? startedMs : null,
        });
        outcome = await waitBack(s.satellite_id, expected);
      } catch (e) {
        outcome = e && e.status === 409 ? 'already' : 'refused';
        // A sign-in that didn't happen: stop asking for the rest.
        if (e && (e.status === 401 || e.status === 403)) { results.push([name, outcome]); break; }
      }
      results.push([name, outcome]);
    }
    setRun({ index: null, total: list.length, results });
    const ok = results.filter(([, o]) => o === 'done').length;
    fire(`Upgraded ${ok} of ${list.length}` + results.filter(([, o]) => o !== 'done')
      .map(([n, o]) => ` · ${n} ${ROOM_UPGRADE_SAID[o]}`).join(''));
    try { refresh(); } catch { /* the next read */ }
  };
  return (
    <div className="room-upgrade-all" style={{ padding: '10px 16px', borderBottom: '1px solid var(--border-soft)',
                                                display: 'flex', flexDirection: 'column', gap: 6 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
        <span style={{ flex: 1, minWidth: 160, fontSize: 12, color: 'var(--fg-muted)' }}>
          {busy ? `Upgrading ${run.name} (${run.index + 1} of ${run.total})…`
            : targets.length === 1 ? '1 satellite here needs an upgrade.'
              : targets.length ? `${targets.length} satellites here need an upgrade.` : 'Upgrade finished.'}
          {busy && <span className="mono" style={{ marginLeft: 6, color: 'var(--fg-faint)' }}>
            {satUpgradeClock(nowMs - run.at)}</span>}
        </span>
        {targets.length > 0 && (
          <Button variant="primary" icon="download-cloud" disabled={busy} onClick={start}>
            {busy ? 'Upgrading…' : 'Upgrade all'}
          </Button>
        )}
      </div>
      {busy && (
        <div className="room-upgrade-note" style={{ fontSize: 11, color: 'var(--fg-faint)' }}>
          One satellite at a time, each once the last is back. While one restarts the room may stop
          listening for a moment.
        </div>
      )}
      {run && run.results.length > 0 && (
        <ul className="room-upgrade-results" style={{ listStyle: 'none', margin: 0, padding: 0, fontSize: 12 }}>
          {run.results.map(([n, o]) => (
            <li key={n} data-outcome={o} style={{ color: o === 'done' ? 'var(--ok-ink)' : 'var(--warn-ink)' }}>
              {n} {ROOM_UPGRADE_SAID[o]}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
};

/* "Tune the speakers" (1.5.0): each speaker of the room plays a chirp in
 * turn while the others listen, so the room's speakers line up in the air,
 * not just at the audio API. POST /api/rooms/{room}/calibrate (admin); the
 * answer, and the last run's outcome from GET /api/rooms, say plainly what
 * was tuned and what kept its old setting. A room with one speaker that can
 * take part has nothing to tune against: no button, a line saying so. */
const RoomTuning = ({ room, admin, refresh }) => {
  const [busy, setBusy] = React.useState(false);
  const [note, setNote] = React.useState(null);   // {tone, text}
  React.useEffect(() => { setNote(null); }, [room.room_id]);
  const last = room.calibration || null;
  const able = (room.tunable_speakers || 0) >= 2;
  const tune = async () => {
    setBusy(true); setNote(null);
    try {
      const r = await apiPost(`/api/rooms/${encodeURIComponent(room.room_id)}/calibrate`, {});
      setNote({ tone: r && r.status === 'done' ? 'ok' : 'warn', text: (r && r.message) || 'Done' });
      refresh();
    } catch (e) {
      const d = e && e.detail && e.detail.detail;
      setNote({ tone: 'warn', text: typeof d === 'string' ? d : (roomsErrText(e, 'tune the speakers') || 'Could not tune the speakers') });
    } finally { setBusy(false); }
  };
  const shown = note || (last ? { tone: last.status === 'done' ? 'ok' : 'warn', text: last.message } : null);
  return (
    <div className="room-tuning" style={{ padding: '12px 16px', borderBottom: '1px solid var(--border-soft)',
                                          display: 'flex', flexDirection: 'column', gap: 6 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
        <div style={{ fontWeight: 600, flex: 1, minWidth: 140 }}>Speaker tuning</div>
        {admin && able && (
          <Button variant="ghost" icon="volume-2" disabled={busy} onClick={tune}>
            {busy ? 'Tuning…' : 'Tune the speakers'}
          </Button>
        )}
      </div>
      <div style={{ fontSize: 12, color: 'var(--fg-muted)' }}>
        {able
          ? 'Each speaker plays a short chirp while the others listen, so they all sound at the same moment.'
          : 'Tuning needs two connected speakers in this room that can take part.'}
      </div>
      {shown && (
        <div role="status" style={{ fontSize: 13, color: shown.tone === 'ok' ? 'var(--fg)' : 'var(--warn-ink)' }}>
          {shown.text}
        </div>
      )}
    </div>
  );
};

/* "Rooms that can hear this one" (1.5.0, owner answer Q3): rooms linked
 * here share one turn per wake word, answered by the satellite that heard
 * it best, instead of each answering. Off unless an admin links them (the
 * Rooms page suggests a link when two rooms keep waking together).
 * POST /api/rooms/{room}/links, DELETE /api/rooms/{room}/links/{other}. */
const RoomHearLinks = ({ room, rooms, admin, fire, refresh }) => {
  const [adding, setAdding] = React.useState(false);
  const [pick, setPick] = React.useState('');
  const [busy, setBusy] = React.useState(false);
  React.useEffect(() => { setAdding(false); setPick(''); }, [room.room_id]);
  const rid = encodeURIComponent(room.room_id);
  const linked = room.linked_rooms || [];
  const nameOf = (id) => (rooms.find(r => r.room_id === id) || {}).name || id;
  const choices = rooms.filter(r => r.room_id !== room.room_id && !linked.includes(r.room_id));
  const add = async () => {
    if (!pick) return;
    setBusy(true);
    try {
      await apiPost(`/api/rooms/${rid}/links`, { room_id: pick });
      fire(`The ${room.name} and the ${nameOf(pick)} now share one answer`);
      setAdding(false); setPick(''); refresh();
    } catch (e) { const t = roomsErrText(e, 'link rooms'); if (t) fire(t); }
    finally { setBusy(false); }
  };
  const remove = async (other) => {
    if (!await askConfirm(
      `Stop treating the ${nameOf(other)} as hearing the ${room.name}?\n\n` +
      `A wake word heard in both rooms will be answered in each of them again.`)) return;
    setBusy(true);
    try {
      await apiDelete(`/api/rooms/${rid}/links/${encodeURIComponent(other)}`);
      fire('Rooms unlinked');
      refresh();
    } catch (e) { const t = roomsErrText(e, 'unlink rooms'); if (t) fire(t); }
    finally { setBusy(false); }
  };
  if (!admin && linked.length === 0) return null;
  return (
    <div className="room-hear-links" style={{ padding: '12px 16px', borderBottom: '1px solid var(--border-soft)',
                                              display: 'flex', flexDirection: 'column', gap: 6 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
        <div style={{ fontWeight: 600, flex: 1, minWidth: 140 }}>Rooms that can hear this one</div>
        {admin && !adding && choices.length > 0 && (
          <Button variant="ghost" icon="plus" disabled={busy} onClick={() => setAdding(true)}>Add a room</Button>
        )}
      </div>
      <div style={{ fontSize: 12, color: 'var(--fg-muted)' }}>
        One wake word heard here and in a room listed here gets one answer, from the satellite that heard it best.
      </div>
      {linked.length === 0
        ? <div style={{ fontSize: 12, color: 'var(--fg-faint)' }}>none</div>
        : linked.map(other => (
          <div key={other} className="room-hear-link" style={{ display: 'flex', alignItems: 'center', gap: 8, minHeight: 32 }}>
            <span style={{ flex: 1 }}>{nameOf(other)}</span>
            {admin && <IconButton name="x" aria-label={`Remove the ${nameOf(other)}`} title={`Remove the ${nameOf(other)}`} onClick={() => remove(other)}/>}
          </div>
        ))}
      {admin && adding && (
        <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
          <select value={pick} aria-label="room that can hear this one" onChange={e => setPick(e.target.value)}
                  style={{ ...adoptInputStyle, height: 34, width: 'auto', minWidth: 150, maxWidth: '100%' }}>
            <option value="" disabled>choose a room</option>
            {choices.map(r => <option key={r.room_id} value={r.room_id}>{r.name}</option>)}
          </select>
          <Button variant="primary" disabled={busy || !pick} onClick={add}>Link</Button>
          <Button variant="ghost" disabled={busy} onClick={() => { setAdding(false); setPick(''); }}>Cancel</Button>
        </div>
      )}
    </div>
  );
};

/* The room's latest turn, when it had a choice of microphones: "Answered in
 * the Kitchen. Heard best by Kitchen phone." (design §3.2 item 10). */
const RoomLastTurn = ({ room }) => {
  const { items } = useApiList(`/api/satellites/${encodeURIComponent(room.room_id)}/conversations?limit=1`, { quiet: true });
  const c = (items || [])[0];
  if (!c || !c.heard_by) return null;
  return (
    <div className="room-last-turn" style={{ padding: '10px 16px', borderBottom: '1px solid var(--border-soft)',
                                             fontSize: 12, color: 'var(--fg-muted)' }}>
      <span className="mono" style={{ fontSize: 11, color: 'var(--fg-faint)', marginRight: 8 }}>{relTime(c.at)}</span>
      {satHeardByText(c)}
    </div>
  );
};

/* ---- The room drawer (one per room, 1.5.0) ---------------------------
 * A room is a place; its satellites live inside it. One drawer per room:
 * the room-wide tabs (overview with now playing, sessions, conversations,
 * recently played, notes, timers, the room's settings) as they were, and
 * the Satellites tab: every satellite of the room with its icon, name,
 * health and version, "Upgrade all", adding one, the room's speaker tuning
 * and the rooms that can hear it. Opening a satellite shows its own view
 * (SatDeviceView) inside the tab. There is no separate satellite drawer:
 * every way that opened one (a card, Settings → Rooms, Home's icons, the
 * help desk's and Health's links) opens this drawer on that satellite.
 *
 * `room` is the room from GET /api/rooms (null for a satellite that isn't
 * in a room yet: then the drawer is about that one device), `row` the
 * room's GET /api/satellites row (null for a room with nothing set up:
 * then only the tabs that need no row are offered), `focus` the satellite
 * to open on ({satId, at}). */
const ROOM_TABS = [
  { id: 'overview',      label: 'Overview',        icon: 'info',           row: true },
  { id: 'satellites',    label: 'Satellites',      icon: 'radio-tower' },
  { id: 'sessions',      label: 'Sessions',        icon: 'history' },
  { id: 'conversations', label: 'Conversations',   icon: 'message-square' },
  { id: 'recently',      label: 'Recently played', icon: 'music' },
  { id: 'notes',         label: 'Notes',           icon: 'sticky-note' },
  { id: 'timers',        label: 'Timers',          icon: 'timer' },
  { id: 'settings',      label: 'Settings',        icon: 'settings',       row: true },
];

// A satellite that is in no room yet, as the Satellites tab lists it.
const satFromRow = (row) => ({
  satellite_id: row.room_id, name: null, sat_type: row.sat_type, board: row.board,
  paired: !!(row.pairing && row.pairing.paired), connected: row.status === 'online',
  version: row.version, kind: row.sat_type === 'video' ? 'video'
    : (row.board === 'android_room' || row.board === 'ios_room') ? 'phone' : 'voice',
  health: null, last_seen_at: satLastSeen(row),
});

const RoomDrawer = ({ room, row = null, rooms = [], sats = [], admin, focus = null, startTab = null,
                      onClose, onAddSatellite, fire, refresh }) => {
  const roomId = room ? room.room_id : row ? row.room_id : null;
  // A room card opens on Satellites (startTab); a link to the room
  // (Home, Health, the help desk) on Overview, or on its satellite.
  const firstTab = (focus && focus.satId) || !row ? 'satellites'
    : startTab && ROOM_TABS.some((t) => t.id === startTab) ? startTab : 'overview';
  const [tab, setTab] = React.useState(firstTab);
  const [openSat, setOpenSat] = React.useState((focus && focus.satId) || null);
  const [renaming, setRenaming] = React.useState(false);
  const [name, setName] = React.useState('');
  const [busy, setBusy] = React.useState(false);
  React.useEffect(() => {
    setTab(firstTab); setOpenSat((focus && focus.satId) || null); setRenaming(false);
  }, [roomId, focus && focus.satId, focus && focus.at]);
  React.useEffect(() => {
    if (!roomId) return undefined;
    const onKey = (e) => { if (e.key === 'Escape') onClose(); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [roomId, onClose]);
  if (!roomId) return null;
  const list = room ? (room.satellites || []) : [satFromRow(row)];
  const title = room ? room.name : row.room_id;
  const rid = encodeURIComponent(roomId);
  const rename = async () => {
    if (!name.trim()) return;
    setBusy(true);
    try {
      await apiPatch(`/api/rooms/${rid}`, { name: name.trim() });
      fire('Room renamed');
      setRenaming(false); refresh();
    } catch (e) { const t = roomsErrText(e, 'rename'); if (t) fire(t); }
    finally { setBusy(false); }
  };
  const remove = async () => {
    if (!await askConfirm(`Delete the ${room.name}?\n\nOnly an empty room can go. Its history is kept.`)) return;
    setBusy(true);
    try {
      await apiDelete(`/api/rooms/${rid}`);
      fire('Room deleted');
      onClose(); refresh();
    } catch (e) { const t = roomsErrText(e, 'delete'); if (t) fire(t); }
    finally { setBusy(false); }
  };
  const tabs = ROOM_TABS.filter((t) => !t.row || row);
  const shown = tabs.some((t) => t.id === tab) ? tab : 'satellites';
  const opened = shown === 'satellites' && openSat ? list.find((s) => s.satellite_id === openSat) || null : null;
  const rh = room && room.health;
  return (
    <>
      <div onClick={onClose} style={{ position: 'fixed', inset: 0, background: 'oklch(0 0 0 / 0.18)', backdropFilter: 'blur(2px)', zIndex: 60 }}/>
      <aside aria-label={room ? `${room.name} room` : `${title}, not in a room yet`} className="room-drawer"
             data-health={rh ? rh.state : undefined}
             style={{ position: 'fixed', top: 0, right: 0, height: 'var(--app-h)', width: 560, maxWidth: '100%',
                      background: 'var(--card)', borderLeft: '1px solid var(--border)',
                      boxShadow: 'var(--shadow-md)', zIndex: 61, display: 'flex', flexDirection: 'column' }}>
        <div style={{ padding: '14px 16px', borderBottom: '1px solid var(--border-soft)',
                      display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
          {renaming ? (
            <>
              <input value={name} onChange={e => setName(e.target.value)} aria-label="room name" autoFocus
                     maxLength={120} onKeyDown={e => { if (e.key === 'Enter') rename(); }}
                     style={{ ...adoptInputStyle, flex: 1 }}/>
              <Button variant="primary" disabled={busy || !name.trim()} onClick={rename}>Save</Button>
              <Button variant="ghost" onClick={() => setRenaming(false)}>Cancel</Button>
            </>
          ) : (
            <>
              <div style={{ fontSize: 18, fontWeight: 600, letterSpacing: '-0.01em' }}>{title}</div>
              <span style={{ fontSize: 12, color: 'var(--fg-muted)' }}>
                {!room ? 'not in a room yet' : list.length === 1 ? '1 satellite' : `${list.length} satellites`}
              </span>
              {rh && rh.state !== 'empty' && (
                <span className="room-health-label" data-health={rh.state} title={`${room.name}: ${rh.label}`}>
                  {ROOM_HEALTH_ICON[rh.state] && <Icon name={ROOM_HEALTH_ICON[rh.state]} size={13}/>}
                  <span>{rh.label}</span>
                </span>
              )}
              {row && <SatRoomBattery s={row} online={row.status === 'online'}/>}
              {room && admin && <IconButton name="pencil" title="Rename room"
                                            onClick={() => { setName(room.name); setRenaming(true); }}/>}
              <div style={{ marginLeft: 'auto' }}><IconButton name="x" aria-label="close" title="close" onClick={onClose}/></div>
            </>
          )}
        </div>
        <Tabs tabs={tabs} value={shown} onChange={(t) => { setTab(t); if (t !== 'satellites') setOpenSat(null); }} padX={16}/>
        {/* Its own scroller: a table header sticks to this edge, not to .main's padding. */}
        <div style={{ flex: 1, overflow: 'auto', '--tbl-stick-top': '0px' }}>
          {shown === 'overview'      && <OverviewBody s={row} sats={sats} fire={fire} onClose={onClose} refresh={refresh}/>}
          {shown === 'sessions'      && <RoomSessionsBody room={roomId}/>}
          {shown === 'conversations' && <RoomConversationsBody room={roomId}/>}
          {shown === 'recently'      && <RoomRecentlyPlayedBody room={roomId} fire={fire}/>}
          {shown === 'notes'         && <RoomNotesBody room={roomId}/>}
          {shown === 'timers'        && <RoomTimersBody room={roomId} fire={fire}/>}
          {shown === 'settings'      && <RoomQuietHoursSettings room={roomId} fire={fire}/>}
          {shown === 'settings'      && typeof window.RoomCallsSettings === 'function'
                                     && <window.RoomCallsSettings room={roomId} admin={admin} fire={fire}/>}
          {shown === 'settings'      && <SatCaptureControl s={row} fire={fire} refresh={refresh}/>}
          {shown === 'settings'      && room && <KidsRoomSettings room={roomId} admin={admin} fire={fire}/>}
          {shown === 'satellites' && opened && (
            <SatDeviceView sat={opened} room={room} roomRow={row} sats={sats} fire={fire} refresh={refresh}
                           onBack={list.length > 1 || room ? () => setOpenSat(null) : null} onClose={onClose}/>
          )}
          {shown === 'satellites' && !opened && (
            <>
              {room && admin && <RoomUpgradeAll room={room} fire={fire} refresh={refresh}/>}
              {list.length === 0 ? (
                <Empty glyph="sleeping" title="no satellites here yet"
                       sub="move one in from another room, or approve a new one into this room"/>
              ) : room ? list.map(sat => (
                <RoomSatelliteRow key={sat.satellite_id} room={room} sat={sat} rooms={rooms} admin={admin}
                                  onOpen={setOpenSat} fire={fire} refresh={refresh}/>
              )) : (
                <SatDeviceView sat={list[0]} room={null} roomRow={row} sats={sats} fire={fire}
                               refresh={refresh} onBack={null} onClose={onClose}/>
              )}
              {room && admin && onAddSatellite && (
                <div style={{ padding: '10px 16px', borderBottom: '1px solid var(--border-soft)' }}>
                  <Button variant="ghost" icon="plus" onClick={() => onAddSatellite(room)}>
                    Add a satellite to the {room.name}
                  </Button>
                </div>
              )}
              {room && list.length > 1 && <RoomLastTurn room={room}/>}
              {room && list.length > 1 && <RoomTuning room={room} admin={admin} refresh={refresh}/>}
              {room && <RoomHearLinks room={room} rooms={rooms} admin={admin} fire={fire} refresh={refresh}/>}
              {room && admin && list.length === 0 && (
                <div style={{ padding: 16 }}>
                  <Button variant="ghost" icon="trash-2" disabled={busy} onClick={remove}>Delete this room</Button>
                </div>
              )}
              {room && admin && list.length > 0 && (
                <div style={{ padding: '12px 16px', fontSize: 12, color: 'var(--fg-muted)' }}>
                  A room can be deleted once its satellites are moved out.
                </div>
              )}
            </>
          )}
        </div>
      </aside>
    </>
  );
};

/* Where an address, a card or a link should open the room drawer
 * (Settings → Rooms). `parts` are the route's segments after
 * #settings/rooms: ['room', <room>] or ['room', <room>, 'sat', <satellite>]
 * (components.jsx roomDrawerHref), or ['sat', <satellite>] (satDrawerHref:
 * the help desk, Health, an old link that opened a satellite). A satellite
 * opens in the room it is in now, wherever the link thought it was; one in
 * no room opens the drawer on that device alone. Null: nothing to open. */
const roomDrawerTarget = (parts, rooms, sats) => {
  const p = Array.isArray(parts) ? parts : [];
  const roomList = Array.isArray(rooms) ? rooms : [];
  const rowList = Array.isArray(sats) ? sats : [];
  const satId = p[0] === 'sat' ? p[1] : p[0] === 'room' && p[2] === 'sat' ? p[3] : null;
  const roomId = p[0] === 'room' ? p[1] : null;
  if (!satId && !roomId) return null;
  if (satId) {
    const home = roomList.find((r) => (r.satellites || []).some((x) => x.satellite_id === satId));
    if (home) return { roomId: home.room_id, rowId: null, satId };
    if (rowList.some((x) => x.room_id === satId) && !roomList.some((r) => r.room_id === satId)) {
      return { roomId: null, rowId: satId, satId };
    }
    if (roomList.some((r) => r.room_id === satId)) return { roomId: satId, rowId: null, satId: null };
  }
  if (roomId && roomList.some((r) => r.room_id === roomId)) return { roomId, rowId: null, satId: null };
  if (roomId && rowList.some((x) => x.room_id === roomId)) return { roomId: null, rowId: roomId, satId: null };
  return null;
};

/* What a card of the Rooms page (one per GET /api/satellites row) opens:
 * its room; a row that is another room's satellite (a second device has a
 * row of its own) opens that room on it; a row in no room opens alone. */
const roomDrawerForRow = (row, rooms) => {
  const roomList = Array.isArray(rooms) ? rooms : [];
  if (roomList.some((r) => r.room_id === row.room_id)) return { roomId: row.room_id, rowId: null, satId: null };
  const home = roomList.find((r) => (r.satellites || []).some((x) => x.satellite_id === row.room_id));
  if (home) return { roomId: home.room_id, rowId: null, satId: row.room_id };
  return { roomId: null, rowId: row.room_id, satId: null };
};

/* The suggestion to link two rooms (owner answer Q3): one "hey Domovoi"
 * keeps waking satellites in both at once (the server counts these and
 * offers the pair from a few in a fortnight). Linking makes it one turn,
 * answered by the satellite that heard it best; "Keep them separate" is remembered and
 * the pair is never offered again (it can still be linked in the drawer). */
const RoomLinkOffer = ({ offer, rooms, fire, refresh }) => {
  const [busy, setBusy] = React.useState(false);
  const [a, b] = offer.rooms;
  const nameOf = (id) => (rooms.find(r => r.room_id === id) || {}).name || id;
  const link = async () => {
    setBusy(true);
    try {
      await apiPost(`/api/rooms/${encodeURIComponent(a)}/links`, { room_id: b });
      fire(`The ${nameOf(a)} and the ${nameOf(b)} now share one answer`);
      refresh();
    } catch (e) { const t = roomsErrText(e, 'link rooms'); if (t) fire(t); }
    finally { setBusy(false); }
  };
  const dismiss = async () => {
    setBusy(true);
    try {
      await apiPost(`/api/rooms/${encodeURIComponent(a)}/links/${encodeURIComponent(b)}/dismiss`, {});
      fire('Suggestion dismissed');
      refresh();
    } catch (e) { const t = roomsErrText(e, 'dismiss'); if (t) fire(t); }
    finally { setBusy(false); }
  };
  return (
    <Card>
      <div className="room-link-offer" style={{ display: 'flex', alignItems: 'center', gap: 10,
                                                 padding: '10px 16px', flexWrap: 'wrap' }}>
        <div style={{ flex: 1, minWidth: 200, fontSize: 13, lineHeight: 1.5 }}>
          The {nameOf(a)} and the {nameOf(b)} often both answer the same wake word.
          Link them so one satellite answers?
        </div>
        <Button icon="link" disabled={busy} onClick={link}>Link them</Button>
        <Button variant="ghost" disabled={busy} onClick={dismiss}>Keep them separate</Button>
      </div>
    </Card>
  );
};

/* The admin's room tools above the room cards: "Add a room", and the
 * offers to link or merge rooms. Until 2026-11-30 these sat with a second
 * list of the rooms ("rooms and their satellites") under the cards; the
 * cards are the one list now and each opens its room's drawer. Nothing
 * here for anyone else (every one of these is an admin's change). */
const RoomTools = ({ rooms, merge = [], links = [], admin, fire, refresh }) => {
  const [adding, setAdding] = React.useState(false);
  const [name, setName] = React.useState('');
  const [busy, setBusy] = React.useState('');
  const create = async () => {
    if (!name.trim()) return;
    setBusy('create');
    try {
      await apiPost('/api/rooms', { name: name.trim() });
      fire('Room added');
      setName(''); setAdding(false); refresh();
    } catch (e) { const t = roomsErrText(e, 'add room'); if (t) fire(t); }
    finally { setBusy(''); }
  };
  // Only the admin's click merges; the server never does it on its own.
  const doMerge = async (offer) => {
    const [keep, ...rest] = offer.rooms;
    if (!await askConfirm(
      `Merge the ${offer.rooms.length} rooms called ${offer.name} into one?\n\n` +
      `Their satellites all move into it. Voices a satellite learned in its old room are ` +
      `forgotten, and speaker tuning is cleared.`)) return;
    setBusy(keep);
    try {
      await apiPost(`/api/rooms/${encodeURIComponent(keep)}/merge`, { rooms: rest });
      fire(`Merged into one ${offer.name}`);
      refresh();
    } catch (e) { const t = roomsErrText(e, 'merge'); if (t) fire(t); }
    finally { setBusy(''); }
  };
  if (!admin) return null;
  return (
    <div className="room-tools" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
      {!adding && (
        <div style={{ display: 'flex', justifyContent: 'flex-end' }}>
          <Button variant="ghost" icon="plus" onClick={() => setAdding(true)}>Add a room</Button>
        </div>
      )}
      {adding && (
        <Card>
          <div style={{ display: 'flex', gap: 6, padding: '10px 16px' }}>
            <input value={name} onChange={e => setName(e.target.value)} aria-label="new room name"
                   placeholder="Porch" maxLength={120} autoFocus
                   onKeyDown={e => { if (e.key === 'Enter') create(); }}
                   style={{ ...adoptInputStyle, flex: 1 }}/>
            <Button variant="primary" disabled={busy === 'create' || !name.trim()} onClick={create}>Add</Button>
            <Button variant="ghost" onClick={() => { setAdding(false); setName(''); }}>Cancel</Button>
          </div>
        </Card>
      )}
      {links.map(offer => (
        <RoomLinkOffer key={offer.rooms.join(',')} offer={offer} rooms={rooms} fire={fire} refresh={refresh}/>
      ))}
      {merge.map(offer => (
        <Card key={offer.rooms.join(',')}>
          <div className="room-merge-offer" style={{ display: 'flex', alignItems: 'center', gap: 10,
                                                      padding: '10px 16px', flexWrap: 'wrap' }}>
            <div style={{ flex: 1, minWidth: 200, fontSize: 13, lineHeight: 1.5 }}>
              {offer.rooms.length} rooms are all called {offer.name}. Are they the same room?
            </div>
            <Button icon="merge" disabled={!!busy} onClick={() => doMerge(offer)}>Merge into one</Button>
          </div>
        </Card>
      ))}
    </div>
  );
};

const SAT_ROOMS_DOC_EVENTS = ['satellites.presence.changed', 'satellites.health.changed', 'room_battery.changed'];

const SatellitesPage = ({ embedded = false } = {}) => {
  const [tick, setTick] = React.useState(0);
  const [fire, toastNode] = useToast();

  const { items: sats, loading, refresh } = useApiList('/api/satellites', {
    eventTypes: ['satellites.presence.changed', 'satellites.wifi.changed', 'satellites.dropins.changed', 'satellites.display.changed', 'satellites.pending.changed', 'music.now_playing.changed', 'room_battery.changed'],
  });
  // Whether the server's core answers (the web's /api/health pings it):
  // while it doesn't, no satellite can connect, and the page says that
  // rather than showing every room "offline" (incident 2026-10-14).
  const { data: health, refresh: refreshHealth } = useApiObject('/api/health', { quiet: true });
  React.useEffect(() => {
    const t = setInterval(refreshHealth, SAT_HEALTH_POLL_MS);
    return () => clearInterval(t);
  }, [refreshHealth]);
  const coreDown = !!health && health.domovoi_reachable === false;
  // Why the core can't serve: its database (the web's own ping fails too),
  // or a core that runs but can't answer (its loop answers /v1/alive), or a
  // core that is stopped or frozen. Only the last one is the core's to fix
  // by restarting.
  const downWhy = !coreDown ? null
    : health.db_reachable === false ? 'db'
      : health.core_alive === true ? 'sick' : 'frozen';
  const wasDown = React.useRef(false);
  React.useEffect(() => {
    if (wasDown.current && !coreDown) refresh();   // back: the live state again
    wasDown.current = coreDown;
  }, [coreDown, refresh]);
  // Rooms and the satellites in them (1.5.0); a household read, the
  // changes on it are the admin's. The admin-only reads below (approvals,
  // join problems, the SD card's) are made for the admin alone: a paired
  // household browser opening Rooms sees the room list and no sign-in
  // prompt (SAT-19).
  const adminIn = useAdminSignedIn();
  const { items: approvals, refresh: refreshApprovals } = useApiList(adminIn ? '/api/satellites/approvals' : null);
  // Re-read on the pushes that move a room's health ("needs upgrade",
  // "upgrading", offline, a device's issues): before 2026-11-30 only a
  // change in how many satellites there are did, so an upgrade left the
  // cards on "needs upgrade" until a reload. The phone apps' set.
  const { data: roomsDoc, refresh: refreshRoomsDoc } = useApiObject('/api/rooms', {
    quiet: true, eventTypes: SAT_ROOMS_DOC_EVENTS });
  const roomList = (roomsDoc && Array.isArray(roomsDoc.rooms)) ? roomsDoc.rooms : [];
  const mergeOffers = (roomsDoc && Array.isArray(roomsDoc.merge_offers)) ? roomsDoc.merge_offers : [];
  const linkOffers = (roomsDoc && Array.isArray(roomsDoc.link_suggestions)) ? roomsDoc.link_suggestions : [];
  // The room drawer: {roomId, rowId, satId, at}, or null. roomId is a room
  // of GET /api/rooms; rowId a satellite in no room yet (its own row);
  // satId the satellite to open on.
  const [drawer, setDrawer] = React.useState(null);
  const openDrawer = React.useCallback((t) => { if (t) setDrawer({ ...t, at: Date.now() }); }, []);
  const [spareTarget, setSpareTarget] = React.useState(null);
  const refreshRooms = React.useCallback(() => { refreshRoomsDoc(); refresh(); }, [refreshRoomsDoc, refresh]);
  React.useEffect(() => { refreshRoomsDoc(); }, [sats.length, approvals.length, refreshRoomsDoc]);
  // Why a room couldn't join, when only the server knows (a dialled
  // address it can't prove is its own, a room paired with another device):
  // otherwise the room's ring just stays red. Admin read, like approvals.
  const { data: joinDoc, refresh: refreshJoin } = useApiObject(adminIn ? '/api/satellites/join-problems' : null, { quiet: true });
  const joinProblems = (joinDoc && Array.isArray(joinDoc.problems)) ? joinDoc.problems : [];
  const [approvalBusy, setApprovalBusy] = React.useState('');
  // {room_id, tone, text} — the refusal that belongs beside THAT room's
  // code box. One at a time: the operator is standing at one satellite.
  const [approvalError, setApprovalError] = React.useState(null);

  // The satellite retries on its own, so this list settles without a push
  // channel; poll while the page is open.
  React.useEffect(() => {
    if (!adminIn) return undefined;
    const t = setInterval(() => { refreshApprovals(); refreshJoin(); }, 5000);
    return () => clearInterval(t);
  }, [adminIn, refreshApprovals, refreshJoin]);

  const decide = async (a, action, code, roomChoice) => {
    if (action === 'reject' && !await askConfirm(
      `Reject ${a.room_id}?\n\nThe room device keeps retrying until it is ` +
      `approved or powered off — this clears the request, it doesn't ban the device.`
    )) return;
    setApprovalBusy(a.room_id);
    setApprovalError(null);
    try {
      // The code rides with the approval: the server compares it before it
      // binds the room to that device, so an approve without one is refused.
      const r = await apiPost(`/api/satellites/approvals/${encodeURIComponent(a.satellite_id || a.room_id)}/${action}`,
                              action === 'approve' ? { code, ...(roomChoice || {}) } : {});
      // A room device that checks the code itself (1.4.0) hasn't said yes
      // yet: it confirms on its next visit, within seconds. Don't call it
      // approved before it is.
      fire(action !== 'approve' ? `${a.room_id} rejected`
        : r && r.waiting_for_device ? `Code sent — ${a.room_id} finishes joining when it checks in`
          : `${a.room_id} approved`);
      refreshApprovals();
    } catch (e) {
      // A refusal about the code stays on the card the operator is
      // looking at, in the server's own words (F-050). Everything else
      // is a page-level problem and keeps the toast — and a genuine
      // sign-in refusal says nothing here at all, because data.js has
      // already put the password modal on screen for it (F-006).
      const field = action === 'approve' ? approvalFieldError(e) : null;
      if (field) setApprovalError({ room_id: a.room_id, ...field });
      else {
        const said = mutationErrorText(e, action, { kept: false });
        if (said) fire(said);
      }
    } finally {
      setApprovalBusy('');
    }
  };

  const { items: pending } = useApiList('/api/satellites/pending', {
    eventTypes: ['satellites.pending.changed'],
  });
  // Inside WSL (a Windows install) the server can't see USB drives, so
  // nothing ever turns up under "plugged in"; the empty state points at
  // the Wi-Fi setup route instead of the USB port.
  const { data: caps } = useApiObject('/api/capabilities');
  const onWsl = caps?.host_kind === 'wsl';
  // The Mac installer's VM: no USB adoption either; its menu-bar icon
  // writes the card when the Mac side says it can.
  const onMac = caps?.host_kind === 'mac';
  const macHelper = onMac && caps?.mac_card_helper === true;
  const [adoptTarget, setAdoptTarget] = React.useState(null);   // {pending, force}
  const [adoptedIds, setAdoptedIds] = React.useState({});       // pending_id → room

  React.useEffect(() => {
    const i = setInterval(() => setTick(t => t + 1), 1000);
    return () => clearInterval(i);
  }, []);
  // Reset tick on payload change so the locally-extrapolated elapsed
  // time follows the freshly-fetched canonical elapsed_sec.
  React.useEffect(() => { setTick(0); }, [sats.length, JSON.stringify(sats.map(s => s.now_playing?.elapsed_sec))]);

  // A link to the room drawer (#settings/rooms/room/<room>[/sat/<id>],
  // #settings/rooms/sat/<id>: Home's icons, Health, the help desk, an old
  // link that opened a satellite): read on load and on every change, and
  // opened once the rooms are known.
  const [linkParts, setLinkParts] = React.useState(null);
  React.useEffect(() => {
    const read = () => {
      const parts = routeParts(resolveRoute(currentRoute()));
      if (parts[0] === 'settings' && ['rooms', 'satellites'].includes(parts[1])
          && ['room', 'sat'].includes(parts[2])) setLinkParts(parts.slice(2));
    };
    read();
    window.addEventListener('hashchange', read);
    return () => window.removeEventListener('hashchange', read);
  }, []);
  React.useEffect(() => {
    if (!linkParts || !roomsDoc || loading) return;
    openDrawer(roomDrawerTarget(linkParts, roomList, sats));
    setLinkParts(null);
  }, [linkParts, roomsDoc, loading]);
  const closeDrawer = React.useCallback(() => {
    setDrawer(null);
    // Closed: the address no longer names it (a reload doesn't reopen it).
    const parts = routeParts(resolveRoute(currentRoute()));
    if (parts[0] === 'settings' && parts.length > 2 && ['room', 'sat'].includes(parts[2])) {
      try { window.history.replaceState(null, '', `#settings/${parts[1]}`); } catch { /* the address stays */ }
    }
  }, []);
  const drawerRoom = drawer && drawer.roomId ? roomList.find(r => r.room_id === drawer.roomId) || null : null;
  const drawerRow = drawer ? sats.find(s => s.room_id === (drawer.roomId || drawer.rowId)) || null : null;
  const roomOfRow = (s) => roomForRow(s, roomList);
  // A second device's own row lives inside its room: no card of its own
  // (components.jsx). Until the rooms answer, `null`: hidden by `devices`.
  const cardRows = sats.filter(s => !rowIsOtherRoomsSatellite(s, roomsDoc ? roomList : null, sats));
  const onlineCount = sats.filter(s => s.status === 'online').length;
  const offlineCount = sats.filter(s => s.status === 'offline').length;
  const waitingCount = sats.filter(s => s.status === 'waiting').length;

  // Group cards under room-label headings once any label exists;
  // unlabeled satellites stay in a flat grid below.
  const labels = [...new Set(cardRows.map(s => s.room_label).filter(Boolean))].sort();
  const unlabeled = cardRows.filter(s => !s.room_label);
  // Rooms no card draws (empty, or nothing connected yet): a small card
  // each, after the others, so every room of GET /api/rooms has one way in.
  const drawnRooms = new Set(cardRows.map(s => (roomOfRow(s) || {}).room_id).filter(Boolean));
  const bareRooms = roomList.filter(r => !drawnRooms.has(r.room_id)
    && !sats.some(s => s.room_id === r.room_id));
  // A card opens its room's drawer on the Satellites tab (owner, 2026-11-30).
  const openCard = (row) => openDrawer({ ...roomDrawerForRow(row, roomList), tab: 'satellites' });
  const grid = (list, extra = []) => (
    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))', gap: 14 }}>
      {list.map(s => <SatCard key={s.room_id} s={s} room={roomOfRow(s)} tick={tick} coreDown={coreDown}
                              onOpen={openCard}/>)}
      {extra.map(r => <RoomOnlyCard key={`room:${r.room_id}`} room={r} coreDown={coreDown}
                                    onOpen={() => openDrawer({ roomId: r.room_id, rowId: null, satId: null, tab: 'satellites' })}/>)}
    </div>
  );

  const summary = coreDown
    ? `the core isn’t answering · ${sats.length} known`
    : `${onlineCount} online · ${offlineCount} offline${waitingCount ? ` · ${waitingCount} waiting` : ''} · ${sats.length} known`;
  const body = (
    <>
      {coreDown && (
        <Card>
          <div className="sat-core-down" style={{ padding: '14px 16px', display: 'flex', flexDirection: 'column', gap: 8 }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
              <StatusDot tone="err"/>
              <span style={{ fontSize: 14, fontWeight: 600 }}>
                {downWhy === 'db'
                  ? 'The database isn’t answering, so rooms can’t connect.'
                  : downWhy === 'sick'
                    ? 'The server’s core is running but can’t answer, so rooms can’t connect.'
                    : 'The server’s core isn’t answering, so rooms can’t connect.'}
              </span>
            </div>
            <div style={{ fontSize: 12, color: 'var(--fg-muted)' }}>
              {downWhy === 'db'
                ? 'The core needs it for every room. Restarting the core won’t help; the database has to come back first. '
                : downWhy === 'sick'
                  ? 'It is most likely waiting on its database. Restarting it won’t help while that lasts. '
                  : ''}
              The rooms below are as they were last heard from. They reconnect by themselves once the core is back.
            </div>
            {downWhy === 'frozen' && <CoreRestart onBack={() => { refreshHealth(); refresh(); }}/>}
          </div>
        </Card>
      )}
      {joinProblems.length > 0 && (
        <Card>
          <div style={{ padding: '12px 16px', display: 'flex', flexDirection: 'column', gap: 6 }}>
            <div className="label">couldn’t join</div>
            {joinProblems.map(p => (
              <div key={`${p.kind}:${p.subject}`} style={{ display: 'flex', gap: 8, alignItems: 'baseline' }}>
                <StatusDot tone="warn"/>
                <span style={{ fontSize: 13, lineHeight: 1.5 }}>
                  {p.text}
                  <span style={{ color: 'var(--fg-muted)', fontSize: 12 }}>
                    {' '}· {p.at ? new Date(p.at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : ''}
                    {p.count > 1 ? ` · ${p.count} times` : ''}
                  </span>
                </span>
              </div>
            ))}
          </div>
        </Card>
      )}
      {approvals.length > 0 && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
          <div className="label">waiting for approval</div>
          {approvals.map(a => (
            <ApprovalCard key={a.room_id} a={a} rooms={roomList} busy={approvalBusy === a.room_id}
                          error={approvalError && approvalError.room_id === a.room_id
                                 ? approvalError : null}
                          onClearError={() => setApprovalError(null)}
                          onApprove={(x, code, choice) => decide(x, 'approve', code, choice)}
                          onReject={x => decide(x, 'reject')}/>
          ))}
        </div>
      )}

      {pending.length > 0 && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
          <div className="label">plugged in — ready to adopt</div>
          {pending.map(p => (
            <PendingSatCard key={p.pending_id} p={p}
                            adopted={!!adoptedIds[p.pending_id]}
                            onAdopt={(pnd, force) => setAdoptTarget({ pending: pnd, force })}/>
          ))}
        </div>
      )}

      <RoomTools rooms={roomList} merge={mergeOffers} links={linkOffers} admin={adminIn}
                 fire={fire} refresh={refreshRooms}/>

      {loading && sats.length === 0 ? (
        <Card><div style={{ padding: 40, textAlign: 'center', fontSize: 12, color: 'var(--fg-muted)' }}>loading rooms…</div></Card>
      ) : sats.length === 0 && bareRooms.length === 0 ? (
        <Card><Empty glyph="sleeping" title="no rooms set up yet"
                     sub={onWsl
                       ? "build the card's files below, write them with the tray icon's card helper, then set the room up from a phone — no USB adoption while Domovoi runs inside WSL on Windows"
                       : macHelper
                       ? "build the card's files below, write them with the menu-bar icon's Prepare an SD card..., then set the room up from a phone"
                       : onMac
                       ? "build the card's files below, copy them onto the card in Finder (the zip's README.txt has the steps), then set the room up from a phone"
                       : "plug a room device into this machine's USB port to adopt it — or set one up by hand"}
                     action={adminIn ? <Button icon="disc-3" onClick={() => window.openPrepareMediaCard()}>
                       prepare a room's SD card
                     </Button> : null}/></Card>
      ) : labels.length === 0 ? (
        grid(cardRows, bareRooms)
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
          {labels.map(label => (
            <div key={label}>
              <div className="label" style={{ marginBottom: 8 }}>{label}</div>
              {grid(cardRows.filter(s => s.room_label === label))}
            </div>
          ))}
          {(unlabeled.length > 0 || bareRooms.length > 0) && (
            <div>
              {labels.length > 0 && <div className="label" style={{ marginBottom: 8 }}>ungrouped</div>}
              {grid(unlabeled, bareRooms)}
            </div>
          )}
        </div>
      )}

      <Broadcast onlineCount={onlineCount} fire={fire}/>

      <MusicGroupsCard sats={sats} fire={fire}/>

      {/* The admin's: its reads (/api/satellites/media/*) are admin-only. */}
      {adminIn && <PrepareMediaCard fire={fire}/>}

      <SpareDeviceCard fire={fire} target={spareTarget}/>

      {drawer && (drawerRoom || drawerRow) && (
        <RoomDrawer room={drawerRoom} row={drawerRow} rooms={roomList} sats={sats} admin={adminIn}
                    focus={drawer.satId ? { satId: drawer.satId, at: drawer.at } : null}
                    startTab={drawer.tab || null}
                    onClose={closeDrawer}
                    onAddSatellite={(r) => { closeDrawer(); setSpareTarget({ room_id: r.room_id, name: r.name, at: Date.now() }); }}
                    fire={fire} refresh={refreshRooms}/>
      )}
      {adoptTarget && (
        <AdoptModal pending={adoptTarget.pending} sats={sats} force={adoptTarget.force}
                    onClose={() => setAdoptTarget(null)}
                    onAdopted={(pendingId, room) => {
                      setAdoptedIds(a => ({ ...a, [pendingId]: room }));
                      setAdoptTarget(null);
                      refresh();
                    }}
                    fire={fire}/>
      )}
      {toastNode}
    </>
  );
  if (embedded) {
    return (
      <div className="sat-panel">
        <div className="sat-panel-summary mono">{summary}</div>
        {body}
      </div>
    );
  }
  return (
    <div className="page">
      <PageHeader title="Rooms" sub={summary}/>
      {body}
    </div>
  );
};

// Settings → Rooms (settings.jsx).
const SatellitesPanel = () => <SatellitesPage embedded/>;

window.SatellitesPage = SatellitesPage;
window.SatellitesPanel = SatellitesPanel;
// Home (home.jsx) shows the same rooms, timers and broadcast. It reads
// these from window instead of declaring its own: every page script
// shares one Babel scope, and a second top-level `const wifiTone` would
// be a SyntaxError that kills whichever file loads later.
Object.assign(window, { wifiTone, fmtRemaining, remainingFromExpiresAt, Broadcast });
