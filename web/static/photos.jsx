/* Photos and the People in them (1.5.0, media understanding slice 5;
 * design MEDIA-UNDERSTANDING §6, §8, §9 and the owner answers of
 * 2026-11-22; photos only, People inside Photos: owner, 2026-12-06).
 *
 * #photos (Media ▸ Photos): every photo Domovoi has catalogued, newest
 * first, listed at once whether or not it has been looked at yet (a tile
 * not looked at says so, and a line on top says how far it got:
 * understanding only adds captions, places, people and search by what is
 * in them as it finishes), and a search box for words and times ("dog at
 * the beach", "christmas 2023", "snow last winter"). Photos only: videos,
 * a phone's clips in Pictures among them, are on the Videos page (the
 * search asks for `kind=image`, and a video the server sends anyway is
 * left off). The grid loads as it scrolls (data.js usePagedList over the
 * search's next_cursor). A photo opens its details: everything the house
 * worked out about the file: name, folder, size, date, place (locations
 * on), people (faces on, not on a shared screen), the state and its error
 * code, when and with which vision model. The same sheet is a video's Info
 * on the Videos page and on a person's page (frames, transcript and
 * summary, each moment a button that plays from there).
 *
 * #photos/people (Photos ▸ People, the tab beside Photos): the people in
 * the photos and videos. The tab is there only while "Recognize faces" is
 * on, never for a guest or on a shared screen, and not when the server
 * refuses (components.jsx FacesPageStore); without it the page is the
 * photos, and nothing about faces is asked for. The old #faces addresses
 * land here (components.jsx PAGE_ROUTE_MOVES: #faces/person/7 is
 * #photos/people/person/7).
 *   #photos/people              — named people, unnamed groups (the small
 *                                 ones, mostly strangers, behind "show
 *                                 more"), and for an admin the hidden groups;
 *   #photos/people/person/<id>  — a person's photos and videos (a video
 *                                 plays), the faces to check (confirm, not
 *                                 this person), and Forget my face (an
 *                                 admin, or the person's own claimed phone
 *                                 or browser);
 *   #photos/people/group/<id>   — an unnamed group: add a name, hide it,
 *                                 take a face out;
 *   #photos/people/hidden       — an admin's list of hidden groups.
 * Tiers (owner, Q8): the household views, names, confirms, says "not this
 * person" and hides; an admin also merges, splits, moves a named person's
 * faces and shows a hidden group again. The server decides every one
 * (web/backend/api/faces.py); this only leaves off what would be refused.
 * Nothing here asks "who is this?": an unnamed group offers a name field,
 * and the strangers' small groups stay folded away.
 *
 * Every caption, tag and piece of text found in a picture is untrusted
 * text a model or OCR made: rendered only as React text children, never
 * as HTML, and a caption always reads "Might show: …".
 *
 * Data:
 *   GET  /api/media-understanding             · switches and progress (household)
 *   GET  /api/media/search?q=&kind=image&cursor= · the grid and the search (household)
 *   GET  /api/media/items/{id}/details        · one file's details (household)
 *   GET  /api/faces/status|people|hidden      · (household; hidden: admin)
 *   GET  /api/faces/groups/{id}               · a group's faces
 *   GET  /api/faces/people/{id}/items         · a person's photos and videos
 *   POST /api/faces/groups/{id}/name|hide, /face/{id}/confirm|not-this-person,
 *        /merge, /split, /not-same, /people/{id}/forget
 *   GET  /api/faces/suggestions               · "same person?" pairs
 * Thumbnails: /api/images/thumb (photos), /api/videos/poster (videos).
 */

const PHOTOS_SETTINGS_HREF = '#settings/photos-and-videos';
const PHOTOS_PAGE_SIZE = 40;
// How the photos are ordered (remembered by this browser).
const PHOTOS_SORTS = [{ v: 'newest', l: 'Newest first' }, { v: 'oldest', l: 'Oldest first' }];
const PHOTOS_SORT_KEY = 'domovoi.sort.photos';
// The page's two tabs (#photos/all, #photos/people); People only while
// faces are shown here (PhotosPage).
const PHOTOS_TABS = [{ id: 'all', label: 'Photos' }, { id: 'people', label: 'People' }];
// The organizing views' addresses (1.6.0, photos_organize.jsx), known to the
// route tab so a click on Favorites, Albums or Places isn't rewritten back to
// #photos before that page takes over (PHO-22). Never drawn as tabs here.
const PHOTOS_ORG_ROUTES = ['favorites', 'albums', 'album', 'places', 'place', 'similar'].map((id) => ({ id, label: id }));
const PHOTOS_ROUTE_TABS = PHOTOS_TABS.concat(PHOTOS_ORG_ROUTES);

// The People view an address names, from what follows #photos/people:
// [] | ['person', id] | ['group', id] | ['hidden'].
const peopleViewOf = (rest) => {
  const parts = Array.isArray(rest) ? rest : [];
  const id = Number(parts[1]);
  if ((parts[0] === 'person' || parts[0] === 'group') && Number.isInteger(id) && id > 0) return { at: parts[0], id };
  if (parts[0] === 'hidden') return { at: 'hidden' };
  return { at: 'home' };
};
const peopleHref = (v) => (v.at === 'home' ? '#photos/people'
  : v.at === 'hidden' ? '#photos/people/hidden' : `#photos/people/${v.at}/${v.id}`);

// `v`: the list's word for the file, which lets the browser keep the
// picture for good.
const photosThumbUrl = (libraryId, path, size = 'm', v = null) => withDeviceToken(
  `${API_BASE}/api/images/thumb?library_id=${encodeURIComponent(libraryId)}`
  + `&path=${encodeURIComponent(path)}&size=${size}` + (v ? `&v=${encodeURIComponent(v)}` : ''));
const photosRawUrl = (libraryId, path) => withDeviceToken(
  `${API_BASE}/api/images/raw?library_id=${encodeURIComponent(libraryId)}`
  + `&path=${encodeURIComponent(path)}`);
const photosPosterUrl = (libraryId, path) => withDeviceToken(
  `${API_BASE}/api/videos/poster?library_id=${encodeURIComponent(libraryId)}`
  + `&path=${encodeURIComponent(path)}`);

const photosDay = (iso) => {
  if (!iso) return '';
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? '' : d.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' });
};

const photosCount = (n) => (typeof n === 'number' ? n.toLocaleString() : '0');

// A search hit and a person's item, as one shape for the tile and details.
const photosFromHit = (h) => ({
  key: `i${h.id}`, id: h.id, library_id: h.library_id, path: h.path, name: h.name || String(h.path || '').split('/').pop(),
  kind: h.kind, taken_at: h.taken_at, date_from: h.date_from, might_show: h.might_show || null,
  tags: Array.isArray(h.tags) ? h.tags : [], text: h.text || null, analysed: h.analysed !== false,
  state: typeof h.state === 'string' ? h.state : null,
  at_s: typeof h.at_s === 'number' ? h.at_s : null,
  v: h.v || null,
});

const photosFromPersonItem = (it) => ({
  key: `i${it.item_id}`, id: it.item_id, library_id: it.library_id, path: it.rel_path,
  name: String(it.rel_path || '').split('/').pop(), kind: it.kind, taken_at: it.taken_at, date_from: null,
  might_show: null, tags: [], text: null, analysed: true,
  at_s: Array.isArray(it.moments) && it.moments.length ? it.moments[0] : null,
  confirmed: it.confirmed,
  v: it.v || null,
});

