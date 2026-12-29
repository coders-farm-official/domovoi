import XCTest
@testable import DomovoiKit

/// While the phone casts, the full Player tab describes the song the ROOM is
/// playing — title, cover, times, and the marked queue row — after Next,
/// Previous, a row pick, a natural end and a change made elsewhere
/// (Android's PR #253, `CastPlanTest`).
@MainActor
final class CastPlayerFaceTests: XCTestCase {

    private func lib(_ id: Int64, _ title: String, album: String? = nil, duration: Double = 200) -> MusicPlayerItem {
        MusicPlayerItem(
            uid: "lib-\(id)", kind: .library, trackID: id, title: title, artist: "phone artist \(id)",
            album: album, src: "/a/\(id)", durationSec: duration
        )
    }

    private func station() -> MusicPlayerItem {
        MusicPlayerItem(
            uid: "radio-1", kind: .radio, trackID: 1, title: "Night FM", artist: "stream",
            src: "http://s", durationSec: nil, seekable: false
        )
    }

    private let queue3: [MusicPlayerItem] = [
        MusicPlayerItem(uid: "a", kind: .library, trackID: 1, title: "One", artist: "A1", album: "Al1", src: "/1", durationSec: 100),
        MusicPlayerItem(uid: "b", kind: .library, trackID: 2, title: "Two", artist: "A2", album: "Al2", src: "/2", durationSec: 200),
        MusicPlayerItem(uid: "c", kind: .library, trackID: 3, title: "Three", artist: "A3", album: "Al3", src: "/3", durationSec: 300),
    ]

    private func heard(
        _ title: String?, _ trackID: Int64?, elapsed: Double = 5, duration: Double? = 250,
        room: String = "office", artist: String? = "room artist"
    ) -> MusicRemoteNowPlaying {
        MusicRemoteNowPlaying(
            roomID: room, state: "play", title: title, artist: artist,
            elapsedSec: elapsed, durationSec: duration, trackID: trackID
        )
    }

    // MARK: - the marked row

    func testTheMarkedRowIsTheRoomsSong() {
        XCTAssertEqual(castPlayingRow(queue: queue3, index: 0, remote: heard("Three", 3)), 2)
        XCTAssertEqual(castPlayingRow(queue: queue3, index: 2, remote: heard("One", 1)), 0, "Previous: an earlier row")
        XCTAssertEqual(castPlayingRow(queue: queue3, index: 1, remote: heard("Two", 2)), 1)
    }

    func testASongTheQueueDoesNotHoldMarksNoRow() {
        XCTAssertEqual(castPlayingRow(queue: queue3, index: 0, remote: heard("Elsewhere", 99)), -1)
    }

    func testBeforeAnyReadingItIsTheStoredIndex() {
        XCTAssertEqual(castPlayingRow(queue: queue3, index: 1, remote: nil), 1)
        XCTAssertEqual(castPlayingRow(queue: queue3, index: 1, remote: heard(nil, nil)), 1)
    }

    func testAStationSentFromThePhoneKeepsItsRow() {
        let q = [station(), queue3[0]]
        XCTAssertEqual(castPlayingRow(queue: q, index: 0, remote: heard("A Tune", nil)), 0)
        XCTAssertEqual(castPlayingRow(queue: q, index: 0, remote: heard("One", 1)), 1, "a library song is a different story")
    }

    func testTheRoomsSongIsMatchedByIDNotTitle() {
        let q = [lib(1, "Same"), lib(2, "Same")]
        XCTAssertEqual(castPlayingRow(queue: q, index: 0, remote: heard("Same", 2)), 1)
        XCTAssertEqual(castPlayingRow(queue: q, index: 0, remote: heard("Same", nil)), 0, "title only without a track id")
    }

    // MARK: - the face

    func testNotCastingIsThePhonesOwnSong() {
        let face = castPlayerFace(queue: queue3, index: 1, castingTo: nil, remote: heard("Three", 3))
        XCTAssertEqual(face.title, "Two")
        XCTAssertEqual(face.artist, "A2")
        XCTAssertEqual(face.coverTrackID, 2)
        XCTAssertEqual(face.durationSec, 200)
        XCTAssertNil(face.roomElapsedSec)
        XCTAssertEqual(face.playingRow, 1)
        XCTAssertFalse(face.fromRoom)
    }

    func testWhileCastingEverythingIsTheRoomsSong() {
        // The phone was sent from row 0; the room is on row 2 (Next twice).
        let face = castPlayerFace(
            queue: queue3, index: 0, castingTo: "office",
            remote: heard("Three", 3, elapsed: 42, duration: 301)
        )
        XCTAssertEqual(face.title, "Three")
        XCTAssertEqual(face.artist, "room artist")
        XCTAssertEqual(face.album, "Al3")
        XCTAssertEqual(face.coverTrackID, 3)
        XCTAssertEqual(face.roomElapsedSec, 42)
        XCTAssertEqual(face.durationSec, 301, "the reading's length, not the phone's 100")
        XCTAssertEqual(face.playingRow, 2)
        XCTAssertTrue(face.fromRoom)
    }

