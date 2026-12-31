/* Health — Settings → System → Health (#settings/health), and the ONE set
 * of checks Home's "needs attention" list is made from (2026-10-21).
 *
 * healthChecks() is pure: from what the page has read, it returns every
 * check this dashboard knows, green or not, each in its part of Health
 * (server, updates, rooms, plugins, internet, containers). Home keeps only
 * the problems (healthProblems), in the order it always showed them, and
 * links each one to its part of Health; Health shows them all. A check
 * whose read hasn't answered is grey ("not checked yet"), never green.
 *
 * `scope` says who may see a check: 'setup' (the claim row — everyone,
 * since anyone on the network can change settings until the box is
 * claimed), 'open' (explains what a person notices) or 'admin' (only an
 * admin can act; those reads are never even made for anyone else). When
 * the core or the database is down that is the only story: every check
 * that reads through them would just repeat it, so they wait. Neither
 * page fixes anything itself — each problem links to the page that does.
 *
 * The container guard's details fold in here too (containers.jsx): its
 * open incidents at the top of the page, the rest in the Containers part.
 *
 * Every top-level name here starts with health/Health (all page scripts
 * share one global scope, index.html).
 */

const HEALTH_DISK_WARN = 90;
const HEALTH_DISK_ERR = 95;
const HEALTH_POLL_MS = 60 * 1000;
// The server rows (the core answering, the database, speech recognition)
// come from /api/health, one cheap ping the core answers from memory: read
// it more often than the rest, so a fall-back or a recovery shows on its
// own instead of after a reload (sitting 2, S2-17).
const HEALTH_SERVER_POLL_MS = 10 * 1000;

// The parts of the page, in order, and what each is called.
const HEALTH_PARTS = [
  { id: 'server', label: 'Server' },
  { id: 'updates', label: 'Updates' },
  { id: 'rooms', label: 'Rooms' },
  { id: 'plugins', label: 'Plugins' },
  { id: 'internet', label: 'Internet' },
  { id: 'containers', label: 'Containers' },
];

const HEALTH_INTERNET_WORDS = { always: 'yes', sometimes: 'sometimes', never: 'no' };
const HEALTH_UPDATE_WORDS = {
  ok: 'worked', running: 'in progress', rolled_back: 'rolled back', rollback_failed: 'rollback failed',
  failed: 'failed', aborted: 'not applied', refused: 'not applied',
};

/* Who is looking. `isAdmin` also covers a cookie session that survived a
 * reload (status.authenticated — isLoggedIn() alone misses it) and the
 * pre-setup grace, where every read, the admin ones included, is open. */
const healthViewer = () => {
  let st = null; let loggedIn = false; let paired = false;
  try {
    if (typeof Auth !== 'undefined') {
      st = Auth.status || null;
      loggedIn = !!(Auth.isLoggedIn && Auth.isLoggedIn());
      paired = !!(Auth.isPaired && Auth.isPaired());
    }
  } catch { /* auth.js absent */ }
  const unclaimed = !!st && st.setup_complete === false;
  return {
    known: !!st,
    unclaimed,
    paired,
    isAdmin: loggedIn || !!(st && st.authenticated) || unclaimed,
  };
};

const healthPlural = (n, one, many) => `${n} ${n === 1 ? one : (many || `${one}s`)}`;

/* A size in plain units: "31 GB", "9.4 GB", "640 MB". */
const healthSize = (bytes) => {
  const b = Number(bytes) || 0;
  const gb = b / (1024 ** 3);
  if (gb >= 10) return `${Math.round(gb)} GB`;
  if (gb >= 1) return `${gb.toFixed(1)} GB`;
  return `${Math.max(1, Math.round(b / (1024 ** 2)))} MB`;
};

// Programs have less than this share of the memory free: worth a warning.
const HEALTH_MEM_LOW = 0.1;

/* The memory row's words (core /v1/admin/memory, domovoi/host_memory.py).
 * File cache "dominates" when it is at least what programs use and at
 * least a quarter of the total: that is when people read the box as full. */
const healthMemoryWords = (mem) => {
  const total = mem.total_bytes || 0;
  const programs = mem.programs_bytes || 0;
  const cache = mem.cache_bytes || 0;
  const low = total > 0 && (mem.available_bytes || 0) < total * HEALTH_MEM_LOW;
  return {
    low,
    cacheHeavy: total > 0 && cache >= programs && cache >= total / 4,
    text: low
      ? `running low · ${healthSize(mem.available_bytes || 0)} of ${healthSize(total)} left for programs`
      : `using ${healthSize(programs)} for programs · ${healthSize(cache)} file cache (handed back when needed)`,
  };
};

/* The file-cache trim's state under the memory row (core
 * /v1/admin/memory `cache_trim`: scripts/linux/cache-trim.py's last run,
 * every 2 minutes). null when it has never run here (an install the next
 * update hasn't reached yet): nothing is said. */
const healthTrimWords = (trim) => {
  if (!trim || !trim.checked_at) return null;
  if (!trim.enabled) {
    return trim.why_enabled === 'operator'
      ? 'automatic file-cache trimming is turned off on this server'
      : 'file cache isn’t trimmed here: this server hands it to programs as they need it';
  }
  const limit = trim.limit_bytes ? ` above ${healthSize(trim.limit_bytes)}` : '';
  const last = trim.last_trim;
  return `file cache is trimmed automatically${limit} · ${last
    ? `last trimmed ${relTime(last.at)} (freed ${healthSize(last.freed_bytes)})`
    : 'nothing to trim so far'}`;
};

/* The container guard's check: from the shared store (components.jsx),
 * the banner's own words. The words follow the reader's tier: a browser
 * with no household credential gets only "something needs an admin's
 * attention". */
const healthGuardCheck = (guard) => {
  const base = { key: 'containers', part: 'containers', label: 'Domovoi containers', scope: 'open', order: 0 };
  if (!guard || !guard.loaded || !guard.data) {
    return { ...base, tone: 'idle', text: 'not checked yet' };
  }
  const b = (typeof containerGuardBanner === 'function') ? containerGuardBanner(guard) : null;
  if (!b || !b.show) {
    return { ...base, tone: 'ok', text: 'every container Domovoi expects looks right' };
  }
  const tone = b.tone === 'warn' ? 'warn' : 'err';
  let text = "something needs an admin's attention";
  if (guard.tier === 'household') {
    if (b.tone === 'tamper') {
      text = 'signs of tampering in a Domovoi container · risky changes are paused';
    } else if (b.ids.length > 1) {
      text = `${b.ids.length} Domovoi containers need attention`;
    } else {
      const only = (guard.data.incidents || []).find((i) => i.id === b.ids[0]);
      const summary = String((only && only.summary) || 'a Domovoi container needs attention').replace(/\.$/, '');
      text = summary.charAt(0).toLowerCase() + summary.slice(1);
    }
  }
  return { ...base, tone, text };
};

/* Every check, in Health's order. `order` is where Home always listed the
 * problem (it ranks err → warn, then by it). `fix` is the page that fixes
 * it; `items` the rooms or plugins a row is about. */
/* The open health answer with what only the signed-in house check says (GET
 * /api/house-check `speech`: when a request timed out, how long a stall has
 * lasted). Whether a worker is stuck right now stays the open answer's, which
 * is read six times as often. */
const healthWithSignedIn = (open, house) => {
  const more = house && house.speech;
  if (!open || !more) return open;
  const out = Object.assign({}, open);
  if (open.speech) {
    const state = open.speech.state === 'stalled' ? 'stalled' : (more.state === 'slow' ? 'slow' : 'ok');
    out.speech = Object.assign({}, more, open.speech, { state });
  }
  if (open.stt_engine && more.engine_last) {
    out.stt_engine = Object.assign({}, open.stt_engine, more.engine_last);
  }
  return out;
};

/* /api/health answers older than this (read every 10 seconds) are old. */
const HEALTH_OLD_MS = 45 * 1000;
// The rows that come from that answer.
const HEALTH_FROM_PING = ['core', 'db', 'stt', 'settings-file'];

/* The page kept showing the last answer because no new one came: those rows
 * turn grey and say when they were said, under one row that says why. */
const healthMarkOld = (out, since) => {
  const at = new Date(since).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  out.forEach((c, i) => {
    if (HEALTH_FROM_PING.includes(c.key)) {
      out[i] = { ...c, tone: 'idle', coreDown: false, fix: undefined, fixLabel: undefined,
                 text: `old answer from ${at}: ${c.text}` };
    }
  });
  out.unshift({ key: 'old-answer', part: 'server', label: 'this page', scope: 'open', order: 1.5, tone: 'warn',
                text: `no fresh answer since ${at} · check this device’s Wi-Fi; what’s below may be out of date` });
};

