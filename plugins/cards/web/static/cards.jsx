/* Cards — renderers for the card games the games hub plays.
 *
 * No page of its own: the Games page (games plugin) looks each game up at
 * window.DomovoiPlugins.cards.games[<game id>] and renders it with
 * { view, act, room, me, players }. `act(payload)` sends a move.
 *
 * Core-bundle globals used: React, Card, Button.
 */

const SUIT_GLYPH = { S: '♠︎', H: '♥︎', D: '♦︎', C: '♣︎' };
const RED = { H: true, D: true };
const SLOT_LABEL = (n) => (n === 1 ? 'A' : String(n));

/* ── a playing card ───────────────────────────────────────────────── */
function PlayingCard({ card, size = 'md', onClick, highlight, label, dim }) {
  const w = size === 'sm' ? 34 : size === 'lg' ? 72 : 52;
  const h = Math.round(w * 1.4);
  const base = {
    width: w, height: h, borderRadius: 6, flex: 'none', position: 'relative',
    display: 'inline-flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center',
    fontWeight: 700, fontSize: Math.round(w * 0.34), lineHeight: 1, userSelect: 'none',
    boxShadow: highlight ? '0 0 0 3px var(--brand-ring)' : 'var(--shadow-xs)',
    cursor: onClick ? 'pointer' : 'default', opacity: dim ? 0.45 : 1,
    transition: 'transform 120ms ease', padding: 0,
  };
  const face = card
    ? { ...base, background: 'var(--card)', border: '1px solid var(--border-strong)',
        color: RED[card.suit] ? 'oklch(0.55 0.2 25)' : 'var(--fg)' }
    : { ...base, border: '1px solid var(--border-strong)',
        background: 'repeating-linear-gradient(45deg, var(--brand-soft) 0 6px, var(--sunken) 6px 12px)' };
  const body = card ? (
    <>
      <span>{card.rank}</span>
      <span style={{ fontSize: Math.round(w * 0.3) }}>{SUIT_GLYPH[card.suit]}</span>
    </>
  ) : null;
  const tag = label != null && (
    <span style={{ position: 'absolute', bottom: -16, fontSize: 10, fontWeight: 500, color: 'var(--fg-muted)' }}>{label}</span>
  );
  const aria = card ? (card.suit ? `${card.rank} of ${{ S: 'spades', H: 'hearts', D: 'diamonds', C: 'clubs' }[card.suit]}` : card.rank) : 'face-down card';
  return onClick
    ? <button type="button" style={face} onClick={onClick} aria-label={aria}>{body}{tag}</button>
    : <span style={face} aria-label={aria} role="img">{body}{tag}</span>;
}

const kit = () => ((window.DomovoiPlugins || {}).games || {}).kit || {};
const nameOf = (view, id) => ((view.players || []).find((p) => p.id === id) || {}).name || 'someone';

/* ── Countdown ────────────────────────────────────────────────────── */
function describeEvent(view, e) {
  const who = nameOf(view, e.player);
  const c = (card) => (card ? `${card.rank}${SUIT_GLYPH[card.suit]}` : '');
  switch (e.event) {
    case 'took': return `${who} ${e.source === 'draw' ? 'drew' : 'took'} ${c(e.card)}`;
    case 'laid': return `${who} laid ${c(e.card)} on ${SLOT_LABEL(e.slot)}${e.swapped_king ? ' (swapping the King out)' : ''}, turning up ${c(e.revealed)}`;
    case 'discarded': return `${who} discarded ${c(e.card)}`;
    case 'went_out': return `${who} turned every card up!`;
    case 'round_start': return `round ${e.round}`;
    case 'round_over': return 'round over';
    case 'game_over': return 'game over';
    case 'reshuffle': return 'the discard pile was shuffled back into the deck';
    default: return '';
  }
}

/* ── playing a move out ───────────────────────────────────────────────
 * Every card game here plays each move out instead of jumping to the
 * result: the page keeps the board it last showed and, when a view
 * arrives, plays the game's new events (log_n counts them) onto it one by
 * one through that game's step(e, api), then settles on the server's view.
 * Moves wait until it has finished; "skip" jumps to the end; reduced
 * motion (or a hidden tab) gets no flights. announce(view, before, api)
 * says whose turn it is now. */
const CDX_STYLE_ID = 'cdx-style';
const CDX_CSS = `
@keyframes cdx-pop { 0% { transform: scale(.55); opacity: 0 } 60% { transform: scale(1.06); opacity: 1 } 100% { transform: scale(1); opacity: 1 } }
@keyframes cdx-slide { from { transform: translateY(-14px); opacity: 0 } to { transform: none; opacity: 1 } }
@keyframes cdx-deal { from { transform: translateY(-28px) rotate(-10deg); opacity: 0 } to { transform: none; opacity: 1 } }
@keyframes cdx-glow { 0%, 100% { box-shadow: 0 0 0 0 var(--brand-ring) } 50% { box-shadow: 0 0 0 7px var(--brand-ring) } }
@keyframes cdx-dot { 0%, 100% { opacity: .25 } 50% { opacity: 1 } }
@keyframes cdx-land { 0% { transform: scale(1.18) } 100% { transform: scale(1) } }
@keyframes cdx-bubble { 0% { transform: translate(-50%, 6px) scale(.6); opacity: 0 } 70% { transform: translate(-50%, -2px) scale(1.05); opacity: 1 } 100% { transform: translate(-50%, 0) scale(1); opacity: 1 } }
@keyframes cdx-burst { 0% { transform: translate(0, 0) rotate(0); opacity: 1 } 100% { transform: translate(var(--dx), var(--dy)) rotate(var(--rot)); opacity: 0 } }
.cdx-anim-pop { animation: cdx-pop 460ms cubic-bezier(.2,.9,.3,1.3) both }
.cdx-anim-slide { animation: cdx-slide 300ms ease-out both }
.cdx-anim-deal { animation: cdx-deal 380ms cubic-bezier(.2,.9,.3,1.2) both }
.cdx-anim-land { animation: cdx-land 260ms ease-out both }
.cdx-bubble { animation: cdx-bubble 320ms cubic-bezier(.2,.9,.3,1.3) both }
.cdx-glow { animation: cdx-glow 1.6s ease-in-out infinite }
.cdx-dot { animation: cdx-dot 1.2s ease-in-out infinite }
.cdx-flipper { position: absolute; inset: 0; transform-style: preserve-3d; transition: transform 420ms cubic-bezier(.3,.7,.3,1) }
.cdx-face { position: absolute; inset: 0; backface-visibility: hidden; -webkit-backface-visibility: hidden }
@media (prefers-reduced-motion: reduce) {
  .cdx-anim-pop, .cdx-anim-slide, .cdx-anim-deal, .cdx-anim-land, .cdx-bubble, .cdx-glow, .cdx-dot { animation: none !important }
  .cdx-flipper { transition: none !important }
}`;
function useCdxStyle() {
  React.useEffect(() => {
    if (document.getElementById(CDX_STYLE_ID)) return;
    const el = document.createElement('style');
    el.id = CDX_STYLE_ID; el.textContent = CDX_CSS;
    document.head.appendChild(el);
  }, []);
}
const stillLook = () => {
  try { return document.hidden || window.matchMedia('(prefers-reduced-motion: reduce)').matches; } catch (_) { return false; }
};
const copyOf = (b) => JSON.parse(JSON.stringify(b));

/* A card in flight: moves from one spot to another, turning over on the way. */
function FlyingCard({ g }) {
  const face = {
    borderRadius: 6, border: '1px solid var(--border-strong)', display: 'flex', flexDirection: 'column',
    alignItems: 'center', justifyContent: 'center', fontWeight: 700, lineHeight: 1,
    fontSize: Math.round(g.w * 0.34), boxShadow: '0 10px 24px rgba(0,0,0,.28)',
  };
  const ease = 'cubic-bezier(.3,.7,.3,1)';
  return (
    <div aria-hidden="true" style={{ position: 'absolute', left: g.x, top: g.y, width: g.w, height: g.h, zIndex: 20,
         perspective: 600, pointerEvents: 'none',
         transition: g.ms ? `left ${g.ms}ms ${ease}, top ${g.ms}ms ${ease}, width ${g.ms}ms, height ${g.ms}ms` : 'none' }}>
      <div className="cdx-flipper" style={{ transform: g.up ? 'rotateY(0deg)' : 'rotateY(180deg)' }}>
        <div className="cdx-face" style={{ ...face, background: 'var(--card)', color: g.card && RED[g.card.suit] ? 'oklch(0.55 0.2 25)' : 'var(--fg)' }}>
          {g.card && <><span>{g.card.rank}</span>{g.card.suit && <span style={{ fontSize: Math.round(g.w * 0.3) }}>{SUIT_GLYPH[g.card.suit]}</span>}</>}
        </div>
        <div className="cdx-face" style={{ ...face, transform: 'rotateY(180deg)',
             background: 'repeating-linear-gradient(45deg, var(--brand-soft) 0 6px, var(--sunken) 6px 12px)' }} />
      </div>
    </div>
  );
}

/* What a player says (an ask, a bid, "go fish!"), over their seat. */
function Bubble({ b }) {
  const bg = b.tone === 'ok' ? 'var(--ok)' : b.tone === 'brand' ? 'var(--brand)' : 'var(--card)';
  const fg = b.tone === 'plain' ? 'var(--fg)' : 'var(--brand-fg)';
  return (
    <div className="cdx-bubble" role="status" style={{ position: 'absolute', left: b.x, top: b.y, zIndex: 25, pointerEvents: 'none',
         transform: 'translate(-50%, 0)', padding: b.big ? '10px 18px' : '6px 12px', borderRadius: 14, whiteSpace: 'nowrap',
         fontWeight: 800, fontSize: b.big ? 22 : 14, background: bg, color: fg,
         border: b.tone === 'plain' ? '1px solid var(--border-strong)' : 'none', boxShadow: '0 8px 20px rgba(0,0,0,.22)' }}>
      {b.text}
    </div>
  );
}

function usePlayback(view, me, { step, announce }) {
  const [board, setBoardState] = React.useState(view);
  const [flying, setFlying] = React.useState([]);
  const [bubbles, setBubbles] = React.useState([]);
  const [busy, setBusy] = React.useState(false);
  const [flash, setFlash] = React.useState(null);
  const [landed, setLanded] = React.useState(null);
  const [overlay, setOverlay] = React.useState(null);
  const root = React.useRef(null);
  const boardRef = React.useRef(view);
  const latest = React.useRef(view);
  const seen = React.useRef(view.log_n == null ? null : view.log_n);
  const running = React.useRef(false);
  const skipping = React.useRef(false);
  const before = React.useRef({});
  latest.current = view;
  const setBoard = (b) => { boardRef.current = b; setBoardState(b); };
  const wait = (ms) => new Promise((r) => setTimeout(r, skipping.current ? 0 : ms));
  const spot = (name) => {
    const r = root.current;
    const el = r && r.querySelector(`[data-spot="${name}"]`);
    if (!el) return null;
    const a = r.getBoundingClientRect(); const b = el.getBoundingClientRect();
    return { x: b.left - a.left, y: b.top - a.top, w: b.width, h: b.height };
  };
  const api = {
    me,
    board: () => boardRef.current,
    copy: () => copyOf(boardRef.current),
    setBoard,
    wait,
    /* fly(card, from, to, {up, turnTo, ms, w, h}): the spots are read now,
     * so the caller may change the board straight after calling it. */
    fly: (card, from, to, { up = true, turnTo = null, ms = 480, w = null, h = null } = {}) => {
      if (skipping.current || stillLook()) return Promise.resolve();
      const a = spot(from); const b = spot(to);
      if (!a || !b) return Promise.resolve();
      const start = { ...a, ...(w ? { w, h } : {}) };
      const end = { ...b, ...(w ? { w, h, x: b.x + (b.w - w) / 2, y: b.y + (b.h - h) / 2 } : {}) };
      const id = `${Date.now()}-${Math.random()}`;
      setFlying((f) => [...f, { id, card, up, ...start, ms: 0 }]);
      return (async () => {
        await new Promise((r) => setTimeout(r, 30));
        setFlying((f) => f.map((x) => (x.id === id ? { ...x, ...end, up: turnTo == null ? x.up : turnTo, ms } : x)));
        await wait(ms + 30);
        setFlying((f) => f.filter((x) => x.id !== id));
        setLanded(to);
      })();
    },
    /* say(spot, text, {tone, ms, big}): a bubble over that spot. */
    say: async (where, text, { tone = 'plain', ms = 900, big = false } = {}) => {
      const s = spot(where);
      if (!s || skipping.current) return;
      const id = `${Date.now()}-${Math.random()}`;
      // keep the whole bubble on the table (it is centred on x)
      const width = root.current ? root.current.clientWidth : 600;
      const half = Math.min(width / 2, text.length * (big ? 7 : 4.6) + (big ? 22 : 16));
      const x = Math.max(half, Math.min(width - half, s.x + s.w / 2));
      setBubbles((b) => [...b, { id, text, tone, big, x, y: Math.max(0, s.y - (big ? 40 : 30)) }]);
      await wait(stillLook() ? Math.min(ms, 500) : ms);
      setBubbles((b) => b.filter((x) => x.id !== id));
    },
    banner: (text, tone = 'brand', ms = 1400) => {
      const key = `${Date.now()}`;
      setFlash({ text, tone, key });
      setTimeout(() => setFlash((f) => (f && f.key === key ? null : f)), ms);
    },
    overlay: (o) => setOverlay(o),
  };
  const run = async () => {
    if (running.current) return;
    running.current = true;
    for (;;) {
      const v = latest.current;
      const from = seen.current;
      const n = v.log_n;
      if (n == null || from == null || n <= from) {
        seen.current = n == null ? null : n;
        setBoard(v);
        break;
      }
      const start = n - (v.log || []).length;
      const fresh = from >= start ? v.log.slice(from - start) : [];
      seen.current = n;
      if (fresh.length) {
        setBusy(true);
        for (const e of fresh) {
          if ((await step(e, api)) === 'stop') break;      // a new deal: the view takes over from here
        }
      }
      setBoard(v);
      if (latest.current === v) break;
    }
    setBusy(false);
    setLanded(null);
    setFlying([]);
    setBubbles([]);
    skipping.current = false;
    running.current = false;
    const v = boardRef.current;
    announce(v, before.current, api);
    before.current = v;
  };
  React.useEffect(() => { run(); }, [view]);
  React.useEffect(() => { announce(view, {}, api); before.current = view; }, []);
  React.useEffect(() => {
    if (!overlay || overlay.stay) return undefined;
    const t = setTimeout(() => setOverlay(null), overlay.ms || 1700);
    return () => clearTimeout(t);
  }, [overlay]);
  return { board, flying, bubbles, busy, flash, landed, overlay, root,
           skip: () => { skipping.current = true; }, dismiss: () => setOverlay(null) };
}

