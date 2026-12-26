import Foundation
import Observation

// ===========================================================================
// Away chat's real states to the designed ones (1.6.2), as Android's
// `ChatStatus.kt` (#333 with #334). First match wins:
// 1. a "turned off" / "internet" / "set up again" note, live or saved;
// 2. a message waiting for the house: restarting (the house said goodbye
//    first) or waiting;
// 3. connecting, unless the newest reply is already on screen;
// 4. failed: can't reach, not answering, or not ready when last tried;
// 5. connected, or nothing: no stage.
// ===========================================================================

/// The away link as the stage sees it (Android's `AwayLink`).
public enum StageLink: Equatable, Sendable {
    case idle
    /// `starting`: the house said it is getting ready.
    case connecting(starting: Bool)
    case connected
    case failed(String)

    /// From the controller's header phase.
    public init(_ phase: AwayChatController.Phase) {
        switch phase {
        case .off: self = .idle
        case .connecting: self = .connecting(starting: false)
        case .gettingReady: self = .connecting(starting: true)
        case .ready: self = .connected
        case .failed(let line): self = .failed(line)
        }
    }
}

/// `waiting`: messages the outbox is still trying to send. `goodbye`: the
/// house said `shutting_down` and nothing has connected since. `answered`:
/// the newest message is a reply with text. `line`: a chat-wide problem of
/// the conversation's own, and `failedUnderMessage`: the newest message
/// already says what went wrong. `note`: the saved note (a goodbye's or the
/// house's last word), kept while the link is down.
public struct ChatStatusInput: Equatable, Sendable {
    public var link: StageLink
    public var note: String?
    public var waiting: Int
    public var goodbye: Bool
    public var answered: Bool
    public var line: String?
    public var failedUnderMessage: Bool

    public init(link: StageLink, note: String? = nil, waiting: Int = 0, goodbye: Bool = false,
                answered: Bool = false, line: String? = nil, failedUnderMessage: Bool = false) {
        self.link = link
        self.note = note
        self.waiting = waiting
        self.goodbye = goodbye
        self.answered = answered
        self.line = line
        self.failedUnderMessage = failedUnderMessage
    }
}

/// `view`: the designed state, or nil. `line`: a sentence with no designed
/// state, shown as plain text. `connected`: the link is up and nothing is in
/// the way.
public struct ChatStatus: Equatable, Sendable {
    public var view: StageView?
    public var line: String?
    public var connected: Bool

    public init(view: StageView?, line: String? = nil, connected: Bool = false) {
        self.view = view
        self.line = line
        self.connected = connected
    }
}

public enum ChatStatusMap {

    /// The house's "getting ready" line, with or without its countdown.
    static func isStarting(_ line: String?) -> Bool {
        guard let line else { return false }
        return line == AwayStrings.gettingReady || line == AwayStrings.gettingReadyAlmost
            || line.hasPrefix("Your house is getting ready. About ")
    }

    static func terminalView(_ line: String?) -> StageView? {
        guard let line else { return nil }
        switch line {
        case AwayStrings.awayOff: return StageView(.off)
        case AwayStrings.internetOff: return StageView(.internetOff)
        case AwayStrings.notSetUpAnyMore, AwayStrings.setUpAgainAtHome: return StageView(.setupAgain)
        case AwayStrings.mayNotBeSetUp: return StageView(.setupAgain, lines: [StageStrings.setupMaybeNext])
        default: return nil
        }
    }

    static func failureView(_ line: String?) -> StageView? {
        guard let line else { return nil }
        if line == AwayStrings.unreachable { return StageView(.cantReach) }
        if line == AwayStrings.houseNotAnswering { return StageView(.notAnswering) }
        if isStarting(line) { return StageView(.notReady) }
        return nil
    }

