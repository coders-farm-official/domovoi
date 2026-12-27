import Foundation

/// What kind of device a room-mode phone is, as its hello says
/// (`form_factor`, 1.5.0): an iPad is a `tablet`, anything else a `phone`.
public enum RoomFormFactor: String, Equatable, Sendable {
    case phone
    case tablet

    /// From UIKit's idiom, as a flag so this folder needs no UIKit:
    /// `UIDevice.current.userInterfaceIdiom == .pad` is a tablet.
    public init(isPad: Bool) { self = isPad ? .tablet : .phone }
}

/// The room phone's side of the satellite protocol on `/v1/stream/{room}`
/// (docs/uml/satellite-protocol.md; the core's contract comment at the top of
/// domovoi/streaming.py) — `roommode/RoomProtocol.kt`. Frames only, no I/O:
/// what the phone says, and what it makes of what the core says. Held to the
/// shared fixtures (docs/uml/satellite-fixtures.json) by `RoomProtocolTests`,
/// which the core's and the Pi's tests read too.
public enum RoomProtocol {
    public static let protocolVersion = "0.1"

    /// What the hello names the device (`satellites.board`, the dashboard's
    /// badge). An iPhone is not an Android room (ROOMMODE-MAP D5).
    public static let board = "ios_room"

    public static let frameSamples = RoomAudioFrame.samples
    public static let frameBytes = RoomAudioFrame.bytes
    public static let frameMS = RoomAudioFrame.milliseconds
    public static let sampleRate = RoomAudioFrame.sampleRate

    /// A frame the room sends or reads: one JSON object.
    public typealias Frame = [String: RoomJSON]

    /// Exactly what this client handles, as the hello's `supports` list
    /// (domovoi/satellite_abilities.py): a device that sends the list gets
    /// nothing it did not name. Never chat mode. `full_duplex` only with an
    /// echo canceller (an iPhone always has voice processing): it is what
    /// lets the core start a drop-in here. `dropin_ready` goes with it
    /// (``DropinAfterReply``). `room_display`: the room display's frames
    /// (``RoomDisplayFeed``, 1.4.0). `RoomProtocol.kt:46-54`.
    public static func supports(echoCanceller: Bool) -> [String] {
        var out: [String] = []
        if echoCanceller { out.append("full_duplex") }
        out.append("speech_pause")
        out.append("capture_control")
        out.append("announce_after_session_end")
        out.append("wake_models")
        out.append("sounds")
        if echoCanceller { out.append("dropin_ready") }
        out.append(RoomDisplayFeed.ability)
        // One turn per wake word (1.5.0, ``WakeClaim``): in a room with
        // another satellite the phone claims each wake.
        out.append(WakeClaim.ability)
        // A muted microphone is never opened for a drop-in or a listen-in
        // (domovoi/mic_state.py): the house is told every Mute change.
        out.append(micStateAbility)
        return out
    }

    /// The satellite ability, and the `ready.features` name, of ``micState(muted:)``
    /// (`domovoi/mic_state.py` `ABILITY`).
    public static let micStateAbility = "mic_state"

    /// `{"type":"mic_state","muted":bool}` (domovoi/streaming.py's `mic_state`
    /// frame): what this phone's Mute is. Only to a core whose
    /// `ready.features` lists `mic_state` (``gatedTypes``): after every
    /// `ready` and at every change.
    public static func micState(muted: Bool) -> Frame {
        ["type": .string("mic_state"), "muted": .bool(muted)]
    }