const healthChecks = ({ viewer, health, rooms, roomNames = null, plugins, pluginErrors, acq,
                        approvals, pending, version, hardware, config, internet, guard, memory, phoneApp,
                        oldSince = null }) => {
  const v = viewer || {};
  const out = [];
  const add = (c) => out.push(c);
  const dbDown = !!health && health.db_reachable === false;
  const coreDown = !!health && health.domovoi_reachable === false;
  const waits = dbDown || coreDown;
  const wait = (c) => ({ ...c, tone: 'idle', text: 'waiting for the Domovoi server' });
  const unread = (c) => ({ ...c, tone: 'idle', text: 'not checked yet' });
  // Rooms and media requests aren't read for a browser that is neither
  // paired nor signed in: nothing is on its way, so don't say "yet".
  const guest = v.known && !v.unclaimed && !v.paired && !v.isAdmin;
  const locked = (c) => (guest ? { ...c, tone: 'idle', text: 'sign in to check' } : unread(c));

  // ── server ──
  {
    const c = { key: 'claim', part: 'server', label: 'admin account', scope: 'setup', order: 1 };
    if (v.unclaimed) {
      add({ ...c, tone: 'err', claim: true,
            text: "this Domovoi isn't claimed yet · anyone on the network can change settings" });
    } else if (v.known) {
      add({ ...c, tone: 'ok', text: 'set up · changes need the admin password' });
    } else {
      add(unread(c));
    }
  }
  {
    const c = { key: 'core', part: 'server', label: 'Domovoi server', scope: 'open', order: 3 };
    if (!health) add(unread(c));
    else if (coreDown) {
      // A core that runs but can't serve (its /v1/alive answers) is told
      // apart: restarting it won't help.
      const sick = health.core_alive === true;
      add({ ...c, tone: 'err', coreDown: !sick,
            text: sick
              ? "the Domovoi server is running but can't answer · most likely its database"
              : "the Domovoi server isn't answering · rooms show the last known state" });
    } else add({ ...c, tone: 'ok', text: 'answering' });
  }
  // Only when the server couldn't read its own settings file.
  if (health && health.settings_problem) {
    add({ key: 'settings-file', part: 'server', label: 'settings', scope: 'open', order: 2.5,
          tone: 'err', text: health.settings_problem });
  }
  {
    const c = { key: 'db', part: 'server', label: 'database', scope: 'open', order: 2 };
    if (!health) add(unread(c));
    else if (dbDown) add({ ...c, tone: 'err', text: "the database isn't answering · nothing new can be saved" });
    else add({ ...c, tone: 'ok', text: 'answering' });
  }
  {
    const c = { key: 'stt', part: 'server', label: 'speech recognition', scope: 'open', order: 4,
                fix: '#settings/models', fixLabel: 'models' };
    const stt = health && health.stt;
    // A Mac with the speech service (mac-installer PHASE8A-STT.md): say
    // which one hears the turns. Absent everywhere else.
    const eng = health && health.stt_engine;
    // The turn watchdog (core /v1/health `speech`, 2026-11-09): a speech
    // worker stuck on one request (only a restart frees it), or a request
    // that timed out lately.
    const speech = health && health.speech && typeof health.speech === 'object' ? health.speech : null;
    const lastTimeout = speech && speech.last_timeout;
    if (!health) add(unread(c));
    else if (waits) add(wait(c));
    else if (speech && speech.state === 'stalled') {
      // How long comes with the signed-in house check only.
      const mins = speech.stuck_for_s ? Math.max(1, Math.round(speech.stuck_for_s / 60)) : null;
      add({ ...c, tone: 'err', fix: '#settings/about', fixLabel: 'restart',
            text: `speech recognition is stuck${mins ? ` (for ${mins} min)` : ''} · the rooms can't understand anyone until Domovoi restarts` });
    } else if (eng && eng.active === 'host' && eng.use_host !== false) {
      // Which one heard the latest request: on a Mac whose language models
      // share the graphics chip, a request that comes while they are
      // answering is heard on the processor instead (core
      // whisper_remote_shares_gpu).
      const last = eng.last_engine === 'local'
        ? (eng.last_reason === 'gpu_shared_llm_busy'
          ? ' · the last request was heard on the processor while the AI was busy'
          : ' · the last request was heard on the processor')
        : '';
      add(stt === 'unavailable'
        ? { ...c, tone: 'warn', text: "ready · on this Mac's graphics chip only · the processor's backup didn't load" }
        : { ...c, tone: 'ok', text: "ready · on this Mac's graphics chip" + last });
    } else if (eng && stt !== 'unavailable' && eng.use_host !== false && eng.host_state === 'down') {
      add({ ...c, tone: 'warn', text: "working on the processor · the Mac's speech service isn't answering" });
    } else if (eng && stt !== 'unavailable' && eng.host_state === 'refused') {
      add({ ...c, tone: 'warn', text: 'working on the processor · the speech service address was refused' });
    } else if (stt === 'unavailable') {
      add({ ...c, tone: 'err', text: "speech recognition is off · the rooms can't understand anyone" });
    } else if (stt === 'fallback') {
      add({ ...c, tone: 'warn', text: 'speech recognition is on its slower fallback model' });
    } else if (speech && speech.state === 'slow' && lastTimeout) {
      add({ ...c, tone: 'warn', at: lastTimeout.at, fix: '#settings/about', fixLabel: 'restart',
            text: `a spoken request timed out while ${lastTimeout.stage || 'being answered'} · if it keeps happening, restart Domovoi` });
    } else add({ ...c, tone: 'ok', text: stt ? 'ready' : 'not reported by this server' });
    // A request that timed out later, while its answer was being worked
    // out: a slow or loading model, most likely — not speech recognition,
    // and nothing a restart fixes. Shown only while recent (15 minutes).
    const reply = speech && speech.last_reply_timeout;
    if (health && !waits && reply) {
      add({ key: 'answers', part: 'server', label: 'answers', scope: 'open', order: 4.5,
            tone: 'warn', at: reply.at,
            text: 'a spoken request got no answer in time · the AI may be slow or still starting up' });
    }
  }
  {
    const c = { key: 'disk', part: 'server', label: 'disk space', scope: 'admin', order: 15,
                fix: '#settings/models', fixLabel: 'models' };
    const disk = hardware && hardware.disk;
    if (waits) add(wait(c));
    else if (!hardware) add(unread(c));
    else if (!disk || typeof disk.percent !== 'number') add({ ...c, tone: 'idle', text: 'not reported by this server' });
    else {
      // The core measures $HOME, so it is the home disk, not "the" disk.
      const pct = Math.round(disk.percent);
      if (disk.percent >= HEALTH_DISK_WARN) {
        add({ ...c, tone: disk.percent >= HEALTH_DISK_ERR ? 'err' : 'warn', text: `home disk is ${pct}% full` });
      } else add({ ...c, tone: 'ok', text: `home disk is ${pct}% full` });
    }
  }
  // A VM install's fence (provision.sh --vm-guard): a row only on a box
  // that has one, so no other house sees it. The server still runs without
  // the fence; this says it is missing.
  {
    const guardState = hardware && hardware.vm_guard;
    if (guardState && guardState.loaded !== null && guardState.loaded !== undefined) {
      const c = { key: 'vmguard', part: 'server', label: 'VM fence', scope: 'admin', order: 16 };
      if (guardState.loaded === false) {
        add({ ...c, tone: 'warn',
              text: "the VM fence isn't loaded · this machine can reach more of the host than it should · "
                + `see ${guardState.unit || 'domovoi-vm-guard.service'} (systemctl status)` });
      } else add({ ...c, tone: 'ok', text: "loaded · the host's other services are out of reach" });
    }
  }
  {
    // Where the memory goes (an admin read; Health only, Home never asks).
    // Information more than a check: amber only when programs are short.
    const c = { key: 'memory', part: 'server', label: 'memory', scope: 'admin', order: 16 };
    if (waits) add(wait(c));
    else if (!memory) add(unread(c));
    else if (memory.available === false) {
      add({ ...c, tone: 'idle', text: memory.why || 'not available on this system' });
    } else {
      const w = healthMemoryWords(memory);
      add({ ...c, tone: w.low ? 'warn' : 'ok', text: w.text, memory,
            sub: healthTrimWords(memory.cache_trim) });
    }
  }

  // ── updates (admin) ──
  {
    const c = { key: 'version', part: 'updates', label: 'version', scope: 'admin', order: 90,
                fix: '#settings/about', fixLabel: 'about & updates' };
    if (waits) add(wait(c));
    else if (!version) add(unread(c));
    else {
      const sha = version.sha ? String(version.sha).slice(0, 7) : null;
      const label = typeof version.version === 'string' ? version.version : sha;
      const channel = typeof version.channel === 'string' ? ` · ${version.channel} channel` : '';
      add({ ...c, tone: 'ok', text: `${label ? `running ${label}` : 'running'}${channel}` });
    }
  }
  {
    const c = { key: 'update', part: 'updates', label: 'last update', scope: 'admin', order: 12,
                fix: '#settings/about', fixLabel: 'about & updates' };
    if (waits) add(wait(c));
    else if (!version) add(unread(c));
    else {
      const last = version.last_update;
      const st = last && last.status;
      if (version.files_not_installed) {
        // R7F-UPDATE-1: refused, and the files a restart would run were
        // never installed. The put-back is on About & updates (an admin's).
        add({ ...c, tone: 'warn', at: last && last.finished_at,
              text: 'not applied · the program files are at a version that wasn’t installed' });
      } else if (st === 'failed' || st === 'rollback_failed') {
        add({ ...c, tone: 'err', at: last.finished_at, text: 'the last update failed' });
      } else if (st === 'rolled_back' || (version.bad_sha && st !== 'ok')) {
        add({ ...c, tone: 'warn', at: last && last.finished_at, text: 'the last update was rolled back' });
      } else if (st) {
        add({ ...c, tone: st === 'ok' ? 'ok' : 'idle', at: last.finished_at, text: HEALTH_UPDATE_WORDS[st] || st });
      } else add({ ...c, tone: 'idle', text: 'none on record' });
    }
  }
  {
    const c = { key: 'restart', part: 'updates', label: 'restart', scope: 'admin', order: 13,
                fix: '#settings/about', fixLabel: 'about & updates' };
    if (waits) add(wait(c));
    else if (!version) add(unread(c));
    else {
      const r = pendingRestart(version);
      if (r.code) {
        add({ ...c, tone: 'warn', text: "a restart is pending · the pulled code isn't running yet" });
      } else if (r.plugins.length) {
        add({ ...c, tone: 'warn', fix: '#plugins', fixLabel: 'plugins',
              items: r.plugins.map((p) => ({ name: p.slug, href: '#plugins' })),
              text: r.plugins.length === 1
                ? `a restart is pending · the ${r.plugins[0].slug} upgrade isn't running yet`
                : `a restart is pending · ${r.plugins.length} plugin upgrades aren't running yet` });
      } else add({ ...c, tone: 'ok', text: 'not needed' });
    }
  }

  // ── rooms ──
  const list = Array.isArray(rooms) ? rooms : null;
  // Each room a check names opens the room drawer on it (satellites.jsx
  // roomDrawerTarget finds the room a satellite is in now).
  // A room is named as everywhere else on the dashboard: its display name
  // from GET /api/rooms (`roomNames`), the id only when it has none
  // (components.jsx roomDisplayName; HOME-01 read "ft-kitchen is offline").
  const nm = (s) => roomDisplayName(s.room_id, roomNames);
  const roomItems = (xs) => xs.map((s) => ({ name: nm(s), href: satDrawerHref(s.room_id) }));
  const roomCheck = (c, pick, problem, okText) => {
    if (waits) return add(wait(c));
    if (!list) return add(locked(c));
    const hits = pick(list);
    if (!hits.length) return add({ ...c, tone: 'ok', text: okText });
    return add({ ...c, ...problem(hits), items: roomItems(hits) });
  };
  {
    const c = { key: 'rooms', part: 'rooms', label: 'rooms online', scope: 'open', order: 91,
                fix: '#settings/rooms', fixLabel: 'rooms' };
    if (waits) add(wait(c));
    else if (!list) add(locked(c));
    else if (!list.length) add({ ...c, tone: 'idle', text: 'no rooms yet' });
    else {
      const on = list.filter((s) => s.status === 'online').length;
      add({ ...c, tone: on ? 'ok' : 'idle', text: `${on} of ${list.length} online` });
    }
  }
  roomCheck({ key: 'offline', part: 'rooms', label: 'offline', scope: 'open', order: 5,
              fix: '#settings/rooms', fixLabel: 'rooms' },
            (xs) => xs.filter((s) => s.status === 'offline'),
            (off) => (off.length === 1
              ? { tone: 'warn', at: off[0].last_seen_at || off[0].last_connected_at,
                  text: off[0].battery && off[0].battery.probably_out
                    ? `${nm(off[0])} is offline · probably out of battery`
                    : `${nm(off[0])} is offline · it can't hear anyone right now` }
              : { tone: 'warn',
                  text: off.every((s) => s.battery && s.battery.probably_out)
                    ? `${off.length} rooms offline · probably out of battery`
                    : `${off.length} rooms offline` }),
            'none');
  // A phone room's battery (V040): only when the house has one, so a house
  // of Pis never sees a "battery" row. `low` is the server's: a warning at
  // 20 % or 10 % is open, the phone isn't on its charger and the room's
  // "Notify when the battery is low" is on.
  if (list && list.some((s) => s.board === 'android_room')) {
    roomCheck({ key: 'battery', part: 'rooms', label: 'battery', scope: 'open', order: 4,
                fix: '#settings/rooms', fixLabel: 'rooms' },
              (xs) => xs.filter((s) => s.status === 'online' && s.battery && s.battery.low),
              (low) => {
                const pct = (s) => (s.battery.percent == null ? '' : ` (${Math.round(s.battery.percent)}%)`);
                const worst = low.some((s) => s.battery.percent != null && s.battery.percent <= 10);
                return { tone: worst ? 'err' : 'warn',
                         text: low.length === 1
                           ? `${nm(low[0])}'s battery is low${pct(low[0])} · plug it in`
                           : `${low.length} rooms' batteries are low · plug them in` };
              },
              'no phone room is low');
  }
  roomCheck({ key: 'waiting', part: 'rooms', label: 'set up, not connected yet', scope: 'open', order: 6,
              fix: '#settings/rooms', fixLabel: 'rooms' },
            (xs) => xs.filter((s) => s.status === 'waiting'),
            (w) => ({ tone: 'warn',
                      text: w.length === 1
                        ? `${nm(w[0])} was set up but hasn't connected yet`
                        : `${w.length} rooms were set up but haven't connected yet` }),
            'none');
  roomCheck({ key: 'kiosk', part: 'rooms', label: 'screens', scope: 'open', order: 7,
              fix: '#settings/rooms', fixLabel: 'rooms' },
            (xs) => xs.filter((s) => s.sat_type === 'video' && s.status === 'online'
              && s.display && s.display.kiosk_alive === false),
            (dead) => ({ tone: 'warn',
                         text: dead.length === 1
                           ? `the ${nm(dead[0])} screen stopped showing anything`
                           : `${dead.length} screens stopped showing anything` }),
            'every screen is showing');
  {
    const c = { key: 'approvals', part: 'rooms', label: 'waiting for approval', scope: 'admin', order: 10,
                fix: '#settings/rooms', fixLabel: 'rooms' };
    if (waits) add(wait(c));
    else if (!Array.isArray(approvals)) add(unread(c));
    else if (!approvals.length) add({ ...c, tone: 'ok', text: 'none' });
    else {
      add({ ...c, tone: 'warn', items: roomItems(approvals),
            text: approvals.length === 1
              ? `${nm(approvals[0])} is waiting for approval`
              : `${approvals.length} rooms are waiting for approval` });
    }
  }
  {
    // The phone app on this server (GET /api/satellites/android-app, an
    // admin read). The install puts it here with its other downloads
    // (owner decision 2026-11-15, scripts/linux/provision.sh phone-app);
    // when it couldn't, or on a server set up by hand, this stays a
    // reminder that the server needs the internet once to download it. A
    // server from before the app (no release) has nothing to say.
    const c = { key: 'phoneapp', part: 'rooms', label: 'phone app', scope: 'admin', order: 11.5,
                fix: '#settings/phones-and-browsers/get-the-app', fixLabel: 'get the app' };
    const app = phoneApp;
    if (waits) add(wait(c));
    else if (!app) add(unread(c));
    else if (!app.release) add({ ...c, tone: 'idle', text: 'no app release yet' });
    else if (app.fetch && app.fetch.running) add({ ...c, tone: 'idle', text: 'downloading the phone app to this server…' });
    else if (app.ready) {
      add({ ...c, tone: 'ok', text: `on this server · phones can install Domovoi ${app.release.version_name} from here` });
    } else {
      add({ ...c, tone: 'warn',
            text: "the phone app isn't on this server yet · it needs the internet once to download it" });
    }
  }
  {
    const c = { key: 'adopt', part: 'rooms', label: 'ready to adopt', scope: 'admin', order: 11,
                fix: '#settings/rooms', fixLabel: 'rooms' };
    if (waits) add(wait(c));
    else if (!Array.isArray(pending)) add(unread(c));
    else if (!pending.length) add({ ...c, tone: 'ok', text: 'none' });
    else {
      add({ ...c, tone: 'warn',
            text: pending.length === 1
              ? 'a room device is plugged in and ready to adopt'
              : `${pending.length} room devices are plugged in and ready to adopt` });
    }
  }

  // ── plugins ──
  {
    // The server's view (GET /api/plugins, open so that errors show for
    // everyone) plus what only this browser saw — a page script that
    // failed to load or threw while rendering.
    const c = { key: 'plugins', part: 'plugins', label: 'plugins', scope: 'open', order: 8,
                fix: '#plugins', fixLabel: 'plugins' };
    if (waits) add(wait(c));
    else if (!plugins) add(unread(c));
    else {
      const all = (plugins.plugins || []).filter((p) => p.status !== 'uninstalled');
      const bad = new Map();   // slug → {name, tone}
      all.forEach((p) => {
        const broken = p.status === 'load_error' || (p.enabled !== false
          && (!!p.web_load_error || (p.page_errors || []).length > 0));
        if (broken) bad.set(p.slug, { name: p.name || p.slug, tone: 'err' });
        else if (p.enabled !== false && p.status === 'degraded') bad.set(p.slug, { name: p.name || p.slug, tone: 'warn' });
      });
      Object.keys(pluginErrors || {}).forEach((slug) => {
        if ((pluginErrors[slug] || []).length) {
          const known = all.find((p) => p.slug === slug);
          bad.set(slug, { name: (known && known.name) || slug, tone: 'err' });
        }
      });
      const items = [...bad.entries()].map(([slug, b]) => ({ name: b.name, href: `#plugins/${slug}` }));
      if (bad.size === 1) {
        const [only] = [...bad.values()];
        add({ ...c, tone: only.tone, items,
              text: only.tone === 'err' ? `the ${only.name} plugin failed to load`
                : `the ${only.name} plugin is degraded` });
      } else if (bad.size > 1) {
        add({ ...c, tone: [...bad.values()].some((b) => b.tone === 'err') ? 'err' : 'warn', items,
              text: `${bad.size} plugins have problems` });
      } else {
        add({ ...c, tone: 'ok', text: all.length ? `${healthPlural(all.length, 'plugin')} · all working` : 'none installed' });
      }
    }
  }
  {
    // A media request is waiting and no provider plugin can fill it
    // (docs/FAQ.md). Never the request's own text.
    const c = { key: 'acq', part: 'plugins', label: 'media requests', scope: 'open', order: 9,
                fix: '#music', fixLabel: 'music' };
    if (waits) add(wait(c));
    else if (!acq) add(locked(c));
    else if (!acq.core_reachable) add({ ...c, tone: 'idle', text: 'not checked · the Domovoi server is away' });
    else {
      const stuck = (acq.acquisitions || []).filter((a) => a.status === 'pending'
        && (a.kind === 'url' ? acq.can_fulfill_url === false : acq.can_fulfill_query === false));
      if (stuck.length) {
        add({ ...c, tone: 'warn',
              text: stuck.length === 1
                ? 'a media request is waiting · no provider plugin can fill it'
                : `${stuck.length} media requests are waiting · no provider plugin can fill them` });
      } else add({ ...c, tone: 'ok', text: 'none stuck' });
    }
  }

  // ── internet ──
  {
    // Nobody has said whether this box has internet (INTERNET_ACCESS):
    // until an admin answers, it behaves as it always has. '' is the
    // unanswered answer; a server from before the question sends nothing.
    const c = { key: 'internet', part: 'internet', label: 'internet setting', scope: 'open', order: 14,
                fix: '#settings/internet', fixLabel: 'internet' };
    if (waits) add(wait(c));
    else if (!config) add(unread(c));
    else if (config.internet_access === '') {
      add({ ...c, scope: 'admin', tone: 'warn', text: 'tell Domovoi whether this box has internet' });
    } else if (config.internet_access === undefined) {
      add({ ...c, tone: 'idle', text: 'not asked by this server' });
    } else {
      add({ ...c, tone: 'ok', text: `has internet: ${HEALTH_INTERNET_WORDS[config.internet_access] || config.internet_access}` });
    }
  }
  {
    // Whether it works right now (GET /api/config/internet, an admin read).
    // Only a box meant to be always online calls "not connected" a problem.
    const c = { key: 'connection', part: 'internet', label: 'connection', scope: 'admin', order: 92,
                fix: '#settings/internet', fixLabel: 'internet' };
    const conn = internet && internet.connectivity;
    const answer = (internet && internet.answer) || (config && config.internet_access) || '';
    if (waits) add(wait(c));
    else if (!conn) add(unread(c));
    else if (conn.reason === 'connected') add({ ...c, tone: 'ok', text: 'working' });
    else if (conn.reason === 'turned_off') add({ ...c, tone: 'idle', text: 'turned off for this box' });
    else if (conn.reason === 'offline') {
      add({ ...c, tone: answer === 'always' ? 'warn' : 'idle', text: 'not connected right now' });
    } else add({ ...c, tone: 'idle', text: String(conn.reason || 'unknown') });
  }

  // ── containers ──
  add(healthGuardCheck(guard));
  if (oldSince) healthMarkOld(out, oldSince);
  return out;
};

