import XCTest
@testable import DomovoiKit

/// The iPad readable-width cap (``ReadableWidth``): only an iPad at regular
/// width is held, an iPhone and a compact iPad window are not.
final class ReadableWidthTests: XCTestCase {

    func testAnIPadAtRegularWidthIsCapped() {
        let cap = ReadableWidth.maxWidth(idiom: .pad, width: .regular)
        XCTAssertEqual(ReadableWidth.points, cap)
        XCTAssertGreaterThanOrEqual(ReadableWidth.points, 700)
        XCTAssertLessThanOrEqual(ReadableWidth.points, 760)
    }

    func testACompactIPadWindowIsNotCapped() {
        XCTAssertNil(ReadableWidth.maxWidth(idiom: .pad, width: .compact))
    }

    func testAnIPhoneIsNeverCapped() {
        XCTAssertNil(ReadableWidth.maxWidth(idiom: .phone, width: .compact))
        // A Pro Max in landscape reports a regular width class.
        XCTAssertNil(ReadableWidth.maxWidth(idiom: .phone, width: .regular))
    }

    func testOnlyPhotosAndVideosStayFullWidth() {
        let full = Route.allCases.filter { !$0.usesReadableWidth }
        XCTAssertEqual([Route.videos, Route.photos].map(\.name).sorted(), full.map(\.name).sorted())
    }
}
