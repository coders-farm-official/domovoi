/* Claim approval (1.5.0, design-notes CLAIM-APPROVAL.md): the dashboard's
 * half.
 *
 *  - ClaimAsk: this browser's own request (ask, poll every 3 s, cancel),
 *    for "be Sam's too" (kind claim), "Someone new" (kind new_person) and
 *    "confirm this browser's key" (kind device_key). Module state, so it
 *    survives moving between pages.
 *  - ClaimOffer / ClaimAskStatus: "Ask Sam's devices" after the
 *    claimed_elsewhere refusal, the waiting line with cancel, the outcome.
 *  - ClaimApprovalHost (mounted once, in the shell): the approval cards on
 *    any page, for a browser that is that person's or an admin; the "ask
 *    to confirm this browser" notice when its device key needs a yes, what
 *    happens next and the code while it waits (taken up again after a
 *    reload); the warning that someone ELSE asked for this browser's key; and
 *    the blocking reload when another tab of this browser stops being
 *    someone's.
 *  - WhoIsUsingCard (Home): "Who's using this browser?" on a paired
 *    browser that is nobody's.
 *  - PersonDevicesSection (People → the person): how each device was
 *    linked, "linked by approval from <device> on <date>".
 *  - ClaimAdminCard / DeviceMovesCard (Settings → Phones & browsers).
 *
 * Realtime events carry ids only; every name is read with a proven GET. */

const CLAIM_POLL_MS = 3000;
/* A "Someone new" ask can wait days for an admin (owner, 2026-12-02): the
 * poll slows down after the first minutes. A claim_request_answered event
 * still reads it at once. */
const claimPollDelay = (startedAt) => {
  const waited = Date.now() - (startedAt || Date.now());
  if (waited < 2 * 60 * 1000) return CLAIM_POLL_MS;
  if (waited < 30 * 60 * 1000) return 30 * 1000;
  return 60 * 1000;
};
/* The "someone is waiting" line re-reads on every claim_request event (the
 * hourly sweep sends one when an ask runs out); this is only a backstop. */
const CLAIM_WAITING_REREAD_MS = 10 * 60 * 1000;
const WHO_SNOOZE_MS = 7 * 24 * 3600 * 1000;