/* The problems only, as Home lists them: err before warn, then in the
 * order Home always had. Each links to its part of Health. */
const healthProblems = (checks) => {
  const rank = { err: 0, warn: 1 };
  return checks
    .filter((c) => c.tone === 'err' || c.tone === 'warn')
    .map((c) => ({ ...c, href: c.claim ? undefined : `#settings/health/${c.part}` }))
    .sort((a, b) => (rank[a.tone] - rank[b.tone]) || (a.order - b.order));
};

/* Who sees which problems (HOME_PROBLEMS_VISIBILITY, admin-set):
 *   everyone  household members see the ones they can notice, an admin all
 *   summary   household members see one neutral line
 *   admins    household members see nothing
 * A shared screen shows the neutral line at most, whatever the setting —
 * even with an admin signed in on it. 'all' | 'open' | 'summary' | 'none'. */
const healthAudience = ({ viewer, visibility, shared }) => {
  const v = viewer || {};
  if (shared) return (v.isAdmin || visibility !== 'admins') ? 'summary' : 'none';
  if (v.isAdmin) return 'all';
  if (visibility === 'admins') return 'none';
  if (visibility === 'summary') return 'summary';
  return 'open';
};

/* ---- the page ------------------------------------------------------- */

const HEALTH_QUIET = { quiet: true };
const HEALTH_ROOM_EVENTS = [
  'satellites.presence.changed', 'satellites.display.changed', 'satellites.pending.changed', 'room_battery.changed',
];

