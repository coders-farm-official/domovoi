import Foundation
import XCTest
@testable import DomovoiKit

private let home = "http://192.168.1.20:6369"

/// Security round 8 follow-ups on the away chat (R8F-IOS): retry_after never
/// traps, keep() writes before it swaps, an unsigned answer never wipes, and
/// the paging loops stop when the house's cursor doesn't move.

// MARK: - IOS-FIXES-5: retry_after through HouseSeconds

final class AwayRetryAfterSafetyTests: XCTestCase {

    /// What the house might put in `retry_after`, raw JSON, and what the
    /// phone may hold afterwards (nil: no number at all).
    private let cases: [(json: String, want: Int?)] = [
        ("9223372036854775807", 86_400),
        ("9223372036854775808", 86_400),
        ("18446744073709551615", 86_400),
        ("1e30", 86_400),
        ("1e308", 86_400),
        ("-9223372036854775808", 0),
        ("-1", 0),
        ("-0.5", 0),
        ("0", 0),
        ("2.5", 2),
        ("30", 30),
        ("86401", 86_400),
        ("\"30\"", nil),
        ("\"\"", nil),
        ("\"huge\"", nil),
        ("true", nil),
        ("null", nil),
        ("[1]", nil),
        ("{\"a\":1}", nil),
    ]

    private func house(_ retry: String) -> FakeAwayHouse {
        FakeAwayHouse { m in [(.err, m.req, "{\"code\":\"rate\",\"detail\":\"\",\"retry_after\":\(retry)}", false)] }
    }

    /// AwayConnection: the ERR's retry_after is read as HouseSeconds.
    func testTheErrReadsRetryAfterAsHouseSeconds() async throws {
        for c in cases {
            let h = house(c.json)
            let session = AwaySession(enrolment: await fakeEnrolment(house: h), transport: FakeAwayTransport(house: h),
                                      version: "1.5.0", handshakeTimeout: 5)
            let client = AwayChatClient(session: session)
            do {
                _ = try await client.cancel(1)
                XCTFail("answered \(c.json)")
            } catch let e as AwayErr {
                XCTAssertEqual(e.retryAfter, c.want, "retry_after \(c.json)")
            }
            // And the hold that follows it doesn't trap either.
            do { _ = try await client.cancel(1) } catch {}
            await session.stop()
        }
    }

    /// AwayErr itself is safe whoever makes it.
    func testAwayErrClampsWhateverItIsGiven() {
        XCTAssertEqual(AwayErr(code: "rate", retryAfter: Int.max).retryAfter, 86_400)
        XCTAssertEqual(AwayErr(code: "rate", retryAfter: Int.min).retryAfter, 0)
        XCTAssertEqual(AwayErr(code: "rate", retryAfter: -1).retryAfter, 0)
        XCTAssertEqual(AwayErr(code: "rate", retryAfter: 12).retryAfter, 12)
        XCTAssertNil(AwayErr(code: "rate").retryAfter)
    }

    /// AwaySession: holdOff and checkHoldOff on huge and negative numbers.
    func testTheSessionHoldOffNeverTraps() async throws {
        let h = FakeAwayHouse()
        let session = AwaySession(enrolment: await fakeEnrolment(house: h), transport: FakeAwayTransport(house: h),
                                  version: "1.5.0")
        for n in [Int.max, Int.min, -1, 0, 1 << 62, 86_401] {
            await session.holdOff(n)
            do { try await session.checkHoldOff() } catch let e as AwayErr {
                XCTAssertTrue((0...86_400).contains(e.retryAfter ?? -1), "\(n): \(String(describing: e.retryAfter))")
            }
        }
        await session.stop()
    }

