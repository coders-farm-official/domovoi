/* Models page — the model-management hub.
 *
 * One page, top-down:
 *   0. AI chat and questions — the household's AI switch (ai_features,
 *                         domovoi/ai_features.py). Off hides what only the
 *                         chat models use: their role rows, Installed and
 *                         Browse & install. Turning it on shows what it
 *                         downloads first, then pulls it (progress below).
 *   1. Hardware panel   — per-GPU VRAM/util/temp + CPU/RAM/disk. The
 *                         denominator for every fit badge.
 *   2. Active models    — Q&A / tool-routing / vision / speech-to-text role
 *                         slots, each with the current model + a switch
 *                         picker (restart badge where the tier needs it), and
 *                         for an Ollama role whether the model is installed,
 *                         with an inline Install (the catalog's pull job).
 *   3. Installed        — on-disk Ollama models, loaded-in-VRAM marker, delete.
 *   4. Browse & install — curated catalog cards (fit badge + install) and a
 *                         pull-by-name box; installs run as background jobs
 *                         with a live progress bar over the model_jobs bus.
 *                         The box shows its own downloads right under it,
 *                         and how each ended, until dismissed.
 *   5. STT catalog      — the Whisper size/compute set; select → whisper_model.
 *                         Headed by the recent speech timings line.
 *   6. TTS + wake       — folded-in summaries reusing the existing pages,
 *                         with links to their full management tabs.
 *
 * Fit badges are CONSERVATIVE, labeled estimates: model VRAM need vs. the
 * largest single GPU's free VRAM (a model loads on one GPU unless split).
 *
 * Conventions match the rest of the bundle: inline styles + CSS vars, the
 * data.js hooks, the components.jsx primitives, no emoji in chrome.
 */

/* ---- fit math -------------------------------------------------- */
/* All sizes in GB. `freeGb` = largest single GPU's free VRAM (or null when
 * no GPU is visible). `ramFreeGb` is the CPU-offload ceiling. Deliberately
 * cautious: "fits" leaves headroom for the KV cache / context growth. */
const _fitBadge = (estGb, freeGb, ramFreeGb) => {
  if (estGb == null) return { label: 'size unknown', tone: 'idle' };
  if (freeGb == null) return { label: `~${estGb} GB`, tone: 'idle' };
  if (estGb <= freeGb * 0.85) return { label: 'fits', tone: 'ok' };
  if (estGb <= freeGb) return { label: 'tight', tone: 'warn' };
  if (ramFreeGb != null && estGb <= freeGb + ramFreeGb)
    return { label: 'partly in memory', tone: 'warn' };
  return { label: "won't fit", tone: 'err' };
};

const _gb = (bytes) => (bytes == null ? null : bytes / (1024 * 1024 * 1024));
const _fmtGb = (gb) => (gb == null ? '—' : `${gb.toFixed(1)} GB`);

/* A labeled fit pill + an "estimate" hint on hover. */
const FitBadge = ({ estGb, hw }) => {
  const freeGb = hw ? hw.largestFreeGb : null;
  const b = _fitBadge(estGb, freeGb, hw ? hw.ramFreeGb : null);
  return (
    <span title={freeGb != null
      ? `estimate: needs about ${estGb ?? '?'} GB; the graphics card has ${freeGb.toFixed(1)} GB free`
      : "the model's size: Domovoi can't read a graphics card's memory on this server"}>
      <Pill tone={b.tone}>{b.label}</Pill>
    </span>
  );
};

/* ---- hardware panel ------------------------------------------- */

const _bar = (pct, tone) => (
  <div style={{ height: 6, borderRadius: 4, background: 'var(--border-soft)', overflow: 'hidden' }}>
    <div style={{ height: '100%', width: `${Math.max(0, Math.min(100, pct || 0))}%`,
                  background: `var(--${tone || 'brand'})`, transition: 'width .4s ease' }}/>
  </div>
);

const GpuCard = ({ g }) => {
  const usedGb = (g.mem_used_mb || 0) / 1024;
  const totalGb = (g.mem_total_mb || 0) / 1024;
  const memPct = totalGb ? (usedGb / totalGb) * 100 : 0;
  const hot = (g.temp_c || 0) >= 80;
  const busy = (g.util_pct || 0) >= 5;
  return (
    <div style={{ border: '1px solid var(--border)', borderRadius: 'var(--r-md)', padding: 12,
                  background: 'var(--card)', display: 'flex', flexDirection: 'column', gap: 8 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
        <Icon name="cpu" size={15}/>
        <span style={{ fontSize: 13, fontWeight: 600, flex: 1, overflow: 'hidden',
                       textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{g.name}</span>
        <Pill tone={busy ? 'live' : 'idle'} live={busy}>{g.util_pct}%</Pill>
      </div>
      <div>
        <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 11,
                      color: 'var(--fg-muted)', marginBottom: 4 }}>
          <span>graphics memory</span>
          <span className="mono">{usedGb.toFixed(1)} / {totalGb.toFixed(1)} GB</span>
        </div>
        {_bar(memPct, memPct > 90 ? 'err' : memPct > 70 ? 'warn' : 'brand')}
      </div>
      <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 11, color: 'var(--fg-muted)' }}>
        <span>free <span className="mono" style={{ color: 'var(--ok-ink)' }}>{(totalGb - usedGb).toFixed(1)} GB</span></span>
        <span style={{ color: hot ? 'var(--err-ink)' : 'var(--fg-muted)' }}>{g.temp_c}°C</span>
      </div>
    </div>
  );
};

/* On a Mac (the installer's Linux VM, host kind "mac") the readout is the
 * VM's, not the Mac's: the AI models and speech run on the Mac's graphics
 * chip, outside it (mac-installer Train 1 finding 13: "no graphics card"
 * and "4 threads, 6 GB" read as this Mac's hardware). Every other host is
 * unchanged. */
const HardwarePanel = ({ data, loading, onMac = false }) => {
  const gpus = (data && data.gpus) || [];
  const cpu = data && data.cpu;
  const ram = data && data.ram;
  const disk = data && data.disk;
  const sys = onMac ? 'Linux system ' : '';
  return (
    <Card title="Hardware" sub={onMac
      ? "Domovoi's Linux system on this Mac: its share of the processor and memory. The AI models and speech recognition run on the Mac's graphics chip, outside it."
      : 'What this server has free right now. Whether a model fits, below, is measured against it.'}>
      <div style={{ padding: 14, display: 'flex', flexDirection: 'column', gap: 12 }}>
        {loading && !data ? (
          <div style={{ fontSize: 12, color: 'var(--fg-muted)' }}>reading hardware…</div>
        ) : gpus.length === 0 && onMac ? (
          <div className="hw-mac-note" style={{ fontSize: 12, color: 'var(--fg-muted)' }}>
            The models run on this Mac's graphics chip, which shares the Mac's own memory, so the
            sizes below are only sizes: they aren't measured against this Mac.
          </div>
        ) : gpus.length === 0 ? (
          <div style={{ fontSize: 12, color: 'var(--fg-faint)' }}>
            {(data && data.other_gpu_note) ? `${data.other_gpu_note} ` : ''}Domovoi can't read a graphics card's memory on this server, so the models below show their size instead of whether they fit.
          </div>
        ) : (
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(230px, 1fr))', gap: 10 }}>
            {gpus.map((g, i) => <GpuCard key={i} g={g}/>)}
          </div>
        )}

        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(160px, 1fr))', gap: 10 }}>
          {cpu && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 5 }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 11, color: 'var(--fg-muted)' }}>
                <span>{sys}CPU{cpu.logical_cores ? ` · ${cpu.logical_cores} threads` : ''}</span>
                <span className="mono">{cpu.percent}%</span>
              </div>
              {_bar(cpu.percent, cpu.percent > 85 ? 'warn' : 'brand')}
            </div>
          )}
          {ram && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 5 }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 11, color: 'var(--fg-muted)' }}>
                <span>{sys}RAM</span>
                <span className="mono">{(ram.used_mb / 1024).toFixed(1)} / {(ram.total_mb / 1024).toFixed(0)} GB</span>
              </div>
              {_bar(ram.percent, ram.percent > 90 ? 'err' : ram.percent > 75 ? 'warn' : 'brand')}
            </div>
          )}
          {disk && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 5 }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 11, color: 'var(--fg-muted)' }}>
                <span>Model disk free</span>
                <span className="mono">{(disk.free_mb / 1024).toFixed(0)} GB free</span>
              </div>
              {_bar(disk.percent, disk.percent > 90 ? 'err' : disk.percent > 75 ? 'warn' : 'brand')}
            </div>
          )}
        </div>
      </div>
    </Card>
  );
};

/* ---- speech-to-text status ------------------------------------- */
/* Boot never stops on a Whisper that won't load: it drops to the CPU
 * fallback model, and failing that runs with no speech recognition at all
 * (satellites then hear a spoken "can't understand speech"). This says
 * which, from the `stt` block of /api/models/hardware, and stays out of
 * the way when the configured Whisper loaded. */
const _sttDesc = (m) => (m ? `${m.model} · ${m.device} · ${m.compute_type}` : '—');

const SttStatusBanner = ({ stt }) => {
  if (!stt || (stt.state !== 'fallback' && stt.state !== 'unavailable')) return null;
  const off = stt.state === 'unavailable';
  const c = stt.configured || {};
  const configured = { model: c.model, device: c.device, compute_type: c.compute_type_resolved };
  const detail = off ? stt.error : stt.fallback_reason;
  return (
    <div role="status"
         style={{ padding: '10px 14px', borderRadius: 'var(--r-md)', fontSize: 12, lineHeight: 1.5,
                  color: 'var(--fg)', background: off ? 'var(--err-soft)' : 'var(--warn-soft)',
                  border: `1px solid var(${off ? '--err' : '--warn'})` }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, fontWeight: 600, marginBottom: 4 }}>
        <Icon name="alert-triangle" size={14}/>
        {off ? 'speech recognition is off' : 'speech recognition is on its backup model'}
      </div>
      <div>
        {off
          ? <>The speech model didn't load when Domovoi started, so rooms can't be understood. Chosen: </>
          : <>The chosen speech model didn't load when Domovoi started; <span className="mono">{_sttDesc(stt.loaded)}</span> is
              listening instead. Chosen: </>}
        <span className="mono">{_sttDesc(configured)}</span>.
        {' '}Fix the Speech-to-text settings (Configuration → Advanced), then restart the Domovoi server.
      </div>
      {detail && (
        <details style={{ marginTop: 6 }}>
          <summary style={{ cursor: 'pointer', color: 'var(--fg-muted)' }}>what went wrong</summary>
          <pre className="mono" style={{ margin: '6px 0 0', whiteSpace: 'pre-wrap', fontSize: 11,
                                          color: 'var(--fg-muted)' }}>{detail}</pre>
        </details>
      )}
    </div>
  );
};

/* ---- speech on the Mac's graphics chip -------------------------- */
/* On a Mac whose install set up the speech service (mac-installer
 * PHASE8A-STT.md): which one hears the turns, and the household's switch.
 * Shown only there: the `engine` block exists only when the core has a
 * speech service, and the host is a Mac (no misleading control anywhere
 * else). Off = this Mac's processor, as on Windows. */
