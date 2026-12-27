import XCTest
@testable import DomovoiKit

/// Where a podcast or a book was left off: the two reads, the two writes, and
/// the read-after-await the whole file is really for.
@MainActor
final class PlayerPositionsTests: XCTestCase {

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

    // MARK: - the routes

    func testOnlySpokenMediaHasAPlaceAtAll() {
        XCTAssertEqual(
            PlayerServerPositions.path(for: PlayerSeed.episode), "/api/podcasts/positions/9"
        )
        XCTAssertEqual(
            PlayerServerPositions.path(for: PlayerSeed.folderBook), "/api/audiobooks/2/position"
        )
        XCTAssertNil(PlayerServerPositions.path(for: PlayerSeed.transmission), "a song does not resume")
        XCTAssertNil(PlayerServerPositions.path(for: PlayerSeed.station))
        XCTAssertNil(PlayerServerPositions.path(for: PlayerSeed.phoneSong))
    }

    func testTheReadQueryCarriesTheDeviceAndThePersonWhenThereIsOne() {
        XCTAssertEqual(
            PlayerServerPositions.readQuery(deviceID: "phone-1", personID: nil),
            "?device_id=phone-1"
        )
        XCTAssertEqual(
            PlayerServerPositions.readQuery(deviceID: "phone-1", personID: "7"),
            "?device_id=phone-1&person_id=7"
        )
        XCTAssertEqual(
            PlayerServerPositions.readQuery(deviceID: "phone-1", personID: ""),
            "?device_id=phone-1",
            "an empty person is no person: the server keys the row by (device, person)"
        )
    }

    func testANonNumericPersonIsLeftOutRatherThanSentAsA422() throws {
        // `person_id` is typed `Optional[int]` on all four routes
        // (`podcasts.py:527`, `:111`, `audiobooks.py:603`). A name there was a
        // 422 — swallowed on the read into "start at the top", so a book
        // resumed at zero, and dropped on the write by `try?`, so the place
        // was never saved at all. `VideoModels.swift:454` already sends it
        // only when it parses.
        XCTAssertEqual(
            PlayerServerPositions.readQuery(deviceID: "phone-1", personID: "jordan"),
            "?device_id=phone-1",
            "a name is not a person id the server can take"
        )
        let body = try fields(PlayerServerPositions.saveBody(
            deviceID: "phone-1", personID: "jordan", positionSec: 1, speed: 1
        ))
        XCTAssertNil(body["person_id"])
    }

    func testAnAmpersandInAnIdIsEscapedRatherThanSplittingTheQuery() {
        XCTAssertEqual(
            PlayerServerPositions.readQuery(deviceID: "a&b=c", personID: nil),
            "?device_id=a%26b%3Dc"
        )
    }

    // MARK: - the write body

    private func fields(_ data: Data) throws -> [String: Any] {
        try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
    }

    func testThePositionIsSentAsAnIntBecauseThatIsWhatPositionSaveIsTypedAs() throws {
        let body = try fields(PlayerServerPositions.saveBody(
            deviceID: "phone-1", personID: nil, positionSec: 912.6, speed: 1.5
        ))
        XCTAssertEqual(body["device_id"] as? String, "phone-1")
        XCTAssertEqual(
            body["position_sec"] as? Int, 912,
            "podcasts.py:109 and audiobooks.py:78 type it int; a float there is a 422"
        )
        // Asserted on the BYTES, not on the parsed value: `JSONSerialization`
        // hands back an `NSNumber`, and `is Double` is true for the `912` in
        // `{"position_sec":912}` as well as for `912.6` — so the parsed check
        // above cannot tell them apart and that assertion would always pass.
        let wire = String(decoding: PlayerServerPositions.saveBody(
            deviceID: "phone-1", personID: nil, positionSec: 912.6, speed: 1.5
        ), as: UTF8.self)
        XCTAssertTrue(wire.contains("\"position_sec\":912"), wire)
        XCTAssertFalse(wire.contains("912.6"), "a float there is a 422: \(wire)")
        XCTAssertEqual(body["speed"] as? Double, 1.5)
        XCTAssertNil(body["person_id"], "absent, not null, when nobody is identified")
    }

