import Foundation

// ===========================================================================
// A call from away's real states to the designed ones (1.6.2), as Android's
// `CallStatus.kt`. The phone's own link failing and the house's refusal both
// say "no direct path"; the stage words are the same for both. The reason
// code rides on ``CallNotice/reason`` (Android matches sentences).
// ===========================================================================

public enum CallStatusMap {

    /// The stage for `call`, or nil when there is none. `muted`: the call is
    /// muted now.
    public static func status(_ call: AwayCall, muted: Bool) -> StageView? {
        switch call.phase {
        case .ringing:
            return StageView(.ringing, name: call.label)
        case .starting, .connecting:
            // An incoming call just answered, or one being set up.
            return StageView(.callConnecting, name: call.label)
        case .roomRinging:
            return StageView(.asking, name: call.label)
        case .live:
            var lines: [String] = []
            if muted { lines.append(StageStrings.inCallMuted) }
            if call.futureProofLabel != nil { lines.append(StageStrings.inCallFutureProof) }
            return StageView(.inCall, name: call.label, lines: lines)
        case .ended(let sentence):
            return ended(sentence, notice: call.endNotice, connected: call.wasLive)
        }
    }

    /// `connected`: an ended call had been up with the room.
    public static func ended(_ line: String, notice: CallNotice?, connected: Bool) -> StageView {
        let hungUp = line == CallNotices.hungUp || line == CallsStrings.ended || notice?.reason == "ended"
        // A call that was up simply ended; what the house said goes underneath.
        if connected || hungUp {
            return StageView(.callEnded, text: hungUp ? nil : line)
        }
        switch notice?.reason {
        case "no_direct_path": return StageView(.noPath)
        case "udp_blocked": return StageView(.callBlocked)
        case "timeout": return StageView(.callTimeout)
        default: return StageView(.callFailed, text: line)
        }
    }

    /// The header's Call button can't call: the one reason.
    public static func cantCall(_ why: String) -> StageView { StageView(.cantCall, text: why) }
}

/// Why the Call button can't call, one sentence per reason (Android's
/// `CallWhy`, `CallsLogic.kt`). The button is there when calls are on at
/// the house and this phone has internet; a tap says one of these.
public enum CallWhy {
    public static let phoneCant = "This phone can't make calls from away."
    public static let setUpAtHome = "Open Domovoi at home once, with chat from away turned on, so this phone can call."
    public static let checking = "Still reaching your house. Try again in a moment."
    public static let unreachable = "Can't reach your house right now."
    public static let noAudio = "Your house can't carry calls right now. Check that fast transfer is turned on at home."
    public static let learnRooms = "Open Domovoi at home once so it can learn your rooms."
    public static let noRooms = "No room at your house can take a call. A room needs a microphone that cancels echo."
    public static let busy = "This phone is already in a call."
    public static let offAtHome = "Calls were off at your house when this phone was last home."
    // This phone's own (Android has no twin): a room-mode phone, and a link
    // nothing is holding up.
    public static let roomMode = "This phone is a room now, so it doesn't make calls."
    public static let linkOff = "The private link to your house is off. Open away chat, or turn on “Ring this phone when I'm away”, to call."
}

/// What this phone knows about reaching its house from away.
public enum AwayReach: Equatable, Sendable {
    case unknown, checking, reachable, unreachable

    /// From the chat link's header phase. `listenAnswered`: the house
    /// answered the calls listen. `expectsListen`: calls are on at the house,
    /// so a listen is coming; without it a ready link has nothing more to wait
    /// for (and is not "checking" forever).
    public init(_ phase: AwayChatController.Phase, listenAnswered: Bool, expectsListen: Bool = true) {
        switch phase {
        case .off: self = listenAnswered ? .reachable : .unknown
        case .connecting, .gettingReady: self = .checking
        case .ready: self = listenAnswered ? .reachable : (expectsListen ? .checking : .unknown)
        case .failed(let line):
            self = (line == AwayStrings.unreachable || line == AwayStrings.houseNotAnswering) ? .unreachable : .unknown
        }
    }
}

