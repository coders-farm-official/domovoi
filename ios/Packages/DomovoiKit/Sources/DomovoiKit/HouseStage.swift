import Foundation

// ===========================================================================
// The "house stage" (1.6.2): what away chat and calls say about the
// connection, as one picture, a badge (shape and word), a headline, one
// "what's next" line and at most a few buttons.
//
// This mirrors Android's `ui/stage/` (PR #333 with its follow-up #334) state
// for state: the same ids, the same words, the same slow-line thresholds. The
// words are in ``StageStrings``; ``StageWordsTests`` holds the table both apps
// must agree with. Pure: the mapping from the app's real states is
// unit-tested (`ChatStatus.swift`, `CallStatus.swift`), the views only draw.
//
// Rules the mapping keeps: nothing says "connected" unless the house
// answered; no bar, percentage or countdown; "restarting" only after the
// house said goodbye; a button only where pressing it can change something;
// green only with proof (``HeaderReach``).
// ===========================================================================

/// The badge's shape: state is never told by colour alone.
public enum StageBadge: Equatable, Sendable, CaseIterable {
    case spin, check, pause, warn, no, bell, info, stop
}

public enum StageTone: Equatable, Sendable {
    case wait, ok, bad, neutral
}

/// Which picture (``StageMotion``, drawn by the app).
public enum StageScene: Equatable, Sendable, CaseIterable {
    case connecting, gettingReady, ready, waiting, restarting, cantReach, off
    case ringing, asking, callConnecting, inCall, noPath, cantCall, ended
}

public enum StageAction: Equatable, Sendable {
    case whySlow, whatCanIDo, tryNow, dontSend, ok, decline, answer, mute, speaker, hangUp, tryAgain, sendMessage, close
}

extension StageAction: Identifiable {
    public var id: StageAction { self }
}

/// The designed words, all in one place: Android's `connection_status.xml`,
/// word for word (straight apostrophes included).
public enum StageStrings {
    public static let badgeConnecting = "Connecting"
    public static let badgeSettingUp = "Setting up"
    public static let badgeConnected = "Connected"
    public static let badgeWaiting = "Waiting"
    public static let badgeRestarting = "Restarting"
    public static let badgeCantReach = "Can't reach"
    public static let badgeOff = "Off"
    public static let badgeNeedsHome = "Needs home"
    public static let badgeRinging = "Ringing"
    public static let badgeNoCall = "No call"
    public static let badgeNotYet = "Not yet"
    public static let badgeEnded = "Ended"
    public static let badgeNotReady = "Not ready"

    public static let connectingHead = "Connecting to your house"
    public static let connectingNext = "You can start typing. Your message goes as soon as we're through."
    public static let connectingSlow = "Still trying. Some networks take longer."
    public static let gettingReadyHead = "Your house is getting ready"
    public static let gettingReadyNext = "It's opening its private door. Usually a minute or two."
    public static let gettingReadySlow = "This one is taking a while. It can be several minutes the first time. Keep this screen open."
    public static let notReadyHead = "Your house wasn't ready yet"
    public static let notReadyNext = "It was still starting when we last tried. Tap Try now."
    public static let tryFailed = "We tried again just now and still couldn't get through."
    public static let trying = "Trying…"
    public static let noPathNextNoRetry = "Switch between Wi-Fi and mobile data, or send a message."
    public static let callTimeoutNextNoRetry = "You can send a message instead."
    public static let readyHead = "Connected to your house"
    public static let readyNext = "Replies may take a little longer than on your Wi-Fi."
    public static let waitingHead = "Waiting for your house"
    public static let waitingNext = "Your message is on this phone. We keep trying for 5 minutes."
    public static let waitingSlow = "Still waiting. If your house just restarted, this can take a few minutes."
    public static let restartingHead = "Your house is restarting or shutting down"
    public static let restartingNext = "If it's restarting, it's usually back in a few minutes."
    public static let restartingSlow = "Not back yet. If someone switched it off, it stays off until they turn it on."
    public static let cantReachHead = "Can't reach your house"
    public static let cantReachNext = "It may be off, or this phone's connection may be weak. We check again when your network changes."
    public static let notAnsweringHead = "Your house isn't answering"
    public static let notAnsweringNext = "Chat from away may be off. Check at home."
    public static let offHead = "Chat from away is turned off"
    public static let offNext = "Turn it on at home, on your house's dashboard."
    public static let internetOffHead = "Your house isn't allowing this"
    public static let internetOffNext = "Its internet setting doesn't allow chat from away."
    public static let setupAgainHead = "Set this up again at home"
    public static let setupAgainNext = "This phone isn't set up for chat from away any more."
    public static let setupMaybeNext = "Away chat may not be set up for this phone any more. Check it at home: set it up again, or turn it off."

