import Combine
import Foundation

/// The permissions setup asks for, in context (the app's `AVAudioApplication`,
/// `AVCaptureDevice` and `UNUserNotificationCenter`; a fake in the tests and
/// in a UI-test launch, where a system prompt would stop the run).
@MainActor
public protocol RoomSetupPermissions: AnyObject {
    var micGranted: Bool { get }
    /// Asks for the microphone; `done(granted)` on the main actor.
    func requestMic(_ done: @escaping @MainActor (Bool) -> Void)
    /// Asks once for the resume notification (§3.2). A refusal changes
    /// nothing: the room screen's own line still says it.
    func requestNotifications()
    /// The phone has a camera at all (a Simulator has none).
    var cameraAvailable: Bool { get }
    var cameraGranted: Bool { get }
    func requestCamera(_ done: @escaping @MainActor (Bool) -> Void)
}

/// The way into room mode, one decision a screen
/// (`roommode/RoomSetupActivity.kt`, ROOMMODE-MAP §1):
///
/// 1. the explainer, read to its end before **Start room mode** works;
/// 2. the microphone (and the resume notification) asked for here;
/// 3. the room code: scanned or pasted, shown back (server, key, room name,
///    which can be changed), then **Become this room** — or, for a code
///    from "Add a satellite to the Kitchen" (`in=`), **Join the Kitchen**:
///    the name is then this phone's own ("Kitchen 2").
///
/// A link or a scan only fills the form: nothing becomes a room until the
/// person has read the explainer and pressed the buttons. The fourth screen —
/// the approval code — is the room screen itself.
///
/// A room kept on leaving ("Keep this room": its key and enrolment stay,
/// room mode off) is offered first (RM-06, 1.6.0; Android a128ef06): go back
/// to it with the same key (the microphone and the passcode are checked as
/// for a new one), use a new room code, or forget it (asked first). Before,
/// the kept room was never offered again, and coming back meant a new code
/// from the dashboard. A room code a link or a scan brought wins.
@MainActor
public final class RoomSetupModel: ObservableObject {

    public enum Step: Equatable, Sendable { case kept, explain, microphone, code }

    /// Where setup starts: a kept room is offered first, unless a link or a
    /// scan brought a room code (that code is what the person came with).
    public nonisolated static func firstStep(hasKept: Bool, payload: String?) -> Step {
        let brought = !(payload ?? "").trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        return hasKept && !brought ? .kept : .explain
    }

    @Published public private(set) var step: Step = .explain
    /// The room this phone kept when it last left room mode (its key is
    /// still here), or nil.
    @Published public private(set) var kept: KeptRoom?
    /// The kept room's "Forget this room" asks first.
    @Published public private(set) var askingForget = false
    /// Going back to the kept room: the microphone and the passcode are
    /// asked for as for a new one; the code step is skipped.
    @Published public private(set) var backToKept = false
    /// The explainer was scrolled to its end (the view reports it).
    @Published public var readToTheEnd = false
    /// Room mode may run here (``RoomLockRules``): re-read at every return,
    /// so setting a passcode in Settings lets the person straight on.
    @Published public private(set) var lockOK = true
    @Published public private(set) var micDenied = false
    /// The pasted or scanned text (trimmed as it changes, as Android's field).
    @Published public private(set) var text: String
    /// A room name typed here; nil while the code's own name stands.
    @Published public var editedName: String? = nil
    @Published public private(set) var problem: String? = nil
    @Published public private(set) var scanning = false

    private let lock: any RoomLockFacts
    private let permissions: any RoomSetupPermissions
    private let micRefusal: @MainActor () -> String?
    private let onBegin: @MainActor (RoomEnrolment) -> Bool
    private let onBackToKept: @MainActor () -> Bool
    private let onForgetKept: @MainActor () -> Void

