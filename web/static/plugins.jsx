/* Plugins admin page (design §3, §7.5).
 *
 * List installed plugins (status, version, publisher, permissions),
 * install from a zip upload or a GitHub URL via the TWO-PHASE flow —
 * stage → preview → confirm — where the confirm modal renders the
 * §7.5 trust statement UNSKIPPABLY (there is no way to confirm without
 * that screen; it is the only path to the confirm endpoint), plus
 * enable / disable / upgrade and uninstall with an explicit
 * keep-vs-purge choice that shows what purge will drop.
 *
 * All mutations proxy to the CORE process with the caller's Bearer
 * forwarded — an unauthenticated click gets a 401/403 and data.js pops
 * the admin login modal automatically.
 */

const PERMISSION_LABELS = {
  network: 'makes outbound network requests',
  subprocess: 'spawns external processes on your machine',
  hardware: 'touches USB / audio hardware',
  filesystem_outside_data: 'writes files outside its own data directory',
  friend_houses: 'talks to friend houses (apps with friends)',
};

/* The trust screen's lines for a friend_houses plugin (SDK 1.19, design
 * FRIEND-HOUSES-PLUGINS §9), and its flag for one with open routes
 * (review D13). */
const FRIEND_APPS_TRUST = [
  'It talks only with friend houses an admin turns “Apps with this friend” on for, and only once an admin allows this app for them.',
  'Those friends’ houses see that this app is installed here.',
  'What a friend sends is decoded in a locked-down container first, and a friend’s words are filtered before a room says them; the chat history never keeps them.',
];
const FRIEND_APPS_OPEN_ROUTES = 'It also has endpoints anyone on your network can call without signing in. Those must never reach friend houses; check that you trust the publisher.';

/* An update's trust screen against the plugin it replaces (M6, review
 * 2026-11-23): what the new package says that the installed one didn't.
 * Empty when nothing changed, or for a first install. */
const changesFromInstalled = (installed, p) => {
  if (!installed) return [];
  const out = [];
  if ((installed.publisher || '') !== (p.publisher || '')) {
    out.push(`publisher: was ${installed.publisher || '(none)'}, now ${p.publisher || '(none)'}`);
  }
  const was = installed.permissions || {};
  const now = p.permissions || {};
  Object.entries(PERMISSION_LABELS).forEach(([k, label]) => {
    if (now[k] && !was[k]) out.push(`new: ${label}`);
  });
  return out;
};

const STATUS_PILL = {
  ok:          { tone: 'ok',   label: 'ok' },
  degraded:    { tone: 'warn', label: 'degraded' },
  load_error:  { tone: 'err',  label: 'load error' },
  uninstalled: { tone: 'idle', label: 'uninstalled' },
};

/* A refused confirm as the modal shows it: the core's own message (not
 * "422 Unprocessable Entity: {…}") and, for a failed upgrade, the
 * migrations that ran before the failure. Those never roll back — the
 * previous version comes back and runs against the newer schema — so the
 * admin is told which, per database: [[database, [file, …]], …]. */
const confirmErrorView = (e) => {
  const body = ((e && e.detail) || {}).detail;
  const err = (body && body.error) || {};
  const kept = (err.details && err.details.migrations_kept) || {};
  return {
    // A plain {detail: "…"} (the web process's own 502/503, a 403) is a
    // sentence too; only a request that got no answer at all falls back
    // to the bare error.
    message: requirementsConflictText(
      err, 'This plugin needs different package versions than Domovoi has.')
      || err.message || (typeof body === 'string' && body) || String((e && e.message) || e),
    kept: Object.entries(kept).filter(([, files]) => Array.isArray(files) && files.length > 0),
  };
};

const ConfirmError = ({ err }) => (
  <div className="err" style={{ whiteSpace: 'pre-line' }}>
    {err.message}
    {err.kept.length > 0 && (
      <div style={{ marginTop: 6 }}>
        These migrations ran before the failure and stay applied — the previous
        version is back and runs against the newer schema:
        {err.kept.map(([db, files]) => (
          <div key={db} className="mono">{files.join(', ')} · {db}</div>
        ))}
      </div>
    )}
  </div>
);

/* ---- The §7.5 trust/confirm modal ---------------------------- */
/* Rendered after Phase A returns a preview; the ONLY affordance that
 * reaches Phase B. Shows the standing trust statement, permission
 * rows, free-text warnings, the satellite payload (apt packages, the
 * root post-install script, pips, file count + size) in its own panel,
 * the routes the plugin moved off the admin gate (open to anyone, and
 * — in their own panel — open to any paired device), the pinned direct
 * requirements AND the resolved transitive tree with each dist's
 * origin, handlers + bands, publisher/license, and (github installs)
 * the source URL verbatim. */
/* Where the code comes from (1.6.0): GitHub, GitLab and Codeberg get a
 * plain line; a repo on the home network and an unknown host get the
 * server's own sentence in a warning box. The sentence is the server's
 * (git_source.py), shown as text. */
const SourceHostNote = ({ source }) => {
  if (!source || !source.label) return null;
  if (source.label_kind === 'known') {
    return <div className="meta plugin-source-host">{String(source.label)}</div>;
  }
  return (
    <div className="plugin-source-host" style={{ border: '1px solid var(--warn)', background: 'var(--err-soft)',
                  borderRadius: 'var(--r-sm)', padding: '8px 12px', fontSize: 12, lineHeight: 1.5,
                  display: 'flex', gap: 8, alignItems: 'flex-start' }}>
      <Icon name={source.label_kind === 'lan' ? 'home' : 'alert-triangle'} size={14}/>
      <span>{String(source.label)}</span>
    </div>
  );
};

