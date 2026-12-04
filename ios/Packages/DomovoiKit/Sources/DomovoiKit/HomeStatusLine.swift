import Foundation

// ---------------------------------------------------------------------------
// The header's counts, and the first-run hint — the port of
// `HomeModels.kt:515` and `:686`, and `HomeScreen.kt:271`, `:282`
// (read at `6859b1f7`); map §3.1 and §3.8.
// ---------------------------------------------------------------------------

/// `statusLine(rooms, coreDown, active)` (`HomeModels.kt:515`) — the parts
/// after the date, which ``HomeHeaderState/spokenLine`` joins with
/// `  ·  `.
///
/// ### nil rooms and empty rooms are different, and that is the whole trap
///
/// `rooms` is handed in **only when the rooms read answered with data**:
/// Android writes `statusLine(if (sats.data != null) rooms else null, …)`
/// (`HomeScreen.kt:271`). So:
///
/// - **nil** → no room parts at all, and the **timer parts still count**.
///   The timers come from a different read of a different table, so a failed
///   rooms read is no reason to stop saying there are two timers running.
/// - **empty** → the single part `no rooms yet`, which is a statement about
///   the house and not about the read.
///
/// Collapsing the two is map §11.2 in a new place: three lines below this
/// call, Home hands the health checks `sats.data.orEmpty()` instead, so with
/// the rooms read failed they report that none of the rooms is offline. The
/// status line gets it right and the attention card does not, on the same
/// screen, from the same read. This function keeps the optional, and
/// `theStatusLineTellsNoRoomsApartFromNoRoomsRead` is the test that stops it
/// being helpfully flattened later.
///
/// ### The order, which is pinned verbatim on Android
///
/// `N online`, then `N offline` if any, `N waiting` if any, `N playing` if
/// any. Then `N timer`/`N timers` and `N reminder`/`N reminders` off the
/// active list.
///
/// ### While the core is down there are no online or offline counts (1.5.1)
///
/// The web backend then reads **every** room as offline, so "0 online · 4
/// offline" was made up (owner, 2026-12-02; the web's `585afef71`). The
/// parts are `last known`, `N rooms` and `last seen 2m ago`, the newest of
/// the rooms' ``HomeRoom/lastHeardAt``.
///
/// ### A held read says when it is from
///
/// `heldAsOf` is set when the rooms on screen are an older read kept after a
/// newer one failed (``HomeModel/roomsHeld``; on iPhone, for one, while the
/// phone holds its token because the core can't prove the server). Then the
/// parts are `last known as of 3:05pm` and `N rooms`: an age would imply the
/// rooms were offline that long.
///
/// `online` is counted from ``HomeRoom/online`` (`status == "online"`), while
/// `offline` and `waiting` are counted from `status` **equalling** those
/// words — so a room with some other status, or none, is in none of the three
/// counts. That is the Kotlin's arithmetic, and it means the parts need not
/// add up to the number of rooms.
public func statusLine(
    rooms: [HomeRoom]?,
    coreDown: Bool,
    active: [HomeTimer],
    nowMs: Int64,
    heldAsOf: String? = nil
) -> [String] {
    var line: [String] = []
    if let rooms {
        if rooms.isEmpty {
            line.append(HomeRoomStrings.noRoomsYet)
        } else if let heldAsOf {
            line.append(HomeStatusStrings.lastKnownAsOf + heldAsOf)
            line.append(plural(rooms.count, HomeStatusStrings.room))
        } else if coreDown {
            line.append(HomeRoomStrings.lastKnown)
            line.append(plural(rooms.count, HomeStatusStrings.room))
            if let newest = newestStamp(rooms.map(\.lastHeardAt)) {
                line.append(lastSeenLine(newest, nowMs: nowMs))
            }
        } else {
            line.append("\(rooms.filter(\.online).count)\(HomeStatusStrings.onlineSuffix)")
            let off = rooms.filter { $0.status == "offline" }.count
            let waiting = rooms.filter { $0.status == "waiting" }.count
            if off > 0 { line.append("\(off)\(HomeStatusStrings.offlineSuffix)") }
            if waiting > 0 { line.append("\(waiting)\(HomeStatusStrings.waitingSuffix)") }
            let playing = rooms.filter { roomRank($0) == 0 }.count
            if playing > 0 { line.append("\(playing)\(HomeStatusStrings.playingSuffix)") }
        }
    }
    let timers = active.filter { !$0.isReminder }.count
    let reminders = active.count - timers
    if timers > 0 { line.append(plural(timers, HomeTimerStrings.timer)) }
    if reminders > 0 { line.append(plural(reminders, HomeTimerStrings.reminder)) }
    return line
}