/* Full screen: your turn, a round or hand over, the winners. */
function TableOverlay({ o, onClose }) {
  const tones = ['var(--brand)', 'var(--ok)', 'var(--warn)', 'var(--err)'];
  return (
    <div role="alertdialog" aria-live="assertive" onClick={onClose} className="cdx-anim-slide"
         style={{ position: 'fixed', inset: 0, zIndex: 1000, display: 'grid', placeItems: 'center', cursor: 'pointer',
                  background: 'color-mix(in srgb, var(--card) 72%, transparent)', backdropFilter: 'blur(3px)',
                  paddingLeft: 16, paddingRight: 16 }}>
      <div className="cdx-anim-pop" style={{ textAlign: 'center', display: 'grid', gap: 10, position: 'relative' }}>
        <div style={{ fontSize: 'clamp(36px, 10vw, 88px)', fontWeight: 900, letterSpacing: '-0.02em',
                      color: o.tone === 'plain' ? 'var(--fg)' : 'var(--brand-ink)' }}>{o.title}</div>
        {o.sub && <div style={{ fontSize: 18, color: 'var(--fg-muted)', maxWidth: 560 }}>{o.sub}</div>}
        {o.burst && Array.from({ length: 36 }).map((_, i) => {
          const a = (i / 36) * Math.PI * 2;
          const r = 140 + (i % 5) * 40;
          return <span key={i} aria-hidden="true" style={{
            position: 'absolute', left: '50%', top: '40%', width: 10, height: 6, borderRadius: 2, background: tones[i % 4],
            '--dx': `${Math.cos(a) * r}px`, '--dy': `${Math.sin(a) * r}px`, '--rot': `${(i % 7) * 90}deg`,
            animation: `cdx-burst ${900 + (i % 6) * 120}ms ease-out ${i * 12}ms both` }} />;
        })}
      </div>
    </div>
  );
}

/* Whose turn: glows on yours, shows who is playing otherwise. */
function TurnBar({ mine, who, text, busy, onSkip, live = true }) {
  const { Avatar } = kit();
  return (
    <div role="status" className={mine ? 'cdx-glow' : ''}
         style={{ display: 'flex', alignItems: 'center', gap: 10, padding: '10px 14px', borderRadius: 10,
                  background: mine ? 'var(--brand)' : 'var(--sunken)', color: mine ? 'var(--brand-fg)' : 'var(--fg)',
                  fontWeight: 700, fontSize: 15 }}>
      {!mine && who && Avatar && <Avatar p={who} size={24} />}
      <span style={{ flex: 1, minWidth: 0 }}>{text}
        {!mine && live && <span aria-hidden="true">{[0, 1, 2].map((i) => <span key={i} className="cdx-dot" style={{ animationDelay: `${i * 0.2}s` }}>.</span>)}</span>}
      </span>
      {busy && <Button onClick={onSkip}>skip</Button>}
    </div>
  );
}

/* The layer every game's table carries: flights, bubbles, banner, overlay. */
function TableLayer({ show }) {
  return (
    <>
      {show.flash && (
        <div key={show.flash.key} className="cdx-anim-pop" role="status"
             style={{ position: 'absolute', left: '50%', top: 64, transform: 'translateX(-50%)', zIndex: 30, padding: '10px 18px',
                      borderRadius: 999, fontWeight: 800, fontSize: 18, whiteSpace: 'nowrap', boxShadow: '0 8px 24px rgba(0,0,0,.25)',
                      background: show.flash.tone === 'ok' ? 'var(--ok)' : show.flash.tone === 'brand' ? 'var(--brand)' : 'var(--card)',
                      color: show.flash.tone === 'plain' ? 'var(--fg)' : 'var(--brand-fg)' }}>
          {show.flash.text}
        </div>
      )}
      {show.bubbles.map((b) => <Bubble key={b.id} b={b} />)}
      {show.flying.map((g) => <FlyingCard key={g.id} g={g} />)}
    </>
  );
}

const winOverlay = (names, mine) => ({
  title: mine ? 'you win!' : `${names.join(' and ')} win${names.length > 1 ? '' : 's'}!`,
  sub: mine && names.length > 1 ? `shared with ${names.length - 1} other${names.length > 2 ? 's' : ''}` : 'tap to see the table',
  burst: mine, stay: true, tone: mine ? 'brand' : 'plain',
});

/* ── how to play: a short walk through each game's rules ──────────────
 * Shown when a game starts until someone ticks "never show this again"
 * (kept in this browser); "how to play" brings it back. */
const GUIDE_KEY = 'domovoi.cards.guide.v1';
const guideHidden = (game) => {
  try { return !!(JSON.parse(window.localStorage.getItem(GUIDE_KEY) || '{}') || {})[game]; } catch (_) { return false; }
};
const hideGuide = (game, hide) => {
  try {
    const all = JSON.parse(window.localStorage.getItem(GUIDE_KEY) || '{}') || {};
    all[game] = hide;
    window.localStorage.setItem(GUIDE_KEY, JSON.stringify(all));
  } catch (_) { /* not kept: it shows again next time */ }
};
const C = (rank, suit) => ({ rank, suit });
const Fan = ({ cards, size = 'sm', gap = 4, mark }) => (
  <div style={{ display: 'flex', gap, justifyContent: 'center', flexWrap: 'wrap' }}>
    {cards.map((c, i) => (
      <span key={i} className="cdx-anim-deal" style={{ display: 'inline-flex', animationDelay: `${120 + i * 70}ms`,
            transform: mark === i ? 'translateY(-8px)' : 'none' }}>
        <PlayingCard card={c} size={size} highlight={mark === i} />
      </span>
    ))}
  </div>
);
const Arrow = () => (
  <svg viewBox="0 0 24 24" width="26" height="26" aria-hidden="true" fill="none" stroke="var(--brand-ink)" strokeWidth="2.6"
       strokeLinecap="round" strokeLinejoin="round"><path d="M4 12h15M13 6l6 6-6 6" /></svg>
);

const GUIDES = {
  countdown: [
    { title: 'Turn your row face up', text: 'Everyone gets a row of face-down cards: Ace, 2, 3 … up to 10. Turn your whole row face up to go out.',
      art: () => <Fan cards={[C('A', 'H'), null, C('3', 'C'), null, null, C('6', 'D'), null]} /> },
    { title: 'Take a card', text: 'On your turn, take the top card of the discard pile, or draw one from the deck.',
      art: () => <div style={{ display: 'flex', gap: 16, justifyContent: 'center', alignItems: 'center' }}><Fan cards={[null]} size="md" /><span style={{ color: 'var(--fg-muted)' }}>or</span><Fan cards={[C('7', 'H')]} size="md" /></div> },
    { title: 'Put it in its spot', text: 'A 7 goes on your 7 spot. The card that was there flips up into your hand: play it the same way. Keep going!',
      art: () => <div style={{ display: 'flex', gap: 10, justifyContent: 'center', alignItems: 'center' }}><Fan cards={[C('7', 'H')]} size="md" /><Arrow /><Fan cards={[C('5', 'S'), C('6', 'D'), C('7', 'H'), null]} mark={2} /></div> },
    { title: 'Kings, Jacks and Queens', text: 'Kings are wild: put one on any face-down spot. Jacks and Queens are dead: they end your turn, and so does a card whose spot is already face up.',
      art: () => <div style={{ display: 'flex', gap: 18, justifyContent: 'center' }}><Fan cards={[C('K', 'S')]} size="md" mark={0} /><Fan cards={[C('J', 'D'), C('Q', 'C')]} size="md" /></div> },
    { title: 'Going out', text: 'When someone turns their whole row up, everyone else gets one last turn. Everyone who went out plays the next round with one card fewer. First to go out with just one card wins!',
      art: () => <Fan cards={[C('A', 'S')]} size="lg" mark={0} /> },
  ],
  gofish: [
    { title: 'Collect books', text: 'A book is all four cards of one rank, like four 7s. Whoever makes the most books wins.',
      art: () => <Fan cards={[C('7', 'S'), C('7', 'H'), C('7', 'D'), C('7', 'C')]} size="md" /> },
    { title: 'Ask someone', text: 'On your turn, tap a card in your hand, then tap a player to ask them for that rank.',
      art: () => <div style={{ display: 'flex', gap: 10, justifyContent: 'center', alignItems: 'center' }}><Fan cards={[C('4', 'C'), C('9', 'H'), C('9', 'S')]} mark={1} /><span style={{ fontWeight: 800 }}>“any 9s?”</span></div> },
    { title: 'Got some? Go again', text: 'If they have any, they hand them all over and you go again.',
      art: () => <div style={{ display: 'flex', gap: 10, justifyContent: 'center', alignItems: 'center' }}><Fan cards={[C('9', 'D'), C('9', 'C')]} /><Arrow /><span style={{ fontWeight: 800 }}>your hand</span></div> },
    { title: 'Go fish!', text: 'If they have none, draw one from the pond. Drew the one you asked for? Go again. If not, it is the next player’s turn.',
      art: () => <div style={{ display: 'flex', gap: 10, justifyContent: 'center', alignItems: 'center' }}><Fan cards={[null, null, null]} /><span style={{ fontWeight: 900, fontSize: 22, color: 'var(--brand-ink)' }}>go fish!</span></div> },
  ],
  spades: [
    { title: 'Win the most books', text: 'A game is 13 books. A book is one card from each player. Win the most books to win the game. Playing with a partner? Your books count together.',
      art: () => <Fan cards={[C('9', 'H'), C('K', 'H'), C('4', 'H'), C('2', 'H')]} size="md" mark={1} /> },
    { title: 'Follow suit', text: 'The first card of a book sets the suit. Everyone has to play that suit if they have it.',
      art: () => <div style={{ display: 'flex', gap: 10, justifyContent: 'center', alignItems: 'center' }}><Fan cards={[C('8', 'D')]} size="md" /><Arrow /><Fan cards={[C('3', 'D'), C('J', 'D')]} /></div> },
    { title: 'Spades beat everything', text: 'The highest card of the suit led wins the book… unless someone played a spade. Then the highest spade wins.',
      art: () => <Fan cards={[C('9', 'H'), C('A', 'H'), C('2', 'S')]} size="md" mark={2} /> },
    { title: 'Breaking spades', text: 'You can’t lead with a spade until someone has played one on another suit, or spades are all you have left.',
      art: () => <Fan cards={[C('5', 'C'), C('3', 'S')]} size="md" mark={1} /> },
    { title: 'Ghost hands', text: 'No computers? Four hands are dealt face down. Pick one; the rest sit out. With two players you can then play the two leftover hands, and whoever lost picks first.',
      art: () => <Fan cards={[null, null, null, null]} size="md" />, only: (v) => v && v.mode === 'ghosts' },
  ],
  euchre: [
    { title: 'Partners, five books', text: 'Four players, two teams: your partner sits across from you. Only 9s up to Aces are used. Everyone gets five cards, and each hand is five books.',
      art: () => <Fan cards={[C('9', 'S'), C('10', 'H'), C('J', 'C'), C('Q', 'D'), C('A', 'S')]} size="md" /> },
    { title: 'Picking trump', text: 'One card is turned up. In turn, each player can tell the dealer to pick it up (its suit becomes trump) or pass. If everyone passes, it is turned down and anyone may name a different suit.',
      art: () => <div style={{ display: 'flex', gap: 14, justifyContent: 'center', alignItems: 'center' }}><Fan cards={[null, null, null]} /><Fan cards={[C('K', 'H')]} size="md" mark={0} /></div> },
    { title: 'Stuck dealer', text: 'If nobody names trump, the dealer has to. Or the dealer can ask to throw the hand in: if anyone agrees, the cards are thrown in and the deal moves on.',
      art: () => <div style={{ display: 'flex', gap: 10, justifyContent: 'center', alignItems: 'center' }}><Fan cards={[null, null, null, null, null]} /><span style={{ fontWeight: 800 }}>“throw it in?”</span></div> },
    { title: 'The bowers', text: 'The Jack of trump is the best card. The other Jack of the same colour is next, and it counts as trump. Then Ace, King, Queen, 10 and 9 of trump.',
      art: () => <div style={{ display: 'grid', gap: 6, justifyItems: 'center' }}><Fan cards={[C('J', 'H'), C('J', 'D'), C('A', 'H'), C('K', 'H')]} size="md" mark={0} /><span style={{ fontSize: 12, color: 'var(--fg-muted)' }}>hearts are trump</span></div> },
    { title: 'Follow suit', text: 'Play the suit that was led if you can (the second-best Jack counts as trump, not its own suit). The highest trump wins the book, otherwise the highest card of the suit led.',
      art: () => <div style={{ display: 'flex', gap: 10, justifyContent: 'center', alignItems: 'center' }}><Fan cards={[C('A', 'S')]} size="md" /><Arrow /><Fan cards={[C('9', 'S'), C('Q', 'S')]} /></div> },
    { title: 'Points to 10', text: 'The team that picked trump needs 3 books: 1 point, or 2 for all five. Fewer than 3 and they are euchred: the other team gets 2. Go alone (your partner sits out) and win all five for 4. First team to 10 wins.',
      art: () => <div style={{ display: 'flex', gap: 18, justifyContent: 'center', alignItems: 'center', fontWeight: 900, fontSize: 28 }}><span>1</span><span>2</span><span style={{ color: 'var(--brand-ink)' }}>4</span></div> },
  ],
  klondike: [
    { title: 'Aces up to Kings', text: 'Win by moving every card up to the four piles at the top: one pile per suit, from the Ace up to the King.',
      art: () => <Fan cards={[C('A', 'H'), C('2', 'H'), C('3', 'H'), C('4', 'H')]} size="md" mark={3} /> },
    { title: 'Build down, red on black', text: 'In the seven columns, put a card on one that is one higher and the other colour: a red 6 on a black 7. Only a King can start an empty column.',
      art: () => <div style={{ display: 'flex', gap: 10, justifyContent: 'center', alignItems: 'center' }}><Fan cards={[C('6', 'D')]} size="md" /><Arrow /><Fan cards={[C('8', 'H'), C('7', 'C')]} /></div> },
    { title: 'Tap to move', text: 'Tap a card to pick it up, along with every card on top of it, then tap where it goes. Tap it twice and it goes to its best spot by itself. A card turns over when the cards on it move away.',
      art: () => <Fan cards={[null, null, C('9', 'S'), C('8', 'D')]} size="md" mark={2} /> },
    { title: 'The stock', text: 'Stuck? Tap the face-down stock to turn up one card, or three, depending on how you started. When it runs out, tap again to turn the pile over. Undo takes moves back.',
      art: () => <div style={{ display: 'flex', gap: 14, justifyContent: 'center', alignItems: 'center' }}><Fan cards={[null]} size="md" /><Fan cards={[C('5', 'C'), C('J', 'H'), C('2', 'S')]} mark={2} /></div> },
  ],
  freecell: [
    { title: 'Aces up to Kings', text: 'Every card starts face up in eight columns. Win by moving them all to the four piles at the top right, one per suit, from Ace to King.',
      art: () => <Fan cards={[C('A', 'S'), C('2', 'S'), C('3', 'S')]} size="md" mark={2} /> },
    { title: 'Build down, red on black', text: 'Put a card on one that is one higher and the other colour. Any card can go in an empty column.',
      art: () => <div style={{ display: 'flex', gap: 10, justifyContent: 'center', alignItems: 'center' }}><Fan cards={[C('9', 'H')]} size="md" /><Arrow /><Fan cards={[C('J', 'D'), C('10', 'S')]} /></div> },
    { title: 'Four free cells', text: 'The four spaces at the top left each hold one card while you dig out the one you need. Keep them free when you can.',
      art: () => <Fan cards={[C('Q', 'C'), null, null, null]} size="md" mark={0} /> },
    { title: 'Moving runs', text: 'A run in order moves together if there is room to do it a card at a time: more free cells and empty columns mean longer runs. The page tells you how many right now.',
      art: () => <Fan cards={[C('7', 'S'), C('6', 'H'), C('5', 'C'), C('4', 'D')]} size="md" mark={0} /> },
  ],
};
const GAME_TITLE = { countdown: 'Countdown', gofish: 'Go Fish', spades: 'Spades', euchre: 'Euchre', klondike: 'Klondike', freecell: 'FreeCell' };

