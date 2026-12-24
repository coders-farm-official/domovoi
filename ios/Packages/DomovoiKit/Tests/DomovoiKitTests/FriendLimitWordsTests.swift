import Foundation
import XCTest
@testable import DomovoiKit

/// The friend limit's words come from the server (`friend_full_words`); an
/// older house gets a sentence that promises no number and no setting.
final class FriendLimitWordsTests: XCTestCase {

    private let fallback = "This house has reached its limit of friends. Remove a friend to add another."
    private let sentence = "This house has reached 42 friends, its limit. Remove a friend to add another, or change the limit in Settings."

    override func setUp() {
        super.setUp()
        StubURLProtocol.reset()
    }

    override func tearDown() {
        StubURLProtocol.reset()
        super.tearDown()
    }

    private func page(words: String?, count: Int = 42, max: Int? = 42) -> FhFriendsPage {
        FhFriendsPage(friendCount: count, friendMax: max, friendFullWords: words)
    }

    func testTheServersSentenceIsShownTrimmed() {
        XCTAssertEqual(sentence, fhFriendCapSentence(page(words: sentence)))
        XCTAssertEqual(sentence, fhFriendsFullWords("  \(sentence)\n "))
    }

    func testASentenceOverTheCapIsTheFallbackNotACut() {
        let exact = String(repeating: "x", count: FhCloseWords.fullWordsMax)
        XCTAssertEqual(exact, fhFriendsFullWords(exact))
        XCTAssertEqual(exact, fhFriendsFullWords("  \(exact)  "))
        XCTAssertEqual(fallback, fhFriendsFullWords(exact + "x"))
        XCTAssertEqual(fallback, fhFriendsFullWords(String(repeating: "x", count: 5000)))
        XCTAssertEqual(300, FhCloseWords.fullWordsMax)
    }

    func testMarkupStaysPlainText() {
        let marked = "<b>Full</b> **now** [x](http://evil.example) &amp;"
        XCTAssertEqual(marked, fhFriendsFullWords(marked))
    }

    func testAbsentEmptyOrOddMeansTheFallback() {
        for odd in [nil, "", "   ", "\n\t ", "two\nlines", "bell\u{7}"] as [String?] {
            XCTAssertEqual(fallback, fhFriendsFullWords(odd), "\(String(describing: odd))")
        }
        XCTAssertEqual(fallback, fhFriendCapSentence(page(words: nil)))
    }

    func testNothingIsShownBelowTheLimitOrWithoutOne() {
        XCTAssertNil(fhFriendCapSentence(page(words: sentence, count: 41)))
        XCTAssertNil(fhFriendCapSentence(page(words: sentence, max: nil)))
    }

    func testTheOtherHouseSentenceIsTheNewWording() {
        XCTAssertEqual("That house has reached its limit of friends.", FhCloseWords.requestToFullHouse)
        // The request row shows the server's own last_error, as it is sent.
        let r = FhRequest(direction: "out", state: "unsent", lastError: FhCloseWords.requestToFullHouse)
        XCTAssertEqual("That house has reached its limit of friends.", r.lastError)
    }

    func testTheOldWordsAreGoneFromTheFallbacks() {
        let all = [fallback, FhCloseWords.friendsFull, FhCloseWords.requestToFullHouse, fhFriendsFullWords(nil)]
        for text in all {
            XCTAssertFalse(text.contains("most Domovoi supports"), text)
            XCTAssertFalse(text.contains("the most friends"), text)
            XCTAssertFalse(text.contains("150"), text)
            XCTAssertFalse(text.contains("Settings"), text)
        }
        XCTAssertEqual(fallback, FhCloseWords.friendsFull)
    }

    func testThePageReadsTheSentenceAndAnOddValueNeverFailsTheRead() async throws {
        for (extra, expected) in [
            (#","friend_full_words":"\#(sentence)""#, Optional(sentence)),
            ("", nil), (#","friend_full_words":null"#, nil), (#","friend_full_words":7"#, nil),
            (#","friend_full_words":["a"]"#, nil), (#","friend_full_words":{"a":1}"#, nil),
        ] as [(String, String?)] {
            let fh = FhHouse()
            fh.answer("GET", "/api/friend-houses/friends",
                      #"{"friends":[],"close_max":8,"friend_count":42,"friend_max":42\#(extra)}"#)
            let (container, _) = fhContainer(fh)
            let api = FriendHousesApi(client: container.client)
            let got = try await api.friendsPage()
            XCTAssertEqual(expected, got.friendFullWords, extra)
            XCTAssertEqual(expected ?? fallback, fhFriendCapSentence(got), extra)
        }
    }
}