    /// ChatModel: a send refused with a huge, negative or absent retry_after
    /// holds the send button without trapping, and never for more than a day.
    @MainActor
    func testChatModelHoldsSendsWithoutTrapping() async {
        for retry in [Int.max, Int.min, -5, 0, 1 << 40, 86_401] {
            let store = InMemoryShellStore(serverURL: home, token: "household-abc")
            let container = AppContainer(store: store, vault: TokenVault(items: InMemoryKeychain()), lock: HouseholdLock(),
                                         clock: { 0 }, configuration: StubURLProtocol.session(timeout: 1))
            let m = ChatModel(in: container, deviceID: "ios-1", pins: ChatPinBook(place: SavedStateBox()))
            let link = ChatModelAwayTests.FakeLink()
            link.sendError = AwayErr(code: "rate", detail: "", retryAfter: retry)
            m.useAway(link)
            m.open(thread: 7, title: "shopping")
            _ = await awayEventually { !m.transcript.messages.isEmpty }
            m.send("hello")
            let ended = await awayEventually { !m.sending }
            XCTAssertTrue(ended, "retry_after \(retry)")
        }
    }
}

// MARK: - keep(): keys first, then the pin

/// A Keychain whose write of the keys can be made to fail, and that logs
/// what happened to the pin and the keys, in order.
final class KeysWriteFaultKeychain: KeychainItems, @unchecked Sendable {
    let inner = InMemoryKeychain()
    private let lock = NSLock()
    private var _failKeysWrite = false
    private var _log: [String] = []
    var failKeysWrite: Bool {
        get { lock.lock(); defer { lock.unlock() }; return _failKeysWrite }
        set { lock.lock(); _failKeysWrite = newValue; lock.unlock() }
    }
    var log: [String] { lock.lock(); defer { lock.unlock() }; return _log }
    func clearLog() { lock.lock(); _log = []; lock.unlock() }
    func set(_ secret: Data, account: String) throws {
        if account == AwayKeyStore.account, failKeysWrite {
            lock.lock(); _log.append("set-failed \(account)"); lock.unlock()
            throw TokenVaultError.keychain(errSecInteractionNotAllowed)
        }
        lock.lock(); _log.append("set \(account)"); lock.unlock()
        try inner.set(secret, account: account)
    }
    func get(account: String) throws -> Data? { try inner.get(account: account) }
    func remove(account: String) throws {
        lock.lock(); _log.append("remove \(account)"); lock.unlock()
        try inner.remove(account: account)
    }
}

@MainActor
final class AwayKeepOrderTests: XCTestCase {

    func testAFailedKeysWriteKeepsTheOldKeysAndThePin() async throws {
        let house = FakeAwayHouse()
        let items = KeysWriteFaultKeychain()
        let keys = AwayKeyStore(items: items)
        let first = await fakeEnrolment(house: house, server: home)
        XCTAssertTrue(keys.keep(first))
        keys.pinHandshake(server: home)
        keys.recordConnection(server: home, dac2: true)
        keys.markMaybeLapsed(home)
        let old = try XCTUnwrap(keys.enrolment(for: home))
        XCTAssertEqual(keys.pqPin(for: home)?.speaks, true)

        items.failKeysWrite = true
        items.clearLog()
        let new = await fakeEnrolment(house: house, server: home)
        XCTAssertFalse(keys.keep(new), "the Keychain refused")
        XCTAssertFalse(items.log.contains { $0.hasPrefix("remove") }, "the pin was removed before the keys were written: \(items.log)")
        items.failKeysWrite = false
        let after = try XCTUnwrap(keys.enrolment(for: home), "the old keys went")
        XCTAssertEqual(after.noisePrivate, old.noisePrivate)
        XCTAssertEqual(keys.pqPin(for: home)?.speaks, true, "the pin went")
        XCTAssertTrue(keys.pqLink(for: home).lastDAC2 == true)
        XCTAssertTrue(keys.maybeLapsed(home), "the notes about the old keys went")
        // A fresh store over the same Keychain agrees: it is what is stored.
        let fresh = AwayKeyStore(items: items)
        XCTAssertEqual(fresh.enrolment(for: home)?.noisePrivate, old.noisePrivate)
        XCTAssertEqual(fresh.pqPin(for: home)?.speaks, true)
    }