    /// `RoomProtocol.kt:56-73`.
    ///
    /// Several words per room (1.4.0, domovoi/streaming.py's hello;
    /// Android's `RoomProtocol.hello`): `wake_words` lists every word the
    /// room listens for right now, main word first, as given (slugs, no
    /// repeats, at most five; never padded with `wakeWord`: a room whose new
    /// main word has not loaded yet says what it still runs, and the core's
    /// `room_word` then ignores the list); `wake_words_max` is how many this
    /// phone can run at once (``RoomWakeWords/deviceMax(physicalMemory:)``),
    /// 1-5. Each key is left out when its argument is empty / nil (the shape
    /// before 1.4.0); the room always sends both.
    ///
    /// 1.5.0: `roomID` is the phone's own id, the one in the socket's path,
    /// and the hello repeats it as `satellite_id`: that marks a client that
    /// carries on in its new room when an admin moves it (the `room` frame)
    /// rather than being closed. `requestedRoom`: the room the room code's
    /// `in=` asked to join, sent only until the phone is approved
    /// (``RoomKeeping/requestedRoom``); it pre-selects the approval card's
    /// room, and a value that is not a room id is left out.
    ///
    /// 1.5.0: `formFactor` is what kind of device this is, `phone` or
    /// `tablet` (``RoomFormFactor``), sent as the top-level `form_factor`
    /// beside `board` so the server can pick the room card's icon. Additive:
    /// left out when nil, and a server that doesn't know it ignores it.
    public static func hello(
        roomID: String,
        wakeWord: String,
        pairingToken: String,
        approvalCode: String?,
        echoCanceller: Bool,
        micEnabled: Bool = true,
        wakeWords: [String] = [],
        wakeWordsMax: Int? = nil,
        requestedRoom: String? = nil,
        formFactor: RoomFormFactor? = nil
    ) -> Frame {
        var f: Frame = [
            "type": .string("hello"),
            "room_id": .string(roomID),
            "satellite_id": .string(roomID),
            "wake_word": .string(wakeWord),
            "pairing_token": .string(pairingToken),
            "approval_code": approvalCode.map { .string($0) } ?? .null,
            "sat_type": .string("voice"),
            "mic_enabled": .bool(micEnabled),
            "board": .string(board),
            "supports": .array(supports(echoCanceller: echoCanceller).map { .string($0) }),
        ]
        var words: [String] = []
        for w in wakeWords where RoomModels.isSlug(w) && !words.contains(w) && words.count < RoomWakeWords.maxPerRoom {
            words.append(w)
        }
        if !words.isEmpty { f["wake_words"] = .array(words.map { .string($0) }) }
        if let wakeWordsMax { f["wake_words_max"] = .int(Int64(min(max(wakeWordsMax, 1), RoomWakeWords.maxPerRoom))) }
        if let requestedRoom, RoomEnrolmentParser.isRoomID(requestedRoom) { f["requested_room"] = .string(requestedRoom) }
        if let formFactor { f["form_factor"] = .string(formFactor.rawValue) }
        return f
    }

    // MARK: - what the phone sends

    /// `wakeScore`: the wake's peak score (`WakeGate.lastPeak`), sent as
    /// `wake_score` (three decimals, as the Pi does) on a wake-word capture
    /// only; the core keeps it on the turn's history row (V044).
    /// `wakeWord` (1.4.0): which of the room's words fired, sent as
    /// `wake_word` on a wake-word capture only (never a follow-up, a
    /// barge-in or push-to-talk); kept as conversation_log.wake_word (V063).
    /// `RoomProtocol.kt:80-89`.
    public static func utteranceStart(
        trigger: String, utt: Int, backlogMS: Int, wakeMS: Int?, wakeScore: Float? = nil, wakeWord: String? = nil,
        claim: Int? = nil
    ) -> Frame {
        var f: Frame = [
            "type": .string("utterance_start"),
            "trigger": .string(trigger),
            "utt": .int(Int64(utt)),
            "backlog_ms": .int(Int64(backlogMS)),
        ]
        if let wakeMS { f["wake_ms"] = .int(Int64(wakeMS)) }
        // The claim this phone owns the turn by (``WakeClaim``), on the
        // capture it was for only.
        if let claim, trigger == "wake_word" { f["claim"] = .int(Int64(claim)) }
        if trigger == "wake_word", let wakeScore, wakeScore.isFinite {
            let clamped = min(1.0, max(0.0, Double(wakeScore)))
            f["wake_score"] = .double((clamped * 1000).rounded() / 1000)
        }
        if trigger == "wake_word", let wakeWord, RoomModels.isSlug(wakeWord) {
            f["wake_word"] = .string(wakeWord)
        }
        return f
    }

