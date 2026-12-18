/* Routines page (1.6.0) — several things at once, from one phrase, a
 * button or a schedule (domovoi/routines/, web/backend/api/routines.py).
 *
 * Data sources:
 *   * GET    /api/routines              — the routines, the steps and
 *                                         conditions on offer, the example
 *   * POST   /api/routines              — make one (admin)
 *   * GET    /api/routines/{id}         — one, with its run log
 *   * PUT    /api/routines/{id}         — change one (admin)
 *   * DELETE /api/routines/{id}         — delete one (admin, asks first)
 *   * POST   /api/routines/{id}/run     — "Run now" (household)
 *   * GET    /api/rooms                 — the rooms a step can name
 *
 * Who does what: anyone in the household sees the routines and runs them;
 * an admin makes, changes and deletes them (the server decides on every
 * request; the edit controls only show for a signed-in admin).
 * No routine ships: the empty page explains one and offers the example to
 * start from, which is saved only when the admin saves it.
 * Every top-level name starts with `routines`/`Routines` (one shared
 * script scope: domovoi/tests/test_web_script_scope.py). */

const ROUTINES_WEEKDAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
const ROUTINES_RESULT = {
  ok: { tone: 'ok', label: 'worked' },
  partial: { tone: 'warn', label: 'partly worked' },
  failed: { tone: 'err', label: "didn't work" },
  skipped: { tone: 'idle', label: 'skipped' },
  missed: { tone: 'idle', label: 'missed' },
};
const ROUTINES_TRIGGER = { voice: 'by voice', typed: 'from chat', button: 'with Run now', schedule: 'on schedule' };

