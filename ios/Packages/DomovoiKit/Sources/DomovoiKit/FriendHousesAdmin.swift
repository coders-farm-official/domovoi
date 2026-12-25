import Foundation
import Observation

/// Friends and connections on the phone (1.5.0; design §1's Friend Houses
/// jobs): accept or decline a friend request, remove or block a friend,
/// unblock a house, and save a copy of or delete a conversation (a friend's
/// or a former friend's: owner decision, the admin tab only). Only while this phone holds admin (``AdminSession``): the
/// tab is not there otherwise (``fhTabsFor(_:sharedScreen:)``). Making or
/// adding friend files, this house's name, renaming, verifying and apps stay
/// on the dashboard (``FhAdminWords/onDashboard``).
///
/// The port of Android 3ac999df: `FhPaths`' admin half and
/// `FriendHousesAdminApi` (`FriendHousesApi.kt`), `fhTabsFor` and
/// `FhAdminWords` (`FriendHousesAdminZone.kt`). ``FriendHousesAdminModel`` is
/// that file's state, apart from the view. Every name and `last_error` came
/// from another house: the app shows them only through `FhPlainText`.

// MARK: - the routes

public extension FhPaths {

    static let requests = "\(status)/requests"
    static let blocked = "\(status)/blocked"

    /// A friend id or request id, checked; the refusal never repeats it.
    internal static func checkedId(_ value: String) throws(FhRefusal) -> String {
        guard isFriendId(value) else { throw FhRefusal.notAFriendId }
        return value
    }

    static func acceptRequest(_ id: String) throws(FhRefusal) -> String {
        let checked = try checkedId(id)
        return "\(requests)/\(checked)/accept"
    }

    static func declineRequest(_ id: String) throws(FhRefusal) -> String {
        let checked = try checkedId(id)
        return "\(requests)/\(checked)/decline"
    }

    /// `DELETE` removes the friend.
    static func friend(_ id: String) throws(FhRefusal) -> String {
        let checked = try checkedId(id)
        return "\(friends)/\(checked)"
    }

    static func blockFriend(_ id: String) throws(FhRefusal) -> String {
        let path = try friend(id)
        return "\(path)/block"
    }

    /// `DELETE` unblocks the house.
    static func blockedHouse(_ house: String) throws(FhRefusal) -> String {
        let checked = try checkedHouse(house)
        return "\(blocked)/\(checked)"
    }

    /// `DELETE` (admin security): every message with that house, gone.
    static func conversationWith(_ house: String) throws(FhRefusal) -> String {
        let checked = try checkedHouse(house)
        return "\(conversations)/\(checked)"
    }

    /// `GET` (admin security, read): every message with that house as a file
    /// (`domovoi-friend-houses-export-v1`).
    static func conversationFile(_ house: String) throws(FhRefusal) -> String {
        let path = try conversationWith(house)
        return "\(path)/export"
    }
}

// MARK: - what they read

/// A friend request (admin read): in `waiting` (for an admin here) or
/// `accepted` (still telling them); out `unsent` or `sent`. Names and
/// `last_error` came from another house.
public struct FhRequest: Equatable, Sendable, Decodable, Identifiable {
    public let id: String
    public let direction: String
    public let state: String
    public let theirName: String?
    public let name: String?
    public let code: String?
    public let trying: Bool?
    public let lastError: String?
    /// Server batch 7: already in the friends, but their house doesn't have
    /// the friendship yet. False from a house that doesn't send it.
    public let again: Bool
    /// Server batch 7: declining also removes them from the friends.
    public let unconfirmed: Bool

    public init(
        id: String = "", direction: String = "in", state: String = "", theirName: String? = nil,
        name: String? = nil, code: String? = nil, trying: Bool? = nil, lastError: String? = nil,
        again: Bool = false, unconfirmed: Bool = false
    ) {
        self.id = id
        self.direction = direction
        self.state = state
        self.theirName = theirName
        self.name = name
        self.code = code
        self.trying = trying
        self.lastError = lastError
        self.again = again
        self.unconfirmed = unconfirmed
    }

