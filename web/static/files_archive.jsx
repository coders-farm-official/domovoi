/* Files → Compress to .zip and Extract here (1.6.0), the two dialogs the
 * Files page's ⋮ menu and selection bar open (files.jsx).
 *
 *   POST /api/files/compress      · { library_id, paths, name?, password?, device_id }
 *   GET  /api/files/archive-info  · ?library_id&path → { files, bytes, locked, problem }
 *   POST /api/files/extract       · { library_id, path, password?, device_id }
 *
 * A password is held in this dialog's state only while it is open: never
 * stored, never put in an address. A locked zip (a password) can't be
 * checked until it is unpacked, and the dialog says so.
 *
 * Every top-level name starts with FilesZip: the dashboard's scripts share
 * one Babel scope.
 */

const FilesZipDialog = ({ title, icon, busy, onCancel, onConfirm, confirmLabel, confirmDisabled, children }) => (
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
      <div style={{ padding: '14px 16px', display: 'flex', flexDirection: 'column', gap: 10, fontSize: 13 }}>
        {children}
      </div>
      <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, padding: '12px 16px',
                    borderTop: '1px solid var(--border-soft)' }}>
        <Button icon="x" disabled={busy} onClick={onCancel}>Cancel</Button>
        <Button variant="primary" icon={icon} disabled={busy || confirmDisabled} onClick={onConfirm}>
          {confirmLabel}
        </Button>
      </div>
    </div>
  </div>
);

const FILES_ZIP_FIELD = { font: 'inherit', fontSize: 13, height: 32, padding: '0 10px', borderRadius: 'var(--r-sm)',
                          border: '1px solid var(--border)', background: 'var(--card)', color: 'var(--fg)' };

const filesZipDefaultName = (entries) => {
  if (entries.length !== 1) return 'Archive.zip';
  const e = entries[0];
  if (e.is_dir) return `${e.name}.zip`;
  const i = e.name.lastIndexOf('.');
  return `${i > 0 ? e.name.slice(0, i) : e.name}.zip`;
};

/* "Compress to .zip": a name, and an optional password (AES-256). */
const FilesCompressDialog = ({ libraryId, entries, onClose, onDone, fire }) => {
  const [name, setName] = React.useState(() => filesZipDefaultName(entries));
  const [lock, setLock] = React.useState(false);
  const [pw, setPw] = React.useState('');
  const [pw2, setPw2] = React.useState('');
  const [show, setShow] = React.useState(false);
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState(null);
  const mismatch = lock && pw2 !== '' && pw !== pw2;
  const go = async () => {
    setBusy(true);
    setError(null);
    try {
      const r = await apiPost('/api/files/compress', {
        library_id: libraryId, paths: entries.map((e) => e.rel), name: name.trim() || null,
        password: lock ? pw : null, device_id: DeviceIdentity.id(),
      });
      fire(`made ${String(r.saved).split('/').pop()} (${r.files} file${r.files === 1 ? '' : 's'}${r.locked ? ', locked' : ''})`);
      onDone();
    } catch (e) {
      setError(apiErrorText(e) || 'couldn’t make the zip');
    } finally { setBusy(false); }
  };
  return (
    <FilesZipDialog title="Compress to .zip" icon="archive" busy={busy} onCancel={onClose} onConfirm={go}
                    confirmLabel={busy ? 'Compressing…' : 'Compress'}
                    confirmDisabled={!name.trim() || (lock && (!pw || pw !== pw2))}>
      <div style={{ color: 'var(--fg-muted)' }}>
        {entries.length === 1 ? `“${entries[0].name}”` : `${entries.length} items`} into one .zip, in this folder.
      </div>
      <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
        Name
        <input type="text" value={name} maxLength={255} onChange={(e) => setName(e.target.value)} style={FILES_ZIP_FIELD}/>
      </label>
      <label style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
        <input type="checkbox" checked={lock} onChange={(e) => setLock(e.target.checked)}/>
        Lock it with a password
      </label>
      {lock && (
        <>
          <input type={show ? 'text' : 'password'} value={pw} placeholder="password" autoComplete="new-password"
                 maxLength={200} onChange={(e) => setPw(e.target.value)} style={FILES_ZIP_FIELD}/>
          <input type={show ? 'text' : 'password'} value={pw2} placeholder="the password again" autoComplete="new-password"
                 maxLength={200} onChange={(e) => setPw2(e.target.value)} style={FILES_ZIP_FIELD}/>
          <label style={{ display: 'flex', gap: 8, alignItems: 'center', fontSize: 12 }}>
            <input type="checkbox" checked={show} onChange={(e) => setShow(e.target.checked)}/> show the password
          </label>
          {mismatch && <div style={{ color: 'var(--danger)', fontSize: 12 }}>The two passwords aren’t the same.</div>}
          <div style={{ fontSize: 12, color: 'var(--fg-muted)' }}>
            AES-256: Windows, macOS and 7-Zip open it with the password. Domovoi doesn’t keep the password: without it,
            nobody can open the zip, Domovoi included.
          </div>
        </>
      )}
      {error && <div role="alert" style={{ color: 'var(--danger)', fontSize: 12 }}>{error}</div>}
    </FilesZipDialog>
  );
};

