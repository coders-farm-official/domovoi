"""Two houses, one browser (the dashboard half).

Two houses can be one origin to a browser (``domovoi.local`` on two
networks). ``auth.js`` (House) asks the open ``GET /api/house`` before it
sends anything that names the person, and keeps what it stores per house
under that house's id.

The real ``auth.js`` + ``data.js`` run in a Node ``vm`` against two scripted
houses at one origin. Each "page load" is a fresh sandbox over the same
storage. Needs ``node`` and fails, not skips, without it. No DB.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
STATIC = REPO_ROOT / "web" / "static"

HOUSE_A = "a" * 32
HOUSE_B = "b" * 32
# The id the browser had before (see "Nothing left to chance" below).
OLD_ID = "browser-OLD-A"

HARNESS_JS = r"""
const fs = require('fs');
const vm = require('vm');
const staticDir = process.argv[2];
const mutate = process.argv[3] === 'mutant';
const ungated = process.argv[3] === 'ungated';
let authSrc = fs.readFileSync(staticDir + '/auth.js', 'utf8');
const dataSrc = fs.readFileSync(staticDir + '/data.js', 'utf8');
if (mutate) {
  // The keying removed: the accessor returns the bare name and nothing moves.
  const cut = (from, to) => {
    if (!authSrc.includes(from)) throw new Error('nothing to remove: ' + from);
    authSrc = authSrc.replace(from, to);
  };
  cut('const key = (name) => {', 'const key = (name) => name;\n  const unusedKey = (name) => {');
  cut('const move = (h, overwrite) => {', 'const move = (h, overwrite) => {\n    if (h) return;');
}
if (ungated) {
  // The open-tab gate removed: nothing is ever asked again before a send.
  const from = 'const needs = (writes) => asks && (!!writes || !safe());';
  if (!authSrc.includes(from)) throw new Error('nothing to remove: ' + from);
  authSrc = authSrc.replace(from, 'const needs = () => false;');
}

const A = 'a'.repeat(32), B = 'b'.repeat(32);
const HOUSES = {
  A: { id: A, token: 'token-A' },
  B: { id: B, token: 'token-B' },
};
const OLD = {
  'domovoi-device-token': 'token-A',
  'domovoi-claim-key': 'claim-A',
  'domovoi-client-id': 'browser-OLD-A',
  'domovoi-guest-wifi-screen': 'screen-A',
  'domovoi-listen-outbox': '[{"track_id":1}]',
  'domovoi-device-owner': '{"id":3,"name":"Alex"}',
};
const SECRETS_OF_A = ['token-A', 'claim-A', 'browser-OLD-A', 'screen-A', Buffer.from('token-A').toString('base64url')];

const makeStorage = (seed) => {
  const m = new Map(Object.entries(seed || {}));
  return {
    getItem: (k) => (m.has(k) ? m.get(k) : null),
    setItem: (k, v) => m.set(k, String(v)),
    removeItem: (k) => m.delete(k),
    key: (i) => [...m.keys()][i] ?? null,
    get length() { return m.size; },
    dump: () => Object.fromEntries(m),
  };
};

const settle = async () => { for (let i = 0; i < 30; i++) await new Promise((r) => setImmediate(r)); };