/// Why the Call button can't call right now, or nil when a room can be picked
/// (Android's `callBlocker`).
///
/// The order is Android's (`callBlocker`): this phone can't, isn't set up,
/// busy, the house takes no calls, reach (can't / still reaching), the house
/// can't carry the audio, rooms never learned, no room can take a call.
/// iPhone-only facts sit where they belong: a room-mode phone right after
/// "can't", and a link nothing holds up (`linkOff`) before reach. Android's
/// house-refusal sentence is `houseDoesntTakeCalls` here (the signed status's
/// `calls`), said as ``CallWhy/offAtHome``; `refused` is the house's own
/// sentence for an ERR to the listen. `rooms`: nil when never learned,
/// else how many can take a call.
public func callBlocker(unavailable: AwayCallUnavailable?, reach: AwayReach, busy: Bool,
                        refused: String? = nil, rooms: Int?) -> String? {
    switch unavailable {
    case .notInThisBuild: return CallWhy.phoneCant
    case .roomMode: return CallWhy.roomMode
    case .notSetUp: return CallWhy.setUpAtHome
    default: break
    }
    if busy { return CallWhy.busy }
    // The house's own sentence for refusing the listen (Android's
    // `house.refused`): it answered, so it is reachable, and it says why.
    if let refused { return refused }
    if unavailable == .houseDoesntTakeCalls { return CallWhy.offAtHome }
    if unavailable == .linkOff { return CallWhy.linkOff }
    if reach == .unreachable { return CallWhy.unreachable }
    // Still reaching the house whenever it isn't known to be reachable, and
    // while the listen is unanswered or the app isn't active.
    if reach != .reachable || unavailable == .connecting { return CallWhy.checking }
    if unavailable == .houseCantCarry { return CallWhy.noAudio }
    guard let rooms else { return CallWhy.learnRooms }
    if rooms == 0 { return CallWhy.noRooms }
    return nil
}

// MARK: - the header's mark

/// Two ping intervals and a 15 s grace: one lost PONG over Tor doesn't take
/// the tick away, and a very late one doesn't flicker it neutral. A house or
/// network that has gone loses it within 105 s. (Android #334 uses 90 s; this
/// is a deliberate iPhone difference, reported to Core.)
public let houseProofMs: Int64 = 2 * 45_000 + 15_000

public func proofFresh(heardAt: Int64?, now: Int64) -> Bool {
    guard let heardAt else { return false }
    let age = now - heardAt
    return age >= 0 && age < houseProofMs
}

/// What the header may claim about the house. "Home reachable" needs proof: a
/// frame received from the house no longer ago than ``houseProofMs``.
public enum HeaderReach: Equatable, Sendable {
    case reachable, notHeard, unreachable, checking

    public var badge: StageBadge {
        switch self {
        case .reachable: return .check
        case .notHeard: return .info
        case .unreachable: return .warn
        case .checking: return .spin
        }
    }

    public var tone: StageTone {
        switch self {
        case .reachable: return .ok
        case .notHeard: return .neutral
        case .unreachable: return .bad
        case .checking: return .wait
        }
    }

    public var words: String {
        switch self {
        case .reachable: return StageStrings.reachHome
        case .notHeard: return StageStrings.reachNotHeard
        case .unreachable: return StageStrings.reachCant
        case .checking: return StageStrings.reachChecking
        }
    }

    /// `reach`: the calls listen's word; `link`: away chat's. A failure drops
    /// the proof, so a fresh one is newer than any failure. Nil: nothing is
    /// being looked for, so nothing is claimed.
    public static func of(reach: AwayReach, link: StageLink, fresh: Bool) -> HeaderReach? {
        var line: String?
        if case .failed(let l) = link { line = l }
        if fresh { return .reachable }
        if line == AwayStrings.unreachable || line == AwayStrings.houseNotAnswering { return .unreachable }
        switch reach {
        case .unreachable: return .unreachable
        case .checking: return .checking
        case .reachable: return .notHeard
        // Nothing to wait for (calls off at the house, or chat only): a link
        // that is up and not heard from lately is said neutrally, never a
        // spinner. (An iPhone difference from Android, which has no such case.)
        case .unknown: return link == .connected ? .notHeard : nil
        }
    }
}
