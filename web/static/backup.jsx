/* Backup & move (Settings → System → Backup & move; release 1.6.0).
 *
 * The core makes one file holding the whole house (domovoi/house_backup/:
 * the database, Domovoi's settings folder, voice and plugin data, and the
 * media folders unless left out) in a folder or on a drive the admin
 * picks, and restores one on a new PC. Owner's answers (2026-12-02):
 * media in by default, no scheduled backups, a password is optional and
 * never forced. Admins only; starting a backup or a restore needs a
 * password sign-in in the last few minutes (the server says so).
 *
 * The job runs on the server: a reload finds it still running. A restore
 * replaces the house's database, which ends this sign-in: the poll's 401
 * from then on is expected, so the page says what happened and opens the
 * sign-in for the backed-up house's password, instead of an error (and
 * keeps saying it when the sign-in drop turns the page into "Admins only").
 */

const BK_GB = (n) => {
  const v = Number(n || 0);
  if (v < 1e9) return `${Math.max(0.1, v / 1e6).toFixed(v < 1e7 ? 1 : 0)} MB`;
  return `${(v / 1e9).toFixed(v < 1e11 ? 1 : 0)} GB`;
};

const BK_STAGES = {
  starting: 'Starting', estimate: 'Measuring what goes in', database: 'Copying the database',
  write: 'Copying settings and data', settings: 'Copying settings and data', media: 'Copying the media',
  finish: 'Finishing', check: 'Checking the backup', read: 'Reading the backup',
  paths: 'Pointing file paths at this house’s folders',
  switch: 'Switching to the restored house', migrate: 'Updating the database', restart: 'Restarting Domovoi',
};

// A restore this tab started or watched: its sign-in ends with the old
// database, and the panel outlives the card that saw it start.
let bkRestoreSeen = false;

const bkSignIn = () => { try { Auth.requestLogin(); } catch { /* no auth module */ } };

const BackupSignedOut = () => (
  <div role="status" style={{ fontSize: 13 }}>
    The house is being restored from the backup, and this sign-in ended with the old database.
    Domovoi restarts by itself when it can; if it doesn’t, restart it. Then{' '}
    <button type="button" className="home-link" onClick={bkSignIn}>sign in</button>{' '}
    with the admin password of the house you backed up.
  </div>
);

const bkWhen = (iso) => {
  try { return new Date(iso).toLocaleString(); } catch { return iso || ''; }
};

const bkErr = (e) => apiErrorText(e, 300);

const BackupProgress = ({ job, onStop }) => {
  const pct = job.total ? Math.min(100, Math.round(100 * (job.done || 0) / job.total)) : 0;
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
      <div role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={pct}
           style={{ height: 6, borderRadius: 9999, background: 'var(--sunken)', overflow: 'hidden' }}>
        <div style={{ width: `${pct}%`, height: '100%', background: 'var(--brand)',
                      transition: 'width 180ms cubic-bezier(0.2,0,0,1)' }}/>
      </div>
      <div style={{ fontSize: 12, color: 'var(--fg-muted)' }}>
        {BK_STAGES[job.stage] || 'Working'}… {job.total ? `${BK_GB(job.done)} of about ${BK_GB(job.total)}` : ''}
        {job.stopping ? ' · stopping' : ''}
      </div>
      {job.can_stop && (
        <div><Button variant="secondary" icon="x" disabled={job.stopping} onClick={onStop}>stop</Button></div>
      )}
      {job.kind === 'restore' && !job.can_stop && (
        <div style={{ fontSize: 12, color: 'var(--fg-muted)' }}>
          This part can’t be stopped. Keep Domovoi running until it’s done.
        </div>
      )}
    </div>
  );
};

