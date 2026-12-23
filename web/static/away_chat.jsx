/* Settings → System → Chat from away (1.5.0).
 *
 * Household members' phones can chat with this house's own assistant when
 * they're away from home, through a private Tor connection of the house's
 * own (no company server). A phone sets it up on the home network, from
 * the app; here an admin sees which phones have it, removes one, and turns
 * it on or off for the whole house (on by default). It needs the internet
 * setting to allow it: under "never" it is off, and the page says so.
 *
 * Data:
 *   GET    /api/away/phones                  · { on, house, phones: [{ device_id, name, platform, enrolled_at, last_enrolled_at, current, pq: 'protected' | 'needs_update' | null }],
 *                                               log: [{ at, device_id, name, kind: 'enrolled' | 'set_up_again' }] (newest first) }
 *   PUT    /api/away/setting                 · { on }            (admin)
 *   DELETE /api/away/phones/{device_id}      ·                   (admin)
 *   GET    /api/away/calls                   · { on, reason, detail, helper } (admin)
 */

const AWAY_HOUSE_WORDS = {
  on: 'on',
  away_off: 'off for the house',
  internet_off: 'off: the internet setting is “never”',
};

// Under a phone's name; the words are domovoi/friend_houses/pq_labels.py's
// (a test keeps them equal). Nothing for a phone with no pq.
const AWAY_PHONE_PQ_LINES = {
  protected: 'Chat from away is future-proof on this phone.',
  needs_update: 'This phone needs an app update for future-proof protection.',
};

// "21:31" today, "3 Dec, 21:31" on another day.
const awayWhen = (iso) => {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  const time = d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  if (d.toDateString() === new Date().toDateString()) return time;
  return `${d.toLocaleDateString([], { day: 'numeric', month: 'short' })}, ${time}`;
};

const awayLogLine = (l) => (l.kind === 'set_up_again'
  ? `Away chat was set up again for ${l.name}, ${awayWhen(l.at)}`
  : `Away chat was turned on for ${l.name}, ${awayWhen(l.at)}`);

// Whether calls from away work, and if not, the one thing in the way (the
// core's sentence). Shown whether or not any phone has set up away chat.
const AWAY_CALLS_PASSING = ['not_installed', 'helper_down', 'unknown'];

const AwayCallsCard = ({ chatOn }) => {
  const { data, error, refresh } = useApiObject('/api/away/calls', { quiet: true, refetchOnAuth: true });
  // Chat from away was just switched: the answer changes with it.
  React.useEffect(() => { refresh && refresh(); }, [chatOn]);
  // The fast-transfer part takes a while to start: look again until it has.
  const starting = !!data && AWAY_CALLS_PASSING.includes(data.reason);
  React.useEffect(() => {
    if (!starting) return undefined;
    const t = setInterval(() => { refresh && refresh(); }, 5000);
    return () => clearInterval(t);
  }, [starting]);
  const helper = (data && data.helper) || {};
  return (
    <Card title="Calls from away" sub="Calling a room, and being rung by one, while away from home.">
      <div data-away-calls={data ? (data.on ? 'on' : data.reason) : ''}
           style={{ padding: '12px 16px', display: 'flex', flexDirection: 'column', gap: 6 }}>
        {!data ? (
          <div style={{ fontSize: 13, color: 'var(--fg-muted)' }}>
            {error ? 'Domovoi couldn’t check whether calls from away are on.' : 'loading…'}
          </div>
        ) : (
          <>
            <div style={{ fontSize: 13 }}>{data.detail}</div>
            <div style={{ fontSize: 12, color: 'var(--fg-muted)' }}>
              The part that carries call sound: {helper.running ? (helper.call_audio ? 'ready' : 'running, but it can’t carry sound') : 'not running'}.
            </div>
          </>
        )}
      </div>
    </Card>
  );
};