    enum CodingKeys: String, CodingKey {
        case id, direction, state, name, code, trying, again, unconfirmed
        case theirName = "their_name"
        case lastError = "last_error"
    }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.fhOptional(String.self, .id) ?? ""
        direction = c.fhOptional(String.self, .direction) ?? "in"
        state = c.fhOptional(String.self, .state) ?? ""
        theirName = c.fhOptional(String.self, .theirName)
        name = c.fhOptional(String.self, .name)
        code = c.fhOptional(String.self, .code)
        trying = c.fhOptional(Bool.self, .trying)
        lastError = c.fhOptional(String.self, .lastError)
        again = c.fhOptional(Bool.self, .again) ?? false
        unconfirmed = c.fhOptional(Bool.self, .unconfirmed) ?? false
    }

    /// Waiting here for an admin's yes or no.
    public var waitingHere: Bool { direction == "in" && state == "waiting" }
}

struct FhRequests: Decodable {
    let requests: [FhRequest]

    init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        requests = c.fhOptional([FhRequest].self, .requests) ?? []
    }

    enum CodingKeys: String, CodingKey { case requests }
}

public struct FhBlockedHouse: Equatable, Sendable, Decodable {
    public let house: String
    public let name: String?
    public let blockedAt: String?

    public init(house: String = "", name: String? = nil, blockedAt: String? = nil) {
        self.house = house
        self.name = name
        self.blockedAt = blockedAt
    }

    enum CodingKeys: String, CodingKey {
        case house, name
        case blockedAt = "blocked_at"
    }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        house = c.fhOptional(String.self, .house) ?? ""
        name = c.fhOptional(String.self, .name)
        blockedAt = c.fhOptional(String.self, .blockedAt)
    }
}

struct FhBlockedList: Decodable {
    let blocked: [FhBlockedHouse]

    init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        blocked = c.fhOptional([FhBlockedHouse].self, .blocked) ?? []
    }

    enum CodingKeys: String, CodingKey { case blocked }
}

/// What a block answered: the house is moving to a new address, and
/// `finishing` (server batch 7): it is blocked, the clean-up still runs.
public struct FhBlockReply: Equatable, Sendable {
    public let newAddress: Bool
    public let finishing: Bool

    public init(newAddress: Bool = false, finishing: Bool = false) {
        self.newAddress = newAddress
        self.finishing = finishing
    }
}

// MARK: - the client

/// The admin routes the phone uses (accept or decline a request, remove,
/// block, unblock), each through the phone's admin sign-in: `headers` and
/// `onlyTo` come from ``AdminSession/call(_:)`` or ``AdminSession/act(_:)``,
/// never stored here.
public struct FriendHousesAdminApi: Sendable {

    let client: DomovoiClient

    public init(client: DomovoiClient) {
        self.client = client
    }

    public func requests(headers: [String: String], onlyTo: String) async throws -> [FhRequest] {
        let data = try await client.raw(method: "GET", path: FhPaths.requests, headers: headers, onlyTo: onlyTo)
        return try DomovoiClient.decode(data, as: FhRequests.self).requests
    }

    public func blocked(headers: [String: String], onlyTo: String) async throws -> [FhBlockedHouse] {
        let data = try await client.raw(method: "GET", path: FhPaths.blocked, headers: headers, onlyTo: onlyTo)
        return try DomovoiClient.decode(data, as: FhBlockedList.self).blocked
    }

    /// Accept, with the name this house calls them.
    public func accept(_ id: String, name: String, headers: [String: String], onlyTo: String) async throws {
        let path = try FhPaths.acceptRequest(id)
        let body = try JSONEncoder().encode(["name": name.trimmingCharacters(in: .whitespacesAndNewlines)])
        _ = try await client.raw(method: "POST", path: path, body: body, headers: headers, onlyTo: onlyTo)
    }

