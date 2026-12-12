/* Photos and files between friend houses (1.6.0, P2 and P3; design note
 * FRIEND-SHARES).
 * Loaded after photos_organize.jsx and before friend_houses.jsx. Every
 * top-level name starts FhShare / FHSHARE (one shared Babel scope).
 *
 *  - FhShareSheet: the share sheet for an album or a few selected photos:
 *    the friend, "Make photos smaller", what leaves the house, what is left
 *    out and why, photos of children, the responsibility lines. The server
 *    says all of it (POST /api/photos/share-preview); the page shows it.
 *  - FhShareAlbumBar: on an album page: "Share with a friend house" (only
 *    where /api/friend-houses/shares/available says this person may share,
 *    never on an album that follows a friend's: hidden, not greyed), who it
 *    is shared with and "Stop sharing", or "Follows <friend>'s album" and
 *    "Stop following".
 *  - FhShareSendButton: "Send to a friend" in Photos' select mode.
 *  - FhShareOwnCopy: "Make my own copy" on a received photo's details.
 *  - FhShareFilesSheet (window): Files ⋮ "Send to a friend" (P3): the
 *    friend, each item with its size and flags, the total, what is left
 *    out and why, the location lines, a note, the data-cap line and the
 *    responsibility lines (POST /api/files/send-preview says all of it).
 *  - FhShareFilesOwnCopy (window): "Make my own copy" of a received file.
 *  - FhSharesCard: Friend Houses → Shares (in and out), with Accept /
 *    Decline / Later, the "allow this sender" step (admins), Cancel and the
 *    adult check of photos of children (admins). The server sends each
 *    share's sentence; the page never maps codes.
 */

const FHSHARE_OWN_COPY = 'Make my own copy. It’s saved in your Pictures and becomes yours, so you can share it like your own photos.';

const fhShareErr = (e) => {
  if (!e) return 'something went wrong';
  const d = (e.body && (e.body.detail || e.body.message)) || e.detail || e.message;
  return typeof d === 'string' ? d : 'something went wrong';
};

const fhShareCode = (e) => (e && e.body && e.body.code) || null;

const useFhShareAvailable = () => useApiObject('/api/friend-houses/shares/available', { quiet: true });

const FhShareSheet = ({ albumId = null, itemIds = null, onClose }) => {
  const avail = useFhShareAvailable();
  const friends = ((avail.data && avail.data.friends) || []).filter((f) => f.ready);
  const [friendId, setFriendId] = React.useState('');
  const [smaller, setSmaller] = React.useState(true);
  const [notice, setNotice] = React.useState(false);
  const [pre, setPre] = React.useState(null);
  const [busy, setBusy] = React.useState(false);
  const [msg, setMsg] = React.useState('');
  const pick = friendId || (friends[0] && friends[0].id) || '';
  React.useEffect(() => {
    let live = true;
    const body = albumId ? { album_id: albumId, resize: smaller } : { item_ids: itemIds, resize: smaller };
    if (pick) body.friend_id = pick;
    apiPost('/api/photos/share-preview', body)
      .then((r) => { if (live) setPre(r); })
      .catch((e) => { if (live) setMsg(fhShareErr(e)); });
    return () => { live = false; };
  }, [albumId, pick, smaller, (itemIds || []).join(',')]);
  const friend = friends.find((f) => f.id === pick);
  const send = async () => {
    setBusy(true);
    setMsg('');
    const body = { friend_id: pick, resize: smaller, accept_notice: notice };
    try {
      const r = albumId
        ? await apiPost(`/api/photos/albums/${albumId}/share`, body)
        : await apiPost('/api/photos/send-to-friend', { ...body, item_ids: itemIds });
      const left = (r.left_out || []).join(' ');
      const n = (k, one, many) => `${k} ${k === 1 ? one : many}`;
      onClose(`${albumId ? 'Shared' : 'Sent'}: ${n(r.count, 'photo', 'photos')}.${r.checking ? ` ${n(r.checking, 'waits', 'wait')} for an admin to check ${r.checking === 1 ? 'it' : 'them'}.` : ''}${left ? ` ${left}` : ''}`);
    } catch (e) {
      setMsg(fhShareErr(e));
    } finally { setBusy(false); }
  };
  const est = pre && pre.estimate_bytes ? (smaller ? pre.estimate_bytes.smaller : pre.estimate_bytes.full) : 0;
  const mb = est ? `about ${Math.max(1, Math.round(est / 1048576)).toLocaleString()} MB` : '';
  return (
    <Modal open title={albumId ? 'Share with a friend house' : 'Send to a friend'} onClose={() => onClose(null)}>
      <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
        {!friends.length && <div className="photos-muted">No friend house can take photos right now.</div>}
        {friends.length > 0 && (
          <label>Friend house{' '}
            <select value={pick} onChange={(e) => setFriendId(e.target.value)} aria-label="friend house">
              {friends.map((f) => <option key={f.id} value={f.id}>{f.name}</option>)}
            </select>
          </label>
        )}
        {friend && friend.connect_note && <div className="photos-muted">{friend.connect_note} The photos wait until it can connect.</div>}
        <label><input type="checkbox" checked={smaller} onChange={(e) => setSmaller(e.target.checked)}/> Make photos smaller (about 2048 px)</label>
        {pre && <div>{pre.count.toLocaleString()} {pre.count === 1 ? 'photo' : 'photos'}{mb ? `, ${mb}` : ''}.</div>}
        {pre && <div className="photos-muted">{pre.what_leaves}</div>}
        {pre && (pre.left_out || []).map((l) => <div key={l} className="photos-muted">{l}</div>)}
        {pre && pre.children_line && <div className="photos-muted">{pre.children_line}</div>}
        {pre && pre.unchecked_line && <div className="photos-muted">{pre.unchecked_line}</div>}
        {pre && <div className="photos-muted">{pre.repass}</div>}
        {pre && pre.notice && (
          <label><input type="checkbox" checked={notice} onChange={(e) => setNotice(e.target.checked)}/> {pre.notice}</label>
        )}
        {pre && !pre.notice && <div className="photos-muted">{pre.responsible}</div>}
        {msg && <div role="status" className="photos-muted">{msg}</div>}
        <div className="photos-org-row">
          <Button variant="primary" disabled={busy || !pick || !pre || !pre.count || (pre.notice && !notice)} onClick={send}>
            {albumId ? 'Share' : 'Send'}
          </Button>
          <Button onClick={() => onClose(null)}>Cancel</Button>
        </div>
      </div>
    </Modal>
  );
};

