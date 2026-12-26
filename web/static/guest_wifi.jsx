/* The guest Wi-Fi card (1.6.0): Settings → Household → Guest Wi-Fi, and
 * its card on Home.
 *
 * An admin sets the guest network's name, security and password. The card
 * shows the name and password in words and a WIFI: QR code a phone camera
 * joins from (drawn here from the modules the server sends, `card.qr`:
 * one string per row, '#' dark). It prints through the house's printing.
 *
 * Who sees the card where (domovoi/guest_wifi.py says why):
 *   * a household browser: on Home, folded behind "Show the card";
 *   * a shared screen or a guest's browser: only after an admin pressed
 *     "Show on this screen" in this browser, and then open. That keeps a
 *     key in this browser's storage (GWIFI_SCREEN_KEY), sent as
 *     X-Guest-Wifi-Screen; "Stop showing" in Settings revokes it.
 *
 * Data:
 *   GET    /api/guest-wifi                 · { configured, card }  (household)
 *   PUT    /api/guest-wifi                 · { ssid, security, password?, hidden } (admin)
 *   DELETE /api/guest-wifi                 (admin)
 *   POST   /api/guest-wifi/print           · { printer_id? } (household)
 *   GET    /api/guest-wifi/screens         · { screens: [{ id, label, created_at, last_seen_at }] } (admin)
 *   POST   /api/guest-wifi/screens         · { label } → { id, label, key } (admin)
 *   DELETE /api/guest-wifi/screens/{id}    (admin)
 *   GET    /api/guest-wifi/screen          · X-Guest-Wifi-Screen → { configured, card }
 *
 * Every top-level name starts with GWifi / GWIFI_: the dashboard's scripts
 * share one Babel scope.
 */

const GWIFI_SCREEN_KEY = 'domovoi-guest-wifi-screen';
const GWIFI_SCREEN_ID = 'domovoi-guest-wifi-screen-id';
const GWIFI_SECURITY = [
  { v: 'WPA2', label: 'WPA2 (most home networks)' },
  { v: 'WPA3', label: 'WPA3' },
  { v: 'WPA', label: 'WPA (older routers)' },
  { v: 'nopass', label: 'Open (no password)' },
];

// Both keys are the house's own (House, auth.js).
const _gwifiKey = (name) => (typeof House !== 'undefined' ? House.key(name) : name);
const GWifiStore = {
  get(k) { try { return window.localStorage.getItem(_gwifiKey(k)); } catch { return null; } },
  set(k, v) { try { window.localStorage.setItem(_gwifiKey(k), v); } catch { /* private window */ } },
  drop(k) { try { window.localStorage.removeItem(_gwifiKey(k)); } catch { /* private window */ } },
};

/* The QR, as SVG squares, with a quiet zone of four modules. */
const GWifiQr = ({ rows, size = 200 }) => {
  if (!rows || !rows.length) return null;
  const n = rows.length + 8;
  const rects = [];
  rows.forEach((row, y) => {
    for (let x = 0; x < row.length; x += 1) {
      if (row[x] === '#') rects.push(<rect key={`${x}-${y}`} x={x + 4} y={y + 4} width="1.02" height="1.02"/>);
    }
  });
  return (
    <svg viewBox={`0 0 ${n} ${n}`} width={size} height={size} role="img"
         aria-label="QR code: point a phone's camera at it to join the guest Wi-Fi"
         style={{ background: '#fff', borderRadius: 8, display: 'block' }} shapeRendering="crispEdges">
      <g fill="#000">{rects}</g>
    </svg>
  );
};

