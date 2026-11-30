import Foundation
import XCTest
@testable import DomovoiKit

/// Who the requests are made as (``PersonScope``), and the rule that goes
/// with it: when the part of the identity a cache is keyed by moves, the
/// cache is empty at once, before anything can draw it, and an answer to a
/// request started under the old identity is dropped when it lands.
///
/// A private chat belongs to the device AND its person (core-0133), so the
/// chat lists move with any identity change, "not me" included — which also
/// runs the warned, blocking full refresh. Nothing about a person ever
/// touches the device id, the device key or the away keys (core-0130).
@MainActor
final class PersonScopeTests: XCTestCase {

    private let server = "http://192.168.1.20:6369"
    private let otherServer = "http://192.168.1.21:6369"
    private let deviceID = "ios-1"

    override func setUp() {
        super.setUp()
        StubURLProtocol.reset()
    }

    override func tearDown() {
        StubURLProtocol.reset()
        super.tearDown()
    }

    // MARK: - the rig

    /// A house whose thread list depends on who asks, and whose list read can
    /// be held open so a test can look at the screen before it lands.
    private final class House: @unchecked Sendable {
        let lock = NSLock()
        private var _threads: [String] = [House.privateRow]
        private var _hold = false
        private var _seen: [String] = []
        private var _claimAnswer = #"{"device_id":"ios-1","name":"iPhone","owner_person_id":null}"#
        let gate = DispatchSemaphore(value: 0)

        static let privateRow = #"{"id":1,"title":"my private chat","updated_at":"2026-11-02T18:00:00+00:00","message_count":2,"shared":false,"mine":true,"can_write":true}"#
        static let sharedRow = #"{"id":2,"title":"shopping","updated_at":"2026-11-01T18:00:00+00:00","message_count":2,"shared":true,"mine":false,"can_write":true}"#

        var threads: [String] {
            get { lock.lock(); defer { lock.unlock() }; return _threads }
            set { lock.lock(); _threads = newValue; lock.unlock() }
        }
        /// Hold every following list read until ``release()``.
        var hold: Bool {
            get { lock.lock(); defer { lock.unlock() }; return _hold }
            set { lock.lock(); _hold = newValue; lock.unlock() }
        }
        var seen: [String] { lock.lock(); defer { lock.unlock() }; return _seen }
        /// What `PUT /api/devices/ios-1/person` answers.
        var claimAnswer: String {
            get { lock.lock(); defer { lock.unlock() }; return _claimAnswer }
            set { lock.lock(); _claimAnswer = newValue; lock.unlock() }
        }

        func release(_ count: Int = 8) { for _ in 0..<count { gate.signal() } }

