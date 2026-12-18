package com.domovoi.app.calls

import java.net.Inet4Address
import java.net.Inet6Address
import java.net.InetAddress
import java.net.NetworkInterface

/**
 * The phone's own direct-link candidates for a call from away (Security's
 * C3; the house's rule is domovoi/calls_away.py `usable_phone_candidates`).
 * The phone offers only what the house would keep, so it never hands over
 * an address it would drop anyway (a private one says something about the
 * network the phone is on):
 *
 * - never loopback, multicast, unspecified, link-local, reserved,
 *   broadcast or an IPv4-mapped IPv6 address (the friend-house rule);
 * - only a globally routable one: no 10/8, 172.16/12, 192.168/16,
 *   100.64/10, the documentation, benchmark and IETF ranges, and on IPv6
 *   only global unicast (2000::/3) without Teredo 2001::/32 (and the rest of
 *   2001::/23), documentation 2001:db8::/32, 6to4 2002::/16 or 3fff::/20 —
 *   NAT64 64:ff9b::/96 and fc00::/7 are outside 2000::/3 already;
 * - the family matching the address, a port 1..65535, each once, at most 16.
 */
object CallCandidates {
    private data class Net(val prefix: ByteArray, val bits: Int)

    private fun net(addr: String, bits: Int) = Net(InetAddress.getByName(addr).address, bits)

    /** A block written as "address/bits" (the RFC 1918 192.168 block reads as one). */
    private fun net(cidr: String) = cidr.split('/').let { (addr, bits) -> net(addr, bits.toInt()) }

    private val V4_NOT_GLOBAL = listOf(
        net("0.0.0.0", 8), net("10.0.0.0", 8), net("100.64.0.0", 10), net("127.0.0.0", 8),
        net("169.254.0.0", 16), net("172.16.0.0", 12), net("192.0.0.0", 24), net("192.0.2.0", 24),
        net("192.88.99.0", 24), net("192.168.0.0/16"), net("198.18.0.0", 15), net("198.51.100.0", 24),
        net("203.0.113.0", 24), net("224.0.0.0", 4), net("240.0.0.0", 4),
    )

    private val V6_GLOBAL_UNICAST = net("2000::", 3)

    private val V6_NOT_GLOBAL = listOf(
        net("2001::", 23), net("2001:db8::", 32), net("2002::", 16), net("3fff::", 20),
        // NAT64 and the rest are outside 2000::/3; listed for a reader.
        net("64:ff9b::", 96), net("64:ff9b:1::", 48), net("fc00::", 7), net("fe80::", 10),
    )

    private fun within(addr: ByteArray, n: Net): Boolean {
        if (addr.size != n.prefix.size) return false
        var bits = n.bits
        var i = 0
        while (bits > 0) {
            val mask = if (bits >= 8) 0xFF else (0xFF shl (8 - bits)) and 0xFF
            if ((addr[i].toInt() and mask) != (n.prefix[i].toInt() and mask)) return false
            bits -= 8
            i++
        }
        return true
    }

    /** Whether the house would ever probe [ip]. */
    fun globallyRoutable(ip: InetAddress): Boolean {
        val raw = ip.address
        return when (ip) {
            is Inet4Address -> raw.size == 4 && V4_NOT_GLOBAL.none { within(raw, it) } &&
                !(raw.all { it == 0xFF.toByte() })
            is Inet6Address -> raw.size == 16 && within(raw, V6_GLOBAL_UNICAST) && V6_NOT_GLOBAL.none { within(raw, it) }
            else -> false
        }
    }

    /** A numeric address only: never a name (no lookup ever happens here). */
    private val NUMERIC = Regex("^[0-9A-Fa-f:.]{2,45}$")

    private fun parse(address: String): InetAddress? {
        if (!NUMERIC.matches(address)) return null
        // An IPv4-mapped IPv6 literal comes back from Java as Inet4Address:
        // refused here, as the house refuses it.
        if (address.contains(':') && address.contains('.')) return null
        return runCatching { InetAddress.getByName(address) }.getOrNull()
    }

    /** The candidates the house would keep, in order: at most 16. */
    fun usable(candidates: List<Candidate>): List<Candidate> {
        val seen = HashSet<Triple<Int, String, Int>>()
        val out = ArrayList<Candidate>()
        for (c in candidates) {
            if (c.kind !in AwayCallWire.CANDIDATE_KINDS || c.port !in 1..65535) continue
            val ip = parse(c.address) ?: continue
            val family = if (ip is Inet6Address) 6 else 4
            if (family != c.family || !globallyRoutable(ip)) continue
            val text = ip.hostAddress?.substringBefore('%') ?: continue
            if (!seen.add(Triple(family, text, c.port))) continue
            out += Candidate(family, c.kind, text, c.port)
            if (out.size == AwayCallWire.MAX_CANDIDATES) break
        }
        return out
    }

    /** This phone's own globally routable addresses (in practice its global
     *  IPv6 ones: a phone's IPv4 is almost always behind a NAT), as `ipv6`
     *  candidates on [port], the direct link's UDP port. */
    fun own(port: Int): List<Candidate> {
        val all = runCatching { NetworkInterface.getNetworkInterfaces()?.toList().orEmpty() }.getOrDefault(emptyList())
        val found = all.filter { runCatching { it.isUp && !it.isLoopback }.getOrDefault(false) }
            .flatMap { it.inetAddresses.toList() }
            .map { ip -> Candidate(if (ip is Inet6Address) 6 else 4, if (ip is Inet6Address) "ipv6" else "lan", ip.hostAddress?.substringBefore('%') ?: "", port) }
        return usable(found)
    }
}