/* One tile of the grid: the picture and its date, nothing more (owner,
 * 2026-12-06: no "Might show" guess under the tiles; it is in the
 * details). Its label is the file's name, never a caption. A video also
 * gets an "Info" button over its corner (its details); a photo opens its
 * details by a tap on the tile itself. */
const PhotosTile = ({ item, onOpen, onInfo, selecting = false, selected = false }) => {
  const video = item.kind === 'video';
  // A picture not made yet (204) loads when the worker says it is saved.
  const thumb = useMediaThumb(video ? photosPosterUrl(item.library_id, item.path)
                                    : photosThumbUrl(item.library_id, item.path, 'm', item.v));
  return (
    <div className="photos-tile-wrap">
      <button type="button" className={`photos-tile${selected ? ' photos-tile-selected' : ''}`} onClick={() => onOpen(item)}
              aria-pressed={selecting ? selected : undefined}
              aria-label={`${selecting ? (selected ? 'unselect' : 'select') : (video ? 'play' : 'open')} ${item.name}`}>
        <span className="photos-tile-img">
          <img src={thumb.src} onError={thumb.onError}
               style={thumb.waiting ? { visibility: 'hidden' } : undefined}
               alt="" loading="lazy" decoding="async" draggable={false}/>
          {selecting && (
            <span className="photos-tile-check" aria-hidden="true">
              <Icon name={selected ? 'check' : 'square'} size={16}/>
            </span>
          )}
          {video && (
            <span className="photos-tile-badge">
              <Icon name="play" size={12}/>
              {item.at_s != null ? <span className="mono">{fmtDur(item.at_s)}</span> : null}
            </span>
          )}
        </span>
        <span className="photos-tile-text">
          <span className="photos-muted">{photosDay(item.taken_at)}</span>
        </span>
      </button>
      {video && onInfo && item.id != null && !selecting && (
        <button type="button" className="photos-tile-info" title="Info"
                aria-label={`info about ${item.name}`} onClick={() => onInfo(item)}>
          <Icon name="info" size={14}/><span>Info</span>
        </button>
      )}
    </div>
  );
};

// What the runner's state means, in words.
const PHOTOS_STATES = {
  pending: 'waiting to be looked at',
  running: 'being looked at now',
  done: 'looked at',
  failed: 'couldn’t be read',
  skipped: 'skipped',
};

