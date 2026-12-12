import Foundation
import XCTest
@testable import DomovoiKit

/// Close friends in Friend houses (1.6.0): the groups, the toggle and its
/// refusals, the one-time note, the 150-friend cap, and the on-demand check.
/// The words are the dashboard's, and the numbers are the server's.
final class CloseFriendsTests: XCTestCase {

    private let server = "http://192.168.1.20:6369"
    private static let bearer = "Bearer " + String(repeating: "a", count: 64)

    override func setUp() {
        super.setUp()
        StubURLProtocol.reset()
    }

    override func tearDown() {
        StubURLProtocol.reset()
        super.tearDown()
    }

    private func friend(_ id: String, close: Bool, online: Bool? = nil, seen: String? = nil) -> FhFriend {
        FhFriend(id: id, name: "House \(id)", house: String(repeating: "ab", count: 32), online: online, lastSeenAt: seen, close: close)
    }

    private func page(_ friends: [FhFriend], max: Int? = 8, count: Int? = nil, cap: Int? = 150, note: Bool = false) -> FhFriendsPage {
        FhFriendsPage(friends: friends, closeMax: max, friendCount: count ?? friends.count, friendMax: cap, closeNote: note)
    }

    // MARK: - groups and the full rule

    func testCloseFriendsComeFirstEachInTheServersOrder() {
        let list = [friend("a", close: false), friend("b", close: true), friend("c", close: false), friend("d", close: true)]
        let layout = fhCloseLayout(page(list))
        XCTAssertTrue(layout.grouped)
        XCTAssertEqual(["b", "d"], layout.closeFriends.map(\.id))
        XCTAssertEqual(["a", "c"], layout.others.map(\.id))
        XCTAssertEqual("Close friends (2 of 8)", layout.header)
        XCTAssertEqual("Friends", layout.friendsHeader)
        XCTAssertNil(layout.fullLine)
        XCTAssertNil(layout.noneYet)
        XCTAssertEqual("Make close friend", layout.toggle(for: list[0]))
        XCTAssertEqual("Not a close friend", layout.toggle(for: list[1]))
    }

    func testTheMaximumIsTheServersNotEight() {
        let list = (0..<3).map { friend("c\($0)", close: true) } + [friend("x", close: false)]
        let layout = fhCloseLayout(page(list, max: 3))
        XCTAssertEqual("Close friends (3 of 3)", layout.header)
        XCTAssertTrue(layout.full)
        XCTAssertEqual("Up to 3 close friends", layout.fullLine)
        XCTAssertEqual("Close friends (0 of 12)", fhCloseLayout(page([friend("x", close: false)], max: 12)).header)
        XCTAssertEqual("none yet", fhCloseLayout(page([friend("x", close: false)], max: 12)).noneYet)
    }

    func testAFullCloseGroupHidesMakeCloseButKeepsNotClose() {
        let list = (0..<8).map { friend("c\($0)", close: true) } + [friend("x", close: false)]
        let layout = fhCloseLayout(page(list))
        XCTAssertTrue(layout.full)
        XCTAssertEqual("Up to 8 close friends", layout.fullLine)
        XCTAssertNil(layout.toggle(for: list[8]), "Make close friend is hidden when full")
        XCTAssertEqual("Not a close friend", layout.toggle(for: list[0]))
        // One short of full: the button is back, and no "Up to" line.
        let seven = fhCloseLayout(page(Array(list.dropFirst())))
        XCTAssertFalse(seven.full)
        XCTAssertNil(seven.fullLine)
        XCTAssertEqual("Make close friend", seven.toggle(for: list[8]))
    }

    func testAnOlderHouseHasNoGroupsNoToggleAndNoCheck() {
        let list = [friend("a", close: false), friend("b", close: false)]
        for max in [nil, 0] as [Int?] {
            let layout = fhCloseLayout(page(list, max: max))
            XCTAssertFalse(layout.grouped)
            XCTAssertNil(layout.header)
            XCTAssertNil(layout.friendsHeader)
            XCTAssertNil(layout.noneYet)
            XCTAssertNil(layout.toggle(for: list[0]))
            XCTAssertFalse(layout.canCheck(list[0]))
            XCTAssertEqual(["a", "b"], layout.others.map(\.id))
            XCTAssertNil(fhCloseNote(page(list, max: max, note: true)))
        }
    }

    // MARK: - the note and the cap

    func testTheNoteIsOnlyThereWhenTheServerSaysSo() {
        let list = [friend("a", close: true)]
        XCTAssertNil(fhCloseNote(page(list, note: false)))
        XCTAssertEqual(
            "Domovoi now keeps an eye on up to 8 close friends: the ones you heard from most recently. You can change them.",
            fhCloseNote(page(list, note: true))
        )
        XCTAssertEqual("Got it", FhCloseWords.gotIt)
    }

