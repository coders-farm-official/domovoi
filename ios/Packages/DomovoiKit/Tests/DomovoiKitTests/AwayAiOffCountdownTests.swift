import Foundation
import XCTest
@testable import DomovoiKit

// core-0107 on the phone (Android's twin is AwayAiOffCountdownTest): (a)
// `chat.list` / `chat.history` say whether the house's AI is off, and the
// notice at the top of an away chat follows the newest word; (d) the
// home-network status and enrol answers' `seconds_left`, counted down on the
// "getting ready" lines. An older house says neither: nothing changes.

private let home = "http://192.168.1.20:6369"

/// A clock the test moves by hand.
final class HandClock: @unchecked Sendable {
    private let lock = NSLock()
    private var t: Double = 1_000
    var now: Double { lock.lock(); defer { lock.unlock() }; return t }
    func advance(_ s: Double) { lock.lock(); t += s; lock.unlock() }
    var clock: AwayClock {
        AwayClock(now: { [self] in now }, sleep: { try await Task.sleep(for: .milliseconds(Int64(max(0, $0) * 1000))) })
    }
}

// MARK: - (a) AI off

final class AwayAiOffClientTests: XCTestCase {

    private func client(_ house: FakeAwayHouse) async -> (AwayChatClient, AwaySession) {
        let session = AwaySession(enrolment: await fakeEnrolment(house: house), transport: FakeAwayTransport(house: house),
                                  version: "1.5.0", handshakeTimeout: 5)
        return (AwayChatClient(session: session), session)
    }