const BackupPlaces = ({ places, folder, setFolder, idPrefix }) => {
  const known = (places || []).some((p) => p.path === folder);
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
      {(places || []).map((p) => (
        <label key={p.path} style={{ display: 'flex', gap: 8, alignItems: 'flex-start', fontSize: 13 }}>
          <input type="radio" name={`${idPrefix}-place`} checked={folder === p.path}
                 onChange={() => setFolder(p.path)} style={{ marginTop: 2 }}/>
          <span>
            <span className="mono">{p.path}</span>
            <span style={{ display: 'block', fontSize: 11, color: 'var(--fg-muted)' }}>
              {p.kind === 'drive' ? 'a drive' : p.label}
              {p.free != null ? ` · ${BK_GB(p.free)} free` : ''}
            </span>
          </span>
        </label>
      ))}
      {idPrefix === 'bk-make' && (
        <div style={{ fontSize: 11, color: 'var(--fg-muted)' }}>
          A drive left plugged into the server shows up in Files for the household; backup files on it are hidden from Files.
        </div>
      )}
      <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
        <span>{(places || []).length ? 'or another folder (its full path on the Domovoi server)' : 'folder (its full path on the Domovoi server)'}</span>
        <input className="input mono" value={known ? '' : folder} placeholder="/media/alex/BACKUP"
               onChange={(e) => setFolder(e.target.value)}/>
      </label>
    </div>
  );
};

const BackupMake = ({ st, reload, onStale }) => {
  const places = (st && st.places) || [];
  const [folder, setFolder] = React.useState('');
  const [media, setMedia] = React.useState(true);
  const [lock, setLock] = React.useState(false);
  const [pw, setPw] = React.useState('');
  const [pw2, setPw2] = React.useState('');
  const [est, setEst] = React.useState(null);
  const [estErr, setEstErr] = React.useState(null);
  const [measuring, setMeasuring] = React.useState(false);
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState(null);
  const seq = React.useRef(0);

  React.useEffect(() => {
    if (!folder && places.length) setFolder(places[0].path);
  }, [places.length]);  // eslint-disable-line react-hooks/exhaustive-deps

  React.useEffect(() => {
    if (!folder) { setEst(null); return undefined; }
    const n = ++seq.current;
    setMeasuring(true); setEstErr(null);
    const t = setTimeout(async () => {
      try {
        const q = new URLSearchParams({ folder, media: media ? 'true' : 'false' });
        const doc = await apiGet(`/api/backup/estimate?${q}`);
        if (n === seq.current) setEst(doc);
      } catch (e) {
        if (n === seq.current) { setEst(null); setEstErr(bkErr(e)); }
      } finally {
        if (n === seq.current) setMeasuring(false);
      }
    }, 500);
    return () => clearTimeout(t);
  }, [folder, media]);

  const pwOk = !lock || (pw.length >= 8 && pw === pw2);
  const start = async () => {
    setBusy(true); setError(null);
    try {
      await apiPost('/api/backup', { folder, include_media: media, password: lock ? pw : '' });
      setPw(''); setPw2('');
      reload();
    } catch (e) {
      const text = bkErr(e);
      if (/sign in with the password again/.test(text)) onStale();
      setError(text);
    } finally {
      setBusy(false);
    }
  };
  const note = { fontSize: 12, color: 'var(--fg-muted)', lineHeight: 1.5 };
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
      <div className="label">where to save it</div>
      <BackupPlaces places={places} folder={folder} setFolder={setFolder} idPrefix="bk-make"/>
      <label style={{ display: 'flex', gap: 8, alignItems: 'flex-start', fontSize: 13 }}>
        <input type="checkbox" checked={media} onChange={(e) => setMedia(e.target.checked)} style={{ marginTop: 2 }}/>
        <span>
          Include the media folders
          <span style={{ display: 'block', fontSize: 11, color: 'var(--fg-muted)' }}>
            music, videos, pictures, documents, audiobooks and podcasts
          </span>
        </span>
      </label>
      {measuring && <div style={note}>measuring…</div>}
      {estErr && <div role="alert" style={{ fontSize: 12, color: 'var(--err-ink)' }}>{estErr}</div>}
      {est && !measuring && (
        <div style={{ fontSize: 13 }}>
          About <b>{BK_GB(est.total)}</b>
          <span style={{ color: 'var(--fg-muted)' }}>
            {' '}(settings and data {BK_GB((est.settings || 0) + (est.database || 0))}
            {est.include_media ? `, media ${BK_GB(est.media_total)}` : `; media left out, ${BK_GB(est.media_total)}`})
          </span>
          {est.free != null && (
            est.fits
              ? <span style={{ color: 'var(--ok-ink)' }}> · fits ({BK_GB(est.free)} free)</span>
              : <div role="status" style={{ fontSize: 12, color: 'var(--warn-ink)' }}>
                  There isn’t enough free space there ({BK_GB(est.free)} free).
                  {est.include_media ? ' Leave the media out, or choose a bigger drive.' : ' Choose a bigger drive.'}
                </div>
          )}
        </div>
      )}
      <label style={{ display: 'flex', gap: 8, alignItems: 'flex-start', fontSize: 13 }}>
        <input type="checkbox" checked={lock} onChange={(e) => { setLock(e.target.checked); setPw(''); setPw2(''); }}
               style={{ marginTop: 2 }}/>
        <span>Lock the backup with a password</span>
      </label>
      {lock ? (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 6, padding: 10, borderRadius: 'var(--r-md)',
                      border: '1px solid var(--border)', background: 'var(--warn-soft)' }}>
          <div style={{ fontSize: 12, color: 'var(--fg)' }}>
            <strong>If you lose this password, nobody can open the backup, not even us.</strong>{' '}
            Write it down somewhere safe. Domovoi doesn’t keep it.
          </div>
          <input type="password" className="input" autoComplete="new-password" placeholder="password (8 or more characters)"
                 value={pw} onChange={(e) => setPw(e.target.value)}/>
          <input type="password" className="input" autoComplete="new-password" placeholder="the same password again"
                 value={pw2} onChange={(e) => setPw2(e.target.value)}/>
          {pw2 && pw !== pw2 && <div style={{ fontSize: 12, color: 'var(--warn-ink)' }}>The two passwords are different.</div>}
        </div>
      ) : (
        <div style={note}>
          Without a password, anyone who has the file can read everything in it: messages, voices,
          and the keys rooms and phones trust this house by. Keep it like a house key.
        </div>
      )}
      {error && <div role="alert" style={{ fontSize: 12, color: 'var(--err-ink)' }}>{error}</div>}
      <div>
        <Button variant="primary" icon="download" disabled={busy || !folder || !pwOk || (est && est.fits === false)}
                onClick={start}>
          {busy ? 'starting…' : 'Back up now'}
        </Button>
      </div>
    </div>
  );
};