    public static let ringingHead = "%1$s is calling"
    public static let ringingNext = "Answer to talk."
    public static let askingHead = "Ringing %1$s"
    public static let askingNext = "Waiting for someone there, up to about half a minute."
    public static let askingSlow = "No answer yet."
    public static let callConnectingHead = "Connecting your call"
    public static let callConnectingNext = "Finding a direct line home. Up to half a minute."
    public static let callConnectingSlow = "Still looking. Some networks don't allow calls."
    public static let inCallHead = "In a call with %1$s"
    public static let inCallMuted = "You're muted."
    public static let inCallFutureProof = "Future-proof"
    public static let noPathHead = "Couldn't call home from this network"
    public static let noPathNext = "Try again, or switch between Wi-Fi and mobile data."
    public static let callBlockedHead = "This network blocks calls"
    public static let callBlockedNext = "Messages still work."
    public static let callTimeoutHead = "The call took too long to connect"
    public static let callTimeoutNext = "Try again in a moment."
    public static let cantCallHead = "Can't call yet"
    public static let callEndedHead = "Call ended"
    public static let callFailedHead = "The call didn't go through"

    public static let whySlow = "Why is this slow?"
    public static let whySlowBody = "Your phone reaches your house over a private, encrypted route through the internet. That route can take a while to open, especially just after your house restarts."
    public static let whatCanIDo = "What can I do?"
    public static let whatCanIDoBody = "Check this phone has internet. Try Wi-Fi or mobile data. If you can ask someone at home, check the house computer is on."
    public static let tryNow = "Try now"
    public static let dontSend = "Don't send"
    public static let ok = "OK"
    public static let answer = "Answer"
    public static let decline = "Decline"
    public static let hangUp = "Hang up"
    public static let mute = "Mute"
    public static let unmute = "Unmute"
    public static let speaker = "Speaker"
    public static let speakerOff = "Speaker off"
    public static let tryAgain = "Try again"
    public static let sendMessage = "Send a message"
    public static let close = "Close"

    public static let reachHome = "Home reachable"
    public static let reachCant = "Can't reach"
    public static let reachChecking = "Checking"
    public static let reachNotHeard = "Not heard lately"
}

/// The words of ``StageAction`` on its button, given what is on.
public func stageActionTitle(_ action: StageAction, muted: Bool = false, speaker: Bool = false, trying: Bool = false) -> String {
    switch action {
    case .whySlow: return StageStrings.whySlow
    case .whatCanIDo: return StageStrings.whatCanIDo
    case .tryNow: return trying ? StageStrings.trying : StageStrings.tryNow
    case .dontSend: return StageStrings.dontSend
    case .ok: return StageStrings.ok
    case .decline: return StageStrings.decline
    case .answer: return StageStrings.answer
    case .mute: return muted ? StageStrings.unmute : StageStrings.mute
    case .speaker: return speaker ? StageStrings.speakerOff : StageStrings.speaker
    case .hangUp: return StageStrings.hangUp
    case .tryAgain: return StageStrings.tryAgain
    case .sendMessage: return StageStrings.sendMessage
    case .close: return StageStrings.close
    }
}