const FhShareAlbumBar = ({ album, onChanged }) => {
  const avail = useFhShareAvailable();
  const [sheet, setSheet] = React.useState(false);
  const [msg, setMsg] = React.useState('');
  if (!album) return null;
  const canShare = !!(avail.data && avail.data.can_share) && !album.follows && (album.can_edit || album.private);
  const stop = async (f) => {
    const ok = await askConfirm(`${f.name} keeps the photos that already arrived. Nothing new goes.`, {
      title: `Stop sharing with ${f.name}?`, confirmLabel: 'Stop sharing' });
    if (!ok) return;
    try { await apiDelete(`/api/photos/albums/${album.id}/share/${f.id}`); onChanged(); }
    catch (e) { setMsg(fhShareErr(e)); }
  };
  const unfollow = async () => {
    const ok = await askConfirm('The album stays here as an ordinary album. Nothing new arrives.', {
      title: 'Stop following?', confirmLabel: 'Stop following' });
    if (!ok) return;
    try { await apiPost(`/api/photos/albums/${album.id}/stop-following`, {}); onChanged(); }
    catch (e) { setMsg(fhShareErr(e)); }
  };
  const shared = album.shared_with_friends || [];
  return (
    <>
      {album.follows && (
        <div className="photos-org-row">
          <span className="photos-muted">
            Follows {album.follows.friend_name}’s album. {album.follows.friend_name} calls it {album.follows.their_title}.
            Photos come from them.
          </span>
          <Button onClick={unfollow}>Stop following</Button>
        </div>
      )}
      {shared.length > 0 && (
        <div className="photos-org-row">
          <span className="photos-muted">This album is shared with {shared.map((f) => f.name).join(', ')}. Photos you add go to their house. Edits made after sharing go to friends only when you add them again.</span>
          {canShare && shared.map((f) => <Button key={f.id} onClick={() => stop(f)}>Stop sharing with {f.name}</Button>)}
        </div>
      )}
      {canShare && <div className="photos-org-row"><Button icon="share-2" onClick={() => setSheet(true)}>Share with a friend house</Button></div>}
      {msg && <div role="status" className="photos-muted">{msg}</div>}
      {sheet && <FhShareSheet albumId={album.id} onClose={(done) => { setSheet(false); if (done) { setMsg(done); onChanged(); } }}/>}
    </>
  );
};