const HEALTH_MEM_KIND = { service: 'Domovoi service', container: 'container', process: 'program' };
const HEALTH_MEM_SOURCE = { services: 'Domovoi services', containers: 'containers', processes: 'other programs' };

/* The memory row unfolded: what the total is made of, then what uses it,
 * largest first. Plain words; the honest part is the file cache. */
const HealthMemoryDetail = ({ mem }) => {
  const w = healthMemoryWords(mem);
  const wsl = mem.host === 'wsl';
  const rows = [...(mem.breakdown || [])].sort((a, b) => (b.bytes || 0) - (a.bytes || 0));
  const facts = [`${healthSize(mem.total_bytes)} in all`, `${healthSize(mem.free_bytes)} unused`];
  if ((mem.shared_bytes || 0) >= 256 * 1024 * 1024) facts.push(`${healthSize(mem.shared_bytes)} shared`);
  if ((mem.swap_used_bytes || 0) >= 64 * 1024 * 1024) facts.push(`${healthSize(mem.swap_used_bytes)} moved to swap`);
  return (
    <div className="health-mem" data-health-memory="detail">
      <div className="health-mem-facts">{facts.join(' · ')}</div>
      {wsl && (
        <p className="health-mem-note" data-mem-note="limit">
          Domovoi may use up to about {healthSize(mem.total_bytes)} of this PC’s memory: the share
          its installer gave it.
        </p>
      )}
      {w.cacheHeavy && (
        <p className="health-mem-note" data-mem-note="cache">
          Most of it is file cache: files read lately, kept in memory so they open fast. That’s normal,
          and programs get it back the moment they need it.
          {wsl && (mem.cache_trim && mem.cache_trim.enabled
            ? ` Domovoi hands what is over ${healthSize(mem.cache_trim.limit_bytes || 0)} back to Windows every few minutes.`
            : ' Windows gets it back once Domovoi has been idle for a little while.')}
        </p>
      )}
      {rows.length > 0 ? (
        <ul className="health-mem-list">
          {rows.map((r, i) => (
            <li key={`${r.kind}-${r.name}-${i}`} className="health-mem-item" data-kind={r.kind}>
              <span className="health-mem-name">
                {r.label}
                {r.kind === 'process' && r.count > 1 && <span className="health-mem-sub"> · {r.count} running</span>}
                {r.kind === 'container' && r.label === 'other container' && (
                  <span className="health-mem-sub mono"> · {r.name}</span>
                )}
              </span>
              <span className="health-mem-kind">{HEALTH_MEM_KIND[r.kind] || r.kind}</span>
              <span className="health-mem-size mono">{healthSize(r.bytes)}</span>
            </li>
          ))}
        </ul>
      ) : (
        <div className="health-mem-facts">nothing to break down</div>
      )}
      {rows.some((r) => r.kind === 'process') && (
        <div className="health-mem-facts">
          programs that share memory count it once each, so their sizes can add up to more than they use
        </div>
      )}
      {(mem.missing || []).map((m) => (
        <div key={m.source} className="health-mem-missing" data-mem-missing={m.source}>
          couldn’t check {HEALTH_MEM_SOURCE[m.source] || m.source}: {m.why}
        </div>
      ))}
    </div>
  );
};

/* "This PC": how much of the PC Domovoi may use, on the Windows install
 * (core /v1/admin/host-limits, domovoi/host_limits.py; DomovoiHost writes
 * it into .wslconfig). Shown only where DomovoiHost reports the PC. Each
 * limit is Automatic (the installer's share) or a slider inside the PC's
 * real bounds; it applies when Domovoi next restarts its Linux system. */
const healthLimitsWords = (lim, draft) => {
  const mem = draft.memory_gb;
  const notes = [];
  if (mem != null && mem < lim.warn_below_gb) {
    notes.push({ key: 'low', tone: 'warn',
                 text: `Under ${lim.warn_below_gb} GB the AI models, speech recognition and the rooms’ music may not all fit, and Domovoi gets slow.` });
  }
  const effective = mem != null ? mem : lim.memory_gb.default;
  if (effective != null && effective < lim.training_gb) {
    notes.push({ key: 'training', tone: 'idle',
                 text: `Training wake words needs ${lim.training_gb} GB.` });
  }
  return notes;
};

const HealthLimitSlider = ({ label, unit, bounds, auto, autoText, value, onAuto, onValue, id }) => (
  <div className="health-limit" data-limit={id}>
    <div className="health-limit-head">
      <span className="health-limit-label">{label}</span>
      <label className="health-limit-auto">
        <input type="checkbox" checked={auto} onChange={(e) => onAuto(e.target.checked)}/>
        {' '}automatic{autoText ? ` (${autoText})` : ''}
      </label>
    </div>
    {!auto && (
      <div className="config-slider">
        <div className="config-slider-track">
          <input type="range" min={bounds.min} max={bounds.max} step={1} value={value}
                 aria-label={label} aria-valuetext={`${value} ${unit}`}
                 onChange={(e) => onValue(Number(e.target.value))}/>
          <div className="config-slider-ends">
            <span>{bounds.min} {unit}</span>
            <span>{bounds.max} {unit}</span>
          </div>
        </div>
        <span className="health-limit-value mono">{value} {unit}</span>
      </div>
    )}
  </div>
);

/* Memory use (1.6.0, domovoi/smart_memory.py): one admin-only choice, the
 * household's learned talking hours (they say when people are home, so
 * admins only), and "using X GB now, up to Y GB" (the tray's figure:
 * MemTotal - MemFree, file cache included, as Task Manager counts it). */
const HEALTH_MEMORY_USE_CHOICES = [
  { value: 'smart', label: 'Smart (recommended)',
    text: 'Domovoi keeps its AI ready during the hours your household usually talks to it, and frees the memory at other times. The first answer after a quiet spell can take a few seconds longer.' },
  { value: 'always_ready', label: 'Always ready',
    text: 'AI models stay loaded all the time. Fastest answers; uses the most memory.' },
  { value: 'lowest', label: 'Lowest memory',
    text: 'AI models are freed a couple of minutes after each answer, and Domovoi can use a smaller model. Answers after a pause start more slowly.' },
];

const healthMemoryUseHours = (d) => {
  if (!d.learned) return `Still learning your household’s hours: using ${d.hours_text} for now.`;
  if (!(d.hours || []).length) {
    return 'Your household has no regular talking hours yet, so the AI models are freed after each quiet spell.';
  }
  return `Ready ${d.hours_text}.`;
};

const healthMemoryUseNumbers = (n) => {
  if (!n || !n.available) return null;
  return {
    head: `Using ${healthSize(n.in_use_bytes)} now, up to ${healthSize(n.up_to_bytes)}`
      + (n.pending_gb ? ` (${n.pending_gb} GB after the next restart).` : '.'),
    parts: `AI models ${healthSize(n.models_bytes)} (loaded now) · file cache ${healthSize(n.cache_bytes)} · the rest ${healthSize(n.rest_bytes)}`,
  };
};