/// Every designed state. ``wire`` is the id both phone apps use.
public enum Stage: String, Equatable, Sendable, CaseIterable {
    case connecting, gettingReady, notReady, ready, waiting, restarting
    case cantReach, notAnswering, off, internetOff, setupAgain
    case ringing, asking, callConnecting, inCall, noPath, callBlocked, callTimeout, cantCall, callEnded, callFailed

    /// The id Android and the iPhone share (`getting_ready`, `cant_reach`, …).
    public var wire: String {
        switch self {
        case .connecting: return "connecting"
        case .gettingReady: return "getting_ready"
        case .notReady: return "not_ready"
        case .ready: return "ready"
        case .waiting: return "waiting"
        case .restarting: return "restarting"
        case .cantReach: return "cant_reach"
        case .notAnswering: return "not_answering"
        case .off: return "off"
        case .internetOff: return "internet_off"
        case .setupAgain: return "setup_again"
        case .ringing: return "ringing"
        case .asking: return "asking"
        case .callConnecting: return "call_connecting"
        case .inCall: return "in_call"
        case .noPath: return "no_path"
        case .callBlocked: return "call_blocked"
        case .callTimeout: return "call_timeout"
        case .cantCall: return "cant_call"
        case .callEnded: return "call_ended"
        case .callFailed: return "call_failed"
        }
    }

    /// A state of a call (the call screen), as against away chat.
    public var isCall: Bool {
        switch self {
        case .ringing, .asking, .callConnecting, .inCall, .noPath, .callBlocked, .callTimeout, .cantCall, .callEnded, .callFailed:
            return true
        default:
            return false
        }
    }

    public var scene: StageScene {
        switch self {
        case .connecting: return .connecting
        case .gettingReady: return .gettingReady
        // A try that ended: nothing moves and nothing asks anyone to wait.
        case .notReady: return .ended
        case .ready: return .ready
        case .waiting: return .waiting
        case .restarting: return .restarting
        case .cantReach, .notAnswering: return .cantReach
        case .off, .internetOff, .setupAgain: return .off
        case .ringing: return .ringing
        case .asking: return .asking
        case .callConnecting: return .callConnecting
        case .inCall: return .inCall
        case .noPath, .callBlocked, .callTimeout: return .noPath
        case .cantCall, .callFailed: return .cantCall
        case .callEnded: return .ended
        }
    }

    public var badge: StageBadge {
        switch self {
        case .connecting, .gettingReady, .callConnecting: return .spin
        case .ready, .inCall: return .check
        case .notReady, .waiting, .restarting: return .pause
        case .cantReach, .notAnswering, .noPath, .callBlocked, .callTimeout, .callFailed: return .warn
        case .off, .internetOff, .setupAgain: return .no
        case .ringing, .asking: return .bell
        case .cantCall: return .info
        case .callEnded: return .stop
        }
    }

    public var tone: StageTone {
        switch self {
        case .connecting, .gettingReady, .notReady, .waiting, .restarting, .ringing, .asking, .callConnecting: return .wait
        case .ready, .inCall: return .ok
        case .cantReach, .notAnswering, .noPath, .callBlocked, .callTimeout, .callFailed: return .bad
        case .off, .internetOff, .setupAgain, .cantCall, .callEnded: return .neutral
        }
    }

    public var badgeWord: String {
        switch self {
        case .connecting, .callConnecting: return StageStrings.badgeConnecting
        case .gettingReady: return StageStrings.badgeSettingUp
        case .notReady: return StageStrings.badgeNotReady
        case .ready, .inCall: return StageStrings.badgeConnected
        case .waiting: return StageStrings.badgeWaiting
        case .restarting: return StageStrings.badgeRestarting
        case .cantReach, .notAnswering: return StageStrings.badgeCantReach
        case .off, .internetOff: return StageStrings.badgeOff
        case .setupAgain: return StageStrings.badgeNeedsHome
        case .ringing, .asking: return StageStrings.badgeRinging
        case .noPath, .callBlocked, .callTimeout, .callFailed: return StageStrings.badgeNoCall
        case .cantCall: return StageStrings.badgeNotYet
        case .callEnded: return StageStrings.badgeEnded
        }
    }

