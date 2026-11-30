// Run the SHIPPED web/static/auth.js and report the headers its
// `Auth.login()` sends, for a browser that holds a household token and for
// one that holds none (security review round 7, R7-ROUTE-12: a paired
// browser says so on sign-in, so the house-wide failed-login ceiling does
// not hold it).
//
// auth.js is loaded the way the browser loads it, in a vm context with just
// enough of a browser around it (as device_token_normalize_harness.js does).
// The server answers every sign-in 401, so nothing after the post runs.
//
// Usage: node login_paired_header_harness.js <repo-root> '<json>'
//   json: { "stored": { "<localStorage key>": "<value>", ... } }
//   out:  { "posts": [{ "path": ..., "headers": {...} }], "error": "<message>" }
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const root = process.argv[2];
const { stored = {} } = JSON.parse(process.argv[3] || '{}');

const noop = () => {};
const store = { ...stored };
const posts = [];
const sandbox = {
  console,
  setTimeout,
  clearTimeout,
  encodeURIComponent,
  decodeURIComponent,
  URLSearchParams,
  window: { location: { hash: '', href: 'http://test/', origin: 'http://test' },
            addEventListener: noop, removeEventListener: noop },
  document: { documentElement: { getAttribute: () => null, setAttribute: noop },
              addEventListener: noop },
  localStorage: {
    getItem: (k) => (Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null),
    setItem: (k, v) => { store[k] = String(v); },
    removeItem: (k) => { delete store[k]; },
  },
  navigator: { userAgent: 'harness' },
  fetch: async (url, opts) => {
    const o = opts || {};
    posts.push({ path: String(url), method: o.method || 'GET', headers: { ...(o.headers || {}) } });
    return { ok: false, status: 401, statusText: 'Unauthorized',
             json: async () => ({ detail: 'wrong password' }) };
  },
};
sandbox.globalThis = sandbox;
sandbox.self = sandbox;
vm.createContext(sandbox);

const src = fs.readFileSync(path.join(root, 'web/static/auth.js'), 'utf8');
vm.runInContext(src, sandbox, { filename: 'web/static/auth.js' });

(async () => {
  let error = null;
  try {
    await vm.runInContext("Auth.login('a wrong password')", sandbox);
  } catch (e) {
    error = String(e && e.message);
  }
  process.stdout.write(JSON.stringify({ posts: posts.filter((p) => p.method === 'POST'), error }));
})();
