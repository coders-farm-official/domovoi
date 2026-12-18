import Foundation
import XCTest
@testable import DomovoiKit

/// The owners are saved outside the book's lock.
///
/// `UserDefaults.set` posts a notification on the calling thread, and a
/// SwiftUI observer of it waits for the update lock that the main thread holds
/// while it renders, and a render asks the book who owns the phone. A save
/// made while the book's lock was held therefore froze an iPad (a house
/// answered a registration with an owner while Home drew its "who's using
/// this phone" card). This save reads the book from inside `write`, the way
/// that render did: under the old order it never returned.
final class DeviceOwnerBookSaveTests: XCTestCase {

    private final class ReadsBackWhenSaved: SavedState, @unchecked Sendable {
        var book: DeviceOwnerBook?
        var seenInWrite: DeviceOwner?
        var writes = 0
        func read() -> Data? { nil }
        func write(_ blob: Data) {
            writes += 1
            seenInWrite = book?.deviceOwner(for: "http://192.168.1.20:6369")
        }
    }

    func testTheOwnersAreSavedWithoutHoldingTheBooksLock() {
        let place = ReadsBackWhenSaved()
        let book = DeviceOwnerBook(place: place, vault: ClaimKeyVault(items: InMemoryKeychain()))
        place.book = book
        book.update(for: "http://192.168.1.20:6369") { _, key in
            (owner: DeviceOwner(id: 1, name: "Alex"), key: key)
        }
        XCTAssertEqual(place.writes, 1)
        XCTAssertEqual(place.seenInWrite?.name, "Alex", "the book answers while it is being saved")
    }

    func testAnUnchangedOwnerIsNotSavedAgain() {
        let place = ReadsBackWhenSaved()
        let book = DeviceOwnerBook(place: place, vault: ClaimKeyVault(items: InMemoryKeychain()))
        place.book = book
        for _ in 0..<2 {
            book.update(for: "http://192.168.1.20:6369") { _, key in
                (owner: DeviceOwner(id: 1, name: "Alex"), key: key)
            }
        }
        XCTAssertEqual(place.writes, 1)
    }
}
