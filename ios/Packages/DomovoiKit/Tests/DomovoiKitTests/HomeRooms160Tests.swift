import Foundation
import XCTest
@testable import DomovoiKit

/// 1.6.0 on Home and in a room's history: "Listen along" on Home's room
/// cards, the `disconnected` reason and "cut off before it was heard"
/// (TURN-28), and "Is my house OK?".
final class HomeRooms160Tests: XCTestCase {

    // MARK: Listen along on Home

    private static let rooms = #"""
    [{"room_id":"kitchen","status":"online","sat_type":"voice",
      "now_playing":{"state":"play","song":{"title":"a"},"elapsed_sec":3,
                     "stream_url":"http://192.168.1.20:8051",
                     "listeners":[{"device_id":"ios-2","name":"Alex's phone"}]}},
     {"room_id":"den","status":"online","sat_type":"voice",
      "now_playing":{"state":"play","song":{"title":"b"}}},
     {"room_id":"attic","status":"offline","sat_type":"voice",
      "now_playing":{"state":"play","stream_url":"http://192.168.1.20:8052"}}]
    """#

    func testHomesNowPlayingCarriesTheStreamAndTheListeners() throws {
        let rooms = try JSONDecoder().decode([HomeRoom].self, from: Data(Self.rooms.utf8))
        XCTAssertEqual(rooms[0].nowPlaying?.streamURL, "http://192.168.1.20:8051")
        XCTAssertEqual(rooms[0].nowPlaying?.listeners.map(\.name), ["Alex's phone"])
        XCTAssertNil(rooms[1].nowPlaying?.streamURL, "an older house sends none")
        XCTAssertEqual(rooms[1].nowPlaying?.listeners, [])
    }

    func testListenAlongOnHomeFollowsMusicsRule() throws {
        let rooms = try JSONDecoder().decode([HomeRoom].self, from: Data(Self.rooms.utf8))
        let kitchen = try XCTUnwrap(homeListenAlongRoom(rooms[0]))
        XCTAssertEqual(kitchen.roomID, "kitchen")
        XCTAssertTrue(ListenAlongRules.mayJoin(kitchen, paired: true, canPlay: true))
        XCTAssertFalse(ListenAlongRules.mayJoin(kitchen, paired: false, canPlay: true), "a guest never joins")
        let den = try XCTUnwrap(homeListenAlongRoom(rooms[1]))
        XCTAssertFalse(ListenAlongRules.mayJoin(den, paired: true, canPlay: true), "no stream, no Join")
        XCTAssertNil(homeListenAlongRoom(rooms[2]), "a room that isn't connected")
        XCTAssertNil(homeListenAlongRoom(HomeRoom(roomID: "quiet", status: "online")))
    }

    // MARK: a room's history (TURN-28)

    func testDisconnectedHasItsOwnReason() {
        XCTAssertEqual(roomsTurnUnanswered(RoomsTurn(status: "no_answer", noAnswerReason: "disconnected")),
                       "no answer — the room lost its connection")
    }

    func testAnUnheardTurnCutOffSaysSo() {
        for reason in ["interrupted", "disconnected"] {
            let turn = RoomsTurn(status: "unheard", noAnswerReason: reason)
            XCTAssertTrue(roomsTurnCutOff(turn), reason)
            XCTAssertEqual(roomsTurnSaid(turn), "cut off before it was heard", reason)
        }
        let timed = RoomsTurn(status: "unheard", noAnswerReason: "timed_out")
        XCTAssertFalse(roomsTurnCutOff(timed))
        XCTAssertEqual(roomsTurnSaid(timed), "couldn’t make out what was said")
        XCTAssertFalse(roomsTurnCutOff(RoomsTurn(status: "no_answer", noAnswerReason: "interrupted")),
                       "only a turn never heard")
    }

    func testTheRecordingsLengthStillFollows() throws {
        let turn = try JSONDecoder().decode(RoomsTurn.self, from: Data("""
        {"id":9,"user_text":"","assistant_text":null,"status":"unheard",
         "no_answer_reason":"disconnected","audio_ms":1200}
        """.utf8))
        XCTAssertEqual(roomsTurnSaid(turn), "cut off before it was heard · 1.2 s recording")
    }

    // MARK: "Is my house OK?"

    private func doc(_ json: String) throws -> HouseCheckDoc {
        try JSONDecoder().decode(HouseCheckDoc.self, from: Data(json.utf8))
    }

    func testTheHouseChecksOneLine() throws {
        let fine = try doc(#"{"ok":true,"summary":"Everything looks fine.","attention":0,"audience":"open","checks":[{"key":"disk","tone":"ok"}]}"#)
        XCTAssertEqual(homeHouseCheckLine(fine, shared: false)?.tone, .ok)
        XCTAssertEqual(homeHouseCheckLine(fine, shared: false)?.text, "Everything looks fine.")

        let warn = try doc(#"{"ok":false,"summary":"Two things need attention: the disk, a room.","attention":2,"audience":"open","checks":[{"tone":"warn"},{"tone":"warn"}]}"#)
        XCTAssertEqual(homeHouseCheckLine(warn, shared: false)?.tone, .warn)
        XCTAssertEqual(homeHouseCheckLine(warn, shared: false)?.text, "Two things need attention: the disk, a room.")
        XCTAssertEqual(homeHouseCheckLine(warn, shared: true)?.text, "2 things need attention.")

        let err = try doc(#"{"ok":false,"summary":"One thing needs attention: the disk.","attention":1,"audience":"all","checks":[{"tone":"err"},null,{"tone":"ok"}]}"#)
        XCTAssertEqual(homeHouseCheckLine(err, shared: false)?.tone, .err)
        XCTAssertEqual(homeHouseCheckLine(err, shared: true)?.text, "1 thing needs attention.")
    }

    func testNoCardWhenTheHouseSaysNothingForThisPhone() throws {
        XCTAssertNil(homeHouseCheckLine(nil, shared: false))
        XCTAssertNil(homeHouseCheckLine(try doc(#"{"ok":null,"summary":"x","audience":"none","checks":[]}"#), shared: false))
        XCTAssertNil(homeHouseCheckLine(try doc(#"{"ok":true,"audience":"open"}"#), shared: false), "no sentence")
        XCTAssertNil(homeHouseCheckLine(try doc(#"{"ok":null,"summary":"x","audience":"summary"}"#), shared: false))
    }
}