function RulesGuide({ game, view, onClose }) {
  const steps = (GUIDES[game] || []).filter((s) => !s.only || s.only(view));
  const [i, setI] = React.useState(0);
  const [never, setNever] = React.useState(guideHidden(game));
  const close = () => { hideGuide(game, never); onClose(); };
  const step = steps[i];
  if (!step) return null;
  const last = i === steps.length - 1;
  return (
    <div role="dialog" aria-modal="true" aria-label={`how to play ${GAME_TITLE[game]}`} className="cdx-anim-slide"
         style={{ position: 'fixed', inset: 0, zIndex: 1100, display: 'grid', placeItems: 'center', paddingLeft: 16, paddingRight: 16,
                  background: 'color-mix(in srgb, var(--card) 60%, transparent)', backdropFilter: 'blur(4px)' }}>
      <div className="cdx-anim-pop" style={{ width: 'min(520px, 100%)', borderRadius: 18, background: 'var(--card)', overflow: 'hidden',
                                              border: '1px solid var(--border)', boxShadow: '0 24px 64px rgba(0,0,0,.28)' }}>
        <div style={{ padding: '14px 18px', background: 'var(--brand)', color: 'var(--brand-fg)', display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
          <b style={{ fontSize: 15 }}>how to play {GAME_TITLE[game]}</b>
          <span style={{ fontSize: 12, fontVariantNumeric: 'tabular-nums' }}>{i + 1} of {steps.length}</span>
        </div>
        <div key={i} className="cdx-anim-slide" style={{ padding: '22px 22px 10px', display: 'grid', gap: 16, minHeight: 250, alignContent: 'start' }}>
          <div style={{ minHeight: 110, display: 'grid', placeItems: 'center', padding: '10px 0', borderRadius: 12, background: 'var(--sunken)' }}>
            {step.art()}
          </div>
          <div style={{ fontSize: 24, fontWeight: 900, letterSpacing: '-0.01em' }}>{step.title}</div>
          <div style={{ fontSize: 15, lineHeight: 1.5, color: 'var(--fg)' }}>{step.text}</div>
        </div>
        <div style={{ display: 'flex', gap: 6, justifyContent: 'center', paddingBottom: 6 }} aria-hidden="true">
          {steps.map((_, k) => (
            <span key={k} style={{ width: k === i ? 18 : 7, height: 7, borderRadius: 4, transition: 'width 200ms',
                                   background: k === i ? 'var(--brand)' : 'var(--border-strong)' }} />
          ))}
        </div>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10, padding: '12px 18px 16px', flexWrap: 'wrap' }}>
          <label style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 13, color: 'var(--fg-muted)', cursor: 'pointer' }}>
            <input type="checkbox" checked={never} onChange={(e) => setNever(e.target.checked)} />
            never show this again
          </label>
          <div style={{ display: 'flex', gap: 6 }}>
            {i > 0 && <Button onClick={() => setI(i - 1)}>back</Button>}
            {!last && <Button onClick={close}>skip</Button>}
            <Button variant="primary" onClick={() => (last ? close() : setI(i + 1))}>{last ? 'let’s play!' : 'next'}</Button>
          </div>
        </div>
      </div>
    </div>
  );
}

/* The guide for a game: open at the start (unless hidden), and a button. */
function useRulesGuide(game) {
  const [open, setOpen] = React.useState(() => !guideHidden(game));
  return { open, show: () => setOpen(true), hide: () => setOpen(false) };
}
const HowToButton = ({ onClick }) => (
  <div style={{ display: 'flex', justifyContent: 'flex-end', marginBottom: -8 }}>
    <button type="button" onClick={onClick}
            style={{ border: 'none', background: 'transparent', color: 'var(--brand-ink)', fontSize: 12, fontWeight: 600, cursor: 'pointer', padding: 0 }}>
      how to play
    </button>
  </div>
);

/* ── Countdown ────────────────────────────────────────────────────── */
async function countdownStep(e, api) {
  const d = api.copy();
  switch (e.event) {
    case 'round_start':
      return 'stop';
    case 'took': {
      d.turn = e.player; d.hand = null;
      if (e.source === 'draw') d.deck_count = Math.max(0, (d.deck_count || 1) - 1); else d.discard_top = null;
      const f = api.fly(e.card, e.source === 'draw' ? 'deck' : 'discard', 'hand', { up: e.source !== 'draw', turnTo: true, ms: 460 });
      api.setBoard(d);
      await f;
      api.setBoard({ ...api.copy(), hand: e.card, turn: e.player });
      await api.wait(200);
      return null;
    }
    case 'laid': {
      const slot = `slot-${e.player}-${e.slot}`;
      const f = api.fly(e.card, 'hand', slot, { up: true, ms: 420 });
      d.hand = null; api.setBoard(d);
      await f;
      const d2 = api.copy();
      const p = d2.players.find((x) => x.id === e.player);
      if (p) p.slots[e.slot - 1] = e.card;
      api.setBoard(d2);
      await api.wait(150);
      await api.fly(e.revealed, slot, 'hand', { up: !!e.swapped_king, turnTo: true, ms: 480 });   // what was under it turns over
      api.setBoard({ ...api.copy(), hand: e.revealed });
      await api.wait(200);
      return null;
    }
    case 'discarded': {
      const f = api.fly(e.card, 'hand', 'discard', { up: true, ms: 420 });
      d.hand = null; api.setBoard(d);
      await f;
      api.setBoard({ ...api.copy(), discard_top: e.card });
      await api.wait(160);
      return null;
    }
    case 'went_out':
      api.banner(`${nameOf(d, e.player)} turned every card up!`, 'ok', 1300);
      await api.wait(1300);
      return null;
    case 'reshuffle':
      api.banner('the discard pile is shuffled back into the deck', 'plain', 900);
      await api.wait(900);
      return null;
    default:
      return null;
  }
}

function countdownAnnounce(v, was, api) {
  const me = api.me;
  if (v.phase === 'game_over' && was.phase !== 'game_over') {
    api.overlay(winOverlay(v.winners.map((id) => nameOf(v, id)), v.winners.includes(me)));
  } else if (v.phase === 'round_over' && was.phase !== 'round_over') {
    const out = v.players.filter((x) => x.done).map((x) => x.name);
    api.overlay({ title: `round ${v.round} over`, tone: 'plain', ms: 2600,
                  sub: out.length ? `${out.join(' and ')} turned every card up and drop${out.length > 1 ? '' : 's'} a card` : 'nobody went out' });
  } else if ((v.phase === 'choose_source' || v.phase === 'place_king') && v.turn === me && (was.turn !== me || was.round !== v.round)) {
    const last = v.last_turns.length > 0 || v.players.some((x) => x.done);
    api.overlay({ title: last ? 'last turn!' : 'your turn', sub: 'take the discard or draw from the deck' });
  } else if (v.phase === 'choose_source' && v.turn !== me && v.turn !== was.turn) {
    api.banner(`${nameOf(v, v.turn)}'s turn`);
  }
}

function CountdownRow({ p, mine, kingPick, onPick, playing, landed, round }) {
  const { Avatar } = kit();
  return (
    <div style={{ display: 'grid', gap: 6, padding: playing ? '8px 10px' : 0, borderRadius: 10,
                  background: playing ? 'var(--brand-soft)' : 'transparent', transition: 'background 300ms' }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 13 }}>
        {Avatar && <Avatar p={p} size={20} />}
        <b>{mine ? `${p.name} (you)` : p.name}</b>
        <span style={{ color: 'var(--fg-muted)' }}>{p.target} card{p.target === 1 ? '' : 's'}{p.done ? ' · all up' : ''}{p.gone ? ' · left' : ''}</span>
        {playing && <span style={{ color: 'var(--brand-ink)', fontWeight: 600 }}>playing</span>}
      </div>
      <div style={{ display: 'flex', gap: mine ? 6 : 3, flexWrap: 'wrap', paddingBottom: mine ? 16 : 0 }}>
        {p.slots.map((s, i) => {
          const pickable = kingPick && !s;
          const name = `slot-${p.id}-${i + 1}`;
          return (
            <span key={`${round}-${i}`} data-spot={name} className={landed === name ? 'cdx-anim-land' : 'cdx-anim-deal'}
                  style={{ animationDelay: landed === name ? '0ms' : `${i * 45}ms`, display: 'inline-flex' }}>
              <PlayingCard card={s} size={mine ? 'md' : 'sm'} label={mine ? SLOT_LABEL(i + 1) : null}
                           highlight={pickable} onClick={pickable ? () => onPick(i + 1) : null} />
            </span>
          );
        })}
      </div>
    </div>
  );
}