    func testASongTheQueueDoesNotHoldShowsAsItself() {
        let face = castPlayerFace(
            queue: queue3, index: 0, castingTo: "office", remote: heard("Voice Pick", 99, artist: "Them")
        )
        XCTAssertEqual(face.title, "Voice Pick")
        XCTAssertEqual(face.artist, "Them")
        XCTAssertNil(face.album, "the phone's One has an album; this is not One")
        XCTAssertEqual(face.coverTrackID, 99)
        XCTAssertEqual(face.playingRow, -1)
    }

    func testAReadingForAnotherRoomIsNotThisCasts() {
        let face = castPlayerFace(
            queue: queue3, index: 0, castingTo: "office", remote: heard("Three", 3, room: "den")
        )
        XCTAssertFalse(face.fromRoom)
        XCTAssertEqual(face.title, "One")
        XCTAssertNil(face.coverTrackID, "no picture until this room has been read")
        XCTAssertEqual(face.playingRow, 0)
    }

    func testAStationSentToTheRoomIsStillThatStation() {
        let q = [station()]
        let named = castPlayerFace(queue: q, index: 0, castingTo: "office", remote: heard("A Tune", nil, duration: nil, artist: nil))
        XCTAssertEqual(named.title, "A Tune")
        XCTAssertEqual(named.playingRow, 0)
        XCTAssertTrue(named.isLive)
        XCTAssertNil(named.coverTrackID)
    }

    func testAStreamInTheRoomLeavesNoCoverOfTheSongBeforeIt() {
        // The phone's queue holds library songs; the room is on a stream.
        let face = castPlayerFace(
            queue: queue3, index: 0, castingTo: "office", remote: heard("Night FM", nil, duration: nil, artist: nil)
        )
        XCTAssertEqual(face.title, "Night FM")
        XCTAssertNil(face.coverTrackID)
        XCTAssertEqual(face.playingRow, -1)
        XCTAssertTrue(face.isLive)
        let bar = miniPlayerFace(
            current: queue3[0], castingTo: "office",
            remote: heard("Night FM", nil, duration: nil, artist: nil), isPlaying: true, positionSec: 0
        )
        XCTAssertNil(bar?.coverTrackID)
    }

    func testARoomOnALibrarySongIsNeverLive() {
        let face = castPlayerFace(queue: [station()], index: 0, castingTo: "office", remote: heard("One", 1, duration: 100))
        XCTAssertFalse(face.isLive, "whatever the phone holds")
    }

    // MARK: - the cast plan and the hand-back

    func testFollowRoomMatchesByTrackIDAndFallsBackToEarlierRows() {
        let q = [lib(1, "A"), lib(2, "B"), lib(3, "C")]
        XCTAssertEqual(MusicCastPlanner.followRoom(q, index: 1, roomTitle: "renamed", roomTrackID: 3), 2)
        XCTAssertEqual(MusicCastPlanner.followRoom(q, index: 2, roomTitle: "A", roomTrackID: 1), 0, "the room went back")
        XCTAssertEqual(MusicCastPlanner.followRoom(q, index: 1, roomTitle: "B", roomTrackID: 77), 1, "the id wins over the title")
        XCTAssertEqual(MusicCastPlanner.followRoom(q, index: 2, roomTitle: "A"), 0, "title only without an id")
    }

    func testHandBackAndPlanForUseTheRoomsTrack() {
        let q = [lib(1, "A"), lib(2, "B"), lib(3, "C")]
        let back = MusicCastPlanner.handBack(q, index: 2, remote: heard("A", 1, elapsed: 17))
        XCTAssertEqual(back.index, 0)
        XCTAssertEqual(back.positionSec, 17)
        let plan = MusicCastPlanner.planFor(
            q, index: 2, positionSec: 5, target: .room("office"), remote: heard("B", 2, elapsed: 30)
        )
        XCTAssertEqual(plan.trackIDs, [2, 3])
        XCTAssertEqual(plan.startSec, 30)
    }

    func testPlayerFollowRoomAndHandBackToo() {
        let q = [PlayerSeed.transmission, PlayerSeed.atmosphere, PlayerSeed.decades]
        let reading = PlayerRoomReading(roomID: "office", state: "play", title: "renamed", elapsedSec: 9, trackID: 11)
        XCTAssertEqual(PlayerCastPlanner.followRoom(queue: q, index: 2, roomTitle: "renamed", roomTrackID: 11), 0)
        let back = PlayerCastPlanner.handBack(queue: q, index: 2, reading: reading)
        XCTAssertEqual(back.index, 0)
        XCTAssertEqual(back.positionSec, 9)
        let plan = PlayerCastPlanner.planFor(
            queue: q, index: 2, positionSec: 5, target: .room("office"), reading: reading
        )
        XCTAssertEqual(plan.trackIDs, [11, 12, 13])
        XCTAssertEqual(plan.startSec, 9)
    }

