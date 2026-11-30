import Foundation
import XCTest
@testable import DomovoiKit

/// The house's error text (core-0090/0091): the `detail` sentence alone, as
/// sent; a plain fallback naming the action (and the room) when there is
/// none; never the status code, "Not Found" or the raw body.
final class HouseErrorTextTests: XCTestCase {

    private func http(_ status: Int, _ body: String) -> DomovoiError {
        let failure = ApiFailure(status: status, message: "\(status): \(body.prefix(200))", body: body)
        switch status {
        case 401, 403: return .refused(failure)
        case 500...: return .serverTrouble(failure)
        default: return .httpError(failure)
        }
    }

    private let mpd = #"{"detail":"The music player in the garage can't find \"Song 2\" yet. Say \"rescan my library\", or try again in a minute."}"#

    func testTheDetailIsReadAsSent() {
        XCTAssertEqual("the calendar is read-only", houseDetail(in: #"{"detail":"the calendar is read-only"}"#))
        XCTAssertEqual("Nothing is playing in Kitchen.", houseDetail(in: #"{"detail":{"code":"nothing_playing","message":"Nothing is playing in Kitchen."}}"#))
        XCTAssertNil(houseDetail(in: #"{"detail":"Not Found"}"#), "a status name is not a sentence")
        XCTAssertNil(houseDetail(in: #"{"detail":"Method Not Allowed"}"#))
        XCTAssertNil(houseDetail(in: #"{"detail":[{"loc":["body"],"msg":"field required"}]}"#), "a 422's list")
        XCTAssertNil(houseDetail(in: #"{"detail":"   "}"#))
        XCTAssertNil(houseDetail(in: "<html>Bad Gateway</html>"))
        XCTAssertNil(houseDetail(in: ""))
        XCTAssertNil(houseDetail(in: nil))
    }

    func testTheCodedQueueRefusalIsASentenceToo() {
        XCTAssertEqual("the queue is full", houseDetail(in: #"{"detail":{"error":{"message":"the queue is full"}}}"#))
    }

    func testAFailedLoadSaysTheSentenceOrThePlainLine() {
        XCTAssertEqual("the library is being rebuilt", loadErrorText(http(503, #"{"detail":"the library is being rebuilt"}"#)))
        XCTAssertEqual("Couldn't load this. Try again.", loadErrorText(http(404, #"{"detail":"Not Found"}"#)))
        XCTAssertEqual("Couldn't load this. Try again.", loadErrorText(http(500, "<html>")))
        XCTAssertEqual("timed out", loadErrorText(.unreachable("timed out")), "a transport failure keeps its own words")
    }

    func testFailureTextShowsOnlyTheSentence() {
        XCTAssertEqual("the calendar is read-only", failureText("save", http(409, #"{"detail":"the calendar is read-only"}"#)))
        XCTAssertEqual("save failed. Try again.", failureText("save", http(404, #"{"detail":"Not Found"}"#)))
        XCTAssertEqual("save failed. Try again.", failureText("save", http(502, "<html>")))
        XCTAssertEqual("save failed. Try again.", failureText("save", http(500, "")))
        XCTAssertEqual("save failed (offline?)", failureText("save", .unreachable("timed out")))
        for status in [400, 404, 409, 500, 502, 503] {
            let said = failureText("save", http(status, #"{"oops":1}"#))
            XCTAssertFalse(said.contains(String(status)), "never the status: \(said)")
            XCTAssertFalse(said.contains("{"), "never the body: \(said)")
        }
    }

    func testAFailedPlayInARoomSaysTheSentenceOrNamesTheRoom() {
        XCTAssertEqual(
            "The music player in the garage can't find \"Song 2\" yet. Say \"rescan my library\", or try again in a minute.",
            MusicStrings.playFailed(http(404, mpd), room: "garage")
        )
        XCTAssertEqual("Couldn't play that in garage.", MusicStrings.playFailed(http(404, #"{"detail":"Not Found"}"#), room: "garage"))
        XCTAssertEqual("Couldn't play that here. Try again.", MusicStrings.playFailed(http(502, "")))
        XCTAssertEqual("play failed (offline?)", MusicStrings.playFailed(.unreachable("no route"), room: "garage"))
    }

    func testHouseFailureKeepsTheActionForTheOtherStrings() {
        XCTAssertEqual("the list is gone", houseFailure(http(409, #"{"detail":"the list is gone"}"#), MusicStrings.favoriteFailed))
        XCTAssertEqual("favorite failed. Try again.", houseFailure(http(404, "Not Found"), MusicStrings.favoriteFailed))
        XCTAssertEqual("failed. Try again.", houseFailure(http(500, ""), MusicMoreStrings.addToPlaylistFailed))
        XCTAssertEqual("can't play this video yet. Try again.", houseFailure(http(500, ""), VideoStrings.cannotPlayYet))
        XCTAssertEqual("favorite failed: no route", houseFailure(.unreachable("no route"), MusicStrings.favoriteFailed))
    }

    func testTheQueueErrorTextNeverFallsBackToTheBody() {
        XCTAssertEqual("try again", queueErrorText(http(500, #"{"detail":{"weird":true}}"#)))
        XCTAssertEqual("try again", queueErrorText(http(404, "Not Found")))
        XCTAssertEqual("the queue is full", queueErrorText(http(409, #"{"detail":{"error":{"message":"the queue is full"}}}"#)))
        XCTAssertEqual("no such room", queueErrorText(http(404, #"{"detail":"no such room"}"#)))
    }
}