const photosWhen = (iso) => {
  if (!iso) return '';
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? '' : d.toLocaleString(undefined, {
    year: 'numeric', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
};

// A moment in a video: a button that opens the player there, or plain
// text when there is no player to open.
const PhotosMoment = ({ at, onPlayAt }) => (onPlayAt
  ? <button type="button" className="photos-moment mono" aria-label={`play from ${fmtDur(at)}`}
            onClick={() => onPlayAt(at)}>{fmtDur(at)}</button>
  : <span className="photos-moment mono">{fmtDur(at)}</span>);

const PhotosFact = ({ label, children }) => (
  <div className="photos-fact">
    <dt className="photos-muted">{label}</dt>
    <dd className="photos-wrap">{children}</dd>
  </div>
);

/* The people in a photo or video (only while faces are on, never on a
 * shared screen: the server leaves `faces` out then). A named person
 * links to their page, an unnamed group to its page; a suggestion says
 * so. A face in a hidden group reaches an admin only. */
const PhotosDetailsPeople = ({ faces, video, onPlayAt }) => {
  if (!faces.length) return <div className="photos-muted">No faces found.</div>;
  return (
    <ul className="photos-people-list">
      {faces.map((f, i) => {
        const label = f.name
          ? `${f.name}${f.confirmed ? '' : ' (suggested)'}`
          : (f.hidden ? 'a hidden group' : 'someone not named yet');
        const href = f.person_id != null && f.name ? peopleHref({ at: 'person', id: f.person_id })
          : (f.group_id != null ? peopleHref({ at: 'group', id: f.group_id }) : null);
        return (
          <li key={i} className="photos-line">
            {video && f.at_s != null && <PhotosMoment at={f.at_s} onPlayAt={onPlayAt}/>}
            {href ? <a className="home-link photos-wrap" href={href}>{label}</a>
                  : <span className="photos-wrap">{label}</span>}
          </li>
        );
      })}
    </ul>
  );
};

/* The full details of one photo or video: the file (name, folder, size,
 * date, place), what the house worked out (the state, when, which vision
 * model; the caption, tags, text, people) and, for a video, its frames,
 * transcript and summary, each moment a button that opens the player
 * there. Read from GET /api/media/items/{id}/details. Esc or the backdrop
 * closes it. Every string from the server is a text child. */
const PhotosDetails = ({ item, onClose, onPlayAt }) => {
  React.useEffect(() => {
    const onKey = (e) => { if (e.key === 'Escape') onClose(); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);
  // By its catalogue id (Photos), or by its library and path (Videos,
  // whose list names files: `byPath`).
  let path = null;
  if (item.id != null) path = `/api/media/items/${item.id}/details`;
  else if (item.byPath && item.library_id && item.path) {
    path = `/api/media/items/details?library_id=${encodeURIComponent(item.library_id)}&path=${encodeURIComponent(item.path)}`;
  }
  const { data: d, error } = useApiObject(path, { quiet: true });
  const notCatalogued = !!(error && !d && error.status === 404 && item.byPath);
  const [extra, setExtra] = React.useState({ frames: [], transcript: [], framesPage: null, transcriptPage: null });
  const [busy, setBusy] = React.useState(false);
  const video = item.kind === 'video';

  const more = async (which) => {
    const page = which === 'frames' ? (extra.framesPage || (d && d.frames_page)) : (extra.transcriptPage || (d && d.transcript_page));
    if (!page || !page.more || busy) return;
    setBusy(true);
    try {
      const q = which === 'frames' ? `frames_from=${page.next}` : `segments_from=${page.next}`;
      const r = await apiGet(`${path}${path.includes('?') ? '&' : '?'}${q}`);
      setExtra((x) => (which === 'frames'
        ? { ...x, frames: x.frames.concat(r.frames || []), framesPage: r.frames_page }
        : { ...x, transcript: x.transcript.concat(r.transcript || []), transcriptPage: r.transcript_page }));
    } catch { /* the button stays; a later tap tries again */ } finally { setBusy(false); }
  };

  // Until the details come (or when they can't), what the grid already
  // knows about it.
  const known = (
    <>
      {item.taken_at && (
        <div className="photos-muted">
          {photosDay(item.taken_at)}{item.date_from === 'file' ? ' (the file’s date)' : ''}
        </div>
      )}
      {item.might_show && <div className="photos-wrap">Might show: {item.might_show}</div>}
      {item.tags && item.tags.length > 0 && <div className="photos-muted photos-wrap">{item.tags.join(', ')}</div>}
      {item.text && <div className="photos-found-text">Text in it: {item.text}</div>}
    </>
  );
  let body;
  if (!path) body = known;
  else if (notCatalogued) {
    body = (
      <>
        {known}
        <div className="photos-details-note">
          <strong>Not looked at yet</strong>
          <div className="photos-muted">
            Domovoi hasn’t looked at this video yet. With Understand photos and videos on, it finds new videos
            within the hour and looks at them at night and when the house is quiet.
          </div>
          <PhotosSettingsLink/>
        </div>
      </>
    );
  } else if (error && !d) body = <>{known}<div className="photos-muted">Couldn’t load the rest of the details.</div></>;
  else if (!d) body = <>{known}<div className="photos-muted">loading…</div></>;
  else {
    const u = d.understanding || {};
    const a = d.analysis || {};
    const tags = Array.isArray(d.tags) ? d.tags : [];
    const frames = (Array.isArray(d.frames) ? d.frames : []).concat(extra.frames);
    const transcript = (Array.isArray(d.transcript) ? d.transcript : []).concat(extra.transcript);
    const framesPage = extra.framesPage || d.frames_page;
    const transcriptPage = extra.transcriptPage || d.transcript_page;
    const anything = !!(d.might_show || tags.length || d.text || frames.length || transcript.length || d.summary);
    const analysed = a.state === 'done' || anything;
    const folder = d.folder ? `${d.library} › ${d.folder}` : d.library;
    body = (
      <>
        <dl className="photos-facts">
          <PhotosFact label="File">{d.name}</PhotosFact>
          <PhotosFact label="Folder">{folder}</PhotosFact>
          <PhotosFact label="Size">{fmtBytes(d.size_bytes)}</PhotosFact>
          {video && d.duration_s != null && <PhotosFact label="Length">{fmtDur(d.duration_s)}</PhotosFact>}
          {d.taken_at && (
            <PhotosFact label={d.date_from === 'photo' ? 'Taken' : 'Date'}>
              {photosWhen(d.taken_at)}{d.date_from === 'file' ? ' (the file’s date)' : ''}
            </PhotosFact>
          )}
          {u.places_shown && d.place && <PhotosFact label="Place">{d.place}</PhotosFact>}
          <PhotosFact label="State">
            {PHOTOS_STATES[a.state] || a.state}
            {a.state === 'running' && a.stage ? ` (${a.stage})` : ''}
            {a.error_code ? <> · <span className="mono">{a.error_code}</span></> : null}
          </PhotosFact>
          {a.analysed_at && <PhotosFact label="Analysed">{photosWhen(a.analysed_at)}</PhotosFact>}
          {a.vision_model && <PhotosFact label="Vision model"><span className="mono">{a.vision_model}</span></PhotosFact>}
        </dl>
        {d.missing && <div className="photos-muted">This file wasn’t there at the last look at the folder.</div>}
        {typeof PhotosOrgDetailsExtras === 'function' && <PhotosOrgDetailsExtras item={item} d={d} onClose={onClose}/>}

        {!u.on && (
          <div className="photos-details-note">
            <strong>Understanding is off</strong>
            <div className="photos-muted">Domovoi looks at photos and videos only while it is on.</div>
            <PhotosSettingsLink/>
          </div>
        )}
        {u.on && !analysed && (a.state === 'failed' || a.state === 'skipped') && (
          <div className="photos-details-note">
            <strong>{a.state === 'failed' ? 'Couldn’t be analysed' : 'Skipped'}</strong>
            <div className="photos-muted">Domovoi tries again if the file changes.</div>
          </div>
        )}
        {u.on && !analysed && a.state !== 'failed' && a.state !== 'skipped' && (
          <div className="photos-details-note">
            <strong>Not analysed yet</strong>
            <div className="photos-muted">Domovoi looks at photos and videos at night and when the house is quiet.</div>
          </div>
        )}

        {d.might_show && <div className="photos-wrap">Might show: {d.might_show}</div>}
        {tags.length > 0 && <div className="photos-muted photos-wrap">{tags.join(', ')}</div>}
        {d.text && <div className="photos-found-text">Text in it: {d.text}{d.text_cut ? ' …' : ''}</div>}

        {video && d.summary && (
          <section className="photos-details-section" aria-label="summary">
            <h3 className="photos-details-h">Summary</h3>
            {d.summary.suggested_title && <div className="photos-wrap"><strong>{d.summary.suggested_title}</strong></div>}
            {d.summary.text && <div className="photos-found-text">{d.summary.text}</div>}
          </section>
        )}

        {u.faces_shown && Array.isArray(d.faces) && (analysed || d.faces.length > 0) && (
          <section className="photos-details-section" aria-label="people">
            <h3 className="photos-details-h">People</h3>
            <PhotosDetailsPeople faces={d.faces} video={video} onPlayAt={onPlayAt}/>
          </section>
        )}

        {video && frames.length > 0 && (
          <section className="photos-details-section" aria-label="frames">
            <h3 className="photos-details-h">What it might show</h3>
            <ul className="photos-lines">
              {frames.map((f, i) => (
                <li key={i} className="photos-line">
                  <PhotosMoment at={f.at_s} onPlayAt={onPlayAt}/>
                  <span className="photos-line-text">
                    {f.might_show && <span className="photos-wrap">Might show: {f.might_show}</span>}
                    {Array.isArray(f.tags) && f.tags.length > 0 && <span className="photos-muted photos-wrap">{f.tags.join(', ')}</span>}
                    {f.text && <span className="photos-found-text">Text in it: {f.text}</span>}
                  </span>
                </li>
              ))}
            </ul>
            {framesPage && framesPage.more && (
              <Button onClick={() => more('frames')} disabled={busy}>show more frames</Button>
            )}
          </section>
        )}

        {video && transcript.length > 0 && (
          <section className="photos-details-section" aria-label="transcript">
            <h3 className="photos-details-h">What is said</h3>
            <ul className="photos-lines">
              {transcript.map((t, i) => (
                <li key={i} className="photos-line">
                  <PhotosMoment at={t.start_s} onPlayAt={onPlayAt}/>
                  <span className="photos-line-text photos-found-text">{t.text}</span>
                </li>
              ))}
            </ul>
            {transcriptPage && transcriptPage.more && (
              <Button onClick={() => more('transcript')} disabled={busy}>show more of what is said</Button>
            )}
          </section>
        )}

        {(d.might_show || frames.some((f) => f.might_show) || (d.summary && d.summary.text)) && (
          <div className="photos-muted">A description is a computer’s guess at what a picture shows, and is sometimes wrong.</div>
        )}
      </>
    );
  }

  return (
    <div className="photos-scrim" onClick={onClose}>
      <div role="dialog" aria-modal="true" aria-label={item.name} className="photos-details"
           onClick={(e) => e.stopPropagation()}>
        <div className="photos-details-head">
          <strong className="photos-wrap">{item.name}</strong>
          <IconButton name="x" title="close" aria-label="close" onClick={onClose}/>
        </div>
        <img className="photos-details-img" alt=""
             src={video ? photosPosterUrl(item.library_id, item.path) : photosThumbUrl(item.library_id, item.path, 'xl', item.v)}/>
        <div className="photos-details-body">
          <div className="photos-details-acts">
            {video && onPlayAt && <Button variant="primary" icon="play" onClick={() => onPlayAt(0)}>play</Button>}
            {!video && (
              <a className="btn btn-secondary" href={photosRawUrl(item.library_id, item.path)} target="_blank" rel="noopener noreferrer">
                <Icon name="external-link" size={14}/> open full size
              </a>
            )}
          </div>
          {body}
        </div>
      </div>
    </div>
  );
};

/* The grid, its footer (load as you scroll) and the photo / video it
 * opens. `list` is a usePagedList whose items are already in the tile
 * shape. A video's tile plays it; its Info button (on the tile and in the
 * player) opens its details, whose moments play it from there. */
const PhotosGrid = ({ list, noun = 'photos and videos', sel = null, footer = undefined }) => {
  const [open, setOpen] = React.useState(null);
  const [playing, setPlaying] = React.useState(null);
  const asVideo = (item) => ({ library_id: item.library_id, rel: item.path, name: item.name });
  const pick = (item) => {
    if (item.kind === 'video') {
      setPlaying({ item, video: asVideo(item), resumeSec: item.at_s || 0, startSec: null });
    } else setOpen(item);
  };
  const playAt = (item) => (at) => {
    setOpen(null);
    setPlaying({ item, video: asVideo(item), resumeSec: 0, startSec: Math.max(0, Number(at) || 0) });
  };
  const info = (item) => { setPlaying(null); setOpen(item); };
  const canPlay = typeof VideoOverlay === 'function';
  return (
    <>
      <div className="photos-grid">
        {list.items.map((it) => (
          <PhotosTile key={it.key} item={it} onInfo={info}
                      onOpen={sel && sel.selecting ? (x) => sel.toggle(x.id) : pick}
                      selecting={!!(sel && sel.selecting)} selected={!!(sel && sel.selected.has(it.id))}/>
        ))}
      </div>
      {footer !== undefined ? footer : <PagedListFooter list={list} noun={noun}/>}
      {open && <PhotosDetails item={open} onClose={() => setOpen(null)}
                              onPlayAt={open.kind === 'video' && canPlay ? playAt(open) : null}/>}
      {playing && canPlay && (
        <VideoOverlay video={playing.video} resumeSec={playing.resumeSec} startSec={playing.startSec}
                      onInfo={playing.item && playing.item.id != null ? () => info(playing.item) : null}
                      onClose={() => setPlaying(null)}/>
      )}
    </>
  );
};

const PhotosSettingsLink = () => (
  <a className="home-link" href={PHOTOS_SETTINGS_HREF}>Settings → Chat &amp; AI → Photos and videos</a>
);

// The photos' totals from GET /api/media-understanding (photos only: the
// videos are on the Videos page, and this page counts what it lists).
const photosTotals = (mu) => {
  const p = (mu && mu.progress) || {};
  const get = (k) => (p.photos && p.photos[k]) || 0;
  return { done: get('done'), left: get('left'), total: get('total'), failed: get('failed') };
};

/* Why the grid is empty, said plainly, when the catalogue has no photo to
 * list: the first look at the folders hasn't found one yet (1.6.0: the
 * catalogue walks the folders with understanding off too, and says so).
 * Either way, Files has the pictures meanwhile. */
const PhotosNotReady = ({ mu, admin }) => {
  const s = (mu && mu.settings) || {};
  const files = <a className="home-link" href="#files">Files</a>;
  if (!s.enabled) {
    return (
      <Empty title="no photos found yet"
             sub={`Domovoi looks through Pictures and the other media folders every hour and lists your photos here by date. Videos are on the Videos page. Understanding photos and videos is off, so it doesn’t search by what is in them; ${admin ? 'turn it on' : 'an admin turns it on'} in Settings. Files shows the folders as they are.`}
             action={<><PhotosSettingsLink/> · {files}</>}/>
    );
  }
  return (
    <Empty title="no photos found yet"
           sub="Domovoi looks through Pictures and the other media folders every hour (Rescan in Settings looks now), and lists them here as it finds them. Videos are on the Videos page; Files shows the folders as they are."
           action={<><PhotosSettingsLink/> · {files}</>}/>
  );
};

/* The line above the grid while some aren't looked at yet: the photos
 * are all listed; understanding only adds to them. Off, it
 * says who can turn it on: the admin gets the Settings link, everyone
 * else "An admin turns it on", as the empty page does (PHO-03). */
const PhotosProgressLine = ({ mu, admin }) => {
  const s = (mu && mu.settings) || {};
  const t = photosTotals(mu);
  // A shared screen never matches towns (search drops place words there).
  const shared = useSharedScreen();
  if (!s.enabled) {
    return (
      <div className="photos-progress" role="status">
        <span>Understanding is off: these are listed by date, and found by their file names{s.places && !shared ? ' and towns' : ''}.</span>
        {admin ? <>{' '}<PhotosSettingsLink/></> : <span> An admin turns it on in Settings.</span>}
      </div>
    );
  }
  if (t.left === 0) return null;
  return (
    <div className="photos-progress" role="status">
      <span>
        {t.done === 0 ? 'None' : photosCount(t.done)} of {photosCount(t.total)} looked at so far.
        {' '}Search by what is in them, descriptions, places and people fill in as Domovoi looks at the rest,
        at night and when the house is quiet.
      </span>
      {' '}<PhotosSettingsLink/>
    </div>
  );
};

/* The Photos tab: every catalogued photo, its search and the progress
 * line. Mounted only while it shows, so the People tab asks for none of it. */
const PhotosLibrary = ({ guest }) => {
  const admin = useAdminSignedIn();
  const { data: mu, error: muErr } = useApiObject(guest ? null : '/api/media-understanding',
    { quiet: true, eventTypes: ['media_understanding.changed'] });
  const [q, setQ] = React.useState('');
  const [asked, setAsked] = React.useState('');
  // Photos only (owner, 2026-12-06): videos live on the Videos page.
  const kind = 'image';
  // Photos organizing (1.6.0, photos_organize.jsx): the Timeline (date
  // taken, newest first, with a month jump), "On this day" and select
  // mode. Without that file the page is the search grid it was.
  const org = typeof PHOTOS_ORG_TIMELINE === 'object' ? PHOTOS_ORG_TIMELINE : null;
  const [month, setMonth] = React.useState('');
  const sel = typeof usePhotosOrgSelect === 'function' ? usePhotosOrgSelect() : null;
  const [sort, setSort] = usePersistedState(PHOTOS_SORT_KEY, 'newest', PHOTOS_SORTS.map((o) => o.v));

  // Every catalogued photo is listed at once, looked at or not (the
  // Timeline, or the search with no words: the catalogue, newest first);
  // what understanding works out only adds to the tiles as it lands.
  // Photos only: a video the server sends anyway is left off (it is on the
  // Videos page).
  const totals = photosTotals(mu);
  const ready = !!(mu && totals.total > 0);
  let path = null;
  if (ready && org && !asked) path = org.path(kind, month, sort);
  else if (ready) {
    // A search's results are best match first: the order chosen is for the
    // list of everything, and its control is not there while searching.
    path = `/api/media/search?q=${encodeURIComponent(asked)}&kind=${kind}`
      + (!asked && sort !== 'newest' ? `&sort=${sort}` : '');
  }
  const raw = usePagedList(path, { pageSize: PHOTOS_PAGE_SIZE, key: (h) => h.id, quiet: true });
  const list = { ...raw, items: raw.items.map(photosFromHit).filter((it) => it.kind !== 'video') };

  const submit = (e) => { if (e && e.preventDefault) e.preventDefault(); setAsked(q.trim()); };
  const clear = () => { setQ(''); setAsked(''); };

  if (guest) return <PairedOnlyEmpty what="the household’s photos"/>;
  if (muErr && !mu) return <PairedOnlyEmpty what="the household’s photos"/>;
  if (!mu) return <div className="photos-muted">loading…</div>;
  if (!ready) return <PhotosNotReady mu={mu} admin={admin}/>;
  const videos = <a className="home-link" href="#videos">Videos</a>;
  return (
    <>
      <PhotosProgressLine mu={mu} admin={admin}/>
      <form className="photos-search" role="search" onSubmit={submit}>
        <input type="search" className="cal-inp" aria-label="Search photos" maxLength={300}
               placeholder="dog at the beach, christmas 2023, snow last winter" value={q}
               onChange={(e) => setQ(e.target.value)}/>
        <Button type="submit" variant="primary" icon="search">Search</Button>
        {asked && <Button type="button" icon="x" onClick={clear}>clear</Button>}
      </form>
      {org && !asked && <PhotosOrgMemoriesStrip sel={sel}/>}
      {!asked && (
        <div className="photos-sort">
          <label className="photos-muted" htmlFor="photos-sort">Order</label>
          <select id="photos-sort" className="cal-inp" value={sort} aria-label="Order photos by"
                  onChange={(e) => setSort(e.target.value)}>
            {PHOTOS_SORTS.map((o) => <option key={o.v} value={o.v}>{o.l}</option>)}
          </select>
        </div>
      )}
      {org && !asked && <PhotosOrgMonthJump kind={kind} month={month} onMonth={setMonth}/>}
      {sel && <PhotosOrgSelectBar sel={sel} items={list.items}/>}
      {!list.loading && !list.error && list.items.length === 0 && (
        asked
          ? <Empty title="nothing found" sub="Try other words, or a time like “last summer” or “2023”."/>
          : <Empty title="no photos yet" sub="Put them in the Pictures library. Videos are on the Videos page." action={videos}/>
      )}
      <PhotosGrid list={list} sel={sel} noun="photos"/>
    </>
  );
};

/* Media ▸ Photos: the photos, and beside them the People tab while faces
 * are shown here: "Recognize faces" on (FacesPageStore: the server's
 * answer; a refusal or no answer yet is "no"), not a guest, not a shared
 * screen. Without it there is no tab, and an old People address
 * (#faces, #photos/people/…) shows the photos. */
const PhotosPage = () => {
  const guest = useGuestViewer();
  const shared = useSharedScreen();
  const facesOn = useFacesPage();
  const [tab, setTab, rest] = useRouteTab('photos', typeof PhotosOrgTabs === 'function' ? PHOTOS_ROUTE_TABS : PHOTOS_TABS, 'all');
  const peopleShown = !!facesOn && !guest && !shared;
  const onPeople = peopleShown && tab === 'people';
  return (
    <div className="page photos-page">
      <PageHeader title="Photos"
                  sub={onPeople ? 'the people in your photos and videos; only this household sees them'
                                : 'your photos, by what is in them and when'}/>
      {/* One tab strip. With photos organizing (1.6.0, photos_organize.jsx)
          it is Timeline · Favorites · Albums · People · Places, People under
          the same rule as here; without it, Photos · People. */}
      {typeof PhotosOrgTabs === 'function' && !guest
        ? <PhotosOrgTabs at={onPeople ? 'people' : 'timeline'}/>
        : peopleShown && (
          <div className="photos-tabs">
            <Tabs tabs={PHOTOS_TABS} value={onPeople ? 'people' : 'all'} onChange={setTab}/>
          </div>
        )}
      {onPeople ? <PhotosPeople rest={rest}/> : <PhotosLibrary guest={guest}/>}
    </div>
  );
};

/* ── People (the faces) ──────────────────────────────────────────────── */

/* The server's small square picture of one face in a photo. */
// `k`: an admin-only listing's pass for a hidden group's face.
const facesCropUrl = (face) => withDeviceToken(
  `${API_BASE}/api/faces/face/${face.face_id}/thumb${face.k ? `?k=${encodeURIComponent(face.k)}` : ''}`);

/* Loads when it scrolls near; a picture not made yet (204) loads when the
 * worker says it is saved. */
const FacesPhotoCrop = ({ face, size }) => {
  const thumb = useMediaThumb(facesCropUrl(face));
  return (
    <span className="faces-crop" style={{ width: size, height: size }}>
      <img src={thumb.src} onError={thumb.onError} alt="a face" loading="lazy" decoding="async" draggable={false}
           style={{ width: '100%', height: '100%', objectFit: 'cover',
                    visibility: thumb.waiting ? 'hidden' : 'visible' }}/>
    </span>
  );
};

/* One face. A face in a video shows the video's poster instead (there is
 * no frame to crop from). */
const FacesCrop = ({ face, size = 72 }) => {
  if (!face) return <span className="faces-crop" style={{ width: size, height: size }} aria-hidden="true"/>;
  if (face.kind === 'video') {
    return (
      <span className="faces-crop" style={{ width: size, height: size }}>
        <img src={photosPosterUrl(face.library_id, face.rel_path)} alt="" loading="lazy"
             style={{ width: '100%', height: '100%', objectFit: 'cover' }}/>
      </span>
    );
  }
  return <FacesPhotoCrop face={face} size={size}/>;
};

// A person's or group's best face: `cover` as the list gave it, else (a
// server that gives none) asked for.
const FacesPersonThumb = ({ groupId, cover, size = 72 }) => {
  const ask = cover === undefined && groupId;
  const { data } = useApiObject(ask ? `/api/faces/groups/${groupId}?limit=1` : null, { quiet: true });
  const face = cover !== undefined ? cover
    : (data && Array.isArray(data.faces) ? data.faces[0] : null);
  return <FacesCrop face={face} size={size}/>;
};

const facesErr = (e) => {
  const d = e && e.detail && e.detail.detail;
  return typeof d === 'string' ? d : apiErrorText(e);
};

/* A face's file and, in a video, its appearance (first to last sighting),
 * as a line under it. */
const facesSpan = (face) => {
  if (face.at_s == null) return '';
  const end = typeof face.end_s === 'number' ? face.end_s : null;
  return end != null && end - face.at_s >= 1 ? `${fmtDur(face.at_s)}–${fmtDur(end)}` : fmtDur(face.at_s);
};
const FacesFaceLabel = ({ face }) => (
  <span className="photos-muted photos-wrap faces-face-label">
    {String(face.rel_path || '').split('/').pop()}
    {face.at_s != null ? ` · ${facesSpan(face)}` : ''}
  </span>
);

/* A grid of faces with per-face actions (`actions(face)`), and checkboxes
 * when `selectable` (an admin's split). */
const FacesFaceGrid = ({ faces, actions, selectable, selected, onToggle }) => (
  <div className="faces-grid">
    {faces.map((f) => (
      <div key={f.face_id} className="faces-face">
        <FacesCrop face={f} size={96}/>
        <FacesFaceLabel face={f}/>
        {f.suggested && <span className="photos-muted">suggested</span>}
        <div className="faces-face-acts">
          {selectable && (
            <label className="faces-pick">
              <input type="checkbox" checked={!!selected[f.face_id]} onChange={() => onToggle(f.face_id)}/>
              <span>select</span>
            </label>
          )}
          {actions(f)}
        </div>
      </div>
    ))}
  </div>
);

/* Put groups together and offer to undo it: the toast stays until it is
 * dismissed, or Undo is pressed. `after` re-reads what is on screen. */
const facesMerge = async (fire, into, groups, after) => {
  const r = await apiPost('/api/faces/merge', { into, groups });
  const undo = async () => {
    try {
      await apiPost('/api/faces/merge/undo', { undo: r.undo });
      fire('undone', { tone: 'ok' });
    } catch (e) { fire(`not undone: ${facesErr(e)}`, { tone: 'warn' }); }
    if (after) after();
  };
  fire('put together', r && r.undo
    ? { tone: 'ok', stay: true, help: false, actions: [{ label: 'Undo', onClick: undo }] }
    : { tone: 'ok' });
};

/* Name a group: an existing person (the same people voice ID knows) or a
 * new name. */
const FacesNameForm = ({ label, busy, onName }) => {
  const [name, setName] = React.useState('');
  const { items: people } = useApiList('/api/people', { quiet: true });
  const send = (e) => {
    if (e && e.preventDefault) e.preventDefault();
    const n = name.trim();
    if (!n) return;
    const hit = (people || []).find((p) => p && typeof p.name === 'string' && p.name.trim().toLowerCase() === n.toLowerCase());
    onName(hit ? { person_id: hit.id } : { name: n });
  };
  return (
    <form className="faces-name-form" onSubmit={send}>
      <input className="cal-inp" aria-label={label} placeholder="a name" list="faces-people" value={name}
             maxLength={80} onChange={(e) => setName(e.target.value)}/>
      <datalist id="faces-people">
        {(people || []).map((p) => <option key={p.id} value={p.name}/>)}
      </datalist>
      <Button type="submit" variant="primary" icon="check" disabled={busy || !name.trim()}>{label}</Button>
    </form>
  );
};

/* Merge another group into this one (admin): unnamed groups and other
 * people. */
const FacesMergeForm = ({ into, overview, busy, onMerge }) => {
  const [pick, setPick] = React.useState('');
  const options = [
    ...((overview && overview.people) || []).filter((p) => p.group_id !== into)
      .map((p) => ({ id: p.group_id, label: `${p.name} (${photosCount(p.faces)} faces)` })).filter((o) => o.id != null),
    ...((overview && overview.groups) || []).filter((g) => g.group_id !== into)
      .map((g) => ({ id: g.group_id, label: `unnamed group ${g.group_id} (${photosCount(g.faces)} faces)` })),
  ];
  if (!options.length) return null;
  return (
    <div className="faces-name-form">
      <select className="cal-inp" aria-label="merge which group into this one" value={pick}
              onChange={(e) => setPick(e.target.value)}>
        <option value="">same person as…</option>
        {options.map((o) => <option key={o.id} value={String(o.id)}>{o.label}</option>)}
      </select>
      <Button icon="merge" disabled={busy || !pick} onClick={() => onMerge(Number(pick))}>merge</Button>
    </div>
  );
};

/* "Same person?": pairs the house isn't sure enough to group itself, each
 * answered in one tap. Nothing at all when there is nothing to ask. */
const FacesSameCard = ({ fire, onDone }) => {
  const { data, refresh } = useApiObject('/api/faces/suggestions', { quiet: true });
  const [busy, setBusy] = React.useState(false);
  const list = (data && data.suggestions) || [];
  if (!list.length) return null;
  const answer = async (fn) => {
    if (busy) return;
    setBusy(true);
    try {
      await fn();
    } catch (e) { fire(`not done: ${facesErr(e)}`, { tone: 'warn' }); }
    finally { setBusy(false); refresh(); onDone(); }
  };
  return (
    <Card title="same person?" sub="these look alike, but Domovoi isn’t sure">
      <div className="faces-same">
        {list.map(({ into, other }) => (
          <div key={`${into.group_id}:${other.group_id}`} className="faces-same-pair">
            <div className="faces-row">
              <FacesCrop face={into.cover} size={96}/>
              <FacesCrop face={other.cover} size={96}/>
            </div>
            {into.name && <span className="photos-wrap">Is this {into.name}?</span>}
            <div className="faces-face-acts">
              <Button variant="primary" icon="check" disabled={busy}
                      onClick={() => answer(() => facesMerge(fire, into.group_id, [other.group_id], () => { refresh(); onDone(); }))}>
                Yes, same person
              </Button>
              <Button icon="x" disabled={busy || !into.cover || !other.cover}
                      onClick={() => answer(() => apiPost('/api/faces/not-same', { faces: [into.cover.face_id, other.cover.face_id] }))}>
                No
              </Button>
            </div>
          </div>
        ))}
      </div>
    </Card>
  );
};

const FacesOverview = ({ admin, go, fire }) => {
  const [more, setMore] = React.useState(false);
  const { data, error, refresh } = useApiObject(`/api/faces/people${more ? '?more=true' : ''}`, { quiet: true });
  if (error && !data) return <div className="photos-muted">couldn’t load faces: {facesErr(error)}</div>;
  if (!data) return <div className="photos-muted">loading…</div>;
  const people = data.people || [];
  const groups = data.groups || [];
  const min = data.shown_min_faces || 3;
  return (
    <>
      <FacesSameCard fire={fire} onDone={() => { if (refresh) refresh(); }}/>
      <Card title="people" sub="named in your photos and videos">
        {people.length === 0
          ? <div className="photos-muted">nobody named yet</div>
          : (
            <div className="faces-cards">
              {people.map((p) => (
                <a key={p.id} className="faces-card" href={peopleHref({ at: 'person', id: p.id })}
                   onClick={(e) => { e.preventDefault(); go({ at: 'person', id: p.id }); }}>
                  <FacesPersonThumb groupId={p.group_id} cover={p.cover}/>
                  <strong className="photos-wrap">{p.name}</strong>
                  <span className="photos-muted">
                    {p.group_id == null ? 'faces put together with someone else’s'
                      : `${photosCount(p.faces)} faces${p.faces > p.confirmed ? ` · ${photosCount(p.faces - p.confirmed)} to check` : ''}`}
                  </span>
                </a>
              ))}
            </div>
          )}
      </Card>
      <Card title="unnamed groups" sub="the same face across photos; add a name to the ones you know">
        {groups.length === 0
          ? <div className="photos-muted">{more ? 'no unnamed groups' : 'no unnamed groups yet'}</div>
          : (
            <>
              {/* Faces in photos from a friend house (1.6.0, owner question
                  17): under their own "From <friend>" heading, never mixed
                  with this house's people until someone names them. */}
              {[null, ...Array.from(new Set(groups.map((g) => g.from_friend).filter(Boolean)))].map((from) => {
                const these = groups.filter((g) => (g.from_friend || null) === from);
                if (!these.length) return null;
                return (
                  <React.Fragment key={from || 'own'}>
                    {from && <div className="label">From {from}</div>}
                    <div className="faces-cards">
                      {these.map((g) => (
                        <a key={g.group_id} className="faces-card" href={peopleHref({ at: 'group', id: g.group_id })}
                           onClick={(e) => { e.preventDefault(); go({ at: 'group', id: g.group_id }); }}>
                          <FacesPersonThumb groupId={g.group_id} cover={g.cover}/>
                          <span className="photos-muted">{photosCount(g.faces)} faces</span>
                        </a>
                      ))}
                    </div>
                  </React.Fragment>
                );
              })}
            </>
          )}
        <div className="faces-row">
          <Button icon={more ? 'chevron-up' : 'chevron-down'} onClick={() => setMore(!more)}>
            {more ? 'show fewer' : 'show more'}
          </Button>
          <span className="photos-muted">
            {more ? 'Every group, the small ones too.' : `Groups of fewer than ${min} faces are folded away: mostly people in the background.`}
          </span>
        </div>
      </Card>
      {admin && (
        <div className="faces-row">
          <a className="home-link" href="#photos/people/hidden"
             onClick={(e) => { e.preventDefault(); go({ at: 'hidden' }); }}>hidden groups</a>
        </div>
      )}
    </>
  );
};

const FacesHidden = ({ go, fire }) => {
  const { data, error, refresh } = useApiObject('/api/faces/hidden', { quiet: true });
  const [busy, setBusy] = React.useState(false);
  const unhide = async (gid) => {
    setBusy(true);
    try { await apiPost(`/api/faces/groups/${gid}/hide`, { hidden: false }); fire('shown again', { tone: 'ok' }); refresh(); }
    catch (e) { fire(`not shown: ${facesErr(e)}`, { tone: 'warn' }); }
    finally { setBusy(false); }
  };
  if (error && !data) return <div className="photos-muted">couldn’t load hidden groups: {facesErr(error)}</div>;
  if (!data) return <div className="photos-muted">loading…</div>;
  const groups = data.groups || [];
  return (
    <Card title="hidden groups" sub="hidden by someone in the house; only an admin sees them">
      {groups.length === 0 ? <div className="photos-muted">none</div> : (
        <div className="faces-cards">
          {groups.map((g) => (
            <div key={g.group_id} className="faces-card">
              <FacesPersonThumb groupId={g.group_id} cover={g.cover}/>
              <span className="photos-muted">{photosCount(g.faces)} faces</span>
              <Button icon="eye" disabled={busy} onClick={() => unhide(g.group_id)}>show again</Button>
              <a className="home-link" href={peopleHref({ at: 'group', id: g.group_id })}
                 onClick={(e) => { e.preventDefault(); go({ at: 'group', id: g.group_id }); }}>open</a>
            </div>
          ))}
        </div>
      )}
    </Card>
  );
};

/* An unnamed (or hidden) group. */
const FacesGroup = ({ id, admin, go, fire }) => {
  const { data, error, refresh } = useApiObject(`/api/faces/groups/${id}`, { quiet: true });
  const { data: overview } = useApiObject(admin ? '/api/faces/people?more=true' : null, { quiet: true });
  const [busy, setBusy] = React.useState(false);
  const [selected, setSelected] = React.useState({});
  const call = async (fn, said, after) => {
    setBusy(true);
    try {
      const out = await fn();
      if (said) fire(said, { tone: 'ok' });
      if (after) after(out); else refresh();
    } catch (e) { fire(`not done: ${facesErr(e)}`, { tone: 'warn' }); }
    finally { setBusy(false); }
  };
  if (error && !data) return <div className="photos-muted">couldn’t load this group: {facesErr(error)}</div>;
  if (!data) return <div className="photos-muted">loading…</div>;
  if (data.person_id != null) {
    // A named person's group lives on their page.
    return <a className="home-link" href={peopleHref({ at: 'person', id: data.person_id })}
              onClick={(e) => { e.preventDefault(); go({ at: 'person', id: data.person_id }); }}>open this person</a>;
  }
  const faces = data.faces || [];
  const picked = Object.keys(selected).filter((k) => selected[k]).map(Number);
  return (
    <>
      <Card title={data.hidden ? 'hidden group' : 'unnamed group'} sub={`${photosCount(faces.length)} faces`}>
        <div className="faces-col">
          {!data.hidden && (
            <FacesNameForm label="add name" busy={busy}
                           onName={(body) => call(() => apiPost(`/api/faces/groups/${id}/name`, body), 'named',
                                                  (out) => go({ at: 'person', id: out && out.person_id }))}/>
          )}
          <div className="faces-row">
            {!data.hidden && (
              <Button icon="eye-off" disabled={busy}
                      onClick={() => call(() => apiPost(`/api/faces/groups/${id}/hide`, { hidden: true }), 'hidden',
                                          () => go({ at: 'home' }))}>hide this group</Button>
            )}
            {data.hidden && admin && (
              <Button icon="eye" disabled={busy}
                      onClick={() => call(() => apiPost(`/api/faces/groups/${id}/hide`, { hidden: false }), 'shown again')}>show again</Button>
            )}
            {admin && picked.length > 0 && (
              <Button icon="split" disabled={busy}
                      onClick={() => call(() => apiPost('/api/faces/split', { face_ids: picked }), 'moved to a new group',
                                          () => { setSelected({}); refresh(); })}>split selected</Button>
            )}
          </div>
          {admin && (
            <FacesMergeForm into={id} overview={overview} busy={busy}
                            onMerge={(other) => call(() => facesMerge(fire, id, [other], () => refresh()))}/>
          )}
        </div>
      </Card>
      <FacesFaceGrid faces={faces} selectable={admin} selected={selected}
                     onToggle={(fid) => setSelected({ ...selected, [fid]: !selected[fid] })}
                     actions={(f) => (
                       <Button disabled={busy}
                               onClick={() => call(() => apiPost('/api/faces/split', { face_ids: [f.face_id] }), 'taken out of this group')}>
                         not the same person
                       </Button>
                     )}/>
    </>
  );
};

/* A named person: their photos and videos, the faces to check, and the
 * admin's tools and Forget my face. */
const FacesPerson = ({ id, admin, go, fire }) => {
  const { data: overview, refresh: refreshOverview } = useApiObject('/api/faces/people?more=true', { quiet: true });
  const person = ((overview && overview.people) || []).find((p) => p.id === id) || null;
  const gid = person ? person.group_id : null;
  const { data: group, refresh: refreshGroup } = useApiObject(gid ? `/api/faces/groups/${gid}` : null, { quiet: true });
  const raw = usePagedList(`/api/faces/people/${id}/items`, { pageSize: PHOTOS_PAGE_SIZE, key: (it) => it.item_id, quiet: true });
  const items = { ...raw, items: raw.items.map(photosFromPersonItem) };
  const [busy, setBusy] = React.useState(false);
  const [selected, setSelected] = React.useState({});
  const [moving, setMoving] = React.useState(false);
  let owner = null;
  try { owner = typeof DeviceIdentity !== 'undefined' && DeviceIdentity.owner ? DeviceIdentity.owner() : null; } catch { owner = null; }
  const mine = !!(owner && owner.id === id);

  const refresh = () => { refreshOverview(); refreshGroup(); if (raw.reload) raw.reload(); };
  const call = async (fn, said, after) => {
    setBusy(true);
    try {
      const out = await fn();
      if (said) fire(said, { tone: 'ok' });
      if (after) after(out); else refresh();
    } catch (e) { fire(`not done: ${facesErr(e)}`, { tone: 'warn' }); }
    finally { setBusy(false); }
  };
  // The server's notice, when it has one, is said instead of "forgotten":
  // some of the faces may not be theirs to remove, or not removed.
  const forget = useDeleteConfirm((p) => call(
    // A 409 carries a warning this page didn't have yet: read People again.
    () => apiPost(`/api/faces/people/${id}/forget`, p && p.merged_warning ? { confirm_merged: true } : {})
      .catch((e) => { if (e && e.status === 409) refresh(); throw e; }),
    null, (out) => {
      if (out && out.notice) fire(out.notice, { tone: 'warn', stay: true, help: false });
      else fire('face forgotten', { tone: 'ok' });
      go({ at: 'home' });
    }));

  if (!overview) return <div className="photos-muted">loading…</div>;
  if (!person) {
    return <Empty title="no faces for this person" sub="Their face may have been forgotten, or never named."
                  action={<a className="home-link" href="#photos/people" onClick={(e) => { e.preventDefault(); go({ at: 'home' }); }}>all people</a>}/>;
  }
  const faces = (group && group.faces) || [];
  const toCheck = faces.filter((f) => f.suggested);
  const picked = Object.keys(selected).filter((k) => selected[k]).map(Number);
  const name = person.name;

  return (
    <>
      <div className="faces-person-head">
        <FacesPersonThumb groupId={gid} cover={person.cover} size={64}/>
        <div className="faces-col">
          <strong className="photos-wrap faces-person-name">{name}</strong>
          <span className="photos-muted">{photosCount(person.faces)} faces · {photosCount(person.confirmed)} confirmed</span>
        </div>
      </div>

      {toCheck.length > 0 && (
        <Card title="to check" sub={`faces Domovoi thinks are ${name}`}>
          <FacesFaceGrid faces={toCheck} actions={(f) => (
            <>
              <Button variant="primary" icon="check" disabled={busy}
                      onClick={() => call(() => apiPost(`/api/faces/face/${f.face_id}/confirm`, { person_id: id }), `confirmed: ${name}`)}>
                yes, {name}
              </Button>
              <Button icon="x" disabled={busy}
                      onClick={() => call(() => apiPost(`/api/faces/face/${f.face_id}/not-this-person`, {}), 'taken off')}>
                not this person
              </Button>
            </>
          )}/>
        </Card>
      )}

      <Card title="photos and videos" sub={`everything ${name} is in`}>
        {!items.loading && !items.error && items.items.length === 0
          ? <div className="photos-muted">none yet</div>
          : <PhotosGrid list={items}/>}
      </Card>

      {admin && (
        <Card title="admin" sub="these change whose faces are whose">
          <div className="faces-col">
            <FacesMergeForm into={gid} overview={overview} busy={busy}
                            onMerge={(other) => call(() => facesMerge(fire, gid, [other], () => refresh()))}/>
            {moving
              ? <FacesNameForm label="move faces" busy={busy}
                               onName={(body) => call(() => apiPost(`/api/faces/groups/${gid}/name`, body), 'faces moved',
                                                      (out) => { setMoving(false); go({ at: 'person', id: out && out.person_id }); })}/>
              : <div><Button icon="user-round-pen" disabled={busy} onClick={() => setMoving(true)}>move these faces to someone else</Button></div>}
            <div className="photos-muted">Pick faces below to split them off into a new unnamed group.</div>
            <FacesFaceGrid faces={faces} selectable selected={selected}
                           onToggle={(fid) => setSelected({ ...selected, [fid]: !selected[fid] })}
                           actions={() => null}/>
            {picked.length > 0 && (
              <div><Button icon="split" disabled={busy}
                           onClick={() => call(() => apiPost('/api/faces/split', { face_ids: picked }), 'split into a new group',
                                               () => { setSelected({}); refresh(); })}>split selected</Button></div>
            )}
          </div>
        </Card>
      )}

      {(admin || mine) && (
        <Card title="forget" sub={mine && !admin ? 'this phone or browser is yours' : undefined}>
          <div className="faces-col">
            <div className="photos-muted">
              Deletes every saved face of {name}. Their photos and videos stay.
            </div>
            <div>
              <Button icon="trash-2" disabled={busy}
                      onClick={() => forget.request(person, {
                        title: mine ? 'Forget my face?' : `Forget ${name}’s face?`,
                        confirmLabel: 'Forget face',
                        body: (
                          <>
                            <div>This deletes every saved face of {name} and the groups they are in, and keeps a face pattern tied to nobody, so new photos of them aren’t grouped or suggested again.</div>
                            <div>It’s permanent: {name} stays forgotten even if faces are later turned off and on again (turning faces off keeps the forget list).</div>
                            <div>Their photos and videos stay, and so does {name} in People (voice, memories).</div>
                            {person.merged_warning && <div><strong>{person.merged_warning}</strong></div>}
                            <div>Faces filed under {name} are forgotten, including any of someone else’s put together with them. Faces that look very like theirs are removed too, which can include a close relative’s.</div>
                            <div>This can’t be undone.</div>
                          </>
                        ),
                      })}>
                {mine ? 'Forget my face' : `Forget ${name}’s face`}
              </Button>
            </div>
          </div>
        </Card>
      )}
      {forget.node}
    </>
  );
};

/* Photos ▸ People: the faces' overview, a person, a group, the hidden
 * groups, by what follows #photos/people (`rest`, PhotosPage's
 * useRouteTab). PhotosPage mounts it only while faces are shown here; a
 * guest or a shared screen still gets nothing and asks for nothing, should
 * it ever be mounted for one. */
const PhotosPeople = ({ rest }) => {
  const guest = useGuestViewer();
  const shared = useSharedScreen();
  const admin = useAdminSignedIn();
  const [fire, toastNode] = useToast();
  const [view, setView] = React.useState(() => peopleViewOf(rest));
  // Back, Forward, a link to a person: the address moves the view.
  const restKey = (Array.isArray(rest) ? rest : []).join('/');
  React.useEffect(() => { setView(peopleViewOf(rest)); }, [restKey]);
  const go = (v) => {
    if (!v || (v.at !== 'home' && v.at !== 'hidden' && !v.id)) v = { at: 'home' };
    setView(v);
    const to = peopleHref(v).slice(1);
    try { if (currentRoute() !== to) window.location.hash = to; } catch { /* no location */ }
  };
  const blocked = guest || shared;
  const { data: st, error } = useApiObject(blocked ? null : '/api/faces/status', { quiet: true });

  let body;
  if (blocked) body = null;
  else if (error && !st) body = <PairedOnlyEmpty what="the people in the household’s photos"/>;
  else if (!st) body = <div className="photos-muted">loading…</div>;
  else if (!st.enabled) {
    body = (
      <Empty title="recognizing faces is off"
             sub={`Domovoi can group the same face across your photos and videos, on this server, so you can name people. ${admin ? 'Turn it on' : 'An admin turns it on'} in Settings.`}
             action={<PhotosSettingsLink/>}/>
    );
  } else {
    const back = view.at !== 'home'
      ? <Button icon="arrow-left" onClick={() => go({ at: 'home' })}>all people</Button> : null;
    body = (
      <>
        {!st.models_ready && (
          <div className="photos-muted">
            {st.fetch_error ? `the face models aren’t here yet: ${st.fetch_error}` : 'getting the face models ready…'}
          </div>
        )}
        {back && <div className="faces-row">{back}</div>}
        {view.at === 'home' && <FacesOverview admin={admin} go={go} fire={fire}/>}
        {view.at === 'hidden' && (admin ? <FacesHidden go={go} fire={fire}/> : <div className="photos-muted">only an admin sees hidden groups</div>)}
        {view.at === 'group' && <FacesGroup key={`g${view.id}`} id={view.id} admin={admin} go={go} fire={fire}/>}
        {view.at === 'person' && <FacesPerson key={`p${view.id}`} id={view.id} admin={admin} go={go} fire={fire}/>}
      </>
    );
  }
  return <>{toastNode}{body}</>;
};

window.PhotosPage = PhotosPage;
