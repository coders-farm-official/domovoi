import Foundation
import Synchronization

/// The names a house says its code answers: `api_features` in
/// `GET /api/capabilities` (core's `domovoi/feature_flags.py`, PR #294).
///
/// A name means "this house's code answers this" — not "switched on", not
/// "has data". The list is **per house**: it is held with the address it was
/// read from, and a read for any other address says "unknown" and drops it
/// (a house switch, ``dropIfMoved()``).
///
/// ### Three answers, never two
///
/// ``has(_:)`` is `Bool?`:
///  - `true`: the house lists the name;
///  - `false`: the house lists names and this is not one of them;
///  - `nil`: **no list** (a 1.6.1 or older house, or a build from main made
///    before the list existed, or a manifest not read yet). The caller then
///    does what it did before the list: probe by error code, or presence-check
///    the field. A flag must never hide something that works on a house that
///    has no list.
public final class HouseFeatures: Sendable {
    public static let faceThumbs = "face_thumbs"
    public static let timelineSort = "timeline_sort"
    public static let faceSuggestions = "face_suggestions"
    /// "Chats follow the person" (V133): threads say `follows`, device rows
    /// `chats_follow`, the away chat list `person_id`.
    public static let chatsFollowPerson = "chats_follow_person"

    private struct State {
        var server: String?
        var list: Set<String>?
    }

    private let state = Mutex(State())
    private let current: @Sendable () -> String

    /// - Parameter server: the address the phone is talking to now.
    public init(server: @escaping @Sendable () -> String) {
        current = server
    }

    /// Record the list a house's manifest carried. `nil` (key missing or of
    /// the wrong type) is "no list". `server` is the address the manifest was
    /// **asked of**, captured before the await.
    public func set(_ list: [String]?, for server: String) {
        state.withLock {
            $0.server = server
            $0.list = list.map(Set.init)
        }
    }

    /// Whether the house lists `name`; nil when it has no list for this house.
    public func has(_ name: String) -> Bool? {
        let now = current()
        return state.withLock { s in
            guard s.server == now, let list = s.list else {
                if s.server != now { s = State() }
                return nil
            }
            return list.contains(name)
        }
    }

    /// Let go of a list that belongs to a house the phone has left.
    public func dropIfMoved() {
        let now = current()
        state.withLock { if $0.server != now { $0 = State() } }
    }

    /// Forget everything.
    public func reset() {
        state.withLock { $0 = State() }
    }
}