    public func decline(_ id: String, headers: [String: String], onlyTo: String) async throws {
        let path = try FhPaths.declineRequest(id)
        _ = try await client.raw(method: "POST", path: path, body: DomovoiClient.emptyObject, headers: headers, onlyTo: onlyTo)
    }

    public func remove(friendId: String, headers: [String: String], onlyTo: String) async throws {
        let path = try FhPaths.friend(friendId)
        _ = try await client.raw(method: "DELETE", path: path, headers: headers, onlyTo: onlyTo)
    }

    /// Block: answers whether the house is moving to a new address, and
    /// whether the clean-up is still running. `house` (the hex key, server
    /// batch 7) lets the block land when the friend's row just went; a house
    /// before it ignores the extra field, as it does the dashboard's.
    public func block(
        friendId: String, house: String? = nil, keepMessages: Bool, newAddress: Bool,
        headers: [String: String], onlyTo: String
    ) async throws -> FhBlockReply {
        let path = try FhPaths.blockFriend(friendId)
        var fields: [String: Any] = ["keep_messages": keepMessages, "new_address": newAddress]
        if let house, FhPaths.isHouseKey(house) { fields["house"] = house }
        let body = try JSONSerialization.data(withJSONObject: fields)
        let data = try await client.raw(method: "POST", path: path, body: body, headers: headers, onlyTo: onlyTo)
        let reply = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
        return FhBlockReply(
            newAddress: reply?["new_address"] as? Bool == true, finishing: reply?["finishing"] as? Bool == true
        )
    }

    /// Dismiss every notice on the page (`DELETE /notice`, admin only: the
    /// server refuses the household's token).
    public func dismissNotices(headers: [String: String], onlyTo: String) async throws {
        _ = try await client.raw(method: "DELETE", path: FhPaths.notice, headers: headers, onlyTo: onlyTo)
    }

    public func unblock(_ house: String, headers: [String: String], onlyTo: String) async throws {
        let path = try FhPaths.blockedHouse(house)
        _ = try await client.raw(method: "DELETE", path: path, headers: headers, onlyTo: onlyTo)
    }

    /// A conversation as the server's file, as it sent it (Save a copy).
    public func conversationFile(_ house: String, headers: [String: String], onlyTo: String) async throws -> Data {
        let path = try FhPaths.conversationFile(house)
        return try await client.raw(method: "GET", path: path, headers: headers, onlyTo: onlyTo)
    }

    /// Delete every message with that house: how many went.
    public func deleteConversation(_ house: String, headers: [String: String], onlyTo: String) async throws -> Int {
        let path = try FhPaths.conversationWith(house)
        let data = try await client.raw(method: "DELETE", path: path, headers: headers, onlyTo: onlyTo)
        let reply = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
        return (reply?["deleted"] as? NSNumber)?.intValue ?? 0
    }
}

/// What stops accepting at the friend limit, or nil: a request from a house
/// already in the friends (`again`) adds nobody, so it is never stopped.
public func fhAcceptStop(_ r: FhRequest, cap: String?) -> String? {
    r.again ? nil : cap
}

// MARK: - the tabs and the words

/// The tabs this phone shows: the household's two, and the admin one while
/// this phone holds admin (signed in, or kept today) and is not a shared
/// screen. `fhTabsFor`.
public func fhTabsFor(_ admin: AdminSession.State, sharedScreen: Bool, shares: Bool = false) -> [FhTab] {
    var tabs: [FhTab] = [.messages, .shared]
    // Shares (1.6.0) after the lists, the dashboard's order, on a server
    // that has them.
    if shares { tabs.append(.shares) }
    if admin == .signedOut || sharedScreen { return tabs }
    return tabs + [.connections]
}

/// The admin tab's words (`FhAdminWords`), with the iPhone's Face ID where
/// Android says fingerprint or face.
public enum FhAdminWords {
    public static let sub = "Requests, friends and blocked houses, as admin on this phone."
    public static let onDashboard =
        "Making a friend file, adding a friend from their file, this house's name, renaming and checking codes are on the dashboard."
    public static let noRequests = "No requests waiting."
    public static let noFriends = "No friend houses yet."
    public static let unlock = "show with Face ID"

