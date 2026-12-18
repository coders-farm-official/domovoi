/* Calls (1.6.0, phase C1) — the dashboard's three pieces.
 *
 * "Domovoi, call Mom" rings every phone Mom claimed that is connected to
 * the house right now (the core's domovoi/calls.py; the rules in
 * domovoi/calls_store.py). Ringing itself happens in the phone apps. Here:
 *
 *   * PersonCalls — Settings → Household → People → a person: whether rooms
 *     can ring them. The person's own phone or browser sets "Rooms can ring
 *     me" and "Don't ring me"; an admin can turn ringing off for anyone.
 *     The person's own calls are listed too (each person sees their own).
 *   * RoomCallsSettings — a room's Settings tab: "Ask first for calls from
 *     away and in quiet hours", off by default (admins change it).
 *   * RoomCallHistory — a room's Overview, under drop in: that room's
 *     recent calls (an admin sees every call; anyone else only their own).
 *
 * Endpoints (web/backend/api/calls.py): GET/PUT /api/calls/me,
 * GET /api/calls/people, PUT /api/calls/people/{id},
 * GET/PUT /api/calls/rooms/{room}, GET /api/calls/history.
 */

const callsIsAdmin = () => {
  try { return !!(Auth.isLoggedIn && Auth.isLoggedIn()); } catch { return false; }
};

const callsDeviceOwner = () => {
  try { return DeviceIdentity.owner ? DeviceIdentity.owner() : null; } catch { return null; }
};

/* How a call ended, in words (domovoi/calls_store.py OUTCOMES). A decline
 * and a ring nobody answered read the same, as the room says them. */
const CALLS_OUTCOME_WORDS = {
  ended: 'ended',
  timed_out: 'ended after a quiet spell',
  failed: 'dropped',
  no_answer: 'no answer',
  busy: 'on another call',
  unreachable: 'phone not connected',
  not_rung: 'asked not to be rung',
  no_confirmed_phone: 'no confirmed phone for this room',
  cancelled: 'stopped before an answer',
  not_connected: 'answered, but the call didn’t open',
  declined: 'declined',
  caller_cancelled: 'the caller hung up before an answer',
  calls_off: 'calls were switched off before an answer',
  active: 'live now',
  ringing: 'ringing',
};

const callsEnd = (c) => (c.from && c.from.kind === 'room' ? (c.from.name || c.from.room_id || 'a room') : null);

/* One call, as a line: "Kitchen called Mom · answered on Mom's phone · 2 min". */
const callsLine = (c) => {
  const from = c.from || {};
  const to = c.to || {};
  const who = from.kind === 'phone'
    ? `${from.name || 'A phone'}${from.device_name ? ` (${from.device_name})` : ''}`
    : (callsEnd(c) || 'a room');
  const whom = to.kind === 'person' ? (to.name || 'someone')
    : to.kind === 'phone' ? 'a phone'
    : (to.name || to.room_id || 'a room');
  const parts = [`${who} called ${whom}`];
  if (c.answered_by && c.answered_by.device_name) parts.push(`answered on ${c.answered_by.device_name}`);
  const outcome = c.live ? (c.status === 'ringing' ? 'ringing' : 'live now') : (CALLS_OUTCOME_WORDS[c.outcome] || c.outcome);
  if (outcome) parts.push(outcome);
  if (!c.live && c.duration_sec > 0) {
    const m = Math.floor(c.duration_sec / 60);
    const sec = c.duration_sec % 60;
    parts.push(m ? `${m} min${sec ? ` ${sec} s` : ''}` : `${sec} s`);
  }
  return parts.join(' · ');
};

const CallsList = ({ calls, empty }) => {
  if (!calls || calls.length === 0) {
    return <div className="mono" style={{ fontSize: 11, color: 'var(--fg-faint)' }}>{empty}</div>;
  }
  return (
    <ul className="calls-list" style={{ listStyle: 'none', margin: 0, padding: 0, display: 'flex', flexDirection: 'column', gap: 4 }}>
      {calls.map((c) => (
        <li key={c.id} style={{ fontSize: 12, display: 'flex', gap: 8, alignItems: 'baseline' }}>
          <span className="mono" style={{ color: 'var(--fg-muted)', minWidth: 70 }}>{relTime(c.started_at)}</span>
          <span>{callsLine(c)}</span>
        </li>
      ))}
    </ul>
  );
};