const HealthMemoryUseCard = () => {
  const res = useApiObject('/api/models/memory-use', HEALTH_QUIET);
  const d = res.data;
  const [busy, setBusy] = React.useState(false);
  const [msg, setMsg] = React.useState(null);
  // The smaller tool model and the Windows ceiling are each OFFERED: a
  // question naming the size first, and nothing happens without a yes
  // (owner, 2026-12-04). The download is the Models page's own (POST
  // /api/models/pull, its progress from /api/models/jobs).
  const [ask, setAsk] = React.useState(null);   // 'download' | 'ceiling' | null
  const [pulling, setPulling] = React.useState(null);
  React.useEffect(() => {
    if (!pulling) return undefined;
    const t = setInterval(async () => {
      try {
        const j = await apiGet('/api/models/jobs', { quiet: true });
        const job = ((j && j.jobs) || []).find((x) => x.id === pulling.id);
        if (!job || job.status === 'done' || job.status === 'failed' || job.status === 'cancelled') {
          setPulling(null);
          setMsg(job && job.status === 'failed' ? `The download didn’t finish: ${job.error || 'Ollama refused it'}` : null);
          res.refresh();
        } else {
          setPulling({ ...pulling, pct: job.pct });
        }
      } catch { /* the next poll tries again */ }
    }, 2000);
    return () => clearInterval(t);
  }, [pulling && pulling.id]);
  if (!d || !d.mode) return null;
  const act = async (fn, done) => {
    setBusy(true); setMsg(null); setAsk(null);
    try { await fn(); if (done) setMsg(done); res.refresh(); }
    catch (e) { setMsg(`Not done: ${(e && e.message) || 'the server refused it'}`); }
    finally { setBusy(false); }
  };
  const download = () => act(async () => {
    const r = await apiPost('/api/models/pull', { model: (d.smaller_model || {}).model });
    if (r && r.job) setPulling({ id: r.job.id, pct: r.job.pct });
  });
  const useSmall = () => act(() => apiPost('/api/models/active', { role: 'tool', model: (d.smaller_model || {}).model }),
    'Saved · Domovoi now chooses what to do with the smaller model');
  const lowerCeiling = () => act(() => apiPost('/api/models/host-limits', {
    memory_gb: d.ceiling_offer.gb, processors: d.ceiling_offer.processors, restart_now: false,
  }), `Saved · ${d.ceiling_offer.gb} GB applies when Domovoi’s Linux system next starts`);
  const choose = async (mode) => {
    if (mode === d.mode || busy) return;
    setBusy(true); setMsg(null);
    try {
      await apiPost('/api/models/memory-use', { mode });
      setMsg('Saved · it applies now');
      res.refresh();
    } catch (e) {
      setMsg(`Not saved: ${(e && e.message) || 'the server refused it'}`);
    } finally { setBusy(false); }
  };
  const numbers = healthMemoryUseNumbers(d.numbers);
  const small = d.smaller_model || {};
  return (
    <div data-health-part="memory-use" data-settings-mark="memory-use">
      <Card title="Memory use">
        <div className="health-limits" data-memory-use="card">
          {numbers && (
            <>
              <p className="health-mem-note" data-memory-use="numbers">{numbers.head}</p>
              <div className="health-mem-facts" data-memory-use="parts">{numbers.parts}</div>
              <div className="health-mem-facts">
                The limit isn’t taken up front. Domovoi grows toward it only while it needs to, and gives memory back.
              </div>
            </>
          )}
          {HEALTH_MEMORY_USE_CHOICES.map((c) => (
            <label key={c.value} className={`internet-choice${d.mode === c.value ? ' on' : ''}`} data-memory-use-choice={c.value}
                   style={{ display: 'flex', gap: 10, alignItems: 'flex-start', padding: '9px 0',
                            borderTop: '1px solid var(--border-soft)', cursor: busy ? 'default' : 'pointer' }}>
              <input type="radio" name="memory-use" value={c.value} disabled={busy}
                     checked={d.mode === c.value} onChange={() => choose(c.value)}/>
              <span>
                <span style={{ fontWeight: 600, fontSize: 13 }}>{c.label}</span>
                <span style={{ display: 'block', fontSize: 12, color: 'var(--fg-muted)' }}>{c.text}</span>
              </span>
            </label>
          ))}
          {d.mode === 'smart' && (
            <div className="health-mem-facts" data-memory-use="hours">{healthMemoryUseHours(d)}</div>
          )}
          {d.mode === 'lowest' && !small.in_use && small.installed === true && (
            <div className="health-mem-facts" data-memory-use="small-model">
              A smaller model for choosing what to do ({small.model}) is on this server.{' '}
              <Button type="button" disabled={busy} data-memory-use-action="use-small" onClick={useSmall}>
                Use the smaller model</Button>
            </div>
          )}
          {d.mode === 'lowest' && !small.in_use && small.installed === false && !pulling && (
            <div className="health-mem-facts" data-memory-use="small-model-missing">
              A smaller model for choosing what to do ({small.model}
              {small.download_gb ? `, about ${small.download_gb} GB` : ''}) uses less memory, and it isn’t on
              this server.{' '}
              {small.internet_off
                ? 'Downloading it needs the internet, which is turned off in Settings → Privacy → Internet.'
                : ask !== 'download' && (
                  <Button type="button" disabled={busy} data-memory-use-action="offer-download"
                          onClick={() => setAsk('download')}>Download it…</Button>
                )}
            </div>
          )}
          {ask === 'download' && (
            <div className="health-mem-facts" data-memory-use="confirm-download">
              Download {small.model}{small.download_gb ? ` (about ${small.download_gb} GB)` : ''} now? Domovoi
              keeps the model it has until you choose to use the smaller one.{' '}
              <Button variant="primary" type="button" disabled={busy} data-memory-use-action="download"
                      onClick={download}>Yes, download it</Button>{' '}
              <Button type="button" disabled={busy} onClick={() => setAsk(null)}>Not now</Button>
            </div>
          )}
          {pulling && (
            <div className="health-mem-facts" data-memory-use="downloading">
              Downloading {small.model}{pulling.pct != null ? ` · ${Math.round(pulling.pct)}%` : ''}…
            </div>
          )}
          {d.mode === 'lowest' && d.ceiling_offer && d.ceiling_offer.available && ask !== 'ceiling' && (
            <div className="health-mem-facts" data-memory-use="ceiling-offer">
              Domovoi may use up to {d.ceiling_offer.current_gb} GB of this PC now.{' '}
              <Button type="button" disabled={busy} data-memory-use-action="offer-ceiling"
                      onClick={() => setAsk('ceiling')}>Lower it to {d.ceiling_offer.gb} GB…</Button>
            </div>
          )}
          {ask === 'ceiling' && d.ceiling_offer && (
            <div className="health-mem-facts" data-memory-use="confirm-ceiling">
              Lower Domovoi’s limit to {d.ceiling_offer.gb} GB? Training wake words needs{' '}
              {d.ceiling_offer.training_gb || 24} GB, and bigger AI models need more than {d.ceiling_offer.gb} GB,
              so they may not fit. It applies when Domovoi’s Linux system next starts: when Windows restarts,
              or with “Restart Domovoi now” under This PC.{' '}
              <Button variant="primary" type="button" disabled={busy} data-memory-use-action="ceiling"
                      onClick={lowerCeiling}>Yes, lower it</Button>{' '}
              <Button type="button" disabled={busy} onClick={() => setAsk(null)}>Not now</Button>
            </div>
          )}
          {d.mode === 'lowest' && (
            <div className="health-mem-facts">Training a wake word still needs about 24 GB while it runs.</div>
          )}
          {d.training_borrowing && (
            <div className="health-mem-facts" data-memory-use="training">
              A wake word is training: the AI models make room for it until it finishes.
            </div>
          )}
          {msg && <div className="health-mem-facts" data-memory-use="msg">{msg}</div>}
        </div>
      </Card>
    </div>
  );
};

const HealthLimitsCard = () => {
  const lim = useApiObject('/api/models/host-limits', HEALTH_QUIET);
  const d = lim.data;
  const [draft, setDraft] = React.useState(null);
  const [busy, setBusy] = React.useState(false);
  const [msg, setMsg] = React.useState(null);
  const [confirm, setConfirm] = React.useState(false);
  // What this page last saved: DomovoiHost reports it as `chosen` only once
  // it has read the request (within 30 s), and the core's own copy
  // (`requested`) until then, so a Restart right after a Save never sends
  // the old values back.
  const [sent, setSent] = React.useState(null);
  if (!d || !d.available) return null;
  const saved = sent || d.requested || { memory_gb: d.memory_gb.chosen, processors: d.processors.chosen };
  const cur = draft || saved;
  const changed = cur.memory_gb !== saved.memory_gb || cur.processors !== saved.processors;
  const send = async (body, restart) => {
    setBusy(true); setMsg(null);
    try {
      const limits = { memory_gb: body.memory_gb, processors: body.processors };
      await apiPost('/api/models/host-limits', { ...limits, restart_now: !!restart });
      setSent(limits); setDraft(null); setConfirm(false);
      setMsg(restart ? 'Restarting Domovoi so it starts with its new limits · back in a couple of minutes'
        : 'Saved · it applies when Domovoi next restarts');
      lim.refresh();
    } catch (e) {
      setMsg(`Not saved: ${(e && e.message) || 'the server refused it'}`);
    } finally { setBusy(false); }
  };
  const memDefault = d.memory_gb.default;
  const running = d.running || {};
  const notes = healthLimitsWords(d, cur);
  return (
    <div data-health-part="pc" data-settings-mark="pc">
      <Card title="This PC">
        <div className="health-limits" data-health-limits="card">
          <p className="health-mem-note">
            This PC has {d.ram_gb} GB of memory and {d.logical_processors} processor cores. Domovoi
            may use up to:
          </p>
          <HealthLimitSlider id="memory" label="Memory" unit="GB" bounds={d.memory_gb}
            auto={cur.memory_gb == null} autoText={memDefault != null ? `${memDefault} GB` : ''}
            value={cur.memory_gb != null ? cur.memory_gb : (memDefault || d.memory_gb.min)}
            onAuto={(a) => setDraft({ ...cur, memory_gb: a ? null : (memDefault || d.memory_gb.min) })}
            onValue={(v) => setDraft({ ...cur, memory_gb: v })}/>
          <HealthLimitSlider id="processors" label="Processor cores" unit="cores" bounds={d.processors}
            auto={cur.processors == null} autoText={`all ${d.logical_processors}`}
            value={cur.processors != null ? cur.processors : d.processors.max}
            onAuto={(a) => setDraft({ ...cur, processors: a ? null : d.processors.max })}
            onValue={(v) => setDraft({ ...cur, processors: v })}/>
          {notes.map((n) => (
            <div key={n.key} className={n.tone === 'warn' ? 'health-mem-missing' : 'health-mem-facts'}
                 data-limit-note={n.key}>{n.text}</div>
          ))}
          <div className="health-mem-facts">
            The new limits apply when Domovoi next restarts: when this PC restarts, or now with
            “Restart Domovoi now” (Domovoi is offline for a couple of minutes).
          </div>
          {d.pending && (
            <div className="health-mem-facts" data-limit-state="pending">
              Domovoi still runs on {running.memory_gb != null ? `${running.memory_gb} GB` : 'its old memory'}
              {running.processors ? ` and ${running.processors} cores` : ''} until it restarts.
            </div>
          )}
          {d.waiting_for_host && (
            <div className="health-mem-facts" data-limit-state="waiting">
              Saved · Domovoi’s Windows side picks it up within a minute.
            </div>
          )}
          {d.request === 'invalid' && (
            <div className="health-mem-missing" data-limit-state="refused">
              Domovoi’s Windows side refused the last change{d.request_problem ? `: ${d.request_problem}` : ''}.
            </div>
          )}
          {d.restart === 'busy' && (
            <div className="health-mem-facts" data-limit-state="restart-busy">
              An update or restart of Domovoi is running · the restart for the new limits follows once it has finished.
            </div>
          )}
          {d.restart === 'failed' && (
            <div className="health-mem-missing" data-limit-state="restart-failed">
              The last restart for new limits didn’t finish · Save logs from the tray icon says why.
            </div>
          )}
          {msg && <div className="health-mem-facts" data-limit-state="msg">{msg}</div>}
          <div className="health-limits-actions">
            <Button variant="primary" type="button" disabled={!changed || busy} data-limit-action="save"
                    onClick={() => send(cur, false)}>Save</Button>
            {(d.pending || changed) && !confirm && (
              <Button type="button" disabled={busy} data-limit-action="restart"
                      onClick={() => setConfirm(true)}>Restart Domovoi now</Button>
            )}
            {confirm && (
              <>
                <Button variant="primary" type="button" disabled={busy} data-limit-action="confirm"
                        onClick={() => send(cur, true)}>Yes, restart (offline a couple of minutes)</Button>
                <Button type="button" disabled={busy} data-limit-action="cancel"
                        onClick={() => setConfirm(false)}>Cancel</Button>
              </>
            )}
          </div>
        </div>
      </Card>
    </div>
  );
};

