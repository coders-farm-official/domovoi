/* Music → Tools (admin): Duplicates, Needs review, Cover art, Trash (V058),
 * and Music → Smart matching (SmartMatchingTab, at the end of this file).
 *
 * Every change here is behind one confirmation and goes to
 * /api/music/library-tools/* (web/backend/api/library_tools.py), which
 * takes the admin sign-in; Check song names goes to the re-match routes
 * (/api/music/library/enrich/rematch and /library/tag-changes, the
 * security tier). The Tools tab is only shown to a signed-in admin
 * (music.jsx), and Smart matching's actions only to a signed-in admin on
 * a set-up Domovoi, so nothing here is a control that can't do what it
 * says.
 */

const LT_SECTIONS = [
  { id: 'duplicates', label: 'Duplicates' },
  { id: 'review', label: 'Needs review' },
  { id: 'cover', label: 'Cover art' },
  { id: 'trash', label: 'Trash' },
];

const ltLen = (s) => (s == null ? '—' : fmtDur(s));

/* One confirmation dialog for every action on this tab: `title` says what
 * is about to happen, `children` what it means, `confirmLabel` names the
 * action (never "Delete": nothing here deletes a file). */
const LtConfirm = ({ ask, busy, onCancel, onConfirm }) => {
  if (!ask) return null;
  return (
    <div style={{ position: 'fixed', inset: 0, zIndex: 90, background: 'rgba(0,0,0,0.45)',
                  display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 16 }}
         onClick={busy ? undefined : onCancel}>
      <div role="dialog" aria-modal="true" aria-label={ask.title} onClick={(e) => e.stopPropagation()}
           style={{ width: ask.wide ? 'min(640px, 100%)' : 'min(480px, 100%)', background: 'var(--card)',
                    border: '1px solid var(--border)', borderRadius: 'var(--r-lg)',
                    boxShadow: 'var(--shadow-md), var(--inner-highlight)', overflow: 'hidden',
                    maxHeight: 'calc(100vh - 32px)', display: 'flex', flexDirection: 'column' }}>
        <div style={{ padding: '13px 16px', borderBottom: '1px solid var(--border-soft)' }}>
          <strong style={{ fontSize: 14 }}>{ask.title}</strong>
        </div>
        <div style={{ padding: '14px 16px', fontSize: 13, color: 'var(--fg-muted)',
                      display: 'flex', flexDirection: 'column', gap: 8, overflowY: 'auto', minHeight: 0 }}>
          {ask.body}
        </div>
        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, padding: '12px 16px',
                      borderTop: '1px solid var(--border-soft)', flexWrap: 'wrap' }}>
          <Button icon="x" disabled={busy} onClick={onCancel}>Cancel</Button>
          <Button variant="primary" icon={ask.icon || 'check'} disabled={busy} onClick={onConfirm}>
            {busy ? 'Working…' : ask.confirmLabel}
          </Button>
        </div>
      </div>
    </div>
  );
};

/* The pending-confirmation state: `ask({title, body, confirmLabel, run})`. */
const useLtConfirm = () => {
  const [pending, setPending] = React.useState(null);
  const [busy, setBusy] = React.useState(false);
  const confirm = async () => {
    if (!pending) return;
    setBusy(true);
    try { await pending.run(); } finally { setBusy(false); setPending(null); }
  };
  const node = <LtConfirm ask={pending} busy={busy}
                          onCancel={() => { if (!busy) setPending(null); }} onConfirm={confirm}/>;
  return { ask: setPending, node };
};

const useLtLoad = (path) => {
  const [data, setData] = React.useState(null);
  const [error, setError] = React.useState(null);
  const load = React.useCallback(async () => {
    try { setData(await apiGet(path)); setError(null); }
    catch (e) { setError(e); }
  }, [path]);
  React.useEffect(() => { load(); }, [load]);
  return { data, error, reload: load };
};

const LtState = ({ q, empty }) => {
  if (q.error) return <Empty glyph="sleeping" title="couldn't load" sub={apiErrorText(q.error)}
                             action={<Button icon="refresh-cw" onClick={q.reload}>retry</Button>}/>;
  if (!q.data) return <div style={{ padding: 16, color: 'var(--fg-muted)' }}>Loading…</div>;
  return empty || null;
};

/* ---- Duplicates ------------------------------------------- */

const LtDupGroup = ({ g, onMove, onKeepBoth }) => {
  const [keep, setKeep] = React.useState(g.best_id);
  const others = g.members.filter(m => m.id !== keep).length;
  return (
    <div style={{ padding: '12px 16px', borderBottom: '1px solid var(--border-soft)' }}>
      <div style={{ fontSize: 12, color: 'var(--fg-muted)', marginBottom: 6 }}>{g.label}</div>
      {g.members.map(m => (
        <label key={m.id} style={{ display: 'grid', gridTemplateColumns: 'auto 40px 1fr', gap: 10,
                                   alignItems: 'center', padding: '6px 0', cursor: 'pointer' }}>
          <input type="radio" name={`keep-${g.key}`} checked={keep === m.id}
                 onChange={() => setKeep(m.id)} aria-label={`keep ${m.title || m.path}`}/>
          <CoverArt src={libraryCoverUrl(m.id, undefined, 40)} size={40}/>
          <div style={{ minWidth: 0 }}>
            <div style={{ fontWeight: 500, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
              {m.title || '(no title)'}{m.artist ? ` — ${m.artist}` : ''}
              {m.id === g.best_id && <span style={{ marginLeft: 6 }}><Pill tone="ok">best copy</Pill></span>}
            </div>
            <div className="mono" style={{ fontSize: 11, color: 'var(--fg-muted)', overflowWrap: 'anywhere' }}>
              {ltLen(m.duration_sec)} · {m.bitrate_kbps ? `${m.bitrate_kbps} kbps` : 'bitrate unknown'}
              {' · '}{m.identity}{m.has_art ? ' · has art' : ''}
              {m.playlists ? ` · in ${m.playlists} playlist${m.playlists === 1 ? '' : 's'}` : ''}
              {m.missing ? ' · file missing' : ''}
              <div>{m.path}</div>
            </div>
          </div>
        </label>
      ))}
      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginTop: 6 }}>
        <Button variant="primary" icon="archive" onClick={() => onMove(g, keep)}>
          Move {others} other cop{others === 1 ? 'y' : 'ies'} to trash
        </Button>
        <Button icon="copy" onClick={() => onKeepBoth(g)}>Keep {g.members.length === 2 ? 'both' : 'all'}</Button>
      </div>
    </div>
  );
};

const LtDuplicates = ({ fire, confirm }) => {
  const q = useLtLoad('/api/music/library-tools/duplicates');
  const groups = (q.data && q.data.groups) || [];
  const onMove = (g, keep) => {
    const kept = g.members.find(m => m.id === keep);
    const n = g.members.length - 1;
    confirm.ask({
      title: `Move ${n} other cop${n === 1 ? 'y' : 'ies'} to the trash?`,
      confirmLabel: 'Move to trash', icon: 'archive',
      body: (<>
        <div>Keeping “{kept.title || kept.path}” ({ltLen(kept.duration_sec)}).</div>
        <div>The other files move to the trash folder inside your music folder. Their playlist
          places, favourite and listening history move to the copy you keep. Nothing is deleted:
          Tools → Trash puts a copy back.</div>
      </>),
      run: async () => {
        try {
          const r = await apiPost('/api/music/library-tools/duplicates/resolve',
            { keep_id: keep, member_ids: g.members.map(m => m.id) });
          fire(r.failed && r.failed.length
            ? `moved ${r.moved.length}; ${r.failed.length} not moved: ${r.failed[0].reason}`
            : `moved ${r.moved.length} to the trash`);
        } catch (e) { reportMutationFailure(fire, 'move to trash', e); }
        q.reload();
      },
    });
  };
  const onKeepBoth = (g) => confirm.ask({
    title: 'Keep every copy?', confirmLabel: 'Keep them', icon: 'copy',
    body: <div>This group won't be shown again, unless a copy is added to it or leaves it.</div>,
    run: async () => {
      try { await apiPost('/api/music/library-tools/duplicates/keep-both', { member_ids: g.members.map(m => m.id) }); }
      catch (e) { reportMutationFailure(fire, 'keep both', e); }
      q.reload();
    },
  });
  if (!q.data || q.error) return <LtState q={q}/>;
  if (!groups.length) return <Empty glyph="sleeping" title="no duplicates"
                                    sub={q.data.kept ? `${q.data.kept} group${q.data.kept === 1 ? '' : 's'} you chose to keep` : 'every song is in the library once'}/>;
  return (
    <div>
      <div style={{ padding: '10px 16px', fontSize: 12, color: 'var(--fg-muted)' }}>
        {q.data.total} group{q.data.total === 1 ? '' : 's'} of songs the library has more than once
        (same MusicBrainz recording, or same artist and title). The best copy is chosen for you:
        the highest bitrate, then identified over tagged over untagged, then the one with cover art.
      </div>
      {groups.map(g => <LtDupGroup key={g.key} g={g} onMove={onMove} onKeepBoth={onKeepBoth}/>)}
    </div>
  );
};

