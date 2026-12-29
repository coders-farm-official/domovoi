import Foundation

/// Away chat's words (1.5.0). The ten chat lines are **shared with Android
/// word for word** (core-0070, the brief to both apps): change one only with
/// its twin in `android/`.
public enum AwayStrings {

    // MARK: shared with Android, exactly

    public static let connecting = "Connecting to your house…"
    public static let unreachable = "Can't reach your house."
    public static let awayOff = "Chat from away is turned off on your house."
    public static let internetOff = "Your house's internet setting doesn't allow chat from away."
    /// ERR `ai_off` with no sentence of its own (the house's `detail` is said
    /// when it has one; core-0103's sentence).
    public static let aiOff = "AI is off on this house, so I can only do house commands, like timers, music and announcements."
    public static let notSetUpAnyMore = "Away chat isn't set up for this phone any more."
    /// An unsigned "not enrolled" (R7F-IOS-ID-1): the keys are kept.
    public static let mayNotBeSetUp = "Away chat may not be set up for this phone any more. Check it at home: set it up again, or turn it off."
    public static let setUpAgain = "Set up again"
    /// The Keychain kept away chat's keys after a wipe the person asked for.
    public static let keysNotRemoved = "Away chat's keys couldn't be removed from this phone. Try again."
    public static let setUpAgainAtHome = "Away chat needs setting up again at home."
    public static let pictureFailed = "That picture couldn't be sent."
    /// One text per refusal code (core-0094), shared with Android exactly.
    /// `busy`: a reply is still running for this phone (the house's one, or
    /// this phone's own one-send-at-a-time on the connection).
    public static let busy = "Your house is still answering your last message."
    /// `rate`: the house's request limit (honouring its `retry_after`).
    public static let rate = "You're sending messages too fast. Wait a moment."
    /// `unavailable`: the house couldn't answer this time.
    public static let unavailable = "Your house couldn't answer right now. Try again shortly."
    public static let somethingWrong = "Something went wrong."
    /// Under a message away chat is still trying to send (the house can't be
    /// reached yet: ``AwayRetry``).
    public static let sending = "Sending…"
    /// Where the chat shows its status, while at least one message waits
    /// for the house (``AwayRetry``).
    public static let reconnecting = "Your house is reconnecting. This can take a few minutes after it restarts."
    /// Under a message whose last try was in flight when it stopped: the
    /// house may already have it, so it is never said to be taken back.
    /// Tapping it sends it again with the same `client_id`.
    public static let mayHaveBeenSent = "May have been sent. Tap to retry"
    /// Takes a waiting message back, so it is never sent.
    public static let dontSend = "Don't send"
    /// Under a message that never reached the house (core-0098); tapping it
    /// sends it again with the same `client_id`.
    public static let notSent = "Not sent. Tap to retry"
    /// Under a "May I look this up online?" card away (core-0099): its
    /// buttons can't be answered over away chat in 1.5.0.
    public static let lookupAtHome = "Looking things up online works when you're home."
    /// A lookup card's answer from away (1.6.0, `chat.lookup`), refused
    /// with `already_answered`: the chat is read again to show its answer.
    /// Shared with Android exactly.
    public static let lookupAlreadyAnswered = "That was already answered."
    /// Refused with `not_found`: the card isn't in this chat any more.
    /// Shared with Android exactly.
    public static let lookupNotFound = "That question isn't there any more."
    /// Under a card in a chat this phone may read and not write: its
    /// answers would be refused. Shared with Android exactly.
    public static let lookupReadOnly = "Only someone who can write in this chat can answer this."
    /// Turning it off from away when nothing changed (ERR unavailable or
    /// rate on `away.leave`, or the house not reached). Shared with Android.
    public static let leaveKept = "Your house couldn't turn chat from away off just now, so it's still on. Try again shortly."
    /// Away, in Chat's list (Android's twin), and what it says once done.
    public static let turnOffFromAway = "turn off chat from away"
    public static let turnedOff = "chat from away is off"
    /// Over 32,000 code points (the home send's cap, core-0078).
    public static let tooLong = "That message is too long to send."
    /// The house's enrolment answer didn't hold up (R7-TOR-1): unsigned, not
    /// signed by the house this phone paired with, or not about this phone's
    /// own keys. Nothing was kept. Shared with Android exactly.
    public static let setUpUnsafe = "Away chat couldn't be set up safely. Try again at home."
    /// 400 `bad_challenge` or 503 `identity_unavailable` on the enrolment:
    /// the house can't sign an answer just now. Shared with Android exactly.
    public static let houseBusy = "Your house is busy. Try again shortly."
    /// 503 `starting` on the enrolment (or an unsigned status): the house is
    /// still starting. Nothing was set up; not an error.
    public static let houseStarting = "Your house is still starting. Try again in a minute."
    /// The signed status showed keys this phone didn't make: they were
    /// dropped and away chat set up again. Shared with Android exactly.
    public static let setUpAgainForPhone = "Away chat was set up again for this phone."
    /// Settings' button after the house enrolled keys that weren't this
    /// phone's (and was asked to drop them). Shared with Android exactly.
    public static let tryAgain = "Try again"

