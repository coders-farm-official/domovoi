import Foundation
import XCTest
@testable import DomovoiKit

/// ``HeldAnnouncements``: the refs an announce answer holds for rooms on a
/// call, asked about until the house says what became of each.
@MainActor
final class HeldAnnouncementsTests: XCTestCase {

    private let house = "http://house.test:6369"

    /// What the house answers per ref; a ref it was never given reads as waiting.
    private final class House: @unchecked Sendable {
        private let lock = NSLock()
        private var answers: [String: HeldAnnouncementItem] = [:]
        private var asked: [[String]] = []
        private var failing = false
        func answer(_ item: HeldAnnouncementItem) { lock.withLock { answers[item.ref] = item } }
        func fail(_ on: Bool) { lock.withLock { failing = on } }
        var requests: [[String]] { lock.withLock { asked } }
        func read(_ refs: [String]) throws -> HeldAnnouncementsAnswer {
            try lock.withLock {
                asked.append(refs)
                if failing { throw DomovoiError.unreachable("down") }
                return HeldAnnouncementsAnswer(announcements: refs.map {
                    answers[$0] ?? HeldAnnouncementItem(ref: $0, state: "waiting")
                })
            }
        }
    }

    private struct Rig {
        let model: HeldAnnouncements
        let house: House
        let now: Shared<Int64>
        let waits: Shared<[Int64]>
        let allowance: Shared<Int>
        let scope: PersonScope
        let server: Shared<String>
    }

    /// `allowance` sleeps return at once; after that a sleep waits until the
    /// loop is cancelled, so a test decides how many reads the loop makes.
    private func rig(allowance: Int = 0) -> Rig {
        let h = House()
        let now = Shared<Int64>(1_000_000)
        let waits = Shared<[Int64]>([])
        let allow = Shared(allowance)
        let scope = PersonScope()
        let server = Shared(house)
        let model = HeldAnnouncements(
            fetch: { try h.read($0) },
            server: { server.current },
            scope: scope,
            now: { now.current },
            sleep: { ms in
                waits.mutate { $0.append(ms) }
                let go = allow.mutate { n -> Bool in if n > 0 { n -= 1; return true }; return false }
                if !go { try await Task.sleep(for: .seconds(3600)) }
            }
        )
        return Rig(model: model, house: h, now: now, waits: waits, allowance: allow, scope: scope, server: server)
    }

    private func identity(_ server: String, person: Int? = 3) -> PersonIdentity {
        PersonIdentity(server: server, token: "t", deviceID: "d", personID: person)
    }

    // MARK: - decoding

