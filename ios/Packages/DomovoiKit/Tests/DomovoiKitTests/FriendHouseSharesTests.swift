import Foundation
import XCTest
@testable import DomovoiKit

/// Photos and files between friend houses (1.6.0, P2 and P3) on the iPhone,
/// against a fake dashboard: the status's share count and notice (the
/// `unfriended` one included), the Shares tab and its cards' flags, Accept /
/// Decline / Later and the server's own refusals, "seen" once per set of
/// arrivals, the share notifications (the event's `text` only, by polling),
/// and the received marks in Photos and Files.
@MainActor
final class FriendHouseSharesTests: XCTestCase {

    private let server = "http://10.0.0.42:6369"
    private let idA = String(repeating: "a1", count: 16)
    private let idB = String(repeating: "b2", count: 16)

    override func setUp() {
        super.setUp()
        StubURLProtocol.reset()
    }

    override func tearDown() {
        StubURLProtocol.reset()
        super.tearDown()
    }

    private func share(_ id: String, _ extra: String) -> String {
        #"{"id":"\#(id)","direction":"in","purpose":"photos","friend_name":"The Smiths","state":"offered","item_count":3,"items_done":0,"text":"The Smiths offer 3 photos.","live":true,"new":false\#(extra)}"#
    }

    private func body(_ method: String, _ path: String) throws -> [String: Any] {
        let request = try XCTUnwrap(
            StubURLProtocol.recorded.last { $0.httpMethod == method && $0.url?.path == path },
            "no \(method) \(path) was made"
        )
        let data = request.httpBody ?? Data("{}".utf8)
        return try XCTUnwrap(try JSONSerialization.jsonObject(with: data) as? [String: Any])
    }

    // MARK: - the status

    func testTheStatusCarriesTheShareCountAndTheUnfriendedNotice() throws {
        let json = #"{"status":"on","unread":1,"shares_unread":{"offers":2,"arrived":1,"total":3},"notice":{"kind":"unfriended","text":"The Smiths removed you as a friend.","at":"2026-12-08T10:00:00+00:00"}}"#
        let status = try XCTUnwrap(FhGate.decide(code: 200, body: Data(json.utf8)).status)
        XCTAssertEqual(FhSharesUnread(offers: 2, arrived: 1, total: 3), status.sharesUnread)
        XCTAssertEqual("unfriended", status.notice?.kind)
        XCTAssertEqual("The Smiths removed you as a friend.", status.notice?.text)
    }

    func testAServerBeforeSharesHasNoCountNoTabAndABlankNoticeIsNone() throws {
        let json = #"{"status":"on","unread":0,"notice":{"kind":"x","text":"  "}}"#
        let status = try XCTUnwrap(FhGate.decide(code: 200, body: Data(json.utf8)).status)
        XCTAssertNil(status.sharesUnread)
        XCTAssertNil(status.notice)
        XCTAssertEqual([.messages, .shared], fhTabsFor(.signedOut, sharedScreen: false, shares: false))
        XCTAssertEqual([.messages, .shared, .shares], fhTabsFor(.signedOut, sharedScreen: false, shares: true))
        XCTAssertEqual("shares", FhTab.shares.label)
    }

    func testTheBadgeCountsSharesToLookAtBesideMessages() {
        let fh = FhHouse()
        let (container, _) = fhContainer(fh, server: server)
        let gate = FriendHousesGate(container: container)
        gate.note(server, .shown(FhStatus(status: "on", unread: 1, sharesUnread: FhSharesUnread(offers: 2, arrived: 0))))
        XCTAssertEqual(3, gate.badge(server))
        XCTAssertEqual(2, gate.sharesWaiting(server))
        gate.note(server, .shown(FhStatus(status: "on", unread: 0)))
        XCTAssertNil(gate.badge(server))
        XCTAssertEqual(0, gate.sharesWaiting(server))
    }