const FhShareSendButton = ({ ids, onDone }) => {
  const avail = useFhShareAvailable();
  const [sheet, setSheet] = React.useState(false);
  if (!(avail.data && avail.data.can_share) || !ids.length) return null;
  return (
    <>
      <Button icon="send" onClick={() => setSheet(true)}>Send to a friend</Button>
      {sheet && <FhShareSheet itemIds={ids} onClose={(done) => { setSheet(false); if (done && onDone) onDone(done); }}/>}
    </>
  );
};

const FhShareOwnCopy = ({ id, onDone }) => {
  const info = useApiObject(`/api/photos/items/${id}/albums`, { quiet: true });
  const received = info.data && info.data.received;
  const [busy, setBusy] = React.useState(false);
  const [msg, setMsg] = React.useState('');
  if (!received) return null;
  const go = async () => {
    setBusy(true);
    try { await apiPost(`/api/photos/items/${id}/make-own-copy`, {}); setMsg('Your own copy is in your Pictures.'); if (onDone) onDone(); }
    catch (e) { setMsg(fhShareErr(e)); } finally { setBusy(false); }
  };
  return (
    <div className="photos-org-row">
      <span className="photos-muted">From {received.friend_name}</span>
      {received.can_copy && <Button disabled={busy} onClick={go} title={FHSHARE_OWN_COPY}>Make my own copy</Button>}
      {received.can_copy && <span className="photos-muted">{FHSHARE_OWN_COPY}</span>}
      {msg && <span role="status" className="photos-muted">{msg}</span>}
    </div>
  );
};

const FHSHARE_FILE_OWN_COPY = 'Make my own copy. It becomes yours, so you can send it like your own files.';

const fhShareSize = (n) => {
  if (n >= 1073741824) return `${(n / 1073741824).toFixed(1)} GB`;
  if (n >= 1048576) return `${(n / 1048576).toFixed(1)} MB`;
  if (n >= 1024) return `${Math.round(n / 1024)} KB`;
  return `${n} bytes`;
};

/* Files ⋮ "Send to a friend" (FRIEND-SHARES 2.1). `items` are
 * [{library_id, path}]; the server resolves them through the Files rules
 * and says what goes, what is left out and why. */