    public static func status(_ i: ChatStatusInput) -> ChatStatus {
        var failed: String?
        if case .failed(let line) = i.link { failed = line }
        if let v = terminalView(failed) ?? terminalView(i.note) { return ChatStatus(view: v) }
        // A retried message whose reply is streaming is not waiting for the house.
        if i.waiting > 0 && i.link != .connected {
            return ChatStatus(view: StageView(i.goodbye ? .restarting : .waiting))
        }
        switch i.link {
        case .connecting(let starting):
            if i.answered { return ChatStatus(view: nil, line: i.line) }
            return ChatStatus(view: StageView(starting ? .gettingReady : .connecting))
        case .failed(let line):
            if let v = failureView(line) { return ChatStatus(view: v) }
            return ChatStatus(view: nil, line: line)
        case .connected:
            return ChatStatus(view: nil, line: i.line, connected: i.line == nil)
        case .idle:
            let sentence = i.note ?? (i.failedUnderMessage ? nil : i.line)
            if let v = failureView(sentence) { return ChatStatus(view: v) }
            return ChatStatus(view: nil, line: sentence ?? i.line)
        }
    }

    /// The newest message is a reply with words: the house has answered.
    public static func isAnswered(lastRole: String?, content: String, pending: Bool) -> Bool {
        lastRole == "assistant" && !pending && !content.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    /// The outbox's count as the stage may say it: "your message is on this
    /// phone" only while one hasn't been stored by the house.
    public static func waitingCount(_ waiting: Int, unstored: Bool) -> Int { unstored ? waiting : 0 }
}

/// "Connected to your house" plays once, and only after a wait of
/// `minWaitMs` or more.
public struct ReadyTracker: Sendable {
    public static let showMs: Int64 = 2_000
    /// A plain "connecting" shows only after this long, so quick ones don't flash.
    public static let appearMs: Int64 = 1_000

    private let minWaitMs: Int64
    private var since: Int64?

    public init(minWaitMs: Int64 = 3_000) { self.minWaitMs = minWaitMs }

    /// True: this change is the one to celebrate.
    public mutating func update(_ status: ChatStatus, now: Int64) -> Bool {
        if status.view != nil {
            if since == nil { since = now }
            return false
        }
        let from = since
        since = nil
        if status.connected, let from { return now - from >= minWaitMs }
        return false
    }
}

/// What the stage shows now, over time: a plain "connecting" only after a
/// second, each state's slow line in time, and "Connected to your house" once
/// after a real wait, for 2 s. Pure: the view feeds it the status and the
/// time; ``deadlines(now:)`` says when to look again, so nothing polls.
public struct ChatStageClock: Sendable {
    private var tracker = ReadyTracker()
    private var stage: Stage?
    private var enteredAt: Int64 = 0
    private var readyUntil: Int64?
    private var connectedSeen = false

    public init() {}

    /// Tell it the status as it is now (each time it may have changed).
    public mutating func update(_ status: ChatStatus, now: Int64) {
        let new = status.view?.stage
        if new != stage {
            stage = new
            enteredAt = now
        }
        if tracker.update(status, now: now) { readyUntil = now + ReadyTracker.showMs }
        if !status.connected { readyUntil = nil }
    }

    /// The stage on screen at `now`, or nil. `readyAt`: the house's own
    /// countdown end (ms), getting ready only.
    public func view(_ status: ChatStatus, readyAt: Int64? = nil, now: Int64) -> StageView? {
        if var v = status.view {
            if v.stage == .connecting && now - enteredAt < ReadyTracker.appearMs { return nil }
            if let at = stageSlowAt(v.stage, enteredAt: enteredAt, readyAt: readyAt), now >= at { v.slow = true }
            return v
        }
        if status.connected, let until = readyUntil, now < until { return StageView(.ready) }
        return nil
    }