/* "Extract here": what the zip holds first, then unpack it into a new
 * folder beside it. */
const FilesExtractDialog = ({ libraryId, entry, onClose, onDone, fire }) => {
  const [info, setInfo] = React.useState(null);
  const [pw, setPw] = React.useState('');
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState(null);
  React.useEffect(() => {
    let alive = true;
    apiGet(`/api/files/archive-info?library_id=${encodeURIComponent(libraryId)}&path=${encodeURIComponent(entry.rel)}`)
      .then((r) => { if (alive) setInfo(r); })
      .catch((e) => { if (alive) setInfo({ problem: apiErrorText(e) || 'couldn’t read that zip' }); });
    return () => { alive = false; };
  }, [libraryId, entry.rel]);
  const go = async () => {
    setBusy(true);
    setError(null);
    try {
      const r = await apiPost('/api/files/extract', {
        library_id: libraryId, path: entry.rel, password: info && info.locked ? pw : null,
        device_id: DeviceIdentity.id(),
      });
      const parts = [`unpacked ${r.files} file${r.files === 1 ? '' : 's'} into ${String(r.saved).split('/').pop()}`];
      if (r.skipped && r.skipped.length) parts.push(`${r.skipped.length} left out`);
      fire(parts.join(' · '));
      onDone();
    } catch (e) {
      const code = apiErrorCode(e);
      if (code === 'wrong_password' || code === 'password_needed') {
        setError(code === 'wrong_password' ? 'That password doesn’t open it.' : 'Type the zip’s password.');
        if (code === 'password_needed') setInfo((i) => ({ ...(i || {}), locked: true }));
      } else {
        const nested = e && e.detail && e.detail.detail;
        setError((nested && nested.message) || apiErrorText(e) || 'couldn’t unpack it');
      }
    } finally { setBusy(false); }
  };
  const problem = info && info.problem;
  return (
    <FilesZipDialog title="Extract here" icon="folder-open" busy={busy} onCancel={onClose} onConfirm={go}
                    confirmLabel={busy ? 'Unpacking…' : 'Extract'}
                    confirmDisabled={!info || !!problem || (info.locked && !pw)}>
      <div style={{ wordBreak: 'break-all' }}><strong>{entry.name}</strong></div>
      {!info && <div style={{ color: 'var(--fg-muted)' }}>Looking inside…</div>}
      {problem && <div role="alert" style={{ color: 'var(--danger)' }}>{problem}</div>}
      {info && !problem && (
        <div style={{ color: 'var(--fg-muted)' }}>
          {info.files} file{info.files === 1 ? '' : 's'}, {fmtBytes(info.bytes)} unpacked, into a new folder beside it.
        </div>
      )}
      {info && info.locked && !problem && (
        <>
          <div style={{ display: 'flex', gap: 8, alignItems: 'flex-start', color: 'var(--fg-muted)' }}>
            <Icon name="lock" size={14}/>
            <span>Locked with a password, so Domovoi can’t check what’s inside until it’s unpacked.
              It still checks every file’s name and size as it unpacks.</span>
          </div>
          <input type="password" value={pw} placeholder="the zip’s password" autoComplete="off" maxLength={200}
                 onChange={(e) => setPw(e.target.value)} style={FILES_ZIP_FIELD}
                 onKeyDown={(e) => { if (e.key === 'Enter' && pw && !busy) go(); }}/>
        </>
      )}
      {error && <div role="alert" style={{ color: 'var(--danger)', fontSize: 12 }}>{error}</div>}
    </FilesZipDialog>
  );
};

window.FilesArchive = { CompressDialog: FilesCompressDialog, ExtractDialog: FilesExtractDialog };