    /// `wake_claim` (``WakeClaim``): `floorDbfs` is the room's level before
    /// the wake phrase, or nil (sent as null). The phone never barges in (it
    /// does not listen while it speaks), so `barge_in` is left out.
    public static func wakeClaim(claim: Int, word: String, score: Float?, floorDbfs: Double?) -> Frame {
        var s = 0.0
        if let score, score.isFinite { s = (Double(min(1, max(0, score))) * 1000).rounded() / 1000 }
        var floor = RoomJSON.null
        if let floorDbfs, floorDbfs.isFinite { floor = .double((floorDbfs * 10).rounded() / 10) }
        return [
            "type": .string("wake_claim"),
            "claim": .int(Int64(claim)),
            "word": .string(word),
            "score": .double(s),
            "floor_dbfs": floor,
        ]
    }

    public static func quietEnd(claim: Int, frames: Int, reason: String) -> Frame {
        [
            "type": .string("quiet_end"),
            "claim": .int(Int64(claim)),
            "frames": .int(Int64(frames)),
            "reason": .string(reason),
        ]
    }

    /// `capture_cancel`: the device stopped a capture it owns with no
    /// `utterance_end` (muted, or a call took the microphone). `utt` once
    /// `utterance_start` went out, `claim` when the wake was claimed; a key
    /// that does not apply is left out, never null. Only to a core whose
    /// `ready.features` lists `capture_cancel` (``gatedTypes``).
    public static func captureCancel(claim: Int?, utt: Int?, reason: String) -> Frame {
        var f: Frame = ["type": .string("capture_cancel")]
        if let claim { f["claim"] = .int(Int64(claim)) }
        if let utt { f["utt"] = .int(Int64(utt)) }
        f["reason"] = .string(reason)
        return f
    }

    /// The room's effective wake settings as `config_status` (flat
    /// `section.key` map, domovoi/satellite_config_schema.py): the threshold
    /// the room wakes at, and the wake gate's patience and cooldown. Sent
    /// after `ready` and after a pushed wake word changes the threshold.
    /// `RoomProtocol.kt:99-107`.
    public static func configStatus(threshold: Float, patienceFrames: Int, cooldownSec: Double) -> Frame {
        [
            "type": .string("config_status"),
            "config": .object([
                // Four decimals, as the Pi stores a threshold: 0.6 reads 0.6.
                "wake.threshold": .double((Double(threshold) * 10_000).rounded() / 10_000),
                "wake.patience_frames": .int(Int64(patienceFrames)),
                "wake.cooldown_sec": .double(cooldownSec),
            ]),
        ]
    }

    public static func volumeStatus(level: Int) -> Frame {
        ["type": .string("volume_status"), "level": .int(Int64(min(100, max(0, level))))]
    }

    public static func musicFailed(streamURL: String, reason: String, attempts: Int) -> Frame {
        [
            "type": .string("music_failed"),
            "stream_url": .string(String(streamURL.prefix(300))),
            "reason": .string(String(reason.prefix(200))),
            "attempts": .int(Int64(attempts)),
        ]
    }

    public static let musicReady: Frame = ["type": .string("music_ready")]
    public static let dropinEnd: Frame = ["type": .string("dropin_end")]
    /// Only in answer to a `dropin_start` marked `await_ready`.
    public static let dropinReady: Frame = ["type": .string("dropin_ready")]

    /// A message type an older core would answer with `error` is sent only
    /// when its `ready.features` lists it (frame -> feature).
    public static let gatedTypes: [String: String] = [
        "speech_pause": "speech_pause",
        "speech_resume": "speech_pause",
        "music_failed": "music_failed",
        "health": "health",
        "log_push": "log_push",
        // The room display's controls (``RoomDisplayFeed``): only to a core
        // that said it takes them.
        "room_control": RoomDisplayFeed.ability,
        // One turn per wake word (``WakeClaim``).
        "wake_claim": WakeClaim.ability,
        "quiet_end": WakeClaim.ability,
        // The Mute, said to a core that takes it (``micState(muted:)``).
        "mic_state": micStateAbility,
        // A capture the owner stopped with no `utterance_end` (mute, a call).
        "capture_cancel": WakeClaim.cancelAbility,
    ]

    /// Whether `frame` may go to a core whose `ready` listed `features`.
    public static func maySend(_ frame: Frame, features: Set<String>) -> Bool {
        guard case .string(let type)? = frame["type"] else { return false }
        guard let gate = gatedTypes[type] else { return true }
        return features.contains(gate)
    }