const CALLS_DND_CHOICES = [
  { value: 'off', label: 'Off' },
  { value: 'hour', label: 'For an hour' },
  { value: 'morning', label: 'Until morning' },
  { value: 'until_off', label: 'Until I turn it back on' },
];

const CALLS_WHY_NOT = {
  no_device_key: 'hasn’t finished registering with the house',
  shared_screen: 'is a shared screen',
  calls_not_set_up: 'hasn’t turned calls on in the app',
};

const PersonCalls = ({ person, fire }) => {
  const admin = callsIsAdmin();
  const owner = callsDeviceOwner();
  const mine = !!owner && !!person && owner.id === person.id;
  const { data: everyone, refresh: refreshAll } = useApiObject(admin ? '/api/calls/people' : null, { quiet: true, refetchOnAuth: true });
  const { data: me, refresh: refreshMe } = useApiObject(mine ? '/api/calls/me' : null, { quiet: true });
  const { data: hist } = useApiObject(mine ? '/api/calls/history?limit=10' : null, { quiet: true });
  const [busy, setBusy] = React.useState(false);
  if (!person) return null;
  const row = (everyone && (everyone.people || []).find((p) => p.person_id === person.id)) || null;
  const doc = (mine && me && me.person_id === person.id) ? me : row;
  if (!doc) return null;

  const saveMine = async (body) => {
    setBusy(true);
    try {
      await apiPut('/api/calls/me', body);
      if (fire) fire('saved', { tone: 'ok' });
      refreshMe && refreshMe();
      refreshAll && refreshAll();
    } catch (e) {
      reportMutationFailure(fire, 'change calls', e);
    } finally { setBusy(false); }
  };
  const saveAdmin = async (off) => {
    setBusy(true);
    try {
      await apiPut(`/api/calls/people/${person.id}`, { ringing_off: off });
      if (fire) fire(off ? `rooms can’t ring ${person.name} now` : `rooms can ring ${person.name} again`, { tone: 'ok' });
      refreshAll && refreshAll();
      refreshMe && refreshMe();
    } catch (e) {
      reportMutationFailure(fire, 'change calls', e);
    } finally { setBusy(false); }
  };

  const dndNow = doc.do_not_ring
    ? (doc.do_not_ring_until_turned_off ? 'until turned back on'
      : doc.do_not_ring_until ? `until ${new Date(doc.do_not_ring_until).toLocaleString()}` : 'on')
    : null;
  let status;
  if (doc.ringing_off_by_admin) status = `An admin has turned ringing off for ${person.name}.`;
  else if (!doc.rooms_can_ring) status = `${person.name} has turned “Rooms can ring me” off.`;
  else if (dndNow) status = `${person.name} has asked not to be rung, ${dndNow}.`;
  else status = `A room can ring ${person.name}’s phones: “Domovoi, call ${person.name}”.`;

  return (
    <div style={{ padding: 16, borderBottom: '1px solid var(--border-soft)' }} data-settings-mark="calls">
      <div className="label" style={{ marginBottom: 6 }}>calls</div>
      <div style={{ fontSize: 13, display: 'flex', flexDirection: 'column', gap: 8 }}>
        <div>{status}</div>
        {mine && me && (
          <>
            <label style={{ display: 'flex', alignItems: 'center', gap: 8, cursor: busy ? 'default' : 'pointer' }}>
              <input type="checkbox" checked={!!me.rooms_can_ring} disabled={busy}
                     onChange={(e) => saveMine({ rooms_can_ring: e.target.checked })}/>
              Rooms can ring me
            </label>
            <label style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
              Don’t ring me
              <select aria-label="don’t ring me" disabled={busy}
                      value={me.do_not_ring ? (me.do_not_ring_until_turned_off ? 'until_off' : 'now') : 'off'}
                      onChange={(e) => { if (e.target.value !== 'now') saveMine({ do_not_ring: e.target.value }); }}
                      style={{ font: 'inherit', fontSize: 13, padding: '2px 6px', borderRadius: 'var(--r-sm)',
                               border: '1px solid var(--border)', background: 'var(--card)', color: 'var(--fg)' }}>
                {me.do_not_ring && !me.do_not_ring_until_turned_off && <option value="now" disabled>On, {dndNow}</option>}
                {CALLS_DND_CHOICES.map((c) => <option key={c.value} value={c.value}>{c.label}</option>)}
              </select>
            </label>
            <div>
              <div className="mono" style={{ fontSize: 11, color: 'var(--fg-muted)', marginBottom: 2 }}>phones that ring for you</div>
              {(me.phones || []).length === 0
                ? <div className="mono" style={{ fontSize: 11, color: 'var(--fg-faint)' }}>no phone is yours yet</div>
                : (me.phones || []).map((p) => (
                  <div key={p.device_id} style={{ fontSize: 12 }}>
                    {p.name || 'a phone'}{p.can_ring ? '' : ` · can’t ring: ${CALLS_WHY_NOT[p.why_not] || p.why_not}`}
                  </div>
                ))}
            </div>
          </>
        )}
        {admin && row && (
          <label style={{ display: 'flex', alignItems: 'center', gap: 8, cursor: busy ? 'default' : 'pointer' }}>
            <input type="checkbox" checked={!row.ringing_off_by_admin} disabled={busy}
                   onChange={(e) => saveAdmin(!e.target.checked)}/>
            Rooms may ring {person.name} (admin)
          </label>
        )}
        {admin && row && (
          <div className="mono" style={{ fontSize: 11, color: 'var(--fg-muted)' }}>
            {row.phones_that_can_ring === 1 ? '1 phone can ring' : `${row.phones_that_can_ring} phones can ring`}
          </div>
        )}
        {mine && hist && (
          <div>
            <div className="mono" style={{ fontSize: 11, color: 'var(--fg-muted)', marginBottom: 2 }}>your recent calls</div>
            <CallsList calls={hist.calls} empty="no calls yet"/>
          </div>
        )}
        <div className="mono" style={{ fontSize: 11, color: 'var(--fg-faint)' }}>
          A phone rings only while it’s connected to the house. Calls are never recorded.
        </div>
      </div>
    </div>
  );
};

