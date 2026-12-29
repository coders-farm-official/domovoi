import XCTest
@testable import DomovoiKit

/// "Chats follow the person" (V133, owner decision 2026-12-28), the iPhone's
/// half: the new fields decode and old houses still do, the words are the
/// dashboard's and appear only where the house says it does this, a claim card
/// says what a yes shows only when this phone is confirmed, and the chat list
/// is read again after a spoken turn (that one is in ChatMoreModelTests).
@MainActor
final class ChatFollowPersonTests: XCTestCase {

    private let server = "http://192.168.1.20:6369"

    override func setUp() {
        super.setUp()
        StubURLProtocol.reset()
    }

    private func decode<T: Decodable>(_ type: T.Type, _ json: String) throws -> T {
        try JSONDecoder().decode(type, from: Data(json.utf8))
    }

    // MARK: - decoding, with and without the fields

    func testAThreadDecodesWithAndWithoutFollows() throws {
        let with = try decode(ChatThread.self, #"{"id":1,"shared":false,"mine":true,"follows":true}"#)
        XCTAssertEqual(with.follows, true)
        XCTAssertEqual(try decode(ChatThread.self, #"{"id":1,"follows":false}"#).follows, false)
        XCTAssertNil(try decode(ChatThread.self, #"{"id":1,"shared":false}"#).follows, "an older house")
        XCTAssertNil(try decode(ChatThread.self, #"{"id":1,"follows":"yes"}"#).follows, "a wrong type is no answer")
        XCTAssertEqual(with.withAccess(of: with).follows, true)
        // The messages answer's thread carries it too.
        let list = try decode(ChatMessageList.self, #"{"messages":[],"thread":{"id":2,"follows":true}}"#)
        XCTAssertEqual(list.thread?.follows, true)
    }

    func testADeviceRowAndAPersonsDeviceRowDecodeChatsFollow() throws {
        XCTAssertEqual(try decode(DeviceRegistry.DeviceRow.self, #"{"device_id":"d","chats_follow":true}"#).chatsFollow, true)
        XCTAssertEqual(try decode(DeviceRegistry.DeviceRow.self, #"{"device_id":"d","chats_follow":false}"#).chatsFollow, false)
        XCTAssertNil(try decode(DeviceRegistry.DeviceRow.self, #"{"device_id":"d"}"#).chatsFollow)
        XCTAssertEqual(try decode(PersonDeviceRow.self, #"{"device_id":"d","chats_follow":true}"#).chatsFollow, true)
        XCTAssertNil(try decode(PersonDeviceRow.self, #"{"device_id":"d"}"#).chatsFollow)
    }

    func testTheStoredOwnerKeepsChatsFollowFromTheAnswerAndOldAnswersStillStore() throws {
        let confirmed = ownerAnswer(
            ["owner_person_id": 4, "owner_person_name": "Alex", "chats_follow": true], before: nil, heldKey: nil)
        XCTAssertEqual(confirmed?.owner?.chatsFollow, true)
        let waiting = ownerAnswer(
            ["owner_person_id": 4, "owner_person_name": "Alex", "chats_follow": false], before: nil, heldKey: nil)
        XCTAssertEqual(waiting?.owner?.chatsFollow, false)
        let older = ownerAnswer(["owner_person_id": 4, "owner_person_name": "Alex"], before: nil, heldKey: nil)
        XCTAssertNil(older?.owner?.chatsFollow)
        // An owner saved before the field existed still reads back.
        let saved = try JSONEncoder().encode(DeviceOwner(id: 4, name: "Alex"))
        XCTAssertNil(try JSONDecoder().decode(DeviceOwner.self, from: saved).chatsFollow)
        let old = try decode(DeviceOwner.self, #"{"id":4,"name":"Alex"}"#)
        XCTAssertEqual(old, DeviceOwner(id: 4, name: "Alex"))
    }

    func testTheFeatureFlagIsReadFromTheHousesList() {
        let features = HouseFeatures(server: { "http://192.168.1.20:6369" })
        features.set(["house_id", "chats_follow_person"], for: "http://192.168.1.20:6369")
        XCTAssertEqual(features.has(HouseFeatures.chatsFollowPerson), true)
        features.set(["house_id"], for: "http://192.168.1.20:6369")
        XCTAssertEqual(features.has(HouseFeatures.chatsFollowPerson), false)
        features.set(nil, for: "http://192.168.1.20:6369")
        XCTAssertNil(features.has(HouseFeatures.chatsFollowPerson))
    }

    // MARK: - the words, with the flag on and off

    func testTheWordsAreTheDashboards() {
        XCTAssertEqual(ChatPrivacyStrings.followsLine, "Private · only you and the house's admins can see it")
        XCTAssertEqual(ChatPrivacyStrings.followsAdminLine, "Private · only its owner and the house's admins can see it")
        XCTAssertEqual(
            ChatPrivacyStrings.unshareFollowsAsk,
            "Stop sharing? Other people's phones and browsers won't see this chat any more, including anything they wrote in it.")
        XCTAssertEqual(ChatPrivacyStrings.unsharedFollowsToast, "private again")
        XCTAssertEqual(
            ChatPrivacyStrings.followOn("Alex"),
            "New chats you type while signed in as Alex also show on Alex's other confirmed phones and browsers. "
                + "Older chats, chats made by voice and chats made without signing in stay where they are.")
        // Today's words are untouched.
        XCTAssertEqual(ChatPrivacyStrings.privateLine, "Private · only this device and the house's admins can see it")
        XCTAssertEqual(ChatPrivacyStrings.unsharedToast, "private to this device again")
    }

    func testTheNotConfirmedNoteNamesThisAppsButtons() {
        let note = ChatPrivacyStrings.followOff("Alex")
        XCTAssertTrue(note.contains("\u{201C}not me\u{201D}"))
        XCTAssertTrue(note.contains("\u{201C}this is me\u{201D}"))
        XCTAssertTrue(note.contains("Settings → Phones & browsers"))
        XCTAssertTrue(note.hasPrefix("This phone doesn't show Alex's chats from other devices."))
        XCTAssertFalse(note.contains("browser's"), "no browser-only words")
    }

    func testTheLineSaysWhoItIsFor() {
        func line(_ shared: Bool, _ screen: Bool, _ follows: Bool, _ mine: Bool) -> String {
            ChatPrivacyRules.line(shared: shared, sharedScreen: screen, follows: follows, mine: mine)
        }
        XCTAssertEqual(line(false, false, true, true), ChatPrivacyStrings.followsLine)
        XCTAssertEqual(line(false, false, true, false), ChatPrivacyStrings.followsAdminLine)
        XCTAssertEqual(line(false, false, false, true), ChatPrivacyStrings.privateLine, "not following: today's words")
        XCTAssertEqual(ChatPrivacyRules.line(shared: false, sharedScreen: false), ChatPrivacyStrings.privateLine)
        XCTAssertEqual(line(true, false, true, true), ChatPrivacyStrings.sharedLine, "shared wins")
        XCTAssertEqual(line(false, true, true, true), ChatPrivacyStrings.sharedScreenLine, "a shared screen wins")
    }

    func testTheThreadsOwnFieldDecidesTheWordsAndTheHouseFlagDoesNot() {
        let follower = ChatThread(id: 1, shared: false, mine: true, follows: true)
        XCTAssertTrue(ChatPrivacyRules.follows(follower))
        XCTAssertFalse(ChatPrivacyRules.follows(ChatThread(id: 1, shared: false, follows: false)))
        XCTAssertFalse(ChatPrivacyRules.follows(ChatThread(id: 1, shared: false)))
        XCTAssertFalse(ChatPrivacyRules.follows(nil))
        XCTAssertEqual(ChatPrivacyRules.unshareAsk(follows: true), ChatPrivacyStrings.unshareFollowsAsk)
        XCTAssertEqual(ChatPrivacyRules.unshareAsk(follows: false), ChatPrivacyStrings.unshareAsk)
        XCTAssertEqual(ChatPrivacyRules.unsharedToast(follows: true), "private again")
        XCTAssertEqual(ChatPrivacyRules.unsharedToast(follows: false), "private to this device again")
    }

    func testTheNoteUnderTheListSaysConfirmedOrNotAndOtherwiseNothing() {
        func note(has: Bool? = true, _ owner: DeviceOwner?, shared: Bool = false, pending: Bool = false) -> String? {
            ChatPrivacyRules.followNote(houseHas: has, owner: owner, sharedScreen: shared, keyPending: pending)
        }
        let yes = DeviceOwner(id: 4, name: "Alex", chatsFollow: true)
        let no = DeviceOwner(id: 4, name: "Alex", chatsFollow: false)
        XCTAssertEqual(note(yes), ChatPrivacyStrings.followOn("Alex"))
        XCTAssertEqual(note(no), ChatPrivacyStrings.followOff("Alex"))
        XCTAssertNil(note(nil), "nobody signed in")
        XCTAssertNil(note(DeviceOwner(id: 4, name: "Alex")), "a house that doesn't say")
        XCTAssertNil(note(has: false, yes), "a house whose list lacks the flag")
        XCTAssertNil(note(yes, shared: true), "a shared screen")
        XCTAssertNil(note(no, pending: true), "the key's own card says it")
        XCTAssertEqual(note(has: nil, yes), ChatPrivacyStrings.followOn("Alex"), "no list: the field says it")
    }

    func testThePhoneWithoutADeviceKeyOrBeforeSetupIsToldNothing() {
        let no = DeviceOwner(id: 4, name: "Alex", chatsFollow: false)
        func note(key: Bool, setup: Bool?) -> String? {
            ChatPrivacyRules.followNote(houseHas: true, owner: no, sharedScreen: false, keyPending: false,
                                        hasDeviceKey: key, setupComplete: setup)
        }
        XCTAssertEqual(note(key: true, setup: true), ChatPrivacyStrings.followOff("Alex"))
        XCTAssertEqual(note(key: true, setup: nil), ChatPrivacyStrings.followOff("Alex"), "the phone can't tell")
        XCTAssertNil(note(key: false, setup: true), "nothing to press can help a phone with no key")
        XCTAssertNil(note(key: true, setup: false), "the house isn't set up yet")
    }

    func testTheModelSaysNothingToAKeylessPhone() async {
        let owner = DeviceOwner(id: 4, name: "Alex", chatsFollow: false)
        let keyed = rig(houseList: ["chats_follow_person"], threadJSON: thread(""), patchJSON: "{}")
        XCTAssertEqual(keyed.followNote(owner: owner, keyPending: false), ChatPrivacyStrings.followOff("Alex"))
        XCTAssertNil(keyed.followNote(owner: owner, keyPending: false, setupComplete: false))
        let keyless = rig(houseList: ["chats_follow_person"], threadJSON: thread(""), patchJSON: "{}", key: false)
        XCTAssertNil(keyless.followNote(owner: owner, keyPending: false))
    }

    // MARK: - the open chat, through the model

    private func rig(houseList: [String]?, threadJSON: String, patchJSON: String, key: Bool = true,
                     listAnswers: Shared<[String]>? = nil, messagesJSON: Shared<String>? = nil, served: Shared<Int>? = nil) -> ChatModel {
        let threads = listAnswers ?? Shared<[String]>([threadJSON])
        StubURLProtocol.dispatch { request in
            guard let url = request.url else { return .json("{}", status: 404) }
            if url.path == "/api/health" {
                let challenge = URLComponents(url: url, resolvingAgainstBaseURL: false)?
                    .queryItems?.first { $0.name == "challenge" }?.value
                return .json((try? TestIdentity.real.healthBody(challenge: challenge)) ?? "{}")
            }
            let method = request.httpMethod ?? "GET"
            if method == "GET", url.path == "/api/chat/threads" {
                return .json(#"{"threads":[\#(threads.current.joined(separator: ","))]}"#)
            }
            if method == "GET", url.path.hasSuffix("/messages") {
                let body = messagesJSON?.current ?? #"{"messages":[]}"#
                served?.mutate { $0 += 1 }
                return .json(body)
            }
            if url.path == "/api/auth/login" {
                return .json(#"{"ok":true,"token":"\#(String(repeating: "a", count: 64))","idle_timeout_min":60}"#)
            }
            if method == "PATCH" { return .json(patchJSON) }
            return .json("{}")
        }
        let store = InMemoryShellStore(serverURL: server, token: "household-abc")
        store.trustServer(server, identity: TestIdentity.real.pin)
        let keys = DeviceKeyStore()
        if key { keys.rememberDeviceKey("dk-chat-GGGGGGGGGGGGGGGGGGGGGGGGGGGGGGGGGGG", for: server) }
        let container = AppContainer(
            store: store, vault: TokenVault(items: InMemoryKeychain()), lock: HouseholdLock(), clock: { 0 },
            configuration: StubURLProtocol.session(timeout: 1), deviceKeys: keys
        )
        container.houseFeatures.set(houseList, for: server)
        rigContainer = container
        return ChatModel(
            in: container, deviceID: "ios-1", pins: ChatPinBook(place: SavedStateBox()), wait: { _ in },
            privateNote: ChatPrivateNoteBook()
        )
    }

    /// The container the last ``rig`` built, for a test that signs admin in.
    private var rigContainer: AppContainer?

    private func thread(_ extra: String) -> String {
        #"{"id":6,"title":"T","updated_at":"2026-11-25T10:00:00+00:00","message_count":1,"shared":false,"#
            + #""mine":true,"can_write":true,"can_share":true,"can_delete":true\#(extra)}"#
    }

    private func opened(_ model: ChatModel) async -> ChatModel {
        model.start()
        await settleOnWall({ model.rows.count == 1 }, "the list")
        model.open(model.rows[0])
        return model
    }

    func testAFollowedChatSaysItIsForYouAndStopSharingAsksTheNewQuestion() async {
        let patch = #"{"ok":true,"id":6,"shared":false,"mine":true,"can_write":true,"can_share":true,"can_delete":true,"follows":true}"#
        let model = await opened(rig(houseList: ["chats_follow_person"], threadJSON: thread(#","follows":true"#), patchJSON: patch))
        XCTAssertEqual(model.privacyLine, ChatPrivacyStrings.followsLine)
        XCTAssertEqual(model.unshareAsk, ChatPrivacyStrings.unshareFollowsAsk)
        model.shareSwitched(false)
        XCTAssertTrue(model.unsharing)
        model.confirmUnshare()
        await settleOnWall({ model.toast != nil }, "the toast")
        XCTAssertEqual(model.toast, "private again")
        XCTAssertEqual(model.privacyLine, ChatPrivacyStrings.followsLine)
    }

    func testAnAdminReadingAFollowedChatIsToldItsOwnersAndAdmins() async {
        let json = #"{"id":6,"title":"T","message_count":1,"shared":false,"mine":false,"can_write":false,"admin_view":true,"follows":true}"#
        let model = await opened(rig(houseList: ["chats_follow_person"], threadJSON: json, patchJSON: "{}"))
        XCTAssertEqual(model.privacyLine, ChatPrivacyStrings.followsAdminLine)
    }

    func testAChatOnlyOnThisDeviceKeepsTodaysWords() async {
        let patch = #"{"ok":true,"id":6,"shared":false,"mine":true,"can_write":true,"can_share":true,"can_delete":true,"follows":false}"#
        let model = await opened(rig(houseList: ["chats_follow_person"], threadJSON: thread(#","follows":false"#), patchJSON: patch))
        XCTAssertEqual(model.privacyLine, ChatPrivacyStrings.privateLine)
        XCTAssertEqual(model.unshareAsk, ChatPrivacyStrings.unshareAsk)
        model.shareSwitched(false)
        model.confirmUnshare()
        await settleOnWall({ model.toast != nil }, "the toast")
        XCTAssertEqual(model.toast, "private to this device again")
    }

    func testAHouseThatSaysNothingAboutFollowingKeepsTodaysWordsExactly() async {
        // No `follows` field on the thread: today's words, whatever the list says.
        for list in [["house_id"], nil] as [[String]?] {
            let model = await opened(rig(houseList: list, threadJSON: thread(""), patchJSON: "{}"))
            XCTAssertEqual(model.privacyLine, ChatPrivacyStrings.privateLine)
            XCTAssertEqual(model.unshareAsk, ChatPrivacyStrings.unshareAsk)
        }
        // The list note is the flag's.
        let model = await opened(rig(houseList: ["house_id"], threadJSON: thread(""), patchJSON: "{}"))
        XCTAssertNil(model.followNote(owner: DeviceOwner(id: 4, name: "Alex", chatsFollow: true), keyPending: false))
    }

    func testTheServersFollowsFieldIsTheAuthorityEvenWhenTheListLacksTheFlag() async {
        let model = await opened(rig(houseList: ["house_id"], threadJSON: thread(#","follows":true"#), patchJSON: "{}"))
        XCTAssertEqual(model.privacyLine, ChatPrivacyStrings.followsLine)
    }

    // MARK: - after a spoken turn

    func testAChatThatStoppedFollowingDoesNotKeepTheOldWordsWhileTheListIsRead() async {
        let answers = Shared<[String]>([thread(#","follows":true"#)])
        let model = await opened(rig(houseList: ["chats_follow_person"], threadJSON: "", patchJSON: "{}", listAnswers: answers))
        XCTAssertEqual(model.privacyLine, ChatPrivacyStrings.followsLine)
        // The house's next answer: the spoken turn took it off the person.
        answers.set([thread(#","follows":false"#)])
        model.spokenTurnDone()
        XCTAssertEqual(model.privacyLine, ChatPrivacyStrings.privateLine, "the gap: no stale 'only you' line")
        XCTAssertEqual(model.unshareAsk, ChatPrivacyStrings.unshareAsk)
        await settleOnWall({ model.openAccess?.follows == false }, "the list read again")
        XCTAssertEqual(model.privacyLine, ChatPrivacyStrings.privateLine)
    }

    private func messages(follows: Bool?, id: Int = 6) -> String {
        guard let follows else { return #"{"messages":[]}"# }
        return #"{"messages":[],"thread":{"id":\#(id),"shared":false,"mine":true,"can_write":true,"can_share":true,"can_delete":true,"follows":\#(follows)}}"#
    }

    func testAMessagesAnswerWithTheThreadBringsTheWordBackAfterASpokenTurn() async {
        let answers = Shared<[String]>([thread(#","follows":true"#)])
        let body = Shared<String>(messages(follows: nil))
        let served = Shared<Int>(0)
        let model = await opened(rig(houseList: ["chats_follow_person"], threadJSON: "", patchJSON: "{}",
                                     listAnswers: answers, messagesJSON: body, served: served))
        await settleOnWall({ served.current >= 1 }, "the first read of the chat")
        XCTAssertEqual(model.privacyLine, ChatPrivacyStrings.followsLine)
        // The turn didn't take it off the person; the list row is slow, the chat's own answer is not.
        body.set(messages(follows: true))
        answers.set([thread(#","follows":false"#)])   // the list row can't be what brings it back
        model.spokenTurnDone()
        XCTAssertEqual(model.privacyLine, ChatPrivacyStrings.privateLine, "the gap")
        await settleOnWall({ model.openAccess?.follows == false }, "the list read again")
        model.open(thread: 6, title: "T")
        await settleOnWall({ model.openAccess?.follows == true }, "the chat's own answer")
        XCTAssertEqual(model.privacyLine, ChatPrivacyStrings.followsLine)
    }

    /// A list read that started before the spoken turn holds the chat as it was.
    /// Held on the wire, it is cancelled by the turn's own re-read and never
    /// clears the mark; and a landing marked older than the turn cannot.
    func testAListReadFromBeforeTheTurnDoesNotClearTheMark() async {
        let answers = Shared<[String]>([thread(#","follows":true"#)])
        let body = Shared<String>(messages(follows: nil))
        let served = Shared<Int>(0)
        let model = await opened(rig(houseList: ["chats_follow_person"], threadJSON: "", patchJSON: "{}",
                                     listAnswers: answers, messagesJSON: body, served: served))
        await settleOnWall({ served.current >= 1 }, "the first read of the chat")
        let before = model.threads.landedFetch
        XCTAssertGreaterThan(before, 0, "the landed list says which request it came from")
        model.spokenTurnDone()
        // The data held now is the pre-turn row, from a request older than the turn's own.
        XCTAssertLessThan(model.threads.landedFetch, model.threads.fetches)
        XCTAssertEqual(model.privacyLine, ChatPrivacyStrings.privateLine, "the mark holds until the turn's own read lands")
        // A list landing now, in this same turn, holds the pre-turn row: its
        // request is older than the mark, so it must not clear it. (Without
        // the guard this row, which follows, would bring the word back.)
        model.listLanded(\.threads)
        XCTAssertEqual(model.privacyLine, ChatPrivacyStrings.privateLine, "an older request cannot clear the mark")
        await settleOnWall({ model.threads.landedFetch == model.threads.fetches }, "the turn's own read")
        XCTAssertEqual(model.privacyLine, ChatPrivacyStrings.followsLine)
    }

    func testAnAnswerWithNoThreadRecoversThroughTheRefreshedListRow() async {
        let answers = Shared<[String]>([thread(#","follows":true"#)])
        let served = Shared<Int>(0)
        let body = Shared<String>(messages(follows: nil))
        let model = await opened(rig(houseList: ["chats_follow_person"], threadJSON: "", patchJSON: "{}",
                                     listAnswers: answers, messagesJSON: body, served: served))
        await settleOnWall({ served.current >= 1 }, "the first read of the chat")
        model.spokenTurnDone()
        XCTAssertEqual(model.privacyLine, ChatPrivacyStrings.privateLine, "the gap")
        // The list is read again and the chat still follows.
        await settleOnWall({ model.privacyLine == ChatPrivacyStrings.followsLine }, "the list row")
    }

    func testOpeningAnotherChatClearsTheMark() async {
        let answers = Shared<[String]>([thread(#","follows":true"#)])
        let served = Shared<Int>(0)
        let body = Shared<String>(messages(follows: nil))
        let model = await opened(rig(houseList: ["chats_follow_person"], threadJSON: "", patchJSON: "{}",
                                     listAnswers: answers, messagesJSON: body, served: served))
        await settleOnWall({ served.current >= 1 }, "the first read of the chat")
        model.spokenTurnDone()
        XCTAssertEqual(model.privacyLine, ChatPrivacyStrings.privateLine)
        model.startNewChat()
        model.open(thread: 6, title: "T")
        // Reopened: the mark was dropped when the chat opened, so the list row speaks at once.
        XCTAssertEqual(model.privacyLine, ChatPrivacyStrings.followsLine)
        model.spokenTurnDone()
        model.closeChat()
        model.open(thread: 6, title: "T")
        XCTAssertEqual(model.privacyLine, ChatPrivacyStrings.followsLine, "a closed and reopened chat starts clean")
    }

    // MARK: - the approval card

    func testAClaimCardSaysWhatYesShowsOnlyWhenThisPhoneIsConfirmedForThatPerson() {
        let claim = ClaimApproverRow(id: "r1", kind: "claim", personID: 4, askerName: "Tablet", askerKind: "browser",
                                     matchCode: "4821")
        let confirmed = DeviceOwner(id: 4, name: "Alex", chatsFollow: true)
        XCTAssertEqual(
            ClaimStrings.claimDetail(claim, owner: confirmed),
            "Saying yes lets it see and write in the new chats you type while signed in. It should show the code 4821.")
        let code = "It should show the code 4821."
        XCTAssertEqual(ClaimStrings.claimDetail(claim, owner: DeviceOwner(id: 4, name: "Alex", chatsFollow: false)), code)
        XCTAssertEqual(ClaimStrings.claimDetail(claim, owner: DeviceOwner(id: 4, name: "Alex")), code, "an older house")
        XCTAssertEqual(ClaimStrings.claimDetail(claim, owner: nil), code)
        XCTAssertEqual(ClaimStrings.claimDetail(claim, owner: DeviceOwner(id: 5, name: "Sam", chatsFollow: true)), code,
                       "another person's card")
        let newPerson = ClaimApproverRow(id: "r2", kind: "new_person", personID: 4, matchCode: "4821")
        XCTAssertEqual(ClaimStrings.claimDetail(newPerson, owner: confirmed), code, "not a claim")
        let key = ClaimApproverRow(id: "r3", kind: "device_key", personID: 4)
        XCTAssertNil(ClaimStrings.claimDetail(key, owner: confirmed))
        // A live admin on a phone that isn't confirmed for that person: the web's sentence.
        let adminLine = "If none of their phones or browsers shows their chats yet, saying yes lets this one see "
            + "and write in the new chats they type while signed in."
        XCTAssertEqual(ClaimStrings.adminYesShowsChats, adminLine)
        XCTAssertEqual(ClaimStrings.claimDetail(claim, owner: nil, adminLive: true), adminLine + " " + code)
        XCTAssertEqual(ClaimStrings.claimDetail(claim, owner: DeviceOwner(id: 4, name: "Alex", chatsFollow: false),
                                                adminLive: true), adminLine + " " + code)
        XCTAssertEqual(ClaimStrings.claimDetail(claim, owner: confirmed, adminLive: true),
                       ClaimStrings.yesShowsChats + " " + code, "a confirmed phone says its own sentence, once")
        XCTAssertEqual(ClaimStrings.claimDetail(newPerson, owner: nil, adminLive: true), code, "not a claim")
        XCTAssertNil(ClaimStrings.claimDetail(key, owner: nil, adminLive: true))
        let noCode = ClaimApproverRow(id: "r4", kind: "claim", personID: 4)
        XCTAssertEqual(ClaimStrings.claimDetail(noCode, owner: confirmed), ClaimStrings.yesShowsChats)
    }
}

/// The two call sites in the app draw what the Kit decides: the source says so
/// (a view can't be asked, and a call site dropped by mistake would put the
/// old words back).
final class ChatFollowCallSiteTests: XCTestCase {

    private func source(_ path: String) throws -> String {
        // …/ios/Packages/DomovoiKit/Tests/DomovoiKitTests/<this file> → …/ios/
        var url = URL(fileURLWithPath: #filePath)
        for _ in 0..<5 { url.deleteLastPathComponent() }
        return try String(contentsOf: url.appendingPathComponent(path), encoding: .utf8)
    }

    func testTheClaimCardAsksClaimDetailWithTheLiveAdminState() throws {
        let view = try source("Domovoi/Claims/ClaimViews.swift")
        XCTAssertTrue(view.contains("ClaimStrings.claimDetail(row, owner: claims.approverOwner, adminLive: claims.adminLive)"))
        XCTAssertFalse(view.contains("row.matchCode.map(ClaimStrings.shouldShowCode)"), "the old line is gone")
    }

    func testTheChatListAsksFollowNoteWithTheKeyAndSetupState() throws {
        let view = try source("Domovoi/Chat/ChatView.swift")
        XCTAssertTrue(view.contains("chat.followNote("))
        XCTAssertTrue(view.contains("setupComplete: model.unclaimed.setupComplete"))
    }

    func testTheSpokenTurnReachesTheChatModel() throws {
        let view = try source("Domovoi/Chat/ChatConversationView.swift")
        XCTAssertTrue(view.contains("spokenTurnDone: { [weak chat] in chat?.spokenTurnDone() }"))
    }
}

/// The admin signal a failed reply's wording reads: only a live session counts
/// (a day grant kept on the phone is not one), and it is observable.
@MainActor
final class ChatAdminLiveTests: XCTestCase {

    private let server = "http://192.168.1.20:6369"

    override func setUp() {
        super.setUp()
        StubURLProtocol.reset()
    }

    private func make() -> (ChatModel, AppContainer) {
        StubURLProtocol.dispatch { request in
            guard let url = request.url else { return .json("{}", status: 404) }
            if url.path == "/api/health" {
                let challenge = URLComponents(url: url, resolvingAgainstBaseURL: false)?
                    .queryItems?.first { $0.name == "challenge" }?.value
                return .json((try? TestIdentity.real.healthBody(challenge: challenge)) ?? "{}")
            }
            if url.path == "/api/auth/login" {
                return .json(#"{"ok":true,"token":"\#(String(repeating: "a", count: 64))","idle_timeout_min":60}"#)
            }
            return .json(#"{"threads":[]}"#)
        }
        let store = InMemoryShellStore(serverURL: server, token: "household-abc")
        store.trustServer(server, identity: TestIdentity.real.pin)
        let container = AppContainer(
            store: store, vault: TokenVault(items: InMemoryKeychain()), lock: HouseholdLock(), clock: { 0 },
            configuration: StubURLProtocol.session(timeout: 1), deviceKeys: DeviceKeyStore()
        )
        let model = ChatModel(
            in: container, deviceID: "ios-1", pins: ChatPinBook(place: SavedStateBox()), wait: { _ in },
            privateNote: ChatPrivateNoteBook()
        )
        return (model, container)
    }

    func testAdminLiveIsFalseWithoutASessionAndTrueAfterASignIn() async {
        let (model, container) = make()
        XCTAssertFalse(model.adminLive, "no live session (a day grant kept on the phone opens only with Face ID)")
        let result = await container.admin.signIn(password: "right-password", label: "phone")
        XCTAssertEqual(result, .ok)
        XCTAssertTrue(model.adminLive)
        await container.admin.signOut()
        XCTAssertFalse(model.adminLive)
    }

    func testTheAdminSignalMovesOnSignOutSoTheBubbleRedraws() async {
        let (model, container) = make()
        _ = await container.admin.signIn(password: "right-password", label: "phone")
        let fired = Shared(false)
        withObservationTracking({ _ = model.adminLive }, onChange: { fired.set(true) })
        XCTAssertFalse(fired.current)
        await container.admin.signOut()
        // What the screen does when the panel's state moves.
        model.adminMoved()
        XCTAssertTrue(fired.current, "a reader of adminLive is told")
        XCTAssertFalse(model.adminLive)
    }

    func testThePanelStateMovesOnSignOutAndTheChatScreensTellTheModel() async throws {
        let (_, container) = make()
        let panel = AdminModel(session: container.admin)
        _ = await container.admin.signIn(password: "right-password", label: "phone")
        await settleOnWall({ panel.state != .signedOut }, "the panel sees the sign-in")
        let signedIn = panel.state
        await container.admin.signOut()
        await settleOnWall({ panel.state != signedIn }, "the panel sees the sign-out")
        XCTAssertEqual(panel.state, .signedOut)
        // …and both chat screens hand that to the model.
        var url = URL(fileURLWithPath: #filePath)
        for _ in 0..<5 { url.deleteLastPathComponent() }
        for path in ["Domovoi/Chat/ChatView.swift", "Domovoi/Chat/AwayChatView.swift"] {
            let text = try String(contentsOf: url.appendingPathComponent(path), encoding: .utf8)
            XCTAssertTrue(text.contains(".onChange(of: model.admin.state) { _, _ in chat?.adminMoved() }"), path)
        }
    }
}

/// The core's video failure sentences no longer say "vision model" or "chat
/// model" (domovoi/chat_video/context.py, 2026-12-28). Nothing on the phone may
/// match on those sentences: a job's words are shown as the server wrote them,
/// and the logic goes by `error_code`.
final class ChatVideoSentencesTests: XCTestCase {

    func testAFailedJobShowsTheServersSentenceWhateverItSays() throws {
        for said in [
            "Videos can't be watched here yet. An admin can turn this on in Settings → Chat & AI → Models.",
            "A summary can't be written here yet. An admin can fix this in Settings → Chat & AI → Models.",
            "Looking at the pictures needs the vision model, which isn't installed. An admin adds it in Settings.",
        ] {
            let json = #"{"id":"j1","state":"failed","error":"\#(said)","error_code":"vision_model_missing"}"#
            let job = try JSONDecoder().decode(ChatVideoJob.self, from: Data(json.utf8))
            XCTAssertEqual(job.error, said)
            XCTAssertEqual(job.errorCode, "vision_model_missing")
        }
    }

    func testNoVideoCodeMatchesOnAFailureSentence() throws {
        var url = URL(fileURLWithPath: #filePath)
        for _ in 0..<2 { url.deleteLastPathComponent() }   // …/DomovoiKit/Tests
        url.deleteLastPathComponent()                       // …/DomovoiKit
        let sources = url.appendingPathComponent("Sources/DomovoiKit")
        let files = try FileManager.default.contentsOfDirectory(atPath: sources.path).filter { $0.hasPrefix("ChatVideo") }
        XCTAssertFalse(files.isEmpty)
        for file in files {
            let text = try String(contentsOf: sources.appendingPathComponent(file), encoding: .utf8)
            for old in ["needs the vision model", "needs the chat model", "Writing the summary", "Looking at the pictures"] {
                XCTAssertFalse(text.contains(old), "\(file) matches on the old failure sentence \(old)")
            }
        }
    }
}
