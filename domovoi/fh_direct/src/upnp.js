'use strict'
// The router: UPnP IGD through miniupnpc's `upnpc`, NAT-PMP through
// libnatpmp's `natpmpc` (both BSD-3-Clause, both from Debian in the image).
// Only UDP, only the one port, only to this machine's own LAN address,
// never TCP, never a range. A mapping lives only while it's needed (owner,
// 2026-12-02): core asks for it when an attempt or a Test starts and has
// it removed when that ends; its lease (one hour) is a backstop.
//
// The tools are run with fixed arguments through execFile (no shell), each
// value checked first. `run` is injectable so the parsers are tested
// without a router.

const { execFile } = require('node:child_process')
const net = require('node:net')

const DESCRIPTION = 'Domovoi fast transfer'
const LEASE_SEC = 3600
const TIMEOUT_MS = 10000
// natpmpc with no NAT-PMP gateway retries for over a minute; a gateway
// that speaks it answers in milliseconds, so 3 s is plenty (it was the
// 10 s of a call's 18 s setup on a router without it).
const NATPMP_DETECT_MS = 3000

function defaultRun (cmd, args, timeoutMs = TIMEOUT_MS) {
  return new Promise(resolve => {
    execFile(cmd, args, { timeout: timeoutMs, maxBuffer: 256 * 1024, env: { PATH: '/usr/bin:/bin' } },
      (err, stdout, stderr) => resolve({ ok: !err, out: String(stdout || ''), err: String(stderr || '') }))
  })
}

// What `upnpc -l` prints after a mapping's target when it is one of ours.
const OUR_NAME = new RegExp(`^[ \\t]*'${DESCRIPTION}'(\\s|$)`)

// Where `upnpc -l` says this external UDP port leads, and whether the
// entry carries our name.
function entries (out, port) {
  return [...String(out).matchAll(new RegExp(`UDP\\s+${port}->([0-9.]+):(\\d+)([^\\n]*)`, 'g'))]
    .map(m => ({ address: m[1], port: Number(m[2]), named: OUR_NAME.test(m[3]) }))
}

// `upnpc -l` asks for one entry after another until the router says there
// is no such index (713; 714 or 402 on some). A list without that answer is
// empty or cut short: what it doesn't show is unknown, not absent.
function complete (out) {
  return /GetGenericPortMappingEntry\(\) returned (713|714|402)\b/.test(out)
}

// upnpc saying there is no UPnP router here at all (on stderr). One that
// says it isn't connected is a router whose list is unknown.
function noRouter (r) {
  const said = `${r.out}\n${r.err || ''}`
  return /No IGD UPnP Device found|No valid UPNP Internet Gateway Device found/.test(said) &&
    !/not connected/.test(said)
}

function checkPort (port) {
  if (!Number.isInteger(port) || port < 1024 || port > 65535) throw new Error('port')
}

// `upnpc -s`: is there an IGD, which version, its external address, and
// the LAN address it sees for us.
function parseStatus (out) {
  const found = /Found valid IGD/i.test(out) || /Found a \(not connected\?\) IGD/i.test(out)
  const ext = /ExternalIPAddress\s*=\s*([0-9a-fA-F:.]+)/.exec(out)
  const lan = /Local LAN ip address\s*:\s*([0-9.]+)/.exec(out)
  const v2 = /WANIPConnection:2|WANIPv6FirewallControl/i.test(out)
  return {
    found,
    igd2: found && v2,
    external: ext && net.isIP(ext[1]) ? ext[1] : null,
    lan: lan && net.isIPv4(lan[1]) ? lan[1] : null
  }
}

function parseNatpmp (out) {
  const m = /Public IP address\s*:\s*([0-9.]+)/i.exec(out)
  return { found: !!m, external: m && net.isIPv4(m[1]) ? m[1] : null }
}

function parseNatpmpMap (out) {
  const m = /Mapped public port (\d+) protocol UDP to local port (\d+)/i.exec(out)
  return m ? { external: Number(m[1]), internal: Number(m[2]) } : null
}