/* "phone" or "browser" for an asker kind (the server's kind label). */
const claimNoun = (kind) => (String(kind || '').toLowerCase() === 'browser' ? 'browser' : 'phone');
const claimDate = (iso) => {
  try { return new Date(iso).toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' }); }
  catch { return String(iso || ''); }
};
const claimDeviceId = () => { try { return DeviceIdentity.id(); } catch { return null; } };
const claimIsAdmin = () => { try { return !!(Auth.isLoggedIn && Auth.isLoggedIn()); } catch { return false; } };

/* When an ask runs out, by this browser's clock: from the seconds the house
 * says are left, so a wrong clock here doesn't matter. */
const claimDeadline = (r) => {
  if (r && typeof r.deadline === 'number') return r.deadline;
  if (r && typeof r.expires_in === 'number') return Date.now() + r.expires_in * 1000;
  return Date.parse((r && r.expires_at) || '') || null;
};
const claimTimeLeft = (deadline, now) => {
  if (!deadline) return '';
  const left = deadline - now;
  return left > 60000 ? `about ${Math.ceil(left / 60000)} min left` : 'under a minute left';
};
const claimSentence = (s) => (s ? s.charAt(0).toUpperCase() + s.slice(1) : s);
/* No answer at all, a server fault or "wait a bit": the request is still
 * where it was, and the card stays. */
const claimTransient = (e) => {
  const status = e && e.status;
  return !status || status === 429 || (status >= 500 && status !== 501);
};
/* Why an answer or an ask didn't go through. No answer and a server fault
 * carry only the browser's words ("Failed to fetch", "500 …"). */
const claimFailText = (e) => {
  if (!(e && e.status)) return 'The house didn’t answer. Try again.';
  if (e.status >= 500 && e.status !== 501) return 'The house had a problem. Try again.';
  return claimSentence(apiErrorText(e));
};
/* How long a key ask of this browser counts as still on its way (another
 * tab reads this; the tab that asks clears it when the answer comes). */
const CLAIM_ASKING_FRESH_MS = 20 * 1000;
const CLAIM_ASKING_KEY = 'domovoi-key-asking';

/* ---- this browser's own request --------------------------------------- */

const ClaimAsk = (() => {
  let state = null;   // { id, kind, personId, personName, name, status, matchCode, deadline }
  let asking = 0;     // key asks of this tab whose answer hasn't come yet
  const listeners = new Set();
  let timer = null;
  const set = (next) => { state = next; listeners.forEach((fn) => { try { fn(state); } catch {} }); };
  const path = (rid) => `/api/devices/${encodeURIComponent(claimDeviceId() || '')}/claim-requests${rid ? `/${rid}` : ''}`;
  const stop = () => { if (timer) clearTimeout(timer); timer = null; };
  const schedule = () => {
    stop();
    if (state && state.status === 'pending') timer = setTimeout(poll, claimPollDelay(state.startedAt));
  };
  const apply = (r) => {
    if (!r || !state || r.id !== state.id) return;
    // The collecting read hands the device row (with its claim key, once):
    // stored like the answer to "this is me".
    if (r.device) {
      const was = (() => { try { return DeviceIdentity.owner(); } catch { return null; } })();
      try { DeviceIdentity.remember(r.device); } catch {}
      // It was someone else's: their things go, and admin, with a reload.
      if (r.device.refresh === 'full' && was) { claimBlockingReload(was.name); }
    }
    if (r.status === 'approved' && state.kind === 'device_key') {
      try { DeviceIdentity.refresh(); } catch {}
    }
    set({ ...state, status: r.status, matchCode: r.match_code || state.matchCode });
    if (r.status !== 'pending') stop();
  };
  /* A key ask still waiting whose key this browser no longer presents: the
   * house won't let it read the ask again, and a yes to it couldn't reach
   * this browser. The polling stops, the page says to wait, and when the ask
   * runs out the "lost" notice is back. */
  const hold = (rid) => {
    if (!state || state.id !== rid || state.status !== 'pending') return;
    stop();
    set({ ...state, noKey: true });
    timer = setTimeout(() => { if (state && state.id === rid) clear(); },
                       state.deadline ? Math.max(0, state.deadline - Date.now()) : 5 * 60 * 1000);
  };
  const poll = async () => {
    if (!state || state.status !== 'pending') { stop(); return; }
    try { apply(await apiGet(path(state.id), { quiet: true })); }
    catch (e) {
      if (e && e.status === 404) {
        // Not run out yet, so it is the key that is gone, not the ask.
        if (state.kind === 'device_key' && state.deadline > Date.now()) { hold(state.id); return; }
        set({ ...state, status: 'expired' });
        stop();
        return;
      }
    }
    schedule();
  };
  const markAsking = (on) => {
    asking = Math.max(0, asking + (on ? 1 : -1));
    try {
      if (on) localStorage.setItem(_claimHouseKey(CLAIM_ASKING_KEY), String(Date.now()));
      else localStorage.removeItem(_claimHouseKey(CLAIM_ASKING_KEY));
    } catch { /* no storage here: this tab still knows */ }
  };
  const onItsWay = () => {
    if (asking > 0) return true;
    try {
      return Date.now() - Number(localStorage.getItem(_claimHouseKey(CLAIM_ASKING_KEY)) || 0) < CLAIM_ASKING_FRESH_MS;
    } catch { return false; }
  };
  /* Whether request `rid` is this browser's OWN. The house tells every page
   * of a key ask before the asker has its answer, so: wait for an ask of
   * ours that is on its way, then ask the house, which answers only the
   * browser holding that ask's key. */
  const isOwn = async (rid) => {
    for (let i = 0; i < 80 && onItsWay(); i += 1) await new Promise((r) => setTimeout(r, 250));
    if (state && state.id === rid) return true;
    try { await apiGet(path(rid), { quiet: true }); return true; } catch { return false; }
  };
  const ask = async ({ kind = 'claim', personId = null, personName = '', name = null }) => {
    const body = kind === 'claim' ? { person_id: personId }
      : kind === 'new_person' ? { kind, name } : { kind };
    if (kind === 'device_key') markAsking(true);
    try {
      const r = await apiFetch(path(), { method: 'POST', body: JSON.stringify(body), noPrompt: true });
      set({ id: r.id, kind, personId: r.person_id, personName: personName || '', name: r.proposed_name || name,
            status: 'pending', matchCode: r.match_code, startedAt: Date.parse(r.created_at || '') || Date.now(),
            deadline: claimDeadline(r) });
      if (r.status === 'pending') schedule();
      else apply(r);
      return r;
    } finally {
      if (kind === 'device_key') markAsking(false);
    }
  };
  // A key ask still waiting from before a reload (or made in another tab):
  // the registration names it to the browser that holds its key.
  const restore = (req, personName, personId = null) => {
    if (!req || req.status !== 'pending') return;
    if (state && (state.status === 'pending' || state.id === req.id)) return;
    set({ id: req.id, kind: 'device_key', personId, personName: personName || '', name: null,
          status: 'pending', matchCode: req.match_code, startedAt: Date.now(), deadline: claimDeadline(req) });
    schedule();
  };
  // This browser's own open ask from before a reload (a "Someone new" ask
  // waits days): taken up again, and read at once (a yes meanwhile is
  // collected by that read).
  const resume = async () => {
    if (state) return;
    let rows = [];
    try { rows = await apiGet(path(), { quiet: true }); } catch { return; }
    const r = Array.isArray(rows) ? rows[0] : null;
    if (!r || state) return;
    set({ id: r.id, kind: r.kind, personId: r.person_id, personName: '', name: r.proposed_name,
          status: 'pending', matchCode: r.match_code, startedAt: Date.parse(r.created_at || '') || Date.now() });
    poll();
  };
  const cancel = async () => {
    const s = state;
    if (s && s.status === 'pending') {
      dismissError();
      try { await apiFetch(path(s.id), { method: 'DELETE', noPrompt: true }); }
      catch (e) {
        // 404 and 409 mean there is nothing left to cancel. Anything else:
        // it is still waiting there, so say so and keep the card.
        if (!(e && (e.status === 404 || e.status === 409))) {
          if (state && state.id === s.id) set({ ...state, error: claimFailText(e) });
          return;
        }
      }
    }
    if (state && s && state.id !== s.id) return;
    stop();
    set(null);
    // So the registration stops naming the cancelled ask as waiting.
    if (s && s.status === 'pending' && s.kind === 'device_key') { try { DeviceIdentity.refresh(); } catch {} }
  };
  const clear = () => { stop(); set(null); };
  // A new press: the last one's failure is no longer news.
  const dismissError = () => { if (state && state.error) set({ ...state, error: null }); };
  // A realtime "claim_request_answered" for this device: read it now.
  const nudge = (requestId) => {
    if (!state || state.id !== requestId) return;
    // Answered, and this browser can't read how: it is over all the same.
    if (state.noKey) clear(); else poll();
  };
  return { get: () => state, subscribe: (fn) => { listeners.add(fn); return () => listeners.delete(fn); },
           ask, cancel, clear, dismissError, nudge, resume, restore, isOwn };
})();

const useClaimAsk = () => {
  const [s, setS] = React.useState(ClaimAsk.get());
  React.useEffect(() => ClaimAsk.subscribe(setS), []);
  return s;
};

/* Try "this is me" for `person`; a person another device has comes back
 * as an offer (ask their devices, or an admin) instead of the sign-in. */
const claimTry = async (person) => {
  try {
    await DeviceIdentity.setPerson(person.id, { noPrompt: true });
    return { ok: true };
  } catch (e) {
    const b = e && e.detail;
    if (e && e.status === 403 && b && b.code === 'claimed_elsewhere') {
      return { offer: { person, available: !!(b.approval && b.approval.available) } };
    }
    throw e;
  }
};

/* Owner decision 2026-11-30: a change of whose this browser is (not its
 * first claim) ends an admin sign-in on it. The server already revoked the
 * session the unclaim presented and dropped its cookie; this drops the
 * tab's token and the reload window too (Auth.logout: a session already
 * gone answers 401, which counts as signed out). A tab holding only the
 * cookie has nothing more to drop. */
const claimEndAdmin = async () => {
  try { if (typeof Auth !== 'undefined' && Auth.token) await Auth.logout(); } catch { /* reloading anyway */ }
};

/* What this browser keeps on its own that belongs to the person it was
 * (owner decision 2026-11-30, the list in CLAIM-APPROVAL.md §11): the
 * player's "listening as" pick, its recently played list, the drafts it
 * marked seen, and the "Who's using this?" "Not now" (so the card asks the
 * next person). The claim key and the remembered owner go with the
 * registration's answer (data.js). Device and household settings, the
 * unsent listens (already filed under the person who played them), the
 * offline audio and co-edited documents' offline copies stay. */
const _claimHouseKey = (name) => (typeof House !== 'undefined' ? House.key(name) : name);
const claimClearPersonLocal = () => {
  try {
    const drop = [];
    for (let i = 0; i < localStorage.length; i += 1) {
      const k = localStorage.key(i);
      if (k && (k === _claimHouseKey('domovoi-listener-person') || k === _claimHouseKey('domovoi-player-recent')
                || k.startsWith('domovoi.draftSeen.') || k.includes('domovoi-who-snooze'))) drop.push(k);
    }
    drop.forEach((k) => { try { localStorage.removeItem(k); } catch {} });
  } catch { /* no storage here */ }
};

/* The page never reloads into whatever answers: the house is asked first
 * (House, auth.js), and again until it is this one. */
const claimReload = async () => {
  if (typeof House !== 'undefined' && !(await House.check(true))) { setTimeout(claimReload, 2000); return; }
  // The page ran on meanwhile and may have written some of it back.
  claimClearPersonLocal();
  try { window.location.reload(); } catch { /* no window.location */ }
};

/* The full-screen "Clearing Sam's things from this browser…" while the
 * page signs out of admin, forgets the person's local things and reloads
 * (owner decisions: every owner change away from a person hides that
 * person's things and ends admin on the device). */
const claimBlockingReload = async (name) => {
  try {
    const el = document.createElement('div');
    el.setAttribute('role', 'alert');
    el.style.cssText = 'position:fixed;inset:0;z-index:200;display:flex;align-items:center;justify-content:center;'
      + 'background:var(--canvas);color:var(--fg);font-size:15px;padding:24px;text-align:center';
    el.textContent = name ? `Clearing ${name}’s things from this browser…` : 'Clearing personal things from this browser…';
    document.body.appendChild(el);
  } catch { /* no DOM here (a test harness) */ }
  await claimEndAdmin();
  claimClearPersonLocal();
  try { setTimeout(claimReload, 250); } catch { /* no timers */ }
};

/* "Ask Sam's devices" / "sign in as admin" after the claimed_elsewhere refusal. */
const ClaimOffer = ({ offer, onDone, fire }) => {
  const [busy, setBusy] = React.useState(false);
  if (!offer) return null;
  const { person, available } = offer;
  const ask = async () => {
    setBusy(true);
    try { await ClaimAsk.ask({ kind: 'claim', personId: person.id, personName: person.name }); onDone && onDone(); }
    catch (e) { fire && fire(apiErrorText(e), 'err'); }
    finally { setBusy(false); }
  };
  const admin = async () => {
    setBusy(true);
    try {
      const ok = Auth.ensureLoggedIn ? await Auth.ensureLoggedIn() : false;
      if (ok) {
        const was = (() => { try { return DeviceIdentity.owner(); } catch { return null; } })();
        const row = await DeviceIdentity.setPerson(person.id);
        if (row && row.refresh === 'full' && was) { claimBlockingReload(was.name); return; }
        onDone && onDone();
        fire && fire(`this browser is ${person.name}’s now`);
      }
    } catch (e) { fire && fire(apiErrorText(e), 'err'); }
    finally { setBusy(false); }
  };
  return (
    <div className="claim-offer" style={{ marginTop: 8, display: 'flex', flexDirection: 'column', gap: 8 }}>
      <div style={{ fontSize: 13, color: 'var(--fg)', lineHeight: 1.5 }}>
        {claimIsAdmin()
          ? `${person.name} is already someone’s phone or browser here. You’re signed in as admin, so you can add this one yourself.`
          : available
          ? `${person.name} is already someone’s phone or browser here. One of ${person.name}’s devices can say yes to this one, or an admin can.`
          : `${person.name} is already someone’s phone or browser here. An admin can add this one too.`}
      </div>
      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
        {available && (
          <Button variant="primary" icon="send" disabled={busy} onClick={ask}>{`ask ${person.name}’s devices`}</Button>
        )}
        <Button icon="log-in" disabled={busy} onClick={admin}>{claimIsAdmin() ? 'add this one' : 'sign in as admin'}</Button>
      </div>
    </div>
  );
};

/* The waiting line and the outcome of this browser's own request. */
const ClaimAskStatus = ({ noun = 'browser' }) => {
  const s = useClaimAsk();
  if (!s) return null;
  const who = s.personName || 'that person';
  // A signed-in admin is never told to ask one. A browser shows no card for
  // its own ask, so each line says where the admin's yes is.
  const isAdmin = claimIsAdmin();
  const orAdmin = isAdmin ? '' : ', or ask an admin';
  // A lost key is replaced by an admin alone: no device of theirs is named.
  const lost = (() => { try { return DeviceIdentity.keyPending().reason === 'lost'; } catch { return false; } })();
  const theirs = s.personId && !(s.kind === 'device_key' && lost);
  let line;
  if (s.status === 'pending' && s.noKey) {
    line = 'This browser no longer has the key it asked with. Wait a few minutes, then ask again.';
  } else if (s.status === 'pending' && isAdmin) {
    line = s.kind === 'device_key'
      ? 'Waiting for a yes. You’re signed in as admin: say it under Settings → Phones & browsers.'
      : `Waiting for a yes. You’re signed in as admin: press cancel, then ${s.kind === 'new_person' ? 'add your name' : 'pick the name'} again.`;
  } else if (s.status === 'pending') {
    line = s.kind === 'new_person' ? `Welcome, ${s.name}! Waiting for an admin to say yes.`
      : s.kind === 'device_key' ? (theirs ? `Waiting for one of ${who}’s devices or an admin to say yes…`
                                             : 'Waiting for an admin to say yes…')
      : `Waiting for one of ${who}’s devices to say yes…`;
  } else if (s.status === 'approved') {
    line = s.kind === 'device_key' ? `Confirmed: this ${noun}’s private chats are back.`
      : `This ${noun} is ${s.kind === 'new_person' ? s.name : who}’s now.`;
  } else if (s.status === 'denied') {
    line = s.kind === 'new_person' || !theirs ? 'An admin said no.' : `${who}’s device said no.`;
  } else if (s.status === 'cancelled') {
    line = 'Cancelled.';
  } else if (s.status === 'closed') {
    line = `Closed: the code was typed wrong five times on the other device. Ask again${orAdmin}.`;
  } else {
    line = `No answer. Try again${orAdmin}.`;
  }
  return (
    <div className="claim-ask-status" role="status"
         style={{ marginTop: 8, display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
      {s.status === 'pending' && <StatusDot tone="brand" live/>}
      <span style={{ fontSize: 13, color: 'var(--fg)', flex: '1 1 220px' }}>
        {s.status === 'pending' && s.error ? `${line} ${s.error}` : line}
      </span>
      {s.status === 'pending' && !s.noKey && s.matchCode && (
        <span className="mono" style={{ fontSize: 12, color: 'var(--fg-muted)' }}>{`code ${s.matchCode}`}</span>
      )}
      {s.status !== 'pending' ? <Button onClick={() => ClaimAsk.clear()}>ok</Button>
        : !s.noKey && <Button icon="x" onClick={() => ClaimAsk.cancel()}>cancel</Button>}
    </div>
  );
};

/* The typed code for a yes to any device-key ask, a first key or a
   replacement (null: cancelled). The card never shows it. */
const claimAskCode = async (q) => {
  try {
    const v = await askPrompt(`Type the 4-digit code ${q.asker_name} shows`, {
      title: 'Type the code', confirmLabel: 'Say yes',
    });
    return v == null ? null : String(v).trim();
  } catch { return null; }
};

/* ---- the cards on every page ------------------------------------------ */

const ClaimApprovalHost = () => {
  const [mine, setMine] = React.useState([]);     // requests for this browser's person
  const [admin, setAdmin] = React.useState([]);   // every waiting request, for an admin
  const [waiting, setWaiting] = React.useState(null);   // {n, latest}: asks for an admin, when not one
  const [waitingSeen, setWaitingSeen] = React.useState('');   // the latest_at "not now" was said to
  const [gone, setGone] = React.useState(() => new Set());
  const [busy, setBusy] = React.useState(null);
  const [cardErrors, setCardErrors] = React.useState({});   // why a press didn't go through, by request id
  const [closedNote, setClosedNote] = React.useState('');   // why a card went when its answer was refused
  const [keyPending, setKeyPending] = React.useState(() => { try { return DeviceIdentity.keyPending(); } catch { return null; } });
  const [keyDismissed, setKeyDismissed] = React.useState(false);
  const [keyError, setKeyError] = React.useState('');     // why the last "ask" was refused
  const asking = React.useRef(false);                     // an "ask" is on its way
  const approving = React.useRef(false);                  // a "yes, this is me" is on its way
  const [selfError, setSelfError] = React.useState(null); // {id, text}: why it was refused
  const [hiddenAsk, setHiddenAsk] = React.useState(null); // the waiting notice put away, by id
  const [, setTick] = React.useState(0);                  // the time left, counted down
  const ask = useClaimAsk();

  const refresh = React.useCallback(async () => {
    const owner = (() => { try { return DeviceIdentity.owner(); } catch { return null; } })();
    if (owner && owner.id) {
      try {
        const r = await apiGet(`/api/people/${owner.id}/claim-requests`, { quiet: true });
        setMine((Array.isArray(r) ? r : []).map((q) => ({ ...q, person_name: owner.name })));
      } catch { setMine([]); }
    } else setMine([]);
    if (claimIsAdmin()) {
      setWaiting(null);
      try {
        const r = await apiGet('/api/admin/claim-requests', { quiet: true });
        setAdmin((r && Array.isArray(r.requests)) ? r.requests : []);
      } catch { setAdmin([]); }
    } else {
      setAdmin([]);
      // Not signed in as admin (or the sign-in lapsed): only how many wait
      // for an admin, never who (owner, 2026-12-02).
      try {
        const r = await apiGet('/api/claim-requests/waiting', { quiet: true });
        setWaiting(r && r.admin_waiting > 0 ? { n: r.admin_waiting, latest: r.latest_at || '' } : null);
      } catch { setWaiting(null); }
    }
  }, []);
  // A request runs out with no event on this socket: re-read now and then
  // while some wait, so the line goes when they do.
  React.useEffect(() => {
    if (!waiting) return undefined;
    const t = setInterval(() => refresh(), CLAIM_WAITING_REREAD_MS);
    return () => clearInterval(t);
  }, [waiting, refresh]);

  React.useEffect(() => { refresh(); }, [refresh]);
  React.useEffect(() => {
    try {
      if (DeviceIdentity.canRegister && DeviceIdentity.canRegister()) {
        Promise.resolve(DeviceIdentity.register()).then((row) => { if (row) ClaimAsk.resume(); }).catch(() => {});
      }
    } catch { /* no identity here */ }
  }, []);
  React.useEffect(() => {
    let offOwner = null;
    let offKey = null;
    let offAuth = null;
    try {
      offOwner = DeviceIdentity.subscribeOwner(() => {
        // An admin's "this is me" can give this browser its key too: ask
        // again, so a "lost its key" notice doesn't outlive it.
        if (DeviceIdentity.keyPending && DeviceIdentity.keyPending()) DeviceIdentity.refresh();
        refresh();
      });
    } catch {}
    try {
      offKey = DeviceIdentity.subscribeKeyPending((p) => { setKeyPending(p); setKeyDismissed(false); setKeyError(''); });
    } catch {}
    try { offAuth = Auth.subscribe(() => refresh()); } catch {}
    return () => { if (offOwner) offOwner(); if (offKey) offKey(); if (offAuth) offAuth(); };
  }, [refresh]);

  // Take up a waiting key ask after a reload: the line and the code again.
  const waitingReq = (keyPending && keyPending.request) || null;
  React.useEffect(() => {
    if (waitingReq) ClaimAsk.restore(waitingReq, keyPending.person_name || '', keyPending.person_id);
  }, [waitingReq && waitingReq.id, waitingReq && waitingReq.status]);
  // The house has no key question left for this browser (a sign-in gave it
  // one, say): a held ask has nothing more to wait for.
  const held = !!(ask && ask.noKey);
  React.useEffect(() => { if (held && !keyPending) ClaimAsk.clear(); }, [held, keyPending]);
  const counting = !!(ask && ask.kind === 'device_key' && ask.status === 'pending');
  React.useEffect(() => {
    if (!counting) return undefined;
    const t = setInterval(() => setTick((n) => n + 1), 5000);
    return () => clearInterval(t);
  }, [counting]);

  useStateEvents(['claim_request', 'claim_request_answered', 'device_owner_changed',
                  'device_key_replace_requested'], async (ev) => {
    if (ev.type === 'device_key_replace_requested') {
      // Someone asked, under this browser's id, for a new key. Never this
      // browser's own ask, whichever tab made it.
      if (ev.device_id !== claimDeviceId()) return;
      if (await ClaimAsk.isOwn(ev.request_id)) return;
      setReplaceAsks((xs) => (xs.includes(ev.request_id) ? xs : [...xs, ev.request_id]));
      return;
    }
    if (ev.type === 'claim_request_answered' && ev.device_id === claimDeviceId()) {
      ClaimAsk.nudge(ev.request_id);
      setReplaceAsks((xs) => xs.filter((x) => x !== ev.request_id));
    }
    if (ev.type === 'device_owner_changed') {
      if (ev.device_id !== claimDeviceId()) return;
      // {device_id, owner_person_id}: a frame matching what this tab holds
      // is its own change (the claimer's first "this is me"): ignored.
      const before = (() => { try { return DeviceIdentity.owner(); } catch { return null; } })();
      const beforeId = before ? Number(before.id) : null;
      const nextId = ev.owner_person_id == null ? null : Number(ev.owner_person_id);
      if (nextId === beforeId) return;
      if (beforeId != null) {
        // Another tab said "this is not me", or an admin re-linked it: the
        // former owner's things go, and admin with them, with a reload.
        claimBlockingReload(before.name);
        return;
      }
      try { await DeviceIdentity.refresh(); } catch { /* the next register catches up */ }
      return;
    }
    refresh();
  });

  const answer = async (q, yes) => {
    setBusy(q.id);
    setCardErrors((m) => ({ ...m, [q.id]: null }));
    const body = { answer: yes ? 'yes' : 'no' };
    try {
      if (yes && q.kind === 'device_key') {
        // A device key: the code is typed from the asking device, never
        // read off this card (a replacement also signs a device out).
        const code = await claimAskCode(q);
        if (code == null) { setBusy(null); return; }
        body.code = code;
      }
      await apiFetch(`/api/claim-requests/${encodeURIComponent(q.id)}/answer`,
                     { method: 'POST', body: JSON.stringify(body) });
    } catch (e) {
      const code = e && e.detail && e.detail.code;
      // A wrong code, a name just taken, no answer or a server fault: the
      // request still waits, so the card stays and says why. No re-read
      // here: with the house unreachable it would empty the list.
      if (code === 'claim_code_mismatch' || code === 'person_exists' || claimTransient(e)
          || (e && e.authCancelled)) {
        // A sign-in the person closed needs no words.
        if (!(e && e.authCancelled)) setCardErrors((m) => ({ ...m, [q.id]: claimFailText(e) }));
        setBusy(null);
        return;
      }
      // Answered elsewhere or run out: the card goes, silently for a "no".
      // After a typed code (the fifth wrong one closes it) it says why, and
      // so does any other refusal.
      if (e.status !== 404 && (code !== 'claim_request_closed' || body.code !== undefined)) {
        setClosedNote(claimFailText(e));
      }
    }
    setGone((g) => new Set([...g, q.id]));
    setBusy(null);
    refresh();
  };
  // "Someone asked to replace this browser's key": the key holder may say no.
  const [replaceAsks, setReplaceAsks] = React.useState([]);
  const [replaceErrors, setReplaceErrors] = React.useState({});   // by request id
  const dropReplace = (rid) => setReplaceAsks((xs) => xs.filter((x) => x !== rid));
  const refuseReplace = async (rid) => {
    // Checked again at the press: "no" is never sent about our own ask.
    if (await ClaimAsk.isOwn(rid)) { dropReplace(rid); return; }
    try {
      await apiFetch(`/api/claim-requests/${encodeURIComponent(rid)}/answer`,
                     { method: 'POST', body: JSON.stringify({ answer: 'no' }), noPrompt: true });
    } catch (e) {
      // Answered or ran out: it goes. Anything else is said, and it stays.
      const code = e && e.detail && e.detail.code;
      if (!(code === 'claim_request_closed' || (e && e.status === 404))) {
        setReplaceErrors((m) => ({ ...m, [rid]: claimFailText(e) }));
        return;
      }
    }
    dropReplace(rid);
  };

  const byId = new Map();
  [...mine, ...admin].forEach((q) => { if (!byId.has(q.id)) byId.set(q.id, q); });
  const now = Date.now();
  const cards = [...byId.values()].filter((q) => !gone.has(q.id) && Date.parse(q.expires_at) > now
                                                  && q.asker_device_id !== claimDeviceId());
  const cardText = (q) => {
    const noun = claimNoun(q.asker_kind);
    const art = noun === 'phone' ? 'A phone' : 'A browser';
    const who = q.person_name || 'someone';
    if (q.kind === 'new_person') return `A new ${noun} says it belongs to someone new: ${q.proposed_name}. Add them?`;
    if (q.kind === 'device_key' && q.replaces_key) {
      return `${q.asker_name} (${q.asker_kind}) asks for a new key${q.person_id ? ` as ${who}’s` : ''}. `
        + `Yes signs out the device called ${q.asker_name} that uses this key now.`;
    }
    if (q.kind === 'device_key') {
      return q.person_id
        ? `${q.asker_name} (${q.asker_kind}) asks to be confirmed as ${who}’s. Is it yours?`
        : `${q.asker_name} (${q.asker_kind}) asks for its key back (it has earlier chats). Confirm it?`;
    }
    return `${art} wants to be ${who}’s too: ${q.asker_name} (${q.asker_kind}). Is it yours?`;
  };

  const kp = keyPending;
  const showKey = kp && !keyDismissed && !(ask && ask.kind === 'device_key');
  const keyWho = kp && kp.person_name;
  const isAdmin = claimIsAdmin();
  const lost = !!(kp && kp.reason === 'lost');
  const theirs = !!(kp && (kp.via || []).includes('approval') && keyWho);
  const askForKey = async () => {
    // A double press would go out without the first one's cookie, and be
    // refused as somebody else's ask.
    if (asking.current) return;
    asking.current = true;
    setKeyError('');
    try { await ClaimAsk.ask({ kind: 'device_key', personName: keyWho || '' }); }
    catch (e) {
      setKeyError(claimFailText(e));
      // It has its key after all: the registration says so.
      if (e && e.detail && e.detail.code === 'claim_not_needed') { try { DeviceIdentity.refresh(); } catch {} }
    } finally { asking.current = false; }
  };
  const keyNext = isAdmin
    ? 'You’re signed in as admin: press ask, then “yes, this is me”. No code needed.'
    : `Press ask. ${theirs ? `One of ${keyWho}’s devices or an admin` : 'An admin'} then has 5 minutes to say yes `
      + 'and type the 4-digit code this browser shows.';
  const keyAsk = ask && ask.kind === 'device_key' ? ask : null;
  const keyWaiting = !!keyAsk && keyAsk.status === 'pending';
  const waitText = () => {
    const left = claimTimeLeft(keyAsk.deadline, Date.now());
    // Without the key, no code: a yes typed with it would reach nobody.
    const head = noKey ? 'This browser no longer has the key it asked with'
      : `Waiting for a yes · code ${keyAsk.matchCode || '…'}`;
    return `${head}${left ? ` · ${left}` : ''}`;
  };
  // A signed-in admin's own yes, on the browser that asked: no code. The
  // house checks both (claim_requests.py), not this page.
  const approveSelf = async () => {
    if (approving.current) return;
    approving.current = true;
    const id = keyAsk.id;
    setSelfError(null);
    ClaimAsk.dismissError();
    try {
      await apiFetch(`/api/claim-requests/${encodeURIComponent(id)}/answer`,
                     { method: 'POST', body: JSON.stringify({ answer: 'yes' }) });
    } catch (e) { setSelfError({ id, text: claimFailText(e) }); }
    finally { approving.current = false; }
    // Read again either way: without the key the ask is held, not "no answer".
    // Already held (a poll got there during the press): a nudge would clear it.
    if (!(ClaimAsk.get() || {}).noKey) ClaimAsk.nudge(id);
  };
  const noKey = !!(keyAsk && keyAsk.noKey);
  const waitDetail = () => (noKey ? 'Wait for this to run out, then press ask again.'
    : keyAsk.error ? keyAsk.error
    : selfError && selfError.id === keyAsk.id ? selfError.text
    : isAdmin ? 'You’re signed in as admin here, so no code is needed. Another admin can type this code instead.'
    : theirs ? `One of ${keyWho}’s devices or an admin says yes and types this code.`
    : 'An admin says yes and types this code, under Settings → Household → Phones & browsers.');
  const outcome = !keyAsk ? '' : keyAsk.status === 'approved' ? 'Confirmed: this browser’s private chats are back.'
    : keyAsk.status === 'denied' ? 'The answer was no.'
    : keyAsk.status === 'cancelled' ? 'Cancelled.'
    : keyAsk.status === 'closed'
      ? `Closed: the code was typed wrong five times. Ask again${isAdmin ? '' : ', or ask an admin'}.`
      : `No answer in time. Try again${isAdmin ? '' : ', or ask an admin'}.`;
  return (
    <>
      {cards.map((q) => {
        const adminOnly = q.admin_only && !claimIsAdmin();
        // A yes from a confirmed browser of theirs also shows their chats there.
        const me = (() => { try { return DeviceIdentity.owner(); } catch { return null; } })();
        const showsChats = q.kind === 'claim' && me && me.chatsFollow && Number(me.id) === Number(q.person_id);
        const detail = cardErrors[q.id] ? cardErrors[q.id] : q.kind === 'device_key'
          ? (adminOnly ? 'Only an admin (signed in) can replace a device’s key. Say no if it isn’t you.'
                       : 'To say yes, type the 4-digit code the asking device shows.')
          : [showsChats ? 'Saying yes lets it see and write in the new chats you type while signed in.' : null,
             // An admin's yes does it only while none of theirs shows their chats.
             !showsChats && q.kind === 'claim' && claimIsAdmin()
               ? 'If none of their phones or browsers shows their chats yet, saying yes lets this one see and '
                 + 'write in the new chats they type while signed in.'
               : null,
             q.match_code ? `It should show the code ${q.match_code}.` : null]
              .filter(Boolean).join(' ') || null;
        const yes = { label: q.kind === 'new_person' ? 'yes, add them' : 'yes', onClick: () => { if (busy !== q.id) answer(q, true); } };
        const no = { label: 'no', onClick: () => { if (busy !== q.id) answer(q, false); } };
        return <ToastNotice key={q.id} text={cardText(q)} detail={detail} actions={adminOnly ? [no] : [yes, no]}/>;
      })}
      {closedNote && (
        <ToastNotice key="claim-closed" tone="warn" text={closedNote}
                     actions={[{ label: 'ok', onClick: () => setClosedNote('') }]}/>
      )}
      {waiting && waiting.latest !== waitingSeen && !claimIsAdmin() && (
        <ToastNotice key="claim-waiting"
                     text={waiting.n === 1 ? 'Someone is waiting for an admin to say yes.'
                                           : `${waiting.n} asks are waiting for an admin to say yes.`}
                     detail="Sign in as admin to see who."
                     onDismiss={() => setWaitingSeen(waiting.latest)}
                     actions={[{ label: 'sign in', onClick: async () => {
                       try { if (Auth.ensureLoggedIn) await Auth.ensureLoggedIn(); } catch { /* still not signed in */ }
                       refresh();
                     } }]}/>
      )}
      {replaceAsks.filter((rid) => !(ask && ask.id === rid)).map((rid) => {
        // A browser without its key can't refuse: only an admin can, so no
        // "no" button is offered that couldn't work.
        const canRefuse = isAdmin || !lost;
        const dismiss = { label: 'dismiss', onClick: () => dropReplace(rid) };
        return (
          <ToastNotice key={`replace-${rid}`} tone="warn"
                       text="Someone else asked for a new key for this browser."
                       detail={replaceErrors[rid] || (!canRefuse ? 'If that wasn’t you, ask an admin to say no.'
                         : lost ? 'If that wasn’t you, say no: a yes would hand this browser’s chats to whoever asked.'
                         : 'If that wasn’t you, say no: a yes would sign this browser out of its private chats.')}
                       actions={canRefuse
                         ? [{ label: lost ? 'say no' : 'no, keep mine', onClick: () => refuseReplace(rid) }, dismiss]
                         : [dismiss]}/>
        );
      })}
      {showKey && (
        <ToastNotice
          key="claim-key"
          tone={keyError ? 'warn' : 'info'}
          text={lost
            ? 'This browser lost its key, so its private chats are hidden here.'
            : 'This browser needs a yes before its private chats show here.'}
          detail={keyError || keyNext}
          onDismiss={() => setKeyDismissed(true)}
          actions={[{ label: 'ask', onClick: askForKey }]}/>
      )}
      {keyWaiting && hiddenAsk !== keyAsk.id && (
        <ToastNotice key="claim-key-waiting" text={waitText()} detail={waitDetail()}
                     // Only an admin can put it away: their approvals show the
                     // code. Anyone else would lose it.
                     onDismiss={isAdmin || noKey ? () => setHiddenAsk(keyAsk.id) : null}
                     // Without the key neither button could work.
                     actions={noKey ? [] : [
                       ...(isAdmin ? [{ label: 'yes, this is me', onClick: approveSelf }] : []),
                       { label: 'cancel', onClick: () => ClaimAsk.cancel() },
                     ]}/>
      )}
      {keyAsk && !keyWaiting && (
        <ToastNotice key="claim-key-outcome" text={outcome} actions={[{ label: 'ok', onClick: () => ClaimAsk.clear() }]}/>
      )}
    </>
  );
};

/* ---- Home: "Who's using this browser?" ---------------------------------- */

const whoSnoozeKey = () => {
  try { return (Auth.perServerKey ? Auth.perServerKey('domovoi-who-snooze') : 'domovoi-who-snooze'); }
  catch { return 'domovoi-who-snooze'; }
};
const WhoIsUsing = {
  snoozed: () => {
    try { const t = Number(localStorage.getItem(whoSnoozeKey()) || 0); return Date.now() - t < WHO_SNOOZE_MS; }
    catch { return false; }
  },
  snooze: () => { try { localStorage.setItem(whoSnoozeKey(), String(Date.now())); } catch {} },
  // Settings → People → "who's using this?": show the card again.
  reopen: () => { try { localStorage.removeItem(whoSnoozeKey()); } catch {} },
};

/* The curious cat on the card (web/static/img/who-cat.svg, the same file
 * the apps draw): put into the page as SVG, not an <img>, so its lines take
 * the text colour of either theme and its own CSS (a tilt, an ear twitch,
 * a blink, now and then; still under reduced motion) runs. Our own static
 * file, parsed as SVG and adopted: no markup string is ever written into
 * the page. Decorative. */
const WhoCat = () => {
  const ref = React.useRef(null);
  React.useEffect(() => {
    let gone = false;
    try {
      fetch('/img/who-cat.svg').then((r) => (r.ok ? r.text() : '')).then((t) => {
        if (gone || !t || !ref.current || typeof DOMParser === 'undefined') return;
        const svg = new DOMParser().parseFromString(t, 'image/svg+xml').documentElement;
        if (!svg || String(svg.nodeName).toLowerCase() !== 'svg') return;
        svg.setAttribute('width', '72');
        svg.setAttribute('height', '54');
        ref.current.replaceChildren(document.importNode(svg, true));
      }).catch(() => { /* no cat: the card works without it */ });
    } catch { /* no fetch here */ }
    return () => { gone = true; };
  }, []);
  return <span ref={ref} aria-hidden="true" className="who-cat-art"
               style={{ display: 'inline-flex', width: 72, height: 54, flex: '0 0 auto', color: 'var(--fg-muted)' }}/>;
};

const WhoIsUsingCard = () => {
  const [fire, toastNode] = useToast();
  const [owner, setOwner] = React.useState(() => { try { return DeviceIdentity.owner(); } catch { return null; } });
  const shared = useSharedScreen();
  const [snoozed, setSnoozed] = React.useState(WhoIsUsing.snoozed());
  const [people, setPeople] = React.useState(null);
  const [offer, setOffer] = React.useState(null);
  const [newName, setNewName] = React.useState('');
  const [adding, setAdding] = React.useState(false);
  const [dup, setDup] = React.useState(null);
  // The house's "only an admin can" for an "add me": kept on the card, with
  // the sign-in it points at.
  const [needsAdmin, setNeedsAdmin] = React.useState(null);
  const [busy, setBusy] = React.useState(false);
  const ask = useClaimAsk();
  const can = (() => { try { return DeviceIdentity.canRegister(); } catch { return false; } })();

  React.useEffect(() => {
    try { return DeviceIdentity.subscribeOwner(() => setOwner(DeviceIdentity.owner())); } catch { return undefined; }
  }, []);
  const show = can && !owner && shared === false && !snoozed;
  React.useEffect(() => {
    if (!show || people) return;
    apiGet('/api/people', { quiet: true }).then((r) => setPeople(Array.isArray(r) ? r : [])).catch(() => setPeople([]));
  }, [show, people]);
  if (!show && !(ask && ask.kind !== 'device_key')) return null;
  // Nobody is in this house yet (a new one): the name box is open at once.
  const firstPerson = !!people && people.length === 0;

  // A signed-in admin's yes is given here, so this browser registers with
  // that sign-in first (its row, and its key if it has none), and again
  // afterwards so the "lost its key" notice goes.
  const reregister = async () => {
    if (!claimIsAdmin()) return;
    try { await DeviceIdentity.refresh(); } catch { /* the next register catches up */ }
  };

  const pick = async (p) => {
    setBusy(true);
    setDup(null);
    setNeedsAdmin(null);
    try {
      await reregister();
      const r = await claimTry(p);
      if (r.offer) setOffer(r.offer);
      else { fire(`this browser is ${p.name}’s now`); await reregister(); }
    } catch (e) { fire(apiErrorText(e), 'err'); }
    finally { setBusy(false); }
  };
  const addNew = async () => {
    setBusy(true);
    setDup(null);
    setNeedsAdmin(null);
    try {
      await reregister();
      await ClaimAsk.ask({ kind: 'new_person', name: newName });
      setAdding(false);
      await reregister();
    } catch (e) {
      const b = e && e.detail;
      if (e && e.status === 409 && b && b.code === 'person_exists' && Array.isArray(b.people)) setDup(b);
      else if (b && b.code === 'claim_needs_admin' && !claimIsAdmin()) setNeedsAdmin(apiErrorText(e));
      else fire(apiErrorText(e), 'err');
    } finally { setBusy(false); }
  };
  const signInAndAdd = async () => {
    try { await Auth.ensureLoggedIn(); } catch { return; }
    if (claimIsAdmin()) await addNew();
  };
  const markShared = async () => {
    setBusy(true);
    try {
      await reregister();
      // Admin tier on the server: a household browser gets the sign-in.
      const row = await apiPatch(`/api/devices/${encodeURIComponent(claimDeviceId())}/shared-screen`, { shared_screen: true });
      DeviceIdentity.remember(row);
    } catch (e) { if (!(e && (e.loginPrompted || e.authCancelled))) fire(apiErrorText(e), 'err'); }
    finally { setBusy(false); }
  };

  return (
    <div className="home-sec who-is-using" style={{ marginBottom: 16 }}>
      {toastNode}
      <Card>
        <div style={{ padding: 16, display: 'flex', flexDirection: 'column', gap: 12 }}>
          <div style={{ display: 'flex', alignItems: 'flex-end', gap: 12 }}>
            <WhoCat/>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
              <div style={{ fontSize: 15, fontWeight: 600, color: 'var(--fg)' }}>Who’s using this browser?</div>
              <div style={{ fontSize: 13, color: 'var(--fg-muted)', lineHeight: 1.5 }}>
                Pick your name so your chats, music and reminders are yours.
              </div>
            </div>
          </div>
          {ask && ask.kind !== 'device_key' ? <ClaimAskStatus noun="browser"/> : (
            <>
              <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                {(people || []).map((p) => (
                  <Button key={p.id} icon="user" disabled={busy} onClick={() => pick(p)}>{p.name}</Button>
                ))}
                {!firstPerson && (
                  <Button icon="user-plus" disabled={busy}
                          onClick={() => { setAdding(!adding); setDup(null); setNeedsAdmin(null); }}>
                    someone new? welcome!
                  </Button>
                )}
              </div>
              {offer && <ClaimOffer offer={offer} fire={fire} onDone={() => setOffer(null)}/>}
              {(adding || firstPerson) && (
                <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
                  <input value={newName} onChange={(e) => setNewName(e.target.value)} maxLength={60}
                         placeholder="your name" aria-label="your name"
                         style={{ font: 'inherit', fontSize: 13, height: 32, padding: '0 10px', flex: '1 1 180px',
                                  borderRadius: 'var(--r-sm)', border: '1px solid var(--border)',
                                  background: 'var(--card)', color: 'var(--fg)' }}/>
                  <Button variant="primary" disabled={busy || !newName.trim()} onClick={addNew}>add me</Button>
                </div>
              )}
              {needsAdmin && !claimIsAdmin() && (
                <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
                  <span style={{ fontSize: 13, color: 'var(--fg)', flex: '1 1 220px' }}>{needsAdmin}</span>
                  <Button variant="primary" disabled={busy} onClick={signInAndAdd}>sign in as admin</Button>
                </div>
              )}
              {dup && (
                <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
                  <span style={{ fontSize: 13, color: 'var(--fg)' }}>{dup.detail}</span>
                  {dup.people.map((p) => (
                    <Button key={p.id} variant="primary" disabled={busy} onClick={() => pick(p)}>{`that’s me (${p.name})`}</Button>
                  ))}
                </div>
              )}
              <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                <Button icon="monitor" disabled={busy} onClick={markShared}
                        title="an admin signs in to mark it">this is a shared screen</Button>
                <Button variant="ghost" onClick={() => { WhoIsUsing.snooze(); setSnoozed(true); }}>not now</Button>
              </div>
            </>
          )}
        </div>
      </Card>
    </div>
  );
};

/* ---- People → the person → Devices --------------------------------------- */

const PersonDevicesSection = ({ person, fire }) => {
  const [rows, setRows] = React.useState(null);
  const load = React.useCallback(() => {
    apiGet(`/api/people/${person.id}/devices`, { quiet: true })
      .then((r) => setRows(Array.isArray(r) ? r : []))
      .catch(() => setRows(null));   // not the person's own device, nor an admin: nothing shown
  }, [person.id]);
  React.useEffect(() => { load(); }, [load]);
  useStateEvents(['device_owner_changed'], () => load());
  if (!rows) return null;
  const admin = claimIsAdmin();
  const how = (d) => (d.linked_by === 'approval'
    ? `linked by approval from ${d.approved_by_admin ? 'an admin' : (d.approved_by_name || 'another device')} on ${claimDate(d.approved_at)}`
    : d.linked_by === 'this_is_me' ? `said “this is me” on ${claimDate(d.linked_at)}`
    : 'linked by an admin');
  const remove = async (d) => {
    try { await apiPut(`/api/devices/${encodeURIComponent(d.device_id)}/person`, { person_id: null }); load(); }
    catch (e) { if (fire && !(e && e.loginPrompted)) fire(apiErrorText(e), 'err'); }
  };
  return (
    <div style={{ padding: 16, borderBottom: '1px solid var(--border-soft)' }}>
      <div className="label" style={{ marginBottom: 6 }}>devices</div>
      {rows.length === 0 && <div style={{ fontSize: 13, color: 'var(--fg-muted)' }}>{`No phone or browser is ${person.name}’s.`}</div>}
      {rows.map((d) => (
        <div key={d.device_id} style={{ display: 'flex', alignItems: 'center', gap: 10, padding: '4px 0', flexWrap: 'wrap' }}>
          <span style={{ fontSize: 13, fontWeight: 500, color: 'var(--fg)' }}>{d.name}</span>
          <span className="mono" style={{ fontSize: 11, color: 'var(--fg-muted)' }}>{d.kind}</span>
          {d.this_device && <Pill tone="ok">this one</Pill>}
          <span style={{ fontSize: 12, color: 'var(--fg-muted)', flex: '1 1 200px' }}>{how(d)}</span>
          {admin && <Button icon="user-x" onClick={() => remove(d)}>remove</Button>}
        </div>
      ))}
    </div>
  );
};

/* ---- Settings → Phones & browsers (admin) -------------------------------- */

const ClaimAdminCard = ({ fire, onWaiting = null }) => {
  const [data, setData] = React.useState(null);
  const [selfAdd, setSelfAdd] = React.useState(null);
  const [unread, setUnread] = React.useState('');   // 'signin' or 'failed'
  const load = React.useCallback(() => {
    apiGet('/api/admin/claim-requests', { quiet: true })
      .then((r) => { setData(r); setUnread(''); })
      .catch((e) => {
        // Refused under a sign-in already replaced: the newer read owns the card.
        if (e && e.staleCredential) return;
        setData(null);
        setUnread(e && (e.status === 401 || e.status === 403) ? 'signin' : 'failed');
      });
    apiGet('/api/people/self-add', { quiet: true }).then((r) => setSelfAdd(!!(r && r.on))).catch(() => setSelfAdd(null));
  }, []);
  React.useEffect(() => { load(); }, [load]);
  // Signing in (or out) on this page reads it again.
  React.useEffect(() => { try { return Auth.subscribe(() => load()); } catch { return undefined; } }, [load]);
  useStateEvents(['claim_request', 'claim_request_answered'], () => load());
  // This browser's own ask: its code is its to show (the house never sends it here).
  const own = useClaimAsk();
  const waitingCount = ((data && data.requests) || []).length;
  React.useEffect(() => { if (onWaiting) onWaiting(waitingCount); }, [waitingCount]);
  // This browser's own key ask, for a signed-in admin: a yes needs no code.
  const isSelf = (q) => q.kind === 'device_key' && !!q.this_browser && claimIsAdmin();
  const answer = async (q, yes) => {
    const body = { answer: yes ? 'yes' : 'no' };
    if (yes && q.kind === 'device_key' && !isSelf(q)) {
      const code = await claimAskCode(q);
      if (code == null) return;
      body.code = code;
    }
    try { await apiPost(`/api/claim-requests/${encodeURIComponent(q.id)}/answer`, body); }
    catch (e) { if (fire) fire(claimSentence(apiErrorText(e)), 'err'); }
    load();
  };
  const clearBlock = async (b) => {
    try { await apiDelete(`/api/admin/claim-blocks/${b.person_id}/${encodeURIComponent(b.device_id)}`); }
    catch (e) { if (fire) fire(apiErrorText(e), 'err'); }
    load();
  };
  // "No to all": every waiting "Someone new" ask at once (an admin only).
  const declineAllNew = async (n) => {
    const ask = `Say no to all ${n} waiting ${n === 1 ? 'ask' : 'asks'} to add someone new?`;
    if (!await askConfirm(ask, { confirmLabel: 'Say no to all' })) return;
    try {
      const r = await apiPost('/api/admin/claim-requests/decline-new', {});
      if (fire) fire(`said no to ${r.declined} ${r.declined === 1 ? 'ask' : 'asks'}`);
    } catch (e) { if (fire) fire(apiErrorText(e), 'err'); }
    load();
  };
  const toggleSelfAdd = async (on) => {
    try { const r = await apiPut('/api/people/self-add', { on }); setSelfAdd(!!r.on); }
    catch (e) { if (fire) fire(apiErrorText(e), 'err'); }
  };
  const requests = (data && data.requests) || [];
  const blocks = (data && data.blocks) || [];
  const newWaiting = (data && typeof data.new_person_waiting === 'number') ? data.new_person_waiting
    : requests.filter((q) => q.kind === 'new_person').length;
  const what = (q) => (q.kind === 'new_person' ? `someone new: ${q.proposed_name}`
    : q.kind === 'device_key'
      ? `${q.replaces_key ? 'have a new key' : 'have its key confirmed'}${q.person_name ? ` as ${q.person_name}’s` : ''}`
    : `be ${q.person_name}’s too`);
  return (
    <Card title="“This is me” and key requests"
          sub="Phones and browsers waiting for a yes: to be someone’s, or for a new key (one that lost its key). A “no” makes it wait an hour before asking again.">
      <div style={{ padding: '12px 16px', display: 'flex', flexDirection: 'column', gap: 10 }}>
        {requests.length === 0 && !unread && <div style={{ fontSize: 12, color: 'var(--fg-muted)' }}>Nothing waiting.</div>}
        {unread === 'signin' && (
          <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
            <span style={{ fontSize: 13, color: 'var(--fg)', flex: '1 1 220px' }}>Sign in as admin to see what is waiting.</span>
            <Button variant="primary" icon="log-in" onClick={async () => {
              try { await Auth.ensureLoggedIn(); } catch { return; }
              load();
            }}>sign in as admin</Button>
          </div>
        )}
        {unread === 'failed' && (
          <div style={{ fontSize: 12, color: 'var(--fg-muted)' }}>Couldn’t read what is waiting. Reload the page.</div>
        )}
        {requests.map((q) => (
          <div key={q.id} style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
            <span style={{ fontSize: 13, color: 'var(--fg)', flex: '1 1 260px' }}>
              {q.this_browser && <span style={{ marginRight: 6 }}><Pill tone="ok">this browser</Pill></span>}
              {`${q.asker_name} (${q.asker_kind}) asks to ${what(q)}`}
              {q.replaces_key && ` · yes signs out the device called ${q.asker_name} that uses this key now`}
              {q.kind === 'claim' && ' · yes lets it see and write in the new chats they type while signed in, '
                + 'if the yes comes from a phone or browser of theirs that shows them, or none does yet'}
            </span>
            <span className="mono" style={{ fontSize: 11, color: 'var(--fg-muted)' }}>
              {q.kind !== 'device_key' ? `code ${q.match_code}`
                : isSelf(q) ? 'no code needed'
                : q.this_browser && own && own.id === q.id && own.matchCode ? `its code is ${own.matchCode}`
                : 'type its code'}
            </span>
            <Button variant="primary" onClick={() => answer(q, true)}>{isSelf(q) ? 'yes, this is me' : 'yes'}</Button>
            {/* A "no" to this browser's own key ask only takes it back. */}
            <Button onClick={() => answer(q, false)}>{q.this_browser && q.kind === 'device_key' ? 'cancel' : 'no'}</Button>
          </div>
        ))}
        {newWaiting > 1 && (
          <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
            <span style={{ fontSize: 12, color: 'var(--fg-muted)', flex: '1 1 260px' }}>
              {`${newWaiting} asks to add someone new are waiting.`}
            </span>
            <Button icon="x" onClick={() => declineAllNew(newWaiting)}>no to all</Button>
          </div>
        )}
        {blocks.length > 0 && <div className="label" style={{ marginTop: 6 }}>waiting after a no</div>}
        {blocks.map((b) => (
          <div key={`${b.person_id}|${b.device_id}`} style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
            <span style={{ fontSize: 13, color: 'var(--fg)', flex: '1 1 260px' }}>
              {`${b.device_name || b.device_id} can ask to be ${b.person_name}’s again at ${new Date(b.until).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}`}
            </span>
            <Button icon="x" onClick={() => clearBlock(b)}>clear</Button>
          </div>
        ))}
        {selfAdd !== null && (
          <label style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 13, color: 'var(--fg)', marginTop: 6 }}>
            <input type="checkbox" checked={!!selfAdd} onChange={(e) => toggleSelfAdd(e.target.checked)}
                   style={{ width: 16, height: 16 }}/>
            New people can add themselves (“Someone new” on Home adds them without asking an admin)
          </label>
        )}
      </div>
    </Card>
  );
};

const DeviceMovesCard = ({ fire, devices }) => {
  const [target, setTarget] = React.useState('');
  const [cands, setCands] = React.useState(null);
  const [confirm, setConfirm] = React.useState(null);
  const [audit, setAudit] = React.useState([]);
  const loadAudit = React.useCallback(() => {
    apiGet('/api/admin/device-moves', { quiet: true }).then((r) => setAudit(Array.isArray(r) ? r : [])).catch(() => {});
  }, []);
  React.useEffect(() => { loadAudit(); }, [loadAudit]);
  React.useEffect(() => {
    if (!target) { setCands(null); return; }
    apiGet(`/api/admin/devices/${encodeURIComponent(target)}/earlier`, { quiet: true })
      .then((r) => setCands(Array.isArray(r) ? r : [])).catch(() => setCands([]));
  }, [target]);
  const WHY = { same_person: 'same person', same_platform: 'same kind of device',
                not_seen_recently: 'not seen for two weeks', no_device_row: 'from before 1.5.0' };
  const countLine = (c) => Object.entries(c || {})
    .filter(([k, n]) => n > 0 && k !== 'chats_hidden_on_target')
    .map(([k, n]) => `${n} ${k.replace(/_/g, ' ')}`).join(' · ') || 'nothing';
  const doMove = async () => {
    const c = confirm;
    setConfirm(null);
    try {
      const r = await apiPost('/api/admin/devices/move', { from_device_id: c.device_id, to_device_id: target });
      if (fire) fire(`moved: ${countLine(r.moved)}`);
      loadAudit();
      const again = await apiGet(`/api/admin/devices/${encodeURIComponent(target)}/earlier`, { quiet: true });
      setCands(Array.isArray(again) ? again : []);
    } catch (e) { if (fire) fire(apiErrorText(e), 'err'); }
  };
  return (
    <Card title="Earlier chats under an old id"
          sub="A phone or browser that started over (a reinstall, cleared storage) leaves its chats with its old id. Pick the device it is now: the ids that look like its earlier life are listed with what would move. Nothing moves until you say so.">
      <div style={{ padding: '12px 16px', display: 'flex', flexDirection: 'column', gap: 10 }}>
        <select value={target} onChange={(e) => setTarget(e.target.value)} aria-label="the device it is now"
                style={{ font: 'inherit', fontSize: 13, height: 30, borderRadius: 'var(--r-sm)', maxWidth: 360,
                         border: '1px solid var(--border)', background: 'var(--card)', color: 'var(--fg)' }}>
          <option value="">pick the device it is now…</option>
          {(devices || []).filter((d) => !d.shared_screen).map((d) => (
            <option key={d.device_id} value={d.device_id}>{`${d.name} (${d.device_id})`}</option>
          ))}
        </select>
        {cands && cands.length === 0 && <div style={{ fontSize: 12, color: 'var(--fg-muted)' }}>No earlier ids with chats look like this device.</div>}
        {(cands || []).map((c) => (
          <div key={c.device_id} style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
            <span style={{ fontSize: 13, color: 'var(--fg)', flex: '1 1 260px' }}>
              {`${c.name || c.device_id} · ${(c.why || []).map((w) => WHY[w] || w).join(', ')} · ${countLine(c.counts)}`}
            </span>
            <Button icon="arrow-right" onClick={() => setConfirm(c)}>move them here</Button>
          </div>
        ))}
        {audit.length > 0 && <div className="label" style={{ marginTop: 6 }}>moves</div>}
        {audit.slice(0, 10).map((m) => (
          <div key={m.id} className="mono" style={{ fontSize: 11, color: 'var(--fg-muted)' }}>
            {`${claimDate(m.moved_at)} · ${m.from_name || m.from_device_id} → ${m.to_name || m.to_device_id} · ${countLine(m.counts)} · ${m.moved_by}`}
          </div>
        ))}
      </div>
      {confirm && (
        <PeopleChoiceDialog title="Move these chats?" icon="arrow-right" onCancel={() => setConfirm(null)}
                            actions={<Button variant="primary" icon="arrow-right" onClick={doMove}>Move</Button>}>
          <div>{`${countLine(confirm.counts)} move from ${confirm.name || confirm.device_id} to this device.`}</div>
          {confirm.counts && confirm.counts.chats_hidden_on_target > 0 && (
            <div>{`${confirm.counts.chats_hidden_on_target} of its private chats stay hidden there until the device is their person’s.`}</div>
          )}
        </PeopleChoiceDialog>
      )}
    </Card>
  );
};

Object.assign(window, {
  ClaimAsk, ClaimOffer, ClaimAskStatus, ClaimApprovalHost, WhoIsUsing, WhoIsUsingCard,
  PersonDevicesSection, ClaimAdminCard, DeviceMovesCard, claimTry, claimBlockingReload, claimEndAdmin,
  claimClearPersonLocal,
});