    /// `onBegin` becomes the room (the app's scene switch: enrol, set active
    /// and running, swap to the room screen); false when the store would not
    /// keep the key. `kept`: the room this phone kept, offered first;
    /// `onBackToKept` turns room mode back on for it with its own key (false
    /// when the key is gone after all), `onForgetKept` deletes it.
    public init(
        payload: String?,
        lock: any RoomLockFacts,
        permissions: any RoomSetupPermissions,
        micRefusal: @escaping @MainActor () -> String?,
        kept: KeptRoom? = nil,
        onBackToKept: @escaping @MainActor () -> Bool = { false },
        onForgetKept: @escaping @MainActor () -> Void = {},
        onBegin: @escaping @MainActor (RoomEnrolment) -> Bool
    ) {
        text = (payload ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        self.lock = lock
        self.permissions = permissions
        self.micRefusal = micRefusal
        self.onBegin = onBegin
        self.onBackToKept = onBackToKept
        self.onForgetKept = onForgetKept
        self.kept = kept
        step = Self.firstStep(hasKept: kept != nil, payload: payload)
        refreshLock()
    }

    // MARK: - the kept room (RM-06)

    /// **Go back to the Kitchen**: the microphone (and the passcode) as for a
    /// new room, then room mode on with the same key.
    public func goBackToKept() {
        guard step == .kept, kept != nil else { return }
        problem = nil
        if let refusal = micRefusal() {
            problem = RoomModeStrings.micHeld(refusal)
            return
        }
        backToKept = true
        refreshLock()
        step = .microphone
        if permissions.micGranted { resumeKept() }
    }

    /// **Use a new room code**: the normal setup, from the explainer.
    public func useNewCode() {
        guard step == .kept else { return }
        backToKept = false
        problem = nil
        step = .explain
    }

    /// **Forget this room** (asks first).
    public func askForget() { askingForget = true }
    public func cancelForget() { askingForget = false }

    /// The confirmation's **Forget this room**: its key is deleted from this
    /// phone, and setup goes on as for a new room.
    public func forgetKept() {
        askingForget = false
        onForgetKept()
        kept = nil
        backToKept = false
        problem = nil
        step = .explain
    }

    /// Room mode on for the kept room, once the microphone is ours and the
    /// passcode rule allows it.
    private func resumeKept() {
        refreshLock()
        guard lockOK else { return }
        if let refusal = micRefusal() {
            problem = RoomModeStrings.micHeld(refusal)
            return
        }
        if !onBackToKept() {
            // The kept room's key is gone after all: a new code.
            kept = nil
            backToKept = false
            problem = RoomModeStrings.keptGone
            step = .explain
        }
    }

    // MARK: - steps

    public func refreshLock() {
        let ok = RoomLockRules.mayRun(holdsHouseholdToken: lock.holdsHouseholdToken, deviceSecure: lock.deviceSecure)
        if ok != lockOK { lockOK = ok }
    }

    /// **Start room mode**: only once the explainer was read to the end.
    public func start() {
        guard readToTheEnd, step == .explain else { return }
        backToKept = false
        refreshLock()
        step = .microphone
        if permissions.micGranted { step = .code }
    }

    /// **Allow**: the microphone, and the one notification, then the code.
    public func allowMic() {
        permissions.requestNotifications()
        permissions.requestMic { [weak self] granted in
            guard let self else { return }
            if granted || self.permissions.micGranted {
                self.micDenied = false
                if self.backToKept { self.resumeKept() } else { self.step = .code }
            } else {
                self.micDenied = true
            }
        }
    }

    // MARK: - the room code

    public func setText(_ value: String) {
        let trimmed = value.trimmingCharacters(in: .whitespacesAndNewlines)
        guard trimmed != text else { return }
        text = trimmed
        editedName = nil
        problem = nil
    }

    /// A `domovoi-room:` link opened while setup is showing fills the form.
    /// While the kept room is offered, the code the link brought wins: the
    /// normal setup, from the explainer.
    public func incoming(_ payload: String) {
        setText(payload)
        if step == .kept, !text.isEmpty {
            backToKept = false
            step = .explain
        }
    }

    public var parsed: RoomEnrolmentParse? {
        text.isEmpty ? nil : RoomEnrolmentParser.parse(text)
    }

    public var enrolment: RoomEnrolment? { parsed?.enrolment }

    /// Why the text is not a room code, in words.
    public var refusal: String? { parsed?.refusal?.words }

    /// The name in the field: the typed one, or the code's own.
    public var shownName: String { editedName ?? enrolment?.roomLabel ?? "" }

    /// A typed name is trimmed and held to the code's rules.
    public var nameRefusal: String? {
        guard editedName != nil else { return nil }
        return RoomEnrolmentParser.typedRoomName(shownName)?.words
    }

    private var label: String? {
        guard let e = enrolment else { return nil }
        return editedName != nil ? shownName.trimmingCharacters(in: .whitespacesAndNewlines) : e.roomLabel
    }

    public var roomID: String? {
        guard nameRefusal == nil, let label else { return nil }
        return RoomEnrolmentParser.roomID(for: label)
    }

    public var canBecome: Bool { roomID != nil }

    /// `in=` (1.5.0): the existing room the code says this phone joins, by
    /// name; nil: the phone becomes the room the code names. With it the
    /// name field is this phone's own ("Kitchen 2").
    public var joining: String? { enrolment?.inRoomName }

    /// "This phone will join the Kitchen." while ``joining``.
    public var joinLine: String? { joining.map(RoomStatusText.joinLine) }

    /// The name field's label: this phone's name when joining, else the room's.
    public var nameFieldLabel: String { joining == nil ? RoomModeStrings.roomName : RoomModeStrings.phoneName }

    /// The button: "Join the Kitchen", or "Become this room".
    public var confirmTitle: String { joining.map(RoomStatusText.joinButton) ?? RoomModeStrings.becomeThisRoom }

    public func scan() {
        problem = nil
        guard permissions.cameraAvailable else {
            problem = RoomModeStrings.noCamera
            return
        }
        if permissions.cameraGranted {
            scanning = true
            return
        }
        permissions.requestCamera { [weak self] ok in
            guard let self else { return }
            if ok { self.scanning = true } else { self.problem = RoomModeStrings.noCamera }
        }
    }

    public func scanned(_ code: String) {
        scanning = false
        setText(code)
    }

    public func stopScanning() { scanning = false }

    /// **Become this room.** Returns whether the phone is a room now.
    @discardableResult
    public func become() -> Bool {
        refreshLock()
        guard lockOK, let e = enrolment, let roomID, let label else { return false }
        if let refusal = micRefusal() {
            problem = RoomModeStrings.micHeld(refusal)
            return false
        }
        // The code's `in=` goes with it: the room this phone asks to join.
        let chosen = RoomEnrolment(
            coreURL: e.coreURL, fingerprint: e.fingerprint, roomID: roomID, roomLabel: label,
            inRoom: e.inRoom, inRoomName: e.inRoomName
        )
        guard onBegin(chosen) else {
            problem = RoomModeStrings.keyNotKept
            return false
        }
        return true
    }
}

/// The room a phone kept on leaving room mode ("Keep this room"): what setup
/// offers to go back to (RM-06). Android's `KeptRoom`.
public struct KeptRoom: Equatable, Sendable {
    /// The room's name, or nil when none is known (never its id).
    public let name: String?
    public init(name: String?) { self.name = name }

    /// The kept room, when `store` holds one: an enrolment and its key, and
    /// room mode off.
    public static func of(_ store: RoomStore) -> KeptRoom? {
        guard !store.active, let e = store.enrolment, store.pairingToken() != nil else { return nil }
        return KeptRoom(name: RoomStatusText.roomName(nil, kept: store.roomName, keptFor: store.roomNameRoom, label: e.roomLabel))
    }
}