function Countdown({ view, act, me }) {
  useCdxStyle();
  const guide = useRulesGuide('countdown');
  const show = usePlayback(view, me, { step: countdownStep, announce: countdownAnnounce });
  const { board, busy } = show;
  const b = busy ? board : view;
  const ready = !busy && view.turn === me;
  const choose = ready && view.phase === 'choose_source';
  const kingPick = ready && view.phase === 'place_king';
  const mine = board.players.find((p) => p.id === me);
  const others = board.players.filter((p) => p.id !== me);
  const holder = nameOf(board, board.turn);
  const over = b.phase === 'game_over' || b.phase === 'round_over';
  const myBar = b.turn === me && !busy && !over;
  const barText = b.phase === 'game_over' ? 'game over' : b.phase === 'round_over' ? `round ${b.round} over`
    : kingPick ? 'a King! put it on any face-down card'
    : myBar ? (b.last_turns.length || b.players.some((x) => x.done) ? 'your last turn · take the discard or draw' : 'your turn · take the discard or draw')
    : `${holder} is playing`;
  return (
    <Card padded>
      <div ref={show.root} style={{ display: 'grid', gap: 16, position: 'relative' }}>
        <HowToButton onClick={guide.show} />
        <TurnBar mine={myBar} who={b.players.find((x) => x.id === b.turn)} text={`round ${b.round} · ${barText}`}
                 busy={busy} onSkip={show.skip} live={!over} />
        <div style={{ display: 'flex', gap: 20, alignItems: 'flex-end', flexWrap: 'wrap' }}>
          <div style={{ display: 'grid', justifyItems: 'center', gap: 4 }}>
            <span data-spot="deck" style={{ display: 'inline-flex' }} className={choose ? 'cdx-glow' : ''}>
              <PlayingCard card={null} size="lg" onClick={choose ? () => act({ kind: 'draw' }) : null} highlight={choose} />
            </span>
            <span style={{ fontSize: 11, color: 'var(--fg-muted)' }}>deck · {board.deck_count}</span>
          </div>
          <div style={{ display: 'grid', justifyItems: 'center', gap: 4 }}>
            <span data-spot="discard" style={{ display: 'inline-flex' }} className={show.landed === 'discard' ? 'cdx-anim-land' : ''}>
              {board.discard_top
                ? <PlayingCard card={board.discard_top} size="lg" onClick={choose ? () => act({ kind: 'take_discard' }) : null} highlight={choose} />
                : <span style={{ width: 72, height: 101, border: '1px dashed var(--border-strong)', borderRadius: 6 }} />}
            </span>
            <span style={{ fontSize: 11, color: 'var(--fg-muted)' }}>discard</span>
          </div>
          <div style={{ display: 'grid', justifyItems: 'center', gap: 4 }}>
            <span data-spot="hand" style={{ display: 'inline-flex' }} className={show.landed === 'hand' ? 'cdx-anim-land' : ''}>
              {board.hand
                ? <PlayingCard card={board.hand} size="lg" highlight />
                : <span style={{ width: 72, height: 101, border: '1px dashed var(--border)', borderRadius: 6, opacity: 0.6 }} />}
            </span>
            <span style={{ fontSize: 11, color: 'var(--fg-muted)' }}>{board.hand ? (board.turn === me ? 'your hand' : `${holder}'s hand`) : 'hand'}</span>
          </div>
          {view.phase === 'round_over' && !busy && <Button variant="primary" onClick={() => act({ kind: 'next_round' })}>next round</Button>}
        </div>
        {mine && <CountdownRow p={mine} mine kingPick={kingPick} onPick={(slot) => act({ kind: 'place_king', slot })}
                               playing={board.turn === me && !over} landed={show.landed} round={board.round} />}
        <div style={{ display: 'grid', gap: 12 }}>
          {others.map((p) => <CountdownRow key={p.id} p={p} landed={show.landed} round={board.round} playing={board.turn === p.id && !over} />)}
        </div>
        <div style={{ fontSize: 12, color: 'var(--fg-muted)', display: 'grid', gap: 2 }} aria-live="polite">
          {view.log.slice(-5).map((e, i) => <div key={i}>{describeEvent(view, e)}</div>)}
        </div>
        <TableLayer show={show} />
      </div>
      {show.overlay && <TableOverlay o={show.overlay} onClose={show.dismiss} />}
      {guide.open && <RulesGuide game={view.game} view={view} onClose={guide.hide} />}
    </Card>
  );
}

/* ── Go Fish ──────────────────────────────────────────────────────── */
const RANK_WORD = { A: 'aces', J: 'jacks', Q: 'queens', K: 'kings' };
const rankWord = (r) => RANK_WORD[r] || `${r}s`;
const seatNameOf = (b, id) => ((b.seats || b.players || []).find((s) => s.id === id) || {}).name || 'someone';
const spoken = (n) => String(n).replace(/ \(computer\)$/, '');      // how a player is named out loud

async function goFishStep(e, api) {
  const me = api.me;
  const name = (id) => spoken(seatNameOf(api.board(), id));
  const seat = (b, id) => b.seats.find((s) => s.id === id) || { cards: 0, books: [] };
  switch (e.event) {
    case 'gave':
    case 'go_fish': {
      await api.say(`seat-${e.player}`, `${e.target === me ? 'you' : name(e.target)}, any ${rankWord(e.rank)}?`, { ms: 950 });
      if (e.event === 'go_fish') {
        await api.say(`seat-${e.target}`, 'go fish!', { tone: 'brand', big: true, ms: 1000 });
        return null;
      }
      await api.say(`seat-${e.target}`, `yes · ${e.count}`, { tone: 'ok', ms: 650 });
      const shown = e.player === me || e.target === me;
      const flights = [];
      for (let i = 0; i < e.count; i++) {
        flights.push(api.fly(shown ? { rank: e.rank, suit: null } : null, `seat-${e.target}`, `seat-${e.player}`,
                             { up: shown, ms: 520, w: 46, h: 64 }));
        await api.wait(110);
      }
      const d = api.copy();
      seat(d, e.target).cards -= e.count;
      if (e.target === me) d.hand = d.hand.filter((c) => c.rank !== e.rank);
      api.setBoard(d);
      await Promise.all(flights);
      const d2 = api.copy();
      seat(d2, e.player).cards += e.count;
      if (e.player === me) d2.hand = [...d2.hand, ...Array.from({ length: e.count }, () => ({ rank: e.rank, suit: null }))];
      api.setBoard(d2);
      await api.wait(200);
      return null;
    }
    case 'fished':
    case 'drew': {
      const f = api.fly(null, 'pond', `seat-${e.player}`, { up: false, ms: 520, w: 46, h: 64 });
      const d = api.copy(); d.pond = Math.max(0, d.pond - 1); api.setBoard(d);
      await f;
      const d2 = api.copy(); seat(d2, e.player).cards += 1; api.setBoard(d2);
      if (e.event === 'fished' && e.lucky) {
        await api.say(`seat-${e.player}`, 'the one they wanted! go again', { tone: 'ok', ms: 1100 });
      }
      await api.wait(150);
      return null;
    }
    case 'book': {
      await api.say(`seat-${e.player}`, `a book of ${rankWord(e.rank)}!`, { tone: 'ok', big: true, ms: 900 });
      const flights = [];
      for (let i = 0; i < 4; i++) {
        flights.push(api.fly({ rank: e.rank, suit: 'SHDC'[i] }, `seat-${e.player}`, `books-${e.player}`, { up: true, ms: 480, w: 34, h: 48 }));
        await api.wait(80);
      }
      const d = api.copy();
      const s = seat(d, e.player);
      s.cards = Math.max(0, s.cards - 4);
      if (e.player === me) d.hand = d.hand.filter((c) => c.rank !== e.rank);
      api.setBoard(d);
      await Promise.all(flights);
      const d2 = api.copy(); seat(d2, e.player).books = [...seat(d2, e.player).books, e.rank]; api.setBoard(d2);
      await api.wait(200);
      return null;
    }
    default:
      return null;
  }
}

function goFishAnnounce(v, was, api) {
  const me = api.me;
  if (v.finished && !was.finished) {
    api.overlay(winOverlay(v.winners.map((id) => seatNameOf(v, id)), v.winners.includes(me)));
  } else if (!v.finished && v.turn === me && was.turn !== me) {
    api.overlay({ title: 'your turn', sub: 'pick a card from your hand, then who to ask for that rank' });
  } else if (!v.finished && v.turn === me && was.turn === me && v.log_n !== was.log_n) {
    api.banner('go again!', 'ok');
  } else if (!v.finished && v.turn !== me && v.turn !== was.turn) {
    api.banner(`${seatNameOf(v, v.turn)}'s turn`);
  }
}

function GoFish({ view, act, me }) {
  useCdxStyle();
  const guide = useRulesGuide('gofish');
  const [rank, setRank] = React.useState(null);
  const show = usePlayback(view, me, { step: goFishStep, announce: goFishAnnounce });
  const { board, busy } = show;
  const myTurn = view.turn === me && !view.finished && !busy;
  const others = board.seats.filter((s) => s.id !== me);
  const myRanks = [...new Set(view.hand.map((c) => c.rank))];
  React.useEffect(() => { if (rank && !myRanks.includes(rank)) setRank(null); }, [view.hand.length]);
  const say = (e) => {
    const n = (id) => seatNameOf(view, id);
    switch (e.event) {
      case 'gave': return `${n(e.player)} asked ${n(e.target)} for ${rankWord(e.rank)} and got ${e.count}`;
      case 'go_fish': return `${n(e.player)} asked ${n(e.target)} for ${rankWord(e.rank)}: go fish!`;
      case 'fished': return e.lucky ? `${n(e.player)} fished the one they wanted and goes again` : '';
      case 'book': return `${n(e.player)} made a book of ${rankWord(e.rank)}`;
      case 'drew': return `${n(e.player)} drew from the pond`;
      default: return '';
    }
  };
  const mySeat = board.seats.find((s) => s.id === me) || { books: [] };
  const turnName = seatNameOf(board, (busy ? board : view).turn);
  const barText = view.finished && !busy ? 'game over'
    : myTurn ? (rank ? `ask someone for ${rankWord(rank)}` : 'your turn · pick a card, then who to ask')
    : `${turnName} is playing`;
  const { Avatar } = kit();
  return (
    <Card padded>
      <div ref={show.root} style={{ display: 'grid', gap: 16, position: 'relative' }}>
        <HowToButton onClick={guide.show} />
        <TurnBar mine={myTurn} who={board.seats.find((s) => s.id === board.turn)} text={barText}
                 busy={busy} onSkip={show.skip} live={!view.finished} />
        <div style={{ display: 'flex', gap: 12, flexWrap: 'wrap', alignItems: 'stretch' }}>
          {others.map((s) => {
            const askable = myTurn && rank && s.cards > 0;
            const playing = board.turn === s.id && !view.finished;
            return (
              <button key={s.id} type="button" data-spot={`seat-${s.id}`} disabled={!askable}
                      onClick={() => { act({ kind: 'ask', target: s.id, rank }); setRank(null); }}
                      className={askable ? 'cdx-glow' : ''}
                      style={{ padding: '10px 12px', borderRadius: 10, textAlign: 'left', cursor: askable ? 'pointer' : 'default', minWidth: 140,
                               border: `1px solid ${askable ? 'var(--brand)' : 'var(--border)'}`,
                               background: playing ? 'var(--brand-soft)' : 'var(--card)', color: 'var(--fg)', display: 'grid', gap: 6 }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: 6, fontWeight: 600 }}>
                  {Avatar && <Avatar p={s} size={20} />}{s.name}{playing ? <span style={{ color: 'var(--brand-ink)' }}>· playing</span> : null}
                </div>
                <div style={{ display: 'flex', gap: 2 }} aria-label={`${s.cards} cards`}>
                  {Array.from({ length: Math.min(s.cards, 12) }).map((_, i) => (
                    <span key={i} style={{ width: 10, height: 16, borderRadius: 2, border: '1px solid var(--border-strong)',
                                          background: 'repeating-linear-gradient(45deg, var(--brand-soft) 0 3px, var(--sunken) 3px 6px)' }} />
                  ))}
                  <span style={{ fontSize: 12, color: 'var(--fg-muted)', marginLeft: 4 }}>{s.cards}</span>
                </div>
                <div data-spot={`books-${s.id}`} style={{ fontSize: 12, color: 'var(--fg-muted)', minHeight: 16 }}>
                  books {s.books.length ? s.books.join(' ') : 'none yet'}
                </div>
              </button>
            );
          })}
          <div data-spot="pond" style={{ display: 'grid', justifyItems: 'center', alignContent: 'center', gap: 4, padding: '0 8px' }}>
            <PlayingCard card={null} />
            <span style={{ fontSize: 11, color: 'var(--fg-muted)' }}>pond · {board.pond}</span>
          </div>
        </div>
        <div data-spot={`seat-${me}`} style={{ padding: board.turn === me ? '8px 10px' : 0, borderRadius: 10,
             background: board.turn === me && !view.finished ? 'var(--brand-soft)' : 'transparent' }}>
          <div data-spot={`books-${me}`} style={{ fontSize: 12, color: 'var(--fg-muted)', marginBottom: 6 }}>
            your hand · books {mySeat.books.length ? mySeat.books.join(' ') : 'none yet'}
          </div>
          <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap' }}>
            {(busy ? board.hand : view.hand).map((card, i) => (
              <span key={`${card.rank}${card.suit}${i}`} className="cdx-anim-deal" style={{ display: 'inline-flex', animationDelay: `${Math.min(i, 12) * 30}ms` }}>
                <PlayingCard card={card} highlight={rank === card.rank} onClick={myTurn ? () => setRank(card.rank) : null} />
              </span>
            ))}
            {!(busy ? board.hand : view.hand).length && <span style={{ fontSize: 12, color: 'var(--fg-muted)' }}>no cards</span>}
          </div>
        </div>
        <div style={{ fontSize: 12, color: 'var(--fg-muted)', display: 'grid', gap: 2 }} aria-live="polite">
          {view.log.map(say).filter(Boolean).slice(-5).map((t, i) => <div key={i}>{t}</div>)}
        </div>
        <TableLayer show={show} />
      </div>
      {show.overlay && <TableOverlay o={show.overlay} onClose={show.dismiss} />}
      {guide.open && <RulesGuide game={view.game} view={view} onClose={guide.hide} />}
    </Card>
  );
}

/* ── Spades ───────────────────────────────────────────────────────────
 * House rules: no bids or points, a game is one deal of 13 books, the most
 * books wins; the table keeps a tally. Ghost hands: four hands dealt face
 * down, each player picks one, the rest are set aside. */
const handWord = (i) => `hand ${i + 1}`;
const teamLabel = (b, t) => b.players.filter((p) => p.team === t).map((p) => (p.id === b.you ? 'you' : spoken(p.name))).join(' & ');