/* ---- Needs review ----------------------------------------- */

const LT_REASON = {
  disagreed: 'Song recognition found a song whose names don’t match this file’s, so it kept the file’s names.',
  low_confidence: 'Song recognition wasn’t sure enough to rename it.',
};

/* "Edit names" on a Needs review song (Smart matching): the names typed
 * here are saved like the track drawer's edit (PATCH, outcome `manual`, so
 * song recognition never renames it), then the song leaves the list (its
 * review is marked decided: the skip route, which changes no names). */
const LtReviewEdit = ({ it, fire, onDone, onCancel }) => {
  const [title, setTitle] = React.useState(it.title || '');
  const [artist, setArtist] = React.useState(it.artist || '');
  const [album, setAlbum] = React.useState(it.album || '');
  const [busy, setBusy] = React.useState(false);
  const save = async () => {
    if (!title.trim()) return;
    setBusy(true);
    try {
      await apiPatch(`/api/music/library/${it.track_id}`,
        { title: title.trim(), artist: artist.trim() || null, album: album.trim() || null });
      try { await apiPost(`/api/music/library-tools/review/${it.track_id}/skip`); }
      catch { /* the names are saved; the row may already be decided */ }
      fire('names saved');
      onDone();
    } catch (e) { reportMutationFailure(fire, 'save', e, { kept: true }); }
    finally { setBusy(false); }
  };
  const field = (label, value, set) => (
    <label className="lt-edit-field">
      <span>{label}</span>
      <input className="sn-search" value={value} onChange={e => set(e.target.value)} aria-label={label}/>
    </label>
  );
  return (
    <div className="lt-edit">
      {field('title', title, setTitle)}
      {field('artist', artist, setArtist)}
      {field('album', album, setAlbum)}
      <div className="lt-edit-acts">
        <Button variant="primary" icon="check" disabled={busy || !title.trim()} onClick={save}>
          {busy ? 'Saving…' : 'Save names'}</Button>
        <Button icon="x" disabled={busy} onClick={onCancel}>Cancel</Button>
      </div>
    </div>
  );
};

