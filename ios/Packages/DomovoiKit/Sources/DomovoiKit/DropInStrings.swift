/// Every sentence the phone's drop-in call draws, ported word for word from
/// `android/.../ui/screens/satellites/PhoneDropinCall.kt` and the refusal
/// table in `android/.../dropin/DropinCallClient.kt:284-294`.
///
/// Three sentences are **iOS only** and each says why where it is declared.
/// They are in `design-notes/ios/batch-2026-11-03/rooms/DECISIONS.md`.
public enum DropInStrings {

    /// `PhoneDropinCall.kt:94`.
    public static let dropInFromThisPhone = "drop in from this phone"

    /// `PhoneDropinCall.kt:143`. **U+2026**, as Android's is.
    public static let connecting = "connecting…"

    /// `PhoneDropinCall.kt:156`.
    public static let callEnded = "call ended"

    /// `PhoneDropinCall.kt:175`.
    public static let mute = "mute"
    public static let unmute = "unmute"

    /// `PhoneDropinCall.kt:188` — `hang up` while the call is live, `close`
    /// once it is over, which is the same button.
    public static let hangUp = "hang up"
    public static let close = "close"

    /// `"live · ${fmtDur(elapsed)}"` (`PhoneDropinCall.kt:150`). The
    /// separator is **U+00B7 with one space each side**, as every other pill
    /// on this screen uses.
    public static func live(_ seconds: Int) -> String {
        "live · \(fmtDur(Double(seconds)))"
    }

    /// `PhoneDropinCall.kt:193`, with the room's underscores read as spaces
    /// exactly as the Kotlin does.
    public static func twoWayAudio(room: String) -> String {
        "two-way audio with the \(spoken(room)) room — speakerphone is on"
    }

    /// A room id as this screen says it (`PhoneDropinCall.kt:137`,
    /// `roomId.replace('_', ' ')`).
    public static func spoken(_ room: String) -> String {
        room.replacingOccurrences(of: "_", with: " ")
    }

    /// The call sheet's title: the room's name from Settings ("Bench
    /// Room"), never its id ("bench") when a name is known (Testing 160,
    /// K-1); the id read as words otherwise.
    public static func title(room: String, name: String?) -> String {
        if let name = KidsListenStrings.cleanName(name), name != room { return name }
        return spoken(room)
    }

    /// **iOS only.** The server's ring mode (`dropin_accept_mode='ring'`)
    /// sends `dropin_ringing` first and opens no audio in either direction
    /// until somebody in the room says yes on their own satellite
    /// (`domovoi/phone_dropin.py:26-32`). Android handles no such frame at
    /// all, so a rung room leaves its dialog on `connecting…` for the whole
    /// ring timeout and then says `no_answer` — which reads as a fault rather
    /// than as a house waiting to be answered. One more for
    /// `ANDROID-DEFECTS-FOUND-BY-IOS.md`.
    public static func ringing(room: String) -> String {
        "ringing \(spoken(room)) — somebody there has to answer"
    }

    /// **iOS only.** iOS asks for the microphone with a system prompt and
    /// gives the answer back; a refusal is permanent until the person changes
    /// it in Settings, so the sentence says where. Android toasts
    /// `"microphone permission is required to drop in"`
    /// (`PhoneDropinCall.kt:78`), which is the same fact without the way out.
    public static let micRefused =
        "Domovoi needs the microphone to drop in. Turn it on in Settings › Domovoi."

    /// **iOS only**, and now only for the other screens that read the same
    /// address (`KidsListenModel`). The drop-in call itself no longer uses
    /// it: before its socket opens it says ``noConnect`` or ``noAddress``,
    /// as Android does (`DropinCallClient.kt:84-86`).
    public static let cannotReachTheServer = "couldn't reach the server"

    /// A drop-in failing BEFORE its socket opened: the address read refused or
    /// failed, or the socket refused. Android's `DROPIN_NO_CONNECT`
    /// (`DropinCallClient.kt:261`), used at `:86` (`getOrElse` of
    /// `resolveWsUrl`, any failure but no-address) and at `:193` (the
    /// socket failing before it was live).
    public static let noConnect =
        "Couldn't connect the call. Check that this phone is on your home network."

    /// No usable server address for the call: the saved address has no host,
    /// the port is outside 1...65535, or the room name cannot be a path.
    /// Android's `DROPIN_NO_ADDRESS` (`DropinCallClient.kt:298`), thrown at
    /// `:229` and shown at `:86`.
    public static let noAddress =
        "couldn't work out the house's address for the call"