async function spadesStep(e, api) {
  const me = api.me;
  const name = (id) => (id === me ? 'you' : spoken(seatNameOf(api.board(), id)));
  const player = (b, id) => b.players.find((p) => p.id === id);
  switch (e.event) {
    case 'deal':
      return 'stop';                                         // a new game: the view takes over
    case 'pick': {
      const who = name(e.player);
      await api.say(`pickhand-${e.hand}`, `${who === 'you' ? 'you take' : `${who} takes`} ${handWord(e.hand)}`, { tone: 'brand', ms: 800 });
      const f = api.fly(null, `pickhand-${e.hand}`, `seat-${e.player}`, { up: false, ms: 520, w: 46, h: 64 });
      const d = api.copy();
      (d.pick || []).forEach((h) => { if (h.index === e.hand) h.taken_by = e.player; });
      const p = player(d, e.player);
      if (p) p.hand_index = e.hand;
      api.setBoard(d);
      await f;
      await api.wait(150);
      return null;
    }
    case 'play': {
      const mine = e.player === me;
      const from = mine ? `card-${e.card.rank}${e.card.suit}` : `seat-${e.player}`;
      const f = api.fly(e.card, from, `trick-${e.player}`, { up: mine, turnTo: true, ms: 440 });
      const d = api.copy();
      if (!d.trick.length) d.last_trick = [];
      if (mine) d.hand = d.hand.filter((c) => !(c.rank === e.card.rank && c.suit === e.card.suit));
      const p = player(d, e.player);
      if (p) p.cards = Math.max(0, p.cards - 1);
      api.setBoard(d);
      await f;
      const d2 = api.copy();
      d2.trick = [...d2.trick, { player: e.player, card: e.card }];
      api.setBoard(d2);
      await api.wait(160);
      return null;
    }
    case 'broken':
      api.banner(`${name(e.player) === 'you' ? 'you broke spades!' : 'spades are broken!'}`, 'brand', 1200);
      await api.wait(700);
      return null;
    case 'book': {
      const who = name(e.player);
      await api.say(`trick-${e.player}`, who === 'you' ? `you take book ${e.book}!` : `${who} takes book ${e.book}`,
                    { tone: 'ok', ms: 900, big: e.player === me });
      const d = api.copy();
      const flights = d.trick.map((t) => api.fly(t.card, `trick-${t.player}`, `books-${e.player}`,
                                                 { up: true, turnTo: false, ms: 520, w: 30, h: 42 }));
      d.trick = [];
      d.last_trick = [];
      api.setBoard(d);
      await Promise.all(flights);
      const d2 = api.copy();
      const p = player(d2, e.player);
      if (p) p.books += 1;
      d2.book_no = e.book;
      if (d2.team_books && p && p.team != null) d2.team_books[p.team] += 1;
      api.setBoard(d2);
      if (e.book === 12) api.banner('last book!', 'brand', 1200);
      await api.wait(220);
      return null;
    }
    default:
      return null;
  }
}

function spadesAnnounce(v, was, api) {
  const me = api.me;
  const name = (id) => spoken(seatNameOf(v, id));
  if (v.phase === 'over' && was.phase !== 'over' && was.phase) {
    const mine = v.winners.includes(me);
    const books = v.teams
      ? [0, 1].map((t) => `${teamLabel(v, t)} ${v.team_books[t]}`).join(' · ')
      : v.players.map((p) => `${p.id === me ? 'you' : spoken(p.name)} ${p.books}`).join(' · ');
    const title = mine ? (v.winners.length > 1 && !v.teams ? 'you tie for the win!' : 'you win!')
      : v.teams ? `${teamLabel(v, v.players.find((p) => p.id === v.winners[0]).team)} win!`
      : `${v.winners.map(name).join(' and ')} win${v.winners.length > 1 ? '' : 's'}!`;
    api.overlay({ title, sub: `books: ${books}`, burst: mine, tone: mine ? 'brand' : 'plain', ms: 3200 });
    return;
  }
  const fresh = was.game_no != null && v.game_no !== was.game_no;
  if (v.phase === 'pick' && v.turn === me && (fresh || was.turn !== me || was.phase !== 'pick')) {
    api.overlay({ title: v.round === 'ghosts' ? 'the ghost hands' : 'pick a hand',
                  sub: v.round === 'ghosts' ? 'choose one of the two hands nobody played' : 'four hands, face down: choose yours',
                  ms: 1900 });
  } else if (v.phase === 'pick' && v.turn !== me && v.turn !== was.turn) {
    api.banner(`${name(v.turn)} is picking a hand`, 'plain', 1300);
  } else if (v.phase === 'play' && v.turn === me && (was.turn !== me || was.phase !== 'play')) {
    if (!v.trick.length) {
      api.overlay({ title: v.book_no === 12 ? 'last book: your lead' : 'your lead',
                    sub: v.broken ? 'lead any card' : 'spades aren\'t broken yet: lead another suit if you can', ms: 1400 });
    } else {
      api.banner('your play · follow suit if you can');
    }
  } else if (v.phase === 'play' && fresh) {
    api.overlay({ title: `game ${v.game_no}`, sub: `${name(v.turn)} leads`, tone: 'plain', ms: 1500 });
  } else if (v.phase === 'play' && v.turn !== me && (was.phase === 'pick' || was.game_no == null)) {
    api.banner(`${name(v.turn)} leads`, 'plain', 1300);
  }
}

function BookPile({ n }) {
  return (
    <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
      <span style={{ position: 'relative', width: 30 + Math.min(n, 13) * 3, height: 42 }} aria-hidden="true">
        {Array.from({ length: Math.min(n, 13) }).map((_, i) => (
          <span key={i} style={{ position: 'absolute', left: i * 3, top: 0, width: 30, height: 42, borderRadius: 4,
                                 border: '1px solid var(--border-strong)',
                                 background: 'repeating-linear-gradient(45deg, var(--brand-soft) 0 4px, var(--sunken) 4px 8px)' }} />
        ))}
        {!n && <span style={{ position: 'absolute', inset: 0, width: 30, borderRadius: 4, border: '1px dashed var(--border)' }} />}
      </span>
      <b style={{ fontSize: 16, fontVariantNumeric: 'tabular-nums' }}>{n}</b>
    </span>
  );
}

function HandStack({ label, glow, onClick, takenBy, spotName }) {
  const { Avatar } = kit();
  const inner = (
    <span data-spot={spotName} style={{ position: 'relative', display: 'inline-block', width: 64, height: 76 }}>
      {[0, 1, 2].map((i) => (
        <span key={i} style={{ position: 'absolute', left: i * 7, top: i * 3, width: 46, height: 64, borderRadius: 6,
                               border: '1px solid var(--border-strong)', transform: `rotate(${(i - 1) * 6}deg)`,
                               background: 'repeating-linear-gradient(45deg, var(--brand-soft) 0 6px, var(--sunken) 6px 12px)' }} />
      ))}
    </span>
  );
  return (
    <div style={{ display: 'grid', justifyItems: 'center', gap: 6, opacity: takenBy ? 0.55 : 1 }}>
      {onClick
        ? <button type="button" onClick={onClick} className={glow ? 'cdx-glow' : ''} aria-label={`take ${label}`}
                  style={{ border: 'none', background: 'transparent', cursor: 'pointer', borderRadius: 10, padding: 6 }}>{inner}</button>
        : <span style={{ padding: 6 }}>{inner}</span>}
      <span style={{ fontSize: 12, display: 'flex', alignItems: 'center', gap: 4, color: 'var(--fg-muted)' }}>
        {takenBy ? <>{Avatar && <Avatar p={takenBy} size={16} />}{takenBy.name}</> : label}
      </span>
    </div>
  );
}

function Spades({ view, act, me }) {
  useCdxStyle();
  const guide = useRulesGuide('spades');
  const show = usePlayback(view, me, { step: spadesStep, announce: spadesAnnounce });
  const { board, busy } = show;
  const b = busy ? board : view;
  const { Avatar } = kit();
  const player = (id) => b.players.find((p) => p.id === id) || {};
  const myTurn = view.turn === me && !busy;
  const legal = new Set(myTurn && view.phase === 'play' ? view.legal.map((c) => c.rank + c.suit) : []);
  const turnName = b.turn === me ? 'you' : spoken(player(b.turn).name || 'someone');
  const book = Math.min(b.book_no + 1, b.books_total);
  const barText = b.phase === 'over' ? `game ${b.game_no} over`
    : b.phase === 'pick' ? (myTurn ? 'your pick · choose a face-down hand' : `${turnName} is picking a hand`)
    : myTurn ? (b.trick.length ? `your play · follow suit if you can · book ${book} of ${b.books_total}`
                               : `your lead${b.broken ? '' : ' · spades not broken yet'} · book ${book} of ${b.books_total}`)
    : `${turnName} ${b.trick.length ? 'is playing' : 'leads'} · book ${book} of ${b.books_total}`;
  const onTable = b.trick.length ? b.trick : busy ? [] : b.last_trick;
  const ghostsAside = b.mode === 'ghosts' && b.phase !== 'pick'
    ? [0, 1, 2, 3].filter((i) => !b.players.some((p) => p.hand_index === i)) : [];
  const humans = b.players.filter((p) => !p.bot);
  return (
    <Card padded>
      <div ref={show.root} style={{ display: 'grid', gap: 16, position: 'relative' }}>
        <HowToButton onClick={guide.show} />
        {/* the table's tally: games won */}
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center', fontSize: 13 }}>
          <b style={{ fontSize: 15 }}>game {b.game_no}{b.round === 'ghosts' ? ' · the ghost hands' : ''}</b>
          <span style={{ color: 'var(--fg-muted)' }}>· games won:</span>
          {(b.teams ? [0, 1].map((t) => ({ key: t, label: teamLabel(b, t), wins: b.players.find((p) => p.team === t).wins }))
                    : b.players.map((p) => ({ key: p.id, label: p.id === me ? 'you' : spoken(p.name), wins: p.wins })))
            .map((x) => (
              <span key={x.key} style={{ padding: '2px 10px', borderRadius: 999, background: 'var(--sunken)', fontVariantNumeric: 'tabular-nums' }}>
                {x.label} <b>{x.wins}</b>
              </span>
            ))}
        </div>
        <TurnBar mine={myTurn && b.phase !== 'over'} who={b.turn ? player(b.turn) : null} text={barText} busy={busy} onSkip={show.skip} live={b.phase !== 'over'} />

        {b.phase === 'pick' && (
          <div style={{ display: 'flex', gap: 16, flexWrap: 'wrap', justifyContent: 'center', padding: '8px 0' }}>
            {(b.pick || []).map((h) => {
              const by = h.taken_by ? player(h.taken_by) : null;
              const can = myTurn && !h.taken_by;
              return <HandStack key={h.index} spotName={`pickhand-${h.index}`} label={handWord(h.index)} takenBy={by}
                                glow={can} onClick={can ? () => act({ kind: 'pick', hand: h.index }) : null} />;
            })}
          </div>
        )}

        {b.teams && b.team_books && (
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 8 }}>
            {[0, 1].map((t) => (
              <div key={t} style={{ padding: '8px 12px', borderRadius: 8, background: 'var(--sunken)', display: 'flex', justifyContent: 'space-between',
                                    outline: player(me).team === t ? '1px solid var(--brand)' : 'none' }}>
                <span style={{ fontSize: 13 }}>{teamLabel(b, t)}</span>
                <b style={{ fontVariantNumeric: 'tabular-nums' }}>{b.team_books[t]} book{b.team_books[t] === 1 ? '' : 's'}</b>
              </div>
            ))}
          </div>
        )}

        <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap' }}>
          {b.players.map((p) => {
            const played = onTable.find((x) => x.player === p.id);
            const playing = b.turn === p.id && b.phase !== 'over';
            const won = b.phase === 'over' && b.winners.includes(p.id);
            return (
              <div key={p.id} style={{ display: 'grid', justifyItems: 'center', gap: 6, minWidth: 110, padding: '8px 6px', borderRadius: 10,
                                       background: playing || won ? 'var(--brand-soft)' : 'transparent', transition: 'background 300ms',
                                       outline: won ? '2px solid var(--brand)' : 'none' }}>
                <div data-spot={`seat-${p.id}`} style={{ display: 'flex', alignItems: 'center', gap: 4, fontSize: 13, fontWeight: playing ? 700 : 500 }}>
                  {Avatar && <Avatar p={p} size={18} />}{p.id === me ? 'you' : spoken(p.name)}{p.bot ? <span style={{ color: 'var(--fg-muted)', fontWeight: 400 }}> · computer</span> : null}
                </div>
                <span data-spot={`trick-${p.id}`} style={{ display: 'inline-flex', opacity: b.trick.length || !played ? 1 : 0.5 }}
                      className={show.landed === `trick-${p.id}` ? 'cdx-anim-land' : ''}>
                  {played ? <PlayingCard card={played.card} /> : <span style={{ width: 52, height: 73, border: '1px dashed var(--border)', borderRadius: 6 }} />}
                </span>
                <span data-spot={`books-${p.id}`} className={show.landed === `books-${p.id}` ? 'cdx-anim-land' : ''} title="books">
                  <BookPile n={p.books} />
                </span>
                <span style={{ fontSize: 11, color: 'var(--fg-muted)' }}>
                  {b.phase === 'pick' ? (p.hand_index == null ? 'picking…' : handWord(p.hand_index)) : `${p.cards} card${p.cards === 1 ? '' : 's'} left`}
                </span>
              </div>
            );
          })}
          {ghostsAside.length > 0 && (
            <div style={{ display: 'grid', justifyItems: 'center', gap: 4, padding: '8px 6px', minWidth: 100 }}>
              <div style={{ fontSize: 12, color: 'var(--fg-muted)' }}>set aside</div>
              <div style={{ display: 'flex', gap: 4 }}>
                {ghostsAside.map((i) => (
                  <span key={i} title={`ghost ${handWord(i)}`} style={{ width: 30, height: 42, borderRadius: 4, opacity: 0.6, border: '1px dashed var(--border-strong)',
                                                                       background: 'repeating-linear-gradient(45deg, var(--brand-soft) 0 4px, var(--sunken) 4px 8px)' }} />
                ))}
              </div>
              <div style={{ fontSize: 11, color: 'var(--fg-muted)' }}>
                {b.round === 'ghosts' ? 'the first game\'s hands' : `ghost hand${ghostsAside.length > 1 ? 's' : ''}`}
              </div>
            </div>
          )}
        </div>

        {b.phase === 'over' && !busy && (
          <div className="cdx-anim-slide" style={{ display: 'grid', gap: 12, padding: 14, borderRadius: 12, background: 'var(--sunken)' }}>
            <div style={{ fontWeight: 800, fontSize: 18 }}>
              {view.winners.includes(me) ? 'you won this game' : `${(view.teams ? [teamLabel(view, player(view.winners[0]).team)] : view.winners.map((id) => spoken(player(id).name))).join(' and ')} won this game`}
            </div>
            {(view.ghost_hands || []).map((gh) => (
              <div key={gh.index} style={{ display: 'grid', gap: 6 }}>
                <div style={{ fontSize: 12, color: 'var(--fg-muted)' }}>the ghost hand ({handWord(gh.index)}), nobody played it:</div>
                <div style={{ display: 'flex', gap: 3, flexWrap: 'wrap' }}>
                  {gh.cards.map((card, i) => (
                    <span key={card.rank + card.suit} className="cdx-anim-deal" style={{ display: 'inline-flex', animationDelay: `${300 + i * 90}ms` }}>
                      <PlayingCard card={card} size="sm" />
                    </span>
                  ))}
                </div>
              </div>
            ))}
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
              {view.can_play_ghosts && humans.some((p) => p.id === me) && (
                <Button variant="primary" onClick={() => act({ kind: 'ghost_round' })}>play the ghost hands</Button>
              )}
              {humans.some((p) => p.id === me) && (
                <Button variant={view.can_play_ghosts ? undefined : 'primary'} onClick={() => act({ kind: 'new_game' })}>new game</Button>
              )}
            </div>
            {view.can_play_ghosts && (
              <div style={{ fontSize: 12, color: 'var(--fg-muted)' }}>
                the ghost hands: the two hands nobody played this game. each of you picks one, the one who lost picks first.
              </div>
            )}
          </div>
        )}

        {b.phase !== 'pick' && (
          <div>
            <div style={{ fontSize: 12, color: 'var(--fg-muted)', marginBottom: 6 }}>your hand</div>
            <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap' }}>
              {b.hand.map((card, i) => {
                const ok = legal.has(card.rank + card.suit);
                return (
                  <span key={`${b.game_no}-${b.round}-${card.rank}${card.suit}`} data-spot={`card-${card.rank}${card.suit}`}
                        className="cdx-anim-deal" style={{ display: 'inline-flex', animationDelay: `${i * 35}ms` }}>
                    <PlayingCard card={card} highlight={ok} dim={myTurn && view.phase === 'play' && !ok}
                                 onClick={ok ? () => act({ kind: 'play', rank: card.rank, suit: card.suit }) : null} />
                  </span>
                );
              })}
              {!b.hand.length && <span style={{ fontSize: 12, color: 'var(--fg-muted)' }}>{b.phase === 'over' ? 'all played' : 'no cards'}</span>}
            </div>
          </div>
        )}
        <TableLayer show={show} />
      </div>
      {show.overlay && <TableOverlay o={show.overlay} onClose={show.dismiss} />}
      {guide.open && <RulesGuide game={view.game} view={view} onClose={guide.hide} />}
    </Card>
  );
}

