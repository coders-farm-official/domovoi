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
    execFile(cmd, args, { timeout: timeoutMs, maxBuffer: 64 * 1024, env: { PATH: '/usr/bin:/bin' } },
      (err, stdout) => resolve({ ok: !err, out: String(stdout || '') }))
  })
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
    this.mapped = null // { port, via }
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
    if (this.kind === 'upnp' || this.kind === 'igd2') {
      const lan = lanAddress || this.lan
      if (!lan || !net.isIPv4(lan)) return { ok: false }
      const r = await this.run('upnpc', ['-e', DESCRIPTION, '-a', lan, String(port), String(port), 'UDP', String(LEASE_SEC)])
      // Read back: the mapping must be listed now.
      const list = await this.run('upnpc', ['-l'])
      const ok = r.ok && new RegExp(`UDP\\s+${port}->${lan.replace(/\./g, '\\.')}:${port}\\b`).test(list.out)
      if (ok) this.mapped = { port, via: 'upnp', externalPort: port }
      return { ok, externalPort: ok ? port : null }
    }
    if (this.kind === 'natpmp') {
      const r = await this.run('natpmpc', ['-a', String(port), String(port), 'udp', String(LEASE_SEC)])
      const m = parseNatpmpMap(r.out)
      const ok = r.ok && !!m && m.internal === port
      if (ok) this.mapped = { port, via: 'natpmp', externalPort: m.external }
      return { ok, externalPort: ok ? m.external : null }
    }
    return { ok: false }
  }

  async unmap () {
    const m = this.mapped
    if (!m) return { ok: true }
    this.mapped = null
    if (m.via === 'upnp') {
      const r = await this.run('upnpc', ['-d', String(m.port), 'UDP'])
      return { ok: r.ok }
    }
    const r = await this.run('natpmpc', ['-a', String(m.port), '0', 'udp', '0'])
    return { ok: r.ok }
  }

  // A mapping an earlier helper made and never removed (it died, or core
  // did): removed by port, whichever tool made it. Only this one UDP port;
  // the answer is ok when either tool removed it or none was there.
  async unmapStale (port) {
    checkPort(port)
    this.mapped = null
    const a = await this.run('upnpc', ['-d', String(port), 'UDP'])
    const b = await this.run('natpmpc', ['-a', String(port), '0', 'udp', '0'])
    return { ok: a.ok || b.ok }
  }

  report () {
    return { router: this.kind, external: this.external }
  }
}

module.exports = {
  NATPMP_DETECT_MS, Router, parseStatus, parseNatpmp, parseNatpmpMap, DESCRIPTION, LEASE_SEC }