    func testThePersonIsIncludedOnlyWhenThereIsOne() throws {
        let named = try fields(PlayerServerPositions.saveBody(
            deviceID: "phone-1", personID: "7", positionSec: 1, speed: 1
        ))
        XCTAssertEqual(named["person_id"] as? Int, 7, "a number: `PositionSave.person_id` is an int")
        let wire = String(decoding: PlayerServerPositions.saveBody(
            deviceID: "phone-1", personID: "7", positionSec: 1, speed: 1
        ), as: UTF8.self)
        XCTAssertTrue(wire.contains("\"person_id\":7"), wire)
        let blank = try fields(PlayerServerPositions.saveBody(
            deviceID: "phone-1", personID: "", positionSec: 1, speed: 1
        ))
        XCTAssertNil(blank["person_id"])
    }

    func testAnUnmeasurablePositionIsSentAsZeroRatherThanNonsense() throws {
        for value in [Double.nan, -5, -Double.infinity] {
            let body = try fields(PlayerServerPositions.saveBody(
                deviceID: "p", personID: nil, positionSec: value, speed: 1
            ))
            XCTAssertEqual(body["position_sec"] as? Int, 0, "position \(value)")
        }
    }

    // MARK: - the read's shape

    func testTheServersAnswerDecodesIntoAPlace() throws {
        let read = try JSONDecoder().decode(
            PlayerPositionRead.self, from: Data(#"{"position_sec":912,"speed":1.5}"#.utf8)
        )
        XCTAssertEqual(read.asPosition.positionSec, 912)
        XCTAssertEqual(read.asPosition.speed, 1.5)
    }

    func testAnEmptyRowAnswersTheServersOwnDefault() throws {
        // `{"position_sec": 0, "speed": 1.0}` is written in the route
        // (`podcasts.py:531`), and the client's default must be the same one
        // or a house with no row would start every book at 1.0 but a slow
        // read at something else.
        let read = try JSONDecoder().decode(PlayerPositionRead.self, from: Data("{}".utf8))
        XCTAssertEqual(read.asPosition.positionSec, 0)
        XCTAssertEqual(read.asPosition.speed, 1.0)
        XCTAssertEqual(PlayerPosition.start.positionSec, 0)
        XCTAssertEqual(PlayerPosition.start.speed, 1.0)
    }

    // MARK: - through the model

    func testAPlaceIsReadFromTheServer() async {
        let h = PlayerHarness()
        house.podcastPosition.set(#"{"position_sec":912,"speed":1.25}"#)
        let place = await h.model.fetchPosition(PlayerSeed.episode)
        XCTAssertEqual(place.positionSec, 912)
        XCTAssertEqual(place.speed, 1.25)
        XCTAssertTrue(PlayerHouse.paths.contains("/api/podcasts/positions/9"))
    }

    func testASongHasNoPlaceToRead() async {
        let h = PlayerHarness()
        let before = PlayerHouse.paths.count
        let place = await h.model.fetchPosition(PlayerSeed.transmission)
        XCTAssertEqual(place, .start)
        XCTAssertEqual(PlayerHouse.paths.count, before, "and nothing is asked")
    }

    func testAFailedReadStartsAtTheTopWithoutClearingTheServersPlace() async {
        let h = PlayerHarness()
        // A body that is not a place at all.
        house.podcastPosition.set("not json")
        let place = await h.model.fetchPosition(PlayerSeed.episode)
        XCTAssertEqual(
            place, .start,
            "a read that fails must not lose the place by claiming zero loudly: it just starts at the top"
        )
        XCTAssertFalse(
            PlayerHouse.methods(for: "/api/podcasts/positions/9").contains("POST"),
            "and it writes nothing, so the server's row survives a bad read"
        )
    }

    /// **The read-after-await case.**
    ///
    /// The switch happens *inside* the round trip — the house runs
    /// `duringRead` while it is answering — which is the only arrangement that
    /// catches this. A test that switched the server before or after the
    /// `await` would pass against the broken code.
    func testAPlaceThatLandsAfterTheHouseChangedIsDroppedRatherThanApplied() async {
        let place = await readWithSwitch(
            to: PlayerServerScope(address: "http://10.0.0.99:6369", fingerprint: "BB")
        )
        XCTAssertEqual(
            place, .start,
            "912 s is the FIRST house's place for episode 9; applying it to the second house's "
            + "episode 9 is the top defect class on this track"
        )
    }

    func testAPlaceThatLandsWhileTheHouseIsStillTheSameOneIsKept() async {
        // The negative half. Without it the case above would also pass for a
        // `fetchPosition` that returned `.start` whatever happened — which is
        // the shape of a case that was never testing anything.
        let place = await readWithSwitch(
            to: PlayerServerScope(address: "http://192.168.1.9:6369", fingerprint: "AA")
        )
        XCTAssertEqual(
            place.positionSec, 912,
            "the same house, found at a new address: nothing is dropped for that"
        )
    }

    /// Read episode 9's place, switching the shell to `to` **while the request
    /// is parked in the house**.
    ///
    /// The park is what makes the switch provably inside the round trip: the
    /// request has left, and its answer has not been applied.
    private func readWithSwitch(to second: PlayerServerScope) async -> PlayerPosition {
        let h = PlayerHarness()
        h.model.serverChanged(to: PlayerServerScope(address: "http://10.0.0.42:6369", fingerprint: "AA"))
        house.podcastPosition.set(#"{"position_sec":912,"speed":1.25}"#)
        house.holdPosition.set(true)

        let reading = Task { @MainActor in await h.model.fetchPosition(PlayerSeed.episode) }
        await h.settle(
            until: { self.house.positionArrivals.current > 0 },
            "the position request reaching the house"
        )
        h.model.serverChanged(to: second)
        house.release()
        return await reading.value
    }

    // MARK: - the id is per house, read for each request

    private final class LiveID: @unchecked Sendable {
        private let lock = NSLock()
        private var value: String
        init(_ first: String) { value = first }
        var current: String {
            get { lock.lock(); defer { lock.unlock() }; return value }
            set { lock.lock(); defer { lock.unlock() }; value = newValue }
        }
    }

    private func readQueries(_ path: String) -> [String] {
        StubURLProtocol.recorded.filter { $0.url?.path == path && $0.httpMethod != "POST" }.compactMap { $0.url?.query }
    }

    func testTheNextReadUsesTheIdTheHouseNowKnowsThePhoneBy() async {
        let id = LiveID("phone-old")
        let h = PlayerHarness(liveDeviceID: { id.current })
        house.podcastPosition.set(#"{"position_sec":5,"speed":1}"#)
        _ = await h.model.fetchPosition(PlayerSeed.episode)
        id.current = "phone-fresh"
        _ = await h.model.fetchPosition(PlayerSeed.episode)
        XCTAssertEqual(
            readQueries("/api/podcasts/positions/9"),
            ["device_id=phone-old", "device_id=phone-fresh"]
        )
    }

    func testAReadThatStartedUnderOneIdIsSentUnderIt() async {
        let id = LiveID("phone-old")
        let h = PlayerHarness(liveDeviceID: { id.current })
        h.model.serverChanged(to: PlayerServerScope(address: "http://10.0.0.42:6369", fingerprint: "AA"))
        house.podcastPosition.set(#"{"position_sec":912,"speed":1.25}"#)
        house.holdPosition.set(true)
        let reading = Task { @MainActor in await h.model.fetchPosition(PlayerSeed.episode) }
        await h.settle(until: { self.house.positionArrivals.current > 0 }, "the position request reaching the house")
        // The id changes while the request is parked in the house.
        id.current = "phone-fresh"
        house.release()
        _ = await reading.value
        XCTAssertEqual(readQueries("/api/podcasts/positions/9"), ["device_id=phone-old"])
    }

    func testTheNextSaveUsesTheNewIdAndABlankOneSavesAndReadsNothing() async {
        let id = LiveID("phone-old")
        let h = PlayerHarness(liveDeviceID: { id.current })
        h.model.play([PlayerSeed.episode])
        h.engine.currentTimeSec = 300
        h.model.tickForTests()
        h.model.pause()
        await h.settle(
            until: { PlayerHouse.bodies(for: "/api/podcasts/positions/9").count == 1 },
            "the first place being flushed"
        )
        id.current = "phone-fresh"
        h.engine.currentTimeSec = 400
        h.model.tickForTests()
        // One save is in flight at a time, and the first may not have been
        // answered yet: ask again until the throttle lets this one out.
        await h.settle(
            until: {
                h.model.noteEnteredBackground()
                return PlayerHouse.bodies(for: "/api/podcasts/positions/9").count >= 2
            },
            "the second place being flushed"
        )
        XCTAssertEqual(
            PlayerHouse.bodies(for: "/api/podcasts/positions/9").prefix(2).map { $0["device_id"] as? String },
            ["phone-old", "phone-fresh"]
        )
        // A phone with no id here reads and sends nothing under nobody's name.
        id.current = " "
        let reads = readQueries("/api/podcasts/positions/9").count
        let blankRead = await h.model.fetchPosition(PlayerSeed.episode)
        XCTAssertEqual(blankRead, .start)
        XCTAssertEqual(readQueries("/api/podcasts/positions/9").count, reads, "no read for a blank id")
        // And no save: it leaves nothing in flight, so the next one, under a
        // real id, goes out at once, and no body ever carried the blank one.
        h.engine.currentTimeSec = 500
        h.model.tickForTests()
        h.model.noteEnteredBackground()
        id.current = "phone-third"
        await h.settle(
            until: {
                h.model.noteEnteredBackground()
                return PlayerHouse.bodies(for: "/api/podcasts/positions/9").contains {
                    ($0["device_id"] as? String) == "phone-third"
                }
            },
            "the save under a real id again"
        )
        XCTAssertFalse(
            PlayerHouse.bodies(for: "/api/podcasts/positions/9").contains {
                ServerCredentials.isBlank($0["device_id"] as? String ?? "")
            },
            "a blank id was saved as a row of nobody's"
        )
    }

    /// The store flips house and the shell has not refreshed yet: an item
    /// path of the old house is neither read nor saved through the new one.
    func testNothingIsReadOrSavedBetweenAStoreFlipAndTheRefresh() async {
        let other = "http://10.0.0.43:6369"
        let h = PlayerHarness()
        h.store.trustServer(other, identity: TestIdentity.real.pin)
        h.model.serverChanged(to: PlayerServerScope(address: PlayerHarness.serverAddress, fingerprint: "AA"))
        h.model.play([PlayerSeed.episode])
        h.engine.currentTimeSec = 300
        h.model.tickForTests()
        // Controls, at the house it is at: a read and a save both go out.
        _ = await h.model.fetchPosition(PlayerSeed.episode)
        XCTAssertEqual(readQueries("/api/podcasts/positions/9").count, 1)
        await h.settle(
            until: {
                h.model.noteEnteredBackground()
                return PlayerHouse.bodies(for: "/api/podcasts/positions/9").count >= 1
            },
            "the save at the house it belongs to"
        )
        // Let that save's answer free the throttle before the flip.
        await h.settle(
            until: {
                h.model.noteEnteredBackground()
                return PlayerHouse.bodies(for: "/api/podcasts/positions/9").count >= 2
            },
            "the throttle being free"
        )
        await h.settle(until: { !h.model.isSavingForTests }, "the last save being answered")
        XCTAssertTrue(h.store.setServerURL(other))
        let reads = readQueries("/api/podcasts/positions/9").count
        let posts = PlayerHouse.bodies(for: "/api/podcasts/positions/9").count
        let read = await h.model.fetchPosition(PlayerSeed.episode)
        XCTAssertEqual(read, .start)
        h.model.noteEnteredBackground()
        // The guard sits before `saving = true`: no save was even started,
        // which is the early return itself and not the save task's own
        // check.
        XCTAssertFalse(h.model.isSavingForTests, "a save was started for the old house's path")
        XCTAssertEqual(PlayerHouse.bodies(for: "/api/podcasts/positions/9").count, posts)
        XCTAssertEqual(readQueries("/api/podcasts/positions/9").count, reads, "a read went to the other house")
        // The control: back at the house it belongs to, once the shell says
        // so, the same save goes out.
        h.store.trustServer(PlayerHarness.serverAddress, identity: TestIdentity.real.pin)
        XCTAssertTrue(h.store.setServerURL(PlayerHarness.serverAddress))
        h.model.serverChanged(to: PlayerServerScope(address: PlayerHarness.serverAddress, fingerprint: "AA"))
        await h.settle(
            until: {
                h.model.noteEnteredBackground()
                return PlayerHouse.bodies(for: "/api/podcasts/positions/9").count > posts
            },
            "the save at the house it belongs to"
        )
    }

    // MARK: - the save

    func testPausingASpokenItemFlushesItsPlace() async {
        let h = PlayerHarness()
        h.model.play([PlayerSeed.episode])
        h.engine.currentTimeSec = 300
        h.model.tickForTests()
        h.model.pause()
        await h.settle(
            until: { PlayerHouse.methods(for: "/api/podcasts/positions/9").contains("POST") },
            "the place being flushed on pause"
        )
        // The bytes that left, not a value this process happened to hold.
        let body = PlayerHouse.bodies(for: "/api/podcasts/positions/9").last
        XCTAssertEqual(body?["device_id"] as? String, "phone-1")
        XCTAssertEqual(body?["position_sec"] as? Int, 300)
        XCTAssertNil(body?["person_id"], "nobody is identified on this phone yet")
    }

    func testThePersonIsSentOnceTheHouseHasIdentifiedAListener() async {
        let h = PlayerHarness()
        h.model.listenerPersonID = "7"
        h.model.play([PlayerSeed.episode])
        h.engine.currentTimeSec = 90
        h.model.tickForTests()
        h.model.pause()
        await h.settle(
            until: { !PlayerHouse.bodies(for: "/api/podcasts/positions/9").isEmpty },
            "the place being flushed"
        )
        let body = PlayerHouse.bodies(for: "/api/podcasts/positions/9").last
        XCTAssertEqual(body?["person_id"] as? Int, 7, "the server keys the row by (device, person)")
    }

    /// **The read-after-await case, on the WRITE side.**
    ///
    /// `flushSpokenPosition` captures the server before it schedules the save
    /// (`PlayerModel.swift:1000`) and drops the POST if the house changed
    /// while it was queued. **Nothing asserted that**: the capture could be
    /// deleted and this suite stayed green. It is the same defect class as the
    /// read above and worse here — a bad read starts a book at the wrong
    /// place for one session, whereas a bad write puts the FIRST house's
    /// place into the SECOND house's row, where it outlives the run.
    ///
    /// The switch is inside the round trip by construction rather than by a
    /// parked request: `pause()` captures the server and schedules the save,
    /// and the `serverChanged` below runs in the same synchronous main-actor
    /// block, before the task body can run. So the save is provably queued and
    /// provably not yet sent.
    func testAPlaceQueuedBeforeTheHouseChangedIsNotSentToTheNewOne() async {
        let h = PlayerHarness()
        h.model.serverChanged(to: PlayerServerScope(address: "http://10.0.0.42:6369", fingerprint: "AA"))
        h.model.play([PlayerSeed.episode])
        h.engine.currentTimeSec = 300
        h.model.tickForTests()

        h.model.pause()
        h.model.serverChanged(to: PlayerServerScope(address: "http://10.0.0.99:6369", fingerprint: "BB"))

        for _ in 0..<200 { await Task.yield() }
        XCTAssertFalse(
            PlayerHouse.methods(for: "/api/podcasts/positions/9").contains("POST"),
            "300 s is the FIRST house's place for episode 9, and it was written into the "
            + "second house's row for its own episode 9"
        )
    }

    func testAPlaceQueuedBeforeAReconnectIsStillSent() async {
        // The negative half. Without it the case above would also pass for a
        // `pause()` that saved nothing at all, or for a model that dropped
        // every queued save — which is the shape of a case that was never
        // testing anything.
        let h = PlayerHarness()
        h.model.serverChanged(to: PlayerServerScope(address: "http://10.0.0.42:6369", fingerprint: "AA"))
        h.model.play([PlayerSeed.episode])
        h.engine.currentTimeSec = 300
        h.model.tickForTests()

        h.model.pause()
        h.model.serverChanged(to: PlayerServerScope(address: "http://192.168.1.9:6369", fingerprint: "AA"))

        await h.settle(
            until: { PlayerHouse.methods(for: "/api/podcasts/positions/9").contains("POST") },
            "the place being flushed to the same house at its new address"
        )
        XCTAssertEqual(
            PlayerHouse.bodies(for: "/api/podcasts/positions/9").last?["position_sec"] as? Int, 300,
            "the same house, found at a new address: nothing is dropped for that"
        )
    }

    func testPausingASongFlushesNothing() async {
        let h = PlayerHarness()
        h.model.play([PlayerSeed.transmission])
        let before = PlayerHouse.pathsButHealth.count
        h.model.pause()
        for _ in 0..<50 { await Task.yield() }
        XCTAssertEqual(PlayerHouse.pathsButHealth.count, before, "a song does not resume, so it has no place to save")
    }

    func testTheTenSecondTickerFlushesWhilePlaying() async {
        let h = PlayerHarness()
        h.model.play([PlayerSeed.episode])
        h.engine.status = .playing
        let before = PlayerHouse.methods(for: "/api/podcasts/positions/9").count
        // Twenty 500 ms ticks is ten seconds.
        for _ in 0..<19 { h.model.tickForTests() }
        XCTAssertEqual(
            PlayerHouse.methods(for: "/api/podcasts/positions/9").count, before,
            "nineteen ticks is not yet ten seconds"
        )
        h.model.tickForTests()
        await h.settle(
            until: { PlayerHouse.methods(for: "/api/podcasts/positions/9").count > before },
            "the ten-second save"
        )
    }

    func testThePausedTickerSavesNothing() async {
        let h = PlayerHarness()
        h.model.play([PlayerSeed.episode])
        h.engine.status = .readyToPlay
        let before = PlayerHouse.pathsButHealth.count
        for _ in 0..<60 { h.model.tickForTests() }
        for _ in 0..<50 { await Task.yield() }
        XCTAssertEqual(PlayerHouse.pathsButHealth.count, before, "nothing is playing, so nothing moved")
    }

    func testBackgroundingFlushesThePlace() async {
        // iOS kills the process without a reliable callback when the app is
        // swiped out of the switcher, so this is the last moment we are
        // certainly alive (`PlaybackService.onTaskRemoved`'s job).
        let h = PlayerHarness()
        h.model.play([PlayerSeed.episode])
        h.model.noteEnteredBackground()
        await h.settle(
            until: { PlayerHouse.methods(for: "/api/podcasts/positions/9").contains("POST") },
            "the place being flushed on backgrounding"
        )
    }

    // MARK: - the Audiobooks seam

    func testWithAStorePluggedInTheServerSlotIsNotUsedForABook() async {
        let h = PlayerHarness()
        let store = FakePlayerPositionStore()
        h.model.positions = store
        let before = PlayerHouse.paths.count

        let place = await h.model.fetchPosition(PlayerSeed.folderBook)

        XCTAssertEqual(place.positionSec, 120, "the store's place, not the server slot's")
        XCTAssertEqual(place.speed, 1.5)
        XCTAssertEqual(
            PlayerHouse.paths.count, before,
            "one place per book across streaming and a saved copy is the Audiobooks item's job"
        )
    }

    func testAStoreThatDoesNotOwnAnItemLeavesItToTheServerSlot() async {
        let h = PlayerHarness()
        let store = FakePlayerPositionStore()
        store.owned = [.audiobook]
        h.model.positions = store
        house.podcastPosition.set(#"{"position_sec":44,"speed":1.0}"#)
        let place = await h.model.fetchPosition(PlayerSeed.episode)
        XCTAssertEqual(place.positionSec, 44, "a podcast is not the book store's")
    }

    func testTheStoreIsToldWhereABookGotTo() async {
        let h = PlayerHarness()
        let store = FakePlayerPositionStore()
        h.model.positions = store
        h.model.serverChanged(to: PlayerServerScope(address: "http://10.0.0.42:6369", fingerprint: "AA"))
        h.model.play([PlayerSeed.folderBook])
        h.engine.currentTimeSec = 40
        h.model.tickForTests()
        h.model.pause()
        await h.settle(until: { !store.recorded.isEmpty }, "the book's place being recorded")
        XCTAssertEqual(store.recorded.first?.uid, "book-2")
        XCTAssertEqual(store.recorded.first?.positionSec, 40)
        XCTAssertEqual(store.recorded.first?.server?.fingerprint, "AA")
    }
}
