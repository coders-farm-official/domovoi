import XCTest
@testable import DomovoiKit

/// The phone's own player and listening along (1.5.0): joining hands the
/// player over (it pauses, a cast is let go of without a word to the room),
/// starting it again — or a cast — tells listening along to leave, and the
/// lock screen comes back to it afterwards.
@MainActor
final class PlayerListenAlongTests: XCTestCase {

    private var house = PlayerHouse()

    override func setUp() {
        super.setUp()
        StubURLProtocol.reset()
        PlayerMicArbiter.shared.reset()
        house = PlayerHouse()
        house.install()
    }

    override func tearDown() {
        StubURLProtocol.reset()
        PlayerMicArbiter.shared.reset()
        super.tearDown()
    }

    private let three = [PlayerSeed.transmission, PlayerSeed.atmosphere, PlayerSeed.decades]

    func testHandOverPausesThePhoneAndKeepsTheQueue() {
        let h = PlayerHarness()
        h.model.play(three)
        XCTAssertTrue(h.model.isPlaying)
        h.model.handOverForListening()
        XCTAssertFalse(h.model.isPlaying)
        XCTAssertEqual(3, h.model.queue.count, "the queue stays")
        XCTAssertEqual(1, h.engine.pauseCount)
    }

    func testHandOverLetsACastGoWithoutAWordToTheRoom() async {
        let h = PlayerHarness()
        h.model.play(three)
        _ = await h.model.cast(to: "office")
        XCTAssertEqual(.room("office"), h.model.target)
        let before = StubURLProtocol.recorded.filter { $0.httpMethod == "POST" }.count

        h.model.handOverForListening()

        XCTAssertEqual(.thisPhone, h.model.target)
        for _ in 0..<200 { await Task.yield() }
        let after = StubURLProtocol.recorded.filter { $0.httpMethod == "POST" }
        XCTAssertEqual(before, after.count, "the room plays on and is sent nothing: \(after.compactMap { $0.url?.path })")
    }

    func testPlayingOrCastingTellsListeningAlongFirst() async {
        let h = PlayerHarness()
        var told = 0
        h.model.willStart = { told += 1 }
        h.model.play(three)
        XCTAssertEqual(1, told, "a play here")
        _ = await h.model.cast(to: "office")
        XCTAssertGreaterThanOrEqual(told, 2, "a cast")
    }

    func testTheLockScreenComesBack() {
        let h = PlayerHarness()
        h.model.play(three)
        h.nowPlaying.handler = nil
        h.model.reclaimNowPlaying()
        XCTAssertNotNil(h.nowPlaying.handler)
        XCTAssertEqual(PlayerSeed.transmission.title, h.nowPlaying.latest?.title)
    }
}
