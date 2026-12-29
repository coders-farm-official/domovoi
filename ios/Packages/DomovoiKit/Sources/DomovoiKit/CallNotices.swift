import Foundation

// ===========================================================================
// What a call that did not work says, and what to try (1.6.0, calls honesty).
//
// One pure mapping from a failure's reason to plain words, a line on what to
// try, and the one action offered. The views only draw it. The rules:
//
// * **"Call ended." is for a real hang-up** (the far end's `ended`, or this
//   person's own hang-up). A link that timed out, a blocked network, a room
//   that isn't there or a connection that dropped each say so.
// * **"No address" is for the house's own refusal only** (`no_direct_path`
//   as an `ERR`, shown as the house wrote it by ``AwayCallStrings/line(_:)``).
//   The phone's own link failing never says it: the address was offered, and
//   what failed was the way through.
// * **No relay is ever suggested.** There is none. The honest fallback where
//   a message path exists is "Send a message".
//
// The words are Android's where Android has them
// (`AwayCallWire.kt` `AwayCallText`: `linkFailed`, `ended`, `NO_WAY_THROUGH`,
// `COULDNT_CONNECT`), split here into the sentence and what to try.
// ===========================================================================

/// The one action a failed call offers.
public enum CallNoticeAction: Equatable, Sendable {
    /// Leave the call screen and open the message path (away chat).
    case sendMessage

    public var title: String {
        switch self {
        case .sendMessage: return CallNotices.sendMessage
        }
    }
}

/// A call's last words: what happened, what to try, and the action offered.
public struct CallNotice: Equatable, Sendable {
    /// What happened, in one sentence. This is what the call's `ended` phase
    /// carries.
    public let words: String
    /// What to try, or nil where nothing helps (a hang-up).
    public let tryLine: String?
    public let action: CallNoticeAction?
    /// The failure's reason code (`timeout`, `udp_blocked`, `no_direct_path`,
    /// `ended` for a real hang-up, …), which the house stage maps by. Nil for
    /// a sentence of the house's or the app's own.
    public let reason: String?

    public init(words: String, tryLine: String? = nil, action: CallNoticeAction? = nil, reason: String? = nil) {
        self.words = words
        self.tryLine = tryLine
        self.action = action
        self.reason = reason
    }

    /// The words and the try line as one string, for a screen reader.
    public var spoken: String {
        guard let tryLine else { return words }
        return "\(words) \(tryLine)"
    }
}

public enum CallNotices {

    public static let sendMessage = "Send a message"

    public static let hungUp = "Call ended."
    public static let couldntConnect = "The call couldn't connect."
    public static let blockedNetwork = "This network blocks the call's direct connection."
    public static let noWayThrough = "Couldn't reach home from this network."
    public static let timedOut = "The call couldn't connect in time."
    public static let noAnswer = "Nobody answered."
    public static let declined = "The room said no."
    public static let linkLost = "The connection to your house was lost."
    public static let damaged = "The call's connection was damaged, so it ended."
    public static let beforeConnected = "The call was ended before it connected."
    public static let roomBusy = "That room is already in a call."
    public static let roomOffline = "That room isn't connected right now."
    public static let stopped = "The call stopped unexpectedly."
    /// A mute ended the call (`target_muted`, `domovoi/mic_state.py`).
    public static let mutedEnded = DropInStrings.mutedEnded

    static let tryAnotherNetwork = "This network may block direct calls. Try Wi-Fi or another network."
    static let tryAgain = "Try again."
    static let tryAgainOrWifi = "Try again, or try Wi-Fi."
    static let tryAgainOrOther = "Try again, or try from another network."
    static let tryLater = "Try again in a minute."

    /// A call's reason, as the phone's own link (`call.result`'s reasons) or
    /// the house's `ended` event words it, in plain words with what to try.
    ///
    /// `messagePath` is whether a message can be sent instead (away chat set
    /// up): the action is offered only then, and only where it helps, which
    /// is wherever the room could not be talked to.
    public static func forReason(_ reason: String, messagePath: Bool) -> CallNotice {
        var n = notice(reason, messagePath: messagePath)
        n = CallNotice(words: n.words, tryLine: n.tryLine, action: n.action, reason: reason)
        return n
    }

