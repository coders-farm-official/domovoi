import XCTest
@testable import DomovoiKit

/// MUS-17/21 (1.6.0): a room with no device connected is no place to play.
/// The twin of Android's `CastRoomsTest` additions (a128ef06).
final class MusicOfflineRoomsTests: XCTestCase {

    func testRoomsWithNoDeviceConnectedAreNotOffered() throws {
        let doc = try JSONDecoder().decode(HouseRoomsDoc.self, from: Data(#"""
        {"rooms":[
            {"room_id":"kitchen","satellites":[{"satellite_id":"kitchen","connected":false},{"satellite_id":"kitchen_2","connected":true}]},
            {"room_id":"office","satellites":[{"satellite_id":"office","connected":false}]},
            {"room_id":"den","satellites":[]}
        ]}
        """#.utf8))
        let offline = MusicPage.offlineRooms(doc)
        XCTAssertEqual(["office", "den"], offline)
        XCTAssertEqual(["kitchen", "attic"], MusicPage.playableRooms(["kitchen", "office", "den", "attic"], offline: offline))
        // Every room offline: nothing to play in.
        XCTAssertEqual([], MusicPage.playableRooms(["office", "den"], offline: offline))
    }

    func testWithoutTheServersWordNoRoomIsLeftOut() {
        XCTAssertEqual([], MusicPage.offlineRooms(nil))
        XCTAssertEqual(["office"], MusicPage.playableRooms(["office"], offline: MusicPage.offlineRooms(nil)))
    }

    func testPlayOnLeavesOutAnOfflineRoom() {
        let rows = [NowPlayingRoom(roomID: "office"), NowPlayingRoom(roomID: "den")]
        XCTAssertEqual(["den"], MusicPlayOn.rooms(rows, failed: false, offline: ["office"]))
        XCTAssertEqual(["office", "den"], MusicPlayOn.rooms(rows, failed: false))
        XCTAssertEqual([], MusicPlayOn.rooms(rows, failed: true, offline: []))
    }

    func testAnOfflineRoomsCardSaysWhy() {
        XCTAssertEqual("office is offline: no device there is connected, so nothing can play", MusicStrings.roomOffline("office"))
    }
}