    // MARK: - which readings may be shown

    func testAReadingAskedForBeforeANewerOneIsDropped() {
        var order = RoomReadOrder()
        let old = order.ask()
        let newer = order.ask()
        XCTAssertTrue(order.accept(newer))
        XCTAssertFalse(order.accept(old), "it lands late")
    }

    func testAReadingAskedForBeforeAPressIsDropped() {
        var order = RoomReadOrder()
        let beforePress = order.ask()
        order.pressed()
        XCTAssertFalse(order.accept(beforePress))
        XCTAssertTrue(order.accept(order.ask()), "one asked for after it is fine")
    }

    // MARK: - the model, over the real player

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

    private func rig(timeout: TimeInterval = 1) -> (PlayerHarness, PlayerModelMusicEngine, MusicLocalQueueModel) {
        let h = PlayerHarness(timeout: timeout)
        let engine = PlayerModelMusicEngine(h.model)
        let model = MusicLocalQueueModel(deviceID: "phone-1")
        model.use(engine)
        return (h, engine, model)
    }

    private func say(_ trackID: Int, _ title: String, state: String = "play", elapsed: Int = 10) {
        house.nowPlaying.set("""
        [{"room_id":"office","state":"\(state)","elapsed_sec":\(elapsed),"track_id":\(trackID),\
        "song":{"title":"\(title)","artist":"Joy Division","duration_sec":\(300 + trackID)}}]
        """)
    }

    func testTheTabFollowsTheRoomAfterTheRoomMovesOn() async {
        let (h, _, model) = rig()
        h.model.play([PlayerSeed.transmission, PlayerSeed.atmosphere, PlayerSeed.decades], startAt: 0)
        say(11, "Transmission")
        _ = await h.model.cast(to: "office")
        await h.settle(until: { h.model.roomReading?.title == "Transmission" }, "the first reading")
        XCTAssertEqual(model.face.title, "Transmission")
        XCTAssertEqual(model.playingRow, 0)

        // Next, in the room: the phone's own index never moves.
        say(13, "Decades", elapsed: 3)
        h.model.next()
        await h.settle(until: { h.model.roomReading?.title == "Decades" }, "the reading after Next")
        XCTAssertEqual(h.model.index, 0)
        XCTAssertEqual(model.face.title, "Decades")
        XCTAssertEqual(model.face.durationSec, 313)
        XCTAssertEqual(model.face.roomElapsedSec, 3)
        XCTAssertEqual(model.face.coverTrackID, 13)
        XCTAssertEqual(model.playingRow, 2)
    }

    func testAPickedRowShowsThePickedSongAtOnce() async {
        let (h, _, model) = rig()
        h.model.play([PlayerSeed.transmission, PlayerSeed.atmosphere, PlayerSeed.decades], startAt: 0)
        say(11, "Transmission")
        _ = await h.model.cast(to: "office")
        await h.settle(until: { h.model.roomReading?.title == "Transmission" }, "the first reading")

        // The room takes the jump but has not been read again.
        _ = await h.model.cast(fromQueueRow: 2)
        XCTAssertEqual(model.face.title, "Decades")
        XCTAssertEqual(model.face.roomElapsedSec, 0)
        XCTAssertEqual(model.face.durationSec, 400)
        XCTAssertEqual(model.playingRow, 2)
    }

    func testNextAndPreviousAreOfferedWhileCastingWhateverThePhonesIndexIs() async {
        let (h, _, model) = rig()
        h.model.play([PlayerSeed.transmission], startAt: 0)
        XCTAssertFalse(model.canNext, "on the phone, the last entry has no next")
        XCTAssertFalse(model.canPrevious, "and the first has no previous")
        say(11, "Transmission")
        _ = await h.model.cast(to: "office")
        XCTAssertTrue(model.canNext, "the room has its own queue")
        XCTAssertTrue(model.canPrevious)
    }

    // MARK: - after a press, the room is read at once (Android #255)

    /// Well inside the 2 s poll: only a read made for the press is this soon.
    private let soon = 1.2

    private func casting3() async -> (PlayerHarness, MusicLocalQueueModel) {
        let (h, _, model) = rig()
        h.model.play([PlayerSeed.transmission, PlayerSeed.atmosphere, PlayerSeed.decades], startAt: 0)
        say(11, "Transmission")
        _ = await h.model.cast(to: "office")
        await h.settle(until: { h.model.roomReading?.title == "Transmission" }, "the first reading")
        return (h, model)
    }