const RoomCallsSettings = ({ room, admin, fire }) => {
  const path = `/api/calls/rooms/${encodeURIComponent(room)}`;
  const { data, error, refresh } = useApiObject(path, { quiet: true });
  const [busy, setBusy] = React.useState(false);
  const save = async (on) => {
    setBusy(true);
    try {
      await apiPut(path, { ask_first: on });
      if (fire) fire(on ? `${room} asks first in its quiet hours now` : `${room} doesn’t ask first now`);
      refresh && refresh();
    } catch (e) {
      reportMutationFailure(fire, 'change calls', e);
    } finally { setBusy(false); }
  };
  return (
    <div className="room-calls-settings" style={{ padding: '12px 16px', borderBottom: '1px solid var(--border-soft)' }}>
      <div style={{ fontSize: 11, textTransform: 'uppercase', letterSpacing: '0.04em', color: 'var(--fg-muted)', fontWeight: 600, marginBottom: 6 }}>calls</div>
      {error && !data && <div style={{ fontSize: 12, color: 'var(--fg-muted)', marginBottom: 6 }}>couldn’t read this setting: {error}</div>}
      <label style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 13, cursor: admin && !busy ? 'pointer' : 'default' }}>
        <input type="checkbox" checked={!!(data && data.ask_first)} disabled={!admin || busy || !data}
               onChange={(e) => save(e.target.checked)}/>
        Ask first for calls from away and in quiet hours
      </label>
      <div className="mono" style={{ fontSize: 11, color: 'var(--fg-faint)', marginTop: 6 }}>
        On: during this room’s quiet hours, a call into it rings first and someone here says yes. Off: a call opens the way drop-in is set to.
        Every call lights the room and chimes.{admin ? '' : ' An admin can change this.'}
      </div>
    </div>
  );
};

const RoomCallHistory = ({ room }) => {
  const { data } = useApiObject(room ? `/api/calls/history?room=${encodeURIComponent(room)}&limit=10` : null,
                                { quiet: true, eventTypes: ['satellites.dropins.changed'] });
  if (!data) return null;
  return (
    <div className="room-call-history" style={{ marginTop: 10 }}>
      <div className="label" style={{ marginBottom: 4 }}>{data.scope === 'all' ? 'recent calls' : 'your recent calls here'}</div>
      <CallsList calls={data.calls} empty="no calls yet"/>
    </div>
  );
};

window.PersonCalls = PersonCalls;
window.RoomCallsSettings = RoomCallsSettings;
window.RoomCallHistory = RoomCallHistory;