/* "This is the house now" (admin only, and only while this house is marked as
 * a copy of another on this machine): a house moved by copying its data
 * folder, the old one left in place, is taken for a copy, so its plugins
 * started new empty servers. Once the old folder is gone an admin says so
 * here (POST /api/docker-names/copy/clear, security tier at both hops); the
 * core refuses while the other house is still there, and the button is
 * hidden then. Plugins decide again at their next start. Drawn at all only
 * when GET /api/docker-names/copy says `marked`. */
const HealthHouseNowCard = () => {
  const r = useApiObject('/api/docker-names/copy', HEALTH_QUIET);
  const [busy, setBusy] = React.useState(false);
  const [done, setDone] = React.useState(null);
  const [err, setErr] = React.useState(null);
  const d = r.data;
  if (!done && !(d && d.marked)) return null;
  const where = d && d.folder ? d.folder : null;
  const cantLook = !!(d && d.cant_look);
  const still = !!(d && d.original_here === true) && !cantLook;
  const open = !!(d && d.open_question);
  const clear = async () => {
    if (!await askConfirm(
      'Make this the house now?\n\nPlugins that started new, empty servers because this house ' +
      'looked like a copy may take their existing servers back the next time Domovoi starts. ' +
      'If the other copy is still running somewhere, both would use the same plugin servers, ' +
      'and removing a plugin in one could delete the other\u2019s data.' +
      (where ? '' : '\n\nDomovoi did not record where the other house is, so it cannot check ' +
        'that it is gone. Make sure it is.'),
      { confirmLabel: 'Yes, this is the house now' })) return;
    setBusy(true); setErr(null);
    try {
      setDone(await apiPost('/api/docker-names/copy/clear', {}));
      r.refresh();
    } catch (e) {
      setErr((e && e.message) || 'Domovoi refused it');
    } finally { setBusy(false); }
  };
  return (
    <div data-settings-mark="house-now" data-health-house-now="card">
      <Card title="This is the house now">
        <div className="health-limits">
          {done ? (
            <div className="health-mem-facts" data-house-now="done" role="status">
              Done: this house is no longer marked as a copy
              {done.cleared ? ` (${done.cleared} plugin ${done.cleared === 1 ? 'choice' : 'choices'} cleared)` : ''}.
              {' '}Restart Domovoi for plugins to take their servers back (<a className="home-link"
                href="#settings/about">Settings, About &amp; updates</a>).
            </div>
          ) : (
            <>
              <p className="health-mem-note">
                Domovoi found this house’s data folder is a copy of another house on this machine
                {where ? ` (in ${where})` : ''}, so it gave this house its own identity and its
                plugins started new, empty servers instead of using the existing ones.
              </p>
              {cantLook ? (
                <div className="health-mem-missing" data-house-now="cant-look">
                  Domovoi can’t look into {where}{d.cant_look_why ? ` (${d.cant_look_why})` : ''},
                  so it can’t tell whether the other house is still there. Remove or rename that
                  folder, or let this house read it, then come back here.
                </div>
              ) : still ? (
                <div className="health-mem-missing" data-house-now="still-there">
                  The other house is still in {where}. Remove or rename that folder first: while
                  both exist, letting this house use those servers would share them with the other
                  house, and uninstalling a plugin in one could delete the other’s data.
                </div>
              ) : open ? (
                <div className="health-mem-missing" data-house-now="open-question">
                  Domovoi can’t yet tell whether this house is a copy of another one (see the
                  lines above). Settle that first.
                </div>
              ) : (
                <>
                  <p className="health-mem-facts">
                    If you moved this house and the old folder is gone, press below: plugins may
                    then take their existing servers back the next time Domovoi starts.
                  </p>
                  <div className="health-limits-actions">
                    <Button variant="primary" type="button" disabled={busy}
                            data-house-now-action="clear" onClick={clear}>This is the house now</Button>
                  </div>
                </>
              )}
              {err && <div className="health-mem-missing" data-house-now="error">{err}</div>}
            </>
          )}
        </div>
      </Card>
    </div>
  );
};

/* Recent problems (admin only): the last warnings and errors the web and
 * the core logged, newest first (GET /api/health/recent-problems,
 * web/backend/api/recent_problems.py). A security-tier read: the admin's
 * sign-in in this tab (the cookie alone gets 403), never before setup, so
 * the panel isn't drawn on an unclaimed box. In memory only, redacted like the
 * log file, forgotten on a restart. Copy writes them as plain text, one
 * line each, for a forum post or a bug report. A line said again is one
 * line (2026-11-29): "×37, last just now" beside it, and Copy adds
 * " (×37 since <first>)", worded as the server's as_text. */
const healthProblemCount = (l) => (l && Number.isInteger(l.count) && l.count > 1 ? l.count : 1);
const healthProblemRepeat = (l) => {
  const n = healthProblemCount(l);
  if (n < 2) return '';
  return l.first_at ? ` (×${n} since ${l.first_at})` : ` (×${n})`;
};
const healthProblemsText = (lines) => (lines || [])
  .map((l) => `${l.at} ${l.process} ${l.level} ${l.logger}: ${l.message}${healthProblemRepeat(l)}`).join('\n');

const HEALTH_PROBLEM_LEVEL = { WARNING: 'warning', ERROR: 'error', CRITICAL: 'critical' };

const HealthRecentProblems = () => {
  const r = useApiObject('/api/health/recent-problems', HEALTH_QUIET);
  const [copied, setCopied] = React.useState(null);
  const lines = (r.data && Array.isArray(r.data.lines)) ? r.data.lines : [];
  const copy = async () => {
    const ok = await copyToClipboard(healthProblemsText(lines));
    setCopied(ok ? 'copied' : 'copy failed · select the lines and copy them');
  };
  const refresh = () => { setCopied(null); r.refresh(); };
  const coreMissing = r.data && r.data.core && r.data.core !== 'ok';
  return (
    <div data-settings-mark="problems" data-health-recent="card">
      <Card title="Recent problems" sub="warnings and errors since Domovoi last started · newest first">
        <div className="health-problems" data-health-problems={lines.length}>
          <div className="health-problems-actions">
            <Button type="button" icon="refresh-cw" onClick={refresh} disabled={r.loading}
                    data-problems-action="refresh">refresh</Button>
            {lines.length > 0 && (
              <Button type="button" icon="copy" onClick={copy} data-problems-action="copy">copy</Button>
            )}
            {copied && <span className="health-mem-facts" role="status">{copied}</span>}
          </div>
          {r.data && r.data.outside_refused_at && (
            <div className="health-mem-facts" data-problems-outside="1">
              Someone reached your house from outside your home network and was asked to sign in
              {' · last '}{relTime(r.data.outside_refused_at)}
            </div>
          )}
          {coreMissing && (
            <div className="health-mem-missing" data-problems-core={r.data.core}>
              {r.data.core === 'unreachable'
                ? 'the core isn’t answering · only the dashboard’s own lines are here'
                : 'the core didn’t share its lines · only the dashboard’s own are here'}
            </div>
          )}
          {r.data == null && r.error != null && !r.loading && (
            <div className="health-mem-missing" data-problems-error={r.error.status || 1}>
              {r.error.status === 401 || r.error.status === 403
                ? 'sign in again in this tab to read them' : 'couldn’t read them'}
            </div>
          )}
          {r.data != null && lines.length === 0 && (
            <div className="health-mem-facts" data-problems-empty="1">nothing to show</div>
          )}
          {lines.length > 0 && (
            <ul className="health-problems-list">
              {lines.map((l, i) => (
                <li key={`${l.at}-${l.process}-${i}`} className="health-problem" data-level={l.level}
                    data-process={l.process} data-count={healthProblemCount(l)}>
                  <span className="health-problem-meta mono">
                    {healthProblemCount(l) > 1
                      ? <span title={`first ${l.first_at || l.at} · last ${l.last_at || l.at}`}
                              data-problem-repeat={healthProblemCount(l)}>
                          {`×${healthProblemCount(l)}, last ${relTime(l.last_at || l.at)}`}
                        </span>
                      : <span title={l.at}>{relTime(l.at)}</span>}
                    {' · '}{l.process}
                    {' · '}{HEALTH_PROBLEM_LEVEL[l.level] || String(l.level || '').toLowerCase()}
                  </span>
                  <span className="health-problem-msg mono">{l.logger}: {l.message}</span>
                </li>
              ))}
            </ul>
          )}
        </div>
      </Card>
    </div>
  );
};