    func testUnreadReadsTheSharesCountToo() async {
        let fh = FhHouse()
        let (container, _) = fhContainer(fh, server: server)
        fh.answer("GET", "/api/friend-houses/unread", #"{"unread":2,"shares":4}"#)
        let counts = await FriendHousesApi(client: container.client).unreadCounts(server: server)
        XCTAssertEqual(.count(2), counts.messages)
        XCTAssertEqual(4, counts.shares)
    }

    func testDismissingTheNoticeDeletesItAndReadsTheStatusAgain() async {
        let fh = FhHouse()
        let (container, _) = fhContainer(fh, server: server)
        fh.answer("DELETE", "/api/friend-houses/notice", "{}")
        let model = FriendHousesModel(container: container, gate: FriendHousesGate(container: container))
        await model.dismissNotice()
        XCTAssertEqual(1, fh.count("DELETE /api/friend-houses/notice"))
        XCTAssertNil(model.toast)
    }

    // MARK: - a share's flags

    func testAShareDecodesItsFlagsAndDropsARowWithABadId() throws {
        let json = #"{"shares":[\#(share(idA, #","needs_sender_ok":true,"can_allow_sender":true,"sender_question":"Allow Sam at The Smiths to send?","can_answer":true,"data_cap_line":"This uses about 6% of what's left this month.","album":"Camping","album_name":"Camping","default_album_name":"Camping (The Smiths)""#)),\#(share("../../x", ""))]}"#
        let rows = try JSONDecoder().decode(FhSharesBody.self, from: Data(json.utf8)).shares
        XCTAssertEqual(1, rows.count, "a row whose id isn't 32 hex never reaches a path")
        let s = try XCTUnwrap(rows.first)
        XCTAssertTrue(s.canAnswer)
        XCTAssertFalse(s.acceptable(allowSender: false), "a new sender waits for the admin's tick")
        XCTAssertTrue(s.acceptable(allowSender: true))
        XCTAssertEqual("This uses about 6% of what's left this month.", s.dataCapLine)
        XCTAssertEqual("From The Smiths \u{00B7} Camping", FhShareWords.heading(s))
        XCTAssertNil(s.progress, "an offer isn't moving")
        let moving = FhShare(id: idA, state: "moving", itemCount: 40, itemsDone: 12)
        XCTAssertEqual(12, moving.progress?.done)
        XCTAssertEqual("12 of 40 photos moved", FhShareWords.moved(12, 40, files: false))
    }

    func testWithoutTheRightToAllowTheSenderAcceptStaysOff() {
        let s = FhShare(id: idA, canAnswer: true, canAllowSender: false, needsSenderOk: true, senderQuestion: "Allow?")
        XCTAssertFalse(s.acceptable(allowSender: true))
    }

    // MARK: - the Shares tab

    private func sharesModel(_ fh: FhHouse) -> FhSharesModel {
        let (container, store) = fhContainer(fh, server: server)
        return FhSharesModel(api: FriendHousesApi(client: container.client), active: { store.serverURL })
    }

    func testReadingWhileLookingMarksTheNewArrivalsSeenOnce() async throws {
        let fh = FhHouse()
        let model = sharesModel(fh)
        let arrived = #"{"id":"\#(idA)","direction":"in","purpose":"photos","friend_name":"The Smiths","state":"done","item_count":3,"items_done":3,"text":"3 photos arrived.","live":false,"new":true}"#
        fh.answer("GET", "/api/friend-houses/shares", #"{"shares":[\#(arrived),\#(share(idB, #","can_answer":true"#))]}"#)
        fh.answer("POST", "/api/friend-houses/shares/seen", "{}")
        await model.read(server, look: false)
        XCTAssertEqual(0, fh.count("POST /api/friend-houses/shares/seen"), "nobody looked yet")
        XCTAssertEqual([idB], model.waiting.map(\.id))
        XCTAssertEqual([idA], model.rest.map(\.id))
        await model.read(server, look: true)
        XCTAssertEqual(1, fh.count("POST /api/friend-houses/shares/seen"))
        XCTAssertEqual([idA], try body("POST", "/api/friend-houses/shares/seen")["ids"] as? [String])
        await model.read(server, look: true)
        XCTAssertEqual(1, fh.count("POST /api/friend-houses/shares/seen"), "the same arrivals are seen once")
    }

    func testAcceptSendsTheAlbumNameAndTheSenderTickThenReadsAgain() async throws {
        let fh = FhHouse()
        let model = sharesModel(fh)
        let offer = share(idA, #","can_answer":true,"needs_sender_ok":true,"can_allow_sender":true,"album":"Camping""#)
        fh.answer("GET", "/api/friend-houses/shares", #"{"shares":[\#(offer)]}"#)
        fh.answer("POST", "/api/friend-houses/shares/\(idA)/accept", #"{"id":"\#(idA)","state":"accepted"}"#)
        await model.read(server, look: false)
        let s = try XCTUnwrap(model.list?.value?.first)
        await model.accept(s, albumName: "Camping here", allowSender: true)
        let sent = try body("POST", "/api/friend-houses/shares/\(idA)/accept")
        XCTAssertEqual("Camping here", sent["album_name"] as? String)
        XCTAssertEqual(true, sent["allow_sender"] as? Bool)
        XCTAssertEqual(2, fh.count("GET /api/friend-houses/shares"))
        XCTAssertEqual(FhShareWords.accepted, model.takeToast())
    }

    func testARefusalShowsTheServersSentenceOnTheCard() async throws {
        let fh = FhHouse()
        let model = sharesModel(fh)
        fh.answer("GET", "/api/friend-houses/shares", #"{"shares":[\#(share(idA, #","can_answer":true"#))]}"#)
        let said = "Only an adult on their own phone or browser, or an admin, can answer a share."
        fh.answer("POST", "/api/friend-houses/shares/\(idA)/decline", #"{"detail":"\#(said)"}"#, status: 403)
        await model.read(server, look: false)
        let s = try XCTUnwrap(model.list?.value?.first)
        await model.decline(s)
        XCTAssertEqual(said, model.said[idA])
        XCTAssertFalse(model.busy.contains(idA))
    }

    func testLaterAsksTheServerAndSaysItWaits() async throws {
        let fh = FhHouse()
        let model = sharesModel(fh)
        fh.answer("GET", "/api/friend-houses/shares", #"{"shares":[\#(share(idA, #","can_answer":true"#))]}"#)
        fh.answer("POST", "/api/friend-houses/shares/\(idA)/later", #"{"id":"\#(idA)","state":"offered"}"#)
        await model.read(server, look: false)
        let s = try XCTUnwrap(model.list?.value?.first)
        await model.later(s)
        XCTAssertEqual(1, fh.count("POST /api/friend-houses/shares/\(idA)/later"))
        XCTAssertEqual(FhShareWords.laterSaid, model.said[idA])
    }

    func testCancelOnlyWhereTheServerSaysSo() async {
        let fh = FhHouse()
        let model = sharesModel(fh)
        fh.answer("GET", "/api/friend-houses/shares", #"{"shares":[]}"#)
        await model.read(server, look: false)
        await model.cancel(FhShare(id: idA, direction: "out", canCancel: false))
        XCTAssertEqual(0, fh.count("POST /api/friend-houses/shares/\(idA)/cancel"))
    }

    func testAFilesOffersDetailsAreReadOnce() async throws {
        let fh = FhHouse()
        let model = sharesModel(fh)
        fh.answer("GET", "/api/friend-houses/shares", #"{"shares":[]}"#)
        fh.answer("GET", "/api/friend-houses/shares/\(idA)", #"{"id":"\#(idA)","items":[{"index":0,"name":"setup.exe","type":"exe","size":2048,"flag_text":"A program"}],"saved_to":"Saved to: Documents → From The Smiths","free_after":"Free here after it arrives: 40 GB"}"#)
        await model.read(server, look: false)
        await model.loadDetail(idA)
        await model.loadDetail(idA)
        XCTAssertEqual(1, fh.count("GET /api/friend-houses/shares/\(idA)"))
        let d = try XCTUnwrap(model.details[idA]?.value)
        XCTAssertEqual("setup.exe \u{00B7} program \u{00B7} 2 KB", FhShareWords.item(d.items[0]))
        XCTAssertEqual("A program", FhShareWords.itemFlag(d.items[0]), "the flag is its own (bold) line")
        XCTAssertEqual("Saved to: Documents → From The Smiths", d.savedTo)
    }

    // MARK: - the share notifications

    private final class Sink: FhSink, @unchecked Sendable {
        private let lock = NSLock()
        private var _shares: [(String, String)] = []
        private var _withdrawn: [String] = []
        var shares: [(String, String)] { lock.withLock { _shares } }
        var withdrawn: [String] { lock.withLock { _withdrawn } }
        func canPost() async -> Bool { true }
        func post(serverKey: String, note: FhNote) async {}
        func withdraw(serverKey: String, house: String) async {}
        func withdrawAll() async {}
        func postShare(serverKey: String, id: String, text: String) async { lock.withLock { _shares.append((id, text)) } }
        func withdrawShare(serverKey: String, id: String) async { lock.withLock { _withdrawn.append(id) } }
    }

    private final class Store: FhSeenStore, @unchecked Sendable {
        private let lock = NSLock()
        private var map: [String: FhSeen] = [:]
        func read(serverKey: String) -> FhSeen? { lock.withLock { map[serverKey] } }
        func write(serverKey: String, seen: FhSeen) { lock.withLock { map[serverKey] = seen } }
    }

    private func status(_ total: Int?) -> FhAvailability {
        let shares = total.map { #","shares_unread":{"offers":\#($0),"arrived":0,"total":\#($0)}"# } ?? ""
        return FhGate.decide(code: 200, body: Data(#"{"status":"on","unread":0\#(shares)}"#.utf8))
    }

    private func events(_ fh: FhHouse, _ rows: [(String, String, String)], purpose: String = "photos") {
        let body = rows.map { #"{"kind":"\#($0.0)","id":"\#($0.1)","friend_id":"fsmiths","friend_name":"The Smiths","purpose":"\#(purpose)","text":\#(FhHouse.quoted($0.2))}"# }
        fh.answer("GET", "/api/friend-houses/shares/events", #"{"events":[\#(body.joined(separator: ","))],"unread":{}}"#)
    }

    /// The Smiths' alert level, set by an admin (`read` unless a test says).
    private func level(_ fh: FhHouse, _ alert: String) {
        fh.answer("GET", "/api/friend-houses/friends", #"{"friends":[{"id":"fsmiths","name":"The Smiths","house":"\#(String(repeating: "ab", count: 32))","alert":"\#(alert)"}]}"#)
    }

    private func alertsFor(_ fh: FhHouse, _ sink: Sink, _ store: Store = Store()) -> FriendHouseAlerts {
        let (container, _) = fhContainer(fh, server: server)
        return FriendHouseAlerts(api: FriendHousesApi(client: container.client), store: store, sink: sink,
                                 serverKey: { _ in "k" })
    }

    func testShareNotificationsSayTheEventsTextOnlyAndOncePerEvent() async {
        let fh = FhHouse()
        let (container, _) = fhContainer(fh, server: server)
        let sink = Sink()
        let store = Store()
        let alerts = FriendHouseAlerts(api: FriendHousesApi(client: container.client), store: store, sink: sink,
                                       serverKey: { _ in "k" })
        level(fh, "read")
        events(fh, [("share_offer", idA, "old offer")])
        let first = await alerts.afterStatus(status(1), server: server)
        XCTAssertEqual(.baseline, first, "what was there before is not news")
        XCTAssertTrue(sink.shares.isEmpty)

        events(fh, [("share_offer", idA, "old offer"), ("share_offer", idB, "The Smiths offer 3 photos.\u{202E}\nok")])
        let second = await alerts.afterStatus(status(2), server: server)
        XCTAssertEqual(.notified, second)
        XCTAssertEqual(1, sink.shares.count)
        XCTAssertEqual(idB, sink.shares.first?.0)
        XCTAssertEqual("The Smiths offer 3 photos. ok", sink.shares.first?.1, "the text, cleaned, nothing added")

        let third = await alerts.afterStatus(status(2), server: server)
        XCTAssertEqual(.quiet, third)
        XCTAssertEqual(1, sink.shares.count, "the same events: nothing new")

        // idA answered elsewhere, idB arrived: its arrival is news, idA goes.
        events(fh, [("share_arrived", idB, "3 photos arrived from The Smiths.")])
        _ = await alerts.afterStatus(status(1), server: server)
        XCTAssertEqual(2, sink.shares.count)
        XCTAssertEqual("3 photos arrived from The Smiths.", sink.shares.last?.1)
        XCTAssertEqual([idA], sink.withdrawn)

        _ = await alerts.afterStatus(status(0), server: server)
        XCTAssertEqual([idA, idB], sink.withdrawn, "nothing left to look at: every share note goes")
    }

    func testAShareNotificationFollowsTheFriendsAlertLevel() async {
        for (alert, said) in [("inbox", nil), ("sender", "An offer of photos from The Smiths"), ("read", "Sam at The Smiths wants to share 3 photos"),
                              ("loud", nil)] as [(String, String?)] {
            let fh = FhHouse()
            let sink = Sink()
            let store = Store()
            store.write(serverKey: "k", seen: FhSeen(shares: 0))
            let alerts = alertsFor(fh, sink, store)
            level(fh, alert)
            events(fh, [("share_offer", idA, "Sam at The Smiths wants to share 3 photos")])
            _ = await alerts.afterStatus(status(1), server: server)
            XCTAssertEqual(said, sink.shares.first?.1, "level \(alert)")
            XCTAssertEqual(said == nil ? 0 : 1, sink.shares.count, "level \(alert)")
            XCTAssertEqual(["o" + idA], store.read(serverKey: "k")?.shareKeys, "dealt with, even when quiet")
        }
        XCTAssertEqual("Files from The Smiths arrived",
                       FhNotify.shareNote(FhShareEvent(kind: "share_arrived", id: idA, text: "x", friendName: "The Smiths",
                                                       purpose: "files"), alert: "sender"))
        XCTAssertEqual("An offer of photos from The Smiths",
                       FhNotify.shareNote(FhShareEvent(kind: "share_offer", id: idA, text: "x", friendName: "The Smiths"),
                                          alert: "sender"), "no purpose: photos")
        XCTAssertNil(FhNotify.shareNote(FhShareEvent(kind: "share_offer", id: idA, text: "x"), alert: nil),
                     "not a friend now: nothing")
    }

    func testSharesAreFollowedByIdAndStateNotByTheCount() async {
        let fh = FhHouse()
        let sink = Sink()
        let store = Store()
        store.write(serverKey: "k", seen: FhSeen(shares: 0))
        let alerts = alertsFor(fh, sink, store)
        level(fh, "read")

        events(fh, [("share_offer", idA, "Sam at The Smiths wants to share 3 photos")])
        let tick1 = await alerts.afterStatus(status(1), server: server)
        XCTAssertEqual(.notified, tick1)

        // Accepted and arrived between two checks: the count is 1 again, and
        // the arrival takes the offer's slot (the same id), nothing withdrawn.
        events(fh, [("share_arrived", idA, "3 photos from The Smiths arrived")])
        let tick2 = await alerts.afterStatus(status(1), server: server)
        XCTAssertEqual(.notified, tick2)
        XCTAssertEqual([idA, idA], sink.shares.map(\.0))
        XCTAssertEqual("3 photos from The Smiths arrived", sink.shares.last?.1)
        XCTAssertEqual([], sink.withdrawn)

        // Seen on the dashboard while a new offer came: still 1, and both
        // changes are seen.
        events(fh, [("share_offer", idB, "Sam at The Smiths wants to share 1 photo")])
        let tick3 = await alerts.afterStatus(status(1), server: server)
        XCTAssertEqual(.notified, tick3)
        XCTAssertEqual(idB, sink.shares.last?.0)
        XCTAssertEqual([idA], sink.withdrawn)

        // Declined elsewhere: its note goes.
        events(fh, [])
        _ = await alerts.afterStatus(status(0), server: server)
        XCTAssertEqual([idA, idB], sink.withdrawn)
    }

    func testAQuietLevelStillTakesBackTheOffersNoteWhenItArrives() async {
        let fh = FhHouse()
        let sink = Sink()
        let store = Store()
        store.write(serverKey: "k", seen: FhSeen(shares: 1, shareKeys: ["o" + idA]))
        let alerts = alertsFor(fh, sink, store)
        level(fh, "inbox")
        events(fh, [("share_arrived", idA, "3 photos from The Smiths arrived")])
        _ = await alerts.afterStatus(status(1), server: server)
        XCTAssertTrue(sink.shares.isEmpty)
        XCTAssertEqual([idA], sink.withdrawn)
    }

    func testTheUnreadReadsSharesCountStandsInForAStatusWithout() async {
        let fh = FhHouse()
        let (container, _) = fhContainer(fh, server: server)
        let sink = Sink()
        let store = Store()
        store.write(serverKey: "k", seen: FhSeen(shares: 0))
        let alerts = FriendHouseAlerts(api: FriendHousesApi(client: container.client), store: store, sink: sink,
                                       serverKey: { _ in "k" })
        level(fh, "read")
        events(fh, [("share_offer", idA, "An offer.")])
        _ = await alerts.afterStatus(status(nil), server: server)
        XCTAssertTrue(sink.shares.isEmpty, "no count at all: nothing asked")
        _ = await alerts.afterStatus(status(nil), server: server, shares: 1)
        XCTAssertEqual(1, sink.shares.count)
    }

    func testASeenBlobFromBeforeSharesStillReads() throws {
        let old = Data(#"{"k":{"unread":3,"lastIds":{"ab":5}}}"#.utf8)
        let map = try JSONDecoder().decode([String: FhSeen].self, from: old)
        XCTAssertEqual(3, map["k"]?.unread)
        XCTAssertNil(map["k"]?.shares)
        XCTAssertEqual([], map["k"]?.shareKeys)
        XCTAssertTrue(FhSeen.isShareKey("o" + idA))
        XCTAssertFalse(FhSeen.isShareKey("x" + idA))
        XCTAssertEqual("friend_house:k:share:\(idA)", fhShareNoteIdentifier(serverKey: "k", id: idA))
        XCTAssertTrue(fhShareNoteIdentifier(serverKey: "k", id: idA).hasPrefix(FhNotificationSink.identifierPrefix))
    }

    // MARK: - Photos and Files

    func testAnAlbumThatFollowsAFriendsSaysWhere() throws {
        let json = #"{"albums":[{"id":4,"name":"Camping","count":3,"follows":{"friend_name":"The Smiths","their_title":"Lake trip"},"shared_with":[]},{"id":5,"name":"Ours","count":1,"shared_with":["The Smiths"]}]}"#
        let albums = try JSONDecoder().decode(PhotoAlbums.self, from: Data(json.utf8)).albums
        XCTAssertEqual("3 photos · From The Smiths", PhotosOrganizeRules.albumLine(albums[0]))
        XCTAssertEqual("Follows The Smiths’s album. The Smiths calls it Lake trip. Photos come from them.",
                       PhotosOrganizeRules.followsLine(try XCTUnwrap(albums[0].follows)))
        XCTAssertEqual(["The Smiths"], albums[1].sharedWith)
        XCTAssertEqual("1 photo", PhotosOrganizeRules.albumLine(albums[1]))
    }

    func testAReceivedPhotoSaysWhoSentIt() throws {
        let json = #"{"id":9,"albums":[],"received":{"friend_name":"The Smiths","can_copy":true}}"#
        let answer = try JSONDecoder().decode(ItemAlbumsAnswer.self, from: Data(json.utf8))
        XCTAssertEqual(PhotoReceived(friendName: "The Smiths", canCopy: true), answer.received)
        XCTAssertEqual("From The Smiths", PhotosOrganizeRules.fromFriend("The Smiths"))
        let own = try JSONDecoder().decode(ItemAlbumsAnswer.self, from: Data(#"{"albums":[],"received":null}"#.utf8))
        XCTAssertNil(own.received)
    }

    func testAPhotoSendGoesOnlyToAFriendWithTheNoticeTicked() async throws {
        let fh = FhHouse()
        let (container, _) = fhContainer(fh, server: server)
        fh.answer("POST", "/api/photos/share-preview", #"{"count":1,"left_out":[],"estimate_bytes":{"smaller":1048576,"full":5242880},"what_leaves":"The photo leaves the house.","notice":"I may share these.","responsible":"You are responsible."}"#)
        fh.answer("POST", "/api/photos/send-to-friend", #"{"count":1,"checking":0,"left_out":[]}"#)
        let available = FhSharesAvailable(canShare: true, friends: [FhShareFriend(id: "fsmiths", name: "The Smiths")])
        let send = FhPhotoSendModel(itemIds: [9], available: available, api: FriendHousesApi(client: container.client), server: server)
        await send.refresh()
        XCTAssertEqual("1 photo, about 1 MB.", PhotosOrganizeRules.sendCount(1, bytes: send.estimate))
        XCTAssertFalse(send.canSend, "the notice is not ticked")
        send.noticeTicked = true
        let said = await send.send()
        XCTAssertEqual("Sent: 1 photo.", said)
        let sent = try body("POST", "/api/photos/send-to-friend")
        XCTAssertEqual("fsmiths", sent["friend_id"] as? String)
        XCTAssertEqual([9], sent["item_ids"] as? [Int])
        XCTAssertEqual(true, sent["accept_notice"] as? Bool)
    }

    func testAReceivedFileCarriesItsBadgeAndItsCopyGoesBesideIt() throws {
        let json = #"{"name":"setup.exe","rel":"From The Smiths/setup.exe","is_dir":false,"kind":"other","from_friend":"The Smiths","flag":"program","flag_text":"A program"}"#
        let entry = try JSONDecoder().decode(FileEntry.self, from: Data(json.utf8))
        XCTAssertEqual("From The Smiths · A program", entry.receivedLine)
        XCTAssertEqual("From The Smiths", entry.receivedFrom)
        XCTAssertEqual("A program", entry.receivedFlag, "the flag is its own (bold) line")
        let own = try JSONDecoder().decode(FileEntry.self, from: Data(#"{"name":"a.txt","rel":"a.txt","from_friend":null}"#.utf8))
        XCTAssertNil(own.receivedLine)
        let sent = try XCTUnwrap(try JSONSerialization.jsonObject(
            with: FilePath.ownCopyBody(libraryID: "core:documents", rel: entry.rel, deviceID: "phone-1")) as? [String: String])
        XCTAssertEqual(["library_id": "core:documents", "path": "From The Smiths/setup.exe",
                        "to_path": "From The Smiths", "device_id": "phone-1"], sent)
    }

    // MARK: - the words (Testing, cycle 160)

    func testAFilesTypeIsAPlainKindNeverAMimeType() {
        XCTAssertEqual("script", fhPlainKind(name: "run.sh", type: "text/x-sh"))
        XCTAssertEqual("script", fhPlainKind(name: "run", type: "text/x-sh"), "no extension: the MIME type decides")
        XCTAssertEqual("picture", fhPlainKind(name: "IMG_1.HEIC", type: "application/octet-stream"), "the extension first")
        XCTAssertEqual("PDF", fhPlainKind(name: "a", type: "application/pdf"))
        XCTAssertEqual("archive", fhPlainKind(name: "a", type: "application/zip"))
        XCTAssertEqual("program", fhPlainKind(name: "setup.exe", type: nil))
        XCTAssertEqual("slides", fhPlainKind(name: "deck.key", type: nil))
        XCTAssertEqual("document", fhPlainKind(name: "a", type: "application/vnd.openxmlformats-officedocument.wordprocessingml.document"))
        XCTAssertEqual("spreadsheet", fhPlainKind(name: "a", type: "application/vnd.ms-excel"))
        XCTAssertEqual("text", fhPlainKind(name: "a", type: "text/plain"))
        XCTAssertEqual("file", fhPlainKind(name: ".bashrc", type: "application/octet-stream"))
        let item = FhShareItem(index: 0, name: "run.sh", type: "text/x-sh", size: 2048, flagText: "A script")
        XCTAssertEqual("run.sh \u{00B7} script \u{00B7} 2 KB", FhShareWords.item(item))
    }

    func testAnArrivedAlbumsHeadingSaysFromTheFriendOnce() {
        let arrived = FhShare(id: idA, friendName: "Birch House", album: "x", albumName: "From Birch House", state: "done")
        XCTAssertEqual("From Birch House", FhShareWords.heading(arrived))
        let titled = FhShare(id: idA, friendName: "Birch House", albumName: "From Birch House: Beach", state: "done")
        XCTAssertEqual("From Birch House \u{00B7} Beach", FhShareWords.heading(titled))
        let own = FhShare(id: idA, friendName: "Birch House", albumName: "Camping")
        XCTAssertEqual("From Birch House \u{00B7} Camping", FhShareWords.heading(own))
        XCTAssertEqual("From Birch Houses", FhShareWords.albumTail("From Birch Houses", friend: "Birch House"),
                       "another name that merely starts so is kept")
        let out = FhShare(id: idA, direction: "out", friendName: "Birch House", albumName: "From Birch House")
        XCTAssertEqual("To Birch House \u{00B7} From Birch House", FhShareWords.heading(out))
        let album = PhotoAlbum(id: 4, name: "From Birch House", count: 3, follows: AlbumFollows(friendName: "Birch House", theirTitle: ""))
        XCTAssertEqual("3 photos", PhotosOrganizeRules.albumLine(album), "no second \u{201C}From Birch House\u{201D}")
    }

    func testAPictureSentAsAFileSaysItIsListedUnderOther() {
        let doc = FhShareItem(index: 0, name: "notes.pdf")
        let picture = FhShareItem(index: 1, name: "IMG_0001.JPG", type: "image/jpeg")
        XCTAssertNil(FhShareWords.otherLine([doc], friend: "Birch House"))
        XCTAssertEqual("In Files, it is in Other \u{2192} From Birch House.",
                       FhShareWords.otherLine([picture], friend: "Birch House"))
        XCTAssertEqual("In Files, they are in Other \u{2192} From Birch House.",
                       FhShareWords.otherLine([picture, FhShareItem(index: 2, name: "a.zip")], friend: "Birch House"))
        XCTAssertEqual("In Files, what isn\u{2019}t a document is in Other \u{2192} From Birch House.",
                       FhShareWords.otherLine([doc, picture], friend: "Birch House"))
    }

    func testAPhotosStateSaysPlainWordsNotTheRunnersCode() {
        XCTAssertNil(PhotosRules.errorWords("media-failed"), "\"couldn’t be read\" says it already")
        XCTAssertEqual("the file wasn’t there", PhotosRules.errorWords("media-missing"))
        XCTAssertEqual("AI is off", PhotosRules.errorWords("ai-off"))
        XCTAssertNil(PhotosRules.errorWords("help-desk-7"), "a code is never shown as it is")
        XCTAssertNil(PhotosRules.errorWords(nil))
    }

    func testAFriendsConversationShowsTheirLiveShares() async {
        let fh = FhHouse()
        let rows = [
            #"{"id":"\#(idA)","direction":"in","friend_id":"fsmiths","state":"done","text":"Arrived.","live":false,"new":false}"#,
            #"{"id":"\#(idB)","direction":"in","friend_id":"fsmiths","state":"offered","text":"An offer.","live":true,"can_answer":true}"#,
            #"{"id":"\#(String(repeating: "c3", count: 16))","direction":"out","friend_id":"fsmiths","state":"moving","text":"Sending.","live":true}"#,
            #"{"id":"\#(String(repeating: "d4", count: 16))","direction":"in","friend_id":"fjones","state":"offered","text":"Other friend.","live":true,"can_answer":true}"#,
        ]
        fh.answer("GET", "/api/friend-houses/shares?friend_id=fsmiths", #"{"shares":[\#(rows.joined(separator: ","))]}"#)
        let (container, store) = fhContainer(fh, server: server)
        let model = FhSharesModel(api: FriendHousesApi(client: container.client), active: { store.serverURL },
                                  friendId: "fsmiths")
        await model.read(server, look: false)
        XCTAssertEqual(1, fh.count("GET /api/friend-houses/shares?friend_id=fsmiths"), "only this friend's are asked for")
        XCTAssertEqual([idB, String(repeating: "c3", count: 16)], model.forFriend("fsmiths").map(\.id),
                       "the offer first, then what is moving; not a seen arrival, not another friend's")
        XCTAssertEqual([], model.forFriend(nil).map(\.id))
    }

    // MARK: - Testing 160, FS-1: opening a received file

    private func received(_ name: String, kind: String, flag: String? = nil) throws -> FileEntry {
        let flagPart = flag.map { #","flag":"\#($0)","flag_text":"Program: only open it if you expected it""# } ?? ""
        let json = #"{"name":"\#(name)","rel":"From The Smiths/\#(name)","is_dir":false,"kind":"\#(kind)","from_friend":"The Smiths"\#(flagPart)}"#
        return try JSONDecoder().decode(FileEntry.self, from: Data(json.utf8))
    }

    /// A received file never opens an editor or the in-app reader: its tap
    /// hands over the raw file (a picture is still looked at), and only a
    /// program asks first.
    func testAReceivedFileOpensRawAndOnlyAProgramAsksFirst() throws {
        let docs = FileLibrary(id: FileLibrary.documents, label: "Documents", kind: "documents", editable: true)
        let notes = try received("notes.md", kind: "doc-text")
        XCTAssertTrue(notes.isReceived)
        XCTAssertFalse(notes.isReceivedProgram)
        XCTAssertFalse(FileKinds.opensAnEditor(notes, in: FileLibrary.documents))
        XCTAssertEqual(.save, FileKinds.action(for: notes, in: docs))
        XCTAssertFalse(FileKinds.opensAnEditor(try received("budget.xlsx", kind: "doc-office"), in: FileLibrary.documents))

        let picture = try received("cat.jpg", kind: "image")
        XCTAssertEqual(.view, FileKinds.action(for: picture, in: docs))

        let program = try received("setup.exe", kind: "other", flag: "program")
        XCTAssertTrue(program.isReceivedProgram)
        XCTAssertEqual("program", program.flag)
        XCTAssertEqual(.save, FileKinds.action(for: program, in: docs))
        // A program named like a picture is never decoded here either.
        XCTAssertEqual(.save, FileKinds.action(for: try received("x.png", kind: "image", flag: "program"), in: docs))

        // "none" is no flag; this house's own .md still opens its editor.
        let none = try JSONDecoder().decode(FileEntry.self, from: Data(#"{"name":"a.md","rel":"a.md","kind":"doc-text","from_friend":"The Smiths","flag":"none"}"#.utf8))
        XCTAssertNil(none.flag)
        let own = FileEntry(name: "a.md", rel: "a.md", kind: "doc-text")
        XCTAssertFalse(own.isReceived)
        XCTAssertTrue(FileKinds.opensAnEditor(own, in: FileLibrary.documents))

        XCTAssertEqual("Open it anyway?", FileStrings.openAnywayTitle)
        XCTAssertEqual("Open anyway", FileStrings.openAnyway)
        XCTAssertEqual("“setup.exe” came from The Smiths, and it looks like a program. Only open it if you expected it.",
                       FileStrings.openAnywayExplain(name: program.displayTitle, friend: program.fromFriend))
        XCTAssertEqual("“x” came from a friend house, and it looks like a program. Only open it if you expected it.",
                       FileStrings.openAnywayExplain(name: "x", friend: " "))
    }

    /// A refusal over a received file says the house's sentence, never
    /// "409: {…}".
    func testAReceivedFilesRefusalIsTheHousesSentence() {
        let body = #"{"detail":{"code":"received_item","message":"This file came from a friend's house, so Domovoi doesn't open it here. Download it, or make your own copy first."}}"#
        let error = DomovoiError.httpError(ApiFailure(status: 409, message: "409: " + body, body: body))
        let said = "This file came from a friend's house, so Domovoi doesn't open it here. Download it, or make your own copy first."
        XCTAssertEqual(said, FilesModel.why(error))
        XCTAssertEqual(.notEditable(said), DocumentsEditorModel.refusal(error, named: "notes", kind: .text))
        // Any other refusal in an editor: the house's sentence alone, or
        // "Loading failed. Try again.", never "Couldn't load: 409 …".
        let bare = DomovoiError.httpError(ApiFailure(status: 409, message: "409: ", body: ""))
        XCTAssertEqual(.failed("Loading failed. Try again."), DocumentsEditorModel.refusal(bare, named: "notes", kind: .text))
        let other = #"{"detail":"That file moved."}"#
        XCTAssertEqual(.failed("That file moved."), DocumentsEditorModel.refusal(
            DomovoiError.httpError(ApiFailure(status: 404, message: "404: " + other, body: other)), named: "notes", kind: .text))
    }
}