    func testTheListPassesTheHousesAiSwitchOn() async throws {
        let house = FakeAwayHouse { m in
            if m.json["cursor"] as? String == nil {
                return [(.resp, m.req, #"{"threads":[{"id":9,"title":"a"}],"next":"p2","ai_off":true,"ai_off_notice":"Only house commands now."}"#, false)]
            }
            return [(.resp, m.req, #"{"threads":[{"id":4,"title":"b"}],"next":null,"ai_off":true,"ai_off_notice":"Only house commands now."}"#, false)]
        }
        let (c, session) = await client(house)
        let list = try await c.threads(archived: false)
        XCTAssertEqual(list.threads.map(\.id), [9, 4])
        XCTAssertEqual(list.aiOff, true)
        XCTAssertEqual(list.aiOffNotice, "Only house commands now.")
        await session.stop()
    }

    func testHistoryWithAiOnSaysSoAndAnOlderHouseSaysNothing() async throws {
        let house = FakeAwayHouse { m in
            if (m.json["chat_id"] as? NSNumber)?.int64Value == 7 {
                return [(.resp, m.req, #"{"thread":{"id":7},"messages":[{"id":1,"role":"user","content":"hi"}],"more":false,"ai_off":false,"ai_off_notice":null}"#, false)]
            }
            return [(.resp, m.req, #"{"thread":{"id":8},"messages":[],"more":false}"#, false)]
        }
        let (c, session) = await client(house)
        let on = try await c.messages(7)
        XCTAssertEqual(on.aiOff, false)
        XCTAssertNil(on.aiOffNotice)
        XCTAssertEqual(on.messages.map(\.id), [1])
        let older = try await c.messages(8)
        XCTAssertNil(older.aiOff, "a house before core-0107: unknown")
        XCTAssertNil(older.aiOffNotice)
        await session.stop()
    }

    func testOnlyAnAnswerThatSaysIsPassedOn() {
        var body: [String: Any] = [:]
        AwayChatClient.keepAiOff(of: ["threads": []], in: &body)
        XCTAssertTrue(body.isEmpty, "missing: nothing")
        AwayChatClient.keepAiOff(of: ["ai_off": NSNull(), "ai_off_notice": NSNull()], in: &body)
        XCTAssertTrue(body.isEmpty, "null: nothing")
        AwayChatClient.keepAiOff(of: ["ai_off": true, "ai_off_notice": "first"], in: &body)
        AwayChatClient.keepAiOff(of: ["ai_off": false, "ai_off_notice": NSNull()], in: &body)
        XCTAssertEqual(body["ai_off"] as? Bool, true, "the first page (the newest answer) counts")
        XCTAssertEqual(body["ai_off_notice"] as? String, "first")
    }
}

@MainActor
final class AwayAiOffNoticeTests: XCTestCase {

    private func model() -> ChatModel {
        let store = InMemoryShellStore(serverURL: home, token: "household-abc")
        let container = AppContainer(store: store, vault: TokenVault(items: InMemoryKeychain()), lock: HouseholdLock(),
                                     clock: { 0 }, configuration: StubURLProtocol.session(timeout: 1))
        return ChatModel(in: container, deviceID: "ios-1", pins: ChatPinBook(place: SavedStateBox()))
    }

    func testTheNoticeIsShownFromTheListAndTakenDownByALaterAnswer() async {
        let m = model()
        let link = ChatModelAwayTests.FakeLink()
        link.threadList = #"{"threads":[{"id":7,"title":"shopping"}],"next":null,"ai_off":true,"ai_off_notice":"Only house commands now."}"#
        link.history = #"{"thread":{"id":7,"title":"shopping"},"messages":[],"more":false,"ai_off":true,"ai_off_notice":"The chat's own words."}"#
        m.useAway(link)
        let listed = await awayEventually { m.aiOffNotice != nil }
        XCTAssertTrue(listed)
        XCTAssertEqual(m.aiOffNotice, "Only house commands now.", "the house's own sentence")
        XCTAssertFalse(m.modelControlsOffered)

        m.open(thread: 7, title: "shopping")
        let read = await awayEventually { m.aiOffNotice == "The chat's own words." }
        XCTAssertTrue(read, "the history's answer is the newest (\(m.aiOffNotice ?? "nil"))")

        link.history = #"{"thread":{"id":7,"title":"shopping"},"messages":[],"more":false,"ai_off":false,"ai_off_notice":null}"#
        m.open(thread: 7, title: "shopping")
        let down = await awayEventually { m.aiOffNotice == nil }
        XCTAssertTrue(down, "ai_off false takes it down")
        XCTAssertTrue(m.modelControlsOffered)
    }

    func testWithoutASentenceTheSharedOneIsShown() async {
        let m = model()
        let link = ChatModelAwayTests.FakeLink()
        link.threadList = #"{"threads":[{"id":7,"title":"shopping"}],"next":null,"ai_off":true,"ai_off_notice":null}"#
        m.useAway(link)
        let shown = await awayEventually { m.aiOffNotice != nil }
        XCTAssertTrue(shown)
        XCTAssertEqual(m.aiOffNotice, ChatStrings.aiOffNotice)
        XCTAssertEqual(ChatStrings.aiOffNotice, AwayStrings.aiOff, "the home chat's sentence, word for word")
    }

    func testAnOlderHouseShowsNothing() async {
        let m = model()
        let link = ChatModelAwayTests.FakeLink()
        m.useAway(link)
        m.open(thread: 7, title: "shopping")
        _ = await awayEventually { !m.transcript.messages.isEmpty }
        XCTAssertNil(m.aiOffNotice)
    }

    func testARefusalWinsOverAnEarlierAiOn() async {
        let m = model()
        let link = ChatModelAwayTests.FakeLink()
        link.history = #"{"thread":{"id":7,"title":"shopping"},"messages":[{"id":1,"role":"user","content":"hi"}],"more":false,"ai_off":false}"#
        link.sendError = AwayErr(code: "ai_off", detail: "")
        m.useAway(link)
        m.open(thread: 7, title: "shopping")
        _ = await awayEventually { !m.transcript.messages.isEmpty }
        XCTAssertNil(m.aiOffNotice)
        m.send("hello")
        _ = await awayEventually { !m.sending }
        XCTAssertEqual(m.aiOffNotice, ChatStrings.aiOffNotice, "the newest word is the refusal")
    }
}

// MARK: - (d) the countdown

@MainActor
final class AwayCountdownTests: XCTestCase {

    func testSecondsLeftIsReadFromStatusAndEnrolAnswers() async {
        let house = FakeAwayHouse()
        let calls = AwayCalls()
        let api = AwayEnrolApi(deviceID: { "ios-1" }, identity: { AwayTestIdentity.publicKey }) { m, p, b, h throws(DomovoiError) in try calls.call(m, p, b, h) }
        func status(_ json: String) async -> AwayStatus? {
            calls.answer("GET /api/away/status", json)
            return try? await api.status()
        }
        let s = await status(#"{"house":"on","enrolled":true,"state":"publishing","seconds_left":42}"#)
        XCTAssertEqual(s, AwayStatus(house: "on", enrolled: true, state: "publishing", secondsLeft: 42))
        let ready = await status(#"{"house":"on","enrolled":true,"state":"ready","seconds_left":null}"#)
        XCTAssertNil(ready?.secondsLeft)
        let older = await status(#"{"house":"on","enrolled":true,"state":"publishing"}"#)
        XCTAssertNil(older?.secondsLeft, "an older house")
        XCTAssertNotNil(older)
        let negative = await status(#"{"house":"on","enrolled":true,"state":"publishing","seconds_left":-3}"#)
        XCTAssertEqual(negative?.secondsLeft, 0, "never below 0")
        let huge = await status(#"{"house":"on","enrolled":true,"state":"publishing","seconds_left":9223372036854775807}"#)
        XCTAssertEqual(huge?.secondsLeft, HouseSeconds.ceiling, "Int.max is capped, never trapped on")
        XCTAssertEqual(AwayStrings.secondsLeft(until: 1e300, now: 5), HouseSeconds.ceiling)
        XCTAssertNil(AwayStrings.secondsLeft(until: .infinity, now: 5))
        let zero = await status(#"{"house":"on","enrolled":true,"state":"publishing","seconds_left":0}"#)
        XCTAssertEqual(zero?.secondsLeft, 0)

        func enrol(_ extra: String) async -> AwayEnrolled? {
            calls.answer("POST /api/away/enroll", """
            {"onion":"\(String(repeating: "e", count: 56)).onion","port":80,"house_noise_pub":"\(AwayKeyCodec.base64url(house.key.publicKey))","proto":1,"state":"publishing"\(extra)}
            """)
            return try? await api.enrollment(server: home)
        }
        let withIt = await enrol(#","seconds_left":42"#)
        XCTAssertEqual(withIt?.secondsLeft, 42)
        let nullIt = await enrol(#","seconds_left":null"#)
        XCTAssertNil(nullIt?.secondsLeft)
        XCTAssertNotNil(nullIt)
        let without = await enrol("")
        XCTAssertNil(without?.secondsLeft)
        XCTAssertNotNil(without)
    }

    func testTheGettingReadyLineCountsDown() {
        XCTAssertEqual(AwayStrings.gettingReady(secondsLeft: 42), "Your house is getting ready. About 42 s left.")
        XCTAssertEqual(AwayStrings.gettingReady(secondsLeft: 1), "Your house is getting ready. About 1 s left.")
        XCTAssertEqual(AwayStrings.gettingReady(secondsLeft: 0), "Your house is getting ready. Almost there.")
        XCTAssertEqual(AwayStrings.gettingReady(secondsLeft: nil), AwayStrings.gettingReady, "nil keeps today's words exactly")
        XCTAssertEqual(AwayStrings.gettingReady, "Your house is getting ready. This can take a minute or two.")
        // Only the "getting ready" line gets it.
        XCTAssertEqual(AwayStrings.withCountdown(AwayStrings.gettingReady, secondsLeft: 9), AwayStrings.gettingReady(secondsLeft: 9))
        XCTAssertEqual(AwayStrings.withCountdown(AwayStrings.awayOff, secondsLeft: 9), AwayStrings.awayOff)
        XCTAssertEqual(AwayStrings.withCountdown(AwayStrings.gettingReady, secondsLeft: nil), AwayStrings.gettingReady)
        XCTAssertNil(AwayStrings.withCountdown(nil, secondsLeft: 9))
    }

    func testTheLocalTickNeverGoesBelowZero() {
        XCTAssertNil(AwayStrings.secondsLeft(until: nil, now: 5))
        XCTAssertEqual(AwayStrings.secondsLeft(until: 142, now: 100), 42)
        XCTAssertEqual(AwayStrings.secondsLeft(until: 141.001, now: 100), 42, "rounded up, as the house does")
        XCTAssertEqual(AwayStrings.secondsLeft(until: 100, now: 100), 0)
        XCTAssertEqual(AwayStrings.secondsLeft(until: 95, now: 100), 0)
        var last = Int.max
        for step in 0...200 {
            let left = AwayStrings.secondsLeft(until: 142, now: 100 + Double(step) * 0.25)!
            XCTAssertTrue((0...last).contains(left))
            last = left
        }
        XCTAssertEqual(last, 0)
    }

    func testSettingsCountsDownFromTheEnrolAnswerAndTheStatusClearsIt() async {
        let house = FakeAwayHouse()
        let calls = AwayCalls()
        calls.answer("POST /api/away/enroll", """
        {"onion":"\(String(repeating: "e", count: 56)).onion","port":80,"house_noise_pub":"\(AwayKeyCodec.base64url(house.key.publicKey))","proto":1,"state":"publishing","seconds_left":42}
        """)
        let hand = HandClock()
        let api = AwayEnrolApi(deviceID: { "ios-1" }, identity: { AwayTestIdentity.publicKey }) { m, p, b, h throws(DomovoiError) in try calls.call(m, p, b, h) }
        let m = AwayModel(keys: AwayKeyStore(), api: api, transport: FakeAwayTransport(house: house), version: "1.5.0",
                          server: { home }, clock: hand.clock)
        await m.turnOn()
        XCTAssertEqual(m.line, AwayStrings.gettingReady)
        XCTAssertEqual(m.shownLine, "Your house is getting ready. About 42 s left.")
        XCTAssertEqual(m.controller.gettingReadyLine, m.shownLine, "the chat away says the same")
        hand.advance(41.5)
        XCTAssertEqual(m.shownLine, "Your house is getting ready. About 1 s left.")
        hand.advance(10)
        XCTAssertEqual(m.shownLine, AwayStrings.gettingReadyAlmost, "never below 0")

        // A status with none (an older house): today's words exactly.
        calls.answer("GET /api/away/status", #"{"house":"on","enrolled":true,"state":"publishing"}"#)
        await m.checkAtHome(force: true)
        XCTAssertNil(m.controller.readyBy)
        XCTAssertEqual(m.shownLine, AwayStrings.gettingReady)

        // Ready: no line, no countdown.
        calls.answer("GET /api/away/status", #"{"house":"on","enrolled":true,"state":"publishing","seconds_left":7}"#)
        await m.checkAtHome(force: true)
        XCTAssertEqual(m.shownLine, "Your house is getting ready. About 7 s left.")
        calls.answer("GET /api/away/status", #"{"house":"on","enrolled":true,"state":"ready","seconds_left":null}"#)
        await m.checkAtHome(force: true)
        XCTAssertNil(m.shownLine)
        XCTAssertNil(m.controller.readyBy)
    }
}
