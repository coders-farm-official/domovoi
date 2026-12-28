/* Chat page — Claude-desktop-style threaded text chat, answered by the
 * local Ollama (web/backend/api/chat.py).
 *
 * Layout: thread list rail (collapsible on phones) + conversation pane +
 * composer. Sending POSTs the message and reads the reply as an SSE stream
 * (fetch + ReadableStream — the assistant bubble fills in live). Attach up
 * to 4 images per message; a message with images is answered by the vision
 * model (server-side switch), surfaced with a small pill in the composer.
 * When that model isn't installed (/api/chat/models `vision_installed:
 * false`) the paperclip says so instead of opening the picker, and a
 * reply's error reads as a plain sentence (ChatDetails.errorView), with
 * Settings → Chat & AI → Models one press away for an admin.
 *
 * Documents (PDF, Word, OpenDocument, Excel, CSV, text, markdown) ride the
 * same paperclip to /api/chat/documents (chat_documents.jsx, ChatDocs); a
 * thread with documents is answered from them, each reply with its sources
 * and notes. #chat/<id> opens a thread (the Documents page's "Ask about
 * this document" lands there). A summary of a long document is read in
 * parts by a job on the server (chat_doc_jobs.py): the reply's place shows
 * its progress with stop while the send streams; a thread opened while one
 * runs shows it from the message list's `jobs`, polled until it ends; a
 * stopped summary offers "carry on".
 *
 * Photo and video results (chat_media.jsx, ChatMedia): a reply that found
 * the household's photos or videos carries `media`; its cards are drawn
 * under the reply (optional here, like ChatVideos).
 * Videos (chat_videos.jsx, ChatVideos): one short video a message rides
 * the same paperclip when the server can watch one; the attachment shows
 * "Watching your video… about N minutes left" (the thread's `videos`,
 * polled while live), and Domovoi's summary arrives in the chat when it's
 * done. Optional here (window.ChatVideos): the page works without it.
 *
 * Lookups (chat_lookups.jsx, ChatLookups): a reply that would look
 * something up online arrives as a permission card (Allow once / Allow
 * in this chat / Not now); the header's chip says whether this chat may go
 * online, and the list marks chats that did with a globe.
 *
 * Design notes: the cat glyph marks assistant-attributed lines (one of its
 * three sanctioned homes); user bubbles sit right-aligned on the card
 * surface; assistant text renders as Markdown (chat_markdown.js: the
 * vendored marked, then the sanitiser), the user's own text as pre-wrap.
 */

/* An <img src> (and the new tab its link opens) cannot set a header, and a
 * chat image is read on the device tier like the thread it was sent in, so
 * the request rides the read-only media cookie (withDeviceToken, data.js;
 * the token in the query only for another selected server). */
const chatUploadUrl = (token) => withDeviceToken(`${API_BASE}/api/chat/uploads/${token}`);
// A reply carrying photo and video results (chat_media.jsx).
const hasMediaCards = (m) => !!(m && m.media && Array.isArray(m.media.items) && m.media.items.length);

/* What a send says when the household's AI features are off and the
 * server's refusal carries no sentence of its own. */
const CHAT_AI_OFF_TEXT = 'AI chat is turned off on your home server';
/* The notice at the top of every chat view while AI is off (house
 * commands still work: web/backend/api/chat.py send_message). The same
 * sentence as the server's CHAT_AI_OFF_TEXT, which a new chat's first
 * reply also starts with (the apps read it from the stored row). */
const CHAT_AI_OFF_NOTICE = 'AI is off on this house, so I can only do house commands, like timers, music and announcements.';

/* SSE reader for the send endpoint: fetch + ReadableStream, calling
 * onDelta(text) per chunk and resolving with the final done payload. A
 * long document's job (chat_doc_jobs.py) sends `job` and `progress`
 * events first: onJob(view) for each. */
