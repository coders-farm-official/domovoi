'use strict'
// The lab's fake STUN servers (RFC 5389 Binding only), on the fake
// internet. It answers each Binding request with the address and port it
// came from, built with the helper's own STUN code, and prints one line per
// answer so a red run shows which public mapping each house got.
//
//   node stun_server.js <the helper's src folder> <address:port> [<address:port> ...]

const dgram = require('node:dgram')
const path = require('node:path')

const stun = require(path.resolve(process.argv[2], 'stun.js'))

for (const spec of process.argv.slice(3)) {
  const at = spec.lastIndexOf(':')
  const host = spec.slice(0, at)
  const port = Number(spec.slice(at + 1))
  const sock = dgram.createSocket('udp4')
  sock.on('message', (msg, from) => {
    // A Binding request: type 0x0001, the magic cookie, a 12-byte id.
    if (msg.length < 20 || !stun.looksLikeStun(msg) || msg.readUInt16BE(0) !== 0x0001) return
    sock.send(stun.response(msg.subarray(8, 20), from.address, from.port), from.port, from.address)
    console.log(`stun ${spec}: answered ${from.address}:${from.port}`)
  })
  sock.bind(port, host, () => console.log(`stun ${spec}: listening`))
}