// `onChanged`: after an action, so the tab's counts (needs review, by
// hand) are read again (MUS-22: they stayed as they were after Edit
// names; library.indexer.changed leaves song recognition out on purpose).
const LtReview = ({ fire, confirm, allowEdit = false, onChanged = null }) => {
  const q = useLtLoad('/api/music/library-tools/review');
  const reload = () => { q.reload(); if (onChanged) onChanged(); };
  const items = (q.data && q.data.items) || [];
  const [editing, setEditing] = React.useState(null);
  const apply = (it, i) => {
    const c = it.candidates[i];
    confirm.ask({
      title: `Rename to “${c.title || '?'}”?`, confirmLabel: 'Apply',
      body: (<>
        <div>“{it.title || it.file}”{it.artist ? ` by ${it.artist}` : ''} becomes “{c.title}”
          {c.artist ? ` by ${c.artist}` : ''}{c.album ? `, on ${c.album}` : ''}.</div>
        <div>Like an edit by hand: song recognition won't change it again. Its year and genre
          are then looked up for the new song.</div>
      </>),
      run: async () => {
        try { await apiPost(`/api/music/library-tools/review/${it.track_id}/apply`, { index: i }); fire('renamed'); }
        catch (e) { reportMutationFailure(fire, 'apply', e); }
        reload();
      },
    });
  };
  const skip = (it) => confirm.ask({
    title: 'Keep the file’s own names?', confirmLabel: 'Skip', icon: 'x',
    body: <div>“{it.title || it.file}” keeps its names and leaves this list.</div>,
    run: async () => {
      try { await apiPost(`/api/music/library-tools/review/${it.track_id}/skip`); }
      catch (e) { reportMutationFailure(fire, 'skip', e); }
      reload();
    },
  });
  if (!q.data || q.error) return <LtState q={q}/>;
  if (!items.length) return <Empty glyph="sleeping" title="nothing to review"
                                   sub="songs recognition wasn't sure about show up here"/>;
  return (
    <div>
      {items.map(it => (
        <div key={it.track_id} style={{ padding: '12px 16px', borderBottom: '1px solid var(--border-soft)' }}>
          <div style={{ fontWeight: 500, overflowWrap: 'anywhere' }}>
            {it.title || it.file}{it.artist ? ` — ${it.artist}` : ''}
          </div>
          <div className="mono" style={{ fontSize: 11, color: 'var(--fg-muted)', overflowWrap: 'anywhere' }}>
            {ltLen(it.duration_sec)}{it.album ? ` · ${it.album}` : ''} · {it.file}
          </div>
          <div style={{ fontSize: 12, color: 'var(--fg-muted)', margin: '4px 0 8px' }}>{LT_REASON[it.reason] || ''}</div>
          {it.candidates.map((c, i) => (
            <div key={i} style={{ display: 'grid', gridTemplateColumns: '1fr auto', gap: 10, alignItems: 'center',
                                  padding: '6px 0', borderTop: '1px dashed var(--border-soft)' }}>
              <div style={{ minWidth: 0 }}>
                <div style={{ overflowWrap: 'anywhere' }}>{c.title || '?'}{c.artist ? ` — ${c.artist}` : ''}</div>
                <div className="mono" style={{ fontSize: 11, color: 'var(--fg-muted)' }}>
                  {c.album ? `${c.album} · ` : ''}{ltLen(c.length_sec)}
                  {c.score != null ? ` · score ${Math.round(c.score * 100)}%` : ''}
                  {c.sources != null ? ` · ${c.sources} submission${c.sources === 1 ? '' : 's'}` : ''}
                  {c.source === 'shazam' ? ' · from Shazam' : ''}
                </div>
              </div>
              <Button icon="check" onClick={() => apply(it, i)}>Apply</Button>
            </div>
          ))}
          {editing === it.track_id
            ? <LtReviewEdit it={it} fire={fire} onCancel={() => setEditing(null)}
                            onDone={() => { setEditing(null); reload(); }}/>
            : (
              <div className="lt-review-acts" style={{ marginTop: 6, display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                <Button icon="x" onClick={() => skip(it)}>Skip</Button>
                {allowEdit && <Button icon="pencil" onClick={() => setEditing(it.track_id)}>Edit names</Button>}
              </div>
            )}
        </div>
      ))}
    </div>
  );
};

/* ---- Cover art -------------------------------------------- */

const LT_COVER_STATE = {
  written: 'written into the file', cached: 'shown from Domovoi’s copy', skipped: 'not written',
};

/* Check files: the MP3 files Domovoi wrote a cover into whose tag now lacks
 * a name the library has (the writer's fault before 1.5.0). The check runs
 * on the server as one job (a second press shows the running one), reads
 * the files and changes nothing, so it has no confirmation. Its list is
 * split by what the library can prove: lost from the tag, never in the
 * tag, or can't tell (domovoi/cover_art_check.py, "Lost, or never there"),
 * each grouped by folder, folders closed until opened (a folder's rows are
 * drawn only then, LT_CC_PAGE at a time).
 *
 * Put names back (a one-off repair, owner decision 2026-11-30): the ticked
 * files get the library's title, artist and album appended to their tag
 * (domovoi/cover_art_names.py), after ONE confirmation that lists every
 * name per file, from the server's plan (POST .../names/preview). It runs
 * as one paced job; each file and each run has an Undo. */
const LT_FIELD = { title: 'title', artist: 'artist', album: 'album', year: 'year', genre: 'genre' };
const LT_CHECK = '/api/music/library-tools/cover-art/check';
const LT_NAMES = '/api/music/library-tools/cover-art/names';
const LT_CC_PAGE = 200;          // rows drawn at once in an open folder
const LT_CC_WRITTEN = ['title', 'artist', 'album'];

const LT_CC_GROUPS = [
  { id: 'lost', label: 'Lost from the tag',
    sub: 'The file’s tag had these names and doesn’t now.' },
  { id: 'never', label: 'Never in the tag',
    sub: 'The file’s ID3v2 tag didn’t have these names before Domovoi’s cover write. The library got them elsewhere: the file name, song recognition, an edit, or an old ID3v1 tag at the end of the file.' },
  { id: 'unknown', label: 'Can’t tell',
    sub: 'Domovoi didn’t record where these names came from: the tag, the file name or song recognition.' },
];
const LT_CC_GROUP_WORD = { lost: 'lost from the tag', never: 'never in the tag', unknown: 'can’t tell' };

/* Why, per name ("group:reason" from the check), as a count line. */
const LT_CC_REASON = {
  'lost:original_tag': 'in the kept original tag',
  'lost:read_from_tag': 'read from the file’s tag',
  'lost:not_file_name': 'not in the file name',
  'never:no_tag': 'in files that had no tag',
  'never:original_tag': 'not in the kept original tag',
  'unknown:file_name': 'also in the file name',
  'unknown:renamed': 'set by song recognition or an edit',
  'unknown:plugin': 'from a plugin',
  'unknown:id3v1': 'also in the file’s ID3v1 tag',
  'unknown:musicbrainz': 'albums MusicBrainz may have filled in',
  'unknown:unreadable': 'in tags that don’t read',
};

const ltPlural = (n, one, many) => `${n} ${n === 1 ? one : (many || `${one}s`)}`;
const ltBase = (path) => String(path || '').split('/').pop();
const ltFolderName = (f) => (f === '.' ? 'top of the music folder' : f);
const ltCcPickable = (it) => /\.mp3$/i.test(it.path) && !it.problem
  && it.missing.some(n => LT_CC_WRITTEN.includes(n) && String(it.library[n] || '').trim()
                          && !(it.empty_frames || []).includes(n));

/* A checkbox that can show "some" (aria-checked mixed). */
const LtTick = ({ checked, some, disabled, onChange, label }) => {
  const ref = React.useRef(null);
  React.useEffect(() => { if (ref.current) ref.current.indeterminate = !!some && !checked; }, [some, checked]);
  return <input ref={ref} type="checkbox" checked={checked} disabled={disabled}
                onChange={(e) => onChange(e.target.checked)} aria-label={label}/>;
};

const LtCcRow = ({ it, group, picked, onPick }) => {
  const pickable = ltCcPickable(it);
  const kept = it.original_tag ? 'Whole original tag kept' : it.picture_snapshot ? 'Original pictures kept' : null;
  return (
    <div className="cc-row">
      <span className="cc-tick">
        <LtTick checked={picked} disabled={!pickable} onChange={onPick}
                label={pickable ? `put names back into ${ltBase(it.path)}` : `${ltBase(it.path)}: nothing to put back`}/>
      </span>
      <div style={{ minWidth: 0 }}>
        <div className="mono cc-path">
          {ltBase(it.path)}
          {kept && <span role="img" aria-label={kept} title={kept} className="cc-kept">
            <Icon name={it.original_tag ? 'file-check' : 'image'} size={12}/></span>}
        </div>
        <div className="cc-names">
          {it.missing.map((n, i) => {
            const g = it.names && it.names[n] ? it.names[n].group : group;
            return (
              <span key={n}>{i ? ' · ' : ''}{LT_FIELD[n] || n} “{it.library[n]}”
                {g !== group && <span className="cc-aside"> ({LT_CC_GROUP_WORD[g] || g})</span>}
              </span>
            );
          })}
          {it.lost_frames.length > 0 && <span>{it.missing.length ? ' · ' : ''}gone from the kept original tag: {it.lost_frames.join(', ')}</span>}
          {it.problem && <span className="cc-aside"> ({it.problem})</span>}
        </div>
      </div>
    </div>
  );
};

const LtCcFolder = ({ id, group, folder, count, rows, sel, setPicked }) => {
  const [open, setOpen] = React.useState(false);
  const [shown, setShown] = React.useState(LT_CC_PAGE);
  const pickable = rows.filter(ltCcPickable).map(it => it.track_id);
  const nSel = pickable.filter(t => sel.has(t)).length;
  return (
    <div className="cc-folder">
      <div className="cc-folder-head">
        <span className="cc-tick">
          <LtTick checked={pickable.length > 0 && nSel === pickable.length} some={nSel > 0}
                  disabled={!pickable.length} onChange={(on) => setPicked(pickable, on)}
                  label={`select all in ${ltFolderName(folder)}`}/>
        </span>
        <button type="button" className="cc-disclose" aria-expanded={open} aria-controls={id}
                onClick={() => setOpen(o => !o)}>
          <Icon name={open ? 'chevron-down' : 'chevron-right'} size={14}/>
          <span className="mono cc-folder-name">{ltFolderName(folder)}</span>
          <span className="cc-count">{count}{nSel ? ` · ${nSel} ticked` : ''}</span>
        </button>
      </div>
      {open && (
        <div id={id}>
          {rows.slice(0, shown).map(it => (
            <LtCcRow key={it.track_id} it={it} group={group} picked={sel.has(it.track_id)}
                     onPick={(on) => setPicked([it.track_id], on)}/>
          ))}
          {rows.length > shown && (
            <div className="cc-more">
              <Button icon="chevrons-down" onClick={() => setShown(s => s + LT_CC_PAGE)}>
                Show {Math.min(LT_CC_PAGE, rows.length - shown)} more of {rows.length}</Button>
            </div>
          )}
          {rows.length < count && <div className="cc-more cc-aside">
            {rows.length} of {count} listed: the list stops at 1000 files.</div>}
        </div>
      )}
    </div>
  );
};

/* The confirmation's body: the plan from the server, every name per file. */
const LtCcPlan = ({ p }) => {
  const byFolder = {};
  p.files.forEach(f => { (byFolder[f.folder] = byFolder[f.folder] || []).push(f); });
  const reasons = {};
  p.left_out.forEach(x => { reasons[x.reason] = (reasons[x.reason] || 0) + 1; });
  const ng = p.name_groups || {};
  return (<>
    <div>Only the title, artist and album, added to each file’s tag. Nothing already in a tag is
      replaced. You can undo each file, or the whole run.</div>
    <div className="mono">
      Files: {p.groups.lost} lost from the tag · {p.groups.never} never in the tag · {p.groups.unknown} can’t tell
    </div>
    {p.maybe_new > 0 && <div style={{ color: 'var(--warn-ink)' }}>
      For some files this adds names their tag never had: {ltPlural(ng.never || 0, 'name')} {ng.never === 1 ? 'was' : 'were'} never
      in the tag, and for {ltPlural(ng.unknown || 0, 'name')} Domovoi can’t tell.</div>}
    <div className="cc-plan" tabIndex={0} aria-label="names to put back, by folder">
      {p.folders.map(fo => (
        <div key={fo.folder} className="cc-plan-folder">
          <div className="cc-plan-head mono">{ltFolderName(fo.folder)} · {ltPlural(fo.count, 'file')}</div>
          {byFolder[fo.folder].map(f => (
            <div key={f.track_id} className="cc-plan-file">
              <span className="mono">{ltBase(f.path)}</span>
              {': '}{Object.entries(f.names).map(([n, v]) => `${LT_FIELD[n] || n} “${v}”`).join(' · ')}
            </div>
          ))}
        </div>
      ))}
    </div>
    <div><strong>{ltPlural(p.names, 'name')} into {ltPlural(p.total, 'file')}</strong> in {ltPlural(p.folders.length, 'folder')}.</div>
    {p.left_out.length > 0 && <div>
      {ltPlural(p.left_out.length, 'ticked file')} left out: {Object.entries(reasons).map(([r, n]) => `${n} ${r}`).join(' · ')}.</div>}
  </>);
};

/* The names job (a run, or the undo of one) and the runs so far. */
const LtCcNames = ({ fire, confirm, names, reload }) => {
  const [undone, setUndone] = React.useState(() => new Set());
  const [open, setOpen] = React.useState(false);
  const [shown, setShown] = React.useState(LT_CC_PAGE);
  if (!names) return null;
  const job = names.job || {};
  const runs = names.runs || [];
  const undoRun = (run) => confirm.ask({
    title: `Take out the names this run added?`, confirmLabel: 'Undo all from this run', icon: 'rotate-ccw',
    body: <div>{ltPlural(run.files - run.undone, 'file')} get{run.files - run.undone === 1 ? 's' : ''} its
      tag back as it was before the run (only the added names come out of a tag that was changed since).
      One file at a time, with progress.</div>,
    run: async () => {
      try { await apiPost(`${LT_NAMES}/undo-run`, { run_id: run.run_id }); }
      catch (e) { reportMutationFailure(fire, 'undo the run', e); }
      reload();
    },
  });
  const undoOne = (r) => confirm.ask({
    title: 'Take the names back out of this file?', confirmLabel: 'Undo', icon: 'rotate-ccw',
    body: <div><span className="mono">{ltBase(r.path)}</span> gets its tag back as it was before
      (only the added names come out, if the tag was changed since).</div>,
    run: async () => {
      try {
        await apiPost(`${LT_NAMES}/${r.track_id}/undo`);
        setUndone(s => new Set(s).add(r.track_id));
        fire('names taken out');
      } catch (e) { reportMutationFailure(fire, 'undo', e); }
      reload();
    },
  });
  const running = job.state === 'running';
  const results = job.results || [];
  const c = job.counts || {};
  const reasons = {};
  results.filter(r => r.reason).forEach(r => { reasons[r.reason] = (reasons[r.reason] || 0) + 1; });
  const thisRun = runs.find(r => r.run_id === job.run_id);
  const earlier = runs.filter(r => r.run_id !== job.run_id && r.undone < r.files);
  return (
    <div className="cc-job">
      {running && <div className="mono" role="status">
        {job.kind === 'undo' ? 'Taking names out…' : 'Putting names back…'} {job.done} of {job.total}</div>}
      {job.state === 'failed' && <div style={{ color: 'var(--err-ink)' }}>{job.error}</div>}
      {job.state === 'done' && (<>
        <div className="mono" role="status">
          {job.kind === 'undo'
            ? `Names taken out of ${ltPlural(c.undone || 0, 'file')}`
            : `Names put back into ${ltPlural(c.written || 0, 'file')}`}
          {c.skipped ? ` · ${c.skipped} skipped` : ''}{c.failed ? ` · ${c.failed} failed` : ''}
        </div>
        {Object.keys(reasons).length > 0 && <div className="cc-aside">
          {Object.entries(reasons).map(([r, n]) => `${r} (${n})`).join(' · ')}</div>}
        {job.kind === 'write' && <div className="cc-aside">Check files again to see what’s left.</div>}
        <div className="cc-actions">
          {job.kind === 'write' && thisRun && thisRun.undone < thisRun.files &&
            <Button icon="rotate-ccw" onClick={() => undoRun(thisRun)}>Undo all from this run</Button>}
          {results.length > 0 && <button type="button" className="cc-disclose" aria-expanded={open}
                                         aria-controls="cc-run-files" onClick={() => setOpen(o => !o)}>
            <Icon name={open ? 'chevron-down' : 'chevron-right'} size={14}/>
            <span>Files in this {job.kind === 'undo' ? 'undo' : 'run'}</span>
            <span className="cc-count">{results.length}</span>
          </button>}
        </div>
        {open && <div id="cc-run-files">
          {results.slice(0, shown).map(r => (
            <div key={r.track_id} className="cc-row cc-row-acts">
              <div style={{ minWidth: 0 }}>
                <div className="mono cc-path">{r.path}</div>
                <div className="cc-names">{r.outcome}{r.fields.length ? `: ${r.fields.join(', ')}` : ''}
                  {r.reason ? ` (${r.reason})` : ''}</div>
              </div>
              {job.kind === 'write' && r.outcome === 'written' && !undone.has(r.track_id)
                ? <Button icon="rotate-ccw" onClick={() => undoOne(r)}>Undo</Button> : <span/>}
            </div>
          ))}
          {results.length > shown && <div className="cc-more">
            <Button icon="chevrons-down" onClick={() => setShown(s => s + LT_CC_PAGE)}>Show more</Button></div>}
        </div>}
      </>)}
      {!running && earlier.map(r => (
        <div key={r.run_id} className="cc-run">
          <span>Names put back {relTime(r.at ? new Date(r.at * 1000).toISOString() : null)}:
            {' '}{ltPlural(r.files, 'file')}{r.undone ? `, ${r.undone} undone` : ''}</span>
          <Button icon="rotate-ccw" onClick={() => undoRun(r)}>Undo all from this run</Button>
        </div>
      ))}
    </div>
  );
};

const LtCoverCheck = ({ fire, confirm }) => {
  const [job, setJob] = React.useState(null);
  const [error, setError] = React.useState(null);
  const [names, setNames] = React.useState(null);
  const [sel, setSel] = React.useState(() => new Set());
  const running = job && job.state === 'running';
  const namesRunning = names && names.job && names.job.state === 'running';
  const loadNames = React.useCallback(async () => {
    try { setNames(await apiGet(LT_NAMES)); } catch { /* shown by the next action */ }
  }, []);
  React.useEffect(() => {
    let live = true;
    apiGet(LT_CHECK).then(j => { if (live) setJob(j); }).catch(() => {});
    loadNames();
    return () => { live = false; };
  }, [loadNames]);
  React.useEffect(() => {
    if (!running) return undefined;
    const t = setTimeout(async () => {
      try { setJob(await apiGet(LT_CHECK)); setError(null); }
      catch (e) { setError(e); }
    }, 1500);
    return () => clearTimeout(t);
  }, [job, running]);
  React.useEffect(() => {
    if (!namesRunning) return undefined;
    const t = setTimeout(loadNames, 1500);
    return () => clearTimeout(t);
  }, [names, namesRunning, loadNames]);
  const start = async () => {
    setError(null);
    setSel(new Set());
    try { setJob(await apiPost(LT_CHECK)); }
    catch (e) { setError(e); }
  };
  const d = job && job.state === 'done' ? job.result : null;
  const items = (d && d.items) || [];
  const pickable = React.useMemo(() => items.filter(ltCcPickable).map(it => it.track_id), [items]);
  const setPicked = (ids, on) => setSel(s => {
    const n = new Set(s);
    ids.forEach(t => (on ? n.add(t) : n.delete(t)));
    return n;
  });
  const putBack = async () => {
    let plan;
    try { plan = await apiPost(`${LT_NAMES}/preview`, { track_ids: [...sel] }); }
    catch (e) { reportMutationFailure(fire, 'put names back', e); return; }
    if (!plan.total) { fire('none of the ticked files has a name to put back'); return; }
    confirm.ask({
      title: `Put ${ltPlural(plan.names, 'name')} back into ${ltPlural(plan.total, 'file')}?`,
      confirmLabel: 'Put names back', icon: 'file-pen', wide: true,
      body: <LtCcPlan p={plan}/>,
      run: async () => {
        try {
          await apiPost(LT_NAMES, { track_ids: plan.files.map(f => f.track_id), digest: plan.digest });
          setSel(new Set());
        } catch (e) {
          // The server rebuilt the plan and it isn't the one confirmed.
          if (e && e.status === 409 && /list changed/.test(String(e.message))) fire('The list changed; review it again.');
          else reportMutationFailure(fire, 'put names back', e);
        }
        loadNames();
      },
    });
  };
  const byGroup = {};
  items.forEach(it => {
    const g = (byGroup[it.group] = byGroup[it.group] || {});
    (g[it.folder] = g[it.folder] || []).push(it);
  });
  const kept = (d && d.kept) || {};
  const nSel = pickable.filter(t => sel.has(t)).length;
  return (
    <div className="cc">
      <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
        <Button icon="search" disabled={running} onClick={start}>
          {running ? `Checking… ${job.done} of ${job.total || '?'}` : 'Check files'}
        </Button>
        <span style={{ color: 'var(--fg-muted)', flex: '1 1 240px', display: 'inline-flex', alignItems: 'center', gap: 4 }}>
          <span>Lists MP3 files whose tags were damaged by older cover-art writes.</span>
          <InfoTip label="About this check">
            Before 1.5.0, writing a cover could drop tag frames from some MP3 files. The check lists
            the files Domovoi wrote into whose tag lacks a title, artist, album, year or genre the
            library has, and splits them by what Domovoi can prove: the tag had the name, the tag
            never had it (it came from the file name or song recognition), or it can’t tell. The
            check only reads. Lost lyrics, ReplayGain or chapters from before 1.5.0 can’t be
            detected: only a backup shows those. Put names back writes the library’s title, artist
            and album into the files you tick, after one confirmation, with Undo.
          </InfoTip>
        </span>
      </div>
      {(error || (job && job.state === 'failed')) && <div style={{ marginTop: 8, color: 'var(--err-ink)' }}>
        The check didn't finish: {error ? String(error.message || error) : job.error}</div>}
      {d && (
        <div style={{ marginTop: 10 }}>
          <div className="mono">
            {d.checked} checked · {d.suspects} with a loss
            {d.missing_files ? ` · ${d.missing_files} not found` : ''}
            {d.unreadable ? ` · ${d.unreadable} with a tag that doesn't read` : ''}
          </div>
          {d.suspects === 0
            ? <div style={{ marginTop: 6, color: 'var(--fg-muted)' }}>No file Domovoi wrote shows a loss it can detect.</div>
            : (
              <div style={{ marginTop: 6, display: 'flex', flexDirection: 'column', gap: 8 }}>
                <div className="cc-aside">
                  {kept.pictures ? `Original pictures kept for ${ltPlural(kept.pictures, 'file')}. ` : ''}
                  {kept.original_tag ? `Whole original tag kept for ${ltPlural(kept.original_tag, 'file')}. ` : ''}
                  {kept.none ? `Nothing kept for ${ltPlural(kept.none, 'file')}. ` : ''}
                  Cover Undo is per file, in the list below.
                </div>
                <div className="cc-bar">
                  <label className="cc-all">
                    <LtTick checked={pickable.length > 0 && nSel === pickable.length} some={nSel > 0}
                            disabled={!pickable.length || namesRunning}
                            onChange={(on) => setPicked(pickable, on)} label="select all"/>
                    <span>Select all</span>
                  </label>
                  <Button variant="primary" icon="file-pen" disabled={!nSel || namesRunning} onClick={putBack}>
                    Put names back{nSel ? ` (${nSel})` : ''}…</Button>
                </div>
                <LtCcNames fire={fire} confirm={confirm} names={names} reload={loadNames}/>
                {LT_CC_GROUPS.map(g => {
                  const n = (d.groups || {})[g.id] || 0;
                  if (!n) return null;
                  const folders = (d.group_folders || []).filter(f => f.group === g.id);
                  const why = Object.entries(d.reasons || {}).filter(([k]) => k.startsWith(`${g.id}:`));
                  return (
                    <section key={g.id} className="cc-group" aria-label={g.label}>
                      <h4 className="cc-group-title">{g.label} <span className="cc-count">{n}</span></h4>
                      <div className="cc-aside">{g.sub}</div>
                      {why.length > 0 && <div className="cc-aside">
                        Names: {why.map(([k, c]) => `${c} ${LT_CC_REASON[k] || k.split(':')[1]}`).join(' · ')}</div>}
                      {folders.map((f, i) => (
                        <LtCcFolder key={f.folder} id={`cc-${g.id}-${i}`} group={g.id} folder={f.folder}
                                    count={f.count} rows={(byGroup[g.id] || {})[f.folder] || []}
                                    sel={sel} setPicked={setPicked}/>
                      ))}
                    </section>
                  );
                })}
                {d.truncated && <div className="cc-aside">
                  The first {d.items.length} of {d.suspects} files are listed; the counts cover them all.</div>}
              </div>
            )}
        </div>
      )}
      {!d && <LtCcNames fire={fire} confirm={confirm} names={names} reload={loadNames}/>}
    </div>
  );
};

const LtCover = ({ fire, confirm }) => {
  const q = useLtLoad('/api/music/library-tools/cover-art');
  const d = q.data;
  const undo = (it) => confirm.ask({
    title: 'Undo this cover?', confirmLabel: 'Undo', icon: 'rotate-ccw',
    body: <div>{it.state === 'written'
      ? (it.had_art ? 'The file gets its own pictures back, as they were before Domovoi changed it (its whole original tag, if nothing changed it since).'
                    : 'The picture Domovoi added is taken out of the file again.')
      : 'Domovoi stops showing its copy of the cover.'} Domovoi won't add a cover to this song again.</div>,
    run: async () => {
      try { await apiPost(`/api/music/library-tools/cover-art/${it.track_id}/undo`); fire('cover undone'); }
      catch (e) { reportMutationFailure(fire, 'undo', e); }
      q.reload();
    },
  });
  if (!d || q.error) return <LtState q={q}/>;
  const c = d.counts || {};
  return (
    <div>
      <div style={{ padding: '10px 16px', fontSize: 12, color: 'var(--fg-muted)' }}>
        {d.enabled
          ? `Covers come from the Cover Art Archive for songs Domovoi has identified (${d.mode === 'add_missing' ? 'only files with no art' : 'replacing the art files have'}). MP3 and FLAC files get the picture written in; other kinds of file show Domovoi's own copy. Settings → Advanced → Library changes this.`
          : 'Cover art from the Cover Art Archive is off (Settings → Advanced → Library).'}
        <div className="mono" style={{ marginTop: 4 }}>
          {c.written || 0} written · {c.cached || 0} Domovoi's copy · {c.same || 0} already right
          · {c.no_art || 0} no art available · {c.skipped || 0} not written · {c.undone || 0} undone
        </div>
      </div>
      <LtCoverCheck fire={fire} confirm={confirm}/>
      {(d.items || []).map(it => (
        <div key={it.track_id} style={{ display: 'grid', gridTemplateColumns: '40px 1fr auto', gap: 10,
                                        alignItems: 'center', padding: '8px 16px', borderTop: '1px solid var(--border-soft)' }}>
          <CoverArt src={libraryCoverUrl(it.track_id, it.cover_v, 40)} size={40}/>
          <div style={{ minWidth: 0 }}>
            <div style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
              {it.title || '?'}{it.artist ? ` — ${it.artist}` : ''}
            </div>
            <div style={{ fontSize: 11, color: 'var(--fg-muted)', overflowWrap: 'anywhere' }}>
              {LT_COVER_STATE[it.state] || it.state}{it.note && it.state === 'skipped' ? `: ${it.note}` : ''}
            </div>
          </div>
          {it.state !== 'skipped' ? <Button icon="rotate-ccw" onClick={() => undo(it)}>Undo</Button> : <span/>}
        </div>
      ))}
    </div>
  );
};

/* ---- Trash ------------------------------------------------ */

const LtTrash = ({ fire, confirm }) => {
  const q = useLtLoad('/api/music/library-tools/trash');
  const items = (q.data && q.data.items) || [];
  const restore = (it) => confirm.ask({
    title: 'Put this copy back?', confirmLabel: 'Restore', icon: 'rotate-ccw',
    body: <div>“{it.title || it.path}” moves back to {it.path} and into the library again
      (not into the playlists it was in).</div>,
    run: async () => {
      try { await apiPost(`/api/music/library-tools/trash/${it.id}/restore`); fire('restored'); }
      catch (e) { reportMutationFailure(fire, 'restore', e); }
      q.reload();
    },
  });
  if (!q.data || q.error) return <LtState q={q}/>;
  if (!items.length) return <Empty glyph="sleeping" title="the trash is empty"
                                   sub="copies the duplicates finder moves wait here"/>;
  return (
    <div>
      <div style={{ padding: '10px 16px', fontSize: 12, color: 'var(--fg-muted)' }}>
        The files are in the “{q.data.folder}” folder inside your music folder. Empty it with
        a file manager when you're sure.
      </div>
      {items.map(it => (
        <div key={it.id} style={{ display: 'grid', gridTemplateColumns: '1fr auto', gap: 10, alignItems: 'center',
                                  padding: '8px 16px', borderTop: '1px solid var(--border-soft)' }}>
          <div style={{ minWidth: 0 }}>
            <div style={{ overflowWrap: 'anywhere' }}>{it.title || it.path}{it.artist ? ` — ${it.artist}` : ''}</div>
            <div className="mono" style={{ fontSize: 11, color: 'var(--fg-muted)', overflowWrap: 'anywhere' }}>
              {it.path}{it.moved_at ? ` · moved ${relTime(it.moved_at)}` : ''}{it.in_trash ? '' : ' · no longer in the trash'}
            </div>
          </div>
          {it.in_trash ? <Button icon="rotate-ccw" onClick={() => restore(it)}>Restore</Button> : <span/>}
        </div>
      ))}
    </div>
  );
};

/* ---- Song names: the re-match, without curl ---------------
 *
 * "Check song names" runs the re-match's dry run (POST
 * /api/music/library/enrich/rematch, no body: changes nothing), lists every
 * song whose names don't match its file, and applies exactly that list (its
 * batch_id) or the ticked rows of it (track_ids). Recent batches of name
 * changes (GET /api/music/library/tag-changes) each get an Undo (POST
 * /api/music/library/tag-changes/undo). All four are security-tier routes:
 * apiGet / apiPost send this tab's admin Bearer and X-Requested-With, like
 * every admin action on the dashboard. A job that outlasts the request
 * answers 202 {running: true}; the status route is polled until it ends.
 * Refusals are said in sentences, never as JSON or a status code. */

const SN_RUN = '/api/music/library/enrich/rematch';
const SN_STATUS = '/api/music/library/enrich/rematch/status';
const SN_BATCHES = '/api/music/library/tag-changes?limit=10';
const SN_UNDO = '/api/music/library/tag-changes/undo';
const SN_PAGE = 200;          // rows drawn at once; "show more" adds the next
const SN_POLL_MS = 2000;

const SN_ACTION = {
  restore_rematch: { label: 'restore file names, then re-match', tone: 'idle' },
  restore_review: { label: 'restore only, needs review', tone: 'warn' },
  bad_encoding: { label: 'bad encoding', tone: 'err' },
};

const SN_CAUSE = {
  enrich: 'song recognition', repair: 'repair', rematch: 'song name check', undo: 'undo',
};

const snPlural = (n, one, many) => `${fmtCount(n)} ${n === 1 ? one : many}`;

/* Before setup the security tier answers 501: nothing here can work. */
const snSetupDone = () => {
  try { return !(typeof Auth !== 'undefined' && Auth.status && Auth.status.setup_complete === false); }
  catch { return true; }
};

/* "Title — Artist · Album" from whichever of them there are. */
const snNames = (title, artist, album) => {
  const head = [title, artist].filter(Boolean).join(' — ');
  return [head, album].filter(Boolean).join(' · ');
};

/* The refusal's reason: a route's {detail: {reason}} (or a job's error). */
const snReason = (e) => {
  if (e && e.snReason) return e.snReason;
  const body = e && e.detail;
  const d = body && typeof body === 'object' ? body.detail : null;
  return (d && typeof d === 'object' && typeof d.reason === 'string') ? d.reason : null;
};

/* A refusal as a sentence. `doing` names the action ("checking song
 * names"). Returns {text, again}: `again` offers "Check again". */
const snErrorText = (e, doing) => {
  const reason = snReason(e);
  if (reason === 'changed') {
    return { again: true,
             text: 'The library changed since the check, so nothing was changed. Check again to get the current list.' };
  }
  if (reason === 'not_in_dry_run') {
    return { again: true,
             text: 'Some ticked songs are no longer on the list, so nothing was changed. Check again to get the current list.' };
  }
  if (reason === 'running') {
    return { text: 'Song recognition is working on the library right now. Try again when it has finished.' };
  }
  if (reason === 'busy') {
    return { text: 'Another song name check, fix or undo is still running. Try again when it has finished.' };
  }
  const status = e && e.status;
  const cap = doing.charAt(0).toUpperCase() + doing.slice(1);
  if ((e && e.authCancelled) || status === 401 || status === 403) {
    return { text: `${cap} needs the admin sign-in. Sign in as admin and try again.` };
  }
  if (status === 501) {
    return { text: 'Finish setting up Domovoi first: claim the admin account in Settings → System → Advanced.' };
  }
  if (!status || status === 502 || status === 503 || status === 504) {
    return { text: "Domovoi's server didn't answer. Try again in a minute." };
  }
  return { text: `Something went wrong ${doing}. Try again; if it keeps happening, see Troubleshooting.` };
};

const snAppliedText = (r) => {
  const n = r.applied || 0;
  if (r.already_applied) return 'Those song names were already fixed. Nothing changed.';
  const left = r.changed_since
    ? ` ${snPlural(r.changed_since, 'song', 'songs')} changed since the check and ${r.changed_since === 1 ? 'was' : 'were'} left alone.`
    : '';
  if (!n) return `Nothing was fixed.${left}`;
  let text = `Fixed ${snPlural(n, 'song name', 'song names')}. You can undo this.${left}`;
  if (r.review) text += ` ${fmtCount(r.review)} wait${r.review === 1 ? 's' : ''} in Needs review.`;
  if (r.rematch) {
    text += r.sweep === 'queued'
      ? ` Song recognition is looking ${r.rematch === 1 ? 'one' : fmtCount(r.rematch)} up again now.`
      : ` Song recognition looks ${r.rematch === 1 ? 'one' : fmtCount(r.rematch)} up again on its next run.`;
  }
  return text;
};

const snUndoneText = (r) => {
  const n = r.restored || 0;
  const kept = (r.changed_since || 0) + (r.hand_edited || 0);
  const left = kept
    ? ` ${snPlural(kept, 'song was', 'songs were')} left alone: changed since, or edited by hand.`
    : '';
  if (!n) return `Nothing to put back.${left}`;
  return `Put back ${snPlural(n, 'song name', 'song names')}.${left}`;
};

const SnRow = ({ r, ticked, onTick }) => {
  const bad = r.action === 'bad_encoding';
  const a = SN_ACTION[r.action] || { label: r.action_label || r.action, tone: 'idle' };
  const db = r.db || {};
  const ft = r.file_tags || {};
  const now = snNames(db.title, db.artist, db.album);
  const says = snNames(ft.title, ft.artist) || r.file;
  return (
    <div className="sn-row" data-track={r.id}>
      <label className="sn-tick">
        <input type="checkbox" checked={!bad && ticked} disabled={bad}
               onChange={() => onTick(r.id)}
               aria-label={bad ? `${db.title || r.file}: can't be fixed here` : `fix ${db.title || r.file}`}/>
      </label>
      <div className="sn-cell">
        <div className="sn-k">now</div>
        <div className="sn-v">{now || '(no names)'}</div>
      </div>
      <div className="sn-cell">
        <div className="sn-k">file says</div>
        <div className="sn-v">{says}</div>
        <div className="mono sn-file">{r.file}</div>
      </div>
      <div className="sn-cell">
        <div className="sn-k">action</div>
        <Pill tone={a.tone}>{a.label}</Pill>
        {bad && <div className="sn-file">The names hold broken characters. Fix this one by hand:
          open the song and edit its names.</div>}
      </div>
    </div>
  );
};

/* `children` go between the list and the recent changes (Smart matching
 * puts Needs review there). */
const SongNames = ({ fire, confirm, libraryTotal = null, pollMs = SN_POLL_MS, children = null }) => {
  const [phase, setPhase] = React.useState('idle');   // idle | checking | applying | undoing
  const [working, setWorking] = React.useState('');
  const [plan, setPlan] = React.useState(null);
  const [checkedAt, setCheckedAt] = React.useState(null);
  const [ticked, setTicked] = React.useState(() => new Set());
  const [filter, setFilter] = React.useState('');
  const [shown, setShown] = React.useState(SN_PAGE);
  const [note, setNote] = React.useState(null);       // {tone, text, again?, undo?}
  const [batches, setBatches] = React.useState(null);
  const [batchesErr, setBatchesErr] = React.useState(null);
  const alive = React.useRef(true);
  const timer = React.useRef(null);

  React.useEffect(() => () => { alive.current = false; clearTimeout(timer.current); }, []);

  const loadBatches = React.useCallback(async () => {
    try {
      const r = await apiGet(SN_BATCHES, { quiet: true });
      if (!alive.current) return;
      setBatches((r && r.batches) || []); setBatchesErr(null);
    } catch (e) {
      if (alive.current) setBatchesErr(snErrorText(e, 'loading recent name changes').text);
    }
  }, []);

  /* Poll the status route until the job of `kind` ends: its answer, or
   * a rejection carrying the job's refusal reason. */
  const waitForJob = (kind) => new Promise((resolve, reject) => {
    const tick = async () => {
      if (!alive.current) return;
      let st;
      try { st = await apiGet(SN_STATUS, { quiet: true }); }
      catch (e) { reject(e); return; }
      const job = st && st.job;
      if (job && job.state === 'running') { timer.current = setTimeout(tick, pollMs); return; }
      if (!job || job.kind !== kind) { reject(Object.assign(new Error('lost'), { snReason: 'lost', status: 500 })); return; }
      if (job.state === 'done') { resolve(job.result || {}); return; }
      reject(Object.assign(new Error('failed'),
        { snReason: (job.error && job.error.reason) || 'error', status: 500 }));
    };
    timer.current = setTimeout(tick, pollMs);
  });

  const showPlan = (r, at) => {
    const rows = (r && r.rows) || [];
    setPlan(r);
    setCheckedAt(at || new Date().toISOString());
    setTicked(new Set(rows.filter(x => x.action !== 'bad_encoding').map(x => x.id)));
    setShown(SN_PAGE);
  };

  const finish = (kind, r) => {
    if (kind === 'dry_run') { showPlan(r, null); return; }
    if (kind === 'apply') {
      setPlan(null);
      const undo = r.applied && !r.already_applied && r.batch_id
        ? { batch_id: r.batch_id, changes: r.applied, cause: 'rematch' } : null;
      setNote({ tone: 'ok', text: snAppliedText(r), undo });
      if (fire && r.applied && !r.already_applied) fire(`fixed ${snPlural(r.applied, 'song name', 'song names')}`);
    } else {
      // An undo changes rows a list on screen proposed: that list is stale.
      setPlan(null);
      setNote({ tone: 'ok', text: snUndoneText(r) });
    }
    loadBatches();
  };

  const DOING = { dry_run: 'checking song names', apply: 'fixing song names', undo: 'undoing that change' };

  /* POST, then follow the job when it answers 202. */
  const runJob = async (kind, path, body, words) => {
    setNote(null); setPhase(kind === 'dry_run' ? 'checking' : kind === 'apply' ? 'applying' : 'undoing');
    setWorking(words);
    try {
      let r = await apiPost(path, body);
      if (r && r.running) r = await waitForJob(kind);
      if (!alive.current) return;
      finish(kind, r || {});
    } catch (e) {
      if (!alive.current) return;
      const t = snErrorText(e, DOING[kind]);
      if (t.again) setPlan(null);
      setNote({ tone: 'err', text: t.text, again: !!t.again });
    } finally {
      if (alive.current) { setPhase('idle'); setWorking(''); }
    }
  };

  /* Opening the tab picks up a job already running (a check started before
   * a reload, say) and the last check's list. */
  React.useEffect(() => {
    (async () => {
      let st = null;
      try { st = await apiGet(SN_STATUS, { quiet: true }); } catch { /* the buttons say it */ }
      const job = st && st.job;
      if (!alive.current || !job) return;
      if (job.state === 'running') {
        const kind = job.kind;
        setPhase(kind === 'dry_run' ? 'checking' : kind === 'apply' ? 'applying' : 'undoing');
        setWorking(kind === 'dry_run' ? '' : kind === 'apply' ? 'Fixing song names…' : 'Undoing…');
        try { finish(kind, await waitForJob(kind)); }
        catch (e) {
          if (alive.current) { const t = snErrorText(e, DOING[kind]); setNote({ tone: 'err', text: t.text, again: !!t.again }); }
        } finally { if (alive.current) { setPhase('idle'); setWorking(''); } }
      } else if (job.state === 'done' && job.kind === 'dry_run' && job.result) {
        showPlan(job.result, job.finished_at);
      }
    })();
    loadBatches();
  }, []);

  // Not awaited: the panel shows the progress while the job runs.
  const check = () => { runJob('dry_run', SN_RUN, {}, ''); };

  const rows = (plan && plan.rows) || [];
  const fixable = rows.filter(r => r.action !== 'bad_encoding');
  const badCount = rows.length - fixable.length;
  const tickedCount = fixable.filter(r => ticked.has(r.id)).length;
  const q = filter.trim().toLowerCase();
  const visible = q
    ? rows.filter(r => {
        const db = r.db || {}; const ft = r.file_tags || {};
        const a = SN_ACTION[r.action];
        return [db.title, db.artist, db.album, ft.title, ft.artist, r.file, a && a.label]
          .some(v => v && String(v).toLowerCase().includes(q));
      })
    : rows;
  const visibleFixable = visible.filter(r => r.action !== 'bad_encoding');
  const allShownTicked = visibleFixable.length > 0 && visibleFixable.every(r => ticked.has(r.id));

  const tick = (id) => setTicked(prev => {
    const next = new Set(prev);
    if (next.has(id)) next.delete(id); else next.add(id);
    return next;
  });
  const tickShown = () => setTicked(prev => {
    const next = new Set(prev);
    visibleFixable.forEach(r => { if (allShownTicked) next.delete(r.id); else next.add(r.id); });
    return next;
  });

  const apply = (all) => {
    if (!plan) return;
    const ids = all ? null : fixable.filter(r => ticked.has(r.id)).map(r => r.id).sort((x, y) => x - y);
    const n = all ? fixable.length : ids.length;
    if (!n) return;
    const body = { apply: true, batch_id: plan.batch_id };
    if (!all) body.track_ids = ids;
    confirm.ask({
      title: `Fix ${snPlural(n, 'song name', 'song names')}?`,
      confirmLabel: 'Fix them', icon: 'check',
      body: (<>
        <div>Each song gets the names its file gives back. Songs marked “re-match” go back to song
          recognition for a new match; the others wait in Needs review.</div>
        <div>Songs you edited by hand are never changed. You can undo this afterwards, below.</div>
      </>),
      // Starts the job and closes the dialog: the panel shows the progress.
      run: async () => { runJob('apply', SN_RUN, body, `Fixing ${snPlural(n, 'song name', 'song names')}…`); },
    });
  };

  const undo = (b) => confirm.ask({
    title: 'Undo this change?', confirmLabel: 'Undo', icon: 'rotate-ccw',
    body: <div>{snPlural(b.changes, 'song name goes', 'song names go')} back to what {b.changes === 1 ? 'it was' : 'they were'} before
      this {SN_CAUSE[b.cause] || 'change'}. Songs changed since, or edited by hand, are left alone.</div>,
    run: async () => { runJob('undo', SN_UNDO, { batch_id: b.batch_id }, 'Undoing…'); },
  });
  const busy = phase !== 'idle';
  const checking = phase === 'checking';

  return (
    <div className="sn">
      <div className="sn-section">check song names</div>
      <div className="sn-intro">
        Song recognition can give a song the wrong names. This check compares every song it
        recognized with the file's own tags and file name, and lists the ones that don't match.
        It changes nothing: you choose what to fix.
      </div>

      {busy && (
        <div className="sn-msg" role="status">
          <Pill tone="live" live>working</Pill>
          <span>{checking
            ? (libraryTotal ? `Checking ${fmtCount(libraryTotal)} songs…` : 'Checking your songs…')
            : working}</span>
          {checking && <span className="sn-sub">This can take a few minutes on a big library. You can leave
            this page; it keeps going.</span>}
        </div>
      )}

      {note && !busy && (
        <div className={`sn-msg sn-msg-${note.tone}`} role={note.tone === 'err' ? 'alert' : 'status'}>
          <span>{note.text}</span>
          {note.again && <Button icon="refresh-cw" onClick={check}>Check again</Button>}
          {note.undo && <Button icon="rotate-ccw" onClick={() => undo(note.undo)}>Undo</Button>}
        </div>
      )}

      {!plan && !busy && !(note && note.again) && (
        <div className="sn-bar">
          <Button variant="primary" icon="search" onClick={check}>Check song names</Button>
        </div>
      )}

      {plan && (
        <div>
          <div className="sn-msg">
            <span>
              {rows.length
                ? `${snPlural(rows.length, 'song has names', 'songs have names')} that don't match ${rows.length === 1 ? 'its file' : 'their files'}.`
                : 'Every song name matches its file.'}
              {' '}Checked {snPlural(plan.checked || 0, 'song', 'songs')}{checkedAt ? ` · ${relTime(checkedAt)}` : ''}.
              {badCount ? ` ${snPlural(badCount, 'has', 'have')} bad encoding and can't be fixed here.` : ''}
            </span>
            <Button icon="refresh-cw" disabled={busy} onClick={check}>Check again</Button>
          </div>

          {rows.length > 0 && (<>
            <div className="sn-bar">
              <input className="sn-search" type="search" value={filter} placeholder="filter songs"
                     aria-label="filter the list" onChange={e => { setFilter(e.target.value); setShown(SN_PAGE); }}/>
              <label className="sn-all">
                <input type="checkbox" checked={allShownTicked} disabled={!visibleFixable.length}
                       onChange={tickShown} aria-label="tick every song shown"/>
                all shown
              </label>
            </div>
            <div className="sn-bar sn-actions">
              <span className="mono sn-count">{fmtCount(tickedCount)} of {fmtCount(fixable.length)} ticked</span>
              <Button variant="primary" icon="check" disabled={busy || !tickedCount}
                      onClick={() => apply(false)}>Apply selected ({fmtCount(tickedCount)})</Button>
              <Button icon="check-check" disabled={busy || !fixable.length}
                      onClick={() => apply(true)}>Apply all ({fmtCount(fixable.length)})</Button>
            </div>
            <div className="sn-row sn-head" aria-hidden="true">
              <span/><span>now</span><span>file says</span><span>action</span>
            </div>
            {visible.slice(0, shown).map(r => (
              <SnRow key={r.id} r={r} ticked={ticked.has(r.id)} onTick={tick}/>
            ))}
            {!visible.length && <div className="sn-msg">no songs match the filter</div>}
            {visible.length > shown && (
              <div className="sn-bar">
                <Button icon="chevron-down" onClick={() => setShown(shown + SN_PAGE)}>
                  Show more ({fmtCount(visible.length - shown)} left)
                </Button>
              </div>
            )}
          </>)}
        </div>
      )}

      {children}

      <div className="sn-section">recent name changes</div>
      {batchesErr && (
        <div className="sn-msg sn-msg-err">
          <span>{batchesErr}</span>
          <Button icon="refresh-cw" onClick={loadBatches}>Retry</Button>
        </div>
      )}
      {!batchesErr && batches === null && <div className="sn-msg">Loading…</div>}
      {!batchesErr && batches && !batches.length && <div className="sn-msg">no name changes yet</div>}
      {!batchesErr && (batches || []).map(b => {
        const undone = b.undone >= b.changes;
        return (
          <div key={b.batch_id} className="sn-batch">
            <div style={{ minWidth: 0 }}>
              <div>{SN_CAUSE[b.cause] || b.cause} · {snPlural(b.changes, 'song', 'songs')}</div>
              <div className="sn-file">{relTime(b.last_at)}
                {b.undone && !undone ? ` · ${fmtCount(b.undone)} undone` : ''}</div>
            </div>
            {undone
              ? <Pill tone="idle">undone</Pill>
              : <Button icon="rotate-ccw" disabled={busy} onClick={() => undo(b)}>Undo</Button>}
          </div>
        );
      })}
    </div>
  );
};

const LibraryToolsTab = ({ fire }) => {
  const [section, setSection] = React.useState('duplicates');
  const confirm = useLtConfirm();
  return (
    <div>
      <div style={{ padding: '0 8px' }}><Tabs tabs={LT_SECTIONS} value={section} onChange={setSection}/></div>
      {section === 'duplicates' && <LtDuplicates fire={fire} confirm={confirm}/>}
      {section === 'review' && <LtReview fire={fire} confirm={confirm}/>}
      {section === 'cover' && <LtCover fire={fire} confirm={confirm}/>}
      {section === 'trash' && <LtTrash fire={fire} confirm={confirm}/>}
      {confirm.node}
    </div>
  );
};

window.LibraryToolsTab = LibraryToolsTab;

/* ---- Music → Smart matching -------------------------------
 *
 * The tab the Music page shows while song recognition (the library
 * enricher, `library_enricher_enabled`) is switched on. Everyone sees what
 * it is doing (GET /api/music/library/matching: counts only, open like the
 * library's stats). A signed-in admin on a set-up Domovoi also gets the
 * actions: Check song names (the re-match), Needs review (the review
 * routes, with Edit names), recent name changes with Undo, and a link to
 * the setting. Nobody else sees a control. */

const smStatus = (m) => {
  if (!m.internet_allowed) {
    return { tone: 'warn', label: 'paused',
             text: "Song recognition looks songs up online, and this Domovoi doesn't use the internet, so nothing new is matched." };
  }
  if (m.waiting) {
    return { tone: 'idle', label: 'waiting',
             text: `${snPlural(m.waiting, 'song waits', 'songs wait')} to be recognized at the next run.` };
  }
  return { tone: 'ok', label: 'up to date', text: 'Every song has been checked.' };
};

const SmartMatchingTab = ({ summary, admin = false, fire, libraryTotal = null, pollMs, onChanged = null }) => {
  const confirm = useLtConfirm();
  const m = summary || {};
  const st = smStatus(m);
  const canAct = !!admin && snSetupDone();
  return (
    <div className="sm">
      <div className="sm-status" role="status">
        <div className="sn-msg">
          <Pill tone={st.tone}>{st.label}</Pill>
          <span>{st.text} {m.last_run_at ? `Last match ${relTime(m.last_run_at)}.` : 'No song matched yet.'}</span>
        </div>
        <div className="mono sm-counts">
          {fmtCount(m.matched || 0)} of {fmtCount(m.total || 0)} matched
          {' · '}{fmtCount(m.needs_review || 0)} need review
          {' · '}{fmtCount(m.disagreed || 0)} disagreed
          {' · '}{fmtCount(m.no_match || 0)} not recognized
        </div>
      </div>
      {canAct && (
        <SongNames fire={fire} confirm={confirm} libraryTotal={libraryTotal} pollMs={pollMs}>
          <div className="sn-section">needs review</div>
          <LtReview fire={fire} confirm={confirm} allowEdit onChanged={onChanged}/>
        </SongNames>
      )}
      {canAct && (
        <div className="sn-section sm-settings">
          <a href={`#${ACOUSTID_KEY_ROUTE}`}>smart matching settings</a>
          <span> · song recognition, its key, cover art</span>
        </div>
      )}
      {confirm.node}
    </div>
  );
};

window.SmartMatchingTab = SmartMatchingTab;