    public static let requestsTitle = "Requests"
    public static let friendsTitle = "Friends"
    public static let blockedTitle = "Blocked"
    public static let nameField = "what do you call them?"
    public static let accept = "accept"
    public static let decline = "decline"
    public static let remove = "remove"
    public static let block = "block"
    public static let unblock = "unblock"
    public static let cancel = "cancel"
    public static let friendsNow = "friends now"
    public static let declined = "request declined"
    public static let declineTitle = "Decline this request?"

    public static func incoming(_ r: FhRequest) -> String {
        "\(fhNonBlank(r.theirName) ?? "A house") (calls itself) wants to be friends"
    }

    public static func code(_ code: String) -> String {
        "Code \(code). Optional: call them and check they see the same code."
    }

    public static func outgoing(_ r: FhRequest) -> String {
        let who = fhNonBlank(r.name) ?? fhNonBlank(r.theirName) ?? "That house"
        return r.state == "unsent" ? "Asked \(who): not reached yet" : "Asked \(who): waiting for them to accept"
    }

    public static func accepted(_ r: FhRequest) -> String {
        "\(r.name ?? r.theirName ?? "A house"): accepted, telling them now"
    }

    public static func declineBody(_ r: FhRequest) -> String {
        let who = fhNonBlank(r.theirName) ?? "This house"
        if r.unconfirmed { return "\(who) is also removed from your friends: their house doesn’t have the friendship." }
        return "\(who) won’t become a friend of this house."
    }

    /// Beside a request from a house already in the friends (`again`).
    public static let againWords =
        "They’re already in your friends, but their house doesn’t have the friendship yet. Accept to complete it."

    public static func againLine(_ r: FhRequest) -> String? { r.again ? againWords : nil }

    /// A refused or failed send of ours (`unsent` or `sent`): the house's
    /// `last_error`, to show as plain text.
    public static func outgoingError(_ r: FhRequest) -> String? {
        guard r.direction == "out", r.state == "unsent" || r.state == "sent" else { return nil }
        return fhNonBlank(r.lastError)
    }

    /// Under a friend whose house hasn't confirmed the friendship yet.
    public static func unconfirmedLine(_ f: FhFriend) -> String? {
        f.unconfirmed
            ? "Still trying to reach them. If their house never confirms the friendship, they’ll be removed from your friends."
            : nil
    }

    public static let removeBody = "They won’t be able to reach this house any more. (Block also stops them asking again.)"

    public static func blockBody(_ name: String) -> String {
        "They’re removed and can’t ask to be friends again unless you unblock them."
    }

    public static let keepMessages = "Keep our messages with them"
    public static let newAddress =
        "Move this house to a new private address (recommended): the blocked house can’t even reach the door. "
        + "Your other friends are told the new address automatically; messages may take a few minutes to get through while it changes."

    public static func removeTitle(_ name: String) -> String { "Remove \(name)?" }
    public static func blockTitle(_ name: String) -> String { "Block \(name)?" }
    public static func unblockTitle(_ name: String) -> String { "Unblock \(name)?" }
    public static func removed(_ name: String) -> String { "\(name) removed" }
    public static func unblocked(_ name: String) -> String { "\(name) unblocked" }

    public static func blocked(_ name: String, moving: Bool, finishing: Bool = false) -> String {
        if finishing { return "\(name) is blocked · clean-up is still running" }
        return moving ? "\(name) is blocked · this house is moving to a new private address" : "\(name) is blocked"
    }

    public static func unblockBody(_ name: String) -> String {
        "Unblock \(name)? They aren’t friends again; they can ask with a new friend file."
    }

    /// A friend's or blocked house's name, or "this house".
    public static func houseName(_ name: String?) -> String { fhNonBlank(name) ?? "this house" }