const chatSendStream = async (threadId, body, onDelta, onStatus, onJob, opts = {}) => {
  // Streams the reply, so it needs the Response itself rather than parsed
  // JSON — apiFetchRaw, not apiFetch. Going through the helper is what
  // gets an unpaired browser the "pair this browser" prompt and one
  // replay of the message, instead of a red bubble it can do nothing
  // about; a bare fetch() sends the same headers and none of that.
  const r = await apiFetchRaw(opts.path || `/api/chat/threads/${threadId}/messages`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  // The household turned AI off (Settings → Chat & AI → Models) and only
  // the chat model could answer this: the server answers 409 with
  // X-Domovoi-Refusal: ai-off and its own sentence, before any reply and
  // with nothing stored. The error carries that sentence (`aiOff`), which
  // the page shows as the reply, never "409 Conflict" or a red line.
  if (r.status === 409 && r.headers && r.headers.get && r.headers.get('X-Domovoi-Refusal') === 'ai-off') {
    let detail = null;
    try { detail = (await r.json()).detail; } catch { /* not JSON */ }
    const err = new Error(typeof detail === 'string' && detail ? detail : CHAT_AI_OFF_TEXT);
    err.aiOff = true;
    throw err;
  }
  // A refusal before any reply (a lookup card already answered): its words.
  if (!r.ok) {
    let detail = null;
    try { detail = (await r.json()).detail; } catch { /* not JSON */ }
    throw new Error(typeof detail === 'string' ? detail : `${r.status} ${r.statusText}`);
  }
  if (!r.body) throw new Error(`${r.status} ${r.statusText}`);
  const reader = r.body.getReader();
  const decoder = new TextDecoder();
  let buf = '';
  let done = null;
  let errorDetail = null;
  let errorCode = null;
  let errorModel = null;
  for (;;) {
    const { value, done: eof } = await reader.read();
    if (eof) break;
    buf += decoder.decode(value, { stream: true });
    let idx;
    while ((idx = buf.indexOf('\n\n')) >= 0) {
      const frame = buf.slice(0, idx);
      buf = buf.slice(idx + 2);
      let event = 'message';
      let data = '';
      frame.split('\n').forEach((line) => {
        if (line.startsWith('event: ')) event = line.slice(7).trim();
        else if (line.startsWith('data: ')) data += line.slice(6);
      });
      if (!data) continue;
      let payload;
      try { payload = JSON.parse(data); } catch { continue; }
      if (event === 'delta') onDelta(payload.text || '');
      // A document turn: the reply is being checked against the document
      // and arrives whole, checked (chat_documents.py).
      else if (event === 'status') { if (onStatus) onStatus(payload.state || ''); }
      // A lookup answer that became the honest line: the text as kept.
      else if (event === 'replace') { if (opts.onReplace) opts.onReplace(payload.text || ''); }
      else if (event === 'job' || event === 'progress') { if (onJob) onJob(payload); }
      else if (event === 'done') done = payload;
      else if (event === 'error') {
        errorDetail = payload.detail || 'model error';
        errorCode = payload.code || null;
        errorModel = payload.model || null;
      }
    }
  }
  return { done, errorDetail, errorCode, errorModel };
};

/* "open Settings → Chat & AI → Models", for an admin, where a model is the fix. */
const ChatModelsLink = () => (
  <a href="#settings/models" className="chat-note-link">
    open Settings → Chat & AI → Models
  </a>
);

/* A reply that failed: the plain sentence (with a code) as a note, the
 * link for an admin when a model is the fix; an error the server never
 * coded (the browser's own, "Failed to fetch") stays a small red line. */
const ChatReplyError = ({ m, admin }) => {
  const err = ChatDetails.errorView(m);
  if (!err) return null;
  if (!err.code) {
    return (
      <div className="mono" style={{ fontSize: 11, color: 'var(--err-ink)', marginTop: 4 }}>{err.text}</div>
    );
  }
  return (
    <div className="chat-note" role="note">
      <div>{err.text}</div>
      {(err.code === 'send_failed' || err.code === 'chat_failed') && typeof m.id !== 'number' && (
        <div className="chat-note-sub">{ChatDetails.SEND_FAILED_SUB}</div>
      )}
      {err.models && admin && <ChatModelsLink/>}
    </div>
  );
};

/* The composer's note when a picture can't be read here: why, what chat
 * takes, and Settings → Chat & AI → Models for an admin. */
const ChatPictureNote = ({ model, admin, onClose }) => (
  <div className="chat-note info" role="note">
    <div className="chat-note-row">
      <Icon name="image-off" size={14}/>
      <div style={{ flex: 1, minWidth: 0 }}>
        <div>{ChatDetails.visionMissingText(model)}</div>
        <div className="chat-note-sub">{ChatDetails.ACCEPTS}</div>
        {admin && <ChatModelsLink/>}
      </div>
      <IconButton name="x" aria-label="close" title="close" onClick={onClose}/>
    </div>
  </div>
);

/* ─── Thread list rail ──────────────────────────────────────────────────── */

/* One chat in the rail: its title (the first words, then the model's, or
 * the name someone gave it), its last words (or, in a search, the words
 * around the match), and rename / archive / delete — the same actions as
 * the app's history list (assistant plan part 7). */
const ChatThreadRow = ({ t, active, onSelect, onDelete, onRename, onArchive }) => {
  const stop = (fn) => (e) => { e.stopPropagation(); fn(t); };
  const snippet = t.match_snippet || t.last_snippet || 'no messages yet';
  return (
    <div onClick={() => onSelect(t)}
         style={{ padding: '9px 12px', borderRadius: 'var(--r-sm)', cursor: 'pointer',
                  background: active ? 'var(--brand-soft)' : 'transparent',
                  display: 'flex', alignItems: 'center', gap: 8 }}>
      <div style={{ flex: 1, minWidth: 0 }}>
        <div style={{ fontSize: 13, fontWeight: active ? 600 : 500, overflow: 'hidden',
                      textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
          {t.title || 'new chat'}{' '}<ChatLookups.Mark t={t}/>
        </div>
        <div style={{ fontSize: 11, color: active ? 'var(--fg-muted)' : 'var(--fg-faint)', overflow: 'hidden',
                      textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
          {t.archived ? 'archived · ' : ''}{t.owner_name && !t.mine ? `${t.owner_name} · ` : ''}{snippet}
        </div>
      </div>
      <span className="mono" style={{ fontSize: 10, color: active ? 'var(--fg-muted)' : 'var(--fg-faint)', flexShrink: 0 }}>
        {liveRelTime(t.updated_at)}
      </span>
      <IconButton name="pencil" title="rename chat" aria-label="rename chat" onClick={stop(onRename)}/>
      <IconButton name={t.archived ? 'archive-restore' : 'archive'}
                  title={t.archived ? 'move back to chats' : 'archive chat'}
                  aria-label={t.archived ? 'move back to chats' : 'archive chat'}
                  onClick={stop(onArchive)}/>
      {t.can_delete !== false && (
        <IconButton name="trash-2" title="delete chat" aria-label="delete chat" onClick={stop(onDelete)}/>
      )}
    </div>
  );
};

/* Private chats (1.5.0, design-notes PRIVATE-CHATS.md §2.5): who can see
 * the open chat, and the "Share with household" switch for the device
 * that started it (or an admin). A thread from before the server knew
 * about sharing carries no `shared` field: nothing is said then. */
const CHAT_PRIVATE_LINE = 'Private · only this device and the house\'s admins can see it';
// A chat that follows its person (`follows`): listed wherever they're signed in.
const CHAT_FOLLOWS_LINE = 'Private · only you and the house\'s admins can see it';
const CHAT_FOLLOWS_ADMIN_LINE = 'Private · only its owner and the house\'s admins can see it';
const CHAT_SHARED_LINE = 'Shared with the household';
const CHAT_SHARED_SCREEN_LINE = 'Shared · chats on this screen are shared with the household';
const CHAT_SHARE_HELP = "Everyone's phones and browsers in the house can read and add to it.";
const CHAT_UNSHARE_ASK = "Stop sharing? Other phones and browsers won't see this chat any more, "
  + 'including anything they wrote in it.';
const CHAT_UNSHARE_FOLLOWS_ASK = "Stop sharing? Other people's phones and browsers won't see this chat "
  + 'any more, including anything they wrote in it.';
const CHAT_GONE_LINE = "This chat isn't shared with this device any more.";
const CHAT_SAVE_PRIVATE_ASK = 'Saves a copy to Documents, where the household can see it.';

const ChatPrivacy = ({ thread, sharedScreen, onShare }) => {
  if (!thread || typeof thread.shared !== 'boolean') return null;
  const line = sharedScreen ? CHAT_SHARED_SCREEN_LINE : thread.shared ? CHAT_SHARED_LINE
    : !thread.follows ? CHAT_PRIVATE_LINE : thread.mine ? CHAT_FOLLOWS_LINE : CHAT_FOLLOWS_ADMIN_LINE;
  return (
    <span className="chat-privacy">
      <span className="chat-privacy-chip" title={line}>
        <Icon name={thread.shared ? 'users' : 'lock'} size={12}/>
        <span className="chat-privacy-text">{line}</span>
      </span>
      {!sharedScreen && thread.can_share && (
        <label className="chat-privacy-switch" title={CHAT_SHARE_HELP}>
          <input type="checkbox" checked={!!thread.shared} aria-label="Share with household"
                 onChange={(e) => onShare(e.target.checked)}/>
          <span className="chat-privacy-switch-long">Share with household</span>
          <span className="chat-privacy-switch-short" aria-hidden="true">Share</span>
        </label>
      )}
    </span>
  );
};

/* Under the chat list, signed in: whether this person's chats follow them
 * here, and once, where else their new chats show. */
const CHAT_FOLLOW_ON = (name) => `Chats you make while signed in as ${name} show up wherever you're `
  + `signed in as ${name}. Chats made without signing in stay on that device.`;
const CHAT_FOLLOW_OFF = (name) => `This browser doesn't show ${name}'s chats from other devices. To change `
  + `that, sign out here, sign in again and ask ${name}'s devices. On ${name}'s page under People that is `
  + '“not me” (press “this is me” first if it is the only button), then “this is me”, and a yes from a phone '
  + `or browser that shows these chats. If none does, an admin can set this browser to nobody, then to ${name}, `
  + 'in Settings → Phones & browsers.';

const ChatFollowNote = ({ sharedScreen }) => {
  const read = () => { try { return DeviceIdentity.owner(); } catch { return null; } };
  const [me, setMe] = React.useState(read);
  React.useEffect(() => {
    try { return DeviceIdentity.subscribeOwner(() => setMe(read())); } catch { return undefined; }
  }, []);
  const personId = me && me.chatsFollow ? me.id : null;
  // The other places this person's new chats show, told once per browser.
  const [others, setOthers] = React.useState([]);
  const seenName = personId == null ? null : `domovoi-chats-follow-seen:${personId}`;
  // Per house: person ids repeat between houses one browser visits.
  const seenKey = seenName && typeof House !== 'undefined' ? House.key(seenName) : seenName;
  React.useEffect(() => {
    setOthers([]);
    if (personId == null) return undefined;
    try { if (localStorage.getItem(seenKey)) return undefined; } catch { return undefined; }
    let gone = false;
    apiFetch(`/api/people/${personId}/devices`, { noPrompt: true }).then((rows) => {
      if (gone || !Array.isArray(rows)) return;
      // An admin's read marks no row as this device, so compare the id too.
      let here = null;
      try { here = DeviceIdentity.id(); } catch { /* none */ }
      setOthers(rows.filter((r) => r.chats_follow && !r.this_device && r.device_id !== here).map((r) => r.name));
    }).catch(() => { /* not readable now: asked again next time */ });
    return () => { gone = true; };
  }, [personId, seenKey]);
  if (sharedScreen || !me || !me.name || typeof me.chatsFollow !== 'boolean') return null;
  // Before first-run setup nothing can be confirmed, so there is nothing to do.
  const unclaimed = typeof Auth !== 'undefined' && !!Auth.status && Auth.status.setup_complete === false;
  if (!me.chatsFollow && unclaimed) return null;
  // A browser still waiting for its key says so itself (claim_approval.jsx).
  if (!me.chatsFollow && (() => { try { return !!DeviceIdentity.keyPending(); } catch { return false; } })()) {
    return null;
  }
  return (
    <div className="chat-follow-note" role="note">
      <span>{me.chatsFollow ? CHAT_FOLLOW_ON(me.name) : CHAT_FOLLOW_OFF(me.name)}</span>
      {others.length > 0 && (
        <span>
          Your new chats also show on: {others.join(', ')}.{' '}
          <button type="button" onClick={() => {
            try { localStorage.setItem(seenKey, '1'); } catch { /* shown again next time */ }
            setOthers([]);
          }}>got it</button>
        </span>
      )}
    </div>
  );
};

/* An admin reading another device's private chat: what they may do. */
const ChatAdminBanner = ({ thread }) => (thread && thread.admin_view ? (
  <div className="chat-note info" role="note">
    You're reading {thread.owner_name || 'another device'}'s private chat as an admin. You can share it or
    delete it, not write in it.
  </div>
) : null);

/* What the rail lists: a search across every chat (archived ones too),
 * the archived chats, or the chats. */
const chatRailPath = (q, archived, all = false) => {
  const query = (q || '').trim();
  const scope = all ? 'scope=all' : '';
  if (query) return `/api/chat/threads?q=${encodeURIComponent(query)}${scope ? '&' + scope : ''}`;
  if (archived) return `/api/chat/threads?archived=true${scope ? '&' + scope : ''}`;
  return scope ? `/api/chat/threads?${scope}` : '/api/chat/threads';
};

/* ─── Messages ──────────────────────────────────────────────────────────── */

/* Copy a message. The dashboard is usually opened over plain http on the
 * LAN, where browsers withhold navigator.clipboard (secure contexts only),
 * so the old hidden-textarea copy is the fallback, not dead code. */
const chatCopyText = async (text) => {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch (e) { /* fall back below */ }
  const ta = document.createElement('textarea');
  ta.value = text;
  ta.setAttribute('readonly', '');
  ta.style.cssText = 'position:fixed;top:0;left:0;opacity:0;pointer-events:none';
  document.body.appendChild(ta);
  ta.select();
  let ok = false;
  try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
  document.body.removeChild(ta);
  return ok;
};

/* Who sent a user message, as the details show it. */
const chatDeviceLabel = (m) => {
  if (m.device) return m.device;
  // `mine`: the server compared the row with this browser's X-Device-Id.
  return m.mine ? 'this browser' : (m.device_name || null);
};

/* The copy / details menu, at the pointer (right-click or long press) or
 * under the "more" button. Closes on a click elsewhere, Escape or scroll. */
const ChatMessageMenu = ({ at, canCopy, onCopy, onDetails, onClose }) => {
  const ref = React.useRef(null);
  React.useEffect(() => {
    const opened = Date.now();
    const away = (e) => { if (ref.current && !ref.current.contains(e.target)) onClose(); };
    const key = (e) => { if (e.key === 'Escape') onClose(); };
    // A scroll that lands with the tap itself (the list settling, the
    // browser bringing the button into view) must not shut the menu it
    // just opened; a scroll after that means the reader moved on.
    const scrolled = () => { if (Date.now() - opened > 250) onClose(); };
    document.addEventListener('pointerdown', away, true);
    document.addEventListener('keydown', key);
    window.addEventListener('scroll', scrolled, true);
    window.addEventListener('resize', onClose);
    return () => {
      document.removeEventListener('pointerdown', away, true);
      document.removeEventListener('keydown', key);
      window.removeEventListener('scroll', scrolled, true);
      window.removeEventListener('resize', onClose);
    };
  }, [onClose]);
  // Kept on screen: a press near the right or bottom edge opens inward.
  const left = Math.max(8, Math.min(at.x, window.innerWidth - 168));
  const top = Math.max(8, Math.min(at.y, window.innerHeight - 100));
  const item = (icon, label, run, disabled) => (
    <button type="button" className="chat-menu-item" disabled={disabled} role="menuitem"
            onClick={() => { onClose(); run(); }}>
      <Icon name={icon} size={14}/><span>{label}</span>
    </button>
  );
  return (
    <div ref={ref} className="chat-menu" role="menu" style={{ left, top }}>
      {item('copy', 'copy', onCopy, !canCopy)}
      {item('info', 'details', onDetails, false)}
    </div>
  );
};

const ChatDetailsDialog = ({ m, threadId, onCopy, onClose }) => {
  React.useEffect(() => {
    const key = (e) => { if (e.key === 'Escape') onClose(); };
    document.addEventListener('keydown', key);
    return () => document.removeEventListener('keydown', key);
  }, [onClose]);
  const rows = ChatDetails.rows({ ...m, device: chatDeviceLabel(m) }, threadId);
  return (
    <div className="chat-details-bg" onClick={onClose}>
      <div className="chat-details" role="dialog" aria-modal="true" aria-label="message details"
           onClick={(e) => e.stopPropagation()}>
        <div className="chat-details-head">
          <Icon name="info" size={16}/><strong>message details</strong>
          <span style={{ flex: 1 }}/>
          <IconButton name="x" aria-label="close" title="close" onClick={onClose}/>
        </div>
        <dl className="chat-details-rows">
          {rows.map(([label, value]) => (
            <React.Fragment key={label}>
              <dt>{label}</dt>
              <dd className={label === 'error' ? 'err' : ''}>{value}</dd>
            </React.Fragment>
          ))}
        </dl>
        <div className="chat-details-foot">
          <Button icon="copy" onClick={onCopy}>copy text</Button>
          <Button variant="primary" onClick={onClose}>close</Button>
        </div>
      </div>
    </div>
  );
};

// A touch held this long opens the menu (iOS fires no contextmenu event).
const CHAT_LONG_PRESS_MS = 500;

const ChatMessage = ({ m, threadId, onCopy, admin, onLookup, onHeadsUp, busy, stoppedJob, onCarryOn, draftHooks = null,
                       videoJobs = null, onStopVideo = null, onAnswer = null, onRetryHeld = null }) => {
  const isUser = m.role === 'user';
  const [menuAt, setMenuAt] = React.useState(null);
  const [details, setDetails] = React.useState(false);
  const press = React.useRef(null);
  const closeMenu = React.useCallback(() => setMenuAt(null), []);
  const closeDetails = React.useCallback(() => setDetails(false), []);

  // Right-click (and Android's long press, which arrives as the same
  // event). With text selected, the browser's own menu stays, so part of
  // a message can still be copied the ordinary way.
  const onContextMenu = (e) => {
    const sel = window.getSelection && String(window.getSelection());
    if (sel) return;
    e.preventDefault();
    setMenuAt({ x: e.clientX, y: e.clientY });
  };
  const cancelPress = () => {
    if (press.current) clearTimeout(press.current.timer);
    press.current = null;
  };
  const onPointerDown = (e) => {
    if (e.pointerType !== 'touch') return;
    const { clientX: x, clientY: y } = e;
    cancelPress();
    press.current = { x, y, timer: setTimeout(() => { press.current = null; setMenuAt({ x, y }); }, CHAT_LONG_PRESS_MS) };
  };
  const onPointerMove = (e) => {
    const p = press.current;
    if (p && Math.hypot(e.clientX - p.x, e.clientY - p.y) > 10) cancelPress();
  };
  const bubbleEvents = {
    onContextMenu, onPointerDown, onPointerMove,
    onPointerUp: cancelPress, onPointerCancel: cancelPress, onPointerLeave: cancelPress,
  };
  const openFromButton = (e) => {
    const r = e.currentTarget.getBoundingClientRect();
    setMenuAt({ x: isUser ? r.right - 160 : r.left, y: r.bottom + 4 });
  };

  const headsUp = !isUser && m.doc && m.doc.mode === 'heads_up' ? m.doc.heads_up : null;
  const stamp = ChatDetails.stamp(m.created_at);
  // Who Domovoi heard, on a message said into the app's chat mic.
  const speaker = !m.pending ? ChatDetails.speakerMark(m) : null;

  return (
    <div style={{ display: 'flex', flexDirection: 'column',
                  alignItems: isUser ? 'flex-end' : 'stretch', gap: 4 }}>
      {(m.images || []).length > 0 && (
        <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap',
                      justifyContent: isUser ? 'flex-end' : 'flex-start' }}>
          {m.images.map((img) => (
            <a key={img.token} href={chatUploadUrl(img.token)} target="_blank" rel="noopener">
              <img src={chatUploadUrl(img.token)} alt={img.name}
                   style={{ width: 96, height: 96, objectFit: 'cover',
                            borderRadius: 'var(--r-sm)', border: '1px solid var(--border)' }}/>
            </a>
          ))}
        </div>
      )}
      {(m.documents || []).map((d) => (
        <ChatDocs.DocChip key={d.token} doc={d} mine={isUser}/>
      ))}
      {window.ChatVideos && (m.videos_staged || []).map((v) => (
        <window.ChatVideos.StagedChip key={v.token} item={v}/>
      ))}
      {window.ChatVideos && (videoJobs || []).map((j) => (
        <window.ChatVideos.JobChip key={j.id} job={j} onStop={onStopVideo}/>
      ))}
      {isUser && !m.content && ((m.documents || []).length > 0 || (m.videos_staged || []).length > 0
        || (videoJobs || []).length > 0) ? null : isUser ? (
        <div {...bubbleEvents}
             style={{ maxWidth: '76%', padding: '9px 13px', fontSize: 13, lineHeight: 1.55,
                      background: 'var(--card)', border: '1px solid var(--border)',
                      borderRadius: 'var(--r-md)', whiteSpace: 'pre-wrap',
                      overflowWrap: 'break-word' }}>
          {m.content}
        </div>
      ) : (
        <div style={{ display: 'flex', gap: 10, maxWidth: '86%' }}>
          <span style={{ flexShrink: 0, marginTop: 3 }}><DomovoiGlyph size={14}/></span>
          <div {...bubbleEvents}
               style={{ fontSize: 13, lineHeight: 1.6, overflowWrap: 'break-word', minWidth: 0,
                        flex: (m.draft || m.print_attachment || hasMediaCards(m)) && !m.pending ? 1 : undefined }}>
            {headsUp ? (
              // A heads-up card is the reply until an option is picked
              // (documents plan D3): its own sentence and buttons.
              <ChatDocs.HeadsUpCard card={headsUp} busy={busy}
                                    onPick={onHeadsUp ? (option) => onHeadsUp(m, option) : null}/>
            ) : m.print_attachment && !m.pending && window.ChatDrafts && draftHooks ? (
              <window.ChatDrafts.AttachmentCard m={m} onPrint={draftHooks.printAttachment} canPrint={draftHooks.canPrint}/>
            ) : m.draft && !m.pending && window.ChatDrafts && draftHooks ? (
              // A draft (chat_drafts.jsx): the card, not the text.
              <window.ChatDrafts.DraftCard m={m} latest={draftHooks.latest[m.draft.id] || null}
                                          onOpen={draftHooks.open} onSave={draftHooks.save}
                                          onPrint={draftHooks.print} canPrint={draftHooks.canPrint}
                                          onRevise={draftHooks.revise}/>
            ) : m.stats && m.stats.lookup_card
              ? <ChatLookups.Card m={m} busy={busy} onDecide={onLookup}/>
              : <div className="chat-md" dangerouslySetInnerHTML={{ __html: window.chatMarkdownHtml(m.content || '') }}/>}
            {!m.pending && m.media && window.ChatMedia && <window.ChatMedia.Cards media={m.media}/>}
            {!m.pending && m.stats && m.stats.model_role === 'model_waiting' && m.retryable && onRetryHeld && (
              // Once an admin has agreed, the same question is asked again.
              <div style={{ marginTop: 6 }}>
                <Button disabled={busy} onClick={() => onRetryHeld(m)}>try again</Button>
              </div>
            )}
            {!m.pending && m.stats && m.stats.model_role === 'model_waiting' && Auth.isLoggedIn && Auth.isLoggedIn() && (
              // Only an admin can agree, so only an admin is offered the way.
              <div style={{ marginTop: 6 }}>
                <Button onClick={() => { window.location.hash = '#settings/models'; }}>open Models to agree</Button>
              </div>
            )}
            {m.pending && m.status === 'waiting_for_voice' && !m.content && (
              <span className="mono chat-doc-checking">a spoken answer goes first…</span>
            )}
            {m.pending && m.status === 'drafting' && (
              <span className="mono chat-doc-checking">writing the draft…</span>
            )}
            {m.pending && m.status === 'checking' && !m.content && (
              <span className="mono chat-doc-checking">reading the passages and checking the answer…</span>
            )}
            {m.pending && (m.status === 'reading_letter' || m.status === 'checking_letter') && !m.content && (
              // A letter photo (documents plan D6): read, then explained and
              // its dates and amounts checked against what was read.
              <span className="mono chat-doc-checking">
                {m.status === 'reading_letter' ? 'reading the letter in the photo…'
                  : 'explaining it and checking its dates and amounts…'}
              </span>
            )}
            {m.pending && m.job && !m.content && (
              <ChatDocs.JobProgress job={m.job} onStop={ChatDocs.isLive(m.job) ? ChatDocs.stopJob : null}/>
            )}
            {m.pending && !m.job && <span className="mono" style={{ color: 'var(--fg-faint)' }}>▍</span>}
            {!m.pending && !headsUp && <ChatDocs.DocAnswer doc={m.doc} stoppedJob={stoppedJob} onCarryOn={onCarryOn}/>}
            {!m.pending && onAnswer && m.stats && m.stats.yes_no && m.stats.expect_followup && (
              // The house asked a yes/no question (stats.yes_no, set by the
              // core: domovoi/asking.py): one press answers it, as typing
              // "yes" or "no" does. Only under the thread's last message.
              <div style={{ display: 'flex', gap: 6, marginTop: 6 }}>
                <Button disabled={busy} onClick={() => onAnswer('yes')}>Yes</Button>
                <Button variant="ghost" disabled={busy} onClick={() => onAnswer('no')}>No</Button>
              </div>
            )}
            <ChatReplyError m={m} admin={admin}/>
          </div>
        </div>
      )}
      {speaker && (
        <div className={`chat-speaker${speaker.soft ? ' soft' : ''}`}
             title={speaker.description} aria-label={speaker.description}>
          <Icon name="mic" size={11}/>
          {speaker.name && <Avatar name={speaker.name}/>}
          <span>{speaker.label}</span>
        </div>
      )}
      {!m.pending && (
        <div className={`chat-stamp${isUser ? ' mine' : ''}`}>
          {stamp && <span className="mono">{stamp}</span>}
          <button type="button" className="chat-more" title="message actions" aria-label="message actions"
                  aria-haspopup="menu" onClick={openFromButton}>
            <Icon name="ellipsis" size={14}/>
          </button>
        </div>
      )}
      {menuAt && (
        <ChatMessageMenu at={menuAt} canCopy={!!m.content} onClose={closeMenu}
                         onCopy={() => onCopy(m.content)} onDetails={() => setDetails(true)}/>
      )}
      {details && (
        <ChatDetailsDialog m={m} threadId={threadId} onClose={closeDetails}
                           onCopy={() => { onCopy(m.content); closeDetails(); }}/>
      )}
    </div>
  );
};

/* ─── Page ──────────────────────────────────────────────────────────────── */

/* Below this page width the chat list and the conversation take turns
 * instead of sitting side by side (styles.css .chat-page.narrow): the
 * 250 px list plus its 16 px gap would leave the conversation under
 * 400 px. A phone, a Fold's inner screen beside the sidebar (604 px) and
 * a phone on its side (532 px at 812) are all narrow. */
const CHAT_TWO_PANE_MIN = 666;

/* The page's width before it has one to measure (the first render): the
 * shell's 16 px phone padding at 760 px and below, else the 232 px sidebar
 * and 24 px padding. Measured for real before the first paint. */
const chatGuessNarrow = () => {
  const w = window.innerWidth || 1280;
  return (w <= 760 ? w - 32 : w - 232 - 48) < CHAT_TWO_PANE_MIN;
};

/* true while `ref`'s element is narrower than CHAT_TWO_PANE_MIN. */
const useChatNarrow = (ref) => {
  const [narrow, setNarrow] = React.useState(chatGuessNarrow);
  React.useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return undefined;
    const measure = () => {
      const w = el.getBoundingClientRect().width;
      if (w > 0) setNarrow(w < CHAT_TWO_PANE_MIN);
    };
    measure();
    if (typeof ResizeObserver === 'undefined') {
      window.addEventListener('resize', measure);
      return () => window.removeEventListener('resize', measure);
    }
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, [ref]);
  return narrow;
};

/* Chat while the household's AI features are off (Settings → Chat & AI →
 * Models): the same page, with a notice at the top of the thread view
 * (every chat, new or old; once, not again by the composer), because house
 * commands still work (web/backend/api/chat.py send_message, owner
 * 2026-11-28). The controls only the model can answer are hidden (no
 * misleading controls): the paperclip and a pasted picture, a draft's
 * Revise box, a lookup card's answers, a heads-up card's picks and a
 * stopped summary's "carry on". A message only the model could answer gets
 * the server's sentence as its reply. */
const ChatAiOffNotice = () => (
  <div className="chat-ai-off-notice" role="note">
    <Icon name="info" size={14}/>
    <span className="chat-ai-off-notice-text">{CHAT_AI_OFF_NOTICE}</span>
  </div>
);

const ChatPage = () => {
  const ai = useAiFeatures();
  return <ChatPageMain ai={ai}/>;
};

const ChatPageMain = ({ ai = true }) => {
  const [fire, toastNode] = useToast();
  const copyMessage = async (text) => fire((await chatCopyText(text || '')) ? 'copied' : 'copy failed');
  const { items: threads, error: threadsError, refresh: refreshThreads } =
    useApiList('/api/chat/threads', { pickItems: (x) => x.threads, eventTypes: ['chat.changed'] });
  // The rail: the chats, the archived ones, or a search across them all.
  const [railQuery, setRailQuery] = React.useState('');
  const [showArchived, setShowArchived] = React.useState(false);
  const railQ = useDebouncedValue(railQuery, 250);
  const admin = useAdminSignedIn();
  // An admin's list filter: "My chats" (this device's and the shared ones)
  // or "All chats in the house".
  const [allChats, setAllChats] = React.useState(false);
  const railPath = chatRailPath(railQ, showArchived, admin && allChats);
  const railList = useApiList(railPath, { pickItems: (x) => x.threads, eventTypes: ['chat.changed'] });
  const railItems = railPath === '/api/chat/threads' ? threads : railList.items;
  const refreshAll = () => { refreshThreads(); railList.refresh(); };
  const { data: modelsInfo, refresh: refreshModels } = useApiObject('/api/chat/models');
  const sharedScreen = (typeof useSharedScreen === 'function' ? useSharedScreen : () => false)();
  // The open thread as the server last described it (its access fields).
  const [openThread, setOpenThread] = React.useState(null);
  // Pictures can't be read here (the vision model isn't installed): the
  // paperclip opens this note instead of the picker.
  const visionMissing = ChatDetails.visionMissing(modelsInfo);
  const [pictureNote, setPictureNote] = React.useState(false);

  const [threadId, setThreadId] = React.useState(null);
  const [messages, setMessages] = React.useState([]);
  const [draft, setDraft] = React.useState('');
  const [attachments, setAttachments] = React.useState([]); // [{token, name}]
  // Documents staged for the next message (chat_documents.jsx): their metadata.
  const [docAttachments, setDocAttachments] = React.useState([]);
  const [docBusy, setDocBusy] = React.useState(0);
  // A video staged for the next message (chat_videos.jsx): {token, name,
  // duration_s, size, estimate_text}, or {uploading, pct, name, abort}.
  const Videos = window.ChatVideos || null;
  const [videoStaged, setVideoStaged] = React.useState(null);
  const videoOffered = !!(Videos && Videos.available(modelsInfo));
  const [sending, setSending] = React.useState(false);
  const pageRef = React.useRef(null);
  const narrow = useChatNarrow(pageRef);
  // Drafts (chat_drafts.jsx): the document panel, which draft it shows and
  // a counter that makes it read the draft again after a new version; the
  // thread's drafts (for "latest v4" on an older card); the Print dialog.
  const Drafts = window.ChatDrafts || null;
  const useWide = (Drafts && Drafts.useWidthAtLeast) || (() => false);
  const wideCanvas = useWide(pageRef, Drafts ? Drafts.WIDE_MIN : 1100);
  const printing = (typeof usePrintingAvailability === 'function' ? usePrintingAvailability : () => ({}))();
  const [canvas, setCanvas] = React.useState(null);        // {id, version}
  const [canvasKey, setCanvasKey] = React.useState(0);
  const [draftLatest, setDraftLatest] = React.useState({});
  const [printDraft, setPrintDraft] = React.useState(null); // {id, version, title}
  const keepCanvasVersion = React.useCallback((v) => {
    setCanvas((c) => (c && c.version !== v ? { ...c, version: v } : c));
  }, []);
  // Narrow: the list or the conversation, and a chat page opens on the
  // conversation (the "ask anything" state and the composer) with the
  // list one press away. Wide: the list beside it, as before.
  const [railOpen, setRailOpen] = React.useState(() => !chatGuessNarrow());
  const wasNarrow = React.useRef(narrow);
  React.useEffect(() => {
    // Crossing the line (a Fold opened or closed, a phone turned): the
    // list goes beside the conversation, or out of its way.
    if (wasNarrow.current !== narrow) setRailOpen(!narrow);
    wasNarrow.current = narrow;
  }, [narrow]);
  const scrollRef = React.useRef(null);
  const fileRef = React.useRef(null);
  const inputRef = React.useRef(null);

  // A thread's messages are read on the device tier: on a browser that is
  // not paired yet the read is refused, apiGet opens the pair modal, and
  // the refusal re-runs the read once a credential arrives. The thread
  // list is a useApiList and recovers on its own.
  const [messagesRefusal, setMessagesRefusal] = React.useState(null);
  // The thread's long-document jobs (chat_doc_jobs.py): running ones show
  // their progress, stopped ones let their reply carry on.
  const [jobs, setJobs] = React.useState([]);
  // The thread's videos (chat_videos.py): each one's progress or result.
  const [videos, setVideos] = React.useState([]);
  const loadMessages = async (id) => {
    try {
      const r = await apiGet(`/api/chat/threads/${id}/messages`, { headers: callerDeviceHeaders() });
      setMessages(r.messages || []);
      setJobs(r.jobs || []);
      setVideos(r.videos || []);
      setOpenThread(r.thread || null);
      setMessagesRefusal(null);
    } catch (e) {
      setMessages([]);
      setJobs([]);
      setVideos([]);
      setOpenThread(null);
      // Unshared (or deleted) while it was open: say so and close it.
      if (e && e.status === 404) { setThreadId(null); fire(CHAT_GONE_LINE); }
      setMessagesRefusal(e && (e.status === 401 || e.status === 403
        || (e.status === 429 && e.deviceTokenWait)) ? e : null);
    }
  };
  const reloadMessages = React.useCallback(() => {
    if (threadId != null) loadMessages(threadId);
  }, [threadId]);
  useRetryAfterCredential(messagesRefusal, reloadMessages);

  // A job running in this thread that this page didn't start (the page was
  // left and opened again, another device asked): its progress, read every
  // two seconds until it ends, then the thread again (its reply is in).
  const sendingRef = React.useRef(false);
  const liveJobs = jobs.filter((j) => ChatDocs.isLive(j));
  const liveKey = liveJobs.map((j) => j.id).join(',');
  React.useEffect(() => {
    if (!liveKey || threadId == null) return undefined;
    let gone = false;
    const tick = async () => {
      const next = [];
      let ended = false;
      for (const j of liveJobs) {
        try {
          const v = await apiGet(`/api/chat/doc-jobs/${j.id}`);
          next.push(v);
          if (!ChatDocs.isLive(v)) ended = true;
        } catch { ended = true; }
      }
      if (gone) return;
      if (ended) { if (!sendingRef.current) loadMessages(threadId); return; }
      setJobs((cur) => cur.map((j) => next.find((v) => v.id === j.id) || j));
    };
    const timer = setInterval(tick, 2000);
    return () => { gone = true; clearInterval(timer); };
  }, [liveKey, threadId]);
  const carryOn = async (job) => {
    const v = await ChatDocs.resumeJob(job);
    setJobs((cur) => [...cur.filter((j) => j.id !== v.id), v]);
  };
  // A video being watched (chat_videos.py): its progress, read every
  // three seconds until it ends, then the thread again (the summary is in).
  const liveVideos = Videos ? videos.filter((v) => Videos.isLive(v)) : [];
  const liveVideoKey = liveVideos.map((v) => v.id).join(',');
  React.useEffect(() => {
    if (!liveVideoKey || threadId == null || !Videos) return undefined;
    let gone = false;
    const tick = async () => {
      const next = [];
      let ended = false;
      for (const v of liveVideos) {
        try {
          const n = await Videos.getJob(v.id);
          next.push(n);
          if (!Videos.isLive(n)) ended = true;
        } catch { ended = true; }
      }
      if (gone) return;
      if (ended) { if (!sendingRef.current) loadMessages(threadId); return; }
      setVideos((cur) => cur.map((v) => next.find((n) => n.id === v.id) || v));
    };
    const timer = setInterval(tick, 3000);
    return () => { gone = true; clearInterval(timer); };
  }, [liveVideoKey, threadId]);
  const stopVideo = async (job) => {
    const v = await Videos.stopJob(job);
    setVideos((cur) => cur.map((x) => (x.id === v.id ? v : x)));
  };
  const videosByMessage = {};
  videos.forEach((v) => { (videosByMessage[v.message_id] = videosByMessage[v.message_id] || []).push(v); });
  const stoppedJobs = jobs.filter((j) => j.state === 'stopped' || j.state === 'failed');
  // The newest reply of a stopped job is the one that offers carry on.
  const carryOnAt = {};
  messages.forEach((m) => {
    const j = m.doc && m.doc.job;
    if (j && stoppedJobs.some((s) => s.id === j.id)) carryOnAt[j.id] = m.id;
  });

  // A chat the help panel started ("ask Domovoi", help.jsx): open it with
  // the question typed in, for the person to send (or change) themselves.
  React.useEffect(() => {
    const takeHelp = () => {
      const h = window.DomovoiHelpHandoff && window.DomovoiHelpHandoff.take();
      if (!h) return;
      setThreadId(h.threadId);
      loadMessages(h.threadId);
      setDraft(h.draft || '');
      refreshThreads();
      if (inputRef.current) inputRef.current.focus();
    };
    takeHelp();
    window.addEventListener('domovoi-help-handoff', takeHelp);
    return () => window.removeEventListener('domovoi-help-handoff', takeHelp);
  }, []);

  // Narrow, the list and the conversation take turns (useChatNarrow), so
  // opening a chat puts the list away; the panel button brings it back.
  const hideRailOnPhone = () => {
    if (narrow) setRailOpen(false);
  };
  const selectThread = (t) => {
    setThreadId(t.id);
    setOpenThread(t && typeof t.shared === 'boolean' ? t : null);
    loadMessages(t.id);
    hideRailOnPhone();
    if (t.id !== threadId) setCanvas(null);
  };

  // The thread's drafts, read again whenever a draft row comes or goes.
  const draftRows = messages.filter((m) => m.draft && !m.pending).length;
  React.useEffect(() => {
    if (!Drafts || threadId == null || draftRows === 0) { setDraftLatest({}); return; }
    let stop = false;
    Drafts.api.thread(threadId).then((r) => {
      if (stop) return;
      const by = {};
      (r.drafts || []).forEach((d) => { by[d.id] = d; });
      setDraftLatest(by);
    }).catch(() => {});
    return () => { stop = true; };
  }, [threadId, draftRows, canvasKey]);
  const draftHooks = Drafts ? {
    latest: draftLatest,
    canPrint: !!printing.hasPrinter,
    open: (id, version) => { setCanvas({ id, version }); setCanvasKey((k) => k + 1); },
    // false: refused (a reply is still being written), so the box keeps its words.
    revise: (id, text) => {
      if (sendingRef.current || docBusy) return false;
      send({ draftId: id, text });
      return true;
    },
    print: (id, version) => setPrintDraft({ id, version,
      title: ((draftLatest[id] || {}).title) || 'draft' }),
    printAttachment: (attachment) => setPrintDraft({ attachment, title: attachment.name }),
    save: async (id, version) => {
      if (openThread && openThread.shared === false
          && !await askConfirm(CHAT_SAVE_PRIVATE_ASK, { confirmLabel: 'Save' })) return;
      try {
        const r = await Drafts.api.save(id, version, null);
        fire(`saved ${r.rel_path} · ${r.check ? r.check.line : ''}`);
        setCanvasKey((k) => k + 1);
      } catch (e) { fire((typeof apiErrorText === 'function' && apiErrorText(e, 0)) || 'save failed'); }
    },
  } : null;

  // #chat/<id>: open that thread (the Documents page's "Ask about this
  // document" makes one and lands here). The address goes back to #chat.
  React.useEffect(() => {
    const follow = () => {
      const m = /^#?chat\/(\d+)$/.exec(String(window.location.hash || ''));
      if (!m) return;
      selectThread({ id: Number(m[1]) });
      try { window.history.replaceState(null, '', '#chat'); } catch { /* the address stays */ }
      refreshThreads();
    };
    follow();
    window.addEventListener('hashchange', follow);
    return () => window.removeEventListener('hashchange', follow);
  }, []);

  // The thread keeps its newest line in view: on a new message, and when
  // the thread itself gets shorter or taller (the keyboard coming up, the
  // composer growing a line, a phone turning) while the reader was at the
  // bottom. Scrolled up to read, it stays where it is.
  const atBottom = React.useRef(true);
  const onThreadScroll = (e) => {
    const el = e.currentTarget;
    atBottom.current = el.scrollHeight - el.scrollTop - el.clientHeight < 40;
  };
  React.useEffect(() => {
    const el = scrollRef.current;
    if (el) el.scrollTop = el.scrollHeight;
    atBottom.current = true;
  }, [messages]);
  React.useEffect(() => {
    const el = scrollRef.current;
    if (!el || typeof ResizeObserver === 'undefined') return undefined;
    atBottom.current = true;   // a thread that just came back opens at its end
    const ro = new ResizeObserver(() => { if (atBottom.current) el.scrollTop = el.scrollHeight; });
    ro.observe(el);
    return () => ro.disconnect();
  }, [narrow, railOpen]);

  // Narrow, the composer is one row and its text grows with what is typed,
  // to five lines (styles.css caps it at 140 px and it scrolls past that).
  React.useLayoutEffect(() => {
    const el = inputRef.current;
    if (!el) return;
    el.style.height = '';
    if (narrow) el.style.height = `${Math.min(el.scrollHeight, 140)}px`;
  }, [draft, narrow, railOpen]);

  const newThread = async () => {
    try {
      const t = await apiPost('/api/chat/threads', {});
      refreshThreads();
      setThreadId(t.id);
      setOpenThread(t);
      setMessages([]);
      hideRailOnPhone();
    } catch { fire('could not create chat'); }
  };

  // A shared chat's delete is for everyone in the house; a private one's
  // is this device's (and the admins' view of it).
  const deleteThread = async (t) => {
    const ask = t.shared === false
      ? `Delete "${t.title || 'new chat'}"? This can't be undone.`
      : `Delete "${t.title || 'new chat'}"? Deletes it for everyone in the house. This can't be undone.`;
    if (!await askConfirm(ask)) return;
    try {
      await apiDelete(`/api/chat/threads/${t.id}`);
      if (t.id === threadId) { setThreadId(null); setMessages([]); }
      refreshAll();
    } catch { fire('delete failed'); }
  };

  // A name set here is the person's: the model's title never replaces it.
  const renameThread = async (t) => {
    const name = await askPrompt('Rename chat', { value: t.title || '', confirmLabel: 'Rename' });
    if (name == null) return;
    const title = name.trim();
    if (!title || title === t.title) return;
    try {
      await apiPatch(`/api/chat/threads/${t.id}`, { title });
      refreshAll();
    } catch { fire('rename failed'); }
  };

  const archiveThread = async (t) => {
    try {
      await apiPatch(`/api/chat/threads/${t.id}`, { archived: !t.archived });
      fire(t.archived ? 'moved back to chats' : 'archived');
      refreshAll();
    } catch { fire(t.archived ? 'could not move it back' : 'archive failed'); }
  };

  // One video a message (chat_videos.jsx): its length is checked here
  // before anything is sent, then it goes up with a progress bar.
  const attachVideo = async (f) => {
    if (!videoOffered) { fire("videos can't be attached on this server"); return; }
    if (videoStaged) { fire('one video a message'); return; }
    const max = (modelsInfo.video && modelsInfo.video.max_seconds) || 180;
    const maxMb = (modelsInfo.video && modelsInfo.video.max_mb) || 2048;
    if (f.size > maxMb * 1024 * 1024) { fire('Videos up to 2 GB can be attached.'); return; }
    const secs = await Videos.durationOf(f);
    if (secs != null && secs > max + 0.5) {
      fire(`Videos up to 3 minutes can be attached. This one is ${Videos.clock(secs)} long.`);
      return;
    }
    const up = Videos.upload(f, (pct) => setVideoStaged((cur) => (cur && cur.uploading ? { ...cur, pct } : cur)));
    setVideoStaged({ token: `up-${Date.now()}`, name: f.name, uploading: true, pct: 0, abort: up.abort });
    try {
      const meta = await up.promise;
      setVideoStaged(meta);
    } catch (e) {
      setVideoStaged(null);
      if (!e.aborted) fire(Videos.refusalText(e));
    }
  };

  const attach = async (files) => {
    const all = Array.from(files);
    const videoFiles = Videos ? all.filter((f) => Videos.isVideo(f)) : [];
    if (videoFiles.length) attachVideo(videoFiles[0]);
    const rest = all.filter((f) => !videoFiles.includes(f));
    const pictures = rest.filter((f) => ChatDocs.isPicture(f));
    const documents = rest.filter((f) => !ChatDocs.isPicture(f));
    // A picture with no vision model to read it: the note says why.
    if (pictures.length && visionMissing) {
      setPictureNote(true);
      refreshModels();
    }
    for (const f of visionMissing ? [] : pictures.slice(0, 4 - attachments.length)) {
      const form = new FormData();
      form.append('file', f);
      try {
        const up = await apiUpload('/api/chat/uploads', form);
        setAttachments((cur) => [...cur, up]);
      } catch (e) {
        // The server's reason in words (a HEIC photo: what to do instead).
        fire(ChatDetails.uploadRefusalText(e.status, e.detail) || 'upload failed');
      }
    }
    for (const f of documents.slice(0, 4 - docAttachments.length)) {
      setDocBusy((n) => n + 1);
      try {
        const meta = await ChatDocs.upload(f);
        setDocAttachments((cur) => [...cur, meta]);
      } catch (e) {
        // Every refusal is a sentence: an old .doc, a scan, a zip bomb.
        fire(ChatDocs.refusalText(e));
      } finally {
        setDocBusy((n) => n - 1);
      }
    }
  };

  const [internetInfo] = ChatLookups.useInternet();
  // "Share with household" on or off (the owning device or an admin).
  const setShared = async (shared) => {
    if (threadId == null) return;
    const ask = openThread && openThread.follows ? CHAT_UNSHARE_FOLLOWS_ASK : CHAT_UNSHARE_ASK;
    if (!shared && !await askConfirm(ask, { confirmLabel: 'Stop sharing' })) return;
    try {
      const t = await apiPatch(`/api/chat/threads/${threadId}`, { shared });
      if (t && typeof t.shared === 'boolean') setOpenThread(t);
      fire(shared ? 'shared with the household' : t && t.follows ? 'private again' : 'private to this device again');
      refreshAll();
    } catch (e) { fire((typeof apiErrorText === 'function' && apiErrorText(e, 0)) || 'could not change it'); }
  };

  const setChatInternet = async (allowed) => {
    try {
      await apiPatch(`/api/chat/threads/${threadId}`, { internet_allowed: allowed });
      fire(allowed ? 'this chat may look things up' : 'this chat asks first again');
      refreshThreads();
    } catch { fire('could not change it'); }
  };

  // The answer to a permission card: the card shows it at once, and the
  // reply streams as a send does.
  // "Try again" on a reply that only said the model is waiting for an admin.
  const retryHeld = async () => {
    if (sending || threadId == null) return;
    setSending(true);
    try {
      await chatSendStream(threadId, {}, () => {}, null, null, { path: `/api/chat/threads/${threadId}/retry` });
    } catch (e) {
      fire(e.message || 'couldn’t try that again');
    }
    await loadMessages(threadId);
    setSending(false);
  };
  const decideLookup = async (m, decision) => {
    if (sending || threadId == null) return;
    setSending(true);
    setMessages((cur) => [
      ...cur.map((x) => (x.id === m.id ? ChatLookups.decided(x, decision) : x)),
      { id: 'pending', role: 'assistant', content: '', pending: true },
    ]);
    try {
      const { done, errorDetail, errorCode, errorModel } = await chatSendStream(
        threadId, { decision, device_id: DeviceIdentity.id() },
        (delta) => setMessages((cur) => cur.map((x) => (x.id === 'pending' ? { ...x, content: x.content + delta } : x))),
        null, null,
        { path: `/api/chat/threads/${threadId}/lookups/${m.id}`,
          onReplace: (text) => setMessages((cur) => cur.map((x) => (x.id === 'pending' ? { ...x, content: text } : x))) },
      );
      setMessages((cur) => cur.map((x) =>
        x.id === 'pending'
          ? (done || { ...x, pending: false, error: errorDetail, error_code: errorCode, model: errorModel })
          : x));
      refreshThreads();
    } catch (e) {
      setMessages((cur) => cur.filter((x) => x.id !== 'pending'));
      fire(ChatDetails.sendFailureText(e));
      loadMessages(threadId);
    }
    setSending(false);
  };

  // `revise`: {draftId, text} from a draft card's Revise box (that text is
  // a revision of that draft, whatever it says); else the composer's.
  // {text} alone (no draftId): a Yes or No button's answer, sent as typed
  // without touching the composer.
  const send = async (revise = null) => {
    const content = revise ? revise.text : draft.trim();
    const docs = revise ? [] : docAttachments;
    const video = !revise && videoStaged && !videoStaged.uploading ? videoStaged : null;
    if ((!content && docs.length === 0 && !video) || sending || docBusy || (videoStaged && videoStaged.uploading)) return;
    let id = threadId;
    const madeThread = id == null;
    if (id == null) {
      try {
        const t = await apiPost('/api/chat/threads', {});
        id = t.id;
        setThreadId(id);
        setOpenThread(t);
      } catch { fire('could not create chat'); return; }
    }
    const images = revise ? [] : attachments;
    if (!revise) {
      setDraft('');
      setAttachments([]);
      setDocAttachments([]);
      setVideoStaged(null);
    }
    setSending(true);
    sendingRef.current = true;
    setMessages((cur) => [
      ...cur,
      { id: `u-${Date.now()}`, role: 'user', content, images, documents: docs,
        videos_staged: video ? [video] : [],
        created_at: new Date().toISOString(), device: 'this browser' },
      { id: 'pending', role: 'assistant', content: '', pending: true },
    ]);
    try {
      // device_id: which install sent it, for the message's details (V017).
      // heads_up: this browser's heads-up switch and silenced kinds (D3).
      const body = { content, images, documents: docs.map((d) => ({ token: d.token })),
                     device_id: DeviceIdentity.id(), heads_up: ChatDocs.headsUpPrefs() };
      if (revise && revise.draftId != null) body.revise_draft = revise.draftId;
      if (video) body.videos = [{ token: video.token }];
      const { done, errorDetail, errorCode, errorModel } = await chatSendStream(id, body, (delta) => {
        setMessages((cur) => cur.map((m) =>
          m.id === 'pending' ? { ...m, content: m.content + delta } : m));
      }, (state) => {
        setMessages((cur) => cur.map((m) => (m.id === 'pending' ? { ...m, status: state } : m)));
      }, (job) => {
        // A long document read in parts: the reply's place shows how far.
        setMessages((cur) => cur.map((m) => (m.id === 'pending' ? { ...m, job } : m)));
      }, { onReplace: (text) => setMessages((cur) => cur.map((m) => (m.id === 'pending' ? { ...m, content: text } : m))) });
      setMessages((cur) => cur.map((m) =>
        m.id === 'pending'
          ? (done || { ...m, pending: false, error: errorDetail, error_code: errorCode,
                       model: errorModel || m.model })
          : m));
      // The server's own "Something went wrong" (code chat_failed): the
      // words go back in the box to send again, as for a failed fetch.
      if (!done && errorCode === 'chat_failed' && !revise && content) setDraft((d) => d || content);
      refreshThreads();
      // A draft written or revised: the panel shows the new version (it
      // opens by itself beside the conversation on a wide screen).
      const madeDraft = done && done.draft && done.draft.action !== 'print' ? done.draft : null;
      if (madeDraft && Drafts) {
        if ((canvas && canvas.id === madeDraft.id) || wideCanvas) {
          setCanvas({ id: madeDraft.id, version: madeDraft.version });
        }
        setCanvasKey((k) => k + 1);
      }
      // Refused for want of the vision model: re-read what's installed, so
      // the paperclip explains it next time instead of opening the picker.
      const code = (done && done.stats && done.stats.error_code) || errorCode;
      if (code === 'vision_model_missing') refreshModels();
    } catch (e) {
      if (e && e.aiOff) {
        // Only the model could answer it and AI is off: the server's
        // sentence is the reply, said here (the server stored neither
        // message). A chat made for it is empty, so it goes too.
        setMessages((cur) => cur.map((m) =>
          m.id === 'pending' ? { ...m, id: `ai-off-${Date.now()}`, pending: false, content: e.message, ai_off: true } : m));
        setSending(false);
        sendingRef.current = false;
        if (madeThread) {
          try { await apiDelete(`/api/chat/threads/${id}`); } catch { /* left empty */ }
          setThreadId(null);
          setOpenThread(null);
          refreshAll();
        }
        return;
      }
      // A send that failed (a 500, the network): one plain sentence, never
      // "500 Internal Server Error: …", and the words back in the box to
      // send again (ChatDetails.sendFailureText).
      setMessages((cur) => cur.map((m) =>
        m.id === 'pending'
          ? { ...m, id: `failed-${Date.now()}`, pending: false, error: ChatDetails.sendFailureText(e),
              error_code: 'send_failed' }
          : m));
      if (!revise && content) setDraft((d) => d || content);
    }
    setSending(false);
    sendingRef.current = false;
    // A stopped summary can carry on: the thread's jobs, read again; a
    // video sent is being watched now: the thread again, for its chip.
    if (id != null) {
      if (video) { loadMessages(id); } else {
        try { setJobs((await apiGet(`/api/chat/threads/${id}/messages`)).jobs || []); } catch { /* next open */ }
      }
    }
  };

  // A pick on a heads-up card (documents plan D3): the card keeps it, and
  // the question before it is answered that way, streamed like a send.
  // "choose another" answers nothing: the paperclip opens.
  const pickHeadsUp = async (card, option) => {
    const id = threadId;
    if (sending || id == null || typeof card.id !== 'number') return;
    const body = { message_id: card.id, option, heads_up: ChatDocs.headsUpPrefs() };
    const chose = (cur) => cur.map((m) => (m.id === card.id && m.doc && m.doc.heads_up
      ? { ...m, doc: { ...m.doc, heads_up: { ...m.doc.heads_up, chosen: option } } } : m));
    if (option === 'choose_another') {
      try {
        await apiPost(`/api/chat/threads/${id}/heads-up`, body);
        setMessages(chose);
        if (fileRef.current) fileRef.current.click();
      } catch (e) { fire(ChatDocs.refusalText(e)); }
      return;
    }
    setSending(true);
    sendingRef.current = true;
    setMessages((cur) => [...chose(cur), { id: 'pending', role: 'assistant', content: '', pending: true }]);
    try {
      const { done, errorDetail, errorCode, errorModel } = await chatSendStream(id, body, (delta) => {
        setMessages((cur) => cur.map((m) => (m.id === 'pending' ? { ...m, content: m.content + delta } : m)));
      }, (state) => {
        setMessages((cur) => cur.map((m) => (m.id === 'pending' ? { ...m, status: state } : m)));
      }, (job) => {
        setMessages((cur) => cur.map((m) => (m.id === 'pending' ? { ...m, job } : m)));
      }, { path: `/api/chat/threads/${id}/heads-up` });
      setMessages((cur) => cur.map((m) => (m.id === 'pending'
        ? (done || { ...m, pending: false, error: errorDetail, error_code: errorCode, model: errorModel || m.model })
        : m)));
    } catch (e) {
      // Refused (answered already, a newer message): the thread as it is.
      setMessages((cur) => cur.filter((m) => m.id !== 'pending'));
      fire(ChatDetails.sendFailureText(e));
    }
    setSending(false);
    sendingRef.current = false;
    loadMessages(id);
  };

  // A screenshot pasted into the box attaches like the paperclip's
  // pictures (help: "paste or attach a screenshot").
  const onPaste = (e) => {
    const files = Array.from((e.clipboardData && e.clipboardData.files) || [])
      .filter((f) => /^image\//.test(f.type));
    if (!files.length || !ai) return;
    e.preventDefault();
    if (visionMissing) { setPictureNote(true); refreshModels(); return; }
    attach(files);
  };

  const onKeyDown = (e) => {
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send(); }
  };

  const visionPill = attachments.length > 0 && modelsInfo && !visionMissing && (
    <Pill tone="idle">answers with {modelsInfo.vision_model}</Pill>
  );

  // The paperclip: the picker, or — when a picture would be refused —
  // the note saying why (and a fresh read, in case an admin has since
  // installed the model; the note goes once the read says so).
  // Documents are read on the server whatever the vision model, so the
  // picker always opens; a picture is the one thing the note may stop.
  const pickPictures = () => {
    setPictureNote(false);
    if (fileRef.current) fileRef.current.click();
  };
  const showPictureNote = visionMissing && (pictureNote || attachments.length > 0);

  // Narrow: the list fills the page while it is open, the conversation
  // otherwise. Wide: the conversation always, the list beside it.
  const showPane = !narrow || !railOpen;

  const textarea = (
    <textarea ref={inputRef} className="chat-input" value={draft}
              onChange={(e) => setDraft(e.target.value)}
              onKeyDown={onKeyDown} onPaste={onPaste} rows={narrow ? 1 : 2} aria-label="message"
              placeholder={narrow ? 'message the domovoi…'
                : 'message the domovoi… (Enter to send, Shift+Enter for a new line)'}/>
  );
  const clip = (
    <IconButton name="paperclip"
                title={visionMissing
                  ? "attach documents (pictures need the vision model, which isn't installed)"
                  : videoOffered ? 'attach pictures or documents (up to 4 of each), or one short video'
                    : 'attach pictures or documents (up to 4 of each)'}
                aria-label="attach pictures or documents"
                onClick={pickPictures}/>
  );
  const sendButton = (
    <Button variant="primary" icon="send" className="btn btn-primary chat-send" onClick={() => send()}
            disabled={sending || docBusy > 0 || !!(videoStaged && videoStaged.uploading)
                      || (!draft.trim() && docAttachments.length === 0 && !videoStaged)}
            aria-label={sending ? 'thinking…' : 'send'}
            title={narrow ? (sending ? 'thinking…' : 'send') : undefined}>
      <span className="chat-send-label">{sending ? 'thinking…' : 'send'}</span>
    </Button>
  );

  return (
    <div ref={pageRef} className={`chat-page${narrow ? ' narrow' : ''}`}>
      {/* thread rail */}
      {railOpen && (
        <div className="chat-rail">
          {narrow && (
            <div className="chat-rail-head">
              <span style={{ flex: 1 }}>chats</span>
              <IconButton name="panel-left-close" title="back to the conversation"
                          aria-label="back to the conversation" onClick={() => setRailOpen(false)}/>
            </div>
          )}
          <Button variant="primary" icon="plus" className="btn btn-primary chat-new"
                  onClick={newThread}>new chat</Button>
          <div className="chat-rail-search">
            <input type="search" value={railQuery} onChange={(e) => setRailQuery(e.target.value)}
                   placeholder="search chats…" aria-label="search chats" maxLength={200}/>
            <span className="chat-rail-search-icon"><Icon name="search" size={13}/></span>
          </div>
          {admin && (
            <div className="chat-rail-scope" role="group" aria-label="which chats">
              <button type="button" className={allChats ? '' : 'on'} aria-pressed={!allChats}
                      onClick={() => setAllChats(false)}>My chats</button>
              <button type="button" className={allChats ? 'on' : ''} aria-pressed={allChats}
                      onClick={() => setAllChats(true)}>All chats in the house</button>
            </div>
          )}
          {showArchived && !railQ.trim() && (
            <div className="chat-rail-head">
              <IconButton name="arrow-left" title="back to chats" aria-label="back to chats"
                          onClick={() => setShowArchived(false)}/>
              <span style={{ flex: 1 }}>archived</span>
            </div>
          )}
          <div className="chat-rail-list">
            {railItems.length === 0
              ? <div style={{ fontSize: 12, color: 'var(--fg-faint)', padding: 8 }}>
                  {threadsError && threadsError.deviceTokenRequired
                    ? 'paired devices only — pair this browser, or sign in, to read the chats'
                    : railQ.trim() ? (railList.error ? "couldn't search" : 'no chats match')
                    : showArchived ? 'no archived chats' : 'no chats yet'}
                </div>
              : railItems.map((t) => (
                  <ChatThreadRow key={t.id} t={t} active={t.id === threadId}
                                 onSelect={selectThread} onDelete={deleteThread}
                                 onRename={renameThread} onArchive={archiveThread}/>
                ))}
            {!showArchived && !railQ.trim() && (
              <button type="button" className="chat-rail-archived" onClick={() => setShowArchived(true)}>
                <Icon name="archive" size={13}/> archived
              </button>
            )}
          </div>
          <ChatFollowNote sharedScreen={!!sharedScreen}/>
        </div>
      )}

      {/* conversation pane */}
      {showPane && (
      <div className="chat-pane">
        <div className="chat-head">
          <IconButton name={railOpen ? 'panel-left-close' : 'panel-left-open'}
                      title={railOpen ? 'hide chats' : 'show chats'}
                      aria-label={railOpen ? 'hide chats' : 'show chats'}
                      onClick={() => setRailOpen(!railOpen)}/>
          <div className="chat-head-title">
            {(threads.find((t) => t.id === threadId) || railItems.find((t) => t.id === threadId)
              || openThread || {}).title || 'new chat'}
          </div>
          <ChatPrivacy thread={threadId != null ? openThread : null} sharedScreen={!!sharedScreen}
                       onShare={setShared}/>
          <ChatLookups.Chip info={internetInfo} thread={threads.find((t) => t.id === threadId)}
                            onToggle={setChatInternet}/>
          {modelsInfo && (
            <span className="mono chat-head-model">{modelsInfo.default_model}</span>
          )}
        </div>

        {canvas && Drafts && !wideCanvas && (
          <Drafts.Canvas draftId={canvas.id} version={canvas.version} reloadKey={canvasKey} wide={false}
                         fire={fire} canPrint={!!printing.hasPrinter} onClose={() => setCanvas(null)}
                         onPrint={draftHooks.print} onVersion={keepCanvasVersion}/>
        )}
        {!ai && <ChatAiOffNotice/>}
        <div ref={scrollRef} className="chat-thread" onScroll={onThreadScroll}
             style={canvas && Drafts && !wideCanvas ? { display: 'none' } : undefined}>
          {threadId == null && messages.length === 0 && !ai ? (
            <React.Fragment>
              <Empty glyph="sleeping" title="house commands"
                     sub="try “set a timer for 10 minutes”, “announce dinner is ready” or “play some jazz in the kitchen”"
                     action={narrow && threads.length > 0
                       ? <Button icon="panel-left-open" onClick={() => setRailOpen(true)}>
                           your chats ({threads.length})
                         </Button>
                       : null}/>
              {/* Drafts written while AI was on can still be saved and printed. */}
              {Drafts && <Drafts.List onOpen={(id) => setCanvas({ id, version: null })}/>}
            </React.Fragment>
          ) : threadId == null && messages.length === 0 ? (
            <Empty glyph="sleeping" title="ask anything"
                   sub="chats run on your own hardware — attach a document to ask about it, or an image for the vision model"
                   action={narrow && threads.length > 0
                     ? <Button icon="panel-left-open" onClick={() => setRailOpen(true)}>
                         your chats ({threads.length})
                       </Button>
                     : null}/>
          ) : messages.map((m, i) => (
            <ChatMessage key={m.id} m={m} threadId={threadId} onCopy={copyMessage} admin={admin}
                         onAnswer={i === messages.length - 1 && !sending ? (word) => send({ text: word }) : null}
                         onLookup={ai ? decideLookup : null} onHeadsUp={ai ? pickHeadsUp : null} busy={sending}
                         onRetryHeld={ai && i === messages.length - 1 ? retryHeld : null}
                         stoppedJob={m.doc && m.doc.job && carryOnAt[m.doc.job.id] === m.id
                           ? stoppedJobs.find((j) => j.id === m.doc.job.id) : null}
                         onCarryOn={ai ? carryOn : null}
                         draftHooks={draftHooks && !ai ? { ...draftHooks, revise: null } : draftHooks}
                         videoJobs={videosByMessage[m.id] || null} onStopVideo={Videos ? stopVideo : null}/>
          ))}
          {!sending && jobs.filter((j) => j.state === 'interrupted' || (j.line === 'stopped (AI is off)')).map((j) => (
            <div key={`int-${j.id}`} style={{ display: 'flex', gap: 10, maxWidth: '86%' }}>
              <span style={{ flexShrink: 0, marginTop: 3 }}><DomovoiGlyph size={14}/></span>
              <ChatDocs.JobInterrupted job={j} onCarryOn={ai ? carryOn : null}/>
            </div>
          ))}
          {!sending && liveJobs.map((j) => (
            <div key={j.id} style={{ display: 'flex', gap: 10, maxWidth: '86%' }}>
              <span style={{ flexShrink: 0, marginTop: 3 }}><DomovoiGlyph size={14}/></span>
              <ChatDocs.JobProgress job={j} onStop={async (job) => {
                const v = await ChatDocs.stopJob(job);
                setJobs((cur) => cur.map((x) => (x.id === v.id ? v : x)));
                loadMessages(threadId);
              }}/>
            </div>
          ))}
        </div>

        <ChatAdminBanner thread={threadId != null ? openThread : null}/>
        {/* composer */}
        {!(threadId != null && openThread && openThread.can_write === false) && (
        <div className="chat-composer">
          {attachments.length > 0 && (
            <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
              {attachments.map((a) => (
                <span key={a.token}
                      style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
                  <img src={chatUploadUrl(a.token)} alt={a.name}
                       style={{ width: 44, height: 44, objectFit: 'cover',
                                borderRadius: 'var(--r-sm)', border: '1px solid var(--border)' }}/>
                  <IconButton name="x" aria-label={`remove ${a.name}`} title={`remove ${a.name}`}
                              onClick={() => setAttachments((cur) => cur.filter((x) => x.token !== a.token))}/>
                </span>
              ))}
              {visionPill}
            </div>
          )}
          {(docAttachments.length > 0 || docBusy > 0) && (
            <div className="chat-doc-staged" style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'flex-start' }}>
              {docAttachments.map((d) => (
                <ChatDocs.DocChip key={d.token} doc={d}
                                  onRemove={() => setDocAttachments((cur) => cur.filter((x) => x.token !== d.token))}/>
              ))}
              {docBusy > 0 && <span className="mono" style={{ fontSize: 11, color: 'var(--fg-muted)', alignSelf: 'center' }}>reading the document…</span>}
            </div>
          )}
          {showPictureNote && (
            <ChatPictureNote model={modelsInfo.vision_model} admin={admin}
                             onClose={() => setPictureNote(false)}/>
          )}
          {videoStaged && Videos && (
            <div className="chat-doc-staged" style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
              <Videos.StagedChip item={videoStaged} onRemove={() => {
                if (videoStaged.uploading && videoStaged.abort) videoStaged.abort();
                setVideoStaged(null);
              }}/>
            </div>
          )}
          {ai && <input ref={fileRef} type="file"
                 accept={videoOffered ? `${ChatDocs.ACCEPT},${modelsInfo.video.accept}` : ChatDocs.ACCEPT} multiple hidden
                 onChange={(e) => { attach(e.target.files); e.target.value = ''; }}/>}
          {narrow ? (
            <div className="chat-composer-row">{ai && clip}{textarea}{sendButton}</div>
          ) : (
            <React.Fragment>
              {textarea}
              <div className="chat-composer-row">
                {ai && clip}
                <div style={{ flex: 1 }}/>
                {sendButton}
              </div>
            </React.Fragment>
          )}
        </div>
        )}
      </div>
      )}
      {canvas && Drafts && wideCanvas && (
        <Drafts.Canvas draftId={canvas.id} version={canvas.version} reloadKey={canvasKey} wide
                       fire={fire} canPrint={!!printing.hasPrinter} onClose={() => setCanvas(null)}
                       onPrint={draftHooks.print} onVersion={keepCanvasVersion}/>
      )}
      {printDraft && typeof PrintDialog === 'function' && (
        <PrintDialog name={printDraft.title} fire={fire}
                     target={printDraft.attachment ? {} : { version: printDraft.version }}
                     previewPath={printDraft.attachment
                       ? `/api/chat/attachments/${printDraft.attachment.token}/print/preview`
                       : `/api/chat/drafts/${printDraft.id}/print/preview`}
                     submitPath={printDraft.attachment
                       ? `/api/chat/attachments/${printDraft.attachment.token}/print/jobs`
                       : `/api/chat/drafts/${printDraft.id}/print/jobs`}
                     onClose={() => setPrintDraft(null)}/>
      )}
      {toastNode}
    </div>
  );
};

window.ChatPage = ChatPage;