    /// The offer, on a profile claim, right after pairing and in Settings
    /// (core-0070, core-0092), with its two buttons.
    public static let offer = "Chat with your house when you're away? You can turn this off any time."
    public static let offerYes = "Yes"
    public static let offerNo = "Not now"

    /// What a Yes says where it was tapped (Android's toast for a setup is
    /// "chat from away is on").
    public static let offerOn = "chat from away is on"
    public static let offerWaitingForConnection = "Setting up chat from away\u{2026} waiting for your house."
    public static let offerHouseStarting = "Your house is getting ready. Trying again in a few seconds\u{2026}"
    /// After the tries ran out: the reason, then where to try by hand.
    public static func offerGaveUp(_ reason: String) -> String {
        "\(reason) Turn it on in Settings \u{203A} Chat from away."
    }

    // MARK: this app's own

    /// The one line over a list or chat that is the phone's saved copy.
    public static func savedCopy(ago: String) -> String {
        "Saved copy from \(ago). New messages will show when you're back online."
    }

    /// The marker in the chat's header on the away path.
    public static let marker = "Away"
    public static let markerLabel = "Away chat: talking to your house from away"

    /// Settings' own button.
    public static let turnOn = "Turn on"
    public static let settingsTitle = "Chat from away"
    public static let settingsOn = "On for this phone"
    public static let settingsOff = "Off for this phone"
    public static let turnOff = "Turn off"
    public static let settingUp = "Setting it up…"
    public static let turningOff = "Turning it off…"
    public static let homeNetworkOnly = "Away chat is set up on your home network. Try again at home."
    public static let guestPhone = "Away chat is for household members' phones."
    public static let deviceKeyNeeded = "This phone needs to reconnect to your house first. Try again in a moment."
    public static let houseNotSetUp = "Finish setting up your house on the dashboard first."
    public static let engineMissing = "This build can't reach your house from away yet."
    /// Shown while the first enrolment is in flight: the house may be
    /// finishing a security check, which can take up to 45 s.
    public static let settingUpLink = "Setting up a secure link to your house\u{2026}"
    /// Shared with Android (B1, core-0077): the house's onion isn't ready for
    /// this phone yet (`starting`, `publishing` or any state but `ready`).
    public static let gettingReady = "Your house is getting ready. This can take a minute or two."
    /// The onion still can't be found after the "getting ready" window
    /// (``AwayChatController/readyWindowSec``): a house that was off or had
    /// away chat switched off can't be told from one that is slow, and
    /// nothing answers a phone that isn't connected, so it says only what is
    /// known and where the truth is (the home check).
    public static let houseNotAnswering = "Your house isn't answering. Away chat may be off \u{2014} check at home."
    /// Shared with Android (core-0107): ``gettingReady`` once the house said
    /// how long (`seconds_left`) and that time has run out.
    public static let gettingReadyAlmost = "Your house is getting ready. Almost there."