    // MARK: a conversation: Save a copy, Delete (the dashboard's words)

    public static let saveCopy = "Save a copy"
    public static let saveFirst = "Save a copy first"
    public static let delete = "Delete"
    public static let deleteTitle = "Delete these messages?"
    public static let deleted = "messages deleted"
    public static let saved = "copy saved"
    public static let notSaved = "couldn't save the copy"
    public static let formerTitle = "Former friends"
    public static let formerSub = "Messages kept from houses that are no longer friends."

    public static func deleteBody(_ name: String) -> String {
        "Delete every message with \(name)? This can’t be undone. Save a copy first if you might need it."
    }
}

/// `takeIf { it.isNotBlank() }`.
/// A file name of safe characters only (the dashboard's `fhSafe`).
public func fhSafe(_ text: String?) -> String {
    let kept = (text ?? "").unicodeScalars.filter { c in
        (c >= "A" && c <= "Z") || (c >= "a" && c <= "z") || (c >= "0" && c <= "9") || " ._-".unicodeScalars.contains(c)
    }
    let collapsed = String(String.UnicodeScalarView(kept))
        .split(separator: " ", omittingEmptySubsequences: true).joined(separator: " ")
    return String(collapsed.prefix(60))
}

/// The saved copy's file name, as the dashboard names it (`fhExportName`):
/// `Friend Houses - <name> - YYYY-MM-DD.json`, on this phone's date.
public func fhExportName(_ name: String?, on day: Date, calendar: Calendar = .current) -> String {
    let c = calendar.dateComponents([.year, .month, .day], from: day)
    let date = String(format: "%04d-%02d-%02d", c.year ?? 0, c.month ?? 0, c.day ?? 0)
    let safe = fhSafe(name)
    return "Friend Houses - \(safe.isEmpty ? "friend" : safe) - \(date).json"
}

/// The conversations an admin can save or delete here: the friends' houses
/// that have messages, then the former friends' conversations (in the inbox
/// with no friend). Houses a URL can't name are left out.
public func fhConversationsByFriend(
    _ friends: [FhFriend], _ inbox: [FhConversation]
) -> (withMessages: Set<String>, former: [FhConversation]) {
    let named = inbox.filter { FhPaths.isHouseKey($0.house) }
    let friendHouses = Set(friends.map(\.house))
    let withMessages = Set(named.map(\.house).filter { friendHouses.contains($0) })
    let former = named.filter { $0.friendId == nil && !friendHouses.contains($0.house) }
    return (withMessages, former)
}

func fhNonBlank(_ text: String?) -> String? {
    guard let text, !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return nil }
    return text
}

// MARK: - the tab's state

/// The admin tab's state: requests, friends and blocked houses, and one
/// change at a time. `FriendsAndConnectionsTab`'s logic, apart from the view.
///
/// Signed in, ``load(viaAct:)`` reads at once through
/// ``AdminSession/call(_:)``; kept only, the "show with Face ID" tap reads
/// through ``AdminSession/act(_:)``. Every change goes through `act`.
@MainActor
@Observable
public final class FriendHousesAdminModel {

    /// Nil until a read with a session has landed.
    public private(set) var requests: [FhRequest]?
    public private(set) var friends: [FhFriend] = []
    /// The friends page whole: close friends, the cap and the one-time note.
    public private(set) var page = FhFriendsPage()
    /// Each friend's on-demand check, by friend id.
    public private(set) var checks: [String: FhCheckState] = [:]
    private var checkTasks: [String: Task<Void, Never>] = [:]
    public private(set) var blocked: [FhBlockedHouse] = []
    /// The inbox (household read), for which conversations can be saved or
    /// deleted here.
    public private(set) var conversations: [FhConversation] = []
    public private(set) var problem: String?
    public private(set) var busy = false
    /// Changes each time what is drawn belongs to another house (the phone
    /// moved servers, or admin lapsed). A question opened under one number
    /// sends nothing once it is another (``change(_:expecting:_:)``).
    public private(set) var generation = 0
    private var loadedServer: String?