// One page load. `net.house` can change under the open tab; 'down' answers nothing.
const load = async (storage, net, opts = {}) => {
  const calls = [];
  const sockets = [];
  const timers = [];
  const beats = [];
  const listeners = {};
  const session = makeStorage();
  const state = { reloads: 0 };
  const fetch = async (url, o = {}) => {
    const h = o.headers || {};
    calls.push({ url, house: net.house, credentials: o.credentials || 'same-origin', headers: h, redirect: o.redirect });
    if (net.house === 'down') throw new TypeError('Failed to fetch');
    const house = HOUSES[net.house];
    const path = url.replace(/^https?:\/\/[^/]+/, '').split('?')[0];
    const reply = (status, body) => ({
      ok: status >= 200 && status < 300, status, statusText: String(status),
      headers: { get: () => null },
      text: async () => JSON.stringify(body), json: async () => body,
    });
    if (path === '/api/health') {
      if (net.healthFails) throw new TypeError('Failed to fetch');
      return reply(200, { db_reachable: !net.dbDown });
    }
    if (path === '/api/house') {
      if (net.dbDown) return reply(503, { detail: 'the database did not answer' });
      if (net.silent && o.credentials === 'include') throw new TypeError('Failed to fetch');
      if (net.older) return reply(404, { detail: 'Not Found' });
      // A redirect off this origin: followed, the browser refuses the page.
      if (net.answer === 'redirect') {
        if (o.redirect !== 'manual') throw new TypeError('Failed to fetch');
        return { ...reply(0, {}), type: 'opaqueredirect' };
      }
      if (net.answer === 'error') return reply(502, { detail: 'bad gateway' });
      if (net.answer === 'html') {
        return { ...reply(200, {}), json: async () => JSON.parse('<html>sign in</html>') };
      }
      if (net.answer === 'noid') return reply(200, { hello: 'there' });
      return reply(200, {
        house_id: house.id,
        known_browser: o.credentials === 'include' && (net.knows === net.house
          || (h['X-Device-Token'] === house.token && (net.rows || []).includes(h['X-Domovoi-Device-Id']))),
      });
    }
    if (path === '/api/auth/status') {
      if (net.statusDown) return reply(500, { detail: 'broken' });
      return reply(200, { setup_complete: !net.unclaimed, authenticated: false });
    }
    if (net.status) return reply(net.status, { detail: 'broken' });
    const tok = h['X-Device-Token'];
    // From outside the home everything but the open routes wants a credential.
    if (net.outside && tok !== house.token) {
      return reply(401, { detail: 'You are connecting from outside your home network.', code: 'outside_home' });
    }
    if (tok !== house.token && !net.unclaimed) {
      return reply(401, { detail: 'X-Device-Token or admin session required' });
    }
    return reply(200, {});
  };
  class WebSocket {
    constructor(url, protocols) {
      this.url = url; this.protocols = protocols || []; this.sent = []; this.handlers = {};
      this.listeners = {}; this.closed = false;
      sockets.push(this);
    }
    addEventListener(ev, fn) {
      (this.listeners[ev] = this.listeners[ev] || []).push(fn);
      this.handlers[ev] = (a) => this.listeners[ev].forEach((f) => f(a));
    }
    send(frame) { this.sent.push(frame); }
    close() {
      if (this.closed) return;
      this.closed = true;
      if (this.handlers.close) this.handlers.close();
    }
  }
  // Just enough of a page for the card.
  const node = (tag) => {
    const n = { tag, style: {}, children: [], attrs: {}, textContent: '', inert: false, on: {}, parent: null };
    n.appendChild = (c) => { c.parent = n; n.children.push(c); return c; };
    n.setAttribute = (k, v) => { n.attrs[k] = v; };
    n.addEventListener = (ev, fn) => { n.on[ev] = fn; };
    n.remove = () => { if (n.parent) n.parent.children = n.parent.children.filter((c) => c !== n); };
    return n;
  };
  const body = node('body');
  const root = node('div');
  body.appendChild(root);
  const window = {
    location: { host: 'domovoi.local', hostname: 'domovoi.local', protocol: 'http:',
                reload: () => { state.reloads += 1; } },
    addEventListener: (ev, fn) => { (listeners[ev] = listeners[ev] || []).push(fn); },
    removeEventListener: (ev, fn) => { listeners[ev] = (listeners[ev] || []).filter((f) => f !== fn); },
    DomovoiAsksHouse: !opts.noFlag,
  };
  if (opts.app) window.DomovoiSheetHost = {};
  const sandbox = {
    window, console, fetch, WebSocket, localStorage: storage, sessionStorage: session,
    setTimeout: (fn, ms) => { timers.push({ fn, ms }); return timers.length; },
    setInterval: (fn) => { beats.push(fn); return beats.length; }, clearInterval() {},
    clearTimeout() {}, URL, AbortController, navigator: { userAgent: 'harness' },
    document: {
      visibilityState: 'visible', body, createElement: node,
      addEventListener: (ev, fn) => { (listeners['doc:' + ev] = listeners['doc:' + ev] || []).push(fn); },
    },
  };
  sandbox.globalThis = sandbox;
  vm.createContext(sandbox);
  // Nothing left to chance. data.js makes a fresh browser id at random, and
  // checks here look for the old one as a substring of what was sent: with
  // the old id 'browser-' + 'a', one fresh id in 36 "was" it. Every fresh id
  // is now that unluckiest one, and the old id has capitals, which
  // Math.random().toString(36) never makes.
  vm.runInContext('Math.random = () => 10 / 35;', sandbox);
  // The clock can be moved on (the age of the last answer).
  vm.runInContext('const realNow = Date.now; var skew = 0; Date.now = () => realNow() + skew;', sandbox);
  vm.runInContext(authSrc, sandbox, { filename: 'auth.js' });
  vm.runInContext(dataSrc, sandbox, { filename: 'data.js' });
  const run = (code) => vm.runInContext(code, sandbox);
  const Auth = run('Auth');
  Auth.ready();
  await settle();
  const all = (n) => [n, ...n.children.flatMap(all)];
  const page = {
    w: window, Auth, calls, sockets, run, storage,
    reloads: () => state.reloads,
    card: () => body.children.find((c) => c.id === 'house-hold') || null,
    rootInert: () => root.inert,
    async click(label) {
      const b = all(page.card()).find((n) => n.tag === 'button' && n.textContent === label);
      if (!b) throw new Error('no button ' + label);
      b.on.click();
      await settle();
    },
    later: async (ms) => { run('skew += ' + ms); },
    async beat() { beats.forEach((fn) => fn()); await settle(); },
    hidden(on) { sandbox.document.visibilityState = on ? 'hidden' : 'visible'; },
    // A key pressed on the page: was it kept from the page's shortcuts?
    key_(k) {
      const e = { key: k, target: root, stopped: false, prevented: false,
                  stopPropagation() { this.stopped = true; }, preventDefault() { this.prevented = true; } };
      (listeners.keydown || []).forEach((fn) => fn(e));
      return e.stopped && !e.prevented;      // the browser keeps its own keys
    },
    key: (name) => run('House').key(name),
    async post(path = '/api/x') {
      let out;
      const pending = run('apiPost')(path, {}).then(() => { out = 'ok'; },
        (e) => { out = e.status || 'unreachable'; });
      await settle();
      // A refused write waits on the pair prompt: dismiss it.
      if (out === undefined) { Auth.closePairModal(); Auth.closeModal(); }
      await pending;
      await settle();
      return out;
    },
    socket() { run('stateBus').subscribe(() => {}); return settle(); },
    async runTimers() {
      timers.splice(0).filter((t) => t.ms <= 20000).forEach((t) => t.fn());
      await settle();
    },
    fire: async (ev) => { (listeners[ev] || []).forEach((fn) => fn()); await settle(); },
  };
  return page;
};

// Every value that went out from a load, as one string.
const sent = (page, from = 0) => JSON.stringify([
  page.calls.slice(from).map((c) => [c.url, c.headers]),
  page.sockets.map((s) => [s.url, s.protocols, s.sent]),
]);
const leaked = (page, from = 0) => SECRETS_OF_A.filter((s) => sent(page, from).includes(s));

