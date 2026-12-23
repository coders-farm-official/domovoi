'use strict'
// Addresses: which ones a probe may ever go to, which are private or the
// internet provider's shared range, this machine's LAN and global IPv6
// addresses, and what two STUN answers say about the router.

const net = require('node:net')
const os = require('node:os')
const { ipv6Bytes } = require('./stun')

function v4 (address) {
  return address.split('.').map(Number)
}

function isPrivate4 (address) {
  const [a, b] = v4(address)
  return a === 10 || (a === 172 && b >= 16 && b <= 31) || (a === 192 && b === 168)
}

// 100.64.0.0/10: the internet provider shares one address between homes.
function isCarrierNat (address) {
  if (!net.isIPv4(address)) return false
  const [a, b] = v4(address)
  return a === 100 && b >= 64 && b <= 127
}

// Never loopback, multicast, unspecified, link-local, reserved, broadcast
// or v4-mapped (mirrors direct_wire.usable). `loopbackOk` is for tests.
function usable (address, { loopbackOk = false } = {}) {
  if (net.isIPv4(address)) {
    const [a, b] = v4(address)
    if (a === 127) return loopbackOk
    if (a === 0 || a >= 224) return false // unspecified, multicast, reserved, broadcast
    if (a === 169 && b === 254) return false
    return true
  }
  if (net.isIPv6(address)) {
    if (address.includes('.') || address.includes('%')) return false // v4-embedded, or scoped
    const raw = ipv6Bytes(address)
    if (raw.every((x, i) => i === 15 ? x === 1 : x === 0)) return loopbackOk // ::1
    if (raw.every(x => x === 0)) return false
    if (raw[0] === 0xff) return false // multicast
    if (raw[0] === 0xfe && (raw[1] & 0xc0) === 0x80) return false // link-local
    if (raw.subarray(0, 10).every(x => x === 0) && raw[10] === 0xff && raw[11] === 0xff) return false
    return true
  }
  return false
}

// A PHONE's candidate for a call from away (CALLS.md 8.2, Security's C3),
// checked here again after core: `usable`, and globally routable only: no
// private or shared IPv4 (RFC 1918, 100.64/10), no documentation or
// benchmarking range, IPv6 only from 2000::/3, never 2001:db8::/32 and
// never a tunnel or translator (Teredo, 6to4, NAT64) that can hide one.
// `loopbackOk` is for tests.
function usablePhone (address, { loopbackOk = false } = {}) {
  if (!usable(address, { loopbackOk })) return false
  if (net.isIPv4(address)) {
    const [a, b, c] = v4(address)
    if (a === 127) return loopbackOk
    if (isPrivate4(address) || isCarrierNat(address)) return false
    if (a === 192 && b === 0 && (c === 0 || c === 2)) return false // 192.0.0/24, 192.0.2/24
    if (a === 198 && (b === 18 || b === 19)) return false // benchmarking
    if (a === 198 && b === 51 && c === 100) return false
    if (a === 203 && b === 0 && c === 113) return false
    return true
  }
  if (!isGlobal6(address)) return false
  const raw = ipv6Bytes(address)
  if (raw[0] === 0x20 && raw[1] === 0x01 && raw[2] === 0x0d && raw[3] === 0xb8) return false // documentation
  // Tunnels and translators that can carry a private IPv4 address inside:
  // Teredo 2001::/32, 6to4 2002::/16, NAT64 64:ff9b::/96 and 64:ff9b:1::/48.
  if (raw[0] === 0x20 && raw[1] === 0x01 && raw[2] === 0x00 && raw[3] === 0x00) return false
  if (raw[0] === 0x20 && raw[1] === 0x02) return false
  if (raw[0] === 0x00 && raw[1] === 0x64 && raw[2] === 0xff && raw[3] === 0x9b) return false
  return true
}

// One spelling per address, to compare them (IPv6 has many).
function canonical (address) {
  if (net.isIPv6(address) && !address.includes('%') && !address.includes('.')) return ipv6Bytes(address).toString('hex')
  return address
}

function isGlobal6 (address) {
  if (!net.isIPv6(address) || address.includes('.') || address.includes('%')) return false
  const raw = ipv6Bytes(address)
  return (raw[0] & 0xe0) === 0x20 // 2000::/3
}

// This machine's own addresses: private IPv4 on the LAN, global IPv6.
function localAddresses (interfaces = os.networkInterfaces()) {
  const lan = []
  const ipv6 = []
  for (const list of Object.values(interfaces)) {
    for (const i of list || []) {
      if (i.internal) continue
      if (i.family === 'IPv4' || i.family === 4) {
        if (usable(i.address) && !isCarrierNat(i.address)) lan.push(i.address)
      } else if (isGlobal6(i.address)) {
        ipv6.push(i.address)
      }
    }
  }
  return { lan: [...new Set(lan)], ipv6: [...new Set(ipv6)] }
}

// What two STUN answers (from two different servers) say:
//   open          the mapped address is one of this machine's own
//   keeps_port    one mapping per port, and the port number kept
//   one_mapping   one mapping per port, another number (punchable)
//   changes_port  a new mapping per destination (hard)
//   udp_blocked   no answer at all, though at least two servers were asked
//                 (their names resolved and the requests went out), and
//                 the router didn't take a mapping either
//   unknown       otherwise, with fewer than two answers
// `asked`: how many servers a request was actually sent to.
// `routerMapped`: the router's UPnP / NAT-PMP mapping worked, so the router
// is reachable and not every UDP path is shut: never "blocked" then.
function classify (answers, localPort, ownAddresses = [], asked = 0, routerMapped = false) {
  const ok = answers.filter(a => a && a.address)
  if (!ok.length) return asked >= 2 && !routerMapped ? 'udp_blocked' : 'unknown'
  if (ok.some(a => ownAddresses.includes(a.address))) return 'open'
  if (ok.length < 2) return ok[0].port === localPort ? 'keeps_port' : 'unknown'
  const [a, b] = ok
  if (a.address !== b.address || a.port !== b.port) return 'changes_port'
  return a.port === localPort ? 'keeps_port' : 'one_mapping'
}

// Carrier NAT or a second router: the router's "external" address is
// itself private or shared, or the outside saw a different one.
function routerSituation (externalFromRouter, stunAddress) {
  const out = { carrierNat: false, twoRouters: false }
  if (externalFromRouter) {
    if (isCarrierNat(externalFromRouter)) out.carrierNat = true
    else if (net.isIPv4(externalFromRouter) && isPrivate4(externalFromRouter)) out.twoRouters = true
  }
  if (externalFromRouter && stunAddress && stunAddress !== externalFromRouter && !out.twoRouters) {
    out.carrierNat = true
  }
  return out
}

module.exports = { usable, usablePhone, canonical, isCarrierNat, isPrivate4, isGlobal6, localAddresses, classify, routerSituation }