/* "Is my house OK?" (1.6.0, GET /api/house-check): the server's one
 * sentence (the one Home's card and the voice lead with), then the checks
 * only the server can make that the parts below don't already show:
 * recent freezes, an update waiting, Friend Houses and the last backup.
 * A problem the sentence counts but no part below lists (the disk for
 * someone not signed in, the voice models) gets its row here too.
 * The server follows "Who sees problems" itself; this card only shows on
 * the page's full view (an admin, or "everyone"). */
const HEALTH_HOUSE_ONLY = ['server', 'update', 'friend_houses', 'backup', 'docker_names',
  'memory_limit', 'unsaved_settings', 'lost_settings', 'held_copy', 'ai_engine'];
/* The page's own rows that say the same thing as a server check. */
const HEALTH_HOUSE_SAME_AS = {
  speech: ['stt'], disk: ['disk'], rooms: ['offline', 'waiting'],
  containers: ['containers'], voice_models: [],
};
/* `problems`: the problem rows the page lists below. `admin`: the disk's
 * link goes to a page only the admin can free space from. */
const healthHouseRows = (doc, { problems = [], admin = false } = {}) => {
  const checks = doc && Array.isArray(doc.checks) ? doc.checks : [];
  const listed = new Set(problems.map((p) => p.key));
  const unlisted = (c) => (c.tone === 'err' || c.tone === 'warn')
    && !!HEALTH_HOUSE_SAME_AS[c.key] && !HEALTH_HOUSE_SAME_AS[c.key].some((k) => listed.has(k));
  return checks.filter((c) => c && (HEALTH_HOUSE_ONLY.includes(c.key) || unlisted(c))).map((c) => {
    const link = admin || c.key !== 'disk';
    return {
      key: `house-${c.key}`, label: c.label, text: c.text, at: c.at || null,
      tone: c.tone === 'info' ? 'brand' : c.tone,
      fix: (link && c.fix) || null, fixLabel: (link && c.fix_label) || null,
      dismiss: c.key === 'lost_settings',
    };
  });
};
/* The one row an admin puts away: settings that are on again after a restart
 * that couldn't keep them off. */
const HealthDismissLost = () => {
  const [gone, setGone] = React.useState(false);
  const [failed, setFailed] = React.useState(false);
  if (gone) return <span className="health-fix">dismissed</span>;
  return (
    <button type="button" className="home-link health-fix health-dismiss-lost"
            onClick={async () => {
              try {
                const res = await apiPost('/api/config/held-off/dismiss', {});
                if (res && res.left && res.left.length) setFailed(true); else setGone(true);
              } catch { setFailed(true); }
            }}>
      {failed ? 'try dismiss again' : 'dismiss'}
    </button>
  );
};
/* What the Health header counts: the page's own problems, plus the house
 * check's that no row below shows (a freeze, a backup, Friend Houses), so
 * the header never says "fine" above an orange line. */
const healthAttentionCount = (problems, doc) => {
  const dbSaid = problems.some((c) => c.key === 'db' || c.key === 'core');
  const extra = healthHouseRows(doc, { problems }).filter((c) => (c.tone === 'err' || c.tone === 'warn')
    && !(c.key === 'house-server' && dbSaid)).length;
  const total = problems.length + extra;
  return total || (doc && Number(doc.attention)) || 0;
};
const HealthHouseCheck = ({ doc, problems, admin }) => {
  if (!doc || typeof doc.summary !== 'string' || doc.ok == null) return null;
  const rows = healthHouseRows(doc, { problems, admin });
  const tone = doc.ok ? 'ok' : ((doc.checks || []).some((c) => c && c.tone === 'err') ? 'err' : 'warn');
  return (
    <div data-health-part="house" data-settings-mark="house">
      <Card title="is my house OK?">
        <div className="health-summary-line" data-house-ok={doc.ok ? '1' : '0'}>
          <StatusDot tone={tone}/>
          <span>{doc.summary}</span>
        </div>
        {rows.length > 0 && (
          <div className="health-rows">
            {rows.map((c) => <HealthRow key={c.key} c={c}/>)}
          </div>
        )}
      </Card>
    </div>
  );
};

/* Freezes and restarts (#settings/health/freezes): when, how long, what was
 * running, how many this week and what to do. An admin's sign-in reads it
 * (the stack names the code that was running). */
const HEALTH_FREEZE_ADVICE = 'One freeze is usually a busy or slow disk, often during a big copy or backup. '
  + 'If it happens again, check that the server’s disk isn’t almost full or failing, then use Report a problem in Help.';
const healthFreezeError = (error) => {
  const status = error && error.status;
  if (status === 401 || status === 403) return { text: 'Sign in again as the admin to see the details.', signIn: true };
  return { text: 'The details couldn’t be read right now.', detail: error && error.message };
};
const HealthFreeze = ({ f }) => (
  <div className="health-freeze" data-freeze-kind={f.kind}>
    <div>
      {f.title}
      <span className="health-when mono"> · {new Date(f.at).toLocaleString()}</span>
    </div>
    <details className="health-freeze-details">
      <summary className="ctr-hint">details</summary>
      <div className="ctr-hint">{f.reason}</div>
      {f.stack && f.stack.length > 0 ? (
        <React.Fragment>
          <div className="ctr-hint">What was running ({f.stack_of}), the newest step first:</div>
          <pre className="health-freeze-stack mono">
            {f.stack.map((s) => (s.code ? `${s.where}\n    ${s.code}` : s.where)).join('\n')}
          </pre>
        </React.Fragment>
      ) : f.kind !== 'stall' && <div className="ctr-hint">Nothing about what was running was recorded.</div>}
      {(f.machine || []).map((line, i) => <div key={i} className="ctr-hint mono">{line}</div>)}
      {f.disk && f.disk.length > 0 && (
        <div data-freeze-disk="true">
          <div className="ctr-hint">What was using the disk:</div>
          {f.disk.map((line, i) => <div key={i} className="ctr-hint mono">{line}</div>)}
        </div>
      )}
    </details>
  </div>
);
const HealthFreezesList = ({ doc }) => {
  // Restarts and freezes, with the slow spells that ended by themselves.
  const list = [...((doc && doc.freezes) || []), ...((doc && doc.stalls) || [])]
    .sort((a, b) => new Date(b.at) - new Date(a.at));
  if (!list.length) return <div className="ctr-hint">Domovoi hasn’t frozen or had to restart itself.</div>;
  const week = doc.week_count || 0;
  return (
    <React.Fragment>
      <div data-freeze-week={week}>
        {week ? `${healthPlural(week, 'time', 'times')} in the last week.`
          : (doc.stalls || []).length ? 'No restarts in the last week.' : 'None in the last week.'}
      </div>
      {list.map((f, i) => <HealthFreeze key={`${f.at}-${i}`} f={f}/>)}
      <div className="ctr-hint">{HEALTH_FREEZE_ADVICE}</div>
    </React.Fragment>
  );
};
const HealthFreezes = ({ unclaimed }) => {
  const r = useApiObject(unclaimed ? null : '/api/health/freezes', { quiet: true, refetchOnAuth: true });
  const failed = !unclaimed && r.data == null && r.error != null ? healthFreezeError(r.error) : null;
  return (
    <div data-health-part="freezes" data-settings-mark="freezes">
      <Card title="freezes and restarts" padded>
        {unclaimed && <div className="ctr-hint">Set an admin password to see the details here.</div>}
        {failed && (
          <div className="ctr-hint">
            {failed.text}{' '}
            {failed.signIn && (
              <button type="button" className="home-link"
                      onClick={() => { try { Auth.requestLogin(); } catch { /* no auth module */ } }}>sign in</button>
            )}
            {failed.detail && <details><summary>details</summary>{failed.detail}</details>}
          </div>
        )}
        {r.data && <HealthFreezesList doc={r.data}/>}
      </Card>
    </div>
  );
};

const HealthRow = ({ c }) => {
  const problem = c.tone === 'err' || c.tone === 'warn';
  const [open, setOpen] = React.useState(false);
  return (
    <div className={`health-row${problem ? ' health-row-problem' : ''}`} data-check={c.key} data-tone={c.tone}>
      <StatusDot tone={c.tone}/>
      <span className="health-label">{c.label}</span>
      <span className="health-text">
        {c.text}
        {c.at && <span className="health-when mono"> · {relTime(c.at)}</span>}
        {c.sub && <span className="health-row-sub" data-health-sub={c.key}>{c.sub}</span>}
        {problem && c.items && c.items.length > 1 && (
          <span className="health-items">
            {c.items.map((it, i) => (
              <React.Fragment key={`${it.name}-${i}`}>
                {i > 0 && ', '}<a href={it.href} className="home-link">{it.name}</a>
              </React.Fragment>
            ))}
          </span>
        )}
      </span>
      {problem && c.fix && (
        <a className="home-link health-fix" href={c.fix}>open {c.fixLabel || 'it'}</a>
      )}
      {c.dismiss && <HealthDismissLost/>}
      {c.coreDown && <span className="health-fix"><CoreRestart/></span>}
      {c.memory && (
        <button type="button" className="home-link health-fix health-mem-toggle" aria-expanded={open}
                onClick={() => setOpen((o) => !o)}>
          {open ? 'hide details' : 'what uses it'}
        </button>
      )}
      {c.memory && open && <HealthMemoryDetail mem={c.memory}/>}
    </div>
  );
};