// The acceptance walk: A, then B at the same address, then A again.
const walk = async () => {
  const problems = [];
  const storage = makeStorage(OLD);
  const net = { house: 'A' };
  const a1 = await load(storage, net);
  await a1.post();
  if (!sent(a1).includes('token-A') || !sent(a1).includes('claim-A')) problems.push('A lost on the first load');

  net.house = 'B';
  const b = await load(storage, net);
  await b.post();
  await b.socket();
  b.run('DeviceIdentity').id();
  await b.post();
  const out = leaked(b);
  if (out.length) problems.push('B was sent ' + out.join(', '));
  if (b.key('domovoi-listen-outbox') in storage.dump()) problems.push("B sees A's unsent listens");
  if (storage.getItem(b.key('domovoi-device-owner'))) problems.push("B sees A's person");
  if (storage.getItem(b.key('domovoi-guest-wifi-screen'))) problems.push("B sees A's screen key");
  const offered = b.Auth.otherHouseRemembered();
  b.Auth.pair('token-B');
  await b.post();
  if (!sent(b).includes('token-B')) problems.push('B pairing did not stick');

  net.house = 'A';
  const a2 = await load(storage, net);
  await a2.post();
  const got = sent(a2);
  for (const s of ['token-A', 'claim-A', 'browser-OLD-A']) if (!got.includes(s)) problems.push('A lost ' + s);
  if (got.includes('token-B')) problems.push("A was sent B's token");
  if (storage.getItem(a2.key('domovoi-guest-wifi-screen')) !== 'screen-A') problems.push('A lost its screen key');
  return { problems, offered };
};

