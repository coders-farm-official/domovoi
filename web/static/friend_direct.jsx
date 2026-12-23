/* Friend Houses → Faster direct connections between friend houses (1.6.0, P1).
 *
 * "Fast transfer" for short: photos and files go straight between two
 * friend houses over the internet, encrypted, instead of through Tor. Tor
 * only coordinates. This card holds everything (TRANSPORT.md section 8):
 * turning it on (with the data-use warning and its accept step), each
 * friend's switch and the consent that the friend's house sees this
 * house's internet address, what each friend's house said about itself,
 * the connection settings (the port, UPnP, the port forward, the direct
 * punch, the STUN list, "Don't ask outside servers", the limits), the
 * instructions for a helper, and the Test button (alone and with a
 * friend). A Mac house says fast transfer isn't available yet, with no
 * controls (no misleading controls).
 *
 * Data (admin, security tier at both hops; web/backend/api/friend_houses.py
 * forwards to the core's /v1/admin/friend-houses/direct):
 *   GET  /api/friend-houses/direct                      · everything above
 *   PUT  /api/friend-houses/direct/settings             · {enabled, accept_data_use, port, upnp, forward,
 *                                                          punch, no_outside_lookups, stun | stun_reset,
 *                                                          monthly_cap_gb | clear_monthly_cap, limits}
 *   PUT  /api/friend-houses/direct/friends/{id}         · {enabled, consent}
 *   POST /api/friend-houses/direct/test                 · this house alone
 *   POST /api/friend-houses/direct/friends/{id}/test    · with a friend's house
 *
 * SECURITY: friends' names and every sentence render as plain text through
 * React's escaping. Addresses from a Test live only in this component's
 * memory: they are shown on the screen and go into the helper text only
 * when the person ticks "include my addresses". Never stored, never logged.
 *
 * Globals this file adds (one shared scope): FH_DIRECT_*, fhDirect*,
 * FhDirect*. No object rest (`{ a, ...rest }`): see printers.jsx.
 */

const FH_DIRECT_API = '/api/friend-houses/direct';
const FH_DIRECT_TITLE = 'Faster direct connections between friend houses';
const FH_DIRECT_SUB = 'Photos and files go straight to a friend’s house, encrypted, instead of through Tor.';
const FH_DIRECT_WARNING = 'Photos and files go straight between the two houses over your internet connection. '
  + 'If your internet plan has a monthly data cap, sending and receiving count toward it. Big shares can use a lot.';
const FH_DIRECT_RULE = 'At least one of the two houses needs UPnP or a port forward, unless the direct connection '
  + 'works without one. A port forward is never required.';