    private static func notice(_ reason: String, messagePath: Bool) -> CallNotice {
        let message: CallNoticeAction? = messagePath ? .sendMessage : nil
        switch reason {
        case "ended":
            return CallNotice(words: hungUp)
        case "udp_blocked":
            return CallNotice(words: blockedNetwork, tryLine: "Try Wi-Fi or another network.", action: message)
        case "no_direct_path":
            return CallNotice(words: noWayThrough, tryLine: tryAgainOrWifi, action: message)
        case "timeout":
            return CallNotice(words: timedOut, tryLine: tryAgainOrOther, action: message)
        case "failed":
            // The link could not be made at all (the network's STUN or UDP,
            // or this phone's own socket): the likeliest cause is the network.
            return CallNotice(words: couldntConnect, tryLine: tryAnotherNetwork, action: message)
        case "link_lost":
            return CallNotice(words: linkLost, tryLine: tryAgain, action: message)
        case "damaged":
            return CallNotice(words: damaged, tryLine: tryAgain, action: message)
        case "cancelled":
            return CallNotice(words: beforeConnected)
        case "declined":
            return CallNotice(words: declined, action: message)
        case "no_answer":
            return CallNotice(words: noAnswer, action: message)
        case "target_busy", "room_busy":
            return CallNotice(words: roomBusy, tryLine: tryLater, action: message)
        case "room_offline":
            return CallNotice(words: roomOffline, action: message)
        case DropInStrings.muted:
            return CallNotice(words: mutedEnded)
        default:
            // A reason from the house this build knows words for.
            if let said = AwayCallStrings.reasons[reason] { return CallNotice(words: said) }
            return CallNotice(words: stopped, tryLine: tryAgain, action: message)
        }
    }

    /// An `AwayClosed` link: the house can't be reached over the away link.
    /// The room's end with no reason before it was in the call: it never
    /// connected, so not "Call ended." (#334).
    public static func houseEndedBeforeLive() -> CallNotice {
        CallNotice(words: couldntConnect, reason: "couldnt_connect")
    }

    public static func linkClosed(messagePath: Bool) -> CallNotice {
        forReason("link_lost", messagePath: messagePath)
    }

    /// The room's own words for a drop-in's `dropin_end` (`phone_dropin.py`
    /// sends `declined`, `no_answer`, `caller_cancelled`, `calls_off`).
    /// Lower-case, as the drop-in sheet writes everything.
    public static func dropInEnded(_ reason: String) -> String {
        switch reason {
        case "ended": return DropInStrings.callEnded
        case "declined": return "declined"
        case "no_answer": return "nobody answered"
        case "caller_cancelled": return "the caller hung up before an answer"
        case "calls_off": return "calls were switched off"
        case DropInStrings.muted: return DropInStrings.mutedEnded
        // `DropInStrings.connectionLost` ("connection lost") was retired on
        // main for Android's cut-off sentence; the room's own lower-case
        // `closed` keeps its words here.
        case "closed": return "connection lost"
        case "failed": return "the call dropped"
        default: return "the call stopped unexpectedly"
        }
    }
}

/// Why calling a room from away is not on offer, or nil when it is.
///
/// Where the house can't take a call the buttons stay and a tap says why
/// (``AwayCallRoomsCard``). Only a phone with no internet hides them
/// (``AwayCallsModel/callsNeedInternet``). Words follow ``CallNotices``:
/// plain, and no relay.
public enum AwayCallUnavailable: Equatable, Sendable {
    /// This build has no call audio.
    case notInThisBuild
    /// This phone is a room now.
    case roomMode
    /// Away calling needs away chat set up, and it isn't.
    case notSetUp
    /// The house's signed status doesn't say it carries calls from away
    /// (switched off there, or this phone hasn't heard yet).
    case houseDoesntTakeCalls
    /// Nothing holds the away link up: "Ring this phone when I'm away" is off
    /// and away chat is closed.
    case linkOff
    /// The link is up and the house hasn't answered the listen yet.
    case connecting
    /// The house answered, and it can't carry calls from away right now.
    case houseCantCarry

    public var words: String {
        switch self {
        case .notInThisBuild: return "Calls from away aren't available in this version of the app."
        case .roomMode: return "This phone is a room now, so it doesn't make calls."
        case .notSetUp: return "Set up away chat at home first, then you can call rooms from here."
        case .houseDoesntTakeCalls:
            return "Calls from away aren't on at your house, or this phone hasn't heard yet. Open the app at home once."
        case .linkOff:
            return "The private link to your house is off. Open away chat, or turn on “Ring this phone when I'm away”, to call."
        case .connecting: return "Connecting to your house…"
        case .houseCantCarry: return "Your house can't carry calls from away right now."
        }
    }

    /// The first thing that stops calling, in the order a person would fix
    /// them. Nil is "calling is on offer".
    public static func evaluate(
        carriesAudio: Bool, roomMode: Bool, away: Bool, active: Bool,
        statusCalls: Int, ringWhenAway: Bool, hasLink: Bool, listenAudio: Bool?
    ) -> AwayCallUnavailable? {
        if !carriesAudio { return .notInThisBuild }
        if roomMode { return .roomMode }
        if !away { return .notSetUp }
        if statusCalls != 1 { return .houseDoesntTakeCalls }
        if !hasLink { return ringWhenAway ? .connecting : .linkOff }
        switch listenAudio {
        case .some(true): return active ? nil : .connecting
        case .some(false): return .houseCantCarry
        case .none: return .connecting
        }
    }
}