    private let admin: AdminSession
    private let api: FriendHousesAdminApi
    private let household: FriendHousesApi

    /// With `personScope`, whose phone it is (or a shared screen) changing at
    /// the same house also ends what was read: nothing asked under the last
    /// person is sent for the next (the Photos pattern).
    public init(admin: AdminSession, personScope: PersonScope? = nil) {
        self.admin = admin
        api = FriendHousesAdminApi(client: admin.client)
        household = FriendHousesApi(client: admin.client)
        personScope?.observe(self, on: .person) { model in
            model.generation += 1
            model.forgetData()
        }
    }

    public func load(viaAct: Bool) async {
        let now = ServerCredentials.normalize(admin.client.baseURL)
        if let was = loadedServer, was != now {
            generation += 1
            forgetData()
        }
        loadedServer = now
        let api = api
        let read: @Sendable ([String: String], String) async throws -> ([FhRequest], [FhBlockedHouse]) = { h, srv in
            (try await api.requests(headers: h, onlyTo: srv), try await api.blocked(headers: h, onlyTo: srv))
        }
        do {
            let (r, b) = viaAct ? try await admin.act(read) : try await admin.call(read)
            requests = r
            blocked = b
            page = try await household.friendsPage()
            friends = page.friends
            conversations = (try? await household.inbox().conversations) ?? []
            problem = nil
        } catch is AdminSession.NotSignedIn {
            requests = nil
        } catch {
            problem = Self.problem("load", error)
        }
    }

    /// Admin lapsed from signed in (to kept, or out): nothing read with it
    /// stays drawn (R7-APP3-8). The next load reads it all again.
    public func forget() {
        generation += 1
        loadedServer = nil
        forgetData()
    }

    private func forgetData() {
        requests = nil
        friends = []
        page = FhFriendsPage()
        cancelChecks()
        blocked = []
        conversations = []
        problem = nil
    }

    /// The friends as the screen groups them.
    public var layout: FhCloseLayout { fhCloseLayout(page) }
    public var closeNote: String? { fhCloseNote(page) }
    /// Shown where accepting a friend would be, at the friend cap.
    public var friendCap: String? { fhFriendCapSentence(page) }

    /// Make a friend close or not. A refusal (409: full) is the server's
    /// sentence, in ``problem``.
    public func setClose(_ f: FhFriend, close: Bool) async -> String? {
        let id = f.id
        return await change("close") { api, h, srv in
            let now = try await api.setClose(friendId: id, close: close, headers: h, onlyTo: srv)
            return now ? FhCloseWords.madeClose : FhCloseWords.removedClose
        }
    }

    /// "Got it": clears the one-time note.
    public func dismissCloseNote() async {
        _ = await change("dismiss") { api, h, srv in
            try await api.dismissCloseNote(headers: h, onlyTo: srv)
            return ""
        }
    }

    /// Look at one friend's house now. The state is "Checking…" at once and
    /// the screen stays usable; only a friend who isn't close, on a house
    /// with close friends, can be checked. It can take minutes.
    public func startCheck(_ f: FhFriend) {
        let id = f.id
        guard layout.canCheck(f), checks[id] != .checking else { return }
        checks[id] = .checking
        let household = household
        checkTasks[id] = Task { @MainActor [self] in
            do {
                let result = try await household.check(friendId: id)
                if !Task.isCancelled { checks[id] = .done(result) }
            } catch {
                if !Task.isCancelled {
                    checks[id] = nil
                    problem = Self.problem("check", error)
                }
            }
            if !Task.isCancelled { checkTasks[id] = nil }
        }
    }

    /// Waits for every check started so far (the tests, mostly).
    public func settled() async {
        for task in Array(checkTasks.values) { await task.value }
    }

    /// The screen went away: end every check and drop their lines.
    public func cancelChecks() {
        for task in checkTasks.values { task.cancel() }
        checkTasks = [:]
        checks = [:]
    }