const BackupRestore = ({ st, reload, onStale, onRestoreStarted }) => {
  const places = (st && st.places) || [];
  const [folder, setFolder] = React.useState('');
  const [list, setList] = React.useState(null);
  const [pick, setPick] = React.useState(null);
  const [pw, setPw] = React.useState('');
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState(null);

  const find = async () => {
    setError(null); setList(null); setPick(null);
    try {
      const doc = await apiGet(`/api/backup/archives?${new URLSearchParams({ folder })}`);
      setList(doc.archives || []);
      if ((doc.archives || []).length) setPick(doc.archives[0]);
    } catch (e) { setError(bkErr(e)); }
  };
  const run = async (what) => {
    if (!pick || pick.problem) return;
    if (what === 'restore' && !await askConfirm(
      'Restore this backup? It replaces everything in this house: people, rooms, settings, chats and plugins. '
      + 'Media files that are on this house but not in the backup are kept; restore never deletes files. '
      + 'The admin sign-in ends during the restore; sign in again with the admin password of the house '
      + 'you backed up. A restore brings back everything the backup holds, including plugins that then run, '
      + 'so only restore a backup you made.'
      + (pick.encrypted ? '' : ' This backup has no password lock, so anyone who could reach the file '
         + 'could have changed it.'))) return;
    setBusy(true); setError(null);
    try {
      await apiPost(`/api/backup/${what}`, { path: pick.path, password: pick.encrypted ? pw : '' });
      if (what === 'restore') onRestoreStarted();
      reload();
    } catch (e) {
      const text = bkErr(e);
      if (/sign in with the password again/.test(text)) onStale();
      setError(text);
    } finally {
      setPw('');
      setBusy(false);
    }
  };
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
      <div style={{ fontSize: 12, color: 'var(--fg-muted)', lineHeight: 1.5 }}>
        To move to a new PC: install Domovoi there, set up its admin, plug in the drive with the backup,
        and restore it here. A backup from a newer Domovoi can’t be restored: update this one first.
      </div>
      <div style={{ fontSize: 12, color: 'var(--fg-muted)', lineHeight: 1.5 }}>
        Media files that are on this house but not in the backup are kept; restore never deletes files.
        The admin sign-in ends during the restore; sign in again with the admin password of the house
        you backed up.
      </div>
      <div className="label">where the backup is</div>
      <BackupPlaces places={places} folder={folder} setFolder={setFolder} idPrefix="bk-restore"/>
      <div><Button variant="secondary" icon="search" disabled={!folder} onClick={find}>Find backups</Button></div>
      {list && !list.length && <div style={{ fontSize: 12, color: 'var(--fg-muted)' }}>No Domovoi backups in that folder.</div>}
      {list && list.length > 0 && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
          {list.map((a) => (
            <label key={a.path} style={{ display: 'flex', gap: 8, alignItems: 'center', fontSize: 13 }}>
              <input type="radio" name="bk-archive" checked={!!pick && pick.path === a.path} onChange={() => setPick(a)}/>
              <span className="mono">{a.name}</span>
              <span style={{ color: 'var(--fg-muted)', fontSize: 12 }}>
                {BK_GB(a.size)}{a.encrypted ? ' · locked with a password' : ' · no password lock'}
              </span>
            </label>
          ))}
        </div>
      )}
      {pick && pick.problem && (
        <div role="alert" style={{ fontSize: 12, color: 'var(--err-ink)' }}>{pick.problem}</div>
      )}
      {pick && pick.encrypted && (
        <input type="password" className="input" autoComplete="off" placeholder="the backup’s password"
               value={pw} onChange={(e) => setPw(e.target.value)}/>
      )}
      {error && <div role="alert" style={{ fontSize: 12, color: 'var(--err-ink)' }}>{error}</div>}
      {pick && (
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
          <Button variant="secondary" icon="check" disabled={busy || !!pick.problem || (pick.encrypted && !pw)} onClick={() => run('verify')}>
            Check this backup
          </Button>
          <Button variant="primary" icon="upload" disabled={busy || !!pick.problem || (pick.encrypted && !pw)} onClick={() => run('restore')}>
            Restore…
          </Button>
        </div>
      )}
    </div>
  );
};

