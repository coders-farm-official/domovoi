import Foundation

/// Who this phone's requests are made as, right now: the key every cache
/// that depends on the asker is held under.
///
/// It has two parts (``PersonScope/Part``), because the house keys its data
/// two ways:
///
/// - **The device** (``Part/device``): the address and its pinned key, the
///   household token, this phone's id there and whether it presents its
///   device key, whether the server treats it as a shared screen, and
///   whether an admin grant rides along — for data the house keys by the
///   device alone.
/// - **The person** (``Part/person``): all of that plus whose phone it is
///   ("this is me", `devices.owner_person_id`). A private chat belongs to
///   the device AND its person (core-0133), so the chat lists, the open
///   conversation and away chat's state are keyed here. "Not me" or a claim
///   changes this and never the device id or the device key.
///
/// When a part moves, data read under its old value is the wrong-key class:
/// it must never be drawn under the new one, not even for the second a
/// refetch takes.
///
/// The token is kept as a hash for comparison only, never the token itself.
public struct PersonIdentity: Equatable, Sendable {
    /// The normalised active address.
    public let server: String
    /// The fingerprint of the key pinned for that address (a replaced
    /// machine at the same address is another house).
    public let pin: String?
    /// A process-local hash of the household token, or nil when unpaired.
    public let token: Int?
    /// This phone's id at the server (a started-over id included).
    public let deviceID: String?
    /// Whether this phone presents its device key there.
    public let deviceKeyHeld: Bool
    /// Whose phone this is there, as the server last said.
    public let personID: Int?
    /// Whether the server treats this phone as a shared screen.
    public let sharedScreen: Bool
    /// Whether an admin grant goes with the requests.
    public let admin: Bool
    /// How many times the house said this phone's owner moved
    /// (`device_owner_changed`) before the app had re-read who it is: the
    /// server already answers as the new owner, so the caches go then.
    public let ownerAnnouncements: Int

    public init(
        server: String = "",
        pin: String? = nil,
        token: String? = nil,
        deviceID: String? = nil,
        deviceKeyHeld: Bool = false,
        personID: Int? = nil,
        sharedScreen: Bool = false,
        admin: Bool = false,
        ownerAnnouncements: Int = 0
    ) {
        self.server = ServerCredentials.normalize(server)
        self.pin = pin
        self.token = token.map { value in
            var hasher = Hasher()
            hasher.combine(value)
            return hasher.finalize()
        }
        self.deviceID = deviceID
        self.deviceKeyHeld = deviceKeyHeld
        self.personID = personID
        self.sharedScreen = sharedScreen
        self.admin = admin
        self.ownerAnnouncements = ownerAnnouncements
    }

    /// Before anything is known.
    public static let nobody = PersonIdentity()

    /// Whether `other` is a different asker for data keyed by `part`.
    public func differs(from other: PersonIdentity, in part: PersonScope.Part) -> Bool {
        let device = server != other.server || pin != other.pin || token != other.token
            || deviceID != other.deviceID || deviceKeyHeld != other.deviceKeyHeld
            || sharedScreen != other.sharedScreen || admin != other.admin
        switch part {
        case .reader:
            // A lesser change at the same house: another asker there. The
            // house itself moving is the address key's (``ApiRead``'s server
            // sink), and an admin grant coming or going changes no read.
            return server == other.server && pin == other.pin
                && (token != other.token || deviceID != other.deviceID
                    || deviceKeyHeld != other.deviceKeyHeld || sharedScreen != other.sharedScreen)
        case .device:
            return device
        case .person:
            return device || personID != other.personID || ownerAnnouncements != other.ownerAnnouncements
        }
    }
}

/// The one place an identity change is announced, and the rule that goes
/// with it: **every cache keyed by the part that moved is cleared at once,
/// synchronously, in the same main-actor turn as the change**, before
/// SwiftUI can draw it again; then whatever was on screen reads again under
/// the new identity.
///
/// ``ShellModel`` is the only writer (``ShellModel/personIdentity``, pushed
/// from every path that can move it: a claim or "not me" from any screen, a
/// registration answer, a server switch, a forget, a token arriving or
/// going, a device key coming or going, the shared-screen answer and an
/// admin grant starting or ending, the house's `device_owner_changed`).
/// Models join with ``observe(_:on:_:)`` in their own initialisers, so being
/// built is what keys them, not somebody remembering a line in a view.
/// Keyed by the person: ``ApiRead/init(in:identity:eventTypes:clock:fetch:)``
/// with ``Part/person`` (the chat lists), ``ChatModel`` (home and away: its
/// conversation, search, share text, held away pictures, unsent away
/// messages and AI-off notice), ``ChatMoreModel`` (picture bytes included),
/// ``ChatMoreDraftModel``, ``ChatVideoModel`` and ``PeopleThisPhoneModel``'s
/// answers worked out for the previous owner. A change of owner also runs
/// the warned, blocking full refresh (``ShellModel/finishOwnerChange(changed:)``).
///
/// A request started under one identity and answering after the change is
/// dropped by its model, which takes ``epoch`` (or its own counter, bumped
/// by the sink) before the await and checks it after.
@MainActor
public final class PersonScope {