/// The count words of the status line. Each is a **tail** with a number in
/// front of it, which is why they are stored with their leading space:
/// dropping it is how `3online` ships.
public enum HomeStatusStrings {
    public static let onlineSuffix = " online"
    public static let offlineSuffix = " offline"
    public static let waitingSuffix = " waiting"
    public static let playingSuffix = " playing"
    /// `N room` / `N rooms` while the core is down or the read is held.
    public static let room = "room"
    /// Before the time a held read landed: `last known as of 3:05pm`.
    public static let lastKnownAsOf = "last known as of "
}

/// When a held rooms read landed, for `last known as of …`: the clock time
/// (``homeClock(ms:timeZone:)``) on the same day, else the date before it
/// (`Dec 1, 3:05pm`), so a read from yesterday never reads as today's.
public func homeAsOf(ms: Int64, nowMs: Int64, timeZone: TimeZone) -> String {
    let clock = homeClock(ms: ms, timeZone: timeZone)
    guard dayStartMs(ms: ms, timeZone: timeZone) != dayStartMs(ms: nowMs, timeZone: timeZone) else {
        return clock
    }
    let format = DateFormatter()
    format.locale = Locale(identifier: "en_US_POSIX")
    format.timeZone = timeZone
    format.dateFormat = "MMM d"
    return format.string(from: Date(timeIntervalSince1970: Double(ms) / 1000)) + ", " + clock
}

// MARK: - the first-run hint

/// The manual's answer, **including "asked, and got nothing"** —
/// `ManualAnswer` (`HomeScreen.kt:283`).
///
/// A struct wrapping an optional rather than a bare optional, for the reason
/// Android wraps it: `hint != nil` with `phrase == nil` still draws the card,
/// using the fallback. A bare `String?` would make "the manual has not been
/// read yet" and "the manual was read and had no phrase" the same value, and
/// the card would either flash the fallback before the read lands or never
/// appear on a server whose manual is missing.
public struct HomeHint: Equatable, Sendable {

    /// The manual's Start here, its first `try saying` phrase; nil when the
    /// manual could not be read or had none.
    public let phrase: String?

    public init(phrase: String?) {
        self.phrase = phrase
    }

    /// What the card actually shows — ``hintPhrase(_:)``, never nil.
    public var text: String { hintPhrase(phrase) }
}

/// `HOME_HINT_FALLBACK` (`HomeModels.kt:686`).
///
/// Chosen rather than picked: a timer works on a fresh install by the fast
/// path, with no internet and no plugins, so the first thing the card ever
/// suggests is the first thing that will work.
public let homeHintFallback = "set a timer for 10 minutes"

/// `hintPhrase(startPhrase)` (`HomeModels.kt:690`) — the manual's phrase, or
/// the fallback. A blank phrase is not a phrase (`isNotBlank`).
public func hintPhrase(_ startPhrase: String?) -> String {
    guard let startPhrase, !startPhrase.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
        return homeHintFallback
    }
    return startPhrase
}

/// Whether this is a first run — all four conditions (`HomeScreen.kt:282`).
///
/// **Two of them require the read to have answered with data**, which is what
/// `?.isEmpty() == true` means in Kotlin and is false for null. Hence the
/// optionals here rather than booleans: an empty rooms list and a rooms read
/// that failed are different facts, and only the first means the house is
/// empty. Pass the reads' `data` straight in.
///
/// - Parameters:
///   - rooms: `sats.data` — nil until it has answered **with data**.
///   - timers: `timers.data` — only that it answered; the list's contents are
///     the next parameter's business.
///   - activeTimers: `tv.active`, from the timer view, which is why this
///     takes the derived list and not the read: a house with a running timer
///     is in use whatever else is empty.
///   - events: `cal.data`, nil until it has answered with data.
public func homeFirstRun(
    rooms: [HomeRoom]?,
    timers: HomeTimerList?,
    activeTimers: [HomeTimer],
    events: [HomeEvent]?
) -> Bool {
    guard let rooms, rooms.isEmpty else { return false }
    guard timers != nil else { return false }
    guard activeTimers.isEmpty else { return false }
    guard let events, events.isEmpty else { return false }
    return true
}

