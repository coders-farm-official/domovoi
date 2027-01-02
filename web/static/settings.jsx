/* Settings page — the server's management surface, split into tabs.
 *
 * Consolidates what used to be three separate places:
 *   • Greetings    — the wake-word greeting bank (client_greetings)
 *   • Voices       — the TTS voice registry (voices)
 *   • Configuration — editable domovoi config (was the gear modal)
 *
 * Configuration is intentionally the LAST tab — it's the heaviest / most
 * dangerous surface, so the everyday tabs (greetings, voices) come first.
 * The config panel reuses ConfigField / _groupBy / _cfgInput from
 * components.jsx; the old modal shell is gone.
 */

/* ============================================================ */
/* Greetings tab                                                */
/* ============================================================ */
/*
 * Edits the short lines a satellite says when it hears the wake word,
 * before it listens (its `[wake] ack_mode` "greeting", the default).
 * Every mutation pings the server to re-render the clips and push
 * them live to connected satellites, so a change is audible within seconds
 * — no restart. `{name}` is replaced with the bot's name at render time.
 *
 * Data:
 *   GET    /api/greetings        · the bank
 *   POST   /api/greetings        · add
 *   PATCH  /api/greetings/{id}   · edit text / category / enabled
 *   DELETE /api/greetings/{id}   · remove
 */

const GREETING_CATEGORIES = ['generic', 'funny'];

const _greetingFieldStyle = {
  font: 'inherit', fontSize: 13, padding: '7px 10px', borderRadius: 'var(--r-sm)',
  border: '1px solid var(--border)', background: 'var(--bg)', color: 'var(--fg)',
};

const GreetingRow = ({ g, onSave, onToggle, onDelete }) => {
  const [editing, setEditing] = React.useState(false);
  const [text, setText] = React.useState(g.text);
  const [category, setCategory] = React.useState(g.category);

  const save = () => {
    const t = text.trim();
    if (!t) return;
    onSave(g, { text: t, category });
    setEditing(false);
  };

  if (editing) {
    return (
      <div style={{ display: 'flex', gap: 8, padding: '8px 14px', alignItems: 'center',
                    borderBottom: '1px solid var(--border-soft)' }}>
        <input value={text} onChange={(e) => setText(e.target.value)} autoFocus
               style={{ ..._greetingFieldStyle, flex: 1 }}/>
        <select value={category} onChange={(e) => setCategory(e.target.value)} style={_greetingFieldStyle}>
          {GREETING_CATEGORIES.map((c) => <option key={c} value={c}>{c}</option>)}
        </select>
        <Button variant="primary" onClick={save}>Save</Button>
        <Button variant="ghost"
                onClick={() => { setEditing(false); setText(g.text); setCategory(g.category); }}>
          Cancel
        </Button>
      </div>
    );
  }

  return (
    <div style={{ display: 'flex', alignItems: 'center', gap: 10, padding: '8px 14px',
                  borderBottom: '1px solid var(--border-soft)', opacity: g.enabled ? 1 : 0.45 }}>
      <div style={{ flex: 1, fontSize: 13 }}>{g.text}</div>
      <Pill tone={g.category === 'funny' ? 'live' : 'idle'}>{g.category}</Pill>
      <Button variant="ghost" onClick={() => onToggle(g)}>{g.enabled ? 'on' : 'off'}</Button>
      <IconButton name="pencil" title="edit" onClick={() => setEditing(true)}/>
      <IconButton name="trash-2" title="delete" onClick={() => onDelete(g)}/>
    </div>
  );
};

const AddGreeting = ({ onAdd }) => {
  const [text, setText] = React.useState('');
  const [category, setCategory] = React.useState('generic');
  const submit = (e) => {
    e?.preventDefault?.();
    const t = text.trim();
    if (!t) return;
    onAdd(t, category);
    setText('');
  };
  return (
    <form onSubmit={submit}
          style={{ display: 'flex', gap: 8, padding: '10px 14px', alignItems: 'center', flexWrap: 'wrap' }}>
      <input value={text} onChange={(e) => setText(e.target.value)}
             placeholder="New greeting…  (use {name} for the bot's name)"
             style={{ ..._greetingFieldStyle, flex: 1, minWidth: 220 }}/>
      <select value={category} onChange={(e) => setCategory(e.target.value)} style={_greetingFieldStyle}>
        {GREETING_CATEGORIES.map((c) => <option key={c} value={c}>{c}</option>)}
      </select>
      <Button variant="primary" icon="plus" type="submit">Add</Button>
    </form>
  );
};

const GreetingsPanel = () => {
  const { items, loading, refresh } = useApiList('/api/greetings');
  const [fire, node] = useToast();

  const guard = async (fn, okMsg) => {
    try {
      await fn();
      if (okMsg) fire(okMsg);
      await refresh();
    } catch (e) {
      fire(`failed: ${e.message || e}`);
    }
  };

  const add = (text, category) =>
    guard(() => apiPost('/api/greetings', { text, category }), 'greeting added');
  const save = (g, patch) =>
    guard(() => apiPatch(`/api/greetings/${g.id}`, patch), 'greeting updated');
  const toggle = (g) =>
    guard(() => apiPatch(`/api/greetings/${g.id}`, { enabled: !g.enabled }));
  // Deletes confirm first (F-009) — the trash icon used to be the delete.
  const del = useDeleteConfirm((g) =>
    guard(() => apiDelete(`/api/greetings/${g.id}`), 'greeting removed'));
  const remove = (g) => del.request(g, {
    title: 'Delete this greeting?',
    body: <div>“{g.text}” leaves the {g.category} bank and rooms stop playing it. This can’t be undone.</div>,
  });

  const generic = items.filter((g) => g.category === 'generic');
  const funny = items.filter((g) => g.category === 'funny');

  return (
    <React.Fragment>
      <Card title="Add a greeting"
            sub="Changes re-render and reach connected rooms within seconds. Use {name} for the bot's name.">
        <AddGreeting onAdd={add}/>
      </Card>

      {loading ? null : items.length === 0 ? (
        <Empty title="No greetings yet" sub="Add one above to get started."/>
      ) : (
        <React.Fragment>
          <Card title={`Generic (${generic.length})`} sub="The everyday ones — picked most often.">
            {generic.map((g) => (
              <GreetingRow key={g.id} g={g} onSave={save} onToggle={toggle} onDelete={remove}/>
            ))}
          </Card>
          <Card title={`Funny (${funny.length})`} sub="Sprinkled in occasionally.">
            {funny.map((g) => (
              <GreetingRow key={g.id} g={g} onSave={save} onToggle={toggle} onDelete={remove}/>
            ))}
          </Card>
        </React.Fragment>
      )}
      {del.node}
      {node}
    </React.Fragment>
  );
};

/* ============================================================ */
/* Voices tab                                                   */
/* ============================================================ */
/*
 * Each satellite speaks in one registered voice; the server renders
 * that room's responses + greeting clips in it. Manage the registry here:
 * upload a local Piper model (.onnx + .onnx.json), set the default,
 * rename, delete. Every mutation pings the server to re-render clips and
 * push them to satellites. (The Microsoft Edge cloud voices were dropped
 * on 2026-10-12.)
 *
 * Data:
 *   GET    /api/voices            · the registry (each row's `sample` and `problem`)
 *   POST   /api/voices/piper      · upload a Piper model (multipart)
 *   PATCH  /api/voices/{id}       · rename / set default
 *   DELETE /api/voices/{id}       · remove (refuses the default)
 */

// The Voices page's fields are the dashboard's own (`cal-inp`: the card
// colour, the theme's border, the brand focus ring, light and dark); these
// styles only lay them out.
const _voiceFieldLayout = { minWidth: 0, boxSizing: 'border-box', maxWidth: '100%' };

// A file picker in the dashboard's style, not the browser's raw "Choose
// File" button: a themed button opens the hidden input, and the chosen
// file's name (or "no file chosen") sits beside it.
const VoiceFilePick = ({ label, accept, file, onPick, disabled = false }) => {
  const ref = React.useRef(null);
  return (
    <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', minWidth: 0 }}>
      <input ref={ref} type="file" accept={accept} hidden aria-label={label}
             onChange={(e) => {
               onPick((e.target.files && e.target.files[0]) || null);
               e.target.value = '';   // picking the same file again still counts
             }}/>
      <Button type="button" icon="file" disabled={disabled}
              onClick={() => ref.current && ref.current.click()}>{label}</Button>
      <span title={file ? file.name : undefined}
            style={{ fontSize: 12, color: file ? 'var(--fg)' : 'var(--fg-muted)', minWidth: 0, maxWidth: '100%',
                     overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', flex: '1 1 120px' }}>
        {file ? file.name : 'no file chosen'}
      </span>
    </div>
  );
};

// A play button plays the voice it names, or is not shown (owner,
// 2026-10-12). The server says what each voice can play: "voice" (it
// speaks live), "clip" (a shipped voice not downloaded yet: its built-in
// Ogg Opus clip, which this browser must be able to play) or null.
const VOICE_CLIP_PLAYABLE = (() => {
  try { return !!new Audio().canPlayType('audio/ogg; codecs=opus'); } catch { return false; }
})();
const voiceSamplePlayable = (source) => source === 'voice' || (source === 'clip' && VOICE_CLIP_PLAYABLE);

const VoiceRow = ({ v, sampling, onPlay, onRename, onSetDefault, onDelete }) => {
  const [editing, setEditing] = React.useState(false);
  const [name, setName] = React.useState(v.name);

  const save = () => {
    const t = name.trim();
    if (!t || t === v.name) { setEditing(false); setName(v.name); return; }
    onRename(v, t);
    setEditing(false);
  };

  // A voice that can't speak here keeps no play button (the system voice
  // would answer), and says why instead. A Microsoft Edge row left from an
  // older release goes when the server restarts: no "make default" for it.
  const playable = v.sample === undefined || voiceSamplePlayable(v.sample);
  const dropped = v.engine === 'edge';
  return (
    <div style={{ display: 'flex', alignItems: 'center', gap: 10, padding: '8px 14px',
                  borderBottom: '1px solid var(--border-soft)', flexWrap: 'wrap' }}>
      {playable
        ? <IconButton name={sampling ? 'loader' : 'play'}
                      title={sampling ? 'Synthesizing…' : 'Play a sample'}
                      disabled={sampling} onClick={() => onPlay(v)}/>
        : <span style={{ width: 28, flex: 'none' }} aria-hidden="true"/>}
      {editing ? (
        <input className="cal-inp" value={name} onChange={(e) => setName(e.target.value)} autoFocus
               aria-label="Voice name" onKeyDown={(e) => e.key === 'Enter' && save()}
               style={{ ..._voiceFieldLayout, flex: 1, minWidth: 120 }}/>
      ) : (
        <div style={{ flex: 1, minWidth: 120 }}>
          <div style={{ fontSize: 14, fontWeight: 500 }}>{v.name}</div>
          {v.problem && (
            <div style={{ fontSize: 12, color: 'var(--warn-ink)' }}>
              Can’t speak here: {v.problem}. {dropped
                ? 'It goes when the server restarts; rooms set to it speak in the default voice.'
                : 'Rooms set to it speak with the system voice.'}
            </div>
          )}
        </div>
      )}
      <span style={{ fontSize: 12, color: 'var(--fg-muted)', maxWidth: 200,
                     overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
        {v.model_ref}
      </span>
      {v.is_default
        ? <Pill tone="live">default</Pill>
        : !dropped && <Button variant="ghost" onClick={() => onSetDefault(v)}>make default</Button>}
      {editing
        ? <Button variant="primary" onClick={save}>Save</Button>
        : <IconButton name="pencil" title="rename" onClick={() => setEditing(true)}/>}
      {!v.is_default && <IconButton name="trash-2" title="delete" onClick={() => onDelete(v)}/>}
    </div>
  );
};

const UploadPiper = ({ onUpload }) => {
  const [name, setName] = React.useState('');
  const [onnx, setOnnx] = React.useState(null);
  const [json, setJson] = React.useState(null);
  const [busy, setBusy] = React.useState(false);
  // "Upload voice" can only work with a name and both files: until then it
  // is greyed and says what is missing.
  const missing = [!name.trim() && 'a name', !onnx && 'the model', !json && 'the config'].filter(Boolean);

  const submit = async (e) => {
    e?.preventDefault?.();
    const n = name.trim();
    if (!n || !onnx || !json) return;
    setBusy(true);
    try {
      await onUpload(n, onnx, json);
      setName('');
      setOnnx(null);
      setJson(null);
    } finally {
      setBusy(false);
    }
  };

  return (
    <form onSubmit={submit}
          style={{ display: 'flex', flexDirection: 'column', gap: 10, padding: '10px 14px' }}>
      <input className="cal-inp" value={name} onChange={(e) => setName(e.target.value)} placeholder="Name (e.g. Ryan)"
             aria-label="Name" style={{ ..._voiceFieldLayout, width: 240 }}/>
      {/* Android's picker filters by MIME type, and .onnx has none of its
          own: application/octet-stream keeps it pickable on a phone. */}
      <VoiceFilePick label="Model (.onnx)" accept=".onnx,application/octet-stream" file={onnx} onPick={setOnnx} disabled={busy}/>
      <VoiceFilePick label="Config (.onnx.json)" accept=".json,application/json,text/plain,application/octet-stream" file={json} onPick={setJson} disabled={busy}/>
      <div>
        <Button variant="primary" icon="upload" type="submit" disabled={busy || missing.length > 0}
                title={missing.length ? `Choose ${missing.join(', ')} first` : undefined}>
          {busy ? 'Uploading…' : 'Upload voice'}
        </Button>
      </div>
    </form>
  );
};

/*
 * Domovoi's own voice (above the registry): which of the three public-
 * domain voices the server speaks with, and the "say it like" list that
 * tells the text-to-phoneme converter how to say a word. The phone reads
 * the same thing (GET /api/voice) so it sounds the same.
 *
 * Data:
 *   GET    /api/voice                          · voices, server_voice, pronunciations (device tier)
 *   GET    /api/voice/sample/{id}              · a sample in one voice (device tier)
 *   PUT    /api/voice/server                   · {voice} (admin)
 *   POST   /api/voice/pronunciations           · {word, say_like} (admin)
 *   DELETE /api/voice/pronunciations/{word}    · (admin)
 *   POST   /api/voice/pronunciations/defaults  · put the shipped entries back (admin)
 *   POST   /api/voice/pronunciations/preview   · {word, say_like, voice?} → WAV (device tier)
 */

const SAY_LIKE_HELP = 'Write it the way it sounds, in plain letters, the syllables split by hyphens and the '
  + 'stressed one in CAPITALS: Domovoi = DOH-moe-voy, Camryn = KAM-ren, Siobhan = shiv-AWN, Nguyen = win. '
  + 'The other syllables are said lightly. Sounds as dictionaries spell them: uh (but), ay (say), ee (see), '
  + 'oh (go), oo (too), ow (now), zh (measure). Advanced: the voice’s own phonemes between slashes, /wɪn/ '
  + '(hover a play button you have heard to see them).';

const VoiceSettingsCards = ({ fire }) => {
  const { data, loading, error, refresh } = useApiObject('/api/voice');
  // What each voice's play button can play (live, its clip, or nothing).
  const { data: sampleInfo } = useApiObject('/api/voice/samples', { quiet: true });
  const admin = useAdminSignedIn();
  const [current, setCurrent] = React.useState(null);
  const [busy, setBusy] = React.useState(null);      // what is playing / saving
  const [word, setWord] = React.useState('');
  const [sayLike, setSayLike] = React.useState('');
  // The voice's phonemes of each word heard here (lower-cased word -> the
  // string): advanced detail, on the play buttons' hover, not in the toast.
  const [heard, setHeard] = React.useState({});
  const audioRef = React.useRef(null);
  const view = current || data;

  React.useEffect(() => { setCurrent(null); }, [data]);

  const stopAudio = () => {
    if (audioRef.current) { audioRef.current.pause(); audioRef.current = null; }
  };
  React.useEffect(() => stopAudio, []);

  // Play a WAV the server synthesizes; `key` marks which button is busy.
  // `say`: a "say it like" preview, toasted in plain words ("Camryn →
  // KAM-ren"), its phonemes kept for the button's hover.
  const playFrom = async (key, path, opts, say) => {
    stopAudio();
    setBusy(key);
    try {
      const r = await apiFetchRaw(path, opts || {});
      const phon = r.headers.get('X-Phonemes');
      if (say) {
        fire(`🔊 ${say.word} → ${say.sayLike}`);
        if (phon) setHeard((h) => ({ ...h, [say.word.toLowerCase()]: decodeURIComponent(phon) }));
      }
      const said = r.headers.get('X-Sample-Text');
      if (said) fire(`🔊 ${decodeURIComponent(said)}`);
      const url = URL.createObjectURL(await r.blob());
      const audio = new Audio(url);
      audioRef.current = audio;
      const done = () => { setBusy(null); URL.revokeObjectURL(url); };
      audio.onended = done;
      audio.onerror = () => { fire('playback failed'); done(); };
      await audio.play();
    } catch (e) {
      reportMutationFailure(fire, 'Play', e);
      setBusy(null);
    }
  };

  const save = async (key, fn, okMsg) => {
    setBusy(key);
    try {
      const next = await fn();
      if (next) setCurrent(next);
      if (okMsg) fire(okMsg);
      return true;
    } catch (e) {
      reportMutationFailure(fire, 'Save', e, { kept: true });
      return false;
    } finally {
      setBusy(null);
    }
  };

  const pickVoice = (v) => save(`use:${v.id}`,
    () => apiFetch('/api/voice/server', { method: 'PUT', body: JSON.stringify({ voice: v.id }) }),
    `${v.name} is now the server's voice; the clips re-render in it`);
  const preview = (w, s) => playFrom(`say:${w}`, '/api/voice/pronunciations/preview', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ word: w, say_like: s }),
  }, { word: w, sayLike: s });
  // "Hear it", with the voice's phonemes on hover once it has been heard.
  const hearTitle = (w, base) => {
    const ph = heard[(w || '').toLowerCase()];
    return ph ? `${base} (the voice’s phonemes: /${ph.replace(/[.!?]$/, '')}/)` : base;
  };
  const addEntry = async (e) => {
    if (e && e.preventDefault) e.preventDefault();
    const w = word.trim(); const s = sayLike.trim();
    if (!w || !s) return;
    const ok = await save('add', () => apiPost('/api/voice/pronunciations', { word: w, say_like: s }),
      `${w} = ${s} saved`);
    if (ok) { setWord(''); setSayLike(''); }
  };
  const removeEntry = (p) => save(`del:${p.word}`,
    () => apiDelete(`/api/voice/pronunciations/${encodeURIComponent(p.word)}`),
    `${p.word} is left to the converter again`);
  const restoreDefaults = () => save('defaults',
    () => apiPost('/api/voice/pronunciations/defaults', {}), 'the shipped entries are back');

  if (loading && !view) return null;
  if (!view) {
    return (
      <Card title="Domovoi's voice" sub="Could not load the voice settings.">
        <div style={{ padding: '10px 14px', fontSize: 13 }}>
          {error ? apiErrorText(error, 160) : 'No answer.'}{' '}
          <Button variant="ghost" onClick={refresh}>Try again</Button>
        </div>
      </Card>
    );
  }
  const lock = admin ? undefined : 'Sign in as an admin to change this';

  return (
    <React.Fragment>
      <Card title="Domovoi's voice"
            sub="The voice the server speaks in (rooms that picked their own keep it). All three are public domain and run on this server.">
        {view.voices.map((v) => {
          const inUse = v.id === view.server_voice;
          return (
            <div key={v.id} style={{ display: 'flex', alignItems: 'center', gap: 10, padding: '8px 14px',
                                     borderBottom: '1px solid var(--border-soft)', flexWrap: 'wrap' }}>
              {voiceSamplePlayable(sampleInfo?.samples?.[v.id])
                ? <IconButton name={busy === `play:${v.id}` ? 'loader' : 'play'}
                              title={sampleInfo.samples[v.id] === 'clip'
                                ? 'Play a sample (a short built-in clip: the voice isn’t downloaded yet)'
                                : 'Play a sample'}
                              disabled={!!busy} onClick={() => playFrom(`play:${v.id}`, `/api/voice/sample/${v.id}`)}/>
                : <span style={{ width: 28, flex: 'none' }} aria-hidden="true"/>}
              <div style={{ flex: 1, minWidth: 140 }}>
                <div style={{ fontSize: 14, fontWeight: 500 }}>{v.name}</div>
                <div style={{ fontSize: 12, color: 'var(--fg-muted)' }}>{v.sex} · {v.id}</div>
              </div>
              {inUse
                ? <Pill tone="live">in use</Pill>
                : <Button variant="ghost" disabled={!admin || !!busy} title={lock}
                          onClick={() => pickVoice(v)}>use this voice</Button>}
            </div>
          );
        })}
      </Card>

      <Card title="Say it like"
            sub="How Domovoi says the words it gets wrong: names, brands, the house's own words."
            action={admin && <Button variant="ghost" disabled={!!busy} onClick={restoreDefaults}
                                     title="Domovoi, Domo and Nguyen as shipped">put back the defaults</Button>}>
        {view.pronunciations.length === 0 && (
          <div style={{ padding: '10px 14px', fontSize: 13, color: 'var(--fg-muted)' }}>
            Nothing on the list: the converter decides every word.
          </div>
        )}
        {view.pronunciations.map((p) => (
          <div key={p.word} style={{ display: 'flex', alignItems: 'center', gap: 10, padding: '8px 14px',
                                     borderBottom: '1px solid var(--border-soft)', flexWrap: 'wrap' }}>
            <IconButton name={busy === `say:${p.word}` ? 'loader' : 'play'} title={hearTitle(p.word, 'Hear it')}
                        disabled={!!busy} onClick={() => preview(p.word, p.say_like)}/>
            <div style={{ flex: 1, minWidth: 100, fontSize: 14, fontWeight: 500 }}>{p.word}</div>
            <div style={{ flex: 1, minWidth: 100, fontSize: 14, fontFamily: 'var(--font-mono, monospace)' }}>{p.say_like}</div>
            {admin && <IconButton name="trash-2" title="take it off the list" disabled={!!busy}
                                  onClick={() => removeEntry(p)}/>}
          </div>
        ))}
        <form onSubmit={addEntry}
              style={{ display: 'flex', gap: 8, padding: '10px 14px', alignItems: 'center', flexWrap: 'wrap' }}>
          <input className="cal-inp" value={word} onChange={(e) => setWord(e.target.value)} placeholder="Word (e.g. Camryn)"
                 aria-label="Word" maxLength={48} style={{ ..._voiceFieldLayout, flex: '1 1 140px' }}/>
          <input className="cal-inp" value={sayLike} onChange={(e) => setSayLike(e.target.value)}
                 placeholder="Say it like (e.g. KAM-ren)" aria-label="Say it like" maxLength={100}
                 style={{ ..._voiceFieldLayout, flex: '3 1 180px' }}/>
          {/* type="button": a plain button in this form would also submit
              it, saving the entry the owner only meant to hear. */}
          <IconButton type="button" name={busy === `say:${word.trim()}` ? 'loader' : 'play'}
                      title={hearTitle(word.trim(), 'Hear it before saving')}
                      disabled={!!busy || !word.trim() || !sayLike.trim()}
                      onClick={() => preview(word.trim(), sayLike.trim())}/>
          <Button variant="primary" type="submit" disabled={!admin || !!busy || !word.trim() || !sayLike.trim()}
                  title={lock}>Save</Button>
        </form>
        <div style={{ padding: '0 14px 12px', fontSize: 12, color: 'var(--fg-muted)' }}>{SAY_LIKE_HELP}</div>
      </Card>
    </React.Fragment>
  );
};

const VoicesPanel = () => {
  const { items, loading, refresh } = useApiList('/api/voices');
  const [fire, node] = useToast();
  const [samplingId, setSamplingId] = React.useState(null);
  const audioRef = React.useRef(null);

  // Fetch a freshly-synthesized sample (intro + fun fact) and play it.
  // The button stays "busy" through synthesis + playback, cleared on end.
  const playSample = async (v) => {
    if (audioRef.current) { audioRef.current.pause(); audioRef.current = null; }
    setSamplingId(v.id);
    try {
      // With the browser's credential: the server's synthesis is on the
      // household device tier, and a bare fetch carries only the cookie,
      // which that tier refuses (every Piper sample came back 502).
      const r = await apiFetchRaw(`/api/voices/${v.id}/sample`);
      const said = r.headers.get('X-Sample-Text');
      if (said) fire(`🔊 ${decodeURIComponent(said)}`);
      const url = URL.createObjectURL(await r.blob());
      const audio = new Audio(url);
      audioRef.current = audio;
      const done = () => { setSamplingId(null); URL.revokeObjectURL(url); };
      audio.onended = done;
      audio.onerror = () => { fire('sample playback failed'); done(); };
      await audio.play();
    } catch (e) {
      // The server's own sentence (why the voice can't speak right now);
      // quiet when the pair / sign-in prompt owns it.
      reportMutationFailure(fire, 'Play', e);
      setSamplingId(null);
    }
  };

  const guard = async (fn, okMsg) => {
    try {
      await fn();
      if (okMsg) fire(okMsg);
      await refresh();
    } catch (e) {
      fire(isInternetOffError(e) ? INTERNET_OFF_MESSAGE : `failed: ${e.message || e}`);
    }
  };

  const uploadPiper = (name, onnx, json) => {
    const fd = new FormData();
    fd.append('name', name);
    fd.append('onnx', onnx);
    fd.append('config', json);
    // Uploaded either way; one Domovoi can't speak says why, once, here.
    return guard(async () => {
      const v = await apiUpload('/api/voices/piper', fd);
      fire(v && v.problem
        ? `${v.name} is uploaded but can’t speak here: ${v.problem}. Rooms set to it speak with the system voice.`
        : 'voice uploaded');
      return v;
    }, null);
  };

  const rename = (v, name) =>
    guard(() => apiPatch(`/api/voices/${v.id}`, { name }), 'voice renamed');
  const setDefault = (v) =>
    guard(() => apiPatch(`/api/voices/${v.id}`, { set_default: true }), `${v.name} is now the default`);
  // Deletes confirm first (F-009): a Piper voice is an uploaded model file.
  const del = useDeleteConfirm((v) =>
    guard(() => apiDelete(`/api/voices/${v.id}`), 'voice removed'));
  const remove = (v) => del.request(v, {
    title: `Delete the voice “${v.name}”?`,
    body: <div>The uploaded Piper model and its config are removed — upload them again to get the voice back. Rooms using it fall back to the default voice.</div>,
  });

  return (
    <React.Fragment>
      <VoiceSettingsCards fire={fire}/>

      <Card title="Upload a local voice"
            sub="A Piper model (.onnx) and its config (.onnx.json), trained on espeak’s English phonemes: American (“en-us”, what most Piper voices people train use) or British (“en”). Its config says which; Domovoi’s converter writes both. Fully offline once uploaded.">
        <UploadPiper onUpload={uploadPiper}/>
      </Card>

      {loading ? null : items.length === 0 ? (
        <Empty title="No voices yet" sub="Upload a Piper model above."/>
      ) : (
        <Card title={`Registered (${items.length})`}
              sub="The default is used by any room that hasn't picked its own.">
          {items.map((v) => (
            <VoiceRow key={v.id} v={v} sampling={samplingId === v.id} onPlay={playSample}
                      onRename={rename} onSetDefault={setDefault} onDelete={remove}/>
          ))}
        </Card>
      )}
      {del.node}
      {node}
    </React.Fragment>
  );
};

/* ============================================================ */
/* Configuration tab                                            */
/* ============================================================ */
/*
 * Editable domovoi config — formerly the gear modal in the topbar.
 * Reuses ConfigField / _groupBy from components.jsx. Common settings show
 * up front; "Advanced" stays collapsed behind a warning because wrong
 * values (DB URL, ports, STT device) can stop the server booting.
 *
 * Above the editor sits a Version section: the web build, the server's
 * release label ("1.0.0", or "1.0.0 + 14 (abc1234)" past that release) and
 * git SHA (with a "-dirty" suffix when its working tree has uncommitted
 * changes), the update channel, and an update check. The channel
 * (docs/LINUX_HOST.md, Release channels) is the branch the check and the
 * pull follow: stable (signed releases only) or main, the "Development
 * channel (unsigned)" switch, off by default, with its warning. An admin can
 * switch it here; that never moves the code, it changes what "update
 * available" means: a newer signed release on stable, commits behind on main. A
 * channel root's update unit doesn't allow (DOMOVOI_UPSTREAM_BRANCH) isn't
 * offered. On stable an update no signed release names is not offered
 * ("This update isn't signed, so Domovoi won't install it.": the check's
 * signed_update), and a server at code no signed release holds yet stays as
 * it is, offered "wait for the next signed release" or "Turn on development
 * updates" (R7-SUPPLY-3). A house that followed main before that rule sees
 * a one-time notice until an admin presses Got it (dev_channel_notice).
 * The panel offers exactly ONE update action
 * at a time, in the order an operator needs them: "Restart to apply
 * changes" when code is on disk but not loaded, else "Update Domovoi" when
 * behind, else "Check for updates". "Update Domovoi" is one press (the
 * pull, then the restart through the update unit, asked once) wherever the
 * update unit can restart unattended (restart_mode "update" and
 * restart_capable); elsewhere it pulls, and the restart that loads it is
 * offered next, as ever. A press while an update is under way says
 * "already updating" and follows it. The restart
 * is replaced by the manual command on a host without the sudoers grant
 * (see restart_capable).
 *
 * A Windows install (`windows_side.present`, domovoi/windows_side.py) has a
 * second half: the Windows side (DomovoiHost, the tray icon, the satellite
 * Setup), which updates on releases only, through a silent repair by the
 * release's own signed DomovoiSetup.exe behind one Windows permission
 * prompt (docs/WINDOWS_HOST.md, "Updates and the release channel"). There
 * the card's rows say "Linux side" and "Windows side", and "Update
 * Domovoi" is the whole update in one press: the pull, the restart through
 * the update unit (no second question), then, when the release the Linux
 * side now includes is newer than the Windows side, the request for the
 * Windows step (POST /api/config/version/windows-request). The tray on the
 * PC does that step: at once when this browser is on that PC, else after a
 * click on its icon or its notification, which it keeps showing until the
 * request is handled. While it waits, the card says so plainly: when it
 * was asked, and whether the icon on the PC has seen it (request.seen_at),
 * is running without saying so (an older icon), or isn't running at all
 * (sign in on the PC), with "Cancel request" until someone there starts it. When
 * only the Windows side is behind, "Update Domovoi" is that request alone.
 * The tray's outcome comes back to the card (declined, a bad signature, a
 * failed repair with its log), with "Try again". Under internet "never",
 * no Windows step is offered and the card says why. A result of `kind`
 * "linux" is the tray menu's Linux part alone: nothing on Windows ran, so
 * it is never "the Windows side updated" (2026-11-14: a 1.1.0 tray's
 * "Update Domovoi" updated the Linux side only, and its "ok" sat beside a
 * Windows side still at 1.1.0). A Setup run on the PC that didn't finish
 * (`windows_side.setup.result` "failed": DomovoiHost's word) is said too,
 * with its step, its error and what to do.
 *
 * One update action on a Windows install too: while the Windows step is
 * needed, "Update Domovoi" is the only button ("Check for updates" is only
 * honest when nothing is known to be pending). Before any check it checks
 * first, so the one press still takes the Linux side along when that is
 * behind as well: behind → the whole one-press update; not → the Windows
 * step alone. While the PC has the request, nothing (finish on the PC);
 * after a failed step, "Try again" and the check.
 *
 * A Mac install (`windows_side.kind` "mac") is the same two halves, "Linux
 * side" and "Mac side". A Mac side with the updater (`updates`) gets the
 * Windows flow worded for a Mac (HostSideNotes, kind "mac"): the Domovoi
 * app in the Mac's menu bar downloads the release's signed
 * DomovoiSetup-mac.pkg and installs it behind one administrator password.
 * One from before the updater gets its row and a line only: open the
 * release's package on the Mac by hand (MacSideNotes), no button. On both
 * kinds a failure the side has since caught up with is no longer shown.
 *
 * Whenever no restart is waiting, an admin also gets "Restart Domovoi": the
 * same restart with nothing to load, for a setting changed by hand in
 * domovoi/.env, a restart-tier setting, or a server that needs a kick. Never
 * beside "Restart to apply changes" (that one restarts too), and on a host
 * that can't restart itself it is the manual command instead. With the
 * update unit it is that unit's quick plain restart, unless the unit would
 * run its full update (code pulled since the panel read the version, or
 * loaded outside the unit): then the press says so before anything happens
 * and the card says "Updating…" (restartDomovoiServer, components.jsx).
 *
 * On a Linux host with domovoi-update.service (restart_mode "update") the
 * restart also backs up, syncs dependencies, migrates and rolls back on
 * failure; the panel shows that unit's last result, and stops offering a
 * pull while the upstream is the commit it rolled back (bad_sha).
 *
 * While the server says a restart or update is under way
 * (restart_in_progress) that this card is not waiting on itself — pressed
 * before a reload, in another tab, or started by hand — the card offers
 * nothing: one greyed "Updating…" (or "Restarting…") and the underway
 * note, and it follows that run to its end (useServerRestartFollow,
 * components.jsx). The server refuses a second restart, and a pull,
 * meanwhile anyway.
 *
 * Data:
 *   GET   /api/config              · web build (web_version)
 *   GET   /api/config/version      · domovoi git SHA → { sha, restart_mode, last_update, bad_sha, … }
 *   POST  /api/config/version/check· git fetch + count → { behind, ahead, upstream, upstream_sha, error,
 *                                    channel, upstream_version, latest_release, tag_warning }
 *   POST  /api/config/version/pull · git pull --ff-only → { pulled, new_sha, error, notice }
 *   POST  /api/config/version/channel · follow stable or main; HEAD never moves → { ok, changed, channel, error }
 *   POST  /api/config/version/dev-notice/dismiss · the one-time development-channel notice is read → { ok }
 *   POST  /api/config/version/put-back · after a refused update, the files back to the installed commit
 *                                    (files_not_installed; an admin's, confirmed) → { ok, message, error, … }
 *   POST  /api/config/version/restart · bounce core+web, or start the update unit → { ok, mode, units, error }
 *   POST  /api/config/version/windows-request · a Windows install: ask the tray for the Windows step → { ok, request, tray }
 *   POST  /api/config/version/windows-request/cancel · withdraw it while nobody at the PC has started it → { ok }
 *   GET   /api/config/core/restart · when the core doesn't answer: what "Restart the core" would do
 *   POST  /api/config/core/restart · the web ends a core that doesn't answer; systemd starts it again
 *
 * When the core doesn't answer at all (the version read comes back 502:
 * the web could not reach it), every action above is the core's own and
 * can't run, so the card says so and offers CoreRestart (components.jsx)
 * instead: incident 2026-10-14, a frozen core the old card could only show
 * as "—". `last_watchdog_restart` is the last time the core was ended for
 * freezing (its loop watchdog, its backstops, or that button), and why.
 *   GET   /api/config/editable     · the field set + current values
 *   PATCH /api/config/editable     · { changes } → { applied, rejected, restart_required }
 */

/* ---- Admin account ----------------------------------------------- */
/*
 * First-run setup + sign-in/out surface for the admin tier. The same
 * modal pops automatically whenever an admin-gated call returns
 * 401/403; this card is the discoverable path — fresh installs land
 * here looking for where the setup code goes.
 *
 * TWO kinds of signed in, and the card says which (CORE-6). A live
 * admin sign-in in this tab — the Bearer, held in JS memory only — does
 * everything the tier gates. The HttpOnly cookie a page reload keeps
 * only RENDERS: settings read with their secrets masked and without the
 * Advanced section, and any change asks for the password again. The card
 * used to say "signed in" for both and offer only "sign out", which is
 * how the owner signed out, signed in, reloaded, and never saw Advanced.
 *
 * Since 2026-10-14 a reload inside the reload window (default an hour
 * after the last admin change in this browser) takes the live sign-in
 * back by itself (auth.js resume), so the card says "signed in" and when a
 * reload stops keeping it ("until 14:32" — once, no countdown). Only past
 * the window is a reloaded tab "view only" (adminReloadState, components.jsx).
 *
 * Since 2026-11-16 the sign-in itself signs out after an hour with no
 * admin change (the idle timeout): the card says so in its subtitle, says
 * when ("at 14:32 unless you change something as admin before then"), and
 * once it has happened says "Signed out after 1 hour without admin
 * activity" beside the "sign in" button.
 *
 * On an unclaimed box, arriving here (the tab, or its address
 * #settings/advanced) opens the first-run welcome (2026-11-04; the admin
 * setup dialog before) by itself, once
 * per arrival, as soon as a fresh status read says the box is unclaimed:
 * the setup code field has the focus, so a new owner pastes and goes.
 * `setupAsked` is the installer's address, #settings/advanced/setup
 * (SETUP_ROUTE): on a box already claimed before it arrived it says so in
 * one line, and nothing opens. After a claim made here the marker leaves
 * the address (replaced in place), so a reload doesn't call the box
 * claimed "already".
 */
// The claim form on an unclaimed house: the first-run welcome
// (components.jsx FirstRun), which holds it and ends in "you're all set";
// the bare admin setup dialog only where the welcome isn't loaded.
const openClaim = () => {
  try { if (typeof FirstRun !== 'undefined') { FirstRun.open(); return; } } catch { /* below */ }
  Auth.openModal();
};

const AdminSection = ({ setupAsked = false }) => {
  const [, force] = React.useReducer((x) => x + 1, 0);
  // live / resumable / view only, and until when a reload keeps it.
  const reload = useAdminReloadState();
  // The first fresh answer this arrival got: 'unclaimed' | 'claimed' | null.
  const [arrived, setArrived] = React.useState(null);
  React.useEffect(() => {
    let alive = true;
    const un = Auth.subscribe(force);
    Promise.resolve(Auth.refreshStatus ? Auth.refreshStatus() : Auth.status).then((s) => {
      if (!alive || !s) return;
      const unclaimed = s.setup_complete === false;
      setArrived(unclaimed ? 'unclaimed' : 'claimed');
      if (unclaimed && !Auth.modalOpen) openClaim();
    }, () => { /* unreachable: the card says "checking…" and offers the button */ });
    return () => { alive = false; un(); };
  }, []);
  const st = Auth.status;
  const needsSetup = st && st.setup_complete === false;
  const hostKind = useHostKind(!!needsSetup);
  // Signed in: the sign-in is in this tab, or this browser takes it back
  // on its own (inside the reload window). View only: past the window.
  const live = reload.signedIn;
  const viewOnly = reload.viewOnly;
  // Claimed here, on the installer's address: drop its marker in place.
  const claimedHere = arrived === 'unclaimed' && !!st && st.setup_complete !== false;
  React.useEffect(() => {
    if (!claimedHere || !setupAsked) return;
    try {
      if (routeParts(currentRoute()).join('/') === SETUP_ROUTE) {
        window.history.replaceState(null, '', '#settings/advanced');
      }
    } catch { /* the marker stays; it only adds a note on the next visit */ }
  }, [claimedHere, setupAsked]);
  const alreadySetUp = setupAsked && arrived === 'claimed' && !needsSetup;
  // Not returned: a view-only tab's sign-out waits on the password prompt.
  const signOut = () => { Auth.logout(); };
  // Why the last sign-out did not happen (the server never confirmed it).
  let signOutError = null;
  try { signOutError = Auth.signOutError || null; } catch { /* older Auth */ }
  return (
    <Card title="Admin"
          sub={`Gates settings edits, plugin management, room upgrades, and deleting files. Saving a document, everyday playback and browsing never need it. Signs out after ${reload.idleWords} idle.`}>
      <div style={{ padding: '12px 16px', display: 'flex', alignItems: 'center',
                    gap: 12, flexWrap: 'wrap' }}>
        {st === null
          ? <Pill tone="idle">checking…</Pill>
          : needsSetup
            ? <Pill tone="warn">not set up yet</Pill>
            : live
              ? <Pill tone="ok">signed in</Pill>
              : viewOnly
                ? <Pill tone="warn">signed in (view only after reload)</Pill>
                : <Pill tone="idle">signed out</Pill>}
        {needsSetup && (
          <span className="setup-code-where" style={{ fontSize: 12, color: 'var(--fg-muted)' }}>
            <SetupCodeWhere kind={hostKind}/>
          </span>
        )}
        {alreadySetUp && (
          <span className="admin-already-set-up" style={{ fontSize: 12, color: 'var(--fg-muted)' }}>
            {live
              ? 'This Domovoi’s admin account is already set up, and you’re signed in.'
              : 'This Domovoi’s admin account is already set up: sign in with its password.'}
          </span>
        )}
        {live && signOutError && (
          // A sign-out the server never confirmed: the session and its
          // cookie are still alive there, so this browser IS still signed
          // in, and says so rather than "signed out" (auth.js logout).
          <span className="admin-sign-out-failed"
                style={{ fontSize: 12, color: 'var(--err-ink)', flexBasis: '100%', order: 1 }}>
            Not signed out — {signOutError}, so this browser is still signed
            in.{' '}
            <button type="button" className="home-link" onClick={signOut}>try again</button>
          </span>
        )}
        {live && reload.idleUntil && (
          // When the sign-in idles out, unless someone acts as admin before
          // then: said once, in its own row — no countdown. auth.js signs
          // the tab out itself when it passes.
          <span className="admin-idle-until"
                style={{ fontSize: 12, color: 'var(--fg-muted)', flexBasis: '100%', order: 1 }}>
            Signs out at {reload.idleUntil} unless you change something as
            admin before then.
          </span>
        )}
        {live && reload.until && (
          // When a reload stops keeping the sign-in: said once, in its own
          // row, gone when it passes (useAdminReloadState) — no countdown.
          <span className="admin-reload-until"
                style={{ fontSize: 12, color: 'var(--fg-muted)', flexBasis: '100%', order: 1 }}>
            Reloading this page, or opening Domovoi in another tab of this
            browser, keeps you signed in until {reload.until}.
          </span>
        )}
        {!live && !viewOnly && !needsSetup && reload.signedOut && (
          // This tab's sign-in ended on its own: why the card says
          // "signed out" when nobody pressed "sign out".
          <span className="admin-signed-out-why"
                style={{ fontSize: 12, color: 'var(--fg-muted)', flexBasis: '100%', order: 1 }}>
            {reload.signedOut}.
          </span>
        )}
        {viewOnly && (
          // Its own row UNDER the pill and both buttons (order: 1): inline, the
          // long sentence pushed "sign out" onto a line of its own, away
          // from "sign in again".
          <span className="admin-view-only"
                style={{ fontSize: 12, color: 'var(--fg-muted)', flexBasis: '100%', order: 1 }}>
            {reload.windowWords
              ? `A page reload more than ${reload.windowWords} after your last admin change keeps this browser signed in for viewing, but forgets`
              : 'A page reload keeps this browser signed in for viewing, but forgets'}
            {' '}the admin sign-in this tab needs to change settings or see
            Advanced. Sign in again to get it back.
          </span>
        )}
        <span style={{ flex: 1 }}/>
        {needsSetup
          ? <Button variant="primary" onClick={openClaim}>set up admin</Button>
          : live
            ? <Button onClick={signOut}>sign out</Button>
            : viewOnly
              ? <>
                  <Button variant="primary" icon="key" onClick={() => Auth.openModal()}>sign in again</Button>
                  <Button onClick={signOut}
                          title="asks for the password once: the server ends a session only for a tab that proves it holds one">
                    sign out
                  </Button>
                </>
              : <Button variant="primary" onClick={() => Auth.openModal()}>sign in</Button>}
      </div>
    </Card>
  );
};

/* ---- Phone grants (V074, 1.5.0) ------------------------------------- */
/*
 * A phone that signed in as admin with the password may keep a grant
 * for the rest of the day behind its fingerprint (or Face ID), and swap it
 * for a fresh admin sign-in when the idle hour has lapsed. Listed here
 * beside the admin sign-in, each with a revoke: revoking ends the grant
 * and any admin sign-in the phone made with it. A password change ends
 * them all. Shown only while this tab is signed in (the list is admin).
 */
const fmtGrantWhen = (iso) => {
  if (!iso) return '';
  const d = new Date(iso);
  const sameDay = d.toDateString() === new Date().toDateString();
  const clock = d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
  return sameDay ? clock : `${d.toLocaleDateString([], { weekday: 'short' })} ${clock}`;
};

const PhoneGrantsCard = () => {
  const { items: grants, loading, refresh } =
    useApiList('/api/auth/phone-grants', { quiet: true, pickItems: (x) => (x && x.grants) || [] });
  const [busy, setBusy] = React.useState(null);   // grant id mid-revoke
  const [error, setError] = React.useState(null);
  const revoke = async (g) => {
    setBusy(g.id); setError(null);
    try {
      await apiDelete(`/api/auth/phone-grants/${g.id}`);
      refresh();
    } catch (e) {
      setError(`revoke failed: ${apiErrorText(e)}`);
    } finally { setBusy(null); }
  };
  const live = grants.filter((g) => g.live);
  return (
    <Card title="Admin on phones"
          sub="Phones that signed in as admin with the password and keep it for the rest of the day behind a fingerprint or Face ID. Revoking one signs that phone out; changing the password signs them all out.">
      {error && (
        <div className="phone-grants-error"
             style={{ padding: '8px 16px', fontSize: 12, color: 'var(--err-ink)' }}>{error}</div>
      )}
      {loading && grants.length === 0 ? (
        <div style={{ padding: '12px 16px', fontSize: 12, color: 'var(--fg-muted)' }}>loading…</div>
      ) : live.length === 0 ? (
        <div style={{ padding: '12px 16px', fontSize: 12, color: 'var(--fg-muted)' }}>
          No phone is signed in as admin for the day.
        </div>
      ) : (
        <table className="tbl phone-grants">
          <thead><tr>
            <th>phone</th><th>until</th><th>last used</th><th className="actions"></th>
          </tr></thead>
          <tbody>
            {live.map((g) => (
              <tr key={g.id}>
                <td>
                  <div style={{ fontWeight: 500 }}>{g.label}</div>
                  <div className="mono" style={{ fontSize: 11, color: 'var(--fg-faint)' }}>{g.device_id}</div>
                </td>
                <td className="mono">{fmtGrantWhen(g.expires_at)}</td>
                <td className="mono">{g.last_used_at ? fmtGrantWhen(g.last_used_at) : 'not yet'}</td>
                <td className="actions">
                  <Button disabled={busy === g.id} onClick={() => revoke(g)}>
                    revoke
                  </Button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Card>
  );
};

// Only while this tab is signed in: the list is an admin read.
const PhoneGrantsSlot = () => {
  const reload = useAdminReloadState();
  if (!reload.signedIn) return null;
  return <div data-settings-mark="phone-grants"><PhoneGrantsCard/></div>;
};

// "running 2h 14m" — coarse on purpose: this answers "did it restart when I
// thought it did?", not "how long exactly".
const fmtUptime = (sec) => {
  if (sec == null || !isFinite(sec) || sec < 0) return '';
  const s = Math.floor(sec);
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m`;
  const h = Math.floor(m / 60);
  if (h < 24) return `${h}h ${m % 60}m`;
  return `${Math.floor(h / 24)}d ${h % 24}h`;
};

// UPDATE_RESULT_PILL (the update unit's last result → pill) lives in
// components.jsx beside restartDomovoiServer, which reads it too.
const shortCommit = (s) => (s ? String(s).slice(0, 7) : '');

// The update unit's own warnings: steps that went ahead, but not the way the
// owner set them up. The core passes a `warn` step's detail only for the
// steps whose detail the script writes itself (git_version._WARN_DETAIL_STEPS).
// The one that matters most is a dependency lock the owner opted into
// (DOMOVOI_USE_LOCK=1) that the update could not use: the run still ends ok,
// so without this line the card would show a clean, hash-checked update.
const lastUpdateWarnings = (lastUpdate) => {
  const steps = lastUpdate && Array.isArray(lastUpdate.steps) ? lastUpdate.steps : [];
  const out = [];
  for (const s of steps) {
    if (!s || s.status !== 'warn' || typeof s.detail !== 'string' || !s.detail) continue;
    if (s.name === 'sync-deps' || s.name === 'rollback-deps') {
      out.push(s.detail.startsWith('lock not applied') ? s.detail : `lock not applied: ${s.detail}`);
    } else {
      out.push(s.detail);
    }
  }
  return out;
};

// The update channels (git_version.CHANNELS): what each one follows.
// Stable takes signed releases only (R7-SUPPLY-3); main is the
// "Development channel (unsigned)" switch, off by default.
const CHANNEL_TEXT = {
  stable: 'signed releases only',
  main: 'development channel (unsigned)',
};
// The words beside the switch and in its confirm (git_version.DEV_CHANNEL_WARNING).
const DEV_CHANNEL_WARNING = 'Development updates aren’t signed. Use them only if you test Domovoi for Coders Farm.';
// The one-time notice for a house that followed main before (git_version.DEV_CHANNEL_NOTICE).
const DEV_CHANNEL_NOTICE = 'Your house follows development updates, which aren’t signed. You can switch to signed releases in Settings → Updates.';
// git_version.UNSIGNED_UPDATE_MESSAGE.
const UNSIGNED_UPDATE_MESSAGE = 'This update isn’t signed, so Domovoi won’t install it.';

// What an update check found, in the channel's own terms: on stable "a
// newer release" (or that this server runs code newer than the latest
// one), on main how many commits behind. null when there is no answer.
const versionCheckWords = (res) => {
  if (!res || !res.upstream) return null;
  if (res.channel === 'stable') {
    if (res.behind > 0) return `Domovoi ${res.upstream_version || 'a newer release'} is available`;
    if (res.ahead > 0) return 'newer than the latest release';
    return 'the latest release';
  }
  return res.behind > 0 ? `${res.behind} commit${res.behind === 1 ? '' : 's'} behind` : 'up to date';
};

const LastUpdateWarnings = ({ lastUpdate }) => {
  const lines = lastUpdateWarnings(lastUpdate);
  if (!lines.length) return null;
  return (
    <div className="version-update-warnings mono"
         style={{ padding: '0 16px 12px', fontSize: 11, color: 'var(--warn-ink)', overflowWrap: 'anywhere' }}>
      {lines.map((line, i) => <div key={i}>{line}</div>)}
    </div>
  );
};

// The Windows side's words (domovoi/windows_side.py why_not and the tray's
// outcomes, windows/tray/Updater.cs Outcome).
const WINDOWS_WHY_NOT = {
  internet_off: 'The Windows side updates from Domovoi’s releases on the internet, and internet access is turned off here (Settings → Privacy → Internet), so it isn’t offered.',
  no_release: 'The Windows side updates on releases, and the code this server runs includes none yet.',
};
const WINDOWS_OUTCOME = {
  ok: 'updated',
  nothing_new: 'already up to date',
  declined: 'Windows didn’t get an administrator’s permission',
  download_failed: 'the release’s Setup couldn’t be downloaded',
  no_signed_setup: 'the release has no signed Windows Setup',
  bad_signature: 'the downloaded Setup didn’t check out against Domovoi’s release key, so it wasn’t run',
  not_newer: 'the downloaded Setup isn’t newer than the Windows side, so it wasn’t run',
  no_key: 'the Windows side pins no release key, so it can’t check a Setup',
  repair_failed: 'Setup couldn’t update the Windows side',
  linux_failed: 'the Linux part didn’t update',
  internet_off: 'internet access is turned off',
  not_installed: 'this PC’s Domovoi wasn’t installed by Domovoi Setup',
  failed: 'the update didn’t finish',
};
// The Windows step's last run failed (and the step is still needed): the
// card offers "Try again" rather than "Update Domovoi". A menu run's Linux
// part (kind "linux") is no Windows step.
const windowsStepFailed = (win) => {
  const r = win && !win.request ? win.result : null;
  return !!(r && r.kind !== 'linux' && r.outcome && r.outcome !== 'ok');
};
const browserOnThisPc = () => {
  try { return ['localhost', '127.0.0.1', '[::1]', '::1'].includes(window.location.hostname); }
  catch { return false; }
};

// A time the PC side reported, in words: "9:14 AM (5m ago)", with the
// date when it isn't today.
const windowsWhen = (iso) => {
  if (!iso) return null;
  const t = new Date(iso);
  if (isNaN(t.getTime())) return null;
  const today = new Date().toDateString() === t.toDateString();
  const clock = t.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
  return `${today ? clock : `${t.toLocaleDateString()} ${clock}`} (${relTime(iso)})`;
};

// The request's line while it waits: what is really happening, from what
// the core knows (claimed, the tray's poll, the tray saying it saw it).
// 2026-11-14: a press from a phone said "click Yes on your PC" while the
// PC's one 30-second notification had come and gone unseen.
const windowsRequestWords = (req, tray) => {
  const asked = windowsWhen(req.at);
  const waiting = `Waiting for someone at the PC${asked ? ` (asked ${asked})` : ''}.`;
  if (req.claimed) {
    return 'Someone at the PC started the Windows part: Windows asks for an administrator’s permission there, and this card shows how it went.';
  }
  if (tray.running === false) {
    return `${waiting} The Domovoi icon on the PC isn’t running, so nothing there shows it: sign in on the PC (the icon beside its clock does the Windows part)${tray.seen_at ? `; it was last heard from ${windowsWhen(tray.seen_at)}` : ''}.`;
  }
  if (req.on_this_pc) {
    return 'Windows asks for an administrator’s permission on this PC next: the Domovoi icon is updating the Windows part.';
  }
  if (req.seen_at) {
    return `${waiting} The Domovoi icon on the PC has seen it (${windowsWhen(req.seen_at)}) and keeps showing it there until someone clicks it; Windows then asks for an administrator’s permission.`;
  }
  return `${waiting} The Domovoi icon on the PC is running but hasn’t said it saw the request: click its notification there, or “Finish updating Domovoi” in its menu.`;
};

// The Mac half of the Version card for a Mac side from before the updater
// (a Mac install, kind "mac", without "updates"): it changes only from a
// release's DomovoiSetup-mac.pkg, opened on the Mac by hand, so this is
// words only, no button (domovoi/windows_side.py, why_not "mac_by_hand").
// A Mac side with the updater has HostSideNotes, as Windows does.
const MAC_WHY_NOT = {
  internet_off: 'The Mac side updates from Domovoi’s releases on the internet, and internet access is turned off here (Settings → Privacy → Internet).',
  no_release: 'The Mac side updates on releases, and the code this server runs includes none yet.',
};
const MacSideNotes = ({ mac }) => {
  if (!mac) return null;
  const target = mac.target || null;
  let line = null;
  if (mac.why_not === 'mac_by_hand' && target) {
    // Whether the release carries the Mac package isn't something this
    // server can see (it knows release tags, not their downloads), so the
    // line says "when", never "download it".
    line = `Domovoi ${target.version} is out, and the Mac side is older. When that release includes `
      + 'DomovoiSetup-mac.pkg, open it on the Mac to update the Mac side (it keeps this server’s settings and data).';
  } else if (MAC_WHY_NOT[mac.why_not]) {
    line = MAC_WHY_NOT[mac.why_not];
  }
  if (!line) return null;
  return (
    <div className="version-mac-notes" style={{ padding: '0 16px 12px', fontSize: 12, color: 'var(--fg-muted)' }}>
      {line}
    </div>
  );
};

// The Mac side's words for the same outcomes (mac/Sources/DomovoiMacKit/
// MacUpdate.swift MacOutcome: the tray's words, a package for a Setup).
const MAC_OUTCOME = {
  ...WINDOWS_OUTCOME,
  declined: 'macOS didn’t get an administrator’s password',
  download_failed: 'the release’s Mac package couldn’t be downloaded',
  no_signed_setup: 'the release has no signed Mac package',
  bad_signature: 'the downloaded package didn’t check out against Domovoi’s release key, so it wasn’t installed',
  not_newer: 'the downloaded package isn’t newer than the Mac side, so it wasn’t installed',
  no_key: 'the Mac side pins no release key, so it can’t check a package',
  repair_failed: 'the package couldn’t update the Mac side',
  not_installed: 'this Mac’s Domovoi wasn’t installed by Domovoi’s Mac package',
};

// The request's line on a Mac: the Domovoi app in the menu bar claims it
// (then someone there started it), or isn't running, or is asked to show
// it. The Mac app doesn't say when it saw a request, so there is no
// "has seen it" line here.
const macRequestWords = (req, tray) => {
  if (req.claimed) {
    return 'Someone at the Mac started the Mac part: macOS asks for an administrator’s password there, and this card shows how it went.';
  }
  if (tray.running === false) {
    return 'Sign in on the Mac to finish: the Domovoi icon in its menu bar does the Mac part, and nobody '
      + 'is signed in there now (or its icon isn’t running).';
  }
  if (req.on_this_pc) {
    return 'macOS asks for an administrator’s password on this Mac next: the Domovoi icon is updating the Mac part.';
  }
  return 'Finish on your Mac: click the Domovoi notification there (or “Finish updating Domovoi” in its '
    + 'menu-bar icon’s menu), and macOS asks for an administrator’s password.';
};

// A host side's words, by kind: the Windows tray's (as they always were)
// and the Mac app's, which does the same step from the menu bar.
const HOST_TEXT = {
  windows: {
    side: 'Windows side', part: 'Windows part', whyNot: WINDOWS_WHY_NOT, outcome: WINDOWS_OUTCOME,
    asking: 'Asking the PC…', requestWords: windowsRequestWords,
    halfDone: 'The update is half done: the Linux part is updated, the Windows part isn’t (Windows didn’t get an administrator’s permission).',
    declined: 'The Windows part wasn’t updated: Windows didn’t get an administrator’s permission on the PC.',
    unsigned: (t, v) => `Domovoi ${t} has no signed Windows Setup, so the Windows side stays at ${v} until a release that has one.`,
    linuxFailed: 'The update from the PC’s Domovoi icon didn’t finish',
    cancelTitle: 'withdraw the request: the Domovoi icon on the PC stops showing it',
  },
  mac: {
    side: 'Mac side', part: 'Mac part', whyNot: MAC_WHY_NOT, outcome: MAC_OUTCOME,
    asking: 'Asking the Mac…', requestWords: macRequestWords,
    halfDone: 'The update is half done: the Linux part is updated, the Mac part isn’t (macOS didn’t get an administrator’s password).',
    declined: 'The Mac part wasn’t updated: macOS didn’t get an administrator’s password on the Mac.',
    unsigned: (t, v) => `Domovoi ${t} has no signed Mac package, so the Mac side stays at ${v} until a release that has one.`,
    linuxFailed: 'The update from the Mac’s Domovoi icon didn’t finish',
    cancelTitle: 'withdraw the request: the Domovoi icon on the Mac stops showing it',
  },
};

// The host half of the Version card (a Windows install, or a Mac install
// whose Mac side has the updater): its row's extra lines, under the version
// (request, tray or Mac app, outcome, why not). `onRetry`: the button that
// asks for the step again; `onCancel`: the one that withdraws a request
// nobody at the PC (the Mac) has started. Class names say the kind
// (version-windows-…, version-mac-…).
const HostSideNotes = ({ host, kind = 'windows', channel, busy, onRetry, requesting, onCancel, cancelling }) => {
  if (!host) return null;
  const T = HOST_TEXT[kind] || HOST_TEXT.windows;
  const cls = (what) => `version-${kind}-${what}`;
  const req = host.request;
  const tray = host.tray || {};
  const result = !req ? host.result : null;
  // Only the tray menu's Linux part ran: not a host-side outcome at all.
  const linuxOnly = !!(result && result.kind === 'linux');
  const target = host.target || null;
  const lines = [];
  // The last Setup run on the PC didn't finish (DomovoiHost's word, in
  // side.json): what failed and what to do, here and in the PC's icon, not
  // only in host.log (2026-11-16). A Mac side reports no Setup run.
  const setup = kind === 'windows' && host.setup && host.setup.result === 'failed' ? host.setup : null;
  if (setup) {
    const when = windowsWhen(setup.at);
    lines.push(<div key="su" className="version-windows-setup" style={{ color: 'var(--err-ink)', overflowWrap: 'anywhere' }}>
      {`Domovoi Setup${setup.version ? ` ${setup.version}` : ''} didn’t finish on the PC${when ? ` (${when})` : ''}. It stopped${setup.step ? ` at its “${setup.step}” step` : ''}: ${setup.error}`}
      <span style={{ display: 'block', color: 'var(--fg-muted)' }}>
        Domovoi keeps running what it had. Run the newest Domovoi Setup on the PC again; if it stops at the
        same place, choose “Save logs for support” in the Domovoi icon’s menu on the PC.
      </span>
    </div>);
  }
  if (channel === 'main' && target) {
    lines.push(<div key="ch" className={cls('channel')} style={{ color: 'var(--fg-muted)' }}>
      The Linux side follows every change on main; the {T.side} follows releases (the latest this
      code includes: {target.version}).
    </div>);
  }
  if (req && !busy) {
    lines.push(<div key="rq" className={cls('request')} style={{ color: 'var(--warn-ink)' }}>
      {T.requestWords(req, tray)}
    </div>);
  }
  // Withdraw it: only while nobody at the PC has started it (a started step
  // carries on whatever this card says, so no button claims to stop it).
  const cancel = onCancel && req && !req.claimed && !busy;
  // A failure the host side has since caught up with (why_not up_to_date)
  // is history: the card kept an Oct 31 not_newer refusal in red for days
  // while the side already ran the release (2026-11-02).
  const caughtUp = host.why_not === 'up_to_date';
  if (linuxOnly) {
    if (host.step_needed && target && (result.outcome === 'ok' || result.outcome === 'nothing_new')) {
      lines.push(<div key="rs" className={cls('result')} style={{ color: 'var(--warn-ink)' }}>
        The Domovoi icon’s update did the Linux part only; the {T.side} is still {host.version}.
        Update Domovoi below to bring it to {target.version}.
      </div>);
    } else if (result.outcome !== 'ok' && result.outcome !== 'nothing_new') {
      lines.push(<div key="rs" className={cls('result')} style={{ color: 'var(--err-ink)', overflowWrap: 'anywhere' }}>
        {`${T.linuxFailed}: ${result.detail || T.outcome[result.outcome] || result.outcome}`}
      </div>);
    }
  } else if (result && result.outcome && result.outcome !== 'ok' && result.outcome !== 'nothing_new' && !caughtUp) {
    // Worded by what ran: "half done" only after a press that updated the
    // Linux side first.
    const declined = result.outcome === 'declined';
    lines.push(<div key="rs" className={cls('result')} style={{ color: 'var(--err-ink)', overflowWrap: 'anywhere' }}>
      {declined && result.after_linux
        ? T.halfDone
        : declined
          ? T.declined
          : `The ${T.part} didn’t update: ${result.detail || T.outcome[result.outcome] || result.outcome}`}
      {result.log && <span className="mono" style={{ display: 'block', fontSize: 11, color: 'var(--fg-muted)' }}>log: {result.log}</span>}
    </div>);
  } else if (result && result.outcome === 'ok' && result.version) {
    lines.push(<div key="rs" className={cls('result')} style={{ color: 'var(--ok-ink)' }}>
      The {T.side} updated to {result.version}.
    </div>);
  }
  if (!host.step_needed && T.whyNot[host.why_not]) {
    lines.push(<div key="wn" className={cls('why')} style={{ color: 'var(--fg-muted)' }}>{T.whyNot[host.why_not]}</div>);
  }
  if (!host.step_needed && host.why_not === 'unsigned_release' && target) {
    lines.push(<div key="us" className={cls('why')} style={{ color: 'var(--fg-muted)' }}>
      {T.unsigned(target.version, host.version)}
    </div>);
  }
  const retry = onRetry && host.step_needed && !req && !busy && windowsStepFailed(host);
  if (!lines.length && !retry && !cancel) return null;
  return (
    <div className={cls('notes')} style={{ padding: '0 16px 12px', fontSize: 12, display: 'flex', flexDirection: 'column', gap: 6 }}>
      {lines}
      {cancel && (
        <span>
          <Button variant="secondary" icon="x" onClick={onCancel} disabled={cancelling}
                  title={T.cancelTitle}>
            {cancelling ? 'Cancelling…' : 'Cancel request'}
          </Button>
        </span>
      )}
      {retry && (
        <span>
          <Button variant="secondary" icon="rotate-cw" onClick={onRetry} disabled={requesting}>
            {requesting ? T.asking : 'Try again'}
          </Button>
        </span>
      )}
    </div>
  );
};

// Update notices (1.5.0, domovoi/update_notice.py): the `updates` key of the
// version read and the check. Versions are held to x.y.z (at most 14
// characters, so they can't break a line) and highlights to three short
// strings, shown only as text. A highlight is 8 to 80 Unicode code points,
// the server parser's own rule (domovoi/release_highlights.py, MIN_CHARS and
// MAX_CHARS): counted with Array.from, not .length (UTF-16 units), so an
// emoji counts once.
const UPDATE_VERSION_RE = /^\d{1,4}\.\d{1,4}\.\d{1,4}$/;
const UPDATE_HIGHLIGHT_MIN = 8;
const UPDATE_HIGHLIGHT_MAX = 80;
const updateVersion = (v) => (typeof v === 'string' && UPDATE_VERSION_RE.test(v) ? v : null);
const updateHighlightOk = (t) => {
  if (typeof t !== 'string') return false;
  const n = Array.from(t).length;
  return n >= UPDATE_HIGHLIGHT_MIN && n <= UPDATE_HIGHLIGHT_MAX;
};
const updateHighlights = (list) => (Array.isArray(list) ? list : []).filter(updateHighlightOk).slice(0, 3);

// "Check for updates by itself": the line under the box, by why it's off.
const AUTO_CHECK_LINES = {
  setting_off: 'Off. Domovoi looks only when you press Check for updates.',
  internet_sometimes: 'Off while the house’s internet setting is Sometimes.',
  internet_never: 'Off while the house’s internet setting is No.',
  internet_unanswered: 'Off until the house’s internet setting is Yes.',
};
// "3 hours ago", in words.
const agoWords = (iso) => {
  const t = Date.parse(iso || '');
  if (!Number.isFinite(t)) return null;
  const s = Math.max(0, (Date.now() - t) / 1000);
  const n = (v, unit) => `${v} ${unit}${v === 1 ? '' : 's'} ago`;
  if (s < 60) return 'a moment ago';
  if (s < 3600) return n(Math.round(s / 60), 'minute');
  if (s < 48 * 3600) return n(Math.round(s / 3600), 'hour');
  return n(Math.round(s / 86400), 'day');
};
const autoCheckLine = (auto, admin) => {
  const why = auto.why_off || null;
  let line = why ? (AUTO_CHECK_LINES[why] || '') : 'Once a day and when Domovoi starts. It never installs anything by itself.';
  if (!why && auto.last_at) {
    line += auto.last_ok === false
      ? ' The last look didn’t get through. It tries again within the hour.'
      : ` Last looked ${agoWords(auto.last_at) || 'recently'}.`;
  }
  if (!admin) line += ' Only an admin can change this.';
  return line;
};

// A list of highlights, plain text only (a React text node each). From
// the signed release's own commit, unless `source` is 'development': a
// house on the development channel whose release file had none gets
// main's copy, unsigned, and the title says so (R7-SUPPLY2-6).
const UpdateHighlights = ({ title, items, source }) => (items.length ? (
  <div className="version-highlights">
    <div className="version-highlights-title">
      {title}{source === 'development' ? ' (from the development channel, unsigned)' : ''}
    </div>
    <ul>{items.map((t, i) => <li key={i}>{t}</li>)}</ul>
  </div>
) : null);

// Home's Update lands here: #settings/about/update-now.
const UPDATE_NOW_MARK = 'update-now';
const updateNowAsked = () => {
  const parts = routeParts(currentRoute());
  return parts[0] === 'settings' && parts[1] === 'about' && parts[2] === UPDATE_NOW_MARK;
};

/* ---- Upgrade the room satellites with the house ------------------
 * GET/POST /api/satellites/update-all (domovoi/satellite_update_all.py).
 * The house is updated first, then each room, one at a time; the choice made
 * with the update is kept on the server and carried out by the new version
 * once it is healthy, so the page can be closed. */
const satAllName = (s) => (s.name && s.room_name && s.name !== s.room_name
  ? `${s.room_name} (${s.name})` : (s.room_name || s.name || s.satellite_id));
const satAllNames = (list) => list.map(satAllName).join(', ');
const satAllCount = (n) => (n === 1 ? '1 room satellite' : `${n} room satellites`);

const SAT_ALL_BUSY = {
  in_call: 'in a call', chat: 'in a chat', recording: 'recording wake-word clips',
  tuning: 'having its speakers tuned', support: 'in a support session',
};
const satAllBusy = (reason) => SAT_ALL_BUSY[String(reason || '').slice(5)] || 'busy talking';
const SAT_ALL_WHY = {
  offline: 'wasn’t connected when the house tried, so it was left as it is. It is offered again when it’s back.',
  no_code_sync: 'updates itself another way, so it was left as it is.',
  no_version: 'didn’t say which software it runs, so it was left as it is. Try Upgrade on it under Satellites.',
  newer: 'already runs newer software than the house, so it was left as it is.',
  already: 'was already up to date.',
  rolled_back: 'went back to its old software by itself: the new one didn’t start. Its Logs tab says why.',
  not_back: 'didn’t report back. Check it has power (a computer set to ask first needs an OK on that computer), then look at its Logs.',
  refused: 'couldn’t be asked. Try Upgrade on it under Satellites.',
  interrupted: 'was interrupted by a restart. Try again.',
  stopped_by_admin: 'was not upgraded: you stopped the run first.',
  house_changed: 'was not upgraded: the house started updating again.',
};
const SAT_ALL_STOPPED = {
  house_changed: 'Stopped: the house started updating again, so the rest were left alone.',
  house_update_failed: 'The house update didn’t go through, so no satellite was upgraded.',
  expired: 'The house didn’t restart within a day, so the satellites weren’t upgraded.',
  clock_changed: 'The computer’s clock changed, so the satellites weren’t upgraded. '
    + 'Press Upgrade all satellites to upgrade them.',
  frozen: 'Stopped: updates are paused (Settings → Health).',
  stopped_after_failures: 'Stopped after two satellites failed, so the rest were left on their old software. '
    + 'Press Upgrade all satellites again: the ones that failed are tried last.',
  stopped_by_admin: 'Stopped as asked: no further satellite was upgraded.',
  interrupted: 'Domovoi was off or restarted part-way, so the rest were left alone. Press Upgrade all satellites to go on.',
  house_unknown: 'Domovoi couldn’t check which version the house is running, so it upgraded no more satellites. '
    + 'Press Upgrade all satellites to try again.',
  host_part_failed: 'The Windows or Mac part of the update didn’t finish, so no satellite was upgraded.',
  host_part_pending: 'The Windows or Mac part of the update wasn’t finished within a day, so the satellites weren’t upgraded.',
  error: 'Stopped by an error on the server.',
};
const satAllLine = (item) => {
  const why = String(item.reason || '');
  if (item.state === 'done') return why === 'already' ? SAT_ALL_WHY.already : 'upgraded.';
  if (item.state === 'upgrading') return 'upgrading now…';
  if (item.state === 'waiting') {
    if (why === 'offline') return 'waiting: it isn’t connected just now. It will be tried again.';
    return why.startsWith('busy_') ? `waiting: it is ${satAllBusy(why)}. It will be tried again.` : 'waiting its turn.';
  }
  if (why.startsWith('busy_')) return `was skipped: it was ${satAllBusy(why)}. Press Upgrade all satellites to try again.`;
  return SAT_ALL_WHY[why] || 'was not upgraded.';
};

// Why "Upgrade all satellites" can't be pressed just now.
const SAT_ALL_HELD = {
  moving: 'The house is being updated. The satellites can be upgraded when that is done.',
  tray: 'The computer is updating Domovoi. The satellites can be upgraded when that is done.',
  host_step: 'The Windows or Mac part of the update is waiting or under way. The satellites can be upgraded '
    + 'when it is done; if nothing has started yet, you can withdraw it above.',
  host_update: 'Waiting for the Windows or Mac part of the update. The satellites are upgraded once it is done.',
};

// The tick for the "Update Domovoi?" question, or null when there is no
// satellite the house can upgrade (or nobody to ask, or an older server).
// `plan` is the card's own read; null on a server without the route.
const satAllOffer = (admin, plan) => {
  if (!admin) return null;
  const all = (plan && plan.updatable) || [];
  const offline = (plan && plan.offline) || [];
  // Nothing to upgrade, or nothing reachable to upgrade: no box.
  if (all.length <= offline.length) return null;
  const behind = plan.behind || [];
  const offer = {
    label: `Also upgrade the ${satAllCount(all.length)}`,
    note: 'The house updates first, then each room, one at a time, so the others keep listening. '
      + `Each: ${SAT_UPGRADE_EFFECT} Music playing there stops and starts again.`
      + (behind.length ? ` Already behind now: ${satAllNames(behind)}.` : '')
      + (offline.length ? ` Not connected just now: ${satAllNames(offline)}. Tried at the end, and upgraded if back.` : ''),
    checked: true,
  };
  offer.wanted = offer.checked;
  offer.onDone = (v) => { offer.wanted = v; };
  return offer;
};

// After the pull, before the restart: the server keeps the choice.
const satAllRemember = async (offer, fire) => {
  if (!offer) return;
  try {
    await apiPost('/api/satellites/update-all/after-update', { enabled: offer.wanted });
  } catch {
    fire(offer.wanted
      ? 'Couldn’t keep the satellite choice. This card offers it again after the update.'
      : 'Couldn’t save that the satellites should be left alone. Check this card after the update.');
  }
};

const SatellitesUpdate = ({ admin, houseStarted, fire, plan }) => {
  const { data, refresh } = plan;
  const [asking, setAsking] = React.useState(false);
  const run = data && data.run;
  const running = !!run && run.state === 'running';
  // The house restarted under this card: ask again.
  React.useEffect(() => { if (houseStarted) refresh(); }, [houseStarted]);
  React.useEffect(() => {
    if (!data) return undefined;
    const t = setInterval(() => refresh(), running || data.pending ? 3000 : 30000);
    return () => clearInterval(t);
  }, [!!data, running, !!(data && data.pending)]);
  if (!data) return null;
  const behind = data.house_ready ? (data.behind || []) : [];
  const offline = data.offline || [];
  if (!running && !data.pending && !behind.length && !run) return null;
  // A run going, or about to start after the update: its progress is the
  // card, with nothing to press but what stops it.
  const busy = running || !!data.pending;
  // While one is about to start, the last run's results are from an earlier
  // version. And a room that is behind again isn't "upgraded" any more.
  const last = !running && data.pending ? null : run;
  const behindIds = new Set(behind.map((s) => s.satellite_id));
  const items = ((last && last.items) || [])
    .filter((i) => running || !(i.state === 'done' && behindIds.has(i.satellite_id)));
  const held = data.hold ? (SAT_ALL_HELD[data.hold] || null) : null;
  const stopRun = async () => {
    try { await apiPost('/api/satellites/update-all/stop', {}); }
    catch (e) { reportMutationFailure(fire, 'stop', e); }
    refresh();
  };
  const withdraw = async () => {
    try { await apiPost('/api/satellites/update-all/after-update', { enabled: false }); }
    catch (e) { reportMutationFailure(fire, 'that', e); }
    refresh();
  };
  const upgradeAll = async () => {
    if (asking) return;
    if (!await askConfirm(
      `Upgrade ${satAllCount(behind.length)}?\n\n${behind.map(satAllName).join('\n')}\n\n`
      + `One at a time, so the others keep listening. ${SAT_UPGRADE_EFFECT} `
      + 'Music playing there stops and starts again. One that is in a call or talking waits its turn.'
      + (offline.length
        ? `\n\nNot connected just now: ${satAllNames(offline)}. Tried at the end, and upgraded if it’s back.` : '')
    )) return;
    setAsking(true);
    try {
      await apiPost('/api/satellites/update-all', {});
    } catch (e) {
      reportMutationFailure(fire, 'upgrade', e);
    } finally {
      setAsking(false);
      refresh();
    }
  };
  return (
    <div className="version-satellites" style={{ padding: '10px 16px 14px', borderTop: '1px solid var(--border-soft)',
                                                  display: 'flex', flexDirection: 'column', gap: 6, fontSize: 13 }}>
      {running && (
        <div className="version-satellites-running" style={{ fontWeight: 600 }}>
          Upgrading the room satellites, one at a time. You can leave this page; it carries on.
          Domovoi can be updated again when this finishes.
          {run.stopping
            ? <div className="version-satellites-stopping">Stopping: the one being upgraded now finishes first, then no more.</div>
            : admin && <>{' '}<Button variant="ghost" onClick={stopRun}
                title="no further satellite is started; the one being upgraded now finishes">Stop</Button></>}
        </div>
      )}
      {!running && data.pending && (
        <div className="version-satellites-pending">
          {data.house_ready && !held
            ? 'The room satellites are upgraded next, one at a time, once they have reconnected.'
            : 'The house updates first. When it is back and healthy, each room satellite is upgraded in turn.'}
          {admin && <>{' '}<Button variant="ghost" onClick={withdraw}>Don’t upgrade them</Button></>}
        </div>
      )}
      {!running && held && (data.pending || behind.length > 0) && (
        <div className="version-satellites-held">{held}</div>
      )}
      {!busy && behind.length > 0 && (
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
          <span className="version-satellites-behind" style={{ flex: 1, minWidth: 200, color: 'var(--warn-ink)' }}>
            {behind.length === 1 ? '1 room satellite is' : `${behind.length} room satellites are`} on an older
            version than the house: {satAllNames(behind)}.
            {offline.length > 0 && ` Can’t be reached now: ${satAllNames(offline)}.`}
          </span>
          {admin
            ? !held && <Button variant="primary" icon="download-cloud" disabled={asking} onClick={upgradeAll}>Upgrade all satellites</Button>
            : <span style={{ color: 'var(--fg-muted)' }}>An admin can upgrade them here.</span>}
        </div>
      )}
      {last && last.stop_reason && (
        <div className="version-satellites-stopped" style={{ color: 'var(--warn-ink)' }}>
          {SAT_ALL_STOPPED[last.stop_reason] || 'Stopped.'}
        </div>
      )}
      {items.length > 0 && (
        <ul className="version-satellites-results" style={{ listStyle: 'none', margin: 0, padding: 0 }}>
          {items.map((i) => (
            <li key={i.satellite_id} data-state={i.state}
                style={{ color: i.state === 'done' ? 'var(--ok-ink)'
                  : i.state === 'failed' || i.state === 'skipped' ? 'var(--warn-ink)' : 'var(--fg-muted)' }}>
              {satAllName(i)}: {satAllLine(i)}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
};

const VersionSection = () => {
  const { data: cfg } = useApiObject('/api/config');
  // The satellites behind the house, and any "upgrade them all" run. While
  // one runs the server refuses a pull, so Update Domovoi waits.
  const satPlan = useApiObject('/api/satellites/update-all', { quiet: true });
  const satsRunning = !!(satPlan.data && satPlan.data.run && satPlan.data.run.state === 'running');
  // Checking and pulling talk to the git remote: greyed under "No"
  // (Settings → Privacy → Internet). Restarting stays — it never leaves the box.
  const internetOff = internetOffIn(cfg);
  const { data: core, error: coreError, refresh: refreshCore } = useApiObject('/api/config/version');
  // The web answered for the core: it could not reach it (bridge_response's
  // 502), or the core itself said it can't serve (503/504).
  const coreDown = !core && !!coreError && [502, 503, 504].includes(coreError.status);
  const [fire, node] = useToast();
  const [checking, setChecking] = React.useState(false);
  const [pulling, setPulling] = React.useState(false);
  // "Put the files back" (files_not_installed) is being sent.
  const [puttingBack, setPuttingBack] = React.useState(false);
  // The restart under way: 'apply' (Restart to apply changes) or 'plain'
  // (Restart Domovoi); null when there is none.
  const [restarting, setRestarting] = React.useState(null);
  // What it runs, as restartDomovoiServer tells it, in RestartUnderwayNote's
  // props ({ updating, plain }): what the operator said yes to (onStart),
  // then what the server took (onUnderway). A "Restart Domovoi" the update
  // unit runs as its full update is an update. Kept until the restart is
  // over, so the button's word holds while the card reads the version again.
  const [runs, setRuns] = React.useState(null);
  // The server took the restart and is away on purpose (onUnderway → onSettled).
  const [underway, setUnderway] = React.useState(false);
  const [status, setStatus] = React.useState(null);   // result of /version/check
  // An admin: signed in in this tab, or view-only after a reload, whose
  // press asks for the password once (data.js replays the restart). A
  // household member without the admin password never sees the restart.
  const admin = useAdminSignedIn();
  // A restart the server says is under way and this card isn't waiting on
  // itself (see the header): what it runs, or null.
  const serverRuns = useServerRestartFollow({
    core, fire, busy: !!restarting,
    onSettled: () => { setStatus(null); return refreshCore(); },
  });

  const check = async ({ quiet = false } = {}) => {
    setChecking(true); setStatus(null);
    try {
      const res = await apiPost('/api/config/version/check', {});
      setStatus(res);
      if (quiet) return;
      if (res && res.error) {
        fire(`update check failed: ${res.error}`);
      } else if (!res || !res.upstream) {
        fire(res && res.channel === 'stable' && !res.latest_release
          ? 'no release has been published on the stable channel yet'
          : 'no upstream configured — can’t check');
      } else {
        fire(versionCheckWords(res));
      }
    } catch (e) {
      if (!quiet) reportMutationFailure(fire, 'update check', e);
    } finally {
      setChecking(false);
    }
  };

  // The core restarted under this open card (an update started in another
  // browser, a restart by hand, or this tab's own whose follow it missed):
  // what the card holds (the old version, "12 commits behind" from a check
  // against the old code) is stale. The core's start moving (or the commit
  // it runs) is the signal: drop the old check and ask again. While the
  // core is away the card asks every few seconds, so it notices the
  // return without a reload.
  const bootKey = core ? `${core.started_at == null ? '' : core.started_at}|${core.sha || ''}` : null;
  const seenBoot = React.useRef(null);
  React.useEffect(() => {
    if (bootKey == null) return;
    const had = seenBoot.current;
    seenBoot.current = bootKey;
    if (had == null || had === bootKey) return;
    setStatus(null);
    if (!internetOff) check({ quiet: true });
  }, [bootKey]);
  React.useEffect(() => {
    if (!coreDown) return undefined;
    const t = setInterval(() => { refreshCore(); }, 4000);
    return () => clearInterval(t);
  }, [coreDown]);

  // Follow the other channel. Nothing moves now: the server makes the
  // local branch at the code it runs and tracks origin/<channel>; the
  // check that follows says what is new there.
  const [switching, setSwitching] = React.useState(false);
  const switchChannel = async (to) => {
    if (!to || !core || to === core.channel) return;
    if (!await askConfirm(to === 'stable'
      ? 'Turn development updates off: signed releases only?\n\nNothing changes now. ' +
        'The update check then offers each new signed release. If this server already ' +
        'runs newer code than the latest release, it stays as it is, and updates resume ' +
        'with the next signed release that includes it.'
      : 'Turn on development updates?\n\n' + DEV_CHANNEL_WARNING + '\n\nNothing changes ' +
        'now. The update check then offers each new change on main, which is ' +
        'tested less than a release.'
    )) return;
    setSwitching(true);
    try {
      const res = await apiPost('/api/config/version/channel', { channel: to });
      if (res && res.ok) {
        fire(to === 'main' ? 'development updates on' : to === 'stable' ? 'signed releases only' : `now following ${to}`);
        setStatus(null);
        await refreshCore();
        await check();
      } else {
        fire(`channel not changed: ${(res && res.error) || 'unknown'}`);
      }
    } catch (e) {
      reportMutationFailure(fire, 'channel switch', e);
    } finally {
      setSwitching(false);
    }
  };

  // The one-time development-channel notice has been read: it doesn't
  // come back (git_version.dismiss_dev_channel_notice).
  const dismissDevNotice = async () => {
    setSwitching(true);
    try {
      const res = await apiPost('/api/config/version/dev-notice/dismiss', {});
      if (res && res.ok) await refreshCore();
    } catch (e) {
      reportMutationFailure(fire, 'notice', e);
    } finally {
      setSwitching(false);
    }
  };

  // "Keep following main": the server records main as the household's
  // choice (git config domovoi.intendedChannel; switch_channel to the
  // channel it already follows does only that), so the stable nudge below
  // doesn't come back for a house that is on main on purpose.
  const keepMain = async () => {
    setSwitching(true);
    try {
      const res = await apiPost('/api/config/version/channel', { channel: 'main' });
      if (res && res.ok) {
        fire('staying on main');
        await refreshCore();
      } else {
        fire(`not saved: ${(res && res.error) || 'unknown'}`);
      }
    } catch (e) {
      reportMutationFailure(fire, 'channel choice', e);
    } finally {
      setSwitching(false);
    }
  };

  // A Windows install's second half (windows_side, domovoi/windows_side.py).
  // A Mac install (kind "mac") has a host side too: with the updater
  // ("updates") it has the Windows flow, worded for a Mac (macStep); one
  // from before it gets its row and a line only (the Mac side is updated by
  // hand there). `host` is the side the one press and the request are for.
  const hostSide = core && core.windows_side && core.windows_side.present ? core.windows_side : null;
  const win = hostSide && (hostSide.kind || 'windows') === 'windows' ? hostSide : null;
  const mac = hostSide && hostSide.kind === 'mac' ? hostSide : null;
  const macStep = mac && mac.updates ? mac : null;
  const host = win || macStep;
  const hostKind = macStep ? 'mac' : 'windows';
  const [requesting, setRequesting] = React.useState(false);
  // Ask the tray on the PC (the Domovoi app on the Mac) for the host step.
  // afterLinux: this press updated the Linux side first (the card words a
  // declined prompt by it). A press while one waits joins it (`joined`):
  // never a second run.
  const requestWindows = async (afterLinux = false) => {
    setRequesting(true);
    try {
      const res = await apiPost('/api/config/version/windows-request', { after_linux: !!afterLinux });
      if (res && res.ok) {
        fire(macStep
          ? (res.joined
            ? 'the Mac has been asked already: finish there'
            : res.tray && res.tray.running === false
              ? 'sign in on the Mac to finish: its Domovoi icon does the Mac part'
              : browserOnThisPc()
                ? 'the Mac part is next: macOS asks for an administrator’s password on this Mac'
                : 'finish on your Mac: click the Domovoi notification there')
          : res.joined
            ? 'the PC has been asked already: finish there'
            : res.tray && res.tray.running === false
              ? 'sign in on the PC to finish: its Domovoi icon does the Windows part'
              : browserOnThisPc()
                ? 'the Windows part is next: Windows asks for an administrator’s permission on this PC'
                : 'finish on your PC: click the Domovoi notification there');
      } else {
        fire(`the ${macStep ? 'Mac' : 'Windows'} part wasn’t asked for: ${(res && (res.detail || res.error)) || 'unknown'}`);
      }
    } catch (e) {
      reportMutationFailure(fire, macStep ? 'the Mac update' : 'the Windows update', e);
    } finally {
      setRequesting(false);
      refreshCore();
    }
  };
  // Withdraw a request nobody at the PC (or the Mac) has started (the
  // core's /v1/admin/windows/request/cancel); the tray (the Mac app) stops
  // showing it at its next poll.
  const [cancelling, setCancelling] = React.useState(false);
  const cancelWindows = async () => {
    setCancelling(true);
    try {
      const res = await apiPost('/api/config/version/windows-request/cancel', {});
      fire(res && res.ok ? `request withdrawn: the ${macStep ? 'Mac' : 'PC'} stops showing it` : `the request wasn’t withdrawn: ${(res && (res.detail || res.error)) || 'unknown'}`);
    } catch (e) {
      reportMutationFailure(fire, macStep ? 'cancelling the Mac update' : 'cancelling the Windows update', e);
    } finally {
      setCancelling(false);
      refreshCore();
    }
  };
  // While the PC (or the Mac) has a request, follow the tray's progress.
  const pendingRequest = !!(host && host.request);
  React.useEffect(() => {
    if (!pendingRequest) return undefined;
    const t = setInterval(() => { refreshCore(); }, 10000);
    return () => clearInterval(t);
  }, [pendingRequest]);

  // An update already under way (another tab, another device, a second
  // press): said as that, and the card follows it, never "update failed".
  const UNDER_WAY = /under way|already running|in progress/i;
  const alreadyUpdating = async () => {
    let now = null;
    try { now = await apiGet('/api/config/version', { quiet: true }); } catch { /* the pull below says */ }
    if (now && now.restart_in_progress) {
      fire('already updating — this card follows it');
      refreshCore();
      return true;
    }
    return false;
  };

  // The one press: pull, then the restart that loads it (asked once, here),
  // then, on a Windows install, the Windows step when the release the Linux
  // side now includes is newer than the Windows side (on a Mac install with
  // the updater, the Mac step, the same way). On a Linux server
  // this is the press only where the restart can run unattended through the
  // update unit (backup, migrations, roll back); elsewhere the pull and the
  // restart stay two steps (pull, below).
  const updateOnePress = async () => {
    const sats = satAllOffer(admin, satPlan.data);
    if (!await askConfirm(macStep
      ? 'Update Domovoi?\n\n' +
        'First the Linux part: Domovoi pulls the latest code, then backs up, applies it and restarts ' +
        '(the rooms, phones and this dashboard lose Domovoi for a minute or two; it rolls back if it ' +
        'doesn’t come back healthy).\n\n' +
        'Then the Mac part, when the release it now includes has a newer one: ' +
        (browserOnThisPc()
          ? 'macOS asks for an administrator’s password on this Mac.'
          : 'you finish it on the Mac (the Domovoi icon in its menu bar shows a notification; macOS asks for an administrator’s password).')
      : win
      ? 'Update Domovoi?\n\n' +
        'First the Linux part: Domovoi pulls the latest code, then backs up, applies it and restarts ' +
        '(the rooms, phones and this dashboard lose Domovoi for a minute or two; it rolls back if it ' +
        'doesn’t come back healthy).\n\n' +
        'Then the Windows part, when the release it now includes has a newer one: ' +
        (browserOnThisPc()
          ? 'Windows asks for an administrator’s permission on this PC.'
          : 'you finish it on the PC (the Domovoi icon there shows a notification; Windows asks for an administrator’s permission).')
      : 'Update Domovoi?\n\n' +
        'Domovoi pulls the latest code, then backs up, applies it and restarts (the rooms, phones and ' +
        'this dashboard lose Domovoi for a minute or two; it rolls back if it doesn’t come back healthy).',
      sats ? { check: sats } : {}
    )) return;
    setPulling(true);
    let res = null;
    try {
      if (await alreadyUpdating()) { setPulling(false); return; }
      res = await apiPost('/api/config/version/pull', {});
    } catch (e) {
      reportMutationFailure(fire, 'update', e);
      setPulling(false);
      return;
    }
    setPulling(false);
    const notice = res && res.notice ? `${res.notice}. ` : '';
    if (!res || !res.pulled) {
      if (res && UNDER_WAY.test(res.error || '')) { fire('already updating — this card follows it'); refreshCore(); return; }
      fire(`${notice}update failed: ${(res && res.error) || 'unknown'}`);
      return;
    }
    setStatus(null);
    await satAllRemember(sats, fire);
    if (sats) satPlan.refresh();
    const ok = await restart(false, true);
    // The restart was refused or declined, so nothing is updating: the
    // satellite choice made with it goes too.
    if (!ok && sats && sats.wanted) {
      let v = null;
      try { v = await apiGet('/api/config/version', { quiet: true }); } catch { /* it is restarting */ }
      if (v && !v.restart_in_progress) {
        await satAllRemember({ wanted: false }, fire);
        satPlan.refresh();
      }
    }
    if (!ok || !host) return;
    let now = null;
    try { now = await apiGet('/api/config/version', { quiet: true }); } catch { /* the card reads it again */ }
    const w = now && now.windows_side;
    if (w && w.present && w.step_needed) await requestWindows(true);
  };

  // "Update Domovoi" while the Windows step (the Mac step) is needed and nothing says the
  // Linux side is behind: a check first when there has been none (the
  // card hides "Check for updates" then), so the one press takes the Linux
  // side along when it is behind too; else the Windows step alone.
  const updateWindowsSide = async () => {
    if (status == null) {
      let res = null;
      setChecking(true);
      try {
        res = await apiPost('/api/config/version/check', {});
        setStatus(res);
      } catch { /* the Windows step needs no check */ } finally {
        setChecking(false);
      }
      const bad = core && core.bad_sha;
      if (res && res.upstream && !res.error && (res.behind || 0) > 0 && !(bad && res.upstream_sha === bad)) {
        await updateOnePress();
        return;
      }
    }
    await requestWindows(false);
  };

  const pull = async () => {
    const sats = satAllOffer(admin, satPlan.data);
    if (!await askConfirm(
      'Update Domovoi?\n\n' +
      'This puts the newest version on the Domovoi server but does not start it yet — ' +
      'this panel will then offer the restart that does. Room satellites are ' +
      'upgraded after that.',
      sats ? { check: sats } : {}
    )) return;
    setPulling(true);
    try {
      if (await alreadyUpdating()) return;
      const res = await apiPost('/api/config/version/pull', {});
      // notice: Domovoi cleaned up after an interrupted git first
      // (domovoi/git_lock.py), said in plain words rather than git's own.
      const notice = res && res.notice ? `${res.notice}. ` : '';
      if (res && res.pulled) {
        await satAllRemember(sats, fire);
        if (sats) satPlan.refresh();
        fire(`${notice}pulled${res.new_sha ? ` — now ${res.new_sha}` : ''}. Restart to apply.`);
        setStatus(null);
        refreshCore();
      } else if (res && UNDER_WAY.test(res.error || '')) {
        fire('already updating — this card follows it');
        refreshCore();
      } else {
        fire(`${notice}pull failed: ${(res && res.error) || 'unknown'}`);
      }
    } catch (e) {
      reportMutationFailure(fire, 'pull', e);
    } finally {
      setPulling(false);
    }
  };

  // A refused update left the program files at a commit the update unit
  // never installed (files_not_installed): put them back to the installed
  // one. An admin's press, confirmed every time; the server moves nothing
  // by itself, and refuses when the files changed since this read.
  const putBack = async () => {
    const f = core && core.files_not_installed;
    if (!f) return;
    if (!await askConfirm(
      `Put the files back to ${f.installed_version}?\n\n` +
      `The program files on this server are at ${f.checkout_version}, which was never installed. ` +
      `Domovoi moves them back to the installed version (${shortCommit(f.installed_sha)}). ` +
      'Nothing else changes, and nothing restarts. If any program file was changed by hand, ' +
      'Domovoi says so and changes nothing.'
    )) return;
    setPuttingBack(true);
    try {
      const res = await apiPost('/api/config/version/put-back',
                                { checkout_sha: f.checkout_sha, installed_sha: f.installed_sha });
      if (res && res.ok) fire(res.message || `Put back to ${f.installed_version}.`);
      else fire(`Not put back: ${(res && res.error) || 'unknown'}`);
    } catch (e) {
      reportMutationFailure(fire, 'the put-back', e);
    } finally {
      setPuttingBack(false);
      setStatus(null);
      refreshCore();
    }
  };

  // The restart itself (confirm, bounce, wait for the server to come back)
  // is restartDomovoiServer in components.jsx, shared with the Plugins
  // page's "restart to finish the upgrade". `plain`: Restart Domovoi, with
  // nothing waiting to load (which the update unit may still run as its
  // full update; restartDomovoiServer asks, and onUnderway says).
  const restart = (plain, confirmed = false) => restartDomovoiServer({
    core, fire, plain, confirmed,
    onStart: (how) => { setRestarting(plain ? 'plain' : 'apply'); setRuns(how || null); },
    onUnderway: (how) => { if (how) setRuns(how); setUnderway(true); },
    onSettled: () => { setUnderway(false); setStatus(null); return refreshCore(); },
  }).finally(() => { setUnderway(false); setRestarting(null); setRuns(null); });

  // "Check for updates by itself": the admin's config write (the registry's
  // update_auto_check). Editable only while it is the setting that decides
  // (on, or off by the admin's choice), never while the internet answer is
  // what keeps it off.
  const [savingAuto, setSavingAuto] = React.useState(false);
  const autoWhy = core && core.updates && core.updates.auto_check ? core.updates.auto_check.why_off : null;
  const autoEditable = !autoWhy || autoWhy === 'setting_off';
  const setAutoCheck = async (on) => {
    setSavingAuto(true);
    try {
      const res = await apiPatch('/api/config/editable', { changes: { update_auto_check: !!on } });
      const rejected = (res && res.rejected) || {};
      if ('update_auto_check' in rejected) {
        fire(saveRefusal(res, 'update_auto_check', rejected.update_auto_check));
        setStatus(null);
      } else {
        fire(on ? 'Domovoi looks by itself once a day now.' : 'Domovoi won’t look by itself now.');
        setStatus(null);
      }
    } catch (e) {
      reportMutationFailure(fire, 'the setting', e);
    } finally {
      setSavingAuto(false);
      refreshCore();
    }
  };

  // Home's Update (#settings/about/update-now): a quiet check when there is
  // none, then this card's own one update action, with its usual
  // confirmation. Nothing to press: said so.
  const [updateAsked, setUpdateAsked] = React.useState(() => updateNowAsked());
  React.useEffect(() => {
    const follow = () => { if (updateNowAsked()) setUpdateAsked(true); };
    window.addEventListener('hashchange', follow);
    return () => window.removeEventListener('hashchange', follow);
  }, []);
  React.useEffect(() => {
    if (!updateAsked || !core) return;
    setUpdateAsked(false);
    try { window.history.replaceState(null, '', '#settings/about/updates'); } catch { /* the address stays */ }
    if (!admin) return;
    (async () => {
      const bad = core.bad_sha;
      if (pendingRestart(core).any) {
        if (core.restart_capable) await restart(false);
        else fire('Restart Domovoi to finish the update.');
        return;
      }
      let res = status;
      if (res == null && !internetOff) {
        setChecking(true);
        try {
          res = await apiPost('/api/config/version/check', {});
          setStatus(res);
        } catch { res = null; } finally {
          setChecking(false);
        }
      }
      const behindNow = !!(res && res.upstream && !res.error && (res.behind || 0) > 0
                           && !(bad && res.upstream_sha === bad));
      if (behindNow && !internetOff) {
        await (onePress ? updateOnePress() : pull());
      } else if (host && host.step_needed && !windowsStepFailed(host) && !host.request) {
        await updateWindowsSide();
      } else {
        fire('Already up to date.');
      }
    })();
  }, [updateAsked, core]);

  const webVer = cfg && cfg.web_version;
  // `sha` is the RUNNING code (captured at the core's boot), not whatever is
  // checked out right now — those diverge after a pull without a restart,
  // which is exactly when someone looks at this panel.
  const coreSha = core && core.sha;
  const checkoutSha = core && core.checkout_sha;
  // Its release label ("1.0.0", "1.0.0 + 14 (abc1234)"); the SHA beside it
  // only when the label doesn't already name it.
  const coreLabel = core && typeof core.version === 'string' ? core.version : null;
  const labelHasSha = (label, sha) => !!(label && sha && label.includes(String(sha).replace(/-dirty$/, '').slice(0, 7)));
  // The update channel: what the check and the pull follow, and the ones an
  // admin may switch to (root's DOMOVOI_UPSTREAM_BRANCH can narrow them).
  const channel = core && typeof core.channel === 'string' ? core.channel : null;
  const channelPin = core && Array.isArray(core.channel_pin) ? core.channel_pin : null;
  const channelChoices = (core && Array.isArray(core.channels) ? core.channels : [])
    .filter((c) => !channelPin || channelPin.includes(c));
  // Pulled code and staged plugin upgrades both wait on the same restart;
  // the panel says which (see pendingRestart in components.jsx).
  const pending = pendingRestart(core);
  const restartPending = pending.any;
  const codePending = pending.code;
  const behind = status && status.upstream ? status.behind : null;
  const restartCapable = !!(core && core.restart_capable);
  const updateUnit = !!(core && core.restart_mode === 'update');
  // One press (pull, then the restart) where the update unit can run the
  // restart unattended, and always on a Windows install; else two steps.
  const onePress = !!host || (updateUnit && restartCapable);
  const lastUpdate = core && core.last_update;
  const lastPill = lastUpdate && (UPDATE_RESULT_PILL[lastUpdate.status]
                                  || { tone: 'idle', label: lastUpdate.status });
  // The update unit rolled this commit back. Pulling it again would only
  // repeat that, so while the upstream still points at it there is nothing
  // to offer but another check later.
  const badSha = core && core.bad_sha;
  const upstreamIsBad = !!(badSha && status && status.upstream_sha === badSha);
  // The last update was refused and the checkout is a commit the update
  // unit never installed (git_version.files_not_installed): the put-back's
  // offer below.
  const notInstalled = core && core.files_not_installed && core.files_not_installed.checkout_sha
    ? core.files_not_installed : null;
  // One action at a time, in the order the operator actually needs them:
  // code already on disk beats fetching more of it, and "check" is only
  // honest when we have no reason to think anything is pending.
  // 'busy' first: while a restart is under way nothing else may start.
  // Stable = signed releases only (R7-SUPPLY-3): the check found an update
  // no signed release names ('unsigned': nothing to press but another
  // check), or this server runs code off the release line ('stays': it
  // stays as it is; never a move back without the household's say).
  const unsignedHeld = !!(status && status.signed_update && status.signed_update.ok === false);
  const offRelease = !!(status && status.upstream && status.channel === 'stable'
                        && status.behind > 0 && status.ahead > 0);
  const mode = serverRuns ? 'busy' : restartPending ? 'restart'
    : ((behind || 0) > 0
      ? (upstreamIsBad ? 'held' : offRelease ? 'stays' : unsignedHeld ? 'unsigned' : 'pull')
      : 'check');
  // Modes with nothing to install now: the check is the one button.
  const waiting = mode === 'check' || mode === 'held' || mode === 'unsigned' || mode === 'stays';
  // The Windows step (on a Mac install with the updater, the Mac step) is
  // known to be pending (needed, and not after a failed run, which gets
  // "Try again"): then "Check for updates" isn't offered; "Update Domovoi"
  // (windowsUpdate), or the request the PC (the Mac) has.
  const windowsPending = waiting && !!(host && host.step_needed) && !windowsStepFailed(host);
  const windowsUpdate = windowsPending && !host.request;
  // Restart Domovoi: an admin's, whenever no restart is waiting (that one
  // is the primary action, and it restarts too). On a host that can't
  // restart itself, the command to run instead.
  const plainRestart = admin && !!core && mode !== 'restart' && mode !== 'busy';
  const plainRunning = restarting === 'plain';
  // The switch is an admin's, and only where there is somewhere to go.
  // Not while the server can't read root's settings file: it can't tell
  // which channels the update unit would accept (channel_pin_problem).
  const pinUnknown = !!(core && core.channel_pin_problem);
  const canSwitch = admin && !!core && mode !== 'busy' && !pinUnknown
                    && channelChoices.some((c) => c !== channel);
  // The "Development channel (unsigned)" switch: on = main, off = stable.
  // Offered only where root's update unit allows both.
  const devSwitch = canSwitch && channelChoices.includes('main') && channelChoices.includes('stable');
  const devOn = channel === 'main';
  // Where turning development updates on is the way forward (the clear
  // path for a house on stable at code no signed release holds yet).
  const canTurnDevOn = devSwitch && !devOn;
  // On stable, past the latest release (switched from main): nothing to
  // pull until a release includes this code.
  const aheadOfRelease = !!(status && status.upstream && status.channel === 'stable'
                            && status.behind === 0 && status.ahead > 0);
  // Set up to follow stable before the first release (provision.sh then
  // follows main, and remembers what was asked for): once a release is out,
  // say so. Nothing switches by itself; the switch is above.
  const releaseOut = (core && core.latest_release) || (status && status.latest_release) || null;
  const stableWaiting = !!(core && core.channel_intended === 'stable' && channel && channel !== 'stable' && releaseOut);
  // Signed updates (docs/LINUX_HOST.md): whether the checked-out commit
  // carries a signature by a key in the server's root-owned allowed-signers
  // file. One badge: signed (verified); else what it is, and whether that
  // stops an update (enforced) or only means signing isn't set up yet.
  const sig = core && core.signature;
  // Update notices: the latest signed release and how this code relates to
  // it (a fresh check's answer first, else the version read's).
  const updates = (status && status.updates) || (core && core.updates) || null;
  const auto = updates && updates.auto_check ? updates.auto_check : null;
  const latest = updates && updates.latest_release && updates.latest_release.signed
    && updateVersion(updates.latest_release.version) ? updates.latest_release : null;
  const latestVersion = latest ? latest.version : null;
  const latestHighlights = latest ? updateHighlights(latest.highlights) : [];
  const relation = updates && latest ? updates.relation : 'unknown';
  const notice = updates && updates.notice && updates.notice.available === true
    && updateVersion(updates.notice.version) ? updates.notice : null;
  // On main, line (c) below says where this code stands against the latest
  // release: it replaces the "not a signed release" badge and the "latest
  // release" words, so nothing is said twice. Unknown keeps the badge.
  const mainLine = channel === 'main' && (relation === 'ahead' || relation === 'same' || relation === 'behind');
  const sigBadge = sig && sig.status && sig.status !== 'unknown'
    && !(mainLine && !sig.enforced && sig.status !== 'verified') ? (
    sig.status === 'verified'
      ? { tone: 'ok', label: 'signed',
          title: `the checked-out commit is signed by ${sig.signer || 'an allowed key'} (${sig.allowed_signers})` }
      // On the main channel the checked-out commit is a merge on main, not a
      // signed release: expected, so say so calmly unless signing is enforced.
      : (channel === 'main' && !sig.enforced)
      ? { tone: 'idle', label: 'main channel: not a signed release (expected)',
          title: 'this server follows main, whose commits are not signed releases; switch to stable for signed releases' }
      : { tone: sig.enforced ? 'err' : 'warn',
          label: sig.status === 'unsigned' ? 'unsigned' : 'signature not verified',
          title: sig.enforced
            ? `the checked-out commit ${sig.detail || sig.status}; signed updates are enforced on this server, so an update would refuse it`
            : `the checked-out commit is ${sig.detail || sig.status}; signed updates are not enforced on this server (no ${sig.allowed_signers})` }
  ) : null;

  return (
    <Card title="Version"
          sub="The Domovoi release this server runs, which updates it follows, and the update check.">
      {/* minmax(0, 1fr): the value column may shrink below its content's
          width, so at 360 px the channel switch fits the card instead of
          pushing past its edge. */}
      <div style={{ padding: '12px 16px', display: 'grid', gridTemplateColumns: '140px minmax(0, 1fr)',
                    rowGap: 8, fontSize: 13, alignItems: 'center' }}>
        <div className="label">web build</div>
        <div className="mono" style={{ color: webVer ? 'var(--fg)' : 'var(--fg-faint)' }}>{webVer || '—'}</div>
        <div className="label">{win || mac ? 'Linux side' : 'domovoi'}</div>
        <div className="mono" style={{ color: coreSha ? 'var(--fg)' : 'var(--fg-faint)', display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
          {coreLabel && <span className="version-label" style={{ userSelect: 'all' }}>{coreLabel}</span>}
          {(!coreLabel || !labelHasSha(coreLabel, coreSha)) && (
            <span style={{ userSelect: 'all', color: coreLabel ? 'var(--fg-muted)' : undefined }}>{coreSha || '—'}</span>
          )}
          {coreSha && coreSha.endsWith('-dirty') &&
            <Pill tone="warn">uncommitted changes</Pill>}
          {sigBadge && <span className="version-signature" title={sigBadge.title}><Pill tone={sigBadge.tone}>{sigBadge.label}</Pill></span>}
          {core && core.uptime_sec != null && (
            <span style={{ color: 'var(--fg-muted)', fontSize: 12 }}>
              running {fmtUptime(core.uptime_sec)}
            </span>
          )}
        </div>
        <AiEngineLine/>
        {win && (
          <React.Fragment>
            <div className="label">Windows side</div>
            <div className="version-windows mono" style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
              <span style={{ userSelect: 'all' }}>{win.version}</span>
              {win.build_commit && (
                <span style={{ color: 'var(--fg-muted)', userSelect: 'all' }} title={`built from ${win.build_commit}`}>
                  ({shortCommit(win.build_commit)})
                </span>
              )}
              {win.step_needed && win.target && (
                <span className="version-windows-behind" title={`the Linux side includes Domovoi ${win.target.version}`}>
                  <Pill tone="warn">Windows side is behind: {win.target.version} is out</Pill>
                </span>
              )}
              <span style={{ color: 'var(--fg-muted)', fontSize: 12, fontFamily: 'var(--font-sans, inherit)' }}>updates on releases</span>
            </div>
          </React.Fragment>
        )}
        {mac && (
          <React.Fragment>
            <div className="label">Mac side</div>
            <div className="version-mac mono" style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
              <span style={{ userSelect: 'all' }}>{mac.version}</span>
              {mac.build_commit && (
                <span style={{ color: 'var(--fg-muted)', userSelect: 'all' }} title={`built from ${mac.build_commit}`}>
                  ({shortCommit(mac.build_commit)})
                </span>
              )}
              {(mac.why_not === 'mac_by_hand' || mac.step_needed) && mac.target && (
                <span className="version-mac-behind" title={`the Linux side includes Domovoi ${mac.target.version}`}>
                  <Pill tone="warn">Mac side is behind: {mac.target.version} is out</Pill>
                </span>
              )}
              <span style={{ color: 'var(--fg-muted)', fontSize: 12, fontFamily: 'var(--font-sans, inherit)' }}>updates on releases</span>
            </div>
          </React.Fragment>
        )}
        {codePending && (
          <React.Fragment>
            <div className="label">checked out</div>
            <div className="mono" style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
              {core.checkout_version && <span>{core.checkout_version}</span>}
              {!labelHasSha(core.checkout_version, checkoutSha) && <span style={{ userSelect: 'all' }}>{checkoutSha}</span>}
              <Pill tone="warn">restart to load</Pill>
            </div>
          </React.Fragment>
        )}
        {core && (channel || canSwitch) && (
          <React.Fragment>
            <div className="label">updates</div>
            <div className="version-channel" style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', fontSize: 12 }}>
              {devSwitch ? (
                <span className="version-dev-switch" style={{ display: 'flex', flexDirection: 'column', gap: 4, minWidth: 0 }}>
                  <label style={{ display: 'inline-flex', alignItems: 'center', gap: 8, cursor: 'pointer', color: 'var(--fg)' }}
                         title={internetOff ? NEEDS_INTERNET_TEXT : 'which updates this server follows; switching moves no code'}>
                    <input type="checkbox" checked={devOn} aria-label="Development channel (unsigned)"
                           disabled={switching || internetOff || !!restarting || pulling}
                           onChange={(e) => switchChannel(e.target.checked ? 'main' : 'stable')}/>
                    Development channel (unsigned)
                  </label>
                  <span className="version-dev-warning" style={{ color: 'var(--fg-muted)' }}>
                    {devOn ? 'On: this server gets every change on main. ' : 'Off: this server installs signed releases only. '}
                    {DEV_CHANNEL_WARNING}
                  </span>
                  {channel && channel !== 'main' && channel !== 'stable' && (
                    <span className="version-dev-branch" style={{ color: 'var(--fg-muted)' }}>
                      This server follows <span className="mono">{channel}</span>, which is not a channel.{' '}
                      <Button variant="ghost" disabled={switching || internetOff || !!restarting || pulling}
                              onClick={() => switchChannel('stable')}>Follow signed releases</Button>
                    </span>
                  )}
                </span>
              ) : (
                <span>
                  <span className="mono">{channel}</span>
                  {CHANNEL_TEXT[channel] && <span style={{ color: 'var(--fg-muted)' }}>{`: ${CHANNEL_TEXT[channel]}`}</span>}
                  {channel === 'main' && <span className="version-dev-warning" style={{ color: 'var(--fg-muted)' }}>{` · ${DEV_CHANNEL_WARNING}`}</span>}
                </span>
              )}
              {switching && <span style={{ color: 'var(--fg-muted)' }}>switching…</span>}
              {admin && pinUnknown && (
                <span style={{ color: 'var(--fg-muted)' }}
                      title="the server can't read /etc/default/domovoi-update, where its update unit may pin a branch; making it readable (chmod 0644) brings the switch back">
                  can’t switch: the server can’t read its update settings
                </span>
              )}
              {admin && !canSwitch && !pinUnknown && channelPin && (
                <span style={{ color: 'var(--fg-muted)' }}
                      title="DOMOVOI_UPSTREAM_BRANCH in /etc/default/domovoi-update, which only an administrator on the server can change">
                  set on the server
                </span>
              )}
            </div>
          </React.Fragment>
        )}
        {/* Admins only: the core adds schema_version to an admin's read
            alone (the highest Flyway migration applied), and leaves it
            out when it can't read it. Plain text, nothing to press. */}
        {core && typeof core.schema_version === 'string' && core.schema_version && (
          <React.Fragment>
            <div className="label">database schema</div>
            <div className="version-schema mono" style={{ userSelect: 'all' }}>{core.schema_version}</div>
          </React.Fragment>
        )}
        {core && core.last_watchdog_restart && core.last_watchdog_restart.at && (
          <React.Fragment>
            <div className="label">last freeze</div>
            <div className="version-last-freeze" style={{ fontSize: 12, color: 'var(--fg-muted)' }}>
              {new Date(core.last_watchdog_restart.at).toLocaleString()} · restarted · {core.last_watchdog_restart.reason}
              {' '}<a className="home-link" href="#settings/health/freezes">details</a>
            </div>
          </React.Fragment>
        )}
        {lastUpdate && (
          <React.Fragment>
            <div className="label">last update</div>
            <div className="mono" style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
              <Pill tone={lastPill.tone}>{lastPill.label}</Pill>
              <span>
                {lastUpdate.mode === 'update' && lastUpdate.from_sha !== lastUpdate.to_sha
                  ? `${shortCommit(lastUpdate.from_sha)} → ${shortCommit(lastUpdate.to_sha)}`
                  : `restart at ${shortCommit(lastUpdate.to_sha)}`}
              </span>
              {lastUpdate.finished_at && (
                <span style={{ color: 'var(--fg-muted)', fontSize: 12 }}>
                  {new Date(lastUpdate.finished_at).toLocaleString()}
                </span>
              )}
            </div>
          </React.Fragment>
        )}
      </div>
      {coreDown && (
        <div className="version-core-down" style={{ padding: '0 16px 14px', display: 'flex', flexDirection: 'column', gap: 8 }}>
          <div style={{ fontSize: 12, color: 'var(--err-ink)' }}>
            The Domovoi core isn’t answering, so the rooms and the app can’t reach it.
          </div>
          <CoreRestart onBack={() => { setStatus(null); return refreshCore(); }}/>
        </div>
      )}
      {lastUpdate && lastUpdate.error && lastUpdate.status !== 'ok' && lastUpdate.status !== 'running' && (
        <div className="mono" style={{ padding: '0 16px 12px', fontSize: 11, color: 'var(--fg-muted)',
                                       overflowWrap: 'anywhere' }}>
          {lastUpdate.error}
        </div>
      )}
      {lastUpdate && <LastUpdateWarnings lastUpdate={lastUpdate}/>}
      {core && core.document_worker_trouble && (
        <div className="version-document-trouble" style={{ padding: '0 16px 12px', fontSize: 12, color: 'var(--warn-ink)' }}>
          {core.document_worker_trouble}
        </div>
      )}
      {notInstalled && mode !== 'busy' && (
        // R7F-UPDATE-1: the update was refused, and the checkout is a
        // commit the update unit never installed. The offer is an admin's;
        // nothing moves without the press and its confirmation.
        <div className="version-not-installed" style={{ padding: '0 16px 12px', fontSize: 12, color: 'var(--warn-ink)',
                                                       display: 'flex', flexDirection: 'column', gap: 8 }}>
          <span>
            The program files on this computer are at a version that wasn’t installed
            (<span className="mono">{notInstalled.checkout_version}</span>).{' '}
            {notInstalled.running_installed
              ? 'The house is still running the installed version, but a restart would use these files.'
              : 'Domovoi is already running these files: it restarted after they changed.'}
            {notInstalled.installed_present
              ? <React.Fragment>{' '}Put the files back to the installed version
                  (<span className="mono">{notInstalled.installed_version}</span>)?</React.Fragment>
              : <React.Fragment>{' '}This server’s copy of the code doesn’t hold the installed version
                  (<span className="mono">{notInstalled.installed_version}</span>), so the files can’t be put back from here.</React.Fragment>}
            {notInstalled.installed_present && !admin && ' An admin can put them back here.'}
          </span>
          {notInstalled.installed_present && admin && (
            <span>
              <Button variant="secondary" icon="rotate-ccw" onClick={putBack}
                      disabled={puttingBack || pulling || !!restarting}
                      title="moves the program files back to the version the update installed; asks first, restarts nothing">
                {puttingBack ? 'Putting back…' : 'Put the files back'}
              </Button>
            </span>
          )}
        </div>
      )}
      {codePending && mode !== 'busy' && (
        <div style={{ padding: '0 16px 12px', fontSize: 12, color: 'var(--warn-ink)' }}>
          New code is on disk but this process is still running the old
          modules{restartCapable ? ' — restart below to load it.'
                                 : ' — restart the Domovoi server for it to take effect.'}
        </div>
      )}
      {pending.plugins.length > 0 && mode !== 'busy' && (
        <div style={{ padding: '0 16px 12px', fontSize: 12, color: 'var(--warn-ink)' }}>
          Plugin upgrade{pending.plugins.length === 1 ? '' : 's'} waiting for a restart:{' '}
          <span className="mono">{pending.plugins.map(pluginUpgradeLabel).join(', ')}</span>
          {restartCapable ? ' — restart below to finish.' : ' — restart the Domovoi server to finish.'}
        </div>
      )}
      <div style={{ padding: '0 16px 14px', display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
        {mode === 'busy' && (
          <Button variant="primary" icon="refresh-cw" disabled
                  title="a restart is under way — this card shows the version it runs when it’s done">
            {serverRuns.updating ? 'Updating…' : 'Restarting…'}
          </Button>
        )}
        {mode === 'restart' && restartCapable && (
          <Button variant="primary" icon="refresh-cw" onClick={() => restart(false)} disabled={!!restarting || satsRunning}
                  title={satsRunning ? 'the room satellites are being upgraded; this waits until they are done' : undefined}>
            {restarting ? (updateUnit && !plainRunning ? 'Updating…' : 'Restarting…') : 'Restart to apply changes'}
          </Button>
        )}
        {mode === 'pull' && (
          <Button variant="primary" icon="download" onClick={onePress ? updateOnePress : pull}
                  disabled={pulling || internetOff || !!restarting || requesting || satsRunning}
                  title={internetOff ? NEEDS_INTERNET_TEXT
                    : satsRunning ? 'the room satellites are being upgraded; this waits until they are done'
                    : macStep ? 'the Linux part (pull, then the update unit’s restart), then the Mac part when a newer one is out'
                    : win ? 'the Linux part (pull, then the update unit’s restart), then the Windows part when a newer one is out'
                      : onePress ? 'pulls the latest code and restarts with it through the update unit'
                        : 'pulls the latest code onto the server; the restart that loads it comes next'}>
            {pulling ? 'Pulling…' : 'Update Domovoi'}
          </Button>
        )}
        {windowsUpdate && (
          <Button variant="primary" icon="download" onClick={updateWindowsSide} disabled={requesting || checking || pulling || !!restarting || satsRunning}
                  title={macStep
                    ? 'the Mac part: the Domovoi app on the Mac downloads the release’s signed package, checks it, and installs it behind one administrator password (and the Linux part first, when that is behind too)'
                    : 'the Windows part: the tray on the PC downloads the release’s signed Setup, checks it, and runs it behind one Windows permission prompt (and the Linux part first, when that is behind too)'}>
            {requesting ? HOST_TEXT[hostKind].asking : checking ? 'Checking…' : pulling ? 'Pulling…' : 'Update Domovoi'}
          </Button>
        )}
        {waiting && !windowsPending && (
          <Button variant="secondary" icon="refresh-cw" onClick={check} disabled={checking || internetOff || !!restarting}
                  title={internetOff ? NEEDS_INTERNET_TEXT : undefined}>
            {checking ? 'Checking…' : 'Check for updates'}
          </Button>
        )}
        {internetOff && mode !== 'restart' && mode !== 'busy' && <NeedsInternetNote compact/>}
        {mode !== 'restart' && mode !== 'busy' && mode !== 'unsigned' && mode !== 'stays' && behind != null && !(notice && status.channel === 'stable' && behind > 0) && (
          // On stable the notice below says "Domovoi X is available": not twice.
          <span className="version-check-result" style={{ fontSize: 12, color: behind > 0 ? 'var(--warn-ink)' : 'var(--ok-ink)' }}>
            {versionCheckWords(status)}
          </span>
        )}
        {mode !== 'restart' && mode !== 'busy' && behind != null && status.channel !== 'stable' && status.latest_release && !mainLine && (
          <span className="version-latest-release" style={{ fontSize: 12, color: 'var(--fg-muted)' }}>
            latest release: {status.latest_release}
          </span>
        )}
        {plainRestart && restartCapable && (
          // Its own end of the row: a restart, not a step of the update.
          <span className="version-restart" style={{ marginLeft: 'auto' }}>
            <Button variant="secondary" icon="rotate-cw" onClick={() => restart(true)} disabled={!!restarting || pulling || satsRunning}
                    title={satsRunning ? 'the room satellites are being upgraded; this waits until they are done'
                      : 'Restart the Domovoi services, so changes to domovoi/.env take effect'}>
              {plainRunning ? (runs && runs.updating ? 'Updating…' : 'Restarting…') : 'Restart Domovoi'}
            </Button>
          </span>
        )}
      </div>
      {auto && auto.why_off !== 'no_git' && (
        // (a) Check for updates by itself. Unticked and greyed whenever
        // nothing is checking (no misleading controls); the admin's saved
        // choice comes back with the internet answer Yes.
        <div className="version-auto-check" style={{ padding: '0 16px 12px', fontSize: 13 }}>
          <label style={{ display: 'inline-flex', alignItems: 'center', gap: 8,
                          cursor: admin && autoEditable ? 'pointer' : 'default',
                          color: admin && autoEditable ? 'var(--fg)' : 'var(--fg-muted)' }}>
            <input type="checkbox" checked={!auto.why_off}
                   disabled={!admin || !autoEditable || savingAuto}
                   onChange={(e) => setAutoCheck(e.target.checked)}/>
            Check for updates by itself
          </label>
          <div className="version-auto-check-line" style={{ fontSize: 12, color: 'var(--fg-muted)', marginTop: 4 }}>
            {autoCheckLine(auto, admin)}
          </div>
        </div>
      )}
      {mode !== 'busy' && (
        <SatellitesUpdate admin={admin} houseStarted={core && core.started_at} fire={fire} plan={satPlan}/>
      )}
      {notice && mode !== 'busy' && (
        // (b) A newer signed release: its words, from the stored notice too
        // (no press needed), and its highlights.
        <div className="version-notice" style={{ padding: '0 16px 12px', fontSize: 13, overflowWrap: 'anywhere' }}>
          <div className="version-notice-title" style={{ fontWeight: 600, color: 'var(--warn-ink)' }}>
            Domovoi {notice.version} is available
          </div>
          <UpdateHighlights title="Highlights" items={updateHighlights(notice.highlights)} source={notice.highlights_source}/>
          {channel === 'main' && (
            <div className="version-notice-main" style={{ fontSize: 12, color: 'var(--fg-muted)' }}>
              Updating brings this house to the newest change on main, which includes {notice.version}.
            </div>
          )}
        </div>
      )}
      {mainLine && relation !== 'behind' && (
        // (c) On main: where this code stands against the latest release.
        <div className="version-main-line" style={{ padding: '0 16px 12px', fontSize: 13, overflowWrap: 'anywhere' }}
             title="this server follows main, whose commits are not signed releases; switch to stable for signed releases">
          {relation === 'ahead' ? (
            <>
              {updates.changes_since != null && (
                <div style={{ fontWeight: 600 }}>
                  {updates.changes_since} change{updates.changes_since === 1 ? '' : 's'} since {latestVersion}
                </div>
              )}
              <div style={{ fontSize: 12, color: 'var(--fg-muted)' }}>
                You are ahead of the latest release on unsigned changes.
              </div>
              <UpdateHighlights title={`Highlights of ${latestVersion}`} items={latestHighlights} source={latest && latest.highlights_source}/>
            </>
          ) : (
            <>
              <div style={{ fontSize: 12, color: 'var(--fg-muted)' }}>This is {latestVersion}, the latest release.</div>
              <UpdateHighlights title="Highlights" items={latestHighlights} source={latest && latest.highlights_source}/>
            </>
          )}
        </div>
      )}
      {underway && (
        <div style={{ padding: '0 16px 14px' }}>
          <RestartUnderwayNote updating={!!(runs && runs.updating)} plain={!!(runs && runs.plain)}/>
        </div>
      )}
      {serverRuns && (
        <div style={{ padding: '0 16px 14px' }}>
          <RestartUnderwayNote updating={serverRuns.updating} plain={serverRuns.plain}/>
        </div>
      )}
      {plainRestart && !restartCapable && (
        <RestartByHandHint version={core} style={{ padding: '0 16px 14px' }}/>
      )}
      {mode === 'pull' && (
        <div className="mono" style={{ padding: '0 16px 14px', fontSize: 11, color: 'var(--fg-faint)' }}>
          {host
            ? `Update Domovoi pulls, then restarts with the new code, then does the ${macStep ? 'Mac' : 'Windows'} part when a newer one is out.`
            : onePress
              ? 'Update Domovoi pulls, then restarts with the new code through the update unit.'
              : 'Update Domovoi pulls the latest onto the host — this panel will then offer the restart that loads it.'}
        </div>
      )}
      <HostSideNotes host={host} kind={hostKind} channel={channel} busy={mode === 'busy' || !!restarting}
                     onRetry={admin ? () => requestWindows(false) : null} requesting={requesting}
                     onCancel={admin ? cancelWindows : null} cancelling={cancelling}/>
      <MacSideNotes mac={macStep ? null : mac}/>
      {status && status.tag_warning && mode !== 'busy' && (
        // A release tag that moved upstream (or tags that didn't arrive):
        // the labels may be off; the check and the pull work as ever.
        <div className="version-tag-warning" style={{ padding: '0 16px 12px', fontSize: 12, color: 'var(--warn-ink)' }}>
          {status.tag_warning}
        </div>
      )}
      {core && core.dev_channel_notice === true && (
        // The one-time notice for a house that followed main before
        // "stable = signed releases only" (git_version.dev_channel_migration).
        <div className="version-dev-notice" style={{ padding: '0 16px 14px', fontSize: 12, color: 'var(--warn-ink)' }}>
          {DEV_CHANNEL_NOTICE}
          {admin && (
            <>{' '}<Button variant="ghost" disabled={switching} onClick={dismissDevNotice}>Got it</Button></>
          )}
        </div>
      )}
      {stableWaiting && (
        <div className="version-stable-waiting" style={{ padding: '0 16px 14px', fontSize: 12, color: 'var(--fg-muted)' }}>
          This server was set up to follow stable, Domovoi’s releases only,
          before the first release was out, so it follows main for now.
          Domovoi {releaseOut} is out:{' '}
          {canSwitch ? 'turn development updates off above to follow signed releases from now on.'
                     : 'an admin can switch it to signed releases here.'}
          {canSwitch && (
            <>{' '}Or <Button variant="ghost" disabled={mode === 'busy' || switching}
                             onClick={keepMain}>Keep following main</Button>{' '}
              if this server is meant to get every change.</>
          )}
        </div>
      )}
      {aheadOfRelease && mode === 'check' && (
        <div className="version-ahead-of-release" style={{ padding: '0 16px 14px', fontSize: 12, color: 'var(--fg-muted)' }}>
          This server runs newer code than the latest signed release
          ({coreLabel || shortCommit(coreSha)}), so it stays as it is: wait for the next
          signed release that includes it, or turn on development updates.
          {canTurnDevOn && (
            <>{' '}<Button variant="ghost" disabled={switching || internetOff || !!restarting || pulling}
                           onClick={() => switchChannel('main')}>Turn on development updates</Button></>
          )}
        </div>
      )}
      {mode === 'stays' && (
        <div className="version-off-release" style={{ padding: '0 16px 14px', fontSize: 12, color: 'var(--warn-ink)' }}>
          This server runs code that isn’t part of the newest signed release
          ({status.upstream_version || 'on stable'}), so it stays as it is: Domovoi never moves it
          back without your say. Wait for the next signed release that includes this code, or
          turn on development updates.
          {canTurnDevOn && (
            <>{' '}<Button variant="ghost" disabled={switching || internetOff || !!restarting || pulling}
                           onClick={() => switchChannel('main')}>Turn on development updates</Button></>
          )}
        </div>
      )}
      {mode === 'unsigned' && (
        <div className="version-unsigned-update" style={{ padding: '0 16px 14px', fontSize: 12, color: 'var(--warn-ink)' }}>
          {UNSIGNED_UPDATE_MESSAGE} The newest code on the stable channel isn’t a signed
          Domovoi release, so nothing was changed. Check again later.
        </div>
      )}
      {mode === 'held' && (
        <div style={{ padding: '0 16px 14px', fontSize: 12, color: 'var(--warn-ink)' }}>
          The latest commit ({shortCommit(badSha)}) failed to apply on this server
          and was rolled back, so it isn’t offered again. The next commit
          upstream will be.
        </div>
      )}
      {mode === 'restart' && !restartCapable && (
        <RestartByHandHint version={core} style={{ padding: '0 16px 14px' }}/>
      )}
      {node}
    </Card>
  );
};

// Why the configuration card has nothing in it. Same three states the
// Models tab keeps apart (activeMessage): a 401 is not a connectivity
// problem and must not send anyone hunting for a stopped service; a 502
// from the web backend means the Domovoi server itself is down. Left
// unsaid, an unreachable server read as "this Domovoi has no settings"
// (F-012).
const configLoadMessage = (error) => {
  if (error.status === 401 || error.status === 403) {
    return 'admin login required — sign in to view and edit configuration';
  }
  if (error.status === 502) return 'domovoi unreachable — configuration unavailable';
  return `couldn't load configuration (${error.status || 'no response'}): ${apiErrorText(error)}`;
};

/* The AcoustID key (song recognition), a write-only setting: ConfigField
 * draws the row (set / not set, paste a new key, clear); this adds the
 * help and "test the key". The test asks AcoustID once — about the key
 * typed in the box, else the saved one — and only when the household's
 * internet answer lets song recognition go out: under No there is no
 * button, just a line pointing at Settings → Privacy → Internet (no dead controls).
 * #settings/advanced/acoustid-key (ACOUSTID_KEY_ROUTE) lands here:
 * `marked` lights the block up for a moment.
 *
 *   POST /api/config/acoustid-test · { key? } → { result, detail, fingerprints }
 */
const ACOUSTID_TEST_TEXT = {
  works: 'The key works.',
  refused: 'AcoustID refused this key. Is it the application key?',
};
const CONFIG_FIELD_MARKS = { 'acoustid-key': 'acoustid_api_key' };
// Restart-required names with no field of their own in this panel.
const CONFIG_RESTART_WORDS = { library_enricher_enabled: 'song recognition' };

const AcoustidKeyField = ({ f, value, onChange, internetOff, marked }) => {
  const [testing, setTesting] = React.useState(false);
  const [test, setTest] = React.useState(null);   // { tone, text, extra? }
  const typed = typeof value === 'string' ? value.trim() : '';
  const clearing = value === '';
  // A result is about the key it was asked about: a new one forgets it.
  React.useEffect(() => { setTest(null); }, [typed, f.is_set]);
  const canTest = !internetOff && !clearing && (!!typed || !!f.is_set);
  const runTest = async () => {
    if (testing) return;
    setTesting(true); setTest(null);
    try {
      const r = await apiPost('/api/config/acoustid-test', typed ? { key: typed } : {});
      const result = (r && r.result) || '';
      if (result === 'works') {
        setTest({ tone: 'ok', text: ACOUSTID_TEST_TEXT.works,
                  extra: r.fingerprints === false ? 'chromaprint' : null });
      } else if (result === 'refused') {
        setTest({ tone: 'err', text: ACOUSTID_TEST_TEXT.refused });
      } else {
        setTest({ tone: 'warn', text: `Couldn’t check the key${r && r.detail ? `: ${r.detail}` : ''}.` });
      }
    } catch (e) {
      const msg = isInternetOffError(e) ? INTERNET_OFF_MESSAGE : mutationErrorText(e, 'Test', { kept: false });
      if (msg) setTest({ tone: 'err', text: msg });
    } finally {
      setTesting(false);
    }
  };
  const toneColor = { ok: 'var(--ok)', err: 'var(--err)', warn: 'var(--warn)' };
  return (
    <div className="config-acoustid"
         style={{ borderRadius: 'var(--r-sm)', transition: 'background 240ms cubic-bezier(0.2, 0, 0, 1)',
                  background: marked ? 'var(--brand-soft)' : 'transparent' }}>
      <ConfigField f={f} value={value} onChange={onChange}/>
      <div className="config-acoustid-help" style={{ fontSize: 12, color: 'var(--fg-muted)', lineHeight: 1.5, padding: '0 0 8px' }}>
        A free <strong>application</strong> key from{' '}
        <a href="https://acoustid.org/new-application" target="_blank" rel="noopener noreferrer">
          acoustid.org/new-application
        </a>
        , not the user API key on your AcoustID profile (AcoustID refuses that one for lookups).
        Applies at once; once saved it is never shown again.
      </div>
      {internetOff ? (
        <div className="config-acoustid-off" style={{ fontSize: 12, color: 'var(--fg-muted)', padding: '0 0 10px' }}>
          Song recognition is off: this box doesn’t use the internet. Change that in{' '}
          <a href="#settings/internet">Settings → Privacy → Internet</a>.
        </div>
      ) : canTest && (
        <div className="config-acoustid-test"
             style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap', padding: '0 0 10px', fontSize: 12 }}>
          <Button onClick={runTest} disabled={testing}
                  title={typed ? 'asks AcoustID about the key you typed (not saved yet)' : 'asks AcoustID about the saved key'}>
            {testing ? 'testing…' : 'test the key'}
          </Button>
          {test && (
            <span className="config-acoustid-result" data-tone={test.tone} style={{ color: toneColor[test.tone] }}>
              {test.text}
              {test.extra === 'chromaprint' && (
                <span style={{ color: 'var(--warn-ink)' }}>
                  {' '}But this server can’t fingerprint songs yet: install{' '}
                  <a href="https://acoustid.org/chromaprint" target="_blank" rel="noopener noreferrer">
                    Chromaprint’s fpcalc
                  </a>.
                </span>
              )}
            </span>
          )}
        </div>
      )}
      {f.set_in_environment && (
        <div style={{ fontSize: 12, color: 'var(--warn-ink)', padding: '0 0 10px' }}>
          ACOUSTID_API_KEY is also set in the server’s environment, which wins at the next restart.
        </div>
      )}
    </div>
  );
};

const ConfigPanel = ({ setupAsked = false, mark = null, startFolded = false }) => {
  // What comes back depends on WHO asks (CORE-6): the advanced section
  // and the unmasked secrets only for a live admin Bearer, the common
  // section with secrets masked for the cookie a reload keeps. So this
  // read re-reads on every sign-in and sign-out (refetchOnAuth, data.js)
  // — it used to succeed under the cookie and never look again, and
  // Advanced stayed hidden after a sign-in until the tab was switched.
  const { data, loading, error, refresh } = useApiObject('/api/config/editable', { refetchOnAuth: true });
  const fields = (data && data.fields) || [];
  // The answer itself has one home, its own tab: here it is one line. Fields
  // that need the internet are greyed under "No", read off that same row.
  const internetField = fields.find((f) => f.name === 'internet_access');
  const internetOff = !!(internetField && internetField.value === 'never');
  const [edits, setEdits] = React.useState({});
  const [saving, setSaving] = React.useState(false);
  const [result, setResult] = React.useState(null);
  // Counts saves, so each one that needs a restart asks again (RestartAfterSave).
  const [saveN, setSaveN] = React.useState(0);
  const [advOpen, setAdvOpen] = React.useState(false);
  // "sign in" pressed on the withheld note: open Advanced when it lands.
  const [wantAdvanced, setWantAdvanced] = React.useState(false);
  const [retrying, setRetrying] = React.useState(false);
  const retry = async () => {
    setRetrying(true);
    try { await refresh(); } finally { setRetrying(false); }
  };
  // Inside the reload window this browser's sign-in comes back with no
  // prompt (auth.js resume); the login modal is for when it can't.
  const signIn = () => {
    try {
      if (Auth.canResume && Auth.canResume()) {
        Auth.resume().then((ok) => { if (!ok) Auth.openModal(); });
        return;
      }
      Auth.openModal();
    } catch { /* auth.js absent */ }
  };
  const signInForAdvanced = () => { setWantAdvanced(true); signIn(); };
  let signedInHere = false;
  try { signedInHere = Auth.isLoggedIn(); } catch { /* auth.js absent */ }
  // The reload window's length in words, for the note below ("an hour").
  const reloadWords = adminReloadState().windowWords;

  // `undefined` drops the edit (a write-only field's box emptied again).
  const setEdit = (name, v) => setEdits(prev => {
    const next = { ...prev };
    if (v === undefined) delete next[name]; else next[name] = v;
    return next;
  });
  // A write-only field has no value to show: null until something is typed.
  const valueOf = (f) => (f.name in edits ? edits[f.name] : (f.write_only ? null : f.value));
  const dirtyCount = Object.keys(edits).length;
  // Edited numbers that can't be saved (out of range, not a number): each
  // says why under its row, and Save waits for them (configFieldProblem).
  const badEdits = configEditProblems(fields, edits);
  // Restart-required names in words: a field's own label, else these.
  const restartWords = (name) => {
    const row = fields.find((x) => x.name === name);
    return (row && row.label) || CONFIG_RESTART_WORDS[name] || name;
  };

  // #settings/advanced/<marker>: scroll to that field and put the cursor
  // in it, once per arrival, as soon as it is on the page. A marker is a
  // CONFIG_FIELD_MARKS word or a field's own name (the settings search).
  const markField = (mark && (CONFIG_FIELD_MARKS[mark]
    || (fields.some((x) => x.name === mark) ? mark : null))) || null;
  // Settings → Advanced opens folded (startFolded): the settings show on a
  // press, or by themselves for a marker that names one of them.
  const [folded, setFolded] = React.useState(!!startFolded);
  React.useEffect(() => { if (markField) setFolded(false); }, [markField]);
  const [marked, setMarked] = React.useState(null);
  const markDone = React.useRef(null);
  React.useEffect(() => {
    if (!markField) { markDone.current = null; return; }
    if (markDone.current === markField || folded || !fields.some((x) => x.name === markField)) return;
    markDone.current = markField;
    const adv = fields.find((x) => x.name === markField);
    if (adv && adv.section === 'advanced') setAdvOpen(true);
    setMarked(markField);
    const raf = window.requestAnimationFrame || ((fn) => setTimeout(fn, 0));
    raf(() => {
      try {
        const row = document.querySelector(`[data-config-field="${markField}"]`);
        if (!row) return;
        row.scrollIntoView({ block: 'center' });
        const input = row.querySelector('input');
        if (input) input.focus({ preventScroll: true });
      } catch { /* the field is still there; only the scroll is missing */ }
    });
  }, [markField, fields, folded]);
  React.useEffect(() => {
    if (!marked) return undefined;
    const t = setTimeout(() => setMarked(null), 2400);
    return () => clearTimeout(t);
  }, [marked]);
  const common = fields.filter(f => f.section !== 'advanced');
  const advanced = fields.filter(f => f.section === 'advanced');
  // CORE-6: the core sends the advanced block only to a caller holding an
  // admin bearer. Say so where the block would be — an absent Advanced
  // section otherwise reads as "this server has no infrastructure knobs".
  const advancedWithheld = !!data && data.advanced_available === false;
  React.useEffect(() => {
    if (wantAdvanced && advanced.length > 0) { setAdvOpen(true); setWantAdvanced(false); }
  }, [wantAdvanced, advanced.length]);

  const save = async () => {
    if (dirtyCount === 0 || badEdits.length > 0) return;
    setSaving(true); setResult(null);
    try {
      let res = await apiPatch('/api/config/editable', { changes: edits });
      // A model or Ollama address on the internet: agreed to first.
      if (res && res.confirm && res.confirm.length) {
        let agreed = true;
        for (const w of res.confirm) {
          if (!await askConfirm(w.text, { title: w.title, confirmLabel: 'yes, send it there' })) agreed = false;
          if (!agreed) break;
        }
        if (agreed) {
          res = await apiPatch('/api/config/editable', {
            changes: { ...edits, model_agreement_keys: res.confirm.map((w) => w.key) },
            confirm_internet_model: true,
          });
        }
      }
      setResult(res);
      setSaveN((n) => n + 1);
      const rejected = (res && res.rejected) || {};
      setEdits(prev => {                       // keep only still-rejected edits
        const next = {};
        Object.keys(prev).forEach(k => { if (k in rejected) next[k] = prev[k]; });
        return next;
      });
      refresh();
    } catch (e) {
      // The server's own reason, and "cancelled" for a sign-in the
      // operator dismissed (a reloaded tab holds no admin sign-in, so a
      // save asks for one) — never a raw "403 Forbidden: {…}". Nothing
      // while the sign-in prompt owns the story.
      const msg = mutationErrorText(e, 'Save');
      if (msg) setResult({ error: msg });
    } finally {
      setSaving(false);
    }
  };

  const renderGroups = (list) => {
    // The media paths have their own section (media_folders.jsx), which
    // shows the folder a person can open on every kind of install.
    const paths = list.some((f) => f.group === 'Paths');
    // "Keep voice history" is edited in Settings → Privacy (1.5.0): its
    // group here says what it is and links there, no second control.
    const keepVoice = list.find((f) => f.name === 'voice_history_keep');
    // "Updates" is the About & updates card's own checkbox.
    // "Memory use" is Health's own card (1.6.0): a pointer here, no second control.
    const memoryUse = list.find((f) => f.name === 'memory_use');
    const grouped = _groupBy(list.filter((f) => f.group !== 'Internet' && f.group !== 'Paths' && f.group !== 'Updates'
                                               && f.name !== 'voice_history_keep' && f.name !== 'memory_use'));
    if (memoryUse && !grouped[memoryUse.group || 'Models']) grouped[memoryUse.group || 'Models'] = [];
    const memoryUseLine = memoryUse && (
      <div key="memory-use-pointer" className="config-memory-use-pointer" style={{ fontSize: 13, padding: '6px 0 8px' }}>
        <span style={{ fontWeight: 500 }}>{memoryUse.label}: </span>
        <span>{(memoryUse.choice_labels || {})[memoryUse.value] || memoryUse.value}</span>
        <span style={{ color: 'var(--fg-muted)' }}> · change it in </span>
        <a href="#settings/health/memory-use" className="home-link">Settings → System → Health → Memory use</a>
      </div>
    );
    if (keepVoice && !grouped[keepVoice.group || 'Privacy']) grouped[keepVoice.group || 'Privacy'] = [];
    const keepVoiceLine = keepVoice && (
      <div key="keep-voice-history-pointer" className="config-keep-voice-pointer" style={{ fontSize: 13, padding: '6px 0 8px' }}>
        <span style={{ fontWeight: 500 }}>{keepVoice.label}: </span>
        <span>{(keepVoice.choice_labels || {})[keepVoice.value] || keepVoice.value}</span>
        <span style={{ color: 'var(--fg-muted)' }}> · change it in </span>
        <a href="#settings/keep-voice-history" className="home-link">Settings → Privacy → Keep voice history</a>
      </div>
    );
    const pointer = paths && (
      <div key="media-folders-pointer" className="config-media-pointer" style={{ fontSize: 13, padding: '6px 0 12px' }}>
        <span style={{ fontWeight: 500 }}>Media folders: </span>
        <span style={{ color: 'var(--fg-muted)' }}>where music, videos and the rest are kept, in </span>
        <a href="#settings/media-folders" className="home-link">Settings → Household → Media folders</a>
      </div>
    );
    return [pointer, ...Object.keys(grouped).map(group => (
      <div key={group} style={{ marginBottom: 14 }}>
        <div style={{ fontSize: 11, textTransform: 'uppercase', letterSpacing: '0.04em',
                      color: 'var(--fg-muted)', fontWeight: 600, marginBottom: 2 }}>{group}</div>
        {keepVoice && group === (keepVoice.group || 'Privacy') && keepVoiceLine}
        {memoryUse && group === (memoryUse.group || 'Models') && memoryUseLine}
        {grouped[group].map(f => (f.name === 'acoustid_api_key'
          ? <AcoustidKeyField key={f.name} f={f} value={valueOf(f)} internetOff={internetOff}
                              marked={marked === f.name} onChange={v => setEdit(f.name, v)}/>
          : <ConfigField key={f.name} f={f} value={valueOf(f)} internetOff={internetOff}
                         onChange={v => setEdit(f.name, v)}/>))}
      </div>
    ))];
  };
  const internetLine = internetField && (
    <div className="config-internet-line" style={{ fontSize: 13, padding: '6px 0 12px' }}>
      <span style={{ fontWeight: 500 }}>Internet: </span>
      <span>{(internetField.value && (internetField.choice_labels || {})[internetField.value])
             || internetField.value || 'not answered'}</span>
      <span style={{ color: 'var(--fg-muted)' }}> · change it in </span>
      <a href="#settings/internet" className="home-link">
        Settings → Privacy → Internet
      </a>
    </div>
  );

  const rejectedCount = result && result.rejected ? Object.keys(result.rejected).length : 0;
  // `__persist__`: .env wasn't written, so nothing changed and every unsaved
  // field carries the same reason: said once, the edits kept.
  const notSaved = (result && result.rejected && result.rejected.__persist__) || null;
  // Off switches that work anyway: live now, not saved (`off_unsaved`).
  const offUnsaved = (result && result.off_unsaved) || [];
  const fieldLabel = (name) => (fields.find((f) => f.name === name) || {}).label || name;
  const refusals = Object.entries((result && result.rejected) || {})
    .filter(([k, v]) => k !== '__persist__' && !(notSaved && v === notSaved) && !offUnsaved.includes(k));

  return (
    <React.Fragment>
    <div data-settings-mark="admin"><AdminSection setupAsked={setupAsked}/></div>
    <PhoneGrantsSlot/>
    {/* The server's name on the home network: under Admin, above the
     * configuration (owner, 2026-11-12; it was in About & updates). */}
    <div data-settings-mark="network-name"><NetworkNameCard/></div>
    <div data-settings-mark="short-address"><ShortAddressCard/></div>
    <Card title="Domovoi configuration"
          sub="Live-editable settings. Some changes apply instantly; those marked “restart” need a Domovoi server restart."
          action={folded && (
            <Button icon="chevron-down" onClick={() => setFolded(false)}>show the settings</Button>
          )}>
      {folded ? (
        <div className="config-folded" style={{ padding: '4px 16px 14px', fontSize: 12, color: 'var(--fg-muted)', lineHeight: 1.5 }}>
          Most homes never need these. The everyday settings are in the other sections; search finds any of these too.
        </div>
      ) : (
      <div style={{ padding: '4px 14px 14px' }}>
        {loading && fields.length === 0
          ? <div style={{ padding: 30, textAlign: 'center', fontSize: 12, color: 'var(--fg-muted)' }}>loading settings…</div>
          : error && fields.length === 0
          ? <div style={{ padding: 30, textAlign: 'center', fontSize: 12, color: 'var(--fg-muted)' }}>
              <div>{configLoadMessage(error)}</div>
              <div style={{ marginTop: 10, display: 'flex', gap: 8, justifyContent: 'center' }}>
                {(error.status === 401 || error.status === 403) && (
                  <Button variant="primary" icon="key" onClick={signIn}>sign in</Button>
                )}
                <Button icon="refresh-cw" onClick={retry} disabled={retrying}>
                  {retrying ? 'retrying…' : 'retry'}
                </Button>
              </div>
            </div>
          : <>
              {internetLine}
              {renderGroups(common)}
              {advancedWithheld && (
                <div className="config-advanced-withheld"
                     style={{ marginTop: 8, borderTop: '1px solid var(--border)', paddingTop: 10,
                              fontSize: 12, color: 'var(--fg-muted)', lineHeight: 1.5 }}>
                  <div>
                    {signedInHere
                      ? 'The server withheld the advanced settings — database URL, ports, paths — from this tab’s sign-in. Signing in again asks for them once more.'
                      : 'Advanced settings — database URL, ports, paths — need an admin sign-in in this tab.'}
                  </div>
                  <div style={{ marginTop: 4 }}>
                    {reloadWords
                      ? `A page reload more than ${reloadWords} after your last admin change keeps you signed in for viewing, but forgets the admin sign-in that Advanced and saving changes here need — sign in again to get it back.`
                      : 'A page reload keeps you signed in for viewing, but forgets the admin sign-in that Advanced and saving changes here need — sign in again after a reload.'}
                  </div>
                  <div style={{ marginTop: 8 }}>
                    <Button variant="primary" icon="key" onClick={signInForAdvanced}>
                      {signedInHere ? 'sign in again' : 'sign in'}
                    </Button>
                  </div>
                </div>
              )}
              {advanced.length > 0 && (
                <div style={{ marginTop: 8, borderTop: '1px solid var(--border)', paddingTop: 10 }}>
                  <button onClick={() => setAdvOpen(o => !o)}
                          style={{ font: 'inherit', fontSize: 13, fontWeight: 600, background: 'transparent', border: 'none',
                                   cursor: 'pointer', color: 'var(--fg)', display: 'flex', alignItems: 'center', gap: 6, padding: 0 }}>
                    <Icon name={advOpen ? 'chevron-down' : 'chevron-right'} size={14}/>
                    Advanced
                  </button>
                  {advOpen && <>
                    <div style={{ margin: '10px 0', padding: '10px 12px', borderRadius: 'var(--r-sm)',
                                  background: 'oklch(0.8 0.16 60 / 0.12)', border: '1px solid var(--warn)',
                                  fontSize: 12, color: 'var(--fg)', lineHeight: 1.5 }}>
                      <strong>⚠ These can break the Domovoi server.</strong> Wrong values — database URL, ports,
                      paths, the STT device — can stop it from starting or reaching its services, and may need
                      you to edit <code>domovoi/.env</code> by hand to recover. Change only if you know what
                      you're doing.
                    </div>
                    {renderGroups(advanced)}
                  </>}
                </div>
              )}
            </>}

        {/* "no changes / Save" under an empty card read as a live editor
            with nothing to edit; there is no footer until fields exist. */}
        {fields.length > 0 && (
        <div style={{ marginTop: 8, borderTop: '1px solid var(--border-soft)', paddingTop: 12 }}>
          {result && result.error &&
            <div style={{ fontSize: 12, color: 'var(--err-ink)', marginBottom: 8 }}>{result.error}</div>}
          {notSaved &&
            <div role="alert" style={{ fontSize: 12, color: 'var(--err-ink)', marginBottom: 8 }}>
              {offUnsaved.length === 0 ? 'Domovoi couldn’t save the settings. Nothing changed; try again.'
                : 'Domovoi couldn’t save the settings. Only what is listed below changed.'}
              {offUnsaved.map((name) => (
                <div key={name}><strong>{fieldLabel(name)}:</strong> {result.rejected[name]}</div>
              ))}
              <details><summary>details</summary>{notSaved}</details>
            </div>}
          {refusals.length > 0 &&
            <div style={{ fontSize: 12, color: 'var(--err-ink)', marginBottom: 8 }}>
              rejected: {refusals.map(([k, v]) => `${k} (${v})`).join('; ')}
            </div>}
          {result && result.normalized && Object.keys(result.normalized).length > 0 &&
            <div style={{ fontSize: 12, color: 'var(--warn-ink)', marginBottom: 8 }}>
              adjusted: {Object.entries(result.normalized).map(([k, v]) => `${k} (${v})`).join('; ')}
            </div>}
          {result && result.restart_required && result.restart_required.length > 0 &&
            <RestartAfterSave key={saveN} words={result.restart_required.map(restartWords)}/>}
          {result && !result.error && rejectedCount === 0 && (!result.restart_required || !result.restart_required.length) &&
           result.applied && result.applied.length > 0 &&
            <div style={{ fontSize: 12, color: 'var(--ok-ink)', marginBottom: 8 }}>saved ✓</div>}
          <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
            <span className="mono" style={{ fontSize: 11, color: 'var(--fg-faint)' }}>
              {dirtyCount > 0 ? `${dirtyCount} unsaved` : 'no changes'}
            </span>
            {badEdits.length > 0 && (
              <span className="config-save-held" style={{ fontSize: 12, color: 'var(--err-ink)' }}>
                {badEdits.length === 1 ? 'one value needs fixing' : `${badEdits.length} values need fixing`}
              </span>
            )}
            <div style={{ marginLeft: 'auto' }}>
              <Button variant="primary" icon="check" onClick={save}
                      disabled={saving || dirtyCount === 0 || badEdits.length > 0}>
                {saving ? 'Saving…' : 'Save'}
              </Button>
            </div>
          </div>
        </div>
        )}
      </div>
      )}
    </Card>
    </React.Fragment>
  );
};

/* ============================================================ */
/* Internet tab                                                 */
/* ============================================================ */
/*
 * "Will this Domovoi have internet?" — the household's one answer
 * (INTERNET_ACCESS). It sets the DEFAULTS of the online extras; anything
 * set by hand wins, and "No" also closes every outbound path on the
 * server. The Windows installer asks the same question with the same
 * words; an unanswered box behaves exactly as it always has, and Home
 * shows an admin a row until someone answers.
 *
 * Data:
 *   GET   /api/config/internet  · the answer, the choices, connectivity and
 *                                 every setting that follows the answer
 *   PATCH /api/config/editable  · { changes: { internet_access } } saves the
 *                                 answer; { changes: {}, follow_internet: [name] }
 *                                 lets a hand-set setting follow it again
 */
const INTERNET_STATUS_TEXT = {
  connected: 'Connected',
  offline: 'Not connected right now',
  turned_off: 'Turned off for this box',
};
const INTERNET_ANSWER_LABEL = { always: 'Yes', sometimes: 'Sometimes', never: 'No' };
const internetOnOff = (v) => (v === true ? 'on' : v === false ? 'off' : String(v));
// Names in restart_required → words (a feature's own label, else these).
const INTERNET_RESTART_WORDS = { internet_access: 'the speech models’ download checks' };
// The search helper (SearXNG) behind web answers, as /v1/admin/internet
// reports it (domovoi/searxng_service.py status()).
const SEARCH_HELPER_TEXT = {
  unknown: 'not checked since the Domovoi server started',
  starting: 'starting (the first time it downloads a few hundred MB, which can take a few minutes)',
  stopping: 'stopping',
  running: 'running',
  stopped: 'stopped',
  failed: 'couldn’t start',
  left: 'left as it is',
};

// A feature whose unmet condition someone can fix in the dashboard: its
// "needs …" opens the place to do it (the AcoustID key field). Read at
// render time: ACOUSTID_KEY_ROUTE is components.jsx's.
const internetConditionRoute = (name) => (name === 'library_enricher_enabled' ? ACOUSTID_KEY_ROUTE : null);

const InternetFeatureRow = ({ f, following, onFollow }) => {
  const later = f.next_boot_value !== f.value;
  const values = f.answer_values || {};
  return (
    <div className="internet-feature" data-feature={f.name}
         style={{ display: 'flex', alignItems: 'center', gap: 10, padding: '9px 0', flexWrap: 'wrap',
                  borderTop: '1px solid var(--border-soft)' }}>
      <div style={{ flex: 1, minWidth: 220 }}>
        <div style={{ fontSize: 13, fontWeight: 500 }}>{f.label}</div>
        <div style={{ fontSize: 11, color: 'var(--fg-muted)' }}>
          {['always', 'sometimes', 'never'].map((a) => `${INTERNET_ANSWER_LABEL[a]}: ${internetOnOff(values[a])}`).join(' · ')}
          {f.condition && !f.condition_met && <> · {internetConditionRoute(f.name)
            ? <a href={`#${internetConditionRoute(f.name)}`} className="internet-condition-link">{f.condition}</a>
            : f.condition}</>}
        </div>
      </div>
      <span className="mono" style={{ fontSize: 12 }}>{internetOnOff(f.value)}</span>
      {later && (
        <span className="internet-feature-later" style={{ fontSize: 12, color: 'var(--warn-ink)' }}>
          → {internetOnOff(f.next_boot_value)} after a restart
        </span>
      )}
      {f.set_by === 'answer' && <Pill tone="ok">follows the answer</Pill>}
      {f.set_by === 'default' && <Pill>default</Pill>}
      {f.set_by === 'environment' && <Pill tone="warn">set in the server's environment</Pill>}
      {f.set_by === 'env_file' && (
        <>
          <span title="set by hand, or written there by an older .env template">
            <Pill tone="idle">set in domovoi/.env</Pill>
          </span>
          <Button variant="ghost" onClick={() => onFollow(f.name)} disabled={!!following}
                  title="comments out its line in domovoi/.env, so it takes the answer's default again">
            {following === f.name ? 'working…' : 'follow the answer again'}
          </Button>
        </>
      )}
    </div>
  );
};

const InternetPanel = () => {
  // What comes back is the same for the cookie and the Bearer (no secrets
  // in it), but a save needs the Bearer: re-read on every sign-in so the
  // page follows the session (refetchOnAuth, data.js).
  const { data, loading, error, refresh } = useApiObject('/api/config/internet', { refetchOnAuth: true });
  const [choice, setChoice] = React.useState(null);   // null = the saved answer
  const [saving, setSaving] = React.useState(false);
  const [following, setFollowing] = React.useState(null);
  const [result, setResult] = React.useState(null);
  const [saveN, setSaveN] = React.useState(0);
  const [retrying, setRetrying] = React.useState(false);
  const [helperBusy, setHelperBusy] = React.useState(false);
  const [helperError, setHelperError] = React.useState(null);
  const signIn = () => { try { Auth.openModal(); } catch { /* auth.js absent */ } };
  const retry = async () => {
    setRetrying(true);
    try { await refresh(); } finally { setRetrying(false); }
  };

  const answer = (data && data.answer) || '';
  const selected = choice != null ? choice : answer;
  const locked = !!(data && data.answer_locked);
  const dirty = choice != null && choice !== answer;
  const features = (data && data.features) || [];
  const labelOf = (name) => {
    const f = features.find((x) => x.name === name);
    return (f && f.label) || INTERNET_RESTART_WORDS[name] || name;
  };

  const save = async () => {
    if (!dirty || saving || locked) return;
    setSaving(true); setResult(null);
    try {
      const res = await apiPatch('/api/config/editable', { changes: { internet_access: choice } });
      setResult(res || {});
      setSaveN((n) => n + 1);
      const refused = res && res.rejected && res.rejected.internet_access;
      // Unsaved "No" is off all the same: the pages follow it now.
      if (!refused || (res.off_unsaved || []).includes('internet_access')) {
        announceInternetChange(choice);
        setChoice(null);
      }
      refresh();
    } catch (e) {
      const msg = mutationErrorText(e, 'Save');
      if (msg) setResult({ error: msg });
    } finally {
      setSaving(false);
    }
  };

  // "start it again": the core runs the search helper's start/stop for the
  // saved answer in the background; the page re-reads its state.
  const startHelper = async () => {
    if (helperBusy) return;
    setHelperBusy(true); setHelperError(null);
    try {
      await apiPost('/api/config/internet/search-helper', {});
      refresh();
      // A first start downloads the image: look again a little later.
      setTimeout(() => { refresh(); }, 5000);
    } catch (e) {
      const msg = mutationErrorText(e, 'Start the search helper', { kept: false });
      if (msg) setHelperError(msg);
    } finally {
      setHelperBusy(false);
    }
  };

  const followAgain = async (name) => {
    if (following) return;
    setFollowing(name); setResult(null);
    try {
      const res = await apiPatch('/api/config/editable', { changes: {}, follow_internet: [name] });
      setResult(res || {});
      refresh();
    } catch (e) {
      const msg = mutationErrorText(e, 'Follow the answer', { kept: false });
      if (msg) setResult({ error: msg });
    } finally {
      setFollowing(null);
    }
  };

  if (!data) {
    return (
      <Card title="Internet">
        <div style={{ padding: 30, textAlign: 'center', fontSize: 12, color: 'var(--fg-muted)' }}>
          {loading || !error ? 'loading…' : (
            <>
              <div>{configLoadMessage(error)}</div>
              <div style={{ marginTop: 10, display: 'flex', gap: 8, justifyContent: 'center' }}>
                {(error.status === 401 || error.status === 403) && (
                  <Button variant="primary" icon="key" onClick={signIn}>sign in</Button>
                )}
                <Button icon="refresh-cw" onClick={retry} disabled={retrying}>
                  {retrying ? 'retrying…' : 'retry'}
                </Button>
              </div>
            </>
          )}
        </div>
      </Card>
    );
  }

  const conn = data.connectivity || {};
  const statusText = !answer
    ? 'Not answered yet: Domovoi behaves as it always has'
    : (INTERNET_STATUS_TEXT[conn.reason] || INTERNET_STATUS_TEXT.connected);
  const statusTone = !answer ? 'warn' : conn.reason === 'connected' ? 'ok' : conn.reason === 'offline' ? 'warn' : 'idle';
  const restartNames = (result && result.restart_required && result.restart_required.length)
    ? result.restart_required : (data.restart_required || []);
  // `__persist__` repeats the reason each unsaved field already carries.
  const refusedText = result && result.rejected
    ? Object.entries(result.rejected).filter(([k]) => k !== '__persist__') : [];
  const notes = result && result.normalized ? Object.entries(result.normalized) : [];
  // The internet answer's own note already says what it is about: no label.
  const noteText = ([k, v]) => (k === 'internet_access' ? v : `${labelOf(k)}: ${v}`);
  const helper = data.search_helper || null;
  const helperWanted = answer === 'always' || answer === 'sometimes';
  const helperShown = helper && helper.managed !== false && (helperWanted || helper.state === 'failed');
  const helperCanRetry = helperWanted && !locked && helper
    && !['running', 'starting', 'stopping', 'unmanaged'].includes(helper.state);
  const ownNetPlugins = (data.network_plugins || []).filter((p) => !p.bundled);
  const warnings = data.warnings || [];

  return (
    <React.Fragment>
      <Card title="Will this Domovoi have internet?"
            sub="It sets the defaults of the online extras. Anything you set by hand wins.">
        <div style={{ padding: '10px 16px 14px' }}>
          <div className="internet-status" style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 13, marginBottom: 10 }}>
            <Pill tone={statusTone}>{statusText}</Pill>
            {answer && conn.reason !== 'turned_off' && conn.target && (
              <span className="mono" style={{ fontSize: 11, color: 'var(--fg-faint)' }}>checks {conn.target}</span>
            )}
          </div>
          {(data.choices || []).map((c) => (
            <label key={c.value} className={`internet-choice${selected === c.value ? ' on' : ''}`} data-choice={c.value}
                   style={{ display: 'flex', gap: 10, alignItems: 'flex-start', padding: '9px 0',
                            borderTop: '1px solid var(--border-soft)', cursor: locked ? 'default' : 'pointer',
                            opacity: locked && selected !== c.value ? 0.6 : 1 }}>
              <input type="radio" name="internet-answer" value={c.value} disabled={locked}
                     checked={selected === c.value} onChange={() => { if (!locked) setChoice(c.value); }}/>
              <span>
                <span style={{ fontWeight: 600, fontSize: 13 }}>{c.label}</span>
                <span style={{ display: 'block', fontSize: 12, color: 'var(--fg-muted)' }}>{c.summary}</span>
                <span style={{ display: 'block', fontSize: 12, color: 'var(--fg-muted)', marginTop: 2 }}>{c.detail}</span>
              </span>
            </label>
          ))}
          {locked && (
            <div className="internet-locked" style={{ fontSize: 12, color: 'var(--warn-ink)', marginTop: 8 }}>
              This answer is set in the server's environment (INTERNET_ACCESS), so it can't be changed
              here — change it where the Domovoi server is started, then restart it.
            </div>
          )}
          <div className="internet-privacy" style={{ fontSize: 12, color: 'var(--fg-muted)', marginTop: 10, lineHeight: 1.5 }}>
            {data.privacy_note}
          </div>
          {(selected === 'always' || selected === 'sometimes') && (
            <div className="internet-searxng-hint" style={{ fontSize: 12, color: 'var(--fg-muted)', marginTop: 6, lineHeight: 1.5 }}>
              Web answers use the search helper (SearXNG). Domovoi starts it when you save Yes or
              Sometimes (the first time it downloads a few hundred MB); on a Linux appliance an
              update also starts it.
            </div>
          )}
          {helperShown && (
            <div className="internet-search-helper" data-state={helper.state}
                 style={{ fontSize: 12, marginTop: 6, display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
              <span style={{ color: helper.state === 'failed' ? 'var(--err-ink)' : 'var(--fg-muted)' }}>
                Search helper: {SEARCH_HELPER_TEXT[helper.state] || helper.state}
                {helper.state === 'failed' && helper.detail ? ` (${helper.detail})` : ''}
              </span>
              {helperCanRetry && (
                <Button variant="ghost" icon="refresh-cw" onClick={startHelper} disabled={helperBusy}
                        title="runs the same start Domovoi does when you save Yes or Sometimes">
                  {helperBusy ? 'starting…' : (helper.state === 'unknown' ? 'check it' : 'start it again')}
                </Button>
              )}
              {helperError && <span style={{ color: 'var(--err-ink)' }}>{helperError}</span>}
            </div>
          )}
          {warnings.length > 0 && (
            <div className="internet-warnings" style={{ fontSize: 12, color: 'var(--warn-ink)', marginTop: 8, lineHeight: 1.5 }}>
              {warnings.map((w, i) => <div key={i}>{w}</div>)}
            </div>
          )}
          {ownNetPlugins.length > 0 && (
            <div className="internet-network-plugins" style={{ fontSize: 12, color: 'var(--fg-muted)', marginTop: 6, lineHeight: 1.5 }}>
              Add-ons that may reach the internet on their own, whatever you answer:{' '}
              {ownNetPlugins.map((p) => p.name).join(', ')}. Disable one on the Plugins page to keep it
              in the house.
            </div>
          )}
          {result && result.error && (
            <div style={{ fontSize: 12, color: 'var(--err-ink)', marginTop: 8 }}>{result.error}</div>
          )}
          {refusedText.length > 0 && (
            <div className="internet-rejected" style={{ fontSize: 12, color: 'var(--err-ink)', marginTop: 8 }}>
              {refusedText.map(([k, v]) => saveRefusal(result, k, `${labelOf(k)} (${v})`)).join('; ')}
            </div>
          )}
          {notes.length > 0 && (
            <div style={{ fontSize: 12, color: 'var(--warn-ink)', marginTop: 8 }}>
              {notes.map(noteText).join('; ')}
            </div>
          )}
          {restartNames.length > 0 && (
            <div className="internet-restart" style={{ marginTop: 8 }}>
              <RestartAfterSave key={saveN} words={restartNames.map(labelOf)}
                                asked={!!(result && result.restart_required && result.restart_required.length)}/>
            </div>
          )}
          <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginTop: 12 }}>
            <span className="mono" style={{ fontSize: 11, color: 'var(--fg-faint)' }}>
              {dirty ? 'unsaved' : (answer ? `saved: ${INTERNET_ANSWER_LABEL[answer] || answer}` : 'not answered')}
            </span>
            <div style={{ marginLeft: 'auto' }}>
              <Button variant="primary" icon="check" onClick={save} disabled={!dirty || saving || locked}>
                {saving ? 'Saving…' : 'Save'}
              </Button>
            </div>
          </div>
        </div>
      </Card>
      <Card title="What follows the answer"
            sub="Each of these takes its default from the answer unless you set it yourself.">
        <div style={{ padding: '4px 16px 12px' }}>
          {features.map((f) => (
            <InternetFeatureRow key={f.name} f={f} following={following} onFollow={followAgain}/>
          ))}
        </div>
      </Card>
    </React.Fragment>
  );
};

/* ============================================================ */
/* Wake Words tab                                               */
/* ============================================================ */
/*
 * Train + manage custom wake words. The lifecycle:
 *   1. Create a wake word (name + the phrase to say) — starts in `recording`.
 *   2. Record positive clips ON a satellite (each take adds to the last). The server tells the chosen Pi
 *      to suspend its wake loop and stream short clips back; each clip bumps
 *      the live count (pushed over the state bus → `wake_words.changed`).
 *   3. Once enough clips are banked, Train builds an openWakeWord .onnx on
 *      Domovoi (status `training` → `ready` / `failed`). Training is OFF by
 *      default and Linux-only — see scripts/wake_word/README.md.
 *   4. Push the ready model to a room (set_default / per-room control frame),
 *      exactly like Voices — the satellite picks it up via a sidecar override.
 *
 * Clips MUST be recorded on the SAME mic board the satellite uses at runtime:
 * the XVF3800's on-chip beamforming/AGC reshapes the signal, so a model
 * trained from HAT-recorded clips can detect poorly when pushed to an XVF
 * array (and vice versa).
 *
 * Data:
 *   GET    /api/wake-words                  · the registry (live clip-count/status)
 *   POST   /api/wake-words                  · create {name, phrase, threshold?, source_room_id?}
 *   POST   /api/wake-words/{id}/record/start· tell a room to start streaming clips {room_id}
 *   POST   /api/wake-words/{id}/record/stop · stop streaming {room_id}
 *   POST   /api/wake-words/{id}/train       · mark for training (needs enough clips)
 *   GET    /api/wake-words/{id}/clips              · per-clip quality/trim/selection (WakeClipList)
 *   GET    /api/wake-words/{id}/clips/{name}/audio · stream a clip WAV (variant=raw|trimmed) for playback (device read tier)
 *   PATCH  /api/wake-words/{id}/clips/{name}       · include/exclude one clip from training {selected}
 *   POST   /api/wake-words/{id}/clips/selection    · bulk select {selected, names?, only_verdict?}
 *   POST   /api/wake-words/{id}/clips/reanalyze    · force-recompute quality + trim
 *   DELETE /api/wake-words/{id}/clips/{name}       · drop one clip (+ its analysis artifacts)
 *   DELETE /api/wake-words/{id}/clips              · drop every clip (confirm names the count)
 *
 * Takes APPEND (2026-11): Record adds clips after the existing ones, from any
 * room, ready words included; each clip card names its room. A ready word
 * shows "N new clips since the last training" and trains again on them.
 *   POST   /api/wake-words/{id}/score              · offline max-over-clip scores (needs a ready model)
 *   PATCH  /api/wake-words/{id}                    · rename / threshold / set_default
 *   POST   /api/wake-words/{id}/push               · push the ready model to a room {room_id}
 *   GET    /api/wake-words/{id}/export             · Download: zip of the model, SHA256SUMS, MODEL_CARD.md, LICENSE-NOTICE.md (ready only)
 *   POST   /api/wake-words/import/check            · look inside such a zip (the body): card, licence notice, suggested name
 *   POST   /api/wake-words/import?name=&phrase=    · add it (the same zip as the body)
 *   DELETE /api/wake-words/{id}                    · remove (refuses the default)
 *   PATCH  /api/wake-words/{id} {phrase}           · respell how the training voices say it
 *   POST   /api/wake-words/{id}/synthetic-copy     · a synthetic-voices-only twin, queued to train
 *   GET/POST /api/wake-words/preview               · "Hear the training voices" (the trainer's own voices)
 *   GET/POST /api/wake-words/{id}/test, .../test/stop · the wake-word test: results, run it, stop it
 *   GET    /api/wake-words/preview/{job}/{clip}/audio · a preview clip
 *
 * Synthetic voices only (V047): such a word takes no recordings and has no
 * clip minimum; its kind is fixed when it is made, so a model is never
 * replaced by one of the other kind. Each row says what its model was made
 * from ("synthetic voices only" / "synthetic voices + N of your recordings").
 */

const WAKE_MIN_CLIPS = 15;   // mirrors settings.wake_word_min_clips (default)

/* A refused wake-word action as one sentence, never the raw reply. null when
 * the sign-in prompt already says it. */
const wakeErrorText = (e) => {
  if (isInternetOffError(e)) return INTERNET_OFF_MESSAGE;
  if (e && (e.deviceBlocked || e.authCancelled)) return mutationErrorText(e, 'Save', { kept: false });
  if (isAuthFailure(e)) return null;
  const d = e && e.detail && e.detail.detail;
  if (typeof d === 'string' && d) return d;
  if (Array.isArray(d)) return "Check the name and the words to say: use letters, numbers, spaces and , . ' - only.";
  if (e && e.status) return `Domovoi couldn’t do that (error ${e.status}). Try again in a moment.`;
  return 'Couldn’t reach Domovoi. Check the connection and try again.';
};

const _wakeFieldStyle = {
  font: 'inherit', fontSize: 13, padding: '7px 10px', borderRadius: 'var(--r-sm)',
  border: '1px solid var(--border)', background: 'var(--bg)', color: 'var(--fg)',
};

const _WAKE_STATUS_TONE = {
  recording: 'idle', training: 'warn', ready: 'live', failed: 'err',
};

// A room <select> fed by the satellite roster, filtered to online rooms.
const RoomSelect = ({ value, onChange, rooms }) => (
  <select value={value} onChange={(e) => onChange(e.target.value)} style={_wakeFieldStyle}>
    {rooms.length === 0 && <option value="">no rooms online</option>}
    {rooms.map((r) => <option key={r.room_id} value={r.room_id}>{r.room_id}</option>)}
  </select>
);

// Quality verdict → Pill tone / sparkline colour.
const _CLIP_TONE = { good: 'ok', fair: 'warn', poor: 'err' };
const _CLIP_COLOR = { good: 'var(--ok)', fair: 'var(--warn)', poor: 'var(--err)' };

// A compact energy sparkline built from the clip's downsampled RMS envelope —
// the "container reflects quality" visual (a clean phrase has a clear hump;
// silence/gated clips look flat or spiky).
const ClipSparkline = ({ env, color }) => (
  <div style={{ display: 'flex', alignItems: 'flex-end', gap: 1, height: 26, width: '100%' }}>
    {(env || []).map((v, i) => (
      <div key={i} style={{ flex: 1, minWidth: 1, height: `${Math.max(4, v * 100)}%`,
                            background: color, opacity: 0.45 + 0.55 * v, borderRadius: 1 }}/>
    ))}
  </div>
);

// One recorded clip: quality pill, sparkline, key metrics, offline score (once
// scored), raw/trimmed playback, an include-in-training checkbox, and delete.
const WakeClipCard = ({ c, playing, onPlay, onToggle, onDelete }) => {
  const tone = _CLIP_TONE[c.verdict] || 'idle';
  const color = _CLIP_COLOR[c.verdict] || 'var(--fg-muted)';
  const m = c.metrics || {};
  const isPlaying = (v) => playing && playing.name === c.name && playing.variant === v;
  const idx = (c.name.match(/(\d+)/) || [])[1] || c.name;
  return (
    <div style={{ border: '1px solid var(--border)', borderRadius: 'var(--r-sm)', padding: 10,
                  background: 'var(--card)', display: 'flex', flexDirection: 'column', gap: 8,
                  opacity: c.selected ? 1 : 0.5, transition: 'opacity .15s ease' }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
        <input type="checkbox" checked={c.selected} title="include in training"
               onChange={(e) => onToggle(c, e.target.checked)}/>
        <span className="mono" style={{ fontSize: 12, fontWeight: 600 }}>#{idx}</span>
        <Pill tone={tone}>{c.verdict}</Pill>
        {/* Takes append from any room: say which room recorded this one. */}
        <span className="room-chip" style={{ fontSize: 11, minWidth: 0, overflow: 'hidden',
                                             textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}
              title={c.room
                ? `recorded in ${c.room}${c.recorded_at ? ` · ${new Date(c.recorded_at).toLocaleString()}` : ''}`
                  + (c.take_started_at ? ` · take started ${new Date(c.take_started_at).toLocaleString()}` : '')
                : 'recorded before rooms were kept with clips'}>
          {c.room || 'room unknown'}
        </span>
        {typeof c.score === 'number' && (
          <span className="mono" style={{ fontSize: 11, color: c.score >= 0.5 ? 'var(--ok-ink)' : 'var(--err-ink)' }}>
            {c.score.toFixed(2)}
          </span>
        )}
        <div style={{ marginLeft: 'auto' }}>
          <IconButton name="trash-2" title="delete clip" onClick={() => onDelete(c)}/>
        </div>
      </div>
      <ClipSparkline env={c.envelope} color={color}/>
      <div className="mono" style={{ fontSize: 11, color: 'var(--fg-muted)',
                                     display: 'flex', flexWrap: 'wrap', gap: 8 }}>
        <span>SNR {m.snr_db}dB</span>
        <span>{c.raw_duration_ms}ms{c.has_trimmed ? ` → ${c.trimmed_duration_ms}` : ''}</span>
        {m.clipping_pct > 0 && <span style={{ color: 'var(--err-ink)' }}>clip {m.clipping_pct}%</span>}
        {(c.issues || []).filter((i) => i !== 'clipping').map((i) => (
          <span key={i} style={{ color: 'var(--warn-ink)' }}>{i.replace(/_/g, ' ')}</span>
        ))}
      </div>
      <div style={{ display: 'flex', gap: 6 }}>
        <Button variant={isPlaying('raw') ? 'primary' : 'secondary'}
                icon={isPlaying('raw') ? 'pause' : 'play'}
                onClick={() => onPlay(c.name, 'raw')}>raw</Button>
        <Button variant={isPlaying('trimmed') ? 'primary' : 'secondary'}
                icon={isPlaying('trimmed') ? 'pause' : 'play'}
                disabled={!c.has_trimmed} onClick={() => onPlay(c.name, 'trimmed')}>trimmed</Button>
      </div>
    </div>
  );
};

// A clip's room for filtering/sorting ('' = recorded before rooms were kept).
const _clipRoom = (c) => c.room || '';
const _clipNum = (c) => parseInt((c.name.match(/(\d+)/) || [])[1] || '0', 10);

// The per-wake-word clip grid: header curation controls (select all/none,
// deselect poor, re-analyze, score, delete all) + a room filter and sort + a
// responsive grid of clip cards. One <audio> plays at a time. Refreshes live
// on `wake_words.changed` (a new clip bumps the count) and after any local
// mutation.
const WakeClipGrid = ({ wid, wname, canScore, canDeleteAll = true, fire }) => {
  const { data, loading, refresh } = useApiObject(`/api/wake-words/${wid}/clips`,
    { eventTypes: ['wake_words.changed'] });
  const allClips = (data && data.clips) || [];
  // Takes append from any room: filter to one room, or sort by room.
  const [roomFilter, setRoomFilter] = React.useState('*');
  const [sortBy, setSortBy] = React.useState('number');
  const clipRooms = React.useMemo(
    () => Array.from(new Set(allClips.map(_clipRoom))).sort(), [allClips]);
  const clips = React.useMemo(() => {
    const shown = roomFilter === '*' ? allClips : allClips.filter((c) => _clipRoom(c) === roomFilter);
    if (sortBy !== 'room') return shown;
    return [...shown].sort((a, b) =>
      _clipRoom(a).localeCompare(_clipRoom(b)) || _clipNum(a) - _clipNum(b));
  }, [allClips, roomFilter, sortBy]);
  const selectedCount = (data && data.selected_count) || 0;
  const minClips = (data && data.min_clips) || WAKE_MIN_CLIPS;
  const [busy, setBusy] = React.useState(false);
  const [playing, setPlaying] = React.useState(null);   // { name, variant }
  const audioRef = React.useRef(null);

  React.useEffect(() => () => { if (audioRef.current) { audioRef.current.pause(); } }, []);

  const play = (name, variant) => {
    if (audioRef.current) { audioRef.current.pause(); audioRef.current = null; }
    if (playing && playing.name === name && playing.variant === variant) { setPlaying(null); return; }
    // A clip is a recording of somebody's voice, served on the device READ
    // tier; an <audio> element can't set a header, so the household token
    // rides in the query (the dashboard cookie also passes). API_BASE keeps
    // the token on the server it belongs to when another one is selected.
    const url = withDeviceToken(
      `${API_BASE}/api/wake-words/${wid}/clips/${encodeURIComponent(name)}/audio?variant=${variant}`);
    const audio = new Audio(url);
    audioRef.current = audio;
    setPlaying({ name, variant });
    const done = () => { setPlaying(null); if (audioRef.current === audio) audioRef.current = null; };
    audio.onended = done;
    audio.onerror = () => { fire('clip playback failed'); done(); };
    audio.play().catch(() => { fire('clip playback failed'); done(); });
  };

  const act = async (fn, okMsg) => {
    setBusy(true);
    try { await fn(); if (okMsg) fire(okMsg); await refresh(); }
    catch (e) { const why = wakeErrorText(e); if (why) fire(why); }
    finally { setBusy(false); }
  };
  const toggle = (c, selected) =>
    act(() => apiPatch(`/api/wake-words/${wid}/clips/${encodeURIComponent(c.name)}`, { selected }));
  const selectAll = (selected) =>
    act(() => apiPost(`/api/wake-words/${wid}/clips/selection`, { selected }),
        selected ? 'all clips selected' : 'all clips deselected');
  const deselectPoor = () =>
    act(() => apiPost(`/api/wake-words/${wid}/clips/selection`, { selected: false, only_verdict: 'poor' }),
        'poor clips deselected');
  const reanalyze = () =>
    act(() => apiPost(`/api/wake-words/${wid}/clips/reanalyze`, {}), 're-analyzed clips');
  // Deletes confirm first (F-009): a clip is a recording that can't be re-taken.
  const delConfirm = useDeleteConfirm((c) =>
    act(() => apiDelete(`/api/wake-words/${wid}/clips/${encodeURIComponent(c.name)}`), `deleted ${c.name}`));
  const del = (c) => delConfirm.request(c, {
    title: `Delete clip ${c.name}?`,
    body: <div>The recording is removed from disk and no longer counts toward training. Record another one on a room to replace it.</div>,
  });
  // The one way to start over: Record adds to what is there.
  const delAllConfirm = useDeleteConfirm((n) =>
    act(() => apiDelete(`/api/wake-words/${wid}/clips`),
        `deleted ${n} clip${n === 1 ? '' : 's'}`));
  const delAll = () => {
    const n = allClips.length;
    delAllConfirm.request(n, {
      title: `Delete all ${n} clip${n === 1 ? '' : 's'} of ${wname}? This can't be undone`,
      body: <div>Every recording of this wake word is removed from disk. A trained model stays, and so
        do the rooms using it; train again after recording new clips to replace it.</div>,
      confirmLabel: 'Delete all clips',
    });
  };
  const score = () =>
    act(async () => {
      const res = await apiPost(`/api/wake-words/${wid}/score`, {});
      const s = res && res.summary;
      if (s) fire(`scored: real recall ${Math.round((s.raw_recall || 0) * 100)}% · silence ${s.silence_score}`);
    });

  if (loading && allClips.length === 0)
    return <div style={{ padding: 12, fontSize: 12, color: 'var(--fg-muted)' }}>loading clips…</div>;
  if (allClips.length === 0)
    return <div style={{ padding: 12, fontSize: 12, color: 'var(--fg-faint)' }}>No clips recorded yet — hit Record on a room.</div>;

  return (
    <div style={{ padding: '2px 2px 8px' }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap', marginBottom: 10 }}>
        <span style={{ fontSize: 12, fontWeight: 500,
                       color: selectedCount >= minClips ? 'var(--ok-ink)' : 'var(--fg-muted)' }}>
          {selectedCount} / {minClips} selected for training
        </span>
        <span style={{ marginLeft: 'auto' }}/>
        <Button variant="ghost" onClick={() => selectAll(true)} disabled={busy}>Select all</Button>
        <Button variant="ghost" onClick={() => selectAll(false)} disabled={busy}>None</Button>
        <Button variant="ghost" onClick={deselectPoor} disabled={busy}>Deselect poor</Button>
        <Button variant="ghost" icon="refresh-cw" onClick={reanalyze} disabled={busy}>Re-analyze</Button>
        {canScore && <Button variant="secondary" icon="activity" onClick={score} disabled={busy}>Score clips</Button>}
        <Button variant="ghost" icon="trash-2" onClick={delAll} disabled={busy || !canDeleteAll}
                title={canDeleteAll ? undefined : 'not while it trains'}>Delete all clips</Button>
      </div>
      <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap', marginBottom: 10 }}>
        <span style={{ fontSize: 12, color: 'var(--fg-muted)' }}>room</span>
        <select value={roomFilter} onChange={(e) => setRoomFilter(e.target.value)}
                style={_wakeFieldStyle} aria-label="show clips from room">
          <option value="*">all rooms ({allClips.length})</option>
          {clipRooms.map((r) => (
            <option key={r || '-'} value={r}>
              {(r || 'room unknown')} ({allClips.filter((c) => _clipRoom(c) === r).length})
            </option>
          ))}
        </select>
        <span style={{ fontSize: 12, color: 'var(--fg-muted)' }}>sort</span>
        <select value={sortBy} onChange={(e) => setSortBy(e.target.value)}
                style={_wakeFieldStyle} aria-label="sort clips">
          <option value="number">by number</option>
          <option value="room">by room</option>
        </select>
      </div>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(220px, 1fr))', gap: 10 }}>
        {clips.map((c) => (
          <WakeClipCard key={c.name} c={c} playing={playing}
                        onPlay={play} onToggle={toggle} onDelete={del}/>
        ))}
      </div>
      {delConfirm.node}
      {delAllConfirm.node}
    </div>
  );
};

/* A push sets the room's Wake sensitivity (its [wake] threshold) to the
 * word's own threshold: the satellite writes it into its setting, which the
 * room's ⚙ tab shows. Two decimals, like the slider there; '' when the row
 * has no number (then the push leaves the room's setting alone). */
const wakePushSensitivity = (w) => {
  const v = Number(w && w.threshold);
  return w && w.threshold != null && isFinite(v) ? v.toFixed(2) : '';
};
const wakePushLabel = (w) => {
  const sens = wakePushSensitivity(w);
  return sens ? `Push to room (wake sensitivity ${sens})` : 'Push to room';
};

/* ---- The wake-word test (GET/POST /api/wake-words/{id}/test) ----------
 * The server decides the state and writes its words (domovoi/wake_test.py);
 * this draws them. A button shows only where it can work. */
const WakeTestFigures = ({ result }) => {
  const h = result.headline;
  const fw = result.false_wakes;
  return (
    <React.Fragment>
      <div style={{ fontSize: 13 }}>
        Woke for <strong>{h.all.woke} of {h.all.total}</strong> computer voices in a quiet room
        {' '}(women {h.women.woke} of {h.women.total}, men {h.men.woke} of {h.men.total}).
      </div>
      <div style={{ fontSize: 13 }}>
        {fw ? (
          <React.Fragment><strong>{fw.count}</strong> false wake{fw.count === 1 ? '' : 's'} in
            {' '}<strong>{fw.hours} hours</strong> of people reading aloud (at sensitivity
            {' '}{fw.sensitivity.toFixed(2)}). TV and music aren’t covered.</React.Fragment>
        ) : (result.false_wakes_missing || 'False wakes: not tested.')}
      </div>
    </React.Fragment>
  );
};

const WAKE_TEST_SENSITIVITIES = [0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9];
const _wakeCellStyle = { padding: '3px 10px 3px 0', fontSize: 12, textAlign: 'left',
                         borderBottom: '1px solid var(--border-soft)' };

/* "All test voices": one line a test clip, with the few clips that were
 * kept to listen to. Read only when opened. */
const WAKE_VOICES_STEP = 100;

const WakeTestVoices = ({ w, fire }) => {
  const { data, error } = useApiObject(`/api/wake-words/${w.id}/test?all_voices=true`,
    { quiet: true, refetchOnAuth: true, eventTypes: ['wake_words.changed'] });
  const [missedOnly, setMissedOnly] = React.useState(true);
  const [kind, setKind] = React.useState('');
  const [level, setLevel] = React.useState('');
  const [noise, setNoise] = React.useState('');
  const [shown, setShown] = React.useState(WAKE_VOICES_STEP);
  const [playing, setPlaying] = React.useState(null);
  const audioRef = React.useRef(null);
  React.useEffect(() => () => {
    if (audioRef.current) audioRef.current.pause();
    audioRef.current = null;               // a clip still loading isn't a failure
  }, []);
  const all = data && data.all_voices;
  if (!all) {
    return (
      <div style={{ fontSize: 12, color: 'var(--fg-muted)' }}>
        {error || data ? 'The test voices couldn’t be loaded.' : 'loading…'}
      </div>
    );
  }
  const kept = {};
  all.samples.forEach((s) => { kept[`${s.voice}:${s.cond}`] = s.name; });
  const rows = [];
  all.voices.forEach((v) => {
    all.conditions.forEach((c, i) => {
      if (missedOnly && v.woke[i]) return;
      if (kind && v.type !== kind) return;
      if (level && c.level !== level) return;
      if (noise && c.noise !== noise) return;
      rows.push({ key: `${v.voice}:${i}`, woke: v.woke[i], sample: kept[`${v.voice}:${i}`],
                  text: `${v.type === 'f' ? 'Woman' : 'Man'}, voice ${v.voice} · ${c.words}`
                    + `${v.echo[i] ? ' · room echo' : ''} · ${v.woke[i] ? 'woke' : 'missed'}` });
    });
  });
  // Clips that can be heard first.
  rows.sort((a, b) => (b.sample ? 1 : 0) - (a.sample ? 1 : 0));
  const play = (name) => {
    if (audioRef.current) { audioRef.current.pause(); audioRef.current = null; }
    if (playing === name) { setPlaying(null); return; }
    const a = new Audio(withDeviceToken(
      `${API_BASE}/api/wake-words/${w.id}/test/samples/${encodeURIComponent(name)}/audio`));
    audioRef.current = a;
    setPlaying(name);
    // A clip stopped or swapped for another isn't a failure.
    const done = (failed) => {
      if (audioRef.current !== a) return;
      audioRef.current = null;
      setPlaying(null);
      if (failed) fire('playback failed');
    };
    a.onended = () => done(false);
    a.onerror = () => done(true);
    a.play().catch(() => done(true));
  };
  const pick = (label, value, set, options) => (
    <select value={value} aria-label={label} style={_wakeFieldStyle}
            onChange={(e) => { set(e.target.value); setShown(WAKE_VOICES_STEP); }}>
      {options.map(([v, t]) => <option key={v} value={v}>{t}</option>)}
    </select>
  );
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', fontSize: 12 }}>
        <label style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
          <input type="checkbox" checked={missedOnly}
                 onChange={(e) => { setMissedOnly(e.target.checked); setShown(WAKE_VOICES_STEP); }}/>
          missed only
        </label>
        {pick('voices', kind, setKind,
              [['', 'all voices'], ['f', 'women’s voices'], ['m', 'men’s voices']])}
        {pick('loudness', level, setLevel,
              [['', 'any loudness'], ['normal', 'normal voice'], ['quiet', 'quiet voice']])}
        {pick('noise', noise, setNoise,
              [['', 'any background'], ['none', 'quiet room'], ['noise', 'noise'],
               ['music', 'music'], ['talk', 'TV-like talk']])}
        <span style={{ color: 'var(--fg-muted)' }}>{rows.length} shown</span>
      </div>
      {!all.samples.length && (
        <div style={{ fontSize: 12, color: 'var(--fg-muted)' }}>
          There are no clips of this test to play.
        </div>
      )}
      {!rows.length && missedOnly && !kind && !level && !noise && (
        <div style={{ fontSize: 12 }}>No test clip was missed.</div>
      )}
      {rows.slice(0, shown).map((r) => (
        <div key={r.key} data-wake-voice=""
             style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 12 }}>
          <StatusDot tone={r.woke ? 'ok' : 'warn'}/>
          <span>{r.text}</span>
          {r.sample && (
            <IconButton name={playing === r.sample ? 'square' : 'play'}
                        title={playing === r.sample ? 'stop' : `hear: ${r.text}`}
                        onClick={() => play(r.sample)}/>
          )}
        </div>
      ))}
      {rows.length > shown && (
        <div>
          <Button variant="ghost" onClick={() => setShown((n) => n + WAKE_VOICES_STEP)}>
            Show more</Button>
        </div>
      )}
    </div>
  );
};

const WakeTest = ({ w, fire, trainerState }) => {
  const [asked, setAsked] = React.useState('');
  const [open, setOpen] = React.useState(false);
  const [voicesOpen, setVoicesOpen] = React.useState(false);
  const [busy, setBusy] = React.useState(false);
  const { data, refresh } = useApiObject(
    `/api/wake-words/${w.id}/test${asked ? `?sensitivity=${asked}` : ''}`,
    // A satellite coming or going changes what can be advised (recording).
    { quiet: true, refetchOnAuth: true,
      eventTypes: ['wake_words.changed', 'satellites.presence.changed'] });
  const st = data;
  const polling = !!(st && st.poll);
  React.useEffect(() => {
    if (!polling) return undefined;
    const t = setInterval(refresh, 5000);
    return () => clearInterval(t);
  }, [polling, refresh]);
  // A new sensitivity, or training turned on, set up or off: ask again.
  React.useEffect(() => { refresh(); }, [w.threshold, trainerState, refresh]);
  if (!st || !st.shown) return null;
  const run = async (path, label) => {
    setBusy(true);
    try { await apiPost(path, {}); }
    catch (e) { reportMutationFailure(fire, label, e); }
    finally { setBusy(false); await refresh(); }
  };
  const r = st.result;
  return (
    <div data-wake-test=""
         style={{ display: 'flex', flexDirection: 'column', gap: 6, padding: '8px 10px',
                  border: '1px solid var(--border-soft)', borderRadius: 'var(--r-sm)' }}>
      {r && (
        <React.Fragment>
          {r.reported && <div style={{ fontSize: 12, fontWeight: 600 }}>{r.reported}</div>}
          <WakeTestFigures result={r}/>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 13, fontWeight: 600 }}>
            {/* Someone else's claim gets no green light. */}
            <StatusDot tone={r.reported ? 'idle' : r.verdict === 'works' ? 'ok' : 'warn'}/>
            <span>{r.verdict_text}{r.next_step ? ` ${r.next_step}` : ''}</span>
          </div>
          {r.notes.map((n) => (
            <div key={n} style={{ fontSize: 12, color: 'var(--fg-muted)' }}>{n}</div>
          ))}
        </React.Fragment>
      )}
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
        {st.message && (
          <span role="status" style={{ fontSize: 12, color: 'var(--fg-muted)' }}>{st.message}</span>
        )}
        {st.can_test && (
          <Button variant="secondary" icon="audio-lines" disabled={busy}
                  onClick={() => run(`/api/wake-words/${w.id}/test`, 'Test the word')}>
            {st.test_again ? 'Test again' : 'Test this word'}</Button>
        )}
        {st.can_stop && (
          <Button variant="secondary" icon="square" disabled={busy}
                  onClick={() => run(`/api/wake-words/${w.id}/test/stop`, 'Stop the test')}>
            Stop test</Button>
        )}
        {r && (
          <Button variant="ghost" icon={open ? 'chevron-down' : 'chevron-right'}
                  onClick={() => setOpen((o) => !o)}>{open ? 'Hide details' : 'Show details'}</Button>
        )}
      </div>
      {r && open && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 8, overflowX: 'auto' }}>
          <table style={{ borderCollapse: 'collapse' }}>
            <thead>
              <tr>
                <th style={_wakeCellStyle}>Test clips that woke it</th>
                <th style={_wakeCellStyle}>Women</th>
                <th style={_wakeCellStyle}>Men</th>
                <th style={_wakeCellStyle}>All</th>
              </tr>
            </thead>
            <tbody>
              {r.rows.map((row) => (
                <tr key={row.key}>
                  <td style={_wakeCellStyle}>{row.label}</td>
                  {[row.women, row.men, row.all].map((c, i) => (
                    <td key={i} style={_wakeCellStyle}>{c.woke} of {c.total}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
          {r.sound_alikes.total > 0 && (
            <div style={{ fontSize: 12 }}>
              Sound-alike words: woke on {r.sound_alikes.woke} of {r.sound_alikes.total}.
              Training teaches words to ignore phrases like these.
            </div>
          )}
          <label style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', fontSize: 12 }}>
            At another wake sensitivity
            <select value={asked} onChange={(e) => setAsked(e.target.value)} style={_wakeFieldStyle}>
              <option value="">choose…</option>
              {/* Today's is the figures above already. */}
              {WAKE_TEST_SENSITIVITIES.filter((v) => Math.abs(v - r.sensitivity) > 0.004).map((v) => (
                <option key={v} value={v.toFixed(2)}>{v.toFixed(2)}</option>
              ))}
            </select>
            <span style={{ color: 'var(--fg-muted)' }}>(changes nothing)</span>
          </label>
          {asked && r.at && (
            <div style={{ fontSize: 12 }}>
              <div>At {r.at.sensitivity.toFixed(2)} it would be:</div>
              <WakeTestFigures result={r.at}/>
            </div>
          )}
          <div>
            <Button variant="ghost" icon={voicesOpen ? 'chevron-down' : 'chevron-right'}
                    onClick={() => setVoicesOpen((o) => !o)}>All test voices</Button>
          </div>
          {voicesOpen && <WakeTestVoices w={w} fire={fire}/>}
        </div>
      )}
    </div>
  );
};

const WakeRow = ({ w, rooms, minClips = WAKE_MIN_CLIPS, fire, onRecordStart, onRecordStop, onTrain,
                   onRename, onThreshold, onSetDefault, onPush, onDelete, internetOff = false,
                   trainerOn = true, trainable = true, onTrainStop, preview, onPhrase, onSyntheticCopy,
                   syntheticCopy = null, onDownload, trainerState = '' }) => {
  const [editing, setEditing] = React.useState(false);
  const [name, setName] = React.useState(w.name);
  // "How the voices say it": the phrase the trainer's synthetic voices
  // speak, respelled here (the slug the rooms know the word by stays).
  const [sayEditing, setSayEditing] = React.useState(false);
  const [said, setSaid] = React.useState(w.phrase);
  React.useEffect(() => { if (!sayEditing) setSaid(w.phrase); }, [w.phrase, sayEditing]);
  const synthetic = !!w.synthetic_only;
  const [room, setRoom] = React.useState('');
  const [thr, setThr] = React.useState(w.threshold);
  const [showClips, setShowClips] = React.useState(false);
  const [downloading, setDownloading] = React.useState(false);

  // Live-recording UX. `recActive` flips the moment the operator clicks Record
  // (so the banner shows before the first clip lands) and clears on Stop or when
  // the row leaves `recording`. `capLive` is driven purely by clip_count bumps
  // arriving on the `wake_words.changed` channel, so an in-progress take is still
  // surfaced after a page reload or from another browser; it lapses a few seconds
  // after clips stop arriving. `bumped` briefly flashes the counter on each clip.
  const [recActive, setRecActive] = React.useState(false);
  const [capLive, setCapLive] = React.useState(false);
  const [bumped, setBumped] = React.useState(false);
  const prevCount = React.useRef(w.clip_count);
  const flashTimer = React.useRef(null);
  const capTimer = React.useRef(null);

  // Keep the local threshold input in sync if the row refreshes underneath us.
  React.useEffect(() => { setThr(w.threshold); }, [w.threshold]);

  // A new clip landed: flash the counter and refresh the "capturing" heartbeat.
  React.useEffect(() => {
    if (w.clip_count > prevCount.current) {
      setBumped(true);
      clearTimeout(flashTimer.current);
      flashTimer.current = setTimeout(() => setBumped(false), 900);
      setCapLive(true);
      clearTimeout(capTimer.current);
      capTimer.current = setTimeout(() => setCapLive(false), 6000);
    }
    prevCount.current = w.clip_count;
  }, [w.clip_count]);
  React.useEffect(() => () => {
    clearTimeout(flashTimer.current); clearTimeout(capTimer.current);
  }, []);
  // Takes append, on a trained (`ready`) word too; only training ends one
  // (the server refuses to start one then), so drop the active indicators.
  React.useEffect(() => {
    if (w.status === 'training') { setRecActive(false); setCapLive(false); }
  }, [w.status]);

  const saveName = () => {
    const t = name.trim();
    if (!t || t === w.name) { setEditing(false); setName(w.name); return; }
    onRename(w, t);
    setEditing(false);
  };

  const commitThreshold = () => {
    const v = parseFloat(thr);
    if (!isFinite(v) || v === w.threshold) { setThr(w.threshold); return; }
    onThreshold(w, v);
  };

  const tone = _WAKE_STATUS_TONE[w.status] || 'idle';
  // The chosen room defaults to the first online one if none picked yet,
  // and again when the chosen one drops out of the list (a satellite
  // restarting after a push): the menu then shows the first room, so
  // Record, Push and Stop must act on that one, not the hidden old pick.
  const roomFor = (room && rooms.some((r) => r.room_id === room) ? room : '')
    || (rooms[0] && rooms[0].room_id) || '';
  const haveRooms = rooms.length > 0;
  // What the chosen room's device declared (S0): a Pi takes both.
  const chosen = rooms.find((r) => r.room_id === roomFor);
  const canRecordHere = satCan(chosen, 'wake_clips');
  const canPushHere = satCan(chosen, 'wake_models');
  // Every take adds clips. A failed word trains again on the clips it has; a
  // ready one trains again on all its selected clips, new ones included,
  // keeping its current model in use until the new one lands.
  // A synthetic-voices-only word uses no clips, so it has no minimum.
  const canTrain = w.status !== 'training' && (synthetic || w.clip_count >= minClips);
  const retrain = w.status === 'ready';
  const madeFrom = wakeModelMadeFrom(w);
  const saveSaid = () => {
    const t = said.trim();
    if (!t || t === w.phrase) { setSayEditing(false); setSaid(w.phrase); return; }
    onPhrase(w, t);
    setSayEditing(false);
  };
  const canPush = w.status === 'ready';
  const capturing = (recActive || capLive) && w.status !== 'training';
  const startRec = () => { setRecActive(true); onRecordStart(w, roomFor); };
  const stopRec = () => { setRecActive(false); setCapLive(false); onRecordStop(w, roomFor); };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 8, padding: '10px 14px',
                  borderBottom: '1px solid var(--border-soft)' }}>
      {/* Top line — name, phrase, status, clip count, threshold */}
      <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
        {editing ? (
          <input value={name} onChange={(e) => setName(e.target.value)} autoFocus
                 onKeyDown={(e) => e.key === 'Enter' && saveName()}
                 style={{ ..._wakeFieldStyle, width: 180 }}/>
        ) : (
          <div style={{ fontSize: 14, fontWeight: 500 }}>{w.name}</div>
        )}
        <span style={{ fontSize: 12, color: 'var(--fg-muted)' }}>“{w.phrase}”</span>
        {!sayEditing && !w.imported && (
          <IconButton name="audio-lines" title="how the voices say it: respell, listen"
                      disabled={w.status === 'training'}
                      onClick={() => setSayEditing(true)}/>
        )}
        <Pill tone={tone} live={capturing}>{w.status}</Pill>
        {w.imported ? null : synthetic ? (
          <span style={{ fontSize: 12, color: 'var(--fg-muted)' }}>synthetic voices only</span>
        ) : (
          <span style={{ fontSize: 13, fontWeight: bumped ? 700 : 600,
                         color: bumped ? 'var(--brand-ink)'
                                       : (w.clip_count >= minClips ? 'var(--ok-ink)' : 'var(--fg-muted)'),
                         transition: 'color .25s ease' }}>
            {w.clip_count} / {minClips} clips
          </span>
        )}
        {w.is_default && <Pill tone="live">default</Pill>}
        <div style={{ marginLeft: 'auto', display: 'flex', alignItems: 'center', gap: 6 }}>
          <span style={{ fontSize: 12, color: 'var(--fg-muted)' }}
                title="the Wake sensitivity a room gets when this word is pushed to it">wake sensitivity</span>
          <input type="number" step="0.05" min="0" max="1" value={thr} aria-label="wake sensitivity"
                 onChange={(e) => setThr(e.target.value)} onBlur={commitThreshold}
                 onKeyDown={(e) => e.key === 'Enter' && e.target.blur()}
                 style={{ ..._wakeFieldStyle, width: 72 }}/>
          {editing
            ? <Button variant="primary" onClick={saveName}>Save</Button>
            : <IconButton name="pencil" title="rename" onClick={() => setEditing(true)}/>}
          {!w.is_default && <IconButton name="trash-2" title="delete" onClick={() => onDelete(w)}/>}
        </div>
      </div>

      {/* A failed Train again leaves a ready word ready (its model is still
          in use) with the reason. */}
      {(w.status === 'failed' || w.status === 'ready') && w.error && (
        <div style={{ fontSize: 12, color: 'var(--err-ink)' }}>{w.error}</div>
      )}

      {/* What the model in use was made from: which models hold the
          household's voices matters before one is ever shared. */}
      {madeFrom && (
        <div style={{ fontSize: 12, color: 'var(--fg-muted)' }}>{madeFrom}</div>
      )}

      {(w.status === 'ready' || w.status === 'training')
        && <WakeTest w={w} fire={fire} trainerState={trainerState}/>}

      {sayEditing && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 6, padding: '8px 10px',
                      border: '1px solid var(--border-soft)', borderRadius: 'var(--r-sm)' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
            <span style={{ fontSize: 12, color: 'var(--fg-muted)' }}>how the voices say it</span>
            <input value={said} onChange={(e) => setSaid(e.target.value)} autoFocus
                   aria-label="how the voices say it"
                   onKeyDown={(e) => { if (e.key === 'Enter') saveSaid();
                                       if (e.key === 'Escape') { setSayEditing(false); setSaid(w.phrase); } }}
                   style={{ ..._wakeFieldStyle, flex: 1, minWidth: 200 }}/>
            <Button variant="primary" onClick={saveSaid}>Save</Button>
            <Button variant="ghost" onClick={() => { setSayEditing(false); setSaid(w.phrase); }}>Cancel</Button>
          </div>
          <TrainingVoices phrase={said} preview={preview} fire={fire}/>
          <div style={{ fontSize: 11, color: 'var(--fg-muted)' }}>
            The trainer’s voices say this spelling; the word keeps its name in the rooms.
            {retrain ? ' Train again to use a new spelling.' : ''}
          </div>
        </div>
      )}

      {retrain && w.new_clips > 0 && (
        <div style={{ fontSize: 12, color: 'var(--fg-muted)' }}>
          {w.new_clips} new clip{w.new_clips === 1 ? '' : 's'} since the last training: Train again to use them
        </div>
      )}

      {/* Live recording banner — prominent while a take is capturing so a long
          manual session (runs until Stop) is easy to monitor at a glance. */}
      {capturing && (
        <div style={{ display: 'flex', alignItems: 'center', gap: 12, padding: '8px 12px',
                      borderRadius: 8, border: '1px solid var(--err)',
                      background: 'oklch(0.62 0.21 25 / 0.10)' }}>
          <Pill tone="err" live>Recording</Pill>
          <span style={{ fontSize: 15, fontWeight: 700,
                         color: bumped ? 'var(--brand-ink)' : 'var(--fg)',
                         transition: 'color .25s ease' }}>
            {w.clip_count} clip{w.clip_count === 1 ? '' : 's'} so far
          </span>
          <span style={{ fontSize: 12, color: 'var(--fg-muted)' }}>
            {w.clip_count >= minClips
              ? 'enough to train — keep going or click Stop'
              : `${minClips - w.clip_count} more to reach the train minimum`}
          </span>
          <Button variant="secondary" icon="square" style={{ marginLeft: 'auto' }}
                  onClick={stopRec}>Stop recording</Button>
        </div>
      )}

      {/* Action line — record on a room, train, push, set default */}
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
        <RoomSelect value={roomFor} onChange={setRoom} rooms={rooms}/>
        {/* A synthetic-voices-only word takes no recordings. */}
        {!synthetic && !w.imported && (
          <React.Fragment>
            <Button variant="secondary" icon="mic"
                    disabled={!haveRooms || w.status === 'training' || capturing || !canRecordHere}
                    title={!canRecordHere ? "this room's device doesn't record wake-word clips"
                      : w.status === 'training' ? 'not while it trains'
                      : 'adds clips to the ones already recorded'}
                    onClick={startRec}>Record</Button>
            <Button variant="ghost" icon="square" disabled={!haveRooms}
                    onClick={stopRec}>Stop</Button>
          </React.Fragment>
        )}
        {/* Training downloads its data the first time: greyed under "No".
            Until training is turned on (the card above) a Train would only
            queue the word, so the button says why it waits. */}
        {/* A server that can't train at all (an ARM one: the trainer card
            above says why) gets no Train button, not one that waits for a
            training that can never be turned on. */}
        {trainable && !w.imported && (
        <Button variant="primary" icon="cpu" disabled={!canTrain || internetOff || !trainerOn || capturing}
                title={internetOff ? NEEDS_INTERNET_TEXT
                  : !trainerOn ? 'turn on wake-word training first (above)'
                  : capturing ? 'stop recording first'
                  : synthetic ? 'train on the synthetic voices only; none of your recordings'
                  : retrain ? 'train on all selected clips; the current model stays in use until then' : undefined}
                onClick={() => onTrain(w)}>{retrain ? 'Train again' : 'Train'}</Button>
        )}
        {/* A model without anybody's voice, beside this one: its own word
            and model file, so neither replaces the other. Not on a server
            that can't train at all. */}
        {trainable && !w.imported && !synthetic && !syntheticCopy && onSyntheticCopy && (
          <Button variant="ghost" icon="audio-lines"
                  disabled={internetOff || !trainerOn || capturing}
                  title={!trainerOn ? 'turn on wake-word training first (above)'
                    : 'a second wake word with this phrase, trained on synthetic voices only; '
                      + 'this one and its model stay as they are'}
                  onClick={() => onSyntheticCopy(w)}>Train on synthetic voices only</Button>
        )}
        {!synthetic && syntheticCopy && (
          <span style={{ fontSize: 11, color: 'var(--fg-muted)' }}>
            synthetic-voices copy: {syntheticCopy.name}</span>
        )}
        {internetOff && <NeedsInternetNote compact/>}
        {w.status === 'training' && onTrainStop && (
          <Button variant="secondary" icon="square" onClick={() => onTrainStop(w)}
                  title="stop this training; the word keeps its clips and isn't queued again">
            Stop training</Button>
        )}
        {trainable && !w.imported && !internetOff && !trainerOn && canTrain && (
          <span style={{ fontSize: 11, color: 'var(--fg-muted)' }}>turn on training above first</span>
        )}
        {/* The push sets the room's Wake sensitivity to this word's value
            (the satellite writes it into its own setting), so the button
            says which number the room will get (2026-11-11). */}
        <Button variant="secondary" icon="upload" disabled={!haveRooms || !canPush || !canPushHere}
                title={!canPushHere ? "this room's device doesn't take wake-word models"
                  : wakePushSensitivity(w) ? `the room's Wake sensitivity becomes ${wakePushSensitivity(w)}`
                  : undefined}
                onClick={() => onPush(w, roomFor)}>{wakePushLabel(w)}</Button>
        {canPush && !w.is_default &&
          <Button variant="ghost" onClick={() => onSetDefault(w)}
                  title="the word new rooms wake on; rooms you already have keep theirs">
            make default</Button>}
        {/* Download: the trained model packed to share (a ready word only). */}
        {canPush && onDownload && (
          <React.Fragment>
            <Button variant="secondary" icon="download" disabled={downloading}
                    title="the model and a model card, ready to share"
                    onClick={async () => {
                      setDownloading(true);
                      try { await onDownload(w); } finally { setDownloading(false); }
                    }}>{downloading ? 'Downloading…' : 'Download'}</Button>
            <span style={{ fontSize: 11, color: 'var(--fg-muted)' }}>
              the model and a model card, ready to share</span>
          </React.Fragment>
        )}
        {!synthetic && !w.imported && (
          <Button variant="ghost" icon={showClips ? 'chevron-down' : 'chevron-right'}
                  onClick={() => setShowClips((s) => !s)}>
            {showClips ? 'hide clips' : `clips (${w.clip_count})`}
          </Button>
        )}
      </div>

      {/* Expandable per-clip review: quality, auto-trim, playback, curation */}
      {showClips && !synthetic && (
        <div style={{ borderTop: '1px dashed var(--border-soft)', marginTop: 2 }}>
          <WakeClipGrid wid={w.id} wname={w.name} canScore={w.status === 'ready'}
                        canDeleteAll={w.status !== 'training'} fire={fire}/>
        </div>
      )}
    </div>
  );
};

/* ---- "Hear the training voices" (GET/POST /api/wake-words/preview) ----
 * The phrase spoken by the SAME synthetic voices the trainer makes its
 * examples with (the trainer image's own generator, run by the core in the
 * trainer's container: domovoi/wake_preview.py). Never Domovoi's own voice:
 * when training is off there are no training voices, so the control is
 * replaced by the sentence saying what it needs. One preview at a time for
 * the whole server; each control plays only the job it started. */

const useWakePreview = () => {
  const { data, refresh } = useApiObject('/api/wake-words/preview', { quiet: true, refetchOnAuth: true });
  const running = !!(data && data.state === 'running');
  React.useEffect(() => {
    if (!running) return undefined;
    const t = setInterval(refresh, 1500);
    return () => clearInterval(t);
  }, [running, refresh]);
  const start = async (phrase) => {
    const st = await apiPost('/api/wake-words/preview', { phrase });
    await refresh();
    return st && st.job;
  };
  return { status: data, start, refresh };
};

const TrainingVoices = ({ phrase, preview, fire }) => {
  const st = preview.status;
  const [job, setJob] = React.useState(null);
  const [busy, setBusy] = React.useState(false);
  const [playing, setPlaying] = React.useState(null);
  const audioRef = React.useRef(null);
  React.useEffect(() => () => { if (audioRef.current) audioRef.current.pause(); }, []);
  if (!st) return null;
  if (!st.available) {
    return <span style={{ fontSize: 12, color: 'var(--fg-muted)' }}>{st.unavailable_reason}</span>;
  }
  const said = (phrase || '').trim();
  // Only the job this control started, and only while the box still says
  // what those clips say: a clip of an older spelling would mislead.
  const mine = job && st.job === job && st.phrase === said;
  const running = st.state === 'running';
  const play = (name) => {
    if (audioRef.current) { audioRef.current.pause(); audioRef.current = null; }
    if (playing === name) { setPlaying(null); return; }
    const a = new Audio(withDeviceToken(
      `${API_BASE}/api/wake-words/preview/${st.job}/${encodeURIComponent(name)}/audio`));
    audioRef.current = a;
    setPlaying(name);
    const done = () => { setPlaying(null); if (audioRef.current === a) audioRef.current = null; };
    a.onended = done;
    a.onerror = () => { fire('playback failed'); done(); };
    a.play().catch(() => { fire('playback failed'); done(); });
  };
  const hear = async () => {
    if (!said) return;
    setBusy(true);
    try { setJob(await preview.start(said)); }
    catch (e) { reportMutationFailure(fire, 'Make the samples', e); }
    finally { setBusy(false); }
  };
  return (
    <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
      <Button variant="secondary" icon="volume-2" disabled={!said || busy || running}
              title={running && !mine ? 'the training voices are saying another phrase; one at a time'
                : 'how the voices the trainer learns from say this spelling'}
              onClick={hear}>Hear the training voices</Button>
      {mine && running && (
        <span style={{ fontSize: 12, color: 'var(--fg-muted)' }} role="status">
          getting the voices ready… {st.elapsed_sec || 0} s
          {st.last_line ? ` · ${st.last_line}` : ''}
        </span>
      )}
      {mine && st.state === 'failed' && (
        <span style={{ fontSize: 12, color: 'var(--err-ink)' }}>{st.error}</span>
      )}
      {mine && st.state === 'done' && (
        <React.Fragment>
          {(st.clips || []).map((c, i) => (
            <Button key={c} variant="ghost" icon={playing === c ? 'square' : 'play'}
                    title={st.spoken_as ? `spoken as ${st.spoken_as}` : undefined}
                    onClick={() => play(c)}>voice {i + 1}</Button>
          ))}
          <span style={{ fontSize: 11, color: 'var(--fg-muted)' }}>
            not how you say it? Spell it the way it sounds and listen again
          </span>
        </React.Fragment>
      )}
    </div>
  );
};

const AddWakeWord = ({ onAdd, preview, fire, trainable = true }) => {
  const [name, setName] = React.useState('');
  const [phrase, setPhrase] = React.useState('');
  const [synthetic, setSynthetic] = React.useState(false);
  const [problem, setProblem] = React.useState('');
  const [busy, setBusy] = React.useState(false);
  const submit = async (e) => {
    e?.preventDefault?.();
    const n = name.trim(); const p = phrase.trim();
    if (!n || !p || busy) return;
    setBusy(true); setProblem('');
    // null: created. Otherwise why not, and what was typed stays.
    const why = await onAdd(n, p, synthetic);
    setBusy(false);
    if (why !== null) { setProblem(why); return; }
    setName((v) => (v.trim() === n ? '' : v));
    setPhrase((v) => (v.trim() === p ? '' : v));
    setSynthetic(false);
  };
  return (
    <form onSubmit={submit}
          style={{ display: 'flex', flexDirection: 'column', gap: 8, padding: '10px 14px' }}>
      <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
        <input value={name} onChange={(e) => { setName(e.target.value); setProblem(''); }}
               placeholder="Name (e.g. Hey Domovoi)"
               style={{ ..._wakeFieldStyle, width: 200 }}/>
        <input value={phrase} onChange={(e) => { setPhrase(e.target.value); setProblem(''); }}
               placeholder="Spoken phrase (e.g. hey domovoi)" aria-label="spoken phrase"
               style={{ ..._wakeFieldStyle, flex: 1, minWidth: 220 }}/>
        <Button variant="primary" icon="plus" type="submit" disabled={busy}>Create</Button>
      </div>
      <div style={{ fontSize: 12, color: 'var(--fg-muted)' }}>
        Name it as it’s normally written. The spoken phrase can be spelled out so the voices say it right.
      </div>
      {problem && <div role="alert" style={{ fontSize: 13, color: 'var(--err-ink)' }}>{problem}</div>}
      <div style={{ display: 'flex', gap: 12, alignItems: 'center', flexWrap: 'wrap' }}>
        {/* A synthetic-only word is never recorded, only trained: not on a
            server that can't train (an ARM one, a Mac). */}
        {trainable && (
        <label style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 13 }}>
          <input type="checkbox" checked={synthetic} onChange={(e) => setSynthetic(e.target.checked)}/>
          Synthetic voices only
          <span style={{ fontSize: 12, color: 'var(--fg-muted)' }}>(no recordings: nobody’s voice is in the model)</span>
        </label>
        )}
        <TrainingVoices phrase={phrase} preview={preview} fire={fire}/>
      </div>
    </form>
  );
};

/* ---- "Add a wake word from a file" ----------------------------------
 * The other end of Download: a zip from this house or someone else's. The
 * server reads it first (nothing is added), this shows the model card and
 * licence notice it carries as plain text, and only "Add" stores it. */
const WAKE_ZIP_MAX_BYTES = 6 * 1024 * 1024;   // domovoi/wake_import.py
const WAKE_ZIP_TOO_BIG = 'That file is too big to be a wake word.';

const wakeImportError = (e) => (e && e.status === 413 ? WAKE_ZIP_TOO_BIG : apiErrorText(e, 0));

const _wakeDocStyle = {
  whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', maxHeight: 180, overflow: 'auto', margin: 0,
  padding: '8px 10px', fontSize: 12, border: '1px solid var(--border-soft)',
  borderRadius: 'var(--r-sm)',
};

const AddWakeWordFromFile = ({ onAdded }) => {
  // The looked-at file and what was found in it travel together, so "Add"
  // can never send a different file from the one whose card is shown.
  const [found, setFound] = React.useState(null);   // {file, info}
  const [name, setName] = React.useState('');
  const [phrase, setPhrase] = React.useState('');
  const [thr, setThr] = React.useState(0.7);
  const [problem, setProblem] = React.useState('');
  const [busy, setBusy] = React.useState('');
  const latest = React.useRef(0);
  const picker = React.useRef(null);

  const reset = () => {
    latest.current += 1;
    setFound(null); setProblem(''); setBusy('');
    if (picker.current) picker.current.value = '';
  };
  const pick = async (file) => {
    const mine = latest.current += 1;
    setFound(null); setProblem('');
    if (!file) { setBusy(''); return; }
    if (file.size > WAKE_ZIP_MAX_BYTES) { setBusy(''); setProblem(WAKE_ZIP_TOO_BIG); return; }
    setBusy('checking');
    try {
      const r = await apiFetchRaw('/api/wake-words/import/check', { method: 'POST', body: file });
      const info = await r.json();
      if (mine !== latest.current) return;   // another file was picked meanwhile
      setFound({ file, info });
      setName(info.name); setPhrase(info.phrase); setThr(info.threshold);
      setProblem(info.name_problem || '');
    } catch (e) {
      if (mine !== latest.current) return;
      if (!isAuthFailure(e)) setProblem(wakeImportError(e));
      if (picker.current) picker.current.value = '';   // the same file can be picked again
    }
    setBusy('');
  };
  const add = async (e) => {
    e?.preventDefault?.();
    const n = name.trim(); const p = phrase.trim();
    const t = Number(thr);
    if (!found || !n || !p || !(t >= 0.3 && t <= 0.95)) return;
    setBusy('adding'); setProblem('');
    try {
      const q = `name=${encodeURIComponent(n)}&phrase=${encodeURIComponent(p)}&threshold=${encodeURIComponent(t)}`;
      await apiFetchRaw(`/api/wake-words/import?${q}`, { method: 'POST', body: found.file });
      reset();
      onAdded(n);
      return;
    } catch (err) {
      if (!isAuthFailure(err)) setProblem(wakeImportError(err));
    }
    setBusy('');
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 10, padding: '10px 14px' }}>
      <input ref={picker} type="file" accept=".zip,application/zip,application/x-zip-compressed,application/x-zip,application/octet-stream"
             aria-label="wake word file" disabled={busy === 'adding'}
             onChange={(e) => pick(e.target.files && e.target.files[0])}/>
      {busy === 'checking' && <div style={{ fontSize: 12, color: 'var(--fg-muted)' }}>Checking the file…</div>}
      {problem && <div role="alert" style={{ fontSize: 13, color: 'var(--err-ink)' }}>{problem}</div>}
      {found && (
        <form onSubmit={add} style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
          <div style={{ fontSize: 12, color: 'var(--fg-muted)' }}>
            Only add files from people you trust. Domovoi checked that this is a plain wake word
            model; it can’t check what really wakes it, how often it wakes by mistake, or that
            what’s written below is true.
          </div>
          <div style={{ fontSize: 12, fontWeight: 600 }}>About this model</div>
          <pre data-wake-card="" style={_wakeDocStyle}>{found.info.card}</pre>
          {found.info.test_problem && (
            <div role="status" style={{ fontSize: 12, color: 'var(--warn-ink)' }}>
              {found.info.test_problem}
            </div>
          )}
          <div style={{ fontSize: 12, fontWeight: 600 }}>Licence notice</div>
          <pre data-wake-notice="" style={_wakeDocStyle}>{found.info.notice}</pre>
          <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
            <label style={{ fontSize: 12 }}>Name{' '}
              <input value={name} onChange={(e) => { setName(e.target.value); setProblem(''); }}
                     maxLength={80} style={{ ..._wakeFieldStyle, width: 200 }}/></label>
            <label style={{ fontSize: 12 }}>What people say{' '}
              <input value={phrase} onChange={(e) => setPhrase(e.target.value)} maxLength={120}
                     style={{ ..._wakeFieldStyle, width: 200 }}/></label>
            <label style={{ fontSize: 12 }}
                   title="0.3 to 0.95: lower wakes more easily, and more often by mistake">
              Wake sensitivity{' '}
              <input type="number" step="0.05" min="0.3" max="0.95" value={thr}
                     onChange={(e) => setThr(e.target.value)}
                     style={{ ..._wakeFieldStyle, width: 72 }}/></label>
            <Button variant="primary" icon="plus" type="submit"
                    disabled={!!busy || !name.trim() || !phrase.trim()
                              || !(Number(thr) >= 0.3 && Number(thr) <= 0.95)}>
              {busy === 'adding' ? 'Adding…' : 'Add wake word'}</Button>
            <Button variant="ghost" type="button" onClick={reset} disabled={busy === 'adding'}>Cancel</Button>
          </div>
        </form>
      )}
    </div>
  );
};

// What the word's current model was trained on (shown next to the model).
const wakeModelMadeFrom = (w) => {
  if (!w.model_ref) return null;
  if (w.imported) return 'added from a file';
  if (w.trained_clips === 0) return 'model: synthetic voices only';
  if (w.trained_clips > 0) {
    return `model: synthetic voices + ${w.trained_clips} of your recording${w.trained_clips === 1 ? '' : 's'}`;
  }
  return 'model trained before Domovoi kept count: it may include your recordings';
};

/* ---- Turning training on (GET/POST /api/wake-words/trainer) ----------
 * Training needs a ~12 GB Docker image and ~18 GB of training data, so it
 * is off until an admin turns it on here. The card says what it needs and
 * what this server has, refuses with the reason instead of offering a
 * button that can't work (internet off, disk, memory, Docker), asks a
 * second yes on a CPU-only server (over an hour a word, voice slower
 * meanwhile), then shows the setup job's progress, or the error it
 * stopped on, which stays until the next try. The core does the work
 * (domovoi/wake_trainer_setup.py). */

const _TRAINER_STAGES = [
  ['image', 'Build the trainer'],
  ['gpu', 'Check the GPU'],
  ['data', 'Download the training data'],
  ['settings', 'Switch training on'],
];

const trainerEstimateText = (est) => {
  if (!est) return '';
  if (est.device === 'gpu') {
    const names = (est.gpu_names || []).join(', ');
    return `about ${est.minutes_per_word} minutes a wake word on the GPU${names ? ` (${names})` : ''}, `
      + `${est.first_minutes} the first time`;
  }
  return `about ${est.minutes_per_word} minutes a wake word on the CPU`
    + (est.cpus ? ` (${est.cpus} CPUs; ${est.measured})` : '');
};

const TrainerConfirmDialog = ({ title, busy, confirmLabel, onCancel, onConfirm, children,
                                confirmDisabled = false, icon = 'cpu' }) => (
  <div style={{ position: 'fixed', inset: 0, zIndex: 90, background: 'rgba(0,0,0,0.45)',
                display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 20 }}
       onClick={busy ? undefined : onCancel}>
    <div role="dialog" aria-modal="true" aria-label={title} onClick={(e) => e.stopPropagation()}
         style={{ width: 'min(500px, 100%)', background: 'var(--card)',
                  border: '1px solid var(--border)', borderRadius: 'var(--r-lg)',
                  boxShadow: 'var(--shadow-md), var(--inner-highlight)', overflow: 'hidden' }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 10, padding: '13px 16px',
                    borderBottom: '1px solid var(--border-soft)' }}>
        <Icon name={icon} size={16}/>
        <strong style={{ fontSize: 14 }}>{title}</strong>
      </div>
      <div style={{ padding: '14px 16px', display: 'flex', flexDirection: 'column', gap: 8,
                    fontSize: 13, color: 'var(--fg-muted)', lineHeight: 1.5 }}>
        {children}
      </div>
      <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, padding: '12px 16px',
                    borderTop: '1px solid var(--border-soft)', flexWrap: 'wrap' }}>
        <Button icon="x" disabled={busy} onClick={onCancel}>Cancel</Button>
        <Button variant="primary" icon="check" disabled={busy || confirmDisabled} onClick={onConfirm}>
          {busy ? 'Working…' : confirmLabel}
        </Button>
      </div>
    </div>
  </div>
);

const TrainerProgress = ({ job }) => {
  const at = _TRAINER_STAGES.findIndex(([id]) => id === job.stage);
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
      <div style={{ height: 8, borderRadius: 4, background: 'var(--border-soft)', overflow: 'hidden' }}>
        <div style={{ width: `${Math.max(2, job.percent || 0)}%`, height: '100%',
                      background: 'var(--brand)', transition: 'width .4s ease' }}/>
      </div>
      <div style={{ fontSize: 13 }}>{job.message || 'Working…'} <span className="mono"
        style={{ fontSize: 12, color: 'var(--fg-muted)' }}>{job.percent || 0}%</span></div>
      <ol style={{ margin: 0, paddingLeft: 18, fontSize: 12, color: 'var(--fg-muted)' }}>
        {_TRAINER_STAGES.map(([id, label], i) => (
          <li key={id} style={{ color: i < at ? 'var(--ok-ink)' : i === at ? 'var(--fg)' : undefined,
                                fontWeight: i === at ? 600 : 400 }}>
            {label}{i < at ? ' ✓' : ''}
          </li>
        ))}
      </ol>
    </div>
  );
};

const WakeTrainerCard = ({ status, error, refresh, fire }) => {
  const admin = useAdminSignedIn();
  const [asking, setAsking] = React.useState(null);   // null | { cpu: bool }
  const [busy, setBusy] = React.useState(false);
  // The Windows install can't see C:'s free space: the admin ticks this.
  const [diskOk, setDiskOk] = React.useState(false);
  // "Turn off and free the space": what it removes, read when asked.
  const [offAsk, setOffAsk] = React.useState(null);   // null | { loading } | footprint
  const job = (status && status.job) || {};
  const running = job.state === 'running';

  // Poll while the job works, or while a word is tested (the buttons come
  // back when it finishes); the page's other data doesn't move with it.
  const testing = !!(status && status.testing_active);
  React.useEffect(() => {
    if (!running && !testing) return undefined;
    const t = setInterval(() => refresh(), running ? 2000 : 5000);
    return () => clearInterval(t);
  }, [running, testing, refresh]);

  if (!status) {
    if (error && (error.status === 401 || error.status === 403)) {
      return (
        <Card title="Wake-word training" sub="An admin can turn training on here.">
          <div style={{ padding: '4px 14px 12px', fontSize: 13, color: 'var(--fg-muted)' }}>
            Sign in as the admin to see what training needs on this server.
          </div>
        </Card>
      );
    }
    return null;
  }
  const req = status.requirements || {};
  const est = req.estimate || {};
  const gpu = est.device === 'gpu';
  const refusals = req.refusals || [];
  const notes = req.notes || [];
  const disk = req.disk || {};
  const mem = req.memory || {};

  const start = async (cpuOk) => {
    setBusy(true);
    try {
      await apiPost('/api/wake-words/trainer/enable', { cpu_ok: !!cpuOk, disk_ok: diskOk });
      setAsking(null);
      fire('setting up wake-word training…');
    } catch (e) {
      fire(`couldn’t start: ${apiErrorText(e, 0)}`);
    } finally {
      setBusy(false);
      refresh();
    }
  };

  const gb = (b) => (b == null ? 'size unknown' : `${(b / 1e9).toFixed(1)} GB`);
  const turnOff = async () => {
    setBusy(true);
    try {
      const r = await apiPost('/api/wake-words/trainer/disable', {});
      const errs = (r && r.errors) || [];
      const removed = errs.length ? `turned off; not everything was removed: ${errs.join('; ')}`
                                  : 'wake-word training turned off; the space is free';
      fire(r && r.not_saved ? `${r.not_saved}${errs.length ? ` ${removed}` : ''}` : removed);
      setOffAsk(null);
    } catch (e) {
      fire(`couldn’t turn it off: ${apiErrorText(e, 0)}`);
    } finally {
      setBusy(false);
      refresh();
    }
  };
  const askTurnOff = async () => {
    setOffAsk({ loading: true });
    try { setOffAsk(await apiGet('/api/wake-words/trainer/footprint')); }
    catch (e) { setOffAsk(null); fire(`couldn’t size it: ${apiErrorText(e, 0)}`); }
  };

  // On the Windows install the free space of C: can't be seen from inside
  // Domovoi: no number, a tick instead (owner rule: no misleading numbers).
  const needs = (
    <ul style={{ margin: 0, paddingLeft: 18, display: 'flex', flexDirection: 'column', gap: 4 }}>
      {disk.confirm_gb ? (
        <li>Disk: about {disk.total_first_gb || 32} GB of the Windows drive (C:) the first time,
          and about half a gigabyte more for each wake word. Domovoi can’t see how much is
          free on C:.</li>
      ) : (
        <li>Disk: about {disk.total_first_gb || 32} GB the first time (the trainer and its
          training data; about half a gigabyte more for each wake word)
          {disk.free_gb != null ? ` · ${disk.free_gb} GB free here` : ''}.</li>
      )}
      <li>A one-time download of about {req.download_gb || 23} GB (the trainer and its training data).</li>
      {mem.pc_need_gb ? (
        <li>Memory: a PC with {mem.pc_need_gb} GB or more (Domovoi gets a share of the PC’s memory,
          set under Health → this PC, and training needs 24 GB of it){mem.total_gb != null ? ` · Domovoi has ${mem.total_gb} GB of it` : ''}.</li>
      ) : (
        <li>Memory: a 24 GB server{mem.total_gb != null ? ` · this one has ${mem.total_gb} GB` : ''}.</li>
      )}
      <li>Time: {trainerEstimateText(est)}.</li>
      <li>{gpu
        ? 'While a word trains it uses the GPU (the least busy card) and some CPU; voice keeps working.'
        : 'While a word trains it uses most of the CPU, so voice answers more slowly until it finishes.'}</li>
    </ul>
  );

  let body;
  let sub;
  if (req.unsupported && !status.enabled && !running) {
    // This server can't train at all (an ARM processor): the reason, and
    // nothing about memory or disk that would be about the wrong machine.
    sub = 'Not available on this server.';
    body = <div style={{ fontSize: 13, color: 'var(--fg-muted)' }}>{req.unsupported}</div>;
  } else if (running) {
    sub = 'Setting training up. You can leave this page; it carries on.';
    body = <TrainerProgress job={job}/>;
  } else if (status.enabled) {
    sub = gpu ? `On · trains on the GPU${status.gpu_name ? ` (${status.gpu_name})` : ''}`
              : 'On · trains on the CPU';
    const estText = trainerEstimateText(est);
    body = (
      <div style={{ display: 'flex', flexDirection: 'column', gap: 6, fontSize: 13 }}>
        <div>{estText ? `${estText[0].toUpperCase()}${estText.slice(1)}. ` : ''}
          A training stops after {Math.round((status.timeout_sec || 0) / 60)} minutes
          {status.timeout_auto ? ' (sized to this server)' : ''}.</div>
        {!gpu && <div style={{ color: 'var(--warn-ink)' }}>Voice answers more slowly while a word trains.</div>}
        {notes.map((n) => <div key={n} style={{ color: 'var(--fg-muted)' }}>{n}</div>)}
        {admin && !status.training_active && status.testing_active && (
          <div style={{ color: 'var(--fg-muted)' }}>A wake word is being tested right now. Check the
            trainer again, or turn training off, when the test finishes.</div>
        )}
        {admin && !status.training_active && !status.testing_active && (
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
            <Button variant="ghost" icon="refresh-cw" disabled={busy}
                    onClick={() => setAsking({ cpu: !gpu, again: true })}>
              Check the GPU and trainer again
            </Button>
            <Button variant="ghost" icon="trash-2" disabled={busy} onClick={askTurnOff}>
              Turn off and free the space
            </Button>
          </div>
        )}
      </div>
    );
  } else {
    sub = 'Off. Training a wake word happens on this server, in a container; turn it on once.';
    body = (
      <div style={{ display: 'flex', flexDirection: 'column', gap: 10, fontSize: 13 }}>
        <div style={{ color: 'var(--fg-muted)' }}>What it needs:</div>
        {needs}
        {notes.map((n) => <div key={n} style={{ color: 'var(--fg-muted)' }}>{n}</div>)}
        {refusals.length > 0 ? (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 4, color: 'var(--err-ink)' }}>
            <strong>Training can’t be turned on here:</strong>
            {refusals.map((r) => <div key={r}>{r}</div>)}
          </div>
        ) : admin ? (
          <div>
            <Button variant="primary" icon="power" disabled={busy}
                    onClick={() => setAsking({ cpu: !gpu })}>Turn on wake-word training</Button>
          </div>
        ) : (
          <div style={{ color: 'var(--fg-muted)' }}>Sign in as the admin to turn it on.</div>
        )}
      </div>
    );
  }

  const failed = job.state === 'failed' && job.error;
  return (
    <Card title="Wake-word training" sub={sub}>
      <div style={{ padding: '4px 14px 14px', display: 'flex', flexDirection: 'column', gap: 10 }}>
        {body}
        {failed && !running && (
          <div style={{ border: '1px solid var(--err)', borderRadius: 8, padding: '8px 12px',
                        display: 'flex', flexDirection: 'column', gap: 6, fontSize: 13 }}>
            <div style={{ color: 'var(--err-ink)' }}>{job.error}</div>
            {(job.log_tail || []).length > 0 && (
              <details>
                <summary style={{ cursor: 'pointer', fontSize: 12, color: 'var(--fg-muted)' }}>
                  what it printed last</summary>
                <pre className="mono" style={{ fontSize: 11, whiteSpace: 'pre-wrap', margin: '6px 0 0',
                                              maxHeight: 220, overflow: 'auto' }}>
                  {(job.log_tail || []).join('\n')}</pre>
              </details>
            )}
            {admin && refusals.length === 0 && (
              <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                <Button icon="rotate-ccw" disabled={busy}
                        onClick={() => setAsking({ cpu: !gpu })}>Try again</Button>
                {job.needs_cpu_confirm && (
                  <Button variant="secondary" icon="cpu" disabled={busy}
                          onClick={() => setAsking({ cpu: true })}>Use the CPU</Button>
                )}
              </div>
            )}
          </div>
        )}
      </div>
      {offAsk && (
        <TrainerConfirmDialog title="Turn off wake-word training and free the space?" icon="trash-2"
          busy={busy || !!offAsk.loading} confirmLabel="Turn off and remove"
          onCancel={() => setOffAsk(null)} onConfirm={turnOff}>
          {offAsk.loading ? <div>Asking Docker how much space it takes…</div> : (
            <React.Fragment>
              <div>This turns training off and removes:</div>
              <ul style={{ margin: 0, paddingLeft: 18 }}>
                <li>the trainer image ({gb(offAsk.image_bytes)}) and Docker’s build cache for it;</li>
                <li>its training data and every wake word’s training files ({gb(offAsk.volume_bytes)}).</li>
              </ul>
              <div>Trained wake words and their recordings stay. Turning training on again
                downloads about {req.download_gb || 23} GB.</div>
            </React.Fragment>
          )}
        </TrainerConfirmDialog>
      )}
      {asking && (
        <TrainerConfirmDialog
          title={asking.cpu ? 'Train wake words on the CPU?' : 'Turn on wake-word training?'}
          busy={busy} confirmLabel={asking.cpu ? 'Use the CPU' : 'Turn it on'}
          confirmDisabled={!!disk.confirm_gb && !diskOk}
          onCancel={() => setAsking(null)} onConfirm={() => start(asking.cpu)}>
          <div>This builds the trainer and downloads its training data now (several minutes),
            then training is on for every wake word.</div>
          {needs}
          {asking.cpu && (
            <div style={{ color: 'var(--warn-ink)' }}>
              No GPU here that training can use, so each wake word takes about{' '}
              {est.minutes_per_word || 75} minutes on the CPU, and voice answers more slowly
              while it runs.
            </div>
          )}
          {disk.confirm_gb ? (
            <label style={{ display: 'flex', gap: 8, alignItems: 'flex-start', color: 'var(--fg)' }}>
              <input type="checkbox" checked={diskOk} onChange={(e) => setDiskOk(e.target.checked)}/>
              <span>The Windows drive (C:) has at least {disk.confirm_gb} GB free. (Domovoi can’t
                check this itself: look in File Explorer, This PC.)</span>
            </label>
          ) : null}
        </TrainerConfirmDialog>
      )}
    </Card>
  );
};

/* ---- The household's wake word (GET/PUT /api/wake-words/default) ----
 * The word a NEW room is given the first time it connects
 * (domovoi/wake_default.py). Rooms that already have a word keep it: this
 * card never changes one by itself; "Use here" is the admin choosing for a
 * room. A word rooms can't be given right now (the published Domovoi word
 * not downloaded: internet off, no connection) says why, and the rooms
 * waiting for it are named. No "Use here" for a word that isn't here. */

const wakeWordName = (st, slug) => {
  const o = ((st && st.options) || []).find((x) => x.slug === slug);
  return o ? o.name : slug;
};

const HouseholdWakeCard = ({ rooms, trained, onPushTrained, fire }) => {
  const { data: st, refresh } = useApiObject('/api/wake-words/default',
    { quiet: true, refetchOnAuth: true });
  const [busy, setBusy] = React.useState(false);
  if (!st || !st.default) return null;
  const cur = st.default;
  const act = async (fn, ok) => {
    setBusy(true);
    try {
      const out = await fn();
      if (out && out.download && !out.download.ok) fire(out.download.message);
      else if (ok) fire(ok);
    } catch (e) {
      if (!isAuthFailure(e)) fire(isInternetOffError(e) ? INTERNET_OFF_MESSAGE : apiErrorText(e));
    } finally {
      setBusy(false);
      await refresh();
    }
  };
  const choose = (slug) => act(() => apiPut('/api/wake-words/default', { slug }),
    `new rooms will wake on “${wakeWordName(st, slug)}”`);
  const download = () => act(() => apiPost('/api/wake-words/default/download', {}),
    `“${cur.name}” is downloaded`);
  const useHere = (room) => {
    if (cur.kind === 'trained') {
      const w = (trained || []).find((x) => x.slug === cur.slug);
      return w ? onPushTrained(w, room) : undefined;
    }
    return act(() => apiPost('/api/wake-words/use', { room_id: room, slug: cur.slug }),
      `${room} now wakes on “${cur.name}”`);
  };
  const words = st.rooms || {};
  const waiting = (st.pending || []).map((p) => p.room_id);
  return (
    <Card title="Household wake word"
          sub="The word a new room wakes on. Rooms you already have keep theirs.">
      <div style={{ display: 'flex', flexDirection: 'column', gap: 10, padding: '10px 14px' }}>
        <label style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
          <span style={{ fontSize: 13 }}>New rooms wake on</span>
          <select value={cur.slug} disabled={busy} style={_wakeFieldStyle}
                  onChange={(e) => choose(e.target.value)}>
            {(st.options || []).map((o) => (
              <option key={o.slug} value={o.slug}>
                {o.name}{o.phrase ? ` (“${o.phrase}”)` : ''}{o.available ? '' : ' — not on this server yet'}
              </option>
            ))}
          </select>
          {cur.available ? <Pill tone="ok">ready</Pill> : <Pill tone="warn">not here yet</Pill>}
        </label>
        {st.note && (
          <div role="status" style={{ fontSize: 12, color: 'var(--fg-muted)', lineHeight: 1.5 }}>
            {st.note}
          </div>
        )}
        {!cur.available && cur.kind === 'published' && (
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
            <Button variant="secondary" icon="download" disabled={busy} onClick={download}>
              {busy ? 'Downloading…' : `Download “${cur.name}” now`}</Button>
            <span style={{ fontSize: 11, color: 'var(--fg-muted)' }}>
              from Coders Farm’s wake-word release, checked against the copy this version expects</span>
          </div>
        )}
        {waiting.length > 0 && (
          <div style={{ fontSize: 12 }}>
            Waiting for “{cur.name}”: {waiting.join(', ')}. They wake on
            “{wakeWordName(st, st.boot_word)}” until then.
          </div>
        )}
        {rooms.length > 0 && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
            {rooms.map((r) => {
              const has = words[r.room_id] || r.wake_word;
              return (
                <div key={r.room_id} style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                  <span className="mono" style={{ fontSize: 12, minWidth: 110 }}>{r.room_id}</span>
                  <span style={{ fontSize: 12, color: 'var(--fg-muted)' }}>
                    {has ? `wakes on “${wakeWordName(st, has)}”` : 'hasn’t said which word it wakes on'}
                  </span>
                  {cur.available && has !== cur.slug && satCan(r, 'wake_models') && (
                    <Button variant="ghost" disabled={busy} onClick={() => useHere(r.room_id)}
                            title="the room switches to this word and restarts to load it">
                      Use “{cur.name}” here</Button>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </div>
    </Card>
  );
};

/* ---- "Tune Domovoi to your household" (GET/POST /api/wake-words/tuning) ----
 * A household copy of the published Domovoi word, trained with the house's
 * own recordings (domovoi/wake_tuning.py). Rooms keep the standard word
 * until the copy is trained, then switch; "Go back to the standard Domovoi
 * word" undoes it. The clips and the copy never leave the house. No button
 * that can't work: when training isn't on here, the card says so instead. */

const TuneDomovoiCard = ({ items, rooms, minClips, onRecordStart, onRecordStop, onTrain, fire }) => {
  const { data: st, refresh } = useApiObject('/api/wake-words/tuning',
    { eventTypes: ['wake_words.changed'], quiet: true, refetchOnAuth: true });
  const [busy, setBusy] = React.useState(false);
  const [room, setRoom] = React.useState('');
  if (!st || !st.state) return null;
  const word = (items || []).find((x) => x.id === st.wake_word_id) || null;
  const pick = room || (rooms[0] && rooms[0].room_id) || '';
  const act = async (path, ok) => {
    setBusy(true);
    try {
      const out = await apiPost(path, {});
      const moved = (out && out.moved && out.moved.moved) || [];
      fire(moved.length ? `${ok} (${moved.join(', ')} switched)` : ok);
    } catch (e) {
      if (!isAuthFailure(e)) fire(apiErrorText(e));
    } finally {
      setBusy(false);
      await refresh();
    }
  };
  const onTuned = st.rooms_on_tuned || [];
  const onStandard = st.rooms_on_standard || [];
  const clips = word ? word.clip_count : st.clip_count;
  const recording = st.state === 'recording' || st.state === 'failed';
  return (
    <Card title="Tune Domovoi to your household"
          sub="Teach the “Domovoi” wake word how the people in this home say it.">
      <div style={{ display: 'flex', flexDirection: 'column', gap: 10, padding: '10px 14px', fontSize: 13 }}>
        <div style={{ fontSize: 12, color: 'var(--fg-muted)', lineHeight: 1.5 }}>
          Record a few clips of everyone saying “Domovoi”, in the rooms you use, then train.
          Your rooms keep the standard word until the tuned one is ready, then switch to it.
          The recordings and the tuned word stay on this server and its rooms: they are never
          uploaded or shared.
        </div>
        {st.state === 'off' && (st.can_start ? (
          <div>
            <Button variant="primary" disabled={busy}
                    onClick={() => act('/api/wake-words/tuning', 'ready to record “Domovoi”')}>
              Tune Domovoi to your household</Button>
          </div>
        ) : (
          <div role="status" style={{ fontSize: 12 }}>Not available yet: {st.reason}.</div>
        ))}
        {recording && word && (
          <React.Fragment>
            <div>
              {clips} clip{clips === 1 ? '' : 's'} recorded; {minClips} or more to train.
              Ask each person to say “Domovoi” a few times, at their usual distance.
            </div>
            {st.state === 'failed' && st.error && (
              <div role="alert" style={{ fontSize: 12, color: 'var(--danger, #c0392b)' }}>
                The last training didn’t finish: {st.error}</div>
            )}
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
              {rooms.length > 0 ? (
                <React.Fragment>
                  <select value={pick} disabled={busy} style={_wakeFieldStyle}
                          onChange={(e) => setRoom(e.target.value)} aria-label="room to record in">
                    {rooms.map((r) => <option key={r.room_id} value={r.room_id}>{r.room_id}</option>)}
                  </select>
                  <Button variant="secondary" disabled={busy || !pick}
                          onClick={() => onRecordStart(word, pick)}>Record</Button>
                  <Button variant="ghost" disabled={busy || !pick}
                          onClick={() => onRecordStop(word, pick)}>Stop</Button>
                </React.Fragment>
              ) : (
                <span style={{ fontSize: 12, color: 'var(--fg-muted)' }}>
                  No room is online to record in.</span>
              )}
              {clips >= minClips && (
                <Button variant="primary" disabled={busy} onClick={() => onTrain(word)}>
                  Train the tuned word</Button>
              )}
            </div>
          </React.Fragment>
        )}
        {st.state === 'training' && (
          <div role="status">
            Training the tuned word… Your rooms keep {st.ready ? 'the word they have' : 'the standard word'} until it is done.
          </div>
        )}
        {st.state === 'in_use' && (
          <React.Fragment>
            <div>
              <Pill tone="ok">in use</Pill>{' '}
              {onTuned.length ? `Rooms on the tuned word: ${onTuned.join(', ')}.` : 'New rooms get the tuned word.'}
              {onStandard.length > 0 && ` Still switching: ${onStandard.join(', ')} (offline rooms switch when they connect).`}
            </div>
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
              <Button variant="secondary" disabled={busy}
                      onClick={() => act('/api/wake-words/tuning/undo', 'back to the standard Domovoi word')}>
                Go back to the standard Domovoi word</Button>
            </div>
            <div style={{ fontSize: 12, color: 'var(--fg-muted)' }}>
              To improve it, record more clips on “{st.name}” in the list below and train it again.
            </div>
          </React.Fragment>
        )}
        {st.state === 'standard' && (
          <React.Fragment>
            <div>Your rooms use the standard Domovoi word. The tuned word is kept on this server.</div>
            <div>
              <Button variant="secondary" disabled={busy}
                      onClick={() => act('/api/wake-words/tuning/use', 'using the tuned Domovoi word')}>
                Use the tuned word again</Button>
            </div>
          </React.Fragment>
        )}
      </div>
    </Card>
  );
};

/* The heads-up before a wake word trains (Memory use, 1.6.0:
 * domovoi/smart_memory.py borrows the memory while it runs). */
const WAKE_TRAIN_MEMORY_NOTE = 'Training needs about 24 GB of memory while it runs. Domovoi gives it back '
  + 'when it’s done. Answers may be slower until then.';

const WakeWordsPanel = () => {
  // Live clip-count/status updates ride the net-new `wake_words.changed`
  // channel (the streaming clip-write, the trainer, and these CRUD routes all
  // pg_notify it). Unlike Voices, this panel does have realtime.
  const { items, loading, refresh } = useApiList('/api/wake-words',
    { eventTypes: ['wake_words.changed'] });
  // The satellite roster drives the Record / Push room pickers; only online
  // rooms can take a control frame, so filter to those.
  const { items: sats } = useApiList('/api/satellites',
    { eventTypes: ['satellites.presence.changed'] });
  // The train-gate threshold is server config (settings.wake_word_min_clips);
  // read it so the UI gate/label track the real value instead of a guess.
  // The server's /train still 409s authoritatively below it.
  const { data: cfg } = useApiObject('/api/config');
  const minClips = (cfg && cfg.wake_word_min_clips) || WAKE_MIN_CLIPS;
  // Training downloads its data the first time: greyed under "No".
  const internetOff = internetOffIn(cfg);
  const [fire, node] = useToast();
  // Is training on, and on what (the card above the list; the Train
  // buttons ask before a CPU training).
  const { data: trainer, error: trainerError, refresh: refreshTrainer } = useApiObject(
    '/api/wake-words/trainer', { quiet: true, refetchOnAuth: true });
  const trainerOn = !!(trainer && trainer.enabled);
  const trainerEst = trainer && trainer.requirements && trainer.requirements.estimate;
  // An ARM server can't train at all (wake_trainer_setup.unsupported_reason).
  const trainable = !(trainer && !trainer.enabled && trainer.requirements
                      && trainer.requirements.unsupported);
  const cpuTrainer = trainerOn && trainerEst && trainerEst.device === 'cpu';

  // A spare device that declared neither clip recording nor wake models
  // (S0, satCan) has nothing here; a Pi always qualifies.
  const rooms = (sats || []).filter((s) => s.status === 'online'
    && (satCan(s, 'wake_clips') || satCan(s, 'wake_models')));

  const guard = async (fn, okMsg) => {
    try {
      await fn();
      if (okMsg) fire(okMsg);
      await refresh();
    } catch (e) {
      const why = wakeErrorText(e);
      if (why) fire(why);
    }
  };

  // "Hear the training voices": one preview at a time for the server.
  const preview = useWakePreview();
  // Answers null when created, else why not (the form shows it and keeps
  // what was typed).
  const add = async (name, phrase, synthetic_only = false) => {
    try {
      await apiPost('/api/wake-words', { name, phrase, synthetic_only });
    } catch (e) {
      return wakeErrorText(e) || 'Not created. Sign in, then try again.';
    }
    fire('wake word created');
    await refresh();
    return null;
  };
  const sayAs = (w, phrase) =>
    guard(() => apiPatch(`/api/wake-words/${w.id}`, { phrase }),
      `“${w.name}”: the next training speaks it as “${phrase}”`);
  // "Train on synthetic voices only" on a recorded word: a second word,
  // asked first (it starts a training).
  const [copyAskFor, setCopyAskFor] = React.useState(null);
  const syntheticCopy = (w) => setCopyAskFor(w);
  const copyOf = (w) => (items || []).find((x) => x.synthetic_only && x.slug === `${w.slug}_synthetic`) || null;
  const recordStart = (w, room) => {
    if (!room) { fire('no room online to record in'); return; }
    return guard(() => apiPost(`/api/wake-words/${w.id}/record/start`, { room_id: room }),
      `recording “${w.phrase}” on ${room}…`);
  };
  const recordStop = (w, room) => {
    if (!room) { fire('pick a room'); return; }
    return guard(() => apiPost(`/api/wake-words/${w.id}/record/stop`, { room_id: room }),
      'recording stopped');
  };
  const startTraining = (w) =>
    guard(() => apiPost(`/api/wake-words/${w.id}/train`, {}), `training “${w.name}”…`);
  // Training borrows memory while it runs (1.6.0, Memory use), and on a
  // CPU it takes long and slows voice: a heads-up first, every time.
  const [cpuAskFor, setCpuAskFor] = React.useState(null);
  const train = (w) => { setCpuAskFor(w); return undefined; };
  const trainStop = (w) =>
    guard(() => apiPost(`/api/wake-words/${w.id}/train/stop`, {}), `stopping “${w.name}”…`);
  const rename = (w, name) =>
    guard(() => apiPatch(`/api/wake-words/${w.id}`, { name }), 'wake word renamed');
  const threshold = (w, value) =>
    guard(() => apiPatch(`/api/wake-words/${w.id}`, { threshold: value }), 'wake sensitivity updated');
  const setDefault = (w) =>
    guard(() => apiPatch(`/api/wake-words/${w.id}`, { set_default: true }), `new rooms will wake on “${w.name}”`);
  const push = (w, room) => {
    if (!room) { fire('no room online to push to'); return; }
    const sens = wakePushSensitivity(w);
    return guard(() => apiPost(`/api/wake-words/${w.id}/push`, { room_id: room }),
      sens ? `pushed “${w.name}” to ${room} (wake sensitivity ${sens})` : `pushed “${w.name}” to ${room}`);
  };
  // Download: the core packs the model, SHA256SUMS, a model card and the
  // licence notice into one zip; saved from memory like the documents zip.
  const download = async (w) => {
    try {
      const r = await apiFetchRaw(`/api/wake-words/${w.id}/export`);
      const blob = await r.blob();
      const cd = r.headers.get('Content-Disposition') || '';
      const m = cd.match(/filename="([^"]+)"/);
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = m ? m[1] : `${w.slug}-wake-word.zip`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      fire(`downloaded “${w.name}”: read MODEL_CARD.md before sharing it`);
    } catch (e) {
      if (!isAuthFailure(e)) fire(`download failed: ${apiErrorText(e)}`);
    }
  };
  // Deletes confirm first (F-009): a wake word is recorded clips plus a
  // trained model — the most expensive thing on this page to lose.
  const del = useDeleteConfirm((w) =>
    guard(() => apiDelete(`/api/wake-words/${w.id}`), 'wake word removed'));
  const remove = (w) => del.request(w, {
    title: `Delete the wake word “${w.name}”?`,
    body: <div>Its recorded clips and trained model are deleted with it — they can’t be recovered. Rooms keep the model already pushed to them until another one is pushed.</div>,
  });

  return (
    <React.Fragment>
      <HouseholdWakeCard rooms={rooms} trained={items} onPushTrained={push} fire={fire}/>

      <WakeTrainerCard status={trainer} error={trainerError} refresh={refreshTrainer} fire={fire}/>

      <TuneDomovoiCard items={items} rooms={rooms.filter((r) => satCan(r, 'wake_clips'))}
                       minClips={minClips} onRecordStart={recordStart} onRecordStop={recordStop}
                       onTrain={train} fire={fire}/>

      {/* A server that can't train (an ARM one, a Mac: the card above says
          why) says so here too, instead of promising training (Train 1
          finding 10). */}
      <Card title="Create a wake word"
            sub={trainable
              ? 'Name it, then record clips in a room and train, or train on synthetic voices only.'
              : "Name it and record clips in a room. Training isn't available on this server (above says why)."}>
        <AddWakeWord onAdd={add} preview={preview} fire={fire} trainable={trainable}/>
      </Card>

      <div style={{ padding: '0 2px 10px', fontSize: 12, color: 'var(--fg-muted)', lineHeight: 1.5 }}>
        ⚠ Record clips on the <strong>same mic board</strong> the room uses at runtime — the
        XVF3800's on-chip beamforming/AGC reshapes the signal, so a model trained from HAT-recorded
        clips can detect poorly on an XVF array.{trainable ? <React.Fragment> Training runs on this
        server once it is turned on above. A model trained here is for this household: its training
        data's licences restrict sharing it (non-commercial at best, see <code>scripts/wake_word/README.md</code>).
        Download packs a ready model with a model card and the licence notice it needs if you share it.
        </React.Fragment> : null}
      </div>

      <Card title="Add a wake word from a file"
            sub="A wake word someone downloaded from Domovoi, here or at another house (a .zip file, not unzipped).">
        <AddWakeWordFromFile onAdded={(n) => { fire(`added “${n}”: push it to a room to use it`); refresh(); }}/>
      </Card>

      {loading ? null : items.length === 0 ? (
        <Empty title="No wake words yet" sub="Create one above to start recording clips."/>
      ) : (
        <Card title={`Wake words (${items.length})`}
              sub={trainable ? 'Record clips, train, then push a ready model to a room.'
                : "Recorded clips are kept with each word; this server can't train them."}>
          {items.map((w) => (
            <WakeRow key={w.id} w={w} rooms={rooms} minClips={minClips} fire={fire}
                     onRecordStart={recordStart} onRecordStop={recordStop} onTrain={train}
                     onRename={rename} onThreshold={threshold} onSetDefault={setDefault}
                     onPush={push} onDelete={remove} internetOff={internetOff}
                     trainerOn={trainerOn || !trainer} trainable={trainable} onTrainStop={trainStop}
                     preview={preview} onPhrase={sayAs} onSyntheticCopy={syntheticCopy}
                     syntheticCopy={copyOf(w)} onDownload={download}
                     trainerState={`${trainerOn}:${(trainer && trainer.job && trainer.job.state) || ''}`}/>
          ))}
        </Card>
      )}
      {del.node}
      {copyAskFor && (
        <TrainerConfirmDialog title={`Train “${copyAskFor.name}” on synthetic voices only?`} busy={false}
                              icon="audio-lines" confirmLabel="Create and train"
                              onCancel={() => setCopyAskFor(null)}
                              onConfirm={() => {
                                const w = copyAskFor; setCopyAskFor(null);
                                guard(() => apiPost(`/api/wake-words/${w.id}/synthetic-copy`, {}),
                                  `training “${w.name} (synthetic voices)”…`);
                              }}>
          <div>A new wake word, “{copyAskFor.name} (synthetic voices)”, says the same phrase and trains
            on the trainer’s synthetic voices alone: none of your recordings go into it.</div>
          <div>“{copyAskFor.name}” and its model stay as they are, so you can push either one to a
            room and compare.</div>
          <div data-train-memory-note="">{WAKE_TRAIN_MEMORY_NOTE}</div>
          {cpuTrainer && <div>This server trains on the CPU: about {trainerEst.minutes_per_word} minutes,
            and voice answers more slowly until it finishes.</div>}
        </TrainerConfirmDialog>
      )}
      {cpuAskFor && (
        <TrainerConfirmDialog title={cpuTrainer ? `Train “${cpuAskFor.name}” on the CPU?` : `Train “${cpuAskFor.name}”?`}
                              busy={false} confirmLabel="Train" onCancel={() => setCpuAskFor(null)}
                              onConfirm={() => { const w = cpuAskFor; setCpuAskFor(null); startTraining(w); }}>
          <div data-train-memory-note="">{WAKE_TRAIN_MEMORY_NOTE}</div>
          {cpuTrainer && <div>This server trains on the CPU: about {trainerEst.minutes_per_word} minutes,
            and voice answers more slowly until it finishes.</div>}
        </TrainerConfirmDialog>
      )}
      {node}
    </React.Fragment>
  );
};

/* ============================================================ */
/* About tab                                                    */
/* ============================================================ */
/*
 * A light, informational panel — what Domovoi / Domovoi is, in a few
 * one-liners, plus a primary link into the User Manual (the interactive
 * "how domovoi works" topology page, route "#manual"). It leads the tabs as
 * the friendly intro; Configuration stays intentionally last. Pure frontend —
 * no data fetch. Version / build identifiers live under About & updates.
 */

const ServerFingerprint = () => {
  const { data } = useApiObject('/api/config/server-identity');
  const fp = data && data.fingerprint;
  if (!fp) return null;
  return (
    <div style={{ marginTop: 4, paddingTop: 10, borderTop: '1px solid var(--border)' }}>
      <div style={{ fontSize: 12, color: 'var(--fg)', marginBottom: 4 }}>
        This server's fingerprint
      </div>
      <div className="mono" style={{ fontSize: 12, wordBreak: 'break-all', color: 'var(--fg)' }}>
        {fp}
      </div>
      <div style={{ fontSize: 11, color: 'var(--fg-faint)', marginTop: 4 }}>
        Rooms prepared from this dashboard are built with this string and
        will talk to no other server. It is printed on the card &mdash; if the two
        ever disagree, the room is being answered by something else.
      </div>
      <IdentityBackup/>
    </div>
  );
};

/* The house identity backup (1.5.0, S3-4): this server's PRIVATE key as a
 * file, so a reinstall can be given it (install.sh --restore-identity, or
 * Windows Setup's restore) and every room keeps trusting the house. Admins
 * only, and the server asks for the password again (and a sign-in within
 * five minutes). The file is handed to the browser and kept nowhere. */
const IdentityBackup = () => {
  const [, force] = React.useReducer((n) => n + 1, 0);
  React.useEffect(() => {
    try { return Auth.subscribe(force); } catch { return undefined; }
  }, []);
  const [open, setOpen] = React.useState(false);
  const [password, setPassword] = React.useState('');
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState(null);
  const [stale, setStale] = React.useState(false);
  const [done, setDone] = React.useState(false);
  let admin = false;
  try { admin = !!Auth.isLoggedIn(); } catch { admin = false; }
  if (!admin) return null;
  const close = () => { setOpen(false); setPassword(''); setError(null); setStale(false); };
  const download = async () => {
    if (!password || busy) return;
    setBusy(true); setError(null); setStale(false);
    try {
      const r = await apiFetchRaw('/api/config/server-identity/backup', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ password }),
      });
      if (!r.ok) {
        let detail = `HTTP ${r.status}`;
        try { const j = await r.json(); if (j && typeof j.detail === 'string') detail = j.detail; } catch { /* not JSON */ }
        throw new Error(detail);
      }
      const blob = await r.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = 'domovoi-house-identity.json';
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      setDone(true);
      close();
    } catch (e) {
      const text = apiErrorText(e, 0);
      setStale(/sign in with the password again/.test(text));
      setError(e && e.detail && e.detail.code === 'admin_password_mismatch' ? 'That password isn’t right.' : text);
    } finally {
      setPassword('');
      setBusy(false);
    }
  };
  return (
    <div style={{ marginTop: 8 }} data-settings-mark="identity-backup">
      <div style={{ fontSize: 12, color: 'var(--fg)', marginBottom: 4 }}>House identity backup</div>
      <div style={{ fontSize: 11, color: 'var(--fg-faint)', marginBottom: 6 }}>
        Reinstalling Domovoi makes a new identity, and every room set up for this one then
        refuses it. Keep a backup, and give it to the new install
        (<code>install.sh --restore-identity</code>, or Setup's restore on Windows): the rooms
        reconnect by themselves.
        {done && <strong style={{ color: 'var(--fg)' }}> Downloaded: move it somewhere only you can open.</strong>}
      </div>
      {!open ? (
        <Button icon="download" onClick={() => { setOpen(true); setDone(false); }}>
          Download house identity backup
        </Button>
      ) : (
        <div role="group" aria-label="Download house identity backup"
             style={{ display: 'flex', flexDirection: 'column', gap: 8, padding: 10,
                      border: '1px solid var(--border)', borderRadius: 'var(--r-md)',
                      background: 'var(--warn-soft)' }}>
          <div style={{ fontSize: 12, color: 'var(--fg)' }}>
            <strong>This file is the server's private key.</strong> Anyone who has it can
            pretend to be this house to your rooms. Don't email it, share it or leave it in
            Downloads: keep it on a USB stick in a drawer or in a password manager.
          </div>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
            <span>Admin password</span>
            <input type="password" className="input" autoComplete="current-password" value={password}
                   autoFocus onChange={(e) => setPassword(e.target.value)}
                   onKeyDown={(e) => { if (e.key === 'Enter') download(); }}/>
          </label>
          {error && <div style={{ color: 'var(--err-ink)', fontSize: 12 }}>{error}</div>}
          {stale && (
            <div>
              <button type="button" className="home-link"
                      onClick={() => { try { Auth.requestLogin(); } catch { /* no auth module */ } }}>
                sign in again
              </button>
            </div>
          )}
          <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
            <Button icon="x" onClick={close} disabled={busy}>Cancel</Button>
            <Button variant="primary" icon="download" disabled={!password || busy} onClick={download}>
              {busy ? 'Preparing…' : 'Download'}
            </Button>
          </div>
        </div>
      )}
    </div>
  );
};

// docs/LICENSES.md as GitHub shows it: every model, voice and dataset a
// server downloads, with its licence (domovoi/tests/test_licences_doc.py).
const LICENCES_DOC_URL = 'https://github.com/coders-farm-official/domovoi/blob/main/docs/LICENSES.md';

const AboutCard = () => (
  <Card title="About Domovoi"
        sub="The home computer system that just works.">
    <div style={{ padding: '6px 16px 16px', display: 'flex', flexDirection: 'column', gap: 10,
                  fontSize: 13, color: 'var(--fg-muted)', lineHeight: 1.55, maxWidth: 680 }}>
      <div>
        <strong style={{ color: 'var(--fg)' }}>Domovoi</strong> is a household guardian spirit from
        Slavic folklore, often taking the shape of a cat — hence the mascot. Its spoken
        name is configurable; this dashboard manages the Domovoi server it runs on.
      </div>
      <div>
        A Pi in each room hears you, Domovoi does the thinking — speech-to-text, understanding, voice —
        and the answer plays back through that room's speakers.
      </div>
      <div>
        It's <strong style={{ color: 'var(--fg)' }}>local-first</strong>: speech, understanding, local
        voices, the music library, timers and intercom all work with no internet. Only a few features
        (web search, media-provider plugins) need the network, and they degrade gracefully instead of
        breaking.
      </div>
      <div>
        Domovoi's code is MIT. The models, voices and wake words this server downloads have their
        own licences; two defaults are not permissive: the wake word <code>domovoi_v1</code> (CC
        BY-NC-SA 4.0, non-commercial, like <code>hey_jarvis</code> that older rooms may still use)
        and the answer model <code>llama3.2:3b</code> (the Llama 3.2 Community License). Fine at home; the list says what each means for anyone passing them
        on: <a href={LICENCES_DOC_URL} target="_blank" rel="noopener noreferrer"
               style={{ color: 'var(--brand-ink)' }}>licences of what Domovoi downloads</a>.
      </div>
      <ServerFingerprint/>
      <div style={{ marginTop: 4 }} data-settings-mark="manual">
        <Button variant="primary" icon="book-open"
                onClick={() => { window.location.hash = 'manual'; }}>
          Open the user manual
        </Button>
      </div>
    </div>
  </Card>
);

/* The server's name on the home network (GET/PUT /api/lan-name,
 * domovoi/lan_name/): "network name  domovoi2.local  ● announced  [change]".
 * Any paired device reads it; an admin changes it or turns it off. The
 * server checks a new name on the network first (state "checking", polled
 * here), and never changes a name the household typed: one another device
 * holds stays "taken" and the previous name is kept. The name is only a
 * convenience for browsers; satellites still check the server's key. */
const LAN_NAME_RE = /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/;
const lanNameProblem = (raw) => {
  let s = (raw || '').trim().toLowerCase();
  if (s.endsWith('.')) s = s.slice(0, -1);
  if (s.endsWith('.local')) s = s.slice(0, -6);
  if (!s) return 'no name given';
  if (s.length > 63) return 'too long: up to 63';
  if (s.includes('.')) return 'one word only: no dots';
  if (s.startsWith('-') || s.endsWith('-')) return 'can’t start or end with a hyphen';
  if (!LAN_NAME_RE.test(s)) return 'letters, digits and hyphens only';
  if (s === 'localhost' || s === 'local') return `${s} is kept for this device itself`;
  return null;
};
const LAN_STATE = {
  announced: { tone: 'ok', word: 'announced' },
  checking: { tone: 'brand', word: 'checking…', live: true },
  taken: { tone: 'warn', word: 'taken' },
  off: { tone: 'idle', word: 'off' },
  no_lan: { tone: 'warn', word: 'no network address' },
  failed: { tone: 'err', word: 'failed' },
  no_host: { tone: 'idle', word: 'not announced' },
  // This computer's own name service (Avahi, or Windows for a PC with the
  // same name) answers to it with this server's address: Domovoi leaves it
  // to that and looks again every minute.
  held: { tone: 'ok', word: 'answered by this computer' },
  // DomovoiHost: Windows marks the network Public; nothing is announced.
  public: { tone: 'warn', word: 'not announced' },
};
const lanOutcome = (d) => {
  if (!d) return '';
  if (d.state === 'taken' && d.claimed) return `taken — kept ${d.claimed}.local`;
  if (d.state === 'announced' && d.claimed && d.claimed !== d.requested) return `taken — using ${d.claimed}.local`;
  return (LAN_STATE[d.state] || {}).word || d.state;
};

const NetworkNameCard = () => {
  const [, force] = React.useReducer((n) => n + 1, 0);
  React.useEffect(() => {
    try { return Auth.subscribe(force); } catch { return undefined; }
  }, []);
  let admin = false;
  try { admin = !!(Auth.isLoggedIn() || (Auth.status && Auth.status.authenticated)); } catch { admin = false; }
  const { data, error, refresh } = useApiObject('/api/lan-name', { quiet: true });
  const [fire, node] = useToast();
  const [editing, setEditing] = React.useState(false);
  const [draft, setDraft] = React.useState('');
  const [saving, setSaving] = React.useState(false);
  // A save waits for the probe: poll while "checking", then say how it went.
  const [waiting, setWaiting] = React.useState(false);
  const checking = !!data && data.state === 'checking';
  React.useEffect(() => {
    if (!checking) return undefined;
    const t = setInterval(refresh, 1500);
    const stop = setTimeout(() => clearInterval(t), 90000);
    return () => { clearInterval(t); clearTimeout(stop); };
  }, [checking, refresh]);
  React.useEffect(() => {
    if (waiting && data && data.state !== 'checking') {
      setWaiting(false);
      fire(lanOutcome(data));
    }
  }, [waiting, data]);

  if (error && !data) return null;      // an older server, or not paired
  if (!data) return null;

  const st = LAN_STATE[data.state] || { tone: 'idle', word: data.state };
  const shown = data.fqdn || (data.requested ? `${data.requested}.local` : '');
  const problem = editing ? lanNameProblem(draft) : null;
  // A Mac announces domovoi.local itself (`fixed`): no change or on/off
  // here, only the name and its state.
  const fixed = !!data.fixed;
  const canEdit = admin && data.state !== 'no_host' && !fixed;

  const put = async (body, after) => {
    setSaving(true);
    try {
      const d = await apiFetch('/api/lan-name', { method: 'PUT', body: JSON.stringify(body) });
      setWaiting(!!d && d.state === 'checking');
      if (d && d.state !== 'checking') fire(lanOutcome(d));
      if (after) after();
      refresh();
    } catch (e) {
      fire(`network name: ${apiErrorText(e)}`);
    } finally { setSaving(false); }
  };
  const save = () => {
    if (problem) return;
    put({ name: draft.trim() }, () => setEditing(false));
  };
  const takenLine = data.taken && data.taken !== data.claimed
    && !(data.state === 'taken' && !data.claimed)
    ? `${data.taken}.local was taken on this network` : null;

  return (
    <Card title="Network name"
          sub="What browsers on your home network can open instead of an address.">
      <div style={{ padding: '12px 16px', display: 'flex', flexDirection: 'column', gap: 8, fontSize: 13 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
          <span style={{ color: 'var(--fg-muted)', minWidth: 96 }}>network name</span>
          {data.claimed
            ? <a className="mono" href={`http://${data.fqdn}:6369`} style={{ color: 'var(--brand-ink)' }}>{data.fqdn}</a>
            : <span className="mono" style={{ color: 'var(--fg-muted)' }}>{data.state === 'no_host' || data.state === 'off' ? '—' : shown}</span>}
          <Pill tone={st.tone} live={!!st.live}>{data.state === 'taken' && data.claimed ? lanOutcome(data) : st.word}</Pill>
          {canEdit && !editing && (
            <Button icon="pencil" disabled={saving}
                    onClick={() => { setDraft(data.requested || ''); setEditing(true); }}>change</Button>
          )}
        </div>
        {takenLine && <div style={{ color: 'var(--fg-muted)', paddingLeft: 108 }}>{takenLine}</div>}
        {data.state === 'taken' && !data.claimed && (
          <div style={{ color: 'var(--fg-muted)', paddingLeft: 108 }}>
            {`${data.requested}.local is taken on this network; no name is announced`}
          </div>
        )}
        {data.state === 'held' && (
          <div style={{ color: 'var(--fg-muted)', paddingLeft: 108 }}>
            this computer's own name service announces it, not Domovoi
          </div>
        )}
        {data.error && ['failed', 'no_host', 'taken', 'public', 'no_lan'].includes(data.state) && (
          <div style={{ color: 'var(--fg-muted)', paddingLeft: 108 }}>{data.error}</div>
        )}
        {editing && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 6, paddingLeft: 108 }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
              <span style={{ display: 'inline-flex', alignItems: 'center', border: '1px solid var(--border)',
                             borderRadius: 'var(--r-sm)', background: 'var(--card)', height: 30,
                             flex: '1 1 220px', maxWidth: 360 }}>
                <input value={draft} autoFocus aria-label="network name" maxLength={80}
                       onChange={(e) => setDraft(e.target.value)}
                       onKeyDown={(e) => {
                         if (e.key === 'Enter') save();
                         if (e.key === 'Escape') setEditing(false);
                       }}
                       className="mono"
                       style={{ font: 'inherit', fontSize: 13, border: 0, outline: 'none', background: 'transparent',
                                color: 'var(--fg)', padding: '0 4px 0 10px', flex: 1, minWidth: 0, height: 28 }}/>
                <span className="mono" style={{ color: 'var(--fg-muted)', paddingRight: 10 }}>.local</span>
              </span>
              <Button variant="primary" icon="check" disabled={!!problem || saving} onClick={save}>
                {saving ? 'saving…' : 'save'}
              </Button>
              <Button disabled={saving} onClick={() => setEditing(false)}>cancel</Button>
            </div>
            <div style={{ fontSize: 11, color: problem && draft.trim() ? 'var(--warn-ink)' : 'var(--fg-faint)' }}>
              {problem && draft.trim() ? problem : 'letters, digits and hyphens · up to 63'}
            </div>
          </div>
        )}
        {fixed && (
          <div className="lan-name-fixed" style={{ color: 'var(--fg-muted)', paddingLeft: 108 }}>
            the Mac announces this name itself; it can’t be changed here
          </div>
        )}
        {admin && data.state !== 'no_host' && !fixed && (
          <label style={{ display: 'inline-flex', alignItems: 'center', gap: 8, color: 'var(--fg-muted)', paddingLeft: 108 }}>
            <input type="checkbox" checked={!!data.enabled} disabled={saving}
                   onChange={(e) => put({ enabled: e.target.checked })}/>
            announce a name on this network
          </label>
        )}
        <div style={{ fontSize: 11, color: 'var(--fg-faint)' }}>
          a name on your network isn’t proof — satellites still check the server’s key
        </div>
      </div>
      {node}
    </Card>
  );
};

/* The short address (GET/PUT /api/short-address, web/backend/short_address.py):
 * port 80 hands browsers over to the dashboard, so "domovoi.local" opens
 * without ":6369". On by default when nothing else on this computer uses
 * port 80; off quietly when something does, said here. An admin switches
 * it off or on (on tries port 80 again). Hidden where it can't exist (a
 * development box that isn't a Linux server). */
const SHORT_ADDRESS_STATE = {
  on: { tone: 'ok', word: 'on' },
  off: { tone: 'idle', word: 'off' },
  taken: { tone: 'warn', word: 'off: port 80 in use' },
  no_permission: { tone: 'warn', word: 'off: not allowed' },
  failed: { tone: 'err', word: 'off: failed' },
};
const ShortAddressCard = () => {
  const admin = useAdminSignedIn();
  const { data, error, refresh } = useApiObject('/api/short-address', { quiet: true });
  const lan = useApiObject('/api/lan-name', { quiet: true }).data;
  const [fire, node] = useToast();
  const [saving, setSaving] = React.useState(false);
  if (error && !data) return null;     // an older server, or not paired
  if (!data || !SHORT_ADDRESS_STATE[data.state]) return null;
  const st = SHORT_ADDRESS_STATE[data.state];
  const name = lan && lan.claimed && ['announced', 'held', 'taken', 'checking'].includes(lan.state)
    ? (lan.fqdn || `${lan.claimed}.local`) : null;
  const put = async (enabled) => {
    setSaving(true);
    try {
      const d = await apiFetch('/api/short-address', { method: 'PUT', body: JSON.stringify({ enabled }) });
      if (d && d.message) fire(d.message);
      refresh();
      try { ShareAddressStore.refresh(); } catch { /* the header catches up within a minute */ }
    } catch (e) {
      fire(`short address: ${apiErrorText(e)}`);
    } finally { setSaving(false); }
  };
  const retry = data.enabled && ['taken', 'no_permission', 'failed'].includes(data.state);
  return (
    <Card title="Short address"
          sub={`Lets browsers open this server without :${data.dashboard_port}. Links, rooms and the apps keep using :${data.dashboard_port}.`}>
      <div style={{ padding: '12px 16px', display: 'flex', flexDirection: 'column', gap: 8, fontSize: 13 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
          <span style={{ color: 'var(--fg-muted)', minWidth: 96 }}>short address</span>
          {data.state === 'on' && name
            ? <a className="mono" href={`http://${name}`} style={{ color: 'var(--brand-ink)' }}>{name}</a>
            : null}
          <Pill tone={st.tone}>{st.word}</Pill>
          {admin && retry && (
            <Button icon="refresh-cw" disabled={saving} onClick={() => put(true)}>check again</Button>
          )}
        </div>
        {data.state !== 'on' && data.state !== 'off' && (
          <div style={{ color: 'var(--fg-muted)', paddingLeft: 108 }}>{data.message}</div>
        )}
        {data.state === 'on' && !name && (
          <div style={{ color: 'var(--fg-muted)', paddingLeft: 108 }}>
            No network name is announced: type this server’s address, without :{data.dashboard_port}.
          </div>
        )}
        {admin && (
          <label style={{ display: 'inline-flex', alignItems: 'center', gap: 8, color: 'var(--fg-muted)', paddingLeft: 108 }}>
            <input type="checkbox" checked={!!data.enabled} disabled={saving}
                   onChange={(e) => put(e.target.checked)}/>
            answer on port 80 and send browsers on to :{data.dashboard_port}
          </label>
        )}
        <div style={{ fontSize: 11, color: 'var(--fg-faint)' }}>
          port 80 only redirects: it serves nothing else, and only for this server’s own name or address
        </div>
      </div>
      {node}
    </Card>
  );
};

/* The AI engine's version, the line under Domovoi's own (the card with its
 * update is on Models). */
const AiEngineLine = () => {
  const { data } = useApiObject('/api/models/installed', { quiet: true, refetchOnAuth: true });
  const words = window.aiEngineWords ? window.aiEngineWords(data) : null;
  if (!words) return null;
  return (
    <React.Fragment>
      <div className="label">AI engine</div>
      <div className="version-ai-engine mono">{words.value}</div>
    </React.Fragment>
  );
};

/* About & updates (Settings → System): what Domovoi is, then the version
 * it runs and its updates (VersionSection, Configuration's until
 * 2026-10-21). The version answers a paired device or an admin; anyone
 * else is told how to see it instead of being asked to pair on arrival. */
const AboutPanel = () => {
  const [, force] = React.useReducer((n) => n + 1, 0);
  React.useEffect(() => {
    try { return Auth.subscribe(force); } catch { return undefined; }
  }, []);
  let household = false;
  try {
    const st = Auth.status;
    household = !!(Auth.isPaired() || Auth.isLoggedIn() || (st && (st.authenticated || st.setup_complete === false)));
  } catch { household = false; }
  const KitUpdateCard = window.OfflineKitUpdateCard;
  return (
    <>
      <AboutCard/>
      <AdminResetHistory/>
      <div data-settings-mark="updates">
        {/* Home's Update lands on the card itself (VersionSection runs its one update action). */}
        <div data-settings-mark="update-now"/>
        {household ? <VersionSection/> : (
          <Card title="Version and updates" padded>
            <div style={{ fontSize: 13, color: 'var(--fg-muted)' }}>
              Pair this browser or sign in as the admin to see the version Domovoi runs and its updates.
            </div>
          </Card>
        )}
      </div>
      {/* offline_kit.jsx registers it (1.5.0): a house with no internet
          updates from a newer kit's stick. */}
      {KitUpdateCard && <div data-settings-mark="offline-update"><KitUpdateCard/></div>}
    </>
  );
};

/* ---- Devices + queue access -------------------------------------- */
/*
 * Two jobs on one panel because they're the same subject from both ends:
 * what this browser calls itself, and which devices the household lets
 * touch a room's play queue.
 *
 * The device name is what a room queue's "added by" tag shows. It's seeded
 * from the user agent on first contact and editable here; renaming relabels
 * this device's existing queue entries (the queue read prefers the live
 * name), and can't be used to dodge a block, which matches the id too.
 *
 * `onRenamed` is DevicesPanel's refresh of the shared /api/devices list:
 * the Known-devices table and both access pickers read this device's name
 * from it, and nothing pushes the change (there is no devices channel on
 * the state bus), so the PATCH has to be followed by a re-fetch (F-008).
 */
const ThisDeviceCard = ({ fire, onRenamed }) => {
  const deviceId = DeviceIdentity.id();
  const [draft, setDraft] = React.useState('');
  const [saving, setSaving] = React.useState(false);
  const [serverName, setServerName] = React.useState(DeviceIdentity.name());

  // Register (idempotent) so the row exists even if this is the first page
  // the user lands on, then show whatever name the server has.
  React.useEffect(() => {
    let alive = true;
    DeviceIdentity.register().then((row) => {
      if (alive && row && row.name) { setServerName(row.name); setDraft(row.name); }
    });
    return () => { alive = false; };
  }, []);
  React.useEffect(() => { if (serverName && !draft) setDraft(serverName); }, [serverName]);

  const save = async () => {
    const name = draft.trim();
    if (!name) { fire('name can’t be blank'); return; }
    setSaving(true);
    try {
      const row = await DeviceIdentity.rename(name);
      setServerName(row?.name || name);
      fire(`this device is now “${row?.name || name}”`);
      if (onRenamed) onRenamed();
    } catch (e) {
      fire(`rename failed: ${apiErrorText(e)}`);
    } finally { setSaving(false); }
  };

  const dirty = draft.trim() && draft.trim() !== (serverName || '');
  return (
    <Card title="This device"
          sub="The name a room queue shows next to anything you add from here.">
      <div style={{ padding: '12px 16px', display: 'flex', alignItems: 'center',
                    gap: 10, flexWrap: 'wrap' }}>
        <input value={draft} onChange={(e) => setDraft(e.target.value)}
               onKeyDown={(e) => { if (e.key === 'Enter' && dirty) save(); }}
               placeholder={DeviceIdentity.suggestedName()} maxLength={60}
               style={{ font: 'inherit', fontSize: 13, height: 30, flex: '1 1 240px',
                        padding: '0 10px', borderRadius: 'var(--r-sm)',
                        border: '1px solid var(--border)', background: 'var(--card)',
                        color: 'var(--fg)' }}/>
        <Button variant="primary" icon="check" disabled={!dirty || saving} onClick={save}>
          {saving ? 'saving…' : 'rename'}
        </Button>
      </div>
      <div style={{ padding: '0 16px 14px', fontSize: 11, color: 'var(--fg-faint)' }}>
        <span className="mono">{deviceId}</span>
        {' — this browser’s id, also used for podcast and video resume positions.'}
      </div>
      <ThisDeviceOwnerLine/>
    </Card>
  );
};

/* Whose this browser is ("this is me" on a person's People page, V035):
 * what plays here counts as theirs. Changed on the People page. */
const ThisDeviceOwnerLine = () => {
  const read = () => {
    try { return DeviceIdentity.owner ? DeviceIdentity.owner() : null; } catch { return null; }
  };
  const [owner, setOwner] = React.useState(read);
  const shared = useSharedScreen();
  React.useEffect(() => {
    let off = null;
    try { if (DeviceIdentity.subscribeOwner) off = DeviceIdentity.subscribeOwner(() => setOwner(read())); } catch {}
    return () => { if (off) off(); };
  }, []);
  return (
    <div style={{ padding: '0 16px 14px', fontSize: 12, color: 'var(--fg-muted)' }}>
      {shared ? 'A shared screen: it isn’t anyone’s, and what plays here counts for the whole household.'
        : owner ? <>This browser is <strong style={{ color: 'var(--fg)' }}>{owner.name}</strong>’s: what plays here counts as theirs. Change it on <a href="#settings/people">People</a>.</>
        : <>This browser isn’t anyone’s: what plays here counts for the whole household. To make it yours, open your name on <a href="#settings/people">People</a> and press “this is me”.</>}
    </div>
  );
};

const QueueAccessCard = ({ fire, deviceList }) => {
  const { items: devices, loading: devicesLoading, refresh: refreshDevices } = deviceList;
  const { items: blocks, loading: blocksLoading, refresh: refreshBlocks } =
    useApiList('/api/music/queue-blocks');
  const { items: nowPlaying } = useApiList('/api/music/now-playing',
                                           { eventTypes: ['music.now_playing.changed'] });
  const rooms = nowPlaying.map((np) => np.room_id);

  const [pick, setPick] = React.useState('');     // device_id
  const [room, setRoom] = React.useState('');     // '' = every room
  const [note, setNote] = React.useState('');
  const [busy, setBusy] = React.useState(false);
  const [sharing, setSharing] = React.useState(null);   // device_id mid-toggle
  // Whose each device is (V035): an admin sets any device's person here;
  // a device says "this is me" itself on the People page.
  const [owning, setOwning] = React.useState(null);     // device_id mid-change
  const { items: peopleRoster } = useApiList('/api/people', { quiet: true });
  // Every owner change AWAY from a person warns first (owner decision
  // 2026-11-30): that person's private chats and personal things are
  // hidden on the device, and an admin sign-in on it ends. A first person
  // for a device that is nobody's doesn't ask.
  const [ownerMove, setOwnerMove] = React.useState(null);   // { d, personId }
  const setOwnerOf = async (d, personId, confirmed = false) => {
    if (!confirmed && d.owner_person_id != null && d.owner_person_id !== personId) {
      setOwnerMove({ d, personId });
      return;
    }
    setOwning(d.device_id);
    try {
      await apiPut(`/api/devices/${encodeURIComponent(d.device_id)}/person`, { person_id: personId });
      const who = personId == null ? null : (peopleRoster.find((p) => p.id === personId) || {}).name;
      fire(who ? `${d.name} is ${who}’s now` : `${d.name} isn’t anyone’s now`);
      refreshDevices();
      if (d.device_id === DeviceIdentity.id()) {
        // This browser itself: the former owner's things, and admin, go.
        if (d.owner_person_id != null && window.claimBlockingReload) {
          window.claimBlockingReload(d.owner_person_name);
          return;
        }
        if (DeviceIdentity.refresh) DeviceIdentity.refresh();
      }
    } catch (e) {
      reportMutationFailure(fire, 'change', e);
    } finally { setOwning(null); }
  };

  /* Shared screen (V014): Home shows a device marked here without anyone's
   * personal content — calendar titles become "busy", reminders show their
   * room, problems shrink to one line. Admin-only on the server, so the
   * tablet itself can't switch it off. When the row is THIS browser, it
   * re-reads its own record so its Home follows at once. */
  const setShared = async (d, on) => {
    setSharing(d.device_id);
    try {
      await apiPatch(`/api/devices/${encodeURIComponent(d.device_id)}/shared-screen`,
                     { shared_screen: on });
      fire(on ? `${d.name} is now a shared screen` : `${d.name} is a personal device again`);
      refreshDevices();
      if (d.device_id === DeviceIdentity.id() && DeviceIdentity.refresh) DeviceIdentity.refresh();
    } catch (e) {
      reportMutationFailure(fire, 'shared screen', e);
    } finally { setSharing(null); }
  };

  const addBlock = async () => {
    const device = devices.find((d) => d.device_id === pick);
    if (!device) { fire('pick a device to block'); return; }
    setBusy(true);
    try {
      // Send BOTH id and name: the id survives a rename, the name survives a
      // reinstall. The server matches either.
      await apiPost('/api/music/queue-blocks', {
        device_id: device.device_id,
        device_name: device.name,
        room_id: room || null,
        note: note.trim() || null,
      });
      fire(`blocked ${device.name} from ${room || 'every room'}`);
      setPick(''); setNote('');
      refreshBlocks();
    } catch (e) {
      fire(e.status === 409
        ? 'that device is already blocked there'
        : `block failed: ${apiErrorText(e)}`);
    } finally { setBusy(false); }
  };

  const removeBlock = async (b) => {
    try {
      await apiDelete(`/api/music/queue-blocks/${b.id}`);
      fire('block removed');
      refreshBlocks();
    } catch (e) {
      fire(`remove failed: ${apiErrorText(e)}`);
    }
  };

  const selectStyle = {
    font: 'inherit', fontSize: 13, height: 30, padding: '0 8px',
    borderRadius: 'var(--r-sm)', border: '1px solid var(--border)',
    background: 'var(--card)', color: 'var(--fg)',
  };

  return (
    <>
      <Card title="Queue access"
            sub="Stop a device from editing a room's play queue — one room, or all of them.">
        {/* Said plainly, because the control is easy to over-trust: a
            block is applied where the dashboard and the app ask — it is
            household policy about those surfaces, not a boundary around
            the room's queue. ADD-3: the core's own queue routes now want
            a household credential, so a blocked device can no longer
            simply talk past the dashboard; it still can't be called a
            defence against someone determined on the LAN. */}
        <div style={{ padding: '10px 16px', display: 'flex', gap: 8, alignItems: 'flex-start',
                      borderBottom: '1px solid var(--border-soft)', background: 'var(--sunken)' }}>
          <Icon name="info" size={13}/>
          <span style={{ fontSize: 11, color: 'var(--fg-muted)', lineHeight: 1.5 }}>
            Blocks apply to the dashboard and the app: those are the surfaces
            that ask who is editing, and a device tells the server who it is.
            This reliably keeps a known device out of a queue; it isn’t a
            defence against someone determined to get in. Changing blocks
            needs admin — so it can’t be undone from the device it was
            applied to.
          </span>
        </div>

        <div style={{ padding: '12px 16px', display: 'flex', gap: 8, alignItems: 'center',
                      flexWrap: 'wrap' }}>
          <select value={pick} onChange={(e) => setPick(e.target.value)} style={selectStyle}>
            <option value="">
              {devicesLoading ? 'loading devices…' : 'pick a device…'}
            </option>
            {devices.map((d) => (
              <option key={d.device_id} value={d.device_id}>
                {d.name} ({d.device_id})
              </option>
            ))}
          </select>
          <select value={room} onChange={(e) => setRoom(e.target.value)} style={selectStyle}>
            <option value="">every room</option>
            {rooms.map((r) => <option key={r} value={r}>{r}</option>)}
          </select>
          <input value={note} onChange={(e) => setNote(e.target.value)}
                 placeholder="why (optional)" maxLength={200}
                 style={{ ...selectStyle, flex: '1 1 160px' }}/>
          <Button variant="primary" icon="lock" disabled={busy || !pick} onClick={addBlock}>
            block
          </Button>
        </div>

        {blocksLoading && blocks.length === 0 ? (
          <div style={{ padding: 20, fontSize: 12, color: 'var(--fg-muted)' }}>loading blocks…</div>
        ) : blocks.length === 0 ? (
          <div style={{ padding: '4px 16px 16px', fontSize: 12, color: 'var(--fg-muted)' }}>
            No blocks — every device may edit every queue.
          </div>
        ) : (
          <table className="tbl">
            <thead><tr>
              <th>device</th><th>scope</th><th>why</th><th>added</th><th className="actions"></th>
            </tr></thead>
            <tbody>
              {blocks.map((b) => (
                <tr key={b.id}>
                  <td>
                    <div style={{ fontWeight: 500 }}>{b.device_name || '—'}</div>
                    {b.device_id && (
                      <div className="mono" style={{ fontSize: 10, color: 'var(--fg-faint)' }}>
                        {b.device_id}
                      </div>
                    )}
                  </td>
                  <td>
                    {b.room_id
                      ? <Pill tone="idle">{b.room_id}</Pill>
                      : <Pill tone="warn">every room</Pill>}
                  </td>
                  <td style={{ fontSize: 12, color: 'var(--fg-muted)' }}>{b.note || '—'}</td>
                  <td className="mono">{b.created_at ? relTime(b.created_at) : '—'}</td>
                  <td className="actions">
                    <Button icon="x" onClick={() => removeBlock(b)}>unblock</Button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Card>

      <Card title={`Known devices (${devices.length})`}
            sub="Browsers and phones that have introduced themselves, most recent first. Mark a tablet the whole house uses as a shared screen and Home and the page list leave personal content off it: a courtesy for the kitchen, not a lock (the same things are readable without a credential). Person is whose a device is: what plays on it counts as theirs (a device says so itself on its owner’s People page; here an admin can set any).">
        {devicesLoading && devices.length === 0 ? (
          <div style={{ padding: 20, fontSize: 12, color: 'var(--fg-muted)' }}>loading…</div>
        ) : devices.length === 0 ? (
          <div style={{ padding: '12px 16px', fontSize: 12, color: 'var(--fg-muted)' }}>
            Nothing yet. A browser or phone registers itself the first time it
            loads the dashboard.
          </div>
        ) : (
          <table className="tbl">
            <thead><tr>
              <th>name</th><th>id</th><th>platform</th><th>last seen</th><th>person</th><th>shared screen</th>
            </tr></thead>
            <tbody>
              {devices.map((d) => (
                <tr key={d.device_id}>
                  <td style={{ fontWeight: 500 }}>
                    {d.name}
                    {d.device_id === DeviceIdentity.id() && (
                      <span style={{ marginLeft: 6 }}><Pill tone="ok">this one</Pill></span>
                    )}
                  </td>
                  <td className="mono" style={{ fontSize: 11 }}>{d.device_id}</td>
                  <td className="mono" style={{ fontSize: 11 }}>{d.platform || '—'}</td>
                  <td className="mono">{d.last_seen_at ? relTime(d.last_seen_at) : '—'}</td>
                  <td>
                    {d.shared_screen ? <span style={{ fontSize: 12, color: 'var(--fg-faint)' }}>nobody</span> : (
                      <select value={d.owner_person_id ?? ''} disabled={owning === d.device_id}
                              onChange={(e) => setOwnerOf(d, e.target.value === '' ? null : Number(e.target.value))}
                              aria-label={`${d.name}: whose it is`}
                              style={{ font: 'inherit', fontSize: 12, height: 28, borderRadius: 'var(--r-sm)',
                                       border: '1px solid var(--border)', background: 'var(--card)', color: 'var(--fg)' }}>
                        <option value="">nobody</option>
                        {(peopleRoster || []).map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
                      </select>
                    )}
                  </td>
                  <td>
                    <input type="checkbox" name="shared-screen"
                           checked={!!d.shared_screen} disabled={sharing === d.device_id}
                           onChange={(e) => setShared(d, e.target.checked)}
                           title={d.shared_screen
                             ? 'shared screen — Home shows no personal content here'
                             : 'mark as a shared screen'}
                           aria-label={`${d.name}: shared screen`}
                           style={{ width: 16, height: 16, cursor: 'pointer' }}/>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        <div style={{ padding: '10px 16px', display: 'flex', justifyContent: 'flex-end' }}>
          <Button icon="refresh-cw" onClick={() => { refreshDevices(); refreshBlocks(); }}>
            refresh
          </Button>
        </div>
      </Card>

      {ownerMove && (() => {
        const { d, personId } = ownerMove;
        const was = d.owner_person_name || 'its person';
        const noun = String(d.platform || '').toLowerCase() === 'browser' ? 'browser' : 'phone';
        const go = () => { setOwnerMove(null); setOwnerOf(d, personId, true); };
        return (
          <PeopleChoiceDialog title={`${d.name}: whose it is`} icon="user-x" onCancel={() => setOwnerMove(null)}
                              actions={<Button variant="primary" icon="user-x" onClick={go}>Continue</Button>}>
            {`This ${noun} will stop being ${was}’s. ${was}’s private chats and other personal things will be hidden on it until ${was} claims it again. An admin sign-in on it ends too. Continue?`}
          </PeopleChoiceDialog>
        );
      })()}
      {/* "This phone has earlier chats under an old id. Move them to it." */}
      {window.DeviceMovesCard && <window.DeviceMovesCard fire={fire} devices={devices}/>}
    </>
  );
};

/* Guests: phones and browsers with no household credential (owner decision
 * 2026-10-10). A guest may change the queue of a room that is playing and
 * pause / resume / skip / go back there, "until they get banned by someone
 * with admin privileges". Guests never register, so the server keeps its
 * own short list of the guests that did something (the core records each
 * guest action it lets through) and an admin bans from it. A ban covers
 * the guest's device id OR its address, every room, queue and transport;
 * it never touches a paired device or a signed-in admin. Every call here
 * is admin-only on the server. */
const GuestAccessCard = ({ fire }) => {
  const { items: guests, loading: guestsLoading, refresh: refreshGuests } =
    useApiList('/api/music/guests');
  const { items: bans, loading: bansLoading, refresh: refreshBans } =
    useApiList('/api/music/guest-bans');
  const [busy, setBusy] = React.useState(null);   // the row mid-request

  const refreshAll = () => { refreshGuests(); refreshBans(); };

  const ban = async (g) => {
    setBusy(`${g.device_id}|${g.source}`);
    try {
      await apiPost('/api/music/guest-bans', {
        device_id: g.device_id || null, source: g.source || null,
      });
      fire('guest banned — no queue changes or playback controls in any room');
      refreshAll();
    } catch (e) {
      if (e && e.status === 409) fire('that guest is already banned');
      else reportMutationFailure(fire, 'ban', e);
    } finally { setBusy(null); }
  };

  const unban = async (banId) => {
    setBusy(`ban-${banId}`);
    try {
      await apiDelete(`/api/music/guest-bans/${banId}`);
      fire('ban lifted');
      refreshAll();
    } catch (e) {
      reportMutationFailure(fire, 'unban', e);
    } finally { setBusy(null); }
  };

  const agent = (ua) => {
    if (!ua) return '—';
    const browser = /Edg\//.test(ua) ? 'Edge' : /Firefox\//.test(ua) ? 'Firefox'
      : /Chrome\//.test(ua) ? 'Chrome' : /Safari\//.test(ua) ? 'Safari' : null;
    const os = /Android/.test(ua) ? 'Android' : /iPhone|iPad|iPod/.test(ua) ? 'iOS'
      : /Windows/.test(ua) ? 'Windows' : /Mac OS X/.test(ua) ? 'macOS'
      : /Linux/.test(ua) ? 'Linux' : null;
    return browser || os ? [browser, os].filter(Boolean).join(' on ') : ua.slice(0, 40);
  };

  return (
    <Card title="Guests"
          sub="Phones and browsers that aren't paired can change the queue of a room that's playing, and pause, resume, skip or go back there. Ban one here.">
      {/* Said plainly, like the queue blocks above: a guest is known only
          by what its browser says and by its address on the Wi-Fi. */}
      <div style={{ padding: '10px 16px', display: 'flex', gap: 8, alignItems: 'flex-start',
                    borderBottom: '1px solid var(--border-soft)', background: 'var(--sunken)' }}>
        <Icon name="info" size={13}/>
        <span style={{ fontSize: 11, color: 'var(--fg-muted)', lineHeight: 1.5 }}>
          A ban matches the id the guest’s browser sends or its address on your
          network, so it keeps a known phone out — a cleared browser is caught
          by its address for as long as the network gives it the same one. It
          isn’t a defence against someone determined: the household device
          token is the real key. Paired devices and admins are never affected.
          To turn guest access off altogether, use Settings → Advanced → Security.
        </span>
      </div>

      <div className="label" style={{ padding: '12px 16px 4px' }}>seen in the last week</div>
      {guestsLoading && guests.length === 0 ? (
        <div style={{ padding: '4px 16px 12px', fontSize: 12, color: 'var(--fg-muted)' }}>loading…</div>
      ) : guests.length === 0 ? (
        <div style={{ padding: '4px 16px 12px', fontSize: 12, color: 'var(--fg-muted)' }}>
          No guest has changed the music this week.
        </div>
      ) : (
        <table className="tbl">
          <thead><tr>
            <th>guest</th><th>browser</th><th>last did</th><th>seen</th><th className="actions"></th>
          </tr></thead>
          <tbody>
            {guests.map((g) => {
              const key = `${g.device_id}|${g.source}`;
              return (
                <tr key={key}>
                  <td>
                    <div className="mono" style={{ fontSize: 11 }}>{g.device_id || 'no id sent'}</div>
                    <div className="mono" style={{ fontSize: 10, color: 'var(--fg-faint)' }}>{g.source}</div>
                  </td>
                  <td style={{ fontSize: 12, color: 'var(--fg-muted)' }} title={g.user_agent || ''}>
                    {agent(g.user_agent)}
                  </td>
                  <td style={{ fontSize: 12 }}>
                    {g.last_action || '—'}{g.room_id ? <span style={{ color: 'var(--fg-muted)' }}> · {g.room_id}</span> : null}
                  </td>
                  <td className="mono">{g.last_seen ? relTime(g.last_seen) : '—'}</td>
                  <td className="actions">
                    {g.ban_id != null
                      ? <Button icon="undo-2" disabled={busy === `ban-${g.ban_id}`}
                                onClick={() => unban(g.ban_id)}>unban</Button>
                      : <Button icon="user-x" disabled={busy === key}
                                onClick={() => ban(g)}>ban</Button>}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}

      <div className="label" style={{ padding: '12px 16px 4px' }}>bans</div>
      {bansLoading && bans.length === 0 ? (
        <div style={{ padding: '4px 16px 16px', fontSize: 12, color: 'var(--fg-muted)' }}>loading…</div>
      ) : bans.length === 0 ? (
        <div style={{ padding: '4px 16px 16px', fontSize: 12, color: 'var(--fg-muted)' }}>
          No guest is banned.
        </div>
      ) : (
        <table className="tbl">
          <thead><tr>
            <th>id</th><th>address</th><th>why</th><th>since</th><th className="actions"></th>
          </tr></thead>
          <tbody>
            {bans.map((b) => (
              <tr key={b.id}>
                <td className="mono" style={{ fontSize: 11 }}>{b.device_id || '—'}</td>
                <td className="mono" style={{ fontSize: 11 }}>{b.source || '—'}</td>
                <td style={{ fontSize: 12, color: 'var(--fg-muted)' }}>{b.note || '—'}</td>
                <td className="mono">{b.created_at ? relTime(b.created_at) : '—'}</td>
                <td className="actions">
                  <Button icon="undo-2" disabled={busy === `ban-${b.id}`}
                          onClick={() => unban(b.id)}>unban</Button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Card>
  );
};

/* Files access — the Files surface is open on the LAN (browse, download,
 * upload, move, import; only delete needs admin), so this is the control
 * that takes WRITES away from one device without making every phone sign
 * in. Same device model and the same honesty note as the queue blocks. */
const FilesAccessCard = ({ fire, deviceList }) => {
  const { items: devices, loading: devicesLoading } = deviceList;
  const { items: blocks, loading: blocksLoading, refresh: refreshBlocks } =
    useApiList('/api/files/device-blocks');

  const [pick, setPick] = React.useState('');     // device_id
  const [note, setNote] = React.useState('');
  const [busy, setBusy] = React.useState(false);

  const addBlock = async () => {
    const device = devices.find((d) => d.device_id === pick);
    if (!device) { fire('pick a device to block'); return; }
    setBusy(true);
    try {
      // Both id and name, like the queue blocks: the id survives a rename,
      // the name survives a reinstall. The server matches either.
      await apiPost('/api/files/device-blocks', {
        device_id: device.device_id,
        device_name: device.name,
        note: note.trim() || null,
      });
      fire(`${device.name} can no longer change files`);
      setPick(''); setNote('');
      refreshBlocks();
    } catch (e) {
      fire(e.status === 409
        ? 'that device is already blocked'
        : `block failed: ${apiErrorText(e)}`);
    } finally { setBusy(false); }
  };

  const removeBlock = async (b) => {
    try {
      await apiDelete(`/api/files/device-blocks/${b.id}`);
      fire('block removed');
      refreshBlocks();
    } catch (e) {
      fire(`remove failed: ${apiErrorText(e)}`);
    }
  };

  const selectStyle = {
    font: 'inherit', fontSize: 13, height: 30, padding: '0 8px',
    borderRadius: 'var(--r-sm)', border: '1px solid var(--border)',
    background: 'var(--card)', color: 'var(--fg)',
  };

  // The subtitle is not a list of buttons. A list goes stale the moment
  // the block reaches one more of them, and this one did: saving a
  // document is refused too. It says what the block DOES.
  return (
    <Card title="Files access"
          sub="Stop a device from changing anything in the libraries — saving a document, uploading, moving, importing. It can still browse and download; deleting always needs admin.">
      <div style={{ padding: '10px 16px', display: 'flex', gap: 8, alignItems: 'flex-start',
                    borderBottom: '1px solid var(--border-soft)', background: 'var(--sunken)' }}>
        <Icon name="info" size={13}/>
        <span style={{ fontSize: 11, color: 'var(--fg-muted)', lineHeight: 1.5 }}>
          Same caveat as queue access: blocks apply to the dashboard and the
          app, and a device tells the server who it is. This reliably keeps a
          known device from filling the libraries; it isn’t a defence against
          someone determined. Changing blocks needs admin.
        </span>
      </div>

      <div style={{ padding: '12px 16px', display: 'flex', gap: 8, alignItems: 'center',
                    flexWrap: 'wrap' }}>
        <select value={pick} onChange={(e) => setPick(e.target.value)} style={selectStyle}>
          <option value="">
            {devicesLoading ? 'loading devices…' : 'pick a device…'}
          </option>
          {devices.map((d) => (
            <option key={d.device_id} value={d.device_id}>
              {d.name} ({d.device_id})
            </option>
          ))}
        </select>
        <input value={note} onChange={(e) => setNote(e.target.value)}
               placeholder="why (optional)" maxLength={200}
               style={{ ...selectStyle, flex: '1 1 160px' }}/>
        <Button variant="primary" icon="lock" disabled={busy || !pick} onClick={addBlock}>
          block
        </Button>
      </div>

      {blocksLoading && blocks.length === 0 ? (
        <div style={{ padding: 20, fontSize: 12, color: 'var(--fg-muted)' }}>loading blocks…</div>
      ) : blocks.length === 0 ? (
        <div style={{ padding: '4px 16px 16px', fontSize: 12, color: 'var(--fg-muted)' }}>
          No blocks — every device may upload, move and import.
        </div>
      ) : (
        <table className="tbl">
          <thead><tr>
            <th>device</th><th>why</th><th>added</th><th className="actions"></th>
          </tr></thead>
          <tbody>
            {blocks.map((b) => (
              <tr key={b.id}>
                <td>
                  <div style={{ fontWeight: 500 }}>{b.device_name || '—'}</div>
                  {b.device_id && (
                    <div className="mono" style={{ fontSize: 10, color: 'var(--fg-faint)' }}>
                      {b.device_id}
                    </div>
                  )}
                </td>
                <td style={{ fontSize: 12, color: 'var(--fg-muted)' }}>{b.note || '—'}</td>
                <td className="mono">{b.created_at ? relTime(b.created_at) : '—'}</td>
                <td className="actions">
                  <Button icon="x" onClick={() => removeBlock(b)}>unblock</Button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Card>
  );
};

/* Set a custom household token.
 *
 * NOT DeleteConfirmDialog: that component is a confirm, not a form — its
 * `busy` flag is the only way to disable the confirm button and it also
 * disables Cancel and the backdrop, its in-flight label is hard-coded
 * "Deleting…", and its confirm button is unconditionally danger-red. The
 * house idiom for "a modal with one field and a primary action" is the
 * cal-modal family in styles.css, of which PairModal (components.jsx) is
 * the twin. Zero new CSS. */
const SetTokenDialog = ({ open, onCancel, onSave, busy, error }) => {
  const [value, setValue] = React.useState('');
  // The value a server refusal belongs to. The error is the card's state
  // and nothing clears it until the next submit, so without this the red
  // line stays pinned under the field describing a token the person has
  // already typed over.
  const [rejected, setRejected] = React.useState(null);
  React.useEffect(() => { if (open) { setValue(''); setRejected(null); } }, [open]);
  if (!open) return null;
  const stored = value.trim();
  const tooShort = stored.length < 12;
  const submit = () => { if (!tooShort && !busy) { setRejected(stored); onSave(stored); } };
  /* WHICH RULE will match this token, live as it is typed.
   *
   * The server accepts the exact stored value always, and its canonical
   * form (normalize_device_token) only when the stored token IS its own
   * canonical form. `normalize` lowercases and collapses every run of
   * spaces/underscores/hyphens to one hyphen, so `$$bills_yall-market!!1999`
   * is NOT canonical: it is matched character for character, and the same
   * token with the underscore typed as a hyphen is refused with nothing on
   * screen to explain why. That refusal is correct and must not change —
   * what must not happen is springing it on the person who set it.
   *
   * Auth.normalizeDeviceToken is the same function as the server's
   * (domovoi/admin_auth.normalize_device_token) and the two are held to
   * each other character for character by
   * test_web_settings_household_token.py: a disagreement here would make
   * this line lie about how the token behaves, which is worse than saying
   * nothing. `null` = auth.js is not on the page at all (a JSX harness
   * loading components.jsx alone) — then say nothing rather than guess. */
  const forgiving = (() => {
    if (!stored) return null;
    try { return Auth.normalizeDeviceToken(stored) === stored; } catch { return null; }
  })();
  return (
    <div className="cal-modal-bg" onClick={busy ? undefined : onCancel}>
      <div className="cal-modal" role="dialog" aria-modal="true"
           aria-label="Set a custom household token" onClick={(e) => e.stopPropagation()}>
        <div className="cal-modal-head">
          <div className="ttl">Set a custom household token</div>
          <IconButton name="x" aria-label="close" title="close" onClick={onCancel}/>
        </div>
        <div className="cal-modal-body">
          <div style={{ fontSize: 12, color: 'var(--fg-muted)', lineHeight: 1.5 }}>
            Replace the current household token with one of your own. At
            least 12 characters — letters, numbers, punctuation and spaces
            all work.
          </div>
          <div className="field">
            <label>new household token</label>
            <input className="cal-inp mono" value={value} autoFocus
                   placeholder="at least 12 characters"
                   data-testid="set-token-input"
                   onChange={(e) => setValue(e.target.value)}
                   onKeyDown={(e) => { if (e.key === 'Enter') submit(); }}/>
            {/* The counter counts the STORED form: outer whitespace is
                trimmed before it is saved, so it must be trimmed here too
                or the count lies about whether the button will unlock. */}
            <div className="hint">{stored.length} characters.</div>
            {/* Never blocks Save — it is what the token will DO, not a
                complaint about it. */}
            {forgiving !== null && (
              <div className="hint" data-testid="set-token-rule">
                {forgiving
                  ? 'Typing this back is forgiving — capitals, spaces and underscores all match.'
                  : 'This one must be typed exactly, character for character.'}
              </div>
            )}
          </div>
          {error && stored === rejected && <div className="err">{error}</div>}
          <div style={{ fontSize: 11, color: 'var(--fg-faint)', lineHeight: 1.5 }}>
            A token you chose is easier to remember and easier to guess.
            Domovoi slows down repeated wrong guesses from the same device,
            but it will not stop you picking something short or obvious.
          </div>
          <div style={{ fontSize: 11, color: 'var(--fg-faint)', lineHeight: 1.5 }}>
            Domovoi keeps this token in plain text so it can show it to you
            here, and it appears in the server's request log when the
            dashboard loads media. Do not reuse a password from anywhere else.
          </div>
          <div style={{ fontSize: 11, color: 'var(--fg-faint)', lineHeight: 1.5 }}>
            Saving replaces the current token: every other phone and browser
            in the household must be given the new one before it can change
            anything. This browser is re-paired automatically. If Domovoi
            has been updated but not restarted, restart it first: only a
            server running this version understands a token you chose.
          </div>
        </div>
        <div className="cal-modal-foot">
          <Button onClick={onCancel} disabled={busy}>Cancel</Button>
          <Button variant="primary" icon="key" disabled={tooShort || busy} onClick={submit}>
            {busy ? 'saving…' : 'Save token'}
          </Button>
        </div>
      </div>
    </div>
  );
};

/* ---- Household token (the device tier) ----------------------------
 * The one secret every household device presents (X-Device-Token) for
 * ordinary actions. Shown ONLY to the admin sign-in in this tab (the
 * Bearer; the server refuses the dashboard cookie alone since 2026-10-14)
 * because it is what a new phone or browser is enrolled with. A view-only
 * tab (the cookie, past the reload window) gets the card with "sign in
 * again" and no fetch; a viewer who is not signed in sees nothing here,
 * and nothing is fetched for them (a 401 on this GET would otherwise pop
 * the login modal at everyone who opens the tab).
 *
 * Copy hands it to the clipboard; Set… replaces it with one the admin
 * chose (SetTokenDialog above); Rotate mints a generated phrase. Both
 * writes re-pair THIS browser and tell the admin that every other device
 * must pair again. */
const HouseholdTokenCard = ({ fire }) => {
  const [, force] = React.useReducer((n) => n + 1, 0);
  React.useEffect(() => {
    if (typeof Auth === 'undefined') return;
    try { return Auth.subscribe(force); } catch { /* auth.js absent */ }
  }, []);
  // Ask the server once when nobody has probed yet, so a cookie session
  // (a reload while logged in) renders the card too.
  React.useEffect(() => {
    try { if (typeof Auth !== 'undefined' && !Auth.status) Auth.refreshStatus(); } catch {}
  }, []);

  let admin = false;
  // The token is read with the admin sign-in in this tab only (the
  // Bearer): since 2026-10-14 the server refuses the cookie alone, which
  // every other service on the box receives too. A view-only tab — a
  // reload past the reload window — shows the card and asks for the
  // sign-in rather than reading.
  let live = false;
  try {
    live = typeof Auth !== 'undefined' && Auth.isLoggedIn();
    admin = typeof Auth !== 'undefined'
      && (live || !!(Auth.status && Auth.status.authenticated));
  } catch {}

  const { data, error, refresh } = useApiObject(live ? '/api/auth/device-token' : null);
  const [rotating, setRotating] = React.useState(false);
  const [confirmOpen, setConfirmOpen] = React.useState(false);
  const [rotated, setRotated] = React.useState(false);
  const [setOpen, setSetOpen] = React.useState(false);
  const [saving, setSaving] = React.useState(false);
  const [setError, setSetError] = React.useState(null);

  if (!admin) return null;

  const token = data && data.token;
  const header = (data && data.header) || 'X-Device-Token';
  const thisPaired = (() => {
    // What is STORED: a wait the server set (auth.js) holds the token back
    // for a while without making it any less this browser's.
    try {
      const held = Auth.storedDeviceToken ? Auth.storedDeviceToken() : (Auth.deviceToken && Auth.deviceToken());
      return !!token && held === token;
    } catch { return false; }
  })();

  // copyToClipboard (components.jsx): plain http on the LAN has no
  // navigator.clipboard, so it falls back to the hidden-textarea copy.
  const copy = async () => {
    const ok = typeof copyToClipboard === 'function'
      ? await copyToClipboard(token)
      : await navigator.clipboard.writeText(token).then(() => true, () => false);
    fire(ok ? 'household token copied' : 'copy failed — select the token and copy it by hand');
  };

  const rotate = async () => {
    setConfirmOpen(false);
    setRotating(true);
    try {
      const out = await apiPost('/api/auth/device-token/rotate');
      if (out && out.token) {
        try { Auth.pair(out.token); } catch {}
        setRotated(true);
        fire('household token rotated — every other browser and phone must pair again');
      }
      refresh();
    } catch (e) {
      if (!isAuthFailure(e)) fire(`rotate failed: ${apiErrorText(e)}`);
    } finally { setRotating(false); }
  };

  const saveToken = async (value) => {
    setSetError(null);
    setSaving(true);
    try {
      const out = await apiPost('/api/auth/device-token', { token: value });
      if (out && out.token) {
        try { Auth.pair(out.token); } catch {}
        setRotated(true);
        setSetOpen(false);
        fire('household token set — every other browser and phone must pair again');
      }
      refresh();
    } catch (e) {
      // Inline, next to the field: the server's message is the actionable
      // one ("at least 12 characters"), and a toast would take it away
      // while the dialog is still standing.
      if (!isAuthFailure(e)) setSetError(apiErrorText(e));
    } finally { setSaving(false); }
  };

  return (
    <Card title="Household token"
          sub="What a phone or browser presents to prove it belongs to this household. Share it only with devices you own.">
      {!live ? (
        <div className="household-token-view-only"
             style={{ padding: '12px 16px', fontSize: 12, color: 'var(--fg-muted)',
                      display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
          <span style={{ flex: 1 }}>
            This tab is view only, and the household token is shown only to the
            admin sign-in. Sign in again to see or change it.
          </span>
          <Button variant="primary" icon="key"
                  onClick={() => { try { Auth.openModal(); } catch { /* auth.js absent */ } }}>
            sign in again
          </Button>
        </div>
      ) : error ? (
        <div style={{ padding: '12px 16px', fontSize: 12, color: 'var(--fg-muted)' }}>
          {error.status === 501
            ? 'Available once first-run admin setup is complete.'
            : `couldn't load the token: ${apiErrorText(error)}`}
        </div>
      ) : !token ? (
        <div style={{ padding: '12px 16px', fontSize: 12, color: 'var(--fg-muted)' }}>loading…</div>
      ) : (
        <>
          <div style={{ padding: '12px 16px', display: 'flex', alignItems: 'center',
                        gap: 10, flexWrap: 'wrap' }}>
            <code className="mono" data-testid="household-token"
                  style={{ fontSize: 13, padding: '6px 10px', borderRadius: 'var(--r-sm)',
                           border: '1px solid var(--border)', background: 'var(--sunken)',
                           userSelect: 'all', overflowWrap: 'anywhere', flex: '1 1 320px' }}>
              {token}
            </code>
            <Button icon="copy" onClick={copy}>copy</Button>
            <Button icon="key" disabled={saving} onClick={() => { setSetError(null); setSetOpen(true); }}>
              set…
            </Button>
            <Button icon="refresh-cw" disabled={rotating} onClick={() => setConfirmOpen(true)}>
              {rotating ? 'rotating…' : 'rotate'}
            </Button>
          </div>
          <div style={{ padding: '0 16px 14px', fontSize: 11, color: 'var(--fg-faint)', lineHeight: 1.5 }}>
            Sent as the <span className="mono">{header}</span> header. On a phone: Settings → Household → Phones & browsers → Household token.
            {thisPaired
              ? ' This browser is paired with it.'
              : ' This browser is not paired with it yet — log in again or paste it into the pairing prompt.'}
            {' '}<span className="mono">set…</span> replaces it with one you choose (12+ characters);
            {' '}<span className="mono">rotate</span> generates a new phrase.
            {rotated && ' Changed: the previous token no longer works anywhere.'}
          </div>
        </>
      )}
      <DeleteConfirmDialog open={confirmOpen} title="Rotate the household token?" icon="refresh-cw"
                           confirmLabel="Rotate" onCancel={() => setConfirmOpen(false)} onConfirm={rotate}>
        <div>
          Every phone and browser in the household will need the new token
          before it can change things again. This browser is re-paired
          automatically.
        </div>
      </DeleteConfirmDialog>
      <SetTokenDialog open={setOpen} busy={saving} error={setError}
                      onCancel={() => { setSetOpen(false); setSetError(null); }}
                      onSave={saveToken}/>
    </Card>
  );
};

/* This device's phone bar: the tabs along the bottom when this browser is
 * phone-width (components.jsx PhoneBarStore / phoneBarRoutes). Kept in
 * this browser only, so it needs no sign-in and touches nothing on the
 * server — which is why it is a tab of its own (Settings → App layout)
 * rather than a card under Devices, whose other cards ask an admin to
 * sign in. Home's "everything" grid links here. Offers what a launcher
 * may show on this screen (navItemsFor): plugin pages too, and on a shared
 * screen never the personal pages, whatever was saved. */
const PhoneBarCard = ({ fire }) => {
  const shared = useSharedScreen();
  const manifest = window.DomovoiPluginManifest || { plugins: [] };
  const ai = useAiFeatures();
  const items = navItemsFor(manifest, { shared, ai });
  const saved = usePhoneBar();
  const bar = phoneBarRoutes(items, saved);
  const byRoute = {};
  items.forEach((it) => { byRoute[it.route] = it; });
  const [unkept, setUnkept] = React.useState(false);
  const label = (r) => (byRoute[r] && byRoute[r].label) || r;
  const save = (next) => {
    if (next === bar) return;
    setUnkept(!PhoneBarStore.set(next));
  };
  const reset = () => {
    setUnkept(!PhoneBarStore.set(null));
    fire('phone bar back to home · music · videos · chat');
  };
  const glyph = (it) => (it && !it.core ? <PluginNavIcon src={it.iconSrc} srcDark={it.iconSrcDark}/> : <Icon name={(it && it.icon) || 'puzzle'} size={16}/>);
  const spare = items.filter((it) => !bar.includes(it.route));
  const full = bar.length >= PHONE_BAR_MAX;
  return (
    <Card title="Phone bar · this browser only"
          sub={`The tabs along the bottom of this browser at phone width, left to right. Home is always first; ${PHONE_BAR_MIN} to ${PHONE_BAR_MAX} tabs. Everything else is on Home's “everything” grid.`}>
      <div className="phone-bar-edit" style={{ padding: '8px 16px 4px' }}>
        {bar.map((r, i) => (
          <div key={r} className="phone-bar-row" data-route={r}
               style={{ display: 'flex', alignItems: 'center', gap: 10, minHeight: 44,
                        borderTop: i ? '1px solid var(--border-soft)' : 'none' }}>
            <span className="mono" style={{ width: 16, fontSize: 11, color: 'var(--fg-faint)' }}>{i + 1}</span>
            {glyph(byRoute[r])}
            <span style={{ flex: 1, minWidth: 0, fontSize: 13 }}>{label(r)}</span>
            {r === 'home' ? (
              <span style={{ fontSize: 11, color: 'var(--fg-faint)' }}>always first</span>
            ) : (
              <>
                <IconButton name="chevron-up" title={`move ${label(r)} left`} disabled={i <= 1}
                            onClick={() => save(phoneBarEdit(bar, 'left', r))}/>
                <IconButton name="chevron-down" title={`move ${label(r)} right`} disabled={i >= bar.length - 1}
                            onClick={() => save(phoneBarEdit(bar, 'right', r))}/>
                <IconButton name="x" aria-label={`take ${label(r)} off the bar`} title={`take ${label(r)} off the bar`} disabled={bar.length <= PHONE_BAR_MIN}
                            onClick={() => save(phoneBarEdit(bar, 'remove', r))}/>
              </>
            )}
          </div>
        ))}
      </div>
      {spare.length > 0 && (
        <div style={{ padding: '6px 16px 12px' }}>
          <div className="label" style={{ marginBottom: 6 }}>
            {full ? `the bar is full (${PHONE_BAR_MAX}) · take one off to add another` : 'add to the bar'}
          </div>
          <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
            {spare.map((it) => (
              <Button key={it.route} variant="secondary" icon="plus" disabled={full}
                      title={`add ${it.label} to the bar`}
                      onClick={() => save(phoneBarEdit(bar, 'add', it.route))}>
                {it.label}
              </Button>
            ))}
          </div>
        </div>
      )}
      <div style={{ padding: '0 16px 14px', display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
        <span className="mono phone-bar-preview" style={{ flex: 1, minWidth: 0, fontSize: 11, color: 'var(--fg-muted)' }}>
          {bar.map((r) => label(r).toLowerCase()).join(' · ')}
        </span>
        <Button variant="ghost" icon="rotate-ccw" disabled={saved == null} onClick={reset}>
          default
        </Button>
      </div>
      <div style={{ padding: '0 16px 14px', fontSize: 11, color: 'var(--fg-faint)' }}>
        {unkept
          ? 'This browser can’t keep it (private window or blocked storage): it lasts until you reload.'
          : 'Kept in this browser only — another phone keeps its own.'}
        {shared && ' A shared screen leaves people, chat, files and news off, whatever the bar says.'}
      </div>
    </Card>
  );
};

/* ---- Menu: the household's web sidebar (admin) -------------------------
 * Settings → System → App layout's first card. The menu every browser on
 * this Domovoi draws (sidebar, Home's "everything" grid, the phone strip's
 * rows): kept on the server (GET/PUT/DELETE /api/nav-layout,
 * web/backend/api/nav_layout.py), changed by an admin only, and pushed to
 * open dashboards when saved (nav_layout.changed, NavLayoutStore in
 * components.jsx). Optional: the default needs nothing, so the card shows
 * the menu and one "change the menu" button; the editor opens on that.
 * Edits are a draft with a live preview beside it until Save. Every control
 * is a button or a select, so the keyboard does everything. */
const NAV_LAYOUT_LABEL_MAX = 24;

const navLayoutLabelProblem = (label, max = NAV_LAYOUT_LABEL_MAX) => {
  const t = String(label || '').replace(/\s+/g, ' ').trim();
  if (!t) return 'give the group a name';
  if (t.length > max) return `at most ${max} characters`;
  if (/[<>]/.test(t)) return 'no < or > in a name';
  return null;
};

/* The sidebar as `layout` draws it on this screen (items: navItemsFor, so
 * the shared-screen and AI-off hiding apply), every group open. */
const NavLayoutPreview = ({ items, layout }) => {
  const tree = resolveNavTree(items, layout);
  const glyph = (it) => (it.core
    ? <Icon name={it.icon} size={16} className="ico"/>
    : <PluginNavIcon src={it.iconSrc} srcDark={it.iconSrcDark}/>);
  return (
    <div className="nav-layout-preview" aria-label="menu preview" role="group">
      <div className="label" style={{ marginBottom: 6 }}>preview</div>
      <div className="nav-layout-preview-box">
        <div className="nav-layout-preview-row brand">
          <DomovoiGlyph size={16}/><span className="lab">domovoi</span>
        </div>
        {tree.map((e) => (e.kind === 'item' ? (
          <div key={e.item.route} className="nav-layout-preview-row">{glyph(e.item)}<span className="lab">{e.item.label}</span></div>
        ) : (
          <div key={`g:${e.id}`} className="nav-layout-preview-group">
            <div className="nav-layout-preview-row head">
              <Icon name={e.icon} size={16} className="ico"/><span className="lab">{e.label}</span>
              <Icon name="chevron-down" size={14}/>
            </div>
            {e.items.map((it) => (
              <div key={it.route} className="nav-layout-preview-row sub">{glyph(it)}<span className="lab">{it.label}</span></div>
            ))}
          </div>
        )))}
      </div>
    </div>
  );
};

const NavLayoutCard = ({ fire }) => {
  const [, force] = React.useReducer((n) => n + 1, 0);
  React.useEffect(() => {
    if (typeof Auth === 'undefined') return undefined;
    try { return Auth.subscribe(force); } catch { return undefined; }
  }, []);
  const saved = useNavLayout();
  const shared = useSharedScreen();
  const ai = useAiFeatures();
  const manifest = window.DomovoiPluginManifest || { plugins: [] };
  // Every page this server has (nothing hidden: the layout is the house's),
  // and the ones this screen shows (the preview, as this browser draws it).
  const all = buildNavItems(manifest).filter((it) => !it.brandLink && !it.barOnly);
  const shown = navItemsFor(manifest, { shared, ai });
  const shownRoutes = new Set(shown.map((it) => it.route));
  const byRoute = {};
  all.forEach((it) => { byRoute[it.route] = it; });
  const limits = NavLayoutStore.limits() || {};
  const labelMax = limits.label_max || NAV_LAYOUT_LABEL_MAX;
  const maxGroups = limits.max_groups || 12;

  const [draft, setDraft] = React.useState(null);   // null = not editing
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState(null);
  const [confirmReset, setConfirmReset] = React.useState(false);
  const focusGroup = React.useRef(null);

  let canEdit = false;
  try {
    canEdit = typeof Auth !== 'undefined'
      && (Auth.isLoggedIn() || !!(Auth.status && Auth.status.setup_complete === false));
  } catch { /* auth.js absent */ }

  const startEditing = async () => {
    setError(null);
    if (!canEdit) {
      let ok = false;
      try { ok = await Auth.ensureLoggedIn(); } catch { ok = false; }
      if (!ok) return;
    }
    setDraft(navLayoutFull(all, saved));
  };
  const edit = (op, a) => setDraft((d) => navLayoutEdit(d, op, a));
  React.useEffect(() => {
    if (!focusGroup.current) return;
    const id = `nav-layout-name-${focusGroup.current}`;
    focusGroup.current = null;
    try {
      const el = document.getElementById(id);
      if (el) { el.focus(); el.select(); }
    } catch { /* no document (a test sandbox): nothing to focus */ }
  }, [draft]);

  const label = (r) => (byRoute[r] && byRoute[r].label) || r;
  const problems = draft ? draft.groups.map((g) => [g.id, navLayoutLabelProblem(g.label, labelMax)]).filter((x) => x[1]) : [];
  const dirty = draft && JSON.stringify(draft) !== JSON.stringify(navLayoutFull(all, saved));

  const save = async () => {
    if (!draft || problems.length) return;
    setBusy(true);
    setError(null);
    const body = {
      version: 1,
      groups: draft.groups.map((g) => ({ id: g.id, label: g.label.replace(/\s+/g, ' ').trim(), items: g.items })),
      top: draft.top,
      order: draft.order,
    };
    try {
      const out = await apiPut('/api/nav-layout', body);
      NavLayoutStore.set(out ? out.layout : body);
      setDraft(null);
      fire('menu saved for every browser on this Domovoi');
    } catch (e) {
      setError(mutationErrorText(e, 'Save'));
    } finally {
      setBusy(false);
    }
  };
  const reset = async () => {
    setConfirmReset(false);
    setBusy(true);
    setError(null);
    try {
      await apiDelete('/api/nav-layout');
      NavLayoutStore.set(null);
      setDraft(null);
      fire('menu back to the default for every browser');
    } catch (e) {
      setError(mutationErrorText(e, 'Reset', { kept: false }));
    } finally {
      setBusy(false);
    }
  };
  const addGroup = () => {
    const id = navGroupId(draft, 'new group');
    focusGroup.current = id;
    edit('add-group', { id, label: 'New group' });
  };

  const glyph = (it) => (it && !it.core
    ? <PluginNavIcon src={it.iconSrc} srcDark={it.iconSrcDark}/>
    : <Icon name={(it && it.icon) || 'puzzle'} size={16}/>);
  const fieldStyle = {
    font: 'inherit', fontSize: 13, height: 32, padding: '0 8px', borderRadius: 'var(--r-sm)',
    border: '1px solid var(--border)', background: 'var(--card)', color: 'var(--fg)',
  };
  // "move to": the top level or any group but the one it is in.
  const moveSelect = (route, here) => (
    <select aria-label={`move ${label(route)} to`} value="" style={{ ...fieldStyle, maxWidth: 150 }}
            onChange={(e) => {
              const v = e.target.value;
              if (!v) return;
              edit('move', { route, to: v === '__top' ? null : v });
            }}>
      <option value="">move to…</option>
      {here !== null && <option value="__top">top level</option>}
      {draft.groups.filter((g) => g.id !== here).map((g) => (
        <option key={g.id} value={g.id}>{(g.label || g.id).trim() || g.id}</option>
      ))}
    </select>
  );
  const pageRow = (route, here, i, n) => (
    <div key={route} className="nav-layout-row" data-route={route}>
      {glyph(byRoute[route])}
      <span className="nav-layout-name">
        {label(route)}
        {!shownRoutes.has(route) && <span className="nav-layout-note"> · hidden on this screen</span>}
      </span>
      <IconButton name="chevron-up" title={`move ${label(route)} up`} aria-label={`move ${label(route)} up`}
                  disabled={i <= 0} onClick={() => edit('up', { token: route })}/>
      <IconButton name="chevron-down" title={`move ${label(route)} down`} aria-label={`move ${label(route)} down`}
                  disabled={i >= n - 1} onClick={() => edit('down', { token: route })}/>
      {moveSelect(route, here)}
    </div>
  );

  const groupBlock = (g, i, n) => {
    const problem = navLayoutLabelProblem(g.label, labelMax);
    const name = (g.label || '').trim() || 'this group';
    return (
      <div key={`group:${g.id}`} className="nav-layout-group" data-group={g.id}>
        <div className="nav-layout-row head">
          <Icon name="folder" size={16}/>
          <input id={`nav-layout-name-${g.id}`} className="nav-layout-input" value={g.label}
                 maxLength={labelMax} aria-label={`name of the group ${name}`}
                 aria-invalid={problem ? 'true' : undefined}
                 onChange={(e) => edit('rename', { id: g.id, label: e.target.value })} style={fieldStyle}/>
          <IconButton name="chevron-up" title={`move ${name} up`} aria-label={`move the group ${name} up`}
                      disabled={i <= 0} onClick={() => edit('up', { token: `group:${g.id}` })}/>
          <IconButton name="chevron-down" title={`move ${name} down`} aria-label={`move the group ${name} down`}
                      disabled={i >= n - 1} onClick={() => edit('down', { token: `group:${g.id}` })}/>
          <IconButton name="trash-2" title={`delete ${name} (its pages go to the top level)`}
                      aria-label={`delete the group ${name}; its pages go to the top level`}
                      onClick={() => edit('delete-group', { id: g.id })}/>
        </div>
        {problem && <div className="nav-layout-problem" role="alert">{problem}</div>}
        <div className="nav-layout-group-items">
          {g.items.length
            ? g.items.map((r, j) => pageRow(r, g.id, j, g.items.length))
            : <div className="nav-layout-note" style={{ padding: '8px 0' }}>no pages yet · use “move to…” on a page to put it here (an empty group isn’t shown)</div>}
        </div>
      </div>
    );
  };

  const intro = 'This changes the menu for everyone using this Domovoi in a web browser. The phone app has its own layout in the app.';
  const status = saved ? 'custom menu' : 'default menu';

  if (!draft) {
    return (
      <Card title="Menu" sub={intro}>
        <div className="nav-layout-closed">
          <NavLayoutPreview items={shown} layout={saved}/>
          <div className="nav-layout-closed-side">
            <div className="nav-layout-status" style={{ fontSize: 13, fontWeight: 600 }}>{status}</div>
            <div style={{ fontSize: 12, color: 'var(--fg-muted)' }}>
              Nothing to do here unless you want to: rename the groups, add your own, or move pages
              between them. Home always stays at the top. Only an admin can change it.
            </div>
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
              <Button icon="pencil" onClick={startEditing}>change the menu</Button>
              {saved && canEdit && (
                <Button variant="ghost" icon="rotate-ccw" disabled={busy} onClick={() => setConfirmReset(true)}>
                  reset to default
                </Button>
              )}
            </div>
            {error && <div className="nav-layout-problem" role="alert">{error}</div>}
          </div>
        </div>
        <DeleteConfirmDialog open={confirmReset} title="Reset the menu to the default?" icon="rotate-ccw"
                             confirmLabel="Reset" busy={busy}
                             onCancel={() => setConfirmReset(false)} onConfirm={reset}>
          <div>Every browser on this Domovoi goes back to Home · Chat · Media · Tools · Plugins.</div>
        </DeleteConfirmDialog>
      </Card>
    );
  }

  const n = draft.order.length;
  return (
    <Card title="Menu" sub={intro}>
      <div className="nav-layout-edit">
        <div className="nav-layout-list" role="group" aria-label="menu editor">
          <div className="nav-layout-row fixed">
            <Icon name="house" size={16}/>
            <span className="nav-layout-name">Home</span>
            <span className="nav-layout-note">always at the top</span>
          </div>
          {draft.order.map((tok, i) => {
            if (tok.startsWith('group:')) {
              const g = draft.groups.find((x) => `group:${x.id}` === tok);
              return g ? groupBlock(g, i, n) : null;
            }
            return pageRow(tok, null, i, n);
          })}
          <div style={{ padding: '10px 0 4px' }}>
            <Button icon="folder-plus" disabled={draft.groups.length >= maxGroups} onClick={addGroup}>
              new group
            </Button>
            {draft.groups.length >= maxGroups && (
              <span className="nav-layout-note"> · at most {maxGroups} groups</span>
            )}
          </div>
        </div>
        <NavLayoutPreview items={shown} layout={draft}/>
      </div>
      {error && <div className="nav-layout-problem" role="alert" style={{ padding: '0 16px 8px' }}>{error}</div>}
      <div className="nav-layout-actions">
        <Button variant="primary" icon="check" disabled={busy || !dirty || problems.length > 0} onClick={save}>
          {busy ? 'saving…' : 'save for everyone'}
        </Button>
        <Button icon="x" disabled={busy} onClick={() => { setDraft(null); setError(null); }}>cancel</Button>
        <span style={{ flex: 1 }}/>
        <Button variant="ghost" icon="rotate-ccw" disabled={busy || !saved} onClick={() => setConfirmReset(true)}
                title={saved ? 'go back to the default menu for every browser' : 'the menu is already the default'}>
          reset to default
        </Button>
      </div>
      <DeleteConfirmDialog open={confirmReset} title="Reset the menu to the default?" icon="rotate-ccw"
                           confirmLabel="Reset" busy={busy}
                           onCancel={() => setConfirmReset(false)} onConfirm={reset}>
        <div>Every browser on this Domovoi goes back to Home · Chat · Media · Tools · Plugins.</div>
      </DeleteConfirmDialog>
    </Card>
  );
};

// Settings → App layout: the household's menu, then this browser's phone bar.
const PhoneBarPanel = () => {
  const [fire, toastNode] = useToast();
  return <><NavLayoutCard fire={fire}/><PhoneBarCard fire={fire}/>{toastNode}</>;
};

/* Get the Domovoi app (2026-10-15): this server hands its household's
 * Android phones the app (domovoi/android_app.py, the join page at
 * <server>/join). Scan the code with the phone's camera, or open the link
 * on it. Until a first release exists, the card says so and offers nothing;
 * until the server holds it, an admin downloads it here (AppOnServer). */
const GetTheAppCard = () => {
  const admin = useAdminSignedIn();
  const [app, setApp] = React.useState(null);
  const [err, setErr] = React.useState(null);
  const [tick, setTick] = React.useState(0);
  React.useEffect(() => {
    let alive = true;
    apiGet('/api/devices/android-app', { quiet: true })
      .then(r => { if (alive) setApp(r); })
      .catch(e => { if (alive) setErr(apiErrorText(e)); });
    return () => { alive = false; };
  }, [tick]);
  const note = (t) => <div style={{ padding: '12px 16px', fontSize: 12, color: 'var(--fg-muted)', lineHeight: 1.5 }}>{t}</div>;
  const sub = 'For this home’s Android phones and tablets (Android 8 or newer): from this server, no store.';
  if (err) return <Card title="Get the Domovoi app" sub={sub}>{note(`Couldn’t ask the server: ${err}`)}</Card>;
  if (!app) return <Card title="Get the Domovoi app" sub={sub}>{note('loading…')}</Card>;
  if (app.unreachable) return <Card title="Get the Domovoi app" sub={sub}>{note('The Domovoi server isn’t answering right now.')}</Card>;
  if (!app.release) {
    return <Card title="Get the Domovoi app" sub={sub}>{note('No app release yet. When there is one, this server offers it here.')}</Card>;
  }
  if (!app.ready) {
    // The install puts it here with its other downloads (owner decision
    // 2026-11-15); when it couldn't, or on a server set up by hand, an
    // admin's press or upload does, and until then this card says so.
    return (
      <Card title="Get the Domovoi app" sub={sub}>
        {admin
          ? <div style={{ padding: '12px 16px' }}><AppOnServer onReady={() => setTick(t => t + 1)}/></div>
          : (
            <div style={{ padding: '12px 16px', fontSize: 12, color: 'var(--fg-muted)', lineHeight: 1.5, display: 'flex', flexDirection: 'column', gap: 8 }}>
              <div>The phone app isn’t on this server (Domovoi {app.release.version_name}), so there is no code to
                scan. To give it to phones that have no internet, this server needs the internet once, at some
                point, to download it. An admin does that: sign in as admin, then press “Download the app to this
                server”, or upload its files.</div>
              <div>
                <Button icon="key" onClick={() => { try { Auth.openModal(); } catch (e) { /* no auth.js */ } }}>
                  sign in as admin
                </Button>
              </div>
            </div>
          )}
      </Card>
    );
  }
  return (
    <Card title="Get the Domovoi app" sub={sub}>
      <div className="get-app" style={{ padding: '12px 16px', display: 'flex', gap: 16, flexWrap: 'wrap', alignItems: 'flex-start' }}>
        {app.join_url && <SpareQr text={app.join_url}/>}
        <div style={{ flex: '1 1 220px', minWidth: 0, fontSize: 12, color: 'var(--fg-muted)', lineHeight: 1.6 }}>
          {app.join_url ? (
            <>
              <div>Scan this with the phone’s camera, or open this link on the phone:</div>
              <div className="mono" style={{ wordBreak: 'break-all', color: 'var(--fg)', margin: '4px 0 8px' }}>{app.join_url}</div>
              <div>The page there downloads Domovoi {app.release.version_name} and shows how to install it. Then open the app: it finds this server on your Wi-Fi.</div>
            </>
          ) : (
            <div role="alert" style={{ color: 'var(--warn-ink)' }}>{app.join_problem}</div>
          )}
        </div>
      </div>
    </Card>
  );
};

const DevicesPanel = () => {
  const [fire, toastNode] = useToast();
  // ONE devices list for the whole tab. Each card used to fetch its own,
  // so renaming this device updated the text box and nothing else until
  // the table's refresh button was pressed (F-008): the write landed, the
  // tab lied about it. Renames now refresh the list every card reads.
  const deviceList = useApiList('/api/devices');
  // "This is me" and key requests (claim_approval.jsx). While some wait
  // they are the first thing on the page; the card is moved, not remade
  // (its key), so it keeps what it has read.
  const [claimsWaiting, setClaimsWaiting] = React.useState(0);
  // Sent here for the approvals (the notice's "approve"): the card has just
  // moved to the top, so scroll to it again.
  React.useEffect(() => {
    if (!(claimsWaiting > 0)) return;
    try {
      if (!String(window.location.hash).endsWith('/approvals')) return;
      const el = document.querySelector('[data-settings-mark="approvals"]');
      if (el) el.scrollIntoView({ block: 'start' });
    } catch { /* still on the page */ }
  }, [claimsWaiting > 0]);
  const approvals = window.ClaimAdminCard ? (
    <div key="approvals" data-settings-mark="approvals">
      <window.ClaimAdminCard fire={fire} onWaiting={setClaimsWaiting}/>
    </div>
  ) : null;
  return (
    <>
      {claimsWaiting > 0 ? approvals : null}
      <div data-settings-mark="this-device"><ThisDeviceCard fire={fire} onRenamed={deviceList.refresh}/></div>
      <div data-settings-mark="get-the-app"><GetTheAppCard/></div>
      <div data-settings-mark="household-token"><HouseholdTokenCard fire={fire}/></div>
      <AdminResetHistory/>
      <div data-settings-mark="queue-access"><QueueAccessCard fire={fire} deviceList={deviceList}/></div>
      {claimsWaiting > 0 ? null : approvals}
      <div data-settings-mark="guest-access"><GuestAccessCard fire={fire}/></div>
      <div data-settings-mark="files-access"><FilesAccessCard fire={fire} deviceList={deviceList}/></div>
      {toastNode}
    </>
  );
};

/* ============================================================ */
/* Recordings — opt-in command recordings, reviewed by an admin */
/* ============================================================ */
/* Rooms an admin opted in (Settings → Rooms, the room's drawer →
 * command recordings) keep each wake-word or follow-up command, audio
 * plus transcript, for tuning when Domovoi stops listening. Here an admin
 * plays them back, says whether the capture ended at the right moment,
 * and deletes them. Every call is the server's security tier (admin only,
 * 501 before setup). */

const CAPTURE_LABEL_ORDER = ['cut_off', 'fine', 'waited_too_long'];

const CaptureRow = ({ c, labels, playing, busy, onPlay, onLabel, onDelete }) => {
  const t = c.timings || {};
  const secs = c.duration_ms != null ? `${(c.duration_ms / 1000).toFixed(1)} s` : '—';
  return (
    <div style={{ padding: '12px 16px', borderTop: '1px solid var(--border-soft)',
                  display: 'flex', alignItems: 'flex-start', gap: 10 }}>
      <IconButton name={playing ? 'square' : 'play'} title={playing ? 'stop' : 'play'}
                  onClick={() => onPlay(c)}/>
      <div style={{ flex: 1, minWidth: 0 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap',
                      fontSize: 11, color: 'var(--fg-muted)' }}>
          <span className="room-chip">{c.room_id}</span>
          <span title={c.captured_at}>{relTime(c.captured_at)}</span>
          <span className="mono">
            {(c.trigger || '').replace(/_/g, ' ')} · {secs} · {c.end_reason ? c.end_reason.replace(/_/g, ' ') : 'end not reported'}
          </span>
          {t.total_ms != null && <span className="mono">· reply after {t.total_ms} ms</span>}
        </div>
        <div style={{ fontSize: 13, marginTop: 6, overflowWrap: 'anywhere' }}>{c.transcript}</div>
        <div className="mono" style={{ fontSize: 11, color: 'var(--fg-faint)', marginTop: 2 }}>
          {c.matched_handler || '—'}{c.matched_path ? ` · ${c.matched_path}` : ''}{c.interrupted ? ' · interrupted' : ''}
        </div>
        <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap', marginTop: 8 }}>
          {CAPTURE_LABEL_ORDER.map((k) => (
            <Button key={k} variant={c.label === k ? 'primary' : 'ghost'} disabled={busy}
                    onClick={() => onLabel(c, c.label === k ? null : k)}>
              {labels[k] || k}
            </Button>
          ))}
        </div>
      </div>
      <IconButton name="trash-2" title="delete recording" onClick={() => onDelete(c)}/>
    </div>
  );
};

const CapturesPanel = () => {
  const [fire, toastNode] = useToast();
  const admin = useAdminSignedIn();
  // Read with the admin sign-in in this tab only: the server refuses the
  // cookie alone (2026-10-14), so a view-only tab asks for the sign-in.
  const live = adminReloadState().live;
  const { data, loading, error, refresh } = useApiObject(live ? '/api/captures' : null);
  const [room, setRoom] = React.useState('');
  const [only, setOnly] = React.useState('all');   // all | unlabelled | a label key
  const [playing, setPlaying] = React.useState(null);
  const [busy, setBusy] = React.useState('');
  const audioRef = React.useRef(null);

  const stopAudio = () => {
    const cur = audioRef.current;
    audioRef.current = null;
    if (cur) { cur.audio.pause(); URL.revokeObjectURL(cur.url); }
  };
  React.useEffect(() => stopAudio, []);

  // Fetched with the admin's credentials and played from memory: an <audio
  // src> can't carry a Bearer, and a recording must never ride a URL token.
  const play = async (c) => {
    stopAudio();
    if (playing === c.id) { setPlaying(null); return; }
    setPlaying(c.id);
    try {
      const r = await apiFetchRaw(
        `/api/captures/clips/${encodeURIComponent(c.room_id)}/${encodeURIComponent(c.id)}/audio`);
      const url = URL.createObjectURL(await r.blob());
      const audio = new Audio(url);
      audioRef.current = { audio, url };
      const done = () => {
        if (audioRef.current && audioRef.current.audio === audio) stopAudio();
        setPlaying((p) => (p === c.id ? null : p));
      };
      audio.onended = done;
      await audio.play();
    } catch (e) {
      if (!isAuthFailure(e)) fire('playback failed');
      stopAudio();
      setPlaying(null);
    }
  };

  const setLabel = async (c, label) => {
    setBusy(c.id);
    try {
      await apiPatch(`/api/captures/clips/${encodeURIComponent(c.room_id)}/${encodeURIComponent(c.id)}`, { label });
      await refresh();
    } catch (e) {
      reportMutationFailure(fire, 'label', e);
    } finally { setBusy(''); }
  };

  const delConfirm = useDeleteConfirm(async (c) => {
    if (playing === c.id) { stopAudio(); setPlaying(null); }
    try {
      await apiDelete(`/api/captures/clips/${encodeURIComponent(c.room_id)}/${encodeURIComponent(c.id)}`);
      fire('recording deleted');
      await refresh();
    } catch (e) {
      reportMutationFailure(fire, 'delete', e);
    }
  });

  const note = (text) => (
    <div style={{ padding: '12px 16px', fontSize: 12, color: 'var(--fg-muted)' }}>{text}</div>
  );
  const sub = 'What opted-in rooms said to Domovoi, kept to tune when it stops listening. '
    + 'Turn a room on or off in its drawer under Settings → Rooms.';

  if (!admin) {
    return <Card title="Command recordings" sub={sub}>{note('Admins only. Sign in to review recordings.')}</Card>;
  }
  if (!live) {
    return (
      <Card title="Command recordings" sub={sub}>
        <div className="captures-view-only"
             style={{ padding: '12px 16px', fontSize: 12, color: 'var(--fg-muted)',
                      display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
          <span style={{ flex: 1 }}>
            This tab is view only, and recordings are shown only to the admin
            sign-in. Sign in again to review them.
          </span>
          <Button variant="primary" icon="key"
                  onClick={() => { try { Auth.openModal(); } catch { /* auth.js absent */ } }}>
            sign in again
          </Button>
        </div>
      </Card>
    );
  }
  if (error) {
    return (
      <Card title="Command recordings" sub={sub}>
        {note(error.status === 501
          ? 'Available once first-run admin setup is complete.'
          : `couldn't load recordings: ${apiErrorText(error)}`)}
      </Card>
    );
  }
  if (loading || !data) return <Card title="Command recordings" sub={sub}>{note('loading…')}</Card>;

  const labels = data.labels || {};
  const rooms = data.rooms || [];
  const all = data.captures || [];
  const shown = all.filter((c) => (!room || c.room_id === room)
    && (only === 'all' || (only === 'unlabelled' ? !c.label : c.label === only)));
  const count = `${data.count} recording${data.count === 1 ? '' : 's'}`;

  return (
    <>
      <Card title="Command recordings" sub={sub}
            action={<IconButton name="refresh-cw" title="refresh" onClick={() => refresh()}/>}>
        <div style={{ padding: '12px 16px', display: 'flex', flexDirection: 'column', gap: 8 }}>
          <div className="mono" style={{ fontSize: 12, color: 'var(--fg-muted)' }}>
            {count} · {fmtBytes(data.bytes)} of {fmtBytes(data.cap_bytes)} · each kept {data.retention_days} days, oldest go first at the cap
          </div>
          {data.problem && (
            <div style={{ fontSize: 12, color: 'var(--warn-ink)' }}>
              not recording anywhere: {data.problem}
            </div>
          )}
          <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
            {rooms.length === 0 && <span style={{ fontSize: 12, color: 'var(--fg-faint)' }}>no room is recording</span>}
            {rooms.map((r) => (
              <span key={r.room_id} style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 12 }}>
                <span className="room-chip">{r.room_id}</span>
                {r.enabled ? <CaptureChip short/> : <span style={{ color: 'var(--fg-faint)' }}>off</span>}
                <span className="mono" style={{ color: 'var(--fg-muted)' }}>{r.count}</span>
              </span>
            ))}
          </div>
          {all.length > 0 && (
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
              <select value={room} onChange={(e) => setRoom(e.target.value)} style={_wakeFieldStyle}>
                <option value="">every room</option>
                {rooms.map((r) => <option key={r.room_id} value={r.room_id}>{r.room_id}</option>)}
              </select>
              <select value={only} onChange={(e) => setOnly(e.target.value)} style={_wakeFieldStyle}>
                <option value="all">every label</option>
                <option value="unlabelled">not labelled yet</option>
                {CAPTURE_LABEL_ORDER.map((k) => <option key={k} value={k}>{labels[k] || k}</option>)}
              </select>
            </div>
          )}
        </div>
        {shown.length === 0 ? (
          <Empty title={all.length ? 'nothing matches' : 'nothing recorded yet'}
                 sub={all.length ? undefined : 'turn recording on for a room in its drawer, under Settings → Rooms'}/>
        ) : shown.map((c) => (
          <CaptureRow key={c.id} c={c} labels={labels} playing={playing === c.id}
                      busy={busy === c.id} onPlay={play} onLabel={setLabel}
                      onDelete={(x) => delConfirm.request(x, {
                        title: 'Delete this recording?',
                        body: <div>The audio and its transcript are removed from the server now.</div>,
                      })}/>
        ))}
      </Card>
      {delConfirm.node}
      {toastNode}
    </>
  );
};

/* ============================================================ */
/* Settings shell                                               */
/* ============================================================ */

/* Settings in groups, with a search box at the top (owner design,
 * 2026-10-21). A desktop shows the groups and their sections in a column
 * on the left and the section on the right; a phone shows the groups,
 * then a group's sections, then the section (styles.css, the 760px block:
 * the page's data-level says which).
 *
 * Every section's address is #settings/<id>, every group's
 * #settings/<group id> (a phone's list of that group's sections; a
 * desktop shows its first section). A bare #settings is the list of
 * groups on a phone and About & updates on a desktop. A section's
 * `aliases` are the words it had before the regroup, so a bookmark, a
 * doc and the Windows installer's "Open Domovoi"
 * (#settings/advanced/setup) still land on it; the address is
 * rewritten in place (useRouteTab, components.jsx). An id is never
 * renamed: a rename adds an alias.
 *
 * A section marked `optional` shows only once a page script registers
 * its panel in window.DomovoiSettingsSections ({ <id>: { Panel } }):
 * Health (health.jsx), Printers & scanners (printers.jsx) and Chat
 * (chat_documents.jsx: the heads-up switch) and Fonts (fonts.jsx) do; Search is the slot kept
 * for what is being built (none shows a promise before it can do
 * something). */
const SETTINGS_GROUPS = [
  // "Rooms & devices" until 2026-11-09: its old address still opens it.
  { id: 'household', label: 'Household', icon: 'house', aliases: ['rooms-and-devices'],
    sections: ['rooms', 'people', 'phones-and-browsers', 'home-location', 'guest-wifi', 'calendars', 'media-folders', 'music-mix', 'queue-history', 'printers', 'friend-houses'] },
  { id: 'voice', label: 'Voice', icon: 'audio-lines', sections: ['wake-words', 'voices', 'greetings'] },
  { id: 'chat-and-ai', label: 'Chat & AI', icon: 'sparkles', sections: ['models', 'search', 'chat', 'photos-and-videos'] },
  { id: 'privacy', label: 'Privacy', icon: 'shield', sections: ['internet', 'keep-voice-history', 'command-recordings', 'listening-history'] },
  { id: 'documents', label: 'Documents', icon: 'file-text', sections: ['fonts'] },
  { id: 'system', label: 'System', icon: 'server', sections: ['about', 'backup', 'offline-kit', 'health', 'away-chat', 'app-layout', 'advanced', 'support-sessions'] },
];

const SETTINGS_SECTIONS = [
  { id: 'rooms', label: 'Rooms', aliases: ['satellites'],
    sub: 'Each room: status, approvals and adoption, announcements, and each room’s drawer.',
    words: 'satellite satellites pi speaker microphone mic approve approval adopt announce announcement drawer wifi wi-fi upgrade screen kiosk intercom' },
  // The whole People page (people.jsx), a sidebar page until 2026-11-09:
  // #people opens it here (SETTINGS_TAB_ROUTES, components.jsx). One
  // person's things, so a shared screen leaves it off (`personal`).
  { id: 'people', label: 'People', personal: true,
    sub: 'Everyone Domovoi knows by voice: when they were last heard, their voice samples, memories and voice history.',
    words: 'people person persons voice voices enrolled enrol enroll speaker speakers recognize recognise who memory memories forget rename samples' },
  { id: 'phones-and-browsers', label: 'Phones & browsers', aliases: ['devices'],
    sub: 'Name this device, get the app, the household token, guests, and who may edit a room’s play queue.',
    words: 'device devices phone phones browser browsers name rename household token pair pairing guest guests queue files shared screen tablet app android' },
  // home_location.jsx registers it (1.4.1): the household's town, for
  // weather and local news; "Local news location" in Advanced → News until
  // then, so its search words came with it.
  { id: 'home-location', label: 'Home location', optional: true,
    sub: 'The town weather answers and local news are for.',
    words: 'news location town city weather home place local' },
  // guest_wifi.jsx registers it (1.6.0): the guest network's card, its
  // QR code, printing it and the screens that show it.
  { id: 'guest-wifi', label: 'Guest Wi-Fi', optional: true,
    sub: 'Your guest network’s name and password as a card with a code phones join from: on Home, on a screen, printed.',
    words: 'wifi wi-fi guest guests network password ssid qr code join card print visitors wlan wireless' },
  // calendar.jsx registers it (1.3.0): calendars by link and phones' shared
  // calendars, read-only.
  { id: 'calendars', label: 'Calendars', optional: true,
    sub: 'Show Google, Outlook, iCloud and phone calendars on the household calendar, read-only.',
    words: 'calendar calendars google outlook icloud ical ics webcal link subscribe phone phones samsung microsoft apple agenda events share sync' },
  // media_folders.jsx registers it (2026-11-11): where the media really
  // is (the Windows folder on the Windows install), open, copy, move.
  { id: 'media-folders', label: 'Media folders', optional: true,
    sub: 'Where your music, videos, pictures, documents, audiobooks and podcasts are kept, and moving them.',
    words: 'media folder folders music videos pictures photos documents audiobooks podcasts path paths directory location where drive move explorer open copy' },
  // music_mix.jsx registers it (2026-11-14): how Up next picks songs.
  { id: 'music-mix', label: 'Music mix', optional: true, aliases: ['mix', 'up-next'],
    sub: 'How Up next picks the songs that follow: discovery or favorites, close or wandering, autoplay, repeats, similar artists.',
    words: 'music mix up next autoplay shuffle discovery favorites favourites wander similar artists popularity listenbrainz repeats radio station' },
  // queue_history.jsx registers it (1.4.0): what Up next picked, and why
  // (admin; read-only).
  { id: 'queue-history', label: 'Queue history', optional: true,
    sub: 'What Up next picked in each room and on each phone, why, and how each song went — admins only.',
    words: 'queue history up next picks picked played skipped why reason session sessions download csv json autoplay' },
  { id: 'printers', label: 'Printers & scanners', optional: true,
    sub: 'Printers and scanners on your network.',
    words: 'printer printers print printing scanner scanners scan scanning ink toner paper' },
  // friend_houses.jsx registers it (F2): messages and shared lists for the
  // household; friend files, requests, friends behind the admin sign-in
  // (off by default).
  { id: 'friend-houses', label: 'Friend Houses', optional: true,
    sub: 'Message and share lists with friends’ houses, house to house, with no company server in between.',
    words: 'friend friends house houses household households friending friend file invite request requests tor fingerprint code verify' },
  { id: 'app-layout', label: 'App layout', aliases: ['phone-bar', 'phonebar'],
    sub: 'The menu every browser on this Domovoi shows (admin), and this browser’s phone bar.',
    words: 'phone bar tabs bottom bar layout menu navigation sidebar group groups media tools rename reorder' },
  { id: 'wake-words', label: 'Wake words', aliases: ['wakewords'],
    sub: 'The words that wake Domovoi: train your own, record clips in a room.',
    words: 'wake word words hey hello train training clips record' },
  { id: 'voices', label: 'Voices',
    sub: 'Domovoi’s voice, how it says words, and the voices each room can speak in.',
    words: 'voice voices speak speaking tts piper pronounce pronunciation say accent' },
  { id: 'greetings', label: 'Greetings',
    sub: 'What a room says when it hears the wake word, before it listens.',
    words: 'greeting greetings hello reply chime funny' },
  { id: 'models', label: 'Models',
    sub: 'AI chat and questions, and the models behind speech and answers: what is active, install more.',
    words: 'model models ai chat questions answer llm ollama whisper speech recognition stt hardware gpu download vision' },
  { id: 'search', label: 'Search', optional: true,
    sub: 'Where Domovoi looks things up, and your own key.',
    words: 'search lookup web sources key' },
  { id: 'chat', label: 'Chat', optional: true,
    sub: 'A heads-up before shaky results, in this browser.',
    words: 'chat conversation heads-up heads up warning warn warnings trust shaky calculate exactly reliable' },
  // media_understanding.jsx registers it (1.5.0): what the house works
  // out about its photos and videos, in the background.
  { id: 'photos-and-videos', label: 'Photos and videos', optional: true,
    sub: 'Find photos and videos by what is in them: switches, progress, faces, locations and excluded folders.',
    words: 'photos photo pictures picture videos video understand understanding captions describe faces face recognize recognise people locations places gps exclude folders backlog night rescan frames' },
  { id: 'internet', label: 'Internet',
    sub: 'Will this Domovoi have internet? It sets the defaults of the online extras.',
    words: 'internet online offline network web connection search helper' },
  // people.jsx draws it (VoiceHistoryKeepPanel), 1.5.0: "Keep voice
  // history" (voice_history_keep), here so what is kept and for how long
  // is in one place; People → Voice history and Advanced point here.
  { id: 'keep-voice-history', label: 'Keep voice history',
    sub: 'How long what people say to Domovoi, and what it answered, is kept.',
    words: 'voice history keep kept retention how long days year forever conversations sessions said transcript privacy delete' },
  // "Voice history" until 1.5.0 (it is the command recordings): its old
  // address, and the one before it, still open it.
  { id: 'command-recordings', label: 'Command recordings', aliases: ['voice-history', 'recordings'],
    sub: 'Commands kept from the rooms you opted in, to tune when Domovoi stops listening — admins only.',
    words: 'command commands recordings recording captures kept audio transcript privacy delete tuning' },
  // people.jsx draws it (ListeningHistoryPanel), V051 (2026-11-12).
  { id: 'listening-history', label: 'Listening history',
    sub: 'The songs each room, browser and phone played, and for whom: how long they are kept, and deleting them.',
    words: 'listening history listens played songs music up next privacy delete clear keep retention' },
  { id: 'fonts', label: 'Fonts', optional: true,
    sub: 'The fonts documents and spreadsheets can use, and adding more for the whole house.',
    words: 'font fonts typeface typefaces lettering documents document spreadsheets sheets writing more fonts add' },
  { id: 'about', label: 'About & updates',
    sub: 'What Domovoi is, its name on your network, the version it runs, and its updates.',
    words: 'about version update updates upgrade check pull restart channel stable main release manual licence licences license fingerprint network name local domovoi.local mdns hostname address bonjour' },
  // backup.jsx registers it (1.6.0): the whole house to one file on a
  // drive, and restoring one on a new PC (admin).
  { id: 'backup', label: 'Backup & move', optional: true, aliases: ['backups', 'restore', 'move'],
    sub: 'Save the whole house to one file on a drive you choose, or restore one on a new PC.',
    words: 'backup backups back up restore move moving new pc computer migrate copy drive usb export archive password encrypt' },
  // offline_kit.jsx registers it (1.5.0): a USB stick for a house with
  // no internet (admin).
  { id: 'offline-kit', label: 'Offline kit', optional: true, aliases: ['kit'],
    sub: 'A USB stick that sets up Domovoi in a house with no internet: the models, the phone app and the installers.',
    words: 'offline kit usb stick no internet install installer copy models phone app imager raspberry pi image air gapped' },
  { id: 'health', label: 'Health', optional: true,
    sub: 'Every check on this Domovoi, green or not: the server, updates, rooms, plugins, internet and containers.',
    words: 'health status problems problem check checks containers container guard incident incidents tamper disk database server attention' },
  // away_chat.jsx registers it (1.5.0): household phones chatting with
  // the house from away, over its own private connection (admin).
  { id: 'away-chat', label: 'Chat from away', optional: true, aliases: ['away'],
    sub: 'Household phones chatting with Domovoi when they are away from home: on or off, and which phones have it.',
    words: 'away chat remote phone phones outside travel tor onion private connection mobile data from away call calls calling ring' },
  { id: 'advanced', label: 'Advanced', aliases: ['configuration', 'config'],
    sub: 'The admin account, and every setting of the Domovoi server — for when you know what you are changing.',
    words: 'advanced configuration config settings admin password sign in setup claim database port ports path acoustid' },
  // support_session.jsx registers it (1.5.0): the audit list of satellite
  // support sessions and their transcripts (admin).
  { id: 'support-sessions', label: 'Support sessions', optional: true,
    sub: 'Every shell an admin opened on a satellite, and its transcript — admins only.',
    words: 'support session sessions shell terminal ssh satellite transcript audit admin remote' },
];

// Cards inside a section the search can jump to (#settings/<section>/<mark>
// scrolls to the [data-settings-mark] element).
const SETTINGS_SEARCH_ITEMS = [
  { label: 'This device’s name', section: 'phones-and-browsers', mark: 'this-device', words: 'rename device name' },
  { label: 'Get the Domovoi app', section: 'phones-and-browsers', mark: 'get-the-app', words: 'android app download install qr' },
  { label: '“This is me” and key requests', section: 'phones-and-browsers', mark: 'approvals', words: 'approve approval this is me lost key new key say yes code' },
  { label: 'Household token', section: 'phones-and-browsers', mark: 'household-token', words: 'token pair pairing credential' },
  { label: 'Who may edit a room’s queue', section: 'phones-and-browsers', mark: 'queue-access', words: 'queue access block' },
  { label: 'Guest access', section: 'phones-and-browsers', mark: 'guest-access', words: 'guest guests visitor' },
  { label: 'Files access', section: 'phones-and-browsers', mark: 'files-access', words: 'files documents' },
  { label: 'Your own music mix', section: 'people', mark: 'music-mix', words: 'music mix person own discovery favorites wander' },
  { label: 'Network name', section: 'advanced', mark: 'network-name', words: 'network name local domovoi.local mdns hostname address' },
  { label: 'Short address', section: 'advanced', mark: 'short-address', words: 'short address port 80 6369 domovoi.local without port redirect url link' },
  { label: 'Updates', section: 'about', mark: 'updates', words: 'update check pull restart version channel' },
  { label: 'User manual', section: 'about', mark: 'manual', words: 'manual help guide' },
  { label: 'Update from an offline kit', section: 'about', mark: 'offline-update', words: 'offline kit usb stick update no internet newer kit' },
  { label: 'Admin account', section: 'advanced', mark: 'admin', words: 'admin password sign in sign out claim setup' },
  { label: 'Containers', section: 'health', mark: 'containers', words: 'container containers guard incident tamper music player image rebuild' },
  { label: 'Memory use', section: 'health', mark: 'memory-use', words: 'memory ram vmmem smart always ready lowest keep loaded unload talking hours' },
];

// A bare #settings: the phone's list of groups; a desktop shows About.
const SETTINGS_INDEX = 'index';
const SETTINGS_DESKTOP_DEFAULT = 'about';

/* Panels registered by other page scripts: { <section id>: { Panel } }. */
const settingsExtraSections = () => {
  try { return window.DomovoiSettingsSections || {}; } catch { return {}; }
};

const settingsPanel = (id, marks) => {
  const mark = marks[0] || null;
  switch (id) {
    case 'rooms': return <SatellitesPanel/>;
    case 'phones-and-browsers': return <DevicesPanel/>;
    case 'app-layout': return <PhoneBarPanel/>;
    case 'people': {
      const People = window.PeoplePage;
      return typeof People === 'function' ? <People embedded/> : null;
    }
    case 'wake-words': return <WakeWordsPanel/>;
    case 'voices': return <VoicesPanel/>;
    case 'greetings': return <GreetingsPanel/>;
    case 'models': return <ModelsPanel/>;
    case 'internet': return <InternetPanel/>;
    case 'command-recordings': return <CapturesPanel/>;
    case 'keep-voice-history': {
      const Panel = window.VoiceHistoryKeepPanel;
      return typeof Panel === 'function' ? <Panel/> : null;
    }
    case 'listening-history': {
      const Panel = window.ListeningHistoryPanel;
      return typeof Panel === 'function' ? <Panel/> : null;
    }
    case 'about': return <AboutPanel/>;
    case 'advanced': return <ConfigPanel setupAsked={mark === 'setup'} mark={mark} startFolded/>;
    default: {
      const reg = settingsExtraSections()[id];
      const Panel = reg && (reg.Panel || reg);
      return typeof Panel === 'function' ? <Panel marks={marks}/> : null;
    }
  }
};

/* The groups and sections this page shows: an optional section only once
 * its panel is registered, a group only with a section in it. On a shared
 * screen (the kitchen tablet) a `personal` section (People) is in no group
 * and no search, as it is on no launcher; like the rest of the shared
 * view that is presentational: its address still opens it. */
const settingsLayout = ({ shared = false } = {}) => {
  const extras = settingsExtraSections();
  const sections = SETTINGS_SECTIONS.filter((s) => !s.optional || extras[s.id]);
  const listed = sections.filter((s) => !(shared && s.personal));
  const groups = SETTINGS_GROUPS
    .map((g) => ({ ...g, sections: g.sections.map((id) => listed.find((s) => s.id === id)).filter(Boolean) }))
    .filter((g) => g.sections.length);
  return { sections, groups };
};

/* ---- search ---- */

const settingsWords = (text) => String(text || '').toLowerCase()
  .replace(/[’']/g, '').split(/[^a-z0-9-]+/).filter(Boolean);

/* What the search can find: every section (its name, group, old names
 * and words), the cards in SETTINGS_SEARCH_ITEMS, and each of Advanced's
 * settings once that list has been read. */
const settingsSearchIndex = (groups, fields) => {
  const out = [];
  groups.forEach((g) => g.sections.forEach((s) => {
    out.push({ key: s.id, label: s.label, where: g.label, route: `settings/${s.id}`,
               words: `${s.words || ''} ${(s.aliases || []).join(' ')} ${g.label}` });
  }));
  const shown = new Map();
  groups.forEach((g) => g.sections.forEach((s) => shown.set(s.id, `${g.label} › ${s.label}`)));
  SETTINGS_SEARCH_ITEMS.forEach((it) => {
    if (!shown.has(it.section)) return;
    out.push({ key: `${it.section}/${it.mark}`, label: it.label, where: shown.get(it.section),
               route: `settings/${it.section}/${it.mark}`, words: it.words });
  });
  if (shown.has('advanced')) {
    (fields || []).forEach((f) => {
      if (!f || !f.name || !f.label || f.group === 'Internet') return;
      // "Check for updates by itself" lives on the About & updates card.
      if (f.group === 'Updates' && shown.has('about')) {
        out.push({ key: `about/${f.name}`, label: f.label, where: shown.get('about'),
                   route: 'settings/about/updates',
                   words: `${f.name.replace(/_/g, ' ')} updates ${(f.keywords || []).join(' ')} ${f.help || ''}` });
        return;
      }
      // "Keep voice history" is its own section in Privacy (1.5.0).
      if (f.name === 'voice_history_keep' && shown.has('keep-voice-history')) return;
      // "Memory use" is Health's card (1.6.0): the search item above finds it.
      if (f.name === 'memory_use' && shown.has('health')) return;
      // The media paths are edited in Household → Media folders.
      if (f.group === 'Paths' && shown.has('media-folders')) {
        out.push({ key: `media-folders/${f.name}`, label: f.label, where: shown.get('media-folders'),
                   route: 'settings/media-folders',
                   words: `${f.name.replace(/_/g, ' ')} media folders ${(f.keywords || []).join(' ')}` });
        return;
      }
      // Found by its name, group title, its own aliases (``keywords`` from
      // the schema) and the words of its help, not only by its label.
      out.push({ key: `advanced/${f.name}`, label: f.label, where: shown.get('advanced'),
                 route: `settings/advanced/${f.name}`,
                 words: `${f.name.replace(/_/g, ' ')} ${f.group || ''} ${(f.keywords || []).join(' ')} ${f.help || ''}` });
    });
  }
  return out;
};

/* The best matches for `query`: every word typed must start a word of
 * the entry; its own name beats its group and its keywords. */
const settingsSearch = (index, query, limit = 12) => {
  const q = settingsWords(query);
  if (!q.length) return [];
  const phrase = q.join(' ');
  const scored = [];
  index.forEach((e, i) => {
    const label = settingsWords(e.label);
    const all = label.concat(settingsWords(e.where), settingsWords(e.words));
    if (!q.every((w) => all.some((x) => x.startsWith(w)))) return;
    const name = label.join(' ');
    let score = 1;
    if (name === phrase) score = 5;
    else if (name.startsWith(phrase)) score = 4;
    else if (q.every((w) => label.some((x) => x.startsWith(w)))) score = 3;
    scored.push({ e, score, i });
  });
  return scored.sort((a, b) => (b.score - a.score) || (a.i - b.i)).slice(0, limit).map((x) => x.e);
};

const SettingsSearch = ({ groups }) => {
  const [q, setQ] = React.useState('');
  const [at, setAt] = React.useState(0);
  // Advanced's settings join the index the first time someone searches
  // (quiet: a browser that may not read them simply finds fewer).
  const [fields, setFields] = React.useState(null);
  // A read that failed (not signed in yet, the server busy) is tried again
  // on the next keystroke after a few seconds, never latched as "no settings".
  const asked = React.useRef(0);
  const got = React.useRef(false);
  const askFields = () => {
    const now = Date.now();
    if (got.current || now - asked.current < 4000) return;
    asked.current = now;
    apiGet('/api/config/editable', { quiet: true })
      .then((r) => { got.current = !!(r && r.fields && r.fields.length); setFields((r && r.fields) || []); })
      .catch(() => setFields((cur) => cur || []));
  };
  const index = React.useMemo(() => settingsSearchIndex(groups, fields), [groups, fields]);
  const hits = settingsSearch(index, q);
  const go = (hit) => {
    if (!hit) return;
    setQ(''); setAt(0);
    try { window.location.hash = hit.route; } catch { /* no location */ }
  };
  const onKey = (e) => {
    if (e.key === 'ArrowDown') { e.preventDefault(); setAt((n) => Math.min(n + 1, Math.max(hits.length - 1, 0))); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); setAt((n) => Math.max(n - 1, 0)); }
    else if (e.key === 'Enter') { e.preventDefault(); go(hits[Math.min(at, hits.length - 1)]); }
    else if (e.key === 'Escape') { setQ(''); setAt(0); }
  };
  return (
    <div className="settings-search" role="search">
      <Icon name="search" size={15} className="settings-search-icon"/>
      <input type="search" className="settings-search-input" value={q}
             placeholder="search settings · wake, voice history…"
             aria-label="search settings" autoComplete="off"
             onFocus={askFields}
             onChange={(e) => { setQ(e.target.value); setAt(0); askFields(); }}
             onKeyDown={onKey}/>
      {q.trim() !== '' && (
        <div className="settings-search-results" role="listbox">
          {hits.length === 0 && <div className="settings-search-none">nothing matches “{q.trim()}”</div>}
          {hits.map((h, i) => (
            <a key={h.key} href={`#${h.route}`} role="option" aria-selected={i === at}
               className={`settings-search-hit${i === at ? ' on' : ''}`}
               onClick={(e) => { e.preventDefault(); go(h); }}>
              <span className="settings-search-label">{h.label}</span>
              <span className="settings-search-where">{h.where}</span>
            </a>
          ))}
        </div>
      )}
    </div>
  );
};

/* ---- the page ---- */

// A phone width (the shell's 760px), or null where nobody can tell.
const useSettingsPhone = () => {
  const mq = React.useMemo(() => {
    try { return window.matchMedia ? window.matchMedia('(max-width: 760px)') : null; } catch { return null; }
  }, []);
  const [phone, setPhone] = React.useState(() => (mq ? !!mq.matches : null));
  React.useEffect(() => {
    if (!mq) return undefined;
    const on = () => setPhone(!!mq.matches);
    try { mq.addEventListener('change', on); } catch { return undefined; }
    return () => { try { mq.removeEventListener('change', on); } catch { /* gone */ } };
  }, [mq]);
  return phone;
};

const SettingsPage = () => {
  const phone = useSettingsPhone();
  const shared = useSharedScreen();
  const { sections, groups } = settingsLayout({ shared });
  // Groups have addresses too (a phone's list of its sections), and the
  // words they had before a rename.
  const routes = React.useMemo(() => [...sections, ...groups.map((g) => ({ id: g.id, aliases: g.aliases }))], [sections, groups]);
  // The section is the address's (#settings/<section>): a click writes it,
  // a link to one (Home's rows, a "needs internet" note) opens it, also
  // while this page is on screen, and Back goes to the one before.
  const [at, setAt, marks] = useRouteTab('settings', routes, SETTINGS_INDEX);
  const group = groups.find((g) => g.id === at) || null;
  const level = at === SETTINGS_INDEX ? 'index' : group ? 'group' : 'section';
  const section = sections.find((s) => s.id === at)
    || (group && group.sections[0])
    || sections.find((s) => s.id === SETTINGS_DESKTOP_DEFAULT) || sections[0];
  const home = groups.find((g) => g.sections.includes(section)) || groups[0];
  const openGroup = group || (level === 'section' ? home : null);

  // A card a search result named (#settings/<section>/<mark>): on screen,
  // once per arrival. Advanced and Health place their own.
  const mark = level === 'section' ? (marks[0] || null) : null;
  const markDone = React.useRef(null);
  React.useEffect(() => {
    const key = mark && `${section.id}/${mark}`;
    if (!key) { markDone.current = null; return undefined; }
    if (markDone.current === key || section.id === 'advanced' || section.id === 'health') return undefined;
    let tries = 0;
    let t = null;
    const look = () => {
      let el = null;
      try { el = document.querySelector(`[data-settings-mark="${mark}"]`); } catch { el = null; }
      if (el) {
        markDone.current = key;
        try { el.scrollIntoView({ block: 'start' }); } catch { /* still on the page */ }
        try {
          el.classList.add('settings-marked');
          t = setTimeout(() => { try { el.classList.remove('settings-marked'); } catch { /* gone */ } }, 2400);
        } catch { /* no classList */ }
      } else if (tries++ < 20) t = setTimeout(look, 150);
    };
    look();
    return () => { if (t) clearTimeout(t); };
  }, [mark, section.id]);

  const navLink = (id, cls, children) => (
    <a href={`#settings/${id}`} className={cls}
       onClick={(e) => { e.preventDefault(); setAt(id); }}>
      {children}
    </a>
  );

  return (
    <div className="page settings-page" data-level={level}>
      <PageHeader title="Settings" sub="Everything Domovoi does, in groups. Search to jump straight to a setting."/>
      <SettingsSearch groups={groups}/>
      <div className="settings-shell">
        <nav className="settings-nav" aria-label="settings">
          {level === 'group' && navLink(SETTINGS_INDEX, 'settings-back settings-phone-only',
            <><Icon name="chevron-left" size={16}/>all settings</>)}
          {groups.map((g) => (
            <div key={g.id} className={`settings-nav-group${openGroup === g ? ' open' : ''}`} data-group={g.id}>
              {navLink(g.id, 'settings-nav-group-head', (
                <>
                  <Icon name={g.icon} size={16}/>
                  <span className="settings-nav-group-name">
                    <span className="settings-nav-group-label">{g.label}</span>
                    <span className="settings-nav-group-list">{g.sections.map((s) => s.label).join(' · ')}</span>
                  </span>
                  <span className="settings-nav-chev"><Icon name="chevron-right" size={16}/></span>
                </>
              ))}
              <div className="settings-nav-items">
                {g.sections.map((s) => (
                  <React.Fragment key={s.id}>
                    {navLink(s.id, `settings-nav-item${s === section ? ' on' : ''}`, (
                      <>
                        <span>{s.label}</span>
                        <span className="settings-nav-chev"><Icon name="chevron-right" size={16}/></span>
                      </>
                    ))}
                  </React.Fragment>
                ))}
              </div>
            </div>
          ))}
        </nav>
        <div className="settings-content" data-section={section.id}>
          {navLink(home.id, 'settings-back settings-phone-only',
            <><Icon name="chevron-left" size={16}/>{home.label}</>)}
          <div className="settings-section-head">
            <h2 className="settings-section-title">{section.label}</h2>
            {section.sub && <div className="settings-section-sub">{section.sub}</div>}
          </div>
          {/* A phone's list of groups or sections hides the section (CSS):
              it isn't even mounted, so it reads nothing. */}
          {!(phone && level !== 'section') && settingsPanel(section.id, level === 'section' ? marks : [])}
        </div>
      </div>
    </div>
  );
};

window.SettingsPage = SettingsPage;
Object.assign(window, { SETTINGS_GROUPS, SETTINGS_SECTIONS, settingsSearch, settingsSearchIndex, settingsLayout });