    /// Which part of ``PersonIdentity`` a cache is keyed by.
    public enum Part: Sendable {
        /// Every read keyed by its address alone (``ApiRead/init(in:eventTypes:clock:fetch:)``):
        /// moves when, at the same house, the household token, the device id,
        /// the device key or the shared-screen answer moves — as Android's
        /// `rememberApi` forgets what it holds on any identity change. Not
        /// with an admin grant, and not with "this is me" (a change of owner
        /// runs the full refresh, which rebuilds every screen).
        case reader
        /// Data the house keys by the device alone: moves with the address,
        /// token, device id, device key, shared screen or admin grant — never
        /// with "this is me".
        case device
        /// Person-scoped data: moves with any of those, and with whose phone
        /// it is.
        case person
    }

    /// Who the requests are made as now.
    public private(set) var current: PersonIdentity = .nobody

    /// Bumped on every change: a task takes it before its await and asks
    /// ``isCurrent(_:)`` after it.
    public private(set) var epoch = 0

    /// One model keyed here: whether it still lives, and what to run.
    private struct Sink {
        let part: Part
        let alive: @MainActor () -> Bool
        let fire: @MainActor () -> Void
    }

    private var sinks: [Sink] = []

    nonisolated public init() {}

    /// Whether a task that took ``epoch`` before its await still holds the
    /// identity it was started for.
    public func isCurrent(_ asked: Int) -> Bool { asked == epoch }

    /// Run `action` on `target`, synchronously, whenever `part` of the
    /// identity changes, for as long as `target` lives. Weak: a model that has
    /// gone is dropped, so nothing has to leave.
    public func observe<Target: AnyObject>(
        _ target: Target,
        on part: Part,
        _ action: @escaping @MainActor (Target) -> Void
    ) {
        prune()
        sinks.append(Sink(
            part: part,
            alive: { [weak target] in target != nil },
            fire: { [weak target] in if let target { action(target) } }
        ))
    }

    /// The identity may have moved. A real change bumps ``epoch`` and runs,
    /// before returning, every sink whose part moved; the same identity again
    /// does nothing (this is called from ``ShellModel/refresh()``, which runs
    /// once a second under the token-trouble countdown).
    @discardableResult
    public func update(_ next: PersonIdentity) -> Bool {
        guard next != current else { return false }
        let before = current
        current = next
        epoch += 1
        prune()
        // From a copy: a sink may build a model that observes in turn.
        for sink in sinks where next.differs(from: before, in: sink.part) { sink.fire() }
        return true
    }

    /// How many live models are keyed here, for a test.
    public var observerCount: Int {
        prune()
        return sinks.count
    }

    private func prune() {
        sinks.removeAll { !$0.alive() }
    }
}

/// What of the phone's owner is kept on disk keyed by server rather than by
/// person, and so goes when whose the phone is changes there (core-0133:
/// after "This is not me", nothing of the person may stay visible or cached
/// on the phone). Run by ``ShellModel/finishOwnerChange(changed:)``, behind
/// the blocking screen, after the claim has landed.
///
/// - The chats they pinned (``ChatPinBook``): a pin is that person's choice,
///   and a pinned shared chat would show it to the next person.
/// - The phone's places in audiobooks (``BookPositionStore``): one place per
///   book, not per listener, so it would show their listening to the next
///   person and be pushed into the next listener's server row.
///
/// Kept, and why (also in `ios/README.md`): the
/// listening-history outbox (``ListenOutbox``: each row names its listener
/// and is only ever sent, never shown), the phone's own on-device assistant
/// chats (``AssistantConversationStore``: the phone's, tied to no person;
/// deleted only when the person changing the owner says so,
/// ``ShellModel/asksAboutPhoneChats(to:)``), and the house's own per-device
/// answers.
public struct PersonLeftovers: Sendable {

    let pins: ChatPinBook?
    let books: BookPositionStore?

    public init(pins: ChatPinBook?, books: BookPositionStore?) {
        self.pins = pins
        self.books = books
    }

    /// The app's: the pins in `UserDefaults`, the places in Application
    /// Support (the same file ``AudiobooksModel`` uses).
    public static func app() -> PersonLeftovers {
        PersonLeftovers(
            pins: ChatPinBook(),
            books: BookPositionFile.inApplicationSupport().map { BookPositionStore(place: $0) }
        )
    }

    /// Forget what was kept for `server` (`books`: the same server as the
    /// audiobook places key it).
    public func forget(server: String, books bookServer: BookServerKey) {
        pins?.forget(server: server)
        books?.forget(server: bookServer)
    }
}

/// What the person answered about the phone's own chats when changing whose
/// the phone is (``ShellModel/asksAboutPhoneChats(to:)``). "Cancel" is not a
/// choice here: it stops the change before anything is asked of the house.
public enum PhoneChatsChoice: Sendable, Equatable {
    /// They stay as they are (also: not asked, there were none).
    case keep
    /// All of them are removed for good, once the change goes through.
    case delete
}