    /// The socket failing during the call: Android's `DROPIN_CUT_OFF`
    /// (`DropinCallClient.kt:262`, used at `:193`).
    public static let cutOff =
        "The call was cut off because this phone lost its connection to the house."

    /// `DropinCallClient.kt:73`, the arbiter's fallback when it has no words
    /// of its own.
    public static let micInUse = "the microphone is in use"

    /// What a refusal this phone has no words for says: never the code.
    /// `DropinCallClient.kt:277` (`DROPIN_REFUSED`).
    public static let couldNotConnect = "the house couldn't start the call"

    /// The longest `detail` shown: `MAX_REFUSAL_SENTENCE`
    /// (`DropinCallClient.kt:274`).
    public static let maxRefusalSentence = 200

    /// The house's own sentence for a refused call (an `error` frame's
    /// `detail`), or nil when it sent none this phone can show: blank, longer
    /// than 200 characters, or a program's error rather than words for a
    /// person (``looksTechnical(_:)``, Android's `isTechnicalDetail`,
    /// `ApiClient.kt:150`). Trimmed. `houseRefusalSentence`,
    /// `DropinCallClient.kt:271-272`.
    public static func houseRefusalSentence(_ detail: String?) -> String? {
        guard let said = detail?.trimmingCharacters(in: .whitespacesAndNewlines),
              !said.isEmpty, said.count <= maxRefusalSentence, !looksTechnical(said)
        else { return nil }
        return said
    }

    /// The refusal code for a muted microphone (`domovoi/mic_state.py` `CODE`),
    /// on an `error` frame, a call's `ERR`, a `listen_stopped`, and as a
    /// `dropin_end` reason.
    public static let muted = "target_muted"

    /// The words when the house sent none (`mic_state.py` `ONE`).
    public static let mutedRoom = "That room's microphone is muted."

    /// A drop-in or a listen-in that a mute ended (`dropin_end` reason
    /// ``muted``).
    public static let mutedEnded = "That room's microphone was muted, so the call ended."

    /// What a person on a call is told the other room did (`peer_mic`) when
    /// the frame carries no sentence of its own.
    public static let peerMuted = "The room muted its microphone."

    /// `dropinRefusalWords`, `DropinCallClient.kt:284-294`, word for word. An unknown code gets ``couldNotConnect``:
    /// a raw code is never shown (the house's own sentence, when it sends one,
    /// comes through ``refusal(_:detail:room:)``).
    public static func refusal(_ code: String) -> String {
        switch code {
        case "target_offline": return "that room isn't connected"
        case "target_no_aec": return "that room's mic can't do drop-in (needs the XVF3800 array)"
        case "target_busy": return "that room is already in a call"
        case "initiator_busy": return "this phone is already in a call"
        case "disabled": return "drop-in is turned off in settings"
        // `domovoi/mic_state.py` `ONE`. The house's own sentence (it names
        // every microphone of the room) comes through
        // ``refusal(_:detail:room:)`` first.
        case muted: return mutedRoom
        case "log_unavailable", "unavailable": return "the call couldn't start. try again in a moment"
        // `unauthorized` is the core's own code when the upgrade carried no
        // household token (`phone_dropin.py:44-51`); Android's words
        // (`DropinCallClient.kt:292`), so both phones say the same.
        case "unauthorized": return "the house didn't accept this phone. pair it with the house again"
        case "setup_required": return "the house has no administrator yet — finish setup on the dashboard"
        default: return couldNotConnect
        }
    }

    /// ``refusal(_:)`` with the room's name for the one code that needs it:
    /// `kids_room` (1.6.0), a drop-in to a kids' room, which only a listen-in
    /// reaches (docs/API_REFERENCE.md §3.13c). `room` is the room's name from
    /// Settings; nil falls back to its id, read as words.
    public static func refusal(_ code: String, room: String?) -> String {
        guard code == "kids_room" else { return refusal(code) }
        let name = KidsListenStrings.cleanName(room) ?? "This room"
        return kidsRoom(name)
    }

    /// The house's own sentence when its `error` frame carries a `detail`
    /// that ``houseRefusalSentence(_:)`` lets through (`domovoi/phone_dropin.py`
    /// `_log_unavailable_frame`; a house older than that sends none), else
    /// ``refusal(_:room:)``.
    public static func refusal(_ code: String, detail: String?, room: String?) -> String {
        houseRefusalSentence(detail) ?? refusal(code, room: room)
    }

    /// `kids_room`'s words.
    public static func kidsRoom(_ room: String) -> String {
        "\(room) is a kids' room. Only its parents or an admin can listen in, from the Listen in screen."
    }
}
