/* Audiobooks page — local .m4b / chaptered books, played in the browser via
 * the shared mini-player (player.jsx). A book becomes a generic queue item
 * (kind='audiobook') carrying chapters + a per-(device × person) resume
 * position. Single-file books stream directly; a per-chapter folder book
 * plays as one queue item per file (itemsFromBook, `?file=`), the book's
 * one resume position spread over them. Covers come from the books' own
 * files (GET /api/audiobooks/{id}/cover, `cover_url`; null when none).
 *
 * Data sources:
 *   * GET  /api/audiobooks              — indexed books, one page at a time
 *                                         as the grid scrolls (data.js
 *                                         usePagedList); search + sort are
 *                                         the server's, over every book
 *   * POST /api/audiobooks/reindex      — re-walk audiobooks_dir
 *   * /ws/state · podcasts.changed      — refresh on (re)index
 *   * /ws/state · podcast_positions.changed — refresh resume positions
 */

const AudiobooksPage = () => {
  const p = usePlayback();
  const [fire, toastNode] = useToast();
  const [search, setSearch] = React.useState('');
  const debSearch = useDebouncedValue(search, 250);
  const [sort, setSort] = React.useState('title');
  const needle = debSearch.trim();
  const list = usePagedList(
    `/api/audiobooks?sort=${encodeURIComponent(sort)}`
      + (needle ? `&q=${encodeURIComponent(needle)}` : ''),
    { eventTypes: ['podcasts.changed'] });
  const books = list.items;
  const refresh = list.reload;
  const [busy, setBusy] = React.useState(false);
  const [resumePrompt, setResumePrompt] = React.useState(null);

  const reindex = async () => {
    setBusy(true);
    try { const r = await apiPost('/api/audiobooks/reindex', {}); fire(`Indexed ${r.scanned || 0} book(s)`); refresh(); }
    catch { fire('Reindex failed'); }
    setBusy(false);
  };

  const save = (book) => {
    // Single-file books save as the file; folder books arrive zipped as
    // they download. A household read (R7-ROUTE-7): a link can't carry a
    // header, so it rides the read-only media cookie (withDeviceToken,
    // data.js; the token itself only for another selected server).
    if (book.is_folder) fire('Zipping chapters — download will start shortly');
    deviceDownload(withDeviceToken(`${API_BASE}/api/audiobooks/${book.id}/download`));
  };

  const play = async (book) => {
    const items = p.itemsFromBook(book);
    const pos = await p.spoken.fetchPosition(items[0]);
    if (pos && pos.position_sec > 5) setResumePrompt({ items, title: book.title || 'audiobook', pos });
    else p.playSpoken(items, { resumeSec: 0, speed: (pos && pos.speed) || 1 });
  };

  return (
    <>
      <PageHeader title="Audiobooks" sub="local books with chapters + resume, played here or cast to a room"
                  actions={
                    <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
                      <input type="text" placeholder="search books…" value={search}
                             onChange={(e) => setSearch(e.target.value)}
                             style={{ font: 'inherit', fontSize: 13, height: 30, padding: '0 10px',
                                      borderRadius: 'var(--r-sm)', border: '1px solid var(--border)',
                                      background: 'var(--card)', color: 'var(--fg)', width: 170 }}/>
                      <select value={sort} onChange={(e) => setSort(e.target.value)} title="sort"
                              style={{ font: 'inherit', fontSize: 12, height: 30, padding: '0 8px',
                                       borderRadius: 'var(--r-sm)', border: '1px solid var(--border)',
                                       background: 'var(--card)', color: 'var(--fg)' }}>
                        <option value="title">title</option>
                        <option value="author">author</option>
                        <option value="newest">newest</option>
                      </select>
                      <ListeningAsSelector/>
                      <Button icon="refresh-cw" onClick={reindex} disabled={busy}>{busy ? 'indexing…' : 'reindex'}</Button>
                    </div>
                  }/>

      {(!books || books.length === 0) && !list.loading && !list.error ? (
        needle
          ? <Empty glyph="headphones" title="no books match" sub={`search = “${needle}”`}
                   action={<Button icon="x" onClick={() => setSearch('')}>clear search</Button>}/>
          : <Empty glyph="headphones" title="no audiobooks yet"
                   sub="drop .m4b files or per-chapter folders into your audiobooks dir, then reindex"
                   action={<Button variant="primary" icon="refresh-cw" onClick={reindex}>reindex</Button>}/>
      ) : (
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(260px, 1fr))', gap: 12 }}>
          {books.map((b) => (
            <div key={b.id} style={{ background: 'var(--card)', border: '1px solid var(--border)',
                                     borderRadius: 'var(--r-md)', padding: 14, display: 'flex', gap: 12 }}>
              <CoverArt src={b.cover_url ? absMedia(b.cover_url) : null} size={56} icon="book-open"/>
              <div style={{ flex: 1, minWidth: 0 }}>
                <div style={{ fontSize: 14, fontWeight: 600, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{b.title}</div>
                {b.author && <div style={{ fontSize: 12, color: 'var(--fg-muted)' }}>{b.author}</div>}
                <div className="mono" style={{ fontSize: 10, color: 'var(--fg-faint)', marginTop: 2 }}>
                  {b.duration_sec ? fmtDur(b.duration_sec) : '—'}
                  {b.chapters && b.chapters.length ? ` · ${b.chapters.length} chapters` : ''}
                  {b.size_bytes ? ` · ${fmtBytes(b.size_bytes)}` : ''}
                </div>
                <div style={{ marginTop: 8, display: 'flex', gap: 6 }}>
                  <Button variant="primary" icon="play" onClick={() => play(b)}>play</Button>
                  <Button icon="download" title={b.is_folder ? 'save all chapters to this device (zip)' : 'save to this device'}
                          onClick={() => save(b)}>save</Button>
                </div>
              </div>
            </div>
          ))}
        </div>
      )}
      <PagedListFooter list={list} noun="books"/>

      {resumePrompt && (
        <AbResumePrompt prompt={resumePrompt} onClose={() => setResumePrompt(null)}
                        onResume={() => { p.playSpoken(resumePrompt.items, { resumeSec: resumePrompt.pos.position_sec, speed: resumePrompt.pos.speed }); setResumePrompt(null); }}
                        onRestart={() => { p.playSpoken(resumePrompt.items, { resumeSec: 0, speed: resumePrompt.pos.speed }); setResumePrompt(null); }}/>
      )}
      {toastNode}
    </>
  );
};

/* Self-contained resume prompt (doesn't depend on podcasts.jsx load order). */
const AbResumePrompt = ({ prompt, onClose, onResume, onRestart }) => (
  <>
    <div onClick={onClose} style={{ position: 'fixed', inset: 0, background: 'oklch(0 0 0 / 0.35)', zIndex: 70 }}/>
    <div style={{ position: 'fixed', top: '35vh', left: '50%', transform: 'translateX(-50%)', width: 'min(380px, 92vw)',
                  zIndex: 71, background: 'var(--card)', border: '1px solid var(--border)', borderRadius: 'var(--r-md)',
                  boxShadow: 'var(--shadow-md)', padding: 20, textAlign: 'center' }}>
      <div style={{ fontSize: 14, fontWeight: 600, marginBottom: 6 }}>{prompt.title}</div>
      <div style={{ fontSize: 12, color: 'var(--fg-muted)', marginBottom: 16 }}>
        You were at {fmtDur(prompt.pos.position_sec)}.
      </div>
      <div style={{ display: 'flex', gap: 8, justifyContent: 'center' }}>
        <Button variant="primary" icon="play" onClick={onResume}>resume</Button>
        <Button icon="rotate-ccw" onClick={onRestart}>start over</Button>
      </div>
    </div>
  </>
);

window.AudiobooksPage = AudiobooksPage;