    /// The times after `now` when what ``view(_:readyAt:now:)`` shows changes
    /// by itself: the appearance, the slow line, the end of "connected".
    public func deadlines(_ status: ChatStatus, readyAt: Int64? = nil, now: Int64) -> [Int64] {
        var out: [Int64] = []
        if let v = status.view {
            if v.stage == .connecting { out.append(enteredAt + ReadyTracker.appearMs) }
            if let at = stageSlowAt(v.stage, enteredAt: enteredAt, readyAt: readyAt) { out.append(at) }
        } else if status.connected, let until = readyUntil {
            out.append(until)
        }
        return out.filter { $0 > now }.sorted()
    }
}


/// The chat stage's time and "Try now" state, kept once for the whole away
/// chat (the controller holds it), so the list and a conversation share one
/// clock: a slow line doesn't start over when the person opens a chat (1.6.2;
/// an iPhone fix Android can follow).
///
/// The house's countdown is turned into an end time ONCE per state and kept
/// (it is the number of seconds left, which changes every second): the
/// deadlines and the view stay steady while it runs.
///
/// "Try now": the result of a try the person pressed is always shown and said,
/// even if the state moved while it ran. A failure adds "We tried again just
/// now and still couldn't get through." to the state it ended in; that line
/// goes at the next change of state or after ``triedLineMs``, whichever is
/// first. A press with nothing to try (no link) says nothing: no try happened.
@MainActor @Observable
public final class ChatStageState {
    /// How long "We tried again just now…" stays.
    public static let triedLineMs: Int64 = 10_000
    /// A new countdown reading moves a kept end time only past this much.
    static let countdownSlackMs: Int64 = 2_500

    private var clock = ChatStageClock()
    /// The house's countdown end (ms), kept steady.
    public private(set) var readyAt: Int64?
    /// A try the person pressed is running.
    public private(set) var trying = false
    /// How many tries have failed (never goes back, so each is announced).
    public private(set) var failedCount = 0
    private var failedAt: Int64?
    private var failedStage: Stage?
    private var lastStage: Stage?

    public init() {}

    /// Tell it the status as it is now, and the countdown the house gave
    /// (seconds from now), each time either may have changed.
    public func update(_ status: ChatStatus, secondsLeft: Int? = nil, now: Int64) {
        let stage = status.view?.stage
        if stage != lastStage { readyAt = nil; lastStage = stage }
        if let secondsLeft {
            let candidate = now + Int64(secondsLeft) * 1000
            if let kept = readyAt, abs(kept - candidate) <= Self.countdownSlackMs {
                // The same countdown, a second older: keep the end time.
            } else {
                readyAt = candidate
            }
        } else {
            readyAt = nil
        }
        clock.update(status, now: now)
        if failedStage != nil, failedStage != stage { failedAt = nil; failedStage = nil }
    }

    /// The stage on screen at `now`, with the "tried again" line while it is due.
    public func view(_ status: ChatStatus, now: Int64) -> StageView? {
        guard var v = clock.view(status, readyAt: readyAt, now: now) else { return nil }
        if !trying, let at = failedAt, failedStage == v.stage, now >= at, now - at < Self.triedLineMs {
            v.retried = failedCount
        }
        return v
    }

    /// The moments the screen changes by itself (see ``ChatStageClock``), and
    /// the end of the "tried again" line.
    public func deadlines(_ status: ChatStatus, now: Int64) -> [Int64] {
        var out = clock.deadlines(status, readyAt: readyAt, now: now)
        if let at = failedAt, failedStage == status.view?.stage, at + Self.triedLineMs > now { out.append(at + Self.triedLineMs) }
        return out.sorted()
    }

    /// A press of Try now begins. False: one is already running.
    public func beginTry() -> Bool {
        guard !trying else { return false }
        trying = true
        return true
    }

    /// The try ended. A failure belongs to the state the screen is in NOW (the
    /// last one ``update(_:secondsLeft:now:)`` was told), not the one it
    /// started in.
    public func endTry(_ result: AwayTryResult, now: Int64) {
        trying = false
        guard result == .notReached, let stage = lastStage else {
            if result == .reached { failedAt = nil; failedStage = nil }
            return
        }
        failedCount += 1
        failedAt = now
        failedStage = stage
    }
}