const FhShareFilesSheet = ({ items, onClose }) => {
  const avail = useFhShareAvailable();
  const friends = ((avail.data && avail.data.friends) || []).filter((f) => f.ready);
  const [friendId, setFriendId] = React.useState('');
  const [note, setNote] = React.useState('');
  const [notice, setNotice] = React.useState(false);
  const [pre, setPre] = React.useState(null);
  const [busy, setBusy] = React.useState(false);
  const [msg, setMsg] = React.useState('');
  const pick = friendId || (friends[0] && friends[0].id) || '';
  const key = items.map((i) => `${i.library_id}|${i.path}`).join(',');
  React.useEffect(() => {
    let live = true;
    const body = { items };
    if (pick) body.friend_id = pick;
    apiPost('/api/files/send-preview', body)
      .then((r) => { if (live) setPre(r); })
      .catch((e) => { if (live) setMsg(fhShareErr(e)); });
    return () => { live = false; };
  }, [key, pick]);
  const friend = friends.find((f) => f.id === pick);
  const send = async () => {
    setBusy(true);
    setMsg('');
    try {
      const r = await apiPost('/api/files/send-to-friend', {
        friend_id: pick, items, note: note.trim() || undefined, accept_notice: notice });
      const left = (r.left_out || []).join(' ');
      onClose(`Sent to ${friend ? friend.name : 'your friend'}: ${r.count} ${r.count === 1 ? 'item' : 'items'}. It goes once they accept.${left ? ` ${left}` : ''}`);
    } catch (e) {
      setMsg(fhShareErr(e));
    } finally { setBusy(false); }
  };
  return (
    <Modal open title="Send to a friend" onClose={() => onClose(null)}>
      <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }} data-testid="fh-files-sheet">
        {!friends.length && <div className="photos-muted">No friend house can take files right now.</div>}
        {friends.length > 0 && (
          <label>Friend house{' '}
            <select value={pick} onChange={(e) => setFriendId(e.target.value)} aria-label="friend house">
              {friends.map((f) => <option key={f.id} value={f.id}>{f.name}</option>)}
            </select>
          </label>
        )}
        {friend && friend.connect_note && <div className="photos-muted">{friend.connect_note} The files wait until it can connect.</div>}
        {pre && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 4, maxHeight: 180, overflowY: 'auto' }}>
            {pre.items.map((it) => (
              <div key={`${it.library_id}|${it.path}`} style={{ fontSize: 13 }}>
                <span className="mono">{it.label}</span> · {fhShareSize(it.size)}
                {it.flag_text && <span className="photos-muted"> · {it.flag_text}</span>}
                {it.location && <span className="photos-muted"> · {it.location}</span>}
              </div>
            ))}
          </div>
        )}
        {pre && <div>{pre.count.toLocaleString()} {pre.count === 1 ? 'item' : 'items'}, {pre.total_text} in all.</div>}
        {pre && (pre.left_out || []).map((l) => <div key={l} className="photos-muted">{l}</div>)}
        {pre && pre.checking_line && <div className="photos-muted">{pre.checking_line}</div>}
        {pre && (pre.flags || []).length > 0 && (
          <div className="photos-muted">{friend ? friend.name : 'Your friend'} will see: {pre.flags.join('; ')}.</div>
        )}
        {pre && pre.data_cap_line && <div className="photos-muted">{pre.data_cap_line}</div>}
        <label>Note (optional){' '}
          <input value={note} maxLength={(pre && pre.note_max) || 200} onChange={(e) => setNote(e.target.value)}
                 aria-label="note" style={{ width: '100%' }}/>
        </label>
        {pre && <div className="photos-muted">{pre.repass}</div>}
        {pre && pre.notice && (
          <label><input type="checkbox" checked={notice} onChange={(e) => setNotice(e.target.checked)}/> {pre.notice}</label>
        )}
        {pre && !pre.notice && <div className="photos-muted">{pre.responsible}</div>}
        {msg && <div role="status" className="photos-muted">{msg}</div>}
        <div className="photos-org-row">
          <Button variant="primary" disabled={busy || !pick || !pre || !pre.count || (pre.notice && !notice)} onClick={send}>
            Send
          </Button>
          <Button onClick={() => onClose(null)}>Cancel</Button>
        </div>
      </div>
    </Modal>
  );
};

/* "Make my own copy" of a file received from a friend house (2.4 step 5):
 * the copy goes beside it, with no received mark. */
const fhShareFilesOwnCopy = async (libraryId, entry, deviceId) => {
  const ok = await askConfirm(FHSHARE_FILE_OWN_COPY, { title: 'Make my own copy?', confirmLabel: 'Make my own copy' });
  if (!ok) return null;
  const dir = entry.rel.includes('/') ? entry.rel.slice(0, entry.rel.lastIndexOf('/')) : '';
  return apiPost('/api/files/make-own-copy', { library_id: libraryId, path: entry.rel, to_path: dir, device_id: deviceId });
};

/* An admin's sharing rules for one friend (FRIEND-SHARES 3.2, owner
 * question 4): files without asking up to N GB a share (off by default,
 * 1 GB when first turned on), and "Ask before each new batch". */
const FhShareFriendRules = ({ friendId, name, fire }) => {
  const url = `/api/friend-houses/direct/friends/${encodeURIComponent(friendId)}/sharing`;
  const got = useApiObject(url, { quiet: true });
  const [gb, setGb] = React.useState(null);
  const [busy, setBusy] = React.useState(false);
  const d = got.data;
  if (!d) return null;
  const save = async (body, said) => {
    setBusy(true);
    try {
      await apiPut(url, { auto_accept_gb: d.auto_accept_gb, ask_each_batch: d.ask_each_batch, ...body });
      if (fire) fire(said, { tone: 'ok' });
      if (got.refresh) got.refresh();
    } catch (e) { if (fire) fire(fhShareErr(e), { tone: 'warn' }); } finally { setBusy(false); }
  };
  const on = d.auto_accept_gb != null;
  const shown = gb != null ? gb : String(d.auto_accept_gb || 1);
  const n = parseInt(shown, 10);
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 6, fontSize: 13 }} data-testid="fh-share-rules">
      <label>
        <input type="checkbox" checked={on} disabled={busy}
               onChange={(e) => save({ auto_accept_gb: e.target.checked ? 1 : null },
                                     e.target.checked ? `files from ${name} up to 1 GB come in without asking` : 'files ask first again')}/>
        {' '}Accept files from {name} without asking, up to{' '}
        <input type="number" min="1" max="10000" value={shown} disabled={busy || !on} style={{ width: 70 }}
               aria-label="GB a share" onChange={(e) => setGb(e.target.value)}/> GB a share
        {on && Number.isFinite(n) && n !== d.auto_accept_gb && (
          <Button disabled={busy} onClick={() => { setGb(null); save({ auto_accept_gb: n }, 'saved'); }}>Save</Button>
        )}
      </label>
      <div className="photos-muted">Never for a program, a locked zip, a zip inside a zip or an old Office file, and never from a person you haven’t allowed yet.</div>
      <label>
        <input type="checkbox" checked={!!d.ask_each_batch} disabled={busy}
               onChange={(e) => save({ ask_each_batch: e.target.checked }, 'saved')}/>
        {' '}Ask before each new batch of photos in an album that follows {name}’s
      </label>
    </div>
  );
};