    /// With `%1$s` where a room's name goes.
    public var headlineTemplate: String {
        switch self {
        case .connecting: return StageStrings.connectingHead
        case .gettingReady: return StageStrings.gettingReadyHead
        case .notReady: return StageStrings.notReadyHead
        case .ready: return StageStrings.readyHead
        case .waiting: return StageStrings.waitingHead
        case .restarting: return StageStrings.restartingHead
        case .cantReach: return StageStrings.cantReachHead
        case .notAnswering: return StageStrings.notAnsweringHead
        case .off: return StageStrings.offHead
        case .internetOff: return StageStrings.internetOffHead
        case .setupAgain: return StageStrings.setupAgainHead
        case .ringing: return StageStrings.ringingHead
        case .asking: return StageStrings.askingHead
        case .callConnecting: return StageStrings.callConnectingHead
        case .inCall: return StageStrings.inCallHead
        case .noPath: return StageStrings.noPathHead
        case .callBlocked: return StageStrings.callBlockedHead
        case .callTimeout: return StageStrings.callTimeoutHead
        case .cantCall: return StageStrings.cantCallHead
        case .callEnded: return StageStrings.callEndedHead
        case .callFailed: return StageStrings.callFailedHead
        }
    }

    public func headline(name: String = "") -> String {
        headlineTemplate.replacingOccurrences(of: "%1$s", with: name)
    }

    /// Empty: no line of its own (the view may carry one).
    public var next: String {
        switch self {
        case .connecting: return StageStrings.connectingNext
        case .gettingReady: return StageStrings.gettingReadyNext
        case .notReady: return StageStrings.notReadyNext
        case .ready: return StageStrings.readyNext
        case .waiting: return StageStrings.waitingNext
        case .restarting: return StageStrings.restartingNext
        case .cantReach: return StageStrings.cantReachNext
        case .notAnswering: return StageStrings.notAnsweringNext
        case .off: return StageStrings.offNext
        case .internetOff: return StageStrings.internetOffNext
        case .setupAgain: return StageStrings.setupAgainNext
        case .ringing: return StageStrings.ringingNext
        case .asking: return StageStrings.askingNext
        case .callConnecting: return StageStrings.callConnectingNext
        case .noPath: return StageStrings.noPathNext
        case .callBlocked: return StageStrings.callBlockedNext
        case .callTimeout: return StageStrings.callTimeoutNext
        case .inCall, .cantCall, .callEnded, .callFailed: return ""
        }
    }

    /// The line that replaces ``next`` once ``slowAfterMs`` has passed. Empty:
    /// this state has no slow line.
    public var slow: String {
        switch self {
        case .connecting: return StageStrings.connectingSlow
        case .gettingReady: return StageStrings.gettingReadySlow
        case .waiting: return StageStrings.waitingSlow
        case .restarting: return StageStrings.restartingSlow
        case .asking: return StageStrings.askingSlow
        case .callConnecting: return StageStrings.callConnectingSlow
        default: return ""
        }
    }

    public var slowAfterMs: Int64 {
        switch self {
        case .connecting: return 20_000
        case .gettingReady: return 120_000
        case .waiting: return 90_000
        case .restarting: return 240_000
        case .asking: return 20_000
        case .callConnecting: return 10_000
        default: return 0
        }
    }

    public var actions: [StageAction] {
        switch self {
        case .connecting, .gettingReady: return [.whySlow]
        case .notReady: return [.tryNow, .whySlow]
        case .waiting: return [.dontSend, .whySlow]
        case .restarting: return [.dontSend]
        case .cantReach: return [.tryNow, .whatCanIDo]
        case .notAnswering: return [.tryNow]
        case .off, .internetOff, .setupAgain: return [.ok]
        case .ringing: return [.decline, .answer]
        case .asking, .callConnecting, .inCall: return [.mute, .speaker, .hangUp]
        case .noPath, .callTimeout: return [.tryAgain, .sendMessage, .close]
        case .callBlocked: return [.sendMessage, .close]
        case .cantCall, .callEnded, .callFailed: return [.close]
        case .ready: return []
        }
    }
}