    func testPlayPauseNextPreviousAndStopShowAtOnce() async {
        let (h, _) = await casting3()
        say(11, "Transmission", state: "pause")
        h.model.pause()
        await settleOnWall({ h.model.roomReading?.isPlaying == false }, "pause shows", limit: soon)

        say(11, "Transmission", state: "play")
        h.model.resume()
        await settleOnWall({ h.model.roomReading?.isPlaying == true }, "play shows", limit: soon)

        say(13, "Decades", elapsed: 0)
        h.model.next()
        await settleOnWall({ h.model.roomReading?.title == "Decades" }, "next shows", limit: soon)

        say(12, "Atmosphere", elapsed: 0)
        h.model.previous()
        await settleOnWall({ h.model.roomReading?.title == "Atmosphere" }, "previous shows", limit: soon)

        say(12, "Atmosphere", state: "stop", elapsed: 0)
        h.model.stop()
        await settleOnWall({ h.model.roomReading?.state == "stop" }, "stop shows", limit: soon)
    }

    func testAPressTheRoomRefusedIsStillReadBack() async {
        let (h, _) = await casting3()
        let before = PlayerHouse.paths.filter { $0 == "/api/music/now-playing" }.count
        house.writeStatus.set(502)
        h.model.next()
        await settleOnWall(
            { PlayerHouse.paths.filter { $0 == "/api/music/now-playing" }.count > before },
            "the room is read after a refused press", limit: soon
        )
    }

    func testAPickedRowReadsTheRoomAtOnce() async {
        let (h, _) = await casting3()
        let before = PlayerHouse.paths.filter { $0 == "/api/music/now-playing" }.count
        say(13, "Decades", elapsed: 0)
        _ = await h.model.cast(fromQueueRow: 2)
        await settleOnWall(
            { PlayerHouse.paths.filter { $0 == "/api/music/now-playing" }.count > before },
            "the room is read after a row pick", limit: soon
        )
        await settleOnWall({ h.model.roomReading?.readAtMs != nil && h.model.roomReading?.title == "Decades" }, "decades", limit: soon)
    }

    func testTheLockScreenFollowsTheRoomsSongAndItsCover() async {
        let (h, _) = await casting3()
        XCTAssertEqual(h.nowPlaying.latest?.title, "Transmission")
        XCTAssertTrue(h.nowPlaying.artworkPaths.last??.contains("/api/music/library/11/cover") == true)

        // A song the phone never queued: its own cover, from the same reading.
        say(99, "Voice Pick")
        h.model.next()
        await settleOnWall({ h.nowPlaying.latest?.title == "Voice Pick" }, "the lock screen follows", limit: soon)
        XCTAssertTrue(h.nowPlaying.artworkPaths.last??.contains("/api/music/library/99/cover") == true)

        // A stream: no cover left over from the song before it.
        house.nowPlaying.set(#"[{"room_id":"office","state":"play","elapsed_sec":90,"song":{"title":"Night FM"}}]"#)
        h.model.next()
        await settleOnWall({ h.nowPlaying.latest?.title == "Night FM" }, "the stream shows", limit: soon)
        XCTAssertNil(h.nowPlaying.artworkPaths.last ?? "gone", "no cover of the last song")
        XCTAssertEqual(h.nowPlaying.latest?.isLive, true)
    }

    func testAReadingThatLandsLateDoesNotBringTheOldSongBack() async {
        // The parked reading outlives the default one-second request timeout.
        let (h, _, model) = rig(timeout: 30)
        h.model.play([PlayerSeed.transmission, PlayerSeed.atmosphere, PlayerSeed.decades], startAt: 0)
        say(11, "Transmission")
        // The first poll is parked on the wire with the old song.
        StubURLProtocol.answerConcurrently()
        house.holdNextNowPlaying.set(true)
        _ = await h.model.cast(to: "office")
        await h.settle(until: { self.house.nowPlayingParked.current }, "the poll is parked on the wire")
        XCTAssertNil(h.model.roomReading)

        say(13, "Decades")
        h.model.next()
        await h.settle(until: { h.model.roomReading?.title == "Decades" }, "the reading after Next")

        // Park the poll's next request too: it is only sent once the late answer
        // has been dealt with, so when it is parked the model is exactly what
        // that answer left it.
        house.nowPlayingParked.set(false)
        house.holdNextNowPlaying.set(true)
        house.releaseNowPlaying()
        await h.settle(until: { self.house.nowPlayingParked.current }, "the poll after the late one")
        XCTAssertEqual(h.model.roomReading?.title, "Decades", "the old song came back")
        XCTAssertEqual(model.face.title, "Decades")
        house.releaseNowPlaying()
    }
}
