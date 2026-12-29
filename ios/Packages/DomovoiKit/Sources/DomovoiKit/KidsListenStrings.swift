import Foundation

/// Every sentence the kids' room listen-in draws (1.6.0, docs/API_REFERENCE.md
/// §3.13c). The refusal words are the contract's own column, "What the app
/// says"; the rest is plain wording for the listening screen, the banner, the
/// list and the log.
public enum KidsListenStrings {

    // MARK: - the list

    /// The section, and each room's button.
    public static let listenIn = "Listen in"

    /// Under the section's heading.
    public static let listIntro =
        "Hear a kids' room from this phone, and talk back. Only its parents and admins can, on the home Wi-Fi."

    /// A room the phone may not listen to yet (`code: parent_device_unconfirmed`).
    public static let notAllowedYet = refusal("parent_device_unconfirmed")

    /// The list couldn't be read.
    public static let listFailed = "Couldn't read the kids' rooms. Try again in a moment."

    // MARK: - the phone's own check

    /// Face ID's or the passcode's prompt, before every start.
    public static func confirmReason(_ room: String) -> String {
        "Confirm it's you to listen in to \(room)."
    }

    /// The check was cancelled or failed: nothing started.
    public static let notConfirmed = "Listening didn't start: the phone's unlock wasn't confirmed."

    /// The phone has no passcode, so nobody can be asked.
    public static let noPasscode =
        "Set a passcode on this phone to listen in. Listening asks for Face ID or the passcode every time."

    // MARK: - the listening screen

    public static func listeningTo(_ room: String) -> String { "Listening to \(room)" }

    public static let connecting = "connecting…"

    /// Time left, `m:ss`.
    public static func timeLeft(_ seconds: Int) -> String {
        let s = max(0, seconds)
        return "\(s / 60):" + String(format: "%02d", s % 60) + " left"
    }

    public static let end = "End"
    public static let renew = "Renew"
    public static let renewing = "Renewing…"

    /// `listen_expiring`: one minute left.
    public static let expiring = "One minute left. Renew to keep listening for another 30 minutes."

    /// Talk-back. It starts muted: the room hears this phone only after a tap.
    public static let talkBack = "Talk back"
    public static let muteTalkBack = "Mute"
    public static let talkBackOff = "The room can't hear you."
    public static let talkBackOn = "The room can hear you."

    public static func chimeLine(_ on: Bool) -> String {
        on ? "The room heard a chime when you started." : "The chime is off for this room."
    }

    public static let roomSees =
        "The room shows that someone is listening, as its device can, and every listen-in is in the listen log."

    public static let thirtyMinutes = "Listening stops after 30 minutes unless you tap Renew."

    public static let close = "Close"
    public static let hide = "Hide"

    // MARK: - how it ended

    /// The person pressed End.
    public static let youEnded = "Listening ended."

    /// `listen_time_up`, then `dropin_end`.
    public static let timeUp = "30 minutes are up, so listening stopped. Listen in again to hear the room."

    /// `dropin_end` for any other reason, or the socket closed cleanly.
    public static let ended = "Listening ended."

    /// The socket failed.
    public static let connectionLost = "The connection to the house was lost, so listening stopped."

    /// `listen_renew_refused`.
    public static func renewRefused(_ code: String) -> String {
        let said = refusal(code)
        return said == couldNotStart ? couldNotRenew : "Not renewed. " + said
    }

    /// A renew refused with a code this phone doesn't know (Testing 160, K-4).
    public static let couldNotRenew = "The house didn't renew listening in."

    // MARK: - the banner

    /// The persistent banner above every screen while this phone listens.
    public static func banner(_ room: String, secondsLeft: Int?) -> String {
        guard let secondsLeft else { return listeningTo(room) }
        return listeningTo(room) + " · " + timeLeft(secondsLeft)
    }

    // MARK: - refusals