    /// The "getting ready" line with the house's countdown, shared with
    /// Android (core-0107). Nil `secondsLeft` keeps ``gettingReady`` as it is.
    public static func gettingReady(secondsLeft: Int?) -> String {
        guard let secondsLeft else { return gettingReady }
        return secondsLeft > 0 ? "Your house is getting ready. About \(secondsLeft) s left." : gettingReadyAlmost
    }

    /// `line` with the countdown, when it is the "getting ready" line.
    public static func withCountdown(_ line: String?, secondsLeft: Int?) -> String? {
        line == gettingReady ? gettingReady(secondsLeft: secondsLeft) : line
    }

    /// Whole seconds from `now` until `readyBy` (rounded up, never below 0),
    /// or nil when the house didn't say. Both in the same clock's seconds.
    public static func secondsLeft(until readyBy: Double?, now: Double) -> Int? {
        guard let readyBy, readyBy.isFinite, now.isFinite else { return nil }
        let left = (readyBy - now).rounded(.up)
        guard left.isFinite else { return nil }
        return Int(min(max(left, 0), Double(HouseSeconds.ceiling)))
    }
    /// The away entry in the phone's own shell, when the house is out of reach.
    public static let openAwayChat = "Chat with your house"
    public static let stop = "stop"
    public static let attachPicture = "Add a picture"
    public static let removePicture = "Remove the picture"
    public static let pictureNotHere = "A picture (not on this phone)"
    public static let pictureAttached = "Picture attached"

    /// The line for a house `ERR` (§5). `hadPicture`: the request carried one.
    public static func line(for err: AwayErr, hadPicture: Bool = false) -> String {
        switch err.code {
        case "unsupported_picture": return pictureFailed
        case "too_large": return hadPicture ? pictureFailed : somethingWrong
        case "busy": return busy
        case "rate": return rate
        case "unavailable": return unavailable
        case "ai_off": return err.detail.isEmpty ? aiOff : err.detail
        case "forbidden": return err.detail.isEmpty ? somethingWrong : err.detail
        default: return somethingWrong
        }
    }

    /// Whether sending a refused or dropped message again could work (the
    /// "Tap to retry" marker), as Android's `awayRetryable`: not for a
    /// message too long, a picture refused, a forbidden chat or AI off, and
    /// not after the house's goodbye with a reason (except that it is off).
    public static func retryable(_ error: any Error) -> Bool {
        switch error {
        case let err as AwayErr:
            return !["too_long", "too_large", "picture_too_large", "unsupported_picture", "forbidden", "ai_off"]
                .contains(err.code)
        case let closed as AwayClosed:
            // The house turned away chat off (or its internet setting
            // doesn't allow it): it may be turned on again, and the message
            // stays with its way to send it once it is. Any other goodbye
            // with a reason (revoked) ends it.
            if case .bye(let reason) = closed { return ["away_off", "internet_off"].contains(reason) }
            return true
        case is AwayWireError:
            return false
        default:
            return true
        }
    }

    // MARK: Future-proof chat from away (DAC2)
    //
    // The owner's final wording, all in this one place. The phone never uses
    // the other q-word anywhere the person can read. The house's own lines are
    // in domovoi/friend_houses/pq_labels.py; these are the phone's.

    /// Pinned, and the current or last connection used DAC2.
    public static let futureProofChat = "Chat from away is future-proof."
    /// Not pinned, and DAC1 was used (no v2 document seen: an older house).
    public static let futureProofNeedsUpdate = "Your house needs a Domovoi update for future-proof chat from away. Chat still works and is still encrypted."
    /// A pinned house no longer speaks DAC2 or refuses it. No override.
    public static let futureProofLost = "Your house used to have future-proof protection and now doesn't. Connect on your home Wi-Fi to check it."