/* The card itself: QR, then the name and password in words. */
const GWifiCardView = ({ card, onPrint, printing }) => {
  if (!card) return null;
  if (card.broken) {
    return (
      <div style={{ fontSize: 13, color: 'var(--fg-muted)' }}>
        The saved password can't be read on this server (its key file is missing). An admin can type it
        again in Settings → Household → Guest Wi-Fi.
      </div>
    );
  }
  return (
    <div className="gwifi-card" data-testid="guest-wifi-card"
         style={{ display: 'flex', flexWrap: 'wrap', gap: 18, alignItems: 'center' }}>
      <GWifiQr rows={card.qr} size={180}/>
      <div style={{ display: 'flex', flexDirection: 'column', gap: 10, minWidth: 0 }}>
        <div>
          <div style={{ fontSize: 12, color: 'var(--fg-muted)' }}>Network</div>
          <div style={{ fontSize: 20, fontWeight: 600, wordBreak: 'break-all' }}>{card.ssid}</div>
        </div>
        <div>
          <div style={{ fontSize: 12, color: 'var(--fg-muted)' }}>Password</div>
          {card.password
            ? <div className="mono" style={{ fontSize: 20, fontWeight: 600, wordBreak: 'break-all' }}>{card.password}</div>
            : <div style={{ fontSize: 15 }}>No password needed</div>}
        </div>
        <div style={{ fontSize: 12, color: 'var(--fg-muted)' }}>
          Point your phone's camera at the code to join.
        </div>
        {onPrint && (
          <div><Button icon="printer" disabled={printing} onClick={onPrint}>
            {printing ? 'Sending…' : 'Print the card'}</Button></div>
        )}
      </div>
    </div>
  );
};

/* Whether this house has a printer that prints (a household read). */
const useGWifiPrinter = (enabled) => {
  const [has, setHas] = React.useState(false);
  React.useEffect(() => {
    if (!enabled) { setHas(false); return undefined; }
    let alive = true;
    apiGet('/api/printers', { quiet: true })
      .then((r) => { if (alive) setHas(!!(r && r.has_printer)); })
      .catch(() => { if (alive) setHas(false); });
    return () => { alive = false; };
  }, [enabled]);
  return has;
};

const useGWifiPrint = (fire) => {
  const [printing, setPrinting] = React.useState(false);
  const print = async () => {
    setPrinting(true);
    try {
      await apiPost('/api/guest-wifi/print', {});
      fire('printing the guest Wi-Fi card');
    } catch (e) {
      fire(apiErrorText(e) || 'couldn’t print the card');
    } finally { setPrinting(false); }
  };
  return [print, printing];
};

/* ---- Settings → Household → Guest Wi-Fi ---------------------------- */

