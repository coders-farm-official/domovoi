import Foundation
import XCTest
@testable import DomovoiKit

/// After a failed play in a room, "Play on…" or add to a queue, the house's
/// detail is shown only when it is a plain sentence; anything technical reads
/// "The house couldn't play it there. Try again." (Android says the same).
final class RoomPlayErrorTextTests: XCTestCase {

    private let fallback = "The house couldn't play it there. Try again."

    private func http(_ status: Int, _ body: String) -> DomovoiError {
        let failure = ApiFailure(status: status, message: "\(status): \(body.prefix(200))", body: body)
        switch status {
        case 401, 403: return .refused(failure)
        case 500...: return .serverTrouble(failure)
        default: return .httpError(failure)
        }
    }

    func testThePlainFallbackIsWordForWord() {
        XCTAssertEqual(fallback, roomPlayFallback)
    }

    func testAPlainSentencePassesThrough() {
        let said = "The music player in the garage can't find \"Song 2\" yet. Try again in a minute."
        XCTAssertEqual(said, roomPlayErrorText(said))
        XCTAssertEqual("Nothing is playing in the kitchen.", roomPlayErrorText("  Nothing is playing in the kitchen. \n"))
        XCTAssertEqual("There was an error starting the kitchen.", roomPlayErrorText("There was an error starting the kitchen."),
                       "the plain word \"error\" without a colon is a sentence")
    }

    func testAnMpdErrorIsTheFallback() {
        XCTAssertEqual(fallback, roomPlayErrorText("MPD error: No such song"))
        XCTAssertEqual(fallback, roomPlayErrorText("couldn't reach mpd on the kitchen port"))
    }

    func testAnExceptionNameIsTheFallback() {
        XCTAssertEqual(fallback, roomPlayErrorText("ConnectionRefusedError: [Errno 111] Connection refused"))
        XCTAssertEqual(fallback, roomPlayErrorText("KeyError 'room'"))
        XCTAssertEqual(fallback, roomPlayErrorText("raised TimeoutException while waiting"))
        XCTAssertEqual(fallback, roomPlayErrorText("Traceback (most recent call last):"))
    }

    func testAnErrorPrefixIsTheFallback() {
        XCTAssertEqual(fallback, roomPlayErrorText("error: timeout"))
        XCTAssertEqual(fallback, roomPlayErrorText("Kitchen player ERROR: busy"))
    }

    func testBlankOrMissingIsTheFallback() {
        XCTAssertEqual(fallback, roomPlayErrorText(nil))
        XCTAssertEqual(fallback, roomPlayErrorText(""))
        XCTAssertEqual(fallback, roomPlayErrorText("   \n"))
    }

    func testAFailedPlayInARoomNeverShowsALogLine() {
        XCTAssertEqual(fallback, MusicStrings.playFailed(http(502, #"{"detail":"MPD error: No such song"}"#), room: "garage"))
        XCTAssertEqual("Nothing is playing in the garage.",
                       MusicStrings.playFailed(http(409, #"{"detail":"Nothing is playing in the garage."}"#), room: "garage"))
    }

    func testRoomPlayFailureFiltersTheSentenceAndKeepsTheRest() {
        XCTAssertEqual(fallback, roomPlayFailure(http(502, #"{"detail":"error: timeout"}"#), MusicMoreStrings.playPlaylistFailed))
        XCTAssertEqual("the playlist is empty",
                       roomPlayFailure(http(409, #"{"detail":"the playlist is empty"}"#), MusicMoreStrings.playPlaylistFailed))
        XCTAssertEqual("play failed. Try again.", roomPlayFailure(http(500, ""), MusicMoreStrings.playPlaylistFailed))
    }

    func testAFailedAddSaysTheSentenceAloneOrTheOldFallback() {
        XCTAssertEqual("this room is not taking requests",
                       QueueStrings.addFailure("\"Hey Jude\"", http(403, #"{"detail":"this room is not taking requests"}"#)))
        XCTAssertEqual(fallback,
                       QueueStrings.addFailure("\"Hey Jude\"", http(502, #"{"detail":"MPD error: No such song"}"#)))
        XCTAssertEqual(#"Couldn't add "Hey Jude". Try again."#, QueueStrings.addFailure("\"Hey Jude\"", http(500, "")))
    }

    /// No raw error, ever: a failure that never reached the house says the
    /// same plain line, without the transport's reason.
    func testAFailedAddNeverShowsTheRawError() {
        let offline = QueueStrings.addFailure("Abbey Road", .unreachable("Could not connect to the server."))
        XCTAssertEqual("Couldn't add Abbey Road. Try again.", offline)
        XCTAssertFalse(offline.contains("connect"))
        XCTAssertEqual("Couldn't add Abbey Road. Try again.", QueueStrings.addFailed("Abbey Road"))
    }
}
