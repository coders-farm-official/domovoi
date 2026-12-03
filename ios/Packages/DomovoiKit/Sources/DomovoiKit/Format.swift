import Foundation

/// The formatters Home needs, ported from
/// `android/.../ui/components/Format.kt` (read at `df658c2b`).
///
/// ``relTime(_:nowMs:)`` is here because an attention row carries a time —
/// `offline · 2h ago` — and `HealthCheck.at` is the room's last-heard time it
/// comes from (`HealthChecks.kt:143`). ``fmtDur(_:)`` arrived with the rooms
/// section, which draws `1:12 / 3:40` under a room's song. `fmtBytes` is
/// still not here: nothing on Home shows a size.

/// Parse a server timestamp — ISO 8601, with or without an offset.
///
/// `parseInstant` (`Format.kt:12`) tries three shapes in order: an offset
/// date-time, an instant (`…Z`), then a local date-time read in the device's
/// zone. The third is the one that matters: the web backend hands out some
/// timestamps with no zone at all, and a strict ISO parser returns nil for
/// them, which reads downstream as "no time" rather than as "a time I could
/// not read".
///
/// `ISO8601DateFormatter` is used rather than `Date.ISO8601FormatStyle`
/// because the fractional-seconds and no-zone variants need different option
/// sets and the formatter takes them directly. Each is tried once, in the
/// Kotlin's order.
public func parseInstant(_ iso: String?) -> Date? {
    guard let iso, !iso.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return nil }

    // 1 + 2: an offset date-time or an instant. `withInternetDateTime` covers
    // both `+01:00` and `Z`; the fractional-seconds pass is separate because
    // the option changes what the formatter will accept, not just what it
    // tolerates.
    let zoned = ISO8601DateFormatter()
    zoned.formatOptions = [.withInternetDateTime]
    if let date = zoned.date(from: iso) { return date }
    zoned.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
    if let date = zoned.date(from: iso) { return date }

    // 3: a local date-time with no zone — read in the device's zone, which is
    // `LocalDateTime.parse(iso).atZone(ZoneId.systemDefault())`.
    let local = ISO8601DateFormatter()
    local.timeZone = .current
    local.formatOptions = [.withFullDate, .withTime, .withColonSeparatorInTime, .withDashSeparatorInDate]
    if let date = local.date(from: iso) { return date }
    local.formatOptions = [
        .withFullDate, .withTime, .withColonSeparatorInTime, .withDashSeparatorInDate,
        .withFractionalSeconds,
    ]
    return local.date(from: iso)
}

/// `isoMs` (`HomeModels.kt:216`) — a server timestamp as epoch milliseconds.
public func isoMs(_ iso: String?) -> Int64? {
    guard let date = parseInstant(iso) else { return nil }
    // Held to ±JavaScript's last date, so the difference of any two stamps
    // is an Int64 (security audit round 6, IOS-1).
    return WireNumber.epochMs(date)
}

/// `3:04`, `1:02:33` — `fmtDur` (`Format.kt:43`), a room's elapsed and its
/// song's length.
///
/// **A bare em dash, U+2014, for nil** — and also for a negative or
/// non-finite number, which is Kotlin's `takeIf { it.isFinite() && it >= 0 }`
/// and matters here: `roomElapsedSec` is arithmetic over two optionals from
/// the wire, and a NaN rendered as `nan:0-2` would be the one thing on the
/// row nobody could explain.
///
/// Seconds and minutes are two digits, the hour is not padded, and the hour
/// only appears when there is one — `0:07`, not `0:00:07`.
public func fmtDur(_ seconds: Double?) -> String {
    guard let seconds, seconds.isFinite, seconds >= 0 else { return "—" }
    // `Int(1e30)` traps where Kotlin's `toInt()` saturates (security audit
    // round 6, IOS-1): clamped instead.
    let total = WireNumber.int(seconds.rounded()) ?? 0
    let h = total / 3600
    let m = (total % 3600) / 60
    let s = total % 60
    if h > 0 { return String(format: "%d:%02d:%02d", h, m, s) }
    return String(format: "%d:%02d", m, s)
}

/// `2h 14m`, `47m` — a span long enough that seconds are noise.
/// `fmtBigDur` (`Format.kt:62`), which the stats tiles use for a whole
/// library's playing time.
///
/// **A bare em dash for nil**, as `fmtDur` gives, and the hour is left off
/// entirely when there is none: `47m`, not `0h 47m`. Anything negative or
/// non-finite is an em dash too — `fmtBigDur` is handed arithmetic over an
/// optional from the wire, exactly as `fmtDur` is, and Android's version does
/// not guard that: `fmtBigDur(Double.NaN)` over there is `"-2147483648h"`,
/// because `roundToInt()` on a NaN is `Int.MIN_VALUE`.
public func fmtBigDur(_ seconds: Double?) -> String {
    guard let seconds, seconds.isFinite, seconds >= 0 else { return "—" }
    let total = WireNumber.int(seconds.rounded()) ?? 0
    let h = total / 3600
    let m = (total % 3600) / 60
    return h > 0 ? "\(h)h \(m)m" : "\(m)m"
}