const GuestWifiPanel = () => {
  const admin = useAdminSignedIn();
  const [fire, toastNode] = useToast();
  const { data, refresh } = useApiObject('/api/guest-wifi', { quiet: true, refetchOnAuth: true });
  const card = (data && data.card) || null;
  const [ssid, setSsid] = React.useState('');
  const [security, setSecurity] = React.useState('WPA2');
  const [password, setPassword] = React.useState('');
  const [showPw, setShowPw] = React.useState(false);
  const [hidden, setHidden] = React.useState(false);
  const [saving, setSaving] = React.useState(false);
  const [screens, setScreens] = React.useState([]);
  const [here, setHere] = React.useState(() => GWifiStore.get(GWIFI_SCREEN_ID));
  const [confirmRemove, setConfirmRemove] = React.useState(false);
  const hasPrinter = useGWifiPrinter(!!card);
  const [print, printing] = useGWifiPrint(fire);

  React.useEffect(() => {
    if (!card) return;
    setSsid(card.ssid || '');
    setSecurity(card.security || 'WPA2');
    setHidden(!!card.hidden);
    setPassword('');
  }, [card && card.ssid, card && card.security, card && card.updated_at]);

  const loadScreens = React.useCallback(() => {
    if (!admin) { setScreens([]); return; }
    apiGet('/api/guest-wifi/screens', { quiet: true })
      .then((r) => setScreens((r && r.screens) || []))
      .catch(() => setScreens([]));
  }, [admin]);
  React.useEffect(() => { loadScreens(); }, [loadScreens]);

  const save = async () => {
    setSaving(true);
    try {
      const body = { ssid, security, hidden };
      if (security !== 'nopass' && password) body.password = password;
      await apiPut('/api/guest-wifi', body);
      setPassword('');
      fire('guest Wi-Fi saved');
      refresh();
    } catch (e) {
      reportMutationFailure(fire, 'save', e, { kept: true });
    } finally { setSaving(false); }
  };

  const remove = async () => {
    setSaving(true);
    try {
      await apiDelete('/api/guest-wifi');
      GWifiStore.drop(GWIFI_SCREEN_KEY);
      GWifiStore.drop(GWIFI_SCREEN_ID);
      setHere(null);
      fire('guest Wi-Fi removed');
      setConfirmRemove(false);
      refresh();
      loadScreens();
    } catch (e) {
      reportMutationFailure(fire, 'remove', e);
    } finally { setSaving(false); }
  };

  const showHere = async () => {
    try {
      let label = 'A screen';
      try { if (typeof DeviceIdentity !== 'undefined' && DeviceIdentity.name) label = DeviceIdentity.name() || label; } catch {}
      const r = await apiPost('/api/guest-wifi/screens', { label });
      GWifiStore.set(GWIFI_SCREEN_KEY, r.key);
      GWifiStore.set(GWIFI_SCREEN_ID, String(r.id));
      setHere(String(r.id));
      fire('this screen shows the guest Wi-Fi on Home');
      loadScreens();
    } catch (e) {
      reportMutationFailure(fire, 'show on this screen', e);
    }
  };

  const stopShowing = async (id) => {
    try {
      await apiDelete(`/api/guest-wifi/screens/${encodeURIComponent(id)}`);
    } catch (e) {
      if (!(e && e.status === 404)) { reportMutationFailure(fire, 'stop showing', e); return; }
    }
    if (String(id) === String(here)) {
      GWifiStore.drop(GWIFI_SCREEN_KEY);
      GWifiStore.drop(GWIFI_SCREEN_ID);
      setHere(null);
    }
    fire('stopped showing it there');
    loadScreens();
  };

  const needsPassword = security !== 'nopass' && !(card && card.password) && !password;
  const field = { font: 'inherit', fontSize: 13, height: 32, padding: '0 10px', borderRadius: 'var(--r-sm)',
                  border: '1px solid var(--border)', background: 'var(--card)', color: 'var(--fg)' };
  const hereListed = here && screens.some((s) => String(s.id) === String(here));

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      <Card title="Guest Wi-Fi"
            sub="A card with your guest network's name, password and a code a phone's camera joins from. Domovoi never says the password out loud: asked for it, it offers to print the card or show it on a screen.">
        <div style={{ padding: 16, display: 'flex', flexDirection: 'column', gap: 16 }}>
          {card ? <GWifiCardView card={card} onPrint={hasPrinter ? print : null} printing={printing}/>
            : <div style={{ fontSize: 13, color: 'var(--fg-muted)' }}>
                {admin ? 'Not set up yet.' : 'Not set up yet. An admin can add it here.'}
              </div>}
          {admin && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 10, maxWidth: 460 }}
                 data-testid="guest-wifi-form">
              <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
                Network name
                <input type="text" value={ssid} maxLength={32} onChange={(e) => setSsid(e.target.value)}
                       autoComplete="off" style={field}/>
              </label>
              <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
                Security
                <select value={security} onChange={(e) => setSecurity(e.target.value)} style={field}>
                  {GWIFI_SECURITY.map((o) => <option key={o.v} value={o.v}>{o.label}</option>)}
                </select>
              </label>
              {security !== 'nopass' && (
                <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
                  {card && card.password ? 'New password (leave empty to keep it)' : 'Password'}
                  <span style={{ display: 'flex', gap: 6 }}>
                    <input type={showPw ? 'text' : 'password'} value={password} maxLength={63}
                           autoComplete="new-password" onChange={(e) => setPassword(e.target.value)}
                           style={{ ...field, flex: 1 }}/>
                    <Button icon={showPw ? 'eye-off' : 'eye'} title={showPw ? 'hide' : 'show'}
                            onClick={() => setShowPw((v) => !v)}>{showPw ? 'Hide' : 'Show'}</Button>
                  </span>
                </label>
              )}
              <label style={{ display: 'flex', gap: 8, alignItems: 'center', fontSize: 13 }}>
                <input type="checkbox" checked={hidden} onChange={(e) => setHidden(e.target.checked)}/>
                The network is hidden (it doesn't show in a phone's list)
              </label>
              <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                <Button variant="primary" icon="check" disabled={saving || !ssid.trim() || needsPassword}
                        onClick={save}>Save</Button>
                {card && <Button icon="trash-2" disabled={saving} onClick={() => setConfirmRemove(true)}>Remove</Button>}
              </div>
            </div>
          )}
        </div>
      </Card>
      {admin && card && (
        <Card title="Screens that show it"
              sub="Household browsers see the card on Home behind “Show the card”. A shared screen or a guest's browser shows it only if you choose it here, on that screen.">
          <div style={{ padding: 16, display: 'flex', flexDirection: 'column', gap: 10 }}>
            <div>
              {hereListed
                ? <Button icon="eye-off" onClick={() => stopShowing(here)}>Stop showing on this screen</Button>
                : <Button icon="monitor" onClick={showHere}>Show on this screen</Button>}
            </div>
            {screens.length > 0 ? screens.map((s) => (
              <div key={s.id} style={{ display: 'flex', gap: 10, alignItems: 'center', fontSize: 13 }}>
                <Icon name="monitor" size={14}/>
                <span style={{ flex: 1 }}>{s.label}{String(s.id) === String(here) ? ' (this screen)' : ''}</span>
                <button type="button" className="home-link" onClick={() => stopShowing(s.id)}>stop showing</button>
              </div>
            )) : <div style={{ fontSize: 12, color: 'var(--fg-muted)' }}>No screen is chosen.</div>}
          </div>
        </Card>
      )}
      <DeleteConfirmDialog open={confirmRemove} title="Remove the guest Wi-Fi?" busy={saving} confirmLabel="Remove"
                           onCancel={() => setConfirmRemove(false)} onConfirm={remove}>
        The card goes from Home and every screen showing it, and Domovoi forgets the password.
      </DeleteConfirmDialog>
      {toastNode}
    </div>
  );
};

