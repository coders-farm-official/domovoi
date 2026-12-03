import Foundation
import XCTest
@testable import DomovoiKit

/// Claim approval 1.5.1 (wf/claim-notify): the asker's slower poll and its
/// pickup after a restart, "Someone is waiting for an admin to say yes." in
/// the app and as an admin phone's notification (once per `latest_at`, kept
/// across launches), the admin's cards, and whose phone Settings says this is.
@MainActor
final class ClaimWaitingTests: XCTestCase {

    private let server = "http://192.168.1.20:6369"
    private let otherServer = "http://192.168.1.21:6369"
    private let waitingPath = "GET /api/claim-requests/waiting"
    private let asks = "/api/devices/ios-1/claim-requests"

    override func setUp() {
        super.setUp()
        StubURLProtocol.reset()
    }

    override func tearDown() {
        StubURLProtocol.reset()
        super.tearDown()
    }

    // MARK: - the rig

    /// A house whose answers a test sets per "METHOD /path"; the last
    /// answer repeats.
    private final class House: @unchecked Sendable {
        private let lock = NSLock()
        private var routes: [String: [StubURLProtocol.Answer]] = [:]
        private var _seen: [String] = []
        private var _ids: [String: [String?]] = [:]

        func on(_ line: String, _ answers: StubURLProtocol.Answer...) {
            lock.lock(); routes[line] = answers; lock.unlock()
        }

        func count(_ line: String) -> Int { lock.lock(); defer { lock.unlock() }; return _seen.filter { $0 == line }.count }
        func deviceIDs(_ line: String) -> [String?] { lock.lock(); defer { lock.unlock() }; return _ids[line] ?? [] }

        func install() {
            StubURLProtocol.dispatch { [self] request in
                guard let url = request.url,
                      let parts = URLComponents(url: url, resolvingAgainstBaseURL: false)
                else { return .json("{}", status: 404) }
                let line = "\(request.httpMethod ?? "GET") \(parts.path)"
                if line == "GET /api/health" {
                    let challenge = parts.queryItems?.first { $0.name == "challenge" }?.value
                    return .json((try? TestIdentity.real.healthBody(challenge: challenge)) ?? "{}")
                }
                lock.lock()
                defer { lock.unlock() }
                _seen.append(line)
                _ids[line, default: []].append(request.value(forHTTPHeaderField: deviceIDHeader))
                guard var queue = routes[line], !queue.isEmpty else { return .json("{}", status: 404) }
                let answer = queue[0]
                if queue.count > 1 { queue.removeFirst(); routes[line] = queue }
                return answer
            }
        }
    }

    private func shell(
        _ house: House, place: SavedStateBox = SavedStateBox(), centre: FakeAlertsCentre? = FakeAlertsCentre(),
        owner: DeviceOwner? = nil, deviceKey: String? = "device-key-AAAAAAAAAAAA", shared: Bool = false
    ) -> ShellModel {
        house.install()
        let store = InMemoryShellStore(serverURL: server, token: "household-abc")
        store.trustServer(server, identity: TestIdentity.real.pin)
        let container = AppContainer(
            store: store,
            vault: TokenVault(items: InMemoryKeychain()),
            lock: HouseholdLock(),
            clock: { 0 },
            configuration: StubURLProtocol.session(timeout: 10)
        )
        let book = DeviceOwnerBook(place: SavedStateBox(), vault: ClaimKeyVault(items: InMemoryKeychain()))
        let model = ShellModel(
            container: container,
            deviceSelf: { DeviceSelf(deviceID: "ios-1", name: "iPhone", userAgent: "ua") },
            listeners: PlayerListenerStore(place: SavedStateBox()),
            owners: book,
            serverAnsweredAtStart: true
        )
        model.claimWaitingPlace = place
        model.claimNotifications = centre
        if let owner { book.rememberDeviceOwner(owner, claimKey: "alex-claim-AAAAAAAA", for: server) }
        if let deviceKey { container.deviceKeys.rememberDeviceKey(deviceKey, for: server) }
        model.ownersChanged()
        model.sharedScreenAnswered(shared)
        model.claims.pollInterval = .milliseconds(20)
        model.claims.waitingRereadInterval = .seconds(600)
        return model
    }