    func testAGoodWriteWritesTheKeysThenSwapsThePin() async throws {
        let house = FakeAwayHouse()
        let items = KeysWriteFaultKeychain()
        let keys = AwayKeyStore(items: items)
        keys.keep(await fakeEnrolment(house: house, server: home))
        keys.pinHandshake(server: home)
        items.clearLog()
        let new = await fakeEnrolment(house: house, server: home)
        XCTAssertTrue(keys.keep(new))
        XCTAssertEqual(items.log, ["set \(AwayKeyStore.account)", "remove \(AwayKeyStore.pinAccount)"])
        XCTAssertEqual(keys.enrolment(for: home)?.noisePrivate, new.noisePrivate)
        XCTAssertNil(keys.pqPin(for: home), "the new keys start with no pin")
        XCTAssertFalse(keys.maybeLapsed(home))
    }

    func testAFailedWriteOnAFirstEnrolmentKeepsNothingAndBreaksNothing() async {
        let items = KeysWriteFaultKeychain()
        items.failKeysWrite = true
        let keys = AwayKeyStore(items: items)
        let only = await fakeEnrolment(house: FakeAwayHouse(), server: home)
        XCTAssertFalse(keys.keep(only))
        XCTAssertNil(keys.enrolment(for: home))
    }
}

// MARK: - an unsigned answer never wipes

@MainActor
final class AwayUnsignedNeverWipesTests: XCTestCase {

    private func enrolled(_ keys: AwayKeyStore) async -> (AwayModel, AwayCalls, FakeAwayHouse) {
        let house = FakeAwayHouse()
        let calls = AwayCalls()
        calls.answer("POST /api/away/enroll", enrolAnswer(house, state: "ready"))
        let (m, _) = awayModel(house, keys: keys, calls: calls)
        await m.turnOn()
        XCTAssertNotNil(keys.enrolment(for: home))
        keys.pinHandshake(server: home)
        keys.recordConnection(server: home, dac2: true)
        calls.answers["POST /api/away/enroll"] = nil
        calls.seen = []
        return (m, calls, house)
    }

    private func assertKept(_ keys: AwayKeyStore, _ before: AwayEnrolment, _ wipes: Int, _ what: String,
                            file: StaticString = #filePath, line: UInt = #line) {
        XCTAssertEqual(keys.enrolment(for: home)?.noisePrivate, before.noisePrivate, "keys wiped by \(what)", file: file, line: line)
        XCTAssertEqual(keys.pqPin(for: home)?.speaks, true, "pin wiped by \(what)", file: file, line: line)
        XCTAssertEqual(keys.wipeCount, wipes, "a wipe happened on \(what)", file: file, line: line)
        XCTAssertFalse(keys.lapsed(home), "marked lapsed by \(what)", file: file, line: line)
    }

    /// Status at home: unsigned enrolled:false, house on (and the other
    /// unsigned shapes) only notes "maybe lapsed".
    func testAnUnsignedStatusAtHomeOnlyNotesMaybeLapsed() async throws {
        let bodies = [
            #"{"house":"on","enrolled":false,"state":null}"#,
            #"{"house":"on","enrolled":false}"#,
            #"{"house":"on","enrolled":false,"state":"starting"}"#,
            #"{"house":"away_off","enrolled":false}"#,
            #"{"house":"internet_off","enrolled":false}"#,
            #"{"house":"on","enrolled":true,"state":"ready"}"#,
            #"{}"#,
        ]
        for body in bodies {
            let keys = AwayKeyStore()
            let (m, calls, _) = await enrolled(keys)
            let before = try XCTUnwrap(keys.enrolment(for: home))
            let wipes = keys.wipeCount
            calls.house.signs = false
            calls.answer("GET /api/away/status", body)
            await m.checkAtHome(force: true)
            assertKept(keys, before, wipes, "an unsigned status \(body)")
            XCTAssertTrue(m.enrolled, body)
        }
    }