/// A state as shown: ``name`` fills the headline (a room's name), ``text`` is
/// a sentence from the house or the app shown as the "what's next" line, and
/// ``lines`` further fixed lines (in a call: muted, future-proof).
/// ``retried``: how many "Try now" taps have just failed here. ``noRetry``: a
/// failed call with no "Try again" button, so the words don't offer one.
public struct StageView: Equatable, Sendable {
    public var stage: Stage
    public var name: String
    public var text: String?
    public var lines: [String]
    public var slow: Bool
    public var retried: Int
    public var noRetry: Bool

    public init(_ stage: Stage, name: String = "", text: String? = nil, lines: [String] = [],
                slow: Bool = false, retried: Int = 0, noRetry: Bool = false) {
        self.stage = stage
        self.name = name
        self.text = text
        self.lines = lines
        self.slow = slow
        self.retried = retried
        self.noRetry = noRetry
    }

    public var headline: String { stage.headline(name: name) }

    /// The "what's next" lines: the slow one in place of the first once it is
    /// time.
    public var nextLines: [String] {
        let first: [String]
        if let text {
            first = [text]
        } else if !lines.isEmpty {
            first = lines
        } else if noRetry && stage == .noPath {
            first = [StageStrings.noPathNextNoRetry]
        } else if noRetry && stage == .callTimeout {
            first = [StageStrings.callTimeoutNextNoRetry]
        } else if slow && !stage.slow.isEmpty {
            first = [stage.slow]
        } else if !stage.next.isEmpty {
            first = [stage.next]
        } else {
            first = []
        }
        return retried > 0 ? first + [StageStrings.tryFailed] : first
    }

    /// The buttons: a chat state that has turned slow also offers "Why is this slow?".
    public var actions: [StageAction] {
        if slow && !stage.isCall && !stage.slow.isEmpty && !stage.actions.contains(.whySlow) {
            return stage.actions + [.whySlow]
        }
        return stage.actions
    }

    /// "{badge}. {headline}. {next}", for a screen reader.
    public var spoken: String {
        stageSpoken(badge: stage.badgeWord, headline: headline, next: stageSpoken(badge: "", headline: "", next: nextLines.joined(separator: " ")))
    }
}

/// "{badge}. {headline}. {next}", for a screen reader: blank parts left out,
/// each ended with a stop.
public func stageSpoken(badge: String, headline: String, next: String) -> String {
    [badge, headline, next].filter { !$0.trimmingCharacters(in: .whitespaces).isEmpty }
        .map { part -> String in
            guard let last = part.last else { return part }
            return ".!?…".contains(last) ? part : part + "."
        }
        .joined(separator: " ")
}

/// When the slow line takes over: ``Stage/slowAfterMs`` after the state began,
/// or sooner when the house's own countdown (`readyAt`, getting ready only)
/// has run out. Nil: this state has no slow line. All in milliseconds.
public func stageSlowAt(_ stage: Stage, enteredAt: Int64, readyAt: Int64?) -> Int64? {
    if stage.slow.isEmpty { return nil }
    let at = enteredAt + stage.slowAfterMs
    if stage == .gettingReady, let readyAt { return min(at, max(readyAt, enteredAt)) }
    return at
}

/// A change back to the same state within `quietMs` is not announced again.
public struct StageAnnounceMemory: Sendable {
    public let quietMs: Int64
    private var said: [String: Int64] = [:]

    public init(quietMs: Int64 = 30_000) { self.quietMs = quietMs }

    public mutating func shouldAnnounce(_ key: String, now: Int64) -> Bool {
        let last = said[key]
        said[key] = now
        guard let last else { return true }
        return now - last >= quietMs || now < last
    }
}

/// A state must have lasted this long before a screen reader is told of it.
public let stageAnnounceAfterMs: Int64 = 1_000