/* The house's own sharing settings an admin changes (3.6, owner question
 * 13): remove the location from pictures sent as files. */
const FhShareHouseRules = ({ fire }) => {
  const got = useApiObject('/api/friend-houses/shares/settings', { quiet: true });
  const [busy, setBusy] = React.useState(false);
  const d = got.data;
  if (!d) return null;
  const put = async (body) => {
    setBusy(true);
    try {
      await apiPut('/api/friend-houses/shares/settings', body);
      if (fire) fire('saved', { tone: 'ok' });
      if (got.refresh) got.refresh();
    } catch (e) { if (fire) fire(fhShareErr(e), { tone: 'warn' }); } finally { setBusy(false); }
  };
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 6, fontSize: 13 }} data-testid="fh-share-house-rules">
      <strong>Sharing</strong>
      <label>
        <input type="checkbox" checked={!!d.strip_location_in_files} disabled={busy}
               onChange={(e) => put({ strip_location_in_files: e.target.checked })}/>
        {' '}Remove the location from pictures sent as files (JPEG, PNG and WebP)
      </label>
      <label>
        <input type="checkbox" checked={d.who_may_share === 'admins'} disabled={busy}
               onChange={(e) => put({ who_may_share: e.target.checked ? 'admins' : 'people' })}/>
        {' '}Only admins may share photos and send files
      </label>
    </div>
  );
};

window.FhShareFriendRules = FhShareFriendRules;
window.FhShareHouseRules = FhShareHouseRules;
window.FhShareFilesSheet = FhShareFilesSheet;
window.fhShareFilesOwnCopy = fhShareFilesOwnCopy;
window.FHSHARE_FILE_OWN_COPY = FHSHARE_FILE_OWN_COPY;

/* A files offer's details on its card: each item with its flags, where it
 * lands, the free space after, and who is responsible (2.3). */
const FhShareFilesDetail = ({ id }) => {
  const one = useApiObject(`/api/friend-houses/shares/${id}`, { quiet: true });
  const d = one.data;
  if (!d) return null;
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 3, margin: '4px 0' }} data-testid="fh-files-offer">
      {(d.items || []).map((it) => (
        <div key={it.index} style={{ fontSize: 13 }}>
          <span className="mono">{it.name}</span> · {it.type} · {fhShareSize(it.size)}
          {it.flag_text && <strong> · {it.flag_text}</strong>}
        </div>
      ))}
      {d.saved_to && <div className="photos-muted">{d.saved_to}</div>}
      {d.free_after && <div className="photos-muted">{d.free_after}</div>}
      {d.checks && <div className="photos-muted">{d.checks}</div>}
    </div>
  );
};