class Router {
  constructor ({ run = defaultRun } = {}) {
    this.run = run
    this.kind = 'none' // none | upnp | natpmp | igd2
    this.external = null
    this.lan = null
    this.mapped = null // { port, via }: made, or maybe made, and not yet confirmed removed
    this.mapping = null // the add in flight
    this.removing = null // the removal in flight: an add waits for it
    this.unmaps = 0 // removals asked for: a probe that saw one adds nothing after it
  }

  async detect () {
    const s = parseStatus((await this.run('upnpc', ['-s'])).out)
    if (s.found) {
      this.kind = s.igd2 ? 'igd2' : 'upnp'
      this.external = s.external
      this.lan = s.lan
      return this.report()
    }
    const p = parseNatpmp((await this.run('natpmpc', [], NATPMP_DETECT_MS)).out)
    if (p.found) {
      this.kind = 'natpmp'
      this.external = p.external
      return this.report()
    }
    this.kind = 'none'
    this.external = null
    return this.report()
  }

  async map (port, lanAddress) {
    checkPort(port)
    // After a removal still running, whose delete would take the new one.
    const before = this.removing
    const adding = before ? before.then(() => this._map(port, lanAddress)) : this._map(port, lanAddress)
    this.mapping = adding
    try {
      return await adding
    } finally {
      if (this.mapping === adding) this.mapping = null
    }
  }

  async _map (port, lanAddress) {
    if (this.kind === 'upnp' || this.kind === 'igd2') {
      const lan = lanAddress || this.lan
      if (!lan || !net.isIPv4(lan)) return { ok: false }
      this.lanUsed = lan
      // Listed before asking: some routers replace a mapping instead of
      // refusing, which would take another device's port.
      const unmaps = this.unmaps
      const held = await this.run('upnpc', ['-l'])
      if (this.unmaps !== unmaps) return { ok: false, externalPort: null }
      if (!held.ok) return { ok: false, externalPort: null, unread: true }
      const here = e => e.address === lan && e.port === port
      const holders = entries(held.out, port)
      if (!holders.every(here)) return { ok: false, externalPort: null, taken: true }
      // Nobody seen in a list that stops short isn't nobody: not added.
      if (!holders.length && !complete(held.out)) return { ok: false, externalPort: null, unread: true }
      // Already forwarded to this port under another name (made by hand):
      // it works as it is, and it isn't ours to renew or remove.
      if (holders.some(e => !e.named)) return { ok: true, externalPort: port, kept: true }
      // Noted before asking: a stop while the router answers still removes it.
      this.mapped = { port, via: 'upnp', externalPort: port }
      const r = await this.run('upnpc', ['-e', DESCRIPTION, '-a', lan, String(port), String(port), 'UDP', String(LEASE_SEC)])
      // Read back: the mapping must be listed now.
      const list = await this.run('upnpc', ['-l'])
      const listed = entries(list.out, port)
      const ok = r.ok && listed.some(here)
      const named = listed.some(e => here(e) && e.named)
      // A router that doesn't keep the name: the entry can't be told from a
      // hand-made one later, so it is left to the lease, and never called
      // removed while it is listed.
      if (ok) this.mapped.renamed = !named
      // The router answered and doesn't list it as ours (refused, or another
      // computer holds the port): there is nothing of ours to remove.
      else if (list.ok && (listed.length || complete(list.out)) && !named) this.mapped = null
      return { ok, externalPort: ok ? port : null }
    }
    if (this.kind === 'natpmp') {
      // Kept even if the answer is lost: a NAT-PMP removal only ever touches
      // this computer's own mapping, so asking again is harmless.
      this.mapped = { port, via: 'natpmp', externalPort: port }
      const r = await this.run('natpmpc', ['-a', String(port), String(port), 'udp', String(LEASE_SEC)])
      const m = parseNatpmpMap(r.out)
      const ok = r.ok && !!m && m.internal === port
      if (ok) this.mapped = { port, via: 'natpmp', externalPort: m.external }
      return { ok, externalPort: ok ? m.external : null }
    }
    return { ok: false }
  }