/* ── Euchre ───────────────────────────────────────────────────────────
 * Four seats, partners across; 24 cards, five books a hand. Trump is
 * picked in two rounds (order the turned card up, or name another suit);
 * a stuck dealer names one or asks to throw the hand in, and one yes from
 * the others throws it in. Points to 10. */
const SUIT_WORD = { S: 'spades', H: 'hearts', D: 'diamonds', C: 'clubs' };
const SuitMark = ({ s, size = 18 }) => (
  <span aria-label={SUIT_WORD[s]} style={{ fontSize: size, fontWeight: 800, color: RED[s] ? 'oklch(0.55 0.2 25)' : 'var(--fg)' }}>{SUIT_GLYPH[s]}</span>
);

async function euchreStep(e, api) {
  const me = api.me;
  const name = (id) => (id === me ? 'you' : spoken(seatNameOf(api.board(), id)));
  const player = (b, id) => b.players.find((p) => p.id === id);
  const seat = (id) => `seat-${id}`;
  switch (e.event) {
    case 'deal':
      return 'stop';                                         // a new hand: the view takes over
    case 'pass':
      await api.say(seat(e.player), 'pass', { ms: 650 });
      return null;
    case 'order': {
      const d = api.copy();
      const dealer = e.player === d.dealer;
      await api.say(seat(e.player), dealer ? 'I’ll pick it up' : 'pick it up!', { tone: 'brand', ms: 900 });
      if (e.alone) await api.say(seat(e.player), 'going alone!', { tone: 'brand', ms: 900, big: true });
      api.setBoard({ ...api.copy(), trump: e.suit, maker: e.player, alone: e.alone });
      api.banner(`${SUIT_WORD[e.suit]} are trump`, 'brand', 1300);
      await api.wait(500);
      return null;
    }
    case 'pickup': {
      const f = api.fly(e.card, 'upcard', seat(e.player), { up: true, ms: 480 });
      const d = api.copy();
      d.up = null;
      const p = player(d, e.player);
      if (p) p.cards += 1;
      api.setBoard(d);
      await f;
      return null;
    }
    case 'kitty':
      api.setBoard({ ...api.copy(), up: null });
      return null;
    case 'discard': {
      const f = api.fly(null, seat(e.player), 'kitty', { up: false, ms: 420, w: 30, h: 42 });
      const d = api.copy();
      const p = player(d, e.player);
      if (p) p.cards = Math.max(0, p.cards - 1);
      api.setBoard(d);
      await f;
      return null;
    }
    case 'turn_down': {
      const d = api.copy();
      const card = d.up;
      d.up = null; d.turned_down = e.suit;
      const f = card ? api.fly(card, 'upcard', 'kitty', { up: true, turnTo: false, ms: 420, w: 30, h: 42 }) : null;
      api.setBoard(d);
      await f;
      api.banner(`turned down · name another suit`, 'plain', 1300);
      await api.wait(500);
      return null;
    }
    case 'call':
      await api.say(seat(e.player), `${SUIT_WORD[e.suit]}!`, { tone: 'brand', ms: 900, big: e.player === me });
      if (e.alone) await api.say(seat(e.player), 'going alone!', { tone: 'brand', ms: 900, big: true });
      api.setBoard({ ...api.copy(), trump: e.suit, maker: e.player, alone: e.alone });
      api.banner(`${SUIT_WORD[e.suit]} are trump`, 'brand', 1300);
      await api.wait(500);
      return null;
    case 'throw_ask':
      await api.say(seat(e.player), 'throw it in?', { tone: 'plain', ms: 1000 });
      return null;
    case 'vote':
      await api.say(seat(e.player), e.agree ? 'yes, throw it in' : 'no, play it', { tone: e.agree ? 'ok' : 'plain', ms: 900 });
      return null;
    case 'thrown_in':
      api.banner('thrown in · the deal moves on', 'plain', 1400);
      await api.wait(1200);
      return null;
    case 'stuck':
      api.banner(`${name(e.player) === 'you' ? 'you’re' : `${name(e.player)} is`} stuck: name trump`, 'plain', 1400);
      await api.wait(800);
      return null;
    case 'alone': {
      api.setBoard({ ...api.copy(), out: e.out });
      api.banner(`${name(e.player)} ${name(e.player) === 'you' ? 'go' : 'goes'} alone · ${name(e.out)} ${name(e.out) === 'you' ? 'sit' : 'sits'} out`, 'brand', 1500);
      await api.wait(900);
      return null;
    }
    case 'play': {
      const mine = e.player === me;
      const from = mine ? `card-${e.card.rank}${e.card.suit}` : seat(e.player);
      const f = api.fly(e.card, from, `trick-${e.player}`, { up: mine, turnTo: true, ms: 440 });
      const d = api.copy();
      if (!d.trick.length) d.last_trick = [];
      if (mine) d.hand = d.hand.filter((c) => !(c.rank === e.card.rank && c.suit === e.card.suit));
      const p = player(d, e.player);
      if (p) p.cards = Math.max(0, p.cards - 1);
      api.setBoard(d);
      await f;
      const d2 = api.copy();
      d2.trick = [...d2.trick, { player: e.player, card: e.card }];
      api.setBoard(d2);
      await api.wait(160);
      return null;
    }
    case 'book': {
      const who = name(e.player);
      await api.say(`trick-${e.player}`, who === 'you' ? 'your book!' : `${who} takes it`,
                    { tone: 'ok', ms: 850, big: e.player === me });
      const d = api.copy();
      const flights = d.trick.map((t) => api.fly(t.card, `trick-${t.player}`, `books-${e.player}`,
                                                 { up: true, turnTo: false, ms: 500, w: 30, h: 42 }));
      d.trick = [];
      d.last_trick = [];
      api.setBoard(d);
      await Promise.all(flights);
      const d2 = api.copy();
      const p = player(d2, e.player);
      if (p) { p.books += 1; d2.team_books[p.team] += 1; }
      d2.book_no = e.book;
      api.setBoard(d2);
      if (e.book === 4) api.banner('last book!', 'brand', 1100);
      await api.wait(220);
      return null;
    }
    case 'hand_over': {
      const b = api.board();
      const mineTeam = (player(b, me) || {}).team;
      const won = e.to === mineTeam;
      const makers = teamLabel(b, e.makers);
      const title = e.euchred ? (mineTeam === e.makers ? 'euchred!' : 'you euchred them!')
        : e.march ? (e.alone ? 'all five, alone! +4' : 'all five! +2') : `${makers} +1`;
      const sub = `${makers} took ${e.books[e.makers]} of 5 · ${teamLabel(b, e.to)} score ${e.points} · ${e.score[0]} to ${e.score[1]}`;
      api.setBoard({ ...api.copy(), score: e.score });
      api.overlay({ title, sub, burst: won && (e.march || e.euchred),
                    tone: won ? 'brand' : 'plain', ms: 2400 });
      await api.wait(2500);
      return null;
    }
    default:
      return null;
  }
}

function euchreAnnounce(v, was, api) {
  const me = api.me;
  const name = (id) => spoken(seatNameOf(v, id));
  if (v.phase === 'over' && was.phase !== 'over' && was.phase) {
    const mine = v.winners.includes(me);
    const team = v.players.find((p) => p.id === v.winners[0]).team;
    api.overlay({ title: mine ? 'you win!' : `${teamLabel(v, team)} win!`, sub: `${v.score[0]} to ${v.score[1]}`,
                  burst: mine, tone: mine ? 'brand' : 'plain', ms: 3400 });
    return;
  }
  if (v.turn !== me) {
    if (v.phase === 'play' && was.phase && was.phase !== 'play' && !v.trick.length) api.banner(`${name(v.turn)} leads`, 'plain', 1200);
    return;
  }
  const fresh = was.turn !== me || was.phase !== v.phase || was.hand_no !== v.hand_no;
  if (!fresh) return;
  if (v.phase === 'order') {
    api.overlay({ title: 'your call', sub: v.dealer === me ? 'pick up the turned card, or pass' : 'tell the dealer to pick it up, or pass', ms: 1500 });
  } else if (v.phase === 'call') {
    api.overlay({ title: v.can_pass ? 'name trump?' : 'you’re stuck', sub: v.can_pass ? 'any suit but the one turned down, or pass'
                  : v.can_throw_in ? 'name trump, or ask to throw it in' : 'nobody wanted to throw it in: name trump', ms: 1600 });
  } else if (v.phase === 'discard') {
    api.banner('you picked it up · tap a card to discard');
  } else if (v.phase === 'vote') {
    api.overlay({ title: 'throw it in?', sub: `${name(v.dealer)} is stuck and wants a new deal`, ms: 1500 });
  } else if (v.phase === 'play') {
    if (!v.trick.length) api.overlay({ title: v.book_no === 4 ? 'last book: your lead' : 'your lead', sub: `${SUIT_WORD[v.trump]} are trump`, ms: 1300 });
    else api.banner('your play · follow suit if you can');
  }
}