    /// `http(s)://h:p` -> `ws(s)://h:p/v1/stream/<room>`.
    public static func streamURL(coreURL: String, roomID: String) -> String {
        var base = coreURL
        while base.hasSuffix("/") { base.removeLast() }
        let ws: String
        if base.hasPrefix("https://") {
            ws = "wss://" + base.dropFirst("https://".count)
        } else if base.hasPrefix("http://") {
            ws = "ws://" + base.dropFirst("http://".count)
        } else {
            ws = base
        }
        return ws + "/v1/stream/" + encodedRoomPathSegment(roomID)
    }

    // MARK: - what the core sends

    /// `RoomProtocol.kt:156-197`.
    public enum ServerFrame: Equatable, Sendable {
        /// `roomVoice`: the voice the server keeps for this room (`room_voice`;
        /// nil: the server's own). This device keeps no voice choice.
        /// `satelliteID` / `room` (1.5.0): the phone's own id as the server
        /// knows it, and the room it is in; nil from an older core.
        case ready(
            features: Set<String>, roomID: String?, botName: String?, roomVoice: String?,
            satelliteID: String? = nil, room: RoomPlace? = nil,
            /// `reply_beat_sec` is there: the house sends `reply_beat`
            /// while a reply is open (``ReplyWatch``).
            replyBeats: Bool = false
        )
        /// 1.5.0: an admin moved this phone to another room, or the room's
        /// `claim` changed (same room). The phone carries on, connected, in
        /// the room; nil: a frame without a usable room (ignored).
        case room(RoomPlace?)
        case error(reason: String?, message: String?, code: String?)
        case pong
        /// The house is still on the open reply (``ReplyWatch``).
        case replyBeat
        case transcript(text: String)
        case responseStart(text: String?, sampleRate: Int)
        /// `ignored`: the core took the capture for background talk.
        case responseEnd(interrupted: Bool, expectFollowup: Bool, ignored: Bool)
        case setVolume(level: Int)
        case musicStart(streamURL: String?)
        case musicStop
        /// `utt`: end that capture early; `claim` (with no `utt`): stop that
        /// quiet stream (``WakeClaim``).
        case endCapture(utt: Int?, claim: Int? = nil)
        /// 1.5.0: the answer to a `wake_claim`.
        case wakeGrant(RoomWakeGrant)
        /// 1.5.0: this phone's quiet stream was picked: keep capturing.
        case captureKeep(claim: Int?)
        /// `saysVoice`: the frame carried `room_voice`.
        case soundsChanged(roomVoice: String?, saysVoice: Bool)
        /// `words` (1.4.0): the room's whole list, `slug` first, cleaned
        /// (``RoomWakeWords/parse(_:)``); nil when the frame had none.
        case setWakeWord(slug: String?, threshold: Double?, words: [RoomWakeWord]?)
        case wakeModelsChanged
        /// `awaitReady`: finish the reply still playing, then open the call
        /// and say `dropin_ready`. `listenIn` (1.6.0): a kids' room listen-in,
        /// and `listener` names who listens (nil: an admin with no person);
        /// the room screen shows it over everything until the call ends.
        case dropinStart(peerRoom: String?, peerLabel: String?, sampleRate: Int, fullDuplex: Bool, awaitReady: Bool,
                         listenIn: Bool = false, listener: String? = nil)
        case dropinEnd(reason: String?)
        /// This room's music, timers and ringing fire for the room display
        /// (``RoomDisplayFeed``).
        case display(RoomFeed)
        /// A type this client does not handle (logged, ignored).
        case other(type: String?)
    }

    /// Android's `(i("reply_beat_sec") ?: 0) > 0`, where `i` is
    /// `intOrNull ?: doubleOrNull?.toInt()` on a JSON primitive: a number
    /// above zero (a fraction below 1 truncates to 0, one too big for an Int
    /// saturates and counts), or a string that reads as one (kotlinx reads a
    /// quoted number as a number). Zero, a negative, NaN, a bool, null, an
    /// array or an object do not count. Only its presence matters
    /// (``ReplyWatch``), never its value.
    static func isPositiveNumber(_ v: RoomJSON?) -> Bool {
        switch v {
        case .int(let n)?: return n > 0
        case .double(let d)?: return d >= 1
        case .string(let t)?:
            if let n = Int64(t) { return n > 0 }
            if let d = Double(t.trimmingCharacters(in: .whitespaces)) { return d >= 1 }
            return false
        default: return false
        }
    }