const SttEngineCard = ({ stt, onSet, hostKind }) => {
  const [busy, setBusy] = React.useState(false);
  const e = stt && stt.engine;
  if (!e || e.configured !== 'host' || hostKind !== 'mac') return null;
  const useHost = e.use_host !== false;
  let line;
  if (e.host_state === 'refused') line = 'The speech service address was refused, so this Mac’s processor hears every turn.';
  else if (!useHost) line = 'Off: this Mac’s processor hears every turn (a little slower).';
  else if (e.active === 'host') line = 'On: turns are heard on this Mac’s graphics chip.'
    + (e.shares_gpu && e.local_standby
      ? ' While the AI is answering, a request is heard on the processor instead, so it doesn’t wait.' : '')
    + (e.local_standby ? '' : ' The processor’s backup didn’t load, so there is no fallback.');
  else line = 'On, but the speech service isn’t answering: this Mac’s processor hears the turns until it does.';
  const run = async (v) => { setBusy(true); try { await onSet(v); } finally { setBusy(false); } };
  return (
    <Card title="Speech recognition on the graphics chip"
          sub={line}
          action={e.host_state === 'refused' ? null : useHost
            ? <Button icon="power" disabled={busy} onClick={() => run(false)}>turn off</Button>
            : <Button variant="primary" icon="power" disabled={busy} onClick={() => run(true)}>turn on</Button>}>
      {e.last_error && e.active !== 'host' && useHost && (
        <div style={{ padding: '10px 14px', fontSize: 12, color: 'var(--fg-muted)' }}>
          Last error: <span className="mono">{e.last_error}</span>
        </div>
      )}
    </Card>
  );
};

/* ---- recent speech timings ------------------------------------- */
/* One line under speech recognition: how long the recent voice turns
 * waited on Whisper, and from the end of speech to the first reply audio,
 * from /api/stats/latency (numbers only — the core's per-turn stage
 * timings). What makes a Whisper change (a smaller model, more threads)
 * a number here instead of a feeling. */
const _speechMs = (ms) => (ms == null ? '—'
  : ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(2)} s`);

const SpeechTimingsLine = ({ data, error, loading }) => {
  const muted = { fontSize: 12, color: 'var(--fg-muted)' };
  let body;
  if (error) {
    const detail = (error.detail && error.detail.detail) || error.message;
    body = <span style={muted}>unavailable{detail ? ` — ${detail}` : ''}</span>;
  } else if (loading && !data) {
    body = <span style={muted}>loading…</span>;
  } else if (!data || !data.turns) {
    body = <span style={muted}>no timed turns in the last 7 days</span>;
  } else {
    const st = data.stages || {};
    const stt = st.stt_ms || {};
    const total = st.total_ms || {};
    const w = data.whisper || {};
    const settingsSeen = (data.whisper_seen || []).length;
    // The summary reads at most `limit` turns; at the cap it is the latest
    // that many, not every turn of the week.
    const capped = data.limit && data.turns >= data.limit;
    body = (
      <span style={{ fontSize: 12, color: 'var(--fg-muted)', display: 'inline-flex',
                     flexWrap: 'wrap', columnGap: 8, rowGap: 2 }}>
        <span>{capped ? `latest ${data.turns} turns`
          : `${data.turns} ${data.turns === 1 ? 'turn' : 'turns'}, last 7 days`}</span>
        <span>·</span>
        <span title="time to turn speech into words, per turn: the typical turn (p50), then the slowest one in 20 (p95)">
          transcribe <span className="mono" style={{ color: 'var(--fg)' }}>{_speechMs(stt.p50)}</span>
          {' '}p50 · <span className="mono">{_speechMs(stt.p95)}</span> p95
        </span>
        <span>·</span>
        <span title="end of speech to the first reply audio — median">
          reply starts <span className="mono" style={{ color: 'var(--fg)' }}>{_speechMs(total.p50)}</span> p50
        </span>
        {w.model && (
          <React.Fragment>
            <span>·</span>
            <span className="mono">
              {w.model} · {w.device}{w.cpu_threads ? ` · ${w.cpu_threads} threads` : ''}
            </span>
          </React.Fragment>
        )}
        {settingsSeen > 1 && (
          <span title="the speech settings changed during these turns, so these numbers mix both">
            (mixes {settingsSeen} speech settings)
          </span>
        )}
      </span>
    );
  }
  return (
    <div style={{ display: 'flex', alignItems: 'baseline', gap: 10, padding: '9px 14px',
                  borderBottom: '1px solid var(--border-soft)', flexWrap: 'wrap' }}>
      <span style={{ fontSize: 11, fontWeight: 600, color: 'var(--fg-muted)', minWidth: 130 }}>
        recent speech timings
      </span>
      {body}
    </div>
  );
};

/* ---- active model rows ---------------------------------------- */

const ROLE_LABEL = { qa: 'Q&A', tool: 'Tool routing', vision: 'Vision', stt: 'Speech-to-text' };
const ROLE_SUB = {
  qa: "answers questions and chat, like 'tell me a joke'",
  tool: 'works out what a spoken command should do',
  vision: 'answers chat messages that carry pictures',
  stt: 'turns what is said in a room into words',
};

// Why the role slots are empty. Every failure used to read "domovoi
// unreachable", which sends you hunting for a stopped service when the real
// answer is usually that you just aren't logged in — an admin-gated endpoint
// answering 401 is the single most common case here, and it is not a
// connectivity problem. Keep the three states distinct.
const activeMessage = (data, error) => {
  if (!error) return 'loading…';
  if (error.status === 401 || error.status === 403) {
    return 'admin login required — sign in to view and change active models';
  }
  if (error.status === 502) {
    return 'domovoi unreachable — active models unavailable';
  }
  const detail = (error.detail && error.detail.detail) || error.message || 'unknown error';
  return `couldn't load active models (${error.status || 'no response'}): ${detail}`;
};

/* A model name the way Ollama compares them (domovoi/clients/ollama.py
 * _model_key): case aside, and a bare name means ":latest". Two spellings
 * of one model are one choice. */
const _ollamaKey = (name) => {
  const n = String(name || '').trim().toLowerCase();
  return !n || n.includes(':') ? n : `${n}:latest`;
};

/* One role slot. `r` is a row of GET /api/models/active: the model (and
 * where it was read from, `model_source`), whether it is `installed`, and
 * for the chat's roles whether the chat needs a restart to use it. `job` is
 * the latest pull of this model (the same model_jobs the catalog's Install
 * starts), so an install begun here or on a catalog card shows its progress
 * on the row. */