function Euchre({ view, act, me }) {
  useCdxStyle();
  const guide = useRulesGuide('euchre');
  const show = usePlayback(view, me, { step: euchreStep, announce: euchreAnnounce });
  const [alone, setAlone] = React.useState(false);
  const { board, busy } = show;
  const b = busy ? board : view;
  const { Avatar } = kit();
  const player = (id) => b.players.find((p) => p.id === id) || {};
  const myTurn = view.turn === me && !busy;
  React.useEffect(() => { setAlone(false); }, [view.hand_no, view.phase]);
  const legal = new Set(myTurn && (view.phase === 'play' || view.phase === 'discard') ? view.legal.map((c) => c.rank + c.suit) : []);
  const nm = (id) => (id === me ? 'you' : spoken(player(id).name || 'someone'));
  const turnName = nm(b.turn);
  const you = b.turn === me;                     // while a move plays out, it can still be yours
  const is = you ? 'are' : 'is';
  const myTeam = player(me).team;
  const book = Math.min(b.book_no + 1, b.books_total);
  const barText = b.phase === 'over' ? `game ${b.game_no} over`
    : b.phase === 'order' ? (myTurn ? (b.dealer === me ? 'your call · pick it up, or pass' : 'your call · order it up, or pass') : `${turnName} ${is} deciding on the turned card`)
    : b.phase === 'discard' ? (myTurn ? 'tap a card to discard' : `${turnName} ${is} picking a card to discard`)
    : b.phase === 'call' ? (myTurn ? (view.can_pass ? 'name trump, or pass' : 'you’re stuck: name trump') : `${turnName} ${is} choosing trump`)
    : b.phase === 'vote' ? (myTurn ? `throw it in? ${nm(b.dealer)} is stuck` : `${turnName} ${is} deciding: throw it in?`)
    : myTurn ? (b.trick.length ? `your play · follow suit if you can · book ${book} of 5` : `your lead · book ${book} of 5`)
    : `${turnName} ${b.trick.length ? `${is} playing` : you ? 'lead' : 'leads'} · book ${book} of 5`;
  const onTable = b.trick.length ? b.trick : busy ? [] : b.last_trick;
  const humans = b.players.filter((p) => !p.bot);
  const bidding = myTurn && ['order', 'call', 'vote'].includes(view.phase);
  const aloneToggle = (
    <label style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 14, cursor: 'pointer', fontWeight: 600 }}>
      <input type="checkbox" checked={alone} onChange={(e) => setAlone(e.target.checked)} />
      go alone
    </label>
  );
  return (
    <Card padded>
      <div ref={show.root} style={{ display: 'grid', gap: 16, position: 'relative' }}>
        <HowToButton onClick={guide.show} />
        {/* the score: points to 10, and games won */}
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(2, minmax(0, 1fr))', gap: 8 }}>
          {[0, 1].map((t) => (
            <div key={t} style={{ padding: '8px 12px', borderRadius: 10, background: 'var(--sunken)', display: 'grid', gap: 6,
                                  outline: myTeam === t ? '1px solid var(--brand)' : 'none' }}>
              <div style={{ fontSize: 13, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{teamLabel(b, t)}</div>
              <b style={{ fontSize: 22, lineHeight: 1, fontVariantNumeric: 'tabular-nums', whiteSpace: 'nowrap' }}>{b.score[t]}<span style={{ fontSize: 12, color: 'var(--fg-muted)', fontWeight: 500 }}> / {b.to_win} points</span></b>
              <div aria-hidden="true" style={{ height: 6, borderRadius: 3, background: 'var(--border)', overflow: 'hidden' }}>
                <div style={{ width: `${Math.min(100, (b.score[t] / b.to_win) * 100)}%`, height: '100%', background: 'var(--brand)', transition: 'width 500ms' }} />
              </div>
              <div style={{ fontSize: 11, color: 'var(--fg-muted)', display: 'flex', justifyContent: 'space-between', flexWrap: 'wrap', gap: '0 8px' }}>
                <span>{b.phase === 'play' || b.book_no ? `${b.team_books[t]} book${b.team_books[t] === 1 ? '' : 's'} this hand` : ' '}</span>
                <span>games won {b.players.find((p) => p.team === t).wins}</span>
              </div>
            </div>
          ))}
        </div>
        <TurnBar mine={myTurn && b.phase !== 'over'} who={b.turn ? player(b.turn) : null} text={barText} busy={busy} onSkip={show.skip} live={b.phase !== 'over'} />

        {/* the middle: the kitty, the turned card, and trump */}
        <div style={{ display: 'flex', gap: 16, alignItems: 'center', justifyContent: 'center', flexWrap: 'wrap', padding: '4px 0' }}>
          <div style={{ display: 'grid', justifyItems: 'center', gap: 4 }}>
            <span data-spot="kitty" className={show.landed === 'kitty' ? 'cdx-anim-land' : ''}
                  style={{ position: 'relative', width: 40, height: 46 }} aria-label="the kitty" role="img">
              {[0, 1, 2].map((i) => (
                <span key={i} style={{ position: 'absolute', left: i * 4, top: i * 2, width: 30, height: 42, borderRadius: 4,
                                       border: '1px solid var(--border-strong)',
                                       background: 'repeating-linear-gradient(45deg, var(--brand-soft) 0 4px, var(--sunken) 4px 8px)' }} />
              ))}
            </span>
            <span style={{ fontSize: 11, color: 'var(--fg-muted)' }}>kitty</span>
          </div>
          {b.up ? (
            <div style={{ display: 'grid', justifyItems: 'center', gap: 4 }}>
              <span data-spot="upcard" className={b.phase === 'order' ? 'cdx-anim-pop' : ''} style={{ display: 'inline-flex' }}>
                <PlayingCard card={b.up} size="lg" highlight={b.phase === 'order'} />
              </span>
              <span style={{ fontSize: 11, color: 'var(--fg-muted)' }}>turned up · {nm(b.dealer)} {b.dealer === me ? 'deal' : 'deals'}</span>
            </div>
          ) : b.trump ? (
            <div style={{ display: 'grid', justifyItems: 'center', gap: 2, padding: '8px 16px', borderRadius: 12, background: 'var(--brand-soft)' }}>
              <span style={{ fontSize: 11, color: 'var(--fg-muted)' }}>trump</span>
              <span style={{ display: 'flex', alignItems: 'center', gap: 6 }}><SuitMark s={b.trump} size={30} /><b>{SUIT_WORD[b.trump]}</b></span>
              <span style={{ fontSize: 11, color: 'var(--fg-muted)' }}>picked by {nm(b.maker)}{b.alone ? ', alone' : ''}</span>
            </div>
          ) : b.turned_down ? (
            <div style={{ display: 'grid', justifyItems: 'center', gap: 2, padding: '8px 16px', borderRadius: 12, background: 'var(--sunken)' }}>
              <span style={{ fontSize: 11, color: 'var(--fg-muted)' }}>turned down</span>
              <span style={{ opacity: 0.45, textDecoration: 'line-through' }}><SuitMark s={b.turned_down} size={26} /></span>
              <span style={{ fontSize: 11, color: 'var(--fg-muted)' }}>name another suit</span>
            </div>
          ) : null}
        </div>

        {/* your call */}
        {bidding && (
          <div className="cdx-anim-slide" style={{ display: 'grid', gap: 10, padding: 14, borderRadius: 12, background: 'var(--brand-soft)' }}>
            {view.phase === 'order' && (
              <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'center' }}>
                <Button variant="primary" onClick={() => act({ kind: 'order', alone })}>
                  {view.dealer === me ? 'pick it up' : 'order it up'} · <SuitMark s={view.up.suit} size={16} />
                </Button>
                <Button onClick={() => act({ kind: 'pass' })}>pass</Button>
                {aloneToggle}
              </div>
            )}
            {view.phase === 'call' && (
              <>
                <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
                  {['S', 'H', 'D', 'C'].map((s) => {
                    const ok = view.can_call.includes(s);
                    return (
                      <button key={s} type="button" disabled={!ok} onClick={() => act({ kind: 'call', suit: s, alone })}
                              aria-label={`${SUIT_WORD[s]} are trump`}
                              style={{ minWidth: 58, height: 52, borderRadius: 10, border: '1px solid var(--border-strong)', background: 'var(--card)',
                                       cursor: ok ? 'pointer' : 'not-allowed', opacity: ok ? 1 : 0.35, display: 'grid', placeItems: 'center' }}>
                        <SuitMark s={s} size={26} />
                      </button>
                    );
                  })}
                  {aloneToggle}
                </div>
                <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                  {view.can_pass && <Button onClick={() => act({ kind: 'pass' })}>pass</Button>}
                  {view.can_throw_in && <Button onClick={() => act({ kind: 'throw_in' })}>ask to throw it in</Button>}
                  {!view.can_pass && !view.can_throw_in && (
                    <span style={{ fontSize: 13, color: 'var(--fg-muted)' }}>nobody agreed to throw it in: name trump</span>
                  )}
                </div>
              </>
            )}
            {view.phase === 'vote' && (
              <div style={{ display: 'grid', gap: 8 }}>
                <div style={{ fontSize: 14 }}>{nm(view.dealer)} {view.dealer === me ? 'are' : 'is'} stuck and asks to throw the hand in. One yes is enough.</div>
                <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                  <Button variant="primary" onClick={() => act({ kind: 'vote', agree: true })}>throw it in</Button>
                  <Button onClick={() => act({ kind: 'vote', agree: false })}>no, play it</Button>
                </div>
              </div>
            )}
          </div>
        )}

        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(4, minmax(0, 1fr))', gap: 6 }}>
          {b.players.map((p) => {
            const played = onTable.find((x) => x.player === p.id);
            const playing = b.turn === p.id && b.phase !== 'over';
            const won = b.phase === 'over' && b.winners.includes(p.id);
            const out = b.out === p.id;
            return (
              <div key={p.id} style={{ display: 'grid', justifyItems: 'center', gap: 6, minWidth: 0, padding: '8px 2px', borderRadius: 10,
                                       background: playing || won ? 'var(--brand-soft)' : 'transparent', transition: 'background 300ms',
                                       outline: won ? '2px solid var(--brand)' : 'none', opacity: out ? 0.5 : 1 }}>
                <div data-spot={`seat-${p.id}`} style={{ display: 'flex', alignItems: 'center', gap: 4, fontSize: 13, fontWeight: playing ? 700 : 500, maxWidth: '100%', whiteSpace: 'nowrap' }}>
                  {Avatar && <Avatar p={p} size={18} />}<span style={{ overflow: 'hidden', textOverflow: 'ellipsis' }}>{p.id === me ? 'you' : spoken(p.name)}</span>
                  {p.dealer && <span title="dealer" style={{ marginLeft: 2, padding: '0 5px', borderRadius: 999, fontSize: 10, fontWeight: 800,
                                                             background: 'var(--fg)', color: 'var(--card)' }}>D</span>}
                </div>
                <div style={{ fontSize: 11, color: 'var(--fg-muted)', textAlign: 'center' }}>
                  {p.team === myTeam ? (p.id === me ? 'your team' : 'partner') : 'other team'}
                  {p.bot && <><br />computer</>}
                </div>
                <span data-spot={`trick-${p.id}`} style={{ display: 'inline-flex', opacity: b.trick.length || !played ? 1 : 0.5 }}
                      className={show.landed === `trick-${p.id}` ? 'cdx-anim-land' : ''}>
                  {played ? <PlayingCard card={played.card} />
                    : <span style={{ width: 52, height: 73, border: '1px dashed var(--border)', borderRadius: 6, display: 'grid', placeItems: 'center',
                                     fontSize: 11, color: 'var(--fg-muted)' }}>{out ? 'sits out' : ''}</span>}
                </span>
                <span data-spot={`books-${p.id}`} className={show.landed === `books-${p.id}` ? 'cdx-anim-land' : ''} title="books">
                  <BookPile n={p.books} />
                </span>
                <span style={{ fontSize: 11, color: 'var(--fg-muted)', textAlign: 'center' }}>{`${p.cards} card${p.cards === 1 ? '' : 's'}`}{b.maker === p.id ? <><br />picked trump</> : ''}</span>
              </div>
            );
          })}
        </div>

        {b.phase === 'over' && !busy && (
          <div className="cdx-anim-slide" style={{ display: 'grid', gap: 12, padding: 14, borderRadius: 12, background: 'var(--sunken)' }}>
            <div style={{ fontWeight: 800, fontSize: 18 }}>
              {view.winners.includes(me) ? 'your team won this game' : `${teamLabel(view, player(view.winners[0]).team)} won this game`}
              <span style={{ fontWeight: 500, color: 'var(--fg-muted)' }}> · {view.score[0]} to {view.score[1]}</span>
            </div>
            {humans.some((p) => p.id === me) && (
              <div><Button variant="primary" onClick={() => act({ kind: 'new_game' })}>new game</Button></div>
            )}
          </div>
        )}

        <div>
          <div style={{ fontSize: 12, color: 'var(--fg-muted)', marginBottom: 6 }}>
            {b.phase === 'discard' && myTurn ? 'your hand · tap the card to put down' : b.out === me ? 'your hand · your partner plays alone' : 'your hand'}
          </div>
          <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap', opacity: b.out === me ? 0.5 : 1 }}>
            {b.hand.map((card, i) => {
              const ok = legal.has(card.rank + card.suit);
              const kind = view.phase === 'discard' ? 'discard' : 'play';
              return (
                <span key={`${b.game_no}-${b.hand_no}-${card.rank}${card.suit}`} data-spot={`card-${card.rank}${card.suit}`}
                      className="cdx-anim-deal" style={{ display: 'inline-flex', animationDelay: `${i * 45}ms` }}>
                  <PlayingCard card={card} highlight={ok} dim={myTurn && view.phase === 'play' && !ok}
                               onClick={ok ? () => act({ kind, rank: card.rank, suit: card.suit }) : null} />
                </span>
              );
            })}
            {!b.hand.length && <span style={{ fontSize: 12, color: 'var(--fg-muted)' }}>{b.phase === 'over' ? 'all played' : 'no cards'}</span>}
          </div>
        </div>
        <TableLayer show={show} />
      </div>
      {show.overlay && <TableOverlay o={show.overlay} onClose={show.dismiss} />}
      {guide.open && <RulesGuide game={view.game} view={view} onClose={guide.hide} />}
    </Card>
  );
}

/* ── Solitaire: Klondike and FreeCell ─────────────────────────────────
 * One person's table. Tap a card to pick it up (and every card on it),
 * then tap where it goes; tap it again (a double-click does the same) and
 * it goes to its best spot, up to the foundations if it can. The page
 * checks a drop before sending it, so tapping another card just picks
 * that one up instead. */