    /// One admin change, through ``AdminSession/act(_:)`` (Face ID first
    /// when needed): the toast it ends in, or nil when it didn't (the
    /// problem line says why). A change that went through reads again.
    public func change(
        _ action: String,
        expecting: Int? = nil,
        _ work: @escaping @Sendable (FriendHousesAdminApi, [String: String], String) async throws -> String
    ) async -> String? {
        // What was asked about belongs to the house it was read from: if the
        // phone is on another one now, nothing is sent.
        guard (expecting ?? generation) == generation,
              loadedServer == nil || loadedServer == ServerCredentials.normalize(admin.client.baseURL) else { return nil }
        busy = true
        problem = nil
        defer { busy = false }
        let api = api
        do {
            let said = try await admin.act { h, srv in try await work(api, h, srv) }
            await load(viaAct: false)
            return said
        } catch {
            problem = Self.problem(action, error)
            return nil
        }
    }

    public func accept(_ r: FhRequest, name: String, expecting: Int? = nil) async -> String? {
        let id = r.id
        return await change("accept", expecting: expecting) { api, h, srv in
            try await api.accept(id, name: name, headers: h, onlyTo: srv)
            return FhAdminWords.friendsNow
        }
    }

    public func decline(_ r: FhRequest, expecting: Int? = nil) async -> String? {
        let id = r.id
        return await change("decline", expecting: expecting) { api, h, srv in
            try await api.decline(id, headers: h, onlyTo: srv)
            return FhAdminWords.declined
        }
    }

    public func remove(_ f: FhFriend, expecting: Int? = nil) async -> String? {
        let id = f.id
        let name = FhAdminWords.houseName(f.name)
        return await change("remove", expecting: expecting) { api, h, srv in
            try await api.remove(friendId: id, headers: h, onlyTo: srv)
            return FhAdminWords.removed(name)
        }
    }

    public func block(_ f: FhFriend, keepMessages: Bool, newAddress: Bool, expecting: Int? = nil) async -> String? {
        let id = f.id
        let house = f.house
        let name = FhAdminWords.houseName(f.name)
        return await change("block", expecting: expecting) { api, h, srv in
            let reply = try await api.block(
                friendId: id, house: house, keepMessages: keepMessages, newAddress: newAddress, headers: h, onlyTo: srv
            )
            return FhAdminWords.blocked(name, moving: reply.newAddress, finishing: reply.finishing)
        }
    }

    public func unblock(_ b: FhBlockedHouse, expecting: Int? = nil) async -> String? {
        let house = b.house
        let name = FhAdminWords.houseName(b.name)
        return await change("unblock", expecting: expecting) { api, h, srv in
            try await api.unblock(house, headers: h, onlyTo: srv)
            return FhAdminWords.unblocked(name)
        }
    }

    /// Save a copy: the conversation's file, through ``AdminSession/act(_:)``
    /// (Face ID first when needed), or nil (the problem line says why).
    public func conversationFile(_ house: String) async -> Data? {
        busy = true
        problem = nil
        defer { busy = false }
        let api = api
        do {
            return try await admin.act { h, srv in try await api.conversationFile(house, headers: h, onlyTo: srv) }
        } catch {
            problem = Self.problem("save", error)
            return nil
        }
    }

    public func deleteConversation(_ house: String) async -> String? {
        await change("delete") { api, h, srv in
            _ = try await api.deleteConversation(house, headers: h, onlyTo: srv)
            return FhAdminWords.deleted
        }
    }

    /// Why it didn't work: a resume's reason, the admin-only sentence, or
    /// ``fhProblem(_:_:)``'s.
    static func problem(_ action: String, _ error: any Error) -> String {
        if let why = (error as? AdminSession.AdminUnavailable)?.reason { return why }
        if error is AdminSession.NotSignedIn { return fhAdminOnly }
        return fhProblem(action, error)
    }
}