    /// The house is 1.6.0 or later and still signed a v1 away document at the
    /// home check, so its own start-up check for DAC2 failed (it signs v2 only
    /// once that passes). Shown instead of ``futureProofNeedsUpdate`` (not
    /// pinned) and instead of ``futureProofLost`` (pinned, broken by that
    /// document). Owner's wording, em dash included.
    public static let futureProofHouseCheckFailed = "Your house couldn't turn on future-proof chat \u{2014} restarting it usually fixes this"

    /// What the card says while a home check can't choose between the other
    /// future-proof lines because the house's version hasn't arrived yet
    /// (IOS-FIXES-8): neutral, never "lost" or "couldn't turn on".
    public static let checkingHouse = "Checking your house\u{2026}"

    /// The one line the away chat card shows for the DAC2 state, or nil.
    /// `broken` (a signed v1 document from a pinned house, `.dac2Unanswered`,
    /// a changed commitment) wins over everything. "Future-proof" is said
    /// only for a pinned house whose current or last connection used DAC2,
    /// never for a DAC1 one. `lastConnectionDAC2` is nil until a connection
    /// has opened.
    /// `houseCheckFailed`: the home check saw a signed v1 document from a
    /// house that is 1.6.0 or later (``AwayHouseVersion``).
    public static func futureProofLine(pinned: Bool, lastConnectionDAC2: Bool?, broken: Bool,
                                       houseCheckFailed: Bool = false) -> String? {
        if broken { return houseCheckFailed ? futureProofHouseCheckFailed : futureProofLost }
        switch lastConnectionDAC2 {
        case true?: return pinned ? futureProofChat : nil
        case false?: return pinned ? nil : (houseCheckFailed ? futureProofHouseCheckFailed : futureProofNeedsUpdate)
        case nil: return nil
        }
    }

    /// The line for a connection that ended (``AwayClosed``).
    public static func line(for closed: AwayClosed) -> String {
        switch closed {
        // A pinned house that closed before message 2 is a house that can't
        // be reached (a restart or an update looks the same): never the lost
        // line, which is for a verified signed v1 document or a changed
        // commitment at the home check (R8F-IOS-FIXES-6).
        case .dac2Unanswered: return unreachable
        case .bye("away_off"): return awayOff
        case .bye("revoked"): return notSetUpAnyMore
        default: return unreachable
        }
    }

    /// The line for a stream event's error code that is away chat's own.
    public static func line(forStatus status: AwayStatus) -> String? {
        switch status.house {
        case "away_off": return awayOff
        case "internet_off": return internetOff
        default: return status.enrolled ? nil : notSetUpAnyMore
        }
    }
}

/// The house's version, compared numerically on major.minor.patch.
public enum AwayHouseVersion {
    /// The numbers of `1.6.0`, `v1.6.0-rc1` or `1.6.0+build`: a `-` or `+`
    /// suffix is ignored, and a missing patch (or minor) counts as 0. Nil for
    /// nil, empty or anything that isn't numbers.
    public static func parse(_ text: String?) -> [Int]? {
        guard var t = text?.trimmingCharacters(in: .whitespaces), !t.isEmpty else { return nil }
        if t.hasPrefix("v") || t.hasPrefix("V") { t.removeFirst() }
        if let cut = t.firstIndex(where: { $0 == "-" || $0 == "+" }) { t = String(t[..<cut]) }
        let parts = t.split(separator: ".", omittingEmptySubsequences: false)
        guard (1...3).contains(parts.count) else { return nil }
        var numbers: [Int] = []
        for part in parts {
            guard !part.isEmpty, part.allSatisfy({ $0.isASCII && $0.isNumber }), let n = Int(part) else { return nil }
            numbers.append(n)
        }
        while numbers.count < 3 { numbers.append(0) }
        return numbers
    }

    /// 1.6.0 or later. An unknown or unreadable version is false.
    public static func atLeast160(_ text: String?) -> Bool {
        guard let v = parse(text) else { return false }
        return v.lexicographicallyPrecedes([1, 6, 0]) == false
    }
}