    func testTheCapSentenceStandsInForTheAddControls() {
        let sentence = "This house has reached 150 friends, the most Domovoi supports. Remove a friend to add another."
        XCTAssertEqual(sentence, fhFriendCapSentence(page([], count: 150, cap: 150)))
        XCTAssertEqual(sentence, fhFriendCapSentence(page([], count: 151, cap: 150)))
        XCTAssertNil(fhFriendCapSentence(page([], count: 149, cap: 150)))
        XCTAssertNil(fhFriendCapSentence(page([], count: 5, cap: nil)))
        XCTAssertEqual(
            "This house has reached 20 friends, the most Domovoi supports. Remove a friend to add another.",
            fhFriendCapSentence(page([], count: 20, cap: 20))
        )
        XCTAssertEqual("That house has reached the most friends Domovoi supports.", FhCloseWords.requestToFullHouse)
    }

    func testAConflictShowsTheServersSentenceAsSent() {
        let detail = "You can have up to 8 close friends. Remove one first."
        let body = #"{"detail":"\#(detail)"}"#
        let error = DomovoiError.httpError(ApiFailure(status: 409, message: "409", body: body))
        XCTAssertEqual(detail, fhProblem("close", error))
        XCTAssertEqual("close failed (409)", fhProblem("close", DomovoiError.httpError(ApiFailure(status: 409, message: "409", body: ""))))
    }

    // MARK: - presence and the check

    func testPresenceWordsAreUnchangedAndCheckingComesFirst() {
        let now: Int64 = 1_800_000_000_000
        let a = friend("a", close: false, online: true)
        XCTAssertEqual("Online", fhPresenceLine(a, check: nil, nowMs: now))
        XCTAssertEqual("Not reached yet", fhPresenceLine(friend("a", close: false, online: false), check: nil, nowMs: now))
        XCTAssertEqual("Checking\u{2026}", fhPresenceLine(a, check: .checking, nowMs: now))
        XCTAssertEqual("Online", fhPresenceLine(friend("a", close: false, online: false), check: .done(FhCheck(online: true, checked: true)), nowMs: now))
        XCTAssertEqual(
            "Not reached yet",
            fhPresenceLine(a, check: .done(FhCheck(online: false, lastSeenAt: nil, checked: false)), nowMs: now)
        )
        XCTAssertNil(fhPresenceLine(friend("a", close: false), check: nil, nowMs: now))
    }

    // MARK: - against the fake dashboard

    private func sent(_ method: String, _ path: String) -> URLRequest? {
        StubURLProtocol.recorded.last { $0.httpMethod == method && $0.url?.path == path }
    }

    private func json(_ request: URLRequest?) -> [String: Any] {
        (request?.httpBody).flatMap { (try? JSONSerialization.jsonObject(with: $0)) as? [String: Any] } ?? [:]
    }

    private static func friends(close: [String] = ["f1"], others: [String] = ["f2"], note: Bool = false, extra: String = "") -> String {
        let all = close.map { ($0, true) } + others.map { ($0, false) }
        let rows = all.map { id, isClose in
            #"{"id":"\#(id)","name":"House \#(id)","house":"\#(String(repeating: "ab", count: 32))","online":false,"close":\#(isClose)}"#
        }.joined(separator: ",")
        return #"{"friends":[\#(rows)],"close_max":8,"friend_count":\#(all.count),"friend_max":150,"close_note":\#(note)\#(extra)}"#
    }

    /// The admin session behind the last ``zone(_:friendsBody:)``.
    @MainActor private var session: AdminSession?

