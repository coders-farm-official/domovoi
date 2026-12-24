/* Photos organizing (1.6.0, design note PHOTOS-ORGANIZE; owner spec and
 * answers 2026-12-03). Loaded after photos.jsx, whose page, grid, tiles and
 * details this builds on. Every top-level name starts PhotosOrg / PHOTOS_ORG
 * (one shared Babel scope).
 *
 * #photos gets a tab strip: Timeline · Favorites · Albums · People · Places
 *   #photos                  — the Timeline: date taken, newest first, a
 *                              month jump, "On this day" above it, the
 *                              search box (photos.jsx PhotosPage);
 *   #photos/favorites[/<id>] — hearts: mine, or "Liked by <person>";
 *   #photos/albums           — the albums (household, or "Only me");
 *   #photos/album/<id>       — one album: select mode to take photos out;
 *   #photos/places           — towns, "At home", "No town found";
 *   #photos/place/<name|home|none>;
 *   #photos/similar/<id>     — More like this (30 at a time, Load more).
 * People is #photos/people, photos.jsx's People section (faces on, not a
 * shared screen; #faces lands there). Places only while
 * photo locations are on and not on a shared screen. Favorites never on a
 * shared screen (who liked what is the household's alone). More like this
 * only while understanding and AI are on: the server says so per photo
 * (details' `similar`), and the button is left out otherwise.
 *
 * The details sheet gains a heart (only where this phone or browser is
 * someone's: details' `can_like`), who liked it, the albums it is in, "Add
 * to album" and "More like this".
 *
 * Photos only (owner, 2026-12-06): no video in the Timeline, Favorites,
 * albums or anywhere here; videos live on the Videos page. The server
 * leaves them out, so there is no photos/videos filter on these views.
 *
 * Every name, caption and place from the server is a text child.
 *
 * Data: GET /api/photos/timeline|months|favorites|favorites/people|albums|
 * albums/{id}|places|places/items|memories|items/{id}/similar|settings;
 * PUT/DELETE /api/photos/items/{id}/favorite; POST /api/photos/albums;
 * PATCH/DELETE /api/photos/albums/{id}; POST/DELETE /api/photos/albums/{id}/items.
 */

const PHOTOS_ORG_PRIVATE_LABEL = 'Only me (the photos stay in Pictures for everyone)';
const PHOTOS_ORG_MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August',
  'September', 'October', 'November', 'December'];

// What photos.jsx's PhotosPage asks of the Timeline. Photos only: the
// first argument (photos.jsx's old kind) is ignored.
const PHOTOS_ORG_TIMELINE = {
  path: (_kind, month, sort) => {
    const q = new URLSearchParams();
    if (month) q.set('month', month);
    if (sort === 'oldest') q.set('sort', sort);
    const s = q.toString();
    return `/api/photos/timeline${s ? `?${s}` : ''}`;
  },
};

// "1 photo", "3 photos" (and the paged list's noun, by its total).
const photosOrgPhotos = (n) => `${Number(n || 0).toLocaleString()} ${n === 1 ? 'photo' : 'photos'}`;
const photosOrgNoun = (list) => {
  const n = typeof list.total === 'number' ? list.total : list.items.length;
  return n === 1 ? 'photo' : 'photos';
};

const photosOrgErr = (e) => {
  const d = e && e.detail && e.detail.detail;
  return typeof d === 'string' ? d : apiErrorText(e);
};