const SOL_VAL = { A: 1, J: 11, Q: 12, K: 13 };
const solVal = (c) => SOL_VAL[c.rank] || Number(c.rank);
const solRed = (c) => c.suit === 'H' || c.suit === 'D';
const solOn = (a, b) => solVal(a) === solVal(b) - 1 && solRed(a) !== solRed(b);
const SOL_SUITS = ['S', 'H', 'D', 'C'];
const mmss = (s) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}`;

function SolCard({ card, w, down, sel, onClick, anim, style }) {
  const h = Math.round(w * 1.4);
  const base = {
    position: 'absolute', width: w, height: h, borderRadius: Math.max(4, Math.round(w * 0.1)), boxSizing: 'border-box',
    border: sel ? '2px solid var(--brand)' : '1px solid var(--border-strong)', padding: 0, cursor: onClick ? 'pointer' : 'default', userSelect: 'none',
    boxShadow: sel ? '0 0 0 3px var(--brand-ring), 0 6px 14px rgba(0,0,0,.18)' : '0 1px 2px rgba(0,0,0,.12)',
    transform: sel ? 'translateY(-3px)' : 'none', transition: 'transform 120ms ease, box-shadow 120ms ease', ...style,
  };
  if (down) {
    return <span aria-label="face-down card" role="img" style={{ ...base, cursor: 'default',
      background: 'repeating-linear-gradient(45deg, var(--brand-soft) 0 5px, var(--sunken) 5px 10px)' }} />;
  }
  const color = solRed(card) ? 'oklch(0.55 0.2 25)' : 'var(--fg)';
  const word = `${card.rank} of ${SUIT_WORD[card.suit]}`;
  const corner = Math.max(10, Math.round(w * 0.3));
  const face = (
    <>
      <span style={{ position: 'absolute', left: Math.round(w * 0.08), top: Math.round(w * 0.05), fontSize: corner, fontWeight: 800,
                     lineHeight: 1, letterSpacing: card.rank === '10' ? '-0.06em' : 0, whiteSpace: 'nowrap' }}>
        {card.rank}<span style={{ fontSize: Math.round(corner * 0.85) }}>{SUIT_GLYPH[card.suit]}</span>
      </span>
      <span style={{ position: 'absolute', left: 0, right: 0, bottom: Math.round(h * 0.1), textAlign: 'center',
                     fontSize: Math.round(w * 0.5), lineHeight: 1 }}>{SUIT_GLYPH[card.suit]}</span>
    </>
  );
  const look = { ...base, background: 'var(--card)', color };
  return onClick
    ? <button type="button" aria-label={word} className={anim ? 'cdx-anim-land' : ''} style={look}
              onClick={onClick}>{face}</button>
    : <span role="img" aria-label={word} className={anim ? 'cdx-anim-land' : ''} style={look}>{face}</span>;
}

function SolSpot({ w, label, glow, onClick, aria, children }) {
  const h = Math.round(w * 1.4);
  return (
    <div onClick={onClick} role={onClick ? 'button' : undefined} aria-label={aria} className={glow ? 'cdx-glow' : ''}
         style={{ position: 'relative', width: w, height: h, borderRadius: Math.max(4, Math.round(w * 0.1)), flex: 'none',
                  border: glow ? '2px solid var(--brand)' : '1px dashed var(--border-strong)', display: 'grid', placeItems: 'center', boxSizing: 'border-box',
                  color: 'var(--fg-muted)', fontSize: Math.round(w * 0.36), cursor: onClick ? 'pointer' : 'default' }}>
      {label}
      {children}
    </div>
  );
}

function Solitaire({ view, act, me }) {
  useCdxStyle();
  const game = view.game;
  const guide = useRulesGuide(game);
  const free = game === 'freecell';
  const root = React.useRef(null);
  const [width, setWidth] = React.useState(360);
  const [sel, setSel] = React.useState(null);              // { pile, n }
  const [overlay, setOverlay] = React.useState(null);
  const [now, setNow] = React.useState(Date.now() / 1000);
  const [sure, setSure] = React.useState(false);
  React.useEffect(() => {
    const el = root.current;
    if (!el) return undefined;
    const ro = new ResizeObserver(() => setWidth(el.clientWidth));
    ro.observe(el);
    setWidth(el.clientWidth);
    return () => ro.disconnect();
  }, []);
  React.useEffect(() => {
    if (view.won) return undefined;
    const t = setInterval(() => setNow(Date.now() / 1000), 1000);
    return () => clearInterval(t);
  }, [view.won, view.deal]);
  React.useEffect(() => { setSel(null); }, [view.log_n]);
  const wasWon = React.useRef(view.won);
  React.useEffect(() => {
    if (view.won && !wasWon.current) {
      setOverlay({ title: 'you win!', sub: `${view.moves} moves · ${mmss((view.won_at || now) - view.started)}`, burst: true, tone: 'brand', stay: true });
    }
    wasWon.current = view.won;
  }, [view.won]);
  React.useEffect(() => {
    if (!sure) return undefined;
    const t = setTimeout(() => setSure(false), 3000);
    return () => clearTimeout(t);
  }, [sure]);

  const cols = view.columns.length;
  const gap = width < 420 ? 4 : 8;
  const w = Math.max(30, Math.min(76, Math.floor((width - gap * (cols - 1)) / cols)));
  const h = Math.round(w * 1.4);
  const last = (view.log || [])[view.log.length - 1];
  const landed = last && last.event === 'move' ? last.to : null;

  // what a pile holds right now, top last (for checking a drop here)
  const topOf = (pile) => {
    if (pile[0] === 't') { const c = view.columns[Number(pile.slice(1))]; return c.length ? c[c.length - 1] : undefined; }
    if (pile[0] === 'c') return view.cells[Number(pile.slice(1))];
    if (pile[0] === 'f') return view.foundations[pile.slice(1)];
    if (pile === 'waste') return view.waste[view.waste.length - 1];
    return undefined;
  };
  const cardsOf = (s) => {
    if (s.pile[0] === 't') { const c = view.columns[Number(s.pile.slice(1))]; return c.slice(c.length - s.n); }
    return [topOf(s.pile)];
  };
  const room = (toEmpty) => {
    const cells = (view.cells || []).filter((c) => !c).length;
    const empty = view.columns.filter((c) => !c.length).length - (toEmpty ? 1 : 0);
    return (cells + 1) * 2 ** Math.max(0, empty);
  };
  const fits = (s, pile) => {
    if (!s || s.pile === pile) return false;
    const cards = cardsOf(s);
    if (!cards.length || cards.some((c) => !c)) return false;
    const c0 = cards[0];
    if (pile[0] === 'f') {
      const top = view.foundations[c0.suit];
      return cards.length === 1 && s.pile !== `f${c0.suit}` && solVal(c0) === (top ? solVal(top) : 0) + 1;
    }
    if (pile[0] === 'c') return free && cards.length === 1 && !view.cells[Number(pile.slice(1))] && s.pile[0] !== 'c';
    if (pile[0] === 't') {
      const col = view.columns[Number(pile.slice(1))];
      if (!col.length) return free ? cards.length <= room(true) : c0.rank === 'K';
      const top = col[col.length - 1];
      return !!top && solOn(c0, top) && (!free || cards.length <= room(false));
    }
    return false;
  };
  const tap = (pile, n) => {
    if (view.won) return;
    if (sel && sel.pile === pile && sel.n === n) { act({ kind: 'auto', from: pile, n }); setSel(null); return; }
    if (sel && fits(sel, pile)) {
      act({ kind: 'move', from: sel.pile, to: pile[0] === 'f' ? 'f' : pile, n: sel.n });
      setSel(null);
      return;
    }
    setSel(n ? { pile, n } : null);
  };
  const isSel = (pile, i, len) => sel && sel.pile === pile && i >= len - sel.n;

  // a column: face-down cards close together, face-up ones further apart,
  // squeezed when a long run would make it very tall
  const column = (cards, ci) => {
    const pile = `t${ci}`;
    const downs = cards.filter((c) => !c).length;
    const ups = cards.length - downs;
    const downOff = Math.max(5, Math.round(h * 0.13));
    const maxH = Math.max(h * 4.2, 520);
    const upOff = ups > 1 ? Math.max(Math.round(h * 0.17), Math.min(Math.round(Math.max(h * 0.3, 18)), Math.floor((maxH - h - downs * downOff) / (ups - 1)))) : 0;
    let y = 0;
    const tops = cards.map((c) => { const t = y; y += c ? upOff : downOff; return t; });
    const height = cards.length ? tops[tops.length - 1] + h : h;
    const glow = sel && fits(sel, pile);
    return (
      <div key={ci} style={{ position: 'relative', width: w, height, flex: 'none' }}>
        {!cards.length && <SolSpot w={w} label={free ? '' : 'K'} glow={glow} onClick={() => tap(pile, 0)} aria={`empty column ${ci + 1}`} />}
        {cards.map((c, i) => (
          <SolCard key={c ? `${c.rank}${c.suit}` : `d${i}`} card={c} w={w} down={!c} style={{ top: tops[i], left: 0 }}
                   sel={isSel(pile, i, cards.length)} anim={landed === pile && i === cards.length - 1}
                   onClick={c ? () => tap(pile, cards.length - i) : null} />
        ))}
        {glow && cards.length > 0 && (
          <div onClick={() => tap(pile, 0)} className="cdx-glow" aria-hidden="true"
               style={{ position: 'absolute', left: 0, top: tops[tops.length - 1], width: w, height: h, borderRadius: Math.max(4, Math.round(w * 0.1)),
                        pointerEvents: 'none', border: '2px solid var(--brand)', boxSizing: 'border-box' }} />
        )}
      </div>
    );
  };

  const foundation = (s) => {
    const top = view.foundations[s];
    const pile = `f${s}`;
    const glow = sel && fits(sel, pile);
    return (
      <div key={s} style={{ position: 'relative', width: w, height: h, flex: 'none' }}>
        <SolSpot w={w} label={SUIT_GLYPH[s]} glow={glow} onClick={() => tap(pile, 0)} aria={`${SUIT_WORD[s]} foundation`} />
        {top && <SolCard card={top} w={w} style={{ top: 0, left: 0 }} sel={isSel(pile, 0, 1)} anim={landed === pile}
                         onClick={() => (glow ? tap(pile, 0) : tap(pile, 1))} />}
        {top && glow && (
          <div className="cdx-glow" aria-hidden="true"
               style={{ position: 'absolute', inset: 0, borderRadius: Math.max(4, Math.round(w * 0.1)), pointerEvents: 'none',
                        border: '2px solid var(--brand)', boxSizing: 'border-box' }} />
        )}
      </div>
    );
  };

  const elapsed = Math.max(0, (view.won ? view.won_at : now) - view.started);
  const fan = Math.round(w * 0.32);
  const wasteCards = view.waste || [];
  return (
    <Card padded>
      <div style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1fr)', gap: 12, position: 'relative' }}>
        <HowToButton onClick={guide.show} />
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center', fontSize: 13 }}>
          <b style={{ fontSize: 15 }}>{free ? 'FreeCell' : `Klondike · draw ${view.draw}`}</b>
          <span style={{ color: 'var(--fg-muted)' }}>deal #{view.deal}</span>
          <span style={{ flex: 1 }} />
          <span style={{ fontVariantNumeric: 'tabular-nums' }}>{view.moves} move{view.moves === 1 ? '' : 's'}</span>
          <span style={{ fontVariantNumeric: 'tabular-nums' }}>{mmss(elapsed)}</span>
          <span style={{ padding: '2px 10px', borderRadius: 999, background: 'var(--sunken)', fontVariantNumeric: 'tabular-nums' }}>
            won {view.won_count} of {view.played}
          </span>
        </div>

        <div ref={root} style={{ display: 'grid', gap: 14, width: '100%', minWidth: 0, overflow: 'hidden' }}>
          {/* the top row: stock and waste, or the cells; then the foundations */}
          <div style={{ display: 'flex', gap, alignItems: 'flex-start' }}>
            {free ? view.cells.map((c, i) => {
              const pile = `c${i}`;
              const glow = sel && fits(sel, pile);
              return (
                <div key={i} style={{ position: 'relative', width: w, height: h, flex: 'none' }}>
                  <SolSpot w={w} label="" glow={glow} onClick={() => tap(pile, 0)} aria={`free cell ${i + 1}`} />
                  {c && <SolCard card={c} w={w} style={{ top: 0, left: 0 }} sel={isSel(pile, 0, 1)} anim={landed === pile}
                                 onClick={() => tap(pile, 1)} />}
                </div>
              );
            }) : (
              <>
                <div style={{ position: 'relative', width: w, height: h, flex: 'none' }}>
                  {view.stock
                    ? <button type="button" onClick={() => !view.won && act({ kind: 'draw' })} aria-label={`draw (${view.stock} left)`}
                              style={{ position: 'absolute', inset: 0, padding: 0, borderRadius: Math.max(4, Math.round(w * 0.1)), cursor: 'pointer',
                                       border: '1px solid var(--border-strong)', boxShadow: '0 2px 0 var(--border-strong)',
                                       background: 'repeating-linear-gradient(45deg, var(--brand-soft) 0 5px, var(--sunken) 5px 10px)' }} />
                    : <SolSpot w={w} label={view.waste_count ? '↻' : ''} onClick={view.waste_count ? () => act({ kind: 'draw' }) : null}
                               aria="turn the waste over" />}
                </div>
                <div style={{ position: 'relative', width: w + fan * 2, height: h, flex: 'none' }}>
                  {!wasteCards.length && <SolSpot w={w} label="" />}
                  {wasteCards.map((c, i) => {
                    const top = i === wasteCards.length - 1;
                    return <SolCard key={`${c.rank}${c.suit}`} card={c} w={w} style={{ top: 0, left: i * fan }}
                                    sel={top && isSel('waste', 0, 1)} anim={top && last && last.event === 'draw'}
                                    onClick={top ? () => tap('waste', 1) : null} />;
                  })}
                </div>
                <span style={{ flex: 1 }} />
              </>
            )}
            {SOL_SUITS.map(foundation)}
          </div>

          <div style={{ display: 'flex', gap, alignItems: 'flex-start' }}>
            {view.columns.map(column)}
          </div>
        </div>

        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
          <Button onClick={() => act({ kind: 'undo' })} disabled={!view.can_undo}>undo</Button>
          {view.can_finish && <Button variant="primary" onClick={() => act({ kind: 'finish' })}>finish: all cards up</Button>}
          <span style={{ flex: 1 }} />
          {view.won || !view.moves || sure
            ? <Button variant={view.won ? 'primary' : undefined} onClick={() => { setSure(false); act({ kind: 'new_game' }); }}>
                {sure ? 'deal again?' : 'new game'}
              </Button>
            : <Button onClick={() => setSure(true)}>new game</Button>}
        </div>
        {sel && (
          <div style={{ fontSize: 12, color: 'var(--fg-muted)' }}>
            {sel.n > 1 ? `${sel.n} cards picked up` : 'card picked up'} · tap where it goes, or tap it again to send it to its best spot
          </div>
        )}
        {free && !sel && (
          <div style={{ fontSize: 12, color: 'var(--fg-muted)' }}>
            right now up to {view.capacity} cards can move together
          </div>
        )}
      </div>
      {overlay && <TableOverlay o={overlay} onClose={() => setOverlay(null)} />}
      {guide.open && <RulesGuide game={game} view={view} onClose={guide.hide} />}
    </Card>
  );
}

window.DomovoiPlugins = window.DomovoiPlugins || {};
window.DomovoiPlugins.cards = window.DomovoiPlugins.cards || {};
window.DomovoiPlugins.cards.games = Object.assign({}, window.DomovoiPlugins.cards.games, { countdown: Countdown, gofish: GoFish, spades: Spades, euchre: Euchre,
  klondike: Solitaire, freecell: Solitaire });
window.DomovoiPlugins.cards.kit = { PlayingCard, SUIT_GLYPH };