    func testHeldDecodesWhenPresentAndIsEmptyWhenAbsent() throws {
        func decode(_ json: String) throws -> HomeAnnounceResult {
            try JSONDecoder().decode(HomeAnnounceResult.self, from: Data(json.utf8))
        }
        let present = try decode(#"{"announced_to":["kitchen","den"],"after_call":["den"],"held":{"den":"r-1"}}"#)
        XCTAssertEqual(["den": "r-1"], present.held)
        XCTAssertEqual([:], try decode(#"{"announced_to":["kitchen"]}"#).held, "an older server")
        XCTAssertEqual([:], try decode(#"{"announced_to":["kitchen"],"held":{}}"#).held)
        XCTAssertEqual(["kitchen"], try decode(#"{"announced_to":["kitchen"],"held":"nope"}"#).announcedTo,
                       "a held of another shape is no refs, not a failed announce")
        XCTAssertEqual([:], try decode(#"{"announced_to":["kitchen"],"held":"nope"}"#).held)
    }

    func testTheStatusAnswerDecodes() throws {
        let json = """
        {"announcements":[{"ref":"a","room_id":"den","state":"not_said","notice":"Your announcement for the den wasn't said: the call ran too long."},
        {"ref":"b","room_id":null,"state":"unknown","notice":null}]}
        """
        let answer = try JSONDecoder().decode(HeldAnnouncementsAnswer.self, from: Data(json.utf8))
        XCTAssertEqual("not_said", answer.announcements[0].state)
        XCTAssertEqual("den", answer.announcements[0].roomID)
        XCTAssertNil(answer.announcements[1].notice)
        XCTAssertEqual([], try JSONDecoder().decode(HeldAnnouncementsAnswer.self, from: Data("{}".utf8)).announcements)
    }

    func testTheReadRepeatsRefAndEscapesIt() {
        XCTAssertEqual(
            "/api/satellites/announcements/held?ref=a&ref=b%26c%3D1",
            HeldAnnouncementsApi.path(["a", "b&c=1"])
        )
    }

    // MARK: - nothing held

    func testNothingHeldKeepsNothingAndAsksNothing() async {
        let r = rig(allowance: 5)
        r.model.track([:])
        await Task.yield()
        XCTAssertTrue(r.model.entries.isEmpty)
        XCTAssertTrue(r.house.requests.isEmpty)
        XCTAssertTrue(r.waits.current.isEmpty)
    }

    // MARK: - states

    func testWaitingStaysAndSaidAndUnknownDropWithoutANotice() async {
        let r = rig()
        r.model.track(["den": "w", "hall": "s", "attic": "u"])
        r.house.answer(HeldAnnouncementItem(ref: "s", roomID: "hall", state: "said"))
        r.house.answer(HeldAnnouncementItem(ref: "u", state: "unknown"))
        await r.model.readOnce(0)
        XCTAssertEqual(["w"], r.model.entries.map(\.ref), "only the waiting one is asked about again")
        XCTAssertTrue(r.model.notices.isEmpty)
    }

    func testNotSaidRaisesTheServersSentenceVerbatimAndStaysUntilDismissed() async {
        let r = rig()
        let words = "Your announcement for the den wasn't said: the call ran too long.  \u{2014} (as written)"
        r.model.track(["den": "n"])
        r.house.answer(HeldAnnouncementItem(ref: "n", roomID: "den", state: "not_said", notice: words))
        await r.model.readOnce(0)
        XCTAssertEqual([words], r.model.notices.map(\.text), "not one character changed")
        XCTAssertTrue(r.model.entries.isEmpty, "a ref that ended is dropped")
        await r.model.readOnce(0)
        XCTAssertEqual(1, r.model.notices.count, "and it stays")
        r.model.dismiss("n")
        XCTAssertTrue(r.model.notices.isEmpty)
    }

    func testNotSaidWithNoNoticeTextRaisesNothingAndIsNotInvented() async {
        let r = rig()
        r.model.track(["den": "n"])
        r.house.answer(HeldAnnouncementItem(ref: "n", roomID: "den", state: "not_said", notice: nil))
        await r.model.readOnce(0)
        XCTAssertTrue(r.model.notices.isEmpty)
        XCTAssertTrue(r.model.entries.isEmpty)
    }

    // MARK: - scheduling and its bound

    func testTheLoopAsksEveryTwentySecondsWhileAnythingWaitsAndNoMore() async {
        let r = rig(allowance: 2)
        r.model.track(["den": "w"])
        await settleOnWall({ r.model.reads >= 2 }, "two reads")
        await settleOnWall({ r.waits.current.count >= 3 }, "the loop waiting for its third turn")
        XCTAssertEqual([20_000, 20_000, 20_000], r.waits.current, "the third sleep is the one it waits in")
        XCTAssertEqual(2, r.house.requests.count)
        r.model.pause()
    }

    func testTheLoopStopsWhenTheLastRefEnds() async {
        let r = rig(allowance: 10)
        r.model.track(["den": "s"])
        r.house.answer(HeldAnnouncementItem(ref: "s", roomID: "den", state: "said"))
        await settleOnWall({ r.model.reads >= 1 }, "the read")
        for _ in 0..<500 { await Task.yield() }
        XCTAssertEqual(1, r.house.requests.count, "nothing waits, so nothing more is asked")
    }

    func testErrorsBackOffAndASuccessResets() async {
        let r = rig()
        r.model.track(["den": "w"])
        r.house.fail(true)
        var seen: [Int64] = [r.model.nextWaitMs()]
        for _ in 0..<5 {
            await r.model.readOnce(0)
            seen.append(r.model.nextWaitMs())
        }
        XCTAssertEqual([20_000, 40_000, 80_000, 120_000, 120_000, 120_000], seen)
        XCTAssertEqual(1, r.model.entries.count, "an error keeps the ref")
        r.house.fail(false)
        await r.model.readOnce(0)
        XCTAssertEqual(20_000, r.model.nextWaitMs())
    }

    func testARefIsGivenUpOnAfterThirtyFiveMinutesWithOneLastRead() async {
        let r = rig()
        r.model.track(["den": "w"])
        r.now.advance(HeldAnnouncements.giveUpMs - 1)
        await r.model.readOnce(0)
        XCTAssertEqual(1, r.model.entries.count, "still inside the bound")
        r.now.advance(1)
        await r.model.readOnce(0)
        XCTAssertTrue(r.model.entries.isEmpty, "past it, the ref goes even though the house still says waiting")
        XCTAssertEqual(2, r.house.requests.count, "and that last read was made")
        XCTAssertEqual(35 * 60 * 1000, HeldAnnouncements.giveUpMs)
    }

    func testAnExpiredRefThatTurnedOutNotSaidStillShowsItsNotice() async {
        let r = rig()
        r.model.track(["den": "n"])
        r.house.answer(HeldAnnouncementItem(ref: "n", roomID: "den", state: "not_said", notice: "x"))
        r.now.advance(HeldAnnouncements.giveUpMs + 1)
        await r.model.readOnce(0)
        XCTAssertEqual(["x"], r.model.notices.map(\.text))
    }

    func testNoMoreThanFiftyRefsAreKeptOrAskedInOneRequest() async {
        let r = rig()
        var held: [String: String] = [:]
        for i in 0..<60 { held["room\(i)"] = String(format: "ref-%02d", i) }
        r.model.track(held)
        XCTAssertEqual(50, r.model.entries.count)
        await r.model.readOnce(0)
        XCTAssertEqual([50], r.house.requests.map(\.count))
    }

    // MARK: - the app and the house

    func testBackgroundingStopsTheAskingAndComingBackAsksAtOnce() async {
        let r = rig(allowance: 0)
        r.model.track(["den": "w"])
        r.model.pause()
        let before = r.house.requests.count
        for _ in 0..<500 { await Task.yield() }
        XCTAssertEqual(before, r.house.requests.count)
        XCTAssertEqual(1, r.model.entries.count, "the ref is kept")
        r.model.resume()
        await settleOnWall({ r.house.requests.count > before }, "the read on return")
        r.model.pause()
    }

    func testAChangeOfHouseDropsTheRefsAndTheNotices() async {
        let r = rig(allowance: 0)
        XCTAssertTrue(r.scope.update(identity(house)))
        r.model.track(["den": "n"])
        r.house.answer(HeldAnnouncementItem(ref: "n", roomID: "den", state: "not_said", notice: "x"))
        await r.model.readOnce(0)
        r.model.track(["hall": "w"])
        XCTAssertEqual(1, r.model.notices.count)
        XCTAssertTrue(r.scope.update(identity("http://other.test:6369")), "the switch")
        XCTAssertTrue(r.model.entries.isEmpty)
        XCTAssertTrue(r.model.notices.isEmpty)
        let before = r.house.requests.count
        for _ in 0..<500 { await Task.yield() }
        XCTAssertEqual(before, r.house.requests.count, "and nothing is asked of the new house")
    }

    func testSigningOutDropsThemToo() async {
        let r = rig()
        XCTAssertTrue(r.scope.update(identity(house)))
        r.model.track(["den": "w"])
        XCTAssertEqual(1, r.model.entries.count)
        XCTAssertTrue(r.scope.update(.nobody), "the token went")
        XCTAssertTrue(r.model.entries.isEmpty)
    }

    func testARefKeptUnderAnotherHouseIsNeverAskedOfThisOne() async {
        let r = rig()
        r.model.track(["den": "w"])
        r.server.set("http://other.test:6369")
        await r.model.readOnce(0)
        XCTAssertTrue(r.model.entries.isEmpty)
        XCTAssertTrue(r.house.requests.isEmpty)
    }
}