/* ---- Home ------------------------------------------------------------ */

const GuestWifiHomeCard = ({ guest, shared }) => {
  const [fire, toastNode] = useToast();
  const screenKey = GWifiStore.get(GWIFI_SCREEN_KEY);
  const household = !guest && !shared;
  const [card, setCard] = React.useState(null);
  const [open, setOpen] = React.useState(!!screenKey);
  const hasPrinter = useGWifiPrinter(household && !!card);
  const [print, printing] = useGWifiPrint(fire);

  React.useEffect(() => {
    let alive = true;
    const read = screenKey
      ? apiGet('/api/guest-wifi/screen', { quiet: true, headers: { 'X-Guest-Wifi-Screen': screenKey } })
      : (household ? apiGet('/api/guest-wifi', { quiet: true }) : Promise.resolve(null));
    read.then((r) => { if (alive) setCard((r && r.card) || null); })
      .catch((e) => {
        if (!alive) return;
        // An admin stopped showing it here: forget the key.
        if (screenKey && e && e.status === 403) GWifiStore.drop(GWIFI_SCREEN_KEY);
        setCard(null);
      });
    return () => { alive = false; };
  }, [screenKey, household]);

  if (!card) return null;
  return (
    <div className="home-sec home-sec-wifi" data-testid="home-guest-wifi">
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: open ? 10 : 0 }}>
        <Icon name="wifi" size={16}/>
        <strong style={{ flex: 1 }}>Guest Wi-Fi</strong>
        {!screenKey && (
          <button type="button" className="home-link" onClick={() => setOpen((o) => !o)}>
            {open ? 'Hide the card' : 'Show the card'}</button>
        )}
      </div>
      {open && <GWifiCardView card={card} onPrint={household && hasPrinter ? print : null} printing={printing}/>}
      {toastNode}
    </div>
  );
};

window.GuestWifiHomeCard = GuestWifiHomeCard;
window.DomovoiSettingsSections = window.DomovoiSettingsSections || {};
window.DomovoiSettingsSections['guest-wifi'] = { Panel: GuestWifiPanel };