    /// One text frame from the core; ``ServerFrame/other(type:)`` for anything
    /// else. `RoomProtocol.kt:200-231`.
    public static func parse(_ text: String) -> ServerFrame {
        guard case .object(let o)? = RoomJSON.parse(text) else { return .other(type: nil) }
        func s(_ k: String) -> String? {
            if case .string(let v)? = o[k] { return v }
            return nil
        }
        func i(_ k: String) -> Int? {
            switch o[k] {
            case .int(let n)?: return Int(clamping: n)
            case .double(let d)? where d.isFinite && abs(d) < 1e15: return Int(d)
            default: return nil
            }
        }
        func b(_ k: String) -> Bool {
            if case .bool(let v)? = o[k] { return v }
            return false
        }
        func voice(_ k: String) -> String? {
            guard let v = s(k), !v.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return nil }
            return v
        }
        switch s("type") {
        case "ready":
            var features: Set<String> = []
            if case .array(let items)? = o["features"] {
                for item in items { if case .string(let f) = item { features.insert(f) } }
            }
            return .ready(
                features: features, roomID: s("room_id"), botName: s("bot_name"), roomVoice: voice("room_voice"),
                satelliteID: voice("satellite_id"), room: place(o["room"]),
                replyBeats: Self.isPositiveNumber(o["reply_beat_sec"])
            )
        case "room":
            return .room(place(o["room"]))
        case "error":
            return .error(reason: s("reason"), message: s("message"), code: s("code"))
        case "pong":
            return .pong
        case "reply_beat":
            return .replyBeat
        case "transcript":
            return .transcript(text: s("text") ?? "")
        case "response_start":
            return .responseStart(text: s("text"), sampleRate: min(48_000, max(8_000, i("audio_sample_rate") ?? sampleRate)))
        case "response_end":
            return .responseEnd(interrupted: b("interrupted"), expectFollowup: b("expect_followup"), ignored: b("ignored"))
        case "set_volume":
            return .setVolume(level: min(100, max(0, i("level") ?? 50)))
        case "music_start":
            return .musicStart(streamURL: s("stream_url"))
        case "music_stop":
            return .musicStop
        case "end_capture":
            return .endCapture(utt: i("utt"), claim: i("claim"))
        case "wake_grant":
            return .wakeGrant(RoomWakeGrant(claim: i("claim"), quiet: s("role") == "quiet", streamMS: i("stream_ms") ?? 0))
        case "capture_keep":
            return .captureKeep(claim: i("claim"))
        case "sounds_changed":
            return .soundsChanged(roomVoice: voice("room_voice"), saysVoice: o["room_voice"] != nil)
        case "set_wake_word":
            let threshold: Double?
            switch o["threshold"] {
            case .int(let n)?: threshold = Double(n)
            case .double(let d)?: threshold = d
            default: threshold = nil
            }
            return .setWakeWord(slug: s("slug"), threshold: threshold, words: RoomWakeWords.parse(o["words"]))
        case "wake_models_changed":
            return .wakeModelsChanged
        case "dropin_start":
            return .dropinStart(
                peerRoom: s("peer_room"), peerLabel: s("peer_label"),
                sampleRate: i("audio_sample_rate") ?? sampleRate,
                fullDuplex: b("full_duplex"), awaitReady: b("await_ready"),
                listenIn: b("listen_in"), listener: s("listener")
            )
        case "dropin_end":
            return .dropinEnd(reason: s("reason"))
        case "room_display":
            return .display(RoomDisplayFeed.parse(o))
        case let type:
            return .other(type: type)
        }
    }

    /// `ready.room` / the `room` frame's room: nil unless it names a room id
    /// (the one rule, ``RoomEnrolmentParser/isRoomID(_:)``). A missing, null
    /// or blank name is no name (nil), never the id: the core sends null for
    /// a room whose row it cannot read (satellite-fixtures.json
    /// `rooms.name_about`, `RoomProtocol.place`).
    static func place(_ value: RoomJSON?) -> RoomPlace? {
        guard case .object(let o)? = value else { return nil }
        func s(_ k: String) -> String? {
            if case .string(let v)? = o[k] { return v }
            return nil
        }
        func b(_ k: String) -> Bool {
            if case .bool(let v)? = o[k] { return v }
            return false
        }
        guard let id = s("room_id"), RoomEnrolmentParser.isRoomID(id) else { return nil }
        let name = s("name")?.trimmingCharacters(in: .whitespacesAndNewlines)
        return RoomPlace(roomID: id, name: (name?.isEmpty ?? true) ? nil : name, shared: b("shared"), claim: b("claim"))
    }

    /// Only an http(s) URL with no whitespace or control characters is a
    /// stream (the Pi's `_is_stream_url`).
    public static func isStreamURL(_ value: String?) -> Bool {
        guard let value, !value.isEmpty else { return false }
        guard value.hasPrefix("http://") || value.hasPrefix("https://") else { return false }
        return !value.unicodeScalars.contains { s in
            s.properties.isWhitespace || s.value < 0x20 || s.value == 0x7F
        }
    }

    /// The frame's text on the wire.
    public static func text(_ frame: Frame) -> String {
        RoomJSON.object(frame).serialized
    }
}