  // ok only when the removal is confirmed; else the mapping stays noted and
  // is tried again.
  unmap () {
    this.unmaps++
    // The add in flight now (not one that will be waiting for this removal).
    const removal = this._unmap(this.mapping)
    const done = removal.then(() => {}, () => {})
    this.removing = done
    done.then(() => { if (this.removing === done) this.removing = null })
    return removal
  }

  async _unmap (adding) {
    if (adding) await adding.catch(() => {})
    const m = this.mapped
    if (!m) return { ok: true }
    const ok = m.via === 'upnp' ? ['gone', 'other'].includes(await this._removeUpnp(m.port, this._ours(), m.renamed))
      : m.via === 'natpmp' ? await this._removeNatpmp(m.port)
        : await this._removeEither(m.port, this._ours(m.lan))
    if (ok && this.mapped === m) this.mapped = null
    return { ok }
  }

  // This computer's LAN addresses, as far as the router was told them.
  _ours (extra = []) {
    return new Set([this.lan, this.lanUsed, ...extra].filter(Boolean))
  }

  // `upnpc -d` removes by external port alone, whoever holds it: so the list
  // is read first, and only an entry that leads to this computer's same port
  // AND carries our name is removed. Another computer's, another house's or
  // a forward the owner made by hand is left alone. Answers:
  //   gone    nothing of ours is there (removed now, or it never was)
  //   other   the port leads here under another name: made by hand, or ours
  //           on a router that drops names; left alone either way
  //   stuck   ours is (or may be) there and wasn't removed
  //   unknown the list couldn't be read, or was empty or cut short
  //   none    there is no UPnP router here
  async _removeUpnp (port, ours, renamed = false) {
    const toUs = e => ours.has(e.address) && e.port === port
    const ourEntry = e => toUs(e) && e.named
    const before = await this.run('upnpc', ['-l'])
    if (!before.ok) return noRouter(before) ? 'none' : 'unknown'
    const held = entries(before.out, port)
    if (!held.some(ourEntry)) {
      if (renamed && held.some(toUs)) return 'stuck'
      if (held.some(toUs)) return 'other'
      return held.length || complete(before.out) ? 'gone' : 'unknown'
    }
    if (!held.every(ourEntry)) return 'stuck' // `-d` could take the other one
    await this.run('upnpc', ['-d', String(port), 'UDP'])
    const after = await this.run('upnpc', ['-l'])
    if (!after.ok) return 'stuck'
    const left = entries(after.out, port)
    if (left.some(ourEntry)) return 'stuck'
    return left.length || complete(after.out) ? 'gone' : 'stuck'
  }

  // Either tool may have made it. NAT-PMP "removes" a mapping that isn't
  // there just as well, so its yes counts only where UPnP has no router, or
  // lists an entry here that only NAT-PMP may take down.
  async _removeEither (port, ours) {
    const upnp = await this._removeUpnp(port, ours)
    const natpmp = await this._removeNatpmp(port)
    return upnp === 'gone' || ((upnp === 'none' || upnp === 'other') && natpmp)
  }

  // RFC 6886: removal is our PRIVATE port with public port and lifetime 0
  // (natpmpc: public, private, protocol, lifetime). Private port 0 would
  // remove every UDP mapping of this computer, other programs' too.
  async _removeNatpmp (port) {
    return (await this.run('natpmpc', ['-a', '0', String(port), 'udp', '0'])).ok
  }

  // A mapping an earlier helper made and never removed (it died, or core
  // did): removed by port, whichever tool made it. Only this one UDP port.
  async unmapStale (port, lanAddresses = []) {
    checkPort(port)
    const ok = await this._removeEither(port, this._ours(lanAddresses))
    // Not removed: noted, so the helper's next unmap tries again.
    if (!ok && !this.mapped) this.mapped = { port, via: 'any', externalPort: port, lan: lanAddresses }
    return { ok }
  }

  report () {
    return { router: this.kind, external: this.external }
  }
}

module.exports = {
  NATPMP_DETECT_MS, Router, parseStatus, parseNatpmp, parseNatpmpMap, DESCRIPTION, LEASE_SEC }