/// `0 B`, `512 B`, `1 KB`, `12.4 MB`, `1.08 GB` — `fmtBytes`
/// (`Format.kt:51`), and an em dash for nothing.
///
/// Binary units with decimal names, as Android has it: 1 KB is 1024 bytes.
/// That is what the dashboard shows for the same file, so the two agree, and
/// changing it here would make the phone disagree with the browser about the
/// size of one video.
///
/// A **negative** size reads as the em dash rather than `-3 B`. Android would
/// print the negative (its `b < 1024` branch takes any negative straight to
/// `"$b B"`); a size is a count of bytes, and the server sending one below
/// zero means it does not know, which is what the dash says. The same
/// judgement as ``fmtBigDur``'s guard one batch ago, and recorded for the
/// same reason: it is a deliberate divergence, not an accident.
public func fmtBytes(_ bytes: Int64?) -> String {
    guard let bytes, bytes >= 0 else { return "—" }
    if bytes < 1024 { return "\(bytes) B" }
    let kb = Double(bytes) / 1024
    if kb < 1024 { return String(format: "%.0f KB", kb) }
    let mb = kb / 1024
    if mb < 1024 { return String(format: "%.1f MB", mb) }
    return String(format: "%.2f GB", mb / 1024)
}

/// `just now`, `4m ago`, `2h ago`, `3d ago`, then a date — `relTime`
/// (`Format.kt:21`).
///
/// `relTime(null)` is a bare **em dash**, U+2014, on both platforms
/// (`Format.kt:22`), and a future time reads `in 5m` (`relFuture`, `:34`).
///
/// - Parameter nowMs: the clock to measure against. Android reads
///   `Instant.now()` inside the function; here it is a parameter, because a
///   formatter that reads the wall clock cannot be tested for the boundary it
///   is all about (45 seconds, an hour, a day, thirty days) without waiting
///   for it.
public func relTime(_ iso: String?, nowMs: Int64) -> String {
    relTimeMs(isoMs(iso), nowMs: nowMs)
}

/// The same wording for a time already in epoch **milliseconds**.
///
/// ``relTime(_:nowMs:)`` was the whole function until Files, whose
/// timestamps are `st_mtime` floats rather than ISO strings
/// (``FileEntry/mtime``). The split is a rename, not a second
/// implementation: one wording, one set of boundaries, two ways in — the
/// alternative being a Files copy that disagreed with Home about what
/// "3d ago" means.
public func relTimeMs(_ thenMs: Int64?, nowMs: Int64) -> String {
    // Held to ±JavaScript's last date: a stamp past that is a server's
    // mistake, and the date below must stay one the calendar can name.
    guard let then = thenMs.map({ WireNumber.clamp($0, to: -WireNumber.maxEpochMs...WireNumber.maxEpochMs) }) else {
        return "—"
    }
    let seconds = WireNumber.sub(nowMs, then) / 1000
    if seconds < 0 { return relFuture(WireNumber.sub(0, seconds)) }
    switch seconds {
    case ..<45:
        return "just now"
    case ..<3600:
        return "\(rounded(Double(seconds) / 60.0))m ago"
    case ..<86_400:
        return "\(rounded(Double(seconds) / 3600.0))h ago"
    case ..<(86_400 * 30):
        return "\(rounded(Double(seconds) / 86_400.0))d ago"
    default:
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = .current
        let date = Date(timeIntervalSince1970: Double(then) / 1000)
        let parts = calendar.dateComponents([.year, .month, .day], from: date)
        guard let year = parts.year, let month = parts.month, let day = parts.day else { return "—" }
        return "\(relMonths[month - 1]) \(day), \(year)"
    }
}

/// `relFuture` (`Format.kt:34`).
private func relFuture(_ seconds: Int64) -> String {
    switch seconds {
    case ..<60: return "in \(seconds)s"
    case ..<3600: return "in \(rounded(Double(seconds) / 60.0))m"
    case ..<86_400: return "in \(rounded(Double(seconds) / 3600.0))h"
    default: return "in \(rounded(Double(seconds) / 86_400.0))d"
    }
}

/// Kotlin's `roundToInt()`: half away from zero, which `Foundation.rounded()`
/// also is by default. Every argument here is non-negative.
///
/// Internal rather than private since ``LibraryStats/tiles`` needs the same
/// rounding for its "N minutes" line: two roundings of one number in one
/// module is how two screens come to disagree about a duration by a minute.
func rounded(_ value: Double) -> Int {
    WireNumber.int(value.rounded()) ?? 0
}

/// `DateTimeFormatter.ofPattern("MMM d, yyyy")` in the JVM's default locale
/// gives English month abbreviations with a capital — `Oct 29, 2026`.
///
/// Spelt out rather than taken from a `DateFormatter`, for the reason
/// ``homeDate(ms:timeZone:)``'s tables are: a locale formatter would spell it
/// differently per region while the same house's dashboard did not.
private let relMonths = [
    "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
]