        func install() {
            StubURLProtocol.dispatch { [self] request in
                guard let url = request.url,
                      let parts = URLComponents(url: url, resolvingAgainstBaseURL: false)
                else { return .json("{}", status: 404) }
                let method = request.httpMethod ?? "GET"
                let path = parts.path
                func value(_ name: String) -> String? { parts.queryItems?.first { $0.name == name }?.value }
                lock.lock(); _seen.append("\(method) \(path)"); lock.unlock()
                switch (method, path) {
                case ("GET", "/api/health"):
                    return .json((try? TestIdentity.real.healthBody(challenge: value("challenge"))) ?? "{}")
                case ("GET", "/api/chat/models"):
                    return .json(#"{"installed":[],"default_model":null,"vision_installed":false}"#)
                case ("GET", "/api/chat/threads"):
                    let rows = value("archived") == "true" ? [] : threads
                    if hold { _ = gate.wait(timeout: .now() + 8) }
                    return .json(#"{"threads":[\#(rows.joined(separator: ","))]}"#)
                case ("PUT", "/api/devices/ios-1/person"):
                    if claimAnswer == "REFUSE" {
                        return .json(#"{"detail":"only an admin can do that"}"#, status: 403)
                    }
                    return .json(claimAnswer)
                case ("DELETE", "/api/away/enroll"):
                    return .json(#"{"ok":true}"#)
                default:
                    return .json("{}", status: 404)
                }
            }
        }
    }

    private func shell(house: House) -> (ShellModel, InMemoryShellStore, DeviceOwnerBook) {
        house.install()
        let store = InMemoryShellStore(serverURL: server, token: "household-abc")
        store.trustServer(server, identity: TestIdentity.real.pin)
        store.trustServer(otherServer, identity: TestIdentity.real.pin)
        store.setToken("household-abc", for: otherServer)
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
            deviceSelf: { [deviceID] in DeviceSelf(deviceID: deviceID, name: "iPhone", userAgent: "ua") },
            listeners: PlayerListenerStore(place: SavedStateBox()),
            owners: book,
            serverAnsweredAtStart: true
        )
        return (model, store, book)
    }

    /// The shell, claimed by Alex (person 3), with Chat open on Alex's
    /// private chat.
    private func enrolment(_ server: String) -> AwayEnrolment {
        AwayEnrolment(server: server, torAuthPrivate: NoiseKeyPair.generate().privateKey,
                      noisePrivate: NoiseKeyPair.generate().privateKey,
                      onion: String(repeating: "a", count: 56) + ".onion", port: 80,
                      houseNoisePublic: NoiseKeyPair.generate().publicKey, proto: 1)
    }

    private func bareContainer() -> AppContainer {
        let store = InMemoryShellStore(serverURL: server, token: "household-abc")
        return AppContainer(store: store, vault: TokenVault(items: InMemoryKeychain()), lock: HouseholdLock(),
                            clock: { 0 }, configuration: StubURLProtocol.session(timeout: 1))
    }

    private final class Box { var fired = 0 }

    private func claimedChat(house: House = House()) async -> (ShellModel, ChatModel, InMemoryShellStore, House) {
        let (shell, chat, store, _, house) = await claimedChatAndBook(house: house)
        return (shell, chat, store, house)
    }

    private func claimedChatAndBook(
        house: House = House()
    ) async -> (ShellModel, ChatModel, InMemoryShellStore, DeviceOwnerBook, House) {
        let (shell, store, book) = self.shell(house: house)
        book.rememberDeviceOwner(
            DeviceOwner(id: 3, name: "Alex", claimedAt: "2026-11-01T00:00:00Z"),
            claimKey: "alex-key-AAAAAAAAA", for: server
        )
        // This phone's device key there, and away chat set up for it.
        shell.container.deviceKeys.rememberDeviceKey("device-key-AAAAAAAAAAAA", for: server)
        XCTAssertTrue(shell.container.awayKeys.keep(enrolment(server)))
        shell.ownersChanged()
        // The registration's answer: a personal phone. (Before any answer a
        // paired install is treated as a shared screen.)
        shell.sharedScreenAnswered(false)
        XCTAssertEqual(3, shell.container.personScope.current.personID)
        XCTAssertFalse(shell.container.personScope.current.sharedScreen)
        let chat = ChatModel(in: shell.container, deviceID: deviceID, pins: ChatPinBook(place: SavedStateBox()))
        chat.start()
        let listed = await awayEventually { chat.rows.map(\.threadID) == [1] }
        XCTAssertTrue(listed, "Alex's private chat never listed")
        return (shell, chat, store, book, house)
    }

    // MARK: - the scope itself

    func testTheScopeRunsItsSinksSynchronouslyAndOnlyOnARealChange() {
        let scope = PersonScope()
        let box = Box()
        scope.observe(box, on: .person) { $0.fired += 1 }
        let alex = PersonIdentity(server: server, token: "t", deviceID: deviceID, personID: 3)
        XCTAssertTrue(scope.update(alex))
        XCTAssertEqual(1, box.fired, "not run in the same call")
        XCTAssertEqual(1, scope.epoch)
        XCTAssertFalse(scope.update(alex), "the same identity again is no change")
        XCTAssertEqual(1, box.fired)
        // The spelling of the address is not an identity.
        XCTAssertFalse(scope.update(PersonIdentity(server: server + "/", token: "t", deviceID: deviceID, personID: 3)))
        XCTAssertTrue(scope.update(PersonIdentity(server: server, token: "t", deviceID: deviceID, personID: nil)))
        XCTAssertEqual(2, box.fired)
        XCTAssertFalse(scope.isCurrent(1))
        XCTAssertTrue(scope.isCurrent(2))
    }

    func testTheDevicePartIgnoresWhoseThePhoneIsAndThePersonPartDoesNot() {
        let scope = PersonScope()
        let device = Box()
        let person = Box()
        scope.observe(device, on: .device) { $0.fired += 1 }
        scope.observe(person, on: .person) { $0.fired += 1 }
        scope.update(PersonIdentity(server: server, token: "t", deviceID: deviceID, deviceKeyHeld: true, personID: 3))
        XCTAssertEqual([1, 1], [device.fired, person.fired])
        // "Not me": the person moved, the device did not.
        scope.update(PersonIdentity(server: server, token: "t", deviceID: deviceID, deviceKeyHeld: true, personID: nil))
        XCTAssertEqual([1, 2], [device.fired, person.fired])
        // The house said the owner moved: a person change too.
        scope.update(PersonIdentity(server: server, token: "t", deviceID: deviceID, deviceKeyHeld: true,
                                    personID: nil, ownerAnnouncements: 1))
        XCTAssertEqual([1, 3], [device.fired, person.fired])
        // A new token: both.
        scope.update(PersonIdentity(server: server, token: "u", deviceID: deviceID, deviceKeyHeld: true,
                                    personID: nil, ownerAnnouncements: 1))
        XCTAssertEqual([2, 4], [device.fired, person.fired])
    }

    func testEachDeviceFieldMovesTheDevicePart() {
        let base = PersonIdentity(server: server, pin: "p", token: "t", deviceID: "d", deviceKeyHeld: true,
                                  personID: 3, sharedScreen: false, admin: false)
        let moved = [
            PersonIdentity(server: otherServer, pin: "p", token: "t", deviceID: "d", deviceKeyHeld: true, personID: 3),
            PersonIdentity(server: server, pin: "q", token: "t", deviceID: "d", deviceKeyHeld: true, personID: 3),
            PersonIdentity(server: server, pin: "p", token: "u", deviceID: "d", deviceKeyHeld: true, personID: 3),
            PersonIdentity(server: server, pin: "p", token: nil, deviceID: "d", deviceKeyHeld: true, personID: 3),
            PersonIdentity(server: server, pin: "p", token: "t", deviceID: "e", deviceKeyHeld: true, personID: 3),
            PersonIdentity(server: server, pin: "p", token: "t", deviceID: "d", deviceKeyHeld: false, personID: 3),
            PersonIdentity(server: server, pin: "p", token: "t", deviceID: "d", deviceKeyHeld: true, personID: 3,
                           sharedScreen: true),
            PersonIdentity(server: server, pin: "p", token: "t", deviceID: "d", deviceKeyHeld: true, personID: 3,
                           admin: true),
        ]
        for (index, other) in moved.enumerated() {
            XCTAssertTrue(other.differs(from: base, in: .device), "change \(index) did not move the device")
            XCTAssertTrue(other.differs(from: base, in: .person), "change \(index) did not move the person")
        }
        let notMe = PersonIdentity(server: server, pin: "p", token: "t", deviceID: "d", deviceKeyHeld: true, personID: nil)
        XCTAssertFalse(notMe.differs(from: base, in: .device))
        XCTAssertTrue(notMe.differs(from: base, in: .person))
    }

    func testAModelThatHasGoneIsDroppedAndNotRun() {
        let scope = PersonScope()
        var box: Box? = Box()
        scope.observe(box!, on: .device) { $0.fired += 1 }
        XCTAssertEqual(1, scope.observerCount)
        box = nil
        XCTAssertEqual(0, scope.observerCount)
        XCTAssertTrue(scope.update(PersonIdentity(server: server, personID: 1)))
    }

    // MARK: - (1) "not me": warned, blocking, the list empty at once; keys kept

    func testNotMeEmptiesTheChatListBeforeAnyRefetchLands() async {
        let (shell, chat, _, house) = await claimedChat()
        defer { shell.stop(); house.release(16) }
        // Chat is covered by Settings → People: its screen stopped it.
        chat.stop()
        house.threads = [House.sharedRow]
        let out = await claimHere(shell, personID: nil)
        XCTAssertTrue(out.ok, out.message)
        XCTAssertNil(shell.container.personScope.current.personID)
        XCTAssertTrue(chat.rows.isEmpty, "the previous person's chats are still drawn: \(chat.rows.map(\.title))")
        XCTAssertTrue(chat.archivedRows.isEmpty)
        XCTAssertNil(chat.threads.data)
        // Back on Chat: it reads again, under the new identity.
        chat.start()
        let listed = await awayEventually { chat.rows.map(\.threadID) == [2] }
        XCTAssertTrue(listed, "the list never read again under the new identity")
    }

    func testTheChatListIsEmptyInTheSameTurnAsTheChangeEvenWhileInUse() async {
        let (shell, chat, _, house) = await claimedChat()
        defer { shell.stop(); house.release(16) }
        // Observed after the chat model joined: sinks run in order, so this
        // sees the list as the change left it, before any refetch.
        final class Seen { var rows: [ChatRow]? }
        let seen = Seen()
        shell.container.personScope.observe(seen, on: .person) { [chat] s in s.rows = chat.rows }
        house.threads = [House.sharedRow]
        _ = await claimHere(shell, personID: nil)
        XCTAssertEqual([], seen.rows?.map(\.threadID), "the list was not empty when the identity moved")
        let listed = await awayEventually { chat.rows.map(\.threadID) == [2] }
        XCTAssertTrue(listed)
    }

    func testNotMeClosesTheOpenConversationAndForgetsTheSearch() async {
        let (shell, chat, _, house) = await claimedChat()
        defer { shell.stop(); house.release(16) }
        chat.open(thread: 1, title: "my private chat")
        chat.typed("private")
        _ = await claimHere(shell, personID: nil)
        XCTAssertFalse(chat.conversationOpen, "the previous person's conversation stayed open")
        XCTAssertNil(chat.openThread)
        XCTAssertTrue(chat.transcript.messages.isEmpty)
        XCTAssertEqual("", chat.filter)
        XCTAssertNil(chat.hits)
    }

    func testNotMeIsWarnedInTheOwnersName() async {
        let (shell, _, _, house) = await claimedChat()
        defer { shell.stop(); house.release(16) }
        XCTAssertEqual(
            "This phone will stop being Alex's. Alex's private chats and other personal things will be hidden on "
                + "it until Alex claims it again. Continue?",
            shell.ownerChangeWarning(to: nil)
        )
        XCTAssertNotNil(shell.ownerChangeWarning(to: 4), "claiming someone else hides Alex's things too")
        XCTAssertNil(shell.ownerChangeWarning(to: 3), "the same owner again hides nothing")
        let page = PeopleThisPhoneModel(shell: shell)
        XCTAssertEqual(shell.ownerChangeWarning(to: nil), page.ownerChangeWarning(Person(id: 3, name: "Alex"), claim: false))
        page.stop()
    }

    func testNotMeRunsTheBlockingFullRefresh() async {
        let (shell, _, _, house) = await claimedChat()
        defer { shell.stop(); house.release(16) }
        shell.navigate(.music)
        XCTAssertFalse(shell.navigation.path.isEmpty)
        let epoch = shell.rebuildEpoch
        // What the screen said while the refresh ran (the hook runs inside it).
        final class During { var count = 0; var text: String?; var path: [Route] = [.music] }
        let during = During()
        shell.onOwnerRefresh = { [weak shell] in
            during.count += 1
            during.text = shell?.clearingText
            during.path = shell?.navigation.path ?? [.music]
        }
        let out = await claimHere(shell, personID: nil)
        XCTAssertTrue(out.ok)
        XCTAssertEqual("Clearing Alex's things from this phone…", during.text, "no blocking screen")
        XCTAssertEqual([], during.path, "a screen stayed open behind the blocking screen")
        XCTAssertNil(shell.clearingText, "the blocking screen stayed up")
        XCTAssertEqual(epoch + 1, shell.rebuildEpoch, "the screens were not rebuilt")
        XCTAssertTrue(shell.navigation.path.isEmpty, "a screen of the previous owner's stayed open")
        XCTAssertEqual(1, during.count, "the app's own caches were not cleared")
        XCTAssertTrue(house.seen.contains("POST /api/devices/register"), "whose the phone is was not read again")
    }

    func testARefusedNotMeTakesTheBlockingScreenDownAndClearsNothing() async {
        let (shell, chat, _, house) = await claimedChat()
        defer { shell.stop(); house.release(16) }
        house.claimAnswer = "REFUSE"
        let epoch = shell.rebuildEpoch
        let out = await claimHere(shell, personID: nil)
        XCTAssertFalse(out.ok)
        XCTAssertNil(shell.clearingText)
        XCTAssertEqual(epoch, shell.rebuildEpoch)
        XCTAssertEqual([1], chat.rows.map(\.threadID))
    }

    func testAClaimOnANobodysPhoneHidesNothingAndIsNotBlocking() async {
        let (shell, _, _, house) = await claimedChat()
        defer { shell.stop(); house.release(16) }
        _ = await claimHere(shell, personID: nil)
        XCTAssertNil(shell.ownerChangeWarning(to: 4), "nobody's things to hide")
        house.claimAnswer = #"{"device_id":"ios-1","name":"iPhone","owner_person_id":4,"owner_person_name":"Sam","claim_key":"sam-key-AAAAAAAAAAAA"}"#
        let epoch = shell.rebuildEpoch
        _ = await claimHere(shell, personID: 4)
        XCTAssertEqual(epoch, shell.rebuildEpoch)
        XCTAssertEqual(4, shell.container.personScope.current.personID)
    }

    func testNotMeClaimAndReclaimKeepTheDeviceIdTheDeviceKeyAndTheAwayKeys() async {
        let (shell, _, _, house) = await claimedChat()
        defer { shell.stop(); house.release(16) }
        let container = shell.container
        func intact(_ when: String) {
            XCTAssertEqual("device-key-AAAAAAAAAAAA", container.deviceKeys.deviceKey(for: server), "device key gone \(when)")
            XCTAssertNil(container.deviceKeys.startedOverID(for: server), "device id changed \(when)")
            XCTAssertEqual(deviceID, shell.deviceID, "device id changed \(when)")
            XCTAssertNotNil(container.awayKeys.enrolment(for: server), "away keys gone \(when)")
        }
        intact("before")
        _ = await claimHere(shell, personID: nil)
        intact("after \"not me\"")
        house.claimAnswer = #"{"device_id":"ios-1","name":"iPhone","owner_person_id":4,"owner_person_name":"Sam","claim_key":"sam-key-AAAAAAAAAAAA"}"#
        _ = await claimHere(shell, personID: 4)
        XCTAssertEqual(4, container.personScope.current.personID)
        intact("after a claim")
        house.claimAnswer = #"{"device_id":"ios-1","name":"iPhone","owner_person_id":3,"owner_person_name":"Alex","claim_key":"alex-key-BBBBBBBBBBBB"}"#
        _ = await claimHere(shell, personID: 3)
        intact("after a re-claim")
        try? await Task.sleep(for: .milliseconds(50))
        intact("once everything landed")
    }

    func testAPersonChangeDropsAnswersWorkedOutForThePreviousOwner() async {
        let (shell, _, _, house) = await claimedChat()
        defer { shell.stop(); house.release(16) }
        let page = PeopleThisPhoneModel(shell: shell)
        page.askToClear(Person(id: 3, name: "Alex"))
        XCTAssertNotNil(page.ask)
        _ = await claimHere(shell, personID: nil)
        XCTAssertNil(page.ask, "a \"clear\" answer worked out for the previous owner survived")
        page.stop()
    }

    // MARK: - (2) an answer begun under A and landing after B is dropped

    func testAReadBegunUnderOneIdentityAndAnsweringAfterTheChangeIsDropped() async {
        let container = bareContainer()
        let first = Shared<Bool>(false)
        let calls = Shared<Int>(0)
        let read = ApiRead<String>(in: container, identity: .person) {
            let call = calls.mutate { n -> Int in n += 1; return n }
            if call == 1 {
                // A fetch that ignores cancellation and answers late.
                for _ in 0..<settleYieldLimit {
                    if first.current { break }
                    await Task.yield()
                }
                return "alex's"
            }
            return "nobody's"
        }
        container.personScope.update(PersonIdentity(server: server, token: "household-abc", personID: 3))
        read.refresh()
        _ = await awayEventually { calls.current == 1 }
        container.personScope.update(PersonIdentity(server: server, token: "household-abc", personID: nil))
        XCTAssertNil(read.data, "not emptied in the same turn")
        let reread = await awayEventually { read.data == "nobody's" }
        XCTAssertTrue(reread, "a read in use did not ask again under the new identity")
        first.set(true)
        for _ in 0..<2000 { await Task.yield() }
        try? await Task.sleep(for: .milliseconds(50))
        XCTAssertEqual("nobody's", read.data, "the old identity's late answer was drawn")
    }

    func testAStoppedReadIsEmptiedAndAsksOnlyWhenItsScreenDoes() async {
        let container = bareContainer()
        let calls = Shared<Int>(0)
        let read = ApiRead<Int>(in: container, identity: .device) { calls.mutate { n -> Int in n += 1; return n } }
        read.refresh()
        _ = await awayEventually { read.data == 1 }
        read.stop()
        container.personScope.update(PersonIdentity(server: server, token: "other"))
        XCTAssertNil(read.data)
        for _ in 0..<500 { await Task.yield() }
        XCTAssertEqual(1, calls.current, "a stopped read asked by itself")
        read.refresh()
        let again = await awayEventually { read.data == 2 }
        XCTAssertTrue(again)
    }

    func testAChatListBegunBeforeTheDeviceChangedAndLandingAfterIsDropped() async {
        let (shell, chat, _, house) = await claimedChat()
        defer { shell.stop(); house.release(16) }
        // A push asks for the list again; the house computes the private
        // rows and then answers late. (A stub `URLProtocol` is served on one
        // worker, so everything after it waits behind it.)
        house.hold = true
        chat.threads.refresh()
        let arrived = await awayEventually { house.seen.filter { $0 == "GET /api/chat/threads" }.count >= 3 }
        XCTAssertTrue(arrived, "the held read never reached the house")
        // An admin marks this phone a shared screen: it sees shared chats only.
        house.threads = [House.sharedRow]
        shell.sharedScreenAnswered(true)
        XCTAssertTrue(chat.rows.isEmpty, "the private chats are drawn on a shared screen")
        house.hold = false
        house.release(16)
        var sawPrivate = false
        let listed = await awayEventually {
            if chat.rows.contains(where: { $0.threadID == 1 }) { sawPrivate = true }
            return chat.rows.map(\.threadID) == [2]
        }
        XCTAssertTrue(listed, "the new asker's own read never landed")
        try? await Task.sleep(for: .milliseconds(100))
        XCTAssertFalse(sawPrivate, "the late answer from before the change was drawn")
        XCTAssertEqual([2], chat.rows.map(\.threadID))
    }

    // MARK: - (3) server switch, forget, unpair, token, shared screen, device key

    func testSwitchingServerEmptiesTheChatListAtOnce() async {
        let (shell, chat, store, house) = await claimedChat()
        defer { shell.stop(); house.release(16) }
        XCTAssertTrue(store.setServerURL(otherServer))
        shell.refresh()
        XCTAssertTrue(chat.rows.isEmpty, "the last house's chats are drawn under the new one")
        XCTAssertNil(chat.threads.data)
    }

    func testForgettingTheActiveServerEmptiesTheChatListAtOnce() async {
        let (shell, chat, _, house) = await claimedChat()
        defer { shell.stop(); house.release(16) }
        XCTAssertNotNil(shell.forgetTheActiveServer())
        XCTAssertTrue(chat.rows.isEmpty)
        XCTAssertNil(chat.threads.data)
    }

    func testUnpairingEmptiesTheChatListAtOnce() async {
        let (shell, chat, store, house) = await claimedChat()
        defer { shell.stop(); house.release(16) }
        store.setToken(nil, for: server)
        shell.refresh()
        XCTAssertNil(shell.container.personScope.current.token)
        XCTAssertTrue(chat.rows.isEmpty)
    }

    func testANewHouseholdTokenEmptiesTheChatListAtOnce() async {
        let (shell, chat, store, house) = await claimedChat()
        defer { shell.stop(); house.release(16) }
        store.setToken("household-xyz", for: server)
        shell.refresh()
        XCTAssertTrue(chat.rows.isEmpty)
    }

    func testBecomingASharedScreenEmptiesTheChatListAtOnce() async {
        let (shell, chat, _, house) = await claimedChat()
        defer { shell.stop(); house.release(16) }
        shell.sharedScreenAnswered(true)
        XCTAssertTrue(chat.rows.isEmpty)
    }

    func testTheDeviceKeyGoingEmptiesTheChatList() async {
        let (shell, chat, _, house) = await claimedChat()
        defer { shell.stop(); house.release(16) }
        shell.container.deviceKeys.rememberDeviceKey(nil, for: server)
        shell.personIdentityMayHaveMoved()
        XCTAssertTrue(chat.rows.isEmpty)
    }

    func testTheSameIdentityAgainKeepsTheList() async {
        let (shell, chat, _, house) = await claimedChat()
        defer { shell.stop(); house.release(16) }
        shell.refresh()
        shell.ownersChanged()
        XCTAssertEqual([1], chat.rows.map(\.threadID), "a refresh that changed nothing threw the list away")
    }

    // MARK: - the house says the owner moved

    func testTheHouseSayingThisPhonesOwnerMovedClearsAtOnceAndRefreshesBehindTheBlockingScreen() async {
        let (shell, chat, _, house) = await claimedChat()
        defer { shell.stop(); house.release(16) }
        let epoch = shell.rebuildEpoch
        final class During { var text: String? }
        let during = During()
        shell.onOwnerRefresh = { [weak shell] in during.text = shell?.clearingText }
        shell.deviceOwnerEventArrived(StateEvent(type: "device_owner_changed",
                                                 frame: #"{"type":"device_owner_changed","device_id":"ios-1"}"#))
        XCTAssertTrue(chat.rows.isEmpty, "the previous owner's chats are drawn")
        let done = await awayEventually { shell.clearingText == nil && shell.rebuildEpoch == epoch + 1 }
        XCTAssertTrue(done, "the full refresh never finished")
        XCTAssertEqual("Clearing Alex's things from this phone…", during.text, "no blocking screen")
        XCTAssertTrue(house.seen.contains("POST /api/devices/register"), "whose the phone is was not read again")
        XCTAssertEqual("device-key-AAAAAAAAAAAA", shell.container.deviceKeys.deviceKey(for: server))
    }

    func testAnotherDevicesOwnerOrAnUnknownEventChangesNothing() async {
        let (shell, _, _, house) = await claimedChat()
        defer { shell.stop(); house.release(16) }
        let person = Box()
        shell.container.personScope.observe(person, on: .person) { $0.fired += 1 }
        shell.deviceOwnerEventArrived(StateEvent(type: "device_owner_changed", frame: #"{"type":"device_owner_changed","device_id":"android-9"}"#))
        shell.deviceOwnerEventArrived(StateEvent(type: "device_owner_changed", frame: #"{"type":"device_owner_changed"}"#))
        shell.deviceOwnerEventArrived(StateEvent(type: "something_new", frame: #"{"type":"something_new","device_id":"ios-1"}"#))
        shell.deviceOwnerEventArrived(StateEvent(type: "device_owner_changed",
                                                 frame: #"{"type":"device_owner_changed","device_id":"ios-1"}"#,
                                                 server: otherServer))
        XCTAssertEqual(0, person.fired)
    }

    func testTheOwnerEventReadsTheIdFromANestedBody() {
        XCTAssertEqual("ios-1", ShellModel.deviceIDNamed(in: #"{"type":"device_owner_changed","data":{"device_id":"ios-1"}}"#))
        XCTAssertEqual("ios-1", ShellModel.deviceIDNamed(in: #"{"type":"device_owner_changed","payload":{"device_id":"ios-1"}}"#))
        XCTAssertNil(ShellModel.deviceIDNamed(in: "not json"))
    }

    // MARK: - (4) away chat

    func testAwayChatsCachedStateIsClearedOnAnIdentityChange() async {
        let container = bareContainer()
        container.personScope.update(PersonIdentity(server: server, token: "household-abc", personID: 3))
        let chat = ChatModel(in: container, deviceID: deviceID, pins: ChatPinBook(place: SavedStateBox()))
        let link = ChatModelAwayTests.FakeLink()
        chat.useAway(link)
        let listed = await awayEventually { chat.rows.map(\.threadID) == [7] }
        XCTAssertTrue(listed)
        chat.open(thread: 7, title: "shopping")
        _ = await awayEventually { !chat.transcript.messages.isEmpty }
        let picture = AwayPicture(jpeg: Data([0xFF, 0xD8, 0xFF, 0]), sha256: String(repeating: "0", count: 64),
                                  width: 1, height: 1)
        XCTAssertTrue(chat.send("", picture: picture))
        _ = await awayEventually { !chat.sending }
        XCTAssertFalse(chat.awayPictures.isEmpty)

        // "Not me".
        let tick = chat.identityTick
        container.personScope.update(PersonIdentity(server: server, token: "household-abc", personID: nil))
        XCTAssertEqual(tick + 1, chat.identityTick, "the away view is not told to drop its held picture")
        XCTAssertTrue(chat.awayPictures.isEmpty, "a held picture outlived the asker")
        XCTAssertTrue(chat.rows.isEmpty, "the away thread list outlived the asker")
        XCTAssertFalse(chat.conversationOpen)
        XCTAssertTrue(chat.transcript.messages.isEmpty)
        chat.stop()
    }

    func testTheAwayAiOffNoticeIsClearedWhenTheAskingDeviceChanges() async {
        let container = bareContainer()
        let chat = ChatModel(in: container, deviceID: deviceID, pins: ChatPinBook(place: SavedStateBox()))
        let link = ChatModelAwayTests.FakeLink()
        link.sendError = AwayErr(code: "ai_off", detail: "")
        chat.useAway(link)
        chat.open(thread: 7, title: "shopping")
        _ = await awayEventually { !chat.transcript.messages.isEmpty }
        chat.send("hello")
        _ = await awayEventually { !chat.sending }
        XCTAssertNotNil(chat.aiOffNotice)
        container.personScope.update(PersonIdentity(server: server, token: "household-abc", sharedScreen: true))
        XCTAssertNil(chat.aiOffNotice, "the AI-off notice outlived the asker")
        chat.stop()
    }

    // MARK: - R7-TOR-2: the token going takes that server's away keys

    func testForgettingOrReplacingTheTokenWipesThatServersAwayKeysOnly() {
        let container = bareContainer()
        let store = container.store
        let keys = container.awayKeys
        // A first token arriving wipes nothing.
        XCTAssertTrue(keys.keep(enrolment(otherServer)))
        store.setToken("first", for: otherServer)
        XCTAssertNotNil(keys.enrolment(for: otherServer), "a first token wiped the keys")
        // Another server's token going leaves these alone.
        store.setToken(nil, for: server)
        XCTAssertNotNil(keys.enrolment(for: otherServer), "another server's token took these keys")
        // The same token again is no change.
        store.setToken("first", for: otherServer)
        XCTAssertNotNil(keys.enrolment(for: otherServer))
        // Replaced: gone.
        store.setToken("second", for: otherServer)
        XCTAssertNil(keys.enrolment(for: otherServer), "a replaced token kept the away keys")
        // Forgotten: gone.
        store.setToken("household-abc", for: server)
        XCTAssertTrue(keys.keep(enrolment(server)))
        store.setToken(nil, for: server)
        XCTAssertNil(keys.enrolment(for: server), "a forgotten token kept the away keys")
    }

    func testTheSavedStoreSaysWhenTheTokenGoes() throws {
        let store = SavedShellStore(place: SavedStateBox(), vault: TokenVault(items: InMemoryKeychain()))
        let said = Shared<[String]>([])
        store.notifyTokenDropped { url in said.mutate { $0.append(url) } }
        store.setToken("household-abc", for: server)
        store.setToken("household-abc", for: server)
        XCTAssertEqual([], said.current)
        store.setToken("household-xyz", for: server)
        store.setToken(nil, for: server)
        XCTAssertEqual([server, server], said.current)
    }

    func testForgetTheTokenTurnsAwayChatOffAtTheHouseFirstAndKeepsTheDeviceKey() async {
        let (shell, _, store, house) = await claimedChat()
        defer { shell.stop(); house.release(16) }
        await shell.forgetTheTokenAfterParting()
        XCTAssertTrue(house.seen.contains("DELETE /api/away/enroll"), "the house was not told to drop the enrolment")
        XCTAssertNil(store.token(for: server))
        XCTAssertNil(shell.container.awayKeys.enrolment(for: server))
        XCTAssertEqual("device-key-AAAAAAAAAAAA", shell.container.deviceKeys.deviceKey(for: server),
                       "forgetting the token took the device key: the chats are the device's")
    }

    // MARK: - core-0131: a lost key needs an admin; only the person starts fresh

    func testALostKeyIsSaidAndOnlyStartingFreshStartsOver() async {
        let (shell, chat, _, house) = await claimedChat()
        defer { shell.stop(); house.release(16) }
        let keys = shell.container.deviceKeys
        XCTAssertFalse(shell.needsAdminToReconnect)
        keys.setKeyLost(true, at: server)
        XCTAssertTrue(shell.needsAdminToReconnect)
        XCTAssertTrue(PeopleThisPhoneModel(shell: shell).needsAdminToReconnect)
        XCTAssertEqual("device-key-AAAAAAAAAAAA", keys.deviceKey(for: server), "the key went with the state")
        XCTAssertEqual(deviceID, shell.deviceID)

        shell.startFreshOnThisPhone()
        XCTAssertFalse(shell.needsAdminToReconnect)
        XCTAssertNil(keys.deviceKey(for: server))
        XCTAssertNotNil(keys.startedOverID(for: server))
        XCTAssertNotEqual(deviceID, shell.deviceID, "started fresh under the same id")
        XCTAssertTrue(chat.rows.isEmpty, "the old id's chats are drawn under the new one")
        let registered = await awayEventually { house.seen.contains("POST /api/devices/register") }
        XCTAssertTrue(registered, "no registration for a new key")
    }

    // MARK: - R7-APP2-1: another address never shows, or writes to, the last one's rows

    func testAReadForAnotherAddressDropsTheOldValueBeforeItAsks() async {
        let address = Shared<String>(server)
        let fail = Shared<Bool>(false)
        let read = ApiRead<String>(base: { address.current }) {
            if fail.current { throw DomovoiError.unreachable("no route") }
            return "rows of \(address.current)"
        }
        read.refresh()
        _ = await awayEventually { read.data != nil }
        XCTAssertEqual(server, read.dataBase)
        address.set(otherServer)
        fail.set(true)
        read.refresh()
        XCTAssertNil(read.data, "the last address's value is shown while the new one is asked")
        XCTAssertNil(read.dataBase)
        _ = await awayEventually { read.error != nil }
        XCTAssertNil(read.data, "a failed read left the last address's value as merely stale")
        XCTAssertFalse(read.isStale)
        // The same address again keeps what it has.
        fail.set(false)
        read.refresh()
        _ = await awayEventually { read.data != nil }
        read.refresh()
        XCTAssertEqual("rows of \(otherServer)", read.data)
    }

    func testAChatRowsWriteGoesOnlyToTheServerItWasReadFrom() async {
        let (shell, chat, store, house) = await claimedChat()
        defer { shell.stop(); house.release(16) }
        let row = chat.rows[0]
        // The store moved, and nothing has re-read the lists yet.
        XCTAssertTrue(store.setServerURL(otherServer))
        chat.delete(row)
        for _ in 0..<2000 { await Task.yield() }
        try? await Task.sleep(for: .milliseconds(100))
        XCTAssertFalse(house.seen.contains("DELETE /api/chat/threads/1"), "the last house's row was deleted at the new one")
    }

    func testHomesRowWritesGoOnlyToTheServerTheyWereReadFrom() async {
        let house = House()
        house.install()
        let container = bareContainer()
        let timer = HomeTimer(id: 5, label: "pasta")
        let outcome = await HomeApi.cancelTimer(container.client, timer: timer, shared: false, onlyTo: otherServer)
        if case .failed = outcome {} else { XCTFail("sent to a server the row was not read from: \(outcome)") }
        try? await HomeApi.roomAction(container.client, room: "kitchen", verb: "stop", onlyTo: otherServer)
        XCTAssertFalse(house.seen.contains("DELETE /api/timers/5"))
        XCTAssertFalse(house.seen.contains("POST /api/music/stop/kitchen"))
    }

    // MARK: - the conversation's own models

    func testTheConversationsExtrasDraftAndVideosAreDroppedOnAnIdentityChange() {
        let container = bareContainer()
        container.personScope.update(PersonIdentity(server: server, token: "household-abc", personID: 3))
        let more = ChatMoreModel(in: container, deviceID: deviceID,
                                 headsUp: ChatMoreHeadsUpStore(place: SavedStateBox()))
        let draft = ChatMoreDraftModel(in: container, deviceID: deviceID,
                                       seen: ChatMoreDraftSeenStore(place: SavedStateBox()))
        let video = ChatVideoModel(in: container)
        more.open(thread: 1)
        draft.open(draft: 9)
        video.open(thread: 1)
        container.personScope.update(PersonIdentity(server: server, token: "household-abc", personID: 8))
        XCTAssertNil(more.thread)
        XCTAssertNil(draft.draftID)
        XCTAssertNil(video.thread)
    }
}
