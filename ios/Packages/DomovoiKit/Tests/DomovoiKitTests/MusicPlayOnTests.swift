import Foundation
import XCTest
@testable import DomovoiKit

/// "Play on…" (core-0087/0088): when the button is drawn and what it says —
/// Android's `showsPlayOn` / `playOnLabel` / `PlayOnButton`.
final class MusicPlayOnTests: XCTestCase {

    func testPlayOnIsOfferedWithRooms() {
        let menu = MusicPlayOn.menu(castingTo: nil, rooms: ["kitchen", "garage"])
        XCTAssertEqual("Play on…", menu?.label)
        XCTAssertEqual(["kitchen", "garage"], menu?.rooms)
        XCTAssertEqual(false, menu?.isCasting)
        XCTAssertNil(menu?.refusal)
        XCTAssertEqual("this phone", MusicPlayOnStrings.thisPhone)
    }

    func testNoButtonWithNoRoomsUnlessCasting() {
        XCTAssertNil(MusicPlayOn.menu(castingTo: nil, rooms: []), "no rooms, or the house isn't answering")
        // Still drawn with no rooms while casting: "this phone" is the way back.
        XCTAssertEqual("Playing on kitchen", MusicPlayOn.menu(castingTo: "kitchen", rooms: [])?.label)
    }

    func testWhileCastingItNamesTheRoomAndListsEveryRoom() {
        let menu = MusicPlayOn.menu(castingTo: "dining room", rooms: ["kitchen", "dining room"])
        XCTAssertEqual("Playing on dining room", menu?.label)
        XCTAssertEqual(["kitchen", "dining room"], menu?.rooms, "the one cast to is ticked, not left out")
        XCTAssertEqual(true, menu?.isCasting)
        XCTAssertEqual("dining room", menu?.castingTo)
    }

    func testAQueueNoRoomCanPlayKeepsTheButtonAndSaysWhy() {
        let menu = MusicPlayOn.menu(castingTo: nil, rooms: ["kitchen"], refusal: MusicMoreStrings.castLibraryOnly)
        XCTAssertEqual("Play on…", menu?.label)
        XCTAssertEqual(MusicMoreStrings.castLibraryOnly, menu?.refusal)
    }

    func testAHouseNotAnsweringOffersNoRooms() {
        let rooms = [NowPlayingRoom(roomID: "kitchen"), NowPlayingRoom(roomID: "garage")]
        XCTAssertEqual(["kitchen", "garage"], MusicPlayOn.rooms(rooms, failed: false))
        XCTAssertEqual([], MusicPlayOn.rooms(rooms, failed: true))
        XCTAssertEqual([], MusicPlayOn.rooms(nil, failed: false))
    }
}