const scenarios = {
  walk,
  // A browser that met B first: the old pairing is left for A, which adopts it.
  async refused_first() {
    const storage = makeStorage(OLD);
    const net = { house: 'B' };
    const b = await load(storage, net);
    await b.post();
    const bare = storage.getItem('domovoi-device-token');
    b.Auth.pair('token-B');
    const after = storage.getItem('domovoi-device-token');
    net.house = 'A';
    const a = await load(storage, net);
    await a.post();
    return { bare, after, toB: leaked(b).filter((s) => s !== 'token-A' && !s.startsWith('dG9rZW4')),
             aSent: sent(a), dump: storage.dump() };
  },
  // The house's own token changed: it knows the browser, so nothing is lost.
  async token_changed_same_house() {
    const storage = makeStorage({ ...OLD, 'domovoi-device-token': 'token-old' });
    const net = { house: 'A', knows: 'A' };
    const a = await load(storage, net);
    a.Auth.pair('token-A');
    await a.post();
    return { sent: sent(a), trouble: null };
  },
  // The token changed and the device cookie is gone: set aside, then the
  // new token shows it is the house with this browser's row.
  async rescued_at_pairing() {
    const run = async (rows, keyedSince) => {
      const storage = makeStorage({ ...OLD, 'domovoi-device-token': 'token-old' });
      const net = { house: 'A', rows };
      const p = await load(storage, net);
      await p.post();
      const early = sent(p).includes('claim-A');
      // A device key this house made after refusing the old token proves nothing.
      if (keyedSince) net.knows = 'A';
      await p.Auth.checkAndPair('token-A');
      const paired = p.calls.length;      // (asking about the id is not using it)
      await p.post();
      const after = sent(p, paired);
      return { early, claim: after.includes('claim-A'), id: after.includes('browser-OLD-A') };
    };
    return { known: await run(['browser-OLD-A']), unknown: await run([]), keyed: await run([], true) };
  },
  // Paired at A, B saw the same browser id before 1.6.2: pairing at B moves
  // no key of A's, and A still finds everything.
  async shared_id() {
    const storage = makeStorage(OLD);
    const net = { house: 'B', rows: ['browser-OLD-A'] };
    const b = await load(storage, net);
    await b.post();
    await b.Auth.checkAndPair('token-B');
    const paired = b.calls.length;
    await b.post();
    const toB = sent(b, paired);
    net.house = 'A';
    const a = await load(storage, net);
    await a.post();
    return { claimToB: sent(b).includes('claim-A'), idAtB: toB.includes('browser-OLD-A'), aSent: sent(a) };
  },
  // A claim key never goes out under its old name before a house is shown.
  async unpaired_elsewhere() {
    const p = await load(makeStorage({ 'domovoi-client-id': 'browser-OLD-A', 'domovoi-claim-key': 'claim-A' }),
      { house: 'B' });
    await p.post();
    return { sent: sent(p) };
  },
  // An unclaimed or --reset-admin house, or a broken one, refuses nothing:
  // the token still works once the house is itself again.
  async not_a_refusal() {
    const run = async (first) => {
      const storage = makeStorage(OLD);
      const net = { house: 'A', ...first };
      const p = await load(storage, net);
      await p.post();
      const marked = Object.keys(storage.dump()).filter((k) => k.startsWith('domovoi-device-token-refused'));
      delete net.unclaimed; delete net.status; delete net.knows; delete net.statusDown;
      const q = await load(storage, net);
      await q.post();
      return { marked, sent: sent(q) };
    };
    return { unclaimed: await run({ unclaimed: true }), reset_admin: await run({ unclaimed: true, knows: 'A' }),
             broken: await run({ status: 500 }) };
  },
  // The claimed question fails on a house that would take any token: nothing moves.
  async claimed_unknown() {
    const storage = makeStorage(OLD);
    await load(storage, { house: 'B', unclaimed: true, statusDown: true });
    return { bare: storage.getItem('domovoi-device-token'), claim: storage.getItem('domovoi-claim-key') };
  },
  // Through the server switcher the other house gets neither the guest
  // screen key nor the unsent listens of the page's house.
  async switcher() {
    const storage = makeStorage({
      'domovoi-server': 'http://other.local:6369', 'domovoi-device-token@http://other.local:6369': 'token-B',
      'domovoi-client-id': 'browser-OLD-A', 'domovoi-guest-wifi-screen': 'screen-A',
      'domovoi-listen-outbox': '[{"track_id":1}]',
    });
    const p = await load(storage, { house: 'B' });
    return { dump: storage.dump(), screen: storage.getItem(p.key('domovoi-guest-wifi-screen')),
             outbox: storage.getItem(p.key('domovoi-listen-outbox')), id: storage.getItem(p.key('domovoi-client-id')) };
  },
  // The first pairing, and "which browser is this?" gets no answer: the new
  // token doesn't take the bare name, so nothing old follows it next load.
  async no_answer_at_pairing() {
    const storage = makeStorage({ 'domovoi-client-id': 'browser-OLD-A', 'domovoi-claim-key': 'claim-A' });
    const net = { house: 'B' };
    const p = await load(storage, net);
    net.silent = true;
    await p.Auth.checkAndPair('token-B');
    net.silent = false;
    const q = await load(storage, net);
    await q.post();
    return { bare: storage.getItem('domovoi-device-token'), claim: storage.getItem('domovoi-claim-key'),
             held: storage.getItem(q.key('domovoi-device-token')), sent: sent(q) };
  },
  // Accepted: the bare names move; unpaired: nothing does.
  async adoption() {
    const moved = makeStorage(OLD);
    await load(moved, { house: 'A' });
    const unpaired = { 'domovoi-client-id': 'browser-OLD-A', 'domovoi-claim-key': 'claim-A' };
    const kept = makeStorage(unpaired);
    await load(kept, { house: 'A' });
    const d = kept.dump();
    delete d['domovoi-house-last'];
    return { moved: moved.dump(), unpaired: d };
  },
  // An older house (no route): requests are what they were.
  async older() {
    const run = async (noFlag, older) => {
      const net = { house: 'A', older };
      const p = await load(makeStorage(OLD), net, { noFlag });
      await p.post();
      await p.socket();
      return { calls: p.calls.filter((c) => c.url !== '/api/house'),
               sockets: p.sockets.map((s) => [s.url, s.protocols]) };
    };
    return { today: await run(true, true), older: await run(false, true) };
  },
  // An open tab whose network moved: the reconnect carries nothing.
  async open_tab() {
    const storage = makeStorage(OLD);
    const net = { house: 'A' };
    const p = await load(storage, net);
    await p.socket();
    const first = p.sockets.length;
    net.house = 'B';
    const before = p.calls.length;
    p.sockets[0].handlers.close();
    await p.runTimers();
    const posted = await p.post();
    const later = p.calls.slice(before);
    const card = !!p.card(), inert = p.rootInert(), held = p.sockets.length;
    // The house comes back: the card goes by itself and the page carries on.
    net.house = 'A';
    await p.runTimers();
    await p.runTimers();
    const again = await p.post();
    return { first, sockets: held, posted, reloads: p.reloads(), card, inert, again,
             cleared: !p.card() && !p.rootInert(),
             later: later.map((c) => [c.url, c.credentials, Object.keys(c.headers)]) };
  },
  // What answers at the address while the tab is open: another id, no id,
  // no such route, or nothing readable. Only the last is "can't reach".
  async answerers() {
    const run = async (change) => {
      const net = { house: 'A' };
      const p = await load(makeStorage(OLD), net);
      await p.socket();
      Object.assign(net, change);
      const before = p.calls.length;
      await p.later(11000);                 // the last answer is old now
      let read = 'ok';
      try { await p.run('apiGet')('/api/y'); } catch (e) { read = 'unreachable'; }
      await settle();
      const posted = await p.post();
      return { read, posted, card: !!p.card(), reloads: p.reloads(), leaked: leaked({
        calls: p.calls.slice(before), sockets: [] }),
        closed: p.sockets.every((s) => s.closed) };
    };
    return {
      other: await run({ house: 'B' }), noid: await run({ answer: 'noid' }),
      older: await run({ older: true }), error: await run({ answer: 'error' }),
      html: await run({ answer: 'html' }),
    };
  },
  // The beat: it asks in view, not out of view unless something plays; and
  // offline or online events make the next read ask.
  async beat_and_events() {
    const net = { house: 'A' };
    const p = await load(makeStorage(OLD), net);
    const asked = () => p.calls.filter((c) => c.url === '/api/house').length;
    let n = asked();
    await p.beat();
    const inView = asked() - n;
    p.hidden(true);
    n = asked();
    await p.beat();
    const hidden = asked() - n;
    p.run('House').keepAsking(() => true);
    await p.beat();
    const playing = asked() - n - hidden;
    p.hidden(false);
    await p.fire('offline');
    n = asked();
    await p.run('apiGet')('/api/y').catch(() => {});
    const offline = asked() - n;
    n = asked();
    await p.fire('online');
    const online = asked() - n;
    net.house = 'B';
    await p.beat();
    const card = !!p.card();
    const quiet = p.key_(' ');
    net.house = 'A';
    await p.beat();
    return { inView, hidden, playing, offline, online, card, quiet, after: p.key_(' '), cleared: !p.card() };
  },
  // Another tab picks a different server: this one keeps asking and sending
  // where it loaded.
  async other_tab_switched() {
    const storage = makeStorage(OLD);
    const p = await load(storage, { house: 'A' });
    storage.setItem('domovoi-server', 'http://other.local:6369');
    const before = p.calls.length;
    try { await p.Auth.login('a-password-typed-here'); } catch (e) { /* the fake house says what it says */ }
    await p.Auth.refreshStatus();
    await p.post();
    return { urls: p.calls.slice(before).map((c) => c.url) };
  },
  // Heard again after a hold: told once, for the card and for silence alike.
  async heard_again() {
    const net = { house: 'A' };
    const p = await load(makeStorage(OLD), net);
    p.run('var backs = 0; House.onBack(() => { backs += 1; });');
    const seen = [];
    for (const house of ['A', 'B', 'A', 'A', 'down', 'A']) {
      net.house = house;
      await p.beat();
      seen.push(p.run('backs'));
    }
    return { seen };
  },
  // An ordinary failed health read is not a hold: no second, bare read.
  async health_fails() {
    const net = { house: 'A' };
    const p = await load(makeStorage(OLD), net);
    net.healthFails = true;
    let got = 'ok';
    try { await p.run('apiFetch')('/api/health'); } catch (e) { got = 'failed'; }
    await settle();
    return { got, reads: p.calls.filter((c) => c.url === '/api/health').length };
  },
  // An outside_home refusal is the house answering: no card, one prompt by
  // itself, nothing sent again, and the words go once the browser is home.
  async outside_home() {
    const net = { house: 'A', outside: true };
    const p = await load(makeStorage({}), net);
    const get = async (opts) => { await p.run('apiGet')('/api/y', opts).catch(() => {}); await settle(); };
    await get({ quiet: true });
    const first = { prompt: p.Auth.pairModalOpen, outside: p.Auth.outsideHome, card: !!p.card() };
    p.Auth.closePairModal();
    await get({ quiet: true });
    await get();
    const again = p.Auth.pairModalOpen;
    const sends = (path) => p.calls.filter((c) => c.url === path).length;
    const reads = sends('/api/y');
    await p.post();
    await p.beat();
    await p.beat();
    const writes = sends('/api/x');
    // A read that succeeds proves nothing (from outside a cookie alone
    // reads); a change that succeeds does.
    p.Auth.closePairModal();
    net.outside = false;
    net.unclaimed = true;
    await get({ quiet: true });
    const afterRead = p.Auth.outsideHome;
    await p.post();
    const home = p.Auth.outsideHome;
    // And so does the ordinary refusal of an unpaired browser at home.
    net.outside = true;
    net.unclaimed = false;
    await get({ quiet: true });
    net.outside = false;
    await p.post();
    return { first, again, writes, reads, card: !!p.card(), reloads: p.reloads(), afterRead, home,
             refusedAtHome: p.Auth.outsideHome };
  },
  // A redirected /api/house: said so, nothing sent, gone when it answers.
  async redirected() {
    const net = { house: 'A', answer: 'redirect' };
    const p = await load(makeStorage({}), net);
    const title = () => (p.card() ? p.card().attrs['aria-label'] : null);
    const answer = async (how) => { net.answer = how; await p.runTimers(); await p.beat(); return title(); };
    const first = title();
    const held = await p.post();
    const sent = p.calls.filter((c) => c.url !== '/api/house' && c.url !== '/api/health').length;
    const back = await answer(undefined);
    const again = await answer('redirect');
    net.house = 'B';
    const other = await answer(undefined);
    // The token probes don't follow a redirect either.
    const q = await load(makeStorage(OLD), { house: 'A' });
    const probes = q.calls.filter((c) => c.credentials === 'omit' && c.url !== '/api/house');
    return { first, held, sent, back, again, other, reloads: p.reloads(),
             probes: probes.map((c) => [c.url, c.redirect]) };
  },
  // The reload after a person's things are cleared waits for this house.
  async claim_reload() {
    const net = { house: 'A' };
    const p = await load(makeStorage({}), net);
    const Babel = require(staticDir + '/vendor/babel/babel.min.js');
    p.run('var React = {};');
    p.run(Babel.transform(fs.readFileSync(staticDir + '/claim_approval.jsx', 'utf8'), { presets: ['react'] }).code);
    await p.run('claimBlockingReload')('Sam');
    const go = async (house) => { net.house = house; await p.runTimers(); return p.reloads(); };
    const other = await go('B');
    const card = !!p.card();
    const recent = p.key('domovoi-player-recent');
    p.storage.setItem(recent, '[1]');      // written back while it waits
    const down = await go('down');
    await go('A');
    const home = await go('A');
    return { other, card, down, home, recent: p.storage.getItem(recent) };
  },
  // A change is asked about even right after the last answer.
  async write_asks_first() {
    const net = { house: 'A' };
    const p = await load(makeStorage(OLD), net);
    net.house = 'B';
    const before = p.calls.length;
    const posted = await p.post();
    return { posted, urls: p.calls.slice(before).map((c) => c.url), leaked: leaked(p, before), card: !!p.card() };
  },
  // While held, a socket opened by anything gets no token and is closed.
  async sockets_held() {
    const net = { house: 'A' };
    const p = await load(makeStorage(OLD), net);
    p.run('new WebSocket("ws://domovoi.local/x", ["token-A"])');
    const good = p.sockets[p.sockets.length - 1];
    net.house = 'B';
    await p.post();
    p.run('new WebSocket("ws://domovoi.local/x", ["token-A"])');
    const bad = p.sockets[p.sockets.length - 1];
    return { good: good.closed, offered: bad.protocols, closed: bad.closed };
  },
  // Only the person reloads into what answers, and is asked twice.
  async open_whats_here() {
    const net = { house: 'A' };
    const p = await load(makeStorage(OLD), net);
    net.house = 'B';
    await p.post();
    await p.click('Open what\u2019s here');
    const once = p.reloads();
    const before = p.calls.length;
    await p.click('Yes, open it');
    await p.post();
    return { once, twice: p.reloads(), after: p.calls.slice(before).map((c) => c.url) };
  },
  // Only a tag of this browser's own goes into addresses.
  async cache_tag() {
    const p = await load(makeStorage({}), { house: 'B' });
    return { tag: p.run('House').cacheTag(), again: p.run('House').cacheTag() };
  },
  // Back from another tab or a sleep: asked again before anything goes.
  async visibility() {
    const net = { house: 'A' };
    const p = await load(makeStorage(OLD), net);
    net.house = 'B';
    const before = p.calls.length;
    await p.fire('doc:visibilitychange');
    try { await p.run('apiGet')('/api/y'); } catch (e) { /* held */ }
    await p.post();
    return { later: p.calls.slice(before).map((c) => c.url), leaked: leaked(p, before), reloads: p.reloads(),
             card: !!p.card() };
  },
  // No answer: nothing credentialed until there is one.
  async no_answer() {
    const storage = makeStorage(OLD);
    const net = { house: 'down' };
    const p = await load(storage, net);
    const posted = await p.post();
    await p.socket();
    const quiet = p.calls.map((c) => [c.url, c.credentials, Object.keys(c.headers).length]);
    const sockets = p.sockets.length;
    net.house = 'A';
    await p.runTimers();
    await p.runTimers();
    const after = await p.post();
    return { posted, quiet, sockets, after, reloads: p.reloads() };
  },
  // A web server restarted with its database down can't say which house it
  // is: the health read still goes, naming nobody.
  async database_down() {
    const p = await load(makeStorage(OLD), { house: 'A', dbDown: true });
    let got = null;
    p.run('apiFetch')('/api/health').then((r) => { got = r; }, () => { got = 'failed'; });
    await settle();
    const posted = await p.post();
    const health = p.calls.filter((c) => c.url === '/api/health')
      .map((c) => [c.credentials, Object.keys(c.headers)]);
    return { got, posted, health, leaked: leaked(p) };
  },
  // What a browser with nothing stored calls itself here.
  async fresh_id() {
    const p = await load(makeStorage({}), { house: 'B' });
    return { id: p.run('DeviceIdentity').id() };
  },
  // Inside the phone apps: bare names, no question.
  async in_app() {
    const storage = makeStorage(OLD);
    const p = await load(storage, { house: 'A' }, { app: true });
    await p.post();
    return { urls: p.calls.map((c) => c.url), sent: sent(p), token: storage.getItem('domovoi-device-token') };
  },
};

