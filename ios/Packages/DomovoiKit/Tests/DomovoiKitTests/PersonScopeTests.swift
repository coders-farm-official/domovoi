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
        HeldGate.openEverything()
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
        private var _registerAnswer: String?
        private var _holdAway = false
        private var _holdClaim = false
        let gate = DispatchSemaphore(value: 0)
        /// What `POST /api/devices/register` answers (nil: 404).
        var registerAnswer: String? {
            get { lock.lock(); defer { lock.unlock() }; return _registerAnswer }
            set { lock.lock(); _registerAnswer = newValue; lock.unlock() }
        }
        /// Hold away chat's DELETE until ``release()``.
        var holdAway: Bool {
            get { lock.lock(); defer { lock.unlock() }; return _holdAway }
            set { lock.lock(); _holdAway = newValue; lock.unlock() }
        }
        /// Hold the claim's PUT until ``release()``.
        var holdClaim: Bool {
            get { lock.lock(); defer { lock.unlock() }; return _holdClaim }
            set { lock.lock(); _holdClaim = newValue; lock.unlock() }
        }
        func count(_ line: String) -> Int { seen.filter { $0 == line }.count }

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
                    if holdClaim { _ = gate.wait(timeout: .now() + 8) }
                    if claimAnswer == "REFUSE" {
                        return .json(#"{"detail":"only an admin can do that"}"#, status: 403)
                    }
                    return .json(claimAnswer)
                case ("DELETE", "/api/away/enroll"):
                    if holdAway { _ = gate.wait(timeout: .now() + 8) }
                    return .json(#"{"ok":true}"#)
                case ("POST", "/api/devices/register"):
                    guard let answer = registerAnswer else { return .json("{}", status: 404) }
                    return .json(answer)
                default:
                    return .json("{}", status: 404)
                }
            }
        }
    }

    private func shell(
        house: House, player: ShellPlayerBuilder? = nil, grants: (any GrantShelf)? = nil
    ) -> (ShellModel, InMemoryShellStore, DeviceOwnerBook) {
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
            configuration: StubURLProtocol.session(timeout: 10),
            adminGrants: grants
        )
        let book = DeviceOwnerBook(place: SavedStateBox(), vault: ClaimKeyVault(items: InMemoryKeychain()))
        let model = ShellModel(
            container: container,
            deviceSelf: { [deviceID] in DeviceSelf(deviceID: deviceID, name: "iPhone", userAgent: "ua") },
            listeners: PlayerListenerStore(place: SavedStateBox()),
            owners: book,
            player: player,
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

    private func claimedChat(
        house: House = House(), player: ShellPlayerBuilder? = nil, grants: (any GrantShelf)? = nil
    ) async -> (ShellModel, ChatModel, InMemoryShellStore, House) {
        let (shell, chat, store, _, house) = await claimedChatAndBook(house: house, player: player, grants: grants)
        return (shell, chat, store, house)
    }

    private func claimedChatAndBook(
        house: House = House(), player: ShellPlayerBuilder? = nil, grants: (any GrantShelf)? = nil
    ) async -> (ShellModel, ChatModel, InMemoryShellStore, DeviceOwnerBook, House) {
        let (shell, store, book) = self.shell(house: house, player: player, grants: grants)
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

    /// Files a share or a save left in tmp were the previous owner's: the
    /// full refresh empties all three folders (core-0190 #4).
    func testAChangeOfOwnerEmptiesTheSharedTempFiles() async throws {
        let (shell, _, _, house) = await claimedChat()
        defer { shell.stop(); house.release(16) }
        let root = FileManager.default.temporaryDirectory
            .appendingPathComponent("shared-temp-\(UUID().uuidString)", isDirectory: true)
        defer { try? FileManager.default.removeItem(at: root) }
        shell.sharedTempRoot = root
        let chat = try SharedTempFiles.newFile(kind: SharedTempFiles.chatShare, named: "alex-notes.pdf", in: root)
        try Data("a".utf8).write(to: chat)
        let picture = try SharedTempFiles.newFile(kind: SharedTempFiles.imageShare, named: "cat.png", in: root)
        try Data("b".utf8).write(to: picture)
        let saved = root.appendingPathComponent(FileSaveModel.spool, isDirectory: true)
            .appendingPathComponent("slot", isDirectory: true)
        try FileManager.default.createDirectory(at: saved, withIntermediateDirectories: true)
        try Data("c".utf8).write(to: saved.appendingPathComponent("song.mp3"))
        let docs = root.appendingPathComponent(SharedTempFiles.docsShare, isDirectory: true)
        try FileManager.default.createDirectory(at: docs, withIntermediateDirectories: true)
        try Data("e".utf8).write(to: docs.appendingPathComponent("contract.pdf"))
        let turn = root.appendingPathComponent("chatmore-turn-\(UUID().uuidString).wav")
        try Data("f".utf8).write(to: turn)
        let unrelated = root.appendingPathComponent("other.txt")
        try Data("d".utf8).write(to: unrelated)

        let out = await claimHere(shell, personID: nil)
        XCTAssertTrue(out.ok)
        for folder in SharedTempFiles.folders(in: root) {
            XCTAssertFalse(FileManager.default.fileExists(atPath: folder.path), "\(folder.lastPathComponent) survived")
        }
        XCTAssertFalse(FileManager.default.fileExists(atPath: turn.path), "a stray voice turn survived")
        XCTAssertTrue(FileManager.default.fileExists(atPath: unrelated.path), "only the share and save folders go")
    }

    func testASharedFileIsNamedSafelyInAFolderOfItsOwn() throws {
        let root = FileManager.default.temporaryDirectory
            .appendingPathComponent("shared-temp-\(UUID().uuidString)", isDirectory: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let a = try SharedTempFiles.newFile(kind: SharedTempFiles.chatShare, named: "../../etc/x:y", in: root)
        let b = try SharedTempFiles.newFile(kind: SharedTempFiles.chatShare, named: "../../etc/x:y", in: root)
        XCTAssertEqual("x_y", a.lastPathComponent)
        XCTAssertNotEqual(a, b, "two shares with one name never overwrite each other")
        XCTAssertTrue(a.path.hasPrefix(root.appendingPathComponent(SharedTempFiles.chatShare).path))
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
        let first = HeldGate()
        let calls = Shared<Int>(0)
        let lateAnswered = Shared<Int>(0)
        let read = ApiRead<String>(in: container, identity: .person) {
            let call = calls.mutate { n -> Int in n += 1; return n }
            if call == 1 {
                // A fetch that ignores cancellation and answers late: held
                // until the test lets it, not for a budget of turns that
                // could run out before the identity has changed.
                try? await first.wait(cancellable: false)
                lateAnswered.mutate { $0 += 1 }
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
        first.open()
        _ = await awayEventually(30) { lateAnswered.current == 1 }
        XCTAssertEqual(1, lateAnswered.current, "the late answer was given before asserting it landed nowhere")
        for _ in 0..<2000 { await Task.yield() }
        try? await Task.sleep(for: .milliseconds(50))
        XCTAssertEqual("nobody's", read.data, "the old identity's late answer was drawn")
    }

    /// A read keyed by its address alone also forgets what it holds on a
    /// lesser change at the same house (token, device id or key, the
    /// shared-screen answer), as Android's `rememberApi` does; an admin grant
    /// or "this is me" leaves it be (core-0190 #4 follow-up).
    func testAnAddressKeyedReadIsClearedOnALesserIdentityChange() async {
        let container = bareContainer()
        container.personScope.update(PersonIdentity(server: server, token: "household-abc", personID: 3))
        let calls = Shared<Int>(0)
        let read = ApiRead<Int>(in: container) { calls.mutate { n -> Int in n += 1; return n } }
        read.refresh()
        _ = await awayEventually { read.data == 1 }

        container.personScope.update(PersonIdentity(server: server, token: "household-abc", personID: 3, admin: true))
        container.personScope.update(PersonIdentity(server: server, token: "household-abc", personID: 4, admin: true))
        XCTAssertEqual(1, read.data, "an admin grant or a change of person cleared an address-keyed read")

        container.personScope.update(PersonIdentity(server: server, token: "household-abc", personID: 4,
                                                    sharedScreen: true, admin: true))
        XCTAssertNil(read.data, "not emptied in the same turn")
        let reread = await awayEventually { read.data == 2 }
        XCTAssertTrue(reread, "a read in use did not ask again")

        container.personScope.update(PersonIdentity(server: server, token: "other", personID: 4,
                                                    sharedScreen: true, admin: true))
        XCTAssertNil(read.data, "a new household token kept the old answer")
        read.stop()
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

    func testTheWatchedDeviceIDFollowsASwitchToAHouseWithAnotherID() async {
        let (shell, _, store, house) = await claimedChat()
        defer { shell.stop(); house.release(16) }
        let there = shell.container.deviceKeys.startOver(at: otherServer)
        XCTAssertEqual(deviceID, shell.watchedDeviceID)
        let before = shell.ownerRevision
        XCTAssertTrue(store.setServerURL(otherServer))
        shell.refresh()
        XCTAssertEqual(there, shell.watchedDeviceID, "the id of the house it was at")
        XCTAssertGreaterThan(shell.ownerRevision, before, "a screen watching the id was not told")
    }

    func testTheSameIDAgainDoesNotMoveTheRevision() async {
        let (shell, _, _, house) = await claimedChat()
        defer { shell.stop(); house.release(16) }
        shell.ownersChanged()
        let seen = shell.ownerRevision
        shell.ownersChanged()
        shell.ownersChanged()
        XCTAssertEqual(seen, shell.ownerRevision)
    }

    func testAHouseSwitchUnderACoveredScreenIsSeenWhenItReappears() {
        XCTAssertFalse(DeviceIDWatch.houseMoved(builtAt: nil, now: server), "nothing built yet")
        XCTAssertFalse(DeviceIDWatch.houseMoved(builtAt: server, now: server))
        XCTAssertFalse(DeviceIDWatch.houseMoved(builtAt: server, now: server + "/"), "the same address, written another way")
        XCTAssertTrue(DeviceIDWatch.houseMoved(builtAt: server, now: otherServer))
    }

    func testTheScreensRebuildDecisionNilNilNilIDIDIDAndIDOther() {
        XCTAssertFalse(DeviceIDWatch.moved(builtFor: nil, to: nil))
        XCTAssertTrue(DeviceIDWatch.moved(builtFor: nil, to: "a"))
        XCTAssertFalse(DeviceIDWatch.moved(builtFor: "a", to: "a"))
        XCTAssertTrue(DeviceIDWatch.moved(builtFor: "a", to: "b"))
        XCTAssertTrue(DeviceIDWatch.moved(builtFor: "a", to: nil))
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
    /// The confirm's title, as Android's unclaim dialog has it.
    func testTheWarningsTitleIsThisIsNotMe() {
        XCTAssertEqual("This is not me", ShellStrings.ownerChangeTitle(to: nil))
        XCTAssertEqual("Make this phone Sam's", ShellStrings.ownerChangeTitle(to: "Sam"))
    }

    // MARK: - what is kept by server, not by person (core-0133)

    /// After "This is not me", nothing of Alex's stays on the phone at that
    /// server: the "listening as" pick Alex made, the chats Alex pinned and
    /// the phone's audiobook places. Another house's are untouched.
    func testNotMeForgetsThePreviousOwnersPinsPlacesAndPickAtThatServer() async {
        let (shell, _, store, house) = await claimedChat()
        defer { shell.stop(); house.release(16) }
        let pinBox = SavedStateBox()
        let pins = ChatPinBook(place: pinBox)
        pins.set(ChatRules.pinKey(id: "2", server: server), pinned: true)
        pins.set(ChatRules.pinKey(id: "5", server: otherServer), pinned: true)
        let placeBox = BookPositionMemory()
        let places = BookPositionStore(place: placeBox)
        let here = BookServerKey.of(serverURL: server, pin: IdentityGate.pinKey(server).flatMap { store.pinFor($0) })
        let elsewhere = BookServerKey(address: "http://192.168.1.99:6369", fingerprint: "another-house")
        places.put(LocalBookPosition(bookID: 7, serverAddress: here.address, serverFingerprint: here.fingerprint,
                                     positionSec: 7_980, updatedAtMs: 1))
        places.put(LocalBookPosition(bookID: 8, serverAddress: elsewhere.address,
                                     serverFingerprint: elsewhere.fingerprint, positionSec: 60, updatedAtMs: 2))
        shell.leftovers = PersonLeftovers(pins: pins, books: places)
        shell.listeners.set("9")
        XCTAssertEqual("9", shell.listeners.pick(for: server))

        let out = await claimHere(shell, personID: nil)
        XCTAssertTrue(out.ok)
        XCTAssertEqual([ChatRules.pinKey(id: "5", server: otherServer)], ChatPinBook(place: pinBox).all,
                       "Alex's pins at this house stayed, or another house's went")
        XCTAssertEqual([8], BookPositionStore(place: placeBox).all().map(\.bookID),
                       "Alex's place in a book stayed for the next person, or another house's went")
        XCTAssertNil(shell.listeners.pick(for: server), "Alex's listening-as pick outlived Alex's claim")
    }

    /// A refused "not me" changes nothing, so nothing is forgotten.
    func testARefusedNotMeForgetsNothing() async {
        let (shell, _, _, house) = await claimedChat()
        defer { shell.stop(); house.release(16) }
        house.claimAnswer = "REFUSE"
        let pinBox = SavedStateBox()
        let pins = ChatPinBook(place: pinBox)
        pins.set(ChatRules.pinKey(id: "2", server: server), pinned: true)
        shell.leftovers = PersonLeftovers(pins: pins, books: nil)
        let out = await claimHere(shell, personID: nil)
        XCTAssertFalse(out.ok)
        XCTAssertEqual(1, ChatPinBook(place: pinBox).all.count)
    }

    /// Pins are matched by the address normalised, so a trailing slash in
    /// either spelling is still that house.
    func testForgettingPinsMatchesTheAddressHoweverItIsSpelt() {
        let pins = ChatPinBook(place: SavedStateBox())
        pins.set(ChatRules.pinKey(id: "1", server: server + "/"), pinned: true)
        pins.set(ChatRules.pinKey(id: "2", server: server), pinned: true)
        pins.set(ChatRules.pinKey(id: "3", server: otherServer), pinned: true)
        pins.set("not-a-pin-key", pinned: true)
        let left = pins.forget(server: server + "/")
        XCTAssertEqual([ChatRules.pinKey(id: "3", server: otherServer), "not-a-pin-key"], left)
    }

    // MARK: - every path that moves the owner runs the full refresh

    private static let registerReleased =
        #"{"device_id":"ios-1","name":"iPhone","shared_screen":false,"owner_person_id":null,"claim_key":null,"device_key_ok":true}"#
    private static let registerSam =
        #"{"device_id":"ios-1","name":"iPhone","shared_screen":false,"owner_person_id":4,"owner_person_name":"Sam","claim_key":null,"device_key_ok":true}"#
    private static let registerAlex =
        #"{"device_id":"ios-1","name":"iPhone","shared_screen":false,"owner_person_id":3,"owner_person_name":"Alex","claim_key":null,"device_key_ok":true}"#

    /// A registration whose answer moves the owner away from Alex (released
    /// at the house) runs the same blocking refresh as the house's word,
    /// without a second registration.
    func testARegistrationThatMovesTheOwnerRunsTheFullRefresh() async {
        let (shell, chat, _, house) = await claimedChat()
        defer { shell.stop(); house.release(16) }
        shell.navigate(.music)
        let epoch = shell.rebuildEpoch
        final class During { var text: String? }
        let during = During()
        shell.onOwnerRefresh = { [weak shell] in during.text = shell?.clearingText }
        house.registerAnswer = Self.registerReleased
        await shell.register()
        XCTAssertEqual(epoch + 1, shell.rebuildEpoch, "the screens were not rebuilt")
        XCTAssertEqual("Clearing Alex's things from this phone…", during.text)
        XCTAssertTrue(shell.navigation.path.isEmpty)
        XCTAssertNil(shell.clearingText)
        XCTAssertTrue(chat.rows.isEmpty)
        XCTAssertEqual(1, house.count("POST /api/devices/register"), "registered twice")
    }

    /// The same owner again, or a phone that was nobody's learning its owner,
    /// is not a change of hands: no blocking refresh.
    func testARegistrationThatKeepsOrFindsTheOwnerDoesNotRefresh() async {
        let (shell, _, _, house) = await claimedChat()
        defer { shell.stop(); house.release(16) }
        let epoch = shell.rebuildEpoch
        house.registerAnswer = Self.registerAlex
        await shell.register()
        XCTAssertEqual(epoch, shell.rebuildEpoch)
        // Released (one refresh), then found by Sam: nobody's things to hide.
        house.registerAnswer = Self.registerReleased
        await shell.register()
        XCTAssertEqual(epoch + 1, shell.rebuildEpoch)
        house.registerAnswer = Self.registerSam
        await shell.register()
        XCTAssertEqual(epoch + 1, shell.rebuildEpoch)
    }

    /// Marked a shared screen by the house: nothing personal may show, the
    /// same refresh.
    func testARegistrationThatMarksASharedScreenRunsTheFullRefresh() async {
        let (shell, _, _, house) = await claimedChat()
        defer { shell.stop(); house.release(16) }
        let epoch = shell.rebuildEpoch
        house.registerAnswer = Self.registerAlex.replacingOccurrences(
            of: #""shared_screen":false"#, with: #""shared_screen":true"#)
        await shell.register()
        XCTAssertEqual(epoch + 1, shell.rebuildEpoch)
    }

    /// "Start fresh" is a new asker at the house: the full refresh, and its
    /// registration (for the new key) runs once.
    func testStartingFreshRunsTheFullRefresh() async {
        let (shell, _, _, house) = await claimedChat()
        defer { shell.stop(); house.release(16) }
        let epoch = shell.rebuildEpoch
        house.registerAnswer = Self.registerReleased
        shell.startFreshOnThisPhone()
        let done = await awayEventually { shell.rebuildEpoch == epoch + 1 && shell.clearingText == nil }
        XCTAssertTrue(done, "no full refresh after starting fresh")
        XCTAssertEqual(1, house.count("POST /api/devices/register"))
    }

    // MARK: - the house's frame names the owner (decided by Main)

    /// The final shape (claim approval, 1.5.0): `{type, device_id,
    /// owner_person_id}` at the top level; nothing nested is read.
    func testTheOwnerAFrameNamesIsReadAtTheTopLevelOnly() {
        XCTAssertEqual(.some(.some(4)), ShellModel.ownerNamed(in: #"{"device_id":"ios-1","owner_person_id":4}"#))
        XCTAssertEqual(.some(.none), ShellModel.ownerNamed(in: #"{"type":"device_owner_changed","device_id":"ios-1","owner_person_id":null}"#))
        XCTAssertNil(ShellModel.ownerNamed(in: #"{"data":{"device_id":"ios-1","owner_person_id":null}}"#))
        XCTAssertNil(ShellModel.ownerNamed(in: #"{"payload":{"owner_person_id":7}}"#))
        XCTAssertNil(ShellModel.ownerNamed(in: #"{"body":{"owner_person_id":"8"}}"#))
        XCTAssertNil(ShellModel.ownerNamed(in: #"{"device_id":"ios-1"}"#), "not said: read as a change")
        XCTAssertNil(ShellModel.ownerNamed(in: "not json"))
    }

    /// The house sends the frame to every socket: one naming the owner the
    /// phone already holds moves the key (caches re-read) and nothing else.
    func testAFrameNamingTheOwnerThePhoneHoldsRunsNoRefresh() async {
        let (shell, chat, _, house) = await claimedChat()
        defer { shell.stop(); house.release(16) }
        let epoch = shell.rebuildEpoch
        let scope = shell.container.personScope.epoch
        shell.deviceOwnerEventArrived(StateEvent(
            type: "device_owner_changed",
            frame: #"{"type":"device_owner_changed","device_id":"ios-1","owner_person_id":3}"#))
        XCTAssertGreaterThan(shell.container.personScope.epoch, scope, "the key did not move")
        XCTAssertTrue(chat.rows.isEmpty)
        for _ in 0..<2000 { await Task.yield() }
        XCTAssertEqual(epoch, shell.rebuildEpoch, "a repeat of the owner it holds ran the blocking refresh")
        XCTAssertNil(shell.clearingText)

        // Released at the house: the refresh.
        shell.deviceOwnerEventArrived(StateEvent(
            type: "device_owner_changed",
            frame: #"{"type":"device_owner_changed","device_id":"ios-1","owner_person_id":null}"#))
        let done = await awayEventually { shell.rebuildEpoch == epoch + 1 && shell.clearingText == nil }
        XCTAssertTrue(done)
    }

    /// The house's word arrives while our own "not me" is out, and the claim
    /// is then refused: the phone still changed hands, so it refreshes.
    func testAFrameDuringARefusedClaimStillRefreshes() async {
        let (shell, _, _, house) = await claimedChat()
        defer { shell.stop(); house.release(16) }
        house.claimAnswer = "REFUSE"
        house.holdClaim = true
        let epoch = shell.rebuildEpoch
        let claim = Task { await claimHere(shell, personID: nil) }
        let sent = await awayEventually { house.seen.contains("PUT /api/devices/ios-1/person") }
        XCTAssertTrue(sent)
        shell.deviceOwnerEventArrived(StateEvent(
            type: "device_owner_changed",
            frame: #"{"type":"device_owner_changed","device_id":"ios-1","owner_person_id":4}"#))
        for _ in 0..<500 { await Task.yield() }
        XCTAssertEqual(epoch, shell.rebuildEpoch, "ran a second refresh beside the claim's")
        house.holdClaim = false
        house.release(4)
        let out = await claim.value
        XCTAssertFalse(out.ok)
        XCTAssertEqual(epoch + 1, shell.rebuildEpoch, "the refused claim hid the house's move")
    }

    /// A first claim of a nobody's phone: the house's echo can beat the
    /// PUT's answer. It is our own claim's news, so it runs no blocking
    /// refresh (core-0190 #4 follow-up).
    func testTheEchoOfAFirstClaimAheadOfItsAnswerRunsNoRefresh() async {
        let (shell, _, _, house) = await claimedChat()
        defer { shell.stop(); house.release(16) }
        _ = await claimHere(shell, personID: nil)
        XCTAssertNil(shell.owners.deviceOwner(for: server), "nobody's now")
        house.claimAnswer = #"{"device_id":"ios-1","name":"iPhone","owner_person_id":4,"owner_person_name":"Sam","claim_key":"sam-key-AAAAAAAAAAAA"}"#
        house.holdClaim = true
        let epoch = shell.rebuildEpoch
        let claim = Task { await claimHere(shell, personID: 4) }
        let sent = await awayEventually { house.seen.filter { $0 == "PUT /api/devices/ios-1/person" }.count == 2 }
        XCTAssertTrue(sent)
        shell.deviceOwnerEventArrived(StateEvent(
            type: "device_owner_changed",
            frame: #"{"type":"device_owner_changed","device_id":"ios-1","owner_person_id":4}"#))
        for _ in 0..<500 { await Task.yield() }
        XCTAssertNil(shell.clearingText, "the echo put the blocking screen up")
        house.holdClaim = false
        house.release(4)
        let out = await claim.value
        XCTAssertTrue(out.ok)
        for _ in 0..<500 { await Task.yield() }
        XCTAssertEqual(epoch, shell.rebuildEpoch, "the claim's own echo ran a blocking refresh")
        XCTAssertNil(shell.claimInFlight)
        XCTAssertEqual(4, shell.owners.deviceOwner(for: server)?.id)
    }

    /// R7F-IOS-ID-4: a phone that was someone's and is now said to be a
    /// shared screen (a chat read) gets the full refresh, admin ending.
    func testAnOwnedPhoneTurnedSharedRunsTheFullRefresh() async {
        let (shell, _, _, house) = await claimedChat()
        defer { shell.stop(); house.release(16) }
        let epoch = shell.rebuildEpoch
        shell.sharedScreenAnswered(true, for: server)
        let done = await awayEventually { shell.rebuildEpoch == epoch + 1 && shell.clearingText == nil }
        XCTAssertTrue(done, "a shared-screen answer on an owned phone ran no full refresh")
        // Said again: nothing more.
        shell.sharedScreenAnswered(true, for: server)
        for _ in 0..<500 { await Task.yield() }
        XCTAssertEqual(epoch + 1, shell.rebuildEpoch)
    }

    /// R7F-IOS-ID-4: a registration that moves the owner while our claim is
    /// behind the blocking screen marks it, so a refused claim still
    /// refreshes.
    func testARegistrationMoveDuringAClaimIsKeptForItsEnd() async {
        let (shell, _, _, house) = await claimedChat()
        defer { shell.stop(); house.release(16) }
        house.registerAnswer = #"{"device_id":"ios-1","name":"iPhone","owner_person_id":4,"owner_person_name":"Sam","shared_screen":false,"device_key_ok":true}"#
        let epoch = shell.rebuildEpoch
        XCTAssertTrue(shell.beginOwnerChange(to: nil))
        await shell.register()
        XCTAssertEqual(epoch, shell.rebuildEpoch, "no second refresh beside the claim's")
        await shell.finishOwnerChange(changed: false, registerAgain: false)
        XCTAssertEqual(epoch + 1, shell.rebuildEpoch, "the house's move was lost when the claim was refused")
    }

    /// R7F-IOS-ID-5: deleting the on-phone chats that leaves some behind says so.
    func testAFailedDeleteOfPhoneChatsIsSaid() async throws {
        let (shell, _, _, house) = await claimedChat()
        defer { shell.stop(); house.release(16) }
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("phone-chats-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer {
            try? FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: dir.path)
            try? FileManager.default.removeItem(at: dir)
        }
        try Data("{}".utf8).write(to: dir.appendingPathComponent("a.json"))
        // A folder nothing can be removed from.
        try FileManager.default.setAttributes([.posixPermissions: 0o555], ofItemAtPath: dir.path)
        shell.phoneChats = AssistantConversationStore(directory: dir)
        shell.deletePhoneChats()
        XCTAssertEqual(ShellStrings.someChatsNotDeleted, shell.toast?.text)
    }

    // MARK: - what an owner change ends

    /// Owner decision: an owner change ends the admin sign-in, the day's
    /// grant included. A first claim of a nobody's phone does not.
    func testAnOwnerChangeEndsTheAdminSignInButAFirstClaimDoesNot() async {
        let grants = InMemoryGrantShelf()
        let grant = StoredGrant(server: server, fingerprint: "fp", deviceID: deviceID,
                                expiresAtMs: .max, sealed: "c2VhbGVk")
        grants.writeGrant(grant)
        let (shell, _, _, house) = await claimedChat(grants: grants)
        defer { shell.stop(); house.release(16) }
        let out = await claimHere(shell, personID: nil)
        XCTAssertTrue(out.ok)
        XCTAssertNil(grants.readGrant(), "the day's admin grant outlived Alex's claim")

        // Nobody's phone now; Sam claims it: nothing to end.
        grants.writeGrant(grant)
        house.claimAnswer = #"{"device_id":"ios-1","name":"iPhone","owner_person_id":4,"owner_person_name":"Sam","claim_key":"sam-key-AAAAAAAAAAAA"}"#
        _ = await claimHere(shell, personID: 4)
        XCTAssertEqual(grant, grants.readGrant())
    }

    /// The old owner's song stops while it is still theirs: paused at the
    /// confirm, before the claim goes out.
    func testTheOwnersPlayerStopsBeforeTheClaimGoesOut() async {
        let builder: ShellPlayerBuilder = { box, id in
            PlayerModel(client: box.client, deviceID: id, engine: FakePlayerEngine(),
                        session: RecordingPlayerAudioSession(), nowPlaying: RecordingNowPlayingPublisher(),
                        clock: PlayerTestClock(nowMs: 10_000))
        }
        let (shell, _, _, house) = await claimedChat(player: builder)
        defer { shell.stop(); house.release(16) }
        guard let player = shell.player else { return XCTFail("no player") }
        player.play([PlayerSeed.transmission])
        XCTAssertTrue(player.isPlaying)
        house.holdClaim = true
        let claim = Task { await claimHere(shell, personID: nil) }
        let sent = await awayEventually { house.seen.contains("PUT /api/devices/ios-1/person") }
        XCTAssertTrue(sent)
        XCTAssertFalse(player.isPlaying, "the old owner's song played on into the claim")
        XCTAssertEqual(1, player.queue.count, "cleared before the claim landed")
        house.holdClaim = false
        house.release(4)
        _ = await claim.value
        XCTAssertTrue(player.queue.isEmpty, "the player was not cleared after the change")
    }

    /// A chat a notification asked to open was the old owner's.
    func testAnOwnerChangeForgetsAChatANotificationAskedFor() async {
        let (shell, _, _, house) = await claimedChat()
        defer { shell.stop(); house.release(16) }
        XCTAssertTrue(shell.container.requestChatThread(
            serverKey: AppContainer.serverKey(server), thread: 1, title: "my private chat"))
        _ = await claimHere(shell, personID: nil)
        XCTAssertNil(shell.container.takePendingChatThread())
    }

    /// A claim answered after whose phone it is moved was asked by the
    /// previous owner: its refusal is said as a toast, not drawn on the page
    /// as the new owner's.
    func testAClaimAnsweredAfterTheOwnerMovedIsNotDrawnOnThePage() async {
        let (shell, _, _, house) = await claimedChat()
        defer { shell.stop(); house.release(16) }
        let page = PeopleThisPhoneModel(shell: shell)
        defer { page.stop() }
        let alex = Person(id: 3, name: "Alex")
        page.show(alex)
        house.claimAnswer = "REFUSE"
        house.holdClaim = true
        page.press(alex, claim: false)
        let sent = await awayEventually { house.seen.contains("PUT /api/devices/ios-1/person") }
        XCTAssertTrue(sent)
        shell.deviceOwnerEventArrived(StateEvent(
            type: "device_owner_changed",
            frame: #"{"type":"device_owner_changed","device_id":"ios-1","owner_person_id":4}"#))
        house.holdClaim = false
        house.release(4)
        let answered = await awayEventually { !page.busy }
        XCTAssertTrue(answered)
        XCTAssertNil(page.refused, "the previous owner's refusal was drawn for the new state")
    }

    // MARK: - warned on every path; the phone's own chats (owner decisions)

    /// A shelf of on-phone chats in a folder of its own, with `count` saved.
    private func phoneChats(_ count: Int) -> AssistantConversationStore {
        let dir = FileManager.default.temporaryDirectory
            .appendingPathComponent("phone-chats-\(UUID().uuidString)", isDirectory: true)
        addTeardownBlock { try? FileManager.default.removeItem(at: dir) }
        let store = AssistantConversationStore(directory: dir)
        for i in 0..<count {
            _ = store.save(AssistantConversation(
                id: "c-\(i)", created: Int64(i), updated: Int64(i),
                messages: [AssistantMessage(from: .user, text: "hello \(i)", at: Int64(i))]))
        }
        return store
    }

    /// Every way a person changes the owner away from someone is warned —
    /// "not me", claiming the phone for someone else (the People page, the
    /// clear dialog's "this is me", Settings' "This phone belongs to", which
    /// all ask the same question) — and a first claim of a nobody's phone is
    /// not. The chats question follows the warning only when the phone holds
    /// chats of its own.
    func testEveryOwnerChangeAwayFromAPersonIsWarnedAndAsksAboutPhoneChatsOnlyWhenThereAreAny() async {
        let (shell, _, _, house) = await claimedChat()
        defer { shell.stop(); house.release(16) }
        let page = PeopleThisPhoneModel(shell: shell)
        defer { page.stop() }
        let alex = Person(id: 3, name: "Alex"), sam = Person(id: 4, name: "Sam")
        XCTAssertNotNil(shell.ownerChangeWarning(to: nil), "not me")
        XCTAssertNotNil(page.ownerChangeWarning(alex, claim: false), "not me, People")
        XCTAssertNotNil(page.ownerChangeWarning(sam, claim: true), "this is me on Sam's page or its clear dialog")
        XCTAssertNotNil(shell.ownerChangeWarning(to: 4), "Settings: this phone belongs to Sam")

        XCTAssertFalse(shell.asksAboutPhoneChats(to: nil), "no store: nothing to ask")
        shell.phoneChats = phoneChats(0)
        XCTAssertFalse(shell.asksAboutPhoneChats(to: nil), "no chats: nothing to ask")
        shell.phoneChats = phoneChats(2)
        XCTAssertTrue(shell.asksAboutPhoneChats(to: nil))
        XCTAssertTrue(page.asksAboutPhoneChats(sam, claim: true))
        XCTAssertFalse(shell.asksAboutPhoneChats(to: 3), "the same owner again changes nothing")

        // Nobody's phone now: a first claim is neither warned nor asked.
        _ = await claimHere(shell, personID: nil, phoneChats: .keep)
        XCTAssertNil(shell.ownerChangeWarning(to: 4))
        XCTAssertFalse(shell.asksAboutPhoneChats(to: 4))
    }

    /// "Delete" removes every on-phone chat for good, once the change went
    /// through; "Keep" leaves them.
    func testDeleteRemovesThePhonesChatsAndKeepLeavesThem() async {
        let (shell, _, _, house) = await claimedChat()
        defer { shell.stop(); house.release(16) }
        let kept = phoneChats(2)
        shell.phoneChats = kept
        _ = await claimHere(shell, personID: nil, phoneChats: .keep)
        XCTAssertEqual(2, kept.list().count, "Keep deleted them")

        // Alex claims it again (no warning: nobody's), then Sam takes it and
        // the person says Delete.
        house.claimAnswer = #"{"device_id":"ios-1","name":"iPhone","owner_person_id":3,"owner_person_name":"Alex","claim_key":"alex-key-AAAAAAAAA"}"#
        _ = await claimHere(shell, personID: 3)
        house.claimAnswer = #"{"device_id":"ios-1","name":"iPhone","owner_person_id":4,"owner_person_name":"Sam","claim_key":"sam-key-AAAAAAAAAAAA"}"#
        let out = await claimHere(shell, personID: 4, phoneChats: .delete)
        XCTAssertTrue(out.ok)
        XCTAssertTrue(kept.list().isEmpty, "Delete left the phone's chats")
    }

    /// Cancel never reaches the house (the view stops there), and a change
    /// the house refuses deletes nothing even after "Delete".
    func testARefusedChangeDeletesNothing() async {
        let (shell, _, _, house) = await claimedChat()
        defer { shell.stop(); house.release(16) }
        let chats = phoneChats(1)
        shell.phoneChats = chats
        house.claimAnswer = "REFUSE"
        let out = await claimHere(shell, personID: nil, phoneChats: .delete)
        XCTAssertFalse(out.ok)
        XCTAssertEqual(1, chats.list().count)
    }

    /// Through the People page's press, as the view sends it.
    func testThePagesPressCarriesTheAnswer() async {
        let (shell, _, _, house) = await claimedChat()
        defer { shell.stop(); house.release(16) }
        let chats = phoneChats(1)
        shell.phoneChats = chats
        let page = PeopleThisPhoneModel(shell: shell)
        defer { page.stop() }
        page.show(Person(id: 3, name: "Alex"))
        page.press(Person(id: 3, name: "Alex"), claim: false, phoneChats: .delete)
        let done = await awayEventually { !page.busy && chats.list().isEmpty }
        XCTAssertTrue(done, "the page's Delete did not reach the phone's chats")
    }

    /// Nobody at the phone (the house moving or releasing it, a registration
    /// answer, starting fresh with Keep): the chats are kept, always.
    func testAChangeNobodyAtThePhoneMadeNeverDeletesThePhonesChats() async {
        let (shell, _, _, house) = await claimedChat()
        defer { shell.stop(); house.release(16) }
        let chats = phoneChats(2)
        shell.phoneChats = chats
        let epoch = shell.rebuildEpoch
        shell.deviceOwnerEventArrived(StateEvent(
            type: "device_owner_changed",
            frame: #"{"type":"device_owner_changed","device_id":"ios-1","owner_person_id":4}"#))
        let refreshed = await awayEventually { shell.rebuildEpoch == epoch + 1 && shell.clearingText == nil }
        XCTAssertTrue(refreshed)
        XCTAssertEqual(2, chats.list().count, "the house's move deleted the phone's chats")

        house.registerAnswer = Self.registerReleased
        await shell.register()
        XCTAssertEqual(2, chats.list().count, "a registration deleted the phone's chats")
    }

    /// "Start fresh" with Delete removes them; with Keep they stay.
    func testStartingFreshCarriesTheAnswer() async {
        let (shell, _, _, house) = await claimedChat()
        defer { shell.stop(); house.release(16) }
        let chats = phoneChats(1)
        shell.phoneChats = chats
        XCTAssertNotNil(shell.ownerChangeWarning(to: nil), "the start-fresh confirm carries the warning")
        let epoch = shell.rebuildEpoch
        shell.startFreshOnThisPhone(phoneChats: .keep)
        let first = await awayEventually { shell.rebuildEpoch == epoch + 1 && shell.clearingText == nil }
        XCTAssertTrue(first, "the first start-fresh refresh never finished")
        XCTAssertEqual(1, chats.list().count, "Keep deleted them")
        shell.startFreshOnThisPhone(phoneChats: .delete)
        XCTAssertEqual(1, chats.list().count, "deleted before the blocking screen went up")
        let gone = await awayEventually { chats.list().isEmpty && shell.clearingText == nil }
        XCTAssertTrue(gone)
    }

    // MARK: - forget the token: the keys first (R7 delta, item 4)

    func testForgetTheTokenWipesTheAwayKeysBeforeTheHouseAnswers() async {
        let (shell, _, store, house) = await claimedChat()
        defer { shell.stop(); house.release(16) }
        XCTAssertNotNil(shell.container.awayKeys.enrolment(for: server))
        house.holdAway = true
        let forgetting = Task { await shell.forgetTheTokenAfterParting() }
        let sent = await awayEventually { house.seen.contains("DELETE /api/away/enroll") }
        XCTAssertTrue(sent, "the house was not told")
        XCTAssertNil(shell.container.awayKeys.enrolment(for: server), "the keys waited for the house")
        XCTAssertTrue(shell.forgettingToken, "the button is not busy")
        XCTAssertEqual("household-abc", store.token(for: server), "the token went before the house was told")
        house.holdAway = false
        house.release(4)
        await forgetting.value
        XCTAssertNil(store.token(for: server))
        XCTAssertFalse(shell.forgettingToken)
        XCTAssertEqual("device-key-AAAAAAAAAAAA", shell.container.deviceKeys.deviceKey(for: server))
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

    func testTheOwnerEventReadsTheIdAtTheTopLevelOnly() {
        XCTAssertEqual("ios-1", ShellModel.deviceIDNamed(in: #"{"type":"device_owner_changed","device_id":"ios-1","owner_person_id":3}"#))
        XCTAssertNil(ShellModel.deviceIDNamed(in: #"{"type":"device_owner_changed","data":{"device_id":"ios-1"}}"#))
        XCTAssertNil(ShellModel.deviceIDNamed(in: #"{"type":"device_owner_changed","payload":{"device_id":"ios-1"}}"#))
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

    /// "Forget the token" withdraws the phone's shared calendars at that
    /// house too, while the token still works (Android parity).
    func testForgetTheTokenWithdrawsTheSharedCalendarsFirst() async {
        let (shell, _, store, house) = await claimedChat()
        defer { shell.stop(); house.release(16) }
        final class Seen { var servers: [String] = []; var tokenThen: [String?] = [] }
        let seen = Seen()
        shell.beforeForgetting = { url in
            seen.servers.append(url)
            seen.tokenThen.append(store.token(for: url))
        }
        await shell.forgetTheTokenAfterParting()
        XCTAssertEqual([server], seen.servers.map { ServerCredentials.normalize($0) })
        XCTAssertEqual(["household-abc"], seen.tokenThen, "the calendars went after the token")
        XCTAssertNil(store.token(for: server))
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
        XCTAssertEqual(deviceID, shell.watchedDeviceID)
        let revisionBefore = shell.ownerRevision

        shell.startFreshOnThisPhone()
        XCTAssertFalse(shell.needsAdminToReconnect)
        XCTAssertNil(keys.deviceKey(for: server))
        XCTAssertNotNil(keys.startedOverID(for: server))
        XCTAssertNotEqual(deviceID, shell.deviceID, "started fresh under the same id")
        XCTAssertEqual(shell.deviceID, shell.watchedDeviceID)
        XCTAssertGreaterThan(shell.ownerRevision, revisionBefore, "a screen watching the id was not told it moved")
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