const routinesWhen = (iso) => {
  if (!iso) return '';
  try {
    return new Date(iso).toLocaleString(undefined, { weekday: 'short', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
  } catch { return iso; }
};

const routinesClone = (x) => JSON.parse(JSON.stringify(x));

const routinesBlankStep = (spec) => {
  const args = {};
  (spec.fields || []).forEach((f) => { if (f.default !== null && f.default !== undefined) args[f.name] = f.default; });
  return { type: spec.type, room: 'here', args, when: [], stop_on_fail: false };
};

const routinesBlankCondition = (kind) => {
  if (kind === 'time_between') return { kind, start: '20:00', end: '23:00' };
  if (kind === 'days') return { kind, days: [0, 1, 2, 3, 4] };
  if (kind === 'music_playing' || kind === 'music_not_playing') return { kind, room: 'here' };
  return { kind, hours: 2 };
};

/* ---- Small form pieces ------------------------------------------- */
const RoutinesRoomSelect = ({ value, rooms, allowAll, allowHere = true, onChange, label }) => (
  <select className="inp" aria-label={label || 'room'} value={value || 'here'} onChange={(e) => onChange(e.target.value)}>
    {allowHere && <option value="here">the room I'm in</option>}
    {allowAll && <option value="all">every room</option>}
    {rooms.map((r) => <option key={r.room_id} value={r.room_id}>{r.name || r.room_id}</option>)}
  </select>
);

const RoutinesDays = ({ days, onChange, monthly }) => {
  const toggle = (d) => onChange(days.includes(d) ? days.filter((x) => x !== d) : days.concat([d]).sort((a, b) => a - b));
  if (!monthly) {
    return (
      <div className="routines-days" role="group" aria-label="days">
        {ROUTINES_WEEKDAYS.map((w, i) => (
          <label key={w} className="routines-day"><input type="checkbox" checked={days.includes(i)} onChange={() => toggle(i)}/>{w}</label>
        ))}
      </div>
    );
  }
  const nums = [];
  for (let d = 1; d <= 31; d += 1) nums.push(d);
  return (
    <div className="routines-days" role="group" aria-label="days of the month">
      {nums.map((d) => (
        <label key={d} className="routines-day"><input type="checkbox" checked={days.includes(d)} onChange={() => toggle(d)}/>{d}</label>
      ))}
      <label className="routines-day"><input type="checkbox" checked={days.includes(-1)} onChange={() => toggle(-1)}/>last day</label>
      <div className="routines-hint">A month without the day you pick (the 31st in April) is skipped. Pick “last day” for the end of every month.</div>
    </div>
  );
};

const RoutinesCondition = ({ cond, kinds, rooms, onChange, onRemove }) => {
  const set = (patch) => onChange(Object.assign({}, cond, patch));
  return (
    <div className="routines-row">
      <select className="inp" aria-label="condition" value={cond.kind}
              onChange={(e) => onChange(routinesBlankCondition(e.target.value))}>
        {kinds.map((k) => <option key={k.kind} value={k.kind}>{k.label}</option>)}
      </select>
      {cond.kind === 'time_between' && <>
        <input className="inp" type="time" aria-label="from" value={cond.start} onChange={(e) => set({ start: e.target.value })}/>
        <span>to</span>
        <input className="inp" type="time" aria-label="until" value={cond.end} onChange={(e) => set({ end: e.target.value })}/>
      </>}
      {cond.kind === 'days' && <RoutinesDays days={cond.days || []} onChange={(days) => set({ days })}/>}
      {(cond.kind === 'music_playing' || cond.kind === 'music_not_playing') && (
        <RoutinesRoomSelect value={cond.room} rooms={rooms} onChange={(room) => set({ room })}/>
      )}
      {(cond.kind === 'talked_recently' || cond.kind === 'quiet_recently') && <>
        <span>in the last</span>
        <input className="inp routines-num" type="number" min={1} max={48} aria-label="hours" value={cond.hours}
               onChange={(e) => set({ hours: Number(e.target.value) })}/>
        <span>hours</span>
      </>}
      <IconButton name="x" aria-label="remove condition" title="remove" onClick={onRemove}/>
    </div>
  );
};

const RoutinesStep = ({ step, n, count, specs, kinds, rooms, onChange, onMove, onRemove }) => {
  const spec = specs.find((s) => s.type === step.type);
  const set = (patch) => onChange(Object.assign({}, step, patch));
  const setArg = (name, value) => set({ args: Object.assign({}, step.args, { [name]: value }) });
  return (
    <li className="routines-step">
      <div className="routines-row">
        <span className="routines-n">{n}.</span>
        <select className="inp" aria-label={`step ${n}`} value={step.type}
                onChange={(e) => onChange(routinesBlankStep(specs.find((s) => s.type === e.target.value)))}>
          {!spec && <option value={step.type}>{step.type} (its plugin is off)</option>}
          {specs.map((s) => <option key={s.type} value={s.type}>{s.label}</option>)}
        </select>
        {spec && spec.uses_room && (
          <RoutinesRoomSelect value={step.room} rooms={rooms} allowAll={spec.allows_all} label={`room for step ${n}`}
                              onChange={(room) => set({ room })}/>
        )}
        <IconButton name="arrow-up" aria-label={`move step ${n} up`} disabled={n === 1} onClick={() => onMove(-1)}/>
        <IconButton name="arrow-down" aria-label={`move step ${n} down`} disabled={n === count} onClick={() => onMove(1)}/>
        <IconButton name="trash-2" aria-label={`remove step ${n}`} onClick={onRemove}/>
      </div>
      {spec && spec.hint && <div className="routines-hint">{spec.hint}</div>}
      {spec && (spec.fields || []).map((f) => (
        <label key={f.name} className="routines-field">
          <span>{f.label}</span>
          {f.kind === 'bool'
            ? <input type="checkbox" checked={!!step.args[f.name]} onChange={(e) => setArg(f.name, e.target.checked)}/>
            : f.kind === 'number'
              ? <input className="inp routines-num" type="number" min={f.min} max={f.max} value={step.args[f.name] === undefined || step.args[f.name] === null ? '' : step.args[f.name]}
                       onChange={(e) => setArg(f.name, e.target.value === '' ? '' : Number(e.target.value))}/>
              : <input className="inp" value={step.args[f.name] || ''} maxLength={f.max || 300} placeholder={f.placeholder}
                       onChange={(e) => setArg(f.name, e.target.value)}/>}
        </label>
      ))}
      {(step.when || []).map((c, i) => (
        <div key={i} className="routines-when">
          <span>only if</span>
          <RoutinesCondition cond={c} kinds={kinds} rooms={rooms}
                             onChange={(nc) => set({ when: step.when.map((x, j) => (j === i ? nc : x)) })}
                             onRemove={() => set({ when: step.when.filter((x, j) => j !== i) })}/>
        </div>
      ))}
      <div className="routines-row routines-step-foot">
        {(step.when || []).length < 2 && (
          <Button icon="plus" type="button" onClick={() => set({ when: (step.when || []).concat([routinesBlankCondition('time_between')]) })}>
            only if…
          </Button>
        )}
        <label className="routines-check">
          <input type="checkbox" checked={!!step.stop_on_fail} onChange={(e) => set({ stop_on_fail: e.target.checked })}/>
          if this step fails, stop the routine
        </label>
      </div>
    </li>
  );
};

/* ---- The editor (admin) ------------------------------------------ */
const RoutinesEditor = ({ initial, catalog, rooms, onSaved, onCancel, fire }) => {
  const [draft, setDraft] = React.useState(() => routinesClone(initial));
  const [phrases, setPhrases] = React.useState(() => (initial.definition.phrases || []).join(', '));
  const [busy, setBusy] = React.useState(false);
  const [problem, setProblem] = React.useState(null);
  const def = draft.definition;
  const setDef = (patch) => setDraft(Object.assign({}, draft, { definition: Object.assign({}, def, patch) }));
  const specs = catalog.actions || [];
  const kinds = catalog.conditions || [];

  const save = async (e) => {
    if (e) e.preventDefault();
    if (busy) return;
    setBusy(true);
    setProblem(null);
    const body = Object.assign({}, draft, {
      definition: Object.assign({}, def, {
        phrases: phrases.split(',').map((p) => p.trim()).filter(Boolean),
      }),
    });
    try {
      const saved = draft.id ? await apiPut(`/api/routines/${draft.id}`, body) : await apiPost('/api/routines', body);
      fire(`saved ${saved.name}`);
      onSaved(saved);
    } catch (err) {
      // A 400's detail is the server's one plain sentence (why it can't be saved).
      const said = err && err.status === 400 && err.detail && err.detail.detail;
      if (typeof said === 'string') setProblem(said);
      else reportMutationFailure(fire, 'save', err, { kept: true });
    } finally {
      setBusy(false);
    }
  };

  const moveStep = (i, by) => {
    const list = def.actions.slice();
    const j = i + by;
    if (j < 0 || j >= list.length) return;
    const t = list[i]; list[i] = list[j]; list[j] = t;
    setDef({ actions: list });
  };

  return (
    <form className="routines-editor" onSubmit={save}>
      <label className="routines-field">
        <span>Name</span>
        <input className="inp" value={draft.name} maxLength={40} required placeholder="Goodnight"
               onChange={(e) => setDraft(Object.assign({}, draft, { name: e.target.value }))}/>
      </label>
      <label className="routines-field">
        <span>Other ways to say it (up to 3, with commas)</span>
        <input className="inp" value={phrases} maxLength={200} placeholder="bedtime, lights out"
               onChange={(e) => setPhrases(e.target.value)}/>
      </label>
      <div className="routines-hint">
        Say the name or a phrase to any room, or “run {draft.name || 'Goodnight'}”. Words the house already
        uses for something else can’t start a routine.
      </div>
      <label className="routines-field">
        <span>The routine’s room</span>
        <select className="inp" value={def.room || ''} onChange={(e) => setDef({ room: e.target.value || null })}>
          <option value="">none</option>
          {rooms.map((r) => <option key={r.room_id} value={r.room_id}>{r.name || r.room_id}</option>)}
        </select>
      </label>
      <div className="routines-hint">
        “The room I’m in” is the room you said it in. On a schedule, from this page or from a phone, it’s this room.
      </div>
      <label className="routines-check">
        <input type="checkbox" checked={draft.enabled} onChange={(e) => setDraft(Object.assign({}, draft, { enabled: e.target.checked }))}/>
        turned on (off: no schedule, and saying it does nothing)
      </label>

      <h4 className="routines-h">Steps, in order</h4>
      <div className="routines-hint">If a step doesn’t work, the steps after it still run, unless you tick “stop the routine” on it.</div>
      <ol className="routines-steps">
        {def.actions.map((s, i) => (
          <RoutinesStep key={i} step={s} n={i + 1} count={def.actions.length} specs={specs} kinds={kinds} rooms={rooms}
                        onChange={(ns) => setDef({ actions: def.actions.map((x, j) => (j === i ? ns : x)) })}
                        onMove={(by) => moveStep(i, by)}
                        onRemove={() => setDef({ actions: def.actions.filter((x, j) => j !== i) })}/>
        ))}
      </ol>
      {def.actions.length < 20 && specs.length > 0 && (
        <Button icon="plus" type="button" onClick={() => setDef({ actions: def.actions.concat([routinesBlankStep(specs[0])]) })}>
          add a step
        </Button>
      )}

      <h4 className="routines-h">When it runs by itself</h4>
      <div className="routines-hint">{catalog.timezone_note} If the server is off at that time, the routine is skipped and the log says so; it isn’t run late.</div>
      {def.schedules.map((sch, i) => {
        const set = (patch) => setDef({ schedules: def.schedules.map((x, j) => (j === i ? Object.assign({}, x, patch) : x)) });
        return (
          <div key={i} className="routines-row routines-schedule">
            <input className="inp" type="time" aria-label="time" value={sch.time} required onChange={(e) => set({ time: e.target.value })}/>
            <select className="inp" aria-label="repeat" value={sch.repeat}
                    onChange={(e) => set({ repeat: e.target.value, days: e.target.value === 'weekly' ? [0, 1, 2, 3, 4] : e.target.value === 'monthly' ? [1] : [] })}>
              <option value="daily">every day</option>
              <option value="weekly">on these days</option>
              <option value="monthly">on these dates</option>
            </select>
            {sch.repeat !== 'daily' && <RoutinesDays days={sch.days || []} monthly={sch.repeat === 'monthly'} onChange={(days) => set({ days })}/>}
            <IconButton name="x" aria-label="remove time" onClick={() => setDef({ schedules: def.schedules.filter((x, j) => j !== i) })}/>
          </div>
        );
      })}
      {def.schedules.length < 6 && (
        <Button icon="plus" type="button" onClick={() => setDef({ schedules: def.schedules.concat([{ time: '22:00', repeat: 'daily', days: [] }]) })}>
          add a time
        </Button>
      )}

      <h4 className="routines-h">Only run if</h4>
      <div className="routines-hint">Every condition here must be true, or the routine doesn’t run (the log says which one wasn’t).</div>
      {def.conditions.map((c, i) => (
        <RoutinesCondition key={i} cond={c} kinds={kinds} rooms={rooms}
                           onChange={(nc) => setDef({ conditions: def.conditions.map((x, j) => (j === i ? nc : x)) })}
                           onRemove={() => setDef({ conditions: def.conditions.filter((x, j) => j !== i) })}/>
      ))}
      {def.conditions.length < 4 && kinds.length > 0 && (
        <Button icon="plus" type="button" onClick={() => setDef({ conditions: def.conditions.concat([routinesBlankCondition(kinds[0].kind)]) })}>
          add a condition
        </Button>
      )}

      {problem && <div className="routines-problem" role="alert">{problem}</div>}
      <div className="routines-row routines-actions">
        <Button type="button" onClick={onCancel} disabled={busy}>cancel</Button>
        <Button variant="primary" type="submit" disabled={busy}>{busy ? 'saving…' : 'save'}</Button>
      </div>
    </form>
  );
};

/* ---- One routine -------------------------------------------------- */
const RoutinesLog = ({ id }) => {
  const { data, loading } = useApiObject(`/api/routines/${id}`, { quiet: true });
  if (loading && !data) return <div className="routines-hint">loading…</div>;
  const runs = (data && data.runs) || [];
  if (!runs.length) return <div className="routines-hint">It hasn’t run yet.</div>;
  return (
    <ul className="routines-log">
      {runs.map((r) => {
        const res = ROUTINES_RESULT[r.result] || ROUTINES_RESULT.skipped;
        return (
          <li key={r.id}>
            <div><Pill tone={res.tone}>{res.label}</Pill> {routinesWhen(r.started_at)} · {ROUTINES_TRIGGER[r.trigger] || r.trigger}</div>
            {r.detail && <div className="routines-hint">{r.detail}</div>}
            {(r.steps || []).filter((s) => s.status !== 'ok').map((s) => (
              <div key={s.n} className="routines-hint">Step {s.n} ({s.label}): {s.detail}</div>
            ))}
          </li>
        );
      })}
    </ul>
  );
};

const RoutinesCard = ({ r, admin, onEdit, onDelete, onRun, running }) => {
  const [showLog, setShowLog] = React.useState(false);
  const res = r.last_result ? (ROUTINES_RESULT[r.last_result] || null) : null;
  const say = (r.say || []).map((s) => `“${s}”`);
  return (
    <section className="card routines-card">
      <div className="card-head">
        <div>
          <div className="t">{r.name} {!r.enabled && <Pill tone="idle">off</Pill>}</div>
          <div className="s">say {say.join(', ')}</div>
        </div>
        <div className="routines-row">
          <Button icon="play" onClick={() => onRun(r)} disabled={running}>{running ? 'running…' : 'run now'}</Button>
          {admin && <IconButton name="pencil" aria-label={`edit ${r.name}`} title="edit" onClick={() => onEdit(r)}/>}
          {admin && <IconButton name="trash-2" aria-label={`delete ${r.name}`} title="delete" onClick={() => onDelete(r)}/>}
        </div>
      </div>
      <div className="card-body padded">
        {r.name_note && <div className="routines-hint">{r.name_note}</div>}
        <div className="routines-hint">
          {(r.schedule_text || []).length ? r.schedule_text.join(' · ') : 'No schedule: it runs when someone starts it.'}
          {r.enabled && r.next_run_at ? ` Next: ${routinesWhen(r.next_run_at)}.` : ''}
        </div>
        {(r.condition_text || []).length > 0 && <div className="routines-hint">Only if {r.condition_text.join(' and ')}.</div>}
        <div className="routines-hint">
          {(r.definition.actions || []).length} step{(r.definition.actions || []).length === 1 ? '' : 's'}.
          {' '}{res ? <>Last run {routinesWhen(r.last_run_at)}: <Pill tone={res.tone}>{res.label}</Pill></> : 'Never run.'}
        </div>
        {r.last_detail && <div className="routines-hint">{r.last_detail}</div>}
        <button type="button" className="routines-link" aria-expanded={showLog} onClick={() => setShowLog(!showLog)}>
          {showLog ? 'hide the log' : 'show the log'}
        </button>
        {showLog && <RoutinesLog id={r.id}/>}
      </div>
    </section>
  );
};

/* ---- Page --------------------------------------------------------- */
const RoutinesPage = () => {
  const admin = useAdminSignedIn();
  const [fire, toastNode] = useToast();
  const { data, loading, error, refresh } = useApiObject('/api/routines', { refetchOnAuth: true });
  const { data: roomsDoc } = useApiObject('/api/rooms', { quiet: true });
  const rooms = (roomsDoc && roomsDoc.rooms) || [];
  const [editing, setEditing] = React.useState(null);
  const [runningId, setRunningId] = React.useState(null);
  const routines = (data && data.routines) || [];

  const del = useDeleteConfirm(async (r) => {
    try {
      await apiDelete(`/api/routines/${r.id}`);
      fire(`deleted ${r.name}`);
      refresh();
    } catch (err) { reportMutationFailure(fire, 'delete', err); }
  });
  const askDelete = (r) => del.request(r, {
    title: `Delete ${r.name}?`,
    confirmLabel: 'Delete routine',
    body: <div>The routine and its log go for good. This can’t be undone.</div>,
  });

  const run = async (r) => {
    setRunningId(r.id);
    try {
      const out = await apiPost(`/api/routines/${r.id}/run`, {});
      const res = ROUTINES_RESULT[out.result] || ROUTINES_RESULT.skipped;
      fire(`${r.name}: ${res.label}${out.detail ? ` — ${out.detail}` : ''}${out.said ? ` (it said: “${out.said}”)` : ''}`);
      refresh();
    } catch (err) {
      reportMutationFailure(fire, 'run', err);
    } finally {
      setRunningId(null);
    }
  };

  const blank = { name: '', enabled: true, definition: { phrases: [], room: null, schedules: [], conditions: [], actions: [] } };
  const startFrom = (r) => setEditing(routinesClone(r));

  const refused = error && (error.status === 401 || error.status === 403);
  let body;
  if (editing && data) {
    body = (
      <Card title={editing.id ? `Change ${editing.name}` : 'New routine'} padded>
        <RoutinesEditor initial={editing} catalog={data} rooms={rooms} fire={fire}
                        onCancel={() => setEditing(null)} onSaved={() => { setEditing(null); refresh(); }}/>
      </Card>
    );
  } else if (refused && !data) {
    body = <PairedOnlyEmpty what="the household's routines"/>;
  } else if (loading && !data) {
    body = <div className="routines-hint">loading routines…</div>;
  } else if (!routines.length) {
    body = (
      <Empty title="no routines yet"
             sub={'A routine does several things at once. For example, “Goodnight” could stop the music everywhere, '
               + 'stop phones listening along and say “Sleep well.” in the room you’re in. You start one by saying its '
               + 'name to any room, with its Run now button here, or at times you pick.'}
             action={admin && data
               ? <Button variant="primary" icon="sparkles" onClick={() => startFrom(data.example)}>start from this example</Button>
               : <span className="routines-hint">an admin can make routines</span>}/>
    );
  } else {
    body = (
      <div className="routines-list">
        {routines.map((r) => (
          <RoutinesCard key={r.id} r={r} admin={admin} running={runningId === r.id}
                        onEdit={(x) => startFrom({ id: x.id, name: x.name, enabled: x.enabled, definition: x.definition })}
                        onDelete={askDelete} onRun={run}/>
        ))}
        {!admin && <div className="routines-hint">an admin can make, change or delete routines</div>}
      </div>
    );
  }

  return (
    <div className="page routines-page">
      <PageHeader title="Routines" sub="several things at once, from one phrase, a button or a schedule"
                  actions={admin && data && !editing && routines.length > 0
                    ? <Button icon="plus" onClick={() => startFrom(blank)}>new routine</Button> : null}/>
      {body}
      {del.node}
      {toastNode}
    </div>
  );
};

window.RoutinesPage = RoutinesPage;