const TrustConfirmModal = ({ stagedId, preview, sourceLabel, verb, installed = null, onDone, onCancel, fire }) => {
  const [busy, setBusy] = React.useState(false);
  const [err, setErr] = React.useState(null);
  const p = preview || {};
  const perms = p.permissions || {};
  const reqs = p.requirements || {};
  const sat = p.satellite || null;
  const satRoot = !!sat && ((sat.apt_packages || []).length > 0 || !!sat.post_install);
  const openEndpoints = Array.isArray(p.open_endpoints)
    ? p.open_endpoints.filter((e) => e && typeof e === 'object')
    : [];
  const deviceEndpoints = Array.isArray(p.device_endpoints)
    ? p.device_endpoints.filter((e) => e && typeof e === 'object')
    : [];
  // A plugin with device-tier GETs and no by-URL marker (SDK 1.27) keeps the
  // older rule: the dashboard's read-only media cookie, which a browser holds
  // to show the house's pictures, also opens every such read (R7F-WEB-3).
  // A method the source walk could not read (api_route without literal
  // methods, which FastAPI serves as GET; add_api_route) may be a GET.
  const olderPictureRule = deviceEndpoints.some((e) => !e.method || String(e.method).split(',').includes('GET'))
    && !deviceEndpoints.some((e) => e.by_url === true);
  // "POST /api/plugins/radio/play  · domovoi_plugin_radio.web.play_station"
  const endpointLine = (e) => (
    `${e.method || '?'} ${(e.process === 'web' ? '/api/plugins/' : '/v1/plugins/') + (p.slug || '<slug>') + (e.path || ' (path not a literal)')}`
    + (e.function ? `  · ${e.module || ''}.${e.function}` : '')
  );
  const confirm = async () => {
    setBusy(true); setErr(null);
    try {
      const res = await apiPost(`/api/plugins/install/${stagedId}/confirm`);
      // Installed but refused at load (contract check) is a 200 with
      // loaded:false — say so, with the reason, instead of "complete".
      // An upgrade of a plugin the server already runs is staged for the
      // restart instead (restart_required): installed, not loaded yet. An
      // upgrade of a disabled plugin leaves it disabled.
      if (res && res.enabled === false) {
        fire(`${verb} of ${p.name} ${p.version || ''} is installed — it stays disabled`);
      } else if (res && res.restart_required) {
        fire(`${verb} of ${p.name} ${p.version || ''} is installed — restart to finish it`);
      } else if (res && res.loaded === false) {
        fire(`${verb} of ${p.name} ${p.version || ''} did not load: ${res.error || res.status || 'load error'}`);
      } else {
        fire(`${verb} complete: ${p.name} ${p.version || ''}`);
      }
      onDone(res);
    } catch (e) {
      setErr(confirmErrorView(e));
    } finally {
      setBusy(false);
    }
  };
  // No click-outside on this one (web board F-044): the §7.5 trust screen
  // takes an explicit answer, "cancel" (or ✕) or "I trust this publisher".
  // A stray click on the dimmed page used to drop the staged upload.
  return (
    <div className="cal-modal-bg">
      <div className="cal-modal"
           style={{ width: 560, maxWidth: '94vw', maxHeight: '86vh', overflow: 'auto' }}>
        <div className="cal-modal-head">
          <div className="ttl">{verb} “{p.name || 'plugin'}” {p.version || ''}</div>
          <IconButton name="x" aria-label="close" title="close" onClick={onCancel}/>
        </div>
        <div className="cal-modal-body" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>

          {/* The standing trust statement — always shown, unskippable. The
            * browser half (FE-7): a plugin's web.scripts are evaluated in the
            * dashboard's own origin (index.html), so they run with the
            * in-memory admin bearer, the stored household token and the
            * session cookie of whoever has the dashboard open. */}
          <div style={{ border: '1px solid var(--warn)', background: 'var(--err-soft)',
                        borderRadius: 'var(--r-sm)', padding: '10px 12px', fontSize: 13, lineHeight: 1.5 }}>
            <strong>This plugin runs with full access to your Domovoi server.</strong>{' '}
            It can read and modify your library, database, configuration, and anything
            else this machine can reach. Its dashboard pages run as part of the dashboard
            in every household browser that opens it, with the same access as whoever is
            using it — a signed-in admin session and the household token included. Only
            install plugins from publishers you trust.
          </div>

          <SourceHostNote source={p.source}/>

          {installed && changesFromInstalled(installed, p).length > 0 && (
            <div className="plugin-update-changes" style={{ border: '1px solid var(--warn)', background: 'var(--err-soft)',
                          borderRadius: 'var(--r-sm)', padding: '10px 12px', fontSize: 12, lineHeight: 1.5 }}>
              <strong>Changed from the installed version {installed.version || ''}</strong>
              {changesFromInstalled(installed, p).map((c, i) => (
                <div key={i} style={{ display: 'flex', gap: 8, alignItems: 'center', padding: '3px 0' }}>
                  <Icon name="alert-triangle" size={13}/> {c}
                </div>
              ))}
            </div>
          )}

          <div style={{ display: 'grid', gridTemplateColumns: '110px 1fr', rowGap: 6, fontSize: 12 }}>
            <div className="label">publisher</div><div>{p.publisher || '—'}</div>
            <div className="label">license</div><div>{p.license || '—'}</div>
            {sourceLabel && (<><div className="label">source</div><div className="mono" style={{ wordBreak: 'break-all' }}>{sourceLabel}</div></>)}
            {p.source && p.source.commit && (<><div className="label">commit</div>
              <div className="mono plugin-source-commit" title={String(p.source.commit)}>
                {String(p.source.commit_short || p.source.commit)}{p.source.ref ? ` · ${String(p.source.ref)}` : ''}
              </div></>)}
            <div className="label">description</div><div>{p.description || '—'}</div>
          </div>

          {(Object.keys(perms).some(k => k !== 'warnings' && perms[k]) || (perms.warnings || []).length > 0) && (
            <div>
              <div className="label" style={{ marginBottom: 6 }}>what it declares it does</div>
              {Object.entries(PERMISSION_LABELS).map(([k, label]) => perms[k] && (
                <div key={k} style={{ display: 'flex', gap: 8, alignItems: 'center', fontSize: 12, padding: '3px 0' }}>
                  <Icon name="alert-triangle" size={13}/> {label}
                </div>
              ))}
              {(perms.warnings || []).map((w, i) => (
                <div key={i} style={{ display: 'flex', gap: 8, alignItems: 'center', fontSize: 12, padding: '3px 0', color: 'var(--warn-ink)' }}>
                  <Icon name="alert-octagon" size={13}/> {w}
                </div>
              ))}
            </div>
          )}

          {/* The satellite payload gets its OWN panel (never folded into a
            * permission flag): what apply-payload will install on every
            * satellite, as root, if the operator confirms. */}
          {sat && (
            <div style={{ border: '1px solid var(--warn)', background: 'var(--err-soft)',
                          borderRadius: 'var(--r-sm)', padding: '10px 12px', fontSize: 12, lineHeight: 1.5 }}>
              <div style={{ display: 'flex', gap: 8, alignItems: 'center', fontWeight: 600, marginBottom: 4 }}>
                <Icon name="radio" size={13}/> room payload
              </div>
              {satRoot ? (
                <div>
                  This plugin installs software that <strong>runs as root on every room device</strong>{' '}
                  the next time they sync.
                </div>
              ) : (
                <div>This plugin copies files onto every room device the next time they sync.</div>
              )}
              {(sat.apt_packages || []).length > 0 && (
                <div className="mono" style={{ marginTop: 4 }}>apt packages: {(sat.apt_packages || []).join(', ')}</div>
              )}
              {sat.post_install && (
                <div className="mono">post-install script (root): {sat.post_install}</div>
              )}
              {(sat.pip_requirements || []).length > 0 && (
                <div className="mono">pip requirements: {(sat.pip_requirements || []).join(', ')}</div>
              )}
              <div className="mono" style={{ color: 'var(--fg-muted)' }}>
                {sat.files_count || 0} file{sat.files_count === 1 ? '' : 's'} · {sat.payload_mb || 0} MB
              </div>
            </div>
          )}

          {/* The Docker containers the plugin says it runs (SDK 1.5): the
            * core's container guard watches these. A digest pin is what
            * lets it tell a swapped image from the real one; a tag-only
            * image is checked by name. One that needs Docker and declares
            * none still works, and simply isn't watched. */}
          {(Array.isArray(p.containers) && p.containers.length > 0) && (
            <div style={{ border: '1px solid var(--border)', borderRadius: 'var(--r-sm)',
                          padding: '10px 12px', fontSize: 12, lineHeight: 1.5 }}>
              <div style={{ display: 'flex', gap: 8, alignItems: 'center', fontWeight: 600, marginBottom: 4 }}>
                <Icon name="box" size={13}/> containers it runs (watched by the container guard)
              </div>
              {p.containers.map((c) => (
                <div key={c.id} className="mono">
                  {c.name} · {c.image} · {c.pinned ? 'pinned by digest' : 'tag only'}{c.required ? '' : ' · optional'}
                  {(c.allow || []).length > 0 ? ` · allowed: ${c.allow.join(', ')}` : ''}
                </div>
              ))}
            </div>
          )}
          {p.containers_unwatched && (
            <div style={{ fontSize: 12, color: 'var(--fg-muted)' }}>
              This plugin runs Docker containers but doesn't declare them, so the container guard
              won't watch them.
            </div>
          )}

          {perms.friend_houses && (
            <div className="plugin-friend-apps" style={{ border: '1px solid var(--border)', borderRadius: 'var(--r-sm)',
                          padding: '10px 12px', fontSize: 12, lineHeight: 1.5 }}>
              <div style={{ display: 'flex', gap: 8, alignItems: 'center', fontWeight: 600, marginBottom: 4 }}>
                <Icon name="users" size={13}/> apps with friends
              </div>
              {FRIEND_APPS_TRUST.map((line, i) => <div key={i}>{line}</div>)}
              {p.friend_houses_open_routes && (
                <div style={{ display: 'flex', gap: 8, alignItems: 'center', color: 'var(--warn-ink)', paddingTop: 4 }}>
                  <Icon name="alert-triangle" size={13}/> {FRIEND_APPS_OPEN_ROUTES}
                </div>
              )}
            </div>
          )}

          {/* Routes the plugin opted out of the admin gate: anyone on the
            * network can call these without signing in. */}
          {openEndpoints.length > 0 && (
            <div style={{ border: '1px solid var(--warn)', borderRadius: 'var(--r-sm)',
                          padding: '10px 12px', fontSize: 12, lineHeight: 1.5 }}>
              <div style={{ display: 'flex', gap: 8, alignItems: 'center', fontWeight: 600, marginBottom: 4 }}>
                <Icon name="unlock" size={13}/> endpoints anyone on your network can call without signing in
              </div>
              {openEndpoints.map((e, i) => (
                <div key={i} className="mono">{endpointLine(e)}</div>
              ))}
            </div>
          )}

          {/* Routes on the household device tier: no admin sign-in, but the
            * caller has to hold the household token (any paired browser,
            * phone or satellite). Its own panel, so "anyone" and "any
            * paired device" are never read as the same thing. */}
          {deviceEndpoints.length > 0 && (
            <div style={{ border: '1px solid var(--border)', borderRadius: 'var(--r-sm)',
                          padding: '10px 12px', fontSize: 12, lineHeight: 1.5 }}>
              <div style={{ display: 'flex', gap: 8, alignItems: 'center', fontWeight: 600, marginBottom: 4 }}>
                <Icon name="smartphone" size={13}/> routes any paired household device can call (no admin sign-in)
              </div>
              {olderPictureRule && (
                <div style={{ marginBottom: 4 }}>
                  Uses the older picture-link rule: a browser that can show this house's pictures can also read this plugin's info.
                </div>
              )}
              {deviceEndpoints.map((e, i) => (
                <div key={i} className="mono">
                  {endpointLine(e)}
                  {/* SDK 1.27 by_url: a page loads it by URL, so the
                    * dashboard's media cookie opens it too. */}
                  {e.by_url === true && <span className="dim">  · loaded by URL (opens with the dashboard's media cookie)</span>}
                </div>
              ))}
            </div>
          )}

          {(p.handlers || []).length > 0 && (
            <div>
              <div className="label" style={{ marginBottom: 6 }}>new voice commands</div>
              {(p.handlers || []).map((h) => (
                <div key={h.name} style={{ padding: '2px 0' }}>
                  {(h.corpus || []).length > 0 ? (
                    <>
                      {h.corpus.map((phrase) => (
                        <div key={phrase} style={{ fontSize: 12, padding: '1px 0' }}>
                          “{phrase}”
                        </div>
                      ))}
                      <div className="mono" style={{ fontSize: 11, color: 'var(--fg-faint)', paddingTop: 2 }}>
                        {h.label || h.name} · band {h.band}
                      </div>
                    </>
                  ) : (
                    <div className="mono" style={{ fontSize: 12 }}>
                      {h.label || h.name} · band {h.band}
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}

          {((reqs.direct || []).length > 0 || (reqs.transitive || []).length > 0) && (
            <div>
              <div className="label" style={{ marginBottom: 6 }}>
                python dependencies it will install ({(reqs.direct || []).length} direct
                · {(reqs.transitive || []).length} resolved)
              </div>
              {/* Every resolved dist names where pip would fetch it from; one
                * that is not under the configured package index is flagged
                * so the admin sees the source, not just a name and version. */}
              {(reqs.transitive || []).some((t) => t.origin_ok === false) && (
                <div style={{ display: 'flex', gap: 8, alignItems: 'center', fontSize: 12,
                              color: 'var(--warn-ink)', padding: '3px 0 6px' }}>
                  <Icon name="alert-triangle" size={13}/>
                  {(reqs.transitive || []).filter((t) => t.origin_ok === false).length} dependenc
                  {(reqs.transitive || []).filter((t) => t.origin_ok === false).length === 1 ? 'y comes' : 'ies come'}{' '}
                  from outside the configured package index
                </div>
              )}
              <div style={{ maxHeight: 140, overflow: 'auto', border: '1px solid var(--border-soft)',
                            borderRadius: 'var(--r-sm)', padding: '6px 10px' }}>
                {(reqs.direct || []).map((d, i) => (
                  <div key={`d${i}`} className="mono" style={{ fontSize: 11 }}>{d}</div>
                ))}
                {(reqs.transitive || []).map((t, i) => (
                  <div key={`t${i}`} className="mono"
                       style={{ fontSize: 11, color: t.origin_ok === false ? 'var(--warn-ink)' : 'var(--fg-faint)' }}>
                    {t.name}=={t.version}{t.hashed === false ? '  (UNHASHED)' : ''}
                    {t.origin ? `  · from ${String(t.origin).replace(/^https?:\/\//, '')}` : ''}
                    {t.origin_ok === false ? '  (NOT the configured index)' : ''}
                  </div>
                ))}
              </div>
            </div>
          )}

          {typeof p.migration_count === 'number' && p.migration_count > 0 && (
            <div className="meta">creates its own database schema · {p.migration_count} migration{p.migration_count === 1 ? '' : 's'}</div>
          )}
          {(p.capabilities || []).length > 0 && (
            <div className="meta">capabilities: {(p.capabilities || []).join(', ')}</div>
          )}
          {p.downgrade && (
            <div style={{ fontSize: 12, color: 'var(--err-ink)' }}>
              This is a DOWNGRADE — it may reintroduce vulnerabilities fixed in the newer
              version, and migrations never run backwards.
            </div>
          )}
          {err && <ConfirmError err={err}/>}
        </div>
        <div className="cal-modal-foot">
          <Button onClick={onCancel} disabled={busy}>cancel</Button>
          <Button variant="primary" icon="shield-check" onClick={confirm} disabled={busy}>
            {busy ? 'installing… (pip + migrations can take a while)' : `I trust this publisher — ${verb}`}
          </Button>
        </div>
      </div>
    </div>
  );
};

/* ---- Uninstall keep-vs-purge dialog --------------------------- */
const UninstallModal = ({ plugin, onClose, onDone, fire }) => {
  const [busy, setBusy] = React.useState(false);
  const [err, setErr] = React.useState(null);
  // Set once the uninstall went through but the plugin's own cleanup
  // (SDK 1.22 uninstall hook) failed: the dialog stays open to say so.
  const [cleanupWarning, setCleanupWarning] = React.useState(null);
  // SDK 1.22: remove a plugin with an uninstall hook without running it.
  const [skipCleanup, setSkipCleanup] = React.useState(false);
  const { data: purgeInfo } = useApiObject(`/api/plugins/${plugin.slug}/purge-preview`);
  const run = async (data) => {
    setBusy(true); setErr(null);
    try {
      const body = { data };
      if (notes && skipCleanup) body.cleanup = 'skip';
      const out = await apiPost(`/api/plugins/${plugin.slug}/uninstall`, body);
      fire(`uninstalled ${plugin.name}${data === 'purge' ? ' — data purged' : ' — data kept'}`);
      if (out && typeof out.warning === 'string' && out.warning) {
        setCleanupWarning(out.warning);
        setBusy(false);
        return;
      }
      onDone();
    } catch (e) {
      setErr(String(e.message || e));
      setBusy(false);
    }
  };
  const tables = (purgeInfo && purgeInfo.tables) || [];
  // What happens to the plugin's server: its own words when it has an
  // uninstall hook (plain text, shown as text), else, for a plugin that
  // runs containers, that uninstalling leaves them running.
  const notes = plugin.uninstall && plugin.uninstall.hook ? plugin.uninstall : null;
  // A plugin that isn't loaded (disabled, or enabled but its load failed)
  // has its cleanup code loaded once just for this; the core runs it only
  // when this version's code has run here before (R7F-PLUGRUN-2).
  const disabled = !plugin.enabled
    || (typeof plugin.status === 'string' && !['ok', 'degraded'].includes(plugin.status));
  const cleanupCanRun = !!notes && (!disabled || !!notes.has_run);
  const cleanupWillRun = cleanupCanRun && !skipCleanup;
  const containers = (plugin.containers || []).map((c) => c.name).filter(Boolean);
  // The failed-cleanup view closes on Escape too (the uninstall is done).
  React.useEffect(() => {
    if (!cleanupWarning) return undefined;
    const onKey = (e) => { if (e.key === 'Escape') onDone(); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [cleanupWarning, onDone]);
  if (cleanupWarning) {
    return (
      <div className="cal-modal-bg" onClick={onDone}>
        <div className="cal-modal" role="alertdialog" aria-label={`uninstalled ${plugin.name}`}
             onClick={(e) => e.stopPropagation()} style={{ width: 460, maxWidth: '94vw' }}>
          <div className="cal-modal-head">
            <div className="ttl">uninstalled “{plugin.name}”</div>
          </div>
          <div className="cal-modal-body" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
            <div className="err" role="alert">{cleanupWarning}</div>
            {containers.length > 0 && (
              <div style={{ fontSize: 13 }}>
                Check Settings → System → Health, or stop these containers yourself: {containers.join(', ')}.
              </div>
            )}
          </div>
          <div className="cal-modal-foot">
            <Button variant="primary" onClick={onDone}>close</Button>
          </div>
        </div>
      </div>
    );
  }
  return (
    <div className="cal-modal-bg" onClick={() => !busy && onClose()}>
      <div className="cal-modal" onClick={(e) => e.stopPropagation()} style={{ width: 460, maxWidth: '94vw' }}>
        <div className="cal-modal-head">
          <div className="ttl">uninstall “{plugin.name}”</div>
          <IconButton name="x" aria-label="close" title="close" onClick={onClose}/>
        </div>
        <div className="cal-modal-body" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
          <div style={{ fontSize: 13 }}>
            Keep the plugin's data (its database schema and data directory) so a later
            reinstall picks up where it left off — or purge everything it stored.
          </div>
          {cleanupCanRun && disabled && (
            <div style={{ fontSize: 13 }}>
              {plugin.enabled ? `${plugin.name} isn't running.` : `${plugin.name} is disabled.`} Uninstalling runs its cleanup code once
              (Domovoi loads it just for this), unless you remove it without running its code.
            </div>
          )}
          {notes && !cleanupCanRun && (
            <div style={{ fontSize: 13 }}>
              {plugin.name}'s cleanup won't run: its code has never run on this server, so
              Domovoi won't start it now. Its server may keep running.
            </div>
          )}
          {cleanupCanRun && (
            <label style={{ fontSize: 13, display: 'flex', gap: 6, alignItems: 'center' }}>
              <input type="checkbox" checked={skipCleanup} disabled={busy}
                     onChange={(e) => setSkipCleanup(e.target.checked)}/>
              {disabled ? 'Remove without running its code' : 'Remove without running its cleanup'}
            </label>
          )}
          {cleanupWillRun && (notes.keep || notes.purge) && (
            <div style={{ fontSize: 13, display: 'flex', flexDirection: 'column', gap: 4 }}>
              {notes.keep && <div><b>keep data:</b> {notes.keep}</div>}
              {notes.purge && <div><b>purge data:</b> {notes.purge}</div>}
            </div>
          )}
          {!notes && containers.length > 0 && (
            <div style={{ fontSize: 13 }}>
              Uninstalling doesn't stop its containers ({containers.join(', ')}): they keep
              running until you remove them.
            </div>
          )}
          {tables.length > 0 && (
            <div>
              <div className="label" style={{ marginBottom: 6 }}>purge would drop {purgeInfo.schema}</div>
              {tables.map((t) => (
                <div key={t.table} className="mono" style={{ fontSize: 12 }}>
                  {t.table} · {t.rows} row{t.rows === 1 ? '' : 's'}
                </div>
              ))}
            </div>
          )}
          {err && <div className="err">{err}</div>}
        </div>
        <div className="cal-modal-foot">
          <Button onClick={onClose} disabled={busy}>cancel</Button>
          <Button icon="archive" onClick={() => run('keep')} disabled={busy}>uninstall · keep data</Button>
          <Button variant="primary" icon="trash-2" onClick={() => run('purge')} disabled={busy}
                  style={{ background: 'var(--err)', borderColor: 'transparent' }}>
            uninstall · purge data
          </Button>
        </div>
      </div>
    </div>
  );
};

/* ---- Install / upgrade launcher ------------------------------- */
/* Phase A of the two-phase flow: POST the zip (multipart) or the
 * GitHub URL (JSON) to /api/plugins/install (or .../{slug}/upgrade),
 * then hand the returned {staged_id, preview} to TrustConfirmModal. */
/* The progress toast ("validating zip…") carries STAGE_TOAST, so the
 * outcome replaces it: the failure takes its place, the trust screen
 * dismisses it. Without the key the failure stacked under a progress toast
 * that still said it was validating (2026-11-02). */
const STAGE_TOAST = 'plugin-stage';
const useInstallFlow = (fire, refresh, dismissToast, plugins = []) => {
  // The plugin an upgrade replaces, for the trust screen's comparison.
  const installedOf = (slug) => (slug && (plugins || []).find((x) => x.slug === slug)) || null;
  const [staged, setStaged] = React.useState(null);  // {stagedId, preview, sourceLabel, verb}
  const fileInputRef = React.useRef(null);
  const upgradeSlugRef = React.useRef(null);

  /* data.js signs in and replays the request itself now, so an auth
   * failure reaching this far means the operator dismissed the prompt.
   * Asking again from here would only re-open the modal they closed. */
  const _wasSignInDismissed = (e) => {
    if (!e.authCancelled) return false;
    fire('sign-in cancelled — the install was not started', { key: STAGE_TOAST });
    return true;
  };

  const stageZip = async (file, slug) => {
    const fd = new FormData();
    fd.append('file', file, file.name);
    const path = slug ? `/api/plugins/${slug}/upgrade` : '/api/plugins/install';
    try {
      fire('validating zip…', { key: STAGE_TOAST });
      const res = await apiUpload(path, fd);
      dismissToast(STAGE_TOAST);
      setStaged({
        stagedId: res.staged_id, preview: res.preview,
        sourceLabel: file.name, verb: slug ? 'upgrade' : 'install',
        installed: installedOf(slug),
      });
    } catch (e) {
      if (_wasSignInDismissed(e)) return;
      // Installing a zip whose slug is already installed: re-stage the
      // same upload as an UPGRADE of that slug instead of dead-ending.
      const errInfo = (((e.detail || {}).detail || {}).error) || {};
      const existingSlug = (errInfo.details || {}).slug;
      if (!slug && errInfo.code === 'slug_exists' && existingSlug) {
        fire(`${existingSlug} is already installed — staging as an upgrade`, { key: STAGE_TOAST });
        return stageZip(file, existingSlug);
      }
      // The core's own sentence ("install failed: bundled plugins update
      // with the core — …"), not "422 Unprocessable Entity: {…}".
      reportMutationFailure(fire, slug ? 'upgrade' : 'install', e, { key: STAGE_TOAST });
    }
  };

  /* `extra`: {release_asset: true} for an update from the Plugins page —
   * the release's zip checked against its SHA256SUMS, or the tag's source
   * when the release doesn't attach both (the answer's `download` says
   * which, and the trust screen's source line repeats it). */
  const stageGithub = async (url, slug, extra = {}) => {
    const path = slug ? `/api/plugins/${slug}/upgrade` : '/api/plugins/install';
    try {
      fire('downloading + validating…', { key: STAGE_TOAST });
      const res = await apiPost(path, { source_url: url, ...extra });
      dismissToast(STAGE_TOAST);
      const dl = res.download;
      const how = !dl ? ''
        : dl.from === 'release_asset' ? ` · release file ${dl.asset}, SHA-256 matches the release's SHA256SUMS`
        : ` · the tag's source (no release zip + SHA256SUMS to check against)`;
      setStaged({
        stagedId: res.staged_id, preview: res.preview,
        sourceLabel: url + how, verb: slug ? 'upgrade' : 'install',
        installed: installedOf(slug),
      });
    } catch (e) {
      if (_wasSignInDismissed(e)) return;
      reportMutationFailure(fire, slug ? 'upgrade' : 'install', e, { key: STAGE_TOAST });
    }
  };

  const pickZip = (slug = null) => {
    upgradeSlugRef.current = slug;
    if (fileInputRef.current) fileInputRef.current.click();
  };

  const onFilePicked = (fileList) => {
    const file = fileList && fileList[0];
    if (fileInputRef.current) fileInputRef.current.value = '';
    if (!file) return;
    // The picker takes any binary (accept below), so a file that isn't a
    // zip is turned away here, plainly; the server checks the rest.
    if (!/\.zip$/i.test(file.name || '')) {
      fire("That isn't a plugin zip. Pick the plugin's .zip file.");
      return;
    }
    stageZip(file, upgradeSlugRef.current);
  };

  const modal = staged && (
    <TrustConfirmModal
      stagedId={staged.stagedId} preview={staged.preview}
      sourceLabel={staged.sourceLabel} verb={staged.verb}
      installed={staged.installed || null}
      fire={fire}
      onCancel={() => setStaged(null)}
      onDone={() => { setStaged(null); refresh(); }}/>
  );
  const fileInput = (
    // Android's picker filters by MIME type, and a zip saved on a phone is
    // often application/x-zip-compressed, application/x-zip or
    // application/octet-stream: accepting only application/zip greyed it
    // out, so a plugin couldn't be installed from a phone.
    <input ref={fileInputRef} type="file"
           accept=".zip,application/zip,application/x-zip-compressed,application/x-zip,application/octet-stream"
           style={{ display: 'none' }} onChange={(e) => onFilePicked(e.target.files)}/>
  );
  return { pickZip, stageGithub, modal, fileInput };
};

/* Live view of the browser-side plugin error pipeline (index.html's
   window.DomovoiPluginErrors) for one plugin. These are the failures the
   server can't see: the plugin's JSX failing to load/transform in this
   browser, or its page throwing while rendering. */
const useBrowserPluginErrors = (slug) => {
  const [, force] = React.useReducer((x) => x + 1, 0);
  React.useEffect(() => {
    const store = window.DomovoiPluginErrors;
    return store ? store.subscribe(force) : undefined;
  }, []);
  return (window.DomovoiPluginErrors && window.DomovoiPluginErrors.for(slug)) || [];
};

const PHASE_LABEL = { load: 'failed to load in your browser', render: 'crashed while rendering' };

/* ---- Upgrades waiting for a restart --------------------------- */
/* A running plugin can't be swapped in place — the server keeps the
 * module it imported — so its upgrade is staged: installed, migrated and
 * registered, loaded at the next restart. GET /api/config/version lists
 * what is waiting (the core's staged upgrades, plus any plugin the web
 * process still runs an older copy of); the button is the same restart
 * as Settings → About & updates. While the server says a restart is already under
 * way (restart_in_progress: pressed before a reload, in another tab, or
 * from Settings), the button is greyed and the card follows that one. */
const PluginRestartCard = ({ version, pending, fire, onSettled }) => {
  const [restarting, setRestarting] = React.useState(false);
  // The server took the restart and is away on purpose (onUnderway → onSettled).
  const [underway, setUnderway] = React.useState(false);
  // One this card isn't waiting on itself: what it runs, or null.
  const serverRuns = useServerRestartFollow({
    core: version, fire, busy: restarting, enabled: pending.length > 0, onSettled,
  });
  if (!pending.length) return null;
  const capable = !!(version && version.restart_capable);
  const updateUnit = !!(version && version.restart_mode === 'update');
  const restart = () => restartDomovoiServer({
    core: version, fire,
    question: 'Restart the Domovoi services to finish the plugin upgrade?',
    onStart: () => setRestarting(true),
    onUnderway: () => setUnderway(true),
    onSettled: () => { setUnderway(false); return onSettled ? onSettled() : undefined; },
  }).finally(() => { setUnderway(false); setRestarting(false); });
  return (
    <Card title="restart to finish the upgrade"
          sub="installed and migrated — the new version loads when the Domovoi services restart">
      <div style={{ padding: '12px 16px', display: 'flex', flexDirection: 'column', gap: 10 }}>
        <div className="mono" style={{ fontSize: 12 }}>{pending.map(pluginUpgradeLabel).join(' · ')}</div>
        {capable ? (
          <div>
            <Button variant="primary" icon="refresh-cw" onClick={restart} disabled={restarting || !!serverRuns}>
              {restarting ? (updateUnit ? 'Updating…' : 'Restarting…')
                : serverRuns ? (serverRuns.updating ? 'Updating…' : 'Restarting…')
                : 'Restart to finish the upgrade'}
            </Button>
            {underway && <div style={{ marginTop: 8 }}><RestartUnderwayNote updating={updateUnit}/></div>}
            {serverRuns && (
              <div style={{ marginTop: 8 }}>
                <RestartUnderwayNote updating={serverRuns.updating} plain={serverRuns.plain}/>
              </div>
            )}
          </div>
        ) : (
          <RestartByHandHint version={version}/>
        )}
      </div>
    </Card>
  );
};

/* With the internet answer "never", a link still works for a repo on the
 * home network (the server decides, before git runs). */
const LAN_ONLY_TEXT = 'internet access is off: only a repo on your home network can be used';

/* ---- Upgrade from a zip or a link ------------------------------ */
/* For plugins installed that way. A bundled plugin lives in the Domovoi
 * checkout and updates with it — the core refuses a zip or GitHub upgrade
 * of one, which would move its folder out of the checkout — and a
 * dev-mode plugin just restarts. */
const PluginUpgradeControls = ({ p, onUpgradeZip, onUpgradeUrl, internetOff = false }) => {
  const [ghUrl, setGhUrl] = React.useState('');
  // GitHub downloads need the internet (internetOff, read by the page); a
  // zip upgrade doesn't.
  if (p.status === 'uninstalled' || p.install_source === 'dev') return null;
  if (p.bundled) {
    return (
      <div className="meta">
        bundled with Domovoi — it updates with the Domovoi server (Settings → About & updates),
        not from a zip or GitHub
      </div>
    );
  }
  return (
    <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
      <Button icon="arrow-up-circle" onClick={() => onUpgradeZip(p.slug)}>upgrade from zip</Button>
      <input placeholder="https://host/owner/repo[@tag]" value={ghUrl}
             onChange={(e) => setGhUrl(e.target.value)}
             title={internetOff ? LAN_ONLY_TEXT : undefined}
             style={{ font: 'inherit', fontSize: 12, height: 28, padding: '0 10px', width: 280,
                      borderRadius: 'var(--r-sm)', border: '1px solid var(--border)',
                      background: 'var(--card)', color: 'var(--fg)' }}/>
      <Button icon="git-branch" disabled={!ghUrl.trim()}
              title={internetOff ? LAN_ONLY_TEXT : undefined}
              onClick={() => { onUpgradeUrl(p.slug, ghUrl.trim()); setGhUrl(''); }}>
        upgrade from a link
      </Button>
      {internetOff && <span className="meta">{LAN_ONLY_TEXT}</span>}
    </div>
  );
};

/* ---- Update checks (GET /api/plugins/updates) ------------------ */
/* Every plugin update check runs ONLY when someone clicks (owner decision
 * 2026-12-09): "Check for updates" on a plugin, or "Check all". Nothing is
 * asked by itself, so an answer, the "update" badge included, exists only
 * after a click and says when that click was ("checked today at 14:05").
 * A GitHub install asks api.github.com (never with the internet off); a
 * zip install whose homepage is a GitHub repo, the same, by its own button.
 * "Update to X.Y.Z" is the ordinary upgrade at that tag: the same
 * download, checks and trust screen, nothing installs by itself.
 * Release notes are plain text from the server, rendered as a text node
 * (never as HTML). A repo that can't be read is never called up to date. */
const checkedAgo = (sec) => {
  if (typeof sec !== 'number') return null;
  const t = new Date(sec * 1000);
  const hhmm = t.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  const today = new Date();
  const yesterday = new Date(today.getTime() - 86400000);
  if (t.toDateString() === today.toDateString()) return `today at ${hhmm}`;
  if (t.toDateString() === yesterday.toDateString()) return `yesterday at ${hhmm}`;
  return `${t.toLocaleDateString([], { day: 'numeric', month: 'short' })} at ${hhmm}`;
};

const UpdateBadge = ({ u }) => {
  if (!u || typeof u.checked_at !== 'number') return null;
  if (u.state === 'update_available') {
    return <Pill tone="warn">update {u.latest} · checked {checkedAgo(u.checked_at)}</Pill>;
  }
  if (u.state === 'tag_moved') {
    return <Pill tone="warn">tag moved · checked {checkedAgo(u.checked_at)}</Pill>;
  }
  return null;
};

/* A plugin installed from a git link (1.6.0): checked ONLY when someone
 * clicks (git ls-remote on the server, no code downloaded). The answer is
 * decided by commit; a tag that was moved on the repo is said plainly.
 * "Update to" is the normal upgrade from that tag: the same fetch, checks
 * and trust screen. Tag names and reasons are the server's, shown as text. */
const GitUpdatePanel = ({ p, u, onUpgradeUrl, onCheckSource, checking = false }) => {
  const ago = checkedAgo(u.checked_at);
  const checkBtn = (
    <Button icon="refresh-cw" disabled={checking} onClick={() => onCheckSource(p.slug)}>
      {checking ? 'checking…' : 'Check for updates'}
    </Button>
  );
  const line = (text, tone) => (
    <span className="meta plugin-update-state" style={tone ? { color: `var(--${tone}-ink)` } : undefined}>{text}</span>
  );
  let state = null;
  if (u.state === 'update_available') {
    state = (
      <>
        <Pill tone="warn">Update available: {String(u.latest)}</Pill>
        <Button variant="primary" icon="arrow-up-circle" onClick={() => onUpgradeUrl(p.slug, u.source_url)}>
          Update to {String(u.latest)}
        </Button>
        {line(`${String(u.repo || '')} · ${String(u.tag || '')}${ago ? ` · checked ${ago}` : ''} · you confirm on the trust screen`)}
      </>
    );
  } else if (u.state === 'tag_moved') {
    // Not "up to date": the code at the tag isn't what was installed.
    state = line(`The tag moved since you installed it · ${String(u.repo || '')}${ago ? ` · checked ${ago}` : ''}`, 'warn');
  } else if (u.state === 'up_to_date') {
    state = line(`up to date · ${String(u.repo || '')}${ago ? ` · checked ${ago}` : ''}`);
  } else if (u.state === 'internet_off') {
    state = line(`can't check: ${String(u.reason || NEEDS_INTERNET_TEXT)}`);
  } else if (u.state === 'unreachable') {
    state = line(`can't check for updates: ${String(u.reason || 'the repo didn\'t answer')}`, 'warn');
  } else if (u.state === 'not_checked' && u.reason) {
    state = line(`not checked: ${String(u.reason)}`);
  } else {
    state = line(`not checked for updates · ${String(u.repo || '')}`);
  }
  return (
    <div className="plugin-update plugin-git-update" style={{ display: 'flex', flexDirection: 'column', gap: 6, maxWidth: 640 }}>
      <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
        {checkBtn}
        {state}
      </div>
      {u.tag_moved && (
        <div className="meta plugin-tag-moved" style={{ color: 'var(--warn-ink)' }}>
          <Icon name="alert-triangle" size={13}/> {String(u.tag_moved)}
        </div>
      )}
    </div>
  );
};

const PluginUpdatePanel = ({ p, u, onUpdate, onCheck, checking = false, internetOff = false,
                             onUpgradeUrl, onCheckSource }) => {
  if (!u || p.status === 'uninstalled' || p.bundled || p.install_source === 'dev') return null;
  if (u.origin === 'git') {
    return <GitUpdatePanel p={p} u={u} onUpgradeUrl={onUpgradeUrl} onCheckSource={onCheckSource} checking={checking}/>;
  }
  const ago = checkedAgo(u.checked_at);
  const line = (text, tone) => (
    <div className="meta plugin-update-state" style={tone ? { color: `var(--${tone}-ink)` } : undefined}>{text}</div>
  );
  if (u.state === 'update_available') {
    return (
      <div className="plugin-update" style={{ display: 'flex', flexDirection: 'column', gap: 6, maxWidth: 640 }}>
        <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
          <Button variant="primary" icon="arrow-up-circle" disabled={internetOff}
                  title={internetOff ? NEEDS_INTERNET_TEXT : undefined}
                  onClick={() => onUpdate(p.slug, u.github_url)}>
            Update to {u.latest}
          </Button>
          <span className="meta mono">{u.repo} · {u.tag}{ago ? ` · checked ${ago}` : ''}</span>
          {internetOff && <NeedsInternetNote compact/>}
        </div>
        <div className="meta plugin-update-source">
          {u.install_from === 'release_asset'
            ? `installs the release's ${u.asset}, checked against its SHA256SUMS · you confirm on the trust screen`
            : "installs from the tag's source: this release has no zip and SHA256SUMS to check against · you confirm on the trust screen"}
        </div>
        {u.notes
          ? <div className="plugin-release-notes" style={{
                whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', fontSize: 12, maxHeight: 220,
                overflowY: 'auto', padding: '8px 10px', borderRadius: 'var(--r-sm)',
                border: '1px solid var(--border-soft)', background: 'var(--raised)', color: 'var(--fg)' }}>
              {String(u.notes)}
            </div>
          : line('no release notes')}
      </div>
    );
  }
  const at = ago ? ` · checked ${ago}` : '';
  let state;
  if (u.state === 'up_to_date') state = line(`up to date · ${u.repo}${at}`);
  // Calm on purpose: a private repo is normal (the check sends no
  // credentials), and nothing is offered that can't work.
  else if (u.state === 'unreachable') state = line(`can't check for updates (private or unreachable) · ${u.repo}${at}`);
  // M6: the address now answers for another repository; nothing is offered.
  else if (u.state === 'repo_changed') state = line(`the repository moved or changed owner · ${u.repo} · no update is offered: reinstall from its new address if you trust it`, 'warn');
  else if (u.state === 'rate_limited') state = line("can't check for updates right now (GitHub's limit) · try again later", 'warn');
  else if (u.state === 'internet_off') state = line(`can't check for updates · ${NEEDS_INTERNET_TEXT}`);
  else state = line(`not checked for updates · ${u.repo}`);
  // Every answer here came from a click; the button asks again.
  return (
    <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
      <Button icon="refresh-cw" disabled={internetOff || checking}
              title={internetOff ? NEEDS_INTERNET_TEXT : 'asks GitHub now'}
              onClick={() => onCheck(p.slug)}>
        {checking ? 'checking…' : 'Check for updates'}
      </Button>
      {state}
    </div>
  );
};

/* ---- A plugin's own settings (its FieldSpec rows) -------------- */
/* GET /api/config/editable carries them as `plugin_fields` (admin read);
 * a save is the same PATCH the Settings page makes, with `plugin` named,
 * so the core validates them through the plugin's own model and writes
 * the plugin's env file, never core's. A secret is never read back: the
 * row only says whether one is saved. */
const PluginSettingInput = ({ f, value, disabled, onChange }) => {
  const style = { font: 'inherit', fontSize: 13, minHeight: 30, padding: '0 10px', maxWidth: '100%',
                  borderRadius: 'var(--r-sm)', border: '1px solid var(--border)',
                  background: 'var(--card)', color: 'var(--fg)', boxSizing: 'border-box' };
  if (f.kind === 'bool') {
    return (
      <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 13 }}>
        <input type="checkbox" checked={!!value} disabled={disabled} aria-label={f.label}
               onChange={(e) => onChange(e.target.checked)}/>
        {value ? 'on' : 'off'}
      </label>
    );
  }
  if (f.kind === 'select') {
    const choices = (f.choices || []).map(String);
    const current = String(value ?? '');
    // A value set by hand that isn't on the list still shows.
    const all = choices.includes(current) ? choices : [current, ...choices];
    return (
      <select value={current} disabled={disabled} aria-label={f.label} style={style}
              onChange={(e) => onChange(e.target.value)}>
        {all.map((c) => <option key={c} value={c}>{c === '' ? 'not set' : c}</option>)}
      </select>
    );
  }
  const number = f.kind === 'int' || f.kind === 'float';
  return (
    <input type={number ? 'number' : f.kind === 'secret' ? 'password' : 'text'}
           value={value ?? ''} disabled={disabled} aria-label={f.label}
           min={number && f.min != null ? f.min : undefined}
           max={number && f.max != null ? f.max : undefined}
           step={number ? (f.step ?? 'any') : undefined}
           autoComplete={f.kind === 'secret' ? 'new-password' : 'off'}
           placeholder={f.kind === 'secret' ? (f.value === 'not set' ? 'type it here' : 'type a new one to replace it') : undefined}
           onChange={(e) => onChange(e.target.value)}
           style={{ ...style, width: number ? 120 : 320 }}/>
  );
};

const PluginSettings = ({ slug, rows, fire, onSaved }) => {
  // Only what the person changed: name → value.
  const [edits, setEdits] = React.useState({});
  const [errors, setErrors] = React.useState({});
  const [failed, setFailed] = React.useState(null);
  const [busy, setBusy] = React.useState(false);
  const [restart, setRestart] = React.useState(null);   // {n, words}
  if (!rows || rows.length === 0) return null;
  const groups = [];
  rows.forEach((f) => {
    let g = groups.find((x) => x.name === f.group);
    if (!g) { g = { name: f.group, rows: [] }; groups.push(g); }
    g.rows.push(f);
  });
  const set = (name, v) => {
    setEdits((prev) => ({ ...prev, [name]: v }));
    setErrors((prev) => { const next = { ...prev }; delete next[name]; return next; });
  };
  const drop = (name) => setEdits((prev) => { const next = { ...prev }; delete next[name]; return next; });
  const dirty = Object.keys(edits).length > 0;
  const save = async (changes) => {
    const bad = {};
    Object.keys(changes).forEach((name) => {
      const f = rows.find((x) => x.name === name);
      if (f && (f.kind === 'int' || f.kind === 'float') && String(changes[name]).trim() === '') {
        bad[name] = 'type a number';
      }
    });
    setErrors(bad);
    setFailed(null);
    if (Object.keys(bad).length) return;
    setBusy(true);
    try {
      const res = await apiPatch('/api/config/editable', { plugin: slug, changes });
      const rejected = (res && res.rejected) || {};
      const refused = {};
      Object.keys(rejected).forEach((k) => { if (!k.startsWith('__')) refused[k] = rejected[k]; });
      setErrors(refused);
      // Nothing was saved: what was typed stays in the boxes.
      if (rejected.__persist__) {
        setFailed({ why: 'Domovoi couldn’t write them. Nothing changed; try again.', detail: rejected.__persist__ });
        return;
      }
      if (rejected.__plugin__) {
        setFailed({ why: 'one of the values isn’t valid.', detail: rejected.__plugin__ });
        return;
      }
      // Keep what was refused, and what was typed while this was in flight.
      setEdits((prev) => {
        const next = { ...prev };
        Object.keys(changes).forEach((k) => { if (!(k in refused) && next[k] === changes[k]) delete next[k]; });
        return next;
      });
      const later = (res && res.restart_required) || [];
      if (later.length) {
        setRestart((r) => ({ n: (r ? r.n : 0) + 1,
                             words: later.map((n) => (rows.find((x) => x.name === n) || {}).label || n) }));
      } else if (Object.keys(refused).length === 0) {
        fire('settings saved');
      }
      if (onSaved) onSaved();
    } catch (e) {
      reportMutationFailure(fire, 'save', e);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="plugin-settings">
      <div className="label">settings</div>
      {groups.map((g) => (
        <div key={g.name} className="plugin-settings-group">
          <div className="eyebrow">{g.name}</div>
          {g.rows.map((f) => {
            const locked = !!f.set_in_environment;
            const value = f.name in edits ? edits[f.name] : f.kind === 'secret' ? '' : f.value;
            return (
              <div key={f.name} className="plugin-setting" data-plugin-field={f.name}>
                <div className="plugin-setting-text">
                  <div style={{ fontSize: 13, fontWeight: 500 }}>{f.label}</div>
                  <div className="meta">{f.help}</div>
                  {f.tier === 'restart' && <div className="meta">takes effect after a restart</div>}
                  {locked && <div className="meta">set in the server's environment; change it there</div>}
                </div>
                <div className="plugin-setting-control">
                  <PluginSettingInput f={f} value={value} disabled={busy || locked}
                                      onChange={(v) => (f.kind === 'secret' && v === '' ? drop(f.name) : set(f.name, v))}/>
                  {f.kind === 'secret' && (
                    <span className="meta">{f.value === 'not set' ? 'none saved' : 'one is saved'}</span>
                  )}
                  {f.kind === 'secret' && f.value !== 'not set' && !locked && (
                    <Button variant="ghost" disabled={busy} onClick={() => save({ [f.name]: '' })}>remove</Button>
                  )}
                  {errors[f.name] && <div className="err" role="alert">{errors[f.name]}</div>}
                </div>
              </div>
            );
          })}
        </div>
      ))}
      {failed && (
        <div className="err" role="alert">
          Those settings weren't saved: {failed.why}
          <details><summary>details</summary><div className="mono" style={{ overflowWrap: 'anywhere' }}>{failed.detail}</div></details>
        </div>
      )}
      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
        <Button variant="primary" icon="check" disabled={!dirty || busy} onClick={() => save(edits)}>
          {busy ? 'saving…' : 'save settings'}
        </Button>
        {dirty && <Button variant="ghost" disabled={busy}
                          onClick={() => { setEdits({}); setErrors({}); setFailed(null); }}>cancel</Button>}
      </div>
      {restart && <RestartAfterSave key={restart.n} words={restart.words} fire={fire}/>}
    </div>
  );
};

/* ---- One installed-plugin row --------------------------------- */
const PluginRow = ({ p, restartPending, onEnable, onDisable, onUninstall, onUpgradeZip, onUpgradeUrl, internetOff = false,
                     focused = false, update = null, onCheckUpdate, onUpdateRelease, checking = false,
                     onCheckSource, settings = [], fire, onSettingsSaved }) => {
  // `focused`: the address named this plugin (#plugins/<slug>, the plugin
  // frame's "manage" link): its row opens and scrolls into view.
  const [open, setOpen] = React.useState(focused);
  const rowRef = React.useRef(null);
  React.useEffect(() => {
    if (!focused) return;
    setOpen(true);
    if (rowRef.current && rowRef.current.scrollIntoView) rowRef.current.scrollIntoView({ block: 'start' });
  }, [focused]);
  const pill = STATUS_PILL[p.status] || { tone: 'idle', label: p.status };
  const perms = p.permissions || {};
  const activePerms = Object.keys(PERMISSION_LABELS).filter((k) => perms[k]);
  const browserErrors = useBrowserPluginErrors(p.slug);
  return (
    <div ref={rowRef} id={`plugin-${p.slug}`} className={focused ? 'plugin-row focused' : 'plugin-row'}
         style={{ borderBottom: '1px solid var(--border-soft)' }}>
      <div className="plugin-row-head" onClick={() => setOpen(!open)}>
        <Icon name={open ? 'chevron-down' : 'chevron-right'} size={14}/>
        <div className="plugin-row-text">
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
            <span style={{ fontWeight: 600, fontSize: 14 }}>{p.name}</span>
            <span className="mono" style={{ fontSize: 11, color: 'var(--fg-muted)' }}>v{p.version}</span>
            {p.bundled && <Pill tone="idle">bundled</Pill>}
            {p.install_source === 'dev' && <Pill tone="warn">DEV</Pill>}
            <Pill tone={pill.tone}>{pill.label}</Pill>
            {!p.enabled && p.status !== 'uninstalled' && <Pill tone="idle">disabled</Pill>}
            {restartPending && <Pill tone="warn">restart to finish the upgrade</Pill>}
            {!restartPending && <UpdateBadge u={update}/>}
            {p.containers_unwatched && p.status !== 'uninstalled' && (
              <span title="it runs Docker containers but declares none (SDK 1.5 [[containers]]), so the container guard can't watch them">
                <Pill tone="idle">containers not watched</Pill>
              </span>
            )}
          </div>
          <div style={{ fontSize: 12, color: 'var(--fg-muted)' }}>
            {p.publisher || 'unknown publisher'} · {p.license || 'no license'}
            {activePerms.length > 0 && <> · {activePerms.join(', ')}</>}
          </div>
          {p.last_error && (
            <div className={p.status === 'load_error' ? 'mono' : 'mono plugin-soft-note'}
              style={{ fontSize: 11, color: p.status === 'load_error' ? 'var(--err-ink)' : 'var(--warn-ink)', marginTop: 2 }}>
              {p.status === 'load_error' ? 'server: ' : 'note: '}{p.last_error}
            </div>
          )}
          {p.web_load_error && (
            <div className="mono" style={{ fontSize: 11, color: 'var(--err-ink)', marginTop: 2 }}>
              server web module: {p.web_load_error}
            </div>
          )}
          {(p.worker_notes || []).map((n, i) => (
            <div key={`wn${i}`} className="mono plugin-worker-note" style={{ fontSize: 11, color: 'var(--warn-ink)', marginTop: 2 }}>
              {n.worker || 'worker'}: {n.note}
            </div>
          ))}
          {(p.page_errors || []).map((msg, i) => (
            <div key={`pg${i}`} className="mono" style={{ fontSize: 11, color: 'var(--err-ink)', marginTop: 2 }}>
              web page: {msg}
            </div>
          ))}
          {browserErrors.map((e, i) => (
            <div key={i} className="mono" style={{ fontSize: 11, color: 'var(--err-ink)', marginTop: 2 }}>
              browser ({PHASE_LABEL[e.phase] || e.phase}): {e.message}{e.count > 1 ? ` ·×${e.count}` : ''}
            </div>
          ))}
        </div>
        <div className="plugin-row-actions" onClick={(e) => e.stopPropagation()}>
          {settings.length > 0 && (
            <Button icon="settings" onClick={() => setOpen(true)}>settings</Button>
          )}
          {p.status === 'uninstalled' ? (
            <Button icon="rotate-ccw" onClick={() => onEnable(p)}>reinstall</Button>
          ) : p.enabled ? (
            <Button icon="pause" onClick={() => onDisable(p)}>disable</Button>
          ) : (
            <Button icon="play" onClick={() => onEnable(p)}>enable</Button>
          )}
          {p.status !== 'uninstalled' && (
            <Button icon="trash-2" onClick={() => onUninstall(p)}>uninstall</Button>
          )}
        </div>
      </div>
      {open && (
        <div className="plugin-row-body">
          {p.description && <div style={{ fontSize: 12, color: 'var(--fg-muted)', maxWidth: 640 }}>{p.description}</div>}
          <PluginSettings slug={p.slug} rows={settings} fire={fire} onSaved={onSettingsSaved}/>
          <div className="plugin-row-facts">
            <div className="label">slug</div><div className="mono">{p.slug}</div>
            <div className="label">installed from</div>
            <div className="mono">{p.install_source}{p.source_ref ? ` · ${p.source_ref}` : ''}</div>
            {(p.provides || []).length > 0 && (<>
              <div className="label">provides</div><div className="mono">{p.provides.join(', ')}</div>
            </>)}
            {(p.handlers || []).length > 0 && (<>
              <div className="label">voice commands</div>
              <div className="mono">
                {p.handlers.map(h => {
                  const c = h.corpus || [];
                  if (c.length === 0) return `${h.name} (band ${h.band})`;
                  const more = c.length > 1 ? ` +${c.length - 1} more` : '';
                  return `“${c[0]}”${more} (${h.label || h.name})`;
                }).join(' · ')}
              </div>
            </>)}
            {(p.pages || []).length > 0 && (<>
              <div className="label">dashboard pages</div>
              <div className="mono">{p.pages.map(pg => `#${pg.route}`).join(', ')}</div>
            </>)}
            {(p.android_capabilities || []).length > 0 && (<>
              <div className="label">android</div>
              <div className="mono">{p.android_capabilities.join(', ')}</div>
            </>)}
            {(p.containers || []).length > 0 && (<>
              <div className="label">containers</div>
              <div className="mono">
                {p.containers.map((c) => `${c.name} (${c.pinned ? 'pinned by digest' : 'tag only'})`).join(', ')}
                {' · watched by the container guard'}
              </div>
            </>)}
          </div>
          {(perms.warnings || []).length > 0 && (
            <div>
              {(perms.warnings || []).map((w, i) => (
                <div key={i} style={{ display: 'flex', gap: 8, alignItems: 'center', fontSize: 12, color: 'var(--warn-ink)', padding: '2px 0' }}>
                  <Icon name="alert-octagon" size={13}/> {w}
                </div>
              ))}
            </div>
          )}
          <PluginUpdatePanel p={p} u={update} onUpdate={onUpdateRelease} onCheck={onCheckUpdate}
                             checking={checking} internetOff={internetOff}
                             onUpgradeUrl={onUpgradeUrl} onCheckSource={onCheckSource}/>
          <PluginUpgradeControls p={p} onUpgradeZip={onUpgradeZip} onUpgradeUrl={onUpgradeUrl}
                                 internetOff={internetOff}/>
        </div>
      )}
    </div>
  );
};

/* ---- The page -------------------------------------------------- */
const PluginsPage = () => {
  const [fire, toastNode, dismissToast] = useToast();
  const { data, refresh: refreshList } = useApiObject('/api/plugins', { eventTypes: ['plugins.changed'] });
  const plugins = (data && data.plugins) || [];
  // Upgrades staged for the next restart (open read, same as Settings →
  // Version): the core marks one when it confirms it, so re-read on every
  // plugins change and after each action here.
  const { data: version, refresh: refreshVersion } = useApiObject(
    '/api/config/version', { eventTypes: ['plugins.changed'], quiet: true });
  const waiting = pendingRestart(version).plugins;
  const waitingSlugs = new Set(waiting.map((w) => w.slug));
  // Update checks (open read; the core does the asking).
  const { data: updData, refresh: refreshUpdates } = useApiObject(
    '/api/plugins/updates', { eventTypes: ['plugins.changed'], quiet: true });
  const updates = (updData && updData.plugins) || {};
  // Plugins Check all covers: GitHub installs and git links. A zip with a
  // GitHub homepage only by its own button.
  const hasCheckable = Object.values(updates).some((u) => u && (u.origin === 'github' || u.origin === 'git'));
  const [checking, setChecking] = React.useState(null);  // null | '*' | slug
  // Returns the re-reads, so the restart card can wait for them (onSettled).
  const refresh = () => Promise.all([refreshList(), refreshVersion(), refreshUpdates()]);
  const flow = useInstallFlow(fire, refresh, dismissToast, plugins);
  const [ghUrl, setGhUrl] = React.useState('');
  // Installing from GitHub downloads; a zip install stays available.
  // The internet answer, read once for the page (the GET /api/config the
  // dashboard's shell reads too) and handed down as a prop; one read per
  // page, never one per row.
  const internetCfg = useApiObject('/api/config', { quiet: true });
  const internetOff = !!(internetCfg.data && internetCfg.data.internet_access === 'never');
  // Each plugin's own settings, for an admin (the read is refused otherwise).
  const admin = useAdminSignedIn();
  const { data: editable, refresh: refreshSettings } = useApiObject(
    admin ? '/api/config/editable' : null,
    { eventTypes: ['plugins.changed'], quiet: true, refetchOnAuth: true });
  const pluginFields = (admin && editable && editable.plugin_fields) || [];
  const [uninstalling, setUninstalling] = React.useState(null);
  // #plugins/<slug>: the plugin a page's frame sent us here for.
  const [focusSlug, setFocusSlug] = React.useState(() => routeParts(currentRoute())[1] || null);
  React.useEffect(() => {
    const follow = () => {
      const parts = routeParts(currentRoute());
      if (parts[0] === 'plugins') setFocusSlug(parts[1] || null);
    };
    window.addEventListener('hashchange', follow);
    return () => window.removeEventListener('hashchange', follow);
  }, []);

  // The core answers 200 with {enabled: false, status: 'load_error',
  // error} when the plugin's contract checks refuse the load (a page
  // route on a core route, say — F-026): that is a failure to show, not
  // an "enabled" toast over a row that just went red.
  const onEnable = async (p) => {
    try {
      const res = await apiPost(`/api/plugins/${p.slug}/enable`);
      if (res && res.enabled === false) fire(`enable failed: ${res.error || res.status || 'plugin did not load'}`);
      else if (res && res.restart_required) fire(`enabled ${p.name} — restart to finish its upgrade`);
      else fire(`enabled ${p.name}`);
      refresh();
    }
    catch (e) { reportMutationFailure(fire, 'enable', e); }
  };
  // "Check for updates" on one GitHub-sourced plugin (admin, gated by the core).
  const onCheckUpdates = async (slug = null) => {
    setChecking(slug || '*');
    try {
      const res = await apiPost('/api/plugins/updates/check', slug ? { slug } : {});
      const found = Object.values((res && res.plugins) || {}).filter((u) => u.state === 'update_available');
      fire(found.length ? `${found.length} update${found.length === 1 ? '' : 's'} available` : 'checked for updates');
      refreshUpdates();
    }
    catch (e) { reportMutationFailure(fire, 'update check', e); }
    finally { setChecking(null); }
  };
  // "Check for updates" / "Check all" for plugins from a git link (admin,
  // gated by the core). Never automatic; nothing upgrades by itself.
  const onCheckSources = async (slug = null) => {
    setChecking(slug || 'git*');
    try {
      const res = await apiPost(slug ? `/api/plugins/${slug}/check-source` : '/api/plugins/sources/check-all', {});
      const found = Object.values((res && res.plugins) || {})
        .filter((u) => u.state === 'update_available');
      fire(found.length ? `${found.length} update${found.length === 1 ? '' : 's'} available` : 'checked for updates');
      refreshUpdates();
    }
    catch (e) { reportMutationFailure(fire, 'update check', e); }
    finally { setChecking(null); }
  };
  const onDisable = async (p) => {
    try { await apiPost(`/api/plugins/${p.slug}/disable`); fire(`disabled ${p.name}`); refresh(); }
    catch (e) { reportMutationFailure(fire, 'disable', e); }
  };

  return (
    <div className="page">
      <PageHeader
        title="Plugins"
        sub="voice commands, workers, dashboard pages and Android screens — installable, from publishers you choose to trust"
        actions={
          <>
            {flow.fileInput}
            <Button variant="primary" icon="upload" onClick={() => flow.pickZip(null)}>
              Install from zip
            </Button>
          </>
        }
      />

      <PluginRestartCard version={version} pending={waiting} fire={fire} onSettled={refresh}/>

      <Card title="install from a link"
            sub="a public git repo on GitHub, GitLab, Codeberg or your own server (https) — the repo (or tag) must contain a domovoi-plugin.toml at its root">
        <div style={{ padding: '12px 16px', display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
          <input placeholder="https://host/owner/repo[@tag]" value={ghUrl}
                 onChange={(e) => setGhUrl(e.target.value)}
                 title={internetOff ? LAN_ONLY_TEXT : undefined}
                 onKeyDown={(e) => { if (e.key === 'Enter' && ghUrl.trim()) { flow.stageGithub(ghUrl.trim(), null); setGhUrl(''); } }}
                 style={{ flex: '1 1 300px', maxWidth: 480, font: 'inherit', fontSize: 13, height: 30,
                          padding: '0 10px', borderRadius: 'var(--r-sm)', border: '1px solid var(--border)',
                          background: 'var(--card)', color: 'var(--fg)' }}/>
          <Button variant="primary" icon="git-branch" disabled={!ghUrl.trim()}
                  title={internetOff ? LAN_ONLY_TEXT : undefined}
                  onClick={() => { flow.stageGithub(ghUrl.trim(), null); setGhUrl(''); }}>
            fetch & preview
          </Button>
          {internetOff
            ? <span className="meta">{LAN_ONLY_TEXT}</span>
            : <span className="meta">nothing runs until you confirm the trust screen</span>}
        </div>
      </Card>

      <Card title="installed" sub={`${plugins.length} plugin${plugins.length === 1 ? '' : 's'} registered`}
            action={hasCheckable && (
              <Button icon="refresh-cw" disabled={checking !== null}
                      title="asks each plugin's repo now, one at a time; nothing is checked by itself"
                      onClick={() => onCheckSources(null)}>
                {checking === 'git*' ? 'checking…' : 'Check all'}
              </Button>
            )}>
        {plugins.length === 0 ? (
          <Empty title="no plugins installed"
                 sub="install one from a zip or a GitHub URL — bundled plugins appear here automatically on first boot"/>
        ) : (
          <div>
            {plugins.map((p) => (
              <PluginRow key={p.slug} p={p} restartPending={waitingSlugs.has(p.slug)}
                         focused={p.slug === focusSlug}
                         onEnable={onEnable} onDisable={onDisable}
                         onUninstall={setUninstalling}
                         onUpgradeZip={(slug) => flow.pickZip(slug)}
                         onUpgradeUrl={(slug, url) => flow.stageGithub(url, slug)}
                         internetOff={internetOff}
                         update={updates[p.slug] || null}
                         onCheckUpdate={onCheckUpdates}
                         onCheckSource={onCheckSources}
                         onUpdateRelease={(slug, url) => flow.stageGithub(url, slug, { release_asset: true })}
                         checking={checking === p.slug}
                         settings={pluginFields.filter((f) => f.plugin === p.slug)}
                         fire={fire} onSettingsSaved={refreshSettings}/>
            ))}
          </div>
        )}
      </Card>

      <div className="meta" style={{ maxWidth: 680 }}>
        Plugins are ordinary Python running inside your Domovoi server — there is no
        sandbox. The admin password gates who can install; the trust screen tells you
        what you're agreeing to. A running plugin's code can't be swapped in place, so
        its upgrade finishes when the Domovoi services restart — this page offers the
        restart when one is waiting.
      </div>

      {flow.modal}
      {uninstalling && (
        <UninstallModal plugin={uninstalling} fire={fire}
                        onClose={() => setUninstalling(null)}
                        onDone={() => { setUninstalling(null); refresh(); }}/>
      )}
      {toastNode}
    </div>
  );
};

window.PluginsPage = PluginsPage;