const AwayChatPanel = () => {
  const admin = useAdminSignedIn();
  const [fire, toastNode] = useToast();
  const { data, refresh } = useApiObject('/api/away/phones', { quiet: true, refetchOnAuth: true });
  const [busy, setBusy] = React.useState(false);

  const setOn = async (on) => {
    setBusy(true);
    try {
      await apiPut('/api/away/setting', { on });
      fire(on ? 'chat from away: on' : 'chat from away: off', { tone: 'ok' });
      refresh();
    } catch (e) {
      fire(`not saved: ${(e && e.message) || 'the server said no'}`, { tone: 'warn' });
    } finally { setBusy(false); }
  };

  const remove = async (p) => {
    if (!await askConfirm(`Remove chat from away for ${p.name}? It can set it up again at home.`, { confirmLabel: 'Remove' })) return;
    setBusy(true);
    try {
      await apiDelete(`/api/away/phones/${encodeURIComponent(p.device_id)}`);
      fire(`removed: ${p.name}`, { tone: 'ok' });
      refresh();
    } catch (e) {
      fire(`not removed: ${(e && e.message) || 'the server said no'}`, { tone: 'warn' });
    } finally { setBusy(false); }
  };

  if (!admin) {
    return (
      <Card title="Chat from away" sub="Phones chatting with this house when they're away from home.">
        <div style={{ padding: '12px 16px', fontSize: 13, color: 'var(--fg-muted)' }}>
          An admin can see and change this.
        </div>
      </Card>
    );
  }
  if (!data) return <div style={{ fontSize: 13, color: 'var(--fg-muted)' }}>loading…</div>;
  const phones = data.phones || [];
  const log = data.log || [];
  return (
    <div className="away-chat" style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      {toastNode}
      <Card title="Chat from away"
            sub="Household members' phones can chat with Domovoi when they're away from home, over a private connection of this house's own. No company server is involved.">
        <div data-settings-mark="away-chat" style={{ padding: '12px 16px', display: 'flex', flexDirection: 'column', gap: 10 }}>
          <label style={{ display: 'flex', alignItems: 'center', gap: 10, fontSize: 13 }}>
            <input type="checkbox" role="switch" checked={!!data.on} aria-checked={!!data.on}
                   disabled={busy} aria-label="chat from away for this house"
                   onChange={(e) => setOn(!!e.target.checked)}/>
            <span>Chat from away</span>
            <Pill tone={data.house === 'on' ? 'ok' : 'idle'}>{AWAY_HOUSE_WORDS[data.house] || data.house}</Pill>
          </label>
          {data.house === 'internet_off' && (
            <div className="chat-note info" role="note">
              The internet setting (Settings → Privacy → Internet) is “never”, so phones can’t reach the house from away.
            </div>
          )}
          <div style={{ fontSize: 12, color: 'var(--fg-muted)' }}>
            A phone sets it up from the Domovoi app, on the home network. Turning it off here stops every phone at its next connection; their setup is kept for when it’s back on.
          </div>
        </div>
      </Card>
      <AwayCallsCard chatOn={!!data.on}/>
      <Card title="Phones" sub="The phones that set up chat from away.">
        {phones.length === 0 ? (
          <div style={{ padding: '12px 16px', fontSize: 13, color: 'var(--fg-muted)' }}>No phones yet.</div>
        ) : (
          <div role="list">
            {phones.map((p) => (
              <div role="listitem" key={p.device_id}
                   style={{ display: 'flex', alignItems: 'center', gap: 12, padding: '10px 16px',
                            borderTop: '1px solid var(--border)' }}>
                <div style={{ flex: 1, minWidth: 0 }}>
                  <div style={{ fontSize: 13, fontWeight: 500, overflow: 'hidden', textOverflow: 'ellipsis' }}>{p.name}</div>
                  <div style={{ fontSize: 12, color: 'var(--fg-muted)' }}>
                    {p.platform || 'phone'} · set up {new Date(p.enrolled_at).toLocaleDateString()}
                    {p.last_enrolled_at && p.last_enrolled_at !== p.enrolled_at
                      && ` · last set up ${awayWhen(p.last_enrolled_at)}`}
                    {!p.current && ' · not active: this device was registered again or is a shared screen'}
                  </div>
                  {AWAY_PHONE_PQ_LINES[p.pq] && (
                    <div data-away-pq={p.pq} style={{ fontSize: 12, color: 'var(--fg-muted)' }}>{AWAY_PHONE_PQ_LINES[p.pq]}</div>
                  )}
                </div>
                <Button variant="secondary" disabled={busy} onClick={() => remove(p)}>Remove</Button>
              </div>
            ))}
          </div>
        )}
      </Card>
      {log.length > 0 && (
        <Card title="Recent setups" sub="Each time a phone turned chat from away on, or set it up again with new keys. If you don't recognise one, remove that phone above.">
          <div role="list" data-away-log="">
            {log.map((l, i) => (
              <div role="listitem" key={`${l.at}-${i}`}
                   style={{ padding: '8px 16px', fontSize: 13, borderTop: '1px solid var(--border)' }}>
                {awayLogLine(l)}
              </div>
            ))}
          </div>
        </Card>
      )}
    </div>
  );
};

window.DomovoiSettingsSections = window.DomovoiSettingsSections || {};
window.DomovoiSettingsSections['away-chat'] = { Panel: AwayChatPanel };
