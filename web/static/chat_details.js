/* Chat message timestamps and the "details" rows — the dashboard's copy of
 * the Android app's ChatMessageActions.kt, worded the same so the two read
 * alike. String in / string out with no DOM, so
 * domovoi/tests/test_web_chat_details.py runs the real thing under node.
 *
 * A reply's `stats` is chat_messages.stats (V017); every key is optional.
 */

const ChatDetails = (() => {
  // en-US: "Sep", "Wed" — en-GB now says "Sept" on newer ICU.
  const EN = 'en-US';
  const DAY = 86400000;
  // Below this, "loading the model" is Ollama's bookkeeping, not a cold start.
  const COLD_LOAD_MS = 250;

  const parse = (iso) => {
    if (!iso) return null;
    const t = new Date(iso);
    return Number.isNaN(t.getTime()) ? null : t;
  };
  const dayStart = (d) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
  const hm = (d) => `${d.getHours()}:${String(d.getMinutes()).padStart(2, '0')}`;
  const fmt = (d, opts) => new Intl.DateTimeFormat(EN, opts).format(d);
  const n = (x) => Number(x).toLocaleString('en-US');
  const plural = (k, one, many) => `${n(k)} ${k === 1 ? one : many}`;

  /* "12:37" today, "yesterday 12:37", "wed 12:37" this week,
   * "3 sep 12:37" this year, else "24 dec 2025 18:00". */
  const stamp = (iso, now = new Date()) => {
    const t = parse(iso);
    if (!t) return null;
    const days = Math.round((dayStart(now) - dayStart(t)) / DAY);
    let out;
    if (days === 0) out = hm(t);
    else if (days === 1) out = `yesterday ${hm(t)}`;
    else if (days >= 2 && days <= 6) out = `${fmt(t, { weekday: 'short' })} ${hm(t)}`;
    else if (t.getFullYear() === now.getFullYear()) out = `${t.getDate()} ${fmt(t, { month: 'short' })} ${hm(t)}`;
    else out = `${t.getDate()} ${fmt(t, { month: 'short' })} ${t.getFullYear()} ${hm(t)}`;
    return out.toLowerCase();
  };

  const secs = (ms) => (ms < 10000
    ? `${(Math.round(ms / 100) / 10).toFixed(1)}s`
    : `${Math.round(ms / 1000)}s`);

  const rel = (t, now) => {
    const sec = Math.round((now - t) / 1000);
    if (sec < 45) return 'just now';
    if (sec < 3600) return `${Math.round(sec / 60)}m ago`;
    if (sec < 86400) return `${Math.round(sec / 3600)}h ago`;
    if (sec < 86400 * 30) return `${Math.round(sec / 86400)}d ago`;
    return fmt(t, { day: 'numeric', month: 'short', year: 'numeric' });
  };

  const lengthLine = (text) => {
    const s = String(text || '');
    const words = s.split(/\s+/).filter(Boolean).length;
    const lines = s === '' ? 0 : s.replace(/\s+$/, '').split('\n').length;
    return [plural(s.length, 'character', 'characters'), plural(words, 'word', 'words'),
            plural(lines, 'line', 'lines')].join(' · ');
  };

  const contextLine = (st) => {
    if (st.context_sent == null) return null;
    const sent = st.context_sent;
    const inThread = st.context_in_thread;
    const base = inThread != null && inThread > sent
      ? `saw the last ${sent} of ${inThread} messages; older ones were left out`
      : `saw all ${sent} ${sent === 1 ? 'message' : 'messages'} in the thread`;
    return base + (st.num_ctx ? ` · ${n(st.num_ctx)}-token window` : '');
  };

  /* [[label, value], ...] for a message row as the API returns it, plus
   * `device` (the display name to show for a user message). */
  const rows = (m, threadId, now = new Date()) => {
    const out = [];
    const isUser = m.role === 'user';
    const st = m.stats || null;
    out.push(['from', isUser ? 'you' : 'domovoi']);
    const t = parse(m.created_at);
    if (t) {
      const full = `${fmt(t, { weekday: 'short' })} ${t.getDate()} ${fmt(t, { month: 'short' })} `
        + `${t.getFullYear()}, ${hm(t)}:${String(t.getSeconds()).padStart(2, '0')}`;
      out.push(['sent', `${full} (${rel(t, now)})`]);
    }
    if (isUser && m.device) out.push(['device', m.device]);
    if (!isUser && m.model) {
      const why = { chat: ' (chat model)', vision: ' (vision model: images attached)',
                    override: ' (chosen for this message)',
                    documents: ' (chat model: answered from the attached documents)',
                    lookup: ' (chat model: answered from what was looked up)',
                    draft: ' (chat model: wrote the draft)',
                    video: ' (chat model: about the video)' }[st && st.model_role] || '';
      // A letter photo: one model read the picture (stats.vision_model),
      // another explained it. A failed one stores the reader alone and not
      // which step failed. When no words were read, nothing was explained.
      if (st && st.model_role === 'letter') {
        const read = (m.doc && m.doc.sources) || [];
        const nothing = read.length > 0 && read.every((s) => !String(s.text || '').trim());
        const reader = st.vision_model && `${st.vision_model} (vision model: read the picture)`;
        out.push(['model', !reader ? `${m.model} (vision model: letter photo, not finished)`
          : nothing ? reader : `${reader} · ${m.model} (chat model: explained it)`]);
      } else {
        out.push(['model', m.model + why]);
      }
    }
    if (st) {
      const reply = [
        st.first_token_ms != null && `first words after ${secs(st.first_token_ms)}`,
        st.wall_ms != null && `finished in ${secs(st.wall_ms)}`,
      ].filter(Boolean);
      if (reply.length) out.push(['reply time', reply.join(' · ')]);
      const spent = [
        st.load_ms != null && st.load_ms >= COLD_LOAD_MS && `loading the model ${secs(st.load_ms)}`,
        st.prompt_ms != null && `reading ${secs(st.prompt_ms)}`,
        st.generate_ms != null && `writing ${secs(st.generate_ms)}`,
      ].filter(Boolean);
      if (spent.length) out.push(['time spent', spent.join(' · ')]);
      const tokens = [
        st.prompt_tokens != null && `${n(st.prompt_tokens)} in`,
        st.output_tokens != null && `${n(st.output_tokens)} out`,
      ].filter(Boolean);
      if (tokens.length) out.push(['tokens', tokens.join(' · ')]);
      if (st.tokens_per_sec != null) out.push(['speed', `${Number(st.tokens_per_sec).toFixed(1)} tokens/s`]);
      if (st.done_reason) {
        out.push(['stopped', { stop: 'finished normally', length: 'cut off at the length limit' }[st.done_reason]
          || st.done_reason]);
      }
      const ctx = contextLine(st);
      if (ctx) out.push(['context', ctx]);
    }
    out.push(['length', lengthLine(m.content)]);
    const images = (m.images || []).map((i) => i.name || 'image');
    if (images.length) out.push(['images', `${images.length} · ${images.join(', ')}`]);
    if (m.error) out.push(['error', m.error]);
    out.push(['message', typeof m.id === 'number'
      ? `#${m.id} in thread #${threadId}` : `thread #${threadId} (not saved yet)`]);
    return out;
  };

  /* ── pictures, and the plain answers for a reply that failed ──────────
   * Worded like web/backend/api/chat.py (vision_missing_text) and the
   * Android app's ChatErrors.kt. */

  // What the paperclip takes: pictures (the upload's own allowlist,
  // chat.py) and documents (doc_extract ACCEPTS, chat_documents.py), up
  // to 4 of each a message.
  const ACCEPTS = 'Chat takes text, pictures (PNG, JPEG, GIF, WebP or BMP) and documents '
    + '(PDF, Word (.docx), OpenDocument (.odt), Excel (.xlsx), CSV, text or markdown), '
    + 'up to 4 of each a message.';

  // Only an admin is told the model's name (they install it); anyone else
  // gets plain household words.
  const PICTURES_OFF_TEXT = "Pictures can't be read here yet. An admin can turn this on in "
    + 'Settings → Chat & AI → Models.';
  const PICTURE_MEMORY_TEXT = "This picture couldn't be read: there isn't enough memory free "
    + 'right now. Try again in a few minutes.';
  const CHAT_OFF_TEXT = "Chat can't answer here yet. An admin can fix this in "
    + 'Settings → Chat & AI → Models.';
  const CHAT_MEMORY_TEXT = "There isn't enough memory free to answer right now. Try again in a "
    + 'few minutes.';

  /* The server's words for a model problem name the model; this is what
   * someone who isn't an admin reads instead. */
  const memberErrorText = (code, stats) => {
    const picture = ['vision', 'letter'].includes(stats && stats.model_role);
    if (code === 'vision_model_missing' || code === 'vision_unsupported') return PICTURES_OFF_TEXT;
    if (code === 'model_missing') return picture ? PICTURES_OFF_TEXT : CHAT_OFF_TEXT;
    if (code === 'model_memory') return picture ? PICTURE_MEMORY_TEXT : CHAT_MEMORY_TEXT;
    return null;
  };
  const visionMissingText = (model, admin) => {
    if (!admin) return PICTURES_OFF_TEXT;
    return String(model || '').trim()
      ? `Pictures need the vision model ${model}, which isn't installed on this Domovoi. `
        + 'An admin can install it in Settings → Chat & AI → Models, or pick another vision model there.'
      : 'Pictures need a vision model, and none is set on this Domovoi. '
        + 'An admin can pick one in Settings → Chat & AI → Models.';
  };

  /* Is a picture sure to be refused? Only when the server said so
   * (/api/chat/models `vision_installed: false`); not knowing — Ollama
   * down, the read not back yet — leaves it to the send. */
  const visionMissing = (info) => !!info && info.vision_installed === false;

  // Codes whose answer is a model to install or pick: an admin's job,
  // in Settings → Chat & AI → Models.
  const MODEL_CODES = ['vision_model_missing', 'model_missing', 'vision_unsupported', 'model_memory'];

  /* How a reply's error reads: {text, code, models} — `models` true when
   * Settings → Chat & AI → Models is where it gets fixed. Null when there is none.
   * The code is the row's `stats.error_code` (or a live stream's). */
  const errorView = (m, admin) => {
    if (!m || !m.error) return null;
    let code = (m.stats && m.stats.error_code) || m.error_code || null;
    let text = code === 'vision_model_missing' ? visionMissingText(m.model || '', admin) : String(m.error);
    if (!admin) text = memberErrorText(code, m.stats) || text;
    if (!code && RAW_HTTP_RE.test(text)) {
      // "500 Internal Server Error: Internal Server Error" is never shown.
      text = SEND_FAILED_TEXT;
      code = 'send_failed';
    }
    return { text, code, models: MODEL_CODES.includes(code) };
  };

  /* ── a send that failed (2026-11-29) ─────────────────────────────────
   * The owner's chat showed "500 Internal Server Error: Internal Server
   * Error" in red. A send that fails says one plain sentence, and the
   * message goes back in the box to send again (chat.jsx). A refusal the
   * server worded (a 4xx with its own `detail`) keeps its words. */
  const SEND_FAILED_TEXT = 'Something went wrong. Try again.';
  const SEND_FAILED_SUB = 'Your message is back in the box below, to send again.';
  // How data.js words a failed fetch: "<status> <statusText>: <body>".
  const RAW_HTTP_RE = /^\d{3}(?:\s|:|$)/;
  const sendFailureText = (e) => {
    const status = e && typeof e.status === 'number' ? e.status : 0;
    const body = e && e.detail && typeof e.detail === 'object' ? e.detail : null;
    const said = body && typeof body.detail === 'string' ? body.detail.trim() : '';
    if (status >= 400 && status < 500 && said && !RAW_HTTP_RE.test(said)) return said;
    return SEND_FAILED_TEXT;
  };

  /* ── a picture the chat can't take (2026-10-16) ─────────────────────
   * What the paperclip says when POST /api/chat/uploads refuses a file:
   * its body is {detail, code, format?} (web/backend/api/chat.py,
   * UPLOAD_REFUSAL_CODES). A browser can't convert a phone's HEIC photo
   * the way the Android app does, so that one says what to do; every
   * other coded refusal is the server's own sentence. An older server's
   * bare 415/413 still reads plainly; anything else is null (the caller
   * says "upload failed"). Worded as the app's ChatPhotoPlan.kt. */
  const UPLOAD_CODES = ['unsupported_format', 'too_many_pixels', 'file_too_large'];
  const uploadRefusalText = (status, body) => {
    const b = body && typeof body === 'object' ? body : {};
    const detail = typeof b.detail === 'string' ? b.detail.trim() : '';
    if (b.code === 'unsupported_format' && (b.format === 'HEIC' || b.format === 'HEIF')) {
      return `This photo is in ${b.format} format, which the chat can't read. `
        + 'Send it from the Domovoi app (it converts photos), or save it as a JPEG and try again.';
    }
    if (UPLOAD_CODES.includes(b.code) && detail) return detail;
    if (status === 415) return "That file isn't a picture the chat can read. Send a JPEG, PNG, GIF, WebP or BMP.";
    if (status === 413) return 'That picture is too large for the chat.';
    return null;
  };

  /* Who Domovoi heard on a message said into the app's chat mic (V025),
   * worded as the app's SpeakerMarker.kt: the name at full strength for a
   * clear match, "maybe <name>" drawn softer for a weak one, "voice not
   * recognized" for nobody. Null for anything typed and for replies. The
   * app also softens a match that isn't its owner; a browser has none. */
  const speakerMark = (m) => {
    if (!m || m.source !== 'voice' || m.role !== 'user') return null;
    if (m.speaker_person_id == null) {
      return { label: 'voice not recognized', name: null, soft: true,
               description: "spoken; Domovoi didn't recognize the voice" };
    }
    const who = (m.speaker_name || '').trim() || 'someone it knows';
    if (!m.speaker_confident) {
      return { label: `maybe ${who}`, name: who, soft: true,
               description: `spoken; Domovoi thinks it was ${who}, but isn't sure` };
    }
    return { label: who, name: who, soft: false, description: `spoken by ${who}` };
  };

  return { stamp, rows, lengthLine, ACCEPTS, visionMissingText, visionMissing, errorView, speakerMark,
           uploadRefusalText, SEND_FAILED_TEXT, SEND_FAILED_SUB, sendFailureText };
})();

window.ChatDetails = ChatDetails;