const HealthPanel = ({ marks = [] }) => {
  const [, force] = React.useReducer((n) => n + 1, 0);
  React.useEffect(() => {
    if (typeof Auth === 'undefined') return undefined;
    try {
      const off = Auth.subscribe(force);
      if (!Auth.status && Auth.refreshStatus) Auth.refreshStatus();
      return off;
    } catch { return undefined; }
  }, []);
  const viewer = healthViewer();
  const admin = viewer.isAdmin;
  const shared = useSharedScreen();

  const cfg = useApiObject('/api/config', HEALTH_QUIET);
  const health = useApiObject('/api/health', HEALTH_QUIET);
  const guest = viewer.known && !viewer.unclaimed && !viewer.paired && !viewer.isAdmin;
  const sats = useApiObject(guest ? null : '/api/satellites', { eventTypes: HEALTH_ROOM_EVENTS, quiet: true });
  // The rooms' display names (GET /api/rooms), for the rows that name a room.
  const roomsDoc = useApiObject(guest ? null : '/api/rooms', { eventTypes: HEALTH_ROOM_EVENTS, quiet: true });
  const plugins = useApiObject('/api/plugins', { eventTypes: ['plugins.changed'], quiet: true });
  // A household read since security review round 7: quiet, so a guest's
  // 401 opens nothing.
  const acq = useApiObject('/api/acquisitions?status=pending&limit=100',
                           { eventTypes: ['acquisitions.changed'], quiet: true });
  const approvals = useApiObject(admin ? '/api/satellites/approvals' : null, HEALTH_QUIET);
  const pending = useApiObject(admin ? '/api/satellites/pending' : null,
                               { eventTypes: ['satellites.pending.changed'], quiet: true });
  const version = useApiObject(admin ? '/api/config/version' : null, HEALTH_QUIET);
  const hardware = useApiObject(admin ? '/api/models/hardware' : null, HEALTH_QUIET);
  const internet = useApiObject(admin ? '/api/config/internet' : null, HEALTH_QUIET);
  // "Is my house OK?": read here so the header can count it.
  const houseCheck = useApiObject(guest ? null : '/api/house-check', { quiet: true, refetchOnAuth: true });
  // Read once per visit, not polled: the core looks at Docker and every
  // process for it (bounded, cached 15 s there).
  const memory = useApiObject(admin ? '/api/models/memory' : null, HEALTH_QUIET);
  const phoneApp = useApiObject(admin ? '/api/satellites/android-app' : null, HEALTH_QUIET);
  const m = useCtrModel();

  // Browser-side plugin errors (index.html's pipeline): re-render on news.
  React.useEffect(() => {
    const pe = window.DomovoiPluginErrors;
    if (!pe || !pe.subscribe) return undefined;
    return pe.subscribe(force);
  }, []);
  React.useEffect(() => {
    const hidden = () => { try { return document.hidden; } catch { return false; } };
    const t = setInterval(() => {
      if (hidden()) return;
      cfg.refresh();
      houseCheck.refresh();
      if (admin) { approvals.refresh(); version.refresh(); }
    }, HEALTH_POLL_MS);
    // Drawn again each time too: an answer that stops coming gets old.
    const fast = setInterval(() => { if (!hidden()) { health.refresh(); force(); } }, HEALTH_SERVER_POLL_MS);
    // Back on the page (another tab, a phone waking): read the server rows now.
    const onShow = () => { if (!hidden()) health.refresh(); };
    try { document.addEventListener('visibilitychange', onShow); } catch { /* no document */ }
    return () => {
      clearInterval(t); clearInterval(fast);
      try { document.removeEventListener('visibilitychange', onShow); } catch { /* no document */ }
    };
  }, [admin]);

  const house = (viewer.paired || admin) ? houseCheck.data : null;
  // When the last fresh answer came. A failed read keeps the last one on
  // screen (useApiObject), which must not pass for how things are now.
  const heard = React.useRef({ data: null, at: null });
  if (health.data && !health.error && heard.current.data !== health.data) {
    heard.current = { data: health.data, at: Date.now() };
  }
  const oldSince = health.data && heard.current.at
    && (health.error || Date.now() - heard.current.at > HEALTH_OLD_MS) ? heard.current.at : null;
  const checks = healthChecks({
    oldSince,
    viewer, health: healthWithSignedIn(health.data, house), rooms: sats.data, roomNames: roomsDoc.data && roomsDoc.data.rooms,
    plugins: plugins.data,
    pluginErrors: (window.DomovoiPluginErrors && window.DomovoiPluginErrors._bySlug) || {},
    acq: acq.data, approvals: approvals.data, pending: pending.data,
    version: version.data, hardware: hardware.data, config: cfg.data, internet: internet.data,
    guard: m.s, memory: memory.data, phoneApp: phoneApp.data,
  });
  const visibility = (cfg.data && cfg.data.home_problems_visibility) || 'everyone';
  const audience = (!admin && !cfg.data && !cfg.error) ? 'none' : healthAudience({ viewer, visibility, shared });
  const own = checks.filter((c) => audience === 'all' || c.scope !== 'admin');
  const problems = own.filter((c) => c.tone === 'err' || c.tone === 'warn');
  const attention = healthAttentionCount(problems, house);
  const houseErr = !!(house && (house.checks || []).some((c) => c && c.tone === 'err'));

  // #settings/health/<part>: that part on screen, once per arrival.
  const mark = marks[0] || null;
  const markDone = React.useRef(null);
  React.useEffect(() => {
    if (!mark) { markDone.current = null; return; }
    if (markDone.current === mark) return;
    const raf = window.requestAnimationFrame || ((fn) => setTimeout(fn, 0));
    raf(() => {
      try {
        const want = mark === 'containers' && m.open.length ? 'incidents' : mark;
        const el = document.querySelector(`[data-settings-mark="${want}"]`)
          || document.querySelector(`[data-health-part="${mark}"]`);
        if (!el) return;
        markDone.current = mark;
        el.scrollIntoView({ block: 'start' });
      } catch { /* the part is still there; only the scroll is missing */ }
    });
  });

  // Reads that failed: say so, so a green row never hides a check that
  // couldn't run.
  const sources = [['server', health], ['rooms', guest ? null : sats], ['plugins', plugins], ['media requests', guest ? null : acq],
    ...(admin ? [['approvals', approvals], ['adoption', pending], ['updates', version], ['disk', hardware],
                 ['internet', internet], ['memory', memory]] : [])];
  const failed = sources.filter(([, r]) => r && !r.loading && r.data == null && r.error != null).map(([n]) => n);

  if (audience === 'none' || audience === 'summary') {
    return (
      <Card title="health" padded>
        <div className="health-summary" data-audience={audience}>
          {audience === 'summary' && attention
            ? `${healthPlural(attention, 'thing needs', 'things need')} the admin's attention`
            : audience === 'summary' ? 'nothing needs attention' : 'the admin sees the house’s health'}
        </div>
        <div className="ctr-hint">
          {shared ? 'this is a shared screen · an admin sees the details on their own device'
            : 'an admin sees the details when signed in'}
        </div>
      </Card>
    );
  }

  return (
    <div className="health-page">
      <CtrOpenPart m={m}/>
      <div className="health-summary-line" data-problems={attention}>
        <StatusDot tone={houseErr || problems.some((c) => c.tone === 'err') ? 'err' : attention ? 'warn' : 'ok'}/>
        <span>
          {attention ? `${healthPlural(attention, 'thing needs', 'things need')} attention`
            : 'everything checked looks fine'}
        </span>
        {failed.length > 0 && <span className="health-failed"> · couldn’t check {failed.join(', ')}</span>}
      </div>
      <ModelWaitingCard admin={admin}/>
      {!admin && viewer.known && (
        <div className="ctr-hint">
          sign in as the admin for every check, including updates, disk space, memory, and whether
          any rooms are waiting for approval ·{' '}
          <button type="button" className="home-link"
                  onClick={() => { try { Auth.requestLogin(); } catch { /* no auth module */ } }}>sign in</button>
        </div>
      )}
      {(viewer.paired || admin) && <HealthHouseCheck doc={house} problems={problems} admin={admin}/>}
      {HEALTH_PARTS.map((part) => {
        const rows = own.filter((c) => c.part === part.id);
        if (!rows.length && part.id !== 'containers') return null;
        return (
          <div key={part.id} data-health-part={part.id} data-settings-mark={part.id}>
            <Card title={part.label}>
              <div className="health-rows">
                {rows.map((c) => <HealthRow key={c.key} c={c}/>)}
              </div>
              {part.id === 'containers' && <CtrContainersPart m={m}/>}
            </Card>
            {part.id === 'containers' && <CtrBehindPart m={m}/>}
          </div>
        );
      })}
      {admin && <HealthFreezes unclaimed={!!viewer.unclaimed}/>}
      {admin && <HealthMemoryUseCard/>}
      {admin && <HealthLimitsCard/>}
      {/* Security tier (an admin's sign-in, 501 before setup): never before setup. */}
      {admin && !viewer.unclaimed && <HealthRecentProblems/>}
      {admin && !viewer.unclaimed && <HealthHouseNowCard/>}
      {m.toastNode}
    </div>
  );
};

// Settings shows a section for every panel registered here (settings.jsx
// settingsExtraSections): Health is System → Health.
window.DomovoiSettingsSections = window.DomovoiSettingsSections || {};
window.DomovoiSettingsSections.health = { Panel: HealthPanel };

Object.assign(window, { healthWithSignedIn, healthHouseRows, healthAttentionCount, HealthFreezes, HealthHouseCheck, healthChecks, healthProblems, healthAudience, healthViewer, healthSize, healthTrimWords,
  healthLimitsWords, healthProblemsText, HealthRecentProblems, HealthPanel });