// MARK: - reading JSON into RoomJSON

extension RoomJSON {

    /// The value at `key` when this is an object.
    public subscript(key: String) -> RoomJSON? {
        if case .object(let o) = self { return o[key] }
        return nil
    }

    /// The text when this is a string.
    public var stringValue: String? {
        if case .string(let s) = self { return s }
        return nil
    }

    /// Parses one JSON document, keeping a whole number (no `.`, `e` or `E`
    /// in its spelling) apart from a fraction — what a signed list's
    /// canonical form and the core's integers need, and what
    /// `JSONSerialization`'s `NSNumber` blurs. Nil for anything that is not
    /// exactly one JSON value.
    public static func parse(_ text: String) -> RoomJSON? {
        var reader = RoomJSONReader(Array(text.utf8))
        guard let value = reader.value(depth: 0) else { return nil }
        reader.skipSpace()
        return reader.atEnd ? value : nil
    }

    public static func parse(_ data: Data) -> RoomJSON? {
        guard let text = String(data: data, encoding: .utf8) else { return nil }
        return parse(text)
    }
}

/// A small, strict JSON reader (RFC 8259) over UTF-8 bytes.
struct RoomJSONReader {
    private let bytes: [UInt8]
    private var at = 0
    private static let maxDepth = 64

    init(_ bytes: [UInt8]) {
        self.bytes = bytes
    }

    var atEnd: Bool { at >= bytes.count }

    mutating func skipSpace() {
        while at < bytes.count, [0x20, 0x09, 0x0A, 0x0D].contains(bytes[at]) { at += 1 }
    }

    mutating func value(depth: Int) -> RoomJSON? {
        guard depth < Self.maxDepth else { return nil }
        skipSpace()
        guard at < bytes.count else { return nil }
        switch bytes[at] {
        case UInt8(ascii: "{"): return object(depth: depth)
        case UInt8(ascii: "["): return array(depth: depth)
        case UInt8(ascii: "\""): return string().map { .string($0) }
        case UInt8(ascii: "t"): return literal("true", .bool(true))
        case UInt8(ascii: "f"): return literal("false", .bool(false))
        case UInt8(ascii: "n"): return literal("null", .null)
        default: return number()
        }
    }

    private mutating func literal(_ word: String, _ value: RoomJSON) -> RoomJSON? {
        let w = Array(word.utf8)
        guard at + w.count <= bytes.count, Array(bytes[at..<(at + w.count)]) == w else { return nil }
        at += w.count
        return value
    }

    private mutating func object(depth: Int) -> RoomJSON? {
        at += 1
        var out: [String: RoomJSON] = [:]
        skipSpace()
        if at < bytes.count, bytes[at] == UInt8(ascii: "}") {
            at += 1
            return .object(out)
        }
        while true {
            skipSpace()
            guard at < bytes.count, bytes[at] == UInt8(ascii: "\""), let key = string() else { return nil }
            skipSpace()
            guard at < bytes.count, bytes[at] == UInt8(ascii: ":") else { return nil }
            at += 1
            guard let v = value(depth: depth + 1) else { return nil }
            out[key] = v
            skipSpace()
            guard at < bytes.count else { return nil }
            if bytes[at] == UInt8(ascii: ",") { at += 1; continue }
            if bytes[at] == UInt8(ascii: "}") { at += 1; return .object(out) }
            return nil
        }
    }