const ActiveRow = ({ r, installed, whisperNames, hw, catalogByName, onSwitch, onInstall,
                     job, internetOff, sttLoaded, macSttService = false }) => {
  const isStt = r.role === 'stt';
  // On a Mac with the speech service, this row is the processor's backup
  // (the service on the graphics chip has its own model), and its
  // "restart to apply" shows only while a saved model differs from the one
  // loaded, not on a fresh install where nothing is waiting.
  const macBackup = isStt && macSttService;
  const restartPill = r.tier === 'restart'
    && (!macBackup || (!!sttLoaded && sttLoaded !== r.model));
  const current = r.model || '';
  const [pick, setPick] = React.useState(current);
  React.useEffect(() => { setPick(current); }, [current]);

  const sameKey = isStt ? (n) => n : _ollamaKey;
  const options = isStt
    ? whisperNames
    : installed.map((m) => m.name);
  // The current model heads the list even if it isn't in the option source
  // (e.g. active-but-not-installed, or a whisper size not in the catalog);
  // one entry per model.
  const seen = new Set();
  const opts = [current, ...options].filter((o) => {
    if (!o || seen.has(sameKey(o))) return false;
    seen.add(sameKey(o));
    return true;
  });

  const est = (() => {
    const c = catalogByName[r.model];
    if (c) return c.est_vram_gb;
    if (!isStt) {
      const inst = installed.find((m) => m.name === r.model);
      return inst ? _gb(inst.size_bytes) : null;
    }
    return null;
  })();

  // Switch stays off until the picker names a different model from the
  // current one. With the current model unknown nothing is preselected, so
  // it waits for a deliberate pick.
  const changed = !!pick && sameKey(pick) !== sameKey(current);

  // Installed or not, for an Ollama role (STT downloads on first load —
  // there is nothing to install ahead of the restart).
  const pulling = !!job && (job.status === 'pending' || job.status === 'running');
  const failed = !!job && job.status === 'failed';
  const blocked = internetOff && !_modelsLanRegistryRef(r.model);
  const missing = !isStt && !!r.model && r.installed === false && !pulling;
  let status = null;
  if (!isStt && r.model) {
    if (pulling) status = <Pill tone="live" live>{job.pct != null ? `installing ${job.pct}%` : 'installing…'}</Pill>;
    else if (r.installed === false) status = <Pill tone="warn">not installed</Pill>;
    else if (r.installed === true) {
      status = (
        <span title={r.chat_restart_required ? 'installed on this server' : 'installed, and in use now'}>
          <Pill tone="ok">{r.chat_restart_required ? 'installed' : 'ready'}</Pill>
        </span>
      );
    }
  } else if (isStt && r.installed === false && sttLoaded !== r.model) {
    // (The model the core is transcribing with is on ITS disk, whatever
    // this process's cache check says.)
    status = (
      <span className="stt-role-not-cached"
            title="not on this server yet: it downloads when Domovoi next restarts">
        <Pill tone="warn">not downloaded</Pill>
      </span>
    );
  }
  const chatRestart = !isStt && !!r.chat_restart_required && r.installed !== false && !pulling;

  return (
    <div className="model-role-row"
         style={{ display: 'flex', alignItems: 'center', gap: 12, padding: '11px 14px',
                  borderBottom: '1px solid var(--border-soft)', flexWrap: 'wrap' }}>
      <div style={{ minWidth: 130 }}>
        <div style={{ fontSize: 13, fontWeight: 600 }}>{ROLE_LABEL[r.role]}</div>
        <div style={{ fontSize: 11, color: 'var(--fg-muted)' }}>{macBackup
          ? "the processor's backup · the graphics chip's speech service has its own model"
          : ROLE_SUB[r.role]}</div>
      </div>
      <div style={{ flex: 1, minWidth: 160, display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
        {r.model
          ? <span className="mono model-role-current" style={{ fontSize: 13, fontWeight: 500, overflowWrap: 'anywhere' }}
                  title={r.model_source === 'startup'
                    ? 'as the Domovoi server loaded it at startup — sign in again to see a change saved since'
                    : undefined}>{r.model}</span>
          : <span className="model-role-current" style={{ fontSize: 13, color: 'var(--fg-muted)' }}
                  title={r.model_source === 'config' ? 'no model is set for this role'
                    : "the Domovoi server didn't say which model this is"}>
              {r.model_source === 'config' ? 'not set' : 'unknown'}
            </span>}
        {est != null && <FitBadge estGb={Math.round(est * 10) / 10} hw={hw}/>}
        {status}
        {chatRestart && (
          <span title={`The dashboard's chat still uses ${r.chat_model || 'no model'} for this until the Domovoi server restarts.`}>
            <Pill tone="warn">restart for chat</Pill>
          </span>
        )}
        {restartPill && <Pill tone="warn">restart to apply</Pill>}
        {missing && (
          <Button variant="primary" icon="download" disabled={blocked}
                  title={blocked ? NEEDS_INTERNET_TEXT : `download ${r.model} to this server`}
                  onClick={() => onInstall(r.model)}>Install</Button>
        )}
        {missing && blocked && <NeedsInternetNote compact/>}
      </div>
      <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
        <select value={pick} onChange={(e) => setPick(e.target.value)}
                aria-label={`${ROLE_LABEL[r.role]} model`}
                style={{ font: 'inherit', fontSize: 13, height: 30, padding: '0 8px',
                         borderRadius: 'var(--r-sm)', border: '1px solid var(--border)',
                         background: 'var(--card)', color: 'var(--fg)', maxWidth: 220 }}>
          {!current && <option value="" disabled>choose a model</option>}
          {opts.map((o) => <option key={o} value={o}>{o}</option>)}
        </select>
        <Button variant={changed ? 'primary' : 'secondary'} icon="check"
                disabled={!changed} onClick={() => onSwitch(r, pick)}>Switch</Button>
      </div>
      {pulling && (
        <div style={{ flexBasis: '100%', display: 'flex', flexDirection: 'column', gap: 4 }}>
          {_bar(job.pct, 'brand')}
          <div style={{ fontSize: 11, color: 'var(--fg-faint)' }}>{job.status_text || 'starting…'}</div>
        </div>
      )}
      {failed && r.installed === false && (
        <div style={{ flexBasis: '100%', fontSize: 11, color: 'var(--err-ink)' }}>
          install failed{job.error ? `: ${job.error}` : ''}
        </div>
      )}
    </div>
  );
};

/* ---- installed list ------------------------------------------- */

/* The name and the meta chips sit on one line on a wide screen; on a phone
 * (styles.css, .model-inst-*) the name takes its own line and wraps, and
 * the chips go under it — at 375 px one line left the name a single
 * letter. */
const InstalledRow = ({ m, hw, onDelete }) => {
  const gb = _gb(m.size_bytes);
  return (
    <div className="model-inst-row"
         style={{ display: 'flex', alignItems: 'center', gap: 10, padding: '9px 14px',
                  borderBottom: '1px solid var(--border-soft)' }}>
      <span className="mono model-inst-name" style={{ fontSize: 13, fontWeight: 500 }} title={m.name}>
        {m.name}
      </span>
      <span className="model-inst-meta" style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
        {m.loaded && <Pill tone="live" live>loaded</Pill>}
        {m.quant && <span className="mono" style={{ fontSize: 11, color: 'var(--fg-faint)' }}>{m.quant}</span>}
        <span className="mono model-inst-size" style={{ fontSize: 12, color: 'var(--fg-muted)' }}>
          {_fmtGb(gb)}
        </span>
        {gb != null && <FitBadge estGb={Math.round(gb * 10) / 10} hw={hw}/>}
        <IconButton name="trash-2" title="delete from disk" onClick={() => onDelete(m)}/>
      </span>
    </div>
  );
};

/* ---- pull progress ------------------------------------------- */

const PullJob = ({ j, onCancel }) => {
  const active = j.status === 'pending' || j.status === 'running';
  const tone = j.status === 'done' ? 'ok' : j.status === 'failed' ? 'err'
    : j.status === 'cancelled' ? 'idle' : 'brand';
  return (
    <div style={{ padding: '9px 14px', borderBottom: '1px solid var(--border-soft)',
                  display: 'flex', flexDirection: 'column', gap: 6 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
        <span className="mono" style={{ fontSize: 13, fontWeight: 500, flex: 1 }}>{j.model}</span>
        <Pill tone={tone} live={active}>{j.status}</Pill>
        {j.pct != null && <span className="mono" style={{ fontSize: 12, color: 'var(--fg-muted)' }}>{j.pct}%</span>}
        {active && <IconButton name="x" aria-label="cancel pull" title="cancel pull" onClick={() => onCancel(j)}/>}
      </div>
      {active && _bar(j.pct, 'brand')}
      <div style={{ fontSize: 11, color: j.status === 'failed' ? 'var(--err-ink)' : 'var(--fg-faint)' }}>
        {j.error || j.status_text || (active ? 'starting…' : '')}
      </div>
    </div>
  );
};

/* ---- the Install-by-name box's own downloads ------------------ */

/* Owner report 2026-12-30: after Install by name the only sign of the
 * download was a toast (the job list sits above the Installed list, off
 * screen from the box, and forgets a finished job 30 s later). So the box
 * keeps its own rows: progress while it runs, then how it ended, until
 * dismissed or the page is left. */
const _pullActive = (j) => j.status === 'pending' || j.status === 'running';
const _samePull = (a, b) => a.status === b.status && a.pct === b.pct
  && a.status_text === b.status_text && a.error === b.error;
/* One model however it was typed ("library/x:y" is "x:y"). */
const _boxKey = (name) => { const p = _pullParts(name); return `${p.repo}:${p.tag}`; };

/* Ollama's progress lines in household words. A line that comes after the
 * download has a full bar. */
const _pullPhase = (text) => {
  const t = String(text || '').toLowerCase();
  if (t.startsWith('verifying')) return { words: 'Checking the download…', full: true };
  if (t.startsWith('writing') || t.startsWith('success') || t.startsWith('removing')) {
    return { words: 'Finishing…', full: true };
  }
  if (t === 'pulling manifest' || !t) return { words: 'Starting…', full: false };
  return { words: 'Downloading…', full: false };
};

/* The server's own plain words for a model made for a later Ollama
 * (web/backend/api/models.py _pull_error_words): said as they are, and
 * pressing again wouldn't help. */
const _PULL_NEEDS_NEWER = /^This model needs a newer Ollama/;

/* Why a download didn't finish, in one sentence. The raw words go behind
 * "details". */
const _pullWhy = (job) => {
  if (job.unreachable) return "Couldn't reach the server, so the download may not have started.";
  if (job.refused) return "The server didn't start the download.";
  const err = String(job.error || '');
  if (job.status === 'cancelled') {
    if (/internet access/i.test(err)) return 'Internet access was turned off.';
    if (/AI was turned off/i.test(err)) return 'AI was turned off.';
    return '';
  }
  if (_PULL_NAME_MISSING.test(err)) return "There's no model by that name. Check the spelling.";
  if (_PULL_NEEDS_NEWER.test(err)) return err;
  return "The download didn't finish.";
};

const BoxPullRow = ({ e, installed, roles, onCancel, onDismiss, onShowActive, onRetry }) => {
  const j = e.job;
  const have = installed.find((m) => _boxKey(m.name) === _boxKey(e.model));
  // Off the job list before this page saw how it ended: the installed list
  // says whether it got there.
  const status = e.lost ? (have ? 'done' : 'unknown') : j.status;
  const active = !e.lost && _pullActive(j);
  const phase = active ? _pullPhase(j.status_text) : null;
  const pct = active ? (phase.full ? 100 : j.pct) : null;
  const usedBy = roles.filter((r) => r.role !== 'stt' && r.model && _boxKey(r.model) === _boxKey(e.model))
    .map((r) => ROLE_LABEL[r.role]);
  // No job above uses a model that only embeds text.
  const pickable = !/embed|bge-|all-minilm/i.test(e.model);
  const gb = have ? _gb(have.size_bytes) : null;
  const muted = { fontSize: 12, color: 'var(--fg-muted)' };
  return (
    <div className="models-box-pull" role="status"
         style={{ padding: '10px 14px', borderBottom: '1px solid var(--border-soft)',
                  display: 'flex', flexDirection: 'column', gap: 6 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
        <span className="mono" style={{ fontSize: 13, fontWeight: 600, flex: 1, minWidth: 0,
                                        overflowWrap: 'anywhere' }}>{e.model}</span>
        {active && <Button className="btn btn-secondary models-box-cancel" onClick={() => onCancel(j)}>Cancel</Button>}
        {!active && <IconButton name="x" aria-label={`dismiss ${e.model}`} title="dismiss"
                                onClick={() => onDismiss(e.id)}/>}
      </div>
      {active && (
        <React.Fragment>
          {_bar(pct, 'brand')}
          <div style={muted}>{`${phase.words}${!phase.full && pct != null ? ` ${pct}%` : ''}`}</div>
          <div style={{ fontSize: 11, color: 'var(--fg-faint)' }}>It carries on if you leave this page.</div>
        </React.Fragment>
      )}
      {status === 'done' && (
        <div className="models-box-done" style={{ fontSize: 13, display: 'flex', gap: 8,
                                                  alignItems: 'center', flexWrap: 'wrap' }}>
          <span>{`Installed${gb != null ? ` (${_fmtGb(gb)})` : ''}. ${usedBy.length
            ? `Domovoi already uses it for ${usedBy.join(' and ')}.`
            : pickable ? 'Pick it under Active models to use it.' : ''}`.trim()}</span>
          {(usedBy.length > 0 || pickable) && <Button onClick={onShowActive}>Show Active models</Button>}
        </div>
      )}
      {(status === 'failed' || status === 'cancelled') && (
        <div style={{ fontSize: 13, color: status === 'failed' ? 'var(--err-ink)' : 'var(--fg-muted)' }}>
          {/* A failed update leaves the copy that was there. */}
          {/* With no answer at all, neither is claimed. */}
          {(j.unreachable ? [_pullWhy(j)]
            : [status === 'cancelled' && 'Stopped.', have ? 'Not updated.' : 'Not installed.',
              _pullWhy(j), have && 'The copy you had is still installed.']).filter(Boolean).join(' ')}
          {onRetry && (j.refused || !_PULL_NAME_MISSING.test(String(j.error || '')))
            && !_PULL_NEEDS_NEWER.test(String(j.error || '')) && (
            <div style={{ marginTop: 6 }}><Button onClick={() => onRetry(e.model)}>Try again</Button></div>
          )}
          {j.error && !_PULL_NEEDS_NEWER.test(String(j.error)) && (
            <details style={{ ...muted, marginTop: 4 }}>
              <summary>details</summary>
              <div style={{ overflowWrap: 'anywhere' }}>{j.error}</div>
            </details>
          )}
        </div>
      )}
      {status === 'unknown' && (
        <div style={muted}>This page missed how that ended. Check the Installed list below.</div>
      )}
    </div>
  );
};

/* ---- catalog cards ------------------------------------------- */

const _ROLE_TAG = { qa: 'Q&A', tool: 'tool', both: 'Q&A · tool', embedding: 'embedding', stt: 'STT', vision: 'vision' };

const CatalogCard = ({ m, hw, installedNames, pulling, onInstall, internetOff }) => {
  const isInstalled = installedNames.has(m.name);
  const isPulling = pulling.has(m.name);
  return (
    <div style={{ border: '1px solid var(--border)', borderRadius: 'var(--r-md)', padding: 12,
                  background: 'var(--card)', display: 'flex', flexDirection: 'column', gap: 8 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
        <span className="mono" style={{ fontSize: 13, fontWeight: 600, flex: 1, minWidth: 0,
                                        overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
          {m.name}
        </span>
        <Pill tone="idle">{_ROLE_TAG[m.role] || m.role}</Pill>
      </div>
      <div style={{ fontSize: 12, color: 'var(--fg-muted)', lineHeight: 1.45, minHeight: 34 }}>{m.desc}</div>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
        {m.params && <span className="mono" style={{ fontSize: 11, color: 'var(--fg-faint)' }}>{m.params}</span>}
        {m.quant && <span className="mono" style={{ fontSize: 11, color: 'var(--fg-faint)' }}>{m.quant}</span>}
        {m.license && <span className="mono" style={{ fontSize: 11, color: 'var(--fg-faint)' }}
                            title="The licence the model's publisher gives">{m.license}</span>}
        <FitBadge estGb={m.est_vram_gb} hw={hw}/>
      </div>
      <div style={{ marginTop: 2 }}>
        {isInstalled
          ? <Pill tone="ok">installed</Pill>
          : <Button variant="primary" icon="download" disabled={isPulling || internetOff}
                    title={internetOff ? NEEDS_INTERNET_TEXT : undefined}
                    onClick={() => onInstall(m.name)}>{isPulling ? 'installing…' : 'Install'}</Button>}
      </div>
    </div>
  );
};

/* ---- STT catalog rows ---------------------------------------- */

/* A row runs at its compute type; 'auto' follows the device (float16 on a
 * GPU, int8 on the CPU), the same rule the core applies. */
const _resolveCompute = (compute, device) =>
  (!compute || compute === 'auto') ? (device === 'cpu' ? 'int8' : 'float16') : compute;

const SttRow = ({ m, hw, active, onSelect, internetOff }) => {
  // `active` is the stt role row: model plus the device/compute pair (an
  // older core sends no pair, and then the name alone decides).
  const isActive = !!active && active.model === m.name
    && (active.compute_type == null
        || _resolveCompute(m.compute, active.device) === _resolveCompute(active.compute_type, active.device));
  // `cached` (the catalog's own check of this host's model cache): a size
  // that isn't downloaded can't load while the box stays off the internet
  // (the core would fall back to another model after the restart).
  const notOnDisk = m.cached === false;
  const blocked = notOnDisk && internetOff && !isActive;
  return (
    <div style={{ display: 'flex', alignItems: 'center', gap: 10, padding: '9px 14px',
                  borderBottom: '1px solid var(--border-soft)', flexWrap: 'wrap' }}>
      <span className="mono" style={{ fontSize: 13, fontWeight: 500, minWidth: 130 }}>{m.name}</span>
      <span className="mono" style={{ fontSize: 11, color: 'var(--fg-faint)' }}
            title={m.compute === 'auto' ? "the best setting for this server's hardware"
              : m.compute === 'int8' ? 'about half the memory, nearly the same accuracy' : undefined}>{m.compute}</span>
      <span style={{ fontSize: 12, color: 'var(--fg-muted)', flex: 1, minWidth: 140 }}>{m.accuracy}</span>
      <FitBadge estGb={m.est_vram_gb} hw={hw}/>
      {notOnDisk && !isActive && (
        <span className="mono stt-not-cached" style={{ fontSize: 11, color: 'var(--fg-faint)' }}
              title="downloads the first time it loads">not downloaded</span>
      )}
      {isActive
        ? <Pill tone="live">active</Pill>
        : <Button variant="secondary" onClick={() => onSelect(m)} disabled={blocked}
                  title={blocked ? NEEDS_INTERNET_TEXT : undefined}>Use (restart)</Button>}
      {blocked && <NeedsInternetNote compact/>}
    </div>
  );
};

/* Under "never" a pull from a registry inside the house stays allowed
 * (web/backend/api/models.py _local_registry): the reference names a host
 * ("nas.local/library/llama3", "192.168.1.5:5000/m") that is on this
 * network. Mirrors domovoi.egress.is_local_host, no DNS. */
const _MODELS_LOCAL_SUFFIXES = ['.local', '.localhost', '.lan', '.home.arpa', '.internal', '.localdomain'];
const _modelsLanRegistryRef = (ref) => {
  const s = String(ref || '').trim().toLowerCase();
  if (!s.includes('/')) return false;
  let head = s.split('/')[0];
  if (!head || (!head.includes('.') && !head.includes(':') && head !== 'localhost')) return false;
  if (/[^\x00-\x7f]/.test(head)) return false;
  if (head.startsWith('[')) head = head.slice(1, head.indexOf(']') > 0 ? head.indexOf(']') : undefined);
  else if ((head.match(/:/g) || []).length === 1) head = head.split(':')[0];
  if (head === 'localhost' || head === 'host.docker.internal') return true;
  if (_MODELS_LOCAL_SUFFIXES.some((x) => head.endsWith(x))) return true;
  const v4 = head.match(/^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/);
  if (v4) {
    const [a, b] = [Number(v4[1]), Number(v4[2])];
    return a === 10 || a === 127 || (a === 172 && b >= 16 && b <= 31) || (a === 192 && b === 168)
      || (a === 169 && b === 254) || (a === 100 && b >= 64 && b <= 127);
  }
  if (head.includes(':')) {
    return head === '::1' || head.startsWith('fc') || head.startsWith('fd') || head.startsWith('fe80');
  }
  return !head.includes('.');
};

/* ---- "did you mean" for a pull of a name that doesn't exist ------ */
/* Ollama answers a pull of a name its registry doesn't have with an error
 * line, "pull model manifest: file does not exist" (a newer one or a
 * private registry: "not found", "manifest unknown", a 404), and an
 * unusable name with "invalid model name". Only those get suggestions: a
 * network error or a full disk says nothing about the name. */
const _PULL_NAME_MISSING = /file does not exist|not found|manifest unknown|invalid model name|\b404\b/i;

/* A model reference the way Ollama reads it: case aside, the default
 * registry's prefix dropped, a bare name meaning ":latest". */
const _pullParts = (name) => {
  let n = String(name || '').trim().toLowerCase();
  for (const p of ['registry.ollama.ai/library/', 'registry.ollama.ai/', 'library/']) {
    if (n.startsWith(p)) { n = n.slice(p.length); break; }
  }
  const colon = n.indexOf(':', n.lastIndexOf('/') + 1);
  return colon < 0 ? { repo: n, tag: 'latest' } : { repo: n.slice(0, colon), tag: n.slice(colon + 1) };
};

/* Characters a person mistypes for one another: 1, l and i; 0 and o.
 * (qwen3-v1:2b for qwen3-vl:2b, 2026-10-13.) */
const _pullLookAlike = (s) => s.replace(/[1i]/g, 'l').replace(/0/g, 'o');

/* Edits (insert, delete, replace, swap two neighbours) between a and b,
 * or limit + 1 as soon as it's sure to be more than `limit`. */
const _pullEdits = (a, b, limit) => {
  if (Math.abs(a.length - b.length) > limit) return limit + 1;
  let prev2 = null;
  let prev = Array.from({ length: b.length + 1 }, (_, j) => j);
  for (let i = 1; i <= a.length; i++) {
    const cur = [i];
    let best = i;
    for (let j = 1; j <= b.length; j++) {
      const cost = a[i - 1] === b[j - 1] ? 0 : 1;
      let v = Math.min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost);
      if (prev2 && i > 1 && j > 1 && a[i - 1] === b[j - 2] && a[i - 2] === b[j - 1]) {
        v = Math.min(v, prev2[j - 2] + 1);
      }
      cur.push(v);
      if (v < best) best = v;
    }
    if (best > limit) return limit + 1;
    prev2 = prev;
    prev = cur;
  }
  return prev[b.length];
};

/* Up to three names close to `typed`, from `known` ({ name, installed }:
 * the catalog's and what Ollama already has — names the page already
 * read, no lookup of its own), best first. Close is: the same name once
 * look-alikes are folded; a small edit distance (1 for a short name, 2
 * otherwise); or the same model (by that distance) with a tag that starts
 * with the one typed ("2b" → "2b-instruct-q4_K_M"), or any of its tags
 * when none was typed. Never the typed name itself, and never one in
 * `missing` (names already refused the same way here). */
const pullSuggestions = (typed, known, missing) => {
  const t = _pullParts(typed);
  const tKey = `${t.repo}:${t.tag}`;
  const tFull = _pullLookAlike(tKey);
  const tRepo = _pullLookAlike(t.repo);
  const fullLimit = tFull.length <= 8 ? 1 : 2;
  const repoLimit = tRepo.length <= 6 ? 1 : 2;
  const best = new Map();   // key → { name, installed, score }
  for (const k of known || []) {
    const c = _pullParts(k.name);
    const cKey = `${c.repo}:${c.tag}`;
    if (!c.repo || cKey === tKey || (missing && missing.has(cKey))) continue;
    let score = null;
    const full = _pullEdits(tFull, _pullLookAlike(cKey), fullLimit);
    if (full <= fullLimit) score = full;
    else {
      const repo = _pullEdits(tRepo, _pullLookAlike(c.repo), repoLimit);
      if (repo <= repoLimit) {
        if (t.tag !== 'latest' && c.tag.startsWith(`${t.tag}-`)) score = repo + 1;
        else if (t.tag === 'latest') score = repo + 2;
      }
    }
    if (score == null) continue;
    const prev = best.get(cKey);
    if (!prev || score < prev.score || (score === prev.score && k.installed && !prev.installed)) {
      best.set(cKey, { name: k.name, installed: !!(k.installed || (prev && prev.installed)), score });
    } else if (k.installed) prev.installed = true;
  }
  return Array.from(best.values())
    .sort((a, b) => a.score - b.score || a.name.localeCompare(b.name))
    .slice(0, 3)
    .map(({ name, installed }) => ({ name, installed }));
};

/* (Image-generation model management lives on the Image Generation
 * plugin's own Images page — install the plugin from the Plugins page.) */

/* ---- folded summaries: TTS voices + wake words --------------- */

const FoldedSummary = ({ icon, title, sub, count, countLabel, tab }) => (
  <div style={{ display: 'flex', alignItems: 'center', gap: 12, padding: '12px 14px',
                borderBottom: '1px solid var(--border-soft)' }}>
    <Icon name={icon} size={18}/>
    <div style={{ flex: 1 }}>
      <div style={{ fontSize: 13, fontWeight: 600 }}>{title}</div>
      <div style={{ fontSize: 12, color: 'var(--fg-muted)' }}>{sub}</div>
    </div>
    {count != null && (
      <span className="mono" style={{ fontSize: 12, color: 'var(--fg-muted)' }}>
        {count} {countLabel}
      </span>
    )}
    <Button variant="secondary" icon="external-link"
            onClick={() => { openSettingsTab(tab); }}>Manage</Button>
  </div>
);

/* ---- the AI switch -------------------------------------------- */

const _AI_ROLE_LABEL = { qa: 'questions', tool: 'commands in your own words', vision: 'pictures in chat' };
/* What a role's model being absent does, said only for a model that is
 * (router.py: no router model means the Q&A model answers; no Q&A model
 * means a question hears it isn't installed; no vision model means chat
 * can't read pictures). */
const _AI_ROLE_MISSING = {
  qa: 'questions and Chat say the model isn’t installed',
  tool: 'commands in your own words go to the question model instead',
  vision: 'Chat can’t read pictures',
};
const _aiMissingModels = (ai) => (ai.models || []).filter((m) => m.installed !== true && !m.duplicate);

/* What turning AI on downloads, one line per model ("questions: <model> ·
 * about 2.0 GB"); with `effects`, what each missing one stops meanwhile.
 * `ai` is GET /api/models/ai. */
const AiDownloadList = ({ ai, effects = false }) => (
  <ul style={{ margin: '6px 0 0', paddingLeft: 18, fontSize: 12, color: 'var(--fg-muted)' }}>
    {_aiMissingModels(ai).map((m) => (
      <li key={m.model}>
        {_AI_ROLE_LABEL[m.role] || m.role}: <span className="mono">{m.model}</span>
        {m.download_gb != null ? ` · about ${m.download_gb.toFixed(1)} GB` : ''}
        {effects && _AI_ROLE_MISSING[m.role] ? ` — until then, ${_AI_ROLE_MISSING[m.role]}` : ''}
      </li>
    ))}
  </ul>
);

const AiFeaturesCard = ({ ai, internetOff, onSet }) => {
  const [asking, setAsking] = React.useState(false);
  const [busy, setBusy] = React.useState(false);
  if (!ai) return null;
  const on = !!ai.enabled;
  const missing = ai.missing || [];
  const run = async (body) => {
    setBusy(true);
    try { await onSet(body); } finally { setBusy(false); setAsking(false); }
  };
  const turnOn = () => {
    if (missing.length) setAsking(true);
    else run({ enabled: true });
  };
  const size = ai.missing_gb != null ? `about ${ai.missing_gb.toFixed(1)} GB` : 'several GB';
  // With AI off the AI server isn't asked, so what is already here isn't known.
  const unchecked = !on && missing.length > 0 && (ai.models || []).every((m) => m.installed == null);
  return (
    <Card title="AI chat and questions"
          sub={on
            ? 'On: Domovoi answers questions, understands commands said in your own words, summarises your news briefing, and the dashboard and app have Chat.'
            : 'Off: nothing uses the AI models. Voice commands still work on their usual phrases (timers, reminders, music, the clock, intercom, notes, news headlines and more), and so do speech recognition, the voices and the wake word. A question gets “I’m set up for home commands”, and Chat does house commands only.'}
          action={ai.locked
            ? <Pill tone="idle">set on the server</Pill>
            : on
              ? <Button icon="power" disabled={busy} onClick={() => run({ enabled: false })}>turn off</Button>
              : <Button variant="primary" icon="power" disabled={busy || asking || !!ai.memory_blocked}
                        title={ai.memory_blocked || undefined} onClick={turnOn}>turn on</Button>}>
      {!on && !ai.locked && ai.memory_blocked && (
        <div className="models-ai-memory" style={{ padding: '10px 14px', fontSize: 12, color: 'var(--fg-muted)' }}>
          {ai.memory_blocked} After adding memory, turn AI on here.
        </div>
      )}
      {ai.locked && (
        <div style={{ padding: '10px 14px', fontSize: 12, color: 'var(--fg-muted)' }}>
          The server{'’'}s environment sets AI_FEATURES, so it can{'’'}t be changed here.
        </div>
      )}
      {on && missing.length > 0 && !asking && (
        <div style={{ padding: '10px 14px', fontSize: 12, color: 'var(--fg-muted)' }}>
          {_aiMissingModels(ai).length === 1 ? 'One model isn’t downloaded yet:' : 'These models aren’t downloaded yet:'}
          <AiDownloadList ai={ai} effects/>
          <div style={{ marginTop: 8, display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
            <Button icon="download" disabled={busy || internetOff}
                    title={internetOff ? NEEDS_INTERNET_TEXT : undefined}
                    onClick={() => run({ enabled: true, install: true })}>download {size}</Button>
            {internetOff && <NeedsInternetNote compact/>}
          </div>
        </div>
      )}
      {asking && !ai.memory_blocked && (
        <div style={{ padding: '12px 14px', fontSize: 13, display: 'flex', flexDirection: 'column', gap: 8 }}>
          <div>{unchecked
            ? 'Turning AI on downloads whichever of these AI models aren’t here yet (Domovoi doesn’t ask while AI is off):'
            : `Turning AI on downloads ${size} of AI models:`}</div>
          <AiDownloadList ai={ai}/>
          <div style={{ fontSize: 12, color: 'var(--fg-muted)' }}>
            {internetOff
              ? (unchecked
                ? 'This box is set to stay off the internet, so any that aren’t here yet can’t be downloaded now. AI turns on, and a question says if its model is missing.'
                : 'This box is set to stay off the internet, so they can’t be downloaded now. AI turns on, and a question says the model isn’t installed until it is.')
              : 'The download runs in the background (progress below), and you can leave this page. Questions work once it finishes.'}
          </div>
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
            <Button variant="primary" icon={internetOff ? 'power' : 'download'} disabled={busy}
                    onClick={() => run({ enabled: true, install: !internetOff })}>
              {internetOff ? 'turn on anyway' : unchecked ? 'turn on and download what’s missing' : `download ${size} and turn on`}
            </Button>
            <Button icon="x" disabled={busy} onClick={() => setAsking(false)}>cancel</Button>
          </div>
        </div>
      )}
    </Card>
  );
};

/* "Answers at once" (GET /api/models/slots, domovoi/model_slots.py): how
 * many requests the AI models answer at the same time and why, in one line
 * ("Running 2 requests at once", "1 at a time: not enough memory"), and
 * the setting: Automatic (the default) or a fixed 1, 2 or 3. Voice always
 * goes first; the line says what the core runs with now. */
const SLOT_MODES = [['auto', 'Automatic'], ['1', '1 at a time'], ['2', '2 at once'], ['3', '3 at once']];

const ModelSlotsCard = ({ slots, onSet }) => {
  const [busy, setBusy] = React.useState(false);
  if (!slots || !slots.line) return null;
  const run = async (mode) => {
    setBusy(true);
    try { await onSet(mode); } finally { setBusy(false); }
  };
  const q = slots.queue || {};
  const waiting = q.waiting || {};
  const waitingN = (waiting.voice || 0) + (waiting.typed || 0) + (waiting.background || 0);
  const muted = { fontSize: 12, color: 'var(--fg-muted)' };
  return (
    <Card title="Answers at once"
          sub="Spoken questions always go first, then typed chat, then background work such as stories and photo descriptions."
          action={
            <select className="models-slots-mode" value={slots.mode || 'auto'} disabled={busy}
                    aria-label="Answers at once"
                    onChange={(e) => run(e.target.value)}
                    style={{ font: 'inherit', fontSize: 13, padding: '5px 8px', borderRadius: 'var(--r-sm)',
                             border: '1px solid var(--border)', background: 'var(--bg)', color: 'var(--fg)' }}>
              {SLOT_MODES.map(([v, label]) => <option key={v} value={v}>{label}</option>)}
            </select>}>
      <div style={{ padding: '10px 14px', display: 'flex', flexDirection: 'column', gap: 4 }}>
        <div className="models-slots-line" style={{ fontSize: 13 }}>{slots.line}</div>
        {waitingN > 0 && (
          <div style={muted}>{waitingN === 1 ? '1 request waiting' : `${waitingN} requests waiting`}</div>
        )}
        {slots.error && (
          <div role="alert" style={{ fontSize: 12, color: 'var(--warn-ink, var(--warn))' }}>{slots.error}</div>
        )}
      </div>
    </Card>
  );
};

/* The two voice models don't fit on the graphics card together (the
 * `fit` of GET /api/models/slots, domovoi/model_fit.py): said only while it
 * is happening, with the one thing that can be done about it. */
const ModelFitCard = ({ fit, pulling, onUse, onDownload, onOneAtATime }) => {
  if (!fit) return null;
  const size = fit.download_gb ? ` (about ${fit.download_gb} GB)` : '';
  return (
    <Card title="Some answers start slowly">
      <div className="models-fit" style={{ padding: '10px 14px', fontSize: 13, display: 'flex',
                                          flexDirection: 'column', gap: 8, alignItems: 'flex-start' }}>
        <div>The graphics card can’t hold both voice models at once, so Domovoi has to load one again before some answers.</div>
        {fit.action === 'switching' && (
          <div>Domovoi is changing to one answer at a time to fix it. It restarts the AI models at a quiet moment.</div>
        )}
        {fit.action === 'one_at_a_time' && (
          <Button type="button" onClick={onOneAtATime}>Answer one at a time</Button>
        )}
        {fit.action === 'small_model' && fit.installed && (
          <Button type="button" onClick={() => onUse(fit.model)}>Use the smaller routing model</Button>
        )}
        {fit.action === 'small_model' && !fit.installed && (pulling.has(fit.model)
          ? <div>Downloading the smaller routing model…</div>
          : <Button type="button" onClick={() => onDownload(fit.model)}>{`Download a smaller routing model${size}`}</Button>)}
      </div>
    </Card>
  );
};

/* Which server answers (GET/POST /api/models/endpoint, admins only;
 * domovoi/llm_endpoint.py): this house's Ollama, or another server that
 * speaks the OpenAI API, on this computer, the home network or the
 * internet. The API key is typed and never shown again. Saving an address
 * that takes the household's words off this computer asks first, with the
 * server's own words for where they go. */
const _serverInput = { font: 'inherit', fontSize: 13, padding: '7px 10px', borderRadius: 'var(--r-sm)',
                       border: '1px solid var(--border)', background: 'var(--bg)', color: 'var(--fg)',
                       width: '100%', boxSizing: 'border-box' };

const ModelServerCard = ({ saved, onSaved, fire }) => {
  const [kind, setKind] = React.useState(null);
  const [url, setUrl] = React.useState(null);
  const [key, setKey] = React.useState('');
  const [dropKey, setDropKey] = React.useState(false);
  const [picks, setPicks] = React.useState({});
  const [found, setFound] = React.useState(null);   // the last test's answer
  const [busy, setBusy] = React.useState(false);
  // A "can't check" notice clears by itself once the server answers.
  const unchecked = ((saved && saved.internet_models) || []).some((m) => m.check);
  React.useEffect(() => {
    if (!unchecked) return undefined;
    // One at a time: a server that hangs would otherwise collect questions.
    let stopped = false;
    let timer;
    const again = async () => {
      try { await onSaved(); } catch (e) { /* asked again */ }
      if (!stopped) timer = setTimeout(again, 10000);
    };
    timer = setTimeout(again, 10000);
    return () => { stopped = true; clearTimeout(timer); };
  }, [unchecked]);
  if (!saved || !saved.kind) return null;

  const theKind = kind || saved.kind;
  const theUrl = url === null ? saved.url : url;
  const pick = (name) => (picks[name] !== undefined ? picks[name] : saved[name] || '');
  const names = Array.from(new Set([...((found && found.models) || []),
    saved.model, saved.tool_model, saved.vision_model].filter(Boolean)));
  const body = () => {
    const out = { kind: theKind, url: theUrl.trim() };
    if (key) out.api_key = key;
    else if (dropKey) out.api_key = '';
    return out;
  };
  // Every warning the server names, agreed to one at a time; null: said no.
  const agree = async (warnings) => {
    const codes = [];
    for (const w of warnings) {
      if (!await askConfirm(w.text, { title: w.title,
                                      confirmLabel: w.code === 'plain-http' ? 'send it unencrypted' : 'yes, send it there' })) return null;
      codes.push(w.code);
    }
    return codes;
  };
  const run = async (fn) => {
    setBusy(true);
    try { await fn(); } catch (e) {
      const text = mutationErrorText(e, 'Change the model server', { kept: false });
      if (text) fire(text, { stay: true, key: 'model-server' });
    } finally { setBusy(false); }
  };
  const test = () => run(async () => {
    let res = await apiPost('/api/models/endpoint/test', body());
    if (res.confirm && res.confirm.length) {
      const codes = await agree(res.confirm);
      if (!codes) return;
      res = await apiPost('/api/models/endpoint/test', { ...body(), confirm: codes });
    }
    setFound(res);
  });
  const save = () => run(async () => {
    const want = theKind === 'openai'
      ? { ...body(), model: pick('model'), tool_model: pick('tool_model'), vision_model: pick('vision_model') }
      : { kind: 'ollama' };
    let res = await apiPost('/api/models/endpoint', want);
    if (res.saved === false && res.confirm && res.confirm.length) {
      const codes = await agree(res.confirm);
      if (!codes) return;
      res = await apiPost('/api/models/endpoint', { ...want, confirm: codes });
    }
    if (res.saved) {
      setKind(null); setUrl(null); setKey(''); setDropKey(false); setPicks({});
      fire(res.kind === 'openai' ? 'saved: Domovoi now uses that server' : 'saved: Domovoi uses Ollama');
      await onSaved();
    } else {
      fire('Not saved: the server or a model changed while you were answering. Press save again.',
           { stay: true, key: 'model-server' });
    }
  });

  const muted = { fontSize: 12, color: 'var(--fg-muted)' };
  const label = { display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 };
  const roleSelect = (name, text, blank) => (
    <label style={label}>{text}
      <select value={pick(name)} disabled={busy} style={_serverInput}
              onChange={(e) => setPicks((p) => ({ ...p, [name]: e.target.value }))}>
        <option value="">{blank}</option>
        {names.map((n) => <option key={n} value={n}>{n}</option>)}
      </select>
    </label>
  );
  const withdrawAgreement = async (a) => {
    if (!await askConfirm(`Domovoi will send ${a.model} at ${a.server} nothing more until an admin agrees again.`,
                          { title: 'Stop using this?', confirmLabel: 'stop using it' })) return;
    try {
      await apiPatch('/api/config/editable', { changes: { model_agreement_withdraw: a.key } });
    } catch (e) {
      const msg = mutationErrorText(e, 'Saving your answer');
      if (msg) fire(msg, { stay: true, key: 'model-server' });
    }
    await onSaved();
  };
  const agreeModel = async (name, ask) => {
    if (!await askConfirm(ask.text, { title: ask.title, confirmLabel: 'yes, use it' })) return;
    try {
      const res = await apiPatch('/api/config/editable', { changes: { model_agreement_give_keys: [ask.key] } });
      const why = res && res.rejected && (res.rejected.model_agreement || res.rejected.__persist__);
      if (why) fire(why, { stay: true, key: 'model-server' });
    } catch (e) {
      const msg = mutationErrorText(e, 'Saving your answer');
      if (msg) fire(msg, { stay: true, key: 'model-server' });
    }
    await onSaved();
  };
  const locked = saved.locked && saved.locked.length > 0;
  const online = saved.internet_models || [];
  return (
    <Card title="Where the AI runs"
          sub="Domovoi normally uses Ollama. It can use another model server instead: one that speaks the OpenAI API (vLLM, llama.cpp, LM Studio, LocalAI or a hosted service).">
      <div className="models-server" style={{ padding: 14, display: 'flex', flexDirection: 'column', gap: 10 }}>
        {online.length > 0 && (
          <div role="alert" style={{ fontSize: 13, color: 'var(--warn-ink, var(--warn))' }}>
            {online.filter((m) => m.off).map((m) => (
              <div key={m.role}>{`${m.model} for ${m.role}: nothing is sent to it (${m.off}).`}</div>
            ))}
            {online.some((m) => m.check) && (
              <div>
                {online.find((m) => m.check).check}{' '}
                <Button onClick={() => onSaved()}>try again</Button>
              </div>
            )}
            {online.some((m) => !m.ask && !m.off && !m.check) && (
              <div>
                {`On the internet now (or Domovoi can’t tell that it isn’t): ${online.filter((m) => !m.ask && !m.off && !m.check).map((m) => `${m.model} for ${m.role}`).join(', ')}. `
                  + 'What you say and type for those jobs leaves your house.'}
              </div>
            )}
            {[...new Map(online.filter((m) => m.ask).map((m) => [m.model, m.ask])).entries()].map(([name, ask]) => (
              <div key={name} style={{ marginTop: 6 }}>
                {`Nothing is sent to ${name} until you agree. `}
                <Button onClick={() => agreeModel(name, ask)}>agree and use it</Button>
              </div>
            ))}
          </div>
        )}
        {saved.url_problem && (
          <div role="alert" style={{ fontSize: 13, color: 'var(--warn-ink, var(--warn))' }}>
            {`The saved server address can’t be used, so the AI waits. ${saved.url_problem}`}
          </div>
        )}
        {saved.server_note && (
          <div role="alert" style={{ fontSize: 13, color: 'var(--warn-ink, var(--warn))' }}>{saved.server_note}</div>
        )}
        {(saved.agreements || []).length > 0 && (
          <div className="models-agreements" style={{ fontSize: 13 }}>
            <strong>You’ve agreed that Domovoi may send the house’s words to:</strong>
            {saved.agreements.map((a) => (
              <div key={a.key} style={{ marginTop: 4 }}>
                {`${a.model} at ${a.server}`}
                {a.when ? `, agreed ${a.when.slice(0, 10)}${a.who ? ` from ${a.who}` : ''}` : ''}{' '}
                <Button onClick={() => withdrawAgreement(a)}>stop using this</Button>
              </div>
            ))}
          </div>
        )}
        {locked && (
          <div style={muted}>The server’s environment sets {saved.locked.join(', ')}, so it can’t be changed here.</div>
        )}
        <label style={label}>Kind of server
          <select value={theKind} disabled={busy || locked} style={_serverInput}
                  onChange={(e) => { setKind(e.target.value); setFound(null); }}>
            <option value="ollama">Ollama (the usual)</option>
            <option value="openai">OpenAI-compatible server</option>
          </select>
        </label>
        {theKind === 'openai' && (
          <React.Fragment>
            <label style={label}>Address
              <input value={theUrl} disabled={busy || locked} style={_serverInput} autoComplete="off"
                     placeholder="http://192.168.1.20:8000 or https://api.example.com"
                     onChange={(e) => { setUrl(e.target.value); setFound(null); }}/>
            </label>
            <label style={label}>API key (only if the server asks for one)
              <input type="password" value={key} disabled={busy || locked || dropKey} style={_serverInput}
                     autoComplete="new-password"
                     placeholder={saved.key_set ? 'set (leave empty to keep it for the same address)' : 'not set'}
                     onChange={(e) => setKey(e.target.value)}/>
            </label>
            {saved.key_set && !key && (
              <label style={{ ...muted, display: 'flex', gap: 6, alignItems: 'center' }}>
                <input type="checkbox" checked={dropKey} disabled={busy || locked}
                       onChange={(e) => setDropKey(e.target.checked)}/>
                remove the saved key
              </label>
            )}
            <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
              <Button icon="refresh-cw" disabled={busy || !theUrl.trim()} onClick={test}>test connection</Button>
              {found && (
                <span role="status" style={{ fontSize: 13, color: found.ok ? 'var(--fg)' : 'var(--warn-ink, var(--warn))' }}>
                  {found.message}
                </span>
              )}
            </div>
            {roleSelect('model', 'Model for questions and chat', 'choose one (test the connection to list them)')}
            {roleSelect('tool_model', 'Model that works out commands', 'the same one')}
            {roleSelect('vision_model', 'Model that reads pictures', 'none: pictures aren’t read')}
            <div style={muted}>
              What you say and type goes to this server. Domovoi can’t install, remove or warm up its models.
              A command said in your own words needs a model that supports tool calls; without one, Domovoi
              still answers questions and follows its usual phrases. Add-ons and chat voice mode keep using
              Ollama on this computer. Switching back to Ollama removes the saved key.
            </div>
          </React.Fragment>
        )}
        {(theKind === 'openai' || saved.restricted) && (
          <div className="models-server-limits" style={{ fontSize: 13 }}>
            <strong>What a model on another server can start:</strong> timers and reminders, lists (add and
            read), the time, sums, the calendar, headlines, and music in the room you’re in.
            <br/>
            <strong>What it can’t:</strong> calls, drop-ins, announcements, chat mode, printing, saving or
            forgetting memories, settings, and anything an add-on does. Say the usual phrases for those
            (“drop in on the kitchen”).
          </div>
        )}
        <div>
          <Button variant="primary" icon="check"
                  disabled={busy || locked || (theKind === 'openai' ? !theUrl.trim() || !pick('model') : saved.kind === 'ollama')}
                  onClick={save}>save</Button>
        </div>
      </div>
    </Card>
  );
};

/* ============================================================== */
/* Page                                                           */
/* ============================================================== */

/* Rendered as a tab on the Settings page (not a top-level nav route), so it
 * returns a bare fragment — the Settings shell supplies the .page wrapper and
 * the page header. */
const ModelsPanel = () => {
  // Errors here stay until they are dismissed or the action is tried
  // again (useToast's `stay`, keyed per action and model); what went
  // right still fades on its own (2026-10-13: a failed pull's error was
  // gone before it could be read on a phone).
  const [fire, node, dismissToast] = useToast();
  // Installing a model pulls it from the Ollama registry: greyed while the
  // box is set to stay off the internet (Settings → Privacy → Internet).
  // The internet answer, read once for the page (the GET /api/config the
  // dashboard's shell reads too) and handed down as a prop; one read per
  // page, never one per row.
  const internetCfg = useApiObject('/api/config', { quiet: true });
  const internetOff = !!(internetCfg.data && internetCfg.data.internet_access === 'never');

  // The household's AI switch, live, and what turning it on downloads.
  const { data: aiData, refresh: refreshAi } =
    useApiObject('/api/models/ai', { refetchOnAuth: true, eventTypes: ['model_jobs.changed'] });
  const aiOn = !aiData || aiData.enabled !== false;
  const { data: hwData, loading: hwLoading, refresh: refreshHw } =
    useApiObject('/api/models/hardware');
  // The host kind, from the hardware read itself (no extra request).
  const hostKind = (hwData && hwData.host_kind) || null;
  // A Mac whose speech service hears the turns: the Speech-to-text row's
  // model is the processor's backup (Train 1 finding 14).
  const sttEng = hwData && hwData.stt && hwData.stt.engine;
  const macSttService = hostKind === 'mac' && !!sttEng && sttEng.configured === 'host';
  const { data: catalog } = useApiObject('/api/models/catalog');
  const { data: installedData, refresh: refreshInstalled } =
    useApiObject('/api/models/installed', { eventTypes: ['model_jobs.changed'] });
  // Read from the core's config registry with this caller's credential,
  // so what it holds depends on who asks: the Whisper model, device and
  // compute type are ADVANCED settings, which come back only for a live
  // admin sign-in (CORE-6). Re-read on every sign-in and sign-out.
  const { data: activeData, error: activeError, refresh: refreshActive } =
    useApiObject('/api/models/active', { refetchOnAuth: true });
  const { items: jobs, refresh: refreshJobs, reread: rereadJobs } = useApiList('/api/models/jobs',
    { eventTypes: ['model_jobs.changed'], pickItems: (d) => (d && d.jobs) || [] });
  // Open, numbers only. Fetched once per visit — a turn's timings don't
  // move while you look at the page.
  const { data: speechTimings, error: speechTimingsError, loading: speechTimingsLoading } =
    useApiObject('/api/stats/latency', { quiet: true });
  // Whether this server can train a wake word, read the way the Wake
  // words page reads it (settings.jsx WakeWordsTab: a trainer status that
  // says `requirements.unsupported`), so the summary below never promises
  // training a server can't do (sitting 2, S2-7).
  const { data: wakeTrainer } = useApiObject('/api/wake-words/trainer', { quiet: true, refetchOnAuth: true });
  const wakeTrainable = !(wakeTrainer && !wakeTrainer.enabled && wakeTrainer.requirements
                          && wakeTrainer.requirements.unsupported);

  // Re-poll hardware on a light cadence so VRAM/util stay live-ish.
  React.useEffect(() => {
    const t = setInterval(refreshHw, 5000);
    return () => clearInterval(t);
  }, [refreshHw]);
  // "Answers at once": the line and the queue, re-read every 10 s.
  const { data: slotsData, refresh: refreshSlots } =
    useApiObject('/api/models/slots', { quiet: true, refetchOnAuth: true });
  React.useEffect(() => {
    const t = setInterval(refreshSlots, 10000);
    return () => clearInterval(t);
  }, [refreshSlots]);

  // Derive the fit denominator: largest single GPU's free VRAM + a CPU
  // offload ceiling (free system RAM).
  const hw = React.useMemo(() => {
    if (!hwData) return null;
    const gpus = hwData.gpus || [];
    const largestFreeGb = gpus.length
      ? Math.max(...gpus.map((g) => (g.mem_free_mb || 0) / 1024))
      : null;
    const ram = hwData.ram;
    const ramFreeGb = ram ? (ram.total_mb - ram.used_mb) / 1024 : null;
    return { ...hwData, largestFreeGb, ramFreeGb };
  }, [hwData]);

  // Which server answers (admins; a refused read leaves the card out).
  const { data: serverData, refresh: refreshServer } =
    useApiObject('/api/models/endpoint', { quiet: true, refetchOnAuth: true });
  // Another server answers: Ollama's cards (installed, catalog, answers at
  // once) don't apply, and its models are chosen on that card.
  const remote = !!(installedData && installedData.kind === 'openai');

  const installed = (installedData && installedData.installed) || [];
  // AI off: only speech-to-text is a role this page still manages.
  const shownRole = (r) => (aiOn && !remote) || r.role === 'stt';
  const ollamaReachable = installedData ? installedData.ollama_reachable : true;
  // The configured Ollama against the oldest Domovoi runs on (GET
  // /api/models/installed `ollama_version`): said only when it is known to
  // be older, which happens with an Ollama the household brings itself.
  const ollamaVersion = installedData && installedData.ollama_version;
  const ollamaTooOld = !!(ollamaVersion && ollamaVersion.ok === false);
  const installedNames = new Set(installed.map((m) => m.name));
  const roles = (activeData && activeData.roles) || [];
  const catOllama = (catalog && catalog.ollama) || [];
  const catWhisper = (catalog && catalog.whisper) || [];
  const catalogByName = {};
  catOllama.forEach((m) => { catalogByName[m.name] = m; });

  const sttActive = roles.find((r) => r.role === 'stt');
  const whisperNames = Array.from(new Set(catWhisper.map((m) => m.name)));

  // Models with a live/recent pull job, so catalog cards show "installing…".
  const pulling = new Set(jobs.filter((j) => j.status === 'pending' || j.status === 'running')
    .map((j) => j.model));
  // The latest pull of a role's model (jobs come newest first), for the
  // row's own progress.
  const jobFor = (model) => (model
    ? jobs.find((j) => _ollamaKey(j.model) === _ollamaKey(model)) || null : null);
  // A finished pull changes a row's `installed` and the installed list the
  // role pickers offer: read both again.
  const doneJobs = jobs.filter((j) => j.status === 'done').map((j) => j.id).join(',');
  React.useEffect(() => {
    if (!doneJobs) return;
    refreshActive();
    refreshInstalled();
  }, [doneJobs, refreshActive, refreshInstalled]);

  // The downloads the Install-by-name box shows under itself, by job id
  // (BoxPullRow). Those started there, plus a running one that has nowhere
  // else on the page to show (not a catalog card, not a role's model), so
  // coming back to the page finds it at the box again.
  const [boxPulls, setBoxPulls] = React.useState({});
  React.useEffect(() => {
    setBoxPulls((cur) => {
      let next = null;
      const put = (id, e) => { if (!next) next = { ...cur }; next[id] = e; };
      for (const [id, e] of Object.entries(cur)) {
        if (!_pullActive(e.job)) continue;
        const j = jobs.find((x) => String(x.id) === id);
        if (j) {
          // Back after being given up on (an older answer of the list
          // arrived late): it is followed again.
          if (e.lost || !e.seen || !_samePull(j, e.job)) put(id, { ...e, job: j, seen: true, lost: false });
        } else if (!e.lost && (e.seen || Date.now() - e.since > 60000)) {
          put(id, { ...e, lost: true });
        }
      }
      if (catalog && activeData) {
        const elsewhere = new Set([...catOllama.map((m) => _boxKey(m.name)),
          ...roles.filter((r) => r.model).map((r) => _boxKey(r.model))]);
        for (const j of jobs) {
          if (_pullActive(j) && !cur[j.id] && !elsewhere.has(_boxKey(j.model))) {
            put(j.id, { id: j.id, model: j.model, job: j, seen: true, since: Date.now() });
            // It did start after all: the "couldn't reach" row goes.
            delete next[`refused:${_boxKey(j.model)}`];
          }
        }
      }
      return next || cur;
    });
  }, [jobs, catalog, activeData]);
  const boxList = Object.values(boxPulls).sort((a, b) => b.since - a.since);
  const boxEnded = boxList.filter((e) => e.lost || !_pullActive(e.job)).map((e) => e.id).join(',');
  React.useEffect(() => {
    if (!boxEnded) return;
    refreshInstalled();
    refreshActive();
  }, [boxEnded, refreshActive, refreshInstalled]);
  const trackBoxPull = (job, name) => setBoxPulls((cur) => {
    const model = job.model || name;
    // A new try replaces how the last one ended. A second press that was
    // refused leaves a download that is still running on screen.
    if (job.refused && Object.values(cur).some((e) => !e.lost && _pullActive(e.job)
        && _boxKey(e.model) === _boxKey(model))) return cur;
    const next = {};
    for (const [id, e] of Object.entries(cur)) {
      if (_boxKey(e.model) !== _boxKey(model)) next[id] = e;
    }
    next[job.id] = { id: job.id, model, job, seen: false, since: Date.now() };
    return next;
  });
  // The server answered with no job: said at the box too, not only in the
  // toast. Behind a sign-in prompt the prompt is the message, so the name
  // goes back in the box to press again.
  const boxRefused = (name, e) => {
    if (e && (e.authCancelled || e.loginPrompted)) { setPullName((cur) => cur || name); return; }
    const error = isInternetOffError(e) ? INTERNET_OFF_MESSAGE : apiErrorText(e);
    trackBoxPull({ id: `refused:${_boxKey(name)}`, model: name, status: 'failed', pct: null,
                   status_text: null, error, refused: true, unreachable: !(e && e.status) }, name);
  };
  const dismissBoxPull = (id) => setBoxPulls((cur) => {
    const next = { ...cur };
    delete next[id];
    return next;
  });
  const activeCardRef = React.useRef(null);
  const showActiveModels = () => {
    const el = activeCardRef.current;
    if (el && el.scrollIntoView) el.scrollIntoView({ behavior: 'smooth', block: 'start' });
  };

  // One page action: `verb` names it in an error ("Delete llama3.2:3b
  // failed: …"), `key` ties its error to it, so trying it again clears
  // the last one. okMsg (or what it returns) is the answer that fades; an
  // { error } object from it is a refusal the server answered with, and
  // stays. Behind a sign-in or pairing prompt the prompt is the message
  // (mutationErrorText, data.js).
  const guard = async (fn, okMsg, { verb, key }) => {
    if (key) dismissToast(key);
    try {
      const r = await fn();
      const msg = typeof okMsg === 'function' ? okMsg(r) : okMsg;
      if (msg && typeof msg === 'object') fire(msg.error, { stay: true, key });
      else if (msg) fire(msg);
      return r;
    } catch (e) {
      const text = isInternetOffError(e) ? INTERNET_OFF_MESSAGE : mutationErrorText(e, verb, { kept: false });
      if (text) fire(text, { stay: true, key });
    }
  };

  // The names this page knows to be real (the catalog's, and what Ollama
  // already has): what a "did you mean" may offer.
  const knownModels = [
    ...installed.map((m) => ({ name: m.name, installed: true })),
    ...catOllama.map((m) => ({ name: m.name, installed: installedNames.has(m.name) })),
  ];
  // Names a pull here was refused as not existing: never suggested again.
  const missingNames = React.useRef(new Set());

  // A pull that ended badly, said until dismissed or tried again. A name
  // the registry doesn't have gets the close matches the page knows: one
  // press installs one; one already installed is only named (pulling it
  // again could be refused the same way, e.g. a model made on this box).
  const reportPullFailure = (j) => {
    const key = `pull:${_ollamaKey(j.model)}`;
    const err = String(j.error || 'no reason given');
    if (j.status === 'cancelled') {
      fire(`Install ${j.model} stopped: ${err}`, { stay: true, key });
      return;
    }
    if (!_PULL_NAME_MISSING.test(err)) {
      fire(`Install ${j.model} failed: ${err}`, { stay: true, key });
      return;
    }
    const p = _pullParts(j.model);
    missingNames.current.add(`${p.repo}:${p.tag}`);
    const sugg = pullSuggestions(j.model, knownModels, missingNames.current);
    const pullable = sugg.filter((s) => !s.installed && !(internetOff && !_modelsLanRegistryRef(s.name)));
    let hint = '';
    if (sugg.length === 1) {
      hint = `Did you mean ${sugg[0].name}?${sugg[0].installed ? " It's already installed." : ''}`;
    } else if (sugg.length > 1) {
      hint = `Did you mean ${sugg.map((s) => (s.installed ? `${s.name} (installed)` : s.name)).join(', ')}?`;
    }
    fire(`Install ${j.model} failed: there is no model by that name`, {
      stay: true, key,
      detail: [hint, `The AI service said: ${err}`].filter(Boolean).join('\n'),
      actions: pullable.map((s) => ({
        label: `install ${s.name}`,
        title: `download ${s.name} to this server`,
        onClick: () => install(s.name, { fromBox: true }),
      })),
    });
  };

  // The pulls started here, by job id, until each one ends: how a failure
  // that comes seconds later (Ollama answers a pull of an unknown name
  // with an error line, not an HTTP error) still reaches the person who
  // pressed Install, after the job list's 30 s window has dropped it.
  const [watching, setWatching] = React.useState({});
  const watchingAny = Object.keys(watching).length > 0;
  React.useEffect(() => {
    const ids = Object.keys(watching);
    if (!ids.length) return;
    const next = { ...watching };
    let changed = false;
    for (const id of ids) {
      const w = watching[id];
      const j = jobs.find((x) => String(x.id) === id);
      if (!j) {
        // Off the list: it ended unseen over 30 s ago, or the list was
        // read before the job existed (give that a minute).
        if (w.seen || Date.now() - w.since > 60000) { delete next[id]; changed = true; }
        continue;
      }
      if (j.status === 'pending' || j.status === 'running') {
        if (!w.seen) { next[id] = { ...w, seen: true }; changed = true; }
        continue;
      }
      delete next[id];
      changed = true;
      if (j.status === 'failed' || (j.status === 'cancelled' && j.error)) reportPullFailure(j);
      else if (j.status === 'done') fire(`installed ${j.model}`);
    }
    if (changed) setWatching(next);
  }, [jobs, watching]);
  // The job list follows model_jobs events; while a pull started here or
  // shown here is open it is also re-read every few seconds, so a dropped
  // event socket (a phone waking up) can't hide its progress or how it
  // ended. A background read: it never opens a sign-in prompt.
  const polling = watchingAny || jobs.some(_pullActive)
    || boxList.some((e) => !e.lost && _pullActive(e.job));
  React.useEffect(() => {
    if (!polling) return undefined;
    const t = setInterval(() => { (rereadJobs || refreshJobs)(); }, 3000);
    return () => clearInterval(t);
  }, [polling, rereadJobs, refreshJobs]);

  // `compute` (STT catalog rows only) goes with the model, so a row that
  // says int8 really runs int8. The core refuses a pair the device can't
  // run and lists it in `rejected` — say that rather than "switched".
  // A switch that only a restart applies asks "Restart now?" (RestartAfterSave).
  const [restartAsk, setRestartAsk] = React.useState(null);
  const switchModel = (r, model, compute) =>
    guard(async () => {
      const body = { role: r.role, model };
      if (compute) body.compute_type = compute;
      let res = await apiPost('/api/models/active', body);
      // A model that runs on the internet: the server says what that means,
      // and nothing changes until it is agreed to.
      if (res && res.confirm && res.confirm.length) {
        for (const w of res.confirm) {
          if (!await askConfirm(w.text, { title: w.title, confirmLabel: 'yes, send it there' })) {
            return { ...res, rejected: {}, declined: true };
          }
        }
        res = await apiPost('/api/models/active', { ...body, confirm_internet_model: true,
                                                    model_agreement_keys: res.confirm.map((w) => w.key) });
      }
      await refreshActive();
      return res;
    }, (res) => {
      if (res && res.declined) return null;
      const rejected = Object.entries((res && res.rejected) || {});
      const restart = res && res.restart_required && res.restart_required.length;
      if (rejected.length) {
        // The model can be saved while its compute type is refused (e.g. a
        // core too old to know whisper_compute_type) — say which half landed.
        const why = rejected.map(([k, v]) => `${k} (${v})`).join('; ');
        return { error: restart ? `saved ${model}, but not: ${why}` : `not saved: ${why}` };
      }
      if (restart) setRestartAsk((n) => ({ n: (n ? n.n : 0) + 1, role: r.role, model }));
      return restart ? `saved ${model} — it takes effect after the restart below` : `switched to ${model}`;
    }, { verb: `Switch to ${model}`, key: `switch:${r.role}` });

  // The job the server answers with is watched until it ends (above).
  const install = (name, { fromBox = false } = {}) =>
    guard(async () => {
      let res;
      try {
        res = await apiPost('/api/models/pull', { model: name });
      } catch (e) {
        if (fromBox) boxRefused(name, e);
        throw e;
      }
      const job = res && res.job;
      if (job && job.id != null) {
        setWatching((w) => ({ ...w, [job.id]: { model: job.model || name, since: Date.now(), seen: false } }));
        if (fromBox) trackBoxPull(job, name);
        refreshJobs();
      }
    }, `pulling ${name}…`, { verb: `Install ${name}`, key: `pull:${_ollamaKey(name)}` });

  const cancel = (j) =>
    guard(async () => {
      await apiPost(`/api/models/pull/${j.id}/cancel`, {});
      refreshJobs();
    }, 'pull cancelled',
          { verb: `Cancel ${j.model}`, key: `cancel:${j.id}` });

  // The shared delete confirm (F-009) instead of window.confirm, so every
  // Settings delete asks the same way.
  const delConfirm = useDeleteConfirm((m) =>
    guard(async () => {
      await apiDelete(`/api/models/${encodeURIComponent(m.name)}`);
      await refreshInstalled();
      refreshActive();   // a role's model may be the one that went
    }, `deleted ${m.name}`, { verb: `Delete ${m.name}`, key: `delete:${m.name}` }));
  const del = (m) => delConfirm.request(m, {
    title: `Delete ${m.name} from disk?`,
    body: <div>The model files are removed from this machine. It can be pulled again from the catalog later.</div>,
  });

  // Speech on the Mac's graphics chip (POST /api/models/stt-engine): saved
  // to the core's .env and applied at once.
  const setSttEngine = (useHost) => guard(async () => {
    const res = await apiPost('/api/models/stt-engine', { use_host: useHost });
    refreshHw();
    return res;
  }, useHost ? 'speech is heard on the graphics chip' : 'speech is heard on the processor',
  { verb: useHost ? 'Turn graphics-chip speech on' : 'Turn graphics-chip speech off', key: 'stt-engine' });

  // The switch: saved through the core's config path; turning it on can
  // start the downloads in the same press (POST /api/models/ai). The
  // shell's nav reads features.ai again, so Chat comes and goes at once.
  const setAi = (body) => guard(async () => {
    const res = await apiPost('/api/models/ai', body);
    ((res && res.pulls) || []).forEach((job) => {
      if (job && job.id != null) {
        setWatching((w) => ({ ...w, [job.id]: { model: job.model, since: Date.now(), seen: false } }));
      }
    });
    await refreshAi();
    refreshActive();
    refreshJobs();
    try { CapabilitiesStore.ask(true); } catch { /* the nav catches up on its next read */ }
    return res;
  }, (res) => {
    const why = res && res.rejected && res.rejected.ai_features;
    if (why) return { error: saveRefusal(res, 'ai_features', why) };
    const failed = Object.entries((res && res.pull_errors) || {});
    if (failed.length) {
      return { error: `AI is on, but not downloaded: ${failed.map(([m, e]) => `${m} (${e})`).join('; ')}` };
    }
    if (!body.enabled) return 'AI chat and questions are off';
    return (res && res.pulls && res.pulls.length) ? 'AI is on, downloading the models' : 'AI chat and questions are on';
  }, { verb: body.enabled ? 'Turn AI on' : 'Turn AI off', key: 'ai-features' });

  // "Answers at once": saved through the core's config path; the core
  // checks again within seconds, so the line is read again shortly after.
  const setSlots = (mode) => guard(async () => {
    const res = await apiPost('/api/models/slots', { mode });
    refreshSlots();
    setTimeout(refreshSlots, 20000);
    return res;
  }, (res) => {
    const why = res && res.rejected && res.rejected.ollama_parallel;
    if (why) return { error: `not saved: ${why}` };
    return mode === 'auto' ? 'answers at once: automatic' : `answers at once: ${mode}`;
  }, { verb: 'Change answers at once', key: 'model-slots' });

  const [pullName, setPullName] = React.useState('');
  const submitPull = (e) => {
    e?.preventDefault?.();
    const n = pullName.trim();
    if (!n) return;
    install(n, { fromBox: true });
    setPullName('');
  };

  return (
    <React.Fragment>
      <AiFeaturesCard ai={aiData} internetOff={internetOff} onSet={setAi}/>
      <SttStatusBanner stt={hwData && hwData.stt}/>
      <SttEngineCard stt={hwData && hwData.stt} onSet={setSttEngine} hostKind={hostKind}/>
      <HardwarePanel data={hw} loading={hwLoading} onMac={hostKind === 'mac'}/>
      {aiOn && window.AiEngineVersion && (
        <div style={{ padding: '0 4px' }}><window.AiEngineVersion data={installedData}/></div>
      )}
      {aiOn && (
        <ModelServerCard saved={serverData} fire={fire}
                         onSaved={async () => {
                           await refreshServer(); await refreshInstalled();
                           refreshActive(); refreshAi();
                         }}/>
      )}
      {aiOn && !remote && (
        <ModelFitCard fit={slotsData && slotsData.fit} pulling={pulling} onDownload={install}
                      onOneAtATime={() => setSlots('1')}
                      onUse={async (model) => {
                        await switchModel({ role: 'tool' }, model);
                        refreshSlots();
                      }}/>
      )}
      {aiOn && !remote && <ModelSlotsCard slots={slotsData} onSet={setSlots}/>}

      {restartAsk && (
        <RestartAfterSave key={restartAsk.n} fire={fire}
                          words={[`the ${restartAsk.role === 'stt' ? 'speech-to-text' : restartAsk.role} model (${restartAsk.model})`]}/>
      )}
      <div ref={activeCardRef} className="models-active">
      <Card title="Active models" sub={aiOn
              ? 'One model for each job. A change that only works after Domovoi restarts is marked on its row.'
              : 'Speech recognition: rooms need it to understand you, so it stays on with AI off. A change works after Domovoi restarts.'}>
        {roles.length === 0
          ? <div style={{ padding: 14, fontSize: 12, color: 'var(--fg-muted)' }}>
              {activeMessage(activeData, activeError)}
            </div>
          : roles.filter(shownRole).map((r) => (
              <ActiveRow key={r.role} r={r} installed={installed} whisperNames={whisperNames}
                         hw={hw} catalogByName={catalogByName} onSwitch={switchModel}
                         onInstall={install} job={r.role === 'stt' ? null : jobFor(r.model)}
                         internetOff={internetOff} macSttService={macSttService}
                         sttLoaded={hwData && hwData.stt && hwData.stt.loaded ? hwData.stt.loaded.model : null}/>
            ))}
      </Card>
      </div>

      {jobs.length > 0 && (
        <Card title="Installs in progress" sub="Downloads carry on in the background, so you can leave this page.">
          {jobs.map((j) => <PullJob key={j.id} j={j} onCancel={cancel}/>)}
        </Card>
      )}

      {aiOn && !remote && (
      <Card title={`Installed (${installed.length})`}
            sub="AI models on this server. 'loaded' means it is in memory now, so it answers quickest.">
        {ollamaTooOld && (
          <div className="models-ollama-too-old" role="alert"
               style={{ padding: '10px 16px', fontSize: 13, color: 'var(--warn-ink, var(--warn))' }}>
            {`The Ollama Domovoi uses is version ${ollamaVersion.version}, and Domovoi needs ${ollamaVersion.min} or newer. `
              + 'Some models (the one that reads pictures in chat among them) won’t load until it is updated: '
              + 'update that Ollama, then reload this page.'}
          </div>
        )}
        {!ollamaReachable ? (
          <Empty title="AI service not answering" sub="Domovoi's AI service isn't answering, so the installed models can't be listed."/>
        ) : installed.length === 0 ? (
          <Empty title="No models installed" sub="Install one from the catalog below."/>
        ) : (
          installed.map((m) => <InstalledRow key={m.name} m={m} hw={hw} onDelete={del}/>)
        )}
      </Card>
      )}

      {aiOn && !remote && (
      <Card title="Browse & install"
            sub="Models picked for Domovoi, each marked with whether it fits this server. Or install another by name.">
        <form onSubmit={submitPull}
              style={{ display: 'flex', gap: 8, padding: '10px 14px', alignItems: 'center',
                       flexWrap: 'wrap', borderBottom: '1px solid var(--border-soft)' }}>
          <input value={pullName} onChange={(e) => setPullName(e.target.value)}
                 placeholder={internetOff ? 'Install from a registry in the house (e.g. nas.local/library/qwen2.5:7b)'
                                          : 'Install by name (e.g. qwen2.5:7b)'}
                 title={internetOff ? 'only a registry on this network while the internet is off' : undefined}
                 style={{ font: 'inherit', fontSize: 13, padding: '7px 10px', borderRadius: 'var(--r-sm)',
                          border: '1px solid var(--border)', background: 'var(--bg)', color: 'var(--fg)',
                          flex: 1, minWidth: 220 }}/>
          <Button variant="primary" icon="download" type="submit"
                  disabled={internetOff && !_modelsLanRegistryRef(pullName)}
                  title={internetOff && !_modelsLanRegistryRef(pullName) ? NEEDS_INTERNET_TEXT : undefined}>Install</Button>
          {internetOff && !_modelsLanRegistryRef(pullName) && <NeedsInternetNote compact/>}
        </form>
        {boxList.map((e) => (
          <BoxPullRow key={e.id} e={e} installed={installed} roles={roles}
                      onCancel={cancel} onDismiss={dismissBoxPull} onShowActive={showActiveModels}
                      onRetry={internetOff && !_modelsLanRegistryRef(e.model)
                        ? null : (name) => install(name, { fromBox: true })}/>
        ))}
        <div style={{ padding: 14, display: 'grid',
                      gridTemplateColumns: 'repeat(auto-fill, minmax(250px, 1fr))', gap: 10 }}>
          {catOllama.map((m) => (
            <CatalogCard key={m.name} m={m} hw={hw} installedNames={installedNames}
                         pulling={pulling} onInstall={install} internetOff={internetOff}/>
          ))}
        </div>
      </Card>
      )}

      <Card title="Speech recognition"
            sub="How rooms turn what you say into words. Bigger models understand more but are slower and need more memory. A change works after Domovoi restarts. 'auto' picks the best setting for this server's hardware; 'int8' uses about half the memory with nearly the same accuracy.">
        <SpeechTimingsLine data={speechTimings} error={speechTimingsError}
                           loading={speechTimingsLoading}/>
        {catWhisper.map((m, i) => (
          <SttRow key={`${m.name}-${m.compute}-${i}`} m={m} hw={hw} active={sttActive}
                  internetOff={internetOff}
                  onSelect={(row) => switchModel({ role: 'stt' }, row.name, row.compute)}/>
        ))}
      </Card>

      <Card title="Voices & wake words"
            sub="Set up in full under Settings; listed here so every model is in one place.">
        <FoldedSummary icon="volume-2" title="TTS voices"
          sub="Domovoi's voices, all on this server (Piper) — each room speaks in one." tab="voices"/>
        <FoldedSummary icon="mic" title="Wake words"
          sub={wakeTrainable
            ? 'The word each room listens for. Make your own: record clips in a room, train it here, then send it to the room.'
            : "The word each room listens for. You can record clips for your own, but this server can't train them."}
          tab="wakewords"/>
      </Card>

      {delConfirm.node}
      {node}
    </React.Fragment>
  );
};

window.ModelsPanel = ModelsPanel;