(async () => {
  const want = process.argv[4];
  const out = {};
  for (const name of want.split(',')) {
    try { out[name] = await scenarios[name](); }
    catch (e) { out[name] = { __harness_error: String((e && e.stack) || e) }; }
  }
  process.stdout.write(JSON.stringify(out));
})();
"""

NAMES = ("walk,refused_first,token_changed_same_house,rescued_at_pairing,shared_id,unpaired_elsewhere,adoption,older,"
         "open_tab,visibility,no_answer,in_app,not_a_refusal,claimed_unknown,switcher,"
         "no_answer_at_pairing,database_down,fresh_id,answerers,write_asks_first,redirected,claim_reload,outside_home,heard_again,health_fails,other_tab_switched,"
         "sockets_held,beat_and_events,open_whats_here,cache_tag")


def _run(tmp_path: Path, mode: str, names: str) -> dict:
    node = shutil.which("node")
    assert node, "node is needed for the two-house tests"
    harness = tmp_path / "harness.js"
    harness.write_text(HARNESS_JS, encoding="utf-8")
    r = subprocess.run([node, str(harness), str(STATIC), mode, names],
                       capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    errors = {k: v["__harness_error"] for k, v in out.items() if isinstance(v, dict) and "__harness_error" in v}
    assert not errors, errors
    return out


@pytest.fixture(scope="module")
def results(tmp_path_factory):
    return _run(tmp_path_factory.mktemp("two_houses"), "real", NAMES)


def test_a_then_b_then_a_mixes_nothing_up(results) -> None:
    walk = results["walk"]
    assert walk["problems"] == []
    assert walk["offered"] is True, "B's pair prompt says this is a different Domovoi"


def test_the_walk_fails_without_the_keying(tmp_path) -> None:
    # The same walk with the accessor returning the bare name: if this ever
    # passes, the walk above proves nothing.
    assert _run(tmp_path, "mutant", "walk")["walk"]["problems"]


def test_a_refused_house_leaves_the_old_pairing_for_its_owner(results) -> None:
    r = results["refused_first"]
    assert r["bare"] == "token-A" and r["after"] == "token-A"
    # B saw the old token once (nothing else of A's).
    assert r["toB"] == []
    assert "token-A" in r["aSent"] and "claim-A" in r["aSent"] and "browser-OLD-A" in r["aSent"]
    assert "domovoi-device-token" not in r["dump"]


def test_a_changed_token_at_the_same_house_keeps_who_this_browser_is(results) -> None:
    sent = results["token_changed_same_house"]["sent"]
    assert "claim-A" in sent and "browser-OLD-A" in sent and "token-A" in sent


def test_a_house_set_aside_gets_only_the_browser_id_back(results) -> None:
    r = results["rescued_at_pairing"]
    assert r["known"] == {"early": False, "claim": False, "id": True}
    assert r["unknown"] == {"early": False, "claim": False, "id": False}
    assert r["keyed"]["claim"] is False


def test_a_shared_browser_id_moves_no_key_to_another_house(results) -> None:
    r = results["shared_id"]
    assert r["claimToB"] is False and r["idAtB"] is True
    assert "token-A" in r["aSent"] and "claim-A" in r["aSent"] and "browser-OLD-A" in r["aSent"]


def test_an_unpaired_browser_never_hands_over_the_claim_key(results) -> None:
    assert "claim-A" not in results["unpaired_elsewhere"]["sent"]


def test_old_values_move_only_once_the_house_takes_the_token(results) -> None:
    moved = results["adoption"]["moved"]
    assert moved[f"domovoi-device-token#{HOUSE_A}"] == "token-A"
    assert moved[f"domovoi-client-id#{HOUSE_A}"] == "browser-OLD-A"
    assert "domovoi-device-token" not in moved and "domovoi-claim-key" not in moved
    assert results["adoption"]["unpaired"] == {"domovoi-client-id": "browser-OLD-A", "domovoi-claim-key": "claim-A"}


def test_an_older_house_is_spoken_to_as_before(results) -> None:
    r = results["older"]
    assert r["older"] == r["today"]


def test_an_open_tab_sends_nothing_to_another_house(results) -> None:
    r = results["open_tab"]
    assert r["sockets"] == r["first"], "no reconnect to the other house"
    assert r["posted"] == "unreachable"
    assert r["reloads"] == 0, "the tab never reloads itself into what answers"
    assert r["card"] is True and r["inert"] is True
    assert {(u, c) for u, c, _ in r["later"]} == {("/api/house", "omit")}
    assert all(not headers for _, _, headers in r["later"])
    assert r["cleared"] is True and r["again"] == "ok", "the right house clears the card by itself"


def test_coming_back_asks_first(results) -> None:
    r = results["visibility"]
    assert set(r["later"]) == {"/api/house"}
    assert r["leaked"] == [] and r["reloads"] == 0 and r["card"] is True


def test_nothing_credentialed_before_an_answer(results) -> None:
    r = results["no_answer"]
    assert r["posted"] == "unreachable" and r["sockets"] == 0
    assert r["quiet"] and all(u == "/api/house" and c == "omit" and n == 0 for u, c, n in r["quiet"])
    assert r["reloads"] == 0 and r["after"] == "ok"


@pytest.mark.parametrize("who", ["other", "noid", "older"])
def test_anything_but_this_house_s_id_holds_everything(results, who: str) -> None:
    r = results["answerers"][who]
    assert r["read"] == r["posted"] == "unreachable"
    assert r["card"] is True and r["closed"] is True and r["reloads"] == 0 and r["leaked"] == []


@pytest.mark.parametrize("who", ["error", "html"])
def test_an_unreadable_answer_is_cant_reach_not_another_house(results, who: str) -> None:
    r = results["answerers"][who]
    assert r["read"] == r["posted"] == "unreachable"
    assert r["card"] is False and r["reloads"] == 0 and r["leaked"] == []


def test_the_beat_and_the_events_ask_and_keys_stay_quiet(results) -> None:
    r = results["beat_and_events"]
    assert r["inView"] == 1 and r["hidden"] == 0 and r["playing"] == 1
    assert r["offline"] >= 1 and r["online"] >= 1
    assert r["card"] is True and r["quiet"] is True
    assert r["cleared"] is True and r["after"] is False


def test_a_paused_player_cannot_be_resumed_under_the_card() -> None:
    src = (STATIC / "player.jsx").read_text(encoding="utf-8")
    body = src[src.index("  function play() {"):src.index("  function pause() {")]
    assert "House.foreign()) return;" in body


def test_a_server_picked_in_another_tab_does_not_move_this_one(results) -> None:
    urls = results["other_tab_switched"]["urls"]
    assert "/api/auth/login" in urls
    assert not [u for u in urls if "other.local" in u]


def test_the_page_is_told_once_when_the_house_is_heard_again(results) -> None:
    assert results["heard_again"]["seen"] == [0, 0, 1, 1, 1, 2]


def test_an_ordinary_failed_health_read_is_not_read_again_bare(results) -> None:
    assert results["health_fails"] == {"got": "failed", "reads": 1}


def test_an_unsent_sheet_is_sent_when_the_house_is_back() -> None:
    # (The sheet save carries its base version, so a newer copy is a
    # conflict. The document save has none: it is not resent by itself.)
    src = (STATIC / "sheet_editor.jsx").read_text(encoding="utf-8")
    assert "House.onBack(" in src
    assert "!unsentRef.current || metaRef.current.conflict || resentRef.current >= 3) return;" in src
    assert "House.onBack" not in (STATIC / "doc_editor.jsx").read_text(encoding="utf-8")


def test_failed_reads_are_made_again_when_the_house_is_back() -> None:
    src = (STATIC / "data.js").read_text(encoding="utf-8")
    assert src.count("useRetryWhenBack(error, reread);") == 2


def test_a_redirected_question_is_said_and_holds_everything(results) -> None:
    r = results["redirected"]
    cant = "This page can\u2019t tell which house this is"
    assert r["first"] == cant and r["again"] == cant
    assert r["held"] == "unreachable" and r["sent"] == 0
    assert r["back"] is None and r["reloads"] == 0
    assert r["other"] == "This isn\u2019t the house this page was opened on"
    assert ["/api/satellites", "manual"] in r["probes"]
    assert {how for _, how in r["probes"]} == {"manual"}


def test_the_reload_after_clearing_waits_for_this_house(results) -> None:
    assert results["claim_reload"] == {"other": 0, "card": True, "down": 0, "home": 1, "recent": None}


def test_outside_home_is_the_house_answering_and_asks_once(results) -> None:
    r = results["outside_home"]
    assert r["first"] == {"prompt": True, "outside": True, "card": False}
    assert r["again"] is False, "a read never opens the prompt a second time"
    assert r["writes"] == 1 and r["reads"] == 3, "nothing is sent again by itself"
    assert r["card"] is False and r["reloads"] == 0
    assert r["afterRead"] is True and r["home"] is False and r["refusedAtHome"] is False


def test_a_change_is_asked_about_first(results) -> None:
    r = results["write_asks_first"]
    assert r["posted"] == "unreachable" and set(r["urls"]) == {"/api/house"}
    assert r["leaked"] == [] and r["card"] is True


def test_the_write_check_fails_without_the_gate(tmp_path) -> None:
    # The same scenario with the asking removed must send A's values: if it
    # does not, the test above proves nothing.
    r = _run(tmp_path, "ungated", "write_asks_first")["write_asks_first"]
    assert r["leaked"]


def test_no_socket_offers_a_token_while_held(results) -> None:
    r = results["sockets_held"]
    assert r["good"] is True, "open sockets are closed when something else answers"
    assert r["offered"] == [] and r["closed"] is True


def test_only_the_person_opens_whats_here_and_is_asked_twice(results) -> None:
    r = results["open_whats_here"]
    assert r["once"] == 0 and r["twice"] == 1
    assert r["after"] == [], "nothing goes out as the page leaves"


def test_the_audio_cache_tag_is_not_the_house_s_id(results) -> None:
    r = results["cache_tag"]
    assert re.fullmatch(r"[0-9a-f]{16}", r["tag"]) and r["tag"] == r["again"]
    assert r["tag"] not in HOUSE_B


def test_addresses_never_carry_the_house_id() -> None:
    src = (STATIC / "player.jsx").read_text(encoding="utf-8")
    assert "freshId" not in src and "?h=${tag}" in src
    assert "freshId" not in (STATIC / "auth.js").read_text(encoding="utf-8")


def test_a_database_that_is_down_can_still_be_said(results) -> None:
    r = results["database_down"]
    assert r["got"] == {"db_reachable": False}
    assert r["health"] == [["omit", []]] and r["leaked"] == []
    assert r["posted"] == "unreachable"


def test_the_phone_apps_keep_the_bare_names(results) -> None:
    r = results["in_app"]
    assert "/api/house" not in r["urls"]
    assert "token-A" in r["sent"] and r["token"] == "token-A"


@pytest.mark.parametrize("house", ["unclaimed", "reset_admin", "broken"])
def test_only_a_real_refusal_is_recorded_against_the_token(results, house: str) -> None:
    r = results["not_a_refusal"][house]
    assert r["marked"] == []
    assert "token-A" in r["sent"] and "claim-A" in r["sent"]


def test_a_house_that_cannot_say_whether_it_is_claimed_takes_nothing(results) -> None:
    assert results["claimed_unknown"] == {"bare": "token-A", "claim": "claim-A"}


def test_the_switcher_takes_no_screen_key_or_listens_to_another_house(results) -> None:
    r = results["switcher"]
    assert r["screen"] is None and r["outbox"] is None and r["id"] == "browser-OLD-A"
    assert r["dump"]["domovoi-guest-wifi-screen"] == "screen-A"
    assert r["dump"]["domovoi-listen-outbox"] == '[{"track_id":1}]'


def test_no_answer_at_pairing_leaves_the_old_values_alone(results) -> None:
    r = results["no_answer_at_pairing"]
    assert r["bare"] is None and r["claim"] == "claim-A" and r["held"] == "token-B"
    assert "claim-A" not in r["sent"]


def test_a_fresh_id_can_never_read_as_the_old_one(results) -> None:
    # The worst case is in force, and even it does not contain the old id.
    assert results["fresh_id"]["id"] == "browser-" + "a" * 10
    assert OLD_ID != OLD_ID.lower() and OLD_ID not in results["fresh_id"]["id"]
    assert f"'domovoi-client-id': '{OLD_ID}'" in HARNESS_JS


# ── Static guards ───────────────────────────────────────────────────────

# file -> the constants naming a per-house value, whose every storage access
# must go through that file's accessor.
PER_HOUSE = {
    "player.jsx": ("PERSON_KEY", "OUTBOX_KEY", "RECENT_KEY", "META_KEY"),
    "components.jsx": ("HELD_ANNOUNCE_KEY", "TIMER_FIRE_SEEN_KEY", "TIMER_FIRE_DISMISSED_KEY"),
    "data.js": ("ID_KEY", "NAME_KEY", "SHARED_KEY", "OWNER_KEY"),
}


@pytest.mark.parametrize("name", sorted(PER_HOUSE))
def test_every_per_house_access_goes_through_the_accessor(name: str) -> None:
    src = (STATIC / name).read_text(encoding="utf-8")
    bad = [
        m.group(0) for c in PER_HOUSE[name]
        for m in re.finditer(rf"localStorage\.(?:getItem|setItem|removeItem)\(\s*{c}\b", src)
    ]
    assert bad == []


def test_the_guest_screen_keys_go_through_the_accessor() -> None:
    src = (STATIC / "guest_wifi.jsx").read_text(encoding="utf-8")
    assert len(re.findall(r"window\.localStorage\.\w+Item\(_gwifiKey\(k\)", src)) == 3
    assert not re.search(r"localStorage\.\w+Item\(k\b", src)


def test_every_page_that_is_the_dashboard_asks_which_house() -> None:
    pages = [p for p in STATIC.glob("*.html") if 'src="auth.js"' in p.read_text(encoding="utf-8")]
    assert pages
    for page in pages:
        text = page.read_text(encoding="utf-8")
        flag = text.find("window.DomovoiAsksHouse = true")
        assert 0 <= flag < text.find('src="auth.js"'), page.name