    private mutating func array(depth: Int) -> RoomJSON? {
        at += 1
        var out: [RoomJSON] = []
        skipSpace()
        if at < bytes.count, bytes[at] == UInt8(ascii: "]") {
            at += 1
            return .array(out)
        }
        while true {
            guard let v = value(depth: depth + 1) else { return nil }
            out.append(v)
            skipSpace()
            guard at < bytes.count else { return nil }
            if bytes[at] == UInt8(ascii: ",") { at += 1; continue }
            if bytes[at] == UInt8(ascii: "]") { at += 1; return .array(out) }
            return nil
        }
    }

    private mutating func hex4() -> UInt32? {
        guard at + 4 <= bytes.count else { return nil }
        var v: UInt32 = 0
        for _ in 0..<4 {
            let c = bytes[at]
            at += 1
            v <<= 4
            switch c {
            case UInt8(ascii: "0")...UInt8(ascii: "9"): v |= UInt32(c - UInt8(ascii: "0"))
            case UInt8(ascii: "a")...UInt8(ascii: "f"): v |= UInt32(c - UInt8(ascii: "a") + 10)
            case UInt8(ascii: "A")...UInt8(ascii: "F"): v |= UInt32(c - UInt8(ascii: "A") + 10)
            default: return nil
            }
        }
        return v
    }

    private mutating func string() -> String? {
        at += 1 // the opening quote
        var raw: [UInt8] = []
        while at < bytes.count {
            let c = bytes[at]
            at += 1
            if c == UInt8(ascii: "\"") { return String(bytes: raw, encoding: .utf8) }
            if c < 0x20 { return nil }
            guard c == UInt8(ascii: "\\") else {
                raw.append(c)
                continue
            }
            guard at < bytes.count else { return nil }
            let e = bytes[at]
            at += 1
            switch e {
            case UInt8(ascii: "\""): raw.append(0x22)
            case UInt8(ascii: "\\"): raw.append(0x5C)
            case UInt8(ascii: "/"): raw.append(0x2F)
            case UInt8(ascii: "b"): raw.append(0x08)
            case UInt8(ascii: "f"): raw.append(0x0C)
            case UInt8(ascii: "n"): raw.append(0x0A)
            case UInt8(ascii: "r"): raw.append(0x0D)
            case UInt8(ascii: "t"): raw.append(0x09)
            case UInt8(ascii: "u"):
                guard var code = hex4() else { return nil }
                if (0xD800...0xDBFF).contains(code) {
                    // A surrogate pair: the low half must follow.
                    guard at + 2 <= bytes.count, bytes[at] == UInt8(ascii: "\\"), bytes[at + 1] == UInt8(ascii: "u") else { return nil }
                    at += 2
                    guard let low = hex4(), (0xDC00...0xDFFF).contains(low) else { return nil }
                    code = 0x10000 + ((code - 0xD800) << 10) + (low - 0xDC00)
                } else if (0xDC00...0xDFFF).contains(code) {
                    return nil
                }
                guard let scalar = Unicode.Scalar(code) else { return nil }
                raw.append(contentsOf: Array(String(Character(scalar)).utf8))
            default:
                return nil
            }
        }
        return nil
    }

    private mutating func number() -> RoomJSON? {
        let start = at
        if at < bytes.count, bytes[at] == UInt8(ascii: "-") { at += 1 }
        var digits = 0
        var fraction = false
        while at < bytes.count {
            let c = bytes[at]
            if c >= UInt8(ascii: "0"), c <= UInt8(ascii: "9") {
                digits += 1
            } else if c == UInt8(ascii: ".") || c == UInt8(ascii: "e") || c == UInt8(ascii: "E") {
                fraction = true
            } else if c == UInt8(ascii: "+") || c == UInt8(ascii: "-") {
                guard fraction else { break }
            } else {
                break
            }
            at += 1
        }
        guard digits > 0, let text = String(bytes: bytes[start..<at], encoding: .utf8) else { return nil }
        if !fraction, let n = Int64(text) { return .int(n) }
        guard let d = Double(text), d.isFinite else { return nil }
        return .double(d)
    }
}