/// The first-run card's strings (map §6.6). Pinned against the Kotlin on disk
/// by `ShellStringsTests`.
public enum HomeFirstRunStrings {

    /// `HomeSections.kt:994`.
    public static let trySaying = "try saying"

    /// `HomeSections.kt:1006` — the link to the Manual.
    public static let startHere = "start here"

    /// The phrase is drawn **wrapped in curly double quotes**, in monospace,
    /// with no spaces inside them (`HomeSections.kt:1000`): **U+201C** and
    /// **U+201D**, not the ASCII `"`.
    public static let openQuote = "“"
    public static let closeQuote = "”"

    /// `“set a timer for 10 minutes”`, quotes included.
    public static func quoted(_ phrase: String) -> String {
        openQuote + phrase + closeQuote
    }
}

// MARK: - announce, and the everything grid's strings

/// The announce section's strings (map §6.6). Its text and its send are
/// hoisted out of the section on Android, and the comment says why: "the
/// section is a `LazyColumn` item, and scrolling it out of view while a send
/// is in flight would cancel the request (and its toast) with it"
/// (`HomeScreen.kt:347`). **A `LazyVStack` row holding a `Task` is the
/// identical bug**, so 3b hoists it too.
public enum HomeAnnounceStrings {

    /// The card title (`HomeSections.kt:857`).
    public static let title = "announce"

    /// The header pill with no room online (`HomeSections.kt:859`).
    public static let noRoomsOnline = "no rooms online"

    /// The header pill while the core isn't answering: which rooms are
    /// online is unknown then, so no count (`HomeSections.kt` `HomeAnnounce`).
    public static let serverNotAnswering = "server not answering"

    /// …and with some: a count plus ``HomeStatusStrings/onlineSuffix``.
    public static func onlinePill(_ count: Int) -> String {
        "\(count)\(HomeStatusStrings.onlineSuffix)"
    }

    /// The field's placeholder (`HomeSections.kt:871`).
    public static let placeholder = "say something in every room"

    /// The send button's word on a wide pane (`HomeSections.kt:889`).
    public static let send = "send"

    /// The megaphone's accessibility label (`HomeSections.kt:885`), which on
    /// a phone is all the button has.
    public static let announceInEveryRoom = "announce in every room"
}

/// Whether the announce field and its button are live.
///
/// `announceOnline` is **forced to 0 while the core is down**
/// (`HomeScreen.kt:352`), "so the field greys out rather than offering to
/// speak into a house that cannot hear" — the owner's no-misleading-controls
/// rule, already applied in the Kotlin.
public func announceOnlineCount(onlineRooms: Int, coreDown: Bool) -> Int {
    coreDown ? 0 : onlineRooms
}

/// The announce card's pill: `server not answering` while the core is
/// down, `no rooms online`, or `<n> online`; and whether it is the brand
/// (live) tone. Android's `HomeAnnounce` pill, word for word.
public func announcePill(onlineCount: Int, coreDown: Bool) -> (label: String, live: Bool) {
    if coreDown { return (HomeAnnounceStrings.serverNotAnswering, false) }
    if onlineCount == 0 { return (HomeAnnounceStrings.noRoomsOnline, false) }
    return (HomeAnnounceStrings.onlinePill(onlineCount), true)
}

/// `enabled = msg.isNotBlank() && !none && !sending` (`HomeSections.kt:881`).
public func announceSendEnabled(message: String, onlineCount: Int, sending: Bool) -> Bool {
    !message.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && onlineCount > 0 && !sending
}

/// The `everything` card's strings (map §6.6).
public enum HomeEverythingStrings {

    /// The card title (`HomeSections.kt:1028`).
    public static let title = "everything"

    /// …and its header link, which opens Settings → App layout.
    public static let editTheBar = "edit the bar"
}