// The view the address names. Segments are read as typed (a town's name
// keeps its capitals), not lower-cased.
const photosOrgViewOf = (route) => {
  const raw = String(route || '').replace(/^#/, '').split('/').filter(Boolean);
  if ((raw[0] || '').toLowerCase() !== 'photos') return { at: 'timeline' };
  const at = (raw[1] || '').toLowerCase();
  const id = Number(raw[2]);
  if (at === 'favorites') return { at, id: Number.isInteger(id) && id > 0 ? id : null };
  if (at === 'albums' || at === 'places') return { at };
  if ((at === 'album' || at === 'similar') && Number.isInteger(id) && id > 0) return { at, id };
  if (at === 'place' && raw[2]) {
    let name = raw.slice(2).join('/');
    try { name = decodeURIComponent(name); } catch { /* as typed */ }
    return { at, name };
  }
  return { at: 'timeline' };
};

const photosOrgGo = (href) => { try { window.location.hash = href.replace(/^#/, ''); } catch { /* no location */ } };

/* The house's switches, for the tabs (places) and the empty states. */
const usePhotosOrgSwitches = () => {
  const { data } = useApiObject('/api/media-understanding', { quiet: true, eventTypes: ['media_understanding.changed'] });
  const s = (data && data.settings) || {};
  return { places: !!s.places, enabled: !!s.enabled, ai: !!(data && data.ai_on), loaded: !!data };
};

const PhotosOrgTabs = ({ at }) => {
  const shared = useSharedScreen();
  const faces = useFacesPage();
  const sw = usePhotosOrgSwitches();
  const tabs = [{ id: 'timeline', label: 'Timeline', href: '#photos' }];
  if (!shared) tabs.push({ id: 'favorites', label: 'Favorites', href: '#photos/favorites' });
  tabs.push({ id: 'albums', label: 'Albums', href: '#photos/albums' });
  if (faces && !shared) tabs.push({ id: 'people', label: 'People', href: '#photos/people' });
  if (sw.places && !shared) tabs.push({ id: 'places', label: 'Places', href: '#photos/places' });
  return (
    <nav className="photos-org-tabs" aria-label="photos views">
      {tabs.map((t) => (
        <a key={t.id} href={t.href} className={`btn btn-${t.id === at ? 'primary' : 'secondary'}`}
           aria-current={t.id === at ? 'page' : undefined}>{t.label}</a>
      ))}
    </nav>
  );
};

/* ── select mode ──────────────────────────────────────────────────────── */

const usePhotosOrgSelect = () => {
  const [selecting, setSelecting] = React.useState(false);
  const [selected, setSelected] = React.useState(() => new Set());
  const toggle = (id) => setSelected((prev) => {
    const next = new Set(prev);
    if (next.has(id)) next.delete(id); else next.add(id);
    return next;
  });
  const stop = () => { setSelecting(false); setSelected(new Set()); };
  return { selecting, selected, toggle, start: () => setSelecting(true), stop };
};

/* The bar over a grid: "Select", then "Add to album" (or, inside an album,
 * "Remove from album"). */
const PhotosOrgSelectBar = ({ sel, album = null, onChanged }) => {
  // Only where this phone or browser may change albums (owner, 2026-12-03:
  // a person's own linked device or an admin; never a shared screen or an
  // unlinked browser). Inside an album: that album's own answer.
  const { data: list } = useApiObject(album ? null : '/api/photos/albums', { quiet: true });
  const allowed = album ? !!album.can_change_items : !!(list && list.can_create);
  const [adding, setAdding] = React.useState(false);
  const [busy, setBusy] = React.useState(false);
  const [msg, setMsg] = React.useState('');
  const ids = Array.from(sel.selected);
  if (!allowed) return null;
  if (!sel.selecting) {
    return (
      <div className="photos-org-row">
        <Button icon="square" onClick={() => { setMsg(''); sel.start(); }}>Select</Button>
        {msg && <span className="photos-muted" role="status">{msg}</span>}
      </div>
    );
  }
  const remove = async () => {
    setBusy(true);
    try {
      const r = await apiDelete(`/api/photos/albums/${album.id}/items`, { item_ids: ids });
      setMsg(`${r.removed} taken out of ${album.name}`);
      sel.stop();
      if (onChanged) onChanged();
    } catch (e) { setMsg(photosOrgErr(e)); } finally { setBusy(false); }
  };
  return (
    <div className="photos-org-row" role="toolbar" aria-label="selected photos">
      <span>{ids.length.toLocaleString()} selected</span>
      <Button variant="primary" icon="folder-plus" disabled={!ids.length || busy} onClick={() => setAdding(true)}>Add to album</Button>
      {typeof FhShareSendButton === 'function' && !(album && album.follows) && (
        <FhShareSendButton ids={ids} onDone={(m) => { setMsg(m); sel.stop(); }}/>
      )}
      {album && album.can_change_items && (
        <Button icon="minus" disabled={!ids.length || busy} onClick={remove}>Remove from album</Button>
      )}
      <Button icon="x" onClick={sel.stop}>Done</Button>
      {msg && <span className="photos-muted" role="status">{msg}</span>}
      {adding && (
        <PhotosOrgAddToAlbum ids={ids} onClose={(done) => {
          setAdding(false);
          if (done) { setMsg(done); sel.stop(); if (onChanged) onChanged(); }
        }}/>
      )}
    </div>
  );
};

/* ── albums ───────────────────────────────────────────────────────────── */

/* Making an album: a name and, only where this phone or browser is
 * someone's, who can see it. */
const PhotosOrgNewAlbum = ({ canPrivate, onMade, onCancel }) => {
  const [name, setName] = React.useState('');
  const [priv, setPriv] = React.useState(false);
  const [busy, setBusy] = React.useState(false);
  const [err, setErr] = React.useState('');
  const submit = async (e) => {
    if (e && e.preventDefault) e.preventDefault();
    if (!name.trim() || busy) return;
    setBusy(true); setErr('');
    try { onMade(await apiPost('/api/photos/albums', { name: name.trim(), private: canPrivate && priv })); }
    catch (x) { setErr(photosOrgErr(x)); } finally { setBusy(false); }
  };
  return (
    <form className="photos-org-form" onSubmit={submit} aria-label="new album">
      <input className="cal-inp" aria-label="Album name" placeholder="Album name" maxLength={80}
             value={name} onChange={(e) => setName(e.target.value)}/>
      {canPrivate && (
        <fieldset className="photos-org-who">
          <legend className="photos-muted">Who can see it</legend>
          <label><input type="radio" name="photos-org-who" checked={!priv} onChange={() => setPriv(false)}/> Everyone at home</label>
          <label><input type="radio" name="photos-org-who" checked={priv} onChange={() => setPriv(true)}/> {PHOTOS_ORG_PRIVATE_LABEL}</label>
        </fieldset>
      )}
      <div className="photos-org-row">
        <Button type="submit" variant="primary" disabled={!name.trim() || busy}>Make album</Button>
        {onCancel && <Button type="button" onClick={onCancel}>Cancel</Button>}
      </div>
      {err && <div className="photos-muted" role="alert">{err}</div>}
    </form>
  );
};

/* "Add to album": the albums this phone or browser sees, and a new one. */
const PhotosOrgAddToAlbum = ({ ids, onClose }) => {
  const { data, error } = useApiObject('/api/photos/albums', { quiet: true });
  const [busy, setBusy] = React.useState(false);
  const [err, setErr] = React.useState('');
  const [making, setMaking] = React.useState(false);
  const add = async (album) => {
    setBusy(true); setErr('');
    try {
      await apiPost(`/api/photos/albums/${album.id}/items`, { item_ids: ids });
      onClose(`added to ${album.name}`);
    } catch (e) { setErr(photosOrgErr(e)); } finally { setBusy(false); }
  };
  const albums = ((data && data.albums) || []).filter((a) => a.can_change_items);
  return (
    <div className="photos-scrim" onClick={() => onClose(null)}>
      <div role="dialog" aria-modal="true" aria-label="Add to album" className="photos-details photos-org-dialog"
           onClick={(e) => e.stopPropagation()}>
        <div className="photos-details-head">
          <strong>Add {ids.length === 1 ? 'this photo' : `${ids.length} photos`} to an album</strong>
          <IconButton name="x" title="close" aria-label="close" onClick={() => onClose(null)}/>
        </div>
        <div className="photos-details-body">
          {error && !data && <div className="photos-muted">Couldn’t load the albums.</div>}
          {!data && !error && <div className="photos-muted">loading…</div>}
          <ul className="photos-org-list">
            {albums.map((a) => (
              <li key={a.id}>
                <Button disabled={busy} onClick={() => add(a)}>{a.name}{a.private ? ' · only me' : ''}</Button>
              </li>
            ))}
          </ul>
          {data && data.can_create && !making && <Button icon="plus" onClick={() => setMaking(true)}>New album</Button>}
          {making && <PhotosOrgNewAlbum canPrivate={!!(data && data.can_make_private)}
                                        onMade={(a) => add(a)} onCancel={() => setMaking(false)}/>}
          {err && <div className="photos-muted" role="alert">{err}</div>}
        </div>
      </div>
    </div>
  );
};

const PhotosOrgCover = ({ cover }) => {
  const src = cover ? photosThumbUrl(cover.library_id, cover.path) : null;
  const thumb = useMediaThumb(src);
  if (!cover) return <span className="photos-org-cover photos-org-cover-empty"><Icon name="images" size={24}/></span>;
  return (
    <span className="photos-org-cover">
      <img src={thumb.src} onError={thumb.onError} alt="" loading="lazy" decoding="async"
           style={thumb.waiting ? { visibility: 'hidden' } : undefined}/>
    </span>
  );
};

const PhotosOrgAlbums = () => {
  const { data, error, refresh } = useApiObject('/api/photos/albums', { quiet: true });
  const [making, setMaking] = React.useState(false);
  if (error && !data) return <div className="photos-muted">Couldn’t load the albums.</div>;
  if (!data) return <div className="photos-muted">loading…</div>;
  const albums = data.albums || [];
  return (
    <>
      <div className="photos-org-row">
        {!making && data.can_create && <Button variant="primary" icon="plus" onClick={() => setMaking(true)}>New album</Button>}
      </div>
      {making && (
        <PhotosOrgNewAlbum canPrivate={!!data.can_make_private} onCancel={() => setMaking(false)}
                           onMade={(a) => { setMaking(false); photosOrgGo(`#photos/album/${a.id}`); if (refresh) refresh(); }}/>
      )}
      {albums.length === 0 && !making && (
        <Empty title="no albums yet"
               sub="An album is a hand-picked set of photos. It lives in Domovoi only: your files aren’t moved or changed, and a photo can be in many albums."/>
      )}
      <ul className="photos-org-albums">
        {albums.map((a) => (
          <li key={a.id}>
            <a className="photos-org-album" href={`#photos/album/${a.id}`}>
              <PhotosOrgCover cover={a.cover}/>
              <span className="photos-wrap"><strong>{a.name}</strong></span>
              <span className="photos-muted">
                {photosOrgPhotos(a.count)}{a.private ? ' · only me' : ''}
              </span>
            </a>
          </li>
        ))}
      </ul>
    </>
  );
};

const PhotosOrgAlbum = ({ id }) => {
  const head = useApiObject(`/api/photos/albums/${id}?limit=1`, { quiet: true });
  const raw = usePagedList(`/api/photos/albums/${id}`, { pageSize: PHOTOS_PAGE_SIZE, key: (h) => h.id, quiet: true });
  const list = { ...raw, items: raw.items.map(photosFromHit) };
  const sel = usePhotosOrgSelect();
  const [msg, setMsg] = React.useState('');
  const album = (head.data && head.data.album) || null;
  if (head.error && !head.data) {
    return <Empty title="no such album" sub="It may have been deleted, or it’s someone else’s."
                  action={<a className="home-link" href="#photos/albums">all albums</a>}/>;
  }
  if (!album) return <div className="photos-muted">loading…</div>;
  const reread = () => { raw.reload(); if (head.refresh) head.refresh(); };
  const rename = async () => {
    const name = await askPrompt('A new name for the album', { title: 'Rename the album', value: album.name, confirmLabel: 'Rename' });
    if (!name || !String(name).trim()) return;
    try { await apiPatch(`/api/photos/albums/${id}`, { name: String(name).trim() }); reread(); }
    catch (e) { setMsg(photosOrgErr(e)); }
  };
  const remove = async () => {
    const ok = await askConfirm('Only the album goes. The photos stay in Pictures and in their other albums.', {
      title: `Delete the album “${album.name}”?`, confirmLabel: 'Delete album' });
    if (!ok) return;
    try { await apiDelete(`/api/photos/albums/${id}`); photosOrgGo('#photos/albums'); }
    catch (e) { setMsg(photosOrgErr(e)); }
  };
  const setPrivate = async (priv) => {
    try { await apiPatch(`/api/photos/albums/${id}`, { private: priv }); reread(); }
    catch (e) { setMsg(photosOrgErr(e)); }
  };
  return (
    <>
      <div className="photos-org-row">
        <a className="home-link" href="#photos/albums">all albums</a>
        <strong className="photos-wrap">{album.name}</strong>
        <span className="photos-muted">{album.private ? 'only you see this album; the photos stay in Pictures for everyone' : 'everyone at home'}</span>
      </div>
      {album.can_edit && (
        <div className="photos-org-row">
          <Button icon="pencil" onClick={rename}>Rename</Button>
          {album.private && <Button onClick={() => setPrivate(false)}>Show to everyone at home</Button>}
          {!album.private && album.mine && <Button onClick={() => setPrivate(true)}>{PHOTOS_ORG_PRIVATE_LABEL}</Button>}
          <Button icon="trash-2" onClick={remove}>Delete album</Button>
        </div>
      )}
      {msg && <div className="photos-muted" role="status">{msg}</div>}
      {/* Friend houses (1.6.0, friend_shares.jsx): share, follow, stop. */}
      {typeof FhShareAlbumBar === 'function' && <FhShareAlbumBar album={album} onChanged={reread}/>}
      <PhotosOrgSelectBar sel={sel} album={album} onChanged={reread}/>
      {!list.loading && !list.error && list.items.length === 0 && (
        <Empty title="nothing in this album yet"
               sub={album.can_change_items ? 'Open a photo and choose Add to album, or Select several on the Timeline.' : undefined}/>
      )}
      <PhotosGrid list={list} sel={sel} noun={photosOrgNoun(list)}/>
    </>
  );
};

/* ── favorites ────────────────────────────────────────────────────────── */

const PhotosOrgFavorites = ({ personId }) => {
  const { data, error } = useApiObject('/api/photos/favorites/people', { quiet: true });
  const me = data ? data.me : null;
  const who = personId || me || null;
  const raw = usePagedList(who ? `/api/photos/favorites?person_id=${who}` : null,
    { pageSize: PHOTOS_PAGE_SIZE, key: (h) => h.id, quiet: true });
  const list = { ...raw, items: raw.items.map(photosFromHit) };
  if (error && !data) return <div className="photos-muted">Couldn’t load the favorites.</div>;
  if (!data) return <div className="photos-muted">loading…</div>;
  const people = data.people || [];
  const chosen = people.find((p) => p.id === who);
  return (
    <>
      <div className="photos-org-row" role="group" aria-label="whose favorites">
        {me && (
          <a className={`btn btn-${who === me ? 'primary' : 'secondary'}`} href="#photos/favorites">Mine</a>
        )}
        {people.filter((p) => p.id !== me).map((p) => (
          <a key={p.id} className={`btn btn-${who === p.id ? 'primary' : 'secondary'}`} href={`#photos/favorites/${p.id}`}>
            Liked by {p.name}
          </a>
        ))}
      </div>
      {!who && (
        <Empty title="pick someone"
               sub="Each person has their own favorites. This phone or browser isn’t anyone’s yet, so it can show what others liked but can’t heart photos."/>
      )}
      {who && !list.loading && !list.error && list.items.length === 0 && (
        who === me
          ? <Empty title="no favorites yet" sub="Open a photo and tap the heart. Your favorites are yours; everyone at home can see what you liked."/>
          : <Empty title={`nothing liked by ${(chosen && chosen.name) || 'them'} yet`}/>
      )}
      {who && <PhotosGrid list={list} noun={photosOrgNoun(list)}/>}
    </>
  );
};

/* ── places ───────────────────────────────────────────────────────────── */

const PhotosOrgPlaces = () => {
  const { data, error } = useApiObject('/api/photos/places', { quiet: true });
  if (error && !data) {
    return <Empty title="places aren’t on" sub="An admin turns on Use photo locations in Settings → Photos and videos."
                  action={<PhotosSettingsLink/>}/>;
  }
  if (!data) return <div className="photos-muted">loading…</div>;
  const towns = data.places || [];
  return (
    <>
      <ul className="photos-org-albums">
        {data.at_home && data.at_home.count > 0 && (
          <li><a className="photos-org-album" href="#photos/place/home">
            <PhotosOrgCover cover={null}/><strong>At home</strong>
            <span className="photos-muted">{photosOrgPhotos(data.at_home.count)}</span>
          </a></li>
        )}
        {towns.map((t) => (
          <li key={t.name}>
            <a className="photos-org-album" href={`#photos/place/${encodeURIComponent(t.name)}`}>
              <PhotosOrgCover cover={t.cover}/>
              <strong className="photos-wrap">{t.name}</strong>
              <span className="photos-muted">{photosOrgPhotos(t.count)}</span>
            </a>
          </li>
        ))}
        {data.no_town > 0 && (
          <li><a className="photos-org-album" href="#photos/place/none">
            <PhotosOrgCover cover={null}/><strong>No town found</strong>
            <span className="photos-muted">{photosOrgPhotos(data.no_town)}</span>
          </a></li>
        )}
      </ul>
      {!towns.length && !(data.at_home && data.at_home.count) && !data.no_town && (
        <Empty title="no places yet" sub="Photos that say where they were taken show up here by town, as Domovoi reads them."/>
      )}
    </>
  );
};

const PhotosOrgPlace = ({ name }) => {
  let q = `name=${encodeURIComponent(name)}`;
  let title = name;
  if (name === 'home') { q = 'at_home=true'; title = 'At home'; }
  if (name === 'none') { q = 'no_town=true'; title = 'No town found'; }
  const raw = usePagedList(`/api/photos/places/items?${q}`, { pageSize: PHOTOS_PAGE_SIZE, key: (h) => h.id, quiet: true });
  const list = { ...raw, items: raw.items.map(photosFromHit) };
  return (
    <>
      <div className="photos-org-row">
        <a className="home-link" href="#photos/places">all places</a>
        <strong className="photos-wrap">{title}</strong>
      </div>
      <PhotosGrid list={list} noun={photosOrgNoun(list)}/>
    </>
  );
};

/* ── More like this ───────────────────────────────────────────────────── */

const PhotosOrgSimilar = ({ id }) => {
  const [st, setSt] = React.useState({ items: [], next: null, more: false, loading: true, error: null, capped: false });
  const load = async (cursor) => {
    setSt((p) => ({ ...p, loading: true, error: null }));
    try {
      const r = await apiGet(`/api/photos/items/${id}/similar${cursor ? `?cursor=${encodeURIComponent(cursor)}` : ''}`, { quiet: true });
      setSt((p) => ({ items: (cursor ? p.items : []).concat((r.items || []).map(photosFromHit)),
                      next: r.next_cursor || null, more: !!r.has_more, loading: false, error: null, capped: !!r.capped }));
    } catch (e) { setSt((p) => ({ ...p, loading: false, error: e })); }
  };
  React.useEffect(() => { load(null); }, [id]);
  const list = { items: st.items, total: null, hasMore: false, loading: st.loading, error: null,
                 loadMore: () => {}, retry: () => load(st.next) };
  // No total here: More like this ranks as it goes and shows at most the
  // 300 closest, so the line says just that.
  const footer = st.items.length ? (
    <div className="photos-muted photos-org-row" role="status">
      showing {photosOrgPhotos(st.items.length)} · More like this shows at most the 300 closest
    </div>
  ) : null;
  return (
    <>
      <div className="photos-org-row">
        <a className="home-link" href="#photos">Timeline</a>
        <strong>More like this</strong>
      </div>
      {st.error && !st.items.length && (
        <Empty title="More like this isn’t on" sub={photosOrgErr(st.error)}/>
      )}
      {!st.loading && !st.error && !st.items.length && (
        <Empty title="nothing like it yet" sub="As Domovoi looks at more photos, ones that share what is in them, their album, people or place show up here."/>
      )}
      <PhotosGrid list={list} footer={footer}/>
      <div className="photos-org-row">
        {st.more && <Button disabled={st.loading} onClick={() => load(st.next)}>{st.loading ? 'loading…' : 'Load more'}</Button>}
        {st.capped && <span className="photos-muted">That’s the 300 closest.</span>}
      </div>
    </>
  );
};

/* ── the Timeline's month jump and "On this day" ──────────────────────── */

const PhotosOrgMonthJump = ({ month, onMonth }) => {
  const { data } = useApiObject('/api/photos/months', { quiet: true });
  const months = (data && data.months) || [];
  if (months.length < 2) return null;
  const key = (m) => `${m.year}-${String(m.month).padStart(2, '0')}`;
  return (
    <div className="photos-org-jump">
      <label className="photos-muted" htmlFor="photos-org-month">Jump to</label>
      <select id="photos-org-month" className="cal-inp" value={month} aria-label="Jump to a month"
              onChange={(e) => onMonth(e.target.value)}>
        <option value="">Newest</option>
        {months.map((m) => (
          <option key={key(m)} value={key(m)}>{PHOTOS_ORG_MONTHS[m.month - 1]} {m.year} ({m.count.toLocaleString()})</option>
        ))}
      </select>
    </div>
  );
};

/* In select mode (sel, the Timeline's) a tap selects, as in the grid
 * below it, never opens the details under the select bar. */
const PhotosOrgMemoriesStrip = ({ compact = false, sel = null }) => {
  const { data } = useApiObject('/api/photos/memories', { quiet: true });
  const [open, setOpen] = React.useState(null);
  const [all, setAll] = React.useState({});
  const groups = (data && data.groups) || [];
  if (!groups.length) return null;
  const seeAll = async (year) => {
    try {
      const r = await apiGet(`/api/photos/memories?year=${year}`, { quiet: true });
      const g = (r.groups || [])[0];
      if (g) setAll((p) => ({ ...p, [year]: g.items || [] }));
    } catch { /* the strip stays as it is */ }
  };
  return (
    <section className="photos-org-memories" aria-label="On this day">
      <h3 className="photos-details-h">On this day</h3>
      {groups.map((g) => {
        const items = (all[g.year] || g.items || []).map(photosFromHit);
        return (
          <div key={g.year} className="photos-org-memory">
            <div className="photos-org-row">
              <strong className="photos-wrap">{g.title}</strong>
              <span className="photos-muted">{photosOrgPhotos(g.count)}</span>
              {!compact && g.count > items.length && <Button onClick={() => seeAll(g.year)}>See all</Button>}
              {compact && <a className="home-link" href="#photos">see in Photos</a>}
            </div>
            <div className="photos-org-strip">
              {items.slice(0, compact ? 6 : items.length).map((it) => (
                <PhotosTile key={it.key} item={it}
                            onOpen={sel && sel.selecting ? (x) => sel.toggle(x.id) : (x) => setOpen(x)}
                            selecting={!!(sel && sel.selecting)} selected={!!(sel && sel.selected.has(it.id))}/>
              ))}
            </div>
          </div>
        );
      })}
      {open && <PhotosDetails item={open} onClose={() => setOpen(null)}/>}
    </section>
  );
};

/* ── the details sheet's part ─────────────────────────────────────────── */

const PhotosOrgDetailsExtras = ({ item, d, onClose }) => {
  const [fav, setFav] = React.useState(!!d.favorite);
  const [liked, setLiked] = React.useState(Array.isArray(d.liked_by) ? d.liked_by : null);
  const [albums, setAlbums] = React.useState(Array.isArray(d.albums) ? d.albums : []);
  const [adding, setAdding] = React.useState(false);
  const [msg, setMsg] = React.useState('');
  const id = d.id != null ? d.id : item.id;
  const heart = async () => {
    try {
      const r = fav ? await apiDelete(`/api/photos/items/${id}/favorite`) : await apiPut(`/api/photos/items/${id}/favorite`, {});
      setFav(!!r.favorite);
      if (Array.isArray(r.liked_by)) setLiked(r.liked_by);
    } catch (e) { setMsg(photosOrgErr(e)); }
  };
  const reread = async () => {
    try {
      const r = await apiGet(`/api/photos/items/${id}/albums`, { quiet: true });
      setAlbums(r.albums || []);
    } catch { /* keep what is shown */ }
  };
  return (
    <section className="photos-details-section" aria-label="organize">
      <div className="photos-org-row">
        {d.can_like && (
          <Button icon="heart" aria-pressed={fav} onClick={heart}>{fav ? 'Liked' : 'Like'}</Button>
        )}
        {d.can_organize && <Button icon="folder-plus" onClick={() => setAdding(true)}>Add to album</Button>}
        {d.similar && d.kind === 'image' && (
          <a className="btn btn-secondary" href={`#photos/similar/${id}`} onClick={() => onClose && onClose()}>
            <Icon name="images" size={14}/> More like this
          </a>
        )}
      </div>
      {liked && liked.length > 0 && (
        <div className="photos-muted photos-wrap">Liked by {liked.map((p) => p.name).join(', ')}</div>
      )}
      {albums.length > 0 && (
        <div className="photos-org-row">
          <span className="photos-muted">In</span>
          {albums.map((a) => (
            <a key={a.id} className="photos-person-chip" href={`#photos/album/${a.id}`} onClick={() => onClose && onClose()}>
              <span className="photos-wrap">{a.name}</span>{a.private ? <span className="photos-muted"> · only me</span> : null}
            </a>
          ))}
        </div>
      )}
      {typeof FhShareOwnCopy === 'function' && <FhShareOwnCopy id={id}/>}
      {msg && <div className="photos-muted" role="status">{msg}</div>}
      {adding && <PhotosOrgAddToAlbum ids={[id]} onClose={(done) => { setAdding(false); if (done) { setMsg(done); reread(); } }}/>}
    </section>
  );
};

/* ── the page ─────────────────────────────────────────────────────────── */

const PhotosOrgPage = () => {
  const guest = useGuestViewer();
  const shared = useSharedScreen();
  const [view, setView] = React.useState(() => photosOrgViewOf(currentRoute()));
  React.useEffect(() => {
    const follow = () => {
      const r = currentRoute();
      if (routePage(r) === 'photos') setView(photosOrgViewOf(r));
    };
    window.addEventListener('hashchange', follow);
    return () => window.removeEventListener('hashchange', follow);
  }, []);
  // The Timeline is photos.jsx's page (search, grid, tabs, "On this day").
  if (view.at === 'timeline' || guest) return <PhotosPage/>;
  let body;
  if (view.at === 'favorites') {
    body = shared
      ? <Empty title="not on a shared screen" sub="Who liked which photos is shown on people’s own phones and browsers."/>
      : <PhotosOrgFavorites key={`f${view.id || ''}`} personId={view.id}/>;
  } else if (view.at === 'albums') body = <PhotosOrgAlbums/>;
  else if (view.at === 'album') body = <PhotosOrgAlbum key={`a${view.id}`} id={view.id}/>;
  else if (view.at === 'places' || view.at === 'place') {
    if (shared) body = <Empty title="not on a shared screen" sub="Where photos were taken isn’t shown on a shared screen."/>;
    else body = view.at === 'places' ? <PhotosOrgPlaces/> : <PhotosOrgPlace key={`p${view.name}`} name={view.name}/>;
  } else if (view.at === 'similar') body = <PhotosOrgSimilar key={`s${view.id}`} id={view.id}/>;
  const tab = view.at === 'album' ? 'albums' : view.at === 'place' ? 'places' : view.at === 'similar' ? 'timeline' : view.at;
  return (
    <div className="page photos-page">
      <PageHeader title="Photos" sub="your photos, by what is in them and when"/>
      <PhotosOrgTabs at={tab}/>
      {body}
    </div>
  );
};

window.PhotosPage = PhotosOrgPage;
window.PhotosOrgMemoriesStrip = PhotosOrgMemoriesStrip;