    private static func waiting(_ n: Int, _ latest: String?) -> StubURLProtocol.Answer {
        .json(#"{"admin_waiting":\#(n),"latest_at":\#(latest.map { "\"\($0)\"" } ?? "null")}"#)
    }

    private let t1 = "2026-12-02T21:00:00.100000+00:00"
    private let t2 = "2026-12-02T21:00:00.200000+00:00"
    private let t0 = "2026-12-02T20:00:00+00:00"

    private var notice: String { ClaimWaitingNotice.identifier(serverKey: AppContainer.serverKey(server) ?? "") }

    // MARK: - the asker's poll

    /// 3 s for 2 minutes, 30 s until 30 minutes, then 60 s (the web's).
    func testThePollSlowsDownAsTheAskWaits() {
        XCTAssertEqual(.seconds(3), ClaimWaitingRules.pollDelay(waited: 0))
        XCTAssertEqual(.seconds(3), ClaimWaitingRules.pollDelay(waited: 119))
        XCTAssertEqual(.seconds(30), ClaimWaitingRules.pollDelay(waited: 120))
        XCTAssertEqual(.seconds(30), ClaimWaitingRules.pollDelay(waited: 30 * 60 - 1))
        XCTAssertEqual(.seconds(60), ClaimWaitingRules.pollDelay(waited: 30 * 60))
        XCTAssertEqual(.seconds(60), ClaimWaitingRules.pollDelay(waited: 6 * 24 * 3600))
    }

    /// The model's next wait follows the ask's age on the phone's clock; a
    /// "Someone new" line says no deadline.
    func testTheModelsPollFollowsTheAsksAge() async {
        let house = House()
        house.on("POST \(asks)", .json(#"{"id":"cr_dddddddddddddddddddddddd","kind":"new_person","person_id":null,"status":"pending","created_at":"2026-12-02T21:00:00+00:00","expires_at":"2026-12-09T21:00:00+00:00","match_code":"1111","proposed_name":"Robin"}"#, status: 201))
        let shell = shell(house)
        defer { shell.stop() }
        let clock = Shared(Date(timeIntervalSince1970: 1_000_000))
        shell.claims.now = { clock.current }
        shell.claims.pollInterval = .seconds(3)
        shell.claims.sleep = { _ in try? await Task.sleep(for: .seconds(3600)) }
        _ = await shell.claims.submit(.newPerson, name: "Robin")
        XCTAssertEqual("Welcome, Robin! Waiting for an admin to say yes.", shell.claims.ask.map(ClaimStrings.line))
        XCTAssertEqual(.seconds(3), shell.claims.nextPollDelay)
        clock.mutate { $0 = $0.addingTimeInterval(5 * 60) }
        XCTAssertEqual(.seconds(30), shell.claims.nextPollDelay)
        clock.mutate { $0 = $0.addingTimeInterval(3 * 24 * 3600) }
        XCTAssertEqual(.seconds(60), shell.claims.nextPollDelay)
        // Still waiting, days on: no "(until …)" and no run-out of its own.
        XCTAssertEqual("pending", shell.claims.ask?.status)
        XCTAssertFalse(ClaimStrings.line(shell.claims.ask!).contains("until"))
    }

    // MARK: - picked up after a restart

    /// After a registration, this phone's own open ask is read back (with
    /// its device key) and read by id at once, which collects a yes that
    /// came while the app was closed.
    func testAnAskFromBeforeIsTakenUpAndItsYesCollected() async {
        let house = House()
        house.on("GET \(asks)", .json(#"[{"id":"cr_dddddddddddddddddddddddd","kind":"new_person","person_id":9,"status":"approved","collected":false,"created_at":"2026-11-29T21:00:00+00:00","expires_at":"2026-12-06T21:00:00+00:00","match_code":"1111","proposed_name":"Robin"}]"#))
        house.on("GET \(asks)/cr_dddddddddddddddddddddddd", .json(#"{"id":"cr_dddddddddddddddddddddddd","kind":"new_person","person_id":9,"status":"approved","collected":true,"match_code":"1111","proposed_name":"Robin","claim_key":"robin-claim-DDDDDDDD","device":{"device_id":"ios-1","name":"iPhone","owner_person_id":9,"owner_person_name":"Robin","owner_claimed_at":"2026-12-02T21:00:00+00:00","claim_key":"robin-claim-DDDDDDDD"}}"#))
        let shell = shell(house)
        defer { shell.stop() }
        await shell.claims.resumeOwnAsk()
        XCTAssertEqual(1, house.count("GET \(asks)"))
        XCTAssertEqual(["ios-1"], house.deviceIDs("GET \(asks)"))
        XCTAssertEqual(1, house.count("GET \(asks)/cr_dddddddddddddddddddddddd"), "not read at once")
        XCTAssertEqual("approved", shell.claims.ask?.status)
        XCTAssertEqual(9, shell.owners.deviceOwner(for: server)?.id)
        XCTAssertEqual("robin-claim-DDDDDDDD", shell.owners.claimKey(for: server))
        XCTAssertEqual("This phone is Robin's now.", shell.claims.ask.map(ClaimStrings.line))
        // Its clock is the house's: days old, so read every 60 s if it waited.
        XCTAssertNotNil(shell.claims.ask?.startedAt)
    }

    /// A days-old ask still waiting is shown again, with its slow poll.
    func testAWaitingAskFromBeforeIsShownAgain() async {
        let house = House()
        house.on("GET \(asks)", .json(#"[{"id":"cr_dddddddddddddddddddddddd","kind":"new_person","person_id":null,"status":"pending","collected":false,"created_at":"2026-11-29T21:00:00+00:00","expires_at":"2026-12-06T21:00:00+00:00","match_code":"1111","proposed_name":"Robin"}]"#))
        house.on("GET \(asks)/cr_dddddddddddddddddddddddd", .json(#"{"id":"cr_dddddddddddddddddddddddd","kind":"new_person","person_id":null,"status":"pending","match_code":"1111","proposed_name":"Robin"}"#))
        let shell = shell(house)
        defer { shell.stop() }
        shell.claims.now = { Date(timeIntervalSince1970: 1_796_500_000) }   // 2026-12-04
        await shell.claims.resumeOwnAsk()
        XCTAssertEqual("Welcome, Robin! Waiting for an admin to say yes.", shell.claims.ask.map(ClaimStrings.line))
        XCTAssertEqual(.seconds(60), shell.claims.nextPollDelay)
        XCTAssertTrue(shell.claims.whoIsUsingVisible)
        // Held already: not asked again.
        await shell.claims.resumeOwnAsk()
        XCTAssertEqual(1, house.count("GET \(asks)"))
    }

    /// Without its device key the phone can't prove it asked: nothing is read.
    func testNoDeviceKeyNoPickup() async {
        let house = House()
        house.on("GET \(asks)", .json("[]"))
        let shell = shell(house, deviceKey: nil)
        defer { shell.stop() }
        await shell.claims.resumeOwnAsk()
        XCTAssertEqual(0, house.count("GET \(asks)"))
        XCTAssertNil(shell.claims.ask)
    }

    // MARK: - the admin phone's notification

    func testTheAdminPhoneRule() {
        let at = server
        XCTAssertTrue(ClaimWaitingRules.isAdminPhone(
            state: .kept(server: at, untilMs: 1), server: at, signedInHereBefore: false, sharedScreen: false, roomMode: false))
        XCTAssertTrue(ClaimWaitingRules.isAdminPhone(
            state: .signedIn(server: at, idleUntilMs: nil, keptUntilMs: nil), server: at, signedInHereBefore: false,
            sharedScreen: false, roomMode: false))
        XCTAssertTrue(ClaimWaitingRules.isAdminPhone(
            state: .signedOut, server: at, signedInHereBefore: true, sharedScreen: false, roomMode: false),
            "an hour that lapsed is not a sign-out")
        XCTAssertFalse(ClaimWaitingRules.isAdminPhone(
            state: .signedOut, server: at, signedInHereBefore: false, sharedScreen: false, roomMode: false))
        XCTAssertFalse(ClaimWaitingRules.isAdminPhone(
            state: .kept(server: otherServer, untilMs: 1), server: at, signedInHereBefore: false,
            sharedScreen: false, roomMode: false), "another house's grant")
        XCTAssertFalse(ClaimWaitingRules.isAdminPhone(
            state: .kept(server: at, untilMs: 1), server: at, signedInHereBefore: true, sharedScreen: true, roomMode: false))
        XCTAssertFalse(ClaimWaitingRules.isAdminPhone(
            state: .kept(server: at, untilMs: 1), server: at, signedInHereBefore: true, sharedScreen: false, roomMode: true))
    }

    func testNotifyOnlyForANewerAsk() {
        XCTAssertTrue(ClaimWaitingRules.shouldNotify(count: 1, latestAt: t1, lastNotified: nil, adminPhone: true))
        XCTAssertFalse(ClaimWaitingRules.shouldNotify(count: 1, latestAt: t1, lastNotified: t1, adminPhone: true))
        XCTAssertTrue(ClaimWaitingRules.shouldNotify(count: 2, latestAt: t2, lastNotified: t1, adminPhone: true),
                      "a newer ask in the same second")
        XCTAssertFalse(ClaimWaitingRules.shouldNotify(count: 1, latestAt: t0, lastNotified: t1, adminPhone: true),
                       "an older latest_at after the newer ask went")
        XCTAssertFalse(ClaimWaitingRules.shouldNotify(count: 0, latestAt: nil, lastNotified: nil, adminPhone: true))
        XCTAssertFalse(ClaimWaitingRules.shouldNotify(count: 1, latestAt: t1, lastNotified: nil, adminPhone: false))
    }

    /// One notification per `latest_at`, never again for it, even after a
    /// relaunch; a newer ask notifies again; nobody waiting takes it back.
    func testOneNotificationPerAskKeptAcrossLaunches() async {
        let house = House()
        house.on(waitingPath, Self.waiting(1, t1), Self.waiting(1, t1), Self.waiting(1, t1),
                 Self.waiting(2, t2), Self.waiting(1, t0), Self.waiting(0, nil))
        let place = SavedStateBox()
        let centre = FakeAlertsCentre()
        let first = shell(house, place: place, centre: centre)
        ClaimWaitingBook(place: place).setAdminPhone(true, server: server)
        await first.claims.refreshWaiting()
        XCTAssertEqual(1, centre.added.count)
        XCTAssertEqual(ClaimStrings.someoneWaiting, centre.added.first?.title)
        XCTAssertNil(centre.added.first?.body, "the lock screen says nothing more")
        XCTAssertEqual(ClaimWaitingNotice.route, centre.added.first?.userInfo[AlertsPayloadKey.route])
        XCTAssertEqual(notice, centre.added.first?.identifier)
        await first.claims.refreshWaiting()
        XCTAssertEqual(1, centre.added.count, "notified twice for one ask")
        first.stop()
        // The app again, with what it kept.
        let second = shell(house, place: place, centre: centre)
        defer { second.stop() }
        await second.claims.refreshWaiting()
        XCTAssertEqual(1, centre.added.count, "notified again after a relaunch")
        await second.claims.refreshWaiting()
        XCTAssertEqual(2, centre.added.count, "a newer ask wasn't notified")
        await second.claims.refreshWaiting()
        XCTAssertEqual(2, centre.added.count, "an older latest_at notified")
        await second.claims.refreshWaiting()
        XCTAssertEqual([notice], centre.log.current.removedDelivered, "nobody waits: not taken back")
        XCTAssertNil(second.claims.waitingHint)
        // This phone's id goes along, so its own asks don't count.
        XCTAssertEqual("ios-1", house.deviceIDs(waitingPath).last ?? nil)
    }

    /// A phone that isn't an admin phone, a shared screen, or one that may
    /// not post: nothing, and nothing recorded as notified.
    func testNoNotificationOffAnAdminPhone() async {
        let house = House()
        house.on(waitingPath, Self.waiting(1, t1))
        let place = SavedStateBox()
        let centre = FakeAlertsCentre()
        let plain = shell(house, place: place, centre: centre)
        await plain.claims.refreshWaiting()
        XCTAssertTrue(centre.added.isEmpty)
        plain.stop()

        ClaimWaitingBook(place: place).setAdminPhone(true, server: server)
        let shared = shell(house, place: place, centre: centre, shared: true)
        await shared.claims.refreshWaiting()
        XCTAssertTrue(centre.added.isEmpty, "a shared screen was notified")
        shared.stop()

        let denied = FakeAlertsCentre(state: .denied)
        let muted = shell(house, place: place, centre: denied)
        await muted.claims.refreshWaiting()
        XCTAssertTrue(denied.added.isEmpty)
        XCTAssertNil(ClaimWaitingBook(place: place).lastNotified(server: server), "recorded without a post")
        muted.stop()
    }

    /// Every `claim_request` frame reads the count again.
    func testTheAskFrameReadsTheCountAgain() async {
        let house = House()
        house.on(waitingPath, Self.waiting(0, nil), Self.waiting(1, t1))
        let shell = shell(house)
        defer { shell.stop() }
        await shell.claims.refreshWaiting()
        XCTAssertNil(shell.claims.waitingHint)
        shell.claims.eventArrived(StateEvent(type: "claim_request",
            frame: #"{"type":"claim_request","person_id":null,"request_id":"cr_x"}"#))
        let shown = await awayEventually { shell.claims.waitingHint != nil }
        XCTAssertTrue(shown, "the frame didn't read the count")
    }

    /// A sign-out here ends the admin phone; a sign-in marks it.
    func testASignOutEndsTheAdminPhone() async {
        let house = House()
        let place = SavedStateBox()
        let shell = shell(house, place: place)
        defer { shell.stop() }
        ClaimWaitingBook(place: place).setAdminPhone(true, server: server)
        XCTAssertTrue(shell.claims.isAdminPhone)
        await shell.container.admin.signOut()
        let ended = await awayEventually { !ClaimWaitingBook(place: place).isAdminPhone(server: server) }
        XCTAssertTrue(ended)
        XCTAssertFalse(shell.claims.isAdminPhone)
    }

    /// Room mode ends the admin phone and takes the notification back.
    func testRoomModeEndsTheAdminPhone() async {
        let house = House()
        let place = SavedStateBox()
        let centre = FakeAlertsCentre()
        let shell = shell(house, place: place, centre: centre)
        defer { shell.stop() }
        ClaimWaitingBook(place: place).setAdminPhone(true, server: server)
        shell.claimsQuietForRoomMode()
        XCTAssertFalse(ClaimWaitingBook(place: place).isAdminPhone(server: server))
        let gone = await awayEventually { centre.log.current.removedDelivered == [self.notice] }
        XCTAssertTrue(gone)
    }

    /// A forgotten server (or a replaced pin) leaves nothing of it.
    func testForgettingTheServerForgetsItsMarks() {
        let place = SavedStateBox()
        let book = ClaimWaitingBook(place: place)
        book.setAdminPhone(true, server: server)
        book.setNotified(t1, server: server)
        book.dismiss(t1, server: server)
        book.setAdminPhone(true, server: otherServer)
        book.forget(server: server + "/")
        XCTAssertFalse(book.isAdminPhone(server: server))
        XCTAssertNil(book.lastNotified(server: server))
        XCTAssertNil(book.dismissed(server: server))
        XCTAssertTrue(book.isAdminPhone(server: otherServer), "another house's mark went too")
    }

    /// The tap opens the sign-in only at the house that sent it.
    func testTheTapNamesItsRoute() {
        let key = AppContainer.serverKey(server)
        let info: [AnyHashable: Any] = [AlertsPayloadKey.route: ClaimWaitingNotice.route, AlertsPayloadKey.serverKey: key ?? ""]
        XCTAssertEqual(.claimApprovals(serverKey: key), alertsTapTarget(info))
        XCTAssertTrue(fhTapAllowed(serverKey: key, activeServer: server))
        XCTAssertFalse(fhTapAllowed(serverKey: key, activeServer: otherServer))
    }

    // MARK: - the in-app line

    func testTheLineShowsUntilDismissedForThatAsk() async {
        XCTAssertTrue(ClaimWaitingRules.hintShows(count: 1, latestAt: t1, dismissed: nil, adminLive: false,
                                                  sharedScreen: false, roomMode: false))
        XCTAssertFalse(ClaimWaitingRules.hintShows(count: 1, latestAt: t1, dismissed: t1, adminLive: false,
                                                   sharedScreen: false, roomMode: false))
        XCTAssertTrue(ClaimWaitingRules.hintShows(count: 2, latestAt: t2, dismissed: t1, adminLive: false,
                                                  sharedScreen: false, roomMode: false))
        XCTAssertFalse(ClaimWaitingRules.hintShows(count: 1, latestAt: t1, dismissed: nil, adminLive: true,
                                                   sharedScreen: false, roomMode: false), "an admin sees the cards")
        XCTAssertFalse(ClaimWaitingRules.hintShows(count: 0, latestAt: nil, dismissed: nil, adminLive: false,
                                                   sharedScreen: false, roomMode: false))
        XCTAssertFalse(ClaimWaitingRules.hintShows(count: 1, latestAt: t1, dismissed: nil, adminLive: false,
                                                   sharedScreen: true, roomMode: false))

        let house = House()
        house.on(waitingPath, Self.waiting(1, t1), Self.waiting(1, t1), Self.waiting(3, t2))
        let shell = shell(house)
        defer { shell.stop() }
        await shell.claims.refreshWaiting()
        XCTAssertEqual(1, shell.claims.waitingHint?.count)
        XCTAssertEqual("Someone is waiting for an admin to say yes.", ClaimStrings.waitingLine(1))
        XCTAssertEqual("3 asks are waiting for an admin to say yes.", ClaimStrings.waitingLine(3))
        XCTAssertEqual("Sign in as admin to see who.", ClaimStrings.signInToSeeWho)
        shell.claims.dismissWaiting()
        XCTAssertNil(shell.claims.waitingHint)
        await shell.claims.refreshWaiting()
        XCTAssertNil(shell.claims.waitingHint, "came back for the same ask")
        await shell.claims.refreshWaiting()
        XCTAssertEqual(3, shell.claims.waitingHint?.count, "a newer ask stayed hidden")
    }

    // MARK: - the admin's cards

    /// With an admin signed in, every waiting ask is a card (a "Someone new"
    /// has nobody else to ask), answered as the admin.
    func testAnAdminSeesSomeoneNewAndAnswersAsTheAdmin() async {
        let house = House()
        house.on("POST /api/auth/login", .json(#"{"token":"tok-AAAAAAAAAAAAAAAA","idle_timeout_min":60}"#))
        house.on("GET /api/admin/claim-requests", .json(#"{"requests":[{"id":"cr_dddddddddddddddddddddddd","kind":"new_person","person_id":null,"proposed_name":"Robin","asker_device_id":"android-9","asker_name":"Pixel 8","asker_kind":"Android phone","created_at":"2026-12-02T21:00:00+00:00","expires_at":"2099-01-01T00:00:00+00:00","match_code":"1111","replaces_key":false,"admin_only":false,"person_name":null}],"blocks":[]}"#))
        house.on("POST /api/claim-requests/cr_dddddddddddddddddddddddd/answer",
                 .json(#"{"id":"cr_dddddddddddddddddddddddd","status":"approved"}"#))
        let shell = shell(house)
        defer { shell.stop() }
        let signed = await shell.container.admin.signIn(password: "pw", label: "phone: iPhone")
        XCTAssertEqual(.ok, signed)
        shell.admin.refresh()
        await shell.claims.refreshApprovals()
        // The sign-in's own hook reads the cards too; whichever lands last.
        let shown = await awayEventually(8) { !shell.claims.cards.isEmpty }
        XCTAssertTrue(shown)
        guard let row = shell.claims.cards.first else { return XCTFail("no card") }
        XCTAssertEqual("A new phone says it belongs to someone new: Robin. Add them?",
                       ClaimStrings.approverCard(row, personName: row.personName))
        await shell.claims.answer(row, yes: true)
        XCTAssertEqual(1, house.count("POST /api/claim-requests/cr_dddddddddddddddddddddddd/answer"))
        let auth = StubURLProtocol.recorded.last { $0.url?.path == "/api/claim-requests/cr_dddddddddddddddddddddddd/answer" }?
            .value(forHTTPHeaderField: "Authorization")
        XCTAssertEqual("Bearer tok-AAAAAAAAAAAAAAAA", auth)
        XCTAssertNil(shell.claims.answerNote)
    }

    // MARK: - whose phone this is

    func testWhoseDeviceLines() {
        let out = AdminSession.State.signedOut
        let live = AdminSession.State.signedIn(server: server, idleUntilMs: nil, keptUntilMs: nil)
        let kept = AdminSession.State.kept(server: server, untilMs: 1)

        let claimed = WhoseDeviceLines.of(ownerName: "Robin", sharedScreen: false, state: out, roomMode: false, canAsk: true)
        XCTAssertEqual("Robin", claimed.title)
        XCTAssertEqual("not signed in as admin · sign in", claimed.admin.map(ClaimStrings.adminLine))
        XCTAssertFalse(claimed.offersWhoIsUsing)
        let claimedAdmin = WhoseDeviceLines.of(ownerName: "Robin", sharedScreen: false, state: live, roomMode: false, canAsk: true)
        XCTAssertEqual("admin", claimedAdmin.admin.map(ClaimStrings.adminLine))
        let claimedKept = WhoseDeviceLines.of(ownerName: "Robin", sharedScreen: false, state: kept, roomMode: false, canAsk: true)
        XCTAssertEqual(.viewOnly, claimedKept.admin, "kept today, not open: Android's \"admin (view only)\"")
        XCTAssertEqual("admin (view only)", ClaimStrings.adminLine(.viewOnly))

        let shared = WhoseDeviceLines.of(ownerName: "Robin", sharedScreen: true, state: out, roomMode: false, canAsk: true)
        XCTAssertEqual("Shared screen", shared.title)
        XCTAssertEqual("not signed in as admin", shared.admin.map(ClaimStrings.adminLine), "a shared screen never signs in")
        XCTAssertFalse(shared.offersWhoIsUsing)

        let nobody = WhoseDeviceLines.of(ownerName: nil, sharedScreen: false, state: out, roomMode: false, canAsk: true)
        XCTAssertEqual("Not signed in", nobody.title)
        XCTAssertNil(nobody.admin)
        XCTAssertTrue(nobody.offersWhoIsUsing)
        XCTAssertEqual("who\u{2019}s using this?", ClaimStrings.whoIsUsingThis)
        let nobodyAdmin = WhoseDeviceLines.of(ownerName: "", sharedScreen: false, state: live, roomMode: false, canAsk: true)
        XCTAssertEqual("Admin", nobodyAdmin.title)
        XCTAssertFalse(WhoseDeviceLines.of(ownerName: nil, sharedScreen: false, state: out, roomMode: true, canAsk: true)
            .offersWhoIsUsing)
        XCTAssertFalse(WhoseDeviceLines.of(ownerName: nil, sharedScreen: false, state: out, roomMode: false, canAsk: false)
            .offersWhoIsUsing)
    }

    /// The shell's lines follow the owner; "who’s using this?" clears "Not
    /// now" and goes Home.
    func testTheShellsLinesAndWhoIsUsingThis() {
        let house = House()
        let shell = shell(house, owner: DeviceOwner(id: 3, name: "Alex"))
        defer { shell.stop() }
        XCTAssertEqual("Alex", shell.whoseDevice.title)
        shell.owners.rememberDeviceOwner(nil, claimKey: nil, for: server)
        shell.ownersChanged()
        XCTAssertEqual("Not signed in", shell.whoseDevice.title)
        XCTAssertTrue(shell.whoseDevice.offersWhoIsUsing)
        shell.claims.notNow()
        XCTAssertFalse(shell.claims.whoIsUsingVisible)
        shell.navigate(.settings)
        shell.whoIsUsingThis()
        XCTAssertTrue(shell.claims.whoIsUsingVisible)
        XCTAssertEqual(.home, shell.navigation.route)
    }
}