const FhShareCard = ({ s, onChanged }) => {
  const [name, setName] = React.useState(s.default_album_name || '');
  const [allow, setAllow] = React.useState(false);
  const [busy, setBusy] = React.useState(false);
  const [msg, setMsg] = React.useState('');
  const act = async (what, body = {}) => {
    setBusy(true);
    setMsg('');
    try { await apiPost(`/api/friend-houses/shares/${s.id}/${what}`, body); onChanged(); }
    catch (e) { setMsg(fhShareErr(e)); } finally { setBusy(false); }
  };
  const live = s.state === 'moving' && s.item_count > 0;
  return (
    <div className="fh-share" style={{ padding: '8px 0', borderBottom: '1px solid var(--line, #ddd)' }}>
      <div><strong>{s.direction === 'out' ? `To ${s.friend_name}` : `From ${s.friend_name}`}</strong>{s.album_name ? ` · ${s.album_name}` : ''}</div>
      <div>{s.text}</div>
      {live && <progress max={s.item_count} value={s.items_done} aria-label={s.purpose === 'files' ? 'files moved' : 'photos moved'}/>}
      {s.purpose === 'files' && s.direction === 'in' && s.can_answer && <FhShareFilesDetail id={s.id}/>}
      {s.note && <div className="photos-muted">“{s.note}”</div>}
      {s.data_cap_line && <div className="photos-muted">{s.data_cap_line}</div>}
      {s.can_answer && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 6, marginTop: 6 }}>
          {s.album && <label>Album name here <input value={name} maxLength={80} onChange={(e) => setName(e.target.value)}/></label>}
          {s.needs_sender_ok && s.can_allow_sender && (
            <label><input type="checkbox" checked={allow} onChange={(e) => setAllow(e.target.checked)}/> {s.sender_question}</label>
          )}
          {s.needs_sender_ok && !s.can_allow_sender && <div className="photos-muted">{s.sender_question} An admin answers this the first time.</div>}
          <div className="photos-org-row">
            <Button variant="primary" disabled={busy || (s.needs_sender_ok && !allow)}
                    onClick={() => act('accept', { album_name: s.album ? name : undefined, allow_sender: allow || undefined })}>Accept</Button>
            <Button disabled={busy} onClick={() => act('decline')}>Decline</Button>
            <Button disabled={busy} onClick={() => setMsg('It waits here until someone answers.')}>Later</Button>
          </div>
        </div>
      )}
      <div className="photos-org-row">
        {s.can_approve && <Button disabled={busy} onClick={() => act('approve')}>The photos are fine to send</Button>}
        {s.can_cancel && !s.can_answer && <Button disabled={busy} onClick={() => act('cancel')}>Cancel</Button>}
        {s.album_id && s.direction === 'in' && <a className="home-link" href={`#photos/album/${s.album_id}`}>open the album</a>}
      </div>
      {msg && <div role="status" className="photos-muted">{msg}</div>}
    </div>
  );
};

/* Seeing a share that arrived takes it off the unread badge (and the
 * phones' "arrived" alert): once per list load that shows new ones. */
const useFhShareSeen = (all) => {
  const ids = all.filter((s) => s.new).map((s) => s.id);
  const key = ids.join(',');
  React.useEffect(() => {
    if (!ids.length) return;
    apiPost('/api/friend-houses/shares/seen', { ids }).catch(() => {});
  }, [key]);
};

/* The offer cards inside a friend's conversation (FRIEND-SHARES 1.2 step
 * 4): only what waits for an answer or is still moving. */
const FhShareOffersFor = ({ friendId }) => {
  const list = useApiObject(`/api/friend-houses/shares?friend_id=${encodeURIComponent(friendId)}`, { quiet: true });
  const all = ((list.data && list.data.shares) || []).filter((s) => s.can_answer || s.live || s.new);
  useFhShareSeen(all);
  if (!all.length) return null;
  const reread = () => { if (list.refresh) list.refresh(); };
  return (
    <div aria-label="shares with this friend">
      {all.map((s) => <FhShareCard key={s.id} s={s} onChanged={reread}/>)}
    </div>
  );
};

const FhSharesCard = ({ friendId = null }) => {
  const url = friendId ? `/api/friend-houses/shares?friend_id=${encodeURIComponent(friendId)}` : '/api/friend-houses/shares';
  const list = useApiObject(url, { quiet: true });
  const all = (list.data && list.data.shares) || [];
  const reread = () => { if (list.refresh) list.refresh(); };
  useFhShareSeen(all);
  if (list.error && !list.data) return null;
  const waiting = all.filter((s) => s.can_answer);
  const rest = all.filter((s) => !s.can_answer);
  return (
    <Card title="Shares" sub="Photos and files between this house and friend houses, over fast transfer.">
      <div style={{ padding: '8px 16px' }}>
        {waiting.length > 0 && <div className="label">waiting for an answer</div>}
        {waiting.map((s) => <FhShareCard key={s.id} s={s} onChanged={reread}/>)}
        {rest.length > 0 && <div className="label">in and out</div>}
        {rest.map((s) => <FhShareCard key={s.id} s={s} onChanged={reread}/>)}
        {!all.length && <div className="photos-muted">nothing shared yet</div>}
      </div>
    </Card>
  );
};