    /// The contract's words for each refusal code (§3.13c, the socket's
    /// table). `not_kids_room` hides the room; its words say why it went.
    public static func refusal(_ code: String) -> String {
        switch code {
        case "not_home_network": return "Listening in works only on your home Wi-Fi."
        case "not_kids_room": return "That room isn't a kids' room any more."
        case "device_key_missing": return "Register this phone with the house again."
        case "shared_screen": return "A shared screen can't listen in."
        case "not_allowed": return "Only this room's parents and admins can listen in."
        case "parent_device_unconfirmed":
            return "Ask an admin to allow this phone (Settings › Household › Rooms › the room › Settings › Kids' room)."
        case "log_unavailable", "unavailable": return "Try again in a moment."
        case "admin_signed_out":
            return "Your admin sign-in on this phone has ended. Sign in as admin again to listen in here."
        case "unauthorized", "setup_required", "target_offline", "target_no_aec", "target_busy",
             "initiator_busy", "disabled", "target_muted":
            // "As for drop-in".
            return DropInStrings.refusal(code)
        default:
            // A code this phone doesn't know yet: a plain sentence, never
            // the code itself (Testing 160, K-4).
            return couldNotStart
        }
    }

    /// A refusal whose code this phone doesn't know (Testing 160, K-4).
    public static let couldNotStart = "The house couldn't start listening in."

    // MARK: - the room-mode phone (the kids' room)

    /// What a room-mode phone shows while someone listens (`dropin_start`
    /// with `listen_in: true`): red, over everything, until it ends.
    public static func someoneIsListening(_ listener: String?) -> String {
        guard let name = cleanName(listener) else { return "Someone is listening" }
        return "\(name) is listening"
    }

    /// The room's status line meanwhile.
    public static func listeningInStatus(_ listener: String?) -> String {
        "Listening in: " + (cleanName(listener) ?? "someone")
    }

    /// A listener's name as the room shows it: trimmed, control characters
    /// out, at most 80 characters (the server's own cap); nil when nothing
    /// is left.
    public static func cleanName(_ raw: String?) -> String? {
        guard let raw else { return nil }
        let kept = String(String.UnicodeScalarView(raw.unicodeScalars.filter { !CharacterSet.controlCharacters.contains($0) }))
        let trimmed = kept.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return nil }
        return String(trimmed.prefix(80))
    }

    // MARK: - the log

    public static let logTitle = "Listen log"
    public static let logIntro =
        "Every listen-in, every refused try from a registered phone, and every clearing. Only an admin can clear it, on the dashboard."
    public static let logEmpty = "Nobody has listened in yet."
    public static let logFailed = "Couldn't read the listen log. Try again in a moment."
    public static let liveNow = "listening now"

    /// One line of the log, without its times (the screen draws those).
    public static func logLine(_ e: KidsListenLogEntry) -> String {
        let who = cleanName(e.personName) ?? cleanName(e.deviceName) ?? "Someone"
        let room = cleanName(e.roomName) ?? e.roomID.map(DropInStrings.spoken) ?? "a room"
        switch e.kind {
        case "listen":
            return "\(who) listened to \(room)" + (e.asAdmin ? " as admin" : "")
        case "refused":
            return "\(who) was refused for \(room)"
        case "cleared":
            let n = e.clearedCount ?? 0
            return "\(who) cleared \(n) " + (n == 1 ? "entry" : "entries")
        default:
            return "\(who): \(room)"
        }
    }

    /// The details under a line: the phone, the chime, renewals and how it ended.
    public static func logDetail(_ e: KidsListenLogEntry) -> String {
        var parts: [String] = []
        if let device = cleanName(e.deviceName) { parts.append("on \(device)") }
        switch e.kind {
        case "listen":
            if e.live { parts.append(liveNow) }
            if e.renewals > 0 { parts.append("renewed \(e.renewals) " + (e.renewals == 1 ? "time" : "times")) }
            if let chime = e.chime { parts.append(chime ? "chime on" : "chime off") }
            if !e.live, let why = e.endReason { parts.append(endReason(why)) }
        case "refused":
            if let why = e.endReason { parts.append(refusal(why)) }
        default:
            break
        }
        return parts.joined(separator: " · ")
    }

    /// `end_reason` in words.
    public static func endReason(_ code: String) -> String {
        switch code {
        case "ended": return "ended"
        case "time_limit": return "stopped after 30 minutes"
        case "not_allowed": return "stopped: no longer allowed"
        // The room was unmarked mid-listen (server ade7e1997, Testing 160).
        case "not_kids_room": return "stopped: no longer a kids' room"
        case "room_ended": return "the room ended it"
        case "did_not_start": return "didn't start"
        case "failed": return "failed"
        // An end this phone doesn't know yet: never the raw code (K-4).
        default: return "ended"
        }
    }
}
