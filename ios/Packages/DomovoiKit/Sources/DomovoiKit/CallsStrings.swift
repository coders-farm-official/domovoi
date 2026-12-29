import Foundation

/// What Calls says on the phone (1.6.0, C1). The dashboard's words where it
/// has them (`web/static/calls.jsx`); the house's own `detail` wherever a
/// refusal carries one, shown as written.
public enum CallsStrings {

    public static let title = "Calls"
    public static let ringHere = "Ring this phone at home"
    public static let ringHereNote =
        "Rooms can ring this iPhone while the Domovoi app is open or was used in the last few minutes, on your home network. There is no ringing when the app is closed."
    public static let turningOn = "Setting up…"
    public static let roomsCanRing = "Rooms can ring me"
    public static let doNotRing = "Don’t ring me"
    public static let phonesThatRing = "Phones that ring for you"
    public static let noPhoneYet = "No phone is yours yet."

    // The line.
    public static let listening = "Rooms can ring this phone now."
    public static let connecting = "Connecting to the house…"
    public static let homeOnly = "Calls ring this phone on your home network only."
    public static let notProven = "The house hasn’t proved it is your Domovoi yet, so this phone isn’t listening for calls."
    public static let roomMode = "This phone is a room now, so it doesn’t ring as a phone."
    public static let appClosed = "This phone rings while the Domovoi app is open."
    public static let lockedOut =
        "The house stopped this phone from ringing for ten minutes after too many failed checks. It will try again after that."
    public static let keyRefused =
        "The house didn’t accept this phone’s ring key. Turn “Ring this phone at home” off and on again at home."
    public static let houseChanged =
        "This phone’s ring key was set up with a different house identity. Turn “Ring this phone at home” on again."
    public static let houseBusy = "The house can’t check this phone right now. It will try again shortly."
    public static let cantConnect = "This phone can’t connect to the house for calls."

    /// A line refusal's `code` (`/v1/calls/listen`, before the challenge).
    public static func refusal(_ code: String) -> String {
        switch code {
        case "too_many_tries": return lockedOut
        case "not_home_network": return homeOnly
        case "device_key_missing":
            return "This phone can’t prove which device it is to the house. Register it again at home."
        case "shared_screen": return "A shared screen doesn’t ring as a person’s phone."
        case "not_claimed": return "Say “This is me” on this phone first, then rooms can ring it."
        case "no_ring_key": return "This phone’s ring key needs registering again at home."
        case "identity_unavailable", "unavailable": return houseBusy
        default: return cantConnect
        }
    }

    // Setting up.
    public static let setUpAtHome = "Calls are set up on your home network. Try again at home."
    public static let fingerprintDiffers =
        "The house answered with a different identity than the one this phone trusts, so calls weren’t turned on."
    /// Android `CallsText.BAD_KEY` / `RING_KEY_REFUSED`: a refused ring key is
    /// said in a sentence, never as the house's code.
    public static let badKey =
        "The house couldn’t use this phone’s ring key. Turn “Ring this phone at home” on again to make a new one."
    public static let ringKeyRefused =
        "The house couldn’t set up calls for this phone. Try again at home, and update Domovoi on both if it keeps happening."
    public static let keychainFailed = "This phone couldn’t keep its ring key. Try again."

    // A call.
    public static func incoming(_ from: String) -> String { "\(from) is calling" }
    public static let answer = "Answer"
    public static let decline = "Decline"
    public static let hangUp = "Hang up"
    public static let mute = "Mute"
    public static let unmute = "Unmute"
    public static let connectingCall = "Connecting…"
    public static func live(_ with: String) -> String { "On a call with \(with)" }
    public static let answeredElsewhere = "Answered on another phone."
    public static let callEnded = "That call has ended."
    public static let ended = "Call ended."
    /// A ring that ran out before anyone answered it (a missed call), which
    /// is not a hang-up.
    public static let stoppedRinging = "It stopped ringing before it was answered."
    public static let roomHungUp = "The room hung up."
    public static let couldntOpen = "The call couldn’t open on this phone."
    public static let connectionLost = "The call’s connection was lost."
    public static let micRefused =
        "Domovoi can’t use the microphone, so the call was declined. You can allow it in Settings → Domovoi."
    public static let proofRefused = "The house didn’t accept this phone for that call."
    public static func missed(_ from: String) -> String { "Missed call from \(from)" }

    /// "Phones that ring for you": why one can't (`CALLS_WHY_NOT`).
    public static func whyNot(_ code: String?) -> String {
        switch code {
        case "no_device_key": return "hasn’t finished registering with the house"
        case "shared_screen": return "is a shared screen"
        case "calls_not_set_up": return "hasn’t turned calls on in the app"
        default: return code ?? ""
        }
    }

    /// The person's state in one sentence, as the dashboard says it.
    public static func status(_ mine: CallsMine, until: String?) -> String {
        let name = mine.name ?? "you"
        if mine.ringingOffByAdmin { return "An admin has turned ringing off for \(name)." }
        if !mine.roomsCanRing { return "\(name) has turned “Rooms can ring me” off." }
        if mine.doNotRing {
            let when = mine.doNotRingUntilTurnedOff ? "until turned back on" : (until.map { "until \($0)" } ?? "on")
            return "\(name) has asked not to be rung, \(when)."
        }
        return "A room can ring \(name)’s phones: “Domovoi, call \(name)”."
    }
}