const BackupJobResult = ({ job }) => {
  if (!job || job.state === 'running') return null;
  const color = job.state === 'failed' ? 'var(--err-ink)' : job.state === 'done' ? 'var(--ok-ink)' : 'var(--fg-muted)';
  const r = job.result || {};
  return (
    <div role={job.state === 'failed' ? 'alert' : 'status'} style={{ fontSize: 13, color }}>
      {job.message}
      {job.kind === 'backup' && job.state === 'done' && r.path && (
        <div style={{ fontSize: 12, color: 'var(--fg-muted)' }}>
          <span className="mono">{r.path}</span> · {BK_GB(r.size)}
          {r.skipped ? ` · ${r.skipped} files Domovoi couldn’t read were left out` : ''}
        </div>
      )}
      {job.kind === 'verify' && job.state === 'done' && (
        <div style={{ fontSize: 12, color: 'var(--fg-muted)' }}>
          Made {bkWhen(r.made_at)} by Domovoi {r.domovoi_version} · {r.files} files, {BK_GB(r.bytes)}
          {r.include_media ? ' · with media' : ' · without media'}
        </div>
      )}
    </div>
  );
};

const BackupCard = () => {
  const [st, setSt] = React.useState(null);
  const [error, setError] = React.useState(null);
  const [stale, setStale] = React.useState(false);
  const [restoring, setRestoring] = React.useState(bkRestoreSeen);
  const [signedOut, setSignedOut] = React.useState(false);
  // Read inside load: the 401 can answer the very first poll after the
  // restore started, before a render has passed the new state on.
  const restoringRef = React.useRef(bkRestoreSeen);
  const prompted = React.useRef(false);
  const markRestoring = React.useCallback((on) => {
    restoringRef.current = on; bkRestoreSeen = on; setRestoring(on);
  }, []);

  const load = React.useCallback(async () => {
    try {
      const doc = await apiGet('/api/backup', { quiet: true });
      setSt(doc); setError(null); setSignedOut(false);
      const j = doc.job;
      markRestoring(!!(j && j.kind === 'restore' && j.state === 'running'));
      prompted.current = false;
    } catch (e) {
      // A restore swaps the database: this sign-in is gone with it. That
      // is the expected end, not an error: say so and offer the sign-in.
      if (e && (e.status === 401 || e.status === 403 || e.status === 502) && restoringRef.current) {
        setSignedOut(true); setError(null);
        if (e.status !== 502 && !prompted.current) { prompted.current = true; bkSignIn(); }
      } else setError(bkErr(e));
    }
  }, [markRestoring]);
  React.useEffect(() => { load(); }, [load]);
  const running = !!(st && st.job && st.job.state === 'running');
  React.useEffect(() => {
    if (!running && !restoring) return undefined;
    const t = setInterval(load, 1500);
    return () => clearInterval(t);
  }, [running, restoring, load]);

  const stop = async () => {
    try { await apiPost('/api/backup/cancel', {}); load(); } catch (e) { setError(bkErr(e)); }
  };
  const last = st && st.history && st.history[0];
  const lastOk = st && (st.history || []).find((h) => h.ok);
  const lr = st && st.last_restore;
  const note = { fontSize: 12, color: 'var(--fg-muted)', lineHeight: 1.5 };

  return (
    <Card title="Backup & move"
          sub="Save the whole house to one file on a drive you choose, or restore one on a new PC.">
      <div style={{ padding: '12px 16px', display: 'flex', flexDirection: 'column', gap: 14 }}>
        {signedOut && <BackupSignedOut/>}
        {!st && !error && !signedOut && <div style={note}>asking the server…</div>}
        {error && <div role="alert" style={{ fontSize: 12, color: 'var(--err-ink)' }}>{error}</div>}
        {stale && (
          <div style={{ fontSize: 12 }}>
            <button type="button" className="home-link"
                    onClick={() => { try { Auth.requestLogin(); } catch { /* no auth module */ } }}>sign in again</button>
            {' '}first: backing up or restoring the whole house needs a recent password sign-in.
          </div>
        )}
        {st && (
          <div style={{ fontSize: 13 }}>
            {lastOk ? <>Last backup: <b>{bkWhen(lastOk.at)}</b>
              <span className="mono" style={{ color: 'var(--fg-muted)' }}> {lastOk.location_label}</span>
              {' '}({BK_GB(lastOk.size)}{lastOk.encrypted ? ', locked' : ''}{lastOk.include_media ? '' : ', without media'})</>
              : 'No backup yet.'}
            {last && !last.ok && (
              <div style={{ fontSize: 12, color: 'var(--warn-ink)' }}>
                The last try, {bkWhen(last.at)}, didn’t finish: {last.error}
              </div>
            )}
            <div style={note}>Backups are made when you press the button; Domovoi doesn’t make them by itself.</div>
          </div>
        )}
        {lr && (
          <div style={note}>
            Restored from a backup on {bkWhen(lr.at)}. {lr.message}
            {lr.result && (lr.result.paths_outside || []).length > 0 && (
              <div>
                Left as they were:{' '}
                {lr.result.paths_outside.map((p) => <span key={p} className="mono" style={{ display: 'block' }}>{p}</span>)}
                {lr.result.paths_outside_count > lr.result.paths_outside.length
                  ? `and ${lr.result.paths_outside_count - lr.result.paths_outside.length} more` : ''}
              </div>
            )}
          </div>
        )}
        {st && st.job && st.job.state === 'running' && <BackupProgress job={st.job} onStop={stop}/>}
        {st && st.job && <BackupJobResult job={st.job}/>}
        {st && !running && (
          <>
            <div className="label" style={{ marginTop: 4 }}>back up</div>
            <BackupMake st={st} reload={load} onStale={() => setStale(true)}/>
            <div className="label" style={{ marginTop: 8 }}>restore or move from a backup</div>
            <BackupRestore st={st} reload={load} onStale={() => setStale(true)}
                           onRestoreStarted={() => markRestoring(true)}/>
          </>
        )}
      </div>
    </Card>
  );
};

const BackupPanel = () => {
  const admin = useAdminSignedIn();
  if (!admin && bkRestoreSeen) {
    // The restore's database swap ended this tab's sign-in.
    return (
      <Card title="Backup & move" sub="Save the whole house to one file, or restore one on a new PC.">
        <div style={{ padding: '12px 16px' }}><BackupSignedOut/></div>
      </Card>
    );
  }
  if (!admin) {
    return (
      <Card title="Backup & move" sub="Save the whole house to one file, or restore one on a new PC.">
        <div style={{ padding: '12px 16px', fontSize: 13, color: 'var(--fg-muted)' }}>
          Admins only.{' '}
          <button type="button" className="home-link"
                  onClick={() => { try { Auth.requestLogin(); } catch { /* no auth module */ } }}>sign in</button>
        </div>
      </Card>
    );
  }
  return <BackupCard/>;
};

window.DomovoiSettingsSections = window.DomovoiSettingsSections || {};
window.DomovoiSettingsSections['backup'] = { Panel: BackupPanel };
