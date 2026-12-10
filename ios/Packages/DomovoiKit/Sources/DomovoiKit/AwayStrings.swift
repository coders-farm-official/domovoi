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

    // MARK: this app's own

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
    /// Shared with Android (B1, core-0077): the house's onion isn't ready for
    /// this phone yet (`starting`, `publishing` or any state but `ready`).
    public static let gettingReady = "Your house is getting ready. This can take a minute or two."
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
        guard let readyBy else { return nil }
        return max(0, Int((readyBy - now).rounded(.up)))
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
    /// not after the house's goodbye with a reason.
    public static func retryable(_ error: any Error) -> Bool {
        switch error {
        case let err as AwayErr:
            return !["too_long", "too_large", "picture_too_large", "unsupported_picture", "forbidden", "ai_off"]
                .contains(err.code)
        case let closed as AwayClosed:
            if case .bye = closed { return false }
            return true
        case is AwayWireError:
            return false
        default:
            return true
        }
    }

    // MARK: DAC2 wording (PLACEHOLDERS)
    //
    // TODO(wording): these are placeholders until the design note
    // (PQ-HYBRID.md) wording arrives (sections 2.1-2.3, 5.3, 5.4, 8, 10, 11).
    // They say only what is true; replace the text, keep the conditions.

    /// PLACEHOLDER. A house pinned as speaking DAC2 now answers like an
    /// older one (a validly signed v1 status, or a DAC2 call it won't answer).
    /// There is no override: the phone never falls back to DAC1 for it.
    public static let houseNeedsUpdate = "[placeholder] Your house needs updating before this phone will chat with it from away."
    /// PLACEHOLDER. The house's signed commitment isn't the one pinned.
    public static let houseKeyChanged = "[placeholder] Your house's security key changed. Set up chat from away again at home."
    /// PLACEHOLDER. The label on the away chat header, shown only while the
    /// open connection really is a DAC2 one; hidden otherwise.
    public static let quantumSafe = "[placeholder] Quantum-safe"
    public static let quantumSafeLabel = "[placeholder] This connection to your house is quantum-safe"

    /// The line for a connection that ended (``AwayClosed``).
    public static func line(for closed: AwayClosed) -> String {
        switch closed {
        case .dac2Unanswered: return houseNeedsUpdate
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