    /// Status at home with the house's signed answer for someone else's keys
    /// is the one status path that may wipe (and it enrols again); an
    /// unsigned one, or one that is not checked, never does.
    func testAStatusThatCouldNotBeCheckedNeverWipes() async throws {
        let keys = AwayKeyStore()
        let (m, calls, _) = await enrolled(keys)
        let before = try XCTUnwrap(keys.enrolment(for: home))
        let wipes = keys.wipeCount
        calls.house.signs = false
        calls.answers["GET /api/away/status"] = .failure(.serverTrouble(ApiFailure(status: 500, message: "HTTP 500", body: "{}")))
        await m.checkAtHome(force: true)
        assertKept(keys, before, wipes, "a failed status")
    }

    /// Status while away: nothing is asked and nothing is wiped, silence
    /// included (it only asks the house next time at home).
    func testAwayAsksNothingAndWipesNothing() async throws {
        let keys = AwayKeyStore()
        let (m, calls, _) = await enrolled(keys)
        let before = try XCTUnwrap(keys.enrolment(for: home))
        let wipes = keys.wipeCount
        calls.house.signs = false
        calls.answer("GET /api/away/status", #"{"house":"on","enrolled":false}"#)
        m.controller.homeChanged(atHome: false)
        await m.checkAtHome(force: true)
        XCTAssertTrue(calls.seen.isEmpty, "a status was asked away: \(calls.seen)")
        assertKept(keys, before, wipes, "away")
        keys.markRecheck(home)
        await m.checkAtHome(force: true)
        XCTAssertTrue(calls.seen.isEmpty)
        assertKept(keys, before, wipes, "away, rechecking")
    }

    /// Every enrolment answer that is not a signed, checked one leaves the
    /// kept keys and pin alone.
    func testNoEnrolAnswerButASignedOneTouchesTheKeysOrThePin() async throws {
        func fail(_ status: Int, _ code: String) -> Result<Data, DomovoiError> {
            let f = ApiFailure(status: status, message: "HTTP \(status)", body: #"{"detail":"x","code":"\#(code)"}"#)
            return .failure(status >= 500 ? .serverTrouble(f) : .refused(f))
        }
        let answers: [(String, Result<Data, DomovoiError>, Bool)] = [
            ("lan_only", fail(403, "lan_only"), true),
            ("away_off", fail(409, "away_off"), true),
            ("internet_off", fail(409, "internet_off"), true),
            ("guest", fail(409, "guest"), true),
            ("deviceKey", fail(401, "x"), true),
            ("notSetUp", fail(501, "x"), true),
            ("bad_key", fail(400, "bad_key"), true),
            ("houseBusy", fail(503, "identity_unavailable"), true),
            ("starting", fail(503, "starting"), true),
            ("trouble", fail(500, "x"), true),
            ("unsigned", .success(Data(enrolAnswer(FakeAwayHouse(), state: "ready").utf8)), false),
            ("garbage", .success(Data("[]".utf8)), true),
            ("empty", .success(Data("{}".utf8)), true),
        ]
        for (name, answer, signs) in answers {
            for again in [true, false] {
                let keys = AwayKeyStore()
                let (m, calls, _) = await enrolled(keys)
                let before = try XCTUnwrap(keys.enrolment(for: home))
                let wipes = keys.wipeCount
                calls.house.signs = signs
                calls.answers["POST /api/away/enroll"] = answer
                if again { await m.setUpAgainHere() } else { await m.turnOn() }
                assertKept(keys, before, wipes, "the enrolment answer \(name) (setUpAgain \(again))")
            }
        }
    }
}

// MARK: - IOS-FIXES-4: the paging loops stop when the cursor doesn't move

final class AwayPagingBoundTests: XCTestCase {

    private func client(_ house: FakeAwayHouse) async -> (AwayChatClient, AwaySession) {
        let session = AwaySession(enrolment: await fakeEnrolment(house: house), transport: FakeAwayTransport(house: house),
                                  version: "1.5.0", handshakeTimeout: 5)
        return (AwayChatClient(session: session), session)
    }

    func testAListCursorThatNeverChangesIsAskedForOnceMore() async throws {
        let house = FakeAwayHouse { m in
            [(.resp, m.req, #"{"threads":[{"id":1,"title":"a"}],"next":"same"}"#, false)]
        }
        let (c, session) = await client(house)
        let list = try await c.threads(archived: false)
        let asked = await house.received.count
        XCTAssertLessThanOrEqual(asked, 2, "asked \(asked) times")
        XCTAssertGreaterThanOrEqual(list.threads.count, 1)
        await session.stop()
    }

    func testAListThatCyclesBetweenCursorsStops() async throws {
        let house = FakeAwayHouse { m in
            let cursor = m.json["cursor"] as? String
            let next = cursor == "b" ? "a" : "b"
            return [(.resp, m.req, "{\"threads\":[{\"id\":1,\"title\":\"a\"}],\"next\":\"\(next)\"}", false)]
        }
        let (c, session) = await client(house)
        _ = try await c.threads(archived: false)
        let asked = await house.received.count
        XCTAssertLessThanOrEqual(asked, 3, "asked \(asked) times")
        await session.stop()
    }

    func testAListThatAlwaysAdvancesStopsAtTheCap() async throws {
        let house = FakeAwayHouse { m in
            let n = (m.json["cursor"] as? String).flatMap(Int.init) ?? 0
            return [(.resp, m.req, "{\"threads\":[{\"id\":\(n + 1),\"title\":\"a\"}],\"next\":\"\(n + 1)\"}", false)]
        }
        let (c, session) = await client(house)
        _ = try await c.threads(archived: false)
        let asked = await house.received.count
        XCTAssertEqual(asked, AwayChatClient.maxListPages)
        await session.stop()
    }

    func testAHistoryThatDoesNotMoveBackIsReadOnceAndNotDoubled() async throws {
        let house = FakeAwayHouse { m in
            [(.resp, m.req, #"{"thread":{"id":12},"messages":[{"id":5,"role":"user","content":"a"},{"id":6,"role":"assistant","content":"b"}],"more":true}"#, false)]
        }
        let (c, session) = await client(house)
        let list = try await c.messages(12)
        let asked = await house.received.count
        XCTAssertEqual(asked, 2, "asked again once, then stopped")
        XCTAssertEqual(list.messages.map(\.id), [5, 6], "the repeated page was added twice")
        await session.stop()
    }

    func testAHistoryThatAlwaysMovesBackStopsAtTheCap() async throws {
        let house = FakeAwayHouse { m in
            let before = (m.json["before_id"] as? NSNumber)?.int64Value ?? 100
            return [(.resp, m.req, "{\"thread\":{\"id\":12},\"messages\":[{\"id\":\(before - 1),\"role\":\"user\",\"content\":\"a\"}],\"more\":true}", false)]
        }
        let (c, session) = await client(house)
        let list = try await c.messages(12)
        let asked = await house.received.count
        XCTAssertEqual(asked, AwayChatClient.maxHistoryPages)
        XCTAssertEqual(list.messages.count, AwayChatClient.maxHistoryPages)
        await session.stop()
    }
}

// MARK: - IOS-FIXES-6: a close before the house answers is "can't reach"

final class AwayUnansweredLineTests: XCTestCase {
    func testTheLineForAClosedDac2IsCantReachNotTheLostLine() {
        XCTAssertEqual(AwayStrings.line(for: .dac2Unanswered), AwayStrings.unreachable)
        XCTAssertNotEqual(AwayStrings.line(for: .dac2Unanswered), AwayStrings.futureProofLost)
    }
}