    @MainActor
    private func zone(_ fh: FhHouse, friendsBody: String? = nil) async -> FriendHousesAdminModel {
        fh.answer("POST", "/api/auth/login", #"{"ok":true,"token":"\#(String(repeating: "a", count: 64))","idle_timeout_min":60}"#)
        fh.answer("GET", "/api/friend-houses/requests", #"{"requests":[]}"#)
        fh.answer("GET", "/api/friend-houses/blocked", #"{"blocked":[]}"#)
        fh.answer("GET", "/api/friend-houses/friends", friendsBody ?? Self.friends())
        let (container, _) = fhContainer(fh, server: server)
        let out = await container.admin.signIn(password: "right-password", label: "phone")
        XCTAssertEqual(.ok, out)
        session = container.admin
        let z = FriendHousesAdminModel(admin: container.admin)
        await z.load(viaAct: false)
        return z
    }

    @MainActor
    func testTheToggleSendsTheChoiceAsAdminAndReadsAgain() async throws {
        let fh = FhHouse()
        let z = await zone(fh)
        XCTAssertEqual(["f1"], z.layout.closeFriends.map(\.id))
        fh.answer("PUT", "/api/friend-houses/friends/f2/close", #"{"ok":true,"close":true}"#)
        fh.answer("GET", "/api/friend-houses/friends", Self.friends(close: ["f1", "f2"], others: []))
        let said = await z.setClose(try XCTUnwrap(z.friends.last), close: true)
        XCTAssertEqual("close friend", said)
        let put = sent("PUT", "/api/friend-houses/friends/f2/close")
        XCTAssertEqual(true, json(put)["close"] as? Bool)
        XCTAssertEqual(Self.bearer, put?.value(forHTTPHeaderField: "Authorization"))
        XCTAssertEqual(["f1", "f2"], z.layout.closeFriends.map(\.id))

        fh.answer("PUT", "/api/friend-houses/friends/f2/close", #"{"ok":true,"close":false}"#)
        let back = await z.setClose(try XCTUnwrap(z.friends.last), close: false)
        XCTAssertEqual("not a close friend now", back)
        XCTAssertEqual(false, json(sent("PUT", "/api/friend-houses/friends/f2/close"))["close"] as? Bool)
    }

    @MainActor
    func testAFullHouseRefusalIsTheServersSentenceAsSent() async throws {
        let fh = FhHouse()
        let z = await zone(fh)
        let detail = "You can have up to 8 close friends. Remove one first."
        fh.answer("PUT", "/api/friend-houses/friends/f2/close", #"{"detail":"\#(detail)"}"#, status: 409)
        let said = await z.setClose(try XCTUnwrap(z.friends.last), close: true)
        XCTAssertNil(said)
        XCTAssertEqual(detail, z.problem)
        // An unknown or inactive friend (404) says its own sentence too.
        fh.answer("PUT", "/api/friend-houses/friends/f2/close", #"{"detail":"No such friend."}"#, status: 404)
        _ = await z.setClose(try XCTUnwrap(z.friends.last), close: true)
        XCTAssertEqual("No such friend.", z.problem)
    }

    @MainActor
    func testTheNoteShowsThenGotItDismissesIt() async {
        let fh = FhHouse()
        let z = await zone(fh, friendsBody: Self.friends(note: true))
        XCTAssertNotNil(z.closeNote)
        fh.answer("POST", "/api/friend-houses/close-note/dismiss", #"{"ok":true}"#)
        fh.answer("GET", "/api/friend-houses/friends", Self.friends(note: false))
        await z.dismissCloseNote()
        XCTAssertEqual(Self.bearer, sent("POST", "/api/friend-houses/close-note/dismiss")?.value(forHTTPHeaderField: "Authorization"))
        XCTAssertNil(z.closeNote)
    }

    @MainActor
    func testTheCapSentenceReplacesAcceptingAtTheLimit() async {
        let fh = FhHouse()
        let full = #"{"friends":[],"close_max":8,"friend_count":150,"friend_max":150}"#
        let z = await zone(fh, friendsBody: full)
        XCTAssertEqual(FhCloseWords.friendCap(150), z.friendCap)
        // A refused accept (409) is the server's sentence, as sent.
        let sentence = FhCloseWords.friendCap(150)
        fh.answer("POST", "/api/friend-houses/requests/r1/accept", #"{"detail":"\#(sentence)"}"#, status: 409)
        let said = await z.accept(FhRequest(id: "r1"), name: "Smiths")
        XCTAssertNil(said)
        XCTAssertEqual(sentence, z.problem)
        let below = await zone(FhHouse())
        XCTAssertNil(below.friendCap)
    }

    @MainActor
    func testACheckShowsCheckingThenTheResultAndCancelsWithTheScreen() async throws {
        let fh = FhHouse()
        let z = await zone(fh)
        fh.answer("POST", "/api/friend-houses/friends/f2/check",
                  #"{"online":true,"last_seen_at":"2026-12-11T10:00:00+00:00","checked":true}"#)
        let other = try XCTUnwrap(z.friends.last)
        z.startCheck(other)
        XCTAssertEqual(.checking, z.checks["f2"])
        let now: Int64 = 1_800_000_000_000
        XCTAssertEqual("Checking\u{2026}", fhPresenceLine(other, check: z.checks["f2"], nowMs: now))
        await z.settled()
        XCTAssertEqual(.done(FhCheck(online: true, lastSeenAt: "2026-12-11T10:00:00+00:00", checked: true)), z.checks["f2"])
        XCTAssertEqual("Online", fhPresenceLine(other, check: z.checks["f2"], nowMs: now))
        let request = sent("POST", "/api/friend-houses/friends/f2/check")
        XCTAssertEqual(250, request?.timeoutInterval)
        XCTAssertNil(request?.value(forHTTPHeaderField: "Authorization"), "a household call, not an admin one")

        // Inside the ten-minute window: the current view, checked=false.
        fh.answer("POST", "/api/friend-houses/friends/f2/check", #"{"online":false,"last_seen_at":null,"checked":false}"#)
        z.startCheck(other)
        await z.settled()
        XCTAssertEqual(.done(FhCheck(online: false, lastSeenAt: nil, checked: false)), z.checks["f2"])
        XCTAssertEqual("Not reached yet", fhPresenceLine(other, check: z.checks["f2"], nowMs: now))

        // The screen goes away: nothing is left drawn.
        z.startCheck(other)
        z.cancelChecks()
        XCTAssertTrue(z.checks.isEmpty)
        await z.settled()
        XCTAssertTrue(z.checks.isEmpty)
    }

    @MainActor
    func testACloseFriendOrAnOlderHouseIsNeverChecked() async throws {
        let fh = FhHouse()
        let z = await zone(fh)
        z.startCheck(try XCTUnwrap(z.friends.first))
        XCTAssertTrue(z.checks.isEmpty, "a close friend is watched, not checked")
        let old = await zone(FhHouse(), friendsBody: #"{"friends":[{"id":"f9","name":"Old","house":"x"}]}"#)
        old.startCheck(try XCTUnwrap(old.friends.first))
        XCTAssertTrue(old.checks.isEmpty)
        XCTAssertNil(sent("POST", "/api/friend-houses/friends/f1/check"))
    }

    @MainActor
    func testAFailedCheckSaysWhyAndGoesBackToThePlainLine() async throws {
        let fh = FhHouse()
        let z = await zone(fh)
        fh.answer("POST", "/api/friend-houses/friends/f2/check", #"{"detail":"That friend is gone."}"#, status: 404)
        z.startCheck(try XCTUnwrap(z.friends.last))
        await z.settled()
        XCTAssertNil(z.checks["f2"])
        XCTAssertEqual("That friend is gone.", z.problem)
    }

    // MARK: - admin only

    @MainActor
    func testWithoutAdminNothingIsDrawnAndNothingIsSent() async throws {
        let fh = FhHouse()
        let z = await zone(fh)
        let friend = try XCTUnwrap(z.friends.last)
        XCTAssertTrue(z.layout.grouped)
        z.forget()
        session?.forget()
        XCTAssertFalse(z.layout.grouped)
        XCTAssertNil(z.closeNote)
        XCTAssertNil(z.friendCap)
        XCTAssertNil(z.layout.toggle(for: friend))
        let said = await z.setClose(friend, close: true)
        XCTAssertNil(said)
        XCTAssertNil(sent("PUT", "/api/friend-houses/friends/f2/close"))
        XCTAssertEqual(fhAdminOnly, z.problem)
        // The tab itself is only there with admin.
        XCTAssertEqual([.messages, .shared], fhTabsFor(.signedOut, sharedScreen: false))
        XCTAssertEqual(
            [.messages, .shared],
            fhTabsFor(.signedIn(server: server, idleUntilMs: nil, keptUntilMs: nil), sharedScreen: true)
        )
    }

    func testTheHouseholdScreensNeverTouchTheCloseRoutes() {
        var root = URL(fileURLWithPath: #filePath)
        for _ in 0..<6 { root = root.deletingLastPathComponent() }
        for file in [
            "ios/Domovoi/FriendHouses/FriendHousesScreenView.swift",
            "ios/Domovoi/FriendHouses/FriendHousesConversationView.swift",
            "ios/Domovoi/FriendHouses/FriendHousesListsViews.swift",
            "ios/Domovoi/FriendHouses/FriendHousesSharesViews.swift",
        ] {
            let text = (try? String(contentsOf: root.appendingPathComponent(file), encoding: .utf8)) ?? ""
            XCTAssertFalse(text.isEmpty, file)
            for gone in ["setClose", "dismissCloseNote", "FhCloseWords", "closeNote", "startCheck"] {
                XCTAssertFalse(text.contains(gone), "\(file): \(gone)")
            }
        }
    }

    func testThePathsOnlyTakeAFriendId() throws {
        XCTAssertEqual("/api/friend-houses/friends/f-1/close", try FhPaths.friendClose("f-1"))
        XCTAssertEqual("/api/friend-houses/friends/f-1/check", try FhPaths.friendCheck("f-1"))
        XCTAssertEqual("/api/friend-houses/close-note/dismiss", FhPaths.closeNoteDismiss)
        XCTAssertThrowsError(try FhPaths.friendClose("../x"))
        XCTAssertThrowsError(try FhPaths.friendCheck("a/b"))
    }
}
