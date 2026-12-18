/* Phone backup (1.6.0): a person's phone backups on their People page
 * (Settings → Household → People → the person → Profile).
 *
 * The phones do the backing up (the Domovoi app, from the main tabs or the
 * Files tab); this card is the house's side: how much each person's
 * backups take against their limit, which phones and folders, when each
 * last backed up, and the links to the files themselves in Files
 * (photos and other files in Pictures › Phone backups, #files/phone-backups;
 * videos in Videos › Phone backups, #files/phone-backups/videos). Backups are the
 * household's to see; only an admin changes a limit (the server enforces
 * it: PUT /api/phone-backup/people/{id}/limit is admin tier). */

const _pbSize = (n) => {
  const GB = 1024 ** 3;
  if (n == null) return '—';
  if (n >= GB) {
    const v = n / GB;
    return `${v >= 10 || Math.abs(v - Math.round(v)) < 0.05 ? Math.round(v) : v.toFixed(1)} GB`;
  }
  if (n >= 1024 ** 2) return `${Math.round(n / 1024 ** 2)} MB`;
  if (n > 0) return `${Math.max(1, Math.round(n / 1024))} KB`;
  return '0 GB';
};

const PersonPhoneBackup = ({ person, fire }) => {
  const shared = useSharedScreen();
  const { data, refresh } = useApiObject(person ? '/api/phone-backup/people' : null, { quiet: true, refetchOnAuth: true });
  const [draft, setDraft] = React.useState('');
  const [saving, setSaving] = React.useState(false);
  if (!person || shared || !data) return null;
  const me = (data.people || []).find((p) => p.person_id === person.id);
  if (!me) return null;
  const admin = !!data.can_change_limits;
  const pct = me.limit_bytes > 0 ? Math.min(100, Math.round((100 * me.used_bytes) / me.limit_bytes)) : 100;
  const full = me.used_bytes >= me.limit_bytes;

  const save = async (limitBytes) => {
    setSaving(true);
    try {
      await apiFetch(`/api/phone-backup/people/${person.id}/limit`, {
        method: 'PUT', body: JSON.stringify({ limit_bytes: limitBytes }),
      });
      if (fire) fire(limitBytes == null ? `${person.name}’s phone backup limit is the default again`
        : `${person.name}’s phone backup limit is ${_pbSize(limitBytes)} now`, { tone: 'ok' });
      setDraft('');
      refresh();
    } catch (e) {
      if (fire) fire(`not saved: ${(e && e.message) || 'the server said no'}`, { tone: 'warn' });
    } finally { setSaving(false); }
  };
  const gb = Number(String(draft).replace(',', '.'));
  const draftOk = draft !== '' && Number.isFinite(gb) && gb >= 0 && gb <= 100000;

  return (
    <div style={{ padding: 16, borderBottom: '1px solid var(--border-soft)' }} data-settings-mark="phone-backup">
      <div className="label" style={{ marginBottom: 6 }}>phone backup</div>
      <div style={{ fontSize: 13, display: 'flex', flexDirection: 'column', gap: 8 }}>
        <div>
          {_pbSize(me.used_bytes)} of {_pbSize(me.limit_bytes)} used
          <span style={{ color: 'var(--fg-muted)' }}>
            {me.limit_set_by === 'admin' ? ' · limit set by an admin' : ' · the default limit'}
          </span>
        </div>
        <div role="progressbar" aria-label="phone backup space used" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100}
             style={{ height: 6, borderRadius: 3, background: 'var(--sunken)', overflow: 'hidden', maxWidth: 360 }}>
          <div style={{ width: `${pct}%`, height: '100%', background: full ? 'var(--err-ink)' : 'var(--brand)' }}/>
        </div>
        {full && (
          <div style={{ color: 'var(--err-ink)' }}>
            {person.name}’s phones have reached the limit, so new files wait.
            {admin ? ' Raise the limit below to let them through.' : ' An admin can change the limit here.'}
          </div>
        )}
        {me.phones.length === 0 ? (
          <div style={{ color: 'var(--fg-muted)' }}>
            No phone backups yet. {person.name} can turn it on in the Domovoi app on their phone, from the
            Files tab. Only a phone that belongs to {person.name} can back up, and only at home.
          </div>
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
            {me.phones.map((ph) => (
              <div key={ph.house_path}>
                <strong>{ph.name}</strong>
                <span style={{ color: 'var(--fg-muted)' }}> · last backed up {ph.last_backup_at ? relTime(ph.last_backup_at) : 'not yet'}</span>
                <div className="mono" style={{ fontSize: 12, color: 'var(--fg-muted)' }}>
                  {ph.folders.length === 0 ? 'no folders chosen'
                    : ph.folders.map((f) => `${f.label}: ${f.files} file${f.files === 1 ? '' : 's'}, ${_pbSize(f.bytes)}`).join(' · ')}
                </div>
              </div>
            ))}
            <div style={{ fontSize: 12, display: 'flex', gap: 12, flexWrap: 'wrap' }}>
              <a href="#files/phone-backups">Photos and other files (Pictures › Phone backups)</a>
              <a href="#files/phone-backups/videos">Videos (Videos › Phone backups)</a>
            </div>
          </div>
        )}
        {admin ? (
          <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap', marginTop: 4 }}>
            <label htmlFor={`pb-limit-${person.id}`}>Limit</label>
            <input id={`pb-limit-${person.id}`} inputMode="decimal" placeholder={String(Math.round(me.limit_bytes / 1024 ** 3))}
                   value={draft} disabled={saving} onChange={(e) => setDraft(e.target.value)}
                   style={{ ..._cfgInput, width: 90 }}/>
            <span>GB</span>
            <Button icon="check" disabled={saving || !draftOk} onClick={() => save(Math.round(gb * 1024 ** 3))}>save</Button>
            {me.limit_set_by === 'admin' && (
              <Button icon="rotate-ccw" disabled={saving} onClick={() => save(null)}>use the default</Button>
            )}
            <span style={{ fontSize: 12, color: 'var(--fg-faint)', flexBasis: '100%' }}>
              The default is {data.default_rule}. A lower limit deletes nothing; new files wait.
            </span>
          </div>
        ) : (
          <div style={{ fontSize: 12, color: 'var(--fg-muted)' }}>An admin can change this limit.</div>
        )}
      </div>
    </div>
  );
};

window.PersonPhoneBackup = PersonPhoneBackup;