const fhDirectMuted = { fontSize: 12, color: 'var(--fg-muted)', lineHeight: 1.5 };
const fhDirectRow = { display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' };
const fhDirectStack = { display: 'flex', flexDirection: 'column', gap: 12 };
const fhDirectField = { padding: '6px 8px', borderRadius: 'var(--r-sm)', border: '1px solid var(--border)',
  background: 'var(--bg-elev)', color: 'var(--fg)', font: 'inherit', fontSize: 13 };
const fhDirectItem = { padding: '12px 0', borderTop: '1px solid var(--border-soft)', display: 'flex',
  flexDirection: 'column', gap: 8 };

// The helper starts after turning on, and a first start downloads it and
// builds its image: ask again every 3 s for a minute, then every 15 s for
// as long as the card is up. "Starting…" lasts about 10 minutes at most,
// unless the house says sooner that it failed.
const FH_DIRECT_POLL_MS = 3000;
const FH_DIRECT_POLL_FAST = 20;
const FH_DIRECT_POLL_SLOW_MS = 15000;
const FH_DIRECT_STARTING_POLLS = FH_DIRECT_POLL_FAST + 36;

const fhDirectErr = (e) => (typeof apiErrorText === 'function' ? apiErrorText(e, 0) : String((e && e.message) || e));

const fhDirectRouterText = (who, r) => {
  if (!r) return null;
  if (r.router === 'off') return `${who}: asking the router is off.`;
  if (!r.router || r.router === 'none' || r.router === 'unknown') return `${who}: no UPnP.`;
  const name = r.router === 'natpmp' ? 'NAT-PMP' : 'UPnP';
  return r.mapping_ok === false ? `${who}: ${name} found, but it didn’t open the port.` : `${who}: ${name} works.`;
};

const fhDirectPeerText = (f) => {
  if (f.needs_update) return 'Their Domovoi needs an update for fast transfer.';
  const p = f.peer;
  if (!p) return 'Their house hasn’t said yet whether it can do fast transfer.';
  if (p.not_available) return 'Fast transfer isn’t available on their house yet.';
  const parts = [];
  parts.push(p.on ? 'Fast transfer is on for this house.' : 'Fast transfer is off for this house.');
  if (!p.consent) parts.push(`They haven’t agreed to share their internet address yet.`);
  if (p.router === 'upnp' || p.router === 'igd2' || p.router === 'natpmp') {
    parts.push(p.mapping_works ? 'UPnP works there.' : 'UPnP found there, but the port didn’t open.');
  } else parts.push('No UPnP there.');
  if (p.forward) parts.push('They set up a port forward.');
  if (p.ipv6) parts.push('They have IPv6.');
  if (p.carrier_nat) parts.push('Their internet provider shares one address between many homes.');
  if (!p.helper_up) parts.push('The fast-transfer part of their Domovoi isn’t running.');
  return parts.join(' ');
};

const fhDirectHelperText = (data, test, withAddresses) => {
  const port = data.settings.port;
  const lines = [
    'Domovoi: faster direct connections between friend houses',
    '',
    `What it needs: UDP port ${port} forwarded to this computer, or UPnP turned on in the router.`,
    'Either one is enough at either of the two houses, and neither is required when the direct connection works.',
    'How to check: in Domovoi, Friend Houses, press "Test with" a friend whose house is online.',
    'If the internet provider shares one address between many homes (carrier NAT), a port forward on this router',
    'won’t help: set one up at the friend’s house instead.',
    'If there are two routers (the provider’s box and your own), forward the port on both, or put the provider’s box',
    'in bridge mode.',
  ];
  const a = test && test.addresses;
  if (withAddresses && a) {
    lines.push('');
    if (a.lan && a.lan.length) lines.push(`This computer on the home network: ${a.lan.join(', ')}`);
    if (a.router_external) lines.push(`The router says its outside address is: ${a.router_external}`);
    if (a.outside_saw) lines.push(`An outside server saw this house as: ${a.outside_saw}`);
    if (a.ipv6 && a.ipv6.length) lines.push(`IPv6: ${a.ipv6.join(', ')}`);
  }
  return lines.join('\n');
};

const fhDirectCopy = async (fire, text) => {
  try {
    await navigator.clipboard.writeText(text);
    fire('copied', { tone: 'ok' });
  } catch { fire('couldn’t copy: select the text and copy it instead', { tone: 'warn' }); }
};

/* ---- turning it on --------------------------------------------------- */

const FhDirectTurnOn = ({ data, fire, onChanged }) => {
  const [understood, setUnderstood] = React.useState(false);
  const [cap, setCap] = React.useState('');
  const [busy, setBusy] = React.useState(false);
  const turnOn = async () => {
    setBusy(true);
    try {
      const body = { accept_data_use: true, enabled: true };
      const n = parseInt(cap, 10);
      if (Number.isFinite(n) && n > 0) body.monthly_cap_gb = n;
      await apiPut(`${FH_DIRECT_API}/settings`, body);
      fire('Fast transfer is on', { tone: 'ok' });
      onChanged();
    } catch (e) { fire(fhDirectErr(e), { tone: 'warn' }); } finally { setBusy(false); }
  };
  return (
    <div style={fhDirectStack}>
      <div style={{ fontSize: 13, lineHeight: 1.5 }}>
        <strong>Turn on faster direct connections between friend houses?</strong>{' '}
        Photos and files then go straight between this house and a friend’s, encrypted, instead of slowly through
        Tor. Tor still sets each connection up, and nothing is sent until the other house says yes.
      </div>
      <div className="chat-note info" role="note">{FH_DIRECT_WARNING}</div>
      <label style={{ ...fhDirectRow, fontSize: 13 }}>
        <input type="checkbox" checked={understood} disabled={busy} onChange={(e) => setUnderstood(e.target.checked)}/>
        I understand
      </label>
      <label style={{ ...fhDirectRow, fontSize: 13 }}>
        Our monthly data cap, if there is one (optional):
        <input type="number" min="1" inputMode="numeric" value={cap} disabled={busy} style={{ ...fhDirectField, width: 90 }}
               onChange={(e) => setCap(e.target.value)}/> GB
      </label>
      <div>
        <Button variant="primary" icon="power" disabled={!understood || busy} onClick={turnOn}>
          {busy ? 'Turning on…' : 'Turn on'}
        </Button>
      </div>
    </div>
  );
};

/* ---- one friend ------------------------------------------------------ */

const FhDirectFriend = ({ f, fire, onChanged }) => {
  const [busy, setBusy] = React.useState(false);
  const [testing, setTesting] = React.useState(false);
  const [result, setResult] = React.useState(null);
  const put = async (body, said) => {
    setBusy(true);
    try {
      await apiPut(`${FH_DIRECT_API}/friends/${encodeURIComponent(f.id)}`, body);
      fire(said, { tone: 'ok' });
      onChanged();
    } catch (e) { fire(fhDirectErr(e), { tone: 'warn' }); } finally { setBusy(false); }
  };
  const test = async () => {
    setTesting(true);
    setResult(null);
    try {
      setResult(await apiPost(`${FH_DIRECT_API}/friends/${encodeURIComponent(f.id)}/test`, {}));
      onChanged();
    } catch (e) { setResult({ ok: false, text: fhDirectErr(e), steps: [] }); } finally { setTesting(false); }
  };
  const name = String(f.name || 'this friend');
  return (
    <div style={fhDirectItem}>
      <div style={fhDirectRow}>
        <strong style={{ fontSize: 13 }}>{name}</strong>
        {f.live && <Pill tone="live">connecting</Pill>}
      </div>
      <label style={{ ...fhDirectRow, fontSize: 13 }}>
        <input type="checkbox" checked={!!f.enabled} disabled={busy}
               onChange={(e) => put({ enabled: e.target.checked }, e.target.checked ? `fast transfer on with ${name}` : `fast transfer off with ${name}`)}/>
        Fast transfer with {name}
      </label>
      {f.enabled && (
        <div style={fhDirectStack}>
          <label style={{ ...fhDirectRow, fontSize: 13, alignItems: 'flex-start' }}>
            <input type="checkbox" checked={!!f.consent} disabled={busy} style={{ marginTop: 3 }}
                   onChange={(e) => put({ consent: e.target.checked }, e.target.checked ? 'agreed' : 'consent taken back')}/>
            <span>
              Let {name}’s house see this house’s internet address?
              <div style={fhDirectMuted}>
                Your internet address shows roughly where you are, and which internet provider you use. Only {name}’s
                house sees it, and only when you send or receive. Both houses must say yes before any address is sent.
              </div>
            </span>
          </label>
          <div style={fhDirectMuted}><strong>Their house:</strong> {fhDirectPeerText(f)}</div>
          {f.last && <div style={fhDirectMuted}><strong>Last time:</strong> {String(f.last.text || '')}</div>}
          {window.FhShareFriendRules && <window.FhShareFriendRules friendId={f.id} name={name} fire={fire}/>}
          <div style={fhDirectRow}>
            <Button icon="zap" disabled={testing || busy || !f.consent} onClick={test}>
              {testing ? 'Testing… this can take a few minutes' : `Test with ${name}`}
            </Button>
            {!f.consent && <span style={fhDirectMuted}>Agree above first.</span>}
          </div>
          {result && (
            <div className={`chat-note ${result.ok ? 'info' : 'warn'}`} role="status">
              <div>{String(result.text || (result.ok ? 'Connected.' : 'It didn’t work.'))}</div>
              {(result.steps || []).filter((s, i, all) => !result.ok || i < all.length - 1).map((s, i) => (
                <div key={i} style={fhDirectMuted}>{String(s.text || '')}</div>
              ))}
              {result.speed && (
                <div style={fhDirectMuted}>
                  {`4 MB each way in ${(result.speed.ms / 1000).toFixed(1)} s (about ${result.speed.mbit} Mbit/s).`}
                  {result.speed.rtt_ms != null && ` Round trip: ${Math.round(result.speed.rtt_ms)} ms.`}
                </div>
              )}
              {result.hint && <div style={fhDirectMuted}>{String(result.hint)}</div>}
              {!result.ok && <div style={fhDirectMuted}>{FH_DIRECT_RULE}</div>}
            </div>
          )}
        </div>
      )}
    </div>
  );
};

/* ---- connection settings -------------------------------------------- */

const FH_DIRECT_LIMITS = [
  ['friend_in_day_gb', 'Each friend can send this house, per day', 'GB'],
  ['house_in_day_gb', 'This house receives at most, per day', 'GB'],
  ['house_out_day_gb', 'This house sends at most, per day', 'GB'],
  ['file_gb', 'One file at most', 'GB'],
  ['share_gb', 'One share at most', 'GB'],
  ['share_items', 'Items in one share at most', ''],
];

const FhDirectSettings = ({ data, fire, onChanged }) => {
  const s = data.settings;
  const [busy, setBusy] = React.useState(false);
  const [port, setPort] = React.useState(String(s.port));
  const [stunNew, setStunNew] = React.useState('');
  const [limits, setLimits] = React.useState({});
  React.useEffect(() => { setPort(String(s.port)); }, [s.port]);
  const save = async (body, said) => {
    setBusy(true);
    try {
      await apiPut(`${FH_DIRECT_API}/settings`, body);
      fire(said, { tone: 'ok' });
      onChanged();
      return true;
    } catch (e) { fire(fhDirectErr(e), { tone: 'warn' }); return false; } finally { setBusy(false); }
  };
  const stunList = s.stun || [];
  const addStun = async () => {
    const raw = stunNew.trim();
    if (!raw) return;
    const m = raw.match(/^([^:\s]+)(?::(\d+))?$/);
    if (!m) { fire('A server is a name like stun.example.org, with an optional :port', { tone: 'warn' }); return; }
    const list = stunList.map((x) => ({ host: x.host, port: x.port })).concat([{ host: m[1], port: m[2] ? Number(m[2]) : 3478 }]);
    if (await save({ stun: list }, 'server added')) setStunNew('');
  };
  const removeStun = (i) => save({ stun: stunList.filter((_, k) => k !== i).map((x) => ({ host: x.host, port: x.port })) }, 'server removed');
  const portNum = parseInt(port, 10);
  return (
    <details>
      <summary style={{ cursor: 'pointer', fontSize: 13 }}><strong>Connection settings</strong></summary>
      <div style={{ ...fhDirectStack, paddingTop: 12 }}>
        <div style={fhDirectRow}>
          <label htmlFor="fh-direct-port" style={{ fontSize: 13 }}>UDP port</label>
          <input id="fh-direct-port" type="number" min="1024" max="65535" value={port} disabled={busy}
                 style={{ ...fhDirectField, width: 100 }} onChange={(e) => setPort(e.target.value)}/>
          {portNum !== s.port && Number.isFinite(portNum) && (
            <Button disabled={busy} onClick={() => save({ port: portNum }, 'port saved')}>Save</Button>
          )}
        </div>
        <div style={fhDirectMuted}>Domovoi tries these in order, and says plainly when one doesn’t work.</div>
        <label style={{ ...fhDirectRow, fontSize: 13 }}>
          <input type="checkbox" checked={!!s.upnp} disabled={busy}
                 onChange={(e) => save({ upnp: e.target.checked }, e.target.checked ? 'UPnP on' : 'UPnP off')}/>
          1. Ask the router to open the port (UPnP), only while a transfer or a test runs
        </label>
        <label style={{ ...fhDirectRow, fontSize: 13, alignItems: 'flex-start' }}>
          <input type="checkbox" checked={!!s.forward} disabled={busy} style={{ marginTop: 3 }}
                 onChange={(e) => save({ forward: e.target.checked }, e.target.checked ? 'port forward noted' : 'port forward off')}/>
          <span>
            2. I set up a port forward: UDP port {s.port} to this computer
            <div style={fhDirectMuted}>
              Not required, only more reliable. You can go without one, and come back to it only if direct connections
              stop working, which may be temporary.
              A port Domovoi opens itself (step 1) is set to close within an hour, even if Domovoi stops
              suddenly. It can stay that long if this computer’s address on your home network changes first.
              A forward you add yourself stays until you remove it in your router.
            </div>
          </span>
        </label>
        <label style={{ ...fhDirectRow, fontSize: 13 }}>
          <input type="checkbox" checked={!!s.punch} disabled={busy}
                 onChange={(e) => save({ punch: e.target.checked }, e.target.checked ? 'direct connection on' : 'direct connection off')}/>
          3. Connect directly without either, timed through Tor
        </label>
        <div style={fhDirectMuted}>
          4. When nothing works, Domovoi says why and waits. Photos and files never go through Tor instead.
        </div>

        <div style={{ ...fhDirectStack, gap: 6 }}>
          <strong style={{ fontSize: 13 }}>Servers that tell this house its internet address</strong>
          <div style={fhDirectMuted}>
            A few public servers run by open-source projects. Each check asks two of them at random. A server learns
            this house’s internet address and the time it asked. Nothing else.
          </div>
          {stunList.map((x, i) => (
            <div key={`${x.host}:${x.port}`} style={fhDirectRow}>
              <span style={{ fontSize: 13, fontFamily: 'var(--font-mono, monospace)' }}>{`${x.host}:${x.port}`}</span>
              <Button icon="x" disabled={busy || s.no_outside_lookups} onClick={() => removeStun(i)}>Remove</Button>
            </div>
          ))}
          <div style={fhDirectRow}>
            <input value={stunNew} placeholder="stun.example.org:3478" disabled={busy || s.no_outside_lookups}
                   maxLength={260} autoComplete="off" style={{ ...fhDirectField, flex: '1 1 200px' }}
                   onChange={(e) => setStunNew(e.target.value)}/>
            <Button disabled={busy || !stunNew.trim() || s.no_outside_lookups} onClick={addStun}>Add</Button>
            {!s.stun_is_builtin && (
              <Button disabled={busy} onClick={() => save({ stun_reset: true }, 'built-in list restored')}>Reset to the built-in list</Button>
            )}
          </div>
          <label style={{ ...fhDirectRow, fontSize: 13, alignItems: 'flex-start' }}>
            <input type="checkbox" checked={!!s.no_outside_lookups} disabled={busy} style={{ marginTop: 3 }}
                   onChange={(e) => save({ no_outside_lookups: e.target.checked }, e.target.checked ? 'outside servers won’t be asked' : 'outside servers may be asked')}/>
            <span>
              Don’t ask outside servers
              <div style={fhDirectMuted}>
                Then Domovoi uses only UPnP, a port forward, and a guess at this house’s address, which often doesn’t work.
              </div>
            </span>
          </label>
        </div>

        <div style={{ ...fhDirectStack, gap: 6 }}>
          <strong style={{ fontSize: 13 }}>Limits</strong>
          {FH_DIRECT_LIMITS.map(([key, label, unit]) => {
            const shown = limits[key] !== undefined ? limits[key] : String(s.limits[key]);
            const n = parseInt(shown, 10);
            return (
              <div key={key} style={fhDirectRow}>
                <label htmlFor={`fh-direct-${key}`} style={{ fontSize: 13, flex: '1 1 220px' }}>{label}</label>
                <input id={`fh-direct-${key}`} type="number" min="1" value={shown} disabled={busy}
                       style={{ ...fhDirectField, width: 90 }}
                       onChange={(e) => setLimits(Object.assign({}, limits, { [key]: e.target.value }))}/>
                <span style={fhDirectMuted}>{unit}</span>
                {Number.isFinite(n) && n !== s.limits[key] && (
                  <Button disabled={busy} onClick={async () => {
                    if (await save({ limits: { [key]: n } }, 'limit saved')) {
                      setLimits(Object.assign({}, limits, { [key]: undefined }));
                    }
                  }}>Save</Button>
                )}
              </div>
            );
          })}
          <div style={fhDirectMuted}>
            When a daily limit is reached, the share pauses and carries on the next day. An admin can change these.
          </div>
        </div>
        {window.FhShareHouseRules && <window.FhShareHouseRules fire={fire}/>}
      </div>
    </details>
  );
};

/* ---- this house: Test and the helper text --------------------------- */

const FhDirectHouse = ({ data, fire, onTest }) => {
  const [testing, setTesting] = React.useState(false);
  const [test, setTest] = React.useState(null);
  const [withAddresses, setWithAddresses] = React.useState(false);
  const run = async () => {
    setTesting(true);
    // The port this test is about: read before the wait.
    const port = data.settings.port;
    try {
      const got = await apiPost(`${FH_DIRECT_API}/test`, {});
      setTest(got);
      onTest(got && got.ok ? port : null);
    } catch (e) {
      setTest({ ok: false, checks: [{ id: 'error', ok: false, text: fhDirectErr(e) }] });
      onTest(null);
    } finally { setTesting(false); }
  };
  const helperText = fhDirectHelperText(data, test, withAddresses);
  const a = test && test.addresses;
  const routerLine = fhDirectRouterText('This house', data.this_house);
  return (
    <div style={fhDirectStack}>
      {routerLine && <div style={{ fontSize: 13 }}>{routerLine}</div>}
      <div style={fhDirectMuted}>{FH_DIRECT_RULE}</div>
      <div style={fhDirectRow}>
        <Button icon="activity" disabled={testing} onClick={run}>{testing ? 'Testing…' : 'Test this house'}</Button>
        <span style={fhDirectMuted}>Checks the helper, the port, the router and the outside servers.</span>
      </div>
      {test && (
        <div className="chat-note info" role="status">
          {(test.checks || []).map((c) => (
            <div key={c.id} style={{ fontSize: 13 }}>
              {c.ok === true ? '✓ ' : c.ok === false ? '✗ ' : '• '}{String(c.text || '')}
            </div>
          ))}
          {a && (
            <div style={{ ...fhDirectMuted, marginTop: 6 }}>
              Shown here only, never stored:
              {a.lan && a.lan.length > 0 && ` this computer ${a.lan.join(', ')};`}
              {a.router_external && ` the router’s outside address ${a.router_external};`}
              {a.outside_saw && ` an outside server saw ${a.outside_saw}.`}
            </div>
          )}
        </div>
      )}
      <details>
        <summary style={{ cursor: 'pointer', fontSize: 13 }}><strong>Instructions for a helper</strong></summary>
        <div style={{ ...fhDirectStack, paddingTop: 10 }}>
          <div style={fhDirectMuted}>For whoever helps you with your router. Copy it and send it to them.</div>
          <textarea readOnly value={helperText} rows={10} style={{ ...fhDirectField, fontFamily: 'var(--font-mono, monospace)', fontSize: 12 }}/>
          <div style={fhDirectRow}>
            <Button icon="copy" onClick={() => fhDirectCopy(fire, helperText)}>Copy for your helper</Button>
            {a && (
              <label style={{ ...fhDirectRow, fontSize: 13 }}>
                <input type="checkbox" checked={withAddresses} onChange={(e) => setWithAddresses(e.target.checked)}/>
                include my addresses
              </label>
            )}
          </div>
        </div>
      </details>
    </div>
  );
};

/* ---- the card --------------------------------------------------------- */

const FhDirectCard = ({ fire }) => {
  const [data, setData] = React.useState(null);
  const [error, setError] = React.useState(null);
  const [busy, setBusy] = React.useState(false);
  // The port of a passing "Test this house" still on the screen, until the
  // card itself has seen the helper running.
  const [passedPort, setPassedPort] = React.useState(null);
  const [polls, setPolls] = React.useState(0);
  // Only the newest answer counts: a slow older one must not bring back
  // "not running".
  const asked = React.useRef(0);
  const load = React.useCallback(async () => {
    asked.current += 1;
    const mine = asked.current;
    try {
      const got = await apiGet(FH_DIRECT_API, { quiet: true });
      if (mine !== asked.current) return;
      setData(got);
      setError(null);
      if (got && got.helper && got.helper.running) setPassedPort(null);
    } catch (e) { if (mine === asked.current) setError(e); }
  }, []);
  React.useEffect(() => { load(); }, [load]);
  const waiting = !!(data && data.available && !data.internet_off && data.settings.enabled
    && data.helper && !data.helper.running);
  const slow = polls >= FH_DIRECT_POLL_FAST;
  React.useEffect(() => { if (!waiting) setPolls(0); }, [waiting]);
  React.useEffect(() => {
    if (!waiting) return undefined;
    const timer = setInterval(() => {
      setPolls((n) => n + 1);
      load();
    }, slow ? FH_DIRECT_POLL_SLOW_MS : FH_DIRECT_POLL_MS);
    return () => clearInterval(timer);
  }, [waiting, slow, load]);
  const tested = (port) => { setPassedPort(port); load(); };
  if (error && !data) {
    return <Card title={FH_DIRECT_TITLE} sub={FH_DIRECT_SUB}><div style={{ padding: '12px 16px', ...fhDirectMuted }}>couldn’t load: {fhDirectErr(error)}</div></Card>;
  }
  if (!data) return null;
  if (!data.available) {
    return (
      <Card title={FH_DIRECT_TITLE} sub={FH_DIRECT_SUB}>
        <div style={{ padding: '12px 16px', fontSize: 13 }}>{String(data.unavailable || 'Fast transfer isn’t available here.')}</div>
      </Card>
    );
  }
  const s = data.settings;
  const turnOff = async () => {
    setBusy(true);
    try {
      await apiPut(`${FH_DIRECT_API}/settings`, { enabled: false });
      fire('Fast transfer is off', { tone: 'ok' });
      setPassedPort(null);
      load();
    } catch (e) { fire(fhDirectErr(e), { tone: 'warn' }); } finally { setBusy(false); }
  };
  // What to say about the helper, if anything. Nothing while a passing test
  // is on the screen, or when the internet setting (said above) stops it.
  let helperNote = null;
  const h = data.helper;
  if (h && (!h.running || h.problem === 'port_busy') && passedPort !== s.port && !data.internet_off) {
    // No problem named yet: the house is still starting or building it.
    const starting = !h.running && !h.problem && polls < FH_DIRECT_STARTING_POLLS;
    helperNote = (
      <div className={`chat-note ${starting ? 'info' : 'warn'}`} role="note">
        {starting
          ? 'Starting…'
          : h.problem === 'port_busy'
            ? `UDP port ${s.port} is in use by another program. Pick another port in the connection settings.`
            : h.problem === 'not_installed'
              ? 'Fast transfer isn’t available yet: this house doesn’t have the helper. Domovoi downloads it from its release, and tries again later if that fails.'
              : 'The fast-transfer part of Domovoi isn’t running. Domovoi keeps trying.'}
      </div>
    );
  }
  return (
    <Card title={FH_DIRECT_TITLE} sub={FH_DIRECT_SUB}
          action={s.enabled ? <Button icon="power" disabled={busy} onClick={turnOff}>{busy ? 'Turning off…' : 'Turn off'}</Button> : null}>
      <div style={{ ...fhDirectStack, padding: '12px 16px' }}>
        {data.internet_off && (
          <div className="chat-note info" role="note">This house’s internet setting doesn’t allow it.</div>
        )}
        {!s.enabled ? (
          <FhDirectTurnOn data={data} fire={fire} onChanged={load}/>
        ) : (
          <React.Fragment>
            {helperNote}
            <FhDirectHouse data={data} fire={fire} onTest={tested}/>
            <div>
              <strong style={{ fontSize: 13 }}>Friends</strong>
              {(data.friends || []).length === 0 && <div style={fhDirectMuted}>No friend houses yet.</div>}
              {(data.friends || []).map((f) => <FhDirectFriend key={f.id} f={f} fire={fire} onChanged={load}/>)}
            </div>
            <FhDirectSettings data={data} fire={fire} onChanged={load}/>
          </React.Fragment>
        )}
      </div>
    </Card>
  );
};
